"""Stage 1 CP2: AssetBook, membership book scopes, book-scoped FA-1 schema, and FX metadata.

Revision ID: 20261222_s1_asset_books
Revises: 20261221_s1_meta_precision
Create Date: 2026-12-20
"""

from datetime import date
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision: str = '20261222_s1_asset_books'
down_revision: Union[str, Sequence[str], None] = '20261221_s1_meta_precision'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_companies_tbl = sa.table(
    'companies',
    sa.column('id', sa.Uuid(as_uuid=True)),
    sa.column('functional_currency', sa.String),
    sa.column('primary_accounting_framework', sa.String),
    sa.column('fiscal_year_start_month', sa.Integer),
    sa.column('depreciation_proration_mode', sa.String),
    sa.column('localization_pack_code', sa.String),
)

_asset_books_tbl = sa.table(
    'asset_books',
    sa.column('id', sa.Uuid(as_uuid=True)),
    sa.column('company_id', sa.Uuid(as_uuid=True)),
    sa.column('book_code', sa.String),
    sa.column('name', sa.String),
    sa.column('book_type', sa.String),
    sa.column('accounting_framework', sa.String),
    sa.column('currency', sa.String),
    sa.column('fiscal_year_start_month', sa.Integer),
    sa.column('proration_mode', sa.String),
    sa.column('localization_pack_code', sa.String),
    sa.column('is_primary', sa.Boolean),
    sa.column('status', sa.String),
    sa.column('effective_from', sa.Date),
)


def _seed_primary_books_for_existing_companies(bind) -> dict:
    """Deterministically provision one primary statutory book per existing dev/test company."""
    rows = bind.execute(
        sa.select(
            _companies_tbl.c.id,
            _companies_tbl.c.functional_currency,
            _companies_tbl.c.primary_accounting_framework,
            _companies_tbl.c.fiscal_year_start_month,
            _companies_tbl.c.depreciation_proration_mode,
            _companies_tbl.c.localization_pack_code,
        )
    ).all()
    company_to_book: dict = {}
    for row in rows:
        existing_book_id = bind.execute(
            sa.select(_asset_books_tbl.c.id).where(
                _asset_books_tbl.c.company_id == row.id,
                _asset_books_tbl.c.is_primary.is_(True),
            )
        ).scalar_one_or_none()
        if existing_book_id is not None:
            company_to_book[row.id] = existing_book_id
            continue
        book_id = uuid4()
        bind.execute(
            _asset_books_tbl.insert().values(
                id=book_id,
                company_id=row.id,
                book_code='statutory',
                name='Primary Statutory Book',
                book_type='statutory',
                accounting_framework=row.primary_accounting_framework or 'INDIAN_AS',
                currency=row.functional_currency or 'INR',
                fiscal_year_start_month=row.fiscal_year_start_month or 4,
                proration_mode=row.depreciation_proration_mode or 'full_month',
                localization_pack_code=row.localization_pack_code,
                is_primary=True,
                status='active',
                effective_from=date(2026, 1, 1),
            )
        )
        company_to_book[row.id] = book_id
    return company_to_book


