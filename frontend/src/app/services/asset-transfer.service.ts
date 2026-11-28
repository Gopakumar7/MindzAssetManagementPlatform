import { HttpClient, HttpErrorResponse, HttpParams } from '@angular/common/http';
import { Injectable } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../environments/environment';

export type AssetTransferType = 'relocation' | 'inter_site' | 'department_reallocation';

export type AssetTransferStatus =
  | 'draft'
  | 'pending_approval'
  | 'approved'
  | 'dispatched'
  | 'completed'
  | 'rejected'
  | 'cancelled';

export interface AssetTransfer {
  id: string;
  company_id: string;
  transfer_number: string;
  transfer_type: AssetTransferType;
  status: AssetTransferStatus;
  asset_id: string;

  source_site_id: string | null;
  source_location_id: string | null;
  source_department_id: string | null;
  source_cost_center_id: string | null;
  source_custodian_id: string | null;
  source_custodian_name: string | null;
  source_status: string;

  destination_site_id: string;
  destination_location_id: string;
  destination_department_id: string | null;
  destination_cost_center_id: string | null;

  reason: string;
  created_by_id: string;
  created_at: string;
  updated_at: string;

  approved_by_id: string | null;
  approved_at: string | null;
  approval_notes: string | null;

  dispatched_by_id: string | null;
  dispatched_at: string | null;
  dispatch_notes: string | null;
  carrier_reference: string | null;
  gate_pass_number: string | null;

  received_by_id: string | null;
  received_at: string | null;
  receipt_notes: string | null;
  received_condition: string | null;
  is_returned_to_source: boolean;

  rejected_by_id: string | null;
  rejected_at: string | null;
  rejection_reason: string | null;

  cancelled_by_id: string | null;
  cancelled_at: string | null;
  cancellation_reason: string | null;
}

export interface AssetTransferListFilters {
  asset_id?: string | null;
  status?: AssetTransferStatus | '' | null;
  transfer_type?: AssetTransferType | '' | null;
  source_site_id?: string | null;
  destination_site_id?: string | null;
  date_from?: string | null;
  date_to?: string | null;
  limit?: number;
  offset?: number;
}

export interface AssetTransferCreatePayload {
  asset_id: string;
  transfer_type: AssetTransferType;
  destination_site_id: string;
  destination_location_id: string;
  destination_department_id?: string | null;
  destination_cost_center_id?: string | null;
  reason: string;
}

export interface AssetTransferUpdatePayload {
  transfer_type?: AssetTransferType;
  destination_site_id?: string;
  destination_location_id?: string;
  destination_department_id?: string | null;
  destination_cost_center_id?: string | null;
  reason?: string;
}

export interface AssetTransferSubmitPayload {
  notes?: string | null;
}

export interface AssetTransferApprovePayload {
  approval_notes?: string | null;
}

export interface AssetTransferRejectPayload {
  rejection_reason: string;
}

export interface AssetTransferCancelPayload {
  cancellation_reason: string;
}

export interface AssetTransferDispatchPayload {
  dispatch_notes?: string | null;
  carrier_reference?: string | null;
  gate_pass_number?: string | null;
}

export interface AssetTransferReceivePayload {
  receipt_notes?: string | null;
  received_condition?: string | null;
  is_returned_to_source: boolean;
}

export const TRANSFER_TYPE_LABELS: Record<AssetTransferType, string> = {
  relocation: 'Relocation',
  inter_site: 'Inter-Site',
  department_reallocation: 'Department Reallocation',
};

export const TRANSFER_STATUS_LABELS: Record<AssetTransferStatus, string> = {
  draft: 'Draft',
  pending_approval: 'Pending Approval',
  approved: 'Approved',
  dispatched: 'Dispatched',
  completed: 'Completed',
  rejected: 'Rejected',
  cancelled: 'Cancelled',
};

