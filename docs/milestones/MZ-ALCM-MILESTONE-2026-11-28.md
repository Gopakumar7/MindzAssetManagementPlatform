# MindZen ALCM — Major Engineering Milestone

## Milestone

Asset Transfer Management Complete — Controlled Pilot Preparation Baseline

## Milestone Date

28 November 2026

---

## 1. Executive Summary

On 28 November 2026, the MindZen Asset Lifecycle Management (ALCM) platform reached a major engineering milestone: the complete end-to-end delivery, independent auditing, and real PostgreSQL 16 concurrency verification of **Asset Transfer Management** across the database, backend service layer, REST API, and Angular 22 frontend.

This milestone was built using incremental phase-gated engineering (Phase 1 foundation, Phase 2A service & row locking, Phase 2B REST API, Phase 2C Angular workflow, and dedicated PostgreSQL 16 concurrency verification). Every phase was followed by a strict read-only independent code audit and targeted remediation before proceeding—surfacing and fixing real production defects before any active database migration or pilot deployment (including a tenant oracle leak on transfer cancellation, a missing reference-sequence backfill for pre-existing companies, and missing backend `in_transit` guards on general asset editing).

With core platform domains and Asset Transfer Management functionally complete and verified across **94 PostgreSQL 16 backend regression tests**, **6 multi-connection PostgreSQL 16 concurrency tests**, **1 PostgreSQL 16 migration backfill/downgrade/re-upgrade test**, **424 Angular frontend tests**, and a clean Angular production build, MindZen ALCM is now transitioning from feature development to **Controlled Pilot Preparation** (backup/restore validation, migration rehearsal, runbooks, and pilot onboarding).

---

## 2. Git Baseline (Directly Verified)

| Field | Verified Value |
|---|---|
| **Branch** | `upgrade/angular-supported` |
| **Feature Commit Hash** | `10456c93e95184066ea7cb0c175783d9a90dad2d` (`10456c9`) |
| **Feature Commit Message** | `feat(transfers): implement Asset Transfer Management (Phases 1-2C) with PG 16 verification` |
| **Feature Commit Timestamp** | `2026-11-28 15:49:06 +0530` |
| **Remote Repository** | `https://github.com/Gopakumar7/MindzAssetManagementPlatform.git` (`Gopakumar7/MindzAssetManagementPlatform`) |
| **Remote Sync Status** | Synchronized (`origin/upgrade/angular-supported` = `10456c93e95184066ea7cb0c175783d9a90dad2d`) |
| **Working-Tree Status (Pre-Checkpoint)** | Clean (`## upgrade/angular-supported...origin/upgrade/angular-supported`) |
| **Milestone Tag** | `milestone/asset-transfer-complete-2026-11-28` |

---

## 3. Completed Platform Capabilities

### 3.1 Core Platform
- **Multi-Company Architecture & Tenant Isolation**: Strict company-scoped schema, composite tenant foreign keys, and tenant-boundary permission checks across all API routes.
- **Authentication & Authorization**: Session-cookie authentication, CSRF protection (`X-CSRF-Token`), system/company RBAC roles (`system_administrator`, `company_administrator`, `asset_manager`, `it_support`, `auditor`, `read_only_user`), and company-scoped permissions.
- **Audit Logging**: Transactionally coupled security/business audit events (`audit_events`) and asset history (`asset_history`) backed by PostgreSQL append-only triggers.
- **Asset Registry & Assignment Lifecycle**: Full asset master registry, numbering rules, bulk import, barcode/QR labels, and independent custodian assignment, handover, transfer, and return workflows.
- **Procurement & Receiving**: Suppliers, purchase orders (manual & external ingestion), goods receipts, goods receipt reversals, and goods returns to vendor with warehouse receipt ledgers.
- **Warranty, AMC, Maintenance & Preventive Maintenance**: Service contracts, corrective maintenance requests, preventive maintenance plans, recurring schedules, checklists, and work order generation.
- **Alerts, Dashboard & Operational Reporting**: Lifecycle alerts & Action Centre, in-app notifications, executive dashboard, operational/financial reports, and RFC-4180 CSV export with formula-injection neutralization.

### 3.2 Asset Transfer Management (Completed in This Milestone)
- **Implemented Lifecycle**:
  `draft → pending_approval → approved → dispatched → completed`
  - **Terminal States**: `rejected`, `cancelled`
- **Supported Transfer Types**:
  - `relocation` (intra-site location movement)
  - `inter_site` (movement between sites)
  - `department_reallocation` (organisational department / cost-centre reallocation)
