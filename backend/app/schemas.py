from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from app.reference_service import build_entity_prefix, normalize_company_prefix_base, validate_numbering_format


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str


class DatabaseHealthResponse(BaseModel):
    available: bool
    message: str


class ReadinessResponse(BaseModel):
    status: str
    database: DatabaseHealthResponse


class SecurityProfileAuditPolicyRead(BaseModel):
    retention_days: int
    forwarding_mode: str
    storage_assurance: str
    db_persistence_policy: str
    external_forwarding_failure_policy: str


class SecurityProfileRead(BaseModel):
    profile: str
    deployment_tier: str
    mandatory_controls: dict[str, bool]
    capabilities: dict[str, bool]
    audit_policy: SecurityProfileAuditPolicyRead
    profile_change_policy: str


class Record(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class LoginRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
    password: str = Field(min_length=1, max_length=128)


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=12, max_length=128)


class PasswordResetRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


class PasswordResetConfirmRequest(BaseModel):
    token: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=12, max_length=128)


class AdminPasswordResetResponse(BaseModel):
    user_id: UUID
    email: str
    token: str
    expires_at: datetime


class InvitationCreateRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320, pattern=r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
    role_code: str = Field(min_length=1, max_length=64)


class InvitationCreateResponse(BaseModel):
    email: str
    company_id: UUID
    role_code: str
    token: str
    expires_at: datetime


class CurrentMembershipRead(BaseModel):
    company_id: UUID
    company_code: str
    company_name: str
    role_code: str
    role_name: str
    permissions: list[str]


class CurrentUserRead(BaseModel):
    id: UUID
    email: str
    system_permissions: list[str]
    memberships: list[CurrentMembershipRead]


class MemberRead(BaseModel):
    id: UUID
    email: str
    membership_id: UUID
    status: str
    role_code: str
    role_name: str
    allowed_site_ids: list[UUID] = Field(default_factory=list)
    allowed_book_ids: list[UUID] = Field(default_factory=list)
    created_at: datetime


class MembershipUpdateRequest(BaseModel):
    role_code: str | None = Field(default=None, min_length=1, max_length=64)
    status: str | None = Field(default=None, pattern=r'^revoked$')
    allowed_site_ids: list[UUID] | None = None
    allowed_book_ids: list[UUID] | None = None


class MembershipSiteScopeUpdateRequest(BaseModel):
    site_ids: list[UUID] = Field(default_factory=list)


class MembershipBookScopeUpdateRequest(BaseModel):
    book_ids: list[UUID] = Field(default_factory=list)


class RoleRead(BaseModel):
    code: str
    name: str
    scope: str
    permissions: list[str]


class RolePermissionsUpdateRequest(BaseModel):
    permissions: list[str]


class AuditEventRead(Record):
    id: UUID
    occurred_at: datetime
    actor_id: UUID | None
    company_id: UUID | None
    action: str
    entity_type: str
    entity_id: str | None
    outcome: str
    request_id: str | None
    changes: dict | None


