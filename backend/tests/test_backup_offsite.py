from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
from unittest.mock import MagicMock

import httpx
from pydantic import ValidationError
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.backup_offsite import (
    BackupEncryptionError,
    RemoteAuthError,
    RemoteBackupStore,
    RemoteNetworkError,
    RemoteNotFoundError,
    RemoteObjectExistsError,
    RemoteObjectInfo,
    S3CompatibleBackupStore,
    apply_remote_retention_policy,
    decrypt_backup_file,
    encrypt_backup_file,
    parse_encryption_key,
    run_remote_restore_verification,
    upload_and_verify_remote_backup,
)
from app.backup_service import capture_database_fingerprint, create_backup
from app.core.config import Settings
from app.models import Company

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _gen_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode('ascii')


# ---------------------------------------------------------------------------
# 1. Configuration & Encryption Unit Tests
# ---------------------------------------------------------------------------

def test_offsite_backup_configuration_defaults_and_validation():
    default_cfg = Settings(_env_file=None)
    assert default_cfg.backup_remote_enabled is False
    assert default_cfg.backup_encryption_enabled is False
    assert default_cfg.backup_remote_delete_enabled is False

    valid_key = _gen_key()
    valid_cfg = Settings(
        _env_file=None,
        BACKUP_REMOTE_ENABLED=True,
        BACKUP_REMOTE_PROVIDER='s3_compatible',
        BACKUP_REMOTE_ENDPOINT='https://minio.internal:9000',
        BACKUP_REMOTE_BUCKET='mindzen-backups',
        BACKUP_REMOTE_ACCESS_KEY='ak-test',
        BACKUP_REMOTE_SECRET_KEY='sk-test',
        BACKUP_ENCRYPTION_ENABLED=True,
        BACKUP_ENCRYPTION_KEY=valid_key,
    )
    assert valid_cfg.backup_remote_enabled is True

    # Remote enabled without encryption must fail
    with pytest.raises(ValidationError, match='BACKUP_ENCRYPTION_ENABLED=true is mandatory'):
        Settings(
            _env_file=None,
            BACKUP_REMOTE_ENABLED=True,
            BACKUP_REMOTE_ENDPOINT='https://minio.internal:9000',
            BACKUP_REMOTE_BUCKET='bucket',
            BACKUP_REMOTE_ACCESS_KEY='ak',
            BACKUP_REMOTE_SECRET_KEY='sk',
            BACKUP_ENCRYPTION_ENABLED=False,
        )

    # Unsupported provider rejected
    with pytest.raises(ValidationError, match='Unsupported BACKUP_REMOTE_PROVIDER'):
        Settings(
            _env_file=None,
            BACKUP_REMOTE_ENABLED=True,
            BACKUP_REMOTE_PROVIDER='ftp',
            BACKUP_REMOTE_ENDPOINT='https://minio.internal:9000',
            BACKUP_REMOTE_BUCKET='bucket',
            BACKUP_REMOTE_ACCESS_KEY='ak',
            BACKUP_REMOTE_SECRET_KEY='sk',
            BACKUP_ENCRYPTION_ENABLED=True,
            BACKUP_ENCRYPTION_KEY=valid_key,
        )

    # Production requires https:// endpoint
    with pytest.raises(ValidationError, match='https://'):
        Settings(
            _env_file=None,
            APP_ENV='production',
            DATABASE_URL='postgresql+psycopg://mindzen:StrongProdPass!99@db.internal:5432/mindzen',
            COOKIE_SECURE=True,
            CORS_ORIGINS='https://alcm.example.com',
            BACKUP_REMOTE_ENABLED=True,
            BACKUP_REMOTE_ENDPOINT='http://minio.internal:9000',
            BACKUP_REMOTE_BUCKET='bucket',
            BACKUP_REMOTE_ACCESS_KEY='ak',
            BACKUP_REMOTE_SECRET_KEY='sk',
            BACKUP_ENCRYPTION_ENABLED=True,
            BACKUP_ENCRYPTION_KEY=valid_key,
        )

    # Weak / invalid key rejected
    with pytest.raises(ValidationError, match='32 bytes'):
        Settings(_env_file=None, BACKUP_ENCRYPTION_ENABLED=True, BACKUP_ENCRYPTION_KEY='too-short')


