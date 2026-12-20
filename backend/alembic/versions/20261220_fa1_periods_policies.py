"""Add Fixed Asset FA-1 accounting periods, category financial policies, and company defaults.

Revision ID: 20261220_fa1_periods_policies
Revises: 20261219_lifecycle_seq_strict
Create Date: 2026-12-20
"""

from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision: str = '20261220_fa1_periods_policies'
down_revision: Union[str, Sequence[str], None] = '20261219_lifecycle_seq_strict'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_permissions_tbl = sa.table(
    'permissions',
    sa.column('id', sa.Uuid(as_uuid=True)),
    sa.column('code', sa.String),
    sa.column('description', sa.String),
)
_roles_tbl = sa.table(
    'roles',
    sa.column('id', sa.Uuid(as_uuid=True)),
    sa.column('scope', sa.String),
    sa.column('code', sa.String),
)
_role_permissions_tbl = sa.table(
    'role_permissions',
    sa.column('role_id', sa.Uuid(as_uuid=True)),
    sa.column('permission_id', sa.Uuid(as_uuid=True)),
)


def _seed_period_manage_permission(bind) -> None:
    perm_id = bind.execute(
        sa.select(_permissions_tbl.c.id).where(_permissions_tbl.c.code == 'finance.period.manage')
    ).scalar_one_or_none()
    if perm_id is None:
        perm_id = uuid4()
        bind.execute(
            _permissions_tbl.insert().values(
                id=perm_id,
                code='finance.period.manage',
                description='Generate, close, and reopen company accounting periods',
            )
        )

    for scope, code in (('system', 'system_administrator'), ('company', 'company_administrator')):
        role_id = bind.execute(
            sa.select(_roles_tbl.c.id).where(
                _roles_tbl.c.scope == scope,
                _roles_tbl.c.code == code,
            )
        ).scalar_one_or_none()
        if role_id is None:
            continue
        exists = bind.execute(
            sa.select(_role_permissions_tbl.c.role_id).where(
                _role_permissions_tbl.c.role_id == role_id,
                _role_permissions_tbl.c.permission_id == perm_id,
            )
        ).scalar_one_or_none()
        if exists is None:
            bind.execute(
                _role_permissions_tbl.insert().values(role_id=role_id, permission_id=perm_id)
            )


