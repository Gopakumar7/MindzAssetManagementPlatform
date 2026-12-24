from __future__ import annotations

from enum import Enum
from types import MappingProxyType
from typing import Any

from app.core.config import Settings, settings


class SecurityProfile(str, Enum):
    BASE = 'base'
    ENHANCED = 'enhanced'
    ENTERPRISE = 'enterprise'


# Mandatory security controls are immutable and ALWAYS enabled in every profile.
# No configuration flag or profile may disable or weaken these controls.
MANDATORY_SECURITY_CONTROLS: MappingProxyType[str, bool] = MappingProxyType({
    'company_tenant_isolation': True,
    'server_side_authorization': True,
    'authentication_enforcement': True,
    'csrf_protection': True,
    'secure_session_handling': True,
    'maker_checker_enforcement': True,
    'self_approval_prevention': True,
    'append_only_audit_events': True,
    'api_authorization_bypass_protection': True,
    'sensitive_data_redaction': True,
    'credential_secret_protection': True,
})


class SecurityProfileService:
    """Centralized, authoritative backend security profile configuration service.

    Single source of truth for active profile, non-disableable mandatory controls,
    profile capabilities, audit retention/forwarding posture, and optional
    enterprise integration status.
    """

    def __init__(self, cfg: Settings) -> None:
        self._cfg = cfg
        self._profile = SecurityProfile(cfg.normalized_security_profile)

    @property
    def profile(self) -> SecurityProfile:
        return self._profile

    @property
    def is_base(self) -> bool:
        return self._profile is SecurityProfile.BASE

    @property
    def is_enhanced(self) -> bool:
        return self._profile is SecurityProfile.ENHANCED

    @property
    def is_enterprise(self) -> bool:
        return self._profile is SecurityProfile.ENTERPRISE

    @property
    def mandatory_controls(self) -> dict[str, bool]:
        return dict(MANDATORY_SECURITY_CONTROLS)

    @property
    def structured_logging_enabled(self) -> bool:
        return self._cfg.structured_logging_enabled

    @property
    def metrics_enabled(self) -> bool:
        return self._cfg.metrics_enabled

    @property
    def audit_retention_days(self) -> int:
        return self._cfg.audit_retention_days

    @property
    def effective_audit_forwarding_mode(self) -> str:
        return self._cfg.effective_audit_forwarding_mode

    @property
    def audit_storage_assurance(self) -> str:
        """Honest classification of audit storage immutability.

        Local PostgreSQL append-only audit tables are NOT equivalent to WORM storage.
        Even when Enterprise S3 Object Lock is configured, WORM compliance requires
        independent infrastructure verification.
        """
        if self.is_enterprise and self._cfg.enterprise_s3_worm_enabled:
            return 'configured_external_s3_worm_unverified_at_app_layer'
        return 'local_append_only_not_worm'

    @property
    def capabilities(self) -> dict[str, bool]:
        enhanced_or_higher = self._profile in {SecurityProfile.ENHANCED, SecurityProfile.ENTERPRISE}
        return {
            # Base (Free OSS)
            'local_authentication': True,
            'company_scoped_rbac': True,
            'append_only_audit_log': True,
            'local_backup_restore': True,
            'basic_health_checks': True,
            # Enhanced (Free OSS)
            'structured_json_logging': self.structured_logging_enabled,
            'prometheus_metrics': self.metrics_enabled,
            'centralized_logging_ready': enhanced_or_higher,
            'security_event_detection': enhanced_or_higher,
            'encrypted_backup_ready': enhanced_or_higher,
            'external_audit_forwarding': self.effective_audit_forwarding_mode != 'none',
            # Enterprise (Optional Paid Integrations — disabled unless explicitly configured)
            'enterprise_sso': self.is_enterprise and self._cfg.enterprise_sso_enabled,
            'enterprise_siem': self.is_enterprise and self._cfg.enterprise_siem_enabled,
            'enterprise_s3_worm_archival': self.is_enterprise and self._cfg.enterprise_s3_worm_enabled,
        }

    def to_descriptor(self) -> dict[str, Any]:
        """Return a safe, secret-free descriptor for read-only API/UI display."""
        return {
            'profile': self._profile.value,
            'deployment_tier': (
                'free_oss' if self._profile in {SecurityProfile.BASE, SecurityProfile.ENHANCED}
                else 'enterprise_optional_integrations'
            ),
            'mandatory_controls': self.mandatory_controls,
            'capabilities': self.capabilities,
            'audit_policy': {
                'retention_days': self.audit_retention_days,
                'forwarding_mode': self.effective_audit_forwarding_mode,
                'storage_assurance': self.audit_storage_assurance,
                'db_persistence_policy': 'atomic_fail_closed',
                'external_forwarding_failure_policy': 'retry_then_log_and_metric_non_silent',
            },
            'profile_change_policy': 'deployment_configuration_only',
        }


def build_security_profile_service(cfg: Settings | None = None) -> SecurityProfileService:
    return SecurityProfileService(cfg or settings)


security_profile_service = build_security_profile_service(settings)
