"""Milestone 1A.1 — Stage 1 Focused Corrective Revision Security Tests.

Covers:
- Workstream A: SQL-level filtering & grouped aggregation for verification reports
  (`/reports/verification-campaigns` and `/reports/verification-discrepancies`).
- Workstream B: Direct positive, negative, cross-tenant, ID-probing, and DB-state-invariance
  tests for verification campaign scope update, expected-assets preview, unregistered asset
  listing & registration, discrepancy resolution, and location_mismatch master updates.
- Workstream C: Asset site/location change validation across all positive and negative paths.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from sqlalchemy import func, select, text

from app import models
from app.security import apply_campaign_site_scope
from tests.test_milestone_1a_1_stage1_security import (
    _create_member,
    _login_admin,
    _login_as,
    _set_scope,
    _setup_three_site_company,
)


# =============================================================================
# Workstream A — SQL-Level Verification Report Filtering & Aggregation Tests
# =============================================================================


def test_verification_reports_sql_level_site_scope_and_aggregation(client, db_session):
    """Proves SQL-level campaign/discrepancy filtering, accurate counts, CSV scoping & tenant isolation."""
    co1 = _setup_three_site_company(client, 'WA1')
    co2 = _setup_three_site_company(client, 'WA2')
    cid = co1['company_id']
    cid2 = co2['company_id']
    site_a = co1['sites']['A']
    loc_a1, loc_b1 = co1['locs']['A1'], co1['locs']['B1']

    # Create a Site A restricted user and a company-wide user
    m_a, _ = _create_member(db_session, cid, 'wa.sitea@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid, m_a, [site_a])
    _create_member(db_session, cid, 'wa.wide@example.invalid', 'Pass!2026', 'company_administrator')

    _login_admin(client)
    today = date.today()
    end = (today + timedelta(days=10)).isoformat()

    # Create 4 campaigns in Company 1:
    # 1) Site A only, 2) Site B only, 3) Mixed Site A + Site B, 4) Company-wide (scope_location_ids=None)
    camp_a = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WA Site A Only', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1]},
    ).json()
    camp_b = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WA Site B Only', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_b1]},
    ).json()
    camp_mixed = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WA Mixed A+B', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1, loc_b1]},
    ).json()
    camp_wide = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WA Company Wide', 'start_date': today.isoformat(), 'end_date': end},
    ).json()

    # Start camp_a, camp_b, camp_mixed and record missing observations + unregistered assets
    for camp, unreg_site, unreg_loc in [
        (camp_a, site_a, loc_a1),
        (camp_b, co1['sites']['B'], loc_b1),
        (camp_mixed, co1['sites']['B'], loc_b1),
    ]:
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
        unreg = client.post(
            f"/api/v1/companies/{cid}/verification-campaigns/{camp['id']}/unregistered-assets",
            json={
                'description': f"Unreg in {camp['name']}",
                'category_id': co1['cat_id'],
                'site_id': unreg_site,
                'location_id': unreg_loc,
            },
        )
        assert unreg.status_code == 201, unreg.text

    # 1. Company-wide user receives all 4 campaigns and all discrepancies
    _login_as(client, 'wa.wide@example.invalid', 'Pass!2026')
    wide_camps = client.get(f'/api/v1/companies/{cid}/reports/verification-campaigns')
    assert wide_camps.status_code == 200
    assert {c['campaign_id'] for c in wide_camps.json()} == {
        camp_a['id'], camp_b['id'], camp_mixed['id'], camp_wide['id']
    }
    wide_discs = client.get(f'/api/v1/companies/{cid}/reports/verification-discrepancies')
    assert wide_discs.status_code == 200
    assert len(wide_discs.json()) == 6  # 2 discrepancies (1 missing + 1 unregistered) x 3 started campaigns

    # 2. Site A restricted user receives ONLY camp_a (Site B, Mixed A+B, and Company-Wide excluded in SQL)
    _login_as(client, 'wa.sitea@example.invalid', 'Pass!2026')
    a_camps_resp = client.get(f'/api/v1/companies/{cid}/reports/verification-campaigns')
    assert a_camps_resp.status_code == 200
    a_camps = a_camps_resp.json()
    assert len(a_camps) == 1
    assert a_camps[0]['campaign_id'] == camp_a['id']
    # Site B records do not affect Site A counts or totals
    assert a_camps[0]['total_expected'] == 2  # asset_a1, asset_a2 at loc_a1
    assert a_camps[0]['total_verified'] == 1
    assert a_camps[0]['total_missing'] == 1
    assert a_camps[0]['discrepancy_count'] == 2  # 1 missing + 1 unregistered in Site A
    assert a_camps[0]['unregistered_count'] == 1

    # CSV export also excludes Site B / Mixed / Company-Wide
    a_csv = client.get(f'/api/v1/companies/{cid}/reports/verification-campaigns?format=csv')
    assert a_csv.status_code == 200
    assert 'WA Site A Only' in a_csv.text
    assert 'WA Site B Only' not in a_csv.text
    assert 'WA Mixed A+B' not in a_csv.text
    assert 'WA Company Wide' not in a_csv.text

    # 3. Discrepancies report returns ONLY Site A discrepancies; probing Site B campaign_id returns empty
    a_discs = client.get(f'/api/v1/companies/{cid}/reports/verification-discrepancies')
    assert a_discs.status_code == 200
    assert len(a_discs.json()) == 2
    assert all(d['campaign_reference'] == camp_a['campaign_reference'] for d in a_discs.json())

    probe_b = client.get(f"/api/v1/companies/{cid}/reports/verification-discrepancies?campaign_id={camp_b['id']}")
    assert probe_b.status_code == 200
    assert probe_b.json() == []

    probe_mixed = client.get(f"/api/v1/companies/{cid}/reports/verification-discrepancies?campaign_id={camp_mixed['id']}")
    assert probe_mixed.status_code == 200
    assert probe_mixed.json() == []

    # 4. Cross-tenant isolation remains intact (Company 2 returns 404)
    assert client.get(f'/api/v1/companies/{cid2}/reports/verification-campaigns').status_code == 404
    assert client.get(f'/api/v1/companies/{cid2}/reports/verification-discrepancies').status_code == 404


# =============================================================================
# Workstream B — Direct Verification Endpoint Coverage & State Invariance Tests
# =============================================================================


def test_verification_endpoints_full_positive_negative_and_state_invariance(client, db_session):
    """Exercises campaign scope update, preview, unregistered list/register, discrepancy resolve & location_mismatch."""
    co1 = _setup_three_site_company(client, 'WB1')
    co2 = _setup_three_site_company(client, 'WB2')
    cid, cid2 = co1['company_id'], co2['company_id']
    site_a, site_b = co1['sites']['A'], co1['sites']['B']
    loc_a1, loc_a2, loc_b1 = co1['locs']['A1'], co1['locs']['A2'], co1['locs']['B1']

    m_a, _ = _create_member(db_session, cid, 'wb.sitea@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid, m_a, [site_a])

    _login_admin(client)
    today = date.today()
    end = (today + timedelta(days=10)).isoformat()

    # Draft campaigns for Site A, Site B, and Company 2
    draft_a = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WB Draft A', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1]},
    ).json()
    draft_b = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'WB Draft B', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_b1]},
    ).json()
    draft_co2 = client.post(
        f'/api/v1/companies/{cid2}/verification-campaigns',
        json={'name': 'WB Co2 Draft', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [co2['locs']['A1']]},
    ).json()

    # ------------------------------------------------------------------
    # 1. Campaign scope update (PATCH /verification-campaigns/{id})
    # ------------------------------------------------------------------
    _login_as(client, 'wb.sitea@example.invalid', 'Pass!2026')
    # Positive: update Site A campaign scope from [loc_a1] -> [loc_a1, loc_a2]
    upd_ok = client.patch(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}",
        json={'scope_location_ids': [loc_a1, loc_a2]},
    )
    assert upd_ok.status_code == 200, upd_ok.text
    assert set(upd_ok.json()['scope_location_ids']) == {loc_a1, loc_a2}

    # Negative: adding Site B location to Site A campaign -> 403 & DB unchanged
    upd_bad_loc = client.patch(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}",
        json={'scope_location_ids': [loc_a1, loc_b1]},
    )
    assert upd_bad_loc.status_code == 403
    # Negative: clearing scope_location_ids to widen to company-wide -> 403 & DB unchanged
    upd_clear = client.patch(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}",
        json={'scope_location_ids': []},
    )
    assert upd_clear.status_code == 403
    db_session.expire_all()
    c_a_db = db_session.get(models.VerificationCampaign, UUID(draft_a['id']))
    assert set(c_a_db.scope_location_ids) == {loc_a1, loc_a2}

    # Negative: updating Site B campaign -> 403 & DB unchanged; Company 2 -> 404
    assert client.patch(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}",
        json={'name': 'Tampered B'},
    ).status_code == 403
    assert client.patch(
        f"/api/v1/companies/{cid2}/verification-campaigns/{draft_co2['id']}",
        json={'name': 'Tampered Co2'},
    ).status_code == 404
    db_session.expire_all()
    assert db_session.get(models.VerificationCampaign, UUID(draft_b['id'])).name == 'WB Draft B'

    # ------------------------------------------------------------------
    # 2. Expected-assets preview (GET .../expected-assets-preview)
    # ------------------------------------------------------------------
    prev_a = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/expected-assets-preview")
    assert prev_a.status_code == 200
    assert {a['asset_id'] for a in prev_a.json()} == {co1['asset_a1']['id'], co1['asset_a2']['id']}
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/expected-assets-preview").status_code == 403
    assert client.get(f"/api/v1/companies/{cid2}/verification-campaigns/{draft_co2['id']}/expected-assets-preview").status_code == 404

    # Start both draft_a (as Site A user) and draft_b (as admin)
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/status",
        json={'status': 'in_progress'},
    ).status_code == 200
    _login_admin(client)
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/status",
        json={'status': 'in_progress'},
    ).status_code == 200

    # Admin records an unregistered asset and a missing discrepancy in Site B campaign
    unreg_b = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/unregistered-assets",
        json={'description': 'Unreg B Laptop', 'category_id': co1['cat_id'], 'site_id': site_b, 'location_id': loc_b1},
    ).json()
    exp_b = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/expected-assets").json()
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/expected-assets/{exp_b[0]['id']}/observations",
        json={'is_found': False, 'observed_condition': 'good'},
    ).status_code == 201
    discs_b = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/discrepancies").json()
    disc_b_missing = next(d for d in discs_b if d['discrepancy_type'] == 'missing')

    # ------------------------------------------------------------------
    # 3 & 4. Unregistered asset listing & registration
    # ------------------------------------------------------------------
    _login_as(client, 'wb.sitea@example.invalid', 'Pass!2026')
    # Positive: record & list unregistered asset in Site A
    unreg_a = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/unregistered-assets",
        json={'description': 'Unreg A Monitor', 'category_id': co1['cat_id'], 'site_id': site_a, 'location_id': loc_a1},
    )
    assert unreg_a.status_code == 201, unreg_a.text
    unreg_a_id = unreg_a.json()['id']

    list_unreg_a = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/unregistered-assets")
    assert list_unreg_a.status_code == 200
    assert [u['id'] for u in list_unreg_a.json()] == [unreg_a_id]

    # Negative: cannot record unregistered asset at Site B location, cannot list Site B unregistered assets, Co2 -> 404
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/unregistered-assets",
        json={'description': 'Bad Site B', 'category_id': co1['cat_id'], 'site_id': site_b, 'location_id': loc_b1},
    ).status_code == 403
    assert client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/unregistered-assets").status_code == 403
    assert client.get(f"/api/v1/companies/{cid2}/verification-campaigns/{draft_co2['id']}/unregistered-assets").status_code == 404

    # Positive: register Site A unregistered asset -> creates Asset in Site A
    reg_a = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/unregistered-assets/{unreg_a_id}/register",
        json={'resolution_notes': 'Verified in Mumbai'},
    )
    assert reg_a.status_code == 200, reg_a.text
    assert reg_a.json()['status'] == 'registered'
    assert reg_a.json()['registered_asset_id'] is not None

    # Negative: cannot register Site B unregistered asset (direct or ID-probed against Site A campaign) & DB unchanged
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/unregistered-assets/{unreg_b['id']}/register",
        json={'resolution_notes': 'Unauth register'},
    ).status_code == 403
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/unregistered-assets/{unreg_b['id']}/register",
        json={'resolution_notes': 'ID probe'},
    ).status_code == 404
    db_session.expire_all()
    unreg_b_db = db_session.get(models.VerificationUnregisteredAsset, UUID(unreg_b['id']))
    assert unreg_b_db.status == 'pending'
    assert unreg_b_db.registered_asset_id is None

    # ------------------------------------------------------------------
    # 5 & 6. Discrepancy resolution & location_mismatch site/location update
    # ------------------------------------------------------------------
    exp_a = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/expected-assets").json()
    ea_a1 = next(e for e in exp_a if e['asset_id'] == co1['asset_a1']['id'])
    ea_a2 = next(e for e in exp_a if e['asset_id'] == co1['asset_a2']['id'])

    # Positive: Site A user records location_mismatch (loc_a1 -> loc_a2 within Site A) and resolves via update_master
    obs_loc_ok = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/expected-assets/{ea_a1['id']}/observations",
        json={'is_found': True, 'actual_location_id': loc_a2, 'observed_condition': 'good'},
    )
    assert obs_loc_ok.status_code == 201, obs_loc_ok.text
    discs_a = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/discrepancies").json()
    disc_loc_ok = next(d for d in discs_a if d['asset_id'] == co1['asset_a1']['id'] and d['discrepancy_type'] == 'location_mismatch')

    res_loc_ok = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/discrepancies/{disc_loc_ok['id']}/resolve",
        json={'resolution_action': 'update_master', 'resolution_notes': 'Moved to Floor 2'},
    )
    assert res_loc_ok.status_code == 200, res_loc_ok.text
    assert res_loc_ok.json()['status'] == 'resolved'
    db_session.expire_all()
    a1_db = db_session.get(models.Asset, UUID(co1['asset_a1']['id']))
    assert str(a1_db.site_id) == site_a
    assert str(a1_db.location_id) == loc_a2

    # Negative: Site A user CANNOT resolve Site B discrepancy -> 403 & DB unchanged
    assert client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_b['id']}/discrepancies/{disc_b_missing['id']}/resolve",
        json={'resolution_action': 'dismiss', 'resolution_notes': 'Unauth dismiss'},
    ).status_code == 403
    db_session.expire_all()
    assert db_session.get(models.VerificationDiscrepancy, UUID(disc_b_missing['id'])).status == 'open'

    # Negative: Admin records location_mismatch on asset_a2 pointing to Site B (loc_b1);
    # Site A user attempts resolve(update_master) -> MUST be rejected (403) & asset_a2 stays at (site_a, loc_a1)!
    _login_admin(client)
    obs_cross = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/expected-assets/{ea_a2['id']}/observations",
        json={'is_found': True, 'actual_location_id': loc_b1, 'observed_condition': 'good'},
    )
    assert obs_cross.status_code == 201, obs_cross.text
    discs_a2 = client.get(f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/discrepancies").json()
    disc_cross = next(d for d in discs_a2 if d['asset_id'] == co1['asset_a2']['id'] and d['discrepancy_type'] == 'location_mismatch')

    _login_as(client, 'wb.sitea@example.invalid', 'Pass!2026')
    res_cross = client.post(
        f"/api/v1/companies/{cid}/verification-campaigns/{draft_a['id']}/discrepancies/{disc_cross['id']}/resolve",
        json={'resolution_action': 'update_master', 'resolution_notes': 'Attempt cross-site move'},
    )
    assert res_cross.status_code == 403, res_cross.text
    db_session.expire_all()
    a2_db = db_session.get(models.Asset, UUID(co1['asset_a2']['id']))
    assert str(a2_db.site_id) == site_a
    assert str(a2_db.location_id) == loc_a1
    assert db_session.get(models.VerificationDiscrepancy, UUID(disc_cross['id'])).status == 'open'


# =============================================================================
# Workstream C — Asset Site & Location Change Validation Tests
# =============================================================================


def test_asset_site_location_change_validation_all_paths(client, db_session):
    """Proves asset site/location integrity & site-scope enforcement across all PATCH combinations."""
    co1 = _setup_three_site_company(client, 'WC1')
    co2 = _setup_three_site_company(client, 'WC2')
    cid = co1['company_id']
    site_a, site_b = co1['sites']['A'], co1['sites']['B']
    loc_a1, loc_a2, loc_b1 = co1['locs']['A1'], co1['locs']['A2'], co1['locs']['B1']
    co2_loc_a1 = co2['locs']['A1']
    asset_a1_id = co1['asset_a1']['id']
    asset_a2_id = co1['asset_a2']['id']

    m_a, _ = _create_member(db_session, cid, 'wc.sitea@example.invalid', 'Pass!2026', 'asset_manager')
    m_ab, _ = _create_member(db_session, cid, 'wc.siteab@example.invalid', 'Pass!2026', 'asset_manager')
    _set_scope(client, cid, m_a, [site_a])
    _set_scope(client, cid, m_ab, [site_a, site_b])

    # 1. Positive: Valid location change within authorised site (loc_a1 -> loc_a2 on site_a)
    _login_as(client, 'wc.sitea@example.invalid', 'Pass!2026')
    ok_same_site = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'location_id': loc_a2},
    )
    assert ok_same_site.status_code == 200, ok_same_site.text
    assert ok_same_site.json()['site_id'] == site_a
    assert ok_same_site.json()['location_id'] == loc_a2

    # 2. Negative: Attempt to use a location belonging to another site (site_a + loc_b1) -> 422, DB unchanged
    bad_mismatch = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'site_id': site_a, 'location_id': loc_b1},
    )
    assert bad_mismatch.status_code == 422, bad_mismatch.text

    # 3. Negative: Attempt to change location_id to another site's location WITHOUT supplying site_id -> 422, DB unchanged
    bad_loc_only = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'location_id': loc_b1},
    )
    assert bad_loc_only.status_code == 422, bad_loc_only.text

    # 4. Negative: Attempt to use a location belonging to another company -> 404, DB unchanged
    bad_cross_co = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'location_id': co2_loc_a1},
    )
    assert bad_cross_co.status_code == 404, bad_cross_co.text

    # 5. Negative: Attempt by Site A user to move asset to unauthorised Site B -> 403, DB unchanged
    bad_unauth_site = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'site_id': site_b, 'location_id': loc_b1},
    )
    assert bad_unauth_site.status_code == 403, bad_unauth_site.text

    # 6. Negative: Restricted user attempting to clear site_id=None -> 403, DB unchanged
    bad_null_site = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a1_id}',
        json={'site_id': None},
    )
    assert bad_null_site.status_code == 403, bad_null_site.text

    db_session.expire_all()
    a1_db = db_session.get(models.Asset, UUID(asset_a1_id))
    assert str(a1_db.site_id) == site_a
    assert str(a1_db.location_id) == loc_a2

    # 7. Positive: Valid site/location change where actor IS authorised for destination site (mgr_ab: A -> B)
    _login_as(client, 'wc.siteab@example.invalid', 'Pass!2026')
    ok_cross_site = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a2_id}',
        json={'site_id': site_b, 'location_id': loc_b1},
    )
    assert ok_cross_site.status_code == 200, ok_cross_site.text
    assert ok_cross_site.json()['site_id'] == site_b
    assert ok_cross_site.json()['location_id'] == loc_b1

    # 8. Negative (company-wide user): Clearing site_id=None while keeping non-null location_id -> 422
    _login_admin(client)
    bad_null_with_loc = client.patch(
        f'/api/v1/companies/{cid}/assets/{asset_a2_id}',
        json={'site_id': None},
    )
    assert bad_null_with_loc.status_code == 422, bad_null_with_loc.text


# =============================================================================
# SR-03 & SR-01 — Cross-Tenant Verification Mutations, ID Probing & JSON Guards
# =============================================================================


def test_sr03_cross_tenant_verification_mutations_and_id_probing(client, db_session):
    """Covers SR-03 Tests 1, 2, and 3: cross-tenant register/resolve and cross-campaign discrepancy ID probe."""
    co1 = _setup_three_site_company(client, 'SR3A')
    co2 = _setup_three_site_company(client, 'SR3B')
    cid1, cid2 = co1['company_id'], co2['company_id']
    site_a1, site_b1 = co1['sites']['A'], co1['sites']['B']
    loc_a1, loc_b1 = co1['locs']['A1'], co1['locs']['B1']
    co2_site_a, co2_loc_a = co2['sites']['A'], co2['locs']['A1']

    m_a, _ = _create_member(db_session, cid1, 'sr03.sitea@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid1, m_a, [site_a1])

    _login_admin(client)
    today = date.today()
    end = (today + timedelta(days=10)).isoformat()

    # Create and start Site A and Site B campaigns in Company 1, plus Site A campaign in Company 2
    camp_1a = client.post(
        f'/api/v1/companies/{cid1}/verification-campaigns',
        json={'name': 'SR03 Co1 Site A', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1]},
    ).json()
    camp_1b = client.post(
        f'/api/v1/companies/{cid1}/verification-campaigns',
        json={'name': 'SR03 Co1 Site B', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_b1]},
    ).json()
    camp_2a = client.post(
        f'/api/v1/companies/{cid2}/verification-campaigns',
        json={'name': 'SR03 Co2 Site A', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [co2_loc_a]},
    ).json()

    for c_id, camp in [(cid1, camp_1a), (cid1, camp_1b), (cid2, camp_2a)]:
        st = client.post(
            f"/api/v1/companies/{c_id}/verification-campaigns/{camp['id']}/status",
            json={'status': 'in_progress'},
        )
        assert st.status_code == 200, st.text

    # Seed Company 2 unregistered asset & missing discrepancy
    unreg_co2 = client.post(
        f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/unregistered-assets",
        json={'description': 'Co2 Secret Server', 'category_id': co2['cat_id'], 'site_id': co2_site_a, 'location_id': co2_loc_a},
    )
    assert unreg_co2.status_code == 201, unreg_co2.text
    unreg_co2_id = unreg_co2.json()['id']

    exp_co2 = client.get(f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/expected-assets").json()
    obs_co2 = client.post(
        f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/expected-assets/{exp_co2[0]['id']}/observations",
        json={'is_found': False, 'observed_condition': 'good'},
    )
    assert obs_co2.status_code == 201, obs_co2.text
    discs_co2 = client.get(f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/discrepancies").json()
    disc_co2 = next(d for d in discs_co2 if d['discrepancy_type'] == 'missing')

    # Seed Company 1 Site B missing discrepancy for cross-campaign ID probing
    exp_1b = client.get(f"/api/v1/companies/{cid1}/verification-campaigns/{camp_1b['id']}/expected-assets").json()
    obs_1b = client.post(
        f"/api/v1/companies/{cid1}/verification-campaigns/{camp_1b['id']}/expected-assets/{exp_1b[0]['id']}/observations",
        json={'is_found': False, 'observed_condition': 'good'},
    )
    assert obs_1b.status_code == 201, obs_1b.text
    discs_1b = client.get(f"/api/v1/companies/{cid1}/verification-campaigns/{camp_1b['id']}/discrepancies").json()
    disc_1b = next(d for d in discs_1b if d['discrepancy_type'] == 'missing')

    # Record baseline asset counts and notes before denied calls
    co1_asset_count_before = db_session.scalar(
        select(func.count(models.Asset.id)).where(models.Asset.company_id == UUID(cid1))
    )
    co2_asset_count_before = db_session.scalar(
        select(func.count(models.Asset.id)).where(models.Asset.company_id == UUID(cid2))
    )
    co2_asset_notes_before = db_session.get(models.Asset, UUID(disc_co2['asset_id'])).notes

    # Switch to Company 1 Site A restricted user
    _login_as(client, 'sr03.sitea@example.invalid', 'Pass!2026')

    # Test 1: Cross-tenant unregistered asset registration -> 404, no asset created, remains pending
    res_ct_reg = client.post(
        f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/unregistered-assets/{unreg_co2_id}/register",
        json={'resolution_notes': 'Cross-tenant register attempt'},
    )
    assert res_ct_reg.status_code == 404, res_ct_reg.text
    assert 'Co2 Secret Server' not in res_ct_reg.text

    # Test 2: Cross-tenant discrepancy resolution -> 404, discrepancy remains open, asset unchanged
    res_ct_disc = client.post(
        f"/api/v1/companies/{cid2}/verification-campaigns/{camp_2a['id']}/discrepancies/{disc_co2['id']}/resolve",
        json={'resolution_action': 'update_master', 'resolution_notes': 'Cross-tenant resolve attempt'},
    )
    assert res_ct_disc.status_code == 404, res_ct_disc.text

    # Test 3: Cross-campaign discrepancy ID probing (valid Site A campaign + Site B discrepancy_id) -> 404, Site B unchanged
    res_probe_disc = client.post(
        f"/api/v1/companies/{cid1}/verification-campaigns/{camp_1a['id']}/discrepancies/{disc_1b['id']}/resolve",
        json={'resolution_action': 'dismiss', 'resolution_notes': 'Cross-campaign ID probe'},
    )
    assert res_probe_disc.status_code == 404, res_probe_disc.text
    assert co1['asset_b1']['asset_number'] not in res_probe_disc.text

    # Verify DB state completely unchanged after all 3 denied calls
    db_session.expire_all()
    assert db_session.scalar(select(func.count(models.Asset.id)).where(models.Asset.company_id == UUID(cid1))) == co1_asset_count_before
    assert db_session.scalar(select(func.count(models.Asset.id)).where(models.Asset.company_id == UUID(cid2))) == co2_asset_count_before
    unreg_co2_db = db_session.get(models.VerificationUnregisteredAsset, UUID(unreg_co2_id))
    assert unreg_co2_db.status == 'pending'
    assert unreg_co2_db.registered_asset_id is None
    assert db_session.get(models.VerificationDiscrepancy, UUID(disc_co2['id'])).status == 'open'
    assert db_session.get(models.Asset, UUID(disc_co2['asset_id'])).notes == co2_asset_notes_before
    assert db_session.get(models.VerificationDiscrepancy, UUID(disc_1b['id'])).status == 'open'


def test_sr01_apply_campaign_site_scope_json_states_and_zero_location_site(client, db_session):
    """Covers SR-01 safe CASE handling of all 8 JSON states and the zero-location-site (WHERE false()) path."""
    co = _setup_three_site_company(client, 'SR01')
    cid = co['company_id']
    site_a = co['sites']['A']
    loc_a1, loc_b1 = co['locs']['A1'], co['locs']['B1']

    # Create a site with ZERO associated locations
    empty_site_resp = client.post(
        f'/api/v1/companies/{cid}/sites',
        json={'code': 'ZLOC-SR01', 'name': 'Zero Location Branch'},
    )
    assert empty_site_resp.status_code == 201, empty_site_resp.text
    zero_loc_site_id = empty_site_resp.json()['id']

    m_a, _ = _create_member(db_session, cid, 'sr01.sitea@example.invalid', 'Pass!2026', 'company_administrator')
    m_zero, _ = _create_member(db_session, cid, 'sr01.zeroloc@example.invalid', 'Pass!2026', 'company_administrator')
    _set_scope(client, cid, m_a, [site_a])
    _set_scope(client, cid, m_zero, [zero_loc_site_id])

    _login_admin(client)
    today = date.today()
    end = (today + timedelta(days=10)).isoformat()

    # Create standard API campaigns: valid Site A, mixed A+B, Site B only, and company-wide (JSON 'null')
    camp_a = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'SR01 Valid A', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1]},
    ).json()
    camp_mixed = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'SR01 Mixed AB', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1, loc_b1]},
    ).json()
    camp_b = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'SR01 Only B', 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_b1]},
    ).json()
    camp_json_null = client.post(
        f'/api/v1/companies/{cid}/verification-campaigns',
        json={'name': 'SR01 JSON Null', 'start_date': today.isoformat(), 'end_date': end},
    ).json()

    # Create 4 additional campaigns and set raw DB values for SQL NULL, JSON '[]', JSON scalar 123, and JSON object {}
    raw_states = [
        ('SR01 SQL Null', None),
        ('SR01 Empty Array', '[]'),
        ('SR01 Scalar Int', '123'),
        ('SR01 JSON Object', '{"unexpected": true}'),
    ]
    for cname, raw_json in raw_states:
        c = client.post(
            f'/api/v1/companies/{cid}/verification-campaigns',
            json={'name': cname, 'start_date': today.isoformat(), 'end_date': end, 'scope_location_ids': [loc_a1]},
        ).json()
        db_session.execute(
            text('UPDATE verification_campaigns SET scope_location_ids = :val WHERE id = :cid'),
            {'val': raw_json, 'cid': UUID(c['id']).hex},
        )
    db_session.commit()

    # 1. Direct SQLAlchemy execution of apply_campaign_site_scope for Site A user -> ONLY camp_a, no errors
    scoped_stmt = apply_campaign_site_scope(
        db_session,
        select(models.VerificationCampaign).where(models.VerificationCampaign.company_id == UUID(cid)),
        UUID(cid),
        frozenset({UUID(site_a)}),
    )
    scoped_rows = db_session.scalars(scoped_stmt).all()
    assert [str(c.id) for c in scoped_rows] == [camp_a['id']]

    # 2. Direct SQLAlchemy execution of apply_campaign_site_scope for zero-location-site user -> [] via WHERE false()
    zero_stmt = apply_campaign_site_scope(
        db_session,
        select(models.VerificationCampaign).where(models.VerificationCampaign.company_id == UUID(cid)),
        UUID(cid),
        frozenset({UUID(zero_loc_site_id)}),
    )
    assert db_session.scalars(zero_stmt).all() == []

    # 3. End-to-end API endpoints as zero-location-site user return 200 with [] and no errors
    _login_as(client, 'sr01.zeroloc@example.invalid', 'Pass!2026')
    for ep in [
        f'/api/v1/companies/{cid}/verification-campaigns',
        f'/api/v1/companies/{cid}/reports/verification-campaigns',
        f'/api/v1/companies/{cid}/reports/verification-discrepancies',
    ]:
        r = client.get(ep)
        assert r.status_code == 200, f'{ep}: {r.text}'
        assert r.json() == []

    # 4. End-to-end API endpoints as Site A user return ONLY camp_a across all 8 JSON states
    _login_as(client, 'sr01.sitea@example.invalid', 'Pass!2026')
    list_resp = client.get(f'/api/v1/companies/{cid}/verification-campaigns')
    assert list_resp.status_code == 200, list_resp.text
    assert [c['id'] for c in list_resp.json()] == [camp_a['id']]
    rep_resp = client.get(f'/api/v1/companies/{cid}/reports/verification-campaigns')
    assert rep_resp.status_code == 200, rep_resp.text
    assert [c['campaign_id'] for c in rep_resp.json()] == [camp_a['id']]
    assert camp_mixed['id'] not in [c['id'] for c in list_resp.json()]
    assert camp_b['id'] not in [c['id'] for c in list_resp.json()]
    assert camp_json_null['id'] not in [c['id'] for c in list_resp.json()]
