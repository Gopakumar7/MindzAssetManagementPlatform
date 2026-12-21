"""Stage 1 CP4: Granular SoD RBAC permissions and DB-level maker-checker constraints.

Revision ID: 20261224_s1_sod_rbac
Revises: 20261223_s1_policy_versions
Create Date: 2026-12-24
"""
from __future__ import annotations

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = '20261224_s1_sod_rbac'
down_revision = '20261223_s1_policy_versions'
branch_labels = None
depends_on = None

_NEW_PERMISSIONS = [
    ('finance.book.manage', 'Create and configure company accounting books'),
    ('finance.profile.manage', 'Configure, edit, and prospectively adjust asset financial profiles'),
    ('finance.policy.manage', 'Create and edit draft category financial policy versions'),
    ('finance.policy.approve', 'Approve and activate draft category financial policy versions (maker-checker enforced)'),
    ('finance.period.close', 'Close and reopen company accounting periods'),
    ('finance.depreciation.post', 'Post single and batch depreciation entries'),
    ('finance.disposal.request', 'Initiate or request asset disposals'),
    ('finance.disposal.approve', 'Approve pending asset disposals (maker-checker enforced)'),
    ('finance.journal.export', 'Export financial journals (reserved for Stage 3A)'),
]

_ROLE_GRANTS = {
    ('system', 'system_administrator'): [code for code, _ in _NEW_PERMISSIONS],
    ('company', 'company_administrator'): [code for code, _ in _NEW_PERMISSIONS],
    ('company', 'asset_manager'): [
        'finance.profile.manage',
        'finance.policy.manage',
        'finance.disposal.request',
    ],
    ('company', 'auditor'): [
        'finance.journal.export',
    ],
}


