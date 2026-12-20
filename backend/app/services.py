import re
from decimal import Decimal
from datetime import datetime, timezone
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func, inspect as sa_inspect, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models import (
    Asset,
    AssetAssignment,
    AssetBook,
    AssetCategory,
    AssetDepartmentUsage,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    AssetHistory,
    AssetNumberRule,
    Company,
    CostCenter,
    CurrencyRegistry,
    Department,
    GoodsReceiptLine,
    GoodsReceiptReversalAsset,
    Location,
    LocalizationPack,
    MaintenanceRequest,
    PurchaseOrder,
    PurchaseOrderLine,
    ReferenceSequence,
    Site,
    VerificationDiscrepancy,
)
from app.audit import record_security_event
from app.reference_service import (
    ReferenceNumberService,
    ReservedPrefixCollisionError,
    SequenceNotFoundError,
    normalize_company_prefix_base,
)
from app.schemas import AssetCreate, AssetUpdate, CompanyCreate

INITIAL_CATEGORIES = (
    ('LAPTOP', 'Laptops'),
    ('DESKTOP', 'Desktops'),
    ('SERVER', 'Servers'),
    ('PRINTER', 'Printers'),
    ('NETWORK', 'Network equipment'),
    ('PERIPHERAL', 'Peripherals'),
)


def get_company(db: Session, company_id: UUID, *, active: bool = False) -> Company:
    company = db.get(Company, company_id)
    if company is None or (active and not company.is_active):
        raise HTTPException(status_code=404, detail='Company not found')
    return company


def get_scoped(db: Session, model, company_id: UUID, item_id: UUID, label: str):
    item = db.scalar(select(model).where(model.company_id == company_id, model.id == item_id))
    if item is None:
        raise HTTPException(status_code=404, detail=f'{label} not found in this company')
    return item


def validate_company_metadata_references(
    db: Session,
    *,
    functional_currency: str | None = None,
    local_reporting_currency: str | None = None,
    localization_pack_code: str | None = None,
) -> LocalizationPack | None:
    """Validate optional Company currency and localization pack foreign references."""
    for field_label, code in (
        ('functional_currency', functional_currency),
        ('local_reporting_currency', local_reporting_currency),
    ):
        if code is not None:
            currency = db.scalar(select(CurrencyRegistry).where(CurrencyRegistry.code == code))
            if currency is None or not currency.is_active:
                raise HTTPException(
                    status_code=422,
                    detail=f'Invalid or inactive {field_label}: {code}',
                )

    pack: LocalizationPack | None = None
    if localization_pack_code is not None:
        pack = db.scalar(select(LocalizationPack).where(LocalizationPack.code == localization_pack_code))
        if pack is None or not pack.is_active:
            raise HTTPException(
                status_code=422,
                detail=f'Invalid or inactive localization_pack_code: {localization_pack_code}',
            )
    return pack


