import { CommonModule } from '@angular/common';
import {
  ChangeDetectionStrategy,
  ChangeDetectorRef,
  Component,
  EventEmitter,
  HostListener,
  Input,
  OnInit,
  Output,
} from '@angular/core';
import { FormsModule } from '@angular/forms';

import {
  AssetTransfer,
  AssetTransferCreatePayload,
  AssetTransferService,
  AssetTransferType,
  AssetTransferUpdatePayload,
  TRANSFER_TYPE_LABELS,
  formatTransferError,
} from '../../services/asset-transfer.service';
import { Asset, MasterRecord, RegistryService } from '../../services/registry.service';

@Component({
  selector: 'app-asset-transfer-form-modal',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './asset-transfer-form-modal.component.html',
  styleUrls: ['./asset-transfer-form-modal.component.scss'],
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class AssetTransferFormModalComponent implements OnInit {
  @Input({ required: true }) companyId!: string;
  @Input() assets: Asset[] = [];
  @Input() sites: MasterRecord[] = [];
  @Input() allLocations: MasterRecord[] = [];
  @Input() departments: MasterRecord[] = [];
  @Input() costCenters: MasterRecord[] = [];
  @Input() preselectedAssetId: string | null = null;
  @Input() editingTransfer: AssetTransfer | null = null;
  @Input() assetPoolTotal = 0;

  @Output() saved = new EventEmitter<{ transfer: AssetTransfer; submitted: boolean }>();
  @Output() draftPersisted = new EventEmitter<AssetTransfer>();
  @Output() close = new EventEmitter<void>();

  assetId = '';
  transferType: AssetTransferType = 'inter_site';
  destinationSiteId = '';
  destinationLocationId = '';
  destinationDepartmentId = '';
  destinationCostCenterId = '';
  reason = '';

  siteLocations: MasterRecord[] = [];
  loadingLocations = false;
  submitting = false;
  error: string | null = null;
  partialDraftNotice: string | null = null;
  createdDraftInSession = false;

  private locationReqSeq = 0;

  readonly transferTypes: { value: AssetTransferType; label: string }[] = [
    { value: 'inter_site', label: TRANSFER_TYPE_LABELS.inter_site },
    { value: 'relocation', label: TRANSFER_TYPE_LABELS.relocation },
    { value: 'department_reallocation', label: TRANSFER_TYPE_LABELS.department_reallocation },
  ];

  constructor(
    private readonly transferService: AssetTransferService,
    private readonly registryService: RegistryService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  ngOnInit(): void {
    if (this.editingTransfer) {
      this.assetId = this.editingTransfer.asset_id;
      this.transferType = this.editingTransfer.transfer_type;
      this.destinationSiteId = this.editingTransfer.destination_site_id;
      this.destinationLocationId = this.editingTransfer.destination_location_id;
      this.destinationDepartmentId = this.editingTransfer.destination_department_id || '';
      this.destinationCostCenterId = this.editingTransfer.destination_cost_center_id || '';
      this.reason = this.editingTransfer.reason;
      this.loadLocationsForSite(this.destinationSiteId, true);
    } else if (this.preselectedAssetId) {
      this.assetId = this.preselectedAssetId;
      this.prefillFromSelectedAsset();
    }
  }

  @HostListener('keydown.escape', ['$event'])
  onEscape(event?: Event): void {
    if (event) event.stopPropagation();
    if (!this.submitting) this.onClose();
  }

  get isEditMode(): boolean {
    return !!this.editingTransfer;
  }

  get eligibleAssets(): Asset[] {
    return this.assets.filter((a) => a.status === 'in_stock' || a.status === 'assigned');
  }

  get ineligibleAssetCount(): number {
    return this.assets.length - this.eligibleAssets.length;
  }

  get activeSites(): MasterRecord[] {
    return this.sites.filter((s) => s.is_active);
  }

  get activeDepartments(): MasterRecord[] {
    return this.departments.filter((d) => d.is_active);
  }

  get activeCostCenters(): MasterRecord[] {
    return this.costCenters.filter((c) => c.is_active);
  }

  get selectedAsset(): Asset | undefined {
    return this.assets.find((a) => a.id === this.assetId);
  }

  onAssetChange(): void {
    this.error = null;
    this.prefillFromSelectedAsset();
  }

  private prefillFromSelectedAsset(): void {
    const asset = this.selectedAsset;
    if (!asset) return;
    if (this.transferType === 'relocation' || this.transferType === 'department_reallocation') {
      if (asset.site_id && !this.destinationSiteId) {
        this.destinationSiteId = asset.site_id;
        this.loadLocationsForSite(asset.site_id, false);
      }
    }
  }

  onSiteChange(siteId: string): void {
    this.destinationSiteId = siteId;
    this.destinationLocationId = '';
    this.error = null;
    this.loadLocationsForSite(siteId, false);
  }

  get isAssetPoolTruncated(): boolean {
    return this.assetPoolTotal > this.assets.length || this.assets.length >= 100;
  }

  private loadLocationsForSite(siteId: string, preserveSelection: boolean): void {
    const reqSeq = ++this.locationReqSeq;
    if (!siteId) {
      this.loadingLocations = false;
      this.siteLocations = [];
      return;
    }
    const cached = this.allLocations.filter((l) => l.site_id === siteId && l.is_active);
    if (cached.length > 0) {
      this.loadingLocations = false;
      this.siteLocations = cached;
      if (!preserveSelection && !cached.some((l) => l.id === this.destinationLocationId)) {
        this.destinationLocationId = '';
      }
      return;
    }
    this.loadingLocations = true;
    this.siteLocations = [];
    this.registryService.listLocations(this.companyId, siteId).subscribe({
      next: (locs) => {
        if (reqSeq !== this.locationReqSeq || this.destinationSiteId !== siteId) return;
        this.loadingLocations = false;
        this.siteLocations = (locs || []).filter((l) => l.is_active);
        if (!preserveSelection && !this.siteLocations.some((l) => l.id === this.destinationLocationId)) {
          this.destinationLocationId = '';
        }
        this.cdr.markForCheck();
      },
      error: () => {
        if (reqSeq !== this.locationReqSeq || this.destinationSiteId !== siteId) return;
        this.loadingLocations = false;
        this.siteLocations = [];
        this.cdr.markForCheck();
      },
    });
  }

  get validationError(): string | null {
    if (!this.isEditMode && !this.assetId) {
      return 'Please select an eligible asset.';
    }
    if (!this.destinationSiteId) {
      return 'Destination site is required.';
    }
    if (!this.destinationLocationId) {
      return 'Destination location is required.';
    }
    if (this.reason.trim().length === 0) {
      return 'Transfer reason is required.';
    }

    const sourceSiteId = this.editingTransfer
      ? this.editingTransfer.source_site_id
      : this.selectedAsset?.site_id ?? null;
    const sourceLocationId = this.editingTransfer
      ? this.editingTransfer.source_location_id
      : this.selectedAsset?.location_id ?? null;
    const sourceDeptId = this.editingTransfer
      ? this.editingTransfer.source_department_id
      : this.selectedAsset?.responsible_department_id ?? null;
    const sourceCostCenterId = this.editingTransfer
      ? this.editingTransfer.source_cost_center_id
      : this.selectedAsset?.cost_center_id ?? null;

    if (this.transferType === 'inter_site' && sourceSiteId && this.destinationSiteId === sourceSiteId) {
      return 'Inter-site transfer requires a destination site different from the current asset site.';
    }
    if (
      this.transferType === 'relocation' &&
      sourceSiteId &&
      sourceLocationId &&
      this.destinationSiteId === sourceSiteId &&
      this.destinationLocationId === sourceLocationId
    ) {
      return 'Relocation requires a destination location different from the current asset location.';
    }
    if (this.transferType === 'department_reallocation') {
      const destDept = this.destinationDepartmentId || null;
      const destCc = this.destinationCostCenterId || null;
      if (destDept === sourceDeptId && destCc === sourceCostCenterId) {
        return 'Department reallocation requires a different destination department or cost centre.';
      }
    }
    return null;
  }

  get canSubmitForm(): boolean {
    return !this.submitting && !this.validationError;
  }

  saveDraft(): void {
    this.submitInternal(false);
  }

  saveAndSubmit(): void {
    this.submitInternal(true);
  }

  private submitInternal(andSubmitForApproval: boolean): void {
    if (this.submitting) return;
    const clientErr = this.validationError;
    if (clientErr) {
      this.error = clientErr;
      return;
    }

    this.submitting = true;
    this.error = null;

    if (this.editingTransfer) {
      const existing = this.editingTransfer;
      if (andSubmitForApproval) {
        this.transferService.submitTransfer(this.companyId, existing.id, {}).subscribe({
          next: (submittedTransfer) => {
            this.submitting = false;
            this.partialDraftNotice = null;
            this.cdr.markForCheck();
            this.saved.emit({ transfer: submittedTransfer, submitted: true });
          },
          error: (err) => {
            this.submitting = false;
            this.partialDraftNotice = `Draft ${existing.transfer_number} is saved, but submission for approval failed. You may retry submission or update the draft.`;
            this.error = formatTransferError(err, 'Failed to submit transfer for approval.');
            this.cdr.markForCheck();
          },
        });
        return;
      }

      const payload: AssetTransferUpdatePayload = {
        transfer_type: this.transferType,
        destination_site_id: this.destinationSiteId,
        destination_location_id: this.destinationLocationId,
        destination_department_id: this.destinationDepartmentId || null,
        destination_cost_center_id: this.destinationCostCenterId || null,
        reason: this.reason.trim(),
      };
      this.transferService.updateTransfer(this.companyId, existing.id, payload).subscribe({
        next: (updated) => {
          this.submitting = false;
          this.editingTransfer = updated;
          this.partialDraftNotice = null;
          this.cdr.markForCheck();
          this.saved.emit({ transfer: updated, submitted: false });
        },
        error: (err) => {
          this.submitting = false;
          this.error = formatTransferError(err, 'Failed to update transfer draft.');
          this.cdr.markForCheck();
        },
      });
      return;
    }

    const createPayload: AssetTransferCreatePayload = {
      asset_id: this.assetId,
      transfer_type: this.transferType,
      destination_site_id: this.destinationSiteId,
      destination_location_id: this.destinationLocationId,
      destination_department_id: this.destinationDepartmentId || null,
      destination_cost_center_id: this.destinationCostCenterId || null,
      reason: this.reason.trim(),
    };

    this.transferService.createTransfer(this.companyId, createPayload).subscribe({
      next: (created) => {
        if (!andSubmitForApproval) {
          this.submitting = false;
          this.cdr.markForCheck();
          this.saved.emit({ transfer: created, submitted: false });
          return;
        }

        // Draft is now persisted: transition modal to existing-transfer mode before submitting
        // so any submission failure never recreates a duplicate draft on retry.
        this.editingTransfer = created;
        this.createdDraftInSession = true;
        this.draftPersisted.emit(created);

        this.transferService.submitTransfer(this.companyId, created.id, {}).subscribe({
          next: (submittedTransfer) => {
            this.submitting = false;
            this.partialDraftNotice = null;
            this.cdr.markForCheck();
            this.saved.emit({ transfer: submittedTransfer, submitted: true });
          },
          error: (submitErr) => {
            this.submitting = false;
            this.partialDraftNotice = `Draft ${created.transfer_number} was created and saved, but submission for approval failed. You can retry submission without recreating the draft, or edit the draft below.`;
            this.error = formatTransferError(submitErr, 'Failed to submit draft for approval.');
            this.cdr.markForCheck();
          },
        });
      },
      error: (err) => {
        this.submitting = false;
        this.error = formatTransferError(err, 'Failed to create asset transfer.');
        this.cdr.markForCheck();
      },
    });
  }

  siteName(id: string | null | undefined): string {
    if (!id) return 'Unassigned';
    return this.sites.find((s) => s.id === id)?.name ?? id;
  }

  locationName(id: string | null | undefined): string {
    if (!id) return 'Unassigned';
    return this.allLocations.find((l) => l.id === id)?.name ?? id;
  }

  departmentName(id: string | null | undefined): string {
    if (!id) return 'None';
    return this.departments.find((d) => d.id === id)?.name ?? id;
  }

  costCenterName(id: string | null | undefined): string {
    if (!id) return 'None';
    return this.costCenters.find((c) => c.id === id)?.name ?? id;
  }

  onClose(): void {
    if (this.submitting) return;
    this.close.emit();
  }
}
