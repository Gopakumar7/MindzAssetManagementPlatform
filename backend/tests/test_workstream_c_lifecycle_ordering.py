"""Workstream C — Stage C1 Lifecycle Sequence Infrastructure Tests.

Validates:
- Asset.lifecycle_seq default (0) and non-negative CHECK constraint.
- Temporarily nullable lifecycle_seq columns on AssetHistory, AssetAssignment,
  GoodsReturnWarehouseReceiptLine, and MaintenanceRequest.
- Canonical next_asset_lifecycle_seq(db, asset):
  - Persisted assets & repeated allocations in one transaction.
  - Pending (unflushed) ORM assets via inspect(asset).pending flush guard.
  - ORM state synchronization via set_committed_value without spurious AuditEvents.
  - Full transaction rollback (zero gaps) and retry.
  - Savepoint (begin_nested) rollback with outer transaction continuation + V2-03 expire.
  - Missing asset row RuntimeError handling.
  - PostgreSQL 16 same-asset concurrent allocations (monotonic, zero duplicates/deadlocks).
  - PostgreSQL 16 different-asset independent allocations (zero cross-asset blocking).
"""

from __future__ import annotations

from datetime import date
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import models
from app.database import Base
from app.goods_return_service import (
    approve_goods_return,
    correct_warehouse_receipt_line,
    create_goods_return,
    create_warehouse_receipt,
    dispatch_goods_return,
)
from app.schemas import (
    AssetCreate,
    CompanyCreate,
    GoodsReturnCreate,
    GoodsReturnDispatch,
    GoodsReturnLineCreate,
    GoodsReturnWarehouseReceiptCreate,
    GoodsReturnWarehouseReceiptLineCreate,
    WarehouseReceiptCorrectionCreate,
)
from app.security import CurrentActor
from app.security_seed import seed_security_defaults
from app.services import create_asset, create_company, next_asset_lifecycle_seq, record_history


def _create_company_and_asset(db_session, suffix: str) -> tuple[models.Company, models.AssetCategory, models.Asset]:
    company = create_company(
        db_session,
        CompanyCreate(code=f'WC1{suffix}', name=f'Workstream C1 Co {suffix}', number_prefix=f'W{suffix}'),
    )
    category = db_session.scalar(
        select(models.AssetCategory).where(
            models.AssetCategory.company_id == company.id,
            models.AssetCategory.code == 'LAPTOP',
        )
    )
    assert category is not None
    asset = create_asset(db_session, company.id, AssetCreate(category_id=category.id))
    return company, category, asset


def test_allocator_persisted_asset_and_repeated_in_one_tx(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'REP1')
    # create_asset() records 'created' AssetHistory with lifecycle_seq=1 in Stage C3
    assert asset.lifecycle_seq == 1

    s1 = next_asset_lifecycle_seq(db_session, asset)
    s2 = next_asset_lifecycle_seq(db_session, asset)
    s3 = next_asset_lifecycle_seq(db_session, asset)
    assert (s1, s2, s3) == (2, 3, 4)
    assert asset.lifecycle_seq == 4

    db_session.commit()
    db_session.expire_all()
    refreshed = db_session.get(models.Asset, asset.id)
    assert refreshed is not None
    assert refreshed.lifecycle_seq == 4


def test_allocator_pending_asset_auto_flushes(client, db_session):
    company, category, _ = _create_company_and_asset(db_session, 'PND1')
    pending_asset = models.Asset(
        company_id=company.id,
        category_id=category.id,
        asset_number='WC1-PENDING-000001',
        status='in_stock',
    )
    db_session.add(pending_asset)
    assert sa_inspect(pending_asset).pending is True

    seq = next_asset_lifecycle_seq(db_session, pending_asset)
    assert seq == 1
    assert pending_asset.id is not None
    assert pending_asset.lifecycle_seq == 1

    db_session.commit()
    db_session.expire_all()
    persisted = db_session.get(models.Asset, pending_asset.id)
    assert persisted is not None
    assert persisted.lifecycle_seq == 1


def test_allocator_orm_sync_leaves_asset_clean_and_emits_no_spurious_audit(client, db_session):
    company, _, asset = _create_company_and_asset(db_session, 'SYNC')
    prior_updates = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == company.id,
            models.AuditEvent.entity_type == 'Asset',
            models.AuditEvent.entity_id == str(asset.id),
            models.AuditEvent.action == 'updated',
        )
    ).all()

    seq = next_asset_lifecycle_seq(db_session, asset)
    assert seq == 2
    assert asset.lifecycle_seq == 2
    # set_committed_value keeps lifecycle_seq clean so UoW does not re-UPDATE or emit Asset updated AuditEvent
    assert sa_inspect(asset).attrs.lifecycle_seq.history.has_changes() is False

    db_session.commit()
    after_updates = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == company.id,
            models.AuditEvent.entity_type == 'Asset',
            models.AuditEvent.entity_id == str(asset.id),
            models.AuditEvent.action == 'updated',
        )
    ).all()
    assert len(after_updates) == len(prior_updates)


def test_allocator_transaction_rollback_zero_gaps_and_retry(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'RBK1')
    asset_id = asset.id
    assert asset.lifecycle_seq == 1

    assert next_asset_lifecycle_seq(db_session, asset) == 2
    assert next_asset_lifecycle_seq(db_session, asset) == 3
    db_session.rollback()

    reloaded = db_session.get(models.Asset, asset_id)
    assert reloaded is not None
    assert reloaded.lifecycle_seq == 1

    # Retry starts cleanly at 2 with zero gaps
    assert next_asset_lifecycle_seq(db_session, reloaded) == 2
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.Asset, asset_id).lifecycle_seq == 2


def test_allocator_savepoint_rollback_and_v2_03_expire_recovery(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'SVP1')
    assert next_asset_lifecycle_seq(db_session, asset) == 2

    with pytest.raises(RuntimeError, match='Simulated savepoint abort'):
        with db_session.begin_nested():
            assert next_asset_lifecycle_seq(db_session, asset) == 3
            raise RuntimeError('Simulated savepoint abort')

    # V2-03: Expire lifecycle_seq after caught savepoint rollback when outer tx continues
    db_session.expire(asset, ['lifecycle_seq'])
    assert asset.lifecycle_seq == 2

    # Continuing outer transaction allocates 3 (zero gap)
    assert next_asset_lifecycle_seq(db_session, asset) == 3
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.Asset, asset.id).lifecycle_seq == 3


def test_allocator_missing_asset_raises_runtime_error(client, db_session):
    company, category, _ = _create_company_and_asset(db_session, 'MISS')
    ghost_asset = models.Asset(
        id=uuid4(),
        company_id=company.id,
        category_id=category.id,
        asset_number='GHOST-000001',
        status='in_stock',
    )
    # Not added to session (transient, not pending) -> UPDATE matches 0 rows
    with pytest.raises(RuntimeError, match='not found'):
        next_asset_lifecycle_seq(db_session, ghost_asset)


