"""Stage 2A Wave 6 Targeted Remediation: PG16 Run/Item Insert & State-Machine Hardening + Period Non-Overlap.

Revision ID: 20270102_s2_wave6_hardening
Revises: 20270101_s2_wave5_integrity_perf
Create Date: 2026-12-24 11:00:00.000000

Closes Wave 5 independent re-review database findings:
- W5REV-CRIT-01: Add BEFORE INSERT trigger on depreciation_runs (only status='draft' with NULL approval/posting/ack
  fields and posted_count=0 permitted); guard draft and failed UPDATE transitions so draft->posted, draft->approved,
  and failed->posted are blocked at PostgreSQL level; validate item counts & total_depreciation_amount on draft->validated.
- W5REV-HIGH-01: Block INSERT into depreciation_run_items whenever parent run status != 'draft' (closes validated-run
  forged item insertion), block INSERT of status='posted' or non-NULL entry IDs, and block draft/failed item UPDATE to
  status='posted' or non-NULL entry IDs.
- W5REV-HIGH-02: Enable btree_gist and add EXCLUDE USING gist constraint ex_accounting_periods_no_overlap on
  accounting_periods(company_id, book_id, daterange(start_date, end_date, '[]')) preventing overlapping periods
  across open, closed, and hard_locked statuses even under direct SQL or concurrent inserts.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = '20270102_s2_wave6_hardening'
down_revision = '20270101_s2_wave5_integrity_perf'
branch_labels = None
depends_on = None


_WAVE6_TRIGGER_SQL = """
CREATE EXTENSION IF NOT EXISTS btree_gist;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'ex_accounting_periods_no_overlap'
          AND conrelid = 'accounting_periods'::regclass
    ) THEN
        ALTER TABLE accounting_periods
        ADD CONSTRAINT ex_accounting_periods_no_overlap
        EXCLUDE USING gist (
            company_id WITH =,
            book_id WITH =,
            daterange(start_date, end_date, '[]') WITH &&
        );
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_run_status VARCHAR(32);
    v_require_approval BOOLEAN;
    v_posted_items INTEGER;
    v_remaining_eligible INTEGER;
    v_eligible_items INTEGER;
    v_unacked_exceptions INTEGER;
    v_sum_amount NUMERIC(18, 4);
    v_entry_ok BOOLEAN;
    v_cu_entry_ok BOOLEAN;
