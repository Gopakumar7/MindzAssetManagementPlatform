from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.asset_transfer_service import AssetTransferService
from app.services import next_asset_lifecycle_seq
from app.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetHistory,
    AssetTransfer,
    AuditEvent,
    Company,
    CompanyMembership,
    CostCenter,
    Department,
    Location,
    MaintenanceRequest,
    Permission,
    Role,
    Site,
    SystemRoleAssignment,
    User,
    role_permissions,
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
from app.security import CurrentActor


def _setup_service_test_data(db_session, suffix="svc"):
    clean_base = suffix.replace("-", "").replace("_", "").upper()[:6]
    company_code = f"TRF{clean_base}"
    company_b_code = f"TBF{clean_base}"
    company = Company(
        id=uuid4(),
        code=company_code,
        name=f"Transfer Service Co {suffix}",
        reference_number=company_code,
    )
    company_b = Company(
        id=uuid4(),
        code=company_b_code,
        name=f"Transfer Foreign Co {suffix}",
        reference_number=company_b_code,
    )
    db_session.add_all([company, company_b])
    db_session.flush()

    ReferenceNumberService.provision_company_sequences(db_session, company.id, prefix_base=company.code)
    ReferenceNumberService.provision_company_sequences(db_session, company_b.id, prefix_base=company_b.code)
    db_session.flush()

    role_mgr = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "asset_manager"))
    role_user = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "read_only_user"))

    admin_user = User(
        id=uuid4(),
        email=f"admin-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    requester_user = User(
        id=uuid4(),
        email=f"requester-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    approver_user = User(
        id=uuid4(),
        email=f"approver-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    custodian_user = User(
        id=uuid4(),
        email=f"custodian-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    foreign_user = User(
        id=uuid4(),
        email=f"foreign-{suffix}@example.invalid",
        password_hash="dummy_hash",
        is_active=True,
    )
    db_session.add_all([admin_user, requester_user, approver_user, custodian_user, foreign_user])
    db_session.flush()

    # Memberships in company A
    db_session.add_all([
        CompanyMembership(company_id=company.id, user_id=admin_user.id, role_id=role_mgr.id, status="active"),
        CompanyMembership(company_id=company.id, user_id=requester_user.id, role_id=role_mgr.id, status="active"),
        CompanyMembership(company_id=company.id, user_id=approver_user.id, role_id=role_mgr.id, status="active"),
        CompanyMembership(company_id=company.id, user_id=custodian_user.id, role_id=role_user.id, status="active"),
        # Foreign user belongs to company B
        CompanyMembership(company_id=company_b.id, user_id=foreign_user.id, role_id=role_mgr.id, status="active"),
    ])
    db_session.flush()

    # Sites and locations for Company A
    site_a = Site(id=uuid4(), company_id=company.id, code=f"HQ-{suffix}", name=f"Headquarters {suffix}")
    site_b = Site(id=uuid4(), company_id=company.id, code=f"BR-{suffix}", name=f"Branch {suffix}")
    db_session.add_all([site_a, site_b])
    db_session.flush()

    loc_a1 = Location(id=uuid4(), company_id=company.id, site_id=site_a.id, code=f"HQ-L1-{suffix}", name=f"HQ Floor 1 {suffix}")
    loc_a2 = Location(id=uuid4(), company_id=company.id, site_id=site_a.id, code=f"HQ-L2-{suffix}", name=f"HQ Floor 2 {suffix}")
    loc_b1 = Location(id=uuid4(), company_id=company.id, site_id=site_b.id, code=f"BR-L1-{suffix}", name=f"BR Floor 1 {suffix}")
    db_session.add_all([loc_a1, loc_a2, loc_b1])

    # Sites and locations for Company B (for tenant isolation tests)
    site_foreign = Site(id=uuid4(), company_id=company_b.id, code=f"FOR-{suffix}", name=f"Foreign Site {suffix}")
    db_session.add(site_foreign)
    db_session.flush()
    loc_foreign = Location(id=uuid4(), company_id=company_b.id, site_id=site_foreign.id, code=f"FOR-L1-{suffix}", name=f"Foreign Loc {suffix}")
    db_session.add(loc_foreign)

    dept_it = Department(id=uuid4(), company_id=company.id, code=f"IT-{suffix}", name=f"IT Department {suffix}")
    dept_hr = Department(id=uuid4(), company_id=company.id, code=f"HR-{suffix}", name=f"HR Department {suffix}")
    cost_center_1 = CostCenter(id=uuid4(), company_id=company.id, code=f"CC1-{suffix}", name=f"Cost Center 1 {suffix}")
    cost_center_2 = CostCenter(id=uuid4(), company_id=company.id, code=f"CC2-{suffix}", name=f"Cost Center 2 {suffix}")
    category = AssetCategory(id=uuid4(), company_id=company.id, code=f"LAP-{suffix}", name=f"Laptops {suffix}")
    db_session.add_all([dept_it, dept_hr, cost_center_1, cost_center_2, category])
    db_session.flush()

    # Asset for Company A
    asset = Asset(
        id=uuid4(),
        company_id=company.id,
        category_id=category.id,
        asset_number=f"AST-SVC-{suffix}-001",
        status="in_stock",
        site_id=site_a.id,
        location_id=loc_a1.id,
        responsible_department_id=dept_it.id,
        cost_center_id=cost_center_1.id,
    )
    # Asset for Company B
    category_b = AssetCategory(id=uuid4(), company_id=company_b.id, code=f"CAT-B-{suffix}", name=f"Category B {suffix}")
    db_session.add(category_b)
    db_session.flush()
    asset_foreign = Asset(
        id=uuid4(),
        company_id=company_b.id,
        category_id=category_b.id,
        asset_number=f"AST-FOR-{suffix}-001",
        status="in_stock",
        site_id=site_foreign.id,
        location_id=loc_foreign.id,
    )
    db_session.add_all([asset, asset_foreign])
    db_session.commit()

    return {
        "company": company,
        "company_b": company_b,
        "admin_actor": CurrentActor(user=admin_user, session=None),
        "requester_actor": CurrentActor(user=requester_user, session=None),
        "approver_actor": CurrentActor(user=approver_user, session=None),
        "custodian_user": custodian_user,
        "foreign_actor": CurrentActor(user=foreign_user, session=None),
        "site_a": site_a,
        "site_b": site_b,
        "site_foreign": site_foreign,
        "loc_a1": loc_a1,
        "loc_a2": loc_a2,
        "loc_b1": loc_b1,
        "loc_foreign": loc_foreign,
        "dept_it": dept_it,
        "dept_hr": dept_hr,
        "cost_center_1": cost_center_1,
        "cost_center_2": cost_center_2,
        "asset": asset,
        "asset_foreign": asset_foreign,
    }


