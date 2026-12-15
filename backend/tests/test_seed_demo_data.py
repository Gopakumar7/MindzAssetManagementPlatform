from decimal import Decimal
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.cli.seed_demo_data import SeederOptions, seed_demo_data
from app.reference_service import ReferenceNumberService
from app.models import (
    Asset,
    AssetAlert,
    AssetAssignment,
    AssetCategory,
    AssetDepreciationEntry,
    AssetDisposal,
    AssetFinancial,
    AssetServiceContract,
    Company,
    CompanyMembership,
    CostCenter,
    Department,
    GoodsReceipt,
    GoodsReceiptLine,
    Location,
    MaintenanceRequest,
    Notification,
    PurchaseOrder,
    PurchaseOrderLine,
    ReferenceSequence,
    Role,
    ScheduledJobExecution,
    Site,
    Supplier,
    User,
    VerificationCampaign,
    VerificationDiscrepancy,
    VerificationExpectedAsset,
    VerificationObservation,
)
from app.api.v1.routes.reports import get_dashboard, get_financial_dashboard_metrics
from app.security import CurrentActor


def _setup_target_company(db_session, code: str = 'TEST-SEED-CO') -> Company:
    # Ensure system company sequence reflects the existing production references (CMP-0001, CMP-0002)
    seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id.is_(None),
            ReferenceSequence.entity_type == 'company',
        )
    )
    if not seq:
        ReferenceNumberService.ensure_sequence_exists(db_session, None, 'company', 'PERMANENT', is_permanent=True)
        seq = db_session.scalar(
            select(ReferenceSequence).where(
                ReferenceSequence.company_id.is_(None),
                ReferenceSequence.entity_type == 'company',
            )
        )
    if seq and seq.current_value < 2:
        seq.current_value = 2
        db_session.flush()

    company = Company(
        reference_number=ReferenceNumberService.allocate_company_reference(db_session),
        code=code,
        name=f'Test Company {code}',
        is_active=True,
    )
    db_session.add(company)
    db_session.commit()
    db_session.refresh(company)
    return company


