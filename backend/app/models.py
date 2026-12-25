from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Table,
    Column,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


role_permissions = Table(
    'role_permissions',
    Base.metadata,
    Column('role_id', Uuid(as_uuid=True), ForeignKey('roles.id', ondelete='CASCADE'), primary_key=True),
    Column('permission_id', Uuid(as_uuid=True), ForeignKey('permissions.id', ondelete='CASCADE'), primary_key=True),
)


class HealthCheck(Base):
    __tablename__ = 'health_checks'

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='ok')
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class CurrencyRegistry(Base):
    __tablename__ = 'currency_registry'
    __table_args__ = (
        CheckConstraint('code = UPPER(code) AND LENGTH(code) = 3', name='ck_currency_registry_code_upper'),
        CheckConstraint('minor_unit_scale >= 0 AND minor_unit_scale <= 4', name='ck_currency_registry_minor_unit_scale'),
        CheckConstraint("rounding_mode IN ('ROUND_HALF_UP')", name='ck_currency_registry_rounding_mode'),
    )

    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    minor_unit_scale: Mapped[int] = mapped_column(Integer, nullable=False)
    rounding_mode: Mapped[str] = mapped_column(String(24), nullable=False, default='ROUND_HALF_UP', server_default='ROUND_HALF_UP')
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default='true')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class LocalizationPack(Base):
    __tablename__ = 'localization_packs'
    __table_args__ = (
        CheckConstraint(
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            name='ck_localization_packs_country_code',
        ),
        CheckConstraint('default_fy_start_month >= 1 AND default_fy_start_month <= 12', name='ck_localization_packs_fy_start_month'),
        CheckConstraint(
            "default_proration_mode IN ('full_month', 'pro_rata_daily')",
            name='ck_localization_packs_proration_mode',
        ),
        CheckConstraint(
            'default_residual_percent >= 0 AND default_residual_percent <= 100',
            name='ck_localization_packs_residual_pct',
        ),
        CheckConstraint(
            "default_accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            name='ck_localization_packs_framework',
        ),
    )

    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    version: Mapped[str] = mapped_column(String(16), nullable=False)
    country_code: Mapped[str | None] = mapped_column(String(2))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    default_currency: Mapped[str] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT'), nullable=False
    )
    default_fy_start_month: Mapped[int] = mapped_column(Integer, nullable=False)
    default_accounting_framework: Mapped[str] = mapped_column(String(32), nullable=False)
    default_proration_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    default_residual_percent: Mapped[Decimal] = mapped_column(Numeric(5, 2), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default='true')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class Company(Base):
    __tablename__ = 'companies'
    __table_args__ = (
        CheckConstraint('fiscal_year_start_month >= 1 AND fiscal_year_start_month <= 12', name='ck_companies_fy_start_month'),
        CheckConstraint(
            "depreciation_proration_mode IN ('full_month', 'pro_rata_daily')",
            name='ck_companies_depr_proration_mode',
        ),
        CheckConstraint(
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            name='ck_companies_country_code',
        ),
        CheckConstraint(
            "primary_accounting_framework IS NULL OR primary_accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            name='ck_companies_accounting_framework',
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    reference_number: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    settings: Mapped[dict] = mapped_column(JSON, nullable=False, server_default=text('\'{}\''), default=dict)
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer, nullable=False, default=4, server_default='4')
    depreciation_proration_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default='full_month', server_default='full_month'
    )
    require_disposal_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default='false')
    require_depreciation_run_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default='true')
    wdv_rate_divergence_warning_pp: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal('2.00'), server_default='2.00'
    )
    wdv_terminal_review_multiplier: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal('2.00'), server_default='2.00'
    )
    full_month_disposal_materiality_threshold: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    country_code: Mapped[str | None] = mapped_column(String(2))
    tax_jurisdiction: Mapped[str | None] = mapped_column(String(32))
    functional_currency: Mapped[str | None] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_companies_functional_currency')
    )
    local_reporting_currency: Mapped[str | None] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_companies_local_reporting_currency')
    )
    primary_accounting_framework: Mapped[str | None] = mapped_column(String(32))
    timezone: Mapped[str | None] = mapped_column(String(64))
    localization_pack_code: Mapped[str | None] = mapped_column(
        String(32), ForeignKey('localization_packs.code', ondelete='RESTRICT', name='fk_companies_localization_pack')
    )
    organization_group_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class Department(Base):
    __tablename__ = 'departments'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_departments_company_id_id'),
        UniqueConstraint('company_id', 'code', name='uq_departments_company_code'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class Site(Base):
    __tablename__ = 'sites'

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    address: Mapped[str | None] = mapped_column(Text)
    country_code: Mapped[str | None] = mapped_column(String(2))
    region_state: Mapped[str | None] = mapped_column(String(32))
    timezone: Mapped[str | None] = mapped_column(String(64))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_sites_company_id_id'),
        UniqueConstraint('company_id', 'code', name='uq_sites_company_code'),
        CheckConstraint(
            'country_code IS NULL OR (country_code = UPPER(country_code) AND LENGTH(country_code) = 2)',
            name='ck_sites_country_code',
        ),
    )


