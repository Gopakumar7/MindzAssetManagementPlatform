from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import bindparam, false, select, text
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.database import get_db
from app.models import (
    Asset,
    AssetBook,
    AssetTransfer,
    AuthSession,
    Company,
    CompanyMembership,
    CompanyMembershipBookScope,
    CompanyMembershipScope,
    Location,
    Permission,
    Role,
    SystemRoleAssignment,
    User,
    VerificationCampaign,
    role_permissions,
)

SESSION_COOKIE = 'mindzen_session'
CSRF_COOKIE = 'mindzen_csrf'
CSRF_HEADER = 'X-CSRF-Token'

SYSTEM_PERMISSION_CODES = {
    'system.companies.manage',
    'system.users.manage',
    'system.rbac.manage',
    'company.create',
}


def is_system_permission(code: str) -> bool:
    """Determine if a permission code is platform/system-scoped."""
    return code.startswith('system.') or code == 'company.create'


def is_company_permission(code: str) -> bool:
    """Determine if a permission code is company-scoped."""
    return not is_system_permission(code)



@dataclass(frozen=True)
class CurrentActor:
    user: User
    session: AuthSession


def digest(value: str) -> str:
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _has_system_permission(db: Session, user_id: UUID, permission_code: str) -> bool:
    return db.scalar(
        select(Permission.id)
        .join(role_permissions, role_permissions.c.permission_id == Permission.id)
        .join(Role, Role.id == role_permissions.c.role_id)
        .join(SystemRoleAssignment, SystemRoleAssignment.role_id == Role.id)
        .where(
            SystemRoleAssignment.user_id == user_id,
            Role.scope == 'system',
            Permission.code == permission_code,
        )
    ) is not None


def actor_has_permission(
    db: Session,
    user_id: UUID,
    company_id: UUID | None,
    permission_code: str,
) -> bool:
    if _has_system_permission(db, user_id, permission_code):
        return True
    if company_id is None:
        return False
    return db.scalar(
        select(Permission.id)
        .join(role_permissions, role_permissions.c.permission_id == Permission.id)
        .join(Role, Role.id == role_permissions.c.role_id)
        .join(CompanyMembership, CompanyMembership.role_id == Role.id)
        .where(
            CompanyMembership.user_id == user_id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == 'active',
            Role.scope == 'company',
            Permission.code == permission_code,
        )
    ) is not None


def current_actor(request: Request, db: Session = Depends(get_db)) -> CurrentActor:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Authentication required')

    session = db.get(AuthSession, digest(raw_token))
    now = utc_now()
    expires_at = session.expires_at if session is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if session is None or session.revoked_at is not None or expires_at <= now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Authentication required')

    user = db.get(User, session.user_id)
    if user is None or not user.is_active or user.password_hash is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Authentication required')

    db.info['audit_actor_id'] = user.id
    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    if request.method.upper() in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        csrf_cookie = request.cookies.get(CSRF_COOKIE, '')
        csrf_header = request.headers.get(CSRF_HEADER, '')
        if (
            not csrf_cookie
            or not csrf_header
            or not hmac.compare_digest(csrf_cookie, csrf_header)
            or not hmac.compare_digest(digest(csrf_cookie), session.csrf_token_hash)
        ):
            record_security_event(
                db,
                action='auth.csrf',
                entity_type='API',
                entity_id=request.url.path,
                actor_id=user.id,
                outcome='denied',
                changes={'reason': 'csrf_validation_failed'},
            )
            db.commit()
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='CSRF validation failed')

    request.state.current_actor = user
    return CurrentActor(user=user, session=session)


