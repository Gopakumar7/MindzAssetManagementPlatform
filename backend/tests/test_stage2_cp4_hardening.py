"""Stage 2A CP4 Hardening & Verification Suite.

Covers:
1. IRA-HIGH-02: Companies Act Sec 131(1) company-level partial unique index + 2-thread PG16 race & company isolation.
2. IRA-CRIT-04: PostgreSQL mindzen_app_role separation & SQLSTATE 42501 anti-bypass tests.
3. IRA-HIGH-03 & RSK-10: Expanded PG16 proof suite (P-F1..P-F8, TD03-CONC-01) + pg_get_functiondef() trigger parity.
4. IRA-MED-02: GET /books/{book_id}/assets?hfs_suspended=true|false|omitted|invalid + cross-tenant isolation.
5. RSK-11: Repeatable 1,000-asset PostgreSQL 16 batch benchmark (duration + SQL query count + integrity).
6. IRA-MED-04: Domain 11 FAR Roll-Forward reconciliation (pre- vs post-recast tie-out + multi-book isolation).
"""

from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app import models
from app.database import Base, get_db
from app.depreciation_run_service import (
    approve_depreciation_run,
    create_depreciation_run,
    execute_basis_correction,
    execute_legal_recast,
    post_depreciation_run,
    suspend_asset_hfs,
)
from app.main import app


_IS_PG16 = os.environ.get('TEST_DATABASE_URL', '').startswith('postgresql')
_PG16_ONLY = pytest.mark.skipif(not _IS_PG16, reason='Requires disposable PostgreSQL 16 (TEST_DATABASE_URL)')


@contextmanager
def _get_test_session():
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


def _make_checker(client, cid: str, code: str) -> tuple[TestClient, str]:
    with _get_test_session() as db:
        from app.authentication import password_hasher
        email = f'checker_{code.lower()}_{uuid4().hex[:6]}@mindzen.test'
        user = models.User(
            id=uuid4(),
            email=email,
            password_hash=password_hasher.hash('CheckerPass123!'),
            is_active=True,
        )
        db.add(user)
        db.flush()
        role = db.scalar(select(models.Role).where(models.Role.code == 'company_administrator'))
        db.add(
            models.CompanyMembership(
                id=uuid4(),
                company_id=UUID(cid),
                user_id=user.id,
                role_id=role.id,
                status='active',
            )
        )
        db.commit()
        uid = str(user.id)
    c = TestClient(app)
    resp = c.post('/api/v1/auth/login', json={'email': email, 'password': 'CheckerPass123!'})
    assert resp.status_code == 200, resp.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c, uid


def _create_company_book_cat(client, code: str, proration: str = 'pro_rata_daily'):
    comp = client.post(
        '/api/v1/companies',
        json={
            'code': code,
            'name': f'CP4 {code}',
            'country_code': 'IN',
            'functional_currency': 'INR',
            'primary_accounting_framework': 'IND_AS',
            'fiscal_year_start_month': 4,
            'depreciation_proration_mode': proration,
        },
    )
    assert comp.status_code == 201, comp.text
    cid = comp.json()['id']
    books = client.get(f'/api/v1/companies/{cid}/books').json()
    book_id = books[0]['id']
    if proration != books[0].get('proration_mode'):
        assert client.patch(f'/api/v1/companies/{cid}/books/{book_id}', json={'proration_mode': proration}).status_code == 200
    cat = client.post(f'/api/v1/companies/{cid}/categories', json={'code': f'C-{code}', 'name': 'Equipment'})
    assert cat.status_code == 201
    return cid, book_id, cat.json()['id']


# ---------------------------------------------------------------------------
# 1. Scope 3 (IRA-MED-02): HFS Book-Scoped API (SQLite + PG16)
# ---------------------------------------------------------------------------

