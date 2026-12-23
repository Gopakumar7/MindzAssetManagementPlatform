"""Stage 2A Wave 4 Independent Release Gate Integrity Hardening (RGR-P0-01, RGR-P1-01, RGR-P2-03, RSK-11 cover index).

Revision ID: 20261231_s2_wave4_triggers
Revises: 20261230_s2_p0_triggers
Create Date: 2026-12-31
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

revision = '20261231_s2_wave4_triggers'
down_revision = '20261230_s2_p0_triggers'
branch_labels = None
depends_on = None


_PG_WAVE4_TRIGGERS_DDL = """
-- 1. Hardened asset_disposals trigger (RGR-P0-01):
--    - Enforces open accounting period on BEFORE INSERT and BEFORE UPDATE (pending_approval -> approved)
--      whenever accounting_periods exist for the book, blocking disposals into closed or hard_locked periods
--      even via direct SQL.
CREATE OR REPLACE FUNCTION trg_fn_prevent_asset_disposal_mutation()
RETURNS TRIGGER AS $$
DECLARE
    v_book_has_periods BOOLEAN;
    v_period_status VARCHAR(16);
BEGIN
    IF (TG_OP = 'TRUNCATE' OR TG_OP = 'DELETE') THEN
        RAISE EXCEPTION 'asset_disposals records cannot be deleted or truncated';
    END IF;

    IF (TG_OP = 'INSERT') THEN
        SELECT EXISTS (
            SELECT 1 FROM accounting_periods
             WHERE company_id = NEW.company_id AND book_id = NEW.book_id
        ) INTO v_book_has_periods;

        IF v_book_has_periods THEN
            SELECT status INTO v_period_status
              FROM accounting_periods
             WHERE company_id = NEW.company_id
               AND book_id = NEW.book_id
               AND start_date <= NEW.disposal_date
               AND end_date >= NEW.disposal_date
             LIMIT 1;

            IF NOT FOUND OR v_period_status IS DISTINCT FROM 'open' THEN
                RAISE EXCEPTION 'Cannot record asset_disposals in non-open accounting period (status=%)', COALESCE(v_period_status, 'missing');
            END IF;
        END IF;
        RETURN NEW;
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

        SELECT EXISTS (
            SELECT 1 FROM accounting_periods
             WHERE company_id = NEW.company_id AND book_id = NEW.book_id
        ) INTO v_book_has_periods;

        IF v_book_has_periods THEN
            SELECT status INTO v_period_status
              FROM accounting_periods
             WHERE company_id = NEW.company_id
               AND book_id = NEW.book_id
               AND start_date <= NEW.disposal_date
               AND end_date >= NEW.disposal_date
             LIMIT 1;

            IF NOT FOUND OR v_period_status IS DISTINCT FROM 'open' THEN
                RAISE EXCEPTION 'Cannot approve asset_disposals in non-open accounting period (status=%)', COALESCE(v_period_status, 'missing');
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_no_insert_asset_disposals ON asset_disposals;
CREATE TRIGGER trg_no_insert_asset_disposals
BEFORE INSERT ON asset_disposals
FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_asset_disposal_mutation();

