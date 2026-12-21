"""Stage 1 CP3 Tests: Immutable Policy Versioning, Custom/Stub Periods (L-3/M-10), N-2 Scope & N-3 Telemetry."""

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
from sqlalchemy.orm import sessionmaker

from app.authentication import password_hasher
from app.currency_service import seed_currency_and_localization_defaults
from app.finance_service import (
    activate_category_policy_version,
    create_category_policy_version,
    create_custom_accounting_period,
)
from app.models import (
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AuditEvent,
    Company,
    CompanyMembership,
    CompanyMembershipScope,
    Role,
    Site,
    User,
)
from app.schemas import AccountingPeriodCustomCreate, AssetCategoryFinancialPolicyVersionCreate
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


def test_cp3_immutable_policy_version_lifecycle_and_resolution(client, db_session):
    co = client.post(
        '/api/v1/companies',
        json={'code': 'CP3POL', 'name': 'Policy Version Corp', 'localization_pack_code': 'IN-v1'},
    ).json()
    cid = co['id']
    book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']
    cat_id = client.get(f'/api/v1/companies/{cid}/categories').json()[0]['id']

    # Provision a distinct approver (company_administrator) to satisfy CP4 maker-checker SoD
    role_ca = db_session.scalar(select(Role).where(Role.scope == 'company', Role.code == 'company_administrator'))
    approver = User(email='cp3-approver@example.invalid', password_hash=password_hasher.hash('Secret-Pass-123!'), is_active=True)
    db_session.add(approver)
    db_session.flush()
    db_session.add(CompanyMembership(company_id=UUID(cid), user_id=approver.id, role_id=role_ca.id, status='active'))
    db_session.commit()

    def _login(email: str, pw: str):
        assert client.post('/api/v1/auth/login', json={'email': email, 'password': pw}).status_code == 200
        client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']

    # 1. Create v1 in draft (by maker = test-admin)
    v1_res = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={
            'effective_from': '2026-04-01',
            'useful_life_months': 36,
            'residual_value_percent': '5.00',
            'change_reason': 'Initial FY2026 policy',
        },
    )
    assert v1_res.status_code == 201, v1_res.text
    v1 = v1_res.json()
    assert v1['version_number'] == 1
    assert v1['status'] == 'draft'

    # 2. Edit v1 while draft -> allowed (200)
    edit_v1 = client.patch(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}",
        json={'useful_life_months': 48},
    )
    assert edit_v1.status_code == 200
    assert edit_v1.json()['useful_life_months'] == 48

    # 3. Activate v1 (by distinct approver) -> becomes active
    _login('cp3-approver@example.invalid', 'Secret-Pass-123!')
    act_v1 = client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}/activate"
    )
    assert act_v1.status_code == 200
    assert act_v1.json()['status'] == 'active'
    assert act_v1.json()['approved_by_id'] is not None

    # 4. Active policy is strictly immutable -> 409
    _login('test-admin@example.invalid', 'Correct-Horse-42!')
    mut_active = client.patch(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}",
        json={'useful_life_months': 60},
    )
    assert mut_active.status_code == 409

    # 5. Create v2 draft with overlapping effective_from (same date as v1) -> activation rejected (409)
    v2 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions',
        json={
            'effective_from': '2026-04-01',
            'useful_life_months': 60,
            'residual_value_percent': '5.00',
            'change_reason': 'Mid-year life revision',
        },
    ).json()
    assert v2['version_number'] == 2
    _login('cp3-approver@example.invalid', 'Secret-Pass-123!')
    assert client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v2['id']}/activate"
    ).status_code == 409

    # 6. Update v2 draft to non-overlapping effective_from=2026-10-01 -> activate atomically supersedes v1
    _login('test-admin@example.invalid', 'Correct-Horse-42!')
    assert client.patch(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v2['id']}",
        json={'effective_from': '2026-10-01'},
    ).status_code == 200
    _login('cp3-approver@example.invalid', 'Secret-Pass-123!')
    act_v2 = client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v2['id']}/activate"
    )
    assert act_v2.status_code == 200
    assert act_v2.json()['status'] == 'active'

    versions = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions'
    ).json()
    by_ver = {row['version_number']: row for row in versions}
    assert by_ver[1]['status'] == 'superseded'
    assert by_ver[1]['effective_to'] == '2026-09-30'
    assert by_ver[2]['status'] == 'active'
    assert by_ver[2]['effective_to'] is None

    # 7. Superseded policy is immutable and cannot be re-activated
    assert client.patch(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}",
        json={'useful_life_months': 24},
    ).status_code == 409
    assert client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/versions/{v1['id']}/activate"
    ).status_code == 409

    # 8. Deterministic point-in-time resolution
    r1 = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/resolve?as_of_date=2026-06-15'
    )
    assert r1.status_code == 200 and r1.json()['version_number'] == 1 and r1.json()['useful_life_months'] == 48

    r2 = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/resolve?as_of_date=2026-10-01'
    )
    assert r2.status_code == 200 and r2.json()['version_number'] == 2 and r2.json()['useful_life_months'] == 60

    r_none = client.get(
        f'/api/v1/companies/{cid}/books/{book_id}/policies/{cat_id}/resolve?as_of_date=2025-12-31'
    )
    assert r_none.status_code == 404