class CurrencyRegistryRead(Record):
    code: str
    name: str
    minor_unit_scale: int
    rounding_mode: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class LocalizationPackRead(Record):
    code: str
    version: str
    country_code: str | None
    name: str
    default_currency: str
    default_fy_start_month: int
    default_accounting_framework: str
    default_proration_mode: str
    default_residual_percent: Decimal
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CompanyCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1, max_length=160)
    is_active: bool = True
    number_prefix: str | None = Field(default=None, max_length=28)
    number_separator: str = Field(default='-', max_length=3)
    number_padding: int = Field(default=6, ge=1, le=12)
    reference_number: str | None = Field(default=None)
    country_code: str | None = Field(default=None, min_length=2, max_length=2, pattern=r'^[A-Za-z]{2}$')
    tax_jurisdiction: str | None = Field(default=None, min_length=1, max_length=32)
    functional_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    local_reporting_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    primary_accounting_framework: str | None = Field(
        default=None,
        pattern=r'^(IND_AS|INDIAN_AS|IFRS|IFRS_SME|SOCPA_IFRS|US_GAAP|CUSTOM)$',
    )
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    localization_pack_code: str | None = Field(default=None, min_length=1, max_length=32)
    organization_group_id: UUID | None = None

    @field_validator('country_code', 'functional_currency', 'local_reporting_currency')
    @classmethod
    def normalize_iso_codes(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @field_validator('timezone')
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned or ' ' in cleaned:
            raise ValueError('timezone must be a valid non-blank IANA timezone identifier')
        return cleaned

    @model_validator(mode='after')
    def validate_numbering(self):
        if self.number_prefix is not None and not self.number_prefix.strip():
            raise ValueError('number_prefix cannot be blank; operational numbering is derived from company code.')
        base = normalize_company_prefix_base(self.code, company_code=self.code)
        validate_numbering_format(
            build_entity_prefix(base, 'AST'), self.number_separator, self.number_padding, entity_suffix='AST'
        )
        return self

    @field_validator('reference_number')
    @classmethod
    def reject_client_reference(cls, v: str | None) -> str | None:
        if v is not None:
            raise ValueError('Company reference number is system-generated and cannot be configured by client.')
        return v


class CompanyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    is_active: bool | None = None
    code: str | None = Field(default=None)
    reference_number: str | None = Field(default=None)
    country_code: str | None = Field(default=None, min_length=2, max_length=2, pattern=r'^[A-Za-z]{2}$')
    tax_jurisdiction: str | None = Field(default=None, min_length=1, max_length=32)
    functional_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    local_reporting_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    primary_accounting_framework: str | None = Field(
        default=None,
        pattern=r'^(IND_AS|INDIAN_AS|IFRS|IFRS_SME|SOCPA_IFRS|US_GAAP|CUSTOM)$',
    )
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    localization_pack_code: str | None = Field(default=None, min_length=1, max_length=32)
    organization_group_id: UUID | None = None

    @field_validator('country_code', 'functional_currency', 'local_reporting_currency')
    @classmethod
    def normalize_iso_codes(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @field_validator('timezone')
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned or ' ' in cleaned:
            raise ValueError('timezone must be a valid non-blank IANA timezone identifier')
        return cleaned

    @field_validator('code')
    @classmethod
    def reject_code_update(cls, v: str | None) -> str | None:
        if v is not None:
            raise ValueError('Company code is locked during normal company editing.')
        return v

    @field_validator('reference_number')
    @classmethod
    def reject_reference_update(cls, v: str | None) -> str | None:
        if v is not None:
            raise ValueError('Company reference number is system-generated and immutable.')
        return v


class CompanySettingsUpdate(BaseModel):
    procurement_different_person_return_approval: bool | None = None
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    depreciation_proration_mode: str | None = Field(default=None, pattern=r'^(full_month|pro_rata_daily)$')
    require_disposal_approval: bool | None = None
    reason: str = Field(min_length=10, description='Mandatory business reason for changing company policy')


class CompanyRead(Record):
    id: UUID
    reference_number: str
    code: str
    name: str
    is_active: bool
    settings: dict = Field(default_factory=dict)
    fiscal_year_start_month: int = 4
    depreciation_proration_mode: str = 'full_month'
    require_disposal_approval: bool = False
    country_code: str | None = None
    tax_jurisdiction: str | None = None
    functional_currency: str | None = None
    local_reporting_currency: str | None = None
    primary_accounting_framework: str | None = None
    timezone: str | None = None
    localization_pack_code: str | None = None
    organization_group_id: UUID | None = None
    created_at: datetime
    updated_at: datetime


class MasterCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1, max_length=160)
    is_active: bool = True


class DepartmentCreate(MasterCreate):
    pass


class DepartmentRead(Record):
    id: UUID
    company_id: UUID
    code: str
    name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class DepartmentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    is_active: bool | None = None


class SiteCreate(MasterCreate):
    address: str | None = None
    country_code: str | None = Field(default=None, min_length=2, max_length=2, pattern=r'^[A-Za-z]{2}$')
    region_state: str | None = Field(default=None, min_length=1, max_length=32)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator('country_code')
    @classmethod
    def normalize_country_code(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @field_validator('timezone')
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned or ' ' in cleaned:
            raise ValueError('timezone must be a valid non-blank IANA timezone identifier')
        return cleaned


class SiteRead(Record):
    id: UUID
    company_id: UUID
    code: str
    name: str
    address: str | None
    country_code: str | None = None
    region_state: str | None = None
    timezone: str | None = None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class SiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    address: str | None = None
    country_code: str | None = Field(default=None, min_length=2, max_length=2, pattern=r'^[A-Za-z]{2}$')
    region_state: str | None = Field(default=None, min_length=1, max_length=32)
    timezone: str | None = Field(default=None, min_length=1, max_length=64)
    is_active: bool | None = None

    @field_validator('country_code')
    @classmethod
    def normalize_country_code(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @field_validator('timezone')
    @classmethod
    def validate_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned or ' ' in cleaned:
            raise ValueError('timezone must be a valid non-blank IANA timezone identifier')
        return cleaned


class LocationCreate(MasterCreate):
    details: str | None = None


class LocationRead(Record):
    id: UUID
    company_id: UUID
    site_id: UUID
    code: str
    name: str
    details: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class LocationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    details: str | None = None
    is_active: bool | None = None


class CostCenterCreate(MasterCreate):
    pass


class CostCenterRead(Record):
    id: UUID
    company_id: UUID
    code: str
    name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CostCenterUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    is_active: bool | None = None


class CategoryCreate(MasterCreate):
    description: str | None = None


class CategoryRead(Record):
    id: UUID
    company_id: UUID
    code: str
    name: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CategoryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    is_active: bool | None = None


class NumberRuleWrite(BaseModel):
    prefix: str = Field(min_length=1, max_length=28)
    separator: str = Field(default='-', max_length=3)
    padding: int = Field(default=6, ge=1, le=12)

    @model_validator(mode='after')
    def validate_numbering(self):
        self.prefix, self.separator = validate_numbering_format(
            self.prefix, self.separator, self.padding, entity_suffix=None
        )
        return self


class AssetNumberingRead(BaseModel):
    prefix: str
    separator: str
    padding: int
    next_number: int
    next_reference_preview: str
    issued_count: int
    is_locked: bool
    allowed_separators: list[str]
    lock_note: str | None = None


class NumberRuleRead(Record):
    id: UUID
    company_id: UUID
    category_id: UUID | None
    prefix: str
    separator: str
    padding: int
    updated_at: datetime
    is_legacy: bool = True
    is_authoritative: bool = False
    status_note: str = (
        'Legacy configuration. Asset reference numbering is centrally managed by ReferenceNumberService.'
    )


class AssetCreate(BaseModel):
    category_id: UUID
    asset_number: str | None = Field(default=None, min_length=1, max_length=80)
    serial_number: str | None = Field(default=None, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    acquisition_date: date | None = None
    acquisition_cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    status: str = Field(default='in_stock', pattern=r'^[a-z][a-z0-9_]{1,31}$')
    site_id: UUID | None = None
    location_id: UUID | None = None
    responsible_department_id: UUID | None = None
    cost_center_id: UUID | None = None
    custodian_name: str | None = Field(default=None, max_length=160)
    vendor_reference: str | None = Field(default=None, max_length=160)
    invoice_reference: str | None = Field(default=None, max_length=160)
    warranty_start: date | None = None
    warranty_end: date | None = None
    notes: str | None = None

    @model_validator(mode='after')
    def validate_warranty_range(self):
        if self.warranty_start and self.warranty_end and self.warranty_end < self.warranty_start:
            raise ValueError('warranty_end must be on or after warranty_start')
        if self.location_id and not self.site_id:
            raise ValueError('site_id is required when location_id is supplied')
        return self


class AssetUpdate(BaseModel):
    category_id: UUID | None = None
    serial_number: str | None = Field(default=None, max_length=120)
    manufacturer: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=120)
    acquisition_date: date | None = None
    acquisition_cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    status: str | None = Field(default=None, pattern=r'^[a-z][a-z0-9_]{1,31}$')
    site_id: UUID | None = None
    location_id: UUID | None = None
    responsible_department_id: UUID | None = None
    cost_center_id: UUID | None = None
    custodian_name: str | None = Field(default=None, max_length=160)
    vendor_reference: str | None = Field(default=None, max_length=160)
    invoice_reference: str | None = Field(default=None, max_length=160)
    warranty_start: date | None = None
    warranty_end: date | None = None
    notes: str | None = None

    @model_validator(mode='after')
    def validate_warranty_range(self):
        if self.warranty_start and self.warranty_end and self.warranty_end < self.warranty_start:
            raise ValueError('warranty_end must be on or after warranty_start')
        return self


class AssetRead(Record):
    id: UUID
    company_id: UUID
    category_id: UUID
    asset_number: str
    serial_number: str | None
    manufacturer: str | None
    model: str | None
    acquisition_date: date | None
    acquisition_cost: Decimal | None
    status: str
    site_id: UUID | None
    location_id: UUID | None
    responsible_department_id: UUID | None
    cost_center_id: UUID | None
    custodian_name: str | None
    vendor_reference: str | None
    invoice_reference: str | None
    warranty_start: date | None
    warranty_end: date | None
    notes: str | None
    created_at: datetime
    updated_at: datetime


class ImportRowError(BaseModel):
    row_number: int
    field: str
    value: str | None = None
    message: str
    code: str | None = None


class ImportRowWarning(BaseModel):
    row_number: int
    field: str
    message: str


class AssetImportPreviewResponse(BaseModel):
    valid: bool
    total_rows: int
    valid_rows: int
    invalid_rows: int
    preview_token: str | None = None
    errors: list[ImportRowError] = Field(default_factory=list)
    warnings: list[ImportRowWarning] = Field(default_factory=list)
    preview_rows: list[dict[str, Any]] = Field(default_factory=list)


class AssetImportConfirmRequest(BaseModel):
    preview_token: str = Field(min_length=1, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class AssetImportConfirmResponse(BaseModel):
    imported_count: int
    asset_numbers: list[str] = Field(default_factory=list)


class SupplierCreate(BaseModel):
    code: str = Field(min_length=1, max_length=32, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1, max_length=160)
    email: str | None = Field(default=None, max_length=320, pattern=r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
    phone: str | None = Field(default=None, max_length=64)
    notes: str | None = None


class SupplierRead(Record):
    id: UUID
    company_id: UUID
    code: str
    name: str
    email: str | None
    phone: str | None
    notes: str | None
    is_active: bool
    created_at: datetime


class PurchaseOrderLineCreate(BaseModel):
    category_id: UUID
    description: str = Field(min_length=1, max_length=300)
    quantity_ordered: int = Field(gt=0, le=10000)
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    discount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)
    tax_rate: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=6, decimal_places=2)
    tax_amount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)


class PurchaseOrderCreate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    supplier_id: UUID
    order_number: str | None = Field(default=None, max_length=64)
    ordered_date: date | None = None
    expected_date: date | None = None
    notes: str | None = None
    lines: list[PurchaseOrderLineCreate] = Field(min_length=1, max_length=100)

    @model_validator(mode='after')
    def validate_dates_and_internal_policy(self):
        if self.order_number is not None and self.order_number.strip():
            raise ValueError(
                'Manual purchase order numbers are not permitted for internal purchase orders. '
                'References are automatically generated by the reference numbering service.'
            )
        if self.expected_date and self.ordered_date and self.expected_date < self.ordered_date:
            raise ValueError('expected_date must be on or after ordered_date')
        return self


class PurchaseOrderLineUpdate(BaseModel):
    id: UUID | None = None
    category_id: UUID
    description: str = Field(min_length=1, max_length=300)
    quantity_ordered: int = Field(gt=0, le=10000)
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    discount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)
    tax_rate: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=6, decimal_places=2)
    tax_amount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)
    external_line_id: str | None = None
    line_number: int | None = None


class PurchaseOrderUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')

    supplier_id: UUID | None = None
    order_number: str | None = Field(default=None, min_length=1, max_length=64)
    ordered_date: date | None = None
    expected_date: date | None = None
    notes: str | None = None
    lines: list[PurchaseOrderLineUpdate] | None = Field(default=None, min_length=1)

    @model_validator(mode='after')
    def validate_expected_date(self):
        if self.expected_date and self.ordered_date and self.expected_date < self.ordered_date:
            raise ValueError('expected_date must be on or after ordered_date')
        return self


class PurchaseOrderCancel(BaseModel):
    model_config = ConfigDict(extra='forbid')

    reason: str = Field(min_length=3, max_length=500)


class ExternalPurchaseOrderLineImportPayload(BaseModel):
    model_config = ConfigDict(extra='forbid')

    external_line_id: str = Field(min_length=1, max_length=64)
    line_number: int | None = Field(default=None, gt=0)
    category_id: UUID | None = None
    category_external_code: str | None = Field(default=None, max_length=64)
    category_code: str | None = Field(default=None, max_length=64)
    description: str = Field(min_length=1, max_length=300)
    quantity_ordered: int = Field(gt=0, le=1000000)
    unit_cost: Decimal = Field(ge=0, max_digits=14, decimal_places=2)
    discount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)
    tax_rate: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=6, decimal_places=2)
    tax_amount: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=14, decimal_places=2)

    @model_validator(mode='after')
    def validate_category_identifier(self):
        cat_code = self.category_external_code or self.category_code
        if not self.category_id and not (cat_code and cat_code.strip()):
            raise ValueError('Either category_id or category_external_code must be provided')
        return self