def test_seed_demo_data_initial_population(db_session):
    """Verifies that all entity types are populated with valid relationships on initial run."""
    company = _setup_target_company(db_session, 'SEED-INIT-1')
    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)

    summary = seed_demo_data(db_session, options)

    assert summary.company_id == company.id
    assert summary.company_code == 'SEED-INIT-1'
    assert summary.total_created > 0
    assert summary.total_already_present == 0

    # 1. Master data assertions
    depts = db_session.scalars(select(Department).where(Department.company_id == company.id)).all()
    assert len(depts) == 5
    dept_codes = {d.code for d in depts}
    assert {'DEMO-IT', 'DEMO-ENG', 'DEMO-OPS', 'DEMO-FIN', 'DEMO-SALES'}.issubset(dept_codes)

    sites = db_session.scalars(select(Site).where(Site.company_id == company.id)).all()
    assert len(sites) == 3

    locations = db_session.scalars(select(Location).where(Location.company_id == company.id)).all()
    assert len(locations) == 6
    # Location FKs to sites
    for loc in locations:
        assert loc.site_id in {s.id for s in sites}

    cost_centers = db_session.scalars(select(CostCenter).where(CostCenter.company_id == company.id)).all()
    assert len(cost_centers) == 4

    categories = db_session.scalars(select(AssetCategory).where(AssetCategory.company_id == company.id)).all()
    assert len(categories) >= 6

    # 2. Suppliers and Procurement assertions
    suppliers = db_session.scalars(select(Supplier).where(Supplier.company_id == company.id)).all()
    assert len(suppliers) == 4

    orders = db_session.scalars(select(PurchaseOrder).where(PurchaseOrder.company_id == company.id)).all()
    assert len(orders) == 3
    order_statuses = {o.status for o in orders}
    assert order_statuses == {'received', 'partially_received', 'open'}
    for o in orders:
        assert o.order_number.startswith(f"{company.code}-PO-")

    receipts = db_session.scalars(select(GoodsReceipt).where(GoodsReceipt.company_id == company.id)).all()
    assert len(receipts) == 2
    for r in receipts:
        assert r.receipt_number.startswith(f"{company.code}-GRN-")

    # 3. Asset register assertions
    assets = db_session.scalars(select(Asset).where(Asset.company_id == company.id)).all()
    assert len(assets) >= 15
    statuses = {a.status for a in assets}
    assert {'in_stock', 'assigned', 'maintenance', 'disposed'}.issubset(statuses)

    # Assets linked to goods receipt lines
    linked_grn_assets = [a for a in assets if a.goods_receipt_line_id is not None]
    assert len(linked_grn_assets) >= 7

    # 4. Assignments assertions
    assignments = db_session.scalars(select(AssetAssignment).where(AssetAssignment.company_id == company.id)).all()
    assert len(assignments) >= 5
    asg_statuses = {asg.status for asg in assignments}
    assert {'active', 'returned'}.issubset(asg_statuses)

    # 5. Service contracts assertions
    contracts = db_session.scalars(select(AssetServiceContract).where(AssetServiceContract.company_id == company.id)).all()
    assert len(contracts) == 5
    types = {c.contract_type for c in contracts}
    assert {'warranty', 'amc'}.issubset(types)

    # 6. Maintenance requests assertions
    maint_reqs = db_session.scalars(select(MaintenanceRequest).where(MaintenanceRequest.company_id == company.id)).all()
    assert len(maint_reqs) == 4
    priorities = {m.priority for m in maint_reqs}
    assert {'urgent', 'high', 'normal', 'low'}.issubset(priorities)

    # 7. Financial lifecycle assertions
    financials = db_session.scalars(select(AssetFinancial).where(AssetFinancial.company_id == company.id)).all()
    assert len(financials) == len(assets)
    deprec_entries = db_session.scalars(select(AssetDepreciationEntry).where(AssetDepreciationEntry.company_id == company.id)).all()
    assert len(deprec_entries) >= 6

    disposals = db_session.scalars(select(AssetDisposal).where(AssetDisposal.company_id == company.id)).all()
    assert len(disposals) == 1
    assert disposals[0].gain_loss == Decimal('50.00')

    # 8. Verification assertions
    campaigns = db_session.scalars(select(VerificationCampaign).where(VerificationCampaign.company_id == company.id)).all()
    assert len(campaigns) == 1
    assert campaigns[0].campaign_reference.startswith(f"{company.code}-VC-")
    expected = db_session.scalars(select(VerificationExpectedAsset).where(VerificationExpectedAsset.company_id == company.id)).all()
    assert len(expected) >= 10
    observations = db_session.scalars(select(VerificationObservation).where(VerificationObservation.company_id == company.id)).all()
    assert len(observations) == 3
    discrepancies = db_session.scalars(select(VerificationDiscrepancy).where(VerificationDiscrepancy.company_id == company.id)).all()
    assert len(discrepancies) == 2

    # 9. Alerts and notifications assertions
    alerts = db_session.scalars(select(AssetAlert).where(AssetAlert.company_id == company.id)).all()
    assert len(alerts) >= 5
    alert_types = {al.alert_type for al in alerts}
    assert 'warranty_expiry' in alert_types
    assert 'maintenance_overdue' in alert_types

    notifications = db_session.scalars(select(Notification).where(Notification.company_id == company.id)).all()
    assert len(notifications) >= 1

    jobs = db_session.scalars(select(ScheduledJobExecution).where(ScheduledJobExecution.status == 'completed')).all()
    assert len(jobs) >= 1


