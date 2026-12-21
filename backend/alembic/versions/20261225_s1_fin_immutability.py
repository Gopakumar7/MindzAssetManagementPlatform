"""Stage 1 CP5: PostgreSQL database-enforced financial immutability triggers.

Revision ID: 20261225_s1_fin_immutability
Revises: 20261224_s1_sod_rbac
Create Date: 2026-12-25

Scope (PostgreSQL):
1. asset_depreciation_entries: strictly append-only (no UPDATE, DELETE, or TRUNCATE).
2. asset_disposals: no DELETE or TRUNCATE; approved disposals strictly immutable;
   pending_approval rows allow only controlled transition to approved with maker-checker.
3. asset_category_financial_policies: no TRUNCATE; active/superseded cannot be deleted;
   superseded strictly immutable; active immutable except controlled active -> superseded close-out.
4. accounting_periods: no DELETE or TRUNCATE; closed periods immutable except controlled
   audited reopen (non-blank reopen_reason, reopened_by_id, reopened_at, calendar fields unchanged).
5. asset_financials: no TRUNCATE; no DELETE when depreciation/disposal records exist;
   disposed profiles strictly immutable; historical basis columns immutable once depreciation is posted.
6. asset_books: no TRUNCATE; no DELETE when financial records exist; core accounting attributes
   (company_id, currency, book_type, accounting_framework) immutable once financial entries exist.
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261225_s1_fin_immutability'
down_revision = '20261224_s1_sod_rbac'
branch_labels = None
depends_on = None

_PG_FINANCIAL_IMMUTABILITY_DDL = """
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_entry_mutation()
RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'asset_depreciation_entries records are append-only and strictly immutable';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_update_delete_asset_deprec_entries ON asset_depreciation_entries;
CREATE TRIGGER trg_no_update_delete_asset_deprec_entries
BEFORE UPDATE OR DELETE ON asset_depreciation_entries
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_depreciation_entry_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_deprec_entries ON asset_depreciation_entries;
CREATE TRIGGER trg_no_truncate_asset_deprec_entries
BEFORE TRUNCATE ON asset_depreciation_entries
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_depreciation_entry_mutation();

