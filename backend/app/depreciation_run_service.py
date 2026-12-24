"""Stage 2A Depreciation Run Orchestration, Reversals, HFS, Hard-Lock, Legal Recast & AD-15 Basis Correction.

Implements accepted Stage 2A decisions AD-04 through AD-16 and PO-01 through PO-05:
- AD-04..AD-08: Pure Decimal WDV/SL/pro_rata_daily/ISO-4217 engine, terminal convergence & override.
- AD-09 / PO-01: Disposal-day convention & one-way Stage 2A HFS suspension with mid-period pro-rata.
- AD-11: Mandatory explicit open AccountingPeriod on all Stage 2A runs & reversals (zero 0-period bypass).
- AD-12: Sequential open-period enforcement, same-FY closed-period catch_up, prior-FY/hard_locked block.
- AD-13: Maker-checker run approval (Company.require_depreciation_run_approval default TRUE) + AD-07 override.
- AD-14 / PO-03: Deterministic LIFO reversals (period_start_date, period_end_date, entry_type_precedence, ledger_sequence),
  2-person hard_locked periods, and append-only Sec 130-131 legal_recast protocol.
- AD-15 / PO-04: Controlled Option B persisted single-use 2-person approval row (11 typed target_* cols,
  zero pgcrypto, zero SET LOCAL, 3 endpoints + Idempotency-Key).
- AD-16: Prospective WDV rate revision with mandatory change_reason & coherence check.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.security import emit_sod_denied
from app.depreciation_calculator import (
    PeriodSpec,
    ZERO,
    calculate_period_depreciation,
    check_wdv_rate_coherence,
    fiscal_year_bounds,
    quantize_amount,
)
from app.finance_service import (
    allocate_next_ledger_sequence,
    resolve_company_book,
)
from app.models import (
    AccountingPeriod,
    Asset,
    AssetBook,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    AssetFinancialBasisCorrectionApproval,
    Company,
    CurrencyRegistry,
    DepreciationRun,
    DepreciationRunItem,
    FinanceIdempotencyKey,
    LegalReopeningAuthorization,
    LegalReopeningAuthorizationItem,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical_payload_hash(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def _check_idempotency(
    db: Session,
    *,
    company_id: UUID,
    book_id: UUID,
    operation: str,
    idempotency_key: str,
    payload: dict[str, Any],
) -> tuple[FinanceIdempotencyKey | None, str]:
    key = (idempotency_key or '').strip()
    if not key:
        raise HTTPException(status_code=422, detail='Idempotency-Key header is required')
    payload_hash = _canonical_payload_hash(payload)
    existing = db.scalar(
        select(FinanceIdempotencyKey).where(
            FinanceIdempotencyKey.company_id == company_id,
            FinanceIdempotencyKey.book_id == book_id,
            FinanceIdempotencyKey.operation == operation,
            FinanceIdempotencyKey.idempotency_key == key,
        )
    )
    if existing is not None:
        if existing.request_payload_hash != payload_hash:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Idempotency-Key already used for {operation} with different request payload',
            )
        return existing, payload_hash
    return None, payload_hash


def _record_idempotency(
    db: Session,
    *,
    company_id: UUID,
    book_id: UUID,
    operation: str,
    idempotency_key: str,
    payload_hash: str,
    resource_id: UUID,
    response_status: int,
    actor_id: UUID,
) -> None:
    db.add(
        FinanceIdempotencyKey(
            id=uuid4(),
            company_id=company_id,
            book_id=book_id,
            operation=operation,
            idempotency_key=idempotency_key.strip(),
            request_payload_hash=payload_hash,
            resource_id=resource_id,
            response_status=response_status,
            created_by_id=actor_id,
        )
    )


def _require_open_accounting_period(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    period_code: str,
    *,
    for_share: bool = False,
) -> AccountingPeriod:
    """AD-11: Strictly require an explicit open AccountingPeriod (zero 0-period bypass)."""
    stmt = select(AccountingPeriod).where(
        AccountingPeriod.company_id == company_id,
        AccountingPeriod.book_id == book_id,
        AccountingPeriod.period == period_code,
    )
    if for_share and db.bind is not None and db.bind.dialect.name == 'postgresql':
        stmt = stmt.with_for_update(read=True)
    period_row = db.scalar(stmt)
    if period_row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Accounting period '{period_code}' does not exist for this book (AD-11: explicit open period required)",
        )
    if period_row.status != 'open':
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Accounting period '{period_code}' is '{period_row.status}' and cannot accept depreciation postings",
        )
    return period_row


def _get_currency_scale(db: Session, currency_code: str) -> int:
    row = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == currency_code))
    return row.minor_unit_scale if row is not None else 2


def _active_entries_for_book(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    *,
    include_legal_recast: bool = False,
) -> dict[UUID, list[AssetDepreciationEntry]]:
    """Return all active (unreversed) normal/catch_up (and optionally legal_recast) entries grouped by asset_id."""
    all_entries = list(
        db.scalars(
            select(AssetDepreciationEntry).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.book_id == book_id,
            )
        ).all()
    )
    reversed_ids = {e.reverses_entry_id for e in all_entries if e.reverses_entry_id is not None}
    allowed_types = ('normal', 'catch_up', 'legal_recast') if include_legal_recast else ('normal', 'catch_up')
    active_by_asset: dict[UUID, list[AssetDepreciationEntry]] = {}
    for entry in all_entries:
        if entry.entry_type in allowed_types and entry.id not in reversed_ids:
            active_by_asset.setdefault(entry.asset_id, []).append(entry)
    return active_by_asset


def _entry_active_days(entry: AssetDepreciationEntry) -> int:
    """Derive actual attributed active_days for an entry (REV-CRIT-02)."""
    snap = entry.calculation_snapshot or {}
    if entry.entry_type == 'catch_up':
        attr_list = snap.get('attributed_periods')
        if isinstance(attr_list, list) and attr_list:
            return sum(int(p.get('active_days', 0)) for p in attr_list)
    return int(snap.get('active_days', 0))


def _evaluate_run_items(
    db: Session,
    *,
    company: Company,
    book: AssetBook,
    period_row: AccountingPeriod,
    site_scope_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    """Set-based O(1)-query evaluation of all assets in a book for a target open AccountingPeriod."""
    cur_scale = _get_currency_scale(db, book.currency)
    all_periods = list(
        db.scalars(
            select(AccountingPeriod)
            .where(AccountingPeriod.company_id == company.id, AccountingPeriod.book_id == book.id)
            .order_by(AccountingPeriod.start_date.asc(), AccountingPeriod.end_date.asc())
        ).all()
    )
    fy_periods = [p for p in all_periods if p.fiscal_year_label == period_row.fiscal_year_label]
    is_fy_final = bool(fy_periods and fy_periods[-1].id == period_row.id)
    earlier_periods = [p for p in all_periods if p.end_date < period_row.start_date]

    fin_stmt = (
        select(AssetFinancial, Asset)
        .join(Asset, (Asset.company_id == AssetFinancial.company_id) & (Asset.id == AssetFinancial.asset_id))
        .where(AssetFinancial.company_id == company.id, AssetFinancial.book_id == book.id)
        .order_by(AssetFinancial.asset_id.asc())
    )
    if site_scope_ids:
        fin_stmt = fin_stmt.where(Asset.site_id.in_(site_scope_ids))
    fin_rows = list(db.execute(fin_stmt).all())

    disposals = {
        d.asset_id: d
        for d in db.scalars(
            select(AssetDisposal).where(AssetDisposal.company_id == company.id, AssetDisposal.book_id == book.id)
        ).all()
    }
    active_by_asset = _active_entries_for_book(db, company.id, book.id, include_legal_recast=True)

    items: list[dict[str, Any]] = []
    total_regular = ZERO
    total_catch_up = ZERO
    eligible_count = 0
    skipped_count = 0
    error_count = 0

    for fin, asset in fin_rows:
        afu_date = fin.available_for_use_date or fin.depreciation_start_date
        opening_nbv = fin.capitalised_cost - fin.accumulated_depreciation
        asset_entries = active_by_asset.get(fin.asset_id, [])

        def _make_non_eligible(item_status: str, reason: str) -> dict[str, Any]:
            return {
                'asset_id': fin.asset_id,
                'asset_financial_id': fin.id,
                'asset_number': asset.asset_number,
                'status': item_status,
                'skip_or_error_reason': reason,
                'depreciation_method': fin.depreciation_method,
                'opening_book_value': opening_nbv,
                'depreciation_amount': quantize_amount(ZERO, cur_scale),
                'catch_up_amount': quantize_amount(ZERO, cur_scale),
                'accumulated_depreciation_after': fin.accumulated_depreciation,
                'closing_book_value': opening_nbv,
                'active_days': 0,
                'denominator_days': None,
                'terminal_true_up_review_required': False,
                'calculation_snapshot': {'reason': reason, 'period': period_row.period},
                'attributed_from_date': None,
                'attributed_to_date': None,
            }

        if asset.status == 'reversed' or fin.financial_status == 'disposed' or fin.asset_id in disposals:
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'disposed_or_reversed'))
            continue

        if fin.hfs_depreciation_suspended:
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'held_for_sale'))
            continue

        if fin.financial_status == 'fully_depreciated' or opening_nbv <= fin.residual_value:
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'fully_depreciated'))
            continue

        if period_row.end_date < afu_date:
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'before_available_for_use'))
            continue

        # Already has active normal entry in this period?
        if any(e.period == period_row.period and e.entry_type == 'normal' for e in asset_entries):
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'already_posted'))
            continue

        # Determine which earlier periods are already covered by normal or catch_up entries
        covered_periods = {e.period for e in asset_entries if e.entry_type == 'normal'}
        catch_up_ranges = [
            (e.attributed_from_date, e.attributed_to_date)
            for e in asset_entries
            if e.entry_type == 'catch_up' and e.attributed_from_date and e.attributed_to_date
        ]

        def _is_period_covered(p: AccountingPeriod) -> bool:
            if p.period in covered_periods:
                return True
            for c_from, c_to in catch_up_ranges:
                if c_from <= p.start_date and c_to >= p.end_date:
                    return True
                if p.start_date <= c_from <= p.end_date and c_to >= p.end_date:
                    return True
            return False

        # AD-12: Inspect earlier eligible periods (>= afu_date)
        missed_open: list[AccountingPeriod] = []
        missed_closed_same_fy: list[AccountingPeriod] = []
        missed_prior_fy_or_locked: list[AccountingPeriod] = []

        for ep in earlier_periods:
            if ep.end_date < afu_date:
                continue
            if _is_period_covered(ep):
                continue
            if ep.status == 'open':
                missed_open.append(ep)
            elif ep.status == 'hard_locked' or ep.fiscal_year_label != period_row.fiscal_year_label:
                missed_prior_fy_or_locked.append(ep)
            elif ep.status == 'closed':
                missed_closed_same_fy.append(ep)

        if missed_prior_fy_or_locked:
            error_count += 1
            items.append(_make_non_eligible('error', 'prior_fy_or_hard_locked_backdate_requires_controller_disposition'))
            continue

        if missed_open:
            error_count += 1
            items.append(_make_non_eligible('error', f"unposted_prior_open_period:{missed_open[0].period}"))
            continue

        # Compute FY-opening NBV for WDV (AD-04 Opt A & REV-HIGH-02: includes legal_recast)
        fy_start, _ = fiscal_year_bounds(period_row.start_date, book.fiscal_year_start_month)
        prior_fy_entries = [e for e in asset_entries if e.period_end_date < fy_start]
        prior_fy_accum = sum((e.depreciation_amount for e in prior_fy_entries), ZERO)
        fy_opening_nbv = fin.capitalised_cost - prior_fy_accum

        same_fy_entries = [e for e in asset_entries if e.period_start_date >= fy_start]
        fy_accum_so_far = sum((e.depreciation_amount for e in same_fy_entries), ZERO)
        fy_active_days_so_far = sum(
            (_entry_active_days(e) for e in same_fy_entries if e.entry_type in ('normal', 'catch_up')),
            0,
        )
        fy_active_months_so_far = len([e for e in same_fy_entries if e.entry_type == 'normal'])
        for e in same_fy_entries:
            if e.entry_type == 'catch_up':
                attr_list = (e.calculation_snapshot or {}).get('attributed_periods', [])
                fy_active_months_so_far += len(attr_list) if attr_list else 1

        # Count distinct covered months/periods for full_month SL remaining life
        posted_months_count = len([e for e in asset_entries if e.entry_type == 'normal'])
        for e in asset_entries:
            if e.entry_type == 'catch_up':
                attr_list = (e.calculation_snapshot or {}).get('attributed_periods', [])
                posted_months_count += len(attr_list) if attr_list else 1

        # Prior period charge for AD-07 day-normalized 2x check
        prior_charge: Decimal | None = None
        prior_days: int | None = None
        regular_entries = [e for e in asset_entries if e.entry_type in ('normal', 'catch_up')]
        if regular_entries:
            latest_e = sorted(regular_entries, key=lambda x: (x.period_start_date, x.ledger_sequence))[-1]
            prior_charge = latest_e.depreciation_amount
            prior_days = _entry_active_days(latest_e) if (latest_e.calculation_snapshot or {}).get('active_days') is not None else None

        running_accum = fin.accumulated_depreciation
        catch_up_total = ZERO
        attributed_periods_meta: list[dict[str, Any]] = []
        attr_from: date | None = None
        attr_to: date | None = None

        # AD-12 Option B: Compute catch-up across missed same-FY closed unissued periods
        for mp in missed_closed_same_fy:
            mp_spec = PeriodSpec(
                period=mp.period,
                start_date=mp.start_date,
                end_date=mp.end_date,
                period_type=mp.period_type,
                fiscal_year_label=mp.fiscal_year_label,
                is_fy_final_period=False,
            )
            mp_res = calculate_period_depreciation(
                method=fin.depreciation_method,
                proration_mode=book.proration_mode,
                currency_code=book.currency,
                currency_scale=cur_scale,
                capitalised_cost=fin.capitalised_cost,
                residual_value=fin.residual_value,
                useful_life_months=fin.useful_life_months,
                available_for_use_date=afu_date,
                accumulated_depreciation=running_accum,
                period_spec=mp_spec,
                fy_start_month=book.fiscal_year_start_month,
                wdv_annual_rate=fin.wdv_annual_rate,
                fy_opening_nbv=fy_opening_nbv,
                fy_accumulated_so_far=fy_accum_so_far,
                fy_active_days_so_far=fy_active_days_so_far,
                posted_months_count=posted_months_count,
                prior_period_charge=prior_charge,
                prior_period_active_days=prior_days,
                wdv_terminal_review_multiplier=company.wdv_terminal_review_multiplier,
            )
            if mp_res.depreciation_amount > ZERO:
                catch_up_total += mp_res.depreciation_amount
                running_accum = mp_res.accumulated_depreciation_after
                fy_accum_so_far += mp_res.depreciation_amount
                fy_active_days_so_far += mp_res.active_days
                fy_active_months_so_far += 1
                posted_months_count += 1
                prior_charge = mp_res.depreciation_amount
                prior_days = mp_res.active_days
                eff_start = max(mp.start_date, afu_date)
                attr_from = eff_start if attr_from is None else min(attr_from, eff_start)
                attr_to = mp.end_date if attr_to is None else max(attr_to, mp.end_date)
                attributed_periods_meta.append({
                    'period': mp.period,
                    'accounting_period_id': str(mp.id),
                    'start_date': mp.start_date.isoformat(),
                    'end_date': mp.end_date.isoformat(),
                    'active_days': mp_res.active_days,
                    'amount': str(mp_res.depreciation_amount),
                })

        # Compute current open period normal depreciation
        curr_spec = PeriodSpec(
            period=period_row.period,
            start_date=period_row.start_date,
            end_date=period_row.end_date,
            period_type=period_row.period_type,
            fiscal_year_label=period_row.fiscal_year_label,
            is_fy_final_period=is_fy_final,
        )
        curr_res = calculate_period_depreciation(
            method=fin.depreciation_method,
            proration_mode=book.proration_mode,
            currency_code=book.currency,
            currency_scale=cur_scale,
            capitalised_cost=fin.capitalised_cost,
            residual_value=fin.residual_value,
            useful_life_months=fin.useful_life_months,
            available_for_use_date=afu_date,
            accumulated_depreciation=running_accum,
            period_spec=curr_spec,
            fy_start_month=book.fiscal_year_start_month,
            wdv_annual_rate=fin.wdv_annual_rate,
            fy_opening_nbv=fy_opening_nbv,
            fy_accumulated_so_far=fy_accum_so_far,
            fy_active_days_so_far=fy_active_days_so_far,
            fy_active_months_so_far=fy_active_months_so_far,
            posted_months_count=posted_months_count,
            prior_period_charge=prior_charge,
            prior_period_active_days=prior_days,
            wdv_terminal_review_multiplier=company.wdv_terminal_review_multiplier,
        )

        if curr_res.depreciation_amount <= ZERO and catch_up_total <= ZERO:
            skipped_count += 1
            items.append(_make_non_eligible('skipped', 'zero_depreciation'))
            continue

        eligible_count += 1
        total_regular += curr_res.depreciation_amount
        total_catch_up += catch_up_total
        snapshot = dict(curr_res.calculation_snapshot)
        if attributed_periods_meta:
            snapshot['attributed_periods'] = attributed_periods_meta
            snapshot['catch_up_amount'] = str(catch_up_total)
            snapshot['attributed_from_date'] = attr_from.isoformat() if attr_from else None
            snapshot['attributed_to_date'] = attr_to.isoformat() if attr_to else None

        items.append({
            'asset_id': fin.asset_id,
            'asset_financial_id': fin.id,
            'asset_number': asset.asset_number,
            'status': 'eligible',
            'skip_or_error_reason': None,
            'depreciation_method': fin.depreciation_method,
            'opening_book_value': opening_nbv,
            'depreciation_amount': curr_res.depreciation_amount,
            'catch_up_amount': quantize_amount(catch_up_total, cur_scale),
            'accumulated_depreciation_after': curr_res.accumulated_depreciation_after,
            'closing_book_value': opening_nbv - curr_res.depreciation_amount - quantize_amount(catch_up_total, cur_scale),
            'active_days': curr_res.active_days,
            'denominator_days': curr_res.denominator_days,
            'terminal_true_up_review_required': curr_res.terminal_true_up_review_required,
            'calculation_snapshot': snapshot,
            'attributed_from_date': attr_from,
            'attributed_to_date': attr_to,
        })

    return {
        'period': period_row.period,
        'accounting_period_id': period_row.id,
        'currency': book.currency,
        'total_assets_evaluated': len(fin_rows),
        'eligible_count': eligible_count,
        'skipped_count': skipped_count,
        'error_count': error_count,
        'total_regular_depreciation': quantize_amount(total_regular, cur_scale),
        'total_catch_up_amount': quantize_amount(total_catch_up, cur_scale),
        'total_depreciation_amount': quantize_amount(total_regular + total_catch_up, cur_scale),
        'has_catch_up_items': total_catch_up > ZERO,
        'has_terminal_review_items': any(i['terminal_true_up_review_required'] for i in items),
        'items': items,
    }


def preview_depreciation_run(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    period: str,
    *,
    site_scope_ids: list[UUID] | None = None,
) -> dict[str, Any]:
    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail='Company not found')
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    period_row = _require_open_accounting_period(db, company_id, book.id, period)
    return _evaluate_run_items(db, company=company, book=book, period_row=period_row, site_scope_ids=site_scope_ids)


def create_depreciation_run(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    period: str,
    actor_id: UUID,
    idempotency_key: str,
    *,
    notes: str | None = None,
    site_scope_ids: list[UUID] | None = None,
) -> tuple[DepreciationRun, bool]:
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    payload = {'period': period, 'notes': notes or '', 'site_scope_ids': sorted(str(s) for s in (site_scope_ids or []))}
    existing_idem, payload_hash = _check_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='run.create',
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if existing_idem is not None:
        run = db.get(DepreciationRun, existing_idem.resource_id)
        if run is not None:
            return run, True

    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail='Company not found')
    period_row = _require_open_accounting_period(db, company_id, book.id, period, for_share=True)
    eval_res = _evaluate_run_items(db, company=company, book=book, period_row=period_row, site_scope_ids=site_scope_ids)

    existing_count = db.scalar(
        select(func.count(DepreciationRun.id)).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.period == period,
        )
    ) or 0
    run_number = f'DEP-{period}-{existing_count + 1:04d}'

    run = DepreciationRun(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        accounting_period_id=period_row.id,
        period=period_row.period,
        run_number=run_number,
        status='draft',
        site_scope_ids=[str(s) for s in site_scope_ids] if site_scope_ids else None,
        currency=book.currency,
        total_assets_evaluated=eval_res['total_assets_evaluated'],
        eligible_count=eval_res['eligible_count'],
        posted_count=0,
        skipped_count=eval_res['skipped_count'],
        error_count=eval_res['error_count'],
        total_depreciation_amount=eval_res['total_depreciation_amount'],
        created_by_id=actor_id,
        notes=notes,
    )
    db.add(run)
    db.flush()

    for item in eval_res['items']:
        db.add(
            DepreciationRunItem(
                id=uuid4(),
                company_id=company_id,
                book_id=book.id,
                run_id=run.id,
                asset_id=item['asset_id'],
                asset_financial_id=item['asset_financial_id'],
                status=item['status'],
                skip_or_error_reason=item['skip_or_error_reason'],
                depreciation_method=item['depreciation_method'],
                opening_book_value=item['opening_book_value'],
                depreciation_amount=item['depreciation_amount'],
                catch_up_amount=item['catch_up_amount'],
                accumulated_depreciation_after=item['accumulated_depreciation_after'],
                closing_book_value=item['closing_book_value'],
                active_days=item['active_days'],
                denominator_days=item['denominator_days'],
                terminal_true_up_review_required=item['terminal_true_up_review_required'],
                calculation_snapshot=item['calculation_snapshot'],
            )
        )

    db.flush()
    # Wave 6 (W5REV-CRIT-01 / W5REV-HIGH-01): transition draft -> validated only after all items are persisted
    run.status = 'validated'
    db.flush()

    _record_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='run.create',
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        resource_id=run.id,
        response_status=201,
        actor_id=actor_id,
    )
    record_security_event(
        db,
        action='depreciation_run_created',
        entity_type='DepreciationRun',
        entity_id=str(run.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'period': run.period,
            'run_number': run.run_number,
            'eligible_count': run.eligible_count,
            'total_amount': str(run.total_depreciation_amount),
            'total_catch_up_amount': str(eval_res['total_catch_up_amount']),
        },
    )
    db.commit()
    db.refresh(run)
    return run, False


def acknowledge_run_exceptions(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    reason: str,
) -> DepreciationRun:
    clean_reason = (reason or '').strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail='Non-blank exception acknowledgement reason is required')
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    run = db.scalar(
        select(DepreciationRun).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.id == run_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=404, detail='Depreciation run not found')
    if run.status in ('posted', 'cancelled'):
        raise HTTPException(status_code=409, detail=f'Cannot acknowledge exceptions on {run.status} run')
    if run.created_by_id == actor_id:
        emit_sod_denied(
            db,
            actor_id=actor_id,
            company_id=company_id,
            control_name='depreciation_run_exception_acknowledgement_sod',
            resource_type='DepreciationRun',
            resource_id=str(run.id),
            attempted_action='depreciation_run.acknowledge_exceptions',
            denial_reason='creator_cannot_acknowledge_own_depreciation_run_exceptions',
            maker_id=run.created_by_id,
        )
        raise HTTPException(
            status_code=403,
            detail='Maker-checker SoD violation: run creator cannot acknowledge own run exceptions',
        )
    run.exception_acknowledged_by_id = actor_id
    run.exception_acknowledged_at = _utc_now()
    run.exception_acknowledgement_reason = clean_reason
    record_security_event(
        db,
        action='depreciation_run_exceptions_acknowledged',
        entity_type='DepreciationRun',
        entity_id=str(run.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'period': run.period, 'reason': clean_reason},
    )
    db.commit()
    db.refresh(run)
    return run


def approve_depreciation_run(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    actor_id: UUID,
) -> DepreciationRun:
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    run = db.scalar(
        select(DepreciationRun).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.id == run_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=404, detail='Depreciation run not found')
    if run.status == 'approved' and run.approved_by_id == actor_id:
        return run
    if run.status != 'validated':
        raise HTTPException(status_code=409, detail=f"Only 'validated' runs can be approved (current: '{run.status}')")
    if run.created_by_id == actor_id:
        emit_sod_denied(
            db,
            actor_id=actor_id,
            company_id=company_id,
            control_name='depreciation_run_approval_sod',
            resource_type='DepreciationRun',
            resource_id=str(run.id),
            attempted_action='depreciation_run.approve',
            denial_reason='creator_cannot_approve_own_depreciation_run',
            maker_id=run.created_by_id,
        )
        raise HTTPException(status_code=403, detail='Maker-checker SoD violation: run creator cannot approve own run')

    run.status = 'approved'
    run.approved_by_id = actor_id
    run.approved_at = _utc_now()
    record_security_event(
        db,
        action='depreciation_run_approved',
        entity_type='DepreciationRun',
        entity_id=str(run.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'period': run.period, 'run_number': run.run_number},
    )
    db.commit()
    db.refresh(run)
    return run


def cancel_depreciation_run(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    actor_id: UUID,
) -> DepreciationRun:
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    run = db.scalar(
        select(DepreciationRun).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.id == run_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=404, detail='Depreciation run not found')
    if run.status == 'posted':
        raise HTTPException(status_code=409, detail='Posted depreciation runs cannot be cancelled')
    if run.status == 'cancelled':
        return run
    run.status = 'cancelled'
    record_security_event(
        db,
        action='depreciation_run_cancelled',
        entity_type='DepreciationRun',
        entity_id=str(run.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'period': run.period},
    )
    db.commit()
    db.refresh(run)
    return run


def post_depreciation_run(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    actor_id: UUID,
    idempotency_key: str,
) -> tuple[DepreciationRun, bool]:
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    payload = {'run_id': str(run_id)}
    existing_idem, payload_hash = _check_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='run.post',
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if existing_idem is not None:
        run = db.get(DepreciationRun, existing_idem.resource_id)
        if run is not None:
            return run, True

    company = db.get(Company, company_id)
    if company is None:
        raise HTTPException(status_code=404, detail='Company not found')

    # Tier 1.5 lock on run after Tier 0 (book) and Tier 1 (period)
    run_stmt = select(DepreciationRun).where(
        DepreciationRun.company_id == company_id,
        DepreciationRun.book_id == book.id,
        DepreciationRun.id == run_id,
    )
    is_pg = db.bind is not None and db.bind.dialect.name == 'postgresql'
    run = db.scalar(run_stmt)
    if run is None:
        raise HTTPException(status_code=404, detail='Depreciation run not found')

    period_row = _require_open_accounting_period(db, company_id, book.id, run.period, for_share=True)
    if is_pg:
        run = db.scalar(run_stmt.with_for_update())

    if run.status == 'posted':
        raise HTTPException(status_code=409, detail='Depreciation run is already posted')
    if run.status == 'cancelled':
        raise HTTPException(status_code=409, detail='Cancelled depreciation run cannot be posted')

    if company.require_depreciation_run_approval and run.status != 'approved':
        raise HTTPException(
            status_code=409,
            detail='Depreciation run requires maker-checker approval before posting (AD-13)',
        )
    if not company.require_depreciation_run_approval and run.status not in ('validated', 'approved'):
        raise HTTPException(status_code=409, detail=f"Run in status '{run.status}' cannot be posted")

    run_items = list(
        db.scalars(
            select(DepreciationRunItem)
            .where(
                DepreciationRunItem.company_id == company_id,
                DepreciationRunItem.book_id == book.id,
                DepreciationRunItem.run_id == run.id,
            )
            .order_by(DepreciationRunItem.asset_id.asc())
        ).all()
    )
    eligible_items = [ri for ri in run_items if ri.status == 'eligible']

    # AD-07 & REV-LOW-04: Terminal spike or error items require explicit Controller acknowledgement before posting
    if (
        any(ri.terminal_true_up_review_required for ri in eligible_items) or run.error_count > 0
    ) and run.exception_acknowledged_by_id is None:
        raise HTTPException(
            status_code=409,
            detail='AD-07 terminal convergence or run error items require explicit Controller acknowledgement before posting',
        )

    asset_ids = sorted({ri.asset_id for ri in eligible_items})
    if asset_ids:
        # Tier 2: assets ORDER BY id ASC FOR NO KEY UPDATE
        asset_stmt = (
            select(Asset)
            .where(Asset.company_id == company_id, Asset.id.in_(asset_ids))
            .order_by(Asset.id.asc())
        )
        if is_pg:
            asset_stmt = asset_stmt.with_for_update(key_share=True)
        assets_by_id = {a.id: a for a in db.scalars(asset_stmt).all()}
        # Tier 3: asset_financials ORDER BY book_id, asset_id FOR UPDATE
        fin_stmt = (
            select(AssetFinancial)
            .where(
                AssetFinancial.company_id == company_id,
                AssetFinancial.book_id == book.id,
                AssetFinancial.asset_id.in_(asset_ids),
            )
            .order_by(AssetFinancial.book_id.asc(), AssetFinancial.asset_id.asc())
        )
        if is_pg:
            fin_stmt = fin_stmt.with_for_update()
        fins_by_asset = {f.asset_id: f for f in db.scalars(fin_stmt).all()}
        disposal_asset_ids = set(
            db.scalars(
                select(AssetDisposal.asset_id).where(
                    AssetDisposal.company_id == company_id,
                    AssetDisposal.book_id == book.id,
                    AssetDisposal.asset_id.in_(asset_ids),
                )
            ).all()
        )
    else:
        assets_by_id = {}
        fins_by_asset = {}
        disposal_asset_ids = set()

    # REV-HIGH-04: Full stale preview revalidation (reversed asset, pending disposal, residual, method/rate, NBV bounds)
    for ri in eligible_items:
        asset = assets_by_id.get(ri.asset_id)
        fin = fins_by_asset.get(ri.asset_id)
        if (
            asset is None
            or asset.status in ('reversed', 'disposed')
            or fin is None
            or fin.financial_status != 'active'
            or fin.hfs_depreciation_suspended
            or ri.asset_id in disposal_asset_ids
        ):
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset state changed since validation')
        live_opening = fin.capitalised_cost - fin.accumulated_depreciation
        if live_opening != ri.opening_book_value:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset financial balance changed since validation')
        snap = ri.calculation_snapshot or {}
        if snap.get('residual_value') is not None and Decimal(str(snap['residual_value'])) != fin.residual_value:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset residual value changed since validation')
        if snap.get('method') is not None and snap['method'] != fin.depreciation_method:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset depreciation method changed since validation')
        if snap.get('useful_life_months') is not None and int(snap['useful_life_months']) != fin.useful_life_months:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset useful life changed since validation')
        snap_wdv = Decimal(str(snap['wdv_annual_rate'])) if snap.get('wdv_annual_rate') is not None else None
        if snap.get('method') == 'wdv' and snap_wdv != fin.wdv_annual_rate:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: asset WDV rate changed since validation')
        projected_closing = live_opening - ri.catch_up_amount - ri.depreciation_amount
        if projected_closing < fin.residual_value:
            raise HTTPException(status_code=409, detail='RUN_PREVIEW_STALE: projected closing NBV breaches residual value')

    # Set-based O(1) pre-fetch of MAX(ledger_sequence) per asset under Tier 3 lock (eliminates N+1)
    max_seq_by_asset: dict[UUID, int] = {}
    if asset_ids:
        seq_rows = db.execute(
            select(
                AssetDepreciationEntry.asset_id,
                func.coalesce(func.max(AssetDepreciationEntry.ledger_sequence), 0),
            )
            .where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.book_id == book.id,
                AssetDepreciationEntry.asset_id.in_(asset_ids),
            )
            .group_by(AssetDepreciationEntry.asset_id)
        ).all()
        max_seq_by_asset = {aid: int(mseq) for aid, mseq in seq_rows}

    posted_count = 0
    catch_up_item_count = 0
    total_catch_up = ZERO
    new_entries: list[AssetDepreciationEntry] = []

    for ri in eligible_items:
        fin = fins_by_asset[ri.asset_id]
        running_accum = fin.accumulated_depreciation
        snap = ri.calculation_snapshot or {}
        next_seq = max_seq_by_asset.get(ri.asset_id, 0)

        # 1. Insert catch_up entry first (ledger_sequence = k) if catch_up_amount > 0
        if ri.catch_up_amount > ZERO:
            catch_up_item_count += 1
            total_catch_up += ri.catch_up_amount
            next_seq += 1
            running_accum = running_accum + ri.catch_up_amount
            attr_from_s = snap.get('attributed_from_date')
            attr_to_s = snap.get('attributed_to_date')
            attr_periods = snap.get('attributed_periods') or []
            catch_up_active_days = sum(int(p.get('active_days', 0)) for p in attr_periods)
            # REV-CRIT-02: Dedicated catch_up snapshot with actual attributed active_days
            catch_up_snap = {
                **snap,
                'entry_type': 'catch_up',
                'active_days': catch_up_active_days,
                'depreciation_amount': str(ri.catch_up_amount),
                'accumulated_depreciation_after': str(running_accum),
                'closing_book_value': str(fin.capitalised_cost - running_accum),
            }
            cu_id = uuid4()
            new_entries.append(
                AssetDepreciationEntry(
                    id=cu_id,
                    company_id=company_id,
                    book_id=book.id,
                    asset_id=ri.asset_id,
                    accounting_period_id=period_row.id,
                    run_id=run.id,
                    ledger_sequence=next_seq,
                    entry_type='catch_up',
                    period=period_row.period,
                    period_start_date=period_row.start_date,
                    period_end_date=period_row.end_date,
                    attributed_from_date=date.fromisoformat(attr_from_s) if attr_from_s else period_row.start_date,
                    attributed_to_date=date.fromisoformat(attr_to_s) if attr_to_s else period_row.end_date,
                    depreciation_amount=ri.catch_up_amount,
                    accumulated_depreciation_after=running_accum,
                    book_value_after=fin.capitalised_cost - running_accum,
                    method=ri.depreciation_method,
                    calculation_snapshot=catch_up_snap,
                    posted_by_id=actor_id,
                    notes=f'Catch-up via {run.run_number}',
                )
            )
            ri.catch_up_entry_id = cu_id

        # 2. Insert normal entry (ledger_sequence = k + 1)
        if ri.depreciation_amount > ZERO or ri.catch_up_amount == ZERO:
            next_seq += 1
            running_accum = running_accum + ri.depreciation_amount
            norm_id = uuid4()
            normal_snap = {
                k: v
                for k, v in snap.items()
                if k not in ('attributed_periods', 'catch_up_amount', 'attributed_from_date', 'attributed_to_date')
            }
            new_entries.append(
                AssetDepreciationEntry(
                    id=norm_id,
                    company_id=company_id,
                    book_id=book.id,
                    asset_id=ri.asset_id,
                    accounting_period_id=period_row.id,
                    run_id=run.id,
                    ledger_sequence=next_seq,
                    entry_type='normal',
                    period=period_row.period,
                    period_start_date=period_row.start_date,
                    period_end_date=period_row.end_date,
                    depreciation_amount=ri.depreciation_amount,
                    accumulated_depreciation_after=running_accum,
                    book_value_after=fin.capitalised_cost - running_accum,
                    method=ri.depreciation_method,
                    calculation_snapshot=normal_snap,
                    posted_by_id=actor_id,
                    notes=f'Posted via {run.run_number}',
                )
            )
            ri.posted_entry_id = norm_id

        max_seq_by_asset[ri.asset_id] = next_seq

        # 3. Update AssetFinancial (reconciled at COMMIT by deferred PG trigger)
        fin.accumulated_depreciation = running_accum
        fin.current_book_value = fin.capitalised_cost - running_accum
        if fin.current_book_value <= fin.residual_value:
            fin.financial_status = 'fully_depreciated'
        ri.status = 'posted'
        posted_count += 1

    if new_entries:
        db.add_all(new_entries)
    # Flush entries and child DepreciationRunItem updates BEFORE flipping parent DepreciationRun.status = 'posted'
    # so trg_no_mutate_depreciation_run_items sees parent still in 'approved'/'validated' state.
    db.flush()

    run.status = 'posted'
    run.posted_count = posted_count
    run.posted_by_id = actor_id
    run.posted_at = _utc_now()

    _record_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='run.post',
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        resource_id=run.id,
        response_status=200,
        actor_id=actor_id,
    )
    record_security_event(
        db,
        action='depreciation_run_posted',
        entity_type='DepreciationRun',
        entity_id=str(run.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'period': run.period,
            'run_number': run.run_number,
            'posted_count': posted_count,
            'catch_up_item_count': catch_up_item_count,
            'total_catch_up_amount': str(total_catch_up),
            'total_amount': str(run.total_depreciation_amount),
        },
    )
    db.commit()
    db.refresh(run)
    return run, False


def reverse_depreciation_entry(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    entry_id: UUID,
    actor_id: UUID,
    reason: str,
    idempotency_key: str,
) -> tuple[AssetDepreciationEntry, bool]:
    """AD-14 / IRA-CRIT-03: Append-only deterministic LIFO reversal (zero UUIDv4 ordering)."""
    clean_reason = (reason or '').strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail='Non-blank reversal_reason is required')

    book = resolve_company_book(db, company_id, book_id, require_active=True)
    payload = {'entry_id': str(entry_id), 'reason': clean_reason}
    existing_idem, payload_hash = _check_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='entry.reverse',
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if existing_idem is not None:
        rev = db.get(AssetDepreciationEntry, existing_idem.resource_id)
        if rev is not None:
            return rev, True

    orig = db.scalar(
        select(AssetDepreciationEntry).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.id == entry_id,
        )
    )
    if orig is None:
        raise HTTPException(status_code=404, detail='Depreciation entry not found')
    if orig.entry_type not in ('normal', 'catch_up'):
        raise HTTPException(status_code=409, detail=f"Cannot routinely reverse entry_type='{orig.entry_type}'")

    # Tier 1: open non-hard_locked period
    period_row = _require_open_accounting_period(db, company_id, book.id, orig.period, for_share=True)
    is_pg = db.bind is not None and db.bind.dialect.name == 'postgresql'

    # Tier 2 & 3 locks
    if is_pg:
        db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == orig.asset_id).with_for_update(key_share=True))
    fin_stmt = select(AssetFinancial).where(
        AssetFinancial.company_id == company_id,
        AssetFinancial.book_id == book.id,
        AssetFinancial.asset_id == orig.asset_id,
    )
    if is_pg:
        fin_stmt = fin_stmt.with_for_update()
    fin = db.scalar(fin_stmt)
    if fin is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')

    # Block reversal if disposed
    has_disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == orig.asset_id,
        )
    )
    if has_disposal is not None or fin.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot reverse depreciation on a disposed asset')

    # Check already reversed
    existing_rev = db.scalar(
        select(AssetDepreciationEntry.id).where(AssetDepreciationEntry.reverses_entry_id == orig.id)
    )
    if existing_rev is not None:
        raise HTTPException(status_code=409, detail='Depreciation entry has already been reversed')

    # Deterministic LIFO check (period_start_date, period_end_date, entry_type_precedence, ledger_sequence)
    all_asset_entries = list(
        db.scalars(
            select(AssetDepreciationEntry).where(
                AssetDepreciationEntry.company_id == company_id,
                AssetDepreciationEntry.book_id == book.id,
                AssetDepreciationEntry.asset_id == orig.asset_id,
            )
        ).all()
    )
    reversed_ids = {e.reverses_entry_id for e in all_asset_entries if e.reverses_entry_id is not None}

    def _lifo_rank(e: AssetDepreciationEntry) -> tuple[date, date, int, int]:
        prec = 2 if e.entry_type == 'normal' else (1 if e.entry_type == 'catch_up' else 0)
        return (e.period_start_date, e.period_end_date, prec, e.ledger_sequence)

    orig_rank = _lifo_rank(orig)
    for other in all_asset_entries:
        if other.id == orig.id or other.entry_type not in ('normal', 'catch_up') or other.id in reversed_ids:
            continue
        if _lifo_rank(other) > orig_rank:
            raise HTTPException(
                status_code=409,
                detail=f'LIFO violation (AD-14): later active entry ({other.period}/{other.entry_type}/seq={other.ledger_sequence}) must be reversed first',
            )

    new_accum = fin.accumulated_depreciation - orig.depreciation_amount
    new_bv = fin.capitalised_cost - new_accum
    next_seq = allocate_next_ledger_sequence(db, company_id, book.id, orig.asset_id)

    rev_entry = AssetDepreciationEntry(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        asset_id=orig.asset_id,
        accounting_period_id=period_row.id,
        run_id=None,
        ledger_sequence=next_seq,
        entry_type='reversal',
        period=orig.period,
        period_start_date=orig.period_start_date,
        period_end_date=orig.period_end_date,
        depreciation_amount=-orig.depreciation_amount,
        accumulated_depreciation_after=new_accum,
        book_value_after=new_bv,
        method=orig.method,
        reverses_entry_id=orig.id,
        reversal_reason=clean_reason,
        calculation_snapshot={'reverses_entry_id': str(orig.id), 'reason': clean_reason},
        posted_by_id=actor_id,
        notes=clean_reason,
    )
    db.add(rev_entry)
    db.flush()

    fin.accumulated_depreciation = new_accum
    fin.current_book_value = new_bv
    if fin.financial_status == 'fully_depreciated' and new_bv > fin.residual_value:
        fin.financial_status = 'active'

    _record_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='entry.reverse',
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        resource_id=rev_entry.id,
        response_status=201,
        actor_id=actor_id,
    )
    record_security_event(
        db,
        action='asset_depreciation_reversed',
        entity_type='AssetDepreciationEntry',
        entity_id=str(rev_entry.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(orig.asset_id),
            'reverses_entry_id': str(orig.id),
            'period': orig.period,
            'amount': str(rev_entry.depreciation_amount),
            'reason': clean_reason,
        },
    )
    db.commit()
    db.refresh(rev_entry)
    return rev_entry, False


def suspend_asset_hfs(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    hfs_classification_date: date,
    reason: str,
    actor_id: UUID,
) -> dict[str, Any]:
    """AD-09 / PO-01: Temporary Stage 2A one-way HFS depreciation suspension with mid-period pro-rata."""
    clean_reason = (reason or '').strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail='Non-blank HFS reason / disposal-plan reference is required')

    book = resolve_company_book(db, company_id, book_id, require_active=True)
    is_pg = db.bind is not None and db.bind.dialect.name == 'postgresql'
    # Tier 1: AccountingPeriod FOR SHARE (REV-MED-02)
    period_stmt = select(AccountingPeriod).where(
        AccountingPeriod.company_id == company_id,
        AccountingPeriod.book_id == book.id,
        AccountingPeriod.start_date <= hfs_classification_date,
        AccountingPeriod.end_date >= hfs_classification_date,
    )
    if is_pg:
        period_stmt = period_stmt.with_for_update(read=True)
    period_row = db.scalar(period_stmt)
    if period_row is None:
        raise HTTPException(status_code=409, detail='No accounting period covers hfs_classification_date')
    if period_row.status != 'open':
        raise HTTPException(status_code=409, detail=f"Cannot backdate HFS into '{period_row.status}' period {period_row.period}")

    # Tier 2: Asset FOR NO KEY UPDATE
    asset_stmt = select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id)
    if is_pg:
        asset_stmt = asset_stmt.with_for_update(key_share=True)
    asset = db.scalar(asset_stmt)
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status in ('reversed', 'disposed'):
        raise HTTPException(status_code=409, detail=f'Cannot suspend HFS on a {asset.status} asset')

    fin_stmt = select(AssetFinancial).where(
        AssetFinancial.company_id == company_id,
        AssetFinancial.book_id == book.id,
        AssetFinancial.asset_id == asset_id,
    )
    if is_pg:
        fin_stmt = fin_stmt.with_for_update()
    fin = db.scalar(fin_stmt)
    if fin is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if fin.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot suspend HFS on a disposed asset')
    if fin.hfs_depreciation_suspended:
        return {'asset_financial_id': str(fin.id), 'hfs_depreciation_suspended': True, 'partial_entry_id': None}

    has_disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if has_disposal is not None:
        raise HTTPException(status_code=409, detail='Cannot suspend HFS on an asset with an existing or pending disposal')

    afu_date = fin.available_for_use_date or fin.depreciation_start_date
    if hfs_classification_date < afu_date:
        raise HTTPException(status_code=409, detail='hfs_classification_date cannot precede available_for_use_date')

    # Check if already posted in target period or if prior periods are unposted (AD-12 / REV-MED-02)
    active_by_asset = _active_entries_for_book(db, company_id, book.id, include_legal_recast=True)
    asset_entries = active_by_asset.get(asset_id, [])
    if any(e.period == period_row.period and e.entry_type == 'normal' for e in asset_entries):
        raise HTTPException(status_code=409, detail=f'Period {period_row.period} already has posted depreciation for this asset')

    earlier_periods = list(
        db.scalars(
            select(AccountingPeriod)
            .where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == book.id,
                AccountingPeriod.end_date < period_row.start_date,
                AccountingPeriod.end_date >= afu_date,
            )
            .order_by(AccountingPeriod.start_date.asc())
        ).all()
    )
    covered_periods = {e.period for e in asset_entries if e.entry_type == 'normal'}
    catch_up_ranges = [
        (e.attributed_from_date, e.attributed_to_date)
        for e in asset_entries
        if e.entry_type == 'catch_up' and e.attributed_from_date and e.attributed_to_date
    ]
    for ep in earlier_periods:
        if ep.status != 'open':
            continue
        is_cov = ep.period in covered_periods or any(
            (c_from <= ep.start_date and c_to >= ep.end_date)
            or (ep.start_date <= c_from <= ep.end_date and c_to >= ep.end_date)
            for c_from, c_to in catch_up_ranges
        )
        if not is_cov:
            raise HTTPException(
                status_code=409,
                detail=f'Cannot suspend HFS in {period_row.period}: prior open period {ep.period} has unposted depreciation (AD-12)',
            )

    partial_entry_id: UUID | None = None
    partial_amount = ZERO
    if book.proration_mode == 'pro_rata_daily' and fin.current_book_value > fin.residual_value:
        cur_scale = _get_currency_scale(db, book.currency)
        fy_start, _ = fiscal_year_bounds(period_row.start_date, book.fiscal_year_start_month)
        prior_fy_accum = sum((e.depreciation_amount for e in asset_entries if e.period_end_date < fy_start), ZERO)
        fy_opening_nbv = fin.capitalised_cost - prior_fy_accum

        res = calculate_period_depreciation(
            method=fin.depreciation_method,
            proration_mode='pro_rata_daily',
            currency_code=book.currency,
            currency_scale=cur_scale,
            capitalised_cost=fin.capitalised_cost,
            residual_value=fin.residual_value,
            useful_life_months=fin.useful_life_months,
            available_for_use_date=afu_date,
            accumulated_depreciation=fin.accumulated_depreciation,
            period_spec=PeriodSpec(period=period_row.period, start_date=period_row.start_date, end_date=period_row.end_date),
            fy_start_month=book.fiscal_year_start_month,
            wdv_annual_rate=fin.wdv_annual_rate,
            fy_opening_nbv=fy_opening_nbv,
            cutoff_date=hfs_classification_date,
            disposal_day_convention=book.disposal_day_convention,
        )
        if res.depreciation_amount > ZERO:
            partial_amount = res.depreciation_amount
            next_seq = allocate_next_ledger_sequence(db, company_id, book.id, asset_id)
            entry = AssetDepreciationEntry(
                id=uuid4(),
                company_id=company_id,
                book_id=book.id,
                asset_id=asset_id,
                accounting_period_id=period_row.id,
                ledger_sequence=next_seq,
                entry_type='normal',
                period=period_row.period,
                period_start_date=period_row.start_date,
                period_end_date=period_row.end_date,
                depreciation_amount=res.depreciation_amount,
                accumulated_depreciation_after=res.accumulated_depreciation_after,
                book_value_after=res.closing_book_value,
                method=fin.depreciation_method,
                calculation_snapshot=res.calculation_snapshot,
                posted_by_id=actor_id,
                notes=f'Pre-HFS pro-rata depreciation through {hfs_classification_date.isoformat()}',
            )
            db.add(entry)
            db.flush()
            partial_entry_id = entry.id
            fin.accumulated_depreciation = res.accumulated_depreciation_after
            fin.current_book_value = res.closing_book_value
            if fin.current_book_value <= fin.residual_value:
                fin.financial_status = 'fully_depreciated'

    fin.hfs_depreciation_suspended = True
    fin.hfs_classification_date = hfs_classification_date
    fin.hfs_suspended_by_id = actor_id
    fin.hfs_suspended_at = _utc_now()
    fin.hfs_reason = clean_reason

    disclaimer = (
        'Ind AS 105.15/25/27/38: Measure at lower of carrying amount and FVLCTS; present separately; manual SOP required if sale abandoned.'
        if book.accounting_framework == 'IND_AS'
        else 'AS 10(R) paras 57, 73: State at lower of carrying amount and NRV; manual SOP required if returned to active use.'
    )
    record_security_event(
        db,
        action='asset_hfs_suspended',
        entity_type='AssetFinancial',
        entity_id=str(fin.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'hfs_classification_date': hfs_classification_date.isoformat(),
            'partial_amount': str(partial_amount),
            'partial_entry_id': str(partial_entry_id) if partial_entry_id else None,
            'framework_disclaimer': disclaimer,
            'reason': clean_reason,
        },
    )
    db.commit()
    return {
        'asset_financial_id': str(fin.id),
        'hfs_depreciation_suspended': True,
        'hfs_classification_date': hfs_classification_date.isoformat(),
        'partial_depreciation_amount': str(partial_amount),
        'partial_entry_id': str(partial_entry_id) if partial_entry_id else None,
        'framework_disclaimer': disclaimer,
    }


def request_period_hard_lock(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    actor_id: UUID,
    reason: str,
    audit_issue_reference: str,
) -> AccountingPeriod:
    """AD-14 / PO-03 Step 1: Request 2-person hard-lock on a closed period."""
    clean_reason = (reason or '').strip()
    clean_ref = (audit_issue_reference or '').strip()
    if not clean_reason or not clean_ref:
        raise HTTPException(status_code=422, detail='hard_lock_reason and audit_issue_reference are required')

    book = resolve_company_book(db, company_id, book_id, require_active=True)
    period_row = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.id == period_id,
        )
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status == 'hard_locked':
        raise HTTPException(status_code=409, detail='Accounting period is already hard_locked')
    if period_row.status != 'closed':
        raise HTTPException(status_code=409, detail='Accounting period must be closed before requesting hard_lock')

    # Verify all prior periods are already hard_locked
    unhardlocked_prior = db.scalar(
        select(AccountingPeriod.period).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.end_date < period_row.start_date,
            AccountingPeriod.status != 'hard_locked',
        )
    )
    if unhardlocked_prior is not None:
        raise HTTPException(status_code=409, detail=f'Prior period {unhardlocked_prior} must be hard_locked first')

    # Zero unposted runs or pending disposals in period
    pending_run = db.scalar(
        select(DepreciationRun.id).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.accounting_period_id == period_row.id,
            DepreciationRun.status.in_(['draft', 'validated', 'approved']),
        )
    )
    if pending_run is not None:
        raise HTTPException(status_code=409, detail='Cannot hard_lock period with unposted depreciation runs')

    pending_disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.disposal_date >= period_row.start_date,
            AssetDisposal.disposal_date <= period_row.end_date,
            AssetDisposal.approval_status == 'pending_approval',
        )
    )
    if pending_disposal is not None:
        raise HTTPException(status_code=409, detail='Cannot hard_lock period with pending asset disposals')

    period_row.hard_lock_requested_by_id = actor_id
    period_row.hard_lock_reason = clean_reason
    period_row.audit_issue_reference = clean_ref
    record_security_event(
        db,
        action='period_hard_lock_requested',
        entity_type='AccountingPeriod',
        entity_id=str(period_row.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'period': period_row.period, 'audit_issue_reference': clean_ref, 'reason': clean_reason},
    )
    db.commit()
    db.refresh(period_row)
    return period_row


def approve_period_hard_lock(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    actor_id: UUID,
) -> AccountingPeriod:
    """AD-14 / PO-03 Step 2: Distinct checker approves irreversible hard_locked transition."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    period_row = db.scalar(
        select(AccountingPeriod).where(
            AccountingPeriod.company_id == company_id,
            AccountingPeriod.book_id == book.id,
            AccountingPeriod.id == period_id,
        )
    )
    if period_row is None:
        raise HTTPException(status_code=404, detail='Accounting period not found')
    if period_row.status == 'hard_locked':
        return period_row
    if period_row.status != 'closed' or period_row.hard_lock_requested_by_id is None:
        raise HTTPException(status_code=409, detail='Hard-lock must be requested on a closed period first')
    if period_row.hard_lock_requested_by_id == actor_id:
        emit_sod_denied(
            db,
            actor_id=actor_id,
            company_id=company_id,
            control_name='accounting_period_hard_lock_sod',
            resource_type='AccountingPeriod',
            resource_id=str(period_row.id),
            attempted_action='accounting_period.approve_hard_lock',
            denial_reason='requester_cannot_approve_hard_lock',
            maker_id=period_row.hard_lock_requested_by_id,
        )
        raise HTTPException(status_code=403, detail='Maker-checker SoD violation: requester cannot approve own hard-lock')

    period_row.status = 'hard_locked'
    period_row.hard_lock_approved_by_id = actor_id
    period_row.hard_locked_at = _utc_now()
    record_security_event(
        db,
        action='period_hard_locked',
        entity_type='AccountingPeriod',
        entity_id=str(period_row.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'period': period_row.period,
            'audit_issue_reference': period_row.audit_issue_reference,
        },
    )
    db.commit()
    db.refresh(period_row)
    return period_row