- **Workflow & Governance Capabilities**:
  - **Approval Workflow & Strict Separation of Duties**: Initiator cannot approve or reject their own transfer (`HTTP 403`), enforced unconditionally in the service layer even for System Administrators.
  - **Dispatch & `in_transit` State**: Validates 6 stale-source dimensions (site, location, department, cost centre, status, custodian) under row locks, closes any active `AssetAssignment` (`status='transferred'`), clears active custody, and transitions the asset to `in_transit`.
  - **Receipt & Return-to-Source**: Formal receipt moves the asset to destination attributes with status `in_stock`; return-to-source (`is_returned_to_source=true`) restores original source snapshot attributes with status `in_stock`. Neither automatically creates a new custodian assignment—assignment remains an independent manual operation.
  - **Historical Custody Snapshot**: Captures `source_custodian_id` and `source_custodian_name` at initiation.
  - **Tenant Isolation & RBAC**: All 10 endpoints under `/api/v1/companies/{company_id}/transfers` enforce company membership at the API boundary (`asset.read` for read, `asset.assignment.manage` for mutations, `company.read` + creator-or-manager rule on `cancel`).
  - **Concurrency & Mutual Exclusion**: `SELECT ... FOR UPDATE` row locking on `AssetTransfer` and `Asset`, database partial unique index `uq_asset_active_transfer`, and mutual exclusion between transfer dispatch and maintenance request creation.
  - **Reference Numbering & Sequence Backfill**: Company-scoped `TRF` numbering via `ReferenceNumberService` plus idempotent backfill migration `20261128_trf_sequence_backfill` for pre-existing companies.
  - **In-Transit Asset Protection**: Backend `PATCH /companies/{company_id}/assets/{asset_id}` rejects modifications to `status`, `site_id`, `location_id`, `responsible_department_id`, `cost_center_id`, and `custodian_name` while `in_transit`, and rejects manual transitions into `in_transit`.
  - **Angular 22 Frontend Workflow**: Dedicated `Transfers` workspace tab, KPI-independent transfer list with composable filters and 100-record disclosure, create/edit modal with Save & Submit partial-failure recovery, transfer detail & lifecycle timeline, action confirmation modals with asset-status impact notices, and Asset Detail integration (`in_transit` banner, disabled restricted fields, Transfer Asset & Transfer History navigation).

---

## 4. Verification Matrix

| Category | Verification | Result | Evidence |
|---|---|---|---|
| Backend regression | Affected-domain PostgreSQL 16 suite (`foundation`, `reference_service`, `organization_assets`, `asset_assignments`, `asset_transfer_service`, `maintenance`, `asset_transfers_api`) | **94 passed, 0 failed, 0 skipped** | Executed against isolated disposable PostgreSQL 16 (`mindzen_transfer_concurrency_test`) on commit `10456c9` (`REG=0`, `94 passed in 244.34s`) |
| Concurrency | 6 multi-connection PostgreSQL 16 race scenarios (`test_asset_transfer_postgres_concurrency.py`) | **6/6 passed** | Executed via `ThreadPoolExecutor` + `threading.Barrier` against disposable PostgreSQL 16 (`CONC=0`, `6 passed in 1.25s`) |
| Frontend | Full Angular unit & component test suite (`npm test -- --watch=false`) | **424/424 passed** | Executed with Node `v22.23.2` / ChromeHeadless (`NG_TEST=0`, `424 SUCCESS in 4.518s`) |
| Production build | Angular production build (`npm run build`) | **Passed** | `Application bundle generation complete [18.892s]`, `NG_BUILD=0` |
| Migration | `20261125_asset_transfers` & `20261128_trf_sequence_backfill` upgrade → downgrade → re-upgrade on PostgreSQL 16 | **Passed** | Verified via Alembic against disposable PostgreSQL 16 (`MIG_EXIT=0`) |
| Sequence backfill | Existing companies, customized sequence preservation, downgrade, re-upgrade, new-company provisioning (`test_asset_transfer_sequence_backfill.py`) | **1/1 passed** | Verified on disposable PostgreSQL 16 (`1 passed in 8.88s`, `MIG_EXIT=0`) |
| Security corrections | Backend `in_transit` PATCH guards (all 6 protected fields + atomic multi-field + manual `in_transit` rejection) & cancel tenant oracle protection | **Passed** | Verified in `test_asset_transfers_api.py` (30 tests, all passing on PostgreSQL 16) |
| Git checkpoint | Commit, push, remote sync, and clean working tree | **Verified** | Directly verified: `origin/upgrade/angular-supported` at `10456c93e95184066ea7cb0c175783d9a90dad2d` |

---

## 5. Independent Audit Findings & Resolutions

### HIGH-1 — Asset Transfer Reference Sequence Provisioning for Pre-Existing Companies
- **Finding**: `20261125_asset_transfers` created `asset_transfers` without backfilling `asset_transfer` (`TRF`) rows in `reference_sequences` for existing companies, and `create_transfer` did not map `SequenceNotFoundError` / `SequenceInactiveError`.
- **Resolution**: Added idempotent Alembic migration `20261128_trf_sequence_backfill` (30-char revision ID within `VARCHAR(32)`), preserved existing/customized sequences via `ON CONFLICT DO NOTHING` and targeted downgrade, verified new-company provisioning, and mapped sequence errors to HTTP `409 Conflict` in `asset_transfers.py`.

