"""Stage 2A CP4: Legal recast tables, AD-15 approval table, ledger integrity & immutability PG16 triggers.

Revision ID: 20261227_s2_deprec_triggers
Revises: 20261226_s2_deprec_schema
Create Date: 2026-12-27
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = '20261227_s2_deprec_triggers'
down_revision = '20261226_s2_deprec_schema'
branch_labels = None
depends_on = None


_PG_S2_TRIGGERS_DDL = """
-- 1. BEFORE INSERT serialized ledger integrity, deterministic LIFO (zero UUIDv4), and 1:1 legal_recast guard
CREATE OR REPLACE FUNCTION trg_fn_enforce_depreciation_ledger_integrity()
RETURNS TRIGGER AS $$
DECLARE
    v_period_status VARCHAR(16);
    v_orig RECORD;
    v_orig_prec INTEGER;
    v_has_later BOOLEAN;
    v_auth_ok BOOLEAN;
BEGIN
    -- Mandatory Tier 3 row serialization against direct-SQL READ COMMITTED races
    PERFORM 1
      FROM asset_financials
     WHERE company_id = NEW.company_id
       AND book_id = NEW.book_id
       AND asset_id = NEW.asset_id
       FOR UPDATE;

    IF NEW.accounting_period_id IS NOT NULL THEN
        SELECT status INTO v_period_status
          FROM accounting_periods
         WHERE company_id = NEW.company_id
           AND book_id = NEW.book_id
           AND id = NEW.accounting_period_id;

        IF NEW.entry_type IN ('normal', 'catch_up', 'reversal') AND v_period_status IS DISTINCT FROM 'open' THEN
            RAISE EXCEPTION 'Cannot post % depreciation entry into non-open period (status=%)', NEW.entry_type, v_period_status;
        END IF;
    END IF;

    IF NEW.entry_type = 'normal' THEN
        IF EXISTS (
            SELECT 1
              FROM asset_depreciation_entries e
             WHERE e.company_id = NEW.company_id
               AND e.book_id = NEW.book_id
               AND e.asset_id = NEW.asset_id
               AND e.period = NEW.period
               AND e.entry_type = 'normal'
               AND NOT EXISTS (
                   SELECT 1 FROM asset_depreciation_entries r
                    WHERE r.reverses_entry_id = e.id
               )
        ) THEN
            RAISE EXCEPTION 'Duplicate active normal depreciation entry for asset % period %', NEW.asset_id, NEW.period;
        END IF;

    ELSIF NEW.entry_type = 'catch_up' THEN
        IF EXISTS (
            SELECT 1
              FROM asset_depreciation_entries e
             WHERE e.company_id = NEW.company_id
               AND e.book_id = NEW.book_id
               AND e.asset_id = NEW.asset_id
               AND e.period = NEW.period
               AND e.entry_type = 'catch_up'
               AND NOT EXISTS (
                   SELECT 1 FROM asset_depreciation_entries r
                    WHERE r.reverses_entry_id = e.id
               )
        ) THEN
            RAISE EXCEPTION 'Duplicate active catch_up depreciation entry for asset % period %', NEW.asset_id, NEW.period;
        END IF;

    ELSIF NEW.entry_type = 'reversal' THEN
        SELECT * INTO v_orig
          FROM asset_depreciation_entries
         WHERE company_id = NEW.company_id
           AND book_id = NEW.book_id
           AND id = NEW.reverses_entry_id;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'Reversal target entry % not found in book scope', NEW.reverses_entry_id;
        END IF;
        IF v_orig.entry_type NOT IN ('normal', 'catch_up') THEN
            RAISE EXCEPTION 'Routine reversal permitted only for normal or catch_up entries (got %)', v_orig.entry_type;
        END IF;
        IF v_orig.asset_id != NEW.asset_id OR v_orig.period != NEW.period THEN
            RAISE EXCEPTION 'Reversal entry asset/period mismatch with original entry';
        END IF;
        IF NEW.depreciation_amount != -v_orig.depreciation_amount THEN
            RAISE EXCEPTION 'Reversal amount must equal exact negation of original entry amount';
        END IF;

        v_orig_prec := CASE v_orig.entry_type WHEN 'normal' THEN 2 WHEN 'catch_up' THEN 1 ELSE 0 END;

        -- Deterministic LIFO: (period_start_date, period_end_date, entry_type_precedence, ledger_sequence) — zero UUIDv4
        SELECT EXISTS (
            SELECT 1
              FROM asset_depreciation_entries other
             WHERE other.company_id = NEW.company_id
               AND other.book_id = NEW.book_id
               AND other.asset_id = NEW.asset_id
               AND other.id != v_orig.id
               AND other.entry_type IN ('normal', 'catch_up')
               AND NOT EXISTS (
                   SELECT 1 FROM asset_depreciation_entries r
                    WHERE r.reverses_entry_id = other.id
               )
               AND (
                   other.period_start_date,
                   other.period_end_date,
                   CASE other.entry_type WHEN 'normal' THEN 2 WHEN 'catch_up' THEN 1 ELSE 0 END,
                   other.ledger_sequence
               ) > (
                   v_orig.period_start_date,
                   v_orig.period_end_date,
                   v_orig_prec,
                   v_orig.ledger_sequence
               )
        ) INTO v_has_later;

        IF v_has_later THEN
            RAISE EXCEPTION 'LIFO violation: a later active depreciation entry must be reversed first';
        END IF;

    ELSIF NEW.entry_type = 'legal_recast' THEN
        IF NEW.legal_authorization_item_id IS NULL THEN
            RAISE EXCEPTION 'legal_recast entry requires legal_authorization_item_id';
        END IF;
        SELECT EXISTS (
            SELECT 1
              FROM legal_reopening_authorization_items i
              JOIN legal_reopening_authorizations a ON a.id = i.authorization_id
             WHERE i.id = NEW.legal_authorization_item_id
               AND i.company_id = NEW.company_id
               AND i.book_id = NEW.book_id
               AND i.asset_id = NEW.asset_id
               AND i.accounting_period_id = NEW.accounting_period_id
               AND i.delta_amount = NEW.depreciation_amount
               AND i.consumed_at IS NULL
               AND a.status = 'approved'
               AND a.consumed_at IS NULL
               AND a.approved_by_id IS NOT NULL
               AND a.approved_by_id != a.requested_by_id
               AND a.expires_at > CURRENT_TIMESTAMP
        ) INTO v_auth_ok;

        IF NOT v_auth_ok THEN
            RAISE EXCEPTION 'legal_recast entry does not match a valid unconsumed approved legal_reopening_authorization_item';
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_enforce_depreciation_ledger_integrity ON asset_depreciation_entries;
CREATE TRIGGER trg_enforce_depreciation_ledger_integrity
BEFORE INSERT ON asset_depreciation_entries
FOR EACH ROW EXECUTE FUNCTION trg_fn_enforce_depreciation_ledger_integrity();

