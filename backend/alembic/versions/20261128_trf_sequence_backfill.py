"""Provision missing asset_transfer reference sequences for existing companies

Revision ID: 20261128_trf_sequence_backfill
Revises: 20261125_asset_transfers
Create Date: 2026-11-28 12:30:00
"""

import re
from datetime import datetime, timezone
from alembic import op
import sqlalchemy as sa

try:
    import zoneinfo
    DEFAULT_TIMEZONE = zoneinfo.ZoneInfo("Asia/Kolkata")
except Exception:
    DEFAULT_TIMEZONE = timezone.utc


revision = '20261128_trf_sequence_backfill'
down_revision = '20261125_asset_transfers'
branch_labels = None
depends_on = None

MAX_COMPANY_CODE_LENGTH = 24


def _normalize_prefix_base(raw_base: str, company_code: str | None = None) -> str:
    """Normalizes and validates Company Code for sequence prefix derivation."""
    clean = (raw_base or "").strip().upper()
    if not clean:
        raise ValueError("Company code / prefix base cannot be empty.")
    if len(clean) > MAX_COMPANY_CODE_LENGTH:
        raise ValueError(
            f"Company code '{clean}' exceeds maximum supported length of {MAX_COMPANY_CODE_LENGTH} characters."
        )
    if not re.fullmatch(r"[A-Z0-9]+(?:[_-][A-Z0-9]+)*", clean):
        raise ValueError(
            "Company code / prefix must contain only letters, digits, hyphens, or underscores."
        )
    dash_parts = clean.split("-")
    if len(dash_parts) >= 2 and any(dash_parts[i] == dash_parts[i + 1] for i in range(len(dash_parts) - 1)):
        raise ValueError(f"Prefix '{clean}' contains duplicated segments.")
    if clean.endswith("-AST") and len(clean) > 4:
        clean = clean[:-4]
    if company_code:
        cc = company_code.strip().upper()
        if clean == f"{cc}-{cc}":
            raise ValueError(f"Prefix '{clean}' contains duplicated company code '{cc}'.")
    return clean


def _build_trf_prefix(prefix_base: str) -> str:
    """Constructs '{COMPANY_CODE}-TRF' prefix without duplicating suffixes."""
    base = _normalize_prefix_base(prefix_base)
    if base.endswith("-TRF"):
        return base
    return f"{base}-TRF"


def _get_current_fiscal_year(target_date=None, start_month: int = 4) -> str:
    """Calculates Indian Financial Year string (e.g. '2026-27') evaluated in Asia/Kolkata."""
    dt = datetime.now(DEFAULT_TIMEZONE).date() if target_date is None else target_date
    year = dt.year
    month = dt.month
    if month >= start_month:
        start_yr = year
        end_yr = year + 1
    else:
        start_yr = year - 1
        end_yr = year
    return f"{start_yr}-{str(end_yr)[-2:]}"


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    fy = _get_current_fiscal_year()

    companies_table = sa.table(
        'companies',
        sa.column('id', sa.Uuid()),
        sa.column('code', sa.String()),
        sa.column('created_at', sa.DateTime()),
    )

    companies = bind.execute(
        sa.select(companies_table.c.id, companies_table.c.code).order_by(
            companies_table.c.created_at.asc(),
            companies_table.c.id.asc(),
        )
    ).fetchall()

    for row in companies:
        comp_id = row.id
        prefix = _build_trf_prefix(row.code)

        if dialect == 'postgresql':
            bind.execute(
                sa.text("""
                    INSERT INTO reference_sequences (
                        id, company_id, entity_type, fiscal_year, prefix, separator, padding,
                        current_value, is_active, created_at, updated_at
                    )
                    VALUES (
                        gen_random_uuid(),
                        :company_id,
                        'asset_transfer',
                        :fiscal_year,
                        :prefix,
                        '-',
                        5,
                        0,
                        true,
                        NOW(),
                        NOW()
                    )
                    ON CONFLICT (company_id, entity_type, fiscal_year) DO NOTHING;
                """),
                {
                    'company_id': comp_id,
                    'fiscal_year': fy,
                    'prefix': prefix,
                },
            )
        else:
            bind.execute(
                sa.text("""
                    INSERT INTO reference_sequences (
                        id, company_id, entity_type, fiscal_year, prefix, separator, padding,
                        current_value, is_active, created_at, updated_at
                    )
                    VALUES (
                        lower(hex(randomblob(16))),
                        :company_id,
                        'asset_transfer',
                        :fiscal_year,
                        :prefix,
                        '-',
                        5,
                        0,
                        1,
                        CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP
                    )
                    ON CONFLICT (company_id, entity_type, fiscal_year) DO NOTHING;
                """),
                {
                    'company_id': comp_id,
                    'fiscal_year': fy,
                    'prefix': prefix,
                },
            )


def downgrade() -> None:
    """Removes only unutilized default backfill rows created for the current fiscal year.

    Preserves any pre-existing, customized (non-default prefix/separator/padding/inactive),
    or utilized (current_value > 0 or referenced by asset_transfers) sequence rows.
    """
    bind = op.get_bind()
    fy = _get_current_fiscal_year()

    companies_table = sa.table(
        'companies',
        sa.column('id', sa.Uuid()),
        sa.column('code', sa.String()),
    )
    companies = bind.execute(sa.select(companies_table.c.id, companies_table.c.code)).fetchall()

    for row in companies:
        default_prefix = _build_trf_prefix(row.code)
        bind.execute(
            sa.text("""
                DELETE FROM reference_sequences
                WHERE company_id = :company_id
                  AND entity_type = 'asset_transfer'
                  AND fiscal_year = :fiscal_year
                  AND prefix = :prefix
                  AND separator = '-'
                  AND padding = 5
                  AND current_value = 0
                  AND is_active = :active_val
                  AND NOT EXISTS (
                      SELECT 1 FROM asset_transfers t
                      WHERE t.company_id = reference_sequences.company_id
                  );
            """),
            {
                'company_id': row.id,
                'fiscal_year': fy,
                'prefix': default_prefix,
                'active_val': True if bind.dialect.name == 'postgresql' else 1,
            },
        )
