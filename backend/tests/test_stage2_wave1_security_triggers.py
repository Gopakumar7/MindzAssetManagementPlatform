"""Stage 2A Wave 1 Security & PostgreSQL Trigger Integrity Acceptance Tests.

Covers:
- REV-CRIT-03: accounting_periods open -> hard_locked & calendar mutation DB trigger guards.
- REV-CRIT-04: Stage 2A site-scope & company-wide scope enforcement across all routes.
- REV-HIGH-01: All 5 PostgreSQL trigger bypass vectors blocked at DB layer.
- REV-HIGH-05: 20261227_s2_deprec_triggers downgrade() restores Stage 1 trigger functions cleanly.
- REV-HIGH-07: CORS OPTIONS preflight allows Idempotency-Key header.
- REV-HIGH-08: Maker-checker SoD on depreciation run exception acknowledgement.
- REV-HIGH-09: Canonical emit_sod_denied() audit events (action='authz.sod.denied', outcome='denied').
"""

from __future__ import annotations

import os
import subprocess
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError

from app import models
from app.database import get_db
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


def _create_user_client(cid: str, role_code: str, site_ids: list[str] | None = None) -> tuple[TestClient, str]:
    with _get_test_session() as db:
        from app.authentication import password_hasher

        email = f'w1_{role_code}_{uuid4().hex[:6]}@mindzen.test'
        user = models.User(
            id=uuid4(),
            email=email,
            password_hash=password_hasher.hash('Wave1Pass123!'),
            is_active=True,
        )
        db.add(user)
        db.flush()
        role = db.scalar(select(models.Role).where(models.Role.code == role_code))
        assert role is not None, f'Missing role {role_code}'
        membership = models.CompanyMembership(
            id=uuid4(),
            company_id=UUID(cid),
            user_id=user.id,
            role_id=role.id,
            status='active',
        )
        db.add(membership)
        db.flush()
        for sid in (site_ids or []):
            db.add(
                models.CompanyMembershipScope(
                    id=uuid4(),
                    company_id=UUID(cid),
                    membership_id=membership.id,
                    site_id=UUID(sid),
                )
            )
        db.commit()
        uid = str(user.id)

    c = TestClient(app)
    r = c.post('/api/v1/auth/login', json={'email': email, 'password': 'Wave1Pass123!'})
    assert r.status_code == 200, r.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c, uid


def _setup_company_book_sites(client, code: str):
    r_co = client.post(
        '/api/v1/companies',
        json={
            'code': code,
            'name': f'Wave1 Corp {code}',
            'default_currency': 'INR',
            'fiscal_year_start_month': 4,
            'accounting_framework': 'IND_AS',
        },
    )
    assert r_co.status_code == 201, r_co.text
    cid = r_co.json()['id']

    r_books = client.get(f'/api/v1/companies/{cid}/books')
    assert r_books.status_code == 200, r_books.text
    bid = r_books.json()[0]['id']

    r_cat = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'code': f'CAT-{code}', 'name': f'Category {code}'},
    )
    assert r_cat.status_code == 201, r_cat.text
    cat_id = r_cat.json()['id']

    r_sa = client.post(f'/api/v1/companies/{cid}/sites', json={'code': f'SA-{code}', 'name': 'Site A'})
    assert r_sa.status_code == 201, r_sa.text
    site_a = r_sa.json()['id']

    r_sb = client.post(f'/api/v1/companies/{cid}/sites', json={'code': f'SB-{code}', 'name': 'Site B'})
    assert r_sb.status_code == 201, r_sb.text
    site_b = r_sb.json()['id']

    r_fy = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert r_fy.status_code == 201, r_fy.text
    periods = {p['period']: p['id'] for p in r_fy.json()}
    return cid, bid, cat_id, site_a, site_b, periods


