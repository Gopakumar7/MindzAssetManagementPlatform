"""Fixed Asset Financial Lifecycle Service.

Canonical 4-Tier PostgreSQL Lock Order (aligned with Workstream C & Stage 1 CP2):
  Tier 0: AssetBook (FOR KEY SHARE for financial mutations/periods/policies; FOR UPDATE for book config)
  Tier 1: AccountingPeriod (FOR SHARE for posting/mutations; FOR UPDATE for close/reopen)
  Tier 2: Asset (ORDER BY Asset.id ASC, FOR NO KEY UPDATE — allows FK FOR KEY SHARE checks)
  Tier 3: AssetFinancial (ORDER BY AssetFinancial.book_id ASC, AssetFinancial.asset_id ASC, FOR UPDATE)
"""

import calendar
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.audit import record_security_event
from app.currency_service import get_active_currency
from app.depreciation_calculator import quantize_amount
from app.security import emit_sod_denied
from app.models import (
    AccountingPeriod,
    Asset,
    AssetAssignment,
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    Company,
    CurrencyRegistry,
    LocalizationPack,
    User,
)
from app.schemas import (
    AccountingPeriodCustomCreate,
    AssetBookCreate,
    AssetBookUpdate,
    AssetCategoryFinancialPolicyDraftUpdate,
    AssetCategoryFinancialPolicyVersionCreate,
    AssetDisposalCreate,
    AssetFinancialAdjust,
    AssetFinancialCreate,
    AssetFinancialUpdate,
    BatchDepreciationResult,
    DepreciationScheduleItem,
)
from app.services import get_scoped, record_history


def resolve_company_book(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    *,
    require_active: bool = True,
    lock_mode: str | None = None,
) -> AssetBook:
    """Resolve and optionally lock an AssetBook belonging to company_id (Tier 0).

    Explicit book_id is mandatory (S1-CP4): implicit primary-book fallback is removed.
    Strictly enforces company ownership (404 on mismatch).
    """
    if book_id is None:
        raise ValueError('Explicit book_id is required')

    stmt = select(AssetBook).where(
        AssetBook.company_id == company_id,
        AssetBook.id == book_id,
    )

    if lock_mode == 'update':
        stmt = stmt.with_for_update()
    elif lock_mode == 'key_share':
        stmt = stmt.with_for_update(read=True, key_share=True)
    elif lock_mode == 'share':
        stmt = stmt.with_for_update(read=True)

    book = db.scalar(stmt)
    if book is None:
        raise HTTPException(status_code=404, detail='Accounting book not found in this company')
    if require_active and book.status != 'active':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Accounting book '{book.book_code}' is inactive",
        )
    return book


def list_asset_books(
    db: Session,
    company_id: UUID,
    *,
    allowed_book_ids: frozenset[UUID] | None = None,
    status_filter: str | None = None,
) -> list[AssetBook]:
    stmt = select(AssetBook).where(AssetBook.company_id == company_id)
    if allowed_book_ids is not None:
        if not allowed_book_ids:
            return []
        stmt = stmt.where(AssetBook.id.in_(allowed_book_ids))
    if status_filter:
        stmt = stmt.where(AssetBook.status == status_filter)
    return list(db.scalars(stmt.order_by(AssetBook.is_primary.desc(), AssetBook.book_code.asc())).all())


def create_asset_book(
    db: Session,
    company_id: UUID,
    payload: AssetBookCreate,
    user_id: UUID,
) -> AssetBook:
    currency = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == payload.currency))
    if currency is None or not currency.is_active:
        raise HTTPException(status_code=422, detail=f'Invalid or inactive currency: {payload.currency}')
    if payload.localization_pack_code is not None:
        pack = db.scalar(select(LocalizationPack).where(LocalizationPack.code == payload.localization_pack_code))
        if pack is None or not pack.is_active:
            raise HTTPException(
                status_code=422,
                detail=f'Invalid or inactive localization_pack_code: {payload.localization_pack_code}',
            )

    book = AssetBook(
        id=uuid4(),
        company_id=company_id,
        book_code=payload.book_code.strip(),
        name=payload.name.strip(),
        book_type=payload.book_type,
        accounting_framework=payload.accounting_framework,
        currency=payload.currency,
        fiscal_year_start_month=payload.fiscal_year_start_month,
        proration_mode=payload.proration_mode,
        localization_pack_code=payload.localization_pack_code,
        is_primary=payload.is_primary,
        status='active',
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
    )
    db.add(book)
    record_security_event(
        db,
        action='asset_book.created',
        entity_type='AssetBook',
        entity_id=str(book.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_code': book.book_code,
            'book_type': book.book_type,
            'currency': book.currency,
            'accounting_framework': book.accounting_framework,
            'is_primary': book.is_primary,
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Asset book code already exists or company already has a primary book',
        ) from exc
    db.refresh(book)
    return book


def update_asset_book(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    payload: AssetBookUpdate,
    user_id: UUID,
) -> AssetBook:
    updates = payload.model_dump(exclude_unset=True)
    # High-2: Enforce canonical parent-before-child lock order (Company -> AssetBook)
    # when synchronizing fiscal calendar fields, preventing AB-BA deadlocks with update_company_settings.
    company_row: Company | None = None
    if 'fiscal_year_start_month' in updates or 'proration_mode' in updates:
        company_row = db.scalar(select(Company).where(Company.id == company_id).with_for_update())

    # Tier 0 lock: FOR UPDATE on book config mutation
    book = resolve_company_book(db, company_id, book_id, require_active=False, lock_mode='update')
    if updates.get('status') == 'inactive' and book.is_primary:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Primary statutory book cannot be deactivated',
        )
    if 'effective_to' in updates and updates['effective_to'] is not None:
        if updates['effective_to'] < book.effective_from:
            raise HTTPException(status_code=422, detail='effective_to cannot precede effective_from')

    before = {k: str(getattr(book, k)) for k in updates}
    for key, val in updates.items():
        if val is not None or key == 'effective_to':
            setattr(book, key, val)
    # M-10: Keep Company legacy fiscal calendar fields synchronized with primary AssetBook
    if book.is_primary and company_row is not None:
        if updates.get('fiscal_year_start_month') is not None:
            company_row.fiscal_year_start_month = book.fiscal_year_start_month
        if updates.get('proration_mode') is not None:
            company_row.depreciation_proration_mode = book.proration_mode
    after = {k: str(getattr(book, k)) for k in updates}
    record_security_event(
        db,
        action='asset_book.updated',
        entity_type='AssetBook',
        entity_id=str(book.id),
        actor_id=user_id,
        company_id=company_id,
        changes={'before': before, 'after': after},
    )
    db.commit()
    db.refresh(book)
    return book


_COUNTRY_ACCOUNTING_TIMEZONES: dict[str, str] = {
    'IN': 'Asia/Kolkata',
    'AE': 'Asia/Dubai',
    'GB': 'Europe/London',
    'SG': 'Asia/Singapore',
    'US': 'America/New_York',
}


