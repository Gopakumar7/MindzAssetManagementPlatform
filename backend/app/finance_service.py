"""Fixed Asset Financial Lifecycle Service.

Canonical PostgreSQL Lock Order (aligned with Workstream C global lock hierarchy):
  Tier 1: AccountingPeriod (FOR SHARE for posting/mutations; FOR UPDATE for close/reopen)
  Tier 2: Asset (ORDER BY Asset.id ASC, FOR NO KEY UPDATE — allows FK FOR KEY SHARE checks)
  Tier 3: AssetFinancial (ORDER BY AssetFinancial.asset_id ASC, FOR UPDATE)
"""

import calendar
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.audit import record_security_event
from app.models import (
    AccountingPeriod,
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    Company,
    User,
)
from app.schemas import (
    AssetCategoryFinancialPolicyUpsert,
    AssetDisposalCreate,
    AssetFinancialAdjust,
    AssetFinancialCreate,
    AssetFinancialUpdate,
    BatchDepreciationResult,
    DepreciationScheduleItem,
)
from app.services import get_scoped, record_history


def assert_period_open(db: Session, company_id: UUID, period: str) -> AccountingPeriod | None:
    """Enforce FA-1 accounting period existence & open-state guard.

    Policy:
    - If a matching AccountingPeriod row exists for (company_id, period), lock it with
      FOR SHARE (concurrent open-period postings on disjoint assets proceed in parallel,
      while close_accounting_period / reopen_accounting_period FOR UPDATE strictly serializes)
      and reject with HTTP 409 if status == 'closed'.
    - If no matching row exists:
      * If the company has generated at least one AccountingPeriod, reject with HTTP 409.
      * If the company has never generated any AccountingPeriod, preserve legacy behavior
        and return None.
    """
    period_row = db.scalar(
        select(AccountingPeriod)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.period == period,
        )
        .with_for_update(read=True)
    )
    if period_row is not None:
        if period_row.status == 'closed':
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Accounting period {period} is closed',
            )
        return period_row

    any_period = db.scalar(
        select(AccountingPeriod.id)
        .where(AccountingPeriod.company_id == company_id)
        .limit(1)
    )
    if any_period is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {period} does not exist. Generate or open the accounting period before posting.',
        )
    return None


def generate_fiscal_year_periods(
    db: Session,
    company_id: UUID,
    fiscal_year_start_year: int,
    user_id: UUID,
) -> list[AccountingPeriod]:
    """Generate 12 contiguous monthly AccountingPeriod rows for a company's fiscal year."""
    company = db.scalar(
        select(Company)
        .where(Company.id == company_id)
        .with_for_update(key_share=True)
    )
    if company is None:
        raise HTTPException(status_code=404, detail='Company not found')

    start_month = company.fiscal_year_start_month
    if start_month == 1:
        fy_label = f'FY{fiscal_year_start_year}'
    else:
        fy_label = f'FY{fiscal_year_start_year}-{str(fiscal_year_start_year + 1)[-2:]}'

    planned: list[tuple[str, date, date]] = []
    for offset in range(12):
        total_month = (start_month - 1) + offset
        yr = fiscal_year_start_year + (total_month // 12)
        mo = (total_month % 12) + 1
        days_in_mo = calendar.monthrange(yr, mo)[1]
        planned.append((f'{yr:04d}-{mo:02d}', date(yr, mo, 1), date(yr, mo, days_in_mo)))

    planned_keys = [p[0] for p in planned]
    existing = db.scalars(
        select(AccountingPeriod.period).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.period.in_(planned_keys),
        )
    ).all()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting periods already exist for {fy_label}: {", ".join(sorted(existing))}',
        )

    created: list[AccountingPeriod] = []
    for period_key, start_dt, end_dt in planned:
        row = AccountingPeriod(
            company_id=company_id,
            fiscal_year_label=fy_label,
            period=period_key,
            start_date=start_dt,
            end_date=end_dt,
            status='open',
        )
        db.add(row)
        created.append(row)

    record_security_event(
        db,
        action='accounting_periods_generated',
        entity_type='AccountingPeriod',
        entity_id=fy_label,
        actor_id=user_id,
        company_id=company_id,
        changes={
            'fiscal_year_label': fy_label,
            'start_month': start_month,
            'periods': planned_keys,
        },
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting periods for {fy_label} were concurrently generated',
        ) from exc

    for row in created:
        db.refresh(row)
    return created