def _create_asset_with_fin(
    client,
    cid: str,
    bid: str,
    cat_id: str,
    site_id: str,
    serial: str,
    method: str = 'straight_line',
    wdv_rate: str | None = None,
) -> str:
    r_a = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'serial_number': serial,
            'manufacturer': 'MindZen',
            'model': 'W1-Model',
            'site_id': site_id,
            'acquisition_date': '2026-04-01',
            'acquisition_cost': '120000.00',
        },
    )
    assert r_a.status_code == 201, r_a.text
    aid = r_a.json()['id']

    r_f = client.put(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/financial',
        json={
            'capitalised_cost': '120000.00',
            'currency': 'INR',
            'depreciation_method': 'straight_line',
            'useful_life_months': 60,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-04-01',
        },
    )
    assert r_f.status_code == 200, r_f.text

    with _get_test_session() as db:
        fin = db.scalar(
            select(models.AssetFinancial).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(bid),
                models.AssetFinancial.asset_id == UUID(aid),
            )
        )
        fin.available_for_use_date = date(2026, 4, 1)
        fin.depreciation_method = method
        if wdv_rate is not None:
            fin.wdv_annual_rate = Decimal(wdv_rate)
        db.commit()
    return aid


# ===========================================================================
# 1. REV-HIGH-07 — CORS Preflight allows Idempotency-Key
# ===========================================================================

def test_wave1_cors_preflight_allows_idempotency_key(client):
    from app.core.config import settings

    origin = settings.cors_origins_list[0]
    resp = client.options(
        '/api/v1/companies/00000000-0000-0000-0000-000000000001/books/00000000-0000-0000-0000-000000000002/depreciation-runs',
        headers={
            'Origin': origin,
            'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'content-type, x-csrf-token, idempotency-key',
        },
    )
    assert resp.status_code == 200, resp.text
    allowed = resp.headers.get('access-control-allow-headers', '').lower()
    assert 'idempotency-key' in allowed, f'Idempotency-Key missing from CORS allow-headers: {allowed}'


# ===========================================================================
# 2. REV-CRIT-04 — Stage 2A Site-Scope & Company-Wide Scope Enforcement
# ===========================================================================

def test_wave1_site_scope_and_company_wide_scope_enforcement(client):
    cid, bid, cat_id, site_a, site_b, periods = _setup_company_book_sites(client, 'W1SCP')
    asset_a = _create_asset_with_fin(client, cid, bid, cat_id, site_a, 'SN-W1-A', method='wdv', wdv_rate='20.00')
    asset_b = _create_asset_with_fin(client, cid, bid, cat_id, site_b, 'SN-W1-B', method='wdv', wdv_rate='20.00')

    # Post 2026-04 as unrestricted admin + checker so asset_b has a posted entry to test reversal scope
    checker, _ = _create_user_client(cid, 'company_administrator')
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-04'},
        headers={'Idempotency-Key': f'w1-run-{uuid4().hex[:8]}'},
    )
    assert r_run.status_code == 201, r_run.text
    run_id = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/approve').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': f'w1-post-{uuid4().hex[:8]}'},
    ).status_code == 200

    r_entries_b = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_b}/depreciation-entries')
    assert r_entries_b.status_code == 200 and len(r_entries_b.json()) == 1
    entry_b_id = r_entries_b.json()[0]['id']

    # Site-A-restricted company_administrator
    site_a_client, _ = _create_user_client(cid, 'company_administrator', site_ids=[site_a])

    # 1. Book asset listing returns ONLY Site-A asset
    r_list = site_a_client.get(f'/api/v1/companies/{cid}/books/{bid}/assets')
    assert r_list.status_code == 200, r_list.text
    returned_ids = {row['asset_id'] for row in r_list.json()}
    assert returned_ids == {asset_a}

    # 2. Asset-level Stage 2A mutations on Site-B asset -> 403
    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_b}/hfs-suspend',
        json={'hfs_classification_date': '2026-05-05', 'reason': 'Unauth site HFS'},
    ).status_code == 403

    assert site_a_client.patch(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_b}/financial/wdv-rate',
        json={'wdv_annual_rate': '25.00', 'change_reason': 'Unauth site WDV'},
    ).status_code == 403

    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_b}/basis-correction/request',
        json={'correction_reason': 'Unauth site basis', 'capitalised_cost': '110000.00'},
    ).status_code == 403

    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-entries/{entry_b_id}/reverse',
        json={'reason': 'Unauth site reverse'},
        headers={'Idempotency-Key': f'w1-rev-{uuid4().hex[:8]}'},
    ).status_code == 403

    # 3. Company-wide Stage 2A operations -> 403 for site-restricted actor
    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/preview',
        json={'period': '2026-05'},
    ).status_code == 403

    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-05'},
        headers={'Idempotency-Key': f'w1-unauth-run-{uuid4().hex[:8]}'},
    ).status_code == 403

    assert site_a_client.get(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs').status_code == 403
    assert site_a_client.get(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}').status_code == 403

    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{periods["2026-04"]}/hard-lock/request',
        json={'reason': 'Unauth lock', 'audit_issue_reference': 'AUD-1'},
    ).status_code == 403

    assert site_a_client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_131',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-1',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-1',
            'statutory_auditor_acknowledgement_ref': 'AUD-1',
            'lookback_fy_count': 1,
            'items': [{'asset_id': asset_a, 'accounting_period_id': periods['2026-04'], 'delta_amount': '100.00'}],
        },
    ).status_code == 403

    with _get_test_session() as db:
        scope_denials = db.scalars(
            select(models.AuditEvent).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'authz.scope.denied',
                models.AuditEvent.outcome == 'denied',
            )
        ).all()
        assert len(scope_denials) >= 9


