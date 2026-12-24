import { CommonModule } from '@angular/common';
import { ChangeDetectionStrategy, Component, HostListener, OnInit, inject } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { forkJoin, of } from 'rxjs';
import { catchError } from 'rxjs/operators';

import { AuthService } from '../../services/auth.service';
import { BookContextService } from '../../services/book-context.service';
import {
  AccountingPeriod,
  AuditEventItem,
  BasisCorrectionListItem,
  BasisCorrectionResponse,
  BookFinancialAssetItem,
  DepreciationRun,
  DepreciationRunPreview,
  FinanceWorkspaceService,
  LegalRecastListItem,
  LegalRecastResponse,
  WdvRateRevisionResponse,
} from '../../services/finance-workspace.service';
import {
  AssetBook,
  AssetDepreciationEntry,
  AssetDepreciationReportItem,
  AssetFinancial,
  Company,
  DepreciationScheduleItem,
  FinancialDashboardMetric,
  RegistryService,
} from '../../services/registry.service';

export type FinanceTab =
  | 'overview'
  | 'register'
  | 'runs'
  | 'periods'
  | 'controls'
  | 'audit';

export type HfsFilterMode = 'all' | 'suspended' | 'active';

export interface EnrichedBookAsset extends BookFinancialAssetItem {
  asset_name: string;
  category_name: string;
  site_name: string | null;
  useful_life_months: number | null;
  residual_value: string | null;
  depreciation_start_date: string | null;
  currency: string;
}

export interface ConfirmDialogState {
  title: string;
  message: string;
  irreversibleWarning: string;
  confirmLabel: string;
  severity: 'warning' | 'danger';
  requireAcknowledgement: boolean;
  acknowledged: boolean;
  requireReason: boolean;
  reasonLabel: string;
  reasonPlaceholder: string;
  reason: string;
  requireAuditRef: boolean;
  auditRef: string;
  action: () => void;
}

const FINANCIAL_AUDIT_ENTITY_TYPES = new Set([
  'AssetBook',
  'AssetFinancial',
  'AssetDepreciationEntry',
  'DepreciationRun',
  'DepreciationRunItem',
  'AccountingPeriod',
  'AssetCategoryFinancialPolicy',
  'AssetDisposal',
  'LegalReopeningAuthorization',
  'AssetFinancialBasisCorrectionApproval',
]);

@Component({
  selector: 'app-finance-workspace',
  standalone: true,
  imports: [CommonModule, FormsModule, RouterLink],
  templateUrl: './finance-workspace.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
})
export class FinanceWorkspaceComponent implements OnInit {
  private readonly auth = inject(AuthService);
  private readonly registry = inject(RegistryService);
  private readonly financeApi = inject(FinanceWorkspaceService);
  readonly bookContext = inject(BookContextService);

  companies: Company[] = [];
  companyId = '';

  activeTab: FinanceTab = 'overview';

  loading = false;
  submitting = false;
  errorMessage = '';
  successMessage = '';

  // Overview & Dashboard
  dashboardMetric: FinancialDashboardMetric | null = null;

  // Fixed Asset Register
  registerLoading = false;
  allBookAssets: EnrichedBookAsset[] = [];
  registerAssets: EnrichedBookAsset[] = [];
  hfsSuspendedTotal = 0;
  hfsFilter: HfsFilterMode = 'all';
  methodFilter = 'all';
  statusFilter = 'all';
  searchQuery = '';

  // Monotonic sequence guards against stale/out-of-order async responses (REV-HIGH-10, RG-HIGH-06)
  private contextSeq = 0;
  private companyReqSeq = 0;
  private overviewReqSeq = 0;
  private registerReqSeq = 0;
  private detailReqSeq = 0;
  private runsReqSeq = 0;
  private inspectRunReqSeq = 0;
  private previewRunReqSeq = 0;
  private periodsReqSeq = 0;
  private allPeriodsReqSeq = 0;
  private recastsReqSeq = 0;
  private auditReqSeq = 0;
  private lastFocusedElement: HTMLElement | null = null;

  // Selected Asset Financial Detail & Ledger Drawer
  selectedAsset: EnrichedBookAsset | null = null;
  assetDetailLoading = false;
  selectedAssetFinancial: AssetFinancial | null = null;
  selectedAssetEntries: AssetDepreciationEntry[] = [];
  selectedAssetSchedule: DepreciationScheduleItem[] = [];
  selectedAssetBasisCorrections: BasisCorrectionListItem[] = [];
  assetDetailSubTab: 'ledger' | 'schedule' | 'actions' = 'ledger';

  // HFS Suspend Form
  hfsSuspendDate = new Date().toISOString().slice(0, 10);
  hfsSuspendReason = '';

  // WDV Prospective Revision Form (REV-CRIT-07: accept string | number | null safely)
  wdvRateInput: string | number | null = null;
  wdvLifeInput: string | number | null = null;
  wdvResidualInput: string | number | null = null;
  wdvChangeReason = '';
  lastWdvRevisionResult: WdvRateRevisionResponse | null = null;

  // AD-15 Basis Correction Form
  basisReason = '';
  basisCost: string | number | null = null;
  basisResidual: string | number | null = null;
  basisUsefulLife: string | number | null = null;
  basisMethod = '';
  basisApprovalIdInput = '';
  lastBasisCorrectionResult: BasisCorrectionResponse | null = null;

  // Depreciation Runs
  runsLoading = false;
  depreciationRuns: DepreciationRun[] = [];
  runStatusFilter = '';
  runPeriodInput = new Date().toISOString().slice(0, 7);
  runNotesInput = '';
  runPreview: DepreciationRunPreview | null = null;
  selectedRun: DepreciationRun | null = null;
  selectedRunLoading = false;

  // Accounting Periods
  periodsLoading = false;
  allBookPeriods: AccountingPeriod[] = [];
  periods: AccountingPeriod[] = [];
  periodFyFilter = '';
  periodStatusFilter = '';
  generateFyYear = new Date().getFullYear();

  // Legal Recast Controls
  legalRecastsLoading = false;
  legalRecasts: LegalRecastListItem[] = [];
  recastSection = 'companies_act_sec_131';
  recastTribunal = '';
  recastOrderRef = '';
  recastOrderDate = new Date().toISOString().slice(0, 10);
  recastBoardRef = '';
  recastAuditorRef = '';
  recastLookbackFy: string | number | null = 1;
  recastAssetId = '';
  recastPeriodId = '';
  recastDeltaAmount: string | number | null = null;
  recastAuthIdInput = '';
  lastLegalRecastResult: LegalRecastResponse | null = null;

  // Audit Trail
  auditLoading = false;
  auditEvents: AuditEventItem[] = [];
  auditActionFilter = '';
  auditFinancialOnly = true;
  expandedAuditId: string | null = null;

  private _confirmDialog: ConfirmDialogState | null = null;

