# MindZen MAMP — Stage 4B SME User Acceptance Test Results & Pilot Readiness Verdict

**Document Status:** Final Execution Report (Updated with Stage 4C Closure Re-Verification — see `docs/testing/stage-4c-pilot-readiness-closure.md`)  
**Stage 4B Baseline Commit:** `faec42af4c000340f3c0df76024563a2dcd81aa6` (59/62 passed, 3 failed)  
**Stage 4C Re-Verification:** **62/62 passed, 0 failed** (all software defects `DEF-S4B-01`–`DEF-S4B-04` CLOSED; `DEF-S4B-05` physical Android/iOS camera check remains NOT EXECUTED — checklist in Stage 4C closure report).
**Date:** 2026-12-25  
**Repository:** `Gopakumar7/MindzAssetManagementPlatform`  
**Branch:** `feat/phase-1a-1-review`  
**Baseline Commit Tested:** `faec42af4c000340f3c0df76024563a2dcd81aa6` (Stage 4A: Pilot Blockers & Mobile Support)  
**Test Plan Reference:** `docs/testing/sme-user-acceptance-test-plan.md`  
**Automated Simulation Suite:** `e2e/sme-uat-simulation.e2e.mjs` + `e2e/seed_sme_uat.py`  
**Test Environment:** Isolated disposable PostgreSQL 16 (`postgres:16-alpine`), FastAPI/Uvicorn, Angular 22 production build served via Nginx 1.27, Playwright/Chromium (`1440x900` desktop + `390x844` mobile emulation). Live `mindzen-postgres` was **never** connected to or modified.

---

## 1. Executive Summary & Pilot Readiness Verdict

### Verdict: **`GO WITH CONDITIONS`**

MindZen MAMP successfully executed **59 of 62** end-to-end SME operational acceptance test cases (**95.2% pass rate**) across a realistic 1,008-asset SME simulation (**Apex Precision Works Pvt Ltd — `APEX-SME`**) with **0 P0 defects**, **0 P1 defects**, **0 uncaught browser console errors**, and **0 unexpected HTTP 5xx responses**.

All Stage 4A P0 pilot-blocker remediations held up under live end-to-end execution:
- Controlled password reset (`/forgot-password`, admin-triggered reset, `/reset-password`), single-use token replay rejection, non-enumeration, and immediate prior-session revocation all passed (`SME-008`–`SME-011`).
- Durable PostgreSQL-backed bulk CSV import survived a **real FastAPI process kill & restart** between preview and confirm (`SME-019`) and imported 100 assets cleanly in a single live upload (`SME-018`).
- Physical verification discrepancy resolution with `update_master` on a `missing` asset completed with HTTP 200 and zero `NameError` regression (`SME-049`).
- Mobile verification scanner modal (`390x844` emulation) cleanly handled QR lookup URLs, raw CODE128 tags, duplicate scans, invalid labels, camera-unavailable fallback, and simulated HTTP 503 network outages (`SME-042`–`SME-047`).
- Cross-tenant isolation against `BETA-ISO` (`SME-057`), Maker-Checker disposal SoD (`SME-026`–`SME-028`), and append-only audit logging with zero secret leakage (`SME-059`) all passed.

**Why `GO WITH CONDITIONS` (and not unconditional `GO`):**
1. **Condition 1 (Physical Mobile Device Verification):** Headless Chromium `390x844` emulation verified UI layout, fallback behavior, and scan submission, **not** physical Android Chrome / iOS Safari live camera barcode scanning (`BarcodeDetector` / `getUserMedia`) over customer HTTPS. A 30-minute physical handset smoke test is required before field-audit rollout.
2. **Condition 2 (P2 Mobile Horizontal Overflow — `DEF-S4B-01`):** At `390x844`, the Asset Workspace header, company selector, and verification campaign table overflow horizontally (`scrollWidth=698 > clientWidth=390`), requiring horizontal scrolling to reach the `Open Campaign →` button.
3. **Condition 3 (P2 Report CSV Export — `DEF-S4B-02`):** Backend `/reports/asset-register?format=csv` returns JSON rather than `text/csv`; pilot customers requiring server-side CSV downloads need either UI-side export verification or a dedicated CSV export endpoint.
4. **Condition 4 (Pre-Pilot IT/Ops Deployment & Live SMTP Check):** Initial Docker deployment, TLS/HTTPS termination, first System Administrator bootstrap, and customer SMTP credential check must follow `docs/operations/sme-onboarding-runbook.md`.