def test_aes256_gcm_encrypt_decrypt_fresh_nonces_and_tamper_detection(tmp_path: Path):
    key = _gen_key()
    wrong_key = _gen_key()
    src = tmp_path / 'mindzen_app_20261224T120000Z_aabbccdd.dump'
    src.write_bytes(b'PGDMP-deterministic-test-payload-' * 128)

    enc1 = tmp_path / 'out1.enc'
    enc2 = tmp_path / 'out2.enc'
    meta1 = encrypt_backup_file(src, enc1, raw_key=key, key_id='k-2026-12')
    meta2 = encrypt_backup_file(src, enc2, raw_key=key, key_id='k-2026-12')

    assert meta1.state == 'backup_encrypted'
    assert meta1.algorithm == 'AES-256-GCM'
    # Fresh random 96-bit nonces ensure distinct ciphertexts for identical plaintext
    assert enc1.read_bytes() != enc2.read_bytes()
    assert key not in json.dumps(meta1.__dict__)

    # Valid decryption
    dec = tmp_path / 'restored.dump'
    dec_info = decrypt_backup_file(enc1, dec, raw_key=key, expected_plaintext_sha256=meta1.plaintext_sha256)
    assert dec.read_bytes() == src.read_bytes()
    assert dec_info['key_id'] == 'k-2026-12'

    # Wrong key rejected
    with pytest.raises(BackupEncryptionError, match='incorrect encryption key'):
        decrypt_backup_file(enc1, tmp_path / 'wrong.dump', raw_key=wrong_key)

    # Corrupt ciphertext byte rejected by GCM authentication tag
    tampered = tmp_path / 'tampered.enc'
    raw = bytearray(enc1.read_bytes())
    raw[-1] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    with pytest.raises(BackupEncryptionError, match='corrupted/tampered'):
        decrypt_backup_file(tampered, tmp_path / 'bad.dump', raw_key=key)

    # Expected plaintext checksum mismatch rejected
    with pytest.raises(BackupEncryptionError, match='checksum mismatch'):
        decrypt_backup_file(enc1, tmp_path / 'bad_sha.dump', raw_key=key, expected_plaintext_sha256='0' * 64)

    # 64-char hex key also supported
    hex_key = secrets.token_hex(32)
    assert len(parse_encryption_key(hex_key)) == 32


# ---------------------------------------------------------------------------
# 2. S3-Compatible Store Error Handling, Overwrite & Retention Unit Tests
# ---------------------------------------------------------------------------

def test_s3_store_error_mapping_secret_redaction_and_overwrite_protection(tmp_path: Path):
    sample = tmp_path / 'sample.enc'
    sample.write_bytes(b'encrypted-bytes')

    # Timeout -> RemoteNetworkError without secret leakage
    mock_http = MagicMock(spec=httpx.Client)
    mock_http.request.side_effect = httpx.ReadTimeout('timeout for SuperSecretKey99')
    store = S3CompatibleBackupStore(
        endpoint='https://minio.internal:9000',
        bucket='bkt',
        access_key='AccessKey99',
        secret_key='SuperSecretKey99',
        http_client=mock_http,
    )
    with pytest.raises(RemoteNetworkError) as exc_info:
        store.exists('k1')
    assert 'SuperSecretKey99' not in str(exc_info.value)

    # 403 -> RemoteAuthError
    mock_http.request.side_effect = None
    mock_http.request.return_value = MagicMock(status_code=403, text='AccessDenied', headers={})
    with pytest.raises(RemoteAuthError):
        store.head('k1')

    # 404 -> RemoteNotFoundError
    mock_http.request.return_value = MagicMock(status_code=404, text='NoSuchKey', headers={})
    with pytest.raises(RemoteNotFoundError):
        store.download('missing.enc', tmp_path / 'dl.enc')

    # Overwrite protection: HEAD returns 200 -> RemoteObjectExistsError
    mock_http.request.return_value = MagicMock(status_code=200, text='', headers={'content-length': '15'})
    with pytest.raises(RemoteObjectExistsError, match='Refusing to overwrite'):
        store.upload('mindzen-backups/existing.dump.enc', sample, allow_overwrite=False)


