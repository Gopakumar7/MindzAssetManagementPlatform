"""Fixed Asset Phase FA-1: Foundation, Policies & Core Controls Tests (SQLite + Disposable PG16)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import threading
from uuid import UUID, uuid4

from fastapi import HTTPException
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app import audit, models
from app.authentication import password_hasher
from app.finance_service import (
    _calculate_period_depreciation,
    activate_category_policy_version,
    assert_period_open,
    close_accounting_period,
    create_category_policy_version,
    dispose_asset,
    generate_fiscal_year_periods,
    post_batch_depreciation,
    post_single_depreciation,
    update_financial_profile,
)
from app.schemas import (
    AssetCategoryFinancialPolicyVersionCreate,
    AssetDisposalCreate,
    AssetFinancialUpdate,
)
from app.security_seed import seed_security_defaults


def _create_company_and_category(client, code: str):
    comp = client.post('/api/v1/companies', json={'code': code, 'name': f'FA1 Co {code}'})
    assert comp.status_code == 201, comp.text
    cid = comp.json()['id']
    cat = client.post(f'/api/v1/companies/{cid}/categories', json={'code': f'CAT-{code}', 'name': f'Laptops {code}'})
    assert cat.status_code == 201, cat.text
    book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    return cid, cat.json()['id'], book_id


def _login_as(client, email: str, password: str):
    res = client.post('/api/v1/auth/login', json={'email': email, 'password': password})
    assert res.status_code == 200, res.text
    client.headers['X-CSRF-Token'] = res.cookies['mindzen_csrf']


def _create_company_user(db_session, company_id: UUID, email: str, role_code: str, site_ids: list[UUID] | None = None):
    role = db_session.scalar(select(models.Role).where(models.Role.scope == 'company', models.Role.code == role_code))
    assert role is not None
    user = models.User(
        email=email,
        password_hash=password_hasher.hash('Valid-Pass-123!'),
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()
    membership = models.CompanyMembership(
        company_id=company_id,
        user_id=user.id,
        role_id=role.id,
        status='active',
    )
    db_session.add(membership)
    db_session.flush()
    if site_ids:
        for sid in site_ids:
            db_session.add(
                models.CompanyMembershipScope(
                    company_id=company_id,
                    membership_id=membership.id,
                    site_id=sid,
                )
            )
    db_session.commit()
    return user


# ===========================================================================
# SQLite Tests
# ===========================================================================

def test_fa1_company_financial_defaults_and_settings_validation(client):
    cid, _, _ = _create_company_and_category(client, 'FA1DEF')

    comp_res = client.get('/api/v1/companies')
    assert comp_res.status_code == 200
    comp = next(c for c in comp_res.json() if c['id'] == cid)
    assert comp['fiscal_year_start_month'] == 4
    assert comp['depreciation_proration_mode'] == 'full_month'
    assert comp['require_disposal_approval'] is False

    settings_res = client.get(f'/api/v1/companies/{cid}/settings')
    assert settings_res.status_code == 200
    assert settings_res.json()['fiscal_year_start_month'] == 4
    assert settings_res.json()['depreciation_proration_mode'] == 'full_month'
    assert settings_res.json()['require_disposal_approval'] is False

    # Valid update
    upd = client.put(
        f'/api/v1/companies/{cid}/settings',
        json={
            'fiscal_year_start_month': 1,
            'depreciation_proration_mode': 'pro_rata_daily',
            'require_disposal_approval': True,
            'reason': 'Align fiscal calendar to calendar year for subsidiary',
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()['fiscal_year_start_month'] == 1
    assert upd.json()['depreciation_proration_mode'] == 'pro_rata_daily'
    assert upd.json()['require_disposal_approval'] is True

    # Invalid fiscal year month and proration mode rejected
    bad_month = client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'fiscal_year_start_month': 13, 'reason': 'Invalid month test case'},
    )
    assert bad_month.status_code == 422

    bad_mode = client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'depreciation_proration_mode': 'weekly', 'reason': 'Invalid proration mode test'},
    )
    assert bad_mode.status_code == 422


def test_fa1_accounting_period_generation_close_reopen_and_existence_policy(client):
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1PER')
    asset = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'model': 'ThinkPad X1',
            'acquisition_date': '2026-03-01',
            'acquisition_cost': 12000.00,
        },
    ).json()
    aid = asset['id']

    cfg = client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={
            'capitalised_cost': 12000.00,
            'useful_life_months': 12,
            'residual_value': 0.00,
            'depreciation_start_date': '2026-03-01',
        },
    )
    assert cfg.status_code == 200

    # Before generating periods: legacy behavior preserved (posting succeeds)
    legacy_post = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2026-03', 'notes': 'Legacy pre-period posting'},
    )
    assert legacy_post.status_code == 201

    # Generate FY2026-27 (Apr 2026 .. Mar 2027)
    gen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert gen.status_code == 201, gen.text
    periods = gen.json()
    assert len(periods) == 12
    assert periods[0]['fiscal_year_label'] == 'FY2026-27'
    assert periods[0]['period'] == '2026-04'
    assert periods[-1]['period'] == '2027-03'
    assert all(p['status'] == 'open' for p in periods)

    # Duplicate FY generation rejected with 409
    dup = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert dup.status_code == 409

    # Existence policy: once periods exist, posting to non-existent period 2027-04 is blocked (409)
    missing_period = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2027-04'},
    )
    assert missing_period.status_code == 409
    assert 'does not exist' in missing_period.json()['detail']

    # Close 2026-04
    apr_id = periods[0]['id']
    cls = client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{apr_id}/close')
    assert cls.status_code == 200
    assert cls.json()['status'] == 'closed'
    assert cls.json()['closed_by_id'] is not None

    # Closed period blocks single depreciation, batch depreciation, and disposal in 2026-04
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2026-04'},
    ).status_code == 409
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/batch',
        json={'period': '2026-04'},
    ).status_code == 409
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/dispose',
        json={
            'disposal_date': '2026-04-15',
            'disposal_reason': 'sale',
            'disposal_method': 'direct_sale',
            'sale_proceeds': 5000.00,
        },
    ).status_code == 409

    # Reopen requires non-blank reason
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{apr_id}/reopen',
        json={'reason': '   '},
    ).status_code == 422

    # Valid reopen restores posting
    reopen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{apr_id}/reopen',
        json={'reason': 'Late vendor invoice adjustment approved by controller'},
    )
    assert reopen.status_code == 200
    assert reopen.json()['status'] == 'open'
    assert reopen.json()['reopen_reason'] == 'Late vendor invoice adjustment approved by controller'

    post_after_reopen = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2026-04'},
    )
    assert post_after_reopen.status_code == 201


def test_fa1_accounting_period_authorization_and_company_isolation(client, db_session):
    cid1, _, book1 = _create_company_and_category(client, 'FA1AU1')
    cid2, _, book2 = _create_company_and_category(client, 'FA1AU2')

    gen1 = client.post(f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026})
    assert gen1.status_code == 201
    p1_id = gen1.json()[0]['id']

    # Cross-company close returns 404
    assert client.post(f'/api/v1/companies/{cid2}/books/{book2}/accounting-periods/{p1_id}/close').status_code == 404

    # asset_manager does NOT hold finance.period.manage or finance.period.close -> 403
    _create_company_user(db_session, UUID(cid1), 'fa1-am@example.invalid', 'asset_manager')
    _login_as(client, 'fa1-am@example.invalid', 'Valid-Pass-123!')

    assert client.get(f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2027},
    ).status_code == 403
    assert client.post(f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods/{p1_id}/close').status_code == 403

    # company_administrator has finance.period.close -> 200
    _create_company_user(db_session, UUID(cid1), 'fa1-ca@example.invalid', 'company_administrator')
    _login_as(client, 'fa1-ca@example.invalid', 'Valid-Pass-123!')
    assert client.post(f'/api/v1/companies/{cid1}/books/{book1}/accounting-periods/{p1_id}/close').status_code == 200


def test_fa1_category_financial_policy_crud_boundaries_constraints_and_isolation(client, db_session):
    cid1, cat1, book1 = _create_company_and_category(client, 'FA1P1')
    cid2, _, book2 = _create_company_and_category(client, 'FA1P2')

    # Unconfigured returns 404
    assert client.get(f'/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}').status_code == 404

    # Create draft policy version with approved defaults + optional GL codes, then activate by distinct approver
    v1_res = client.post(
        f'/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}/versions',
        json={
            'effective_from': '2026-04-01',
            'is_fixed_asset_class': True,
            'depreciation_method': 'wdv',
            'useful_life_months': 36,
            'residual_value_percent': '5.00',
            'capitalization_threshold': '5000.00',
            'wdv_annual_rate': '63.1600',
            'asset_gl_code': '150100',
            'accum_depr_gl_code': '150199',
            'depr_expense_gl_code': '620100',
        },
    )
    assert v1_res.status_code == 201, v1_res.text
    _create_company_user(db_session, UUID(cid1), 'fa1-p1-appr@example.invalid', 'company_administrator')
    _login_as(client, 'fa1-p1-appr@example.invalid', 'Valid-Pass-123!')
    act_res = client.post(
        f"/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}/versions/{v1_res.json()['id']}/activate"
    )
    assert act_res.status_code == 200, act_res.text
    body = act_res.json()
    assert Decimal(body['residual_value_percent']) == Decimal('5.00')
    assert Decimal(body['capitalization_threshold']) == Decimal('5000.00')
    assert body['asset_gl_code'] == '150100'

    # List & Get
    assert len(client.get(f'/api/v1/companies/{cid1}/books/{book1}/policies').json()) == 1
    assert client.get(f'/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}').status_code == 200

    # Boundary values 0.00% and 100.00% accepted
    for idx, pct in enumerate(('0.00', '100.00'), start=2):
        ok = client.post(
            f'/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}/versions',
            json={
                'effective_from': f'2026-0{idx + 3}-01',
                'residual_value_percent': pct,
                'capitalization_threshold': '0.00',
                'useful_life_months': 12,
            },
        )
        assert ok.status_code == 201

    # Invalid ranges rejected (422)
    for bad_payload in (
        {'effective_from': '2026-04-01', 'residual_value_percent': '-0.01'},
        {'effective_from': '2026-04-01', 'residual_value_percent': '100.01'},
        {'effective_from': '2026-04-01', 'capitalization_threshold': '-1.00'},
        {'effective_from': '2026-04-01', 'useful_life_months': 0},
        {'effective_from': '2026-04-01', 'depreciation_method': 'sum_of_years'},
        {'effective_from': '2026-04-01', 'wdv_annual_rate': '0.0000'},
        {'effective_from': '2026-04-01', 'wdv_annual_rate': '100.0001'},
    ):
        bad = client.post(f'/api/v1/companies/{cid1}/books/{book1}/policies/{cat1}/versions', json=bad_payload)
        assert bad.status_code == 422, f'Expected 422 for {bad_payload}, got {bad.status_code}'

    # Cross-company category policy access returns 404
    _login_as(client, 'test-admin@example.invalid', 'Correct-Horse-42!')
    assert client.get(f'/api/v1/companies/{cid2}/books/{book2}/policies/{cat1}').status_code == 404
    assert client.post(
        f'/api/v1/companies/{cid2}/books/{book2}/policies/{cat1}/versions',
        json={'effective_from': '2026-04-01'},
    ).status_code == 404

    # DB-level CHECK constraint check
    cat_b = client.post(f'/api/v1/companies/{cid1}/categories', json={'code': 'CAT-BAD', 'name': 'Bad'}).json()['id']
    primary_book_1 = db_session.scalar(
        select(models.AssetBook).where(models.AssetBook.company_id == UUID(cid1), models.AssetBook.is_primary.is_(True))
    )
    db_session.add(
        models.AssetCategoryFinancialPolicy(
            company_id=UUID(cid1),
            book_id=primary_book_1.id,
            category_id=UUID(cat_b),
            useful_life_months=0,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()


def test_fa1_site_scoping_all_nine_asset_routes_and_batch(client, db_session):
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1SC')
    site_a = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SA', 'name': 'Site A'}).json()['id']
    site_b = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SB', 'name': 'Site B'}).json()['id']

    asset_a = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'site_id': site_a, 'model': 'Unit A', 'acquisition_cost': 12000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    asset_b = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'site_id': site_b, 'model': 'Unit B', 'acquisition_cost': 12000, 'acquisition_date': '2026-01-01'},
    ).json()['id']

    # Admin configures both financial profiles
    for aid in (asset_a, asset_b):
        res = client.put(
            f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
            json={'capitalised_cost': 12000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
        )
        assert res.status_code == 200

    # Switch to branch-restricted company_administrator scoped ONLY to Site A
    _create_company_user(db_session, UUID(cid), 'fa1-site-a@example.invalid', 'company_administrator', site_ids=[UUID(site_a)])
    _login_as(client, 'fa1-site-a@example.invalid', 'Valid-Pass-123!')

    # All 9 asset-scoped routes MUST return 403 for out-of-scope Asset B
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/financial').status_code == 403
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/financial',
        json={'capitalised_cost': 12000, 'useful_life_months': 24, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 403
    assert client.patch(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/financial', json={'useful_life_months': 24}).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/financial/adjust', json={'useful_life_months': 24}).status_code == 403
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/depreciation-schedule').status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/depreciation-entries', json={'period': '2026-01'}).status_code == 403
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/depreciation-entries').status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/dispose',
        json={'disposal_date': '2026-02-01', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 1000},
    ).status_code == 403
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_b}/disposal').status_code == 403

    # Batch depreciation for Site A user MUST only post Asset A, never Asset B
    batch = client.post(f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/batch', json={'period': '2026-01'})
    assert batch.status_code == 200, batch.text
    assert batch.json()['posted_count'] == 1
    assert batch.json()['posted_asset_ids'] == [asset_a]

    # In-scope Asset A succeeds on read/schedule/entries/dispose/disposal
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_a}/financial').status_code == 200
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_a}/depreciation-schedule').status_code == 200
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_a}/depreciation-entries').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_a}/dispose',
        json={'disposal_date': '2026-02-01', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 9000},
    ).status_code == 201
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{asset_a}/disposal').status_code == 200


def test_fa1_audit_mapper_parity_and_audit_events(client, db_session):
    for model_cls in (models.Company, models.AccountingPeriod, models.AssetCategoryFinancialPolicy, models.AssetDisposal):
        assert model_cls in audit._AUDITED_FIELDS
        mapped_cols = set(sa_inspect(model_cls).mapper.attrs.keys())
        for field_name in audit._AUDITED_FIELDS[model_cls]:
            assert field_name in mapped_cols, f'{model_cls.__name__}.{field_name} is not a mapped attribute'

    cid, cat_id, book_id = _create_company_and_category(client, 'FA1AUD')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 48},
    ).status_code == 201
    gen = client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026})
    pid = gen.json()[0]['id']
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{pid}/close').status_code == 200

    actions = set(
        db_session.scalars(
            select(models.AuditEvent.action).where(models.AuditEvent.company_id == UUID(cid))
        ).all()
    )
    assert 'category_financial_policy_version_created' in actions
    assert 'accounting_periods_generated' in actions
    assert 'accounting_period_closed' in actions


def test_fa1_remediation_h1_site_restricted_blocked_on_policies_and_periods(client, db_session):
    """H-1: Site-restricted users cannot mutate company-wide policies or accounting periods."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1H1')
    site_a = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SA', 'name': 'Site A'}).json()['id']

    gen = client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2026})
    assert gen.status_code == 201
    p_open_id = gen.json()[0]['id']
    p_closed_id = gen.json()[1]['id']
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_closed_id}/close').status_code == 200

    # Site-restricted asset_manager (holds finance.policy.manage) blocked from policy mutation
    _create_company_user(db_session, UUID(cid), 'h1-am-site@example.invalid', 'asset_manager', site_ids=[UUID(site_a)])
    _login_as(client, 'h1-am-site@example.invalid', 'Valid-Pass-123!')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 24},
    ).status_code == 403

    # Site-restricted company_administrator blocked from company-wide mutations
    _create_company_user(db_session, UUID(cid), 'h1-ca-site@example.invalid', 'company_administrator', site_ids=[UUID(site_a)])
    _login_as(client, 'h1-ca-site@example.invalid', 'Valid-Pass-123!')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 24},
    ).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': 2027}).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_open_id}/close').status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_closed_id}/reopen', json={'reason': 'Site admin attempt'}).status_code == 403

    # Unrestricted company_administrator succeeds on all 4
    _create_company_user(db_session, UUID(cid), 'h1-ca-full@example.invalid', 'company_administrator')
    _login_as(client, 'h1-ca-full@example.invalid', 'Valid-Pass-123!')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 24},
    ).status_code == 201
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_open_id}/close').status_code == 200
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_closed_id}/reopen', json={'reason': 'Approved by company admin'}).status_code == 200