def request_legal_recast(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    actor_id: UUID,
    *,
    statutory_section: str,
    tribunal_or_court_name: str,
    order_reference_number: str,
    order_date: date,
    board_resolution_reference: str,
    statutory_auditor_acknowledgement_ref: str,
    lookback_fy_count: int,
    items: list[dict[str, Any]],
) -> LegalReopeningAuthorization:
    """AD-14 Approach A Step 1: Request Companies Act Sec 130/131 legal recast authorization."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    if not items:
        raise HTTPException(status_code=422, detail='At least one legal recast manifest item is required')
    if statutory_section == 'companies_act_sec_130' and not (1 <= lookback_fy_count <= 8):
        raise HTTPException(status_code=422, detail='Sec 130 lookback_fy_count must be between 1 and 8')
    if statutory_section == 'companies_act_sec_131' and not (1 <= lookback_fy_count <= 3):
        raise HTTPException(status_code=422, detail='Sec 131 lookback_fy_count must be between 1 and 3')

    auth = LegalReopeningAuthorization(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        statutory_section=statutory_section,
        tribunal_or_court_name=tribunal_or_court_name.strip(),
        order_reference_number=order_reference_number.strip(),
        order_date=order_date,
        board_resolution_reference=board_resolution_reference.strip(),
        statutory_auditor_acknowledgement_ref=statutory_auditor_acknowledgement_ref.strip(),
        lookback_fy_count=lookback_fy_count,
        requested_by_id=actor_id,
        status='pending_approval',
    )
    db.add(auth)
    db.flush()

    company = db.get(Company, company_id)
    fy_start_month = company.fiscal_year_start_month if company is not None else 4
    curr_fy_start, _ = fiscal_year_bounds(order_date, fy_start_month)

    for item in items:
        period_row = db.scalar(
            select(AccountingPeriod).where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == book.id,
                AccountingPeriod.id == item['accounting_period_id'],
            )
        )
        if period_row is None or period_row.status != 'hard_locked':
            raise HTTPException(status_code=409, detail='Legal recast items must target hard_locked periods only')
        # REV-HIGH-03: Enforce statutory lookback_fy_count against target period FY
        target_fy_start, _ = fiscal_year_bounds(period_row.start_date, fy_start_month)
        fy_distance = curr_fy_start.year - target_fy_start.year
        if fy_distance < 0 or fy_distance > lookback_fy_count:
            raise HTTPException(
                status_code=422,
                detail=f'Target period {period_row.period} (FY distance={fy_distance}) exceeds lookback_fy_count={lookback_fy_count}',
            )
        fin = db.scalar(
            select(AssetFinancial).where(
                AssetFinancial.company_id == company_id,
                AssetFinancial.book_id == book.id,
                AssetFinancial.asset_id == item['asset_id'],
            )
        )
        if fin is None:
            raise HTTPException(status_code=404, detail=f"Asset financial profile not found for {item['asset_id']}")
        if fin.financial_status == 'disposed':
            raise HTTPException(status_code=409, detail='Cannot request legal recast for a disposed asset')
        delta = Decimal(str(item['delta_amount']))
        if delta == ZERO:
            raise HTTPException(status_code=422, detail='Legal recast delta_amount must be non-zero')
        db.add(
            LegalReopeningAuthorizationItem(
                id=uuid4(),
                authorization_id=auth.id,
                company_id=company_id,
                book_id=book.id,
                asset_id=item['asset_id'],
                accounting_period_id=period_row.id,
                delta_amount=delta,
            )
        )

    record_security_event(
        db,
        action='legal_recast_requested',
        entity_type='LegalReopeningAuthorization',
        entity_id=str(auth.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'statutory_section': statutory_section, 'order_reference_number': order_reference_number},
    )
    db.commit()
    db.refresh(auth)
    return auth


def approve_legal_recast(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    authorization_id: UUID,
    actor_id: UUID,
) -> LegalReopeningAuthorization:
    """AD-14 Approach A Step 2: Distinct checker approves legal recast (72h window)."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    auth = db.scalar(
        select(LegalReopeningAuthorization).where(
            LegalReopeningAuthorization.company_id == company_id,
            LegalReopeningAuthorization.book_id == book.id,
            LegalReopeningAuthorization.id == authorization_id,
        )
    )
    if auth is None:
        raise HTTPException(status_code=404, detail='Legal recast authorization not found')
    if auth.status != 'pending_approval':
        raise HTTPException(status_code=409, detail=f"Authorization in status '{auth.status}' cannot be approved")
    if auth.requested_by_id == actor_id:
        emit_sod_denied(
            db,
            actor_id=actor_id,
            company_id=company_id,
            control_name='legal_recast_approval_sod',
            resource_type='LegalReopeningAuthorization',
            resource_id=str(auth.id),
            attempted_action='legal_recast.approve',
            denial_reason='requester_cannot_approve_legal_recast',
            maker_id=auth.requested_by_id,
        )
        raise HTTPException(status_code=403, detail='Maker-checker SoD violation: requester cannot approve own legal recast')

    now = _utc_now()
    auth.status = 'approved'
    auth.approved_by_id = actor_id
    auth.approved_at = now
    auth.expires_at = now + timedelta(hours=72)
    record_security_event(
        db,
        action='legal_recast_approved',
        entity_type='LegalReopeningAuthorization',
        entity_id=str(auth.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'order_reference_number': auth.order_reference_number},
    )
    db.commit()
    db.refresh(auth)
    return auth