  get confirmDialog(): ConfirmDialogState | null {
    return this._confirmDialog;
  }

  set confirmDialog(state: ConfirmDialogState | null) {
    if (state !== null && this._confirmDialog === null && typeof document !== 'undefined' && document.activeElement instanceof HTMLElement) {
      this.lastFocusedElement = document.activeElement;
    }
    this._confirmDialog = state;
    if (state !== null && typeof document !== 'undefined') {
      setTimeout(() => {
        document.getElementById('fw-confirm-dialog')?.focus();
      }, 0);
    }
  }

  ngOnInit(): void {
    this.auth.loadCurrentUser().subscribe({
      next: () => this.loadCompanies(),
      error: () => {
        this.errorMessage = 'Unable to load current user context.';
      },
    });
  }

  @HostListener('document:keydown.escape')
  onEscapeKey(): void {
    if (this.confirmDialog) {
      if (!this.submitting) {
        this.closeConfirmDialog();
      }
    } else if (this.selectedAsset) {
      this.closeAssetDetail();
    }
  }

  private readonly tabOrder: readonly FinanceTab[] = [
    'overview',
    'register',
    'runs',
    'periods',
    'controls',
    'audit',
  ];

  onTabKeydown(event: KeyboardEvent): void {
    const idx = this.tabOrder.indexOf(this.activeTab);
    if (idx < 0) return;
    let nextIdx = idx;
    if (event.key === 'ArrowRight') nextIdx = (idx + 1) % this.tabOrder.length;
    else if (event.key === 'ArrowLeft') nextIdx = (idx - 1 + this.tabOrder.length) % this.tabOrder.length;
    else if (event.key === 'Home') nextIdx = 0;
    else if (event.key === 'End') nextIdx = this.tabOrder.length - 1;
    else return;
    event.preventDefault();
    const nextTab = this.tabOrder[nextIdx];
    this.setTab(nextTab);
    if (typeof document !== 'undefined') {
      document.getElementById(`tab-${nextTab}`)?.focus();
    }
  }

  private toTrimmedDecimal(value: string | number | null | undefined): string {
    if (value === null || value === undefined) return '';
    return String(value).trim();
  }

  private isValidDecimalString(value: string): boolean {
    return /^-?\d+(\.\d+)?$/.test(value);
  }

  get hfsSuspendedCount(): number {
    return this.hfsSuspendedTotal;
  }

  get reversedEntryIds(): Set<string> {
    const ids = new Set<string>();
    for (const entry of this.selectedAssetEntries) {
      if (entry.reverses_entry_id) {
        ids.add(entry.reverses_entry_id);
      }
    }
    return ids;
  }

  get currentUserId(): string | null {
    return this.auth.currentUser()?.id ?? null;
  }

  get lifoTopReversibleEntryId(): string | null {
    if (!this.can('finance.depreciation.reverse')) return null;
    if (
      this.selectedAssetFinancial?.financial_status === 'disposed' ||
      this.selectedAsset?.financial_status === 'disposed'
    ) {
      return null;
    }
    const revIds = this.reversedEntryIds;
    const candidates = this.selectedAssetEntries.filter((entry) => {
      const entryType = entry.entry_type ?? 'normal';
      return (
        (entryType === 'normal' || entryType === 'catch_up') &&
        !revIds.has(entry.id) &&
        Number(entry.depreciation_amount) > 0
      );
    });
    if (candidates.length === 0) return null;

    // Match backend LIFO ordering: (period_start_date, period_end_date, normal > catch_up, ledger_sequence) DESC
    candidates.sort((a, b) => {
      const startCmp = (b.period_start_date ?? '').localeCompare(a.period_start_date ?? '');
      if (startCmp !== 0) return startCmp;
      const endCmp = (b.period_end_date ?? '').localeCompare(a.period_end_date ?? '');
      if (endCmp !== 0) return endCmp;
      const typeRankA = (a.entry_type ?? 'normal') === 'normal' ? 2 : 1;
      const typeRankB = (b.entry_type ?? 'normal') === 'normal' ? 2 : 1;
      if (typeRankB !== typeRankA) return typeRankB - typeRankA;
      return (b.ledger_sequence ?? 0) - (a.ledger_sequence ?? 0);
    });

    const top = candidates[0];
    // RGR-P2-01: Fail-closed against unfiltered book periods (never fail-open when empty or filtered)
    if (this.allBookPeriods.length === 0) {
      return null;
    }
    const matchingPeriod = this.allBookPeriods.find((p) => p.period === top.period);
    if (!matchingPeriod || matchingPeriod.status !== 'open') {
      return null;
    }
    return top.id;
  }

  isEntryReversible(entry: AssetDepreciationEntry): boolean {
    return this.lifoTopReversibleEntryId === entry.id;
  }

  requiresExceptionAcknowledgement(run: DepreciationRun): boolean {
    return (run.has_terminal_review_items || run.error_count > 0) && !run.exception_acknowledged_by_id;
  }

  isRunMaker(run: DepreciationRun): boolean {
    const uid = this.currentUserId;
    return Boolean(uid && run.created_by_id && run.created_by_id === uid);
  }

  canAcknowledgeRunExceptions(run: DepreciationRun): boolean {
    return (
      (run.status === 'validated' || run.status === 'approved') &&
      this.can('finance.depreciation.approve') &&
      this.requiresExceptionAcknowledgement(run) &&
      !this.isRunMaker(run)
    );
  }

  canApproveRun(run: DepreciationRun): boolean {
    return run.status === 'validated' && this.can('finance.depreciation.approve') && !this.isRunMaker(run);
  }

  canPostRun(run: DepreciationRun): boolean {
    return (
      run.status === 'approved' &&
      this.can('finance.depreciation.post') &&
      !this.requiresExceptionAcknowledgement(run)
    );
  }

  isHardLockRequester(period: AccountingPeriod): boolean {
    const uid = this.currentUserId;
    return Boolean(uid && period.hard_lock_requested_by_id && period.hard_lock_requested_by_id === uid);
  }

  canApproveHardLock(period: AccountingPeriod): boolean {
    return (
      period.status === 'closed' &&
      Boolean(period.hard_lock_requested_by_id) &&
      this.can('finance.period.hard_lock') &&
      !this.isHardLockRequester(period)
    );
  }

  isBasisCorrectionMaker(): boolean {
    const uid = this.currentUserId;
    const id = this.basisApprovalIdInput.trim();
    if (!uid || !id) return false;
    const item = this.selectedAssetBasisCorrections.find((b) => b.id === id);
    return Boolean(item && item.requested_by_id === uid);
  }

  canApproveBasisCorrection(): boolean {
    return this.can('finance.book.manage') && !this.isBasisCorrectionMaker();
  }

  isLegalRecastMaker(): boolean {
    const uid = this.currentUserId;
    const id = this.recastAuthIdInput.trim();
    if (!uid || !id) return false;
    const item = this.legalRecasts.find((lr) => lr.id === id);
    return Boolean(item && item.requested_by_id === uid);
  }

