# MindZen ALCM — SME Onboarding & Operator Runbook

**Audience:** SME System Operators & Company Administrators (non-developer friendly)  
**Target Profile:** Base OSS (`docker compose up -d`) or Enhanced OSS (`docker compose -f docker-compose.yml -f docker-compose.enhanced.yml up -d`)

---

## 1. Ordered SME Onboarding Checklist

Complete these steps in order. Items marked **Required** must be finished before daily asset operations.

| Step | Task | Requirement | Completion Evidence | Common Failure Scenario |
|---|---|---|---|---|
| 1 | **Deploy Docker Stack & Apply Migrations** (`docker compose exec backend alembic upgrade head`) | **Required** | `GET /api/v1/health/ready` returns `{"status":"ready","database":{"available":true}}` | Weak `POSTGRES_PASSWORD` or `COOKIE_SECURE=false` in `APP_ENV=production` rejected at startup. |
| 2 | **Bootstrap Initial System Administrator** (`docker compose exec backend python -m app.cli.bootstrap_admin`) | **Required** | Admin signs in at `/login` and `/api/v1/auth/me` loads. | Password shorter than 12 characters rejected; re-running after admin exists safely refuses duplicates. |
| 3 | **Create Company** (Admin → Company Setup) | **Required** | Company appears in company selector with active status & currency. | Duplicate company code rejected. |
| 4 | **Configure Sites & Locations** (Sites → Locations) | **Required** | At least 1 active Site and 1 Location created. | Creating a Location before its parent Site fails. |
| 5 | **Configure Departments & Cost Centers** | **Required** (Departments) / **Optional** (Cost Centers) | Active Departments available in asset & user forms. | Leaving Department blank when importing rows referencing department codes. |
| 6 | **Configure Asset Categories & Numbering Rules** | **Required** | Categories (e.g., `LAP`, `MON`, `SRV`) and numbering prefixes active. | Bulk import fails if spreadsheet `category_code` does not match an active category. |
| 7 | **Configure Asset Books & Accounting Periods** (Finance Workspace) | **Optional** (Required only if using Depreciation) | Primary book active and open fiscal periods created. | Attempting to run depreciation without an open accounting period returns `409`. |
| 8 | **Invite Users & Assign Roles** (Users & Access) | **Required** | Invited users accept tokens at `/invite` and can sign in. | Sharing an expired (>3 days) or revoked token; reissue a new invitation from Users & Access. |
| 9 | **Bulk Import Existing Assets** (Assets → Import CSV/XLSX) | **Required** | Preview shows `0 invalid rows`, Confirm succeeds, assets visible in Registry. | Wrong date/cost formatting or duplicate serial numbers; fix flagged rows and re-preview. |
| 10 | **Print QR / CODE128 Labels & Run Verification Spot-Check** | **Recommended** | Labels printed from Registry; 5 sample assets scanned in a test campaign. | Unprinted labels or camera permission blocked on mobile browser (use manual/USB fallback). |
| 11 | **Verify Backup & Disposable Restore** (Stage 3B/3C CLI) | **Required before Go-Live** | `python -m app.cli.backup_dr verify-restore <dump>` returns `restore_verification_passed`. | Missing `backups/` directory or attempting to restore onto `mindzen` (blocked by safety guard). |

---

## 2. Password Reset & Account Recovery

- **Self-Service (when SMTP is configured):** Users click **Forgot your password?** on `/login` (`/forgot-password`), receive a single-use 1-hour reset link/token, and complete recovery at `/reset-password`. All prior active sessions are immediately revoked.
- **Admin-Initiated Out-of-Band Recovery (when SMTP is not configured):** A System Administrator issues a single-use 1-hour token via `POST /api/v1/security/users/{user_id}/password-reset` and shares it securely out of band; the user enters it at `/reset-password`.

---

## 3. SMTP Email Configuration & Validation

Configure these environment variables in `.env` (never commit secrets):

```env
NOTIFICATION_EMAIL_ENABLED=true
NOTIFICATION_EMAIL_MODE=smtp
SMTP_HOST=smtp.your-provider.example
SMTP_PORT=587
SMTP_USE_TLS=true
SMTP_USERNAME=alerts@your-company.example
SMTP_PASSWORD=<secret-from-vault>
EMAIL_FROM=alerts@your-company.example
```

- **Supported flows:** User invitations (out-of-band token or email), password reset emails (`/api/v1/auth/password-reset/request`), preventive maintenance reminders, and warranty expiry reminders.
- **Safe validation:** Run `EmailDeliveryService.validate_smtp_configuration()` (returns safe boolean & issue list without ever printing `SMTP_PASSWORD`).
- **Operational note:** Local unit tests verify SMTP wire delivery against a local RFC-5321 stub server, **not** an external third-party SMTP relay. Before pilot go-live, send one real test reset email through the customer's authorized SMTP relay and verify SPF/DKIM/DMARC delivery.

---

## 4. Mobile Physical Verification Guide

1. Open MindZen ALCM in Chrome or Safari on a mobile phone/tablet over **HTTPS** (browsers require HTTPS for camera access).
2. Navigate to **Verification** → open an `in_progress` campaign → tap **Scan QR / Barcode**.
3. Point the rear camera at the MindZen QR or CODE128 label:
   - **Green banner:** Asset verified immediately.
   - **Amber banner:** Duplicate scan (already verified — no duplicate write).
   - **Red banner:** Unknown/unexpected label or transient network error.
4. If camera permission is denied or the browser lacks `BarcodeDetector`, use the built-in **Asset tag** input (works seamlessly with Bluetooth/USB barcode scanners or quick manual entry).
