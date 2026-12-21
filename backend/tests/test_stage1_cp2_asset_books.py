"""Stage 1 CP2 Tests: AssetBook, Membership Book Scopes, Book-Scoped Schema, FX Metadata & PG16 Concurrency."""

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
    close_accounting_period,
    dispose_asset,
    generate_fiscal_year_periods,
    post_single_depreciation,
)
from app.models import (
    AccountingPeriod,
    Asset,
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    AuditEvent,
    Company,
    CompanyMembership,
    CompanyMembershipBookScope,
    Role,
    User,
)
from app.schemas import AssetDisposalCreate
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


def test_cp2_asset_book_lifecycle_constraints_and_isolation(client):
    co1 = client.post(
        '/api/v1/companies',
        json={'code': 'BKCO1', 'name': 'Book Co 1', 'localization_pack_code': 'IN-v1'},
    ).json()
    co2 = client.post(
        '/api/v1/companies',
        json={'code': 'BKCO2', 'name': 'Book Co 2', 'localization_pack_code': 'GLOBAL-v1'},
    ).json()

    # Each company has exactly 1 auto-provisioned primary statutory book
    books1 = client.get(f"/api/v1/companies/{co1['id']}/books").json()
    assert len(books1) == 1
    assert books1[0]['book_code'] == 'statutory'
    assert books1[0]['is_primary'] is True
    assert books1[0]['currency'] == 'INR'

    books2 = client.get(f"/api/v1/companies/{co2['id']}/books").json()
    assert len(books2) == 1
    assert books2[0]['currency'] == 'USD'
    assert books2[0]['accounting_framework'] == 'IFRS'

    # Create secondary Group IFRS book and Tax book seam
    grp_resp = client.post(
        f"/api/v1/companies/{co1['id']}/books",
        json={
            'book_code': 'group_ifrs',
            'name': 'Group IFRS Reporting Book',
            'book_type': 'group_reporting',
            'accounting_framework': 'IFRS',
            'currency': 'USD',
            'fiscal_year_start_month': 1,
            'proration_mode': 'pro_rata_daily',
            'is_primary': False,
            'effective_from': '2026-01-01',
        },
    )
    assert grp_resp.status_code == 201, grp_resp.text
    grp_book = grp_resp.json()

    tax_resp = client.post(
        f"/api/v1/companies/{co1['id']}/books",
        json={
            'book_code': 'tax_in',
            'name': 'India Tax Book Seam',
            'book_type': 'tax',
            'accounting_framework': 'INDIAN_AS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': 'full_month',
            'is_primary': False,
            'effective_from': '2026-04-01',
        },
    )
    assert tax_resp.status_code == 201, tax_resp.text

    # Duplicate book_code in same company -> 409
    dup = client.post(
        f"/api/v1/companies/{co1['id']}/books",
        json={
            'book_code': 'group_ifrs',
            'name': 'Duplicate',
            'book_type': 'group_reporting',
            'accounting_framework': 'IFRS',
            'currency': 'USD',
            'fiscal_year_start_month': 1,
            'proration_mode': 'full_month',
            'is_primary': False,
            'effective_from': '2026-01-01',
        },
    )
    assert dup.status_code == 409

    # Second primary book in same company -> 409 (enforced by partial unique index)
    second_primary = client.post(
        f"/api/v1/companies/{co1['id']}/books",
        json={
            'book_code': 'statutory_2',
            'name': 'Second Primary',
            'book_type': 'statutory',
            'accounting_framework': 'IND_AS',
            'currency': 'INR',
            'fiscal_year_start_month': 4,
            'proration_mode': 'full_month',
            'is_primary': True,
            'effective_from': '2026-04-01',
        },
    )
    assert second_primary.status_code == 409

    # Primary book cannot be deactivated -> 409
    deact_prim = client.patch(
        f"/api/v1/companies/{co1['id']}/books/{books1[0]['id']}",
        json={'status': 'inactive'},
    )
    assert deact_prim.status_code == 409

    # Secondary book can be deactivated -> 200; cross-company book access -> 404
    deact_sec = client.patch(
        f"/api/v1/companies/{co1['id']}/books/{grp_book['id']}",
        json={'status': 'inactive'},
    )
    assert deact_sec.status_code == 200
    assert deact_sec.json()['status'] == 'inactive'
    assert client.get(f"/api/v1/companies/{co2['id']}/books/{grp_book['id']}").status_code == 404


