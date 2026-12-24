# MindZen ALCM — PostgreSQL Database Backup & Restore Procedure

**Document Type:** Operational Runbook  
**Target Engine:** PostgreSQL 16 (`postgres:16-alpine`)  
**Scope:** Logical custom-format backups (`pg_dump -Fc`), SHA-256 verification, isolated restore testing, and recovery procedures.

---

## 1. Prerequisites

- Docker CLI access to the host running `mindzen-postgres` (or `pg_dump` / `pg_restore` matching PostgreSQL 16).
- Dedicated local backup directory (`backups/`, excluded from Git via `.gitignore`).
- Sufficient disk space for the backup archive plus temporary restore space.
- Read-only database credentials configured via environment variables (never hardcode passwords in scripts, shell history, or documentation).

---

## 2. Backup Procedure (Read-Only Against Active Database)

Always use PostgreSQL custom format (`-Fc`) written inside the container and copied out via `docker cp` (avoid Windows PowerShell stdout redirection `>`, which corrupts binary `.dump` archives).

```powershell
# 1. Generate timestamped filename
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$fname = "mindzen_pre_pilot_backup_$ts.dump"
$hostPath = "backups\$fname"

# 2. Run read-only pg_dump inside the active PostgreSQL container
docker exec mindzen-postgres pg_dump `
  -U "$env:POSTGRES_USER" `
  -d "$env:POSTGRES_DB" `
  -Fc --no-owner --no-privileges `
  -f "/tmp/$fname"

# 3. Copy archive outside the container and remove temporary container file
docker cp "mindzen-postgres:/tmp/$fname" $hostPath
docker exec mindzen-postgres rm -f "/tmp/$fname"
```

> **Note**: `pg_dump` runs in a single repeatable-read snapshot transaction and does not modify data or block normal application reads/writes.

---

## 3. Backup Verification

1. Confirm `pg_dump` exited with code `0`.
2. Confirm non-zero file size (`(Get-Item $hostPath).Length -gt 0`).
3. Inspect archive table-of-contents using `pg_restore --list`:

```powershell
docker exec mindzen-postgres-restore-verify pg_restore --list /tmp/restore.dump | Measure-Object -Line
```

---

## 4. Checksum Validation

Generate and record the SHA-256 checksum immediately after backup creation, and re-verify before any restore:

```powershell
# On Windows host
(Get-FileHash -Path $hostPath -Algorithm SHA256).Hash

# Inside Linux / Alpine container before restore
docker exec <target-container> sha256sum /tmp/restore.dump
```

The hex digests must match identically before proceeding with `pg_restore`.

---

## 5. Isolated Restore Procedure

Never restore directly onto an active database volume. Always restore into an isolated network, volume, and container first:

```powershell
# 1. Create isolated network, volume, and PostgreSQL 16 container
docker network create mindzen-restore-verify-net
docker volume create mindzen_restore_verify_vol
docker run -d --name mindzen-postgres-restore-verify `
  --network mindzen-restore-verify-net `
  -v mindzen_restore_verify_vol:/var/lib/postgresql/data `
  -e POSTGRES_DB=mindzen_restore_verify `
  -e POSTGRES_USER="$env:RESTORE_DB_USER" `
  -e POSTGRES_PASSWORD="$env:RESTORE_DB_PASSWORD" `
  postgres:16-alpine

# 2. Wait for PostgreSQL readiness and verify target database identity
docker exec mindzen-postgres-restore-verify pg_isready -U "$env:RESTORE_DB_USER" -d mindzen_restore_verify
docker exec mindzen-postgres-restore-verify psql -U "$env:RESTORE_DB_USER" -d mindzen_restore_verify `
  -c "SELECT current_database(), current_user;"
# Confirm output shows current_database = mindzen_restore_verify (NEVER 'mindzen') before restoring

# 3. Copy dump, verify SHA-256, and restore (do NOT run Alembic migrations)
docker cp "backups\<backup_file>.dump" mindzen-postgres-restore-verify:/tmp/restore.dump
docker exec mindzen-postgres-restore-verify sha256sum /tmp/restore.dump
docker exec mindzen-postgres-restore-verify pg_restore `
  --no-owner --no-privileges --exit-on-error `
  -U "$env:RESTORE_DB_USER" `
  -d mindzen_restore_verify `
  /tmp/restore.dump
