# MindZen ALCM — Backup & Restore Verification Checkpoint

## Phase
**Controlled Pilot Preparation Phase 1 — Backup & Restore Verification**

## Objective
Establish and verify a reliable, repeatable PostgreSQL backup and isolated restoration procedure before pilot deployment, proving that the active `mindzen` database can be backed up read-only and restored cleanly into an isolated PostgreSQL 16 environment with full schema, constraint, trigger, row-count, and application-readiness fidelity.

## Milestone Date
28 November 2026

## Verification Verdict
**BACKUP AND RESTORE VERIFIED — READY FOR NEXT PHASE**

---

## 1. Source Database Identification (Read-Only Verified)

| Field | Verified Value |
|---|---|
| **Active Container** | `mindzen-postgres` (`postgres:16-alpine`) |
| **PostgreSQL Version** | `PostgreSQL 16.15` (`x86_64-pc-linux-musl`) |
| **Active Database** | `mindzen` |
| **Active Docker Volume** | `mindzassetmanagementplatform_postgres_data` → `/var/lib/postgresql/data` |
| **Source Alembic Revision** | `20261120_pm_sequence_backfill` |
| **Source Backend Readiness** | `{"status":"ready","database":{"available":true,"message":"database connection is healthy"}}` |
| **Operation Mode** | Strictly read-only (`pg_dump -Fc`); active database unmodified |

---

## 2. Backup Artifact Details

| Field | Verified Value |
|---|---|
| **Backup Directory** | `backups/` (excluded from Git via `.gitignore`) |
| **Backup Filename** | `mindzen_pre_pilot_backup_20261128_162831.dump` |
| **Backup Format** | PostgreSQL custom archive (`pg_dump -Fc --no-owner --no-privileges`) |
| **Backup Size** | `311,933 bytes` (`304.6 KiB`) |
| **Created Timestamp** | `2026-11-28T16:28:32+05:30` |
| **`pg_dump` Exit Code** | `0` |
| **Backup Duration** | `771 ms` (`0.77 s`) |
| **Archive TOC Entries** | `564` |
| **SHA-256 Checksum** | `F21932811F0F1C73F6A2667BCE136CF90E671C103B9528DD543217997A71F22B` |

---

## 3. Isolated Restore Environment

| Field | Verified Value |
|---|---|
| **Disposable Network** | `mindzen-restore-verify-net` (isolated from `mindzassetmanagementplatform_default`) |
| **Disposable Volume** | `mindzen_restore_verify_vol` (separate from active volume) |
| **Disposable PG Container** | `mindzen-postgres-restore-verify` (`postgres:16-alpine`) |
| **Restored Database** | `mindzen_restore_verify` |
| **Pre-Restore SHA-256 Check** | Matched (`F21932811F0F1C73F6A2667BCE136CF90E671C103B9528DD543217997A71F22B`) |
| **`pg_restore` Exit Code** | `0` (`--no-owner --no-privileges --exit-on-error`) |
| **Restore Duration** | `3,364 ms` (`3.36 s`) |
| **Post-Restore Migrations Run?** | **NO** (restored revision verified as-is) |

---

## 4. Source vs. Restored Comparison Table

