# MindZen MAMP — SME User Acceptance Test Plan (Stage 4B)

**Document Type:** Operational User Acceptance Test (UAT) Catalogue  
**Target Baseline:** `feat/phase-1a-1-review` @ `faec42af4c000340f3c0df76024563a2dcd81aa6` (Stage 4A)  
**Test Environment:** Isolated disposable PostgreSQL 16 + FastAPI backend + Angular 22 production build served via Nginx + Playwright Chromium (Desktop `1440x900` & Mobile emulation `390x844`).  
**Safety Boundary:** Zero connection to live `mindzen-postgres`; strictly fictional SME tenant data.

---

## 1. Simulated SME Profile (Fictional Tenant)

- **Primary Tenant:** Apex Precision Works Pvt Ltd (`APEX-SME`)
- **Cross-Tenant Isolation Control:** Beta Isolation Corp (`BETA-ISO`)
- **Sites / Locations (3):** `HQ-BLR` (Bengaluru HQ / Floor 2), `PLANT-PUN` (Pune Plant / Shopfloor A), `WH-HYD` (Hyderabad Warehouse / Bay 1)
- **Departments (3):** `ENG` (Engineering), `OPS` (Operations), `FIN` (Finance)
- **Personas (8):**
  - 1 SME Administrator (`admin@apex-sme.invalid`)
  - 2 Asset Managers (`mgr1@apex-sme.invalid`, `mgr2@apex-sme.invalid`)
  - 5 Employees (`emp1..emp5@apex-sme.invalid`)
- **Asset Scale:** **1,000 representative assets** across 6 realistic categories (`LAPTOP`, `DESKTOP`, `PRINTER`, `NETWORK`, `FURNITURE`, `OFFICE`): 900 seeded + 100 imported live via CSV upload during UAT.

---

## 2. Complete SME Test Case Catalogue (SME-001 through SME-062)

### A. Company Setup and Onboarding

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-001** | SME Admin | Fresh migrated DB | Bootstrap `admin@apex-sme.invalid` via `bootstrap_admin` / controlled init; sign in at `/login`. | Admin authenticates and `/api/v1/auth/me` loads cleanly. |
| **SME-002** | SME Admin | Logged in | Create company `APEX-SME` (`Apex Precision Works Pvt Ltd`, INR, FY start April) via UI/API and view Company screen. | Company saved and displayed accurately. |
| **SME-003** | SME Admin | Company exists | Create 3 sites (`HQ-BLR`, `PLANT-PUN`, `WH-HYD`), 3 locations, 3 departments (`ENG`, `OPS`, `FIN`), and 6 asset categories. | Master data saved and selectable in downstream forms. |
| **SME-004** | SME Admin | Categories & book exist | Configure numbering rules and accounting periods (`2026-04`, `2026-05`) on primary book. | Valid rules & open periods saved; generated references follow rules. |
| **SME-005** | SME Operator | Fresh environment | Follow `docs/operations/sme-onboarding-runbook.md` steps 1–11 end-to-end without DB edits. | Non-developer operator completes required setup. |
| **SME-006** | SME Admin | Logged in | Attempt creating a Location without a Site or an Asset without mandatory category. | Validation rejects incomplete setup with clear error. |

### B. Authentication and User Management

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-007** | SME Admin | `APEX-SME` active | Invite `mgr1@apex-sme.invalid` (`asset_manager`), `mgr2@apex-sme.invalid`, and 5 employees (`read_only_user` / `it_support`). | One-time invitation tokens issued cleanly. |
| **SME-008** | Asset Manager | Invitation issued | Open `/invite?token=...` in browser, set 12+ char password, submit, and sign in at `/login`. | Account activated; user lands on authorized workspace. |
| **SME-009** | Asset Manager | Active account | Submit `/forgot-password` for both existing (`mgr1@apex-sme.invalid`) and non-existent (`ghost@apex-sme.invalid`) emails. | Identical non-enumerating confirmation message shown. |
| **SME-010** | Asset Manager | Reset token issued | Open `/reset-password?token=...`, set new password, submit; test old vs new password at `/login`. | New password succeeds; old password returns `401`; prior sessions revoked. |
| **SME-011** | Asset Manager | Reset token consumed | Attempt reusing consumed or expired reset token at `/reset-password`. | Rejected (`400`) with clear error banner. |
| **SME-012** | Employee (Read-Only) | Logged in | Attempt creating company or managing roles via API/UI. | Access denied (`403`). |
| **SME-013** | Asset Manager | Logged in | Click Sign Out (`/api/v1/auth/logout`), then replay previous session cookie on `/api/v1/auth/me`. | Session invalidated (`401`). |

