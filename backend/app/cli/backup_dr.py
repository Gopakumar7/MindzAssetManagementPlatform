from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='python -m app.cli.backup_dr',
        description='MindZen ALCM administrative PostgreSQL backup, restore, and DR verification CLI.',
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

    p_ret = sub.add_parser('retention', help='Apply backup retention policy safely.')
    p_ret.add_argument('--backup-dir', default=settings.backup_dir)
    p_ret.add_argument('--retention-count', type=int, default=settings.backup_retention_count)
    p_ret.add_argument('--retention-days', type=int, default=settings.backup_retention_days)
    p_ret.add_argument('--max-storage-mb', type=int, default=settings.backup_max_storage_mb)
    p_ret.add_argument('--dry-run', action='store_true', default=False)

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
    except (BackupError, RestoreError) as exc:
        print(json.dumps({'status': 'error', 'detail': str(exc)}), file=sys.stderr)
        return 1
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
