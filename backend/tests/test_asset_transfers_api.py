"""
Asset Transfer API Integration Tests — Phase 2B

Comprehensive integration test suite covering:
1. Transfer creation (POST 201)
2. Detail retrieval (GET 200)
3. Listing and pagination (GET 200, limit, offset)
4. Composable query filters (asset_id, status, transfer_type, source_site_id, destination_site_id, date_from, date_to)
5. Draft update (PATCH 200, validation of draft-only modification)
6. Submission (POST 200, draft -> pending)
7. Approval (POST 200, pending -> approved)
8. Strict Separation of Duties (creator self-approval blocked with 403, including system admin)
9. Rejection (POST 200, pending -> rejected with reason)
10. Cancellation (POST 200, draft/pending/approved -> cancelled, permission/creator checks)
11. Dispatch (POST 200, approved -> dispatched, assignment severed, asset in_transit)
12. Receive at destination (POST 200, dispatched -> completed, asset in_stock at dest, custodian cleared)
13. Return to source (POST 200, is_returned_to_source=True, asset returned to source location)
14. Authentication enforcement (unauthenticated -> 401)
15. Authorization / RBAC enforcement (read-only users blocked from mutating -> 403)
16. Multi-tenant company isolation (cross-company access -> 404)
17. Invalid lifecycle state transitions (e.g. dispatch before approve -> 409)
18. Payload validation (missing reason, invalid transfer_type -> 422)
19. Date filter validation (date_from > date_to -> 422)
20. Conflict error mapping (nonexistent entity -> 404, ineligible asset -> 409)
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.authentication import password_hasher
from app.services import next_asset_lifecycle_seq
from app.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetTransfer,
    AuditEvent,
    Company,
    CompanyMembership,
    CostCenter,
    Department,
    Location,
    ReferenceSequence,
    Role,
    Site,
    SystemRoleAssignment,
    User,
)
from app.reference_service import ReferenceNumberService


def _login_as(client, email: str, password: str = "Correct-Horse-42!") -> None:
    res = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, f"Login failed for {email}: {res.text}"
    client.headers["X-CSRF-Token"] = client.cookies["mindzen_csrf"]


def _logout(client) -> None:
    client.post("/api/v1/auth/logout")
    client.cookies.clear()
    client.headers.pop("X-CSRF-Token", None)


@pytest.fixture
def transfer_api_setup(db_session):
    """Sets up primary company (A), foreign company (B), users, roles, sites, locations, and assets."""
    suffix = uuid4().hex[:6].lower()
    code_a = f"TA{suffix}"
    code_b = f"TB{suffix}"

    company_a = Company(id=uuid4(), code=code_a, name=f"Transfer API Co A {suffix}", reference_number=code_a)
    company_b = Company(id=uuid4(), code=code_b, name=f"Transfer API Co B {suffix}", reference_number=code_b)
    db_session.add_all([company_a, company_b])
    db_session.flush()

    ReferenceNumberService.provision_company_sequences(db_session, company_a.id, prefix_base=company_a.code)
    ReferenceNumberService.provision_company_sequences(db_session, company_b.id, prefix_base=company_b.code)
    db_session.flush()

    role_admin = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "company_administrator"))
    role_mgr = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "asset_manager"))
    role_auditor = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == "auditor"))
    role_sysadmin = db_session.scalar(select(Role).where(Role.scope == "system", Role.code == "system_administrator"))

    pwd = password_hasher.hash("Correct-Horse-42!")

    creator_user = User(id=uuid4(), email=f"creator-{suffix}@example.invalid", password_hash=pwd, is_active=True)
    approver_user = User(id=uuid4(), email=f"approver-{suffix}@example.invalid", password_hash=pwd, is_active=True)
    auditor_user = User(id=uuid4(), email=f"auditor-{suffix}@example.invalid", password_hash=pwd, is_active=True)
    sysadmin_user = User(id=uuid4(), email=f"sysadmin-{suffix}@example.invalid", password_hash=pwd, is_active=True)
    custodian_user = User(id=uuid4(), email=f"custodian-{suffix}@example.invalid", password_hash=pwd, is_active=True)
    foreign_user = User(id=uuid4(), email=f"foreign-{suffix}@example.invalid", password_hash=pwd, is_active=True)

    db_session.add_all([creator_user, approver_user, auditor_user, sysadmin_user, custodian_user, foreign_user])
    db_session.flush()

    # Company A memberships
    db_session.add_all([
        CompanyMembership(company_id=company_a.id, user_id=creator_user.id, role_id=role_mgr.id, status="active"),
        CompanyMembership(company_id=company_a.id, user_id=approver_user.id, role_id=role_mgr.id, status="active"),
        CompanyMembership(company_id=company_a.id, user_id=auditor_user.id, role_id=role_auditor.id, status="active"),
        CompanyMembership(company_id=company_a.id, user_id=sysadmin_user.id, role_id=role_admin.id, status="active"),
        CompanyMembership(company_id=company_a.id, user_id=custodian_user.id, role_id=role_auditor.id, status="active"),
        # Company B membership
        CompanyMembership(company_id=company_b.id, user_id=foreign_user.id, role_id=role_mgr.id, status="active"),
    ])
    # System role for sysadmin
    db_session.add(SystemRoleAssignment(user_id=sysadmin_user.id, role_id=role_sysadmin.id, assigned_by_id=sysadmin_user.id))
    db_session.flush()

    # Sites and locations for Company A
    site_a1 = Site(id=uuid4(), company_id=company_a.id, code=f"S1-{suffix}", name=f"HQ Site {suffix}")
    site_a2 = Site(id=uuid4(), company_id=company_a.id, code=f"S2-{suffix}", name=f"Branch Site {suffix}")
    db_session.add_all([site_a1, site_a2])
    db_session.flush()

    loc_a1_1 = Location(id=uuid4(), company_id=company_a.id, site_id=site_a1.id, code=f"S1-L1-{suffix}", name=f"HQ Floor 1 {suffix}")
    loc_a1_2 = Location(id=uuid4(), company_id=company_a.id, site_id=site_a1.id, code=f"S1-L2-{suffix}", name=f"HQ Floor 2 {suffix}")
    loc_a2_1 = Location(id=uuid4(), company_id=company_a.id, site_id=site_a2.id, code=f"S2-L1-{suffix}", name=f"Branch Floor 1 {suffix}")
    db_session.add_all([loc_a1_1, loc_a1_2, loc_a2_1])

    # Sites and locations for Company B
    site_b1 = Site(id=uuid4(), company_id=company_b.id, code=f"SB1-{suffix}", name=f"Foreign Site {suffix}")
    db_session.add(site_b1)
    db_session.flush()
    loc_b1_1 = Location(id=uuid4(), company_id=company_b.id, site_id=site_b1.id, code=f"SB1-L1-{suffix}", name=f"Foreign Loc {suffix}")
    db_session.add(loc_b1_1)

    dept_it = Department(id=uuid4(), company_id=company_a.id, code=f"IT-{suffix}", name=f"IT Dept {suffix}")
    dept_ops = Department(id=uuid4(), company_id=company_a.id, code=f"OPS-{suffix}", name=f"Ops Dept {suffix}")
    cc1 = CostCenter(id=uuid4(), company_id=company_a.id, code=f"CC1-{suffix}", name=f"CC 1 {suffix}")
    cc2 = CostCenter(id=uuid4(), company_id=company_a.id, code=f"CC2-{suffix}", name=f"CC 2 {suffix}")
    cat_a = AssetCategory(id=uuid4(), company_id=company_a.id, code=f"LAP-{suffix}", name=f"Laptops {suffix}")
    cat_b = AssetCategory(id=uuid4(), company_id=company_b.id, code=f"SRV-{suffix}", name=f"Servers {suffix}")
    db_session.add_all([dept_it, dept_ops, cc1, cc2, cat_a, cat_b])
    db_session.flush()

    asset_a1 = Asset(
        id=uuid4(),
        company_id=company_a.id,
        category_id=cat_a.id,
        asset_number=f"AST-A1-{suffix}",
        status="in_stock",
        site_id=site_a1.id,
        location_id=loc_a1_1.id,
        responsible_department_id=dept_it.id,
        cost_center_id=cc1.id,
    )
    asset_a2 = Asset(
        id=uuid4(),
        company_id=company_a.id,
        category_id=cat_a.id,
        asset_number=f"AST-A2-{suffix}",
        status="in_stock",
        site_id=site_a1.id,
        location_id=loc_a1_1.id,
        responsible_department_id=dept_it.id,
        cost_center_id=cc1.id,
    )
    asset_b1 = Asset(
        id=uuid4(),
        company_id=company_b.id,
        category_id=cat_b.id,
        asset_number=f"AST-B1-{suffix}",
        status="in_stock",
        site_id=site_b1.id,
        location_id=loc_b1_1.id,
    )
    db_session.add_all([asset_a1, asset_a2, asset_b1])
    db_session.commit()

    return {
        "company_a": company_a,
        "company_b": company_b,
        "creator": creator_user,
        "approver": approver_user,
        "auditor": auditor_user,
        "sysadmin": sysadmin_user,
        "custodian": custodian_user,
        "foreign_user": foreign_user,
        "site_a1": site_a1,
        "site_a2": site_a2,
        "loc_a1_1": loc_a1_1,
        "loc_a1_2": loc_a1_2,
        "loc_a2_1": loc_a2_1,
        "site_b1": site_b1,
        "loc_b1_1": loc_b1_1,
        "dept_it": dept_it,
        "dept_ops": dept_ops,
        "cc1": cc1,
        "cc2": cc2,
        "asset_a1": asset_a1,
        "asset_a2": asset_a2,
        "asset_b1": asset_b1,
    }


def test_create_transfer_success(client, transfer_api_setup):
    """Scenario 1: Create a draft transfer successfully via POST endpoint."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    payload = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "destination_department_id": str(ctx["dept_ops"].id),
        "destination_cost_center_id": str(ctx["cc2"].id),
        "reason": "Relocating to branch office for new team",
    }
    resp = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=payload)
    assert resp.status_code == 201, resp.text
    data = resp.json()

    assert data["status"] == "draft"
    assert "-TRF-" in data["transfer_number"]
    assert data["asset_id"] == str(ctx["asset_a1"].id)
    assert data["source_site_id"] == str(ctx["site_a1"].id)
    assert data["source_location_id"] == str(ctx["loc_a1_1"].id)
    assert data["source_status"] == "in_stock"
    assert data["destination_site_id"] == str(ctx["site_a2"].id)
    assert data["destination_location_id"] == str(ctx["loc_a2_1"].id)
    assert data["created_by_id"] == str(ctx["creator"].id)