def test_cp2_multi_book_financial_isolation_and_fx_metadata(client, db_session):
    co = client.post(
        '/api/v1/companies',
        json={'code': 'MBCO', 'name': 'Multi-Book Corp', 'localization_pack_code': 'IN-v1'},
    ).json()
    cid = co['id']
    stat_book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    grp_book_id = client.post(
        f'/api/v1/companies/{cid}/books',
        json={
            'book_code': 'group_ifrs',
            'name': 'Group IFRS',
            'book_type': 'group_reporting',
            'accounting_framework': 'IFRS',
            'currency': 'USD',
            'fiscal_year_start_month': 1,
            'proration_mode': 'full_month',
            'is_primary': False,
            'effective_from': '2026-01-01',
        },
    ).json()['id']

    cat_id = client.get(f'/api/v1/companies/{cid}/categories').json()[0]['id']
    asset_id = client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': cat_id,
            'manufacturer': 'CNC Corp',
            'model': 'X500',
            'acquisition_date': '2026-04-01',
            'acquisition_cost': '83456.79',
        },
    ).json()['id']

    # Configure DIFFERENT financial profiles on the SAME asset in two books + Numeric(18,8) FX metadata
    fin_stat = client.put(
        f'/api/v1/companies/{cid}/books/{stat_book_id}/assets/{asset_id}/financial',
        json={
            'capitalised_cost': '83456.7900',
            'currency': 'INR',
            'transaction_currency': 'USD',
            'transaction_cost': '1000.0000',
            'historical_fx_rate': '83.45678912',
            'fx_rate_date': '2026-04-01',
            'fx_rate_source': 'RBI-REF',
            'depreciation_method': 'straight_line',
            'useful_life_months': 36,
            'residual_value': '4172.8400',
            'depreciation_start_date': '2026-04-01',
        },
    )
    assert fin_stat.status_code == 200, fin_stat.text
    assert Decimal(fin_stat.json()['historical_fx_rate']) == Decimal('83.45678912')
    assert fin_stat.json()['transaction_currency'] == 'USD'
    assert fin_stat.json()['book_id'] == stat_book_id

    fin_grp = client.put(
        f'/api/v1/companies/{cid}/books/{grp_book_id}/assets/{asset_id}/financial',
        json={
            'capitalised_cost': '1000.0000',
            'currency': 'USD',
            'depreciation_method': 'straight_line',
            'useful_life_months': 60,
            'residual_value': '0.0000',
            'depreciation_start_date': '2026-04-01',
        },
    )
    assert fin_grp.status_code == 200, fin_grp.text
    assert fin_grp.json()['book_id'] == grp_book_id
    assert fin_grp.json()['useful_life_months'] == 60

    # Generate FY periods independently for both books
    p_stat = client.post(
        f'/api/v1/companies/{cid}/books/{stat_book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert p_stat.status_code == 201
    p_grp = client.post(
        f'/api/v1/companies/{cid}/books/{grp_book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    )
    assert p_grp.status_code == 201

    # Close 2026-04 in statutory book ONLY -> statutory posting blocked (409), group_ifrs posting SUCCEEDS (201)
    apr_stat = next(p for p in p_stat.json() if p['period'] == '2026-04')
    close_res = client.post(f"/api/v1/companies/{cid}/books/{stat_book_id}/accounting-periods/{apr_stat['id']}/close")
    assert close_res.status_code == 200

    blocked_stat = client.post(
        f'/api/v1/companies/{cid}/books/{stat_book_id}/assets/{asset_id}/depreciation-entries',
        json={'period': '2026-04'},
    )
    assert blocked_stat.status_code == 409

    ok_grp = client.post(
        f'/api/v1/companies/{cid}/books/{grp_book_id}/assets/{asset_id}/depreciation-entries',
        json={'period': '2026-04'},
    )
    assert ok_grp.status_code == 201, ok_grp.text
    assert ok_grp.json()['book_id'] == grp_book_id

    # Category financial policies are isolated per book (drafted by asset_manager, activated by admin)
    role_am = db_session.scalar(select(Role).where(Role.scope == 'company', Role.code == 'asset_manager'))
    maker = User(email='cp2-pol-maker@example.invalid', password_hash=password_hasher.hash('Secret-Pass-123!'), is_active=True)
    db_session.add(maker)
    db_session.flush()
    db_session.add(CompanyMembership(company_id=UUID(cid), user_id=maker.id, role_id=role_am.id, status='active'))
    db_session.commit()

    # Login as maker to draft policies in both books
    assert client.post('/api/v1/auth/login', json={'email': 'cp2-pol-maker@example.invalid', 'password': 'Secret-Pass-123!'}).status_code == 200
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']
    pol_stat = client.post(
        f'/api/v1/companies/{cid}/books/{stat_book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 36, 'residual_value_percent': '5.00'},
    )
    pol_grp = client.post(
        f'/api/v1/companies/{cid}/books/{grp_book_id}/policies/{cat_id}/versions',
        json={'effective_from': '2026-04-01', 'useful_life_months': 60, 'residual_value_percent': '0.00'},
    )
    assert pol_stat.status_code == 201 and pol_grp.status_code == 201

    # Login back as admin (checker) to activate both
    assert client.post('/api/v1/auth/login', json={'email': 'test-admin@example.invalid', 'password': 'Correct-Horse-42!'}).status_code == 200
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']
    assert client.post(
        f"/api/v1/companies/{cid}/books/{stat_book_id}/policies/{cat_id}/versions/{pol_stat.json()['id']}/activate"
    ).status_code == 200
    assert client.post(
        f"/api/v1/companies/{cid}/books/{grp_book_id}/policies/{cat_id}/versions/{pol_grp.json()['id']}/activate"
    ).status_code == 200
    assert client.get(f'/api/v1/companies/{cid}/books/{stat_book_id}/policies/{cat_id}').json()['useful_life_months'] == 36
    assert client.get(f'/api/v1/companies/{cid}/books/{grp_book_id}/policies/{cat_id}').json()['useful_life_months'] == 60


def test_cp2_membership_book_scope_and_db_constraints(client, db_session):
    co1 = client.post('/api/v1/companies', json={'code': 'BKS1', 'name': 'Book Scope Co 1'}).json()
    co2 = client.post('/api/v1/companies', json={'code': 'BKS2', 'name': 'Book Scope Co 2'}).json()
    cid1, cid2 = co1['id'], co2['id']

    stat_id = client.get(f'/api/v1/companies/{cid1}/books').json()[0]['id']
    grp_id = client.post(
        f'/api/v1/companies/{cid1}/books',
        json={
            'book_code': 'group_ifrs',
            'name': 'Group IFRS',
            'book_type': 'group_reporting',
            'accounting_framework': 'IFRS',
            'currency': 'USD',
            'fiscal_year_start_month': 1,
            'proration_mode': 'full_month',
            'is_primary': False,
            'effective_from': '2026-01-01',
        },
    ).json()['id']
    co2_book_id = client.get(f'/api/v1/companies/{cid2}/books').json()[0]['id']

    # DB composite FK rejects cross-company book_id on AssetFinancial
    cat1 = client.get(f'/api/v1/companies/{cid1}/categories').json()[0]['id']
    asset1 = client.post(
        f'/api/v1/companies/{cid1}/assets',
        json={'category_id': cat1, 'model': 'Server'},
    ).json()['id']

    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AssetFinancial(
                    company_id=UUID(cid1),
                    book_id=UUID(co2_book_id),  # belongs to co2!
                    asset_id=UUID(asset1),
                    capitalised_cost=Decimal('1000.00'),
                    currency='INR',
                    depreciation_method='straight_line',
                    useful_life_months=12,
                    residual_value=Decimal('0.00'),
                    depreciation_start_date=date(2026, 1, 1),
                    accumulated_depreciation=Decimal('0.00'),
                    current_book_value=Decimal('1000.00'),
                    financial_status='active',
                )
            )
            db_session.flush()

    # DB NOT NULL rejects book_id=None on AssetFinancial
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                AssetFinancial(
                    company_id=UUID(cid1),
                    book_id=None,  # type: ignore[arg-type]
                    asset_id=UUID(asset1),
                    capitalised_cost=Decimal('1000.00'),
                    currency='INR',
                    depreciation_method='straight_line',
                    useful_life_months=12,
                    residual_value=Decimal('0.00'),
                    depreciation_start_date=date(2026, 1, 1),
                    accumulated_depreciation=Decimal('0.00'),
                    current_book_value=Decimal('1000.00'),
                    financial_status='active',
                )
            )
            db_session.flush()

    # Create a book-restricted asset_manager scoped ONLY to stat_id
    role = db_session.scalar(select(Role).where(Role.scope == 'company', Role.code == 'asset_manager'))
    user = User(email='book-scoped@example.invalid', password_hash=password_hasher.hash('Secret-Pass-123!'), is_active=True)
    db_session.add(user)
    db_session.flush()
    membership = CompanyMembership(company_id=UUID(cid1), user_id=user.id, role_id=role.id, status='active')
    db_session.add(membership)
    db_session.flush()
    db_session.add(
        CompanyMembershipBookScope(
            company_id=UUID(cid1),
            membership_id=membership.id,
            book_id=UUID(stat_id),
            is_active=True,
        )
    )
    db_session.commit()

    # Cross-company book scope rejected by composite FK
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CompanyMembershipBookScope(
                    company_id=UUID(cid1),
                    membership_id=membership.id,
                    book_id=UUID(co2_book_id),
                    is_active=True,
                )
            )
            db_session.flush()

    # Login as book-scoped user
    login = client.post('/api/v1/auth/login', json={'email': 'book-scoped@example.invalid', 'password': 'Secret-Pass-123!'})
    assert login.status_code == 200
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']

    # Permitted: GET /books returns only stat_id; configuring financial profile in stat_id succeeds
    listed = client.get(f'/api/v1/companies/{cid1}/books').json()
    assert [b['id'] for b in listed] == [stat_id]
    ok_put = client.put(
        f'/api/v1/companies/{cid1}/books/{stat_id}/assets/{asset1}/financial',
        json={
            'capitalised_cost': '1200.00',
            'currency': 'INR',
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-01-01',
        },
    )
    assert ok_put.status_code == 200

    # Denied: accessing or mutating grp_id returns 403 and emits authz.scope.denied audit event
    denied_get = client.get(f'/api/v1/companies/{cid1}/books/{grp_id}')
    assert denied_get.status_code == 403
    denied_put = client.put(
        f'/api/v1/companies/{cid1}/books/{grp_id}/assets/{asset1}/financial',
        json={
            'capitalised_cost': '1200.00',
            'currency': 'USD',
            'depreciation_method': 'straight_line',
            'useful_life_months': 12,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-01-01',
        },
    )
    assert denied_put.status_code == 403

    denied_event = db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.company_id == UUID(cid1),
            AuditEvent.action == 'authz.scope.denied',
            AuditEvent.actor_id == user.id,
        )
    )
    assert denied_event is not None
    assert denied_event.changes.get('scope_type') == 'book'

    # High-2: Report endpoints enforce book scope (403 on unauthorized book, 200 on authorized book)
    assert client.get(f'/api/v1/companies/{cid1}/books/{grp_id}/reports/asset-depreciation').status_code == 403
    assert client.get(f'/api/v1/companies/{cid1}/books/{grp_id}/reports/asset-disposals').status_code == 403
    assert client.get(f'/api/v1/companies/{cid1}/books/{stat_id}/reports/asset-depreciation').status_code == 200

    # High-1: Deactivating all book scope rows MUST fail closed (403), NEVER escalate to unrestricted!
    scope_row = db_session.scalar(
        select(CompanyMembershipBookScope).where(
            CompanyMembershipBookScope.membership_id == membership.id,
            CompanyMembershipBookScope.book_id == UUID(stat_id),
        )
    )
    scope_row.is_active = False
    db_session.commit()
    assert client.get(f'/api/v1/companies/{cid1}/books').json() == []
    assert client.get(f'/api/v1/companies/{cid1}/books/{stat_id}').status_code == 403


