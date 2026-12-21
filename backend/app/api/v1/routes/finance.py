from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.finance_service import (
    activate_category_policy_version,
    adjust_financial_profile,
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
    upsert_category_financial_policy,
)
from app.models import Asset, AssetDepreciationEntry, AssetDisposal, AssetFinancial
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
    AssetCategoryFinancialPolicyUpsert,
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
# Stage 1 CP2: Asset Books (Company-Scoped)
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
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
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
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id)
    return update_asset_book(db, company_id, book.id, payload, actor.user.id)


# ---------------------------------------------------------------------------
# Asset Financial Routes (Transitional CP2 bridge: optional book_id query param
# defaults to company primary book until S1-CP4 introduces explicit /books/{book_id}/... routes)
# ---------------------------------------------------------------------------

@router.get(
    '/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def get_asset_financial(
    company_id: UUID,
    asset_id: UUID,
    book_id: UUID | None = Query(default=None),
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
    '/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def configure_asset_financial(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialCreate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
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
    '/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def edit_asset_financial(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialUpdate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return update_financial_profile(db, company_id, asset_id, payload, actor.user.id, book_id=book.id)


@router.post(
    '/assets/{asset_id}/financial/adjust',
    response_model=AssetFinancialRead,
)
def adjust_financial(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialAdjust,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetFinancial')
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return adjust_financial_profile(db, company_id, asset_id, payload, actor.user.id, book_id=book.id)


@router.get(
    '/assets/{asset_id}/depreciation-schedule',
    response_model=list[DepreciationScheduleItem],
)
def get_depreciation_schedule(
    company_id: UUID,
    asset_id: UUID,
    book_id: UUID | None = Query(default=None),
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
    '/assets/{asset_id}/depreciation-entries',
    response_model=AssetDepreciationEntryRead,
    status_code=status.HTTP_201_CREATED,
)
def post_depreciation(
    company_id: UUID,
    asset_id: UUID,
    payload: DepreciationPostRequest,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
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
    '/assets/{asset_id}/depreciation-entries',
    response_model=list[AssetDepreciationEntryRead],
)
def list_depreciation_entries(
    company_id: UUID,
    asset_id: UUID,
    book_id: UUID | None = Query(default=None),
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
        .order_by(AssetDepreciationEntry.period.desc())
    ).all()


@router.post(
    '/depreciation-entries/batch',
    response_model=BatchDepreciationResult,
)
def batch_post_depreciation(
    company_id: UUID,
    payload: BatchDepreciationRequest,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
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
    '/assets/{asset_id}/dispose',
    response_model=AssetDisposalRead,
    status_code=status.HTTP_201_CREATED,
)
def dispose(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetDisposalCreate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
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


@router.get(
    '/assets/{asset_id}/disposal',
    response_model=AssetDisposalRead,
)
def get_asset_disposal(
    company_id: UUID,
    asset_id: UUID,
    book_id: UUID | None = Query(default=None),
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
# Phase FA-1 / Stage 1 CP2: Accounting Periods (Book-Scoped)
# ---------------------------------------------------------------------------

@router.get(
    '/accounting-periods',
    response_model=list[AccountingPeriodRead],
)
def get_accounting_periods(
    company_id: UUID,
    book_id: UUID | None = Query(default=None),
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
    '/accounting-periods/generate-fy',
    response_model=list[AccountingPeriodRead],
    status_code=status.HTTP_201_CREATED,
)
def generate_fy_periods(
    company_id: UUID,
    payload: AccountingPeriodGenerateFY,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.generate_fy')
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
    '/accounting-periods/custom',
    response_model=AccountingPeriodRead,
    status_code=status.HTTP_201_CREATED,
)
def add_custom_period(
    company_id: UUID,
    payload: AccountingPeriodCustomCreate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AccountingPeriod', attempted_action='accounting_periods.create_custom')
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
    '/accounting-periods/{period_id}/close',
    response_model=AccountingPeriodRead,
)
def close_period(
    company_id: UUID,
    period_id: UUID,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return close_accounting_period(db, company_id=company_id, period_id=period_id, user_id=actor.user.id, book_id=book.id)


@router.post(
    '/accounting-periods/{period_id}/reopen',
    response_model=AccountingPeriodRead,
)
def reopen_period(
    company_id: UUID,
    period_id: UUID,
    payload: AccountingPeriodReopen,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AccountingPeriod')
    return reopen_accounting_period(
        db,
        company_id=company_id,
        period_id=period_id,
        reason=payload.reason,
        user_id=actor.user.id,
        book_id=book.id,
    )


# ---------------------------------------------------------------------------
# Phase FA-1 / Stage 1 CP2: Asset Category Financial Policies (Book-Scoped)
# ---------------------------------------------------------------------------

@router.get(
    '/fixed-assets/policies',
    response_model=list[AssetCategoryFinancialPolicyRead],
)
def list_policies(
    company_id: UUID,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return list_category_financial_policies(db, company_id=company_id, book_id=book.id)


@router.get(
    '/fixed-assets/policies/{category_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def get_policy(
    company_id: UUID,
    category_id: UUID,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return get_category_financial_policy(db, company_id=company_id, category_id=category_id, book_id=book.id)


@router.put(
    '/fixed-assets/policies/{category_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def upsert_policy(
    company_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyUpsert,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetCategoryFinancialPolicy', attempted_action='policy.upsert')
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return upsert_category_financial_policy(
        db,
        company_id=company_id,
        category_id=category_id,
        payload=payload,
        user_id=actor.user.id,
        book_id=book.id,
    )


@router.get(
    '/fixed-assets/policies/{category_id}/versions',
    response_model=list[AssetCategoryFinancialPolicyRead],
)
def list_policy_versions(
    company_id: UUID,
    category_id: UUID,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    book = resolve_company_book(db, company_id, book_id, require_active=False)
    assert_book_in_scope(db, actor.user.id, company_id, book.id, entity_type='AssetCategoryFinancialPolicy')
    return list_category_policy_versions(db, company_id=company_id, category_id=category_id, book_id=book.id)


@router.post(
    '/fixed-assets/policies/{category_id}/versions',
    response_model=AssetCategoryFinancialPolicyRead,
    status_code=status.HTTP_201_CREATED,
)
def create_policy_version(
    company_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyVersionCreate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetCategoryFinancialPolicy', attempted_action='policy_version.create')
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
    '/fixed-assets/policies/{category_id}/versions/{version_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def edit_draft_policy_version(
    company_id: UUID,
    category_id: UUID,
    version_id: UUID,
    payload: AssetCategoryFinancialPolicyDraftUpdate,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetCategoryFinancialPolicy', attempted_action='policy_version.update_draft')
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
    '/fixed-assets/policies/{category_id}/versions/{version_id}/activate',
    response_model=AssetCategoryFinancialPolicyRead,
)
def activate_policy_version(
    company_id: UUID,
    category_id: UUID,
    version_id: UUID,
    book_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id, resource_type='AssetCategoryFinancialPolicy', attempted_action='policy_version.activate')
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
    '/fixed-assets/policies/{category_id}/resolve',
    response_model=AssetCategoryFinancialPolicyRead,
)
def resolve_policy_as_of(
    company_id: UUID,
    category_id: UUID,
    as_of_date: date = Query(...),
    book_id: UUID | None = Query(default=None),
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