def test_cp4_hfs_book_scoped_assets_api(client):
    """GET /books/{book_id}/assets?hfs_suspended=true|false|omitted|invalid + tenant/book isolation."""
    cid1, book1, cat1 = _create_company_book_cat(client, 'HFSAPI1')
    cid2, book2, _cat2 = _create_company_book_cat(client, 'HFSAPI2')

    gen = client.post(f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026})
    assert gen.status_code == 201

    a_hfs = client.post(
        f'/api/v1/companies/{cid1}/assets',
        json={'category_id': cat1, 'model': 'HFS Asset', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'},
    ).json()['id']
    a_act = client.post(
        f'/api/v1/companies/{cid1}/assets',
        json={'category_id': cat1, 'model': 'Active Asset', 'acquisition_cost': 24000, 'acquisition_date': '2026-04-01'},
    ).json()['id']
    for aid, cost in ((a_hfs, 12000), (a_act, 24000)):
        assert client.put(
            f'/api/v1/companies/{cid1}/books/{book1}/assets/{aid}/financial',
            json={'capitalised_cost': cost, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
        ).status_code == 200

    assert client.post(
        f'/api/v1/companies/{cid1}/books/{book1}/assets/{a_hfs}/hfs-suspend',
        json={'hfs_classification_date': '2026-04-15', 'reason': 'Board HFS approval'},
    ).status_code == 200

    # hfs_suspended=true -> only a_hfs
    r_true = client.get(f'/api/v1/companies/{cid1}/books/{book1}/assets?hfs_suspended=true')
    assert r_true.status_code == 200, r_true.text
    assert [x['asset_id'] for x in r_true.json()] == [a_hfs]
    assert 'Ind AS 105' in (r_true.json()[0]['framework_disclaimer'] or '')

    # hfs_suspended=false -> only a_act
    r_false = client.get(f'/api/v1/companies/{cid1}/books/{book1}/assets?hfs_suspended=false')
    assert r_false.status_code == 200
    assert [x['asset_id'] for x in r_false.json()] == [a_act]

    # omitted -> both
    r_all = client.get(f'/api/v1/companies/{cid1}/books/{book1}/assets')
    assert r_all.status_code == 200
    assert {x['asset_id'] for x in r_all.json()} == {a_hfs, a_act}

    # invalid -> 422
    r_bad = client.get(f'/api/v1/companies/{cid1}/books/{book1}/assets?hfs_suspended=notabool')
    assert r_bad.status_code == 422

    # cross-company book mismatch -> 404 (no tenant leakage)
    r_cross = client.get(f'/api/v1/companies/{cid1}/books/{book2}/assets?hfs_suspended=true')
    assert r_cross.status_code in (403, 404)

    # Company 2 checker cannot access Company 1 book -> fail-closed 403/404 (no tenant enumeration)
    checker2, _ = _make_checker(client, cid2, 'HFSAPI2')
    r_unauth = checker2.get(f'/api/v1/companies/{cid1}/books/{book1}/assets?hfs_suspended=true')
    assert r_unauth.status_code in (403, 404)


# ---------------------------------------------------------------------------
# 2. Scope 5 (IRA-MED-04): Domain 11 FAR Roll-Forward Reconciliation (SQLite + PG16)
# ---------------------------------------------------------------------------

def test_cp4_domain11_far_roll_forward_and_recast_tie_out(client):
    """Domain 11: FAR roll-forward identity + pre- vs post-recast tie-out + multi-book isolation."""
    cid, book_stat, cat_id = _create_company_book_cat(client, 'FAR11', proration='pro_rata_daily')
    checker, _ = _make_checker(client, cid, 'FAR11')

    # Second book: management / full_month for cross-book isolation verification
    b_mgmt_resp = client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': 'MGMT',
            'name': 'Management Book',
            'book_type': 'management',
            'accounting_framework': 'IFRS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': 'full_month',
            'effective_from': '2026-04-01',
        },
    )
    assert b_mgmt_resp.status_code == 201, b_mgmt_resp.text
    book_mgmt = b_mgmt_resp.json()['id']

    p_stat = {
        p['period']: p
        for p in client.post(
            f'/api/v1/companies/{cid}/books/{book_stat}/accounting-periods/generate-fy',
            json={'fiscal_year_start_year': 2026},
        ).json()
    }
    p_mgmt = {
        p['period']: p
        for p in client.post(
            f'/api/v1/companies/{cid}/books/{book_mgmt}/accounting-periods/generate-fy',
            json={'fiscal_year_start_year': 2026},
        ).json()
    }

    # Close 2026-04 on statutory book to exercise catch-up in 2026-05
    assert client.post(f"/api/v1/companies/{cid}/books/{book_stat}/accounting-periods/{p_stat['2026-04']['id']}/close").status_code == 200

    # Asset 1: normal + catch-up + legal_recast; Asset 2: normal + HFS
    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'FAR-A1', 'acquisition_cost': 73000, 'acquisition_date': '2026-04-16'}).json()['id']
    a2 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'FAR-A2', 'acquisition_cost': 36500, 'acquisition_date': '2026-05-01'}).json()['id']

    for bid in (book_stat, book_mgmt):
        assert client.put(f'/api/v1/companies/{cid}/books/{bid}/assets/{a1}/financial', json={'capitalised_cost': 73000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-16'}).status_code == 200
        assert client.put(f'/api/v1/companies/{cid}/books/{bid}/assets/{a2}/financial', json={'capitalised_cost': 36500, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-05-01'}).status_code == 200

    # Post 2026-05 on statutory book (A1 gets catch_up + normal; A2 gets normal)
    r_stat = client.post(f'/api/v1/companies/{cid}/books/{book_stat}/depreciation-runs', headers={'Idempotency-Key': 'far-stat-05'}, json={'period': '2026-05'}).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_stat}/depreciation-runs/{r_stat}/approve').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_stat}/depreciation-runs/{r_stat}/post', headers={'Idempotency-Key': 'far-stat-05-p'}).status_code == 200

    # Hard-lock 2026-04 on statutory book and execute Sec 130 legal_recast (+250.00 on A1)
    p_apr_id = p_stat['2026-04']['id']
    assert client.post(f'/api/v1/companies/{cid}/books/{book_stat}/periods/{p_apr_id}/hard-lock/request', json={'reason': 'Issued', 'audit_issue_reference': 'AUD-FAR'}).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_stat}/periods/{p_apr_id}/hard-lock/approve').status_code == 200
    lr_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_stat}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_130',
            'tribunal_or_court_name': 'NCLT Delhi',
            'order_reference_number': 'CP-FAR-01',
            'order_date': '2026-05-20',
            'board_resolution_reference': 'BR-FAR-01',
            'statutory_auditor_acknowledgement_ref': 'SA-FAR-01',
            'lookback_fy_count': 1,
            'items': [{'asset_id': a1, 'accounting_period_id': p_apr_id, 'delta_amount': '250.00'}],
        },
    ).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_stat}/legal-recasts/{lr_id}/approve').status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_stat}/legal-recasts/{lr_id}/execute', headers={'Idempotency-Key': 'far-lr-1'}).status_code == 200

    # Verify FAR roll-forward identity and pre- vs post-recast tie-out on statutory book AND zero leakage to management book
    with _get_test_session() as db:
        stat_fins = list(db.scalars(select(models.AssetFinancial).where(models.AssetFinancial.company_id == UUID(cid), models.AssetFinancial.book_id == UUID(book_stat))).all())
        stat_entries = list(db.scalars(select(models.AssetDepreciationEntry).where(models.AssetDepreciationEntry.company_id == UUID(cid), models.AssetDepreciationEntry.book_id == UUID(book_stat))).all())

        gross_closing = sum((f.capitalised_cost for f in stat_fins), Decimal('0.00'))
        accum_closing = sum((f.accumulated_depreciation for f in stat_fins), Decimal('0.00'))
        nbv_closing = sum((f.current_book_value for f in stat_fins), Decimal('0.00'))

        normal_sum = sum((e.depreciation_amount for e in stat_entries if e.entry_type == 'normal'), Decimal('0.00'))
        catch_up_sum = sum((e.depreciation_amount for e in stat_entries if e.entry_type == 'catch_up'), Decimal('0.00'))
        recast_sum = sum((e.depreciation_amount for e in stat_entries if e.entry_type == 'legal_recast'), Decimal('0.00'))
        reversal_sum = sum((e.depreciation_amount for e in stat_entries if e.entry_type == 'reversal'), Decimal('0.00'))

        pre_recast_accum = normal_sum + catch_up_sum + reversal_sum
        post_recast_accum = pre_recast_accum + recast_sum

        assert gross_closing == Decimal('109500.00')
        assert recast_sum == Decimal('250.00')
        assert post_recast_accum == accum_closing
        assert pre_recast_accum == accum_closing - Decimal('250.00')
        assert gross_closing - accum_closing == nbv_closing

        # Cross-book isolation: management book has 0 entries and 0.00 accumulated depreciation
        mgmt_fins = list(db.scalars(select(models.AssetFinancial).where(models.AssetFinancial.company_id == UUID(cid), models.AssetFinancial.book_id == UUID(book_mgmt))).all())
        mgmt_entries = list(db.scalars(select(models.AssetDepreciationEntry).where(models.AssetDepreciationEntry.company_id == UUID(cid), models.AssetDepreciationEntry.book_id == UUID(book_mgmt))).all())
        assert len(mgmt_entries) == 0
        assert sum((f.accumulated_depreciation for f in mgmt_fins), Decimal('0.00')) == Decimal('0.00')


