"""Milestone 1A.1 — Audit Hygiene & Branch/Site-Level RBAC Tests."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select

from app import models
from app.authentication import password_hasher


def _login_as(client, email: str, password: str) -> None:
    res = client.post('/api/v1/auth/login', json={'email': email, 'password': password})
    assert res.status_code == 200, f'Login failed for {email}: {res.text}'
    client.headers['X-CSRF-Token'] = client.cookies['mindzen_csrf']


def _setup_company_with_two_sites(client, suffix: str):
    co = client.post(
        '/api/v1/companies',
        json={'code': f'M1A{suffix}', 'name': f'Milestone 1A Co {suffix}', 'number_prefix': f'M{suffix}'},
    )
    assert co.status_code == 201, co.text
    company_id = co.json()['id']

    cat = client.post(
        f'/api/v1/companies/{company_id}/categories',
        json={'code': f'LAP{suffix}', 'name': 'Laptops'},
    )
    assert cat.status_code == 201, cat.text
    cat_id = cat.json()['id']

    site_a = client.post(
        f'/api/v1/companies/{company_id}/sites',
        json={'code': f'MUM{suffix}', 'name': 'Mumbai Branch'},
    )
    assert site_a.status_code == 201, site_a.text
    site_a_id = site_a.json()['id']

    site_b = client.post(
        f'/api/v1/companies/{company_id}/sites',
        json={'code': f'BLR{suffix}', 'name': 'Bengaluru Branch'},
    )
    assert site_b.status_code == 201, site_b.text
    site_b_id = site_b.json()['id']

    loc_a = client.post(
        f'/api/v1/companies/{company_id}/sites/{site_a_id}/locations',
        json={'code': f'MUM-F1-{suffix}', 'name': 'Mumbai Floor 1'},
    )
    assert loc_a.status_code == 201, loc_a.text
    loc_a_id = loc_a.json()['id']

    loc_b = client.post(
        f'/api/v1/companies/{company_id}/sites/{site_b_id}/locations',
        json={'code': f'BLR-F1-{suffix}', 'name': 'Bengaluru Floor 1'},
    )
    assert loc_b.status_code == 201, loc_b.text
    loc_b_id = loc_b.json()['id']

    asset_a = client.post(
        f'/api/v1/companies/{company_id}/assets',
        json={
            'category_id': cat_id,
            'site_id': site_a_id,
            'asset_number': f'MUM-LAP-{suffix}',
            'serial_number': f'SN-MUM-{suffix}',
            'manufacturer': 'Dell',
            'model': 'Latitude 5440',
            'status': 'in_stock',
        },
    )
    assert asset_a.status_code == 201, asset_a.text

    asset_b = client.post(
        f'/api/v1/companies/{company_id}/assets',
        json={
            'category_id': cat_id,
            'site_id': site_b_id,
            'asset_number': f'BLR-LAP-{suffix}',
            'serial_number': f'SN-BLR-{suffix}',
            'manufacturer': 'Lenovo',
            'model': 'ThinkPad T14',
            'status': 'in_stock',
        },
    )
    assert asset_b.status_code == 201, asset_b.text

    return {
        'company_id': company_id,
        'cat_id': cat_id,
        'site_a_id': site_a_id,
        'site_b_id': site_b_id,
        'loc_a_id': loc_a_id,
        'loc_b_id': loc_b_id,
        'asset_a': asset_a.json(),
        'asset_b': asset_b.json(),
    }


def _create_member(db_session, company_id: str, email: str, password: str, role_code: str) -> str:
    sys_admin = db_session.scalar(select(models.User).where(models.User.email == 'test-admin@example.invalid'))
    role = db_session.scalar(select(models.Role).where(models.Role.code == role_code, models.Role.scope == 'company'))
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
    return str(membership.id)


def test_branch_site_scoping_enforced_server_side_and_audited(client, db_session):
    co1 = _setup_company_with_two_sites(client, '01')
    co2 = _setup_company_with_two_sites(client, '02')

    cid = co1['company_id']
    site_a = co1['site_a_id']
    site_b = co1['site_b_id']
    asset_a = co1['asset_a']
    asset_b = co1['asset_b']

    mum_membership_id = _create_member(
        db_session, cid, 'mumbai.mgr@example.invalid', 'MumbaiMgr!2026', 'asset_manager'
    )

    # Cross-company site injection must be rejected (422)
    bad_scope = client.put(
        f'/api/v1/security/companies/{cid}/members/{mum_membership_id}/sites',
        json={'site_ids': [co2['site_a_id']]},
    )
    assert bad_scope.status_code == 422

    # Assign site_a scope cleanly
    set_scope = client.put(
        f'/api/v1/security/companies/{cid}/members/{mum_membership_id}/sites',
        json={'site_ids': [site_a]},
    )
    assert set_scope.status_code == 200, set_scope.text
    assert set_scope.json()['allowed_site_ids'] == [site_a]

    # Verify CompanyMembershipScope audit event was persisted
    scope_audits = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == UUID(cid),
            models.AuditEvent.entity_type == 'CompanyMembershipScope',
        )
    ).all()
    assert len(scope_audits) >= 1

    # Log in as Mumbai branch manager
    _login_as(client, 'mumbai.mgr@example.invalid', 'MumbaiMgr!2026')

    # 1. Listing assets returns ONLY site_a asset (never site_b)
    listed = client.get(f'/api/v1/companies/{cid}/assets')
    assert listed.status_code == 200
    listed_ids = [item['id'] for item in listed.json()['items']]
    assert asset_a['id'] in listed_ids
    assert asset_b['id'] not in listed_ids

    # 2. Direct query filtering by unauthorised site_b returns 403
    assert client.get(f'/api/v1/companies/{cid}/assets?site_id={site_b}').status_code == 403

    # 3. Direct GET, lookup, PATCH, and assignment list on site_b asset return 403
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_b['id']}").status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/assets/lookup?code={asset_b['asset_number']}").status_code == 403
    assert client.patch(
        f"/api/v1/companies/{cid}/assets/{asset_b['id']}",
        json={'model': 'Unauthorized Edit'},
    ).status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_b['id']}/assignments").status_code == 403

    # 4. Creating an asset in unauthorised site_b returns 403
    assert client.post(
        f'/api/v1/companies/{cid}/assets',
        json={
            'category_id': co1['cat_id'],
            'site_id': site_b,
            'asset_number': 'BLR-UNAUTH-01',
            'serial_number': 'SN-BLR-UNAUTH-01',
            'status': 'in_stock',
        },
    ).status_code == 403

    # 5. Moving site_a asset to unauthorised site_b via PATCH returns 403
    assert client.patch(
        f"/api/v1/companies/{cid}/assets/{asset_a['id']}",
        json={'site_id': site_b},
    ).status_code == 403

    # 6. Authorised read & edit on site_a asset succeed
    assert client.get(f"/api/v1/companies/{cid}/assets/{asset_a['id']}").status_code == 200
    ok_patch = client.patch(
        f"/api/v1/companies/{cid}/assets/{asset_a['id']}",
        json={'notes': 'Verified in Mumbai'},
    )
    assert ok_patch.status_code == 200

    # 7. Asset register report is strictly scoped to site_a; probing site_b returns 403
    rep = client.get(f'/api/v1/companies/{cid}/reports/asset-register')
    assert rep.status_code == 200
    rep_ids = [r['id'] for r in rep.json()]
    assert asset_a['id'] in rep_ids
    assert asset_b['id'] not in rep_ids
    assert client.get(f'/api/v1/companies/{cid}/reports/asset-register?site_id={site_b}').status_code == 403

    # 8. Transfer creation on unauthorised site_b asset returns 403
    assert client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': asset_b['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': site_a,
            'destination_location_id': co1['loc_a_id'],
            'reason': 'Unauthorized transfer',
        },
    ).status_code == 403

    # 9. Cross-company isolation remains intact (Company 2 returns 404)
    assert client.get(f"/api/v1/companies/{co2['company_id']}/assets").status_code == 404

    # 10. Verify authz.scope.denied audit events were recorded
    denied_events = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == UUID(cid),
            models.AuditEvent.action == 'authz.scope.denied',
            models.AuditEvent.outcome == 'denied',
        )
    ).all()
    assert len(denied_events) >= 1


def test_audit_coverage_for_asset_transfers_and_pm_plans(client, db_session):
    co = _setup_company_with_two_sites(client, '03')
    cid = co['company_id']

    # Create a PM plan and verify AuditEvent is emitted automatically via audit.py
    pm = client.post(
        f'/api/v1/companies/{cid}/preventive-plans',
        json={
            'title': 'Quarterly Laptop Health Check',
            'pm_type': 'inspection',
            'recurrence_type': 'quarterly',
            'effective_start_date': '2026-04-01',
        },
    )
    assert pm.status_code == 201, pm.text
    pm_id = pm.json()['id']
    pm_audits = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == UUID(cid),
            models.AuditEvent.entity_type == 'PreventiveMaintenancePlan',
            models.AuditEvent.entity_id == pm_id,
        )
    ).all()
    assert len(pm_audits) >= 1
    assert pm_audits[0].changes is not None

    # Create a Transfer and verify AuditEvent is emitted automatically via audit.py
    trf = client.post(
        f'/api/v1/companies/{cid}/transfers',
        json={
            'asset_id': co['asset_a']['id'],
            'transfer_type': 'inter_site',
            'destination_site_id': co['site_b_id'],
            'destination_location_id': co['loc_b_id'],
            'reason': 'Branch reallocation',
        },
    )
    assert trf.status_code == 201, trf.text
    trf_id = trf.json()['id']
    trf_audits = db_session.scalars(
        select(models.AuditEvent).where(
            models.AuditEvent.company_id == UUID(cid),
            models.AuditEvent.entity_type == 'AssetTransfer',
            models.AuditEvent.entity_id == trf_id,
        )
    ).all()
    assert len(trf_audits) >= 1
    assert trf_audits[0].changes is not None