def test_asset_lifecycle_seq_non_negative_check_and_strict_child_constraints(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'CHK1')

    # Stage C5: All four lifecycle child tables must enforce NOT NULL, CHECK (> 0), and UNIQUE
    expected_constraints = (
        (models.AssetHistory, 'ck_asset_history_lifecycle_seq_positive', 'uq_asset_history_company_asset_seq'),
        (models.AssetAssignment, 'ck_asset_assignments_lifecycle_seq_positive', 'uq_asset_assignments_company_asset_seq'),
        (models.GoodsReturnWarehouseReceiptLine, 'ck_gr_wr_lines_lifecycle_seq_positive', 'uq_gr_wr_lines_company_asset_seq'),
        (models.MaintenanceRequest, 'ck_maint_requests_lifecycle_seq_positive', 'uq_maint_requests_company_asset_seq'),
    )
    for cls, ck_name, uq_name in expected_constraints:
        col = cls.__table__.c['lifecycle_seq']
        assert col.nullable is False, f'{cls.__name__}.lifecycle_seq must be NOT NULL in Stage C5'
        constraint_names = {c.name for c in cls.__table__.constraints if c.name}
        assert ck_name in constraint_names, f'Missing CHECK constraint {ck_name} on {cls.__name__}'
        assert uq_name in constraint_names, f'Missing UNIQUE constraint {uq_name} on {cls.__name__}'

    # AssetHistory created by create_asset() now allocates lifecycle_seq=1 in Stage C3
    hist = db_session.scalar(
        select(models.AssetHistory).where(models.AssetHistory.asset_id == asset.id)
    )
    assert hist is not None
    assert hist.lifecycle_seq == 1

    # Asset.lifecycle_seq CHECK (lifecycle_seq >= 0) rejects negative values
    with pytest.raises(IntegrityError):
        db_session.execute(
            update(models.Asset)
            .where(models.Asset.id == asset.id)
            .values(lifecycle_seq=-1)
        )
        db_session.flush()
    db_session.rollback()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_same_asset_concurrent_allocations_monotonic_no_duplicates():
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    setup = sessions()
    try:
        seed_security_defaults(setup)
        company, _, asset = _create_company_and_asset(setup, f'PG{uuid4().hex[:6]}')
        company_id, asset_id = company.id, asset.id
        setup.commit()

        barrier = threading.Barrier(8)

        def worker() -> int:
            with sessions() as session:
                barrier.wait(timeout=10)
                a = session.scalar(
                    select(models.Asset)
                    .where(models.Asset.company_id == company_id, models.Asset.id == asset_id)
                    .with_for_update()
                )
                assert a is not None
                seq = next_asset_lifecycle_seq(session, a)
                session.commit()
                return seq

        with ThreadPoolExecutor(max_workers=8) as executor:
            results = list(executor.map(lambda _: worker(), range(8)))

        assert sorted(results) == [2, 3, 4, 5, 6, 7, 8, 9]
        with sessions() as verify:
            final_asset = verify.get(models.Asset, asset_id)
            assert final_asset is not None
            assert final_asset.lifecycle_seq == 9
    finally:
        setup.close()
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_different_assets_allocate_independently_without_blocking():
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    setup = sessions()
    try:
        seed_security_defaults(setup)
        company, category, asset_a = _create_company_and_asset(setup, f'PI{uuid4().hex[:6]}')
        asset_b = create_asset(setup, company.id, AssetCreate(category_id=category.id))
        company_id, asset_a_id, asset_b_id = company.id, asset_a.id, asset_b.id
        setup.commit()

        a_locked = threading.Event()
        b_finished = threading.Event()

        def hold_asset_a() -> int:
            with sessions() as session:
                a = session.scalar(
                    select(models.Asset)
                    .where(models.Asset.company_id == company_id, models.Asset.id == asset_a_id)
                    .with_for_update()
                )
                assert a is not None
                a_locked.set()
                # Wait for Asset B to complete independently while Asset A is locked
                assert b_finished.wait(timeout=10), 'Asset B was unexpectedly blocked by Asset A lock'
                seq_a = next_asset_lifecycle_seq(session, a)
                session.commit()
                return seq_a

        def allocate_asset_b() -> int:
            assert a_locked.wait(timeout=10)
            with sessions() as session:
                b = session.scalar(
                    select(models.Asset)
                    .where(models.Asset.company_id == company_id, models.Asset.id == asset_b_id)
                    .with_for_update()
                )
                assert b is not None
                seq_b = next_asset_lifecycle_seq(session, b)
                session.commit()
                b_finished.set()
                return seq_b

        with ThreadPoolExecutor(max_workers=2) as executor:
            f_a = executor.submit(hold_asset_a)
            f_b = executor.submit(allocate_asset_b)
            assert f_b.result(timeout=15) == 2
            assert f_a.result(timeout=15) == 2
    finally:
        setup.close()
        engine.dispose()


def _setup_dispatched_goods_return(client, db_session, suffix: str):
    from tests.test_goods_return_to_vendor import setup_reversal_scenario

    comp, _sup, _po, _grn, rev = setup_reversal_scenario(client, f'WC3-{suffix}', suffix[:4], qty=1)
    company_id = UUID(comp['id'])
    rev_asset_id = rev['lines'][0]['assets'][0]['id']
    asset_id = UUID(rev['lines'][0]['assets'][0]['asset_id'])

    res_cfg = client.put(
        f'/api/v1/companies/{company_id}/settings',
        json={
            'procurement_different_person_return_approval': False,
            'reason': 'Stage C3 test setup',
        },
    )
    assert res_cfg.status_code == 200, res_cfg.text

    res_grr = client.post(
        f'/api/v1/companies/{company_id}/goods-returns',
        json={
            'goods_receipt_reversal_id': rev['id'],
            'return_date': '2026-11-06',
            'return_reason': 'Defective unit',
            'lines': [{'goods_receipt_reversal_asset_id': rev_asset_id}],
        },
    )
    assert res_grr.status_code == 201, res_grr.text
    grr_id = UUID(res_grr.json()['id'])

    assert client.post(f'/api/v1/companies/{company_id}/goods-returns/{grr_id}/approve').status_code == 200
    assert (
        client.post(
            f'/api/v1/companies/{company_id}/goods-returns/{grr_id}/dispatch',
            json={'dispatch_reference': f'DISP-{suffix}'},
        ).status_code
        == 200
    )

    db_session.expire_all()
    company = db_session.get(models.Company, company_id)
    asset = db_session.get(models.Asset, asset_id)
    admin = db_session.scalar(select(models.User).where(models.User.email == 'test-admin@example.invalid'))
    grr = db_session.get(models.GoodsReturn, grr_id)
    grr_line = db_session.scalar(
        select(models.GoodsReturnLine).where(models.GoodsReturnLine.goods_return_id == grr_id)
    )
    assert company is not None and asset is not None and admin is not None and grr is not None and grr_line is not None
    actor = CurrentActor(user=admin, session=None)
    return company, asset, actor, grr, grr_line


def test_c3_warehouse_receipt_pairing_and_same_tx_subsequent_history_guard(client, db_session):
    """Stage C3: paired receipt line & returned_to_warehouse history share exact lifecycle_seq;
    subsequent AssetHistory in the same transaction rejects correction with HTTP 409."""
    company, asset, actor, grr, grr_line = _setup_dispatched_goods_return(client, db_session, 'PAIR1')

    wr = create_warehouse_receipt(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        payload=GoodsReturnWarehouseReceiptCreate(
            receipt_date=date(2026, 11, 4),
            reason='Returned to warehouse',
            lines=[GoodsReturnWarehouseReceiptLineCreate(goods_return_line_id=grr_line.id)],
        ),
        actor=actor,
    )
    db_session.flush()

    wr_line = db_session.scalar(
        select(models.GoodsReturnWarehouseReceiptLine).where(
            models.GoodsReturnWarehouseReceiptLine.warehouse_receipt_id == wr.id
        )
    )
    rtw_hist = db_session.scalar(
        select(models.AssetHistory).where(
            models.AssetHistory.asset_id == asset.id,
            models.AssetHistory.event_type == 'returned_to_warehouse',
        )
    )
    assert wr_line is not None and rtw_hist is not None
    assert wr_line.lifecycle_seq is not None
    assert wr_line.lifecycle_seq == rtw_hist.lifecycle_seq
    assert asset.lifecycle_seq == wr_line.lifecycle_seq

    # Emit subsequent history event inside the SAME transaction (identical wall-clock second)
    subsequent_seq = record_history(db_session, asset, 'updated', 'notes', None, 'Post-receipt edit')
    assert subsequent_seq == wr_line.lifecycle_seq + 1
    db_session.flush()

    with pytest.raises(HTTPException) as exc_info:
        correct_warehouse_receipt_line(
            db_session,
            company_id=company.id,
            return_id=grr.id,
            receipt_id=wr.id,
            line_id=wr_line.id,
            payload=WarehouseReceiptCorrectionCreate(
                correction_reason='Late correction',
                notes='Should be blocked by lifecycle_seq guard',
            ),
            actor=actor,
        )
    assert exc_info.value.status_code == 409
    assert 'subsequent historical activity' in exc_info.value.detail


def test_c3_correct_warehouse_receipt_line_v2_03_savepoint_recovery(client, db_session, monkeypatch):
    """Stage C3 V2-03: caught IntegrityError inside correct_warehouse_receipt_line() savepoint
    expires asset.lifecycle_seq so outer transaction continuation has no stale in-memory value."""
    company, asset, actor, grr, grr_line = _setup_dispatched_goods_return(client, db_session, 'SVP2')
    wr = create_warehouse_receipt(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        payload=GoodsReturnWarehouseReceiptCreate(
            receipt_date=date(2026, 11, 4),
            reason='Returned to warehouse',
            lines=[GoodsReturnWarehouseReceiptLineCreate(goods_return_line_id=grr_line.id)],
        ),
        actor=actor,
    )
    db_session.commit()
    wr_line = db_session.scalar(
        select(models.GoodsReturnWarehouseReceiptLine).where(
            models.GoodsReturnWarehouseReceiptLine.warehouse_receipt_id == wr.id
        )
    )
    assert wr_line is not None
    seq_before = asset.lifecycle_seq

    orig_flush = db_session.flush
    triggered = {'done': False}

    def fail_savepoint_flush(*args, **kwargs):
        if not triggered['done']:
            triggered['done'] = True
            raise IntegrityError(
                'INSERT INTO goods_return_asset_reservations',
                {},
                Exception('uq_gr_asset_active_reservation'),
            )
        return orig_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, 'flush', fail_savepoint_flush)

    with pytest.raises(HTTPException) as exc_info:
        correct_warehouse_receipt_line(
            db_session,
            company_id=company.id,
            return_id=grr.id,
            receipt_id=wr.id,
            line_id=wr_line.id,
            payload=WarehouseReceiptCorrectionCreate(
                correction_reason='Simulated conflict',
                notes='V2-03 test',
            ),
            actor=actor,
        )
    assert exc_info.value.status_code == 409
    monkeypatch.undo()

    # Outer session continues: asset.lifecycle_seq was expired and re-reads DB value (seq_before)
    assert asset.lifecycle_seq == seq_before
    # Next allocation in outer session produces seq_before + 1 with zero gap or stale memory
    next_seq = next_asset_lifecycle_seq(db_session, asset)
    assert next_seq == seq_before + 1
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.Asset, asset.id).lifecycle_seq == seq_before + 1