class ExternalPurchaseOrderImportPayload(BaseModel):
    model_config = ConfigDict(extra='forbid')

    source_system: str = Field(min_length=1, max_length=32)
    source_instance_id: str | None = Field(default=None, max_length=64)
    external_reference: str = Field(min_length=1, max_length=64)
    external_system_id: str | None = Field(default=None, max_length=128)
    external_updated_at: datetime | None = None
    supplier_id: UUID | None = None
    supplier_external_code: str | None = Field(default=None, max_length=64)
    supplier_code: str | None = Field(default=None, max_length=64)
    ordered_date: date
    expected_date: date | None = None
    notes: str | None = None
    lines: list[ExternalPurchaseOrderLineImportPayload] = Field(min_length=1, max_length=1000)

    @model_validator(mode='after')
    def validate_supplier_and_dates(self):
        sup_code = self.supplier_external_code or self.supplier_code
        if not self.supplier_id and not (sup_code and sup_code.strip()):
            raise ValueError('Either supplier_id or supplier_external_code must be provided')
        if self.expected_date and self.ordered_date and self.expected_date < self.ordered_date:
            raise ValueError('expected_date must be on or after ordered_date')
        return self


class PurchaseOrderLineRead(Record):
    id: UUID
    company_id: UUID
    purchase_order_id: UUID
    category_id: UUID
    description: str
    quantity_ordered: int
    unit_cost: Decimal
    discount: Decimal = Decimal('0.00')
    tax_rate: Decimal = Decimal('0.00')
    tax_amount: Decimal = Decimal('0.00')
    line_subtotal: Decimal | None = None
    line_total: Decimal | None = None
    quantity_received: int = 0
    quantity_remaining: int = 0
    external_line_id: str | None = None
    line_number: int | None = None

    @model_validator(mode='after')
    def compute_line_totals(self):
        cost = Decimal(str(self.unit_cost)).quantize(Decimal('0.01'))
        if self.line_subtotal is None:
            self.line_subtotal = (cost * self.quantity_ordered).quantize(Decimal('0.01'))
        if self.line_total is None:
            disc = Decimal(str(self.discount or Decimal('0.00'))).quantize(Decimal('0.01'))
            tax = Decimal(str(self.tax_amount or Decimal('0.00'))).quantize(Decimal('0.01'))
            self.line_total = max(Decimal('0.00'), (self.line_subtotal - disc + tax).quantize(Decimal('0.01')))
        if self.quantity_remaining == 0 and self.quantity_received == 0:
            self.quantity_remaining = self.quantity_ordered
        return self


class PurchaseOrderRead(Record):
    id: UUID
    company_id: UUID
    supplier_id: UUID
    order_number: str
    origin: str
    source_system: str | None = None
    source_instance_id: str | None = None
    external_reference: str | None = None
    external_system_id: str | None = None
    external_last_synced_at: datetime | None = None
    external_updated_at: datetime | None = None
    external_payload_hash: str | None = None
    status: str
    ordered_date: date
    expected_date: date | None = None
    notes: str | None = None
    created_at: datetime
    cancelled_at: datetime | None = None
    cancelled_by_id: UUID | None = None
    cancellation_reason: str | None = None
    lines: list[PurchaseOrderLineRead]
    total_quantity: int = 0
    subtotal: Decimal = Decimal('0.00')
    total_discount: Decimal = Decimal('0.00')
    total_tax: Decimal = Decimal('0.00')
    total_amount: Decimal = Decimal('0.00')

    @model_validator(mode='after')
    def compute_po_totals(self):
        if self.lines:
            self.total_quantity = sum(line.quantity_ordered for line in self.lines)
            self.subtotal = sum(line.line_subtotal or Decimal('0.00') for line in self.lines).quantize(Decimal('0.01'))
            self.total_discount = sum(line.discount or Decimal('0.00') for line in self.lines).quantize(Decimal('0.01'))
            self.total_tax = sum(line.tax_amount or Decimal('0.00') for line in self.lines).quantize(Decimal('0.01'))
            self.total_amount = max(Decimal('0.00'), (self.subtotal - self.total_discount + self.total_tax).quantize(Decimal('0.01')))
        return self


class GoodsReceiptLineCreate(BaseModel):
    purchase_order_line_id: UUID
    quantity_received: int = Field(gt=0, le=10000)
    quantity_rejected: int = Field(default=0, ge=0, le=10000)
    serial_numbers: list[str | None] = Field(default_factory=list, max_length=10000)
    discrepancy_notes: str | None = None

    @model_validator(mode='after')
    def validate_rejected_quantity(self):
        if self.quantity_rejected > self.quantity_received:
            raise ValueError('quantity_rejected cannot exceed quantity_received')
        if self.serial_numbers and len(self.serial_numbers) != self.quantity_received - self.quantity_rejected:
            raise ValueError('serial_numbers must match the accepted quantity when provided')
        return self


class GoodsReceiptCreate(BaseModel):
    receipt_number: str | None = Field(default=None, max_length=64)
    received_date: date
    delivery_reference: str | None = Field(default=None, max_length=160)
    notes: str | None = None
    lines: list[GoodsReceiptLineCreate] = Field(min_length=1, max_length=100)


class ReceivedAssetRead(BaseModel):
    id: UUID
    asset_number: str
    serial_number: str | None
    status: str


class GoodsReceiptLineRead(BaseModel):
    id: UUID
    purchase_order_line_id: UUID
    quantity_received: int
    quantity_rejected: int
    quantity_reversed: int = 0
    discrepancy_notes: str | None
    assets: list[ReceivedAssetRead]


class GoodsReceiptRead(Record):
    id: UUID
    company_id: UUID
    purchase_order_id: UUID
    receipt_number: str
    received_date: date
    delivery_reference: str | None
    notes: str | None
    status: str = 'completed'
    created_at: datetime
    lines: list[GoodsReceiptLineRead]


class ReversalLineItem(BaseModel):
    goods_receipt_line_id: UUID
    asset_ids: list[UUID] = Field(min_length=1, max_length=10000)
    notes: str | None = None


class GoodsReceiptReversalCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=2000)
    lines: list[ReversalLineItem] = Field(min_length=1, max_length=100)


class ReversalAssetRead(BaseModel):
    id: UUID
    company_id: UUID
    reversal_id: UUID
    reversal_line_id: UUID
    goods_receipt_line_id: UUID
    asset_id: UUID
    asset_number: str
    serial_number: str | None
    created_at: datetime


class ReversalLineRead(BaseModel):
    id: UUID
    company_id: UUID
    reversal_id: UUID
    goods_receipt_line_id: UUID
    purchase_order_line_id: UUID
    quantity_reversed: int
    notes: str | None
    created_at: datetime
    assets: list[ReversalAssetRead] = []


class GoodsReceiptReversalRead(Record):
    id: UUID
    company_id: UUID
    goods_receipt_id: UUID
    purchase_order_id: UUID
    reversal_reference: str | None
    reversed_at: datetime
    reversed_by_id: UUID
    reason: str
    created_at: datetime
    lines: list[ReversalLineRead] = []


class AssetEligibilityCheckItem(BaseModel):
    asset_id: UUID
    asset_number: str
    serial_number: str | None
    status: str
    is_eligible: bool
    blocking_reasons: list[str] = []


class GoodsReceiptLineEligibilitySummary(BaseModel):
    goods_receipt_line_id: UUID
    purchase_order_line_id: UUID
    quantity_received: int
    quantity_rejected: int
    quantity_reversed: int
    unreversed_accepted_quantity: int
    eligible_asset_count: int


class GoodsReceiptReversalEligibilityResponse(BaseModel):
    goods_receipt_id: UUID
    receipt_number: str
    status: str
    is_reversible: bool
    total_accepted_quantity: int
    total_quantity_reversed: int
    unreversed_accepted_quantity: int
    lines: list[GoodsReceiptLineEligibilitySummary]
    assets: list[AssetEligibilityCheckItem]


class UsageCreate(BaseModel):
    department_id: UUID
    purpose: str | None = Field(default=None, max_length=300)


class UsageRead(Record):
    id: UUID
    company_id: UUID
    asset_id: UUID
    department_id: UUID
    purpose: str | None
    started_at: datetime
    ended_at: datetime | None
    created_at: datetime


