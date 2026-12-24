from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import time
from unittest.mock import MagicMock, patch
from uuid import uuid4

from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, text

from app.backup_service import (
    BackupError,
    RestoreError,
    RestoreTargetSafetyError,
    apply_retention_policy,
    capture_database_fingerprint,
    compute_sha256,
    create_backup,
    metadata_path_for,
    restore_backup,
    run_disposable_restore_verification,
    validate_restore_target,
    verify_backup_integrity,
)
from app.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1. Configuration & Target Safety Unit Tests
# ---------------------------------------------------------------------------

def test_backup_configuration_defaults_and_validation():
    default_cfg = Settings(_env_file=None)
    assert default_cfg.backup_enabled is False
    assert default_cfg.backup_dir == 'backups'
    assert default_cfg.backup_retention_count == 14
    assert default_cfg.backup_retention_days == 30
    assert default_cfg.backup_max_storage_mb == 2048
    assert default_cfg.backup_min_free_space_mb == 256

    valid_cron = Settings(_env_file=None, BACKUP_SCHEDULE_CRON='0 2 * * *')
    assert valid_cron.backup_schedule_cron == '0 2 * * *'

    with pytest.raises(ValidationError, match='BACKUP_RETENTION_COUNT'):
        Settings(_env_file=None, BACKUP_RETENTION_COUNT=0)
    with pytest.raises(ValidationError, match='BACKUP_RETENTION_DAYS'):
        Settings(_env_file=None, BACKUP_RETENTION_DAYS=0)
    with pytest.raises(ValidationError, match='BACKUP_MAX_STORAGE_MB'):
        Settings(_env_file=None, BACKUP_MAX_STORAGE_MB=16)
    with pytest.raises(ValidationError, match='BACKUP_MIN_FREE_SPACE_MB'):
        Settings(_env_file=None, BACKUP_MIN_FREE_SPACE_MB=8)
    with pytest.raises(ValidationError, match='BACKUP_SCHEDULE_CRON'):
        Settings(_env_file=None, BACKUP_SCHEDULE_CRON='invalid cron')
    with pytest.raises(ValidationError, match='BACKUP_DIR'):
        Settings(_env_file=None, BACKUP_DIR='   ')


@pytest.mark.parametrize('bad_target', ['', '   ', 'mindzen', 'MINDZEN', 'postgres', 'template0', 'template1', 'bad;drop'])
def test_restore_target_safety_rejects_dangerous_or_invalid_targets(bad_target: str):
    with pytest.raises(RestoreTargetSafetyError):
        validate_restore_target(target_database=bad_target)


def test_restore_target_safety_rejects_live_container_and_accepts_isolated_target():
    with pytest.raises(RestoreTargetSafetyError, match='mindzen-postgres'):
        validate_restore_target(target_database='isolated_db', target_container='mindzen-postgres')

    assert validate_restore_target(
        target_database='mindzen_dr_verify_01',
        target_container='mindzen-dr-verify-1234',
    ) == 'mindzen_dr_verify_01'


# ---------------------------------------------------------------------------
# 2. Failure Handling, Checksum, Disk Space & Retention Unit Tests
# ---------------------------------------------------------------------------

def test_backup_rejects_insufficient_disk_space(tmp_path: Path):
    fake_usage = shutil._ntuple_diskusage(total=100 * 1024 * 1024, used=90 * 1024 * 1024, free=10 * 1024 * 1024)
    with patch('app.backup_service.shutil.disk_usage', return_value=fake_usage):
        with pytest.raises(BackupError, match='Insufficient disk space'):
            create_backup(
                database_url='postgresql+psycopg://u:SecretPass99@127.0.0.1:5432/test_db',
                backup_dir=tmp_path / 'backups',
                min_free_space_mb=64,
            )


