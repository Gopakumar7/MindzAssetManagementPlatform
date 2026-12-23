import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable } from '@angular/core';
import { Observable } from 'rxjs';

import { environment } from '../../environments/environment';

export interface BookFinancialAssetItem {
  asset_id: string;
  asset_number: string;
  asset_financial_id: string;
  book_id: string;
  financial_status: string;
  depreciation_method: string;
  capitalised_cost: string;
  accumulated_depreciation: string;
  current_book_value: string;
  hfs_depreciation_suspended: boolean;
  hfs_classification_date: string | null;
  hfs_reason: string | null;
  framework_disclaimer: string | null;
}

export interface AccountingPeriod {
  id: string;
  company_id: string;
  book_id: string;
  fiscal_year_label: string;
  period: string;
  period_type: string;
  start_date: string;
  end_date: string;
  status: 'open' | 'closed' | 'hard_locked' | string;
  closed_by_id: string | null;
  closed_at: string | null;
  reopened_by_id: string | null;
  reopened_at: string | null;
  reopen_reason: string | null;
  hard_lock_requested_by_id: string | null;
  hard_lock_approved_by_id: string | null;
  hard_locked_at: string | null;
  hard_lock_reason: string | null;
  audit_issue_reference: string | null;
  created_at: string;
  updated_at: string;
}

export interface DepreciationRunPreviewItem {
  asset_id: string;
  asset_financial_id: string;
  asset_number?: string;
  status: string;
  skip_or_error_reason?: string | null;
  depreciation_method?: string | null;
  opening_book_value: string;
  depreciation_amount: string;
  catch_up_amount: string;
  accumulated_depreciation_after: string;
  closing_book_value: string;
  terminal_true_up_review_required?: boolean;
  attributed_from_date?: string | null;
  attributed_to_date?: string | null;
}

export interface DepreciationRunPreview {
  period: string;
  accounting_period_id: string;
  currency: string;
  total_assets_evaluated: number;
  eligible_count: number;
  skipped_count: number;
  error_count: number;
  total_regular_depreciation: string;
  total_catch_up_amount: string;
  total_depreciation_amount: string;
  items: DepreciationRunPreviewItem[];
}

export interface DepreciationRunItem {
  id: string;
  asset_id: string;
  status: string;
  skip_or_error_reason: string | null;
  depreciation_method: string | null;
  opening_book_value: string;
  depreciation_amount: string;
  catch_up_amount: string;
  accumulated_depreciation_after: string;
  closing_book_value: string;
  terminal_true_up_review_required: boolean;
  posted_entry_id: string | null;
  catch_up_entry_id: string | null;
  calculation_snapshot?: Record<string, unknown> | null;
}

export interface DepreciationRun {
  id: string;
  company_id: string;
  book_id: string;
  accounting_period_id: string;
  period: string;
  run_number: string;
  status: 'validated' | 'approved' | 'posted' | 'cancelled' | string;
  currency: string;
  total_assets_evaluated: number;
  eligible_count: number;
  posted_count: number;
  skipped_count: number;
  error_count: number;
  total_depreciation_amount: string;
  total_catch_up_amount: string;
  has_catch_up_items: boolean;
  has_terminal_review_items: boolean;
  created_by_id: string;
  approved_by_id: string | null;
  posted_by_id: string | null;
  exception_acknowledged_by_id: string | null;
  exception_acknowledgement_reason: string | null;
  notes: string | null;
  created_at: string | null;
  items?: DepreciationRunItem[];
}

export interface DepreciationReversalResponse {
  id: string;
  asset_id: string;
  period: string;
  entry_type: string;
  ledger_sequence: number;
  depreciation_amount: string;
  reverses_entry_id: string;
  reversal_reason: string;
}

export interface LegalRecastItemPayload {
  asset_id: string;
  accounting_period_id: string;
  delta_amount: string;
}

export interface LegalRecastRequestPayload {
  statutory_section: string;
  tribunal_or_court_name: string;
  order_reference_number: string;
  order_date: string;
  board_resolution_reference: string;
  statutory_auditor_acknowledgement_ref: string;
  lookback_fy_count: number;
  items: LegalRecastItemPayload[];
}

