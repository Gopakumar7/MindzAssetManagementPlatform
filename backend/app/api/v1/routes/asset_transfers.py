"""
Asset Transfer API Routes — Phase 2B API Routing & Endpoints

Provides REST endpoints for the complete Asset Transfer lifecycle:
- Create draft transfer
- Retrieve transfer details
- List transfers with composable filters & pagination
- Update draft transfer
- Submit transfer for approval
- Approve transfer
- Reject transfer
- Cancel transfer (creator or authorized manager)
- Dispatch transfer
- Receive transfer at destination / return to source
"""

from __future__ import annotations

from datetime import date
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.asset_transfer_service import AssetTransferService
from app.database import get_db
from app.reference_service import SequenceInactiveError, SequenceNotFoundError
from app.schemas import (
    AssetTransferApprove,
    AssetTransferCancel,
    AssetTransferCreate,
    AssetTransferDispatch,
    AssetTransferRead,
    AssetTransferReceive,
    AssetTransferReject,
    AssetTransferSubmit,
    AssetTransferUpdate,
)
from app.models import Asset
from app.security import (
    CurrentActor,
    assert_site_in_scope,
    current_actor,
    get_actor_site_scope,
    require_permission,
)
from app.services import get_company, get_scoped

router = APIRouter(
    prefix="/companies/{company_id}/transfers",
    tags=["asset-transfers"],
    dependencies=[Depends(current_actor)],
)


def commit(db: Session) -> None:
    """Commits the active transaction or translates integrity conflicts to HTTP 409."""
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None)
        constraint_name = None
        if hasattr(orig, "diag") and orig.diag:
            constraint_name = getattr(orig.diag, "constraint_name", None)
        if sqlstate == "23505" or (constraint_name and "uq_asset_transfers" in constraint_name):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"A database integrity conflict occurred: {constraint_name or 'duplicate key'}",
            ) from exc
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A database integrity conflict occurred while processing the transfer.",
        ) from exc


@router.post(
    "",
    response_model=AssetTransferRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def create_transfer(
    company_id: UUID,
    payload: AssetTransferCreate,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Creates a new asset transfer in draft status."""
    try:
        transfer = AssetTransferService.create_transfer(db, company_id, payload, actor)
    except SequenceNotFoundError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Asset transfer numbering sequence is not configured for this company. Please contact an administrator.",
        ) from exc
    except SequenceInactiveError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Asset transfer numbering sequence is currently inactive for this company. Please contact an administrator.",
        ) from exc
    commit(db)
    db.refresh(transfer)
    return transfer


@router.get(
    "",
    response_model=list[AssetTransferRead],
    dependencies=[Depends(require_permission("asset.read"))],
)
def list_transfers(
    company_id: UUID,
    asset_id: UUID | None = Query(default=None, description="Filter by asset ID"),
    status: str | None = Query(default=None, description="Filter by transfer status"),
    transfer_type: str | None = Query(default=None, description="Filter by transfer type"),
    source_site_id: UUID | None = Query(default=None, description="Filter by source site"),
    destination_site_id: UUID | None = Query(default=None, description="Filter by destination site"),
    date_from: date | None = Query(default=None, description="Filter created on or after date"),
    date_to: date | None = Query(default=None, description="Filter created on or before date"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> list[AssetTransferRead]:
    """Lists asset transfers for a company with optional filters and pagination."""
    get_company(db, company_id)
    allowed_sites = get_actor_site_scope(db, actor.user.id, company_id)
    if allowed_sites is not None and source_site_id is not None and source_site_id not in allowed_sites:
        assert_site_in_scope(db, actor.user.id, company_id, source_site_id, entity_type="Site")
    if allowed_sites is not None and destination_site_id is not None and destination_site_id not in allowed_sites:
        assert_site_in_scope(db, actor.user.id, company_id, destination_site_id, entity_type="Site")
    return AssetTransferService.list_transfers(
        db,
        company_id=company_id,
        asset_id=asset_id,
        status=status,
        transfer_type=transfer_type,
        source_site_id=source_site_id,
        destination_site_id=destination_site_id,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
        allowed_site_ids=allowed_sites,
    )


@router.get(
    "/{transfer_id}",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.read"))],
)
def get_transfer(
    company_id: UUID,
    transfer_id: UUID,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Retrieves an asset transfer by ID within company scope."""
    get_company(db, company_id)
    return AssetTransferService.get_transfer(db, company_id, transfer_id, actor=actor)


@router.patch(
    "/{transfer_id}",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def update_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferUpdate,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Updates destination or reason for a draft transfer."""
    transfer = AssetTransferService.update_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/submit",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def submit_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferSubmit | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Submits a draft transfer for approval."""
    if payload is None:
        payload = AssetTransferSubmit()
    transfer = AssetTransferService.submit_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/approve",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def approve_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferApprove | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Approves a pending transfer with strict Separation of Duties enforcement."""
    if payload is None:
        payload = AssetTransferApprove()
    transfer = AssetTransferService.approve_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/reject",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def reject_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferReject,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Rejects a pending transfer with mandatory rejection reason."""
    transfer = AssetTransferService.reject_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/cancel",
    response_model=AssetTransferRead,
    # Tenant boundary guard: company membership ('company.read') is enforced at the API
    # boundary BEFORE the transfer is looked up, so non-members receive an identical 404
    # ('Company not found') whether or not the transfer ID exists. The creator-or-manager
    # cancellation rule is still enforced by AssetTransferService.cancel_transfer.
    dependencies=[Depends(require_permission("company.read"))],
)
def cancel_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferCancel,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Cancels a draft, pending, or approved transfer. Authorized for transfer creator or assignment managers."""
    transfer = AssetTransferService.cancel_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/dispatch",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def dispatch_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferDispatch | None = None,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Dispatches an approved transfer: validates state, severs active assignment, and transitions asset to in_transit."""
    if payload is None:
        payload = AssetTransferDispatch()
    transfer = AssetTransferService.dispatch_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer


@router.post(
    "/{transfer_id}/receive",
    response_model=AssetTransferRead,
    dependencies=[Depends(require_permission("asset.assignment.manage"))],
)
def receive_transfer(
    company_id: UUID,
    transfer_id: UUID,
    payload: AssetTransferReceive,
    actor: CurrentActor = Depends(current_actor),
    db: Session = Depends(get_db),
) -> AssetTransferRead:
    """Receives a dispatched transfer at destination or returns it to source."""
    transfer = AssetTransferService.receive_transfer(db, company_id, transfer_id, payload, actor)
    commit(db)
    db.refresh(transfer)
    return transfer
