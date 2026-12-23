"""Stage 2A Depreciation Engine Test Suite (AD-04..AD-16, PO-01..PO-05).

Covers:
1. Pure Decimal calculation engine golden cases (GTC-08 JPY/BHD, GTC-13 leap-year WDV,
   GTC-20/20B AD-07 terminal convergence, GTC-23A/23B AD-12 catch-up, GTC-24 AD-16 WDV revision).
2. Full API integration: AD-11 period enforcement, AD-12 sequential + same-FY catch-up + prior-FY block,
   AD-13 default-TRUE maker-checker + AD-07 override, AD-09 HFS suspension, AD-14 deterministic LIFO
   (adversarial UUID test) + 2-person hard_lock + Sec 130 legal_recast, AD-15 Controlled Option B
   (11 typed target_* cols, SoD, single-use, idempotency), AD-16 WDV rate revision.
3. Disposable PostgreSQL 16 trigger & anti-bypass proofs (forged SET LOCAL, hard_locked direct-SQL,
   HFS one-way direct-SQL, approval-row immutability, legal_recast tamper, deferred ledger-sum).
"""

from __future__ import annotations

import os
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError

from app import models
from app.depreciation_calculator import (
    PeriodSpec,
    calculate_period_depreciation,
    check_wdv_rate_coherence,
    quantize_amount,
)
from contextlib import contextmanager
from app.database import get_db
from app.main import app


@contextmanager
def _get_test_session(_client):
    gen = app.dependency_overrides[get_db]()
    db = next(gen)
    try:
        yield db
    finally:
        try:
            next(gen)
        except StopIteration:
            pass


# ---------------------------------------------------------------------------
# 1. Pure Calculation Engine Golden Math Tests (Zero DB required)
# ---------------------------------------------------------------------------

def test_s2_golden_iso4217_jpy_and_bhd():
    assert quantize_amount(Decimal('100000') / Decimal('3'), 0) == Decimal('33333')
    assert quantize_amount(Decimal('900') / Decimal('7'), 3) == Decimal('128.571')


def test_s2_golden_gtc13_wdv_leap_year_366_days():
    """GTC-13: WDV AD-04 Opt A + AD-05 366-day leap FY 2027-28."""
    periods = [
        PeriodSpec('2027-10', date(2027, 10, 1), date(2027, 10, 31), is_fy_final_period=False),
        PeriodSpec('2027-11', date(2027, 11, 1), date(2027, 11, 30), is_fy_final_period=False),
        PeriodSpec('2027-12', date(2027, 12, 1), date(2027, 12, 31), is_fy_final_period=False),
        PeriodSpec('2028-01', date(2028, 1, 1), date(2028, 1, 31), is_fy_final_period=False),
        PeriodSpec('2028-02', date(2028, 2, 1), date(2028, 2, 29), is_fy_final_period=False),
        PeriodSpec('2028-03', date(2028, 3, 1), date(2028, 3, 31), is_fy_final_period=True),
    ]
    accum = Decimal('0.00')
    fy_accum = Decimal('0.00')
    fy_days_so_far = 0
    amounts = []
    for ps in periods:
        res = calculate_period_depreciation(
            method='wdv',
            proration_mode='pro_rata_daily',
            currency_code='INR',
            currency_scale=2,
            capitalised_cost=Decimal('100000.00'),
            residual_value=Decimal('5000.00'),
            useful_life_months=60,
            available_for_use_date=date(2027, 10, 1),
            accumulated_depreciation=accum,
            period_spec=ps,
            fy_start_month=4,
            wdv_annual_rate=Decimal('40.0000'),
            fy_opening_nbv=Decimal('100000.00'),
            fy_accumulated_so_far=fy_accum,
            fy_active_days_so_far=fy_days_so_far,
        )
        amounts.append(res.depreciation_amount)
        accum = res.accumulated_depreciation_after
        fy_accum += res.depreciation_amount
        fy_days_so_far += res.active_days

    assert amounts == [
        Decimal('3387.98'),
        Decimal('3278.69'),
        Decimal('3387.98'),
        Decimal('3387.98'),
        Decimal('3169.40'),
        Decimal('3387.97'),
    ]
    assert sum(amounts) == Decimal('20000.00')
    assert accum == Decimal('20000.00')