class _InMemoryRemoteStore(RemoteBackupStore):
    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, dict[str, str], datetime]] = {}
        self.deleted_keys: list[str] = []

    def exists(self, key: str) -> bool:
        return key in self.objects

    def upload(self, key: str, file_path: Path, *, metadata=None, allow_overwrite=False) -> RemoteObjectInfo:
        if not allow_overwrite and key in self.objects:
            raise RemoteObjectExistsError(f'Exists: {key}')
        data = file_path.read_bytes()
        now = datetime.now(timezone.utc)
        self.objects[key] = (data, dict(metadata or {}), now)
        return RemoteObjectInfo(key=key, size_bytes=len(data), etag='mem', last_modified=now, metadata=dict(metadata or {}))

    def head(self, key: str) -> RemoteObjectInfo:
        if key not in self.objects:
            raise RemoteNotFoundError(key)
        data, meta, mod = self.objects[key]
        return RemoteObjectInfo(key=key, size_bytes=len(data), etag='mem', last_modified=mod, metadata=dict(meta))

    def download(self, key: str, dest_path: Path) -> RemoteObjectInfo:
        if key not in self.objects:
            raise RemoteNotFoundError(key)
        data, meta, mod = self.objects[key]
        dest_path.write_bytes(data)
        return RemoteObjectInfo(key=key, size_bytes=len(data), etag='mem', last_modified=mod, metadata=dict(meta))

    def list_objects(self, prefix: str) -> list[RemoteObjectInfo]:
        return [
            RemoteObjectInfo(key=k, size_bytes=len(v[0]), etag='mem', last_modified=v[2], metadata=dict(v[1]))
            for k, v in self.objects.items()
            if k.startswith(prefix)
        ]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)
        self.deleted_keys.append(key)


def test_remote_retention_safeguards_disabled_by_default_and_preserves_newest():
    store = _InMemoryRemoteStore()
    now = datetime.now(timezone.utc)
    k_old = 'mindzen-backups/mindzen_app_20250101T010000Z_00000001.dump.enc'
    k_mid = 'mindzen-backups/mindzen_app_20261210T010000Z_00000002.dump.enc'
    k_new = 'mindzen-backups/mindzen_app_20261224T010000Z_00000003.dump.enc'
    k_other = 'mindzen-backups/unrelated.txt'

    store.objects[k_old] = (b'1', {}, now - timedelta(days=200))
    store.objects[k_mid] = (b'2', {}, now - timedelta(days=5))
    store.objects[k_new] = (b'3', {}, now - timedelta(days=1))
    store.objects[k_other] = (b'4', {}, now - timedelta(days=500))

    # Default delete_enabled=False NEVER deletes
    res_safe = apply_remote_retention_policy(
        store=store, prefix='mindzen-backups/', retention_count=2, retention_days=90, delete_enabled=False
    )
    assert res_safe['dry_run'] is True
    assert res_safe['deleted'] == []
    assert res_safe['eligible_for_deletion'] == [k_old]
    assert k_old in store.objects

    # Explicit delete_enabled=True deletes only expired MindZen archive, keeps newest & unrelated
    res_del = apply_remote_retention_policy(
        store=store, prefix='mindzen-backups/', retention_count=2, retention_days=90, delete_enabled=True, dry_run=False
    )
    assert res_del['deleted'] == [k_old]
    assert k_old not in store.objects
    assert k_new in store.objects and k_mid in store.objects and k_other in store.objects

    # Even if retention_days=0, newest single backup is NEVER deleted
    store_single = _InMemoryRemoteStore()
    store_single.objects[k_old] = (b'1', {}, now - timedelta(days=500))
    res_last = apply_remote_retention_policy(
        store=store_single, prefix='mindzen-backups/', retention_count=1, retention_days=1, delete_enabled=True
    )
    assert res_last['kept'] == [k_old]
    assert res_last['deleted'] == []
    assert k_old in store_single.objects