-- 2. Dual-table DEFERRABLE INITIALLY DEFERRED ledger-sum reconciliation trigger
CREATE OR REPLACE FUNCTION trg_fn_reconcile_depreciation_ledger_sum()
RETURNS TRIGGER AS $$
DECLARE
    v_company_id UUID;
    v_book_id UUID;
    v_asset_id UUID;
    v_profile_accum NUMERIC(18, 4);
    v_ledger_sum NUMERIC(18, 4);
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_company_id := OLD.company_id;
        v_book_id := OLD.book_id;
        v_asset_id := OLD.asset_id;
    ELSE
        v_company_id := NEW.company_id;
        v_book_id := NEW.book_id;
        v_asset_id := NEW.asset_id;
    END IF;

    SELECT accumulated_depreciation INTO v_profile_accum
      FROM asset_financials
     WHERE company_id = v_company_id
       AND book_id = v_book_id
       AND asset_id = v_asset_id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    SELECT COALESCE(SUM(depreciation_amount), 0) INTO v_ledger_sum
      FROM asset_depreciation_entries
     WHERE company_id = v_company_id
       AND book_id = v_book_id
       AND asset_id = v_asset_id;

    IF v_profile_accum IS DISTINCT FROM v_ledger_sum THEN
        RAISE EXCEPTION 'Deferred ledger reconciliation failed for asset %: profile accum (%) != ledger sum (%)',
            v_asset_id, v_profile_accum, v_ledger_sum;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_defer_reconcile_ledger_on_entries ON asset_depreciation_entries;
CREATE CONSTRAINT TRIGGER trg_defer_reconcile_ledger_on_entries
AFTER INSERT OR DELETE ON asset_depreciation_entries
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION trg_fn_reconcile_depreciation_ledger_sum();

DROP TRIGGER IF EXISTS trg_defer_reconcile_ledger_on_financials ON asset_financials;
CREATE CONSTRAINT TRIGGER trg_defer_reconcile_ledger_on_financials
AFTER INSERT OR UPDATE OF accumulated_depreciation ON asset_financials
DEFERRABLE INITIALLY DEFERRED
FOR EACH ROW EXECUTE FUNCTION trg_fn_reconcile_depreciation_ledger_sum();