def execute_legal_recast(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    authorization_id: UUID,
    actor_id: UUID,
    idempotency_key: str,
) -> tuple[LegalReopeningAuthorization, bool]:
    """AD-14 Approach A Step 3: Atomically post append-only entry_type='legal_recast' entries."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    payload = {'authorization_id': str(authorization_id)}
    existing_idem, payload_hash = _check_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='legal_recast.execute',
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if existing_idem is not None:
        auth = db.get(LegalReopeningAuthorization, existing_idem.resource_id)
        if auth is not None:
            return auth, True

    is_pg = db.bind is not None and db.bind.dialect.name == 'postgresql'
    items = list(
        db.scalars(
            select(LegalReopeningAuthorizationItem)
            .where(LegalReopeningAuthorizationItem.authorization_id == authorization_id)
            .order_by(LegalReopeningAuthorizationItem.asset_id.asc(), LegalReopeningAuthorizationItem.id.asc())
        ).all()
    )

    # REV-HIGH-03: Canonical lock order (Tier 1 periods -> Tier 2 assets -> Tier 3 asset_financials -> Tier 3.5 auth)
    period_ids = sorted({i.accounting_period_id for i in items})
    asset_ids = sorted({i.asset_id for i in items})
    periods_by_id: dict[UUID, AccountingPeriod] = {}
    if period_ids:
        p_stmt = (
            select(AccountingPeriod)
            .where(
                AccountingPeriod.company_id == company_id,
                AccountingPeriod.book_id == book.id,
                AccountingPeriod.id.in_(period_ids),
            )
            .order_by(AccountingPeriod.id.asc())
        )
        if is_pg:
            p_stmt = p_stmt.with_for_update(read=True)
        periods_by_id = {p.id: p for p in db.scalars(p_stmt).all()}

    assets_by_id: dict[UUID, Asset] = {}
    fins_by_asset: dict[UUID, AssetFinancial] = {}
    if asset_ids:
        a_stmt = select(Asset).where(Asset.company_id == company_id, Asset.id.in_(asset_ids)).order_by(Asset.id.asc())
        if is_pg:
            a_stmt = a_stmt.with_for_update(key_share=True)
        assets_by_id = {a.id: a for a in db.scalars(a_stmt).all()}

        f_stmt = (
            select(AssetFinancial)
            .where(
                AssetFinancial.company_id == company_id,
                AssetFinancial.book_id == book.id,
                AssetFinancial.asset_id.in_(asset_ids),
            )
            .order_by(AssetFinancial.book_id.asc(), AssetFinancial.asset_id.asc())
        )
        if is_pg:
            f_stmt = f_stmt.with_for_update()
        fins_by_asset = {f.asset_id: f for f in db.scalars(f_stmt).all()}

    auth_stmt = select(LegalReopeningAuthorization).where(
        LegalReopeningAuthorization.company_id == company_id,
        LegalReopeningAuthorization.book_id == book.id,
        LegalReopeningAuthorization.id == authorization_id,
    )
    if is_pg:
        auth_stmt = auth_stmt.with_for_update()
    auth = db.scalar(auth_stmt)
    if auth is None:
        raise HTTPException(status_code=404, detail='Legal recast authorization not found')
    now = _utc_now()
    if auth.status != 'approved' or auth.consumed_at is not None:
        raise HTTPException(status_code=409, detail=f"Legal recast authorization is '{auth.status}' and cannot be executed")
    expires_at = auth.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            raise HTTPException(status_code=409, detail='Legal recast authorization has expired')

    company = db.get(Company, company_id)
    fy_start_month = company.fiscal_year_start_month if company is not None else 4
    order_fy_start, _ = fiscal_year_bounds(auth.order_date, fy_start_month)

    for item in items:
        period_row = periods_by_id.get(item.accounting_period_id)
        if period_row is None or period_row.status != 'hard_locked':
            raise HTTPException(status_code=409, detail='All legal recast items must reference hard_locked periods')
        target_fy_start, _ = fiscal_year_bounds(period_row.start_date, fy_start_month)
        fy_distance = order_fy_start.year - target_fy_start.year
        if fy_distance < 0 or fy_distance > auth.lookback_fy_count:
            raise HTTPException(
                status_code=422,
                detail=f'Target period {period_row.period} exceeds authorized lookback_fy_count={auth.lookback_fy_count}',
            )
        asset = assets_by_id.get(item.asset_id)
        if asset is None or asset.status in ('reversed', 'disposed'):
            raise HTTPException(status_code=409, detail=f'Cannot execute legal recast on reversed or disposed asset {item.asset_id}')
        fin = fins_by_asset.get(item.asset_id)
        if fin is None:
            raise HTTPException(status_code=404, detail=f'Asset financial profile not found for {item.asset_id}')
        if fin.financial_status == 'disposed':
            raise HTTPException(status_code=409, detail=f'Cannot execute legal recast on disposed asset {item.asset_id}')
        new_accum = fin.accumulated_depreciation + item.delta_amount
        new_bv = fin.capitalised_cost - new_accum
        if new_accum < ZERO or new_bv < fin.residual_value:
            raise HTTPException(status_code=409, detail='Legal recast delta violates accumulated depreciation or residual bounds')
        next_seq = allocate_next_ledger_sequence(db, company_id, book.id, item.asset_id)
        entry = AssetDepreciationEntry(
            id=uuid4(),
            company_id=company_id,
            book_id=book.id,
            asset_id=item.asset_id,
            accounting_period_id=period_row.id,
            ledger_sequence=next_seq,
            entry_type='legal_recast',
            period=period_row.period,
            period_start_date=period_row.start_date,
            period_end_date=period_row.end_date,
            depreciation_amount=item.delta_amount,
            accumulated_depreciation_after=new_accum,
            book_value_after=new_bv,
            method=fin.depreciation_method,
            legal_authorization_item_id=item.id,
            calculation_snapshot={
                'statutory_section': auth.statutory_section,
                'order_reference_number': auth.order_reference_number,
                'delta_amount': str(item.delta_amount),
            },
            posted_by_id=actor_id,
            notes=f'Legal recast {auth.order_reference_number}',
        )
        db.add(entry)
        db.flush()
        fin.accumulated_depreciation = new_accum
        fin.current_book_value = new_bv
        # REV-HIGH-02: Synchronize financial_status when negative/positive recast crosses residual threshold
        fin.financial_status = 'fully_depreciated' if new_bv <= fin.residual_value else 'active'
        item.consumed_at = now

    fy_start_d, fy_end_d = fiscal_year_bounds(now.date(), fy_start_month)
    exec_fy = (
        f'FY{fy_start_d.year}'
        if fy_start_d.year == fy_end_d.year
        else f'FY{fy_start_d.year}-{str(fy_end_d.year)[-2:]}'
    )

    auth.status = 'executed'
    auth.consumed_at = now
    auth.execution_fy = exec_fy
    _record_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='legal_recast.execute',
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        resource_id=auth.id,
        response_status=200,
        actor_id=actor_id,
    )
    record_security_event(
        db,
        action='legal_recast_executed',
        entity_type='LegalReopeningAuthorization',
        entity_id=str(auth.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'order_reference_number': auth.order_reference_number,
            'execution_fy': exec_fy,
            'item_count': len(items),
        },
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        orig = getattr(exc, 'orig', None)
        diag = getattr(orig, 'diag', None)
        constraint_name = getattr(diag, 'constraint_name', '') or ''
        err_text = f'{constraint_name} {orig}'.lower()
        if 'uq_legal_reopening_auth_sec131_company_fy' in err_text:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Companies Act Sec 131(1) allows at most one executed voluntary revision per company per financial year ({exec_fy})',
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Legal recast conflict ({constraint_name or "integrity constraint"}); refresh and retry',
        ) from exc
    db.refresh(auth)
    return auth, False


def request_basis_correction(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    actor_id: UUID,
    *,
    correction_reason: str,
    target_fields: dict[str, Any],
) -> AssetFinancialBasisCorrectionApproval:
    """AD-15 Controlled Option B Step 1: Request zero-balance basis correction with 11 typed target_* cols."""
    clean_reason = (correction_reason or '').strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail='Non-blank correction_reason is required')
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id))
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status in ('reversed', 'disposed'):
        raise HTTPException(status_code=409, detail=f'Cannot request basis correction on a {asset.status} asset')
    fin = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
    )
    if fin is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if fin.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot request basis correction on a disposed asset')
    if fin.hfs_depreciation_suspended:
        raise HTTPException(status_code=409, detail='Cannot request basis correction on an HFS-suspended asset')

    # REV-MED-03: Validate all target domain constraints before persisting approval request
    target_cost = Decimal(str(target_fields.get('capitalised_cost', fin.capitalised_cost)))
    target_residual = Decimal(str(target_fields.get('residual_value', fin.residual_value)))
    target_life = int(target_fields.get('useful_life_months', fin.useful_life_months))
    target_method = str(target_fields.get('depreciation_method', fin.depreciation_method))
    if 'wdv_annual_rate' in target_fields and target_fields['wdv_annual_rate'] is not None:
        target_wdv_rate: Decimal | None = Decimal(str(target_fields['wdv_annual_rate']))
    elif target_method == 'straight_line':
        target_wdv_rate = None
    else:
        target_wdv_rate = fin.wdv_annual_rate

    if target_cost <= ZERO:
        raise HTTPException(status_code=422, detail='target capitalised_cost must be positive')
    if target_residual < ZERO or target_residual > target_cost:
        raise HTTPException(status_code=422, detail='target residual_value must be in [0, capitalised_cost]')
    if target_life < 1 or target_life > 1200:
        raise HTTPException(status_code=422, detail='target useful_life_months must be between 1 and 1200')
    if target_method not in ('straight_line', 'wdv'):
        raise HTTPException(status_code=422, detail=f'Unsupported depreciation_method: {target_method}')
    if target_method == 'wdv' and (target_wdv_rate is None or target_wdv_rate <= ZERO or target_wdv_rate > Decimal('100')):
        raise HTTPException(status_code=422, detail='wdv method requires wdv_annual_rate in (0, 100]')
    if target_method == 'straight_line' and target_wdv_rate is not None:
        raise HTTPException(status_code=422, detail='straight_line method cannot specify wdv_annual_rate')

    approval = AssetFinancialBasisCorrectionApproval(
        id=uuid4(),
        company_id=company_id,
        book_id=book.id,
        asset_id=asset_id,
        asset_financial_id=fin.id,
        requested_by_id=actor_id,
        correction_reason=clean_reason,
        target_capitalised_cost=target_cost,
        target_residual_value=target_residual,
        target_useful_life_months=target_life,
        target_depreciation_method=target_method,
        target_available_for_use_date=target_fields.get('available_for_use_date', fin.available_for_use_date),
        target_wdv_annual_rate=target_wdv_rate,
        target_transaction_currency=target_fields.get('transaction_currency', fin.transaction_currency),
        target_transaction_cost=(
            Decimal(str(target_fields['transaction_cost']))
            if target_fields.get('transaction_cost') is not None
            else fin.transaction_cost
        ),
        target_historical_fx_rate=(
            Decimal(str(target_fields['historical_fx_rate']))
            if target_fields.get('historical_fx_rate') is not None
            else fin.historical_fx_rate
        ),
        target_fx_rate_date=target_fields.get('fx_rate_date', fin.fx_rate_date),
        target_fx_rate_source=target_fields.get('fx_rate_source', fin.fx_rate_source),
        status='pending_approval',
    )
    db.add(approval)
    db.flush()
    record_security_event(
        db,
        action='basis_correction_requested',
        entity_type='AssetFinancialBasisCorrectionApproval',
        entity_id=str(approval.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'asset_id': str(asset_id), 'reason': clean_reason},
    )
    db.commit()
    db.refresh(approval)
    return approval


def approve_basis_correction(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    approval_id: UUID,
    actor_id: UUID,
) -> AssetFinancialBasisCorrectionApproval:
    """AD-15 Controlled Option B Step 2: Distinct checker approves basis correction (24h window)."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    approval = db.scalar(
        select(AssetFinancialBasisCorrectionApproval).where(
            AssetFinancialBasisCorrectionApproval.company_id == company_id,
            AssetFinancialBasisCorrectionApproval.book_id == book.id,
            AssetFinancialBasisCorrectionApproval.asset_id == asset_id,
            AssetFinancialBasisCorrectionApproval.id == approval_id,
        )
    )
    if approval is None:
        raise HTTPException(status_code=404, detail='Basis correction approval not found')
    if approval.status != 'pending_approval':
        raise HTTPException(status_code=409, detail=f"Approval in status '{approval.status}' cannot be approved")
    if approval.requested_by_id == actor_id:
        emit_sod_denied(
            db,
            actor_id=actor_id,
            company_id=company_id,
            control_name='basis_correction_approval_sod',
            resource_type='AssetFinancialBasisCorrectionApproval',
            resource_id=str(approval.id),
            attempted_action='basis_correction.approve',
            denial_reason='requester_cannot_approve_basis_correction',
            maker_id=approval.requested_by_id,
        )
        raise HTTPException(status_code=403, detail='Maker-checker SoD violation: requester cannot approve own basis correction')

    now = _utc_now()
    approval.status = 'approved'
    approval.approved_by_id = actor_id
    approval.approved_at = now
    approval.expires_at = now + timedelta(hours=24)
    record_security_event(
        db,
        action='basis_correction_approved',
        entity_type='AssetFinancialBasisCorrectionApproval',
        entity_id=str(approval.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={'book_id': str(book.id), 'asset_id': str(asset_id)},
    )
    db.commit()
    db.refresh(approval)
    return approval


def execute_basis_correction(
    db: Session,
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    approval_id: UUID,
    actor_id: UUID,
    idempotency_key: str,
) -> tuple[AssetFinancial, bool]:
    """AD-15 Controlled Option B Step 3: Atomically apply approved 11-column target & consume single-use row."""
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    payload = {'asset_id': str(asset_id), 'approval_id': str(approval_id)}
    existing_idem, payload_hash = _check_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='basis_correction.execute',
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if existing_idem is not None:
        fin = db.scalar(
            select(AssetFinancial).where(
                AssetFinancial.company_id == company_id,
                AssetFinancial.book_id == book.id,
                AssetFinancial.asset_id == asset_id,
            )
        )
        if fin is not None:
            return fin, True

    is_pg = db.bind is not None and db.bind.dialect.name == 'postgresql'
    # Canonical Lock Order: Tier 0 (book) -> Tier 1 (periods) -> Tier 2 (asset) -> Tier 3 (asset_financial) -> Tier 3.5 (approval)
    asset_stmt = select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id)
    if is_pg:
        asset_stmt = asset_stmt.with_for_update(key_share=True)
    asset = db.scalar(asset_stmt)
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    if asset.status in ('reversed', 'disposed'):
        raise HTTPException(status_code=409, detail=f'Cannot execute basis correction on a {asset.status} asset')
    fin_stmt = select(AssetFinancial).where(
        AssetFinancial.company_id == company_id,
        AssetFinancial.book_id == book.id,
        AssetFinancial.asset_id == asset_id,
    )
    if is_pg:
        fin_stmt = fin_stmt.with_for_update()
    fin = db.scalar(fin_stmt)
    if fin is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if fin.financial_status == 'disposed' or fin.hfs_depreciation_suspended:
        raise HTTPException(status_code=409, detail='Cannot execute basis correction on a disposed or HFS-suspended asset')

    appr_stmt = select(AssetFinancialBasisCorrectionApproval).where(
        AssetFinancialBasisCorrectionApproval.company_id == company_id,
        AssetFinancialBasisCorrectionApproval.book_id == book.id,
        AssetFinancialBasisCorrectionApproval.asset_financial_id == fin.id,
        AssetFinancialBasisCorrectionApproval.id == approval_id,
    )
    if is_pg:
        appr_stmt = appr_stmt.with_for_update()
    approval = db.scalar(appr_stmt)
    if approval is None:
        raise HTTPException(status_code=404, detail='Basis correction approval not found')

    now = _utc_now()
    if approval.status != 'approved' or approval.consumed_at is not None:
        raise HTTPException(status_code=409, detail=f"Basis correction approval is '{approval.status}' and cannot be executed")
    expires_at = approval.expires_at
    if expires_at is not None:
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at <= now:
            raise HTTPException(status_code=409, detail='Basis correction approval has expired')

    # Verify zero net active entries, zero accum, zero disposals, zero hard_locked reversed periods
    active_by_asset = _active_entries_for_book(db, company_id, book.id)
    if fin.accumulated_depreciation != ZERO or active_by_asset.get(asset_id):
        raise HTTPException(status_code=409, detail='Basis correction requires zero accumulated depreciation and zero active entries')
    has_disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if has_disposal is not None:
        raise HTTPException(status_code=409, detail='Cannot execute basis correction on disposed asset')

    has_locked = db.scalar(
        select(AssetDepreciationEntry.id)
        .join(
            AccountingPeriod,
            (AccountingPeriod.company_id == AssetDepreciationEntry.company_id)
            & (AccountingPeriod.book_id == AssetDepreciationEntry.book_id)
            & (AccountingPeriod.id == AssetDepreciationEntry.accounting_period_id),
        )
        .where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.asset_id == asset_id,
            AccountingPeriod.status == 'hard_locked',
        )
    )
    if has_locked is not None:
        raise HTTPException(status_code=409, detail='Cannot execute basis correction when prior entries belong to a hard_locked period')

    before_state = {
        'capitalised_cost': str(fin.capitalised_cost),
        'residual_value': str(fin.residual_value),
        'useful_life_months': fin.useful_life_months,
        'depreciation_method': fin.depreciation_method,
        'available_for_use_date': fin.available_for_use_date.isoformat() if fin.available_for_use_date else None,
        'wdv_annual_rate': str(fin.wdv_annual_rate) if fin.wdv_annual_rate is not None else None,
    }

    fin.capitalised_cost = approval.target_capitalised_cost
    fin.residual_value = approval.target_residual_value
    fin.useful_life_months = approval.target_useful_life_months
    fin.depreciation_method = approval.target_depreciation_method
    fin.available_for_use_date = approval.target_available_for_use_date
    fin.wdv_annual_rate = approval.target_wdv_annual_rate
    fin.transaction_currency = approval.target_transaction_currency
    fin.transaction_cost = approval.target_transaction_cost
    fin.historical_fx_rate = approval.target_historical_fx_rate
    fin.fx_rate_date = approval.target_fx_rate_date
    fin.fx_rate_source = approval.target_fx_rate_source
    fin.current_book_value = fin.capitalised_cost  # accum == 0.00
    fin.financial_status = 'fully_depreciated' if fin.current_book_value <= fin.residual_value else 'active'
    db.flush()

    approval.status = 'consumed'
    approval.consumed_at = now

    _record_idempotency(
        db,
        company_id=company_id,
        book_id=book.id,
        operation='basis_correction.execute',
        idempotency_key=idempotency_key,
        payload_hash=payload_hash,
        resource_id=approval.id,
        response_status=200,
        actor_id=actor_id,
    )
    record_security_event(
        db,
        action='asset_financial_basis_corrected',
        entity_type='AssetFinancial',
        entity_id=str(fin.id),
        actor_id=actor_id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'approval_id': str(approval.id),
            'requested_by_id': str(approval.requested_by_id),
            'approved_by_id': str(approval.approved_by_id),
            'correction_reason': approval.correction_reason,
            'before': before_state,
            'after': {
                'capitalised_cost': str(fin.capitalised_cost),
                'residual_value': str(fin.residual_value),
                'useful_life_months': fin.useful_life_months,
                'depreciation_method': fin.depreciation_method,
                'available_for_use_date': fin.available_for_use_date.isoformat() if fin.available_for_use_date else None,
                'wdv_annual_rate': str(fin.wdv_annual_rate) if fin.wdv_annual_rate is not None else None,
            },
        },
    )
    db.commit()
    db.refresh(fin)
    return fin, False
