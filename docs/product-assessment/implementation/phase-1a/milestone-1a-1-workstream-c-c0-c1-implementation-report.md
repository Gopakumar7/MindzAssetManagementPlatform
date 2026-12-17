# MindZen ALCM — Milestone 1A.1 Workstream C: Stage C0 & Stage C1 Implementation and Independent Diff Review Report

- **Report Date**: 2026-12-17
- **Repository**: `Gopakumar7/MindzAssetManagementPlatform`
- **Worktree**: `C:\Users\krgop\Documents\Projects\MindzALCM-m1a1-review`
- **Branch**: `feat/phase-1a-1-review`
- **Starting & Current HEAD**: `ca6366b84e1bbfdb154947c54beaf754d4bcdbce` (unchanged; **no commit or push performed**)
- **Authorized Scope**: **Stage C0 and Stage C1 ONLY** (Stages C2–C6 strictly excluded)

---

## 1. Stage C0 Baseline

- **Pre-change Git state**: Branch `feat/phase-1a-1-review`, HEAD `ca6366b84e1bbfdb154947c54beaf754d4bcdbce`, `0` staged, `0` modified tracked files, `20` pre-existing untracked documentation reports.
- **Environment**: Python `3.13.14`, SQLite `3.50.4` (supports `UPDATE ... RETURNING`), Docker Engine `28.1.1`, `postgres:16-alpine` cached locally.
- **Live Docker DB (`mindzen-postgres`)**: Untouched at `alembic_version = 20261120_pm_sequence_backfill` (`companies = 4`, `users = 5`, `assets = 23`).
- **Stage C0 baseline command (SQLite, `TEST_DATABASE_URL` unset)**:
  ```powershell
  pytest tests/test_goods_return_to_vendor.py tests/test_asset_assignments.py tests/test_asset_transfers_foundation.py tests/test_preventive_maintenance.py tests/test_seed_demo_data.py tests/test_milestone_1a_1_audit_and_branch_rbac.py tests/test_milestone_1a_1_stage1_security.py tests/test_milestone_1a_1_stage1_focused_corrections.py tests/test_milestone_1a_1_stage2_audit_and_constraints.py -rs --tb=short
  ```
- **Stage C0 baseline result**: **`83 passed, 2 failed`** (`56.60s`, exit code `1`). Both failures were the known pre-existing SQLite 1-second timestamp precision failures in `test_goods_return_to_vendor.py` at lines 616 and 796.

---

## 2. Stage C1 Implementation Summary

Implemented only the foundational per-asset lifecycle sequence infrastructure approved for Stage C1:
- Added `Asset.lifecycle_seq` (`BigInteger`, `nullable=False`, `default=0`, `server_default='0'`) with `CheckConstraint('lifecycle_seq >= 0', name='ck_assets_lifecycle_seq_non_negative')`.
- Added temporarily nullable `lifecycle_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)` to `AssetHistory`, `AssetAssignment`, `GoodsReturnWarehouseReceiptLine`, and `MaintenanceRequest`.
- Implemented canonical `next_asset_lifecycle_seq(db: Session, asset: Asset) -> int` in `backend/app/services.py` without migrating `record_history()` or any of the 19 lifecycle writer paths.
- Added 9 foundational unit and PostgreSQL 16 concurrency tests in `backend/tests/test_workstream_c_lifecycle_ordering.py`.

---

## 3. Exact Files Changed and Reasons

| File | Action | Diff Stat | Reason |
|---|---|---:|---|
| `backend/app/models.py` | Modified | `+6 / -0` | `Asset.lifecycle_seq` + `ck_assets_lifecycle_seq_non_negative` + temporarily nullable `lifecycle_seq` on the 4 child tables. |
| `backend/app/services.py` | Modified | `+36 / -1` | Canonical `next_asset_lifecycle_seq(db, asset)` helper + `sa_inspect` and `set_committed_value` imports. |
| `backend/tests/test_workstream_c_lifecycle_ordering.py` | Created | `+299` | 9 Stage C1 unit and PG16 concurrency tests. |
| `docs/product-assessment/implementation/phase-1a/milestone-1a-1-workstream-c-c0-c1-implementation-report.md` | Created | — | This final C0/C1 implementation and diff review report. |