def test_seed_demo_data_idempotency_no_duplicates(db_session):
    """Running seeder a second time on the same company must produce 0 new records and 0 duplicates."""
    company = _setup_target_company(db_session, 'SEED-IDEMP-1')
    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)

    # First execution
    summary1 = seed_demo_data(db_session, options)
    created_run1 = summary1.total_created
    assert created_run1 > 0

    # Snapshot entity counts after Run 1
    counts_run1 = {
        'departments': db_session.scalar(select(func.count(Department.id)).where(Department.company_id == company.id)),
        'sites': db_session.scalar(select(func.count(Site.id)).where(Site.company_id == company.id)),
        'locations': db_session.scalar(select(func.count(Location.id)).where(Location.company_id == company.id)),
        'cost_centers': db_session.scalar(select(func.count(CostCenter.id)).where(CostCenter.company_id == company.id)),
        'suppliers': db_session.scalar(select(func.count(Supplier.id)).where(Supplier.company_id == company.id)),
        'purchase_orders': db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == company.id)),
        'goods_receipts': db_session.scalar(select(func.count(GoodsReceipt.id)).where(GoodsReceipt.company_id == company.id)),
        'assets': db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == company.id)),
        'assignments': db_session.scalar(select(func.count(AssetAssignment.id)).where(AssetAssignment.company_id == company.id)),
        'contracts': db_session.scalar(select(func.count(AssetServiceContract.id)).where(AssetServiceContract.company_id == company.id)),
        'maintenance_requests': db_session.scalar(select(func.count(MaintenanceRequest.id)).where(MaintenanceRequest.company_id == company.id)),
        'financials': db_session.scalar(select(func.count(AssetFinancial.id)).where(AssetFinancial.company_id == company.id)),
        'depreciation_entries': db_session.scalar(select(func.count(AssetDepreciationEntry.id)).where(AssetDepreciationEntry.company_id == company.id)),
        'disposals': db_session.scalar(select(func.count(AssetDisposal.id)).where(AssetDisposal.company_id == company.id)),
        'campaigns': db_session.scalar(select(func.count(VerificationCampaign.id)).where(VerificationCampaign.company_id == company.id)),
    }

    # Second execution on identical company
    summary2 = seed_demo_data(db_session, options)

    # Zero new master records created on second pass
    assert summary2.counts['Department'].created == 0
    assert summary2.counts['Site'].created == 0
    assert summary2.counts['Location'].created == 0
    assert summary2.counts['Cost Center'].created == 0
    assert summary2.counts['Supplier'].created == 0
    assert summary2.counts['Purchase Order'].created == 0
    assert summary2.counts['Goods Receipt'].created == 0
    assert summary2.counts['Asset'].created == 0
    assert summary2.counts['Asset Assignment'].created == 0
    assert summary2.counts['Service Contract'].created == 0
    assert summary2.counts['Maintenance Request'].created == 0
    assert summary2.counts['Financial Profile'].created == 0
    assert summary2.counts['Depreciation Entry'].created == 0
    assert summary2.counts['Asset Disposal'].created == 0
    assert summary2.counts['Verification Campaign'].created == 0

    # Snapshot entity counts after Run 2
    counts_run2 = {
        'departments': db_session.scalar(select(func.count(Department.id)).where(Department.company_id == company.id)),
        'sites': db_session.scalar(select(func.count(Site.id)).where(Site.company_id == company.id)),
        'locations': db_session.scalar(select(func.count(Location.id)).where(Location.company_id == company.id)),
        'cost_centers': db_session.scalar(select(func.count(CostCenter.id)).where(CostCenter.company_id == company.id)),
        'suppliers': db_session.scalar(select(func.count(Supplier.id)).where(Supplier.company_id == company.id)),
        'purchase_orders': db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == company.id)),
        'goods_receipts': db_session.scalar(select(func.count(GoodsReceipt.id)).where(GoodsReceipt.company_id == company.id)),
        'assets': db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == company.id)),
        'assignments': db_session.scalar(select(func.count(AssetAssignment.id)).where(AssetAssignment.company_id == company.id)),
        'contracts': db_session.scalar(select(func.count(AssetServiceContract.id)).where(AssetServiceContract.company_id == company.id)),
        'maintenance_requests': db_session.scalar(select(func.count(MaintenanceRequest.id)).where(MaintenanceRequest.company_id == company.id)),
        'financials': db_session.scalar(select(func.count(AssetFinancial.id)).where(AssetFinancial.company_id == company.id)),
        'depreciation_entries': db_session.scalar(select(func.count(AssetDepreciationEntry.id)).where(AssetDepreciationEntry.company_id == company.id)),
        'disposals': db_session.scalar(select(func.count(AssetDisposal.id)).where(AssetDisposal.company_id == company.id)),
        'campaigns': db_session.scalar(select(func.count(VerificationCampaign.id)).where(VerificationCampaign.company_id == company.id)),
    }

    # All counts must be perfectly identical
    assert counts_run1 == counts_run2


