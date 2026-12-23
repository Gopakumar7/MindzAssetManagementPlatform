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

    # Backfill any pre-existing executed rows deterministically using canonical company FY format
    # (e.g. 'FY2026-27' for Apr-start companies, 'FY2026' for Jan-start companies) — REV-MED-01.
    # Temporarily disable & immediately re-enable the terminal-immutability trigger within the DDL transaction.
    if is_pg:
        op.execute(sa.text('ALTER TABLE legal_reopening_authorizations DISABLE TRIGGER trg_no_mutate_legal_reopening_auth'))
        op.execute(
            sa.text(
                "UPDATE legal_reopening_authorizations AS a "
                "SET execution_fy = CASE "
                "    WHEN c.fiscal_year_start_month = 1 THEN 'FY' || EXTRACT(YEAR FROM a.consumed_at AT TIME ZONE 'UTC')::INT::TEXT "
                "    WHEN EXTRACT(MONTH FROM a.consumed_at AT TIME ZONE 'UTC')::INT >= c.fiscal_year_start_month THEN "
                "        'FY' || EXTRACT(YEAR FROM a.consumed_at AT TIME ZONE 'UTC')::INT::TEXT || '-' || "
                "        LPAD(((EXTRACT(YEAR FROM a.consumed_at AT TIME ZONE 'UTC')::INT + 1) % 100)::TEXT, 2, '0') "
                "    ELSE "
                "        'FY' || (EXTRACT(YEAR FROM a.consumed_at AT TIME ZONE 'UTC')::INT - 1)::TEXT || '-' || "
                "        LPAD((EXTRACT(YEAR FROM a.consumed_at AT TIME ZONE 'UTC')::INT % 100)::TEXT, 2, '0') "
                "END "
                "FROM companies AS c "
                "WHERE c.id = a.company_id "
                "  AND a.status = 'executed' "
                "  AND a.execution_fy IS NULL "
                "  AND a.consumed_at IS NOT NULL"
            )
        )
        op.execute(sa.text('ALTER TABLE legal_reopening_authorizations ENABLE TRIGGER trg_no_mutate_legal_reopening_auth'))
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