---

## 2. Summary Metrics

| Metric | Count | Notes |
|---|---:|---|
| **Total Test Cases Planned** | **62** | `SME-001` through `SME-062` |
| **Passed** | **59** | 95.2% pass rate |
| **Failed** | **3** | `SME-020` (P3), `SME-050` (P2), `SME-056` (P2) |
| **Blocked** | **0** | All 62 cases executed |
| **N/A** | **0** | Physical handset camera test tracked as separate operational condition (`DEF-S4B-05`) |
| **P0 (Critical / Blocker) Defects** | **0** | None |
| **P1 (High / Data Integrity or Security) Defects** | **0** | None |
| **P2 (Medium / Operational UX or Functional Gap) Defects** | **2** | `DEF-S4B-01`, `DEF-S4B-02` |
| **P3 (Low / Polish & Edge-Case Ergonomics) Defects** | **3** | `DEF-S4B-03`, `DEF-S4B-04`, `DEF-S4B-05` |
| **Uncaught Browser Console Errors** | **0** | Verified across desktop + mobile sessions (`SME-060`) |
| **Unexpected HTTP 5xx Responses** | **0** | Verified across all requests (`SME-061`) |

---

## 3. Simulation Profile & Environment Scope Honesty

| Dimension | Simulated Reality |
|---|---|
| **Primary SME Tenant** | Apex Precision Works Pvt Ltd (`APEX-SME`, `CMP-0001`, India / `INR` / `IND_AS`) |
| **Sites & Locations** | 3 sites (`BLR-HQ`, `PUN-PLT`, `MUM-BR`) + 3 locations (`BLR-FL3`, `PUN-BAY1`, `MUM-OFF`) |
| **Departments** | 3 departments (`ENG`, `OPS`, `FIN`) |
| **Asset Categories** | 8 total (6 pre-seeded by company creation + `FURNITURE`, `OFFICE_EQ` added) |
| **Users & Roles** | 1 System/Company Admin + 1 Checker Admin + 2 Asset Managers + 3 Read-Only Employees + 1 IT Support + 1 Auditor |
| **Asset Scale** | **1,008 total assets** (1 manual + 100 live CSV import + 5 post-restart CSV import + 2 concurrent CSV import + 900 scaled assets via `seed_sme_uat.py` + 2 GRN-received assets) |
| **Secondary Isolation Tenant** | Beta Isolation Corp (`BETA-ISO`) with separate admin and asset |
| **Mobile Testing Scope** | **Browser-emulated `390x844` Chromium** (NOT a physical Android/iOS device). Live camera `getUserMedia` / `BarcodeDetector` hardware decoding was **not** tested on a physical phone. |

---

## 4. Workflow-by-Workflow Execution Summary

| Section | Workflow Area | Cases | Passed | Failed | Result |
|---|---|---:|---:|---:|---|
| **A** | SME Onboarding, Auth, Invitations, Password Reset & RBAC | 12 (`SME-001`–`SME-012`) | 12 | 0 | **PASS** |
| **B** | Asset Registry, Manual Entry, 100-Asset CSV Import, Restart Durability & 1,000-Asset Scale | 9 (`SME-013`–`SME-021`) | 8 | 1 (`SME-020`) | **PASS WITH P3** |
| **C** | Daily Lifecycle (Assignment, Handover, Return, Inter-Site Transfer, History, Maker-Checker Disposal) | 7 (`SME-022`–`SME-028`) | 7 | 0 | **PASS** |
| **D** | Procurement (Supplier, PO, Partial GRN, Traceable Assets, Reports) | 5 (`SME-029`–`SME-033`) | 5 | 0 | **PASS** |
| **E** | Maintenance, Preventive Maintenance Plans/Work Orders, Warranties & Alerts | 7 (`SME-034`–`SME-040`) | 7 | 0 | **PASS** |
| **F** | Physical Verification & Mobile QR/Barcode Scanning (`390x844` Emulation) | 10 (`SME-041`–`SME-050`) | 9 | 1 (`SME-050`) | **PASS WITH P2** |
| **G** | Search, Multi-Filter, Reports, Finance Book Dashboard & CSV Export | 6 (`SME-051`–`SME-056`) | 5 | 1 (`SME-056`) | **PASS WITH P2** |
| **H** | Security, Cross-Tenant Isolation, Security Profile & Audit Trail | 3 (`SME-057`–`SME-059`) | 3 | 0 | **PASS** |
| **I** | Stability, Zero Console Errors, Zero HTTP 5xx & Concurrent Import Safety | 3 (`SME-060`–`SME-062`) | 3 | 0 | **PASS** |

