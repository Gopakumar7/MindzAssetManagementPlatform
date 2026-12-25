"""Stage 4C pilot readiness closure: idempotency_key and result_json on staged_asset_imports

Revision ID: 20270104_s4c_import_idempotency
Revises: 20270103_s4a_pilot_blockers
Create Date: 2026-12-25 16:40:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = '20270104_s4c_import_idempotency'
down_revision = '20270103_s4a_pilot_blockers'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        'staged_asset_imports',
        sa.Column('idempotency_key', sa.String(length=128), nullable=True),
    )
    op.add_column(
        'staged_asset_imports',
        sa.Column('result_json', sa.JSON(), nullable=True),
    )
    op.create_index(
        'uq_staged_asset_imports_company_idem_key',
        'staged_asset_imports',
        ['company_id', 'idempotency_key'],
        unique=True,
        postgresql_where=sa.text('idempotency_key IS NOT NULL'),
        sqlite_where=sa.text('idempotency_key IS NOT NULL'),
    )


def downgrade() -> None:
    op.drop_index('uq_staged_asset_imports_company_idem_key', table_name='staged_asset_imports')
    op.drop_column('staged_asset_imports', 'result_json')
    op.drop_column('staged_asset_imports', 'idempotency_key')