def test_fa1_remediation_h2_audit_changes_gl_codes_and_initial_financial_creation(client, db_session):
    """H-2: Inspect actual AuditEvent.changes for policy create/draft-update/GL-only update and AssetFinancial create."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1H2')

    # 1. Create category policy draft with GL codes
    res1 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={
            'effective_from': '2026-04-01',
            'useful_life_months': 36,
            'asset_gl_code': '150100',
            'accum_depr_gl_code': '150199',
            'depr_expense_gl_code': '620100',
        },
    )
    assert res1.status_code == 201
    pol_id = res1.json()['id']

    # 2. GL-code-only update on draft
    res2 = client.patch(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{pol_id}',
        json={'asset_gl_code': '150200', 'accum_depr_gl_code': '150299', 'depr_expense_gl_code': '620200'},
    )
    assert res2.status_code == 200

    # 3. Initial AssetFinancial creation via PUT
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Audit Unit', 'acquisition_cost': 10000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    fin_res = client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 10000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    )
    assert fin_res.status_code == 200
    fin_id = fin_res.json()['id']

    events = db_session.scalars(
        select(models.AuditEvent)
        .where(models.AuditEvent.company_id == UUID(cid))
        .order_by(models.AuditEvent.occurred_at.asc())
    ).all()

    # Verify domain draft update event carries before/after GL codes
    pol_upd_events = [e for e in events if e.entity_type == 'AssetCategoryFinancialPolicy' and e.action == 'category_financial_policy_draft_updated']
    assert len(pol_upd_events) == 1
    assert pol_upd_events[0].changes['before']['asset_gl_code'] == '150100'
    assert pol_upd_events[0].changes['after']['asset_gl_code'] == '150200'
    assert pol_upd_events[0].changes['before']['accum_depr_gl_code'] == '150199'
    assert pol_upd_events[0].changes['after']['accum_depr_gl_code'] == '150299'
    assert pol_upd_events[0].changes['before']['depr_expense_gl_code'] == '620100'
    assert pol_upd_events[0].changes['after']['depr_expense_gl_code'] == '620200'

    # Verify ORM audit_unit_of_work captured policy created & AssetFinancial created
    orm_pol1_created = [e for e in events if e.entity_type == 'AssetCategoryFinancialPolicy' and e.entity_id == pol_id and e.action == 'created']
    assert len(orm_pol1_created) == 1 and orm_pol1_created[0].changes['after']['asset_gl_code'] == '150100'

    orm_fin_created = [e for e in events if e.entity_type == 'AssetFinancial' and e.entity_id == fin_id and e.action == 'created']
    assert len(orm_fin_created) == 1
    assert Decimal(orm_fin_created[0].changes['after']['capitalised_cost']) == Decimal('10000.00')


def test_fa1_remediation_h3_wdv_rejected_cleanly_and_defensive_guard(client):
    """H-3 & M-3: AssetFinancial rejects WDV with 422 (no misleading 409 or 500); SLM policy rejects wdv_annual_rate."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1H3')
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'WDV Guard', 'acquisition_cost': 12000, 'acquisition_date': '2026-01-01'},
    ).json()['id']

    # PUT with wdv -> 422 (not 409)
    bad_put = client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 12000, 'depreciation_method': 'wdv', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    )
    assert bad_put.status_code == 422

    # Valid straight_line PUT succeeds, then PATCH with wdv -> 422 (not 500)
    ok_put = client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 12000, 'depreciation_method': 'straight_line', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    )
    assert ok_put.status_code == 200
    bad_patch = client.patch(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial', json={'depreciation_method': 'wdv'})
    assert bad_patch.status_code == 422

    # Defensive calculation guard rejects unsupported method
    fake_fin = models.AssetFinancial(
        company_id=UUID(cid),
        asset_id=UUID(aid),
        capitalised_cost=Decimal('12000.00'),
        depreciation_method='wdv',
        useful_life_months=12,
        residual_value=Decimal('0.00'),
        depreciation_start_date=date(2026, 1, 1),
        accumulated_depreciation=Decimal('0.00'),
        current_book_value=Decimal('12000.00'),
        financial_status='active',
    )
    with pytest.raises(HTTPException) as exc_info:
        _calculate_period_depreciation(fake_fin, 0)
    assert exc_info.value.status_code == 422

    # M-3: straight_line category policy rejects non-null wdv_annual_rate
    bad_pol = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'depreciation_method': 'straight_line', 'wdv_annual_rate': '25.0000'},
    )
    assert bad_pol.status_code == 422


