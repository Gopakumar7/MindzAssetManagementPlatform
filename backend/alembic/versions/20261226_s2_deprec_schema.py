"""Stage 2A CP1: Depreciation schema foundation (runs, items, idempotency, WDV, catch-up, LIFO sequence).

Revision ID: 20261226_s2_deprec_schema
Revises: 20261225_s1_fin_immutability
Create Date: 2026-12-26
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261226_s2_deprec_schema'
down_revision = '20261225_s1_fin_immutability'
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('companies'):
        return

    # 1. companies: AD-13 (fail-closed TRUE), AD-07 & AD-09 configurable controls
    op.add_column(
        'companies',
        sa.Column('require_depreciation_run_approval', sa.Boolean(), nullable=False, server_default=sa.text('true')),
    )
    op.add_column(
        'companies',
        sa.Column('wdv_rate_divergence_warning_pp', sa.Numeric(5, 2), nullable=False, server_default=sa.text('2.00')),
    )
    op.add_column(
        'companies',
        sa.Column('wdv_terminal_review_multiplier', sa.Numeric(5, 2), nullable=False, server_default=sa.text('2.00')),
    )
    op.add_column(
        'companies',
        sa.Column('full_month_disposal_materiality_threshold', sa.Numeric(18, 2), nullable=True),
    )

    # 2. asset_books: AD-09 disposal_day_convention
    op.add_column(
        'asset_books',
        sa.Column('disposal_day_convention', sa.String(16), nullable=False, server_default='inclusive'),
    )
    op.create_check_constraint(
        'ck_asset_books_disposal_day_convention',
        'asset_books',
        "disposal_day_convention IN ('inclusive', 'exclusive')",
    )

    # 3. accounting_periods: composite UQ + AD-14 hard_locked status & columns
    op.create_unique_constraint(
        'uq_accounting_periods_company_book_id',
        'accounting_periods',
        ['company_id', 'book_id', 'id'],
    )
    op.add_column(
        'accounting_periods',
        sa.Column('hard_lock_requested_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
    )
    op.add_column(
        'accounting_periods',
        sa.Column('hard_lock_approved_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
    )
    op.add_column('accounting_periods', sa.Column('hard_locked_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('accounting_periods', sa.Column('hard_lock_reason', sa.Text(), nullable=True))
    op.add_column('accounting_periods', sa.Column('audit_issue_reference', sa.String(128), nullable=True))
    if is_pg:
        op.drop_constraint('ck_accounting_periods_status', 'accounting_periods', type_='check')
        op.create_check_constraint(
            'ck_accounting_periods_status',
            'accounting_periods',
            "status IN ('open', 'closed', 'hard_locked')",
        )
        op.create_check_constraint(
            'ck_accounting_periods_hard_lock_sod',
            'accounting_periods',
            'hard_lock_approved_by_id IS NULL OR hard_lock_approved_by_id != hard_lock_requested_by_id',
        )

    # 4. asset_financials: composite UQ, AD-08, AD-04/16 WDV, AD-09 HFS
    op.create_unique_constraint(
        'uq_asset_financials_company_book_id',
        'asset_financials',
        ['company_id', 'book_id', 'id'],
    )
    op.add_column('asset_financials', sa.Column('available_for_use_date', sa.Date(), nullable=True))
    op.add_column('asset_financials', sa.Column('commissioning_reference', sa.String(128), nullable=True))
    op.add_column('asset_financials', sa.Column('wdv_annual_rate', sa.Numeric(7, 4), nullable=True))
    op.add_column('asset_financials', sa.Column('policy_version_id', sa.Uuid(as_uuid=True), nullable=True))
    op.add_column(
        'asset_financials',
        sa.Column('hfs_depreciation_suspended', sa.Boolean(), nullable=False, server_default=sa.text('false')),
    )
    op.add_column('asset_financials', sa.Column('hfs_classification_date', sa.Date(), nullable=True))
    op.add_column(
        'asset_financials',
        sa.Column('hfs_suspended_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
    )
    op.add_column('asset_financials', sa.Column('hfs_suspended_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('asset_financials', sa.Column('hfs_reason', sa.Text(), nullable=True))

    op.execute(sa.text('UPDATE asset_financials SET available_for_use_date = depreciation_start_date WHERE available_for_use_date IS NULL'))

    if is_pg:
        op.create_foreign_key(
            'fk_asset_financials_policy_version',
            'asset_financials',
            'asset_category_financial_policies',
            ['company_id', 'policy_version_id'],
            ['company_id', 'id'],
            ondelete='RESTRICT',
        )
        op.drop_constraint('ck_asset_financials_method', 'asset_financials', type_='check')
        op.create_check_constraint(
            'ck_asset_financials_method',
            'asset_financials',
            "depreciation_method IN ('straight_line', 'wdv')",
        )
        op.create_check_constraint(
            'ck_asset_financials_wdv_rate',
            'asset_financials',
            "(depreciation_method = 'straight_line' AND wdv_annual_rate IS NULL) OR "
            "(depreciation_method = 'wdv' AND wdv_annual_rate > 0 AND wdv_annual_rate <= 100)",
        )

    # 5. depreciation_runs
    op.create_table(
        'depreciation_runs',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('accounting_period_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('period', sa.String(16), nullable=False),
        sa.Column('run_number', sa.String(40), nullable=False),
        sa.Column('status', sa.String(24), nullable=False, server_default='draft'),
        sa.Column('site_scope_ids', sa.JSON(), nullable=True),
        sa.Column('currency', sa.String(3), sa.ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_depreciation_runs_currency'), nullable=False),
        sa.Column('total_assets_evaluated', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('eligible_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('posted_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('skipped_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('error_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('total_depreciation_amount', sa.Numeric(18, 4), nullable=False, server_default='0'),
        sa.Column('created_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('approved_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('posted_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('posted_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('exception_acknowledged_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('exception_acknowledged_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('exception_acknowledgement_reason', sa.Text(), nullable=True),
        sa.Column('failure_reason', sa.Text(), nullable=True),
        sa.Column('notes', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('company_id', 'book_id', 'id', name='uq_depreciation_runs_company_book_id'),
        sa.UniqueConstraint('company_id', 'book_id', 'run_number', name='uq_depreciation_runs_company_book_run_number'),
        sa.CheckConstraint("status IN ('draft', 'validated', 'approved', 'posted', 'failed', 'cancelled')", name='ck_depreciation_runs_status'),
        sa.CheckConstraint('approved_by_id IS NULL OR approved_by_id != created_by_id', name='ck_depreciation_runs_sod'),
        sa.CheckConstraint("status != 'approved' OR (approved_by_id IS NOT NULL AND approved_at IS NOT NULL)", name='ck_depreciation_runs_approved_fields'),
        sa.CheckConstraint("status != 'posted' OR (posted_by_id IS NOT NULL AND posted_at IS NOT NULL)", name='ck_depreciation_runs_posted_fields'),
        sa.CheckConstraint(
            'total_assets_evaluated >= 0 AND eligible_count >= 0 AND posted_count >= 0 AND '
            'skipped_count >= 0 AND error_count >= 0 AND total_depreciation_amount >= 0',
            name='ck_depreciation_runs_non_negative',
        ),
        sa.ForeignKeyConstraint(['company_id', 'book_id'], ['asset_books.company_id', 'asset_books.id'], ondelete='RESTRICT', name='fk_depreciation_runs_company_book'),
        sa.ForeignKeyConstraint(
            ['company_id', 'book_id', 'accounting_period_id'],
            ['accounting_periods.company_id', 'accounting_periods.book_id', 'accounting_periods.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_runs_period',
        ),
    )
    op.create_index('ix_depreciation_runs_company_book_period_status', 'depreciation_runs', ['company_id', 'book_id', 'period', 'status'])

    # 6. asset_depreciation_entries: S2-CP1 additive columns + 5-col UQ + monotonic ledger_sequence
    op.create_unique_constraint(
        'uq_asset_deprec_entries_company_book_id',
        'asset_depreciation_entries',
        ['company_id', 'book_id', 'id'],
    )
    if is_pg:
        op.alter_column('asset_depreciation_entries', 'period', type_=sa.String(16), existing_type=sa.String(7))
    op.add_column('asset_depreciation_entries', sa.Column('accounting_period_id', sa.Uuid(as_uuid=True), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('run_id', sa.Uuid(as_uuid=True), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('ledger_sequence', sa.Integer(), nullable=False, server_default='1'))
    op.add_column('asset_depreciation_entries', sa.Column('entry_type', sa.String(16), nullable=False, server_default='normal'))
    op.add_column('asset_depreciation_entries', sa.Column('attributed_from_date', sa.Date(), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('attributed_to_date', sa.Date(), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('reverses_entry_id', sa.Uuid(as_uuid=True), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('reversal_reason', sa.Text(), nullable=True))
    op.add_column('asset_depreciation_entries', sa.Column('calculation_snapshot', sa.JSON(), nullable=True))

    if is_pg:
        op.drop_constraint('uq_asset_deprec_entries_company_book_asset_period', 'asset_depreciation_entries', type_='unique')
        op.create_unique_constraint(
            'uq_asset_deprec_entries_company_book_asset_period_type',
            'asset_depreciation_entries',
            ['company_id', 'book_id', 'asset_id', 'period', 'entry_type'],
        )
        op.create_unique_constraint(
            'uq_asset_deprec_entries_company_book_asset_seq',
            'asset_depreciation_entries',
            ['company_id', 'book_id', 'asset_id', 'ledger_sequence'],
        )
        op.create_check_constraint(
            'ck_asset_deprec_entries_entry_type',
            'asset_depreciation_entries',
            "entry_type IN ('normal', 'reversal', 'catch_up', 'legal_recast')",
        )
        op.create_check_constraint('ck_asset_deprec_entries_ledger_seq', 'asset_depreciation_entries', 'ledger_sequence > 0')
        op.create_check_constraint(
            'ck_asset_deprec_entries_attributed_dates',
            'asset_depreciation_entries',
            "(entry_type = 'catch_up' AND attributed_from_date IS NOT NULL AND attributed_to_date IS NOT NULL AND attributed_from_date <= attributed_to_date) OR "
            "(entry_type != 'catch_up' AND attributed_from_date IS NULL AND attributed_to_date IS NULL)",
        )
        op.create_foreign_key(
            'fk_asset_deprec_entries_period',
            'asset_depreciation_entries',
            'accounting_periods',
            ['company_id', 'book_id', 'accounting_period_id'],
            ['company_id', 'book_id', 'id'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_asset_deprec_entries_run',
            'asset_depreciation_entries',
            'depreciation_runs',
            ['company_id', 'book_id', 'run_id'],
            ['company_id', 'book_id', 'id'],
            ondelete='RESTRICT',
        )
        op.create_foreign_key(
            'fk_asset_deprec_entries_reverses',
            'asset_depreciation_entries',
            'asset_depreciation_entries',
            ['company_id', 'book_id', 'reverses_entry_id'],
            ['company_id', 'book_id', 'id'],
            ondelete='RESTRICT',
        )

    # 7. depreciation_run_items
    op.create_table(
        'depreciation_run_items',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('company_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('run_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('asset_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('asset_financial_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('status', sa.String(16), nullable=False),
        sa.Column('skip_or_error_reason', sa.String(120), nullable=True),
        sa.Column('depreciation_method', sa.String(32), nullable=False),
        sa.Column('opening_book_value', sa.Numeric(18, 4), nullable=False),
        sa.Column('depreciation_amount', sa.Numeric(18, 4), nullable=False),
        sa.Column('catch_up_amount', sa.Numeric(18, 4), nullable=False, server_default='0'),
        sa.Column('accumulated_depreciation_after', sa.Numeric(18, 4), nullable=False),
        sa.Column('closing_book_value', sa.Numeric(18, 4), nullable=False),
        sa.Column('active_days', sa.Integer(), nullable=True),
        sa.Column('denominator_days', sa.Integer(), nullable=True),
        sa.Column('terminal_true_up_review_required', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('calculation_snapshot', sa.JSON(), nullable=False),
        sa.Column('posted_entry_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('catch_up_entry_id', sa.Uuid(as_uuid=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('run_id', 'asset_id', name='uq_depreciation_run_items_run_asset'),
        sa.CheckConstraint("status IN ('eligible', 'posted', 'skipped', 'error')", name='ck_depreciation_run_items_status'),
        sa.CheckConstraint('depreciation_amount >= 0', name='ck_depreciation_run_items_amount'),
        sa.CheckConstraint('catch_up_amount >= 0', name='ck_depreciation_run_items_catch_up_amount'),
        sa.CheckConstraint('closing_book_value = opening_book_value - depreciation_amount - catch_up_amount', name='ck_depreciation_run_items_closing_eq'),
        sa.ForeignKeyConstraint(['company_id', 'book_id', 'run_id'], ['depreciation_runs.company_id', 'depreciation_runs.book_id', 'depreciation_runs.id'], ondelete='RESTRICT', name='fk_depreciation_run_items_run'),
        sa.ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['company_id', 'book_id', 'asset_financial_id'], ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.id'], ondelete='RESTRICT', name='fk_depreciation_run_items_financial'),
        sa.ForeignKeyConstraint(['company_id', 'book_id', 'posted_entry_id'], ['asset_depreciation_entries.company_id', 'asset_depreciation_entries.book_id', 'asset_depreciation_entries.id'], ondelete='RESTRICT', name='fk_depreciation_run_items_posted_entry'),
        sa.ForeignKeyConstraint(['company_id', 'book_id', 'catch_up_entry_id'], ['asset_depreciation_entries.company_id', 'asset_depreciation_entries.book_id', 'asset_depreciation_entries.id'], ondelete='RESTRICT', name='fk_depreciation_run_items_catch_up_entry'),
    )
    op.create_index('ix_depreciation_run_items_company_book_run_status', 'depreciation_run_items', ['company_id', 'book_id', 'run_id', 'status'])

    # 8. finance_idempotency_keys (5-operation CHECK)
    op.create_table(
        'finance_idempotency_keys',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('company_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('operation', sa.String(32), nullable=False),
        sa.Column('idempotency_key', sa.String(128), nullable=False),
        sa.Column('request_payload_hash', sa.String(64), nullable=False),
        sa.Column('resource_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('response_status', sa.Integer(), nullable=False),
        sa.Column('created_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint('company_id', 'book_id', 'operation', 'idempotency_key', name='uq_finance_idempotency_keys_scope_op_key'),
        sa.CheckConstraint(
            "operation IN ('run.create', 'run.post', 'entry.reverse', 'legal_recast.execute', 'basis_correction.execute')",
            name='ck_finance_idempotency_keys_operation',
        ),
        sa.ForeignKeyConstraint(['company_id', 'book_id'], ['asset_books.company_id', 'asset_books.id'], ondelete='RESTRICT', name='fk_finance_idempotency_keys_company_book'),
    )
    op.create_index('ix_finance_idempotency_keys_company_book_created', 'finance_idempotency_keys', ['company_id', 'book_id', 'created_at'])


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('companies'):
        return

    op.drop_index('ix_finance_idempotency_keys_company_book_created', table_name='finance_idempotency_keys')
    op.drop_table('finance_idempotency_keys')

    op.drop_index('ix_depreciation_run_items_company_book_run_status', table_name='depreciation_run_items')
    op.drop_table('depreciation_run_items')

    if is_pg:
        op.drop_constraint('fk_asset_deprec_entries_reverses', 'asset_depreciation_entries', type_='foreignkey')
        op.drop_constraint('fk_asset_deprec_entries_run', 'asset_depreciation_entries', type_='foreignkey')
        op.drop_constraint('fk_asset_deprec_entries_period', 'asset_depreciation_entries', type_='foreignkey')
        op.drop_constraint('ck_asset_deprec_entries_attributed_dates', 'asset_depreciation_entries', type_='check')
        op.drop_constraint('ck_asset_deprec_entries_ledger_seq', 'asset_depreciation_entries', type_='check')
        op.drop_constraint('ck_asset_deprec_entries_entry_type', 'asset_depreciation_entries', type_='check')
        op.drop_constraint('uq_asset_deprec_entries_company_book_asset_seq', 'asset_depreciation_entries', type_='unique')
        op.drop_constraint('uq_asset_deprec_entries_company_book_asset_period_type', 'asset_depreciation_entries', type_='unique')
        op.create_unique_constraint(
            'uq_asset_deprec_entries_company_book_asset_period',
            'asset_depreciation_entries',
            ['company_id', 'book_id', 'asset_id', 'period'],
        )
    for col in (
        'calculation_snapshot', 'reversal_reason', 'reverses_entry_id', 'attributed_to_date',
        'attributed_from_date', 'entry_type', 'ledger_sequence', 'run_id', 'accounting_period_id',
    ):
        op.drop_column('asset_depreciation_entries', col)
    if is_pg:
        op.alter_column('asset_depreciation_entries', 'period', type_=sa.String(7), existing_type=sa.String(16))
    op.drop_constraint('uq_asset_deprec_entries_company_book_id', 'asset_depreciation_entries', type_='unique')

    op.drop_index('ix_depreciation_runs_company_book_period_status', table_name='depreciation_runs')
    op.drop_table('depreciation_runs')

    if is_pg:
        op.drop_constraint('ck_asset_financials_wdv_rate', 'asset_financials', type_='check')
        op.drop_constraint('ck_asset_financials_method', 'asset_financials', type_='check')
        op.create_check_constraint('ck_asset_financials_method', 'asset_financials', "depreciation_method IN ('straight_line')")
        op.drop_constraint('fk_asset_financials_policy_version', 'asset_financials', type_='foreignkey')
    for col in (
        'hfs_reason', 'hfs_suspended_at', 'hfs_suspended_by_id', 'hfs_classification_date',
        'hfs_depreciation_suspended', 'policy_version_id', 'wdv_annual_rate',
        'commissioning_reference', 'available_for_use_date',
    ):
        op.drop_column('asset_financials', col)
    op.drop_constraint('uq_asset_financials_company_book_id', 'asset_financials', type_='unique')

    if is_pg:
        op.drop_constraint('ck_accounting_periods_hard_lock_sod', 'accounting_periods', type_='check')
        op.drop_constraint('ck_accounting_periods_status', 'accounting_periods', type_='check')
        op.create_check_constraint('ck_accounting_periods_status', 'accounting_periods', "status IN ('open', 'closed')")
    for col in ('audit_issue_reference', 'hard_lock_reason', 'hard_locked_at', 'hard_lock_approved_by_id', 'hard_lock_requested_by_id'):
        op.drop_column('accounting_periods', col)
    op.drop_constraint('uq_accounting_periods_company_book_id', 'accounting_periods', type_='unique')

    op.drop_constraint('ck_asset_books_disposal_day_convention', 'asset_books', type_='check')
    op.drop_column('asset_books', 'disposal_day_convention')

    for col in (
        'full_month_disposal_materiality_threshold', 'wdv_terminal_review_multiplier',
        'wdv_rate_divergence_warning_pp', 'require_depreciation_run_approval',
    ):
        op.drop_column('companies', col)