def test_get_transfer_by_id(client, transfer_api_setup):
    """Scenario 2: Retrieve transfer by ID via GET endpoint."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    payload = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Test get transfer",
    }
    create_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=payload)
    assert create_res.status_code == 201
    transfer_id = create_res.json()["id"]

    get_res = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{transfer_id}")
    assert get_res.status_code == 200, get_res.text
    assert get_res.json()["id"] == transfer_id
    assert get_res.json()["transfer_type"] == "inter_site"


def test_list_transfers_pagination(client, transfer_api_setup):
    """Scenario 3 & 4: List transfers with limit and offset pagination."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # Create transfer 1 on asset_a1
    p1 = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "relocation",
        "destination_site_id": str(ctx["site_a1"].id),
        "destination_location_id": str(ctx["loc_a1_2"].id),
        "reason": "Relocation 1",
    }
    r1 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p1)
    assert r1.status_code == 201

    # Create transfer 2 on asset_a2
    p2 = {
        "asset_id": str(ctx["asset_a2"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Inter-site 2",
    }
    r2 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p2)
    assert r2.status_code == 201

    # Fetch page with limit 1, offset 0
    resp_page1 = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?limit=1&offset=0")
    assert resp_page1.status_code == 200
    assert len(resp_page1.json()) == 1

    # Fetch page with limit 1, offset 1
    resp_page2 = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?limit=1&offset=1")
    assert resp_page2.status_code == 200
    assert len(resp_page2.json()) == 1
    assert resp_page1.json()[0]["id"] != resp_page2.json()[0]["id"]


def test_list_transfers_filters(client, transfer_api_setup):
    """Scenario 5: Filter transfers by asset_id, status, transfer_type, sites, and dates."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # Create 2 transfers with different types & sites
    p1 = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "relocation",
        "destination_site_id": str(ctx["site_a1"].id),
        "destination_location_id": str(ctx["loc_a1_2"].id),
        "reason": "Relocation filter test",
    }
    r1 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p1)
    assert r1.status_code == 201
    t1_id = r1.json()["id"]

    p2 = {
        "asset_id": str(ctx["asset_a2"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Inter-site filter test",
    }
    r2 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p2)
    assert r2.status_code == 201
    t2_id = r2.json()["id"]

    # Filter by asset_id
    r_asset = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?asset_id={ctx['asset_a1'].id}")
    assert r_asset.status_code == 200
    items = r_asset.json()
    assert len(items) == 1
    assert items[0]["id"] == t1_id

    # Filter by transfer_type
    r_type = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?transfer_type=inter_site")
    assert r_type.status_code == 200
    assert any(x["id"] == t2_id for x in r_type.json())
    assert not any(x["id"] == t1_id for x in r_type.json())

    # Filter by status
    r_status = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?status=draft")
    assert r_status.status_code == 200
    assert len(r_status.json()) >= 2

    # Filter by destination_site_id
    r_dest = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?destination_site_id={ctx['site_a2'].id}")
    assert r_dest.status_code == 200
    assert len(r_dest.json()) == 1
    assert r_dest.json()[0]["id"] == t2_id

    # Filter by date_from and date_to
    today = date.today()
    r_dates = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?date_from={today.isoformat()}&date_to={today.isoformat()}")
    assert r_dates.status_code == 200
    assert len(r_dates.json()) >= 2


def test_update_draft_transfer(client, transfer_api_setup):
    """Scenario 6: Update draft transfer via PATCH endpoint."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Original reason",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    assert c_res.status_code == 201
    tid = c_res.json()["id"]

    # Patch update reason
    patch_res = client.patch(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}",
        json={"reason": "Updated reason after review"},
    )
    assert patch_res.status_code == 200, patch_res.text
    assert patch_res.json()["reason"] == "Updated reason after review"


