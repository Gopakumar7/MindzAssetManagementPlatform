import { HttpErrorResponse } from '@angular/common/http';
import { ComponentFixture, TestBed } from '@angular/core/testing';
import { of, Subject, throwError } from 'rxjs';

import { AssetTransfer, AssetTransferService } from '../../services/asset-transfer.service';
import { AssetTransferActionModalComponent } from './asset-transfer-action-modal.component';

describe('AssetTransferActionModalComponent', () => {
  let component: AssetTransferActionModalComponent;
  let fixture: ComponentFixture<AssetTransferActionModalComponent>;
  let transferService: jasmine.SpyObj<AssetTransferService>;

  const transfer = {
    id: 'trf-1',
    company_id: 'comp-1',
    transfer_number: 'CO-TRF-2026-27-00001',
    status: 'pending_approval',
  } as AssetTransfer;

  beforeEach(async () => {
    transferService = jasmine.createSpyObj('AssetTransferService', [
      'submitTransfer',
      'approveTransfer',
      'rejectTransfer',
      'cancelTransfer',
      'dispatchTransfer',
      'receiveTransfer',
    ]);
    transferService.submitTransfer.and.returnValue(of({ ...transfer, status: 'pending_approval' }));
    transferService.approveTransfer.and.returnValue(of({ ...transfer, status: 'approved' }));
    transferService.rejectTransfer.and.returnValue(of({ ...transfer, status: 'rejected' }));
    transferService.cancelTransfer.and.returnValue(of({ ...transfer, status: 'cancelled' }));
    transferService.dispatchTransfer.and.returnValue(of({ ...transfer, status: 'dispatched' }));
    transferService.receiveTransfer.and.returnValue(of({ ...transfer, status: 'completed' }));

    await TestBed.configureTestingModule({
      imports: [AssetTransferActionModalComponent],
      providers: [{ provide: AssetTransferService, useValue: transferService }],
    }).compileComponents();

    fixture = TestBed.createComponent(AssetTransferActionModalComponent);
    component = fixture.componentInstance;
    component.companyId = 'comp-1';
    component.transfer = transfer;
  });

  it('requires non-empty reason for reject and cancel actions', () => {
    component.action = 'reject';
    component.reason = '   ';
    fixture.detectChanges();
    expect(component.isFormValid).toBeFalse();

    component.reason = 'Insufficient justification';
    expect(component.isFormValid).toBeTrue();
    component.onSubmit();
    expect(transferService.rejectTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      rejection_reason: 'Insufficient justification',
    });
  });

  it('executes approve, cancel, dispatch, receive, and return_to_source payloads accurately', () => {
    component.action = 'approve';
    component.notes = 'Approved by IT lead';
    component.onSubmit();
    expect(transferService.approveTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      approval_notes: 'Approved by IT lead',
    });

    component.action = 'cancel';
    component.reason = 'No longer needed';
    component.onSubmit();
    expect(transferService.cancelTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      cancellation_reason: 'No longer needed',
    });

    component.action = 'dispatch';
    component.carrierReference = 'FEDEX-99';
    component.gatePassNumber = 'GP-42';
    component.notes = 'Sealed box';
    component.onSubmit();
    expect(transferService.dispatchTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      dispatch_notes: 'Sealed box',
      carrier_reference: 'FEDEX-99',
      gate_pass_number: 'GP-42',
    });

    component.action = 'receive';
    component.receivedCondition = 'Good';
    component.notes = 'Checked at dock';
    component.onSubmit();
    expect(transferService.receiveTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      receipt_notes: 'Checked at dock',
      received_condition: 'Good',
      is_returned_to_source: false,
    });

    component.action = 'return_to_source';
    component.receivedCondition = 'Damaged';
    component.notes = 'Sent back';
    component.onSubmit();
    expect(transferService.receiveTransfer).toHaveBeenCalledWith('comp-1', 'trf-1', {
      receipt_notes: 'Sent back',
      received_condition: 'Damaged',
      is_returned_to_source: true,
    });
  });

  it('prevents duplicate submissions while in flight', () => {
    const pending$ = new Subject<AssetTransfer>();
    transferService.dispatchTransfer.and.returnValue(pending$.asObservable());

    component.action = 'dispatch';
    component.onSubmit();
    component.onSubmit();

    expect(transferService.dispatchTransfer).toHaveBeenCalledTimes(1);
    pending$.complete();
  });

  it('emits conflict on 409 and shows friendly error on 403', () => {
    spyOn(component.conflict, 'emit');
    transferService.dispatchTransfer.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 409, error: { detail: 'Stale transfer' } }))
    );
    component.action = 'dispatch';
    component.onSubmit();
    expect(component.conflict.emit).toHaveBeenCalled();
    expect(component.error).toBe('Stale transfer');

    transferService.approveTransfer.and.returnValue(
      throwError(() => new HttpErrorResponse({ status: 403, error: { detail: 'Self-approval forbidden' } }))
    );
    component.action = 'approve';
    component.onSubmit();
    expect(component.error).toBe('Self-approval forbidden');
  });
});
