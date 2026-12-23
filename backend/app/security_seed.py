from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Permission, Role, role_permissions

_PERMISSIONS = {
    'company.read': 'Read authorized company details',
    'company.create': 'Create companies',
    'company.update': 'Update authorized company details',
    'company.members.manage': 'Invite and manage memberships in an authorized company',
    'system.companies.manage': 'Provision companies platform-wide',
    'system.users.manage': 'Manage platform user accounts and system administrator assignments',
    'system.rbac.manage': 'Manage persistent role permission mappings',
    'organization.read': 'Read company organisation masters and configuration',
    'organization.manage': 'Manage company organisation masters and asset numbering',
    'asset.read': 'Read company asset records',
    'asset.create': 'Create company asset records',
    'asset.update': 'Update company asset records',
    'asset.usage.manage': 'Manage department asset usage',
    'asset.assignment.manage': 'Manage asset assignments, handovers, returns, and transfers',
    'procurement.read': 'Read company suppliers, purchase orders, and goods receipts',
    'procurement.manage': 'Manage company suppliers, purchase orders, and goods receipts',
    'procurement.import': 'Import purchase orders from authorized external ERP integrations',
    'procurement.reverse': 'Authorize and execute Goods Receipt Note reversals',
    'maintenance.read': 'Read company service contracts and maintenance requests',
    'maintenance.manage': 'Manage company service contracts and maintenance requests',
    'asset.history.read': 'Read asset history',
    'audit.read': 'Read security and business audit events',
    'dashboard.read': 'Read executive dashboard and key metrics',
    'verification.read': 'Read company physical asset verification campaigns and discrepancies',
    'verification.manage': 'Manage company physical asset verification campaigns, observations, and resolutions',
    'finance.read': 'Read company asset books, financial profiles, depreciation, disposal, and policy records',
    'finance.book.manage': 'Create and configure company accounting books',
    'finance.profile.manage': 'Configure, edit, and prospectively adjust asset financial profiles',
    'finance.policy.manage': 'Create and edit draft category financial policy versions',
    'finance.policy.approve': 'Approve and activate draft category financial policy versions (maker-checker enforced)',
    'finance.period.manage': 'Generate fiscal-year and custom accounting periods',
    'finance.period.close': 'Close and reopen company accounting periods',
    'finance.period.hard_lock': 'Request and approve irreversible hard-lock on closed accounting periods (maker-checker enforced)',
    'finance.depreciation.post': 'Post single and batch depreciation entries',
    'finance.depreciation.approve': 'Approve validated depreciation runs and acknowledge terminal exceptions (maker-checker enforced)',
    'finance.depreciation.reverse': 'Post append-only compensating reversal entries for open-period depreciation entries',
    'finance.asset.hfs_suspend': 'Suspend depreciation on assets classified as Held for Sale / Retired for Disposal',
    'finance.legal_recast.request': 'Request exceptional Court/NCLT legal-order recast under Companies Act Sec 130-131',
    'finance.legal_recast.approve': 'Approve and execute exceptional Court/NCLT legal-order recast (maker-checker enforced)',
    'finance.disposal.request': 'Initiate or request asset disposals',
    'finance.disposal.approve': 'Approve pending asset disposals (maker-checker enforced)',
    'finance.journal.export': 'Export financial journals (reserved for Stage 3A)',
    'alerts.read': 'Read company lifecycle alerts and action centre',
    'alerts.manage': 'Acknowledge, assign, dismiss, and resolve company lifecycle alerts',
    'notifications.read': 'Read personal in-app notifications and delivery status',
    'notifications.manage': 'Mark notifications as read or archive them',
}

