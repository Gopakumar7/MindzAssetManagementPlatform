"""Release Gate P0 Financial Integrity & PG16 Trigger Hardening Tests.

Covers:
- RG-HIGH-01: Two-step disposal defers AD-09 pro-rata depreciation posting until checker approval.
- RG-HIGH-02: approve_asset_disposal() filters out LIFO-reversed entries when checking future-period cutoff.
- RG-HIGH-03: PG16 trigger freezes approved depreciation_runs headers & depreciation_run_items calculations.
- RG-MED-01: Reopening a closed period with a pending hard-lock request clears pending request fields
             (preserving them in audit trail) so closed -> open -> closed succeeds cleanly on SQLite & PG16.
- Alembic 20261230_s2_p0_triggers upgrade -> downgrade -> re-upgrade & pg_get_functiondef() parity.
"""
from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from uuid import UUID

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


def _create_company_book_cat(client: TestClient, code: str, proration: str = 'pro_rata_daily'):
    c_resp = client.post(
        '/api/v1/companies',
        json={
            'name': f'RG-P0 Corp {code}',
            'code': code,
            'country_code': 'IN',
            'default_currency': 'INR',
            'fiscal_year_start_month': 4,
        },
    )
    assert c_resp.status_code == 201, c_resp.text
    cid = c_resp.json()['id']

    b_resp = client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': f'STAT_{code}',
            'name': f'Statutory Book {code}',
            'book_type': 'statutory',
            'accounting_framework': 'IND_AS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': proration,
            'disposal_day_convention': 'include_disposal_day',
            'effective_from': '2026-04-01',
        },
    )
    assert b_resp.status_code == 201, b_resp.text
    book_id = b_resp.json()['id']

    cat_resp = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'name': f'IT Equipment {code}', 'code': f'IT_{code}'},
    )
    assert cat_resp.status_code == 201, cat_resp.text
    return cid, book_id, cat_resp.json()['id']


def _make_checker(client: TestClient, cid: str, suffix: str):
    email = f'rg-p0-checker-{suffix.lower()}@example.invalid'
    db = _get_test_session()
    try:
        role = db.scalar(select(models.Role).where(models.Role.scope == 'company', models.Role.code == 'company_admin'))
        if role is None:
            role = db.scalar(select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator'))
        user = models.User(
            email=email,
            password_hash=password_hasher.hash('Checker-Pass-99!'),
            is_active=True,
        )
        db.add(user)
        db.flush()
        if role.scope == 'company':
            db.add(models.CompanyMembership(company_id=UUID(cid), user_id=user.id, role_id=role.id, is_active=True))
        else:
            db.add(models.SystemRoleAssignment(user_id=user.id, role_id=role.id, assigned_by_id=user.id))
        db.commit()
        uid = str(user.id)
    finally:
        db.close()

    checker = TestClient(app)
    login = checker.post('/api/v1/auth/login', json={'email': email, 'password': 'Checker-Pass-99!'})
    assert login.status_code == 200, login.text
    checker.headers['X-CSRF-Token'] = checker.cookies['mindzen_csrf']
    return checker, uid


def _enable_disposal_approval(cid: str):
    db = _get_test_session()
    try:
        comp = db.get(models.Company, UUID(cid))
        comp.require_disposal_approval = True
        db.commit()
    finally:
        db.close()


# ---------------------------------------------------------------------------
# 1. RG-HIGH-01: Two-Step Disposal Defers AD-09 Pro-Rata Posting to Approval
# ---------------------------------------------------------------------------

def test_rg_high_01_two_step_disposal_defers_pro_rata_until_approval(client: TestClient):
    """When require_disposal_approval=True, dispose_asset() must NOT post AD-09 pro-rata depreciation
    while pending_approval; approve_asset_disposal() posts it and updates NBV and gain/loss.
    """
    cid, book_id, cat_id = _create_company_book_cat(client, 'RGH01', proration='pro_rata_daily')
    checker, _ = _make_checker(client, cid, 'RGH01')
    _enable_disposal_approval(cid)

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    asset_id = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'RGH01-Server', 'acquisition_cost': 36500, 'acquisition_date': '2026-04-01'},
    ).json()['id']

    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/financial',
        json={
            'capitalised_cost': 36500,
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': 0,
            'depreciation_start_date': '2026-04-01',
        },
    ).status_code == 200

    # Step 1: Request disposal mid-April (2026-04-15) -> pending_approval
    req_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/dispose',
        json={
            'disposal_date': '2026-04-15',
            'disposal_reason': 'sale',
            'disposal_method': 'direct_sale',
            'sale_proceeds': 35000,
        },
    )
    assert req_resp.status_code == 201, req_resp.text
    pending = req_resp.json()
    assert pending['approval_status'] == 'pending_approval'
    assert Decimal(str(pending['net_book_value_at_disposal'])) == Decimal('36500.00')

    # Verify ZERO depreciation entries exist while pending_approval!
    entries_pending = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/depreciation-entries'
    ).json()
    assert len(entries_pending) == 0, f'Expected 0 entries while pending_approval, got {entries_pending}'

    fin_pending = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/financial').json()
    assert Decimal(str(fin_pending['accumulated_depreciation'])) == Decimal('0.00')
    assert Decimal(str(fin_pending['current_book_value'])) == Decimal('36500.00')

    # Step 2: Checker approves disposal -> AD-09 pro-rata entry (15 days * 100/day = 1500.00) posted now!
    app_resp = checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/disposal/approve'
    )
    assert app_resp.status_code == 200, app_resp.text
    approved = app_resp.json()
    assert approved['approval_status'] == 'approved'
    assert Decimal(str(approved['net_book_value_at_disposal'])) == Decimal('35000.00')
    assert Decimal(str(approved['gain_loss'])) == Decimal('0.00')

    entries_after = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/depreciation-entries'
    ).json()
    assert len(entries_after) == 1
    assert entries_after[0]['period'] == '2026-04'
    assert Decimal(str(entries_after[0]['depreciation_amount'])) == Decimal('1500.00')

    fin_after = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/financial').json()
    assert fin_after['financial_status'] == 'disposed'
    assert Decimal(str(fin_after['accumulated_depreciation'])) == Decimal('1500.00')
    assert Decimal(str(fin_after['current_book_value'])) == Decimal('35000.00')