### HIGH-2 — General Asset PATCH Allowed Modifying In-Transit Assets
- **Finding**: `PATCH /companies/{company_id}/assets/{asset_id}` did not block edits to `in_transit` assets or manual transitions into `in_transit`.
- **Resolution**: Added server-side `IN_TRANSIT_PROTECTED_FIELDS` guard (`status`, `site_id`, `location_id`, `responsible_department_id`, `cost_center_id`, `custodian_name`) returning atomic HTTP `409 Conflict`, while permitting safe non-sensitive edits (`notes`, `vendor_reference`) and keeping transfer dispatch/receipt intact.

### Prior Phase 2B & Phase 2C Audit Corrections (Also Resolved)
- **Phase 2B Medium**: Added `require_permission("company.read")` on `POST /transfers/{id}/cancel` to eliminate cross-tenant 403-vs-404 oracle disclosure.
- **Phase 2B Low**: Normalized `payload=None` safely in `AssetTransferService.approve_transfer`.
- **Phase 2C High**: Fixed Save & Submit partial-failure recovery (transitions modal to edit mode so retry submits existing draft without recreating a duplicate) and tenant-specific filter reset on company switch.
- **Phase 2C Medium**: Added async tenant/site race guards, decoupled KPI summary totals from table status filters, disabled all 6 restricted fields in Asset Detail while `in_transit`, and added transparent 100-record truncation notices.

### MEDIUM — Lock-Ordering Invariant (Documented)
- **Invariant**: `AssetTransfer → Asset`
- Transfer lifecycle mutations acquire `FOR UPDATE` on `AssetTransfer` first and then `Asset`; maintenance and asset routes lock `Asset` only and never lock `AssetTransfer`. No deadlock cycle exists today, and consistent lock ordering must be preserved in any future cross-domain operations.

### LOW — Frontend 100-Record Fetch Cap & Style Budget Notice
- **100-Record Cap**: Transfer list (`limit=100`) and create-modal asset selector (`page_size=100`) display explicit truncation notices (`#transfer-limit-notice`, `100+` KPI indicator, `#asset-limit-notice`) so users are never misled into assuming a complete dataset.
- **Style Budget**: `asset-transfer-detail.component.scss` is `2.11 kB` (107 bytes over the `2.00 kB` warning threshold, well under the `4.00 kB` error limit); non-blocking for pilot.

---

## 6. Database State — CRITICAL DISTINCTION

### Active Application Database State (Directly Verified — Untouched)
- **Active Database**: `mindzen` (container `mindzen-postgres`, `postgres:16-alpine`)
- **Current Alembic Revision**: `20261120_pm_sequence_backfill`
- **Asset Transfer Migrations Applied?**: **NO** (`20261125_asset_transfers` and `20261128_trf_sequence_backfill` have **NOT** been applied to `mindzen`).
- **`asset_transfers` Table Status**: Does **NOT** exist (`Did not find any relation named "asset_transfers".`).

### Verified Development / Test Database State (Isolated & Torn Down)
- **Disposable Container**: `mindzen-postgres-transfer-verify` (database `mindzen_transfer_concurrency_test`, dedicated ephemeral credentials, no persistent volume).
- **Verified Revision**: `20261128_trf_sequence_backfill (head)` (upgrade, downgrade, re-upgrade, backfill, concurrency, and 94 regression tests all verified).
- **Current Status**: Stopped and removed after verification.

---

## 7. Known Limitations & Risks

- **Controlled pilot has not yet been deployed** to any pilot or production environment.
- **No migration has been executed against the active `mindzen` database.**
- **Backup and restore verification** against a real database snapshot is still pending and is the immediate next operational step.
- **Migration rehearsal and rollback rehearsal** on a restored copy of the active database are still required prior to pilot go-live.
- **Pilot user acceptance testing (UAT)** has not yet been executed.
- **Frontend 100-record fetch cap** on the transfer list and create-modal asset dropdown (transparently disclosed in the UI; server-side pagination and searchable asset lookup are planned post-pilot).

---

## 8. Next Phase — Controlled Pilot Preparation

Planned operational validation sequence before any pilot deployment:

1. Backup verification
2. Restore verification in isolation
3. Environment and deployment architecture review
4. Deployment runbook authoring
5. Migration rehearsal on restored database (`20261120_pm_sequence_backfill` → `20261125_asset_transfers` → `20261128_trf_sequence_backfill`)
6. Rollback rehearsal
7. Pilot user and asset selection
8. Pilot onboarding documentation
9. Pilot acceptance criteria sign-off
10. Feedback and defect tracking process
11. Deployment readiness review
12. Explicit stakeholder approval before pilot deployment

> **IMPORTANT**: **No deployment or active database migration is authorized by this milestone.**
