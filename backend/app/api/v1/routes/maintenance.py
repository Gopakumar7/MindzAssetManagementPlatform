from datetime import date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.database import get_db
from app.models import (
    Asset,
    AssetCategory,
    AssetServiceContract,
    CompanyMembership,
    MaintenanceChecklistItem,
    MaintenanceRequest,
    PreventiveMaintenancePlan,
    PreventiveMaintenanceSchedule,
    PreventivePlanAsset,
    PreventivePlanChecklist,
    Supplier,
    User,
)
from app.preventive_maintenance_service import PreventiveMaintenanceService
from app.reference_service import SequenceInactiveError, SequenceNotFoundError
from app.schemas import (
    AssetServiceContractCreate,
    AssetServiceContractRead,
    AssignmentRecipientRead,
    MaintenanceChecklistItemRead,
    MaintenanceChecklistItemResponse,
    MaintenanceRequestCreate,
    MaintenanceRequestRead,
    MaintenanceRequestUpdate,
    MaintenanceWorkOrderRead,
    PreventiveMaintenancePlanCreate,
    PreventiveMaintenancePlanRead,
    PreventiveMaintenancePlanUpdate,
    PreventiveMaintenanceScheduleRead,
    PreventivePlanAssetAdd,
    PreventivePlanAssetRead,
    PreventivePlanChecklistCreate,
    PreventivePlanChecklistRead,
)
from app.security import (
    CurrentActor,
    apply_asset_site_scope,
    assert_site_in_scope,
    current_actor,
    get_actor_site_scope,
    require_permission,
)
from app.services import get_company, next_asset_lifecycle_seq

router = APIRouter(
    prefix='/companies/{company_id}',
    tags=['maintenance'],
    dependencies=[Depends(current_actor)],
)


def commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail='The service record conflicts with existing company data') from exc


def flush(db: Session) -> None:
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail='The service record conflicts with existing company data') from exc


def contract_read(contract: AssetServiceContract) -> AssetServiceContractRead:
    today = date.today()
    if contract.status == 'cancelled':
        coverage_status = 'cancelled'
    elif contract.start_date > today:
        coverage_status = 'upcoming'
    elif contract.end_date < today:
        coverage_status = 'expired'
    elif (contract.end_date - today).days <= 30:
        coverage_status = 'expiring_soon'
    else:
        coverage_status = 'active'
    return AssetServiceContractRead(
        **{
            key: getattr(contract, key)
            for key in (
                'id', 'company_id', 'asset_id', 'supplier_id', 'contract_type',
                'provider_name', 'reference_number', 'start_date', 'end_date',
                'coverage_description', 'support_contact', 'notes', 'status',
                'created_at',
            )
        },
        coverage_status=coverage_status,
    )


def maintenance_read(
    db: Session,
    request: MaintenanceRequest,
    asset_number: str | None = None,
) -> MaintenanceRequestRead:
    if asset_number is None:
        asset_number = db.scalar(
            select(Asset.asset_number).where(
                Asset.company_id == request.company_id,
                Asset.id == request.asset_id,
            )
        )
    requester = db.get(User, request.requester_id)
    assignee = db.get(User, request.assignee_id) if request.assignee_id else None
    return MaintenanceRequestRead(
        **{
            key: getattr(request, key)
            for key in (
                'id', 'company_id', 'asset_id', 'requester_id', 'assignee_id',
                'title', 'issue_description', 'priority', 'status', 'reported_date',
                'diagnosis', 'work_performed', 'resolution_notes', 'completed_date',
                'cost', 'created_at', 'updated_at',
                'work_order_number', 'origin', 'preventive_plan_id', 'schedule_occurrence_id',
            )
        },
        asset_number=asset_number or '',
        requester_email=requester.email if requester else '',
        assignee_email=assignee.email if assignee else None,
    )


def validate_active_member(db: Session, company_id: UUID, user_id: UUID) -> User:
    member = db.scalar(
        select(User)
        .join(CompanyMembership, CompanyMembership.user_id == User.id)
        .where(
            CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == user_id,
            CompanyMembership.status == 'active',
            User.is_active.is_(True),
        )
    )
    if member is None:
        raise HTTPException(status_code=422, detail='Support user must be an active member of this company')
    return member