---

## 5. Complete 62-Case Execution Matrix (`SME-001`–`SME-062`)

| ID | Section | Result | Recorded Evidence |
|---|---|---|---|
| `SME-001` | A | **PASS** | Logged in as `admin@apex-sme.invalid` via `/login` UI; `/api/v1/auth/me` returned 200 and `mindzen_csrf` cookie present. |
| `SME-002` | A | **PASS** | Created `APEX-SME` (`CMP-0001`, `INR`, `IND_AS`, `Asia/Kolkata`). |
| `SME-003` | A | **PASS** | Created 3 sites (`BLR-HQ`, `PUN-PLT`, `MUM-BR`) and 3 locations (`BLR-FL3`, `PUN-BAY1`, `MUM-OFF`). |
| `SME-004` | A | **PASS** | Created 3 departments (`ENG`, `OPS`, `FIN`). |
| `SME-005` | A | **PASS** | Verified 6 pre-seeded default categories + created `FURNITURE` and `OFFICE_EQ` (8 active categories). |
| `SME-006` | A | **PASS** | Issued 7 company invitations (2 `asset_manager`, 3 `read_only_user`, 1 `it_support`, 1 `auditor`). |
| `SME-007` | A | **PASS** | `am1@apex-sme.invalid` accepted invitation via `/invite?token=...` UI and logged in; all 7 SME members active. |
| `SME-008` | A | **PASS** | `/forgot-password` UI returned identical generic message for both active and non-existent emails (no account enumeration). |
| `SME-009` | A | **PASS** | Admin-triggered password reset completed via `/reset-password?token=...` UI for `emp2@apex-sme.invalid`; new password authenticated. |
| `SME-010` | A | **PASS** | Replaying consumed password reset token rejected with HTTP 400. |
| `SME-011` | A | **PASS** | Prior active `emp2` browser session immediately revoked (HTTP 401 on `/api/v1/auth/me`) after password reset. |
| `SME-012` | A | **PASS** | `read_only_user` (`emp1`) denied asset creation with HTTP 403. |
| `SME-013` | B | **PASS** | Manual asset created with auto-generated tag `APEX-SME-AST-00001`. |
| `SME-014` | B | **PASS** | Duplicate `asset_number` (`APEX-SME-AST-00001`) rejected with HTTP 422. |
| `SME-015` | B | **PASS** | Asset updated (`Latitude 7450 Ultra`); 3 lifecycle history records preserved. |
| `SME-016` | B | **PASS** | Bulk CSV template downloaded with all 18 expected headers (`category_code,...,asset_number`). |
| `SME-017` | B | **PASS** | Invalid 2-row CSV flagged 2/2 invalid rows with row-level validation errors (`valid_rows=0`). |
| `SME-018` | B | **PASS** | Live 100-asset CSV preview & confirm succeeded (`HTTP 200`, `imported_count=100`). |
| `SME-019` | B | **PASS** | Staged 5-row `preview_token` survived a **real FastAPI process kill & restart** and confirmed with `HTTP 200`, `imported_count=5`. |
| `SME-020` | B | **FAIL** | **DEF-S4B-03 (P3):** Replaying confirm with same `preview_token` + `idempotency_key` prevented duplicate assets, but returned `HTTP 400 "Invalid or expired import preview token"` instead of an idempotent `200 OK` replay summary. |
| `SME-021` | B | **PASS** | 1,000-asset scale verified (`total=1006` pre-GRN, `1008` post-GRN; list query latency `89ms`). |
| `SME-022` | C | **PASS** | Assigned `APEX-SME-AST-00001` to `emp1@apex-sme.invalid` and recorded signed handover. |
| `SME-023` | C | **PASS** | Returned `APEX-SME-AST-00001` cleanly to `in_stock`. |
| `SME-024` | C | **PASS** | Completed full inter-site transfer workflow (`submit → approve → dispatch → receive`) from `BLR-HQ` to `PUN-PLT`; asset `site_id` updated. |
| `SME-025` | C | **PASS** | Asset lifecycle history contained 12 chronological events with strictly positive, unique `lifecycle_seq` values. |
| `SME-026` | C | **PASS** | Two-step disposal requested by Maker (`admin`) on `APX-RST-001` and approved by independent Checker (`checker@apex-sme.invalid`). |
| `SME-027` | C | **PASS** | Maker self-approval of disposal blocked with HTTP 403 (Segregation of Duties enforced). |
| `SME-028` | C | **PASS** | Disposal audit event verified in `/api/v1/security/audit`. |
| `SME-029` | D | **PASS** | Created supplier `SUP-TECH-01` (Deccan Tech Distributors Pvt Ltd). |
| `SME-030` | D | **PASS** | Created Purchase Order `APEX-SME-PO-2026-27-00001` for 3 laptops. |
| `SME-031` | D | **PASS** | Posted partial GRN `APEX-SME-GRN-2026-27-00001` for 2 of 3 units; 2 serialized traceable assets created. |
| `SME-032` | D | **PASS** | PO status accurately transitioned to `partially_received`. |
| `SME-033` | D | **PASS** | Procurement report returned HTTP 200. |
| `SME-034` | E | **PASS** | Created high-priority maintenance request on `APEX-SME-AST-00001`. |
| `SME-035` | E | **PASS** | Transitioned maintenance request `open → in_progress → resolved` with resolution notes. |
| `SME-036` | E | **PASS** | Created and activated quarterly Preventive Maintenance plan with mandatory checklist item. |
| `SME-037` | E | **PASS** | Generated due PM work orders (`HTTP 200`, 4 work orders generated). |
| `SME-038` | E | **PASS** | Created warranty contract (`WRN-2026-001`) and verified warranty-expiry report (`HTTP 200`). |
| `SME-039` | E | **PASS** | Synced lifecycle alerts (8 alerts generated) and acknowledged first alert (`HTTP 200`). |
| `SME-040` | E | **PASS** | Maintenance report returned HTTP 200. |
| `SME-041` | F | **PASS** | Created and started verification campaign `APEX-SME-VC-2026-27-00001` (`in_progress`, 57 expected laptops at `BLR-FL3`). |
| `SME-042` | F | **PASS** | Mobile scanner modal extracted `APEX-LAP-00024` from QR URL (`https://mindzen.local/?lookup=APEX-LAP-00024`) and recorded observation. |
| `SME-043` | F | **PASS** | Mobile scanner modal verified raw CODE128 tag `APEX-LAP-00048`. |
| `SME-044` | F | **PASS** | Duplicate scan of `APEX-LAP-00024` flagged gracefully: `"Duplicate scan: APEX-LAP-00024 was already verified in this campaign."` |
| `SME-045` | F | **PASS** | Non-existent label `APX-NONEXISTENT-99999` rejected cleanly: `"Label \"APX-NONEXISTENT-99999\" is not in this campaign's expected asset list."` |
| `SME-046` | F | **PASS** | Camera-unavailable fallback rendered cleanly on headless Chromium with manual/USB barcode input active. |
| `SME-047` | F | **PASS** | Intercepted HTTP 503 network outage surfaced clear retryable message without crash: `"Network or server error recording observation for APEX-LAP-00072. Please try again."` |
| `SME-048` | F | **PASS** | Recorded `is_found=false` observation and transitioned campaign to `under_review`; missing discrepancy generated. |
| `SME-049` | F | **PASS** | Resolved `missing` discrepancy with `resolution_action="update_master"` (`HTTP 200`, zero Stage 4A A2 `NameError` regression) and completed campaign. |
| `SME-050` | F | **FAIL** | **DEF-S4B-01 (P2):** On `390x844` mobile viewport, Asset Workspace & Verification list overflow horizontally (`scrollWidth=698 > clientWidth=390`). |
| `SME-051` | G | **PASS** | Exact asset lookup (`?code=APEX-SME-AST-00001`) returned matching asset in `68ms` across 1,008 assets. |
| `SME-052` | G | **PASS** | Combined `status=in_stock` + `category_id=LAPTOP` + `site_id=BLR-HQ` filter returned 25 matching assets. |
| `SME-053` | G | **PASS** | Asset Register report returned all 1,008 assets (`HTTP 200`). |
| `SME-054` | G | **PASS** | Asset Allocation report returned HTTP 200. |
| `SME-055` | G | **PASS** | Finance book dashboard returned HTTP 200 for `STAT-IN` book. |
| `SME-056` | G | **FAIL** | **DEF-S4B-02 (P2):** `GET /api/v1/companies/{id}/reports/asset-register?format=csv` ignored `?format=csv` and returned `application/json` instead of `text/csv`. |
| `SME-057` | H | **PASS** | `APEX-SME` Asset Manager denied access to `BETA-ISO` company list (`HTTP 404`) and asset (`HTTP 404`). |
| `SME-058` | H | **PASS** | `/api/v1/security/profile` reported active `profile="base"`. |
| `SME-059` | H | **PASS** | `/api/v1/security/audit` returned 100 events with zero plaintext passwords or reset tokens exposed. |
| `SME-060` | I | **PASS** | Zero uncaught browser console errors across all desktop (`1440x900`) and mobile (`390x844`) sessions. |
| `SME-061` | I | **PASS** | Zero unexpected HTTP 5xx responses across all SME simulation requests. |
| `SME-062` | I | **PASS** | Concurrent double-submit of `POST /assets/import/confirm` by `am1` handled safely without 5xx or duplicates (`statuses=[200, 400]`, `APX-CNC-001` created exactly once). |