def test_fa1_remediation_h4_disposed_and_reversed_assets_immutable_financial_profile(client, db_session):
    """H-4: Disposed (even with 0 posted entries) and reversed assets cannot have financial profile mutated."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1H4')
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Disp Guard', 'acquisition_cost': 12000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 12000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200

    # Dispose with 0 posted depreciation entries
    disp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/dispose',
        json={'disposal_date': '2026-02-01', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 9000},
    )
    assert disp.status_code == 201

    # PATCH capitalised_cost MUST return 409 and preserve original values matching disposal ledger
    assert client.patch(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial', json={'capitalised_cost': 5000}).status_code == 409
    fin_after = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial').json()
    assert Decimal(fin_after['capitalised_cost']) == Decimal('12000.00')
    assert Decimal(fin_after['current_book_value']) == Decimal('12000.00')

    # Reversed asset also rejected on PUT/PATCH
    rev_aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Rev Guard', 'acquisition_cost': 5000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    rev_asset = db_session.get(models.Asset, UUID(rev_aid))
    rev_asset.status = 'reversed'
    db_session.commit()
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{rev_aid}/financial',
        json={'capitalised_cost': 5000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 409
    assert client.patch(f'/api/v1/companies/{cid}/books/{book_id}/assets/{rev_aid}/financial', json={'useful_life_months': 24}).status_code == 409


def test_fa1_remediation_m2_m4_l1_l2_closed_adjust_unassigned_site_sqlite_seed_and_settings(client, db_session):
    """M-2/M-4: adjust_financial_profile blocked in closed UTC period & unassigned-site asset blocked for site-scoped user.
    L-1: Migration permission seed works on SQLite. L-2: Inactive company & no-op settings hygiene."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1M4')
    site_a = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SA', 'name': 'Site A'}).json()['id']

    # Unassigned-site asset (site_id=None)
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'NoSite Unit', 'acquisition_cost': 12000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 12000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200

    # Generate FY covering current UTC date and close current UTC period
    today_utc = datetime.now(timezone.utc).date()
    fy_start = today_utc.year if today_utc.month >= 4 else today_utc.year - 1
    gen = client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy', json={'fiscal_year_start_year': fy_start})
    assert gen.status_code == 201
    cur_period = today_utc.strftime('%Y-%m')
    cur_period_row = next(p for p in gen.json() if p['period'] == cur_period)
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{cur_period_row["id"]}/close').status_code == 200

    # M-2 & M-4: adjust_financial_profile rejected in closed current UTC period
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial/adjust',
        json={'useful_life_months': 24, 'notes': 'Closed period adjust attempt'},
    ).status_code == 409

    # L-2: No-op settings update emits 0 new company.setting_changed events; real change emits 1
    before_cnt = len(
        db_session.scalars(
            select(models.AuditEvent.id).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'company.setting_changed',
            )
        ).all()
    )
    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'fiscal_year_start_month': 4, 'reason': 'No-op update keeping same default value'},
    ).status_code == 200
    after_noop_cnt = len(
        db_session.scalars(
            select(models.AuditEvent.id).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'company.setting_changed',
            )
        ).all()
    )
    assert after_noop_cnt == before_cnt

    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'require_disposal_approval': True, 'reason': 'Enable disposal approval policy'},
    ).status_code == 200
    after_real_cnt = len(
        db_session.scalars(
            select(models.AuditEvent.id).where(
                models.AuditEvent.company_id == UUID(cid),
                models.AuditEvent.action == 'company.setting_changed',
            )
        ).all()
    )
    assert after_real_cnt == before_cnt + 1

    # L-1: Migration permission seed helper works cleanly on SQLite (typed sa.table, no raw UUID text bind)
    mig_path = Path(__file__).resolve().parents[1] / 'alembic' / 'versions' / '20261220_fa1_periods_policies.py'
    spec = importlib.util.spec_from_file_location('fa1_mig_mod', mig_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._remove_period_manage_permission(db_session.connection())
    mod._seed_period_manage_permission(db_session.connection())
    db_session.commit()
    assert db_session.scalar(select(models.Permission).where(models.Permission.code == 'finance.period.manage')) is not None

    # M-4: Site-restricted user denied on unassigned-site asset (site_id is None)
    _create_company_user(db_session, UUID(cid), 'm4-site-a@example.invalid', 'asset_manager', site_ids=[UUID(site_a)])
    _login_as(client, 'm4-site-a@example.invalid', 'Valid-Pass-123!')
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial').status_code == 403

    # L-2: Inactive company rejects settings update with 404
    _login_as(client, 'test-admin@example.invalid', 'Correct-Horse-42!')
    co = db_session.get(models.Company, UUID(cid))
    co.is_active = False
    db_session.commit()
    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'fiscal_year_start_month': 1, 'reason': 'Attempt on inactive company'},
    ).status_code == 404