_ROLE_PERMISSIONS = {
    ('system', 'system_administrator'): set(_PERMISSIONS),
    ('company', 'company_administrator'): {
        'company.read', 'company.update', 'company.members.manage',
        'organization.read', 'organization.manage', 'asset.read', 'asset.create',
        'asset.update', 'asset.usage.manage', 'asset.history.read', 'audit.read',
        'asset.assignment.manage', 'procurement.read', 'procurement.manage', 'procurement.import', 'procurement.reverse',
        'maintenance.read', 'maintenance.manage', 'dashboard.read',
        'verification.read', 'verification.manage',
        'finance.read', 'finance.book.manage', 'finance.profile.manage',
        'finance.policy.manage', 'finance.policy.approve',
        'finance.period.manage', 'finance.period.close', 'finance.period.hard_lock',
        'finance.depreciation.post', 'finance.depreciation.approve', 'finance.depreciation.reverse',
        'finance.asset.hfs_suspend', 'finance.legal_recast.request', 'finance.legal_recast.approve',
        'finance.disposal.request', 'finance.disposal.approve',
        'finance.journal.export',
        'alerts.read', 'alerts.manage',
        'notifications.read', 'notifications.manage',
    },
    ('company', 'asset_manager'): {
        'company.read', 'organization.read', 'organization.manage', 'asset.read',
        'asset.create', 'asset.update', 'asset.usage.manage', 'asset.assignment.manage',
        'asset.history.read', 'procurement.read', 'procurement.manage', 'procurement.import', 'procurement.reverse',
        'maintenance.read', 'maintenance.manage', 'dashboard.read',
        'verification.read', 'verification.manage',
        'finance.read', 'finance.profile.manage', 'finance.policy.manage', 'finance.disposal.request',
        'alerts.read', 'alerts.manage',
        'notifications.read', 'notifications.manage',
    },
    ('company', 'it_support'): {
        'company.read', 'organization.read', 'asset.read', 'asset.update',
        'asset.usage.manage', 'asset.history.read', 'maintenance.read',
        'maintenance.manage', 'verification.read',
        'alerts.read', 'alerts.manage',
        'notifications.read', 'notifications.manage',
    },
    ('company', 'auditor'): {
        'company.read', 'organization.read', 'asset.read', 'asset.history.read', 'audit.read',
        'procurement.read', 'maintenance.read', 'dashboard.read', 'verification.read',
        'finance.read', 'finance.journal.export', 'alerts.read',
        'notifications.read', 'notifications.manage',
    },
    ('company', 'read_only_user'): {
        'company.read', 'organization.read', 'asset.read', 'asset.history.read', 'procurement.read',
        'maintenance.read', 'verification.read', 'finance.read', 'alerts.read',
        'notifications.read', 'notifications.manage',
    },
}

_ROLE_NAMES = {
    'system_administrator': 'System Administrator',
    'company_administrator': 'Company Administrator',
    'asset_manager': 'Asset Manager',
    'it_support': 'IT Support',
    'auditor': 'Auditor',
    'read_only_user': 'Read-only User',
}


def seed_security_defaults(db: Session, *, commit: bool = True) -> None:
    permissions = {row.code: row for row in db.scalars(select(Permission)).all()}
    for code, description in _PERMISSIONS.items():
        if code not in permissions:
            permission = Permission(code=code, description=description)
            db.add(permission)
            permissions[code] = permission
    db.flush()

    roles = {(row.scope, row.code): row for row in db.scalars(select(Role)).all()}
    for (scope, code), permission_codes in _ROLE_PERMISSIONS.items():
        role = roles.get((scope, code))
        if role is None:
            role = Role(scope=scope, code=code, name=_ROLE_NAMES[code])
            db.add(role)
            db.flush()
            db.execute(
                role_permissions.insert(),
                [
                    {'role_id': role.id, 'permission_id': permissions[permission_code].id}
                    for permission_code in sorted(permission_codes)
                ],
            )
        else:
            existing_perm_ids = set(
                db.scalars(
                    select(role_permissions.c.permission_id).where(role_permissions.c.role_id == role.id)
                ).all()
            )
            missing = [
                {'role_id': role.id, 'permission_id': permissions[p].id}
                for p in sorted(permission_codes)
                if p in permissions and permissions[p].id not in existing_perm_ids
            ]
            if missing:
                db.execute(role_permissions.insert(), missing)
    if commit:
        db.commit()
    else:
        db.flush()
