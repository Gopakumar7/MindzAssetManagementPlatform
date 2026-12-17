"""Workstream C — Stage C2 Migration & Unified Backfill Verification (Disposable PostgreSQL 16).

Covers all 10 required migration validation scenarios:
1. Upgrade from predecessor revision `20261211_membership_site_scopes` to `20261217_asset_lifecycle_seq_backfill`.
2. Multiple lifecycle record types on the same asset (including subsequent MaintenanceRequest with no AssetHistory).
3. Deterministic sequence allocation when timestamps tie across all record types.
4. Multiple assets with independent lifecycle sequences.
5. Receipt/history 1:1 paired records.
6. Receipt/history count mismatch (V2-02 fallback to unpaired UNION ALL placement).
7. Assets with no lifecycle records (`assets.lifecycle_seq == 0`).
8. Empty lifecycle tables (`upgrade -> downgrade -> upgrade`).
9. Migration downgrade and deterministic re-upgrade parity.
10. Post-migration SQL integrity queries (no NULLs, no duplicates, exact counter alignment, business data intact).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.core.config import settings


BACKEND_DIR = Path(__file__).resolve().parents[1]
PREDECESSOR_REV = '20261211_membership_site_scopes'
C2_REV = '20261217_lifecycle_seq_backfill'


def _require_disposable_pg_url() -> str:
    url = os.environ.get('TEST_DATABASE_URL')
    if not url:
        pytest.skip('set TEST_DATABASE_URL to a disposable PostgreSQL 16 database to run Stage C2 migration tests')
    parsed = make_url(url)
    if not parsed.drivername.startswith('postgresql'):
        pytest.skip('Stage C2 migration backfill test requires PostgreSQL 16')
    if parsed == make_url(settings.database_url) or parsed.database == 'mindzen':
        raise RuntimeError(
            f'SAFETY ABORT: Refusing to run destructive migration tests against non-disposable DB {parsed.database!r}'
        )
    return url


def _run_alembic(db_url: str, *args: str) -> str:
    env = os.environ.copy()
    env['DATABASE_URL'] = db_url
    env['PYTHONPATH'] = str(BACKEND_DIR)
    proc = subprocess.run(
        [sys.executable, '-m', 'alembic', *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, (
        f'alembic {" ".join(args)} failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    )
    return proc.stdout + proc.stderr


def _reset_public_schema(db_url: str) -> None:
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('DROP SCHEMA public CASCADE; CREATE SCHEMA public;'))
    finally:
        engine.dispose()


def test_c2_migration_empty_database_upgrade_downgrade_reupgrade():
    """Scenario 8: Empty lifecycle tables upgrade, downgrade, and re-upgrade cleanly."""
    db_url = _require_disposable_pg_url()
    _reset_public_schema(db_url)

    _run_alembic(db_url, 'upgrade', PREDECESSOR_REV)
    _run_alembic(db_url, 'upgrade', C2_REV)

    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == C2_REV
            cols = conn.execute(
                text(
                    """
                    SELECT table_name, is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND column_name = 'lifecycle_seq'
                    ORDER BY table_name
                    """
                )
            ).all()
            assert cols == [
                ('asset_assignments', 'YES'),
                ('asset_history', 'YES'),
                ('assets', 'NO'),
                ('goods_return_warehouse_receipt_lines', 'YES'),
                ('maintenance_requests', 'YES'),
            ]
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', PREDECESSOR_REV)
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == PREDECESSOR_REV
            remaining = conn.execute(
                text(
                    """
                    SELECT COUNT(*) FROM information_schema.columns
                    WHERE table_schema = 'public' AND column_name = 'lifecycle_seq'
                    """
                )
            ).scalar_one()
            assert remaining == 0
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', C2_REV)


def test_c2_unified_backfill_pairing_ties_mismatch_empty_and_integrity():
    """Scenarios 1-7, 9-10: Full multi-asset backfill, V2-02 mismatch fallback, integrity & downgrade/re-upgrade."""
    db_url = _require_disposable_pg_url()
    _reset_public_schema(db_url)
    _run_alembic(db_url, 'upgrade', PREDECESSOR_REV)

    co_id = uuid4()
    cat_id = uuid4()
    sup_id = uuid4()
    user_id = uuid4()
    role_id = uuid4()
    po_id = uuid4()
    po_line_id = uuid4()
    grn_id = uuid4()
    grn_line_id = uuid4()
    rev_id = uuid4()
    rev_line_id = uuid4()
    grr_id = uuid4()
    wr_id = uuid4()

    # 4 assets:
    # A1: mixed lifecycle + paired WR/history + subsequent MaintenanceRequest (no history)
    # A2: equal timestamps across history, assignment, maintenance
    # A3: V2-02 receipt/history count mismatch (2 returned_to_warehouse history rows vs 1 WR line)
    # A4: asset with ZERO lifecycle records
    a1_id, a2_id, a3_id, a4_id = uuid4(), uuid4(), uuid4(), uuid4()
    rev_a1_id, rev_a3_id = uuid4(), uuid4()
    grr_l1_id, grr_l3_id = uuid4(), uuid4()
    wr_l1_id, wr_l3_id = uuid4(), uuid4()

    h1_created, h1_ret_wh = uuid4(), uuid4()
    asg1_id, maint1_id = uuid4(), uuid4()

    h2_created, asg2_id, maint2_id = uuid4(), uuid4(), uuid4()

    h3_ret1, h3_ret2 = uuid4(), uuid4()

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO companies (id, code, name, reference_number, is_active)
                    VALUES (:co_id, 'WC2CO', 'Workstream C2 Test Co', 'CMP-9901', TRUE)
                    """
                ),
                {'co_id': co_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO asset_categories (id, company_id, code, name, is_active)
                    VALUES (:cat_id, :co_id, 'LAPTOP', 'Laptops', TRUE)
                    """
                ),
                {'cat_id': cat_id, 'co_id': co_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO suppliers (id, company_id, code, name, is_active)
                    VALUES (:sup_id, :co_id, 'SUP-WC2', 'Supplier WC2', TRUE)
                    """
                ),
                {'sup_id': sup_id, 'co_id': co_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO users (id, email, password_hash, is_active)
                    VALUES (:user_id, 'wc2-tester@example.invalid', 'hash-unused', TRUE)
                    """
                ),
                {'user_id': user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO roles (id, code, name, scope)
                    VALUES (:role_id, 'wc2_company_admin', 'WC2 Admin', 'company')
                    """
                ),
                {'role_id': role_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO company_memberships (id, company_id, user_id, role_id, status)
                    VALUES (:mid, :co_id, :user_id, :role_id, 'active')
                    """
                ),
                {'mid': uuid4(), 'co_id': co_id, 'user_id': user_id, 'role_id': role_id},
            )
            for idx, (aid, anum, st) in enumerate(
                [
                    (a1_id, 'WC2-AST-000001', 'reversed'),
                    (a2_id, 'WC2-AST-000002', 'in_stock'),
                    (a3_id, 'WC2-AST-000003', 'reversed'),
                    (a4_id, 'WC2-AST-000004', 'in_stock'),
                ],
                start=1,
            ):
                conn.execute(
                    text(
                        """
                        INSERT INTO assets (id, company_id, category_id, asset_number, status)
                        VALUES (:aid, :co_id, :cat_id, :anum, :st)
                        """
                    ),
                    {'aid': aid, 'co_id': co_id, 'cat_id': cat_id, 'anum': anum, 'st': st},
                )

            # Procurement / GRN / Reversal / GoodsReturn / WarehouseReceipt lineage for A1 and A3
            conn.execute(
                text(
                    """
                    INSERT INTO purchase_orders (id, company_id, supplier_id, order_number, status, ordered_date)
                    VALUES (:po_id, :co_id, :sup_id, 'WC2-PO-0001', 'received', DATE '2026-11-01')
                    """
                ),
                {'po_id': po_id, 'co_id': co_id, 'sup_id': sup_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO purchase_order_lines (id, company_id, purchase_order_id, category_id, description, quantity_ordered, unit_cost)
                    VALUES (:pol_id, :co_id, :po_id, :cat_id, 'Test Laptop', 2, 1000.00)
                    """
                ),
                {'pol_id': po_line_id, 'co_id': co_id, 'po_id': po_id, 'cat_id': cat_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_receipts (id, company_id, purchase_order_id, receipt_number, received_date, status)
                    VALUES (:grn_id, :co_id, :po_id, 'WC2-GRN-0001', DATE '2026-11-02', 'reversed')
                    """
                ),
                {'grn_id': grn_id, 'co_id': co_id, 'po_id': po_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_receipt_lines (id, company_id, goods_receipt_id, purchase_order_id, purchase_order_line_id, quantity_received, quantity_rejected, quantity_reversed)
                    VALUES (:grnl_id, :co_id, :grn_id, :po_id, :pol_id, 2, 0, 2)
                    """
                ),
                {'grnl_id': grn_line_id, 'co_id': co_id, 'grn_id': grn_id, 'po_id': po_id, 'pol_id': po_line_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_receipt_reversals (id, company_id, goods_receipt_id, purchase_order_id, reversal_reference, reason, reversed_by_id)
                    VALUES (:rev_id, :co_id, :grn_id, :po_id, 'WC2-REV-0001', 'Defective batch', :user_id)
                    """
                ),
                {'rev_id': rev_id, 'co_id': co_id, 'grn_id': grn_id, 'po_id': po_id, 'user_id': user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_receipt_reversal_lines (id, company_id, reversal_id, goods_receipt_line_id, purchase_order_line_id, quantity_reversed)
                    VALUES (:rev_line_id, :co_id, :rev_id, :grnl_id, :pol_id, 2)
                    """
                ),
                {'rev_line_id': rev_line_id, 'co_id': co_id, 'rev_id': rev_id, 'grnl_id': grn_line_id, 'pol_id': po_line_id},
            )
            for rid, aid, anum in [(rev_a1_id, a1_id, 'WC2-AST-000001'), (rev_a3_id, a3_id, 'WC2-AST-000003')]:
                conn.execute(
                    text(
                        """
                        INSERT INTO goods_receipt_reversal_assets (id, company_id, reversal_id, reversal_line_id, goods_receipt_line_id, asset_id, asset_number)
                        VALUES (:rid, :co_id, :rev_id, :rev_line_id, :grnl_id, :aid, :anum)
                        """
                    ),
                    {'rid': rid, 'co_id': co_id, 'rev_id': rev_id, 'rev_line_id': rev_line_id, 'grnl_id': grn_line_id, 'aid': aid, 'anum': anum},
                )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_returns (id, company_id, goods_receipt_reversal_id, original_goods_receipt_id, purchase_order_id, supplier_id, return_number, status, return_date, return_reason, created_by_id)
                    VALUES (:grr_id, :co_id, :rev_id, :grn_id, :po_id, :sup_id, 'WC2-GRR-0001', 'returned_to_warehouse', DATE '2026-11-05', 'Vendor return', :user_id)
                    """
                ),
                {'grr_id': grr_id, 'co_id': co_id, 'rev_id': rev_id, 'grn_id': grn_id, 'po_id': po_id, 'sup_id': sup_id, 'user_id': user_id},
            )
            for glid, rid, aid in [(grr_l1_id, rev_a1_id, a1_id), (grr_l3_id, rev_a3_id, a3_id)]:
                conn.execute(
                    text(
                        """
                        INSERT INTO goods_return_lines (id, company_id, goods_return_id, goods_receipt_reversal_id, goods_receipt_reversal_asset_id, goods_receipt_reversal_line_id, goods_receipt_line_id, asset_id, return_condition)
                        VALUES (:glid, :co_id, :grr_id, :rev_id, :rid, :rev_line_id, :grnl_id, :aid, 'defective')
                        """
                    ),
                    {'glid': glid, 'co_id': co_id, 'grr_id': grr_id, 'rev_id': rev_id, 'rid': rid, 'rev_line_id': rev_line_id, 'grnl_id': grn_line_id, 'aid': aid},
                )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_return_warehouse_receipts (id, company_id, goods_return_id, receipt_number, receipt_date, received_by_id, reason)
                    VALUES (:wr_id, :co_id, :grr_id, 'WR-WC2-GRR-0001-01', DATE '2026-11-06', :user_id, 'Carrier return')
                    """
                ),
                {'wr_id': wr_id, 'co_id': co_id, 'grr_id': grr_id, 'user_id': user_id},
            )

            # --- Asset 1 events: T0 history -> T1 assignment -> T2 paired history + WR line -> T3 maintenance (NO history) ---
            conn.execute(
                text(
                    """
                    INSERT INTO asset_history (id, company_id, asset_id, event_type, occurred_at)
                    VALUES
                      (:h1_created, :co_id, :a1_id, 'created', TIMESTAMPTZ '2026-11-02 10:00:00+00'),
                      (:h1_ret_wh,  :co_id, :a1_id, 'returned_to_warehouse', TIMESTAMPTZ '2026-11-06 10:00:00.500000+00')
                    """
                ),
                {'h1_created': h1_created, 'h1_ret_wh': h1_ret_wh, 'co_id': co_id, 'a1_id': a1_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO asset_assignments (id, company_id, asset_id, recipient_id, effective_date, status, ended_at, created_at)
                    VALUES (:asg1_id, :co_id, :a1_id, :user_id, DATE '2026-11-03', 'returned', TIMESTAMPTZ '2026-11-04 00:00:00+00', TIMESTAMPTZ '2026-11-03 10:00:00+00')
                    """
                ),
                {'asg1_id': asg1_id, 'co_id': co_id, 'a1_id': a1_id, 'user_id': user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_return_warehouse_receipt_lines (id, company_id, warehouse_receipt_id, goods_return_id, goods_return_line_id, asset_id, condition_on_return, is_corrected, created_at)
                    VALUES (:wr_l1_id, :co_id, :wr_id, :grr_id, :grr_l1_id, :a1_id, 'intact', FALSE, TIMESTAMPTZ '2026-11-06 10:00:00+00')
                    """
                ),
                {'wr_l1_id': wr_l1_id, 'co_id': co_id, 'wr_id': wr_id, 'grr_id': grr_id, 'grr_l1_id': grr_l1_id, 'a1_id': a1_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO maintenance_requests (id, company_id, asset_id, requester_id, title, issue_description, priority, status, reported_date, created_at)
                    VALUES (:maint1_id, :co_id, :a1_id, :user_id, 'Post-WR inspection', 'Check chassis', 'normal', 'open', DATE '2026-11-07', TIMESTAMPTZ '2026-11-07 10:00:00+00')
                    """
                ),
                {'maint1_id': maint1_id, 'co_id': co_id, 'a1_id': a1_id, 'user_id': user_id},
            )

            # --- Asset 2 events: EXACT EQUAL TIMESTAMP tie across history (rank 1), assignment (rank 2), maintenance (rank 3) ---
            conn.execute(
                text(
                    """
                    INSERT INTO asset_history (id, company_id, asset_id, event_type, occurred_at)
                    VALUES (:h2_created, :co_id, :a2_id, 'created', TIMESTAMPTZ '2026-11-10 12:00:00+00')
                    """
                ),
                {'h2_created': h2_created, 'co_id': co_id, 'a2_id': a2_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO asset_assignments (id, company_id, asset_id, recipient_id, effective_date, status, created_at)
                    VALUES (:asg2_id, :co_id, :a2_id, :user_id, DATE '2026-11-10', 'active', TIMESTAMPTZ '2026-11-10 12:00:00+00')
                    """
                ),
                {'asg2_id': asg2_id, 'co_id': co_id, 'a2_id': a2_id, 'user_id': user_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO maintenance_requests (id, company_id, asset_id, requester_id, title, issue_description, priority, status, reported_date, created_at)
                    VALUES (:maint2_id, :co_id, :a2_id, :user_id, 'Same-ts check', 'Tie test', 'normal', 'open', DATE '2026-11-10', TIMESTAMPTZ '2026-11-10 12:00:00+00')
                    """
                ),
                {'maint2_id': maint2_id, 'co_id': co_id, 'a2_id': a2_id, 'user_id': user_id},
            )

            # --- Asset 3 events: V2-02 COUNT MISMATCH (2 returned_to_warehouse history rows vs 1 WR line) ---
            conn.execute(
                text(
                    """
                    INSERT INTO asset_history (id, company_id, asset_id, event_type, occurred_at)
                    VALUES
                      (:h3_ret1, :co_id, :a3_id, 'returned_to_warehouse', TIMESTAMPTZ '2026-11-06 08:00:00+00'),
                      (:h3_ret2, :co_id, :a3_id, 'returned_to_warehouse', TIMESTAMPTZ '2026-11-06 09:00:00+00')
                    """
                ),
                {'h3_ret1': h3_ret1, 'h3_ret2': h3_ret2, 'co_id': co_id, 'a3_id': a3_id},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO goods_return_warehouse_receipt_lines (id, company_id, warehouse_receipt_id, goods_return_id, goods_return_line_id, asset_id, condition_on_return, is_corrected, created_at)
                    VALUES (:wr_l3_id, :co_id, :wr_id, :grr_id, :grr_l3_id, :a3_id, 'intact', FALSE, TIMESTAMPTZ '2026-11-06 10:00:00+00')
                    """
                ),
                {'wr_l3_id': wr_l3_id, 'co_id': co_id, 'wr_id': wr_id, 'grr_id': grr_id, 'grr_l3_id': grr_l3_id, 'a3_id': a3_id},
            )
            # Asset 4 intentionally has ZERO lifecycle rows.

        def _capture_snapshot() -> dict:
            with engine.connect() as conn:
                snap = {
                    'a1_seq': conn.execute(text('SELECT lifecycle_seq FROM assets WHERE id = :id'), {'id': a1_id}).scalar_one(),
                    'a2_seq': conn.execute(text('SELECT lifecycle_seq FROM assets WHERE id = :id'), {'id': a2_id}).scalar_one(),
                    'a3_seq': conn.execute(text('SELECT lifecycle_seq FROM assets WHERE id = :id'), {'id': a3_id}).scalar_one(),
                    'a4_seq': conn.execute(text('SELECT lifecycle_seq FROM assets WHERE id = :id'), {'id': a4_id}).scalar_one(),
                    'h1_created': conn.execute(text('SELECT lifecycle_seq FROM asset_history WHERE id = :id'), {'id': h1_created}).scalar_one(),
                    'asg1': conn.execute(text('SELECT lifecycle_seq FROM asset_assignments WHERE id = :id'), {'id': asg1_id}).scalar_one(),
                    'h1_ret_wh': conn.execute(text('SELECT lifecycle_seq FROM asset_history WHERE id = :id'), {'id': h1_ret_wh}).scalar_one(),
                    'wr_l1': conn.execute(text('SELECT lifecycle_seq FROM goods_return_warehouse_receipt_lines WHERE id = :id'), {'id': wr_l1_id}).scalar_one(),
                    'maint1': conn.execute(text('SELECT lifecycle_seq FROM maintenance_requests WHERE id = :id'), {'id': maint1_id}).scalar_one(),
                    'h2_created': conn.execute(text('SELECT lifecycle_seq FROM asset_history WHERE id = :id'), {'id': h2_created}).scalar_one(),
                    'asg2': conn.execute(text('SELECT lifecycle_seq FROM asset_assignments WHERE id = :id'), {'id': asg2_id}).scalar_one(),
                    'maint2': conn.execute(text('SELECT lifecycle_seq FROM maintenance_requests WHERE id = :id'), {'id': maint2_id}).scalar_one(),
                    'h3_ret1': conn.execute(text('SELECT lifecycle_seq FROM asset_history WHERE id = :id'), {'id': h3_ret1}).scalar_one(),
                    'h3_ret2': conn.execute(text('SELECT lifecycle_seq FROM asset_history WHERE id = :id'), {'id': h3_ret2}).scalar_one(),
                    'wr_l3': conn.execute(text('SELECT lifecycle_seq FROM goods_return_warehouse_receipt_lines WHERE id = :id'), {'id': wr_l3_id}).scalar_one(),
                }
                # Post-migration integrity queries
                null_counts = conn.execute(
                    text(
                        """
                        SELECT
                          (SELECT COUNT(*) FROM asset_history WHERE lifecycle_seq IS NULL) +
                          (SELECT COUNT(*) FROM asset_assignments WHERE lifecycle_seq IS NULL) +
                          (SELECT COUNT(*) FROM maintenance_requests WHERE lifecycle_seq IS NULL) +
                          (SELECT COUNT(*) FROM goods_return_warehouse_receipt_lines WHERE lifecycle_seq IS NULL)
                        """
                    )
                ).scalar_one()
                dup_within_tables = conn.execute(
                    text(
                        """
                        SELECT COUNT(*) FROM (
                          SELECT company_id, asset_id, lifecycle_seq FROM asset_history GROUP BY 1,2,3 HAVING COUNT(*) > 1
                          UNION ALL
                          SELECT company_id, asset_id, lifecycle_seq FROM asset_assignments GROUP BY 1,2,3 HAVING COUNT(*) > 1
                          UNION ALL
                          SELECT company_id, asset_id, lifecycle_seq FROM maintenance_requests GROUP BY 1,2,3 HAVING COUNT(*) > 1
                          UNION ALL
                          SELECT company_id, asset_id, lifecycle_seq FROM goods_return_warehouse_receipt_lines GROUP BY 1,2,3 HAVING COUNT(*) > 1
                        ) d
                        """
                    )
                ).scalar_one()
                counter_mismatches = conn.execute(
                    text(
                        """
                        WITH all_child AS (
                          SELECT company_id, asset_id, lifecycle_seq FROM asset_history
                          UNION ALL SELECT company_id, asset_id, lifecycle_seq FROM asset_assignments
                          UNION ALL SELECT company_id, asset_id, lifecycle_seq FROM maintenance_requests
                          UNION ALL SELECT company_id, asset_id, lifecycle_seq FROM goods_return_warehouse_receipt_lines
                        ),
                        mx AS (
                          SELECT company_id, asset_id, MAX(lifecycle_seq) AS max_seq
                          FROM all_child GROUP BY 1,2
                        )
                        SELECT COUNT(*)
                        FROM assets a
                        LEFT JOIN mx ON mx.company_id = a.company_id AND mx.asset_id = a.id
                        WHERE a.lifecycle_seq <> COALESCE(mx.max_seq, 0)
                        """
                    )
                ).scalar_one()
                assert null_counts == 0
                assert dup_within_tables == 0
                assert counter_mismatches == 0
                return snap

        # Run Stage C2 upgrade
        _run_alembic(db_url, 'upgrade', C2_REV)
        snap1 = _capture_snapshot()

        # Verify Asset 1: paired WR/history share seq=3; subsequent MaintenanceRequest (no history) gets seq=4 > 3!
        assert snap1['h1_created'] == 1
        assert snap1['asg1'] == 2
        assert snap1['h1_ret_wh'] == 3
        assert snap1['wr_l1'] == 3
        assert snap1['maint1'] == 4
        assert snap1['maint1'] > snap1['wr_l1']
        assert snap1['a1_seq'] == 4

        # Verify Asset 2: equal-timestamp deterministic rank (history=1 < assignment=2 < maintenance=3)
        assert snap1['h2_created'] == 1
        assert snap1['asg2'] == 2
        assert snap1['maint2'] == 3
        assert snap1['a2_seq'] == 3

        # Verify Asset 3 (V2-02 count mismatch): unpaired UNION ALL placement -> 1, 2, 3 (no mis-pairing, no duplicates)
        assert snap1['h3_ret1'] == 1
        assert snap1['h3_ret2'] == 2
        assert snap1['wr_l3'] == 3
        assert snap1['a3_seq'] == 3

        # Verify Asset 4 (no lifecycle records): counter stays 0
        assert snap1['a4_seq'] == 0

        # Verify downgrade -> re-upgrade determinism (Scenario 9)
        _run_alembic(db_url, 'downgrade', PREDECESSOR_REV)
        _run_alembic(db_url, 'upgrade', C2_REV)
        snap2 = _capture_snapshot()
        assert snap2 == snap1
    finally:
        engine.dispose()
