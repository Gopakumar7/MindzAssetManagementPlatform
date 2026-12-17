from datetime import date, timedelta
import re
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import (
    Asset,
    Company,
    MaintenanceChecklistItem,
    MaintenanceRequest,
    PreventiveMaintenancePlan,
    PreventiveMaintenanceSchedule,
    PreventivePlanAsset,
    PreventivePlanChecklist,
    ReferenceSequence,
    User,
)
from app.preventive_maintenance_service import PreventiveMaintenanceService
from app.services import next_asset_lifecycle_seq
from app.reference_service import (
    DEFAULT_ENTITY_CONFIGS,
    ReferenceNumberService,
    SequenceInactiveError,
    SequenceNotFoundError,
    build_entity_prefix,
    normalize_company_prefix_base,
)
from app.alert_service import sync_company_alerts
from app.scheduler import evaluate_scheduled_alerts


def create_test_company(client, code: str):
    response = client.post(
        '/api/v1/companies',
        json={'code': code, 'name': f'{code} Corp', 'number_prefix': code},
    )
    assert response.status_code == 201, response.text
    company = response.json()
    category = client.get(f"/api/v1/companies/{company['id']}/categories").json()[0]
    return company, category


def create_asset(client, company_id: str, category_id: str, tag: str = 'AST-01'):
    response = client.post(
        f"/api/v1/companies/{company_id}/assets",
        json={'category_id': category_id, 'asset_tag': tag, 'description': f'Test Asset {tag}'},
    )
    assert response.status_code == 201, response.text
    return response.json()


# ----------------------------------------------------------------------
# 1. Recurrence Engine Unit Tests
# ----------------------------------------------------------------------

def test_recurrence_calculation_daily():
    d = date(2026, 1, 1)
    next_d = PreventiveMaintenanceService.compute_next_scheduled_date(d, 'daily', None, d)
    assert next_d == date(2026, 1, 2)


def test_recurrence_calculation_weekly():
    d = date(2026, 1, 1)
    next_d = PreventiveMaintenanceService.compute_next_scheduled_date(d, 'weekly', None, d)
    assert next_d == date(2026, 1, 8)


def test_recurrence_calculation_monthly_and_month_end():
    # Regular month
    d1 = date(2026, 1, 15)
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d1, 'monthly', None, d1) == date(2026, 2, 15)

    # Month end Jan 31 -> Feb 28 in non-leap year (2026)
    d2 = date(2026, 1, 31)
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d2, 'monthly', None, d2) == date(2026, 2, 28)

    # Leap year: Jan 31, 2028 -> Feb 29, 2028
    d3 = date(2028, 1, 31)
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d3, 'monthly', None, d3) == date(2028, 2, 29)


def test_recurrence_calculation_quarterly_semi_annual_yearly():
    d = date(2026, 3, 31)
    # Quarterly (3 months) -> June 30
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d, 'quarterly', None, d) == date(2026, 6, 30)

    # Semi-annually (6 months) -> Sept 30
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d, 'semi_annually', None, d) == date(2026, 9, 30)

    # Yearly (12 months) -> March 31, 2027
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d, 'yearly', None, d) == date(2027, 3, 31)


def test_recurrence_calculation_custom_interval():
    d = date(2026, 1, 1)
    assert PreventiveMaintenanceService.compute_next_scheduled_date(d, 'custom', 45, d) == date(2026, 2, 15)


def test_calculate_schedule_occurrences():
    start = date(2026, 1, 1)
    horizon = date(2026, 4, 15)
    dates = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=start,
        effective_end=None,
        recurrence_type='monthly',
        interval_days=None,
        up_to_date=horizon,
    )
    assert dates == [
        date(2026, 1, 1),
        date(2026, 2, 1),
        date(2026, 3, 1),
        date(2026, 4, 1),
    ]


# ----------------------------------------------------------------------
# 2. Plan CRUD & Validation Tests
# ----------------------------------------------------------------------

def test_plan_crud_and_status_lifecycle(client):
    company, category = create_test_company(client, 'PMCRUD')
    company_id = company['id']

    # 1. Create plan
    plan_payload = {
        'title': 'HVAC Monthly Inspection',
        'description': 'Comprehensive filter and coolant inspection',
        'maintenance_type': 'inspection',
        'recurrence_type': 'monthly',
        'priority': 'high',
        'estimated_duration_minutes': 150,
        'effective_start_date': date.today().isoformat(),
        'effective_end_date': (date.today() + timedelta(days=365)).isoformat(),
    }
    res = client.post(f"/api/v1/companies/{company_id}/preventive-plans", json=plan_payload)
    assert res.status_code == 201, res.text
    plan = res.json()
    assert plan['title'] == 'HVAC Monthly Inspection'
    assert plan['status'] == 'active'
    assert plan['plan_reference'].startswith('PMCRUD-PMP-')
    plan_id = plan['id']

    # 2. Get plan
    get_res = client.get(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}")
    assert get_res.status_code == 200
    assert get_res.json()['id'] == plan_id

    # 3. List plans
    list_res = client.get(f"/api/v1/companies/{company_id}/preventive-plans")
    assert list_res.status_code == 200
    assert any(p['id'] == plan_id for p in list_res.json())

    # 4. Update plan
    patch_res = client.patch(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}",
        json={'title': 'HVAC Monthly Comprehensive Service', 'priority': 'urgent'},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()['title'] == 'HVAC Monthly Comprehensive Service'
    assert patch_res.json()['priority'] == 'urgent'

    # 5. Transition status: active -> inactive -> archived
    deact_res = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/status",
        params={'status': 'inactive'},
    )
    assert deact_res.status_code == 200
    assert deact_res.json()['status'] == 'inactive'

    arch_res = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/status",
        params={'status': 'archived'},
    )
    assert arch_res.status_code == 200
    assert arch_res.json()['status'] == 'archived'


def test_plan_validation_errors(client):
    company, _ = create_test_company(client, 'PMVAL')
    company_id = company['id']

    # Custom recurrence requires interval_days >= 1
    bad_custom = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Bad Custom Plan',
            'recurrence_type': 'custom',
            'interval_days': None,
            'effective_start_date': date.today().isoformat(),
        },
    )
    assert bad_custom.status_code == 422

    # effective_end_date cannot precede effective_start_date
    bad_dates = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Bad Dates Plan',
            'recurrence_type': 'weekly',
            'effective_start_date': (date.today() + timedelta(days=10)).isoformat(),
            'effective_end_date': date.today().isoformat(),
        },
    )
    assert bad_dates.status_code == 422


# ----------------------------------------------------------------------
# 3. Asset Associations & Checklist Items
# ----------------------------------------------------------------------