def test_seed_demo_data_preserves_preexisting_data(db_session):
    """Verifies that pre-existing custom user records are never deleted or corrupted."""
    company = _setup_target_company(db_session, 'SEED-PRESERVE-1')

    # Create pre-existing custom department and category
    custom_dept = Department(company_id=company.id, code='CUSTOM-DEPT-99', name='Pre-existing Custom Dept', is_active=True)
    custom_cat = AssetCategory(company_id=company.id, code='CUSTOM-CAT-99', name='Pre-existing Custom Cat', is_active=True)
    db_session.add_all([custom_dept, custom_cat])
    db_session.commit()

    # Create custom pre-existing asset
    custom_asset = Asset(
        company_id=company.id,
        category_id=custom_cat.id,
        asset_number='CUSTOM-AST-9999',
        serial_number='CUSTOM-SN-9999',
        model='Legacy Bespoke Mainframe',
        status='in_stock',
        responsible_department_id=custom_dept.id,
    )
    db_session.add(custom_asset)
    db_session.commit()

    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)
    summary = seed_demo_data(db_session, options)

    assert summary.total_created > 0

    # Assert pre-existing asset still exists untouched
    preserved_asset = db_session.scalar(
        select(Asset).where(Asset.company_id == company.id, Asset.serial_number == 'CUSTOM-SN-9999')
    )
    assert preserved_asset is not None
    assert preserved_asset.asset_number == 'CUSTOM-AST-9999'
    assert preserved_asset.model == 'Legacy Bespoke Mainframe'
    assert preserved_asset.responsible_department_id == custom_dept.id

    # Assert pre-existing dept and cat still exist untouched
    preserved_dept = db_session.scalar(
        select(Department).where(Department.company_id == company.id, Department.code == 'CUSTOM-DEPT-99')
    )
    assert preserved_dept is not None
    assert preserved_dept.name == 'Pre-existing Custom Dept'


def test_seed_demo_data_dry_run_mode(db_session):
    """Dry run mode must compute and report summary counts without committing changes to the database."""
    company = _setup_target_company(db_session, 'SEED-DRYRUN-1')
    options = SeederOptions(company_id=company.id, dry_run=True, auto_confirm=True)

    summary = seed_demo_data(db_session, options)

    assert summary.dry_run is True
    assert summary.total_created > 0

    # Verify zero records were committed to the database
    dept_count = db_session.scalar(select(func.count(Department.id)).where(Department.company_id == company.id))
    assert dept_count == 0

    asset_count = db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == company.id))
    assert asset_count == 0

    po_count = db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == company.id))
    assert po_count == 0


def test_seed_demo_data_company_isolation(db_session):
    """Seeding Company A must never insert records or alter state in Company B."""
    comp_a = _setup_target_company(db_session, 'SEED-ISO-A')
    comp_b = _setup_target_company(db_session, 'SEED-ISO-B')

    options_a = SeederOptions(company_id=comp_a.id, dry_run=False, auto_confirm=True)
    summary_a = seed_demo_data(db_session, options_a)

    assert summary_a.total_created > 0

    # Verify Company B has exactly zero assets, departments, suppliers, or POs
    assert db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == comp_b.id)) == 0
    assert db_session.scalar(select(func.count(Department.id)).where(Department.company_id == comp_b.id)) == 0
    assert db_session.scalar(select(func.count(Supplier.id)).where(Supplier.company_id == comp_b.id)) == 0
    assert db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == comp_b.id)) == 0
    assert db_session.scalar(select(func.count(AssetAlert.id)).where(AssetAlert.company_id == comp_b.id)) == 0


def test_seed_demo_data_missing_company_behavior(db_session):
    """Requesting an unknown company code without --create-company must raise an error and abort safely."""
    options = SeederOptions(
        company_code='NON-EXISTENT-CO-999',
        create_company=False,
        dry_run=False,
        auto_confirm=True,
    )
    with pytest.raises(ValueError, match="does not exist"):
        seed_demo_data(db_session, options)


def test_seed_demo_data_create_company_flag(db_session):
    """Specifying a new company code with --create-company provisions it and populates data."""
    options = SeederOptions(
        company_code='PROV-DEMO-CO',
        create_company=True,
        dry_run=False,
        auto_confirm=True,
    )
    summary = seed_demo_data(db_session, options)

    assert summary.company_code == 'PROV-DEMO-CO'
    assert summary.is_new_company is True
    assert summary.total_created > 0

    # Company was persisted
    persisted = db_session.scalar(select(Company).where(Company.code == 'PROV-DEMO-CO'))
    assert persisted is not None
    assert persisted.is_active is True