```

---

## 6. Restore Verification

1. Confirm `pg_restore` exits with code `0` (`--exit-on-error`).
2. Compare `alembic_version.version_num`, table count, foreign-key constraint count, index count, trigger count, sequence count, and domain table row counts (`companies`, `users`, `assets`, `asset_assignments`, `maintenance_requests`, `audit_events`, `reference_sequences`, etc.) between source and restored databases.
3. Start an isolated backend container on `mindzen-restore-verify-net` pointing solely to `mindzen-postgres-restore-verify` and verify `/api/v1/health` (`200 ok`) and `/api/v1/health/ready` (`200 ready`, `database.available: true`).

---

## 7. Production / Pilot Recovery Procedure

In the event of a failed migration or data incident requiring rollback:

1. **Quiesce traffic**: Stop `mindzen-backend` so no concurrent writes occur during recovery.
2. **Capture forensic snapshot**: Take a safety dump of the current state before replacing it.
3. **Verify backup checksum**: Confirm SHA-256 of the pre-change `.dump` file matches the recorded manifest.
4. **Verify target database identity & restore into a clean database**:
   - Explicitly verify the target database before executing any destructive command or restore:
     ```sql
     SELECT current_database(), current_user;
     ```
   - > **WARNING**: NEVER execute `DROP SCHEMA public CASCADE;` or `pg_restore` against the active `mindzen` database outside an approved recovery window, and NEVER before stopping `mindzen-backend`, capturing a forensic snapshot, and verifying the pre-change backup SHA-256 checksum.
   - Prefer restoring into a newly created clean database and swapping cleanly. Only if in-place schema recreation (`DROP SCHEMA public CASCADE; CREATE SCHEMA public;`) is explicitly approved for the verified target database, execute it immediately before `pg_restore --no-owner --no-privileges --exit-on-error`, then verify row counts and `alembic_version`.
5. **Restart backend & verify**: Start `mindzen-backend`, verify `/api/v1/health/ready`, and execute read-only smoke checks before resuming user traffic.

---

## 8. Common Failure Scenarios

- **PowerShell binary redirection corruption**: Redirecting `pg_dump -Fc > file.dump` in Windows PowerShell encodes output as UTF-16/CRLF and corrupts the archive. Always use `-f /tmp/<file>` + `docker cp`.
- **Major version mismatch**: Restoring a PostgreSQL 16 dump with an older `pg_restore` binary can fail on newer DDL syntax. Match `postgres:16-alpine` for both dump and restore.
- **Role/ownership errors**: Omitting `--no-owner --no-privileges` fails when restoring under a different username.
- **Non-empty target database**: Running `pg_restore` into a database that already has tables triggers duplicate object errors unless targeting a clean database.

---

## 9. Troubleshooting

- **`pg_restore: error: did not find magic string in file header`**: Archive is truncated or corrupted (check SHA-256 and confirm `-f` + `docker cp` was used).
- **Append-only trigger errors during restore**: PostgreSQL custom format restores table data before creating triggers, so append-only triggers on `audit_events` and `reference_sequence_audits` restore cleanly without blocking data load.
- **Connection refused on isolated backend**: Confirm both containers share the same isolated Docker network and `pg_isready` succeeded before starting Uvicorn.

---

## 10. Security Considerations

- **Restrictive permissions:** Backup directories use `0700` and backup archives/metadata use `0600` (POSIX `umask 077`). Never store backups in world-readable paths or commit `backups/` to Git.
- **Credential safety:** Database passwords are passed via environment variables (`PGPASSWORD`), never embedded in CLI flags, metadata JSON, or logs. Error output is scrubbed of DSN passwords and secrets.
- **Restore target safety:** Restore is strictly an administrative CLI operation (no HTTP restore endpoint exists). `restore_backup()` and `python -m app.cli.backup_dr restore` require an explicit target database URL and refuse protected targets (`mindzen`, `postgres`, `template0`, `template1`, `mindzen-postgres`) unless explicitly overridden during an approved recovery window.
- **Least-privilege backup account:** Provision a read-only PostgreSQL role (`pg_read_all_data` or explicit `SELECT` on `public` tables and sequences) for `BACKUP_DB_USER` when running `docker-compose.backup.yml`.
- **Local storage limitation (NOT WORM):** Local filesystem backups are **not** immutable or tamper-proof. Local backups do **not** protect against ransomware, host disk loss, privileged host compromise, or malicious administrators. Copy verified backups off-server to encrypted, access-separated storage for disaster resilience.

---

## 11. Automated Backup, Restore & DR Verification CLI (Stage 3B)

MindZen ALCM provides a PostgreSQL-native administrative CLI (`backend/app/cli/backup_dr.py`) and an optional Docker Compose overlay (`docker-compose.backup.yml`).

### 11.1 Four Distinct Verification States

Operators must never equate a completed dump with proven recoverability:

| State | Meaning |
|---|---|
| `backup_created` | `pg_dump -Fc` finished writing to a temporary file and atomically renamed it to a timestamped archive (never overwriting existing files). |
| `backup_integrity_checked` | Archive is non-empty, SHA-256 checksum is recorded in `.metadata.json`, and `pg_restore --list` confirms a valid table of contents. |
| `backup_restored` | Verified archive was restored with `pg_restore --no-owner --no-privileges --exit-on-error` into an explicitly named isolated target database. |
| `restore_verification_passed` | Restored database passed structural checks (`alembic_version`, tables, indexes, constraints, triggers, sequences), tenant/company preservation checks (including inactive companies), row-count checks, and an application ORM query. |

### 11.2 Configuration Variables

| Variable | Default | Validation |
|---|---|---|
| `BACKUP_ENABLED` | `false` | Boolean |
| `BACKUP_DIR` | `backups` | Non-empty directory path |
| `BACKUP_RETENTION_COUNT` | `14` | Integer `1–365` |
| `BACKUP_RETENTION_DAYS` | `30` | Integer `1–3650` |
| `BACKUP_MAX_STORAGE_MB` | `2048` | Integer `>= 64` |
| `BACKUP_MIN_FREE_SPACE_MB` | `256` | Integer `>= 32` |
| `BACKUP_SCHEDULE_CRON` | *(unset)* | Standard 5-field cron expression if set |

### 11.3 Running Automated Backups & Disposable Restore Verification

```bash
# Optional Docker Compose backup container (independent of Base/Enhanced runtime, no Docker socket)
docker compose -f docker-compose.yml -f docker-compose.backup.yml --profile backup run --rm backup

