from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
import sys

from app.core.config import Settings, settings

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r'(?i)(password|passwd|pwd|secret|token|csrf|cookie|authorization|api[_-]?key|private[_-]?key|access[_-]?key)'
            r'(\s*[:=]\s*["\']?)([^\s,"\';\}]+)'
        ),
        r'\1\2[REDACTED]',
    ),
    (
        re.compile(r'(?i)(Bearer\s+)([A-Za-z0-9\-._~+/]+=*)'),
        r'\1[REDACTED]',
    ),
)


def redact_log_text(text: str) -> str:
    result = text
    for pattern, replacement in _SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


class SecretRedactingFilter(logging.Filter):
    """Defensive log filter that scrubs credential/token patterns from log records."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_log_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_log_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_log_text(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


class JsonLogFormatter(logging.Formatter):
    """Single-line JSON log formatter for Enhanced/Enterprise centralized logging (e.g., Grafana Alloy -> Loki)."""

    def __init__(self, profile: str) -> None:
        super().__init__()
        self._profile = profile

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            'timestamp': datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'profile': self._profile,
            'message': redact_log_text(record.getMessage()),
        }
        event_data = getattr(record, 'audit_event', None)
        if isinstance(event_data, dict):
            payload['audit_event'] = event_data
        if record.exc_info:
            payload['exception'] = redact_log_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, separators=(',', ':'))


def configure_logging(cfg: Settings | None = None) -> None:
    active_cfg = cfg or settings
    level = getattr(logging, active_cfg.log_level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(SecretRedactingFilter())
    if active_cfg.structured_logging_enabled:
        handler.setFormatter(JsonLogFormatter(active_cfg.normalized_security_profile))
    else:
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s'))

    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    root_logger.handlers.clear()
    root_logger.addHandler(handler)