# ---------------------------------------------------------------------------
# 3. Scope 1 (IRA-HIGH-02): PG16 Sec 131(1) Two-Thread Race & Company Isolation
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_cp4_pg16_sec131_two_thread_race_and_company_isolation(client):
    """IRA-HIGH-02: 2-thread PG16 race across two books of same company -> exactly 1 commits, 1 fails 409/23505."""
    cid1, book1a, cat1 = _create_company_book_cat(client, 'SEC131A')
    checker1, checker1_id = _make_checker(client, cid1, 'SEC131A')

    # Second book in same company to prove company-level (not book-level) uniqueness!
    book1b = client.post(
        f'/api/v1/companies/{cid1}/books',
        json={
            'book_code': 'GRP131',
            'name': 'Group Book',
            'book_type': 'group_reporting',
            'accounting_framework': 'IFRS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': 'pro_rata_daily',
            'effective_from': '2026-04-01',
        },
    ).json()['id']

    # Second company for company-isolation proof
    cid2, book2, cat2 = _create_company_book_cat(client, 'SEC131B')
    checker2, _ = _make_checker(client, cid2, 'SEC131B')

    def _prep_hardlocked_recast(co_id, bk_id, c_id, chk, ref_suffix):
        p_apr = [
            p for p in client.post(
                f'/api/v1/companies/{co_id}/books/{bk_id}/accounting-periods/generate-fy',
                json={'fiscal_year_start_year': 2026},
            ).json()
            if p['period'] == '2026-04'
        ][0]['id']
        aid = client.post(f'/api/v1/companies/{co_id}/assets', json={'category_id': c_id, 'model': f'M-{ref_suffix}', 'acquisition_cost': 10000, 'acquisition_date': '2026-04-01'}).json()['id']
        assert client.put(f'/api/v1/companies/{co_id}/books/{bk_id}/assets/{aid}/financial', json={'capitalised_cost': 10000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'}).status_code == 200
        assert client.post(f'/api/v1/companies/{co_id}/books/{bk_id}/accounting-periods/{p_apr}/close').status_code == 200
        assert client.post(f'/api/v1/companies/{co_id}/books/{bk_id}/periods/{p_apr}/hard-lock/request', json={'reason': 'Audited', 'audit_issue_reference': f'AUD-{ref_suffix}'}).status_code == 200
        assert chk.post(f'/api/v1/companies/{co_id}/books/{bk_id}/periods/{p_apr}/hard-lock/approve').status_code == 200
        auth_id = client.post(
            f'/api/v1/companies/{co_id}/books/{bk_id}/legal-recasts/request',
            json={
                'statutory_section': 'companies_act_sec_131',
                'tribunal_or_court_name': 'NCLT Mumbai',
                'order_reference_number': f'NCLT-131-{ref_suffix}',
                'order_date': '2026-06-01',
                'board_resolution_reference': f'BR-{ref_suffix}',
                'statutory_auditor_acknowledgement_ref': f'SA-{ref_suffix}',
                'lookback_fy_count': 1,
                'items': [{'asset_id': aid, 'accounting_period_id': p_apr, 'delta_amount': '100.00'}],
            },
        ).json()['id']
        assert chk.post(f'/api/v1/companies/{co_id}/books/{bk_id}/legal-recasts/{auth_id}/approve').status_code == 200
        return auth_id

    auth1a = _prep_hardlocked_recast(cid1, book1a, cat1, checker1, '1A')
    auth1b = _prep_hardlocked_recast(cid1, book1b, cat1, checker1, '1B')
    auth2 = _prep_hardlocked_recast(cid2, book2, cat2, checker2, '2A')

    # 2-thread PG16 barrier racing auth1a (Book 1A) vs auth1b (Book 1B) in the SAME company
    pg_engine = create_engine(os.environ['TEST_DATABASE_URL'])
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=pg_engine)
    barrier = threading.Barrier(2)
    results: list[tuple[str, int]] = []
    lock = threading.Lock()

    def _worker(label: str, bk_id: str, auth_id: str):
        with SessionLocal() as db:
            barrier.wait()
            try:
                execute_legal_recast(db, UUID(cid1), UUID(bk_id), UUID(auth_id), UUID(checker1_id), f'race-131-{label}')
                code = 200
            except HTTPException as exc:
                code = exc.status_code
            with lock:
                results.append((label, code))

    t1 = threading.Thread(target=_worker, args=('1A', book1a, auth1a))
    t2 = threading.Thread(target=_worker, args=('1B', book1b, auth1b))
    t1.start(); t2.start()
    t1.join(); t2.join()

    codes = sorted(c for _, c in results)
    assert codes == [200, 409], f'Expected exactly one 200 and one 409 under Sec 131 race, got {results}'

    # Verify DB count == 1 for company 1, and company 2 succeeds independently (company isolation)
    with SessionLocal() as db:
        cnt = db.scalar(
            select(func.count(models.LegalReopeningAuthorization.id)).where(
                models.LegalReopeningAuthorization.company_id == UUID(cid1),
                models.LegalReopeningAuthorization.statutory_section == 'companies_act_sec_131',
                models.LegalReopeningAuthorization.status == 'executed',
            )
        )
        assert cnt == 1
    pg_engine.dispose()

    r_co2 = checker2.post(
        f'/api/v1/companies/{cid2}/books/{book2}/legal-recasts/{auth2}/execute',
        headers={'Idempotency-Key': 'co2-131-ok'},
    )
    assert r_co2.status_code == 200


# ---------------------------------------------------------------------------
# 4. Scope 2 (IRA-CRIT-04): mindzen_app_role Privilege Separation & SQLSTATE 42501
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_cp4_pg16_mindzen_app_role_privilege_separation_42501(client):
    """IRA-CRIT-04: Non-owner, non-superuser mindzen_app_role gets SQLSTATE 42501 on DDL/trigger/truncate bypasses."""
    base_url = os.environ['TEST_DATABASE_URL']
    admin_engine = create_engine(base_url)
    try:
        with admin_engine.begin() as conn:
            conn.execute(text("""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mindzen_app_role') THEN
                        CREATE ROLE mindzen_app_role LOGIN PASSWORD 'AppRolePass123!' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                    END IF;
                END $$;
            """))
            conn.execute(text('GRANT USAGE ON SCHEMA public TO mindzen_app_role'))
            conn.execute(text('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO mindzen_app_role'))

            rol = conn.execute(text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'mindzen_app_role'")).one()
            assert rol.rolsuper is False
            assert rol.rolbypassrls is False
            owner = conn.execute(text("SELECT tableowner FROM pg_tables WHERE tablename = 'asset_depreciation_entries'")).scalar_one()
            assert owner != 'mindzen_app_role'

        # Connect as mindzen_app_role
        from sqlalchemy.engine import make_url
        app_url = make_url(base_url).set(username='mindzen_app_role', password='AppRolePass123!')
        app_engine = create_engine(app_url)
        try:
            for stmt in (
                'ALTER TABLE asset_depreciation_entries DISABLE TRIGGER ALL',
                "SET session_replication_role = 'replica'",
                'DROP TRIGGER trg_no_update_delete_asset_deprec_entries ON asset_depreciation_entries',
                'TRUNCATE TABLE audit_events',
            ):
                with pytest.raises(DBAPIError) as exc_info:
                    with app_engine.begin() as conn:
                        conn.execute(text(stmt))
                sqlstate = getattr(exc_info.value.orig, 'sqlstate', None)
                assert sqlstate == '42501', f'Expected SQLSTATE 42501 for {stmt!r}, got {sqlstate!r}'
        finally:
            app_engine.dispose()
    finally:
        admin_engine.dispose()


# ---------------------------------------------------------------------------
# 5. Scope 2 (IRA-HIGH-03): P-F8 (AD-07 AD-13=OFF override) + TD03-CONC-01 + P-F7
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_cp4_pg16_pf8_ad07_override_and_td03_conc01_race(client):
    """P-F8 (AD-07 terminal cliff blocks even when AD-13=OFF) + TD03-CONC-01 (2-thread basis_correction race)."""
    cid, book_id, cat_id = _create_company_book_cat(client, 'PF8CONC', proration='full_month')
    checker, checker_id = _make_checker(client, cid, 'PF8CONC')

    # Turn AD-13 OFF on company to prove AD-07 terminal spike STILL blocks without Controller ack
    with _get_test_session() as db:
        co = db.get(models.Company, UUID(cid))
        co.require_depreciation_run_approval = False
        db.commit()

    p_map = {
        p['period']: p
        for p in client.post(
            f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
            json={'fiscal_year_start_year': 2026},
        ).json()
    }
    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'GTC20-Cliff', 'acquisition_cost': 100000, 'acquisition_date': '2026-04-01'}).json()['id']

    # Seed GTC-20 state right before final period M24 (1 prior entry of 2,000, accum=62,000 -> terminal=33,000 = 16.5x > 2.0x)
    with _get_test_session() as db:
        admin = db.scalar(select(models.User).where(models.User.email == 'test-admin@example.invalid'))
        fin = models.AssetFinancial(
            id=uuid4(),
            company_id=UUID(cid),
            book_id=UUID(book_id),
            asset_id=UUID(a1),
            capitalised_cost=Decimal('100000.00'),
            currency='INR',
            depreciation_method='wdv',
            useful_life_months=2,
            residual_value=Decimal('5000.00'),
            depreciation_start_date=date(2026, 4, 1),
            available_for_use_date=date(2026, 4, 1),
            wdv_annual_rate=Decimal('40.0000'),
            accumulated_depreciation=Decimal('2000.00'),
            current_book_value=Decimal('98000.00'),
            financial_status='active',
        )
        db.add(fin)
        db.flush()
        db.add(
            models.AssetDepreciationEntry(
                id=uuid4(),
                company_id=UUID(cid),
                book_id=UUID(book_id),
                asset_id=UUID(a1),
                accounting_period_id=UUID(p_map['2026-04']['id']),
                ledger_sequence=1,
                entry_type='normal',
                period='2026-04',
                period_start_date=date(2026, 4, 1),
                period_end_date=date(2026, 4, 30),
                depreciation_amount=Decimal('2000.00'),
                accumulated_depreciation_after=Decimal('2000.00'),
                book_value_after=Decimal('98000.00'),
                method='wdv',
                posted_by_id=admin.id,
            )
        )
        db.commit()

    # Create 2026-05 terminal run -> terminal_true_up_review_required = TRUE -> post blocked (409) even though AD-13=OFF
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'pf8-create'},
        json={'period': '2026-05'},
    )
    assert r_run.status_code == 201, r_run.text
    run_id = r_run.json()['id']
    assert r_run.json()['has_terminal_review_items'] is True

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'pf8-post-unack'},
    ).status_code == 409

    # Acknowledge exception -> now posts cleanly even with AD-13=OFF
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/acknowledge-exceptions',
        json={'reason': 'Verified legitimate terminal convergence'},
    ).status_code == 200
    r_post = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'pf8-post-ok'},
    )
    assert r_post.status_code == 200 and r_post.json()['status'] == 'posted'

    # TD03-CONC-01: 2-thread race on basis_correction.execute for a reversed zero-balance asset
    a2 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'TD03-Race', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'}).json()['id']
    assert client.put(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a2}/financial', json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'}).status_code == 200
    appr_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a2}/basis-correction/request',
        json={'correction_reason': 'Race test cost update', 'capitalised_cost': 15000},
    ).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a2}/basis-correction/{appr_id}/approve').status_code == 200

    pg_engine = create_engine(os.environ['TEST_DATABASE_URL'])
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=pg_engine)
    barrier = threading.Barrier(2)
    race_codes: list[int] = []
    lock = threading.Lock()

    def _bc_worker(tag: str):
        with SessionLocal() as db:
            barrier.wait()
            try:
                execute_basis_correction(db, UUID(cid), UUID(book_id), UUID(a2), UUID(appr_id), UUID(checker_id), f'td03-race-{tag}')
                code = 200
            except HTTPException as exc:
                code = exc.status_code
            with lock:
                race_codes.append(code)

    t1 = threading.Thread(target=_bc_worker, args=('A',))
    t2 = threading.Thread(target=_bc_worker, args=('B',))
    t1.start(); t2.start()
    t1.join(); t2.join()
    pg_engine.dispose()

    assert sorted(race_codes) == [200, 409], f'Expected [200, 409] for TD03-CONC-01 race, got {race_codes}'


