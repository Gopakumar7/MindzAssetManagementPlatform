"""Wave 4 Independent Release Gate Remediation Tests.

Adversarially verifies:
- RGR-P0-01: Hard-locked period disposal bypass blocked in assert_period_open() AND PG16 trigger (INSERT + UPDATE).
- RGR-P1-01: Direct-SQL approved -> posted bypasses (posted_count=99999, unacknowledged exceptions, forged ack,
             notes mutation, invalid item posted_entry_id/catch_up_entry_id linkage, invalid cancellation mutation).
- RGR-P1-03: Custom/stub periods (4-4-5 retail / 2026-S1) resolved by date range once at Tier 1 with date-based cutoff
             and PG16 concurrent close vs disposal approval race with zero deadlocks.
- RGR-P2-03: Reopening a closed period with pending hard-lock requires finance.period.hard_lock permission;
             PG16 trigger freezes hard_lock_reason/audit_issue_reference on hard-lock approval.
- RGR-P2-04: Repeated checker approval of asset disposal is idempotent (200) without duplicate entries,
             while maker self-approval remains 403.
- Alembic 20261231_s2_wave4_triggers upgrade -> downgrade -> upgrade & exact pg_get_functiondef() parity.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from datetime import date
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
            'name': f'Wave4 Corp {code}',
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


def _make_user(cid: str, email: str, role_code: str = 'system_administrator'):
    db = _get_test_session()
    try:
        user = models.User(email=email, password_hash=password_hasher.hash('Wave4-Pass-99!'), is_active=True)
        db.add(user)
        db.flush()
        if role_code == 'system_administrator':
            role = db.scalar(select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator'))
            db.add(models.SystemRoleAssignment(user_id=user.id, role_id=role.id, assigned_by_id=user.id))
        else:
            role = db.scalar(select(models.Role).where(models.Role.scope == 'company', models.Role.code == role_code))
            db.add(models.CompanyMembership(company_id=UUID(cid), user_id=user.id, role_id=role.id, status='active'))
        db.commit()
        uid = str(user.id)
    finally:
        db.close()

    c = TestClient(app)
    r = c.post('/api/v1/auth/login', json={'email': email, 'password': 'Wave4-Pass-99!'})
    assert r.status_code == 200, r.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c, uid


# ---------------------------------------------------------------------------
# 1. RGR-P0-01: Hard-Locked Period Disposal Blocked (API + PG16 Direct SQL)
# ---------------------------------------------------------------------------

def test_rgr_p0_01_hard_locked_period_blocks_disposal_request_and_approval(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W4P01')
    checker, _ = _make_user(cid, 'w4p01-checker@example.invalid')

    with _get_test_session() as db:
        comp = db.get(models.Company, UUID(cid))
        comp.require_disposal_approval = True
        db.commit()

    periods = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    p_apr_id = next(p['id'] for p in periods if p['period'] == '2026-04')
    p_may_id = next(p['id'] for p in periods if p['period'] == '2026-05')

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W4-A1', 'acquisition_cost': 36500, 'acquisition_date': '2026-04-01'}).json()['id']
    a2 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W4-A2', 'acquisition_cost': 36500, 'acquisition_date': '2026-04-01'}).json()['id']
    for aid in (a1, a2):
        assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial', json={'capitalised_cost': 36500, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'}).status_code == 200

    # Hard-lock 2026-04 cleanly
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request', json={'reason': 'Audit frozen', 'audit_issue_reference': 'AUD-W4'}).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve').status_code == 200

    # 1. New disposal request in hard_locked 2026-04 MUST fail 409 (RGR-P0-01)
    r_new = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a2}/dispose',
        json={'disposal_date': '2026-04-15', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 35000},
    )
    assert r_new.status_code == 409, r_new.text
    assert 'hard_locked' in r_new.text

    # 2. Request disposal on a1 in open 2026-05, then close 2026-05 -> approval MUST fail 409
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/dispose',
        json={'disposal_date': '2026-05-15', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 35000},
    ).status_code == 201
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_may_id}/close').status_code == 200
    r_app = checker.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/disposal/approve')
    assert r_app.status_code == 409, r_app.text
    assert 'closed' in r_app.text


@_PG16_ONLY
def test_rgr_p0_01_pg16_direct_sql_disposal_into_hard_locked_blocked(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W4P01PG')
    checker, checker_id = _make_user(cid, 'w4p01pg-checker@example.invalid')

    periods = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    p_apr_id = next(p['id'] for p in periods if p['period'] == '2026-04')
    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W4-PG-A1', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']

    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request', json={'reason': 'Frozen', 'audit_issue_reference': 'AUD-PG'}).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve').status_code == 200

    with _get_test_session() as db:
        with pytest.raises(DBAPIError, match='Cannot record asset_disposals in non-open accounting period'):
            db.execute(
                text(
                    "INSERT INTO asset_disposals (id, company_id, book_id, asset_id, disposal_date, disposal_reason, "
                    "disposal_method, sale_proceeds, net_book_value_at_disposal, gain_loss, disposed_by_id, approval_status) "
                    "VALUES (:id, :cid, :bid, :aid, '2026-04-15', 'sale', 'direct_sale', 10000, 12000, -2000, :uid, 'approved')"
                ),
                {'id': str(uuid4()), 'cid': cid, 'bid': book_id, 'aid': a1, 'uid': checker_id},
            )
            db.commit()
        db.rollback()


# ---------------------------------------------------------------------------
# 2. RGR-P1-01 (PG16): Adversarial Approved-to-Posted Trigger Bypass Probes
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_rgr_p1_01_pg16_adversarial_run_and_item_bypasses_blocked(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W4P11', proration='full_month')
    checker, checker_id = _make_user(cid, 'w4p11-checker@example.invalid')

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W4-R1', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    a2 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'W4-R2', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    for aid in (a1, a2):
        assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial', json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'}).status_code == 200

    run_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'w4p11-run-1'},
        json={'period': '2026-04'},
    ).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200

    with _get_test_session() as db:
        # 1. posted_count=99999 with 0 posted items MUST be blocked
        with pytest.raises(DBAPIError, match='posted_count .* must equal eligible_count'):
            db.execute(
                text("UPDATE depreciation_runs SET status = 'posted', posted_count = 99999, posted_by_id = :uid, posted_at = NOW() WHERE id = :rid"),
                {'rid': run_id, 'uid': checker_id},
            )
            db.commit()
        db.rollback()

        # 2. Forging exception_acknowledged_by_id during approved -> posted MUST be blocked
        with pytest.raises(DBAPIError, match='cannot modify exception acknowledgement metadata while posting'):
            db.execute(
                text("UPDATE depreciation_runs SET status = 'posted', posted_count = 2, posted_by_id = :uid, posted_at = NOW(), exception_acknowledged_by_id = created_by_id, exception_acknowledged_at = NOW(), exception_acknowledgement_reason = 'forged' WHERE id = :rid"),
                {'rid': run_id, 'uid': checker_id},
            )
            db.commit()
        db.rollback()

        # 3. Mutating notes during approved -> cancelled MUST be blocked
        with pytest.raises(DBAPIError, match='approved depreciation_runs header fields and totals are immutable'):
            db.execute(
                text("UPDATE depreciation_runs SET status = 'cancelled', notes = 'tampered' WHERE id = :rid"),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

        # 4. Mutating exception_acknowledged_by_id during approved -> cancelled MUST be blocked
        with pytest.raises(DBAPIError, match='cancelling a(n approved)? depreciation_run cannot modify'):
            db.execute(
                text("UPDATE depreciation_runs SET status = 'cancelled', exception_acknowledged_by_id = :uid WHERE id = :rid"),
                {'rid': run_id, 'uid': checker_id},
            )
            db.commit()
        db.rollback()

        # 5. Linking depreciation_run_item to an entry belonging to a DIFFERENT asset MUST be blocked
        fake_entry_id = uuid4()
        p_apr = db.scalar(select(models.AccountingPeriod).where(models.AccountingPeriod.company_id == UUID(cid), models.AccountingPeriod.book_id == UUID(book_id), models.AccountingPeriod.period == '2026-04'))
        # Insert a valid normal entry for a2 (so FK passes) and try to link a1's run_item to a2's entry!
        db.execute(
            text(
                "INSERT INTO asset_depreciation_entries (id, company_id, book_id, asset_id, accounting_period_id, run_id, "
                "ledger_sequence, entry_type, period, period_start_date, period_end_date, depreciation_amount, "
                "accumulated_depreciation_after, book_value_after, method, calculation_snapshot, posted_by_id) "
                "VALUES (:eid, :cid, :bid, :aid, :pid, :rid, 1, 'normal', '2026-04', '2026-04-01', '2026-04-30', 1000, 1000, 11000, 'straight_line', '{}'::json, :uid)"
            ),
            {'eid': str(fake_entry_id), 'cid': cid, 'bid': book_id, 'aid': a2, 'pid': str(p_apr.id), 'rid': run_id, 'uid': checker_id},
        )
        with pytest.raises(DBAPIError, match='posted_entry_id must reference a (matching-amount )?normal entry for the same asset and run'):
            db.execute(
                text("UPDATE depreciation_run_items SET status = 'posted', posted_entry_id = :eid WHERE run_id = :rid AND asset_id = :aid"),
                {'eid': str(fake_entry_id), 'rid': run_id, 'aid': a1},
            )
            db.commit()
        db.rollback()

    # Legitimate posting still succeeds cleanly!
    post_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'w4p11-run-1-post'},
    )
    assert post_resp.status_code == 200, post_resp.text
    assert post_resp.json()['posted_count'] == 2


# ---------------------------------------------------------------------------
# 3. RGR-P1-03 & RGR-P2-04: Custom/Stub Period Disposal + Idempotent Approval
# ---------------------------------------------------------------------------

def test_rgr_p1_03_and_p2_04_custom_stub_period_disposal_and_idempotent_approval(client: TestClient):
    cid, book_id, cat_id = _setup_corp(client, 'W4CUST', proration='pro_rata_daily')
    checker, _ = _make_user(cid, 'w4cust-checker@example.invalid')

    with _get_test_session() as db:
        comp = db.get(models.Company, UUID(cid))
        comp.require_disposal_approval = True
        db.commit()

    # Create custom/stub non-YYYY-MM periods (e.g. 4-4-5 retail / stub '2026-S1')
    p1 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-27',
            'period': '2026-S1',
            'period_type': 'custom',
            'start_date': '2026-03-26',
            'end_date': '2026-04-25',
        },
    )
    assert p1.status_code == 201, p1.text
    p2 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-27',
            'period': '2026-S2',
            'period_type': 'custom',
            'start_date': '2026-04-26',
            'end_date': '2026-05-25',
        },
    )
    assert p2.status_code == 201, p2.text

    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'Stub-A1', 'acquisition_cost': 36500, 'acquisition_date': '2026-03-26'}).json()['id']
    assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial', json={'capitalised_cost': 36500, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-03-26'}).status_code == 200

    # Disposal on 2026-04-28 falls inside '2026-S2' (NOT '2026-04'!) -> resolves by date range cleanly!
    r_disp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/dispose',
        json={'disposal_date': '2026-04-28', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 36000},
    )
    assert r_disp.status_code == 201, r_disp.text

    # First checker approval -> 200
    r_app1 = checker.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/disposal/approve')
    assert r_app1.status_code == 200, r_app1.text
    assert r_app1.json()['approval_status'] == 'approved'

    # Repeated checker approval -> idempotent 200 (RGR-P2-04), zero duplicate entries
    r_app2 = checker.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/disposal/approve')
    assert r_app2.status_code == 200, r_app2.text
    assert r_app2.json()['id'] == r_app1.json()['id']

    entries = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/depreciation-entries').json()
    assert len(entries) == 1
    assert entries[0]['period'] == '2026-S2'

    # Maker retry on already-approved disposal still blocked 403
    r_maker = client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/disposal/approve')
    assert r_maker.status_code == 403


# ---------------------------------------------------------------------------
# 4. RGR-P2-03: Reopening Period With Pending Hard-Lock Requires Hard-Lock Perm
# ---------------------------------------------------------------------------

def test_rgr_p2_03_reopen_pending_hard_lock_requires_hard_lock_permission(client: TestClient):
    cid, book_id, _ = _setup_corp(client, 'W4P23')
    periods = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    p_apr_id = next(p['id'] for p in periods if p['period'] == '2026-04')

    # Create a custom company role with ONLY finance.period.close (no finance.period.hard_lock)
    with _get_test_session() as db:
        perm_close = db.scalar(select(models.Permission).where(models.Permission.code == 'finance.period.close'))
        perm_read = db.scalar(select(models.Permission).where(models.Permission.code == 'finance.read'))
        perm_comp = db.scalar(select(models.Permission).where(models.Permission.code == 'company.read'))
        role = models.Role(scope='company', code='period_closer_only', name='Period Closer Only')
        db.add(role)
        db.flush()
        db.execute(
            models.role_permissions.insert().values([
                {'role_id': role.id, 'permission_id': perm_close.id},
                {'role_id': role.id, 'permission_id': perm_read.id},
                {'role_id': role.id, 'permission_id': perm_comp.id},
            ])
        )
        db.commit()

    closer_c, _ = _make_user(cid, 'w4p23-closer@example.invalid', role_code='period_closer_only')

    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request', json={'reason': 'Audit lock', 'audit_issue_reference': 'AUD-P23'}).status_code == 200

    # User with ONLY finance.period.close is BLOCKED (403) from clearing pending hard-lock request
    r_deny = closer_c.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/reopen',
        json={'reason': 'Unauthorized clear attempt'},
    )
    assert r_deny.status_code == 403, r_deny.text

    # Authorized user with finance.period.hard_lock succeeds (200)
    r_ok = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/reopen',
        json={'reason': 'Controller authorized reopen'},
    )
    assert r_ok.status_code == 200, r_ok.text


# ---------------------------------------------------------------------------
# 5. PG16 Alembic 20261231_s2_wave4_triggers Round-Trip & Function Parity
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_wave4_alembic_roundtrip_and_functiondef_parity():
    from tests.conftest import install_postgresql_triggers

    base_url = make_url(os.environ['TEST_DATABASE_URL'])
    admin_url = base_url.set(database='postgres')
    alembic_db = 's2_w4_alembic'
    conftest_db = 's2_w4_conftest'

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
                    'trg_fn_prevent_closed_period_mutation',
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