def create_company(db: Session, payload: CompanyCreate) -> Company:
    # 1. Allocate platform-wide system-generated company reference number (CMP-0001, etc.)
    company_ref = ReferenceNumberService.allocate_company_reference(db)

    # 2. Derive prefix_base strictly from company.code.
    # Standard convention: {COMPANY_CODE}-{ENTITY_IDENTIFIER}-{SEQUENCE} (e.g. MO-AST-000001, MO-PO-2026-27-00001).
    # Legacy payload.number_prefix is accepted as a deprecated schema field for backward compatibility,
    # but is NEVER allowed to override company.code. Company Name is never used as a numbering prefix.
    try:
        clean_prefix_base = normalize_company_prefix_base(payload.code.strip(), company_code=payload.code.strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    pack = validate_company_metadata_references(
        db,
        functional_currency=payload.functional_currency,
        local_reporting_currency=payload.local_reporting_currency,
        localization_pack_code=payload.localization_pack_code,
    )

    # Apply pack defaults ONLY when an explicit localization_pack_code is selected;
    # never fabricate India-only defaults when no localization pack is requested.
    country_code = payload.country_code
    functional_currency = payload.functional_currency
    primary_framework = payload.primary_accounting_framework
    fy_start_month = 4
    proration_mode = 'full_month'
    if pack is not None:
        if country_code is None and pack.country_code is not None:
            country_code = pack.country_code
        if functional_currency is None:
            functional_currency = pack.default_currency
        if primary_framework is None:
            primary_framework = pack.default_accounting_framework
        fy_start_month = pack.default_fy_start_month
        proration_mode = pack.default_proration_mode

    company = Company(
        reference_number=company_ref,
        code=payload.code.strip(),
        name=payload.name.strip(),
        is_active=payload.is_active,
        fiscal_year_start_month=fy_start_month,
        depreciation_proration_mode=proration_mode,
        country_code=country_code,
        tax_jurisdiction=payload.tax_jurisdiction.strip() if payload.tax_jurisdiction else None,
        functional_currency=functional_currency,
        local_reporting_currency=payload.local_reporting_currency,
        primary_accounting_framework=primary_framework,
        timezone=payload.timezone,
        localization_pack_code=payload.localization_pack_code,
        organization_group_id=payload.organization_group_id,
    )
    db.add(company)
    db.flush()

    try:
        ReferenceNumberService.provision_company_sequences(
            db,
            company.id,
            prefix_base=clean_prefix_base,
            asset_separator=payload.number_separator,
            asset_padding=payload.number_padding,
        )
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail=f"Company provisioning failed during reference sequence initialization: {exc}",
        ) from exc

    db.add(
        AssetNumberRule(
            company_id=company.id,
            prefix=clean_prefix_base,
            separator=payload.number_separator,
            padding=payload.number_padding,
            next_value=1,
        )
    )
    for code, name in INITIAL_CATEGORIES:
        db.add(AssetCategory(company_id=company.id, code=code, name=name, is_active=True))

    # Provision exactly one primary statutory AssetBook per company (Stage 1 CP2).
    # Currency and framework derive from explicit Company/LocalizationPack metadata;
    # fallback to INR/INDIAN_AS only when legacy minimal payloads omit both.
    primary_book_currency = company.functional_currency or 'INR'
    primary_book_framework = company.primary_accounting_framework or 'INDIAN_AS'
    db.add(
        AssetBook(
            company_id=company.id,
            book_code='statutory',
            name='Primary Statutory Book',
            book_type='statutory',
            accounting_framework=primary_book_framework,
            currency=primary_book_currency,
            fiscal_year_start_month=company.fiscal_year_start_month,
            proration_mode=company.depreciation_proration_mode,
            localization_pack_code=company.localization_pack_code,
            is_primary=True,
            status='active',
            effective_from=datetime.now(timezone.utc).date(),
        )
    )

    record_security_event(
        db,
        action='created',
        entity_type='Company',
        entity_id=str(company.id),
        company_id=company.id,
        changes={
            'before': {},
            'after': {
                'reference_number': company.reference_number,
                'code': company.code,
                'name': company.name,
                'is_active': company.is_active,
                'fiscal_year_start_month': company.fiscal_year_start_month,
                'depreciation_proration_mode': company.depreciation_proration_mode,
                'country_code': company.country_code,
                'tax_jurisdiction': company.tax_jurisdiction,
                'functional_currency': company.functional_currency,
                'local_reporting_currency': company.local_reporting_currency,
                'primary_accounting_framework': company.primary_accounting_framework,
                'timezone': company.timezone,
                'localization_pack_code': company.localization_pack_code,
                'organization_group_id': str(company.organization_group_id) if company.organization_group_id else None,
            },
        },
    )

    db.commit()
    db.refresh(company)
    return company


def validate_site_location(db: Session, company_id: UUID, site_id: UUID | None, location_id: UUID | None) -> None:
    if site_id is not None:
        site = get_scoped(db, Site, company_id, site_id, 'Site')
        if not site.is_active:
            raise HTTPException(status_code=422, detail='Site is inactive')
    if location_id is not None:
        location = get_scoped(db, Location, company_id, location_id, 'Location')
        if not location.is_active:
            raise HTTPException(status_code=422, detail='Location is inactive')
        if site_id is None or location.site_id != site_id:
            raise HTTPException(status_code=422, detail='Location must belong to the selected site')


def validate_asset_relations(db: Session, company_id: UUID, category_id: UUID, site_id: UUID | None,
                             location_id: UUID | None, department_id: UUID | None, cost_center_id: UUID | None) -> None:
    category = get_scoped(db, AssetCategory, company_id, category_id, 'Asset category')
    if not category.is_active:
        raise HTTPException(status_code=422, detail='Asset category is inactive')
    validate_site_location(db, company_id, site_id, location_id)
    if department_id is not None:
        department = get_scoped(db, Department, company_id, department_id, 'Department')
        if not department.is_active:
            raise HTTPException(status_code=422, detail='Department is inactive')
    if cost_center_id is not None:
        center = get_scoped(db, CostCenter, company_id, cost_center_id, 'Cost centre')
        if not center.is_active:
            raise HTTPException(status_code=422, detail='Cost centre is inactive')