  canApproveLegalRecast(): boolean {
    return this.can('finance.legal_recast.approve') && !this.isLegalRecastMaker();
  }

  get selectedBookId(): string {
    return this.bookContext.selectedBookId() ?? '';
  }

  get selectedBook(): AssetBook | null {
    return this.bookContext.selectedBook();
  }

  get assetBooks(): AssetBook[] {
    return this.bookContext.books();
  }

  get activeCompany(): Company | null {
    return this.companies.find((c) => c.id === this.companyId) ?? null;
  }

  get filteredRegisterAssets(): EnrichedBookAsset[] {
    const q = this.searchQuery.trim().toLowerCase();
    return this.registerAssets.filter((item) => {
      if (this.methodFilter !== 'all' && item.depreciation_method !== this.methodFilter) {
        return false;
      }
      if (this.statusFilter !== 'all' && item.financial_status !== this.statusFilter) {
        return false;
      }
      if (q) {
        const hay = `${item.asset_number} ${item.asset_name} ${item.category_name} ${item.hfs_reason ?? ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  get activeHfsDisclaimer(): string | null {
    const match = this.allBookAssets.find((a) => a.hfs_depreciation_suspended && a.framework_disclaimer)
      ?? this.registerAssets.find((a) => a.hfs_depreciation_suspended && a.framework_disclaimer);
    return match?.framework_disclaimer ?? null;
  }

  get openPeriods(): AccountingPeriod[] {
    return this.allBookPeriods.filter((p) => p.status === 'open');
  }

  get filteredAuditEvents(): AuditEventItem[] {
    if (!this.auditFinancialOnly) return this.auditEvents;
    return this.auditEvents.filter(
      (ev) =>
        FINANCIAL_AUDIT_ENTITY_TYPES.has(ev.entity_type) ||
        ev.action.includes('depreciation') ||
        ev.action.includes('period') ||
        ev.action.includes('book') ||
        ev.action.includes('hfs') ||
        ev.action.includes('recast') ||
        ev.action.includes('wdv') ||
        ev.action.includes('basis_correction')
    );
  }

  can(permission: string): boolean {
    if (!this.companyId) return false;
    return this.auth.permissions(this.companyId).has(permission);
  }

  private extractError(err: unknown, fallback: string): string {
    const e = err as { status?: number; error?: { detail?: string | Array<{ msg?: string }> } };
    if (e?.status === 403 || e?.status === 404) {
      const detail = typeof e?.error?.detail === 'string' ? e.error.detail : undefined;
      if (detail && detail.toLowerCase().includes('book')) {
        this.bookContext.handleBookAccessError(e.status, detail);
      }
    }
    if (typeof e?.error?.detail === 'string') {
      return e.error.detail;
    }
    if (Array.isArray(e?.error?.detail) && e.error.detail.length > 0) {
      return e.error.detail.map((d) => d.msg ?? 'Validation error').join('; ');
    }
    return fallback;
  }

  clearMessages(): void {
    this.errorMessage = '';
    this.successMessage = '';
  }

  // --- Company & Explicit Book Context ---

  loadCompanies(): void {
    this.loading = true;
    this.registry.companies().subscribe({
      next: (companies) => {
        this.companies = companies;
        this.loading = false;
        const existingCompanyId = this.bookContext.companyId();
        const initialCompany =
          companies.find((c) => c.id === existingCompanyId) ?? companies[0] ?? null;
        if (initialCompany) {
          this.selectCompany(initialCompany.id);
        }
      },
      error: (err) => {
        this.loading = false;
        this.errorMessage = this.extractError(err, 'Failed to load companies.');
      },
    });
  }

  selectCompany(nextCompanyId: string): void {
    this.clearMessages();
    const compReq = ++this.companyReqSeq;
    this.companyId = nextCompanyId;
    this.resetBookScopedState();
    const ctx = this.contextSeq;
    if (!nextCompanyId) {
      this.bookContext.reset();
      return;
    }
    if (!this.can('finance.read')) {
      this.bookContext.reset();
      return;
    }
    this.bookContext.loadBooksForCompany(nextCompanyId).subscribe({
      next: () => {
        if (compReq !== this.companyReqSeq || ctx !== this.contextSeq || this.companyId !== nextCompanyId) {
          return;
        }
        // Never auto-select a book; if user already had an explicit valid selection for this company, load it.
        const explicitBookId = this.bookContext.resolveExplicitBookId(nextCompanyId);
        if (explicitBookId) {
          this.loadActiveBookData();
        }
      },
    });
  }

  selectBook(bookId: string): void {
    this.clearMessages();
    this.resetBookScopedState();
    const ok = this.bookContext.selectBook(bookId || null);
    if (ok) {
      this.loadActiveBookData();
    }
  }

  private resetBookScopedState(): void {
    this.contextSeq++;
    this._confirmDialog = null;
    // RGR-P1-02: Reset submitting and all 7 book-scoped loading flags so superseded in-flight calls never deadlock the UI
    this.submitting = false;
    this.registerLoading = false;
    this.assetDetailLoading = false;
    this.runsLoading = false;
    this.selectedRunLoading = false;
    this.periodsLoading = false;
    this.legalRecastsLoading = false;
    this.auditLoading = false;
    this.dashboardMetric = null;
    this.allBookAssets = [];
    this.registerAssets = [];
    this.hfsSuspendedTotal = 0;
    this.hfsFilter = 'all';
    this.methodFilter = 'all';
    this.statusFilter = 'all';
    this.searchQuery = '';
    this.selectedAsset = null;
    this.selectedAssetFinancial = null;
    this.selectedAssetEntries = [];
    this.selectedAssetSchedule = [];
    this.selectedAssetBasisCorrections = [];
    this.depreciationRuns = [];
    this.runStatusFilter = '';
    this.runPreview = null;
    this.selectedRun = null;
    this.allBookPeriods = [];
    this.periods = [];
    this.periodFyFilter = '';
    this.periodStatusFilter = '';
    this.legalRecasts = [];
    this.recastAssetId = '';
    this.recastPeriodId = '';
    this.recastAuthIdInput = '';
    this.recastDeltaAmount = null;
    this.basisApprovalIdInput = '';
    this.basisReason = '';
    this.basisCost = null;
    this.basisResidual = null;
    this.basisUsefulLife = null;
    this.basisMethod = '';
    this.wdvRateInput = null;
    this.wdvLifeInput = null;
    this.wdvResidualInput = null;
    this.wdvChangeReason = '';
    this.auditEvents = [];
    this.lastLegalRecastResult = null;
    this.lastBasisCorrectionResult = null;
    this.lastWdvRevisionResult = null;
  }

  setTab(tab: FinanceTab): void {
    this.clearMessages();
    this.activeTab = tab;
    if (tab === 'audit') {
      this.loadAuditTrail();
      return;
    }
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    if (tab === 'overview') this.loadOverviewData(bookId);
    if (tab === 'register') this.loadRegisterData(bookId);
    if (tab === 'runs') {
      this.loadRunsData(bookId);
      this.loadPeriodsData(bookId);
    }
    if (tab === 'periods') this.loadPeriodsData(bookId);
    if (tab === 'controls') {
      this.loadPeriodsData(bookId);
      this.loadLegalRecastsData(bookId);
    }
  }

  loadActiveBookData(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.loadOverviewData(bookId);
    this.loadRegisterData(bookId);
    this.loadPeriodsData(bookId);
    this.loadRunsData(bookId);
    if (this.activeTab === 'controls') {
      this.loadLegalRecastsData(bookId);
    }
    if (this.activeTab === 'audit') {
      this.loadAuditTrail();
    }
  }

  // --- Overview ---

  loadOverviewData(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.overviewReqSeq;
    const cid = this.companyId;
    this.registry.getFinancialDashboard(cid, bookId).subscribe({
      next: (metric) => {
        if (ctx !== this.contextSeq || req !== this.overviewReqSeq) return;
        this.dashboardMetric = metric;
      },
      error: (err) => {
        if (ctx !== this.contextSeq || req !== this.overviewReqSeq) return;
        this.errorMessage = this.extractError(err, 'Unable to load financial dashboard metrics.');
      },
    });
  }

  // --- Fixed Asset Register & HFS ---

  onHfsFilterChange(mode: HfsFilterMode): void {
    this.hfsFilter = mode;
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (bookId) {
      this.loadRegisterData(bookId);
    }
  }

  loadRegisterData(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.registerReqSeq;
    const cid = this.companyId;
    this.registerLoading = true;
    const hfsParam =
      this.hfsFilter === 'suspended'
        ? { hfs_suspended: true }
        : this.hfsFilter === 'active'
          ? { hfs_suspended: false }
          : {};

    forkJoin({
      assets: this.financeApi.listBookFinancialAssets(cid, bookId, hfsParam),
      report: this.registry
        .reportAssetDepreciation(cid, bookId)
        .pipe(catchError(() => of([] as AssetDepreciationReportItem[]))),
    }).subscribe({
      next: ({ assets, report }) => {
        if (ctx !== this.contextSeq || req !== this.registerReqSeq) return;
        const reportByAssetId = new Map<string, AssetDepreciationReportItem>();
        for (const r of report) {
          reportByAssetId.set(r.asset_id, r);
        }
        const bookCurrency = this.selectedBook?.currency ?? 'INR';
        const enriched = assets.map((a) => {
          const rep = reportByAssetId.get(a.asset_id);
          return {
            ...a,
            asset_name: rep?.asset_name ?? a.asset_number,
            category_name: rep?.category_name ?? '—',
            site_name: rep?.site_name ?? null,
            useful_life_months: rep?.useful_life_months ?? null,
            residual_value: rep ? String(rep.residual_value) : null,
            depreciation_start_date: rep?.depreciation_start_date ?? null,
            currency: rep?.currency ?? bookCurrency,
          };
        });
        this.registerAssets = enriched;
        // REV-MED-07: Only update unfiltered book inventory & HFS KPI total when unfiltered
        if (this.hfsFilter === 'all') {
          this.allBookAssets = enriched;
          this.hfsSuspendedTotal = enriched.filter((a) => a.hfs_depreciation_suspended).length;
        }
        this.registerLoading = false;
      },
      error: (err) => {
        if (ctx !== this.contextSeq || req !== this.registerReqSeq) return;
        this.registerLoading = false;
        this.errorMessage = this.extractError(err, 'Unable to load book-scoped fixed asset register.');
      },
    });
  }

  openAssetDetail(asset: EnrichedBookAsset): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    const ctx = this.contextSeq;
    const req = ++this.detailReqSeq;
    const cid = this.companyId;
    this.clearMessages();
    this.selectedAsset = asset;
    this.assetDetailSubTab = 'ledger';
    this.assetDetailLoading = true;
    this.lastWdvRevisionResult = null;
    this.lastBasisCorrectionResult = null;

    forkJoin({
      financial: this.registry.getAssetFinancial(cid, bookId, asset.asset_id),
      entries: this.registry.listDepreciationEntries(cid, bookId, asset.asset_id),
      schedule: this.registry
        .getDepreciationSchedule(cid, bookId, asset.asset_id)
        .pipe(catchError(() => of([] as DepreciationScheduleItem[]))),
      basisCorrections: this.financeApi
        .listBasisCorrections(cid, bookId, asset.asset_id)
        .pipe(catchError(() => of([] as BasisCorrectionListItem[]))),
    }).subscribe({
      next: ({ financial, entries, schedule, basisCorrections }) => {
        if (ctx !== this.contextSeq || req !== this.detailReqSeq) return;
        this.selectedAssetFinancial = financial;
        this.selectedAssetEntries = entries;
        this.selectedAssetSchedule = schedule;
        this.selectedAssetBasisCorrections = basisCorrections;
        this.assetDetailLoading = false;
      },
      error: (err) => {
        if (ctx !== this.contextSeq || req !== this.detailReqSeq) return;
        this.assetDetailLoading = false;
        this.errorMessage = this.extractError(err, 'Unable to load asset financial detail.');
      },
    });
  }

  closeAssetDetail(): void {
    this.detailReqSeq++;
    this.selectedAsset = null;
    this.selectedAssetFinancial = null;
    this.selectedAssetEntries = [];
    this.selectedAssetSchedule = [];
    this.selectedAssetBasisCorrections = [];
  }

  promptReverseEntry(entry: AssetDepreciationEntry): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.selectedAsset) return;
    this.confirmDialog = {
      title: 'Reverse Posted Depreciation Entry',
      message: `Reverse period ${entry.period} depreciation of ${this.formatMoney(entry.depreciation_amount, this.selectedBook?.currency)} for asset ${this.selectedAsset.asset_number}.`,
      irreversibleWarning:
        'This action posts a permanent compensating negative ledger entry. Posted ledger entries are immutable and cannot be deleted or edited.',
      confirmLabel: 'Post Reversal Entry',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: true,
      reasonLabel: 'Reversal reason (required for audit trail)',
      reasonPlaceholder: 'Explain why this depreciation entry is being reversed',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const reason = this.confirmDialog?.reason.trim() ?? '';
        const key = this.financeApi.generateIdempotencyKey('rev');
        this.submitting = true;
        this.financeApi
          .reverseDepreciationEntry(this.companyId, bookId, entry.id, reason, key)
          .subscribe({
            next: (res) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.successMessage = `Reversal entry posted for ${res.period} (amount ${res.depreciation_amount}, seq #${res.ledger_sequence}).`;
              if (this.selectedAsset) this.openAssetDetail(this.selectedAsset);
              this.loadRegisterData(bookId);
              this.loadOverviewData(bookId);
            },
            error: (err) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.errorMessage = this.extractError(err, 'Failed to reverse depreciation entry.');
            },
          });
      },
    };
  }

  promptSuspendAssetHfs(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.selectedAsset) return;
    const reason = this.hfsSuspendReason.trim();
    if (!this.hfsSuspendDate || !reason) {
      this.errorMessage = 'Classification date and reason are required to suspend depreciation for Held-for-Sale.';
      return;
    }
    const asset = this.selectedAsset;
    this.confirmDialog = {
      title: 'Suspend Asset Depreciation (Held for Sale)',
      message: `Classify asset ${asset.asset_number} as Held-for-Sale effective ${this.hfsSuspendDate}.`,
      irreversibleWarning:
        'Depreciation will cease prospectively under Ind AS 105 / AS 10(R). Prior posted depreciation entries remain immutable.',
      confirmLabel: 'Confirm HFS Suspension',
      severity: 'warning',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        this.submitting = true;
        this.financeApi
          .suspendAssetHfs(this.companyId, bookId, asset.asset_id, {
            hfs_classification_date: this.hfsSuspendDate,
            reason,
          })
          .subscribe({
            next: () => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.hfsSuspendReason = '';
              this.successMessage = `Asset ${asset.asset_number} marked as HFS suspended effective ${this.hfsSuspendDate}.`;
              this.loadRegisterData(bookId);
              this.openAssetDetail({ ...asset, hfs_depreciation_suspended: true, hfs_classification_date: this.hfsSuspendDate, hfs_reason: reason });
            },
            error: (err) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.errorMessage = this.extractError(err, 'Failed to suspend asset as Held-for-Sale.');
            },
          });
      },
    };
  }

  submitWdvRateRevision(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.selectedAsset) return;
    const rateStr = this.toTrimmedDecimal(this.wdvRateInput);
    const residualStr = this.toTrimmedDecimal(this.wdvResidualInput);
    const lifeStr = this.toTrimmedDecimal(this.wdvLifeInput);
    if (!rateStr || !this.isValidDecimalString(rateStr) || Number(rateStr) <= 0 || Number(rateStr) > 100) {
      this.errorMessage = 'Enter a valid WDV annual rate between 0 and 100.';
      return;
    }
    if (residualStr && (!this.isValidDecimalString(residualStr) || Number(residualStr) < 0)) {
      this.errorMessage = 'Residual value must be a non-negative number.';
      return;
    }
    if (lifeStr && (!/^\d+$/.test(lifeStr) || Number(lifeStr) < 1)) {
      this.errorMessage = 'Useful life months must be a positive integer.';
      return;
    }
    if (!this.wdvChangeReason.trim()) {
      this.errorMessage = 'Change reason is required for WDV rate revision.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .reviseAssetWdvRate(this.companyId, bookId, this.selectedAsset.asset_id, {
        wdv_annual_rate: rateStr,
        useful_life_months: lifeStr ? Number(lifeStr) : undefined,
        residual_value: residualStr || undefined,
        change_reason: this.wdvChangeReason.trim(),
      })
      .subscribe({
        next: (res) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.lastWdvRevisionResult = res;
          this.wdvChangeReason = '';
          this.successMessage = `WDV annual rate revised prospectively to ${res.wdv_annual_rate}% (estimate_revision).`;
          if (this.selectedAsset) this.openAssetDetail(this.selectedAsset);
        },
        error: (err) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Failed to revise WDV annual rate.');
        },
      });
  }

  submitBasisCorrectionRequest(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.selectedAsset) return;
    const costStr = this.toTrimmedDecimal(this.basisCost);
    const residualStr = this.toTrimmedDecimal(this.basisResidual);
    const lifeStr = this.toTrimmedDecimal(this.basisUsefulLife);
    if (!this.basisReason.trim()) {
      this.errorMessage = 'Correction reason is required for AD-15 basis correction.';
      return;
    }
    if (costStr && (!this.isValidDecimalString(costStr) || Number(costStr) <= 0)) {
      this.errorMessage = 'Capitalised cost must be a positive number.';
      return;
    }
    if (residualStr && (!this.isValidDecimalString(residualStr) || Number(residualStr) < 0)) {
      this.errorMessage = 'Residual value must be a non-negative number.';
      return;
    }
    if (lifeStr && (!/^\d+$/.test(lifeStr) || Number(lifeStr) < 1)) {
      this.errorMessage = 'Useful life months must be a positive integer.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .requestBasisCorrection(this.companyId, bookId, this.selectedAsset.asset_id, {
        correction_reason: this.basisReason.trim(),
        capitalised_cost: costStr || undefined,
        residual_value: residualStr || undefined,
        useful_life_months: lifeStr ? Number(lifeStr) : undefined,
        depreciation_method: this.basisMethod || undefined,
      })
      .subscribe({
        next: (res) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.lastBasisCorrectionResult = res;
          this.basisApprovalIdInput = res.id;
          this.basisReason = '';
          this.successMessage = `AD-15 basis correction requested (Approval ID: ${res.id}). Awaiting checker approval.`;
          if (this.selectedAsset) this.openAssetDetail(this.selectedAsset);
        },
        error: (err) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Failed to request AD-15 basis correction.');
        },
      });
  }

  approveBasisCorrectionById(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    const approvalId = this.basisApprovalIdInput.trim();
    if (!bookId || !this.selectedAsset || !approvalId) {
      this.errorMessage = 'Enter a valid Basis Correction Approval ID.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .approveBasisCorrection(this.companyId, bookId, this.selectedAsset.asset_id, approvalId)
      .subscribe({
        next: (res) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.lastBasisCorrectionResult = res;
          this.successMessage = `Basis correction ${res.id} approved (status: ${res.status}).`;
        },
        error: (err) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Failed to approve basis correction.');
        },
      });
  }

  promptExecuteBasisCorrection(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    const approvalId = this.basisApprovalIdInput.trim();
    if (!bookId || !this.selectedAsset || !approvalId) {
      this.errorMessage = 'Enter a valid Basis Correction Approval ID.';
      return;
    }
    const asset = this.selectedAsset;
    this.confirmDialog = {
      title: 'Execute Approved AD-15 Basis Correction',
      message: `Execute approved basis correction ${approvalId} on asset ${asset.asset_number}.`,
      irreversibleWarning:
        'Execution consumes the single-use approval token and updates the financial basis with full audit trail logging.',
      confirmLabel: 'Execute Basis Correction',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const key = this.financeApi.generateIdempotencyKey('basis');
        this.submitting = true;
        this.financeApi
          .executeBasisCorrection(this.companyId, bookId, asset.asset_id, approvalId, key)
          .subscribe({
            next: (res) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.lastBasisCorrectionResult = res;
              this.successMessage = `AD-15 basis correction executed. Updated NBV: ${res.current_book_value}.`;
              this.openAssetDetail(asset);
              this.loadRegisterData(bookId);
            },
            error: (err) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.errorMessage = this.extractError(err, 'Failed to execute basis correction.');
            },
          });
      },
    };
  }

  // --- Depreciation Runs ---

  loadRunsData(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.runsReqSeq;
    this.runsLoading = true;
    this.financeApi
      .listDepreciationRuns(this.companyId, bookId, {
        status: this.runStatusFilter || undefined,
      })
      .subscribe({
        next: (runs) => {
          if (ctx !== this.contextSeq || req !== this.runsReqSeq) return;
          this.depreciationRuns = runs;
          this.runsLoading = false;
        },
        error: (err) => {
          if (ctx !== this.contextSeq || req !== this.runsReqSeq) return;
          this.runsLoading = false;
          this.errorMessage = this.extractError(err, 'Unable to load depreciation runs.');
        },
      });
  }

  previewRun(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.runPeriodInput.trim()) {
      this.errorMessage = 'Select a valid accounting period (YYYY-MM) before previewing.';
      return;
    }
    const ctx = this.contextSeq;
    const req = ++this.previewRunReqSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .previewDepreciationRun(this.companyId, bookId, {
        period: this.runPeriodInput.trim(),
        notes: this.runNotesInput.trim() || undefined,
      })
      .subscribe({
        next: (preview) => {
          if (ctx !== this.contextSeq || req !== this.previewRunReqSeq) return;
          this.submitting = false;
          this.runPreview = preview;
          this.successMessage = `Dry-run preview ready for ${preview.period}: ${preview.eligible_count} eligible, total ${this.formatMoney(preview.total_depreciation_amount, preview.currency)}.`;
        },
        error: (err) => {
          if (ctx !== this.contextSeq || req !== this.previewRunReqSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Unable to preview depreciation run.');
        },
      });
  }

  createDraftRun(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.runPeriodInput.trim()) {
      this.errorMessage = 'Select a valid accounting period (YYYY-MM) before creating a draft run.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    const key = this.financeApi.generateIdempotencyKey('run-create');
    this.financeApi
      .createDepreciationRun(
        this.companyId,
        bookId,
        {
          period: this.runPeriodInput.trim(),
          notes: this.runNotesInput.trim() || undefined,
        },
        key
      )
      .subscribe({
        next: (run) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.selectedRun = run;
          this.runPreview = null;
          this.successMessage = `Draft depreciation run ${run.run_number} created for ${run.period}.`;
          this.loadRunsData(bookId);
        },
        error: (err) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Unable to create draft depreciation run.');
        },
      });
  }

  inspectRun(runId: string): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    const ctx = this.contextSeq;
    const req = ++this.inspectRunReqSeq;
    this.clearMessages();
    this.selectedRunLoading = true;
    this.financeApi.getDepreciationRun(this.companyId, bookId, runId).subscribe({
      next: (run) => {
        if (ctx !== this.contextSeq || req !== this.inspectRunReqSeq) return;
        this.selectedRun = run;
        this.selectedRunLoading = false;
      },
      error: (err) => {
        if (ctx !== this.contextSeq || req !== this.inspectRunReqSeq) return;
        this.selectedRunLoading = false;
        this.errorMessage = this.extractError(err, 'Unable to inspect depreciation run.');
      },
    });
  }

  promptAcknowledgeExceptions(run: DepreciationRun): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Acknowledge Run Exceptions — ${run.run_number}`,
      message: `Record formal controller acknowledgement for catch-up or terminal review exceptions in run ${run.run_number} (${run.period}).`,
      irreversibleWarning:
        'Acknowledgement is permanently recorded in the run audit trail and unblocks maker-checker approval.',
      confirmLabel: 'Acknowledge Exceptions',
      severity: 'warning',
      requireAcknowledgement: false,
      acknowledged: true,
      requireReason: true,
      reasonLabel: 'Exception acknowledgement justification',
      reasonPlaceholder: 'Document review of catch-up / terminal true-up items',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const reason = this.confirmDialog?.reason.trim() ?? '';
        this.submitting = true;
        this.financeApi.acknowledgeRunExceptions(this.companyId, bookId, run.id, reason).subscribe({
          next: (updated) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Exceptions acknowledged on run ${updated.run_number}.`;
            this.loadRunsData(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to acknowledge run exceptions.');
          },
        });
      },
    };
  }

  approveRun(run: DepreciationRun): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi.approveDepreciationRun(this.companyId, bookId, run.id).subscribe({
      next: (updated) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.selectedRun = updated;
        this.successMessage = `Depreciation run ${updated.run_number} approved for posting.`;
        this.loadRunsData(bookId);
      },
      error: (err) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.errorMessage = this.extractError(err, 'Failed to approve depreciation run.');
      },
    });
  }

  promptPostRun(run: DepreciationRun): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Post Depreciation Run ${run.run_number} to Ledger`,
      message: `Post ${run.eligible_count} asset depreciation entries totaling ${this.formatMoney(run.total_depreciation_amount, run.currency)} for period ${run.period}.`,
      irreversibleWarning:
        'Posting creates immutable, append-only depreciation ledger entries. Posted entries cannot be edited or deleted; any subsequent correction requires formal compensating reversals.',
      confirmLabel: 'Confirm & Post to Ledger',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const key = this.financeApi.generateIdempotencyKey('run-post');
        this.submitting = true;
        this.financeApi.postDepreciationRun(this.companyId, bookId, run.id, key).subscribe({
          next: (updated) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Run ${updated.run_number} posted: ${updated.posted_count} entries committed to ledger.`;
            this.loadRunsData(bookId);
            this.loadRegisterData(bookId);
            this.loadOverviewData(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to post depreciation run.');
          },
        });
      },
    };
  }

  promptCancelRun(run: DepreciationRun): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Cancel Depreciation Run ${run.run_number}`,
      message: `Cancel unposted depreciation run ${run.run_number} for period ${run.period}.`,
      irreversibleWarning: 'Cancelled runs cannot be reopened; a new draft run must be created if needed.',
      confirmLabel: 'Cancel Run',
      severity: 'warning',
      requireAcknowledgement: false,
      acknowledged: true,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        this.submitting = true;
        this.financeApi.cancelDepreciationRun(this.companyId, bookId, run.id).subscribe({
          next: (updated) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Depreciation run ${updated.run_number} cancelled.`;
            this.loadRunsData(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to cancel depreciation run.');
          },
        });
      },
    };
  }

  // --- Accounting Periods ---

  loadPeriodsData(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.periodsReqSeq;
    const isUnfiltered = !this.periodFyFilter.trim() && !this.periodStatusFilter;
    // W5REV-MED-01: coordinate allBookPeriods writes under a single monotonic counter (allPeriodsReqSeq)
    const allReq = isUnfiltered ? ++this.allPeriodsReqSeq : 0;
    this.periodsLoading = true;
    this.financeApi
      .listAccountingPeriods(this.companyId, bookId, {
        fiscal_year_label: this.periodFyFilter.trim() || undefined,
        status: this.periodStatusFilter || undefined,
      })
      .subscribe({
        next: (periods) => {
          if (ctx !== this.contextSeq || req !== this.periodsReqSeq) return;
          this.periods = periods;
          if (isUnfiltered && allReq === this.allPeriodsReqSeq) {
            this.allBookPeriods = periods;
          }
          this.periodsLoading = false;
          const firstOpen = periods.find((p) => p.status === 'open');
          if (firstOpen && !this.runPeriodInput) {
            this.runPeriodInput = firstOpen.period;
          }
        },
        error: (err) => {
          if (ctx !== this.contextSeq || req !== this.periodsReqSeq) return;
          if (isUnfiltered && allReq === this.allPeriodsReqSeq) {
            this.allBookPeriods = [];
          }
          this.periodsLoading = false;
          this.errorMessage = this.extractError(err, 'Unable to load accounting periods.');
        },
      });
  }

  private refreshAllBookPeriods(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.allPeriodsReqSeq;
    this.financeApi.listAccountingPeriods(this.companyId, bookId, {}).subscribe({
      next: (periods) => {
        if (ctx !== this.contextSeq || req !== this.allPeriodsReqSeq) return;
        this.allBookPeriods = periods;
      },
      error: () => {
        if (ctx !== this.contextSeq || req !== this.allPeriodsReqSeq) return;
        // W5REV-MED-01: true fail-closed on refresh error — clear stale cache so closed periods cannot appear open
        this.allBookPeriods = [];
      },
    });
  }

  private refreshPeriodsAfterMutation(bookId: string): void {
    const isFiltered = Boolean(this.periodFyFilter.trim() || this.periodStatusFilter);
    this.loadPeriodsData(bookId);
    if (isFiltered) {
      this.refreshAllBookPeriods(bookId);
    }
  }

  generateFiscalYear(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.generateFyYear) return;
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi.generateFiscalYearPeriods(this.companyId, bookId, Number(this.generateFyYear)).subscribe({
      next: (created) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.successMessage = `Generated ${created.length} accounting periods for FY starting ${this.generateFyYear}.`;
        this.refreshPeriodsAfterMutation(bookId);
      },
      error: (err) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.errorMessage = this.extractError(err, 'Unable to generate fiscal year periods.');
      },
    });
  }

  promptClosePeriod(period: AccountingPeriod): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Close Accounting Period ${period.period}`,
      message: `Close period ${period.period} (${period.start_date} to ${period.end_date}) in book ${this.selectedBook?.book_code ?? ''}.`,
      irreversibleWarning:
        'Closing prevents new depreciation postings or adjustments in this period until formally reopened.',
      confirmLabel: 'Close Period',
      severity: 'warning',
      requireAcknowledgement: false,
      acknowledged: true,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        this.submitting = true;
        this.financeApi.closeAccountingPeriod(this.companyId, bookId, period.id).subscribe({
          next: () => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} closed.`;
            this.refreshPeriodsAfterMutation(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to close accounting period.');
          },
        });
      },
    };
  }

  promptReopenPeriod(period: AccountingPeriod): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Reopen Closed Period ${period.period}`,
      message: `Reopen closed period ${period.period} (${period.fiscal_year_label}).`,
      irreversibleWarning: 'Reopening is audited and requires a documented controller reason.',
      confirmLabel: 'Reopen Period',
      severity: 'warning',
      requireAcknowledgement: false,
      acknowledged: true,
      requireReason: true,
      reasonLabel: 'Reopen reason (required)',
      reasonPlaceholder: 'Explain why this period must be reopened',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const reason = this.confirmDialog?.reason.trim() ?? '';
        this.submitting = true;
        this.financeApi.reopenAccountingPeriod(this.companyId, bookId, period.id, reason).subscribe({
          next: () => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} reopened.`;
            this.refreshPeriodsAfterMutation(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to reopen accounting period.');
          },
        });
      },
    };
  }

  promptRequestHardLock(period: AccountingPeriod): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Request Permanent Hard Lock — ${period.period}`,
      message: `Initiate two-step hard-lock request for closed period ${period.period}.`,
      irreversibleWarning:
        'Once approved by a second checker, a hard-locked period cannot be reopened through normal controls; only a statutory Legal Recast authorization can post adjustments.',
      confirmLabel: 'Submit Hard-Lock Request',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: true,
      reasonLabel: 'Hard-lock reason (required)',
      reasonPlaceholder: 'e.g., Statutory audit sign-off completed',
      reason: '',
      requireAuditRef: true,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const reason = this.confirmDialog?.reason.trim() ?? '';
        const auditRef = this.confirmDialog?.auditRef.trim() ?? '';
        this.submitting = true;
        this.financeApi
          .requestPeriodHardLock(this.companyId, bookId, period.id, {
            reason,
            audit_issue_reference: auditRef,
          })
          .subscribe({
            next: () => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.successMessage = `Hard-lock requested for period ${period.period}. Awaiting independent checker approval.`;
              this.refreshPeriodsAfterMutation(bookId);
            },
            error: (err) => {
              if (ctx !== this.contextSeq) return;
              this.submitting = false;
              this.closeConfirmDialog();
              this.errorMessage = this.extractError(err, 'Failed to request period hard lock.');
            },
          });
      },
    };
  }

  promptApproveHardLock(period: AccountingPeriod): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.confirmDialog = {
      title: `Approve Permanent Hard Lock — ${period.period}`,
      message: `Approve and permanently hard-lock accounting period ${period.period}.`,
      irreversibleWarning:
        'THIS ACTION IS PERMANENT AND IRREVERSIBLE. The period will be frozen at the database trigger layer. Standard reopen will be permanently disabled.',
      confirmLabel: 'Approve & Hard-Lock Period',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        this.submitting = true;
        this.financeApi.approvePeriodHardLock(this.companyId, bookId, period.id).subscribe({
          next: () => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} is now permanently hard-locked.`;
            this.refreshPeriodsAfterMutation(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to approve period hard lock.');
          },
        });
      },
    };
  }

  // --- Legal Recast Controls ---

  loadLegalRecastsData(bookId: string): void {
    const ctx = this.contextSeq;
    const req = ++this.recastsReqSeq;
    this.legalRecastsLoading = true;
    this.financeApi.listLegalRecasts(this.companyId, bookId).subscribe({
      next: (rows) => {
        if (ctx !== this.contextSeq || req !== this.recastsReqSeq) return;
        this.legalRecasts = rows;
        this.legalRecastsLoading = false;
      },
      error: () => {
        if (ctx !== this.contextSeq || req !== this.recastsReqSeq) return;
        this.legalRecasts = [];
        this.legalRecastsLoading = false;
      },
    });
  }

  submitLegalRecastRequest(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    const deltaStr = this.toTrimmedDecimal(this.recastDeltaAmount);
    const lookbackStr = this.toTrimmedDecimal(this.recastLookbackFy);
    if (
      !this.recastTribunal.trim() ||
      !this.recastOrderRef.trim() ||
      !this.recastBoardRef.trim() ||
      !this.recastAuditorRef.trim() ||
      !this.recastAssetId.trim() ||
      !this.recastPeriodId.trim() ||
      !deltaStr
    ) {
      this.errorMessage = 'All statutory order metadata fields and at least one recast line item are required.';
      return;
    }
    if (!this.isValidDecimalString(deltaStr) || Number(deltaStr) === 0) {
      this.errorMessage = 'Delta depreciation amount must be a valid non-zero number.';
      return;
    }
    if (!/^\d+$/.test(lookbackStr) || Number(lookbackStr) < 1 || Number(lookbackStr) > 8) {
      this.errorMessage = 'Lookback financial years must be an integer between 1 and 8.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .requestLegalRecast(this.companyId, bookId, {
        statutory_section: this.recastSection,
        tribunal_or_court_name: this.recastTribunal.trim(),
        order_reference_number: this.recastOrderRef.trim(),
        order_date: this.recastOrderDate,
        board_resolution_reference: this.recastBoardRef.trim(),
        statutory_auditor_acknowledgement_ref: this.recastAuditorRef.trim(),
        lookback_fy_count: Number(lookbackStr),
        items: [
          {
            asset_id: this.recastAssetId.trim(),
            accounting_period_id: this.recastPeriodId.trim(),
            delta_amount: deltaStr,
          },
        ],
      })
      .subscribe({
        next: (res) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.lastLegalRecastResult = res;
          this.recastAuthIdInput = res.id;
          this.successMessage = `Legal recast authorization requested (ID: ${res.id}, status: ${res.status}).`;
          this.loadLegalRecastsData(bookId);
        },
        error: (err) => {
          if (ctx !== this.contextSeq) return;
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Failed to request legal recast authorization.');
        },
      });
  }

  approveLegalRecastById(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    const authId = this.recastAuthIdInput.trim();
    if (!bookId || !authId) {
      this.errorMessage = 'Enter a Legal Recast Authorization ID.';
      return;
    }
    const ctx = this.contextSeq;
    this.clearMessages();
    this.submitting = true;
    this.financeApi.approveLegalRecast(this.companyId, bookId, authId).subscribe({
      next: (res) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.lastLegalRecastResult = res;
        this.successMessage = `Legal recast ${res.id} approved (expires: ${res.expires_at ?? 'N/A'}).`;
      },
      error: (err) => {
        if (ctx !== this.contextSeq) return;
        this.submitting = false;
        this.errorMessage = this.extractError(err, 'Failed to approve legal recast authorization.');
      },
    });
  }

  promptExecuteLegalRecast(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    const authId = this.recastAuthIdInput.trim();
    if (!bookId || !authId) {
      this.errorMessage = 'Enter a Legal Recast Authorization ID.';
      return;
    }
    this.confirmDialog = {
      title: 'Execute Statutory Legal Recast',
      message: `Execute approved legal recast authorization ${authId}.`,
      irreversibleWarning:
        'IRREVERSIBLE STATUTORY ACTION: Consumes the single-use authorization, enforces the Companies Act Sec 131(1) once-per-company-per-FY limit, and posts permanent recast ledger adjustments into hard-locked periods.',
      confirmLabel: 'Execute Legal Recast',
      severity: 'danger',
      requireAcknowledgement: true,
      acknowledged: false,
      requireReason: false,
      reasonLabel: '',
      reasonPlaceholder: '',
      reason: '',
      requireAuditRef: false,
      auditRef: '',
      action: () => {
        const ctx = this.contextSeq;
        const key = this.financeApi.generateIdempotencyKey('recast');
        this.submitting = true;
        this.financeApi.executeLegalRecast(this.companyId, bookId, authId, key).subscribe({
          next: (res) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.lastLegalRecastResult = res;
            this.successMessage = `Legal recast ${res.id} executed at ${res.consumed_at ?? 'now'}.`;
            this.loadRegisterData(bookId);
            this.loadOverviewData(bookId);
          },
          error: (err) => {
            if (ctx !== this.contextSeq) return;
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to execute legal recast.');
          },
        });
      },
    };
  }

  // --- Audit Trail ---

  loadAuditTrail(): void {
    if (!this.companyId || !this.can('audit.read')) {
      this.auditEvents = [];
      return;
    }
    const ctx = this.contextSeq;
    const req = ++this.auditReqSeq;
    this.auditLoading = true;
    this.financeApi
      .listAuditEvents(this.companyId, {
        action: this.auditActionFilter.trim() || undefined,
        limit: 100,
      })
      .subscribe({
        next: (events) => {
          if (ctx !== this.contextSeq || req !== this.auditReqSeq) return;
          this.auditEvents = events;
          this.auditLoading = false;
        },
        error: (err) => {
          if (ctx !== this.contextSeq || req !== this.auditReqSeq) return;
          this.auditLoading = false;
          this.errorMessage = this.extractError(err, 'Unable to load company audit events.');
        },
      });
  }

  toggleAuditDetail(id: string): void {
    this.expandedAuditId = this.expandedAuditId === id ? null : id;
  }

  // --- Confirmation Modal Helpers ---

  get canSubmitConfirmDialog(): boolean {
    const dlg = this.confirmDialog;
    if (!dlg || this.submitting) return false;
    if (dlg.requireAcknowledgement && !dlg.acknowledged) return false;
    if (dlg.requireReason && !dlg.reason.trim()) return false;
    if (dlg.requireAuditRef && !dlg.auditRef.trim()) return false;
    return true;
  }

  confirmDialogAction(): void {
    if (!this.canSubmitConfirmDialog || !this.confirmDialog) return;
    this.confirmDialog.action();
  }

  closeConfirmDialog(): void {
    if (this.submitting) return;
    this.confirmDialog = null;
    if (this.lastFocusedElement) {
      this.lastFocusedElement.focus();
      this.lastFocusedElement = null;
    }
  }

  // --- Formatting Helpers ---

  formatMoney(value: number | string | null | undefined, currency?: string | null): string {
    if (value === null || value === undefined || value === '') return '—';
    const num = Number(value);
    if (Number.isNaN(num)) return String(value);
    const curr = currency || this.selectedBook?.currency || 'INR';
    return `${curr} ${num.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  formatMethod(method: string | null | undefined): string {
    if (!method) return '—';
    if (method === 'straight_line') return 'Straight Line (SL)';
    if (method === 'wdv') return 'Written Down Value (WDV)';
    return method;
  }

  formatJson(obj: Record<string, unknown> | null | undefined): string {
    if (!obj) return '{}';
    return JSON.stringify(obj, null, 2);
  }
}