def upgrade() -> None:
    bind = op.get_bind()

    # 1. Maker-checker DB CheckConstraint on asset_category_financial_policies
    # Clear any legacy self-approved rows from pre-CP4 greenfield dev/test fixtures before adding constraint
    bind.execute(
        sa.text(
            "UPDATE asset_category_financial_policies "
            "SET approved_by_id = NULL "
            "WHERE approved_by_id IS NOT NULL AND created_by_id IS NOT NULL AND approved_by_id = created_by_id"
        )
    )
    with op.batch_alter_table('asset_category_financial_policies') as batch_op:
        batch_op.create_check_constraint(
            'ck_cat_fin_policies_maker_checker',
            'approved_by_id IS NULL OR created_by_id IS NULL OR approved_by_id != created_by_id',
        )

    # 2. Disposal approval workflow columns + maker-checker DB constraints on asset_disposals
    with op.batch_alter_table('asset_disposals') as batch_op:
        batch_op.add_column(
            sa.Column('approval_status', sa.String(length=24), nullable=False, server_default='approved')
        )
        batch_op.add_column(sa.Column('requested_by_id', sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(sa.Column('approved_by_id', sa.Uuid(as_uuid=True), nullable=True))
        batch_op.add_column(sa.Column('approved_at', sa.DateTime(timezone=True), nullable=True))
        batch_op.create_foreign_key(
            'fk_asset_disposals_requested_by_id',
            'users',
            ['requested_by_id'],
            ['id'],
            ondelete='RESTRICT',
        )
        batch_op.create_foreign_key(
            'fk_asset_disposals_approved_by_id',
            'users',
            ['approved_by_id'],
            ['id'],
            ondelete='RESTRICT',
        )
        batch_op.create_check_constraint(
            'ck_asset_disposals_approval_status',
            "approval_status IN ('pending_approval', 'approved')",
        )
        batch_op.create_check_constraint(
            'ck_asset_disposals_maker_checker',
            'approved_by_id IS NULL OR requested_by_id IS NULL OR approved_by_id != requested_by_id',
        )
        batch_op.create_check_constraint(
            'ck_asset_disposals_pending_unapproved',
            "approval_status != 'pending_approval' OR approved_by_id IS NULL",
        )

    # Backfill requested_by_id from disposed_by_id on any existing approved disposal rows
    bind.execute(
        sa.text(
            "UPDATE asset_disposals SET requested_by_id = disposed_by_id WHERE requested_by_id IS NULL"
        )
    )

    # 3. Seed granular SoD finance permissions & least-privilege role mappings idempotently
    permissions_tbl = sa.table(
        'permissions',
        sa.column('id', sa.Uuid(as_uuid=True)),
        sa.column('code', sa.String),
        sa.column('description', sa.String),
    )
    roles_tbl = sa.table(
        'roles',
        sa.column('id', sa.Uuid(as_uuid=True)),
        sa.column('scope', sa.String),
        sa.column('code', sa.String),
    )
    rp_tbl = sa.table(
        'role_permissions',
        sa.column('role_id', sa.Uuid(as_uuid=True)),
        sa.column('permission_id', sa.Uuid(as_uuid=True)),
    )

    existing_perms = {
        row.code: row.id
        for row in bind.execute(sa.select(permissions_tbl.c.id, permissions_tbl.c.code)).all()
    }
    for code, desc in _NEW_PERMISSIONS:
        if code not in existing_perms:
            new_id = uuid4()
            bind.execute(
                permissions_tbl.insert().values(id=new_id, code=code, description=desc)
            )
            existing_perms[code] = new_id

    role_ids = {
        (row.scope, row.code): row.id
        for row in bind.execute(
            sa.select(roles_tbl.c.id, roles_tbl.c.scope, roles_tbl.c.code)
        ).all()
    }
    existing_links = {
        (row.role_id, row.permission_id)
        for row in bind.execute(sa.select(rp_tbl.c.role_id, rp_tbl.c.permission_id)).all()
    }
    for role_key, perm_codes in _ROLE_GRANTS.items():
        rid = role_ids.get(role_key)
        if rid is None:
            continue
        for pcode in perm_codes:
            pid = existing_perms.get(pcode)
            if pid is not None and (rid, pid) not in existing_links:
                bind.execute(rp_tbl.insert().values(role_id=rid, permission_id=pid))
                existing_links.add((rid, pid))

    # Remove deprecated monolithic finance.manage links and permission
    legacy_pid = existing_perms.get('finance.manage')
    if legacy_pid is not None:
        bind.execute(rp_tbl.delete().where(rp_tbl.c.permission_id == legacy_pid))
        bind.execute(permissions_tbl.delete().where(permissions_tbl.c.id == legacy_pid))


def downgrade() -> None:
    bind = op.get_bind()

    permissions_tbl = sa.table(
        'permissions',
        sa.column('id', sa.Uuid(as_uuid=True)),
        sa.column('code', sa.String),
        sa.column('description', sa.String),
    )
    roles_tbl = sa.table(
        'roles',
        sa.column('id', sa.Uuid(as_uuid=True)),
        sa.column('scope', sa.String),
        sa.column('code', sa.String),
    )
    rp_tbl = sa.table(
        'role_permissions',
        sa.column('role_id', sa.Uuid(as_uuid=True)),
        sa.column('permission_id', sa.Uuid(as_uuid=True)),
    )

    # Restore finance.manage permission and role mappings
    existing_perms = {
        row.code: row.id
        for row in bind.execute(sa.select(permissions_tbl.c.id, permissions_tbl.c.code)).all()
    }
    legacy_pid = existing_perms.get('finance.manage')
    if legacy_pid is None:
        legacy_pid = uuid4()
        bind.execute(
            permissions_tbl.insert().values(
                id=legacy_pid,
                code='finance.manage',
                description='Manage company asset financial profiles, depreciation entries, and disposals',
            )
        )
    role_ids = {
        (row.scope, row.code): row.id
        for row in bind.execute(
            sa.select(roles_tbl.c.id, roles_tbl.c.scope, roles_tbl.c.code)
        ).all()
    }
    existing_links = {
        (row.role_id, row.permission_id)
        for row in bind.execute(sa.select(rp_tbl.c.role_id, rp_tbl.c.permission_id)).all()
    }
    for role_key in (
        ('system', 'system_administrator'),
        ('company', 'company_administrator'),
        ('company', 'asset_manager'),
    ):
        rid = role_ids.get(role_key)
        if rid is not None and (rid, legacy_pid) not in existing_links:
            bind.execute(rp_tbl.insert().values(role_id=rid, permission_id=legacy_pid))

    # Remove newly added granular permissions
    new_codes = [code for code, _ in _NEW_PERMISSIONS]
    new_pids = [existing_perms[c] for c in new_codes if c in existing_perms]
    if new_pids:
        bind.execute(rp_tbl.delete().where(rp_tbl.c.permission_id.in_(new_pids)))
        bind.execute(permissions_tbl.delete().where(permissions_tbl.c.id.in_(new_pids)))

    # Drop disposal approval columns & constraints
    with op.batch_alter_table('asset_disposals') as batch_op:
        batch_op.drop_constraint('ck_asset_disposals_pending_unapproved', type_='check')
        batch_op.drop_constraint('ck_asset_disposals_maker_checker', type_='check')
        batch_op.drop_constraint('ck_asset_disposals_approval_status', type_='check')
        batch_op.drop_constraint('fk_asset_disposals_approved_by_id', type_='foreignkey')
        batch_op.drop_constraint('fk_asset_disposals_requested_by_id', type_='foreignkey')
        batch_op.drop_column('approved_at')
        batch_op.drop_column('approved_by_id')
        batch_op.drop_column('requested_by_id')
        batch_op.drop_column('approval_status')

    # Drop policy maker-checker constraint
    with op.batch_alter_table('asset_category_financial_policies') as batch_op:
        batch_op.drop_constraint('ck_cat_fin_policies_maker_checker', type_='check')
