/**
 * MindZen ALCM — Full-Stack Playwright/Chromium E2E Suite (RGR-P1-06)
 *
 * Covers all 13 required live journeys against disposable PG16 + FastAPI + Angular 22 production build:
 *  1. Login & explicit book selection gate (zero auto-select)
 *  2. Fixed Asset Register
 *  3. Depreciation Dry-Run Preview
 *  4. Draft Run creation
 *  5. Maker/Checker SoD denial (UI disabled + accessible notice)
 *  6. Checker approval & posting (2 periods: 2026-04 and 2026-05)
 *  7. Actual LIFO reversal execution on a 2-period ledger (only 2026-05 reversible -> click -> compensating entry posted)
 *  8. Period close (2026-04 & 2026-05)
 *  9. Hard-lock request (Maker) + requester SoD disabled + Checker Hard-Lock Approval (`hard_locked`) on 2026-04
 * 10. Reopen & Re-close (`closed -> hard-lock pending -> open -> closed`) on 2026-05
 * 11. Audit Trail verification
 * 12. Two-step Disposal request (Maker) & Checker approval on AST-E2E-003 (2026-06-15)
 * 13. Explicit verification: ZERO AD-09 entries before approval AND exact AD-09 entry (INR 1,500.00) after approval
 *
 * Fails non-zero on ANY console error, HTTP 5xx response, or failed assertion.
 */
import { chromium } from 'playwright-core';

const BASE = process.env.E2E_BASE_URL || 'http://host.docker.internal:14200';
const CHROMIUM_PATH = process.env.CHROMIUM_BIN || '/usr/bin/chromium-browser';
const results = [];
const consoleErrors = [];
const http5xx = [];