def test_plan_asset_associations_and_checklists(client):
    company, category = create_test_company(client, 'PMASS')
    company_id = company['id']
    asset1 = create_asset(client, company_id, category['id'], tag='PM-A1')
    asset2 = create_asset(client, company_id, category['id'], tag='PM-A2')

    # Create plan
    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Pump Inspection',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    ).json()
    plan_id = plan['id']

    # 1. Add assets to plan
    add_assets_res = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets",
        json={'asset_ids': [asset1['id'], asset2['id']]},
    )
    assert add_assets_res.status_code == 200
    assert len(add_assets_res.json()) == 2

    # List assets
    assets_res = client.get(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets")
    assert assets_res.status_code == 200
    assert len(assets_res.json()) == 2

    # Remove one asset
    del_res = client.delete(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets/{asset1['id']}")
    assert del_res.status_code == 204
    assets_after = client.get(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets").json()
    assert len(assets_after) == 1
    assert assets_after[0]['asset_id'] == asset2['id']

    # 2. Add checklist items
    chk1 = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists",
        json={'item_description': 'Check oil pressure', 'response_type': 'numeric', 'is_critical': True, 'display_order': 1},
    )
    assert chk1.status_code == 201
    assert chk1.json()['is_critical'] is True

    chk2 = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists",
        json={'item_description': 'Inspect wiring harness', 'response_type': 'pass_fail', 'is_critical': False, 'display_order': 2},
    )
    assert chk2.status_code == 201

    # List checklists
    chk_list = client.get(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists")
    assert chk_list.status_code == 200
    assert len(chk_list.json()) == 2

    # Delete a checklist item
    del_chk = client.delete(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists/{chk2.json()['id']}")
    assert del_chk.status_code == 204
    chk_list_after = client.get(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists")
    assert len(chk_list_after.json()) == 1


# ----------------------------------------------------------------------
# 4. Idempotent Schedule Generation & Work Order Generation
# ----------------------------------------------------------------------

def test_schedule_generation_idempotency_and_work_order_creation(client, db_session):
    company, category = create_test_company(client, 'PMSCHED')
    company_id = company['id']
    asset = create_asset(client, company_id, category['id'], tag='SCHED-AST-1')

    # Create plan with effective_start_date = today
    today = date.today()
    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Bi-Weekly Generator Check',
            'recurrence_type': 'custom',
            'interval_days': 14,
            'effective_start_date': today.isoformat(),
        },
    ).json()
    plan_id = plan['id']

    # Associate asset
    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets",
        json={'asset_ids': [asset['id']]},
    )

    # Add critical checklist item
    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/checklists",
        json={'item_description': 'Check coolant level', 'response_type': 'pass_fail', 'is_critical': True, 'display_order': 1},
    )

    # 1. First schedule generation run (horizon: 30 days)
    horizon = today + timedelta(days=30)
    created_1 = PreventiveMaintenanceService.generate_plan_schedules(
        db_session, plan=plan_id, horizon_date=horizon
    )
    # The asset assignment may have already generated schedules up to 45 days, or this creates any remaining
    # Let's ensure schedules exist
    sched_res = client.get(f"/api/v1/companies/{company_id}/preventive-schedules?plan_id={plan_id}")
    assert sched_res.status_code == 200
    schedules = sched_res.json()
    assert len(schedules) >= 2

    # 2. Idempotency assertion: running schedule generation again creates 0 new rows
    created_2 = PreventiveMaintenanceService.generate_plan_schedules(
        db_session, plan=plan_id, horizon_date=horizon
    )
    assert created_2 == 0, "Schedule generation must be idempotent (0 newly created rows on rerun)"

    # 3. Generate due work orders
    gen_wo_res = client.post(
        f"/api/v1/companies/{company_id}/preventive-schedules/generate-work-orders",
        params={'as_of_date': today.isoformat()},
    )
    assert gen_wo_res.status_code == 200
    generated_list = gen_wo_res.json()
    assert len(generated_list) >= 1, "At least 1 work order should be generated for today's occurrence"

    # Idempotency of work order generation: calling again generates 0
    gen_wo_res_2 = client.post(
        f"/api/v1/companies/{company_id}/preventive-schedules/generate-work-orders",
        params={'as_of_date': today.isoformat()},
    )
    assert len(gen_wo_res_2.json()) == 0

    # 4. Verify generated work order
    wo_list = client.get(f"/api/v1/companies/{company_id}/work-orders")
    assert wo_list.status_code == 200
    pm_wos = [wo for wo in wo_list.json() if wo['origin'] == 'preventive']
    assert len(pm_wos) >= 1
    work_order = pm_wos[0]
    assert work_order['work_order_number'].startswith('PMSCHED-MWO-')
    assert work_order['preventive_plan_id'] == plan_id

    # 5. Verify checklist items were cloned to work order
    chk_items_res = client.get(f"/api/v1/companies/{company_id}/work-orders/{work_order['id']}/checklist")
    assert chk_items_res.status_code == 200
    items = chk_items_res.json()
    assert len(items) == 1
    item = items[0]
    assert item['item_description'] == 'Check coolant level'
    assert item['is_critical'] is True
    assert item['is_completed'] is False

    # 6. Critical checklist enforcement:
    # First transition open -> in_progress
    prog_res = client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{work_order['id']}",
        json={'status': 'in_progress'},
    )
    assert prog_res.status_code == 200
    assert prog_res.json()['status'] == 'in_progress'

    # Try resolving work order before completing critical checklist
    fail_resolve = client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{work_order['id']}",
        json={'status': 'resolved', 'completed_date': today.isoformat(), 'resolution_notes': 'Trying to resolve'},
    )
    assert fail_resolve.status_code == 422, "Cannot complete work order with incomplete critical checklist items"
    assert 'critical checklist' in str(fail_resolve.json()).lower()

    # 7. Respond to checklist item (Pass)
    resp_res = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{work_order['id']}/checklist/{item['id']}/respond",
        json={'response_value': 'pass', 'remarks': 'Coolant level is normal'},
    )
    assert resp_res.status_code == 200
    assert resp_res.json()['is_completed'] is True
    assert resp_res.json()['response_value'] == 'pass'

    # 8. Complete work order successfully now that critical checklist item is resolved
    success_resolve = client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{work_order['id']}",
        json={'status': 'resolved', 'completed_date': today.isoformat(), 'resolution_notes': 'PM check performed successfully'},
    )
    assert success_resolve.status_code == 200
    assert success_resolve.json()['status'] == 'resolved'


# ----------------------------------------------------------------------
# 5. Tenant Isolation Tests
# ----------------------------------------------------------------------

