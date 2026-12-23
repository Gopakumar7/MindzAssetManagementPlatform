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
  BasisCorrectionResponse,
  BookFinancialAssetItem,
  DepreciationRun,
  DepreciationRunPreview,
  FinanceWorkspaceService,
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
  registerAssets: EnrichedBookAsset[] = [];
  hfsFilter: HfsFilterMode = 'all';
  methodFilter = 'all';
  statusFilter = 'all';
  searchQuery = '';

  // Selected Asset Financial Detail & Ledger Drawer
  selectedAsset: EnrichedBookAsset | null = null;
  assetDetailLoading = false;
  selectedAssetFinancial: AssetFinancial | null = null;
  selectedAssetEntries: AssetDepreciationEntry[] = [];
  selectedAssetSchedule: DepreciationScheduleItem[] = [];
  assetDetailSubTab: 'ledger' | 'schedule' | 'actions' = 'ledger';

  // HFS Suspend Form
  hfsSuspendDate = new Date().toISOString().slice(0, 10);
  hfsSuspendReason = '';

  // WDV Prospective Revision Form
  wdvRateInput = '';
  wdvLifeInput = '';
  wdvResidualInput = '';
  wdvChangeReason = '';
  lastWdvRevisionResult: WdvRateRevisionResponse | null = null;

  // AD-15 Basis Correction Form
  basisReason = '';
  basisCost = '';
  basisResidual = '';
  basisUsefulLife = '';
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
  periods: AccountingPeriod[] = [];
  periodFyFilter = '';
  periodStatusFilter = '';
  generateFyYear = new Date().getFullYear();

  // Legal Recast Controls
  recastSection = 'companies_act_sec_131';
  recastTribunal = '';
  recastOrderRef = '';
  recastOrderDate = new Date().toISOString().slice(0, 10);
  recastBoardRef = '';
  recastAuditorRef = '';
  recastLookbackFy = 1;
  recastAssetId = '';
  recastPeriodId = '';
  recastDeltaAmount = '';
  recastAuthIdInput = '';
  lastLegalRecastResult: LegalRecastResponse | null = null;

  // Audit Trail
  auditLoading = false;
  auditEvents: AuditEventItem[] = [];
  auditActionFilter = '';
  auditFinancialOnly = true;
  expandedAuditId: string | null = null;

  // Confirmation Modal
  confirmDialog: ConfirmDialogState | null = null;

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
      this.closeConfirmDialog();
    } else if (this.selectedAsset) {
      this.closeAssetDetail();
    }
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

  get hfsSuspendedCount(): number {
    return this.registerAssets.filter((a) => a.hfs_depreciation_suspended).length;
  }

  get activeHfsDisclaimer(): string | null {
    const match = this.registerAssets.find((a) => a.hfs_depreciation_suspended && a.framework_disclaimer);
    return match?.framework_disclaimer ?? null;
  }

  get openPeriods(): AccountingPeriod[] {
    return this.periods.filter((p) => p.status === 'open');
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
    this.companyId = nextCompanyId;
    this.resetBookScopedState();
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
    this.dashboardMetric = null;
    this.registerAssets = [];
    this.selectedAsset = null;
    this.selectedAssetFinancial = null;
    this.selectedAssetEntries = [];
    this.selectedAssetSchedule = [];
    this.depreciationRuns = [];
    this.runPreview = null;
    this.selectedRun = null;
    this.periods = [];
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
      this.loadRegisterData(bookId);
      this.loadPeriodsData(bookId);
    }
  }

  loadActiveBookData(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.loadOverviewData(bookId);
    this.loadRegisterData(bookId);
    this.loadPeriodsData(bookId);
    this.loadRunsData(bookId);
    if (this.activeTab === 'audit') {
      this.loadAuditTrail();
    }
  }

  // --- Overview ---

  loadOverviewData(bookId: string): void {
    this.registry.getFinancialDashboard(this.companyId, bookId).subscribe({
      next: (metric) => {
        this.dashboardMetric = metric;
      },
      error: (err) => {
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
    this.registerLoading = true;
    const hfsParam =
      this.hfsFilter === 'suspended'
        ? { hfs_suspended: true }
        : this.hfsFilter === 'active'
          ? { hfs_suspended: false }
          : {};

    forkJoin({
      assets: this.financeApi.listBookFinancialAssets(this.companyId, bookId, hfsParam),
      report: this.registry
        .reportAssetDepreciation(this.companyId, bookId)
        .pipe(catchError(() => of([] as AssetDepreciationReportItem[]))),
    }).subscribe({
      next: ({ assets, report }) => {
        const reportByAssetId = new Map<string, AssetDepreciationReportItem>();
        for (const r of report) {
          reportByAssetId.set(r.asset_id, r);
        }
        const bookCurrency = this.selectedBook?.currency ?? 'INR';
        this.registerAssets = assets.map((a) => {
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
        this.registerLoading = false;
      },
      error: (err) => {
        this.registerLoading = false;
        this.errorMessage = this.extractError(err, 'Unable to load book-scoped fixed asset register.');
      },
    });
  }

  openAssetDetail(asset: EnrichedBookAsset): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.clearMessages();
    this.selectedAsset = asset;
    this.assetDetailSubTab = 'ledger';
    this.assetDetailLoading = true;
    this.lastWdvRevisionResult = null;
    this.lastBasisCorrectionResult = null;

    forkJoin({
      financial: this.registry.getAssetFinancial(this.companyId, bookId, asset.asset_id),
      entries: this.registry.listDepreciationEntries(this.companyId, bookId, asset.asset_id),
      schedule: this.registry
        .getDepreciationSchedule(this.companyId, bookId, asset.asset_id)
        .pipe(catchError(() => of([] as DepreciationScheduleItem[]))),
    }).subscribe({
      next: ({ financial, entries, schedule }) => {
        this.selectedAssetFinancial = financial;
        this.selectedAssetEntries = entries;
        this.selectedAssetSchedule = schedule;
        this.assetDetailLoading = false;
      },
      error: (err) => {
        this.assetDetailLoading = false;
        this.errorMessage = this.extractError(err, 'Unable to load asset financial detail.');
      },
    });
  }

  closeAssetDetail(): void {
    this.selectedAsset = null;
    this.selectedAssetFinancial = null;
    this.selectedAssetEntries = [];
    this.selectedAssetSchedule = [];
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
        const reason = this.confirmDialog?.reason.trim() ?? '';
        const key = this.financeApi.generateIdempotencyKey('rev');
        this.submitting = true;
        this.financeApi
          .reverseDepreciationEntry(this.companyId, bookId, entry.id, reason, key)
          .subscribe({
            next: (res) => {
              this.submitting = false;
              this.closeConfirmDialog();
              this.successMessage = `Reversal entry posted for ${res.period} (amount ${res.depreciation_amount}, seq #${res.ledger_sequence}).`;
              if (this.selectedAsset) this.openAssetDetail(this.selectedAsset);
              this.loadRegisterData(bookId);
              this.loadOverviewData(bookId);
            },
            error: (err) => {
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
        this.submitting = true;
        this.financeApi
          .suspendAssetHfs(this.companyId, bookId, asset.asset_id, {
            hfs_classification_date: this.hfsSuspendDate,
            reason,
          })
          .subscribe({
            next: () => {
              this.submitting = false;
              this.closeConfirmDialog();
              this.hfsSuspendReason = '';
              this.successMessage = `Asset ${asset.asset_number} marked as HFS suspended effective ${this.hfsSuspendDate}.`;
              this.loadRegisterData(bookId);
              this.openAssetDetail({ ...asset, hfs_depreciation_suspended: true, hfs_classification_date: this.hfsSuspendDate, hfs_reason: reason });
            },
            error: (err) => {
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
    if (!this.wdvRateInput.trim() || !this.wdvChangeReason.trim()) {
      this.errorMessage = 'WDV annual rate and change reason are required.';
      return;
    }
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .reviseAssetWdvRate(this.companyId, bookId, this.selectedAsset.asset_id, {
        wdv_annual_rate: this.wdvRateInput.trim(),
        useful_life_months: this.wdvLifeInput ? Number(this.wdvLifeInput) : undefined,
        residual_value: this.wdvResidualInput.trim() || undefined,
        change_reason: this.wdvChangeReason.trim(),
      })
      .subscribe({
        next: (res) => {
          this.submitting = false;
          this.lastWdvRevisionResult = res;
          this.wdvChangeReason = '';
          this.successMessage = `WDV annual rate revised prospectively to ${res.wdv_annual_rate}% (estimate_revision).`;
          if (this.selectedAsset) this.openAssetDetail(this.selectedAsset);
        },
        error: (err) => {
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Failed to revise WDV annual rate.');
        },
      });
  }

  submitBasisCorrectionRequest(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.selectedAsset) return;
    if (!this.basisReason.trim()) {
      this.errorMessage = 'Correction reason is required for AD-15 basis correction.';
      return;
    }
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .requestBasisCorrection(this.companyId, bookId, this.selectedAsset.asset_id, {
        correction_reason: this.basisReason.trim(),
        capitalised_cost: this.basisCost.trim() || undefined,
        residual_value: this.basisResidual.trim() || undefined,
        useful_life_months: this.basisUsefulLife ? Number(this.basisUsefulLife) : undefined,
        depreciation_method: this.basisMethod || undefined,
      })
      .subscribe({
        next: (res) => {
          this.submitting = false;
          this.lastBasisCorrectionResult = res;
          this.basisApprovalIdInput = res.id;
          this.basisReason = '';
          this.successMessage = `AD-15 basis correction requested (Approval ID: ${res.id}). Awaiting checker approval.`;
        },
        error: (err) => {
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
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .approveBasisCorrection(this.companyId, bookId, this.selectedAsset.asset_id, approvalId)
      .subscribe({
        next: (res) => {
          this.submitting = false;
          this.lastBasisCorrectionResult = res;
          this.successMessage = `Basis correction ${res.id} approved (status: ${res.status}).`;
        },
        error: (err) => {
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
        const key = this.financeApi.generateIdempotencyKey('basis');
        this.submitting = true;
        this.financeApi
          .executeBasisCorrection(this.companyId, bookId, asset.asset_id, approvalId, key)
          .subscribe({
            next: (res) => {
              this.submitting = false;
              this.closeConfirmDialog();
              this.lastBasisCorrectionResult = res;
              this.successMessage = `AD-15 basis correction executed. Updated NBV: ${res.current_book_value}.`;
              this.openAssetDetail(asset);
              this.loadRegisterData(bookId);
            },
            error: (err) => {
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
    this.runsLoading = true;
    this.financeApi
      .listDepreciationRuns(this.companyId, bookId, {
        status: this.runStatusFilter || undefined,
      })
      .subscribe({
        next: (runs) => {
          this.depreciationRuns = runs;
          this.runsLoading = false;
        },
        error: (err) => {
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
    this.clearMessages();
    this.submitting = true;
    this.financeApi
      .previewDepreciationRun(this.companyId, bookId, {
        period: this.runPeriodInput.trim(),
        notes: this.runNotesInput.trim() || undefined,
      })
      .subscribe({
        next: (preview) => {
          this.submitting = false;
          this.runPreview = preview;
          this.successMessage = `Dry-run preview ready for ${preview.period}: ${preview.eligible_count} eligible, total ${this.formatMoney(preview.total_depreciation_amount, preview.currency)}.`;
        },
        error: (err) => {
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
          this.submitting = false;
          this.selectedRun = run;
          this.runPreview = null;
          this.successMessage = `Draft depreciation run ${run.run_number} created for ${run.period}.`;
          this.loadRunsData(bookId);
        },
        error: (err) => {
          this.submitting = false;
          this.errorMessage = this.extractError(err, 'Unable to create draft depreciation run.');
        },
      });
  }

  inspectRun(runId: string): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    this.clearMessages();
    this.selectedRunLoading = true;
    this.financeApi.getDepreciationRun(this.companyId, bookId, runId).subscribe({
      next: (run) => {
        this.selectedRun = run;
        this.selectedRunLoading = false;
      },
      error: (err) => {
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
        const reason = this.confirmDialog?.reason.trim() ?? '';
        this.submitting = true;
        this.financeApi.acknowledgeRunExceptions(this.companyId, bookId, run.id, reason).subscribe({
          next: (updated) => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Exceptions acknowledged on run ${updated.run_number}.`;
            this.loadRunsData(bookId);
          },
          error: (err) => {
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
    this.clearMessages();
    this.submitting = true;
    this.financeApi.approveDepreciationRun(this.companyId, bookId, run.id).subscribe({
      next: (updated) => {
        this.submitting = false;
        this.selectedRun = updated;
        this.successMessage = `Depreciation run ${updated.run_number} approved for posting.`;
        this.loadRunsData(bookId);
      },
      error: (err) => {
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
        const key = this.financeApi.generateIdempotencyKey('run-post');
        this.submitting = true;
        this.financeApi.postDepreciationRun(this.companyId, bookId, run.id, key).subscribe({
          next: (updated) => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Run ${updated.run_number} posted: ${updated.posted_count} entries committed to ledger.`;
            this.loadRunsData(bookId);
            this.loadRegisterData(bookId);
            this.loadOverviewData(bookId);
          },
          error: (err) => {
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
        this.submitting = true;
        this.financeApi.cancelDepreciationRun(this.companyId, bookId, run.id).subscribe({
          next: (updated) => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.selectedRun = updated;
            this.successMessage = `Depreciation run ${updated.run_number} cancelled.`;
            this.loadRunsData(bookId);
          },
          error: (err) => {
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
    this.periodsLoading = true;
    this.financeApi
      .listAccountingPeriods(this.companyId, bookId, {
        fiscal_year_label: this.periodFyFilter.trim() || undefined,
        status: this.periodStatusFilter || undefined,
      })
      .subscribe({
        next: (periods) => {
          this.periods = periods;
          this.periodsLoading = false;
          const firstOpen = periods.find((p) => p.status === 'open');
          if (firstOpen && !this.runPeriodInput) {
            this.runPeriodInput = firstOpen.period;
          }
        },
        error: (err) => {
          this.periodsLoading = false;
          this.errorMessage = this.extractError(err, 'Unable to load accounting periods.');
        },
      });
  }

  generateFiscalYear(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId || !this.generateFyYear) return;
    this.clearMessages();
    this.submitting = true;
    this.financeApi.generateFiscalYearPeriods(this.companyId, bookId, Number(this.generateFyYear)).subscribe({
      next: (created) => {
        this.submitting = false;
        this.successMessage = `Generated ${created.length} accounting periods for FY starting ${this.generateFyYear}.`;
        this.loadPeriodsData(bookId);
      },
      error: (err) => {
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
        this.submitting = true;
        this.financeApi.closeAccountingPeriod(this.companyId, bookId, period.id).subscribe({
          next: () => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} closed.`;
            this.loadPeriodsData(bookId);
          },
          error: (err) => {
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
        const reason = this.confirmDialog?.reason.trim() ?? '';
        this.submitting = true;
        this.financeApi.reopenAccountingPeriod(this.companyId, bookId, period.id, reason).subscribe({
          next: () => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} reopened.`;
            this.loadPeriodsData(bookId);
          },
          error: (err) => {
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
              this.submitting = false;
              this.closeConfirmDialog();
              this.successMessage = `Hard-lock requested for period ${period.period}. Awaiting independent checker approval.`;
              this.loadPeriodsData(bookId);
            },
            error: (err) => {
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
        this.submitting = true;
        this.financeApi.approvePeriodHardLock(this.companyId, bookId, period.id).subscribe({
          next: () => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.successMessage = `Accounting period ${period.period} is now permanently hard-locked.`;
            this.loadPeriodsData(bookId);
          },
          error: (err) => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.errorMessage = this.extractError(err, 'Failed to approve period hard lock.');
          },
        });
      },
    };
  }

  // --- Legal Recast Controls ---

  submitLegalRecastRequest(): void {
    const bookId = this.bookContext.resolveExplicitBookId(this.companyId);
    if (!bookId) return;
    if (
      !this.recastTribunal.trim() ||
      !this.recastOrderRef.trim() ||
      !this.recastBoardRef.trim() ||
      !this.recastAuditorRef.trim() ||
      !this.recastAssetId.trim() ||
      !this.recastPeriodId.trim() ||
      !this.recastDeltaAmount.trim()
    ) {
      this.errorMessage = 'All statutory order metadata fields and at least one recast line item are required.';
      return;
    }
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
        lookback_fy_count: Number(this.recastLookbackFy),
        items: [
          {
            asset_id: this.recastAssetId.trim(),
            accounting_period_id: this.recastPeriodId.trim(),
            delta_amount: this.recastDeltaAmount.trim(),
          },
        ],
      })
      .subscribe({
        next: (res) => {
          this.submitting = false;
          this.lastLegalRecastResult = res;
          this.recastAuthIdInput = res.id;
          this.successMessage = `Legal recast authorization requested (ID: ${res.id}, status: ${res.status}).`;
        },
        error: (err) => {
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
    this.clearMessages();
    this.submitting = true;
    this.financeApi.approveLegalRecast(this.companyId, bookId, authId).subscribe({
      next: (res) => {
        this.submitting = false;
        this.lastLegalRecastResult = res;
        this.successMessage = `Legal recast ${res.id} approved (expires: ${res.expires_at ?? 'N/A'}).`;
      },
      error: (err) => {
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
        const key = this.financeApi.generateIdempotencyKey('recast');
        this.submitting = true;
        this.financeApi.executeLegalRecast(this.companyId, bookId, authId, key).subscribe({
          next: (res) => {
            this.submitting = false;
            this.closeConfirmDialog();
            this.lastLegalRecastResult = res;
            this.successMessage = `Legal recast ${res.id} executed at ${res.consumed_at ?? 'now'}.`;
            this.loadRegisterData(bookId);
            this.loadOverviewData(bookId);
          },
          error: (err) => {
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
    this.auditLoading = true;
    this.financeApi
      .listAuditEvents(this.companyId, {
        action: this.auditActionFilter.trim() || undefined,
        limit: 100,
      })
      .subscribe({
        next: (events) => {
          this.auditEvents = events;
          this.auditLoading = false;
        },
        error: (err) => {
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
    this.confirmDialog = null;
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
