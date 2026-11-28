import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  EventEmitter,
  Input,
  OnChanges,
  OnInit,
  Output,
  SimpleChanges,
} from '@angular/core';

import {
  AssetTransfer,
  AssetTransferService,
  AssetTransferStatus,
  AssetTransferType,
  TRANSFER_STATUS_LABELS,
  TRANSFER_TYPE_LABELS,
  formatTransferError,
} from '../../services/asset-transfer.service';
import { Asset, AssignmentRecipient, CompanyMember, MasterRecord } from '../../services/registry.service';
import { AssetTransferActionModalComponent, TransferActionKind } from './asset-transfer-action-modal.component';
import { AssetTransferFormModalComponent } from './asset-transfer-form-modal.component';

export interface TransferTimelineStep {
  key: string;
  label: string;
  state: 'completed' | 'current' | 'upcoming' | 'terminal';
  timestamp: string | null;
  actorId: string | null;
  detail: string | null;
}

@Component({
  selector: 'app-asset-transfer-detail',
  standalone: true,
  imports: [CommonModule, AssetTransferActionModalComponent, AssetTransferFormModalComponent],
  templateUrl: './asset-transfer-detail.component.html',
  styleUrls: ['./asset-transfer-detail.component.scss'],
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class AssetTransferDetailComponent implements OnInit, OnChanges {
  @Input({ required: true }) companyId!: string;
  @Input({ required: true }) transferId!: string;
  @Input() currentUserId: string | null = null;
  @Input() canRead = false;
  @Input() canManage = false;
  @Input() assets: Asset[] = [];
  @Input() sites: MasterRecord[] = [];
  @Input() allLocations: MasterRecord[] = [];
  @Input() departments: MasterRecord[] = [];
  @Input() costCenters: MasterRecord[] = [];
  @Input() members: CompanyMember[] = [];
  @Input() recipients: AssignmentRecipient[] = [];

  @Output() back = new EventEmitter<void>();
  @Output() transferUpdated = new EventEmitter<AssetTransfer>();
  @Output() openAsset = new EventEmitter<string>();

  transfer: AssetTransfer | null = null;
  loading = false;
  error: string | null = null;
  actionMessage: string | null = null;

  activeModalAction: TransferActionKind | null = null;
  showEditModal = false;

  private requestSeq = 0;

  constructor(
    private readonly transferService: AssetTransferService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  ngOnInit(): void {
    if (this.companyId && this.transferId && this.canRead) {
      this.loadTransfer();
    }
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (
      (changes['companyId'] && !changes['companyId'].firstChange) ||
      (changes['transferId'] && !changes['transferId'].firstChange)
    ) {
      this.actionMessage = null;
      this.activeModalAction = null;
      this.showEditModal = false;
      this.loadTransfer();
    }
  }

  loadTransfer(): void {
    if (!this.companyId || !this.transferId || !this.canRead) return;
    const reqId = ++this.requestSeq;
    this.loading = true;
    this.error = null;

    this.transferService.getTransfer(this.companyId, this.transferId).subscribe({
      next: (data) => {
        if (reqId !== this.requestSeq) return;
        this.loading = false;
        this.transfer = data;
        this.cdr.markForCheck();
      },
      error: (err) => {
        if (reqId !== this.requestSeq) return;
        this.loading = false;
        this.transfer = null;
        this.error = formatTransferError(err, 'Failed to load transfer details.');
        this.cdr.markForCheck();
      },
    });
  }

  get isCreator(): boolean {
    return !!this.transfer && !!this.currentUserId && this.transfer.created_by_id === this.currentUserId;
  }

  get canEditDraft(): boolean {
    return this.transfer?.status === 'draft' && this.canManage;
  }

  get canSubmit(): boolean {
    return this.transfer?.status === 'draft' && this.canManage;
  }

  get canApproveOrReject(): boolean {
    return this.transfer?.status === 'pending_approval' && this.canManage && !this.isCreator;
  }

  get isSelfDecisionBlocked(): boolean {
    return this.transfer?.status === 'pending_approval' && this.canManage && this.isCreator;
  }

  get canCancel(): boolean {
    const s = this.transfer?.status;
    if (!s || !['draft', 'pending_approval', 'approved'].includes(s)) return false;
    return this.canManage || this.isCreator;
  }

  get canDispatch(): boolean {
    return this.transfer?.status === 'approved' && this.canManage;
  }

  get canReceiveOrReturn(): boolean {
    return this.transfer?.status === 'dispatched' && this.canManage;
  }

  get timelineSteps(): TransferTimelineStep[] {
    const t = this.transfer;
    if (!t) return [];

    const order: AssetTransferStatus[] = ['draft', 'pending_approval', 'approved', 'dispatched', 'completed'];
    const currentIdx = order.indexOf(t.status);

    const steps: TransferTimelineStep[] = [
      {
        key: 'draft',
        label: 'Draft Created',
        state: t.status === 'draft' ? 'current' : 'completed',
        timestamp: t.created_at,
        actorId: t.created_by_id,
        detail: null,
      },
      {
        key: 'pending_approval',
        label: 'Pending Approval',
        state:
          t.status === 'pending_approval'
            ? 'current'
            : currentIdx > 1 || t.status === 'rejected'
              ? 'completed'
              : 'upcoming',
        timestamp: null,
        actorId: null,
        detail: null,
      },
      {
        key: 'approved',
        label: 'Approved',
        state:
          t.status === 'approved'
            ? 'current'
            : currentIdx > 2 || !!t.approved_at
              ? 'completed'
              : 'upcoming',
        timestamp: t.approved_at,
        actorId: t.approved_by_id,
        detail: t.approval_notes,
      },
      {
        key: 'dispatched',
        label: 'Dispatched (In Transit)',
        state:
          t.status === 'dispatched'
            ? 'current'
            : currentIdx > 3 || !!t.dispatched_at
              ? 'completed'
              : 'upcoming',
        timestamp: t.dispatched_at,
        actorId: t.dispatched_by_id,
        detail: t.carrier_reference ? `Carrier: ${t.carrier_reference}` : t.dispatch_notes,
      },
      {
        key: 'completed',
        label: t.is_returned_to_source ? 'Returned to Source' : 'Received & Completed',
        state: t.status === 'completed' ? 'completed' : 'upcoming',
        timestamp: t.received_at,
        actorId: t.received_by_id,
        detail: t.received_condition ? `Condition: ${t.received_condition}` : t.receipt_notes,
      },
    ];

    if (t.status === 'rejected') {
      steps.push({
        key: 'rejected',
        label: 'Rejected (Terminal)',
        state: 'terminal',
        timestamp: t.rejected_at,
        actorId: t.rejected_by_id,
        detail: t.rejection_reason,
      });
    } else if (t.status === 'cancelled') {
      steps.push({
        key: 'cancelled',
        label: 'Cancelled (Terminal)',
        state: 'terminal',
        timestamp: t.cancelled_at,
        actorId: t.cancelled_by_id,
        detail: t.cancellation_reason,
      });
    }

    return steps;
  }

  openActionModal(action: TransferActionKind): void {
    this.actionMessage = null;
    this.activeModalAction = action;
  }

  onActionCompleted(result: { transfer: AssetTransfer; message: string }): void {
    this.activeModalAction = null;
    this.transfer = result.transfer;
    this.actionMessage = result.message;
    this.transferUpdated.emit(result.transfer);
    this.loadTransfer();
  }

  onActionConflict(): void {
    this.loadTransfer();
  }

  onDraftUpdated(result: { transfer: AssetTransfer; submitted: boolean }): void {
    this.showEditModal = false;
    this.transfer = result.transfer;
    this.actionMessage = `Draft transfer ${result.transfer.transfer_number} updated.`;
    this.transferUpdated.emit(result.transfer);
    this.loadTransfer();
  }

  statusLabel(status: AssetTransferStatus): string {
    return TRANSFER_STATUS_LABELS[status] || status;
  }

  typeLabel(type: AssetTransferType): string {
    return TRANSFER_TYPE_LABELS[type] || type;
  }

  get assetRecord(): Asset | undefined {
    return this.transfer ? this.assets.find((a) => a.id === this.transfer!.asset_id) : undefined;
  }

  get assetLabel(): string {
    if (!this.transfer) return '';
    const a = this.assetRecord;
    if (!a) return this.transfer.asset_id;
    return a.model ? `${a.asset_number} — ${a.model}` : a.asset_number;
  }

  siteName(id: string | null): string {
    if (!id) return 'Unassigned';
    return this.sites.find((s) => s.id === id)?.name ?? id;
  }

  locationName(id: string | null): string {
    if (!id) return 'Unassigned';
    return this.allLocations.find((l) => l.id === id)?.name ?? id;
  }

  departmentName(id: string | null): string {
    if (!id) return 'None';
    return this.departments.find((d) => d.id === id)?.name ?? id;
  }

  costCenterName(id: string | null): string {
    if (!id) return 'None';
    return this.costCenters.find((c) => c.id === id)?.name ?? id;
  }

  userLabel(id: string | null): string {
    if (!id) return '—';
    const m = this.members.find((u) => u.id === id);
    if (m) return m.email;
    const r = this.recipients.find((u) => u.id === id);
    if (r) return r.email;
    return id;
  }
}