def require_permission(permission_code: str):
    def dependency(
        request: Request,
        db: Session = Depends(get_db),
        actor: CurrentActor = Depends(current_actor),
    ) -> CurrentActor:
        raw_company_id = request.path_params.get('company_id')
        company_id: UUID | None = None
        if raw_company_id is not None:
            try:
                company_id = UUID(str(raw_company_id))
            except ValueError as exc:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Company not found') from exc
            company = db.get(Company, company_id)
            if company is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Company not found')
            system_company_manager = _has_system_permission(db, actor.user.id, 'system.companies.manage')
            if not company.is_active and not (
                permission_code == 'company.update' and system_company_manager
            ):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Company not found')
            if not system_company_manager and not actor_has_permission(db, actor.user.id, company_id, 'company.read'):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail='Company not found')

        if not actor_has_permission(db, actor.user.id, company_id, permission_code):
            record_security_event(
                db,
                action='authz.denied',
                entity_type='API',
                entity_id=request.url.path,
                actor_id=actor.user.id,
                company_id=company_id,
                outcome='denied',
                changes={'permission': permission_code},
            )
            db.commit()
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='Insufficient permission')
        return actor

    return dependency


def permission_codes(db: Session, user_id: UUID, company_id: UUID | None = None) -> set[str]:
    query = (
        select(Permission.code)
        .join(role_permissions, role_permissions.c.permission_id == Permission.id)
        .join(Role, Role.id == role_permissions.c.role_id)
    )
    if company_id is None:
        query = query.join(SystemRoleAssignment, SystemRoleAssignment.role_id == Role.id).where(
            SystemRoleAssignment.user_id == user_id,
            Role.scope == 'system',
        )
    else:
        query = query.join(CompanyMembership, CompanyMembership.role_id == Role.id).where(
            CompanyMembership.user_id == user_id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == 'active',
            Role.scope == 'company',
        )
    return set(db.scalars(query).all())


def get_actor_site_scope(db: Session, user_id: UUID, company_id: UUID) -> frozenset[UUID] | None:
    """Return the server-side authorised site_id set for user_id in company_id.

    Returns None when the actor has unrestricted company-wide access (system
    administrator or active company membership with no branch/site restrictions).
    """
    if _has_system_permission(db, user_id, 'system.companies.manage'):
        return None
    membership_id = db.scalar(
        select(CompanyMembership.id).where(
            CompanyMembership.user_id == user_id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == 'active',
        )
    )
    if membership_id is None:
        return frozenset()
    scoped_site_ids = list(
        db.scalars(
            select(CompanyMembershipScope.site_id).where(
                CompanyMembershipScope.company_id == company_id,
                CompanyMembershipScope.membership_id == membership_id,
            )
        ).all()
    )
    if not scoped_site_ids:
        return None
    return frozenset(scoped_site_ids)


def emit_scope_denied(
    db: Session,
    *,
    actor_id: UUID,
    company_id: UUID,
    scope_type: str,
    resource_type: str,
    resource_id: str,
    attempted_action: str,
    denial_reason: str,
    requested_scope: str | None = None,
    allowed_scope: list[str] | None = None,
) -> None:
    """Emit structured, privacy-safe `authz.scope.denied` telemetry (N-3).

    Always rolls back any uncommitted session state before recording the refusal so
    a denied request can never partially commit earlier mutations.
    """
    db.rollback()
    changes: dict[str, object] = {
        'scope_type': scope_type,
        'attempted_action': attempted_action,
        'denial_reason': denial_reason,
    }
    if requested_scope is not None:
        changes['requested_scope'] = requested_scope
    if allowed_scope is not None:
        changes['allowed_scope_count'] = len(allowed_scope)
        # Bound list cardinality to avoid unbounded log payloads
        changes['allowed_scope_ids'] = allowed_scope[:25]
    record_security_event(
        db,
        action='authz.scope.denied',
        entity_type=resource_type,
        entity_id=resource_id,
        actor_id=actor_id,
        company_id=company_id,
        outcome='denied',
        changes=changes,
    )
    db.commit()


