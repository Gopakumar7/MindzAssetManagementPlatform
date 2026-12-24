# MindZen ALCM — Staging RDS PostgreSQL 16 + `pgAudit` 1,000-Asset Benchmark Runbook (`RGR-P1-05` / Wave 7 Workstream B)

## Purpose

This runbook provides the exact, reproducible procedure for the Infrastructure / Release Owner to execute the mandatory 1,000-asset batch depreciation performance gate on a **dedicated staging AWS RDS PostgreSQL 16 instance** with `pgAudit` enabled.

> **Gate SLA:** `post_depreciation_run()` for 1,000 assets (`60% SL / 35% WDV / 5% HFS`, `950` eligible) **< 2.0 seconds** under active concurrent contention with `pgAudit` enabled.
> Do **not** run this benchmark against the live production database.

---

## 1. Prerequisites & Target Staging Environment

Provision or designate a dedicated staging RDS PostgreSQL 16 instance matching the intended production class:

- **Engine:** PostgreSQL 16.x (AWS RDS)
- **Recommended Instance Class:** `db.m6i.large` or `db.r6g.large` (record exact class, vCPU, RAM)
- **Storage:** `gp3` (record allocated GiB, provisioned IOPS, throughput MB/s)
- **Parameter Group:**
  - `shared_preload_libraries = pgaudit` (reboot required)
  - `pgaudit.log = ddl,role,write,misc_set`
  - `pgaudit.log_catalog = 0`, `pgaudit.log_parameter = 0`, `pgaudit.log_relation = 1`, `pgaudit.log_statement_once = 1`
  - `log_timezone = UTC`
  - `track_functions = pl` (for `pg_stat_user_functions` server-side trigger telemetry)
- **Database:** Dedicated disposable database `mindzen_staging_bench` with `CREATE EXTENSION IF NOT EXISTS pgaudit;` and `CREATE EXTENSION IF NOT EXISTS btree_gist;`
- **Network Topology:** Run the benchmark from the same VPC / subnet / ECS task or EC2 bastion that hosts the MindZen FastAPI backend so network RTT matches production.

---

## 2. Execution Procedure

```bash
# 1. Verify Alembic head and PostgreSQL extensions on the disposable staging DB
export STAGING_BENCH_URL="postgresql+psycopg://<user>:<pass>@<staging-rds-endpoint>:5432/mindzen_staging_bench?sslmode=require"
psql "$STAGING_BENCH_URL" -c "SELECT version();" \
  -c "SHOW shared_preload_libraries;" \
  -c "SHOW pgaudit.log;" \
  -c "SHOW track_functions;" \
  -c "CREATE EXTENSION IF NOT EXISTS pgaudit;" \
  -c "CREATE EXTENSION IF NOT EXISTS btree_gist;"

# 2. Run the 5-iteration concurrent 1,000-asset benchmark (NEVER set DATABASE_URL to the same target)
cd backend
export TEST_DATABASE_URL="$STAGING_BENCH_URL"
python scripts/benchmark_depreciation_1000.py --assets 1000 --runs 5 | tee /tmp/mindzen-rds-bench-pgaudit.log

# 3. Capture RDS CloudWatch metrics for the exact benchmark window (CPUUtilization, FreeableMemory, WriteIOPS, ReadIOPS, DatabaseConnections)
aws cloudwatch get-metric-statistics \
  --namespace AWS/RDS \
  --metric-name CPUUtilization \
  --dimensions Name=DBInstanceIdentifier,Value=<staging-rds-id> \
  --start-time <ISO_START> --end-time <ISO_END> --period 60 --statistics Average Maximum

# 4. Verify zero deadlocks on the staging DB
psql "$STAGING_BENCH_URL" -c "SELECT datname, deadlocks, conflicts FROM pg_stat_database WHERE datname = 'mindzen_staging_bench';"

# 5. Optional baseline comparison: repeat on an identical staging DB with pgaudit.log = 'none' to quantify pgAudit overhead.
```

---

## 3. Required Evidence for Gate Closure

Attach the full `/tmp/mindzen-rds-bench-pgaudit.log` and CloudWatch metric snapshots to the Release Sign-Off Ticket confirming:

1. Exact RDS instance class, storage type/IOPS, PG16 version, `pgaudit.log` setting, and network topology.
2. Every iteration's latency (`ITER=1` cold run and `ITER=2..5` warm runs), median, min, max, `CONTENDER_OPS > 0`, `LIVE_PEAK_LOCK_WAITS`, and `deadlocks = 0`.
3. `pg_stat_user_functions` server-side trigger call counts and total ms.
4. Explicit SLA determination (do not conceal cold-start > 2.0 s behind warm median).
