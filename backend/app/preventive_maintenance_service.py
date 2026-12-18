from __future__ import annotations

import calendar
from datetime import date, datetime, timedelta, timezone
import logging
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.models import (
    Asset,
    Company,
    CompanyMembership,
    MaintenanceChecklistItem,
    MaintenanceRequest,
    PreventiveMaintenancePlan,
    PreventiveMaintenanceSchedule,
    PreventivePlanAsset,
    PreventivePlanChecklist,
    User,
)
from app.reference_service import ReferenceNumberService
from app.schemas import (
    MaintenanceChecklistItemResponse,
    PreventiveMaintenancePlanCreate,
    PreventiveMaintenancePlanUpdate,
    PreventivePlanChecklistCreate,
)
from app.security import CurrentActor, apply_asset_site_scope, assert_site_in_scope
from app.services import next_asset_lifecycle_seq

logger = logging.getLogger(__name__)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def add_calendar_months(base_date: date, months: int, anchor_day: int | None = None) -> date:
    """Adds or subtracts calendar months with month-end day clamping against anchor_day."""
    total_months = base_date.year * 12 + (base_date.month - 1) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    max_days = calendar.monthrange(year, month)[1]
    target_day = anchor_day if anchor_day is not None else base_date.day
    day = min(target_day, max_days)
    return date(year, month, day)


def compute_next_scheduled_date(
    effective_start: date,
    recurrence_type: str,
    interval_days: int | None,
    from_date: date,
) -> date:
    """Calculates the next deterministic scheduled date strictly after from_date, preserving recurrence anchor."""
    anchor_day = effective_start.day
    if recurrence_type == 'daily':
        return from_date + timedelta(days=1)
    elif recurrence_type == 'weekly':
        return from_date + timedelta(days=7)
    elif recurrence_type == 'monthly':
        return add_calendar_months(from_date, 1, anchor_day=anchor_day)
    elif recurrence_type == 'quarterly':
        return add_calendar_months(from_date, 3, anchor_day=anchor_day)
    elif recurrence_type == 'semi_annually':
        return add_calendar_months(from_date, 6, anchor_day=anchor_day)
    elif recurrence_type == 'yearly':
        return add_calendar_months(from_date, 12, anchor_day=anchor_day)
    elif recurrence_type == 'custom':
        days = interval_days if interval_days and interval_days > 0 else 1
        return from_date + timedelta(days=days)
    else:
        raise ValueError(f"Unsupported recurrence type '{recurrence_type}'")


def calculate_schedule_occurrences(
    effective_start: date,
    effective_end: date | None,
    recurrence_type: str,
    interval_days: int | None,
    up_to_date: date,
) -> list[date]:
    """Generates all occurrence dates from effective_start up to up_to_date (inclusive)."""
    if up_to_date < effective_start:
        return []

    occurrences = []
    current = effective_start

    # Safety limit to prevent infinite loops on invalid configurations
    max_occurrences = 500
    while current <= up_to_date and len(occurrences) < max_occurrences:
        if effective_end and current > effective_end:
            break
        occurrences.append(current)
        next_date = compute_next_scheduled_date(effective_start, recurrence_type, interval_days, current)
        if next_date <= current:
            # Prevent zero or backward progress
            break
        current = next_date

    return occurrences


