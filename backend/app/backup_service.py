from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import time
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import create_engine, text

from app.core.logging_config import redact_log_text

DANGEROUS_RESTORE_TARGETS: frozenset[str] = frozenset({
    'mindzen',
    'postgres',
    'template0',
    'template1',
})

DANGEROUS_CONTAINER_NAMES: frozenset[str] = frozenset({
    'mindzen-postgres',
})

BACKUP_FILENAME_PATTERN = re.compile(r'^mindzen_[a-zA-Z0-9_-]+_\d{8}T\d{6}Z_[a-f0-9]{8}\.dump$')

CRITICAL_APPLICATION_TABLES: tuple[str, ...] = (
    'alembic_version',
    'companies',
    'users',
    'roles',
    'permissions',
    'company_memberships',
    'assets',
    'asset_books',
    'audit_events',
    'accounting_periods',
    'depreciation_runs',
    'asset_depreciation_entries',
    'reference_sequences',
)


class BackupError(RuntimeError):
    """Raised when backup creation, integrity checking, or retention fails."""


class RestoreError(RuntimeError):
    """Raised when restore validation, execution, or verification fails."""


class RestoreTargetSafetyError(RestoreError):
    """Raised when a restore target is missing, unsafe, or points to a protected live database."""


@dataclass(frozen=True)
class BackupMetadata:
    state: str
    backup_filename: str
    timestamp_utc: str
    database_identifier: str
    backup_format: str
    file_size_bytes: int
    sha256: str
    tool_version: str
    completion_status: str
    storage_assurance: str = 'local_filesystem_not_immutable'


@dataclass(frozen=True)
class RestoreVerificationResult:
    state: str
    target_database: str
    alembic_revision: str | None
    table_count: int
    missing_critical_tables: list[str]
    index_count: int
    constraint_count: int
    trigger_count: int
    sequence_count: int
    sequence_values: dict[str, int | None]
    row_counts: dict[str, int]
    company_summary: dict[str, int]
    orm_query_ok: bool
    passed: bool
    failures: list[str]


def _sanitize_error(message: str) -> str:
    """Scrub credentials, PGPASSWORD, and DSN passwords before surfacing errors."""
    scrubbed = re.sub(r'(postgres(?:ql)?(?:\+\w+)?://[^:\s/]+:)([^@\s]+)(@)', r'\1[REDACTED]\3', message)
    return redact_log_text(scrubbed)


def _ensure_restrictive_permissions(path: Path, is_dir: bool = False) -> None:
    try:
        os.chmod(path, 0o700 if is_dir else 0o600)
    except OSError:
        # Windows ACLs do not map POSIX mode bits identically; best-effort on non-POSIX.
        pass


def compute_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(65536), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def metadata_path_for(backup_path: Path) -> Path:
    return backup_path.with_suffix('.metadata.json')


def _parse_pg_connection(database_url: str) -> dict[str, str]:
    normalized = database_url.replace('postgresql+psycopg://', 'postgresql://')
    parsed = urlparse(normalized)
    if parsed.scheme not in {'postgresql', 'postgres'} or not parsed.hostname or not parsed.path.lstrip('/'):
        raise BackupError('Invalid PostgreSQL connection URL.')
    return {
        'host': parsed.hostname,
        'port': str(parsed.port or 5432),
        'user': parsed.username or '',
        'password': parsed.password or '',
        'dbname': parsed.path.lstrip('/'),
    }


