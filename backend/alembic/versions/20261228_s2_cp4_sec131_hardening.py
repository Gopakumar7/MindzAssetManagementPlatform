"""Stage 2A CP4 Hardening: Company-level Companies Act Sec 131(1) partial unique index (IRA-HIGH-02).

Revision ID: 20261228_s2_cp4_sec131_hardening
Revises: 20261227_s2_deprec_triggers
Create Date: 2026-12-28
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261228_s2_cp4_sec131_hardening'
down_revision = '20261227_s2_deprec_triggers'
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('legal_reopening_authorizations'):
        return

    op.add_column('legal_reopening_authorizations', sa.Column('execution_fy', sa.String(16), nullable=True))

    # Backfill any pre-existing executed rows deterministically from consumed_at year before adding CHECK/index
    if is_pg:
        op.execute(
            sa.text(
                "UPDATE legal_reopening_authorizations "
                "SET execution_fy = 'FY' || EXTRACT(YEAR FROM consumed_at)::INT::TEXT "
                "WHERE status = 'executed' AND execution_fy IS NULL AND consumed_at IS NOT NULL"
            )
        )
        # Preflight data check: fail cleanly if duplicate executed Sec 131 rows exist for same (company_id, execution_fy)
        dupes = bind.execute(
            sa.text(
                "SELECT company_id, execution_fy, COUNT(*) AS cnt "
                "FROM legal_reopening_authorizations "
                "WHERE statutory_section = 'companies_act_sec_131' AND status = 'executed' "
                "GROUP BY company_id, execution_fy HAVING COUNT(*) > 1"
            )
        ).fetchall()
        if dupes:
            raise RuntimeError(
                f'Preflight failed: duplicate executed companies_act_sec_131 authorizations found: {dupes}'
            )

        op.create_check_constraint(
            'ck_legal_reopening_auth_execution_fy',
            'legal_reopening_authorizations',
            "(status = 'executed' AND execution_fy IS NOT NULL) OR (status != 'executed' AND execution_fy IS NULL)",
        )

    op.create_index(
        'uq_legal_reopening_auth_sec131_company_fy',
        'legal_reopening_authorizations',
        ['company_id', 'execution_fy'],
        unique=True,
        postgresql_where=sa.text("statutory_section = 'companies_act_sec_131' AND status = 'executed'"),
        sqlite_where=sa.text("statutory_section = 'companies_act_sec_131' AND status = 'executed'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('legal_reopening_authorizations'):
        return

    op.drop_index('uq_legal_reopening_auth_sec131_company_fy', table_name='legal_reopening_authorizations')
    if is_pg:
        op.drop_constraint('ck_legal_reopening_auth_execution_fy', 'legal_reopening_authorizations', type_='check')
    op.drop_column('legal_reopening_authorizations', 'execution_fy')