def emit_sod_denied(
    db: Session,
    *,
    actor_id: UUID,
    company_id: UUID,
    control_name: str,
    resource_type: str,
    resource_id: str,
    attempted_action: str,
    denial_reason: str,
    maker_id: UUID | None = None,
) -> None:
    """Emit structured, privacy-safe `authz.sod.denied` telemetry for Segregation of Duties refusals (S1-CP4).

    Always rolls back any uncommitted session state before recording the refusal.
    """
    db.rollback()
    changes: dict[str, object] = {
        'control_name': control_name,
        'attempted_action': attempted_action,
        'denial_reason': denial_reason,
    }
    if maker_id is not None:
        changes['maker_id'] = str(maker_id)
    record_security_event(
        db,
        action='authz.sod.denied',
        entity_type=resource_type,
        entity_id=resource_id,
        actor_id=actor_id,
        company_id=company_id,
        outcome='denied',
        changes=changes,
    )
    db.commit()


def _deny_site_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    site_id: UUID | None,
    allowed_sites: frozenset[UUID],
    *,
    entity_type: str = 'Asset',
    entity_id: str | None = None,
) -> None:
    emit_scope_denied(
        db,
        actor_id=user_id,
        company_id=company_id,
        scope_type='site',
        resource_type=entity_type,
        resource_id=entity_id or (str(site_id) if site_id else 'unassigned'),
        attempted_action='site_scoped_access',
        denial_reason='site_not_in_actor_scope',
        requested_scope=str(site_id) if site_id else None,
        allowed_scope=sorted(str(sid) for sid in allowed_sites),
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail='Access restricted to authorised branch/site scope',
    )


def assert_company_wide_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    *,
    resource_type: str = 'Company',
    resource_id: str | None = None,
    attempted_action: str = 'company_wide_operation',
    detail: str = 'This company-wide operation requires unrestricted company-level access',
) -> None:
    """Enforce unrestricted company-level scope and emit structured `authz.scope.denied` on refusal (N-2/N-3)."""
    allowed_sites = get_actor_site_scope(db, user_id, company_id)
    if allowed_sites is not None:
        emit_scope_denied(
            db,
            actor_id=user_id,
            company_id=company_id,
            scope_type='company_wide',
            resource_type=resource_type,
            resource_id=resource_id or str(company_id),
            attempted_action=attempted_action,
            denial_reason='site_restricted_actor_denied_company_wide_operation',
            allowed_scope=sorted(str(sid) for sid in allowed_sites),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=detail,
        )


def assert_site_in_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    site_id: UUID | None,
    *,
    entity_type: str = 'Asset',
    entity_id: str | None = None,
) -> frozenset[UUID] | None:
    """Enforce branch/site-level access restrictions server-side."""
    allowed_sites = get_actor_site_scope(db, user_id, company_id)
    if allowed_sites is None:
        return None
    if site_id is None or site_id not in allowed_sites:
        _deny_site_scope(
            db,
            user_id,
            company_id,
            site_id,
            allowed_sites,
            entity_type=entity_type,
            entity_id=entity_id,
        )
    return allowed_sites


def assert_sites_in_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    site_ids: Iterable[UUID | None],
    *,
    entity_type: str = 'Asset',
    entity_id: str | None = None,
) -> frozenset[UUID] | None:
    """Enforce that every site_id in site_ids is non-null and within the actor's authorised site scope."""
    allowed_sites = get_actor_site_scope(db, user_id, company_id)
    if allowed_sites is None:
        return None
    for sid in site_ids:
        if sid is None or sid not in allowed_sites:
            _deny_site_scope(
                db,
                user_id,
                company_id,
                sid,
                allowed_sites,
                entity_type=entity_type,
                entity_id=entity_id,
            )
    return allowed_sites