def test_cp2_alembic_upgrade_downgrade_reupgrade_sqlite(tmp_path):
    """Test CP2 Alembic upgrade -> downgrade -> re-upgrade on SQLite from CP1 baseline schema."""
    db_file = tmp_path / 'cp2_alembic_test.sqlite'
    db_url = f'sqlite:///{db_file.as_posix()}'

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261221_s1_meta_precision')"))
            conn.execute(text(
                'CREATE TABLE currency_registry (code VARCHAR(3) PRIMARY KEY NOT NULL, name VARCHAR(120) NOT NULL, '
                'minor_unit_scale INTEGER NOT NULL, rounding_mode VARCHAR(24) NOT NULL, is_active BOOLEAN NOT NULL)'
            ))
            conn.execute(text("INSERT INTO currency_registry VALUES ('INR', 'Indian Rupee', 2, 'ROUND_HALF_UP', 1)"))
            conn.execute(text(
                'CREATE TABLE localization_packs (code VARCHAR(32) PRIMARY KEY NOT NULL, version VARCHAR(16) NOT NULL, '
                'country_code VARCHAR(2), name VARCHAR(120) NOT NULL, default_currency VARCHAR(3) NOT NULL, '
                'default_fy_start_month INTEGER NOT NULL, default_accounting_framework VARCHAR(32) NOT NULL, '
                'default_proration_mode VARCHAR(16) NOT NULL, default_residual_percent NUMERIC(5,2) NOT NULL, is_active BOOLEAN NOT NULL)'
            ))
            conn.execute(text(
                'CREATE TABLE companies (id CHAR(32) PRIMARY KEY NOT NULL, reference_number VARCHAR(32) NOT NULL UNIQUE, '
                'code VARCHAR(32) NOT NULL UNIQUE, name VARCHAR(160) NOT NULL, is_active BOOLEAN NOT NULL DEFAULT 1, '
                'fiscal_year_start_month INTEGER NOT NULL DEFAULT 4, depreciation_proration_mode VARCHAR(16) NOT NULL DEFAULT "full_month", '
                'functional_currency VARCHAR(3), primary_accounting_framework VARCHAR(32), localization_pack_code VARCHAR(32))'
            ))
            conn.execute(text(
                'CREATE TABLE company_memberships (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'UNIQUE(company_id, id))'
            ))
            conn.execute(text(
                'CREATE TABLE assets (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, UNIQUE(company_id, id))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_categories (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, UNIQUE(company_id, id))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_financials (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, capitalised_cost NUMERIC(18,4) NOT NULL, '
                'CONSTRAINT uq_asset_financials_company_asset UNIQUE (company_id, asset_id))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_depreciation_entries (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, period VARCHAR(7) NOT NULL, '
                'CONSTRAINT uq_asset_deprec_entries_company_asset_period UNIQUE (company_id, asset_id, period))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_disposals (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, disposal_date DATE NOT NULL, '
                'CONSTRAINT uq_asset_disposals_company_asset UNIQUE (company_id, asset_id))'
            ))
            conn.execute(text(
                'CREATE TABLE accounting_periods (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'fiscal_year_label VARCHAR(16) NOT NULL, period VARCHAR(7) NOT NULL, status VARCHAR(16) NOT NULL, '
                'CONSTRAINT uq_accounting_periods_company_period UNIQUE (company_id, period))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_category_financial_policies (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'category_id CHAR(32) NOT NULL, '
                'CONSTRAINT uq_cat_fin_policies_company_category UNIQUE (company_id, category_id))'
            ))
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261222_s1_asset_books')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        assert 'asset_books' in tables
        assert 'company_membership_book_scopes' in tables
        for tbl in (
            'asset_financials',
            'asset_depreciation_entries',
            'asset_disposals',
            'accounting_periods',
            'asset_category_financial_policies',
        ):
            cols = {c['name']: c for c in insp.get_columns(tbl)}
            assert 'book_id' in cols and cols['book_id']['nullable'] is False
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', '20261221_s1_meta_precision')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        assert 'asset_books' not in tables
        assert 'company_membership_book_scopes' not in tables
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261222_s1_asset_books')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261222_s1_asset_books'
    finally:
        engine.dispose()


