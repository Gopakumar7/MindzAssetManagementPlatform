from datetime import datetime, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.authentication import (
    assigned_permission_codes,
    create_invitation,
    create_password_reset_token,
    has_system_administrator,
    normalize_email,
)
from app.database import get_db
from app.models import (
    AssetBook,
    AuthSession,
    AuditEvent,
    Company,
    CompanyMembership,
    CompanyMembershipBookScope,
    CompanyMembershipScope,
    Permission,
    Role,
    Site,
    SystemRoleAssignment,
    User,
    UserInvitation,
    role_permissions,
)
from app.core.security_profile import security_profile_service
from app.schemas import (
    AdminPasswordResetResponse,
    AuditEventRead,
    InvitationCreateRequest,
    InvitationCreateResponse,
    MemberRead,
    MembershipBookScopeUpdateRequest,
    MembershipSiteScopeUpdateRequest,
    MembershipUpdateRequest,
    RolePermissionsUpdateRequest,
    RoleRead,
    SecurityProfileRead,
)
from app.security import (
    CurrentActor,
    actor_has_permission,
    current_actor,
    emit_scope_denied,
    get_actor_book_scope,
    get_actor_site_scope,
    is_company_permission,
    is_system_permission,
    permission_codes,
    require_permission,
)

router = APIRouter(prefix='/security', tags=['security administration'])


@router.get('/profile', response_model=SecurityProfileRead)
def read_security_profile(
    actor: CurrentActor = Depends(current_actor),
):
    """Return the active, deployment-configured security profile and enabled capabilities.

    Read-only: profile changes require an explicit deployment/configuration change.
    """
    _ = actor
    return security_profile_service.to_descriptor()


@router.post('/users/{user_id}/password-reset', response_model=AdminPasswordResetResponse, status_code=status.HTTP_201_CREATED)
def issue_admin_password_reset(
    user_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.users.manage')),
):
    """Issue a single-use, 1-hour password reset token for out-of-band SME admin recovery."""
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Active user not found')
    reset_record, raw_token = create_password_reset_token(db, user, requested_by_id=actor.user.id)
    record_security_event(
        db,
        action='security.user.password_reset.issued',
        entity_type='PasswordResetToken',
        entity_id=str(reset_record.id),
        actor_id=actor.user.id,
        outcome='success',
        changes={'target_user_id': str(user.id)},
    )
    db.commit()
    return AdminPasswordResetResponse(
        user_id=user.id,
        email=user.email,
        token=raw_token,
        expires_at=reset_record.expires_at,
    )


@router.get('/companies/{company_id}/roles', response_model=list[RoleRead])
def list_company_roles(
    company_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    roles = db.scalars(select(Role).where(Role.scope == 'company').order_by(Role.name)).all()
    return [
        RoleRead(code=role.code, name=role.name, scope=role.scope, permissions=sorted(assigned_permission_codes(db, role.id)))
        for role in roles
    ]


def _member_site_ids(db: Session, company_id: UUID, membership_id: UUID) -> list[UUID]:
    return sorted(
        db.scalars(
            select(CompanyMembershipScope.site_id).where(
                CompanyMembershipScope.company_id == company_id,
                CompanyMembershipScope.membership_id == membership_id,
            )
        ).all(),
        key=str,
    )


def _apply_member_site_scopes(
    db: Session,
    company_id: UUID,
    membership: CompanyMembership,
    site_ids: list[UUID],
    actor: CurrentActor,
) -> tuple[list[UUID], list[UUID]]:
    unique_ids = list(dict.fromkeys(site_ids))
    actor_scope = get_actor_site_scope(db, actor.user.id, company_id)
    if actor_scope is not None:
        if not unique_ids or not set(unique_ids).issubset(actor_scope):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail='Cannot grant site access outside your own authorised branch/site scope',
            )
    if unique_ids:
        valid_ids = set(
            db.scalars(
                select(Site.id).where(Site.company_id == company_id, Site.id.in_(unique_ids))
            ).all()
        )
        if len(valid_ids) != len(unique_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail='One or more site_ids do not belong to this company',
            )
    existing_rows = db.scalars(
        select(CompanyMembershipScope).where(
            CompanyMembershipScope.company_id == company_id,
            CompanyMembershipScope.membership_id == membership.id,
        )
    ).all()
    existing_by_site = {row.site_id: row for row in existing_rows}
    previous_ids = sorted(existing_by_site.keys(), key=str)
    target_set = set(unique_ids)

    for site_id, row in existing_by_site.items():
        if site_id not in target_set:
            db.delete(row)

    for sid in unique_ids:
        if sid not in existing_by_site:
            db.add(CompanyMembershipScope(company_id=company_id, membership_id=membership.id, site_id=sid))

    return previous_ids, sorted(unique_ids, key=str)


