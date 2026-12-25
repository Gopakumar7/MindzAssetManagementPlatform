# MindZen MAMP — Stage 4A Implementation Report: Pilot Blockers & Mobile Support

**Branch:** `feat/phase-1a-1-review`  
**Starting Baseline:** `ace3ad0d36470a1ba7210228697559f92de12267`  
**Scope:** Strictly P0 pilot blockers (A1–A4), mobile browser physical verification support (Scope B), and SMTP operational validation (Scope C). Zero out-of-scope features added.

---

## 1. P0 Pilot Blockers Resolved

### A1 — Controlled Password Reset & Account Recovery
- **Data Model & Migration:** Added `password_reset_tokens` (`20270103_s4a_pilot_blockers`) storing only SHA-256 `token_hash`, 1-hour expiry, single-use `used_at`, and `revoked_at`.
- **Backend Endpoints:**
  - `POST /api/v1/auth/password-reset/request`: Origin-checked, throttled, non-enumerating (identical `200` for existing and nonexistent emails), dispatches single-use token via `EmailDeliveryService.send_transactional_email`, handles SMTP errors safely without HTTP `500`, and audits without logging tokens.
  - `POST /api/v1/auth/password-reset/confirm`: Consumes single-use token under `SELECT ... FOR UPDATE`, hashes new password with Argon2id (12–128 chars), revokes all active `AuthSession` rows for the user, and audits completion.
  - `POST /api/v1/security/users/{user_id}/password-reset`: Admin-initiated out-of-band single-use recovery token (`system.users.manage`) for SMEs operating without SMTP.
- **Angular Screens:** Added `/forgot-password` (`ForgotPasswordComponent`), `/reset-password` (`ResetPasswordComponent`), and `Forgot your password?` link on `/login`.

### A2 — Physical Verification `old_notes` Defect Fix
- **Root Cause:** `backend/app/api/v1/routes/verification.py:1447` assigned `old_status = asset.status` instead of `old_notes = asset.notes` before calling `record_history(db, asset, 'updated', 'notes', old_notes, new_notes)` when resolving `'missing'` discrepancies.
- **Fix & Regression:** Replaced with `old_notes = asset.notes`, verified sibling branches (`location_mismatch`, `condition_mismatch`, `custodian_mismatch`) have no undefined references, and added a regression test reproducing the exact path.

### A3 — Durable PostgreSQL-Backed Bulk Import Staging
- **Root Cause:** `asset_import_service.py` previously stored staged preview batches in an in-memory `_STAGING_STORE` dictionary, losing state across restarts or multi-worker Uvicorn processes.
- **Fix:** Added PostgreSQL table `staged_asset_imports` (`token`, `company_id`, `actor_id`, `status`, `row_count`, `payload_json`, `expires_at`) with atomic `SELECT ... FOR UPDATE` claim, company & actor isolation (`403`), replay rejection (`400` after `completed`), and automatic expiry cleanup (`cleanup_expired_staged_imports`). Zero Redis or extra infrastructure dependencies introduced.

### A4 — Guided SME Onboarding & Operator Runbook
- Created [docs/operations/sme-onboarding-runbook.md](file:///C:/Users/krgop/Documents/Projects/MindzALCM-m1a1-review/docs/operations/sme-onboarding-runbook.md) detailing the ordered 11-step setup checklist (Required vs Optional, completion evidence, common failure scenarios), password recovery, SMTP validation, and mobile verification instructions.

---

## 2. Scope B — Mobile Browser Verification Support

- Created standalone `MobileVerificationScannerComponent` (`frontend/src/app/components/registry/mobile-scanner/mobile-scanner.component.ts`) integrated into active `in_progress` verification campaigns in `RegistryComponent`.
- Supports browser-native rear camera QR/CODE128 scanning (`getUserMedia` + `BarcodeDetector`), parsing both MindZen QR lookup URLs (`/?lookup=<asset_number>`) and raw CODE128 tags, with graceful fallback to manual/USB-scanner input when camera permission is denied or unsupported.
- Provides explicit feedback for successful scans, duplicate scans, invalid/unexpected labels, and network errors, plus mobile-first `<= 640px` touch ergonomics (`min-height: 44px`, stacked campaign actions, 2-column KPI grid) in `frontend/src/styles.scss` without modifying desktop layouts.

---

## 3. Scope C — SMTP Operational Validation & Boundaries

- Added `EmailDeliveryService.validate_smtp_configuration()` and `EmailDeliveryService.send_transactional_email()` in `backend/app/notification_service.py` (never logs passwords or reset tokens).
- Verified actual `smtplib.SMTP` wire-protocol delivery (`EHLO`, `MAIL FROM`, `RCPT TO`, `DATA`, `250 OK`) against a local RFC-5321 TCP stub in `test_stage4a_pilot_blockers.py`.
- **Honest Limitation:** No external customer SMTP relay is configured in this development environment; live production SMTP delivery (TLS, auth, SPF/DKIM) must be validated once against the pilot customer's authorized SMTP server prior to go-live.