### C. Asset Registration and Import

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-014** | Asset Manager | Master data ready | Create a laptop asset manually in UI (`Dell Latitude 7450`, `SN-MAN-0001`). | Asset saved with valid auto-generated asset number. |
| **SME-015** | Asset Manager | Logged in | Submit asset creation with missing mandatory category. | Validation prevents invalid creation (`422`/UI guard). |
| **SME-016** | Asset Manager | `SN-MAN-0001` exists | Create another asset with duplicate serial `SN-MAN-0001`. | Duplicate handled/rejected with clear error. |
| **SME-017** | Asset Manager | 900 assets exist | Upload valid **100-asset CSV** via bulk import preview → confirm. | Preview shows 100 valid / 0 invalid; confirm imports 100 assets (total = 1,000). |
| **SME-018** | Asset Manager | Logged in | Upload CSV containing invalid category & malformed cost/date rows. | Preview flags exact invalid row numbers & errors; no token issued. |
| **SME-019** | Asset Manager | Preview token issued | **Restart FastAPI backend process** between preview and confirm, then confirm import. | Staged import survives restart via PostgreSQL `staged_asset_imports` and succeeds. |
| **SME-020** | Asset Manager | Import confirmed | Re-submit same `preview_token` to confirm endpoint. | Duplicate confirmation rejected (`400`). |
| **SME-021** | Cross-Tenant User | `APEX-SME` token exists | Attempt confirming `APEX-SME` preview token against `BETA-ISO`. | Access denied (`403`/`404`). |
| **SME-022** | Asset Manager | 1,000 assets imported | Search and inspect imported assets in Registry UI. | Imported asset fields accurately displayed and searchable. |

### D. Asset Lifecycle and Ownership

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-023** | Asset Manager | `in_stock` laptop | Assign laptop to `emp1@apex-sme.invalid` via Assignment workflow. | Assignment active; asset status `in_use`; history recorded. |
| **SME-024** | Asset Manager | Active assignment | Return assigned laptop with return condition `'good'`. | Assignment closed; asset returns to `in_stock`. |
| **SME-025** | Asset Manager | Asset at `HQ-BLR` | Execute inter-site transfer `HQ-BLR` → `PLANT-PUN` (create → approve → dispatch → receive). | Asset site/location updated; transfer & asset history accurate. |
| **SME-026** | Asset Manager | Asset in `ENG` | Transfer/reassign asset department `ENG` → `OPS`. | Department and history updated accurately. |
| **SME-027** | Asset Manager | Lifecycle events exist | Open Asset History panel in Registry UI. | Monotonic lifecycle events visible in order. |
| **SME-028** | Asset Manager | Completed transfer | Attempt invalid lifecycle transition (e.g. re-dispatch completed transfer or assign disposed asset). | Rejected (`400`/`409`) with clear message. |
| **SME-029** | Maker + Checker | Active financial asset | Request disposal as `mgr1` (Maker); verify self-approval blocked; approve as `mgr2` (Checker). | Two-step disposal completes cleanly with Maker-Checker SoD enforced. |

### E. Procurement and Asset Acquisition

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-030** | Asset Manager | Supplier exists | Create Purchase Order for 2 Laptops (`unit_cost = 60000`). | Valid PO created in `draft`/submitted status. |
| **SME-031** | Asset Manager | Approved PO | Receive 2 Laptops via Goods Receipt (GRN). | Received quantities updated; 2 assets generated. |
| **SME-032** | Asset Manager | PO & GRN created | Verify PO (`PO-...`) and GRN (`GRN-...`) reference numbers. | Follow company numbering sequences. |
| **SME-033** | Asset Manager | PO qty = 2 | Attempt receiving quantity 5 (exceeding ordered qty). | Business validation rejects over-receipt (`400`/`422`). |
| **SME-034** | Asset Manager | GRN completed | Search GRN-created assets in Registry UI. | Assets searchable and linked to `goods_receipt_line_id`. |

### F. Maintenance Management

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-035** | Asset Manager | Active asset | Create corrective maintenance request (`Battery replacement`, `high`). | Work order recorded with `open` status. |
| **SME-036** | Asset Manager | Open request | Transition status `open` → `in_progress` with diagnosis. | Valid transition persisted. |
| **SME-037** | Asset Manager | `in_progress` request | Complete maintenance with resolution notes & cost (`4500`). | Status `completed`; cost and history retained. |
| **SME-038** | Asset Manager | Active asset | Create Preventive Maintenance plan (`Quarterly Laptop Servicing`, `90` days) and associate asset. | Plan active and schedules generated. |
| **SME-039** | Asset Manager | Overdue PM schedule | Run alert evaluation and inspect Alerts view. | Overdue maintenance alert visible for configured schedule. |
| **SME-040** | Asset Manager | Completed maintenance | Open asset detail → History / Maintenance tab. | Maintenance history linked accurately to asset. |