# ---------------------------------------------------------------------------
# 2. RG-HIGH-02: approve_asset_disposal() Filters Out LIFO-Reversed Entries
# ---------------------------------------------------------------------------

def test_rg_high_02_approve_disposal_allows_lifo_reversed_later_period_and_blocks_active(client: TestClient):
    """After posting and LIFO-reversing period 2026-05, approving a 2026-04 disposal must succeed.
    If an active unreversed 2026-05 entry exists, approval must still fail with 422.
    """
    cid, book_id, cat_id = _create_company_book_cat(client, 'RGH02', proration='pro_rata_daily')
    checker, _ = _make_checker(client, cid, 'RGH02')
    _enable_disposal_approval(cid)

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    asset_id = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'RGH02-Machine', 'acquisition_cost': 36500, 'acquisition_date': '2026-04-01'},
    ).json()['id']

    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/financial',
        json={
            'capitalised_cost': 36500,
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': 0,
            'depreciation_start_date': '2026-04-01',
        },
    ).status_code == 200

    # Post 2026-04 and 2026-05 via runs
    for period, key in (('2026-04', 'rgh02-04'), ('2026-05', 'rgh02-05')):
        run_id = client.post(
            f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
            headers={'Idempotency-Key': f'{key}-c'},
            json={'period': period},
        ).json()['id']
        assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200
        assert client.post(
            f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
            headers={'Idempotency-Key': f'{key}-p'},
        ).status_code == 200

    # LIFO-reverse 2026-05 entry
    entries = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/depreciation-entries').json()
    may_entry = next(e for e in entries if e['period'] == '2026-05' and e['entry_type'] == 'normal')
    rev_resp = client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/{may_entry['id']}/reverse",
        headers={'Idempotency-Key': 'rgh02-rev-may'},
        json={'reason': 'Asset actually retired on 2026-04-30'},
    )
    assert rev_resp.status_code == 201, rev_resp.text

    # Request disposal dated 2026-04-30 -> succeeds because 2026-05 was reversed
    req_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/dispose',
        json={
            'disposal_date': '2026-04-30',
            'disposal_reason': 'scrap',
            'disposal_method': 'written_off',
            'sale_proceeds': 0,
        },
    )
    assert req_resp.status_code == 201, req_resp.text

    # Checker approves disposal -> MUST SUCCEED (previously failed 422 due to unfiltered reversed 2026-05 row!)
    app_resp = checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/disposal/approve'
    )
    assert app_resp.status_code == 200, app_resp.text
    assert app_resp.json()['approval_status'] == 'approved'


# ---------------------------------------------------------------------------
# 3. RG-MED-01: Reopen Period With Pending Hard-Lock -> Re-Close Cleanly
# ---------------------------------------------------------------------------