# ===========================================================================
# 3. REV-HIGH-08 & REV-HIGH-09 — Maker Exception Ack SoD + Canonical SoD Audit Events
# ===========================================================================

def test_wave1_maker_checker_exception_ack_and_canonical_sod_audit_events(client):
    cid, bid, cat_id, site_a, _site_b, periods = _setup_company_book_sites(client, 'W1SOD')
    asset_id = _create_asset_with_fin(client, cid, bid, cat_id, site_a, 'SN-W1-SOD')
    checker, _ = _create_user_client(cid, 'company_administrator')

    # 1. Depreciation run: maker cannot acknowledge exceptions OR approve own run
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-04'},
        headers={'Idempotency-Key': f'w1-sod-run-{uuid4().hex[:8]}'},
    )
    assert r_run.status_code == 201, r_run.text
    run_id = r_run.json()['id']

    r_ack_self = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/acknowledge-exceptions',
        json={'reason': 'Self ack attempt'},
    )
    assert r_ack_self.status_code == 403, r_ack_self.text

    r_app_self = client.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/approve')
    assert r_app_self.status_code == 403, r_app_self.text

    # Checker succeeds
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/acknowledge-exceptions',
        json={'reason': 'Independent controller review'},
    ).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/approve').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': f'w1-sod-post-{uuid4().hex[:8]}'},
    ).status_code == 200

    # Reverse entry so AD-15 basis correction can be requested
    entry_id = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/depreciation-entries').json()[0]['id']
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-entries/{entry_id}/reverse',
        json={'reason': 'Reset for basis correction test'},
        headers={'Idempotency-Key': f'w1-sod-rev-{uuid4().hex[:8]}'},
    ).status_code == 201

    # 2. AD-15 Basis Correction self-approval -> 403
    r_bc = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/basis-correction/request',
        json={'correction_reason': 'Invoice fix', 'capitalised_cost': '115000.00'},
    )
    assert r_bc.status_code == 201, r_bc.text
    bc_id = r_bc.json()['id']
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/basis-correction/{bc_id}/approve'
    ).status_code == 403

    # 3. Period hard-lock self-approval -> 403
    pid = periods['2026-04']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{pid}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{pid}/hard-lock/request',
        json={'reason': 'Audit freeze', 'audit_issue_reference': 'AUD-W1'},
    ).status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{pid}/hard-lock/approve').status_code == 403

    # Checker approves hard-lock so legal recast can be requested
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{pid}/hard-lock/approve').status_code == 200

    # 4. Legal recast self-approval -> 403
    r_lr = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_131',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-W1',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-W1',
            'statutory_auditor_acknowledgement_ref': 'AUD-W1',
            'lookback_fy_count': 1,
            'items': [{'asset_id': asset_id, 'accounting_period_id': pid, 'delta_amount': '500.00'}],
        },
    )
    assert r_lr.status_code == 201, r_lr.text
    lr_id = r_lr.json()['id']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/{lr_id}/approve').status_code == 403

    # Verify ALL 5 SoD refusals emitted canonical action='authz.sod.denied', outcome='denied', and ZERO 'sod_denied'
    with _get_test_session() as db:
        legacy_sod = db.scalars(
            select(models.AuditEvent).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'sod_denied',
            )
        ).all()
        assert len(legacy_sod) == 0, f'Found non-standard sod_denied events: {legacy_sod}'

        canonical_sod = db.scalars(
            select(models.AuditEvent).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'authz.sod.denied',
            )
        ).all()
        assert len(canonical_sod) == 5
        assert all(ev.outcome == 'denied' for ev in canonical_sod)
        assert all(ev.actor_id is not None and ev.entity_id is not None for ev in canonical_sod)
        reasons = {(ev.changes or {}).get('denial_reason') for ev in canonical_sod}
        assert reasons == {
            'creator_cannot_acknowledge_own_depreciation_run_exceptions',
            'creator_cannot_approve_own_depreciation_run',
            'requester_cannot_approve_basis_correction',
            'requester_cannot_approve_hard_lock',
            'requester_cannot_approve_legal_recast',
        }