class Location(Base):
    __tablename__ = 'locations'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_locations_company_id_id'),
        UniqueConstraint('company_id', 'site_id', 'code', name='uq_locations_site_code'),
        ForeignKeyConstraint(['company_id', 'site_id'], ['sites.company_id', 'sites.id'], ondelete='RESTRICT'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    site_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    details: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class CostCenter(Base):
    __tablename__ = 'cost_centers'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_cost_centers_company_id_id'),
        UniqueConstraint('company_id', 'code', name='uq_cost_centers_company_code'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetCategory(Base):
    __tablename__ = 'asset_categories'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_categories_company_id_id'),
        UniqueConstraint('company_id', 'code', name='uq_asset_categories_company_code'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetNumberRule(Base):
    __tablename__ = 'asset_number_rules'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_number_rules_company_id_id'),
        Index(
            'uq_asset_number_rules_company_default',
            'company_id',
            unique=True,
            postgresql_where=text('category_id IS NULL'),
            sqlite_where=text('category_id IS NULL'),
        ),
        Index(
            'uq_asset_number_rules_company_category',
            'company_id',
            'category_id',
            unique=True,
            postgresql_where=text('category_id IS NOT NULL'),
            sqlite_where=text('category_id IS NOT NULL'),
        ),
        ForeignKeyConstraint(['company_id', 'category_id'], ['asset_categories.company_id', 'asset_categories.id'], ondelete='RESTRICT'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    category_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    prefix: Mapped[str] = mapped_column(String(24), nullable=False)
    separator: Mapped[str] = mapped_column(String(3), nullable=False, default='-')
    padding: Mapped[int] = mapped_column(Integer, nullable=False, default=6)
    next_value: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class Asset(Base):
    __tablename__ = 'assets'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_assets_company_id_id'),
        UniqueConstraint('company_id', 'asset_number', name='uq_assets_company_asset_number'),
        UniqueConstraint('company_id', 'id', 'category_id', name='uq_assets_company_id_category'),
        ForeignKeyConstraint(['company_id', 'category_id'], ['asset_categories.company_id', 'asset_categories.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'site_id'], ['sites.company_id', 'sites.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'location_id'], ['locations.company_id', 'locations.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'responsible_department_id'], ['departments.company_id', 'departments.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'cost_center_id'], ['cost_centers.company_id', 'cost_centers.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_line_id'],
            ['goods_receipt_lines.company_id', 'goods_receipt_lines.id'],
            ondelete='RESTRICT',
            name='fk_assets_company_goods_receipt_line',
        ),
        Index('ix_assets_company_serial', 'company_id', 'serial_number'),
        CheckConstraint('lifecycle_seq >= 0', name='ck_assets_lifecycle_seq_non_negative'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    category_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    asset_number: Mapped[str] = mapped_column(String(80), nullable=False)
    serial_number: Mapped[str | None] = mapped_column(String(120))
    manufacturer: Mapped[str | None] = mapped_column(String(120))
    model: Mapped[str | None] = mapped_column(String(120))
    acquisition_date: Mapped[date | None] = mapped_column(Date)
    acquisition_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='in_stock')
    site_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    responsible_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    cost_center_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    custodian_name: Mapped[str | None] = mapped_column(String(160))
    vendor_reference: Mapped[str | None] = mapped_column(String(160))
    invoice_reference: Mapped[str | None] = mapped_column(String(160))
    goods_receipt_line_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    warranty_start: Mapped[date | None] = mapped_column(Date)
    warranty_end: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    transfers: Mapped[list['AssetTransfer']] = relationship(
        'AssetTransfer',
        back_populates='asset',
        foreign_keys='[AssetTransfer.company_id, AssetTransfer.asset_id]',
        primaryjoin='and_(Asset.company_id == AssetTransfer.company_id, Asset.id == AssetTransfer.asset_id)',
        overlaps='company',
    )


class AssetDepartmentUsage(Base):
    __tablename__ = 'asset_department_usages'
    __table_args__ = (
        ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'department_id'], ['departments.company_id', 'departments.id'], ondelete='RESTRICT'),
        Index(
            'uq_asset_department_usage_active',
            'asset_id',
            'department_id',
            unique=True,
            postgresql_where=text('ended_at IS NULL'),
            sqlite_where=text('ended_at IS NULL'),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    department_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    purpose: Mapped[str | None] = mapped_column(String(300))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AssetHistory(Base):
    __tablename__ = 'asset_history'
    __table_args__ = (
        CheckConstraint('lifecycle_seq > 0', name='ck_asset_history_lifecycle_seq_positive'),
        UniqueConstraint('company_id', 'asset_id', 'lifecycle_seq', name='uq_asset_history_company_asset_seq'),
        ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    field_name: Mapped[str | None] = mapped_column(String(80))
    old_value: Mapped[str | None] = mapped_column(Text)
    new_value: Mapped[str | None] = mapped_column(Text)
    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class AssetAssignment(Base):
    __tablename__ = 'asset_assignments'
    __table_args__ = (
        CheckConstraint("status IN ('active', 'returned', 'transferred')", name='ck_asset_assignments_status'),
        CheckConstraint(
            "(status = 'active' AND ended_at IS NULL) OR (status != 'active' AND ended_at IS NOT NULL)",
            name='ck_asset_assignments_end_state',
        ),
        CheckConstraint(
            "next_asset_status IS NULL OR next_asset_status IN ('in_stock', 'maintenance')",
            name='ck_asset_assignments_next_asset_status',
        ),
        CheckConstraint('lifecycle_seq > 0', name='ck_asset_assignments_lifecycle_seq_positive'),
        UniqueConstraint('company_id', 'asset_id', 'lifecycle_seq', name='uq_asset_assignments_company_asset_seq'),
        ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(
            ['company_id', 'responsible_department_id'],
            ['departments.company_id', 'departments.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(['company_id', 'location_id'], ['locations.company_id', 'locations.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(
            ['company_id', 'recipient_id'],
            ['company_memberships.company_id', 'company_memberships.user_id'],
            ondelete='RESTRICT',
        ),
        Index(
            'uq_asset_assignments_active',
            'asset_id',
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    recipient_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    responsible_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    effective_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='active')
    notes: Mapped[str | None] = mapped_column(Text)
    reference: Mapped[str | None] = mapped_column(String(160))
    handover_date: Mapped[date | None] = mapped_column(Date)
    handover_condition: Mapped[str | None] = mapped_column(String(80))
    included_items: Mapped[str | None] = mapped_column(Text)
    acknowledgement: Mapped[str | None] = mapped_column(Text)
    handover_notes: Mapped[str | None] = mapped_column(Text)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    return_date: Mapped[date | None] = mapped_column(Date)
    return_condition: Mapped[str | None] = mapped_column(String(80))
    return_notes: Mapped[str | None] = mapped_column(Text)
    issue_details: Mapped[str | None] = mapped_column(Text)
    next_asset_status: Mapped[str | None] = mapped_column(String(16))
    transfer_reason: Mapped[str | None] = mapped_column(Text)
    previous_assignment_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    recipient: Mapped['User'] = relationship()

    @property
    def recipient_email(self) -> str:
        return self.recipient.email


class AssetTransfer(Base):
    __tablename__ = 'asset_transfers'
    __table_args__ = (
        UniqueConstraint('company_id', 'transfer_number', name='uq_asset_transfers_company_number'),
        UniqueConstraint('company_id', 'id', name='uq_asset_transfers_company_id'),
        CheckConstraint(
            "status IN ('draft', 'pending_approval', 'approved', 'dispatched', 'completed', 'cancelled', 'rejected')",
            name='ck_asset_transfers_status',
        ),
        CheckConstraint(
            "transfer_type IN ('relocation', 'inter_site', 'department_reallocation')",
            name='ck_asset_transfers_type',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_company_asset',
        ),
        ForeignKeyConstraint(
            ['company_id', 'source_site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_site',
        ),
        ForeignKeyConstraint(
            ['company_id', 'source_location_id'],
            ['locations.company_id', 'locations.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_location',
        ),
        ForeignKeyConstraint(
            ['company_id', 'source_department_id'],
            ['departments.company_id', 'departments.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_department',
        ),
        ForeignKeyConstraint(
            ['company_id', 'source_cost_center_id'],
            ['cost_centers.company_id', 'cost_centers.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_source_cost_center',
        ),
        ForeignKeyConstraint(
            ['company_id', 'destination_site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_site',
        ),
        ForeignKeyConstraint(
            ['company_id', 'destination_location_id'],
            ['locations.company_id', 'locations.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_location',
        ),
        ForeignKeyConstraint(
            ['company_id', 'destination_department_id'],
            ['departments.company_id', 'departments.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_department',
        ),
        ForeignKeyConstraint(
            ['company_id', 'destination_cost_center_id'],
            ['cost_centers.company_id', 'cost_centers.id'],
            ondelete='RESTRICT',
            name='fk_asset_transfers_dest_cost_center',
        ),
        Index('ix_asset_transfers_company_status', 'company_id', 'status'),
        Index('ix_asset_transfers_company_asset', 'company_id', 'asset_id'),
        Index(
            'uq_asset_active_transfer',
            'company_id',
            'asset_id',
            unique=True,
            postgresql_where=text("status IN ('draft', 'pending_approval', 'approved', 'dispatched')"),
            sqlite_where=text("status IN ('draft', 'pending_approval', 'approved', 'dispatched')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    transfer_number: Mapped[str] = mapped_column(String(80), nullable=False)
    transfer_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='draft')
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)

    # Source snapshot fields
    source_site_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_cost_center_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_custodian_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    source_custodian_name: Mapped[str | None] = mapped_column(String(160))
    source_status: Mapped[str] = mapped_column(String(32), nullable=False)

    # Destination target fields
    destination_site_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    destination_location_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    destination_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    destination_cost_center_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))

    # Workflow tracking fields
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approval_notes: Mapped[str | None] = mapped_column(Text)

    dispatched_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatch_notes: Mapped[str | None] = mapped_column(Text)
    carrier_reference: Mapped[str | None] = mapped_column(String(120))
    gate_pass_number: Mapped[str | None] = mapped_column(String(80))

    received_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receipt_notes: Mapped[str | None] = mapped_column(Text)
    received_condition: Mapped[str | None] = mapped_column(String(80))
    is_returned_to_source: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    rejected_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rejection_reason: Mapped[str | None] = mapped_column(Text)

    cancelled_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(Text)

    # Relationships
    company: Mapped['Company'] = relationship('Company', foreign_keys=[company_id])
    asset: Mapped['Asset'] = relationship(
        'Asset',
        back_populates='transfers',
        foreign_keys=[company_id, asset_id],
        primaryjoin='and_(AssetTransfer.company_id == Asset.company_id, AssetTransfer.asset_id == Asset.id)',
        overlaps='company',
    )
    created_by: Mapped['User'] = relationship('User', foreign_keys=[created_by_id])
    approved_by: Mapped['User | None'] = relationship('User', foreign_keys=[approved_by_id])
    dispatched_by: Mapped['User | None'] = relationship('User', foreign_keys=[dispatched_by_id])
    received_by: Mapped['User | None'] = relationship('User', foreign_keys=[received_by_id])
    rejected_by: Mapped['User | None'] = relationship('User', foreign_keys=[rejected_by_id])
    cancelled_by: Mapped['User | None'] = relationship('User', foreign_keys=[cancelled_by_id])
    source_custodian: Mapped['User | None'] = relationship('User', foreign_keys=[source_custodian_id])
    source_site: Mapped['Site | None'] = relationship('Site', foreign_keys=[company_id, source_site_id], primaryjoin='and_(AssetTransfer.company_id == Site.company_id, AssetTransfer.source_site_id == Site.id)', viewonly=True)
    source_location: Mapped['Location | None'] = relationship('Location', foreign_keys=[company_id, source_location_id], primaryjoin='and_(AssetTransfer.company_id == Location.company_id, AssetTransfer.source_location_id == Location.id)', viewonly=True)
    source_department: Mapped['Department | None'] = relationship('Department', foreign_keys=[company_id, source_department_id], primaryjoin='and_(AssetTransfer.company_id == Department.company_id, AssetTransfer.source_department_id == Department.id)', viewonly=True)
    source_cost_center: Mapped['CostCenter | None'] = relationship('CostCenter', foreign_keys=[company_id, source_cost_center_id], primaryjoin='and_(AssetTransfer.company_id == CostCenter.company_id, AssetTransfer.source_cost_center_id == CostCenter.id)', viewonly=True)
    destination_site: Mapped['Site'] = relationship('Site', foreign_keys=[company_id, destination_site_id], primaryjoin='and_(AssetTransfer.company_id == Site.company_id, AssetTransfer.destination_site_id == Site.id)', viewonly=True)
    destination_location: Mapped['Location'] = relationship('Location', foreign_keys=[company_id, destination_location_id], primaryjoin='and_(AssetTransfer.company_id == Location.company_id, AssetTransfer.destination_location_id == Location.id)', viewonly=True)
    destination_department: Mapped['Department | None'] = relationship('Department', foreign_keys=[company_id, destination_department_id], primaryjoin='and_(AssetTransfer.company_id == Department.company_id, AssetTransfer.destination_department_id == Department.id)', viewonly=True)
    destination_cost_center: Mapped['CostCenter | None'] = relationship('CostCenter', foreign_keys=[company_id, destination_cost_center_id], primaryjoin='and_(AssetTransfer.company_id == CostCenter.company_id, AssetTransfer.destination_cost_center_id == CostCenter.id)', viewonly=True)


class Supplier(Base):
    __tablename__ = 'suppliers'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_suppliers_company_id_id'),
        UniqueConstraint('company_id', 'code', name='uq_suppliers_company_code'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(64))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PurchaseOrder(Base):
    __tablename__ = 'purchase_orders'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_purchase_orders_company_id_id'),
        UniqueConstraint('company_id', 'id', 'supplier_id', name='uq_purchase_orders_company_id_supplier'),
        UniqueConstraint('company_id', 'order_number', name='uq_purchase_orders_company_number'),
        CheckConstraint(
            "status IN ('open', 'partially_received', 'received', 'cancelled')",
            name='ck_purchase_orders_status',
        ),
        CheckConstraint(
            "origin IN ('INTERNAL', 'EXTERNAL')",
            name='ck_purchase_orders_origin',
        ),
        CheckConstraint(
            "(origin = 'INTERNAL' AND source_system IS NULL AND source_instance_id IS NULL AND external_reference IS NULL AND external_system_id IS NULL AND external_last_synced_at IS NULL AND external_updated_at IS NULL AND external_payload_hash IS NULL) OR "
            "(origin = 'EXTERNAL' AND source_system IS NOT NULL AND source_instance_id IS NOT NULL AND external_reference IS NOT NULL)",
            name='ck_purchase_orders_origin_fields',
        ),
        Index(
            'uq_purchase_orders_company_source_ext_id',
            'company_id', 'source_system', 'source_instance_id', 'external_system_id',
            unique=True,
            postgresql_where=text("external_system_id IS NOT NULL"),
        ),
        Index(
            'uq_purchase_orders_company_source_ext_ref',
            'company_id', 'source_system', 'source_instance_id', 'external_reference',
            unique=True,
            postgresql_where=text("external_system_id IS NULL AND external_reference IS NOT NULL"),
        ),
        ForeignKeyConstraint(['company_id', 'supplier_id'], ['suppliers.company_id', 'suppliers.id'], ondelete='RESTRICT'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    order_number: Mapped[str] = mapped_column(String(64), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default='INTERNAL', server_default='INTERNAL')
    source_system: Mapped[str | None] = mapped_column(String(64))
    source_instance_id: Mapped[str | None] = mapped_column(String(64))
    external_reference: Mapped[str | None] = mapped_column(String(64))
    external_system_id: Mapped[str | None] = mapped_column(String(128))
    external_last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    external_payload_hash: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default='open')
    ordered_date: Mapped[date] = mapped_column(Date, nullable=False)
    expected_date: Mapped[date | None] = mapped_column(Date)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'))
    cancellation_reason: Mapped[str | None] = mapped_column(Text)


class PurchaseOrderLine(Base):
    __tablename__ = 'purchase_order_lines'
    __table_args__ = (
        UniqueConstraint('company_id', 'purchase_order_id', 'id', name='uq_purchase_order_lines_company_order_id'),
        CheckConstraint('quantity_ordered > 0', name='ck_purchase_order_lines_quantity'),
        CheckConstraint('unit_cost >= 0', name='ck_purchase_order_lines_unit_cost'),
        CheckConstraint('line_number IS NULL OR line_number > 0', name='ck_purchase_order_lines_line_number'),
        Index(
            'uq_purchase_order_lines_order_ext_line',
            'purchase_order_id', 'external_line_id',
            unique=True,
            postgresql_where=text("external_line_id IS NOT NULL"),
        ),
        Index(
            'uq_purchase_order_lines_order_line_num',
            'purchase_order_id', 'line_number',
            unique=True,
            postgresql_where=text("line_number IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ['company_id', 'purchase_order_id'],
            ['purchase_orders.company_id', 'purchase_orders.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'category_id'],
            ['asset_categories.company_id', 'asset_categories.id'],
            ondelete='RESTRICT',
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    category_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    description: Mapped[str] = mapped_column(String(300), nullable=False)
    quantity_ordered: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_cost: Mapped[float] = mapped_column(Numeric(14, 2), nullable=False)
    external_line_id: Mapped[str | None] = mapped_column(String(64))
    line_number: Mapped[int | None] = mapped_column(Integer)


class GoodsReceipt(Base):
    __tablename__ = 'goods_receipts'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_receipts_company_id_id'),
        UniqueConstraint(
            'company_id', 'id', 'purchase_order_id',
            name='uq_goods_receipts_company_id_order',
        ),
        UniqueConstraint('company_id', 'receipt_number', name='uq_goods_receipts_company_number'),
        CheckConstraint(
            "status IN ('completed', 'partially_reversed', 'reversed')",
            name='ck_goods_receipts_status',
        ),
        ForeignKeyConstraint(
            ['company_id', 'purchase_order_id'],
            ['purchase_orders.company_id', 'purchase_orders.id'],
            ondelete='RESTRICT',
        ),
        Index('ix_goods_receipts_company_status', 'company_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    receipt_number: Mapped[str] = mapped_column(String(64), nullable=False)
    received_date: Mapped[date] = mapped_column(Date, nullable=False)
    delivery_reference: Mapped[str | None] = mapped_column(String(160))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default='completed')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoodsReceiptLine(Base):
    __tablename__ = 'goods_receipt_lines'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_receipt_lines_company_id_id'),
        UniqueConstraint(
            'company_id', 'goods_receipt_id', 'purchase_order_line_id',
            name='uq_goods_receipt_lines_receipt_order_line',
        ),
        UniqueConstraint('company_id', 'id', 'goods_receipt_id', name='uq_goods_receipt_lines_company_id_receipt'),
        CheckConstraint('quantity_received > 0', name='ck_goods_receipt_lines_received'),
        CheckConstraint(
            'quantity_rejected >= 0 AND quantity_rejected <= quantity_received',
            name='ck_goods_receipt_lines_rejected',
        ),
        CheckConstraint(
            'quantity_reversed >= 0 AND quantity_reversed <= (quantity_received - quantity_rejected)',
            name='ck_goods_receipt_lines_reversed',
        ),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_id', 'purchase_order_id'],
            ['goods_receipts.company_id', 'goods_receipts.id', 'goods_receipts.purchase_order_id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'purchase_order_id', 'purchase_order_line_id'],
            ['purchase_order_lines.company_id', 'purchase_order_lines.purchase_order_id', 'purchase_order_lines.id'],
            ondelete='RESTRICT',
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    goods_receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    purchase_order_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    quantity_received: Mapped[int] = mapped_column(Integer, nullable=False)
    quantity_rejected: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    quantity_reversed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    discrepancy_notes: Mapped[str | None] = mapped_column(Text)


class GoodsReceiptReversal(Base):
    __tablename__ = 'goods_receipt_reversals'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_receipt_reversals_company_id'),
        UniqueConstraint('company_id', 'id', 'goods_receipt_id', 'purchase_order_id', name='uq_goods_receipt_reversals_lineage'),
        ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_id', 'purchase_order_id'],
            ['goods_receipts.company_id', 'goods_receipts.id', 'goods_receipts.purchase_order_id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversals_receipt',
        ),
        ForeignKeyConstraint(
            ['company_id', 'purchase_order_id'],
            ['purchase_orders.company_id', 'purchase_orders.id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversals_order',
        ),
        ForeignKeyConstraint(['reversed_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_receipt_reversals_user'),
        Index('ix_goods_receipt_reversals_company_receipt', 'company_id', 'goods_receipt_id'),
        Index('ix_goods_receipt_reversals_company_order', 'company_id', 'purchase_order_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    goods_receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    reversal_reference: Mapped[str | None] = mapped_column(String(80))  # Reserved for Milestone 2E.3 GRR
    reversed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    reversed_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoodsReceiptReversalLine(Base):
    __tablename__ = 'goods_receipt_reversal_lines'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_receipt_reversal_lines_company_id'),
        UniqueConstraint('company_id', 'id', 'goods_receipt_line_id', name='uq_goods_receipt_reversal_lines_company_id_line'),
        ForeignKeyConstraint(['reversal_id'], ['goods_receipt_reversals.id'], ondelete='CASCADE', name='fk_goods_receipt_reversal_lines_rev'),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_line_id'],
            ['goods_receipt_lines.company_id', 'goods_receipt_lines.id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversal_lines_receipt_line',
        ),
        ForeignKeyConstraint(
            ['purchase_order_line_id'],
            ['purchase_order_lines.id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversal_lines_order_line',
        ),
        CheckConstraint('quantity_reversed > 0', name='ck_goods_receipt_reversal_lines_qty_gt_zero'),
        Index('ix_goods_receipt_reversal_lines_rev', 'reversal_id'),
        Index('ix_goods_receipt_reversal_lines_grl', 'goods_receipt_line_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    reversal_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    goods_receipt_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    purchase_order_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    quantity_reversed: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoodsReceiptReversalAsset(Base):
    __tablename__ = 'goods_receipt_reversal_assets'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_receipt_reversal_assets_company_id'),
        UniqueConstraint('company_id', 'asset_id', name='uq_goods_receipt_reversal_assets_company_asset'),
        UniqueConstraint('company_id', 'id', 'reversal_id', 'reversal_line_id', 'goods_receipt_line_id', 'asset_id', name='uq_goods_receipt_reversal_assets_lineage'),
        ForeignKeyConstraint(['reversal_id'], ['goods_receipt_reversals.id'], ondelete='CASCADE', name='fk_goods_receipt_reversal_assets_rev'),
        ForeignKeyConstraint(
            ['company_id', 'reversal_line_id', 'goods_receipt_line_id'],
            ['goods_receipt_reversal_lines.company_id', 'goods_receipt_reversal_lines.id', 'goods_receipt_reversal_lines.goods_receipt_line_id'],
            ondelete='CASCADE',
            name='fk_goods_receipt_reversal_assets_rev_line',
        ),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_line_id'],
            ['goods_receipt_lines.company_id', 'goods_receipt_lines.id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversal_assets_receipt_line',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_goods_receipt_reversal_assets_asset',
        ),
        Index('ix_goods_receipt_reversal_assets_rev_line', 'reversal_line_id'),
        Index('ix_goods_receipt_reversal_assets_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    reversal_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    reversal_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    goods_receipt_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    asset_number: Mapped[str] = mapped_column(String(80), nullable=False)
    serial_number: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())



class GoodsReturn(Base):
    __tablename__ = 'goods_returns'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_returns_company_id_id'),
        UniqueConstraint('company_id', 'return_number', name='uq_goods_returns_company_number'),
        UniqueConstraint('company_id', 'id', 'goods_receipt_reversal_id', name='uq_goods_returns_lineage'),
        CheckConstraint(
            "status IN ('draft', 'approved', 'dispatched', 'partially_returned_to_warehouse', 'returned_to_warehouse', 'completed', 'cancelled')",
            name='ck_goods_returns_status',
        ),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_reversal_id', 'original_goods_receipt_id', 'purchase_order_id'],
            ['goods_receipt_reversals.company_id', 'goods_receipt_reversals.id', 'goods_receipt_reversals.goods_receipt_id', 'goods_receipt_reversals.purchase_order_id'],
            ondelete='RESTRICT',
            name='fk_goods_returns_reversal_lineage',
        ),
        ForeignKeyConstraint(
            ['company_id', 'purchase_order_id', 'supplier_id'],
            ['purchase_orders.company_id', 'purchase_orders.id', 'purchase_orders.supplier_id'],
            ondelete='RESTRICT',
            name='fk_goods_returns_po_supplier_lineage',
        ),
        ForeignKeyConstraint(['created_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_returns_created_by'),
        ForeignKeyConstraint(['approved_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_returns_approved_by'),
        ForeignKeyConstraint(['dispatched_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_returns_dispatched_by'),
        ForeignKeyConstraint(['completed_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_returns_completed_by'),
        ForeignKeyConstraint(['cancelled_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_goods_returns_cancelled_by'),
        Index('ix_goods_returns_company_id', 'company_id'),
        Index('ix_goods_returns_company_status', 'company_id', 'status'),
        Index('ix_goods_returns_company_reversal', 'company_id', 'goods_receipt_reversal_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    return_number: Mapped[str] = mapped_column(String(64), nullable=False)
    supplier_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    purchase_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    original_goods_receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_receipt_reversal_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    return_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='draft')
    return_reason: Mapped[str] = mapped_column(Text, nullable=False)
    vendor_reference: Mapped[str | None] = mapped_column(String(128))
    dispatch_reference: Mapped[str | None] = mapped_column(String(128))
    transport_details: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    policy_strict_approval_applied: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)

    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancellation_reason: Mapped[str | None] = mapped_column(Text)


class GoodsReturnLine(Base):
    __tablename__ = 'goods_return_lines'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_return_lines_company_id_id'),
        UniqueConstraint('company_id', 'id', 'goods_return_id', 'asset_id', name='uq_goods_return_lines_receipt_lineage'),
        ForeignKeyConstraint(
            ['company_id', 'goods_return_id', 'goods_receipt_reversal_id'],
            ['goods_returns.company_id', 'goods_returns.id', 'goods_returns.goods_receipt_reversal_id'],
            ondelete='RESTRICT',
            name='fk_goods_return_lines_grr_lineage',
        ),
        ForeignKeyConstraint(
            ['company_id', 'goods_receipt_reversal_asset_id', 'goods_receipt_reversal_id', 'goods_receipt_reversal_line_id', 'goods_receipt_line_id', 'asset_id'],
            ['goods_receipt_reversal_assets.company_id', 'goods_receipt_reversal_assets.id', 'goods_receipt_reversal_assets.reversal_id', 'goods_receipt_reversal_assets.reversal_line_id', 'goods_receipt_reversal_assets.goods_receipt_line_id', 'goods_receipt_reversal_assets.asset_id'],
            ondelete='RESTRICT',
            name='fk_goods_return_lines_reversal_asset_lineage',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_goods_return_lines_asset',
        ),
        Index('ix_goods_return_lines_company_id', 'company_id'),
        Index('ix_goods_return_lines_return', 'goods_return_id'),
        Index('ix_goods_return_lines_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    goods_return_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_receipt_reversal_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_receipt_reversal_asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_receipt_reversal_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_receipt_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    return_condition: Mapped[str] = mapped_column(String(64), nullable=False, default='as_received')
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoodsReturnAssetReservation(Base):
    __tablename__ = 'goods_return_asset_reservations'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_goods_return_asset_reservations_company_id'),
        ForeignKeyConstraint(
            ['company_id', 'goods_return_id'],
            ['goods_returns.company_id', 'goods_returns.id'],
            ondelete='RESTRICT',
            name='fk_gr_reservations_return',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_gr_reservations_asset',
        ),
        ForeignKeyConstraint(['released_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_gr_reservations_released_by'),
        Index(
            'uq_gr_asset_active_reservation',
            'company_id',
            'asset_id',
            unique=True,
            postgresql_where=text("released_at IS NULL"),
            sqlite_where=text("released_at IS NULL"),
        ),
        CheckConstraint(
            "((released_at IS NULL) AND (release_reason IS NULL) AND (released_by_id IS NULL)) OR "
            "((released_at IS NOT NULL) AND (release_reason IS NOT NULL) AND (released_by_id IS NOT NULL))",
            name='ck_gr_reservations_release_state',
        ),
        CheckConstraint(
            "(release_reason IS NULL) OR (release_reason IN ('cancelled', 'deselected', 'returned_to_warehouse', 'fulfilled'))",
            name='ck_gr_reservations_release_reason',
        ),
        CheckConstraint(
            "(released_at IS NULL) OR (released_at >= reserved_at)",
            name='ck_gr_reservations_chronology',
        ),
        Index('ix_gr_reservations_company_id', 'company_id'),
        Index('ix_gr_reservations_return', 'goods_return_id'),
        Index('ix_gr_reservations_active', 'company_id', 'asset_id', 'released_at'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_return_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    reserved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(32))
    released_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))


class GoodsReturnWarehouseReceipt(Base):
    __tablename__ = 'goods_return_warehouse_receipts'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_gr_wr_company_id_id'),
        UniqueConstraint('company_id', 'receipt_number', name='uq_gr_wr_company_number'),
        UniqueConstraint('company_id', 'id', 'goods_return_id', name='uq_gr_wr_lineage'),
        ForeignKeyConstraint(
            ['company_id', 'goods_return_id'],
            ['goods_returns.company_id', 'goods_returns.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_return',
        ),
        ForeignKeyConstraint(['received_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_gr_wr_received_by'),
        Index('ix_gr_wr_company_id', 'company_id'),
        Index('ix_gr_wr_company_return', 'company_id', 'goods_return_id'),
        Index('ix_gr_wr_company_date', 'company_id', 'receipt_date'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    goods_return_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    receipt_number: Mapped[str] = mapped_column(String(64), nullable=False)
    receipt_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    received_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    warehouse_location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    dispatch_reference: Mapped[str | None] = mapped_column(String(160))
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class GoodsReturnWarehouseReceiptLine(Base):
    __tablename__ = 'goods_return_warehouse_receipt_lines'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_gr_wr_lines_company_id_id'),
        CheckConstraint('lifecycle_seq > 0', name='ck_gr_wr_lines_lifecycle_seq_positive'),
        UniqueConstraint('company_id', 'asset_id', 'lifecycle_seq', name='uq_gr_wr_lines_company_asset_seq'),
        ForeignKeyConstraint(
            ['company_id', 'warehouse_receipt_id', 'goods_return_id'],
            ['goods_return_warehouse_receipts.company_id', 'goods_return_warehouse_receipts.id', 'goods_return_warehouse_receipts.goods_return_id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_lines_receipt_lineage',
        ),
        ForeignKeyConstraint(
            ['company_id', 'goods_return_line_id', 'goods_return_id', 'asset_id'],
            ['goods_return_lines.company_id', 'goods_return_lines.id', 'goods_return_lines.goods_return_id', 'goods_return_lines.asset_id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_lines_return_line_lineage',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_lines_asset',
        ),
        Index(
            'uq_gr_wr_lines_return_line',
            'company_id',
            'goods_return_line_id',
            unique=True,
            postgresql_where=text("is_corrected IS FALSE"),
            sqlite_where=text("is_corrected = 0"),
        ),
        Index('ix_gr_wr_lines_company_id', 'company_id'),
        Index('ix_gr_wr_lines_receipt', 'warehouse_receipt_id'),
        Index('ix_gr_wr_lines_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    warehouse_receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_return_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    goods_return_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    condition_on_return: Mapped[str] = mapped_column(String(64), nullable=False, default='intact')
    notes: Mapped[str | None] = mapped_column(Text)
    is_corrected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    correction_reason: Mapped[str | None] = mapped_column(Text)
    corrected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    corrected_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())



class GoodsReturnWarehouseReceiptCorrection(Base):
    __tablename__ = 'goods_return_warehouse_receipt_corrections'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_gr_wr_corrections_company_id_id'),
        ForeignKeyConstraint(
            ['company_id', 'goods_return_id'],
            ['goods_returns.company_id', 'goods_returns.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_corr_return',
        ),
        ForeignKeyConstraint(
            ['company_id', 'warehouse_receipt_id'],
            ['goods_return_warehouse_receipts.company_id', 'goods_return_warehouse_receipts.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_corr_receipt',
        ),
        ForeignKeyConstraint(
            ['company_id', 'warehouse_receipt_line_id'],
            ['goods_return_warehouse_receipt_lines.company_id', 'goods_return_warehouse_receipt_lines.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_corr_line',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_corr_asset',
        ),
        ForeignKeyConstraint(
            ['company_id', 'new_reservation_id'],
            ['goods_return_asset_reservations.company_id', 'goods_return_asset_reservations.id'],
            ondelete='RESTRICT',
            name='fk_gr_wr_corr_new_reservation',
        ),
        ForeignKeyConstraint(['corrected_by_id'], ['users.id'], ondelete='RESTRICT', name='fk_gr_wr_corr_user'),
        Index('ix_gr_wr_corr_company_id', 'company_id'),
        Index('ix_gr_wr_corr_receipt', 'warehouse_receipt_id'),
        Index('ix_gr_wr_corr_line', 'warehouse_receipt_line_id'),
        Index('ix_gr_wr_corr_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    goods_return_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    warehouse_receipt_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    warehouse_receipt_line_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    correction_reason: Mapped[str] = mapped_column(Text, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    corrected_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    corrected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    previous_asset_status: Mapped[str] = mapped_column(String(32), nullable=False)
    resulting_asset_status: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_reservation_state: Mapped[str] = mapped_column(String(64), nullable=False)
    reservation_outcome: Mapped[str] = mapped_column(String(64), nullable=False)
    new_reservation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))


class AssetServiceContract(Base):
    __tablename__ = 'asset_service_contracts'
    __table_args__ = (
        CheckConstraint("contract_type IN ('warranty', 'amc')", name='ck_asset_service_contracts_type'),
        CheckConstraint("status IN ('active', 'cancelled')", name='ck_asset_service_contracts_status'),
        CheckConstraint('end_date >= start_date', name='ck_asset_service_contracts_date_range'),
        ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(['company_id', 'supplier_id'], ['suppliers.company_id', 'suppliers.id'], ondelete='RESTRICT'),
        UniqueConstraint('company_id', 'id', name='uq_asset_service_contracts_company_id'),
        UniqueConstraint(
            'company_id', 'asset_id', 'reference_number',
            name='uq_asset_service_contracts_asset_reference',
        ),
        Index('ix_asset_service_contracts_company_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    supplier_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    contract_type: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_name: Mapped[str | None] = mapped_column(String(160))
    reference_number: Mapped[str | None] = mapped_column(String(160))
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    coverage_description: Mapped[str | None] = mapped_column(Text)
    support_contact: Mapped[str | None] = mapped_column(String(320))
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='active')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PreventiveMaintenancePlan(Base):
    __tablename__ = 'preventive_maintenance_plans'
    __table_args__ = (
        CheckConstraint("status IN ('active', 'inactive', 'archived')", name='ck_pm_plans_status'),
        CheckConstraint(
            "recurrence_type IN ('daily', 'weekly', 'monthly', 'quarterly', 'semi_annually', 'yearly', 'custom')",
            name='ck_pm_plans_recurrence',
        ),
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name='ck_pm_plans_priority'),
        CheckConstraint(
            'effective_end_date IS NULL OR effective_end_date >= effective_start_date',
            name='ck_pm_plans_effective_dates',
        ),
        CheckConstraint(
            "recurrence_type != 'custom' OR (interval_days IS NOT NULL AND interval_days > 0)",
            name='ck_pm_plans_interval_days',
        ),
        CheckConstraint(
            'estimated_duration_minutes IS NULL OR estimated_duration_minutes > 0',
            name='ck_pm_plans_duration',
        ),
        UniqueConstraint('company_id', 'plan_reference', name='uq_pm_plans_company_ref'),
        UniqueConstraint('company_id', 'id', name='uq_pm_plans_company_id'),
        Index('ix_pm_plans_company_status', 'company_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    plan_reference: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    maintenance_type: Mapped[str] = mapped_column(String(32), nullable=False, default='preventive_service')
    recurrence_type: Mapped[str] = mapped_column(String(32), nullable=False)
    interval_days: Mapped[int | None] = mapped_column(Integer)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default='normal')
    estimated_duration_minutes: Mapped[int | None] = mapped_column(Integer)
    effective_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    effective_end_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='active')
    default_assignee_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class PreventivePlanAsset(Base):
    __tablename__ = 'preventive_plan_assets'
    __table_args__ = (
        ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='CASCADE',
        ),
        UniqueConstraint('company_id', 'plan_id', 'asset_id', name='uq_pm_plan_assets'),
        Index('ix_pm_plan_assets_plan', 'company_id', 'plan_id'),
        Index('ix_pm_plan_assets_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PreventivePlanChecklist(Base):
    __tablename__ = 'preventive_plan_checklists'
    __table_args__ = (
        CheckConstraint(
            "response_type IN ('pass_fail', 'completed', 'numeric', 'text')",
            name='ck_pm_plan_checklist_type',
        ),
        ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        UniqueConstraint('company_id', 'id', name='uq_pm_plan_checklists_company_id'),
        Index('ix_pm_plan_checklists_plan', 'company_id', 'plan_id', 'display_order'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    item_description: Mapped[str] = mapped_column(String(500), nullable=False)
    response_type: Mapped[str] = mapped_column(String(32), nullable=False, default='pass_fail')
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PreventiveMaintenanceSchedule(Base):
    __tablename__ = 'preventive_maintenance_schedules'
    __table_args__ = (
        CheckConstraint(
            "status IN ('scheduled', 'generated', 'skipped', 'completed')",
            name='ck_pm_schedules_status',
        ),
        ForeignKeyConstraint(
            ['company_id', 'plan_id'],
            ['preventive_maintenance_plans.company_id', 'preventive_maintenance_plans.id'],
            ondelete='CASCADE',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='CASCADE',
        ),
        UniqueConstraint('company_id', 'plan_id', 'asset_id', 'scheduled_date', name='uq_pm_schedule_occurrence'),
        UniqueConstraint('company_id', 'id', name='uq_pm_schedules_company_id'),
        Index('ix_pm_schedules_date', 'company_id', 'scheduled_date'),
        Index('ix_pm_schedules_status', 'company_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    scheduled_date: Mapped[date] = mapped_column(Date, nullable=False)
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='scheduled')
    work_order_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    generated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class MaintenanceRequest(Base):
    __tablename__ = 'maintenance_requests'
    __table_args__ = (
        CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')", name='ck_maintenance_requests_priority'),
        CheckConstraint("status IN ('open', 'in_progress', 'resolved', 'closed')", name='ck_maintenance_requests_status'),
        CheckConstraint("origin IN ('corrective', 'preventive')", name='ck_maintenance_requests_origin'),
        CheckConstraint('cost IS NULL OR cost >= 0', name='ck_maintenance_requests_cost'),
        CheckConstraint(
            "(status NOT IN ('resolved', 'closed')) OR (completed_date IS NOT NULL)",
            name='ck_maintenance_requests_completed_date',
        ),
        CheckConstraint('lifecycle_seq > 0', name='ck_maint_requests_lifecycle_seq_positive'),
        UniqueConstraint('company_id', 'asset_id', 'lifecycle_seq', name='uq_maint_requests_company_asset_seq'),
        ForeignKeyConstraint(['company_id', 'asset_id'], ['assets.company_id', 'assets.id'], ondelete='RESTRICT'),
        ForeignKeyConstraint(
            ['company_id', 'assignee_id'],
            ['company_memberships.company_id', 'company_memberships.user_id'],
            ondelete='RESTRICT',
        ),
        UniqueConstraint('company_id', 'id', name='uq_maintenance_requests_company_id'),
        UniqueConstraint('company_id', 'work_order_number', name='uq_maintenance_requests_work_order_number'),
        Index('ix_maintenance_requests_company_status', 'company_id', 'status'),
        Index('ix_maintenance_requests_company_asset', 'company_id', 'asset_id'),
        Index('ix_maintenance_requests_plan', 'company_id', 'preventive_plan_id'),
        Index(
            'uq_maint_requests_schedule_occurrence',
            'company_id',
            'schedule_occurrence_id',
            unique=True,
            postgresql_where=text('schedule_occurrence_id IS NOT NULL'),
            sqlite_where=text('schedule_occurrence_id IS NOT NULL'),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requester_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    assignee_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    work_order_number: Mapped[str | None] = mapped_column(String(32))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default='corrective', server_default='corrective')
    preventive_plan_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey('preventive_maintenance_plans.id', ondelete='SET NULL'),
    )
    schedule_occurrence_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey('preventive_maintenance_schedules.id', ondelete='SET NULL'),
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    issue_description: Mapped[str] = mapped_column(Text, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default='normal')
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='open')
    reported_date: Mapped[date] = mapped_column(Date, nullable=False)
    diagnosis: Mapped[str | None] = mapped_column(Text)
    work_performed: Mapped[str | None] = mapped_column(Text)
    resolution_notes: Mapped[str | None] = mapped_column(Text)
    completed_date: Mapped[date | None] = mapped_column(Date)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    lifecycle_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class MaintenanceChecklistItem(Base):
    __tablename__ = 'maintenance_checklist_items'
    __table_args__ = (
        CheckConstraint(
            "response_type IN ('pass_fail', 'completed', 'numeric', 'text')",
            name='ck_maint_checklist_resp_type',
        ),
        ForeignKeyConstraint(
            ['company_id', 'work_order_id'],
            ['maintenance_requests.company_id', 'maintenance_requests.id'],
            ondelete='CASCADE',
        ),
        UniqueConstraint('company_id', 'id', name='uq_maint_checklist_items_company_id'),
        Index('ix_maint_checklists_wo', 'company_id', 'work_order_id', 'display_order'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    work_order_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    template_item_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    item_description: Mapped[str] = mapped_column(String(500), nullable=False)
    response_type: Mapped[str] = mapped_column(String(32), nullable=False, default='pass_fail')
    is_critical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    response_value: Mapped[str | None] = mapped_column(String(255))
    remarks: Mapped[str | None] = mapped_column(Text)
    is_completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completed_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class User(Base):
    __tablename__ = 'users'
    __table_args__ = (Index('uq_users_email_lower', text('lower(email)'), unique=True),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Role(Base):
    __tablename__ = 'roles'
    __table_args__ = (
        UniqueConstraint('scope', 'code', name='uq_roles_scope_code'),
        CheckConstraint("scope IN ('system', 'company')", name='ck_roles_scope'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)


class Permission(Base):
    __tablename__ = 'permissions'

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    code: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(String(240), nullable=False)


class CompanyMembership(Base):
    __tablename__ = 'company_memberships'
    __table_args__ = (
        UniqueConstraint('company_id', 'user_id', name='uq_company_memberships_company_user'),
        UniqueConstraint('company_id', 'id', name='uq_company_memberships_company_id_id'),
        CheckConstraint("status IN ('pending', 'active', 'revoked')", name='ck_company_memberships_status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False, index=True)
    role_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('roles.id', ondelete='RESTRICT'), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='pending')
    assigned_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class CompanyMembershipScope(Base):
    __tablename__ = 'company_membership_scopes'
    __table_args__ = (
        UniqueConstraint('membership_id', 'site_id', name='uq_membership_scopes_membership_site'),
        ForeignKeyConstraint(
            ['company_id', 'membership_id'],
            ['company_memberships.company_id', 'company_memberships.id'],
            ondelete='CASCADE',
            name='fk_membership_scopes_company_membership',
        ),
        ForeignKeyConstraint(
            ['company_id', 'site_id'],
            ['sites.company_id', 'sites.id'],
            ondelete='RESTRICT',
            name='fk_membership_scopes_company_site',
        ),
        Index('ix_company_membership_scopes_company_membership', 'company_id', 'membership_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    membership_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    site_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class CompanyMembershipBookScope(Base):
    __tablename__ = 'company_membership_book_scopes'
    __table_args__ = (
        UniqueConstraint('membership_id', 'book_id', name='uq_membership_book_scopes_membership_book'),
        ForeignKeyConstraint(
            ['company_id', 'membership_id'],
            ['company_memberships.company_id', 'company_memberships.id'],
            ondelete='CASCADE',
            name='fk_membership_book_scopes_company_membership',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_membership_book_scopes_company_book',
        ),
        Index('ix_company_membership_book_scopes_company_membership', 'company_id', 'membership_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    membership_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default='true')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class SystemRoleAssignment(Base):
    __tablename__ = 'system_role_assignments'
    __table_args__ = (UniqueConstraint('user_id', 'role_id', name='uq_system_role_assignments_user_role'),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False, index=True)
    role_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('roles.id', ondelete='RESTRICT'), nullable=False)
    assigned_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AuthSession(Base):
    __tablename__ = 'auth_sessions'

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_used_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class UserInvitation(Base):
    __tablename__ = 'user_invitations'

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    membership_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('company_memberships.id', ondelete='CASCADE'), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class LoginThrottle(Base):
    __tablename__ = 'login_throttles'

    key_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    blocked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = 'audit_events'

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    actor_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), index=True)
    company_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), index=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(512))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(100), index=True)
    changes: Mapped[dict | None] = mapped_column(JSON)


class LoginFailure(Base):
    __tablename__ = 'login_failures'

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), index=True)
    identity_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class VerificationCampaign(Base):
    __tablename__ = 'verification_campaigns'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_verification_campaigns_company_id_id'),
        UniqueConstraint('company_id', 'campaign_reference', name='uq_verification_campaigns_reference'),
        CheckConstraint('end_date >= start_date', name='ck_verification_campaigns_date_range'),
        CheckConstraint(
            "status IN ('draft', 'in_progress', 'under_review', 'completed', 'cancelled')",
            name='ck_verification_campaigns_status',
        ),
        ForeignKeyConstraint(['company_id'], ['companies.id'], ondelete='RESTRICT'),
        Index('ix_verification_campaigns_company_status', 'company_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    campaign_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='draft')
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    scope_category_ids: Mapped[list | None] = mapped_column(JSON)
    scope_location_ids: Mapped[list | None] = mapped_column(JSON)
    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class VerificationExpectedAsset(Base):
    __tablename__ = 'verification_expected_assets'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_verification_expected_assets_company_id_id'),
        UniqueConstraint('campaign_id', 'asset_id', name='uq_verification_expected_assets_campaign_asset'),
        ForeignKeyConstraint(
            ['company_id', 'campaign_id'],
            ['verification_campaigns.company_id', 'verification_campaigns.id'],
            ondelete='CASCADE',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        Index('ix_verification_expected_assets_company_campaign', 'company_id', 'campaign_id'),
        Index('ix_verification_expected_assets_company_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    campaign_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    expected_site_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    expected_location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    expected_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    expected_custodian_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    expected_custodian_name: Mapped[str | None] = mapped_column(String(160))
    expected_condition: Mapped[str | None] = mapped_column(String(32))
    expected_status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class VerificationObservation(Base):
    __tablename__ = 'verification_observations'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_verification_observations_company_id_id'),
        UniqueConstraint('campaign_id', 'expected_asset_id', name='uq_verification_observations_campaign_expected'),
        ForeignKeyConstraint(
            ['company_id', 'campaign_id'],
            ['verification_campaigns.company_id', 'verification_campaigns.id'],
            ondelete='CASCADE',
        ),
        Index('ix_verification_observations_company_campaign', 'company_id', 'campaign_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    campaign_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    expected_asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    is_found: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    actual_site_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    actual_location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    actual_department_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    actual_custodian_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    observed_condition: Mapped[str] = mapped_column(String(32), nullable=False, default='good')
    verification_date: Mapped[date] = mapped_column(Date, nullable=False)
    verified_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    remarks: Mapped[str | None] = mapped_column(Text)
    reference_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class VerificationDiscrepancy(Base):
    __tablename__ = 'verification_discrepancies'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_verification_discrepancies_company_id_id'),
        CheckConstraint(
            "discrepancy_type IN ('missing', 'location_mismatch', 'custodian_mismatch', 'condition_mismatch', 'unregistered_asset')",
            name='ck_verification_discrepancies_type',
        ),
        CheckConstraint(
            "status IN ('open', 'resolved', 'dismissed')",
            name='ck_verification_discrepancies_status',
        ),
        ForeignKeyConstraint(
            ['company_id', 'campaign_id'],
            ['verification_campaigns.company_id', 'verification_campaigns.id'],
            ondelete='CASCADE',
        ),
        Index('ix_verification_discrepancies_company_campaign', 'company_id', 'campaign_id'),
        Index('ix_verification_discrepancies_type_status', 'company_id', 'discrepancy_type', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    campaign_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    observation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    expected_asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    discrepancy_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='open')
    expected_data: Mapped[dict | None] = mapped_column(JSON)
    observed_data: Mapped[dict | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    resolution_action: Mapped[str | None] = mapped_column(String(32))
    resolution_notes: Mapped[str | None] = mapped_column(Text)
    resolved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class VerificationUnregisteredAsset(Base):
    __tablename__ = 'verification_unregistered_assets'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_verification_unregistered_assets_company_id_id'),
        CheckConstraint(
            "status IN ('pending', 'registered', 'rejected')",
            name='ck_verification_unregistered_assets_status',
        ),
        ForeignKeyConstraint(
            ['company_id', 'campaign_id'],
            ['verification_campaigns.company_id', 'verification_campaigns.id'],
            ondelete='CASCADE',
        ),
        ForeignKeyConstraint(
            ['company_id', 'category_id'],
            ['asset_categories.company_id', 'asset_categories.id'],
            ondelete='RESTRICT',
        ),
        Index('ix_verification_unregistered_assets_campaign', 'company_id', 'campaign_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    campaign_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    observation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    discrepancy_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    serial_number: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(200), nullable=False)
    category_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    site_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    location_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    custodian_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    observed_condition: Mapped[str | None] = mapped_column(String(32), default='good')
    remarks: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default='pending')
    registered_asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetBook(Base):
    __tablename__ = 'asset_books'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_books_company_id_id'),
        UniqueConstraint('company_id', 'book_code', name='uq_asset_books_company_book_code'),
        Index(
            'uq_asset_books_company_primary',
            'company_id',
            unique=True,
            postgresql_where=text('is_primary IS TRUE'),
            sqlite_where=text('is_primary = 1'),
        ),
        CheckConstraint(
            "book_type IN ('statutory', 'group_reporting', 'tax', 'management')",
            name='ck_asset_books_type',
        ),
        CheckConstraint(
            "accounting_framework IN ('IND_AS', 'INDIAN_AS', 'IFRS', 'IFRS_SME', 'SOCPA_IFRS', 'US_GAAP', 'CUSTOM')",
            name='ck_asset_books_framework',
        ),
        CheckConstraint('fiscal_year_start_month >= 1 AND fiscal_year_start_month <= 12', name='ck_asset_books_fy_start_month'),
        CheckConstraint(
            "proration_mode IN ('full_month', 'pro_rata_daily')",
            name='ck_asset_books_proration_mode',
        ),
        CheckConstraint(
            "disposal_day_convention IN ('inclusive', 'exclusive')",
            name='ck_asset_books_disposal_day_convention',
        ),
        CheckConstraint("status IN ('active', 'inactive')", name='ck_asset_books_status'),
        CheckConstraint('effective_to IS NULL OR effective_to >= effective_from', name='ck_asset_books_effective_dates'),
        CheckConstraint("NOT is_primary OR status = 'active'", name='ck_asset_books_primary_active'),
        Index('ix_asset_books_company_status', 'company_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False, index=True)
    book_code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    book_type: Mapped[str] = mapped_column(String(32), nullable=False)
    accounting_framework: Mapped[str] = mapped_column(String(32), nullable=False)
    currency: Mapped[str] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_asset_books_currency'), nullable=False
    )
    fiscal_year_start_month: Mapped[int] = mapped_column(Integer, nullable=False)
    proration_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    disposal_day_convention: Mapped[str] = mapped_column(
        String(16), nullable=False, default='inclusive', server_default='inclusive'
    )
    localization_pack_code: Mapped[str | None] = mapped_column(
        String(32), ForeignKey('localization_packs.code', ondelete='RESTRICT', name='fk_asset_books_localization_pack')
    )
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default='false')
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='active', server_default='active')
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetFinancial(Base):
    __tablename__ = 'asset_financials'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_financials_company_id_id'),
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_asset_financials_company_book_id'),
        UniqueConstraint('company_id', 'book_id', 'asset_id', name='uq_asset_financials_company_book_asset'),
        CheckConstraint('capitalised_cost >= 0', name='ck_asset_financials_capitalised_cost'),
        CheckConstraint('residual_value >= 0', name='ck_asset_financials_residual_value'),
        CheckConstraint('residual_value <= capitalised_cost', name='ck_asset_financials_residual_le_cost'),
        CheckConstraint('useful_life_months > 0', name='ck_asset_financials_useful_life_months'),
        CheckConstraint('accumulated_depreciation >= 0', name='ck_asset_financials_accum_deprec_gte_zero'),
        CheckConstraint('accumulated_depreciation <= capitalised_cost - residual_value', name='ck_asset_financials_accum_deprec_le_basis'),
        CheckConstraint('current_book_value >= residual_value', name='ck_asset_financials_book_value_gte_residual'),
        CheckConstraint(
            'transaction_cost IS NULL OR transaction_cost >= 0',
            name='ck_asset_financials_tx_cost_non_neg',
        ),
        CheckConstraint(
            'historical_fx_rate IS NULL OR historical_fx_rate > 0',
            name='ck_asset_financials_fx_rate_pos',
        ),
        CheckConstraint(
            "financial_status IN ('draft', 'active', 'fully_depreciated', 'disposed')",
            name='ck_asset_financials_status',
        ),
        CheckConstraint(
            "depreciation_method IN ('straight_line', 'wdv')",
            name='ck_asset_financials_method',
        ),
        CheckConstraint(
            "(depreciation_method = 'straight_line' AND wdv_annual_rate IS NULL) OR "
            "(depreciation_method = 'wdv' AND wdv_annual_rate > 0 AND wdv_annual_rate <= 100)",
            name='ck_asset_financials_wdv_rate',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_asset_financials_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'policy_version_id'],
            ['asset_category_financial_policies.company_id', 'asset_category_financial_policies.id'],
            ondelete='RESTRICT',
            name='fk_asset_financials_policy_version',
        ),
        Index('ix_asset_financials_company_status', 'company_id', 'financial_status'),
        Index('ix_asset_financials_company_book_asset', 'company_id', 'book_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    capitalised_cost: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default='INR', server_default='INR')
    transaction_currency: Mapped[str | None] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_asset_financials_transaction_currency')
    )
    transaction_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    historical_fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    fx_rate_date: Mapped[date | None] = mapped_column(Date)
    fx_rate_source: Mapped[str | None] = mapped_column(String(64))
    depreciation_method: Mapped[str] = mapped_column(String(32), nullable=False, default='straight_line')
    useful_life_months: Mapped[int] = mapped_column(Integer, nullable=False)
    residual_value: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal('0.00'))
    depreciation_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    available_for_use_date: Mapped[date | None] = mapped_column(Date)
    commissioning_reference: Mapped[str | None] = mapped_column(String(128))
    wdv_annual_rate: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    policy_version_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    hfs_depreciation_suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default='false')
    hfs_classification_date: Mapped[date | None] = mapped_column(Date)
    hfs_suspended_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    hfs_suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hfs_reason: Mapped[str | None] = mapped_column(Text)
    accumulated_depreciation: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal('0.00'))
    current_book_value: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    financial_status: Mapped[str] = mapped_column(String(32), nullable=False, default='active')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetDepreciationEntry(Base):
    __tablename__ = 'asset_depreciation_entries'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_deprec_entries_company_id_id'),
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_asset_deprec_entries_company_book_id'),
        UniqueConstraint(
            'company_id', 'book_id', 'asset_id', 'ledger_sequence',
            name='uq_asset_deprec_entries_company_book_asset_seq',
        ),
        CheckConstraint(
            "(entry_type = 'normal' AND depreciation_amount >= 0) OR "
            "(entry_type = 'catch_up' AND depreciation_amount > 0) OR "
            "(entry_type = 'reversal' AND depreciation_amount < 0) OR "
            "(entry_type = 'legal_recast' AND depreciation_amount != 0)",
            name='ck_asset_deprec_entries_amount',
        ),
        CheckConstraint("entry_type IN ('normal', 'reversal', 'catch_up', 'legal_recast')", name='ck_asset_deprec_entries_entry_type'),
        CheckConstraint('ledger_sequence > 0', name='ck_asset_deprec_entries_ledger_seq'),
        CheckConstraint(
            "(entry_type = 'catch_up' AND attributed_from_date IS NOT NULL AND attributed_to_date IS NOT NULL AND attributed_from_date <= attributed_to_date) OR "
            "(entry_type != 'catch_up' AND attributed_from_date IS NULL AND attributed_to_date IS NULL)",
            name='ck_asset_deprec_entries_attributed_dates',
        ),
        CheckConstraint(
            "(entry_type IN ('normal', 'catch_up') AND reverses_entry_id IS NULL AND legal_authorization_item_id IS NULL) OR "
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL AND legal_authorization_item_id IS NULL AND reversal_reason IS NOT NULL AND LENGTH(TRIM(reversal_reason)) > 0) OR "
            "(entry_type = 'legal_recast' AND reverses_entry_id IS NULL AND legal_authorization_item_id IS NOT NULL)",
            name='ck_asset_deprec_entries_reversal_integrity',
        ),
        CheckConstraint('accumulated_depreciation_after >= 0', name='ck_asset_deprec_entries_accum'),
        CheckConstraint('book_value_after >= 0', name='ck_asset_deprec_entries_book_value'),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'asset_id'],
            ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.asset_id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_company_book_asset',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'accounting_period_id'],
            ['accounting_periods.company_id', 'accounting_periods.book_id', 'accounting_periods.id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_period',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'run_id'],
            ['depreciation_runs.company_id', 'depreciation_runs.book_id', 'depreciation_runs.id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_run',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'reverses_entry_id'],
            ['asset_depreciation_entries.company_id', 'asset_depreciation_entries.book_id', 'asset_depreciation_entries.id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_reverses',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'legal_authorization_item_id'],
            ['legal_reopening_authorization_items.company_id', 'legal_reopening_authorization_items.book_id', 'legal_reopening_authorization_items.id'],
            ondelete='RESTRICT',
            name='fk_asset_deprec_entries_legal_item',
        ),
        Index(
            'uq_asset_deprec_entries_single_reversal',
            'reverses_entry_id',
            unique=True,
            postgresql_where=text('reverses_entry_id IS NOT NULL'),
            sqlite_where=text('reverses_entry_id IS NOT NULL'),
        ),
        Index('ix_asset_deprec_entries_company_book_period', 'company_id', 'book_id', 'period'),
        Index('ix_asset_deprec_entries_book_asset_period', 'company_id', 'book_id', 'asset_id', 'period'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    accounting_period_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    run_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    ledger_sequence: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default='1')
    entry_type: Mapped[str] = mapped_column(String(16), nullable=False, default='normal', server_default='normal')
    period: Mapped[str] = mapped_column(String(16), nullable=False)  # 'YYYY-MM' or stub/custom period code
    period_start_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_end_date: Mapped[date] = mapped_column(Date, nullable=False)
    attributed_from_date: Mapped[date | None] = mapped_column(Date)
    attributed_to_date: Mapped[date | None] = mapped_column(Date)
    depreciation_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    accumulated_depreciation_after: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    book_value_after: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False, default='straight_line')
    reverses_entry_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    reversal_reason: Mapped[str | None] = mapped_column(Text)
    legal_authorization_item_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    calculation_snapshot: Mapped[dict | None] = mapped_column(JSON)
    posted_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    notes: Mapped[str | None] = mapped_column(Text)


class AssetDisposal(Base):
    __tablename__ = 'asset_disposals'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_disposals_company_id_id'),
        UniqueConstraint('company_id', 'book_id', 'asset_id', name='uq_asset_disposals_company_book_asset'),
        CheckConstraint(
            "disposal_reason IN ('sale', 'scrap', 'lost', 'damaged', 'obsolete', 'donated', 'trade_in', 'other')",
            name='ck_asset_disposals_reason',
        ),
        CheckConstraint(
            "disposal_method IN ('auction', 'direct_sale', 'certified_destruction', 'recycled', 'trade_in', 'written_off', 'other')",
            name='ck_asset_disposals_method',
        ),
        CheckConstraint('sale_proceeds >= 0', name='ck_asset_disposals_proceeds'),
        CheckConstraint(
            'transaction_proceeds IS NULL OR transaction_proceeds >= 0',
            name='ck_asset_disposals_tx_proceeds_non_neg',
        ),
        CheckConstraint(
            'disposal_fx_rate IS NULL OR disposal_fx_rate > 0',
            name='ck_asset_disposals_fx_rate_pos',
        ),
        CheckConstraint(
            "approval_status IN ('pending_approval', 'approved')",
            name='ck_asset_disposals_approval_status',
        ),
        CheckConstraint(
            'approved_by_id IS NULL OR requested_by_id IS NULL OR approved_by_id != requested_by_id',
            name='ck_asset_disposals_maker_checker',
        ),
        CheckConstraint(
            "approval_status != 'pending_approval' OR approved_by_id IS NULL",
            name='ck_asset_disposals_pending_unapproved',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_asset_disposals_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'asset_id'],
            ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.asset_id'],
            ondelete='RESTRICT',
            name='fk_asset_disposals_company_book_asset',
        ),
        Index('ix_asset_disposals_company_book_date', 'company_id', 'book_id', 'disposal_date'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    disposal_date: Mapped[date] = mapped_column(Date, nullable=False)
    disposal_reason: Mapped[str] = mapped_column(String(32), nullable=False)
    disposal_method: Mapped[str] = mapped_column(String(32), nullable=False)
    sale_proceeds: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal('0.00'))
    transaction_currency: Mapped[str | None] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_asset_disposals_transaction_currency')
    )
    transaction_proceeds: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    disposal_fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    net_book_value_at_disposal: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    gain_loss: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    disposed_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    approval_status: Mapped[str] = mapped_column(String(24), nullable=False, default='approved', server_default='approved')
    requested_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class AccountingPeriod(Base):
    __tablename__ = 'accounting_periods'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_accounting_periods_company_id_id'),
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_accounting_periods_company_book_id'),
        UniqueConstraint('company_id', 'book_id', 'period', name='uq_accounting_periods_company_book_period'),
        CheckConstraint('start_date <= end_date', name='ck_accounting_periods_date_range'),
        CheckConstraint("status IN ('open', 'closed', 'hard_locked')", name='ck_accounting_periods_status'),
        CheckConstraint("period_type IN ('monthly', 'stub', 'custom')", name='ck_accounting_periods_type'),
        CheckConstraint(
            'hard_lock_approved_by_id IS NULL OR hard_lock_approved_by_id != hard_lock_requested_by_id',
            name='ck_accounting_periods_hard_lock_sod',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_accounting_periods_company_book',
        ),
        Index('ix_accounting_periods_company_book_fy', 'company_id', 'book_id', 'fiscal_year_label'),
        Index('ix_accounting_periods_company_book_status', 'company_id', 'book_id', 'status'),
        Index('ix_accounting_periods_company_book_dates', 'company_id', 'book_id', 'start_date', 'end_date'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    fiscal_year_label: Mapped[str] = mapped_column(String(16), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)  # 'YYYY-MM' or deterministic stub/custom code
    period_type: Mapped[str] = mapped_column(String(16), nullable=False, default='monthly', server_default='monthly')
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='open', server_default='open')
    closed_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reopened_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reopen_reason: Mapped[str | None] = mapped_column(Text)
    hard_lock_requested_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    hard_lock_approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    hard_locked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    hard_lock_reason: Mapped[str | None] = mapped_column(Text)
    audit_issue_reference: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class AssetCategoryFinancialPolicy(Base):
    __tablename__ = 'asset_category_financial_policies'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_cat_fin_policies_company_id_id'),
        UniqueConstraint(
            'company_id', 'book_id', 'category_id', 'version_number',
            name='uq_cat_fin_policies_company_book_cat_ver',
        ),
        Index(
            'uq_cat_fin_policies_active_scope',
            'company_id',
            'book_id',
            'category_id',
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        CheckConstraint('version_number >= 1', name='ck_cat_fin_policies_version_pos'),
        CheckConstraint("status IN ('draft', 'active', 'superseded')", name='ck_cat_fin_policies_status'),
        CheckConstraint(
            'effective_to IS NULL OR effective_to >= effective_from',
            name='ck_cat_fin_policies_effective_dates',
        ),
        CheckConstraint(
            "status != 'superseded' OR effective_to IS NOT NULL",
            name='ck_cat_fin_policies_superseded_has_end',
        ),
        CheckConstraint("depreciation_method IN ('straight_line', 'wdv')", name='ck_cat_fin_policies_method'),
        CheckConstraint('useful_life_months > 0', name='ck_cat_fin_policies_useful_life'),
        CheckConstraint('residual_value_percent >= 0 AND residual_value_percent <= 100', name='ck_cat_fin_policies_residual_pct'),
        CheckConstraint('capitalization_threshold >= 0', name='ck_cat_fin_policies_cap_threshold'),
        CheckConstraint(
            'wdv_annual_rate IS NULL OR (wdv_annual_rate > 0 AND wdv_annual_rate <= 100)',
            name='ck_cat_fin_policies_wdv_rate',
        ),
        CheckConstraint(
            "depreciation_method != 'straight_line' OR wdv_annual_rate IS NULL",
            name='ck_cat_fin_policies_slm_no_wdv_rate',
        ),
        CheckConstraint(
            'approved_by_id IS NULL OR created_by_id IS NULL OR approved_by_id != created_by_id',
            name='ck_cat_fin_policies_maker_checker',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_cat_fin_policies_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'category_id'],
            ['asset_categories.company_id', 'asset_categories.id'],
            ondelete='RESTRICT',
        ),
        Index('ix_cat_fin_policies_company_book', 'company_id', 'book_id'),
        Index('ix_cat_fin_policies_effective_lookup', 'company_id', 'book_id', 'category_id', 'effective_from'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    category_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default='1')
    effective_from: Mapped[date] = mapped_column(Date, nullable=False, default=date(2000, 1, 1))
    effective_to: Mapped[date | None] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='draft', server_default='draft')
    is_fixed_asset_class: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default='true')
    depreciation_method: Mapped[str] = mapped_column(
        String(32), nullable=False, default='straight_line', server_default='straight_line'
    )
    useful_life_months: Mapped[int] = mapped_column(Integer, nullable=False, default=36, server_default='36')
    residual_value_percent: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, default=Decimal('5.00'), server_default='5.00'
    )
    capitalization_threshold: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal('0.00'), server_default='0.00'
    )
    wdv_annual_rate: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    asset_gl_code: Mapped[str | None] = mapped_column(String(32))
    accum_depr_gl_code: Mapped[str | None] = mapped_column(String(32))
    depr_expense_gl_code: Mapped[str | None] = mapped_column(String(32))
    created_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    change_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class DepreciationRun(Base):
    __tablename__ = 'depreciation_runs'
    __table_args__ = (
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_depreciation_runs_company_book_id'),
        UniqueConstraint('company_id', 'book_id', 'run_number', name='uq_depreciation_runs_company_book_run_number'),
        CheckConstraint(
            "status IN ('draft', 'validated', 'approved', 'posted', 'failed', 'cancelled')",
            name='ck_depreciation_runs_status',
        ),
        CheckConstraint(
            'approved_by_id IS NULL OR approved_by_id != created_by_id',
            name='ck_depreciation_runs_sod',
        ),
        CheckConstraint(
            "status != 'approved' OR (approved_by_id IS NOT NULL AND approved_at IS NOT NULL)",
            name='ck_depreciation_runs_approved_fields',
        ),
        CheckConstraint(
            "status != 'posted' OR (posted_by_id IS NOT NULL AND posted_at IS NOT NULL)",
            name='ck_depreciation_runs_posted_fields',
        ),
        CheckConstraint(
            'total_assets_evaluated >= 0 AND eligible_count >= 0 AND posted_count >= 0 AND '
            'skipped_count >= 0 AND error_count >= 0 AND total_depreciation_amount >= 0',
            name='ck_depreciation_runs_non_negative',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_runs_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'accounting_period_id'],
            ['accounting_periods.company_id', 'accounting_periods.book_id', 'accounting_periods.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_runs_period',
        ),
        Index('ix_depreciation_runs_company_book_period_status', 'company_id', 'book_id', 'period', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    accounting_period_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    period: Mapped[str] = mapped_column(String(16), nullable=False)
    run_number: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default='draft', server_default='draft')
    site_scope_ids: Mapped[list | None] = mapped_column(JSON)
    currency: Mapped[str] = mapped_column(
        String(3), ForeignKey('currency_registry.code', ondelete='RESTRICT', name='fk_depreciation_runs_currency'), nullable=False
    )
    total_assets_evaluated: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    eligible_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    posted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default='0')
    total_depreciation_amount: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal('0.00'), server_default='0'
    )
    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    posted_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exception_acknowledged_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    exception_acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exception_acknowledgement_reason: Mapped[str | None] = mapped_column(Text)
    failure_reason: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DepreciationRunItem(Base):
    __tablename__ = 'depreciation_run_items'
    __table_args__ = (
        UniqueConstraint('run_id', 'asset_id', name='uq_depreciation_run_items_run_asset'),
        CheckConstraint("status IN ('eligible', 'posted', 'skipped', 'error')", name='ck_depreciation_run_items_status'),
        CheckConstraint('depreciation_amount >= 0', name='ck_depreciation_run_items_amount'),
        CheckConstraint('catch_up_amount >= 0', name='ck_depreciation_run_items_catch_up_amount'),
        CheckConstraint(
            'closing_book_value = opening_book_value - depreciation_amount - catch_up_amount',
            name='ck_depreciation_run_items_closing_eq',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'run_id'],
            ['depreciation_runs.company_id', 'depreciation_runs.book_id', 'depreciation_runs.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_run_items_run',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'asset_financial_id'],
            ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_run_items_financial',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'posted_entry_id'],
            ['asset_depreciation_entries.company_id', 'asset_depreciation_entries.book_id', 'asset_depreciation_entries.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_run_items_posted_entry',
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'catch_up_entry_id'],
            ['asset_depreciation_entries.company_id', 'asset_depreciation_entries.book_id', 'asset_depreciation_entries.id'],
            ondelete='RESTRICT',
            name='fk_depreciation_run_items_catch_up_entry',
            use_alter=True,
        ),
        Index('ix_depreciation_run_items_company_book_run_status', 'company_id', 'book_id', 'run_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    run_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_financial_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    skip_or_error_reason: Mapped[str | None] = mapped_column(String(120))
    depreciation_method: Mapped[str] = mapped_column(String(32), nullable=False)
    opening_book_value: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    depreciation_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    catch_up_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False, default=Decimal('0.00'), server_default='0')
    accumulated_depreciation_after: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    closing_book_value: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    active_days: Mapped[int | None] = mapped_column(Integer)
    denominator_days: Mapped[int | None] = mapped_column(Integer)
    terminal_true_up_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default='false')
    calculation_snapshot: Mapped[dict] = mapped_column(JSON, nullable=False)
    posted_entry_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    catch_up_entry_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class FinanceIdempotencyKey(Base):
    __tablename__ = 'finance_idempotency_keys'
    __table_args__ = (
        UniqueConstraint(
            'company_id', 'book_id', 'operation', 'idempotency_key',
            name='uq_finance_idempotency_keys_scope_op_key',
        ),
        CheckConstraint(
            "operation IN ('run.create', 'run.post', 'entry.reverse', 'legal_recast.execute', 'basis_correction.execute')",
            name='ck_finance_idempotency_keys_operation',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_finance_idempotency_keys_company_book',
        ),
        Index('ix_finance_idempotency_keys_company_book_created', 'company_id', 'book_id', 'created_at'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class LegalReopeningAuthorization(Base):
    __tablename__ = 'legal_reopening_authorizations'
    __table_args__ = (
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_legal_reopening_auth_company_book_id'),
        CheckConstraint(
            "statutory_section IN ('companies_act_sec_130', 'companies_act_sec_131')",
            name='ck_legal_reopening_auth_section',
        ),
        CheckConstraint(
            "(statutory_section = 'companies_act_sec_130' AND lookback_fy_count >= 1 AND lookback_fy_count <= 8) OR "
            "(statutory_section = 'companies_act_sec_131' AND lookback_fy_count >= 1 AND lookback_fy_count <= 3)",
            name='ck_legal_reopening_auth_lookback',
        ),
        CheckConstraint(
            "status IN ('pending_approval', 'approved', 'executed', 'expired', 'revoked')",
            name='ck_legal_reopening_auth_status',
        ),
        CheckConstraint(
            "status != 'approved' OR expires_at IS NOT NULL",
            name='ck_legal_reopening_auth_expires',
        ),
        CheckConstraint(
            'approved_by_id IS NULL OR approved_by_id != requested_by_id',
            name='ck_legal_reopening_auth_sod',
        ),
        CheckConstraint(
            "(status = 'executed' AND consumed_at IS NOT NULL) OR (status != 'executed' AND consumed_at IS NULL)",
            name='ck_legal_reopening_auth_consumed',
        ),
        CheckConstraint(
            "(status = 'executed' AND execution_fy IS NOT NULL) OR (status != 'executed' AND execution_fy IS NULL)",
            name='ck_legal_reopening_auth_execution_fy',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_legal_reopening_auth_company_book',
        ),
        Index(
            'uq_legal_reopening_auth_sec131_company_fy',
            'company_id',
            'execution_fy',
            unique=True,
            postgresql_where=text("statutory_section = 'companies_act_sec_131' AND status = 'executed'"),
            sqlite_where=text("statutory_section = 'companies_act_sec_131' AND status = 'executed'"),
        ),
        Index('ix_legal_reopening_auth_company_book_status', 'company_id', 'book_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    statutory_section: Mapped[str] = mapped_column(String(32), nullable=False)
    tribunal_or_court_name: Mapped[str] = mapped_column(String(256), nullable=False)
    order_reference_number: Mapped[str] = mapped_column(String(128), nullable=False)
    order_date: Mapped[date] = mapped_column(Date, nullable=False)
    board_resolution_reference: Mapped[str] = mapped_column(String(128), nullable=False)
    statutory_auditor_acknowledgement_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    lookback_fy_count: Mapped[int] = mapped_column(Integer, nullable=False)
    requested_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default='pending_approval', server_default='pending_approval')
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_fy: Mapped[str | None] = mapped_column(String(16))


class LegalReopeningAuthorizationItem(Base):
    __tablename__ = 'legal_reopening_authorization_items'
    __table_args__ = (
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_legal_reopening_items_company_book_id'),
        UniqueConstraint(
            'authorization_id', 'asset_id', 'accounting_period_id',
            name='uq_legal_reopening_items_auth_asset_period',
        ),
        CheckConstraint('delta_amount != 0', name='ck_legal_reopening_items_delta_nonzero'),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'authorization_id'],
            ['legal_reopening_authorizations.company_id', 'legal_reopening_authorizations.book_id', 'legal_reopening_authorizations.id'],
            ondelete='RESTRICT',
            name='fk_legal_reopening_items_auth',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'accounting_period_id'],
            ['accounting_periods.company_id', 'accounting_periods.book_id', 'accounting_periods.id'],
            ondelete='RESTRICT',
            name='fk_legal_reopening_items_period',
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    authorization_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    accounting_period_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    delta_amount: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssetFinancialBasisCorrectionApproval(Base):
    __tablename__ = 'asset_financial_basis_correction_approvals'
    __table_args__ = (
        UniqueConstraint('company_id', 'book_id', 'id', name='uq_basis_corr_approvals_company_book_id'),
        CheckConstraint(
            "status IN ('pending_approval', 'approved', 'consumed', 'rejected', 'expired', 'invalidated')",
            name='ck_basis_corr_approvals_status',
        ),
        CheckConstraint(
            'LENGTH(TRIM(correction_reason)) > 0',
            name='ck_basis_corr_approvals_reason_nonblank',
        ),
        CheckConstraint(
            "status != 'approved' OR expires_at IS NOT NULL",
            name='ck_basis_corr_approvals_expires',
        ),
        CheckConstraint(
            'approved_by_id IS NULL OR approved_by_id != requested_by_id',
            name='ck_basis_corr_approvals_sod',
        ),
        CheckConstraint(
            "(status = 'consumed' AND consumed_at IS NOT NULL) OR (status != 'consumed' AND consumed_at IS NULL)",
            name='ck_basis_corr_approvals_consumed',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id'],
            ['asset_books.company_id', 'asset_books.id'],
            ondelete='RESTRICT',
            name='fk_basis_corr_approvals_company_book',
        ),
        ForeignKeyConstraint(
            ['company_id', 'asset_id'],
            ['assets.company_id', 'assets.id'],
            ondelete='RESTRICT',
        ),
        ForeignKeyConstraint(
            ['company_id', 'book_id', 'asset_financial_id'],
            ['asset_financials.company_id', 'asset_financials.book_id', 'asset_financials.id'],
            ondelete='RESTRICT',
            name='fk_basis_corr_approvals_financial',
        ),
        Index('ix_basis_corr_approvals_scope_status', 'company_id', 'book_id', 'asset_financial_id', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    book_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    asset_financial_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    requested_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    approved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    correction_reason: Mapped[str] = mapped_column(Text, nullable=False)
    target_capitalised_cost: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    target_residual_value: Mapped[Decimal] = mapped_column(Numeric(18, 4), nullable=False)
    target_useful_life_months: Mapped[int] = mapped_column(Integer, nullable=False)
    target_depreciation_method: Mapped[str] = mapped_column(String(32), nullable=False)
    target_available_for_use_date: Mapped[date | None] = mapped_column(Date)
    target_wdv_annual_rate: Mapped[Decimal | None] = mapped_column(Numeric(7, 4))
    target_transaction_currency: Mapped[str | None] = mapped_column(String(3))
    target_transaction_cost: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    target_historical_fx_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 8))
    target_fx_rate_date: Mapped[date | None] = mapped_column(Date)
    target_fx_rate_source: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24), nullable=False, default='pending_approval', server_default='pending_approval')
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssetAlert(Base):
    __tablename__ = 'asset_alerts'
    __table_args__ = (
        UniqueConstraint('company_id', 'id', name='uq_asset_alerts_company_id_id'),
        CheckConstraint("severity IN ('critical', 'warning', 'info')", name='ck_asset_alerts_severity'),
        CheckConstraint("status IN ('open', 'acknowledged', 'resolved', 'dismissed')", name='ck_asset_alerts_status'),
        CheckConstraint(
            "resolution_reason IS NULL OR resolution_reason IN ('source_resolved', 'manual_resolution', 'dismissed')",
            name='ck_asset_alerts_resolution_reason',
        ),
        Index(
            'uq_asset_alerts_active_entity',
            'company_id',
            'alert_type',
            'entity_type',
            'entity_id',
            unique=True,
            postgresql_where=text("status IN ('open', 'acknowledged')"),
            sqlite_where=text("status IN ('open', 'acknowledged')"),
        ),
        Index('ix_asset_alerts_company_status', 'company_id', 'status'),
        Index('ix_asset_alerts_company_severity', 'company_id', 'severity'),
        Index('ix_asset_alerts_company_type', 'company_id', 'alert_type'),
        Index('ix_asset_alerts_company_asset', 'company_id', 'asset_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='RESTRICT'), nullable=False)
    alert_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default='warning')
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='open')
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    entity_reference: Mapped[str | None] = mapped_column(String(160))
    asset_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    due_date: Mapped[date | None] = mapped_column(Date)
    days_overdue: Mapped[int | None] = mapped_column(Integer)
    responsible_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'))
    target_route: Mapped[str | None] = mapped_column(String(200))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'))
    resolution_reason: Mapped[str | None] = mapped_column(String(32))
    resolution_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ScheduledJobExecution(Base):
    __tablename__ = 'scheduled_job_executions'
    __table_args__ = (
        CheckConstraint("status IN ('running', 'completed', 'failed')", name='ck_scheduled_job_executions_status'),
        Index('ix_scheduled_job_executions_name_started', 'job_name', 'started_at'),
        Index('ix_scheduled_job_executions_status', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    job_name: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default='running')
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    total_companies_processed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    alerts_created: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    alerts_updated: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    alerts_auto_resolved: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)
    node_id: Mapped[str | None] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Notification(Base):
    __tablename__ = 'notifications'
    __table_args__ = (
        CheckConstraint("severity IN ('critical', 'warning', 'info')", name='ck_notifications_severity'),
        CheckConstraint("status IN ('unread', 'read', 'archived')", name='ck_notifications_status'),
        UniqueConstraint('dedup_key', name='uq_notifications_dedup_key'),
        Index('ix_notifications_recipient_status', 'recipient_user_id', 'status'),
        Index('ix_notifications_company_created', 'company_id', 'created_at'),
        Index('ix_notifications_entity', 'entity_type', 'entity_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='CASCADE'), index=True)
    recipient_user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    notification_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default='info')
    entity_type: Mapped[str | None] = mapped_column(String(64))
    entity_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    target_route: Mapped[str | None] = mapped_column(String(200))
    dedup_key: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='unread')
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class NotificationDelivery(Base):
    __tablename__ = 'notification_deliveries'
    __table_args__ = (
        CheckConstraint("channel IN ('email', 'webhook', 'sms')", name='ck_notification_deliveries_channel'),
        CheckConstraint("status IN ('pending', 'sent', 'failed')", name='ck_notification_deliveries_status'),
        Index('ix_notification_deliveries_notification_id', 'notification_id'),
        Index('ix_notification_deliveries_status', 'status'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    notification_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('notifications.id', ondelete='CASCADE'), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False, default='email')
    recipient_address: Mapped[str] = mapped_column(String(320), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='pending')
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

class ReferenceSequence(Base):
    __tablename__ = 'reference_sequences'
    __table_args__ = (
        UniqueConstraint('company_id', 'entity_type', 'fiscal_year', name='uq_reference_sequences_company_entity_fy'),
        Index('ix_reference_sequences_lookup', 'company_id', 'entity_type', 'is_active'),
        Index(
            'uq_reference_sequences_system_entity_fy',
            'entity_type',
            'fiscal_year',
            unique=True,
            postgresql_where=text('company_id IS NULL'),
            sqlite_where=text('company_id IS NULL'),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    company_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='CASCADE'), nullable=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    fiscal_year: Mapped[str] = mapped_column(String(10), nullable=False)
    prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    separator: Mapped[str] = mapped_column(String(4), nullable=False, default='-')
    padding: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    current_value: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())


class ReferenceSequenceAudit(Base):
    __tablename__ = 'reference_sequence_audits'
    __table_args__ = (
        Index('ix_reference_sequence_audits_sequence_id', 'sequence_id'),
        Index('ix_reference_sequence_audits_company_id', 'company_id'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    sequence_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('reference_sequences.id', ondelete='CASCADE'), nullable=False)
    company_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='CASCADE'), nullable=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    fiscal_year: Mapped[str] = mapped_column(String(10), nullable=False)
    old_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    new_prefix: Mapped[str] = mapped_column(String(32), nullable=False)
    old_padding: Mapped[int] = mapped_column(Integer, nullable=False)
    new_padding: Mapped[int] = mapped_column(Integer, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    performed_by_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='RESTRICT'), nullable=False)
    ticket_reference: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PasswordResetToken(Base):
    __tablename__ = 'password_reset_tokens'
    __table_args__ = (
        Index('ix_password_reset_tokens_user_id', 'user_id'),
        Index('ix_password_reset_tokens_expires_at', 'expires_at'),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    requested_by_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class StagedAssetImport(Base):
    __tablename__ = 'staged_asset_imports'
    __table_args__ = (
        CheckConstraint("status IN ('staged', 'processing', 'completed')", name='ck_staged_asset_imports_status'),
        CheckConstraint('row_count > 0', name='ck_staged_asset_imports_row_count'),
        Index('ix_staged_asset_imports_company_actor', 'company_id', 'actor_id'),
        Index('ix_staged_asset_imports_expires_at', 'expires_at'),
        Index(
            'uq_staged_asset_imports_company_idem_key',
            'company_id',
            'idempotency_key',
            unique=True,
            postgresql_where=text('idempotency_key IS NOT NULL'),
            sqlite_where=text('idempotency_key IS NOT NULL'),
        ),
    )

    token: Mapped[str] = mapped_column(String(64), primary_key=True)
    company_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('companies.id', ondelete='CASCADE'), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey('users.id', ondelete='CASCADE'), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default='staged', server_default='staged')
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_json: Mapped[list[dict]] = mapped_column(JSON, nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    result_json: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