export function formatTransferError(err: unknown, fallback: string): string {
  if (err instanceof HttpErrorResponse || (err && typeof err === 'object' && 'status' in err)) {
    const httpErr = err as { status?: number; error?: { detail?: unknown } | string | null };
    const status = httpErr.status ?? 0;
    const rawDetail =
      httpErr.error && typeof httpErr.error === 'object' && 'detail' in httpErr.error
        ? httpErr.error.detail
        : null;

    let detailText: string | null = null;
    if (typeof rawDetail === 'string' && rawDetail.trim().length > 0) {
      detailText = rawDetail.trim();
    } else if (Array.isArray(rawDetail) && rawDetail.length > 0) {
      const messages = rawDetail
        .map((item: { msg?: string; loc?: (string | number)[] }) => {
          const msg = item?.msg || '';
          const field = Array.isArray(item?.loc) ? item.loc[item.loc.length - 1] : '';
          return field ? `${field}: ${msg}` : msg;
        })
        .filter((m: string) => m.length > 0);
      if (messages.length > 0) {
        detailText = messages.join('; ');
      }
    }

    if (status === 0) {
      return 'Unable to reach the server. Please check your connection and try again.';
    }
    if (status === 401) {
      return 'Your session has expired. Please sign in again.';
    }
    if (status === 403) {
      return detailText || 'You do not have permission to perform this action.';
    }
    if (status === 404) {
      return detailText || 'The requested transfer or resource was not found in this company.';
    }
    if (status === 409) {
      return detailText || 'This action conflicts with the current transfer or asset state. Please refresh and try again.';
    }
    if (status === 400 || status === 422) {
      return detailText || 'Please check the entered values and try again.';
    }
    if (status >= 500) {
      return 'An unexpected server error occurred. Please try again later.';
    }
    if (detailText) {
      return detailText;
    }
  }
  return fallback;
}

@Injectable({ providedIn: 'root' })
export class AssetTransferService {
  private readonly base = environment.apiBaseUrl;

  constructor(private readonly http: HttpClient) {}

  listTransfers(companyId: string, filters?: AssetTransferListFilters): Observable<AssetTransfer[]> {
    let params = new HttpParams();
    if (filters?.asset_id) params = params.set('asset_id', filters.asset_id);
    if (filters?.status) params = params.set('status', filters.status);
    if (filters?.transfer_type) params = params.set('transfer_type', filters.transfer_type);
    if (filters?.source_site_id) params = params.set('source_site_id', filters.source_site_id);
    if (filters?.destination_site_id) params = params.set('destination_site_id', filters.destination_site_id);
    if (filters?.date_from) params = params.set('date_from', filters.date_from);
    if (filters?.date_to) params = params.set('date_to', filters.date_to);
    if (filters?.limit !== undefined) params = params.set('limit', String(filters.limit));
    if (filters?.offset !== undefined) params = params.set('offset', String(filters.offset));
    return this.http.get<AssetTransfer[]>(`${this.base}/companies/${companyId}/transfers`, { params });
  }

  getTransfer(companyId: string, transferId: string): Observable<AssetTransfer> {
    return this.http.get<AssetTransfer>(`${this.base}/companies/${companyId}/transfers/${transferId}`);
  }

  createTransfer(companyId: string, payload: AssetTransferCreatePayload): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(`${this.base}/companies/${companyId}/transfers`, payload);
  }

  updateTransfer(
    companyId: string,
    transferId: string,
    payload: AssetTransferUpdatePayload
  ): Observable<AssetTransfer> {
    return this.http.patch<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}`,
      payload
    );
  }

  submitTransfer(
    companyId: string,
    transferId: string,
    payload?: AssetTransferSubmitPayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/submit`,
      payload ?? {}
    );
  }

  approveTransfer(
    companyId: string,
    transferId: string,
    payload?: AssetTransferApprovePayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/approve`,
      payload ?? {}
    );
  }

  rejectTransfer(
    companyId: string,
    transferId: string,
    payload: AssetTransferRejectPayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/reject`,
      payload
    );
  }

  cancelTransfer(
    companyId: string,
    transferId: string,
    payload: AssetTransferCancelPayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/cancel`,
      payload
    );
  }

  dispatchTransfer(
    companyId: string,
    transferId: string,
    payload?: AssetTransferDispatchPayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/dispatch`,
      payload ?? {}
    );
  }

  receiveTransfer(
    companyId: string,
    transferId: string,
    payload: AssetTransferReceivePayload
  ): Observable<AssetTransfer> {
    return this.http.post<AssetTransfer>(
      `${this.base}/companies/${companyId}/transfers/${transferId}/receive`,
      payload
    );
  }
}