export interface LegalRecastResponse {
  id: string;
  status: string;
  order_reference_number?: string;
  expires_at?: string | null;
  consumed_at?: string | null;
}

export interface LegalRecastListItem {
  id: string;
  statutory_section: string;
  tribunal_or_court_name: string;
  order_reference_number: string;
  order_date: string;
  lookback_fy_count: number;
  status: string;
  execution_fy: string | null;
  requested_by_id: string;
  approved_by_id: string | null;
  expires_at: string | null;
  consumed_at: string | null;
  item_count: number;
}

export interface BasisCorrectionListItem {
  id: string;
  status: string;
  correction_reason: string;
  requested_by_id: string;
  approved_by_id: string | null;
  target_capitalised_cost: string;
  target_residual_value: string;
  target_useful_life_months: number;
  target_depreciation_method: string;
  target_wdv_annual_rate: string | null;
  expires_at: string | null;
  consumed_at: string | null;
}

export interface BasisCorrectionRequestPayload {
  correction_reason: string;
  capitalised_cost?: string | null;
  residual_value?: string | null;
  useful_life_months?: number | null;
  depreciation_method?: string | null;
  wdv_annual_rate?: string | null;
}

export interface BasisCorrectionResponse {
  id: string;
  status?: string;
  expires_at?: string | null;
  capitalised_cost?: string;
  residual_value?: string;
  useful_life_months?: number;
  depreciation_method?: string;
  current_book_value?: string;
}

export interface WdvRateRevisionPayload {
  wdv_annual_rate: string;
  useful_life_months?: number;
  residual_value?: string;
  change_reason: string;
}

export interface WdvRateRevisionResponse {
  asset_financial_id: string;
  wdv_annual_rate: string;
  useful_life_months: number;
  residual_value: string;
  classification: string;
  coherence: Record<string, unknown>;
}

export interface AuditEventItem {
  id: string;
  occurred_at: string;
  actor_id: string | null;
  company_id: string | null;
  action: string;
  entity_type: string;
  entity_id: string | null;
  outcome: string;
  request_id: string | null;
  changes: Record<string, unknown> | null;
}

@Injectable({ providedIn: 'root' })
export class FinanceWorkspaceService {
  private readonly base = environment.apiBaseUrl;

  constructor(private readonly http: HttpClient) {}

  private requireExplicitBookId(bookId: string): string {
    const trimmed = (bookId ?? '').trim();
    if (!trimmed) {
      throw new Error('Explicit bookId is required for book-scoped financial operations.');
    }
    return trimmed;
  }