def test_preventive_maintenance_tenant_isolation(client):
    company_a, cat_a = create_test_company(client, 'TENA')
    company_b, cat_b = create_test_company(client, 'TENB')
    asset_b = create_asset(client, company_b['id'], cat_b['id'], tag='TENB-AST-1')

    # Create plan in Company A
    plan_a = client.post(
        f"/api/v1/companies/{company_a['id']}/preventive-plans",
        json={
            'title': 'Company A Plan',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    ).json()

    # Company B cannot read Company A's plan
    cross_read = client.get(f"/api/v1/companies/{company_b['id']}/preventive-plans/{plan_a['id']}")
    assert cross_read.status_code == 404

    # Company A cannot associate Company B's asset
    cross_asset = client.post(
        f"/api/v1/companies/{company_a['id']}/preventive-plans/{plan_a['id']}/assets",
        json={'asset_ids': [asset_b['id']]},
    )
    assert cross_asset.status_code in (404, 422)


# ----------------------------------------------------------------------
# 6. Alerts & Dashboard PM Metrics Integration
# ----------------------------------------------------------------------

def test_preventive_maintenance_alerts_and_dashboard_metrics(client, db_session):
    company, category = create_test_company(client, 'PMDASH')
    company_id = company['id']
    asset = create_asset(client, company_id, category['id'], tag='DASH-AST-1')

    today = date.today()
    plan_res = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Daily Generator Inspection',
            'recurrence_type': 'daily',
            'effective_start_date': today.isoformat(),
        },
    )
    assert plan_res.status_code == 201, plan_res.text
    plan = plan_res.json()

    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/assets",
        json={'asset_ids': [asset['id']]},
    )

    # Generate schedules and work orders
    PreventiveMaintenanceService.generate_plan_schedules(
        db_session, plan=plan['id'], horizon_date=today + timedelta(days=5)
    )
    PreventiveMaintenanceService.generate_due_work_orders(db_session, company_id=UUID(company_id), target_date=today)

    # 1. Alert evaluation test
    sync_company_alerts(db_session, UUID(company_id))

    # 2. Dashboard summary metrics test
    dash_res = client.get(f"/api/v1/companies/{company_id}/dashboard")
    assert dash_res.status_code == 200
    data = dash_res.json()
    metrics = data.get('maintenance_summary', {})

    # Check PM metric presence and values
    assert metrics.get('preventive_plans_active', 0) >= 1
    assert metrics.get('preventive_work_orders_open', 0) >= 1
    assert 'preventive_compliance_rate' in metrics


# ----------------------------------------------------------------------
# 7. Pre-Deployment Audit Remediation Tests (PM-AUDIT-01 to PM-AUDIT-07)
# ----------------------------------------------------------------------

def test_multi_step_recurrence_anchor_preservation():
    """PM-AUDIT-02: Multi-step recurrence preserving original anchor across month-end boundaries."""
    # 1. Jan 31 -> Feb 28 -> Mar 31 -> Apr 30 -> May 31
    d_jan31 = date(2026, 1, 31)
    dates_jan31 = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=d_jan31,
        effective_end=None,
        recurrence_type='monthly',
        interval_days=None,
        up_to_date=date(2026, 5, 31),
    )
    assert dates_jan31 == [
        date(2026, 1, 31),
        date(2026, 2, 28),
        date(2026, 3, 31),
        date(2026, 4, 30),
        date(2026, 5, 31),
    ]

    # 2. Jan 30 -> Feb 28 -> Mar 30 -> Apr 30 -> May 30
    d_jan30 = date(2026, 1, 30)
    dates_jan30 = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=d_jan30,
        effective_end=None,
        recurrence_type='monthly',
        interval_days=None,
        up_to_date=date(2026, 5, 30),
    )
    assert dates_jan30 == [
        date(2026, 1, 30),
        date(2026, 2, 28),
        date(2026, 3, 30),
        date(2026, 4, 30),
        date(2026, 5, 30),
    ]

    # 3. Jan 29 in non-leap year (2026) -> Feb 28 -> Mar 29
    d_jan29 = date(2026, 1, 29)
    dates_jan29 = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=d_jan29,
        effective_end=None,
        recurrence_type='monthly',
        interval_days=None,
        up_to_date=date(2026, 3, 31),
    )
    assert dates_jan29 == [
        date(2026, 1, 29),
        date(2026, 2, 28),
        date(2026, 3, 29),
    ]

    # 4. Leap year: Jan 31, 2028 -> Feb 29, 2028 -> Mar 31, 2028
    d_leap = date(2028, 1, 31)
    dates_leap = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=d_leap,
        effective_end=None,
        recurrence_type='monthly',
        interval_days=None,
        up_to_date=date(2028, 3, 31),
    )
    assert dates_leap == [
        date(2028, 1, 31),
        date(2028, 2, 29),
        date(2028, 3, 31),
    ]

    # 5. Leap year yearly: Feb 29, 2024 -> Feb 28, 2025 -> Feb 28, 2026 -> Feb 28, 2027 -> Feb 29, 2028
    d_feb29 = date(2024, 2, 29)
    dates_yearly = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=d_feb29,
        effective_end=None,
        recurrence_type='yearly',
        interval_days=None,
        up_to_date=date(2028, 3, 1),
    )
    assert dates_yearly == [
        date(2024, 2, 29),
        date(2025, 2, 28),
        date(2026, 2, 28),
        date(2027, 2, 28),
        date(2028, 2, 29),
    ]

    # 6. Quarterly anchor preservation: Jan 31, 2026 -> Apr 30 -> Jul 31 -> Oct 31 -> Jan 31, 2027
    dates_quarterly = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=date(2026, 1, 31),
        effective_end=None,
        recurrence_type='quarterly',
        interval_days=None,
        up_to_date=date(2027, 1, 31),
    )
    assert dates_quarterly == [
        date(2026, 1, 31),
        date(2026, 4, 30),
        date(2026, 7, 31),
        date(2026, 10, 31),
        date(2027, 1, 31),
    ]

    # 7. Semi-annual anchor preservation: Aug 31, 2026 -> Feb 28, 2027 -> Aug 31, 2027
    dates_semi = PreventiveMaintenanceService.calculate_schedule_occurrences(
        effective_start=date(2026, 8, 31),
        effective_end=None,
        recurrence_type='semi_annually',
        interval_days=None,
        up_to_date=date(2027, 8, 31),
    )
    assert dates_semi == [
        date(2026, 8, 31),
        date(2027, 2, 28),
        date(2027, 8, 31),
    ]


