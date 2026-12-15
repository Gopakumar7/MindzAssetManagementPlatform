"""Milestone 1A.1 — Stage 2 Corrective Verification Tests.

Covers:
- AI-03: Mapper-parity across all 38 audited models in `audit._AUDITED_FIELDS`,
  explicit `GoodsReceiptReversal` insert/update audit regression.
- AI-04: Atomic rollback when `audit_unit_of_work` fails.
- AI-01: ORM-based set diffing for membership site scopes across both PUT and PATCH
  (addition, expansion, idempotent no-op, replacement, clearing, and `previous_site_ids`).
- AI-02 & AI-05: Database-level cross-company FK rejection on `company_membership_scopes`,
  `ON DELETE RESTRICT` on sites, `ON DELETE CASCADE` on memberships, and composite index presence.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import UUID

import pytest
from sqlalchemy import inspect as sa_inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.properties import ColumnProperty

from app import audit, models
from tests.test_milestone_1a_1_stage1_security import (
    _create_member,
    _login_admin,
    _setup_three_site_company,
)


def _audit_events_for(db_session, company_id: UUID, entity_type: str, action: str | None = None):
    stmt = select(models.AuditEvent).where(
        models.AuditEvent.company_id == company_id,
        models.AuditEvent.entity_type == entity_type,
    )
    if action is not None:
        stmt = stmt.where(models.AuditEvent.action == action)
    return list(db_session.scalars(stmt.order_by(models.AuditEvent.occurred_at.asc())).all())


# =============================================================================
# AI-03 — Audit Listener Field Integrity (38-Model Mapper Parity & Regressions)
# =============================================================================


def test_all_38_audited_models_have_valid_mapped_columns():
    """Every field in audit._AUDITED_FIELDS must map to a real SQLAlchemy ColumnProperty."""
    assert len(audit._AUDITED_FIELDS) >= 38
    mismatches: list[str] = []
    for model_cls, fields in audit._AUDITED_FIELDS.items():
        mapper = sa_inspect(model_cls)
        for field in fields:
            if field not in mapper.attrs:
                mismatches.append(f'{model_cls.__name__}.{field} (missing)')
            elif not isinstance(mapper.attrs[field], ColumnProperty):
                mismatches.append(f'{model_cls.__name__}.{field} (not ColumnProperty)')
    assert mismatches == [], f'Invalid _AUDITED_FIELDS entries: {mismatches}'


def test_goods_receipt_reversal_audit_insert_and_update(client, db_session):
    """Explicit regression test for GoodsReceiptReversal.reversal_reference on insert and update."""
    co = _setup_three_site_company(client, 'S2GR')
    cid = UUID(co['company_id'])
    admin = db_session.scalar(select(models.User).where(models.User.email == 'test-admin@example.invalid'))
    assert admin is not None

    supplier = models.Supplier(company_id=cid, code='SUP-S2', name='Stage2 Supplier')
    db_session.add(supplier)
    db_session.flush()

    po = models.PurchaseOrder(
        company_id=cid,
        order_number='PO-S2-0001',
        supplier_id=supplier.id,
        ordered_date=date.today(),
    )
    db_session.add(po)
    db_session.flush()

    grn = models.GoodsReceipt(
        company_id=cid,
        purchase_order_id=po.id,
        receipt_number='GRN-S2-0001',
        received_date=date.today(),
    )
    db_session.add(grn)
    db_session.commit()

    # Commit GoodsReceiptReversal WITHOUT pre-commit flush so audit_unit_of_work inspects db.new
    reversal = models.GoodsReceiptReversal(
        company_id=cid,
        goods_receipt_id=grn.id,
        purchase_order_id=po.id,
        reversal_reference='REV-S2-0001',
        reason='Damaged on delivery',
        reversed_by_id=admin.id,
    )
    db_session.add(reversal)
    db_session.commit()

    created_events = _audit_events_for(db_session, cid, 'GoodsReceiptReversal', 'created')
    assert len(created_events) == 1
    assert created_events[0].changes['after']['reversal_reference'] == 'REV-S2-0001'
    assert created_events[0].changes['after']['reason'] == 'Damaged on delivery'

    # Update GoodsReceiptReversal and commit without flush so audit_unit_of_work inspects db.dirty
    db_session.refresh(reversal)
    reversal.reason = 'Damaged on delivery — verified by QA'
    db_session.commit()

    updated_events = _audit_events_for(db_session, cid, 'GoodsReceiptReversal', 'updated')
    assert len(updated_events) == 1
    assert updated_events[0].changes['before']['reason'] == 'Damaged on delivery'
    assert updated_events[0].changes['after']['reason'] == 'Damaged on delivery — verified by QA'


# =============================================================================
# AI-04 — Audit Transaction Atomicity & Rollback Integrity
# =============================================================================


def test_audit_listener_failure_rolls_back_business_mutation_atomically(client, db_session):
    """If audit_unit_of_work fails during commit, the business mutation must roll back cleanly."""
    co = _setup_three_site_company(client, 'S2RB')
    cid = UUID(co['company_id'])
    site_id = UUID(co['sites']['A'])

    site = db_session.get(models.Site, site_id)
    assert site is not None
    original_name = site.name
    prior_event_count = len(_audit_events_for(db_session, cid, 'Site'))

    site.name = 'Should Never Persist'
    with patch('app.audit._json_value', side_effect=RuntimeError('Simulated audit persistence failure')):
        with pytest.raises(RuntimeError, match='Simulated audit persistence failure'):
            db_session.commit()
    db_session.rollback()

    db_session.expire_all()
    refreshed = db_session.get(models.Site, site_id)
    assert refreshed is not None
    assert refreshed.name == original_name
    assert len(_audit_events_for(db_session, cid, 'Site')) == prior_event_count


# =============================================================================
# AI-01 — Membership-Scope ORM Diffing Across PUT & PATCH
# =============================================================================


def test_membership_scope_put_orm_diffing_lifecycle(client, db_session):
    """PUT /members/{id}/sites must emit exact ORM created/deleted events with zero churn on unchanged sites."""
    co = _setup_three_site_company(client, 'S2PUT')
    cid = co['company_id']
    cid_uuid = UUID(cid)
    site_a, site_b, site_c = co['sites']['A'], co['sites']['B'], co['sites']['C']
    mid, _ = _create_member(db_session, cid, 's2.put@example.invalid', 'Pass!2026', 'company_administrator')
    _login_admin(client)

    def _scope_counts():
        db_session.expire_all()
        created = _audit_events_for(db_session, cid_uuid, 'CompanyMembershipScope', 'created')
        deleted = _audit_events_for(db_session, cid_uuid, 'CompanyMembershipScope', 'deleted')
        sec = _audit_events_for(db_session, cid_uuid, 'CompanyMembership', 'security.member.site_scope_updated')
        return created, deleted, sec

    # 1. Addition: [] -> [A]
    r1 = client.put(f'/api/v1/security/companies/{cid}/members/{mid}/sites', json={'site_ids': [site_a]})
    assert r1.status_code == 200, r1.text
    c1, d1, s1 = _scope_counts()
    assert len(c1) == 1 and c1[0].changes['after']['site_id'] == site_a
    assert len(d1) == 0
    assert len(s1) == 1
    assert s1[0].changes == {'previous_site_ids': [], 'allowed_site_ids': [site_a]}

    # 2. Expansion: [A] -> [A, B] — unchanged A must NOT emit created or deleted
    r2 = client.put(f'/api/v1/security/companies/{cid}/members/{mid}/sites', json={'site_ids': [site_a, site_b]})
    assert r2.status_code == 200, r2.text
    c2, d2, s2 = _scope_counts()
    assert len(c2) == 2 and c2[-1].changes['after']['site_id'] == site_b
    assert len(d2) == 0
    assert len(s2) == 2
    assert s2[-1].changes['previous_site_ids'] == [site_a]
    assert set(s2[-1].changes['allowed_site_ids']) == {site_a, site_b}

    # 3. Idempotent no-op: [A, B] -> [B, A] — zero new ORM or security events
    r3 = client.put(f'/api/v1/security/companies/{cid}/members/{mid}/sites', json={'site_ids': [site_b, site_a]})
    assert r3.status_code == 200, r3.text
    c3, d3, s3 = _scope_counts()
    assert len(c3) == 2 and len(d3) == 0 and len(s3) == 2

    # 4. Replacement: [A, B] -> [C] — 2 deleted (A, B) + 1 created (C)
    r4 = client.put(f'/api/v1/security/companies/{cid}/members/{mid}/sites', json={'site_ids': [site_c]})
    assert r4.status_code == 200, r4.text
    c4, d4, s4 = _scope_counts()
    assert len(c4) == 3 and c4[-1].changes['after']['site_id'] == site_c
    assert len(d4) == 2
    assert {ev.changes['before']['site_id'] for ev in d4} == {site_a, site_b}
    assert len(s4) == 3
    assert set(s4[-1].changes['previous_site_ids']) == {site_a, site_b}
    assert s4[-1].changes['allowed_site_ids'] == [site_c]

    # 5. Clear all restrictions: [C] -> [] — 1 deleted (C)
    r5 = client.put(f'/api/v1/security/companies/{cid}/members/{mid}/sites', json={'site_ids': []})
    assert r5.status_code == 200, r5.text
    c5, d5, s5 = _scope_counts()
    assert len(c5) == 3
    assert len(d5) == 3 and d5[-1].changes['before']['site_id'] == site_c
    assert len(s5) == 4
    assert s5[-1].changes == {'previous_site_ids': [site_c], 'allowed_site_ids': []}


def test_membership_scope_patch_records_previous_site_ids_and_orm_deletes(client, db_session):
    """PATCH /members/{id} must capture previous_site_ids and emit ORM deleted events for removed sites."""
    co = _setup_three_site_company(client, 'S2PAT')
    cid = co['company_id']
    cid_uuid = UUID(cid)
    site_a, site_b = co['sites']['A'], co['sites']['B']
    mid, _ = _create_member(db_session, cid, 's2.patch@example.invalid', 'Pass!2026', 'company_administrator')
    _login_admin(client)

    # 1. Assign [A] via PATCH
    r1 = client.patch(f'/api/v1/security/companies/{cid}/members/{mid}', json={'allowed_site_ids': [site_a]})
    assert r1.status_code == 200, r1.text
    db_session.expire_all()
    sec1 = _audit_events_for(db_session, cid_uuid, 'CompanyMembership', 'security.member.updated')
    assert sec1[-1].changes['previous_site_ids'] == []
    assert sec1[-1].changes['allowed_site_ids'] == [site_a]

    # 2. Replace [A] -> [B] via PATCH
    r2 = client.patch(f'/api/v1/security/companies/{cid}/members/{mid}', json={'allowed_site_ids': [site_b]})
    assert r2.status_code == 200, r2.text
    db_session.expire_all()
    deleted2 = _audit_events_for(db_session, cid_uuid, 'CompanyMembershipScope', 'deleted')
    sec2 = _audit_events_for(db_session, cid_uuid, 'CompanyMembership', 'security.member.updated')
    assert len(deleted2) == 1 and deleted2[0].changes['before']['site_id'] == site_a
    assert sec2[-1].changes['previous_site_ids'] == [site_a]
    assert sec2[-1].changes['allowed_site_ids'] == [site_b]

    # 3. Clear [B] -> [] via PATCH
    r3 = client.patch(f'/api/v1/security/companies/{cid}/members/{mid}', json={'allowed_site_ids': []})
    assert r3.status_code == 200, r3.text
    db_session.expire_all()
    deleted3 = _audit_events_for(db_session, cid_uuid, 'CompanyMembershipScope', 'deleted')
    sec3 = _audit_events_for(db_session, cid_uuid, 'CompanyMembership', 'security.member.updated')
    assert len(deleted3) == 2 and deleted3[-1].changes['before']['site_id'] == site_b
    assert sec3[-1].changes['previous_site_ids'] == [site_b]
    assert sec3[-1].changes['allowed_site_ids'] == []


# =============================================================================
# AI-02 & AI-05 — Database Tenant Integrity, Delete Semantics & Composite Index
# =============================================================================


def test_membership_scope_db_rejects_cross_company_pairing_and_enforces_delete_rules(client, db_session):
    """DB constraints must reject cross-tenant (company_id, membership_id, site_id) rows and enforce CASCADE/RESTRICT."""
    co1 = _setup_three_site_company(client, 'S2DB1')
    co2 = _setup_three_site_company(client, 'S2DB2')
    cid1, cid2 = UUID(co1['company_id']), UUID(co2['company_id'])
    site1_id, site2_id = UUID(co1['sites']['A']), UUID(co2['sites']['A'])
    mid1_str, _ = _create_member(db_session, co1['company_id'], 's2.db1@example.invalid', 'Pass!2026', 'company_administrator')
    mid1 = UUID(mid1_str)

    # AI-05: Composite index (company_id, membership_id) exists on company_membership_scopes
    inspector = sa_inspect(db_session.bind)
    idx_names = {idx['name'] for idx in inspector.get_indexes('company_membership_scopes')}
    assert 'ix_company_membership_scopes_company_membership' in idx_names

    # Negative 1: company_id=co1, membership_id=m1 (co1), site_id=site2 (co2) -> rejected by fk_membership_scopes_company_site
    db_session.add(models.CompanyMembershipScope(company_id=cid1, membership_id=mid1, site_id=site2_id))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Negative 2 (AI-02): company_id=co2, membership_id=m1 (co1), site_id=site2 (co2) -> rejected by fk_membership_scopes_company_membership
    db_session.add(models.CompanyMembershipScope(company_id=cid2, membership_id=mid1, site_id=site2_id))
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # Positive: same-company row succeeds
    scope = models.CompanyMembershipScope(company_id=cid1, membership_id=mid1, site_id=site1_id)
    db_session.add(scope)
    db_session.commit()
    scope_id = scope.id

    # ON DELETE RESTRICT on site_id: deleting site1 while scoped must fail
    site1 = db_session.get(models.Site, site1_id)
    assert site1 is not None
    db_session.delete(site1)
    with pytest.raises(IntegrityError):
        db_session.flush()
    db_session.rollback()

    # ON DELETE CASCADE on membership_id: deleting membership1 removes the scope row automatically
    membership1 = db_session.get(models.CompanyMembership, mid1)
    assert membership1 is not None
    db_session.delete(membership1)
    db_session.commit()

    db_session.expire_all()
    assert db_session.get(models.CompanyMembershipScope, scope_id) is None