def test_create_transfer_draft_success(db_session):
    data = _setup_service_test_data(db_session, "create_draft")

    payload = AssetTransferCreate(
        asset_id=data["asset"].id,
        transfer_type="inter_site",
        destination_site_id=data["site_b"].id,
        destination_location_id=data["loc_b1"].id,
        destination_department_id=data["dept_hr"].id,
        destination_cost_center_id=data["cost_center_2"].id,
        reason="Inter-site operational reallocation",
    )
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=payload,
        actor=data["requester_actor"],
    )
    db_session.commit()

    assert transfer.id is not None
    assert transfer.status == "draft"
    assert transfer.transfer_type == "inter_site"
    assert transfer.transfer_number.startswith(data["company"].code)
    # Source snapshot verification
    assert transfer.source_site_id == data["site_a"].id
    assert transfer.source_location_id == data["loc_a1"].id
    assert transfer.source_department_id == data["dept_it"].id
    assert transfer.source_cost_center_id == data["cost_center_1"].id
    assert transfer.source_custodian_id is None
    assert transfer.source_custodian_name is None
    assert transfer.source_status == "in_stock"
    # Destination verification
    assert transfer.destination_site_id == data["site_b"].id
    assert transfer.destination_location_id == data["loc_b1"].id

    # Verify audit event and history
    audit = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.company_id == data["company"].id,
            AuditEvent.action == "asset.transfer.created",
            AuditEvent.entity_id == str(transfer.id),
        )
    )
    assert audit is not None
    assert audit.outcome == "success"

    history = db_session.scalar(
        select(AssetHistory).where(
            AssetHistory.company_id == data["company"].id,
            AssetHistory.asset_id == data["asset"].id,
            AssetHistory.event_type == "transfer_created",
        )
    )
    assert history is not None
    assert history.new_value == transfer.transfer_number