def _company_accounting_today(db: Session, company_id: UUID) -> date:
    """Resolve the authoritative local accounting date for the company's jurisdiction (W5REV-MED-03).

    Avoids UTC-vs-IST midnight boundary drift (e.g., 00:00-05:30 IST on the 1st of a new period
    resolving to the prior closed UTC date).
    """
    country_code = db.scalar(select(Company.country_code).where(Company.id == company_id)) or ''
    tz_name = _COUNTRY_ACCOUNTING_TIMEZONES.get(country_code.upper(), 'UTC')
    try:
        tz = ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        tz = timezone.utc
    return datetime.now(tz).date()


def assert_period_open(
    db: Session,
    company_id: UUID,
    period: str,
    *,
    book_id: UUID,
    target_date: date | None = None,
) -> AccountingPeriod | None:
    """Enforce book-scoped accounting period existence & open-state guard (Tier 1).

    Caller MUST hold Tier 0 AssetBook lock and supply explicit book_id.
    When `target_date` is provided (e.g. asset disposal), resolves the period by
    `start_date <= target_date <= end_date` first so custom/stub calendars (4-4-5,
    '2026-S1') are locked once at Tier 1 without lock-order inversion.
    Rejects ANY status != 'open' (both 'closed' and 'hard_locked').
    """
    if book_id is None:
        raise ValueError('Explicit book_id is required')
    resolved_book_id = book_id
    period_row: AccountingPeriod | None = None
    if target_date is not None:
        period_row = db.scalar(
            select(AccountingPeriod)
            .where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == resolved_book_id,
                AccountingPeriod.start_date <= target_date,
                AccountingPeriod.end_date >= target_date,
            )
            .with_for_update(read=True)
        )
    else:
        period_row = db.scalar(
            select(AccountingPeriod)
            .where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == resolved_book_id,
                AccountingPeriod.period == period,
            )
            .with_for_update(read=True)
        )
    if period_row is not None:
        if period_row.status != 'open':
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Accounting period {period_row.period} is {period_row.status} and cannot accept postings',
            )
        return period_row

    any_period = db.scalar(
        select(AccountingPeriod.id)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == resolved_book_id,
        )
        .limit(1)
    )
    if any_period is not None:
        ref = target_date.isoformat() if target_date is not None else period
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period for {ref} does not exist. Generate or open the accounting period before posting.',
        )
    return None


def generate_fiscal_year_periods(
    db: Session,
    company_id: UUID,
    fiscal_year_start_year: int,
    user_id: UUID,
    *,
    book_id: UUID,
) -> list[AccountingPeriod]:
    """Generate 12 contiguous monthly AccountingPeriod rows for a book's fiscal year."""
    # Tier 0: AssetBook (FOR UPDATE serializes concurrent FY generation on the same book;
    # no post-AssetBook lock on Company to preserve canonical Company -> AssetBook lock order).
    book = resolve_company_book(db, company_id, book_id, lock_mode='update')

    # M-10: AssetBook.fiscal_year_start_month is the single authoritative fiscal calendar source
    start_month = book.fiscal_year_start_month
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
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.period.in_(planned_keys),
        )
    ).all()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting periods already exist for {fy_label}: {", ".join(sorted(existing))}',
        )

    # L-3: Prevent date-range overlaps with any existing custom/stub periods in the same book
    fy_start = planned[0][1]
    fy_end = planned[-1][2]
    overlapping = db.scalar(
        select(AccountingPeriod.period).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.start_date <= fy_end,
            AccountingPeriod.end_date >= fy_start,
        ).limit(1)
    )
    if overlapping is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Generated FY {fy_label} overlaps existing accounting period {overlapping}',
        )

    created: list[AccountingPeriod] = []
    for period_key, start_dt, end_dt in planned:
        row = AccountingPeriod(
            company_id=company_id,
            book_id=book.id,
            fiscal_year_label=fy_label,
            period=period_key,
            period_type='monthly',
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
            'book_id': str(book.id),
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


def create_custom_accounting_period(
    db: Session,
    company_id: UUID,
    payload: AccountingPeriodCustomCreate,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AccountingPeriod:
    """Create a book-scoped custom or stub fiscal period with strict non-overlap enforcement (L-3)."""
    # Tier 0: AssetBook (FOR UPDATE serializes concurrent period creation on the same book)
    book = resolve_company_book(db, company_id, book_id, lock_mode='update')

    clean_period = payload.period.strip()
    existing_key = db.scalar(
        select(AccountingPeriod.id).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.period == clean_period,
        )
    )
    if existing_key is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {clean_period} already exists in this book',
        )

    overlapping = db.scalar(
        select(AccountingPeriod.period).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.start_date <= payload.end_date,
            AccountingPeriod.end_date >= payload.start_date,
        ).limit(1)
    )
    if overlapping is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Period date range [{payload.start_date}, {payload.end_date}] overlaps existing period {overlapping}',
        )

    row = AccountingPeriod(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        fiscal_year_label=payload.fiscal_year_label.strip(),
        period=payload.period.strip(),
        period_type=payload.period_type,
        start_date=payload.start_date,
        end_date=payload.end_date,
        status='open',
    )
    db.add(row)
    record_security_event(
        db,
        action='accounting_period_custom_created',
        entity_type='AccountingPeriod',
        entity_id=str(row.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'fiscal_year_label': row.fiscal_year_label,
            'period': row.period,
            'period_type': row.period_type,
            'start_date': row.start_date.isoformat(),
            'end_date': row.end_date.isoformat(),
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        err_msg = str(exc.orig) if getattr(exc, 'orig', None) is not None else str(exc)
        if 'ex_accounting_periods_no_overlap' in err_msg:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f'Period date range [{payload.start_date}, {payload.end_date}] overlaps an existing '
                    f'accounting period in book {book.book_code}'
                ),
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {clean_period} conflicts with an existing period',
        ) from exc
    db.refresh(row)
    return row


def list_accounting_periods(
    db: Session,
    company_id: UUID,
    fiscal_year_label: str | None = None,
    status_filter: str | None = None,
    *,
    book_id: UUID,
) -> list[AccountingPeriod]:
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    stmt = select(AccountingPeriod).where(
        AccountingPeriod.company_id == company_id,
        AccountingPeriod.book_id == book.id,
    )
    if fiscal_year_label:
        stmt = stmt.where(AccountingPeriod.fiscal_year_label == fiscal_year_label)
    if status_filter:
        stmt = stmt.where(AccountingPeriod.status == status_filter)
    return list(db.scalars(stmt.order_by(AccountingPeriod.start_date.asc(), AccountingPeriod.period.asc())).all())


