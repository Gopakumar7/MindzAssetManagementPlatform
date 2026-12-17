import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import (
    Asset,
    AssetCategory,
    Company,
    CompanyMembership,
    MaintenanceChecklistItem,
    MaintenanceRequest,
    PreventiveMaintenancePlan,
    PreventiveMaintenanceSchedule,
    PreventivePlanAsset,
    PreventivePlanChecklist,
    Role,
    User,
)
from app.preventive_maintenance_service import PreventiveMaintenanceService
from app.services import next_asset_lifecycle_seq
from app.scheduler import evaluate_scheduled_alerts
from app.schemas import AssetCreate, CompanyCreate
from app.security_seed import seed_security_defaults
from app.services import create_asset, create_company


def get_pg_engine():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL not set")

    engine = create_engine(url, pool_pre_ping=True)
    with engine.connect() as conn:
        db_name = conn.execute(text("SELECT current_database()")).scalar()
        if db_name != "mindzen_pm_concurrency_test":
            raise RuntimeError(
                f"ABORT: Target database is '{db_name}'. Strictly expected 'mindzen_pm_concurrency_test'!"
            )
        if db_name == "mindzen":
            raise RuntimeError("CRITICAL ABORT: Active database 'mindzen' must NEVER be used for test runs!")
    return engine


def setup_company_with_plan(session, code_prefix: str):
    seed_security_defaults(session)
    comp_code = f"{code_prefix[:8]}_{uuid4().hex[:6]}".upper()
    company = create_company(
        session,
        CompanyCreate(code=comp_code, name=f"PM Test {comp_code}", number_prefix=comp_code[:8]),
    )
    category = session.query(AssetCategory).filter_by(company_id=company.id, code="LAPTOP").one()
    asset = create_asset(
        session,
        company.id,
        AssetCreate(category_id=category.id, serial_number=f"SN-{uuid4().hex[:8]}"),
    )

    user = User(
        email=f"pm-{uuid4().hex[:8]}@example.invalid",
        password_hash="test-hash",
        is_active=True,
    )
    session.add(user)
    session.flush()

    role = session.query(Role).filter_by(scope="company", code="company_administrator").one()
    session.add(
        CompanyMembership(company_id=company.id, user_id=user.id, role_id=role.id, status="active")
    )
    session.flush()

    plan = PreventiveMaintenancePlan(
        company_id=company.id,
        plan_reference=f"PMP-{uuid4().hex[:8].upper()}",
        title=f"Plan {comp_code}",
        maintenance_type="preventive_service",
        recurrence_type="monthly",
        effective_start_date=date.today() - timedelta(days=5),
        priority="high",
        status="active",
        created_by_id=user.id,
    )
    session.add(plan)
    session.flush()

    pa = PreventivePlanAsset(
        company_id=company.id,
        plan_id=plan.id,
        asset_id=asset.id,
        is_active=True,
    )
    session.add(pa)
    session.flush()

    chk = PreventivePlanChecklist(
        company_id=company.id,
        plan_id=plan.id,
        item_description="Inspect cooling fans and heat sinks",
        response_type="pass_fail",
        is_critical=True,
        display_order=1,
    )
    session.add(chk)
    session.flush()

    sch = PreventiveMaintenanceSchedule(
        company_id=company.id,
        plan_id=plan.id,
        asset_id=asset.id,
        scheduled_date=date.today(),
        due_date=date.today(),
        status="scheduled",
    )
    session.add(sch)
    session.commit()

    return company, asset, user, plan, sch


