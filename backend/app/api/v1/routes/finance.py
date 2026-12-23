from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.database import get_db
from app.depreciation_calculator import check_wdv_rate_coherence
from app.depreciation_run_service import (
    acknowledge_run_exceptions,
    approve_basis_correction,
    approve_depreciation_run,
    approve_legal_recast,
    approve_period_hard_lock,
    cancel_depreciation_run,
    create_depreciation_run,
    execute_basis_correction,
    execute_legal_recast,
    post_depreciation_run,
    preview_depreciation_run,
    request_basis_correction,
    request_legal_recast,
    request_period_hard_lock,
    reverse_depreciation_entry,
    suspend_asset_hfs,
)
from app.finance_service import (
    activate_category_policy_version,
    adjust_financial_profile,
    approve_asset_disposal,
    calculate_depreciation_schedule,
    close_accounting_period,
    create_asset_book,
    create_category_policy_version,
    create_custom_accounting_period,
    dispose_asset,
    generate_fiscal_year_periods,
    get_category_financial_policy,
    get_or_create_financial,
    list_accounting_periods,
    list_asset_books,
    list_category_financial_policies,
    list_category_policy_versions,
    post_batch_depreciation,
    post_single_depreciation,
    reopen_accounting_period,
    resolve_company_book,
    resolve_effective_category_policy,
    update_asset_book,
    update_draft_policy_version,
    update_financial_profile,
)
from app.models import (
    Asset,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    AssetFinancialBasisCorrectionApproval,
    DepreciationRun,
    DepreciationRunItem,
    LegalReopeningAuthorization,
    LegalReopeningAuthorizationItem,
)
from app.schemas import (
    AccountingPeriodCustomCreate,
    AccountingPeriodGenerateFY,
    AccountingPeriodRead,
    AccountingPeriodReopen,
    AssetBookCreate,
    AssetBookRead,
    AssetBookUpdate,
    AssetCategoryFinancialPolicyDraftUpdate,
    AssetCategoryFinancialPolicyRead,
    AssetCategoryFinancialPolicyVersionCreate,
    AssetDepreciationEntryRead,
    AssetDisposalCreate,
    AssetDisposalRead,
    AssetFinancialAdjust,
    AssetFinancialCreate,
    AssetFinancialRead,
    AssetFinancialUpdate,
    BatchDepreciationRequest,
    BatchDepreciationResult,
    DepreciationPostRequest,
    DepreciationScheduleItem,
)
from app.security import (
    CurrentActor,
    apply_asset_site_scope,
    assert_book_in_scope,
    assert_company_wide_scope,
    assert_site_in_scope,
    current_actor,
    emit_scope_denied,
    get_actor_book_scope,
    get_actor_site_scope,
    require_permission,
)
from app.services import get_company, get_scoped

router = APIRouter(
    prefix='/companies/{company_id}',
    tags=['finance'],
    dependencies=[Depends(current_actor)],
)


def _require_company_wide_scope(
    db: Session,
    actor: CurrentActor,
    company_id: UUID,
    *,
    resource_type: str = 'Company',
    attempted_action: str = 'company_wide_financial_operation',
) -> None:
    """Reject site-restricted users from mutating company-wide financial policies, books, or periods (N-3)."""
    assert_company_wide_scope(
        db,
        actor.user.id,
        company_id,
        resource_type=resource_type,
        attempted_action=attempted_action,
        detail='This company-wide financial operation requires unrestricted company-level access',
    )


# ---------------------------------------------------------------------------
# Stage 1 CP2 / CP4: Asset Books (Company-Scoped)
# ---------------------------------------------------------------------------