def list_accounting_periods(
    db: Session,
    company_id: UUID,
    fiscal_year_label: str | None = None,
    status_filter: str | None = None,
) -> list[AccountingPeriod]:
    stmt = select(AccountingPeriod).where(AccountingPeriod.company_id == company_id)
    if fiscal_year_label:
        stmt = stmt.where(AccountingPeriod.fiscal_year_label == fiscal_year_label)
    if status_filter:
        stmt = stmt.where(AccountingPeriod.status == status_filter)
    return list(db.scalars(stmt.order_by(AccountingPeriod.period.asc())).all())


def close_accounting_period(
    db: Session,
    company_id: UUID,
    period_id: UUID,
    user_id: UUID,
) -> AccountingPeriod:
    period_row = db.scalar(
        select(AccountingPeriod)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.id == period_id,
        )
        .with_for_update()
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status == 'closed':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {period_row.period} is already closed',
        )

    period_row.status = 'closed'
    period_row.closed_by_id = user_id
    period_row.closed_at = datetime.now(timezone.utc)

    record_security_event(
        db,
        action='accounting_period_closed',
        entity_type='AccountingPeriod',
        entity_id=str(period_row.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'period': period_row.period,
            'fiscal_year_label': period_row.fiscal_year_label,
            'status': 'closed',
        },
    )
    db.commit()
    db.refresh(period_row)
    return period_row


def reopen_accounting_period(
    db: Session,
    company_id: UUID,
    period_id: UUID,
    reason: str,
    user_id: UUID,
) -> AccountingPeriod:
    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Reopen reason must not be blank',
        )

    period_row = db.scalar(
        select(AccountingPeriod)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.id == period_id,
        )
        .with_for_update()
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status != 'closed':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {period_row.period} is already open',
        )

    period_row.status = 'open'
    period_row.reopened_by_id = user_id
    period_row.reopened_at = datetime.now(timezone.utc)
    period_row.reopen_reason = cleaned_reason

    record_security_event(
        db,
        action='accounting_period_reopened',
        entity_type='AccountingPeriod',
        entity_id=str(period_row.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'period': period_row.period,
            'fiscal_year_label': period_row.fiscal_year_label,
            'status': 'open',
            'reason': cleaned_reason,
        },
    )
    db.commit()
    db.refresh(period_row)
    return period_row


def list_category_financial_policies(
    db: Session,
    company_id: UUID,
) -> list[AssetCategoryFinancialPolicy]:
    return list(
        db.scalars(
            select(AssetCategoryFinancialPolicy)
            .where(AssetCategoryFinancialPolicy.company_id == company_id)
            .order_by(AssetCategoryFinancialPolicy.category_id.asc())
        ).all()
    )


def get_category_financial_policy(
    db: Session,
    company_id: UUID,
    category_id: UUID,
) -> AssetCategoryFinancialPolicy:
    # Ensure category belongs to company (prevents cross-company probing)
    get_scoped(db, AssetCategory, company_id, category_id, 'AssetCategory')
    policy = db.scalar(
        select(AssetCategoryFinancialPolicy).where(
            AssetCategoryFinancialPolicy.company_id == company_id,
            AssetCategoryFinancialPolicy.category_id == category_id,
        )
    )
    if policy is None:
        raise HTTPException(status_code=404, detail='Asset category financial policy is not configured')
    return policy