# -----------------------------------------------------------------------------
# A. Concurrent Work-Order Generation
# -----------------------------------------------------------------------------
def test_concurrent_work_order_generation():
    """Verify that two concurrent workers running generate_due_work_orders generate exactly one work order."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as init_session:
        company, asset, user, plan, sch = setup_company_with_plan(init_session, "CWOG")
        company_id = company.id
        sch_id = sch.id

    barrier = threading.Barrier(2)
    results = []
    errors = []

    def worker():
        try:
            with SessionLocal() as s:
                barrier.wait()
                wos = PreventiveMaintenanceService.generate_due_work_orders(s, company_id)
                s.commit()
                results.append([wo.id for wo in wos])
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker), threading.Thread(target=worker)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"Unexpected errors during concurrent generation: {errors}"
    assert len(results) == 2

    # Exactly one worker generates the work order; losing worker gets empty list
    total_generated = sum(len(wos) for wos in results)
    assert total_generated == 1, f"Expected exactly 1 work order generated, got {total_generated}"

    winner_wos = [wos for wos in results if len(wos) == 1][0]
    generated_wo_id = winner_wos[0]

    with SessionLocal() as s:
        sch_in_db = s.get(PreventiveMaintenanceSchedule, sch_id)
        assert sch_in_db.status == "generated"
        assert sch_in_db.work_order_id == generated_wo_id
        assert sch_in_db.generated_at is not None

        wo_in_db = s.get(MaintenanceRequest, generated_wo_id)
        assert wo_in_db is not None
        assert wo_in_db.origin == "preventive"
        assert wo_in_db.schedule_occurrence_id == sch_id
        assert wo_in_db.work_order_number is not None

        # Checklists cloned
        checklists = s.query(MaintenanceChecklistItem).filter_by(work_order_id=generated_wo_id).all()
        assert len(checklists) == 1
        assert checklists[0].item_description == "Inspect cooling fans and heat sinks"
        assert checklists[0].is_critical is True


# -----------------------------------------------------------------------------
# B. Unique Constraint Contention
# -----------------------------------------------------------------------------
def test_unique_constraint_contention():
    """Verify that concurrent direct inserts with the same schedule_occurrence_id strictly reject duplicates."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as init_session:
        company, asset, user, plan, sch = setup_company_with_plan(init_session, "UCC")
        company_id = company.id
        asset_id = asset.id
        user_id = user.id
        sch_id = sch.id

    barrier = threading.Barrier(2)
    outcomes = []

    def inserter(index: int):
        with SessionLocal() as s:
            barrier.wait()
            asset_obj = s.get(Asset, asset_id)
            wo = MaintenanceRequest(
                company_id=company_id,
                asset_id=asset_id,
                requester_id=user_id,
                work_order_number=f"WO-UCC-{index}-{uuid4().hex[:4]}",
                origin="preventive",
                schedule_occurrence_id=sch_id,
                title=f"Concurrent WO {index}",
                issue_description="Contention test",
                reported_date=date.today(),
                lifecycle_seq=next_asset_lifecycle_seq(s, asset_obj),
            )
            s.add(wo)
            try:
                s.commit()
                outcomes.append(("success", wo.id))
            except IntegrityError as exc:
                s.rollback()
                outcomes.append(("integrity_error", str(exc)))

    t1 = threading.Thread(target=inserter, args=(1,))
    t2 = threading.Thread(target=inserter, args=(2,))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    statuses = [o[0] for o in outcomes]
    assert statuses.count("success") == 1, f"Expected 1 success, got {statuses}"
    assert statuses.count("integrity_error") == 1, f"Expected 1 integrity_error, got {statuses}"

    # Verify the integrity error mentions uq_maint_requests_schedule_occurrence
    error_msg = [o[1] for o in outcomes if o[0] == "integrity_error"][0]
    assert "uq_maint_requests_schedule_occurrence" in error_msg

    # Verify DB state
    with SessionLocal() as s:
        wos = s.query(MaintenanceRequest).filter_by(schedule_occurrence_id=sch_id).all()
        assert len(wos) == 1


