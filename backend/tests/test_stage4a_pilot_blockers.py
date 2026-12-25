from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text

from app import main as app_main
from app.asset_import_service import cleanup_expired_staged_imports, confirm_import, parse_and_validate_file
from app.authentication import create_password_reset_token, password_hasher
from app.core.config import settings
from app.models import (
    Asset,
    AssetCategory,
    AssetHistory,
    AuditEvent,
    AuthSession,
    Company,
    PasswordResetToken,
    Site,
    StagedAssetImport,
    User,
    VerificationCampaign,
    VerificationDiscrepancy,
    VerificationExpectedAsset,
)
from app.notification_service import CapturedEmailMailbox, EmailDeliveryService
from app.security import digest

BACKEND_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# A1: Controlled Password Reset & Account Recovery
# ---------------------------------------------------------------------------

def test_password_reset_end_to_end_session_revocation_no_enumeration_and_single_use(client, db_session, monkeypatch):
    CapturedEmailMailbox.clear()
    monkeypatch.setattr(settings, 'notification_email_mode', 'capture')

    user = User(
        email='reset.user@example.com',
        password_hash=password_hasher.hash('InitialPassword!123'),
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()

    # Log in as user to create an active session
    with TestClient(app_main.app) as user_client:
        login_res = user_client.post(
            '/api/v1/auth/login',
            json={'email': 'reset.user@example.com', 'password': 'InitialPassword!123'},
        )
        assert login_res.status_code == 200
        assert user_client.get('/api/v1/auth/me').status_code == 200

        # Nonexistent email returns identical generic 200 (zero enumeration)
        r_missing = user_client.post(
            '/api/v1/auth/password-reset/request',
            json={'email': 'nobody.exists@example.com'},
        )
        assert r_missing.status_code == 200
        assert len(CapturedEmailMailbox.get_messages()) == 0

        # Active user request returns identical generic 200 and sends single-use token
        r_ok = user_client.post(
            '/api/v1/auth/password-reset/request',
            json={'email': 'reset.user@example.com'},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == r_missing.json()

        msgs = CapturedEmailMailbox.get_messages()
        assert len(msgs) == 1
        match = re.search(r'Reset token:\s*(\S+)', msgs[0].body)
        assert match is not None
        raw_token = match.group(1)

        # DB stores ONLY SHA-256 hash; raw token never appears in DB or audit_events
        token_row = db_session.scalar(
            select(PasswordResetToken).where(PasswordResetToken.user_id == user.id)
        )
        assert token_row is not None
        assert token_row.token_hash == digest(raw_token)
        assert token_row.token_hash != raw_token

        audits = db_session.scalars(
            select(AuditEvent).where(AuditEvent.action == 'auth.password_reset.requested')
        ).all()
        assert len(audits) >= 1
        assert raw_token not in json.dumps([a.changes for a in audits])

        # Complete reset with new password
        confirm = user_client.post(
            '/api/v1/auth/password-reset/confirm',
            json={'token': raw_token, 'password': 'BrandNewStrongPassword!456'},
        )
        assert confirm.status_code == 200
        assert confirm.json()['status'] == 'password_reset'

        # Existing active session MUST be revoked immediately
        assert user_client.get('/api/v1/auth/me').status_code == 401

        # Token reuse MUST be rejected
        reuse = user_client.post(
            '/api/v1/auth/password-reset/confirm',
            json={'token': raw_token, 'password': 'AnotherPassword!789'},
        )
        assert reuse.status_code == 400

        # Old password fails; new password succeeds
        old_login = user_client.post(
            '/api/v1/auth/login',
            json={'email': 'reset.user@example.com', 'password': 'InitialPassword!123'},
        )
        assert old_login.status_code == 401
        new_login = user_client.post(
            '/api/v1/auth/login',
            json={'email': 'reset.user@example.com', 'password': 'BrandNewStrongPassword!456'},
        )
        assert new_login.status_code == 200


def test_expired_reset_token_and_admin_reset_and_smtp_failure_handling(client, db_session, monkeypatch):
    user = User(
        email='admin.reset.target@example.com',
        password_hash=password_hasher.hash('InitialPassword!123'),
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()

    # Admin-initiated reset works for system administrator
    admin_res = client.post(f'/api/v1/security/users/{user.id}/password-reset')
    assert admin_res.status_code == 201
    issued_token = admin_res.json()['token']
    assert len(issued_token) >= 32

    # Force expiry and confirm rejected
    row = db_session.scalar(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == digest(issued_token))
    )
    assert row is not None
    row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db_session.commit()

    with TestClient(app_main.app) as anon:
        exp_res = anon.post(
            '/api/v1/auth/password-reset/confirm',
            json={'token': issued_token, 'password': 'ValidNewPassword!999'},
        )
        assert exp_res.status_code == 400

        # SMTP failure during request is handled safely (no HTTP 500, no enumeration)
        monkeypatch.setattr(settings, 'notification_email_mode', 'smtp')
        monkeypatch.setattr(settings, 'notification_email_enabled', True)
        monkeypatch.setattr(settings, 'smtp_host', '127.0.0.1')
        monkeypatch.setattr(settings, 'smtp_port', 1)  # unreachable port
        monkeypatch.setattr(settings, 'smtp_use_tls', False)
        fail_req = anon.post(
            '/api/v1/auth/password-reset/request',
            json={'email': 'admin.reset.target@example.com'},
        )
        assert fail_req.status_code == 200
        failed_audit = db_session.scalar(
            select(AuditEvent)
            .where(AuditEvent.action == 'auth.password_reset.requested', AuditEvent.outcome == 'delivery_failed')
            .order_by(AuditEvent.occurred_at.desc())
        )
        assert failed_audit is not None


# ---------------------------------------------------------------------------
# A2: Physical Verification `old_notes` Defect Regression Test
# ---------------------------------------------------------------------------

def test_verification_missing_discrepancy_resolution_old_notes_regression(client, db_session):
    company = Company(reference_number='CMP-VER-01', code='VER-REG', name='Verification Reg Corp', is_active=True)
    db_session.add(company)
    db_session.flush()

    cat = AssetCategory(company_id=company.id, code='LAP', name='Laptop', is_active=True)
    site = Site(company_id=company.id, code='HQ', name='Headquarters', is_active=True)
    db_session.add_all([cat, site])
    db_session.flush()

    asset = Asset(
        company_id=company.id,
        category_id=cat.id,
        asset_number='LAP-00001',
        status='in_use',
        site_id=site.id,
        notes='Initial asset note',
    )
    db_session.add(asset)
    db_session.flush()

    admin = db_session.scalar(select(User).where(User.is_active.is_(True)))
    campaign = VerificationCampaign(
        company_id=company.id,
        campaign_reference='VER-2026-0001',
        name='Q4 Audit',
        status='under_review',
        start_date=datetime.now(timezone.utc).date(),
        end_date=datetime.now(timezone.utc).date(),
        created_by_id=admin.id,
    )
    db_session.add(campaign)
    db_session.flush()

    expected = VerificationExpectedAsset(
        company_id=company.id,
        campaign_id=campaign.id,
        asset_id=asset.id,
        expected_site_id=site.id,
        expected_status='in_use',
    )
    db_session.add(expected)
    db_session.flush()

    disc = VerificationDiscrepancy(
        company_id=company.id,
        campaign_id=campaign.id,
        expected_asset_id=expected.id,
        asset_id=asset.id,
        discrepancy_type='missing',
        status='open',
    )
    db_session.add(disc)
    db_session.commit()

    # Previously raised NameError: name 'old_notes' is not defined at verification.py:1447
    resp = client.post(
        f'/api/v1/companies/{company.id}/verification-campaigns/{campaign.id}/discrepancies/{disc.id}/resolve',
        json={'resolution_action': 'update_master', 'resolution_notes': 'Not found at desk during Q4 audit'},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()['status'] == 'resolved'

    db_session.expire_all()
    updated_asset = db_session.get(Asset, asset.id)
    assert updated_asset is not None
    assert 'Initial asset note' in (updated_asset.notes or '')
    assert 'Flagged missing during verification campaign: Not found at desk during Q4 audit' in (updated_asset.notes or '')

    hist = db_session.scalar(
        select(AssetHistory).where(AssetHistory.asset_id == asset.id, AssetHistory.field_name == 'notes')
    )
    assert hist is not None
    assert hist.old_value == 'Initial asset note'


# ---------------------------------------------------------------------------
# A3: Durable DB-Backed Bulk Import Staging
# ---------------------------------------------------------------------------

def test_durable_import_staging_isolation_replay_and_expiry_cleanup(client, db_session):
    from uuid import UUID
    c1_resp = client.post('/api/v1/companies', json={'code': 'IMP1', 'name': 'Import Co 1'})
    c2_resp = client.post('/api/v1/companies', json={'code': 'IMP2', 'name': 'Import Co 2'})
    c1_id = UUID(c1_resp.json()['id'])
    c2_id = UUID(c2_resp.json()['id'])

    u1 = db_session.scalar(select(User).where(User.is_active.is_(True)))
    u2 = User(email='imp2@example.com', password_hash=password_hasher.hash('StrongPass!123'), is_active=True)
    db_session.add(u2)
    db_session.commit()

    csv_bytes = (
        'category_code,serial_number,manufacturer,model,status\n'
        'LAPTOP,SN-DUR-001,Dell,Latitude 7450,in_stock\n'
    ).encode('utf-8')

    preview = parse_and_validate_file(db_session, c1_id, u1.id, csv_bytes, 'assets.csv')
    assert preview.valid is True, f'Preview errors: {preview.errors}'
    assert preview.preview_token is not None

    # Confirm staging persisted durably in DB (survives restarts / multi-worker)
    staged_row = db_session.get(StagedAssetImport, preview.preview_token)
    assert staged_row is not None
    assert staged_row.status == 'staged'
    assert staged_row.row_count == 1

    # Cross-company and cross-actor confirmation blocked (403)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc_co:
        confirm_import(db_session, c2_id, u1.id, preview.preview_token)
    assert exc_co.value.status_code == 403

    with pytest.raises(HTTPException) as exc_actor:
        confirm_import(db_session, c1_id, u2.id, preview.preview_token)
    assert exc_actor.value.status_code == 403

    # Authorized confirmation succeeds and marks batch completed
    confirmed = confirm_import(db_session, c1_id, u1.id, preview.preview_token)
    assert confirmed.imported_count == 1

    # Replay of completed token is rejected (400)
    with pytest.raises(HTTPException) as exc_replay:
        confirm_import(db_session, c1_id, u1.id, preview.preview_token)
    assert exc_replay.value.status_code == 400

    # Expired staging rows are cleaned up safely
    expired_token = str(uuid4())
    db_session.add(
        StagedAssetImport(
            token=expired_token,
            company_id=c1_id,
            actor_id=u1.id,
            status='staged',
            row_count=1,
            payload_json=[],
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        )
    )
    db_session.commit()
    purged = cleanup_expired_staged_imports(db_session)
    db_session.commit()
    assert purged >= 1
    assert db_session.get(StagedAssetImport, expired_token) is None


# ---------------------------------------------------------------------------
# Scope C: SMTP Configuration Validation & Local Wire-Protocol Test
# ---------------------------------------------------------------------------

def test_smtp_config_validation_and_local_smtp_wire_delivery(monkeypatch):
    monkeypatch.setattr(settings, 'notification_email_mode', 'smtp')
    monkeypatch.setattr(settings, 'notification_email_enabled', True)
    monkeypatch.setattr(settings, 'smtp_host', None)
    monkeypatch.setattr(settings, 'smtp_username', 'mailer')
    monkeypatch.setattr(settings, 'smtp_password', None)
    diag = EmailDeliveryService.validate_smtp_configuration()
    assert diag['valid'] is False
    assert any('SMTP_HOST' in i for i in diag['issues'])
    assert any('SMTP_PASSWORD' in i for i in diag['issues'])

    # Spin up minimal local RFC-5321 TCP stub on 127.0.0.1 to verify real smtplib.SMTP delivery
    received_data: list[str] = []
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(('127.0.0.1', 0))
    port = srv.getsockname()[1]
    srv.listen(1)

    def _serve_once():
        conn, _ = srv.accept()
        with conn:
            conn.sendall(b'220 localhost ESMTP MindZenTest\r\n')
            buf = b''
            in_data = False
            while True:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if in_data:
                    if b'\r\n.\r\n' in buf:
                        received_data.append(buf.decode('utf-8', errors='replace'))
                        conn.sendall(b'250 2.0.0 OK queued\r\n')
                        in_data = False
                        buf = b''
                else:
                    while b'\r\n' in buf:
                        line, buf = buf.split(b'\r\n', 1)
                        upper = line.upper()
                        if upper.startswith((b'EHLO', b'HELO')):
                            conn.sendall(b'250 localhost\r\n')
                        elif upper.startswith((b'MAIL FROM:', b'RCPT TO:')):
                            conn.sendall(b'250 OK\r\n')
                        elif upper == b'DATA':
                            in_data = True
                            conn.sendall(b'354 End data with <CR><LF>.<CR><LF>\r\n')
                            break
                        elif upper == b'QUIT':
                            conn.sendall(b'221 Bye\r\n')
                            return
        srv.close()

    t = threading.Thread(target=_serve_once, daemon=True)
    t.start()

    monkeypatch.setattr(settings, 'smtp_host', '127.0.0.1')
    monkeypatch.setattr(settings, 'smtp_port', port)
    monkeypatch.setattr(settings, 'smtp_use_tls', False)
    monkeypatch.setattr(settings, 'smtp_username', None)
    monkeypatch.setattr(settings, 'smtp_password', None)
    monkeypatch.setattr(settings, 'email_from', 'alerts@pilot-sme.example')

    ok, err = EmailDeliveryService.send_transactional_email(
        recipient='ops@pilot-sme.example',
        subject='MindZen SMTP Test',
        body='SMTP wire delivery verified.',
    )
    t.join(timeout=5)
    assert ok is True
    assert err is None
    assert len(received_data) == 1
    assert 'MindZen SMTP Test' in received_data[0]


# ---------------------------------------------------------------------------
# Disposable PostgreSQL 16 Migration Round-Trip (20270103_s4a_pilot_blockers)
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


@pytest.mark.skipif(not _docker_available(), reason='Docker daemon required for disposable PG16 migration test')
def test_stage4a_alembic_migration_roundtrip_on_disposable_pg16():
    container = f'mindzen-s4a-mig-{secrets.token_hex(4)}'
    port = _free_port()
    db_name = 'mindzen_s4a_mig'
    db_user = 's4a_user'
    db_pass = secrets.token_urlsafe(16)

    subprocess.run(
        [
            'docker', 'run', '-d',
            '--name', container,
            '-p', f'127.0.0.1:{port}:5432',
            '-e', f'POSTGRES_DB={db_name}',
            '-e', f'POSTGRES_USER={db_user}',
            '-e', f'POSTGRES_PASSWORD={db_pass}',
            'postgres:16-alpine',
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    try:
        for _ in range(30):
            chk = subprocess.run(
                ['docker', 'exec', container, 'pg_isready', '-U', db_user, '-d', db_name],
                capture_output=True,
                check=False,
            )
            if chk.returncode == 0:
                break
            time.sleep(1)

        db_url = f'postgresql+psycopg://{db_user}:{db_pass}@127.0.0.1:{port}/{db_name}'
        env = os.environ.copy()
        env['DATABASE_URL'] = db_url
        env['PYTHONPATH'] = str(BACKEND_ROOT)

        for cmd in (
            [sys.executable, '-m', 'alembic', 'upgrade', '20270103_s4a_pilot_blockers'],
            [sys.executable, '-m', 'alembic', 'downgrade', '20270102_s2_wave6_hardening'],
            [sys.executable, '-m', 'alembic', 'upgrade', '20270103_s4a_pilot_blockers'],
        ):
            res = subprocess.run(cmd, cwd=str(BACKEND_ROOT), env=env, capture_output=True, text=True, check=False)
            assert res.returncode == 0, f'Alembic {cmd} failed: {res.stderr}'

        engine = create_engine(db_url)
        try:
            with engine.connect() as conn:
                rev = conn.execute(text('SELECT version_num FROM alembic_version')).scalar()
                assert rev == '20270103_s4a_pilot_blockers'
                tables = {
                    r[0]
                    for r in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).all()
                }
                assert 'password_reset_tokens' in tables
                assert 'staged_asset_imports' in tables
        finally:
            engine.dispose()
    finally:
        subprocess.run(['docker', 'rm', '-f', container], capture_output=True, check=False)