-- 3. Updated asset_financials BEFORE UPDATE/DELETE trigger:
--    - Allows reversals via deferred ledger-sum trigger (removes accum < OLD.accum block)
--    - Blocks one-way HFS reversal (hfs_depreciation_suspended TRUE -> FALSE) in Stage 2A
--    - Supports AD-15 Controlled Option B via pure-SQL 11-column match (zero SET LOCAL, zero pgcrypto)
CREATE OR REPLACE FUNCTION trg_fn_prevent_asset_financial_retro_mutation()
RETURNS TRIGGER AS $$
DECLARE
    v_has_depreciation BOOLEAN;
    v_has_disposal BOOLEAN;
    v_basis_changed BOOLEAN;
    v_has_active_entries BOOLEAN;
    v_has_hard_locked_entry BOOLEAN;
    v_has_valid_approval BOOLEAN;
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'asset_financials cannot be truncated';
    END IF;

    IF TG_OP = 'DELETE' THEN
        SELECT EXISTS (
            SELECT 1 FROM asset_depreciation_entries
             WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
        ) INTO v_has_depreciation;
        SELECT EXISTS (
            SELECT 1 FROM asset_disposals
             WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
        ) INTO v_has_disposal;
        IF v_has_depreciation OR v_has_disposal THEN
            RAISE EXCEPTION 'asset_financials with posted depreciation or disposal records cannot be deleted';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.company_id IS DISTINCT FROM NEW.company_id
       OR OLD.book_id IS DISTINCT FROM NEW.book_id
       OR OLD.asset_id IS DISTINCT FROM NEW.asset_id THEN
        RAISE EXCEPTION 'asset_financials identity keys (company_id, book_id, asset_id) are immutable';
    END IF;

    IF OLD.financial_status = 'disposed' THEN
        RAISE EXCEPTION 'disposed asset_financials records are immutable';
    END IF;

    IF OLD.hfs_depreciation_suspended IS TRUE AND NEW.hfs_depreciation_suspended IS FALSE THEN
        RAISE EXCEPTION 'hfs_depreciation_suspended is one-way in Stage 2A and cannot be cleared directly';
    END IF;

    IF NEW.current_book_value IS DISTINCT FROM (NEW.capitalised_cost - NEW.accumulated_depreciation) THEN
        RAISE EXCEPTION 'asset_financials.current_book_value must equal capitalised_cost - accumulated_depreciation';
    END IF;

    SELECT EXISTS (
        SELECT 1 FROM asset_depreciation_entries
         WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
    ) INTO v_has_depreciation;

    IF v_has_depreciation THEN
        v_basis_changed := (
            OLD.capitalised_cost IS DISTINCT FROM NEW.capitalised_cost
            OR OLD.currency IS DISTINCT FROM NEW.currency
            OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
            OR OLD.depreciation_start_date IS DISTINCT FROM NEW.depreciation_start_date
            OR OLD.available_for_use_date IS DISTINCT FROM NEW.available_for_use_date
            OR OLD.transaction_currency IS DISTINCT FROM NEW.transaction_currency
            OR OLD.transaction_cost IS DISTINCT FROM NEW.transaction_cost
            OR OLD.historical_fx_rate IS DISTINCT FROM NEW.historical_fx_rate
            OR OLD.fx_rate_date IS DISTINCT FROM NEW.fx_rate_date
            OR OLD.fx_rate_source IS DISTINCT FROM NEW.fx_rate_source
        );

        IF v_basis_changed THEN
            SELECT EXISTS (
                SELECT 1 FROM asset_disposals
                 WHERE company_id = OLD.company_id AND book_id = OLD.book_id AND asset_id = OLD.asset_id
            ) INTO v_has_disposal;
            SELECT EXISTS (
                SELECT 1
                  FROM asset_depreciation_entries e
                 WHERE e.company_id = OLD.company_id AND e.book_id = OLD.book_id AND e.asset_id = OLD.asset_id
                   AND e.entry_type IN ('normal', 'catch_up')
                   AND NOT EXISTS (SELECT 1 FROM asset_depreciation_entries r WHERE r.reverses_entry_id = e.id)
            ) INTO v_has_active_entries;
            SELECT EXISTS (
                SELECT 1
                  FROM asset_depreciation_entries e
                  JOIN accounting_periods p ON p.company_id = e.company_id AND p.book_id = e.book_id AND p.id = e.accounting_period_id
                 WHERE e.company_id = OLD.company_id AND e.book_id = OLD.book_id AND e.asset_id = OLD.asset_id
                   AND p.status = 'hard_locked'
            ) INTO v_has_hard_locked_entry;

            IF OLD.currency IS DISTINCT FROM NEW.currency
               OR OLD.accumulated_depreciation IS DISTINCT FROM NEW.accumulated_depreciation
               OR OLD.financial_status IS DISTINCT FROM NEW.financial_status
               OR NEW.accumulated_depreciation != 0
               OR v_has_disposal OR v_has_active_entries OR v_has_hard_locked_entry THEN
                RAISE EXCEPTION 'historical basis of asset_financials cannot be mutated after depreciation posting';
            END IF;

            -- Pure-SQL 11-column AD-15 Controlled Option B verification (zero SET LOCAL, zero pgcrypto)
            SELECT EXISTS (
                SELECT 1
                  FROM asset_financial_basis_correction_approvals a
                 WHERE a.company_id = NEW.company_id
                   AND a.book_id = NEW.book_id
                   AND a.asset_financial_id = NEW.id
                   AND a.status = 'approved'
                   AND a.consumed_at IS NULL
                   AND a.approved_by_id IS NOT NULL
                   AND a.approved_by_id != a.requested_by_id
                   AND a.expires_at > CURRENT_TIMESTAMP
                   AND NEW.capitalised_cost IS NOT DISTINCT FROM a.target_capitalised_cost
                   AND NEW.residual_value IS NOT DISTINCT FROM a.target_residual_value
                   AND NEW.useful_life_months IS NOT DISTINCT FROM a.target_useful_life_months
                   AND NEW.depreciation_method IS NOT DISTINCT FROM a.target_depreciation_method
                   AND NEW.available_for_use_date IS NOT DISTINCT FROM a.target_available_for_use_date
                   AND NEW.wdv_annual_rate IS NOT DISTINCT FROM a.target_wdv_annual_rate
                   AND NEW.transaction_currency IS NOT DISTINCT FROM a.target_transaction_currency
                   AND NEW.transaction_cost IS NOT DISTINCT FROM a.target_transaction_cost
                   AND NEW.historical_fx_rate IS NOT DISTINCT FROM a.target_historical_fx_rate
                   AND NEW.fx_rate_date IS NOT DISTINCT FROM a.target_fx_rate_date
                   AND NEW.fx_rate_source IS NOT DISTINCT FROM a.target_fx_rate_source
            ) INTO v_has_valid_approval;

            IF NOT v_has_valid_approval THEN
                RAISE EXCEPTION 'historical basis mutation requires a valid unconsumed approved asset_financial_basis_correction_approvals record';
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 4. Updated accounting_periods trigger: unconditionally reject ANY UPDATE/DELETE when OLD.status = 'hard_locked'
CREATE OR REPLACE FUNCTION trg_fn_prevent_closed_period_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'accounting_periods cannot be truncated';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'accounting_periods records cannot be deleted';
    END IF;
    IF OLD.status = 'hard_locked' THEN
        RAISE EXCEPTION 'hard_locked accounting_periods records are permanently immutable';
    END IF;
    IF OLD.status = 'closed' THEN
        -- Allow either controlled reopen (closed -> open) OR 2-person hard_lock (closed -> hard_locked)
        IF NEW.status = 'open' THEN
            IF OLD.company_id IS DISTINCT FROM NEW.company_id
               OR OLD.book_id IS DISTINCT FROM NEW.book_id
               OR OLD.fiscal_year_label IS DISTINCT FROM NEW.fiscal_year_label
               OR OLD.period IS DISTINCT FROM NEW.period
               OR OLD.period_type IS DISTINCT FROM NEW.period_type
               OR OLD.start_date IS DISTINCT FROM NEW.start_date
               OR OLD.end_date IS DISTINCT FROM NEW.end_date
               OR NEW.reopened_by_id IS NULL
               OR NEW.reopened_at IS NULL
               OR NULLIF(BTRIM(COALESCE(NEW.reopen_reason, '')), '') IS NULL THEN
                RAISE EXCEPTION 'closed accounting_periods can only reopen with non-blank reopen_reason and unchanged calendar fields';
            END IF;
        ELSIF NEW.status = 'hard_locked' THEN
            IF OLD.company_id IS DISTINCT FROM NEW.company_id
               OR OLD.book_id IS DISTINCT FROM NEW.book_id
               OR OLD.fiscal_year_label IS DISTINCT FROM NEW.fiscal_year_label
               OR OLD.period IS DISTINCT FROM NEW.period
               OR OLD.period_type IS DISTINCT FROM NEW.period_type
               OR OLD.start_date IS DISTINCT FROM NEW.start_date
               OR OLD.end_date IS DISTINCT FROM NEW.end_date
               OR NEW.hard_lock_requested_by_id IS NULL
               OR NEW.hard_lock_approved_by_id IS NULL
               OR NEW.hard_lock_approved_by_id = NEW.hard_lock_requested_by_id
               OR NEW.hard_locked_at IS NULL
               OR NULLIF(BTRIM(COALESCE(NEW.hard_lock_reason, '')), '') IS NULL THEN
                RAISE EXCEPTION 'hard_lock requires distinct requester/approver, timestamp, and non-blank reason';
            END IF;
        ELSIF NEW.status = 'closed' THEN
            -- Allow recording hard_lock_requested_by_id while closed (step 1 of 2-step hard-lock)
            IF OLD.company_id IS DISTINCT FROM NEW.company_id
               OR OLD.book_id IS DISTINCT FROM NEW.book_id
               OR OLD.fiscal_year_label IS DISTINCT FROM NEW.fiscal_year_label
               OR OLD.period IS DISTINCT FROM NEW.period
               OR OLD.period_type IS DISTINCT FROM NEW.period_type
               OR OLD.start_date IS DISTINCT FROM NEW.start_date
               OR OLD.end_date IS DISTINCT FROM NEW.end_date
               OR NEW.hard_lock_requested_by_id IS NULL THEN
                RAISE EXCEPTION 'closed accounting_periods are immutable except audited reopen or hard-lock request/approval';
            END IF;
        ELSE
            RAISE EXCEPTION 'invalid transition from closed accounting_periods status';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 5. depreciation_runs & depreciation_run_items immutability trigger
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION '% records cannot be deleted or truncated', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME = 'depreciation_runs' AND OLD.status IN ('posted', 'cancelled') THEN
        RAISE EXCEPTION 'posted or cancelled depreciation_runs records are immutable';
    END IF;
    IF TG_TABLE_NAME = 'depreciation_run_items' THEN
        IF EXISTS (
            SELECT 1 FROM depreciation_runs r
             WHERE r.company_id = OLD.company_id AND r.book_id = OLD.book_id AND r.id = OLD.run_id
               AND r.status IN ('posted', 'cancelled')
        ) THEN
            RAISE EXCEPTION 'depreciation_run_items of posted or cancelled runs are immutable';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_mutate_depreciation_runs ON depreciation_runs;