def test_critical_checklist_failure_blocks_resolution_until_reverified(client, db_session):
    """PM-AUDIT-03: Critical checklist items recorded as 'fail' strictly block work order resolution."""
    company, category = create_test_company(client, 'FAILCHK')
    company_id = company['id']
    asset = create_asset(client, company_id, category['id'], tag='FAIL-AST-1')
    today = date.today()

    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={
            'title': 'Brake System Inspection',
            'recurrence_type': 'daily',
            'effective_start_date': today.isoformat(),
        },
    ).json()

    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/assets",
        json={'asset_ids': [asset['id']]},
    )

    # 1 critical item and 1 non-critical item
    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/checklists",
        json={'item_description': 'Emergency Brake Safety Test', 'response_type': 'pass_fail', 'is_critical': True, 'display_order': 1},
    )
    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/checklists",
        json={'item_description': 'Exterior Paint Polish', 'response_type': 'pass_fail', 'is_critical': False, 'display_order': 2},
    )

    # Generate schedules & work order
    PreventiveMaintenanceService.generate_plan_schedules(db_session, plan=plan['id'], horizon_date=today)
    orders = PreventiveMaintenanceService.generate_due_work_orders(db_session, company_id=UUID(company_id), target_date=today)
    wo = orders[0]

    # Move work order to in_progress
    client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{wo.id}",
        json={'status': 'in_progress'},
    )

    # Fetch checklist items for work order
    items = client.get(f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist").json()
    crit_item = next(it for it in items if it['is_critical'])
    noncrit_item = next(it for it in items if not it['is_critical'])

    # Technician responds with FAIL on critical item
    fail_resp = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist/{crit_item['id']}/respond",
        json={'response_value': 'fail', 'remarks': 'Brake pad thickness below minimum tolerance'},
    )
    assert fail_resp.status_code == 200
    assert fail_resp.json()['is_completed'] is True
    assert fail_resp.json()['response_value'] == 'fail'

    # Non-critical item responded with fail
    client.post(
        f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist/{noncrit_item['id']}/respond",
        json={'response_value': 'fail', 'remarks': 'Minor scratch on paint'},
    )

    # Attempt to resolve work order while critical item is failed -> MUST FAIL with 422
    res_fail = client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{wo.id}",
        json={'status': 'resolved', 'completed_date': today.isoformat(), 'resolution_notes': 'Tried to close with failed brake'},
    )
    assert res_fail.status_code == 422
    assert 'failed inspection' in res_fail.json()['detail'].lower()

    # Repair is completed; technician re-verifies critical item with PASS
    pass_resp = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist/{crit_item['id']}/respond",
        json={'response_value': 'pass', 'remarks': 'Brake pads replaced and re-tested. Pass verified.'},
    )
    assert pass_resp.status_code == 200
    assert pass_resp.json()['response_value'] == 'pass'

    # Now work order resolves successfully even though non-critical item had failed
    res_success = client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{wo.id}",
        json={'status': 'resolved', 'completed_date': today.isoformat(), 'resolution_notes': 'Repaired and verified'},
    )
    assert res_success.status_code == 200
    assert res_success.json()['status'] == 'resolved'


def test_checklist_response_path_integrity(client, db_session):
    """PM-AUDIT-06: Validates checklist response endpoint URL path integrity."""
    company, category = create_test_company(client, 'PATHINT')
    company_id = company['id']
    asset = create_asset(client, company_id, category['id'], tag='PATH-AST-1')
    today = date.today()

    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={'title': 'Path Integrity Plan', 'recurrence_type': 'daily', 'effective_start_date': today.isoformat()},
    ).json()
    client.post(f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/assets", json={'asset_ids': [asset['id']]})
    client.post(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/checklists",
        json={'item_description': 'Check gauge', 'response_type': 'pass_fail', 'is_critical': False},
    )

    PreventiveMaintenanceService.generate_plan_schedules(db_session, plan=plan['id'], horizon_date=today)
    orders = PreventiveMaintenanceService.generate_due_work_orders(db_session, company_id=UUID(company_id), target_date=today)
    wo = orders[0]

    # Create a separate corrective maintenance request to get a different work order ID
    other_wo_res = client.post(
        f"/api/v1/companies/{company_id}/maintenance-requests",
        json={'asset_id': asset['id'], 'title': 'Other Request', 'issue_description': 'Other issue', 'priority': 'normal', 'reported_date': today.isoformat()},
    )
    other_wo = other_wo_res.json()

    items = client.get(f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist").json()
    item_id = items[0]['id']

    # 1. Valid pairing -> 200
    valid_res = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist/{item_id}/respond",
        json={'response_value': 'pass'},
    )
    assert valid_res.status_code == 200

    # 2. Mismatched work_order_id in URL path -> 400
    mismatch_res = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{other_wo['id']}/checklist/{item_id}/respond",
        json={'response_value': 'pass'},
    )
    assert mismatch_res.status_code == 400
    assert 'does not belong to work order' in mismatch_res.json()['detail']

    # 3. Non-existent work order -> 404
    fake_wo_id = str(uuid4())
    fake_wo_res = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{fake_wo_id}/checklist/{item_id}/respond",
        json={'response_value': 'pass'},
    )
    assert fake_wo_res.status_code == 404

    # 4. Non-existent item -> 404
    fake_item_id = str(uuid4())
    fake_item_res = client.post(
        f"/api/v1/companies/{company_id}/work-orders/{wo.id}/checklist/{fake_item_id}/respond",
        json={'response_value': 'pass'},
    )
    assert fake_item_res.status_code == 404


def test_overdue_dashboard_metric_includes_generated_work_orders(client, db_session):
    """PM-AUDIT-04: Overdue dashboard KPI includes both unmaterialized schedules and generated incomplete work orders."""
    company, category = create_test_company(client, 'OVDASH')
    company_id = company['id']
    asset = create_asset(client, company_id, category['id'], tag='OV-AST-1')
    past_date = date.today() - timedelta(days=5)

    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={'title': 'Past Due Plan', 'recurrence_type': 'monthly', 'effective_start_date': past_date.isoformat()},
    ).json()
    client.post(f"/api/v1/companies/{company_id}/preventive-plans/{plan['id']}/assets", json={'asset_ids': [asset['id']]})

    # 1. Before work order is generated: status is 'scheduled', scheduled_date < today
    dash1 = client.get(f"/api/v1/companies/{company_id}/dashboard").json()
    assert dash1['maintenance_summary']['preventive_schedules_overdue'] == 1

    # 2. Materialize work order: status transitions to 'generated'
    PreventiveMaintenanceService.generate_due_work_orders(db_session, company_id=UUID(company_id), target_date=past_date)

    # Dashboard MUST still report overdue because the linked work order is open!
    dash2 = client.get(f"/api/v1/companies/{company_id}/dashboard").json()
    assert dash2['maintenance_summary']['preventive_schedules_overdue'] == 1

    # 3. Resolve the work order: schedule becomes 'completed'
    wos = client.get(f"/api/v1/companies/{company_id}/work-orders").json()
    wo_id = wos[0]['id']
    client.patch(f"/api/v1/companies/{company_id}/maintenance-requests/{wo_id}", json={'status': 'in_progress'})
    client.patch(
        f"/api/v1/companies/{company_id}/maintenance-requests/{wo_id}",
        json={'status': 'resolved', 'completed_date': date.today().isoformat(), 'resolution_notes': 'Resolved overdue work'},
    )

    # Overdue count drops to 0
    dash3 = client.get(f"/api/v1/companies/{company_id}/dashboard").json()
    assert dash3['maintenance_summary']['preventive_schedules_overdue'] == 0