@router.get('/books', response_model=list[AssetBookRead])
def get_books(
    company_id: UUID,
    status_filter: str | None = Query(default=None, alias='status'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    allowed_books = get_actor_book_scope(db, actor.user.id, company_id)
    return list_asset_books(db, company_id, allowed_book_ids=allowed_books, status_filter=status_filter)


@router.post('/books', response_model=AssetBookRead, status_code=status.HTTP_201_CREATED)
def add_book(
    company_id: UUID,
    payload: AssetBookCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.book.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetBook', attempted_action='asset_book.create')
    if get_actor_book_scope(db, actor.user.id, company_id) is not None:
        emit_scope_denied(
            db,
            actor_id=actor.user.id,
            company_id=company_id,
            scope_type='book',
            resource_type='AssetBook',
            resource_id=str(company_id),
            attempted_action='asset_book.create',
            denial_reason='book_restricted_actor_denied_book_creation',
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Creating accounting books requires unrestricted book-level access',
        )
    return create_asset_book(db, company_id, payload, actor.user.id)


@router.get('/books/{book_id}', response_model=AssetBookRead)
def get_book(
    company_id: UUID,
    book_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id)
    return book


@router.patch('/books/{book_id}', response_model=AssetBookRead)
def edit_book(
    company_id: UUID,
    book_id: UUID,
    payload: AssetBookUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.book.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetBook', attempted_action='asset_book.update')
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id)
    return update_asset_book(db, company_id, book.id, payload, actor.user.id)


# ---------------------------------------------------------------------------
# Stage 1 CP4: Explicit Book-Scoped Asset Financial Routes
# ---------------------------------------------------------------------------

@router.get(
    '/books/{book_id}/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def get_asset_financial(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset.id,
        )
    )
    if financial is None:
        raise HTTPException(status_code=404, detail='Asset financial profile is not configured')
    return financial


@router.put(
    '/books/{book_id}/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def configure_asset_financial(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    get_company(db, company_id, active=True)
    # Tier 0: AssetBook (FOR KEY SHARE) before Tier 2: Asset (FOR NO KEY UPDATE)
    book = resolve_company_book(db, company_id, book_id, lock_mode='key_share')
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    existing = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
    )
    if existing is None:
        if asset.status in ('disposed', 'reversed'):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f'Cannot configure financial profile of a {asset.status} asset',
            )
        try:
            financial = get_or_create_financial(
                db, company_id, asset, defaults=payload, book_id=book.id, flush=False
            )
            db.commit()
            db.refresh(financial)
            return financial
        except IntegrityError as exc:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail='Asset financial profile was concurrently configured; refresh and retry',
            ) from exc
    else:
        update_payload = AssetFinancialUpdate(**payload.model_dump())
        return update_financial_profile(db, company_id, asset_id, update_payload, actor.user.id, book_id=book.id)