def _remove_period_manage_permission(bind) -> None:
    perm_id = bind.execute(
        sa.select(_permissions_tbl.c.id).where(_permissions_tbl.c.code == 'finance.period.manage')
    ).scalar_one_or_none()
    if perm_id is None:
        return
    bind.execute(
        _role_permissions_tbl.delete().where(_role_permissions_tbl.c.permission_id == perm_id)
    )
    bind.execute(
        _permissions_tbl.delete().where(_permissions_tbl.c.id == perm_id)
    )


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    # 1. Additive financial defaults on companies
    if dialect == 'sqlite':
        with op.batch_alter_table('companies') as batch_op:
            batch_op.add_column(
                sa.Column('fiscal_year_start_month', sa.Integer(), nullable=False, server_default='4')
            )
            batch_op.add_column(
                sa.Column(
                    'depreciation_proration_mode',
                    sa.String(length=16),
                    nullable=False,
                    server_default='full_month',
                )
            )
            batch_op.add_column(
                sa.Column('require_disposal_approval', sa.Boolean(), nullable=False, server_default=sa.text('0'))
            )
            batch_op.create_check_constraint(
                'ck_companies_fy_start_month',
                'fiscal_year_start_month >= 1 AND fiscal_year_start_month <= 12',
            )
            batch_op.create_check_constraint(
                'ck_companies_depr_proration_mode',
                "depreciation_proration_mode IN ('full_month', 'pro_rata_daily')",
            )
    else:
        op.add_column(
            'companies',
            sa.Column('fiscal_year_start_month', sa.Integer(), nullable=False, server_default='4'),
        )
        op.add_column(
            'companies',
            sa.Column(
                'depreciation_proration_mode',
                sa.String(length=16),
                nullable=False,
                server_default='full_month',
            ),
        )
        op.add_column(
            'companies',
            sa.Column('require_disposal_approval', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        )
        op.create_check_constraint(
            'ck_companies_fy_start_month',
            'companies',
            'fiscal_year_start_month >= 1 AND fiscal_year_start_month <= 12',
        )
        op.create_check_constraint(
            'ck_companies_depr_proration_mode',
            'companies',
            "depreciation_proration_mode IN ('full_month', 'pro_rata_daily')",
        )

    # 2. accounting_periods table
    op.create_table(
        'accounting_periods',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('fiscal_year_label', sa.String(length=16), nullable=False),
        sa.Column('period', sa.String(length=7), nullable=False),
        sa.Column('start_date', sa.Date(), nullable=False),
        sa.Column('end_date', sa.Date(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='open'),
        sa.Column('closed_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('closed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reopened_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('reopened_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reopen_reason', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('company_id', 'id', name='uq_accounting_periods_company_id_id'),
        sa.UniqueConstraint('company_id', 'period', name='uq_accounting_periods_company_period'),
        sa.CheckConstraint('start_date <= end_date', name='ck_accounting_periods_date_range'),
        sa.CheckConstraint("status IN ('open', 'closed')", name='ck_accounting_periods_status'),
    )
    op.create_index('ix_accounting_periods_company_fy', 'accounting_periods', ['company_id', 'fiscal_year_label'])
    op.create_index('ix_accounting_periods_company_status', 'accounting_periods', ['company_id', 'status'])

    # 3. asset_category_financial_policies table
    op.create_table(
        'asset_category_financial_policies',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('category_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column(
            'is_fixed_asset_class',
            sa.Boolean(),
            nullable=False,
            server_default=sa.text('1') if dialect == 'sqlite' else sa.text('true'),
        ),
        sa.Column('depreciation_method', sa.String(length=32), nullable=False, server_default='straight_line'),
        sa.Column('useful_life_months', sa.Integer(), nullable=False, server_default='36'),
        sa.Column('residual_value_percent', sa.Numeric(5, 2), nullable=False, server_default='5.00'),
        sa.Column('capitalization_threshold', sa.Numeric(14, 2), nullable=False, server_default='0.00'),
        sa.Column('wdv_annual_rate', sa.Numeric(7, 4), nullable=True),
        sa.Column('asset_gl_code', sa.String(length=32), nullable=True),
        sa.Column('accum_depr_gl_code', sa.String(length=32), nullable=True),
        sa.Column('depr_expense_gl_code', sa.String(length=32), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('company_id', 'id', name='uq_cat_fin_policies_company_id_id'),
        sa.UniqueConstraint('company_id', 'category_id', name='uq_cat_fin_policies_company_category'),
        sa.CheckConstraint("depreciation_method IN ('straight_line', 'wdv')", name='ck_cat_fin_policies_method'),
        sa.CheckConstraint('useful_life_months > 0', name='ck_cat_fin_policies_useful_life'),
        sa.CheckConstraint(
            'residual_value_percent >= 0 AND residual_value_percent <= 100',
            name='ck_cat_fin_policies_residual_pct',
        ),
        sa.CheckConstraint('capitalization_threshold >= 0', name='ck_cat_fin_policies_cap_threshold'),
        sa.CheckConstraint(
            'wdv_annual_rate IS NULL OR (wdv_annual_rate > 0 AND wdv_annual_rate <= 100)',
            name='ck_cat_fin_policies_wdv_rate',
        ),
        sa.CheckConstraint(
            "depreciation_method != 'straight_line' OR wdv_annual_rate IS NULL",
            name='ck_cat_fin_policies_slm_no_wdv_rate',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'category_id'],
            ['asset_categories.company_id', 'asset_categories.id'],
            ondelete='RESTRICT',
        ),
    )
    op.create_index('ix_cat_fin_policies_company', 'asset_category_financial_policies', ['company_id'])

    # 4. Seed finance.period.manage permission
    _seed_period_manage_permission(bind)


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    _remove_period_manage_permission(bind)

    op.drop_index('ix_cat_fin_policies_company', table_name='asset_category_financial_policies')
    op.drop_table('asset_category_financial_policies')

    op.drop_index('ix_accounting_periods_company_status', table_name='accounting_periods')
    op.drop_index('ix_accounting_periods_company_fy', table_name='accounting_periods')
    op.drop_table('accounting_periods')

    if dialect == 'sqlite':
        with op.batch_alter_table('companies') as batch_op:
            batch_op.drop_constraint('ck_companies_depr_proration_mode', type_='check')
            batch_op.drop_constraint('ck_companies_fy_start_month', type_='check')
            batch_op.drop_column('require_disposal_approval')
            batch_op.drop_column('depreciation_proration_mode')
            batch_op.drop_column('fiscal_year_start_month')
    else:
        op.drop_constraint('ck_companies_depr_proration_mode', 'companies', type_='check')
        op.drop_constraint('ck_companies_fy_start_month', 'companies', type_='check')
        op.drop_column('companies', 'require_disposal_approval')
        op.drop_column('companies', 'depreciation_proration_mode')
        op.drop_column('companies', 'fiscal_year_start_month')