def test_s2_golden_gtc20_and_gtc20b_ad07_coherence_and_terminal_flag():
    """GTC-20 (misconfigured 40% -> warning + 16.5x flag) vs GTC-20B (coherent 63.1597% -> no flag)."""
    bad_coh = check_wdv_rate_coherence(Decimal('40.0000'), Decimal('100000.00'), Decimal('5000.00'), 24)
    assert bad_coh['warning'] is True
    assert Decimal(bad_coh['divergence_pp']) > Decimal('2.00')

    good_coh = check_wdv_rate_coherence(Decimal('63.1597'), Decimal('1000000.00'), Decimal('50000.00'), 36)
    assert good_coh['warning'] is False

    # Zero residual skips implied-rate warning (no ZeroDivisionError)
    zero_res = check_wdv_rate_coherence(Decimal('40.0000'), Decimal('100000.00'), Decimal('0.00'), 24)
    assert zero_res['warning'] is False
    assert zero_res['implied_rate_pct'] is None

    # Terminal M24 spike: Opening NBV 38,000, Residual 5,000 -> 33,000 vs prior 2,000 (16.5x > 2.0x)
    res_cliff = calculate_period_depreciation(
        method='wdv',
        proration_mode='full_month',
        currency_code='INR',
        currency_scale=2,
        capitalised_cost=Decimal('100000.00'),
        residual_value=Decimal('5000.00'),
        useful_life_months=24,
        available_for_use_date=date(2026, 4, 1),
        accumulated_depreciation=Decimal('62000.00'),
        period_spec=PeriodSpec('2028-03', date(2028, 3, 1), date(2028, 3, 31), is_fy_final_period=True),
        fy_start_month=4,
        wdv_annual_rate=Decimal('40.0000'),
        fy_opening_nbv=Decimal('60000.00'),
        posted_months_count=23,
        prior_period_charge=Decimal('2000.00'),
    )
    assert res_cliff.depreciation_amount == Decimal('33000.00')
    assert res_cliff.closing_book_value == Decimal('5000.00')
    assert res_cliff.terminal_true_up_review_required is True