def test_fa1_remediation_n1_adjust_blocks_reversed_and_disposed_preserves_eligible_and_scoping(client, db_session):
    """N-1: adjust_financial_profile rejects reversed and disposed assets (409),
    preserves eligible active assets (200), and enforces site scoping (403)."""
    cid, cat_id, book_id = _create_company_and_category(client, 'FA1N1')
    site_a = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SA', 'name': 'Site A'}).json()['id']
    site_b = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SB', 'name': 'Site B'}).json()['id']

    def _make_configured_asset(model_name: str, site_id: str) -> str:
        aid = client.post(
            f'/api/v1/companies/{cid}/assets',
            json={
                'category_id': cat_id,
                'site_id': site_id,
                'model': model_name,
                'acquisition_cost': 12000,
                'acquisition_date': '2026-01-01',
            },
        ).json()['id']
        res = client.put(
            f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
            json={
                'capitalised_cost': 12000,
                'useful_life_months': 12,
                'residual_value': 0,
                'depreciation_start_date': '2026-01-01',
            },
        )
        assert res.status_code == 200
        return aid

    rev_aid = _make_configured_asset('Reversed Unit', site_a)
    disp_aid = _make_configured_asset('Disposed Unit', site_a)
    active_aid = _make_configured_asset('Active Unit', site_a)
    out_of_scope_aid = _make_configured_asset('Site B Unit', site_b)

    # 1. Reversed asset (with active AssetFinancial) MUST reject /financial/adjust with 409 & zero mutation
    rev_asset = db_session.get(models.Asset, UUID(rev_aid))
    rev_asset.status = 'reversed'
    db_session.commit()

    rev_adj = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{rev_aid}/financial/adjust',
        json={'useful_life_months': 24, 'residual_value': 1000, 'notes': 'Reversed adjust attempt'},
    )
    assert rev_adj.status_code == 409
    assert 'reversed' in rev_adj.json()['detail'].lower()
    rev_fin = client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{rev_aid}/financial').json()
    assert rev_fin['useful_life_months'] == 12
    assert Decimal(rev_fin['residual_value']) == Decimal('0.00')

    # 2. Disposed asset MUST still reject /financial/adjust with 409
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{disp_aid}/dispose',
        json={'disposal_date': '2026-02-01', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 9000},
    ).status_code == 201
    disp_adj = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{disp_aid}/financial/adjust',
        json={'useful_life_months': 24, 'notes': 'Disposed adjust attempt'},
    )
    assert disp_adj.status_code == 409
    assert 'disposed' in disp_adj.json()['detail'].lower()

    # 3. Eligible active asset continues to succeed (200)
    ok_adj = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{active_aid}/financial/adjust',
        json={'useful_life_months': 24, 'residual_value': 600, 'notes': 'Valid prospective life extension'},
    )
    assert ok_adj.status_code == 200
    assert ok_adj.json()['useful_life_months'] == 24
    assert Decimal(ok_adj.json()['residual_value']) == Decimal('600.00')

    # 4. Site-restricted user still blocked (403) on out-of-scope asset
    _create_company_user(db_session, UUID(cid), 'n1-site-a@example.invalid', 'asset_manager', site_ids=[UUID(site_a)])
    _login_as(client, 'n1-site-a@example.invalid', 'Valid-Pass-123!')
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{out_of_scope_aid}/financial/adjust',
        json={'useful_life_months': 24, 'notes': 'Out-of-scope adjust'},
    ).status_code == 403