CREATE TRIGGER trg_no_mutate_depreciation_runs
BEFORE UPDATE OR DELETE ON depreciation_runs
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_depreciation_runs ON depreciation_runs;
CREATE TRIGGER trg_no_truncate_depreciation_runs
BEFORE TRUNCATE ON depreciation_runs
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();

DROP TRIGGER IF EXISTS trg_no_mutate_depreciation_run_items ON depreciation_run_items;
CREATE TRIGGER trg_no_mutate_depreciation_run_items
BEFORE UPDATE OR DELETE ON depreciation_run_items
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_depreciation_run_items ON depreciation_run_items;
CREATE TRIGGER trg_no_truncate_depreciation_run_items
BEFORE TRUNCATE ON depreciation_run_items
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();

-- 6. legal_reopening_authorizations & items immutability trigger
CREATE OR REPLACE FUNCTION trg_fn_prevent_legal_reopening_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION '% records cannot be deleted or truncated', TG_TABLE_NAME;
    END IF;
    IF TG_TABLE_NAME = 'legal_reopening_authorizations' THEN
        IF OLD.status IN ('executed', 'expired', 'revoked') THEN
            RAISE EXCEPTION 'terminal legal_reopening_authorizations records are immutable';
        END IF;
        IF OLD.status = 'approved' THEN
            IF OLD.statutory_section IS DISTINCT FROM NEW.statutory_section
               OR OLD.tribunal_or_court_name IS DISTINCT FROM NEW.tribunal_or_court_name
               OR OLD.order_reference_number IS DISTINCT FROM NEW.order_reference_number
               OR OLD.order_date IS DISTINCT FROM NEW.order_date
               OR OLD.board_resolution_reference IS DISTINCT FROM NEW.board_resolution_reference
               OR OLD.statutory_auditor_acknowledgement_ref IS DISTINCT FROM NEW.statutory_auditor_acknowledgement_ref
               OR OLD.lookback_fy_count IS DISTINCT FROM NEW.lookback_fy_count
               OR OLD.requested_by_id IS DISTINCT FROM NEW.requested_by_id
               OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
               OR OLD.expires_at IS DISTINCT FROM NEW.expires_at THEN
                RAISE EXCEPTION 'approved legal_reopening_authorizations evidence fields are immutable';
            END IF;
        END IF;
    ELSIF TG_TABLE_NAME = 'legal_reopening_authorization_items' THEN
        IF OLD.consumed_at IS NOT NULL THEN
            RAISE EXCEPTION 'consumed legal_reopening_authorization_items are immutable';
        END IF;
        IF OLD.authorization_id IS DISTINCT FROM NEW.authorization_id
           OR OLD.company_id IS DISTINCT FROM NEW.company_id
           OR OLD.book_id IS DISTINCT FROM NEW.book_id
           OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
           OR OLD.accounting_period_id IS DISTINCT FROM NEW.accounting_period_id
           OR OLD.delta_amount IS DISTINCT FROM NEW.delta_amount THEN
            RAISE EXCEPTION 'legal_reopening_authorization_items manifest fields are immutable';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_mutate_legal_reopening_auth ON legal_reopening_authorizations;
