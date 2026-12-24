from __future__ import annotations

import json
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_backend_and_frontend_dockerfiles_enforce_non_root():
    backend_df = (REPO_ROOT / 'backend' / 'Dockerfile').read_text(encoding='utf-8')
    assert 'USER 10001:10001' in backend_df
    assert 'useradd' in backend_df

    frontend_df = (REPO_ROOT / 'frontend' / 'Dockerfile').read_text(encoding='utf-8')
    assert 'nginxinc/nginx-unprivileged:1.27-alpine' in frontend_df
    assert 'EXPOSE 8080' in frontend_df


def test_nginx_blocks_public_metrics_endpoint():
    nginx_conf = (REPO_ROOT / 'frontend' / 'nginx.conf').read_text(encoding='utf-8')
    assert 'listen 8080;' in nginx_conf
    assert re.search(r'location\s*=\s*/metrics\s*\{\s*return\s+404;\s*\}', nginx_conf)


def _published_port_blocks(compose_text: str) -> list[str]:
    return re.findall(r'(?m)^\s*ports:\s*\n((?:\s+-\s+.+\n?)+)', compose_text)


def test_base_compose_hardening_and_port_boundaries():
    compose = (REPO_ROOT / 'docker-compose.yml').read_text(encoding='utf-8')
    assert 'no-new-privileges:true' in compose
    assert 'cap_drop:' in compose
    assert 'read_only: true' in compose
    assert 'privileged: true' not in compose
    assert 'network_mode: host' not in compose
    # Only frontend should publish a host port in Base compose (never backend:8000 or postgres:5432)
    port_blocks = _published_port_blocks(compose)
    assert len(port_blocks) == 1
    assert '${FRONTEND_PORT:-4200}:8080' in port_blocks[0]


def test_enhanced_compose_uses_pinned_oss_images_and_safe_exposure():
    enhanced = (REPO_ROOT / 'docker-compose.enhanced.yml').read_text(encoding='utf-8')
    for pinned in (
        'grafana/loki:3.3.2',
        'grafana/alloy:v1.5.1',
        'prom/prometheus:v3.1.0',
        'grafana/grafana-oss:11.4.0',
    ):
        assert pinned in enhanced

    assert ':latest' not in enhanced
    assert 'privileged: true' not in enhanced
    assert 'network_mode: host' not in enhanced
    # Only Grafana publishes a port (loopback-only); Loki, Alloy, and Prometheus publish zero host ports
    port_blocks = _published_port_blocks(enhanced)
    assert len(port_blocks) == 1
    assert '127.0.0.1:${GRAFANA_PORT:-3000}:3000' in port_blocks[0]
    assert 'GF_AUTH_ANONYMOUS_ENABLED: "false"' in enhanced
    assert 'GF_USERS_ALLOW_SIGN_UP: "false"' in enhanced
    assert '${GRAFANA_ADMIN_USER:?' in enhanced
    assert '${GRAFANA_ADMIN_PASSWORD:?' in enhanced


def test_grafana_dashboards_are_valid_readonly_and_cover_security_metrics():
    dashboards_dir = REPO_ROOT / 'infra' / 'observability' / 'grafana' / 'dashboards'
    sec_dash = json.loads((dashboards_dir / 'mindzen-security-observability.json').read_text(encoding='utf-8'))
    health_dash = json.loads((dashboards_dir / 'mindzen-application-health.json').read_text(encoding='utf-8'))

    assert sec_dash['editable'] is False
    assert health_dash['editable'] is False

    sec_exprs = ' '.join(
        t.get('expr', '') for p in sec_dash['panels'] for t in p.get('targets', [])
    )
    sec_uids = {p.get('datasource', {}).get('uid') for p in sec_dash['panels']}
    assert 'mindzen-prometheus' in sec_uids
    assert 'mindzen-loki' in sec_uids
    for required_metric in (
        'mindzen_security_profile_info',
        'auth.login',
        'auth.csrf',
        'permission',
        'mindzen_audit_db_writes_total',
        'mindzen_audit_forward_total',
    ):
        assert required_metric in sec_exprs

    health_exprs = ' '.join(
        t.get('expr', '') for p in health_dash['panels'] for t in p.get('targets', [])
    )
    assert 'mindzen_http_requests_total' in health_exprs
    assert 'up{job="mindzen-backend"}' in health_exprs