def _populate_book_id(bind, table_name: str, company_to_book: dict) -> None:
    if not company_to_book:
        return
    tbl = sa.table(
        table_name,
        sa.column('company_id', sa.Uuid(as_uuid=True)),
        sa.column('book_id', sa.Uuid(as_uuid=True)),
    )
    for company_id, book_id in company_to_book.items():
        bind.execute(
            tbl.update()
            .where(tbl.c.company_id == company_id, tbl.c.book_id.is_(None))
            .values(book_id=book_id)
        )


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    bool_false = sa.text('0') if dialect == 'sqlite' else sa.text('false')
    bool_true = sa.text('1') if dialect == 'sqlite' else sa.text('true')

    # 1. Create asset_books
    op.create_table(
        'asset_books',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('book_code', sa.String(length=32), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('book_type', sa.String(length=32), nullable=False),
        sa.Column('accounting_framework', sa.String(length=32), nullable=False),
        sa.Column(
            'currency',
            sa.String(length=3),
            sa.ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_asset_books_currency'),
            nullable=False,
        ),
        sa.Column('fiscal_year_start_month', sa.Integer(), nullable=False),
        sa.Column('proration_mode', sa.String(length=16), nullable=False),
        sa.Column(
            'localization_pack_code',
            sa.String(length=32),
            sa.ForeignKey('localization_packs.code', ondelete='RESTRICT', name='fk_asset_books_localization_pack'),
            nullable=True,
        ),
        sa.Column('is_primary', sa.Boolean(), nullable=False, server_default=bool_false),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='active'),
        sa.Column('effective_from', sa.Date(), nullable=False),
        sa.Column('effective_to', sa.Date(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('company_id', 'id', name='uq_asset_books_company_id_id'),
        sa.UniqueConstraint('company_id', 'book_code', name='uq_asset_books_company_book_code'),
        sa.CheckConstraint(
            "book_type IN ('statutory', 'group_reporting', 'tax', 'management')",
            name='ck_asset_books_type',
        ),
        sa.CheckConstraint(
            "accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            name='ck_asset_books_framework',
        ),
        sa.CheckConstraint('fiscal_year_start_month >= 1 AND fiscal_year_start_month <= 12', name='ck_asset_books_fy_start_month'),
        sa.CheckConstraint(
            "proration_mode IN ('full_month', 'pro_rata_daily')",
            name='ck_asset_books_proration_mode',
        ),
        sa.CheckConstraint("status IN ('active', 'inactive')", name='ck_asset_books_status'),
        sa.CheckConstraint('effective_to IS NULL OR effective_to >= effective_from', name='ck_asset_books_effective_dates'),
        sa.CheckConstraint("NOT is_primary OR status = 'active'", name='ck_asset_books_primary_active'),
    )
    op.create_index('ix_asset_books_company_id', 'asset_books', ['company_id'])
    op.create_index('ix_asset_books_company_status', 'asset_books', ['company_id', 'status'])
    op.create_index(
        'uq_asset_books_company_primary',
        'asset_books',
        ['company_id'],
        unique=True,
        postgresql_where=sa.text('is_primary IS TRUE'),
        sqlite_where=sa.text('is_primary = 1'),
    )

    # 2. Create company_membership_book_scopes
    op.create_table(
        'company_membership_book_scopes',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('membership_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('is_active', sa.Boolean(), nullable=False, server_default=bool_true),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('membership_id', 'book_id', name='uq_membership_book_scopes_membership_book'),
        sa.ForeignKeyConstraint(
            ['company_id', 'membership_id'],
            ['company_memberships.company_id', 'company_memberships.id'],
            ondelete='CASCADE',
            name='fk_membership_book_scopes_company_membership',
        ),
        sa.ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_membership_book_scopes_company_book',
        ),
    )
    op.create_index('ix_company_membership_book_scopes_company_id', 'company_membership_book_scopes', ['company_id'])
    op.create_index('ix_company_membership_book_scopes_membership_id', 'company_membership_book_scopes', ['membership_id'])
    op.create_index('ix_company_membership_book_scopes_book_id', 'company_membership_book_scopes', ['book_id'])
    op.create_index(
        'ix_company_membership_book_scopes_company_membership',
        'company_membership_book_scopes',
        ['company_id', 'membership_id'],
    )

    # 3. Seed one primary statutory book per existing company (if any exist in dev/test DB)
    company_to_book = _seed_primary_books_for_existing_companies(bind)

    # 4. Evolve the 5 FA-1 tables: add nullable book_id -> populate -> enforce NOT NULL + FKs + uniqueness
    for tbl_name in (
        'asset_financials',
        'asset_depreciation_entries',
        'asset_disposals',
        'accounting_periods',
        'asset_category_financial_policies',
    ):
        op.add_column(tbl_name, sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=True))
        _populate_book_id(bind, tbl_name, company_to_book)

    if dialect == 'sqlite':
        # Table 1: asset_financials (must be updated before entries/disposals reference its composite UQ)
        with op.batch_alter_table('asset_financials') as batch_op:
            batch_op.alter_column('book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.add_column(sa.Column('transaction_currency', sa.String(length=3), nullable=True))
            batch_op.add_column(sa.Column('transaction_cost', sa.Numeric(18, 4), nullable=True))
            batch_op.add_column(sa.Column('historical_fx_rate', sa.Numeric(18, 8), nullable=True))
            batch_op.add_column(sa.Column('fx_rate_date', sa.Date(), nullable=True))
            batch_op.add_column(sa.Column('fx_rate_source', sa.String(length=64), nullable=True))
            batch_op.drop_constraint('uq_asset_financials_company_asset', type_='unique')
            batch_op.create_unique_constraint('uq_asset_financials_company_book_asset', ['company_id', 'book_id', 'asset_id'])
            batch_op.create_foreign_key(
                'fk_asset_financials_company_book', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
            )
            batch_op.create_foreign_key(
                'fk_asset_financials_transaction_currency', 'currency_registry', ['transaction_currency'], ['code'], ondelete='RESTRICT'
            )
            batch_op.create_check_constraint('ck_asset_financials_tx_cost_non_neg', 'transaction_cost IS NULL OR transaction_cost >= 0')
            batch_op.create_check_constraint('ck_asset_financials_fx_rate_pos', 'historical_fx_rate IS NULL OR historical_fx_rate > 0')
        op.create_index('ix_asset_financials_company_book_asset', 'asset_financials', ['company_id', 'book_id', 'asset_id'])

        # Table 2: asset_depreciation_entries
        with op.batch_alter_table('asset_depreciation_entries') as batch_op:
            batch_op.alter_column('book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.drop_constraint('uq_asset_deprec_entries_company_asset_period', type_='unique')
            batch_op.create_unique_constraint(
                'uq_asset_deprec_entries_company_book_asset_period', ['company_id', 'book_id', 'asset_id', 'period']
            )
            batch_op.create_foreign_key(
                'fk_asset_deprec_entries_company_book', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
            )
            batch_op.create_foreign_key(
                'fk_asset_deprec_entries_company_book_asset',
                'asset_financials',
                ['company_id', 'book_id', 'asset_id'],
                ['company_id', 'book_id', 'asset_id'],
                ondelete='RESTRICT',
            )
        op.create_index('ix_asset_deprec_entries_company_book_period', 'asset_depreciation_entries', ['company_id', 'book_id', 'period'])
        op.create_index('ix_asset_deprec_entries_book_asset_period', 'asset_depreciation_entries', ['company_id', 'book_id', 'asset_id', 'period'])

        # Table 3: asset_disposals
        with op.batch_alter_table('asset_disposals') as batch_op:
            batch_op.alter_column('book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.add_column(sa.Column('transaction_currency', sa.String(length=3), nullable=True))
            batch_op.add_column(sa.Column('transaction_proceeds', sa.Numeric(18, 4), nullable=True))
            batch_op.add_column(sa.Column('disposal_fx_rate', sa.Numeric(18, 8), nullable=True))
            batch_op.drop_constraint('uq_asset_disposals_company_asset', type_='unique')
            batch_op.create_unique_constraint('uq_asset_disposals_company_book_asset', ['company_id', 'book_id', 'asset_id'])
            batch_op.create_foreign_key(
                'fk_asset_disposals_company_book', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
            )
            batch_op.create_foreign_key(
                'fk_asset_disposals_company_book_asset',
                'asset_financials',
                ['company_id', 'book_id', 'asset_id'],
                ['company_id', 'book_id', 'asset_id'],
                ondelete='RESTRICT',
            )
            batch_op.create_foreign_key(
                'fk_asset_disposals_transaction_currency', 'currency_registry', ['transaction_currency'], ['code'], ondelete='RESTRICT'
            )
            batch_op.create_check_constraint('ck_asset_disposals_tx_proceeds_non_neg', 'transaction_proceeds IS NULL OR transaction_proceeds >= 0')
            batch_op.create_check_constraint('ck_asset_disposals_fx_rate_pos', 'disposal_fx_rate IS NULL OR disposal_fx_rate > 0')
        op.create_index('ix_asset_disposals_company_book_date', 'asset_disposals', ['company_id', 'book_id', 'disposal_date'])

        # Table 4: accounting_periods
        with op.batch_alter_table('accounting_periods') as batch_op:
            batch_op.alter_column('book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.drop_constraint('uq_accounting_periods_company_period', type_='unique')
            batch_op.create_unique_constraint('uq_accounting_periods_company_book_period', ['company_id', 'book_id', 'period'])
            batch_op.create_foreign_key(
                'fk_accounting_periods_company_book', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
            )
        op.create_index('ix_accounting_periods_company_book_fy', 'accounting_periods', ['company_id', 'book_id', 'fiscal_year_label'])
        op.create_index('ix_accounting_periods_company_book_status', 'accounting_periods', ['company_id', 'book_id', 'status'])

        # Table 5: asset_category_financial_policies
        with op.batch_alter_table('asset_category_financial_policies') as batch_op:
            batch_op.alter_column('book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
            batch_op.drop_constraint('uq_cat_fin_policies_company_category', type_='unique')
            batch_op.create_unique_constraint(
                'uq_cat_fin_policies_company_book_category', ['company_id', 'book_id', 'category_id']
            )
            batch_op.create_foreign_key(
                'fk_cat_fin_policies_company_book', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
            )
        op.create_index('ix_cat_fin_policies_company_book', 'asset_category_financial_policies', ['company_id', 'book_id'])
    else:
        # PostgreSQL native DDL
        # Table 1: asset_financials
        op.alter_column('asset_financials', 'book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
        op.add_column('asset_financials', sa.Column('transaction_currency', sa.String(length=3), nullable=True))
        op.add_column('asset_financials', sa.Column('transaction_cost', sa.Numeric(18, 4), nullable=True))
        op.add_column('asset_financials', sa.Column('historical_fx_rate', sa.Numeric(18, 8), nullable=True))
        op.add_column('asset_financials', sa.Column('fx_rate_date', sa.Date(), nullable=True))
        op.add_column('asset_financials', sa.Column('fx_rate_source', sa.String(length=64), nullable=True))
        op.drop_constraint('uq_asset_financials_company_asset', 'asset_financials', type_='unique')
        op.create_unique_constraint('uq_asset_financials_company_book_asset', 'asset_financials', ['company_id', 'book_id', 'asset_id'])
        op.create_foreign_key(
            'fk_asset_financials_company_book', 'asset_financials', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
        )
        op.create_foreign_key(
            'fk_asset_financials_transaction_currency', 'asset_financials', 'currency_registry', ['transaction_currency'], ['code'], ondelete='RESTRICT'
        )
        op.create_check_constraint('ck_asset_financials_tx_cost_non_neg', 'asset_financials', 'transaction_cost IS NULL OR transaction_cost >= 0')
        op.create_check_constraint('ck_asset_financials_fx_rate_pos', 'asset_financials', 'historical_fx_rate IS NULL OR historical_fx_rate > 0')
        op.drop_index('ix_asset_financials_company_asset', table_name='asset_financials')
        op.create_index('ix_asset_financials_company_book_asset', 'asset_financials', ['company_id', 'book_id', 'asset_id'])

        # Table 2: asset_depreciation_entries
        op.alter_column('asset_depreciation_entries', 'book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
        op.drop_constraint('uq_asset_deprec_entries_company_asset_period', 'asset_depreciation_entries', type_='unique')
        op.create_unique_constraint(
            'uq_asset_deprec_entries_company_book_asset_period', 'asset_depreciation_entries', ['company_id', 'book_id', 'asset_id', 'period']
        )
        op.create_foreign_key(
            'fk_asset_deprec_entries_company_book', 'asset_depreciation_entries', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
        )
        op.create_foreign_key(
            'fk_asset_deprec_entries_company_book_asset',
            'asset_depreciation_entries',
            'asset_financials',
            ['company_id', 'book_id', 'asset_id'],
            ['company_id', 'book_id', 'asset_id'],
            ondelete='RESTRICT',
        )
        op.drop_index('ix_asset_deprec_entries_company_period', table_name='asset_depreciation_entries')
        op.drop_index('ix_asset_deprec_entries_asset_period', table_name='asset_depreciation_entries')
        op.create_index('ix_asset_deprec_entries_company_book_period', 'asset_depreciation_entries', ['company_id', 'book_id', 'period'])
        op.create_index('ix_asset_deprec_entries_book_asset_period', 'asset_depreciation_entries', ['company_id', 'book_id', 'asset_id', 'period'])

        # Table 3: asset_disposals
        op.alter_column('asset_disposals', 'book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
        op.add_column('asset_disposals', sa.Column('transaction_currency', sa.String(length=3), nullable=True))
        op.add_column('asset_disposals', sa.Column('transaction_proceeds', sa.Numeric(18, 4), nullable=True))
        op.add_column('asset_disposals', sa.Column('disposal_fx_rate', sa.Numeric(18, 8), nullable=True))
        op.drop_constraint('uq_asset_disposals_company_asset', 'asset_disposals', type_='unique')
        op.create_unique_constraint('uq_asset_disposals_company_book_asset', 'asset_disposals', ['company_id', 'book_id', 'asset_id'])
        op.create_foreign_key(
            'fk_asset_disposals_company_book', 'asset_disposals', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
        )
        op.create_foreign_key(
            'fk_asset_disposals_company_book_asset',
            'asset_disposals',
            'asset_financials',
            ['company_id', 'book_id', 'asset_id'],
            ['company_id', 'book_id', 'asset_id'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_asset_disposals_transaction_currency', 'asset_disposals', 'currency_registry', ['transaction_currency'], ['code'], ondelete='RESTRICT'
        )
        op.create_check_constraint('ck_asset_disposals_tx_proceeds_non_neg', 'asset_disposals', 'transaction_proceeds IS NULL OR transaction_proceeds >= 0')
        op.create_check_constraint('ck_asset_disposals_fx_rate_pos', 'asset_disposals', 'disposal_fx_rate IS NULL OR disposal_fx_rate > 0')
        op.drop_index('ix_asset_disposals_company_date', table_name='asset_disposals')
        op.create_index('ix_asset_disposals_company_book_date', 'asset_disposals', ['company_id', 'book_id', 'disposal_date'])

        # Table 4: accounting_periods
        op.alter_column('accounting_periods', 'book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
        op.drop_constraint('uq_accounting_periods_company_period', 'accounting_periods', type_='unique')
        op.create_unique_constraint('uq_accounting_periods_company_book_period', 'accounting_periods', ['company_id', 'book_id', 'period'])
        op.create_foreign_key(
            'fk_accounting_periods_company_book', 'accounting_periods', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
        )
        op.drop_index('ix_accounting_periods_company_fy', table_name='accounting_periods')
        op.drop_index('ix_accounting_periods_company_status', table_name='accounting_periods')
        op.create_index('ix_accounting_periods_company_book_fy', 'accounting_periods', ['company_id', 'book_id', 'fiscal_year_label'])
        op.create_index('ix_accounting_periods_company_book_status', 'accounting_periods', ['company_id', 'book_id', 'status'])

        # Table 5: asset_category_financial_policies
        op.alter_column('asset_category_financial_policies', 'book_id', existing_type=sa.Uuid(as_uuid=True), nullable=False)
        op.drop_constraint('uq_cat_fin_policies_company_category', 'asset_category_financial_policies', type_='unique')
        op.create_unique_constraint(
            'uq_cat_fin_policies_company_book_category', 'asset_category_financial_policies', ['company_id', 'book_id', 'category_id']
        )
        op.create_foreign_key(
            'fk_cat_fin_policies_company_book', 'asset_category_financial_policies', 'asset_books', ['company_id', 'book_id'], ['company_id', 'id'], ondelete='RESTRICT'
        )
        op.drop_index('ix_cat_fin_policies_company', table_name='asset_category_financial_policies')
        op.create_index('ix_cat_fin_policies_company_book', 'asset_category_financial_policies', ['company_id', 'book_id'])


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == 'sqlite':
        # Reverse order: children referencing asset_financials first
        op.drop_index('ix_cat_fin_policies_company_book', table_name='asset_category_financial_policies')
        with op.batch_alter_table('asset_category_financial_policies') as batch_op:
            batch_op.drop_constraint('fk_cat_fin_policies_company_book', type_='foreignkey')
            batch_op.drop_constraint('uq_cat_fin_policies_company_book_category', type_='unique')
            batch_op.create_unique_constraint('uq_cat_fin_policies_company_category', ['company_id', 'category_id'])
            batch_op.drop_column('book_id')

        op.drop_index('ix_accounting_periods_company_book_status', table_name='accounting_periods')
        op.drop_index('ix_accounting_periods_company_book_fy', table_name='accounting_periods')
        with op.batch_alter_table('accounting_periods') as batch_op:
            batch_op.drop_constraint('fk_accounting_periods_company_book', type_='foreignkey')
            batch_op.drop_constraint('uq_accounting_periods_company_book_period', type_='unique')
            batch_op.create_unique_constraint('uq_accounting_periods_company_period', ['company_id', 'period'])
            batch_op.drop_column('book_id')

        op.drop_index('ix_asset_disposals_company_book_date', table_name='asset_disposals')
        with op.batch_alter_table('asset_disposals') as batch_op:
            batch_op.drop_constraint('ck_asset_disposals_fx_rate_pos', type_='check')
            batch_op.drop_constraint('ck_asset_disposals_tx_proceeds_non_neg', type_='check')
            batch_op.drop_constraint('fk_asset_disposals_transaction_currency', type_='foreignkey')
            batch_op.drop_constraint('fk_asset_disposals_company_book_asset', type_='foreignkey')
            batch_op.drop_constraint('fk_asset_disposals_company_book', type_='foreignkey')
            batch_op.drop_constraint('uq_asset_disposals_company_book_asset', type_='unique')
            batch_op.create_unique_constraint('uq_asset_disposals_company_asset', ['company_id', 'asset_id'])
            batch_op.drop_column('disposal_fx_rate')
            batch_op.drop_column('transaction_proceeds')
            batch_op.drop_column('transaction_currency')
            batch_op.drop_column('book_id')

        op.drop_index('ix_asset_deprec_entries_book_asset_period', table_name='asset_depreciation_entries')
        op.drop_index('ix_asset_deprec_entries_company_book_period', table_name='asset_depreciation_entries')
        with op.batch_alter_table('asset_depreciation_entries') as batch_op:
            batch_op.drop_constraint('fk_asset_deprec_entries_company_book_asset', type_='foreignkey')
            batch_op.drop_constraint('fk_asset_deprec_entries_company_book', type_='foreignkey')
            batch_op.drop_constraint('uq_asset_deprec_entries_company_book_asset_period', type_='unique')
            batch_op.create_unique_constraint('uq_asset_deprec_entries_company_asset_period', ['company_id', 'asset_id', 'period'])
            batch_op.drop_column('book_id')

        op.drop_index('ix_asset_financials_company_book_asset', table_name='asset_financials')
        with op.batch_alter_table('asset_financials') as batch_op:
            batch_op.drop_constraint('ck_asset_financials_fx_rate_pos', type_='check')
            batch_op.drop_constraint('ck_asset_financials_tx_cost_non_neg', type_='check')
            batch_op.drop_constraint('fk_asset_financials_transaction_currency', type_='foreignkey')
            batch_op.drop_constraint('fk_asset_financials_company_book', type_='foreignkey')
            batch_op.drop_constraint('uq_asset_financials_company_book_asset', type_='unique')
            batch_op.create_unique_constraint('uq_asset_financials_company_asset', ['company_id', 'asset_id'])
            batch_op.drop_column('fx_rate_source')
            batch_op.drop_column('fx_rate_date')
            batch_op.drop_column('historical_fx_rate')
            batch_op.drop_column('transaction_cost')
            batch_op.drop_column('transaction_currency')
            batch_op.drop_column('book_id')
    else:
        # PostgreSQL reverse order
        op.drop_index('ix_cat_fin_policies_company_book', table_name='asset_category_financial_policies')
        op.create_index('ix_cat_fin_policies_company', 'asset_category_financial_policies', ['company_id'])
        op.drop_constraint('fk_cat_fin_policies_company_book', 'asset_category_financial_policies', type_='foreignkey')
        op.drop_constraint('uq_cat_fin_policies_company_book_category', 'asset_category_financial_policies', type_='unique')
        op.create_unique_constraint('uq_cat_fin_policies_company_category', 'asset_category_financial_policies', ['company_id', 'category_id'])
        op.drop_column('asset_category_financial_policies', 'book_id')

        op.drop_index('ix_accounting_periods_company_book_status', table_name='accounting_periods')
        op.drop_index('ix_accounting_periods_company_book_fy', table_name='accounting_periods')
        op.create_index('ix_accounting_periods_company_fy', 'accounting_periods', ['company_id', 'fiscal_year_label'])
        op.create_index('ix_accounting_periods_company_status', 'accounting_periods', ['company_id', 'status'])
        op.drop_constraint('fk_accounting_periods_company_book', 'accounting_periods', type_='foreignkey')
        op.drop_constraint('uq_accounting_periods_company_book_period', 'accounting_periods', type_='unique')
        op.create_unique_constraint('uq_accounting_periods_company_period', 'accounting_periods', ['company_id', 'period'])
        op.drop_column('accounting_periods', 'book_id')

        op.drop_index('ix_asset_disposals_company_book_date', table_name='asset_disposals')
        op.create_index('ix_asset_disposals_company_date', 'asset_disposals', ['company_id', 'disposal_date'])
        op.drop_constraint('ck_asset_disposals_fx_rate_pos', 'asset_disposals', type_='check')
        op.drop_constraint('ck_asset_disposals_tx_proceeds_non_neg', 'asset_disposals', type_='check')
        op.drop_constraint('fk_asset_disposals_transaction_currency', 'asset_disposals', type_='foreignkey')
        op.drop_constraint('fk_asset_disposals_company_book_asset', 'asset_disposals', type_='foreignkey')
        op.drop_constraint('fk_asset_disposals_company_book', 'asset_disposals', type_='foreignkey')
        op.drop_constraint('uq_asset_disposals_company_book_asset', 'asset_disposals', type_='unique')
        op.create_unique_constraint('uq_asset_disposals_company_asset', 'asset_disposals', ['company_id', 'asset_id'])
        op.drop_column('asset_disposals', 'disposal_fx_rate')
        op.drop_column('asset_disposals', 'transaction_proceeds')
        op.drop_column('asset_disposals', 'transaction_currency')
        op.drop_column('asset_disposals', 'book_id')

        op.drop_index('ix_asset_deprec_entries_book_asset_period', table_name='asset_depreciation_entries')
        op.drop_index('ix_asset_deprec_entries_company_book_period', table_name='asset_depreciation_entries')
        op.create_index('ix_asset_deprec_entries_company_period', 'asset_depreciation_entries', ['company_id', 'period'])
        op.create_index('ix_asset_deprec_entries_asset_period', 'asset_depreciation_entries', ['company_id', 'asset_id', 'period'])
        op.drop_constraint('fk_asset_deprec_entries_company_book_asset', 'asset_depreciation_entries', type_='foreignkey')
        op.drop_constraint('fk_asset_deprec_entries_company_book', 'asset_depreciation_entries', type_='foreignkey')
        op.drop_constraint('uq_asset_deprec_entries_company_book_asset_period', 'asset_depreciation_entries', type_='unique')
        op.create_unique_constraint('uq_asset_deprec_entries_company_asset_period', 'asset_depreciation_entries', ['company_id', 'asset_id', 'period'])
        op.drop_column('asset_depreciation_entries', 'book_id')

        op.drop_index('ix_asset_financials_company_book_asset', table_name='asset_financials')
        op.create_index('ix_asset_financials_company_asset', 'asset_financials', ['company_id', 'asset_id'])
        op.drop_constraint('ck_asset_financials_fx_rate_pos', 'asset_financials', type_='check')
        op.drop_constraint('ck_asset_financials_tx_cost_non_neg', 'asset_financials', type_='check')
        op.drop_constraint('fk_asset_financials_transaction_currency', 'asset_financials', type_='foreignkey')
        op.drop_constraint('fk_asset_financials_company_book', 'asset_financials', type_='foreignkey')
        op.drop_constraint('uq_asset_financials_company_book_asset', 'asset_financials', type_='unique')
        op.create_unique_constraint('uq_asset_financials_company_asset', 'asset_financials', ['company_id', 'asset_id'])
        op.drop_column('asset_financials', 'fx_rate_source')
        op.drop_column('asset_financials', 'fx_rate_date')
        op.drop_column('asset_financials', 'historical_fx_rate')
        op.drop_column('asset_financials', 'transaction_cost')
        op.drop_column('asset_financials', 'transaction_currency')
        op.drop_column('asset_financials', 'book_id')

    op.drop_index('ix_company_membership_book_scopes_company_membership', table_name='company_membership_book_scopes')
    op.drop_index('ix_company_membership_book_scopes_book_id', table_name='company_membership_book_scopes')
    op.drop_index('ix_company_membership_book_scopes_membership_id', table_name='company_membership_book_scopes')
    op.drop_index('ix_company_membership_book_scopes_company_id', table_name='company_membership_book_scopes')
    op.drop_table('company_membership_book_scopes')

    op.drop_index('uq_asset_books_company_primary', table_name='asset_books')
    op.drop_index('ix_asset_books_company_status', table_name='asset_books')
    op.drop_index('ix_asset_books_company_id', table_name='asset_books')
    op.drop_table('asset_books')
