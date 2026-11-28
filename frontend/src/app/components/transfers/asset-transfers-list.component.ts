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
import { FormsModule } from '@angular/forms';

import {
  AssetTransfer,
  AssetTransferListFilters,
  AssetTransferService,
  AssetTransferStatus,
  AssetTransferType,
  TRANSFER_STATUS_LABELS,
  TRANSFER_TYPE_LABELS,
  formatTransferError,
} from '../../services/asset-transfer.service';
import { Asset, AssignmentRecipient, CompanyMember, MasterRecord } from '../../services/registry.service';

export type TransferSortField = 'created_at' | 'transfer_number' | 'status';

@Component({
  selector: 'app-asset-transfers-list',
  standalone: true,
  imports: [CommonModule, FormsModule],
  templateUrl: './asset-transfers-list.component.html',
  styleUrls: ['./asset-transfers-list.component.scss'],
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class AssetTransfersListComponent implements OnInit, OnChanges {
  @Input({ required: true }) companyId!: string;
  @Input() canRead = false;
  @Input() canManage = false;
  @Input() assets: Asset[] = [];
  @Input() sites: MasterRecord[] = [];
  @Input() allLocations: MasterRecord[] = [];
  @Input() members: CompanyMember[] = [];
  @Input() recipients: AssignmentRecipient[] = [];
  @Input() assetIdFilter: string | null = null;
  @Input() refreshToken = 0;

  @Output() createTransfer = new EventEmitter<void>();
  @Output() selectTransfer = new EventEmitter<AssetTransfer>();
  @Output() clearAssetFilter = new EventEmitter<void>();

  transfers: AssetTransfer[] = [];
  summaryTransfers: AssetTransfer[] = [];
  loading = false;
  error: string | null = null;
  readonly fetchLimit = 100;

  searchTerm = '';
  statusFilter: AssetTransferStatus | '' = '';
  typeFilter: AssetTransferType | '' = '';
  sourceSiteFilter = '';
  destinationSiteFilter = '';
  dateFrom = '';
  dateTo = '';

  sortField: TransferSortField = 'created_at';
  sortDir: 'asc' | 'desc' = 'desc';
  pageSize = 10;
  currentPage = 1;

  readonly statusOptions: { value: AssetTransferStatus | ''; label: string }[] = [
    { value: '', label: 'All Statuses' },
    { value: 'draft', label: TRANSFER_STATUS_LABELS.draft },
    { value: 'pending_approval', label: TRANSFER_STATUS_LABELS.pending_approval },
    { value: 'approved', label: TRANSFER_STATUS_LABELS.approved },
    { value: 'dispatched', label: TRANSFER_STATUS_LABELS.dispatched },
    { value: 'completed', label: TRANSFER_STATUS_LABELS.completed },
    { value: 'rejected', label: TRANSFER_STATUS_LABELS.rejected },
    { value: 'cancelled', label: TRANSFER_STATUS_LABELS.cancelled },
  ];

  readonly typeOptions: { value: AssetTransferType | ''; label: string }[] = [
    { value: '', label: 'All Types' },
    { value: 'inter_site', label: TRANSFER_TYPE_LABELS.inter_site },
    { value: 'relocation', label: TRANSFER_TYPE_LABELS.relocation },
    { value: 'department_reallocation', label: TRANSFER_TYPE_LABELS.department_reallocation },
  ];

  private requestSeq = 0;
  private summaryRequestSeq = 0;

  constructor(
    private readonly transferService: AssetTransferService,
    private readonly cdr: ChangeDetectorRef
  ) {}

  ngOnInit(): void {
    if (this.companyId && this.canRead) {
      this.loadTransfers(true);
    }
  }

  ngOnChanges(changes: SimpleChanges): void {
    const companyChanged = changes['companyId'] && !changes['companyId'].firstChange;
    const assetFilterChanged = changes['assetIdFilter'] && !changes['assetIdFilter'].firstChange;
    const refreshChanged = changes['refreshToken'] && !changes['refreshToken'].firstChange;

    if (companyChanged) {
      // Clear all tenant-specific filter state and previous tenant records before reloading
      this.statusFilter = '';
      this.typeFilter = '';
      this.sourceSiteFilter = '';
      this.destinationSiteFilter = '';
      this.dateFrom = '';
      this.dateTo = '';
      this.searchTerm = '';
      this.currentPage = 1;
      this.transfers = [];
      this.summaryTransfers = [];
      this.error = null;
      this.requestSeq++;
      this.summaryRequestSeq++;
      if (this.companyId && this.canRead) {
        this.loadTransfers(true);
      }
      return;
    }

    if (assetFilterChanged || refreshChanged) {
      this.currentPage = 1;
      if (this.companyId && this.canRead) {
        this.loadTransfers(true);
      }
    }
  }

  get hasInvalidDateRange(): boolean {
    return !!this.dateFrom && !!this.dateTo && this.dateFrom > this.dateTo;
  }

  get hasActiveServerFilters(): boolean {
    return !!(
      this.statusFilter ||
      this.typeFilter ||
      this.sourceSiteFilter ||
      this.destinationSiteFilter ||
      this.dateFrom ||
      this.dateTo
    );
  }

  get isTransferListTruncated(): boolean {
    return this.transfers.length >= this.fetchLimit;
  }

  get isSummaryTruncated(): boolean {
    return this.summaryTransfers.length >= this.fetchLimit;
  }

  loadSummary(): void {
    if (!this.companyId || !this.canRead) return;
    const reqCompanyId = this.companyId;
    const reqId = ++this.summaryRequestSeq;
    const filters: AssetTransferListFilters = { limit: this.fetchLimit, offset: 0 };
    if (this.assetIdFilter) filters.asset_id = this.assetIdFilter;

    this.transferService.listTransfers(reqCompanyId, filters).subscribe({
      next: (data) => {
        if (reqId !== this.summaryRequestSeq || this.companyId !== reqCompanyId) return;
        this.summaryTransfers = data || [];
        this.cdr.markForCheck();
      },
      error: () => {
        // Keep existing summary state on background KPI refresh error; main table displays errors
      },
    });
  }

  loadTransfers(refreshSummary = false): void {
    if (!this.companyId || !this.canRead) return;
    if (this.hasInvalidDateRange) {
      this.error = 'From date cannot be later than To date.';
      return;
    }

    const reqCompanyId = this.companyId;
    const reqId = ++this.requestSeq;
    const hasFilters = this.hasActiveServerFilters;
    this.loading = true;
    this.error = null;

    if (refreshSummary && hasFilters) {
      this.loadSummary();
    }

    const filters: AssetTransferListFilters = {
      limit: this.fetchLimit,
      offset: 0,
    };
    if (this.assetIdFilter) filters.asset_id = this.assetIdFilter;
    if (this.statusFilter) filters.status = this.statusFilter;
    if (this.typeFilter) filters.transfer_type = this.typeFilter;
    if (this.sourceSiteFilter) filters.source_site_id = this.sourceSiteFilter;
    if (this.destinationSiteFilter) filters.destination_site_id = this.destinationSiteFilter;
    if (this.dateFrom) filters.date_from = this.dateFrom;
    if (this.dateTo) filters.date_to = this.dateTo;

    this.transferService.listTransfers(reqCompanyId, filters).subscribe({
      next: (data) => {
        if (reqId !== this.requestSeq || this.companyId !== reqCompanyId) return;
        this.loading = false;
        this.transfers = data || [];
        // When no table filters are active, reuse this single response for KPI totals (avoids duplicate API call)
        if (!hasFilters) {
          this.summaryTransfers = this.transfers;
        }
        this.cdr.markForCheck();
      },
      error: (err) => {
        if (reqId !== this.requestSeq || this.companyId !== reqCompanyId) return;
        this.loading = false;
        this.error = formatTransferError(err, 'Failed to load asset transfers.');
        this.cdr.markForCheck();
      },
    });
  }

  get filteredTransfers(): AssetTransfer[] {
    const term = this.searchTerm.trim().toLowerCase();
    const list = term
      ? this.transfers.filter((t) => {
          return (
            t.transfer_number.toLowerCase().includes(term) ||
            this.assetLabel(t.asset_id).toLowerCase().includes(term) ||
            (t.reason || '').toLowerCase().includes(term) ||
            this.siteName(t.source_site_id).toLowerCase().includes(term) ||
            this.siteName(t.destination_site_id).toLowerCase().includes(term) ||
            this.userLabel(t.created_by_id).toLowerCase().includes(term)
          );
        })
      : [...this.transfers];

    list.sort((a, b) => {
      const av = a[this.sortField] || '';
      const bv = b[this.sortField] || '';
      const cmp = av < bv ? -1 : av > bv ? 1 : 0;
      return this.sortDir === 'asc' ? cmp : -cmp;
    });
    return list;
  }

  get paginatedTransfers(): AssetTransfer[] {
    const start = (this.currentPage - 1) * this.pageSize;
    return this.filteredTransfers.slice(start, start + this.pageSize);
  }

  get totalPages(): number {
    return Math.max(1, Math.ceil(this.filteredTransfers.length / this.pageSize));
  }

  countByStatus(...statuses: AssetTransferStatus[]): number {
    return this.summaryTransfers.filter((t) => statuses.includes(t.status)).length;
  }

  onFilterChange(): void {
    this.currentPage = 1;
    this.loadTransfers();
  }

  selectStatusCard(status: AssetTransferStatus | ''): void {
    this.statusFilter = status;
    this.onFilterChange();
  }

  resetFilters(): void {
    this.searchTerm = '';
    this.statusFilter = '';
    this.typeFilter = '';
    this.sourceSiteFilter = '';
    this.destinationSiteFilter = '';
    this.dateFrom = '';
    this.dateTo = '';
    this.currentPage = 1;
    if (this.assetIdFilter) {
      this.clearAssetFilter.emit();
    } else {
      this.loadTransfers();
    }
  }

  toggleSort(field: TransferSortField): void {
    if (this.sortField === field) {
      this.sortDir = this.sortDir === 'asc' ? 'desc' : 'asc';
    } else {
      this.sortField = field;
      this.sortDir = field === 'created_at' ? 'desc' : 'asc';
    }
    this.currentPage = 1;
  }

  prevPage(): void {
    if (this.currentPage > 1) this.currentPage--;
  }

  nextPage(): void {
    if (this.currentPage < this.totalPages) this.currentPage++;
  }

  statusLabel(status: AssetTransferStatus): string {
    return TRANSFER_STATUS_LABELS[status] || status;
  }

  typeLabel(type: AssetTransferType): string {
    return TRANSFER_TYPE_LABELS[type] || type;
  }

  assetLabel(assetId: string): string {
    const asset = this.assets.find((a) => a.id === assetId);
    if (!asset) return assetId.slice(0, 8) + '…';
    return asset.model ? `${asset.asset_number} (${asset.model})` : asset.asset_number;
  }

  siteName(siteId: string | null): string {
    if (!siteId) return 'Unassigned';
    return this.sites.find((s) => s.id === siteId)?.name ?? 'Site';
  }

  locationName(locationId: string | null): string {
    if (!locationId) return '';
    return this.allLocations.find((l) => l.id === locationId)?.name ?? '';
  }

  userLabel(userId: string | null): string {
    if (!userId) return '—';
    const m = this.members.find((u) => u.id === userId);
    if (m) return m.email;
    const r = this.recipients.find((u) => u.id === userId);
    if (r) return r.email;
    return userId.slice(0, 8) + '…';
  }

  get filteredAssetBannerLabel(): string {
    return this.assetIdFilter ? this.assetLabel(this.assetIdFilter) : '';
  }
}
