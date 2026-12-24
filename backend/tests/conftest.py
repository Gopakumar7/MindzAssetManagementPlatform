
def install_postgresql_triggers(engine):
    if engine.dialect.name != 'postgresql':
        return
    from sqlalchemy import text
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE OR REPLACE FUNCTION trg_fn_prevent_warehouse_receipt_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                IF (TG_OP = 'DELETE') THEN
                    RAISE EXCEPTION 'Warehouse receipt event records are immutable ledger entries and cannot be deleted.';
                ELSIF (TG_OP = 'UPDATE') THEN
                    IF (TG_TABLE_NAME = 'goods_return_warehouse_receipts') THEN
                        RAISE EXCEPTION 'Warehouse receipt event headers are immutable ledger entries and cannot be modified.';
                    ELSIF (TG_TABLE_NAME = 'goods_return_warehouse_receipt_lines') THEN
                        IF (OLD.warehouse_receipt_id IS DISTINCT FROM NEW.warehouse_receipt_id OR
                            OLD.goods_return_id IS DISTINCT FROM NEW.goods_return_id OR
                            OLD.goods_return_line_id IS DISTINCT FROM NEW.goods_return_line_id OR
                            OLD.asset_id IS DISTINCT FROM NEW.asset_id OR
                            OLD.condition_on_return IS DISTINCT FROM NEW.condition_on_return OR
                            OLD.lifecycle_seq IS DISTINCT FROM NEW.lifecycle_seq) THEN
                            RAISE EXCEPTION 'Core warehouse receipt line attributes are immutable and cannot be modified.';
                        END IF;
                    END IF;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS trg_no_update_delete_gr_wr ON goods_return_warehouse_receipts;
            CREATE TRIGGER trg_no_update_delete_gr_wr
            BEFORE UPDATE OR DELETE ON goods_return_warehouse_receipts
            FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_warehouse_receipt_mutation();

            DROP TRIGGER IF EXISTS trg_no_update_delete_gr_wr_lines ON goods_return_warehouse_receipt_lines;
            CREATE TRIGGER trg_no_update_delete_gr_wr_lines
            BEFORE UPDATE OR DELETE ON goods_return_warehouse_receipt_lines
            FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_warehouse_receipt_mutation();

            CREATE OR REPLACE FUNCTION trg_fn_prevent_wr_correction_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'Warehouse receipt correction records are append-only and strictly immutable';
            END;
            $$ LANGUAGE plpgsql;

            DROP TRIGGER IF EXISTS trg_no_update_delete_gr_wr_correction ON goods_return_warehouse_receipt_corrections;
            CREATE TRIGGER trg_no_update_delete_gr_wr_correction
            BEFORE UPDATE OR DELETE ON goods_return_warehouse_receipt_corrections
            FOR EACH ROW EXECUTE FUNCTION trg_fn_prevent_wr_correction_mutation();

            CREATE OR REPLACE FUNCTION reject_reference_sequence_audit_mutation() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'reference_sequence_audits is append-only';
            END;
            $$;

            DROP TRIGGER IF EXISTS reference_sequence_audits_no_update ON reference_sequence_audits;
            CREATE TRIGGER reference_sequence_audits_no_update
            BEFORE UPDATE ON reference_sequence_audits
            FOR EACH ROW EXECUTE FUNCTION reject_reference_sequence_audit_mutation();

            DROP TRIGGER IF EXISTS reference_sequence_audits_no_delete ON reference_sequence_audits;
            CREATE TRIGGER reference_sequence_audits_no_delete
            BEFORE DELETE ON reference_sequence_audits
            FOR EACH ROW EXECUTE FUNCTION reject_reference_sequence_audit_mutation();

            DROP TRIGGER IF EXISTS reference_sequence_audits_no_truncate ON reference_sequence_audits;
            CREATE TRIGGER reference_sequence_audits_no_truncate
            BEFORE TRUNCATE ON reference_sequence_audits
            FOR EACH STATEMENT EXECUTE FUNCTION reject_reference_sequence_audit_mutation();

            CREATE OR REPLACE FUNCTION reject_audit_event_mutation() RETURNS trigger
            LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'audit_events is append-only';
            END;
            $$;

            DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events;
            CREATE TRIGGER audit_events_append_only
            BEFORE UPDATE OR DELETE ON audit_events
            FOR EACH ROW EXECUTE FUNCTION reject_audit_event_mutation();

            DROP TRIGGER IF EXISTS audit_events_no_truncate ON audit_events;
            CREATE TRIGGER audit_events_no_truncate
            BEFORE TRUNCATE ON audit_events
            FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_event_mutation();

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
        """))
        # Mirror Stage 2A CP4 + Wave 1 triggers verbatim from migrations
        import importlib.util
        from pathlib import Path
        _s2_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20261227_s2_deprec_triggers.py'
        _spec = importlib.util.spec_from_file_location('_s2_deprec_triggers', _s2_mig_path)
        _mod = importlib.util.module_from_spec(_spec)
        _spec.loader.exec_module(_mod)
        conn.execute(text(_mod._PG_S2_TRIGGERS_DDL))
        _w1_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20261229_s2_wave1_trigger_hardening.py'
        _w1_spec = importlib.util.spec_from_file_location('_s2_wave1_triggers', _w1_mig_path)
        _w1_mod = importlib.util.module_from_spec(_w1_spec)
        _w1_spec.loader.exec_module(_w1_mod)
        conn.execute(text(_w1_mod._PG_WAVE1_TRIGGERS_DDL))
        _p0_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20261230_s2_p0_trigger_hardening.py'
        _p0_spec = importlib.util.spec_from_file_location('_s2_p0_triggers', _p0_mig_path)
        _p0_mod = importlib.util.module_from_spec(_p0_spec)
        _p0_spec.loader.exec_module(_p0_mod)
        conn.execute(text(_p0_mod._PG_P0_TRIGGERS_DDL))
        _w4_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20261231_s2_wave4_integrity_hardening.py'
        _w4_spec = importlib.util.spec_from_file_location('_s2_wave4_triggers', _w4_mig_path)
        _w4_mod = importlib.util.module_from_spec(_w4_spec)
        _w4_spec.loader.exec_module(_w4_mod)
        conn.execute(text(_w4_mod._PG_WAVE4_TRIGGERS_DDL))
        _w5_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20270101_s2_wave5_integrity_perf.py'
        _w5_spec = importlib.util.spec_from_file_location('_s2_wave5_triggers', _w5_mig_path)
        _w5_mod = importlib.util.module_from_spec(_w5_spec)
        _w5_spec.loader.exec_module(_w5_mod)
        conn.execute(text(_w5_mod._PG_WAVE5_TRIGGERS_DDL))
        _w6_mig_path = Path(__file__).resolve().parent.parent / 'alembic' / 'versions' / '20270102_s2_wave6_hardening.py'
        _w6_spec = importlib.util.spec_from_file_location('_s2_wave6_triggers', _w6_mig_path)
        _w6_mod = importlib.util.module_from_spec(_w6_spec)
        _w6_spec.loader.exec_module(_w6_mod)
        conn.execute(text(_w6_mod._WAVE6_TRIGGER_SQL))
import os

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.database import Base, get_db
from app.main import app
from app import models
from app.authentication import password_hasher
from app.currency_service import seed_currency_and_localization_defaults
from app.security_seed import seed_security_defaults


@pytest.fixture
def client():
    test_database_url = os.environ.get('TEST_DATABASE_URL')
    if test_database_url:
        if make_url(test_database_url) == make_url(settings.database_url):
            raise RuntimeError('TEST_DATABASE_URL must not point to the application database')
        database_url = test_database_url
    else:
        database_url = 'sqlite://'

    engine = create_engine(
        database_url,
        connect_args={'check_same_thread': False} if database_url.startswith('sqlite') else {},
        poolclass=StaticPool if database_url == 'sqlite://' else None,
    )

    if database_url.startswith('sqlite'):
        @event.listens_for(engine, 'connect')
        def enable_foreign_keys(dbapi_connection, _):
            cursor = dbapi_connection.cursor()
            cursor.execute('PRAGMA foreign_keys=ON')
            cursor.close()

    Base.metadata.create_all(engine)
    if engine.dialect.name == "postgresql":
        install_postgresql_triggers(engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with TestingSession() as session:
        seed_security_defaults(session)
        seed_currency_and_localization_defaults(session)
        role = session.query(models.Role).filter_by(scope='system', code='system_administrator').one()
        admin = models.User(email='test-admin@example.invalid', password_hash=password_hasher.hash('Correct-Horse-42!'), is_active=True)
        session.add(admin)
        session.flush()
        session.add(models.SystemRoleAssignment(user_id=admin.id, role_id=role.id, assigned_by_id=admin.id))
        session.commit()

    def override_get_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        login = test_client.post(
            '/api/v1/auth/login',
            json={'email': 'test-admin@example.invalid', 'password': 'Correct-Horse-42!'},
        )
        assert login.status_code == 200
        test_client.headers['X-CSRF-Token'] = test_client.cookies['mindzen_csrf']
        yield test_client
    app.dependency_overrides.clear()
    if engine.dialect.name == 'sqlite':
        with engine.begin() as conn:
            conn.exec_driver_sql('PRAGMA foreign_keys=OFF')
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def db_session(client):
    session_generator = app.dependency_overrides[get_db]()
    session = next(session_generator)
    try:
        yield session
    finally:
        session_generator.close()
