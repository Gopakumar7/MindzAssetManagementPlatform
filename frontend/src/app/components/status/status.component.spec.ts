import { ComponentFixture, TestBed } from '@angular/core/testing';
import { Subject, of, throwError } from 'rxjs';

import { HealthService } from '../../services/health.service';
import {
  SecurityProfileResponse,
  SecurityProfileService,
} from '../../services/security-profile.service';
import { StatusComponent } from './status.component';

const BASE_MANDATORY_CONTROLS: Record<string, boolean> = {
  company_tenant_isolation: true,
  server_side_authorization: true,
  authentication_enforcement: true,
  csrf_protection: true,
  secure_session_handling: true,
  maker_checker_enforcement: true,
  self_approval_prevention: true,
  append_only_audit_events: true,
  api_authorization_bypass_protection: true,
  sensitive_data_redaction: true,
  credential_secret_protection: true,
};

function makeProfile(
  overrides: Partial<SecurityProfileResponse> = {}
): SecurityProfileResponse {
  return {
    profile: 'base',
    deployment_tier: 'free_oss',
    mandatory_controls: { ...BASE_MANDATORY_CONTROLS },
    capabilities: {
      local_authentication: true,
      company_scoped_rbac: true,
      append_only_audit_log: true,
      local_backup_restore: true,
      basic_health_checks: true,
      structured_json_logging: false,
      prometheus_metrics: false,
      centralized_logging_ready: false,
      security_event_detection: false,
      encrypted_backup_ready: false,
      external_audit_forwarding: false,
      enterprise_sso: false,
      enterprise_siem: false,
      enterprise_s3_worm_archival: false,
    },
    audit_policy: {
      retention_days: 365,
      forwarding_mode: 'none',
      storage_assurance: 'local_append_only_not_worm',
      db_persistence_policy: 'atomic_fail_closed',
      external_forwarding_failure_policy: 'retry_then_log_and_metric_non_silent',
    },
    profile_change_policy: 'deployment_configuration_only',
    ...overrides,
  };
}