CREATE OR REPLACE FUNCTION trg_fn_prevent_asset_disposal_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF (TG_OP = 'TRUNCATE' OR TG_OP = 'DELETE') THEN
        RAISE EXCEPTION 'asset_disposals records cannot be deleted or truncated';
    END IF;
    IF (OLD.approval_status = 'approved') THEN
        RAISE EXCEPTION 'Approved asset_disposals records are strictly immutable';
    END IF;
    IF (OLD.approval_status = 'pending_approval') THEN
        IF (NEW.approval_status IS DISTINCT FROM 'approved'
            OR NEW.approved_by_id IS NULL
            OR NEW.approved_at IS NULL
            OR NEW.approved_by_id = COALESCE(OLD.requested_by_id, OLD.disposed_by_id)
            OR NEW.net_book_value_at_disposal < 0
            OR NEW.gain_loss IS DISTINCT FROM (NEW.sale_proceeds - NEW.net_book_value_at_disposal)
            OR OLD.id IS DISTINCT FROM NEW.id
            OR OLD.company_id IS DISTINCT FROM NEW.company_id
            OR OLD.book_id IS DISTINCT FROM NEW.book_id
            OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
            OR OLD.disposal_date IS DISTINCT FROM NEW.disposal_date
            OR OLD.disposal_reason IS DISTINCT FROM NEW.disposal_reason
            OR OLD.disposal_method IS DISTINCT FROM NEW.disposal_method
            OR OLD.sale_proceeds IS DISTINCT FROM NEW.sale_proceeds
            OR OLD.transaction_currency IS DISTINCT FROM NEW.transaction_currency
            OR OLD.transaction_proceeds IS DISTINCT FROM NEW.transaction_proceeds
            OR OLD.disposal_fx_rate IS DISTINCT FROM NEW.disposal_fx_rate
            OR OLD.notes IS DISTINCT FROM NEW.notes
            OR OLD.disposed_by_id IS DISTINCT FROM NEW.disposed_by_id
            OR OLD.requested_by_id IS DISTINCT FROM NEW.requested_by_id
            OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
            RAISE EXCEPTION 'Pending asset_disposals records only permit controlled maker-checker approval transition';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_update_delete_asset_disposals ON asset_disposals;
CREATE TRIGGER trg_no_update_delete_asset_disposals
BEFORE UPDATE OR DELETE ON asset_disposals
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_asset_disposal_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_disposals ON asset_disposals;
CREATE TRIGGER trg_no_truncate_asset_disposals
BEFORE TRUNCATE ON asset_disposals
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_asset_disposal_mutation();

CREATE OR REPLACE FUNCTION trg_fn_prevent_policy_version_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF (TG_OP = 'TRUNCATE') THEN
        RAISE EXCEPTION 'asset_category_financial_policies cannot be truncated';
    END IF;
    IF (TG_OP = 'DELETE') THEN
        IF (OLD.status IN ('active', 'superseded')) THEN
            RAISE EXCEPTION 'Active or superseded asset_category_financial_policies cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;
    IF (OLD.status = 'superseded') THEN
        RAISE EXCEPTION 'Superseded asset_category_financial_policies are strictly immutable';
    END IF;
    IF (OLD.status = 'active') THEN
        IF (NEW.status IS DISTINCT FROM 'superseded'
            OR NEW.effective_to IS NULL
            OR (OLD.effective_to IS NOT NULL AND NEW.effective_to > OLD.effective_to)
            OR OLD.id IS DISTINCT FROM NEW.id
            OR OLD.company_id IS DISTINCT FROM NEW.company_id
            OR OLD.book_id IS DISTINCT FROM NEW.book_id
            OR OLD.category_id IS DISTINCT FROM NEW.category_id
            OR OLD.version_number IS DISTINCT FROM NEW.version_number
            OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
            OR OLD.is_fixed_asset_class IS DISTINCT FROM NEW.is_fixed_asset_class
            OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
            OR OLD.useful_life_months IS DISTINCT FROM NEW.useful_life_months
            OR OLD.residual_value_percent IS DISTINCT FROM NEW.residual_value_percent
            OR OLD.capitalization_threshold IS DISTINCT FROM NEW.capitalization_threshold
            OR OLD.wdv_annual_rate IS DISTINCT FROM NEW.wdv_annual_rate
            OR OLD.asset_gl_code IS DISTINCT FROM NEW.asset_gl_code
            OR OLD.accum_depr_gl_code IS DISTINCT FROM NEW.accum_depr_gl_code
            OR OLD.depr_expense_gl_code IS DISTINCT FROM NEW.depr_expense_gl_code
            OR OLD.created_by_id IS DISTINCT FROM NEW.created_by_id
            OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
            OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
            OR OLD.change_reason IS DISTINCT FROM NEW.change_reason
            OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
            RAISE EXCEPTION 'Active asset_category_financial_policies are immutable except for controlled supersession';
        END IF;
    END IF;
    IF (OLD.status = 'draft') THEN
        IF (NEW.status = 'superseded') THEN
            RAISE EXCEPTION 'Draft asset_category_financial_policies cannot transition directly to superseded';
        END IF;
        IF (NEW.status = 'active') THEN
            IF (NEW.approved_by_id IS NULL
                OR NEW.approved_at IS NULL
                OR OLD.created_by_id IS NULL
                OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id
                OR NEW.approved_by_id = OLD.created_by_id
                OR OLD.id IS DISTINCT FROM NEW.id
                OR OLD.company_id IS DISTINCT FROM NEW.company_id
                OR OLD.book_id IS DISTINCT FROM NEW.book_id
                OR OLD.category_id IS DISTINCT FROM NEW.category_id
                OR OLD.version_number IS DISTINCT FROM NEW.version_number
                OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
                OR OLD.effective_to IS DISTINCT FROM NEW.effective_to
                OR OLD.is_fixed_asset_class IS DISTINCT FROM NEW.is_fixed_asset_class
                OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
                OR OLD.useful_life_months IS DISTINCT FROM NEW.useful_life_months
                OR OLD.residual_value_percent IS DISTINCT FROM NEW.residual_value_percent
                OR OLD.capitalization_threshold IS DISTINCT FROM NEW.capitalization_threshold
                OR OLD.wdv_annual_rate IS DISTINCT FROM NEW.wdv_annual_rate
                OR OLD.asset_gl_code IS DISTINCT FROM NEW.asset_gl_code
                OR OLD.accum_depr_gl_code IS DISTINCT FROM NEW.accum_depr_gl_code
                OR OLD.depr_expense_gl_code IS DISTINCT FROM NEW.depr_expense_gl_code
                OR OLD.change_reason IS DISTINCT FROM NEW.change_reason
                OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
                RAISE EXCEPTION 'Draft asset_category_financial_policies activation requires maker-checker approval without mutating policy terms';
            END IF;
        ELSIF (OLD.id IS DISTINCT FROM NEW.id
            OR OLD.company_id IS DISTINCT FROM NEW.company_id
            OR OLD.book_id IS DISTINCT FROM NEW.book_id
            OR OLD.category_id IS DISTINCT FROM NEW.category_id
            OR OLD.version_number IS DISTINCT FROM NEW.version_number
            OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
            RAISE EXCEPTION 'Identity columns of draft asset_category_financial_policies cannot be modified';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_update_delete_cat_fin_policies ON asset_category_financial_policies;
CREATE TRIGGER trg_no_update_delete_cat_fin_policies
BEFORE UPDATE OR DELETE ON asset_category_financial_policies
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_policy_version_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_cat_fin_policies ON asset_category_financial_policies;
CREATE TRIGGER trg_no_truncate_cat_fin_policies
BEFORE TRUNCATE ON asset_category_financial_policies
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_policy_version_mutation();

CREATE OR REPLACE FUNCTION trg_fn_prevent_closed_period_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF (TG_OP = 'TRUNCATE' OR TG_OP = 'DELETE') THEN
        RAISE EXCEPTION 'accounting_periods records cannot be deleted or truncated';
    END IF;
    IF (OLD.id IS DISTINCT FROM NEW.id
        OR OLD.company_id IS DISTINCT FROM NEW.company_id
        OR OLD.book_id IS DISTINCT FROM NEW.book_id
        OR OLD.fiscal_year_label IS DISTINCT FROM NEW.fiscal_year_label
        OR OLD.period IS DISTINCT FROM NEW.period
        OR OLD.period_type IS DISTINCT FROM NEW.period_type
        OR OLD.start_date IS DISTINCT FROM NEW.start_date
        OR OLD.end_date IS DISTINCT FROM NEW.end_date
        OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
        RAISE EXCEPTION 'Calendar and identity columns of accounting_periods are strictly immutable';
    END IF;
    IF (OLD.status = 'open') THEN
        IF (NEW.status IS DISTINCT FROM 'closed'
            OR NEW.closed_by_id IS NULL
            OR NEW.closed_at IS NULL
            OR (OLD.closed_at IS NOT NULL AND NEW.closed_at IS NOT DISTINCT FROM OLD.closed_at)
            OR OLD.reopened_by_id IS DISTINCT FROM NEW.reopened_by_id
            OR OLD.reopened_at IS DISTINCT FROM NEW.reopened_at
            OR OLD.reopen_reason IS DISTINCT FROM NEW.reopen_reason) THEN
            RAISE EXCEPTION 'Open accounting_periods only permit controlled period close without altering reopen audit history';
        END IF;
    ELSIF (OLD.status = 'closed') THEN
        IF (NEW.status IS DISTINCT FROM 'open'
            OR NEW.reopened_by_id IS NULL
            OR NEW.reopened_at IS NULL
            OR NULLIF(BTRIM(COALESCE(NEW.reopen_reason, '')), '') IS NULL
            OR (OLD.reopened_at IS NOT NULL AND NEW.reopened_at IS NOT DISTINCT FROM OLD.reopened_at)
            OR OLD.closed_by_id IS DISTINCT FROM NEW.closed_by_id
            OR OLD.closed_at IS DISTINCT FROM NEW.closed_at) THEN
            RAISE EXCEPTION 'Closed accounting_periods are immutable except for controlled audited reopen';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_update_delete_accounting_periods ON accounting_periods;
CREATE TRIGGER trg_no_update_delete_accounting_periods
BEFORE UPDATE OR DELETE ON accounting_periods
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_closed_period_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_accounting_periods ON accounting_periods;
CREATE TRIGGER trg_no_truncate_accounting_periods
BEFORE TRUNCATE ON accounting_periods
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_closed_period_mutation();

CREATE OR REPLACE FUNCTION trg_fn_prevent_asset_financial_retro_mutation()
RETURNS TRIGGER AS $$
DECLARE
    has_posted_entries BOOLEAN;
    has_disposals BOOLEAN;
BEGIN
    IF (TG_OP = 'TRUNCATE') THEN
        RAISE EXCEPTION 'asset_financials cannot be truncated';
    END IF;
    IF (TG_OP = 'DELETE') THEN
        IF (OLD.financial_status = 'disposed') THEN
            RAISE EXCEPTION 'Disposed asset_financials records cannot be deleted';
        END IF;
        SELECT EXISTS (
            SELECT 1 FROM asset_depreciation_entries
            WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
        ) INTO has_posted_entries;
        SELECT EXISTS (
            SELECT 1 FROM asset_disposals
            WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
        ) INTO has_disposals;
        IF (has_posted_entries OR has_disposals) THEN
            RAISE EXCEPTION 'asset_financials with posted entries or disposals cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;
    IF (OLD.financial_status = 'disposed') THEN
        RAISE EXCEPTION 'Disposed asset_financials records are strictly immutable';
    END IF;
    IF (NEW.current_book_value IS DISTINCT FROM (NEW.capitalised_cost - NEW.accumulated_depreciation)) THEN
        RAISE EXCEPTION 'asset_financials current_book_value must equal capitalised_cost minus accumulated_depreciation';
    END IF;
    IF (NEW.accumulated_depreciation < OLD.accumulated_depreciation) THEN
        RAISE EXCEPTION 'asset_financials accumulated_depreciation cannot decrease';
    END IF;
    SELECT EXISTS (
        SELECT 1 FROM asset_depreciation_entries
        WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
    ) INTO has_posted_entries;
    SELECT EXISTS (
        SELECT 1 FROM asset_disposals
        WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
    ) INTO has_disposals;
    IF (has_posted_entries OR has_disposals) THEN
        IF (OLD.id IS DISTINCT FROM NEW.id
            OR OLD.company_id IS DISTINCT FROM NEW.company_id
            OR OLD.book_id IS DISTINCT FROM NEW.book_id
            OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
            OR OLD.capitalised_cost IS DISTINCT FROM NEW.capitalised_cost
            OR OLD.currency IS DISTINCT FROM NEW.currency
            OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
            OR OLD.depreciation_start_date IS DISTINCT FROM NEW.depreciation_start_date
            OR OLD.transaction_currency IS DISTINCT FROM NEW.transaction_currency
            OR OLD.transaction_cost IS DISTINCT FROM NEW.transaction_cost
            OR OLD.historical_fx_rate IS DISTINCT FROM NEW.historical_fx_rate
            OR OLD.fx_rate_date IS DISTINCT FROM NEW.fx_rate_date
            OR OLD.fx_rate_source IS DISTINCT FROM NEW.fx_rate_source
            OR OLD.created_at IS DISTINCT FROM NEW.created_at
            OR NEW.financial_status = 'draft') THEN
            RAISE EXCEPTION 'Historical basis of asset_financials cannot be modified after depreciation entries or disposals exist';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_retro_mutation_asset_financials ON asset_financials;
CREATE TRIGGER trg_no_retro_mutation_asset_financials
BEFORE UPDATE OR DELETE ON asset_financials
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_asset_financial_retro_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_financials ON asset_financials;
CREATE TRIGGER trg_no_truncate_asset_financials
BEFORE TRUNCATE ON asset_financials
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_asset_financial_retro_mutation();

CREATE OR REPLACE FUNCTION trg_fn_prevent_asset_book_retro_mutation()
RETURNS TRIGGER AS $$
DECLARE
    has_financial_history BOOLEAN;
    has_financial_profiles BOOLEAN;
BEGIN
    IF (TG_OP = 'TRUNCATE') THEN
        RAISE EXCEPTION 'asset_books cannot be truncated';
    END IF;
    SELECT (
        EXISTS (SELECT 1 FROM asset_depreciation_entries WHERE company_id = OLD.company_id AND book_id = OLD.id)
        OR EXISTS (SELECT 1 FROM asset_disposals WHERE company_id = OLD.company_id AND book_id = OLD.id)
    ) INTO has_financial_history;
    SELECT EXISTS (
        SELECT 1 FROM asset_financials WHERE company_id = OLD.company_id AND book_id = OLD.id
    ) INTO has_financial_profiles;
    IF (TG_OP = 'DELETE') THEN
        IF (has_financial_history OR has_financial_profiles) THEN
            RAISE EXCEPTION 'asset_books with financial records cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;
    IF (OLD.id IS DISTINCT FROM NEW.id
        OR OLD.company_id IS DISTINCT FROM NEW.company_id
        OR OLD.created_at IS DISTINCT FROM NEW.created_at) THEN
        RAISE EXCEPTION 'Identity columns of asset_books cannot be modified';
    END IF;
    IF (has_financial_history OR has_financial_profiles) THEN
        IF (OLD.book_code IS DISTINCT FROM NEW.book_code
            OR OLD.is_primary IS DISTINCT FROM NEW.is_primary
            OR OLD.effective_from IS DISTINCT FROM NEW.effective_from
            OR OLD.currency IS DISTINCT FROM NEW.currency
            OR OLD.book_type IS DISTINCT FROM NEW.book_type
            OR OLD.accounting_framework IS DISTINCT FROM NEW.accounting_framework) THEN
            RAISE EXCEPTION 'Core accounting attributes of asset_books cannot be modified after financial records exist';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_retro_mutation_asset_books ON asset_books;
CREATE TRIGGER trg_no_retro_mutation_asset_books
BEFORE UPDATE OR DELETE ON asset_books
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_asset_book_retro_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_books ON asset_books;
CREATE TRIGGER trg_no_truncate_asset_books
BEFORE TRUNCATE ON asset_books
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_asset_book_retro_mutation();
"""

_PG_FINANCIAL_IMMUTABILITY_DROP_DDL = """
DROP TRIGGER IF EXISTS trg_no_truncate_asset_books ON asset_books;
DROP TRIGGER IF EXISTS trg_no_retro_mutation_asset_books ON asset_books;
DROP FUNCTION IF EXISTS trg_fn_prevent_asset_book_retro_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_financials ON asset_financials;
DROP TRIGGER IF EXISTS trg_no_retro_mutation_asset_financials ON asset_financials;
DROP FUNCTION IF EXISTS trg_fn_prevent_asset_financial_retro_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_accounting_periods ON accounting_periods;
DROP TRIGGER IF EXISTS trg_no_update_delete_accounting_periods ON accounting_periods;
DROP FUNCTION IF EXISTS trg_fn_prevent_closed_period_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_cat_fin_policies ON asset_category_financial_policies;
DROP TRIGGER IF EXISTS trg_no_update_delete_cat_fin_policies ON asset_category_financial_policies;
DROP FUNCTION IF EXISTS trg_fn_prevent_policy_version_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_disposals ON asset_disposals;
DROP TRIGGER IF EXISTS trg_no_update_delete_asset_disposals ON asset_disposals;
DROP FUNCTION IF EXISTS trg_fn_prevent_asset_disposal_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_asset_deprec_entries ON asset_depreciation_entries;
DROP TRIGGER IF EXISTS trg_no_update_delete_asset_deprec_entries ON asset_depreciation_entries;
DROP FUNCTION IF EXISTS trg_fn_prevent_depreciation_entry_mutation();
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    bind.execute(sa.text(_PG_FINANCIAL_IMMUTABILITY_DDL))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    bind.execute(sa.text(_PG_FINANCIAL_IMMUTABILITY_DROP_DDL))