# -----------------------------------------------------------------------------
# C. Corrective Work Orders Not Blocked by Partial Unique Index
# -----------------------------------------------------------------------------
def test_corrective_work_orders_null_occurrence():
    """Verify that multiple corrective work orders with schedule_occurrence_id = NULL are permitted."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as s:
        company, asset, user, plan, sch = setup_company_with_plan(s, "CORR")
        c1 = MaintenanceRequest(
            company_id=company.id,
            asset_id=asset.id,
            requester_id=user.id,
            origin="corrective",
            schedule_occurrence_id=None,
            title="Corrective repair 1",
            issue_description="Motor belt loose",
            reported_date=date.today(),
            lifecycle_seq=next_asset_lifecycle_seq(s, asset),
        )
        c2 = MaintenanceRequest(
            company_id=company.id,
            asset_id=asset.id,
            requester_id=user.id,
            origin="corrective",
            schedule_occurrence_id=None,
            title="Corrective repair 2",
            issue_description="Sensor calibration fault",
            reported_date=date.today(),
            lifecycle_seq=next_asset_lifecycle_seq(s, asset),
        )
        c3 = MaintenanceRequest(
            company_id=company.id,
            asset_id=asset.id,
            requester_id=user.id,
            origin="corrective",
            schedule_occurrence_id=None,
            title="Corrective repair 3",
            issue_description="Bearing lubrication check",
            reported_date=date.today(),
            lifecycle_seq=next_asset_lifecycle_seq(s, asset),
        )
        s.add_all([c1, c2, c3])
        s.commit()

        assert c1.id != c2.id != c3.id
        count = (
            s.query(MaintenanceRequest)
            .filter_by(company_id=company.id, schedule_occurrence_id=None)
            .count()
        )
        assert count == 3


# -----------------------------------------------------------------------------
# D. FOR UPDATE SKIP LOCKED Row Locking
# -----------------------------------------------------------------------------
def test_for_update_skip_locked():
    """Verify independent PostgreSQL connections demonstrate row lock exclusion with SKIP LOCKED."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as s:
        company, asset, user, plan, sch = setup_company_with_plan(s, "FUSL")
        sch_id = sch.id

    conn1 = engine.connect()
    conn2 = engine.connect()

    try:
        # Worker 1 begins transaction and locks the occurrence
        trans1 = conn1.begin()
        locked_row = conn1.execute(
            text(
                "SELECT id FROM preventive_maintenance_schedules "
                "WHERE id = :id FOR UPDATE"
            ),
            {"id": sch_id},
        ).fetchone()
        assert locked_row is not None
        assert locked_row[0] == sch_id

        # Worker 2 attempts to select with FOR UPDATE SKIP LOCKED
        trans2 = conn2.begin()
        skipped_rows = conn2.execute(
            text(
                "SELECT id FROM preventive_maintenance_schedules "
                "WHERE id = :id FOR UPDATE SKIP LOCKED"
            ),
            {"id": sch_id},
        ).fetchall()
        # Row must be skipped because Worker 1 holds the lock!
        assert len(skipped_rows) == 0
        trans2.rollback()

        # Worker 1 commits and releases the lock
        trans1.commit()

        # Worker 2 now attempts again after Worker 1 committed
        trans2 = conn2.begin()
        acquired_rows = conn2.execute(
            text(
                "SELECT id FROM preventive_maintenance_schedules "
                "WHERE id = :id FOR UPDATE SKIP LOCKED"
            ),
            {"id": sch_id},
        ).fetchall()
        assert len(acquired_rows) == 1
        assert acquired_rows[0][0] == sch_id
        trans2.commit()

    finally:
        conn1.close()
        conn2.close()