def test_cp3_custom_stub_periods_and_m10_fiscal_year_authority(client):
    co = client.post(
        '/api/v1/companies',
        json={'code': 'CP3FY', 'name': 'Stub Period Corp', 'localization_pack_code': 'IN-v1'},
    ).json()
    cid = co['id']
    book_id = client.get(f'/api/v1/companies/{cid}/books').json()[0]['id']

    # 1. Create custom stub period (Jan-Mar 2026 transition stub)
    stub_res = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-STUB',
            'period': '2026-STUB-Q1',
            'period_type': 'stub',
            'start_date': '2026-01-01',
            'end_date': '2026-03-31',
        },
    )
    assert stub_res.status_code == 201, stub_res.text
    stub = stub_res.json()
    assert stub['period_type'] == 'stub'

    # 2. Overlapping custom period rejected (409)
    overlap_res = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/custom',
        json={
            'fiscal_year_label': 'FY2026-X',
            'period': '2026-OVERLAP',
            'period_type': 'custom',
            'start_date': '2026-03-15',
            'end_date': '2026-04-15',
        },
    )
    assert overlap_res.status_code == 409

    # 3. Close and reopen custom stub period works cleanly
    assert client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{stub['id']}/close"
    ).status_code == 200
    assert client.post(
        f"/api/v1/companies/{cid}/books/{book_id}/accounting-periods/{stub['id']}/reopen",
        json={'reason': 'Audit adjustment during stub close'},
    ).status_code == 200

    # 4. M-10: Updating primary book fiscal_year_start_month=1 synchronizes Company and drives generate-fy
    upd_book = client.patch(
        f'/api/v1/companies/{cid}/books/{book_id}',
        json={'fiscal_year_start_month': 1},
    )
    assert upd_book.status_code == 200
    assert client.get(f'/api/v1/companies/{cid}/settings').json()['fiscal_year_start_month'] == 1

    # Generating FY2026 (Jan-Dec 2026) overlaps 2026-STUB-Q1 -> rejected (409)
    assert client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2026},
    ).status_code == 409

    # Generating FY2027 (Jan-Dec 2027) succeeds with Jan-Dec labels driven by AssetBook
    fy27 = client.post(
        f'/api/v1/companies/{cid}/books/{book_id}/accounting-periods/generate-fy',
        json={'fiscal_year_start_year': 2027},
    )
    assert fy27.status_code == 201
    assert fy27.json()[0]['fiscal_year_label'] == 'FY2027'
    assert fy27.json()[0]['period'] == '2027-01'
    assert fy27.json()[-1]['period'] == '2027-12'

    # Updating legacy Company settings synchronizes primary book
    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'fiscal_year_start_month': 7, 'reason': 'Aligning fiscal calendar to July start'},
    ).status_code == 200
    assert client.get(f'/api/v1/companies/{cid}/books/{book_id}').json()['fiscal_year_start_month'] == 7


