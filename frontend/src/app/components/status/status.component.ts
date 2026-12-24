import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, DestroyRef, OnInit, inject } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { finalize } from 'rxjs';

import { HealthResponse, HealthService, ReadinessResponse } from '../../services/health.service';
import {
  SecurityProfileResponse,
  SecurityProfileService,
} from '../../services/security-profile.service';

export type CapabilityStatusLabel = 'Enabled' | 'Disabled' | 'Not configured' | 'Configured (not enforced)';

export interface SecurityCapabilityItem {
  key: string;
  label: string;
  status: CapabilityStatusLabel;
  tone: 'enabled' | 'neutral' | 'muted' | 'caution';
  detail?: string;
}

export interface SecurityCapabilityCategory {
  id: string;
  title: string;
  items: SecurityCapabilityItem[];
}

export interface AuditStorageAssuranceDisplay {
  title: string;
  badge: string;
  tone: 'neutral' | 'caution' | 'verified';
  description: string;
}

const MANDATORY_CONTROL_LABELS: Record<string, string> = {
  company_tenant_isolation: 'Company & tenant isolation',
  server_side_authorization: 'Server-side authorization',
  authentication_enforcement: 'Authentication enforcement',
  csrf_protection: 'CSRF protection',
  secure_session_handling: 'Secure session handling',
  maker_checker_enforcement: 'Maker-Checker approval enforcement',
  self_approval_prevention: 'Self-approval prevention',
  append_only_audit_events: 'Append-only audit event creation',
  api_authorization_bypass_protection: 'Direct API authorization bypass protection',
  sensitive_data_redaction: 'Sensitive data redaction',
  credential_secret_protection: 'Credential & secret protection',
};

@Component({
  selector: 'app-status',
  imports: [CommonModule],
  templateUrl: './status.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: './status.component.scss',
})
export class StatusComponent implements OnInit {
  private readonly destroyRef = inject(DestroyRef);

  health?: HealthResponse;
  readiness?: ReadinessResponse;
  loading = true;
  errorMessage = '';

  securityProfile?: SecurityProfileResponse;
  securityProfileLoading = true;
  securityProfileAuthRequired = false;
  securityProfileError = '';

  constructor(
    private readonly healthService: HealthService,
    private readonly securityProfileService: SecurityProfileService
  ) {}

  ngOnInit(): void {
    this.healthService
      .getHealth()
      .pipe(
        takeUntilDestroyed(this.destroyRef),
        finalize(() => {
          this.loading = false;
        })
      )
      .subscribe({
        next: (response) => {
          this.health = response;
          this.loadReadiness();
        },
        error: (error) => {
          this.errorMessage = error?.error?.detail ?? 'Unable to reach the backend service.';
        },
      });

    this.loadSecurityProfile();
  }

