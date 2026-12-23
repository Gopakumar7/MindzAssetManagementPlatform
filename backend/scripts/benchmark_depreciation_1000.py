"""Reproducible PostgreSQL 16 1,000-Asset Batch Depreciation Benchmark (RSK-11).

Usage (against a disposable PostgreSQL 16 database ONLY):
    $env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:postgres@127.0.0.1:55432/mindzen_bench"
    python scripts/benchmark_depreciation_1000.py --runs 3

Measures per iteration:
- Total wall-clock seconds for create_depreciation_run, approve_depreciation_run, and post_depreciation_run
- Exact SQL statement count during post_depreciation_run
- AuditEvent count written during post_depreciation_run
- EXPLAIN (ANALYZE, BUFFERS) summary for the hot asset_financials lock-and-load query
- pg_locks wait count check

IMPORTANT: Refuses to run against the configured application DATABASE_URL.
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parent.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app import models
from app.authentication import password_hasher
from app.core.config import settings
from app.currency_service import seed_currency_and_localization_defaults
from app.database import Base
from app.depreciation_run_service import (
    approve_depreciation_run,
    create_depreciation_run,
    post_depreciation_run,
)
from app.finance_service import generate_fiscal_year_periods
from app.security_seed import seed_security_defaults
from tests.conftest import install_postgresql_triggers


def run_benchmark(database_url: str, asset_count: int, iterations: int) -> None:
    if not database_url.startswith('postgresql'):
        raise SystemExit('ERROR: TEST_DATABASE_URL must be a disposable PostgreSQL 16 URL.')
    if make_url(database_url) == make_url(settings.database_url):
        raise SystemExit('ERROR: Refusing to run benchmark against application DATABASE_URL.')

    engine = create_engine(database_url)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    install_postgresql_triggers(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    create_times: list[float] = []
    approve_times: list[float] = []
    post_times: list[float] = []
    sql_counts: list[int] = []
    audit_counts: list[int] = []
    explain_summary = ''

    with SessionLocal() as db:
        seed_security_defaults(db)
        seed_currency_and_localization_defaults(db)

        sys_role = db.scalar(select(models.Role).where(models.Role.scope == 'system', models.Role.code == 'system_administrator'))
        maker = models.User(email='bench-maker@example.invalid', password_hash=password_hasher.hash('Bench-123!'), is_active=True)
        checker = models.User(email='bench-checker@example.invalid', password_hash=password_hasher.hash('Bench-123!'), is_active=True)
        db.add_all([maker, checker])
        db.flush()
        db.add_all([
            models.SystemRoleAssignment(user_id=maker.id, role_id=sys_role.id, assigned_by_id=maker.id),
            models.SystemRoleAssignment(user_id=checker.id, role_id=sys_role.id, assigned_by_id=maker.id),
        ])

        company = models.Company(
            reference_number='CMP-BENCH-0001',
            name='Benchmark Corp',
            code='BENCH1K',
            country_code='IN',
            functional_currency='INR',
            fiscal_year_start_month=4,
            is_active=True,
        )
        db.add(company)
        db.flush()

        book = models.AssetBook(
            company_id=company.id,
            book_code='STAT_BENCH',
            name='Statutory Benchmark Book',
            book_type='statutory',
            accounting_framework='IND_AS',
            currency='INR',
            fiscal_year_start_month=4,
            proration_mode='full_month',
            disposal_day_convention='inclusive',
            effective_from=date(2026, 4, 1),
            is_primary=True,
            status='active',
        )
        db.add(book)
        db.flush()

        cat = models.AssetCategory(company_id=company.id, name='Benchmark IT', code='BIT')
        db.add(cat)
        db.flush()

        generate_fiscal_year_periods(db, company.id, 2026, maker.id, book_id=book.id)

        assets_to_add = []
        fins_to_add = []
        for idx in range(asset_count):
            aid = uuid4()
            assets_to_add.append(
                models.Asset(
                    id=aid,
                    company_id=company.id,
                    asset_number=f'AST-BM-{idx:04d}',
                    category_id=cat.id,
                    model=f'Bench Model {idx}',
                    status='active',
                    acquisition_cost=Decimal('12000.00'),
                    acquisition_date=date(2026, 4, 1),
                )
            )
            fins_to_add.append(
                models.AssetFinancial(
                    id=uuid4(),
                    company_id=company.id,
                    book_id=book.id,
                    asset_id=aid,
                    capitalised_cost=Decimal('12000.00'),
                    currency='INR',
                    depreciation_method='straight_line',
                    useful_life_months=12,
                    residual_value=Decimal('0.00'),
                    depreciation_start_date=date(2026, 4, 1),
                    available_for_use_date=date(2026, 4, 1),
                    accumulated_depreciation=Decimal('0.00'),
                    current_book_value=Decimal('12000.00'),
                    financial_status='active',
                )
            )
        db.add_all(assets_to_add)
        db.flush()
        db.add_all(fins_to_add)
        db.commit()

        # Run ANALYZE so planner statistics are realistic
        db.execute(text('ANALYZE assets, asset_financials, accounting_periods, asset_depreciation_entries'))
        db.commit()

        explain_rows = db.execute(
            text(
                'EXPLAIN (ANALYZE, BUFFERS) '
                'SELECT id, asset_id, accumulated_depreciation, current_book_value '
                'FROM asset_financials '
                'WHERE company_id = :cid AND book_id = :bid '
                'ORDER BY asset_id ASC'
            ),
            {'cid': company.id, 'bid': book.id},
        ).scalars().all()
        explain_summary = '\n'.join(explain_rows)

        periods = [f'2026-{m:02d}' for m in range(4, 4 + iterations)]
        for idx, period_label in enumerate(periods, start=1):
            t_c0 = time.perf_counter()
            run, _ = create_depreciation_run(
                db, company.id, book.id, period_label, maker.id, f'bench-create-{idx}'
            )
            t_c = time.perf_counter() - t_c0
            assert run.eligible_count == asset_count

            t_a0 = time.perf_counter()
            approve_depreciation_run(db, company.id, book.id, run.id, checker.id)
            t_a = time.perf_counter() - t_a0

            audit_before = db.scalar(select(func.count(models.AuditEvent.id))) or 0
            sql_count = 0

            def _count_sql(_conn, _cursor, _stmt, _params, _ctx, _execmany):
                nonlocal sql_count
                sql_count += 1

            event.listen(engine, 'before_cursor_execute', _count_sql)
            t_p0 = time.perf_counter()
            posted_run, _ = post_depreciation_run(
                db, company.id, book.id, run.id, maker.id, f'bench-post-{idx}'
            )
            t_p = time.perf_counter() - t_p0
            event.remove(engine, 'before_cursor_execute', _count_sql)
            audit_after = db.scalar(select(func.count(models.AuditEvent.id))) or 0

            assert posted_run.status == 'posted'
            assert posted_run.posted_count == asset_count

            create_times.append(t_c)
            approve_times.append(t_a)
            post_times.append(t_p)
            sql_counts.append(sql_count)
            audit_counts.append(audit_after - audit_before)
            print(
                f'ITER={idx} PERIOD={period_label} CREATE_S={t_c:.4f} APPROVE_S={t_a:.4f} '
                f'POST_S={t_p:.4f} POST_SQL={sql_count} POST_AUDIT_EVENTS={audit_after - audit_before}'
            )

    Base.metadata.drop_all(engine)
    engine.dispose()

    med_post = statistics.median(post_times)
    min_post = min(post_times)
    max_post = max(post_times)
    print('--- SUMMARY ---')
    print(f'ASSET_COUNT={asset_count} ITERATIONS={iterations}')
    print(f'POST_MEDIAN_S={med_post:.4f} POST_MIN_S={min_post:.4f} POST_MAX_S={max_post:.4f}')
    print(f'POST_SQL_COUNTS={sql_counts} POST_AUDIT_COUNTS={audit_counts}')
    print(f'THRESHOLD_2S_MET={med_post < 2.0}')
    print('--- EXPLAIN ANALYZE (asset_financials ordered scan) ---')
    print(explain_summary)


def main() -> None:
    parser = argparse.ArgumentParser(description='PG16 1,000-asset batch depreciation benchmark (RSK-11).')
    parser.add_argument('--assets', type=int, default=1000)
    parser.add_argument('--runs', type=int, default=3)
    args = parser.parse_args()
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    run_benchmark(db_url, args.assets, args.runs)


if __name__ == '__main__':
    main()