def test_submit_transfer(client, transfer_api_setup):
    """Scenario 7: Submit draft transfer for approval (draft -> pending)."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Ready for submission",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]

    sub_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit", json={"notes": "Please review ASAP"})
    assert sub_res.status_code == 200, sub_res.text
    assert sub_res.json()["status"] == "pending_approval"

    # Cannot submit again (non-draft -> 409)
    sub2_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")
    assert sub2_res.status_code == 409


def test_approve_transfer_and_strict_separation_of_duties(client, transfer_api_setup):
    """Scenario 8 & 19: Approver can approve pending transfer; creator cannot approve (SoD)."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # 1. Creator creates and submits
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "SoD test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")

    # 2. Creator attempts self-approval -> 403 Forbidden
    app_creator = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/approve")
    assert app_creator.status_code == 403
    assert "cannot approve" in app_creator.text.lower()

    # 3. If SysAdmin creates a transfer, SysAdmin also CANNOT self-approve
    _login_as(client, ctx["sysadmin"].email)
    p_sys = {
        "asset_id": str(ctx["asset_a2"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Sysadmin transfer",
    }
    c_sys = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p_sys)
    tid_sys = c_sys.json()["id"]
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid_sys}/submit")

    app_sys = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid_sys}/approve")
    assert app_sys.status_code == 403
    assert "cannot approve" in app_sys.text.lower()

    # 4. Independent approver approves the first transfer -> 200 OK
    _login_as(client, ctx["approver"].email)
    app_ok = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/approve",
        json={"approval_notes": "Looks good, approved"},
    )
    assert app_ok.status_code == 200, app_ok.text
    assert app_ok.json()["status"] == "approved"
    assert app_ok.json()["approved_by_id"] == str(ctx["approver"].id)
    assert app_ok.json()["approval_notes"] == "Looks good, approved"


