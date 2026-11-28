from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import (
    Asset,
    AssetCategory,
    AssetTransfer,
    Company,
    CostCenter,
    Department,
    Location,
    Site,
    User,
)
from app.reference_service import ENTITY_REFERENCE_TARGETS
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


def _setup_entities(db_session, suffix="1"):
    company = Company(
        id=uuid4(),
        code=f"TRF-{suffix}",
        name=f"Transfer Test Company {suffix}",
        reference_number=f"TRF-{suffix}",
    )
    db_session.add(company)
    db_session.flush()

    user = User(
        id=uuid4(),
        email=f"transfer-user-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    custodian_user = User(
        id=uuid4(),
        email=f"custodian-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    db_session.add_all([user, custodian_user])
    db_session.flush()

    site_a = Site(
        id=uuid4(),
        company_id=company.id,
        code=f"SITE-A-{suffix}",
        name=f"Site Alpha {suffix}",
    )
    site_b = Site(
        id=uuid4(),
        company_id=company.id,
        code=f"SITE-B-{suffix}",
        name=f"Site Beta {suffix}",
    )
    db_session.add_all([site_a, site_b])
    db_session.flush()

    loc_a = Location(
        id=uuid4(),
        company_id=company.id,
        site_id=site_a.id,
        code=f"LOC-A-{suffix}",
        name=f"Location Alpha {suffix}",
    )
    loc_b = Location(
        id=uuid4(),
        company_id=company.id,
        site_id=site_b.id,
        code=f"LOC-B-{suffix}",
        name=f"Location Beta {suffix}",
    )
    db_session.add_all([loc_a, loc_b])

    dept = Department(
        id=uuid4(),
        company_id=company.id,
        code=f"DEPT-{suffix}",
        name=f"Department {suffix}",
    )
    cost_center = CostCenter(
        id=uuid4(),
        company_id=company.id,
        code=f"CC-{suffix}",
        name=f"Cost Center {suffix}",
    )
    category = AssetCategory(
        id=uuid4(),
        company_id=company.id,
        code=f"CAT-{suffix}",
        name=f"Category {suffix}",
    )
    db_session.add_all([dept, cost_center, category])
    db_session.flush()

    asset = Asset(
        id=uuid4(),
        company_id=company.id,
        category_id=category.id,
        asset_number=f"AST-{suffix}-0001",
        status="in_stock",
        site_id=site_a.id,
        location_id=loc_a.id,
        responsible_department_id=dept.id,
        cost_center_id=cost_center.id,
        custodian_name="Initial Custodian Profile",
    )
    db_session.add(asset)
    db_session.commit()

    return {
        "company": company,
        "user": user,
        "custodian_user": custodian_user,
        "site_a": site_a,
        "site_b": site_b,
        "loc_a": loc_a,
        "loc_b": loc_b,
        "dept": dept,
        "cost_center": cost_center,
        "category": category,
        "asset": asset,
    }


def test_reference_service_asset_transfer_mapping():
    assert "asset_transfer" in ENTITY_REFERENCE_TARGETS
    mapping = ENTITY_REFERENCE_TARGETS["asset_transfer"]
    assert mapping["table"] == "asset_transfers"
    assert mapping["column"] == "transfer_number"


def test_asset_transfer_model_persistence_and_relationships(db_session):
    data = _setup_entities(db_session, "persist")
    transfer = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-PERSIST-00001",
        transfer_type="inter_site",
        status="draft",
        asset_id=data["asset"].id,
        source_site_id=data["site_a"].id,
        source_location_id=data["loc_a"].id,
        source_department_id=data["dept"].id,
        source_cost_center_id=data["cost_center"].id,
        source_custodian_id=data["custodian_user"].id,
        source_custodian_name="Custodian Profile Snapshot",
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        destination_department_id=data["dept"].id,
        destination_cost_center_id=data["cost_center"].id,
        reason="Inter-site relocation to branch office",
        created_by_id=data["user"].id,
    )
    db_session.add(transfer)
    db_session.commit()

    fetched = db_session.scalar(select(AssetTransfer).where(AssetTransfer.id == transfer.id))
    assert fetched is not None
    assert fetched.transfer_number == "TRF-PERSIST-00001"
    assert fetched.transfer_type == "inter_site"
    assert fetched.status == "draft"
    assert fetched.asset_id == data["asset"].id
    assert fetched.source_custodian_id == data["custodian_user"].id
    assert fetched.source_custodian_name == "Custodian Profile Snapshot"
    assert fetched.destination_site_id == data["site_b"].id
    assert fetched.destination_location_id == data["loc_b"].id
    assert fetched.is_returned_to_source is False

    # Relationship assertions
    assert fetched.company.id == data["company"].id
    assert fetched.asset.id == data["asset"].id
    assert fetched.created_by.id == data["user"].id
    assert fetched.source_custodian.id == data["custodian_user"].id
    assert fetched.destination_site.id == data["site_b"].id
    assert fetched.destination_location.id == data["loc_b"].id
    assert fetched.destination_department.id == data["dept"].id
    assert fetched.destination_cost_center.id == data["cost_center"].id

    # Back-populates relationship on Asset
    asset_fetched = db_session.scalar(select(Asset).where(Asset.id == data["asset"].id))
    assert len(asset_fetched.transfers) == 1
    assert asset_fetched.transfers[0].id == transfer.id