  private loadReadiness(): void {
    this.healthService
      .getReadiness()
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (response) => {
          this.readiness = response;
        },
        error: (error) => {
          this.readiness = {
            status: 'not_ready',
            database: {
              available: false,
              message:
                error?.error?.detail?.database?.message ??
                error?.message ??
                'Database is unavailable.',
            },
          };
        },
      });
  }

  private loadSecurityProfile(): void {
    this.securityProfileLoading = true;
    this.securityProfileAuthRequired = false;
    this.securityProfileError = '';

    this.securityProfileService
      .getSecurityProfile()
      .pipe(
        takeUntilDestroyed(this.destroyRef),
        finalize(() => {
          this.securityProfileLoading = false;
        })
      )
      .subscribe({
        next: (profile) => {
          this.securityProfile = profile;
        },
        error: (error) => {
          if (error?.status === 401) {
            this.securityProfileAuthRequired = true;
            return;
          }
          this.securityProfileError =
            'Unable to load the active security profile from the backend service.';
        },
      });
  }

  get activeProfileDisplayName(): string {
    switch (this.securityProfile?.profile) {
      case 'base':
        return 'Base — Free OSS';
      case 'enhanced':
        return 'Enhanced — Free OSS';
      case 'enterprise':
        return 'Enterprise — Optional Integrations';
      default:
        return this.securityProfile?.profile ?? 'Unknown';
    }
  }

  get mandatoryControlEntries(): Array<{ key: string; label: string; enabled: boolean }> {
    const controls = this.securityProfile?.mandatory_controls ?? {};
    return Object.entries(controls).map(([key, enabled]) => ({
      key,
      label: MANDATORY_CONTROL_LABELS[key] ?? key.replace(/_/g, ' '),
      enabled: Boolean(enabled),
    }));
  }

  get auditStorageAssurance(): AuditStorageAssuranceDisplay {
    const assurance = this.securityProfile?.audit_policy?.storage_assurance;
    if (assurance === 'verified_immutable_worm') {
      return {
        title: 'Verified Immutable Storage (WORM)',
        badge: 'Verified',
        tone: 'verified',
        description:
          'Immutable external audit archival has been explicitly marked as verified by the backend.',
      };
    }
    if (assurance === 'configured_external_s3_worm_unverified_at_app_layer') {
      return {
        title: 'External Archival Configured — Not Independently Verified',
        badge: 'Unverified',
        tone: 'caution',
        description:
          'External S3 WORM archival is configured in deployment settings, but immutability cannot be verified by the application layer alone and requires independent infrastructure verification.',
      };
    }
    return {
      title: 'Local Append-Only Audit Storage',
      badge: 'Not WORM',
      tone: 'neutral',
      description:
        'Audit events are recorded in a local append-only PostgreSQL table. Local database storage is not equivalent to independently verified tamper-proof WORM storage.',
    };
  }

  get capabilityCategories(): SecurityCapabilityCategory[] {
    if (!this.securityProfile) {
      return [];
    }
    const caps = this.securityProfile.capabilities ?? {};
    const controls = this.securityProfile.mandatory_controls ?? {};
    const policy = this.securityProfile.audit_policy;
    const isEnterprise = this.securityProfile.profile === 'enterprise';

    const flagItem = (
      key: string,
      label: string,
      enabled: boolean,
      offStatus: CapabilityStatusLabel = 'Disabled',
      detail?: string
    ): SecurityCapabilityItem => ({
      key,
      label,
      status: enabled ? 'Enabled' : offStatus,
      tone: enabled ? 'enabled' : offStatus === 'Not configured' ? 'neutral' : 'muted',
      detail,
    });

    const forwardingMode = policy?.forwarding_mode ?? 'none';
    const forwardingEnabled = forwardingMode !== 'none';
    const forwardingDetail =
      forwardingMode === 'stdout_json'
        ? 'Structured JSON stdout stream'
        : forwardingMode === 'webhook'
          ? 'External HTTPS/HTTP webhook with retries'
          : 'Local database logging only';

    return [
      {
        id: 'authentication',
        title: 'Authentication',
        items: [
          flagItem('local_authentication', 'Local authentication (Argon2id & sessions)', Boolean(caps['local_authentication'])),
          flagItem('enterprise_sso', 'Enterprise SSO integration', Boolean(caps['enterprise_sso']), isEnterprise ? 'Not configured' : 'Disabled'),
        ],
      },
      {
        id: 'authorization',
        title: 'Authorization',
        items: [
          flagItem('company_scoped_rbac', 'Company-scoped RBAC', Boolean(caps['company_scoped_rbac'])),
          flagItem('server_side_authorization', 'Server-side permission checks', Boolean(controls['server_side_authorization'])),
        ],
      },
      {
        id: 'tenant-isolation',
        title: 'Tenant Isolation',
        items: [
          flagItem('company_tenant_isolation', 'Company / tenant data isolation', Boolean(controls['company_tenant_isolation'])),
        ],
      },
      {
        id: 'maker-checker',
        title: 'Maker-Checker',
        items: [
          flagItem('maker_checker_enforcement', 'Mandatory Maker-Checker approvals', Boolean(controls['maker_checker_enforcement'])),
          flagItem('self_approval_prevention', 'Self-approval prevention', Boolean(controls['self_approval_prevention'])),
        ],
      },
      {
        id: 'audit-logging',
        title: 'Audit Logging',
        items: [
          flagItem('append_only_audit_log', 'Append-only application audit events', Boolean(caps['append_only_audit_log'])),
          flagItem('structured_json_logging', 'Structured JSON security logs', Boolean(caps['structured_json_logging'])),
          flagItem('external_audit_forwarding', 'External audit forwarding', forwardingEnabled, 'Not configured', forwardingDetail),
          {
            key: 'audit_retention_days',
            label: `Audit retention target (${policy?.retention_days ?? 365} days)`,
            status: 'Configured (not enforced)',
            tone: 'caution',
            detail: 'Configured policy value only; automatic pruning is not enforced by the application.',
          },
        ],
      },
      {
        id: 'monitoring',
        title: 'Monitoring',
        items: [
          flagItem('basic_health_checks', 'Health & database readiness checks', Boolean(caps['basic_health_checks'])),
          flagItem('prometheus_metrics', 'Prometheus security metrics', Boolean(caps['prometheus_metrics'])),
          flagItem('centralized_logging_ready', 'Centralized logging readiness', Boolean(caps['centralized_logging_ready'])),
          flagItem('security_event_detection', 'Security event detection counters', Boolean(caps['security_event_detection'])),
          flagItem('encrypted_backup_ready', 'Encrypted backup readiness', Boolean(caps['encrypted_backup_ready'])),
        ],
      },
      {
        id: 'external-integrations',
        title: 'External Integrations',
        items: [
          flagItem('enterprise_sso_ext', 'External identity provider (SSO)', Boolean(caps['enterprise_sso']), isEnterprise ? 'Not configured' : 'Disabled'),
          flagItem('enterprise_siem', 'External SIEM integration', Boolean(caps['enterprise_siem']), isEnterprise ? 'Not configured' : 'Disabled'),
          flagItem('enterprise_s3_worm_archival', 'S3 Object Lock archival', Boolean(caps['enterprise_s3_worm_archival']), isEnterprise ? 'Not configured' : 'Disabled'),
        ],
      },
      {
        id: 'audit-storage-assurance',
        title: 'Audit Storage Assurance',
        items: [
          {
            key: 'storage_assurance',
            label: this.auditStorageAssurance.title,
            status: this.auditStorageAssurance.tone === 'verified' ? 'Enabled' : 'Not configured',
            tone: this.auditStorageAssurance.tone === 'verified' ? 'enabled' : 'caution',
            detail: this.auditStorageAssurance.description,
          },
        ],
      },
    ];
  }
}
