# MindZen ALCM — `pgAudit` & Out-of-Band WORM Log Shipping Runbook (`IRA-CRIT-04` / `RGR-P1-04`)

## Operational Verification Status

> **IMPORTANT — HONESTY DISCLOSURE:**
> - **Configuration & Policy Artifacts:** Delivered and hardened in `infra/pgaudit/` (covering both AWS RDS PG16 and Self-Managed PG16).
> - **Live Operational Immutability Verification:** **NOT VERIFIED** in this repository checkout because no staging/production AWS account, S3 Object Lock bucket, KMS key, or RDS PostgreSQL 16 instance is accessible from this isolated workspace.
> - **Release Gate Requirement:** `IRA-CRIT-04` remains **NOT VERIFIED / OPEN** until the Tamper-Evidence Drill in Section 4 is executed and signed off in the target staging/production AWS environment.

---

## 1. Architecture & Statutory Basis

- **Statutory requirement:** Companies Act, 2013 Section 128(5) and Companies (Accounts) Rules, 2014 Rule 3(1) require an unalterable audit trail preserved for not less than **8 financial years** (2,922 days).
- **Threats addressed:**
  1. Direct DDL trigger disablement (`ALTER TABLE ... DISABLE TRIGGER`, `DROP TRIGGER`).
  2. Session-level trigger bypass (`SET session_replication_role = 'replica'`) — captured via `pgaudit.log = 'ddl, role, write, misc_set'`.
  3. Role/privilege escalation (`ALTER ROLE`, `GRANT`) and local log erasure by a compromised DBA.

## 2. Deployment Architecture A — AWS RDS PostgreSQL 16 (Recommended for Production)

AWS RDS does not expose local filesystem log directories to sidecar tailers. Use managed out-of-band shipping:

1. **RDS DB Parameter Group (PG16):** Apply Section A of `postgresql-pgaudit.conf`:
   - `shared_preload_libraries = pgaudit` (static — requires instance reboot)
   - `pgaudit.log = ddl,role,write,misc_set`, `pgaudit.log_catalog = 0`, `pgaudit.log_parameter = 0`, `pgaudit.log_relation = 1`, `pgaudit.log_statement_once = 1`
   - Run `CREATE EXTENSION IF NOT EXISTS pgaudit;` in the application database.
2. **Enable RDS CloudWatch Logs Export:** Export `postgresql` logs to `/aws/rds/instance/<db-id>/postgresql`.
3. **Out-of-Band WORM Shipping:** Attach a CloudWatch Logs Subscription Filter (`""` — capture all PostgreSQL/pgAudit/connection/lock logs; do **not** restrict to `"AUDIT:"` which would drop connection/startup/load-failure records) forwarding to **Amazon Data Firehose** (`BufferingHints: IntervalInSeconds = 60, SizeInMBs = 5`, `Prefix: pgaudit/`, `ErrorOutputPrefix: pgaudit/errors/`, GZIP compression, SSE-KMS, CloudWatch error logging enabled) delivering to a dedicated Security/Audit-account **S3 Object Lock bucket (`COMPLIANCE` mode, 2,922 days)**.
4. **IAM & Bucket Policy Separation (`iam-worm-policies.json`):** Attach `firehose_delivery_role_policy` to the Amazon Data Firehose delivery role (least-privilege `s3:PutObject` without `s3:PutObjectRetention`, KMS conditioned on `kms:ViaService` + `kms:EncryptionContext`, `logs:PutLogEvents`, explicit delete/bypass deny), apply `s3_bucket_policy` (enforcing `aws:SecureTransport`, `aws:kms`, and principal allow-list), attach `dba_and_app_explicit_deny_policy` (denying S3 bucket access AND Firehose/CloudWatch/RDS parameter-group tampering) to all DBA/app roles, and attach `auditor_readonly_policy` to the Statutory Auditor role.

## 3. Deployment Architecture B — Self-Managed PG16 (EC2 / Container)

1. Apply Sections A & B of `postgresql-pgaudit.conf`.
2. Deploy the pinned Fluent Bit `3.1.10` sidecar using `docker-compose.pgaudit-shipper.yml` (mounts `/var/log/postgresql/audit` read-only with `fluent-bit-worm-shipper.conf` + `parsers.conf`, `upload_timeout 30s`, and attaches `shipper_role_policy`).
3. Configure `logrotate` on `/var/log/postgresql/audit/*.json` (`daily`, `rotate 7`, `compress`, `delaycompress`, `missingok`, `notifempty`) so shipped local logs do not exhaust disk space.

## 4. Mandatory SIEM Alerts & Tamper-Evidence Drill (Pre-Production Sign-Off)

### SIEM Alert Patterns (Immediate PagerDuty / Security Alert)
Alert immediately on any `pgAudit` record matching:
`DISABLE TRIGGER|DROP TRIGGER|ALTER ROLE|TRUNCATE|session_replication_role`

### Staging Tamper-Evidence Drill Procedure
Execute in **staging** and attach evidence to the Release Sign-Off Ticket:

1. **Trigger-tamper AND `session_replication_role` detection test:**
   ```sql
   BEGIN;
   ALTER TABLE asset_depreciation_entries DISABLE TRIGGER ALL;
   SET LOCAL session_replication_role = 'replica';
   ROLLBACK;
   ```
   - Confirm within **60 seconds** (Self-Managed) or **90 seconds** (RDS Firehose 60s buffer) that both `DDL` (`ALTER TABLE`) and `MISC_SET` (`SET LOCAL session_replication_role`) records appear in `s3://<WORM_BUCKET>/pgaudit/...` and trigger the SIEM alert.
2. **WORM immutability test:**
   - Attempt `aws s3api delete-object --bucket <WORM_BUCKET> --key <SHIPPED_KEY> --version-id <VERSION_ID>` using both the **Shipper Role** and **DBA Role**.
   - Expected: `AccessDenied` (403) on both; `aws s3api get-object-retention` confirms `Mode: COMPLIANCE` with `RetainUntilDate >= +2922 days`.
3. **Auditor read verification:**
   - Using the **Auditor Read-Only Role**, download and decompress `<SHIPPED_KEY>` and verify both tamper events are intact with timestamps and user identities.
