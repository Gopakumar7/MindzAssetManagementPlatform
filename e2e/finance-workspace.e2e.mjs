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
let allowInjected409Console = false;

function record(step, ok, detail) {
  results.push({ step, ok, detail });
  console.log(`[${ok ? 'PASS' : 'FAIL'}] ${step}: ${detail}`);
  if (!ok) throw new Error(`Step failed: ${step} — ${detail}`);
}

async function loginAndSelectBook(browser, email, password) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await ctx.newPage();
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      const txt = msg.text();
      const locUrl = msg.location()?.url || '';
      if (allowInjected409Console && txt.includes('409')) return;
      // Ignore only expected optional-resource 404 probes in Registry Workspace (/asset-numbering, /disposal before disposal)
      if (txt.includes('404') && (/\/asset-numbering$/.test(locUrl) || /\/disposal$/.test(locUrl))) return;
      consoleErrors.push(`[${email}] ${txt} (${locUrl})`);
    }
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

  // 3b. Real Angular Mutation Race E2E (W5REV-HIGH-03 / RGR-P1-02):
  // Intercept REAL POST **/depreciation-runs mutation on period 2026-08 (both success & error callbacks)
  // while switching books STAT-IN <-> MGMT-IFRS; MUST fail if route interceptor never matches!
  await mPage.click('#tab-runs');
  await mPage.fill('#run-period-input', '2026-08');
  let mutationSuccessDelayed = false;
  await mPage.route('**/depreciation-runs', async (route) => {
    if (route.request().method() === 'POST' && !mutationSuccessDelayed) {
      mutationSuccessDelayed = true;
      await new Promise((r) => setTimeout(r, 400));
    }
    await route.continue();
  });
  await mPage.click('button:has-text("Create Draft Run")');
  // Immediately switch to Management IFRS Book while POST /depreciation-runs is in-flight
  await mPage.selectOption('#fw-book-select', { label: 'Management IFRS Book (MGMT-IFRS · IFRS · INR)' });
  await mPage.waitForTimeout(650);
  await mPage.unroute('**/depreciation-runs');
  const staleSelectedRunCount = await mPage.locator('section[aria-label="Selected Depreciation Run"]').count();
  const staleSuccessCount = await mPage.locator('.fw-banner-success').count();
  if (!mutationSuccessDelayed) {
    throw new Error('W5REV-HIGH-03: POST **/depreciation-runs success route interceptor NEVER matched!');
  }

  // Exercise error callback path on MGMT-IFRS: intercept POST **/depreciation-runs with 350ms delay + 409 Conflict
  // while immediately switching back to STAT-IN -> stale error must NOT contaminate STAT-IN!
  await mPage.click('#tab-runs');
  await mPage.waitForSelector('#run-period-input', { timeout: 15000 });
  await mPage.fill('#run-period-input', '2026-08');
  let mutationErrorDelayed = false;
  allowInjected409Console = true;
  await mPage.route('**/depreciation-runs', async (route) => {
    if (route.request().method() === 'POST' && !mutationErrorDelayed) {
      mutationErrorDelayed = true;
      await new Promise((r) => setTimeout(r, 350));
      await route.fulfill({
        status: 409,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Simulated stale book conflict' }),
      });
      return;
    }
    await route.continue();
  });
  await mPage.click('button:has-text("Create Draft Run")');
  await mPage.selectOption('#fw-book-select', { label: 'India Statutory Book (STAT-IN · IND_AS · INR)' });
  await mPage.waitForTimeout(600);
  await mPage.unroute('**/depreciation-runs');
  allowInjected409Console = false;
  const staleErrorBanner = await mPage.locator('.fw-banner-error:has-text("Simulated stale book conflict")').count();
  if (!mutationErrorDelayed) {
    throw new Error('W5REV-HIGH-03: POST **/depreciation-runs error route interceptor NEVER matched!');
  }
  record(
    '3b. Real Mutation Race Across Book Switch (W5REV-HIGH-03 / RGR-P1-02)',
    mutationSuccessDelayed && mutationErrorDelayed && staleSelectedRunCount === 0 && staleSuccessCount === 0 && staleErrorBanner === 0,
    `Delayed POST /depreciation-runs success=${mutationSuccessDelayed} & error=${mutationErrorDelayed}; staleRun=${staleSelectedRunCount}, staleSuccess=${staleSuccessCount}, staleError=${staleErrorBanner}`
  );

  // 3. Depreciation Dry-Run Preview (2026-04)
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

  // 12 & 13. Real Registry Workspace UI Two-Step Disposal Request (Maker) + Zero AD-09 Before Approval
  // + Maker Self-Approval SoD (403) + Real Registry UI Checker Disposal Approval + No Duplicate on Repeat
  // + Exact AD-09 Entry (INR 1,500.00) in Finance Workspace UI Ledger (W5REV-HIGH-04)
  await mPage.goto(`${BASE}/`, { waitUntil: 'networkidle' });
  await mPage.waitForSelector('#book-choice', { timeout: 15000 });
  await mPage.selectOption('#book-choice', { label: 'India Statutory Book (STAT-IN · IND_AS)' }).catch(async () => {
    const statOpt = await mPage.locator('#book-choice option', { hasText: 'India Statutory Book' }).getAttribute('value');
    if (!statOpt) throw new Error('India Statutory Book option not found in Registry #book-choice');
    await mPage.selectOption('#book-choice', statOpt);
  });
  await mPage.click('button:text-is("Assets")');
  await mPage.waitForSelector('tr:has-text("AST-E2E-003") button:has-text("Details")', { timeout: 15000 });
  await mPage.click('tr:has-text("AST-E2E-003") button:has-text("Details")');
  await mPage.waitForSelector('button:has-text("Dispose Asset")', { timeout: 15000 });
  await mPage.click('button:has-text("Dispose Asset")');
  await mPage.waitForSelector('input[name="dispDate"]', { timeout: 10000 });
  await mPage.fill('input[name="dispDate"]', '2026-06-15');
  await mPage.selectOption('select[name="dispMethod"]', 'direct_sale');
  await mPage.selectOption('select[name="dispReason"]', 'sale');
  await mPage.fill('input[name="dispProceeds"]', '35000');
  await mPage.click('button:has-text("Confirm Asset Disposal")');
  await mPage.waitForSelector('.pending-approval-banner', { timeout: 15000 });

  // Wave 7 Workstream C: Maker MUST see Approve Disposal disabled + accessible #disposal-sod-notice in Registry UI
  const makerDispApproveBtn = mPage.locator('.pending-approval-banner button:has-text("Approve Disposal")');
  const makerDispDisabled = await makerDispApproveBtn.isDisabled();
  const dispSodVisible = await mPage.locator('#disposal-sod-notice').isVisible();
  if (!makerDispDisabled || !dispSodVisible) {
    throw new Error(`Registry Maker SoD UI failed: disabled=${makerDispDisabled}, #disposal-sod-notice=${dispSodVisible}`);
  }

  // CRITICAL (Journey 13a): Verify ZERO AD-09 entries exist BEFORE Checker approval in Finance Workspace UI Ledger!
  await cPage.click('#tab-register');
  await cPage.waitForSelector('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")', { timeout: 15000 });
  await cPage.click('tr:has-text("AST-E2E-003") button:has-text("Inspect Ledger")');
  await cPage.waitForFunction(
    () => (document.querySelector('section[aria-label="Asset Financial Detail"]')?.innerText ?? '').includes('No depreciation ledger entries posted'),
    { timeout: 15000 }
  );

  // Isolated negative API assertion: Maker self-approval MUST be rejected 403
  // (Registry UI does not disable Approve Disposal for the maker; APIRequestContext verifies backend 403 without polluting browser console)
  const compsRes = await browserApi(mPage, 'GET', '/api/v1/companies');
  const compId = compsRes.data.find((c) => c.code === 'E2E-CORP').id;
  const booksRes = await browserApi(mPage, 'GET', `/api/v1/companies/${compId}/books`);
  const bookId = booksRes.data.find((b) => b.book_code === 'STAT-IN').id;
  const bookAssetsRes = await browserApi(mPage, 'GET', `/api/v1/companies/${compId}/books/${bookId}/assets`);
  const dispAssetId = bookAssetsRes.data.find((a) => a.asset_number === 'AST-E2E-003').asset_id;
  const makerCookies = await makerSession.ctx.cookies();
  const makerCsrf = makerCookies.find((c) => c.name === 'mindzen_csrf')?.value ?? '';
  const makerSelfApp = await makerSession.ctx.request.post(
    `${BASE}/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/disposal/approve`,
    { headers: { 'X-CSRF-Token': makerCsrf } }
  );
  if (makerSelfApp.status() !== 403) {
    throw new Error(`Expected 403 for maker self-approval, got ${makerSelfApp.status()}`);
  }

  // Checker navigates to Registry Workspace UI, verifies Approve Disposal is enabled (no SoD block), and clicks it!
  await cPage.goto(`${BASE}/`, { waitUntil: 'networkidle' });
  await cPage.waitForSelector('#book-choice', { timeout: 15000 });
  const cStatOpt = await cPage.locator('#book-choice option', { hasText: 'India Statutory Book' }).getAttribute('value');
  await cPage.selectOption('#book-choice', cStatOpt);
  await cPage.click('button:text-is("Assets")');
  await cPage.waitForSelector('tr:has-text("AST-E2E-003") button:has-text("Details")', { timeout: 15000 });
  await cPage.click('tr:has-text("AST-E2E-003") button:has-text("Details")');
  await cPage.waitForSelector('.pending-approval-banner button:has-text("Approve Disposal"):not([disabled])', { timeout: 15000 });
  if ((await cPage.locator('#disposal-sod-notice').count()) !== 0) {
    throw new Error('Unexpected #disposal-sod-notice shown to independent Checker');
  }
  await cPage.click('.pending-approval-banner button:has-text("Approve Disposal")');
  await cPage.waitForFunction(
    () => !document.querySelector('.pending-approval-banner'),
    { timeout: 15000 }
  );

  // Verify repeated approval does NOT create duplicate AD-09 entries
  const checkerCookies = await checkerSession.ctx.cookies();
  const checkerCsrf = checkerCookies.find((c) => c.name === 'mindzen_csrf')?.value ?? '';
  const repeatApp = await checkerSession.ctx.request.post(
    `${BASE}/api/v1/companies/${compId}/books/${bookId}/assets/${dispAssetId}/disposal/approve`,
    { headers: { 'X-CSRF-Token': checkerCsrf } }
  );
  if (![200, 409].includes(repeatApp.status())) {
    throw new Error(`Unexpected repeat disposal approval status: ${repeatApp.status()}`);
  }
  record('12. Registry UI Two-Step Disposal Request, Maker SoD UI & Checker Approval (W5REV-HIGH-04 / Wave 7)', true, 'Maker requested via Registry modal, Maker Approve disabled + #disposal-sod-notice visible, API self-approve 403, Checker approved via Registry UI button');

  // CRITICAL (Journey 13b): Return to Finance Workspace UI Register & Ledger Drawer -> confirm exact 1,500.00 AD-09 entry (no duplicates)!
  await cPage.goto(`${BASE}/finance`, { waitUntil: 'networkidle' });
  await cPage.waitForSelector('button.fw-book-card, #tab-register', { timeout: 15000 });
  if (await cPage.locator('button.fw-book-card:has-text("India Statutory Book")').count()) {
    await cPage.click('button.fw-book-card:has-text("India Statutory Book")');
  }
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
  record('13. Zero AD-09 Before Approval & Exact Single AD-09 After Approval', ad09Ok, '0 entries while pending_approval; exactly 1 entry (2026-06, INR 1,500.00) visible in UI ledger after Checker approval & repeat check');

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
