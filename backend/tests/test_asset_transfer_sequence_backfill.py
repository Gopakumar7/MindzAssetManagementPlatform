"""
PostgreSQL 16 Migration Verification Tests for HIGH-1:
`20261128_trf_sequence_backfill`

Executes strictly against the isolated disposable PostgreSQL database
(`mindzen_transfer_concurrency_test`). Never touches the active `mindzen` database.
"""

from __future__ import annotations

import os
import subprocess
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.models import Company, ReferenceSequence
from app.reference_service import ReferenceNumberService
from app.schemas import CompanyCreate
from app.security_seed import seed_security_defaults
from app.services import create_company

EXPECTED_TEST_DB = "mindzen_transfer_concurrency_test"


def _get_isolated_pg_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url or not url.startswith("postgresql"):
        pytest.skip("TEST_DATABASE_URL (PostgreSQL) not configured")

    engine = create_engine(url, pool_pre_ping=True)
    try:
        with engine.connect() as conn:
            db_name = conn.execute(text("SELECT current_database()")).scalar()
            if db_name == "mindzen":
                raise RuntimeError("CRITICAL ABORT: Active database 'mindzen' must NEVER be used!")
            if db_name != EXPECTED_TEST_DB:
                raise RuntimeError(f"ABORT: Expected '{EXPECTED_TEST_DB}', got '{db_name}'")
    finally:
        engine.dispose()
    return url


def _run_alembic(pg_url: str, *args: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = pg_url
    result = subprocess.run(
        ["alembic", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"alembic {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}"


def _reset_to_pre_backfill(pg_url: str) -> None:
    engine = create_engine(pg_url, pool_pre_ping=True)
    try:
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    finally:
        engine.dispose()
    _run_alembic(pg_url, "upgrade", "20261125_asset_transfers")


def test_pg_backfill_existing_companies_preserves_custom_and_supports_downgrade_reupgrade():
    """Verifies existing company backfill, existing sequence preservation, downgrade, re-upgrade, and new company provisioning."""
    pg_url = _get_isolated_pg_url()
    _reset_to_pre_backfill(pg_url)

    engine = create_engine(pg_url, pool_pre_ping=True)
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    fy = ReferenceNumberService.get_fiscal_year()

    try:
        # 1. Seed pre-existing companies at revision 20261125_asset_transfers:
        #    - comp_alpha, comp_beta: NO asset_transfer sequence yet
        #    - comp_gamma: ALREADY has a customized/utilized asset_transfer sequence (current_value=42, padding=6)
        with SessionLocal() as db:
            seed_security_defaults(db)
            comp_alpha = Company(id=uuid4(), code="ALPHA", name="Alpha Corp", reference_number="PRE-0001")
            comp_beta = Company(id=uuid4(), code="BETA", name="Beta Ltd", reference_number="PRE-0002")
            comp_gamma = Company(id=uuid4(), code="GAMMA", name="Gamma Inc", reference_number="PRE-0003")
            db.add_all([comp_alpha, comp_beta, comp_gamma])
            db.flush()

            existing_seq = ReferenceSequence(
                id=uuid4(),
                company_id=comp_gamma.id,
                entity_type="asset_transfer",
                fiscal_year=fy,
                prefix="GAMMA-CUSTOM-TRF",
                separator="-",
                padding=6,
                current_value=42,
                is_active=True,
            )
            db.add(existing_seq)
            db.commit()
            alpha_id, beta_id, gamma_id = comp_alpha.id, comp_beta.id, comp_gamma.id

        # 2. Upgrade to head (runs 20261128_asset_transfer_sequence_backfill)
        _run_alembic(pg_url, "upgrade", "head")

        with SessionLocal() as db:
            for cid, expected_prefix in ((alpha_id, "ALPHA-TRF"), (beta_id, "BETA-TRF")):
                rows = db.scalars(
                    select(ReferenceSequence).where(
                        ReferenceSequence.company_id == cid,
                        ReferenceSequence.entity_type == "asset_transfer",
                        ReferenceSequence.fiscal_year == fy,
                    )
                ).all()
                assert len(rows) == 1
                assert rows[0].prefix == expected_prefix
                assert rows[0].separator == "-"
                assert rows[0].padding == 5
                assert rows[0].current_value == 0
                assert rows[0].is_active is True

            # Existing sequence on Gamma must NOT be duplicated, reset, or overwritten
            gamma_rows = db.scalars(
                select(ReferenceSequence).where(
                    ReferenceSequence.company_id == gamma_id,
                    ReferenceSequence.entity_type == "asset_transfer",
                    ReferenceSequence.fiscal_year == fy,
                )
            ).all()
            assert len(gamma_rows) == 1
            assert gamma_rows[0].prefix == "GAMMA-CUSTOM-TRF"
            assert gamma_rows[0].padding == 6
            assert gamma_rows[0].current_value == 42

        # 3. Downgrade 20261128_asset_transfer_sequence_backfill -> 20261125_asset_transfers
        _run_alembic(pg_url, "downgrade", "20261125_asset_transfers")

        with SessionLocal() as db:
            # Only unutilized default backfill rows (Alpha & Beta) are removed
            assert (
                db.scalar(
                    select(ReferenceSequence).where(
                        ReferenceSequence.company_id == alpha_id,
                        ReferenceSequence.entity_type == "asset_transfer",
                    )
                )
                is None
            )
            assert (
                db.scalar(
                    select(ReferenceSequence).where(
                        ReferenceSequence.company_id == beta_id,
                        ReferenceSequence.entity_type == "asset_transfer",
                    )
                )
                is None
            )
            # Pre-existing customized/utilized Gamma sequence MUST be preserved
            gamma_preserved = db.scalar(
                select(ReferenceSequence).where(
                    ReferenceSequence.company_id == gamma_id,
                    ReferenceSequence.entity_type == "asset_transfer",
                )
            )
            assert gamma_preserved is not None
            assert gamma_preserved.current_value == 42
            assert gamma_preserved.prefix == "GAMMA-CUSTOM-TRF"

        # 4. Re-upgrade to head and verify allocation works for every company
        _run_alembic(pg_url, "upgrade", "head")

        with SessionLocal() as db:
            num_alpha = ReferenceNumberService.allocate(db, alpha_id, "asset_transfer")
            num_beta = ReferenceNumberService.allocate(db, beta_id, "asset_transfer")
            num_gamma = ReferenceNumberService.allocate(db, gamma_id, "asset_transfer")
            db.commit()

            assert num_alpha == f"ALPHA-TRF-{fy}-00001"
            assert num_beta == f"BETA-TRF-{fy}-00001"
            assert num_gamma == f"GAMMA-CUSTOM-TRF-{fy}-000043"

        # 5. Newly created company after migration automatically gets an asset_transfer sequence
        with SessionLocal() as db:
            new_comp = create_company(
                db,
                CompanyCreate(code="DELTA", name="Delta Corp", number_prefix="DELTA"),
            )
            num_delta = ReferenceNumberService.allocate(db, new_comp.id, "asset_transfer")
            db.commit()
            assert num_delta == f"DELTA-TRF-{fy}-00001"
    finally:
        engine.dispose()