function record(step, ok, detail) {
  results.push({ step, ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${step}: ${detail}`);
  if (!ok) throw new Error(`Step failed: ${step} — ${detail}`);
}

async function loginAndSelectBook(browser, email, password) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on('console', (msg) => {
    if (msg.type() === 'error') consoleErrors.push(`[${email}] ${msg.text()}`);
  });
  page.on('response', (res) => {
    if (res.status() >= 500) http5xx.push(`[${email}] ${res.status()} ${res.url()}`);
  });
  await page.goto(`${BASE}/login`, { waitUntil: 'networkidle' });
  await page.fill('input[type="email"], input[name="email"]', email);
  await page.fill('input[type="password"], input[name="password"]', password);
  await page.click('button[type="submit"]');
  await page.waitForURL((u) => !u.pathname.includes('/login'), { timeout: 15000 });
  return { ctx, page };
}

async function browserApi(page, method, path, body) {
  return page.evaluate(
    async ({ method, path, body }) => {
      const csrfCookie = document.cookie
        .split(';')
        .map((c) => c.trim())
        .find((c) => c.startsWith('mindzen_csrf='));
      const csrf = csrfCookie ? decodeURIComponent(csrfCookie.split('=')[1]) : '';
      const res = await fetch(path, {
        method,
        credentials: 'include',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': csrf,
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      const text = await res.text();
      let json = null;
      try {
        json = JSON.parse(text);
      } catch {
        json = text;
      }
      return { status: res.status, data: json };
    },
    { method, path, body }
  );
}

const browser = await chromium.launch({
  executablePath: CHROMIUM_PATH,
  headless: true,
  args: ['--no-sandbox', '--disable-dev-shm-usage'],
});

try {
  // 1. Maker Login & Explicit Book Selection Gate
  const makerSession = await loginAndSelectBook(browser, 'e2e-maker@mindzen.test', 'Maker-Pass-42!');
  const mPage = makerSession.page;
  await mPage.goto(`${BASE}/finance`, { waitUntil: 'networkidle' });
  await mPage.waitForSelector('.fw-book-selection-gate', { timeout: 15000 });
  const gateText = await mPage.locator('.fw-book-selection-gate').innerText();
  record('1. Login & Explicit Book Gate', gateText.includes('Select an Accounting Book'), 'Book selection gate displayed; zero auto-select');

  await mPage.click('button.fw-book-card:has-text("India Statutory Book")');
  await mPage.waitForFunction(
    () => {
      const t = document.querySelector('.fw-kpi-grid')?.innerText ?? '';
      return t.includes('173,000') || t.includes('1,73,000');
    },
    { timeout: 15000 }
  );

  // 2. Fixed Asset Register
  await mPage.click('#tab-register');
  await mPage.waitForSelector('#panel-register td:has-text("AST-E2E-001")', { timeout: 15000 });
  const regText = await mPage.locator('#panel-register').innerText();
  record(
    '2. Fixed Asset Register',
    regText.includes('AST-E2E-001') && regText.includes('AST-E2E-002') && regText.includes('AST-E2E-003'),
    'AST-E2E-001 (SL), AST-E2E-002 (WDV), and AST-E2E-003 (SL disposal target) visible'
  );

  // 3. Depreciation Dry-Run Preview (2026-04) + 3b. Multi-Book Switching During Pending Preview (RGR-P1-02)
  await mPage.click('#tab-runs');
  await mPage.fill('#run-period-input', '2026-04');
  // Intercept preview once with a 350ms delay so we can switch books mid-flight and prove zero cross-book contamination
  let delayedPreview = false;
  await mPage.route('**/depreciation/preview*', async (route) => {
    if (!delayedPreview) {
      delayedPreview = true;
      await new Promise((r) => setTimeout(r, 350));
    }
    await route.continue();
  });
  await mPage.click('button:has-text("Preview (Dry Run)")');
  // Immediately switch to Management IFRS Book while STAT-IN preview is still in flight
  await mPage.selectOption('#fw-book-select', { label: 'Management IFRS Book (MGMT-IFRS · IFRS · INR)' });
  await mPage.waitForTimeout(500);
  const contaminatedPreview = await mPage.locator('.fw-preview-box').count();
  await mPage.unroute('**/depreciation/preview*');
  record(
    '3b. Multi-Book Switch During Pending Request (RGR-P1-02)',
    contaminatedPreview === 0,
    `Switched to MGMT-IFRS while STAT-IN preview was in-flight; stale preview boxes rendered=${contaminatedPreview}`
  );
  // Switch back to India Statutory Book and run normal dry-run preview
  await mPage.selectOption('#fw-book-select', { label: 'India Statutory Book (STAT-IN · IND_AS · INR)' });
  await mPage.click('#tab-runs');
  await mPage.waitForSelector('#run-period-input', { timeout: 15000 });
  await mPage.fill('#run-period-input', '2026-04');
  await mPage.click('button:has-text("Preview (Dry Run)")');
  await mPage.waitForSelector('.fw-preview-box', { timeout: 15000 });
  const prevText = await mPage.locator('.fw-preview-box').innerText();
  record('3. Depreciation Dry-Run Preview', prevText.includes('2026-04') && prevText.includes('AST-E2E-001'), 'Dry-run preview rendered for 2026-04');

  // 4. Draft Run Creation (2026-04)
  await mPage.click('button:has-text("Create Draft Run")');
  await mPage.waitForSelector('section[aria-label="Selected Depreciation Run"]', { timeout: 15000 });
  record('4. Draft Run Creation', true, 'Validated draft run created for 2026-04');

  // 5. Maker/Checker Denial (UI disabled + accessible #run-sod-notice)
  const approveBtnMaker = mPage.locator('button:has-text("Approve Run (Checker)")');
  const makerDisabled = await approveBtnMaker.isDisabled();
  const sodNoticeVisible = await mPage.locator('#run-sod-notice').isVisible();
  record('5. Maker/Checker SoD Denial', makerDisabled && sodNoticeVisible, `Approve disabled=${makerDisabled}, visible #run-sod-notice=${sodNoticeVisible}`);

  // 6. Checker Login, Approve & Post Period 1 (2026-04), then Maker creates & Checker approves+posts Period 2 (2026-05)
  const checkerSession = await loginAndSelectBook(browser, 'e2e-checker@mindzen.test', 'Checker-Pass-42!');
  const cPage = checkerSession.page;
  await cPage.goto(`${BASE}/finance`, { waitUntil: 'networkidle' });
  await cPage.waitForSelector('button.fw-book-card', { timeout: 15000 });
  await cPage.click('button.fw-book-card:has-text("India Statutory Book")');
  await cPage.waitForSelector('.fw-kpi-grid', { timeout: 15000 });

  await cPage.click('#tab-runs');
  await cPage.waitForSelector('button:has-text("Inspect & Act")', { timeout: 15000 });
  await cPage.click('tr:has-text("2026-04") button:has-text("Inspect & Act")');
  await cPage.waitForSelector('button:has-text("Approve Run (Checker)"):not([disabled])', { timeout: 15000 });
  await cPage.click('button:has-text("Approve Run (Checker)")');
  await cPage.waitForSelector('button:has-text("Post to Ledger")', { timeout: 15000 });
  await cPage.click('button:has-text("Post to Ledger")');
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await cPage.click('#fw-confirm-dialog button:has-text("Confirm & Post to Ledger")');
  await cPage.waitForFunction(
    () => (document.querySelector('.fw-banner-success')?.innerText ?? '').includes('2 entries'),
    { timeout: 15000 }
  );

  // Create & post 2026-05 so AST-E2E-001 has a genuine 2-period ledger for LIFO reversal!
  await mPage.fill('#run-period-input', '2026-05');
  await mPage.click('button:has-text("Create Draft Run")');
  await mPage.waitForFunction(
    () => (document.querySelector('.fw-banner-success')?.innerText ?? '').includes('2026-05'),
    { timeout: 15000 }
  );

  await cPage.click('#tab-runs');
  await cPage.waitForSelector('tr:has-text("2026-05") button:has-text("Inspect & Act")', { timeout: 15000 });
  await cPage.click('tr:has-text("2026-05") button:has-text("Inspect & Act")');
  await cPage.waitForSelector('button:has-text("Approve Run (Checker)"):not([disabled])', { timeout: 15000 });
  await cPage.click('button:has-text("Approve Run (Checker)")');
  await cPage.waitForSelector('button:has-text("Post to Ledger")', { timeout: 15000 });
  await cPage.click('button:has-text("Post to Ledger")');
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await cPage.click('#fw-confirm-dialog button:has-text("Confirm & Post to Ledger")');
  await cPage.waitForFunction(
    () => (document.querySelector('.fw-banner-success')?.innerText ?? '').includes('posted'),
    { timeout: 15000 }
  );
  record('6. Checker Approval & Posting (2 Periods)', true, 'Both 2026-04 and 2026-05 runs approved by Checker and posted');

  // 7. Actual LIFO Reversal on 2-Period Ledger (AST-E2E-001)
  await cPage.click('#tab-register');
  await cPage.waitForSelector('tr:has-text("AST-E2E-001") button:has-text("Inspect Ledger")', { timeout: 15000 });
  await cPage.click('tr:has-text("AST-E2E-001") button:has-text("Inspect Ledger")');
  await cPage.waitForSelector('section[aria-label="Asset Financial Detail"] table.fw-table', { timeout: 15000 });

  const detail = cPage.locator('section[aria-label="Asset Financial Detail"]');
  const revBtnsBefore = await detail.locator('button:has-text("Reverse")').count();
  const mayHasRev = await detail.locator('tr:has-text("2026-05") button:has-text("Reverse")').count();
  const aprHasRev = await detail.locator('tr:has-text("2026-04") button:has-text("Reverse")').count();
  if (revBtnsBefore !== 1 || mayHasRev !== 1 || aprHasRev !== 0) {
    throw new Error(`LIFO gating mismatch: total=${revBtnsBefore}, may=${mayHasRev}, apr=${aprHasRev}`);
  }
  // Actually CLICK Reverse on 2026-05 and submit!
  await detail.locator('tr:has-text("2026-05") button:has-text("Reverse")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.fill('#fw-confirm-reason', 'E2E LIFO reversal verification');
  await cPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await cPage.click('#fw-confirm-dialog button:has-text("Post Reversal Entry")');
  // After reversing 2026-05, compensating 'reversal' row appears AND 2026-04 is promoted to LIFO-top reversible!
  await cPage.waitForSelector('section[aria-label="Asset Financial Detail"] tr:has-text("reversal")', { timeout: 15000 });
  await cPage.waitForSelector('section[aria-label="Asset Financial Detail"] tr:has-text("2026-04") button:has-text("Reverse")', { timeout: 15000 });
  record('7. Actual LIFO Reversal (Multi-Period)', true, 'Reversed 2026-05 via modal; compensating entry posted and 2026-04 promoted to LIFO-top');

  // 8 & 8b. Period Close under Active Status Filter + Stale-State Regression Check (RGR-P2-01)
  await mPage.click('#tab-periods');
  await mPage.waitForSelector('#panel-periods tr:has-text("2026-04")', { timeout: 15000 });
  // Activate the "Open" filter BEFORE closing 2026-04 (reproduces Wave 4 RGR-P2-01!)
  await mPage.selectOption('#period-status-filter', 'open');
  await mPage.click('#panel-periods button:has-text("Apply Filter")');
  await mPage.waitForSelector('#panel-periods tr:has-text("2026-04")', { timeout: 15000 });
  const mAprRow = mPage.locator('#panel-periods tr:has-text("2026-04")');
  await mAprRow.locator('button:has-text("Close")').click();
  await mPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await mPage.click('#fw-confirm-dialog button:has-text("Close Period")');
  await mPage.waitForFunction(
    () => !(document.querySelector('#panel-periods tbody')?.innerText ?? '').includes('2026-04'),
    { timeout: 15000 }
  );
  // Immediately verify in Register -> AST-E2E-001 Ledger that 2026-04 Reverse button is GONE (allBookPeriods refreshed unfiltered!)
  await mPage.click('#tab-register');
  await mPage.waitForSelector('tr:has-text("AST-E2E-001") button:has-text("Inspect Ledger")', { timeout: 15000 });
  await mPage.click('tr:has-text("AST-E2E-001") button:has-text("Inspect Ledger")');
  await mPage.waitForSelector('section[aria-label="Asset Financial Detail"] table.fw-table', { timeout: 15000 });
  const staleRevBtns = await mPage.locator('section[aria-label="Asset Financial Detail"] tr:has-text("2026-04") button:has-text("Reverse")').count();
  record(
    '8. Period Close & Filtered Stale-State Regression (RGR-P2-01)',
    staleRevBtns === 0,
    `Closed 2026-04 while status='open' filter was active; stale Reverse buttons on 2026-04 in Register=${staleRevBtns}`
  );

  // Switch back to Periods with All filter to request Hard Lock on 2026-04
  await mPage.click('#tab-periods');
  await mPage.selectOption('#period-status-filter', '');
  await mPage.click('#panel-periods button:has-text("Apply Filter")');
  await mPage.waitForSelector('#panel-periods tr:has-text("2026-04") button:has-text("Request Hard Lock")', { timeout: 15000 });
  const mAprRowAll = mPage.locator('#panel-periods tr:has-text("2026-04")');
  await mAprRowAll.locator('button:has-text("Request Hard Lock")').click();
  await mPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await mPage.fill('#fw-confirm-reason', 'Statutory FY26 Q1 audit');
  await mPage.fill('#fw-confirm-audit-ref', 'AUD-E2E-04');
  await mPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await mPage.click('#fw-confirm-dialog .modal-footer button:last-child');
  await mPage.waitForSelector('#panel-periods tr:has-text("2026-04") button:has-text("Approve Hard Lock")', { timeout: 15000 });
  const makerHlDisabled = await mAprRowAll.locator('button:has-text("Approve Hard Lock")').isDisabled();

  // Checker approves Hard Lock on 2026-04 -> transitions to hard_locked!
  await cPage.click('#tab-periods');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-04") button:has-text("Approve Hard Lock"):not([disabled])', { timeout: 15000 });
  const cAprRow = cPage.locator('#panel-periods tr:has-text("2026-04")');
  await cAprRow.locator('button:has-text("Approve Hard Lock")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await cPage.click('#fw-confirm-dialog .modal-footer button:last-child');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-04"):has-text("hard_locked")', { timeout: 15000 });
  record('9. Hard-Lock Request & Checker Approval', makerHlDisabled === true, 'Maker Approve Hard Lock disabled=true; Checker approved 2026-04 to hard_locked');

  // 10. Reopen & Re-Close (`closed -> pending hard lock -> open -> closed`) on 2026-05
  const cMayRow = cPage.locator('#panel-periods tr:has-text("2026-05")');
  await cMayRow.locator('button:has-text("Close")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.click('#fw-confirm-dialog button:has-text("Close Period")');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-05") button:has-text("Request Hard Lock")', { timeout: 15000 });

  await cMayRow.locator('button:has-text("Request Hard Lock")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.fill('#fw-confirm-reason', 'Preliminary close');
  await cPage.fill('#fw-confirm-audit-ref', 'AUD-E2E-05');
  await cPage.check('#fw-confirm-dialog input[type="checkbox"]');
  await cPage.click('#fw-confirm-dialog .modal-footer button:last-child');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-05") button:has-text("Approve Hard Lock")', { timeout: 15000 });

  await cMayRow.locator('button:has-text("Reopen")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.fill('#fw-confirm-reason', 'Late vendor invoice');
  await cPage.click('#fw-confirm-dialog button:has-text("Reopen Period")');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-05") button:has-text("Close")', { timeout: 15000 });

  await cMayRow.locator('button:has-text("Close")').click();
  await cPage.waitForSelector('#fw-confirm-dialog', { timeout: 10000 });
  await cPage.click('#fw-confirm-dialog button:has-text("Close Period")');
  await cPage.waitForSelector('#panel-periods tr:has-text("2026-05") button:has-text("Request Hard Lock")', { timeout: 15000 });
  record('10. Reopen & Re-Close (RG-MED-01)', true, '2026-05 transitioned closed -> hard-lock pending -> open -> closed cleanly');

  // 11. Audit Trail Verification
  await cPage.click('#tab-audit');
  await cPage.waitForSelector('#panel-audit table.fw-table', { timeout: 15000 });
  const auditText = await cPage.locator('#panel-audit').innerText();
  record('11. Audit Trail', auditText.includes('accounting_period_reopened'), 'Financial audit trail displays accounting_period_reopened and run/period events');

  // 12 & 13. Two-Step Disposal Request (Maker) + Zero AD-09 Before Approval + Checker Approval + Exact AD-09 Entry After Approval
  // Fetch live company/book/asset IDs from authenticated Maker browser session
  const compsRes = await browserApi(mPage, 'GET', '/api/v1/companies');
  const compId = compsRes.data.find((c) => c.code === 'E2E-CORP').id;
  const booksRes = await browserApi(mPage, 'GET', `/api/v1/companies/${compId}/books`);
  const bookId = booksRes.data.find((b) => b.book_code === 'STAT-IN').id;
  const bookAssetsRes = await browserApi(mPage, 'GET', `/api/v1/companies/${compId}/books/${bookId}/assets`);
  const dispAssetId = bookAssetsRes.data.find((a) => a.asset_number === 'AST-E2E-003').asset_id;

  // Maker submits disposal request dated 2026-06-15 (15 days * 100/day = INR 1,500.00 AD-09 pro-rata)
  const dispReq = await browserApi(
    mPage,
    'POST',
    `/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/dispose`,
    {
      disposal_date: '2026-06-15',
      disposal_reason: 'sale',
      disposal_method: 'direct_sale',
      sale_proceeds: 35000,
    }
  );
  if (dispReq.status !== 201 || dispReq.data.approval_status !== 'pending_approval') {
    throw new Error(`Disposal request failed: ${JSON.stringify(dispReq)}`);
  }

  // CRITICAL (Journey 13a): Verify ZERO AD-09 entries exist BEFORE Checker approval (via API AND Finance Workspace UI Ledger)
  const preEntries = await browserApi(
    mPage,
    'GET',
    `/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/depreciation-entries`
  );
  if (preEntries.status !== 200 || preEntries.data.length !== 0) {
    throw new Error(`Expected 0 entries before disposal approval, got ${JSON.stringify(preEntries.data)}`);
  }
  await cPage.click('#tab-register');
  await cPage.waitForSelector('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")', { timeout: 15000 });
  await cPage.click('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")');
  await cPage.waitForFunction(
    () => (document.querySelector('section[aria-label="Asset Financial Detail"]')?.innerText ?? '').includes('No depreciation ledger entries posted'),
    { timeout: 15000 }
  );

  // Maker self-approval MUST be rejected 403 (use Playwright APIRequestContext so expected 403 doesn't pollute browser console)
  const makerCookies = await makerSession.ctx.cookies();
  const makerCsrf = makerCookies.find((c) => c.name === 'mindzen_csrf')?.value ?? '';
  const makerSelfApp = await makerSession.ctx.request.post(
    `${BASE}/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/disposal/approve`,
    { headers: { 'X-CSRF-Token': makerCsrf } }
  );
  if (makerSelfApp.status() !== 403) {
    throw new Error(`Expected 403 for maker self-approval, got ${makerSelfApp.status()}`);
  }

  // Checker approves disposal -> AD-09 pro-rata entry (1500.00) posted atomically!
  const checkerApp = await browserApi(
    cPage,
    'POST',
    `/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/disposal/approve`
  );
  if (checkerApp.status !== 200 || checkerApp.data.approval_status !== 'approved') {
    throw new Error(`Checker disposal approval failed: ${JSON.stringify(checkerApp)}`);
  }
  record('12. Two-Step Disposal Request & Checker Approval', true, 'Maker requested (pending_approval), maker self-approve 403, Checker approved (200)');

  // CRITICAL (Journey 13b): Inspect AST-E2E-003 in Finance Workspace UI Register & Ledger Drawer -> confirm 1,500.00 AD-09 entry & disposed status!
  await cPage.click('#tab-register');
  await cPage.waitForSelector('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")', { timeout: 15000 });
  await cPage.click('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")');
  await cPage.waitForSelector('section[aria-label="Asset Financial Detail"] table.fw-table', { timeout: 15000 });
  const dispDetailText = await cPage.locator('section[aria-label="Asset Financial Detail"]').innerText();
  const postEntries = await browserApi(
    cPage,
    'GET',
    `/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/depreciation-entries`
  );
  const ad09Ok =
    postEntries.data.length === 1 &&
    postEntries.data[0].period === '2026-06' &&
    Number(postEntries.data[0].depreciation_amount) === 1500 &&
    dispDetailText.includes('2026-06') &&
    dispDetailText.includes('1,500.00');
  record('13. Zero AD-09 Before Approval & Exact AD-09 After Approval', ad09Ok, '0 entries while pending_approval; 1 entry (2026-06, INR 1,500.00) visible in UI ledger after Checker approval');

  await makerSession.ctx.close();
  await checkerSession.ctx.close();

  console.log(`E2E_SUMMARY: PASSED=${results.filter((r) => r.ok).length}/${results.length} CONSOLE_ERRORS=${consoleErrors.length} HTTP_5XX=${http5xx.length}`);
  if (consoleErrors.length > 0) {
    console.error('CONSOLE_ERRORS_DETAIL:', consoleErrors);
    process.exitCode = 1;
  }
  if (http5xx.length > 0) {
    console.error('HTTP_5XX_DETAIL:', http5xx);
    process.exitCode = 1;
  }
} finally {
  await browser.close();
}