def close_accounting_period(
    db: Session,
    company_id: UUID,
    period_id: UUID,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AccountingPeriod:
    # Tier 0: AssetBook (FOR KEY SHARE) before Tier 1: AccountingPeriod (FOR UPDATE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    period_row = db.scalar(
        select(AccountingPeriod)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.id == period_id,
        )
        .with_for_update()
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status != 'open':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {period_row.period} is already {period_row.status}',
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
            'book_id': str(book.id),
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
    *,
    book_id: UUID,
    can_clear_hard_lock: bool = True,
) -> AccountingPeriod:
    cleaned_reason = (reason or '').strip()
    if not cleaned_reason:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='Reopen reason must not be blank',
        )

    # Tier 0: AssetBook (FOR KEY SHARE) before Tier 1: AccountingPeriod (FOR UPDATE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    period_row = db.scalar(
        select(AccountingPeriod)
        .where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.id == period_id,
        )
        .with_for_update()
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status != 'closed':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {period_row.period} is {period_row.status} and cannot be reopened',
        )
    if period_row.hard_lock_requested_by_id is not None and not can_clear_hard_lock:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Reopening a period with a pending hard-lock request requires finance.period.hard_lock permission',
        )

    prior_hl_req = period_row.hard_lock_requested_by_id
    prior_hl_reason = period_row.hard_lock_reason
    prior_hl_audit_ref = period_row.audit_issue_reference

    period_row.status = 'open'
    period_row.reopened_by_id = user_id
    period_row.reopened_at = datetime.now(timezone.utc)
    period_row.reopen_reason = cleaned_reason
    # RG-MED-01: Clear any unapproved pending hard-lock request so the reopened period can be cleanly re-closed
    period_row.hard_lock_requested_by_id = None
    period_row.hard_lock_reason = None
    period_row.audit_issue_reference = None

    audit_changes: dict = {
        'book_id': str(book.id),
        'period': period_row.period,
        'fiscal_year_label': period_row.fiscal_year_label,
        'status': 'open',
        'reason': cleaned_reason,
    }
    if prior_hl_req is not None:
        audit_changes['cleared_hard_lock_requested_by_id'] = str(prior_hl_req)
        audit_changes['cleared_hard_lock_reason'] = prior_hl_reason
        audit_changes['cleared_audit_issue_reference'] = prior_hl_audit_ref

    record_security_event(
        db,
        action='accounting_period_reopened',
        entity_type='AccountingPeriod',
        entity_id=str(period_row.id),
        actor_id=user_id,
        company_id=company_id,
        changes=audit_changes,
    )
    db.commit()
    db.refresh(period_row)
    return period_row


def _policy_snapshot(policy: AssetCategoryFinancialPolicy) -> dict:
    return {
        'version_number': policy.version_number,
        'effective_from': policy.effective_from.isoformat(),
        'effective_to': policy.effective_to.isoformat() if policy.effective_to else None,
        'status': policy.status,
        'is_fixed_asset_class': policy.is_fixed_asset_class,
        'depreciation_method': policy.depreciation_method,
        'useful_life_months': policy.useful_life_months,
        'residual_value_percent': str(policy.residual_value_percent),
        'capitalization_threshold': str(policy.capitalization_threshold),
        'wdv_annual_rate': str(policy.wdv_annual_rate) if policy.wdv_annual_rate is not None else None,
        'asset_gl_code': policy.asset_gl_code,
        'accum_depr_gl_code': policy.accum_depr_gl_code,
        'depr_expense_gl_code': policy.depr_expense_gl_code,
        'change_reason': policy.change_reason,
    }


def list_category_financial_policies(
    db: Session,
    company_id: UUID,
    *,
    book_id: UUID,
) -> list[AssetCategoryFinancialPolicy]:
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    return list(
        db.scalars(
            select(AssetCategoryFinancialPolicy)
            .where(
                AssetCategoryFinancialPolicy.company_id == company_id,
                AssetCategoryFinancialPolicy.book_id == book.id,
                AssetCategoryFinancialPolicy.status == 'active',
            )
            .order_by(AssetCategoryFinancialPolicy.category_id.asc())
        ).all()
    )


def get_category_financial_policy(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    *,
    book_id: UUID,
) -> AssetCategoryFinancialPolicy:
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    get_scoped(db, AssetCategory, company_id, category_id, 'AssetCategory')
    policy = db.scalar(
        select(AssetCategoryFinancialPolicy).where(
            AssetCategoryFinancialPolicy.company_id == company_id,
            AssetCategoryFinancialPolicy.book_id == book.id,
            AssetCategoryFinancialPolicy.category_id == category_id,
            AssetCategoryFinancialPolicy.status == 'active',
        )
    )
    if policy is None:
        raise HTTPException(status_code=404, detail='Asset category financial policy is not configured')
    return policy


def list_category_policy_versions(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    *,
    book_id: UUID,
) -> list[AssetCategoryFinancialPolicy]:
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    get_scoped(db, AssetCategory, company_id, category_id, 'AssetCategory')
    return list(
        db.scalars(
            select(AssetCategoryFinancialPolicy)
            .where(
                AssetCategoryFinancialPolicy.company_id == company_id,
                AssetCategoryFinancialPolicy.book_id == book.id,
                AssetCategoryFinancialPolicy.category_id == category_id,
            )
            .order_by(AssetCategoryFinancialPolicy.version_number.desc())
        ).all()
    )


def resolve_effective_category_policy(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    as_of_date: date,
    *,
    book_id: UUID,
) -> AssetCategoryFinancialPolicy:
    """Deterministically resolve the single active or historical superseded policy covering as_of_date."""
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    get_scoped(db, AssetCategory, company_id, category_id, 'AssetCategory')
    matches = list(
        db.scalars(
            select(AssetCategoryFinancialPolicy)
            .where(
                AssetCategoryFinancialPolicy.company_id == company_id,
                AssetCategoryFinancialPolicy.book_id == book.id,
                AssetCategoryFinancialPolicy.category_id == category_id,
                AssetCategoryFinancialPolicy.status.in_(('active', 'superseded')),
                AssetCategoryFinancialPolicy.effective_from <= as_of_date,
                (
                    AssetCategoryFinancialPolicy.effective_to.is_(None)
                    | (AssetCategoryFinancialPolicy.effective_to >= as_of_date)
                ),
            )
            .order_by(AssetCategoryFinancialPolicy.version_number.desc())
        ).all()
    )
    if not matches:
        raise HTTPException(
            status_code=404,
            detail=f'No effective financial policy found for category on {as_of_date.isoformat()}',
        )
    if len(matches) > 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Ambiguous overlapping policy versions detected on {as_of_date.isoformat()}',
        )
    return matches[0]