def upsert_category_financial_policy(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyUpsert,
    user_id: UUID,
) -> AssetCategoryFinancialPolicy:
    # Lock category FOR NO KEY UPDATE to serialize concurrent policy upserts for the same category
    category = db.scalar(
        select(AssetCategory)
        .where(
            AssetCategory.company_id == company_id,
            AssetCategory.id == category_id,
        )
        .with_for_update(key_share=True)
    )
    if category is None:
        raise HTTPException(status_code=404, detail='AssetCategory not found')

    policy = db.scalar(
        select(AssetCategoryFinancialPolicy)
        .where(
            AssetCategoryFinancialPolicy.company_id == company_id,
            AssetCategoryFinancialPolicy.category_id == category_id,
        )
        .with_for_update()
    )

    created = policy is None
    before_snapshot: dict | None = None
    if policy is None:
        policy = AssetCategoryFinancialPolicy(
            id=uuid4(),
            company_id=company_id,
            category_id=category_id,
        )
        db.add(policy)
    else:
        before_snapshot = {
            'is_fixed_asset_class': policy.is_fixed_asset_class,
            'depreciation_method': policy.depreciation_method,
            'useful_life_months': policy.useful_life_months,
            'residual_value_percent': str(policy.residual_value_percent),
            'capitalization_threshold': str(policy.capitalization_threshold),
            'wdv_annual_rate': str(policy.wdv_annual_rate) if policy.wdv_annual_rate is not None else None,
            'asset_gl_code': policy.asset_gl_code,
            'accum_depr_gl_code': policy.accum_depr_gl_code,
            'depr_expense_gl_code': policy.depr_expense_gl_code,
        }

    policy.is_fixed_asset_class = payload.is_fixed_asset_class
    policy.depreciation_method = payload.depreciation_method
    policy.useful_life_months = payload.useful_life_months
    policy.residual_value_percent = payload.residual_value_percent
    policy.capitalization_threshold = payload.capitalization_threshold
    policy.wdv_annual_rate = payload.wdv_annual_rate
    policy.asset_gl_code = payload.asset_gl_code
    policy.accum_depr_gl_code = payload.accum_depr_gl_code
    policy.depr_expense_gl_code = payload.depr_expense_gl_code

    after_snapshot = {
        'is_fixed_asset_class': policy.is_fixed_asset_class,
        'depreciation_method': policy.depreciation_method,
        'useful_life_months': policy.useful_life_months,
        'residual_value_percent': str(policy.residual_value_percent),
        'capitalization_threshold': str(policy.capitalization_threshold),
        'wdv_annual_rate': str(policy.wdv_annual_rate) if policy.wdv_annual_rate is not None else None,
        'asset_gl_code': policy.asset_gl_code,
        'accum_depr_gl_code': policy.accum_depr_gl_code,
        'depr_expense_gl_code': policy.depr_expense_gl_code,
    }

    # Note: Do NOT call db.flush() before db.commit() so audit_unit_of_work captures ORM diffs too.
    record_security_event(
        db,
        action='category_financial_policy_created' if created else 'category_financial_policy_updated',
        entity_type='AssetCategoryFinancialPolicy',
        entity_id=str(policy.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'category_id': str(category_id),
            'before': before_snapshot,
            'after': after_snapshot,
        },
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Category financial policy was concurrently modified; refresh and retry',
        ) from exc

    db.refresh(policy)
    return policy


def calculate_monthly_depreciation(
    capitalised_cost: Decimal,
    residual_value: Decimal,
    useful_life_months: int,
) -> Decimal:
    """Calculates straight-line monthly depreciation with decimal safety and ROUND_HALF_UP."""
    if useful_life_months <= 0:
        return Decimal('0.00')
    basis = capitalised_cost - residual_value
    if basis <= Decimal('0.00'):
        return Decimal('0.00')
    monthly = basis / Decimal(useful_life_months)
    return monthly.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)


def get_or_create_financial(
    db: Session,
    company_id: UUID,
    asset: Asset,
    defaults: AssetFinancialCreate | None = None,
    *,
    flush: bool = True,
) -> AssetFinancial:
    """Retrieves existing financial profile or creates a default one derived from asset / procurement data."""
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.asset_id == asset.id,
        )
    )
    if financial is not None:
        return financial

    if defaults is not None:
        cost = defaults.capitalised_cost
        currency = defaults.currency
        method = defaults.depreciation_method
        useful_life = defaults.useful_life_months
        residual = defaults.residual_value
        start_date = defaults.depreciation_start_date
    else:
        cost = Decimal(str(asset.acquisition_cost)) if asset.acquisition_cost is not None else Decimal('0.00')
        currency = 'INR'
        method = 'straight_line'
        useful_life = 36  # Default 36 months (3 years)
        residual = Decimal('0.00')
        start_date = asset.acquisition_date or date.today()

    financial_status = 'disposed' if asset.status == 'disposed' else ('fully_depreciated' if cost <= residual else 'active')

    financial = AssetFinancial(
        id=uuid4(),
        company_id=company_id,
        asset_id=asset.id,
        capitalised_cost=cost,
        currency=currency,
        depreciation_method=method,
        useful_life_months=useful_life,
        residual_value=residual,
        depreciation_start_date=start_date,
        accumulated_depreciation=Decimal('0.00'),
        current_book_value=cost,
        financial_status=financial_status,
    )
    db.add(financial)
    if flush:
        db.flush()
    return financial


def _assert_supported_depreciation_method(method: str) -> None:
    if method != 'straight_line':
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Depreciation method '{method}' is not yet supported by the calculation engine (straight_line only in FA-1)",
        )


