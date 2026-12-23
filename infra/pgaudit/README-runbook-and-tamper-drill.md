# MindZen ALCM — `pgAudit` & Out-of-Band WORM Log Shipping Runbook (`IRA-CRIT-04`)

## Operational Verification Status

> **IMPORTANT — HONESTY DISCLOSURE:**
> - **Configuration & Policy Artifacts:** Delivered and review-ready in `infra/pgaudit/`.
> - **Live Operational Immutability Verification:** **NOT VERIFIED** in this repository checkout because no staging/production AWS account, S3 Object Lock bucket, KMS key, or RDS PostgreSQL 16 instance is accessible from the isolated development environment.
> - **Release Gate Requirement:** `IRA-CRIT-04` remains **OPEN (PARTIALLY CLOSED — CONFIG DELIVERED, LIVE DRILL PENDING)** until the Tamper-Evidence Drill below is executed and signed off in the target staging/production AWS environment.

---

## 1. Architecture & Statutory Basis

- **Statutory requirement:** Companies Act, 2013 Section 128(5) and Companies (Accounts) Rules, 2014 Rule 3(1) require an unalterable audit trail preserved for not less than **8 financial years** (2,922 days).
- **Threat addressed:** Even with PostgreSQL 16 append-only triggers on `audit_events` and `asset_depreciation_entries`, a compromised PostgreSQL superuser / DBA could run `ALTER TABLE ... DISABLE TRIGGER` or `DROP TRIGGER`. Out-of-band `pgAudit` shipping ensures any DDL, role change, or trigger disablement is captured and persisted to an immutable WORM store before a DBA can erase local logs.

## 2. Deployment Checklist (Staging / Production)

1. **Provision S3 WORM Bucket (separate Security/Audit AWS account recommended):**
   - Enable S3 Versioning and **S3 Object Lock (`COMPLIANCE` mode, default retention = `2922` days)** at bucket creation time.
   - Enable SSE-KMS with a dedicated CMK and restrict key deletion.
2. **Apply Least-Privilege IAM Policies (`iam-worm-policies.json`):**
   - Attach `shipper_role_policy` to the Fluent Bit shipper service account / EC2 instance profile.
   - Attach `dba_and_app_explicit_deny_policy` to all DBA, DevOps-DB, and FastAPI application roles.
   - Attach `auditor_readonly_policy` to the Statutory Auditor / Internal Audit role.
3. **Configure PostgreSQL 16 (`postgresql-pgaudit.conf`):**
   - Apply parameters to PG16 (or RDS Parameter Group), reboot if `shared_preload_libraries` changed, and execute `CREATE EXTENSION IF NOT EXISTS pgaudit;`.
   - Verify `SHOW pgaudit.log;` returns `ddl, role, write`.
4. **Deploy Out-of-Band Log Shipper (`fluent-bit-worm-shipper.conf`):**
   - Mount `/var/log/postgresql/audit` read-only into the Fluent Bit container/service.
   - Configure CloudWatch / Prometheus alerts on:
     - `fluentbit_output_errors_total > 0` for 2 minutes
     - `fluentbit_storage_chunks_fs > 100` (buffer backlog)
     - Absence of new S3 objects in `pgaudit/` for > 15 minutes during active DB traffic
     - Any `pgaudit` event matching `DISABLE TRIGGER`, `DROP TRIGGER`, `ALTER ROLE`, or `TRUNCATE` (immediate PagerDuty/Security SIEM alert).

## 3. Mandatory Tamper-Evidence Drill Procedure (Pre-Production Sign-Off)

Execute in **staging** (never against production financial data) and attach outputs to the Release Sign-Off Ticket:

1. **Trigger-tamper detection test:**
   - As staging DBA, run:
     ```sql
     BEGIN;
     ALTER TABLE asset_depreciation_entries DISABLE TRIGGER ALL;
     ROLLBACK;
     ```
   - Confirm within 60 seconds that a `.json.gz` object lands in `s3://<WORM_BUCKET>/pgaudit/...` containing the `AUDIT: SESSION,...,DDL,ALTER TABLE,TABLE,public.asset_depreciation_entries` record and that the Security SIEM alert fires.
2. **WORM immutability test:**
   - Attempt `aws s3api delete-object --bucket <WORM_BUCKET> --key <SHIPPED_KEY> --version-id <VERSION_ID>` using both the **Shipper Role** and **DBA Role**.
   - Expected result: `AccessDenied` (403) on both roles; `aws s3api get-object-retention` confirms `Mode: COMPLIANCE` with `RetainUntilDate` >= 8 years in the future.
3. **Auditor read verification:**
   - Using the **Auditor Read-Only Role**, download and decompress `<SHIPPED_KEY>`, verify JSON integrity, and confirm the `ALTER TABLE ... DISABLE TRIGGER` event is present with timestamp, user, and session ID.
