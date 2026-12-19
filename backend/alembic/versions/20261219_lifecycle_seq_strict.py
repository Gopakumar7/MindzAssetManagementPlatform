"""Enforce strict NOT NULL, CHECK (> 0), UNIQUE constraints and trigger parity for lifecycle_seq (Workstream C Stage C5).

Revision ID: 20261219_lifecycle_seq_strict
Revises: 20261217_lifecycle_seq_backfill
Create Date: 2026-12-19

Scope:
- Fail-fast pre-flight validation across all four lifecycle child tables for:
  - NULL lifecycle_seq values
  - lifecycle_seq <= 0 values
  - duplicate (company_id, asset_id, lifecycle_seq) tuples
- Adds CHECK (lifecycle_seq > 0) constraints:
  - ck_asset_history_lifecycle_seq_positive
  - ck_asset_assignments_lifecycle_seq_positive
  - ck_gr_wr_lines_lifecycle_seq_positive
  - ck_maint_requests_lifecycle_seq_positive
- Adds UNIQUE (company_id, asset_id, lifecycle_seq) constraints:
  - uq_asset_history_company_asset_seq
  - uq_asset_assignments_company_asset_seq
  - uq_gr_wr_lines_company_asset_seq
  - uq_maint_requests_company_asset_seq
- Tightens lifecycle_seq to NOT NULL on all four child tables.
- Updates PostgreSQL trigger function `trg_fn_prevent_warehouse_receipt_mutation()`
  in lockstep parity with `backend/tests/conftest.py` (V2-04) to prevent mutating
  `goods_return_warehouse_receipt_lines.lifecycle_seq`.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '20261219_lifecycle_seq_strict'
down_revision = '20261217_lifecycle_seq_backfill'
branch_labels = None
depends_on = None


_CHILD_SPECS = (
    (
        'asset_history',
        'ck_asset_history_lifecycle_seq_positive',
        'uq_asset_history_company_asset_seq',
    ),
    (
        'asset_assignments',
        'ck_asset_assignments_lifecycle_seq_positive',
        'uq_asset_assignments_company_asset_seq',
    ),
    (
        'goods_return_warehouse_receipt_lines',
        'ck_gr_wr_lines_lifecycle_seq_positive',
        'uq_gr_wr_lines_company_asset_seq',
    ),
    (
        'maintenance_requests',
        'ck_maint_requests_lifecycle_seq_positive',
        'uq_maint_requests_company_asset_seq',
    ),
)

_TRIGGER_FN_C5 = """
            CREATE OR REPLACE FUNCTION trg_fn_prevent_warehouse_receipt_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                IF (TG_OP = 'DELETE') THEN
                    RAISE EXCEPTION 'Warehouse receipt event records are immutable ledger entries and cannot be deleted.';
                ELSIF (TG_OP = 'UPDATE') THEN
                    IF (TG_TABLE_NAME = 'goods_return_warehouse_receipts') THEN
                        RAISE EXCEPTION 'Warehouse receipt event headers are immutable ledger entries and cannot be modified.';
                    ELSIF (TG_TABLE_NAME = 'goods_return_warehouse_receipt_lines') THEN
                        IF (OLD.warehouse_receipt_id IS DISTINCT FROM NEW.warehouse_receipt_id OR
                            OLD.goods_return_id IS DISTINCT FROM NEW.goods_return_id OR
                            OLD.goods_return_line_id IS DISTINCT FROM NEW.goods_return_line_id OR
                            OLD.asset_id IS DISTINCT FROM NEW.asset_id OR
                            OLD.condition_on_return IS DISTINCT FROM NEW.condition_on_return OR
                            OLD.lifecycle_seq IS DISTINCT FROM NEW.lifecycle_seq) THEN
                            RAISE EXCEPTION 'Core warehouse receipt line attributes are immutable and cannot be modified.';
                        END IF;
                    END IF;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