# ===========================================================================
# Disposable PostgreSQL 16 Tests
# ===========================================================================

def _pg16_seed_company_assets(session, suffix: str, asset_count: int = 2):
    seed_security_defaults(session)
    user = models.User(email=f'pg-fa1-{suffix}@example.invalid', password_hash='hash-unused', is_active=True)
    co = models.Company(
        reference_number=f'CMP-F{suffix[:6]}',
        code=f'F{suffix[:6]}',
        name=f'FA1 PG Co {suffix}',
    )
    session.add_all([user, co])
    session.flush()
    book = models.AssetBook(
        company_id=co.id,
        book_code='statutory',
        name='Primary Statutory Book',
        book_type='statutory',
        accounting_framework='INDIAN_AS',
        currency='INR',
        fiscal_year_start_month=4,
        proration_mode='full_month',
        is_primary=True,
        status='active',
        effective_from=date(2026, 1, 1),
    )
    session.add(book)
    session.flush()
    cat = models.AssetCategory(company_id=co.id, code=f'CAT-{suffix[:4]}', name='Servers')
    session.add(cat)
    session.flush()
    assets = []
    for i in range(asset_count):
        a = models.Asset(
            company_id=co.id,
            category_id=cat.id,
            asset_number=f'F{suffix[:4]}-AST-{i:04d}',
            status='in_stock',
            acquisition_date=date(2026, 4, 1),
            acquisition_cost=Decimal('12000.00'),
        )
        session.add(a)
        session.flush()
        fin = models.AssetFinancial(
            company_id=co.id,
            book_id=book.id,
            asset_id=a.id,
            capitalised_cost=Decimal('12000.00'),
            currency='INR',
            depreciation_method='straight_line',
            useful_life_months=12,
            residual_value=Decimal('0.00'),
            depreciation_start_date=date(2026, 4, 1),
            accumulated_depreciation=Decimal('0.00'),
            current_book_value=Decimal('12000.00'),
            financial_status='active',
        )
        session.add(fin)
        assets.append(a)
    session.commit()
    return co.id, book.id, cat.id, user.id, [a.id for a in assets]


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 FA-1 migration tests',
)
def test_pg16_fa1_migration_upgrade_downgrade_reupgrade():
    db_url = os.environ['TEST_DATABASE_URL']
    backend_dir = Path(__file__).resolve().parents[1]
    env = {**os.environ, 'DATABASE_URL': db_url}

    def run_alembic(*args: str):
        return subprocess.run(
            [sys.executable, '-m', 'alembic', *args],
            cwd=str(backend_dir),
            env=env,
            capture_output=True,
            text=True,
        )

    assert run_alembic('upgrade', '20261220_fa1_periods_policies').returncode == 0
    r_down = run_alembic('downgrade', '20261219_lifecycle_seq_strict')
    assert r_down.returncode == 0, f'{r_down.stdout}\n{r_down.stderr}'

    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            tables = set(
                conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_name IN ('accounting_periods', 'asset_category_financial_policies')"
                    )
                ).scalars().all()
            )
            assert tables == set()
    finally:
        engine.dispose()

    r_up = run_alembic('upgrade', '20261220_fa1_periods_policies')
    assert r_up.returncode == 0, f'{r_up.stdout}\n{r_up.stderr}'

    engine = create_engine(db_url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            tables = set(
                conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_name IN ('accounting_periods', 'asset_category_financial_policies')"
                    )
                ).scalars().all()
            )
            assert tables == {'accounting_periods', 'asset_category_financial_policies'}
            perm = conn.execute(text("SELECT code FROM permissions WHERE code = 'finance.period.manage'")).scalar_one_or_none()
            assert perm == 'finance.period.manage'
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 FA-1 concurrency tests',
)
def test_pg16_fa1_concurrent_fy_generation_and_policy_upsert():
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        with sessions() as setup:
            co_id, book_id, cat_id, user_id, _ = _pg16_seed_company_assets(setup, uuid4().hex[:8], asset_count=1)
            approver = models.User(
                email=f'pg-fa1-appr-{uuid4().hex[:6]}@example.invalid',
                password_hash='hash-unused',
                is_active=True,
            )
            setup.add(approver)
            setup.commit()
            approver_id = approver.id

        barrier = threading.Barrier(2)

        def gen_worker():
            with sessions() as s:
                barrier.wait(timeout=10)
                try:
                    rows = generate_fiscal_year_periods(s, co_id, 2026, user_id, book_id=book_id)
                    return ('ok', len(rows))
                except HTTPException as exc:
                    return ('http', exc.status_code)

        with ThreadPoolExecutor(max_workers=2) as ex:
            results = sorted([f.result(timeout=15) for f in (ex.submit(gen_worker), ex.submit(gen_worker))])
        assert results == [('http', 409), ('ok', 12)]

        # Concurrent category policy version creation + activation for the same category
        with sessions() as s:
            d1 = create_category_policy_version(
                s, co_id, cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=36),
                user_id, book_id=book_id,
            )
            d2 = create_category_policy_version(
                s, co_id, cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=48),
                user_id, book_id=book_id,
            )
            d1_id, d2_id = d1.id, d2.id

        barrier2 = threading.Barrier(2)

        def policy_worker(ver_id: UUID):
            with sessions() as s:
                barrier2.wait(timeout=10)
                try:
                    p = activate_category_policy_version(s, co_id, cat_id, ver_id, approver_id, book_id=book_id)
                    return ('ok', p.useful_life_months)
                except HTTPException as exc:
                    return ('http', exc.status_code)

        with ThreadPoolExecutor(max_workers=2) as ex:
            r1 = ex.submit(policy_worker, d1_id)
            r2 = ex.submit(policy_worker, d2_id)
            outcomes = sorted([r1.result(timeout=15), r2.result(timeout=15)])
            assert outcomes[0] == ('http', 409)
            assert outcomes[1][0] == 'ok' and outcomes[1][1] in (36, 48)

        with sessions() as verify:
            versions = verify.scalars(
                select(models.AssetCategoryFinancialPolicy).where(
                    models.AssetCategoryFinancialPolicy.company_id == co_id,
                    models.AssetCategoryFinancialPolicy.book_id == book_id,
                    models.AssetCategoryFinancialPolicy.category_id == cat_id,
                )
            ).all()
            active_rows = [p for p in versions if p.status == 'active']
            assert len(active_rows) == 1
            assert len(versions) == 2
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 FA-1 lock-order tests',
)
def test_pg16_fa1_concurrent_batch_depreciation_and_config_vs_dispose_zero_deadlocks():
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        for _ in range(5):
            with sessions() as setup:
                co_id, book_id, _, user_id, asset_ids = _pg16_seed_company_assets(setup, uuid4().hex[:8], asset_count=3)
                # M-4: Seed real AccountingPeriod rows so Tier 1 -> Tier 2 -> Tier 3 lock path is exercised
                generate_fiscal_year_periods(setup, co_id, 2026, user_id, book_id=book_id)
                target_asset_id = asset_ids[-1]

            barrier = threading.Barrier(2)

            def batch_worker():
                with sessions() as s:
                    barrier.wait(timeout=10)
                    return post_batch_depreciation(s, co_id, '2026-04', user_id, book_id=book_id)

            def dispose_worker():
                with sessions() as s:
                    barrier.wait(timeout=10)
                    try:
                        dispose_asset(
                            s,
                            co_id,
                            target_asset_id,
                            AssetDisposalCreate(
                                disposal_date=date(2026, 4, 15),
                                disposal_reason='sale',
                                disposal_method='direct_sale',
                                sale_proceeds=Decimal('5000.00'),
                            ),
                            user_id,
                            book_id=book_id,
                        )
                        return 'disposed'
                    except HTTPException as exc:
                        return f'http-{exc.status_code}'

            with ThreadPoolExecutor(max_workers=2) as ex:
                f_batch = ex.submit(batch_worker)
                f_disp = ex.submit(dispose_worker)
                batch_res = f_batch.result(timeout=15)
                disp_res = f_disp.result(timeout=15)

            assert disp_res in ('disposed', 'http-422', 'http-409')
            assert batch_res.posted_count >= 2

        # Concurrent update_financial_profile vs dispose_asset -> zero deadlocks
        with sessions() as setup:
            co_id, book_id, _, user_id, asset_ids = _pg16_seed_company_assets(setup, uuid4().hex[:8], asset_count=1)
            aid = asset_ids[0]

        barrier2 = threading.Barrier(2)

        def cfg_worker():
            with sessions() as s:
                barrier2.wait(timeout=10)
                try:
                    update_financial_profile(s, co_id, aid, AssetFinancialUpdate(useful_life_months=24), user_id, book_id=book_id)
                    return 'updated'
                except HTTPException as exc:
                    return f'http-{exc.status_code}'

        def disp_worker2():
            with sessions() as s:
                barrier2.wait(timeout=10)
                dispose_asset(
                    s,
                    co_id,
                    aid,
                    AssetDisposalCreate(
                        disposal_date=date(2026, 5, 1),
                        disposal_reason='scrap',
                        disposal_method='recycled',
                        sale_proceeds=Decimal('0.00'),
                    ),
                    user_id,
                    book_id=book_id,
                )
                return 'disposed'

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_cfg = ex.submit(cfg_worker)
            f_disp = ex.submit(disp_worker2)
            r_cfg = f_cfg.result(timeout=15)
            r_disp = f_disp.result(timeout=15)
        assert r_disp == 'disposed'
        assert r_cfg in ('updated', 'http-409')
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 FA-1 period close vs post race test',
)
def test_pg16_fa1_concurrent_period_close_vs_post_depreciation():
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        with sessions() as setup:
            co_id, book_id, _, user_id, asset_ids = _pg16_seed_company_assets(setup, uuid4().hex[:8], asset_count=1)
            aid = asset_ids[0]
            periods = generate_fiscal_year_periods(setup, co_id, 2026, user_id, book_id=book_id)
            apr_id = periods[0].id

        barrier = threading.Barrier(2)

        def close_worker():
            with sessions() as s:
                barrier.wait(timeout=10)
                close_accounting_period(s, co_id, apr_id, user_id, book_id=book_id)
                return 'closed'

        def post_worker():
            with sessions() as s:
                barrier.wait(timeout=10)
                try:
                    post_single_depreciation(s, co_id, aid, '2026-04', user_id, book_id=book_id)
                    return 'posted'
                except HTTPException as exc:
                    return f'http-{exc.status_code}'

        with ThreadPoolExecutor(max_workers=2) as ex:
            f_close = ex.submit(close_worker)
            f_post = ex.submit(post_worker)
            r_close = f_close.result(timeout=15)
            r_post = f_post.result(timeout=15)

        assert r_close == 'closed'
        assert r_post in ('posted', 'http-409')
    finally:
        engine.dispose()


