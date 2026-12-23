"""Stage 2A Wave 1 Security & PG16 Trigger Integrity Hardening (REV-CRIT-03, REV-HIGH-01).

Revision ID: 20261229_s2_wave1_triggers
Revises: 20261228_s2_cp4_sec131_hardening
Create Date: 2026-12-29
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

revision = '20261229_s2_wave1_triggers'
down_revision = '20261228_s2_cp4_sec131_hardening'
branch_labels = None
depends_on = None


_PG_WAVE1_TRIGGERS_DDL = """
-- 1. Hardened BEFORE INSERT depreciation ledger integrity trigger:
--    - Blocks NULL accounting_period_id bypass (REV-HIGH-01 #1)
--    - Enforces accounting_periods.status = 'hard_locked' on legal_recast (REV-HIGH-01 #2)
CREATE OR REPLACE FUNCTION trg_fn_enforce_depreciation_ledger_integrity()
RETURNS TRIGGER AS $$
DECLARE
    v_period_status VARCHAR(16);
    v_book_has_periods BOOLEAN;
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

    IF NEW.accounting_period_id IS NULL THEN
        IF NEW.entry_type IN ('catch_up', 'reversal', 'legal_recast') THEN
            RAISE EXCEPTION 'accounting_period_id is required for % depreciation entries', NEW.entry_type;
        END IF;
        SELECT EXISTS (
            SELECT 1 FROM accounting_periods
             WHERE company_id = NEW.company_id
               AND book_id = NEW.book_id
        ) INTO v_book_has_periods;
        IF v_book_has_periods THEN
            RAISE EXCEPTION 'accounting_period_id is required when accounting_periods exist for book %', NEW.book_id;
        END IF;
    ELSE
        SELECT status INTO v_period_status
          FROM accounting_periods
         WHERE company_id = NEW.company_id
           AND book_id = NEW.book_id
           AND id = NEW.accounting_period_id;

        IF NOT FOUND THEN
            RAISE EXCEPTION 'accounting_period_id % not found in book scope', NEW.accounting_period_id;
        END IF;

        IF NEW.entry_type IN ('normal', 'catch_up', 'reversal') AND v_period_status IS DISTINCT FROM 'open' THEN
            RAISE EXCEPTION 'Cannot post % depreciation entry into non-open period (status=%)', NEW.entry_type, v_period_status;
        END IF;

        IF NEW.entry_type = 'legal_recast' AND v_period_status IS DISTINCT FROM 'hard_locked' THEN
            RAISE EXCEPTION 'legal_recast entries may only target hard_locked accounting periods (status=%)', v_period_status;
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
              JOIN accounting_periods p
                ON p.company_id = i.company_id
               AND p.book_id = i.book_id
               AND p.id = i.accounting_period_id
             WHERE i.id = NEW.legal_authorization_item_id
               AND i.company_id = NEW.company_id
               AND i.book_id = NEW.book_id
               AND i.asset_id = NEW.asset_id
               AND i.accounting_period_id = NEW.accounting_period_id
               AND i.delta_amount = NEW.depreciation_amount
               AND i.consumed_at IS NULL
               AND p.status = 'hard_locked'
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

-- 2. Hardened asset_financials trigger:
--    - Blocks unapproved depreciation_start_date mutation & financial_status='draft' regression (REV-HIGH-01 #5)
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

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.company_id IS DISTINCT FROM NEW.company_id
       OR OLD.book_id IS DISTINCT FROM NEW.book_id
       OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'asset_financials identity keys (id, company_id, book_id, asset_id, created_at) are immutable';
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
        IF NEW.financial_status = 'draft' THEN
            RAISE EXCEPTION 'asset_financials cannot revert to draft after depreciation posting';
        END IF;
        IF OLD.depreciation_start_date IS DISTINCT FROM NEW.depreciation_start_date THEN
            RAISE EXCEPTION 'asset_financials.depreciation_start_date is immutable after depreciation posting';
        END IF;

        v_basis_changed := (
            OLD.capitalised_cost IS DISTINCT FROM NEW.capitalised_cost
            OR OLD.currency IS DISTINCT FROM NEW.currency
            OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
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

-- 3. Hardened accounting_periods trigger (REV-CRIT-03):
--    - Unconditionally freezes identity & calendar columns across ALL statuses
--    - Restores open-period transition guard (blocks open -> hard_locked & calendar mutation)
--    - Enforces 2-person hard-lock workflow without mutating close/reopen audit history
CREATE OR REPLACE FUNCTION trg_fn_prevent_closed_period_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        RAISE EXCEPTION 'accounting_periods cannot be truncated';
    END IF;
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'accounting_periods records cannot be deleted';
    END IF;

    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.company_id IS DISTINCT FROM NEW.company_id
       OR OLD.book_id IS DISTINCT FROM NEW.book_id
       OR OLD.fiscal_year_label IS DISTINCT FROM NEW.fiscal_year_label
       OR OLD.period IS DISTINCT FROM NEW.period
       OR OLD.period_type IS DISTINCT FROM NEW.period_type
       OR OLD.start_date IS DISTINCT FROM NEW.start_date
       OR OLD.end_date IS DISTINCT FROM NEW.end_date
       OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
        RAISE EXCEPTION 'Calendar and identity columns of accounting_periods are strictly immutable';
    END IF;

    IF OLD.status = 'hard_locked' THEN
        RAISE EXCEPTION 'hard_locked accounting_periods records are permanently immutable';
    END IF;

    IF OLD.status = 'open' THEN
        IF NEW.status IS DISTINCT FROM 'closed'
           OR NEW.closed_by_id IS NULL
           OR NEW.closed_at IS NULL
           OR (OLD.closed_at IS NOT NULL AND NEW.closed_at IS NOT DISTINCT FROM OLD.closed_at)
           OR OLD.reopened_by_id IS DISTINCT FROM NEW.reopened_by_id
           OR OLD.reopened_at IS DISTINCT FROM NEW.reopened_at
           OR OLD.reopen_reason IS DISTINCT FROM NEW.reopen_reason
           OR NEW.hard_lock_requested_by_id IS NOT NULL
           OR NEW.hard_lock_approved_by_id IS NOT NULL
           OR NEW.hard_locked_at IS NOT NULL THEN
            RAISE EXCEPTION 'Open accounting_periods only permit controlled period close without altering reopen or hard-lock fields';
        END IF;
    ELSIF OLD.status = 'closed' THEN
        IF NEW.status = 'open' THEN
            IF NEW.reopened_by_id IS NULL
               OR NEW.reopened_at IS NULL
               OR NULLIF(BTRIM(COALESCE(NEW.reopen_reason, '')), '') IS NULL
               OR (OLD.reopened_at IS NOT NULL AND NEW.reopened_at IS NOT DISTINCT FROM OLD.reopened_at)
               OR OLD.closed_by_id IS DISTINCT FROM NEW.closed_by_id
               OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
               OR NEW.hard_lock_approved_by_id IS NOT NULL
               OR NEW.hard_locked_at IS NOT NULL THEN
                RAISE EXCEPTION 'closed accounting_periods can only reopen with non-blank reopen_reason and unchanged close audit history';
            END IF;
        ELSIF NEW.status = 'hard_locked' THEN
            IF OLD.hard_lock_requested_by_id IS NULL
               OR NEW.hard_lock_requested_by_id IS DISTINCT FROM OLD.hard_lock_requested_by_id
               OR NEW.hard_lock_approved_by_id IS NULL
               OR NEW.hard_lock_approved_by_id = OLD.hard_lock_requested_by_id
               OR NEW.hard_locked_at IS NULL
               OR NULLIF(BTRIM(COALESCE(NEW.hard_lock_reason, '')), '') IS NULL
               OR OLD.closed_by_id IS DISTINCT FROM NEW.closed_by_id
               OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
               OR OLD.reopened_by_id IS DISTINCT FROM NEW.reopened_by_id
               OR OLD.reopened_at IS DISTINCT FROM NEW.reopened_at
               OR OLD.reopen_reason IS DISTINCT FROM NEW.reopen_reason THEN
                RAISE EXCEPTION 'hard_lock requires prior request, distinct approver, timestamp, non-blank reason, and unchanged audit history';
            END IF;
        ELSIF NEW.status = 'closed' THEN
            -- Step 1 of 2-step hard-lock: allow setting hard_lock_requested_by_id once without altering close/reopen audit fields
            IF OLD.hard_lock_requested_by_id IS NOT NULL
               OR NEW.hard_lock_requested_by_id IS NULL
               OR NEW.hard_lock_approved_by_id IS NOT NULL
               OR NEW.hard_locked_at IS NOT NULL
               OR NULLIF(BTRIM(COALESCE(NEW.hard_lock_reason, '')), '') IS NULL
               OR OLD.closed_by_id IS DISTINCT FROM NEW.closed_by_id
               OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
               OR OLD.reopened_by_id IS DISTINCT FROM NEW.reopened_by_id
               OR OLD.reopened_at IS DISTINCT FROM NEW.reopened_at
               OR OLD.reopen_reason IS DISTINCT FROM NEW.reopen_reason THEN
                RAISE EXCEPTION 'closed accounting_periods only permit a single audited hard-lock request without altering close/reopen history';
            END IF;
        ELSE
            RAISE EXCEPTION 'invalid transition from closed accounting_periods status';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 4. Hardened depreciation_runs & depreciation_run_items trigger:
--    - Adds BEFORE INSERT guard on depreciation_run_items preventing post-approval/post-commit injection (REV-HIGH-01 #3)
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION '% records cannot be deleted or truncated', TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'INSERT' AND TG_TABLE_NAME = 'depreciation_run_items' THEN
        IF EXISTS (
            SELECT 1 FROM depreciation_runs r
             WHERE r.company_id = NEW.company_id AND r.book_id = NEW.book_id AND r.id = NEW.run_id
               AND r.status IN ('approved', 'posted', 'cancelled')
        ) THEN
            RAISE EXCEPTION 'Cannot insert depreciation_run_items into approved, posted, or cancelled run';
        END IF;
        RETURN NEW;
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

DROP TRIGGER IF EXISTS trg_no_insert_depreciation_run_items ON depreciation_run_items;
CREATE TRIGGER trg_no_insert_depreciation_run_items
BEFORE INSERT ON depreciation_run_items
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();

-- 5. Hardened legal_reopening_authorizations & items trigger (REV-HIGH-01 #3 & #4):
--    - Blocks post-approval INSERT into legal_reopening_authorization_items
--    - Freezes identity columns across all statuses (including pending_approval)
--    - Prevents approved -> pending_approval rollback
CREATE OR REPLACE FUNCTION trg_fn_prevent_legal_reopening_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION '% records cannot be deleted or truncated', TG_TABLE_NAME;
    END IF;
    IF TG_OP = 'INSERT' AND TG_TABLE_NAME = 'legal_reopening_authorization_items' THEN
        IF NOT EXISTS (
            SELECT 1 FROM legal_reopening_authorizations a
             WHERE a.company_id = NEW.company_id
               AND a.book_id = NEW.book_id
               AND a.id = NEW.authorization_id
               AND a.status = 'pending_approval'
        ) THEN
            RAISE EXCEPTION 'Cannot insert legal_reopening_authorization_items into non-pending authorization';
        END IF;
        RETURN NEW;
    END IF;
    IF TG_TABLE_NAME = 'legal_reopening_authorizations' THEN
        IF OLD.id IS DISTINCT FROM NEW.id
           OR OLD.company_id IS DISTINCT FROM NEW.company_id
           OR OLD.book_id IS DISTINCT FROM NEW.book_id
           OR OLD.requested_by_id IS DISTINCT FROM NEW.requested_by_id
           OR OLD.requested_at IS DISTINCT FROM NEW.requested_at THEN
            RAISE EXCEPTION 'legal_reopening_authorizations identity and requester columns are immutable';
        END IF;
        IF OLD.status IN ('executed', 'expired', 'revoked') THEN
            RAISE EXCEPTION 'terminal legal_reopening_authorizations records are immutable';
        END IF;
        IF OLD.status = 'approved' THEN
            IF NEW.status NOT IN ('approved', 'executed', 'expired', 'revoked') THEN
                RAISE EXCEPTION 'approved legal_reopening_authorizations cannot revert to %', NEW.status;
            END IF;
            IF OLD.statutory_section IS DISTINCT FROM NEW.statutory_section
               OR OLD.tribunal_or_court_name IS DISTINCT FROM NEW.tribunal_or_court_name
               OR OLD.order_reference_number IS DISTINCT FROM NEW.order_reference_number
               OR OLD.order_date IS DISTINCT FROM NEW.order_date
               OR OLD.board_resolution_reference IS DISTINCT FROM NEW.board_resolution_reference
               OR OLD.statutory_auditor_acknowledgement_ref IS DISTINCT FROM NEW.statutory_auditor_acknowledgement_ref
               OR OLD.lookback_fy_count IS DISTINCT FROM NEW.lookback_fy_count
               OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
               OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
               OR OLD.expires_at IS DISTINCT FROM NEW.expires_at THEN
                RAISE EXCEPTION 'approved legal_reopening_authorizations evidence and approval fields are immutable';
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

DROP TRIGGER IF EXISTS trg_no_insert_legal_reopening_items ON legal_reopening_authorization_items;
CREATE TRIGGER trg_no_insert_legal_reopening_items
BEFORE INSERT ON legal_reopening_authorization_items
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_legal_reopening_mutation();

-- 6. Hardened asset_financial_basis_correction_approvals trigger (REV-HIGH-01 #4):
--    - Freezes identity columns across all statuses
--    - Freezes expires_at & approved_at and prevents approved -> pending_approval rollback
CREATE OR REPLACE FUNCTION trg_fn_prevent_basis_correction_approval_mutation()
RETURNS TRIGGER AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'asset_financial_basis_correction_approvals cannot be deleted or truncated';
    END IF;
    IF OLD.id IS DISTINCT FROM NEW.id
       OR OLD.company_id IS DISTINCT FROM NEW.company_id
       OR OLD.book_id IS DISTINCT FROM NEW.book_id
       OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
       OR OLD.asset_financial_id IS DISTINCT FROM NEW.asset_financial_id
       OR OLD.requested_by_id IS DISTINCT FROM NEW.requested_by_id
       OR OLD.requested_at IS DISTINCT FROM NEW.requested_at THEN
        RAISE EXCEPTION 'asset_financial_basis_correction_approvals identity and requester columns are immutable';
    END IF;
    IF OLD.status IN ('consumed', 'rejected', 'expired', 'invalidated') THEN
        RAISE EXCEPTION 'terminal asset_financial_basis_correction_approvals records are immutable';
    END IF;
    IF OLD.status = 'approved' THEN
        IF NEW.status NOT IN ('approved', 'consumed', 'rejected', 'expired', 'invalidated') THEN
            RAISE EXCEPTION 'approved basis correction approval cannot revert to %', NEW.status;
        END IF;
        IF OLD.correction_reason IS DISTINCT FROM NEW.correction_reason
           OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
           OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
           OR OLD.expires_at IS DISTINCT FROM NEW.expires_at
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
            RAISE EXCEPTION 'approved basis correction target columns, expiry, and reason are immutable';
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""

_PG_WAVE1_DOWNGRADE_DROP_DDL = """
DROP TRIGGER IF EXISTS trg_no_insert_legal_reopening_items ON legal_reopening_authorization_items;
DROP TRIGGER IF EXISTS trg_no_insert_depreciation_run_items ON depreciation_run_items;
"""


def _load_20261227_triggers_ddl() -> str:
    mig_path = Path(__file__).resolve().parent / '20261227_s2_deprec_triggers.py'
    spec = importlib.util.spec_from_file_location('_mig_20261227', mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._PG_S2_TRIGGERS_DDL


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute(_PG_WAVE1_TRIGGERS_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute(_PG_WAVE1_DOWNGRADE_DROP_DDL)
    op.execute(_load_20261227_triggers_ddl())
