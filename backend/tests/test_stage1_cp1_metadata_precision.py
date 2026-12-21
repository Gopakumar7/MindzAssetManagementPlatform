"""Stage 1 CP1 Tests: Currency Registry, Localization Packs, Company/Site Metadata, Quantization & Precision."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID

import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.currency_service import (
    get_active_currency,
    quantize_currency_amount,
    quantize_with_scale,
)
from app.models import (
    Asset,
    AssetBook,
    AssetCategory,
    AssetCategoryFinancialPolicy,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    Company,
    CurrencyRegistry,
    LocalizationPack,
    MaintenanceRequest,
    PurchaseOrderLine,
)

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


def test_cp1_currency_registry_and_localization_packs(client, db_session):
    # API lists seeded currencies and packs
    cur_resp = client.get('/api/v1/currencies')
    assert cur_resp.status_code == 200
    currencies = {row['code']: row for row in cur_resp.json()}
    assert currencies['JPY']['minor_unit_scale'] == 0
    assert currencies['KRW']['minor_unit_scale'] == 0
    assert currencies['INR']['minor_unit_scale'] == 2
    assert currencies['AED']['minor_unit_scale'] == 2
    assert currencies['USD']['minor_unit_scale'] == 2
    assert currencies['BHD']['minor_unit_scale'] == 3
    assert currencies['KWD']['minor_unit_scale'] == 3
    assert currencies['OMR']['minor_unit_scale'] == 3

    pack_resp = client.get('/api/v1/localization-packs')
    assert pack_resp.status_code == 200
    packs = {row['code']: row for row in pack_resp.json()}
    assert set(packs.keys()) >= {'IN-v1', 'GLOBAL-v1'}
    assert packs['IN-v1']['country_code'] == 'IN'
    assert packs['IN-v1']['default_currency'] == 'INR'
    assert packs['IN-v1']['default_fy_start_month'] == 4
    assert packs['GLOBAL-v1']['country_code'] is None
    assert packs['GLOBAL-v1']['default_currency'] == 'USD'
    assert packs['GLOBAL-v1']['default_fy_start_month'] == 1

    # Duplicate currency code rejected
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CurrencyRegistry(code='INR', name='Duplicate INR', minor_unit_scale=2, rounding_mode='ROUND_HALF_UP')
            )
            db_session.flush()

    # Invalid minor_unit_scale rejected by check constraint
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CurrencyRegistry(code='ZZZ', name='Bad Scale', minor_unit_scale=5, rounding_mode='ROUND_HALF_UP')
            )
            db_session.flush()

    # Lowercase currency code rejected by check constraint
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                CurrencyRegistry(code='cad', name='Lowercase CAD', minor_unit_scale=2, rounding_mode='ROUND_HALF_UP')
            )
            db_session.flush()

    # Localization pack with unknown currency FK rejected
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(
                LocalizationPack(
                    code='BAD-v1',
                    version='1.0',
                    country_code='XX',
                    name='Invalid Currency Pack',
                    default_currency='NOPE'[:3],
                    default_fy_start_month=1,
                    default_accounting_framework='IFRS',
                    default_proration_mode='full_month',
                    default_residual_percent=Decimal('0.00'),
                )
            )
            db_session.flush()


def test_cp1_company_metadata_validation_and_coexistence(client, db_session):
    # 1. Company without explicit localization pack must NOT fabricate India-only metadata
    bare_resp = client.post('/api/v1/companies', json={'code': 'BARECO', 'name': 'Bare Entity'})
    assert bare_resp.status_code == 201, bare_resp.text
    bare = bare_resp.json()
    assert bare['country_code'] is None
    assert bare['functional_currency'] is None
    assert bare['primary_accounting_framework'] is None
    assert bare['localization_pack_code'] is None

    # 2. India company using IN-v1 pack
    in_resp = client.post(
        '/api/v1/companies',
        json={
            'code': 'INDPILOT',
            'name': 'India Pilot Pvt Ltd',
            'localization_pack_code': 'IN-v1',
            'tax_jurisdiction': 'IN-FEDERAL',
            'timezone': 'Asia/Kolkata',
        },
    )
    assert in_resp.status_code == 201, in_resp.text
    ind = in_resp.json()
    assert ind['country_code'] == 'IN'
    assert ind['functional_currency'] == 'INR'
    assert ind['primary_accounting_framework'] == 'INDIAN_AS'
    assert ind['fiscal_year_start_month'] == 4
    assert ind['timezone'] == 'Asia/Kolkata'

    # 3. UAE company coexisting with explicit non-India metadata
    uae_resp = client.post(
        '/api/v1/companies',
        json={
            'code': 'UAECORP',
            'name': 'Dubai Trading LLC',
            'country_code': 'ae',
            'tax_jurisdiction': 'AE-CT',
            'functional_currency': 'aed',
            'local_reporting_currency': 'AED',
            'primary_accounting_framework': 'IFRS',
            'timezone': 'Asia/Dubai',
            'localization_pack_code': 'GLOBAL-v1',
        },
    )
    assert uae_resp.status_code == 201, uae_resp.text
    uae = uae_resp.json()
    assert uae['country_code'] == 'AE'
    assert uae['functional_currency'] == 'AED'
    assert uae['local_reporting_currency'] == 'AED'
    assert uae['primary_accounting_framework'] == 'IFRS'
    assert uae['fiscal_year_start_month'] == 1
    assert uae['timezone'] == 'Asia/Dubai'

    # 4. Invalid currency or localization pack rejected (422)
    bad_cur = client.post(
        '/api/v1/companies',
        json={'code': 'BADCUR', 'name': 'Bad Currency Co', 'functional_currency': 'ZZZ'},
    )
    assert bad_cur.status_code == 422

    bad_pack = client.post(
        '/api/v1/companies',
        json={'code': 'BADPCK', 'name': 'Bad Pack Co', 'localization_pack_code': 'NO-SUCH-PACK'},
    )
    assert bad_pack.status_code == 422

    # 5. Updating functional_currency before posting succeeds; after posting depreciation -> 409
    patch_ok = client.patch(
        f"/api/v1/companies/{uae['id']}",
        json={'functional_currency': 'USD', 'country_code': 'AE'},
    )
    assert patch_ok.status_code == 200
    assert patch_ok.json()['functional_currency'] == 'USD'

    # Seed an asset and post one depreciation entry on uae company
    cat_resp = client.get(f"/api/v1/companies/{uae['id']}/categories")
    cat_id = cat_resp.json()[0]['id']
    asset_resp = client.post(
        f"/api/v1/companies/{uae['id']}/assets",
        json={
            'category_id': cat_id,
            'manufacturer': 'Dell',
            'model': 'OptiPlex',
            'acquisition_date': '2026-01-10',
            'acquisition_cost': '3600.0000',
        },
    )
    assert asset_resp.status_code == 201, asset_resp.text
    asset_id = asset_resp.json()['id']
    uae_book_id = client.get(f"/api/v1/companies/{uae['id']}/books").json()[0]['id']
    fin_resp = client.put(
        f"/api/v1/companies/{uae['id']}/books/{uae_book_id}/assets/{asset_id}/financial",
        json={
            'capitalised_cost': '3600.00',
            'currency': 'USD',
            'depreciation_method': 'straight_line',
            'useful_life_months': 36,
            'residual_value': '0.00',
            'depreciation_start_date': '2026-01-01',
        },
    )
    assert fin_resp.status_code == 200, fin_resp.text
    post_resp = client.post(
        f"/api/v1/companies/{uae['id']}/books/{uae_book_id}/assets/{asset_id}/depreciation-entries",
        json={'period': '2026-01'},
    )
    assert post_resp.status_code == 201, post_resp.text

    # Now changing functional_currency or country_code must be rejected with 409
    lock_resp = client.patch(
        f"/api/v1/companies/{uae['id']}",
        json={'functional_currency': 'AED'},
    )
    assert lock_resp.status_code == 409


def test_cp1_site_metadata_independent_jurisdiction_and_ownership(client):
    co1 = client.post(
        '/api/v1/companies',
        json={
            'code': 'INDHQ',
            'name': 'India HQ Corp',
            'country_code': 'IN',
            'functional_currency': 'INR',
            'timezone': 'Asia/Kolkata',
        },
    ).json()
    co2 = client.post(
        '/api/v1/companies',
        json={'code': 'OTHERCO', 'name': 'Other Corp', 'country_code': 'AE', 'functional_currency': 'AED'},
    ).json()

    # Indian legal entity operating a physical branch in Dubai (independent country & timezone)
    site_resp = client.post(
        f"/api/v1/companies/{co1['id']}/sites",
        json={
            'code': 'DXB-BR',
            'name': 'Dubai Branch Office',
            'address': 'DIFC Gate Avenue',
            'country_code': 'ae',
            'region_state': 'AE-DU',
            'timezone': 'Asia/Dubai',
        },
    )
    assert site_resp.status_code == 201, site_resp.text
    site = site_resp.json()
    assert site['country_code'] == 'AE'
    assert site['region_state'] == 'AE-DU'
    assert site['timezone'] == 'Asia/Dubai'

    # Update site metadata
    upd = client.patch(
        f"/api/v1/companies/{co1['id']}/sites/{site['id']}",
        json={'region_state': 'AE-AZ', 'timezone': 'Asia/Dubai'},
    )
    assert upd.status_code == 200
    assert upd.json()['region_state'] == 'AE-AZ'

    # Cross-company site ownership cannot be violated
    cross = client.patch(
        f"/api/v1/companies/{co2['id']}/sites/{site['id']}",
        json={'country_code': 'SA'},
    )
    assert cross.status_code == 404

    # Invalid country code / timezone rejected
    bad_site = client.post(
        f"/api/v1/companies/{co1['id']}/sites",
        json={'code': 'BADS', 'name': 'Bad Site', 'country_code': 'IND'},
    )
    assert bad_site.status_code == 422


def test_cp1_quantize_currency_helper_comprehensive(client, db_session):
    # 0-decimal currencies (JPY, KRW)
    assert quantize_currency_amount(db_session, Decimal('1234.5'), 'JPY') == Decimal('1235')
    assert quantize_currency_amount(db_session, Decimal('1234.49'), 'JPY') == Decimal('1234')
    assert quantize_currency_amount(db_session, '999.5', 'krw') == Decimal('1000')
    assert quantize_currency_amount(db_session, Decimal('-12.5'), 'JPY') == Decimal('-13')

    # 2-decimal currencies (INR, AED)
    assert quantize_currency_amount(db_session, Decimal('100.235'), 'INR') == Decimal('100.24')
    assert quantize_currency_amount(db_session, Decimal('100.234'), 'INR') == Decimal('100.23')
    assert quantize_currency_amount(db_session, Decimal('-100.235'), 'AED') == Decimal('-100.24')
    assert quantize_currency_amount(db_session, Decimal('-0.001'), 'INR') == Decimal('0.00')
    assert str(quantize_currency_amount(db_session, Decimal('-0.001'), 'INR')) == '0.00'

    # 3-decimal currencies (BHD, KWD, OMR)
    assert quantize_currency_amount(db_session, Decimal('50.1235'), 'BHD') == Decimal('50.124')
    assert quantize_currency_amount(db_session, Decimal('50.1234'), 'KWD') == Decimal('50.123')
    assert quantize_currency_amount(db_session, 10, 'OMR') == Decimal('10.000')

    # Negative rejection when allow_negative=False
    with pytest.raises(ValueError, match='Negative'):
        quantize_currency_amount(db_session, Decimal('-0.01'), 'INR', allow_negative=False)

    # Reject binary float, bool, None, blank, malformed string, NaN, Inf
    for bad_val in (12.34, True, False, None, '', '   ', 'not-a-number', Decimal('NaN'), Decimal('Infinity'), Decimal('-Infinity')):
        with pytest.raises(ValueError):
            quantize_currency_amount(db_session, bad_val, 'INR')  # type: ignore[arg-type]

    # Reject unknown / malformed / inactive currency
    with pytest.raises(ValueError, match='Unknown currency'):
        quantize_currency_amount(db_session, Decimal('10'), 'XXX')
    with pytest.raises(ValueError, match='Invalid ISO-4217'):
        quantize_currency_amount(db_session, Decimal('10'), 'US')

    # Deactivate KRW and confirm rejection
    krw = get_active_currency(db_session, 'KRW')
    krw.is_active = False
    db_session.flush()
    with pytest.raises(ValueError, match='inactive'):
        quantize_currency_amount(db_session, Decimal('100'), 'KRW')

    # Pure helper scale & rounding validation
    with pytest.raises(ValueError, match='minor_unit_scale'):
        quantize_with_scale(Decimal('1'), 5)
    with pytest.raises(ValueError, match='rounding_mode'):
        quantize_with_scale(Decimal('1'), 2, 'ROUND_FLOOR')


def test_cp1_precision_widening_12_columns_and_exclusions(client, db_session):
    # Verify exact 12 widened columns in SQLAlchemy model definitions
    expected_18_4 = [
        (Asset, 'acquisition_cost'),
        (AssetFinancial, 'capitalised_cost'),
        (AssetFinancial, 'residual_value'),
        (AssetFinancial, 'accumulated_depreciation'),
        (AssetFinancial, 'current_book_value'),
        (AssetDepreciationEntry, 'depreciation_amount'),
        (AssetDepreciationEntry, 'accumulated_depreciation_after'),
        (AssetDepreciationEntry, 'book_value_after'),
        (AssetDisposal, 'sale_proceeds'),
        (AssetDisposal, 'net_book_value_at_disposal'),
        (AssetDisposal, 'gain_loss'),
        (AssetCategoryFinancialPolicy, 'capitalization_threshold'),
    ]
    assert len(expected_18_4) == 12
    for model_cls, col_name in expected_18_4:
        col = model_cls.__table__.columns[col_name]
        assert col.type.precision == 18, f'{model_cls.__name__}.{col_name} precision != 18'
        assert col.type.scale == 4, f'{model_cls.__name__}.{col_name} scale != 4'

    # Verify explicitly excluded columns remain unchanged
    assert PurchaseOrderLine.__table__.columns['unit_cost'].type.precision == 14
    assert PurchaseOrderLine.__table__.columns['unit_cost'].type.scale == 2
    assert MaintenanceRequest.__table__.columns['cost'].type.precision == 14
    assert MaintenanceRequest.__table__.columns['cost'].type.scale == 2
    assert AssetCategoryFinancialPolicy.__table__.columns['residual_value_percent'].type.precision == 5
    assert AssetCategoryFinancialPolicy.__table__.columns['residual_value_percent'].type.scale == 2
    assert AssetCategoryFinancialPolicy.__table__.columns['wdv_annual_rate'].type.precision == 7
    assert AssetCategoryFinancialPolicy.__table__.columns['wdv_annual_rate'].type.scale == 4

    # Persistence boundary test: large 18,4 value and 3-decimal BHD value round-trip accurately
    co = client.post(
        '/api/v1/companies',
        json={'code': 'BHDCO', 'name': 'Bahrain Heavy Industries', 'country_code': 'BH', 'functional_currency': 'BHD'},
    ).json()
    co_uuid = UUID(co['id'])
    primary_book = db_session.scalar(
        select(AssetBook).where(AssetBook.company_id == co_uuid, AssetBook.is_primary.is_(True))
    )
    cat = db_session.scalar(select(AssetCategory).where(AssetCategory.company_id == co_uuid))
    asset = Asset(
        company_id=co_uuid,
        category_id=cat.id,
        asset_number='BHDCO-AST-000001',
        acquisition_date=date(2026, 1, 1),
        acquisition_cost=Decimal('123456789012.3456'),
        status='in_stock',
    )
    db_session.add(asset)
    db_session.flush()

    fin = AssetFinancial(
        company_id=co_uuid,
        book_id=primary_book.id,
        asset_id=asset.id,
        capitalised_cost=Decimal('123456789012.3456'),
        currency='BHD',
        depreciation_method='straight_line',
        useful_life_months=120,
        residual_value=Decimal('1500.1250'),
        depreciation_start_date=date(2026, 1, 1),
        accumulated_depreciation=Decimal('1028794074.0604'),
        current_book_value=Decimal('122427994938.2852'),
        financial_status='active',
    )
    db_session.add(fin)
    db_session.commit()
    db_session.expire_all()

    reloaded_asset = db_session.get(Asset, asset.id)
    reloaded_fin = db_session.get(AssetFinancial, fin.id)
    assert isinstance(reloaded_asset.acquisition_cost, Decimal)
    assert reloaded_asset.acquisition_cost == Decimal('123456789012.3456')
    assert reloaded_fin.capitalised_cost == Decimal('123456789012.3456')
    assert reloaded_fin.residual_value == Decimal('1500.1250')


def test_cp1_alembic_upgrade_downgrade_reupgrade_sqlite(tmp_path):
    """Test CP1 Alembic upgrade -> downgrade -> re-upgrade on SQLite from FA-1 baseline schema."""
    db_file = tmp_path / 'cp1_alembic_test.sqlite'
    db_url = f'sqlite:///{db_file.as_posix()}'

    # Historical 20261013/b7b05462a977 migrations use PostgreSQL `now()`, so seed the exact
    # pre-CP1 FA-1 schema on SQLite and stamp alembic_version at 20261220_fa1_periods_policies.
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)'))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('20261220_fa1_periods_policies')"))
            conn.execute(text(
                'CREATE TABLE companies ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'reference_number VARCHAR(32) NOT NULL UNIQUE, '
                'code VARCHAR(32) NOT NULL UNIQUE, '
                'name VARCHAR(160) NOT NULL, '
                'is_active BOOLEAN NOT NULL DEFAULT 1, '
                "settings JSON NOT NULL DEFAULT '{}', "
                'fiscal_year_start_month INTEGER NOT NULL DEFAULT 4, '
                "depreciation_proration_mode VARCHAR(16) NOT NULL DEFAULT 'full_month', "
                'require_disposal_approval BOOLEAN NOT NULL DEFAULT 0)'
            ))
            conn.execute(text(
                'CREATE TABLE sites ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL REFERENCES companies(id), '
                'code VARCHAR(32) NOT NULL, '
                'name VARCHAR(160) NOT NULL, '
                'address TEXT, '
                'is_active BOOLEAN NOT NULL DEFAULT 1)'
            ))
            conn.execute(text(
                'CREATE TABLE assets ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL, '
                'acquisition_cost NUMERIC(14, 2))'
            ))
            conn.execute(text(
                'CREATE TABLE asset_financials ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, '
                'capitalised_cost NUMERIC(14, 2) NOT NULL, '
                'residual_value NUMERIC(14, 2) NOT NULL, '
                'accumulated_depreciation NUMERIC(14, 2) NOT NULL, '
                'current_book_value NUMERIC(14, 2) NOT NULL)'
            ))
            conn.execute(text(
                'CREATE TABLE asset_depreciation_entries ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, '
                'depreciation_amount NUMERIC(14, 2) NOT NULL, '
                'accumulated_depreciation_after NUMERIC(14, 2) NOT NULL, '
                'book_value_after NUMERIC(14, 2) NOT NULL)'
            ))
            conn.execute(text(
                'CREATE TABLE asset_disposals ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL, '
                'asset_id CHAR(32) NOT NULL, '
                'sale_proceeds NUMERIC(14, 2) NOT NULL, '
                'net_book_value_at_disposal NUMERIC(14, 2) NOT NULL, '
                'gain_loss NUMERIC(14, 2) NOT NULL)'
            ))
            conn.execute(text(
                'CREATE TABLE asset_category_financial_policies ('
                'id CHAR(32) PRIMARY KEY NOT NULL, '
                'company_id CHAR(32) NOT NULL, '
                'category_id CHAR(32) NOT NULL, '
                'residual_value_percent NUMERIC(5, 2) NOT NULL DEFAULT 5.00, '
                'capitalization_threshold NUMERIC(14, 2) NOT NULL DEFAULT 0.00, '
                'wdv_annual_rate NUMERIC(7, 4))'
            ))
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261221_s1_meta_precision')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        assert 'currency_registry' in tables
        assert 'localization_packs' in tables
        company_cols = {c['name'] for c in insp.get_columns('companies')}
        assert {'country_code', 'functional_currency', 'localization_pack_code', 'timezone'}.issubset(company_cols)
        site_cols = {c['name'] for c in insp.get_columns('sites')}
        assert {'country_code', 'region_state', 'timezone'}.issubset(site_cols)
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == '20261221_s1_meta_precision'
            cur_count = conn.execute(text('SELECT COUNT(*) FROM currency_registry')).scalar_one()
            pack_count = conn.execute(text('SELECT COUNT(*) FROM localization_packs')).scalar_one()
            assert cur_count >= 11
            assert pack_count >= 2
    finally:
        engine.dispose()

    # Downgrade to FA-1 head
    _run_alembic(db_url, 'downgrade', '20261220_fa1_periods_policies')
    engine = create_engine(db_url)
    try:
        insp = sa_inspect(engine)
        tables = set(insp.get_table_names())
        assert 'currency_registry' not in tables
        assert 'localization_packs' not in tables
        company_cols = {c['name'] for c in insp.get_columns('companies')}
        assert 'functional_currency' not in company_cols
        site_cols = {c['name'] for c in insp.get_columns('sites')}
        assert 'region_state' not in site_cols
    finally:
        engine.dispose()

    # Re-upgrade back to CP1 revision
    _run_alembic(db_url, 'upgrade', '20261221_s1_meta_precision')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == '20261221_s1_meta_precision'
    finally:
        engine.dispose()


def test_pg16_cp1_migration_upgrade_downgrade_reupgrade_and_catalog():
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    if not db_url.startswith('postgresql'):
        pytest.skip('Requires disposable PostgreSQL 16 TEST_DATABASE_URL')

    _run_alembic(db_url, 'upgrade', '20261221_s1_meta_precision')

    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == '20261221_s1_meta_precision'

            # Verify exact 12 columns are Numeric(18, 4) in PostgreSQL information_schema
            widened_targets = [
                ('assets', 'acquisition_cost'),
                ('asset_financials', 'capitalised_cost'),
                ('asset_financials', 'residual_value'),
                ('asset_financials', 'accumulated_depreciation'),
                ('asset_financials', 'current_book_value'),
                ('asset_depreciation_entries', 'depreciation_amount'),
                ('asset_depreciation_entries', 'accumulated_depreciation_after'),
                ('asset_depreciation_entries', 'book_value_after'),
                ('asset_disposals', 'sale_proceeds'),
                ('asset_disposals', 'net_book_value_at_disposal'),
                ('asset_disposals', 'gain_loss'),
                ('asset_category_financial_policies', 'capitalization_threshold'),
            ]
            for tbl, col in widened_targets:
                row = conn.execute(
                    text(
                        "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
                    ),
                    {'t': tbl, 'c': col},
                ).one()
                assert (row[0], row[1]) == (18, 4), f'{tbl}.{col} got {row}'

            # Verify excluded columns remain untouched in PostgreSQL catalog
            excluded_targets = [
                ('purchase_order_lines', 'unit_cost', 14, 2),
                ('maintenance_requests', 'cost', 14, 2),
                ('asset_category_financial_policies', 'residual_value_percent', 5, 2),
                ('asset_category_financial_policies', 'wdv_annual_rate', 7, 4),
            ]
            for tbl, col, exp_p, exp_s in excluded_targets:
                row = conn.execute(
                    text(
                        "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :t AND column_name = :c"
                    ),
                    {'t': tbl, 'c': col},
                ).one()
                assert (row[0], row[1]) == (exp_p, exp_s), f'Excluded {tbl}.{col} altered to {row}'

            # Verify foreign keys on companies exist
            fk_names = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT constraint_name FROM information_schema.table_constraints "
                        "WHERE table_schema = 'public' AND table_name = 'companies' AND constraint_type = 'FOREIGN KEY'"
                    )
                ).all()
            }
            assert {
                'fk_companies_functional_currency',
                'fk_companies_local_reporting_currency',
                'fk_companies_localization_pack',
            }.issubset(fk_names)

            # Verify seeded reference data
            assert conn.execute(text("SELECT minor_unit_scale FROM currency_registry WHERE code = 'BHD'")).scalar_one() == 3
            assert conn.execute(text("SELECT minor_unit_scale FROM currency_registry WHERE code = 'JPY'")).scalar_one() == 0
            assert conn.execute(text("SELECT default_currency FROM localization_packs WHERE code = 'IN-v1'")).scalar_one() == 'INR'
            assert conn.execute(text("SELECT default_currency FROM localization_packs WHERE code = 'GLOBAL-v1'")).scalar_one() == 'USD'
    finally:
        engine.dispose()

    # Downgrade -> verify restored -> re-upgrade
    _run_alembic(db_url, 'downgrade', '20261220_fa1_periods_policies')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT numeric_precision, numeric_scale FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'asset_financials' AND column_name = 'capitalised_cost'"
                )
            ).one()
            assert (row[0], row[1]) == (14, 2)
    finally:
        engine.dispose()

    _run_alembic(db_url, 'upgrade', '20261221_s1_meta_precision')
    engine = create_engine(db_url)
    try:
        with engine.connect() as conn:
            rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar_one()
            assert rev == '20261221_s1_meta_precision'
    finally:
        engine.dispose()