CREATE TRIGGER trg_no_mutate_legal_reopening_auth
BEFORE UPDATE OR DELETE ON legal_reopening_authorizations
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_legal_reopening_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_legal_reopening_auth ON legal_reopening_authorizations;
CREATE TRIGGER trg_no_truncate_legal_reopening_auth
BEFORE TRUNCATE ON legal_reopening_authorizations
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_legal_reopening_mutation();

DROP TRIGGER IF EXISTS trg_no_mutate_legal_reopening_items ON legal_reopening_authorization_items;
CREATE TRIGGER trg_no_mutate_legal_reopening_items
BEFORE UPDATE OR DELETE ON legal_reopening_authorization_items
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_legal_reopening_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_legal_reopening_items ON legal_reopening_authorization_items;
CREATE TRIGGER trg_no_truncate_legal_reopening_items
BEFORE TRUNCATE ON legal_reopening_authorization_items
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_legal_reopening_mutation();

-- 7. asset_financial_basis_correction_approvals immutability trigger
CREATE OR REPLACE FUNCTION trg_fn_prevent_basis_correction_approval_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'asset_financial_basis_correction_approvals cannot be deleted or truncated';
    END IF;
    IF OLD.status IN ('consumed', 'rejected', 'expired', 'invalidated') THEN
        RAISE EXCEPTION 'terminal asset_financial_basis_correction_approvals records are immutable';
    END IF;
    IF OLD.status = 'approved' THEN
        IF OLD.correction_reason IS DISTINCT FROM NEW.correction_reason
           OR OLD.requested_by_id IS DISTINCT FROM NEW.requested_by_id
           OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
           OR OLD.target_capitalised_cost IS DISTINCT FROM NEW.target_capitalised_cost
           OR OLD.target_residual_value IS DISTINCT FROM NEW.target_residual_value
           OR OLD.target_useful_life_months IS DISTINCT FROM NEW.target_useful_life_months
           OR OLD.target_depreciation_method IS DISTINCT FROM NEW.target_depreciation_method
           OR OLD.target_available_for_use_date IS DISTINCT FROM NEW.target_available_for_use_date
           OR OLD.target_wdv_annual_rate IS DISTINCT FROM NEW.target_wdv_annual_rate
           OR OLD.target_transaction_currency IS DISTINCT FROM NEW.target_transaction_currency
           OR OLD.target_transaction_cost IS DISTINCT FROM NEW.target_transaction_cost
           OR OLD.target_historical_fx_rate IS DISTINCT FROM NEW.target_historical_fx_rate
           OR OLD.target_fx_rate_date IS DISTINCT FROM NEW.target_fx_rate_date
           OR OLD.target_fx_rate_source IS DISTINCT FROM NEW.target_fx_rate_source THEN
            RAISE EXCEPTION 'approved basis correction target columns and reason are immutable';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_mutate_basis_corr_approvals ON asset_financial_basis_correction_approvals;