@pytest.mark.skipif(
    not os.getenv('TEST_DATABASE_URL'),
    reason='set TEST_DATABASE_URL to run PostgreSQL 16 FA-1 FOR SHARE concurrency test',
)
def test_pg16_fa1_for_share_allows_concurrent_disjoint_assets_same_open_period():
    """M-1: Verify assert_period_open() uses FOR SHARE so disjoint assets in the same open period
    do NOT block each other while one transaction holds a period lock."""
    engine = create_engine(os.environ['TEST_DATABASE_URL'], pool_pre_ping=True)
    sessions = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        with sessions() as setup:
            co_id, book_id, _, user_id, asset_ids = _pg16_seed_company_assets(setup, uuid4().hex[:8], asset_count=2)
            generate_fiscal_year_periods(setup, co_id, 2026, user_id, book_id=book_id)
            asset_a_id, asset_b_id = asset_ids[0], asset_ids[1]

        a_locked_period = threading.Event()
        b_finished = threading.Event()

        def worker_a():
            with sessions() as s:
                assert_period_open(s, co_id, '2026-04', book_id=book_id)
                a_locked_period.set()
                # Wait for Worker B to post depreciation on Asset B in the SAME open period
                assert b_finished.wait(timeout=10), 'Worker B was blocked by Worker A period lock (expected FOR SHARE)'
                entry_a = post_single_depreciation(s, co_id, asset_a_id, '2026-04', user_id, book_id=book_id)
                return entry_a.id

        def worker_b():
            assert a_locked_period.wait(timeout=10)
            with sessions() as s:
                entry_b = post_single_depreciation(s, co_id, asset_b_id, '2026-04', user_id, book_id=book_id)
                b_finished.set()
                return entry_b.id

        with ThreadPoolExecutor(max_workers=2) as ex:
            fa = ex.submit(worker_a)
            fb = ex.submit(worker_b)
            assert fb.result(timeout=15) is not None
            assert fa.result(timeout=15) is not None
    finally:
        engine.dispose()