def test_create_transfer_requires_different_destination(db_session):
    data = _setup_service_test_data(db_session, "diff_dest")

    # 1. Inter-site to same site must fail
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="inter_site",
                destination_site_id=data["site_a"].id,  # Same as asset's current site
                destination_location_id=data["loc_a2"].id,
                reason="Invalid inter-site",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 422
    assert "Inter-site transfer requires destination site to differ" in exc_info.value.detail

    # 2. Relocation to same location must fail
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a1"].id,  # Same location
                reason="Invalid relocation",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 422
    assert "Relocation transfer requires destination location to differ" in exc_info.value.detail


def test_create_transfer_asset_ineligibility(db_session):
    data = _setup_service_test_data(db_session, "ineligible")

    # 1. Reversed asset cannot be transferred
    data["asset"].status = "reversed"
    db_session.commit()
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a2"].id,
                reason="Transfer reversed asset",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "is reversed" in exc_info.value.detail
    db_session.rollback()

    # 2. Disposed asset cannot be transferred
    data["asset"].status = "disposed"
    db_session.commit()
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a2"].id,
                reason="Transfer disposed asset",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "is disposed" in exc_info.value.detail
    db_session.rollback()

    # 3. Asset under maintenance cannot be transferred
    data["asset"].status = "maintenance"
    db_session.commit()
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a2"].id,
                reason="Transfer maintenance asset",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "undergoing maintenance" in exc_info.value.detail
    db_session.rollback()

    # 4. Asset with active MaintenanceRequest cannot be transferred
    data["asset"].status = "in_stock"
    maint_req = MaintenanceRequest(
        id=uuid4(),
        company_id=data["company"].id,
        asset_id=data["asset"].id,
        requester_id=data["requester_actor"].user.id,
        title="Active Issue",
        issue_description="Checking maintenance block",
        reported_date=date.today(),
        status="open",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, data["asset"]),
    )
    db_session.add(maint_req)
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a2"].id,
                reason="Transfer asset with open request",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "active maintenance request" in exc_info.value.detail


def test_create_transfer_prevents_duplicate_active_transfer(db_session):
    data = _setup_service_test_data(db_session, "dup_active")

    t1 = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="First active transfer",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()
    assert t1.status == "draft"

    # Attempt second transfer while first is in draft
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a2"].id,
                reason="Second conflicting transfer",
            ),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "already has an active transfer" in exc_info.value.detail


def test_update_draft_transfer_lifecycle(db_session):
    data = _setup_service_test_data(db_session, "upd_draft")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="relocation",
            destination_site_id=data["site_a"].id,
            destination_location_id=data["loc_a2"].id,
            reason="Initial relocation reason",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Update draft
    updated = AssetTransferService.update_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferUpdate(
            reason="Refined relocation reason",
            destination_department_id=data["dept_hr"].id,
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()
    assert updated.reason == "Refined relocation reason"
    assert updated.destination_department_id == data["dept_hr"].id

    # Transition to pending_approval and ensure update is rejected
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferSubmit(notes="Submitted"),
        actor=data["requester_actor"],
    )
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.update_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferUpdate(reason="Attempt update on pending"),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Only draft transfers can be modified" in exc_info.value.detail


