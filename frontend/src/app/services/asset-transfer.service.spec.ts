import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import {
  AssetTransfer,
  AssetTransferService,
  formatTransferError,
} from './asset-transfer.service';

describe('AssetTransferService', () => {
  let service: AssetTransferService;
  let httpMock: HttpTestingController;

  const sampleTransfer: AssetTransfer = {
    id: 'trf-1',
    company_id: 'comp-1',
    transfer_number: 'DEMO-TRF-2026-27-00001',
    transfer_type: 'inter_site',
    status: 'draft',
    asset_id: 'ast-1',
    source_site_id: 'site-1',
    source_location_id: 'loc-1',
    source_department_id: 'dept-1',
    source_cost_center_id: 'cc-1',
    source_custodian_id: null,
    source_custodian_name: null,
    source_status: 'in_stock',
    destination_site_id: 'site-2',
    destination_location_id: 'loc-2',
    destination_department_id: 'dept-2',
    destination_cost_center_id: 'cc-2',
    reason: 'Branch expansion',
    created_by_id: 'user-1',
    created_at: '2026-11-26T10:00:00Z',
    updated_at: '2026-11-26T10:00:00Z',
    approved_by_id: null,
    approved_at: null,
    approval_notes: null,
    dispatched_by_id: null,
    dispatched_at: null,
    dispatch_notes: null,
    carrier_reference: null,
    gate_pass_number: null,
    received_by_id: null,
    received_at: null,
    receipt_notes: null,
    received_condition: null,
    is_returned_to_source: false,
    rejected_by_id: null,
    rejected_at: null,
    rejection_reason: null,
    cancelled_by_id: null,
    cancelled_at: null,
    cancellation_reason: null,
  };

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [AssetTransferService, provideHttpClient(), provideHttpClientTesting()],
    });
    service = TestBed.inject(AssetTransferService);
    httpMock = TestBed.inject(HttpTestingController);
  });

  afterEach(() => {
    httpMock.verify();
  });

  it('lists transfers with composable filters', () => {
    service
      .listTransfers('comp-1', {
        asset_id: 'ast-1',
        status: 'approved',
        transfer_type: 'inter_site',
        source_site_id: 'site-1',
        destination_site_id: 'site-2',
        date_from: '2026-11-01',
        date_to: '2026-11-30',
        limit: 25,
        offset: 5,
      })
      .subscribe((res) => expect(res.length).toBe(1));

    const req = httpMock.expectOne((r) => r.url === '/api/v1/companies/comp-1/transfers');
    expect(req.request.method).toBe('GET');
    expect(req.request.params.get('asset_id')).toBe('ast-1');
    expect(req.request.params.get('status')).toBe('approved');
    expect(req.request.params.get('transfer_type')).toBe('inter_site');
    expect(req.request.params.get('source_site_id')).toBe('site-1');
    expect(req.request.params.get('destination_site_id')).toBe('site-2');
    expect(req.request.params.get('date_from')).toBe('2026-11-01');
    expect(req.request.params.get('date_to')).toBe('2026-11-30');
    expect(req.request.params.get('limit')).toBe('25');
    expect(req.request.params.get('offset')).toBe('5');
    req.flush([sampleTransfer]);
  });

  it('gets transfer detail by id', () => {
    service.getTransfer('comp-1', 'trf-1').subscribe((res) => expect(res.id).toBe('trf-1'));
    const req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1');
    expect(req.request.method).toBe('GET');
    req.flush(sampleTransfer);
  });

  it('creates, updates, submits, approves, rejects, cancels, dispatches, and receives transfers', () => {
    const createPayload = {
      asset_id: 'ast-1',
      transfer_type: 'inter_site' as const,
      destination_site_id: 'site-2',
      destination_location_id: 'loc-2',
      reason: 'Move to branch',
    };
    service.createTransfer('comp-1', createPayload).subscribe();
    let req = httpMock.expectOne('/api/v1/companies/comp-1/transfers');
    expect(req.request.method).toBe('POST');
    expect(req.request.body).toEqual(createPayload);
    req.flush(sampleTransfer);

    service.updateTransfer('comp-1', 'trf-1', { reason: 'Updated' }).subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1');
    expect(req.request.method).toBe('PATCH');
    req.flush(sampleTransfer);

    service.submitTransfer('comp-1', 'trf-1', { notes: 'Please approve' }).subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/submit');
    expect(req.request.method).toBe('POST');
    req.flush({ ...sampleTransfer, status: 'pending_approval' });

    service.approveTransfer('comp-1', 'trf-1', { approval_notes: 'OK' }).subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/approve');
    expect(req.request.method).toBe('POST');
    req.flush({ ...sampleTransfer, status: 'approved' });

    service.rejectTransfer('comp-1', 'trf-1', { rejection_reason: 'Not needed' }).subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/reject');
    expect(req.request.method).toBe('POST');
    req.flush({ ...sampleTransfer, status: 'rejected' });

    service.cancelTransfer('comp-1', 'trf-1', { cancellation_reason: 'Withdrawn' }).subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/cancel');
    expect(req.request.method).toBe('POST');
    req.flush({ ...sampleTransfer, status: 'cancelled' });

    service
      .dispatchTransfer('comp-1', 'trf-1', { carrier_reference: 'DHL-1', gate_pass_number: 'GP-1' })
      .subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/dispatch');
    expect(req.request.method).toBe('POST');
    req.flush({ ...sampleTransfer, status: 'dispatched' });

    service
      .receiveTransfer('comp-1', 'trf-1', {
        receipt_notes: 'Arrived',
        received_condition: 'Good',
        is_returned_to_source: false,
      })
      .subscribe();
    req = httpMock.expectOne('/api/v1/companies/comp-1/transfers/trf-1/receive');
    expect(req.request.method).toBe('POST');
    expect(req.request.body.is_returned_to_source).toBeFalse();
    req.flush({ ...sampleTransfer, status: 'completed' });
  });

  it('formats HTTP error codes safely without exposing internals', () => {
    expect(formatTransferError(new HttpErrorResponse({ status: 0 }), 'fb')).toContain('Unable to reach');
    expect(formatTransferError(new HttpErrorResponse({ status: 401 }), 'fb')).toContain('session has expired');
    expect(
      formatTransferError(new HttpErrorResponse({ status: 403, error: { detail: 'SoD denied' } }), 'fb')
    ).toBe('SoD denied');
    expect(formatTransferError(new HttpErrorResponse({ status: 404 }), 'fb')).toContain('not found');
    expect(
      formatTransferError(new HttpErrorResponse({ status: 409, error: { detail: 'Stale transfer' } }), 'fb')
    ).toBe('Stale transfer');
    expect(
      formatTransferError(
        new HttpErrorResponse({ status: 422, error: { detail: [{ loc: ['body', 'reason'], msg: 'too short' }] } }),
        'fb'
      )
    ).toBe('reason: too short');
    expect(
      formatTransferError(new HttpErrorResponse({ status: 500, error: 'Traceback: secret SQL' }), 'fb')
    ).toBe('An unexpected server error occurred. Please try again later.');
  });
});