describe('StatusComponent', () => {
  let fixture: ComponentFixture<StatusComponent>;
  let healthSpy: jasmine.SpyObj<HealthService>;
  let profileSpy: jasmine.SpyObj<SecurityProfileService>;

  function createComponent(): StatusComponent {
    TestBed.configureTestingModule({
      imports: [StatusComponent],
      providers: [
        { provide: HealthService, useValue: healthSpy },
        { provide: SecurityProfileService, useValue: profileSpy },
      ],
    });
    fixture = TestBed.createComponent(StatusComponent);
    fixture.detectChanges();
    return fixture.componentInstance;
  }

  beforeEach(() => {
    healthSpy = jasmine.createSpyObj<HealthService>('HealthService', [
      'getHealth',
      'getReadiness',
    ]);
    healthSpy.getHealth.and.returnValue(
      of({ status: 'ok', service: 'mindzen-alcm', version: '0.1.0' })
    );
    healthSpy.getReadiness.and.returnValue(
      of({ status: 'ready', database: { available: true, message: 'PostgreSQL ready' } })
    );

    profileSpy = jasmine.createSpyObj<SecurityProfileService>('SecurityProfileService', [
      'getSecurityProfile',
    ]);
  });

  it('renders Base — Free OSS profile, mandatory controls, honest retention/audit assurance, and existing health cards without mutation controls', () => {
    profileSpy.getSecurityProfile.and.returnValue(of(makeProfile()));

    createComponent();
    const el: HTMLElement = fixture.nativeElement;

    // Existing health & readiness preserved; no duplicate API calls
    expect(healthSpy.getHealth).toHaveBeenCalledTimes(1);
    expect(healthSpy.getReadiness).toHaveBeenCalledTimes(1);
    expect(profileSpy.getSecurityProfile).toHaveBeenCalledTimes(1);
    expect(el.textContent).toContain('mindzen-alcm');
    expect(el.textContent).toContain('PostgreSQL ready');

    // Active profile label
    const profileHeading = el.querySelector('[data-testid="active-security-profile"]');
    expect(profileHeading?.textContent?.trim()).toBe('Base — Free OSS');

    // Mandatory controls displayed with non-disableable notice
    const notice = el.querySelector('[data-testid="mandatory-controls-notice"]');
    expect(notice?.textContent).toContain('cannot be disabled');
    const mandatoryItems = el.querySelectorAll('[data-testid="mandatory-controls-list"] li');
    expect(mandatoryItems.length).toBe(11);

    // Audit storage assurance explicitly states local append-only, not WORM
    const assurance = el.querySelector('[data-testid="audit-storage-assurance"]');
    expect(assurance?.textContent).toContain('Local Append-Only Audit Storage');
    expect(assurance?.textContent).toContain('Not WORM');

    // Retention is explicitly marked as configured (not enforced)
    expect(el.textContent).toContain('Audit retention target (365 days)');
    expect(el.textContent).toContain('Configured (not enforced)');

    // All 8 capability categories rendered
    const categories = el.querySelectorAll('[data-testid="capability-categories"] article');
    expect(categories.length).toBe(8);

    // Strictly read-only: zero profile mutation controls
    expect(el.querySelectorAll('button, select, input, form').length).toBe(0);
  });

  it('renders Enhanced — Free OSS profile with monitoring and structured JSON forwarding enabled', () => {
    profileSpy.getSecurityProfile.and.returnValue(
      of(
        makeProfile({
          profile: 'enhanced',
          capabilities: {
            ...makeProfile().capabilities,
            structured_json_logging: true,
            prometheus_metrics: true,
            centralized_logging_ready: true,
            security_event_detection: true,
            encrypted_backup_ready: true,
            external_audit_forwarding: true,
          },
          audit_policy: {
            retention_days: 730,
            forwarding_mode: 'stdout_json',
            storage_assurance: 'local_append_only_not_worm',
            db_persistence_policy: 'atomic_fail_closed',
            external_forwarding_failure_policy: 'retry_then_log_and_metric_non_silent',
          },
        })
      )
    );

    createComponent();
    const el: HTMLElement = fixture.nativeElement;

    expect(
      el.querySelector('[data-testid="active-security-profile"]')?.textContent?.trim()
    ).toBe('Enhanced — Free OSS');
    expect(el.textContent).toContain('Structured JSON stdout stream');
    expect(el.textContent).toContain('Audit retention target (730 days)');
  });

  it('renders Enterprise — Optional Integrations distinguishing Not configured capabilities and unverified S3 WORM', () => {
    profileSpy.getSecurityProfile.and.returnValue(
      of(
        makeProfile({
          profile: 'enterprise',
          deployment_tier: 'enterprise_optional_integrations',
          capabilities: {
            ...makeProfile().capabilities,
            structured_json_logging: true,
            prometheus_metrics: true,
            centralized_logging_ready: true,
            security_event_detection: true,
            encrypted_backup_ready: true,
            external_audit_forwarding: true,
            enterprise_sso: false,
            enterprise_siem: false,
            enterprise_s3_worm_archival: true,
          },
          audit_policy: {
            retention_days: 2555,
            forwarding_mode: 'webhook',
            storage_assurance: 'configured_external_s3_worm_unverified_at_app_layer',
            db_persistence_policy: 'atomic_fail_closed',
            external_forwarding_failure_policy: 'retry_then_log_and_metric_non_silent',
          },
        })
      )
    );

    createComponent();
    const el: HTMLElement = fixture.nativeElement;

    expect(
      el.querySelector('[data-testid="active-security-profile"]')?.textContent?.trim()
    ).toBe('Enterprise — Optional Integrations');

    // Never infers verified WORM from configuration alone
    const assurance = el.querySelector('[data-testid="audit-storage-assurance"]');
    expect(assurance?.textContent).toContain(
      'External Archival Configured — Not Independently Verified'
    );
    expect(assurance?.textContent).toContain('Unverified');

    // Unconfigured optional Enterprise integrations show "Not configured"
    const extSection = el.querySelector('[data-category="external-integrations"]');
    expect(extSection?.textContent).toContain('Not configured');
    expect(extSection?.textContent).toContain('Enabled');
  });

  it('displays Verified Immutable Storage only when backend explicitly returns verified_immutable_worm', () => {
    profileSpy.getSecurityProfile.and.returnValue(
      of(
        makeProfile({
          profile: 'enterprise',
          audit_policy: {
            retention_days: 2555,
            forwarding_mode: 'webhook',
            storage_assurance: 'verified_immutable_worm',
            db_persistence_policy: 'atomic_fail_closed',
            external_forwarding_failure_policy: 'retry_then_log_and_metric_non_silent',
          },
        })
      )
    );

    createComponent();
    const assurance = fixture.nativeElement.querySelector(
      '[data-testid="audit-storage-assurance"]'
    );
    expect(assurance?.textContent).toContain('Verified Immutable Storage (WORM)');
    expect(assurance?.textContent).toContain('Verified');
  });

  it('renders loading state while fetching the security profile', () => {
    const pending$ = new Subject<SecurityProfileResponse>();
    profileSpy.getSecurityProfile.and.returnValue(pending$.asObservable());

    createComponent();
    const el: HTMLElement = fixture.nativeElement;
    expect(el.textContent).toContain('Loading active security profile');

    pending$.next(makeProfile());
    pending$.complete();
    fixture.detectChanges();
    expect(el.textContent).not.toContain('Loading active security profile');
    expect(el.textContent).toContain('Base — Free OSS');
  });

  it('handles 401 unauthenticated state and API errors without exposing internal exception details', () => {
    profileSpy.getSecurityProfile.and.returnValue(
      throwError(() => ({ status: 401, error: { detail: 'Authentication required' } }))
    );

    createComponent();
    expect(fixture.nativeElement.textContent).toContain(
      'Sign in to view the active deployment security profile'
    );

    TestBed.resetTestingModule();
    profileSpy.getSecurityProfile.and.returnValue(
      throwError(() => ({
        status: 500,
        error: { detail: 'Traceback: psycopg OperationalError internal secret' },
      }))
    );

    createComponent();
    const text = fixture.nativeElement.textContent as string;
    expect(text).toContain('Unable to load the active security profile');
    expect(text).not.toContain('Traceback');
    expect(text).not.toContain('OperationalError');
  });
});