def test_submit_approve_and_separation_of_duties(db_session):
    data = _setup_service_test_data(db_session, "sep_duties")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Move to branch",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Submit
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["requester_actor"],
    )
    db_session.commit()
    assert transfer.status == "pending_approval"

    # Separation of duties: requester cannot approve own transfer
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.approve_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferApprove(approval_notes="Self-approval attempt"),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 403
    assert "Separation of duties enforced" in exc_info.value.detail

    # Separation of duties: requester who possesses system administrator privileges STILL cannot self-approve
    role_sysadmin = db_session.scalar(select(Role).where(Role.code == "system_admin", Role.scope == "system"))
    perm_sys = db_session.scalar(select(Permission).where(Permission.code == "system.companies.manage"))
    if not perm_sys:
        perm_sys = Permission(id=uuid4(), code="system.companies.manage", name="System Manage", scope="system")
        db_session.add(perm_sys)
        db_session.flush()
    if not role_sysadmin:
        role_sysadmin = Role(id=uuid4(), code="system_admin", name="System Admin", scope="system")
        db_session.add(role_sysadmin)
        db_session.flush()
        db_session.execute(role_permissions.insert().values(role_id=role_sysadmin.id, permission_id=perm_sys.id))
        db_session.flush()
    db_session.add(SystemRoleAssignment(user_id=data["requester_actor"].user.id, role_id=role_sysadmin.id))
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.approve_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferApprove(approval_notes="Platform admin self-approval attempt"),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 403
    assert "Separation of duties enforced" in exc_info.value.detail

    # Distinct approver succeeds
    approved = AssetTransferService.approve_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferApprove(approval_notes="Authorized by supervisor"),
        actor=data["approver_actor"],
    )
    db_session.commit()
    assert approved.status == "approved"
    assert approved.approved_by_id == data["approver_actor"].user.id
    assert approved.approved_at is not None
    assert approved.approval_notes == "Authorized by supervisor"


def test_approve_transfer_accepts_none_payload(db_session):
    """approve_transfer explicitly supports payload=None (normalised to no approval notes)."""
    data = _setup_service_test_data(db_session, "approve_none")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="None payload approval",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["requester_actor"],
    )
    db_session.commit()

    # SoD still enforced with None payload
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.approve_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=None,
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 403

    approved = AssetTransferService.approve_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["approver_actor"],
    )
    db_session.commit()
    assert approved.status == "approved"
    assert approved.approved_by_id == data["approver_actor"].user.id
    assert approved.approval_notes is None

    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "asset.transfer.approved",
            AuditEvent.entity_id == str(transfer.id),
        )
    )
    assert event is not None
    assert event.changes["approval_notes"] is None


def test_reject_transfer_lifecycle(db_session):
    data = _setup_service_test_data(db_session, "reject")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Inter-site request",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Rejecting requires reason
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.reject_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferReject(rejection_reason="   "),
            actor=data["approver_actor"],
        )
    assert exc_info.value.status_code == 422

    # Valid rejection
    rejected = AssetTransferService.reject_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferReject(rejection_reason="Asset needed at headquarters"),
        actor=data["approver_actor"],
    )
    db_session.commit()
    assert rejected.status == "rejected"
    assert rejected.rejected_by_id == data["approver_actor"].user.id
    assert rejected.rejection_reason == "Asset needed at headquarters"


def test_cancel_transfer_rules(db_session):
    data = _setup_service_test_data(db_session, "cancel")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="relocation",
            destination_site_id=data["site_a"].id,
            destination_location_id=data["loc_a2"].id,
            reason="Temporary move",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Creator can cancel draft
    cancelled = AssetTransferService.cancel_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferCancel(cancellation_reason="No longer required"),
        actor=data["requester_actor"],
    )
    db_session.commit()
    assert cancelled.status == "cancelled"
    assert cancelled.cancellation_reason == "No longer required"

    # Terminal transfer cannot be cancelled again
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.cancel_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferCancel(cancellation_reason="Repeat cancel"),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Terminal transfers" in exc_info.value.detail


