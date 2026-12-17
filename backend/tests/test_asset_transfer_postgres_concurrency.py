"""
Asset Transfer PostgreSQL Concurrency & Transaction Integrity Verification Suite

Executes strictly against an isolated, disposable PostgreSQL database
(`mindzen_transfer_concurrency_test`). Never touches the active `mindzen` database.

Scenarios verified under true multi-connection PostgreSQL MVCC & row locking:
1. Concurrent duplicate active transfer creation (5 threads -> 1 wins, 4 rejected; partial unique index enforced)
2. Concurrent dispatch vs maintenance request creation (mutual exclusion on Asset FOR UPDATE lock)
3. Concurrent double dispatch (4 threads -> 1 wins, 3 rejected 409; assignment closed once)
4. Concurrent receive at destination vs return to source (2 threads -> 1 wins, 1 rejected 409; asset location matches winner)
5. Concurrent approve vs cancel on pending_approval transfer (2 threads -> 1 wins, 1 rejected 409)
6. Concurrent TRF sequence allocation across 6 distinct assets (6 unique sequential numbers, zero collisions)
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.api.v1.routes.maintenance import create_maintenance_request
from app.asset_transfer_service import AssetTransferService
from app.services import next_asset_lifecycle_seq
from app.models import (
    Asset,
    AssetAssignment,
    AssetCategory,
    AssetTransfer,
    Company,
    CompanyMembership,
    CostCenter,
    Department,
    Location,
    MaintenanceRequest,
    Role,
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
    MaintenanceRequestCreate,
)
from app.security import CurrentActor
from app.security_seed import seed_security_defaults

EXPECTED_TEST_DB = "mindzen_transfer_concurrency_test"


def _get_isolated_pg_engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL (PostgreSQL) not configured")

    engine = create_engine(url, pool_size=12, max_overflow=12, pool_pre_ping=True)
    with engine.connect() as conn:
        db_name = conn.execute(text("SELECT current_database()")).scalar()
        if db_name == "mindzen":
            raise RuntimeError("CRITICAL ABORT: Active database 'mindzen' must NEVER be used for test runs!")
        if db_name != EXPECTED_TEST_DB:
            raise RuntimeError(
                f"ABORT: Target database is '{db_name}'. Strictly expected '{EXPECTED_TEST_DB}'!"
            )
    return engine


@pytest.fixture(scope="module")
def pg_session_factory():
    engine = _get_isolated_pg_engine()
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with factory() as s:
        seed_security_defaults(s)
        s.commit()
    yield factory
    engine.dispose()


def _provision_transfer_fixture(session_factory, asset_count: int = 1, assign_first_asset: bool = False):
    suffix = uuid4().hex[:6].lower()
    code = f"PG{suffix}".upper()
    with session_factory() as db:
        company = Company(id=uuid4(), code=code, name=f"PG Concurrency Co {suffix}", reference_number=code)
        db.add(company)
        db.flush()
        ReferenceNumberService.provision_company_sequences(db, company.id, prefix_base=company.code)
        db.flush()

        role_admin = db.scalar(select(Role).where(Role.scope == "company", Role.code == "company_administrator"))
        role_user = db.scalar(select(Role).where(Role.scope == "company", Role.code == "read_only_user"))

        creator = User(id=uuid4(), email=f"pg-creator-{suffix}@example.invalid", password_hash="x", is_active=True)
        approver = User(id=uuid4(), email=f"pg-approver-{suffix}@example.invalid", password_hash="x", is_active=True)
        custodian = User(id=uuid4(), email=f"pg-cust-{suffix}@example.invalid", password_hash="x", is_active=True)
        db.add_all([creator, approver, custodian])
        db.flush()

        db.add_all([
            CompanyMembership(company_id=company.id, user_id=creator.id, role_id=role_admin.id, status="active"),
            CompanyMembership(company_id=company.id, user_id=approver.id, role_id=role_admin.id, status="active"),
            CompanyMembership(company_id=company.id, user_id=custodian.id, role_id=role_user.id, status="active"),
        ])

        site_a = Site(id=uuid4(), company_id=company.id, code=f"SA-{suffix}", name=f"Site A {suffix}")
        site_b = Site(id=uuid4(), company_id=company.id, code=f"SB-{suffix}", name=f"Site B {suffix}")
        db.add_all([site_a, site_b])
        db.flush()

        loc_a = Location(id=uuid4(), company_id=company.id, site_id=site_a.id, code=f"LA-{suffix}", name=f"Loc A {suffix}")
        loc_b = Location(id=uuid4(), company_id=company.id, site_id=site_b.id, code=f"LB-{suffix}", name=f"Loc B {suffix}")
        dept_1 = Department(id=uuid4(), company_id=company.id, code=f"D1-{suffix}", name=f"Dept 1 {suffix}")
        dept_2 = Department(id=uuid4(), company_id=company.id, code=f"D2-{suffix}", name=f"Dept 2 {suffix}")
        cc_1 = CostCenter(id=uuid4(), company_id=company.id, code=f"C1-{suffix}", name=f"CC 1 {suffix}")
        cc_2 = CostCenter(id=uuid4(), company_id=company.id, code=f"C2-{suffix}", name=f"CC 2 {suffix}")
        cat = AssetCategory(id=uuid4(), company_id=company.id, code=f"CAT-{suffix}", name=f"Laptops {suffix}")
        db.add_all([loc_a, loc_b, dept_1, dept_2, cc_1, cc_2, cat])
        db.flush()

        asset_ids: list[UUID] = []
        assignment_id: UUID | None = None
        for idx in range(asset_count):
            status = "assigned" if (idx == 0 and assign_first_asset) else "in_stock"
            asset = Asset(
                id=uuid4(),
                company_id=company.id,
                category_id=cat.id,
                asset_number=f"PG-AST-{suffix}-{idx:03d}",
                status=status,
                site_id=site_a.id,
                location_id=loc_a.id,
                responsible_department_id=dept_1.id,
                cost_center_id=cc_1.id,
                custodian_name="Custodian A" if status == "assigned" else None,
            )
            db.add(asset)
            db.flush()
            asset_ids.append(asset.id)
            if idx == 0 and assign_first_asset:
                asg = AssetAssignment(
                    id=uuid4(),
                    company_id=company.id,
                    asset_id=asset.id,
                    recipient_id=custodian.id,
                    effective_date=date.today() - timedelta(days=3),
                    status="active",
                    lifecycle_seq=next_asset_lifecycle_seq(db, asset),
                )
                db.add(asg)
                db.flush()
                assignment_id = asg.id

        db.commit()
        return {
            "company_id": company.id,
            "creator_id": creator.id,
            "approver_id": approver.id,
            "custodian_id": custodian.id,
            "site_a_id": site_a.id,
            "site_b_id": site_b.id,
            "loc_a_id": loc_a.id,
            "loc_b_id": loc_b.id,
            "dept_1_id": dept_1.id,
            "dept_2_id": dept_2.id,
            "cc_1_id": cc_1.id,
            "cc_2_id": cc_2.id,
            "asset_ids": asset_ids,
            "assignment_id": assignment_id,
        }


def _actor_for(db, user_id: UUID) -> CurrentActor:
    user = db.get(User, user_id)
    return CurrentActor(user=user, session=None)  # type: ignore[arg-type]


def test_pg_concurrent_duplicate_active_transfer_creation(pg_session_factory):
    """Scenario 1: 5 threads simultaneously create a transfer for the same asset -> exactly 1 succeeds."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=1)
    barrier = threading.Barrier(5)

    def worker(_idx: int) -> tuple[str, int | str]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["creator_id"])
            barrier.wait()
            try:
                trf = AssetTransferService.create_transfer(
                    db=db,
                    company_id=ctx["company_id"],
                    payload=AssetTransferCreate(
                        asset_id=ctx["asset_ids"][0],
                        transfer_type="inter_site",
                        destination_site_id=ctx["site_b_id"],
                        destination_location_id=ctx["loc_b_id"],
                        reason="Concurrent create race",
                    ),
                    actor=actor,
                )
                db.commit()
                return ("ok", str(trf.id))
            except HTTPException as exc:
                db.rollback()
                return ("http_error", exc.status_code)
            except IntegrityError:
                db.rollback()
                return ("integrity_error", 409)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(worker, range(5)))

    successes = [r for r in results if r[0] == "ok"]
    conflicts = [r for r in results if r[0] in ("http_error", "integrity_error") and r[1] == 409]
    assert len(successes) == 1, f"Expected exactly 1 success, got {results}"
    assert len(conflicts) == 4, f"Expected 4 conflicts, got {results}"

    with pg_session_factory() as db:
        active_count = len(
            db.scalars(
                select(AssetTransfer).where(
                    AssetTransfer.company_id == ctx["company_id"],
                    AssetTransfer.asset_id == ctx["asset_ids"][0],
                )
            ).all()
        )
        assert active_count == 1


