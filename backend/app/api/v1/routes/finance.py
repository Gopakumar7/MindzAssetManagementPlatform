from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.finance_service import (
    adjust_financial_profile,
    calculate_depreciation_schedule,
    close_accounting_period,
    dispose_asset,
    generate_fiscal_year_periods,
    get_category_financial_policy,
    get_or_create_financial,
    list_accounting_periods,
    list_category_financial_policies,
    post_batch_depreciation,
    post_single_depreciation,
    reopen_accounting_period,
    update_financial_profile,
    upsert_category_financial_policy,
)
from app.models import Asset, AssetDepreciationEntry, AssetDisposal, AssetFinancial
from app.schemas import (
    AccountingPeriodGenerateFY,
    AccountingPeriodRead,
    AccountingPeriodReopen,
    AssetCategoryFinancialPolicyRead,
    AssetCategoryFinancialPolicyUpsert,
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
    assert_site_in_scope,
    current_actor,
    get_actor_site_scope,
    require_permission,
)
from app.services import get_company, get_scoped

router = APIRouter(
    prefix='/companies/{company_id}',
    tags=['finance'],
    dependencies=[Depends(current_actor)],
)


def _require_company_wide_scope(db: Session, actor: CurrentActor, company_id: UUID) -> None:
    """Reject site-restricted users from mutating company-wide financial policies or periods."""
    if get_actor_site_scope(db, actor.user.id, company_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='This company-wide financial operation requires unrestricted company-level access',
        )


@router.get(
    '/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def get_asset_financial(
    company_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    financial = db.scalar(
        select(AssetFinancial).where(
            AssetFinancial.company_id == company_id,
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
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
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
            # flush=False lets audit_unit_of_work capture AssetFinancial creation on commit
            financial = get_or_create_financial(db, company_id, asset, defaults=payload, flush=False)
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
        return update_financial_profile(db, company_id, asset_id, update_payload, actor.user.id)


@router.patch(
    '/assets/{asset_id}/financial',
    response_model=AssetFinancialRead,
)
def edit_asset_financial(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return update_financial_profile(db, company_id, asset_id, payload, actor.user.id)


@router.post(
    '/assets/{asset_id}/financial/adjust',
    response_model=AssetFinancialRead,
)
def adjust_financial(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetFinancialAdjust,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return adjust_financial_profile(db, company_id, asset_id, payload, actor.user.id)


@router.get(
    '/assets/{asset_id}/depreciation-schedule',
    response_model=list[DepreciationScheduleItem],
)
def get_depreciation_schedule(
    company_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return calculate_depreciation_schedule(db, company_id, asset_id)


@router.post(
    '/assets/{asset_id}/depreciation-entries',
    response_model=AssetDepreciationEntryRead,
    status_code=status.HTTP_201_CREATED,
)
def post_depreciation(
    company_id: UUID,
    asset_id: UUID,
    payload: DepreciationPostRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return post_single_depreciation(
        db,
        company_id=company_id,
        asset_id=asset_id,
        period=payload.period,
        user_id=actor.user.id,
        notes=payload.notes,
    )


@router.get(
    '/assets/{asset_id}/depreciation-entries',
    response_model=list[AssetDepreciationEntryRead],
)
def list_depreciation_entries(
    company_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return db.scalars(
        select(AssetDepreciationEntry)
        .where(
            AssetDepreciationEntry.company_id == company_id,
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
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    return post_batch_depreciation(
        db,
        company_id=company_id,
        period=payload.period,
        user_id=actor.user.id,
        notes=payload.notes,
        allowed_site_ids=allowed_sites,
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
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    return dispose_asset(
        db,
        company_id=company_id,
        asset_id=asset_id,
        payload=payload,
        user_id=actor.user.id,
    )


@router.get(
    '/assets/{asset_id}/disposal',
    response_model=AssetDisposalRead,
)
def get_asset_disposal(
    company_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.read')),
):
    get_company(db, company_id)
    asset = get_scoped(db, Asset, company_id, asset_id, 'Asset')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset')
    disposal = db.scalar(
        select(AssetDisposal).where(
            AssetDisposal.company_id == company_id,
            AssetDisposal.asset_id == asset_id,
        )
    )
    if disposal is None:
        raise HTTPException(status_code=404, detail='Disposal record not found for this asset')
    return disposal


# ---------------------------------------------------------------------------
# Phase FA-1: Accounting Periods (Company-Scoped)
# ---------------------------------------------------------------------------

@router.get(
    '/accounting-periods',
    response_model=list[AccountingPeriodRead],
    dependencies=[Depends(require_permission('finance.read'))],
)
def get_accounting_periods(
    company_id: UUID,
    fiscal_year_label: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias='status'),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    return list_accounting_periods(
        db,
        company_id=company_id,
        fiscal_year_label=fiscal_year_label,
        status_filter=status_filter,
    )


@router.post(
    '/accounting-periods/generate-fy',
    response_model=list[AccountingPeriodRead],
    status_code=status.HTTP_201_CREATED,
)
def generate_fy_periods(
    company_id: UUID,
    payload: AccountingPeriodGenerateFY,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    return generate_fiscal_year_periods(
        db,
        company_id=company_id,
        fiscal_year_start_year=payload.fiscal_year_start_year,
        user_id=actor.user.id,
    )


@router.post(
    '/accounting-periods/{period_id}/close',
    response_model=AccountingPeriodRead,
)
def close_period(
    company_id: UUID,
    period_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    return close_accounting_period(db, company_id=company_id, period_id=period_id, user_id=actor.user.id)


@router.post(
    '/accounting-periods/{period_id}/reopen',
    response_model=AccountingPeriodRead,
)
def reopen_period(
    company_id: UUID,
    period_id: UUID,
    payload: AccountingPeriodReopen,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.period.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    return reopen_accounting_period(
        db,
        company_id=company_id,
        period_id=period_id,
        reason=payload.reason,
        user_id=actor.user.id,
    )


# ---------------------------------------------------------------------------
# Phase FA-1: Asset Category Financial Policies (Company-Scoped)
# ---------------------------------------------------------------------------

@router.get(
    '/fixed-assets/policies',
    response_model=list[AssetCategoryFinancialPolicyRead],
    dependencies=[Depends(require_permission('finance.read'))],
)
def list_policies(
    company_id: UUID,
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    return list_category_financial_policies(db, company_id=company_id)


@router.get(
    '/fixed-assets/policies/{category_id}',
    response_model=AssetCategoryFinancialPolicyRead,
    dependencies=[Depends(require_permission('finance.read'))],
)
def get_policy(
    company_id: UUID,
    category_id: UUID,
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    return get_category_financial_policy(db, company_id=company_id, category_id=category_id)


@router.put(
    '/fixed-assets/policies/{category_id}',
    response_model=AssetCategoryFinancialPolicyRead,
)
def upsert_policy(
    company_id: UUID,
    category_id: UUID,
    payload: AssetCategoryFinancialPolicyUpsert,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('finance.manage')),
):
    get_company(db, company_id, active=True)
    _require_company_wide_scope(db, actor, company_id)
    return upsert_category_financial_policy(
        db,
        company_id=company_id,
        category_id=category_id,
        payload=payload,
        user_id=actor.user.id,
    )

