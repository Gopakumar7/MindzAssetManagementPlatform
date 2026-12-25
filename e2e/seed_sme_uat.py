"""Seed minimal bootstrap prerequisites for Stage 4B SME UAT Simulation.

Creates ONLY:
  1. Initial bootstrapped SME System Administrator (`admin@apex-sme.invalid`)
  2. Secondary isolation tenant (`BETA-ISO`) with 1 user and 1 asset for cross-tenant tests
  3. Seeds 900 representative assets into `APEX-SME` when invoked with `--seed-900 <company_id>`
     so that the 100-asset live CSV import brings the SME tenant to 1,000 assets.

Never connects to live `mindzen-postgres`; requires explicit `DATABASE_URL`.
"""
from __future__ import annotations

import argparse
from datetime import date
from decimal import Decimal
import json
import os
import sys
from uuid import UUID

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.authentication import password_hasher
from app.models import (
    Asset,
    AssetCategory,
    Company,
    CompanyMembership,
    Department,
    Location,
    Role,
    Site,
    SystemRoleAssignment,
    User,
)
from app.security_seed import seed_security_defaults


def bootstrap_initial(db: Session) -> dict[str, str]:
    seed_security_defaults(db)
    sys_role = db.scalar(select(Role).where(Role.code == 'system_administrator', Role.scope == 'system'))
    co_admin_role = db.scalar(select(Role).where(Role.code == 'company_administrator', Role.scope == 'company'))
    assert sys_role is not None and co_admin_role is not None

    admin = User(
        email='admin@apex-sme.invalid',
        password_hash=password_hasher.hash('ApexAdminPass!2026'),
        is_active=True,
    )
    beta_user = User(
        email='admin@beta-iso.invalid',
        password_hash=password_hasher.hash('BetaAdminPass!2026'),
        is_active=True,
    )
    db.add_all([admin, beta_user])
    db.flush()

    db.add(SystemRoleAssignment(user_id=admin.id, role_id=sys_role.id))

    beta_co = Company(
        reference_number='CMP-BETA-0001',
        code='BETA-ISO',
        name='Beta Isolation Corp',
        is_active=True,
    )
    db.add(beta_co)
    db.flush()

    db.add(
        CompanyMembership(
            company_id=beta_co.id,
            user_id=beta_user.id,
            role_id=co_admin_role.id,
            status='active',
            assigned_by_id=admin.id,
        )
    )
    beta_cat = AssetCategory(company_id=beta_co.id, code='LAPTOP', name='Laptop', is_active=True)
    beta_site = Site(company_id=beta_co.id, code='BETA-HQ', name='Beta HQ', is_active=True)
    db.add_all([beta_cat, beta_site])
    db.flush()

    beta_asset = Asset(
        company_id=beta_co.id,
        category_id=beta_cat.id,
        asset_number='BETA-LAP-0001',
        serial_number='SN-BETA-SECRET-001',
        manufacturer='Apple',
        model='MacBook Pro 16',
        status='in_use',
        site_id=beta_site.id,
    )
    db.add(beta_asset)
    db.commit()

    return {
        'admin_email': admin.email,
        'beta_company_id': str(beta_co.id),
        'beta_asset_id': str(beta_asset.id),
        'beta_user_email': beta_user.email,
    }


def seed_900_assets(db: Session, company_id: UUID) -> dict[str, int]:
    categories = db.scalars(select(AssetCategory).where(AssetCategory.company_id == company_id)).all()
    sites = db.scalars(select(Site).where(Site.company_id == company_id)).all()
    locations = db.scalars(select(Location).where(Location.company_id == company_id)).all()
    departments = db.scalars(select(Department).where(Department.company_id == company_id)).all()
    assert categories and sites and departments

    loc_by_site = {loc.site_id: loc.id for loc in locations}
    manufacturers = ['Dell', 'Lenovo', 'HP', 'Cisco', 'Brother', 'Godrej']
    models = ['Latitude 7450', 'ThinkCentre M70', 'LaserJet Pro', 'Catalyst 9200', 'ErgoDesk Pro', 'Projector X4']

    batch: list[Asset] = []
    for i in range(1, 901):
        cat = categories[i % len(categories)]
        site = sites[i % len(sites)]
        dept = departments[i % len(departments)]
        batch.append(
            Asset(
                company_id=company_id,
                category_id=cat.id,
                asset_number=f'APEX-{cat.code[:3]}-{i:05d}',
                serial_number=f'SN-APEX-{i:05d}',
                manufacturer=manufacturers[i % len(manufacturers)],
                model=models[i % len(models)],
                acquisition_date=date(2025, (i % 12) + 1, (i % 28) + 1),
                acquisition_cost=Decimal('45000.00') + Decimal(i * 10),
                status='in_stock' if i % 3 == 0 else 'in_use',
                site_id=site.id,
                location_id=loc_by_site.get(site.id),
                responsible_department_id=dept.id,
            )
        )
    db.add_all(batch)
    db.commit()
    return {'seeded_assets': len(batch)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode', choices=['bootstrap', 'seed900'], required=True)
    parser.add_argument('--company-id', default=None)
    args = parser.parse_args()

    db_url = os.environ.get('DATABASE_URL', '')
    if not db_url or '/mindzen' in db_url.split('?')[0].rstrip('/').rsplit('/', 1)[-1:]:
        raise SystemExit('Refusing to run without an isolated disposable DATABASE_URL')

    engine = create_engine(db_url)
    try:
        with Session(engine) as db:
            if args.mode == 'bootstrap':
                out = bootstrap_initial(db)
            else:
                if not args.company_id:
                    raise SystemExit('--company-id required for seed900')
                out = seed_900_assets(db, UUID(args.company_id))
            print(json.dumps(out))
    finally:
        engine.dispose()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
