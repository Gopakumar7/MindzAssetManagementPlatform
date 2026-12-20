"""Stage 1 CP1: Currency registry, localization packs, Company/Site metadata, and Numeric(18,4) precision widening.

Revision ID: 20261221_s1_meta_precision
Revises: 20261220_fa1_periods_policies
Create Date: 2026-12-20
"""

from decimal import Decimal
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '20261221_s1_meta_precision'
down_revision: Union[str, Sequence[str], None] = '20261220_fa1_periods_policies'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_currency_registry_tbl = sa.table(
    'currency_registry',
    sa.column('code', sa.String),
    sa.column('name', sa.String),
    sa.column('minor_unit_scale', sa.Integer),
    sa.column('rounding_mode', sa.String),
    sa.column('is_active', sa.Boolean),
)

_localization_packs_tbl = sa.table(
    'localization_packs',
    sa.column('code', sa.String),
    sa.column('version', sa.String),
    sa.column('country_code', sa.String),
    sa.column('name', sa.String),
    sa.column('default_currency', sa.String),
    sa.column('default_fy_start_month', sa.Integer),
    sa.column('default_accounting_framework', sa.String),
    sa.column('default_proration_mode', sa.String),
    sa.column('default_residual_percent', sa.Numeric(5, 2)),
    sa.column('is_active', sa.Boolean),
)