# ===========================================================================
# 4. PG16 REV-CRIT-03 — Accounting Period Trigger Integrity
# ===========================================================================

@_PG16_ONLY
def test_wave1_pg16_accounting_period_trigger_integrity(client):
    cid, bid, _cat_id, _sa, _sb, periods = _setup_company_book_sites(client, 'W1PER')
    pid_open = periods['2026-05']
    pid_closed = periods['2026-04']
    checker, checker_uid = _create_user_client(cid, 'company_administrator')

    with _get_test_session() as db:
        # 1. Direct SQL open -> hard_locked MUST fail
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE accounting_periods SET status = 'hard_locked' WHERE id = :pid"),
                {'pid': pid_open},
            )
            db.commit()
        db.rollback()

        # 2. Direct SQL open-period calendar mutation MUST fail
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE accounting_periods SET end_date = '2026-05-30' WHERE id = :pid"),
                {'pid': pid_open},
            )
            db.commit()
        db.rollback()

    # Close 2026-04 legitimately, then test closed-period audit mutation guard
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{pid_closed}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{pid_closed}/hard-lock/request',
        json={'reason': 'Audit done', 'audit_issue_reference': 'AUD-P1'},
    ).status_code == 200

    with _get_test_session() as db:
        # 3. Overwriting hard_lock_requested_by_id or closed_by_id on closed period MUST fail
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE accounting_periods SET closed_by_id = :uid WHERE id = :pid"),
                {'uid': checker_uid, 'pid': pid_closed},
            )
            db.commit()
        db.rollback()

        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE accounting_periods SET hard_lock_requested_by_id = :uid WHERE id = :pid"),
                {'uid': checker_uid, 'pid': pid_closed},
            )
            db.commit()
        db.rollback()

    # 4. Legitimate 2-person hard-lock approval succeeds; subsequent mutation MUST fail
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{pid_closed}/hard-lock/approve').status_code == 200
    with _get_test_session() as db:
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE accounting_periods SET status = 'open' WHERE id = :pid"),
                {'pid': pid_closed},
            )
            db.commit()
        db.rollback()


# ===========================================================================
# 5. PG16 REV-HIGH-01 — All Five PostgreSQL Trigger Bypass Vectors Blocked
# ===========================================================================