def _member_book_ids(db: Session, company_id: UUID, membership_id: UUID) -> list[UUID]:
    return sorted(
        db.scalars(
            select(CompanyMembershipBookScope.book_id).where(
                CompanyMembershipBookScope.company_id == company_id,
                CompanyMembershipBookScope.membership_id == membership_id,
                CompanyMembershipBookScope.is_active.is_(True),
            )
        ).all(),
        key=str,
    )


def _apply_member_book_scopes(
    db: Session,
    company_id: UUID,
    membership: CompanyMembership,
    book_ids: list[UUID],
    actor: CurrentActor,
) -> tuple[list[UUID], list[UUID]]:
    unique_ids = list(dict.fromkeys(book_ids))
    actor_book_scope = get_actor_book_scope(db, actor.user.id, company_id)
    if actor_book_scope is not None:
        if not unique_ids or not set(unique_ids).issubset(actor_book_scope):
            emit_scope_denied(
                db,
                actor_id=actor.user.id,
                company_id=company_id,
                scope_type='book',
                resource_type='CompanyMembership',
                resource_id=str(membership.id),
                attempted_action='security.member.book_scope_update',
                denial_reason='cannot_grant_book_access_outside_actor_scope',
                requested_scope=','.join(sorted(str(b) for b in unique_ids)) if unique_ids else 'unrestricted',
                allowed_scope=sorted(str(b) for b in actor_book_scope),
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail='Cannot grant book access outside your own authorised accounting book scope',
            )
    if unique_ids:
        valid_ids = set(
            db.scalars(
                select(AssetBook.id).where(AssetBook.company_id == company_id, AssetBook.id.in_(unique_ids))
            ).all()
        )
        if len(valid_ids) != len(unique_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail='One or more book_ids do not belong to this company',
            )
    existing_rows = db.scalars(
        select(CompanyMembershipBookScope).where(
            CompanyMembershipBookScope.company_id == company_id,
            CompanyMembershipBookScope.membership_id == membership.id,
        )
    ).all()
    existing_by_book = {row.book_id: row for row in existing_rows}
    previous_ids = sorted([bid for bid, row in existing_by_book.items() if row.is_active], key=str)
    target_set = set(unique_ids)

    for book_id, row in existing_by_book.items():
        if book_id not in target_set:
            db.delete(row)
        elif not row.is_active:
            row.is_active = True

    for bid in unique_ids:
        if bid not in existing_by_book:
            db.add(
                CompanyMembershipBookScope(
                    company_id=company_id,
                    membership_id=membership.id,
                    book_id=bid,
                    is_active=True,
                )
            )

    return previous_ids, sorted(unique_ids, key=str)


