"""Stage 1 CP3: Immutable effective-dated policy versions and custom/stub fiscal periods.

Revision ID: 20261223_s1_policy_versions
Revises: 20261222_s1_asset_books
Create Date: 2026-12-21
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20261223_s1_policy_versions'
down_revision: Union[str, Sequence[str], None] = '20261222_s1_asset_books'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    # 1. accounting_periods: custom/stub period support (L-3)
    if dialect == 'sqlite':
        with op.batch_alter_table('accounting_periods') as batch_op:
            batch_op.alter_column(
                'period',
                existing_type=sa.String(length=7),
                type_=sa.String(length=16),
                existing_nullable=False,
            )
            batch_op.add_column(
                sa.Column('period_type', sa.String(length=16), nullable=False, server_default='monthly')
            )
            batch_op.create_check_constraint(
                'ck_accounting_periods_type',
                "period_type IN ('monthly', 'stub', 'custom')",
            )
    else:
        op.alter_column(
            'accounting_periods',
            'period',
            existing_type=sa.String(length=7),
            type_=sa.String(length=16),
            existing_nullable=False,
        )
        op.add_column(
            'accounting_periods',
            sa.Column('period_type', sa.String(length=16), nullable=False, server_default='monthly'),
        )
        op.create_check_constraint(
            'ck_accounting_periods_type',
            'accounting_periods',
            "period_type IN ('monthly', 'stub', 'custom')",
        )
    op.create_index(
        'ix_accounting_periods_company_book_dates',
        'accounting_periods',
        ['company_id', 'book_id', 'start_date', 'end_date'],
    )

    # 2. asset_category_financial_policies: immutable effective-dated versioning
    if dialect == 'sqlite':
        with op.batch_alter_table('asset_category_financial_policies') as batch_op:
            batch_op.add_column(sa.Column('version_number', sa.Integer(), nullable=False, server_default='1'))
            batch_op.add_column(sa.Column('effective_from', sa.Date(), nullable=False, server_default='2000-01-01'))
            batch_op.add_column(sa.Column('effective_to', sa.Date(), nullable=True))
            batch_op.add_column(sa.Column('status', sa.String(length=16), nullable=False, server_default='draft'))
            batch_op.add_column(sa.Column('created_by_id', sa.Uuid(as_uuid=True), nullable=True))
            batch_op.add_column(sa.Column('approved_by_id', sa.Uuid(as_uuid=True), nullable=True))
            batch_op.add_column(sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True))
            batch_op.add_column(sa.Column('change_reason', sa.Text(), nullable=True))
            batch_op.create_foreign_key(
                'fk_cat_fin_policies_created_by', 'users', ['created_by_id'], ['id'], ondelete='RESTRICT'
            )
            batch_op.create_foreign_key(
                'fk_cat_fin_policies_approved_by', 'users', ['approved_by_id'], ['id'], ondelete='RESTRICT'
            )
            batch_op.drop_constraint('uq_cat_fin_policies_company_book_category', type_='unique')
            batch_op.create_unique_constraint(
                'uq_cat_fin_policies_company_book_cat_ver',
                ['company_id', 'book_id', 'category_id', 'version_number'],
            )
            batch_op.create_check_constraint('ck_cat_fin_policies_version_pos', 'version_number >= 1')
            batch_op.create_check_constraint(
                'ck_cat_fin_policies_status',
                "status IN ('draft', 'active', 'superseded')",
            )
            batch_op.create_check_constraint(
                'ck_cat_fin_policies_effective_dates',
                'effective_to IS NULL OR effective_to >= effective_from',
            )
            batch_op.create_check_constraint(
                'ck_cat_fin_policies_superseded_has_end',
                "status != 'superseded' OR effective_to IS NOT NULL",
            )
    else:
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('version_number', sa.Integer(), nullable=False, server_default='1'),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('effective_from', sa.Date(), nullable=False, server_default='2000-01-01'),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('effective_to', sa.Date(), nullable=True),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('status', sa.String(length=16), nullable=False, server_default='draft'),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('created_by_id', sa.Uuid(as_uuid=True), nullable=True),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('approved_by_id', sa.Uuid(as_uuid=True), nullable=True),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        )
        op.add_column(
            'asset_category_financial_policies',
            sa.Column('change_reason', sa.Text(), nullable=True),
        )
        op.create_foreign_key(
            'fk_cat_fin_policies_created_by',
            'asset_category_financial_policies',
            'users',
            ['created_by_id'],
            ['id'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_cat_fin_policies_approved_by',
            'asset_category_financial_policies',
            'users',
            ['approved_by_id'],
            ['id'],
            ondelete='RESTRICT',
        )
        op.drop_constraint('uq_cat_fin_policies_company_book_category', 'asset_category_financial_policies', type_='unique')
        op.create_unique_constraint(
            'uq_cat_fin_policies_company_book_cat_ver',
            'asset_category_financial_policies',
            ['company_id', 'book_id', 'category_id', 'version_number'],
        )
        op.create_check_constraint(
            'ck_cat_fin_policies_version_pos', 'asset_category_financial_policies', 'version_number >= 1'
        )
        op.create_check_constraint(
            'ck_cat_fin_policies_status',
            'asset_category_financial_policies',
            "status IN ('draft', 'active', 'superseded')",
        )
        op.create_check_constraint(
            'ck_cat_fin_policies_effective_dates',
            'asset_category_financial_policies',
            'effective_to IS NULL OR effective_to >= effective_from',
        )
        op.create_check_constraint(
            'ck_cat_fin_policies_superseded_has_end',
            'asset_category_financial_policies',
            "status != 'superseded' OR effective_to IS NOT NULL",
        )

    # Critical-1: Pre-existing CP2/FA-1 category policies were active; mark them 'active'
    # before creating the partial unique index on status = 'active'.
    op.execute(sa.text("UPDATE asset_category_financial_policies SET status = 'active'"))

    op.create_index(
        'uq_cat_fin_policies_active_scope',
        'asset_category_financial_policies',
        ['company_id', 'book_id', 'category_id'],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
        sqlite_where=sa.text("status = 'active'"),
    )
    op.create_index(
        'ix_cat_fin_policies_effective_lookup',
        'asset_category_financial_policies',
        ['company_id', 'book_id', 'category_id', 'effective_from'],
    )


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    op.drop_index('ix_cat_fin_policies_effective_lookup', table_name='asset_category_financial_policies')
    op.drop_index('uq_cat_fin_policies_active_scope', table_name='asset_category_financial_policies')

    if dialect == 'sqlite':
        with op.batch_alter_table('asset_category_financial_policies') as batch_op:
            batch_op.drop_constraint('ck_cat_fin_policies_superseded_has_end', type_='check')
            batch_op.drop_constraint('ck_cat_fin_policies_effective_dates', type_='check')
            batch_op.drop_constraint('ck_cat_fin_policies_status', type_='check')
            batch_op.drop_constraint('ck_cat_fin_policies_version_pos', type_='check')
            batch_op.drop_constraint('uq_cat_fin_policies_company_book_cat_ver', type_='unique')
            batch_op.create_unique_constraint(
                'uq_cat_fin_policies_company_book_category',
                ['company_id', 'book_id', 'category_id'],
            )
            batch_op.drop_constraint('fk_cat_fin_policies_approved_by', type_='foreignkey')
            batch_op.drop_constraint('fk_cat_fin_policies_created_by', type_='foreignkey')
            batch_op.drop_column('change_reason')
            batch_op.drop_column('approved_at')
            batch_op.drop_column('approved_by_id')
            batch_op.drop_column('created_by_id')
            batch_op.drop_column('status')
            batch_op.drop_column('effective_to')
            batch_op.drop_column('effective_from')
            batch_op.drop_column('version_number')
    else:
        op.drop_constraint('ck_cat_fin_policies_superseded_has_end', 'asset_category_financial_policies', type_='check')
        op.drop_constraint('ck_cat_fin_policies_effective_dates', 'asset_category_financial_policies', type_='check')
        op.drop_constraint('ck_cat_fin_policies_status', 'asset_category_financial_policies', type_='check')
        op.drop_constraint('ck_cat_fin_policies_version_pos', 'asset_category_financial_policies', type_='check')
        op.drop_constraint('uq_cat_fin_policies_company_book_cat_ver', 'asset_category_financial_policies', type_='unique')
        op.create_unique_constraint(
            'uq_cat_fin_policies_company_book_category',
            'asset_category_financial_policies',
            ['company_id', 'book_id', 'category_id'],
        )
        op.drop_constraint('fk_cat_fin_policies_approved_by', 'asset_category_financial_policies', type_='foreignkey')
        op.drop_constraint('fk_cat_fin_policies_created_by', 'asset_category_financial_policies', type_='foreignkey')
        op.drop_column('asset_category_financial_policies', 'change_reason')
        op.drop_column('asset_category_financial_policies', 'approved_at')
        op.drop_column('asset_category_financial_policies', 'approved_by_id')
        op.drop_column('asset_category_financial_policies', 'created_by_id')
        op.drop_column('asset_category_financial_policies', 'status')
        op.drop_column('asset_category_financial_policies', 'effective_to')
        op.drop_column('asset_category_financial_policies', 'effective_from')
        op.drop_column('asset_category_financial_policies', 'version_number')

    op.drop_index('ix_accounting_periods_company_book_dates', table_name='accounting_periods')
    if dialect == 'sqlite':
        with op.batch_alter_table('accounting_periods') as batch_op:
            batch_op.drop_constraint('ck_accounting_periods_type', type_='check')
            batch_op.drop_column('period_type')
            batch_op.alter_column(
                'period',
                existing_type=sa.String(length=16),
                type_=sa.String(length=7),
                existing_nullable=False,
            )
    else:
        op.drop_constraint('ck_accounting_periods_type', 'accounting_periods', type_='check')
        op.drop_column('accounting_periods', 'period_type')
        op.alter_column(
            'accounting_periods',
            'period',
            existing_type=sa.String(length=16),
            type_=sa.String(length=7),
            existing_nullable=False,
        )