-- 2. Hardened accounting_periods trigger (RGR-P2-03):
--    - On open -> closed: also requires hard_lock_reason IS NULL and audit_issue_reference IS NULL
--    - On closed -> hard_locked: freezes hard_lock_reason and audit_issue_reference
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
           OR NEW.hard_lock_reason IS NOT NULL
           OR NEW.audit_issue_reference IS NOT NULL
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
               OR NEW.hard_lock_requested_by_id IS NOT NULL
               OR NEW.hard_lock_reason IS NOT NULL
               OR NEW.audit_issue_reference IS NOT NULL
               OR NEW.hard_lock_approved_by_id IS NOT NULL
               OR NEW.hard_locked_at IS NOT NULL THEN
                RAISE EXCEPTION 'closed accounting_periods can only reopen with non-blank reopen_reason, cleared pending hard-lock request, and unchanged close audit history';
            END IF;
        ELSIF NEW.status = 'hard_locked' THEN
            IF OLD.hard_lock_requested_by_id IS NULL
               OR NEW.hard_lock_requested_by_id IS DISTINCT FROM OLD.hard_lock_requested_by_id
               OR NEW.hard_lock_approved_by_id IS NULL
               OR NEW.hard_lock_approved_by_id = OLD.hard_lock_requested_by_id
               OR NEW.hard_locked_at IS NULL
               OR NULLIF(BTRIM(COALESCE(NEW.hard_lock_reason, '')), '') IS NULL
               OR OLD.hard_lock_reason IS DISTINCT FROM NEW.hard_lock_reason
               OR OLD.audit_issue_reference IS DISTINCT FROM NEW.audit_issue_reference
               OR OLD.closed_by_id IS DISTINCT FROM NEW.closed_by_id
               OR OLD.closed_at IS DISTINCT FROM NEW.closed_at
               OR OLD.reopened_by_id IS DISTINCT FROM NEW.reopened_by_id
               OR OLD.reopened_at IS DISTINCT FROM NEW.reopened_at
               OR OLD.reopen_reason IS DISTINCT FROM NEW.reopen_reason THEN
                RAISE EXCEPTION 'hard_lock requires prior request, distinct approver, timestamp, non-blank unchanged reason/audit_ref, and unchanged audit history';
            END IF;
        ELSIF NEW.status = 'closed' THEN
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

