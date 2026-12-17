"""Add per-asset lifecycle_seq columns and backfill existing lifecycle records (Workstream C Stage C2).

Revision ID: 20261217_lifecycle_seq_backfill
Revises: 20261211_membership_site_scopes
Create Date: 2026-12-17

Scope:
- Adds `assets.lifecycle_seq` (BIGINT NOT NULL DEFAULT 0, CHECK >= 0).
- Adds temporarily nullable `lifecycle_seq` (BIGINT NULL) to:
  - `asset_history`
  - `asset_assignments`
  - `maintenance_requests`
  - `goods_return_warehouse_receipt_lines`
- Backfills existing records using a unified four-table UNION ALL timeline per
  `(company_id, asset_id)` with V2-02 count-equality pairing validation for
  `goods_return_warehouse_receipt_lines` <-> `asset_history('returned_to_warehouse')`.
- Does NOT apply Stage C5 child-table NOT NULL, CHECK (> 0), UNIQUE constraints,
  or PostgreSQL trigger parity updates.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '20261217_lifecycle_seq_backfill'
down_revision = '20261211_membership_site_scopes'
branch_labels = None
depends_on = None


def _backfill_postgresql() -> None:
    # 1. Identify pairable (company_id, asset_id) sets per V2-02:
    #    Ordinal 1-to-1 pairing is used ONLY when receipt-line count equals
    #    'returned_to_warehouse' history count (> 0) for that asset.
    #    Otherwise, receipt lines enter the unified UNION ALL timeline directly.
    op.execute(
        sa.text(
            """
            CREATE TEMP TABLE tmp_wc2_wr_pairs (
                company_id UUID NOT NULL,
                asset_id UUID NOT NULL,
                wr_line_id UUID NOT NULL,
                history_id UUID NOT NULL
            ) ON COMMIT DROP;

            WITH wr_counts AS (
                SELECT company_id, asset_id, COUNT(*) AS cnt
                FROM goods_return_warehouse_receipt_lines
                GROUP BY company_id, asset_id
            ),
            hist_counts AS (
                SELECT company_id, asset_id, COUNT(*) AS cnt
                FROM asset_history
                WHERE event_type = 'returned_to_warehouse'
                GROUP BY company_id, asset_id
            ),
            pairable_assets AS (
                SELECT w.company_id, w.asset_id
                FROM wr_counts w
                JOIN hist_counts h
                  ON h.company_id = w.company_id
                 AND h.asset_id = w.asset_id
                WHERE w.cnt = h.cnt AND w.cnt > 0
            ),
            ranked_wr AS (
                SELECT
                    l.company_id,
                    l.asset_id,
                    l.id AS wr_line_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY l.company_id, l.asset_id
                        ORDER BY COALESCE(l.created_at, '1970-01-01 00:00:00+00'::timestamptz) ASC,
                                 l.id::text ASC
                    ) AS ord
                FROM goods_return_warehouse_receipt_lines l
                JOIN pairable_assets p
                  ON p.company_id = l.company_id
                 AND p.asset_id = l.asset_id
            ),
            ranked_hist AS (
                SELECT
                    h.company_id,
                    h.asset_id,
                    h.id AS history_id,
                    ROW_NUMBER() OVER (
                        PARTITION BY h.company_id, h.asset_id
                        ORDER BY COALESCE(h.occurred_at, '1970-01-01 00:00:00+00'::timestamptz) ASC,
                                 h.id::text ASC
                    ) AS ord
                FROM asset_history h
                JOIN pairable_assets p
                  ON p.company_id = h.company_id
                 AND p.asset_id = h.asset_id
                WHERE h.event_type = 'returned_to_warehouse'
            )
            INSERT INTO tmp_wc2_wr_pairs (company_id, asset_id, wr_line_id, history_id)
            SELECT rw.company_id, rw.asset_id, rw.wr_line_id, rh.history_id
            FROM ranked_wr rw
            JOIN ranked_hist rh
              ON rh.company_id = rw.company_id
             AND rh.asset_id = rw.asset_id
             AND rh.ord = rw.ord;
            """
        )
    )

    # 2. Build unified four-table UNION ALL timeline per (company_id, asset_id).
    #    Conservative fail-safe type_rank:
    #      1 = asset_history & unpaired goods_return_warehouse_receipt_lines
    #      2 = asset_assignments
    #      3 = maintenance_requests
    #    On equal timestamps, assignments/maintenance receive strictly higher
    #    lifecycle_seq than history/receipt lines (fail-closed for correction guard).
    op.execute(
        sa.text(
            """
            CREATE TEMP TABLE tmp_wc2_timeline (
                company_id UUID NOT NULL,
                asset_id UUID NOT NULL,
                src TEXT NOT NULL,
                row_id UUID NOT NULL,
                lifecycle_seq BIGINT NOT NULL
            ) ON COMMIT DROP;

            WITH unified_events AS (
                SELECT
                    h.company_id,
                    h.asset_id,
                    'history'::text AS src,
                    1 AS type_rank,
                    COALESCE(h.occurred_at, '1970-01-01 00:00:00+00'::timestamptz) AS event_ts,
                    h.id AS row_id
                FROM asset_history h

                UNION ALL

                SELECT
                    w.company_id,
                    w.asset_id,
                    'wr_line'::text AS src,
                    1 AS type_rank,
                    COALESCE(w.created_at, '1970-01-01 00:00:00+00'::timestamptz) AS event_ts,
                    w.id AS row_id
                FROM goods_return_warehouse_receipt_lines w
                LEFT JOIN tmp_wc2_wr_pairs p ON p.wr_line_id = w.id
                WHERE p.wr_line_id IS NULL

                UNION ALL

                SELECT
                    a.company_id,
                    a.asset_id,
                    'assignment'::text AS src,
                    2 AS type_rank,
                    COALESCE(a.created_at, '1970-01-01 00:00:00+00'::timestamptz) AS event_ts,
                    a.id AS row_id
                FROM asset_assignments a

                UNION ALL

                SELECT
                    m.company_id,
                    m.asset_id,
                    'maintenance'::text AS src,
                    3 AS type_rank,
                    COALESCE(m.created_at, '1970-01-01 00:00:00+00'::timestamptz) AS event_ts,
                    m.id AS row_id
                FROM maintenance_requests m
            )
            INSERT INTO tmp_wc2_timeline (company_id, asset_id, src, row_id, lifecycle_seq)
            SELECT
                company_id,
                asset_id,
                src,
                row_id,
                ROW_NUMBER() OVER (
                    PARTITION BY company_id, asset_id
                    ORDER BY event_ts ASC, type_rank ASC, src ASC, row_id::text ASC
                ) AS lifecycle_seq
            FROM unified_events;
            """
        )
    )

    # 3. Backfill each child table from the unified timeline snapshot
    op.execute(
        sa.text(
            """
            UPDATE asset_history h
            SET lifecycle_seq = t.lifecycle_seq
            FROM tmp_wc2_timeline t
            WHERE t.src = 'history' AND h.id = t.row_id;

            UPDATE asset_assignments a
            SET lifecycle_seq = t.lifecycle_seq
            FROM tmp_wc2_timeline t
            WHERE t.src = 'assignment' AND a.id = t.row_id;

            UPDATE maintenance_requests m
            SET lifecycle_seq = t.lifecycle_seq
            FROM tmp_wc2_timeline t
            WHERE t.src = 'maintenance' AND m.id = t.row_id;

            UPDATE goods_return_warehouse_receipt_lines w
            SET lifecycle_seq = t.lifecycle_seq
            FROM tmp_wc2_timeline t
            WHERE t.src = 'wr_line' AND w.id = t.row_id;

            UPDATE goods_return_warehouse_receipt_lines w
            SET lifecycle_seq = h.lifecycle_seq
            FROM tmp_wc2_wr_pairs p
            JOIN asset_history h ON h.id = p.history_id
            WHERE w.id = p.wr_line_id;
            """
        )
    )

    # 4. Align assets.lifecycle_seq with the maximum allocated child sequence
    #    (assets with no lifecycle records remain at default 0).
    op.execute(
        sa.text(
            """
            WITH max_per_asset AS (
                SELECT company_id, asset_id, MAX(lifecycle_seq) AS max_seq
                FROM tmp_wc2_timeline
                GROUP BY company_id, asset_id
            )
            UPDATE assets a
            SET lifecycle_seq = mx.max_seq
            FROM max_per_asset mx
            WHERE a.company_id = mx.company_id
              AND a.id = mx.asset_id;
            """
        )
    )


def upgrade() -> None:
    op.add_column(
        'assets',
        sa.Column('lifecycle_seq', sa.BigInteger(), nullable=False, server_default='0'),
    )
    op.create_check_constraint(
        'ck_assets_lifecycle_seq_non_negative',
        'assets',
        'lifecycle_seq >= 0',
    )
    op.add_column('asset_history', sa.Column('lifecycle_seq', sa.BigInteger(), nullable=True))
    op.add_column('asset_assignments', sa.Column('lifecycle_seq', sa.BigInteger(), nullable=True))
    op.add_column('maintenance_requests', sa.Column('lifecycle_seq', sa.BigInteger(), nullable=True))
    op.add_column(
        'goods_return_warehouse_receipt_lines',
        sa.Column('lifecycle_seq', sa.BigInteger(), nullable=True),
    )

    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        _backfill_postgresql()


def downgrade() -> None:
    # Note: Downgrade drops lifecycle_seq columns and discards backfilled/allocated
    # sequence values. Re-running upgrade() deterministically recomputes the backfill
    # from existing historical rows.
    op.drop_column('goods_return_warehouse_receipt_lines', 'lifecycle_seq')
    op.drop_column('maintenance_requests', 'lifecycle_seq')
    op.drop_column('asset_assignments', 'lifecycle_seq')
    op.drop_column('asset_history', 'lifecycle_seq')
    op.drop_constraint('ck_assets_lifecycle_seq_non_negative', 'assets', type_='check')
    op.drop_column('assets', 'lifecycle_seq')