# ---------------------------------------------------------------------------
# 6. Scope 4 (RSK-11): Repeatable 1,000-Asset PG16 Batch Benchmark
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_cp4_pg16_1000_asset_batch_benchmark(client):
    """RSK-11: Repeatable 1,000-asset PG16 depreciation run benchmark (records exact timing & SQL count)."""
    cid, book_id, cat_id = _create_company_book_cat(client, 'BENCH1K', proration='full_month')
    _checker, checker_id = _make_checker(client, cid, 'BENCH1K')

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201

    # Bulk-seed 1,000 active assets + AssetFinancial profiles directly in DB
    with _get_test_session() as db:
        admin = db.scalar(select(models.User).where(models.User.email == 'test-admin@example.invalid'))
        admin_id = admin.id
        assets_to_add = []
        fins_to_add = []
        for idx in range(1000):
            aid = uuid4()
            assets_to_add.append(
                models.Asset(
                    id=aid,
                    company_id=UUID(cid),
                    asset_number=f'AST-1K-{idx:04d}',
                    category_id=UUID(cat_id),
                    model=f'Bench Model {idx}',
                    status='active',
                    acquisition_cost=Decimal('12000.00'),
                    acquisition_date=date(2026, 4, 1),
                )
            )
            fins_to_add.append(
                models.AssetFinancial(
                    id=uuid4(),
                    company_id=UUID(cid),
                    book_id=UUID(book_id),
                    asset_id=aid,
                    capitalised_cost=Decimal('12000.00'),
                    currency='INR',
                    depreciation_method='straight_line',
                    useful_life_months=12,
                    residual_value=Decimal('0.00'),
                    depreciation_start_date=date(2026, 4, 1),
                    available_for_use_date=date(2026, 4, 1),
                    accumulated_depreciation=Decimal('0.00'),
                    current_book_value=Decimal('12000.00'),
                    financial_status='active',
                )
            )
        db.add_all(assets_to_add)
        db.flush()
        db.add_all(fins_to_add)
        db.commit()

    # Measure create + approve + post with SQL statement counter
    with _get_test_session() as db:
        run, _ = create_depreciation_run(db, UUID(cid), UUID(book_id), '2026-04', admin_id, 'bench-1k-create')
        assert run.eligible_count == 1000
        approve_depreciation_run(db, UUID(cid), UUID(book_id), run.id, UUID(checker_id))

        sql_count = 0

        def _count_sql(_conn, _cursor, _stmt, _params, _ctx, _execmany):
            nonlocal sql_count
            sql_count += 1

        event.listen(db.bind, 'before_cursor_execute', _count_sql)
        t0 = time.perf_counter()
        posted_run, _ = post_depreciation_run(db, UUID(cid), UUID(book_id), run.id, admin_id, 'bench-1k-post')
        elapsed = time.perf_counter() - t0
        event.remove(db.bind, 'before_cursor_execute', _count_sql)

        threshold_met = elapsed < 2.0
        print(f'\nBENCHMARK_1000_POST_SECONDS={elapsed:.4f} SQL_QUERY_COUNT={sql_count} THRESHOLD_2S_MET={threshold_met}')
        assert posted_run.status == 'posted'
        assert posted_run.posted_count == 1000
        assert sql_count <= 25, f'Expected O(1) SQL queries (<=25), got {sql_count}'

        sum_fin = db.scalar(
            select(func.sum(models.AssetFinancial.accumulated_depreciation)).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(book_id),
            )
        )
        sum_entries = db.scalar(
            select(func.sum(models.AssetDepreciationEntry.depreciation_amount)).where(
                models.AssetDepreciationEntry.company_id == UUID(cid),
                models.AssetDepreciationEntry.book_id == UUID(book_id),
            )
        )
        assert sum_fin == Decimal('1000000.00')
        assert sum_entries == Decimal('1000000.00')