def calculate_depreciation_schedule(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
) -> list[DepreciationScheduleItem]:
    """Generates the straight-line monthly depreciation schedule (posted and projected entries)."""
    get_scoped(db, Asset, company_id, asset_id, 'Asset')
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.asset_id == asset_id,
        )
    )
    if financial is None:
        raise HTTPException(status_code=404, detail='Asset financial profile is not configured')
    _assert_supported_depreciation_method(financial.depreciation_method)

    posted_entries = {
        entry.period: entry
        for entry in db.scalars(
            select(AssetDepreciationEntry)
            .where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.asset_id == asset_id,
            )
            .order_by(AssetDepreciationEntry.period.asc())
        ).all()
    }

    schedule: list[DepreciationScheduleItem] = []
    depreciable_basis = financial.capitalised_cost - financial.residual_value
    remaining_pending_months = max(0, financial.useful_life_months - len(posted_entries))
    remaining_basis_after_posted = max(Decimal('0.00'), depreciable_basis - financial.accumulated_depreciation)
    prospective_monthly_rate = (
        (remaining_basis_after_posted / Decimal(remaining_pending_months)).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP
        )
        if remaining_pending_months > 0 and remaining_basis_after_posted > Decimal('0.00')
        else Decimal('0.00')
    )

    start_date = financial.depreciation_start_date
    start_year = start_date.year
    start_month = start_date.month

    running_accumulated = Decimal('0.00')

    for month_index in range(financial.useful_life_months):
        year_offset = (start_month - 1 + month_index) // 12
        cur_month = ((start_month - 1 + month_index) % 12) + 1
        cur_year = start_year + year_offset
        period = f'{cur_year:04d}-{cur_month:02d}'
        days_in_month = calendar.monthrange(cur_year, cur_month)[1]
        period_start = date(cur_year, cur_month, 1)
        period_end = date(cur_year, cur_month, days_in_month)

        if period in posted_entries:
            entry = posted_entries[period]
            running_accumulated = entry.accumulated_depreciation_after
            schedule.append(
                DepreciationScheduleItem(
                    period=period,
                    period_start_date=entry.period_start_date,
                    period_end_date=entry.period_end_date,
                    depreciation_amount=entry.depreciation_amount,
                    accumulated_depreciation=entry.accumulated_depreciation_after,
                    book_value=entry.book_value_after,
                    status='posted',
                )
            )
        else:
            remaining_basis = depreciable_basis - running_accumulated
            if remaining_basis <= Decimal('0.00'):
                amount = Decimal('0.00')
            elif month_index == financial.useful_life_months - 1 or prospective_monthly_rate >= remaining_basis:
                # Final month absorbs any rounding residuals
                amount = remaining_basis
            else:
                amount = prospective_monthly_rate

            running_accumulated += amount
            book_value = financial.capitalised_cost - running_accumulated
            schedule.append(
                DepreciationScheduleItem(
                    period=period,
                    period_start_date=period_start,
                    period_end_date=period_end,
                    depreciation_amount=amount,
                    accumulated_depreciation=running_accumulated,
                    book_value=book_value,
                    status='pending',
                )
            )

    return schedule