@router.get('/companies/{company_id}/members', response_model=list[MemberRead])
def list_members(
    company_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    rows = db.execute(
        select(CompanyMembership, User, Role)
        .join(User, User.id == CompanyMembership.user_id)
        .join(Role, Role.id == CompanyMembership.role_id)
        .where(CompanyMembership.company_id == company_id)
        .order_by(User.email)
    ).all()
    return [
        MemberRead(
            id=user.id,
            email=user.email,
            membership_id=membership.id,
            status=membership.status,
            role_code=role.code,
            role_name=role.name,
            allowed_site_ids=_member_site_ids(db, company_id, membership.id),
            allowed_book_ids=_member_book_ids(db, company_id, membership.id),
            created_at=membership.created_at,
        )
        for membership, user, role in rows
    ]


def _assert_unrestricted_membership_admin(
    db: Session,
    actor: CurrentActor,
    company_id: UUID,
    *,
    resource_id: str,
    attempted_action: str,
) -> None:
    """Prevent site-restricted or book-restricted actors from escalating privileges via membership administration."""
    site_scope = get_actor_site_scope(db, actor.user.id, company_id)
    if site_scope is not None:
        emit_scope_denied(
            db,
            actor_id=actor.user.id,
            company_id=company_id,
            scope_type='site',
            resource_type='CompanyMembership',
            resource_id=resource_id,
            attempted_action=attempted_action,
            denial_reason='site_restricted_actor_denied_membership_admin',
            allowed_scope=sorted(str(s) for s in site_scope),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Managing company memberships requires unrestricted branch/site scope',
        )
    book_scope = get_actor_book_scope(db, actor.user.id, company_id)
    if book_scope is not None:
        emit_scope_denied(
            db,
            actor_id=actor.user.id,
            company_id=company_id,
            scope_type='book',
            resource_type='CompanyMembership',
            resource_id=resource_id,
            attempted_action=attempted_action,
            denial_reason='book_restricted_actor_denied_membership_admin',
            allowed_scope=sorted(str(b) for b in book_scope),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Managing company memberships requires unrestricted accounting book scope',
        )


@router.post(
    '/companies/{company_id}/invitations',
    response_model=InvitationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def invite_member(
    company_id: UUID,
    payload: InvitationCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    _assert_unrestricted_membership_admin(
        db, actor, company_id, resource_id=str(company_id), attempted_action='security.member.invite'
    )
    role = db.scalar(select(Role).where(Role.code == payload.role_code, Role.scope == 'company'))
    if role is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='Unknown company role')
    normalized_email = normalize_email(payload.email)
    existing_user = db.scalar(select(User).where(User.email == normalized_email))
    if existing_user is not None and existing_user.id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='You cannot change your own membership')

    actor_permissions = permission_codes(db, actor.user.id, company_id)
    actor_permissions.update(permission_codes(db, actor.user.id))
    is_system_admin = actor_has_permission(db, actor.user.id, None, 'system.rbac.manage') or actor_has_permission(db, actor.user.id, None, 'system.users.manage')
    if not is_system_admin and not assigned_permission_codes(db, role.id).issubset(actor_permissions):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Cannot grant permissions you do not hold')
    if existing_user is not None and not existing_user.is_active and existing_user.password_hash is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='This account is inactive')

    try:
        membership, raw_token = create_invitation(
            db,
            email=normalized_email,
            company_id=company_id,
            role=role,
            assigned_by_id=actor.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    record_security_event(
        db,
        action='security.member.invited',
        entity_type='CompanyMembership',
        entity_id=str(membership.id),
        actor_id=actor.user.id,
        company_id=company_id,
        outcome='success',
        changes={'email': normalized_email, 'role_code': role.code},
    )
    db.commit()
    invitation = db.scalar(
        select(UserInvitation).where(UserInvitation.membership_id == membership.id, UserInvitation.accepted_at.is_(None))
        .order_by(UserInvitation.created_at.desc())
    )
    return InvitationCreateResponse(
        email=normalized_email,
        company_id=company_id,
        role_code=role.code,
        token=raw_token,
        expires_at=invitation.expires_at,
    )


@router.patch('/companies/{company_id}/members/{membership_id}', response_model=MemberRead)
def update_member(
    company_id: UUID,
    membership_id: UUID,
    payload: MembershipUpdateRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    _assert_unrestricted_membership_admin(
        db, actor, company_id, resource_id=str(membership_id), attempted_action='security.member.update'
    )
    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.id == membership_id,
            CompanyMembership.company_id == company_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Membership not found')
    if membership.user_id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='You cannot change your own membership')

    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='No membership changes supplied')

    # Validate role_code before any session mutations
    target_role: Role | None = None
    if 'role_code' in changes:
        target_role = db.scalar(select(Role).where(Role.code == changes['role_code'], Role.scope == 'company'))
        if target_role is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='Unknown company role')
        actor_permissions = permission_codes(db, actor.user.id, company_id)
        actor_permissions.update(permission_codes(db, actor.user.id))
        if not assigned_permission_codes(db, target_role.id).issubset(actor_permissions):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Cannot grant permissions you do not hold')

    event_changes = {
        k: ([str(v) for v in val] if k in ('allowed_site_ids', 'allowed_book_ids') and val is not None else val)
        for k, val in changes.items()
    }
    if 'allowed_site_ids' in changes and changes['allowed_site_ids'] is not None:
        previous_sites, updated_sites = _apply_member_site_scopes(
            db, company_id, membership, changes['allowed_site_ids'], actor
        )
        event_changes['previous_site_ids'] = [str(s) for s in previous_sites]
        event_changes['allowed_site_ids'] = [str(s) for s in updated_sites]
    if 'allowed_book_ids' in changes and changes['allowed_book_ids'] is not None:
        previous_books, updated_books = _apply_member_book_scopes(
            db, company_id, membership, changes['allowed_book_ids'], actor
        )
        event_changes['previous_book_ids'] = [str(b) for b in previous_books]
        event_changes['allowed_book_ids'] = [str(b) for b in updated_books]

    if target_role is not None:
        membership.role_id = target_role.id
    if changes.get('status') == 'revoked':
        membership.status = 'revoked'
        now = datetime.now(timezone.utc)
        for invitation in db.scalars(
            select(UserInvitation).where(
                UserInvitation.membership_id == membership.id,
                UserInvitation.accepted_at.is_(None),
                UserInvitation.revoked_at.is_(None),
            )
        ).all():
            invitation.revoked_at = now
    record_security_event(
        db,
        action='security.member.updated',
        entity_type='CompanyMembership',
        entity_id=str(membership.id),
        actor_id=actor.user.id,
        company_id=company_id,
        outcome='success',
        changes=event_changes,
    )
    db.commit()
    user = db.get(User, membership.user_id)
    role = db.get(Role, membership.role_id)
    return MemberRead(
        id=user.id,
        email=user.email,
        membership_id=membership.id,
        status=membership.status,
        role_code=role.code,
        role_name=role.name,
        allowed_site_ids=_member_site_ids(db, company_id, membership.id),
        allowed_book_ids=_member_book_ids(db, company_id, membership.id),
        created_at=membership.created_at,
    )


