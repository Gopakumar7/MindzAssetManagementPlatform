"""Stage 2A Wave 5 Targeted Remediation: PG16 Trigger Integrity & Reconciliation Query Optimization.

Closes:
- RGR-P1-01: Blocks direct-SQL `validated -> posted` bypass, validates posted_total == total_depreciation_amount,
             requires `posted_entry_id` on dual-amount (`depreciation_amount > 0 AND catch_up_amount > 0`) items,
             and verifies linked entry `depreciation_amount` matches item's approved amount.
- RGR-P0-01 (direct-SQL caveat): Adds `FOR SHARE` to `accounting_periods` lookup inside
             `trg_fn_prevent_asset_disposal_mutation()`.
- RGR-P1-05 (non-weakening): Combines the two per-firing queries in `trg_fn_reconcile_depreciation_ledger_sum()`
             into a single query leveraging `ix_ade_reconcile_cover`.

Revision ID: 20270101_s2_wave5_integrity_perf
Revises: 20261231_s2_wave4_triggers
Create Date: 2027-01-01
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

from alembic import op

revision = '20270101_s2_wave5_integrity_perf'
down_revision = '20261231_s2_wave4_triggers'
branch_labels = None
depends_on = None


_PG_WAVE5_TRIGGERS_DDL = """
-- 1. Hardened asset_disposals trigger (RGR-P0-01 + direct-SQL FOR SHARE serialization)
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
             LIMIT 1
               FOR SHARE;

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
             LIMIT 1
               FOR SHARE;

            IF NOT FOUND OR v_period_status IS DISTINCT FROM 'open' THEN
                RAISE EXCEPTION 'Cannot approve asset_disposals in non-open accounting period (status=%)', COALESCE(v_period_status, 'missing');
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- 2. Single-query deferred ledger-sum reconciliation trigger (RGR-P1-05, non-weakening)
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

    SELECT f.accumulated_depreciation,
           COALESCE(
               (SELECT SUM(e.depreciation_amount)
                  FROM asset_depreciation_entries e
                 WHERE e.company_id = f.company_id
                   AND e.book_id = f.book_id
                   AND e.asset_id = f.asset_id),
               0
           )
      INTO v_profile_accum, v_ledger_sum
      FROM asset_financials f
     WHERE f.company_id = v_company_id
       AND f.book_id = v_book_id
       AND f.asset_id = v_asset_id;

    IF NOT FOUND THEN
        RETURN NULL;
    END IF;

    IF v_profile_accum IS DISTINCT FROM v_ledger_sum THEN
        RAISE EXCEPTION 'Deferred ledger reconciliation failed for asset %: profile accum (%) != ledger sum (%)',
            v_asset_id, v_profile_accum, v_ledger_sum;
    END IF;

    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