@_PG16_ONLY
def test_wave1_pg16_five_trigger_bypass_vectors_blocked(client):
    cid, bid, cat_id, site_a, _sb, periods = _setup_company_book_sites(client, 'W1BYP')
    asset_id = _create_asset_with_fin(client, cid, bid, cat_id, site_a, 'SN-W1-BYP')
    checker, checker_uid = _create_user_client(cid, 'company_administrator')

    # Post 2026-04 cleanly
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-04'},
        headers={'Idempotency-Key': f'w1-byp-run-{uuid4().hex[:8]}'},
    )
    run_id = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/approve').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': f'w1-byp-post-{uuid4().hex[:8]}'},
    ).status_code == 200

    # Vector 1: NULL accounting_period_id insert bypass when book has periods -> BLOCKED
    with _get_test_session() as db:
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO asset_depreciation_entries "
                    "(id, company_id, book_id, asset_id, accounting_period_id, ledger_sequence, entry_type, "
                    " period, period_start_date, period_end_date, depreciation_amount, "
                    " accumulated_depreciation_after, book_value_after, method, posted_by_id) "
                    "VALUES (:id, :cid, :bid, :aid, NULL, 99, 'normal', '2026-05', '2026-05-01', '2026-05-31', "
                    " 100.00, 2100.00, 117900.00, 'straight_line', :uid)"
                ),
                {'id': str(uuid4()), 'cid': cid, 'bid': bid, 'aid': asset_id, 'uid': checker_uid},
            )
            db.commit()
        db.rollback()

    # Vector 3b: Post-commit INSERT into depreciation_run_items -> BLOCKED
    with _get_test_session() as db:
        fin = db.scalar(
            select(models.AssetFinancial).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(bid),
                models.AssetFinancial.asset_id == UUID(asset_id),
            )
        )
        fin_id = str(fin.id)
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO depreciation_run_items "
                    "(id, company_id, book_id, run_id, asset_id, asset_financial_id, status, "
                    " opening_book_value, depreciation_amount, catch_up_amount, "
                    " accumulated_depreciation_after, closing_book_value, terminal_true_up_review_required) "
                    "VALUES (:id, :cid, :bid, :rid, :aid, :fid, 'eligible', 1000, 100, 0, 100, 900, FALSE)"
                ),
                {'id': str(uuid4()), 'cid': cid, 'bid': bid, 'rid': run_id, 'aid': asset_id, 'fid': fin_id},
            )
            db.commit()
        db.rollback()

    # Reverse 2026-04 entry so we can test AD-15 basis correction triggers (Vectors 4a & 5)
    entry_id = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/depreciation-entries').json()[0]['id']
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-entries/{entry_id}/reverse',
        json={'reason': 'Prep for vector 4/5'},
        headers={'Idempotency-Key': f'w1-byp-rev-{uuid4().hex[:8]}'},
    ).status_code == 201

    r_bc = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/basis-correction/request',
        json={'correction_reason': 'Basis test', 'capitalised_cost': '118000.00'},
    )
    bc_id = r_bc.json()['id']
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{asset_id}/basis-correction/{bc_id}/approve'
    ).status_code == 200

    with _get_test_session() as db:
        # Vector 4a: Extending expires_at or reverting status approved -> pending_approval -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "UPDATE asset_financial_basis_correction_approvals "
                    "SET expires_at = CURRENT_TIMESTAMP + INTERVAL '30 days' WHERE id = :id"
                ),
                {'id': bc_id},
            )
            db.commit()
        db.rollback()

        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE asset_financial_basis_correction_approvals SET status = 'pending_approval' WHERE id = :id"),
                {'id': bc_id},
            )
            db.commit()
        db.rollback()

        # Vector 5a: Mutating depreciation_start_date alongside a valid AD-15 approval -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "UPDATE asset_financials "
                    "SET capitalised_cost = 118000.00, current_book_value = 118000.00, "
                    "    depreciation_start_date = '2026-04-15' "
                    "WHERE id = :fid"
                ),
                {'fid': fin_id},
            )
            db.commit()
        db.rollback()

        # Vector 5b: Reverting financial_status to 'draft' after depreciation posting -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE asset_financials SET financial_status = 'draft' WHERE id = :fid"),
                {'fid': fin_id},
            )
            db.commit()
        db.rollback()

    # Prepare closed (non-hard-locked) period 2026-05 and hard-locked period 2026-04 for Vectors 2, 3a, 4b
    p4 = periods['2026-04']
    p5 = periods['2026-05']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{p4}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/request',
        json={'reason': 'Lock p4', 'audit_issue_reference': 'AUD-4'},
    ).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/approve').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{p5}/close').status_code == 200

    r_lr = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_131',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-BYP',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-BYP',
            'statutory_auditor_acknowledgement_ref': 'AUD-BYP',
            'lookback_fy_count': 1,
            'items': [{'asset_id': asset_id, 'accounting_period_id': p4, 'delta_amount': '500.00'}],
        },
    )
    lr_id = r_lr.json()['id']

    with _get_test_session() as db:
        # Vector 4b (part 1): Mutating requested_by_id on pending_approval -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE legal_reopening_authorizations SET requested_by_id = :uid WHERE id = :id"),
                {'uid': checker_uid, 'id': lr_id},
            )
            db.commit()
        db.rollback()

    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/{lr_id}/approve').status_code == 200

    with _get_test_session() as db:
        # Vector 4b (part 2): Reverting approved -> pending_approval -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text("UPDATE legal_reopening_authorizations SET status = 'pending_approval' WHERE id = :id"),
                {'id': lr_id},
            )
            db.commit()
        db.rollback()

        # Vector 3a: Post-approval INSERT into legal_reopening_authorization_items -> BLOCKED
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO legal_reopening_authorization_items "
                    "(id, authorization_id, company_id, book_id, asset_id, accounting_period_id, delta_amount) "
                    "VALUES (:id, :aid, :cid, :bid, :asset_id, :pid, 999.00)"
                ),
                {'id': str(uuid4()), 'aid': lr_id, 'cid': cid, 'bid': bid, 'asset_id': asset_id, 'pid': p5},
            )
            db.commit()
        db.rollback()

        # Vector 2: Direct SQL legal_recast targeting non-hard-locked (closed) period p5 -> BLOCKED
        item_id = str(
            db.scalar(
                select(models.LegalReopeningAuthorizationItem.id).where(
                    models.LegalReopeningAuthorizationItem.authorization_id == UUID(lr_id)
                )
            )
        )
        with pytest.raises(DBAPIError):
            db.execute(
                text(
                    "INSERT INTO asset_depreciation_entries "
                    "(id, company_id, book_id, asset_id, accounting_period_id, ledger_sequence, entry_type, "
                    " period, period_start_date, period_end_date, depreciation_amount, "
                    " accumulated_depreciation_after, book_value_after, method, "
                    " legal_authorization_item_id, posted_by_id) "
                    "VALUES (:id, :cid, :bid, :aid, :pid, 50, 'legal_recast', '2026-05', '2026-05-01', '2026-05-31', "
                    " 500.00, 500.00, 119500.00, 'straight_line', :item_id, :uid)"
                ),
                {
                    'id': str(uuid4()),
                    'cid': cid,
                    'bid': bid,
                    'aid': asset_id,
                    'pid': p5,
                    'item_id': item_id,
                    'uid': checker_uid,
                },
            )
            db.commit()
        db.rollback()