def test_offsite_compose_overlay_hardening_and_profile_api_hides_secrets(client):
    overlay = (REPO_ROOT / 'docker-compose.offsite-backup.yml').read_text(encoding='utf-8')
    assert '- offsite-backup' in overlay
    assert 'no-new-privileges:true' in overlay
    assert 'cap_drop:' in overlay
    assert 'read_only: true' in overlay
    assert 'docker.sock' not in overlay
    assert 'ports:' not in overlay
    assert '${BACKUP_ENCRYPTION_KEY:?' in overlay
    assert '${BACKUP_REMOTE_SECRET_KEY:?' in overlay

    resp = client.get('/api/v1/security/profile')
    assert resp.status_code == 200
    body_raw = json.dumps(resp.json()).lower()
    assert 'backup_encryption_key' not in body_raw
    assert 'backup_remote_secret_key' not in body_raw


# ---------------------------------------------------------------------------
# 3. Live Disposable MinIO + Disposable PG16 Off-site Replication & Restore E2E
# ---------------------------------------------------------------------------

def _docker_available() -> bool:
    try:
        return subprocess.run(['docker', 'info'], capture_output=True, timeout=5, check=False).returncode == 0
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(not _docker_available(), reason='Docker daemon required for live S3-compatible + PG16 E2E')
def test_live_s3_compatible_encrypted_offsite_replication_and_pg16_restore_verification_e2e(tmp_path: Path):
    s3_container = f'mindzen-s3-test-{secrets.token_hex(4)}'
    src_container = f'mindzen-dr-offsrc-{secrets.token_hex(4)}'
    s3_port = _free_port()
    src_port = _free_port()

    s3_access_key = 'mindzens3ak'
    s3_secret_key = 'SeaweedS3Secret!2026'
    bucket = 'mindzen-offsite-e2e'
    enc_key = _gen_key()
    wrong_key = _gen_key()

    src_db = 'mindzen_offsite_src'
    src_user = 'offsite_src_user'
    src_pass = secrets.token_urlsafe(18)

    s3_cfg_path = tmp_path / 'seaweed_s3.json'
    s3_cfg_path.write_text(
        json.dumps({
            'identities': [
                {
                    'name': 'mindzen-backup',
                    'credentials': [
                        {'accessKey': s3_access_key, 'secretKey': s3_secret_key}
                    ],
                    'actions': ['Admin', 'Read', 'Write', 'List'],
                }
            ]
        }),
        encoding='utf-8',
    )

    # Start disposable SeaweedFS (Apache-2.0 S3-compatible) + disposable source PG16
    subprocess.run(
        [
            'docker', 'run', '-d',
            '--name', s3_container,
            '-p', f'127.0.0.1:{s3_port}:8333',
            '-v', f'{s3_cfg_path}:/etc/seaweedfs/s3.json:ro',
            'chrislusf/seaweedfs:3.85',
            'server', '-s3', '-s3.port=8333', '-s3.config=/etc/seaweedfs/s3.json', '-dir=/tmp',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    subprocess.run(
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

    try:
        endpoint = f'http://127.0.0.1:{s3_port}'
        store = S3CompatibleBackupStore(
            endpoint=endpoint,
            bucket=bucket,
            access_key=s3_access_key,
            secret_key=s3_secret_key,
            region='us-east-1',
            timeout_seconds=15.0,
        )
        bkt_ready = False
        for _ in range(30):
            try:
                r = store._request('PUT', f'{endpoint}/{bucket}')
                if r.status_code in {200, 204, 409}:
                    bkt_ready = True
                    break
            except Exception:
                pass
            time.sleep(1)
        assert bkt_ready, 'Disposable SeaweedFS S3 server did not become ready in time'

        for _ in range(30):
            chk = subprocess.run(
                ['docker', 'exec', src_container, 'pg_isready', '-U', src_user, '-d', src_db],
                capture_output=True,
                check=False,
            )
            if chk.returncode == 0:
                break
            time.sleep(1)

        # 1. Migrate & seed disposable source PG16 (active + inactive tenant + custom sequence)
        src_url = f'postgresql+psycopg://{src_user}:{src_pass}@127.0.0.1:{src_port}/{src_db}'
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

        engine = create_engine(src_url)
        try:
            with Session(engine) as session:
                session.add_all([
                    Company(reference_number='CMP-OFF-0001', code='OFF-ACT', name='Offsite Active Corp', is_active=True),
                    Company(reference_number='CMP-OFF-0002', code='OFF-INACT', name='Offsite Inactive Corp', is_active=False),
                ])
                session.commit()
            with engine.begin() as conn:
                conn.execute(text('CREATE SEQUENCE IF NOT EXISTS dr_offsite_seq START 1'))
                conn.execute(text("SELECT setval('dr_offsite_seq', 77, true)"))
        finally:
            engine.dispose()

        src_fp = capture_database_fingerprint(src_url)
        assert src_fp['company_summary'] == {'total': 2, 'active': 1, 'inactive': 1}
        assert src_fp['sequence_values'].get('dr_offsite_seq') == 77

        # 2. Local backup + integrity check
        backup_path, local_meta = create_backup(
            database_url=src_url,
            backup_dir=tmp_path / 'local_backups',
            min_free_space_mb=32,
            docker_container=src_container,
        )
        assert local_meta.state == 'backup_integrity_checked'

        # 3. Encrypt + upload to live S3-compatible store + download-back + decrypt + PG TOC verify
        upload_res = upload_and_verify_remote_backup(
            local_backup_path=backup_path,
            store=store,
            remote_prefix='mindzen-backups',
            encryption_key=enc_key,
            key_id='k-e2e-01',
            docker_container=src_container,
        )
        assert upload_res.state == 'remote_integrity_verified'
        assert upload_res.plaintext_sha256 == local_meta.sha256

        # Verify remote metadata never contains encryption key or secret key
        head = store.head(upload_res.remote_key)
        head_raw = json.dumps(head.metadata)
        assert enc_key not in head_raw
        assert s3_secret_key not in head_raw

        # Verify duplicate upload is rejected (overwrite protection)
        with pytest.raises(RemoteObjectExistsError):
            upload_and_verify_remote_backup(
                local_backup_path=backup_path,
                store=store,
                remote_prefix='mindzen-backups',
                encryption_key=enc_key,
                docker_container=src_container,
            )

        # 4. Wrong key fails remote restore cleanly
        with pytest.raises(BackupEncryptionError):
            run_remote_restore_verification(
                store=store,
                remote_key=upload_res.remote_key,
                encryption_key=wrong_key,
            )

        # 5. Corrupt remote object fails remote restore cleanly
        corrupt_file = tmp_path / 'corrupt.enc'
        corrupt_file.write_bytes(b'MZBK\x01' + b'\x00' * 64)
        corrupt_key = 'mindzen-backups/mindzen_corrupt_20261224T120000Z_deadbeef.dump.enc'
        store.upload(corrupt_key, corrupt_file)
        with pytest.raises(BackupEncryptionError):
            run_remote_restore_verification(
                store=store,
                remote_key=corrupt_key,
                encryption_key=enc_key,
            )

        # 6. Full remote download -> decrypt -> disposable PG16 restore -> verify -> teardown
        remote_dr = run_remote_restore_verification(
            store=store,
            remote_key=upload_res.remote_key,
            encryption_key=enc_key,
            expected_fingerprint=src_fp,
            expected_alembic_revision=src_fp['alembic_revision'],
        )
        assert remote_dr.passed is True, f'Remote DR failed: {remote_dr.restore_result.failures}'
        assert remote_dr.state == 'remote_restore_verified'
        assert remote_dr.restore_result.alembic_revision == src_fp['alembic_revision']
        assert remote_dr.restore_result.company_summary == {'total': 2, 'active': 1, 'inactive': 1}
        assert remote_dr.restore_result.sequence_values.get('dr_offsite_seq') == 77
        assert remote_dr.restore_result.orm_query_ok is True
    finally:
        subprocess.run(['docker', 'rm', '-f', s3_container, src_container], capture_output=True, check=False)

    # Confirm zero leaked test containers
    leaked = subprocess.check_output(
        ['docker', 'ps', '-a', '--filter', 'name=mindzen-s3-test-', '--format', '{{.Names}}'],
        text=True,
    ).strip()
    assert leaked == ''