def _run_pg_command(
    args: list[str],
    *,
    pg_password: str | None = None,
    docker_container: str | None = None,
    timeout_seconds: int = 300,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    if docker_container:
        cmd = ['docker', 'exec']
        if pg_password:
            cmd.extend(['-e', f'PGPASSWORD={pg_password}'])
        cmd.append(docker_container)
        cmd.extend(args)
    else:
        if pg_password:
            env['PGPASSWORD'] = pg_password
        cmd = args

    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise BackupError(f'Required tool not found: {cmd[0]}') from exc
    except subprocess.TimeoutExpired as exc:
        raise BackupError(f'Database tool timed out after {timeout_seconds}s.') from exc


def validate_restore_target(
    *,
    target_database: str | None,
    target_container: str | None = None,
    allow_dangerous_target: bool = False,
) -> str:
    """Reject empty, default-live, or dangerous restore targets."""
    if not target_database or not target_database.strip():
        raise RestoreTargetSafetyError('Explicit target database name is required; restore never defaults to a live database.')
    db_name = target_database.strip()
    if not re.match(r'^[a-zA-Z0-9_]+$', db_name):
        raise RestoreTargetSafetyError(f"Invalid target database identifier '{db_name}'.")
    if target_container and target_container.strip().casefold() in DANGEROUS_CONTAINER_NAMES and not allow_dangerous_target:
        raise RestoreTargetSafetyError(
            f"Refusing to restore into protected live container '{target_container}'. "
            'Use an isolated disposable PostgreSQL container.'
        )
    if db_name.casefold() in DANGEROUS_RESTORE_TARGETS and not allow_dangerous_target:
        raise RestoreTargetSafetyError(
            f"Refusing to restore into protected database '{db_name}'. "
            'Restore into an isolated database first or explicitly override during an approved recovery window.'
        )
    return db_name


def check_free_disk_space(target_dir: Path, min_free_space_mb: int) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(target_dir)
    free_mb = usage.free / (1024 * 1024)
    if free_mb < min_free_space_mb:
        raise BackupError(
            f'Insufficient disk space in backup destination: {free_mb:.1f} MB free, '
            f'minimum required is {min_free_space_mb} MB.'
        )


def verify_backup_integrity(
    backup_path: Path,
    *,
    expected_sha256: str | None = None,
    docker_container: str | None = None,
) -> dict[str, Any]:
    """Verify backup file exists, is non-empty, matches SHA-256 metadata, and passes pg_restore --list."""
    if not backup_path.exists() or not backup_path.is_file():
        raise BackupError(f'Backup archive does not exist: {backup_path.name}')
    size = backup_path.stat().st_size
    if size <= 0:
        raise BackupError(f'Backup archive is empty (0 bytes): {backup_path.name}')

    actual_sha256 = compute_sha256(backup_path)
    meta_path = metadata_path_for(backup_path)
    recorded_sha256 = expected_sha256
    if recorded_sha256 is None and meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        recorded_sha256 = meta.get('sha256')

    if recorded_sha256 and actual_sha256.casefold() != recorded_sha256.casefold():
        raise BackupError(
            f'Backup SHA-256 checksum mismatch for {backup_path.name}: archive may be corrupted or modified.'
        )

    # Validate PostgreSQL custom-format archive TOC via pg_restore --list
    if docker_container:
        tmp_in_container = f'/tmp/verify_{secrets.token_hex(6)}.dump'
        cp_res = subprocess.run(
            ['docker', 'cp', str(backup_path), f'{docker_container}:{tmp_in_container}'],
            capture_output=True,
            text=True,
            check=False,
        )
        if cp_res.returncode != 0:
            raise BackupError(f'Failed to stage backup for integrity check: {_sanitize_error(cp_res.stderr)}')
        try:
            list_res = _run_pg_command(
                ['pg_restore', '--list', tmp_in_container],
                docker_container=docker_container,
            )
        finally:
            subprocess.run(
                ['docker', 'exec', docker_container, 'rm', '-f', tmp_in_container],
                capture_output=True,
                check=False,
            )
    else:
        list_res = _run_pg_command(['pg_restore', '--list', str(backup_path)])

    if list_res.returncode != 0:
        raise BackupError(f'Backup archive failed pg_restore --list check: {_sanitize_error(list_res.stderr)}')

    toc_lines = [line for line in list_res.stdout.splitlines() if line.strip() and not line.lstrip().startswith(';')]
    if not toc_lines:
        raise BackupError(f'Backup archive contains zero restorable objects: {backup_path.name}')

    return {
        'state': 'backup_integrity_checked',
        'backup_filename': backup_path.name,
        'file_size_bytes': size,
        'sha256': actual_sha256,
        'toc_object_count': len(toc_lines),
        'checksum_verified': bool(recorded_sha256),
    }


def create_backup(
    *,
    database_url: str,
    backup_dir: Path,
    min_free_space_mb: int = 256,
    docker_container: str | None = None,
) -> tuple[Path, BackupMetadata]:
    """Create a complete PostgreSQL custom-format (-Fc) logical backup and verify its integrity.

    Never reports success until the archive is atomically finalized, checksummed, and
    verified with pg_restore --list.
    """
    conn = _parse_pg_connection(database_url)
    check_free_disk_space(backup_dir, min_free_space_mb)
    _ensure_restrictive_permissions(backup_dir, is_dir=True)

    now_utc = datetime.now(timezone.utc)
    ts_compact = now_utc.strftime('%Y%m%dT%H%M%SZ')
    safe_db = re.sub(r'[^a-zA-Z0-9_-]', '_', conn['dbname'])
    filename = f'mindzen_{safe_db}_{ts_compact}_{secrets.token_hex(4)}.dump'
    final_path = backup_dir / filename
    tmp_path = backup_dir / f'.{filename}.tmp'

    if final_path.exists():
        raise BackupError(f'Refusing to overwrite existing backup: {filename}')

    # Capture tool version
    ver_res = _run_pg_command(['pg_dump', '--version'], docker_container=docker_container)
    tool_version = ver_res.stdout.strip() if ver_res.returncode == 0 else 'pg_dump (unknown version)'

    try:
        if docker_container:
            tmp_in_container = f'/tmp/{filename}'
            dump_res = _run_pg_command(
                [
                    'pg_dump',
                    '-U', conn['user'],
                    '-d', conn['dbname'],
                    '-Fc',
                    '--no-owner',
                    '--no-privileges',
                    '-f', tmp_in_container,
                ],
                pg_password=conn['password'],
                docker_container=docker_container,
            )
            if dump_res.returncode != 0:
                raise BackupError(f'pg_dump failed: {_sanitize_error(dump_res.stderr)}')
            try:
                cp_res = subprocess.run(
                    ['docker', 'cp', f'{docker_container}:{tmp_in_container}', str(tmp_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if cp_res.returncode != 0:
                    raise BackupError(f'Failed to copy backup out of container: {_sanitize_error(cp_res.stderr)}')
            finally:
                subprocess.run(
                    ['docker', 'exec', docker_container, 'rm', '-f', tmp_in_container],
                    capture_output=True,
                    check=False,
                )
        else:
            dump_res = _run_pg_command(
                [
                    'pg_dump',
                    '-h', conn['host'],
                    '-p', conn['port'],
                    '-U', conn['user'],
                    '-d', conn['dbname'],
                    '-Fc',
                    '--no-owner',
                    '--no-privileges',
                    '-f', str(tmp_path),
                ],
                pg_password=conn['password'],
            )
            if dump_res.returncode != 0:
                raise BackupError(f'pg_dump failed: {_sanitize_error(dump_res.stderr)}')

        if not tmp_path.exists() or tmp_path.stat().st_size <= 0:
            raise BackupError('pg_dump produced an empty or missing backup file.')

        _ensure_restrictive_permissions(tmp_path, is_dir=False)
        tmp_path.replace(final_path)
        _ensure_restrictive_permissions(final_path, is_dir=False)

        # Integrity check BEFORE reporting success
        integrity = verify_backup_integrity(final_path, docker_container=docker_container)

        metadata = BackupMetadata(
            state='backup_integrity_checked',
            backup_filename=filename,
            timestamp_utc=now_utc.isoformat(),
            database_identifier=conn['dbname'],
            backup_format='postgresql_custom_fc',
            file_size_bytes=integrity['file_size_bytes'],
            sha256=integrity['sha256'],
            tool_version=tool_version,
            completion_status='success',
        )
        meta_path = metadata_path_for(final_path)
        meta_path.write_text(json.dumps(asdict(metadata), indent=2) + '\n', encoding='utf-8')
        _ensure_restrictive_permissions(meta_path, is_dir=False)
        return final_path, metadata
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def restore_backup(
    *,
    backup_path: Path,
    target_database_url: str,
    docker_container: str | None = None,
    allow_dangerous_target: bool = False,
) -> dict[str, Any]:
    """Restore a verified backup archive into an explicitly specified isolated PostgreSQL target."""
    conn = _parse_pg_connection(target_database_url)
    target_db = validate_restore_target(
        target_database=conn['dbname'],
        target_container=docker_container,
        allow_dangerous_target=allow_dangerous_target,
    )

    # Always verify checksum and archive readability before touching target DB
    integrity = verify_backup_integrity(backup_path, docker_container=docker_container)

    if docker_container:
        tmp_in_container = f'/tmp/restore_{secrets.token_hex(6)}.dump'
        cp_res = subprocess.run(
            ['docker', 'cp', str(backup_path), f'{docker_container}:{tmp_in_container}'],
            capture_output=True,
            text=True,
            check=False,
        )
        if cp_res.returncode != 0:
            raise RestoreError(f'Failed to copy backup into target container: {_sanitize_error(cp_res.stderr)}')
        try:
            res = _run_pg_command(
                [
                    'pg_restore',
                    '--no-owner',
                    '--no-privileges',
                    '--exit-on-error',
                    '-U', conn['user'],
                    '-d', target_db,
                    tmp_in_container,
                ],
                pg_password=conn['password'],
                docker_container=docker_container,
            )
        finally:
            subprocess.run(
                ['docker', 'exec', docker_container, 'rm', '-f', tmp_in_container],
                capture_output=True,
                check=False,
            )
    else:
        res = _run_pg_command(
            [
                'pg_restore',
                '--no-owner',
                '--no-privileges',
                '--exit-on-error',
                '-h', conn['host'],
                '-p', conn['port'],
                '-U', conn['user'],
                '-d', target_db,
                str(backup_path),
            ],
            pg_password=conn['password'],
        )

    if res.returncode != 0:
        raise RestoreError(f'pg_restore failed: {_sanitize_error(res.stderr)}')

    return {
        'state': 'backup_restored',
        'target_database': target_db,
        'backup_filename': backup_path.name,
        'sha256': integrity['sha256'],
    }


def capture_database_fingerprint(database_url: str) -> dict[str, Any]:
    """Capture non-sensitive structural and row-count fingerprint of a PostgreSQL database."""
    engine = create_engine(database_url)
    try:
        with engine.connect() as conn:
            tables = sorted(
                row[0]
                for row in conn.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                ).all()
            )
            alembic_rev = None
            if 'alembic_version' in tables:
                alembic_rev = conn.execute(text('SELECT version_num FROM alembic_version LIMIT 1')).scalar()

            index_count = conn.execute(
                text("SELECT count(*) FROM pg_indexes WHERE schemaname = 'public'")
            ).scalar() or 0
            constraint_count = conn.execute(
                text(
                    "SELECT count(*) FROM pg_constraint c "
                    "JOIN pg_namespace n ON n.oid = c.connamespace "
                    "WHERE n.nspname = 'public'"
                )
            ).scalar() or 0
            trigger_count = conn.execute(
                text(
                    "SELECT count(*) FROM pg_trigger t "
                    "JOIN pg_class cl ON cl.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = cl.relnamespace "
                    "WHERE n.nspname = 'public' AND NOT t.tgisinternal"
                )
            ).scalar() or 0

            seq_rows = conn.execute(
                text("SELECT sequencename, last_value FROM pg_sequences WHERE schemaname = 'public' ORDER BY sequencename")
            ).all()
            sequence_values = {str(name): (int(val) if val is not None else None) for name, val in seq_rows}

            row_counts: dict[str, int] = {}
            for tbl in CRITICAL_APPLICATION_TABLES:
                if tbl in tables:
                    row_counts[tbl] = int(conn.execute(text(f'SELECT count(*) FROM "{tbl}"')).scalar() or 0)

            company_summary = {'total': 0, 'active': 0, 'inactive': 0}
            if 'companies' in tables:
                total = int(conn.execute(text('SELECT count(*) FROM companies')).scalar() or 0)
                active = int(conn.execute(text('SELECT count(*) FROM companies WHERE is_active = true')).scalar() or 0)
                company_summary = {'total': total, 'active': active, 'inactive': total - active}

            return {
                'alembic_revision': alembic_rev,
                'tables': tables,
                'table_count': len(tables),
                'index_count': int(index_count),
                'constraint_count': int(constraint_count),
                'trigger_count': int(trigger_count),
                'sequence_count': len(sequence_values),
                'sequence_values': sequence_values,
                'row_counts': row_counts,
                'company_summary': company_summary,
            }
    finally:
        engine.dispose()


def verify_restored_database(
    target_database_url: str,
    *,
    expected_fingerprint: dict[str, Any] | None = None,
    expected_alembic_revision: str | None = None,
) -> RestoreVerificationResult:
    """Verify schema, constraints, triggers, sequences, migrations, tenant data, and ORM queryability."""
    conn_info = _parse_pg_connection(target_database_url)
    fp = capture_database_fingerprint(target_database_url)
    failures: list[str] = []

    missing_tables = [t for t in CRITICAL_APPLICATION_TABLES if t not in fp['tables']]
    if missing_tables:
        failures.append(f'Missing critical tables: {", ".join(missing_tables)}')

    if not fp['alembic_revision']:
        failures.append('alembic_version revision is missing.')
    elif expected_alembic_revision and fp['alembic_revision'] != expected_alembic_revision:
        failures.append(
            f"Alembic revision mismatch: expected {expected_alembic_revision}, got {fp['alembic_revision']}"
        )

    if fp['index_count'] <= 0:
        failures.append('No indexes found in restored database.')
    if fp['constraint_count'] <= 0:
        failures.append('No constraints found in restored database.')

    if expected_fingerprint:
        if expected_fingerprint.get('alembic_revision') and fp['alembic_revision'] != expected_fingerprint['alembic_revision']:
            failures.append(
                f"Alembic revision mismatch vs source: expected {expected_fingerprint['alembic_revision']}, got {fp['alembic_revision']}"
            )
        if fp['table_count'] != expected_fingerprint.get('table_count'):
            failures.append(
                f"Table count mismatch: expected {expected_fingerprint.get('table_count')}, got {fp['table_count']}"
            )
        if fp['trigger_count'] != expected_fingerprint.get('trigger_count'):
            failures.append(
                f"Trigger count mismatch: expected {expected_fingerprint.get('trigger_count')}, got {fp['trigger_count']}"
            )
        if fp['company_summary'] != expected_fingerprint.get('company_summary'):
            failures.append(
                f"Tenant/company summary mismatch: expected {expected_fingerprint.get('company_summary')}, got {fp['company_summary']}"
            )
        for tbl, expected_cnt in (expected_fingerprint.get('row_counts') or {}).items():
            actual_cnt = fp['row_counts'].get(tbl)
            if actual_cnt != expected_cnt:
                failures.append(f'Row count mismatch on {tbl}: expected {expected_cnt}, got {actual_cnt}')
        for seq_name, expected_val in (expected_fingerprint.get('sequence_values') or {}).items():
            actual_val = fp['sequence_values'].get(seq_name)
            if actual_val != expected_val:
                failures.append(f'Sequence {seq_name} mismatch: expected {expected_val}, got {actual_val}')

    # Verify application ORM/database layer can query restored DB
    orm_query_ok = False
    engine = create_engine(target_database_url)
    try:
        from sqlalchemy.orm import Session
        from app.models import Company

        with Session(engine) as session:
            _ = session.query(Company.id).limit(1).all()
            orm_query_ok = True
    except Exception as exc:
        failures.append(f'Application ORM query failed on restored DB: {_sanitize_error(str(exc))}')
    finally:
        engine.dispose()

    passed = len(failures) == 0
    return RestoreVerificationResult(
        state='restore_verification_passed' if passed else 'restore_verification_failed',
        target_database=conn_info['dbname'],
        alembic_revision=fp['alembic_revision'],
        table_count=fp['table_count'],
        missing_critical_tables=missing_tables,
        index_count=fp['index_count'],
        constraint_count=fp['constraint_count'],
        trigger_count=fp['trigger_count'],
        sequence_count=fp['sequence_count'],
        sequence_values=fp['sequence_values'],
        row_counts=fp['row_counts'],
        company_summary=fp['company_summary'],
        orm_query_ok=orm_query_ok,
        passed=passed,
        failures=failures,
    )


def apply_retention_policy(
    backup_dir: Path,
    *,
    retention_count: int = 14,
    retention_days: int = 30,
    max_storage_mb: int = 2048,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely prune expired MindZen backup archives while always preserving at least 1 newest backup."""
    if retention_count < 1:
        raise BackupError('retention_count must be at least 1.')
    if not backup_dir.exists():
        return {'kept': [], 'deleted': [], 'dry_run': dry_run}

    resolved_root = backup_dir.resolve()
    candidates: list[Path] = []
    for entry in backup_dir.iterdir():
        if entry.is_symlink() or not entry.is_file():
            continue
        if entry.resolve().parent != resolved_root:
            continue
        if BACKUP_FILENAME_PATTERN.match(entry.name):
            candidates.append(entry)

    # Sort newest first by modification time, then filename
    candidates.sort(key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    max_bytes = max_storage_mb * 1024 * 1024

    kept: list[Path] = []
    to_delete: list[Path] = []
    running_bytes = 0

    for idx, archive in enumerate(candidates):
        size = archive.stat().st_size
        mtime = datetime.fromtimestamp(archive.stat().st_mtime, tz=timezone.utc)
        # Always preserve the single newest backup to prevent total backup loss
        if idx == 0:
            kept.append(archive)
            running_bytes += size
            continue
        over_count = len(kept) >= retention_count
        over_age = mtime < cutoff
        over_storage = (running_bytes + size) > max_bytes
        if over_count or over_age or over_storage:
            to_delete.append(archive)
        else:
            kept.append(archive)
            running_bytes += size

    deleted_names: list[str] = []
    for archive in to_delete:
        deleted_names.append(archive.name)
        if not dry_run:
            archive.unlink(missing_ok=True)
            metadata_path_for(archive).unlink(missing_ok=True)

    return {
        'kept': [p.name for p in kept],
        'deleted': deleted_names,
        'dry_run': dry_run,
    }


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


def run_disposable_restore_verification(
    *,
    backup_path: Path,
    expected_fingerprint: dict[str, Any] | None = None,
    expected_alembic_revision: str | None = None,
    postgres_image: str = 'postgres:16-alpine',
) -> RestoreVerificationResult:
    """Start a disposable isolated PostgreSQL container, restore the backup, verify integrity, and always clean up."""
    container_name = f'mindzen-dr-verify-{secrets.token_hex(4)}'
    host_port = _find_free_port()
    db_name = f'mindzen_dr_verify_{secrets.token_hex(3)}'
    db_user = 'dr_verify_user'
    db_password = secrets.token_urlsafe(18)

    run_cmd = [
        'docker', 'run', '-d',
        '--name', container_name,
        '-p', f'127.0.0.1:{host_port}:5432',
        '-e', f'POSTGRES_DB={db_name}',
        '-e', f'POSTGRES_USER={db_user}',
        '-e', f'POSTGRES_PASSWORD={db_password}',
        postgres_image,
    ]
    start_res = subprocess.run(run_cmd, capture_output=True, text=True, check=False)
    if start_res.returncode != 0:
        raise RestoreError(f'Failed to start disposable PostgreSQL container: {_sanitize_error(start_res.stderr)}')

    try:
        ready = False
        for _ in range(30):
            chk = subprocess.run(
                ['docker', 'exec', container_name, 'pg_isready', '-U', db_user, '-d', db_name],
                capture_output=True,
                text=True,
                check=False,
            )
            if chk.returncode == 0:
                ready = True
                break
            time.sleep(1)
        if not ready:
            raise RestoreError('Disposable PostgreSQL container did not become ready in time.')

        target_url = f'postgresql+psycopg://{db_user}:{db_password}@127.0.0.1:{host_port}/{db_name}'
        restore_backup(
            backup_path=backup_path,
            target_database_url=target_url,
            docker_container=container_name,
        )
        return verify_restored_database(
            target_url,
            expected_fingerprint=expected_fingerprint,
            expected_alembic_revision=expected_alembic_revision,
        )
    finally:
        subprocess.run(['docker', 'rm', '-f', container_name], capture_output=True, check=False)