---

## 4. Allocator Algorithm & ORM Synchronization Details

`next_asset_lifecycle_seq(db: Session, asset: Asset) -> int` (`backend/app/services.py:167-198`):
1. **Pending ORM asset guard**: Calls `db.flush([asset])` when `sa_inspect(asset).pending` is `True`, ensuring newly created assets exist in the transaction before `UPDATE`.
2. **Identity guard**: Raises `RuntimeError` if `asset.id is None` or `asset.company_id is None`.
3. **Atomic DB increment**: Executes `UPDATE assets SET lifecycle_seq = lifecycle_seq + 1 WHERE company_id = :cid AND id = :aid RETURNING lifecycle_seq`. Raises `RuntimeError` if `new_seq is None` (missing asset row).
4. **ORM synchronization**: Calls `set_committed_value(asset, 'lifecycle_seq', int(new_seq))` so Python-side ORM state matches the DB value without marking `lifecycle_seq` dirty (preventing redundant `UPDATE`s on flush and spurious `Asset` `updated` `AuditEvent`s).
5. **Savepoint rollback (`V2-03`)**: Callers continuing an outer transaction after a rolled-back `begin_nested()` savepoint expire `asset.lifecycle_seq` via `db.expire(asset, ['lifecycle_seq'])`.

---

## 5. Migration Details for Authorized C1 Schema Changes

- **No Alembic migration was created or executed in Stage C1.** Per the approved staged plan (`milestone-1a-1-workstream-c-implementation-plan.md`), authoring and validating the Alembic migration (including the unified 4-table `UNION ALL` backfill) is scoped to **Stage C2**. All Stage C1 SQLite and disposable PostgreSQL 16 tests create schema via `Base.metadata.create_all(engine)`.

---

## 6. SQLite Baseline vs Current Results

| Test Suite | Stage C0 Baseline | Stage C1 Current (`task-32534`) | Delta / Regression Assessment |
|---|---|---|---|
| `test_workstream_c_lifecycle_ordering.py` | N/A | **`7 passed, 2 skipped`** (`2.55s`, exit `0`) | All 7 SQLite unit tests pass; 2 PG16-only concurrency tests skipped cleanly. |
| 9-module baseline regression suite (`85` tests) | `83 passed, 2 failed` (`56.60s`, L616 & L796 of `test_goods_return_to_vendor.py`) | **`84 passed, 1 failed`** (`65.86s`, `test_goods_return_to_vendor.py`) | **Zero new regressions.** Both L616 and L796 remain subject to the pre-existing SQLite 1-second wall-clock boundary until Stage C3 migrates warehouse receipt correction guards; one of the two happened to straddle a wall-clock second boundary during this run. |

---

## 7. Disposable PostgreSQL 16 Results

- **Container**: Ephemeral `postgres:16-alpine` (`mindzen-c1-pg16`, port `127.0.0.1:55436`), removed immediately after test completion (verified via `docker ps -a`: no `mindzen-c1-pg16` remains).
- **Command (`task-32534`)**:
  ```powershell
  pytest tests/test_workstream_c_lifecycle_ordering.py tests/test_goods_return_concurrency.py tests/test_postgres_concurrency.py tests/test_goods_return_to_vendor.py tests/test_milestone_1a_1_stage2_audit_and_constraints.py -rs --tb=short
  ```