  generateIdempotencyKey(prefix: string): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return `${prefix}-${crypto.randomUUID()}`;
    }
    return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
  }

  // --- Book-Scoped Asset Register & HFS ---

  listBookFinancialAssets(
    companyId: string,
    bookId: string,
    filters: { hfs_suspended?: boolean } = {}
  ): Observable<BookFinancialAssetItem[]> {
    const bid = this.requireExplicitBookId(bookId);
    let params = new HttpParams();
    if (filters.hfs_suspended !== undefined) {
      params = params.set('hfs_suspended', String(filters.hfs_suspended));
    }
    return this.http.get<BookFinancialAssetItem[]>(
      `${this.base}/companies/${companyId}/books/${bid}/assets`,
      { params }
    );
  }

  suspendAssetHfs(
    companyId: string,
    bookId: string,
    assetId: string,
    payload: { hfs_classification_date: string; reason: string }
  ): Observable<Record<string, unknown>> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<Record<string, unknown>>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/hfs-suspend`,
      payload
    );
  }

  // --- Accounting Periods & Hard Lock ---

  listAccountingPeriods(
    companyId: string,
    bookId: string,
    filters: { fiscal_year_label?: string; status?: string } = {}
  ): Observable<AccountingPeriod[]> {
    const bid = this.requireExplicitBookId(bookId);
    let params = new HttpParams();
    if (filters.fiscal_year_label) {
      params = params.set('fiscal_year_label', filters.fiscal_year_label);
    }
    if (filters.status) {
      params = params.set('status', filters.status);
    }
    return this.http.get<AccountingPeriod[]>(
      `${this.base}/companies/${companyId}/books/${bid}/accounting-periods`,
      { params }
    );
  }

  generateFiscalYearPeriods(
    companyId: string,
    bookId: string,
    fiscalYearStartYear: number
  ): Observable<AccountingPeriod[]> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<AccountingPeriod[]>(
      `${this.base}/companies/${companyId}/books/${bid}/accounting-periods/generate-fy`,
      { fiscal_year_start_year: fiscalYearStartYear }
    );
  }

  closeAccountingPeriod(
    companyId: string,
    bookId: string,
    periodId: string
  ): Observable<AccountingPeriod> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<AccountingPeriod>(
      `${this.base}/companies/${companyId}/books/${bid}/accounting-periods/${periodId}/close`,
      {}
    );
  }

  reopenAccountingPeriod(
    companyId: string,
    bookId: string,
    periodId: string,
    reason: string
  ): Observable<AccountingPeriod> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<AccountingPeriod>(
      `${this.base}/companies/${companyId}/books/${bid}/accounting-periods/${periodId}/reopen`,
      { reason }
    );
  }

  requestPeriodHardLock(
    companyId: string,
    bookId: string,
    periodId: string,
    payload: { reason: string; audit_issue_reference: string }
  ): Observable<AccountingPeriod> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<AccountingPeriod>(
      `${this.base}/companies/${companyId}/books/${bid}/periods/${periodId}/hard-lock/request`,
      payload
    );
  }

  approvePeriodHardLock(
    companyId: string,
    bookId: string,
    periodId: string
  ): Observable<AccountingPeriod> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<AccountingPeriod>(
      `${this.base}/companies/${companyId}/books/${bid}/periods/${periodId}/hard-lock/approve`,
      {}
    );
  }

  // --- Depreciation Runs & Maker-Checker Workflow ---

  previewDepreciationRun(
    companyId: string,
    bookId: string,
    payload: { period: string; notes?: string }
  ): Observable<DepreciationRunPreview> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRunPreview>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/preview`,
      payload
    );
  }

  createDepreciationRun(
    companyId: string,
    bookId: string,
    payload: { period: string; notes?: string },
    idempotencyKey: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs`,
      payload,
      { headers: { 'Idempotency-Key': idempotencyKey } }
    );
  }

  listDepreciationRuns(
    companyId: string,
    bookId: string,
    filters: { period?: string; status?: string } = {}
  ): Observable<DepreciationRun[]> {
    const bid = this.requireExplicitBookId(bookId);
    let params = new HttpParams();
    if (filters.period) params = params.set('period', filters.period);
    if (filters.status) params = params.set('status', filters.status);
    return this.http.get<DepreciationRun[]>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs`,
      { params }
    );
  }

  getDepreciationRun(
    companyId: string,
    bookId: string,
    runId: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.get<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/${runId}`
    );
  }

  acknowledgeRunExceptions(
    companyId: string,
    bookId: string,
    runId: string,
    reason: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/${runId}/acknowledge-exceptions`,
      { reason }
    );
  }

  approveDepreciationRun(
    companyId: string,
    bookId: string,
    runId: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/${runId}/approve`,
      {}
    );
  }

  postDepreciationRun(
    companyId: string,
    bookId: string,
    runId: string,
    idempotencyKey: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/${runId}/post`,
      {},
      { headers: { 'Idempotency-Key': idempotencyKey } }
    );
  }

  cancelDepreciationRun(
    companyId: string,
    bookId: string,
    runId: string
  ): Observable<DepreciationRun> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationRun>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-runs/${runId}/cancel`,
      {}
    );
  }

  // --- Ledger Reversal, WDV Revision, AD-15 Basis Correction & Legal Recast ---

  reverseDepreciationEntry(
    companyId: string,
    bookId: string,
    entryId: string,
    reason: string,
    idempotencyKey: string
  ): Observable<DepreciationReversalResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<DepreciationReversalResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/depreciation-entries/${entryId}/reverse`,
      { reason },
      { headers: { 'Idempotency-Key': idempotencyKey } }
    );
  }

  reviseAssetWdvRate(
    companyId: string,
    bookId: string,
    assetId: string,
    payload: WdvRateRevisionPayload
  ): Observable<WdvRateRevisionResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.patch<WdvRateRevisionResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/financial/wdv-rate`,
      payload
    );
  }

  listBasisCorrections(
    companyId: string,
    bookId: string,
    assetId: string,
    filters: { status?: string; limit?: number; offset?: number } = {}
  ): Observable<BasisCorrectionListItem[]> {
    const bid = this.requireExplicitBookId(bookId);
    let params = new HttpParams();
    if (filters.status) params = params.set('status', filters.status);
    if (filters.limit) params = params.set('limit', String(filters.limit));
    if (filters.offset) params = params.set('offset', String(filters.offset));
    return this.http.get<BasisCorrectionListItem[]>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/basis-correction`,
      { params }
    );
  }

  requestBasisCorrection(
    companyId: string,
    bookId: string,
    assetId: string,
    payload: BasisCorrectionRequestPayload
  ): Observable<BasisCorrectionResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<BasisCorrectionResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/basis-correction/request`,
      payload
    );
  }

  approveBasisCorrection(
    companyId: string,
    bookId: string,
    assetId: string,
    approvalId: string
  ): Observable<BasisCorrectionResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<BasisCorrectionResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/basis-correction/${approvalId}/approve`,
      {}
    );
  }

  executeBasisCorrection(
    companyId: string,
    bookId: string,
    assetId: string,
    approvalId: string,
    idempotencyKey: string
  ): Observable<BasisCorrectionResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<BasisCorrectionResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/assets/${assetId}/basis-correction/${approvalId}/execute`,
      {},
      { headers: { 'Idempotency-Key': idempotencyKey } }
    );
  }

  listLegalRecasts(
    companyId: string,
    bookId: string,
    filters: { status?: string; limit?: number; offset?: number } = {}
  ): Observable<LegalRecastListItem[]> {
    const bid = this.requireExplicitBookId(bookId);
    let params = new HttpParams();
    if (filters.status) params = params.set('status', filters.status);
    if (filters.limit) params = params.set('limit', String(filters.limit));
    if (filters.offset) params = params.set('offset', String(filters.offset));
    return this.http.get<LegalRecastListItem[]>(
      `${this.base}/companies/${companyId}/books/${bid}/legal-recasts`,
      { params }
    );
  }

  requestLegalRecast(
    companyId: string,
    bookId: string,
    payload: LegalRecastRequestPayload
  ): Observable<LegalRecastResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<LegalRecastResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/legal-recasts/request`,
      payload
    );
  }

  approveLegalRecast(
    companyId: string,
    bookId: string,
    authorizationId: string
  ): Observable<LegalRecastResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<LegalRecastResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/legal-recasts/${authorizationId}/approve`,
      {}
    );
  }

  executeLegalRecast(
    companyId: string,
    bookId: string,
    authorizationId: string,
    idempotencyKey: string
  ): Observable<LegalRecastResponse> {
    const bid = this.requireExplicitBookId(bookId);
    return this.http.post<LegalRecastResponse>(
      `${this.base}/companies/${companyId}/books/${bid}/legal-recasts/${authorizationId}/execute`,
      {},
      { headers: { 'Idempotency-Key': idempotencyKey } }
    );
  }

  // --- Company Audit Trail ---

  listAuditEvents(
    companyId: string,
    filters: { action?: string; limit?: number } = {}
  ): Observable<AuditEventItem[]> {
    let params = new HttpParams().set('company_id', companyId);
    if (filters.action) params = params.set('action', filters.action);
    if (filters.limit) params = params.set('limit', String(filters.limit));
    return this.http.get<AuditEventItem[]>(`${this.base}/security/audit`, { params });
  }
}