class HistoryRead(Record):
    id: UUID
    company_id: UUID
    asset_id: UUID
    event_type: str
    field_name: str | None
    old_value: str | None
    new_value: str | None
    occurred_at: datetime


class AssignmentCreate(BaseModel):
    recipient_id: UUID
    effective_date: date
    responsible_department_id: UUID | None = None
    location_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=4000)
    reference: str | None = Field(default=None, max_length=160)


class HandoverCreate(BaseModel):
    handover_date: date
    condition: str | None = Field(default=None, max_length=80)
    included_items: str | None = Field(default=None, max_length=4000)
    acknowledgement: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=4000)


class ReturnCreate(BaseModel):
    return_date: date
    condition: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=4000)
    issue_details: str | None = Field(default=None, max_length=4000)
    next_asset_status: str = Field(pattern=r'^(in_stock|maintenance)$')


class TransferCreate(BaseModel):
    recipient_id: UUID
    effective_date: date
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    responsible_department_id: UUID | None = None
    location_id: UUID | None = None
    reference: str | None = Field(default=None, max_length=160)
    condition: str | None = Field(default=None, max_length=80)
    included_items: str | None = Field(default=None, max_length=4000)
    acknowledgement: str | None = Field(default=None, max_length=1000)
    notes: str | None = Field(default=None, max_length=4000)


class AssignmentRead(Record):
    id: UUID
    company_id: UUID
    asset_id: UUID
    recipient_id: UUID
    recipient_email: str
    responsible_department_id: UUID | None
    location_id: UUID | None
    effective_date: date
    status: str
    notes: str | None
    reference: str | None
    handover_date: date | None
    handover_condition: str | None
    included_items: str | None
    acknowledgement: str | None
    handover_notes: str | None
    ended_at: datetime | None
    return_date: date | None
    return_condition: str | None
    return_notes: str | None
    issue_details: str | None
    next_asset_status: str | None
    transfer_reason: str | None
    previous_assignment_id: UUID | None
    created_at: datetime


class AssignmentRecipientRead(BaseModel):
    id: UUID
    email: str


class AssetServiceContractCreate(BaseModel):
    contract_type: str = Field(pattern=r'^(warranty|amc)$')
    supplier_id: UUID | None = None
    provider_name: str | None = Field(default=None, max_length=160)
    reference_number: str | None = Field(default=None, max_length=160)
    start_date: date
    end_date: date
    coverage_description: str | None = Field(default=None, max_length=4000)
    support_contact: str | None = Field(default=None, max_length=320)
    notes: str | None = Field(default=None, max_length=4000)

    @model_validator(mode='after')
    def validate_contract_dates(self):
        if self.end_date < self.start_date:
            raise ValueError('end_date must be on or after start_date')
        return self


class AssetServiceContractRead(Record):
    id: UUID
    company_id: UUID
    asset_id: UUID
    supplier_id: UUID | None
    contract_type: str
    provider_name: str | None
    reference_number: str | None
    start_date: date
    end_date: date
    coverage_description: str | None
    support_contact: str | None
    notes: str | None
    status: str
    coverage_status: str
    created_at: datetime


class MaintenanceRequestCreate(BaseModel):
    asset_id: UUID
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    issue_description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
    priority: str = Field(default='normal', pattern=r'^(low|normal|high|urgent)$')
    reported_date: date
    assignee_id: UUID | None = None


class MaintenanceRequestUpdate(BaseModel):
    status: str | None = Field(default=None, pattern=r'^(open|in_progress|resolved|closed)$')
    assignee_id: UUID | None = None
    diagnosis: str | None = Field(default=None, max_length=8000)
    work_performed: str | None = Field(default=None, max_length=8000)
    resolution_notes: str | None = Field(default=None, max_length=8000)
    completed_date: date | None = None
    cost: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)

    @model_validator(mode='after')
    def validate_completion(self):
        if self.status == 'resolved' and self.completed_date is None:
            raise ValueError('completed_date is required when resolving a request')
        return self


class MaintenanceRequestRead(Record):
    id: UUID
    company_id: UUID
    asset_id: UUID
    asset_number: str
    requester_id: UUID
    requester_email: str
    assignee_id: UUID | None
    assignee_email: str | None
    title: str
    issue_description: str
    priority: str
    status: str
    reported_date: date
    diagnosis: str | None
    work_performed: str | None
    resolution_notes: str | None
    completed_date: date | None
    cost: Decimal | None
    created_at: datetime
    updated_at: datetime
    work_order_number: str | None = None
    origin: str = 'corrective'
    preventive_plan_id: UUID | None = None
    schedule_occurrence_id: UUID | None = None


class PreventivePlanChecklistCreate(BaseModel):
    item_description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    response_type: str = Field(default='pass_fail', pattern=r'^(pass_fail|completed|numeric|text)$')
    is_critical: bool = False
    display_order: int = 1


class PreventivePlanChecklistRead(Record):
    id: UUID
    company_id: UUID
    plan_id: UUID
    item_description: str
    response_type: str
    is_critical: bool
    display_order: int
    created_at: datetime


class PreventiveMaintenancePlanCreate(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    description: str | None = Field(default=None, max_length=4000)
    maintenance_type: str = Field(
        default='preventive_service',
        pattern=r'^(inspection|preventive_service|calibration|oil_grease|safety_check|overhaul)$',
    )
    recurrence_type: str = Field(
        pattern=r'^(daily|weekly|monthly|quarterly|semi_annually|yearly|custom)$',
    )
    interval_days: int | None = Field(default=None, ge=1, le=3650)
    priority: str = Field(default='normal', pattern=r'^(low|normal|high|urgent)$')
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=10080)
    effective_start_date: date
    effective_end_date: date | None = None
    default_assignee_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=4000)
    asset_ids: list[UUID] = Field(default_factory=list)
    checklist_items: list[PreventivePlanChecklistCreate] = Field(default_factory=list)

    @model_validator(mode='after')
    def validate_dates_and_interval(self):
        if self.effective_end_date and self.effective_end_date < self.effective_start_date:
            raise ValueError('effective_end_date cannot precede effective_start_date')
        if self.recurrence_type == 'custom' and (self.interval_days is None or self.interval_days < 1):
            raise ValueError('interval_days is required and must be >= 1 when recurrence_type is custom')
        return self


