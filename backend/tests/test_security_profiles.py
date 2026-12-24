from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app import main as app_main
from app.api.v1.routes import security_admin as security_admin_route
from app.audit import AuditForwarder, record_security_event, redact_sensitive
from app.core.config import Settings
from app.core.logging_config import JsonLogFormatter, SecretRedactingFilter, redact_log_text
from app.core.security_metrics import security_metrics
from app.core.security_profile import (
    MANDATORY_SECURITY_CONTROLS,
    SecurityProfile,
    build_security_profile_service,
)
from app.models import AuditEvent, Company


# ---------------------------------------------------------------------------
# 1. Configuration & Startup Validation Tests
# ---------------------------------------------------------------------------

def test_default_base_profile_configuration_is_secure_and_oss():
    cfg = Settings(_env_file=None)
    svc = build_security_profile_service(cfg)

    assert svc.profile is SecurityProfile.BASE
    assert svc.is_base is True
    assert svc.metrics_enabled is False
    assert svc.structured_logging_enabled is False
    assert svc.effective_audit_forwarding_mode == 'none'
    assert svc.audit_retention_days == 365
    assert svc.audit_storage_assurance == 'local_append_only_not_worm'

    desc = svc.to_descriptor()
    assert desc['profile'] == 'base'
    assert desc['deployment_tier'] == 'free_oss'
    assert desc['capabilities']['local_authentication'] is True
    assert desc['capabilities']['enterprise_sso'] is False
    assert desc['capabilities']['enterprise_siem'] is False
    assert desc['capabilities']['enterprise_s3_worm_archival'] is False
    assert desc['profile_change_policy'] == 'deployment_configuration_only'


def test_enhanced_profile_starts_without_paid_dependencies():
    cfg = Settings(_env_file=None, MINDZEN_SECURITY_PROFILE='enhanced')
    svc = build_security_profile_service(cfg)

    assert svc.profile is SecurityProfile.ENHANCED
    assert svc.is_enhanced is True
    assert svc.metrics_enabled is True
    assert svc.structured_logging_enabled is True
    assert svc.effective_audit_forwarding_mode == 'stdout_json'
    assert svc.audit_storage_assurance == 'local_append_only_not_worm'

    caps = svc.capabilities
    assert caps['prometheus_metrics'] is True
    assert caps['structured_json_logging'] is True
    assert caps['centralized_logging_ready'] is True
    assert caps['security_event_detection'] is True
    assert caps['encrypted_backup_ready'] is True
    assert caps['external_audit_forwarding'] is True
    assert caps['enterprise_sso'] is False
    assert caps['enterprise_s3_worm_archival'] is False


def test_enterprise_profile_starts_with_all_optional_integrations_disabled():
    cfg = Settings(_env_file=None, MINDZEN_SECURITY_PROFILE='enterprise')
    svc = build_security_profile_service(cfg)

    assert svc.profile is SecurityProfile.ENTERPRISE
    assert svc.is_enterprise is True
    assert svc.metrics_enabled is True
    assert svc.structured_logging_enabled is True
    assert svc.effective_audit_forwarding_mode == 'stdout_json'
    # Must NOT claim WORM when S3 Object Lock is not enabled
    assert svc.audit_storage_assurance == 'local_append_only_not_worm'

    caps = svc.capabilities
    assert caps['enterprise_sso'] is False
    assert caps['enterprise_siem'] is False
    assert caps['enterprise_s3_worm_archival'] is False


def test_enterprise_s3_worm_configured_does_not_claim_verified_worm():
    cfg = Settings(
        _env_file=None,
        MINDZEN_SECURITY_PROFILE='enterprise',
        ENTERPRISE_S3_WORM_ENABLED=True,
        ENTERPRISE_S3_WORM_BUCKET='mindzen-worm-staging',
        ENTERPRISE_S3_WORM_REGION='ap-south-1',
    )
    svc = build_security_profile_service(cfg)
    assert svc.capabilities['enterprise_s3_worm_archival'] is True
    assert svc.audit_storage_assurance == 'configured_external_s3_worm_unverified_at_app_layer'


