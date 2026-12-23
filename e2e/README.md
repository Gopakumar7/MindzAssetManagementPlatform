# MindZen ALCM — Full-Stack Finance Workspace Playwright E2E Suite (`RGR-P1-06`)

## Overview
This directory contains the Git-tracked, zero-mock Playwright/Chromium E2E suite verifying all 13 critical Finance Workspace journeys against a live disposable PostgreSQL 16 + FastAPI + Angular 22 production build stack.

## Covered Journeys (15/15)
1. Maker login & explicit Accounting Book selection gate (never auto-selects).
2. Fixed Asset Register (`SL`, `WDV`, and disposal-target assets).
3. Depreciation dry-run preview (`2026-04`) + Multi-book switching during an in-flight preview (`RGR-P1-02`, verifying zero cross-book state contamination).
4. Validated draft run creation.
5. Maker/Checker SoD denial (disabled button + visible accessible `#run-sod-notice`).
6. Checker approval & ledger posting across 2 periods (`2026-04` and `2026-05`).
7. Actual LIFO reversal execution on a 2-period ledger (clicking `Reverse`, submitting modal, verifying compensating entry and promotion of `2026-04` to LIFO-top).
8. Period close (`2026-04`) performed while `Period Status = Open` filter is active, plus immediate verification in Register Ledger Drawer that `Reverse` button disappears on `2026-04` (`RGR-P2-01`).
9. Hard-lock request (Maker) + requester SoD disabled + Checker Hard-Lock Approval (`hard_locked`).
10. Reopen & Re-close (`closed -> hard-lock pending -> open -> closed`) on `2026-05`.
11. Audit Trail verification.
12. Two-step disposal request (Maker), maker self-approval `403`, and Checker approval (`200`).
13. Explicit verification of zero AD-09 depreciation entries before Checker approval (both API AND Finance Workspace UI Ledger Drawer `"No depreciation ledger entries posted"`) and exact AD-09 pro-rata entry (`INR 1,500.00`) in API & UI ledger after Checker approval.

## Reproducible Execution (Disposable Stack)
1. Start disposable PG16:
   ```bash
   docker run -d --name mindzen-e2e-pg16 -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=mindzen_e2e -p 127.0.0.1:55435:5432 postgres:16-alpine
   ```
2. Run Alembic migrations to `head` and seed (note `seed_e2e.py` uses `E2E_DATABASE_URL` and refuses to run against `DATABASE_URL`):
   ```bash
   DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:55435/mindzen_e2e alembic upgrade head
   E2E_DATABASE_URL=postgresql+psycopg://postgres:postgres@127.0.0.1:55435/mindzen_e2e python e2e/seed_e2e.py
   ```
3. Start FastAPI on port `18000` with `CORS_ORIGINS=http://127.0.0.1:14200,http://localhost:14200,http://host.docker.internal:14200`.
4. Build Angular production bundle and serve with `nginx:stable-alpine` using `e2e/nginx.e2e.conf` on port `14200`.
5. Run `e2e/finance-workspace.e2e.mjs` with `playwright-core` + Chromium (`CONSOLE_ERRORS > 0` or `HTTP_5XX > 0` exits non-zero).
6. Cleanup: remove disposable containers (`mindzen-e2e-pg16`, `mindzen-e2e-web`) and stop the disposable FastAPI process.