def test_dispatch_with_active_assignment_severance(db_session):
    data = _setup_service_test_data(db_session, "dispatch_asg")

    # 1. Assign asset to custodian
    assignment = AssetAssignment(
        id=uuid4(),
        company_id=data["company"].id,
        asset_id=data["asset"].id,
        recipient_id=data["custodian_user"].id,
        responsible_department_id=data["dept_it"].id,
        location_id=data["loc_a1"].id,
        effective_date=date.today(),
        status="active",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, data["asset"]),
    )
    data["asset"].status = "assigned"
    data["asset"].custodian_name = data["custodian_user"].email
    db_session.add(assignment)
    db_session.commit()

    # 2. Create transfer (captures custodian snapshot)
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Relocate assigned asset",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()
    assert transfer.source_custodian_id == data["custodian_user"].id
    assert transfer.source_custodian_name == data["custodian_user"].email
    assert transfer.source_status == "assigned"

    # 3. Submit and Approve
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["requester_actor"],
    )
    AssetTransferService.approve_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferApprove(approval_notes="Approved for branch deployment"),
        actor=data["approver_actor"],
    )
    db_session.commit()

    # 4. Dispatch transfer (critical transaction)
    dispatched = AssetTransferService.dispatch_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferDispatch(
            dispatch_notes="Dispatched via secure carrier",
            carrier_reference="TRACK-8899",
            gate_pass_number="GP-HQ-001",
        ),
        actor=data["admin_actor"],
    )
    db_session.commit()

    # Assertions on transfer
    assert dispatched.status == "dispatched"
    assert dispatched.carrier_reference == "TRACK-8899"
    assert dispatched.gate_pass_number == "GP-HQ-001"
    assert dispatched.dispatched_by_id == data["admin_actor"].user.id

    # Assertions on asset
    refreshed_asset = db_session.scalar(select(Asset).where(Asset.id == data["asset"].id))
    assert refreshed_asset.status == "in_transit"
    assert refreshed_asset.custodian_name is None  # Severed!

    # Assertions on assignment
    refreshed_asg = db_session.scalar(select(AssetAssignment).where(AssetAssignment.id == assignment.id))
    assert refreshed_asg.status == "transferred"
    assert refreshed_asg.ended_at is not None
    assert f"Transferred via {transfer.transfer_number}" in refreshed_asg.transfer_reason

    # Dispatched transfer CANNOT be cancelled
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.cancel_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferCancel(cancellation_reason="Try cancel dispatched"),
            actor=data["requester_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Dispatched transfers cannot be cancelled" in exc_info.value.detail


def test_dispatch_stale_transfer_detection(db_session):
    data = _setup_service_test_data(db_session, "stale")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Move branch",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=None,
        actor=data["requester_actor"],
    )
    AssetTransferService.approve_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferApprove(approval_notes="Approved"),
        actor=data["approver_actor"],
    )
    db_session.commit()

    # Simulate asset physical move to another location before dispatch happens
    data["asset"].location_id = data["loc_a2"].id
    db_session.commit()

    # Dispatch should detect location mismatch and reject
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset source location has changed" in exc_info.value.detail


def test_dispatch_stale_department_detection(db_session):
    data = _setup_service_test_data(db_session, "stale_dept")
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="department_reallocation",
            destination_site_id=data["site_a"].id,
            destination_location_id=data["loc_a1"].id,
            destination_department_id=data["dept_hr"].id,
            reason="Reallocate to HR",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    db_session.commit()

    # Asset department is updated prior to dispatch
    data["asset"].responsible_department_id = data["dept_hr"].id
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset responsible department has changed" in exc_info.value.detail