def get_actor_book_scope(db: Session, user_id: UUID, company_id: UUID) -> frozenset[UUID] | None:
    """Return the server-side authorised AssetBook IDs for user_id in company_id.

    Returns None when the actor has unrestricted access to all books in the company
    (system administrator or active company membership with no active book restrictions).
    """
    if _has_system_permission(db, user_id, 'system.companies.manage'):
        return None
    membership_id = db.scalar(
        select(CompanyMembership.id).where(
            CompanyMembership.user_id == user_id,
            CompanyMembership.company_id == company_id,
            CompanyMembership.status == 'active',
        )
    )
    if membership_id is None:
        return frozenset()
    scope_rows = list(
        db.execute(
            select(
                CompanyMembershipBookScope.book_id,
                CompanyMembershipBookScope.is_active,
            ).where(
                CompanyMembershipBookScope.company_id == company_id,
                CompanyMembershipBookScope.membership_id == membership_id,
            )
        ).all()
    )
    # Fail-closed: None (unrestricted) ONLY when zero book scope rows exist;
    # if scope rows exist but all are inactive, return empty frozenset (deny all).
    if not scope_rows:
        return None
    return frozenset(row.book_id for row in scope_rows if row.is_active)


def assert_book_in_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    book_id: UUID,
    *,
    entity_type: str = 'AssetBook',
    entity_id: str | None = None,
) -> frozenset[UUID] | None:
    """Enforce book-level access restrictions server-side with structured `authz.scope.denied` telemetry."""
    allowed_books = get_actor_book_scope(db, user_id, company_id)
    if allowed_books is None:
        return None
    if book_id not in allowed_books:
        emit_scope_denied(
            db,
            actor_id=user_id,
            company_id=company_id,
            scope_type='book',
            resource_type=entity_type,
            resource_id=entity_id or str(book_id),
            attempted_action='book_scoped_access',
            denial_reason='book_not_in_actor_scope',
            requested_scope=str(book_id),
            allowed_scope=sorted(str(bid) for bid in allowed_books),
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail='Access restricted to authorised accounting book scope',
        )
    return allowed_books


def apply_site_id_scope(stmt, column, allowed_site_ids: frozenset[UUID] | None):
    """Apply server-side branch/site filtering to any SQLAlchemy statement on a site_id column."""
    if allowed_site_ids is None:
        return stmt
    return stmt.where(column.in_(allowed_site_ids))


def apply_asset_site_scope(stmt, allowed_site_ids: frozenset[UUID] | None):
    """Apply server-side branch/site filtering to any SQLAlchemy statement referencing Asset."""
    return apply_site_id_scope(stmt, Asset.site_id, allowed_site_ids)


def apply_transfer_site_scope(stmt, allowed_site_ids: frozenset[UUID] | None):
    """Apply strict both-endpoint branch/site filtering to any statement referencing AssetTransfer.

    A branch-restricted actor may only view transfers where BOTH source_site_id and
    destination_site_id belong to their authorised site scope, preventing leakage of
    unauthorised site identifiers, locations, departments, or custodians.
    """
    if allowed_site_ids is None:
        return stmt
    return stmt.where(
        AssetTransfer.source_site_id.in_(allowed_site_ids),
        AssetTransfer.destination_site_id.in_(allowed_site_ids),
    )


def get_allowed_location_ids(
    db: Session,
    company_id: UUID,
    allowed_site_ids: frozenset[UUID] | None,
) -> frozenset[UUID] | None:
    """Return all Location IDs belonging to allowed_site_ids within company_id, or None if unrestricted."""
    if allowed_site_ids is None:
        return None
    if not allowed_site_ids:
        return frozenset()
    return frozenset(
        db.scalars(
            select(Location.id).where(
                Location.company_id == company_id,
                Location.site_id.in_(allowed_site_ids),
            )
        ).all()
    )