def test_seed_demo_data_reference_service_and_sequences(db_session):
    """Verifies that references are allocated via ReferenceNumberService and sequence counters are consistent."""
    company = _setup_target_company(db_session, 'SEED-SEQ-1')
    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)

    summary = seed_demo_data(db_session, options)
    assert summary.total_created > 0

    # 1. PO Sequence & references check
    po_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == company.id,
            ReferenceSequence.entity_type == 'purchase_order',
        )
    )
    assert po_seq is not None
    assert po_seq.current_value == 3
    orders = db_session.scalars(select(PurchaseOrder).where(PurchaseOrder.company_id == company.id)).all()
    assert len(orders) == 3
    for o in orders:
        assert o.order_number.startswith(f"{company.code}-PO-")

    # 2. Goods Receipt Sequence & references check
    grn_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == company.id,
            ReferenceSequence.entity_type == 'goods_receipt',
        )
    )
    assert grn_seq is not None
    assert grn_seq.current_value == 2
    receipts = db_session.scalars(select(GoodsReceipt).where(GoodsReceipt.company_id == company.id)).all()
    assert len(receipts) == 2
    for r in receipts:
        assert r.receipt_number.startswith(f"{company.code}-GRN-")

    # 3. Verification Campaign Sequence & references check
    vc_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == company.id,
            ReferenceSequence.entity_type == 'verification_campaign',
        )
    )
    assert vc_seq is not None
    assert vc_seq.current_value == 1
    camps = db_session.scalars(select(VerificationCampaign).where(VerificationCampaign.company_id == company.id)).all()
    assert len(camps) == 1
    assert camps[0].campaign_reference.startswith(f"{company.code}-VC-")

    # 4. Asset Sequence check
    ast_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == company.id,
            ReferenceSequence.entity_type == 'asset',
            ReferenceSequence.fiscal_year == 'PERMANENT',
        )
    )
    assert ast_seq is not None
    assets = db_session.scalars(select(Asset).where(Asset.company_id == company.id)).all()
    assert ast_seq.current_value == len(assets)

    # 5. Repeat run must not alter sequence counters
    seed_demo_data(db_session, options)

    db_session.refresh(po_seq)
    db_session.refresh(grn_seq)
    db_session.refresh(vc_seq)
    db_session.refresh(ast_seq)
    assert po_seq.current_value == 3
    assert grn_seq.current_value == 2
    assert vc_seq.current_value == 1
    assert ast_seq.current_value == len(assets)


def test_seed_demo_data_protected_company_guard(db_session):
    """Verifies that protected production companies (MO, MADHURADHIPATE_ORGANICS, CMP-0001, CMP-0002)
    are strictly protected regardless of which identifier (code, reference, UUID, name) is used.
    """
    # Pre-seed actual production-like company records into disposable test database
    cmp1_id = UUID('fc57f7ce-8b89-4247-ab0a-27a10eab5c48')
    cmp1 = Company(
        id=cmp1_id,
        reference_number='CMP-0001',
        code='MADHURADHIPATE_ORGANICS',
        name='Madhuradhipate Organics LLP',
        is_active=False,
    )
    cmp2_id = UUID('243d42f3-de29-465b-8b1d-20e294cb0c71')
    cmp2 = Company(
        id=cmp2_id,
        reference_number='CMP-0002',
        code='MO',
        name='Madhuradhipate Organics',
        is_active=True,
    )
    db_session.add_all([cmp1, cmp2])
    db_session.commit()

    # 1. Test all identifier variants targeting CMP-0001 (MADHURADHIPATE_ORGANICS, inactive)
    cmp1_identifiers = [
        SeederOptions(company_code='MADHURADHIPATE_ORGANICS', auto_confirm=True),
        SeederOptions(company_code='madhuradhipate_organics', auto_confirm=True),
        SeederOptions(company_code='  MADHURADHIPATE_ORGANICS  ', auto_confirm=True),
        SeederOptions(company_code='CMP-0001', auto_confirm=True),
        SeederOptions(company_code='cmp-0001', auto_confirm=True),
        SeederOptions(company_code='  CMP-0001  ', auto_confirm=True),
        SeederOptions(company_id=cmp1_id, auto_confirm=True),
        SeederOptions(company_code=str(cmp1_id), auto_confirm=True),
        SeederOptions(company_code='Madhuradhipate Organics LLP', auto_confirm=True),
        SeederOptions(company_code='madhuradhipate organics llp', auto_confirm=True),
        SeederOptions(company_code='MADHURADHIPATE_ORGANICS', create_company=True, auto_confirm=True),
    ]

    for opt in cmp1_identifiers:
        with pytest.raises(ValueError, match="strictly prohibited"):
            seed_demo_data(db_session, opt)

    # 2. Test all identifier variants targeting CMP-0002 (MO, active)
    cmp2_identifiers = [
        SeederOptions(company_code='MO', auto_confirm=True),
        SeederOptions(company_code='mo', auto_confirm=True),
        SeederOptions(company_code='  MO  ', auto_confirm=True),
        SeederOptions(company_code='CMP-0002', auto_confirm=True),
        SeederOptions(company_code='cmp-0002', auto_confirm=True),
        SeederOptions(company_code='  CMP-0002  ', auto_confirm=True),
        SeederOptions(company_id=cmp2_id, auto_confirm=True),
        SeederOptions(company_code=str(cmp2_id), auto_confirm=True),
        SeederOptions(company_code='Madhuradhipate Organics', auto_confirm=True),
        SeederOptions(company_code='madhuradhipate organics', auto_confirm=True),
        SeederOptions(company_code='MO', create_company=True, auto_confirm=True),
    ]

    for opt in cmp2_identifiers:
        with pytest.raises(ValueError, match="strictly prohibited"):
            seed_demo_data(db_session, opt)

    # 3. Verify that zero records were created in either protected company
    for target_id in (cmp1_id, cmp2_id):
        assert db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == target_id)) == 0
        assert db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == target_id)) == 0
        assert db_session.scalar(select(func.count(GoodsReceipt.id)).where(GoodsReceipt.company_id == target_id)) == 0
        assert db_session.scalar(select(func.count(AssetAlert.id)).where(AssetAlert.company_id == target_id)) == 0

    # 4. Verify that company records remain in their original state
    db_session.refresh(cmp1)
    db_session.refresh(cmp2)
    assert cmp1.is_active is False
    assert cmp1.code == 'MADHURADHIPATE_ORGANICS'
    assert cmp1.reference_number == 'CMP-0001'
    assert cmp2.is_active is True
    assert cmp2.code == 'MO'
    assert cmp2.reference_number == 'CMP-0002'