def test_dispatch_stale_cost_center_detection(db_session):
    data = _setup_service_test_data(db_session, "stale_cc")
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="department_reallocation",
            destination_site_id=data["site_a"].id,
            destination_location_id=data["loc_a1"].id,
            destination_department_id=data["dept_it"].id,
            destination_cost_center_id=data["cost_center_2"].id,
            reason="Reallocate cost center",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    db_session.commit()

    # Asset cost center is changed prior to dispatch
    data["asset"].cost_center_id = data["cost_center_2"].id
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset cost center has changed" in exc_info.value.detail


def test_dispatch_stale_asset_status_detection(db_session):
    data = _setup_service_test_data(db_session, "stale_stat")
    # Asset starts in_stock (source_status = 'in_stock')
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Inter-site relocation",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    db_session.commit()

    # Mutate asset status to something different, e.g., 'assigned'
    data["asset"].status = "assigned"
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset status has changed" in exc_info.value.detail


def test_dispatch_stale_custodian_detection(db_session):
    data = _setup_service_test_data(db_session, "stale_cust")
    # 1. Assign asset to Custodian A
    assignment_a = AssetAssignment(
        id=uuid4(),
        company_id=data["company"].id,
        asset_id=data["asset"].id,
        recipient_id=data["custodian_user"].id,
        responsible_department_id=data["dept_it"].id,
        location_id=data["loc_a1"].id,
        effective_date=date.today(),
        status="active",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, data["asset"]),
    )
    data["asset"].status = "assigned"
    data["asset"].custodian_name = data["custodian_user"].email
    db_session.add(assignment_a)
    db_session.commit()

    # 2. Create transfer (captures Custodian A)
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Move assigned asset",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    db_session.commit()

    # 3. Simulate Custodian A returned and Custodian B assigned
    assignment_a.status = "returned"
    assignment_a.ended_at = datetime.now(timezone.utc)
    new_custodian = User(id=uuid4(), email="new-custodian-stale@example.invalid", password_hash="hash", is_active=True)
    role_user = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "read_only_user"))
    db_session.add(new_custodian)
    db_session.flush()
    db_session.add(CompanyMembership(company_id=data["company"].id, user_id=new_custodian.id, role_id=role_user.id, status="active"))
    db_session.flush()
    assignment_b = AssetAssignment(
        id=uuid4(),
        company_id=data["company"].id,
        asset_id=data["asset"].id,
        recipient_id=new_custodian.id,
        responsible_department_id=data["dept_it"].id,
        location_id=data["loc_a1"].id,
        effective_date=date.today(),
        status="active",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, data["asset"]),
    )
    data["asset"].custodian_name = new_custodian.email
    db_session.add(assignment_b)
    db_session.commit()

    # 4. Dispatch should detect custodian changed and reject
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset custodian or assignment has changed" in exc_info.value.detail


def test_dispatch_stale_unassigned_asset_now_assigned_detection(db_session):
    data = _setup_service_test_data(db_session, "stale_unassigned")
    # Asset starts in_stock, unassigned
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Move unassigned asset",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    db_session.commit()

    # Asset is assigned to someone before dispatch
    assignment = AssetAssignment(
        id=uuid4(),
        company_id=data["company"].id,
        asset_id=data["asset"].id,
        recipient_id=data["custodian_user"].id,
        responsible_department_id=data["dept_it"].id,
        location_id=data["loc_a1"].id,
        effective_date=date.today(),
        status="active",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, data["asset"]),
    )
    db_session.add(assignment)
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.dispatch_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=AssetTransferDispatch(),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 409
    assert "Asset was unassigned at transfer initiation but now has an active assignment" in exc_info.value.detail