def test_pg16_cp2_migration_catalog_and_constraints():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', '20261222_s1_asset_books')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261222_s1_asset_books'

            # Verify non-null book_id on all 5 tables
            for tbl in (
                'asset_financials',
                'asset_depreciation_entries',
                'asset_disposals',
                'accounting_periods',
                'asset_category_financial_policies',
            ):
                is_nullable = conn.execute(
                    text(
                        "SELECT is_nullable FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t AND column_name = 'book_id'"
                    ),
                    {'t': tbl},
                ).scalar_one()
                assert is_nullable == 'NO', f'{tbl}.book_id must be NOT NULL'

            # Verify assets does NOT have book_id
            asset_book_col = conn.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'assets' AND column_name = 'book_id'"
                )
            ).scalar_one_or_none()
            assert asset_book_col is None

            # Verify FX rate columns are Numeric(18, 8)
            for tbl, col in (('asset_financials', 'historical_fx_rate'), ('asset_disposals', 'disposal_fx_rate')):
                row = conn.execute(
                    text(
                        "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
                    ),
                    {'t': tbl, 'c': col},
                ).one()
                assert (row[0], row[1]) == (18, 8), f'{tbl}.{col} got {row}'

            # Verify composite FKs and target unique constraints exist
            constraints = {
                (r[0], r[1])
                for r in conn.execute(
                    text(
                        "SELECT table_name, constraint_name FROM information_schema.table_constraints "
                        "WHERE table_schema = 'public'"
                    )
                ).all()
            }
            expected_constraints = {
                ('asset_books', 'uq_asset_books_company_id_id'),
                ('asset_books', 'uq_asset_books_company_book_code'),
                ('company_membership_book_scopes', 'fk_membership_book_scopes_company_membership'),
                ('company_membership_book_scopes', 'fk_membership_book_scopes_company_book'),
                ('asset_financials', 'uq_asset_financials_company_book_asset'),
                ('asset_financials', 'fk_asset_financials_company_book'),
                ('asset_depreciation_entries', 'uq_asset_deprec_entries_company_book_asset_period'),
                ('asset_depreciation_entries', 'fk_asset_deprec_entries_company_book_asset'),
                ('asset_disposals', 'uq_asset_disposals_company_book_asset'),
                ('asset_disposals', 'fk_asset_disposals_company_book_asset'),
                ('accounting_periods', 'uq_accounting_periods_company_book_period'),
                ('accounting_periods', 'fk_accounting_periods_company_book'),
                ('asset_category_financial_policies', 'uq_cat_fin_policies_company_book_category'),
                ('asset_category_financial_policies', 'fk_cat_fin_policies_company_book'),
            }
            assert expected_constraints.issubset(constraints)
    finally:
        engine.dispose()

    # Downgrade -> re-upgrade round-trip
    _run_alembic(db_url, 'downgrade', '20261221_s1_meta_precision')
    _run_alembic(db_url, 'upgrade', '20261222_s1_asset_books')