# CLI: Create + integrity-check a backup
python -m app.cli.backup_dr backup --backup-dir backups

# CLI: Verify archive SHA-256 and pg_restore --list TOC
python -m app.cli.backup_dr verify-integrity backups/<archive>.dump

# CLI: Full automated disposable PostgreSQL 16 restore verification (starts, restores, verifies, tears down)
python -m app.cli.backup_dr verify-restore backups/<archive>.dump

# CLI: Safe retention pruning (supports --dry-run; always preserves at least 1 newest archive)
python -m app.cli.backup_dr retention --backup-dir backups --dry-run
```

### 11.4 Proposed Recovery Objectives (Configurable Targets — Not Measured Guarantees)

| Objective | Proposed SME Target | Notes |
|---|---|---|
| **RPO (Recovery Point Objective)** | **24 hours** (daily scheduled logical backup) | Configurable via external scheduler/cron frequency; logical `pg_dump` alone does not provide continuous WAL PITR. |
| **RTO (Recovery Time Objective)** | **1–4 hours** (manual operator cutover) | Depends on database size, operator response time, and storage throughput; not a benchmarked SLA guarantee. |

---

## 12. Encrypted Off-site Backup Replication & Remote Recovery (Stage 3C)

Off-site replication is **optional** and disabled by default (`BACKUP_REMOTE_ENABLED=false`). Base and Enhanced profiles operate normally without any remote storage provider.

### 12.1 Six Distinct Operational States

Never equate an upload with proven remote recoverability:

| # | State | Meaning |
|---|---|---|
| 1 | `backup_created` | Local `pg_dump -Fc` archive written atomically to a timestamped filename. |
| 2 | `backup_integrity_checked` | Local archive passed non-zero size, SHA-256, and `pg_restore --list` TOC verification. |
| 3 | `backup_encrypted` | Archive encrypted client-side with AES-256-GCM (fresh 96-bit CSPRNG nonce + authenticated AAD). |
| 4 | `backup_uploaded` | Encrypted object uploaded to a unique remote key without overwriting existing objects. |
| 5 | `remote_integrity_verified` | Remote object existence, size, and metadata confirmed, then **downloaded into an isolated temp workspace, decrypted, SHA-256 verified, and `pg_restore --list` verified**. |
| 6 | `remote_restore_verified` | Downloaded and decrypted remote backup restored into a **clean disposable PostgreSQL 16 instance** and passed all Stage 3B schema, migration, constraint, trigger, sequence, tenant (active + inactive), and ORM query checks. |

### 12.2 Supported Remote Storage Architecture

- Provider-neutral `RemoteBackupStore` interface with an S3-compatible implementation (`S3CompatibleBackupStore`, AWS SigV4 over `httpx`).
- Compatible with self-hosted **MinIO** (free OSS) and other S3-compatible object stores.
- Unique object keys (`<BACKUP_REMOTE_PREFIX>/<archive>.dump.enc`); overwrites are rejected (`RemoteObjectExistsError`).

### 12.3 Client-Side Encryption & Key Management

- **Algorithm:** AES-256-GCM via PyCA `cryptography` (`AESGCM`) with a fresh 96-bit CSPRNG nonce (`os.urandom(12)`) per backup and authenticated AAD binding envelope version, algorithm, archive filename, and plaintext SHA-256.
- **Key Storage Rules:**
  - Generate a 256-bit key: `python -c "import secrets, base64; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`.
  - Supply `BACKUP_ENCRYPTION_KEY` via secret manager or protected `.env` (never committed to Git, never stored beside backups, never written to metadata or logs).