@router.put('/companies/{company_id}/members/{membership_id}/sites', response_model=MemberRead)
def set_member_site_scopes(
    company_id: UUID,
    membership_id: UUID,
    payload: MembershipSiteScopeUpdateRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    _assert_unrestricted_membership_admin(
        db, actor, company_id, resource_id=str(membership_id), attempted_action='security.member.site_scope_update'
    )
    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.id == membership_id,
            CompanyMembership.company_id == company_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Membership not found')
    if membership.user_id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='You cannot change your own membership')
    previous_sites, updated_sites = _apply_member_site_scopes(
        db, company_id, membership, payload.site_ids, actor
    )
    if previous_sites != updated_sites:
        record_security_event(
            db,
            action='security.member.site_scope_updated',
            entity_type='CompanyMembership',
            entity_id=str(membership.id),
            actor_id=actor.user.id,
            company_id=company_id,
            outcome='success',
            changes={
                'previous_site_ids': [str(s) for s in previous_sites],
                'allowed_site_ids': [str(s) for s in updated_sites],
            },
        )
    db.commit()
    user = db.get(User, membership.user_id)
    role = db.get(Role, membership.role_id)
    return MemberRead(
        id=user.id,
        email=user.email,
        membership_id=membership.id,
        status=membership.status,
        role_code=role.code,
        role_name=role.name,
        allowed_site_ids=updated_sites,
        allowed_book_ids=_member_book_ids(db, company_id, membership.id),
        created_at=membership.created_at,
    )