def test_pg16_cp2_barrier_concurrency_multi_book_and_period_close():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    engine = create_engine(db_url, pool_size=10, max_overflow=5, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    try:
        with SessionLocal() as s:
            seed_security_defaults(s)
            seed_currency_and_localization_defaults(s)
            suffix = uuid4().hex[:6]
            user = User(email=f'pg-cp2-{suffix}@example.invalid', password_hash='unused', is_active=True)
            co = Company(
                reference_number=f'CMP-B{suffix}',
                code=f'B{suffix}',
                name=f'CP2 PG Co {suffix}',
                country_code='IN',
                functional_currency='INR',
                primary_accounting_framework='INDIAN_AS',
            )
            s.add_all([user, co])
            s.flush()
            book_a = AssetBook(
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
            book_b = AssetBook(
                company_id=co.id,
                book_code='group_ifrs',
                name='Group IFRS Book',
                book_type='group_reporting',
                accounting_framework='IFRS',
                currency='USD',
                fiscal_year_start_month=1,
                proration_mode='full_month',
                is_primary=False,
                status='active',
                effective_from=date(2026, 1, 1),
            )
            cat = AssetCategory(company_id=co.id, code=f'CAT-{suffix}', name='Machinery')
            s.add_all([book_a, book_b, cat])
            s.flush()
            asset1 = Asset(
                company_id=co.id,
                category_id=cat.id,
                asset_number=f'B{suffix}-AST-0001',
                status='in_stock',
                acquisition_date=date(2026, 4, 1),
                acquisition_cost=Decimal('12000.0000'),
            )
            asset2 = Asset(
                company_id=co.id,
                category_id=cat.id,
                asset_number=f'B{suffix}-AST-0002',
                status='in_stock',
                acquisition_date=date(2026, 4, 1),
                acquisition_cost=Decimal('12000.0000'),
            )
            s.add_all([asset1, asset2])
            s.flush()
            for a in (asset1, asset2):
                for bk, life in ((book_a, 12), (book_b, 24)):
                    s.add(
                        AssetFinancial(
                            company_id=co.id,
                            book_id=bk.id,
                            asset_id=a.id,
                            capitalised_cost=Decimal('12000.0000'),
                            currency=bk.currency,
                            depreciation_method='straight_line',
                            useful_life_months=life,
                            residual_value=Decimal('0.0000'),
                            depreciation_start_date=date(2026, 4, 1),
                            accumulated_depreciation=Decimal('0.0000'),
                            current_book_value=Decimal('12000.0000'),
                            financial_status='active',
                        )
                    )
            s.commit()
            co_id, user_id, book_a_id, book_b_id = co.id, user.id, book_a.id, book_b.id
            asset1_id, asset2_id = asset1.id, asset2.id

        # Generate FY periods for both books
        with SessionLocal() as s:
            periods_a = generate_fiscal_year_periods(s, co_id, 2026, user_id, book_id=book_a_id)
            generate_fiscal_year_periods(s, co_id, 2026, user_id, book_id=book_b_id)
            may_a_id = next(p.id for p in periods_a if p.period == '2026-05')

        # (A) Concurrent postings on SAME asset in DIFFERENT books (Book A & Book B) -> both succeed, 0 deadlocks
        barrier_a = threading.Barrier(2)

        def post_in_book(target_book_id: UUID):
            with SessionLocal() as sess:
                barrier_a.wait(timeout=15)
                entry = post_single_depreciation(sess, co_id, asset1_id, '2026-04', user_id, book_id=target_book_id)
                return entry.depreciation_amount

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(post_in_book, book_a_id)
            f2 = pool.submit(post_in_book, book_b_id)
            amt_a, amt_b = f1.result(), f2.result()
        assert amt_a == Decimal('1000.00')
        assert amt_b == Decimal('500.00')

        # (B) Concurrent postings on SAME asset, SAME book, SAME period -> 1 succeeds, 1 returns 409
        barrier_b = threading.Barrier(2)

        def race_same_book():
            with SessionLocal() as sess:
                barrier_b.wait(timeout=15)
                try:
                    post_single_depreciation(sess, co_id, asset2_id, '2026-04', user_id, book_id=book_a_id)
                    return 201
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fb1 = pool.submit(race_same_book)
            fb2 = pool.submit(race_same_book)
            results_b = sorted([fb1.result(), fb2.result()])
        assert results_b == [201, 409]

        # (C) Concurrent period close vs. financial posting in SAME book -> serializes cleanly, 0 deadlocks
        barrier_c = threading.Barrier(2)

        def do_close():
            with SessionLocal() as sess:
                barrier_c.wait(timeout=15)
                close_accounting_period(sess, co_id, may_a_id, user_id, book_id=book_a_id)
                return 'closed'

        def do_post_may():
            with SessionLocal() as sess:
                barrier_c.wait(timeout=15)
                try:
                    post_single_depreciation(sess, co_id, asset1_id, '2026-05', user_id, book_id=book_a_id)
                    return 'posted'
                except HTTPException as exc:
                    return f'rejected:{exc.status_code}'

        with ThreadPoolExecutor(max_workers=2) as pool:
            fc1 = pool.submit(do_close)
            fc2 = pool.submit(do_post_may)
            rc1, rc2 = fc1.result(), fc2.result()
        assert rc1 == 'closed'
        assert rc2 in ('posted', 'rejected:409')

        # (D) Concurrent disposal vs. depreciation on SAME asset in Book A (2026-06) -> 0 deadlocks, consistent state
        barrier_d = threading.Barrier(2)

        def do_dispose():
            with SessionLocal() as sess:
                barrier_d.wait(timeout=15)
                try:
                    dispose_asset(
                        sess,
                        co_id,
                        asset2_id,
                        AssetDisposalCreate(
                            disposal_date=date(2026, 6, 15),
                            disposal_reason='sale',
                            disposal_method='direct_sale',
                            sale_proceeds=Decimal('8000.0000'),
                            transaction_currency='USD',
                            transaction_proceeds=Decimal('95.5000'),
                            disposal_fx_rate=Decimal('83.76963351'),
                        ),
                        user_id,
                        book_id=book_a_id,
                    )
                    return 'disposed'
                except HTTPException as exc:
                    return f'dispose_err:{exc.status_code}'

        def do_post_jun():
            with SessionLocal() as sess:
                barrier_d.wait(timeout=15)
                try:
                    post_single_depreciation(sess, co_id, asset2_id, '2026-06', user_id, book_id=book_a_id)
                    return 'posted'
                except HTTPException as exc:
                    return f'post_err:{exc.status_code}'

        with ThreadPoolExecutor(max_workers=2) as pool:
            fd1 = pool.submit(do_dispose)
            fd2 = pool.submit(do_post_jun)
            rd1, rd2 = fd1.result(), fd2.result()
        assert rd1 == 'disposed'
        assert rd2 in ('posted', 'post_err:422')
    finally:
        engine.dispose()