def test_receive_transfer_destination_success(db_session):
    data = _setup_service_test_data(db_session, "receive_dest")

    # Setup approved and dispatched transfer
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            destination_department_id=data["dept_hr"].id,
            destination_cost_center_id=data["cost_center_2"].id,
            reason="Relocation",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    AssetTransferService.dispatch_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferDispatch(), actor=data["admin_actor"])
    db_session.commit()

    # Receive at destination
    received = AssetTransferService.receive_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferReceive(
            receipt_notes="Received safely at branch office",
            received_condition="good",
            is_returned_to_source=False,
        ),
        actor=data["admin_actor"],
    )
    db_session.commit()

    assert received.status == "completed"
    assert received.is_returned_to_source is False
    assert received.received_by_id == data["admin_actor"].user.id
    assert received.received_at is not None

    # Assert asset updated to destination attributes
    refreshed_asset = db_session.scalar(select(Asset).where(Asset.id == data["asset"].id))
    assert refreshed_asset.status == "in_stock"
    assert refreshed_asset.site_id == data["site_b"].id
    assert refreshed_asset.location_id == data["loc_b1"].id
    assert refreshed_asset.responsible_department_id == data["dept_hr"].id
    assert refreshed_asset.cost_center_id == data["cost_center_2"].id
    assert refreshed_asset.custodian_name is None  # Never auto-assigned!

    # Verify no active assignment exists
    active_asg = db_session.scalar(
        select(AssetAssignment).where(
            AssetAssignment.asset_id == data["asset"].id,
            AssetAssignment.status == "active",
        )
    )
    assert active_asg is None


def test_return_to_source_receipt_success(db_session):
    data = _setup_service_test_data(db_session, "return_src")

    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            destination_department_id=data["dept_hr"].id,
            reason="Branch move",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    AssetTransferService.dispatch_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id, payload=AssetTransferDispatch(), actor=data["admin_actor"])
    db_session.commit()

    # Receive as returned to source (e.g. rejected at destination dock)
    returned = AssetTransferService.receive_transfer(
        db=db_session,
        company_id=data["company"].id,
        transfer_id=transfer.id,
        payload=AssetTransferReceive(
            receipt_notes="Rejected at branch dock due to space constraints; returned to HQ",
            received_condition="fair",
            is_returned_to_source=True,
        ),
        actor=data["admin_actor"],
    )
    db_session.commit()

    assert returned.status == "completed"
    assert returned.is_returned_to_source is True

    # Assert asset restored to original source location
    refreshed_asset = db_session.scalar(select(Asset).where(Asset.id == data["asset"].id))
    assert refreshed_asset.status == "in_stock"
    assert refreshed_asset.site_id == data["site_a"].id
    assert refreshed_asset.location_id == data["loc_a1"].id
    assert refreshed_asset.responsible_department_id == data["dept_it"].id
    assert refreshed_asset.cost_center_id == data["cost_center_1"].id
    assert refreshed_asset.custodian_name is None  # Remains unassigned in stock


def test_tenant_isolation_enforcement(db_session):
    data = _setup_service_test_data(db_session, "isolation")

    # 1. Attempt to create transfer referencing foreign asset (from Company B) in Company A
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset_foreign"].id,
                transfer_type="relocation",
                destination_site_id=data["site_a"].id,
                destination_location_id=data["loc_a1"].id,
                reason="Cross-company asset reference",
            ),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 404
    assert "Asset not found in this company" in exc_info.value.detail

    # 2. Attempt to use foreign destination site
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.create_transfer(
            db=db_session,
            company_id=data["company"].id,
            payload=AssetTransferCreate(
                asset_id=data["asset"].id,
                transfer_type="inter_site",
                destination_site_id=data["site_foreign"].id,
                destination_location_id=data["loc_foreign"].id,
                reason="Cross-company destination reference",
            ),
            actor=data["admin_actor"],
        )
    assert exc_info.value.status_code == 404
    assert "Destination site not found in this company" in exc_info.value.detail

    # 3. Foreign actor cannot operate on Company A's transfer
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Legitimate transfer in company A",
        ),
        actor=data["admin_actor"],
    )
    db_session.commit()

    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.submit_transfer(
            db=db_session,
            company_id=data["company"].id,
            transfer_id=transfer.id,
            payload=None,
            actor=data["foreign_actor"],  # User only member of Company B
        )
    assert exc_info.value.status_code == 403