| Verification | Source (`mindzen`) | Restored (`mindzen_restore_verify`) | Result |
|---|---:|---:|---|
| PostgreSQL version | `PostgreSQL 16.15` | `PostgreSQL 16.15` | **MATCH** |
| Alembic revision | `20261120_pm_sequence_backfill` | `20261120_pm_sequence_backfill` | **MATCH** |
| Public schema count | 1 | 1 | **MATCH** |
| Base tables count | 59 | 59 | **MATCH** |
| Foreign keys | 148 | 148 | **MATCH** |
| Indexes | 267 | 267 | **MATCH** |
| Triggers | 10 | 10 | **MATCH** |
| Sequences | 1 | 1 | **MATCH** |
| `companies` | 4 | 4 | **MATCH** |
| `users` | 5 | 5 | **MATCH** |
| `roles` | 6 | 6 | **MATCH** |
| `permissions` | 31 | 31 | **MATCH** |
| `company_memberships` | 4 | 4 | **MATCH** |
| `assets` | 23 | 23 | **MATCH** |
| `asset_categories` | 24 | 24 | **MATCH** |
| `asset_assignments` | 7 | 7 | **MATCH** |
| `sites` | 3 | 3 | **MATCH** |
| `locations` | 6 | 6 | **MATCH** |
| `departments` | 5 | 5 | **MATCH** |
| `cost_centers` | 4 | 4 | **MATCH** |
| `suppliers` | 6 | 6 | **MATCH** |
| `purchase_orders` | 5 | 5 | **MATCH** |
| `goods_receipts` | 4 | 4 | **MATCH** |
| `goods_returns` | 0 | 0 | **MATCH** |
| `asset_service_contracts` | 5 | 5 | **MATCH** |
| `maintenance_requests` | 6 | 6 | **MATCH** |
| `preventive_maintenance_plans` | 1 | 1 | **MATCH** |
| `preventive_maintenance_schedules` | 6 | 6 | **MATCH** |
| `verification_campaigns` | 1 | 1 | **MATCH** |
| `asset_financials` | 21 | 21 | **MATCH** |
| `asset_alerts` | 11 | 11 | **MATCH** |
| `reference_sequences` | 41 | 41 | **MATCH** |
| `audit_events` | 112 | 112 | **MATCH** |

*Note: Volatile session/runtime tables (e.g. `auth_sessions`, `login_attempts`) were excluded from strict business-row equality checks; all core business, master, governance, and audit tables matched 100%.*

---

## 5. Isolated Application Verification

An isolated backend container (`mindzen-backend-restore-verify`, image `mindzassetmanagementplatform-backend`) was attached solely to `mindzen-restore-verify-net` (zero network route to active `mindzen-postgres`):
- **Backend Startup**: Succeeded cleanly.
- **`GET /api/v1/health`**: `{"status":"ok","service":"mindzen-alcm","version":"0.1.0"}`
- **`GET /api/v1/health/ready`**: `{"status":"ready","database":{"available":true,"message":"database connection is healthy"}}`
- **Verified Target DB Identity (`SELECT current_database()`)**: `mindzen_restore_verify`
- **Read-Only ORM Check (`Company`, `User`, `Asset`)**: `4`, `5`, `23` (exact match with source).

---

## 6. Disposable Environment Cleanup & Active Database Safety Confirmation

### Disposable Resource Cleanup
All temporary restore verification resources were explicitly removed after verification:
- Container `mindzen-backend-restore-verify` — removed
- Container `mindzen-postgres-restore-verify` — removed
- Docker volume `mindzen_restore_verify_vol` — removed
- Docker network `mindzen-restore-verify-net` — removed

### Active Database Safety Confirmation
- Active PostgreSQL container `mindzen-postgres` and volume `mindzassetmanagementplatform_postgres_data` remained untouched and healthy throughout.
- Active `mindzen` database remains at Alembic revision `20261120_pm_sequence_backfill`.
- Asset Transfer migrations have **not** been applied (`asset_transfers` table does not exist in `mindzen`).
- Backup artifact `backups/mindzen_pre_pilot_backup_20261128_162831.dump` remains intact locally and excluded from Git via `.gitignore`.

---

## 7. Findings & Remaining Risks

- **Findings**: Zero restore errors, zero schema/constraint/trigger discrepancies, zero row-count mismatches. Append-only triggers on `audit_events` and `reference_sequence_audits` restored cleanly.
- **Remaining Risks**:
  - Backups currently reside only on the local host `backups/` directory; off-host/encrypted backup replication should be configured prior to production operation.
  - Migration rehearsal (`20261120_pm_sequence_backfill` → `20261125_asset_transfers` → `20261128_trf_sequence_backfill`) and rollback rehearsal on a restored copy of `mindzen` remain to be executed in the next Controlled Pilot Preparation phase.

---

## 8. Final Verdict

**BACKUP AND RESTORE VERIFIED — READY FOR NEXT PHASE**

*(This checkpoint validates operational backup/restore readiness only; it does not authorize pilot deployment or active database migration.)*