def next_asset_lifecycle_seq(db: Session, asset: Asset) -> int:
    """Atomically increment and return the per-asset monotonic lifecycle sequence.

    Guarantees:
    - Flushes pending (newly added) Asset rows before executing UPDATE ... RETURNING.
    - Atomically increments `assets.lifecycle_seq` in the database (PostgreSQL 16 & SQLite 3.35+).
    - Synchronizes the in-memory ORM instance via `set_committed_value` without marking
      `lifecycle_seq` dirty (preventing redundant UPDATEs or spurious AuditEvents).
    - Note (V2-03): If called inside a `begin_nested()` savepoint that later rolls back while
      the outer session continues, the caller should call `db.expire(asset, ['lifecycle_seq'])`
      to re-sync Python memory with the rolled-back database value.
    """
    state = sa_inspect(asset)
    if state.pending:
        db.flush([asset])
    if asset.id is None or asset.company_id is None:
        raise RuntimeError('Asset must have persisted company_id and id before allocating lifecycle_seq')

    new_seq = db.scalar(
        update(Asset)
        .where(Asset.company_id == asset.company_id, Asset.id == asset.id)
        .values(lifecycle_seq=Asset.lifecycle_seq + 1)
        .returning(Asset.lifecycle_seq)
    )
    if new_seq is None:
        raise RuntimeError(
            f'Failed to allocate lifecycle_seq: Asset ({asset.company_id}, {asset.id}) not found'
        )

    seq_int = int(new_seq)
    set_committed_value(asset, 'lifecycle_seq', seq_int)
    return seq_int


def record_history(db: Session, asset: Asset, event_type: str, field_name: str | None = None,
                   old_value: str | None = None, new_value: str | None = None) -> int:
    seq = next_asset_lifecycle_seq(db, asset)
    db.add(
        AssetHistory(
            company_id=asset.company_id,
            asset_id=asset.id,
            event_type=event_type,
            field_name=field_name,
            old_value=old_value,
            new_value=new_value,
            occurred_at=datetime.now(timezone.utc),
            lifecycle_seq=seq,
        )
    )
    return seq


def next_asset_number(db: Session, company_id: UUID, category_id: UUID | None = None) -> str:
    """
    Centralized asset number allocator helper.
    Delegates directly to ReferenceNumberService as the sole allocator.
    Category-specific legacy rules no longer override the central sequence.
    Allocation occurs within caller's active database transaction without internal commits.
    """
    return ReferenceNumberService.allocate(
        db,
        company_id,
        "asset",
        is_permanent=True,
    )


def create_asset(
    db: Session,
    company_id: UUID,
    payload: AssetCreate,
    *,
    commit: bool = True,
    goods_receipt_line_id: UUID | None = None,
) -> Asset:
    company = get_company(db, company_id, active=True)
    validate_asset_relations(
        db, company_id, payload.category_id, payload.site_id, payload.location_id,
        payload.responsible_department_id, payload.cost_center_id,
    )
    if payload.asset_number and payload.asset_number.strip():
        number = payload.asset_number.strip()
        try:
            ReferenceNumberService.validate_manual_identifier(
                db, company_id, "asset", number
            )
        except SequenceNotFoundError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Company {company_id} has not been provisioned with asset numbering rules.",
            ) from exc
        except ReservedPrefixCollisionError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc

        # 2. Duplicate check within company:
        dup = db.scalar(
            select(Asset.id).where(
                Asset.company_id == company_id,
                Asset.asset_number == number,
            )
        )
        if dup is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Asset number '{number}' already exists in this company",
            )
    else:
        number = ReferenceNumberService.allocate(
            db,
            company_id,
            "asset",
            is_permanent=True,
        )

    asset = Asset(
        company_id=company.id,
        asset_number=number,
        goods_receipt_line_id=goods_receipt_line_id,
        **payload.model_dump(exclude={'asset_number'}),
    )
    db.add(asset)
    db.flush()
    record_history(db, asset, 'created')
    if commit:
        db.commit()
        db.refresh(asset)
    return asset