@router.put('/companies/{company_id}/members/{membership_id}/books', response_model=MemberRead)
def set_member_book_scopes(
    company_id: UUID,
    membership_id: UUID,
    payload: MembershipBookScopeUpdateRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('company.members.manage')),
):
    _assert_unrestricted_membership_admin(
        db, actor, company_id, resource_id=str(membership_id), attempted_action='security.member.book_scope_update'
    )
    membership = db.scalar(
        select(CompanyMembership).where(
            CompanyMembership.id == membership_id,
            CompanyMembership.company_id == company_id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Membership not found')
    if membership.user_id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='You cannot change your own membership')
    previous_books, updated_books = _apply_member_book_scopes(
        db, company_id, membership, payload.book_ids, actor
    )
    if previous_books != updated_books:
        record_security_event(
            db,
            action='security.member.book_scope_updated',
            entity_type='CompanyMembership',
            entity_id=str(membership.id),
            actor_id=actor.user.id,
            company_id=company_id,
            outcome='success',
            changes={
                'previous_book_ids': [str(b) for b in previous_books],
                'allowed_book_ids': [str(b) for b in updated_books],
            },
        )
    db.commit()
    user = db.get(User, membership.user_id)
    role = db.get(Role, membership.role_id)
    return MemberRead(
        id=user.id,
        email=user.email,
        membership_id=membership.id,
        status=membership.status,
        role_code=role.code,
        role_name=role.name,
        allowed_site_ids=_member_site_ids(db, company_id, membership.id),
        allowed_book_ids=updated_books,
        created_at=membership.created_at,
    )


@router.post('/system-administrators/{user_id}', status_code=status.HTTP_204_NO_CONTENT)
def assign_system_administrator(
    user_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.users.manage')),
):
    user = db.get(User, user_id)
    role = db.scalar(select(Role).where(Role.code == 'system_administrator', Role.scope == 'system'))
    if user is None or not user.is_active or role is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Active user not found')
    existing = db.scalar(
        select(SystemRoleAssignment.id).where(
            SystemRoleAssignment.user_id == user.id,
            SystemRoleAssignment.role_id == role.id,
        )
    )
    if existing is None:
        db.add(SystemRoleAssignment(user_id=user.id, role_id=role.id, assigned_by_id=actor.user.id))
        record_security_event(
            db,
            action='security.system_admin.assigned',
            entity_type='User',
            entity_id=str(user.id),
            actor_id=actor.user.id,
            outcome='success',
        )
        db.commit()
    return None


@router.delete('/system-administrators/{user_id}', status_code=status.HTTP_204_NO_CONTENT)
def revoke_system_administrator(
    user_id: UUID,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.users.manage')),
):
    if user_id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Administrators cannot revoke their own system role')
    role = db.scalar(select(Role).where(Role.code == 'system_administrator', Role.scope == 'system'))
    assignment = db.scalar(
        select(SystemRoleAssignment).where(
            SystemRoleAssignment.user_id == user_id,
            SystemRoleAssignment.role_id == role.id,
        )
    ) if role is not None else None
    if assignment is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='System administrator not found')
    db.delete(assignment)
    if not has_system_administrator(db):
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='At least one system administrator must remain')
    record_security_event(
        db,
        action='security.system_admin.revoked',
        entity_type='User',
        entity_id=str(user_id),
        actor_id=actor.user.id,
        outcome='success',
    )
    db.commit()
    return None