def _calculate_period_depreciation(
    financial: AssetFinancial,
    posted_count: int,
) -> tuple[Decimal, Decimal, Decimal]:
    """Helper calculating prospective (period_amount, accumulated_after, book_value_after)."""
    _assert_supported_depreciation_method(financial.depreciation_method)
    depreciable_basis = financial.capitalised_cost - financial.residual_value
    remaining_basis = depreciable_basis - financial.accumulated_depreciation
    if remaining_basis <= Decimal('0.00'):
        return Decimal('0.00'), financial.accumulated_depreciation, financial.current_book_value

    remaining_months = financial.useful_life_months - posted_count
    if remaining_months <= 0:
        return Decimal('0.00'), financial.accumulated_depreciation, financial.current_book_value

    monthly = (remaining_basis / Decimal(remaining_months)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    is_final_period = (remaining_months == 1) or (monthly >= remaining_basis)
    period_amount = remaining_basis if is_final_period else monthly

    accumulated_after = financial.accumulated_depreciation + period_amount
    book_value_after = financial.capitalised_cost - accumulated_after
    return period_amount, accumulated_after, book_value_after


def post_single_depreciation(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    period: str,
    user_id: UUID,
    notes: str | None = None,
) -> AssetDepreciationEntry:
    """Authoritative service for posting depreciation on a single asset."""
    # Parse and validate period format
    try:
        parts = period.split('-')
        year = int(parts[0])
        month = int(parts[1])
        if not (1 <= month <= 12):
            raise ValueError()
    except (ValueError, IndexError):
        raise HTTPException(status_code=422, detail='Period must be formatted as YYYY-MM')

    days_in_month = calendar.monthrange(year, month)[1]
    period_start = date(year, month, 1)
    period_end = date(year, month, days_in_month)

    # Tier 1: AccountingPeriod (FOR NO KEY UPDATE)
    assert_period_open(db, company_id, period)

    # Tier 2: Asset (FOR NO KEY UPDATE — compatible with FK FOR KEY SHARE)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status == 'reversed':
        raise HTTPException(status_code=409, detail='Cannot post depreciation for a reversed asset')

    # Tier 3: AssetFinancial (FOR UPDATE)
    financial = db.scalar(
        select(AssetFinancial)
        .where(AssetFinancial.company_id == company_id, AssetFinancial.asset_id == asset_id)
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset)
        db.flush()

    # Boundary check 1: Period cannot be earlier than start date
    start_period = financial.depreciation_start_date.strftime('%Y-%m')
    if period < start_period:
        raise HTTPException(
            status_code=422,
            detail=f'Cannot post depreciation for period {period} prior to depreciation start date {financial.depreciation_start_date}',
        )

    # Boundary check 2: Disposal cutoff (FIN-04: disposed assets cannot receive depreciation in disposal or subsequent periods)
    disposal = db.scalar(
        select(AssetDisposal).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if disposal is not None:
        disposal_period = disposal.disposal_date.strftime('%Y-%m')
        if period >= disposal_period:
            raise HTTPException(
                status_code=422,
                detail=f'Cannot post depreciation for period {period} because the asset was disposed on {disposal.disposal_date}',
            )
        raise HTTPException(
            status_code=422,
            detail=f'Cannot post depreciation for a disposed asset (disposed on {disposal.disposal_date})',
        )
    if asset.status == 'disposed' or financial.financial_status == 'disposed':
        raise HTTPException(
            status_code=422,
            detail='Cannot post depreciation for a disposed asset',
        )

    # Boundary check 3: Duplicate posting prevention
    existing = db.scalar(
        select(AssetDepreciationEntry.id).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.asset_id == asset_id,
            AssetDepreciationEntry.period == period,
        )
    )
    if existing is not None:
        raise HTTPException(
            status_code=409,
            detail=f'Depreciation for period {period} has already been posted for this asset',
        )

    # Boundary check 4: Fully depreciated or zero basis
    depreciable_basis = financial.capitalised_cost - financial.residual_value
    if depreciable_basis <= Decimal('0.00'):
        raise HTTPException(
            status_code=422,
            detail='Asset depreciable basis is zero (capitalised cost equals residual value)',
        )
    if financial.accumulated_depreciation >= depreciable_basis:
        raise HTTPException(
            status_code=422,
            detail='Asset is already fully depreciated',
        )

    posted_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0
    if posted_count >= financial.useful_life_months:
        raise HTTPException(
            status_code=422,
            detail=f'Asset has reached the end of its useful life ({financial.useful_life_months} months)',
        )

    period_amount, accum_after, book_val_after = _calculate_period_depreciation(financial, posted_count)

    entry = AssetDepreciationEntry(
        company_id=company_id,
        asset_id=asset_id,
        period=period,
        period_start_date=period_start,
        period_end_date=period_end,
        depreciation_amount=period_amount,
        accumulated_depreciation_after=accum_after,
        book_value_after=book_val_after,
        method=financial.depreciation_method,
        posted_by_id=user_id,
        notes=notes,
    )
    db.add(entry)

    financial.accumulated_depreciation = accum_after
    financial.current_book_value = book_val_after
    if accum_after >= depreciable_basis:
        financial.financial_status = 'fully_depreciated'

    record_security_event(
        db,
        action='asset_depreciation_posted',
        entity_type='AssetDepreciationEntry',
        entity_id=str(entry.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'asset_id': str(asset_id),
            'asset_number': asset.asset_number,
            'period': period,
            'amount': str(period_amount),
            'accumulated_after': str(accum_after),
            'book_value_after': str(book_val_after),
        },
    )

    try:
        db.commit()
        db.refresh(entry)
    except (IntegrityError, StaleDataError, InvalidRequestError) as exc:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=f'Depreciation for period {period} has already been posted for this asset',
        ) from exc
    return entry