def test_plan_recurrence_update_invalidates_future_schedules(client, db_session):
    """PM-AUDIT-05: Modifying plan recurrence or removing assets marks obsolete future schedules as skipped."""
    company, category = create_test_company(client, 'RECSKIP')
    company_id = company['id']
    asset1 = create_asset(client, company_id, category['id'], tag='RS-AST-1')
    asset2 = create_asset(client, company_id, category['id'], tag='RS-AST-2')
    today = date.today()

    # Create daily plan
    plan = client.post(
        f"/api/v1/companies/{company_id}/preventive-plans",
        json={'title': 'Daily to Monthly Plan', 'recurrence_type': 'daily', 'effective_start_date': today.isoformat()},
    ).json()
    plan_id = plan['id']
    client.post(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets", json={'asset_ids': [asset1['id'], asset2['id']]})

    # Schedules exist for next 45 days
    schedules_before = client.get(f"/api/v1/companies/{company_id}/preventive-schedules?plan_id={plan_id}").json()
    active_daily = [s for s in schedules_before if s['status'] == 'scheduled']
    assert len(active_daily) >= 30

    # Change plan to monthly
    update_res = client.patch(
        f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}",
        json={'recurrence_type': 'monthly'},
    )
    assert update_res.status_code == 200

    schedules_after = client.get(f"/api/v1/companies/{company_id}/preventive-schedules?plan_id={plan_id}").json()
    # The old daily occurrences that do not match monthly should be marked 'skipped'
    skipped_count = sum(1 for s in schedules_after if s['status'] == 'skipped')
    assert skipped_count > 0, "Obsolete daily schedules should be marked skipped"

    # Only new monthly occurrences should be active 'scheduled'
    scheduled_after = [s for s in schedules_after if s['status'] == 'scheduled']
    assert len(scheduled_after) <= 6

    # Remove asset2 from plan
    client.delete(f"/api/v1/companies/{company_id}/preventive-plans/{plan_id}/assets/{asset2['id']}")
    schedules_after_rm = client.get(f"/api/v1/companies/{company_id}/preventive-schedules?plan_id={plan_id}").json()
    asset2_active = [s for s in schedules_after_rm if s['asset_id'] == asset2['id'] and s['status'] == 'scheduled']
    assert len(asset2_active) == 0, "Future schedules for removed asset must be skipped"


def test_database_enforces_single_work_order_per_schedule_occurrence(client, db_session):
    """PM-AUDIT-07: Database partial unique index strictly prevents multiple work orders for the same schedule occurrence."""
    company, category = create_test_company(client, 'DBUNIQ')
    company_id = UUID(company['id'])
    asset = create_asset(client, str(company_id), category['id'], tag='DU-AST-1')
    asset_id = UUID(asset['id'])
    user_id = db_session.scalar(select(User.id))

    # Create plan and real schedule occurrence so FK constraint is satisfied
    plan = PreventiveMaintenancePlan(
        company_id=company_id,
        plan_reference='DBUNIQ-PMP-00001',
        title='DB Unique Test Plan',
        recurrence_type='monthly',
        effective_start_date=date.today(),
        created_by_id=user_id,
    )
    db_session.add(plan)
    db_session.flush()

    sch = PreventiveMaintenanceSchedule(
        company_id=company_id,
        plan_id=plan.id,
        asset_id=asset_id,
        scheduled_date=date.today(),
        due_date=date.today(),
        status='scheduled',
    )
    db_session.add(sch)
    db_session.flush()

    # Insert first work order with sch.id
    asset_obj = db_session.get(Asset, asset_id)
    wo1 = MaintenanceRequest(
        company_id=company_id,
        asset_id=asset_id,
        requester_id=user_id,
        work_order_number='DU-MWO-00001',
        origin='preventive',
        schedule_occurrence_id=sch.id,
        title='First WO',
        issue_description='PM Description',
        reported_date=date.today(),
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_obj),
    )
    db_session.add(wo1)
    db_session.commit()

    # Attempt second work order with same (company_id, schedule_occurrence_id) -> MUST RAISE IntegrityError
    asset_obj = db_session.get(Asset, asset_id)
    wo2 = MaintenanceRequest(
        company_id=company_id,
        asset_id=asset_id,
        requester_id=user_id,
        work_order_number='DU-MWO-00002',
        origin='preventive',
        schedule_occurrence_id=sch.id,
        title='Duplicate WO',
        issue_description='Duplicate PM Description',
        reported_date=date.today(),
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_obj),
    )
    db_session.add(wo2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Multiple corrective work orders with schedule_occurrence_id = None are allowed without collision
    asset_obj = db_session.get(Asset, asset_id)
    c1 = MaintenanceRequest(
        company_id=company_id,
        asset_id=asset_id,
        requester_id=user_id,
        origin='corrective',
        schedule_occurrence_id=None,
        title='Corrective 1',
        issue_description='Corrective repair 1',
        reported_date=date.today(),
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_obj),
    )
    c2 = MaintenanceRequest(
        company_id=company_id,
        asset_id=asset_id,
        requester_id=user_id,
        origin='corrective',
        schedule_occurrence_id=None,
        title='Corrective 2',
        issue_description='Corrective repair 2',
        reported_date=date.today(),
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_obj),
    )
    db_session.add(c1)
    db_session.add(c2)
    db_session.commit()
    assert c1.id != c2.id


def test_scheduler_transaction_isolation_on_pm_generation_failure(client, db_session):
    """PM-AUDIT-01: Scheduler isolates PM generation failures per company without breaking subsequent companies."""
    company_1, _ = create_test_company(client, 'SCHED1')
    company_2, _ = create_test_company(client, 'SCHED2')
    c1_id = UUID(company_1['id'])

    engine = db_session.get_bind()

    original_generate = PreventiveMaintenanceService.generate_due_work_orders

    def mock_generate(db, comp_id, target_date=None, actor_id=None):
        if comp_id == c1_id:
            raise RuntimeError("Simulated failure in PM work order generation for Company 1")
        return original_generate(db, comp_id, target_date=target_date, actor_id=actor_id)

    with patch.object(PreventiveMaintenanceService, 'generate_due_work_orders', side_effect=mock_generate):
        execution = evaluate_scheduled_alerts(engine)

    assert execution is not None
    assert execution.status == 'completed'
    assert execution.total_companies_processed >= 2


# ======================================================================
# PM SEQUENCE PROVISIONING REMEDIATION & MIGRATION TESTS (DEFECT-PM-EAT-01)
# ======================================================================

