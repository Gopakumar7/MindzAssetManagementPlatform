import { HttpClient } from '@angular/common/http';
import { Injectable } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../environments/environment';

export type SecurityProfileId = 'base' | 'enhanced' | 'enterprise';

export interface SecurityProfileAuditPolicy {
  retention_days: number;
  forwarding_mode: string;
  storage_assurance: string;
  db_persistence_policy: string;
  external_forwarding_failure_policy: string;
}

export interface SecurityProfileResponse {
  profile: SecurityProfileId | string;
  deployment_tier: string;
  mandatory_controls: Record<string, boolean>;
  capabilities: Record<string, boolean>;
  audit_policy: SecurityProfileAuditPolicy;
  profile_change_policy: string;
}

@Injectable({
  providedIn: 'root',
})
export class SecurityProfileService {
  private readonly apiBaseUrl = environment.apiBaseUrl;

  constructor(private readonly http: HttpClient) {}

  /**
   * Fetch the active backend security profile and enabled capabilities.
   * Read-only: security profile changes require deployment configuration.
   */
  getSecurityProfile(): Observable<SecurityProfileResponse> {
    return this.http.get<SecurityProfileResponse>(`${this.apiBaseUrl}/security/profile`);
  }
}
