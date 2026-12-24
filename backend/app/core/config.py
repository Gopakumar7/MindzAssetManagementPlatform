from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

VALID_SECURITY_PROFILES = frozenset({'base', 'enhanced', 'enterprise'})
VALID_AUDIT_FORWARDING_MODES = frozenset({'auto', 'none', 'stdout_json', 'webhook'})


class Settings(BaseSettings):
    app_env: str = Field(default='development', alias='APP_ENV')
    app_title: str = Field(default='MindZen ALCM / ITAM', alias='APP_TITLE')
    app_version: str = Field(default='0.1.0', alias='APP_VERSION')
    api_prefix: str = Field(default='/api/v1', alias='API_PREFIX')
    database_url: str = Field(default='postgresql+psycopg://mindzen:change_me@localhost:5432/mindzen', alias='DATABASE_URL')
    cors_origins: str = Field(default='http://localhost:4200,http://127.0.0.1:4200', alias='CORS_ORIGINS')
    log_level: str = Field(default='INFO', alias='LOG_LEVEL')
    cookie_secure_setting: bool | None = Field(default=None, alias='COOKIE_SECURE')

    # Configurable Security Profile (base | enhanced | enterprise)
    security_profile: str = Field(default='base', alias='MINDZEN_SECURITY_PROFILE')
    structured_logging_setting: bool | None = Field(default=None, alias='STRUCTURED_LOGGING_ENABLED')
    metrics_enabled_setting: bool | None = Field(default=None, alias='METRICS_ENABLED')

    # Audit Retention & External Forwarding
    audit_retention_days: int = Field(default=365, alias='AUDIT_RETENTION_DAYS')
    audit_forwarding_mode: str = Field(default='auto', alias='AUDIT_FORWARDING_MODE')
    audit_forwarding_webhook_url: str | None = Field(default=None, alias='AUDIT_FORWARDING_WEBHOOK_URL')
    audit_forwarding_webhook_token: str | None = Field(default=None, alias='AUDIT_FORWARDING_WEBHOOK_TOKEN')
    audit_forwarding_timeout_seconds: float = Field(default=3.0, alias='AUDIT_FORWARDING_TIMEOUT_SECONDS')
    audit_forwarding_max_retries: int = Field(default=3, alias='AUDIT_FORWARDING_MAX_RETRIES')
    audit_forwarding_retry_backoff_seconds: float = Field(default=0.25, alias='AUDIT_FORWARDING_RETRY_BACKOFF_SECONDS')

    # Optional Enterprise Integrations (all disabled by default; never required to run)
    enterprise_sso_enabled: bool = Field(default=False, alias='ENTERPRISE_SSO_ENABLED')
    enterprise_sso_issuer_url: str | None = Field(default=None, alias='ENTERPRISE_SSO_ISSUER_URL')
    enterprise_siem_enabled: bool = Field(default=False, alias='ENTERPRISE_SIEM_ENABLED')
    enterprise_s3_worm_enabled: bool = Field(default=False, alias='ENTERPRISE_S3_WORM_ENABLED')
    enterprise_s3_worm_bucket: str | None = Field(default=None, alias='ENTERPRISE_S3_WORM_BUCKET')
    enterprise_s3_worm_region: str | None = Field(default=None, alias='ENTERPRISE_S3_WORM_REGION')

    # Backup & Disaster Recovery Configuration (free OSS / PostgreSQL-native)
    backup_enabled: bool = Field(default=False, alias='BACKUP_ENABLED')
    backup_dir: str = Field(default='backups', alias='BACKUP_DIR')
    backup_retention_count: int = Field(default=14, alias='BACKUP_RETENTION_COUNT')
    backup_retention_days: int = Field(default=30, alias='BACKUP_RETENTION_DAYS')
    backup_max_storage_mb: int = Field(default=2048, alias='BACKUP_MAX_STORAGE_MB')
    backup_min_free_space_mb: int = Field(default=256, alias='BACKUP_MIN_FREE_SPACE_MB')
    backup_schedule_cron: str | None = Field(default=None, alias='BACKUP_SCHEDULE_CRON')

    # Optional Encrypted Off-site Backup Replication (disabled by default)
    backup_remote_enabled: bool = Field(default=False, alias='BACKUP_REMOTE_ENABLED')
    backup_remote_provider: str = Field(default='s3_compatible', alias='BACKUP_REMOTE_PROVIDER')
    backup_remote_endpoint: str | None = Field(default=None, alias='BACKUP_REMOTE_ENDPOINT')
    backup_remote_bucket: str | None = Field(default=None, alias='BACKUP_REMOTE_BUCKET')
    backup_remote_prefix: str = Field(default='mindzen-backups', alias='BACKUP_REMOTE_PREFIX')
    backup_remote_access_key: str | None = Field(default=None, alias='BACKUP_REMOTE_ACCESS_KEY')
    backup_remote_secret_key: str | None = Field(default=None, alias='BACKUP_REMOTE_SECRET_KEY')
    backup_remote_region: str = Field(default='us-east-1', alias='BACKUP_REMOTE_REGION')
    backup_remote_timeout_seconds: float = Field(default=30.0, alias='BACKUP_REMOTE_TIMEOUT_SECONDS')
    backup_remote_retention_count: int = Field(default=30, alias='BACKUP_REMOTE_RETENTION_COUNT')
    backup_remote_retention_days: int = Field(default=90, alias='BACKUP_REMOTE_RETENTION_DAYS')
    backup_remote_delete_enabled: bool = Field(default=False, alias='BACKUP_REMOTE_DELETE_ENABLED')
    backup_encryption_enabled: bool = Field(default=False, alias='BACKUP_ENCRYPTION_ENABLED')
    backup_encryption_key: str | None = Field(default=None, alias='BACKUP_ENCRYPTION_KEY')

    # Alert Schedule and Automation
    alert_schedule_enabled: bool = Field(default=True, alias='ALERT_SCHEDULE_ENABLED')
    alert_schedule_interval_seconds: int = Field(default=3600, alias='ALERT_SCHEDULE_INTERVAL_SECONDS')
    alert_schedule_startup_delay_seconds: int = Field(default=15, alias='ALERT_SCHEDULE_STARTUP_DELAY_SECONDS')
    alert_job_heartbeat_interval_seconds: int = Field(default=60, alias='ALERT_JOB_HEARTBEAT_INTERVAL_SECONDS')
    alert_job_lease_expiry_seconds: int = Field(default=300, alias='ALERT_JOB_LEASE_EXPIRY_SECONDS')

    # Notifications and Email Delivery
    notification_email_enabled: bool = Field(default=False, alias='NOTIFICATION_EMAIL_ENABLED')
    notification_email_mode: str = Field(default='capture', alias='NOTIFICATION_EMAIL_MODE')
    smtp_host: str | None = Field(default=None, alias='SMTP_HOST')
    smtp_port: int = Field(default=587, alias='SMTP_PORT')
    smtp_username: str | None = Field(default=None, alias='SMTP_USERNAME')
    smtp_password: str | None = Field(default=None, alias='SMTP_PASSWORD')
    smtp_use_tls: bool = Field(default=True, alias='SMTP_USE_TLS')
    email_from: str = Field(default='alerts@mindzen.invalid', alias='EMAIL_FROM')

    @property
    def normalized_app_env(self) -> str:
        return self.app_env.strip().casefold()

    @property
    def normalized_security_profile(self) -> str:
        return self.security_profile.strip().casefold()

    @property
    def effective_audit_forwarding_mode(self) -> str:
        mode = self.audit_forwarding_mode.strip().casefold()
        if mode == 'auto':
            return 'none' if self.normalized_security_profile == 'base' else 'stdout_json'
        return mode

    @property
    def structured_logging_enabled(self) -> bool:
        if self.structured_logging_setting is not None:
            return self.structured_logging_setting
        return self.normalized_security_profile in {'enhanced', 'enterprise'}

    @property
    def metrics_enabled(self) -> bool:
        if self.metrics_enabled_setting is not None:
            return self.metrics_enabled_setting
        return self.normalized_security_profile in {'enhanced', 'enterprise'}

    @model_validator(mode='after')
    def validate_security_profile_configuration(self) -> 'Settings':
        profile = self.normalized_security_profile
        if profile not in VALID_SECURITY_PROFILES:
            allowed = ', '.join(sorted(VALID_SECURITY_PROFILES))
            raise ValueError(
                f"Invalid MINDZEN_SECURITY_PROFILE '{self.security_profile}'. "
                f'Supported values are: {allowed}.'
            )

        if not (30 <= self.audit_retention_days <= 3650):
            raise ValueError(
                'AUDIT_RETENTION_DAYS must be between 30 and 3650 days.'
            )

        mode = self.audit_forwarding_mode.strip().casefold()
        if mode not in VALID_AUDIT_FORWARDING_MODES:
            allowed_modes = ', '.join(sorted(VALID_AUDIT_FORWARDING_MODES))
            raise ValueError(
                f"Invalid AUDIT_FORWARDING_MODE '{self.audit_forwarding_mode}'. "
                f'Supported values are: {allowed_modes}.'
            )

        if profile == 'base' and mode == 'webhook':
            raise ValueError(
                "AUDIT_FORWARDING_MODE='webhook' requires MINDZEN_SECURITY_PROFILE='enhanced' or 'enterprise'."
            )

        if not (0.1 <= self.audit_forwarding_timeout_seconds <= 30.0):
            raise ValueError('AUDIT_FORWARDING_TIMEOUT_SECONDS must be between 0.1 and 30.0.')

        if not (0 <= self.audit_forwarding_max_retries <= 5):
            raise ValueError('AUDIT_FORWARDING_MAX_RETRIES must be between 0 and 5.')

        if not (0.0 <= self.audit_forwarding_retry_backoff_seconds <= 5.0):
            raise ValueError('AUDIT_FORWARDING_RETRY_BACKOFF_SECONDS must be between 0.0 and 5.0.')

        if mode == 'webhook':
            url = (self.audit_forwarding_webhook_url or '').strip()
            parsed_webhook = urlparse(url)
            if parsed_webhook.scheme not in {'http', 'https'} or not parsed_webhook.netloc:
                raise ValueError(
                    "AUDIT_FORWARDING_WEBHOOK_URL must be a valid http(s) URL when AUDIT_FORWARDING_MODE='webhook'."
                )
            if self.normalized_app_env in {'production', 'prod'} and parsed_webhook.scheme != 'https':
                raise ValueError(
                    'Production configuration error: AUDIT_FORWARDING_WEBHOOK_URL must use https:// in production.'
                )

        if profile != 'enterprise':
            if self.enterprise_sso_enabled or self.enterprise_siem_enabled or self.enterprise_s3_worm_enabled:
                raise ValueError(
                    'Enterprise integrations (ENTERPRISE_SSO_ENABLED, ENTERPRISE_SIEM_ENABLED, '
                    'ENTERPRISE_S3_WORM_ENABLED) require MINDZEN_SECURITY_PROFILE=enterprise.'
                )

        if self.enterprise_sso_enabled:
            issuer = (self.enterprise_sso_issuer_url or '').strip()
            parsed_issuer = urlparse(issuer)
            if parsed_issuer.scheme != 'https' or not parsed_issuer.netloc:
                raise ValueError(
                    'ENTERPRISE_SSO_ISSUER_URL must be a valid https:// URL when ENTERPRISE_SSO_ENABLED=true.'
                )

        if self.enterprise_s3_worm_enabled:
            if not (self.enterprise_s3_worm_bucket or '').strip() or not (self.enterprise_s3_worm_region or '').strip():
                raise ValueError(
                    'ENTERPRISE_S3_WORM_BUCKET and ENTERPRISE_S3_WORM_REGION are required '
                    'when ENTERPRISE_S3_WORM_ENABLED=true.'
                )

        if not (self.backup_dir or '').strip():
            raise ValueError('BACKUP_DIR must not be empty.')
        if not (1 <= self.backup_retention_count <= 365):
            raise ValueError('BACKUP_RETENTION_COUNT must be between 1 and 365.')
        if not (1 <= self.backup_retention_days <= 3650):
            raise ValueError('BACKUP_RETENTION_DAYS must be between 1 and 3650.')
        if self.backup_max_storage_mb < 64:
            raise ValueError('BACKUP_MAX_STORAGE_MB must be at least 64 MB.')
        if self.backup_min_free_space_mb < 32:
            raise ValueError('BACKUP_MIN_FREE_SPACE_MB must be at least 32 MB.')
        if self.backup_schedule_cron is not None:
            parts = self.backup_schedule_cron.strip().split()
            if len(parts) != 5:
                raise ValueError(
                    'BACKUP_SCHEDULE_CRON must be a standard 5-field cron expression (e.g. "0 2 * * *").'
                )

        if not (1.0 <= self.backup_remote_timeout_seconds <= 300.0):
            raise ValueError('BACKUP_REMOTE_TIMEOUT_SECONDS must be between 1.0 and 300.0.')
        if not (1 <= self.backup_remote_retention_count <= 3650):
            raise ValueError('BACKUP_REMOTE_RETENTION_COUNT must be between 1 and 3650.')
        if not (1 <= self.backup_remote_retention_days <= 3650):
            raise ValueError('BACKUP_REMOTE_RETENTION_DAYS must be between 1 and 3650.')

        if self.backup_remote_enabled:
            provider = (self.backup_remote_provider or '').strip().casefold()
            if provider != 's3_compatible':
                raise ValueError(
                    f"Unsupported BACKUP_REMOTE_PROVIDER '{self.backup_remote_provider}'. Supported: s3_compatible."
                )
            endpoint = (self.backup_remote_endpoint or '').strip()
            parsed_ep = urlparse(endpoint)
            if parsed_ep.scheme not in {'http', 'https'} or not parsed_ep.netloc:
                raise ValueError('BACKUP_REMOTE_ENDPOINT must be a valid http(s):// URL when BACKUP_REMOTE_ENABLED=true.')
            if self.normalized_app_env in {'production', 'prod'} and parsed_ep.scheme != 'https':
                raise ValueError('Production configuration error: BACKUP_REMOTE_ENDPOINT must use https:// in production.')
            if not (self.backup_remote_bucket or '').strip():
                raise ValueError('BACKUP_REMOTE_BUCKET is required when BACKUP_REMOTE_ENABLED=true.')
            if not (self.backup_remote_access_key or '').strip() or not (self.backup_remote_secret_key or '').strip():
                raise ValueError(
                    'BACKUP_REMOTE_ACCESS_KEY and BACKUP_REMOTE_SECRET_KEY are required when BACKUP_REMOTE_ENABLED=true.'
                )
            if not self.backup_encryption_enabled:
                raise ValueError(
                    'BACKUP_ENCRYPTION_ENABLED=true is mandatory when BACKUP_REMOTE_ENABLED=true.'
                )

        if self.backup_encryption_enabled:
            raw_key = (self.backup_encryption_key or '').strip()
            if not raw_key:
                raise ValueError('BACKUP_ENCRYPTION_KEY is required when BACKUP_ENCRYPTION_ENABLED=true.')
            import base64
            key_ok = False
            if len(raw_key) == 64:
                try:
                    key_ok = len(bytes.fromhex(raw_key)) == 32
                except ValueError:
                    key_ok = False
            if not key_ok:
                try:
                    padded = raw_key + '=' * (-len(raw_key) % 4)
                    decoded = base64.urlsafe_b64decode(padded.encode('ascii'))
                    key_ok = len(decoded) == 32
                except Exception:
                    key_ok = False
            if not key_ok:
                raise ValueError(
                    'BACKUP_ENCRYPTION_KEY must decode to exactly 32 bytes (256-bit key in base64/base64url or 64-char hex).'
                )

        return self

    @model_validator(mode='after')
    def validate_production_configuration(self) -> 'Settings':
        is_production = self.normalized_app_env in {'production', 'prod'}
        if is_production:
            insecure_defaults = {'change_me', 'password', 'admin', 'root', '123456'}
            try:
                parsed = urlparse(self.database_url)
                if parsed.password and parsed.password.casefold() in insecure_defaults:
                    raise ValueError(
                        'Production configuration error: Insecure default database password detected. '
                        'DATABASE_URL must be configured with a secure production password.'
                    )
                if not parsed.password and parsed.scheme.startswith(('postgresql', 'postgres', 'mysql')):
                    raise ValueError(
                        'Production configuration error: Missing database credentials in DATABASE_URL. '
                        'Production requires authentication credentials.'
                    )
            except ValueError:
                raise
            except Exception:
                pass
            if ':change_me@' in self.database_url or ':password@' in self.database_url:
                raise ValueError(
                    'Production configuration error: Insecure default database password detected. '
                    'DATABASE_URL must be configured with a secure production password.'
                )

            if self.cookie_secure_setting is False:
                raise ValueError(
                    'Production configuration error: COOKIE_SECURE cannot be disabled (false) in production. '
                    'HTTPS-only cookies are mandatory in production.'
                )

            if '*' in self.cors_origins_list:
                raise ValueError(
                    "Production configuration error: Wildcard '*' CORS origin is not permitted in production."
                )

        return self

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / '.env',
        env_file_encoding='utf-8',
        extra='ignore',
        case_sensitive=False,
    )

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(',') if origin.strip()]

    @property
    def cookie_secure(self) -> bool:
        if self.cookie_secure_setting is not None:
            return self.cookie_secure_setting

        return self.normalized_app_env not in {'development', 'dev', 'test'}


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
