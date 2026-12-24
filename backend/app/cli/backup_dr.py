from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
import tempfile

from app.backup_offsite import (
    RemoteBackupError,
    S3CompatibleBackupStore,
    apply_remote_retention_policy,
    decrypt_backup_file,
    run_remote_restore_verification,
    upload_and_verify_remote_backup,
)
from app.backup_service import (
    BackupError,
    RestoreError,
    apply_retention_policy,
    create_backup,
    restore_backup,
    run_disposable_restore_verification,
    verify_backup_integrity,
)
from app.core.config import settings


def _build_remote_store() -> S3CompatibleBackupStore:
    if not settings.backup_remote_endpoint or not settings.backup_remote_bucket:
        raise RemoteBackupError('BACKUP_REMOTE_ENDPOINT and BACKUP_REMOTE_BUCKET are required.')
    if not settings.backup_remote_access_key or not settings.backup_remote_secret_key:
        raise RemoteBackupError('BACKUP_REMOTE_ACCESS_KEY and BACKUP_REMOTE_SECRET_KEY are required.')
    return S3CompatibleBackupStore(
        endpoint=settings.backup_remote_endpoint,
        bucket=settings.backup_remote_bucket,
        access_key=settings.backup_remote_access_key,
        secret_key=settings.backup_remote_secret_key,
        region=settings.backup_remote_region,
        timeout_seconds=settings.backup_remote_timeout_seconds,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python -m app.cli.backup_dr',
        description='MindZen ALCM administrative PostgreSQL backup, restore, off-site replication, and DR verification CLI.',
    )
    sub = parser.add_subparsers(dest='command', required=True)

    p_backup = sub.add_parser('backup', help='Create and integrity-check a PostgreSQL custom-format backup.')
    p_backup.add_argument('--database-url', default=os.environ.get('BACKUP_DATABASE_URL', settings.database_url))
    p_backup.add_argument('--backup-dir', default=settings.backup_dir)
    p_backup.add_argument('--docker-container', default=None)

    p_check = sub.add_parser('verify-integrity', help='Verify backup archive checksum and pg_restore --list TOC.')
    p_check.add_argument('backup_file')
    p_check.add_argument('--docker-container', default=None)

    p_restore = sub.add_parser('restore', help='Restore a backup into an explicit isolated PostgreSQL target.')
    p_restore.add_argument('backup_file')
    p_restore.add_argument('--target-database-url', required=True)
    p_restore.add_argument('--docker-container', default=None)
    p_restore.add_argument('--allow-dangerous-target', action='store_true', default=False)

    p_dr = sub.add_parser('verify-restore', help='Run full automated disposable PostgreSQL 16 restore verification.')
    p_dr.add_argument('backup_file')
    p_dr.add_argument('--expected-alembic-revision', default=None)
    p_dr.add_argument('--postgres-image', default='postgres:16-alpine')

    p_ret = sub.add_parser('retention', help='Apply local backup retention policy safely.')
    p_ret.add_argument('--backup-dir', default=settings.backup_dir)
    p_ret.add_argument('--retention-count', type=int, default=settings.backup_retention_count)
    p_ret.add_argument('--retention-days', type=int, default=settings.backup_retention_days)
    p_ret.add_argument('--max-storage-mb', type=int, default=settings.backup_max_storage_mb)
    p_ret.add_argument('--dry-run', action='store_true', default=False)

    p_up = sub.add_parser('offsite-upload', help='Encrypt, upload off-site, and verify remote backup integrity.')
    p_up.add_argument('backup_file')
    p_up.add_argument('--prefix', default=settings.backup_remote_prefix)
    p_up.add_argument('--key-id', default=None)
    p_up.add_argument('--docker-container', default=None)

    p_rdl = sub.add_parser('offsite-download', help='Download and decrypt a remote encrypted backup archive.')
    p_rdl.add_argument('remote_key')
    p_rdl.add_argument('--output', required=True)

    p_rdr = sub.add_parser('offsite-verify-restore', help='Download, decrypt, restore into disposable PG16, and verify.')
    p_rdr.add_argument('remote_key')
    p_rdr.add_argument('--expected-alembic-revision', default=None)
    p_rdr.add_argument('--postgres-image', default='postgres:16-alpine')

    p_rret = sub.add_parser('offsite-retention', help='Evaluate or apply remote backup retention policy safely.')
    p_rret.add_argument('--prefix', default=settings.backup_remote_prefix)
    p_rret.add_argument('--retention-count', type=int, default=settings.backup_remote_retention_count)
    p_rret.add_argument('--retention-days', type=int, default=settings.backup_remote_retention_days)
    p_rret.add_argument('--dry-run', action='store_true', default=False)

    args = parser.parse_args(argv)
    try:
        if args.command == 'backup':
            path, meta = create_backup(
                database_url=args.database_url,
                backup_dir=Path(args.backup_dir),
                min_free_space_mb=settings.backup_min_free_space_mb,
                docker_container=args.docker_container,
            )
            print(json.dumps({'backup_path': str(path), 'metadata': asdict(meta)}, indent=2))
            return 0

        if args.command == 'verify-integrity':
            result = verify_backup_integrity(Path(args.backup_file), docker_container=args.docker_container)
            print(json.dumps(result, indent=2))
            return 0

        if args.command == 'restore':
            result = restore_backup(
                backup_path=Path(args.backup_file),
                target_database_url=args.target_database_url,
                docker_container=args.docker_container,
                allow_dangerous_target=args.allow_dangerous_target,
            )
            print(json.dumps(result, indent=2))
            return 0

        if args.command == 'verify-restore':
            result = run_disposable_restore_verification(
                backup_path=Path(args.backup_file),
                expected_alembic_revision=args.expected_alembic_revision,
                postgres_image=args.postgres_image,
            )
            print(json.dumps(asdict(result), indent=2))
            return 0 if result.passed else 2

        if args.command == 'retention':
            result = apply_retention_policy(
                Path(args.backup_dir),
                retention_count=args.retention_count,
                retention_days=args.retention_days,
                max_storage_mb=args.max_storage_mb,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, indent=2))
            return 0

        if args.command == 'offsite-upload':
            if not settings.backup_encryption_key:
                raise RemoteBackupError('BACKUP_ENCRYPTION_KEY is required for off-site backup upload.')
            store = _build_remote_store()
            result = upload_and_verify_remote_backup(
                local_backup_path=Path(args.backup_file),
                store=store,
                remote_prefix=args.prefix,
                encryption_key=settings.backup_encryption_key,
                key_id=args.key_id,
                docker_container=args.docker_container,
            )
            print(json.dumps(asdict(result), indent=2))
            return 0

        if args.command == 'offsite-download':
            if not settings.backup_encryption_key:
                raise RemoteBackupError('BACKUP_ENCRYPTION_KEY is required to decrypt a remote backup.')
            store = _build_remote_store()
            head_info = store.head(args.remote_key)
            with tempfile.TemporaryDirectory(prefix='mindzen_offsite_dl_') as tmp_dir:
                enc_path = Path(tmp_dir) / Path(args.remote_key).name
                store.download(args.remote_key, enc_path)
                dec_info = decrypt_backup_file(
                    enc_path,
                    Path(args.output),
                    raw_key=settings.backup_encryption_key,
                    expected_plaintext_sha256=head_info.metadata.get('mindzen-plaintext-sha256'),
                )
            print(json.dumps({'output': args.output, **dec_info}, indent=2))
            return 0

        if args.command == 'offsite-verify-restore':
            if not settings.backup_encryption_key:
                raise RemoteBackupError('BACKUP_ENCRYPTION_KEY is required for remote restore verification.')
            store = _build_remote_store()
            result = run_remote_restore_verification(
                store=store,
                remote_key=args.remote_key,
                encryption_key=settings.backup_encryption_key,
                expected_alembic_revision=args.expected_alembic_revision,
                postgres_image=args.postgres_image,
            )
            print(json.dumps(asdict(result), indent=2))
            return 0 if result.passed else 2

        if args.command == 'offsite-retention':
            store = _build_remote_store()
            result = apply_remote_retention_policy(
                store=store,
                prefix=args.prefix,
                retention_count=args.retention_count,
                retention_days=args.retention_days,
                delete_enabled=settings.backup_remote_delete_enabled,
                dry_run=args.dry_run,
            )
            print(json.dumps(result, indent=2))
            return 0
    except (BackupError, RestoreError) as exc:
        print(json.dumps({'status': 'error', 'detail': str(exc)}), file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
