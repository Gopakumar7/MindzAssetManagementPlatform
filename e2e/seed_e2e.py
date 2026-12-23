"""Disposable PostgreSQL 16 seed script for Full-Stack Finance Workspace E2E (RGR-P1-06).

Refuses to run against the configured application DATABASE_URL.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / 'backend'))

from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app import models
from app.authentication import password_hasher
from app.core.config import settings
from app.currency_service import seed_currency_and_localization_defaults
from app.finance_service import generate_fiscal_year_periods
from app.security_seed import seed_security_defaults


def main() -> None:
    url = os.environ.get('E2E_DATABASE_URL') or os.environ.get('TEST_DATABASE_URL', '')
    if not url.startswith('postgresql'):
        raise SystemExit('ERROR: E2E_DATABASE_URL or TEST_DATABASE_URL must point to a disposable PostgreSQL 16 database.')
    if make_url(url) == make_url(settings.database_url):
        raise SystemExit('ERROR: Refusing to seed the application DATABASE_URL.')

    engine = create_engine(url)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with SessionLocal() as db:
        seed_security_defaults(db)
        seed_currency_and_localization_defaults(db)
        sys_role = db.scalar(
            select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator')
        )

        maker = models.User(
            email='e2e-maker@mindzen.test',
            password_hash=password_hasher.hash('Maker-Pass-42!'),
            is_active=True,
        )
        checker = models.User(
            email='e2e-checker@mindzen.test',
            password_hash=password_hasher.hash('Checker-Pass-42!'),
            is_active=True,
        )
        db.add_all([maker, checker])
        db.flush()
        db.add_all([
            models.SystemRoleAssignment(user_id=maker.id, role_id=sys_role.id, assigned_by_id=maker.id),
            models.SystemRoleAssignment(user_id=checker.id, role_id=sys_role.id, assigned_by_id=maker.id),
        ])

        comp = models.Company(
            reference_number='CMP-E2E-0001',
            code='E2E-CORP',
            name='MindZen E2E Corp',
            country_code='IN',
            functional_currency='INR',
            fiscal_year_start_month=4,
            require_disposal_approval=True,
            is_active=True,
        )
        db.add(comp)
        db.flush()

        book = models.AssetBook(
            company_id=comp.id,
            book_code='STAT-IN',
            name='India Statutory Book',
            book_type='statutory',
            accounting_framework='IND_AS',
            currency='INR',
            fiscal_year_start_month=4,
            proration_mode='pro_rata_daily',
            disposal_day_convention='inclusive',
            effective_from=date(2026, 4, 1),
            is_primary=True,
            status='active',
        )
        book_mgmt = models.AssetBook(
            company_id=comp.id,
            book_code='MGMT-IFRS',
            name='Management IFRS Book',
            book_type='group_reporting',
            accounting_framework='IFRS',
            currency='INR',
            fiscal_year_start_month=4,
            proration_mode='pro_rata_daily',
            disposal_day_convention='inclusive',
            effective_from=date(2026, 4, 1),
            is_primary=False,
            status='active',
        )
        db.add_all([book, book_mgmt])
        db.flush()

        cat = models.AssetCategory(company_id=comp.id, name='Servers & Compute', code='SRV')
        db.add(cat)
        db.flush()

        generate_fiscal_year_periods(db, comp.id, 2026, maker.id, book_id=book.id)
        generate_fiscal_year_periods(db, comp.id, 2026, maker.id, book_id=book_mgmt.id)

        a1 = models.Asset(
            id=uuid4(),
            company_id=comp.id,
            asset_number='AST-E2E-001',
            category_id=cat.id,
            model='PowerEdge R760',
            status='active',
            acquisition_cost=Decimal('36500.00'),
            acquisition_date=date(2026, 4, 1),
        )
        a2 = models.Asset(
            id=uuid4(),
            company_id=comp.id,
            asset_number='AST-E2E-002',
            category_id=cat.id,
            model='CNC Lathe X1',
            status='active',
            acquisition_cost=Decimal('100000.00'),
            acquisition_date=date(2026, 4, 1),
        )
        a3 = models.Asset(
            id=uuid4(),
            company_id=comp.id,
            asset_number='AST-E2E-003',
            category_id=cat.id,
            model='Edge Appliance D3',
            status='active',
            acquisition_cost=Decimal('36500.00'),
            acquisition_date=date(2026, 6, 1),
        )
        db.add_all([a1, a2, a3])
        db.flush()

        db.add_all([
            models.AssetFinancial(
                id=uuid4(),
                company_id=comp.id,
                book_id=book.id,
                asset_id=a1.id,
                capitalised_cost=Decimal('36500.00'),
                currency='INR',
                depreciation_method='straight_line',
                useful_life_months=12,
                residual_value=Decimal('0.00'),
                depreciation_start_date=date(2026, 4, 1),
                available_for_use_date=date(2026, 4, 1),
                accumulated_depreciation=Decimal('0.00'),
                current_book_value=Decimal('36500.00'),
                financial_status='active',
            ),
            models.AssetFinancial(
                id=uuid4(),
                company_id=comp.id,
                book_id=book.id,
                asset_id=a2.id,
                capitalised_cost=Decimal('100000.00'),
                currency='INR',
                depreciation_method='wdv',
                wdv_annual_rate=Decimal('25.00'),
                useful_life_months=60,
                residual_value=Decimal('5000.00'),
                depreciation_start_date=date(2026, 4, 1),
                available_for_use_date=date(2026, 4, 1),
                accumulated_depreciation=Decimal('0.00'),
                current_book_value=Decimal('100000.00'),
                financial_status='active',
            ),
            models.AssetFinancial(
                id=uuid4(),
                company_id=comp.id,
                book_id=book.id,
                asset_id=a3.id,
                capitalised_cost=Decimal('36500.00'),
                currency='INR',
                depreciation_method='straight_line',
                useful_life_months=12,
                residual_value=Decimal('0.00'),
                depreciation_start_date=date(2026, 6, 1),
                available_for_use_date=date(2026, 6, 1),
                accumulated_depreciation=Decimal('0.00'),
                current_book_value=Decimal('36500.00'),
                financial_status='active',
            ),
        ])
        db.commit()
        print(
            'E2E_SEED_META='
            + json.dumps(
                {
                    'company_id': str(comp.id),
                    'book_id': str(book.id),
                    'secondary_book_id': str(book_mgmt.id),
                    'asset_disposal_id': str(a3.id),
                }
            )
        )
    engine.dispose()


if __name__ == '__main__':
    main()