---

## 6. Defect Register (Prioritized P0–P3)

*Per Stage 4B rules, NO application defects were patched during testing. All discovered defects are documented below with exact evidence and remediation recommendations.*

| Defect ID | Severity | Linked Case(s) | Component | Observed Behavior & Evidence | Impact on SME Pilot | Recommended Remediation |
|---|---|---|---|---|---|---|
| **DEF-S4B-01** | **P2 — CLOSED (Stage 4C)** | `SME-050` | Frontend CSS (`app.component`, `registry.component.scss`) | On a `390x844` mobile viewport, `document.documentElement.scrollWidth` measured **`698px`** vs `clientWidth=390px` (308px horizontal overflow). Top navigation user email, `Company scope` select, and Verification campaign table (`Open Campaign →` button) clip off-screen to the right. (Screenshot evidence captured in `04_mobile_verification_390x844.png`; note the Scanner modal itself in `05_mobile_scanner_modal.png` fits cleanly within `390px`.) | Field auditors on smartphones must scroll horizontally to find `Open Campaign →` and see clipped header controls, creating friction during mobile floor audits. | **CLOSED in Stage 4C:** Verified 0px overflow and `>= 44px` CTA across `320/375/390/430/640px`. |
| **DEF-S4B-02** | **P2 — CLOSED (Stage 4C)** | `SME-056` | Frontend CSV Export (`registry.component.ts`) | `GET /api/v1/companies/{id}/reports/asset-register?format=csv` returns `200 OK` with `Content-Type: application/json` (ignores `?format=csv`). | Clarified intended contract: browser-side CSV generation via `exportReportCsv()` + `serializeCsvCell()` (UTF-8 BOM + formula-injection neutralization). | **CLOSED in Stage 4C:** Documented browser-side CSV contract and verified real browser download (`1,009` lines, UTF-8 BOM). |
| **DEF-S4B-03** | **P3 — CLOSED (Stage 4C)** | `SME-020`, `SME-062` | Backend Bulk Import (`staged_asset_imports`) | Re-submitting `POST /assets/import/confirm` with the same `preview_token` and `idempotency_key` prevents duplicate asset creation (safe!), but returns `HTTP 400 "Invalid or expired import preview token"` instead of returning the stored idempotent `200 OK` import summary. | If an SME user double-clicks Confirm or retries after a transient Wi-Fi drop, they receive a confusing error message even though their import succeeded. | **CLOSED in Stage 4C:** Added `idempotency_key` + `result_json` migration (`20270104_s4c_import_idempotency`); verified `200 OK` replay, `409` key reuse conflict, and `403` cross-tenant/cross-actor denial. |
| **DEF-S4B-04** | **P3 — CLOSED (Stage 4C)** | Observed in `SME-026` | Backend Finance Disposal (`schemas.py`, `finance_service.py`) | (1) `disposal_method` is validated only by PostgreSQL `CHECK` constraint `ck_asset_disposals_method` rather than Pydantic `Literal`, so an invalid method string triggers `IntegrityError` mapped to misleading `HTTP 409 "Disposal record conflict; refresh and retry"`. (2) `disposal_reason` has `max_length=32`, rejecting natural SME prose descriptions. | Confusing error message if API callers pass an unexpected disposal method; users must keep reason short and place detail in `notes`. | **CLOSED in Stage 4C:** Enforced exact Pydantic `Literal` enums on `AssetDisposalCreate` returning `HTTP 422`; regression-tested. |
| **DEF-S4B-05** | **P3 — OPEN / NOT EXECUTED** | Mobile Hardware Gap | Physical Mobile Verification | Live camera `getUserMedia` + `BarcodeDetector` (Android Chrome) / fallback (iOS Safari) over HTTPS could not be tested on physical mobile hardware in this headless Docker environment. | Unverified camera autofocus/lighting behavior on real SME Android/iPhone devices until a physical pilot smoke test is executed. | **Checklist Ready (Stage 4C):** 10-step Android Chrome & iOS Safari HTTPS procedure documented in `docs/testing/stage-4c-pilot-readiness-closure.md`; awaiting physical handset execution. |