-- 3. Hardened depreciation_runs & depreciation_run_items trigger (RGR-P1-01):
--    - Validates posted_count == actual posted items == eligible_count on approved -> posted
--    - Requires exception acknowledgement when error_count > 0 or terminal_true_up_review_required items exist
--    - Freezes notes, failure_reason, and exception_acknowledged_* across approved -> posted / cancelled
--    - Validates posted_entry_id / catch_up_entry_id ownership (asset_id, run_id, entry_type) on item posting
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER AS $$
DECLARE
    v_run_status VARCHAR(24);
    v_posted_items INTEGER;
    v_remaining_eligible INTEGER;
    v_needs_ack BOOLEAN;
    v_entry_ok BOOLEAN;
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

    IF TG_TABLE_NAME = 'depreciation_runs' THEN
        IF OLD.status IN ('posted', 'cancelled') THEN
            RAISE EXCEPTION 'posted or cancelled depreciation_runs records are immutable';
        END IF;

        IF OLD.status = 'approved' THEN
            IF OLD.id IS DISTINCT FROM NEW.id
               OR OLD.company_id IS DISTINCT FROM NEW.company_id
               OR OLD.book_id IS DISTINCT FROM NEW.book_id
               OR OLD.accounting_period_id IS DISTINCT FROM NEW.accounting_period_id
               OR OLD.period IS DISTINCT FROM NEW.period
               OR OLD.run_number IS DISTINCT FROM NEW.run_number
               OR OLD.site_scope_ids::text IS DISTINCT FROM NEW.site_scope_ids::text
               OR OLD.currency IS DISTINCT FROM NEW.currency
               OR OLD.total_assets_evaluated IS DISTINCT FROM NEW.total_assets_evaluated
               OR OLD.eligible_count IS DISTINCT FROM NEW.eligible_count
               OR OLD.skipped_count IS DISTINCT FROM NEW.skipped_count
               OR OLD.error_count IS DISTINCT FROM NEW.error_count
               OR OLD.total_depreciation_amount IS DISTINCT FROM NEW.total_depreciation_amount
               OR OLD.created_by_id IS DISTINCT FROM NEW.created_by_id
               OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
               OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
               OR OLD.notes IS DISTINCT FROM NEW.notes
               OR OLD.failure_reason IS DISTINCT FROM NEW.failure_reason
               OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION 'approved depreciation_runs header fields and totals are immutable';
            END IF;

            IF NEW.status = 'approved' THEN
                IF OLD.exception_acknowledged_by_id IS NOT NULL
                   OR NEW.exception_acknowledged_by_id IS NULL
                   OR NEW.exception_acknowledged_at IS NULL
                   OR NULLIF(BTRIM(COALESCE(NEW.exception_acknowledgement_reason, '')), '') IS NULL
                   OR NEW.exception_acknowledged_by_id = OLD.created_by_id
                   OR OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at THEN
                    RAISE EXCEPTION 'approved depreciation_runs only permit controlled exception acknowledgement, posting, or cancellation';
                END IF;
            ELSIF NEW.status = 'posted' THEN
                IF OLD.exception_acknowledged_by_id IS DISTINCT FROM NEW.exception_acknowledged_by_id
                   OR OLD.exception_acknowledged_at IS DISTINCT FROM NEW.exception_acknowledged_at
                   OR OLD.exception_acknowledgement_reason IS DISTINCT FROM NEW.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cannot modify exception acknowledgement metadata while posting an approved depreciation_run';
                END IF;

                IF NEW.posted_by_id IS NULL OR NEW.posted_at IS NULL THEN
                    RAISE EXCEPTION 'posting an approved depreciation_run requires posted_by_id and posted_at';
                END IF;

                SELECT COUNT(*) FILTER (WHERE status = 'posted'),
                       COUNT(*) FILTER (WHERE status = 'eligible'),
                       BOOL_OR(terminal_true_up_review_required AND status IN ('eligible', 'posted'))
                  INTO v_posted_items, v_remaining_eligible, v_needs_ack
                  FROM depreciation_run_items
                 WHERE company_id = OLD.company_id
                   AND book_id = OLD.book_id
                   AND run_id = OLD.id;

                IF NEW.posted_count IS DISTINCT FROM OLD.eligible_count
                   OR NEW.posted_count IS DISTINCT FROM COALESCE(v_posted_items, 0)
                   OR COALESCE(v_remaining_eligible, 0) > 0 THEN
                    RAISE EXCEPTION 'approved depreciation_run posted_count (%) must equal eligible_count (%) and posted items (%)', NEW.posted_count, OLD.eligible_count, COALESCE(v_posted_items, 0);
                END IF;

                IF (OLD.error_count > 0 OR COALESCE(v_needs_ack, FALSE))
                   AND (NEW.exception_acknowledged_by_id IS NULL OR NEW.exception_acknowledged_by_id = OLD.created_by_id) THEN
                    RAISE EXCEPTION 'approved depreciation_run with exceptions requires prior distinct controller exception acknowledgement before posting';
                END IF;
            ELSIF NEW.status = 'cancelled' THEN
                IF OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at
                   OR OLD.exception_acknowledged_by_id IS DISTINCT FROM NEW.exception_acknowledged_by_id
                   OR OLD.exception_acknowledged_at IS DISTINCT FROM NEW.exception_acknowledged_at
                   OR OLD.exception_acknowledgement_reason IS DISTINCT FROM NEW.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cancelling an approved depreciation_run cannot modify posting or exception acknowledgement fields';
                END IF;
            ELSE
                RAISE EXCEPTION 'approved depreciation_runs cannot transition to status %', NEW.status;
            END IF;
        END IF;
    END IF;

    IF TG_TABLE_NAME = 'depreciation_run_items' THEN
        SELECT r.status INTO v_run_status
          FROM depreciation_runs r
         WHERE r.company_id = OLD.company_id AND r.book_id = OLD.book_id AND r.id = OLD.run_id;

        IF v_run_status IN ('posted', 'cancelled') THEN
            RAISE EXCEPTION 'depreciation_run_items of posted or cancelled runs are immutable';
        END IF;

        IF v_run_status = 'approved' THEN
            IF OLD.id IS DISTINCT FROM NEW.id
               OR OLD.company_id IS DISTINCT FROM NEW.company_id
               OR OLD.book_id IS DISTINCT FROM NEW.book_id
               OR OLD.run_id IS DISTINCT FROM NEW.run_id
               OR OLD.asset_id IS DISTINCT FROM NEW.asset_id
               OR OLD.asset_financial_id IS DISTINCT FROM NEW.asset_financial_id
               OR OLD.skip_or_error_reason IS DISTINCT FROM NEW.skip_or_error_reason
               OR OLD.depreciation_method IS DISTINCT FROM NEW.depreciation_method
               OR OLD.opening_book_value IS DISTINCT FROM NEW.opening_book_value
               OR OLD.depreciation_amount IS DISTINCT FROM NEW.depreciation_amount
               OR OLD.catch_up_amount IS DISTINCT FROM NEW.catch_up_amount
               OR OLD.accumulated_depreciation_after IS DISTINCT FROM NEW.accumulated_depreciation_after
               OR OLD.closing_book_value IS DISTINCT FROM NEW.closing_book_value
               OR OLD.active_days IS DISTINCT FROM NEW.active_days
               OR OLD.denominator_days IS DISTINCT FROM NEW.denominator_days
               OR OLD.terminal_true_up_review_required IS DISTINCT FROM NEW.terminal_true_up_review_required
               OR OLD.calculation_snapshot::text IS DISTINCT FROM NEW.calculation_snapshot::text
               OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION 'calculation and identity columns of approved depreciation_run_items are immutable';
            END IF;

            IF NOT (
                OLD.status = 'eligible'
                AND NEW.status = 'posted'
                AND (NEW.posted_entry_id IS NOT NULL OR NEW.catch_up_entry_id IS NOT NULL)
            ) THEN
                RAISE EXCEPTION 'approved depreciation_run_items only permit eligible -> posted transition with posted_entry_id or catch_up_entry_id';
            END IF;

            IF NEW.posted_entry_id IS NOT NULL THEN
                SELECT EXISTS (
                    SELECT 1 FROM asset_depreciation_entries e
                     WHERE e.company_id = OLD.company_id
                       AND e.book_id = OLD.book_id
                       AND e.id = NEW.posted_entry_id
                       AND e.asset_id = OLD.asset_id
                       AND e.run_id = OLD.run_id
                       AND e.entry_type = 'normal'
                ) INTO v_entry_ok;
                IF NOT v_entry_ok THEN
                    RAISE EXCEPTION 'depreciation_run_items posted_entry_id must reference a normal entry for the same asset and run';
                END IF;
            END IF;

            IF OLD.catch_up_amount > 0 AND NEW.catch_up_entry_id IS NULL THEN
                RAISE EXCEPTION 'depreciation_run_items with catch_up_amount > 0 require catch_up_entry_id';
            END IF;
            IF OLD.catch_up_amount = 0 AND NEW.catch_up_entry_id IS NOT NULL THEN
                RAISE EXCEPTION 'depreciation_run_items with catch_up_amount = 0 cannot set catch_up_entry_id';
            END IF;
            IF NEW.catch_up_entry_id IS NOT NULL THEN
                SELECT EXISTS (
                    SELECT 1 FROM asset_depreciation_entries e
                     WHERE e.company_id = OLD.company_id
                       AND e.book_id = OLD.book_id
                       AND e.id = NEW.catch_up_entry_id
                       AND e.asset_id = OLD.asset_id
                       AND e.run_id = OLD.run_id
                       AND e.entry_type = 'catch_up'
                ) INTO v_entry_ok;
                IF NOT v_entry_ok THEN
                    RAISE EXCEPTION 'depreciation_run_items catch_up_entry_id must reference a catch_up entry for the same asset and run';
                END IF;
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 4. Covering index for reconciliation trigger SUM(depreciation_amount) Index-Only Scans (RSK-11, non-weakening)
CREATE INDEX IF NOT EXISTS ix_ade_reconcile_cover
    ON asset_depreciation_entries (company_id, book_id, asset_id)
    INCLUDE (depreciation_amount);
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute(_PG_WAVE4_TRIGGERS_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute('DROP INDEX IF EXISTS ix_ade_reconcile_cover;')
    op.execute('DROP TRIGGER IF EXISTS trg_no_insert_asset_disposals ON asset_disposals;')
    p0_path = Path(__file__).resolve().parent / '20261230_s2_p0_trigger_hardening.py'
    spec = importlib.util.spec_from_file_location('_s2_p0_triggers_prev', p0_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    op.execute(mod._PG_P0_TRIGGERS_DDL)
    # Restore Stage 1 CP5 asset_disposals trigger function
    cp5_path = Path(__file__).resolve().parent / '20261225_s1_fin_immutability.py'
    cp5_spec = importlib.util.spec_from_file_location('_s1_cp5_prev', cp5_path)
    cp5_mod = importlib.util.module_from_spec(cp5_spec)
    cp5_spec.loader.exec_module(cp5_mod)
    op.execute(cp5_mod._PG_DISPOSAL_TRIGGER_SQL if hasattr(cp5_mod, '_PG_DISPOSAL_TRIGGER_SQL') else """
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
    """)
