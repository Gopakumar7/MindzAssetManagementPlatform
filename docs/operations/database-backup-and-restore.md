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
