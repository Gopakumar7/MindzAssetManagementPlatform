"""Reproducible PostgreSQL 16 1,000-Asset Mixed-Workload Batch Depreciation Benchmark (RSK-11 / RGR-P1-05).

Usage (against a disposable PostgreSQL 16 database ONLY):
    $env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:postgres@127.0.0.1:55434/mindzen_bench"
    python scripts/benchmark_depreciation_1000.py --assets 1000 --runs 3

Workload mix (realistic enterprise register):
- 60% Straight-Line (`pro_rata_daily`)
- 35% Written Down Value (`wdv`, 25% annual rate, `pro_rata_daily`)
-  5% Held-for-Sale suspended (`hfs_depreciation_suspended=True`, skipped cleanly)

Measures per iteration (with per-period ANALYZE):
- Wall-clock seconds for create_depreciation_run, approve_depreciation_run, and post_depreciation_run
- Exact SQL statement count & AuditEvent count during post_depreciation_run
- pg_locks wait count (`granted = false`) telemetry
- EXPLAIN (ANALYZE, BUFFERS) for both the ordered `asset_financials` scan AND the
  `trg_fn_reconcile_depreciation_ledger_sum()` SUM(depreciation_amount) query (verifying `ix_ade_reconcile_cover`)

IMPORTANT: Refuses to run against the configured application DATABASE_URL.
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
import threading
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
    # Wave 6 (RGR-P1-05): enable PL/pgSQL server-side trigger instrumentation if permitted on disposable PG16
    with engine.connect().execution_options(isolation_level='AUTOCOMMIT') as admin_conn:
        try:
            admin_conn.execute(text("ALTER SYSTEM SET track_functions = 'pl'"))
            admin_conn.execute(text('SELECT pg_reload_conf()'))
            admin_conn.execute(text('SELECT pg_stat_reset()'))
        except Exception:
            pass
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    install_postgresql_triggers(engine)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    create_times: list[float] = []
    approve_times: list[float] = []
    post_times: list[float] = []
    sql_counts: list[int] = []
    audit_counts: list[int] = []
    lock_waits: list[int] = []
    sample_asset_id = None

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
            proration_mode='pro_rata_daily',
            disposal_day_convention='inclusive',
            effective_from=date(2026, 4, 1),
            is_primary=True,
            status='active',
        )
        db.add(book)
        db.flush()

        cat = models.AssetCategory(company_id=company.id, name='Benchmark Mixed Assets', code='BMA')
        db.add(cat)
        db.flush()

        generate_fiscal_year_periods(db, company.id, 2026, maker.id, book_id=book.id)

        assets_to_add = []
        fins_to_add = []
        sl_cutoff = int(asset_count * 0.60)
        wdv_cutoff = int(asset_count * 0.95)
        expected_eligible = wdv_cutoff

        for idx in range(asset_count):
            aid = uuid4()
            if idx == 0:
                sample_asset_id = aid
            is_wdv = sl_cutoff <= idx < wdv_cutoff
            is_hfs = idx >= wdv_cutoff
            cost = Decimal('100000.00') if is_wdv else Decimal('36500.00')
            assets_to_add.append(
                models.Asset(
                    id=aid,
                    company_id=company.id,
                    asset_number=f'AST-BM-{idx:04d}',
                    category_id=cat.id,
                    model=f'Bench Model {idx}',
                    status='active',
                    acquisition_cost=cost,
                    acquisition_date=date(2026, 4, 1),
                )
            )
            fins_to_add.append(
                models.AssetFinancial(
                    id=uuid4(),
                    company_id=company.id,
                    book_id=book.id,
                    asset_id=aid,
                    capitalised_cost=cost,
                    currency='INR',
                    depreciation_method='wdv' if is_wdv else 'straight_line',
                    wdv_annual_rate=Decimal('25.00') if is_wdv else None,
                    useful_life_months=60 if is_wdv else 12,
                    residual_value=Decimal('5000.00') if is_wdv else Decimal('0.00'),
                    depreciation_start_date=date(2026, 4, 1),
                    available_for_use_date=date(2026, 4, 1),
                    accumulated_depreciation=Decimal('0.00'),
                    current_book_value=cost,
                    financial_status='active',
                    hfs_depreciation_suspended=is_hfs,
                    hfs_classification_date=date(2026, 4, 1) if is_hfs else None,
                    hfs_reason='Benchmark HFS cohort' if is_hfs else None,
                )
            )
        db.add_all(assets_to_add)
        db.flush()
        db.add_all(fins_to_add)
        db.commit()

        periods = [f'2026-{m:02d}' for m in range(4, 4 + iterations)]
        for idx, period_label in enumerate(periods, start=1):
            # Per-period ANALYZE so planner statistics accurately reflect growing ledger rows
            db.execute(text('ANALYZE assets, asset_financials, accounting_periods, asset_depreciation_entries, depreciation_runs, depreciation_run_items'))
            db.commit()

            t_c0 = time.perf_counter()
            run, _ = create_depreciation_run(
                db, company.id, book.id, period_label, maker.id, f'bench-create-{idx}'
            )
            t_c = time.perf_counter() - t_c0
            assert run.eligible_count == expected_eligible, f'Expected {expected_eligible} eligible, got {run.eligible_count}'

            t_a0 = time.perf_counter()
            approve_depreciation_run(db, company.id, book.id, run.id, checker.id)
            t_a = time.perf_counter() - t_a0

            audit_before = db.scalar(select(func.count(models.AuditEvent.id))) or 0
            sql_count = 0

            def _count_sql(_conn, _cursor, _stmt, _params, _ctx, _execmany):
                nonlocal sql_count
                sql_count += 1

            # Wave 5/6 (RGR-P1-05): sample pg_locks WHERE NOT granted concurrently DURING post_depreciation_run()
            # WITH an active contending reader/writer thread on the same company/book (non-tautological contention test)
            stop_sampler = threading.Event()
            live_peak_waits = 0
            live_samples = 0
            contender_ops = 0

            def _sample_locks() -> None:
                nonlocal live_peak_waits, live_samples
                with engine.connect() as monitor_conn:
                    while not stop_sampler.is_set():
                        cnt = int(
                            monitor_conn.execute(text('SELECT COUNT(*) FROM pg_locks WHERE NOT granted')).scalar_one()
                        )
                        live_samples += 1
                        if cnt > live_peak_waits:
                            live_peak_waits = cnt
                        stop_sampler.wait(0.01)

            def _contending_worker() -> None:
                nonlocal contender_ops
                with engine.connect() as cont_conn:
                    while not stop_sampler.is_set():
                        try:
                            with cont_conn.begin():
                                cont_conn.execute(
                                    text(
                                        'SELECT id, status FROM accounting_periods '
                                        'WHERE company_id = :cid AND book_id = :bid AND period = :p '
                                        'FOR SHARE'
                                    ),
                                    {'cid': company.id, 'bid': book.id, 'p': period_label},
                                ).fetchall()
                                cont_conn.execute(
                                    text(
                                        'SELECT id FROM asset_books '
                                        'WHERE company_id = :cid AND id = :bid '
                                        'FOR KEY SHARE'
                                    ),
                                    {'cid': company.id, 'bid': book.id},
                                ).fetchall()
                                contender_ops += 1
                        except Exception:
                            pass
                        stop_sampler.wait(0.02)

            sampler_thread = threading.Thread(target=_sample_locks, daemon=True)
            contender_thread = threading.Thread(target=_contending_worker, daemon=True)
            sampler_thread.start()
            contender_thread.start()

            event.listen(engine, 'before_cursor_execute', _count_sql)
            t_p0 = time.perf_counter()
            try:
                posted_run, _ = post_depreciation_run(
                    db, company.id, book.id, run.id, maker.id, f'bench-post-{idx}'
                )
            finally:
                t_p = time.perf_counter() - t_p0
                event.remove(engine, 'before_cursor_execute', _count_sql)
                stop_sampler.set()
                sampler_thread.join(timeout=2.0)
                contender_thread.join(timeout=2.0)

            audit_after = db.scalar(select(func.count(models.AuditEvent.id))) or 0
            ungranted_locks = live_peak_waits

            assert posted_run.status == 'posted'
            assert posted_run.posted_count == expected_eligible

            create_times.append(t_c)
            approve_times.append(t_a)
            post_times.append(t_p)
            sql_counts.append(sql_count)
            audit_counts.append(audit_after - audit_before)
            lock_waits.append(int(ungranted_locks))
            print(
                f'ITER={idx} PERIOD={period_label} ELIGIBLE={expected_eligible} CREATE_S={t_c:.4f} '
                f'APPROVE_S={t_a:.4f} POST_S={t_p:.4f} POST_SQL={sql_count} '
                f'POST_AUDIT_EVENTS={audit_after - audit_before} LIVE_PEAK_LOCK_WAITS={ungranted_locks} '
                f'LIVE_LOCK_SAMPLES={live_samples} CONTENDER_OPS={contender_ops}'
            )

        db.execute(text('ANALYZE asset_depreciation_entries, asset_financials'))
        db.commit()
        trigger_stats = db.execute(
            text(
                'SELECT funcname, calls, round(total_time::numeric, 2) AS total_ms, round(self_time::numeric, 2) AS self_ms '
                'FROM pg_stat_user_functions '
                'ORDER BY total_time DESC '
                'LIMIT 10'
            )
        ).fetchall()
        explain_fin = '\n'.join(
            db.execute(
                text(
                    'EXPLAIN (ANALYZE, BUFFERS) '
                    'SELECT id, asset_id, accumulated_depreciation, current_book_value '
                    'FROM asset_financials '
                    'WHERE company_id = :cid AND book_id = :bid '
                    'ORDER BY asset_id ASC'
                ),
                {'cid': company.id, 'bid': book.id},
            ).scalars().all()
        )
        explain_reconcile = '\n'.join(
            db.execute(
                text(
                    'EXPLAIN (ANALYZE, BUFFERS) '
                    'SELECT COALESCE(SUM(depreciation_amount), 0) '
                    'FROM asset_depreciation_entries '
                    'WHERE company_id = :cid AND book_id = :bid AND asset_id = :aid'
                ),
                {'cid': company.id, 'bid': book.id, 'aid': sample_asset_id},
            ).scalars().all()
        )

    Base.metadata.drop_all(engine)
    engine.dispose()

    med_post = statistics.median(post_times)
    print('--- SUMMARY ---')
    print(f'ASSET_COUNT={asset_count} ELIGIBLE={expected_eligible} MIX=60SL/35WDV/5HFS ITERATIONS={iterations}')
    print(f'POST_MEDIAN_S={med_post:.4f} POST_MIN_S={min(post_times):.4f} POST_MAX_S={max(post_times):.4f}')
    print(f'POST_SQL_COUNTS={sql_counts} POST_AUDIT_COUNTS={audit_counts} LOCK_WAITS={lock_waits}')
    print(f'THRESHOLD_2S_MET={med_post < 2.0}')
    print('--- SERVER-SIDE TRIGGER STATS (pg_stat_user_functions) ---')
    for row in trigger_stats:
        print(f'FN={row[0]} CALLS={row[1]} TOTAL_MS={row[2]} SELF_MS={row[3]}')
    print('--- EXPLAIN ANALYZE (asset_financials ordered scan) ---')
    print(explain_fin)
    print('--- EXPLAIN ANALYZE (reconciliation trigger SUM with ix_ade_reconcile_cover) ---')
    print(explain_reconcile)


def main() -> None:
    parser = argparse.ArgumentParser(description='PG16 1,000-asset mixed-workload batch depreciation benchmark (RSK-11).')
    parser.add_argument('--assets', type=int, default=1000)
    parser.add_argument('--runs', type=int, default=5)
    args = parser.parse_args()
    db_url = os.environ.get('TEST_DATABASE_URL', '')
    run_benchmark(db_url, args.assets, args.runs)


if __name__ == '__main__':
    main()