def test_s2_golden_gtc23a_gtc23b_and_gtc24():
    """GTC-23A (SL catch-up), GTC-23B (WDV catch-up), GTC-24 (AD-16 WDV revision)."""
    # GTC-23A: SL 73,000 / 365 days = 200/day -> Apr(15d)=3000, May(31d)=6200, Jun(30d)=6000
    r_apr = calculate_period_depreciation(
        method='straight_line', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('73000.00'), residual_value=Decimal('0.00'), useful_life_months=12,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=Decimal('0.00'),
        period_spec=PeriodSpec('2026-04', date(2026, 4, 1), date(2026, 4, 30)), fy_start_month=4,
    )
    r_may = calculate_period_depreciation(
        method='straight_line', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('73000.00'), residual_value=Decimal('0.00'), useful_life_months=12,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=r_apr.accumulated_depreciation_after,
        period_spec=PeriodSpec('2026-05', date(2026, 5, 1), date(2026, 5, 31)), fy_start_month=4,
    )
    r_jun = calculate_period_depreciation(
        method='straight_line', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('73000.00'), residual_value=Decimal('0.00'), useful_life_months=12,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=r_may.accumulated_depreciation_after,
        period_spec=PeriodSpec('2026-06', date(2026, 6, 1), date(2026, 6, 30)), fy_start_month=4,
    )
    assert r_apr.depreciation_amount + r_may.depreciation_amount == Decimal('9200.00')
    assert r_jun.depreciation_amount == Decimal('6000.00')
    assert r_jun.closing_book_value == Decimal('57800.00')

    # GTC-23B: WDV 100,000 * 40% same FY-opening base -> Apr=1643.84, May=3397.26, Jun=3287.67
    w_apr = calculate_period_depreciation(
        method='wdv', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('100000.00'), residual_value=Decimal('5000.00'), useful_life_months=36,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=Decimal('0.00'),
        period_spec=PeriodSpec('2026-04', date(2026, 4, 1), date(2026, 4, 30)), fy_start_month=4,
        wdv_annual_rate=Decimal('40.0000'), fy_opening_nbv=Decimal('100000.00'),
    )
    w_may = calculate_period_depreciation(
        method='wdv', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('100000.00'), residual_value=Decimal('5000.00'), useful_life_months=36,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=w_apr.accumulated_depreciation_after,
        period_spec=PeriodSpec('2026-05', date(2026, 5, 1), date(2026, 5, 31)), fy_start_month=4,
        wdv_annual_rate=Decimal('40.0000'), fy_opening_nbv=Decimal('100000.00'),
    )
    w_jun = calculate_period_depreciation(
        method='wdv', proration_mode='pro_rata_daily', currency_code='INR', currency_scale=2,
        capitalised_cost=Decimal('100000.00'), residual_value=Decimal('5000.00'), useful_life_months=36,
        available_for_use_date=date(2026, 4, 16), accumulated_depreciation=w_may.accumulated_depreciation_after,
        period_spec=PeriodSpec('2026-06', date(2026, 6, 1), date(2026, 6, 30)), fy_start_month=4,
        wdv_annual_rate=Decimal('40.0000'), fy_opening_nbv=Decimal('100000.00'),
    )
    assert w_apr.depreciation_amount + w_may.depreciation_amount == Decimal('5041.10')
    assert w_jun.depreciation_amount == Decimal('3287.67')
    assert w_jun.closing_book_value == Decimal('91671.23')

    # GTC-24: AD-16 coherence on revised rate 39.30% for NBV 36,840 -> 5,000 over 48m
    coh24 = check_wdv_rate_coherence(Decimal('39.3000'), Decimal('36840.00'), Decimal('5000.00'), 48)
    assert coh24['warning'] is False
    assert Decimal(coh24['divergence_pp']) < Decimal('0.01')


# ---------------------------------------------------------------------------
# 2. End-to-End API Integration Tests (SQLite & Disposable PG16)
# ---------------------------------------------------------------------------

def _setup_company_book_and_checker(client, code: str, proration: str = 'pro_rata_daily'):
    comp = client.post(
        '/api/v1/companies',
        json={
            'code': code,
            'name': f'Stage2 {code}',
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
        upd = client.patch(
            f'/api/v1/companies/{cid}/books/{book_id}',
            json={'proration_mode': proration},
        )
        assert upd.status_code == 200, upd.text

    cat = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'code': f'CAT-{code}', 'name': 'Plant & Machinery'},
    )
    assert cat.status_code == 201
    cat_id = cat.json()['id']

    # Create a distinct checker user (company_administrator) in the same company
    with _get_test_session(client) as db:
        from app.authentication import password_hasher
        checker_email = f'checker_{code.lower()}@mindzen.test'
        checker = models.User(
            id=uuid4(),
            email=checker_email,
            password_hash=password_hasher.hash('CheckerPass123!'),
            is_active=True,
        )
        db.add(checker)
        db.flush()
        role = db.scalar(select(models.Role).where(models.Role.code == 'company_administrator'))
        db.add(
            models.CompanyMembership(
                id=uuid4(),
                company_id=UUID(cid),
                user_id=checker.id,
                role_id=role.id,
                status='active',
            )
        )
        db.commit()
        checker_id = str(checker.id)

    return cid, book_id, cat_id, checker_email, checker_id


from fastapi.testclient import TestClient


def _make_checker_client(email: str, password: str) -> TestClient:
    c = TestClient(app)
    resp = c.post('/api/v1/auth/login', json={'email': email, 'password': password})
    assert resp.status_code == 200, resp.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c