@router.patch(
    '/books/{book_id}/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def edit_asset_financial(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return update_financial_profile(db, company_id, asset_id, payload, actor.user.id, book_id=book.id)


@router.post(
    '/books/{book_id}/assets/{asset_id}/financial/adjust',
    response_model=AssetFinancialRead,
)
def adjust_financial(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialAdjust,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return adjust_financial_profile(db, company_id, asset_id, payload, actor.user.id, book_id=book.id)


@router.get(
    '/books/{book_id}/assets/{asset_id}/depreciation-schedule',
    response_model=list[DepreciationScheduleItem],
)
def get_depreciation_schedule(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return calculate_depreciation_schedule(db, company_id, asset_id, book_id=book.id)


@router.post(
    '/books/{book_id}/assets/{asset_id}/depreciation-entries',
    response_model=AssetDepreciationEntryRead,
    status_code=status.HTTP_201_CREATED,
)
def post_depreciation(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    payload: DepreciationPostRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.post')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDepreciationEntry')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return post_single_depreciation(
        db,
        company_id=company_id,
        asset_id=asset_id,
        period=payload.period,
        user_id=actor.user.id,
        notes=payload.notes,
        book_id=book.id,
    )


@router.get(
    '/books/{book_id}/assets/{asset_id}/depreciation-entries',
    response_model=list[AssetDepreciationEntryRead],
)
def list_depreciation_entries(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDepreciationEntry')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return db.scalars(
        select(AssetDepreciationEntry)
        .where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.asset_id == asset_id,
        )
        .order_by(AssetDepreciationEntry.period.desc(), AssetDepreciationEntry.ledger_sequence.desc())
    ).all()


@router.post(
    '/books/{book_id}/depreciation-entries/batch',
    response_model=BatchDepreciationResult,
)
def batch_post_depreciation(
    company_id: UUID,
    book_id: UUID,
    payload: BatchDepreciationRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.post')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDepreciationEntry')
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    return post_batch_depreciation(
        db,
        company_id=company_id,
        period=payload.period,
        user_id=actor.user.id,
        notes=payload.notes,
        allowed_site_ids=allowed_sites,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/assets/{asset_id}/dispose',
    response_model=AssetDisposalRead,
    status_code=status.HTTP_201_CREATED,
)
def dispose(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    payload: AssetDisposalCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.disposal.request')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDisposal')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return dispose_asset(
        db,
        company_id=company_id,
        asset_id=asset_id,
        payload=payload,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/assets/{asset_id}/disposal/approve',
    response_model=AssetDisposalRead,
)
def approve_disposal(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.disposal.approve')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDisposal')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return approve_asset_disposal(
        db,
        company_id=company_id,
        asset_id=asset_id,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.get(
    '/books/{book_id}/assets/{asset_id}/disposal',
    response_model=AssetDisposalRead,
)
def get_asset_disposal(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDisposal')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    disposal = db.scalar(
        select(AssetDisposal).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.book_id == book.id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if disposal is None:
        raise HTTPException(status_code=404, detail='Disposal record not found for this asset')
    return disposal


# ---------------------------------------------------------------------------
# Stage 1 CP4: Explicit Book-Scoped Accounting Periods
# ---------------------------------------------------------------------------

@router.get(
    '/books/{book_id}/accounting-periods',
    response_model=list[AccountingPeriodRead],
)
def get_accounting_periods(
    company_id: UUID,
    book_id: UUID,
    fiscal_year_label: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias='status'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return list_accounting_periods(
        db,
        company_id=company_id,
        fiscal_year_label=fiscal_year_label,
        status_filter=status_filter,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/accounting-periods/generate-fy',
    response_model=list[AccountingPeriodRead],
    status_code=status.HTTP_201_CREATED,
)
def generate_fy_periods(
    company_id: UUID,
    book_id: UUID,
    payload: AccountingPeriodGenerateFY,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.generate_fy'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return generate_fiscal_year_periods(
        db,
        company_id=company_id,
        fiscal_year_start_year=payload.fiscal_year_start_year,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/accounting-periods/custom',
    response_model=AccountingPeriodRead,
    status_code=status.HTTP_201_CREATED,
)
def add_custom_period(
    company_id: UUID,
    book_id: UUID,
    payload: AccountingPeriodCustomCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.create_custom'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return create_custom_accounting_period(
        db,
        company_id=company_id,
        payload=payload,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/accounting-periods/{period_id}/close',
    response_model=AccountingPeriodRead,
)
def close_period(
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.close')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.close'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return close_accounting_period(
        db, company_id=company_id, period_id=period_id, user_id=actor.user.id, book_id=book.id
    )


@router.post(
    '/books/{book_id}/accounting-periods/{period_id}/reopen',
    response_model=AccountingPeriodRead,
)
def reopen_period(
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    payload: AccountingPeriodReopen,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.close')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.reopen'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    from app.security import actor_has_permission as _actor_has_permission

    can_clear_hard_lock = _actor_has_permission(db, actor.user.id, company_id, 'finance.period.hard_lock')
    return reopen_accounting_period(
        db,
        company_id=company_id,
        period_id=period_id,
        reason=payload.reason,
        user_id=actor.user.id,
        book_id=book.id,
        can_clear_hard_lock=can_clear_hard_lock,
    )


# ---------------------------------------------------------------------------
# Stage 1 CP4: Explicit Book-Scoped Immutable Category Financial Policies
# ---------------------------------------------------------------------------

@router.get(
    '/books/{book_id}/policies',
    response_model=list[AssetCategoryFinancialPolicyRead],
)
def list_policies(
    company_id: UUID,
    book_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return list_category_financial_policies(db, company_id=company_id, book_id=book.id)


@router.get(
    '/books/{book_id}/policies/{category_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def get_policy(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return get_category_financial_policy(db, company_id=company_id, category_id=category_id, book_id=book.id)


@router.get(
    '/books/{book_id}/policies/{category_id}/versions',
    response_model=list[AssetCategoryFinancialPolicyRead],
)
def list_policy_versions(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return list_category_policy_versions(db, company_id=company_id, category_id=category_id, book_id=book.id)


@router.post(
    '/books/{book_id}/policies/{category_id}/versions',
    response_model=AssetCategoryFinancialPolicyRead,
    status_code=status.HTTP_201_CREATED,
)
def create_policy_version(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyVersionCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.policy.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AssetCategoryFinancialPolicy', attempted_action='policy_version.create'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return create_category_policy_version(
        db,
        company_id=company_id,
        category_id=category_id,
        payload=payload,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.patch(
    '/books/{book_id}/policies/{category_id}/versions/{version_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def edit_draft_policy_version(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    version_id: UUID,
    payload: AssetCategoryFinancialPolicyDraftUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.policy.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db,
        actor,
        company_id,
        resource_type='AssetCategoryFinancialPolicy',
        attempted_action='policy_version.update_draft',
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return update_draft_policy_version(
        db,
        company_id=company_id,
        category_id=category_id,
        version_id=version_id,
        payload=payload,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.post(
    '/books/{book_id}/policies/{category_id}/versions/{version_id}/activate',
    response_model=AssetCategoryFinancialPolicyRead,
)
def activate_policy_version(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    version_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.policy.approve')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db,
        actor,
        company_id,
        resource_type='AssetCategoryFinancialPolicy',
        attempted_action='policy_version.activate',
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return activate_category_policy_version(
        db,
        company_id=company_id,
        category_id=category_id,
        version_id=version_id,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.get(
    '/books/{book_id}/policies/{category_id}/resolve',
    response_model=AssetCategoryFinancialPolicyRead,
)
def resolve_policy_as_of(
    company_id: UUID,
    book_id: UUID,
    category_id: UUID,
    as_of_date: date = Query(...),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return resolve_effective_category_policy(
        db,
        company_id=company_id,
        category_id=category_id,
        as_of_date=as_of_date,
        book_id=book.id,
    )


@router.get('/books/{book_id}/assets')
def list_book_financial_assets(
    company_id: UUID,
    book_id: UUID,
    hfs_suspended: bool | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    """IRA-MED-02: Book-scoped financial asset listing with strict hfs_suspended filter & tenant/book isolation."""
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    stmt = (
        select(AssetFinancial, Asset)
        .join(Asset, (Asset.company_id == AssetFinancial.company_id) & (Asset.id == AssetFinancial.asset_id))
        .where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
        )
        .order_by(Asset.asset_number.asc())
    )
    stmt = apply_asset_site_scope(stmt, allowed_sites)
    if hfs_suspended is True:
        stmt = stmt.where(
            AssetFinancial.hfs_depreciation_suspended.is_(True),
            AssetFinancial.financial_status != 'disposed',
            Asset.status != 'reversed',
        )
    elif hfs_suspended is False:
        stmt = stmt.where(AssetFinancial.hfs_depreciation_suspended.is_(False))

    disclaimer = (
        'Ind AS 105.15/25/27/38: Measure at lower of carrying amount and FVLCTS; present separately.'
        if book.accounting_framework == 'IND_AS'
        else 'AS 10(R) paras 57, 73: State at lower of carrying amount and NRV.'
    )
    rows = db.execute(stmt).all()
    return [
        {
            'asset_id': str(asset.id),
            'asset_number': asset.asset_number,
            'asset_financial_id': str(fin.id),
            'book_id': str(book.id),
            'financial_status': fin.financial_status,
            'depreciation_method': fin.depreciation_method,
            'capitalised_cost': str(fin.capitalised_cost),
            'accumulated_depreciation': str(fin.accumulated_depreciation),
            'current_book_value': str(fin.current_book_value),
            'hfs_depreciation_suspended': fin.hfs_depreciation_suspended,
            'hfs_classification_date': fin.hfs_classification_date.isoformat() if fin.hfs_classification_date else None,
            'hfs_reason': fin.hfs_reason,
            'framework_disclaimer': disclaimer if fin.hfs_depreciation_suspended else None,
        }
        for fin, asset in rows
    ]


# ---------------------------------------------------------------------------
# Stage 2A Book-Scoped Depreciation Runs, Reversals, HFS, Hard-Lock, Recast & AD-15
# ---------------------------------------------------------------------------

class DepreciationRunCreateBody(BaseModel):
    period: str = Field(..., min_length=4, max_length=16)
    notes: str | None = None


class ExceptionAckBody(BaseModel):
    reason: str = Field(..., min_length=1)


class ReversalBody(BaseModel):
    reason: str = Field(..., min_length=1)


class HfsSuspendBody(BaseModel):
    hfs_classification_date: date
    reason: str = Field(..., min_length=1)


class HardLockRequestBody(BaseModel):
    reason: str = Field(..., min_length=1)
    audit_issue_reference: str = Field(..., min_length=1, max_length=128)


class LegalRecastItemBody(BaseModel):
    asset_id: UUID
    accounting_period_id: UUID
    delta_amount: Decimal


class LegalRecastRequestBody(BaseModel):
    statutory_section: str
    tribunal_or_court_name: str
    order_reference_number: str
    order_date: date
    board_resolution_reference: str
    statutory_auditor_acknowledgement_ref: str
    lookback_fy_count: int
    items: list[LegalRecastItemBody]


class BasisCorrectionRequestBody(BaseModel):
    correction_reason: str = Field(..., min_length=1)
    capitalised_cost: Decimal | None = None
    residual_value: Decimal | None = None
    useful_life_months: int | None = None
    depreciation_method: str | None = None
    available_for_use_date: date | None = None
    wdv_annual_rate: Decimal | None = None
    transaction_currency: str | None = None
    transaction_cost: Decimal | None = None
    historical_fx_rate: Decimal | None = None
    fx_rate_date: date | None = None
    fx_rate_source: str | None = None


class WdvRateRevisionBody(BaseModel):
    wdv_annual_rate: Decimal = Field(..., gt=0, le=100)
    useful_life_months: int | None = Field(default=None, gt=0)
    residual_value: Decimal | None = Field(default=None, ge=0)
    change_reason: str = Field(..., min_length=1)


def _serialize_run(db: Session, run: DepreciationRun, *, include_items: bool = False) -> dict[str, Any]:
    items = list(
        db.scalars(
            select(DepreciationRunItem)
            .where(DepreciationRunItem.run_id == run.id)
            .order_by(DepreciationRunItem.asset_id.asc())
        ).all()
    )
    total_catch_up = sum((i.catch_up_amount for i in items), Decimal('0.00'))
    out: dict[str, Any] = {
        'id': str(run.id),
        'company_id': str(run.company_id),
        'book_id': str(run.book_id),
        'accounting_period_id': str(run.accounting_period_id),
        'period': run.period,
        'run_number': run.run_number,
        'status': run.status,
        'currency': run.currency,
        'total_assets_evaluated': run.total_assets_evaluated,
        'eligible_count': run.eligible_count,
        'posted_count': run.posted_count,
        'skipped_count': run.skipped_count,
        'error_count': run.error_count,
        'total_depreciation_amount': str(run.total_depreciation_amount),
        'total_catch_up_amount': str(total_catch_up),
        'has_catch_up_items': total_catch_up > Decimal('0'),
        'has_terminal_review_items': any(i.terminal_true_up_review_required for i in items),
        'created_by_id': str(run.created_by_id),
        'approved_by_id': str(run.approved_by_id) if run.approved_by_id else None,
        'posted_by_id': str(run.posted_by_id) if run.posted_by_id else None,
        'exception_acknowledged_by_id': str(run.exception_acknowledged_by_id) if run.exception_acknowledged_by_id else None,
        'exception_acknowledgement_reason': run.exception_acknowledgement_reason,
        'notes': run.notes,
        'created_at': run.created_at.isoformat() if run.created_at else None,
    }
    if include_items:
        out['items'] = [
            {
                'id': str(i.id),
                'asset_id': str(i.asset_id),
                'status': i.status,
                'skip_or_error_reason': i.skip_or_error_reason,
                'depreciation_method': i.depreciation_method,
                'opening_book_value': str(i.opening_book_value),
                'depreciation_amount': str(i.depreciation_amount),
                'catch_up_amount': str(i.catch_up_amount),
                'accumulated_depreciation_after': str(i.accumulated_depreciation_after),
                'closing_book_value': str(i.closing_book_value),
                'terminal_true_up_review_required': i.terminal_true_up_review_required,
                'posted_entry_id': str(i.posted_entry_id) if i.posted_entry_id else None,
                'catch_up_entry_id': str(i.catch_up_entry_id) if i.catch_up_entry_id else None,
                'calculation_snapshot': i.calculation_snapshot,
            }
            for i in items
        ]
    return out


@router.post('/books/{book_id}/depreciation-runs/preview')
def preview_run(
    company_id: UUID,
    book_id: UUID,
    body: DepreciationRunCreateBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.preview'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    res = preview_depreciation_run(db, company_id, book.id, body.period)
    return {
        **res,
        'accounting_period_id': str(res['accounting_period_id']),
        'total_regular_depreciation': str(res['total_regular_depreciation']),
        'total_catch_up_amount': str(res['total_catch_up_amount']),
        'total_depreciation_amount': str(res['total_depreciation_amount']),
        'items': [
            {
                **item,
                'asset_id': str(item['asset_id']),
                'asset_financial_id': str(item['asset_financial_id']),
                'opening_book_value': str(item['opening_book_value']),
                'depreciation_amount': str(item['depreciation_amount']),
                'catch_up_amount': str(item['catch_up_amount']),
                'accumulated_depreciation_after': str(item['accumulated_depreciation_after']),
                'closing_book_value': str(item['closing_book_value']),
                'attributed_from_date': item['attributed_from_date'].isoformat() if item['attributed_from_date'] else None,
                'attributed_to_date': item['attributed_to_date'].isoformat() if item['attributed_to_date'] else None,
            }
            for item in res['items']
        ],
    }


@router.post('/books/{book_id}/depreciation-runs', status_code=status.HTTP_201_CREATED)
def create_run(
    company_id: UUID,
    book_id: UUID,
    body: DepreciationRunCreateBody,
    response: Response,
    idempotency_key: str = Header(..., alias='Idempotency-Key'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.post')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.create'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run, replayed = create_depreciation_run(
        db, company_id, book.id, body.period, actor.user.id, idempotency_key, notes=body.notes
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return _serialize_run(db, run, include_items=True)


@router.get('/books/{book_id}/depreciation-runs')
def list_runs(
    company_id: UUID,
    book_id: UUID,
    period: str | None = Query(default=None),
    run_status: str | None = Query(default=None, alias='status'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.list'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    stmt = (
        select(DepreciationRun)
        .where(DepreciationRun.company_id == company_id, DepreciationRun.book_id == book.id)
        .order_by(DepreciationRun.created_at.desc())
    )
    if period:
        stmt = stmt.where(DepreciationRun.period == period)
    if run_status:
        stmt = stmt.where(DepreciationRun.status == run_status)
    return [_serialize_run(db, r) for r in db.scalars(stmt).all()]


@router.get('/books/{book_id}/depreciation-runs/{run_id}')
def get_run(
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.read'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run = db.scalar(
        select(DepreciationRun).where(
            DepreciationRun.company_id == company_id,
            DepreciationRun.book_id == book.id,
            DepreciationRun.id == run_id,
        )
    )
    if run is None:
        raise HTTPException(status_code=404, detail='Depreciation run not found')
    return _serialize_run(db, run, include_items=True)


@router.post('/books/{book_id}/depreciation-runs/{run_id}/acknowledge-exceptions')
def acknowledge_exceptions(
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    body: ExceptionAckBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.approve')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.acknowledge_exceptions'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run = acknowledge_run_exceptions(db, company_id, book.id, run_id, actor.user.id, body.reason)
    return _serialize_run(db, run, include_items=True)


@router.post('/books/{book_id}/depreciation-runs/{run_id}/approve')
def approve_run(
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.approve')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.approve'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run = approve_depreciation_run(db, company_id, book.id, run_id, actor.user.id)
    return _serialize_run(db, run, include_items=True)


@router.post('/books/{book_id}/depreciation-runs/{run_id}/post')
def post_run(
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    idempotency_key: str = Header(..., alias='Idempotency-Key'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.post')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.post'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run, _replayed = post_depreciation_run(db, company_id, book.id, run_id, actor.user.id, idempotency_key)
    return _serialize_run(db, run, include_items=True)


@router.post('/books/{book_id}/depreciation-runs/{run_id}/cancel')
def cancel_run(
    company_id: UUID,
    book_id: UUID,
    run_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.post')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='DepreciationRun', attempted_action='depreciation_run.cancel'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='DepreciationRun')
    run = cancel_depreciation_run(db, company_id, book.id, run_id, actor.user.id)
    return _serialize_run(db, run)


@router.post('/books/{book_id}/depreciation-entries/{entry_id}/reverse', status_code=status.HTTP_201_CREATED)
def reverse_entry(
    company_id: UUID,
    book_id: UUID,
    entry_id: UUID,
    body: ReversalBody,
    response: Response,
    idempotency_key: str = Header(..., alias='Idempotency-Key'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.depreciation.reverse')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetDepreciationEntry')
    orig_entry = db.scalar(
        select(AssetDepreciationEntry).where(
            AssetDepreciationEntry.company_id == company_id,
            AssetDepreciationEntry.book_id == book.id,
            AssetDepreciationEntry.id == entry_id,
        )
    )
    if orig_entry is not None:
        asset = get_scoped(db, Asset, company_id, orig_entry.asset_id, 'Asset')
        assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    rev, replayed = reverse_depreciation_entry(db, company_id, book.id, entry_id, actor.user.id, body.reason, idempotency_key)
    if replayed:
        response.status_code = status.HTTP_200_OK
    return {
        'id': str(rev.id),
        'asset_id': str(rev.asset_id),
        'period': rev.period,
        'entry_type': rev.entry_type,
        'ledger_sequence': rev.ledger_sequence,
        'depreciation_amount': str(rev.depreciation_amount),
        'reverses_entry_id': str(rev.reverses_entry_id),
        'reversal_reason': rev.reversal_reason,
    }


@router.post('/books/{book_id}/assets/{asset_id}/hfs-suspend')
def hfs_suspend_asset(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    body: HfsSuspendBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.asset.hfs_suspend')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return suspend_asset_hfs(db, company_id, book.id, asset_id, body.hfs_classification_date, body.reason, actor.user.id)


@router.post('/books/{book_id}/periods/{period_id}/hard-lock/request', response_model=AccountingPeriodRead)
def period_hard_lock_request(
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    body: HardLockRequestBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.hard_lock')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.hard_lock_request'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return request_period_hard_lock(db, company_id, book.id, period_id, actor.user.id, body.reason, body.audit_issue_reference)


@router.post('/books/{book_id}/periods/{period_id}/hard-lock/approve', response_model=AccountingPeriodRead)
def period_hard_lock_approve(
    company_id: UUID,
    book_id: UUID,
    period_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.hard_lock')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.hard_lock_approve'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return approve_period_hard_lock(db, company_id, book.id, period_id, actor.user.id)


@router.get('/books/{book_id}/legal-recasts')
def list_legal_recasts(
    company_id: UUID,
    book_id: UUID,
    auth_status: str | None = Query(default=None, alias='status'),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='LegalReopeningAuthorization', attempted_action='legal_recast.list'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='LegalReopeningAuthorization')
    stmt = (
        select(LegalReopeningAuthorization)
        .where(
            LegalReopeningAuthorization.company_id == company_id,
            LegalReopeningAuthorization.book_id == book.id,
        )
        .order_by(LegalReopeningAuthorization.requested_at.desc())
        .offset(offset)
        .limit(limit)
    )
    if auth_status:
        stmt = stmt.where(LegalReopeningAuthorization.status == auth_status)
    rows = list(db.scalars(stmt).all())
    out = []
    for auth in rows:
        items = list(
            db.scalars(
                select(LegalReopeningAuthorizationItem).where(
                    LegalReopeningAuthorizationItem.authorization_id == auth.id
                )
            ).all()
        )
        out.append({
            'id': str(auth.id),
            'statutory_section': auth.statutory_section,
            'tribunal_or_court_name': auth.tribunal_or_court_name,
            'order_reference_number': auth.order_reference_number,
            'order_date': auth.order_date.isoformat(),
            'lookback_fy_count': auth.lookback_fy_count,
            'status': auth.status,
            'execution_fy': auth.execution_fy,
            'requested_by_id': str(auth.requested_by_id),
            'approved_by_id': str(auth.approved_by_id) if auth.approved_by_id else None,
            'expires_at': auth.expires_at.isoformat() if auth.expires_at else None,
            'consumed_at': auth.consumed_at.isoformat() if auth.consumed_at else None,
            'item_count': len(items),
        })
    return out


@router.post('/books/{book_id}/legal-recasts/request', status_code=status.HTTP_201_CREATED)
def legal_recast_request(
    company_id: UUID,
    book_id: UUID,
    body: LegalRecastRequestBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.legal_recast.request')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='LegalReopeningAuthorization', attempted_action='legal_recast.request'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='LegalReopeningAuthorization')
    auth = request_legal_recast(
        db,
        company_id,
        book.id,
        actor.user.id,
        statutory_section=body.statutory_section,
        tribunal_or_court_name=body.tribunal_or_court_name,
        order_reference_number=body.order_reference_number,
        order_date=body.order_date,
        board_resolution_reference=body.board_resolution_reference,
        statutory_auditor_acknowledgement_ref=body.statutory_auditor_acknowledgement_ref,
        lookback_fy_count=body.lookback_fy_count,
        items=[i.model_dump() for i in body.items],
    )
    return {'id': str(auth.id), 'status': auth.status, 'order_reference_number': auth.order_reference_number}


@router.post('/books/{book_id}/legal-recasts/{authorization_id}/approve')
def legal_recast_approve(
    company_id: UUID,
    book_id: UUID,
    authorization_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.legal_recast.approve')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='LegalReopeningAuthorization', attempted_action='legal_recast.approve'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='LegalReopeningAuthorization')
    auth = approve_legal_recast(db, company_id, book.id, authorization_id, actor.user.id)
    return {'id': str(auth.id), 'status': auth.status, 'expires_at': auth.expires_at.isoformat() if auth.expires_at else None}


@router.post('/books/{book_id}/legal-recasts/{authorization_id}/execute')
def legal_recast_execute(
    company_id: UUID,
    book_id: UUID,
    authorization_id: UUID,
    idempotency_key: str = Header(..., alias='Idempotency-Key'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.legal_recast.approve')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(
        db, actor, company_id, resource_type='LegalReopeningAuthorization', attempted_action='legal_recast.execute'
    )
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='LegalReopeningAuthorization')
    auth, _replayed = execute_legal_recast(db, company_id, book.id, authorization_id, actor.user.id, idempotency_key)
    return {'id': str(auth.id), 'status': auth.status, 'consumed_at': auth.consumed_at.isoformat() if auth.consumed_at else None}


@router.get('/books/{book_id}/assets/{asset_id}/basis-correction')
def list_basis_corrections(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    approval_status: str | None = Query(default=None, alias='status'),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancialBasisCorrectionApproval')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    stmt = (
        select(AssetFinancialBasisCorrectionApproval)
        .where(
            AssetFinancialBasisCorrectionApproval.company_id == company_id,
            AssetFinancialBasisCorrectionApproval.book_id == book.id,
            AssetFinancialBasisCorrectionApproval.asset_id == asset_id,
        )
        .order_by(AssetFinancialBasisCorrectionApproval.requested_at.desc())
        .offset(offset)
        .limit(limit)
    )
    if approval_status:
        stmt = stmt.where(AssetFinancialBasisCorrectionApproval.status == approval_status)
    rows = list(db.scalars(stmt).all())
    return [
        {
            'id': str(a.id),
            'status': a.status,
            'correction_reason': a.correction_reason,
            'requested_by_id': str(a.requested_by_id),
            'approved_by_id': str(a.approved_by_id) if a.approved_by_id else None,
            'target_capitalised_cost': str(a.target_capitalised_cost),
            'target_residual_value': str(a.target_residual_value),
            'target_useful_life_months': a.target_useful_life_months,
            'target_depreciation_method': a.target_depreciation_method,
            'target_wdv_annual_rate': str(a.target_wdv_annual_rate) if a.target_wdv_annual_rate is not None else None,
            'expires_at': a.expires_at.isoformat() if a.expires_at else None,
            'consumed_at': a.consumed_at.isoformat() if a.consumed_at else None,
        }
        for a in rows
    ]


@router.post('/books/{book_id}/assets/{asset_id}/basis-correction/request', status_code=status.HTTP_201_CREATED)
def basis_correction_request(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    body: BasisCorrectionRequestBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancialBasisCorrectionApproval')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    target_fields = {k: v for k, v in body.model_dump().items() if k != 'correction_reason' and v is not None}
    appr = request_basis_correction(
        db, company_id, book.id, asset_id, actor.user.id, correction_reason=body.correction_reason, target_fields=target_fields
    )
    return {'id': str(appr.id), 'status': appr.status}


@router.post('/books/{book_id}/assets/{asset_id}/basis-correction/{approval_id}/approve')
def basis_correction_approve(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    approval_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.book.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancialBasisCorrectionApproval')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    appr = approve_basis_correction(db, company_id, book.id, asset_id, approval_id, actor.user.id)
    return {'id': str(appr.id), 'status': appr.status, 'expires_at': appr.expires_at.isoformat() if appr.expires_at else None}


@router.post('/books/{book_id}/assets/{asset_id}/basis-correction/{approval_id}/execute')
def basis_correction_execute(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    approval_id: UUID,
    idempotency_key: str = Header(..., alias='Idempotency-Key'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancialBasisCorrectionApproval')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    fin, _replayed = execute_basis_correction(db, company_id, book.id, asset_id, approval_id, actor.user.id, idempotency_key)
    return {
        'id': str(fin.id),
        'capitalised_cost': str(fin.capitalised_cost),
        'residual_value': str(fin.residual_value),
        'useful_life_months': fin.useful_life_months,
        'depreciation_method': fin.depreciation_method,
        'current_book_value': str(fin.current_book_value),
    }


@router.patch('/books/{book_id}/assets/{asset_id}/financial/wdv-rate')
def revise_wdv_rate_prospective(
    company_id: UUID,
    book_id: UUID,
    asset_id: UUID,
    body: WdvRateRevisionBody,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.profile.manage')),
):
    """AD-16: Prospective wdv_annual_rate revision with change_reason, estimate_revision tag & coherence check."""
    company = get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=True)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    fin = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
            AssetFinancial.book_id == book.id,
            AssetFinancial.asset_id == asset_id,
        )
    )
    if fin is None:
        raise HTTPException(status_code=404, detail='Asset financial profile not found')
    if fin.depreciation_method != 'wdv':
        raise HTTPException(status_code=422, detail='Prospective WDV rate revision applies only to wdv assets')
    if fin.financial_status == 'disposed':
        raise HTTPException(status_code=409, detail='Cannot revise WDV rate on a disposed asset')
    clean_reason = body.change_reason.strip()
    if not clean_reason:
        raise HTTPException(status_code=422, detail='Non-blank change_reason is required')

    old_rate = fin.wdv_annual_rate
    fin.wdv_annual_rate = body.wdv_annual_rate
    if body.useful_life_months is not None:
        fin.useful_life_months = body.useful_life_months
    if body.residual_value is not None:
        if body.residual_value > fin.current_book_value:
            raise HTTPException(status_code=422, detail='residual_value cannot exceed current_book_value')
        fin.residual_value = body.residual_value

    coherence = check_wdv_rate_coherence(
        configured_rate_pct=fin.wdv_annual_rate,
        opening_basis=fin.current_book_value,
        residual_value=fin.residual_value,
        remaining_useful_life_months=fin.useful_life_months,
        warning_threshold_pp=company.wdv_rate_divergence_warning_pp,
    )
    record_security_event(
        db,
        action='wdv_rate_prospectively_revised',
        entity_type='AssetFinancial',
        entity_id=str(fin.id),
        actor_id=actor.user.id,
        company_id=company_id,
        changes={
            'book_id': str(book.id),
            'asset_id': str(asset_id),
            'classification': 'estimate_revision',
            'change_reason': clean_reason,
            'old_wdv_annual_rate': str(old_rate) if old_rate is not None else None,
            'new_wdv_annual_rate': str(fin.wdv_annual_rate),
            'coherence': coherence,
        },
    )
    db.commit()
    db.refresh(fin)
    return {
        'asset_financial_id': str(fin.id),
        'wdv_annual_rate': str(fin.wdv_annual_rate),
        'useful_life_months': fin.useful_life_months,
        'residual_value': str(fin.residual_value),
        'classification': 'estimate_revision',
        'coherence': coherence,
    }