def test_c3_zero_null_lifecycle_seq_after_core_workflows(client, db_session):
    """Stage C3: verify asset creation, goods return, warehouse receipt, and receipt correction
    produce zero NULL lifecycle_seq rows across the four lifecycle child tables."""
    company, asset, actor, grr, grr_line = _setup_dispatched_goods_return(client, db_session, 'NONULL')
    wr = create_warehouse_receipt(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        payload=GoodsReturnWarehouseReceiptCreate(
            receipt_date=date(2026, 11, 4),
            reason='Returned to warehouse',
            lines=[GoodsReturnWarehouseReceiptLineCreate(goods_return_line_id=grr_line.id)],
        ),
        actor=actor,
    )
    db_session.commit()
    wr_line = db_session.scalar(
        select(models.GoodsReturnWarehouseReceiptLine).where(
            models.GoodsReturnWarehouseReceiptLine.warehouse_receipt_id == wr.id
        )
    )
    assert wr_line is not None
    correct_warehouse_receipt_line(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        receipt_id=wr.id,
        line_id=wr_line.id,
        payload=WarehouseReceiptCorrectionCreate(
            correction_reason='Mistaken scan',
            notes='Verify non-null seq',
        ),
        actor=actor,
    )
    db_session.commit()

    for cls in (
        models.AssetHistory,
        models.AssetAssignment,
        models.GoodsReturnWarehouseReceiptLine,
        models.MaintenanceRequest,
    ):
        null_rows = db_session.scalars(
            select(cls).where(cls.company_id == company.id, cls.lifecycle_seq.is_(None))
        ).all()
        assert null_rows == [], f'Found NULL lifecycle_seq rows in {cls.__name__}: {null_rows}'