def test_backup_failure_scrubs_secrets_and_cleans_partial_files(tmp_path: Path):
    backup_dir = tmp_path / 'backups'
    ver_ok = MagicMock(returncode=0, stdout='pg_dump (PostgreSQL) 16.4', stderr='')
    dump_fail = MagicMock(
        returncode=1,
        stdout='',
        stderr='pg_dump: error: connection failed for postgresql://user:TopSecretPass!@db:5432/app',
    )
    with patch('app.backup_service._run_pg_command', side_effect=[ver_ok, dump_fail]):
        with pytest.raises(BackupError) as exc_info:
            create_backup(
                database_url='postgresql+psycopg://user:TopSecretPass!@127.0.0.1:5432/app',
                backup_dir=backup_dir,
                min_free_space_mb=1,
            )
    assert 'TopSecretPass!' not in str(exc_info.value)
    assert '[REDACTED]' in str(exc_info.value)
    assert list(backup_dir.glob('*')) == []


def test_corrupt_backup_checksum_mismatch_rejected(tmp_path: Path):
    archive = tmp_path / 'mindzen_test_20261224T120000Z_deadbeef.dump'
    archive.write_bytes(b'original-binary-payload')
    meta_path = metadata_path_for(archive)
    meta_path.write_text(json.dumps({'sha256': compute_sha256(archive)}), encoding='utf-8')

    # Tamper with archive bytes
    archive.write_bytes(b'corrupted-binary-payload')
    with pytest.raises(BackupError, match='SHA-256 checksum mismatch'):
        verify_backup_integrity(archive)


def test_retention_policy_prunes_safely_and_preserves_newest(tmp_path: Path):
    names = [
        'mindzen_app_20261201T010000Z_00000001.dump',
        'mindzen_app_20261210T010000Z_00000002.dump',
        'mindzen_app_20261220T010000Z_00000003.dump',
    ]
    base_ts = time.time() - 3600
    for idx, name in enumerate(names):
        f = tmp_path / name
        f.write_bytes(b'x' * 1024)
        metadata_path_for(f).write_text('{}', encoding='utf-8')
        os.utime(f, (base_ts + idx * 100, base_ts + idx * 100))

    # Unrelated file must NEVER be touched
    unrelated = tmp_path / 'keep_me.txt'
    unrelated.write_text('do not delete', encoding='utf-8')

    # Dry run does not delete
    dry = apply_retention_policy(tmp_path, retention_count=2, retention_days=365, dry_run=True)
    assert len(dry['kept']) == 2
    assert dry['deleted'] == [names[0]]
    assert (tmp_path / names[0]).exists()

    # Actual run deletes only expired archive + metadata
    applied = apply_retention_policy(tmp_path, retention_count=2, retention_days=365, dry_run=False)
    assert applied['deleted'] == [names[0]]
    assert not (tmp_path / names[0]).exists()
    assert not metadata_path_for(tmp_path / names[0]).exists()
    assert (tmp_path / names[1]).exists()
    assert (tmp_path / names[2]).exists()
    assert unrelated.exists()


def test_backup_compose_overlay_hardening_and_no_docker_socket():
    overlay = (REPO_ROOT / 'docker-compose.backup.yml').read_text(encoding='utf-8')
    assert 'profiles:' in overlay
    assert '- backup' in overlay
    assert 'postgres:16-alpine' in overlay
    assert 'no-new-privileges:true' in overlay
    assert 'cap_drop:' in overlay
    assert 'read_only: true' in overlay
    assert 'docker.sock' not in overlay
    assert 'ports:' not in overlay
    assert '${BACKUP_DB_USER:?' in overlay
    assert '${BACKUP_DB_PASSWORD:?' in overlay


# ---------------------------------------------------------------------------
# 3. Full Disposable PostgreSQL 16 Backup -> Restore -> DR Verification E2E
# ---------------------------------------------------------------------------