def update_asset(db: Session, company_id: UUID, asset_id: UUID, payload: AssetUpdate) -> Asset:
    asset = db.scalar(
        select(Asset)
        .where(Asset.company_id == company_id, Asset.id == asset_id)
        .with_for_update(key_share=True)
    )
    if asset is None:
        raise HTTPException(status_code=404, detail='Asset not found')
    updates = payload.model_dump(exclude_unset=True)
    target = {**{key: getattr(asset, key) for key in ('category_id', 'site_id', 'location_id', 'responsible_department_id', 'cost_center_id')},
              **{key: updates[key] for key in updates if key in {'category_id', 'site_id', 'location_id', 'responsible_department_id', 'cost_center_id'}}}
    validate_asset_relations(
        db, company_id, target['category_id'], target['site_id'], target['location_id'],
        target['responsible_department_id'], target['cost_center_id'],
    )
    if target['location_id'] is not None and target['site_id'] is None:
        raise HTTPException(status_code=422, detail='A site is required when assigning a physical location')
    warranty_start = updates.get('warranty_start', asset.warranty_start)
    warranty_end = updates.get('warranty_end', asset.warranty_end)
    if warranty_start is not None and warranty_end is not None and warranty_end < warranty_start:
        raise HTTPException(status_code=422, detail='Warranty end must be on or after warranty start')

    for field, new_value in updates.items():
        old_value = getattr(asset, field)
        if old_value != new_value:
            record_history(
                db, asset, 'updated', field,
                str(old_value) if old_value is not None else None,
                str(new_value) if new_value is not None else None,
            )
            setattr(asset, field, new_value)
    db.commit()
    db.refresh(asset)
    return asset


def ensure_unique_asset_number(db: Session, company_id: UUID, asset_number: str, exclude_id: UUID | None = None) -> None:
    query = select(Asset.id).where(Asset.company_id == company_id, Asset.asset_number == asset_number)
    if exclude_id is not None:
        query = query.where(Asset.id != exclude_id)
    if db.scalar(query) is not None:
        raise HTTPException(status_code=409, detail='Asset number is already in use by this company')


def get_page(db: Session, query, page: int, page_size: int):
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    items = db.scalars(query.offset((page - 1) * page_size).limit(page_size)).all()
    return {'items': items, 'total': total, 'page': page, 'page_size': page_size}


def calculate_purchase_order_status(db: Session, order: PurchaseOrder) -> str:
    """
    Authoritative line-level status determination for a Purchase Order.

    Status determination rules:
    1. OPEN:
       - No active PO line has any received quantity (or PO has no active lines).
    2. PARTIALLY_RECEIVED:
       - At least one active PO line has received quantity (> 0), AND
       - At least one active PO line still has outstanding quantity (received < ordered).
    3. RECEIVED:
       - Every active PO line has been fully received (received >= ordered, for all lines, with line count > 0).
       - Over-receipt on one line must NEVER compensate for under-receipt on another line.

    Received quantity aggregation is calculated directly from actual GoodsReceiptLine records.
    """
    if order.status == 'cancelled':
        return 'cancelled'
    db.flush()
    stmt = (
        select(
            PurchaseOrderLine.id,
            PurchaseOrderLine.quantity_ordered,
            func.coalesce(
                func.sum(
                    GoodsReceiptLine.quantity_received
                    - GoodsReceiptLine.quantity_rejected
                    - GoodsReceiptLine.quantity_reversed
                ),
                0,
            ).label('received_qty'),
        )
        .outerjoin(
            GoodsReceiptLine,
            (GoodsReceiptLine.purchase_order_line_id == PurchaseOrderLine.id)
            & (GoodsReceiptLine.company_id == PurchaseOrderLine.company_id),
        )
        .where(
            PurchaseOrderLine.company_id == order.company_id,
            PurchaseOrderLine.purchase_order_id == order.id,
        )
        .group_by(PurchaseOrderLine.id, PurchaseOrderLine.quantity_ordered)
    )
    results = db.execute(stmt).all()

    if not results:
        return 'open'

    has_any_received = False
    all_fully_received = True

    for _, qty_ordered, qty_received in results:
        if qty_received > 0:
            has_any_received = True
        if qty_received < qty_ordered:
            all_fully_received = False

    if all_fully_received:
        return 'received'
    elif has_any_received:
        return 'partially_received'
    else:
        return 'open'


