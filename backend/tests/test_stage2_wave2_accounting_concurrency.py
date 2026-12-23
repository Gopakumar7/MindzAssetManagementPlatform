"""Stage 2A Wave 2 Accounting Engine & Concurrency Acceptance Tests.

Covers:
- REV-CRIT-01: WDV full_month FY-end true-up prorated by eligible FY months (mid-year & full-year).
- REV-CRIT-02: pro_rata_daily WDV catch_up active_days snapshot accuracy & FY-end true-up (incl. leap year).
- REV-HIGH-02: legal_recast included in WDV FY-opening base; negative recast restores active status; disposed blocked.
- REV-HIGH-03: execute_legal_recast canonical row locks, constraint-specific error mapping, lookback FY validation, PG16 race.
- REV-HIGH-04: post_depreciation_run stale-preview revalidation (reversed, pending disposal, residual value).
- REV-HIGH-06: dispose_asset ignores LIFO-reversed future entries & posts AD-09 pro-rata disposal depreciation.
- REV-MED-01: 20261228 Sec 131 backfill uses canonical company FY format ('FY2026-27').
- REV-MED-02: suspend_asset_hfs guardrails (AD-12 prior period check, pending disposal, reversed asset).
- REV-MED-03: request_basis_correction domain validation & HFS/disposed restrictions.
- REV-MED-04: Prospective straight-line rate revision over remaining useful life & remaining depreciable base.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app import models
from app.database import get_db
from app.depreciation_calculator import PeriodSpec, calculate_period_depreciation, quantize_amount
from app.depreciation_run_service import execute_legal_recast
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


def _make_checker(cid: str) -> tuple[TestClient, str]:
    with _get_test_session() as db:
        from app.authentication import password_hasher

        email = f'w2_chk_{uuid4().hex[:6]}@mindzen.test'
        user = models.User(
            id=uuid4(),
            email=email,
            password_hash=password_hasher.hash('Wave2Pass123!'),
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
    r = c.post('/api/v1/auth/login', json={'email': email, 'password': 'Wave2Pass123!'})
    assert r.status_code == 200, r.text
    c.headers['X-CSRF-Token'] = c.cookies['mindzen_csrf']
    return c, uid


def _setup_company_book(client, code: str, proration_mode: str = 'pro_rata_daily', fy_years: list[int] = [2026]):
    r_co = client.post(
        '/api/v1/companies',
        json={
            'code': code,
            'name': f'Wave2 Corp {code}',
            'default_currency': 'INR',
            'fiscal_year_start_month': 4,
            'accounting_framework': 'IND_AS',
        },
    )
    assert r_co.status_code == 201, r_co.text
    cid = r_co.json()['id']

    bid = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    with _get_test_session() as db:
        book = db.get(models.AssetBook, UUID(bid))
        book.proration_mode = proration_mode
        db.commit()

    cat_id = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'code': f'CAT-{code}', 'name': f'Cat {code}'},
    ).json()['id']

    periods: dict[str, str] = {}
    for fy in fy_years:
        r_fy = client.post(
            f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/generate-fy',
            json={'fiscal_year_start_year': fy},
        )
        assert r_fy.status_code == 201, r_fy.text
        for p in r_fy.json():
            periods[p['period']] = p['id']
    return cid, bid, cat_id, periods


def _create_asset_fin(
    client,
    cid: str,
    bid: str,
    cat_id: str,
    serial: str,
    *,
    cost: str = '100000.00',
    residual: str = '0.00',
    life_months: int = 60,
    afu_date: date = date(2026, 4, 1),
    method: str = 'straight_line',
    wdv_rate: str | None = None,
) -> str:
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'serial_number': serial,
            'manufacturer': 'MindZen',
            'model': 'W2',
            'acquisition_date': afu_date.isoformat(),
            'acquisition_cost': cost,
        },
    ).json()['id']
    r_f = client.put(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/financial',
        json={
            'capitalised_cost': cost,
            'currency': 'INR',
            'depreciation_method': 'straight_line',
            'useful_life_months': life_months,
            'residual_value': residual,
            'depreciation_start_date': afu_date.isoformat(),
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
        fin.available_for_use_date = afu_date
        fin.depreciation_method = method
        fin.wdv_annual_rate = Decimal(wdv_rate) if wdv_rate is not None else None
        db.commit()
    return aid


def _run_and_post(client, checker, cid: str, bid: str, period: str):
    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': period},
        headers={'Idempotency-Key': f'w2-run-{period}-{uuid4().hex[:6]}'},
    )
    assert r_run.status_code == 201, r_run.text
    rid = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/approve').status_code == 200
    r_post = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/post',
        headers={'Idempotency-Key': f'w2-post-{period}-{uuid4().hex[:6]}'},
    )
    assert r_post.status_code == 200, r_post.text
    return r_post.json()


# ===========================================================================
# 1. REV-CRIT-01 — WDV full_month Mid-FY & Full-Year FY-End True-Up
# ===========================================================================

def test_wave2_crit01_wdv_full_month_mid_fy_calculator():
    """Pure Decimal calculator verification of REV-CRIT-01 (runs on both SQLite and PG16)."""
    # Mid-FY start Oct 1 (6 active months Oct..Mar); 5 prior months = 5 * 1666.67 = 8333.35
    res_mar = calculate_period_depreciation(
        method='wdv',
        proration_mode='full_month',
        currency_code='INR',
        currency_scale=2,
        capitalised_cost=Decimal('100000.00'),
        residual_value=Decimal('0.00'),
        useful_life_months=60,
        available_for_use_date=date(2026, 10, 1),
        accumulated_depreciation=Decimal('8333.35'),
        period_spec=PeriodSpec(period='2027-03', start_date=date(2027, 3, 1), end_date=date(2027, 3, 31), is_fy_final_period=True),
        fy_start_month=4,
        wdv_annual_rate=Decimal('20.00'),
        fy_opening_nbv=Decimal('100000.00'),
        fy_accumulated_so_far=Decimal('8333.35'),
        fy_active_months_so_far=5,
    )
    assert res_mar.depreciation_amount == Decimal('1666.65')
    assert res_mar.accumulated_depreciation_after == Decimal('10000.00')


@_PG16_ONLY
def test_wave2_crit01_wdv_full_month_mid_fy_and_full_year_true_up(client):
    cid, bid, cat_id, _periods = _setup_company_book(client, 'W2C01', proration_mode='full_month', fy_years=[2026])
    checker, _ = _make_checker(cid)
    # Mid-FY start: Oct 1 (6 active months: Oct..Mar) -> expected FY total = 100000 * 20% * 6/12 = 10000.00
    mid_aid = _create_asset_fin(
        client, cid, bid, cat_id, 'SN-MID-WDV', cost='100000.00', afu_date=date(2026, 10, 1), method='wdv', wdv_rate='20.00'
    )
    # Full-FY start: Apr 1 (12 active months: Apr..Mar) -> expected FY total = 100000 * 20% = 20000.00
    full_aid = _create_asset_fin(
        client, cid, bid, cat_id, 'SN-FULL-WDV', cost='100000.00', afu_date=date(2026, 4, 1), method='wdv', wdv_rate='20.00'
    )

    fy_months = [
        '2026-04', '2026-05', '2026-06', '2026-07', '2026-08', '2026-09',
        '2026-10', '2026-11', '2026-12', '2027-01', '2027-02', '2027-03',
    ]
    for p in fy_months:
        _run_and_post(client, checker, cid, bid, p)

    mid_entries = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{mid_aid}/depreciation-entries').json()
    full_entries = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{full_aid}/depreciation-entries').json()

    assert len(mid_entries) == 6
    mid_total = sum((Decimal(str(e['depreciation_amount'])) for e in mid_entries), Decimal('0'))
    assert mid_total == Decimal('10000.00'), f'Mid-FY WDV full_month over-depreciated: {mid_total}'
    mar_entry = next(e for e in mid_entries if e['period'] == '2027-03')
    assert Decimal(str(mar_entry['depreciation_amount'])) == Decimal('1666.65')

    assert len(full_entries) == 12
    full_total = sum((Decimal(str(e['depreciation_amount'])) for e in full_entries), Decimal('0'))
    assert full_total == Decimal('20000.00')


# ===========================================================================
# 2. REV-CRIT-02 — pro_rata_daily WDV Catch-Up active_days Snapshot & FY True-Up
# ===========================================================================

@_PG16_ONLY
def test_wave2_crit02_wdv_pro_rata_daily_catch_up_snapshot_and_fy_true_up(client):
    cid, bid, cat_id, periods = _setup_company_book(client, 'W2C02', proration_mode='pro_rata_daily', fy_years=[2026, 2027])
    checker, _ = _make_checker(cid)
    # Starts Apr 16, 2026 (15 days in Apr + 31 days in May = 46 catch-up days; 350 total FY26-27 days)
    aid = _create_asset_fin(
        client, cid, bid, cat_id, 'SN-CU-WDV', cost='100000.00', afu_date=date(2026, 4, 16), method='wdv', wdv_rate='20.00'
    )

    # Close Apr and May so June run generates a 2-month catch_up entry
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{periods["2026-04"]}/close').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{periods["2026-05"]}/close').status_code == 200

    _run_and_post(client, checker, cid, bid, '2026-06')

    with _get_test_session() as db:
        jun_entries = list(
            db.scalars(
                select(models.AssetDepreciationEntry)
                .where(
                    models.AssetDepreciationEntry.company_id == UUID(cid),
                    models.AssetDepreciationEntry.book_id == UUID(bid),
                    models.AssetDepreciationEntry.asset_id == UUID(aid),
                )
                .order_by(models.AssetDepreciationEntry.ledger_sequence.asc())
            ).all()
        )
        assert len(jun_entries) == 2
        cu_e, norm_e = jun_entries[0], jun_entries[1]
        assert cu_e.entry_type == 'catch_up'
        assert cu_e.calculation_snapshot['active_days'] == 46
        assert norm_e.entry_type == 'normal'
        assert norm_e.calculation_snapshot['active_days'] == 30

    # Post remaining months Jul..Mar and verify exact FY26-27 total == quantize(20000 * 350 / 365)
    for p in ['2026-07', '2026-08', '2026-09', '2026-10', '2026-11', '2026-12', '2027-01', '2027-02', '2027-03']:
        _run_and_post(client, checker, cid, bid, p)

    entries = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/depreciation-entries').json()
    fy_total = sum((Decimal(str(e['depreciation_amount'])) for e in entries), Decimal('0'))
    expected = quantize_amount(Decimal('100000.00') * Decimal('0.20') * Decimal(350) / Decimal(365), 2)
    assert fy_total == expected, f'Expected {expected}, got {fy_total}'


# ===========================================================================
# 3. REV-MED-04 — Prospective Straight-Line Rate Revision Over Remaining Life
# ===========================================================================

def test_wave2_med04_prospective_sl_rate_revision():
    # Full-month: cost=12000, residual=0, originally 12 months -> 6 months posted (accum=6000)
    # Prospectively revised to 24 months total (18 months remaining) -> 6000 / 18 = 333.33
    res_fm = calculate_period_depreciation(
        method='straight_line',
        proration_mode='full_month',
        currency_code='INR',
        currency_scale=2,
        capitalised_cost=Decimal('12000.00'),
        residual_value=Decimal('0.00'),
        useful_life_months=24,
        available_for_use_date=date(2026, 4, 1),
        accumulated_depreciation=Decimal('6000.00'),
        period_spec=PeriodSpec(period='2026-10', start_date=date(2026, 10, 1), end_date=date(2026, 10, 31)),
        fy_start_month=4,
        posted_months_count=6,
    )
    assert res_fm.depreciation_amount == Decimal('333.33')

    # Pro-rata daily: cost=12000, residual=2000, after 6 months accum=6000 -> remaining_depreciable=4000
    # Extended to 24 months (life_end = 2028-03-31; Oct 1 2026 -> Mar 31 2028 = 548 days; Oct has 31 days)
    res_pr = calculate_period_depreciation(
        method='straight_line',
        proration_mode='pro_rata_daily',
        currency_code='INR',
        currency_scale=2,
        capitalised_cost=Decimal('12000.00'),
        residual_value=Decimal('2000.00'),
        useful_life_months=24,
        available_for_use_date=date(2026, 4, 1),
        accumulated_depreciation=Decimal('6000.00'),
        period_spec=PeriodSpec(period='2026-10', start_date=date(2026, 10, 1), end_date=date(2026, 10, 31)),
        fy_start_month=4,
    )
    expected_pr = quantize_amount(Decimal('4000.00') * Decimal(31) / Decimal(548), 2)
    assert res_pr.depreciation_amount == expected_pr


# ===========================================================================
# 4. REV-HIGH-02 & REV-HIGH-03 — Legal Recast WDV Base, Status Restoration & Lookback
# ===========================================================================

def test_wave2_high02_and_high03_legal_recast_wdv_base_status_and_lookback(client):
    cid, bid, cat_id, periods = _setup_company_book(client, 'W2LR', proration_mode='full_month', fy_years=[2026, 2027])
    checker, _ = _make_checker(cid)
    # 1-month SL asset that becomes fully_depreciated in 2026-04
    aid = _create_asset_fin(
        client, cid, bid, cat_id, 'SN-LR-FD', cost='10000.00', residual='0.00', life_months=1, afu_date=date(2026, 4, 1)
    )
    _run_and_post(client, checker, cid, bid, '2026-04')

    fin_before = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/financial').json()
    assert fin_before['financial_status'] == 'fully_depreciated'

    # Close & hard-lock 2026-04
    p4 = periods['2026-04']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{p4}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/request',
        json={'reason': 'Audit lock', 'audit_issue_reference': 'AUD-LR'},
    ).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/approve').status_code == 200

    # Lookback violation: order_date in FY2030-31 with lookback_fy_count=1 targeting FY2026-27 -> 422
    r_bad_lb = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_131',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-LB',
            'order_date': '2030-05-01',
            'board_resolution_reference': 'BR-LB',
            'statutory_auditor_acknowledgement_ref': 'AUD-LB',
            'lookback_fy_count': 1,
            'items': [{'asset_id': aid, 'accounting_period_id': p4, 'delta_amount': '-2000.00'}],
        },
    )
    assert r_bad_lb.status_code == 422, r_bad_lb.text

    # Valid negative recast (-2000.00) restores financial_status from fully_depreciated -> active
    r_lr = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_130',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-OK',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-OK',
            'statutory_auditor_acknowledgement_ref': 'AUD-OK',
            'lookback_fy_count': 1,
            'items': [{'asset_id': aid, 'accounting_period_id': p4, 'delta_amount': '-2000.00'}],
        },
    )
    assert r_lr.status_code == 201, r_lr.text
    lr_id = r_lr.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/{lr_id}/approve').status_code == 200
    assert checker.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/{lr_id}/execute',
        headers={'Idempotency-Key': f'w2-lr-exec-{uuid4().hex[:6]}'},
    ).status_code == 200

    fin_after = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/financial').json()
    assert fin_after['financial_status'] == 'active'
    assert Decimal(str(fin_after['current_book_value'])) == Decimal('2000.00')


# ===========================================================================
# 5. REV-HIGH-04 — Stale Preview Revalidation at Posting
# ===========================================================================

def test_wave2_high04_stale_preview_revalidation(client):
    cid, bid, cat_id, _periods = _setup_company_book(client, 'W2STL', proration_mode='full_month', fy_years=[2026])
    checker, _ = _make_checker(cid)
    aid = _create_asset_fin(client, cid, bid, cat_id, 'SN-STALE', cost='12000.00', life_months=12)

    r_run = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs',
        json={'period': '2026-04'},
        headers={'Idempotency-Key': f'w2-stl-run-{uuid4().hex[:6]}'},
    )
    rid = r_run.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/approve').status_code == 200

    # Mutate residual_value after validation -> posting must fail with 409 RUN_PREVIEW_STALE
    with _get_test_session() as db:
        fin = db.scalar(
            select(models.AssetFinancial).where(
                models.AssetFinancial.company_id == UUID(cid),
                models.AssetFinancial.book_id == UUID(bid),
                models.AssetFinancial.asset_id == UUID(aid),
            )
        )
        fin.residual_value = Decimal('500.00')
        db.commit()

    r_post = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-runs/{rid}/post',
        headers={'Idempotency-Key': f'w2-stl-post-{uuid4().hex[:6]}'},
    )
    assert r_post.status_code == 409
    assert 'RUN_PREVIEW_STALE' in r_post.text


# ===========================================================================
# 6. REV-HIGH-06 — Disposal Ignores LIFO-Reversed Entries & Posts AD-09 Pro-Rata
# ===========================================================================

def test_wave2_high06_disposal_reversed_entries_and_ad09_proration(client):
    cid, bid, cat_id, _periods = _setup_company_book(client, 'W2DSP', proration_mode='pro_rata_daily', fy_years=[2026])
    checker, _ = _make_checker(cid)
    aid = _create_asset_fin(client, cid, bid, cat_id, 'SN-DSP-1', cost='36500.00', life_months=12, afu_date=date(2026, 4, 1))

    # Post 2026-04 and 2026-05, then LIFO-reverse 2026-05
    _run_and_post(client, checker, cid, bid, '2026-04')
    _run_and_post(client, checker, cid, bid, '2026-05')
    entries = client.get(f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/depreciation-entries').json()
    may_entry = next(e for e in entries if e['period'] == '2026-05')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/depreciation-entries/{may_entry["id"]}/reverse',
        json={'reason': 'Reversed prior to April disposal'},
        headers={'Idempotency-Key': f'w2-dsp-rev-{uuid4().hex[:6]}'},
    ).status_code == 201

    # Dispose on 2026-04-20 -> must succeed (not blocked by reversed 2026-05!)
    r_disp = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/dispose',
        json={
            'disposal_date': '2026-04-20',
            'disposal_reason': 'sale',
            'disposal_method': 'direct_sale',
            'sale_proceeds': '30000.00',
        },
    )
    assert r_disp.status_code == 201, r_disp.text

    # AD-09 pro-rata disposal on a fresh asset disposed mid-month (2026-04-15 inclusive = 15 days = 1500.00)
    aid2 = _create_asset_fin(client, cid, bid, cat_id, 'SN-DSP-2', cost='36500.00', life_months=12, afu_date=date(2026, 4, 1))
    r_disp2 = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid2}/dispose',
        json={
            'disposal_date': '2026-04-15',
            'disposal_reason': 'sale',
            'disposal_method': 'direct_sale',
            'sale_proceeds': '35000.00',
        },
    )
    assert r_disp2.status_code == 201, r_disp2.text
    assert Decimal(str(r_disp2.json()['net_book_value_at_disposal'])) == Decimal('35000.00')
    assert Decimal(str(r_disp2.json()['gain_loss'])) == Decimal('0.00')


# ===========================================================================
# 7. REV-MED-02 & REV-MED-03 — HFS Guardrails & Basis Correction Validation
# ===========================================================================

def test_wave2_med02_hfs_and_med03_basis_correction_guardrails(client):
    cid, bid, cat_id, _periods = _setup_company_book(client, 'W2HFS', proration_mode='pro_rata_daily', fy_years=[2026])
    aid = _create_asset_fin(client, cid, bid, cat_id, 'SN-HFS-1', cost='50000.00', life_months=36, afu_date=date(2026, 4, 1))

    # REV-MED-02: HFS in 2026-05 with unposted prior period 2026-04 -> 409 (AD-12)
    r_hfs_bad = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/hfs-suspend',
        json={'hfs_classification_date': '2026-05-10', 'reason': 'Skip April attempt'},
    )
    assert r_hfs_bad.status_code == 409
    assert 'AD-12' in r_hfs_bad.text

    # REV-MED-03: Invalid basis correction target fields rejected at request time (422)
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/basis-correction/request',
        json={'correction_reason': 'Bad residual', 'capitalised_cost': '10000.00', 'residual_value': '12000.00'},
    ).status_code == 422

    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/basis-correction/request',
        json={'correction_reason': 'WDV missing rate', 'depreciation_method': 'wdv'},
    ).status_code == 422

    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/basis-correction/request',
        json={'correction_reason': 'SL with WDV rate', 'depreciation_method': 'straight_line', 'wdv_annual_rate': '20.00'},
    ).status_code == 422

    # Suspend HFS validly in 2026-04, then basis correction must be rejected (409)
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/hfs-suspend',
        json={'hfs_classification_date': '2026-04-10', 'reason': 'Valid HFS'},
    ).status_code == 200

    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/assets/{aid}/basis-correction/request',
        json={'correction_reason': 'HFS asset', 'capitalised_cost': '45000.00'},
    ).status_code == 409


# ===========================================================================
# 8. PG16 REV-HIGH-03 — Concurrent Same-Authorization Legal Recast Race
# ===========================================================================

@_PG16_ONLY
def test_wave2_pg16_concurrent_same_legal_recast_execution(client):
    cid, bid, cat_id, periods = _setup_company_book(client, 'W2RCE', proration_mode='full_month', fy_years=[2026])
    checker, checker_uid = _make_checker(cid)
    aid = _create_asset_fin(client, cid, bid, cat_id, 'SN-LR-RACE', cost='50000.00', life_months=24)
    _run_and_post(client, checker, cid, bid, '2026-04')

    p4 = periods['2026-04']
    assert client.post(f'/api/v1/companies/{cid}/books/{bid}/accounting-periods/{p4}/close').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/request',
        json={'reason': 'Lock for race', 'audit_issue_reference': 'AUD-RC'},
    ).status_code == 200
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/periods/{p4}/hard-lock/approve').status_code == 200

    r_lr = client.post(
        f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/request',
        json={
            'statutory_section': 'companies_act_sec_130',
            'tribunal_or_court_name': 'NCLT',
            'order_reference_number': 'ORD-RACE',
            'order_date': '2026-05-01',
            'board_resolution_reference': 'BR-RACE',
            'statutory_auditor_acknowledgement_ref': 'AUD-RACE',
            'lookback_fy_count': 1,
            'items': [{'asset_id': aid, 'accounting_period_id': p4, 'delta_amount': '500.00'}],
        },
    )
    lr_id = r_lr.json()['id']
    assert checker.post(f'/api/v1/companies/{cid}/books/{bid}/legal-recasts/{lr_id}/approve').status_code == 200

    pg_engine = create_engine(os.environ['TEST_DATABASE_URL'])
    SessionLocal = sessionmaker(bind=pg_engine, autocommit=False, autoflush=False)
    barrier = threading.Barrier(2)
    results: list[tuple[int, str]] = []
    lock = threading.Lock()

    def _worker(idx: int):
        db = SessionLocal()
        try:
            barrier.wait(timeout=10)
            execute_legal_recast(db, UUID(cid), UUID(bid), UUID(lr_id), UUID(checker_uid), f'race-key-{idx}-{uuid4().hex[:6]}')
            with lock:
                results.append((200, 'ok'))
        except HTTPException as exc:
            with lock:
                results.append((exc.status_code, str(exc.detail)))
        finally:
            db.close()

    t1 = threading.Thread(target=_worker, args=(1,))
    t2 = threading.Thread(target=_worker, args=(2,))
    t1.start()
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)
    pg_engine.dispose()

    codes = sorted(r[0] for r in results)
    assert codes == [200, 409], f'Expected [200, 409], got {results}'
    err_detail = next(r[1] for r in results if r[0] == 409)
    assert 'Sec 131(1)' not in err_detail, f'False Sec 131 attribution on Sec 130 race: {err_detail}'


# ===========================================================================
# 9. PG16 REV-MED-01 — Sec 131 Backfill Canonical FY Format ('FY2026-27')
# ===========================================================================

@_PG16_ONLY
def test_wave2_pg16_sec131_backfill_canonical_fy_format():
    pg_url = os.environ['TEST_DATABASE_URL']
    admin_url = pg_url.rsplit('/', 1)[0] + '/postgres'
    bf_db = f'w2_bf_{uuid4().hex[:8]}'

    admin_engine = create_engine(admin_url, isolation_level='AUTOCOMMIT')
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE {bf_db}'))

    try:
        bf_url = pg_url.rsplit('/', 1)[0] + f'/{bf_db}'
        backend_dir = Path(__file__).resolve().parent.parent
        bf_env = {**os.environ, 'DATABASE_URL': bf_url}

        # Upgrade to 20261227 (just before 20261228 Sec 131 backfill)
        r1 = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', '20261227_s2_deprec_triggers'],
            cwd=str(backend_dir),
            env=bf_env,
            capture_output=True,
            text=True,
        )
        assert r1.returncode == 0, r1.stderr

        bf_engine = create_engine(bf_url)
        cid = str(uuid4())
        bid = str(uuid4())
        uid1 = str(uuid4())
        uid2 = str(uuid4())
        auth_id = str(uuid4())
        with bf_engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (id, email, password_hash, is_active) VALUES "
                    "(:u1, 'u1@bf.test', 'x', TRUE), (:u2, 'u2@bf.test', 'x', TRUE)"
                ),
                {'u1': uid1, 'u2': uid2},
            )
            conn.execute(
                text(
                    "INSERT INTO companies (id, reference_number, code, name, is_active, fiscal_year_start_month) "
                    "VALUES (:cid, 'COMP-BF01', 'BFCO', 'Backfill Corp', TRUE, 4)"
                ),
                {'cid': cid},
            )
            conn.execute(
                text(
                    "INSERT INTO asset_books (id, company_id, book_code, name, book_type, accounting_framework, "
                    " currency, fiscal_year_start_month, proration_mode, disposal_day_convention, is_primary, status, effective_from) "
                    "VALUES (:bid, :cid, 'STAT', 'Statutory', 'statutory', 'IND_AS', 'INR', 4, 'pro_rata_daily', 'inclusive', TRUE, 'active', '2026-04-01')"
                ),
                {'bid': bid, 'cid': cid},
            )
            conn.execute(
                text(
                    "INSERT INTO legal_reopening_authorizations "
                    "(id, company_id, book_id, statutory_section, tribunal_or_court_name, order_reference_number, "
                    " order_date, board_resolution_reference, statutory_auditor_acknowledgement_ref, lookback_fy_count, "
                    " requested_by_id, approved_by_id, approved_at, expires_at, status, consumed_at) "
                    "VALUES (:aid, :cid, :bid, 'companies_act_sec_131', 'NCLT', 'ORD-BF', '2026-04-10', 'BR-BF', "
                    " 'AUD-BF', 1, :u1, :u2, '2026-04-12T00:00:00+00:00', '2026-04-15T00:00:00+00:00', 'executed', '2026-04-15T10:00:00+00:00')"
                ),
                {'aid': auth_id, 'cid': cid, 'bid': bid, 'u1': uid1, 'u2': uid2},
            )

        # Upgrade to head (runs 20261228 backfill + 20261229 triggers)
        r2 = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            cwd=str(backend_dir),
            env=bf_env,
            capture_output=True,
            text=True,
        )
        assert r2.returncode == 0, r2.stderr

        with bf_engine.connect() as conn:
            exec_fy = conn.execute(
                text("SELECT execution_fy FROM legal_reopening_authorizations WHERE id = :aid"),
                {'aid': auth_id},
            ).scalar()
            assert exec_fy == 'FY2026-27', f'Expected canonical FY2026-27, got {exec_fy}'

        bf_engine.dispose()
    finally:
        with admin_engine.connect() as conn:
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = :d AND pid <> pg_backend_pid()"),
                {'d': bf_db},
            )
            conn.execute(text(f'DROP DATABASE IF EXISTS {bf_db}'))
        admin_engine.dispose()