class PreventiveMaintenanceService:
    compute_next_scheduled_date = staticmethod(compute_next_scheduled_date)
    calculate_schedule_occurrences = staticmethod(calculate_schedule_occurrences)
    add_calendar_months = staticmethod(add_calendar_months)

    @classmethod
    def create_plan(
        cls,
        db: Session,
        company_id: UUID,
        payload: PreventiveMaintenancePlanCreate,
        actor: CurrentActor,
    ) -> PreventiveMaintenancePlan:
        """Creates a new Preventive Maintenance Plan, assigns initial assets & checklist items, and provisions schedules."""
        # Validate default assignee belongs to company if supplied
        if payload.default_assignee_id:
            membership = db.scalar(
                select(CompanyMembership).where(
                    CompanyMembership.company_id == company_id,
                    CompanyMembership.user_id == payload.default_assignee_id,
                    CompanyMembership.status == 'active',
                )
            )
            if not membership:
                raise HTTPException(status_code=422, detail='Default assignee must be an active member of this company')

        # Allocate business reference number
        plan_ref = ReferenceNumberService.allocate(
            db,
            company_id=company_id,
            entity_type='preventive_plan',
            business_date=payload.effective_start_date,
            is_permanent=False,
        )

        plan = PreventiveMaintenancePlan(
            company_id=company_id,
            plan_reference=plan_ref,
            title=payload.title,
            description=payload.description,
            maintenance_type=payload.maintenance_type,
            recurrence_type=payload.recurrence_type,
            interval_days=payload.interval_days,
            priority=payload.priority,
            estimated_duration_minutes=payload.estimated_duration_minutes,
            effective_start_date=payload.effective_start_date,
            effective_end_date=payload.effective_end_date,
            status='active',
            default_assignee_id=payload.default_assignee_id,
            notes=payload.notes,
            created_by_id=actor.user.id,
        )
        db.add(plan)
        db.flush()

        # Add initial checklist template items
        for order, item_in in enumerate(payload.checklist_items, start=1):
            chk = PreventivePlanChecklist(
                company_id=company_id,
                plan_id=plan.id,
                item_description=item_in.item_description,
                response_type=item_in.response_type,
                is_critical=item_in.is_critical,
                display_order=item_in.display_order or order,
            )
            db.add(chk)

        # Add initial asset associations
        if payload.asset_ids:
            cls.add_assets_to_plan(db, company_id, plan.id, payload.asset_ids, actor=actor, commit_tx=False)

        db.flush()

        # Generate initial schedule occurrences up to horizon
        cls.generate_plan_schedules(db, plan, horizon_days=45)

        record_security_event(
            db,
            action='pm_plan_created',
            entity_type='PreventiveMaintenancePlan',
            entity_id=str(plan.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                'plan_reference': plan.plan_reference,
                'title': plan.title,
                'recurrence_type': plan.recurrence_type,
                'priority': plan.priority,
                'effective_start_date': plan.effective_start_date.isoformat(),
            },
        )
        db.commit()
        db.refresh(plan)
        return plan

    @classmethod
    def update_plan(
        cls,
        db: Session,
        company_id: UUID,
        plan_id: UUID,
        payload: PreventiveMaintenancePlanUpdate,
        actor: CurrentActor,
    ) -> PreventiveMaintenancePlan:
        """Updates plan metadata and recalculates schedule horizon if recurrence parameters changed."""
        plan = db.scalar(
            select(PreventiveMaintenancePlan)
            .where(
                PreventiveMaintenancePlan.company_id == company_id,
                PreventiveMaintenancePlan.id == plan_id,
            )
            .with_for_update()
        )
        if not plan:
            raise HTTPException(status_code=404, detail='Preventive maintenance plan not found')

        if plan.status == 'archived':
            raise HTTPException(status_code=409, detail='Archived preventive maintenance plans are immutable')

        updates = payload.model_dump(exclude_unset=True)
        if not updates:
            return plan

        if updates.get('default_assignee_id'):
            membership = db.scalar(
                select(CompanyMembership).where(
                    CompanyMembership.company_id == company_id,
                    CompanyMembership.user_id == updates['default_assignee_id'],
                    CompanyMembership.status == 'active',
                )
            )
            if not membership:
                raise HTTPException(status_code=422, detail='Default assignee must be an active member of this company')

        start_date = updates.get('effective_start_date', plan.effective_start_date)
        end_date = updates.get('effective_end_date', plan.effective_end_date)
        if end_date and end_date < start_date:
            raise HTTPException(status_code=422, detail='effective_end_date cannot precede effective_start_date')

        rec_type = updates.get('recurrence_type', plan.recurrence_type)
        interval = updates.get('interval_days', plan.interval_days)
        if rec_type == 'custom' and (interval is None or interval < 1):
            raise HTTPException(status_code=422, detail='interval_days is required and must be >= 1 for custom recurrence')

        recurrence_changed = (
            ('recurrence_type' in updates and updates['recurrence_type'] != plan.recurrence_type)
            or ('interval_days' in updates and updates['interval_days'] != plan.interval_days)
            or ('effective_start_date' in updates and updates['effective_start_date'] != plan.effective_start_date)
            or ('effective_end_date' in updates and updates['effective_end_date'] != plan.effective_end_date)
        )

        changes = {}
        for k, v in updates.items():
            old_val = getattr(plan, k)
            if old_val != v:
                changes[k] = {'old': str(old_val) if old_val is not None else None, 'new': str(v) if v is not None else None}
                setattr(plan, k, v)

        if recurrence_changed and plan.status == 'active':
            # Invalidate future unmaterialized schedule occurrences to prevent zombie work orders
            db.execute(
                update(PreventiveMaintenanceSchedule)
                .where(
                    PreventiveMaintenanceSchedule.company_id == company_id,
                    PreventiveMaintenanceSchedule.plan_id == plan.id,
                    PreventiveMaintenanceSchedule.status == 'scheduled',
                    PreventiveMaintenanceSchedule.scheduled_date >= date.today(),
                )
                .values(status='skipped', updated_at=_utc_now())
            )
            # Regenerate upcoming unmaterialized schedules
            cls.generate_plan_schedules(db, plan, horizon_days=45)

        if changes:
            record_security_event(
                db,
                action='pm_plan_updated',
                entity_type='PreventiveMaintenancePlan',
                entity_id=str(plan.id),
                actor_id=actor.user.id,
                company_id=company_id,
                changes=changes,
            )

        db.commit()
        db.refresh(plan)
        return plan

    @classmethod
    def set_plan_status(
        cls,
        db: Session,
        company_id: UUID,
        plan_id: UUID,
        target_status: str,
        actor: CurrentActor,
    ) -> PreventiveMaintenancePlan:
        """Transitions plan status between active, inactive, and archived."""
        if target_status not in ('active', 'inactive', 'archived'):
            raise HTTPException(status_code=422, detail=f"Invalid status '{target_status}'")

        plan = db.scalar(
            select(PreventiveMaintenancePlan)
            .where(
                PreventiveMaintenancePlan.company_id == company_id,
                PreventiveMaintenancePlan.id == plan_id,
            )
            .with_for_update()
        )
        if not plan:
            raise HTTPException(status_code=404, detail='Preventive maintenance plan not found')

        if plan.status == target_status:
            return plan

        if plan.status == 'archived':
            raise HTTPException(status_code=409, detail='Archived preventive maintenance plans cannot be reactivated')

        old_status = plan.status
        plan.status = target_status

        if target_status == 'active':
            cls.generate_plan_schedules(db, plan, horizon_days=45)

        record_security_event(
            db,
            action='pm_plan_status_changed',
            entity_type='PreventiveMaintenancePlan',
            entity_id=str(plan.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={'status': {'old': old_status, 'new': target_status}},
        )

        db.commit()
        db.refresh(plan)
        return plan

    @classmethod
    def add_assets_to_plan(
        cls,
        db: Session,
        company_id: UUID,
        plan_id: UUID,
        asset_ids: list[UUID],
        actor: CurrentActor,
        commit_tx: bool = True,
    ) -> list[PreventivePlanAsset]:
        """Associates assets with a plan, ignoring duplicates and validating company tenancy."""
        plan = db.scalar(
            select(PreventiveMaintenancePlan).where(
                PreventiveMaintenancePlan.company_id == company_id,
                PreventiveMaintenancePlan.id == plan_id,
            )
        )
        if not plan:
            raise HTTPException(status_code=404, detail='Preventive maintenance plan not found')

        if plan.status == 'archived':
            raise HTTPException(status_code=409, detail='Cannot associate assets with an archived plan')

        added_items = []
        for aid in asset_ids:
            # Validate asset belongs to company and is not reversed/disposed
            asset = db.scalar(
                select(Asset).where(
                    Asset.company_id == company_id,
                    Asset.id == aid,
                )
            )
            if not asset:
                raise HTTPException(status_code=422, detail=f"Asset '{aid}' does not exist in this company")
            assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset', entity_id=str(asset.id))
            if asset.status == 'reversed':
                raise HTTPException(status_code=409, detail=f"Asset '{asset.asset_number}' has been reversed and cannot be scheduled")

            existing = db.scalar(
                select(PreventivePlanAsset).where(
                    PreventivePlanAsset.company_id == company_id,
                    PreventivePlanAsset.plan_id == plan_id,
                    PreventivePlanAsset.asset_id == aid,
                )
            )
            if existing:
                if not existing.is_active:
                    existing.is_active = True
                    added_items.append(existing)
            else:
                new_pa = PreventivePlanAsset(
                    company_id=company_id,
                    plan_id=plan_id,
                    asset_id=aid,
                    is_active=True,
                )
                db.add(new_pa)
                added_items.append(new_pa)

        db.flush()

        if plan.status == 'active':
            cls.generate_plan_schedules(db, plan, horizon_days=45)

        if commit_tx:
            record_security_event(
                db,
                action='pm_assets_assigned',
                entity_type='PreventiveMaintenancePlan',
                entity_id=str(plan.id),
                actor_id=actor.user.id,
                company_id=company_id,
                changes={'added_asset_ids': [str(aid) for aid in asset_ids]},
            )
            db.commit()

        return added_items

    @classmethod
    def remove_asset_from_plan(
        cls,
        db: Session,
        company_id: UUID,
        plan_id: UUID,
        asset_id: UUID,
        actor: CurrentActor,
    ) -> None:
        """Deactivates an asset association on a plan."""
        pa = db.scalar(
            select(PreventivePlanAsset).where(
                PreventivePlanAsset.company_id == company_id,
                PreventivePlanAsset.plan_id == plan_id,
                PreventivePlanAsset.asset_id == asset_id,
            )
        )
        if not pa:
            raise HTTPException(status_code=404, detail='Asset association not found on this plan')
        asset = db.scalar(select(Asset).where(Asset.company_id == company_id, Asset.id == asset_id))
        if asset is not None:
            assert_site_in_scope(db, actor.user.id, company_id, asset.site_id, entity_type='Asset', entity_id=str(asset.id))

        pa.is_active = False

        # Invalidate future unmaterialized schedule occurrences for the removed asset
        db.execute(
            update(PreventiveMaintenanceSchedule)
            .where(
                PreventiveMaintenanceSchedule.company_id == company_id,
                PreventiveMaintenanceSchedule.plan_id == plan_id,
                PreventiveMaintenanceSchedule.asset_id == asset_id,
                PreventiveMaintenanceSchedule.status == 'scheduled',
                PreventiveMaintenanceSchedule.scheduled_date >= date.today(),
            )
            .values(status='skipped', updated_at=_utc_now())
        )

        record_security_event(
            db,
            action='pm_asset_removed',
            entity_type='PreventiveMaintenancePlan',
            entity_id=str(plan_id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={'removed_asset_id': str(asset_id)},
        )
        db.commit()

    @classmethod
    def generate_plan_schedules(
        cls,
        db: Session,
        plan: PreventiveMaintenancePlan | UUID | str,
        horizon_days: int = 45,
        horizon_date: date | None = None,
    ) -> int:
        """Calculates and inserts planned maintenance schedule occurrences up to horizon."""
        if not isinstance(plan, PreventiveMaintenancePlan):
            plan_id = UUID(str(plan))
            plan = db.get(PreventiveMaintenancePlan, plan_id)
            if not plan:
                return 0

        if plan.status != 'active':
            return 0

        target_horizon = horizon_date or (date.today() + timedelta(days=horizon_days))
        occurrences = calculate_schedule_occurrences(
            effective_start=plan.effective_start_date,
            effective_end=plan.effective_end_date,
            recurrence_type=plan.recurrence_type,
            interval_days=plan.interval_days,
            up_to_date=target_horizon,
        )

        active_assets = db.scalars(
            select(PreventivePlanAsset.asset_id).where(
                PreventivePlanAsset.company_id == plan.company_id,
                PreventivePlanAsset.plan_id == plan.id,
                PreventivePlanAsset.is_active == True,
            )
        ).all()

        created_count = 0
        for asset_id in active_assets:
            for occ_date in occurrences:
                # Check existence via composite unique key (plan_id, asset_id, scheduled_date)
                existing = db.scalar(
                    select(PreventiveMaintenanceSchedule).where(
                        PreventiveMaintenanceSchedule.company_id == plan.company_id,
                        PreventiveMaintenanceSchedule.plan_id == plan.id,
                        PreventiveMaintenanceSchedule.asset_id == asset_id,
                        PreventiveMaintenanceSchedule.scheduled_date == occ_date,
                    )
                )
                if not existing:
                    # Due date equals scheduled date; SLA SLA window can be tracked by alert engine
                    sch = PreventiveMaintenanceSchedule(
                        company_id=plan.company_id,
                        plan_id=plan.id,
                        asset_id=asset_id,
                        scheduled_date=occ_date,
                        due_date=occ_date,
                        status='scheduled',
                    )
                    db.add(sch)
                    created_count += 1
                elif existing.status == 'skipped':
                    # If this date was previously marked skipped due to plan re-configuration, reactivate it
                    existing.status = 'scheduled'
                    existing.updated_at = _utc_now()
                    created_count += 1

        db.flush()
        return created_count

    @classmethod
    def generate_due_work_orders(
        cls,
        db: Session,
        company_id: UUID,
        target_date: date | None = None,
        actor_id: UUID | None = None,
        allowed_site_ids: frozenset[UUID] | None = None,
    ) -> list[MaintenanceRequest]:
        """Scans due schedule occurrences and materializes preventive work orders idempotently."""
        cutoff = target_date or date.today()

        try:
            # Join with plans and assets to ensure plan is active and asset is in actor's site scope
            due_stmt = (
                select(PreventiveMaintenanceSchedule)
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
                .where(
                    PreventiveMaintenanceSchedule.company_id == company_id,
                    PreventiveMaintenanceSchedule.status == 'scheduled',
                    PreventiveMaintenanceSchedule.scheduled_date <= cutoff,
                    PreventiveMaintenancePlan.status == 'active',
                )
                .order_by(PreventiveMaintenanceSchedule.scheduled_date.asc())
                .with_for_update(of=PreventiveMaintenanceSchedule, skip_locked=True)
            )
            due_stmt = apply_asset_site_scope(due_stmt, allowed_site_ids)
            due_schedules = db.scalars(due_stmt).all()

            # Stage C4 (V2-01): Pre-lock unique target Asset rows in ascending Asset.id order
            # (FOR NO KEY UPDATE) before ReferenceNumberService.allocate() and next_asset_lifecycle_seq().
            locked_assets: dict[UUID, Asset] = {}
            if due_schedules:
                target_asset_ids = sorted({s.asset_id for s in due_schedules})
                locked_assets = {
                    a.id: a
                    for a in db.scalars(
                        select(Asset)
                        .where(
                            Asset.company_id == company_id,
                            Asset.id.in_(target_asset_ids),
                        )
                        .order_by(Asset.id.asc())
                        .with_for_update(key_share=True)
                    ).all()
                }

            generated_orders = []
            for schedule in due_schedules:
                plan = db.get(PreventiveMaintenancePlan, schedule.plan_id)
                if not plan or plan.status != 'active':
                    continue

                asset = locked_assets.get(schedule.asset_id)
                if not asset or asset.status == 'reversed':
                    schedule.status = 'skipped'
                    continue

                # Allocate sequential maintenance work order reference number
                mwo_number = ReferenceNumberService.allocate(
                    db,
                    company_id=company_id,
                    entity_type='maintenance_work_order',
                    business_date=schedule.scheduled_date,
                    is_permanent=False,
                )

                # Resolve responsible requester (default to plan creator or first admin)
                effective_requester_id = actor_id or plan.created_by_id

                work_order = MaintenanceRequest(
                    company_id=company_id,
                    asset_id=schedule.asset_id,
                    requester_id=effective_requester_id,
                    assignee_id=plan.default_assignee_id,
                    work_order_number=mwo_number,
                    origin='preventive',
                    preventive_plan_id=plan.id,
                    schedule_occurrence_id=schedule.id,
                    title=f"[PM] {plan.title} - {schedule.scheduled_date.isoformat()}",
                    issue_description=(
                        plan.description
                        or f"Scheduled preventive maintenance generated automatically from plan {plan.plan_reference}."
                    ),
                    priority=plan.priority,
                    status='open',
                    reported_date=schedule.scheduled_date,
                    lifecycle_seq=next_asset_lifecycle_seq(db, asset),
                )
                db.add(work_order)
                db.flush()

                # Clone checklist template items to operational checklist items
                template_items = db.scalars(
                    select(PreventivePlanChecklist)
                    .where(
                        PreventivePlanChecklist.company_id == company_id,
                        PreventivePlanChecklist.plan_id == plan.id,
                    )
                    .order_by(PreventivePlanChecklist.display_order.asc())
                ).all()

                for t_item in template_items:
                    chk = MaintenanceChecklistItem(
                        company_id=company_id,
                        work_order_id=work_order.id,
                        template_item_id=t_item.id,
                        item_description=t_item.item_description,
                        response_type=t_item.response_type,
                        is_critical=t_item.is_critical,
                        display_order=t_item.display_order,
                        is_completed=False,
                    )
                    db.add(chk)

                # Mark schedule as generated
                schedule.status = 'generated'
                schedule.work_order_id = work_order.id
                schedule.generated_at = _utc_now()
                generated_orders.append(work_order)

                record_security_event(
                    db,
                    action='pm_work_order_generated',
                    entity_type='MaintenanceRequest',
                    entity_id=str(work_order.id),
                    actor_id=effective_requester_id,
                    company_id=company_id,
                    changes={
                        'work_order_number': work_order.work_order_number,
                        'plan_id': str(plan.id),
                        'plan_reference': plan.plan_reference,
                        'asset_id': str(asset.id),
                        'scheduled_date': schedule.scheduled_date.isoformat(),
                    },
                )

            db.commit()
            return generated_orders
        except Exception:
            db.rollback()
            raise

    @classmethod
    def record_checklist_item_response(
        cls,
        db: Session,
        company_id: UUID,
        work_order_id: UUID,
        item_id: UUID,
        payload: MaintenanceChecklistItemResponse,
        actor: CurrentActor,
    ) -> MaintenanceChecklistItem:
        """Records an inspection reading, result, and remarks for a work order checklist item with URL path integrity."""
        work_order = db.scalar(
            select(MaintenanceRequest).where(
                MaintenanceRequest.company_id == company_id,
                MaintenanceRequest.id == work_order_id,
            )
        )
        if not work_order:
            raise HTTPException(status_code=404, detail='Associated work order not found')
        wo_asset = db.scalar(
            select(Asset).where(Asset.company_id == company_id, Asset.id == work_order.asset_id)
        )
        assert_site_in_scope(
            db,
            actor.user.id,
            company_id,
            wo_asset.site_id if wo_asset is not None else None,
            entity_type='MaintenanceRequest',
            entity_id=str(work_order.id),
        )
        if work_order.status == 'closed':
            raise HTTPException(status_code=409, detail='Closed work order checklist items cannot be modified')

        item = db.scalar(
            select(MaintenanceChecklistItem)
            .where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.id == item_id,
            )
            .with_for_update()
        )
        if not item:
            raise HTTPException(status_code=404, detail='Checklist item not found')

        # Enforce path integrity: item must belong to the work order in the URL path
        if item.work_order_id != work_order_id:
            raise HTTPException(
                status_code=400,
                detail=f"Checklist item '{item_id}' does not belong to work order '{work_order_id}'",
            )

        # Validate response according to type
        resp_clean = payload.response_value.strip()
        if item.response_type == 'pass_fail':
            if resp_clean.lower() not in ('pass', 'fail'):
                raise HTTPException(status_code=422, detail="Response value for pass_fail checklist item must be 'pass' or 'fail'")
            resp_clean = resp_clean.lower()
        elif item.response_type == 'completed':
            if resp_clean.lower() not in ('completed', 'not_completed', 'true', 'false', 'yes', 'no'):
                raise HTTPException(status_code=422, detail="Response value must indicate completion ('completed' or 'not_completed')")
            resp_clean = 'completed' if resp_clean.lower() in ('completed', 'true', 'yes') else 'not_completed'
        elif item.response_type == 'numeric':
            try:
                float(resp_clean)
            except ValueError:
                raise HTTPException(status_code=422, detail=f"Response value '{resp_clean}' is not a valid number")

        item.response_value = resp_clean
        item.remarks = payload.remarks
        item.is_completed = True
        item.completed_by_id = actor.user.id
        item.completed_at = _utc_now()

        # If work order was 'open', move it to 'in_progress' automatically
        if work_order.status == 'open':
            work_order.status = 'in_progress'

        record_security_event(
            db,
            action='pm_checklist_item_completed',
            entity_type='MaintenanceChecklistItem',
            entity_id=str(item.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                'work_order_id': str(work_order.id),
                'response_value': item.response_value,
                'is_critical': item.is_critical,
            },
        )
        db.commit()
        db.refresh(item)
        return item

    @classmethod
    def validate_work_order_completion(
        cls,
        db: Session,
        company_id: UUID,
        work_order: MaintenanceRequest,
    ) -> None:
        """Enforces that all critical checklist items on a preventive work order must be completed and passing before resolution."""
        if work_order.origin != 'preventive':
            return

        uncompleted_critical = db.scalar(
            select(func.count(MaintenanceChecklistItem.id)).where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.work_order_id == work_order.id,
                MaintenanceChecklistItem.is_critical == True,
                MaintenanceChecklistItem.is_completed == False,
            )
        ) or 0

        if uncompleted_critical > 0:
            raise HTTPException(
                status_code=422,
                detail=f"Cannot resolve work order: {uncompleted_critical} critical checklist item(s) must be completed first.",
            )

        failed_critical = db.scalars(
            select(MaintenanceChecklistItem).where(
                MaintenanceChecklistItem.company_id == company_id,
                MaintenanceChecklistItem.work_order_id == work_order.id,
                MaintenanceChecklistItem.is_critical == True,
                MaintenanceChecklistItem.is_completed == True,
                MaintenanceChecklistItem.response_value.ilike('fail'),
            )
        ).all()

        if failed_critical:
            failed_descs = ", ".join(f"'{it.item_description}'" for it in failed_critical[:3])
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Cannot resolve work order: {len(failed_critical)} critical checklist item(s) failed inspection "
                    f"({failed_descs}). Failed critical items must be resolved/re-verified with a passing result before completing maintenance."
                ),
            )
