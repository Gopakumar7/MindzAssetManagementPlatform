"""Add company_membership_scopes table for branch/site-level RBAC scoping.

Revision ID: 20261211_membership_site_scopes
Revises: 20261128_trf_sequence_backfill
Create Date: 2026-12-11
"""

from alembic import op
import sqlalchemy as sa


revision = '20261211_membership_site_scopes'
down_revision = '20261128_trf_sequence_backfill'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint(
        'uq_company_memberships_company_id_id',
        'company_memberships',
        ['company_id', 'id'],
    )
    op.create_table(
        'company_membership_scopes',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('membership_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('site_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('membership_id', 'site_id', name='uq_membership_scopes_membership_site'),
        sa.ForeignKeyConstraint(
            ['company_id', 'membership_id'],
            ['company_memberships.company_id', 'company_memberships.id'],
            ondelete='CASCADE',
            name='fk_membership_scopes_company_membership',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_membership_scopes_company_site',
        ),
    )
    op.create_index('ix_company_membership_scopes_company_id', 'company_membership_scopes', ['company_id'])
    op.create_index('ix_company_membership_scopes_membership_id', 'company_membership_scopes', ['membership_id'])
    op.create_index('ix_company_membership_scopes_site_id', 'company_membership_scopes', ['site_id'])
    op.create_index(
        'ix_company_membership_scopes_company_membership',
        'company_membership_scopes',
        ['company_id', 'membership_id'],
    )


def downgrade() -> None:
    op.drop_index('ix_company_membership_scopes_company_membership', table_name='company_membership_scopes')
    op.drop_index('ix_company_membership_scopes_site_id', table_name='company_membership_scopes')
    op.drop_index('ix_company_membership_scopes_membership_id', table_name='company_membership_scopes')
    op.drop_index('ix_company_membership_scopes_company_id', table_name='company_membership_scopes')
    op.drop_table('company_membership_scopes')
    op.drop_constraint('uq_company_memberships_company_id_id', 'company_memberships', type_='unique')