def post_batch_depreciation(
    db: Session,
    company_id: UUID,
    period: str,
    user_id: UUID,
    notes: str | None = None,
    allowed_site_ids: set[UUID] | None = None,
) -> BatchDepreciationResult:
    """Authoritative service for posting batch monthly depreciation with transaction atomicity.

    Lock order: AccountingPeriod (FOR NO KEY UPDATE) -> Asset (id ASC, FOR NO KEY UPDATE) -> AssetFinancial (asset_id ASC, FOR UPDATE).
    """
    try:
        parts = period.split('-')
        year = int(parts[0])
        month = int(parts[1])
        if not (1 <= month <= 12):
            raise ValueError()
    except (ValueError, IndexError):
        raise HTTPException(status_code=422, detail='Period must be formatted as YYYY-MM')

    days_in_month = calendar.monthrange(year, month)[1]
    period_start = date(year, month, 1)
    period_end = date(year, month, days_in_month)

    # Tier 1: AccountingPeriod (FOR NO KEY UPDATE)
    assert_period_open(db, company_id, period)

    # Identify candidate asset IDs in deterministic ascending Asset.id order (respecting site scope)
    asset_id_stmt = (
        select(AssetFinancial.asset_id)
        .join(
            Asset,
            (Asset.company_id == AssetFinancial.company_id) & (Asset.id == AssetFinancial.asset_id),
        )
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.financial_status == 'active',
        )
        .order_by(AssetFinancial.asset_id.asc())
    )
    if allowed_site_ids is not None:
        if not allowed_site_ids:
            candidate_asset_ids: list[UUID] = []
        else:
            candidate_asset_ids = list(
                db.scalars(asset_id_stmt.where(Asset.site_id.in_(allowed_site_ids))).all()
            )
    else:
        candidate_asset_ids = list(db.scalars(asset_id_stmt).all())

    # Tier 2: Lock Assets FIRST in ascending Asset.id order (FOR NO KEY UPDATE)
    locked_assets: dict[UUID, Asset] = {}
    candidates: list[AssetFinancial] = []
    if candidate_asset_ids:
        locked_assets = {
            a.id: a
            for a in db.scalars(
                select(Asset)
                .where(Asset.company_id == company_id, Asset.id.in_(candidate_asset_ids))
                .order_by(Asset.id.asc())
                .with_for_update(key_share=True)
            ).all()
        }
        # Tier 3: Lock AssetFinancial rows SECOND in ascending asset_id order (FOR UPDATE)
        candidates = list(
            db.scalars(
                select(AssetFinancial)
                .where(
                    AssetFinancial.company_id == company_id,
                    AssetFinancial.asset_id.in_(list(locked_assets.keys())),
                    AssetFinancial.financial_status == 'active',
                )
                .order_by(AssetFinancial.asset_id.asc())
                .with_for_update()
            ).all()
        )

    processed_count = 0
    posted_count = 0
    skipped_count = 0
    total_posted = Decimal('0.00')
    posted_asset_ids: list[UUID] = []
    skipped_summary: list[dict] = []

    for fin in candidates:
        asset = locked_assets.get(fin.asset_id)
        if asset is None:
            continue
        if allowed_site_ids is not None and asset.site_id not in allowed_site_ids:
            continue
        processed_count += 1

        # FIN-04: Exclude reversed and disposed assets from batch depreciation
        if asset.status == 'reversed':
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'asset_reversed',
            })
            continue
        if asset.status == 'disposed':
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'asset_disposed',
            })
            continue

        # Check start date
        if period < fin.depreciation_start_date.strftime('%Y-%m'):
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'period_before_start_date',
            })
            continue

        # Check disposal cutoff (FIN-04: exclude assets disposed in or prior to period)
        disposal = db.scalar(
            select(AssetDisposal).where(
                AssetDisposal.company_id == company_id,
                AssetDisposal.asset_id == fin.asset_id,
            )
        )
        if disposal is not None:
            skipped_count += 1
            disposal_period = disposal.disposal_date.strftime('%Y-%m')
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'disposed_in_or_prior_to_period' if period >= disposal_period else 'asset_disposed',
            })
            continue

        # Check if already posted
        already_posted = db.scalar(
            select(AssetDepreciationEntry.id).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.asset_id == fin.asset_id,
                AssetDepreciationEntry.period == period,
            )
        )
        if already_posted is not None:
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'already_posted',
            })
            continue

        depreciable_basis = fin.capitalised_cost - fin.residual_value
        if depreciable_basis <= Decimal('0.00') or fin.accumulated_depreciation >= depreciable_basis:
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'fully_depreciated_or_zero_basis',
            })
            continue

        posted_entries_count = db.scalar(
            select(func.count(AssetDepreciationEntry.id)).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.asset_id == fin.asset_id,
            )
        ) or 0
        if posted_entries_count >= fin.useful_life_months:
            skipped_count += 1
            skipped_summary.append({
                'asset_id': str(fin.asset_id),
                'asset_number': asset.asset_number,
                'reason': 'useful_life_exhausted',
            })
            continue

        period_amount, accum_after, book_val_after = _calculate_period_depreciation(fin, posted_entries_count)

        entry = AssetDepreciationEntry(
            company_id=company_id,
            asset_id=fin.asset_id,
            period=period,
            period_start_date=period_start,
            period_end_date=period_end,
            depreciation_amount=period_amount,
            accumulated_depreciation_after=accum_after,
            book_value_after=book_val_after,
            method=fin.depreciation_method,
            posted_by_id=user_id,
            notes=notes,
        )
        db.add(entry)

        fin.accumulated_depreciation = accum_after
        fin.current_book_value = book_val_after
        if accum_after >= depreciable_basis:
            fin.financial_status = 'fully_depreciated'

        posted_count += 1
        total_posted += period_amount
        posted_asset_ids.append(fin.asset_id)

    # FIN-03: Persist batch audit event atomically inside the same transaction
    record_security_event(
        db,
        action='batch_depreciation_posted',
        entity_type='AssetDepreciationEntry',
        entity_id=period,
        actor_id=user_id,
        company_id=company_id,
        changes={
            'period': period,
            'posted_count': posted_count,
            'skipped_count': skipped_count,
            'total_posted': str(total_posted),
        },
    )

    try:
        db.commit()
    except Exception:
        db.rollback()
        raise

    return BatchDepreciationResult(
        period=period,
        processed_count=processed_count,
        posted_count=posted_count,
        skipped_count=skipped_count,
        total_depreciation_posted=total_posted,
        posted_asset_ids=posted_asset_ids,
        skipped=skipped_summary,
    )