class PreventiveMaintenancePlanUpdate(BaseModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    description: str | None = Field(default=None, max_length=4000)
    maintenance_type: str | None = Field(
        default=None,
        pattern=r'^(inspection|preventive_service|calibration|oil_grease|safety_check|overhaul)$',
    )
    recurrence_type: str | None = Field(
        default=None,
        pattern=r'^(daily|weekly|monthly|quarterly|semi_annually|yearly|custom)$',
    )
    interval_days: int | None = Field(default=None, ge=1, le=3650)
    priority: str | None = Field(default=None, pattern=r'^(low|normal|high|urgent)$')
    estimated_duration_minutes: int | None = Field(default=None, ge=1, le=10080)
    effective_start_date: date | None = None
    effective_end_date: date | None = None
    status: str | None = Field(default=None, pattern=r'^(active|inactive|archived)$')
    default_assignee_id: UUID | None = None
    notes: str | None = Field(default=None, max_length=4000)


class PreventiveMaintenancePlanRead(Record):
    id: UUID
    company_id: UUID
    plan_reference: str
    title: str
    description: str | None
    maintenance_type: str
    recurrence_type: str
    interval_days: int | None
    priority: str
    estimated_duration_minutes: int | None
    effective_start_date: date
    effective_end_date: date | None
    status: str
    default_assignee_id: UUID | None
    default_assignee_email: str | None = None
    notes: str | None
    created_by_id: UUID
    created_at: datetime
    updated_at: datetime
    asset_count: int = 0
    next_due_date: date | None = None


class PreventivePlanAssetRead(Record):
    id: UUID
    company_id: UUID
    plan_id: UUID
    asset_id: UUID
    asset_number: str
    asset_model: str | None = None
    category_name: str | None = None
    is_active: bool
    created_at: datetime


class PreventivePlanAssetAdd(BaseModel):
    asset_ids: list[UUID]


class PreventiveMaintenanceScheduleRead(Record):
    id: UUID
    company_id: UUID
    plan_id: UUID
    plan_reference: str
    plan_title: str
    asset_id: UUID
    asset_number: str
    scheduled_date: date
    due_date: date
    status: str
    work_order_id: UUID | None = None
    work_order_number: str | None = None
    generated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class MaintenanceChecklistItemRead(Record):
    id: UUID
    company_id: UUID
    work_order_id: UUID
    template_item_id: UUID | None
    item_description: str
    response_type: str
    is_critical: bool
    display_order: int
    response_value: str | None
    remarks: str | None
    is_completed: bool
    completed_by_id: UUID | None
    completed_by_email: str | None = None
    completed_at: datetime | None
    created_at: datetime


class MaintenanceChecklistItemResponse(BaseModel):
    response_value: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    remarks: str | None = Field(default=None, max_length=4000)


class MaintenanceWorkOrderRead(MaintenanceRequestRead):
    preventive_plan_reference: str | None = None
    checklist_total: int = 0
    checklist_completed: int = 0
    critical_pending: int = 0


T = TypeVar('T')


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


class CategoryMetric(BaseModel):
    category_id: UUID
    category_name: str
    count: int


class SiteMetric(BaseModel):
    site_id: UUID | None
    site_name: str
    count: int


class DepartmentMetric(BaseModel):
    department_id: UUID | None
    department_name: str
    count: int


class ExpiringContractMetric(BaseModel):
    id: UUID
    contract_type: str
    reference_number: str | None
    provider_name: str | None
    asset_id: UUID
    asset_number: str
    end_date: date
    days_remaining: int


class MaintenanceSummaryMetric(BaseModel):
    open: int
    in_progress: int
    resolved: int
    closed: int
    total_open_and_in_progress: int
    preventive_plans_active: int = 0
    preventive_work_orders_open: int = 0
    preventive_schedules_due_soon: int = 0
    preventive_schedules_overdue: int = 0
    preventive_compliance_rate: float = 100.0


class ProcurementSummaryMetric(BaseModel):
    total_purchase_orders: int
    orders_by_status: dict[str, int]
    total_goods_receipts: int
    total_items_received: int
    total_items_rejected: int


class RecentActivityMetric(BaseModel):
    id: UUID
    action: str
    entity_type: str
    entity_id: str | None
    actor_id: UUID | None
    actor_email: str | None = None
    outcome: str
    occurred_at: datetime


class DashboardResponse(BaseModel):
    total_assets: int
    assets_by_status: dict[str, int]
    assets_by_category: list[CategoryMetric]
    assets_by_site: list[SiteMetric]
    assets_by_department: list[DepartmentMetric]
    expiring_contracts_count: int
    expiring_contracts: list[ExpiringContractMetric]
    maintenance_summary: MaintenanceSummaryMetric
    procurement_summary: ProcurementSummaryMetric
    recent_activity: list[RecentActivityMetric]


class AssetRegisterReportItem(BaseModel):
    id: UUID
    asset_number: str
    category_id: UUID
    category_name: str
    manufacturer: str | None
    model: str | None
    serial_number: str | None
    status: str
    site_id: UUID | None
    site_name: str | None
    department_id: UUID | None
    department_name: str | None
    custodian_name: str | None
    acquisition_date: date | None
    acquisition_cost: Decimal | None
    warranty_start: date | None
    warranty_end: date | None


class AssetAllocationReportItem(BaseModel):
    assignment_id: UUID | None
    asset_id: UUID
    asset_number: str
    model: str | None
    category_name: str
    recipient_id: UUID | None
    recipient_email: str | None
    department_id: UUID | None
    department_name: str | None
    site_id: UUID | None
    site_name: str | None
    location_id: UUID | None
    location_name: str | None
    effective_date: date | None
    status: str
    reference: str | None


class WarrantyExpiryReportItem(BaseModel):
    id: UUID
    contract_type: str
    reference_number: str | None
    provider_name: str | None
    supplier_name: str | None
    asset_id: UUID
    asset_number: str
    asset_model: str | None
    start_date: date
    end_date: date
    days_remaining: int
    status: str
    coverage_status: str
    support_contact: str | None


class MaintenanceReportItem(BaseModel):
    id: UUID
    title: str
    asset_id: UUID
    asset_number: str
    priority: str
    status: str
    requester_email: str
    assignee_email: str | None
    reported_date: date
    completed_date: date | None
    cost: Decimal | None
    diagnosis: str | None
    work_performed: str | None
    resolution_notes: str | None


class ProcurementReportLineItem(BaseModel):
    line_id: UUID
    category_id: UUID
    category_name: str
    description: str
    quantity_ordered: int
    quantity_received: int
    quantity_rejected: int
    quantity_outstanding: int
    unit_cost: Decimal


class ProcurementReportItem(BaseModel):
    order_id: UUID
    order_number: str
    supplier_id: UUID
    supplier_name: str
    ordered_date: date
    expected_date: date | None
    order_status: str
    total_ordered_quantity: int
    total_received_quantity: int
    total_outstanding_quantity: int
    lines: list[ProcurementReportLineItem]
    receipt_numbers: list[str]


class VerificationCampaignCreate(BaseModel):
    campaign_reference: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=160)
    description: str | None = None
    start_date: date
    end_date: date
    scope_category_ids: list[UUID] | None = None
    scope_location_ids: list[UUID] | None = None


class VerificationCampaignUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    scope_category_ids: list[UUID] | None = None
    scope_location_ids: list[UUID] | None = None


class VerificationCampaignStatusTransition(BaseModel):
    status: str = Field(pattern=r'^(in_progress|under_review|completed|cancelled)$')
    notes: str | None = None


class VerificationCampaignRead(Record):
    id: UUID
    company_id: UUID
    campaign_reference: str
    name: str
    description: str | None = None
    status: str
    start_date: date
    end_date: date
    scope_category_ids: list[UUID] | None = None
    scope_location_ids: list[UUID] | None = None
    created_by_id: UUID
    created_by_name: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    closed_by_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    total_expected: int = 0
    total_verified: int = 0
    total_unverified: int = 0
    total_missing: int = 0
    total_discrepancies: int = 0
    total_unregistered: int = 0
    completion_percentage: float = 0.0


class VerificationExpectedAssetRead(Record):
    id: UUID
    company_id: UUID
    campaign_id: UUID
    asset_id: UUID
    asset_number: str
    category_id: UUID
    category_name: str | None = None
    serial_number: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    expected_site_id: UUID | None = None
    site_name: str | None = None
    expected_location_id: UUID | None = None
    location_name: str | None = None
    expected_department_id: UUID | None = None
    department_name: str | None = None
    expected_custodian_id: UUID | None = None
    expected_custodian_name: str | None = None
    expected_condition: str | None = None
    expected_status: str
    is_verified: bool = False
    observation_id: UUID | None = None
    observation_found: bool | None = None
    has_discrepancy: bool = False
    discrepancy_types: list[str] = Field(default_factory=list)
    is_preview: bool = False
    created_at: datetime


class VerificationObservationCreate(BaseModel):
    is_found: bool = True
    actual_location_id: UUID | None = None
    actual_custodian_id: UUID | None = None
    observed_condition: str = Field(default='good', max_length=32)
    verification_date: date | None = None
    remarks: str | None = None
    reference_notes: str | None = None


class VerificationObservationRead(Record):
    id: UUID
    company_id: UUID
    campaign_id: UUID
    expected_asset_id: UUID | None = None
    asset_id: UUID | None = None
    asset_number: str | None = None
    is_found: bool
    actual_site_id: UUID | None = None
    actual_site_name: str | None = None
    actual_location_id: UUID | None = None
    actual_location_name: str | None = None
    actual_department_id: UUID | None = None
    actual_custodian_id: UUID | None = None
    actual_custodian_name: str | None = None
    observed_condition: str
    verification_date: date
    verified_by_id: UUID
    verified_by_name: str | None = None
    remarks: str | None = None
    reference_notes: str | None = None
    created_at: datetime


class VerificationDiscrepancyResolveRequest(BaseModel):
    resolution_action: str = Field(pattern=r'^(update_master|register_asset|mark_missing|dismiss|no_change)$')
    resolution_notes: str = Field(min_length=1, max_length=500)


