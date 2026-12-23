"""Stage 2A Release Gate P0 Trigger Hardening (RG-HIGH-03, RG-MED-01).

Revision ID: 20261230_s2_p0_triggers
Revises: 20261229_s2_wave1_triggers
Create Date: 2026-12-30
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

revision = '20261230_s2_p0_triggers'
down_revision = '20261229_s2_wave1_triggers'
branch_labels = None
depends_on = None


_PG_P0_TRIGGERS_DDL = """
-- 1. Hardened accounting_periods trigger (RG-MED-01):
--    - Reopening a closed period must cleanly clear any unapproved pending hard-lock request
--      (hard_lock_requested_by_id, hard_lock_reason, audit_issue_reference -> NULL) while
--      preserving close audit history, so closed -> open -> closed transitions succeed cleanly.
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

-- 2. Hardened depreciation_runs & depreciation_run_items trigger (RG-HIGH-03):
--    - Freezes approved depreciation_runs headers (permits only controlled exception acknowledgement,
--      approved -> posted, or approved -> cancelled without tampering financial totals/approver/identity)
--    - Freezes approved depreciation_run_items calculation columns (permits only eligible -> posted
--      with posted_entry_id / catch_up_entry_id linkage during run posting)
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER AS $$
DECLARE
    v_run_status VARCHAR(24);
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
               OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION 'approved depreciation_runs header fields and totals are immutable';
            END IF;

            IF NEW.status = 'approved' THEN
                -- Only permit one-time audited exception acknowledgement while remaining approved
                IF OLD.exception_acknowledged_by_id IS NOT NULL
                   OR NEW.exception_acknowledged_by_id IS NULL
                   OR NEW.exception_acknowledged_at IS NULL
                   OR NULLIF(BTRIM(COALESCE(NEW.exception_acknowledgement_reason, '')), '') IS NULL
                   OR NEW.exception_acknowledged_by_id = OLD.created_by_id
                   OR OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at
                   OR OLD.failure_reason IS DISTINCT FROM NEW.failure_reason THEN
                    RAISE EXCEPTION 'approved depreciation_runs only permit controlled exception acknowledgement, posting, or cancellation';
                END IF;
            ELSIF NEW.status = 'posted' THEN
                IF NEW.posted_by_id IS NULL OR NEW.posted_at IS NULL THEN
                    RAISE EXCEPTION 'posting an approved depreciation_run requires posted_by_id and posted_at';
                END IF;
            ELSIF NEW.status = 'cancelled' THEN
                IF OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at THEN
                    RAISE EXCEPTION 'cancelling an approved depreciation_run cannot modify posting fields';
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
        END IF;
    END IF;

    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    op.execute(_PG_P0_TRIGGERS_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    wave1_path = Path(__file__).resolve().parent / '20261229_s2_wave1_trigger_hardening.py'
    spec = importlib.util.spec_from_file_location('_s2_wave1_triggers_prev', wave1_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    op.execute(mod._PG_WAVE1_TRIGGERS_DDL)