@pytest.mark.parametrize('bad_profile', ['standard', 'pro', 'off', 'none', ''])
def test_invalid_security_profile_rejected_at_startup(bad_profile: str):
    with pytest.raises(ValidationError, match='Invalid MINDZEN_SECURITY_PROFILE'):
        Settings(_env_file=None, MINDZEN_SECURITY_PROFILE=bad_profile)


def test_base_profile_rejects_webhook_forwarding_and_enterprise_flags():
    with pytest.raises(ValidationError, match='requires MINDZEN_SECURITY_PROFILE'):
        Settings(
            _env_file=None,
            MINDZEN_SECURITY_PROFILE='base',
            AUDIT_FORWARDING_MODE='webhook',
            AUDIT_FORWARDING_WEBHOOK_URL='https://siem.example.com/ingest',
        )

    with pytest.raises(ValidationError, match='Enterprise integrations'):
        Settings(
            _env_file=None,
            MINDZEN_SECURITY_PROFILE='base',
            ENTERPRISE_SSO_ENABLED=True,
            ENTERPRISE_SSO_ISSUER_URL='https://idp.example.com',
        )

    with pytest.raises(ValidationError, match='Enterprise integrations'):
        Settings(
            _env_file=None,
            MINDZEN_SECURITY_PROFILE='enhanced',
            ENTERPRISE_S3_WORM_ENABLED=True,
            ENTERPRISE_S3_WORM_BUCKET='bucket',
            ENTERPRISE_S3_WORM_REGION='ap-south-1',
        )


def test_production_webhook_requires_https_and_retention_bounds_enforced():
    with pytest.raises(ValidationError, match='https://'):
        Settings(
            _env_file=None,
            APP_ENV='production',
            DATABASE_URL='postgresql+psycopg://mindzen:StrongProdPass!99@db.internal:5432/mindzen',
            COOKIE_SECURE=True,
            CORS_ORIGINS='https://alcm.example.com',
            MINDZEN_SECURITY_PROFILE='enhanced',
            AUDIT_FORWARDING_MODE='webhook',
            AUDIT_FORWARDING_WEBHOOK_URL='http://insecure.internal/audit',
        )

    with pytest.raises(ValidationError, match='AUDIT_RETENTION_DAYS'):
        Settings(_env_file=None, AUDIT_RETENTION_DAYS=7)


def test_mandatory_controls_always_enabled_in_all_profiles():
    for profile_name in ('base', 'enhanced', 'enterprise'):
        cfg = Settings(_env_file=None, MINDZEN_SECURITY_PROFILE=profile_name)
        svc = build_security_profile_service(cfg)
        controls = svc.mandatory_controls
        assert set(controls.keys()) == set(MANDATORY_SECURITY_CONTROLS.keys())
        assert all(value is True for value in controls.values())


# ---------------------------------------------------------------------------
# 2. API Endpoint, Authorization & Metrics Exposure Tests
# ---------------------------------------------------------------------------

def test_security_profile_endpoint_auth_readonly_and_no_secret_leak(client):
    # Unauthenticated access is blocked (401)
    with TestClient(app_main.app) as anon_client:
        unauth = anon_client.get('/api/v1/security/profile')
        assert unauth.status_code == 401

    # Authenticated user can read profile descriptor
    resp = client.get('/api/v1/security/profile')
    assert resp.status_code == 200
    body = resp.json()
    assert body['profile'] in {'base', 'enhanced', 'enterprise'}
    assert all(v is True for v in body['mandatory_controls'].values())
    assert body['profile_change_policy'] == 'deployment_configuration_only'

    # Ensure zero secrets appear in serialized payload
    raw = json.dumps(body).lower()
    assert 'change_me' not in raw
    assert 'webhook_token' not in raw
    assert 'smtp_password' not in raw

    # Profile cannot be mutated via API (ordinary users or admins cannot elevate profile at runtime)
    for method in (client.post, client.put, client.patch):
        r = method('/api/v1/security/profile', json={'profile': 'enterprise'})
        assert r.status_code == 405
    assert client.delete('/api/v1/security/profile').status_code == 405

    # Application APIs cannot modify or delete existing audit events
    for method in (client.post, client.put, client.patch):
        r = method('/api/v1/security/audit', json={'outcome': 'tampered'})
        assert r.status_code == 405
    assert client.delete('/api/v1/security/audit').status_code == 405