CREATE TRIGGER trg_no_mutate_basis_corr_approvals
BEFORE UPDATE OR DELETE ON asset_financial_basis_correction_approvals
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_basis_correction_approval_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_basis_corr_approvals ON asset_financial_basis_correction_approvals;
CREATE TRIGGER trg_no_truncate_basis_corr_approvals
BEFORE TRUNCATE ON asset_financial_basis_correction_approvals
FOR EACH STATEMENT EXECUTE FUNCTION trg_fn_prevent_basis_correction_approval_mutation();
"""

_PG_S2_TRIGGERS_DROP_DDL = """
DROP TRIGGER IF EXISTS trg_no_truncate_basis_corr_approvals ON asset_financial_basis_correction_approvals;
DROP TRIGGER IF EXISTS trg_no_mutate_basis_corr_approvals ON asset_financial_basis_correction_approvals;
DROP FUNCTION IF EXISTS trg_fn_prevent_basis_correction_approval_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_legal_reopening_items ON legal_reopening_authorization_items;
DROP TRIGGER IF EXISTS trg_no_mutate_legal_reopening_items ON legal_reopening_authorization_items;
DROP TRIGGER IF EXISTS trg_no_truncate_legal_reopening_auth ON legal_reopening_authorizations;
DROP TRIGGER IF EXISTS trg_no_mutate_legal_reopening_auth ON legal_reopening_authorizations;
DROP FUNCTION IF EXISTS trg_fn_prevent_legal_reopening_mutation();

DROP TRIGGER IF EXISTS trg_no_truncate_depreciation_run_items ON depreciation_run_items;
DROP TRIGGER IF EXISTS trg_no_mutate_depreciation_run_items ON depreciation_run_items;
DROP TRIGGER IF EXISTS trg_no_truncate_depreciation_runs ON depreciation_runs;
DROP TRIGGER IF EXISTS trg_no_mutate_depreciation_runs ON depreciation_runs;
DROP FUNCTION IF EXISTS trg_fn_prevent_depreciation_run_mutation();

DROP TRIGGER IF EXISTS trg_defer_reconcile_ledger_on_financials ON asset_financials;
DROP TRIGGER IF EXISTS trg_defer_reconcile_ledger_on_entries ON asset_depreciation_entries;
DROP FUNCTION IF EXISTS trg_fn_reconcile_depreciation_ledger_sum();

DROP TRIGGER IF EXISTS trg_enforce_depreciation_ledger_integrity ON asset_depreciation_entries;
DROP FUNCTION IF EXISTS trg_fn_enforce_depreciation_ledger_integrity();