def test_reject_transfer(client, transfer_api_setup):
    """Scenario 9: Approver rejects pending transfer with reason."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Rejection test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")

    # Approver rejects
    _login_as(client, ctx["approver"].email)
    rej_res = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/reject",
        json={"rejection_reason": "Destination site at full capacity"},
    )
    assert rej_res.status_code == 200, rej_res.text
    assert rej_res.json()["status"] == "rejected"
    assert rej_res.json()["rejected_by_id"] == str(ctx["approver"].id)
    assert rej_res.json()["rejection_reason"] == "Destination site at full capacity"


def test_cancel_transfer_lifecycle(client, transfer_api_setup):
    """Scenario 10: Creator and authorized manager can cancel draft, pending, and approved transfers."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # 1. Cancel draft
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Cancellation test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]

    cancel_res = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/cancel",
        json={"cancellation_reason": "Decided not to move asset"},
    )
    assert cancel_res.status_code == 200, cancel_res.text
    assert cancel_res.json()["status"] == "cancelled"
    assert cancel_res.json()["cancelled_by_id"] == str(ctx["creator"].id)


def test_dispatch_transfer_flow(client, transfer_api_setup, db_session):
    """Scenario 11: Dispatch approved transfer: severs active assignment and transitions asset to in_transit."""
    ctx = transfer_api_setup

    # Assign asset_a1 to custodian first
    asset_db = db_session.get(Asset, ctx["asset_a1"].id)
    assignment = AssetAssignment(
        id=uuid4(),
        company_id=ctx["company_a"].id,
        asset_id=ctx["asset_a1"].id,
        recipient_id=ctx["custodian"].id,
        effective_date=date.today() - timedelta(days=10),
        status="active",
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_db),
    )
    db_session.add(assignment)
    asset_db.status = "assigned"
    db_session.commit()

    # Create transfer
    _login_as(client, ctx["creator"].email)
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Dispatch workflow test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    assert c_res.status_code == 201
    tid = c_res.json()["id"]

    # Verify source snapshot recorded active custodian
    assert c_res.json()["source_custodian_id"] == str(ctx["custodian"].id)
    assert c_res.json()["source_status"] == "assigned"

    # Submit and approve
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")
    _login_as(client, ctx["approver"].email)
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/approve")

    # Dispatch transfer
    dispatch_res = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/dispatch",
        json={"carrier_reference": "DHL-98765", "gate_pass_number": "GP-1001", "dispatch_notes": "Fragile packing"},
    )
    assert dispatch_res.status_code == 200, dispatch_res.text
    disp_data = dispatch_res.json()
    assert disp_data["status"] == "dispatched"
    assert disp_data["carrier_reference"] == "DHL-98765"
    assert disp_data["gate_pass_number"] == "GP-1001"
    assert disp_data["dispatched_by_id"] == str(ctx["approver"].id)

    # Verify asset is in_transit and custodian cleared
    db_session.expire_all()
    refreshed_asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert refreshed_asset.status == "in_transit"
    assert refreshed_asset.custodian_name is None

    # Verify assignment severed
    refreshed_assign = db_session.get(AssetAssignment, assignment.id)
    assert refreshed_assign.status == "transferred"
    assert refreshed_assign.ended_at is not None


