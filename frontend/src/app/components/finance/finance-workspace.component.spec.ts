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
});
