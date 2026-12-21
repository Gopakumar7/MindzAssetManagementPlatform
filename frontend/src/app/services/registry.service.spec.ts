import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { RegistryService } from './registry.service';

describe('RegistryService — Explicit AssetBook-Scoped Financial APIs (S1-CP4)', () => {
  let service: RegistryService;
  let httpMock: HttpTestingController;

  const companyId = 'comp-1111';
  const bookId = 'book-2222';
  const assetId = 'asset-3333';

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [RegistryService, provideHttpClient(), provideHttpClientTesting()]
    });
    service = TestBed.inject(RegistryService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('lists and fetches company accounting books', () => {
    service.listAssetBooks(companyId, 'active').subscribe();
    const listReq = httpMock.expectOne(
      (r) => r.url === `/api/v1/companies/${companyId}/books` && r.params.get('status') === 'active'
    );
    expect(listReq.request.method).toBe('GET');
    listReq.flush([]);

    service.getAssetBook(companyId, bookId).subscribe();
    const getReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}`);
    expect(getReq.request.method).toBe('GET');
    getReq.flush({});
  });

  it('constructs explicit /books/{bookId}/... URLs for every migrated financial method', () => {
    service.getAssetFinancial(companyId, bookId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial`).request.method).toBe('GET');

    service.configureAssetFinancial(companyId, bookId, assetId, {
      capitalised_cost: 12000,
      useful_life_months: 36,
      depreciation_start_date: '2026-04-01'
    }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial`).request.method).toBe('PUT');

    service.editAssetFinancial(companyId, bookId, assetId, { useful_life_months: 48 }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial`).request.method).toBe('PATCH');

    service.adjustAssetFinancial(companyId, bookId, assetId, { useful_life_months: 60 }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial/adjust`).request.method).toBe('POST');

    service.getDepreciationSchedule(companyId, bookId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/depreciation-schedule`).request.method).toBe('GET');

    service.postDepreciation(companyId, bookId, assetId, { period: '2026-04' }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/depreciation-entries`).request.method).toBe('POST');

    service.listDepreciationEntries(companyId, bookId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/depreciation-entries`).request.method).toBe('GET');

    service.postBatchDepreciation(companyId, bookId, { period: '2026-04' }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-entries/batch`).request.method).toBe('POST');

    service.disposeAsset(companyId, bookId, assetId, {
      disposal_date: '2026-05-01',
      disposal_reason: 'sale',
      disposal_method: 'direct_sale',
      sale_proceeds: 5000
    }).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/dispose`).request.method).toBe('POST');

    service.approveAssetDisposal(companyId, bookId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/disposal/approve`).request.method).toBe('POST');

    service.getAssetDisposal(companyId, bookId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/disposal`).request.method).toBe('GET');

    service.reportAssetDepreciation(companyId, bookId, { financial_status: 'active' }).subscribe();
    const depRep = httpMock.expectOne(
      (r) =>
        r.url === `/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation` &&
        r.params.get('financial_status') === 'active'
    );
    expect(depRep.request.method).toBe('GET');

    service.reportAssetDisposals(companyId, bookId, { disposal_method: 'direct_sale' }).subscribe();
    const dispRep = httpMock.expectOne(
      (r) =>
        r.url === `/api/v1/companies/${companyId}/books/${bookId}/reports/asset-disposals` &&
        r.params.get('disposal_method') === 'direct_sale'
    );
    expect(dispRep.request.method).toBe('GET');

    service.getFinancialDashboard(companyId, bookId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/dashboard/financial`).request.method).toBe('GET');
  });

  it('rejects empty or missing bookId on every book-scoped financial method without issuing HTTP requests', () => {
    const calls: Array<() => unknown> = [
      () => service.getAssetBook(companyId, ''),
      () => service.getAssetFinancial(companyId, '   ', assetId),
      () => service.configureAssetFinancial(companyId, '', assetId, { capitalised_cost: 100, useful_life_months: 12, depreciation_start_date: '2026-01-01' }),
      () => service.editAssetFinancial(companyId, '', assetId, { useful_life_months: 24 }),
      () => service.adjustAssetFinancial(companyId, '', assetId, { useful_life_months: 24 }),
      () => service.getDepreciationSchedule(companyId, '', assetId),
      () => service.postDepreciation(companyId, '', assetId, { period: '2026-04' }),
      () => service.listDepreciationEntries(companyId, '', assetId),
      () => service.postBatchDepreciation(companyId, '', { period: '2026-04' }),
      () => service.disposeAsset(companyId, '', assetId, { disposal_date: '2026-05-01', disposal_reason: 'scrap', disposal_method: 'recycled' }),
      () => service.approveAssetDisposal(companyId, '', assetId),
      () => service.getAssetDisposal(companyId, '', assetId),
      () => service.reportAssetDepreciation(companyId, ''),
      () => service.reportAssetDisposals(companyId, ''),
      () => service.getFinancialDashboard(companyId, '')
    ];

    for (const invoke of calls) {
      expect(invoke).toThrowError(/Explicit bookId is required/);
    }
  });

  it('keeps shared Asset Master routes free of bookId', () => {
    service.getAsset(companyId, assetId).subscribe();
    expect(httpMock.expectOne(`/api/v1/companies/${companyId}/assets/${assetId}`).request.method).toBe('GET');
  });
});