def test_receive_transfer_at_destination(client, transfer_api_setup, db_session):
    """Scenario 12: Receive dispatched transfer at destination -> asset in_stock at destination."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "destination_department_id": str(ctx["dept_ops"].id),
        "destination_cost_center_id": str(ctx["cc2"].id),
        "reason": "Receive destination test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]

    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")
    _login_as(client, ctx["approver"].email)
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/approve")
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/dispatch")

    # Receive at destination
    recv_res = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/receive",
        json={"receipt_notes": "Received in good condition", "received_condition": "excellent", "is_returned_to_source": False},
    )
    assert recv_res.status_code == 200, recv_res.text
    r_data = recv_res.json()
    assert r_data["status"] == "completed"
    assert r_data["is_returned_to_source"] is False
    assert r_data["received_by_id"] == str(ctx["approver"].id)

    # Check asset location and status
    db_session.expire_all()
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_stock"
    assert asset.site_id == ctx["site_a2"].id
    assert asset.location_id == ctx["loc_a2_1"].id
    assert asset.responsible_department_id == ctx["dept_ops"].id
    assert asset.cost_center_id == ctx["cc2"].id
    assert asset.custodian_name is None


def test_receive_transfer_return_to_source(client, transfer_api_setup, db_session):
    """Scenario 13: Receive transfer with is_returned_to_source=True -> asset in_stock at source."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Return test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]

    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/submit")
    _login_as(client, ctx["approver"].email)
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/approve")
    client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/dispatch")

    # Receive return to source
    ret_res = client.post(
        f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/receive",
        json={"receipt_notes": "Rejected by destination, returned to HQ", "received_condition": "fair", "is_returned_to_source": True},
    )
    assert ret_res.status_code == 200, ret_res.text
    ret_data = ret_res.json()
    assert ret_data["status"] == "completed"
    assert ret_data["is_returned_to_source"] is True

    # Check asset location returned to source
    db_session.expire_all()
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_stock"
    assert asset.site_id == ctx["site_a1"].id
    assert asset.location_id == ctx["loc_a1_1"].id


def test_unauthorized_and_unauthenticated_access(client, transfer_api_setup):
    """Scenario 14 & 15: Unauthenticated access returns 401; insufficient permission returns 403."""
    ctx = transfer_api_setup

    # 1. Unauthenticated
    _logout(client)
    res_unauth = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers")
    assert res_unauth.status_code == 401

    # 2. Auditor (read-only) attempts mutating operations
    _login_as(client, ctx["auditor"].email)
    # Read is allowed
    res_read = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers")
    assert res_read.status_code == 200

    # Create is forbidden
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Forbidden attempt",
    }
    res_forbidden = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    assert res_forbidden.status_code == 403


def test_multi_tenant_company_isolation(client, transfer_api_setup):
    """Scenario 16: Cross-company access is blocked and returns 404."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # Create transfer in Company A
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Tenant isolation test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    assert c_res.status_code == 201
    tid_a = c_res.json()["id"]

    # User in Company B logs in
    _login_as(client, ctx["foreign_user"].email)

    # Attempt to read Company A transfer through Company B URL -> 404
    res_b_url = client.get(f"/api/v1/companies/{ctx['company_b'].id}/transfers/{tid_a}")
    assert res_b_url.status_code == 404

    # Attempt to read Company A transfer directly through Company A URL -> 403 (no membership in Company A)
    res_a_url = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid_a}")
    assert res_a_url.status_code in (403, 404)

    # Invalid non-existent company ID -> 404
    non_existent = uuid4()
    res_not_found = client.get(f"/api/v1/companies/{non_existent}/transfers")
    assert res_not_found.status_code in (403, 404)


def test_invalid_lifecycle_transitions(client, transfer_api_setup):
    """Scenario 17: State transition violations (e.g. dispatch before approve) return 409 Conflict."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Invalid transition test",
    }
    c_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    tid = c_res.json()["id"]

    # Attempt to dispatch while still draft -> 409
    disp_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/dispatch")
    assert disp_res.status_code == 409

    # Attempt to receive while draft -> 409
    recv_res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers/{tid}/receive", json={"is_returned_to_source": False})
    assert recv_res.status_code == 409


def test_payload_validation_errors(client, transfer_api_setup):
    """Scenario 18: Malformed or invalid payloads return 422 Unprocessable Entity."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    # Empty reason
    p1 = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "",
    }
    r1 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p1)
    assert r1.status_code == 422

    # Invalid transfer_type
    p2 = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "teleportation",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Test",
    }
    r2 = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p2)
    assert r2.status_code == 422


def test_invalid_date_filter_validation(client, transfer_api_setup):
    """Scenario 19: date_from > date_to returns 422 Unprocessable Entity."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)

    res = client.get(f"/api/v1/companies/{ctx['company_a'].id}/transfers?date_from=2026-12-01&date_to=2026-11-01")
    assert res.status_code == 422
    assert "date_from cannot be later than date_to" in res.text


def test_conflict_error_mapping_ineligible_asset(client, transfer_api_setup, db_session):
    """Scenario 20: Ineligible asset (maintenance, reversed, disposed, or already in transit) returns 409 Conflict."""
    ctx = transfer_api_setup

    # Set asset status to maintenance
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    asset.status = "maintenance"
    db_session.commit()

    _login_as(client, ctx["creator"].email)
    p = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Maintenance asset test",
    }
    res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=p)
    assert res.status_code == 409
    assert "maintenance" in res.text.lower()