- **Exact Outcome**: **`49 passed, 0 failed, 0 skipped`** (`146.77s`, exit code `0`):
  - `tests/test_workstream_c_lifecycle_ordering.py`: **9 / 9 PASSED**
    - `test_pg16_same_asset_concurrent_allocations_monotonic_no_duplicates`: 8 concurrent threads produced exact `[1, 2, 3, 4, 5, 6, 7, 8]`, final `asset.lifecycle_seq == 8`, zero duplicates, zero deadlocks.
    - `test_pg16_different_assets_allocate_independently_without_blocking`: Asset B allocated `1` and committed while Asset A held `FOR UPDATE`, proving zero cross-asset blocking.
  - `tests/test_goods_return_concurrency.py`: **11 / 11 PASSED**
  - `tests/test_postgres_concurrency.py`: **12 / 12 PASSED**
  - `tests/test_goods_return_to_vendor.py`: **11 / 11 PASSED**
  - `tests/test_milestone_1a_1_stage2_audit_and_constraints.py`: **6 / 6 PASSED** (including 38-model mapper parity)
- **Live `mindzen-postgres` verification**: Confirmed untouched (`alembic_version = 20261120_pm_sequence_backfill`, `companies = 4`, `users = 5`, `assets = 23`).

---

## 8. Savepoint Rollback Test Evidence (`V2-03`)

Verified on **both** SQLite and disposable PostgreSQL 16 via `test_allocator_savepoint_rollback_and_v2_03_expire_recovery` (`tests/test_workstream_c_lifecycle_ordering.py:141-158`):
1. Outer transaction allocates `next_asset_lifecycle_seq(db_session, asset) == 1`.
2. Inside `with db_session.begin_nested():`, allocates `2` and raises `RuntimeError('Simulated savepoint abort')`, rolling back only the savepoint.
3. Calls `db_session.expire(asset, ['lifecycle_seq'])` (**V2-03**) and asserts `asset.lifecycle_seq == 1`.
4. Outer transaction continues, calls `next_asset_lifecycle_seq(db_session, asset)`, receives `2` (**zero gap**), commits, and verifies persisted DB `lifecycle_seq == 2`.

---

## 9. Independent Source Diff Review Findings

### Verbatim Diff (`git diff HEAD`)
```diff
diff --git a/backend/app/models.py b/backend/app/models.py
index 5adebb7..6cb7da1 100644
--- a/backend/app/models.py
+++ b/backend/app/models.py
@@ -200,6 +200,7 @@ class Asset(Base):
             name='fk_assets_company_goods_receipt_line',
         ),
         Index('ix_assets_company_serial', 'company_id', 'serial_number'),
+        CheckConstraint('lifecycle_seq >= 0', name='ck_assets_lifecycle_seq_non_negative'),
     )
@@ -223,6 +224,7 @@ class Asset(Base):
     warranty_start: Mapped[date | None] = mapped_column(Date)
     warranty_end: Mapped[date | None] = mapped_column(Date)
     notes: Mapped[str | None] = mapped_column(Text)
+    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default='0')
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
@@ -270,6 +272,7 @@ class AssetHistory(Base):
     old_value: Mapped[str | None] = mapped_column(Text)
     new_value: Mapped[str | None] = mapped_column(Text)
+    lifecycle_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
     occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
@@ -329,6 +332,7 @@ class AssetAssignment(Base):
     transfer_reason: Mapped[str | None] = mapped_column(Text)
     previous_assignment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
+    lifecycle_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
@@ -1025,6 +1029,7 @@ class GoodsReturnWarehouseReceiptLine(Base):
     corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
     corrected_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
+    lifecycle_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
@@ -1310,6 +1315,7 @@ class MaintenanceRequest(Base):
     completed_date: Mapped[date | None] = mapped_column(Date)
     cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
+    lifecycle_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
     created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

diff --git a/backend/app/services.py b/backend/app/services.py
index d0719f8..1afea71 100644
--- a/backend/app/services.py
+++ b/backend/app/services.py
@@ -4,8 +4,9 @@ from datetime import datetime, timezone
 from uuid import UUID
 from fastapi import HTTPException, status
-from sqlalchemy import func, select, update
+from sqlalchemy import func, inspect as sa_inspect, select, update
 from sqlalchemy.orm import Session
+from sqlalchemy.orm.attributes import set_committed_value
@@ -163,6 +164,40 @@ def validate_asset_relations(db: Session, company_id: UUID, category_id: UUID, s
+def next_asset_lifecycle_seq(db: Session, asset: Asset) -> int:
+    state = sa_inspect(asset)
+    if state.pending:
+        db.flush([asset])
+    if asset.id is None or asset.company_id is None:
+        raise RuntimeError('Asset must have persisted company_id and id before allocating lifecycle_seq')
+    new_seq = db.scalar(
+        update(Asset)
+        .where(Asset.company_id == asset.company_id, Asset.id == asset.id)
+        .values(lifecycle_seq=Asset.lifecycle_seq + 1)
+        .returning(Asset.lifecycle_seq)
+    )
+    if new_seq is None:
+        raise RuntimeError(
+            f'Failed to allocate lifecycle_seq: Asset ({asset.company_id}, {asset.id}) not found'
+        )
+    seq_int = int(new_seq)
+    set_committed_value(asset, 'lifecycle_seq', seq_int)
+    return seq_int
```