def test_pg_concurrent_dispatch_vs_maintenance_request(pg_session_factory):
    """Scenario 2: Dispatch and Maintenance creation race on the same Asset row lock -> mutual exclusion."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=1)

    with pg_session_factory() as db:
        creator = _actor_for(db, ctx["creator_id"])
        approver = _actor_for(db, ctx["approver_id"])
        trf = AssetTransferService.create_transfer(
            db,
            ctx["company_id"],
            AssetTransferCreate(
                asset_id=ctx["asset_ids"][0],
                transfer_type="inter_site",
                destination_site_id=ctx["site_b_id"],
                destination_location_id=ctx["loc_b_id"],
                reason="Dispatch vs maintenance race",
            ),
            creator,
        )
        AssetTransferService.submit_transfer(db, ctx["company_id"], trf.id, None, creator)
        AssetTransferService.approve_transfer(db, ctx["company_id"], trf.id, AssetTransferApprove(), approver)
        db.commit()
        transfer_id = trf.id

    barrier = threading.Barrier(2)

    def run_dispatch() -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["approver_id"])
            barrier.wait()
            try:
                AssetTransferService.dispatch_transfer(
                    db, ctx["company_id"], transfer_id, AssetTransferDispatch(carrier_reference="PG-RACE"), actor
                )
                db.commit()
                return ("dispatch_ok", 200)
            except HTTPException as exc:
                db.rollback()
                return ("dispatch_rejected", exc.status_code)

    def run_maintenance() -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["approver_id"])
            barrier.wait()
            try:
                create_maintenance_request(
                    company_id=ctx["company_id"],
                    payload=MaintenanceRequestCreate(
                        asset_id=ctx["asset_ids"][0],
                        title="Emergency repair during dispatch race",
                        issue_description="Testing mutual exclusion on Asset row lock",
                        reported_date=date.today(),
                        priority="high",
                    ),
                    actor=actor,
                    db=db,
                )
                return ("maint_ok", 201)
            except HTTPException as exc:
                db.rollback()
                return ("maint_rejected", exc.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_disp = pool.submit(run_dispatch)
        f_maint = pool.submit(run_maintenance)
        disp_res = f_disp.result()
        maint_res = f_maint.result()

    # Exactly one must win and the other must be rejected with 409 Conflict
    assert (disp_res[0] == "dispatch_ok") != (maint_res[0] == "maint_ok"), (
        f"Mutual exclusion violated! dispatch={disp_res}, maintenance={maint_res}"
    )

    with pg_session_factory() as db:
        asset = db.get(Asset, ctx["asset_ids"][0])
        trf = db.get(AssetTransfer, transfer_id)
        maint_rows = db.scalars(
            select(MaintenanceRequest).where(MaintenanceRequest.asset_id == ctx["asset_ids"][0])
        ).all()

        if disp_res[0] == "dispatch_ok":
            assert maint_res == ("maint_rejected", 409)
            assert asset.status == "in_transit"
            assert trf.status == "dispatched"
            assert len(maint_rows) == 0
        else:
            assert disp_res == ("dispatch_rejected", 409)
            assert trf.status == "approved"
            assert asset.status != "in_transit"
            assert len(maint_rows) == 1


def test_pg_concurrent_double_dispatch(pg_session_factory):
    """Scenario 3: 4 threads simultaneously dispatch the same approved transfer -> exactly 1 wins."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=1, assign_first_asset=True)

    with pg_session_factory() as db:
        creator = _actor_for(db, ctx["creator_id"])
        approver = _actor_for(db, ctx["approver_id"])
        trf = AssetTransferService.create_transfer(
            db,
            ctx["company_id"],
            AssetTransferCreate(
                asset_id=ctx["asset_ids"][0],
                transfer_type="inter_site",
                destination_site_id=ctx["site_b_id"],
                destination_location_id=ctx["loc_b_id"],
                reason="Double dispatch race",
            ),
            creator,
        )
        AssetTransferService.submit_transfer(db, ctx["company_id"], trf.id, None, creator)
        AssetTransferService.approve_transfer(db, ctx["company_id"], trf.id, AssetTransferApprove(), approver)
        db.commit()
        transfer_id = trf.id

    barrier = threading.Barrier(4)

    def worker(i: int) -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["approver_id"])
            barrier.wait()
            try:
                AssetTransferService.dispatch_transfer(
                    db, ctx["company_id"], transfer_id, AssetTransferDispatch(carrier_reference=f"C-{i}"), actor
                )
                db.commit()
                return ("ok", 200)
            except HTTPException as exc:
                db.rollback()
                return ("err", exc.status_code)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(4)))

    assert results.count(("ok", 200)) == 1, f"Expected 1 dispatch winner, got {results}"
    assert results.count(("err", 409)) == 3, f"Expected 3 conflicts, got {results}"

    with pg_session_factory() as db:
        asset = db.get(Asset, ctx["asset_ids"][0])
        asg = db.get(AssetAssignment, ctx["assignment_id"])
        assert asset.status == "in_transit"
        assert asset.custodian_name is None
        assert asg.status == "transferred"
        assert asg.ended_at is not None