def recalculate_purchase_order_status(db: Session, order: PurchaseOrder) -> str:
    """
    Recalculates and updates order.status using authoritative line-level status rules.
    Returns the updated status string.
    """
    if order.status == 'cancelled':
        return 'cancelled'
    new_status = calculate_purchase_order_status(db, order)
    order.status = new_status
    return new_status



def check_asset_reversal_eligibility(db: Session, asset: Asset) -> list[str]:
    """
    Evaluates an asset against the authoritative six-gate eligibility baseline
    for Goods Receipt Note reversal.
    Returns a list of blocking violation descriptions (empty if fully eligible).

    Gates evaluated:
    1. Status: asset.status == 'in_stock'
    2. Custody: No active assignment in AssetAssignment (status == 'active' and ended_at IS NULL)
    3. Maintenance: No open or in-progress MaintenanceRequest (status IN ('open', 'in_progress'))
    4. Financial: No posted AssetDepreciationEntry records and no non-zero accumulated depreciation
    5. Disposal: No AssetDisposal record
    6. Verification: No open VerificationDiscrepancy (status == 'open')
    + Integrity: Asset must not have already been reversed in GoodsReceiptReversalAsset
    """
    violations: list[str] = []

    # Integrity check: Asset must not already be reversed
    already_reversed = db.scalar(
        select(GoodsReceiptReversalAsset.id).where(
            GoodsReceiptReversalAsset.company_id == asset.company_id,
            GoodsReceiptReversalAsset.asset_id == asset.id,
        )
    )
    if already_reversed is not None:
        violations.append(f"Asset '{asset.asset_number}' has already been reversed")

    # Gate 1: Asset status is 'in_stock'
    if asset.status != 'in_stock':
        violations.append(f"Asset status is '{asset.status}' (must be 'in_stock')")

    # Gate 2: No active asset assignment
    active_assignment = db.scalar(
        select(AssetAssignment.id).where(
            AssetAssignment.company_id == asset.company_id,
            AssetAssignment.asset_id == asset.id,
            AssetAssignment.status == 'active',
            AssetAssignment.ended_at.is_(None),
        )
    )
    if active_assignment is not None:
        violations.append("Asset has an active assignment record in asset_assignments")

    # Gate 3: No open or in-progress maintenance request
    active_maintenance = db.scalar(
        select(MaintenanceRequest.id).where(
            MaintenanceRequest.company_id == asset.company_id,
            MaintenanceRequest.asset_id == asset.id,
            MaintenanceRequest.status.in_(['open', 'in_progress']),
        )
    )
    if active_maintenance is not None:
        violations.append("Asset has an open or in-progress maintenance request")

    # Gate 4: No posted depreciation entries and no accumulated depreciation
    # Note: All records in AssetDepreciationEntry are posted entries (positive or zero amounts).
    depreciation_count = db.scalar(
        select(func.count(AssetDepreciationEntry.id)).where(
            AssetDepreciationEntry.company_id == asset.company_id,
            AssetDepreciationEntry.asset_id == asset.id,
        )
    ) or 0
    if depreciation_count > 0:
        violations.append(f"Asset has {depreciation_count} posted depreciation entries")

    financials = db.scalars(
        select(AssetFinancial).where(
            AssetFinancial.company_id == asset.company_id,
            AssetFinancial.asset_id == asset.id,
        )
    ).all()
    for financial in financials:
        if financial.accumulated_depreciation > Decimal('0.00'):
            violations.append(
                f"Asset has accumulated depreciation of {financial.accumulated_depreciation} in book {financial.book_id}"
            )
        elif financial.financial_status == 'fully_depreciated':
            violations.append(f"Asset financial status is fully_depreciated in book {financial.book_id}")

    # Gate 5: No disposal history
    disposal = db.scalar(
        select(AssetDisposal.id).where(
            AssetDisposal.company_id == asset.company_id,
            AssetDisposal.asset_id == asset.id,
        )
    )
    if disposal is not None:
        violations.append("Asset has an existing disposal record in asset_disposals")

    # Gate 6: No open verification discrepancy
    open_discrepancy = db.scalar(
        select(VerificationDiscrepancy.id).where(
            VerificationDiscrepancy.company_id == asset.company_id,
            VerificationDiscrepancy.asset_id == asset.id,
            VerificationDiscrepancy.status == 'open',
        )
    )
    if open_discrepancy is not None:
        violations.append("Asset has an unresolved physical verification discrepancy (status is open)")

    return violations