_SEED_CURRENCIES = (
    {'code': 'INR', 'name': 'Indian Rupee', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'USD', 'name': 'US Dollar', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'AED', 'name': 'UAE Dirham', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'SAR', 'name': 'Saudi Riyal', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'EUR', 'name': 'Euro', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'GBP', 'name': 'British Pound Sterling', 'minor_unit_scale': 2, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'BHD', 'name': 'Bahraini Dinar', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'KWD', 'name': 'Kuwaiti Dinar', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'OMR', 'name': 'Omani Rial', 'minor_unit_scale': 3, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'JPY', 'name': 'Japanese Yen', 'minor_unit_scale': 0, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
    {'code': 'KRW', 'name': 'South Korean Won', 'minor_unit_scale': 0, 'rounding_mode': 'ROUND_HALF_UP', 'is_active': True},
)

_SEED_PACKS = (
    {
        'code': 'IN-v1',
        'version': '1.0',
        'country_code': 'IN',
        'name': 'India Localization Pack v1',
        'default_currency': 'INR',
        'default_fy_start_month': 4,
        'default_accounting_framework': 'INDIAN_AS',
        'default_proration_mode': 'full_month',
        'default_residual_percent': Decimal('5.00'),
        'is_active': True,
    },
    {
        'code': 'GLOBAL-v1',
        'version': '1.0',
        'country_code': None,
        'name': 'Global Baseline Localization Pack v1',
        'default_currency': 'USD',
        'default_fy_start_month': 1,
        'default_accounting_framework': 'IFRS',
        'default_proration_mode': 'full_month',
        'default_residual_percent': Decimal('0.00'),
        'is_active': True,
    },
)

# Exact 12 financial / asset-cost columns approved for Numeric(18, 4) widening in S1-CP1.
# Explicitly excludes PurchaseOrderLine.unit_cost, MaintenanceRequest.cost, and percentage/rate columns.
_WIDENED_COLUMNS: tuple[tuple[str, tuple[tuple[str, bool], ...]], ...] = (
    ('assets', (('acquisition_cost', True),)),
    (
        'asset_financials',
        (
            ('capitalised_cost', False),
            ('residual_value', False),
            ('accumulated_depreciation', False),
            ('current_book_value', False),
        ),
    ),
    (
        'asset_depreciation_entries',
        (
            ('depreciation_amount', False),
            ('accumulated_depreciation_after', False),
            ('book_value_after', False),
        ),
    ),
    (
        'asset_disposals',
        (
            ('sale_proceeds', False),
            ('net_book_value_at_disposal', False),
            ('gain_loss', False),
        ),
    ),
    ('asset_category_financial_policies', (('capitalization_threshold', False),)),
)


def _seed_reference_data(bind) -> None:
    for spec in _SEED_CURRENCIES:
        exists = bind.execute(
            sa.select(_currency_registry_tbl.c.code).where(_currency_registry_tbl.c.code == spec['code'])
        ).scalar_one_or_none()
        if exists is None:
            bind.execute(_currency_registry_tbl.insert().values(**spec))

    for spec in _SEED_PACKS:
        exists = bind.execute(
            sa.select(_localization_packs_tbl.c.code).where(_localization_packs_tbl.c.code == spec['code'])
        ).scalar_one_or_none()
        if exists is None:
            bind.execute(_localization_packs_tbl.insert().values(**spec))


def _alter_precision(dialect: str, from_type: sa.Numeric, to_type: sa.Numeric) -> None:
    for table_name, cols in _WIDENED_COLUMNS:
        if dialect == 'sqlite':
            with op.batch_alter_table(table_name) as batch_op:
                for col_name, is_nullable in cols:
                    batch_op.alter_column(
                        col_name,
                        existing_type=from_type,
                        type_=to_type,
                        existing_nullable=is_nullable,
                    )
        else:
            for col_name, is_nullable in cols:
                op.alter_column(
                    table_name,
                    col_name,
                    existing_type=from_type,
                    type_=to_type,
                    existing_nullable=is_nullable,
                )


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    bool_true = sa.text('1') if dialect == 'sqlite' else sa.text('true')

    # 1. currency_registry
    op.create_table(
        'currency_registry',
        sa.Column('code', sa.String(length=3), primary_key=True, nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('minor_unit_scale', sa.Integer(), nullable=False),
        sa.Column('rounding_mode', sa.String(length=24), nullable=False, server_default='ROUND_HALF_UP'),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=bool_true),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint('code = UPPER(code) AND LENGTH(code) = 3', name='ck_currency_registry_code_upper'),
        sa.CheckConstraint('minor_unit_scale >= 0 AND minor_unit_scale <= 4', name='ck_currency_registry_minor_unit_scale'),
        sa.CheckConstraint("rounding_mode IN ('ROUND_HALF_UP')", name='ck_currency_registry_rounding_mode'),
    )

    # 2. localization_packs
    op.create_table(
        'localization_packs',
        sa.Column('code', sa.String(length=32), primary_key=True, nullable=False),
        sa.Column('version', sa.String(length=16), nullable=False),
        sa.Column('country_code', sa.String(length=2), nullable=True),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column(
            'default_currency',
            sa.String(length=3),
            sa.ForeignKey('currency_registry.code', ondelete='RESTRICT'),
            nullable=False,
        ),
        sa.Column('default_fy_start_month', sa.Integer(), nullable=False),
        sa.Column('default_accounting_framework', sa.String(length=32), nullable=False),
        sa.Column('default_proration_mode', sa.String(length=16), nullable=False),
        sa.Column('default_residual_percent', sa.Numeric(5, 2), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=bool_true),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            name='ck_localization_packs_country_code',
        ),
        sa.CheckConstraint(
            'default_fy_start_month >= 1 AND default_fy_start_month <= 12',
            name='ck_localization_packs_fy_start_month',
        ),
        sa.CheckConstraint(
            "default_proration_mode IN ('full_month', 'pro_rata_daily')",
            name='ck_localization_packs_proration_mode',
        ),
        sa.CheckConstraint(
            'default_residual_percent >= 0 AND default_residual_percent <= 100',
            name='ck_localization_packs_residual_pct',
        ),
        sa.CheckConstraint(
            "default_accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            name='ck_localization_packs_framework',
        ),
    )

    # 3. Deterministic idempotent seed of ISO-4217 currencies and IN-v1 / GLOBAL-v1 packs
    _seed_reference_data(bind)

    # 4. Company explicit metadata (no India-only global defaults)
    if dialect == 'sqlite':
        with op.batch_alter_table('companies') as batch_op:
            batch_op.add_column(sa.Column('country_code', sa.String(length=2), nullable=True))
            batch_op.add_column(sa.Column('tax_jurisdiction', sa.String(length=32), nullable=True))
            batch_op.add_column(sa.Column('functional_currency', sa.String(length=3), nullable=True))
            batch_op.add_column(sa.Column('local_reporting_currency', sa.String(length=3), nullable=True))
            batch_op.add_column(sa.Column('primary_accounting_framework', sa.String(length=32), nullable=True))
            batch_op.add_column(sa.Column('timezone', sa.String(length=64), nullable=True))
            batch_op.add_column(sa.Column('localization_pack_code', sa.String(length=32), nullable=True))
            batch_op.add_column(sa.Column('organization_group_id', sa.Uuid(as_uuid=True), nullable=True))
            batch_op.create_foreign_key(
                'fk_companies_functional_currency',
                'currency_registry',
                ['functional_currency'],
                ['code'],
                ondelete='RESTRICT',
            )
            batch_op.create_foreign_key(
                'fk_companies_local_reporting_currency',
                'currency_registry',
                ['local_reporting_currency'],
                ['code'],
                ondelete='RESTRICT',
            )
            batch_op.create_foreign_key(
                'fk_companies_localization_pack',
                'localization_packs',
                ['localization_pack_code'],
                ['code'],
                ondelete='RESTRICT',
            )
            batch_op.create_check_constraint(
                'ck_companies_country_code',
                'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            )
            batch_op.create_check_constraint(
                'ck_companies_accounting_framework',
                "primary_accounting_framework IS NULL OR primary_accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            )
    else:
        op.add_column('companies', sa.Column('country_code', sa.String(length=2), nullable=True))
        op.add_column('companies', sa.Column('tax_jurisdiction', sa.String(length=32), nullable=True))
        op.add_column('companies', sa.Column('functional_currency', sa.String(length=3), nullable=True))
        op.add_column('companies', sa.Column('local_reporting_currency', sa.String(length=3), nullable=True))
        op.add_column('companies', sa.Column('primary_accounting_framework', sa.String(length=32), nullable=True))
        op.add_column('companies', sa.Column('timezone', sa.String(length=64), nullable=True))
        op.add_column('companies', sa.Column('localization_pack_code', sa.String(length=32), nullable=True))
        op.add_column('companies', sa.Column('organization_group_id', sa.Uuid(as_uuid=True), nullable=True))
        op.create_foreign_key(
            'fk_companies_functional_currency',
            'companies',
            'currency_registry',
            ['functional_currency'],
            ['code'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_companies_local_reporting_currency',
            'companies',
            'currency_registry',
            ['local_reporting_currency'],
            ['code'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_companies_localization_pack',
            'companies',
            'localization_packs',
            ['localization_pack_code'],
            ['code'],
            ondelete='RESTRICT',
        )
        op.create_check_constraint(
            'ck_companies_country_code',
            'companies',
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
        )
        op.create_check_constraint(
            'ck_companies_accounting_framework',
            'companies',
            "primary_accounting_framework IS NULL OR primary_accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
        )

    # 5. Site physical jurisdiction and timezone metadata
    if dialect == 'sqlite':
        with op.batch_alter_table('sites') as batch_op:
            batch_op.add_column(sa.Column('country_code', sa.String(length=2), nullable=True))
            batch_op.add_column(sa.Column('region_state', sa.String(length=32), nullable=True))
            batch_op.add_column(sa.Column('timezone', sa.String(length=64), nullable=True))
            batch_op.create_check_constraint(
                'ck_sites_country_code',
                'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            )
    else:
        op.add_column('sites', sa.Column('country_code', sa.String(length=2), nullable=True))
        op.add_column('sites', sa.Column('region_state', sa.String(length=32), nullable=True))
        op.add_column('sites', sa.Column('timezone', sa.String(length=64), nullable=True))
        op.create_check_constraint(
            'ck_sites_country_code',
            'sites',
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
        )

    # 6. Surgical precision widening of the exact 12 financial/asset-cost columns
    _alter_precision(dialect, sa.Numeric(14, 2), sa.Numeric(18, 4))


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    # 1. Restore Numeric(14, 2) on the exact 12 widened columns
    _alter_precision(dialect, sa.Numeric(18, 4), sa.Numeric(14, 2))

    # 2. Remove Site metadata
    if dialect == 'sqlite':
        with op.batch_alter_table('sites') as batch_op:
            batch_op.drop_constraint('ck_sites_country_code', type_='check')
            batch_op.drop_column('timezone')
            batch_op.drop_column('region_state')
            batch_op.drop_column('country_code')
    else:
        op.drop_constraint('ck_sites_country_code', 'sites', type_='check')
        op.drop_column('sites', 'timezone')
        op.drop_column('sites', 'region_state')
        op.drop_column('sites', 'country_code')

    # 3. Remove Company metadata
    if dialect == 'sqlite':
        with op.batch_alter_table('companies') as batch_op:
            batch_op.drop_constraint('ck_companies_accounting_framework', type_='check')
            batch_op.drop_constraint('ck_companies_country_code', type_='check')
            batch_op.drop_constraint('fk_companies_localization_pack', type_='foreignkey')
            batch_op.drop_constraint('fk_companies_local_reporting_currency', type_='foreignkey')
            batch_op.drop_constraint('fk_companies_functional_currency', type_='foreignkey')
            batch_op.drop_column('organization_group_id')
            batch_op.drop_column('localization_pack_code')
            batch_op.drop_column('timezone')
            batch_op.drop_column('primary_accounting_framework')
            batch_op.drop_column('local_reporting_currency')
            batch_op.drop_column('functional_currency')
            batch_op.drop_column('tax_jurisdiction')
            batch_op.drop_column('country_code')
    else:
        op.drop_constraint('ck_companies_accounting_framework', 'companies', type_='check')
        op.drop_constraint('ck_companies_country_code', 'companies', type_='check')
        op.drop_constraint('fk_companies_localization_pack', 'companies', type_='foreignkey')
        op.drop_constraint('fk_companies_local_reporting_currency', 'companies', type_='foreignkey')
        op.drop_constraint('fk_companies_functional_currency', 'companies', type_='foreignkey')
        op.drop_column('companies', 'organization_group_id')
        op.drop_column('companies', 'localization_pack_code')
        op.drop_column('companies', 'timezone')
        op.drop_column('companies', 'primary_accounting_framework')
        op.drop_column('companies', 'local_reporting_currency')
        op.drop_column('companies', 'functional_currency')
        op.drop_column('companies', 'tax_jurisdiction')
        op.drop_column('companies', 'country_code')

    # 4. Drop localization_packs and currency_registry
    op.drop_table('localization_packs')
    op.drop_table('currency_registry')