-- 3. Fully hardened depreciation_runs & depreciation_run_items trigger (RGR-P1-01):
--    - Guards BOTH `validated` AND `approved` runs against header/total tampering & invalid transitions
--    - Blocks `validated -> posted` whenever companies.require_depreciation_run_approval = TRUE
--    - Verifies posted_count == eligible_count == posted items, zero remaining eligible items,
--      SUM(depreciation_amount + catch_up_amount) == total_depreciation_amount, and exception ack
--    - On depreciation_run_items: requires posted_entry_id whenever depreciation_amount > 0,
--      verifies linked entry asset/run/type AND exact depreciation_amount match
CREATE OR REPLACE FUNCTION trg_fn_prevent_depreciation_run_mutation()
RETURNS TRIGGER AS $$
DECLARE
    v_run_status VARCHAR(24);
    v_req_approval BOOLEAN;
    v_posted_items INTEGER;
    v_remaining_eligible INTEGER;
    v_posted_total NUMERIC(18, 4);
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

        IF OLD.status IN ('validated', 'approved') THEN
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
               OR OLD.notes IS DISTINCT FROM NEW.notes
               OR OLD.failure_reason IS DISTINCT FROM NEW.failure_reason
               OR OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION '% depreciation_runs header fields and totals are immutable', OLD.status;
            END IF;

            IF OLD.status = 'approved' AND (
                OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
                OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
            ) THEN
                RAISE EXCEPTION 'approved depreciation_runs approver metadata is immutable';
            END IF;

            IF NEW.status = OLD.status THEN
                -- Only permit one-time audited distinct-checker exception acknowledgement
                IF OLD.exception_acknowledged_by_id IS NOT NULL
                   OR NEW.exception_acknowledged_by_id IS NULL
                   OR NEW.exception_acknowledged_at IS NULL
                   OR NULLIF(BTRIM(COALESCE(NEW.exception_acknowledgement_reason, '')), '') IS NULL
                   OR NEW.exception_acknowledged_by_id = OLD.created_by_id
                   OR OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
                   OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
                   OR OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at THEN
                    RAISE EXCEPTION '% depreciation_runs only permit controlled exception acknowledgement or valid state transition', OLD.status;
                END IF;
            ELSIF OLD.status = 'validated' AND NEW.status = 'approved' THEN
                IF NEW.approved_by_id IS NULL
                   OR NEW.approved_at IS NULL
                   OR NEW.approved_by_id = OLD.created_by_id
                   OR OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at
                   OR OLD.exception_acknowledged_by_id IS DISTINCT FROM NEW.exception_acknowledged_by_id
                   OR OLD.exception_acknowledged_at IS DISTINCT FROM NEW.exception_acknowledged_at
                   OR OLD.exception_acknowledgement_reason IS DISTINCT FROM NEW.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'approving a validated depreciation_run requires distinct checker without altering posting or acknowledgement fields';
                END IF;
            ELSIF NEW.status = 'posted' THEN
                IF OLD.status = 'validated' THEN
                    SELECT require_depreciation_run_approval INTO v_req_approval
                      FROM companies
                     WHERE id = OLD.company_id;
                    IF COALESCE(v_req_approval, TRUE) THEN
                        RAISE EXCEPTION 'validated depreciation_runs cannot transition directly to posted when run approval is required';
                    END IF;
                    IF OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
                       OR OLD.approved_at IS DISTINCT FROM NEW.approved_at THEN
                        RAISE EXCEPTION 'cannot alter approval metadata while posting a validated depreciation_run';
                    END IF;
                END IF;

                IF OLD.exception_acknowledged_by_id IS DISTINCT FROM NEW.exception_acknowledged_by_id
                   OR OLD.exception_acknowledged_at IS DISTINCT FROM NEW.exception_acknowledged_at
                   OR OLD.exception_acknowledgement_reason IS DISTINCT FROM NEW.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cannot modify exception acknowledgement metadata while posting a depreciation_run';
                END IF;

                IF NEW.posted_by_id IS NULL OR NEW.posted_at IS NULL THEN
                    RAISE EXCEPTION 'posting a depreciation_run requires posted_by_id and posted_at';
                END IF;

                SELECT COUNT(*) FILTER (WHERE status = 'posted'),
                       COUNT(*) FILTER (WHERE status = 'eligible'),
                       COALESCE(SUM(depreciation_amount + catch_up_amount) FILTER (WHERE status = 'posted'), 0),
                       BOOL_OR(terminal_true_up_review_required AND status IN ('eligible', 'posted'))
                  INTO v_posted_items, v_remaining_eligible, v_posted_total, v_needs_ack
                  FROM depreciation_run_items
                 WHERE company_id = OLD.company_id
                   AND book_id = OLD.book_id
                   AND run_id = OLD.id;

                IF NEW.posted_count IS DISTINCT FROM OLD.eligible_count
                   OR NEW.posted_count IS DISTINCT FROM COALESCE(v_posted_items, 0)
                   OR COALESCE(v_remaining_eligible, 0) > 0 THEN
                    RAISE EXCEPTION 'depreciation_run posted_count (%) must equal eligible_count (%) and posted items (%)', NEW.posted_count, OLD.eligible_count, COALESCE(v_posted_items, 0);
                END IF;

                IF v_posted_total IS DISTINCT FROM OLD.total_depreciation_amount THEN
                    RAISE EXCEPTION 'depreciation_run posted item total (%) does not match approved total_depreciation_amount (%)', v_posted_total, OLD.total_depreciation_amount;
                END IF;

                IF (OLD.error_count > 0 OR COALESCE(v_needs_ack, FALSE))
                   AND (NEW.exception_acknowledged_by_id IS NULL OR NEW.exception_acknowledged_by_id = OLD.created_by_id) THEN
                    RAISE EXCEPTION 'depreciation_run with exceptions requires prior distinct controller exception acknowledgement before posting';
                END IF;
            ELSIF NEW.status = 'cancelled' THEN
                IF OLD.approved_by_id IS DISTINCT FROM NEW.approved_by_id
                   OR OLD.approved_at IS DISTINCT FROM NEW.approved_at
                   OR OLD.posted_count IS DISTINCT FROM NEW.posted_count
                   OR OLD.posted_by_id IS DISTINCT FROM NEW.posted_by_id
                   OR OLD.posted_at IS DISTINCT FROM NEW.posted_at
                   OR OLD.exception_acknowledged_by_id IS DISTINCT FROM NEW.exception_acknowledged_by_id
                   OR OLD.exception_acknowledged_at IS DISTINCT FROM NEW.exception_acknowledged_at
                   OR OLD.exception_acknowledgement_reason IS DISTINCT FROM NEW.exception_acknowledgement_reason THEN
                    RAISE EXCEPTION 'cancelling a depreciation_run cannot modify approval, posting, or exception acknowledgement fields';
                END IF;
            ELSE
                RAISE EXCEPTION '% depreciation_runs cannot transition to status %', OLD.status, NEW.status;
            END IF;
        END IF;
    END IF;

    IF TG_TABLE_NAME = 'depreciation_run_items' THEN
        SELECT r.status, COALESCE(c.require_depreciation_run_approval, TRUE)
          INTO v_run_status, v_req_approval
          FROM depreciation_runs r
          JOIN companies c ON c.id = r.company_id
         WHERE r.company_id = OLD.company_id AND r.book_id = OLD.book_id AND r.id = OLD.run_id;

        IF v_run_status IN ('posted', 'cancelled') THEN
            RAISE EXCEPTION 'depreciation_run_items of posted or cancelled runs are immutable';
        END IF;

        IF v_run_status IN ('validated', 'approved') THEN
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
                RAISE EXCEPTION 'calculation and identity columns of % depreciation_run_items are immutable', v_run_status;
            END IF;

            IF v_run_status = 'validated' AND v_req_approval THEN
                RAISE EXCEPTION 'depreciation_run_items cannot be posted while parent run is validated and approval is required';
            END IF;

            IF NOT (
                OLD.status = 'eligible'
                AND NEW.status = 'posted'
                AND (NEW.posted_entry_id IS NOT NULL OR NEW.catch_up_entry_id IS NOT NULL)
            ) THEN
                RAISE EXCEPTION 'approved depreciation_run_items only permit eligible -> posted transition with posted_entry_id or catch_up_entry_id';
            END IF;

            IF OLD.depreciation_amount > 0 AND NEW.posted_entry_id IS NULL THEN
                RAISE EXCEPTION 'depreciation_run_items with depreciation_amount > 0 require posted_entry_id';
            END IF;
            IF OLD.depreciation_amount = 0 AND OLD.catch_up_amount > 0 AND NEW.posted_entry_id IS NOT NULL THEN
                RAISE EXCEPTION 'depreciation_run_items with depreciation_amount = 0 and catch_up_amount > 0 cannot set posted_entry_id';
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
                       AND e.depreciation_amount = OLD.depreciation_amount
                ) INTO v_entry_ok;
                IF NOT v_entry_ok THEN
                    RAISE EXCEPTION 'depreciation_run_items posted_entry_id must reference a matching-amount normal entry for the same asset and run';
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
                       AND e.depreciation_amount = OLD.catch_up_amount
                ) INTO v_entry_ok;
                IF NOT v_entry_ok THEN
                    RAISE EXCEPTION 'depreciation_run_items catch_up_entry_id must reference a matching-amount catch_up entry for the same asset and run';
                END IF;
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
    op.execute(_PG_WAVE5_TRIGGERS_DDL)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        return
    w4_path = Path(__file__).resolve().parent / '20261231_s2_wave4_integrity_hardening.py'
    w4_spec = importlib.util.spec_from_file_location('_s2_w4_prev', w4_path)
    w4_mod = importlib.util.module_from_spec(w4_spec)
    w4_spec.loader.exec_module(w4_mod)
    op.execute(w4_mod._PG_WAVE4_TRIGGERS_DDL)

    s2_path = Path(__file__).resolve().parent / '20261227_s2_deprec_triggers.py'
    s2_spec = importlib.util.spec_from_file_location('_s2_prev_reconcile', s2_path)
    s2_mod = importlib.util.module_from_spec(s2_spec)
    s2_spec.loader.exec_module(s2_mod)
    # Restore original 2-query reconciliation function from 20261227_s2_deprec_triggers.py
    op.execute("""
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
    """)