"""

_TRIGGER_FN_PRE_C5 = """
            CREATE OR REPLACE FUNCTION trg_fn_prevent_warehouse_receipt_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                IF (TG_OP = 'DELETE') THEN
                    RAISE EXCEPTION 'Warehouse receipt event records are immutable ledger entries and cannot be deleted.';
                ELSIF (TG_OP = 'UPDATE') THEN
                    IF (TG_TABLE_NAME = 'goods_return_warehouse_receipts') THEN
                        RAISE EXCEPTION 'Warehouse receipt event headers are immutable ledger entries and cannot be modified.';
                    ELSIF (TG_TABLE_NAME = 'goods_return_warehouse_receipt_lines') THEN
                        IF (OLD.warehouse_receipt_id != NEW.warehouse_receipt_id OR
                            OLD.goods_return_id != NEW.goods_return_id OR
                            OLD.goods_return_line_id != NEW.goods_return_line_id OR
                            OLD.asset_id != NEW.asset_id OR
                            OLD.condition_on_return != NEW.condition_on_return) THEN
                            RAISE EXCEPTION 'Core warehouse receipt line attributes are immutable and cannot be modified.';
                        END IF;
                    END IF;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
"""


def _validate_preflight() -> None:
    """Fail fast before DDL if any child table contains NULL, non-positive, or duplicate lifecycle_seq."""
    bind = op.get_bind()
    violations: list[str] = []
    for table_name, _, _ in _CHILD_SPECS:
        null_count = bind.execute(
            sa.text(f'SELECT COUNT(*) FROM {table_name} WHERE lifecycle_seq IS NULL')
        ).scalar_one()
        if null_count:
            violations.append(f'{table_name}: {null_count} row(s) with NULL lifecycle_seq')

        nonpos_count = bind.execute(
            sa.text(f'SELECT COUNT(*) FROM {table_name} WHERE lifecycle_seq <= 0')
        ).scalar_one()
        if nonpos_count:
            violations.append(f'{table_name}: {nonpos_count} row(s) with lifecycle_seq <= 0')

        dup_count = bind.execute(
            sa.text(
                f'SELECT COUNT(*) FROM ('
                f'SELECT company_id, asset_id, lifecycle_seq '
                f'FROM {table_name} '
                f'WHERE lifecycle_seq IS NOT NULL '
                f'GROUP BY company_id, asset_id, lifecycle_seq '
                f'HAVING COUNT(*) > 1'
                f') AS dups'
            )
        ).scalar_one()
        if dup_count:
            violations.append(
                f'{table_name}: {dup_count} duplicate (company_id, asset_id, lifecycle_seq) group(s)'
            )

    if violations:
        details = '; '.join(violations)
        raise RuntimeError(
            f'Stage C5 pre-flight validation failed — resolve invalid lifecycle_seq data before '
            f'applying strict constraints: {details}'
        )


def upgrade() -> None:
    _validate_preflight()

    bind = op.get_bind()
    dialect = bind.dialect.name

    for table_name, ck_name, uq_name in _CHILD_SPECS:
        if dialect == 'sqlite':
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.alter_column(
                    'lifecycle_seq',
                    existing_type=sa.BigInteger(),
                    nullable=False,
                )
                batch_op.create_check_constraint(ck_name, 'lifecycle_seq > 0')
                batch_op.create_unique_constraint(
                    uq_name,
                    ['company_id', 'asset_id', 'lifecycle_seq'],
                )
        else:
            op.create_check_constraint(ck_name, table_name, 'lifecycle_seq > 0')
            op.create_unique_constraint(
                uq_name,
                table_name,
                ['company_id', 'asset_id', 'lifecycle_seq'],
            )
            op.alter_column(
                table_name,
                'lifecycle_seq',
                existing_type=sa.BigInteger(),
                nullable=False,
            )

    if dialect == 'postgresql':
        op.execute(_TRIGGER_FN_C5)


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == 'postgresql':
        op.execute(_TRIGGER_FN_PRE_C5)

    for table_name, ck_name, uq_name in reversed(_CHILD_SPECS):
        if dialect == 'sqlite':
            with op.batch_alter_table(table_name) as batch_op:
                batch_op.drop_constraint(uq_name, type_='unique')
                batch_op.drop_constraint(ck_name, type_='check')
                batch_op.alter_column(
                    'lifecycle_seq',
                    existing_type=sa.BigInteger(),
                    nullable=True,
                )
        else:
            op.alter_column(
                table_name,
                'lifecycle_seq',
                existing_type=sa.BigInteger(),
                nullable=True,
            )
            op.drop_constraint(uq_name, table_name, type_='unique')
            op.drop_constraint(ck_name, table_name, type_='check')