def _docker_available() -> bool:
    try:
        res = subprocess.run(['docker', 'info'], capture_output=True, timeout=5, check=False)
        return res.returncode == 0
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(not _docker_available(), reason='Docker daemon required for disposable PG16 DR test')
def test_disposable_pg16_backup_restore_and_dr_verification_e2e(tmp_path: Path):
    src_container = f'mindzen-dr-src-{secrets.token_hex(4)}'
    src_port = _free_port()
    src_db = 'mindzen_dr_source'
    src_user = 'dr_src_user'
    src_pass = secrets.token_urlsafe(18)

    start = subprocess.run(
        [
            'docker', 'run', '-d',
            '--name', src_container,
            '-p', f'127.0.0.1:{src_port}:5432',
            '-e', f'POSTGRES_DB={src_db}',
            '-e', f'POSTGRES_USER={src_user}',
            '-e', f'POSTGRES_PASSWORD={src_pass}',
            'postgres:16-alpine',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert start.returncode == 0

    try:
        for _ in range(30):
            chk = subprocess.run(
                ['docker', 'exec', src_container, 'pg_isready', '-U', src_user, '-d', src_db],
                capture_output=True,
                check=False,
            )
            if chk.returncode == 0:
                break
            time.sleep(1)

        src_url = f'postgresql+psycopg://{src_user}:{src_pass}@127.0.0.1:{src_port}/{src_db}'

        # 1. Run real Alembic migrations to head on disposable source DB (isolated subprocess)
        mig_env = os.environ.copy()
        mig_env['DATABASE_URL'] = src_url
        mig_env['PYTHONPATH'] = str(BACKEND_ROOT)
        mig_res = subprocess.run(
            [sys.executable, '-m', 'alembic', 'upgrade', 'head'],
            cwd=str(BACKEND_ROOT),
            env=mig_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert mig_res.returncode == 0, f'Alembic upgrade failed: {mig_res.stderr}'

        # 2. Seed deterministic multi-tenant dataset (active + inactive company + custom sequence)
        from sqlalchemy.orm import Session
        from app.models import Company

        engine = create_engine(src_url)
        try:
            with Session(engine) as session:
                session.add_all([
                    Company(reference_number='CMP-DR-0001', code='DR-ACT', name='DR Active Corp', is_active=True),
                    Company(reference_number='CMP-DR-0002', code='DR-INACT', name='DR Inactive Corp', is_active=False),
                ])
                session.commit()
            with engine.begin() as conn:
                conn.execute(text('CREATE SEQUENCE IF NOT EXISTS dr_verify_test_seq START 1'))
                conn.execute(text("SELECT setval('dr_verify_test_seq', 42, true)"))
        finally:
            engine.dispose()

        src_fp = capture_database_fingerprint(src_url)
        assert src_fp['company_summary'] == {'total': 2, 'active': 1, 'inactive': 1}
        assert src_fp['sequence_values'].get('dr_verify_test_seq') == 42
        assert src_fp['alembic_revision'] is not None

        # 3. Create + integrity-check backup from disposable source
        backup_dir = tmp_path / 'backups'
        backup_path, metadata = create_backup(
            database_url=src_url,
            backup_dir=backup_dir,
            min_free_space_mb=32,
            docker_container=src_container,
        )
        assert metadata.state == 'backup_integrity_checked'
        assert metadata.completion_status == 'success'
        assert metadata.file_size_bytes > 0
        meta_raw = metadata_path_for(backup_path).read_text(encoding='utf-8')
        assert src_pass not in meta_raw

        # 4. Verify corrupt backup is rejected before restore
        corrupt_copy = tmp_path / 'mindzen_dr_corrupt_20261224T120000Z_11111111.dump'
        corrupt_copy.write_bytes(b'NOT-A-VALID-PGDUMP')
        with pytest.raises((BackupError, RestoreError)):
            run_disposable_restore_verification(backup_path=corrupt_copy)

        # 5. Full automated disposable PostgreSQL 16 restore verification + cleanup
        result = run_disposable_restore_verification(
            backup_path=backup_path,
            expected_fingerprint=src_fp,
            expected_alembic_revision=src_fp['alembic_revision'],
        )
        assert result.passed is True, f'DR verification failed: {result.failures}'
        assert result.state == 'restore_verification_passed'
        assert result.alembic_revision == src_fp['alembic_revision']
        assert result.missing_critical_tables == []
        assert result.company_summary == {'total': 2, 'active': 1, 'inactive': 1}
        assert result.sequence_values.get('dr_verify_test_seq') == 42
        assert result.orm_query_ok is True
    finally:
        subprocess.run(['docker', 'rm', '-f', src_container], capture_output=True, check=False)

    # Confirm zero leaked disposable DR containers
    leaked = subprocess.check_output(
        ['docker', 'ps', '-a', '--filter', 'name=mindzen-dr-', '--format', '{{.Names}}'],
        text=True,
    ).strip()
    assert leaked == ''
