"""Milestone 1A.1 — Stage 1 Security Regression Tests.

Covers:
- Workstream A: Transfer security across all 10 lifecycle endpoints, strict both-endpoint
  visibility isolation, and SQL-level pagination accuracy.
- Workstream B: Secondary endpoint site-scope enforcement across assets, organization,
  maintenance, preventive maintenance, verification, reports, dashboard, and alerts.
- Tenant isolation and unassigned (site_id = NULL) exclusion for restricted users.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import select

from app import models
from app.authentication import password_hasher
from app.services import next_asset_lifecycle_seq


def _login_as(client, email: str, password: str) -> None:
    res = client.post('/api/v1/auth/login', json={'email': email, 'password': password})
    assert res.status_code == 200, f'Login failed for {email}: {res.text}'
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']


def _login_admin(client) -> None:
    _login_as(client, 'test-admin@example.invalid', 'Correct-Horse-42!')


def _create_member(
    db_session,
    company_id: str,
    email: str,
    password: str,
    role_code: str = 'company_administrator',
) -> tuple[str, str]:
    sys_admin = db_session.scalar(
        select(models.User).where(models.User.email == 'test-admin@example.invalid')
    )
    role = db_session.scalar(
        select(models.Role).where(models.Role.code == role_code, models.Role.scope == 'company')
    )
    user = models.User(email=email, password_hash=password_hasher.hash(password), is_active=True)
    db_session.add(user)
    db_session.flush()
    membership = models.CompanyMembership(
        company_id=UUID(company_id),
        user_id=user.id,
        role_id=role.id,
        status='active',
        assigned_by_id=sys_admin.id,
    )
    db_session.add(membership)
    db_session.commit()
    return str(membership.id), str(user.id)


def _set_scope(client, company_id: str, membership_id: str, site_ids: list[str]) -> None:
    res = client.put(
        f'/api/v1/security/companies/{company_id}/members/{membership_id}/sites',
        json={'site_ids': site_ids},
    )
    assert res.status_code == 200, res.text


def _setup_three_site_company(client, suffix: str) -> dict:
    co = client.post(
        '/api/v1/companies',
        json={'code': f'S1{suffix}', 'name': f'Stage1 Co {suffix}', 'number_prefix': f'S{suffix}'},
    )
    assert co.status_code == 201, co.text
    cid = co.json()['id']

    cat = client.post(
        f'/api/v1/companies/{cid}/categories',
        json={'code': f'IT{suffix}', 'name': 'IT Equipment'},
    )
    assert cat.status_code == 201, cat.text
    cat_id = cat.json()['id']

    dept = client.post(
        f'/api/v1/companies/{cid}/departments',
        json={'code': f'OPS{suffix}', 'name': 'Operations'},
    )
    assert dept.status_code == 201, dept.text
    dept_id = dept.json()['id']

    sites = {}
    locs = {}
    for code, name in [('A', 'Mumbai'), ('B', 'Bengaluru'), ('C', 'Delhi')]:
        s = client.post(
            f'/api/v1/companies/{cid}/sites',
            json={'code': f'{code}{suffix}', 'name': f'{name} Branch'},
        )
        assert s.status_code == 201, s.text
        sid = s.json()['id']
        sites[code] = sid
        for floor in ('1', '2'):
            loc = client.post(
                f'/api/v1/companies/{cid}/sites/{sid}/locations',
                json={'code': f'{code}F{floor}-{suffix}', 'name': f'{name} Floor {floor}'},
            )
            assert loc.status_code == 201, loc.text
            locs[f'{code}{floor}'] = loc.json()['id']

    def make_asset(tag: str, site_key: str | None, loc_key: str | None) -> dict:
        payload = {
            'category_id': cat_id,
            'asset_number': f'{tag}-{suffix}',
            'serial_number': f'SN-{tag}-{suffix}',
            'manufacturer': 'Dell',
            'model': 'OptiPlex 7010',
            'status': 'in_stock',
        }
        if site_key is not None:
            payload['site_id'] = sites[site_key]
        if loc_key is not None:
            payload['location_id'] = locs[loc_key]
        r = client.post(f'/api/v1/companies/{cid}/assets', json=payload)
        assert r.status_code == 201, r.text
        return r.json()

    return {
        'company_id': cid,
        'cat_id': cat_id,
        'dept_id': dept_id,
        'sites': sites,
        'locs': locs,
        'asset_a1': make_asset('A1', 'A', 'A1'),
        'asset_a2': make_asset('A2', 'A', 'A1'),
        'asset_b1': make_asset('B1', 'B', 'B1'),
        'asset_c1': make_asset('C1', 'C', 'C1'),
        'asset_unassigned': make_asset('UN1', None, None),
    }


# =============================================================================
# Workstream A — Transfer Security Tests
# =============================================================================


def test_transfer_creation_and_lifecycle_site_scope_enforcement(client, db_session):
    """Covers transfer scenarios 1-6, 9, and 10."""
    env = _setup_three_site_company(client, 'T1')
    cid = env['company_id']
    site_a, site_b, site_c = env['sites']['A'], env['sites']['B'], env['sites']['C']
    loc_a1, loc_a2 = env['locs']['A1'], env['locs']['A2']
    loc_b1, loc_c1 = env['locs']['B1'], env['locs']['C1']

    # Create branch-restricted managers:
    # - mgr_a1, mgr_a2: site A only (two users so we can test SoD approval)
    # - mgr_ab1, mgr_ab2: sites A & B
    # - mgr_b: site B only
    # - company_mgr: unrestricted company-wide manager
    m_a1, _ = _create_member(db_session, cid, 'mgr.a1@example.invalid', 'Pass!2026', 'asset_manager')
    m_a2, _ = _create_member(db_session, cid, 'mgr.a2@example.invalid', 'Pass!2026', 'asset_manager')
    m_ab1, _ = _create_member(db_session, cid, 'mgr.ab1@example.invalid', 'Pass!2026', 'asset_manager')
    m_ab2, _ = _create_member(db_session, cid, 'mgr.ab2@example.invalid', 'Pass!2026', 'asset_manager')
    m_b, _ = _create_member(db_session, cid, 'mgr.b@example.invalid', 'Pass!2026', 'asset_manager')
    _create_member(db_session, cid, 'co.wide@example.invalid', 'Pass!2026', 'asset_manager')

    _set_scope(client, cid, m_a1, [site_a])
    _set_scope(client, cid, m_a2, [site_a])
    _set_scope(client, cid, m_ab1, [site_a, site_b])
    _set_scope(client, cid, m_ab2, [site_a, site_b])
    _set_scope(client, cid, m_b, [site_b])

    # Scenario 2: User authorised for source (A) but NOT destination (B) CANNOT create transfer A -> B
    _login_as(client, 'mgr.a1@example.invalid', 'Pass!2026')
    r_src_only = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': env['asset_a1']['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': site_b,
            'destination_location_id': loc_b1,
            'reason': 'Unauthorised destination',
        },
    )
    assert r_src_only.status_code == 403, r_src_only.text

    # Scenario 3: User authorised for destination (B) but NOT source (A) CANNOT create transfer A -> B
    _login_as(client, 'mgr.b@example.invalid', 'Pass!2026')
    r_dst_only = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': env['asset_a1']['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': site_b,
            'destination_location_id': loc_b1,
            'reason': 'Unauthorised source',
        },
    )
    assert r_dst_only.status_code == 403, r_dst_only.text

    # Scenario 4: Cannot transfer another site's asset (or unassigned site_id=NULL asset)
    r_unassigned = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': env['asset_unassigned']['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': site_b,
            'destination_location_id': loc_b1,
            'reason': 'Unassigned source asset',
        },
    )
    assert r_unassigned.status_code == 403, r_unassigned.text

    # Scenario 1: User authorised for BOTH source (A) and destination (B) CAN create valid transfer A -> B
    _login_as(client, 'mgr.ab1@example.invalid', 'Pass!2026')
    r_ok = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': env['asset_a1']['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': site_b,
            'destination_location_id': loc_b1,
            'reason': 'Authorised inter-site move',
        },
    )
    assert r_ok.status_code == 201, r_ok.text
    trf_ab_id = r_ok.json()['id']

    # Scenario 4b: Updating a draft transfer to an unauthorised destination (C) is rejected (403)
    r_bad_patch = client.patch(
        f'/api/v1/companies/{cid}/transfers/{trf_ab_id}',
        json={'destination_site_id': site_c, 'destination_location_id': loc_c1},
    )
    assert r_bad_patch.status_code == 403, r_bad_patch.text

    # Scenario 5 & 6: Restricted user (A only) CANNOT read transfer A -> B (contains unauthorised site B)
    # nor guess its ID, nor mutate it via any lifecycle endpoint!
    _login_as(client, 'mgr.a1@example.invalid', 'Pass!2026')
    assert client.get(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}').status_code == 403
    listed_a = client.get(f'/api/v1/companies/{cid}/transfers')
    assert listed_a.status_code == 200
    assert trf_ab_id not in [t['id'] for t in listed_a.json()]

    # Scenario 9: Unauthorised user (A only) CANNOT update, submit, or cancel A -> B
    assert client.patch(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}', json={'reason': 'Tamper'}).status_code == 403
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/submit', json={}).status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/cancel',
        json={'cancellation_reason': 'Unauthorised cancel'},
    ).status_code == 403

    # Submit as authorised mgr_ab1
    _login_as(client, 'mgr.ab1@example.invalid', 'Pass!2026')
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/submit', json={}).status_code == 200

    # Unauthorised user (A only) CANNOT approve or reject pending transfer A -> B
    _login_as(client, 'mgr.a2@example.invalid', 'Pass!2026')
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/approve', json={}).status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/reject',
        json={'rejection_reason': 'Unauthorised reject'},
    ).status_code == 403

    # Approve as authorised mgr_ab2 (satisfies SoD + both-endpoint scope)
    _login_as(client, 'mgr.ab2@example.invalid', 'Pass!2026')
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/approve', json={}).status_code == 200

    # Unauthorised user (A only) CANNOT dispatch approved transfer A -> B
    _login_as(client, 'mgr.a1@example.invalid', 'Pass!2026')
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/dispatch', json={}).status_code == 403

    # Dispatch as authorised mgr_ab1
    _login_as(client, 'mgr.ab1@example.invalid', 'Pass!2026')
    assert client.post(f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/dispatch', json={}).status_code == 200

    # Unauthorised user (B only) CANNOT receive dispatched transfer A -> B (does not have scope for source A)
    _login_as(client, 'mgr.b@example.invalid', 'Pass!2026')
    assert client.post(
        f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/receive',
        json={'received_condition': 'good', 'is_returned_to_source': False},
    ).status_code == 403

    # Receive as authorised mgr_ab2 -> succeeds
    _login_as(client, 'mgr.ab2@example.invalid', 'Pass!2026')
    r_recv = client.post(
        f'/api/v1/companies/{cid}/transfers/{trf_ab_id}/receive',
        json={'received_condition': 'good', 'is_returned_to_source': False},
    )
    assert r_recv.status_code == 200, r_recv.text
    assert r_recv.json()['status'] == 'completed'

    # Within-site relocation on site A by mgr_a1 -> mgr_a2 succeeds end-to-end
    _login_as(client, 'mgr.a1@example.invalid', 'Pass!2026')
    r_reloc = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': env['asset_a2']['id'],
            'transfer_type': 'relocation',
            'destination_site_id': site_a,
            'destination_location_id': loc_a2,
            'reason': 'Floor move within Mumbai',
        },
    )
    assert r_reloc.status_code == 201, r_reloc.text
    reloc_id = r_reloc.json()['id']
    assert client.get(f'/api/v1/companies/{cid}/transfers/{reloc_id}').status_code == 200

    # Scenario 10: Company-wide user (empty scope) retains full visibility of both transfers
    _login_as(client, 'co.wide@example.invalid', 'Pass!2026')
    all_trf = client.get(f'/api/v1/companies/{cid}/transfers')
    assert all_trf.status_code == 200
    all_ids = {t['id'] for t in all_trf.json()}
    assert {trf_ab_id, reloc_id}.issubset(all_ids)


def test_transfer_list_sql_pagination_and_filter_isolation(client, db_session):
    """Covers transfer scenarios 7 & 8: SQL-level pagination boundaries after site-scope filtering."""
    env = _setup_three_site_company(client, 'T2')
    cid = env['company_id']
    site_a, site_b = env['sites']['A'], env['sites']['B']
    loc_a1, loc_a2 = env['locs']['A1'], env['locs']['A2']
    loc_b1, loc_b2 = env['locs']['B1'], env['locs']['B2']

    m_a, _ = _create_member(db_session, cid, 'page.a@example.invalid', 'Pass!2026', 'asset_manager')
    _set_scope(client, cid, m_a, [site_a])

    # Create 3 Site A relocations and 3 Site B relocations (interleaved) as admin
    _login_admin(client)
    site_a_trf_ids = []
    site_b_trf_ids = []
    for i in range(3):
        a_asset = client.post(
            f'/api/v1/companies/{cid}/assets',
            json={
                'category_id': env['cat_id'],
                'site_id': site_a,
                'location_id': loc_a1,
                'asset_number': f'PAG-A-{i}',
                'status': 'in_stock',
            },
        ).json()
        b_asset = client.post(
            f'/api/v1/companies/{cid}/assets',
            json={
                'category_id': env['cat_id'],
                'site_id': site_b,
                'location_id': loc_b1,
                'asset_number': f'PAG-B-{i}',
                'status': 'in_stock',
            },
        ).json()
        ta = client.post(
            f'/api/v1/companies/{cid}/transfers',
            json={
                'asset_id': a_asset['id'],
                'transfer_type': 'relocation',
                'destination_site_id': site_a,
                'destination_location_id': loc_a2,
                'reason': f'Site A move {i}',
            },
        )
        assert ta.status_code == 201, ta.text
        site_a_trf_ids.append(ta.json()['id'])

        tb = client.post(
            f'/api/v1/companies/{cid}/transfers',
            json={
                'asset_id': b_asset['id'],
                'transfer_type': 'relocation',
                'destination_site_id': site_b,
                'destination_location_id': loc_b2,
                'reason': f'Site B move {i}',
            },
        )
        assert tb.status_code == 201, tb.text
        site_b_trf_ids.append(tb.json()['id'])

    # Query paginated transfers as site-A-only user (limit=2)
    _login_as(client, 'page.a@example.invalid', 'Pass!2026')
    p1 = client.get(f'/api/v1/companies/{cid}/transfers?limit=2&offset=0')
    p2 = client.get(f'/api/v1/companies/{cid}/transfers?limit=2&offset=2')
    assert p1.status_code == 200 and p2.status_code == 200
    # SQL-level filtering must yield full page of 2 on page 1 and remaining 1 on page 2
    assert len(p1.json()) == 2
    assert len(p2.json()) == 1
    returned_ids = {t['id'] for t in p1.json()} | {t['id'] for t in p2.json()}
    assert returned_ids == set(site_a_trf_ids)
    assert returned_ids.isdisjoint(set(site_b_trf_ids))

    # Querying by unauthorised source_site_id or destination_site_id returns 403
    assert client.get(f'/api/v1/companies/{cid}/transfers?source_site_id={site_b}').status_code == 403
    assert client.get(f'/api/v1/companies/{cid}/transfers?destination_site_id={site_b}').status_code == 403


# =============================================================================
# Workstream B — Secondary Endpoint Site-Scope Enforcement Tests
# =============================================================================


def test_secondary_endpoints_maintenance_pm_and_contracts_site_scope(client, db_session):
    """Covers maintenance requests, service contracts, PM plans/assets/schedules/work orders/checklists."""
    env = _setup_three_site_company(client, 'M1')
    cid = env['company_id']
    site_a, site_b = env['sites']['A'], env['sites']['B']
    asset_a = env['asset_a1']
    asset_b = env['asset_b1']

    m_a, _ = _create_member(db_session, cid, 'maint.a@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid, m_a, [site_a])

    _login_admin(client)
    today = date.today()

    # Service contracts on asset_a and asset_b
    sc_a = client.post(
        f"/api/v1/companies/{cid}/assets/{asset_a['id']}/service-contracts",
        json={
            'contract_type': 'warranty',
            'provider_name': 'Dell India',
            'reference_number': 'WAR-A-01',
            'start_date': (today - timedelta(days=10)).isoformat(),
            'end_date': (today + timedelta(days=15)).isoformat(),
        },
    )
    assert sc_a.status_code == 201, sc_a.text
    sc_b = client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/service-contracts",
        json={
            'contract_type': 'warranty',
            'provider_name': 'Dell India',
            'reference_number': 'WAR-B-01',
            'start_date': (today - timedelta(days=10)).isoformat(),
            'end_date': (today + timedelta(days=15)).isoformat(),
        },
    )
    assert sc_b.status_code == 201, sc_b.text

    # Maintenance requests on asset_a and asset_b
    mr_a = client.post(
        f'/api/v1/companies/{cid}/maintenance-requests',
        json={
            'asset_id': asset_a['id'],
            'title': 'Mumbai Fan Noise',
            'issue_description': 'Loud cooling fan',
            'priority': 'normal',
            'reported_date': today.isoformat(),
        },
    )
    assert mr_a.status_code == 201, mr_a.text
    mr_b = client.post(
        f'/api/v1/companies/{cid}/maintenance-requests',
        json={
            'asset_id': asset_b['id'],
            'title': 'Bengaluru Screen Flicker',
            'issue_description': 'Display issue',
            'priority': 'high',
            'reported_date': today.isoformat(),
        },
    )
    assert mr_b.status_code == 201, mr_b.text

    # Preventive maintenance plan with both asset_a and asset_b + checklist item
    pm = client.post(
        f'/api/v1/companies/{cid}/preventive-plans',
        json={
            'title': 'Monthly Hardware Check',
            'maintenance_type': 'inspection',
            'recurrence_type': 'monthly',
            'effective_start_date': today.isoformat(),
            'asset_ids': [asset_a['id'], asset_b['id']],
            'checklist_items': [
                {'item_description': 'Inspect power supply', 'response_type': 'pass_fail', 'is_critical': True}
            ],
        },
    )
    assert pm.status_code == 201, pm.text
    plan_id = pm.json()['id']

    # Switch to site-A-restricted manager
    _login_as(client, 'maint.a@example.invalid', 'Pass!2026')

    # 1. Service contracts: allowed on asset_a, 403 on asset_b & cancel sc_b
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_a['id']}/service-contracts").status_code == 200
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_b['id']}/service-contracts").status_code == 403
    assert client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/service-contracts",
        json={
            'contract_type': 'amc',
            'provider_name': 'Unauth',
            'start_date': today.isoformat(),
            'end_date': (today + timedelta(days=30)).isoformat(),
        },
    ).status_code == 403
    assert client.patch(f"/api/v1/companies/{cid}/service-contracts/{sc_b.json()['id']}/cancel").status_code == 403

    # 2. Maintenance requests: list returns ONLY mr_a; create/update on site_b returns 403
    mr_list = client.get(f'/api/v1/companies/{cid}/maintenance-requests')
    assert mr_list.status_code == 200
    mr_ids = [m['id'] for m in mr_list.json()]
    assert mr_a.json()['id'] in mr_ids
    assert mr_b.json()['id'] not in mr_ids

    assert client.post(
        f'/api/v1/companies/{cid}/maintenance-requests',
        json={
            'asset_id': asset_b['id'],
            'title': 'Unauthorised ticket',
            'issue_description': 'Should fail',
            'priority': 'low',
            'reported_date': today.isoformat(),
        },
    ).status_code == 403
    assert client.patch(
        f"/api/v1/companies/{cid}/maintenance-requests/{mr_b.json()['id']}",
        json={'status': 'in_progress'},
    ).status_code == 403
    assert client.patch(
        f"/api/v1/companies/{cid}/maintenance-requests/{mr_a.json()['id']}",
        json={'status': 'in_progress'},
    ).status_code == 200

    # 3. Preventive plans, plan assets, schedules, work-order generation
    plan_detail = client.get(f'/api/v1/companies/{cid}/preventive-plans/{plan_id}')
    assert plan_detail.status_code == 200
    assert plan_detail.json()['asset_count'] == 1  # Only site A asset counted

    plan_assets = client.get(f'/api/v1/companies/{cid}/preventive-plans/{plan_id}/assets')
    assert plan_assets.status_code == 200
    assert [a['asset_id'] for a in plan_assets.json()] == [asset_a['id']]

    assert client.post(
        f'/api/v1/companies/{cid}/preventive-plans/{plan_id}/assets',
        json={'asset_ids': [env['asset_c1']['id']]},
    ).status_code == 403
    assert client.delete(f"/api/v1/companies/{cid}/preventive-plans/{plan_id}/assets/{asset_b['id']}").status_code == 403

    schedules = client.get(f'/api/v1/companies/{cid}/preventive-schedules')
    assert schedules.status_code == 200
    assert all(s['asset_id'] == asset_a['id'] for s in schedules.json())

    # Create preventive work orders & checklist items for site A and site B to verify
    # work-order listing, checklist read, and checklist respond site-scope enforcement
    # (note: generate-work-orders hits pre-existing Stage 2 audit.py PreventiveMaintenanceSchedule
    # field-name defect 'maintenance_request_id', deferred to Stage 2 per scope boundaries).
    sys_admin = db_session.scalar(
        select(models.User).where(models.User.email == 'test-admin@example.invalid')
    )
    asset_a_obj = db_session.get(models.Asset, UUID(asset_a['id']))
    asset_b_obj = db_session.get(models.Asset, UUID(asset_b['id']))
    wo_a = models.MaintenanceRequest(
        company_id=UUID(cid),
        asset_id=UUID(asset_a['id']),
        requester_id=sys_admin.id,
        work_order_number='MWO-STAGE1-A1',
        origin='preventive',
        preventive_plan_id=UUID(plan_id),
        title='PM Work Order Site A',
        issue_description='Scheduled check site A',
        priority='normal',
        status='open',
        reported_date=today,
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_a_obj),
    )
    wo_b = models.MaintenanceRequest(
        company_id=UUID(cid),
        asset_id=UUID(asset_b['id']),
        requester_id=sys_admin.id,
        work_order_number='MWO-STAGE1-B1',
        origin='preventive',
        preventive_plan_id=UUID(plan_id),
        title='PM Work Order Site B',
        issue_description='Scheduled check site B',
        priority='normal',
        status='open',
        reported_date=today,
        lifecycle_seq=next_asset_lifecycle_seq(db_session, asset_b_obj),
    )
    db_session.add_all([wo_a, wo_b])
    db_session.flush()
    chk_a = models.MaintenanceChecklistItem(
        company_id=UUID(cid),
        work_order_id=wo_a.id,
        item_description='Inspect power supply A',
        response_type='pass_fail',
        is_critical=True,
        display_order=1,
        is_completed=False,
    )
    chk_b = models.MaintenanceChecklistItem(
        company_id=UUID(cid),
        work_order_id=wo_b.id,
        item_description='Inspect power supply B',
        response_type='pass_fail',
        is_critical=True,
        display_order=1,
        is_completed=False,
    )
    db_session.add_all([chk_a, chk_b])
    db_session.commit()
    wo_a_id, wo_b_id = str(wo_a.id), str(wo_b.id)
    chk_a_id, chk_b_id = str(chk_a.id), str(chk_b.id)

    _login_as(client, 'maint.a@example.invalid', 'Pass!2026')
    wos_a = client.get(f'/api/v1/companies/{cid}/work-orders')
    assert wos_a.status_code == 200
    wo_ids_a = [w['id'] for w in wos_a.json()]
    assert wo_a_id in wo_ids_a
    assert wo_b_id not in wo_ids_a

    # Authorised checklist read & respond on site A work order succeed
    assert client.get(f'/api/v1/companies/{cid}/work-orders/{wo_a_id}/checklist').status_code == 200
    assert client.post(
        f'/api/v1/companies/{cid}/work-orders/{wo_a_id}/checklist/{chk_a_id}/respond',
        json={'response_value': 'pass'},
    ).status_code == 200

    # Unauthorised checklist read & respond on site B work order return 403
    assert client.get(f'/api/v1/companies/{cid}/work-orders/{wo_b_id}/checklist').status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/work-orders/{wo_b_id}/checklist/{chk_b_id}/respond',
        json={'response_value': 'pass'},
    ).status_code == 403


def test_secondary_endpoints_verification_reports_dashboard_alerts_and_org(client, db_session):
    """Covers verification campaigns/discrepancies, reports, dashboard, alerts, org sites, and asset sub-routes."""
    env = _setup_three_site_company(client, 'V1')
    cid = env['company_id']
    site_a, site_b = env['sites']['A'], env['sites']['B']
    loc_a1, loc_b1 = env['locs']['A1'], env['locs']['B1']
    asset_a = env['asset_a1']
    asset_b = env['asset_b1']

    m_a, user_a_id = _create_member(db_session, cid, 'verif.a@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid, m_a, [site_a])

    _login_admin(client)
    today = date.today()

    # Assign asset_a and asset_b so allocation report has rows for both sites
    asg_a = client.post(
        f"/api/v1/companies/{cid}/assets/{asset_a['id']}/assignments",
        json={'recipient_id': user_a_id, 'effective_date': today.isoformat(), 'location_id': loc_a1},
    )
    assert asg_a.status_code == 201, asg_a.text
    asg_b = client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/assignments",
        json={'recipient_id': user_a_id, 'effective_date': today.isoformat(), 'location_id': loc_b1},
    )
    assert asg_b.status_code == 201, asg_b.text
    asg_b_id = asg_b.json()['id']

    # Create expiring warranty contracts on both assets & sync alerts
    for ast, ref in [(asset_a, 'WAR-VA'), (asset_b, 'WAR-VB')]:
        r = client.post(
            f"/api/v1/companies/{cid}/assets/{ast['id']}/service-contracts",
            json={
                'contract_type': 'warranty',
                'provider_name': 'OEM',
                'reference_number': ref,
                'start_date': (today - timedelta(days=30)).isoformat(),
                'end_date': (today + timedelta(days=10)).isoformat(),
            },
        )
        assert r.status_code == 201, r.text

    sync_res = client.post(f'/api/v1/companies/{cid}/alerts/sync')
    assert sync_res.status_code == 200
    all_alerts = client.get(f'/api/v1/companies/{cid}/alerts').json()
    alert_a = next(a for a in all_alerts if a['asset_id'] == asset_a['id'])
    alert_b = next(a for a in all_alerts if a['asset_id'] == asset_b['id'])

    # Create 3 verification campaigns: site A only, site B only, and company-wide (unscoped)
    camp_a = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={
            'name': 'Mumbai Audit',
            'start_date': today.isoformat(),
            'end_date': (today + timedelta(days=10)).isoformat(),
            'scope_location_ids': [loc_a1],
        },
    ).json()
    camp_b = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={
            'name': 'Bengaluru Audit',
            'start_date': today.isoformat(),
            'end_date': (today + timedelta(days=10)).isoformat(),
            'scope_location_ids': [loc_b1],
        },
    ).json()
    camp_all = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={
            'name': 'Company-Wide Audit',
            'start_date': today.isoformat(),
            'end_date': (today + timedelta(days=10)).isoformat(),
        },
    ).json()

    # Start camp_a and camp_b and record a missing observation (creates discrepancy) in each
    for camp in (camp_a, camp_b):
        st = client.post(
            f"/api/v1/companies/{cid}/verification-campaigns/{camp['id']}/status",
            json={'status': 'in_progress'},
        )
        assert st.status_code == 200, st.text
        exp = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp['id']}/expected-assets").json()
        assert len(exp) >= 1
        obs = client.post(
            f"/api/v1/companies/{cid}/verification-campaigns/{camp['id']}/expected-assets/{exp[0]['id']}/observations",
            json={'is_found': False, 'observed_condition': 'good'},
        )
        assert obs.status_code == 201, obs.text

    # Switch to site-A-restricted manager
    _login_as(client, 'verif.a@example.invalid', 'Pass!2026')

    # 1. Organization sites & locations isolation
    sites_resp = client.get(f'/api/v1/companies/{cid}/sites')
    assert sites_resp.status_code == 200
    assert [s['id'] for s in sites_resp.json()] == [site_a]
    assert client.get(f'/api/v1/companies/{cid}/sites/{site_b}/locations').status_code == 403
    assert client.patch(f'/api/v1/companies/{cid}/sites/{site_b}', json={'name': 'Tamper'}).status_code == 403

    # 2. Asset secondary endpoints: handover, return, transfer, usages, history on site_b asset return 403
    assert client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/assignments/{asg_b_id}/handover",
        json={'handover_date': today.isoformat(), 'condition': 'good'},
    ).status_code == 403
    assert client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/assignments/{asg_b_id}/return",
        json={'return_date': today.isoformat(), 'condition': 'good', 'next_asset_status': 'in_stock'},
    ).status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_b['id']}/usages").status_code == 403
    assert client.post(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}/usages",
        json={'department_id': env['dept_id'], 'purpose': 'Unauth'},
    ).status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_b['id']}/history").status_code == 403
    # Creating assignment on site_a asset pointing to site_b location returns 403
    assert client.post(
        f"/api/v1/companies/{cid}/assets/{env['asset_a2']['id']}/assignments",
        json={'recipient_id': user_a_id, 'effective_date': today.isoformat(), 'location_id': loc_b1},
    ).status_code == 403

    # 3. Verification campaigns: list shows ONLY camp_a; detail/discrepancies/dashboard on camp_b & camp_all return 403
    vc_list = client.get(f'/api/v1/companies/{cid}/verification-campaigns')
    assert vc_list.status_code == 200
    assert [c['id'] for c in vc_list.json()] == [camp_a['id']]

    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp_a['id']}").status_code == 200
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp_b['id']}").status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp_all['id']}").status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp_b['id']}/discrepancies").status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{camp_b['id']}/dashboard").status_code == 403

    # Restricted user cannot create unscoped or site_b campaign
    assert client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'Bad Unscoped', 'start_date': today.isoformat(), 'end_date': today.isoformat()},
    ).status_code == 403
    assert client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={
            'name': 'Bad Site B',
            'start_date': today.isoformat(),
            'end_date': today.isoformat(),
            'scope_location_ids': [loc_b1],
        },
    ).status_code == 403

    # 4. Operational Reports & Dashboard
    dash = client.get(f'/api/v1/companies/{cid}/dashboard')
    assert dash.status_code == 200
    dash_data = dash.json()
    # Only asset_a1 and asset_a2 belong to site_a; asset_b1, asset_c1, asset_unassigned excluded!
    assert dash_data['total_assets'] == 2
    assert [s['site_id'] for s in dash_data['assets_by_site']] == [site_a]
    assert [c['asset_id'] for c in dash_data['expiring_contracts']] == [asset_a['id']]
    assert dash_data['recent_activity'] == []

    alloc_rep = client.get(f'/api/v1/companies/{cid}/reports/asset-allocation')
    assert alloc_rep.status_code == 200
    assert [r['asset_id'] for r in alloc_rep.json()] == [asset_a['id']]
    assert client.get(f'/api/v1/companies/{cid}/reports/asset-allocation?site_id={site_b}').status_code == 403

    war_rep = client.get(f'/api/v1/companies/{cid}/reports/warranty-expiry')
    assert war_rep.status_code == 200
    assert [r['asset_id'] for r in war_rep.json()] == [asset_a['id']]

    vc_rep = client.get(f'/api/v1/companies/{cid}/reports/verification-campaigns')
    assert vc_rep.status_code == 200
    assert [r['campaign_id'] for r in vc_rep.json()] == [camp_a['id']]

    vd_rep = client.get(f'/api/v1/companies/{cid}/reports/verification-discrepancies')
    assert vd_rep.status_code == 200
    assert all(r['campaign_reference'] == camp_a['campaign_reference'] for r in vd_rep.json())
    assert len(vd_rep.json()) == 1

    # 5. Alerts isolation
    alerts_a = client.get(f'/api/v1/companies/{cid}/alerts')
    assert alerts_a.status_code == 200
    alert_ids_a = [a['id'] for a in alerts_a.json()]
    assert alert_a['id'] in alert_ids_a
    assert alert_b['id'] not in alert_ids_a

    alert_sum = client.get(f'/api/v1/companies/{cid}/alerts/summary')
    assert alert_sum.status_code == 200
    assert alert_sum.json()['total_open'] == 1

    assert client.post(
        f"/api/v1/companies/{cid}/alerts/{alert_b['id']}/acknowledge",
        json={'notes': 'Unauthorised ack'},
    ).status_code == 403
    assert client.post(
        f"/api/v1/companies/{cid}/alerts/{alert_a['id']}/acknowledge",
        json={'notes': 'Authorised ack'},
    ).status_code == 200


def test_cross_company_and_unassigned_site_isolation(client, db_session):
    """Covers tenant isolation + unassigned (site_id = NULL) exclusion for restricted users."""
    co1 = _setup_three_site_company(client, 'X1')
    co2 = _setup_three_site_company(client, 'X2')

    m_a, _ = _create_member(db_session, co1['company_id'], 'iso.a@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, co1['company_id'], m_a, [co1['sites']['A']])

    _login_as(client, 'iso.a@example.invalid', 'Pass!2026')

    # Cross-company endpoints return 404
    assert client.get(f"/api/v1/companies/{co2['company_id']}/assets").status_code == 404
    assert client.get(f"/api/v1/companies/{co2['company_id']}/transfers").status_code == 404
    assert client.get(f"/api/v1/companies/{co2['company_id']}/dashboard").status_code == 404

    # Valid company_id + cross-company site_id returns 403
    assert client.get(f"/api/v1/companies/{co1['company_id']}/assets?site_id={co2['sites']['A']}").status_code == 403
    assert client.get(f"/api/v1/companies/{co1['company_id']}/transfers?source_site_id={co2['sites']['A']}").status_code == 403

    # Unassigned (site_id = NULL) asset is excluded from lists and 403 on direct access
    assets = client.get(f"/api/v1/companies/{co1['company_id']}/assets").json()['items']
    assert co1['asset_unassigned']['id'] not in [a['id'] for a in assets]
    assert client.get(f"/api/v1/companies/{co1['company_id']}/assets/{co1['asset_unassigned']['id']}").status_code == 403
