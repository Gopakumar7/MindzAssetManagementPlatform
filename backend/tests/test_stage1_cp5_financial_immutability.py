"""Stage 1 CP5 Tests: PostgreSQL Database-Enforced Financial Immutability Controls."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from uuid import UUID, uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.currency_service import seed_currency_and_localization_defaults
from app.finance_service import (
    activate_category_policy_version,
    adjust_financial_profile,
    approve_asset_disposal,
    close_accounting_period,
    create_category_policy_version,
    dispose_asset,
    generate_fiscal_year_periods,
    post_single_depreciation,
    reopen_accounting_period,
    update_draft_policy_version,
)
from app.models import (
    Asset,
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    Company,
    User,
)
from app.schemas import (
    AssetCategoryFinancialPolicyDraftUpdate,
    AssetCategoryFinancialPolicyVersionCreate,
    AssetDisposalCreate,
    AssetFinancialAdjust,
)
from app.security_seed import seed_security_defaults
from tests.conftest import install_postgresql_triggers

BACKEND_DIR = Path(__file__).resolve().parents[1]

_CP5_TRIGGER_FUNCTIONS = (
    'trg_fn_prevent_depreciation_entry_mutation',
    'trg_fn_prevent_asset_disposal_mutation',
    'trg_fn_prevent_policy_version_mutation',
    'trg_fn_prevent_closed_period_mutation',
    'trg_fn_prevent_asset_financial_retro_mutation',
    'trg_fn_prevent_asset_book_retro_mutation',
)

_CP5_TRIGGERS = {
    'trg_no_update_delete_asset_deprec_entries',
    'trg_no_truncate_asset_deprec_entries',
    'trg_no_update_delete_asset_disposals',
    'trg_no_truncate_asset_disposals',
    'trg_no_update_delete_cat_fin_policies',
    'trg_no_truncate_cat_fin_policies',
    'trg_no_update_delete_accounting_periods',
    'trg_no_truncate_accounting_periods',
    'trg_no_retro_mutation_asset_financials',
    'trg_no_truncate_asset_financials',
    'trg_no_retro_mutation_asset_books',
    'trg_no_truncate_asset_books',
}


def _run_alembic(db_url: str, *args: str) -> None:
    env = os.environ.copy()
    env['DATABASE_URL'] = db_url
    env.pop('TEST_DATABASE_URL', None)
    result = subprocess.run(
        [sys.executable, '-m', 'alembic', *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'alembic {args} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}'


def _normalize_sql(ddl: str) -> str:
    return re.sub(r'\s+', ' ', ddl).strip()


def test_cp5_alembic_upgrade_downgrade_reupgrade_sqlite(tmp_path):
    """CP5 migration cleanly upgrades, downgrades, and re-upgrades on SQLite (PG-only triggers skipped)."""
    db_file = tmp_path / 'cp5_alembic_test.sqlite'
    db_url = f'sqlite:///{db_file.as_posix()}'

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261224_s1_sod_rbac')"))
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261225_s1_fin_immutability')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261225_s1_fin_immutability'
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', '20261224_s1_sod_rbac')
    _run_alembic(db_url, 'upgrade', '20261225_s1_fin_immutability')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261225_s1_fin_immutability'
    finally:
        engine.dispose()


def _seed_pg16_cp5_fixture(session):
    seed_security_defaults(session)
    seed_currency_and_localization_defaults(session)
    suffix = uuid4().hex[:6]
    maker = User(email=f'cp5-m-{suffix}@example.invalid', password_hash='unused', is_active=True)
    checker = User(email=f'cp5-c-{suffix}@example.invalid', password_hash='unused', is_active=True)
    co = Company(
        reference_number=f'CMP-I{suffix}',
        code=f'I{suffix}',
        name=f'CP5 Immut Co {suffix}',
        country_code='IN',
        functional_currency='INR',
        primary_accounting_framework='INDIAN_AS',
        require_disposal_approval=True,
    )
    session.add_all([maker, checker, co])
    session.flush()
    book = AssetBook(
        company_id=co.id,
        book_code='statutory',
        name='Statutory Book',
        book_type='statutory',
        accounting_framework='INDIAN_AS',
        currency='INR',
        fiscal_year_start_month=4,
        proration_mode='full_month',
        is_primary=True,
        status='active',
        effective_from=date(2026, 1, 1),
    )
    cat = AssetCategory(company_id=co.id, code=f'CAT-{suffix}', name='Machinery')
    session.add_all([book, cat])
    session.flush()
    assets = []
    for i in range(3):
        a = Asset(
            company_id=co.id,
            category_id=cat.id,
            asset_number=f'I{suffix}-AST-{i:04d}',
            status='in_stock',
            acquisition_date=date(2026, 4, 1),
            acquisition_cost=Decimal('12000.0000'),
        )
        session.add(a)
        session.flush()
        session.add(
            AssetFinancial(
                company_id=co.id,
                book_id=book.id,
                asset_id=a.id,
                capitalised_cost=Decimal('12000.0000'),
                currency='INR',
                depreciation_method='straight_line',
                useful_life_months=12,
                residual_value=Decimal('0.0000'),
                depreciation_start_date=date(2026, 4, 1),
                accumulated_depreciation=Decimal('0.0000'),
                current_book_value=Decimal('12000.0000'),
                financial_status='active',
            )
        )
        assets.append(a)
    session.commit()
    return co.id, book.id, cat.id, maker.id, checker.id, [a.id for a in assets]


def test_pg16_cp5_migration_catalog_and_conftest_functiondef_parity():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', 'head')

    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261225_s1_fin_immutability'
            installed_triggers = {
                r[0]
                for r in conn.execute(
                    text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
                ).all()
            }
            assert _CP5_TRIGGERS.issubset(installed_triggers)

            alembic_defs = {
                fn: _normalize_sql(
                    conn.execute(text("SELECT pg_get_functiondef(to_regproc(:fn))"), {'fn': fn}).scalar_one()
                )
                for fn in _CP5_TRIGGER_FUNCTIONS
            }

        # Verify downgrade cleanly removes all CP5 triggers and functions, then re-upgrade restores them
        _run_alembic(db_url, 'downgrade', '20261224_s1_sod_rbac')
        with engine.connect() as conn:
            remaining_triggers = {
                r[0]
                for r in conn.execute(
                    text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
                ).all()
            }
            assert _CP5_TRIGGERS.isdisjoint(remaining_triggers)
            for fn in _CP5_TRIGGER_FUNCTIONS:
                assert conn.execute(text("SELECT to_regproc(:fn)"), {'fn': fn}).scalar_one() is None

        _run_alembic(db_url, 'upgrade', 'head')

        # Verify exact pg_get_functiondef() parity with conftest.py:install_postgresql_triggers()
        install_postgresql_triggers(engine)
        with engine.connect() as conn:
            conftest_defs = {
                fn: _normalize_sql(
                    conn.execute(text("SELECT pg_get_functiondef(to_regproc(:fn))"), {'fn': fn}).scalar_one()
                )
                for fn in _CP5_TRIGGER_FUNCTIONS
            }
        assert alembic_defs == conftest_defs
    finally:
        engine.dispose()


def test_pg16_cp5_direct_sql_immutability_and_legitimate_workflows():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', 'head')
    engine = create_engine(db_url, pool_size=10, max_overflow=5, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    try:
        with SessionLocal() as s:
            co_id, book_id, cat_id, maker_id, checker_id, asset_ids = _seed_pg16_cp5_fixture(s)
            a0, a1, a2 = asset_ids

            # 1. Periods: generate FY, post depreciation, close period
            periods = generate_fiscal_year_periods(s, co_id, 2026, checker_id, book_id=book_id)
            apr_period = next(p for p in periods if p.period == '2026-04')
            apr_period_id = apr_period.id
            may_period_id = next(p.id for p in periods if p.period == '2026-05')
            entry = post_single_depreciation(s, co_id, a0, '2026-04', checker_id, book_id=book_id)
            entry_id = entry.id
            close_accounting_period(s, co_id, apr_period.id, checker_id, book_id=book_id)

            # 2. Policies: create draft, edit draft (allowed), activate v1, create v2 & supersede v1 (allowed)
            v1 = create_category_policy_version(
                s, co_id, cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=36),
                maker_id, book_id=book_id,
            )
            update_draft_policy_version(
                s, co_id, cat_id, v1.id,
                AssetCategoryFinancialPolicyDraftUpdate(useful_life_months=48),
                maker_id, book_id=book_id,
            )
            activate_category_policy_version(s, co_id, cat_id, v1.id, checker_id, book_id=book_id)
            v2 = create_category_policy_version(
                s, co_id, cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 10, 1), useful_life_months=60),
                maker_id, book_id=book_id,
            )
            activate_category_policy_version(s, co_id, cat_id, v2.id, checker_id, book_id=book_id)
            v3_draft = create_category_policy_version(
                s, co_id, cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2027, 4, 1), useful_life_months=72),
                maker_id, book_id=book_id,
            )
            v1_id, v2_id, v3_draft_id = v1.id, v2.id, v3_draft.id

            # 3. Disposal: request pending disposal on a1 -> approve by distinct checker (allowed)
            disp_pending = dispose_asset(
                s, co_id, a1,
                AssetDisposalCreate(
                    disposal_date=date(2026, 5, 10),
                    disposal_reason='sale',
                    disposal_method='direct_sale',
                    sale_proceeds=Decimal('9000.0000'),
                ),
                maker_id, book_id=book_id,
            )
            disp_id = disp_pending.id
            # Also create a second pending disposal on a2 to test pending-disposal tamper protection
            disp_a2 = dispose_asset(
                s, co_id, a2,
                AssetDisposalCreate(
                    disposal_date=date(2026, 5, 15),
                    disposal_reason='scrap',
                    disposal_method='recycled',
                    sale_proceeds=Decimal('0.0000'),
                ),
                maker_id, book_id=book_id,
            )
            disp_a2_id = disp_a2.id
            approve_asset_disposal(s, co_id, a1, checker_id, book_id=book_id)

            # 4. Legitimate prospective adjustment on a0 (after posting) -> allowed!
            adjust_financial_profile(
                s, co_id, a0,
                AssetFinancialAdjust(useful_life_months=24, notes='Prospective life extension'),
                checker_id, book_id=book_id,
            )

            # 5. Legitimate controlled audited reopen of closed period -> allowed!
            reopen_accounting_period(s, co_id, apr_period.id, 'Audit adjustment approved', checker_id, book_id=book_id)
            close_accounting_period(s, co_id, apr_period.id, checker_id, book_id=book_id)

        # --- Direct SQL Immutability Attacks (Bypassing ORM) ---
        def assert_sql_rejected(sql: str, params: dict, expected_substr: str):
            with engine.connect() as conn:
                with pytest.raises(DBAPIError) as exc_info:
                    conn.execute(text(sql), params)
                    conn.commit()
                conn.rollback()
                assert expected_substr in str(exc_info.value)

        # A. asset_depreciation_entries: UPDATE, DELETE, TRUNCATE rejected
        assert_sql_rejected(
            "UPDATE asset_depreciation_entries SET depreciation_amount = 1.00 WHERE id = :id",
            {'id': entry_id},
            'append-only and strictly immutable',
        )
        assert_sql_rejected(
            "DELETE FROM asset_depreciation_entries WHERE id = :id",
            {'id': entry_id},
            'append-only and strictly immutable',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE asset_depreciation_entries",
            {},
            'append-only and strictly immutable',
        )

        # B. asset_disposals: UPDATE approved, tamper pending, self-approve pending, forged gain_loss, DELETE, TRUNCATE rejected
        assert_sql_rejected(
            "UPDATE asset_disposals SET sale_proceeds = 99999.00 WHERE id = :id",
            {'id': disp_id},
            'Approved asset_disposals records are strictly immutable',
        )
        assert_sql_rejected(
            "UPDATE asset_disposals SET sale_proceeds = 500.00 WHERE id = :id",
            {'id': disp_a2_id},
            'Pending asset_disposals records only permit controlled maker-checker approval transition',
        )
        assert_sql_rejected(
            "UPDATE asset_disposals SET approval_status = 'approved', approved_by_id = :m, approved_at = now() WHERE id = :id",
            {'id': disp_a2_id, 'm': maker_id},
            'Pending asset_disposals records only permit controlled maker-checker approval transition',
        )
        assert_sql_rejected(
            "UPDATE asset_disposals SET approval_status = 'approved', approved_by_id = :c, approved_at = now(), gain_loss = 999999.00 WHERE id = :id",
            {'id': disp_a2_id, 'c': checker_id},
            'Pending asset_disposals records only permit controlled maker-checker approval transition',
        )
        assert_sql_rejected(
            "DELETE FROM asset_disposals WHERE id = :id",
            {'id': disp_id},
            'asset_disposals records cannot be deleted or truncated',
        )
        assert_sql_rejected(
            "DELETE FROM asset_disposals WHERE id = :id",
            {'id': disp_a2_id},
            'asset_disposals records cannot be deleted or truncated',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE asset_disposals",
            {},
            'asset_disposals records cannot be deleted or truncated',
        )

        # C. asset_category_financial_policies: UPDATE active, UPDATE superseded, draft maker-checker bypass, DELETE, TRUNCATE rejected; DELETE draft allowed
        assert_sql_rejected(
            "UPDATE asset_category_financial_policies SET useful_life_months = 99 WHERE id = :id",
            {'id': v2_id},
            'Active asset_category_financial_policies are immutable except for controlled supersession',
        )
        assert_sql_rejected(
            "UPDATE asset_category_financial_policies SET useful_life_months = 12 WHERE id = :id",
            {'id': v1_id},
            'Superseded asset_category_financial_policies are strictly immutable',
        )
        assert_sql_rejected(
            "UPDATE asset_category_financial_policies SET status = 'active', approved_by_id = NULL, approved_at = NULL WHERE id = :id",
            {'id': v3_draft_id},
            'activation requires maker-checker approval',
        )
        assert_sql_rejected(
            "UPDATE asset_category_financial_policies SET created_by_id = NULL, status = 'active', approved_by_id = :m, approved_at = now() WHERE id = :id",
            {'id': v3_draft_id, 'm': maker_id},
            'activation requires maker-checker approval',
        )
        assert_sql_rejected(
            "UPDATE asset_category_financial_policies SET status = 'superseded', effective_to = DATE '2027-05-01' WHERE id = :id",
            {'id': v3_draft_id},
            'cannot transition directly to superseded',
        )
        assert_sql_rejected(
            "DELETE FROM asset_category_financial_policies WHERE id = :id",
            {'id': v2_id},
            'Active or superseded asset_category_financial_policies cannot be deleted',
        )
        assert_sql_rejected(
            "DELETE FROM asset_category_financial_policies WHERE id = :id",
            {'id': v1_id},
            'Active or superseded asset_category_financial_policies cannot be deleted',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE asset_category_financial_policies",
            {},
            'asset_category_financial_policies cannot be truncated',
        )
        # Deleting a draft policy version IS permitted
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM asset_category_financial_policies WHERE id = :id"), {'id': v3_draft_id})

        # D. accounting_periods: closed/open calendar tampering, stale-metadata second reopen, DELETE, TRUNCATE rejected
        assert_sql_rejected(
            "UPDATE accounting_periods SET end_date = DATE '2026-04-28' WHERE id = :id",
            {'id': apr_period_id},
            'Calendar and identity columns of accounting_periods are strictly immutable',
        )
        assert_sql_rejected(
            "UPDATE accounting_periods SET end_date = DATE '2026-05-28' WHERE id = :id",
            {'id': may_period_id},
            'Calendar and identity columns of accounting_periods are strictly immutable',
        )
        assert_sql_rejected(
            "UPDATE accounting_periods SET status = 'open', reopen_reason = '   ' WHERE id = :id",
            {'id': apr_period_id},
            'Closed accounting_periods are immutable except for controlled audited reopen',
        )
        # Stale-metadata second reopen without fresh reopened_at is rejected
        assert_sql_rejected(
            "UPDATE accounting_periods SET status = 'open' WHERE id = :id",
            {'id': apr_period_id},
            'Closed accounting_periods are immutable except for controlled audited reopen',
        )
        assert_sql_rejected(
            "DELETE FROM accounting_periods WHERE id = :id",
            {'id': apr_period_id},
            'accounting_periods records cannot be deleted or truncated',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE accounting_periods",
            {},
            'accounting_periods records cannot be deleted or truncated',
        )

        # E. asset_financials: retroactive cost/NBV/accumulated_depreciation/status tampering, pending-disposal basis mutation, disposed mutation, DELETE, TRUNCATE rejected
        assert_sql_rejected(
            "UPDATE asset_financials SET capitalised_cost = 99999.00, current_book_value = 98999.00 WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a0},
            'Historical basis of asset_financials cannot be modified after depreciation entries or disposals exist',
        )
        assert_sql_rejected(
            "UPDATE asset_financials SET accumulated_depreciation = 0, current_book_value = 12000.00 WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a0},
            'accumulated_depreciation cannot decrease',
        )
        assert_sql_rejected(
            "UPDATE asset_financials SET current_book_value = 5000.00 WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a0},
            'current_book_value must equal capitalised_cost minus accumulated_depreciation',
        )
        assert_sql_rejected(
            "UPDATE asset_financials SET financial_status = 'draft' WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a0},
            'Historical basis of asset_financials cannot be modified after depreciation entries or disposals exist',
        )
        # a2 has 0 posted depreciation entries but has a pending_approval disposal -> historical basis locked!
        assert_sql_rejected(
            "UPDATE asset_financials SET capitalised_cost = 5000.00, current_book_value = 5000.00 WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a2},
            'Historical basis of asset_financials cannot be modified after depreciation entries or disposals exist',
        )
        assert_sql_rejected(
            "UPDATE asset_financials SET useful_life_months = 99 WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a1},
            'Disposed asset_financials records are strictly immutable',
        )
        assert_sql_rejected(
            "DELETE FROM asset_financials WHERE company_id = :c AND book_id = :b AND asset_id = :a",
            {'c': co_id, 'b': book_id, 'a': a0},
            'asset_financials with posted entries or disposals cannot be deleted',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE asset_financials CASCADE",
            {},
            'asset_financials cannot be truncated',
        )

        # F. asset_books: retroactive currency/book_type/framework/is_primary/book_code mutation, DELETE, TRUNCATE rejected
        assert_sql_rejected(
            "UPDATE asset_books SET currency = 'USD' WHERE id = :id",
            {'id': book_id},
            'Core accounting attributes of asset_books cannot be modified after financial records exist',
        )
        assert_sql_rejected(
            "UPDATE asset_books SET is_primary = FALSE WHERE id = :id",
            {'id': book_id},
            'Core accounting attributes of asset_books cannot be modified after financial records exist',
        )
        assert_sql_rejected(
            "UPDATE asset_books SET book_code = 'TAMPERED' WHERE id = :id",
            {'id': book_id},
            'Core accounting attributes of asset_books cannot be modified after financial records exist',
        )
        assert_sql_rejected(
            "DELETE FROM asset_books WHERE id = :id",
            {'id': book_id},
            'asset_books with financial records cannot be deleted',
        )
        assert_sql_rejected(
            "TRUNCATE TABLE asset_books CASCADE",
            {},
            'asset_books cannot be truncated',
        )

        # G. Shared Asset Master remains mutable!
        with engine.begin() as conn:
            conn.execute(text("UPDATE assets SET notes = 'Operational note updated' WHERE id = :id"), {'id': a0})

        # H. Concurrent direct-SQL tamper attempts against posted records -> all rejected, 0 deadlocks, data intact
        barrier = threading.Barrier(4)

        def tamper_worker(idx: int):
            with engine.connect() as conn:
                barrier.wait(timeout=15)
                try:
                    if idx % 2 == 0:
                        conn.execute(
                            text("UPDATE asset_depreciation_entries SET depreciation_amount = 0 WHERE id = :id"),
                            {'id': entry_id},
                        )
                    else:
                        conn.execute(
                            text("UPDATE asset_disposals SET sale_proceeds = 0 WHERE id = :id"),
                            {'id': disp_id},
                        )
                    conn.commit()
                    return 'UNEXPECTED_SUCCESS'
                except DBAPIError:
                    conn.rollback()
                    return 'REJECTED'

        with ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(tamper_worker, i) for i in range(4)]
            assert [f.result(timeout=15) for f in futs] == ['REJECTED'] * 4

        # Verify posted values remained 100% intact
        with engine.connect() as conn:
            amt = conn.execute(
                text("SELECT depreciation_amount FROM asset_depreciation_entries WHERE id = :id"),
                {'id': entry_id},
            ).scalar_one()
            proc = conn.execute(
                text("SELECT sale_proceeds FROM asset_disposals WHERE id = :id"),
                {'id': disp_id},
            ).scalar_one()
            assert amt == Decimal('1000.0000')
            assert proc == Decimal('9000.0000')
    finally:
        engine.dispose()