@router.patch('/users/{user_id}/active', status_code=status.HTTP_204_NO_CONTENT)
def set_user_active(
    user_id: UUID,
    active: bool = Query(...),
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.users.manage')),
):
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='User not found')
    if not active and user.id == actor.user.id:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='Administrators cannot deactivate themselves')
    user.is_active = active
    if not active:
        db.flush()
        if not has_system_administrator(db):
            db.rollback()
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail='At least one active system administrator must remain')
        for session in db.scalars(
            select(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        ).all():
            session.revoked_at = datetime.now(timezone.utc)
        pending_memberships = db.scalars(
            select(CompanyMembership).where(
                CompanyMembership.user_id == user_id,
                CompanyMembership.status == 'pending',
            )
        ).all()
        pending_ids = [membership.id for membership in pending_memberships]
        for membership in pending_memberships:
            membership.status = 'revoked'
        if pending_ids:
            for invitation in db.scalars(
                select(UserInvitation).where(
                    UserInvitation.membership_id.in_(pending_ids),
                    UserInvitation.accepted_at.is_(None),
                    UserInvitation.revoked_at.is_(None),
                )
            ).all():
                invitation.revoked_at = datetime.now(timezone.utc)
    record_security_event(
        db,
        action='security.user.status_updated',
        entity_type='User',
        entity_id=str(user.id),
        actor_id=actor.user.id,
        outcome='success',
        changes={'is_active': active},
    )
    db.commit()
    return None


@router.get('/roles', response_model=list[RoleRead])
def list_roles(
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.rbac.manage')),
):
    roles = db.scalars(select(Role).order_by(Role.scope, Role.name)).all()
    return [
        RoleRead(code=role.code, name=role.name, scope=role.scope, permissions=sorted(assigned_permission_codes(db, role.id)))
        for role in roles
    ]


@router.put('/roles/{role_code}/permissions', response_model=RoleRead)
def update_role_permissions(
    role_code: str,
    payload: RolePermissionsUpdateRequest,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(require_permission('system.rbac.manage')),
):
    role = db.scalar(select(Role).where(Role.code == role_code))
    if role is None or role.code == 'system_administrator':
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Role not found or immutable')
    new_codes = set(payload.permissions)
    permissions = db.scalars(select(Permission).where(Permission.code.in_(new_codes))).all()
    if {permission.code for permission in permissions} != new_codes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail='Unknown permission identifier')
    if role.scope == 'company':
        system_scoped = sorted([c for c in new_codes if is_system_permission(c)])
        if system_scoped:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Cannot assign system-scoped permission(s) to company-scoped role '{role.code}': {', '.join(system_scoped)}",
            )
    elif role.scope == 'system':
        company_scoped = sorted([c for c in new_codes if is_company_permission(c)])
        if company_scoped:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Cannot assign company-scoped permission(s) to system-scoped role '{role.code}': {', '.join(company_scoped)}",
            )
    old_codes = assigned_permission_codes(db, role.id)
    db.execute(delete(role_permissions).where(role_permissions.c.role_id == role.id))
    db.execute(
        role_permissions.insert(),
        [{'role_id': role.id, 'permission_id': permission.id} for permission in permissions],
    )
    record_security_event(
        db,
        action='security.role.permissions.updated',
        entity_type='Role',
        entity_id=role.code,
        actor_id=actor.user.id,
        changes={'before': sorted(old_codes), 'after': sorted(new_codes)},
    )
    db.commit()
    return RoleRead(code=role.code, name=role.name, scope=role.scope, permissions=sorted(new_codes))


@router.get('/audit', response_model=list[AuditEventRead])
def list_audit_events(
    company_id: UUID | None = None,
    actor_id: UUID | None = None,
    action: str | None = Query(default=None, max_length=100),
    limit: int = Query(default=100, ge=1, le=500),
    before: datetime | None = None,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(current_actor),
):
    if company_id is None:
        if not actor_has_permission(db, actor.user.id, None, 'audit.read'):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Specify an authorized company scope')
    else:
        company = db.get(Company, company_id)
        if (
            company is None
            or (not company.is_active and not actor_has_permission(db, actor.user.id, None, 'system.companies.manage'))
            or not actor_has_permission(db, actor.user.id, company_id, 'audit.read')
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Company not found')

    query = select(AuditEvent)
    if company_id is not None:
        query = query.where(AuditEvent.company_id == company_id)
    elif not actor_has_permission(db, actor.user.id, None, 'system.users.manage'):
        authorized_company_ids = db.scalars(
            select(CompanyMembership.company_id).where(
                CompanyMembership.user_id == actor.user.id,
                CompanyMembership.status == 'active',
            )
        ).all()
        query = query.where(AuditEvent.company_id.in_(authorized_company_ids))
    if actor_id is not None:
        query = query.where(AuditEvent.actor_id == actor_id)
    if action:
        query = query.where(AuditEvent.action == action)
    if before:
        query = query.where(AuditEvent.occurred_at < before)
    return db.scalars(query.order_by(AuditEvent.occurred_at.desc(), AuditEvent.id).limit(limit)).all()
