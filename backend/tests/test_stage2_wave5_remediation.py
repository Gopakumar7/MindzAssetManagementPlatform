"""Wave 5 Targeted Remediation Tests (RGR-P1-01, RGR-P1-03, Alembic & pg_get_functiondef parity).

Reproduces and proves closure of:
- RGR-P1-01:
  1. Direct-SQL `validated -> posted` bypass (with forged posted_count, wiped total, unacknowledged errors) BLOCKED on PG16.
  2. Direct-SQL mutation of `depreciation_run_items` on a `validated` run BLOCKED on PG16.
  3. Direct-SQL posting of a dual-amount (`depreciation_amount > 0 AND catch_up_amount > 0`) item omitting `posted_entry_id` BLOCKED on PG16.
  4. Direct-SQL linking of an entry with mismatched `depreciation_amount` (`0.01` vs approved amount) BLOCKED on PG16.
- RGR-P1-03:
  5. Custom-period date gap (`2026-04-28` between `2026-04` ending `2026-04-25` and `2026-05` starting `2026-05-01`)
     MUST return clean `409 Conflict` (NEVER fall back to `'2026-04'` by label or raise `500`).
  6. `adjust_financial_profile()` works cleanly on non-`YYYY-MM` custom/stub period books using `target_date`.
- Alembic `20270101_s2_wave5_integrity_perf` `upgrade -> downgrade -> upgrade` and exact `pg_get_functiondef()` parity.
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timezone, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError

from app import models
from app.authentication import password_hasher
from app.database import Base, get_db
from app.main import app


_PG16_ONLY = pytest.mark.skipif(
    not os.environ.get('TEST_DATABASE_URL', '').startswith('postgresql'),
    reason='Requires disposable PostgreSQL 16 (TEST_DATABASE_URL)',
)


def _get_test_session():
    gen = app.dependency_overrides[get_db]()
    return next(gen)


def _setup_corp(client: TestClient, code: str, proration: str = 'pro_rata_daily'):
    cid = client.post(
        '/api/v1/companies',
        json={
            'name': f'Wave5 Corp {code}',
            'code': code,
            'country_code': 'IN',
            'default_currency': 'INR',
            'fiscal_year_start_month': 4,
        },
    ).json()['id']
    book_id = client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': f'STAT_{code}',
            'name': f'Statutory {code}',
            'book_type': 'statutory',
            'accounting_framework': 'IND_AS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': proration,
            'disposal_day_convention': 'include_disposal_day',
            'effective_from': '2026-04-01',
        },
    ).json()['id']
    cat_id = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'name': f'IT {code}', 'code': f'IT_{code}'},
    ).json()['id']
    return cid, book_id, cat_id


def _make_checker(cid: str, email: str):
    db = _get_test_session()
    try:
        role = db.scalar(select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator'))
        user = models.User(email=email, password_hash=password_hasher.hash('Wave5-Pass-99!'), is_active=True)
        db.add(user)
        db.flush()
        db.add(models.SystemRoleAssignment(user_id=user.id, role_id=role.id, assigned_by_id=user.id))
        db.commit()
        uid = str(user.id)
    finally:
        db.close()

    c = TestClient(app)
    r = c.post('/api/v1/auth/login', json={'email': email, 'password': 'Wave5-Pass-99!'})
    assert r.status_code == 200, r.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c, uid


# ---------------------------------------------------------------------------
# 1. RGR-P1-03: Custom-Period Date Gap Rejected 409 + adjust_financial_profile
# ---------------------------------------------------------------------------

def test_rgr_p1_03_date_gap_rejects_409_and_adjust_profile_uses_target_date(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W5GAP')

    # Custom period '2026-04' ends on 2026-04-25, leaving a gap 2026-04-26..2026-04-30
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-27',
            'period': '2026-04',
            'period_type': 'custom',
            'start_date': '2026-03-26',
            'end_date': '2026-04-25',
        },
    ).status_code == 201

    # Also create a non-YYYY-MM stub period covering today's UTC date for adjust_financial_profile()
    today = datetime.now(timezone.utc).date()
    stub_start = date(today.year, today.month, 1)
    stub_end = date(today.year, today.month, 28) if today.day <= 28 else today
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': f'FY{today.year}-STUB',
            'period': f'{today.year}-STUB-NOW',
            'period_type': 'custom',
            'start_date': stub_start.isoformat(),
            'end_date': stub_end.isoformat(),
        },
    ).status_code == 201

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W5-Gap-A1', 'acquisition_cost': 36500, 'acquisition_date': '2026-03-26'}).json()['id']
    assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial', json={'capitalised_cost': 36500, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-03-26'}).status_code == 200

    # Disposal date 2026-04-28 falls in the gap -> MUST return clean 409 (NEVER match '2026-04' by label!)
    r_gap = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/dispose',
        json={'disposal_date': '2026-04-28', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 30000},
    )
    assert r_gap.status_code == 409, r_gap.text
    assert '2026-04-28' in r_gap.text

    # adjust_financial_profile() resolves today's non-YYYY-MM stub period via target_date -> 200 OK!
    r_adj = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial/adjust',
        json={'useful_life_months': 24, 'reason': 'Useful life estimate update on stub calendar'},
    )
    assert r_adj.status_code == 200, r_adj.text


# ---------------------------------------------------------------------------
# 2. RGR-P1-01 (PG16): Direct-SQL validated->posted, Dual-Amount & Amount Match
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_rgr_p1_01_pg16_validated_bypass_dual_amount_and_amount_mismatch_blocked(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W5P11', proration='full_month')
    checker, checker_id = _make_checker(cid, 'w5p11-checker@example.invalid')

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W5-R1', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial', json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'}).status_code == 200

    # Create a validated run (NOT approved!)
    run_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'w5p11-run-1'},
        json={'period': '2026-04'},
    ).json()['id']

    with _get_test_session() as db:
        # 1. Reproduced Wave 4 bypass: validated -> posted with forged posted_count & wiped total MUST be BLOCKED
        with pytest.raises(DBAPIError, match='validated depreciation_runs header fields and totals are immutable'):
            db.execute(
                text("UPDATE depreciation_runs SET status='posted', posted_count=99999, total_depreciation_amount=0, posted_by_id=created_by_id, posted_at=NOW() WHERE id=:rid"),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

        # 2. Direct validated -> posted without changing totals MUST ALSO be BLOCKED when require_depreciation_run_approval=TRUE
        with pytest.raises(DBAPIError, match='validated depreciation_runs cannot transition directly to posted'):
            db.execute(
                text("UPDATE depreciation_runs SET status='posted', posted_count=1, posted_by_id=:uid, posted_at=NOW() WHERE id=:rid"),
                {'rid': run_id, 'uid': checker_id},
            )
            db.commit()
        db.rollback()

        # 3. Direct mutation of depreciation_run_items while parent run is validated MUST be BLOCKED
        with pytest.raises(DBAPIError, match='calculation and identity columns of validated depreciation_run_items are immutable'):
            db.execute(
                text("UPDATE depreciation_run_items SET depreciation_amount = 0, closing_book_value = opening_book_value WHERE run_id=:rid"),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

    # Now approve the run properly
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200

    with _get_test_session() as db:
        p_apr = db.scalar(select(models.AccountingPeriod).where(models.AccountingPeriod.company_id == UUID(cid), models.AccountingPeriod.book_id == UUID(book_id), models.AccountingPeriod.period == '2026-04'))
        # 4. Linking an entry with WRONG depreciation_amount (0.01 instead of 1000.00) MUST be BLOCKED
        wrong_amt_eid = uuid4()
        db.execute(
            text(
                "INSERT INTO asset_depreciation_entries (id, company_id, book_id, asset_id, accounting_period_id, run_id, "
                "ledger_sequence, entry_type, period, period_start_date, period_end_date, depreciation_amount, "
                "accumulated_depreciation_after, book_value_after, method, calculation_snapshot, posted_by_id) "
                "VALUES (:eid, :cid, :bid, :aid, :pid, :rid, 1, 'normal', '2026-04', '2026-04-01', '2026-04-30', 0.01, 0.01, 11999.99, 'straight_line', '{}'::json, :uid)"
            ),
            {'eid': str(wrong_amt_eid), 'cid': cid, 'bid': book_id, 'aid': a1, 'pid': str(p_apr.id), 'rid': run_id, 'uid': checker_id},
        )
        with pytest.raises(DBAPIError, match='posted_entry_id must reference a matching-amount normal entry'):
            db.execute(
                text("UPDATE depreciation_run_items SET status='posted', posted_entry_id=:eid WHERE run_id=:rid AND asset_id=:aid"),
                {'eid': str(wrong_amt_eid), 'rid': run_id, 'aid': a1},
            )
            db.commit()
        db.rollback()

    # 5. Dual-amount item (depreciation_amount > 0 AND catch_up_amount > 0) MUST reject NULL posted_entry_id
    #    even when posted_catch_up_entry_id is populated!
    with _get_test_session() as db:
        p_may = db.scalar(select(models.AccountingPeriod).where(models.AccountingPeriod.company_id == UUID(cid), models.AccountingPeriod.book_id == UUID(book_id), models.AccountingPeriod.period == '2026-05'))
        maker_uuid = db.scalar(select(models.DepreciationRun.created_by_id).where(models.DepreciationRun.id == UUID(run_id)))
        af_obj = db.scalar(select(models.AssetFinancial).where(models.AssetFinancial.asset_id == UUID(a1), models.AssetFinancial.book_id == UUID(book_id)))
        dual_run = models.DepreciationRun(
            id=uuid4(),
            company_id=UUID(cid),
            book_id=UUID(book_id),
            accounting_period_id=p_may.id,
            period='2026-05',
            run_number='DEP-DUAL-001',
            status='draft',
            currency='INR',
            eligible_count=1,
            posted_count=0,
            skipped_count=0,
            total_depreciation_amount=Decimal('1500.00'),
            created_by_id=maker_uuid,
        )
        db.add(dual_run)
        db.flush()
        dual_item = models.DepreciationRunItem(
            id=uuid4(),
            run_id=dual_run.id,
            company_id=UUID(cid),
            book_id=UUID(book_id),
            asset_id=UUID(a1),
            asset_financial_id=af_obj.id,
            status='eligible',
            depreciation_method='straight_line',
            opening_book_value=Decimal('12000.00'),
            depreciation_amount=Decimal('1000.00'),
            catch_up_amount=Decimal('500.00'),
            accumulated_depreciation_after=Decimal('1500.00'),
            closing_book_value=Decimal('10500.00'),
            calculation_snapshot={},
        )
        db.add(dual_item)
        db.flush()
        dual_run.status = 'validated'
        db.flush()
        dual_run.status = 'approved'
        dual_run.approved_by_id = UUID(checker_id)
        dual_run.approved_at = datetime.now(timezone.utc)
        db.flush()
        cu_eid = uuid4()
        db.execute(
            text(
                "INSERT INTO asset_depreciation_entries (id, company_id, book_id, asset_id, accounting_period_id, run_id, "
                "ledger_sequence, entry_type, period, period_start_date, period_end_date, attributed_from_date, attributed_to_date, "
                "depreciation_amount, accumulated_depreciation_after, book_value_after, method, calculation_snapshot, posted_by_id) "
                "VALUES (:eid, :cid, :bid, :aid, :pid, :rid, 1, 'catch_up', '2026-05', '2026-05-01', '2026-05-31', '2026-04-01', '2026-04-30', "
                "500.00, 500.00, 11500.00, 'straight_line', '{}'::json, :uid)"
            ),
            {'eid': str(cu_eid), 'cid': cid, 'bid': book_id, 'aid': a1, 'pid': str(p_may.id), 'rid': str(dual_run.id), 'uid': checker_id},
        )
        with pytest.raises(DBAPIError, match='depreciation_run_items with depreciation_amount > 0 require posted_entry_id'):
            db.execute(
                text(
                    "UPDATE depreciation_run_items SET status='posted', posted_entry_id=NULL, catch_up_entry_id=:ceid "
                    "WHERE id=:iid"
                ),
                {'ceid': str(cu_eid), 'iid': str(dual_item.id)},
            )
            db.commit()
        db.rollback()

    # Legitimate posting still succeeds cleanly!
    post_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'w5p11-run-1-post'},
    )
    assert post_resp.status_code == 200, post_resp.text
    assert post_resp.json()['posted_count'] == 1


# ---------------------------------------------------------------------------
# 3. PG16 Alembic 20270101_s2_wave5_integrity_perf Round-Trip & Parity
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_wave5_alembic_roundtrip_and_functiondef_parity():
    from tests.conftest import install_postgresql_triggers

    base_url = make_url(os.environ['TEST_DATABASE_URL'])
    admin_url = base_url.set(database='postgres')
    alembic_db = 's2_w5_alembic'
    conftest_db = 's2_w5_conftest'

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
                for fn_name in (
                    'trg_fn_prevent_asset_disposal_mutation',
                    'trg_fn_reconcile_depreciation_ledger_sum',
                    'trg_fn_prevent_depreciation_run_mutation',
                ):
                    al_def = al_conn.execute(text(f"SELECT pg_get_functiondef('{fn_name}'::regproc)")).scalar_one()
                    cf_def = cf_conn.execute(text(f"SELECT pg_get_functiondef('{fn_name}'::regproc)")).scalar_one()
                    assert al_def == cf_def, f'Function parity mismatch for {fn_name}'
        finally:
            al_engine.dispose()
            cf_engine.dispose()
    finally:
        with admin_engine.connect() as conn:
            for dbname in (alembic_db, conftest_db):
                conn.execute(text(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)'))
        admin_engine.dispose()