### Independent Review Assessment
- **Blocking defects**: **None.**
- **Verified checks**: `Asset.lifecycle_seq` default/CHECK, temporarily nullable child columns, pending-asset flush, atomic `UPDATE ... RETURNING`, `set_committed_value` synchronization (zero spurious `AuditEvent`s), rollback & savepoint recovery, missing-asset `RuntimeError`, and PG16 concurrency all verified clean.
- **Minor observation (informational)**: `next_asset_lifecycle_seq()` does not call `db.flush()` before `UPDATE` when `asset` is already persistent and dirty on other fields — which is desirable (avoids premature flush side effects) while `set_committed_value` keeps `lifecycle_seq` clean so the eventual flush does not overwrite `lifecycle_seq`.

---

## 10. Strict Scope Audit

| Exclusion Check | Verified Status |
|---|---|
| No lifecycle writer paths from the 19-writer inventory migrated (`record_history()` untouched) | **PASS** |
| No four-table historical backfill implemented | **PASS** |
| No child-table `NOT NULL`, `CHECK`, or `UNIQUE` constraints from C2/C5 added | **PASS** |
| No global lock-order changes introduced (`generate_due_work_orders()` untouched) | **PASS** |
| No warehouse receipt `FOR UPDATE` change introduced | **PASS** |
| No trigger parity or `tests/conftest.py` changes introduced | **PASS** |
| No C2, C3, C4, C5, or C6 functionality implemented | **PASS** |
| No live database, AWS, or deployment changes occurred | **PASS** |

---

## 11. Risks, Limitations & Unresolved Issues

1. **Alembic migration deferred to Stage C2**: Live/migrated databases do not yet have `lifecycle_seq` columns until Stage C2 is authorised.
2. **Pre-existing SQLite timestamp precision defect deferred to Stage C3**: Remains active until `create_warehouse_receipt()` and `correct_warehouse_receipt_line()` are migrated to `lifecycle_seq` in Stage C3.
3. **Workstream 5 pre-existing drifts**: Remain out of scope and untouched.

---

## 12. Git Status & HEAD

- **Branch**: `feat/phase-1a-1-review`
- **HEAD**: `ca6366b84e1bbfdb154947c54beaf754d4bcdbce`
- **Staged count**: `0`
- **Modified tracked count**: `2` (`backend/app/models.py`, `backend/app/services.py` — `+42 / -1`)
- **Untracked count**: `22` (`backend/tests/test_workstream_c_lifecycle_ordering.py`, this report, and `20` pre-existing documentation reports)

---

## 13. Explicit Statement on C2+ Exclusion

**Stages C2, C3, C4, C5, and C6 were NOT implemented.**

## 14. Explicit Statement on Git Checkpoint

**No `git add`, commit, push, merge, reset, stash, or deployment occurred.** Changes remain uncommitted in the isolated review worktree awaiting explicit review and authorization.