def test_cp3_n2_organization_settings_scope_and_n3_telemetry(client, db_session):
    co = client.post('/api/v1/companies', json={'code': 'CP3SEC', 'name': 'Scope Co'}).json()
    cid = co['id']
    site_a = client.post(f'/api/v1/companies/{cid}/sites', json={'code': 'SA', 'name': 'Site A'}).json()['id']

    # Create a site-restricted company_administrator (has company.read & company.update, but scoped to Site A)
    role = db_session.scalar(select(Role).where(Role.scope == 'company', Role.code == 'company_administrator'))
    user = User(email='site-admin-cp3@example.invalid', password_hash=password_hasher.hash('Secret-Pass-123!'), is_active=True)
    db_session.add(user)
    db_session.flush()
    membership = CompanyMembership(company_id=UUID(cid), user_id=user.id, role_id=role.id, status='active')
    db_session.add(membership)
    db_session.flush()
    db_session.add(CompanyMembershipScope(company_id=UUID(cid), membership_id=membership.id, site_id=UUID(site_a)))
    db_session.commit()

    # Login as site-restricted company_administrator
    login = client.post('/api/v1/auth/login', json={'email': 'site-admin-cp3@example.invalid', 'password': 'Secret-Pass-123!'})
    assert login.status_code == 200
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']

    # N-2: Both GET and PUT /companies/{cid}/settings MUST be denied (403)
    assert client.get(f'/api/v1/companies/{cid}/settings').status_code == 403
    assert client.put(
        f'/api/v1/companies/{cid}/settings',
        json={'fiscal_year_start_month': 1, 'reason': 'Unauthorized site admin attempt'},
    ).status_code == 403

    # N-3: Verify structured authz.scope.denied telemetry emitted (exactly 2 events, no secrets/PII)
    events = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.company_id == UUID(cid),
            AuditEvent.action == 'authz.scope.denied',
            AuditEvent.actor_id == user.id,
        )
    ).all()
    assert len(events) == 2
    for ev in events:
        assert ev.outcome == 'denied'
        assert ev.changes['scope_type'] == 'company_wide'
        assert ev.changes['denial_reason'] == 'site_restricted_actor_denied_company_wide_operation'
        assert ev.changes['attempted_action'] in ('company.settings.read', 'company.settings.update')


def test_cp3_alembic_upgrade_downgrade_reupgrade_sqlite(tmp_path):
    """Test CP3 Alembic upgrade -> downgrade -> re-upgrade on SQLite from CP2 baseline schema."""
    db_file = tmp_path / 'cp3_alembic_test.sqlite'
    db_url = f'sqlite:///{db_file.as_posix()}'

    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261222_s1_asset_books')"))
            conn.execute(text('CREATE TABLE users (id CHAR(32) PRIMARY KEY NOT NULL)'))
            conn.execute(text('CREATE TABLE companies (id CHAR(32) PRIMARY KEY NOT NULL)'))
            conn.execute(text('CREATE TABLE asset_books (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, UNIQUE(company_id, id))'))
            conn.execute(text('CREATE TABLE asset_categories (id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, UNIQUE(company_id, id))'))
            conn.execute(text(
                'CREATE TABLE accounting_periods ('
                'id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, book_id CHAR(32) NOT NULL, '
                'fiscal_year_label VARCHAR(16) NOT NULL, period VARCHAR(7) NOT NULL, '
                'start_date DATE NOT NULL, end_date DATE NOT NULL, status VARCHAR(16) NOT NULL)'
            ))
            conn.execute(text(
                'CREATE TABLE asset_category_financial_policies ('
                'id CHAR(32) PRIMARY KEY NOT NULL, company_id CHAR(32) NOT NULL, '
                'book_id CHAR(32) NOT NULL, category_id CHAR(32) NOT NULL, '
                'CONSTRAINT uq_cat_fin_policies_company_book_category UNIQUE (company_id, book_id, category_id))'
            ))
            # Seed a pre-existing CP2 policy row to verify Critical-1 status='active' backfill
            conn.execute(text("INSERT INTO companies (id) VALUES ('11111111111111111111111111111111')"))
            conn.execute(text("INSERT INTO asset_books (id, company_id) VALUES ('22222222222222222222222222222222', '11111111111111111111111111111111')"))
            conn.execute(text("INSERT INTO asset_categories (id, company_id) VALUES ('33333333333333333333333333333333', '11111111111111111111111111111111')"))
            conn.execute(text(
                "INSERT INTO asset_category_financial_policies (id, company_id, book_id, category_id) "
                "VALUES ('44444444444444444444444444444444', '11111111111111111111111111111111', "
                "'22222222222222222222222222222222', '33333333333333333333333333333333')"
            ))
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261223_s1_policy_versions')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        pol_cols = {c['name'] for c in insp.get_columns('asset_category_financial_policies')}
        assert {'version_number', 'effective_from', 'effective_to', 'status', 'approved_by_id'}.issubset(pol_cols)
        per_cols = {c['name'] for c in insp.get_columns('accounting_periods')}
        assert 'period_type' in per_cols
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261223_s1_policy_versions'
            backfilled_status = conn.execute(
                text("SELECT status FROM asset_category_financial_policies WHERE id = '44444444444444444444444444444444'")
            ).scalar_one()
            assert backfilled_status == 'active'
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', '20261222_s1_asset_books')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        pol_cols = {c['name'] for c in insp.get_columns('asset_category_financial_policies')}
        assert 'version_number' not in pol_cols
        per_cols = {c['name'] for c in insp.get_columns('accounting_periods')}
        assert 'period_type' not in per_cols
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261223_s1_policy_versions')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261223_s1_policy_versions'
    finally:
        engine.dispose()