def create_category_policy_version(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyVersionCreate,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AssetCategoryFinancialPolicy:
    """Create a new draft financial policy version scoped by (company_id, book_id, category_id, version_number)."""
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')
    category = db.scalar(
        select(AssetCategory)
        .where(AssetCategory.company_id == company_id, AssetCategory.id == category_id)
        .with_for_update(key_share=True)
    )
    if category is None:
        raise HTTPException(status_code=404, detail='AssetCategory not found')

    max_ver = db.scalar(
        select(func.max(AssetCategoryFinancialPolicy.version_number)).where(
            AssetCategoryFinancialPolicy.company_id == company_id,
            AssetCategoryFinancialPolicy.book_id == book.id,
            AssetCategoryFinancialPolicy.category_id == category_id,
        )
    ) or 0

    policy = AssetCategoryFinancialPolicy(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        category_id=category_id,
        version_number=max_ver + 1,
        effective_from=payload.effective_from,
        effective_to=payload.effective_to,
        status='draft',
        is_fixed_asset_class=payload.is_fixed_asset_class,
        depreciation_method=payload.depreciation_method,
        useful_life_months=payload.useful_life_months,
        residual_value_percent=payload.residual_value_percent,
        capitalization_threshold=payload.capitalization_threshold,
        wdv_annual_rate=payload.wdv_annual_rate,
        asset_gl_code=payload.asset_gl_code,
        accum_depr_gl_code=payload.accum_depr_gl_code,
        depr_expense_gl_code=payload.depr_expense_gl_code,
        created_by_id=user_id,
        change_reason=payload.change_reason,
    )
    db.add(policy)
    record_security_event(
        db,
        action='category_financial_policy_version_created',
        entity_type='AssetCategoryFinancialPolicy',
        entity_id=str(policy.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'category_id': str(category_id),
            'after': _policy_snapshot(policy),
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Policy version conflict; retry',
        ) from exc
    db.refresh(policy)
    return policy


def update_draft_policy_version(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    version_id: UUID,
    payload: AssetCategoryFinancialPolicyDraftUpdate,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AssetCategoryFinancialPolicy:
    """Update a draft policy version; strictly rejects active or superseded versions (409)."""
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')
    policy = db.scalar(
        select(AssetCategoryFinancialPolicy)
        .where(
            AssetCategoryFinancialPolicy.company_id == company_id,
            AssetCategoryFinancialPolicy.book_id == book.id,
            AssetCategoryFinancialPolicy.category_id == category_id,
            AssetCategoryFinancialPolicy.id == version_id,
        )
        .with_for_update()
    )
    if policy is None:
        raise HTTPException(status_code=404, detail='Policy version not found')
    if policy.status != 'draft':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot modify a '{policy.status}' financial policy version; create a new version instead",
        )

    updates = payload.model_dump(exclude_unset=True)
    eff_method = updates.get('depreciation_method', policy.depreciation_method)
    eff_wdv = updates['wdv_annual_rate'] if 'wdv_annual_rate' in updates else policy.wdv_annual_rate
    if eff_method == 'straight_line' and eff_wdv is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='wdv_annual_rate must be null when depreciation_method is straight_line',
        )
    eff_from = updates.get('effective_from', policy.effective_from)
    eff_to = updates['effective_to'] if 'effective_to' in updates else policy.effective_to
    if eff_to is not None and eff_to < eff_from:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail='effective_to cannot precede effective_from',
        )

    before = _policy_snapshot(policy)
    for field, val in updates.items():
        if val is not None or field in ('effective_to', 'wdv_annual_rate', 'asset_gl_code', 'accum_depr_gl_code', 'depr_expense_gl_code', 'change_reason'):
            setattr(policy, field, val)
    # Maker-checker integrity: modifying a draft makes the editor the maker so they cannot self-approve their own edits
    policy.created_by_id = user_id

    record_security_event(
        db,
        action='category_financial_policy_draft_updated',
        entity_type='AssetCategoryFinancialPolicy',
        entity_id=str(policy.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'category_id': str(category_id),
            'before': before,
            'after': _policy_snapshot(policy),
        },
    )
    db.commit()
    db.refresh(policy)
    return policy


