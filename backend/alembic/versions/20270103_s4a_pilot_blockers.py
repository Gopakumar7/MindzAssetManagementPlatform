"""Stage 4A pilot blockers: password_reset_tokens and durable staged_asset_imports

Revision ID: 20270103_s4a_pilot_blockers
Revises: 20270102_s2_wave6_hardening
Create Date: 2026-12-25 15:00:00.000000
"""

from alembic import op
import sqlalchemy as sa


revision = '20270103_s4a_pilot_blockers'
down_revision = '20270102_s2_wave6_hardening'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'password_reset_tokens',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('token_hash', sa.String(length=64), nullable=False),
        sa.Column('requested_by_id', sa.Uuid(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['requested_by_id'], ['users.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('token_hash', name='uq_password_reset_tokens_token_hash'),
    )
    op.create_index('ix_password_reset_tokens_user_id', 'password_reset_tokens', ['user_id'])
    op.create_index('ix_password_reset_tokens_expires_at', 'password_reset_tokens', ['expires_at'])

    op.create_table(
        'staged_asset_imports',
        sa.Column('token', sa.String(length=64), nullable=False),
        sa.Column('company_id', sa.Uuid(), nullable=False),
        sa.Column('actor_id', sa.Uuid(), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='staged', nullable=False),
        sa.Column('row_count', sa.Integer(), nullable=False),
        sa.Column('payload_json', sa.JSON(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('staged', 'processing', 'completed')", name='ck_staged_asset_imports_status'),
        sa.CheckConstraint('row_count > 0', name='ck_staged_asset_imports_row_count'),
        sa.ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['actor_id'], ['users.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('token'),
    )
    op.create_index('ix_staged_asset_imports_company_actor', 'staged_asset_imports', ['company_id', 'actor_id'])
    op.create_index('ix_staged_asset_imports_expires_at', 'staged_asset_imports', ['expires_at'])


def downgrade() -> None:
    op.drop_index('ix_staged_asset_imports_expires_at', table_name='staged_asset_imports')
    op.drop_index('ix_staged_asset_imports_company_actor', table_name='staged_asset_imports')
    op.drop_table('staged_asset_imports')

    op.drop_index('ix_password_reset_tokens_expires_at', table_name='password_reset_tokens')
    op.drop_index('ix_password_reset_tokens_user_id', table_name='password_reset_tokens')
    op.drop_table('password_reset_tokens')