def test_pg16_cp3_migration_catalog_and_constraints():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', '20261223_s1_policy_versions')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            assert conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one() == '20261223_s1_policy_versions'
            per_len = conn.execute(
                text(
                    "SELECT character_maximum_length FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'accounting_periods' AND column_name = 'period'"
                )
            ).scalar_one()
            assert per_len == 16

            constraints = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT constraint_name FROM information_schema.table_constraints "
                        "WHERE table_schema = 'public' AND table_name = 'asset_category_financial_policies'"
                    )
                ).all()
            }
            assert 'uq_cat_fin_policies_company_book_cat_ver' in constraints

            indexes = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT indexname FROM pg_indexes "
                        "WHERE schemaname = 'public' AND tablename = 'asset_category_financial_policies'"
                    )
                ).all()
            }
            assert 'uq_cat_fin_policies_active_scope' in indexes
    finally:
        engine.dispose()

    _run_alembic(db_url, 'downgrade', '20261222_s1_asset_books')
    _run_alembic(db_url, 'upgrade', '20261223_s1_policy_versions')


def test_pg16_cp3_concurrent_policy_activation_and_period_overlap():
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
            user = User(email=f'pg-cp3-{suffix}@example.invalid', password_hash='unused', is_active=True)
            approver = User(email=f'pg-cp3-appr-{suffix}@example.invalid', password_hash='unused', is_active=True)
            co = Company(
                reference_number=f'CMP-P{suffix}',
                code=f'P{suffix}',
                name=f'CP3 PG Co {suffix}',
                country_code='IN',
                functional_currency='INR',
                primary_accounting_framework='INDIAN_AS',
            )
            s.add_all([user, approver, co])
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
            cat = AssetCategory(company_id=co.id, code=f'CAT-{suffix}', name='Plant')
            s.add_all([book, cat])
            s.commit()
            co_id, book_id, cat_id, user_id, approver_id = co.id, book.id, cat.id, user.id, approver.id

        # Create 2 draft policy versions with the SAME effective_from and race activation
        with SessionLocal() as s:
            d1 = create_category_policy_version(
                s,
                co_id,
                cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=36),
                user_id,
                book_id=book_id,
            )
            d2 = create_category_policy_version(
                s,
                co_id,
                cat_id,
                AssetCategoryFinancialPolicyVersionCreate(effective_from=date(2026, 4, 1), useful_life_months=48),
                user_id,
                book_id=book_id,
            )
            d1_id, d2_id = d1.id, d2.id

        barrier_p = threading.Barrier(2)

        def race_activate(ver_id: UUID):
            with SessionLocal() as sess:
                barrier_p.wait(timeout=15)
                try:
                    activate_category_policy_version(sess, co_id, cat_id, ver_id, approver_id, book_id=book_id)
                    return 200
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            fp1 = pool.submit(race_activate, d1_id)
            fp2 = pool.submit(race_activate, d2_id)
            res_p = sorted([fp1.result(), fp2.result()])
        assert res_p == [200, 409]

        with SessionLocal() as s:
            active_count = len(
                s.scalars(
                    select(AssetCategoryFinancialPolicy).where(
                        AssetCategoryFinancialPolicy.company_id == co_id,
                        AssetCategoryFinancialPolicy.book_id == book_id,
                        AssetCategoryFinancialPolicy.category_id == cat_id,
                        AssetCategoryFinancialPolicy.status == 'active',
                    )
                ).all()
            )
            assert active_count == 1

        # Race two overlapping custom periods on the same book -> exactly 1 succeeds, 1 returns 409
        barrier_f = threading.Barrier(2)

        def race_period(code: str):
            with SessionLocal() as sess:
                barrier_f.wait(timeout=15)
                try:
                    create_custom_accounting_period(
                        sess,
                        co_id,
                        AccountingPeriodCustomCreate(
                            fiscal_year_label='FY2026-STUB',
                            period=code,
                            period_type='stub',
                            start_date=date(2026, 1, 1),
                            end_date=date(2026, 3, 31),
                        ),
                        user_id,
                        book_id=book_id,
                    )
                    return 201
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            ff1 = pool.submit(race_period, '2026-STUB-A')
            ff2 = pool.submit(race_period, '2026-STUB-B')
            res_f = sorted([ff1.result(), ff2.result()])
        assert res_f == [201, 409]
    finally:
        engine.dispose()
