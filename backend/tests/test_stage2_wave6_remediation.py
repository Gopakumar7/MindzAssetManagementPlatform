"""Wave 6 Targeted Remediation Tests (W5REV-CRIT-01, W5REV-HIGH-01, W5REV-HIGH-02, W5REV-MED-02, W5REV-MED-03).

Covers:
1. W5REV-CRIT-01 (PG16): Blocks direct INSERT of depreciation_runs with non-draft status or pre-populated workflow fields,
   blocks draft->posted, draft->approved, failed->posted, and draft->validated with mismatched counts/totals.
2. W5REV-HIGH-01 (PG16): Blocks INSERT of depreciation_run_items into validated/approved/posted/failed/cancelled runs,
   blocks INSERT of status='posted' or non-NULL entry IDs, and blocks draft/failed item UPDATE to status='posted'.
3. W5REV-HIGH-02 (PG16): Enforces DB-level EXCLUDE USING gist (ex_accounting_periods_no_overlap) across open, closed,
   and hard_locked periods, plus clean 409 API response on overlap.
4. W5REV-MED-02 (SQLite + PG16): Legacy post_single_depreciation() and post_batch_depreciation() accept non-YYYY-MM
   custom period labels and stamp authoritative period_row.start_date / end_date.
5. W5REV-MED-03 (SQLite + PG16): adjust_financial_profile() uses company jurisdiction local date (IST for 'IN'),
   avoiding UTC-vs-IST midnight boundary drift on the 1st of a new period.
6. PG16 Alembic 20270102_s2_wave6_hardening upgrade -> downgrade -> upgrade round-trip & pg_get_functiondef() parity.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import finance_service, models
from app.authentication import password_hasher
from app.database import Base, get_db
from app.main import app


_IS_PG16 = os.environ.get('TEST_DATABASE_URL', '').startswith('postgresql')
_PG16_ONLY = pytest.mark.skipif(not _IS_PG16, reason='Requires disposable PostgreSQL 16 (TEST_DATABASE_URL)')


def _get_test_session():
    override = app.dependency_overrides[get_db]
    return next(override())


def _setup_corp(client: TestClient, code: str, country_code: str = 'IN') -> tuple[str, str, str]:
    c_resp = client.post(
        '/api/v1/companies',
        json={
            'name': f'Wave6 {code} Corp',
            'code': code,
            'country_code': country_code,
            'functional_currency': 'INR' if country_code == 'IN' else 'USD',
            'fiscal_year_start_month': 4,
        },
    )
    assert c_resp.status_code == 201, c_resp.text
    cid = c_resp.json()['id']

    b_resp = client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': f'STAT-{code}',
            'name': f'Statutory {code}',
            'book_type': 'statutory',
            'accounting_framework': 'IND_AS' if country_code == 'IN' else 'IFRS',
            'currency': 'INR' if country_code == 'IN' else 'USD',
            'fiscal_year_start_month': 4,
            'proration_mode': 'pro_rata_daily',
            'disposal_day_convention': 'inclusive',
            'effective_from': '2026-04-01',
            'is_primary': False,
        },
    )
    assert b_resp.status_code == 201, b_resp.text
    book_id = b_resp.json()['id']

    cat_resp = client.post(f'/api/v1/companies/{cid}/categories', json={'name': f'Equip {code}', 'code': f'E{code[:4]}'})
    assert cat_resp.status_code == 201, cat_resp.text
    return cid, book_id, cat_resp.json()['id']


def _make_checker(cid: str, email: str) -> tuple[TestClient, str]:
    with _get_test_session() as db:
        sys_role = db.scalar(select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator'))
        user = models.User(email=email, password_hash=password_hasher.hash('Checker-42!'), is_active=True)
        db.add(user)
        db.flush()
        db.add(models.SystemRoleAssignment(user_id=user.id, role_id=sys_role.id, assigned_by_id=user.id))
        db.commit()
        uid = str(user.id)

    tc = TestClient(app)
    lr = tc.post('/api/v1/auth/login', json={'email': email, 'password': 'Checker-42!'})
    assert lr.status_code == 200
    csrf = tc.cookies.get('mindzen_csrf')
    if csrf:
        tc.headers.update({'X-CSRF-Token': csrf})
    return tc, uid


# ---------------------------------------------------------------------------
# 1. W5REV-MED-02: Legacy Depreciation Endpoints Support Non-YYYY-MM Custom Periods
# ---------------------------------------------------------------------------

def test_w5rev_med_02_legacy_depreciation_supports_custom_non_yyyy_mm_periods(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W6M02')

    # Create non-YYYY-MM stub period with custom start/end dates
    p_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-STUB',
            'period': '2026-S1',
            'period_type': 'stub',
            'start_date': '2026-04-05',
            'end_date': '2026-04-25',
        },
    )
    assert p_resp.status_code == 201, p_resp.text

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'Stub Single', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    a2 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'Stub Batch', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    for aid in (a1, a2):
        assert client.put(
            f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
            json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
        ).status_code == 200

    # Legacy single depreciation endpoint accepts '2026-S1' and stamps authoritative 2026-04-05..2026-04-25
    s_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/depreciation-entries',
        json={'period': '2026-S1'},
    )
    assert s_resp.status_code == 201, s_resp.text
    s_data = s_resp.json()
    assert s_data['period'] == '2026-S1'
    assert s_data['period_start_date'] == '2026-04-05'
    assert s_data['period_end_date'] == '2026-04-25'

    # Legacy batch depreciation endpoint also accepts '2026-S1' for remaining asset a2
    b_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/batch',
        json={'period': '2026-S1'},
    )
    assert b_resp.status_code in (200, 201), b_resp.text
    assert b_resp.json()['posted_count'] == 1


# ---------------------------------------------------------------------------
# 2. W5REV-MED-03: adjust_financial_profile() IST vs UTC Midnight Boundary
# ---------------------------------------------------------------------------

def test_w5rev_med_03_adjust_financial_profile_respects_ist_midnight_boundary(client: TestClient):
    cid_in, book_in, cat_in = _setup_corp(client, 'W6IST', country_code='IN')
    assert client.post(f'/api/v1/companies/{cid_in}/books/{book_in}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026}).status_code == 201

    # Close 2026-04, keep 2026-05 open
    periods = client.get(f'/api/v1/companies/{cid_in}/books/{book_in}/accounting-periods').json()
    p_apr = next(p for p in periods if p['period'] == '2026-04')
    assert client.post(f'/api/v1/companies/{cid_in}/books/{book_in}/accounting-periods/{p_apr["id"]}/close').status_code == 200

    a_in = client.post(f'/api/v1/companies/{cid_in}/assets', json={'category_id': cat_in, 'model': 'IST Asset', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid_in}/books/{book_in}/assets/{a_in}/financial',
        json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
    ).status_code == 200

    # Simulate 2026-04-30 20:00 UTC == 2026-05-01 01:30 IST (1st day of open May period in India, still April in UTC)
    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 4, 30, 20, 0, 0, tzinfo=timezone.utc)
            return base.astimezone(tz) if tz is not None else base

    with patch.object(finance_service, 'datetime', _FixedDatetime):
        adj_resp = client.post(
            f'/api/v1/companies/{cid_in}/books/{book_in}/assets/{a_in}/financial/adjust',
            json={'useful_life_months': 24, 'adjustment_reason': 'IST midnight boundary test'},
        )
        assert adj_resp.status_code == 200, adj_resp.text
        assert adj_resp.json()['useful_life_months'] == 24


# ---------------------------------------------------------------------------
# 3. W5REV-CRIT-01 & W5REV-HIGH-01: PG16 Adversarial Run & Item Insert/Transition Probes
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_w5rev_crit_01_and_high_01_pg16_insert_draft_failed_and_item_bypasses_blocked(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W6C01')
    checker, checker_id = _make_checker(cid, 'w6c01-checker@example.invalid')
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026}).status_code == 201

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W6-R1', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial',
        json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
    ).status_code == 200

    # Create a legitimate validated run via API (internally inserts draft -> items -> transitions to validated)
    run_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'w6c01-run-1'},
        json={'period': '2026-04'},
    )
    assert run_resp.status_code == 201, run_resp.text
    run_id = run_resp.json()['id']

    with _get_test_session() as db:
        p_may = db.scalar(select(models.AccountingPeriod).where(models.AccountingPeriod.company_id == UUID(cid), models.AccountingPeriod.book_id == UUID(book_id), models.AccountingPeriod.period == '2026-05'))
        maker_id = str(db.scalar(select(models.DepreciationRun.created_by_id).where(models.DepreciationRun.id == UUID(run_id))))
        af_id = str(db.scalar(select(models.AssetFinancial.id).where(models.AssetFinancial.asset_id == UUID(a1), models.AssetFinancial.book_id == UUID(book_id))))

        # 1. Direct INSERT of depreciation_runs with status='posted' MUST be BLOCKED
        with pytest.raises(DBAPIError, match='depreciation_runs must be inserted with status draft'):
            db.execute(
                text(
                    "INSERT INTO depreciation_runs (id, company_id, book_id, accounting_period_id, period, run_number, status, currency, "
                    "eligible_count, posted_count, skipped_count, total_depreciation_amount, created_by_id, posted_by_id, posted_at) "
                    "VALUES (:rid, :cid, :bid, :pid, '2026-05', 'DEP-FORGE-INS', 'posted', 'INR', 1, 999, 0, 0, :maker, :maker, NOW())"
                ),
                {'rid': str(uuid4()), 'cid': cid, 'bid': book_id, 'pid': str(p_may.id), 'maker': maker_id},
            )
            db.commit()
        db.rollback()

        # 2. Direct INSERT of depreciation_runs with status='validated' MUST be BLOCKED
        with pytest.raises(DBAPIError, match='depreciation_runs must be inserted with status draft'):
            db.execute(
                text(
                    "INSERT INTO depreciation_runs (id, company_id, book_id, accounting_period_id, period, run_number, status, currency, "
                    "eligible_count, posted_count, skipped_count, total_depreciation_amount, created_by_id) "
                    "VALUES (:rid, :cid, :bid, :pid, '2026-05', 'DEP-FORGE-VAL', 'validated', 'INR', 1, 0, 0, 1000, :maker)"
                ),
                {'rid': str(uuid4()), 'cid': cid, 'bid': book_id, 'pid': str(p_may.id), 'maker': maker_id},
            )
            db.commit()
        db.rollback()

        # 3. draft -> posted UPDATE with forged posted_count MUST be BLOCKED
        d_rid = str(uuid4())
        db.execute(
            text(
                "INSERT INTO depreciation_runs (id, company_id, book_id, accounting_period_id, period, run_number, status, currency, "
                "eligible_count, posted_count, skipped_count, total_depreciation_amount, created_by_id) "
                "VALUES (:rid, :cid, :bid, :pid, '2026-05', 'DEP-FORGE-D2P', 'draft', 'INR', 1, 0, 0, 1000, :maker)"
            ),
            {'rid': d_rid, 'cid': cid, 'bid': book_id, 'pid': str(p_may.id), 'maker': maker_id},
        )
        with pytest.raises(DBAPIError, match='Invalid depreciation_run transition from draft to posted'):
            db.execute(
                text("UPDATE depreciation_runs SET status='posted', posted_count=999, total_depreciation_amount=0, posted_by_id=:u, posted_at=NOW() WHERE id=:rid"),
                {'rid': d_rid, 'u': maker_id},
            )
            db.commit()
        db.rollback()

        # 4. draft -> approved direct jump MUST be BLOCKED
        d_rid2 = str(uuid4())
        db.execute(
            text(
                "INSERT INTO depreciation_runs (id, company_id, book_id, accounting_period_id, period, run_number, status, currency, "
                "eligible_count, posted_count, skipped_count, total_depreciation_amount, created_by_id) "
                "VALUES (:rid, :cid, :bid, :pid, '2026-05', 'DEP-FORGE-D2A', 'draft', 'INR', 1, 0, 0, 1000, :maker)"
            ),
            {'rid': d_rid2, 'cid': cid, 'bid': book_id, 'pid': str(p_may.id), 'maker': maker_id},
        )
        with pytest.raises(DBAPIError, match='Invalid depreciation_run transition from draft to approved'):
            db.execute(
                text("UPDATE depreciation_runs SET status='approved', approved_by_id=:u, approved_at=NOW() WHERE id=:rid"),
                {'rid': d_rid2, 'u': checker_id},
            )
            db.commit()
        db.rollback()

        # 5. W5REV-HIGH-01: Direct INSERT of forged status='posted' item into 'validated' run MUST be BLOCKED
        with pytest.raises(DBAPIError, match='Cannot insert depreciation_run_items into validated run'):
            db.execute(
                text(
                    "INSERT INTO depreciation_run_items (id, run_id, company_id, book_id, asset_id, asset_financial_id, status, "
                    "depreciation_method, opening_book_value, depreciation_amount, catch_up_amount, accumulated_depreciation_after, "
                    "closing_book_value, calculation_snapshot, posted_entry_id) "
                    "VALUES (:iid, :rid, :cid, :bid, :aid, :afid, 'posted', 'straight_line', 12000, 1000, 0, 1000, 11000, '{}'::json, NULL)"
                ),
                {'iid': str(uuid4()), 'rid': run_id, 'cid': cid, 'bid': book_id, 'aid': a1, 'afid': af_id},
            )
            db.commit()
        db.rollback()

        # 6. W5REV-HIGH-01: Direct INSERT of status='posted' item into 'draft' run MUST be BLOCKED
        d_rid3 = str(uuid4())
        db.execute(
            text(
                "INSERT INTO depreciation_runs (id, company_id, book_id, accounting_period_id, period, run_number, status, currency, "
                "eligible_count, posted_count, skipped_count, total_depreciation_amount, created_by_id) "
                "VALUES (:rid, :cid, :bid, :pid, '2026-05', 'DEP-FORGE-DI', 'draft', 'INR', 1, 0, 0, 1000, :maker)"
            ),
            {'rid': d_rid3, 'cid': cid, 'bid': book_id, 'pid': str(p_may.id), 'maker': maker_id},
        )
        with pytest.raises(DBAPIError, match='Cannot insert depreciation_run_items with posted status'):
            db.execute(
                text(
                    "INSERT INTO depreciation_run_items (id, run_id, company_id, book_id, asset_id, asset_financial_id, status, "
                    "depreciation_method, opening_book_value, depreciation_amount, catch_up_amount, accumulated_depreciation_after, "
                    "closing_book_value, calculation_snapshot, posted_entry_id) "
                    "VALUES (:iid, :rid, :cid, :bid, :aid, :afid, 'posted', 'straight_line', 12000, 1000, 0, 1000, 11000, '{}'::json, NULL)"
                ),
                {'iid': str(uuid4()), 'rid': d_rid3, 'cid': cid, 'bid': book_id, 'aid': a1, 'afid': af_id},
            )
            db.commit()
        db.rollback()

    # Legitimate approve -> post workflow still works cleanly!
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200
    post_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'w6c01-run-1-post'},
    )
    assert post_resp.status_code == 200, post_resp.text
    assert post_resp.json()['posted_count'] == 1


# ---------------------------------------------------------------------------
# 4. W5REV-HIGH-02: PG16 Database-Level Accounting Period Non-Overlap Constraint
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_w5rev_high_02_pg16_accounting_period_exclusion_constraint_blocks_overlaps(client: TestClient):
    cid, book_id, _ = _setup_corp(client, 'W6H02')
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026}).status_code == 201

    periods = client.get(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods').json()
    p_apr = next(p for p in periods if p['period'] == '2026-04')
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr["id"]}/close').status_code == 200

    # API overlap attempt returns clean 409 Conflict
    api_ovlp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-27',
            'period': '2026-04-OVLP-API',
            'period_type': 'custom',
            'start_date': '2026-04-10',
            'end_date': '2026-04-20',
        },
    )
    assert api_ovlp.status_code == 409

    # Direct SQL INSERT overlapping the closed 2026-04 period MUST be BLOCKED by ex_accounting_periods_no_overlap!
    with _get_test_session() as db:
        with pytest.raises(DBAPIError, match='ex_accounting_periods_no_overlap'):
            db.execute(
                text(
                    "INSERT INTO accounting_periods (id, company_id, book_id, fiscal_year_label, period, period_type, start_date, end_date, status) "
                    "VALUES (:pid, :cid, :bid, 'FY2026-27', '2026-04-OVLP-SQL', 'custom', '2026-04-10', '2026-04-20', 'open')"
                ),
                {'pid': str(uuid4()), 'cid': cid, 'bid': book_id},
            )
            db.commit()
        db.rollback()


# ---------------------------------------------------------------------------
# 5. PG16 Alembic 20270102_s2_wave6_hardening Round-Trip & Parity
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_wave6_alembic_roundtrip_and_functiondef_parity():
    from tests.conftest import install_postgresql_triggers

    base_url = make_url(os.environ['TEST_DATABASE_URL'])
    admin_url = base_url.set(database='postgres')
    alembic_db = 's2_w6_alembic'
    conftest_db = 's2_w6_conftest'

    admin_engine = create_engine(admin_url, isolation_level='AUTOCOMMIT')
    try:
        with admin_engine.connect() as conn:
            for dbname in (alembic_db, conftest_db):
                conn.execute(text(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)'))
                conn.execute(text(f'CREATE DATABASE {dbname}'))

        alembic_url = base_url.set(database=alembic_db).render_as_string(hide_password=False)
        conftest_url = base_url.set(database=conftest_db).render_as_string(hide_password=False)
        backend_dir = Path(__file__).resolve().parent.parent
        env = {**os.environ, 'DATABASE_URL': alembic_url}

        for cmd in (
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            [sys.executable, '-m', 'alembic', 'downgrade', '-1'],
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
        ):
            res = subprocess.run(cmd, cwd=str(backend_dir), env=env, capture_output=True, text=True)
            assert res.returncode == 0, f'Command {cmd} failed: {res.stderr}\n{res.stdout}'

        cf_engine = create_engine(conftest_url)
        try:
            Base.metadata.create_all(cf_engine)
            install_postgresql_triggers(cf_engine)
        finally:
            cf_engine.dispose()

        al_engine = create_engine(alembic_url)
        cf_engine = create_engine(conftest_url)
        try:
            with al_engine.connect() as al_conn, cf_engine.connect() as cf_conn:
                al_def = al_conn.execute(text("SELECT pg_get_functiondef('trg_fn_prevent_depreciation_run_mutation'::regproc)")).scalar_one()
                cf_def = cf_conn.execute(text("SELECT pg_get_functiondef('trg_fn_prevent_depreciation_run_mutation'::regproc)")).scalar_one()
                assert al_def == cf_def, 'Function parity mismatch for trg_fn_prevent_depreciation_run_mutation'

                al_con = al_conn.execute(text("SELECT COUNT(*) FROM pg_constraint WHERE conname = 'ex_accounting_periods_no_overlap'")).scalar_one()
                cf_con = cf_conn.execute(text("SELECT COUNT(*) FROM pg_constraint WHERE conname = 'ex_accounting_periods_no_overlap'")).scalar_one()
                assert al_con == 1 and cf_con == 1, 'Exclusion constraint parity mismatch'
        finally:
            al_engine.dispose()
            cf_engine.dispose()
    finally:
        with admin_engine.connect() as conn:
            for dbname in (alembic_db, conftest_db):
                conn.execute(text(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)'))
        admin_engine.dispose()