- **Key Rotation:** Assign a non-sensitive `--key-id` label when uploading with a new key, retain prior keys in your secret manager until all backups encrypted under the old key age out, and test decryption of old archives before retiring an old key.
- **Key-Loss Implication:** **Loss of `BACKUP_ENCRYPTION_KEY` renders all encrypted off-site backups permanently unrecoverable.** Store recovery copies in a separate, access-controlled vault (e.g., offline HSM/vault or split-custody secret manager).
- **Provider Encryption-at-Rest:** Client-side encryption protects payload confidentiality before upload; do not claim server-side provider encryption-at-rest unless independently configured and verified on the storage provider.

### 12.4 Off-site Commands & Optional Compose Overlay

```bash
# Encrypt, upload, download-back, decrypt, and verify remote integrity
python -m app.cli.backup_dr offsite-upload backups/<archive>.dump

# Download, decrypt, restore into a clean disposable PG16 instance, and verify
python -m app.cli.backup_dr offsite-verify-restore mindzen-backups/<archive>.dump.enc

# Download and decrypt to an explicit local path for controlled DR recovery
python -m app.cli.backup_dr offsite-download mindzen-backups/<archive>.dump.enc --output /tmp/recovered.dump

# Evaluate remote retention safely (deletion is disabled by default)
python -m app.cli.backup_dr offsite-retention --dry-run

# Optional Docker Compose off-site overlay (opt-in profile, no Docker socket, no ports)
docker compose -f docker-compose.yml -f docker-compose.offsite-backup.yml \
  --profile offsite-backup run --rm offsite-backup \
  python -m app.cli.backup_dr offsite-upload /backups/<archive>.dump
```

### 12.5 Versioning vs. Retention vs. Object Lock vs. Immutability

These controls are **not interchangeable**:

- **Versioning:** Keeps previous object versions on overwrite/delete, but a privileged credential with `DeleteObjectVersion` can still permanently erase versions.
- **Retention (Lifecycle / App Pruning):** Automated expiration rules that *delete* old objects after a count/age threshold; provides storage hygiene, not tamper-proofing. Remote deletion in MindZen is **disabled by default** (`BACKUP_REMOTE_DELETE_ENABLED=false`), separate from local retention, and always preserves at least the newest remote backup.
- **Object Lock:** Storage-engine feature (supported on MinIO with Object Lock enabled at bucket creation, or AWS S3 Object Lock) that prevents object version deletion until a retention date.
- **Immutability (WORM):** Verified enforcement (e.g., Object Lock in `COMPLIANCE` mode) where even privileged operators cannot shorten retention or delete objects. **MindZen does not claim immutable off-site backups unless Object Lock / WORM is independently configured and verified on the target bucket.**

### 12.6 Known Limitations

- Off-site logical replication is **not** equivalent to continuous WAL Point-in-Time Recovery (PITR).
- Actual remote download, decryption, and restore times (RTO) depend on archive size and WAN bandwidth and must be measured operationally.

- Store `.dump` files in `backups/` (gitignored) with restricted host filesystem permissions; never commit backups to Git.
- Never embed database passwords in runbooks, commit messages, logs, or screenshots. Pass credentials strictly via environment variables or `.env` files excluded from version control.
- Encrypt backups at rest when copying to off-host or cloud storage.

---

## 11. Operational Precautions

- Never run `alembic upgrade` immediately after a verification restore; verify the exact restored revision first.
- Clean up only explicitly named disposable verification resources (`mindzen-postgres-restore-verify`, `mindzen-backend-restore-verify`, `mindzen_restore_verify_vol`, `mindzen-restore-verify-net`)—never prune or touch `mindzassetmanagementplatform_postgres_data`.
- Retain at least the latest verified pre-migration backup before any schema upgrade.

---

## 12. Expected Recovery Time (Measured Baseline)

Based on the 28 November 2026 verification on PostgreSQL 16.15 (`311,933 bytes` / `304.6 KiB`, 59 tables, 148 FKs, 267 indexes, 10 triggers):
- **Backup (`pg_dump -Fc`)**: `~0.77 seconds` (`771 ms`)
- **Isolated Restore (`pg_restore --exit-on-error`)**: `~3.36 seconds` (`3,364 ms`)
- **Total End-to-End Recovery Window (including container boot, checksum, restore, and backend readiness check)**: **< 2 minutes** at current data volume (scales linearly with database size).