def test_c3_correct_warehouse_receipt_line_rejects_null_lifecycle_seq(client, db_session):
    """Stage C5 + C3-REV-02: DB NOT NULL rejects setting lifecycle_seq=NULL, AND the defensive
    service-level guard in correct_warehouse_receipt_line() still fails closed with HTTP 409."""
    from sqlalchemy.orm.attributes import set_committed_value

    company, asset, actor, grr, grr_line = _setup_dispatched_goods_return(client, db_session, 'NULLSQ')
    wr = create_warehouse_receipt(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        payload=GoodsReturnWarehouseReceiptCreate(
            receipt_date=date(2026, 11, 4),
            reason='Returned to warehouse',
            lines=[GoodsReturnWarehouseReceiptLineCreate(goods_return_line_id=grr_line.id)],
        ),
        actor=actor,
    )
    db_session.commit()
    wr_line = db_session.scalar(
        select(models.GoodsReturnWarehouseReceiptLine).where(
            models.GoodsReturnWarehouseReceiptLine.warehouse_receipt_id == wr.id
        )
    )
    assert wr_line is not None

    # 1. Stage C5 DB-level enforcement rejects setting lifecycle_seq = NULL:
    #    - SQLite raises IntegrityError (NOT NULL)
    #    - PostgreSQL BEFORE UPDATE immutability trigger fires first (DBAPIError)
    from sqlalchemy.exc import DBAPIError

    with pytest.raises((IntegrityError, DBAPIError)) as db_exc:
        db_session.execute(
            update(models.GoodsReturnWarehouseReceiptLine)
            .where(models.GoodsReturnWarehouseReceiptLine.id == wr_line.id)
            .values(lifecycle_seq=None)
        )
        db_session.flush()
    if db_session.bind is not None and db_session.bind.dialect.name == 'postgresql':
        assert 'immutable' in str(db_exc.value).lower() or isinstance(db_exc.value, IntegrityError)
    else:
        assert isinstance(db_exc.value, IntegrityError)
    db_session.rollback()

    # 2. Defensive service-level guard (C3-REV-02) still fails closed with HTTP 409
    wr_line = db_session.get(models.GoodsReturnWarehouseReceiptLine, wr_line.id)
    assert wr_line is not None
    set_committed_value(wr_line, 'lifecycle_seq', None)

    with pytest.raises(HTTPException) as exc_info:
        correct_warehouse_receipt_line(
            db_session,
            company_id=company.id,
            return_id=grr.id,
            receipt_id=wr.id,
            line_id=wr_line.id,
            payload=WarehouseReceiptCorrectionCreate(
                correction_reason='Attempt on NULL lifecycle_seq',
                notes='Must fail closed',
            ),
            actor=actor,
        )
    assert exc_info.value.status_code == 409
    assert 'missing lifecycle sequence' in exc_info.value.detail

    # Verify zero mutations occurred
    db_session.expire_all()
    reloaded_line = db_session.get(models.GoodsReturnWarehouseReceiptLine, wr_line.id)
    reloaded_asset = db_session.get(models.Asset, asset.id)
    assert reloaded_line is not None and reloaded_line.is_corrected is False
    assert reloaded_asset is not None and reloaded_asset.status == 'reversed'


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_barrier_assign_vs_reverse_zero_deadlocks():
    """C3-REV-01 & C3-REV-03: 10-iteration barrier-synchronized PostgreSQL 16 stress test racing
    create_asset_assignment() (multi-UPDATE Asset writer) against reverse_goods_receipt() on the
    same GRN-originated asset. Verifies zero SQLSTATE 40P01 deadlocks, deterministic winner/409
    loser, and strictly monotonic lifecycle_seq."""
    from app.api.v1.routes.assets import create_asset_assignment
    from app.api.v1.routes.procurement import receive_goods, reverse_goods_receipt
    from app.authentication import password_hasher
    from app.schemas import (
        AssignmentCreate,
        GoodsReceiptCreate,
        GoodsReceiptLineCreate,
        GoodsReceiptReversalCreate,
        ReversalLineItem,
    )

    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        for iteration in range(10):
            setup = sessions()
            try:
                seed_security_defaults(setup)
                suffix = f'B{iteration}{uuid4().hex[:6]}'
                company = create_company(
                    setup,
                    CompanyCreate(code=f'BDL{suffix}', name=f'Barrier DL Co {suffix}', number_prefix=f'D{iteration}'),
                )
                category = setup.scalar(
                    select(models.AssetCategory).where(
                        models.AssetCategory.company_id == company.id,
                        models.AssetCategory.code == 'LAPTOP',
                    )
                )
                supplier = models.Supplier(company_id=company.id, code=f'SUP-{suffix}', name='Barrier Supplier')
                admin = models.User(
                    email=f'admin-{suffix}@example.invalid',
                    password_hash=password_hasher.hash('Correct-Horse-42!'),
                    is_active=True,
                )
                recipient = models.User(
                    email=f'recip-{suffix}@example.invalid',
                    password_hash=password_hasher.hash('Correct-Horse-42!'),
                    is_active=True,
                )
                setup.add_all([supplier, admin, recipient])
                setup.flush()

                role_admin = setup.scalar(
                    select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'company_administrator')
                )
                role_ro = setup.scalar(
                    select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'read_only_user')
                )
                setup.add(models.CompanyMembership(company_id=company.id, user_id=admin.id, role_id=role_admin.id, status='active'))
                setup.add(models.CompanyMembership(company_id=company.id, user_id=recipient.id, role_id=role_ro.id, status='active'))
                setup.flush()

                po = models.PurchaseOrder(
                    company_id=company.id,
                    supplier_id=supplier.id,
                    order_number=f'PO-{suffix}',
                    status='open',
                    ordered_date=date.today(),
                )
                setup.add(po)
                setup.flush()
                po_line = models.PurchaseOrderLine(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    category_id=category.id,
                    description='Barrier Race Laptop',
                    quantity_ordered=1,
                    unit_cost=1000.0,
                )
                setup.add(po_line)
                setup.flush()

                grn = receive_goods(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    payload=GoodsReceiptCreate(
                        received_date=date.today(),
                        lines=[GoodsReceiptLineCreate(purchase_order_line_id=po_line.id, quantity_received=1, serial_numbers=[f'SN-{suffix}'])],
                    ),
                    db=setup,
                    actor=CurrentActor(user=admin, session=None),
                )
                setup.commit()

                company_id = company.id
                admin_id = admin.id
                recipient_id = recipient.id
                target_asset_id = grn.lines[0].assets[0].id
                grn_id = grn.id
                grn_line_id = grn.lines[0].id
            finally:
                setup.close()

            barrier = threading.Barrier(2)

            def run_assign():
                with sessions() as s:
                    actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
                    barrier.wait(timeout=10)
                    try:
                        create_asset_assignment(
                            company_id=company_id,
                            asset_id=target_asset_id,
                            payload=AssignmentCreate(recipient_id=recipient_id, effective_date=date.today()),
                            db=s,
                            actor=actor,
                        )
                        return ('ASSIGN_OK',)
                    except HTTPException as exc:
                        s.rollback()
                        return ('ASSIGN_ERR', exc.status_code, exc.detail)

            def run_reverse():
                with sessions() as s:
                    actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
                    barrier.wait(timeout=10)
                    try:
                        reverse_goods_receipt(
                            company_id=company_id,
                            goods_receipt_id=grn_id,
                            payload=GoodsReceiptReversalCreate(
                                reason=f'Barrier race {iteration}',
                                lines=[ReversalLineItem(goods_receipt_line_id=grn_line_id, asset_ids=[target_asset_id])],
                            ),
                            db=s,
                            actor=actor,
                        )
                        return ('REVERSE_OK',)
                    except HTTPException as exc:
                        s.rollback()
                        return ('REVERSE_ERR', exc.status_code, exc.detail)

            with ThreadPoolExecutor(max_workers=2) as executor:
                fa = executor.submit(run_assign)
                fr = executor.submit(run_reverse)
                ra = fa.result(timeout=20)
                rr = fr.result(timeout=20)

            if ra[0] == 'ASSIGN_OK':
                assert rr[0] == 'REVERSE_ERR' and rr[1] == 409, f'iter {iteration}: ra={ra}, rr={rr}'
            else:
                assert rr[0] == 'REVERSE_OK', f'iter {iteration}: ra={ra}, rr={rr}'
                assert ra[0] == 'ASSIGN_ERR' and ra[1] == 409, f'iter {iteration}: ra={ra}, rr={rr}'

            with sessions() as verify:
                a = verify.get(models.Asset, target_asset_id)
                assert a is not None
                hist_seqs = verify.scalars(
                    select(models.AssetHistory.lifecycle_seq).where(models.AssetHistory.asset_id == target_asset_id)
                ).all()
                asg_seqs = verify.scalars(
                    select(models.AssetAssignment.lifecycle_seq).where(models.AssetAssignment.asset_id == target_asset_id)
                ).all()
                all_seqs = list(hist_seqs) + list(asg_seqs)
                assert all(s is not None for s in all_seqs), f'Found NULL seq: {all_seqs}'
                assert len(all_seqs) == len(set(all_seqs)), f'Duplicate seqs: {all_seqs}'
                assert max(all_seqs) == a.lifecycle_seq
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_mixed_writers_same_asset_unique_monotonic_seq():
    """C3-REV-03: barrier-synchronized PostgreSQL 16 test racing mixed production writers
    (update_asset, create_asset_assignment, create_maintenance_request) against the same asset.
    Verifies zero deadlocks and unique, non-null, strictly monotonic lifecycle_seq across
    AssetHistory, AssetAssignment, and MaintenanceRequest."""
    from app.api.v1.routes.assets import create_asset_assignment
    from app.api.v1.routes.maintenance import create_maintenance_request
    from app.authentication import password_hasher
    from app.schemas import AssetUpdate, AssignmentCreate, MaintenanceRequestCreate
    from app.services import update_asset

    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    setup = sessions()
    try:
        seed_security_defaults(setup)
        suffix = f'MX{uuid4().hex[:6]}'
        company, _, asset = _create_company_and_asset(setup, suffix)
        admin = models.User(
            email=f'admin-{suffix}@example.invalid',
            password_hash=password_hasher.hash('Correct-Horse-42!'),
            is_active=True,
        )
        recipient = models.User(
            email=f'recip-{suffix}@example.invalid',
            password_hash=password_hasher.hash('Correct-Horse-42!'),
            is_active=True,
        )
        setup.add_all([admin, recipient])
        setup.flush()
        role_admin = setup.scalar(
            select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'company_administrator')
        )
        role_ro = setup.scalar(
            select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'read_only_user')
        )
        setup.add(models.CompanyMembership(company_id=company.id, user_id=admin.id, role_id=role_admin.id, status='active'))
        setup.add(models.CompanyMembership(company_id=company.id, user_id=recipient.id, role_id=role_ro.id, status='active'))
        setup.commit()

        company_id, asset_id, admin_id, recipient_id = company.id, asset.id, admin.id, recipient.id
    finally:
        setup.close()

    barrier = threading.Barrier(3)

    def do_update():
        with sessions() as s:
            barrier.wait(timeout=10)
            update_asset(s, company_id, asset_id, AssetUpdate(notes='Concurrent note update'))
            return 'UPDATE_OK'

    def do_assign():
        with sessions() as s:
            actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
            barrier.wait(timeout=10)
            create_asset_assignment(
                company_id=company_id,
                asset_id=asset_id,
                payload=AssignmentCreate(recipient_id=recipient_id, effective_date=date.today()),
                db=s,
                actor=actor,
            )
            return 'ASSIGN_OK'

    def do_maint():
        with sessions() as s:
            actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
            barrier.wait(timeout=10)
            create_maintenance_request(
                company_id=company_id,
                payload=MaintenanceRequestCreate(
                    asset_id=asset_id,
                    title='Concurrent inspection',
                    issue_description='Check battery',
                    priority='normal',
                    reported_date=date.today(),
                ),
                db=s,
                actor=actor,
            )
            return 'MAINT_OK'

    try:
        with ThreadPoolExecutor(max_workers=3) as executor:
            f1 = executor.submit(do_update)
            f2 = executor.submit(do_assign)
            f3 = executor.submit(do_maint)
            assert f1.result(timeout=20) == 'UPDATE_OK'
            assert f2.result(timeout=20) == 'ASSIGN_OK'
            assert f3.result(timeout=20) == 'MAINT_OK'

        with sessions() as verify:
            a = verify.get(models.Asset, asset_id)
            assert a is not None
            hist_seqs = verify.scalars(
                select(models.AssetHistory.lifecycle_seq).where(models.AssetHistory.asset_id == asset_id)
            ).all()
            asg_seqs = verify.scalars(
                select(models.AssetAssignment.lifecycle_seq).where(models.AssetAssignment.asset_id == asset_id)
            ).all()
            maint_seqs = verify.scalars(
                select(models.MaintenanceRequest.lifecycle_seq).where(models.MaintenanceRequest.asset_id == asset_id)
            ).all()
            all_seqs = list(hist_seqs) + list(asg_seqs) + list(maint_seqs)
            assert all(s is not None for s in all_seqs), f'Found NULL seq: {all_seqs}'
            # 1 (created) + 1 (updated note) + 1 (AssetAssignment) + 1 (assignment_created) + 1 (MaintenanceRequest) = 5
            assert sorted(all_seqs) == [1, 2, 3, 4, 5], f'Expected [1..5], got {sorted(all_seqs)}'
            assert a.lifecycle_seq == 5
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_c4_pm_v2_01_same_plan_concurrent_workers_no_plan_lock_blocking():
    """C4-01 (V2-01): OF preventive_maintenance_schedules SKIP LOCKED locks ONLY schedules,
    so a locked schedule on a plan never blocks or skips a sibling schedule on the same plan."""
    from datetime import timedelta
    from app.authentication import password_hasher
    from app.preventive_maintenance_service import PreventiveMaintenanceService

    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    setup = sessions()
    try:
        seed_security_defaults(setup)
        suffix = f'P1{uuid4().hex[:6]}'
        company, cat, a1 = _create_company_and_asset(setup, f'{suffix}A')
        a2 = create_asset(setup, company.id, AssetCreate(category_id=cat.id))
        admin = models.User(
            email=f'pm-admin-{suffix}@example.invalid',
            password_hash=password_hasher.hash('Correct-Horse-42!'),
            is_active=True,
        )
        setup.add(admin)
        setup.flush()

        plan = models.PreventiveMaintenancePlan(
            company_id=company.id,
            plan_reference=f'PMP-{suffix}',
            title='Shared Plan V2-01',
            maintenance_type='preventive_service',
            recurrence_type='monthly',
            effective_start_date=date.today() - timedelta(days=5),
            status='active',
            priority='normal',
            created_by_id=admin.id,
        )
        setup.add(plan)
        setup.flush()

        sch1 = models.PreventiveMaintenanceSchedule(
            company_id=company.id,
            plan_id=plan.id,
            asset_id=a1.id,
            scheduled_date=date.today() - timedelta(days=2),
            due_date=date.today() - timedelta(days=2),
            status='scheduled',
        )
        sch2 = models.PreventiveMaintenanceSchedule(
            company_id=company.id,
            plan_id=plan.id,
            asset_id=a2.id,
            scheduled_date=date.today() - timedelta(days=1),
            due_date=date.today() - timedelta(days=1),
            status='scheduled',
        )
        setup.add_all([sch1, sch2])
        setup.commit()

        company_id, admin_id, sch1_id, sch2_id, a2_id = company.id, admin.id, sch1.id, sch2.id, a2.id
    finally:
        setup.close()

    sch1_locked = threading.Event()
    worker2_done = threading.Event()

    def hold_sch1():
        with sessions() as s:
            locked = s.scalar(
                select(models.PreventiveMaintenanceSchedule)
                .where(models.PreventiveMaintenanceSchedule.id == sch1_id)
                .with_for_update()
            )
            assert locked is not None
            sch1_locked.set()
            assert worker2_done.wait(timeout=15), 'Worker 2 blocked on sibling schedule / plan lock!'
            s.rollback()

    def run_worker2():
        assert sch1_locked.wait(timeout=10)
        with sessions() as s:
            orders = PreventiveMaintenanceService.generate_due_work_orders(
                s, company_id=company_id, actor_id=admin_id, target_date=date.today()
            )
            s.commit()
            worker2_done.set()
            return [o.asset_id for o in orders]

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            f1 = executor.submit(hold_sch1)
            f2 = executor.submit(run_worker2)
            generated_asset_ids = f2.result(timeout=20)
            f1.result(timeout=20)

        assert generated_asset_ids == [a2_id], f'Expected only a2 work order, got {generated_asset_ids}'
        with sessions() as verify:
            wo = verify.scalar(
                select(models.MaintenanceRequest).where(
                    models.MaintenanceRequest.schedule_occurrence_id == sch2_id
                )
            )
            assert wo is not None and wo.lifecycle_seq is not None and wo.lifecycle_seq >= 2
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_c4_pm_v2_01_reverse_date_order_vs_multi_asset_reversal_zero_deadlocks():
    """C4-01 (V2-01): 5-iteration barrier-synchronized race between generate_due_work_orders()
    (where asset_hi is due earlier than asset_lo) and reverse_goods_receipt() (locking [asset_lo, asset_hi]
    in ascending Asset.id order). Proves zero SQLSTATE 40P01 deadlocks and clean serialization."""
    from datetime import timedelta
    from app.api.v1.routes.procurement import receive_goods, reverse_goods_receipt
    from app.authentication import password_hasher
    from app.preventive_maintenance_service import PreventiveMaintenanceService
    from app.schemas import (
        GoodsReceiptCreate,
        GoodsReceiptLineCreate,
        GoodsReceiptReversalCreate,
        ReversalLineItem,
    )

    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        for iteration in range(5):
            setup = sessions()
            try:
                seed_security_defaults(setup)
                suffix = f'V2{iteration}{uuid4().hex[:5]}'
                company = create_company(
                    setup,
                    CompanyCreate(code=f'PMR{suffix}', name=f'PM Rev Co {suffix}', number_prefix=f'P{iteration}'),
                )
                cat = setup.scalar(
                    select(models.AssetCategory).where(
                        models.AssetCategory.company_id == company.id,
                        models.AssetCategory.code == 'LAPTOP',
                    )
                )
                supplier = models.Supplier(company_id=company.id, code=f'SUP-{suffix}', name='PM Rev Supplier')
                admin = models.User(
                    email=f'pmr-admin-{suffix}@example.invalid',
                    password_hash=password_hasher.hash('Correct-Horse-42!'),
                    is_active=True,
                )
                setup.add_all([supplier, admin])
                setup.flush()
                role_admin = setup.scalar(
                    select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'company_administrator')
                )
                setup.add(models.CompanyMembership(company_id=company.id, user_id=admin.id, role_id=role_admin.id, status='active'))
                setup.flush()

                po = models.PurchaseOrder(
                    company_id=company.id,
                    supplier_id=supplier.id,
                    order_number=f'PO-{suffix}',
                    status='open',
                    ordered_date=date.today(),
                )
                setup.add(po)
                setup.flush()
                po_line = models.PurchaseOrderLine(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    category_id=cat.id,
                    description='Dual PM Race Asset',
                    quantity_ordered=2,
                    unit_cost=500.0,
                )
                setup.add(po_line)
                setup.flush()

                grn = receive_goods(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    payload=GoodsReceiptCreate(
                        received_date=date.today(),
                        lines=[GoodsReceiptLineCreate(
                            purchase_order_line_id=po_line.id,
                            quantity_received=2,
                            serial_numbers=[f'SN-{suffix}-1', f'SN-{suffix}-2'],
                        )],
                    ),
                    db=setup,
                    actor=CurrentActor(user=admin, session=None),
                )
                asset_ids_sorted = sorted([a.id for a in grn.lines[0].assets])
                asset_lo_id, asset_hi_id = asset_ids_sorted[0], asset_ids_sorted[1]

                plan = models.PreventiveMaintenancePlan(
                    company_id=company.id,
                    plan_reference=f'PMP-{suffix}',
                    title='Reverse Order Race Plan',
                    maintenance_type='preventive_service',
                    recurrence_type='monthly',
                    effective_start_date=date.today() - timedelta(days=5),
                    status='active',
                    priority='normal',
                    created_by_id=admin.id,
                )
                setup.add(plan)
                setup.flush()
                # Deliberately schedule asset_hi EARLIER than asset_lo to test V2-01 Asset.id ASC lock order
                setup.add_all([
                    models.PreventiveMaintenanceSchedule(
                        company_id=company.id,
                        plan_id=plan.id,
                        asset_id=asset_hi_id,
                        scheduled_date=date.today() - timedelta(days=2),
                        due_date=date.today() - timedelta(days=2),
                        status='scheduled',
                    ),
                    models.PreventiveMaintenanceSchedule(
                        company_id=company.id,
                        plan_id=plan.id,
                        asset_id=asset_lo_id,
                        scheduled_date=date.today() - timedelta(days=1),
                        due_date=date.today() - timedelta(days=1),
                        status='scheduled',
                    ),
                ])
                setup.commit()

                company_id, admin_id = company.id, admin.id
                grn_id, grn_line_id = grn.id, grn.lines[0].id
            finally:
                setup.close()

            barrier = threading.Barrier(2)

            def run_pm():
                with sessions() as s:
                    barrier.wait(timeout=10)
                    orders = PreventiveMaintenanceService.generate_due_work_orders(
                        s, company_id=company_id, actor_id=admin_id, target_date=date.today()
                    )
                    s.commit()
                    return ('PM_OK', len(orders))

            def run_reverse():
                with sessions() as s:
                    actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
                    barrier.wait(timeout=10)
                    try:
                        reverse_goods_receipt(
                            company_id=company_id,
                            goods_receipt_id=grn_id,
                            payload=GoodsReceiptReversalCreate(
                                reason=f'PM vs Rev {iteration}',
                                lines=[ReversalLineItem(
                                    goods_receipt_line_id=grn_line_id,
                                    asset_ids=[asset_lo_id, asset_hi_id],
                                )],
                            ),
                            db=s,
                            actor=actor,
                        )
                        return ('REV_OK',)
                    except HTTPException as exc:
                        s.rollback()
                        return ('REV_ERR', exc.status_code)

            with ThreadPoolExecutor(max_workers=2) as executor:
                fp = executor.submit(run_pm)
                fr = executor.submit(run_reverse)
                rp = fp.result(timeout=20)
                rr = fr.result(timeout=20)

            assert rp[0] == 'PM_OK'
            if rr[0] == 'REV_OK':
                # Reversal won: PM must have skipped both reversed assets
                assert rp[1] == 0, f'iter {iteration}: PM generated WOs on reversed assets: rp={rp}, rr={rr}'
            else:
                # PM won: Reversal must be rejected 409 due to open maintenance
                assert rr == ('REV_ERR', 409) and rp[1] == 2, f'iter {iteration}: rp={rp}, rr={rr}'
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 concurrency tests',
)
def test_pg16_c4_start_usage_vs_reverse_goods_receipt_serialized():
    """C4-02: 5-iteration barrier-synchronized race between start_asset_usage() (now locking
    Asset FOR NO KEY UPDATE) and reverse_goods_receipt(). Guarantees zero deadlocks and prevents
    creating active department usage on a reversed asset."""
    from app.api.v1.routes.assets import start_asset_usage
    from app.api.v1.routes.procurement import receive_goods, reverse_goods_receipt
    from app.authentication import password_hasher
    from app.schemas import (
        GoodsReceiptCreate,
        GoodsReceiptLineCreate,
        GoodsReceiptReversalCreate,
        ReversalLineItem,
        UsageCreate,
    )

    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        for iteration in range(5):
            setup = sessions()
            try:
                seed_security_defaults(setup)
                suffix = f'U{iteration}{uuid4().hex[:5]}'
                company = create_company(
                    setup,
                    CompanyCreate(code=f'USG{suffix}', name=f'Usage Race Co {suffix}', number_prefix=f'U{iteration}'),
                )
                cat = setup.scalar(
                    select(models.AssetCategory).where(
                        models.AssetCategory.company_id == company.id,
                        models.AssetCategory.code == 'LAPTOP',
                    )
                )
                dept = models.Department(company_id=company.id, code=f'DPT-{suffix}', name='Engineering', is_active=True)
                supplier = models.Supplier(company_id=company.id, code=f'SUP-{suffix}', name='Usage Supplier')
                admin = models.User(
                    email=f'usg-admin-{suffix}@example.invalid',
                    password_hash=password_hasher.hash('Correct-Horse-42!'),
                    is_active=True,
                )
                setup.add_all([dept, supplier, admin])
                setup.flush()
                role_admin = setup.scalar(
                    select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'company_administrator')
                )
                setup.add(models.CompanyMembership(company_id=company.id, user_id=admin.id, role_id=role_admin.id, status='active'))
                setup.flush()

                po = models.PurchaseOrder(
                    company_id=company.id,
                    supplier_id=supplier.id,
                    order_number=f'PO-{suffix}',
                    status='open',
                    ordered_date=date.today(),
                )
                setup.add(po)
                setup.flush()
                po_line = models.PurchaseOrderLine(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    category_id=cat.id,
                    description='Usage Race Laptop',
                    quantity_ordered=1,
                    unit_cost=900.0,
                )
                setup.add(po_line)
                setup.flush()

                grn = receive_goods(
                    company_id=company.id,
                    purchase_order_id=po.id,
                    payload=GoodsReceiptCreate(
                        received_date=date.today(),
                        lines=[GoodsReceiptLineCreate(
                            purchase_order_line_id=po_line.id,
                            quantity_received=1,
                            serial_numbers=[f'SN-{suffix}'],
                        )],
                    ),
                    db=setup,
                    actor=CurrentActor(user=admin, session=None),
                )
                setup.commit()

                company_id, admin_id, dept_id = company.id, admin.id, dept.id
                asset_id = grn.lines[0].assets[0].id
                grn_id, grn_line_id = grn.id, grn.lines[0].id
            finally:
                setup.close()

            barrier = threading.Barrier(2)

            def run_usage():
                with sessions() as s:
                    actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
                    barrier.wait(timeout=10)
                    try:
                        start_asset_usage(
                            company_id=company_id,
                            asset_id=asset_id,
                            payload=UsageCreate(department_id=dept_id, purpose='Lab test'),
                            actor=actor,
                            db=s,
                        )
                        return ('USAGE_OK',)
                    except HTTPException as exc:
                        s.rollback()
                        return ('USAGE_ERR', exc.status_code)

            def run_reverse():
                with sessions() as s:
                    actor = CurrentActor(user=s.get(models.User, admin_id), session=None)
                    barrier.wait(timeout=10)
                    try:
                        reverse_goods_receipt(
                            company_id=company_id,
                            goods_receipt_id=grn_id,
                            payload=GoodsReceiptReversalCreate(
                                reason=f'Usage vs Rev {iteration}',
                                lines=[ReversalLineItem(goods_receipt_line_id=grn_line_id, asset_ids=[asset_id])],
                            ),
                            db=s,
                            actor=actor,
                        )
                        return ('REV_OK',)
                    except HTTPException as exc:
                        s.rollback()
                        return ('REV_ERR', exc.status_code)

            with ThreadPoolExecutor(max_workers=2) as executor:
                fu = executor.submit(run_usage)
                fr = executor.submit(run_reverse)
                ru = fu.result(timeout=20)
                rr = fr.result(timeout=20)

            with sessions() as verify:
                a = verify.get(models.Asset, asset_id)
                usages = verify.scalars(
                    select(models.AssetDepartmentUsage).where(models.AssetDepartmentUsage.asset_id == asset_id)
                ).all()
                hist_seqs = verify.scalars(
                    select(models.AssetHistory.lifecycle_seq).where(models.AssetHistory.asset_id == asset_id)
                ).all()
                assert all(seq is not None for seq in hist_seqs)
                assert len(hist_seqs) == len(set(hist_seqs))
                if ru[0] == 'USAGE_ERR':
                    assert ru[1] == 409 and rr[0] == 'REV_OK'
                    assert a.status == 'reversed' and len(usages) == 0
                else:
                    assert ru[0] == 'USAGE_OK' and len(usages) == 1
    finally:
        engine.dispose()