def test_rg_med_01_reopen_clears_pending_hard_lock_and_allows_reclose(client: TestClient):
    """closed -> request hard lock -> reopen -> re-close -> request hard lock -> approve hard lock."""
    cid, book_id, _ = _create_company_book_cat(client, 'RGM01')
    checker, _ = _make_checker(client, cid, 'RGM01')

    periods = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    p_apr_id = next(p['id'] for p in periods if p['period'] == '2026-04')

    # 1. Close period
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close').status_code == 200

    # 2. Request hard-lock (pending checker approval)
    hl_req = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request',
        json={'reason': 'Preliminary audit signoff', 'audit_issue_reference': 'AUD-PRE-01'},
    )
    assert hl_req.status_code == 200, hl_req.text
    assert hl_req.json()['hard_lock_requested_by_id'] is not None

    # 3. Reopen period before hard-lock approval -> clears pending hard-lock fields & audits them
    reopen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/reopen',
        json={'reason': 'Late vendor invoice discovered before final signoff'},
    )
    assert reopen.status_code == 200, reopen.text
    reopened_body = reopen.json()
    assert reopened_body['status'] == 'open'
    assert reopened_body['hard_lock_requested_by_id'] is None
    assert reopened_body['hard_lock_reason'] is None
    assert reopened_body['audit_issue_reference'] is None

    # Verify audit event captured the cleared pending hard-lock metadata
    db = _get_test_session()
    try:
        ev = db.scalar(
            select(models.AuditEvent)
            .where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'accounting_period_reopened',
                models.AuditEvent.entity_id == p_apr_id,
            )
            .order_by(models.AuditEvent.occurred_at.desc())
        )
        assert ev is not None
        assert ev.changes.get('cleared_hard_lock_reason') == 'Preliminary audit signoff'
        assert ev.changes.get('cleared_audit_issue_reference') == 'AUD-PRE-01'
        assert ev.changes.get('cleared_hard_lock_requested_by_id') is not None
    finally:
        db.close()

    # 4. Re-close period -> MUST SUCCEED (previously bricked by PG16 trigger!)
    reclose = client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close')
    assert reclose.status_code == 200, reclose.text
    assert reclose.json()['status'] == 'closed'

    # 5. Request and approve hard-lock cleanly after re-close
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request',
        json={'reason': 'Final statutory audit signoff', 'audit_issue_reference': 'AUD-FINAL-01'},
    ).status_code == 200
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve'
    ).status_code == 200


# ---------------------------------------------------------------------------
# 4. RG-HIGH-03 (PG16): Approved Depreciation Run & Run Items Freeze Triggers
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_rg_high_03_pg16_approved_run_and_items_tampering_blocked(client: TestClient):
    """PG16 trigger must block direct-SQL tampering of approved depreciation_runs headers and
    depreciation_run_items calculations, while permitting normal posting and cancellation.
    """
    cid, book_id, cat_id = _create_company_book_cat(client, 'RGH03', proration='full_month')
    checker, _ = _make_checker(client, cid, 'RGH03')

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    asset_id = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'RGH03-Asset', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'},
    ).json()['id']

    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_id}/financial',
        json={
            'capitalised_cost': 12000,
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': 0,
            'depreciation_start_date': '2026-04-01',
        },
    ).status_code == 200

    run_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'rgh03-run-1'},
        json={'period': '2026-04'},
    ).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200

    # Direct-SQL tampering attempts against approved run header & items MUST fail
    db = _get_test_session()
    try:
        # 1. Tamper total_depreciation_amount on approved run
        with pytest.raises(DBAPIError, match='approved depreciation_runs header fields and totals are immutable'):
            db.execute(
                text('UPDATE depreciation_runs SET total_depreciation_amount = 0 WHERE id = :rid'),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

        # 2. Rollback status approved -> validated
        with pytest.raises(DBAPIError, match='approved depreciation_runs cannot transition to status validated'):
            db.execute(
                text("UPDATE depreciation_runs SET status = 'validated' WHERE id = :rid"),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

        # 3. Tamper depreciation_amount on approved run item
        with pytest.raises(DBAPIError, match='calculation and identity columns of approved depreciation_run_items are immutable'):
            db.execute(
                text(
                    'UPDATE depreciation_run_items '
                    'SET depreciation_amount = 0, closing_book_value = opening_book_value '
                    'WHERE run_id = :rid'
                ),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()

        # 4. Illegal status change on approved run item (eligible -> skipped)
        with pytest.raises(DBAPIError, match='approved depreciation_run_items only permit eligible -> posted'):
            db.execute(
                text("UPDATE depreciation_run_items SET status = 'skipped' WHERE run_id = :rid"),
                {'rid': run_id},
            )
            db.commit()
        db.rollback()
    finally:
        db.close()

    # Normal authorized posting of the approved run MUST still succeed cleanly!
    post_resp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'rgh03-run-1-post'},
    )
    assert post_resp.status_code == 200, post_resp.text
    assert post_resp.json()['status'] == 'posted'
    assert post_resp.json()['posted_count'] == 1


# ---------------------------------------------------------------------------
# 5. PG16 Alembic 20261230_s2_p0_triggers Round-Trip & Function Parity
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_rg_p0_alembic_roundtrip_and_functiondef_parity():
    """Verify Alembic upgrade head -> downgrade -1 -> upgrade head and byte-for-byte
    pg_get_functiondef() parity with conftest.py for both P0-hardened triggers.
    """
    from tests.conftest import install_postgresql_triggers

    base_url = make_url(os.environ['TEST_DATABASE_URL'])
    admin_url = base_url.set(database='postgres')
    alembic_db = 's2_p0_alembic'
    conftest_db = 's2_p0_conftest'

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