def is_campaign_in_site_scope(
    db: Session,
    company_id: UUID,
    scope_location_ids: list | None,
    allowed_site_ids: frozenset[UUID] | None,
) -> bool:
    """Return True if a verification campaign's location scope is fully within allowed_site_ids.

    Unrestricted actors (allowed_site_ids is None) have access to all campaigns.
    Branch-restricted actors may only access campaigns explicitly scoped exclusively
    to locations within their permitted sites.
    """
    if allowed_site_ids is None:
        return True
    if not scope_location_ids:
        return False
    allowed_locs = get_allowed_location_ids(db, company_id, allowed_site_ids) or frozenset()
    parsed_ids: list[UUID] = []
    for raw in scope_location_ids:
        try:
            parsed_ids.append(raw if isinstance(raw, UUID) else UUID(str(raw)))
        except ValueError:
            return False
    return bool(parsed_ids) and all(lid in allowed_locs for lid in parsed_ids)


def apply_campaign_site_scope(
    db: Session,
    stmt,
    company_id: UUID,
    allowed_site_ids: frozenset[UUID] | None,
):
    """Apply SQL-level branch/site filtering to any statement referencing VerificationCampaign.

    Unrestricted actors (allowed_site_ids is None) receive the statement unchanged.
    Branch-restricted actors only retrieve campaigns whose scope_location_ids JSON array is
    non-empty and contains exclusively locations belonging to allowed_site_ids, evaluated in
    SQL before rows are retrieved, aggregated, or paginated.
    """
    if allowed_site_ids is None:
        return stmt
    allowed_locs = get_allowed_location_ids(db, company_id, allowed_site_ids)
    if not allowed_locs:
        return stmt.where(false())
    allowed_loc_strs = sorted(str(lid) for lid in allowed_locs)
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind is not None else 'sqlite'
    if dialect_name == 'postgresql':
        array_len_sql = (
            "CASE WHEN json_typeof(verification_campaigns.scope_location_ids) = 'array' "
            "THEN json_array_length(verification_campaigns.scope_location_ids) "
            "ELSE 0 END > 0"
        )
        not_exists_sql = (
            "NOT EXISTS ("
            "SELECT 1 FROM json_array_elements_text("
            "CASE WHEN json_typeof(verification_campaigns.scope_location_ids) = 'array' "
            "THEN verification_campaigns.scope_location_ids "
            "ELSE '[]'::json END"
            ") AS _je(val) "
            "WHERE _je.val NOT IN :_allowed_campaign_loc_ids"
            ")"
        )
    else:
        array_len_sql = (
            "CASE WHEN json_type(verification_campaigns.scope_location_ids) = 'array' "
            "THEN json_array_length(verification_campaigns.scope_location_ids) "
            "ELSE 0 END > 0"
        )
        not_exists_sql = (
            "NOT EXISTS ("
            "SELECT 1 FROM json_each("
            "CASE WHEN json_type(verification_campaigns.scope_location_ids) = 'array' "
            "THEN verification_campaigns.scope_location_ids "
            "ELSE '[]' END"
            ") AS _je "
            "WHERE _je.value NOT IN :_allowed_campaign_loc_ids"
            ")"
        )
    return stmt.where(
        VerificationCampaign.scope_location_ids.is_not(None),
        text(array_len_sql),
        text(not_exists_sql).bindparams(
            bindparam('_allowed_campaign_loc_ids', value=allowed_loc_strs, expanding=True)
        ),
    )


def assert_campaign_in_scope(
    db: Session,
    user_id: UUID,
    company_id: UUID,
    campaign_id: UUID,
    scope_location_ids: list | None,
) -> frozenset[UUID] | None:
    """Enforce that a verification campaign is fully within the actor's authorised site scope."""
    allowed_sites = get_actor_site_scope(db, user_id, company_id)
    if allowed_sites is None:
        return None
    if not is_campaign_in_site_scope(db, company_id, scope_location_ids, allowed_sites):
        _deny_site_scope(
            db,
            user_id,
            company_id,
            None,
            allowed_sites,
            entity_type='VerificationCampaign',
            entity_id=str(campaign_id),
        )
    return allowed_sites
