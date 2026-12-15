"""
Asset Transfer Service — Phase 2A Backend Service Layer & Business Logic

Implements the asset transfer lifecycle, state transitions, source snapshotting,
asset status mutation, assignment severance, maintenance restriction enforcement,
tenant isolation, database row-locking, and audit logging.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.models import (
    Asset,
    AssetAssignment,
    AssetTransfer,
    Company,
    CostCenter,
    Department,
    Location,
    MaintenanceRequest,
    Site,
    User,
)
from app.reference_service import ReferenceNumberService
from app.schemas import (
    AssetTransferApprove,
    AssetTransferCancel,
    AssetTransferCreate,
    AssetTransferDispatch,
    AssetTransferReceive,
    AssetTransferReject,
    AssetTransferSubmit,
    AssetTransferUpdate,
)
from app.security import (
    CurrentActor,
    _has_system_permission,
    actor_has_permission,
    apply_transfer_site_scope,
    assert_sites_in_scope,
)
from app.services import record_history


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _active_assignment(db: Session, asset_id: UUID) -> AssetAssignment | None:
    return db.scalar(
        select(AssetAssignment).where(
            AssetAssignment.asset_id == asset_id,
            AssetAssignment.status == "active",
            AssetAssignment.ended_at.is_(None),
        )
    )


class AssetTransferService:
    """Authoritative business logic for Asset Transfer Management."""

    @classmethod
    def _validate_permission(
        cls,
        db: Session,
        actor: CurrentActor,
        company_id: UUID,
        required_permission: str = "asset.assignment.manage",
    ) -> None:
        """Enforces RBAC permission check for the company tenant context."""
        if _has_system_permission(db, actor.user.id, "system.companies.manage"):
            return
        if not actor_has_permission(db, actor.user.id, company_id, required_permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission '{required_permission}' required for this operation",
            )

    @classmethod
    def _lock_company(cls, db: Session, company_id: UUID) -> Company:
        company = db.get(Company, company_id)
        if company is None or not company.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Company not found or inactive",
            )
        return company

    @classmethod
    def _lock_asset(cls, db: Session, company_id: UUID, asset_id: UUID) -> Asset:
        asset = db.scalar(
            select(Asset)
            .where(Asset.company_id == company_id, Asset.id == asset_id)
            .with_for_update()
        )
        if asset is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Asset not found in this company",
            )
        return asset

    @classmethod
    def _lock_transfer(cls, db: Session, company_id: UUID, transfer_id: UUID) -> AssetTransfer:
        transfer = db.scalar(
            select(AssetTransfer)
            .where(AssetTransfer.company_id == company_id, AssetTransfer.id == transfer_id)
            .with_for_update()
        )
        if transfer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Asset transfer not found",
            )
        return transfer

    @classmethod
    def _validate_destination_entities(
        cls,
        db: Session,
        company_id: UUID,
        site_id: UUID,
        location_id: UUID,
        department_id: UUID | None = None,
        cost_center_id: UUID | None = None,
    ) -> None:
        site = db.scalar(
            select(Site).where(Site.company_id == company_id, Site.id == site_id)
        )
        if site is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Destination site not found in this company",
            )
        if not site.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Destination site is inactive",
            )

        location = db.scalar(
            select(Location).where(
                Location.company_id == company_id,
                Location.id == location_id,
                Location.site_id == site_id,
            )
        )
        if location is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Destination location not found or does not belong to destination site",
            )
        if not location.is_active:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Destination location is inactive",
            )

        if department_id is not None:
            dept = db.scalar(
                select(Department).where(Department.company_id == company_id, Department.id == department_id)
            )
            if dept is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Destination department not found in this company",
                )
            if not dept.is_active:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Destination department is inactive",
                )

        if cost_center_id is not None:
            cc = db.scalar(
                select(CostCenter).where(CostCenter.company_id == company_id, CostCenter.id == cost_center_id)
            )
            if cc is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Destination cost center not found in this company",
                )
            if not cc.is_active:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Destination cost center is inactive",
                )

    @classmethod
    def _validate_destination_differs(
        cls,
        asset: Asset,
        dest_site_id: UUID,
        dest_location_id: UUID,
        dest_dept_id: UUID | None,
        dest_cost_center_id: UUID | None,
        transfer_type: str,
    ) -> None:
        if transfer_type == "inter_site":
            if dest_site_id == asset.site_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Inter-site transfer requires destination site to differ from current asset site",
                )
        elif transfer_type == "relocation":
            if dest_site_id == asset.site_id and dest_location_id == asset.location_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Relocation transfer requires destination location to differ from current asset location",
                )
        elif transfer_type == "department_reallocation":
            if (
                dest_dept_id == asset.responsible_department_id
                and dest_cost_center_id == asset.cost_center_id
            ):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Department reallocation requires destination department or cost center to differ from current asset allocation",
                )

    @classmethod
    def _check_asset_eligibility(cls, db: Session, asset: Asset) -> None:
        """Verifies that the asset is in an allowable operational state for transfer initiation."""
        if asset.status == "reversed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset '{asset.asset_number}' is reversed and cannot be transferred",
            )
        if asset.status == "disposed":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset '{asset.asset_number}' is disposed and cannot be transferred",
            )
        if asset.status == "in_transit":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset '{asset.asset_number}' is already in transit",
            )
        if asset.status == "maintenance":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset '{asset.asset_number}' is currently undergoing maintenance and cannot be transferred",
            )

        # Maintenance workflow check (Section 9)
        active_maint = db.scalar(
            select(MaintenanceRequest.id).where(
                MaintenanceRequest.company_id == asset.company_id,
                MaintenanceRequest.asset_id == asset.id,
                MaintenanceRequest.status.in_(["open", "in_progress"]),
            )
        )
        if active_maint is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset '{asset.asset_number}' has an active maintenance request and cannot be transferred",
            )

    @classmethod
    def _check_no_active_transfer(
        cls,
        db: Session,
        company_id: UUID,
        asset_id: UUID,
        exclude_transfer_id: UUID | None = None,
    ) -> None:
        query = select(AssetTransfer.id, AssetTransfer.transfer_number).where(
            AssetTransfer.company_id == company_id,
            AssetTransfer.asset_id == asset_id,
            AssetTransfer.status.in_(["draft", "pending_approval", "approved", "dispatched"]),
        )
        if exclude_transfer_id is not None:
            query = query.where(AssetTransfer.id != exclude_transfer_id)
        active_trf = db.execute(query).first()
        if active_trf is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset already has an active transfer in progress ({active_trf[1]})",
            )

    # -------------------------------------------------------------------------
    # Lifecycle Operations
    # -------------------------------------------------------------------------

    @classmethod
    def _assert_transfer_scope(
        cls,
        db: Session,
        actor: CurrentActor,
        company_id: UUID,
        *,
        source_site_id: UUID | None,
        destination_site_id: UUID | None,
        entity_id: str | None = None,
    ) -> None:
        """Enforce that BOTH source and destination sites are within the actor's authorised site scope."""
        assert_sites_in_scope(
            db,
            actor.user.id,
            company_id,
            (source_site_id, destination_site_id),
            entity_type="AssetTransfer",
            entity_id=entity_id,
        )

    @classmethod
    def _validate_source_asset_consistency(cls, db: Session, company_id: UUID, asset: Asset) -> None:
        """Ensure the asset's current location (if set) is consistent with its current site."""
        if asset.location_id is not None:
            loc = db.scalar(
                select(Location).where(
                    Location.company_id == company_id,
                    Location.id == asset.location_id,
                )
            )
            if loc is None or loc.site_id != asset.site_id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Asset current location is inconsistent with its assigned site",
                )

    @classmethod
    def create_transfer(
        cls,
        db: Session,
        company_id: UUID,
        payload: AssetTransferCreate,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Creates a new AssetTransfer in 'draft' status with source snapshotting."""
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        # 1. Lock and validate asset
        asset = cls._lock_asset(db, company_id, payload.asset_id)
        cls._validate_source_asset_consistency(db, company_id, asset)

        # 2. Enforce branch/site scope on BOTH source site and requested destination site
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=asset.site_id,
            destination_site_id=payload.destination_site_id,
            entity_id=str(asset.id),
        )

        cls._check_asset_eligibility(db, asset)
        cls._check_no_active_transfer(db, company_id, asset.id)

        # 3. Validate destination entities
        cls._validate_destination_entities(
            db,
            company_id,
            site_id=payload.destination_site_id,
            location_id=payload.destination_location_id,
            department_id=payload.destination_department_id,
            cost_center_id=payload.destination_cost_center_id,
        )

        # 3. Validate destination differs from source
        cls._validate_destination_differs(
            asset,
            dest_site_id=payload.destination_site_id,
            dest_location_id=payload.destination_location_id,
            dest_dept_id=payload.destination_department_id,
            dest_cost_center_id=payload.destination_cost_center_id,
            transfer_type=payload.transfer_type,
        )

        # 4. Capture source snapshot
        curr_asg = _active_assignment(db, asset.id)
        source_custodian_id = curr_asg.recipient_id if curr_asg else None
        source_custodian_name = asset.custodian_name

        # 5. Allocate reference number
        transfer_number = ReferenceNumberService.allocate(
            db=db,
            company_id=company_id,
            entity_type="asset_transfer",
        )

        # 6. Create transfer entity
        transfer = AssetTransfer(
            company_id=company_id,
            transfer_number=transfer_number,
            transfer_type=payload.transfer_type,
            status="draft",
            asset_id=asset.id,
            source_site_id=asset.site_id,
            source_location_id=asset.location_id,
            source_department_id=asset.responsible_department_id,
            source_cost_center_id=asset.cost_center_id,
            source_custodian_id=source_custodian_id,
            source_custodian_name=source_custodian_name,
            source_status=asset.status,
            destination_site_id=payload.destination_site_id,
            destination_location_id=payload.destination_location_id,
            destination_department_id=payload.destination_department_id,
            destination_cost_center_id=payload.destination_cost_center_id,
            reason=payload.reason,
            created_by_id=actor.user.id,
        )
        db.add(transfer)
        db.flush()

        # 7. Audit log & history
        record_history(
            db,
            asset,
            "transfer_created",
            "transfer_number",
            None,
            transfer.transfer_number,
        )
        record_security_event(
            db,
            action="asset.transfer.created",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "transfer_number": transfer.transfer_number,
                "asset_id": str(asset.id),
                "transfer_type": transfer.transfer_type,
                "status": "draft",
            },
        )
        return transfer

    @classmethod
    def update_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferUpdate,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Updates an existing draft transfer. Only transfers in 'draft' status may be modified."""
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "draft":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only draft transfers can be modified (current status: '{transfer.status}')",
            )

        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        changes = payload.model_dump(exclude_unset=True)
        if not changes:
            return transfer

        target_site_id = changes.get("destination_site_id", transfer.destination_site_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=asset.site_id,
            destination_site_id=target_site_id,
            entity_id=str(transfer.id),
        )
        target_loc_id = changes.get("destination_location_id", transfer.destination_location_id)
        target_dept_id = (
            changes["destination_department_id"]
            if "destination_department_id" in changes
            else transfer.destination_department_id
        )
        target_cost_center_id = (
            changes["destination_cost_center_id"]
            if "destination_cost_center_id" in changes
            else transfer.destination_cost_center_id
        )
        target_type = changes.get("transfer_type", transfer.transfer_type)

        cls._validate_destination_entities(
            db,
            company_id,
            site_id=target_site_id,
            location_id=target_loc_id,
            department_id=target_dept_id,
            cost_center_id=target_cost_center_id,
        )
        cls._validate_destination_differs(
            asset,
            dest_site_id=target_site_id,
            dest_location_id=target_loc_id,
            dest_dept_id=target_dept_id,
            dest_cost_center_id=target_cost_center_id,
            transfer_type=target_type,
        )

        # Apply allowed changes (source snapshot, asset_id, transfer_number remain strictly immutable)
        if "reason" in changes:
            transfer.reason = changes["reason"]
        if "transfer_type" in changes:
            transfer.transfer_type = changes["transfer_type"]
        if "destination_site_id" in changes:
            transfer.destination_site_id = changes["destination_site_id"]
        if "destination_location_id" in changes:
            transfer.destination_location_id = changes["destination_location_id"]
        if "destination_department_id" in changes:
            transfer.destination_department_id = changes["destination_department_id"]
        if "destination_cost_center_id" in changes:
            transfer.destination_cost_center_id = changes["destination_cost_center_id"]

        db.flush()
        audit_changes = {
            k: str(v) if isinstance(v, (UUID, datetime, date)) else v
            for k, v in changes.items()
        }
        record_security_event(
            db,
            action="asset.transfer.updated",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes=audit_changes,
        )
        return transfer

    @classmethod
    def submit_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferSubmit | None,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Transitions a transfer from 'draft' to 'pending_approval'."""
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "draft":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only draft transfers can be submitted for approval (current status: '{transfer.status}')",
            )

        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=asset.site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        cls._check_asset_eligibility(db, asset)
        cls._check_no_active_transfer(db, company_id, asset.id, exclude_transfer_id=transfer.id)

        transfer.status = "pending_approval"
        db.flush()

        record_history(
            db,
            asset,
            "transfer_submitted",
            "status",
            "draft",
            "pending_approval",
        )
        record_security_event(
            db,
            action="asset.transfer.submitted",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "previous_status": "draft",
                "status": "pending_approval",
                "notes": payload.notes if payload else None,
            },
        )
        return transfer

    @classmethod
    def approve_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferApprove | None,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Approves a transfer in 'pending_approval' status.

        Payload contract: ``payload`` is optional. ``None`` is explicitly supported and is
        normalised to an empty ``AssetTransferApprove`` (no approval notes).
        """
        if payload is None:
            payload = AssetTransferApprove()
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "pending_approval":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only pending_approval transfers can be approved (current status: '{transfer.status}')",
            )

        # Separation of duties: requester cannot approve their own transfer
        if transfer.created_by_id == actor.user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Separation of duties enforced: transfer requester cannot approve their own transfer",
            )

        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        cls._check_asset_eligibility(db, asset)

        now = _utc_now()
        transfer.status = "approved"
        transfer.approved_by_id = actor.user.id
        transfer.approved_at = now
        transfer.approval_notes = payload.approval_notes
        db.flush()

        record_history(
            db,
            asset,
            "transfer_approved",
            "status",
            "pending_approval",
            "approved",
        )
        record_security_event(
            db,
            action="asset.transfer.approved",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "status": "approved",
                "approved_by_id": str(actor.user.id),
                "approval_notes": payload.approval_notes,
            },
        )
        return transfer

    @classmethod
    def reject_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferReject,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Rejects a transfer in 'pending_approval' status."""
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "pending_approval":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only pending_approval transfers can be rejected (current status: '{transfer.status}')",
            )

        # Separation of duties: requester cannot reject their own transfer (they should cancel it instead)
        if transfer.created_by_id == actor.user.id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Separation of duties enforced: transfer requester cannot reject their own transfer",
            )

        clean_reason = payload.rejection_reason.strip()
        if not clean_reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A non-empty rejection reason is required",
            )

        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        now = _utc_now()
        transfer.status = "rejected"
        transfer.rejected_by_id = actor.user.id
        transfer.rejected_at = now
        transfer.rejection_reason = clean_reason
        db.flush()

        record_history(
            db,
            asset,
            "transfer_rejected",
            "status",
            "pending_approval",
            "rejected",
        )
        record_security_event(
            db,
            action="asset.transfer.rejected",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "status": "rejected",
                "rejected_by_id": str(actor.user.id),
                "rejection_reason": clean_reason,
            },
        )
        return transfer

    @classmethod
    def cancel_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferCancel,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """Cancels a transfer prior to physical dispatch ('draft', 'pending_approval', 'approved')."""
        cls._lock_company(db, company_id)
        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )

        # Permitted caller: either original creator OR user with asset.assignment.manage
        is_creator = transfer.created_by_id == actor.user.id
        has_manage = actor_has_permission(db, actor.user.id, company_id, "asset.assignment.manage") or _has_system_permission(
            db, actor.user.id, "system.companies.manage"
        )
        if not (is_creator or has_manage):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only the transfer creator or authorized asset manager can cancel this transfer",
            )

        if transfer.status == "dispatched":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Dispatched transfers cannot be cancelled; use receipt or return-to-source flow",
            )
        if transfer.status in ("completed", "rejected", "cancelled"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Terminal transfers in status '{transfer.status}' cannot be cancelled",
            )
        if transfer.status not in ("draft", "pending_approval", "approved"):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Transfers in status '{transfer.status}' cannot be cancelled",
            )

        clean_reason = payload.cancellation_reason.strip()
        if not clean_reason:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="A non-empty cancellation reason is required",
            )

        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        old_status = transfer.status
        now = _utc_now()
        transfer.status = "cancelled"
        transfer.cancelled_by_id = actor.user.id
        transfer.cancelled_at = now
        transfer.cancellation_reason = clean_reason
        db.flush()

        record_history(
            db,
            asset,
            "transfer_cancelled",
            "status",
            old_status,
            "cancelled",
        )
        record_security_event(
            db,
            action="asset.transfer.cancelled",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "previous_status": old_status,
                "status": "cancelled",
                "cancellation_reason": clean_reason,
            },
        )
        return transfer

    @classmethod
    def dispatch_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferDispatch,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """
        Critical transaction: Dispatches an approved asset transfer.
        Closes any active assignment, sets asset.status = 'in_transit', clears active custody,
        and marks the transfer as 'dispatched'.
        """
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        # 1. Lock transfer
        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "approved":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only approved transfers can be dispatched (current status: '{transfer.status}')",
            )

        # 2. Lock asset and verify state
        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        cls._check_asset_eligibility(db, asset)

        # Stale transfer check: asset physical location, organizational placement, and status
        # must still match the captured source snapshot
        if asset.site_id != transfer.source_site_id or asset.location_id != transfer.source_location_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Asset source location has changed since transfer initiation (stale transfer)",
            )
        if asset.responsible_department_id != transfer.source_department_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Asset responsible department has changed since transfer initiation (stale transfer)",
            )
        if asset.cost_center_id != transfer.source_cost_center_id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Asset cost center has changed since transfer initiation (stale transfer)",
            )
        if asset.status != transfer.source_status:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset status has changed from '{transfer.source_status}' to '{asset.status}' since transfer initiation (stale transfer)",
            )

        # Custodian / assignment validation against captured source custodian
        curr_asg = _active_assignment(db, asset.id)
        if transfer.source_custodian_id is not None:
            if curr_asg is None or curr_asg.recipient_id != transfer.source_custodian_id:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Asset custodian or assignment has changed since transfer initiation (stale transfer)",
                )
        else:
            if curr_asg is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Asset was unassigned at transfer initiation but now has an active assignment (stale transfer)",
                )

        # 3. Handle active assignment closure
        now = _utc_now()
        if curr_asg is not None:
            curr_asg.status = "transferred"
            curr_asg.ended_at = now
            curr_asg.transfer_reason = f"Transferred via {transfer.transfer_number}"
            record_history(
                db,
                asset,
                "assignment_transferred",
                "recipient_id",
                str(curr_asg.recipient_id),
                None,
            )
            record_security_event(
                db,
                action="asset.assignment.transferred",
                entity_type="AssetAssignment",
                entity_id=str(curr_asg.id),
                actor_id=actor.user.id,
                company_id=company_id,
                changes={
                    "status": "transferred",
                    "transfer_number": transfer.transfer_number,
                    "ended_at": now.isoformat(),
                },
            )

        # 4. Mutate asset state to in_transit
        old_asset_status = asset.status
        asset.status = "in_transit"
        asset.custodian_name = None  # Custody is severed during transit
        record_history(
            db,
            asset,
            "status_changed",
            "status",
            old_asset_status,
            "in_transit",
        )

        # 5. Mutate transfer state
        transfer.status = "dispatched"
        transfer.dispatched_by_id = actor.user.id
        transfer.dispatched_at = now
        transfer.dispatch_notes = payload.dispatch_notes
        transfer.carrier_reference = payload.carrier_reference
        transfer.gate_pass_number = payload.gate_pass_number
        db.flush()

        # 6. Audit event
        record_security_event(
            db,
            action="asset.transfer.dispatched",
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "status": "dispatched",
                "carrier_reference": payload.carrier_reference,
                "gate_pass_number": payload.gate_pass_number,
                "dispatched_at": now.isoformat(),
            },
        )
        return transfer

    @classmethod
    def receive_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        payload: AssetTransferReceive,
        actor: CurrentActor,
    ) -> AssetTransfer:
        """
        Receives a dispatched transfer. Supports:
        - Regular receipt at destination (updates asset location/dept/cost center, sets status='in_stock').
        - Return to source (restores asset location/dept/cost center to source, sets status='in_stock').
        Neither flow restores or creates an assignment; custodian remains NULL.
        """
        cls._validate_permission(db, actor, company_id, "asset.assignment.manage")
        cls._lock_company(db, company_id)

        # 1. Lock transfer
        transfer = cls._lock_transfer(db, company_id, transfer_id)
        cls._assert_transfer_scope(
            db,
            actor,
            company_id,
            source_site_id=transfer.source_site_id,
            destination_site_id=transfer.destination_site_id,
            entity_id=str(transfer.id),
        )
        if transfer.status != "dispatched":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Only dispatched transfers can be received (current status: '{transfer.status}')",
            )

        # 2. Lock asset
        asset = cls._lock_asset(db, company_id, transfer.asset_id)
        if asset.status != "in_transit":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Asset must be in 'in_transit' status for receipt (current status: '{asset.status}')",
            )

        now = _utc_now()
        is_return = bool(payload.is_returned_to_source)

        if not is_return:
            # Case A: Normal receipt at destination
            asset.site_id = transfer.destination_site_id
            asset.location_id = transfer.destination_location_id
            if transfer.destination_department_id is not None:
                asset.responsible_department_id = transfer.destination_department_id
            if transfer.destination_cost_center_id is not None:
                asset.cost_center_id = transfer.destination_cost_center_id
            asset.status = "in_stock"
            asset.custodian_name = None

            record_history(
                db,
                asset,
                "transfer_received",
                "site_id",
                str(transfer.source_site_id),
                str(transfer.destination_site_id),
            )
            record_history(
                db,
                asset,
                "status_changed",
                "status",
                "in_transit",
                "in_stock",
            )
            audit_action = "asset.transfer.received"
        else:
            # Case B: Returned to source
            asset.site_id = transfer.source_site_id
            asset.location_id = transfer.source_location_id
            asset.responsible_department_id = transfer.source_department_id
            asset.cost_center_id = transfer.source_cost_center_id
            asset.status = "in_stock"
            asset.custodian_name = None

            record_history(
                db,
                asset,
                "transfer_returned_to_source",
                "site_id",
                str(transfer.destination_site_id),
                str(transfer.source_site_id),
            )
            record_history(
                db,
                asset,
                "status_changed",
                "status",
                "in_transit",
                "in_stock",
            )
            audit_action = "asset.transfer.returned_to_source"

        # 3. Update transfer record
        transfer.status = "completed"
        transfer.received_by_id = actor.user.id
        transfer.received_at = now
        transfer.receipt_notes = payload.receipt_notes
        transfer.received_condition = payload.received_condition
        transfer.is_returned_to_source = is_return
        db.flush()

        # 4. Audit event
        record_security_event(
            db,
            action=audit_action,
            entity_type="AssetTransfer",
            entity_id=str(transfer.id),
            actor_id=actor.user.id,
            company_id=company_id,
            changes={
                "status": "completed",
                "is_returned_to_source": is_return,
                "received_condition": payload.received_condition,
                "received_at": now.isoformat(),
            },
        )
        return transfer

    @classmethod
    def _get_transfer(cls, db: Session, company_id: UUID, transfer_id: UUID) -> AssetTransfer:
        transfer = db.scalar(
            select(AssetTransfer)
            .where(AssetTransfer.company_id == company_id, AssetTransfer.id == transfer_id)
        )
        if transfer is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Asset transfer not found",
            )
        return transfer

    @classmethod
    def get_transfer(
        cls,
        db: Session,
        company_id: UUID,
        transfer_id: UUID,
        *,
        actor: CurrentActor | None = None,
    ) -> AssetTransfer:
        """Retrieves an AssetTransfer within company scope without row locking."""
        transfer = cls._get_transfer(db, company_id, transfer_id)
        if actor is not None:
            cls._assert_transfer_scope(
                db,
                actor,
                company_id,
                source_site_id=transfer.source_site_id,
                destination_site_id=transfer.destination_site_id,
                entity_id=str(transfer.id),
            )
        return transfer

    @classmethod
    def list_transfers(
        cls,
        db: Session,
        company_id: UUID,
        asset_id: UUID | None = None,
        status: str | None = None,
        transfer_type: str | None = None,
        source_site_id: UUID | None = None,
        destination_site_id: UUID | None = None,
        date_from: date | datetime | None = None,
        date_to: date | datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        allowed_site_ids: frozenset[UUID] | None = None,
    ) -> list[AssetTransfer]:
        """Lists transfers within company scope with optional composable filters."""
        if date_from is not None and date_to is not None:
            d_from = date_from.date() if isinstance(date_from, datetime) else date_from
            d_to = date_to.date() if isinstance(date_to, datetime) else date_to
            if d_from > d_to:
                raise HTTPException(
                    status_code=422,
                    detail="date_from cannot be later than date_to",
                )

        query = apply_transfer_site_scope(
            select(AssetTransfer).where(AssetTransfer.company_id == company_id),
            allowed_site_ids,
        )
        if asset_id is not None:
            query = query.where(AssetTransfer.asset_id == asset_id)
        if status is not None:
            query = query.where(AssetTransfer.status == status)
        if transfer_type is not None:
            query = query.where(AssetTransfer.transfer_type == transfer_type)
        if source_site_id is not None:
            query = query.where(AssetTransfer.source_site_id == source_site_id)
        if destination_site_id is not None:
            query = query.where(AssetTransfer.destination_site_id == destination_site_id)
        if date_from is not None:
            dt_from = (
                datetime.combine(date_from, datetime.min.time(), tzinfo=timezone.utc)
                if isinstance(date_from, date) and not isinstance(date_from, datetime)
                else (date_from if date_from.tzinfo else date_from.replace(tzinfo=timezone.utc))
            )
            query = query.where(AssetTransfer.created_at >= dt_from)
        if date_to is not None:
            dt_to = (
                datetime.combine(date_to, datetime.max.time(), tzinfo=timezone.utc)
                if isinstance(date_to, date) and not isinstance(date_to, datetime)
                else (date_to if date_to.tzinfo else date_to.replace(tzinfo=timezone.utc))
            )
            query = query.where(AssetTransfer.created_at <= dt_to)

        query = query.order_by(AssetTransfer.created_at.desc()).limit(limit).offset(offset)
        return list(db.scalars(query).all())

