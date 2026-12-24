import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import {
  SecurityProfileResponse,
  SecurityProfileService,
} from './security-profile.service';

describe('SecurityProfileService', () => {
  let service: SecurityProfileService;
  let httpMock: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(SecurityProfileService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('fetches the read-only security profile from /api/v1/security/profile', () => {
    const mockResponse: SecurityProfileResponse = {
      profile: 'base',
      deployment_tier: 'free_oss',
      mandatory_controls: { company_tenant_isolation: true },
      capabilities: { local_authentication: true },
      audit_policy: {
        retention_days: 365,
        forwarding_mode: 'none',
        storage_assurance: 'local_append_only_not_worm',
        db_persistence_policy: 'atomic_fail_closed',
        external_forwarding_failure_policy: 'retry_then_log_and_metric_non_silent',
      },
      profile_change_policy: 'deployment_configuration_only',
    };

    let received: SecurityProfileResponse | undefined;
    service.getSecurityProfile().subscribe((res) => {
      received = res;
    });

    const req = httpMock.expectOne('/api/v1/security/profile');
    expect(req.request.method).toBe('GET');
    req.flush(mockResponse);

    expect(received).toEqual(mockResponse);
  });
});
