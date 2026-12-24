import { provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';

import { routes } from '../../app.routes';
import { authenticatedGuard } from '../../auth/auth.guard';
import { AuthService } from '../../services/auth.service';
import { BookContextService } from '../../services/book-context.service';
import { FinanceWorkspaceComponent } from './finance-workspace.component';

describe('FinanceWorkspaceComponent (S2-CP5 Finance Workspace UI)', () => {
  let httpMock: HttpTestingController;
  let auth: AuthService;
  let bookContext: BookContextService;

  const companyId = '11111111-1111-1111-1111-111111111111';
  const bookId = '22222222-2222-2222-2222-222222222222';
  const assetId = '33333333-3333-3333-3333-333333333333';
  const runId = '44444444-4444-4444-4444-444444444444';

  const fullFinanceUser = {
    id: 'user-1',
    email: 'controller@mindzen.test',
    system_permissions: [],
    memberships: [
      {
        company_id: companyId,
        company_code: 'DEMO-CORP',
        company_name: 'MindZen Demonstration Corp',
        role_code: 'finance_controller',
        role_name: 'Finance Controller',
        permissions: [
          'finance.read',
          'finance.profile.manage',
          'finance.book.manage',
          'finance.period.manage',
          'finance.period.close',
          'finance.period.hard_lock',
          'finance.depreciation.post',
          'finance.depreciation.approve',
          'finance.depreciation.reverse',
          'finance.asset.hfs_suspend',
          'finance.legal_recast.request',
          'finance.legal_recast.approve',
          'audit.read',
        ],
      },
    ],
  };

  const mockBooks = [
    {
      id: bookId,
      company_id: companyId,
      book_code: 'STAT-INDAS',
      name: 'India Statutory Book',
      book_type: 'statutory',
      accounting_framework: 'IND_AS',
      currency: 'INR',
      fiscal_year_start_month: 4,
      proration_mode: 'actual_days',
      is_primary: true,
      status: 'active',
      effective_from: '2025-04-01',
      created_at: '2025-04-01T00:00:00Z',
      updated_at: '2025-04-01T00:00:00Z',
    },
  ];

  beforeEach(() => {
    TestBed.configureTestingModule({
      imports: [FinanceWorkspaceComponent],
      providers: [provideHttpClient(), provideHttpClientTesting(), provideRouter(routes)],
    });
    httpMock = TestBed.inject(HttpTestingController);
    auth = TestBed.inject(AuthService);
    bookContext = TestBed.inject(BookContextService);
    bookContext.reset();
    auth.currentUser.set(fullFinanceUser);
  });

  afterEach(() => {
    httpMock.verify();
  });

  function bootstrapAndSelectBook(fixture: ReturnType<typeof TestBed.createComponent<FinanceWorkspaceComponent>>): void {
    fixture.detectChanges();

    httpMock.expectOne('/api/v1/companies').flush([
      { id: companyId, code: 'DEMO-CORP', name: 'MindZen Demonstration Corp', is_active: true },
    ]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books`).flush(mockBooks);
    fixture.detectChanges();

    // Must never auto-select even primary book
    expect(fixture.componentInstance.selectedBookId).toBe('');
    expect(fixture.nativeElement.textContent).toContain('Select an Accounting Book');

    fixture.componentInstance.selectBook(bookId);

    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/dashboard/financial`).flush({
      total_capitalised_cost: '150000.00',
      total_accumulated_depreciation: '25000.00',
      total_net_book_value: '125000.00',
      approaching_eol_count: 1,
      fully_depreciated_active_count: 0,
      disposed_count: 0,
      total_disposal_proceeds: '0.00',
      total_disposal_gain_loss: '0.00',
    });
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets`).flush([
      {
        asset_id: assetId,
        asset_number: 'AST-1001',
        asset_financial_id: 'fin-1',
        book_id: bookId,
        financial_status: 'active',
        depreciation_method: 'straight_line',
        capitalised_cost: '150000.00',
        accumulated_depreciation: '25000.00',
        current_book_value: '125000.00',
        hfs_depreciation_suspended: true,
        hfs_classification_date: '2026-04-05',
        hfs_reason: 'Board approved divestment',
        framework_disclaimer: 'Ind AS 105.15/25/27/38: Measure at lower of carrying amount and FVLCTS; present separately.',
      },
    ]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation`).flush([
      {
        asset_id: assetId,
        asset_number: 'AST-1001',
        asset_name: 'CNC Lathe',
        category_name: 'Plant & Machinery',
        capitalised_cost: '150000.00',
        currency: 'INR',
        depreciation_method: 'straight_line',
        useful_life_months: 60,
        residual_value: '7500.00',
        depreciation_start_date: '2025-04-01',
        accumulated_depreciation: '25000.00',
        current_book_value: '125000.00',
        financial_status: 'active',
      },
    ]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`).flush([
      {
        id: 'per-1',
        company_id: companyId,
        book_id: bookId,
        fiscal_year_label: 'FY2026-27',
        period: '2026-04',
        period_type: 'monthly',
        start_date: '2026-04-01',
        end_date: '2026-04-30',
        status: 'open',
        closed_by_id: null,
        closed_at: null,
        reopened_by_id: null,
        reopened_at: null,
        reopen_reason: null,
        created_at: '2026-04-01T00:00:00Z',
        updated_at: '2026-04-01T00:00:00Z',
      },
    ]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs`).flush([
      {
        id: runId,
        company_id: companyId,
        book_id: bookId,
        accounting_period_id: 'per-1',
        period: '2026-04',
        run_number: 'DEP-2026-04-001',
        status: 'approved',
        currency: 'INR',
        total_assets_evaluated: 1,
        eligible_count: 1,
        posted_count: 0,
        skipped_count: 0,
        error_count: 0,
        total_depreciation_amount: '2375.00',
        total_catch_up_amount: '0.00',
        has_catch_up_items: false,
        has_terminal_review_items: false,
        created_by_id: 'maker-1',
        approved_by_id: 'checker-1',
        posted_by_id: null,
        exception_acknowledged_by_id: null,
        exception_acknowledgement_reason: null,
        notes: null,
        created_at: '2026-04-30T00:00:00Z',
      },
    ]);
    fixture.detectChanges();
  }

  it('registers /finance route protected by authenticatedGuard', () => {
    const financeRoute = routes.find((r) => r.path === 'finance');
    expect(financeRoute).toBeDefined();
    expect(financeRoute?.canActivate).toContain(authenticatedGuard);
    expect(typeof financeRoute?.loadComponent).toBe('function');
  });

  it('requires explicit book selection and renders KPI dashboard after selecting book', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);

    const text = fixture.nativeElement.textContent as string;
    expect(text).toContain('STAT-INDAS');
    expect(text).toContain('IND_AS');
    expect(text).toContain('1,25,000.00');
  });

  it('filters Fixed Asset Register by server-scoped HFS parameter and shows Ind AS 105 disclaimer', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);

    const comp = fixture.componentInstance;
    comp.activeTab = 'register';
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain('Ind AS 105.15/25/27/38');

    comp.onHfsFilterChange('suspended');
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets?hfs_suspended=true`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation`).flush([]);
    fixture.detectChanges();

    expect(comp.registerAssets.length).toBe(0);
  });

  it('requires explicit irreversibility acknowledgement before posting an approved depreciation run', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);

    const comp = fixture.componentInstance;
    const approvedRun = comp.depreciationRuns[0];
    comp.promptPostRun(approvedRun);
    fixture.detectChanges();

    expect(comp.confirmDialog).toBeTruthy();
    expect(comp.canSubmitConfirmDialog).toBeFalse();

    comp.confirmDialog!.acknowledged = true;
    expect(comp.canSubmitConfirmDialog).toBeTrue();

    comp.confirmDialogAction();
    const postReq = httpMock.expectOne(
      `/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/${runId}/post`
    );
    expect(postReq.request.method).toBe('POST');
    expect(postReq.request.headers.get('Idempotency-Key')).toBeTruthy();
    postReq.flush({ ...approvedRun, status: 'posted', posted_count: 1 });

    // Refresh calls triggered after successful post
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/dashboard/financial`).flush({
      total_capitalised_cost: '150000.00',
      total_accumulated_depreciation: '27375.00',
      total_net_book_value: '122625.00',
      approaching_eol_count: 1,
      fully_depreciated_active_count: 0,
      disposed_count: 0,
      total_disposal_proceeds: '0.00',
      total_disposal_gain_loss: '0.00',
    });

    expect(comp.confirmDialog).toBeNull();
    expect(comp.successMessage).toContain('posted');
  });

  it('enforces finance.read permission gate when user lacks finance permissions', () => {
    auth.currentUser.set({
      id: 'user-no-fin',
      email: 'viewer@mindzen.test',
      system_permissions: [],
      memberships: [
        {
          company_id: companyId,
          company_code: 'DEMO-CORP',
          company_name: 'MindZen Demonstration Corp',
          role_code: 'asset_viewer',
          role_name: 'Asset Viewer',
          permissions: ['asset.read'],
        },
      ],
    });

    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    fixture.detectChanges();
    httpMock.expectOne('/api/v1/companies').flush([
      { id: companyId, code: 'DEMO-CORP', name: 'MindZen Demonstration Corp', is_active: true },
    ]);
    fixture.detectChanges();

    expect(fixture.nativeElement.textContent).toContain('Finance Read Access Required');
  });

  it('shows Approve/Cancel/Acknowledge actions for validated runs and handles numeric form inputs safely (REV-CRIT-05, REV-CRIT-07)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    // Validated run with error_count > 0 exposes Acknowledge, Approve, Cancel
    comp.activeTab = 'runs';
    comp.selectedRun = {
      ...comp.depreciationRuns[0],
      status: 'validated',
      error_count: 1,
    };
    fixture.detectChanges();
    const runText = fixture.nativeElement.textContent as string;
    expect(runText).toContain('Acknowledge Exceptions');
    expect(runText).toContain('Approve Run (Checker)');
    expect(runText).toContain('Cancel Run');

    // Numeric inputs (number | null) do not crash with .trim() TypeError
    comp.selectedAsset = comp.allBookAssets[0];
    comp.wdvRateInput = 31.23;
    comp.wdvResidualInput = 500;
    comp.wdvChangeReason = 'Schedule II revision';
    comp.submitWdvRateRevision();
    const wdvReq = httpMock.expectOne(
      `/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial/wdv-rate`
    );
    expect(wdvReq.request.body.wdv_annual_rate).toBe('31.23');
    expect(wdvReq.request.body.residual_value).toBe('500');
    wdvReq.flush({ asset_financial_id: 'fin-1', wdv_annual_rate: '31.23', useful_life_months: 60, residual_value: '500', classification: 'estimate_revision', coherence: {} });

    // Drain openAssetDetail refresh triggered after WDV revision
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/financial`).flush({ id: 'fin-1', capitalised_cost: '150000', residual_value: '500', useful_life_months: 60, depreciation_method: 'wdv', depreciation_start_date: '2025-04-01', accumulated_depreciation: '25000', current_book_value: '125000', financial_status: 'active', currency: 'INR', company_id: companyId, book_id: bookId, asset_id: assetId, created_at: '', updated_at: '' });
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/depreciation-entries`).flush([
      { id: 'e-rev', company_id: companyId, book_id: bookId, asset_id: assetId, ledger_sequence: 2, entry_type: 'reversal', period: '2026-04', period_start_date: '2026-04-01', period_end_date: '2026-04-30', depreciation_amount: '-1000.00', accumulated_depreciation_after: '0.00', book_value_after: '150000.00', method: 'wdv', reverses_entry_id: 'e-orig', reversal_reason: 'fix', posted_by_id: 'u1', posted_at: '2026-04-30T00:00:00Z' },
      { id: 'e-orig', company_id: companyId, book_id: bookId, asset_id: assetId, ledger_sequence: 1, entry_type: 'normal', period: '2026-04', period_start_date: '2026-04-01', period_end_date: '2026-04-30', depreciation_amount: '1000.00', accumulated_depreciation_after: '1000.00', book_value_after: '149000.00', method: 'wdv', reverses_entry_id: null, reversal_reason: null, posted_by_id: 'u1', posted_at: '2026-04-30T00:00:00Z' },
    ]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/depreciation-schedule`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets/${assetId}/basis-correction`).flush([]);

    // REV-MED-06: already-reversed entry is NOT reversible
    expect(comp.isEntryReversible(comp.selectedAssetEntries[1])).toBeFalse();
    expect(comp.isEntryReversible(comp.selectedAssetEntries[0])).toBeFalse();
  });

  it('preserves HFS KPI count under active filter, resets stale forms on book switch, and blocks mid-flight modal dismissal (REV-MED-07, REV-MED-08, REV-LOW-01)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    expect(comp.hfsSuspendedCount).toBe(1);
    comp.onHfsFilterChange('active');
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets?hfs_suspended=false`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation`).flush([]);
    expect(comp.hfsSuspendedCount).toBe(1);
    expect(comp.allBookAssets.length).toBe(1);

    // Mid-flight modal dismissal blocked (REV-MED-08)
    comp.promptPostRun(comp.depreciationRuns[0]);
    comp.submitting = true;
    comp.onEscapeKey();
    expect(comp.confirmDialog).toBeTruthy();
    comp.submitting = false;
    comp.onEscapeKey();
    expect(comp.confirmDialog).toBeNull();

    // Switching book clears stale UUID inputs & filters (REV-LOW-01)
    comp.recastAuthIdInput = 'stale-uuid-123';
    comp.basisApprovalIdInput = 'stale-bc-456';
    comp.selectBook('');
    expect(comp.recastAuthIdInput).toBe('');
    expect(comp.basisApprovalIdInput).toBe('');
    expect(comp.hfsFilter).toBe('all');
  });

  it('enforces LIFO-top, open-period, and non-disposed reversal eligibility (RG-HIGH-04)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    comp.allBookPeriods = [
      { id: 'p-04', company_id: companyId, book_id: bookId, fiscal_year_label: 'FY2026-27', period: '2026-04', period_type: 'monthly', start_date: '2026-04-01', end_date: '2026-04-30', status: 'open', closed_by_id: null, closed_at: null, reopened_by_id: null, reopened_at: null, reopen_reason: null, hard_lock_requested_by_id: null, hard_lock_approved_by_id: null, hard_locked_at: null, hard_lock_reason: null, audit_issue_reference: null, created_at: '', updated_at: '' },
      { id: 'p-05', company_id: companyId, book_id: bookId, fiscal_year_label: 'FY2026-27', period: '2026-05', period_type: 'monthly', start_date: '2026-05-01', end_date: '2026-05-31', status: 'open', closed_by_id: null, closed_at: null, reopened_by_id: null, reopened_at: null, reopen_reason: null, hard_lock_requested_by_id: null, hard_lock_approved_by_id: null, hard_locked_at: null, hard_lock_reason: null, audit_issue_reference: null, created_at: '', updated_at: '' },
    ];
    comp.periods = [...comp.allBookPeriods];
    comp.selectedAssetFinancial = {
      id: 'fin-1', company_id: companyId, book_id: bookId, asset_id: assetId,
      capitalised_cost: '150000', residual_value: '0', useful_life_months: 60,
      depreciation_method: 'straight_line', depreciation_start_date: '2026-04-01',
      accumulated_depreciation: '5000', current_book_value: '145000',
      financial_status: 'active', currency: 'INR', created_at: '', updated_at: '',
    };
    const aprEntry = {
      id: 'e-apr', company_id: companyId, book_id: bookId, asset_id: assetId,
      ledger_sequence: 1, entry_type: 'normal', period: '2026-04',
      period_start_date: '2026-04-01', period_end_date: '2026-04-30',
      depreciation_amount: '2500.00', accumulated_depreciation_after: '2500.00',
      book_value_after: '147500.00', method: 'straight_line',
      reverses_entry_id: null, reversal_reason: null, posted_by_id: 'u1', posted_at: '2026-04-30T00:00:00Z',
    };
    const mayCatchUp = {
      id: 'e-may-cu', company_id: companyId, book_id: bookId, asset_id: assetId,
      ledger_sequence: 2, entry_type: 'catch_up', period: '2026-05',
      period_start_date: '2026-05-01', period_end_date: '2026-05-31',
      depreciation_amount: '1000.00', accumulated_depreciation_after: '3500.00',
      book_value_after: '146500.00', method: 'straight_line',
      reverses_entry_id: null, reversal_reason: null, posted_by_id: 'u1', posted_at: '2026-05-31T00:00:00Z',
    };
    const mayNormal = {
      id: 'e-may-norm', company_id: companyId, book_id: bookId, asset_id: assetId,
      ledger_sequence: 3, entry_type: 'normal', period: '2026-05',
      period_start_date: '2026-05-01', period_end_date: '2026-05-31',
      depreciation_amount: '2500.00', accumulated_depreciation_after: '6000.00',
      book_value_after: '144000.00', method: 'straight_line',
      reverses_entry_id: null, reversal_reason: null, posted_by_id: 'u1', posted_at: '2026-05-31T00:00:00Z',
    };
    comp.selectedAssetEntries = [aprEntry, mayCatchUp, mayNormal];

    // Only LIFO-top (2026-05 normal) is reversible
    expect(comp.isEntryReversible(mayNormal)).toBeTrue();
    expect(comp.isEntryReversible(mayCatchUp)).toBeFalse();
    expect(comp.isEntryReversible(aprEntry)).toBeFalse();

    // Closed period blocks reversal
    comp.allBookPeriods[1] = { ...comp.allBookPeriods[1], status: 'closed' };
    expect(comp.isEntryReversible(mayNormal)).toBeFalse();

    // RGR-P2-01: Empty allBookPeriods fails CLOSED (never fail-open!)
    const savedPeriods = [...comp.allBookPeriods];
    comp.allBookPeriods = [];
    expect(comp.isEntryReversible(mayNormal)).toBeFalse();
    comp.allBookPeriods = savedPeriods;

    // Re-open period, verify filtered comp.periods=[] does NOT break reversal against unfiltered allBookPeriods
    comp.allBookPeriods[1] = { ...comp.allBookPeriods[1], status: 'open' };
    comp.periods = [];
    expect(comp.isEntryReversible(mayNormal)).toBeTrue();

    // Disposed asset blocks reversal
    comp.selectedAssetFinancial = { ...comp.selectedAssetFinancial, financial_status: 'disposed' };
    expect(comp.isEntryReversible(mayNormal)).toBeFalse();
  });

  it('enforces UI maker-checker SoD and exception acknowledgement gating (RG-HIGH-05)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;
    const currentUid = auth.currentUser()!.id;

    // 1. Maker cannot acknowledge exceptions or approve own run
    const ownValidatedRun = {
      ...comp.depreciationRuns[0],
      status: 'validated',
      created_by_id: currentUid,
      error_count: 1,
      exception_acknowledged_by_id: null,
    };
    expect(comp.isRunMaker(ownValidatedRun)).toBeTrue();
    expect(comp.canAcknowledgeRunExceptions(ownValidatedRun)).toBeFalse();
    expect(comp.canApproveRun(ownValidatedRun)).toBeFalse();

    // 2. Different checker CAN acknowledge and approve
    const otherValidatedRun = { ...ownValidatedRun, created_by_id: 'other-maker-id' };
    expect(comp.canAcknowledgeRunExceptions(otherValidatedRun)).toBeTrue();
    expect(comp.canApproveRun(otherValidatedRun)).toBeTrue();

    // 3. Approved run with unacknowledged exception disables Post to Ledger
    const unackApprovedRun = {
      ...comp.depreciationRuns[0],
      status: 'approved',
      has_terminal_review_items: true,
      exception_acknowledged_by_id: null,
    };
    expect(comp.canPostRun(unackApprovedRun)).toBeFalse();
    const ackApprovedRun = { ...unackApprovedRun, exception_acknowledged_by_id: 'checker-id' };
    expect(comp.canPostRun(ackApprovedRun)).toBeTrue();

    // 4. Hard-lock requester cannot approve their own hard-lock request
    const ownHardLockPeriod = {
      id: 'p-hl', company_id: companyId, book_id: bookId, fiscal_year_label: 'FY2026-27',
      period: '2026-04', period_type: 'monthly', start_date: '2026-04-01', end_date: '2026-04-30',
      status: 'closed', closed_by_id: currentUid, closed_at: '2026-05-01T00:00:00Z',
      reopened_by_id: null, reopened_at: null, reopen_reason: null,
      hard_lock_requested_by_id: currentUid, hard_lock_approved_by_id: null, hard_locked_at: null,
      hard_lock_reason: 'Audit complete', audit_issue_reference: 'AUD-1', created_at: '', updated_at: '',
    };
    expect(comp.canApproveHardLock(ownHardLockPeriod)).toBeFalse();
    expect(comp.canApproveHardLock({ ...ownHardLockPeriod, hard_lock_requested_by_id: 'other-user' })).toBeTrue();
  });

  it('drops stale out-of-order responses for inspectRun and previewRun (RG-HIGH-06)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    // Issue two inspectRun calls; resolve second before first
    comp.inspectRun('run-1');
    comp.inspectRun('run-2');
    const req1 = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/run-1`);
    const req2 = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/run-2`);

    req2.flush({ ...comp.depreciationRuns[0], id: 'run-2', run_number: 'DEP-RUN-002' });
    expect(comp.selectedRun?.id).toBe('run-2');

    // Delayed response for run-1 must NOT overwrite run-2
    req1.flush({ ...comp.depreciationRuns[0], id: 'run-1', run_number: 'DEP-RUN-001' });
    expect(comp.selectedRun?.id).toBe('run-2');

    // Issue previewRun then switch book before response arrives -> stale preview must be dropped
    // AND submitting + all 7 loading flags MUST reset to false (RGR-P1-02)
    comp.runPeriodInput = '2026-04';
    comp.previewRun();
    expect(comp.submitting).toBeTrue();
    comp.selectedRunLoading = true;
    comp.registerLoading = true;
    comp.assetDetailLoading = true;
    comp.runsLoading = true;
    comp.periodsLoading = true;
    comp.legalRecastsLoading = true;
    comp.auditLoading = true;
    const prevReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/preview`);
    comp.selectBook('');
    expect(comp.submitting).toBeFalse();
    expect(comp.selectedRunLoading).toBeFalse();
    expect(comp.registerLoading).toBeFalse();
    expect(comp.assetDetailLoading).toBeFalse();
    expect(comp.runsLoading).toBeFalse();
    expect(comp.periodsLoading).toBeFalse();
    expect(comp.legalRecastsLoading).toBeFalse();
    expect(comp.auditLoading).toBeFalse();
    prevReq.flush({
      period: '2026-04',
      currency: 'INR',
      total_assets_evaluated: 1,
      eligible_count: 1,
      skipped_count: 0,
      error_count: 0,
      total_regular_depreciation: '100.00',
      total_catch_up_amount: '0.00',
      total_depreciation_amount: '100.00',
      items: [],
    });
    expect(comp.runPreview).toBeNull();
    expect(comp.submitting).toBeFalse();
  });

  it('enforces UI SoD on Basis Correction and Legal Recast approvals (RGR-P2-02)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;
    const currentUid = auth.currentUser()!.id;

    comp.selectedAssetBasisCorrections = [
      { id: 'bc-1', status: 'pending_approval', correction_reason: 'Invoice fix', requested_by_id: currentUid, approved_by_id: null, expires_at: '', consumed_at: null, target_capitalised_cost: '100000', target_residual_value: '0', target_useful_life_months: 60, target_depreciation_method: 'straight_line', target_wdv_annual_rate: null },
    ];
    comp.basisApprovalIdInput = 'bc-1';
    expect(comp.isBasisCorrectionMaker()).toBeTrue();
    expect(comp.canApproveBasisCorrection()).toBeFalse();
    comp.selectedAssetBasisCorrections = [{ ...comp.selectedAssetBasisCorrections[0], requested_by_id: 'other-user' }];
    expect(comp.canApproveBasisCorrection()).toBeTrue();

    comp.legalRecasts = [
      { id: 'lr-1', statutory_section: 'companies_act_sec_131', tribunal_or_court_name: 'NCLT', order_reference_number: 'CP-1', order_date: '2026-05-01', lookback_fy_count: 1, status: 'pending_approval', requested_by_id: currentUid, approved_by_id: null, execution_fy: null, expires_at: null, consumed_at: null, item_count: 1 },
    ];
    comp.recastAuthIdInput = 'lr-1';
    expect(comp.isLegalRecastMaker()).toBeTrue();
    expect(comp.canApproveLegalRecast()).toBeFalse();
    comp.legalRecasts = [{ ...comp.legalRecasts[0], requested_by_id: 'other-user' }];
    expect(comp.canApproveLegalRecast()).toBeTrue();
  });

  it('drops stale mutation callbacks and errors after book switch and refreshes allBookPeriods under active filter (RGR-P1-02, RGR-P2-01)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    // 1. Trigger postRun mutation, switch book before response returns -> stale response must NOT overwrite selectedRun or trigger old-book reloads
    const runTarget = comp.depreciationRuns[0];
    comp.promptPostRun(runTarget);
    comp.confirmDialog!.acknowledged = true;
    comp.confirmDialogAction();
    const postReq = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs/${runTarget.id}/post`);
    comp.selectBook('');
    expect(comp.confirmDialog).toBeNull();
    expect(comp.submitting).toBeFalse();
    postReq.flush({ ...runTarget, status: 'posted', posted_count: 1 });
    expect(comp.selectedRun).toBeNull();
    httpMock.verify();

    // 2. Re-select book, filter periods to status='open', close period -> unfiltered allBookPeriods refreshes so Reverse hides!
    comp.selectBook(bookId);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/dashboard/financial`).flush({ total_capitalised_cost: '150000', total_accumulated_depreciation: '0', total_net_book_value: '150000', approaching_eol_count: 0, fully_depreciated_active_count: 0, disposed_count: 0, total_disposal_proceeds: '0', total_disposal_gain_loss: '0' });
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/assets`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/reports/asset-depreciation`).flush([]);
    const pOpen = { id: 'p-apr', company_id: companyId, book_id: bookId, fiscal_year_label: 'FY2026-27', period: '2026-04', period_type: 'monthly', start_date: '2026-04-01', end_date: '2026-04-30', status: 'open', closed_by_id: null, closed_at: null, reopened_by_id: null, reopened_at: null, reopen_reason: null, hard_lock_requested_by_id: null, hard_lock_approved_by_id: null, hard_locked_at: null, hard_lock_reason: null, audit_issue_reference: null, created_at: '', updated_at: '' };
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`).flush([pOpen]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/depreciation-runs`).flush([]);

    comp.periodStatusFilter = 'open';
    comp.promptClosePeriod(pOpen);
    comp.confirmDialogAction();
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods/p-apr/close`).flush({ ...pOpen, status: 'closed' });
    // Both filtered AND unfiltered period refresh requests fire!
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods?status=open`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`).flush([{ ...pOpen, status: 'closed' }]);
    expect(comp.allBookPeriods[0].status).toBe('closed');
    expect(comp.openPeriods.length).toBe(0);
  });

  it('fails closed on refreshAllBookPeriods error and prevents stale concurrent period overwrites (W5REV-MED-01)', () => {
    const fixture = TestBed.createComponent(FinanceWorkspaceComponent);
    bootstrapAndSelectBook(fixture);
    const comp = fixture.componentInstance;

    const pOpen = { id: 'p-apr', company_id: companyId, book_id: bookId, fiscal_year_label: 'FY2026-27', period: '2026-04', period_type: 'monthly', start_date: '2026-04-01', end_date: '2026-04-30', status: 'open', closed_by_id: null, closed_at: null, reopened_by_id: null, reopened_at: null, reopen_reason: null, hard_lock_requested_by_id: null, hard_lock_approved_by_id: null, hard_locked_at: null, hard_lock_reason: null, audit_issue_reference: null, created_at: '', updated_at: '' };
    const pClosed = { ...pOpen, status: 'closed' };
    comp.allBookPeriods = [pOpen];
    comp.periodStatusFilter = 'open';

    // 1. Trigger filtered period close -> refreshAllBookPeriods fails -> allBookPeriods MUST clear to [] (fail-closed)
    comp.promptClosePeriod(pOpen);
    comp.confirmDialogAction();
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods/p-apr/close`).flush(pClosed);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods?status=open`).flush([]);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`).flush('Server error', { status: 500, statusText: 'Internal Server Error' });
    expect(comp.allBookPeriods).toEqual([]);
    expect(comp.openPeriods).toEqual([]);

    // 2. Concurrent race: filtered close triggers refreshAllBookPeriods (slow T1), then user clears filter & loads unfiltered (newer T2) -> slow T1 must NOT overwrite T2
    comp.allBookPeriods = [pOpen];
    comp.periodStatusFilter = 'open';
    comp.promptClosePeriod(pOpen);
    comp.confirmDialogAction();
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods/p-apr/close`).flush(pClosed);
    httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods?status=open`).flush([]);
    const slowT1 = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`);

    comp.periodStatusFilter = '';
    comp.loadPeriodsData(bookId);
    const newerT2 = httpMock.expectOne(`/api/v1/companies/${companyId}/books/${bookId}/accounting-periods`);
    newerT2.flush([pClosed]);
    expect(comp.allBookPeriods[0].status).toBe('closed');

    // Slow T1 resolves late with stale 'open' -> must be ignored!
    slowT1.flush([pOpen]);
    expect(comp.allBookPeriods[0].status).toBe('closed');
    httpMock.verify();
  });
});