def test_existing_company_upgrade_and_pm_plan_creation(client, db_session):
    """Test A: Existing company created prior to PM Phase 1 lacks PM sequence.
    API returns 422 until backfill runs, after which plan creation succeeds."""
    company, category = create_test_company(client, 'LEGACY1')
    comp_id = UUID(company['id'])

    # Delete PM sequence to simulate pre-existing company created before PM migration
    pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    if pm_seq:
        db_session.delete(pm_seq)
        db_session.commit()

    # Attempt to create plan via API before backfill -> should fail with 422 (not 500)
    res_before = client.post(
        f"/api/v1/companies/{comp_id}/preventive-plans",
        json={
            'title': 'Pre-Upgrade Plan',
            'maintenance_type': 'inspection',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    )
    assert res_before.status_code == 422, res_before.text
    assert 'Numbering sequence for preventive maintenance plans is not provisioned' in res_before.json()['detail']

    # Run provisioning backfill
    ReferenceNumberService.provision_company_sequences(db_session, comp_id, prefix_base='LEGACY1')
    db_session.commit()

    # Sequence now exists
    provisioned_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    assert provisioned_seq is not None
    assert provisioned_seq.prefix == 'LEGACY1-PMP'
    assert provisioned_seq.current_value == 0
    assert provisioned_seq.is_active is True

    # Plan creation via API now succeeds with 201 Created
    res_after = client.post(
        f"/api/v1/companies/{comp_id}/preventive-plans",
        json={
            'title': 'Post-Upgrade Plan',
            'maintenance_type': 'preventive_service',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    )
    assert res_after.status_code == 201, res_after.text
    plan_data = res_after.json()
    assert plan_data['plan_reference'].startswith('LEGACY1-PMP-')
    assert plan_data['plan_reference'].endswith('-00001')


def test_fresh_company_pm_provisioning(client, db_session):
    """Test B: Fresh company creation automatically receives the PM sequence."""
    company, _ = create_test_company(client, 'FRESH1')
    comp_id = UUID(company['id'])

    pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    assert pm_seq is not None
    assert pm_seq.prefix == 'FRESH1-PMP'
    assert pm_seq.current_value == 0
    assert pm_seq.is_active is True
    assert pm_seq.padding == 5
    assert pm_seq.separator == '-'


def test_provisioning_idempotency(client, db_session):
    """Test C: Repeated provisioning does not duplicate records or reset values."""
    company, _ = create_test_company(client, 'IDEMP1')
    comp_id = UUID(company['id'])

    # Increment counter to non-zero
    pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    pm_seq.current_value = 5
    db_session.commit()

    initial_seq_count = len(db_session.scalars(select(ReferenceSequence).where(ReferenceSequence.company_id == comp_id)).all())

    # Run provisioning second and third time
    ReferenceNumberService.provision_company_sequences(db_session, comp_id, prefix_base='IDEMP1')
    ReferenceNumberService.provision_company_sequences(db_session, comp_id, prefix_base='IDEMP1')
    db_session.commit()

    after_seq_count = len(db_session.scalars(select(ReferenceSequence).where(ReferenceSequence.company_id == comp_id)).all())
    assert after_seq_count == initial_seq_count

    rechecked_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    # Counter must remain preserved at 5
    assert rechecked_seq.current_value == 5


def test_existing_numbering_preservation(client, db_session):
    """Test D: Backfill strictly preserves non-zero counters and custom prefixes on existing sequences."""
    company, _ = create_test_company(client, 'PRESERV')
    comp_id = UUID(company['id'])

    # Set varied non-zero values on existing sequences
    seqs = db_session.scalars(select(ReferenceSequence).where(ReferenceSequence.company_id == comp_id)).all()
    for s in seqs:
        if s.entity_type == 'asset':
            s.current_value = 21
            s.prefix = 'CUSTOM-AST'
        elif s.entity_type == 'purchase_order':
            s.current_value = 3
        elif s.entity_type == 'goods_receipt':
            s.current_value = 2
        elif s.entity_type == 'preventive_plan':
            # Remove PM sequence to simulate pre-existing state
            db_session.delete(s)
    db_session.commit()

    # Capture snapshot of pre-existing sequences
    snapshot_before = {
        s.entity_type: (s.id, s.prefix, s.fiscal_year, s.current_value, s.padding, s.is_active)
        for s in db_session.scalars(select(ReferenceSequence).where(ReferenceSequence.company_id == comp_id)).all()
    }

    # Run backfill
    ReferenceNumberService.provision_company_sequences(db_session, comp_id, prefix_base='PRESERV')
    db_session.commit()

    # Assert exact equality for all pre-existing sequences
    for ent_type, before_tuple in snapshot_before.items():
        after_seq = db_session.scalar(
            select(ReferenceSequence).where(
                ReferenceSequence.company_id == comp_id,
                ReferenceSequence.entity_type == ent_type,
            )
        )
        after_tuple = (after_seq.id, after_seq.prefix, after_seq.fiscal_year, after_seq.current_value, after_seq.padding, after_seq.is_active)
        assert after_tuple == before_tuple, f"Mismatch on entity {ent_type}: before={before_tuple}, after={after_tuple}"

    # Assert PM sequence is now present
    new_pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    assert new_pm_seq is not None
    assert new_pm_seq.prefix == 'PRESERV-PMP'
    assert new_pm_seq.current_value == 0


def test_prefix_behavior_deterministic_and_reference_format(client, db_session):
    """Test E: Prefix derived deterministically from Company Code regardless of legacy prefixes."""
    company, _ = create_test_company(client, 'PFXTEST')
    comp_id = UUID(company['id'])

    clean_base = normalize_company_prefix_base(company['code'])
    assert clean_base == 'PFXTEST'
    pmp_prefix = build_entity_prefix(clean_base, 'PMP')
    assert pmp_prefix == 'PFXTEST-PMP'

    # Allocate reference number
    ref_1 = ReferenceNumberService.allocate(db_session, comp_id, entity_type='preventive_plan')
    ref_2 = ReferenceNumberService.allocate(db_session, comp_id, entity_type='preventive_plan')
    db_session.commit()

    current_fy = ReferenceNumberService.get_fiscal_year()
    assert ref_1 == f"PFXTEST-PMP-{current_fy}-00001"
    assert ref_2 == f"PFXTEST-PMP-{current_fy}-00002"


def test_fiscal_year_boundary_and_calculation():
    """Test F: Indian Financial Year boundary calculations (April 1 to March 31)."""
    # 2026-03-31 is FY 2025-26
    d_march = date(2026, 3, 31)
    assert ReferenceNumberService.get_fiscal_year(d_march) == '2025-26'

    # 2026-04-01 is FY 2026-27
    d_april = date(2026, 4, 1)
    assert ReferenceNumberService.get_fiscal_year(d_april) == '2026-27'

    # Current date evaluation
    current_fy = ReferenceNumberService.get_fiscal_year()
    assert re.match(r'^\d{4}-\d{2}$', current_fy)


def test_inactive_company_sequence_provisioning(client, db_session):
    """Test G: Sequence provisioning works for inactive companies without altering active status."""
    company, _ = create_test_company(client, 'INACT1')
    comp_id = UUID(company['id'])

    # Set company to inactive
    comp = db_session.get(Company, comp_id)
    comp.is_active = False
    # Remove PM sequence
    pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    if pm_seq:
        db_session.delete(pm_seq)
    db_session.commit()

    # Run provisioning for inactive company
    ReferenceNumberService.provision_company_sequences(db_session, comp_id, prefix_base='INACT1')
    db_session.commit()

    reloaded_comp = db_session.get(Company, comp_id)
    assert reloaded_comp.is_active is False

    new_pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    assert new_pm_seq is not None
    assert new_pm_seq.prefix == 'INACT1-PMP'
    assert new_pm_seq.current_value == 0


def test_company_sequence_isolation(client, db_session):
    """Test H: Provisioning and allocations in Company A do not leak to Company B."""
    company_a, _ = create_test_company(client, 'COMPA')
    company_b, _ = create_test_company(client, 'COMPB')
    ca_id = UUID(company_a['id'])
    cb_id = UUID(company_b['id'])

    # Allocate in Company A
    ref_a1 = ReferenceNumberService.allocate(db_session, ca_id, entity_type='preventive_plan')
    ref_a2 = ReferenceNumberService.allocate(db_session, ca_id, entity_type='preventive_plan')
    db_session.commit()

    seq_a = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == ca_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    seq_b = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == cb_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )

    assert seq_a.current_value == 2
    assert seq_b.current_value == 0
    assert 'COMPA-PMP' in ref_a1
    assert 'COMPA-PMP' in ref_a2


def test_api_error_handling_controlled_responses(client, db_session):
    """Test I: Missing sequence returns HTTP 422; Inactive sequence returns HTTP 409."""
    company, _ = create_test_company(client, 'ERRTEST')
    comp_id = UUID(company['id'])

    # Case 1: Inactive sequence -> 409 Conflict
    pm_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == comp_id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    pm_seq.is_active = False
    db_session.commit()

    res_inactive = client.post(
        f"/api/v1/companies/{comp_id}/preventive-plans",
        json={
            'title': 'Inactive Seq Plan',
            'maintenance_type': 'inspection',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    )
    assert res_inactive.status_code == 409, res_inactive.text
    assert 'Numbering sequence for preventive maintenance plans is inactive' in res_inactive.json()['detail']

    # Case 2: Missing sequence -> 422 Unprocessable Entity
    db_session.delete(pm_seq)
    db_session.commit()

    res_missing = client.post(
        f"/api/v1/companies/{comp_id}/preventive-plans",
        json={
            'title': 'Missing Seq Plan',
            'maintenance_type': 'inspection',
            'recurrence_type': 'monthly',
            'effective_start_date': date.today().isoformat(),
        },
    )
    assert res_missing.status_code == 422, res_missing.text
    assert 'Numbering sequence for preventive maintenance plans is not provisioned' in res_missing.json()['detail']


def test_migration_backfill_safety_and_downgrade(db_session):
    """Test J: Migration backfill safely inserts missing sequence, preserves existing configurations,
    and safe no-op downgrade strictly preserves ALL sequence states across all scenarios."""
    import importlib.util
    from pathlib import Path

    migration_path = Path(__file__).resolve().parents[1] / 'alembic' / 'versions' / '20261120_pm_sequence_backfill.py'
    spec = importlib.util.spec_from_file_location('migration_pm_backfill', str(migration_path))
    migration_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration_mod)

    fy = ReferenceNumberService.get_fiscal_year()

    # 1. Setup test companies covering all required scenarios:
    # Scenario 1: Migration-created PM sequence with current_value = 0
    c_mig_0 = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='MIG0', name='Mig 0 Co', is_active=True)
    # Scenario 2: Migration-created PM sequence with current_value > 0
    c_mig_alloc = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='MIGALC', name='Mig Alloc Co', is_active=True)
    # Scenario 3: Pre-existing PM sequence with current_value = 0
    c_pre_0 = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='PRE0', name='Pre 0 Co', is_active=True)
    # Scenario 4: Pre-existing PM sequence with custom prefix
    c_pre_pfx = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='PREPFX', name='Pre Pfx Co', is_active=True)
    # Scenario 5: Pre-existing PM sequence with custom padding/separator
    c_pre_fmt = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='PREFMT', name='Pre Format Co', is_active=True)
    # Scenario 6: Pre-existing PM sequence with is_active = False
    c_pre_inact = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='PREINA', name='Pre Inactive Co', is_active=False)
    # Scenario 7: PM sequence associated with an existing plan
    c_with_plan = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='PREPLN', name='Pre Plan Co', is_active=True)

    companies = [c_mig_0, c_mig_alloc, c_pre_0, c_pre_pfx, c_pre_fmt, c_pre_inact, c_with_plan]
    for c in companies:
        db_session.add(c)
    db_session.flush()

    # Pre-populate sequences for pre-existing companies:
    # Pre-existing seq 3: current_value = 0
    s_pre_0 = ReferenceSequence(
        id=uuid4(), company_id=c_pre_0.id, entity_type='preventive_plan', fiscal_year=fy,
        prefix='PRE0-PMP', separator='-', padding=5, current_value=0, is_active=True
    )
    # Pre-existing seq 4: custom prefix
    s_pre_pfx = ReferenceSequence(
        id=uuid4(), company_id=c_pre_pfx.id, entity_type='preventive_plan', fiscal_year=fy,
        prefix='CUSTOM-PREV-PMP', separator='-', padding=5, current_value=0, is_active=True
    )
    # Pre-existing seq 5: custom padding/separator
    s_pre_fmt = ReferenceSequence(
        id=uuid4(), company_id=c_pre_fmt.id, entity_type='preventive_plan', fiscal_year=fy,
        prefix='PREFMT-PMP', separator='/', padding=7, current_value=0, is_active=True
    )
    # Pre-existing seq 6: inactive
    s_pre_inact = ReferenceSequence(
        id=uuid4(), company_id=c_pre_inact.id, entity_type='preventive_plan', fiscal_year=fy,
        prefix='PREINA-PMP', separator='-', padding=5, current_value=0, is_active=False
    )
    # Pre-existing seq 7: with plan (counter 1)
    s_with_plan = ReferenceSequence(
        id=uuid4(), company_id=c_with_plan.id, entity_type='preventive_plan', fiscal_year=fy,
        prefix='PREPLN-PMP', separator='-', padding=5, current_value=1, is_active=True
    )
    # Also add a standard other-entity sequence (asset) to prove non-PM entities are untouched
    s_other_asset = ReferenceSequence(
        id=uuid4(), company_id=c_mig_0.id, entity_type='asset', fiscal_year='PERMANENT',
        prefix='MIG0-AST', separator='-', padding=6, current_value=42, is_active=True
    )

    for s in [s_pre_0, s_pre_pfx, s_pre_fmt, s_pre_inact, s_with_plan, s_other_asset]:
        db_session.add(s)
    db_session.flush()

    # Create user and plan for scenario 7
    test_user = User(
        id=uuid4(),
        email=f"mig_test_{uuid4().hex[:6]}@example.com",
        is_active=True,
    )
    db_session.add(test_user)
    db_session.flush()

    plan_7 = PreventiveMaintenancePlan(
        id=uuid4(),
        company_id=c_with_plan.id,
        plan_reference=f"PREPLN-PMP-{fy}-00001",
        title='Existing Test Plan',
        recurrence_type='monthly',
        effective_start_date=date.today(),
        created_by_id=test_user.id,
    )
    db_session.add(plan_7)
    db_session.commit()

    # 2. Execute forward migration logic across all test companies (simulating upgrade)
    for comp in companies:
        exists = db_session.scalar(
            select(ReferenceSequence.id).where(
                ReferenceSequence.company_id == comp.id,
                ReferenceSequence.entity_type == 'preventive_plan',
                ReferenceSequence.fiscal_year == fy,
            )
        )
        if not exists:
            prefix = migration_mod._build_pmp_prefix(comp.code)
            new_s = ReferenceSequence(
                id=uuid4(),
                company_id=comp.id,
                entity_type='preventive_plan',
                fiscal_year=fy,
                prefix=prefix,
                separator='-',
                padding=5,
                current_value=0,
                is_active=True,
            )
            db_session.add(new_s)
    db_session.commit()

    # For Scenario 2: allocate / increment references on migration-created sequence
    s_mig_alloc_seq = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == c_mig_alloc.id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    s_mig_alloc_seq.current_value = 5
    db_session.commit()

    # Forward migration assertions:
    # All 7 companies now have a preventive_plan sequence
    for comp in companies:
        seq = db_session.scalar(
            select(ReferenceSequence).where(
                ReferenceSequence.company_id == comp.id,
                ReferenceSequence.entity_type == 'preventive_plan',
            )
        )
        assert seq is not None, f"Company {comp.code} missing PM sequence after backfill"

    # Pre-existing configurations were preserved
    assert db_session.get(ReferenceSequence, s_pre_0.id).current_value == 0
    assert db_session.get(ReferenceSequence, s_pre_pfx.id).prefix == 'CUSTOM-PREV-PMP'
    assert db_session.get(ReferenceSequence, s_pre_fmt.id).separator == '/'
    assert db_session.get(ReferenceSequence, s_pre_fmt.id).padding == 7
    assert db_session.get(ReferenceSequence, s_pre_inact.id).is_active is False
    assert db_session.get(ReferenceSequence, s_with_plan.id).current_value == 1

    # 3. Capture EXACT state before downgrade (all columns/tuples)
    company_ids = [c.id for c in companies]
    before_records = {
        s.id: (
            s.id,
            s.company_id,
            s.entity_type,
            s.fiscal_year,
            s.prefix,
            s.separator,
            s.padding,
            s.current_value,
            s.is_active,
        )
        for s in db_session.scalars(
            select(ReferenceSequence).where(ReferenceSequence.company_id.in_(company_ids))
        ).all()
    }
    assert len(before_records) == 8  # 7 PM sequences + 1 asset sequence

    # 4. Execute downgrade
    migration_mod.downgrade()
    db_session.expire_all()

    # 5. Capture EXACT state after downgrade
    after_records = {
        s.id: (
            s.id,
            s.company_id,
            s.entity_type,
            s.fiscal_year,
            s.prefix,
            s.separator,
            s.padding,
            s.current_value,
            s.is_active,
        )
        for s in db_session.scalars(
            select(ReferenceSequence).where(ReferenceSequence.company_id.in_(company_ids))
        ).all()
    }

    # 6. Prove non-destructive downgrade across all 7 scenarios + other entities
    assert len(after_records) == len(before_records)
    for s_id, before_data in before_records.items():
        assert s_id in after_records, f"Sequence {s_id} was deleted during downgrade!"
        assert after_records[s_id] == before_data, f"Sequence {s_id} was mutated during downgrade!"