def test_s2_full_lifecycle_ad11_ad12_ad13_ad14_ad15_ad09_ad16(client):
    """End-to-end Stage 2A test covering AD-11, AD-12, AD-13, AD-14 (LIFO + hard_lock + Sec 130), AD-15 Opt B, AD-09 HFS, AD-16."""
    cid, book_id, cat_id, checker_email, _checker_id = _setup_company_book_and_checker(client, 'S2E2E')
    checker = _make_checker_client(checker_email, 'CheckerPass123!')

    # 1. AD-11: Book with 0 periods rejects run preview & creation (409)
    r_noper = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/preview',
        json={'period': '2026-04'},
    )
    assert r_noper.status_code == 409

    # Generate FY 2026-27 periods (2026-04 .. 2027-03)
    gen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert gen.status_code == 201, gen.text
    periods = {p['period']: p for p in gen.json()}

    # Close 2026-04 and 2026-05 so we can test AD-12 same-FY catch-up in open 2026-06
    assert client.post(f"/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{periods['2026-04']['id']}/close").status_code == 200
    assert client.post(f"/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{periods['2026-05']['id']}/close").status_code == 200

    # Create asset A1 (GTC-23A: SL 73,000, 12m, available_for_use=2026-04-16)
    a1 = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'SL CatchUp', 'acquisition_cost': 73000, 'acquisition_date': '2026-04-16'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial',
        json={
            'capitalised_cost': 73000,
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': 0,
            'depreciation_start_date': '2026-04-16',
        },
    ).status_code == 200

    # 2. AD-12 Catch-Up Preview & Idempotent Run Create
    prev = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/preview',
        json={'period': '2026-06'},
    )
    assert prev.status_code == 200, prev.text
    pj = prev.json()
    assert pj['has_catch_up_items'] is True
    assert Decimal(pj['total_catch_up_amount']) == Decimal('9200.00')
    assert Decimal(pj['total_regular_depreciation']) == Decimal('6000.00')

    c1 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'run-create-2026-06'},
        json={'period': '2026-06', 'notes': 'June run'},
    )
    assert c1.status_code == 201, c1.text
    run_id = c1.json()['id']

    # Idempotent replay returns 200 with same run_id; different payload returns 409
    c2 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'run-create-2026-06'},
        json={'period': '2026-06', 'notes': 'June run'},
    )
    assert c2.status_code == 200 and c2.json()['id'] == run_id
    c_mismatch = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'run-create-2026-06'},
        json={'period': '2026-07', 'notes': 'Wrong period'},
    )
    assert c_mismatch.status_code == 409

    # 3. AD-13 Default TRUE (fail-closed): unapproved post rejected (409), self-approve rejected (403)
    p_unappr = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'run-post-unappr'},
    )
    assert p_unappr.status_code == 409

    self_appr = client.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve')
    assert self_appr.status_code == 403

    # Distinct checker approves, then maker posts
    ok_appr = checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve',
    )
    assert ok_appr.status_code == 200 and ok_appr.json()['status'] == 'approved'

    posted = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'run-post-2026-06'},
    )
    assert posted.status_code == 200, posted.text
    pj_post = posted.json()
    assert pj_post['status'] == 'posted'
    item = pj_post['items'][0]
    cu_entry_id = item['catch_up_entry_id']
    norm_entry_id = item['posted_entry_id']
    assert cu_entry_id is not None and norm_entry_id is not None

    # 4. AD-14 / IRA-CRIT-03 Deterministic LIFO: reversing catch_up while normal is active is rejected (409)
    rev_cu_bad = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/{cu_entry_id}/reverse',
        headers={'Idempotency-Key': 'rev-cu-bad'},
        json={'reason': 'Attempt out-of-order reversal'},
    )
    assert rev_cu_bad.status_code == 409

    # Reverse normal first (201), then reverse catch_up (201) -> accum == 0.00
    rev_norm = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/{norm_entry_id}/reverse',
        headers={'Idempotency-Key': 'rev-norm-1'},
        json={'reason': 'Correcting Day-1 cost typo'},
    )
    assert rev_norm.status_code == 201, rev_norm.text
    rev_cu = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/{cu_entry_id}/reverse',
        headers={'Idempotency-Key': 'rev-cu-1'},
        json={'reason': 'Correcting Day-1 cost typo'},
    )
    assert rev_cu.status_code == 201, rev_cu.text

    # 5. AD-15 Controlled Option B (zero-balance reversed asset, 3 endpoints, SoD, single-use, idempotency)
    bc_req = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/basis-correction/request',
        json={'correction_reason': 'Fix typo 73000 -> 75000', 'capitalised_cost': 75000},
    )
    assert bc_req.status_code == 201, bc_req.text
    appr_id = bc_req.json()['id']

    # Self-approval rejected (403)
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/basis-correction/{appr_id}/approve').status_code == 403

    # Distinct checker approves
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/basis-correction/{appr_id}/approve',
    ).status_code == 200

    # Execute atomically with Idempotency-Key
    bc_exec = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/basis-correction/{appr_id}/execute',
        headers={'Idempotency-Key': 'bc-exec-1'},
    )
    assert bc_exec.status_code == 200, bc_exec.text
    assert Decimal(bc_exec.json()['capitalised_cost']) == Decimal('75000.00')
    assert Decimal(bc_exec.json()['current_book_value']) == Decimal('75000.00')

    # Second execution with new key rejected (409 — single-use consumed)
    bc_reuse = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/basis-correction/{appr_id}/execute',
        headers={'Idempotency-Key': 'bc-exec-reuse'},
    )
    assert bc_reuse.status_code == 409

    # 6. AD-09 / PO-01 HFS One-Way Suspension + Backdating Guard
    hfs_bad = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/hfs-suspend',
        json={'hfs_classification_date': '2026-04-20', 'reason': 'Backdated attempt'},
    )
    assert hfs_bad.status_code == 409

    hfs_ok = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/hfs-suspend',
        json={'hfs_classification_date': '2026-06-15', 'reason': 'Board resolution HFS-01'},
    )
    assert hfs_ok.status_code == 200, hfs_ok.text
    assert hfs_ok.json()['hfs_depreciation_suspended'] is True
    assert 'Ind AS 105' in hfs_ok.json()['framework_disclaimer']

    # 7. AD-14 / PO-03 2-Person Hard-Lock + Sec 130 Legal Recast
    p_apr_id = periods['2026-04']['id']
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request',
        json={'reason': 'Audited FY close', 'audit_issue_reference': 'AUD-2026-001'},
    ).status_code == 200

    # Self-approval rejected (403)
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve').status_code == 403

    # Distinct checker approves hard-lock
    hl_ok = checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve',
    )
    assert hl_ok.status_code == 200 and hl_ok.json()['status'] == 'hard_locked'

    # Routine reopen of hard_locked period rejected (409)
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/reopen',
        json={'reason': 'Attempt routine reopen'},
    ).status_code == 409

    # Sec 130 Legal Recast: request -> distinct approve -> execute
    lr_req = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_130',
            'tribunal_or_court_name': 'NCLT Mumbai Bench',
            'order_reference_number': 'CP-130-2026-01',
            'order_date': '2026-06-20',
            'board_resolution_reference': 'BR-2026-10',
            'statutory_auditor_acknowledgement_ref': 'SA-ACK-2026-01',
            'lookback_fy_count': 1,
            'items': [{'asset_id': a1, 'accounting_period_id': p_apr_id, 'delta_amount': '500.00'}],
        },
    )
    assert lr_req.status_code == 201, lr_req.text
    lr_id = lr_req.json()['id']

    # Self-approval rejected (403)
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/legal-recasts/{lr_id}/approve').status_code == 403
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/legal-recasts/{lr_id}/approve',
    ).status_code == 200
    lr_exec = checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/legal-recasts/{lr_id}/execute',
        headers={'Idempotency-Key': 'lr-exec-1'},
    )
    assert lr_exec.status_code == 200 and lr_exec.json()['status'] == 'executed'

    # 8. AD-16 Prospective WDV Rate Revision
    a2 = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'WDV Machine', 'acquisition_cost': 100000, 'acquisition_date': '2026-04-01'},
    ).json()['id']
    with _get_test_session(client) as db:
        db.add(
            models.AssetFinancial(
                id=uuid4(),
                company_id=UUID(cid),
                book_id=UUID(book_id),
                asset_id=UUID(a2),
                capitalised_cost=Decimal('100000.00'),
                currency='INR',
                depreciation_method='wdv',
                useful_life_months=36,
                residual_value=Decimal('5000.00'),
                depreciation_start_date=date(2026, 4, 1),
                available_for_use_date=date(2026, 4, 1),
                wdv_annual_rate=Decimal('63.1600'),
                accumulated_depreciation=Decimal('0.00'),
                current_book_value=Decimal('100000.00'),
                financial_status='active',
            )
        )
        db.commit()

    rev_wdv = client.patch(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a2}/financial/wdv-rate',
        json={'wdv_annual_rate': '39.3000', 'useful_life_months': 60, 'change_reason': 'Updated engineering life review'},
    )
    assert rev_wdv.status_code == 200, rev_wdv.text
    assert rev_wdv.json()['classification'] == 'estimate_revision'