def activate_category_policy_version(
    db: Session,
    company_id: UUID,
    category_id: UUID,
    version_id: UUID,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AssetCategoryFinancialPolicy:
    """Atomically activate a draft policy version and supersede any prior active version.

    Enforces Segregation of Duties maker-checker (`approved_by_id != created_by_id`).
    """
    # Tier 0: AssetBook (FOR KEY SHARE) + AssetCategory (FOR NO KEY UPDATE) serializes concurrent activations
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')
    category = db.scalar(
        select(AssetCategory)
        .where(AssetCategory.company_id == company_id, AssetCategory.id == category_id)
        .with_for_update(key_share=True)
    )
    if category is None:
        raise HTTPException(status_code=404, detail='AssetCategory not found')

    # Lock all versions for this (company, book, category) in deterministic version order
    versions = list(
        db.scalars(
            select(AssetCategoryFinancialPolicy)
            .where(
                AssetCategoryFinancialPolicy.company_id == company_id,
                AssetCategoryFinancialPolicy.book_id == book.id,
                AssetCategoryFinancialPolicy.category_id == category_id,
            )
            .order_by(AssetCategoryFinancialPolicy.version_number.asc())
            .with_for_update()
        ).all()
    )
    target = next((v for v in versions if v.id == version_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail='Policy version not found')
    if target.status != 'draft':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only 'draft' policy versions can be activated (current status: '{target.status}')",
        )
    if target.created_by_id is None or target.created_by_id == user_id:
        emit_sod_denied(
            db,
            actor_id=user_id,
            company_id=company_id,
            control_name='policy_activation_maker_checker',
            resource_type='AssetCategoryFinancialPolicy',
            resource_id=str(target.id),
            attempted_action='policy_version.activate',
            denial_reason='maker_cannot_approve_own_policy_version',
            maker_id=target.created_by_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Maker-checker violation: policy creator cannot approve/activate their own policy version',
        )

    current_active = next((v for v in versions if v.status == 'active'), None)
    if current_active is not None:
        if target.effective_from <= current_active.effective_from:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f'New policy effective_from ({target.effective_from.isoformat()}) must be strictly after '
                    f'current active effective_from ({current_active.effective_from.isoformat()})'
                ),
            )
        # High-3: Never retroactively extend a bounded active policy's effective_to
        if current_active.effective_to is None or current_active.effective_to >= target.effective_from:
            current_active.effective_to = target.effective_from - timedelta(days=1)
        current_active.status = 'superseded'

    # Ensure zero effective-date overlap against any superseded versions
    for hist in versions:
        if hist.id == target.id or hist.status != 'superseded':
            continue
        hist_end = hist.effective_to
        target_end = target.effective_to
        overlaps = (hist_end is None or target.effective_from <= hist_end) and (
            target_end is None or hist.effective_from <= target_end
        )
        if overlaps:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Policy effective range overlaps superseded version {hist.version_number}',
            )

    # Flush supersession before activating target so partial unique index on status='active' is satisfied
    db.flush()

    target.status = 'active'
    target.approved_by_id = user_id
    target.approved_at = datetime.now(timezone.utc)

    record_security_event(
        db,
        action='category_financial_policy_version_activated',
        entity_type='AssetCategoryFinancialPolicy',
        entity_id=str(target.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'category_id': str(category_id),
            'superseded_version_id': str(current_active.id) if current_active else None,
            'superseded_version_number': current_active.version_number if current_active else None,
            'after': _policy_snapshot(target),
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Concurrent policy activation conflict; refresh and retry',
        ) from exc
    db.refresh(target)
    return target


def calculate_monthly_depreciation(
    capitalised_cost: Decimal,
    residual_value: Decimal,
    useful_life_months: int,
    currency_scale: int = 2,
) -> Decimal:
    """Calculates straight-line monthly depreciation with decimal safety and ISO-4217 ROUND_HALF_UP."""
    if useful_life_months <= 0:
        return quantize_amount(Decimal('0'), currency_scale)
    basis = capitalised_cost - residual_value
    if basis <= Decimal('0.00'):
        return quantize_amount(Decimal('0'), currency_scale)
    monthly = basis / Decimal(useful_life_months)
    return quantize_amount(monthly, currency_scale)


def allocate_next_ledger_sequence(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
) -> int:
    """Allocate next monotonic per-(company, book, asset) ledger_sequence under Tier 3 lock."""
    max_seq = db.scalar(
        select(func.coalesce(func.max(AssetDepreciationEntry.ledger_sequence), 0)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book_id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0
    return int(max_seq) + 1


def get_or_create_financial(
    db: Session,
    company_id: UUID,
    asset: Asset,
    defaults: AssetFinancialCreate | None = None,
    *,
    book_id: UUID,
    flush: bool = True,
) -> AssetFinancial:
    """Retrieves existing book-scoped financial profile or creates a default one."""
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset.id,
        )
    )
    if financial is not None:
        return financial

    if defaults is not None:
        cost = defaults.capitalised_cost
        currency = defaults.currency
        tx_currency = defaults.transaction_currency
        tx_cost = defaults.transaction_cost
        hist_fx = defaults.historical_fx_rate
        fx_date = defaults.fx_rate_date
        fx_source = defaults.fx_rate_source
        method = defaults.depreciation_method
        useful_life = defaults.useful_life_months
        residual = defaults.residual_value
        start_date = defaults.depreciation_start_date
    else:
        cost = Decimal(str(asset.acquisition_cost)) if asset.acquisition_cost is not None else Decimal('0.00')
        currency = book.currency
        tx_currency = None
        tx_cost = None
        hist_fx = None
        fx_date = None
        fx_source = None
        method = 'straight_line'
        useful_life = 36
        residual = Decimal('0.00')
        start_date = asset.acquisition_date or date.today()

    if tx_currency is not None:
        cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == tx_currency))
        if cur_row is None or not cur_row.is_active:
            raise HTTPException(status_code=422, detail=f'Invalid or inactive transaction_currency: {tx_currency}')

    financial_status = 'disposed' if asset.status == 'disposed' else ('fully_depreciated' if cost <= residual else 'active')

    financial = AssetFinancial(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        asset_id=asset.id,
        capitalised_cost=cost,
        currency=currency,
        transaction_currency=tx_currency,
        transaction_cost=tx_cost,
        historical_fx_rate=hist_fx,
        fx_rate_date=fx_date,
        fx_rate_source=fx_source,
        depreciation_method=method,
        useful_life_months=useful_life,
        residual_value=residual,
        depreciation_start_date=start_date,
        available_for_use_date=start_date,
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
            detail=f"Legacy FA-1 endpoint supports straight_line only (got '{method}'); use Stage 2 depreciation runs for WDV",
        )