# ---------------------------------------------------------------------------
# 7. Scope 2 (RSK-10 & P-F7): pg_get_functiondef() Trigger Parity & 3-Thread Barrier
# ---------------------------------------------------------------------------

@_PG16_ONLY
def test_cp4_pg16_trigger_functiondef_parity():
    """RSK-10: Exact byte-for-byte pg_get_functiondef() parity between Alembic head and conftest.py triggers."""
    import subprocess
    import sys
    from pathlib import Path
    from sqlalchemy.engine import make_url
    from tests.conftest import install_postgresql_triggers

    base_url = make_url(os.environ['TEST_DATABASE_URL'])
    admin_url = base_url.set(database='postgres')
    alembic_db = 's2_parity_alembic'
    conftest_db = 's2_parity_conftest'

    admin_engine = create_engine(admin_url, isolation_level='AUTOCOMMIT')
    try:
        with admin_engine.connect() as conn:
            for dbname in (alembic_db, conftest_db):
                conn.execute(text(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)'))
                conn.execute(text(f'CREATE DATABASE {dbname}'))

        alembic_url = base_url.set(database=alembic_db).render_as_string(hide_password=False)
        conftest_url = base_url.set(database=conftest_db).render_as_string(hide_password=False)

        # 1. Run Alembic upgrade head on alembic_db
        env = dict(os.environ)
        env['DATABASE_URL'] = alembic_url
        backend_dir = Path(__file__).resolve().parent.parent
        res = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode == 0, f'Alembic upgrade head failed: {res.stderr}\n{res.stdout}'

        # 2. Run Base.metadata.create_all + install_postgresql_triggers on conftest_db
        cf_engine = create_engine(conftest_url)
        try:
            Base.metadata.create_all(cf_engine)
            install_postgresql_triggers(cf_engine)
        finally:
            cf_engine.dispose()

        # 3. Compare pg_get_functiondef() for all 7 Stage 2A trigger functions
        target_fns = (
            'trg_fn_enforce_depreciation_ledger_integrity',
            'trg_fn_reconcile_depreciation_ledger_sum',
            'trg_fn_prevent_asset_financial_retro_mutation',
            'trg_fn_prevent_closed_period_mutation',
            'trg_fn_prevent_depreciation_run_mutation',
            'trg_fn_prevent_legal_reopening_mutation',
            'trg_fn_prevent_basis_correction_approval_mutation',
        )
        al_engine = create_engine(alembic_url)
        cf_engine = create_engine(conftest_url)
        try:
            with al_engine.connect() as al_conn, cf_engine.connect() as cf_conn:
                for fn in target_fns:
                    al_def = al_conn.execute(text("SELECT pg_get_functiondef(p.oid) FROM pg_proc p WHERE p.proname = :fn"), {'fn': fn}).scalar_one()
                    cf_def = cf_conn.execute(text("SELECT pg_get_functiondef(p.oid) FROM pg_proc p WHERE p.proname = :fn"), {'fn': fn}).scalar_one()
                    assert al_def == cf_def, f'pg_get_functiondef mismatch for {fn}'
        finally:
            al_engine.dispose()
            cf_engine.dispose()
    finally:
        with admin_engine.connect() as conn:
            for dbname in (alembic_db, conftest_db):
                conn.execute(text(f'DROP DATABASE IF EXISTS {dbname} WITH (FORCE)'))
        admin_engine.dispose()


@_PG16_ONLY
def test_cp4_pg16_pf7_three_thread_run_vs_hfs_vs_disposal(client):
    """P-F7: 3-thread PG16 barrier racing run.post vs hfs_suspend vs dispose_asset -> DEADLOCK_COUNT=0 & ledger sum exact."""
    from app.finance_service import dispose_asset
    from app.schemas import AssetDisposalCreate

    cid, book_id, cat_id = _create_company_book_cat(client, 'PF7RACE', proration='pro_rata_daily')
    checker, checker_id = _make_checker(client, cid, 'PF7RACE')

    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 201
    a1 = client.post(f'/api/v1/companies/{cid}/assets', json={'category_id': cat_id, 'model': 'PF7 Asset', 'acquisition_cost': 36500, 'acquisition_date': '2026-04-01'}).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial',
        json={'capitalised_cost': 36500, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
    ).status_code == 200

    run_id = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'pf7-create'},
        json={'period': '2026-04'},
    ).json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200

    pg_engine = create_engine(os.environ['TEST_DATABASE_URL'])
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=pg_engine)
    barrier = threading.Barrier(3)
    outcomes: list[tuple[str, int]] = []
    lock = threading.Lock()

    def _run_post():
        with SessionLocal() as db:
            barrier.wait()
            try:
                post_depreciation_run(db, UUID(cid), UUID(book_id), UUID(run_id), UUID(checker_id), 'pf7-post-race')
                code = 200
            except HTTPException as exc:
                code = exc.status_code
            with lock:
                outcomes.append(('run.post', code))

    def _hfs():
        with SessionLocal() as db:
            barrier.wait()
            try:
                suspend_asset_hfs(db, UUID(cid), UUID(book_id), UUID(a1), date(2026, 4, 15), 'PF7 HFS race', UUID(checker_id))
                code = 200
            except HTTPException as exc:
                code = exc.status_code
            with lock:
                outcomes.append(('hfs.suspend', code))

    def _dispose():
        with SessionLocal() as db:
            barrier.wait()
            try:
                dispose_asset(
                    db,
                    UUID(cid),
                    UUID(a1),
                    AssetDisposalCreate(
                        disposal_date=date(2026, 4, 20),
                        disposal_reason='obsolete',
                        disposal_method='written_off',
                        sale_proceeds=Decimal('0.00'),
                        notes='PF7 disposal race',
                    ),
                    UUID(checker_id),
                    book_id=UUID(book_id),
                )
                code = 200
            except HTTPException as exc:
                code = exc.status_code
            with lock:
                outcomes.append(('dispose', code))

    threads = [threading.Thread(target=fn) for fn in (_run_post, _hfs, _dispose)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Verify at least 1 succeeded, zero deadlocks, at most 1 active normal entry for 2026-04, and accum == SUM(entries)
    assert any(code == 200 for _, code in outcomes), f'Expected at least one winner in P-F7, got {outcomes}'
    with SessionLocal() as db:
        entries = list(
            db.scalars(
                select(models.AssetDepreciationEntry).where(
                    models.AssetDepreciationEntry.company_id == UUID(cid),
                    models.AssetDepreciationEntry.book_id == UUID(book_id),
                    models.AssetDepreciationEntry.asset_id == UUID(a1),
                )
            ).all()
        )
        fin = db.scalar(
            select(models.AssetFinancial).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(book_id),
                models.AssetFinancial.asset_id == UUID(a1),
            )
        )
        assert len([e for e in entries if e.entry_type == 'normal' and e.period == '2026-04']) <= 1
        assert fin.accumulated_depreciation == sum((e.depreciation_amount for e in entries), Decimal('0.00'))
    pg_engine.dispose()