# ===========================================================================
# 6. PG16 REV-HIGH-05 + Trigger Parity — Alembic Upgrade / Downgrade / Re-Upgrade
# ===========================================================================

@_PG16_ONLY
def test_wave1_pg16_trigger_parity_and_downgrade_round_trip():
    pg_url = os.environ['TEST_DATABASE_URL']
    admin_url = pg_url.rsplit('/', 1)[0] + '/postgres'
    mig_db = f'w1_mig_{uuid4().hex[:8]}'
    fix_db = f'w1_fix_{uuid4().hex[:8]}'

    admin_engine = create_engine(admin_url, isolation_level='AUTOCOMMIT')
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE {mig_db}'))
        conn.execute(text(f'CREATE DATABASE {fix_db}'))

    try:
        mig_url = pg_url.rsplit('/', 1)[0] + f'/{mig_db}'
        fix_url = pg_url.rsplit('/', 1)[0] + f'/{fix_db}'

        # 1. Run Alembic upgrade head on mig_db in isolated subprocess with explicit DATABASE_URL
        backend_dir = Path(__file__).resolve().parent.parent
        mig_env = {**os.environ, 'DATABASE_URL': mig_url}
        res_up = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            cwd=str(backend_dir),
            env=mig_env,
            capture_output=True,
            text=True,
        )
        assert res_up.returncode == 0, res_up.stderr

        # 2. Install triggers via conftest.install_postgresql_triggers() on fix_db
        from app.database import Base
        from tests.conftest import install_postgresql_triggers

        fix_engine = create_engine(fix_url)
        Base.metadata.create_all(fix_engine)
        install_postgresql_triggers(fix_engine)

        # 3. Byte-for-byte pg_get_functiondef() parity across all 7 Stage 2A + Wave 1 trigger functions
        fn_names = [
            'trg_fn_enforce_depreciation_ledger_integrity',
            'trg_fn_reconcile_depreciation_ledger_sum',
            'trg_fn_prevent_asset_financial_retro_mutation',
            'trg_fn_prevent_closed_period_mutation',
            'trg_fn_prevent_depreciation_run_mutation',
            'trg_fn_prevent_legal_reopening_mutation',
            'trg_fn_prevent_basis_correction_approval_mutation',
        ]
        mig_engine = create_engine(mig_url)
        with mig_engine.connect() as mc, fix_engine.connect() as fc:
            for fn in fn_names:
                m_def = mc.execute(text("SELECT pg_get_functiondef(to_regproc(:fn))"), {'fn': fn}).scalar()
                f_def = fc.execute(text("SELECT pg_get_functiondef(to_regproc(:fn))"), {'fn': fn}).scalar()
                assert m_def is not None, f'Missing {fn} in Alembic DB'
                assert f_def is not None, f'Missing {fn} in Fixture DB'
                assert m_def == f_def, f'pg_get_functiondef() drift detected on {fn}'

        # 4. REV-HIGH-05: Downgrade head -> 20261225_s1_fin_immutability & verify Stage 1 functions restored
        res_down = subprocess.run(
            [sys.executable, '-m', 'alembic', 'downgrade', '20261225_s1_fin_immutability'],
            cwd=str(backend_dir),
            env=mig_env,
            capture_output=True,
            text=True,
        )
        assert res_down.returncode == 0, res_down.stderr
        with mig_engine.connect() as mc:
            af_def = mc.execute(
                text("SELECT pg_get_functiondef(to_regproc('trg_fn_prevent_asset_financial_retro_mutation'))")
            ).scalar()
            ap_def = mc.execute(
                text("SELECT pg_get_functiondef(to_regproc('trg_fn_prevent_closed_period_mutation'))")
            ).scalar()
            assert 'asset_financial_basis_correction_approvals' not in af_def
            assert 'hfs_depreciation_suspended' not in af_def
            assert 'hard_lock_requested_by_id' not in ap_def

        # 5. Re-upgrade to head cleanly
        res_reup = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            cwd=str(backend_dir),
            env=mig_env,
            capture_output=True,
            text=True,
        )
        assert res_reup.returncode == 0, res_reup.stderr

        mig_engine.dispose()
        fix_engine.dispose()
    finally:
        with admin_engine.connect() as conn:
            conn.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname IN (:d1, :d2) AND pid <> pg_backend_pid()"
                ),
                {'d1': mig_db, 'd2': fix_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS {mig_db}'))
            conn.execute(text(f'DROP DATABASE IF EXISTS {fix_db}'))
        admin_engine.dispose()