def dispose_asset(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    payload: AssetDisposalCreate,
    user_id: UUID,
) -> AssetDisposal:
    """Authoritative asset retirement/disposal workflow with cutoff enforcement and gain/loss calculation."""
    # Tier 1: AccountingPeriod (FOR NO KEY UPDATE)
    disposal_cutoff_period = payload.disposal_date.strftime('%Y-%m')
    assert_period_open(db, company_id, disposal_cutoff_period)

    # Tier 2: Asset (FOR NO KEY UPDATE — compatible with FK FOR KEY SHARE checks)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status == 'reversed':
        raise HTTPException(status_code=409, detail='Cannot dispose a reversed asset')
    if asset.status == 'disposed':
        raise HTTPException(status_code=409, detail='Asset is already disposed')

    # Guard: Active assignment must be returned before disposal (tenant-scoped)
    active_assignment = db.scalar(
        select(AssetAssignment.id).where(
            AssetAssignment.company_id == company_id,
            AssetAssignment.asset_id == asset_id,
            AssetAssignment.status == 'active',
        )
    )
    if active_assignment is not None:
        raise HTTPException(
            status_code=409,
            detail='The asset has an active assignment. Return the asset before disposing.',
        )

    # Tier 3: AssetFinancial (FOR UPDATE)
    financial = db.scalar(
        select(AssetFinancial)
        .where(AssetFinancial.company_id == company_id, AssetFinancial.asset_id == asset_id)
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset)
        db.flush()

    # Disposal cutoff validation:
    future_posted = db.scalar(
        select(AssetDepreciationEntry.period).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.asset_id == asset_id,
            AssetDepreciationEntry.period > disposal_cutoff_period,
        )
    )
    if future_posted is not None:
        raise HTTPException(
            status_code=422,
            detail=f'Cannot dispose asset on {payload.disposal_date} because depreciation has already been posted for later period {future_posted}',
        )

    nbv_at_disposal = financial.current_book_value
    gain_loss = payload.sale_proceeds - nbv_at_disposal

    disposal = AssetDisposal(
        company_id=company_id,
        asset_id=asset_id,
        disposal_date=payload.disposal_date,
        disposal_reason=payload.disposal_reason,
        disposal_method=payload.disposal_method,
        sale_proceeds=payload.sale_proceeds,
        net_book_value_at_disposal=nbv_at_disposal,
        gain_loss=gain_loss,
        notes=payload.notes,
        disposed_by_id=user_id,
    )
    db.add(disposal)

    old_status = asset.status
    asset.status = 'disposed'
    financial.financial_status = 'disposed'

    record_history(db, asset, 'disposed', 'status', old_status, 'disposed')

    record_security_event(
        db,
        action='asset_disposed',
        entity_type='AssetDisposal',
        entity_id=str(disposal.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'asset_id': str(asset_id),
            'asset_number': asset.asset_number,
            'disposal_date': payload.disposal_date.isoformat(),
            'disposal_reason': payload.disposal_reason,
            'disposal_method': payload.disposal_method,
            'sale_proceeds': str(payload.sale_proceeds),
            'net_book_value_at_disposal': str(nbv_at_disposal),
            'gain_loss': str(gain_loss),
        },
    )

    db.commit()
    db.refresh(disposal)
    return disposal