# -----------------------------------------------------------------------------
# E. Transaction Recovery
# -----------------------------------------------------------------------------
def test_transaction_recovery_after_integrity_error():
    """Verify that a session recovers cleanly after a database integrity violation rollback."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as s:
        company, asset, user, plan, sch = setup_company_with_plan(s, "TREC")
        company_id = company.id
        asset_id = asset.id
        user_id = user.id

        # Intentionally cause check constraint violation (invalid origin)
        bad_wo = MaintenanceRequest(
            company_id=company_id,
            asset_id=asset_id,
            requester_id=user_id,
            origin="invalid_origin",  # Fails ck_maintenance_requests_origin (<= 16 chars)
            title="Bad WO",
            issue_description="Will fail check constraint",
            reported_date=date.today(),
            lifecycle_seq=next_asset_lifecycle_seq(s, asset),
        )
        s.add(bad_wo)
        with pytest.raises(IntegrityError) as exc_info:
            s.commit()

        assert "ck_maintenance_requests_origin" in str(exc_info.value)

        # Rollback restores session
        s.rollback()

        # Verify session is clean and subsequent valid operation succeeds
        asset_recovered = s.get(Asset, asset_id)
        valid_wo = MaintenanceRequest(
            company_id=company_id,
            asset_id=asset_id,
            requester_id=user_id,
            origin="corrective",
            title="Recovered WO",
            issue_description="Valid after rollback",
            reported_date=date.today(),
            lifecycle_seq=next_asset_lifecycle_seq(s, asset_recovered),
        )
        s.add(valid_wo)
        s.commit()

        assert valid_wo.id is not None
        reloaded = s.get(MaintenanceRequest, valid_wo.id)
        assert reloaded.title == "Recovered WO"

        # Verify bad_wo was never committed
        bad_count = (
            s.query(MaintenanceRequest)
            .filter_by(company_id=company_id, title="Bad WO")
            .count()
        )
        assert bad_count == 0


# -----------------------------------------------------------------------------
# F. Scheduler Multi-Company Failure Isolation
# -----------------------------------------------------------------------------
def test_scheduler_multi_company_failure_isolation():
    """Verify that a failure in one company's PM generation does not affect other companies."""
    engine = get_pg_engine()
    SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)

    with SessionLocal() as s:
        comp_a, asset_a, user_a, plan_a, sch_a = setup_company_with_plan(s, "SCHA")
        comp_b, asset_b, user_b, plan_b, sch_b = setup_company_with_plan(s, "SCHB")
        comp_a_id = comp_a.id
        comp_b_id = comp_b.id
        sch_a_id = sch_a.id
        sch_b_id = sch_b.id

    real_generate = PreventiveMaintenanceService.generate_due_work_orders

    def patched_generate(db, company_id, target_date=None, actor_id=None):
        if company_id == comp_a_id:
            raise RuntimeError(f"Simulated unhandled PM generation error for Company {company_a_id}")
        return real_generate(db, company_id, target_date=target_date, actor_id=actor_id)

    company_a_id = comp_a_id
    from unittest.mock import patch
    with patch.object(PreventiveMaintenanceService, "generate_due_work_orders", side_effect=patched_generate):
        execution = evaluate_scheduled_alerts(engine)

    assert execution is not None
    assert execution.status == "completed"
    assert execution.total_companies_processed >= 2

    # Verify Company A failed and rolled back cleanly (schedule remains 'scheduled', no WO generated)
    with SessionLocal() as s:
        sch_a_reload = s.get(PreventiveMaintenanceSchedule, sch_a_id)
        assert sch_a_reload.status == "scheduled"
        assert sch_a_reload.work_order_id is None

        wo_a = s.query(MaintenanceRequest).filter_by(company_id=comp_a_id).all()
        assert len(wo_a) == 0

        # Verify Company B succeeded (schedule is 'generated', WO exists)
        sch_b_reload = s.get(PreventiveMaintenanceSchedule, sch_b_id)
        assert sch_b_reload.status == "generated"
        assert sch_b_reload.work_order_id is not None

        wo_b = s.query(MaintenanceRequest).filter_by(company_id=comp_b_id).all()
        assert len(wo_b) == 1
        assert wo_b[0].id == sch_b_reload.work_order_id
        assert wo_b[0].origin == "preventive"