def test_source_custodian_snapshot_immutability(db_session):
    data = _setup_entities(db_session, "snap")

    # 1. Create transfer with historical custodian snapshot
    transfer = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-SNAP-00001",
        transfer_type="relocation",
        status="draft",
        asset_id=data["asset"].id,
        source_custodian_id=data["custodian_user"].id,
        source_custodian_name="Original Custodian Snapshot Name",
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Testing custodian snapshot immutability",
        created_by_id=data["user"].id,
    )
    db_session.add(transfer)
    db_session.commit()

    # 2. Mutate referenced user profile (email/name)
    data["custodian_user"].email = "mutated-custodian-email@example.invalid"
    # Also simulate clearing asset's current custodian during dispatch
    data["asset"].custodian_name = None
    db_session.commit()

    # 3. Reload transfer and assert historical snapshot is unchanged
    refreshed = db_session.scalar(select(AssetTransfer).where(AssetTransfer.id == transfer.id))
    assert refreshed.source_custodian_name == "Original Custodian Snapshot Name"
    assert refreshed.source_custodian_id == data["custodian_user"].id
    assert refreshed.source_custodian.email == "mutated-custodian-email@example.invalid"

    # 4. Verify None is accepted for assets in stock without a custodian
    transfer_none = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-SNAP-00002",
        transfer_type="relocation",
        status="completed",
        asset_id=data["asset"].id,
        source_custodian_id=None,
        source_custodian_name=None,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Testing None custodian snapshot",
        created_by_id=data["user"].id,
    )
    db_session.add(transfer_none)
    db_session.commit()

    refreshed_none = db_session.scalar(select(AssetTransfer).where(AssetTransfer.id == transfer_none.id))
    assert refreshed_none.source_custodian_id is None
    assert refreshed_none.source_custodian_name is None


def test_source_custodian_foreign_key_deletion_restricted(db_session):
    data = _setup_entities(db_session, "restrict")

    transfer = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-RESTRICT-00001",
        transfer_type="inter_site",
        status="draft",
        asset_id=data["asset"].id,
        source_custodian_id=data["custodian_user"].id,
        source_custodian_name="Protected Custodian Name",
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Testing ON DELETE RESTRICT on source_custodian_id",
        created_by_id=data["user"].id,
    )
    db_session.add(transfer)
    db_session.commit()

    # Attempt to delete referenced custodian user -> must be rejected with IntegrityError
    db_session.delete(data["custodian_user"])
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Verify after rollback that transfer and snapshot remain completely preserved
    transfer_check = db_session.scalar(select(AssetTransfer).where(AssetTransfer.id == transfer.id))
    assert transfer_check is not None
    assert transfer_check.source_custodian_id == data["custodian_user"].id
    assert transfer_check.source_custodian_name == "Protected Custodian Name"