### G. Physical Verification and Mobile Usage

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-041** | Asset Manager | Assets exist | Create & start physical verification campaign (`Q4 Physical Audit`). | Campaign starts with locked expected assets snapshot. |
| **SME-042** | Asset Manager (Mobile `390x844`) | `in_progress` campaign | Open **Scan QR / Barcode** modal; submit MindZen QR URL `https://host/?lookup=<asset_number>`. | Correct asset identified and green verified feedback shown. |
| **SME-043** | Asset Manager (Mobile `390x844`) | `in_progress` campaign | Submit raw CODE128 label `<asset_number>`. | Correct asset identified and verified. |
| **SME-044** | Asset Manager (Mobile `390x844`) | Asset already verified | Re-scan same asset number. | Amber duplicate feedback shown; zero duplicate POST. |
| **SME-045** | Asset Manager (Mobile `390x844`) | `in_progress` campaign | Scan unknown/invalid label `INVALID-TAG-999`. | Red invalid label error presented clearly. |
| **SME-046** | Asset Manager (Mobile `390x844`) | Camera permission denied / unavailable | Open scanner without camera grant. | Graceful notice shown; manual/USB tag input works seamlessly. |
| **SME-047** | Asset Manager (Mobile `390x844`) | Intercept observation POST → `503` | Scan valid expected asset during simulated network failure. | Red network error shown; asset remains unverified (no false positive). |
| **SME-048** | Asset Manager | Observations recorded | Transition campaign `in_progress` → `under_review` → `completed`. | Campaign metrics & discrepancies accurate. |
| **SME-049** | Asset Manager | Open `missing` discrepancy | Resolve missing-asset discrepancy using `resolution_action = update_master`. | HTTP `200`, asset notes & history updated (Stage 4A `old_notes` fix verified). |
| **SME-050** | Asset Manager (Mobile `320px`–`640px`) | Verification view open | Check horizontal overflow (`scrollWidth <= clientWidth + 1`) and `Open Campaign →` CTA visibility/touch target height (`>= 44px`) at `320px`, `375px`, `390px`, `430px`, and `640px`. | Zero horizontal overflow and accessible `>= 44px` primary CTA across all 5 mobile widths. |

### H. Reports, Search, and Asset Visibility

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-051** | Asset Manager | 1,000 assets | Search by exact `asset_number` in Registry UI. | Exact matching asset returned. |
| **SME-052** | Asset Manager | 1,000 assets | Search by `serial_number` in Registry UI. | Exact matching asset returned. |
| **SME-053** | Asset Manager | 1,000 assets | Filter by site (`HQ-BLR`), department (`ENG`), and status (`in_stock`). | Filtered list matches underlying records. |
| **SME-054** | Asset Manager | Data populated | Open Dashboard & Asset Register / Maintenance / Verification reports. | Report totals match underlying database counts. |
| **SME-055** | Finance / Admin | Financial assets + book | Open Finance Workspace, select explicit book, review NBV & dry-run depreciation. | Book values consistent with accounting model. |
| **SME-056** | Asset Manager | Report loaded in Reports UI | Click **Export CSV** on the Asset Register report (browser-side CSV generation via `exportReportCsv()` / `serializeCsvCell()`; backend `/reports/*` endpoints intentionally serve JSON). | Browser downloads valid UTF-8 BOM RFC-4180 `.csv` with CWE-1236 formula protection and all filtered rows. |

### I. Security, Tenant Isolation, and Audit

| ID | Role | Preconditions | Test Steps & Data | Expected Result |
|---|---|---|---|---|
| **SME-057** | `APEX-SME` Manager | `BETA-ISO` asset exists | Request `BETA-ISO` asset via direct URL/API. | Access denied (`404` non-disclosure). |
| **SME-058** | Employee (Read-Only) | Logged in | Attempt `PATCH` on asset via direct API. | Denied (`403`). |
| **SME-059** | `BETA-ISO` User | `APEX-SME` staged import exists | Attempt confirming `APEX-SME` staging token. | Denied (`403`/`404`). |
| **SME-060** | SME Admin | Lifecycle actions executed | Query `/api/v1/security/audit` for `APEX-SME`. | Login, reset, import, assignment, transfer, disposal, and verification events present. |
| **SME-061** | SME Admin | Audit & backend logs | Scan audit `changes` JSON and backend stdout logs for passwords, reset tokens, and session cookies. | Zero plaintext secrets or tokens present. |
| **SME-062** | Asset Manager | Active staged import | Send 2 concurrent `confirm` requests for the same `preview_token`. | Exactly 1 succeeds; second rejected (`400`/`409`); zero duplicate assets created. |