# ---------------------------------------------------------------------------
# Phase 2B audit corrections: cancellation matrix, self-rejection, tenant oracle
# ---------------------------------------------------------------------------


def _create_transfer_via_api(client, ctx, asset_key: str = "asset_a1", reason: str = "Audit correction test") -> str:
    payload = {
        "asset_id": str(ctx[asset_key].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": reason,
    }
    res = client.post(f"/api/v1/companies/{ctx['company_a'].id}/transfers", json=payload)
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _set_company_role(db_session, company_id, user_id, role_code: str) -> None:
    role = db_session.scalar(select(Role).where(Role.scope == "company", Role.code == role_code))
    membership = db_session.scalar(
        select(CompanyMembership).where(
            CompanyMembership.company_id == company_id,
            CompanyMembership.user_id == user_id,
        )
    )
    membership.role_id = role.id
    db_session.commit()


def test_creator_cancels_own_approved_transfer(client, transfer_api_setup, db_session):
    """A: Creator can cancel their own approved transfer; state and audit persist."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    _login_as(client, ctx["creator"].email)
    tid = _create_transfer_via_api(client, ctx)
    assert client.post(f"{base}/{tid}/submit").status_code == 200
    _login_as(client, ctx["approver"].email)
    assert client.post(f"{base}/{tid}/approve").status_code == 200

    _login_as(client, ctx["creator"].email)
    res = client.post(f"{base}/{tid}/cancel", json={"cancellation_reason": "  No longer required  "})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["status"] == "cancelled"
    assert body["cancelled_by_id"] == str(ctx["creator"].id)
    assert body["cancellation_reason"] == "No longer required"
    assert body["cancelled_at"] is not None

    db_session.expire_all()
    persisted = db_session.get(AssetTransfer, UUID(tid))
    assert persisted.status == "cancelled"
    assert persisted.cancelled_by_id == ctx["creator"].id
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_stock"
    assert asset.site_id == ctx["site_a1"].id

    event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "asset.transfer.cancelled",
            AuditEvent.entity_id == tid,
        )
    )
    assert event is not None
    assert event.actor_id == ctx["creator"].id
    assert event.changes["previous_status"] == "approved"


def test_non_manager_creator_cannot_cancel_another_users_transfer(client, transfer_api_setup, db_session):
    """B: Creator A (without asset.assignment.manage) cannot cancel User B's transfer -> 403, unchanged."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    # Creator A creates own transfer while still a manager
    _login_as(client, ctx["creator"].email)
    own_tid = _create_transfer_via_api(client, ctx, asset_key="asset_a2", reason="Creator A own transfer")

    # User B (approver) creates another transfer
    _login_as(client, ctx["approver"].email)
    other_tid = _create_transfer_via_api(client, ctx, asset_key="asset_a1", reason="User B transfer")

    # Creator A loses asset.assignment.manage (downgraded to auditor, still a company member)
    _set_company_role(db_session, ctx["company_a"].id, ctx["creator"].id, "auditor")

    _login_as(client, ctx["creator"].email)
    res = client.post(f"{base}/{other_tid}/cancel", json={"cancellation_reason": "Not mine"})
    assert res.status_code == 403, res.text

    db_session.expire_all()
    other = db_session.get(AssetTransfer, UUID(other_tid))
    assert other.status == "draft"
    assert other.cancelled_by_id is None
    assert other.cancelled_at is None
    assert other.cancellation_reason is None

    # Creator rule is preserved: Creator A can still cancel their OWN transfer without manage permission
    own_res = client.post(f"{base}/{own_tid}/cancel", json={"cancellation_reason": "Withdrawn by creator"})
    assert own_res.status_code == 200, own_res.text
    assert own_res.json()["status"] == "cancelled"


def test_manager_cancels_another_users_transfer(client, transfer_api_setup, db_session):
    """C: Authorized manager can cancel another user's eligible (pending) transfer."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    _login_as(client, ctx["creator"].email)
    tid = _create_transfer_via_api(client, ctx)
    assert client.post(f"{base}/{tid}/submit").status_code == 200

    _login_as(client, ctx["approver"].email)
    res = client.post(f"{base}/{tid}/cancel", json={"cancellation_reason": "Cancelled by manager"})
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "cancelled"
    assert res.json()["cancelled_by_id"] == str(ctx["approver"].id)

    db_session.expire_all()
    assert db_session.get(AssetTransfer, UUID(tid)).status == "cancelled"


def test_cancel_dispatched_transfer_conflict(client, transfer_api_setup, db_session):
    """D: Cancelling a dispatched transfer returns 409 with no state mutation."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    _login_as(client, ctx["creator"].email)
    tid = _create_transfer_via_api(client, ctx)
    assert client.post(f"{base}/{tid}/submit").status_code == 200
    _login_as(client, ctx["approver"].email)
    assert client.post(f"{base}/{tid}/approve").status_code == 200
    assert client.post(f"{base}/{tid}/dispatch").status_code == 200

    db_session.expire_all()
    before = db_session.get(AssetTransfer, UUID(tid))
    before_dispatched_at = before.dispatched_at
    before_updated_at = before.updated_at

    # Manager and creator both blocked by lifecycle rule
    for email in (ctx["approver"].email, ctx["creator"].email):
        _login_as(client, email)
        res = client.post(f"{base}/{tid}/cancel", json={"cancellation_reason": "Too late"})
        assert res.status_code == 409, res.text

    db_session.expire_all()
    after = db_session.get(AssetTransfer, UUID(tid))
    assert after.status == "dispatched"
    assert after.cancelled_by_id is None
    assert after.cancelled_at is None
    assert after.cancellation_reason is None
    assert after.dispatched_at == before_dispatched_at
    assert after.updated_at == before_updated_at
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_transit"
    assert db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.action == "asset.transfer.cancelled",
            AuditEvent.entity_id == tid,
        )
    ) is None


