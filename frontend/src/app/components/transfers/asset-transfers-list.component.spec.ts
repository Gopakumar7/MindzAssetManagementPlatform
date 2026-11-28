import { HttpErrorResponse } from '@angular/common/http';
import { SimpleChange } from '@angular/core';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of, Subject, throwError } from 'rxjs';

import { AssetTransfer, AssetTransferService } from '../../services/asset-transfer.service';
import { AssetTransfersListComponent } from './asset-transfers-list.component';

describe('AssetTransfersListComponent', () => {
  let component: AssetTransfersListComponent;
  let fixture: ComponentFixture<AssetTransfersListComponent>;
  let transferService: jasmine.SpyObj<AssetTransferService>;

  const mockTransfers: AssetTransfer[] = [
    {
      id: 'trf-1',
      company_id: 'comp-1',
      transfer_number: 'CO-TRF-2026-27-00001',
      transfer_type: 'inter_site',
      status: 'draft',
      asset_id: 'ast-1',
      source_site_id: 'site-1',
      source_location_id: 'loc-1',
      source_department_id: null,
      source_cost_center_id: null,
      source_custodian_id: null,
      source_custodian_name: null,
      source_status: 'in_stock',
      destination_site_id: 'site-2',
      destination_location_id: 'loc-2',
      destination_department_id: null,
      destination_cost_center_id: null,
      reason: 'Branch setup',
      created_by_id: 'user-1',
      created_at: '2026-11-25T10:00:00Z',
      updated_at: '2026-11-25T10:00:00Z',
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
    },
    {
      id: 'trf-2',
      company_id: 'comp-1',
      transfer_number: 'CO-TRF-2026-27-00002',
      transfer_type: 'relocation',
      status: 'dispatched',
      asset_id: 'ast-2',
      source_site_id: 'site-1',
      source_location_id: 'loc-1',
      source_department_id: null,
      source_cost_center_id: null,
      source_custodian_id: null,
      source_custodian_name: null,
      source_status: 'assigned',
      destination_site_id: 'site-1',
      destination_location_id: 'loc-2',
      destination_department_id: null,
      destination_cost_center_id: null,
      reason: 'Floor move',
      created_by_id: 'user-2',
      created_at: '2026-11-26T10:00:00Z',
      updated_at: '2026-11-26T11:00:00Z',
      approved_by_id: 'user-1',
      approved_at: '2026-11-26T10:30:00Z',
      approval_notes: null,
      dispatched_by_id: 'user-1',
      dispatched_at: '2026-11-26T11:00:00Z',
      dispatch_notes: null,
      carrier_reference: 'CAR-1',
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
    },
  ];

  beforeEach(async () => {
    transferService = jasmine.createSpyObj('AssetTransferService', ['listTransfers']);
    transferService.listTransfers.and.returnValue(of(mockTransfers));

    await TestBed.configureTestingModule({
      imports: [AssetTransfersListComponent],
      providers: [{ provide: AssetTransferService, useValue: transferService }],
    }).compileComponents();

    fixture = TestBed.createComponent(AssetTransfersListComponent);
    component = fixture.componentInstance;
    component.companyId = 'comp-1';
    component.canRead = true;
    component.canManage = true;
    component.sites = [
      { id: 'site-1', company_id: 'comp-1', code: 'HQ', name: 'Headquarters', is_active: true },
      { id: 'site-2', company_id: 'comp-1', code: 'BR', name: 'Branch', is_active: true },
    ];
    fixture.detectChanges();
  });

  it('loads transfers on init and computes status counts', () => {
    expect(transferService.listTransfers).toHaveBeenCalledWith('comp-1', { limit: 100, offset: 0 });
    expect(component.transfers.length).toBe(2);
    expect(component.countByStatus('draft')).toBe(1);
    expect(component.countByStatus('dispatched')).toBe(1);
  });

  it('applies status, type, site, and date filters to API call', () => {
    component.statusFilter = 'dispatched';
    component.typeFilter = 'relocation';
    component.sourceSiteFilter = 'site-1';
    component.destinationSiteFilter = 'site-2';
    component.dateFrom = '2026-11-01';
    component.dateTo = '2026-11-30';
    component.onFilterChange();

    expect(transferService.listTransfers).toHaveBeenCalledWith('comp-1', {
      limit: 100,
      offset: 0,
      status: 'dispatched',
      transfer_type: 'relocation',
      source_site_id: 'site-1',
      destination_site_id: 'site-2',
      date_from: '2026-11-01',
      date_to: '2026-11-30',
    });
  });

  it('blocks API call when date_from > date_to', () => {
    transferService.listTransfers.calls.reset();
    component.dateFrom = '2026-12-10';
    component.dateTo = '2026-11-01';
    component.onFilterChange();

    expect(component.hasInvalidDateRange).toBeTrue();
    expect(component.error).toContain('From date cannot be later than To date');
    expect(transferService.listTransfers).not.toHaveBeenCalled();
  });

  it('hides create button when user lacks asset.assignment.manage', () => {
    component.canManage = false;
    fixture.detectChanges();
    const btn = fixture.nativeElement.querySelector('#btn-create-transfer');
    expect(btn).toBeNull();
  });

  it('emits selectTransfer on view details click', () => {
    spyOn(component.selectTransfer, 'emit');
    const viewBtn = fixture.nativeElement.querySelector('tbody button');
    viewBtn.click();
    expect(component.selectTransfer.emit).toHaveBeenCalled();
  });

  it('displays formatted error on 403/404 responses', () => {
    transferService.listTransfers.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 403, error: { detail: 'Insufficient permission' } }))
    );
    component.loadTransfers();
    fixture.detectChanges();
    expect(component.error).toBe('Insufficient permission');
  });

  it('resets tenant-specific filters and clears old data on companyId switch', () => {
    // Active filters under Company A
    component.statusFilter = 'draft';
    component.typeFilter = 'inter_site';
    component.sourceSiteFilter = 'site-comp-a-uuid';
    component.destinationSiteFilter = 'site-comp-a-dest';
    component.dateFrom = '2026-11-01';
    component.dateTo = '2026-11-30';
    component.searchTerm = 'Branch';
    component.currentPage = 2;

    const compB$ = new Subject<AssetTransfer[]>();
    transferService.listTransfers.calls.reset();
    transferService.listTransfers.and.returnValue(compB$.asObservable());

    // Switch to Company B
    component.companyId = 'comp-2';
    component.ngOnChanges({ companyId: new SimpleChange('comp-1', 'comp-2', false) });

    // All filters and previous tenant records must be cleared immediately while loading
    expect(component.statusFilter).toBe('');
    expect(component.typeFilter).toBe('');
    expect(component.sourceSiteFilter).toBe('');
    expect(component.destinationSiteFilter).toBe('');
    expect(component.dateFrom).toBe('');
    expect(component.dateTo).toBe('');
    expect(component.searchTerm).toBe('');
    expect(component.currentPage).toBe(1);
    expect(component.transfers).toEqual([]);
    expect(component.summaryTransfers).toEqual([]);

    // API call for Company B must not include Company A's site UUID
    expect(transferService.listTransfers).toHaveBeenCalledWith('comp-2', { limit: 100, offset: 0 });

    const compBTransfer: AssetTransfer = { ...mockTransfers[0], id: 'trf-b1', company_id: 'comp-2', transfer_number: 'CB-TRF-001' };
    compB$.next([compBTransfer]);
    compB$.complete();

    expect(component.transfers.length).toBe(1);
    expect(component.transfers[0].id).toBe('trf-b1');
  });

  it('keeps KPI counts independent of active table status filters', () => {
    const allStatuses: AssetTransfer[] = [
      { ...mockTransfers[0], id: 't-draft', status: 'draft' },
      { ...mockTransfers[0], id: 't-pend', status: 'pending_approval' },
      { ...mockTransfers[0], id: 't-appr', status: 'approved' },
      { ...mockTransfers[0], id: 't-disp', status: 'dispatched' },
      { ...mockTransfers[0], id: 't-comp', status: 'completed' },
    ];
    transferService.listTransfers.and.returnValue(of(allStatuses));
    component.loadTransfers(true);

    expect(component.countByStatus('draft')).toBe(1);
    expect(component.countByStatus('pending_approval')).toBe(1);
    expect(component.countByStatus('approved')).toBe(1);
    expect(component.countByStatus('dispatched')).toBe(1);
    expect(component.countByStatus('completed')).toBe(1);

    // Filter table to 'draft' only (backend returns only the 1 draft row)
    transferService.listTransfers.and.returnValue(of([allStatuses[0]]));
    component.selectStatusCard('draft');

    expect(component.transfers.length).toBe(1);
    // KPI counts must NOT drop to 0 for other statuses
    expect(component.summaryTransfers.length).toBe(5);
    expect(component.countByStatus('draft')).toBe(1);
    expect(component.countByStatus('pending_approval')).toBe(1);
    expect(component.countByStatus('approved')).toBe(1);
    expect(component.countByStatus('dispatched')).toBe(1);
    expect(component.countByStatus('completed')).toBe(1);

    // Clearing filter restores full list
    transferService.listTransfers.and.returnValue(of(allStatuses));
    component.resetFilters();
    expect(component.transfers.length).toBe(5);
  });

  it('shows transparent 100-record truncation notice when fetch limit is reached', () => {
    const hundred = Array.from({ length: 100 }, (_, i) => ({
      ...mockTransfers[0],
      id: `trf-${i}`,
      transfer_number: `CO-TRF-${i}`,
    }));
    transferService.listTransfers.and.returnValue(of(hundred));
    component.loadTransfers(true);
    fixture.detectChanges();

    expect(component.isTransferListTruncated).toBeTrue();
    expect(component.isSummaryTruncated).toBeTrue();
    const banner = fixture.nativeElement.querySelector('#transfer-limit-notice');
    expect(banner).not.toBeNull();
    expect(banner.textContent).toContain('latest 100');
    const totalKpi = fixture.nativeElement.querySelector('.kpi-card .kpi-value');
    expect(totalKpi.textContent.trim()).toBe('100+');
  });
});
