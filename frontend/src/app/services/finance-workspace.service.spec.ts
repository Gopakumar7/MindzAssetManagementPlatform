import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { FinanceWorkspaceService } from './finance-workspace.service';

describe('FinanceWorkspaceService (S2-CP5 Explicit Book-Scoped Finance APIs)', () => {
  let service: FinanceWorkspaceService;
  let httpMock: HttpTestingController;

  const companyId = '11111111-1111-1111-1111-111111111111';
  const bookId = '22222222-2222-2222-2222-222222222222';
  const assetId = '33333333-3333-3333-3333-333333333333';
  const runId = '44444444-4444-4444-4444-444444444444';
  const entryId = '55555555-5555-5555-5555-555555555555';
  const periodId = '66666666-6666-6666-6666-666666666666';

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting(), FinanceWorkspaceService],
    });
    service = TestBed.inject(FinanceWorkspaceService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('rejects blank bookId across all explicit book-scoped methods', () => {
    expect(() => service.listBookFinancialAssets(companyId, '')).toThrowError(/Explicit bookId is required/);
    expect(() => service.listAccountingPeriods(companyId, '   ')).toThrowError(/Explicit bookId is required/);
    expect(() => service.previewDepreciationRun(companyId, '', { period: '2026-04' })).toThrowError(/Explicit bookId is required/);
    expect(() => service.createDepreciationRun(companyId, '', { period: '2026-04' }, 'k1')).toThrowError(/Explicit bookId is required/);
    expect(() => service.postDepreciationRun(companyId, '', runId, 'k2')).toThrowError(/Explicit bookId is required/);
    expect(() => service.reverseDepreciationEntry(companyId, '', entryId, 'err', 'k3')).toThrowError(/Explicit bookId is required/);
    expect(() => service.requestPeriodHardLock(companyId, '', periodId, { reason: 'r', audit_issue_reference: 'a' })).toThrowError(/Explicit bookId is required/);
  });

  it('sends server-scoped hfs_suspended query parameter on listBookFinancialAssets', () => {
    service.listBookFinancialAssets(companyId, bookId, { hfs_suspended: true }).subscribe((rows) => {
      expect(rows.length).toBe(1);
      expect(rows[0].hfs_depreciation_suspended).toBeTrue();
    });

    const req = httpMock.expectOne(
      `/api/v1/companies/${companyId}/books/${bookId}/assets?hfs_suspended=true`
    );
    expect(req.request.method).toBe('GET');
    req.flush([
      {
        asset_id: assetId,
        asset_number: 'AST-001',
        asset_financial_id: 'fin-1',
        book_id: bookId,
        financial_status: 'active',
        depreciation_method: 'straight_line',
        capitalised_cost: '100000.00',
        accumulated_depreciation: '10000.00',
        current_book_value: '90000.00',
        hfs_depreciation_suspended: true,
        hfs_classification_date: '2026-04-01',
        hfs_reason: 'Board approved sale',
        framework_disclaimer: 'Ind AS 105.15/25/27/38',
      },
    ]);
  });

  it('includes Idempotency-Key header on depreciation run create, post, and entry reversal', () => {
    service.createDepreciationRun(companyId, bookId, { period: '2026-04' }, 'idem-create-1').subscribe();
    const createReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs`);
    expect(createReq.request.method).toBe('POST');
    expect(createReq.request.headers.get('Idempotency-Key')).toBe('idem-create-1');
    createReq.flush({ id: runId, status: 'draft' });

    service.postDepreciationRun(companyId, bookId, runId, 'idem-post-1').subscribe();
    const postReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/${runId}/post`);
    expect(postReq.request.method).toBe('POST');
    expect(postReq.request.headers.get('Idempotency-Key')).toBe('idem-post-1');
    postReq.flush({ id: runId, status: 'posted' });

    service.reverseDepreciationEntry(companyId, bookId, entryId, 'Correction', 'idem-rev-1').subscribe();
    const revReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-entries/${entryId}/reverse`);
    expect(revReq.request.method).toBe('POST');
    expect(revReq.request.headers.get('Idempotency-Key')).toBe('idem-rev-1');
    expect(revReq.request.body).toEqual({ reason: 'Correction' });
    revReq.flush({ id: 'rev-1', depreciation_amount: '-1000.00' });
  });

  it('queries canonical /api/v1/security/audit endpoint and legal-recast/basis-correction list endpoints', () => {
    service.listAuditEvents(companyId, { action: 'wdv_rate_prospectively_revised', limit: 50 }).subscribe((events) => {
      expect(events.length).toBe(1);
    });

    const req = httpMock.expectOne(
      `/api/v1/security/audit?company_id=${companyId}&action=wdv_rate_prospectively_revised&limit=50`
    );
    expect(req.request.method).toBe('GET');
    req.flush([
      {
        id: 'aud-1',
        occurred_at: '2026-04-01T10:00:00Z',
        actor_id: 'u1',
        company_id: companyId,
        action: 'wdv_rate_prospectively_revised',
        entity_type: 'AssetFinancial',
        entity_id: 'fin-1',
        outcome: 'success',
        request_id: 'req-1',
        changes: { new_wdv_annual_rate: '31.23' },
      },
    ]);

    service.listLegalRecasts(companyId, bookId, { status: 'approved' }).subscribe((rows) => {
      expect(rows.length).toBe(1);
    });
    const lrReq = httpMock.expectOne(
      `/api/v1/companies/${companyId}/books/${bookId}/legal-recasts?status=approved`
    );
    expect(lrReq.request.method).toBe('GET');
    lrReq.flush([{ id: 'lr-1', status: 'approved', order_reference_number: 'ORD-1', item_count: 1 }]);

    service.listBasisCorrections(companyId, bookId, assetId).subscribe((rows) => {
      expect(rows.length).toBe(1);
    });
    const bcReq = httpMock.expectOne(
      `/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/basis-correction`
    );
    expect(bcReq.request.method).toBe('GET');
    bcReq.flush([{ id: 'bc-1', status: 'pending_approval', correction_reason: 'Fix' }]);
  });
});