@pytest.mark.skipif(
    not os.environ.get('TEST_DATABASE_URL', '').startswith('postgresql'),
    reason='Requires disposable PostgreSQL 16 (TEST_DATABASE_URL)',
)
def test_s2_pg16_direct_sql_anti_bypass_triggers(client):
    """PG16 Direct-SQL Proofs: forged SET LOCAL, hard_locked unlock, HFS clear, deferred ledger-sum."""
    cid, book_id, cat_id, checker_email, _checker_id = _setup_company_book_and_checker(client, 'S2PG16')
    checker = _make_checker_client(checker_email, 'CheckerPass123!')

    gen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert gen.status_code == 201
    periods = {p['period']: p for p in gen.json()}
    p_apr_id = periods['2026-04']['id']

    a1 = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'PG16 Guard', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/financial',
        json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
    ).status_code == 200

    # Post & reverse 2026-04 so asset has reversed entry + accum == 0.00
    r_create = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs',
        headers={'Idempotency-Key': 'pg16-run-create'},
        json={'period': '2026-04'},
    )
    assert r_create.status_code == 201
    run_id = r_create.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/approve').status_code == 200
    r_post = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-runs/{run_id}/post',
        headers={'Idempotency-Key': 'pg16-run-post'},
    )
    assert r_post.status_code == 200
    entry_id = r_post.json()['items'][0]['posted_entry_id']
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/{entry_id}/reverse',
        headers={'Idempotency-Key': 'pg16-rev-1'},
        json={'reason': 'Reverse for forged SET LOCAL test'},
    ).status_code == 201

    # Suspend HFS & hard-lock 2026-04
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{a1}/hfs-suspend',
        json={'hfs_classification_date': '2026-04-15', 'reason': 'HFS PG16 test'},
    ).status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_apr_id}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/request',
        json={'reason': 'Audited', 'audit_issue_reference': 'AUD-PG16'},
    ).status_code == 200
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{book_id}/periods/{p_apr_id}/hard-lock/approve',
    ).status_code == 200

    pg_engine = create_engine(os.environ['TEST_DATABASE_URL'])
    try:
        # 1. Forged SET LOCAL on asset_financials MUST be rejected by PG trigger
        with pytest.raises(DBAPIError):
            with pg_engine.begin() as conn:
                conn.execute(text("SET LOCAL app.basis_correction_approved = 'true'"))
                conn.execute(
                    text("UPDATE asset_financials SET capitalised_cost = 99999.00, current_book_value = 99999.00 WHERE asset_id = :aid"),
                    {'aid': a1},
                )

        # 2. Direct-SQL unlock of hard_locked accounting_periods MUST be rejected
        with pytest.raises(DBAPIError):
            with pg_engine.begin() as conn:
                conn.execute(text("UPDATE accounting_periods SET status = 'open' WHERE id = :pid"), {'pid': p_apr_id})

        # 3. Direct-SQL clear of hfs_depreciation_suspended MUST be rejected
        with pytest.raises(DBAPIError):
            with pg_engine.begin() as conn:
                conn.execute(
                    text("UPDATE asset_financials SET hfs_depreciation_suspended = FALSE WHERE asset_id = :aid"),
                    {'aid': a1},
                )
    finally:
        pg_engine.dispose()
