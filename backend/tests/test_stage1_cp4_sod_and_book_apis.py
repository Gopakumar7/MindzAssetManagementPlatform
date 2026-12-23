"""Stage 1 CP4 Tests: Granular SoD RBAC, Maker-Checker Controls, Explicit Book-Scoped APIs & PG16 Concurrency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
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

from app.authentication import password_hasher
from app.currency_service import seed_currency_and_localization_defaults
from app.finance_service import (
    activate_category_policy_version,
    approve_asset_disposal,
    create_category_policy_version,
    dispose_asset,
    resolve_company_book,
)
from app.models import (
    Asset,
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDisposal,
    AssetFinancial,
    AuditEvent,
    Company,
    CompanyMembership,
    CompanyMembershipBookScope,
    Permission,
    Role,
    User,
)
from app.schemas import AssetCategoryFinancialPolicyVersionCreate, AssetDisposalCreate
from app.security_seed import seed_security_defaults

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_alembic(db_url: str, *args: str) -> None:
    env = os.environ.copy()
    env['DATABASE_URL'] = db_url
    env.pop('TEST_DATABASE_URL', None)
    result = subprocess.run(
        [sys.executable, '-m', 'alembic', *args],
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f'alembic {args} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}'


def _login(client, email: str, password: str) -> None:
    res = client.post('/api/v1/auth/login', json={'email': email, 'password': password})
    assert res.status_code == 200, res.text
    client.headers['X-CSRF-Token'] = res.cookies['mindzen_csrf']


def _create_member(
    db_session,
    company_id: UUID,
    email: str,
    role_code: str,
    *,
    book_ids: list[UUID] | None = None,
    status_val: str = 'active',
    is_active: bool = True,
) -> tuple[User, CompanyMembership]:
    role = db_session.scalar(select(Role).where(Role.scope == 'company', Role.code == role_code))
    assert role is not None
    user = User(email=email, password_hash=password_hasher.hash('Valid-Pass-123!'), is_active=is_active)
    db_session.add(user)
    db_session.flush()
    membership = CompanyMembership(
        company_id=company_id,
        user_id=user.id,
        role_id=role.id,
        status=status_val,
    )
    db_session.add(membership)
    db_session.flush()
    if book_ids:
        for bid in book_ids:
            db_session.add(
                CompanyMembershipBookScope(
                    company_id=company_id,
                    membership_id=membership.id,
                    book_id=bid,
                    is_active=True,
                )
            )
    db_session.commit()
    return user, membership


def test_cp4_granular_sod_permission_matrix_and_no_legacy_finance_manage(client, db_session):
    """Verify legacy finance.manage is removed and every granular permission enforces least privilege."""
    assert db_session.scalar(select(Permission).where(Permission.code == 'finance.manage')) is None
    expected_codes = {
        'finance.read',
        'finance.book.manage',
        'finance.profile.manage',
        'finance.policy.manage',
        'finance.policy.approve',
        'finance.period.manage',
        'finance.period.close',
        'finance.depreciation.post',
        'finance.disposal.request',
        'finance.disposal.approve',
        'finance.journal.export',
    }
    present_codes = set(db_session.scalars(select(Permission.code)).all())
    assert expected_codes.issubset(present_codes)

    co = client.post('/api/v1/companies', json={'code': 'CP4MAT', 'name': 'SoD Matrix Co'}).json()
    cid = co['id']
    book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    cat_id = client.get(f'/api/v1/companies/{cid}/categories').json()[0]['id']
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Matrix Server', 'acquisition_cost': 12000, 'acquisition_date': '2026-04-01'},
    ).json()['id']

    # Admin generates FY2026-27 periods
    periods = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).json()
    p_id = periods[0]['id']

    # 1. asset_manager: CAN configure profile, draft policy, request disposal;
    # CANNOT manage books, approve policy, manage/close periods, post depreciation, or approve disposal.
    _create_member(db_session, UUID(cid), 'cp4-am@example.invalid', 'asset_manager')
    _login(client, 'cp4-am@example.invalid', 'Valid-Pass-123!')

    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 12000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-04-01'},
    ).status_code == 200
    draft_res = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 36},
    )
    assert draft_res.status_code == 201
    draft_id = draft_res.json()['id']

    # Denied operations for asset_manager (all 403)
    assert client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': 'tax_in', 'name': 'Tax Book', 'book_type': 'tax',
            'accounting_framework': 'INDIAN_AS', 'currency': 'INR',
            'fiscal_year_start_month': 4, 'proration_mode': 'full_month',
            'is_primary': False, 'effective_from': '2026-04-01',
        },
    ).status_code == 403
    assert client.patch(f'/api/v1/companies/{cid}/books/{book_id}', json={'name': 'Renamed'}).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{draft_id}/activate').status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2027},
    ).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{p_id}/close').status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2026-04'},
    ).status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/depreciation-entries/batch',
        json={'period': '2026-04'},
    ).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/disposal/approve').status_code == 403

    # 2. auditor & read_only_user: CAN read, CANNOT mutate any financial resource
    for role_code, email in (('auditor', 'cp4-aud@example.invalid'), ('read_only_user', 'cp4-ro@example.invalid')):
        _create_member(db_session, UUID(cid), email, role_code)
        _login(client, email, 'Valid-Pass-123!')
        assert client.get(f'/api/v1/companies/{cid}/books').status_code == 200
        assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial').status_code == 200
        assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/dashboard/financial').status_code == 200
        assert client.patch(
            f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
            json={'useful_life_months': 24},
        ).status_code == 403
        assert client.post(
            f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
            json={'effective_from': '2026-05-01', 'useful_life_months': 24},
        ).status_code == 403


def test_cp4_maker_checker_policy_activation_and_disposal_approval(client, db_session):
    """Verify server-side & DB-level maker-checker on policy activation and disposal approval + authz.sod.denied."""
    co = client.post('/api/v1/companies', json={'code': 'CP4MC', 'name': 'Maker Checker Co'}).json()
    cid = co['id']
    book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    cat_id = client.get(f'/api/v1/companies/{cid}/categories').json()[0]['id']

    # Enable require_disposal_approval = True
    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'require_disposal_approval': True, 'reason': 'Enforce dual-control asset disposal'},
    ).status_code == 200

    # Create two company administrators: maker_ca and checker_ca
    maker_user, _ = _create_member(db_session, UUID(cid), 'cp4-maker@example.invalid', 'company_administrator')
    checker_user, _ = _create_member(db_session, UUID(cid), 'cp4-checker@example.invalid', 'company_administrator')

    # --- A. Policy Activation Maker-Checker ---
    _login(client, 'cp4-maker@example.invalid', 'Valid-Pass-123!')
    v1 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 48, 'change_reason': 'FY26 policy'},
    ).json()

    # Self-approval MUST fail with 403 even for company_administrator!
    self_act = client.post(f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}/activate")
    assert self_act.status_code == 403
    assert 'Maker-checker' in self_act.json()['detail']

    sod_ev = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.company_id == UUID(cid),
            AuditEvent.action == 'authz.sod.denied',
            AuditEvent.actor_id == maker_user.id,
            AuditEvent.entity_type == 'AssetCategoryFinancialPolicy',
        )
    )
    assert sod_ev is not None
    assert sod_ev.outcome == 'denied'
    assert sod_ev.changes['control_name'] == 'policy_activation_maker_checker'

    # Medium-4: User B editing User A's draft becomes the maker and cannot self-approve their own edit
    _login(client, 'cp4-maker@example.invalid', 'Valid-Pass-123!')
    v_edit = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-10-01', 'useful_life_months': 48, 'change_reason': 'Q3 policy draft'},
    ).json()
    _login(client, 'cp4-checker@example.invalid', 'Valid-Pass-123!')
    patched = client.patch(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v_edit['id']}",
        json={'useful_life_months': 60},
    )
    assert patched.status_code == 200
    assert patched.json()['created_by_id'] == str(checker_user.id)
    assert client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v_edit['id']}/activate"
    ).status_code == 403

    # Distinct approver succeeds
    _login(client, 'cp4-checker@example.invalid', 'Valid-Pass-123!')
    ok_act = client.post(f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}/activate")
    assert ok_act.status_code == 200
    assert ok_act.json()['status'] == 'active'
    assert ok_act.json()['created_by_id'] == str(maker_user.id)
    assert ok_act.json()['approved_by_id'] == str(checker_user.id)

    # DB CheckConstraint rejects direct self-approved policy row
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AssetCategoryFinancialPolicy(
                    company_id=UUID(cid),
                    book_id=UUID(book_id),
                    category_id=UUID(cat_id),
                    version_number=99,
                    effective_from=date(2030, 1, 1),
                    status='draft',
                    created_by_id=maker_user.id,
                    approved_by_id=maker_user.id,
                )
            )
            db_session.flush()

    # --- B. Disposal Approval Maker-Checker ---
    _login(client, 'cp4-maker@example.invalid', 'Valid-Pass-123!')
    aid = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Generator', 'acquisition_cost': 50000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/financial',
        json={'capitalised_cost': 50000, 'useful_life_months': 60, 'residual_value': 5000, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200

    # Request disposal -> pending_approval, asset is NOT yet disposed, hidden from approved reports/dashboard
    req_disp = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/dispose',
        json={'disposal_date': '2026-05-01', 'disposal_reason': 'sale', 'disposal_method': 'direct_sale', 'sale_proceeds': 42000},
    )
    assert req_disp.status_code == 201, req_disp.text
    assert req_disp.json()['approval_status'] == 'pending_approval'
    assert req_disp.json()['requested_by_id'] == str(maker_user.id)
    assert req_disp.json()['approved_by_id'] is None
    assert client.get(f'/api/v1/companies/{cid}/assets/{aid}').json()['status'] != 'disposed'
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/reports/asset-disposals').json() == []
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/dashboard/financial').json()['disposed_count'] == 0

    # High-3: Pending disposal MUST NOT block prior-period depreciation; approval recomputes NBV & gain/loss
    dep_prior = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/depreciation-entries',
        json={'period': '2026-01'},
    )
    assert dep_prior.status_code == 201, dep_prior.text  # 45000 / 60 = 750.00 -> NBV = 49250.00

    # Self-approval of disposal MUST fail with 403 + authz.sod.denied!
    self_disp = client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/disposal/approve')
    assert self_disp.status_code == 403
    assert 'Maker-checker' in self_disp.json()['detail']
    disp_sod_ev = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.company_id == UUID(cid),
            AuditEvent.action == 'authz.sod.denied',
            AuditEvent.actor_id == maker_user.id,
            AuditEvent.entity_type == 'AssetDisposal',
        )
    )
    assert disp_sod_ev is not None
    assert disp_sod_ev.changes['control_name'] == 'disposal_approval_maker_checker'

    # Distinct checker approves -> asset becomes disposed, NBV & gain_loss recomputed after 2026-01 depreciation
    _login(client, 'cp4-checker@example.invalid', 'Valid-Pass-123!')
    ok_disp = client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/disposal/approve')
    assert ok_disp.status_code == 200, ok_disp.text
    assert ok_disp.json()['approval_status'] == 'approved'
    assert ok_disp.json()['approved_by_id'] == str(checker_user.id)
    assert Decimal(str(ok_disp.json()['net_book_value_at_disposal'])) == Decimal('49250.00')
    assert Decimal(str(ok_disp.json()['gain_loss'])) == Decimal('-7250.00')
    assert client.get(f'/api/v1/companies/{cid}/assets/{aid}').json()['status'] == 'disposed'
    assert len(client.get(f'/api/v1/companies/{cid}/books/{book_id}/reports/asset-disposals').json()) == 1
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}/dashboard/financial').json()['disposed_count'] == 1

    # Repeated checker approval is idempotent (200, RGR-P2-04) without duplicate side effects
    repeat_disp = client.post(f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid}/disposal/approve')
    assert repeat_disp.status_code == 200
    assert repeat_disp.json()['id'] == ok_disp.json()['id']

    # DB CheckConstraint rejects direct self-approved disposal row
    aid2 = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={'category_id': cat_id, 'model': 'Backup UPS', 'acquisition_cost': 5000, 'acquisition_date': '2026-01-01'},
    ).json()['id']
    assert client.put(
        f'/api/v1/companies/{cid}/books/{book_id}/assets/{aid2}/financial',
        json={'capitalised_cost': 5000, 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AssetDisposal(
                    company_id=UUID(cid),
                    book_id=UUID(book_id),
                    asset_id=UUID(aid2),
                    disposal_date=date(2026, 6, 1),
                    disposal_reason='scrap',
                    disposal_method='recycled',
                    sale_proceeds=Decimal('0.00'),
                    net_book_value_at_disposal=Decimal('5000.00'),
                    gain_loss=Decimal('-5000.00'),
                    disposed_by_id=maker_user.id,
                    approval_status='approved',
                    requested_by_id=maker_user.id,
                    approved_by_id=maker_user.id,
                )
            )
            db_session.flush()


def test_cp4_explicit_book_apis_no_implicit_fallback_and_cross_book_idor(client, db_session):
    """Verify legacy unscoped routes are removed, implicit primary fallback is gone, and cross-company/book IDOR fails."""
    assert not hasattr(Asset, 'book_id')

    co1 = client.post('/api/v1/companies', json={'code': 'CP4ID1', 'name': 'IDOR Co 1'}).json()
    co2 = client.post('/api/v1/companies', json={'code': 'CP4ID2', 'name': 'IDOR Co 2'}).json()
    cid1, cid2 = co1['id'], co2['id']
    b1_stat = client.get(f'/api/v1/companies/{cid1}/books').json()[0]['id']
    b1_grp = client.post(
        f'/api/v1/companies/{cid1}/books',
        json={
            'book_code': 'group_ifrs', 'name': 'Group IFRS', 'book_type': 'group_reporting',
            'accounting_framework': 'IFRS', 'currency': 'USD', 'fiscal_year_start_month': 1,
            'proration_mode': 'full_month', 'is_primary': False, 'effective_from': '2026-01-01',
        },
    ).json()['id']
    b2_stat = client.get(f'/api/v1/companies/{cid2}/books').json()[0]['id']
    cat1 = client.get(f'/api/v1/companies/{cid1}/categories').json()[0]['id']
    aid1 = client.post(f'/api/v1/companies/{cid1}/assets', json={'category_id': cat1, 'model': 'Router'}).json()['id']

    # Service-level implicit fallback removed: book_id=None raises ValueError
    with pytest.raises(ValueError, match='Explicit book_id is required'):
        resolve_company_book(db_session, UUID(cid1), None)  # type: ignore[arg-type]

    # Legacy unscoped endpoints return 404 (completely removed)
    assert client.get(f'/api/v1/companies/{cid1}/assets/{aid1}/financial').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/accounting-periods').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/fixed-assets/policies').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/reports/asset-depreciation').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/dashboard/financial').status_code == 404

    # Cross-company book_id IDOR returns 404
    assert client.get(f'/api/v1/companies/{cid1}/books/{b2_stat}/assets/{aid1}/financial').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/books/{b2_stat}/accounting-periods').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/books/{b2_stat}/policies').status_code == 404
    assert client.get(f'/api/v1/companies/{cid1}/books/{b2_stat}/dashboard/financial').status_code == 404

    # Financial dashboard is strictly isolated per book (Book 1 cost != Book 2 cost)
    assert client.put(
        f'/api/v1/companies/{cid1}/books/{b1_stat}/assets/{aid1}/financial',
        json={'capitalised_cost': 10000, 'currency': 'INR', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200
    assert client.put(
        f'/api/v1/companies/{cid1}/books/{b1_grp}/assets/{aid1}/financial',
        json={'capitalised_cost': 200, 'currency': 'USD', 'useful_life_months': 12, 'residual_value': 0, 'depreciation_start_date': '2026-01-01'},
    ).status_code == 200
    d_stat = client.get(f'/api/v1/companies/{cid1}/books/{b1_stat}/dashboard/financial').json()
    d_grp = client.get(f'/api/v1/companies/{cid1}/books/{b1_grp}/dashboard/financial').json()
    assert Decimal(str(d_stat['total_capitalised_cost'])) == Decimal('10000.00')
    assert Decimal(str(d_grp['total_capitalised_cost'])) == Decimal('200.00')


def test_cp4_inactive_user_revoked_membership_and_privilege_escalation_prevention(client, db_session):
    """Verify inactive users, revoked memberships, and book-scope/role privilege escalation are all rejected."""
    co1 = client.post('/api/v1/companies', json={'code': 'CP4PR1', 'name': 'Priv Co 1'}).json()
    co2 = client.post('/api/v1/companies', json={'code': 'CP4PR2', 'name': 'Priv Co 2'}).json()
    cid1, cid2 = co1['id'], co2['id']
    b1_stat = client.get(f'/api/v1/companies/{cid1}/books').json()[0]['id']
    b1_grp = client.post(
        f'/api/v1/companies/{cid1}/books',
        json={
            'book_code': 'group_ifrs', 'name': 'Group IFRS', 'book_type': 'group_reporting',
            'accounting_framework': 'IFRS', 'currency': 'USD', 'fiscal_year_start_month': 1,
            'proration_mode': 'full_month', 'is_primary': False, 'effective_from': '2026-01-01',
        },
    ).json()['id']
    b2_stat = client.get(f'/api/v1/companies/{cid2}/books').json()[0]['id']

    # 1. Revoked membership cannot access company books
    _, rev_mem = _create_member(db_session, UUID(cid1), 'cp4-revoked@example.invalid', 'company_administrator', status_val='revoked')
    _login(client, 'cp4-revoked@example.invalid', 'Valid-Pass-123!')
    assert client.get(f'/api/v1/companies/{cid1}/books').status_code == 404

    # 2. Inactive user cannot authenticate or call book endpoints
    u_inact, _ = _create_member(db_session, UUID(cid1), 'cp4-inact@example.invalid', 'company_administrator')
    _login(client, 'cp4-inact@example.invalid', 'Valid-Pass-123!')
    u_inact.is_active = False
    db_session.commit()
    assert client.get(f'/api/v1/companies/{cid1}/books').status_code == 401

    # 3. Privilege escalation prevention via book scope endpoint
    _, scoped_ca_mem = _create_member(
        db_session, UUID(cid1), 'cp4-scoped-ca@example.invalid', 'company_administrator', book_ids=[UUID(b1_stat)]
    )
    _, target_mem = _create_member(
        db_session, UUID(cid1), 'cp4-target@example.invalid', 'asset_manager', book_ids=[UUID(b1_stat)]
    )
    _login(client, 'cp4-scoped-ca@example.invalid', 'Valid-Pass-123!')

    # Cannot modify own book scope -> 403
    assert client.put(
        f'/api/v1/security/companies/{cid1}/members/{scoped_ca_mem.id}/books',
        json={'book_ids': []},
    ).status_code == 403

    # Cannot grant another user access to b1_grp (outside own scope) -> 403 + authz.scope.denied
    assert client.put(
        f'/api/v1/security/companies/{cid1}/members/{target_mem.id}/books',
        json={'book_ids': [b1_grp]},
    ).status_code == 403

    # Cannot clear another user's book scope to unrestricted ([]) when actor is book-restricted -> 403
    assert client.put(
        f'/api/v1/security/companies/{cid1}/members/{target_mem.id}/books',
        json={'book_ids': []},
    ).status_code == 403

    # High-2: Book-restricted admin cannot invite an unrestricted member OR promote another member via PATCH
    assert client.post(
        f'/api/v1/security/companies/{cid1}/invitations',
        json={'email': 'cp4-escalated@example.invalid', 'role_code': 'company_administrator'},
    ).status_code == 403
    # High-1: Denied PATCH with role_code + unauthorized allowed_book_ids must NOT partially persist role_code!
    assert client.patch(
        f'/api/v1/security/companies/{cid1}/members/{target_mem.id}',
        json={'role_code': 'company_administrator', 'allowed_book_ids': [b1_grp]},
    ).status_code == 403
    db_session.expire_all()
    target_role = db_session.get(Role, db_session.get(CompanyMembership, target_mem.id).role_id)
    assert target_role.code == 'asset_manager'

    # Unrestricted admin CAN update target's book scope, but cross-company book_id -> 422
    _login(client, 'test-admin@example.invalid', 'Correct-Horse-42!')
    assert client.put(
        f'/api/v1/security/companies/{cid1}/members/{target_mem.id}/books',
        json={'book_ids': [b2_stat]},
    ).status_code == 422
    ok_scope = client.put(
        f'/api/v1/security/companies/{cid1}/members/{target_mem.id}/books',
        json={'book_ids': [b1_stat, b1_grp]},
    )
    assert ok_scope.status_code == 200
    assert set(ok_scope.json()['allowed_book_ids']) == {b1_stat, b1_grp}


def test_cp4_alembic_upgrade_downgrade_reupgrade_sqlite(tmp_path):
    """Test CP4 Alembic upgrade -> downgrade -> re-upgrade on SQLite from CP3 baseline schema."""
    db_file = tmp_path / 'cp4_alembic_test.sqlite'
    db_url = f'sqlite:///{db_file.as_posix()}'

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261223_s1_policy_versions')"))
            conn.execute(text('CREATE TABLE users (id CHAR(32) PRIMARY KEY NOT NULL)'))
            conn.execute(text('CREATE TABLE permissions (id CHAR(32) PRIMARY KEY NOT NULL, code VARCHAR(64) NOT NULL UNIQUE, description VARCHAR(255) NOT NULL)'))
            conn.execute(text('CREATE TABLE roles (id CHAR(32) PRIMARY KEY NOT NULL, scope VARCHAR(16) NOT NULL, code VARCHAR(64) NOT NULL, name VARCHAR(120) NOT NULL)'))
            conn.execute(text('CREATE TABLE role_permissions (role_id CHAR(32) NOT NULL, permission_id CHAR(32) NOT NULL, PRIMARY KEY (role_id, permission_id))'))
            conn.execute(text(
                'CREATE TABLE asset_category_financial_policies ('
                'id CHAR(32) PRIMARY KEY NOT NULL, created_by_id CHAR(32), approved_by_id CHAR(32))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_disposals ('
                'id CHAR(32) PRIMARY KEY NOT NULL, disposed_by_id CHAR(32) NOT NULL)'
            ))
            # Seed legacy finance.manage and roles
            conn.execute(text("INSERT INTO permissions VALUES ('10000000000000000000000000000001', 'finance.manage', 'Legacy')"))
            conn.execute(text("INSERT INTO roles VALUES ('20000000000000000000000000000001', 'company', 'company_administrator', 'Company Admin')"))
            conn.execute(text("INSERT INTO roles VALUES ('20000000000000000000000000000002', 'company', 'asset_manager', 'Asset Manager')"))
            conn.execute(text("INSERT INTO role_permissions VALUES ('20000000000000000000000000000001', '10000000000000000000000000000001')"))
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261224_s1_sod_rbac')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        disp_cols = {c['name'] for c in insp.get_columns('asset_disposals')}
        assert {'approval_status', 'requested_by_id', 'approved_by_id', 'approved_at'}.issubset(disp_cols)
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261224_s1_sod_rbac'
            codes = set(conn.execute(text('SELECT code FROM permissions')).scalars().all())
            assert 'finance.manage' not in codes
            assert 'finance.policy.approve' in codes
            assert 'finance.disposal.approve' in codes
            assert 'finance.period.close' in codes
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', '20261223_s1_policy_versions')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        disp_cols = {c['name'] for c in insp.get_columns('asset_disposals')}
        assert 'approval_status' not in disp_cols
        with engine.connect() as conn:
            codes = set(conn.execute(text('SELECT code FROM permissions')).scalars().all())
            assert 'finance.manage' in codes
            assert 'finance.policy.approve' not in codes
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261224_s1_sod_rbac')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261224_s1_sod_rbac'
    finally:
        engine.dispose()


def test_pg16_cp4_migration_and_concurrent_sod_workflows():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', '20261224_s1_sod_rbac')
    _run_alembic(db_url, 'downgrade', '20261223_s1_policy_versions')
    _run_alembic(db_url, 'upgrade', '20261224_s1_sod_rbac')

    engine = create_engine(db_url, pool_size=10, max_overflow=5, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261224_s1_sod_rbac'
            constraints = {
                (r[0], r[1])
                for r in conn.execute(
                    text(
                        "SELECT table_name, constraint_name FROM information_schema.table_constraints "
                        "WHERE table_schema = 'public'"
                    )
                ).all()
            }
            assert ('asset_category_financial_policies', 'ck_cat_fin_policies_maker_checker') in constraints
            assert ('asset_disposals', 'ck_asset_disposals_maker_checker') in constraints
            assert ('asset_disposals', 'ck_asset_disposals_approval_status') in constraints
            assert ('asset_disposals', 'ck_asset_disposals_pending_unapproved') in constraints

        with SessionLocal() as s:
            seed_security_defaults(s)
            seed_currency_and_localization_defaults(s)
            suffix = uuid4().hex[:6]
            maker = User(email=f'pg-cp4-m-{suffix}@example.invalid', password_hash='unused', is_active=True)
            checker1 = User(email=f'pg-cp4-c1-{suffix}@example.invalid', password_hash='unused', is_active=True)
            checker2 = User(email=f'pg-cp4-c2-{suffix}@example.invalid', password_hash='unused', is_active=True)
            co = Company(
                reference_number=f'CMP-S{suffix}',
                code=f'S{suffix}',
                name=f'CP4 PG Co {suffix}',
                country_code='IN',
                functional_currency='INR',
                primary_accounting_framework='INDIAN_AS',
                require_disposal_approval=True,
            )
            s.add_all([maker, checker1, checker2, co])
            s.flush()
            book = AssetBook(
                company_id=co.id,
                book_code='statutory',
                name='Statutory Book',
                book_type='statutory',
                accounting_framework='INDIAN_AS',
                currency='INR',
                fiscal_year_start_month=4,
                proration_mode='full_month',
                is_primary=True,
                status='active',
                effective_from=date(2026, 1, 1),
            )
            cat = AssetCategory(company_id=co.id, code=f'CAT-{suffix}', name='Equipment')
            s.add_all([book, cat])
            s.flush()
            asset = Asset(
                company_id=co.id,
                category_id=cat.id,
                asset_number=f'S{suffix}-AST-0001',
                status='in_stock',
                acquisition_date=date(2026, 4, 1),
                acquisition_cost=Decimal('10000.0000'),
            )
            s.add(asset)
            s.flush()
            s.add(
                AssetFinancial(
                    company_id=co.id,
                    book_id=book.id,
                    asset_id=asset.id,
                    capitalised_cost=Decimal('10000.0000'),
                    currency='INR',
                    depreciation_method='straight_line',
                    useful_life_months=12,
                    residual_value=Decimal('0.0000'),
                    depreciation_start_date=date(2026, 4, 1),
                    accumulated_depreciation=Decimal('0.0000'),
                    current_book_value=Decimal('10000.0000'),
                    financial_status='active',
                )
            )
            s.commit()
            co_id, book_id, cat_id, asset_id = co.id, book.id, cat.id, asset.id
            maker_id, c1_id, c2_id = maker.id, checker1.id, checker2.id

        # 1. Maker requests disposal -> two distinct checkers race approval -> exactly 1 succeeds (200), 1 returns 409
        with SessionLocal() as s:
            req = dispose_asset(
                s,
                co_id,
                asset_id,
                AssetDisposalCreate(
                    disposal_date=date(2026, 5, 1),
                    disposal_reason='sale',
                    disposal_method='direct_sale',
                    sale_proceeds=Decimal('8500.0000'),
                ),
                maker_id,
                book_id=book_id,
            )
            assert req.approval_status == 'pending_approval'

        barrier_d = threading.Barrier(2)

        def race_approve_disposal(approver_id: UUID):
            with SessionLocal() as sess:
                barrier_d.wait(timeout=15)
                try:
                    approve_asset_disposal(sess, co_id, asset_id, approver_id, book_id=book_id)
                    return 200
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fd1 = pool.submit(race_approve_disposal, c1_id)
            fd2 = pool.submit(race_approve_disposal, c2_id)
            assert sorted([fd1.result(), fd2.result()]) == [200, 409]

        # 2. Two distinct checkers race policy activation on same draft -> 1 succeeds (200), 1 returns 409
        with SessionLocal() as s:
            draft = create_category_policy_version(
                s,
                co_id,
                cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=36),
                maker_id,
                book_id=book_id,
            )
            draft_id = draft.id

        barrier_p = threading.Barrier(2)

        def race_activate_policy(approver_id: UUID):
            with SessionLocal() as sess:
                barrier_p.wait(timeout=15)
                try:
                    activate_category_policy_version(sess, co_id, cat_id, draft_id, approver_id, book_id=book_id)
                    return 200
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fp1 = pool.submit(race_activate_policy, c1_id)
            fp2 = pool.submit(race_activate_policy, c2_id)
            assert sorted([fp1.result(), fp2.result()]) == [200, 409]
    finally:
        engine.dispose()