@router.get(
    '/maintenance-users',
    response_model=list[AssignmentRecipientRead],
    dependencies=[Depends(require_permission('maintenance.read'))],
)
def list_maintenance_users(company_id: UUID, db: Session = Depends(get_db)):
    get_company(db, company_id)
    return db.execute(
        select(User.id, User.email)
        .join(CompanyMembership, CompanyMembership.user_id == User.id)
        .where(
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == 'active',
            User.is_active.is_(True),
        )
        .order_by(User.email)
    ).all()


@router.get(
    '/assets/{asset_id}/service-contracts',
    response_model=list[AssetServiceContractRead],
)
def list_service_contracts(
    company_id: UUID,
    asset_id: UUID,
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id))
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset', entity_id=str(asset.id))
    contracts = db.scalars(
        select(AssetServiceContract)
        .where(
            AssetServiceContract.company_id == company_id,
            AssetServiceContract.asset_id == asset_id,
        )
        .order_by(AssetServiceContract.start_date.desc(), AssetServiceContract.created_at.desc())
    ).all()
    return [contract_read(contract) for contract in contracts]


@router.post(
    '/assets/{asset_id}/service-contracts',
    response_model=AssetServiceContractRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def create_service_contract(
    company_id: UUID,
    asset_id: UUID,
    payload: AssetServiceContractCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id))
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset', entity_id=str(asset.id))

    supplier = None
    if payload.supplier_id is not None:
        supplier = db.scalar(
            select(Supplier).where(
                Supplier.company_id == company_id,
                Supplier.id == payload.supplier_id,
                Supplier.is_active.is_(True),
            )
        )
        if supplier is None:
            raise HTTPException(status_code=422, detail='Supplier must be active in this company')
    elif asset.vendor_reference:
        supplier = db.scalar(
            select(Supplier).where(
                Supplier.company_id == company_id,
                Supplier.code == asset.vendor_reference,
                Supplier.is_active.is_(True),
            )
        )

    contract = AssetServiceContract(
        company_id=company_id,
        asset_id=asset_id,
        supplier_id=supplier.id if supplier else None,
        contract_type=payload.contract_type,
        provider_name=(payload.provider_name or (supplier.name if supplier else None)),
        reference_number=payload.reference_number,
        start_date=payload.start_date,
        end_date=payload.end_date,
        coverage_description=payload.coverage_description,
        support_contact=payload.support_contact,
        notes=payload.notes,
    )
    db.add(contract)
    flush(db)
    record_security_event(
        db,
        action='service_contract_created',
        entity_type='AssetServiceContract',
        entity_id=str(contract.id),
        actor_id=actor.user.id,
        company_id=company_id,
        changes={
            'asset_id': str(asset_id),
            'contract_type': contract.contract_type,
            'supplier_id': str(contract.supplier_id) if contract.supplier_id else None,
            'reference_number': contract.reference_number,
            'start_date': contract.start_date.isoformat(),
            'end_date': contract.end_date.isoformat(),
        },
    )
    commit(db)
    db.refresh(contract)
    return contract_read(contract)


@router.patch(
    '/service-contracts/{contract_id}/cancel',
    response_model=AssetServiceContractRead,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def cancel_service_contract(
    company_id: UUID,
    contract_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    contract = db.scalar(
        select(AssetServiceContract)
        .where(
            AssetServiceContract.company_id == company_id,
            AssetServiceContract.id == contract_id,
        )
        .with_for_update()
    )
    if contract is None:
        raise HTTPException(status_code=404, detail='Service contract not found')
    contract_asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == contract.asset_id))
    assert_site_in_scope(
        db,
        actor.user.id,
        company_id,
        contract_asset.site_id if contract_asset is not None else None,
        entity_type='AssetServiceContract',
        entity_id=str(contract.id),
    )
    if contract.status == 'cancelled':
        raise HTTPException(status_code=409, detail='Service contract is already cancelled')
    contract.status = 'cancelled'
    record_security_event(
        db,
        action='service_contract_cancelled',
        entity_type='AssetServiceContract',
        entity_id=str(contract.id),
        actor_id=actor.user.id,
        company_id=company_id,
        changes={'status': {'old': 'active', 'new': 'cancelled'}},
    )
    commit(db)
    db.refresh(contract)
    return contract_read(contract)