---

## 7. Top 5 SME Pilot Risks & Mitigations

1. **Physical Mobile Camera Scanning Untested on Real Hardware (`DEF-S4B-05`):**
   *Mitigation:* Perform a 30-minute physical Android + iOS HTTPS scan check before field rollout; remember USB/Bluetooth HID scanners and manual entry already work as verified zero-camera fallbacks (`SME-046`).
2. **Mobile Table Horizontal Overflow (`DEF-S4B-01`):**
   *Mitigation:* Fix the `<= 640px` navbar and verification table layout before large-scale mobile auditor rollout (estimated 0.5-day CSS fix).
3. **First-Time SME Deployment & SMTP Configuration Complexity:**
   *Mitigation:* Require IT/ops to follow `docs/operations/sme-onboarding-runbook.md` step-by-step and run `scripts/validate_smtp_config.py` before inviting pilot users so password-reset and invitation emails deliver reliably.
4. **Backend Report CSV Export Expectation (`DEF-S4B-02`):**
   *Mitigation:* Confirm with the pilot SME whether UI table export suffices for week 1, or add server-side `?format=csv` streaming export in the next maintenance patch.
5. **Bulk Import Retry Confusion (`DEF-S4B-03`):**
   *Mitigation:* Zero data corruption risk (duplicates are strictly prevented), but returning idempotent `200 OK` on matching `idempotency_key` replay will eliminate user confusion on flaky office Wi-Fi.

---

## 8. Can an SME Operate MindZen MAMP Without Developer Intervention?

- **Day-to-Day Asset Operations (Admin, Asset Managers, Employees, Auditors):** **YES.** Once deployed and bootstrapped with the initial System Administrator, an SME can independently create its company, sites, locations, departments, categories, invite users, recover forgotten passwords, bulk-import hundreds of assets via CSV, manage assignments/handovers/returns/transfers, raise POs and GRNs, track maintenance/PM/warranties/alerts, run physical verification campaigns, resolve discrepancies, and enforce Maker-Checker disposal controls without developer intervention.
- **Initial Installation & Infrastructure Operations:** **Requires Basic IT/DevOps Setup (Not Developer Code Changes).** Deploying Docker Compose, configuring TLS/HTTPS (required for mobile camera APIs), configuring SMTP, running `alembic upgrade head`, and scheduling PostgreSQL backups require an IT administrator following `docs/operations/sme-onboarding-runbook.md` and `docs/operations/backup-and-dr-runbook.md`.
