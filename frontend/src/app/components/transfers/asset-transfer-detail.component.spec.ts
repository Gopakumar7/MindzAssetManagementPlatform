import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of, throwError } from 'rxjs';

import { AssetTransfer, AssetTransferService } from '../../services/asset-transfer.service';
import { RegistryService } from '../../services/registry.service';
import { AssetTransferDetailComponent } from './asset-transfer-detail.component';

describe('AssetTransferDetailComponent', () => {
  let component: AssetTransferDetailComponent;
  let fixture: ComponentFixture<AssetTransferDetailComponent>;
  let transferService: jasmine.SpyObj<AssetTransferService>;
  let registryService: jasmine.SpyObj<RegistryService>;

  const baseTransfer: AssetTransfer = {
    id: 'trf-1',
    company_id: 'comp-1',
    transfer_number: 'CO-TRF-2026-27-00001',
    transfer_type: 'inter_site',
    status: 'draft',
    asset_id: 'ast-1',
    source_site_id: 'site-1',
    source_location_id: 'loc-1',
    source_department_id: 'dept-1',
    source_cost_center_id: 'cc-1',
    source_custodian_id: 'cust-1',
    source_custodian_name: 'Alice',
    source_status: 'assigned',
    destination_site_id: 'site-2',
    destination_location_id: 'loc-2',
    destination_department_id: 'dept-2',
    destination_cost_center_id: 'cc-2',
    reason: 'Branch relocation',
    created_by_id: 'creator-1',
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

  beforeEach(async () => {
    transferService = jasmine.createSpyObj('AssetTransferService', ['getTransfer']);
    registryService = jasmine.createSpyObj('RegistryService', ['listLocations']);
    transferService.getTransfer.and.returnValue(of(baseTransfer));

    await TestBed.configureTestingModule({
      imports: [AssetTransferDetailComponent],
      providers: [
        { provide: AssetTransferService, useValue: transferService },
        { provide: RegistryService, useValue: registryService },
      ],
    }).compileComponents();

    fixture = TestBed.createComponent(AssetTransferDetailComponent);
    component = fixture.componentInstance;
    component.companyId = 'comp-1';
    component.transferId = 'trf-1';
    component.canRead = true;
    component.canManage = true;
    component.currentUserId = 'creator-1';
    fixture.detectChanges();
  });

  it('shows edit, submit, and cancel actions for draft status', () => {
    expect(component.canEditDraft).toBeTrue();
    expect(component.canSubmit).toBeTrue();
    expect(component.canCancel).toBeTrue();
    expect(component.canApproveOrReject).toBeFalse();
    expect(component.canDispatch).toBeFalse();
    expect(component.canReceiveOrReturn).toBeFalse();
  });

  it('blocks creator from approving or rejecting pending_approval (SoD) while allowing independent manager', () => {
    component.transfer = { ...baseTransfer, status: 'pending_approval' };
    component.currentUserId = 'creator-1';
    expect(component.canApproveOrReject).toBeFalse();
    expect(component.isSelfDecisionBlocked).toBeTrue();
    expect(component.canCancel).toBeTrue();

    component.currentUserId = 'approver-2';
    expect(component.canApproveOrReject).toBeTrue();
    expect(component.isSelfDecisionBlocked).toBeFalse();
  });

  it('allows creator without manage permission to cancel own eligible transfer, but blocks non-creator', () => {
    component.canManage = false;
    component.transfer = { ...baseTransfer, status: 'approved' };

    component.currentUserId = 'creator-1';
    expect(component.canCancel).toBeTrue();
    expect(component.canDispatch).toBeFalse();

    component.currentUserId = 'other-user';
    expect(component.canCancel).toBeFalse();
  });

  it('shows dispatch on approved and receive/return on dispatched, and no actions on terminal states', () => {
    component.canManage = true;
    component.transfer = { ...baseTransfer, status: 'approved' };
    expect(component.canDispatch).toBeTrue();
    expect(component.canCancel).toBeTrue();

    component.transfer = { ...baseTransfer, status: 'dispatched' };
    expect(component.canReceiveOrReturn).toBeTrue();
    expect(component.canCancel).toBeFalse();

    for (const terminal of ['completed', 'rejected', 'cancelled'] as const) {
      component.transfer = { ...baseTransfer, status: terminal };
      expect(component.canEditDraft).toBeFalse();
      expect(component.canSubmit).toBeFalse();
      expect(component.canApproveOrReject).toBeFalse();
      expect(component.canDispatch).toBeFalse();
      expect(component.canReceiveOrReturn).toBeFalse();
      expect(component.canCancel).toBeFalse();
    }
  });

  it('emits back and openAsset navigation events', () => {
    spyOn(component.back, 'emit');
    spyOn(component.openAsset, 'emit');
    fixture.nativeElement.querySelector('.detail-topbar button').click();
    expect(component.back.emit).toHaveBeenCalled();

    fixture.nativeElement.querySelector('.link-btn').click();
    expect(component.openAsset.emit).toHaveBeenCalledWith('ast-1');
  });

  it('handles 404 not found cleanly', () => {
    transferService.getTransfer.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 404, error: { detail: 'Asset transfer not found' } }))
    );
    component.loadTransfer();
    expect(component.transfer).toBeNull();
    expect(component.error).toBe('Asset transfer not found');
  });
});