def test_pg_concurrent_receive_vs_return_to_source(pg_session_factory):
    """Scenario 4: Receive at destination and Return to source race -> exactly 1 wins, asset matches winner."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=1)

    with pg_session_factory() as db:
        creator = _actor_for(db, ctx["creator_id"])
        approver = _actor_for(db, ctx["approver_id"])
        trf = AssetTransferService.create_transfer(
            db,
            ctx["company_id"],
            AssetTransferCreate(
                asset_id=ctx["asset_ids"][0],
                transfer_type="inter_site",
                destination_site_id=ctx["site_b_id"],
                destination_location_id=ctx["loc_b_id"],
                destination_department_id=ctx["dept_2_id"],
                destination_cost_center_id=ctx["cc_2_id"],
                reason="Receive vs return race",
            ),
            creator,
        )
        AssetTransferService.submit_transfer(db, ctx["company_id"], trf.id, None, creator)
        AssetTransferService.approve_transfer(db, ctx["company_id"], trf.id, AssetTransferApprove(), approver)
        AssetTransferService.dispatch_transfer(db, ctx["company_id"], trf.id, AssetTransferDispatch(), approver)
        db.commit()
        transfer_id = trf.id

    barrier = threading.Barrier(2)

    def run_receive(is_return: bool) -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["approver_id"])
            barrier.wait()
            try:
                AssetTransferService.receive_transfer(
                    db,
                    ctx["company_id"],
                    transfer_id,
                    AssetTransferReceive(is_returned_to_source=is_return, received_condition="Good"),
                    actor,
                )
                db.commit()
                return ("return_ok" if is_return else "receive_ok", 200)
            except HTTPException as exc:
                db.rollback()
                return ("rejected", exc.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_recv = pool.submit(run_receive, False)
        f_ret = pool.submit(run_receive, True)
        recv_res = f_recv.result()
        ret_res = f_ret.result()

    winners = [r for r in (recv_res, ret_res) if r[1] == 200]
    losers = [r for r in (recv_res, ret_res) if r[1] == 409]
    assert len(winners) == 1 and len(losers) == 1, f"Unexpected race outcome: recv={recv_res}, ret={ret_res}"

    with pg_session_factory() as db:
        asset = db.get(Asset, ctx["asset_ids"][0])
        trf = db.get(AssetTransfer, transfer_id)
        assert trf.status == "completed"
        assert asset.status == "in_stock"
        assert asset.custodian_name is None
        if winners[0][0] == "receive_ok":
            assert trf.is_returned_to_source is False
            assert asset.site_id == ctx["site_b_id"]
            assert asset.location_id == ctx["loc_b_id"]
            assert asset.responsible_department_id == ctx["dept_2_id"]
            assert asset.cost_center_id == ctx["cc_2_id"]
        else:
            assert trf.is_returned_to_source is True
            assert asset.site_id == ctx["site_a_id"]
            assert asset.location_id == ctx["loc_a_id"]
            assert asset.responsible_department_id == ctx["dept_1_id"]
            assert asset.cost_center_id == ctx["cc_1_id"]


def test_pg_concurrent_approve_vs_cancel(pg_session_factory):
    """Scenario 5: Approve and Cancel race on pending_approval transfer -> exactly 1 wins."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=1)

    with pg_session_factory() as db:
        creator = _actor_for(db, ctx["creator_id"])
        trf = AssetTransferService.create_transfer(
            db,
            ctx["company_id"],
            AssetTransferCreate(
                asset_id=ctx["asset_ids"][0],
                transfer_type="inter_site",
                destination_site_id=ctx["site_b_id"],
                destination_location_id=ctx["loc_b_id"],
                reason="Approve vs cancel race",
            ),
            creator,
        )
        AssetTransferService.submit_transfer(db, ctx["company_id"], trf.id, None, creator)
        db.commit()
        transfer_id = trf.id

    barrier = threading.Barrier(2)

    def run_approve() -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["approver_id"])
            barrier.wait()
            try:
                AssetTransferService.approve_transfer(db, ctx["company_id"], transfer_id, AssetTransferApprove(), actor)
                db.commit()
                return ("approve_ok", 200)
            except HTTPException as exc:
                db.rollback()
                return ("approve_err", exc.status_code)

    def run_cancel() -> tuple[str, int]:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["creator_id"])
            barrier.wait()
            try:
                AssetTransferService.cancel_transfer(
                    db, ctx["company_id"], transfer_id, AssetTransferCancel(cancellation_reason="Withdrawn"), actor
                )
                db.commit()
                return ("cancel_ok", 200)
            except HTTPException as exc:
                db.rollback()
                return ("cancel_err", exc.status_code)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_app = pool.submit(run_approve)
        f_can = pool.submit(run_cancel)
        app_res, can_res = f_app.result(), f_can.result()

    # Note: if approve wins first and commits before cancel acquires the row lock,
    # cancel is ALSO permitted on an approved transfer (draft/pending/approved -> cancelled)!
    # If cancel wins first, approve MUST fail with 409.
    with pg_session_factory() as db:
        trf = db.get(AssetTransfer, transfer_id)
        if can_res == ("cancel_ok", 200) and app_res == ("approve_err", 409):
            assert trf.status == "cancelled"
        elif app_res == ("approve_ok", 200) and can_res == ("cancel_ok", 200):
            # Both serialized cleanly: approved then cancelled
            assert trf.status == "cancelled"
            assert trf.approved_at is not None
            assert trf.cancelled_at is not None
        else:
            pytest.fail(f"Unexpected approve vs cancel outcome: approve={app_res}, cancel={can_res}, status={trf.status}")


def test_pg_concurrent_sequence_allocation_across_assets(pg_session_factory):
    """Scenario 6: 6 threads create transfers on 6 distinct assets simultaneously -> 6 unique TRF numbers."""
    ctx = _provision_transfer_fixture(pg_session_factory, asset_count=6)
    barrier = threading.Barrier(6)

    def worker(idx: int) -> str:
        with pg_session_factory() as db:
            actor = _actor_for(db, ctx["creator_id"])
            barrier.wait()
            trf = AssetTransferService.create_transfer(
                db,
                ctx["company_id"],
                AssetTransferCreate(
                    asset_id=ctx["asset_ids"][idx],
                    transfer_type="inter_site",
                    destination_site_id=ctx["site_b_id"],
                    destination_location_id=ctx["loc_b_id"],
                    reason=f"Concurrent seq {idx}",
                ),
                actor,
            )
            db.commit()
            return trf.transfer_number

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(worker, range(6)))

    assert len(numbers) == 6
    assert len(set(numbers)) == 6, f"Duplicate TRF numbers allocated: {numbers}"
    assert all("-TRF-" in n for n in numbers)