def calculate_depreciation_schedule(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    *,
    book_id: UUID,
) -> list[DepreciationScheduleItem]:
    """Generates the straight-line monthly depreciation schedule (posted and projected entries)."""
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    get_scoped(db, Asset, company_id, asset_id, 'Asset')
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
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
                AssetDepreciationEntry.book_id == book.id,
                AssetDepreciationEntry.asset_id == asset_id,
            )
            .order_by(AssetDepreciationEntry.period.asc())
        ).all()
    }

    schedule: list[DepreciationScheduleItem] = []
    depreciable_basis = financial.capitalised_cost - financial.residual_value
    remaining_pending_months = max(0, financial.useful_life_months - len(posted_entries))
    remaining_basis_after_posted = max(Decimal('0.00'), depreciable_basis - financial.accumulated_depreciation)
    cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == book.currency))
    cur_scale = cur_row.minor_unit_scale if cur_row is not None else 2
    prospective_monthly_rate = (
        quantize_amount(remaining_basis_after_posted / Decimal(remaining_pending_months), cur_scale)
        if remaining_pending_months > 0 and remaining_basis_after_posted > Decimal('0.00')
        else quantize_amount(Decimal('0'), cur_scale)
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
    currency_scale: int = 2,
) -> tuple[Decimal, Decimal, Decimal]:
    """Helper calculating prospective (period_amount, accumulated_after, book_value_after)."""
    _assert_supported_depreciation_method(financial.depreciation_method)
    depreciable_basis = financial.capitalised_cost - financial.residual_value
    remaining_basis = depreciable_basis - financial.accumulated_depreciation
    if remaining_basis <= Decimal('0.00'):
        return quantize_amount(Decimal('0'), currency_scale), financial.accumulated_depreciation, financial.current_book_value

    remaining_months = financial.useful_life_months - posted_count
    if remaining_months <= 0:
        return quantize_amount(Decimal('0'), currency_scale), financial.accumulated_depreciation, financial.current_book_value

    monthly = quantize_amount(remaining_basis / Decimal(remaining_months), currency_scale)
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
    *,
    book_id: UUID,
) -> AssetDepreciationEntry:
    """Authoritative service for posting depreciation on a single asset in a specific book."""
    clean_period = (period or '').strip()
    if not clean_period:
        raise HTTPException(status_code=422, detail='Period label is required')

    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    # Tier 1: AccountingPeriod (FOR SHARE) — authoritative start_date / end_date (W5REV-MED-02)
    period_row = assert_period_open(db, company_id, clean_period, book_id=book.id)
    if period_row is not None:
        period_start = period_row.start_date
        period_end = period_row.end_date
    else:
        try:
            parts = clean_period.split('-')
            year = int(parts[0])
            month = int(parts[1])
            if not (1 <= month <= 12):
                raise ValueError()
        except (ValueError, IndexError):
            raise HTTPException(status_code=422, detail='Period must be formatted as YYYY-MM when no accounting periods are configured')
        days_in_month = calendar.monthrange(year, month)[1]
        period_start = date(year, month, 1)
        period_end = date(year, month, days_in_month)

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
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset, book_id=book.id)
        db.flush()

    # Boundary check 1: Period cannot be earlier than start date
    start_period = financial.depreciation_start_date.strftime('%Y-%m')
    if period < start_period:
        raise HTTPException(
            status_code=422,
            detail=f'Cannot post depreciation for period {period} prior to depreciation start date {financial.depreciation_start_date}',
        )

    # Boundary check 2: Disposal cutoff (FIN-04 — approved disposals only; pending requests do not retire the asset)
    disposal = db.scalar(
        select(AssetDisposal).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
            AssetDisposal.approval_status == 'approved',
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

    # Boundary check 3: Duplicate posting prevention (per book)
    existing = db.scalar(
        select(AssetDepreciationEntry.id).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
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
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0
    if posted_count >= financial.useful_life_months:
        raise HTTPException(
            status_code=422,
            detail=f'Asset has reached the end of its useful life ({financial.useful_life_months} months)',
        )

    cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == book.currency))
    cur_scale = cur_row.minor_unit_scale if cur_row is not None else 2
    period_amount, accum_after, book_val_after = _calculate_period_depreciation(financial, posted_count, currency_scale=cur_scale)
    period_row = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.period == period,
        )
    )
    next_seq = allocate_next_ledger_sequence(db, company_id, book.id, asset_id)

    entry = AssetDepreciationEntry(
        company_id=company_id,
        book_id=book.id,
        asset_id=asset_id,
        accounting_period_id=period_row.id if period_row is not None else None,
        ledger_sequence=next_seq,
        entry_type='normal',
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
            'book_id': str(book.id),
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
    *,
    book_id: UUID,
) -> BatchDepreciationResult:
    """Authoritative service for posting batch monthly depreciation with transaction atomicity.

    Lock order:
      Tier 0: AssetBook (FOR KEY SHARE)
      Tier 1: AccountingPeriod (FOR SHARE)
      Tier 2: Asset (id ASC, FOR NO KEY UPDATE)
      Tier 3: AssetFinancial (book_id ASC, asset_id ASC, FOR UPDATE)
    """
    clean_period = (period or '').strip()
    if not clean_period:
        raise HTTPException(status_code=422, detail='Period label is required')

    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    # Tier 1: AccountingPeriod (FOR SHARE) — authoritative start_date / end_date (W5REV-MED-02)
    period_row = assert_period_open(db, company_id, clean_period, book_id=book.id)
    if period_row is not None:
        period_start = period_row.start_date
        period_end = period_row.end_date
    else:
        try:
            parts = clean_period.split('-')
            year = int(parts[0])
            month = int(parts[1])
            if not (1 <= month <= 12):
                raise ValueError()
        except (ValueError, IndexError):
            raise HTTPException(status_code=422, detail='Period must be formatted as YYYY-MM when no accounting periods are configured')
        days_in_month = calendar.monthrange(year, month)[1]
        period_start = date(year, month, 1)
        period_end = date(year, month, days_in_month)

    # Identify candidate asset IDs in deterministic ascending Asset.id order (respecting site scope)
    asset_id_stmt = (
        select(AssetFinancial.asset_id)
        .join(
            Asset,
            (Asset.company_id == AssetFinancial.company_id) & (Asset.id == AssetFinancial.asset_id),
        )
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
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
        # Tier 3: Lock AssetFinancial rows SECOND in ascending (book_id, asset_id) order (FOR UPDATE)
        candidates = list(
            db.scalars(
                select(AssetFinancial)
                .where(
                    AssetFinancial.company_id == company_id,
                    AssetFinancial.book_id == book.id,
                    AssetFinancial.asset_id.in_(list(locked_assets.keys())),
                    AssetFinancial.financial_status == 'active',
                )
                .order_by(AssetFinancial.book_id.asc(), AssetFinancial.asset_id.asc())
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

        # Check disposal cutoff (FIN-04: exclude assets with approved disposals only)
        disposal = db.scalar(
            select(AssetDisposal).where(
                AssetDisposal.company_id == company_id,
                AssetDisposal.book_id == book.id,
                AssetDisposal.asset_id == fin.asset_id,
                AssetDisposal.approval_status == 'approved',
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
                AssetDepreciationEntry.book_id == book.id,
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
                AssetDepreciationEntry.book_id == book.id,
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

        cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == book.currency))
        cur_scale = cur_row.minor_unit_scale if cur_row is not None else 2
        period_amount, accum_after, book_val_after = _calculate_period_depreciation(fin, posted_entries_count, currency_scale=cur_scale)
        period_row = db.scalar(
            select(AccountingPeriod).where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == book.id,
                AccountingPeriod.period == period,
            )
        )
        next_seq = allocate_next_ledger_sequence(db, company_id, book.id, fin.asset_id)

        entry = AssetDepreciationEntry(
            company_id=company_id,
            book_id=book.id,
            asset_id=fin.asset_id,
            accounting_period_id=period_row.id if period_row is not None else None,
            ledger_sequence=next_seq,
            entry_type='normal',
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
            'book_id': str(book.id),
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


def _post_disposal_pro_rata_depreciation(
    db: Session,
    *,
    company_id: UUID,
    book: AssetBook,
    asset_id: UUID,
    financial: AssetFinancial,
    disposal_date: date,
    user_id: UUID,
    disp_period: AccountingPeriod | None,
    all_asset_entries: list[AssetDepreciationEntry],
    reversed_ids: set[UUID],
    active_deprec_entries: list[AssetDepreciationEntry],
) -> None:
    """AD-09: Post partial-period pro-rata disposal depreciation when book is pro_rata_daily,
    an open AccountingPeriod covers disposal_date (already resolved & locked FOR SHARE at Tier 1),
    asset is not HFS-suspended, and the disposal period has not yet been posted.
    """
    afu_date = financial.available_for_use_date or financial.depreciation_start_date
    if not (
        book.proration_mode == 'pro_rata_daily'
        and not financial.hfs_depreciation_suspended
        and financial.current_book_value > financial.residual_value
        and disposal_date >= afu_date
    ):
        return

    if disp_period is None:
        return
    if disp_period.status != 'open':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Accounting period {disp_period.period} is {disp_period.status} and cannot accept disposal pro-rata depreciation',
        )
    already_posted_disp_period = any(
        e.period == disp_period.period and e.entry_type == 'normal' for e in active_deprec_entries
    )
    if already_posted_disp_period:
        return

    from app.depreciation_calculator import PeriodSpec, calculate_period_depreciation, fiscal_year_bounds

    cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == book.currency))
    cur_scale = cur_row.minor_unit_scale if cur_row is not None else 2
    fy_start, _ = fiscal_year_bounds(disp_period.start_date, book.fiscal_year_start_month)
    effective_entries = [
        e for e in all_asset_entries
        if e.entry_type in ('normal', 'catch_up', 'legal_recast') and e.id not in reversed_ids
    ]
    prior_fy_accum = sum((e.depreciation_amount for e in effective_entries if e.period_end_date < fy_start), Decimal('0'))
    fy_opening_nbv = financial.capitalised_cost - prior_fy_accum
    disp_res = calculate_period_depreciation(
        method=financial.depreciation_method,
        proration_mode='pro_rata_daily',
        currency_code=book.currency,
        currency_scale=cur_scale,
        capitalised_cost=financial.capitalised_cost,
        residual_value=financial.residual_value,
        useful_life_months=financial.useful_life_months,
        available_for_use_date=afu_date,
        accumulated_depreciation=financial.accumulated_depreciation,
        period_spec=PeriodSpec(
            period=disp_period.period,
            start_date=disp_period.start_date,
            end_date=disp_period.end_date,
        ),
        fy_start_month=book.fiscal_year_start_month,
        wdv_annual_rate=financial.wdv_annual_rate,
        fy_opening_nbv=fy_opening_nbv,
        cutoff_date=disposal_date,
        disposal_day_convention=book.disposal_day_convention,
    )
    if disp_res.depreciation_amount > Decimal('0'):
        next_seq = allocate_next_ledger_sequence(db, company_id, book.id, asset_id)
        db.add(
            AssetDepreciationEntry(
                id=uuid4(),
                company_id=company_id,
                book_id=book.id,
                asset_id=asset_id,
                accounting_period_id=disp_period.id,
                ledger_sequence=next_seq,
                entry_type='normal',
                period=disp_period.period,
                period_start_date=disp_period.start_date,
                period_end_date=disp_period.end_date,
                depreciation_amount=disp_res.depreciation_amount,
                accumulated_depreciation_after=disp_res.accumulated_depreciation_after,
                book_value_after=disp_res.closing_book_value,
                method=financial.depreciation_method,
                calculation_snapshot=disp_res.calculation_snapshot,
                posted_by_id=user_id,
                notes=f'Disposal pro-rata depreciation through {disposal_date.isoformat()} ({book.disposal_day_convention})',
            )
        )
        db.flush()
        financial.accumulated_depreciation = disp_res.accumulated_depreciation_after
        financial.current_book_value = disp_res.closing_book_value