def update_financial_profile(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialUpdate,
    user_id: UUID,
) -> AssetFinancial:
    """Updates financial profile, enforcing historical integrity if depreciation was already posted."""
    # Tier 2: Asset (FOR NO KEY UPDATE) before Tier 3: AssetFinancial (FOR UPDATE)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status in ('disposed', 'reversed'):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Cannot modify financial profile of a {asset.status} asset',
        )
    financial = db.scalar(
        select(AssetFinancial)
        .where(AssetFinancial.company_id == company_id, AssetFinancial.asset_id == asset_id)
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset)
        db.flush()
    if financial.financial_status == 'disposed':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Cannot modify financial profile of a disposed asset',
        )

    posted_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0

    updates = payload.model_dump(exclude_unset=True)
    if 'depreciation_method' in updates and updates['depreciation_method'] is not None:
        _assert_supported_depreciation_method(updates['depreciation_method'])

    if posted_count > 0:
        # Cannot modify core calculation parameters directly once depreciation has been posted
        disallowed_fields = {
            'capitalised_cost', 'useful_life_months', 'residual_value',
            'depreciation_start_date', 'currency', 'depreciation_method',
        }
        attempted = [k for k in updates if k in disallowed_fields and updates[k] != getattr(financial, k)]
        if attempted:
            raise HTTPException(
                status_code=409,
                detail=f'Cannot modify {", ".join(attempted)} directly because {posted_count} posted depreciation entries exist. Use prospective adjustment instead.',
            )

    cost = updates.get('capitalised_cost', financial.capitalised_cost)
    residual = updates.get('residual_value', financial.residual_value)
    if residual > cost:
        raise HTTPException(status_code=422, detail='Residual value cannot exceed capitalised cost')

    for field, val in updates.items():
        if val is not None:
            setattr(financial, field, val)

    financial.current_book_value = financial.capitalised_cost - financial.accumulated_depreciation
    if financial.financial_status != 'disposed':
        if financial.current_book_value <= financial.residual_value:
            financial.financial_status = 'fully_depreciated'
        else:
            financial.financial_status = 'active'

    db.commit()
    db.refresh(financial)
    return financial


def adjust_financial_profile(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialAdjust,
    user_id: UUID,
) -> AssetFinancial:
    """Prospective adjustment of useful life or residual value without rewriting historical posted entries."""
    # Tier 1: AccountingPeriod (block prospective estimate adjustments when current UTC period is closed)
    assert_period_open(db, company_id, datetime.now(timezone.utc).date().strftime('%Y-%m'))

    # Tier 2: Asset (FOR NO KEY UPDATE) before Tier 3: AssetFinancial (FOR UPDATE)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status in ('disposed', 'reversed'):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Cannot adjust financial profile of a {asset.status} asset',
        )
    financial = db.scalar(
        select(AssetFinancial)
        .where(AssetFinancial.company_id == company_id, AssetFinancial.asset_id == asset_id)
        .with_for_update()
    )
    if financial is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if financial.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot adjust financial profile of a disposed asset')

    posted_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0

    effective_useful_life = (
        payload.useful_life_months
        if payload.useful_life_months is not None
        else financial.useful_life_months
    )
    effective_residual = (
        payload.residual_value
        if payload.residual_value is not None
        else financial.residual_value
    )

    if effective_useful_life < posted_count:
        raise HTTPException(
            status_code=422,
            detail=f'Useful life ({effective_useful_life} months) cannot be less than already posted periods ({posted_count})',
        )
    if effective_residual > financial.current_book_value:
        raise HTTPException(
            status_code=422,
            detail=f'Revised residual value ({effective_residual}) cannot exceed current net book value ({financial.current_book_value})',
        )

    # FIN-01 boundary: never allow useful_life_months == posted_count while depreciable basis remains
    remaining_depreciable_basis = financial.current_book_value - effective_residual
    if effective_useful_life == posted_count and remaining_depreciable_basis > Decimal('0.00'):
        raise HTTPException(
            status_code=422,
            detail=(
                f'Cannot set useful life ({effective_useful_life} months) equal to already posted periods ({posted_count}) '
                f'while depreciable basis remains (current book value {financial.current_book_value} exceeds residual value {effective_residual}). '
                f'Keep at least {posted_count + 1} months of useful life or revise residual value to {financial.current_book_value}.'
            ),
        )

    changes = {}
    if payload.useful_life_months is not None:
        changes['useful_life_months'] = {'old': financial.useful_life_months, 'new': payload.useful_life_months}
        financial.useful_life_months = payload.useful_life_months

    if payload.residual_value is not None:
        changes['residual_value'] = {'old': str(financial.residual_value), 'new': str(payload.residual_value)}
        financial.residual_value = payload.residual_value

    # FIN-01: Keep financial_status consistent after prospective estimate changes
    old_status = financial.financial_status
    if remaining_depreciable_basis <= Decimal('0.00'):
        financial.financial_status = 'fully_depreciated'
    else:
        financial.financial_status = 'active'
    if financial.financial_status != old_status:
        changes['financial_status'] = {'old': old_status, 'new': financial.financial_status}

    record_security_event(
        db,
        action='asset_financial_adjusted',
        entity_type='AssetFinancial',
        entity_id=str(financial.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'asset_id': str(asset_id),
            'notes': payload.notes,
            **changes,
        },
    )

    db.commit()
    db.refresh(financial)
    return financial

