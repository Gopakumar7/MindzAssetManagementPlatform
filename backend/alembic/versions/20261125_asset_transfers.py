"""Add asset_transfers table, constraints, and indexes for Asset Transfer Management Phase 1

Revision ID: 20261125_asset_transfers
Revises: 20261120_pm_sequence_backfill
Create Date: 2026-11-25 10:00:00
"""

from alembic import op
import sqlalchemy as sa


revision = '20261125_asset_transfers'
down_revision = '20261120_pm_sequence_backfill'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'asset_transfers',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('company_id', sa.Uuid(), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('transfer_number', sa.String(length=80), nullable=False),
        sa.Column('transfer_type', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='draft'),
        sa.Column('asset_id', sa.Uuid(), nullable=False),
        sa.Column('source_site_id', sa.Uuid(), nullable=True),
        sa.Column('source_location_id', sa.Uuid(), nullable=True),
        sa.Column('source_department_id', sa.Uuid(), nullable=True),
        sa.Column('source_cost_center_id', sa.Uuid(), nullable=True),
        sa.Column('source_custodian_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('source_custodian_name', sa.String(length=160), nullable=True),
        sa.Column('source_status', sa.String(length=32), nullable=False),
        sa.Column('destination_site_id', sa.Uuid(), nullable=False),
        sa.Column('destination_location_id', sa.Uuid(), nullable=False),
        sa.Column('destination_department_id', sa.Uuid(), nullable=True),
        sa.Column('destination_cost_center_id', sa.Uuid(), nullable=True),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('created_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('approved_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('approval_notes', sa.Text(), nullable=True),
        sa.Column('dispatched_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('dispatched_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('dispatch_notes', sa.Text(), nullable=True),
        sa.Column('carrier_reference', sa.String(length=120), nullable=True),
        sa.Column('gate_pass_number', sa.String(length=80), nullable=True),
        sa.Column('received_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('receipt_notes', sa.Text(), nullable=True),
        sa.Column('received_condition', sa.String(length=80), nullable=True),
        sa.Column('is_returned_to_source', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('rejected_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('rejected_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('rejection_reason', sa.Text(), nullable=True),
        sa.Column('cancelled_by_id', sa.Uuid(), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('cancelled_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('cancellation_reason', sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_approval', 'approved', 'dispatched', 'completed', 'cancelled', 'rejected')",
            name='ck_asset_transfers_status',
        ),
        sa.CheckConstraint(
            "transfer_type IN ('relocation', 'inter_site', 'department_reallocation')",
            name='ck_asset_transfers_type',
        ),
        sa.UniqueConstraint('company_id', 'transfer_number', name='uq_asset_transfers_company_number'),
        sa.UniqueConstraint('company_id', 'id', name='uq_asset_transfers_company_id'),
        sa.ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_company_asset',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'source_site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_site',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'source_location_id'],
            ['locations.company_id', 'locations.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_location',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'source_department_id'],
            ['departments.company_id', 'departments.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_department',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'source_cost_center_id'],
            ['cost_centers.company_id', 'cost_centers.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_cost_center',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'destination_site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_site',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'destination_location_id'],
            ['locations.company_id', 'locations.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_location',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'destination_department_id'],
            ['departments.company_id', 'departments.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_department',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'destination_cost_center_id'],
            ['cost_centers.company_id', 'cost_centers.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_cost_center',
        ),
    )
    op.create_index('ix_asset_transfers_company_status', 'asset_transfers', ['company_id', 'status'])
    op.create_index('ix_asset_transfers_company_asset', 'asset_transfers', ['company_id', 'asset_id'])
    op.create_index(
        'uq_asset_active_transfer',
        'asset_transfers',
        ['company_id', 'asset_id'],
        unique=True,
        postgresql_where=sa.text("status IN ('draft', 'pending_approval', 'approved', 'dispatched')"),
        sqlite_where=sa.text("status IN ('draft', 'pending_approval', 'approved', 'dispatched')"),
    )


def downgrade() -> None:
    op.drop_index('uq_asset_active_transfer', table_name='asset_transfers')
    op.drop_index('ix_asset_transfers_company_asset', table_name='asset_transfers')
    op.drop_index('ix_asset_transfers_company_status', table_name='asset_transfers')
    op.drop_table('asset_transfers')