def dispose_asset(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    payload: AssetDisposalCreate,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AssetDisposal:
    """Authoritative asset retirement/disposal workflow with cutoff enforcement, gain/loss calculation,
    and optional two-step maker-checker approval when Company.require_disposal_approval is True.
    """
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail='Company not found')
    require_approval = bool(company.require_disposal_approval)

    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    # Tier 1: AccountingPeriod (FOR SHARE) — resolved by date range once at Tier 1 (RGR-P0-01, RGR-P1-03)
    disposal_cutoff_period = payload.disposal_date.strftime('%Y-%m')
    disp_period = assert_period_open(
        db, company_id, disposal_cutoff_period, book_id=book.id, target_date=payload.disposal_date
    )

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

    if payload.transaction_currency is not None:
        cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == payload.transaction_currency))
        if cur_row is None or not cur_row.is_active:
            raise HTTPException(
                status_code=422,
                detail=f'Invalid or inactive transaction_currency: {payload.transaction_currency}',
            )

    # Tier 3: AssetFinancial (FOR UPDATE)
    financial = db.scalar(
        select(AssetFinancial)
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset, book_id=book.id)
        db.flush()

    existing_disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if existing_disposal is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='A disposal record already exists for this asset in this accounting book',
        )

    # REV-HIGH-06 / RGR-P1-03: Date-based disposal cutoff validation using ONLY active (unreversed) normal/catch_up entries
    all_asset_entries = list(
        db.scalars(
            select(AssetDepreciationEntry).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.book_id == book.id,
                AssetDepreciationEntry.asset_id == asset_id,
            )
        ).all()
    )
    reversed_ids = {e.reverses_entry_id for e in all_asset_entries if e.reverses_entry_id is not None}
    active_deprec_entries = [
        e for e in all_asset_entries
        if e.entry_type in ('normal', 'catch_up') and e.id not in reversed_ids
    ]
    cutoff_end_date = disp_period.end_date if disp_period is not None else payload.disposal_date
    future_active = [e.period for e in active_deprec_entries if e.period_start_date > cutoff_end_date]
    if future_active:
        raise HTTPException(
            status_code=422,
            detail=f'Cannot dispose asset on {payload.disposal_date} because depreciation has already been posted for later period {sorted(future_active)[0]}',
        )

    # RG-HIGH-01: Only post AD-09 pro-rata disposal depreciation immediately when single-step disposal
    # does NOT require maker-checker approval. When require_approval=True, pro-rata posting is deferred
    # to approve_asset_disposal() so unapproved requests never write irreversible ledger entries.
    if not require_approval:
        _post_disposal_pro_rata_depreciation(
            db,
            company_id=company_id,
            book=book,
            asset_id=asset_id,
            financial=financial,
            disposal_date=payload.disposal_date,
            user_id=user_id,
            disp_period=disp_period,
            all_asset_entries=all_asset_entries,
            reversed_ids=reversed_ids,
            active_deprec_entries=active_deprec_entries,
        )

    nbv_at_disposal = financial.current_book_value
    gain_loss = payload.sale_proceeds - nbv_at_disposal

    disposal = AssetDisposal(
        company_id=company_id,
        book_id=book.id,
        asset_id=asset_id,
        disposal_date=payload.disposal_date,
        disposal_reason=payload.disposal_reason,
        disposal_method=payload.disposal_method,
        sale_proceeds=payload.sale_proceeds,
        transaction_currency=payload.transaction_currency,
        transaction_proceeds=payload.transaction_proceeds,
        disposal_fx_rate=payload.disposal_fx_rate,
        net_book_value_at_disposal=nbv_at_disposal,
        gain_loss=gain_loss,
        notes=payload.notes,
        disposed_by_id=user_id,
        approval_status='pending_approval' if require_approval else 'approved',
        requested_by_id=user_id,
        approved_by_id=None,
        approved_at=None,
    )
    db.add(disposal)

    if not require_approval:
        old_status = asset.status
        asset.status = 'disposed'
        financial.financial_status = 'disposed'
        record_history(db, asset, 'disposed', 'status', old_status, 'disposed')

    record_security_event(
        db,
        action='disposal.requested' if require_approval else 'asset_disposed',
        entity_type='AssetDisposal',
        entity_id=str(disposal.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'asset_number': asset.asset_number,
            'approval_status': disposal.approval_status,
            'disposal_date': payload.disposal_date.isoformat(),
            'disposal_reason': payload.disposal_reason,
            'disposal_method': payload.disposal_method,
            'sale_proceeds': str(payload.sale_proceeds),
            'net_book_value_at_disposal': str(nbv_at_disposal),
            'gain_loss': str(gain_loss),
        },
    )

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Disposal record conflict; refresh and retry',
        ) from exc
    db.refresh(disposal)
    return disposal