def test_seed_demo_data_dashboard_queries(db_session):
    """Verifies that seeded records populate all dashboard KPI queries with meaningful results."""
    company = _setup_target_company(db_session, 'SEED-DASH-1')
    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)

    summary = seed_demo_data(db_session, options)
    assert summary.total_created > 0

    # 1. Executive General Dashboard
    admin_user = db_session.scalar(select(User).where(User.email == 'test-admin@example.invalid'))
    assert admin_user is not None
    admin_actor = CurrentActor(user=admin_user, session=None)  # type: ignore[arg-type]
    dash = get_dashboard(company_id=company.id, actor=admin_actor, db=db_session)
    assert dash.total_assets >= 15
    assert set(dash.assets_by_status.keys()).issuperset({'in_stock', 'assigned', 'maintenance', 'disposed'})
    assert len(dash.assets_by_category) >= 4
    assert len(dash.assets_by_site) >= 3
    assert len(dash.assets_by_department) >= 4
    assert dash.expiring_contracts_count >= 1
    assert len(dash.expiring_contracts) >= 1
    assert dash.maintenance_summary.total_open_and_in_progress >= 2
    assert dash.procurement_summary.total_purchase_orders == 3
    assert dash.procurement_summary.total_goods_receipts == 2
    assert dash.procurement_summary.total_items_received > 0
    assert dash.procurement_summary.total_items_rejected >= 1
    assert len(dash.recent_activity) >= 3

    # 2. Executive Financial Dashboard
    fin_dash = get_financial_dashboard_metrics(company_id=company.id, actor=admin_actor, db=db_session)
    assert fin_dash.total_capitalised_cost > Decimal('0.00')
    assert fin_dash.total_accumulated_depreciation > Decimal('0.00')
    assert fin_dash.total_net_book_value > Decimal('0.00')
    assert fin_dash.fully_depreciated_active_count == 1
    assert fin_dash.approaching_eol_count == 1
    assert fin_dash.disposed_count == 1
    assert fin_dash.total_disposal_proceeds == Decimal('250.00')
    assert fin_dash.total_disposal_gain_loss == Decimal('50.00')


def test_seed_demo_data_transaction_rollback_on_failure(db_session):
    """Verifies that an unhandled error rolls back the database transaction without partial commits."""
    company = _setup_target_company(db_session, 'SEED-ROLL-1')
    options = SeederOptions(company_id=company.id, dry_run=False, auto_confirm=True)

    with patch('app.cli.seed_demo_data.sync_company_alerts', side_effect=RuntimeError("Simulated alert sync failure")):
        with pytest.raises(RuntimeError, match="Simulated alert sync failure"):
            seed_demo_data(db_session, options)

    db_session.rollback()

    # Confirm that no purchase orders or assets remain committed
    po_count = db_session.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.company_id == company.id))
    assert po_count == 0
    asset_count = db_session.scalar(select(func.count(Asset.id)).where(Asset.company_id == company.id))
    assert asset_count == 0