-- REV-HIGH-05: Restore Stage 1 (20261225_s1_fin_immutability) trigger functions so downgrade
-- does not leave Stage 2A functions referencing dropped tables/columns attached.
CREATE OR REPLACE FUNCTION trg_fn_prevent_closed_period_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF (TG_OP = 'TRUNCATE') THEN
        RAISE EXCEPTION 'accounting_periods cannot be truncated';
    END IF;
    IF (TG_OP = 'DELETE') THEN
        IF (OLD.status = 'closed') THEN
            RAISE EXCEPTION 'Closed accounting_periods records cannot be deleted';
        END IF;
        RETURN OLD;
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
"""


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('companies'):
        return

    # 1. legal_reopening_authorizations
    op.create_table(
        'legal_reopening_authorizations',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('statutory_section', sa.String(32), nullable=False),
        sa.Column('tribunal_or_court_name', sa.String(256), nullable=False),
        sa.Column('order_reference_number', sa.String(128), nullable=False),
        sa.Column('order_date', sa.Date(), nullable=False),
        sa.Column('board_resolution_reference', sa.String(128), nullable=False),
        sa.Column('statutory_auditor_acknowledgement_ref', sa.String(128), nullable=False),
        sa.Column('lookback_fy_count', sa.Integer(), nullable=False),
        sa.Column('requested_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('approved_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('status', sa.String(24), nullable=False, server_default='pending_approval'),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('company_id', 'book_id', 'id', name='uq_legal_reopening_auth_company_book_id'),
        sa.CheckConstraint("statutory_section IN ('companies_act_sec_130', 'companies_act_sec_131')", name='ck_legal_reopening_auth_section'),
        sa.CheckConstraint(
            "(statutory_section = 'companies_act_sec_130' AND lookback_fy_count >= 1 AND lookback_fy_count <= 8) OR "
            "(statutory_section = 'companies_act_sec_131' AND lookback_fy_count >= 1 AND lookback_fy_count <= 3)",
            name='ck_legal_reopening_auth_lookback',
        ),
        sa.CheckConstraint("status IN ('pending_approval', 'approved', 'executed', 'expired', 'revoked')", name='ck_legal_reopening_auth_status'),
        sa.CheckConstraint("status != 'approved' OR expires_at IS NOT NULL", name='ck_legal_reopening_auth_expires'),
        sa.CheckConstraint('approved_by_id IS NULL OR approved_by_id != requested_by_id', name='ck_legal_reopening_auth_sod'),
        sa.CheckConstraint("(status = 'executed' AND consumed_at IS NOT NULL) OR (status != 'executed' AND consumed_at IS NULL)", name='ck_legal_reopening_auth_consumed'),
        sa.ForeignKeyConstraint(['company_id', 'book_id'], ['asset_books.company_id', 'asset_books.id'], ondelete='RESTRICT', name='fk_legal_reopening_auth_company_book'),
    )
    op.create_index('ix_legal_reopening_auth_company_book_status', 'legal_reopening_authorizations', ['company_id', 'book_id', 'status'])

    # 2. legal_reopening_authorization_items
    op.create_table(
        'legal_reopening_authorization_items',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('authorization_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('company_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('asset_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('accounting_period_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('delta_amount', sa.Numeric(18, 4), nullable=False),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('company_id', 'book_id', 'id', name='uq_legal_reopening_items_company_book_id'),
        sa.UniqueConstraint('authorization_id', 'asset_id', 'accounting_period_id', name='uq_legal_reopening_items_auth_asset_period'),
        sa.CheckConstraint('delta_amount != 0', name='ck_legal_reopening_items_delta_nonzero'),
        sa.ForeignKeyConstraint(
            ['company_id', 'book_id', 'authorization_id'],
            ['legal_reopening_authorizations.company_id', 'legal_reopening_authorizations.book_id', 'legal_reopening_authorizations.id'],
            ondelete='RESTRICT',
            name='fk_legal_reopening_items_auth',
        ),
        sa.ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(
            ['company_id', 'book_id', 'accounting_period_id'],
            ['accounting_periods.company_id', 'accounting_periods.book_id', 'accounting_periods.id'],
            ondelete='RESTRICT',
            name='fk_legal_reopening_items_period',
        ),
    )

    # 3. asset_financial_basis_correction_approvals (AD-15 Controlled Option B — 11 typed target_* cols)
    op.create_table(
        'asset_financial_basis_correction_approvals',
        sa.Column('id', sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column('company_id', sa.Uuid(as_uuid=True), sa.ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('book_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('asset_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('asset_financial_id', sa.Uuid(as_uuid=True), nullable=False),
        sa.Column('requested_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('requested_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column('approved_by_id', sa.Uuid(as_uuid=True), sa.ForeignKey('users.id', ondelete='RESTRICT'), nullable=True),
        sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('correction_reason', sa.Text(), nullable=False),
        sa.Column('target_capitalised_cost', sa.Numeric(18, 4), nullable=False),
        sa.Column('target_residual_value', sa.Numeric(18, 4), nullable=False),
        sa.Column('target_useful_life_months', sa.Integer(), nullable=False),
        sa.Column('target_depreciation_method', sa.String(32), nullable=False),
        sa.Column('target_available_for_use_date', sa.Date(), nullable=True),
        sa.Column('target_wdv_annual_rate', sa.Numeric(7, 4), nullable=True),
        sa.Column('target_transaction_currency', sa.String(3), nullable=True),
        sa.Column('target_transaction_cost', sa.Numeric(18, 4), nullable=True),
        sa.Column('target_historical_fx_rate', sa.Numeric(18, 8), nullable=True),
        sa.Column('target_fx_rate_date', sa.Date(), nullable=True),
        sa.Column('target_fx_rate_source', sa.String(64), nullable=True),
        sa.Column('status', sa.String(24), nullable=False, server_default='pending_approval'),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint('company_id', 'book_id', 'id', name='uq_basis_corr_approvals_company_book_id'),
        sa.CheckConstraint("status IN ('pending_approval', 'approved', 'consumed', 'rejected', 'expired', 'invalidated')", name='ck_basis_corr_approvals_status'),
        sa.CheckConstraint('LENGTH(TRIM(correction_reason)) > 0', name='ck_basis_corr_approvals_reason_nonblank'),
        sa.CheckConstraint("status != 'approved' OR expires_at IS NOT NULL", name='ck_basis_corr_approvals_expires'),
        sa.CheckConstraint('approved_by_id IS NULL OR approved_by_id != requested_by_id', name='ck_basis_corr_approvals_sod'),
        sa.CheckConstraint("(status = 'consumed' AND consumed_at IS NOT NULL) OR (status != 'consumed' AND consumed_at IS NULL)", name='ck_basis_corr_approvals_consumed'),
        sa.ForeignKeyConstraint(['company_id', 'book_id'], ['asset_books.company_id', 'asset_books.id'], ondelete='RESTRICT', name='fk_basis_corr_approvals_company_book'),
        sa.ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        sa.ForeignKeyConstraint(['company_id', 'book_id', 'asset_financial_id'], ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.id'], ondelete='RESTRICT', name='fk_basis_corr_approvals_financial'),
    )
    op.create_index('ix_basis_corr_approvals_scope_status', 'asset_financial_basis_correction_approvals', ['company_id', 'book_id', 'asset_financial_id', 'status'])

    # 4. asset_depreciation_entries: legal_authorization_item_id + atomic constraint swap + PG triggers
    op.add_column('asset_depreciation_entries', sa.Column('legal_authorization_item_id', sa.Uuid(as_uuid=True), nullable=True))
    op.create_index(
        'uq_asset_deprec_entries_single_reversal',
        'asset_depreciation_entries',
        ['reverses_entry_id'],
        unique=True,
        postgresql_where=sa.text('reverses_entry_id IS NOT NULL'),
        sqlite_where=sa.text('reverses_entry_id IS NOT NULL'),
    )
    if is_pg:
        op.create_foreign_key(
            'fk_asset_deprec_entries_legal_item',
            'asset_depreciation_entries',
            'legal_reopening_authorization_items',
            ['company_id', 'book_id', 'legal_authorization_item_id'],
            ['company_id', 'book_id', 'id'],
            ondelete='RESTRICT',
        )
        op.drop_constraint('ck_asset_deprec_entries_amount', 'asset_depreciation_entries', type_='check')
        op.create_check_constraint(
            'ck_asset_deprec_entries_amount',
            'asset_depreciation_entries',
            "(entry_type = 'normal' AND depreciation_amount >= 0) OR "
            "(entry_type = 'catch_up' AND depreciation_amount > 0) OR "
            "(entry_type = 'reversal' AND depreciation_amount < 0) OR "
            "(entry_type = 'legal_recast' AND depreciation_amount != 0)",
        )
        op.create_check_constraint(
            'ck_asset_deprec_entries_reversal_integrity',
            'asset_depreciation_entries',
            "(entry_type IN ('normal', 'catch_up') AND reverses_entry_id IS NULL AND legal_authorization_item_id IS NULL) OR "
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL AND legal_authorization_item_id IS NULL AND reversal_reason IS NOT NULL AND LENGTH(TRIM(reversal_reason)) > 0) OR "
            "(entry_type = 'legal_recast' AND reverses_entry_id IS NULL AND legal_authorization_item_id IS NOT NULL)",
        )
        op.drop_constraint('uq_asset_deprec_entries_company_book_asset_period_type', 'asset_depreciation_entries', type_='unique')
        op.execute(_PG_S2_TRIGGERS_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if not is_pg and not sa.inspect(bind).has_table('companies'):
        return

    if is_pg:
        op.execute(_PG_S2_TRIGGERS_DROP_DDL)
        op.create_unique_constraint(
            'uq_asset_deprec_entries_company_book_asset_period_type',
            'asset_depreciation_entries',
            ['company_id', 'book_id', 'asset_id', 'period', 'entry_type'],
        )
        op.drop_constraint('ck_asset_deprec_entries_reversal_integrity', 'asset_depreciation_entries', type_='check')
        op.drop_constraint('ck_asset_deprec_entries_amount', 'asset_depreciation_entries', type_='check')
        op.create_check_constraint('ck_asset_deprec_entries_amount', 'asset_depreciation_entries', 'depreciation_amount >= 0')
        op.drop_constraint('fk_asset_deprec_entries_legal_item', 'asset_depreciation_entries', type_='foreignkey')
    op.drop_index('uq_asset_deprec_entries_single_reversal', table_name='asset_depreciation_entries')
    op.drop_column('asset_depreciation_entries', 'legal_authorization_item_id')

    op.drop_index('ix_basis_corr_approvals_scope_status', table_name='asset_financial_basis_correction_approvals')
    op.drop_table('asset_financial_basis_correction_approvals')

    op.drop_table('legal_reopening_authorization_items')
    op.drop_index('ix_legal_reopening_auth_company_book_status', table_name='legal_reopening_authorizations')
    op.drop_table('legal_reopening_authorizations')