def approve_asset_disposal(
    db: Session,
    company_id: UUID,
    asset_id: UUID,
    user_id: UUID,
    *,
    book_id: UUID,
) -> AssetDisposal:
    """Approve a pending asset disposal with strict maker-checker enforcement (`approved_by_id != requested_by_id`)."""
    # Plain read first to determine disposal_date and idempotency so canonical lock order (Tier 0 -> 1 -> 2 -> 3) is preserved
    precheck = db.scalar(
        select(AssetDisposal).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book_id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if precheck is None:
        raise HTTPException(status_code=404, detail='Pending disposal record not found for this asset')

    # RGR-P2-04: Repeated checker approval is idempotent (200) while preserving maker-checker SoD
    if precheck.approval_status == 'approved':
        maker_id = precheck.requested_by_id or precheck.disposed_by_id
        if maker_id is None or maker_id == user_id:
            emit_sod_denied(
                db,
                actor_id=user_id,
                company_id=company_id,
                control_name='disposal_approval_maker_checker',
                resource_type='AssetDisposal',
                resource_id=str(precheck.id),
                attempted_action='disposal.approve',
                denial_reason='maker_cannot_approve_own_disposal',
                maker_id=maker_id,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail='Maker-checker violation: disposal requester cannot approve their own disposal',
            )
        return precheck

    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    # Tier 1: AccountingPeriod (FOR SHARE) — resolved by date range once at Tier 1 (RGR-P0-01, RGR-P1-03)
    disposal_cutoff_period = precheck.disposal_date.strftime('%Y-%m')
    disp_period = assert_period_open(
        db, company_id, disposal_cutoff_period, book_id=book.id, target_date=precheck.disposal_date
    )

    # Tier 2: Asset (FOR NO KEY UPDATE)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')

    # Tier 3: AssetFinancial (FOR UPDATE) -> AssetDisposal (FOR UPDATE)
    financial = db.scalar(
        select(AssetFinancial)
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
        .with_for_update()
    )
    if financial is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')

    disposal = db.scalar(
        select(AssetDisposal)
        .where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
        )
        .with_for_update()
    )
    if disposal is None:
        raise HTTPException(status_code=404, detail='Pending disposal record not found for this asset')
    maker_id = disposal.requested_by_id or disposal.disposed_by_id
    if maker_id is None or maker_id == user_id:
        emit_sod_denied(
            db,
            actor_id=user_id,
            company_id=company_id,
            control_name='disposal_approval_maker_checker',
            resource_type='AssetDisposal',
            resource_id=str(disposal.id),
            attempted_action='disposal.approve',
            denial_reason='maker_cannot_approve_own_disposal',
            maker_id=maker_id,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Maker-checker violation: disposal requester cannot approve their own disposal',
        )
    # RGR-P2-04: Idempotent return if another checker already approved concurrently
    if disposal.approval_status == 'approved':
        return disposal

    if asset.status == 'reversed':
        raise HTTPException(status_code=409, detail='Cannot approve disposal for a reversed asset')
    if asset.status == 'disposed':
        raise HTTPException(status_code=409, detail='Asset is already disposed')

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
            detail='The asset has an active assignment. Return the asset before approving disposal.',
        )

    # RG-HIGH-02: Disposal cutoff validation using ONLY active (unreversed) normal/catch_up entries
    all_asset_entries = list(
        db.scalars(
            select(AssetDepreciationEntry).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.book_id == book.id,
                AssetDepreciationEntry.asset_id == asset_id,
            )
        ).all()
    )
    reversed_ids = {e.reverses_entry_id for e in all_asset_entries if e.reverses_entry_id is not None}
    active_deprec_entries = [
        e for e in all_asset_entries
        if e.entry_type in ('normal', 'catch_up') and e.id not in reversed_ids
    ]
    cutoff_end_date = disp_period.end_date if disp_period is not None else disposal.disposal_date
    future_active = [e.period for e in active_deprec_entries if e.period_start_date > cutoff_end_date]
    if future_active:
        raise HTTPException(
            status_code=422,
            detail=f'Cannot approve disposal on {disposal.disposal_date} because depreciation was posted for later period {sorted(future_active)[0]}',
        )

    # RG-HIGH-01 / RGR-P1-03: Post deferred AD-09 pro-rata disposal depreciation using Tier 1 locked disp_period
    _post_disposal_pro_rata_depreciation(
        db,
        company_id=company_id,
        book=book,
        asset_id=asset_id,
        financial=financial,
        disposal_date=disposal.disposal_date,
        user_id=user_id,
        disp_period=disp_period,
        all_asset_entries=all_asset_entries,
        reversed_ids=reversed_ids,
        active_deprec_entries=active_deprec_entries,
    )

    nbv_at_disposal = financial.current_book_value
    gain_loss = disposal.sale_proceeds - nbv_at_disposal
    disposal.net_book_value_at_disposal = nbv_at_disposal
    disposal.gain_loss = gain_loss
    disposal.approval_status = 'approved'
    disposal.approved_by_id = user_id
    disposal.approved_at = datetime.now(timezone.utc)

    old_status = asset.status
    asset.status = 'disposed'
    financial.financial_status = 'disposed'
    record_history(db, asset, 'disposed', 'status', old_status, 'disposed')

    record_security_event(
        db,
        action='disposal.approved',
        entity_type='AssetDisposal',
        entity_id=str(disposal.id),
        actor_id=user_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'asset_number': asset.asset_number,
            'requested_by_id': str(maker_id),
            'approved_by_id': str(user_id),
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
    *,
    book_id: UUID,
) -> AssetFinancial:
    """Updates book-scoped financial profile, enforcing historical integrity if depreciation was already posted."""
    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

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
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
        .with_for_update()
    )
    if financial is None:
        financial = get_or_create_financial(db, company_id, asset, book_id=book.id)
        db.flush()
    if financial.financial_status == 'disposed':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail='Cannot modify financial profile of a disposed asset',
        )

    posted_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
    ) or 0

    updates = payload.model_dump(exclude_unset=True)
    if 'transaction_currency' in updates and updates['transaction_currency'] is not None:
        cur_row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == updates['transaction_currency']))
        if cur_row is None or not cur_row.is_active:
            raise HTTPException(
                status_code=422,
                detail=f"Invalid or inactive transaction_currency: {updates['transaction_currency']}",
            )
    if 'depreciation_method' in updates and updates['depreciation_method'] is not None:
        _assert_supported_depreciation_method(updates['depreciation_method'])

    if posted_count > 0:
        disallowed_fields = {
            'capitalised_cost', 'useful_life_months', 'residual_value',
            'depreciation_start_date', 'currency', 'depreciation_method',
            'transaction_currency', 'transaction_cost', 'historical_fx_rate',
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
    *,
    book_id: UUID,
) -> AssetFinancial:
    """Prospective adjustment of useful life or residual value without rewriting historical posted entries."""
    # Tier 0: AssetBook (FOR KEY SHARE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')

    # Tier 1: AccountingPeriod (block prospective estimate adjustments when company's local accounting date is non-open)
    today_local = _company_accounting_today(db, company_id)
    assert_period_open(db, company_id, today_local.strftime('%Y-%m'), book_id=book.id, target_date=today_local)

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
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
        .with_for_update()
    )
    if financial is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if financial.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot adjust financial profile of a disposed asset')

    posted_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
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
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'notes': payload.notes,
            **changes,
        },
    )

    db.commit()
    db.refresh(financial)
    return financial

