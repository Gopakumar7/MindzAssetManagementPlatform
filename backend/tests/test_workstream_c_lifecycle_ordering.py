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

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import models
from app.database import Base
from app.schemas import AssetCreate, CompanyCreate
from app.security_seed import seed_security_defaults
from app.services import create_asset, create_company, next_asset_lifecycle_seq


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
    assert asset.lifecycle_seq == 0

    s1 = next_asset_lifecycle_seq(db_session, asset)
    s2 = next_asset_lifecycle_seq(db_session, asset)
    s3 = next_asset_lifecycle_seq(db_session, asset)
    assert (s1, s2, s3) == (1, 2, 3)
    assert asset.lifecycle_seq == 3

    db_session.commit()
    db_session.expire_all()
    refreshed = db_session.get(models.Asset, asset.id)
    assert refreshed is not None
    assert refreshed.lifecycle_seq == 3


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
    assert seq == 1
    assert asset.lifecycle_seq == 1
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
    assert asset.lifecycle_seq == 0

    assert next_asset_lifecycle_seq(db_session, asset) == 1
    assert next_asset_lifecycle_seq(db_session, asset) == 2
    db_session.rollback()

    reloaded = db_session.get(models.Asset, asset_id)
    assert reloaded is not None
    assert reloaded.lifecycle_seq == 0

    # Retry starts cleanly at 1 with zero gaps
    assert next_asset_lifecycle_seq(db_session, reloaded) == 1
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.Asset, asset_id).lifecycle_seq == 1


def test_allocator_savepoint_rollback_and_v2_03_expire_recovery(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'SVP1')
    assert next_asset_lifecycle_seq(db_session, asset) == 1

    with pytest.raises(RuntimeError, match='Simulated savepoint abort'):
        with db_session.begin_nested():
            assert next_asset_lifecycle_seq(db_session, asset) == 2
            raise RuntimeError('Simulated savepoint abort')

    # V2-03: Expire lifecycle_seq after caught savepoint rollback when outer tx continues
    db_session.expire(asset, ['lifecycle_seq'])
    assert asset.lifecycle_seq == 1

    # Continuing outer transaction allocates 2 (zero gap)
    assert next_asset_lifecycle_seq(db_session, asset) == 2
    db_session.commit()
    db_session.expire_all()
    assert db_session.get(models.Asset, asset.id).lifecycle_seq == 2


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


def test_asset_lifecycle_seq_non_negative_check_and_nullable_child_columns(client, db_session):
    _, _, asset = _create_company_and_asset(db_session, 'CHK1')

    # Child table columns must remain temporarily nullable in Stage C1
    for cls in (
        models.AssetHistory,
        models.AssetAssignment,
        models.GoodsReturnWarehouseReceiptLine,
        models.MaintenanceRequest,
    ):
        col = cls.__table__.c['lifecycle_seq']
        assert col.nullable is True, f'{cls.__name__}.lifecycle_seq must be temporarily nullable in Stage C1'

    # Existing AssetHistory created by create_asset() still works with lifecycle_seq=None in C1
    hist = db_session.scalar(
        select(models.AssetHistory).where(models.AssetHistory.asset_id == asset.id)
    )
    assert hist is not None
    assert hist.lifecycle_seq is None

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

        assert sorted(results) == [1, 2, 3, 4, 5, 6, 7, 8]
        with sessions() as verify:
            final_asset = verify.get(models.Asset, asset_id)
            assert final_asset is not None
            assert final_asset.lifecycle_seq == 8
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
            assert f_b.result(timeout=15) == 1
            assert f_a.result(timeout=15) == 1
    finally:
        setup.close()
        engine.dispose()