def test_c5_child_tables_reject_null_zero_negative_and_duplicate_lifecycle_seq(client, db_session):
    """Stage C5: All four lifecycle child tables must reject NULL, 0, -1, and duplicate
    (company_id, asset_id, lifecycle_seq) values with IntegrityError."""
    from datetime import datetime, timezone
    from app.authentication import password_hasher

    company, asset, actor, grr, grr_line = _setup_dispatched_goods_return(client, db_session, 'C5NEG')
    admin = actor.user
    role_ro = db_session.scalar(
        select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'read_only_user')
    )
    recipient = models.User(
        email='c5-neg-recip@example.invalid',
        password_hash=password_hasher.hash('Correct-Horse-42!'),
        is_active=True,
    )
    db_session.add(recipient)
    db_session.flush()
    db_session.add(
        models.CompanyMembership(
            company_id=company.id,
            user_id=recipient.id,
            role_id=role_ro.id,
            status='active',
        )
    )
    db_session.commit()

    # Create a real warehouse receipt so wr_line exists (and shares seq with AssetHistory per V2-02)
    wr = create_warehouse_receipt(
        db_session,
        company_id=company.id,
        return_id=grr.id,
        payload=GoodsReturnWarehouseReceiptCreate(
            receipt_date=date(2026, 11, 4),
            reason='Returned to warehouse',
            lines=[GoodsReturnWarehouseReceiptLineCreate(goods_return_line_id=grr_line.id)],
        ),
        actor=actor,
    )
    db_session.commit()
    wr_line = db_session.scalar(
        select(models.GoodsReturnWarehouseReceiptLine).where(
            models.GoodsReturnWarehouseReceiptLine.warehouse_receipt_id == wr.id
        )
    )
    assert wr_line is not None
    existing_wr_seq = wr_line.lifecycle_seq

    # Seed one valid AssetAssignment (returned) and one MaintenanceRequest for duplicate tests
    asg_seq = next_asset_lifecycle_seq(db_session, asset)
    db_session.add(
        models.AssetAssignment(
            id=uuid4(),
            company_id=company.id,
            asset_id=asset.id,
            recipient_id=recipient.id,
            effective_date=date(2026, 11, 5),
            status='returned',
            ended_at=datetime.now(timezone.utc),
            lifecycle_seq=asg_seq,
        )
    )
    maint_seq = next_asset_lifecycle_seq(db_session, asset)
    db_session.add(
        models.MaintenanceRequest(
            id=uuid4(),
            company_id=company.id,
            asset_id=asset.id,
            requester_id=admin.id,
            title='Valid C5 maint',
            issue_description='Baseline',
            priority='normal',
            status='open',
            reported_date=date(2026, 11, 5),
            lifecycle_seq=maint_seq,
        )
    )
    db_session.commit()

    # 1. AssetHistory: NULL, 0, -1, duplicate
    for bad_seq in (None, 0, -1, existing_wr_seq):
        db_session.add(
            models.AssetHistory(
                company_id=company.id,
                asset_id=asset.id,
                event_type='updated',
                field_name='notes',
                old_value=None,
                new_value='bad',
                lifecycle_seq=bad_seq,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # 2. AssetAssignment: NULL, 0, -1, duplicate
    for bad_seq in (None, 0, -1, asg_seq):
        db_session.add(
            models.AssetAssignment(
                id=uuid4(),
                company_id=company.id,
                asset_id=asset.id,
                recipient_id=recipient.id,
                effective_date=date(2026, 11, 6),
                status='returned',
                ended_at=datetime.now(timezone.utc),
                lifecycle_seq=bad_seq,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # 3. MaintenanceRequest: NULL, 0, -1, duplicate
    for bad_seq in (None, 0, -1, maint_seq):
        db_session.add(
            models.MaintenanceRequest(
                id=uuid4(),
                company_id=company.id,
                asset_id=asset.id,
                requester_id=admin.id,
                title='Bad C5 maint',
                issue_description='Invalid seq',
                priority='normal',
                status='open',
                reported_date=date(2026, 11, 6),
                lifecycle_seq=bad_seq,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()

    # 4. GoodsReturnWarehouseReceiptLine: NULL, 0, -1, duplicate
    # Use is_corrected=True to bypass uq_gr_wr_lines_return_line so lifecycle_seq constraints are isolated
    for bad_seq in (None, 0, -1, existing_wr_seq):
        db_session.add(
            models.GoodsReturnWarehouseReceiptLine(
                id=uuid4(),
                company_id=company.id,
                warehouse_receipt_id=wr.id,
                goods_return_id=grr.id,
                goods_return_line_id=grr_line.id,
                asset_id=asset.id,
                condition_on_return='intact',
                is_corrected=True,
                lifecycle_seq=bad_seq,
            )
        )
        with pytest.raises(IntegrityError):
            db_session.flush()
        db_session.rollback()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 C5 trigger and migration tests',
)
def test_pg16_c5_trigger_immutability_and_v2_04_function_parity():
    """Stage C5 (V2-04): Verify direct UPDATE of goods_return_warehouse_receipt_lines.lifecycle_seq
    is unconditionally blocked by trg_fn_prevent_warehouse_receipt_mutation(), and pg_get_functiondef()
    matches byte-for-byte between the freshly Alembic-migrated trigger and
    conftest.install_postgresql_triggers()."""
    import subprocess
    import sys
    from pathlib import Path
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from tests.conftest import install_postgresql_triggers

    db_url = os.environ['TEST_DATABASE_URL']
    backend_dir = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'DATABASE_URL': db_url}

    def run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, '-m', 'alembic', *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
        )

    # Guarantee the DB function is installed by Alembic (never stale from an earlier conftest call)
    r_down = run_alembic('downgrade', '20261217_lifecycle_seq_backfill')
    assert r_down.returncode == 0, f'Downgrade failed:\n{r_down.stdout}\n{r_down.stderr}'
    r_up = run_alembic('upgrade', '20261219_lifecycle_seq_strict')
    assert r_up.returncode == 0, f'Upgrade failed:\n{r_up.stdout}\n{r_up.stderr}'

    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            alembic_fn_def = conn.execute(
                text("SELECT pg_get_functiondef('trg_fn_prevent_warehouse_receipt_mutation()'::regprocedure)")
            ).scalar_one()

        install_postgresql_triggers(engine)
        with engine.connect() as conn:
            conftest_fn_def = conn.execute(
                text("SELECT pg_get_functiondef('trg_fn_prevent_warehouse_receipt_mutation()'::regprocedure)")
            ).scalar_one()

        assert alembic_fn_def.strip() == conftest_fn_def.strip(), (
            f'V2-04 trigger parity mismatch!\nAlembic:\n{alembic_fn_def}\n\nconftest.py:\n{conftest_fn_def}'
        )
        assert 'lifecycle_seq' in alembic_fn_def

        # Unconditionally seed a real GoodsReturnWarehouseReceiptLine in a rolled-back transaction
        # and verify direct SQL UPDATE of lifecycle_seq is blocked by the immutability trigger.
        sfx = uuid4().hex[:6]
        co_id, cat_id, sup_id, user_id = uuid4(), uuid4(), uuid4(), uuid4()
        asset_id, po_id, pol_id, grn_id, grnl_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        rev_id, revl_id, reva_id, grr_id, grrl_id = uuid4(), uuid4(), uuid4(), uuid4(), uuid4()
        wr_id, wrl_id = uuid4(), uuid4()

        with engine.connect() as conn:
            outer_tx = conn.begin()
            try:
                conn.execute(
                    text(
                        "INSERT INTO companies (id, code, name, reference_number, is_active) "
                        "VALUES (:id, :code, :name, :ref, TRUE)"
                    ),
                    {'id': co_id, 'code': f'C5T{sfx}', 'name': f'C5 Trig {sfx}', 'ref': f'CMP-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO asset_categories (id, company_id, code, name, is_active) "
                        "VALUES (:id, :co_id, :code, 'C5 Cat', TRUE)"
                    ),
                    {'id': cat_id, 'co_id': co_id, 'code': f'CAT-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO suppliers (id, company_id, code, name, is_active) "
                        "VALUES (:id, :co_id, :code, 'C5 Sup', TRUE)"
                    ),
                    {'id': sup_id, 'co_id': co_id, 'code': f'SUP-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO users (id, email, password_hash, is_active) "
                        "VALUES (:id, :email, 'hash-unused', TRUE)"
                    ),
                    {'id': user_id, 'email': f'c5trig-{sfx}@example.invalid'},
                )
                conn.execute(
                    text(
                        "INSERT INTO assets (id, company_id, category_id, asset_number, status, lifecycle_seq) "
                        "VALUES (:id, :co_id, :cat_id, :anum, 'reversed', 1)"
                    ),
                    {'id': asset_id, 'co_id': co_id, 'cat_id': cat_id, 'anum': f'C5T-AST-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO purchase_orders (id, company_id, supplier_id, order_number, status, ordered_date) "
                        "VALUES (:id, :co_id, :sup_id, :num, 'received', DATE '2026-11-01')"
                    ),
                    {'id': po_id, 'co_id': co_id, 'sup_id': sup_id, 'num': f'C5T-PO-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO purchase_order_lines "
                        "(id, company_id, purchase_order_id, category_id, description, quantity_ordered, unit_cost) "
                        "VALUES (:id, :co_id, :po_id, :cat_id, 'C5 Item', 1, 100.00)"
                    ),
                    {'id': pol_id, 'co_id': co_id, 'po_id': po_id, 'cat_id': cat_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_receipts "
                        "(id, company_id, purchase_order_id, receipt_number, received_date, status) "
                        "VALUES (:id, :co_id, :po_id, :num, DATE '2026-11-02', 'reversed')"
                    ),
                    {'id': grn_id, 'co_id': co_id, 'po_id': po_id, 'num': f'C5T-GRN-{sfx}'},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_receipt_lines "
                        "(id, company_id, goods_receipt_id, purchase_order_id, purchase_order_line_id, "
                        "quantity_received, quantity_rejected, quantity_reversed) "
                        "VALUES (:id, :co_id, :grn_id, :po_id, :pol_id, 1, 0, 1)"
                    ),
                    {'id': grnl_id, 'co_id': co_id, 'grn_id': grn_id, 'po_id': po_id, 'pol_id': pol_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_receipt_reversals "
                        "(id, company_id, goods_receipt_id, purchase_order_id, reversal_reference, reason, reversed_by_id) "
                        "VALUES (:id, :co_id, :grn_id, :po_id, :ref, 'Defective', :uid)"
                    ),
                    {'id': rev_id, 'co_id': co_id, 'grn_id': grn_id, 'po_id': po_id, 'ref': f'C5T-REV-{sfx}', 'uid': user_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_receipt_reversal_lines "
                        "(id, company_id, reversal_id, goods_receipt_line_id, purchase_order_line_id, quantity_reversed) "
                        "VALUES (:id, :co_id, :rev_id, :grnl_id, :pol_id, 1)"
                    ),
                    {'id': revl_id, 'co_id': co_id, 'rev_id': rev_id, 'grnl_id': grnl_id, 'pol_id': pol_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_receipt_reversal_assets "
                        "(id, company_id, reversal_id, reversal_line_id, goods_receipt_line_id, asset_id, asset_number) "
                        "VALUES (:id, :co_id, :rev_id, :revl_id, :grnl_id, :aid, :anum)"
                    ),
                    {
                        'id': reva_id,
                        'co_id': co_id,
                        'rev_id': rev_id,
                        'revl_id': revl_id,
                        'grnl_id': grnl_id,
                        'aid': asset_id,
                        'anum': f'C5T-AST-{sfx}',
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_returns "
                        "(id, company_id, goods_receipt_reversal_id, original_goods_receipt_id, purchase_order_id, "
                        "supplier_id, return_number, status, return_date, return_reason, created_by_id) "
                        "VALUES (:id, :co_id, :rev_id, :grn_id, :po_id, :sup_id, :num, 'returned_to_warehouse', "
                        "DATE '2026-11-05', 'Vendor return', :uid)"
                    ),
                    {
                        'id': grr_id,
                        'co_id': co_id,
                        'rev_id': rev_id,
                        'grn_id': grn_id,
                        'po_id': po_id,
                        'sup_id': sup_id,
                        'num': f'C5T-GRR-{sfx}',
                        'uid': user_id,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_return_lines "
                        "(id, company_id, goods_return_id, goods_receipt_reversal_id, goods_receipt_reversal_asset_id, "
                        "goods_receipt_reversal_line_id, goods_receipt_line_id, asset_id, return_condition) "
                        "VALUES (:id, :co_id, :grr_id, :rev_id, :reva_id, :revl_id, :grnl_id, :aid, 'defective')"
                    ),
                    {
                        'id': grrl_id,
                        'co_id': co_id,
                        'grr_id': grr_id,
                        'rev_id': rev_id,
                        'reva_id': reva_id,
                        'revl_id': revl_id,
                        'grnl_id': grnl_id,
                        'aid': asset_id,
                    },
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_return_warehouse_receipts "
                        "(id, company_id, goods_return_id, receipt_number, receipt_date, received_by_id, reason) "
                        "VALUES (:id, :co_id, :grr_id, :num, DATE '2026-11-06', :uid, 'Carrier return')"
                    ),
                    {'id': wr_id, 'co_id': co_id, 'grr_id': grr_id, 'num': f'WR-C5T-{sfx}', 'uid': user_id},
                )
                conn.execute(
                    text(
                        "INSERT INTO goods_return_warehouse_receipt_lines "
                        "(id, company_id, warehouse_receipt_id, goods_return_id, goods_return_line_id, "
                        "asset_id, lifecycle_seq) "
                        "VALUES (:id, :co_id, :wr_id, :grr_id, :grrl_id, :aid, 1)"
                    ),
                    {
                        'id': wrl_id,
                        'co_id': co_id,
                        'wr_id': wr_id,
                        'grr_id': grr_id,
                        'grrl_id': grrl_id,
                        'aid': asset_id,
                    },
                )

                # Direct SQL UPDATE of lifecycle_seq MUST be rejected by the trigger
                sp = conn.begin_nested()
                with pytest.raises(DBAPIError) as exc_info:
                    conn.execute(
                        text(
                            'UPDATE goods_return_warehouse_receipt_lines '
                            'SET lifecycle_seq = 999 WHERE id = :lid'
                        ),
                        {'lid': wrl_id},
                    )
                assert 'immutable' in str(exc_info.value).lower()
                sp.rollback()
            finally:
                outer_tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 C5 migration tests',
)
def test_pg16_c5_migration_upgrade_downgrade_upgrade_and_preflight():
    """Stage C5: Verify upgrade -> downgrade -> pre-flight fail-fast guard (NULL, <= 0, duplicate)
    -> cleanup -> re-upgrade round-trip on a disposable PostgreSQL 16 database."""
    import subprocess
    import sys
    from pathlib import Path
    from sqlalchemy import text

    db_url = os.environ['TEST_DATABASE_URL']
    backend_dir = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'DATABASE_URL': db_url}

    def run_alembic(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, '-m', 'alembic', *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
        )

    c5_constraint_query = text(
        "SELECT conname FROM pg_constraint WHERE conname IN ("
        "'ck_asset_history_lifecycle_seq_positive', "
        "'ck_asset_assignments_lifecycle_seq_positive', "
        "'ck_gr_wr_lines_lifecycle_seq_positive', "
        "'ck_maint_requests_lifecycle_seq_positive', "
        "'uq_asset_history_company_asset_seq', "
        "'uq_asset_assignments_company_asset_seq', "
        "'uq_gr_wr_lines_company_asset_seq', "
        "'uq_maint_requests_company_asset_seq')"
    )
    nullable_query = text(
        "SELECT table_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = 'public' AND column_name = 'lifecycle_seq' AND table_name IN ("
        "'asset_history', 'asset_assignments', "
        "'goods_return_warehouse_receipt_lines', 'maintenance_requests')"
    )

    # 1. Downgrade from head (C5) to C2
    r_down = run_alembic('downgrade', '20261217_lifecycle_seq_backfill')
    assert r_down.returncode == 0, f'Downgrade failed:\n{r_down.stdout}\n{r_down.stderr}'

    # 2. Verify nullable=YES (all 4 tables), 0 C5 constraints, and trigger reverted to pre-C5
    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            nullables = dict(conn.execute(nullable_query).all())
            assert len(nullables) == 4, f'Expected 4 child tables, found: {nullables}'
            assert all(v == 'YES' for v in nullables.values()), f'Expected YES after downgrade: {nullables}'

            down_constraints = {row[0] for row in conn.execute(c5_constraint_query).all()}
            assert len(down_constraints) == 0, f'Expected 0 C5 constraints after downgrade, found {down_constraints}'

            pre_c5_fn = conn.execute(
                text("SELECT pg_get_functiondef('trg_fn_prevent_warehouse_receipt_mutation()'::regprocedure)")
            ).scalar_one()
            assert 'lifecycle_seq' not in pre_c5_fn, 'Downgrade did not revert trigger function to pre-C5'
    finally:
        engine.dispose()

    # 3. Exercise _validate_preflight() fail-fast guard with NULL, <= 0, and duplicate rows at C2
    sfx = uuid4().hex[:6]
    co_id, cat_id, asset_id = uuid4(), uuid4(), uuid4()
    h_null_id, h_zero_id, h_dup1_id, h_dup2_id = uuid4(), uuid4(), uuid4(), uuid4()

    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO companies (id, code, name, reference_number, is_active) "
                    "VALUES (:id, :code, :name, :ref, TRUE)"
                ),
                {'id': co_id, 'code': f'C5P{sfx}', 'name': f'C5 Preflight {sfx}', 'ref': f'CMP-P{sfx}'},
            )
            conn.execute(
                text(
                    "INSERT INTO asset_categories (id, company_id, code, name, is_active) "
                    "VALUES (:id, :co_id, :code, 'C5 PF Cat', TRUE)"
                ),
                {'id': cat_id, 'co_id': co_id, 'code': f'PF-{sfx}'},
            )
            conn.execute(
                text(
                    "INSERT INTO assets (id, company_id, category_id, asset_number, status, lifecycle_seq) "
                    "VALUES (:id, :co_id, :cat_id, :anum, 'in_stock', 42)"
                ),
                {'id': asset_id, 'co_id': co_id, 'cat_id': cat_id, 'anum': f'C5PF-AST-{sfx}'},
            )
            conn.execute(
                text(
                    "INSERT INTO asset_history (id, company_id, asset_id, event_type, occurred_at, lifecycle_seq) VALUES "
                    "(:h_null, :co_id, :aid, 'updated', NOW(), NULL), "
                    "(:h_zero, :co_id, :aid, 'updated', NOW(), 0), "
                    "(:h_dup1, :co_id, :aid, 'updated', NOW(), 42), "
                    "(:h_dup2, :co_id, :aid, 'updated', NOW(), 42)"
                ),
                {
                    'h_null': h_null_id,
                    'h_zero': h_zero_id,
                    'h_dup1': h_dup1_id,
                    'h_dup2': h_dup2_id,
                    'co_id': co_id,
                    'aid': asset_id,
                },
            )

        try:
            r_fail = run_alembic('upgrade', '20261219_lifecycle_seq_strict')
            combined_out = f'{r_fail.stdout}\n{r_fail.stderr}'
            assert r_fail.returncode != 0, 'Pre-flight guard MUST fail on NULL / <= 0 / duplicate rows'
            assert 'Stage C5 pre-flight validation failed' in combined_out, combined_out
            assert 'NULL lifecycle_seq' in combined_out, combined_out
            assert 'lifecycle_seq <= 0' in combined_out, combined_out
            assert 'duplicate (company_id, asset_id, lifecycle_seq)' in combined_out, combined_out

            # Verify zero silent data mutation and alembic_version stayed at C2
            with engine.connect() as conn:
                rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
                assert rev == '20261217_lifecycle_seq_backfill'
                rows = dict(
                    conn.execute(
                        text('SELECT id, lifecycle_seq FROM asset_history WHERE asset_id = :aid'),
                        {'aid': asset_id},
                    ).all()
                )
                assert rows[h_null_id] is None
                assert rows[h_zero_id] == 0
                assert rows[h_dup1_id] == 42 and rows[h_dup2_id] == 42
        finally:
            with engine.begin() as conn:
                conn.execute(text('DELETE FROM asset_history WHERE asset_id = :aid'), {'aid': asset_id})
                conn.execute(text('DELETE FROM assets WHERE id = :aid'), {'aid': asset_id})
                conn.execute(text('DELETE FROM asset_categories WHERE id = :cid'), {'cid': cat_id})
                conn.execute(text('DELETE FROM companies WHERE id = :co_id'), {'co_id': co_id})
    finally:
        engine.dispose()

    # 4. Re-upgrade to C5 head after invalid rows are removed
    r_up = run_alembic('upgrade', '20261219_lifecycle_seq_strict')
    assert r_up.returncode == 0, f'Re-upgrade failed:\n{r_up.stdout}\n{r_up.stderr}'

    # 5. Verify NOT NULL (all 4 tables), 4 CHECK, 4 UNIQUE constraints, and C5 trigger on PG16
    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            nullables = dict(conn.execute(nullable_query).all())
            assert len(nullables) == 4, f'Expected 4 child tables, found: {nullables}'
            assert all(v == 'NO' for v in nullables.values()), f'Expected NO after C5 upgrade: {nullables}'

            constraints = {row[0] for row in conn.execute(c5_constraint_query).all()}
            assert len(constraints) == 8, f'Expected all 8 C5 constraints, found {constraints}'

            post_c5_fn = conn.execute(
                text("SELECT pg_get_functiondef('trg_fn_prevent_warehouse_receipt_mutation()'::regprocedure)")
            ).scalar_one()
            assert 'lifecycle_seq' in post_c5_fn
    finally:
        engine.dispose()
