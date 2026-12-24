from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import threading
from typing import Any


def _escape_label(value: str) -> str:
    return value.replace('\\', '\\\\').replace('\n', '\\n').replace('"', '\\"')


class SecurityMetricsRegistry:
    """Lightweight, thread-safe, zero-dependency Prometheus metrics registry
    for security event detection, HTTP status monitoring, and audit durability observability.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_requests: dict[tuple[str, str], int] = defaultdict(int)
        self._security_events: dict[tuple[str, str], int] = defaultdict(int)
        self._audit_db_writes: dict[str, int] = defaultdict(int)
        self._audit_forwards: dict[tuple[str, str], int] = defaultdict(int)
        self._audit_forward_retries: dict[str, int] = defaultdict(int)
        self._last_forward_error: str | None = None
        self._last_forward_error_at: str | None = None

    def reset(self) -> None:
        with self._lock:
            self._http_requests.clear()
            self._security_events.clear()
            self._audit_db_writes.clear()
            self._audit_forwards.clear()
            self._audit_forward_retries.clear()
            self._last_forward_error = None
            self._last_forward_error_at = None

    def record_http_request(self, method: str, status_code: int) -> None:
        status_class = f'{status_code // 100}xx'
        with self._lock:
            self._http_requests[(method.upper(), status_class)] += 1

    def record_security_event(self, action: str, outcome: str) -> None:
        with self._lock:
            self._security_events[(action, outcome)] += 1

    def record_audit_db_write(self, outcome: str) -> None:
        with self._lock:
            self._audit_db_writes[outcome] += 1

    def record_audit_forward(self, mode: str, outcome: str, error_message: str | None = None) -> None:
        with self._lock:
            self._audit_forwards[(mode, outcome)] += 1
            if outcome == 'failure' and error_message:
                self._last_forward_error = error_message[:500]
                self._last_forward_error_at = datetime.now(timezone.utc).isoformat()

    def record_audit_forward_retry(self, mode: str) -> None:
        with self._lock:
            self._audit_forward_retries[mode] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                'http_requests': dict(self._http_requests),
                'security_events': dict(self._security_events),
                'audit_db_writes': dict(self._audit_db_writes),
                'audit_forwards': dict(self._audit_forwards),
                'audit_forward_retries': dict(self._audit_forward_retries),
                'last_forward_error': self._last_forward_error,
                'last_forward_error_at': self._last_forward_error_at,
            }

    def render_prometheus(self, active_profile: str) -> str:
        lines: list[str] = [
            '# HELP mindzen_security_profile_info Active MindZen security profile.',
            '# TYPE mindzen_security_profile_info gauge',
            f'mindzen_security_profile_info{{profile="{_escape_label(active_profile)}"}} 1',
        ]
        with self._lock:
            lines.extend([
                '# HELP mindzen_http_requests_total Total HTTP requests by method and status class.',
                '# TYPE mindzen_http_requests_total counter',
            ])
            for (method, status_class), count in sorted(self._http_requests.items()):
                lines.append(
                    f'mindzen_http_requests_total{{method="{_escape_label(method)}",'
                    f'status_class="{_escape_label(status_class)}"}} {count}'
                )

            lines.extend([
                '# HELP mindzen_security_events_total Total security and audit events by action and outcome.',
                '# TYPE mindzen_security_events_total counter',
            ])
            for (action, outcome), count in sorted(self._security_events.items()):
                lines.append(
                    f'mindzen_security_events_total{{action="{_escape_label(action)}",'
                    f'outcome="{_escape_label(outcome)}"}} {count}'
                )

            lines.extend([
                '# HELP mindzen_audit_db_writes_total Total database audit persistence outcomes.',
                '# TYPE mindzen_audit_db_writes_total counter',
            ])
            for outcome, count in sorted(self._audit_db_writes.items()):
                lines.append(
                    f'mindzen_audit_db_writes_total{{outcome="{_escape_label(outcome)}"}} {count}'
                )

            lines.extend([
                '# HELP mindzen_audit_forward_total Total external audit forwarding outcomes.',
                '# TYPE mindzen_audit_forward_total counter',
            ])
            for (mode, outcome), count in sorted(self._audit_forwards.items()):
                lines.append(
                    f'mindzen_audit_forward_total{{mode="{_escape_label(mode)}",'
                    f'outcome="{_escape_label(outcome)}"}} {count}'
                )

            lines.extend([
                '# HELP mindzen_audit_forward_retries_total Total external audit forwarding retry attempts.',
                '# TYPE mindzen_audit_forward_retries_total counter',
            ])
            for mode, count in sorted(self._audit_forward_retries.items()):
                lines.append(
                    f'mindzen_audit_forward_retries_total{{mode="{_escape_label(mode)}"}} {count}'
                )

        return '\n'.join(lines) + '\n'


security_metrics = SecurityMetricsRegistry()