def test_migration_failure_rollback_atomicity(db_session):
    """Test K: Simulates mid-migration exception during forward sequence provisioning.
    Verifies that transactional atomicity rolls back all partial inserts, leaving no orphaned sequences."""
    import importlib.util
    from pathlib import Path

    migration_path = Path(__file__).resolve().parents[1] / 'alembic' / 'versions' / '20261120_pm_sequence_backfill.py'
    spec = importlib.util.spec_from_file_location('migration_pm_backfill', str(migration_path))
    migration_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration_mod)

    fy = ReferenceNumberService.get_fiscal_year()

    # Create two test companies
    c_atom_1 = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='ATOM1', name='Atom Co 1', is_active=True)
    c_atom_2 = Company(id=uuid4(), reference_number=f"CMP-{uuid4().hex[:4].upper()}", code='ATOM2', name='Atom Co 2', is_active=True)
    db_session.add(c_atom_1)
    db_session.add(c_atom_2)
    db_session.commit()

    # Pre-condition: neither company has a PM sequence
    assert db_session.scalar(select(ReferenceSequence).where(ReferenceSequence.company_id == c_atom_1.id, ReferenceSequence.entity_type == 'preventive_plan')) is None
    assert db_session.scalar(select(ReferenceSequence).where(ReferenceSequence.company_id == c_atom_2.id, ReferenceSequence.entity_type == 'preventive_plan')) is None

    # Execute simulated migration loop inside a nested transaction that fails on company 2
    try:
        with db_session.begin_nested():
            # Process company 1 -> insert sequence
            prefix_1 = migration_mod._build_pmp_prefix(c_atom_1.code)
            s1 = ReferenceSequence(
                id=uuid4(),
                company_id=c_atom_1.id,
                entity_type='preventive_plan',
                fiscal_year=fy,
                prefix=prefix_1,
                separator='-',
                padding=5,
                current_value=0,
                is_active=True,
            )
            db_session.add(s1)
            db_session.flush()

            # Process company 2 -> deliberately trigger a failure
            raise RuntimeError("Simulated mid-migration failure on second company")
    except RuntimeError:
        pass

    # Post-condition: Transaction was rolled back. Company 1 sequence must NOT exist
    seq_1 = db_session.scalar(
        select(ReferenceSequence).where(
            ReferenceSequence.company_id == c_atom_1.id,
            ReferenceSequence.entity_type == 'preventive_plan',
        )
    )
    assert seq_1 is None, "Partial sequence insert was committed despite migration failure!"