def test_asset_transfer_status_check_constraint(db_session):
    data = _setup_entities(db_session, "stat")

    valid_statuses = [
        "draft",
        "pending_approval",
        "approved",
        "dispatched",
        "completed",
        "cancelled",
        "rejected",
    ]
    for i, st in enumerate(valid_statuses):
        transfer = AssetTransfer(
            id=uuid4(),
            company_id=data["company"].id,
            transfer_number=f"TRF-STAT-{i:05d}",
            transfer_type="relocation",
            status=st,
            asset_id=data["asset"].id,
            source_status="in_stock",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b"].id,
            reason=f"Testing status {st}",
            created_by_id=data["user"].id,
        )
        if st in ("completed", "cancelled", "rejected", "draft") and i == 0:
            db_session.add(transfer)
            db_session.commit()
            db_session.delete(transfer)
            db_session.commit()

    # Invalid status should violate check constraint
    invalid_transfer = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-INVALID-STAT",
        transfer_type="relocation",
        status="in_transit",  # in_transit is Asset status, not AssetTransfer status!
        asset_id=data["asset"].id,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Testing invalid status",
        created_by_id=data["user"].id,
    )
    db_session.add(invalid_transfer)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_asset_transfer_type_check_constraint(db_session):
    data = _setup_entities(db_session, "type")

    valid_types = ["relocation", "inter_site", "department_reallocation"]
    for i, tt in enumerate(valid_types):
        transfer = AssetTransfer(
            id=uuid4(),
            company_id=data["company"].id,
            transfer_number=f"TRF-TYPE-{i:05d}",
            transfer_type=tt,
            status="completed",
            asset_id=data["asset"].id,
            source_status="in_stock",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b"].id,
            reason=f"Testing type {tt}",
            created_by_id=data["user"].id,
        )
        db_session.add(transfer)
        db_session.commit()

    # Invalid transfer type
    invalid_transfer = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-INVALID-TYPE",
        transfer_type="cross_border_shipping",
        status="completed",
        asset_id=data["asset"].id,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Testing invalid transfer type",
        created_by_id=data["user"].id,
    )
    db_session.add(invalid_transfer)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_asset_transfer_unique_number_per_company(db_session):
    data1 = _setup_entities(db_session, "uq1")
    data2 = _setup_entities(db_session, "uq2")

    t1 = AssetTransfer(
        id=uuid4(),
        company_id=data1["company"].id,
        transfer_number="TRF-SHARED-001",
        transfer_type="relocation",
        status="completed",
        asset_id=data1["asset"].id,
        source_status="in_stock",
        destination_site_id=data1["site_b"].id,
        destination_location_id=data1["loc_b"].id,
        reason="Reason 1",
        created_by_id=data1["user"].id,
    )
    db_session.add(t1)
    db_session.commit()

    # Same transfer number in Company 2 succeeds (tenant isolation)
    t2 = AssetTransfer(
        id=uuid4(),
        company_id=data2["company"].id,
        transfer_number="TRF-SHARED-001",
        transfer_type="relocation",
        status="completed",
        asset_id=data2["asset"].id,
        source_status="in_stock",
        destination_site_id=data2["site_b"].id,
        destination_location_id=data2["loc_b"].id,
        reason="Reason 2",
        created_by_id=data2["user"].id,
    )
    db_session.add(t2)
    db_session.commit()

    # Duplicate transfer number in Company 1 fails
    t3 = AssetTransfer(
        id=uuid4(),
        company_id=data1["company"].id,
        transfer_number="TRF-SHARED-001",
        transfer_type="relocation",
        status="completed",
        asset_id=data1["asset"].id,
        source_status="in_stock",
        destination_site_id=data1["site_b"].id,
        destination_location_id=data1["loc_b"].id,
        reason="Duplicate in company 1",
        created_by_id=data1["user"].id,
    )
    db_session.add(t3)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_partial_unique_index_active_transfer(db_session):
    data = _setup_entities(db_session, "active")

    # 1. Create first active transfer in 'draft'
    t1 = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-ACT-00001",
        transfer_type="inter_site",
        status="draft",
        asset_id=data["asset"].id,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="First active transfer",
        created_by_id=data["user"].id,
    )
    db_session.add(t1)
    db_session.commit()

    # 2. Attempt to create a second active transfer (e.g. pending_approval) for same asset
    t2 = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-ACT-00002",
        transfer_type="relocation",
        status="pending_approval",
        asset_id=data["asset"].id,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="Second active transfer collision",
        created_by_id=data["user"].id,
    )
    db_session.add(t2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # 3. Transition first transfer to terminal state ('completed')
    t1_fetched = db_session.scalar(select(AssetTransfer).where(AssetTransfer.id == t1.id))
    t1_fetched.status = "completed"
    db_session.commit()

    # 4. Now creating a new active transfer for the same asset succeeds!
    t3 = AssetTransfer(
        id=uuid4(),
        company_id=data["company"].id,
        transfer_number="TRF-ACT-00003",
        transfer_type="relocation",
        status="draft",
        asset_id=data["asset"].id,
        source_status="in_stock",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b"].id,
        reason="New active transfer after completion",
        created_by_id=data["user"].id,
    )
    db_session.add(t3)
    db_session.commit()
    assert t3.id is not None


def test_pydantic_schemas_validation():
    asset_id = uuid4()
    site_id = uuid4()
    loc_id = uuid4()

    # AssetTransferCreate - valid
    create_payload = AssetTransferCreate(
        asset_id=asset_id,
        transfer_type="inter_site",
        destination_site_id=site_id,
        destination_location_id=loc_id,
        reason="Relocating asset for operational requirements",
    )
    assert create_payload.asset_id == asset_id
    assert create_payload.transfer_type == "inter_site"
    assert "destination_custodian_id" not in create_payload.model_fields
    assert "intended_custodian_id" not in create_payload.model_fields

    # AssetTransferCreate - invalid transfer type
    with pytest.raises(ValidationError):
        AssetTransferCreate(
            asset_id=asset_id,
            transfer_type="unsupported_type",
            destination_site_id=site_id,
            destination_location_id=loc_id,
            reason="Relocating",
        )

    # AssetTransferUpdate - partial
    update_payload = AssetTransferUpdate(
        reason="Updated relocation reason",
    )
    assert update_payload.reason == "Updated relocation reason"
    assert update_payload.transfer_type is None

    # AssetTransferApprove
    approve_payload = AssetTransferApprove(approval_notes="Approved by manager")
    assert approve_payload.approval_notes == "Approved by manager"

    # AssetTransferReject - requires non-empty reason
    reject_payload = AssetTransferReject(rejection_reason="Asset is needed at source")
    assert reject_payload.rejection_reason == "Asset is needed at source"
    with pytest.raises(ValidationError):
        AssetTransferReject(rejection_reason="")

    # AssetTransferDispatch
    dispatch_payload = AssetTransferDispatch(
        dispatch_notes="Dispatched via logistics partner",
        carrier_reference="CARRIER-TRACK-1234",
        gate_pass_number="GP-2026-001",
    )
    assert dispatch_payload.carrier_reference == "CARRIER-TRACK-1234"

    # AssetTransferReceive
    receive_payload = AssetTransferReceive(
        receipt_notes="Received in good condition",
        received_condition="good",
        is_returned_to_source=False,
    )
    assert receive_payload.is_returned_to_source is False

    # AssetTransferCancel - requires non-empty reason
    cancel_payload = AssetTransferCancel(cancellation_reason="No longer required")
    assert cancel_payload.cancellation_reason == "No longer required"
    with pytest.raises(ValidationError):
        AssetTransferCancel(cancellation_reason="")

    # AssetTransferRead - verifies source_custodian_name
    read_payload = AssetTransferRead(
        id=uuid4(),
        company_id=uuid4(),
        transfer_number="DEMO-TRF-2026-00001",
        transfer_type="inter_site",
        status="draft",
        asset_id=asset_id,
        source_site_id=site_id,
        source_location_id=loc_id,
        source_custodian_id=uuid4(),
        source_custodian_name="Snapshot Custodian User",
        source_status="in_stock",
        destination_site_id=site_id,
        destination_location_id=loc_id,
        reason="Test transfer read",
        created_by_id=uuid4(),
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    assert read_payload.transfer_number == "DEMO-TRF-2026-00001"
    assert read_payload.source_custodian_name == "Snapshot Custodian User"
    assert read_payload.status == "draft"