def test_metrics_endpoint_gated_by_security_profile(client, monkeypatch):
    # Base profile: /metrics is disabled (404)
    base_svc = build_security_profile_service(Settings(_env_file=None, MINDZEN_SECURITY_PROFILE='base'))
    monkeypatch.setattr(app_main, 'security_profile_service', base_svc)
    resp_base = client.get('/metrics')
    assert resp_base.status_code == 404

    # Enhanced profile: /metrics returns Prometheus exposition
    enhanced_svc = build_security_profile_service(Settings(_env_file=None, MINDZEN_SECURITY_PROFILE='enhanced'))
    monkeypatch.setattr(app_main, 'security_profile_service', enhanced_svc)
    resp_enh = client.get('/metrics')
    assert resp_enh.status_code == 200
    assert 'text/plain' in resp_enh.headers['content-type']
    assert 'mindzen_security_profile_info{profile="enhanced"} 1' in resp_enh.text
    assert 'mindzen_http_requests_total' in resp_enh.text
    assert 'mindzen_security_events_total' in resp_enh.text
    assert 'mindzen_audit_forward_total' in resp_enh.text


# ---------------------------------------------------------------------------
# 3. Audit Redaction, Immutability, Atomicity & Resilient Forwarding Tests
# ---------------------------------------------------------------------------

def test_secret_redaction_in_audit_changes_and_logs(db_session):
    dirty_payload = {
        'email': 'alice@example.com',
        'password': 'SuperSecretPassword123!',
        'nested': {
            'csrf_token': 'csrf-abc-123',
            'api_key': 'sk-live-secret',
            'safe_field': 'keep-me',
        },
        'authorization': 'Bearer eyJhbGciOiJIUzI1NiJ9.secret',
    }
    cleaned = redact_sensitive(dirty_payload)
    assert cleaned['email'] == 'alice@example.com'
    assert cleaned['password'] == '[REDACTED]'
    assert cleaned['nested']['csrf_token'] == '[REDACTED]'
    assert cleaned['nested']['api_key'] == '[REDACTED]'
    assert cleaned['nested']['safe_field'] == 'keep-me'
    assert cleaned['authorization'] == '[REDACTED]'

    # Verify DB-persisted AuditEvent scrubs secrets automatically
    record_security_event(
        db_session,
        action='test.redaction',
        entity_type='SecurityTest',
        entity_id='redact-1',
        changes=dirty_payload,
    )
    db_session.commit()

    stored = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == 'test.redaction', AuditEvent.entity_id == 'redact-1')
    )
    assert stored is not None
    assert stored.changes['password'] == '[REDACTED]'
    assert stored.changes['nested']['api_key'] == '[REDACTED]'
    assert 'SuperSecretPassword123!' not in json.dumps(stored.changes)

    # Log text redaction + JSON formatter
    redacted_msg = redact_log_text('Login failed password=MySecret123 Bearer abc.def.ghi')
    assert 'MySecret123' not in redacted_msg
    assert 'abc.def.ghi' not in redacted_msg

    log_filter = SecretRedactingFilter()
    rec = logging.LogRecord(
        name='test',
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='token=topsecret123 user=alice',
        args=(),
        exc_info=None,
    )
    assert log_filter.filter(rec) is True
    assert 'topsecret123' not in rec.msg

    formatter = JsonLogFormatter('enhanced')
    formatted = json.loads(formatter.format(rec))
    assert formatted['profile'] == 'enhanced'
    assert 'topsecret123' not in formatted['message']