BEGIN
    IF TG_TABLE_NAME = 'depreciation_runs' THEN
        -- W5REV-CRIT-01: Enforce initial state on INSERT (only draft with zero posted_count and NULL workflow fields)
        IF TG_OP = 'INSERT' THEN
            IF NEW.status != 'draft' THEN
                RAISE EXCEPTION 'depreciation_runs must be inserted with status draft (got %)', NEW.status;
            END IF;
            IF NEW.posted_count != 0
               OR NEW.approved_by_id IS NOT NULL
               OR NEW.approved_at IS NOT NULL
               OR NEW.posted_by_id IS NOT NULL
               OR NEW.posted_at IS NOT NULL
               OR NEW.exception_acknowledged_by_id IS NOT NULL
               OR NEW.exception_acknowledged_at IS NOT NULL
               OR NEW.exception_acknowledgement_reason IS NOT NULL THEN
                RAISE EXCEPTION 'depreciation_runs INSERT cannot pre-populate approval, posting, or exception acknowledgement fields';
            END IF;
            RETURN NEW;
        END IF;

        IF TG_OP = 'DELETE' THEN
            IF OLD.status IN ('validated', 'approved', 'posted', 'cancelled') THEN
                RAISE EXCEPTION 'Cannot delete % depreciation_run', OLD.status;
            END IF;
            RETURN OLD;
        END IF;

        IF OLD.status IN ('posted', 'cancelled') THEN
            RAISE EXCEPTION 'Cannot mutate % depreciation_run', OLD.status;
        END IF;

        -- W5REV-CRIT-01: failed runs can only be cancelled
        IF OLD.status = 'failed' THEN
            IF NEW.status != 'cancelled' THEN
                RAISE EXCEPTION 'failed depreciation_run can only transition to cancelled (got %)', NEW.status;
            END IF;
            IF NEW.approved_by_id IS DISTINCT FROM OLD.approved_by_id
               OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
               OR NEW.posted_by_id IS DISTINCT FROM OLD.posted_by_id
               OR NEW.posted_at IS DISTINCT FROM OLD.posted_at
               OR NEW.posted_count IS DISTINCT FROM OLD.posted_count
               OR NEW.total_depreciation_amount IS DISTINCT FROM OLD.total_depreciation_amount THEN
                RAISE EXCEPTION 'cancelling a failed depreciation_run cannot modify approval, posting, or totals';
            END IF;
            RETURN NEW;
        END IF;

        -- W5REV-CRIT-01: draft runs can only stay draft, transition to validated (with matching items), or cancel
        IF OLD.status = 'draft' THEN
            IF NEW.status = 'draft' THEN
                IF NEW.posted_count != 0
                   OR NEW.approved_by_id IS NOT NULL
                   OR NEW.approved_at IS NOT NULL
                   OR NEW.posted_by_id IS NOT NULL
                   OR NEW.posted_at IS NOT NULL THEN
                    RAISE EXCEPTION 'draft depreciation_run cannot populate approval or posting fields';
                END IF;
                RETURN NEW;
            END IF;

            IF NEW.status = 'cancelled' THEN
                IF NEW.posted_count != 0
                   OR NEW.approved_by_id IS NOT NULL
                   OR NEW.approved_at IS NOT NULL
                   OR NEW.posted_by_id IS NOT NULL
                   OR NEW.posted_at IS NOT NULL
                   OR NEW.exception_acknowledged_by_id IS NOT NULL
                   OR NEW.exception_acknowledged_at IS NOT NULL THEN
                    RAISE EXCEPTION 'cancelling a draft depreciation_run cannot modify approval, posting, or exception acknowledgement fields';
                END IF;
                RETURN NEW;
            END IF;

            IF NEW.status = 'validated' THEN
                IF NEW.posted_count != 0
                   OR NEW.approved_by_id IS NOT NULL
                   OR NEW.approved_at IS NOT NULL
                   OR NEW.posted_by_id IS NOT NULL
                   OR NEW.posted_at IS NOT NULL THEN
                    RAISE EXCEPTION 'draft -> validated transition cannot populate approval or posting fields';
                END IF;

                SELECT
                    COUNT(*) FILTER (WHERE status = 'posted'),
                    COUNT(*) FILTER (WHERE status = 'eligible'),
                    COALESCE(SUM(depreciation_amount + catch_up_amount) FILTER (WHERE status = 'eligible'), 0)
                INTO v_posted_items, v_eligible_items, v_sum_amount
                FROM depreciation_run_items
                WHERE run_id = NEW.id;

                IF v_posted_items > 0 THEN
                    RAISE EXCEPTION 'draft -> validated blocked: run cannot already contain posted items';
                END IF;
                IF v_eligible_items != NEW.eligible_count THEN
                    RAISE EXCEPTION 'draft -> validated blocked: eligible_count (%) != eligible items (%)',
                        NEW.eligible_count, v_eligible_items;
                END IF;
                IF v_sum_amount != NEW.total_depreciation_amount THEN
                    RAISE EXCEPTION 'draft -> validated blocked: total_depreciation_amount (%) != item sum (%)',
                        NEW.total_depreciation_amount, v_sum_amount;
                END IF;
                RETURN NEW;
            END IF;

            RAISE EXCEPTION 'Invalid depreciation_run transition from draft to %', NEW.status;
        END IF;

        -- Wave 5/6: guard BOTH validated and approved runs against header/total tampering and workflow bypass
        IF OLD.status IN ('validated', 'approved') THEN
            IF NEW.company_id IS DISTINCT FROM OLD.company_id
               OR NEW.book_id IS DISTINCT FROM OLD.book_id
               OR NEW.accounting_period_id IS DISTINCT FROM OLD.accounting_period_id
               OR NEW.period IS DISTINCT FROM OLD.period
               OR NEW.run_number IS DISTINCT FROM OLD.run_number
               OR NEW.currency IS DISTINCT FROM OLD.currency
               OR NEW.total_assets_evaluated IS DISTINCT FROM OLD.total_assets_evaluated
               OR NEW.eligible_count IS DISTINCT FROM OLD.eligible_count
               OR NEW.skipped_count IS DISTINCT FROM OLD.skipped_count
               OR NEW.error_count IS DISTINCT FROM OLD.error_count
               OR NEW.total_depreciation_amount IS DISTINCT FROM OLD.total_depreciation_amount
               OR NEW.created_by_id IS DISTINCT FROM OLD.created_by_id
               OR NEW.notes IS DISTINCT FROM OLD.notes THEN
                RAISE EXCEPTION '% depreciation_runs header fields and totals are immutable', OLD.status;
            END IF;

            -- In-place exception acknowledgement (validated or approved)
            IF NEW.status = OLD.status THEN
                IF NEW.posted_count IS DISTINCT FROM OLD.posted_count
                   OR NEW.posted_by_id IS DISTINCT FROM OLD.posted_by_id
                   OR NEW.posted_at IS DISTINCT FROM OLD.posted_at
                   OR NEW.approved_by_id IS DISTINCT FROM OLD.approved_by_id
                   OR NEW.approved_at IS DISTINCT FROM OLD.approved_at THEN
                    RAISE EXCEPTION 'Cannot modify approval or posting fields on % depreciation_run without valid transition', OLD.status;
                END IF;
                IF OLD.exception_acknowledged_by_id IS NOT NULL
                   AND (NEW.exception_acknowledged_by_id IS DISTINCT FROM OLD.exception_acknowledged_by_id
                        OR NEW.exception_acknowledged_at IS DISTINCT FROM OLD.exception_acknowledged_at
                        OR NEW.exception_acknowledgement_reason IS DISTINCT FROM OLD.exception_acknowledgement_reason) THEN
                    RAISE EXCEPTION 'Cannot alter or clear existing exception acknowledgement on depreciation_run';
                END IF;
                IF NEW.exception_acknowledged_by_id IS NOT NULL
                   AND NEW.exception_acknowledged_by_id = OLD.created_by_id THEN
                    RAISE EXCEPTION 'Maker-checker SoD: run creator cannot acknowledge own run exceptions';
                END IF;
                RETURN NEW;
            END IF;

            -- validated -> approved transition
            IF OLD.status = 'validated' AND NEW.status = 'approved' THEN
                IF NEW.approved_by_id IS NULL OR NEW.approved_at IS NULL THEN
                    RAISE EXCEPTION 'depreciation_run approval requires approved_by_id and approved_at';
                END IF;
                IF NEW.approved_by_id = OLD.created_by_id THEN
                    RAISE EXCEPTION 'Maker-checker SoD: run creator cannot approve own depreciation_run';
                END IF;
                IF NEW.posted_count IS DISTINCT FROM OLD.posted_count
                   OR NEW.posted_by_id IS DISTINCT FROM OLD.posted_by_id
                   OR NEW.posted_at IS DISTINCT FROM OLD.posted_at THEN
                    RAISE EXCEPTION 'approving a depreciation_run cannot modify posting fields';
                END IF;
                RETURN NEW;
            END IF;

            -- validated/approved -> posted transition
            IF NEW.status = 'posted' THEN
                IF OLD.status = 'validated' THEN
                    SELECT COALESCE(require_depreciation_run_approval, TRUE) INTO v_require_approval
                    FROM companies
                    WHERE id = OLD.company_id;
                    IF v_require_approval THEN
                        RAISE EXCEPTION 'validated depreciation_runs cannot transition directly to posted when approval is required';
                    END IF;
                END IF;

                IF NEW.posted_by_id IS NULL OR NEW.posted_at IS NULL THEN
                    RAISE EXCEPTION 'posted depreciation_run requires posted_by_id and posted_at';
                END IF;
                IF OLD.status = 'approved' AND (NEW.approved_by_id IS DISTINCT FROM OLD.approved_by_id OR NEW.approved_at IS DISTINCT FROM OLD.approved_at) THEN
                    RAISE EXCEPTION 'Cannot alter approval fields when posting depreciation_run';
                END IF;
                IF NEW.exception_acknowledged_by_id IS DISTINCT FROM OLD.exception_acknowledged_by_id
                   OR NEW.exception_acknowledged_at IS DISTINCT FROM OLD.exception_acknowledged_at
                   OR NEW.exception_acknowledgement_reason IS DISTINCT FROM OLD.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cannot modify exception acknowledgement metadata while posting depreciation_run';
                END IF;

                SELECT
                    COUNT(*) FILTER (WHERE status = 'posted'),
                    COUNT(*) FILTER (WHERE status = 'eligible'),
                    COUNT(*) FILTER (WHERE status = 'error' OR terminal_true_up_review_required = TRUE),
                    COALESCE(SUM(depreciation_amount + catch_up_amount) FILTER (WHERE status = 'posted'), 0)
                INTO v_posted_items, v_remaining_eligible, v_unacked_exceptions, v_sum_amount
                FROM depreciation_run_items
                WHERE run_id = OLD.id;

                IF NEW.posted_count != OLD.eligible_count THEN
                    RAISE EXCEPTION 'depreciation_run posted_count (%) must equal eligible_count (%)', NEW.posted_count, OLD.eligible_count;
                END IF;
                IF NEW.posted_count != v_posted_items THEN
                    RAISE EXCEPTION 'depreciation_run posted_count (%) does not match posted item count (%)', NEW.posted_count, v_posted_items;
                END IF;
                IF v_remaining_eligible > 0 THEN
                    RAISE EXCEPTION 'Cannot mark depreciation_run posted while % eligible items remain unposted', v_remaining_eligible;
                END IF;
                IF v_sum_amount != OLD.total_depreciation_amount THEN
                    RAISE EXCEPTION 'depreciation_run posted item sum (%) does not match total_depreciation_amount (%)', v_sum_amount, OLD.total_depreciation_amount;
                END IF;
                IF v_unacked_exceptions > 0 AND NEW.exception_acknowledged_by_id IS NULL THEN
                    RAISE EXCEPTION 'Cannot post depreciation_run with % unacknowledged exceptions/true-ups', v_unacked_exceptions;
                END IF;
                RETURN NEW;
            END IF;

            -- validated/approved -> cancelled transition
            IF NEW.status = 'cancelled' THEN
                IF NEW.approved_by_id IS DISTINCT FROM OLD.approved_by_id
                   OR NEW.approved_at IS DISTINCT FROM OLD.approved_at
                   OR NEW.posted_count IS DISTINCT FROM OLD.posted_count
                   OR NEW.posted_by_id IS DISTINCT FROM OLD.posted_by_id
                   OR NEW.posted_at IS DISTINCT FROM OLD.posted_at
                   OR NEW.exception_acknowledged_by_id IS DISTINCT FROM OLD.exception_acknowledged_by_id
                   OR NEW.exception_acknowledged_at IS DISTINCT FROM OLD.exception_acknowledged_at
                   OR NEW.exception_acknowledgement_reason IS DISTINCT FROM OLD.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cancelling a depreciation_run cannot modify approval, posting, or exception acknowledgement fields';
                END IF;
                RETURN NEW;
            END IF;

            RAISE EXCEPTION '% depreciation_runs cannot transition to status %', OLD.status, NEW.status;
        END IF;

        RETURN NEW;
    END IF;

    -- Table: depreciation_run_items
    IF TG_OP = 'DELETE' THEN
        SELECT r.status INTO v_run_status FROM depreciation_runs r WHERE r.id = OLD.run_id;
        IF v_run_status IN ('validated', 'approved', 'posted', 'cancelled') THEN
            RAISE EXCEPTION 'Cannot delete depreciation_run_items of % run', v_run_status;
        END IF;
        RETURN OLD;
    END IF;

    IF TG_OP = 'INSERT' THEN
        SELECT r.status INTO v_run_status FROM depreciation_runs r WHERE r.id = NEW.run_id;
        -- W5REV-HIGH-01: ONLY draft runs accept new items (blocks validated, approved, posted, failed, cancelled)
        IF v_run_status IS DISTINCT FROM 'draft' THEN
            RAISE EXCEPTION 'Cannot insert depreciation_run_items into % run (must be draft)', COALESCE(v_run_status, 'unknown');
        END IF;
        IF NEW.status = 'posted' OR NEW.posted_entry_id IS NOT NULL OR NEW.catch_up_entry_id IS NOT NULL THEN
            RAISE EXCEPTION 'Cannot insert depreciation_run_items with posted status or pre-linked ledger entries';
        END IF;
        RETURN NEW;
    END IF;

    -- UPDATE on depreciation_run_items
    SELECT r.status INTO v_run_status FROM depreciation_runs r WHERE r.id = OLD.run_id;
    IF v_run_status IN ('posted', 'cancelled') THEN
        RAISE EXCEPTION 'Cannot mutate depreciation_run_items of % run', v_run_status;
    END IF;

    -- W5REV-HIGH-01: draft/failed items can never be updated to posted or linked to ledger entries
    IF v_run_status NOT IN ('validated', 'approved') THEN
        IF NEW.status = 'posted' OR NEW.posted_entry_id IS NOT NULL OR NEW.catch_up_entry_id IS NOT NULL THEN
            RAISE EXCEPTION 'Cannot mark depreciation_run_items posted while parent run is %', COALESCE(v_run_status, 'unknown');
        END IF;
        RETURN NEW;
    END IF;

    IF v_run_status IN ('validated', 'approved') THEN
        IF NEW.company_id IS DISTINCT FROM OLD.company_id
           OR NEW.book_id IS DISTINCT FROM OLD.book_id
           OR NEW.run_id IS DISTINCT FROM OLD.run_id
           OR NEW.asset_id IS DISTINCT FROM OLD.asset_id
           OR NEW.asset_financial_id IS DISTINCT FROM OLD.asset_financial_id
           OR NEW.depreciation_method IS DISTINCT FROM OLD.depreciation_method
           OR NEW.opening_book_value IS DISTINCT FROM OLD.opening_book_value
           OR NEW.depreciation_amount IS DISTINCT FROM OLD.depreciation_amount
           OR NEW.catch_up_amount IS DISTINCT FROM OLD.catch_up_amount
           OR NEW.accumulated_depreciation_after IS DISTINCT FROM OLD.accumulated_depreciation_after
           OR NEW.closing_book_value IS DISTINCT FROM OLD.closing_book_value
           OR NEW.active_days IS DISTINCT FROM OLD.active_days
           OR NEW.denominator_days IS DISTINCT FROM OLD.denominator_days
           OR NEW.terminal_true_up_review_required IS DISTINCT FROM OLD.terminal_true_up_review_required
           OR NEW.skip_or_error_reason IS DISTINCT FROM OLD.skip_or_error_reason THEN
            RAISE EXCEPTION 'calculation and identity columns of % depreciation_run_items are immutable', v_run_status;
        END IF;

        IF OLD.status != 'eligible' OR NEW.status != 'posted' THEN
            RAISE EXCEPTION '% depreciation_run_items only permit eligible -> posted (got % -> %)',
                v_run_status, OLD.status, NEW.status;
        END IF;

        IF v_run_status = 'validated' THEN
            SELECT COALESCE(require_depreciation_run_approval, TRUE) INTO v_require_approval
            FROM companies
            WHERE id = OLD.company_id;
            IF v_require_approval THEN
                RAISE EXCEPTION 'Cannot post depreciation_run_items while parent run is unapproved (validated)';
            END IF;
        END IF;

        IF OLD.depreciation_amount > 0 AND NEW.posted_entry_id IS NULL THEN
            RAISE EXCEPTION 'depreciation_run_items with depreciation_amount > 0 require posted_entry_id';
        END IF;

        IF OLD.catch_up_amount > 0 AND NEW.catch_up_entry_id IS NULL THEN
            RAISE EXCEPTION 'depreciation_run_items with catch_up_amount > 0 require catch_up_entry_id';
        END IF;

        IF NEW.posted_entry_id IS NULL AND NEW.catch_up_entry_id IS NULL THEN
            RAISE EXCEPTION 'depreciation_run_items transition to posted requires posted_entry_id or catch_up_entry_id';
        END IF;

        IF NEW.posted_entry_id IS NOT NULL THEN
            SELECT EXISTS(
                SELECT 1
                FROM asset_depreciation_entries e
                WHERE e.id = NEW.posted_entry_id
                  AND e.company_id = OLD.company_id
                  AND e.book_id = OLD.book_id
                  AND e.asset_id = OLD.asset_id
                  AND e.run_id = OLD.run_id
                  AND e.entry_type = 'normal'
                  AND e.depreciation_amount = OLD.depreciation_amount
            ) INTO v_entry_ok;
            IF NOT v_entry_ok THEN
                RAISE EXCEPTION 'depreciation_run_items posted_entry_id must reference a matching-amount normal entry for the same asset and run';
            END IF;
        END IF;

        IF NEW.catch_up_entry_id IS NOT NULL THEN
            SELECT EXISTS(
                SELECT 1
                FROM asset_depreciation_entries e
                WHERE e.id = NEW.catch_up_entry_id
                  AND e.company_id = OLD.company_id
                  AND e.book_id = OLD.book_id
                  AND e.asset_id = OLD.asset_id
                  AND e.run_id = OLD.run_id
                  AND e.entry_type = 'catch_up'
                  AND e.depreciation_amount = OLD.catch_up_amount
            ) INTO v_cu_entry_ok;
            IF NOT v_cu_entry_ok THEN
                RAISE EXCEPTION 'depreciation_run_items catch_up_entry_id must reference a matching-amount catch_up entry for the same asset and run';
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_depreciation_run_insert ON depreciation_runs;
CREATE TRIGGER trg_prevent_depreciation_run_insert
    BEFORE INSERT ON depreciation_runs
    FOR EACH ROW
    EXECUTE FUNCTION trg_fn_prevent_depreciation_run_mutation();
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    bind.execute(sa.text(_WAVE6_TRIGGER_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    bind.execute(sa.text('DROP TRIGGER IF EXISTS trg_prevent_depreciation_run_insert ON depreciation_runs;'))
    bind.execute(sa.text('ALTER TABLE accounting_periods DROP CONSTRAINT IF EXISTS ex_accounting_periods_no_overlap;'))
    from importlib.util import module_from_spec, spec_from_file_location
    from pathlib import Path

    prev_path = Path(__file__).with_name('20270101_s2_wave5_integrity_perf.py')
    spec = spec_from_file_location('wave5_prev_migration', prev_path)
    assert spec is not None and spec.loader is not None
    mod = module_from_spec(spec)
    spec.loader.exec_module(mod)
    bind.execute(sa.text(mod._PG_WAVE5_TRIGGERS_DDL))