def test_get_transfer_read_only_and_isolation(db_session):
    data = _setup_service_test_data(db_session, "get_read")
    transfer = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="Read test",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Read-only retrieval succeeds without locking
    fetched = AssetTransferService.get_transfer(db=db_session, company_id=data["company"].id, transfer_id=transfer.id)
    assert fetched.id == transfer.id
    assert fetched.transfer_number == transfer.transfer_number

    # Cross-company lookup returns 404
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.get_transfer(db=db_session, company_id=data["company_b"].id, transfer_id=transfer.id)
    assert exc_info.value.status_code == 404

    # Nonexistent ID returns 404
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.get_transfer(db=db_session, company_id=data["company"].id, transfer_id=uuid4())
    assert exc_info.value.status_code == 404


def test_list_transfers_filters_and_validation(db_session):
    data = _setup_service_test_data(db_session, "list_filt")

    # Create transfer 1: inter_site (HQ -> Branch)
    t1 = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="inter_site",
            destination_site_id=data["site_b"].id,
            destination_location_id=data["loc_b1"].id,
            reason="T1 HQ to Branch",
        ),
        actor=data["requester_actor"],
    )
    AssetTransferService.submit_transfer(db=db_session, company_id=data["company"].id, transfer_id=t1.id, payload=None, actor=data["requester_actor"])
    AssetTransferService.approve_transfer(db=db_session, company_id=data["company"].id, transfer_id=t1.id, payload=AssetTransferApprove(), actor=data["approver_actor"])
    AssetTransferService.dispatch_transfer(db=db_session, company_id=data["company"].id, transfer_id=t1.id, payload=AssetTransferDispatch(), actor=data["admin_actor"])
    AssetTransferService.receive_transfer(db=db_session, company_id=data["company"].id, transfer_id=t1.id, payload=AssetTransferReceive(), actor=data["admin_actor"])
    db_session.commit()

    # Now asset is at site_b. Create transfer 2: relocation (Branch L1 -> Branch L2)
    loc_b2 = Location(id=uuid4(), company_id=data["company"].id, site_id=data["site_b"].id, code="BR-L2-filt", name="Branch Floor 2")
    db_session.add(loc_b2)
    db_session.flush()

    t2 = AssetTransferService.create_transfer(
        db=db_session,
        company_id=data["company"].id,
        payload=AssetTransferCreate(
            asset_id=data["asset"].id,
            transfer_type="relocation",
            destination_site_id=data["site_b"].id,
            destination_location_id=loc_b2.id,
            reason="T2 Branch relocation",
        ),
        actor=data["requester_actor"],
    )
    db_session.commit()

    # Test filtering by source_site_id
    hq_sources = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, source_site_id=data["site_a"].id)
    assert len(hq_sources) == 1
    assert hq_sources[0].id == t1.id

    branch_sources = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, source_site_id=data["site_b"].id)
    assert len(branch_sources) == 1
    assert branch_sources[0].id == t2.id

    # Test filtering by destination_site_id
    branch_dests = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, destination_site_id=data["site_b"].id)
    assert len(branch_dests) == 2

    # Test filtering by status
    completed = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, status="completed")
    assert len(completed) == 1
    assert completed[0].id == t1.id

    drafts = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, status="draft")
    assert len(drafts) == 1
    assert drafts[0].id == t2.id

    # Test date range filter
    today = date.today()
    in_range = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, date_from=today, date_to=today)
    assert len(in_range) == 2

    past = AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, date_to=date(2020, 1, 1))
    assert len(past) == 0

    # Test invalid date range raises 422
    with pytest.raises(HTTPException) as exc_info:
        AssetTransferService.list_transfers(db=db_session, company_id=data["company"].id, date_from=date(2026, 12, 1), date_to=date(2026, 1, 1))
    assert exc_info.value.status_code == 422
    assert "date_from cannot be later than date_to" in exc_info.value.detail

    # Test company isolation
    foreign_list = AssetTransferService.list_transfers(db=db_session, company_id=data["company_b"].id)
    assert len(foreign_list) == 0

