import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  EventEmitter,
  HostListener,
  Input,
  Output,
} from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Observable } from 'rxjs';

import {
  AssetTransfer,
  AssetTransferService,
  formatTransferError,
} from '../../services/asset-transfer.service';

export type TransferActionKind =
  | 'submit'
  | 'approve'
  | 'reject'
  | 'cancel'
  | 'dispatch'
  | 'receive'
  | 'return_to_source';

@Component({
  selector: 'app-asset-transfer-action-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './asset-transfer-action-modal.component.html',
  styleUrls: ['./asset-transfer-action-modal.component.scss'],
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class AssetTransferActionModalComponent {
  @Input({ required: true }) companyId!: string;
  @Input({ required: true }) transfer!: AssetTransfer;
  @Input({ required: true }) action!: TransferActionKind;
  @Input() assetLabel = '';

  @Output() completed = new EventEmitter<{ transfer: AssetTransfer; message: string }>();
  @Output() conflict = new EventEmitter<void>();
  @Output() close = new EventEmitter<void>();

  reason = '';
  notes = '';
  carrierReference = '';
  gatePassNumber = '';
  receivedCondition = '';

  submitting = false;
  error: string | null = null;

  constructor(
    private readonly transferService: AssetTransferService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  @HostListener('keydown.escape', ['$event'])
  onEscape(event?: Event): void {
    if (event) event.stopPropagation();
    if (!this.submitting) this.onClose();
  }

  get title(): string {
    switch (this.action) {
      case 'submit':
        return 'Submit Transfer for Approval';
      case 'approve':
        return 'Approve Asset Transfer';
      case 'reject':
        return 'Reject Asset Transfer';
      case 'cancel':
        return 'Cancel Asset Transfer';
      case 'dispatch':
        return 'Dispatch Asset Transfer';
      case 'receive':
        return 'Receive Asset at Destination';
      case 'return_to_source':
        return 'Return Asset to Source';
    }
  }

  get confirmLabel(): string {
    if (this.submitting) return 'Processing…';
    switch (this.action) {
      case 'submit':
        return 'Submit for Approval';
      case 'approve':
        return 'Confirm Approval';
      case 'reject':
        return 'Confirm Rejection';
      case 'cancel':
        return 'Confirm Cancellation';
      case 'dispatch':
        return 'Confirm Dispatch';
      case 'receive':
        return 'Confirm Receipt';
      case 'return_to_source':
        return 'Confirm Return to Source';
    }
  }

  get isDangerAction(): boolean {
    return this.action === 'reject' || this.action === 'cancel';
  }

  get requiresReason(): boolean {
    return this.action === 'reject' || this.action === 'cancel';
  }

  get reasonLabel(): string {
    return this.action === 'reject' ? 'Rejection Reason' : 'Cancellation Reason';
  }

  get isFormValid(): boolean {
    if (this.submitting) return false;
    if (this.requiresReason && this.reason.trim().length === 0) return false;
    return true;
  }

  onSubmit(): void {
    if (!this.isFormValid) return;

    this.submitting = true;
    this.error = null;

    let request$: Observable<AssetTransfer>;
    let successMsg = '';

    switch (this.action) {
      case 'submit':
        request$ = this.transferService.submitTransfer(this.companyId, this.transfer.id, {
          notes: this.notes.trim() || null,
        });
        successMsg = `Transfer ${this.transfer.transfer_number} submitted for approval.`;
        break;
      case 'approve':
        request$ = this.transferService.approveTransfer(this.companyId, this.transfer.id, {
          approval_notes: this.notes.trim() || null,
        });
        successMsg = `Transfer ${this.transfer.transfer_number} approved and ready for dispatch.`;
        break;
      case 'reject':
        request$ = this.transferService.rejectTransfer(this.companyId, this.transfer.id, {
          rejection_reason: this.reason.trim(),
        });
        successMsg = `Transfer ${this.transfer.transfer_number} rejected.`;
        break;
      case 'cancel':
        request$ = this.transferService.cancelTransfer(this.companyId, this.transfer.id, {
          cancellation_reason: this.reason.trim(),
        });
        successMsg = `Transfer ${this.transfer.transfer_number} cancelled.`;
        break;
      case 'dispatch':
        request$ = this.transferService.dispatchTransfer(this.companyId, this.transfer.id, {
          dispatch_notes: this.notes.trim() || null,
          carrier_reference: this.carrierReference.trim() || null,
          gate_pass_number: this.gatePassNumber.trim() || null,
        });
        successMsg = `Transfer ${this.transfer.transfer_number} dispatched. Asset status is now In Transit.`;
        break;
      case 'receive':
        request$ = this.transferService.receiveTransfer(this.companyId, this.transfer.id, {
          receipt_notes: this.notes.trim() || null,
          received_condition: this.receivedCondition.trim() || null,
          is_returned_to_source: false,
        });
        successMsg = `Transfer ${this.transfer.transfer_number} received at destination. Asset is now In Stock.`;
        break;
      case 'return_to_source':
        request$ = this.transferService.receiveTransfer(this.companyId, this.transfer.id, {
          receipt_notes: this.notes.trim() || null,
          received_condition: this.receivedCondition.trim() || null,
          is_returned_to_source: true,
        });
        successMsg = `Transfer ${this.transfer.transfer_number} returned to source. Asset restored to In Stock.`;
        break;
    }

    request$.subscribe({
      next: (updated) => {
        this.submitting = false;
        this.cdr.markForCheck();
        this.completed.emit({ transfer: updated, message: successMsg });
      },
      error: (err) => {
        this.submitting = false;
        this.error = formatTransferError(err, `Failed to execute ${this.action} action.`);
        if (err?.status === 409) {
          this.conflict.emit();
        }
        this.cdr.markForCheck();
      },
    });
  }

  onClose(): void {
    if (this.submitting) return;
    this.close.emit();
  }
}