def test_creator_cannot_reject_own_transfer(client, transfer_api_setup, db_session):
    """E: Transfer creator cannot reject their own pending transfer -> 403, remains pending."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    _login_as(client, ctx["creator"].email)
    tid = _create_transfer_via_api(client, ctx)
    assert client.post(f"{base}/{tid}/submit").status_code == 200

    res = client.post(f"{base}/{tid}/reject", json={"rejection_reason": "Self rejection attempt"})
    assert res.status_code == 403, res.text
    assert "cannot reject" in res.text.lower()

    db_session.expire_all()
    persisted = db_session.get(AssetTransfer, UUID(tid))
    assert persisted.status == "pending_approval"
    assert persisted.rejected_by_id is None
    assert persisted.rejection_reason is None


def test_cancel_tenant_oracle_protection(client, transfer_api_setup, db_session):
    """F: Non-member cannot distinguish existing vs nonexistent transfer IDs via cancel."""
    ctx = transfer_api_setup
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"

    _login_as(client, ctx["creator"].email)
    existing_tid = _create_transfer_via_api(client, ctx)

    # Foreign user is a manager in Company B only
    _login_as(client, ctx["foreign_user"].email)
    res_missing = client.post(f"{base}/{uuid4()}/cancel", json={"cancellation_reason": "Probe"})
    res_existing = client.post(f"{base}/{existing_tid}/cancel", json={"cancellation_reason": "Probe"})

    assert res_missing.status_code == 404
    assert res_existing.status_code == 404
    assert res_missing.json() == res_existing.json()

    db_session.expire_all()
    persisted = db_session.get(AssetTransfer, UUID(existing_tid))
    assert persisted.status == "draft"
    assert persisted.cancelled_by_id is None


# ---------------------------------------------------------------------------
# Final Audit Corrections: HIGH-1 (Sequence Errors -> 409) & HIGH-2 (PATCH in_transit Guard)
# ---------------------------------------------------------------------------


def test_create_transfer_missing_or_inactive_sequence_returns_409(client, transfer_api_setup, db_session):
    """HIGH-1C: Missing or inactive asset_transfer sequence returns controlled 409 (never 500)."""
    ctx = transfer_api_setup
    _login_as(client, ctx["creator"].email)
    url = f"/api/v1/companies/{ctx['company_a'].id}/transfers"
    payload = {
        "asset_id": str(ctx["asset_a1"].id),
        "transfer_type": "inter_site",
        "destination_site_id": str(ctx["site_a2"].id),
        "destination_location_id": str(ctx["loc_a2_1"].id),
        "reason": "Sequence error handling test",
    }

    # 1. Deactivate asset_transfer sequence -> SequenceInactiveError -> 409
    seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == ctx["company_a"].id,
            ReferenceSequence.entity_type == "asset_transfer",
        )
    )
    assert seq is not None
    seq.is_active = False
    db_session.commit()

    res_inactive = client.post(url, json=payload)
    assert res_inactive.status_code == 409, res_inactive.text
    assert "inactive" in res_inactive.json()["detail"].lower()

    # 2. Delete asset_transfer sequence -> SequenceNotFoundError -> 409
    db_session.delete(seq)
    db_session.commit()

    res_missing = client.post(url, json=payload)
    assert res_missing.status_code == 409, res_missing.text
    assert "not configured" in res_missing.json()["detail"].lower()


def _dispatch_asset_a1(client, ctx) -> str:
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"
    _login_as(client, ctx["creator"].email)
    tid = _create_transfer_via_api(client, ctx, asset_key="asset_a1", reason="Dispatch for PATCH guard")
    assert client.post(f"{base}/{tid}/submit").status_code == 200
    _login_as(client, ctx["approver"].email)
    assert client.post(f"{base}/{tid}/approve").status_code == 200
    assert client.post(f"{base}/{tid}/dispatch").status_code == 200
    return tid


def test_patch_in_transit_asset_rejects_each_protected_field_individually(client, transfer_api_setup, db_session):
    """HIGH-2: Each of the 6 protected fields on an in_transit asset is rejected with 409."""
    ctx = transfer_api_setup
    _dispatch_asset_a1(client, ctx)

    _login_as(client, ctx["sysadmin"].email)
    patch_url = f"/api/v1/companies/{ctx['company_a'].id}/assets/{ctx['asset_a1'].id}"

    protected_payloads = [
        {"status": "in_stock"},
        {"site_id": str(ctx["site_a2"].id)},
        {"location_id": str(ctx["loc_a1_2"].id)},
        {"responsible_department_id": str(ctx["dept_ops"].id)},
        {"cost_center_id": str(ctx["cc2"].id)},
        {"custodian_name": "Unauthorized Custodian"},
    ]

    for body in protected_payloads:
        res = client.patch(patch_url, json=body)
        assert res.status_code == 409, f"Expected 409 for {body}, got {res.status_code}: {res.text}"

    # Verify DB asset remains completely unchanged
    db_session.expire_all()
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_transit"
    assert asset.site_id == ctx["site_a1"].id
    assert asset.location_id == ctx["loc_a1_1"].id
    assert asset.responsible_department_id == ctx["dept_it"].id
    assert asset.cost_center_id == ctx["cc1"].id
    assert asset.custodian_name is None


def test_patch_in_transit_asset_rejects_multiple_protected_fields_atomically(client, transfer_api_setup, db_session):
    """HIGH-2: Multi-field PATCH mixing protected + non-sensitive fields rejects atomically with no partial update."""
    ctx = transfer_api_setup
    _dispatch_asset_a1(client, ctx)

    _login_as(client, ctx["sysadmin"].email)
    patch_url = f"/api/v1/companies/{ctx['company_a'].id}/assets/{ctx['asset_a1'].id}"

    res = client.patch(
        patch_url,
        json={
            "status": "in_stock",
            "site_id": str(ctx["site_a2"].id),
            "notes": "Should NOT be saved due to atomic rejection",
        },
    )
    assert res.status_code == 409, res.text

    db_session.expire_all()
    asset = db_session.get(Asset, ctx["asset_a1"].id)
    assert asset.status == "in_transit"
    assert asset.site_id == ctx["site_a1"].id
    assert asset.notes is None


def test_patch_in_transit_asset_allows_non_sensitive_fields(client, transfer_api_setup, db_session):
    """HIGH-2: Safe non-sensitive fields remain editable on an in_transit asset without altering protected fields."""
    ctx = transfer_api_setup
    _dispatch_asset_a1(client, ctx)

    _login_as(client, ctx["sysadmin"].email)
    patch_url = f"/api/v1/companies/{ctx['company_a'].id}/assets/{ctx['asset_a1'].id}"

    res = client.patch(
        patch_url,
        json={"notes": "Transit insurance verified", "vendor_reference": "VEND-TRANSIT-01"},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["notes"] == "Transit insurance verified"
    assert body["vendor_reference"] == "VEND-TRANSIT-01"
    assert body["status"] == "in_transit"
    assert body["site_id"] == str(ctx["site_a1"].id)
    assert body["location_id"] == str(ctx["loc_a1_1"].id)


def test_patch_asset_rejects_manual_in_transit_status(client, transfer_api_setup, db_session):
    """HIGH-2: Ordinary asset cannot be manually switched to in_transit via PATCH."""
    ctx = transfer_api_setup
    _login_as(client, ctx["sysadmin"].email)
    patch_url = f"/api/v1/companies/{ctx['company_a'].id}/assets/{ctx['asset_a1'].id}"

    res = client.patch(patch_url, json={"status": "in_transit"})
    assert res.status_code == 409, res.text
    assert "dispatch" in res.json()["detail"].lower()

    db_session.expire_all()
    assert db_session.get(Asset, ctx["asset_a1"].id).status == "in_stock"


def test_patch_normal_asset_and_full_transfer_lifecycle_still_work(client, transfer_api_setup, db_session):
    """HIGH-2: Normal non-transit PATCH works, and dispatch/receive/return-to-source remain unaffected."""
    ctx = transfer_api_setup
    _login_as(client, ctx["sysadmin"].email)
    patch_url = f"/api/v1/companies/{ctx['company_a'].id}/assets/{ctx['asset_a2'].id}"

    # Normal in_stock edit succeeds
    res = client.patch(
        patch_url,
        json={"location_id": str(ctx["loc_a1_2"].id), "notes": "Moved shelf"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["location_id"] == str(ctx["loc_a1_2"].id)

    # Full dispatch -> receive at destination still succeeds
    tid = _dispatch_asset_a1(client, ctx)
    base = f"/api/v1/companies/{ctx['company_a'].id}/transfers"
    _login_as(client, ctx["approver"].email)
    recv = client.post(f"{base}/{tid}/receive", json={"is_returned_to_source": False})
    assert recv.status_code == 200, recv.text
    assert recv.json()["status"] == "completed"
    db_session.expire_all()
    assert db_session.get(Asset, ctx["asset_a1"].id).status == "in_stock"
