"""Stage 4C Pilot Readiness Closure — Focused Backend Regression Tests.

Covers:
  - Scope 3 (DEF-S4B-03): Bulk asset import confirm retry idempotency,
    different-batch key conflict (409), missing/mismatched key rejection (400),
    cross-company denial (403), and cross-actor denial (403).
  - Scope 5 (DEF-S4B-04): AssetDisposalCreate Pydantic Literal validation
    returning HTTP 422 (not 409) for invalid disposal_method or disposal_reason.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import io

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.authentication import password_hasher
from app.models import Asset, AssetBook, AssetCategory, AssetFinancial, Company, CompanyMembership, Role, User


def _csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.cookies.get('mindzen_csrf') or ''
    return {'X-CSRF-Token': token}


def _create_company(client: TestClient, code: str, name: str) -> str:
    res = client.post(
        '/api/v1/companies',
        json={
            'code': code,
            'name': name,
            'country_code': 'IN',
            'functional_currency': 'INR',
            'local_reporting_currency': 'INR',
            'primary_accounting_framework': 'IND_AS',
            'timezone': 'Asia/Kolkata',
        },
        headers=_csrf_headers(client),
    )
    assert res.status_code == 201, res.text
    return res.json()['id']


def _preview_csv(client: TestClient, company_id: str, csv_text: str) -> str:
    res = client.post(
        f'/api/v1/companies/{company_id}/assets/import/preview',
        files={'file': ('stage4c.csv', io.BytesIO(csv_text.encode('utf-8')), 'text/csv')},
        headers=_csrf_headers(client),
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body['valid'] is True and body['preview_token'], body
    return body['preview_token']


def test_import_confirm_idempotent_retry_and_conflict_guards(
    client: TestClient,
    db_session: Session,
):
    company_id = _create_company(client, 'S4C-IDEM', 'Stage 4C Idempotency Co')

    csv_batch_1 = (
        'category_code,asset_number,serial_number,manufacturer,model,status\n'
        'LAPTOP,S4C-IDEM-001,SN-S4C-IDEM-001,Dell,Latitude 7450,in_stock\n'
        'LAPTOP,S4C-IDEM-002,SN-S4C-IDEM-002,Dell,Latitude 7450,in_stock\n'
    )
    token1 = _preview_csv(client, company_id, csv_batch_1)

    # 1. First confirmation completes import
    r1 = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token1, 'idempotency_key': 's4c-retry-key-001'},
        headers=_csrf_headers(client),
    )
    assert r1.status_code == 200, r1.text
    b1 = r1.json()
    assert b1['imported_count'] == 2
    assert b1['asset_numbers'] == ['S4C-IDEM-001', 'S4C-IDEM-002']

    # 2. Retry with SAME preview_token and SAME idempotency_key returns idempotent 200 OK & zero duplicates
    r2 = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token1, 'idempotency_key': 's4c-retry-key-001'},
        headers=_csrf_headers(client),
    )
    assert r2.status_code == 200, r2.text
    assert r2.json() == b1

    count_after = db_session.scalar(
        select(func.count(Asset.id)).where(
            Asset.asset_number.in_(['S4C-IDEM-001', 'S4C-IDEM-002']),
        )
    )
    assert count_after == 2

    # 3. Replay with SAME preview_token but NO idempotency_key or DIFFERENT key is rejected (400)
    r_no_key = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token1},
        headers=_csrf_headers(client),
    )
    assert r_no_key.status_code == 400

    r_wrong_key = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token1, 'idempotency_key': 's4c-different-key'},
        headers=_csrf_headers(client),
    )
    assert r_wrong_key.status_code == 400

    # 4. Reusing SAME idempotency_key with a DIFFERENT preview_token / batch is rejected (409)
    csv_batch_2 = (
        'category_code,asset_number,serial_number,manufacturer,model,status\n'
        'LAPTOP,S4C-IDEM-003,SN-S4C-IDEM-003,HP,EliteBook 840,in_stock\n'
    )
    token2 = _preview_csv(client, company_id, csv_batch_2)
    r_reuse = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token2, 'idempotency_key': 's4c-retry-key-001'},
        headers=_csrf_headers(client),
    )
    assert r_reuse.status_code == 409, r_reuse.text

    # 5. Cross-company confirmation attempt with completed token + matching key is denied (403)
    other_co_id = _create_company(client, 'S4C-OTH', 'Other Tenant Co')
    r_cross = client.post(
        f'/api/v1/companies/{other_co_id}/assets/import/confirm',
        json={'preview_token': token1, 'idempotency_key': 's4c-retry-key-001'},
        headers=_csrf_headers(client),
    )
    assert r_cross.status_code == 403, r_cross.text


def test_import_confirm_cross_actor_idempotent_replay_denied(
    client: TestClient,
    db_session: Session,
):
    company_id = _create_company(client, 'S4C-ACT', 'Stage 4C Actor Co')
    company = db_session.scalar(select(Company).where(Company.code == 'S4C-ACT'))
    assert company is not None

    csv_batch = (
        'category_code,asset_number,serial_number,manufacturer,model,status\n'
        'LAPTOP,S4C-ACT-001,SN-S4C-ACT-001,Lenovo,ThinkPad X1,in_stock\n'
    )
    token = _preview_csv(client, company_id, csv_batch)

    r1 = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token, 'idempotency_key': 's4c-actor-key-001'},
        headers=_csrf_headers(client),
    )
    assert r1.status_code == 200, r1.text

    # Second user in the SAME company tries to replay actor 1's token + key -> MUST be 403
    am_role = db_session.scalar(select(Role).where(Role.code == 'asset_manager', Role.scope == 'company'))
    assert am_role is not None
    user2 = User(
        email='actor2-s4c@example.com',
        password_hash=password_hasher.hash('Actor2Pass!2026'),
        is_active=True,
    )
    db_session.add(user2)
    db_session.flush()
    db_session.add(
        CompanyMembership(
            company_id=company.id,
            user_id=user2.id,
            role_id=am_role.id,
            status='active',
        )
    )
    db_session.commit()

    login2 = client.post(
        '/api/v1/auth/login',
        json={'email': 'actor2-s4c@example.com', 'password': 'Actor2Pass!2026'},
    )
    assert login2.status_code == 200, login2.text
    r2 = client.post(
        f'/api/v1/companies/{company_id}/assets/import/confirm',
        json={'preview_token': token, 'idempotency_key': 's4c-actor-key-001'},
        headers=_csrf_headers(client),
    )
    assert r2.status_code == 403, r2.text


def test_disposal_invalid_method_and_reason_return_422_not_409(
    client: TestClient,
    db_session: Session,
):
    company_id = _create_company(client, 'S4C-DISP', 'Stage 4C Disposal Co')
    company = db_session.scalar(select(Company).where(Company.code == 'S4C-DISP'))
    assert company is not None

    book = db_session.scalar(select(AssetBook).where(AssetBook.company_id == company.id))
    assert book is not None
    cat = db_session.scalar(select(AssetCategory).where(AssetCategory.company_id == company.id))
    assert cat is not None
    asset = Asset(
        company_id=company.id,
        category_id=cat.id,
        asset_number='S4C-DISP-001',
        status='in_stock',
    )
    db_session.add(asset)
    db_session.flush()
    fin = AssetFinancial(
        company_id=company.id,
        book_id=book.id,
        asset_id=asset.id,
        capitalised_cost=Decimal('50000.0000'),
        currency='INR',
        depreciation_method='straight_line',
        useful_life_months=36,
        residual_value=Decimal('2500.0000'),
        current_book_value=Decimal('50000.0000'),
        depreciation_start_date=date(2026, 4, 1),
    )
    db_session.add(fin)
    db_session.commit()

    # Invalid disposal_method ("scrap") must return 422 (previously hit PG CheckConstraint -> 409)
    r_bad_method = client.post(
        f'/api/v1/companies/{company.id}/books/{book.id}/assets/{asset.id}/dispose',
        json={
            'disposal_date': '2026-05-15',
            'disposal_reason': 'damaged',
            'disposal_method': 'scrap',
            'sale_proceeds': '1000.00',
        },
        headers=_csrf_headers(client),
    )
    assert r_bad_method.status_code == 422, r_bad_method.text

    # Invalid disposal_reason must return 422
    r_bad_reason = client.post(
        f'/api/v1/companies/{company.id}/books/{book.id}/assets/{asset.id}/dispose',
        json={
            'disposal_date': '2026-05-15',
            'disposal_reason': 'broken_beyond_repair',
            'disposal_method': 'certified_destruction',
            'sale_proceeds': '1000.00',
        },
        headers=_csrf_headers(client),
    )
    assert r_bad_reason.status_code == 422, r_bad_reason.text