class VerificationDiscrepancyRead(Record):
    id: UUID
    company_id: UUID
    campaign_id: UUID
    campaign_reference: str | None = None
    observation_id: UUID | None = None
    expected_asset_id: UUID | None = None
    asset_id: UUID | None = None
    asset_number: str | None = None
    discrepancy_type: str
    status: str
    expected_data: dict | None = None
    observed_data: dict | None = None
    notes: str | None = None
    resolution_action: str | None = None
    resolution_notes: str | None = None
    resolved_by_id: UUID | None = None
    resolved_by_name: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class VerificationUnregisteredAssetCreate(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    category_id: UUID
    serial_number: str | None = None
    site_id: UUID | None = None
    location_id: UUID | None = None
    custodian_id: UUID | None = None
    observed_condition: str | None = 'good'
    remarks: str | None = None


class VerificationUnregisteredAssetRegister(BaseModel):
    asset_number: str | None = None
    cost_center_id: UUID | None = None
    responsible_department_id: UUID | None = None
    acquisition_cost: Decimal | None = None
    acquisition_date: date | None = None
    resolution_notes: str = Field(default='Registered from verification finding', min_length=1)


class VerificationUnregisteredAssetRead(Record):
    id: UUID
    company_id: UUID
    campaign_id: UUID
    observation_id: UUID | None = None
    discrepancy_id: UUID | None = None
    serial_number: str | None = None
    description: str
    category_id: UUID
    category_name: str | None = None
    site_id: UUID | None = None
    site_name: str | None = None
    location_id: UUID | None = None
    location_name: str | None = None
    custodian_id: UUID | None = None
    custodian_name: str | None = None
    observed_condition: str | None = None
    remarks: str | None = None
    status: str
    registered_asset_id: UUID | None = None
    registered_asset_number: str | None = None
    created_at: datetime


class VerificationDashboardSummary(BaseModel):
    campaign_id: UUID
    campaign_reference: str
    campaign_name: str
    status: str
    start_date: date
    end_date: date
    total_expected: int
    total_verified: int
    total_unverified: int
    total_missing: int
    completion_percentage: float
    discrepancies_by_type: dict[str, int]
    unregistered_count: int
    pending_resolutions: int
    resolved_resolutions: int


class VerificationCampaignReportItem(BaseModel):
    campaign_id: UUID
    campaign_reference: str
    campaign_name: str
    status: str
    start_date: date
    end_date: date
    total_expected: int
    total_verified: int
    total_missing: int
    discrepancy_count: int
    unregistered_count: int
    completion_percentage: float
    created_at: datetime
    completed_at: datetime | None = None


class VerificationDiscrepancyReportItem(BaseModel):
    discrepancy_id: UUID
    campaign_reference: str
    campaign_name: str
    asset_number: str | None = None
    discrepancy_type: str
    status: str
    expected_summary: str | None = None
    observed_summary: str | None = None
    notes: str | None = None
    resolution_action: str | None = None
    resolution_notes: str | None = None
    resolved_by_name: str | None = None
    resolved_at: datetime | None = None
    created_at: datetime


class AssetBookCreate(BaseModel):
    book_code: str = Field(min_length=1, max_length=32, pattern=r'^[A-Za-z0-9_-]+$')
    name: str = Field(min_length=1, max_length=120)
    book_type: str = Field(pattern=r'^(statutory|group_reporting|tax|management)$')
    accounting_framework: str = Field(
        pattern=r'^(IND_AS|INDIAN_AS|IFRS|IFRS_SME|SOCPA_IFRS|US_GAAP|CUSTOM)$'
    )
    currency: str = Field(min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    fiscal_year_start_month: int = Field(ge=1, le=12)
    proration_mode: str = Field(pattern=r'^(full_month|pro_rata_daily)$')
    localization_pack_code: str | None = Field(default=None, min_length=1, max_length=32)
    is_primary: bool = False
    effective_from: date
    effective_to: date | None = None

    @field_validator('currency')
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        return v.upper()

    @model_validator(mode='after')
    def validate_effective_dates(self):
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError('effective_to cannot precede effective_from')
        return self


class AssetBookUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    accounting_framework: str | None = Field(
        default=None,
        pattern=r'^(IND_AS|INDIAN_AS|IFRS|IFRS_SME|SOCPA_IFRS|US_GAAP|CUSTOM)$',
    )
    fiscal_year_start_month: int | None = Field(default=None, ge=1, le=12)
    proration_mode: str | None = Field(default=None, pattern=r'^(full_month|pro_rata_daily)$')
    status: str | None = Field(default=None, pattern=r'^(active|inactive)$')
    effective_to: date | None = None


class AssetBookRead(Record):
    id: UUID
    company_id: UUID
    book_code: str
    name: str
    book_type: str
    accounting_framework: str
    currency: str
    fiscal_year_start_month: int
    proration_mode: str
    localization_pack_code: str | None = None
    is_primary: bool
    status: str
    effective_from: date
    effective_to: date | None = None
    created_at: datetime
    updated_at: datetime


class AssetFinancialCreate(BaseModel):
    capitalised_cost: Decimal = Field(ge=0, max_digits=18, decimal_places=4)
    currency: str = Field(default='INR', min_length=3, max_length=3)
    transaction_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    transaction_cost: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    historical_fx_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    fx_rate_date: date | None = None
    fx_rate_source: str | None = Field(default=None, max_length=64)
    depreciation_method: str = Field(default='straight_line', pattern=r'^straight_line$')
    useful_life_months: int = Field(ge=1, le=1200)
    residual_value: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=18, decimal_places=4)
    depreciation_start_date: date

    @field_validator('currency', 'transaction_currency')
    @classmethod
    def normalize_currency_codes(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @model_validator(mode='after')
    def validate_residual_le_cost(self):
        if self.residual_value > self.capitalised_cost:
            raise ValueError('residual_value cannot exceed capitalised_cost')
        return self


class AssetFinancialUpdate(BaseModel):
    capitalised_cost: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    transaction_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    transaction_cost: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    historical_fx_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    fx_rate_date: date | None = None
    fx_rate_source: str | None = Field(default=None, max_length=64)
    depreciation_method: str | None = Field(default=None, pattern=r'^straight_line$')
    useful_life_months: int | None = Field(default=None, ge=1, le=1200)
    residual_value: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    depreciation_start_date: date | None = None

    @field_validator('currency', 'transaction_currency')
    @classmethod
    def normalize_currency_codes(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None

    @model_validator(mode='after')
    def validate_residual_le_cost(self):
        if self.capitalised_cost is not None and self.residual_value is not None:
            if self.residual_value > self.capitalised_cost:
                raise ValueError('residual_value cannot exceed capitalised_cost')
        return self


class AssetFinancialAdjust(BaseModel):
    useful_life_months: int | None = Field(default=None, ge=1, le=1200)
    residual_value: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    notes: str | None = None


class AssetFinancialRead(Record):
    id: UUID
    company_id: UUID
    book_id: UUID
    asset_id: UUID
    capitalised_cost: Decimal
    currency: str
    transaction_currency: str | None = None
    transaction_cost: Decimal | None = None
    historical_fx_rate: Decimal | None = None
    fx_rate_date: date | None = None
    fx_rate_source: str | None = None
    depreciation_method: str
    useful_life_months: int
    residual_value: Decimal
    depreciation_start_date: date
    accumulated_depreciation: Decimal
    current_book_value: Decimal
    financial_status: str
    created_at: datetime
    updated_at: datetime


class DepreciationScheduleItem(BaseModel):
    period: str
    period_start_date: date
    period_end_date: date
    depreciation_amount: Decimal
    accumulated_depreciation: Decimal
    book_value: Decimal
    status: str  # 'posted', 'pending', 'skipped'


class DepreciationPostRequest(BaseModel):
    period: str = Field(min_length=1, max_length=32)
    notes: str | None = None


class BatchDepreciationRequest(BaseModel):
    period: str = Field(min_length=1, max_length=32)
    notes: str | None = None


class BatchDepreciationResult(BaseModel):
    period: str
    processed_count: int
    posted_count: int
    skipped_count: int
    total_depreciation_posted: Decimal
    posted_asset_ids: list[UUID]
    skipped: list[dict]


class AssetDepreciationEntryRead(Record):
    id: UUID
    company_id: UUID
    book_id: UUID
    asset_id: UUID
    ledger_sequence: int = 1
    entry_type: str = 'normal'
    period: str
    period_start_date: date
    period_end_date: date
    depreciation_amount: Decimal
    accumulated_depreciation_after: Decimal
    book_value_after: Decimal
    method: str
    reverses_entry_id: UUID | None = None
    reversal_reason: str | None = None
    posted_by_id: UUID
    posted_at: datetime
    notes: str | None


class AssetDisposalCreate(BaseModel):
    disposal_date: date
    disposal_reason: Literal['sale', 'scrap', 'lost', 'damaged', 'obsolete', 'donated', 'trade_in', 'other']
    disposal_method: Literal['auction', 'direct_sale', 'certified_destruction', 'recycled', 'trade_in', 'written_off', 'other']
    sale_proceeds: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=18, decimal_places=4)
    transaction_currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r'^[A-Za-z]{3}$')
    transaction_proceeds: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    disposal_fx_rate: Decimal | None = Field(default=None, gt=0, max_digits=18, decimal_places=8)
    notes: str | None = None

    @field_validator('transaction_currency')
    @classmethod
    def normalize_tx_currency(cls, v: str | None) -> str | None:
        return v.upper() if v is not None else None


class AssetDisposalRead(Record):
    id: UUID
    company_id: UUID
    book_id: UUID
    asset_id: UUID
    disposal_date: date
    disposal_reason: str
    disposal_method: str
    sale_proceeds: Decimal
    transaction_currency: str | None = None
    transaction_proceeds: Decimal | None = None
    disposal_fx_rate: Decimal | None = None
    net_book_value_at_disposal: Decimal
    gain_loss: Decimal
    notes: str | None
    disposed_by_id: UUID
    approval_status: str = 'approved'
    requested_by_id: UUID | None = None
    approved_by_id: UUID | None = None
    approved_at: datetime | None = None
    created_at: datetime


class AccountingPeriodGenerateFY(BaseModel):
    fiscal_year_start_year: int = Field(ge=2000, le=2100)


class AccountingPeriodCustomCreate(BaseModel):
    fiscal_year_label: str = Field(min_length=1, max_length=16)
    period: str = Field(min_length=1, max_length=16, pattern=r'^[A-Za-z0-9_-]+$')
    period_type: str = Field(default='stub', pattern=r'^(monthly|stub|custom)$')
    start_date: date
    end_date: date

    @field_validator('fiscal_year_label')
    @classmethod
    def validate_non_blank_fy_label(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError('fiscal_year_label must not be blank')
        return cleaned

    @model_validator(mode='after')
    def validate_dates(self):
        if self.end_date < self.start_date:
            raise ValueError('end_date cannot precede start_date')
        return self


class AccountingPeriodReopen(BaseModel):
    reason: str = Field(min_length=1, max_length=500)

    @field_validator('reason')
    @classmethod
    def validate_non_blank_reason(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError('Reopen reason must not be blank')
        return cleaned


class AccountingPeriodRead(Record):
    id: UUID
    company_id: UUID
    book_id: UUID
    fiscal_year_label: str
    period: str
    period_type: str = 'monthly'
    start_date: date
    end_date: date
    status: str
    closed_by_id: UUID | None = None
    closed_at: datetime | None = None
    reopened_by_id: UUID | None = None
    reopened_at: datetime | None = None
    reopen_reason: str | None = None
    hard_lock_requested_by_id: UUID | None = None
    hard_lock_approved_by_id: UUID | None = None
    hard_locked_at: datetime | None = None
    hard_lock_reason: str | None = None
    audit_issue_reference: str | None = None
    created_at: datetime
    updated_at: datetime


class AssetCategoryFinancialPolicyUpsert(BaseModel):
    is_fixed_asset_class: bool = True
    depreciation_method: str = Field(default='straight_line', pattern=r'^(straight_line|wdv)$')
    useful_life_months: int = Field(default=36, ge=1, le=1200)
    residual_value_percent: Decimal = Field(default=Decimal('5.00'), ge=0, le=100, max_digits=5, decimal_places=2)
    capitalization_threshold: Decimal = Field(default=Decimal('0.00'), ge=0, max_digits=18, decimal_places=4)
    wdv_annual_rate: Decimal | None = Field(default=None, gt=0, le=100, max_digits=7, decimal_places=4)
    asset_gl_code: str | None = Field(default=None, max_length=32)
    accum_depr_gl_code: str | None = Field(default=None, max_length=32)
    depr_expense_gl_code: str | None = Field(default=None, max_length=32)
    effective_from: date | None = None
    effective_to: date | None = None
    change_reason: str | None = Field(default=None, max_length=500)

    @field_validator('asset_gl_code', 'accum_depr_gl_code', 'depr_expense_gl_code')
    @classmethod
    def normalize_gl_code(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = v.strip()
        return cleaned or None

    @model_validator(mode='after')
    def validate_method_rate_consistency(self):
        if self.depreciation_method == 'straight_line' and self.wdv_annual_rate is not None:
            raise ValueError('wdv_annual_rate must be null when depreciation_method is straight_line')
        if self.effective_from is not None and self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError('effective_to cannot precede effective_from')
        return self


class AssetCategoryFinancialPolicyVersionCreate(AssetCategoryFinancialPolicyUpsert):
    effective_from: date


class AssetCategoryFinancialPolicyDraftUpdate(BaseModel):
    is_fixed_asset_class: bool | None = None
    depreciation_method: str | None = Field(default=None, pattern=r'^(straight_line|wdv)$')
    useful_life_months: int | None = Field(default=None, ge=1, le=1200)
    residual_value_percent: Decimal | None = Field(default=None, ge=0, le=100, max_digits=5, decimal_places=2)
    capitalization_threshold: Decimal | None = Field(default=None, ge=0, max_digits=18, decimal_places=4)
    wdv_annual_rate: Decimal | None = Field(default=None, gt=0, le=100, max_digits=7, decimal_places=4)
    asset_gl_code: str | None = Field(default=None, max_length=32)
    accum_depr_gl_code: str | None = Field(default=None, max_length=32)
    depr_expense_gl_code: str | None = Field(default=None, max_length=32)
    effective_from: date | None = None
    effective_to: date | None = None
    change_reason: str | None = Field(default=None, max_length=500)


class AssetCategoryFinancialPolicyRead(Record):
    id: UUID
    company_id: UUID
    book_id: UUID
    category_id: UUID
    version_number: int = 1
    effective_from: date
    effective_to: date | None = None
    status: str = 'active'
    is_fixed_asset_class: bool
    depreciation_method: str
    useful_life_months: int
    residual_value_percent: Decimal
    capitalization_threshold: Decimal
    wdv_annual_rate: Decimal | None = None
    asset_gl_code: str | None = None
    accum_depr_gl_code: str | None = None
    depr_expense_gl_code: str | None = None
    created_by_id: UUID | None = None
    approved_by_id: UUID | None = None
    approved_at: datetime | None = None
    change_reason: str | None = None
    created_at: datetime
    updated_at: datetime


class AssetDepreciationReportItem(BaseModel):
    asset_id: UUID
    asset_number: str
    asset_name: str
    category_name: str
    site_name: str | None = None
    location_name: str | None = None
    acquisition_date: date | None = None
    capitalised_cost: Decimal
    currency: str
    depreciation_method: str
    useful_life_months: int
    residual_value: Decimal
    depreciation_start_date: date
    accumulated_depreciation: Decimal
    current_book_value: Decimal
    financial_status: str


class AssetDisposalReportItem(BaseModel):
    asset_id: UUID
    asset_number: str
    asset_name: str
    category_name: str
    acquisition_date: date | None = None
    acquisition_cost: Decimal | None = None
    disposal_date: date
    disposal_reason: str
    disposal_method: str
    sale_proceeds: Decimal
    net_book_value_at_disposal: Decimal
    gain_loss: Decimal
    disposed_by_email: str | None = None
    notes: str | None = None


class FinancialDashboardMetric(BaseModel):
    total_capitalised_cost: Decimal
    total_accumulated_depreciation: Decimal
    total_net_book_value: Decimal
    approaching_eol_count: int
    fully_depreciated_active_count: int
    disposed_count: int
    total_disposal_proceeds: Decimal
    total_disposal_gain_loss: Decimal


class AssetAlertRead(Record):
    id: UUID
    company_id: UUID
    alert_type: str
    severity: str
    status: str
    title: str
    description: str | None = None
    entity_type: str
    entity_id: UUID
    entity_reference: str | None = None
    asset_id: UUID | None = None
    due_date: date | None = None
    days_overdue: int | None = None
    responsible_user_id: UUID | None = None
    responsible_user_email: str | None = None
    target_route: str | None = None
    acknowledged_at: datetime | None = None
    acknowledged_by_id: UUID | None = None
    acknowledged_by_email: str | None = None
    resolved_at: datetime | None = None
    resolved_by_id: UUID | None = None
    resolved_by_email: str | None = None
    resolution_reason: str | None = None
    resolution_notes: str | None = None
    created_at: datetime
    updated_at: datetime


class AssetAlertSummary(BaseModel):
    total_open: int
    total_acknowledged: int
    total_resolved: int
    total_dismissed: int
    critical_count: int
    warning_count: int
    info_count: int
    by_type: dict[str, int]


class AlertAcknowledgeRequest(BaseModel):
    notes: str | None = None


class AlertAssignRequest(BaseModel):
    responsible_user_id: UUID


class AlertResolveRequest(BaseModel):
    resolution_reason: str = Field(default='manual_resolution', pattern=r'^(manual_resolution|source_resolved)$')
    resolution_notes: str | None = None


class AlertDismissRequest(BaseModel):
    resolution_notes: str | None = None


class AlertSyncResponse(BaseModel):
    synced: bool
    created_count: int
    updated_count: int
    auto_resolved_count: int
    active_count: int


class ScheduledJobExecutionRead(BaseModel):
    id: UUID
    job_name: str
    status: str
    started_at: datetime
    last_heartbeat_at: datetime
    completed_at: datetime | None = None
    duration_ms: int | None = None
    total_companies_processed: int = 0
    alerts_created: int = 0
    alerts_updated: int = 0
    alerts_auto_resolved: int = 0
    error_message: str | None = None
    node_id: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NotificationRead(BaseModel):
    id: UUID
    company_id: UUID | None = None
    recipient_user_id: UUID
    notification_type: str
    title: str
    message: str
    severity: str
    entity_type: str | None = None
    entity_id: UUID | None = None
    target_route: str | None = None
    status: str
    read_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class NotificationUnreadCount(BaseModel):
    unread_count: int


class NotificationDeliveryRead(BaseModel):
    id: UUID
    notification_id: UUID
    channel: str
    recipient_address: str
    status: str
    attempts: int
    last_attempt_at: datetime | None = None
    sent_at: datetime | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)






# ============================================================================
# Goods Return to Vendor (GRR) Schemas - Milestone 2E.3
# ============================================================================

class GoodsReturnLineCreate(BaseModel):
    goods_receipt_reversal_asset_id: UUID
    return_condition: str = Field(default="as_received", max_length=64)
    notes: str | None = None


class GoodsReturnLineRead(BaseModel):
    id: UUID
    company_id: UUID
    goods_return_id: UUID
    goods_receipt_reversal_id: UUID
    goods_receipt_reversal_asset_id: UUID
    goods_receipt_reversal_line_id: UUID
    goods_receipt_line_id: UUID
    asset_id: UUID
    asset_number: str | None = None
    serial_number: str | None = None
    return_condition: str
    notes: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class GoodsReturnCreate(BaseModel):
    goods_receipt_reversal_id: UUID
    return_date: date
    return_reason: str
    vendor_reference: str | None = None
    dispatch_reference: str | None = None
    transport_details: str | None = None
    notes: str | None = None
    lines: list[GoodsReturnLineCreate] = Field(min_length=1)


class GoodsReturnUpdate(BaseModel):
    return_date: date | None = None
    return_reason: str | None = None
    vendor_reference: str | None = None
    dispatch_reference: str | None = None
    transport_details: str | None = None
    notes: str | None = None
    lines: list[GoodsReturnLineCreate] | None = None


class GoodsReturnDispatch(BaseModel):
    dispatch_reference: str = Field(min_length=1, max_length=128)
    transport_details: str | None = None
    notes: str | None = None


class GoodsReturnCancel(BaseModel):
    cancellation_reason: str = Field(min_length=3)


class GoodsReturnRead(BaseModel):
    id: UUID
    company_id: UUID
    return_number: str
    supplier_id: UUID
    purchase_order_id: UUID
    original_goods_receipt_id: UUID
    goods_receipt_reversal_id: UUID
    return_date: date
    status: str
    return_reason: str
    vendor_reference: str | None = None
    dispatch_reference: str | None = None
    transport_details: str | None = None
    notes: str | None = None
    policy_strict_approval_applied: bool | None = None
    created_by_id: UUID
    created_at: datetime
    approved_by_id: UUID | None = None
    approved_at: datetime | None = None
    dispatched_by_id: UUID | None = None
    dispatched_at: datetime | None = None
    completed_by_id: UUID | None = None
    completed_at: datetime | None = None
    cancelled_by_id: UUID | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None
    lines: list[GoodsReturnLineRead] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class GoodsReturnWarehouseReceiptLineCreate(BaseModel):
    goods_return_line_id: UUID
    condition_on_return: str = Field(default="intact", max_length=64)
    notes: str | None = None


class GoodsReturnWarehouseReceiptCreate(BaseModel):
    receipt_date: date
    warehouse_location_id: UUID | None = None
    dispatch_reference: str | None = None
    reason: str = Field(min_length=3)
    notes: str | None = None
    lines: list[GoodsReturnWarehouseReceiptLineCreate] = Field(min_length=1)


class GoodsReturnWarehouseReceiptLineRead(BaseModel):
    id: UUID
    company_id: UUID
    warehouse_receipt_id: UUID
    goods_return_id: UUID
    goods_return_line_id: UUID
    asset_id: UUID
    condition_on_return: str
    notes: str | None = None
    is_corrected: bool
    correction_reason: str | None = None
    corrected_at: datetime | None = None
    corrected_by_id: UUID | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class GoodsReturnWarehouseReceiptRead(BaseModel):
    id: UUID
    company_id: UUID
    goods_return_id: UUID
    receipt_number: str
    receipt_date: date
    received_at: datetime
    received_by_id: UUID
    warehouse_location_id: UUID | None = None
    dispatch_reference: str | None = None
    reason: str
    notes: str | None = None
    created_at: datetime
    lines: list[GoodsReturnWarehouseReceiptLineRead] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)


class WarehouseReceiptCorrectionCreate(BaseModel):
    correction_reason: str = Field(min_length=5)
    notes: str | None = None


class ReturnEligibleAssetItem(BaseModel):
    goods_receipt_reversal_asset_id: UUID
    reversal_id: UUID
    reversal_line_id: UUID
    goods_receipt_line_id: UUID
    asset_id: UUID
    asset_number: str
    serial_number: str | None = None
    is_actively_reserved: bool = False
    active_reservation_return_id: UUID | None = None
    active_reservation_return_number: str | None = None
    is_eligible: bool = True
    ineligibility_reason: str | None = None


# ---------------------------------------------------------------------------
# Asset Transfer Schemas
# ---------------------------------------------------------------------------

class AssetTransferCreate(BaseModel):
    asset_id: UUID
    transfer_type: str = Field(pattern=r'^(relocation|inter_site|department_reallocation)$')
    destination_site_id: UUID
    destination_location_id: UUID
    destination_department_id: UUID | None = None
    destination_cost_center_id: UUID | None = None
    reason: str = Field(min_length=1)


class AssetTransferUpdate(BaseModel):
    transfer_type: str | None = Field(default=None, pattern=r'^(relocation|inter_site|department_reallocation)$')
    destination_site_id: UUID | None = None
    destination_location_id: UUID | None = None
    destination_department_id: UUID | None = None
    destination_cost_center_id: UUID | None = None
    reason: str | None = Field(default=None, min_length=1)


class AssetTransferSubmit(BaseModel):
    notes: str | None = None


class AssetTransferApprove(BaseModel):
    approval_notes: str | None = None


class AssetTransferReject(BaseModel):
    rejection_reason: str = Field(min_length=1)


class AssetTransferDispatch(BaseModel):
    dispatch_notes: str | None = None
    carrier_reference: str | None = Field(default=None, max_length=120)
    gate_pass_number: str | None = Field(default=None, max_length=80)


class AssetTransferReceive(BaseModel):
    receipt_notes: str | None = None
    received_condition: str | None = Field(default=None, max_length=80)
    is_returned_to_source: bool = False


class AssetTransferCancel(BaseModel):
    cancellation_reason: str = Field(min_length=1)


class AssetTransferRead(Record):
    id: UUID
    company_id: UUID
    transfer_number: str
    transfer_type: str
    status: str
    asset_id: UUID

    source_site_id: UUID | None = None
    source_location_id: UUID | None = None
    source_department_id: UUID | None = None
    source_cost_center_id: UUID | None = None
    source_custodian_id: UUID | None = None
    source_custodian_name: str | None = None
    source_status: str

    destination_site_id: UUID
    destination_location_id: UUID
    destination_department_id: UUID | None = None
    destination_cost_center_id: UUID | None = None

    reason: str
    created_by_id: UUID
    created_at: datetime
    updated_at: datetime

    approved_by_id: UUID | None = None
    approved_at: datetime | None = None
    approval_notes: str | None = None

    dispatched_by_id: UUID | None = None
    dispatched_at: datetime | None = None
    dispatch_notes: str | None = None
    carrier_reference: str | None = None
    gate_pass_number: str | None = None

    received_by_id: UUID | None = None
    received_at: datetime | None = None
    receipt_notes: str | None = None
    received_condition: str | None = None
    is_returned_to_source: bool = False

    rejected_by_id: UUID | None = None
    rejected_at: datetime | None = None
    rejection_reason: str | None = None

    cancelled_by_id: UUID | None = None
    cancelled_at: datetime | None = None
    cancellation_reason: str | None = None

    model_config = ConfigDict(from_attributes=True)