def test_audit_events_remain_append_only_and_rollback_clears_forwarding(db_session):
    record_security_event(
        db_session,
        action='test.immutable',
        entity_type='SecurityTest',
        entity_id='imm-1',
    )
    db_session.commit()

    row = db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == 'test.immutable', AuditEvent.entity_id == 'imm-1')
    )
    assert row is not None

    row.outcome = 'tampered'
    with pytest.raises(ValueError, match='append-only'):
        db_session.flush()
    db_session.rollback()

    # Rolled-back audit events must never remain queued for forwarding
    security_metrics.reset()
    record_security_event(
        db_session,
        action='test.rolled_back',
        entity_type='SecurityTest',
        entity_id='rb-1',
    )
    assert len(db_session.info.get('_pending_audit_forward', [])) == 1
    db_session.rollback()
    assert db_session.info.get('_pending_audit_forward') is None
    assert security_metrics.snapshot()['audit_db_writes'].get('rollback', 0) >= 1


def test_audit_webhook_forwarder_retries_and_succeeds():
    security_metrics.reset()
    cfg = Settings(
        _env_file=None,
        MINDZEN_SECURITY_PROFILE='enhanced',
        AUDIT_FORWARDING_MODE='webhook',
        AUDIT_FORWARDING_WEBHOOK_URL='https://siem.example.com/events',
        AUDIT_FORWARDING_WEBHOOK_TOKEN='secret-bearer-token',
        AUDIT_FORWARDING_MAX_RETRIES=2,
        AUDIT_FORWARDING_RETRY_BACKOFF_SECONDS=0.0,
    )
    mock_client = MagicMock(spec=httpx.Client)
    resp_503 = MagicMock(status_code=503)
    resp_200 = MagicMock(status_code=200)
    mock_client.post.side_effect = [resp_503, resp_200]

    forwarder = AuditForwarder(cfg=cfg, http_client=mock_client)
    ok = forwarder.forward_batch([{'action': 'auth.login', 'outcome': 'success', 'secret': 'do-not-send'}])

    assert ok is True
    assert mock_client.post.call_count == 2
    sent_json = mock_client.post.call_args.kwargs['json']
    assert sent_json['secret'] == '[REDACTED]'
    snap = security_metrics.snapshot()
    assert snap['audit_forward_retries']['webhook'] == 1
    assert snap['audit_forwards'][('webhook', 'success')] == 1


def test_audit_webhook_forwarder_does_not_silently_swallow_terminal_failure(caplog):
    security_metrics.reset()
    cfg = Settings(
        _env_file=None,
        MINDZEN_SECURITY_PROFILE='enhanced',
        AUDIT_FORWARDING_MODE='webhook',
        AUDIT_FORWARDING_WEBHOOK_URL='https://siem.example.com/events',
        AUDIT_FORWARDING_MAX_RETRIES=2,
        AUDIT_FORWARDING_RETRY_BACKOFF_SECONDS=0.0,
    )
    mock_client = MagicMock(spec=httpx.Client)
    mock_client.post.side_effect = httpx.ConnectError('connection refused')

    forwarder = AuditForwarder(cfg=cfg, http_client=mock_client)
    with caplog.at_level(logging.ERROR, logger='app.audit'):
        ok = forwarder.forward_batch([{'action': 'auth.csrf', 'outcome': 'denied'}])

    assert ok is False
    assert mock_client.post.call_count == 3
    snap = security_metrics.snapshot()
    assert snap['audit_forward_retries']['webhook'] == 2
    assert snap['audit_forwards'][('webhook', 'failure')] == 1
    assert snap['last_forward_error'] is not None
    assert 'ConnectError' in snap['last_forward_error']
    assert any('exhausted 3 attempts' in rec.message for rec in caplog.records)


def test_audit_stdout_json_forwarding_emits_redacted_json(caplog):
    security_metrics.reset()
    cfg = Settings(
        _env_file=None,
        MINDZEN_SECURITY_PROFILE='enhanced',
        AUDIT_FORWARDING_MODE='stdout_json',
    )
    forwarder = AuditForwarder(cfg=cfg)
    with caplog.at_level(logging.INFO, logger='mindzen.audit'):
        ok = forwarder.forward_batch([{'action': 'auth.login', 'outcome': 'denied', 'password': 'raw'}])

    assert ok is True
    assert security_metrics.snapshot()['audit_forwards'][('stdout_json', 'success')] == 1
    assert len(caplog.records) == 1
    emitted = json.loads(caplog.records[0].message)
    assert emitted['action'] == 'auth.login'
    assert emitted['password'] == '[REDACTED]'
