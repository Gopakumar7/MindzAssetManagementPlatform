"""Stage 2A Wave 3 Schema Contracts, Audit FX Fields, Exception Ack, and List Endpoints Tests.

Covers:
- REV-CRIT-06: Canonical /api/v1/security/audit endpoint with company scope enforcement.
- REV-MED-05: AccountingPeriodRead exposes hard_lock_* fields.
- REV-MED-06: AssetDepreciationEntryRead exposes ledger_sequence, entry_type, reverses_entry_id, reversal_reason in LIFO order.
- REV-LOW-02: AssetFinancialBasisCorrectionApproval audits all 5 FX target_* fields.
- REV-LOW-04: Runs with error_count > 0 require Controller exception acknowledgement before posting.
- §3: GET /books/{book_id}/legal-recasts and GET /books/{book_id}/assets/{asset_id}/basis-correction with RBAC & site/company scope.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select

from app import models
from app.audit import _AUDITED_FIELDS
from app.database import get_db
from app.main import app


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


def _create_user_client(cid: str, role_code: str, site_ids: list[str] | None = None) -> TestClient:
    with _get_test_session() as db:
        from app.authentication import password_hasher

        email = f'w3_{role_code}_{uuid4().hex[:6]}@mindzen.test'
        user = models.User(
            id=uuid4(),
            email=email,
            password_hash=password_hasher.hash('Wave3Pass123!'),
            is_active=True,
        )
        db.add(user)
        db.flush()
        role = db.scalar(select(models.Role).where(models.Role.code == role_code))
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
    c = TestClient(app)
    assert c.post('/api/v1/auth/login', json={'email': email, 'password': 'Wave3Pass123!'}).status_code == 200
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c


def _setup_w3(client, code: str):
    cid = client.post(
        '/api/v1/companies',
        json={'code': code, 'name': f'W3 Corp {code}', 'default_currency': 'INR', 'fiscal_year_start_month': 4},
    ).json()['id']
    bid = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    cat_id = client.post(f'/api/v1/companies/{cid}/categories', json={'code': f'C-{code}', 'name': 'Cat'}).json()['id']
    sa = client.post(f'/api/v1/companies/{cid}/sites', json={'code': f'SA-{code}', 'name': 'Site A'}).json()['id']
    sb = client.post(f'/api/v1/companies/{cid}/sites', json={'code': f'SB-{code}', 'name': 'Site B'}).json()['id']
    fy = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    periods = {p['period']: p['id'] for p in fy}
    return cid, bid, cat_id, sa, sb, periods


def _make_asset(client, cid: str, bid: str, cat_id: str, site_id: str, serial: str) -> str:
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'serial_number': serial,
            'site_id': site_id,
            'acquisition_date': '2026-04-01',
            'acquisition_cost': '60000.00',
        },
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/financial',
        json={
            'capitalised_cost': '60000.00',
            'currency': 'INR',
            'depreciation_method': 'straight_line',
            'useful_life_months': 60,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-04-01',
        },
    ).status_code == 200
    with _get_test_session() as db:
        fin = db.scalar(
            select(models.AssetFinancial).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(bid),
                models.AssetFinancial.asset_id == UUID(aid),
            )
        )
        fin.available_for_use_date = date(2026, 4, 1)
        db.commit()
    return aid


def test_wave3_audit_fx_fields_registered():
    fields = set(_AUDITED_FIELDS[models.AssetFinancialBasisCorrectionApproval])
    expected_fx = {
        'target_transaction_currency',
        'target_transaction_cost',
        'target_historical_fx_rate',
        'target_fx_rate_date',
        'target_fx_rate_source',
    }
    assert expected_fx.issubset(fields)


def test_wave3_schemas_lists_scope_and_security_audit(client):
    cid, bid, cat_id, sa, sb, periods = _setup_w3(client, 'W3ALL')
    aid_a = _make_asset(client, cid, bid, cat_id, sa, 'SN-W3-A')
    aid_b = _make_asset(client, cid, bid, cat_id, sb, 'SN-W3-B')
    checker = _create_user_client(cid, 'company_administrator')
    site_a_user = _create_user_client(cid, 'company_administrator', site_ids=[sa])

    # 1. Post 2026-04 and reverse it -> verify REV-MED-06 AssetDepreciationEntryRead fields & LIFO order
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-04'},
        headers={'Idempotency-Key': f'w3-run-{uuid4().hex[:6]}'},
    )
    assert r_run.status_code == 201 and r_run.json()['status'] == 'validated'
    rid = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/approve').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/post',
        headers={'Idempotency-Key': f'w3-post-{uuid4().hex[:6]}'},
    ).status_code == 200

    entries_before = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid_a}/depreciation-entries').json()
    assert entries_before[0]['entry_type'] == 'normal'
    assert entries_before[0]['ledger_sequence'] == 1
    assert entries_before[0]['reverses_entry_id'] is None

    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-entries/{entries_before[0]["id"]}/reverse',
        json={'reason': 'Contract test reversal'},
        headers={'Idempotency-Key': f'w3-rev-{uuid4().hex[:6]}'},
    ).status_code == 201

    entries_after = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid_a}/depreciation-entries').json()
    assert len(entries_after) == 2
    assert entries_after[0]['entry_type'] == 'reversal'
    assert entries_after[0]['ledger_sequence'] == 2
    assert entries_after[0]['reverses_entry_id'] == entries_before[0]['id']
    assert entries_after[0]['reversal_reason'] == 'Contract test reversal'

    # 2. REV-MED-05: AccountingPeriodRead exposes hard_lock_* fields
    p4 = periods['2026-04']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{p4}/close').status_code == 200
    r_hl = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/request',
        json={'reason': 'Audit complete', 'audit_issue_reference': 'AUD-W3'},
    )
    assert r_hl.status_code == 200
    hl_json = r_hl.json()
    assert hl_json['hard_lock_requested_by_id'] is not None
    assert hl_json['hard_lock_approved_by_id'] is None
    assert hl_json['hard_lock_reason'] == 'Audit complete'
    assert hl_json['audit_issue_reference'] == 'AUD-W3'

    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/approve').status_code == 200
    p_list = client.get(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods').json()
    p4_row = next(p for p in p_list if p['id'] == p4)
    assert p4_row['hard_lock_approved_by_id'] is not None
    assert p4_row['hard_locked_at'] is not None

    # 3. §3 List Endpoints + RBAC/Scope: legal-recasts & basis-correction
    r_lr = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_131',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-W3',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-W3',
            'statutory_auditor_acknowledgement_ref': 'AUD-W3',
            'lookback_fy_count': 1,
            'items': [{'asset_id': aid_a, 'accounting_period_id': p4, 'delta_amount': '100.00'}],
        },
    )
    assert r_lr.status_code == 201
    lr_list = client.get(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts').json()
    assert len(lr_list) == 1 and lr_list[0]['order_reference_number'] == 'ORD-W3'
    # Site-restricted user denied company-wide legal-recasts list
    assert site_a_user.get(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts').status_code == 403

    r_bc = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid_b}/basis-correction/request',
        json={'correction_reason': 'Fix cost', 'capitalised_cost': '55000.00'},
    )
    assert r_bc.status_code == 201
    bc_list = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid_b}/basis-correction').json()
    assert len(bc_list) == 1 and bc_list[0]['correction_reason'] == 'Fix cost'
    # Site-A user denied Site-B basis-correction list
    assert site_a_user.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid_b}/basis-correction').status_code == 403

    # 4. REV-CRIT-06: /api/v1/security/audit returns 200 for authorized company and 404 for unauthorized
    r_aud = client.get(f'/api/v1/security/audit?company_id={cid}&limit=20')
    assert r_aud.status_code == 200 and len(r_aud.json()) > 0
    other_cid = client.post('/api/v1/companies', json={'code': 'W3OTH', 'name': 'Other Corp'}).json()['id']
    assert checker.get(f'/api/v1/security/audit?company_id={other_cid}').status_code == 404


def test_wave3_run_with_errors_requires_exception_acknowledgement(client):
    cid, bid, cat_id, sa, _sb, _periods = _setup_w3(client, 'W3ERR')
    _make_asset(client, cid, bid, cat_id, sa, 'SN-W3-ERR')
    checker = _create_user_client(cid, 'company_administrator')

    # Create a run in 2026-05 while 2026-04 is still OPEN -> error_count == 1 (unposted_prior_open_period)
    # Add a second asset starting 2026-05-01 so the run also has 1 eligible asset
    aid2 = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'serial_number': 'SN-W3-OK',
            'site_id': sa,
            'acquisition_date': '2026-05-01',
            'acquisition_cost': '60000.00',
        },
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid2}/financial',
        json={
            'capitalised_cost': '60000.00',
            'currency': 'INR',
            'depreciation_method': 'straight_line',
            'useful_life_months': 60,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-05-01',
        },
    ).status_code == 200

    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-05'},
        headers={'Idempotency-Key': f'w3-err-run-{uuid4().hex[:6]}'},
    )
    assert r_run.status_code == 201 and r_run.json()['error_count'] == 1
    rid = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/approve').status_code == 200

    # Posting without exception acknowledgement must fail with 409 (REV-LOW-04)
    r_post_blocked = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/post',
        headers={'Idempotency-Key': f'w3-err-post1-{uuid4().hex[:6]}'},
    )
    assert r_post_blocked.status_code == 409

    # After distinct checker acknowledges exceptions, posting succeeds
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/acknowledge-exceptions',
        json={'reason': 'Reviewed prior open period exception'},
    ).status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/post',
        headers={'Idempotency-Key': f'w3-err-post2-{uuid4().hex[:6]}'},
    ).status_code == 200