@router.get(
    '/maintenance-requests',
    response_model=list[MaintenanceRequestRead],
)
def list_maintenance_requests(
    company_id: UUID,
    asset_id: UUID | None = None,
    status_filter: str | None = Query(default=None, alias='status'),
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    query = apply_asset_site_scope(
        select(MaintenanceRequest, Asset.asset_number)
        .join(Asset, (Asset.company_id == MaintenanceRequest.company_id) & (Asset.id == MaintenanceRequest.asset_id))
        .where(MaintenanceRequest.company_id == company_id)
        .order_by(MaintenanceRequest.created_at.desc(), MaintenanceRequest.id),
        allowed_sites,
    )
    if asset_id is not None:
        query = query.where(MaintenanceRequest.asset_id == asset_id)
    if status_filter:
        if status_filter not in {'open', 'in_progress', 'resolved', 'closed'}:
            raise HTTPException(status_code=422, detail='Unsupported maintenance request status filter')
        query = query.where(MaintenanceRequest.status == status_filter)
    rows = db.execute(query).all()
    return [maintenance_read(db, request, asset_number) for request, asset_number in rows]


@router.post(
    '/maintenance-requests',
    response_model=MaintenanceRequestRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def create_maintenance_request(
    company_id: UUID,
    payload: MaintenanceRequestCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == payload.asset_id)
        .with_for_update()
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found in this company')
    assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset', entity_id=str(asset.id))
    if asset.status == 'reversed':
        raise HTTPException(status_code=409, detail='Reversed assets cannot be submitted for maintenance')
    if asset.status == 'in_transit':
        raise HTTPException(status_code=409, detail='Assets currently in transit cannot be submitted for maintenance')
    if payload.assignee_id is not None:
        validate_active_member(db, company_id, payload.assignee_id)
    request = MaintenanceRequest(
        company_id=company_id,
        asset_id=asset.id,
        requester_id=actor.user.id,
        assignee_id=payload.assignee_id,
        title=payload.title,
        issue_description=payload.issue_description,
        priority=payload.priority,
        reported_date=payload.reported_date,
        lifecycle_seq=next_asset_lifecycle_seq(db, asset),
    )
    db.add(request)
    flush(db)
    record_security_event(
        db,
        action='maintenance_request_created',
        entity_type='MaintenanceRequest',
        entity_id=str(request.id),
        actor_id=actor.user.id,
        company_id=company_id,
        changes={
            'asset_id': str(asset.id),
            'title': request.title,
            'priority': request.priority,
            'reported_date': request.reported_date.isoformat(),
            'assignee_id': str(request.assignee_id) if request.assignee_id else None,
        },
    )
    commit(db)
    db.refresh(request)
    return maintenance_read(db, request, asset.asset_number)


@router.patch(
    '/maintenance-requests/{request_id}',
    response_model=MaintenanceRequestRead,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def update_maintenance_request(
    company_id: UUID,
    request_id: UUID,
    payload: MaintenanceRequestUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    request = db.scalar(
        select(MaintenanceRequest)
        .where(
            MaintenanceRequest.company_id == company_id,
            MaintenanceRequest.id == request_id,
        )
        .with_for_update()
    )
    if request is None:
        raise HTTPException(status_code=404, detail='Maintenance request not found')
    req_asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == request.asset_id))
    assert_site_in_scope(
        db,
        actor.user.id,
        company_id,
        req_asset.site_id if req_asset is not None else None,
        entity_type='MaintenanceRequest',
        entity_id=str(request.id),
    )

    updates = payload.model_dump(exclude_unset=True)
    if request.status == 'closed' and updates:
        raise HTTPException(status_code=409, detail='Closed maintenance requests are immutable')
    target_status = updates.get('status', request.status)
    if target_status != request.status:
        transitions = {
            'open': 'in_progress',
            'in_progress': 'resolved',
            'resolved': 'closed',
        }
        if transitions.get(request.status) != target_status:
            raise HTTPException(
                status_code=422,
                detail=f'Invalid maintenance transition: {request.status} to {target_status}',
            )
        if target_status == 'resolved':
            completed_date = updates.get('completed_date')
            resolution_notes = updates.get('resolution_notes', request.resolution_notes)
            if completed_date is None or not (resolution_notes or '').strip():
                raise HTTPException(
                    status_code=422,
                    detail='Completion date and resolution notes are required to resolve a request',
                )
            # Enforce critical checklist completion on preventive work orders
            PreventiveMaintenanceService.validate_work_order_completion(db, company_id, request)
    if 'completed_date' in updates and updates['completed_date'] is not None:
        if updates['completed_date'] < request.reported_date:
            raise HTTPException(status_code=422, detail='Completion date cannot precede the reported date')
    if updates.get('assignee_id') is not None:
        validate_active_member(db, company_id, updates['assignee_id'])

    changes = {}
    for field, value in updates.items():
        old_value = getattr(request, field)
        if old_value != value:
            changes[field] = {'old': str(old_value) if old_value is not None else None,
                              'new': str(value) if value is not None else None}
            setattr(request, field, value)

    if changes:
        record_security_event(
            db,
            action='maintenance_request_updated',
            entity_type='MaintenanceRequest',
            entity_id=str(request.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes=changes,
        )
    if target_status in ('resolved', 'closed') and request.schedule_occurrence_id:
        sch = db.get(PreventiveMaintenanceSchedule, request.schedule_occurrence_id)
        if sch and sch.status != 'completed':
            sch.status = 'completed'
    asset_number = db.scalar(
        select(Asset.asset_number).where(
            Asset.company_id == company_id,
            Asset.id == request.asset_id,
        )
    )
    commit(db)
    db.refresh(request)
    return maintenance_read(db, request, asset_number)


# =====================================================================
# PREVENTIVE MAINTENANCE PLANS & ASSET ASSOCIATIONS
# =====================================================================


def _plan_read(
    db: Session,
    plan: PreventiveMaintenancePlan,
    allowed_sites: frozenset[UUID] | None = None,
) -> PreventiveMaintenancePlanRead:
    default_assignee_email = None
    if plan.default_assignee_id:
        user = db.get(User, plan.default_assignee_id)
        if user:
            default_assignee_email = user.email

    asset_count_stmt = (
        select(func.count(PreventivePlanAsset.id))
        .join(Asset, (Asset.company_id == PreventivePlanAsset.company_id) & (Asset.id == PreventivePlanAsset.asset_id))
        .where(
            PreventivePlanAsset.company_id == plan.company_id,
            PreventivePlanAsset.plan_id == plan.id,
            PreventivePlanAsset.is_active == True,
        )
    )
    asset_count = db.scalar(apply_asset_site_scope(asset_count_stmt, allowed_sites)) or 0

    next_due_stmt = (
        select(func.min(PreventiveMaintenanceSchedule.scheduled_date))
        .join(Asset, (Asset.company_id == PreventiveMaintenanceSchedule.company_id) & (Asset.id == PreventiveMaintenanceSchedule.asset_id))
        .where(
            PreventiveMaintenanceSchedule.company_id == plan.company_id,
            PreventiveMaintenanceSchedule.plan_id == plan.id,
            PreventiveMaintenanceSchedule.status == 'scheduled',
            PreventiveMaintenanceSchedule.scheduled_date >= date.today(),
        )
    )
    next_due_date = db.scalar(apply_asset_site_scope(next_due_stmt, allowed_sites))

    return PreventiveMaintenancePlanRead(
        id=plan.id,
        company_id=plan.company_id,
        plan_reference=plan.plan_reference,
        title=plan.title,
        description=plan.description,
        maintenance_type=plan.maintenance_type,
        recurrence_type=plan.recurrence_type,
        interval_days=plan.interval_days,
        priority=plan.priority,
        estimated_duration_minutes=plan.estimated_duration_minutes,
        effective_start_date=plan.effective_start_date,
        effective_end_date=plan.effective_end_date,
        status=plan.status,
        default_assignee_id=plan.default_assignee_id,
        default_assignee_email=default_assignee_email,
        notes=plan.notes,
        created_by_id=plan.created_by_id,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
        asset_count=asset_count,
        next_due_date=next_due_date,
    )


@router.get(
    '/preventive-plans',
    response_model=list[PreventiveMaintenancePlanRead],
)
def list_preventive_plans(
    company_id: UUID,
    status_filter: str | None = Query(default=None, alias='status'),
    recurrence_type: str | None = None,
    maintenance_type: str | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    query = (
        select(PreventiveMaintenancePlan)
        .where(PreventiveMaintenancePlan.company_id == company_id)
        .order_by(PreventiveMaintenancePlan.created_at.desc())
    )
    if status_filter:
        query = query.where(PreventiveMaintenancePlan.status == status_filter)
    if recurrence_type:
        query = query.where(PreventiveMaintenancePlan.recurrence_type == recurrence_type)
    if maintenance_type:
        query = query.where(PreventiveMaintenancePlan.maintenance_type == maintenance_type)
    if search:
        search_term = f"%{search.strip()}%"
        query = query.where(
            or_(
                PreventiveMaintenancePlan.title.ilike(search_term),
                PreventiveMaintenancePlan.plan_reference.ilike(search_term),
                PreventiveMaintenancePlan.description.ilike(search_term),
            )
        )
    plans = db.scalars(query.offset(offset).limit(limit)).all()
    return [_plan_read(db, plan, allowed_sites) for plan in plans]


@router.post(
    '/preventive-plans',
    response_model=PreventiveMaintenancePlanRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def create_preventive_plan(
    company_id: UUID,
    payload: PreventiveMaintenancePlanCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    try:
        plan = PreventiveMaintenanceService.create_plan(db, company_id, payload, actor)
    except SequenceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Numbering sequence for preventive maintenance plans is not provisioned for this company.",
        ) from exc
    except SequenceInactiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Numbering sequence for preventive maintenance plans is inactive.",
        ) from exc
    return _plan_read(db, plan, get_actor_site_scope(db, actor.user.id, company_id))


@router.get(
    '/preventive-plans/{plan_id}',
    response_model=PreventiveMaintenancePlanRead,
)
def get_preventive_plan(
    company_id: UUID,
    plan_id: UUID,
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    plan = db.scalar(
        select(PreventiveMaintenancePlan).where(
            PreventiveMaintenancePlan.company_id == company_id,
            PreventiveMaintenancePlan.id == plan_id,
        )
    )
    if not plan:
        raise HTTPException(status_code=404, detail='Preventive maintenance plan not found')
    return _plan_read(db, plan, allowed_sites)


@router.patch(
    '/preventive-plans/{plan_id}',
    response_model=PreventiveMaintenancePlanRead,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def update_preventive_plan(
    company_id: UUID,
    plan_id: UUID,
    payload: PreventiveMaintenancePlanUpdate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    plan = PreventiveMaintenanceService.update_plan(db, company_id, plan_id, payload, actor)
    return _plan_read(db, plan, get_actor_site_scope(db, actor.user.id, company_id))


@router.post(
    '/preventive-plans/{plan_id}/status',
    response_model=PreventiveMaintenancePlanRead,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def set_preventive_plan_status(
    company_id: UUID,
    plan_id: UUID,
    status_val: str = Query(..., alias='status'),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    plan = PreventiveMaintenanceService.set_plan_status(db, company_id, plan_id, status_val, actor)
    return _plan_read(db, plan, get_actor_site_scope(db, actor.user.id, company_id))


@router.get(
    '/preventive-plans/{plan_id}/assets',
    response_model=list[PreventivePlanAssetRead],
)
def list_plan_assets(
    company_id: UUID,
    plan_id: UUID,
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    query = apply_asset_site_scope(
        select(PreventivePlanAsset, Asset.asset_number, Asset.model, AssetCategory.name)
        .join(Asset, (Asset.company_id == PreventivePlanAsset.company_id) & (Asset.id == PreventivePlanAsset.asset_id))
        .outerjoin(AssetCategory, (AssetCategory.company_id == Asset.company_id) & (AssetCategory.id == Asset.category_id))
        .where(
            PreventivePlanAsset.company_id == company_id,
            PreventivePlanAsset.plan_id == plan_id,
            PreventivePlanAsset.is_active == True,
        )
        .order_by(Asset.asset_number.asc()),
        allowed_sites,
    )
    rows = db.execute(query).all()
    return [
        PreventivePlanAssetRead(
            id=pa.id,
            company_id=pa.company_id,
            plan_id=pa.plan_id,
            asset_id=pa.asset_id,
            asset_number=ast_num,
            asset_model=model,
            category_name=cat_name,
            is_active=pa.is_active,
            created_at=pa.created_at,
        )
        for pa, ast_num, model, cat_name in rows
    ]


@router.post(
    '/preventive-plans/{plan_id}/assets',
    response_model=list[PreventivePlanAssetRead],
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def add_plan_assets(
    company_id: UUID,
    plan_id: UUID,
    payload: PreventivePlanAssetAdd,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    PreventiveMaintenanceService.add_assets_to_plan(db, company_id, plan_id, payload.asset_ids, actor)
    return list_plan_assets(company_id=company_id, plan_id=plan_id, actor=actor, db=db)


@router.delete(
    '/preventive-plans/{plan_id}/assets/{asset_id}',
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def remove_plan_asset(
    company_id: UUID,
    plan_id: UUID,
    asset_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    PreventiveMaintenanceService.remove_asset_from_plan(db, company_id, plan_id, asset_id, actor)


@router.get(
    '/preventive-plans/{plan_id}/checklists',
    response_model=list[PreventivePlanChecklistRead],
    dependencies=[Depends(require_permission('maintenance.read'))],
)
def list_plan_checklists(
    company_id: UUID,
    plan_id: UUID,
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    items = db.scalars(
        select(PreventivePlanChecklist)
        .where(
            PreventivePlanChecklist.company_id == company_id,
            PreventivePlanChecklist.plan_id == plan_id,
        )
        .order_by(PreventivePlanChecklist.display_order.asc())
    ).all()
    return [
        PreventivePlanChecklistRead(
            id=chk.id,
            company_id=chk.company_id,
            plan_id=chk.plan_id,
            item_description=chk.item_description,
            response_type=chk.response_type,
            is_critical=chk.is_critical,
            display_order=chk.display_order,
            created_at=chk.created_at,
        )
        for chk in items
    ]


@router.post(
    '/preventive-plans/{plan_id}/checklists',
    response_model=PreventivePlanChecklistRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def create_plan_checklist_item(
    company_id: UUID,
    plan_id: UUID,
    payload: PreventivePlanChecklistCreate,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    plan = db.scalar(
        select(PreventiveMaintenancePlan).where(
            PreventiveMaintenancePlan.company_id == company_id,
            PreventiveMaintenancePlan.id == plan_id,
        )
    )
    if not plan:
        raise HTTPException(status_code=404, detail='Preventive maintenance plan not found')

    chk = PreventivePlanChecklist(
        company_id=company_id,
        plan_id=plan_id,
        item_description=payload.item_description,
        response_type=payload.response_type,
        is_critical=payload.is_critical,
        display_order=payload.display_order,
    )
    db.add(chk)
    db.commit()
    db.refresh(chk)
    return PreventivePlanChecklistRead(
        id=chk.id,
        company_id=chk.company_id,
        plan_id=chk.plan_id,
        item_description=chk.item_description,
        response_type=chk.response_type,
        is_critical=chk.is_critical,
        display_order=chk.display_order,
        created_at=chk.created_at,
    )


@router.delete(
    '/preventive-plans/{plan_id}/checklists/{checklist_id}',
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def delete_plan_checklist_item(
    company_id: UUID,
    plan_id: UUID,
    checklist_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    chk = db.scalar(
        select(PreventivePlanChecklist).where(
            PreventivePlanChecklist.company_id == company_id,
            PreventivePlanChecklist.plan_id == plan_id,
            PreventivePlanChecklist.id == checklist_id,
        )
    )
    if not chk:
        raise HTTPException(status_code=404, detail='Checklist item not found on this plan')
    db.delete(chk)
    db.commit()


# =====================================================================
# PREVENTIVE MAINTENANCE SCHEDULES
# =====================================================================


@router.get(
    '/preventive-schedules',
    response_model=list[PreventiveMaintenanceScheduleRead],
)
def list_preventive_schedules(
    company_id: UUID,
    plan_id: UUID | None = None,
    asset_id: UUID | None = None,
    status_filter: str | None = Query(default=None, alias='status'),
    from_date: date | None = None,
    to_date: date | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    query = apply_asset_site_scope(
        select(
            PreventiveMaintenanceSchedule,
            PreventiveMaintenancePlan.plan_reference,
            PreventiveMaintenancePlan.title,
            Asset.asset_number,
            MaintenanceRequest.work_order_number,
        )
        .join(
            PreventiveMaintenancePlan,
            (PreventiveMaintenancePlan.company_id == PreventiveMaintenanceSchedule.company_id)
            & (PreventiveMaintenancePlan.id == PreventiveMaintenanceSchedule.plan_id),
        )
        .join(
            Asset,
            (Asset.company_id == PreventiveMaintenanceSchedule.company_id)
            & (Asset.id == PreventiveMaintenanceSchedule.asset_id),
        )
        .outerjoin(
            MaintenanceRequest,
            (MaintenanceRequest.company_id == PreventiveMaintenanceSchedule.company_id)
            & (MaintenanceRequest.id == PreventiveMaintenanceSchedule.work_order_id),
        )
        .where(PreventiveMaintenanceSchedule.company_id == company_id)
        .order_by(PreventiveMaintenanceSchedule.scheduled_date.asc()),
        allowed_sites,
    )
    if plan_id:
        query = query.where(PreventiveMaintenanceSchedule.plan_id == plan_id)
    if asset_id:
        query = query.where(PreventiveMaintenanceSchedule.asset_id == asset_id)
    if status_filter:
        query = query.where(PreventiveMaintenanceSchedule.status == status_filter)
    if from_date:
        query = query.where(PreventiveMaintenanceSchedule.scheduled_date >= from_date)
    if to_date:
        query = query.where(PreventiveMaintenanceSchedule.scheduled_date <= to_date)

    rows = db.execute(query.offset(offset).limit(limit)).all()
    return [
        PreventiveMaintenanceScheduleRead(
            id=sch.id,
            company_id=sch.company_id,
            plan_id=sch.plan_id,
            plan_reference=pref,
            plan_title=ptitle,
            asset_id=sch.asset_id,
            asset_number=ast_num,
            scheduled_date=sch.scheduled_date,
            due_date=sch.due_date,
            status=sch.status,
            work_order_id=sch.work_order_id,
            work_order_number=wo_num,
            generated_at=sch.generated_at,
            created_at=sch.created_at,
            updated_at=sch.updated_at,
        )
        for sch, pref, ptitle, ast_num, wo_num in rows
    ]


@router.post(
    '/preventive-schedules/generate-work-orders',
    response_model=list[MaintenanceRequestRead],
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def trigger_work_order_generation(
    company_id: UUID,
    target_date: date | None = None,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    try:
        generated = PreventiveMaintenanceService.generate_due_work_orders(
            db, company_id, target_date=target_date, actor_id=actor.user.id, allowed_site_ids=allowed_sites
        )
    except SequenceNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Numbering sequence for maintenance work orders is not provisioned for this company.",
        ) from exc
    except SequenceInactiveError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Numbering sequence for maintenance work orders is inactive.",
        ) from exc
    return [maintenance_read(db, req) for req in generated]


# =====================================================================
# WORK ORDERS & CHECKLIST EXECUTION
# =====================================================================


@router.get(
    '/work-orders',
    response_model=list[MaintenanceWorkOrderRead],
)
def list_work_orders(
    company_id: UUID,
    origin_filter: str | None = Query(default=None, alias='origin'),
    status_filter: str | None = Query(default=None, alias='status'),
    asset_id: UUID | None = None,
    plan_id: UUID | None = None,
    search: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    query = apply_asset_site_scope(
        select(
            MaintenanceRequest,
            Asset.asset_number,
            PreventiveMaintenancePlan.plan_reference,
        )
        .join(Asset, (Asset.company_id == MaintenanceRequest.company_id) & (Asset.id == MaintenanceRequest.asset_id))
        .outerjoin(
            PreventiveMaintenancePlan,
            (PreventiveMaintenancePlan.company_id == MaintenanceRequest.company_id)
            & (PreventiveMaintenancePlan.id == MaintenanceRequest.preventive_plan_id),
        )
        .where(MaintenanceRequest.company_id == company_id)
        .order_by(MaintenanceRequest.reported_date.desc(), MaintenanceRequest.created_at.desc()),
        allowed_sites,
    )
    if origin_filter and origin_filter != 'all':
        query = query.where(MaintenanceRequest.origin == origin_filter)
    if status_filter:
        query = query.where(MaintenanceRequest.status == status_filter)
    if asset_id:
        query = query.where(MaintenanceRequest.asset_id == asset_id)
    if plan_id:
        query = query.where(MaintenanceRequest.preventive_plan_id == plan_id)
    if search:
        search_term = f"%{search.strip()}%"
        query = query.where(
            or_(
                MaintenanceRequest.title.ilike(search_term),
                MaintenanceRequest.work_order_number.ilike(search_term),
                MaintenanceRequest.issue_description.ilike(search_term),
                Asset.asset_number.ilike(search_term),
            )
        )

    rows = db.execute(query.offset(offset).limit(limit)).all()
    results = []
    for req, ast_num, plan_ref in rows:
        m_read = maintenance_read(db, req, ast_num)
        # Calculate checklist completion stats
        chk_total = db.scalar(
            select(func.count(MaintenanceChecklistItem.id)).where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.work_order_id == req.id,
            )
        ) or 0
        chk_completed = db.scalar(
            select(func.count(MaintenanceChecklistItem.id)).where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.work_order_id == req.id,
                MaintenanceChecklistItem.is_completed == True,
            )
        ) or 0
        crit_pending = db.scalar(
            select(func.count(MaintenanceChecklistItem.id)).where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.work_order_id == req.id,
                MaintenanceChecklistItem.is_critical == True,
                MaintenanceChecklistItem.is_completed == False,
            )
        ) or 0

        results.append(
            MaintenanceWorkOrderRead(
                **m_read.model_dump(),
                preventive_plan_reference=plan_ref,
                checklist_total=chk_total,
                checklist_completed=chk_completed,
                critical_pending=crit_pending,
            )
        )
    return results


@router.get(
    '/work-orders/{work_order_id}/checklist',
    response_model=list[MaintenanceChecklistItemRead],
)
def get_work_order_checklist(
    company_id: UUID,
    work_order_id: UUID,
    actor: CurrentActor = Depends(require_permission('maintenance.read')),
    db: Session = Depends(get_db),
):
    get_company(db, company_id)
    work_order = db.scalar(
        select(MaintenanceRequest).where(
            MaintenanceRequest.company_id == company_id,
            MaintenanceRequest.id == work_order_id,
        )
    )
    if work_order is None:
        raise HTTPException(status_code=404, detail='Work order not found')
    wo_asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == work_order.asset_id))
    assert_site_in_scope(
        db,
        actor.user.id,
        company_id,
        wo_asset.site_id if wo_asset is not None else None,
        entity_type='MaintenanceRequest',
        entity_id=str(work_order.id),
    )
    query = (
        select(MaintenanceChecklistItem, User.email)
        .outerjoin(User, User.id == MaintenanceChecklistItem.completed_by_id)
        .where(
            MaintenanceChecklistItem.company_id == company_id,
            MaintenanceChecklistItem.work_order_id == work_order_id,
        )
        .order_by(MaintenanceChecklistItem.display_order.asc())
    )
    rows = db.execute(query).all()
    return [
        MaintenanceChecklistItemRead(
            id=item.id,
            company_id=item.company_id,
            work_order_id=item.work_order_id,
            template_item_id=item.template_item_id,
            item_description=item.item_description,
            response_type=item.response_type,
            is_critical=item.is_critical,
            display_order=item.display_order,
            response_value=item.response_value,
            remarks=item.remarks,
            is_completed=item.is_completed,
            completed_by_id=item.completed_by_id,
            completed_by_email=user_email,
            completed_at=item.completed_at,
            created_at=item.created_at,
        )
        for item, user_email in rows
    ]


@router.post(
    '/work-orders/{work_order_id}/checklist/{item_id}/respond',
    response_model=MaintenanceChecklistItemRead,
    dependencies=[Depends(require_permission('maintenance.manage'))],
)
def respond_work_order_checklist_item(
    company_id: UUID,
    work_order_id: UUID,
    item_id: UUID,
    payload: MaintenanceChecklistItemResponse,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('maintenance.manage')),
):
    get_company(db, company_id, active=True)
    item = PreventiveMaintenanceService.record_checklist_item_response(
        db, company_id, work_order_id, item_id, payload, actor
    )
    completed_email = actor.user.email if item.completed_by_id else None
    return MaintenanceChecklistItemRead(
        id=item.id,
        company_id=item.company_id,
        work_order_id=item.work_order_id,
        template_item_id=item.template_item_id,
        item_description=item.item_description,
        response_type=item.response_type,
        is_critical=item.is_critical,
        display_order=item.display_order,
        response_value=item.response_value,
        remarks=item.remarks,
        is_completed=item.is_completed,
        completed_by_id=item.completed_by_id,
        completed_by_email=completed_email,
        completed_at=item.completed_at,
        created_at=item.created_at,
    )

