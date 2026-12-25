from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_security_event
from app.authentication import (
    accept_invitation,
    authenticate,
    create_password_reset_token,
    create_session,
    login_is_throttled,
    normalize_email,
    record_login_failure,
    reset_password_with_token,
)
from app.core.config import settings
from app.database import get_db
from app.models import Company, CompanyMembership, Role, User
from app.notification_service import EmailDeliveryService
from app.schemas import (
    CurrentMembershipRead,
    CurrentUserRead,
    InvitationAcceptRequest,
    LoginRequest,
    PasswordResetConfirmRequest,
    PasswordResetRequest,
)
from app.security import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    CurrentActor,
    current_actor,
    digest,
    permission_codes,
)

router = APIRouter(prefix='/auth', tags=['authentication'])


def _validate_origin(request: Request) -> None:
    origin = request.headers.get('origin')
    if origin is None:
        return

    allowed_origins = [o.rstrip('/').casefold() for o in settings.cors_origins_list]
    clean_origin = origin.rstrip('/').casefold()
    if clean_origin in allowed_origins:
        return

    # Nginx must explicitly forward the original host and scheme.
    forwarded_host = request.headers.get('x-forwarded-host')
    forwarded_proto = request.headers.get('x-forwarded-proto')

    if forwarded_host and forwarded_proto:
        first_host = forwarded_host.split(',')[0].strip()
        first_proto = forwarded_proto.split(',')[0].strip()
        expected_origin = f'{first_proto}://{first_host}'.rstrip('/').casefold()
        if clean_origin == expected_origin:
            return

    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail='Request origin is not allowed',
    )


@router.post('/login')
def login(payload: LoginRequest, request: Request, response: Response, db: Session = Depends(get_db)):
    _validate_origin(request)
    email = payload.email.strip().casefold()
    source = request.headers.get('x-real-ip') or (request.client.host if request.client else 'unknown')
    now = datetime.now(timezone.utc)
    if login_is_throttled(db, email, source, now):
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail='Too many login attempts; try again later')

    user = authenticate(db, email, payload.password)
    if user is None:
        record_login_failure(db, email, source, getattr(request.state, 'request_id', None))
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='Invalid email or password')

    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    auth_session, raw_token, raw_csrf = create_session(db, user)
    record_security_event(
        db,
        action='auth.login',
        entity_type='User',
        entity_id=str(user.id),
        actor_id=user.id,
        outcome='success',
    )
    db.commit()

    cookie_secure = settings.cookie_secure
    expires_at = auth_session.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    max_age = int((expires_at - now).total_seconds())
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=max_age,
        httponly=True,
        secure=cookie_secure,
        samesite='lax',
        path='/api/v1',
    )
    response.set_cookie(
        CSRF_COOKIE,
        raw_csrf,
        max_age=max_age,
        httponly=False,
        secure=cookie_secure,
        samesite='lax',
        path='/',
    )
    return {'status': 'authenticated'}


@router.get('/me', response_model=CurrentUserRead)
def read_current_user(
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(current_actor),
):
    system_permissions = sorted(permission_codes(db, actor.user.id))
    rows = db.execute(
        select(CompanyMembership, Company, Role)
        .join(Company, Company.id == CompanyMembership.company_id)
        .join(Role, Role.id == CompanyMembership.role_id)
        .where(
            CompanyMembership.user_id == actor.user.id,
            CompanyMembership.status == 'active',
            Company.is_active.is_(True),
        )
        .order_by(Company.name)
    ).all()
    memberships = [
        CurrentMembershipRead(
            company_id=membership.company_id,
            company_code=company.code,
            company_name=company.name,
            role_code=role.code,
            role_name=role.name,
            permissions=sorted(permission_codes(db, actor.user.id, membership.company_id)),
        )
        for membership, company, role in rows
    ]
    return CurrentUserRead(
        id=actor.user.id,
        email=actor.user.email,
        system_permissions=system_permissions,
        memberships=memberships,
    )


@router.post('/logout', status_code=status.HTTP_204_NO_CONTENT)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    actor: CurrentActor = Depends(current_actor),
):
    _validate_origin(request)
    actor.session.revoked_at = datetime.now(timezone.utc)
    record_security_event(
        db,
        action='auth.logout',
        entity_type='User',
        entity_id=str(actor.user.id),
        actor_id=actor.user.id,
        outcome='success',
    )
    db.commit()
    response.delete_cookie(SESSION_COOKIE, path='/api/v1', secure=settings.cookie_secure, httponly=True, samesite='lax')
    response.delete_cookie(CSRF_COOKIE, path='/', secure=settings.cookie_secure, httponly=False, samesite='lax')
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post('/invitations/accept')
def accept_user_invitation(
    payload: InvitationAcceptRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    _validate_origin(request)
    user = accept_invitation(db, payload.token, payload.password)
    if user is None:
        record_security_event(
            db,
            action='auth.invitation.accept',
            entity_type='UserInvitation',
            outcome='denied',
            changes={'reason': 'invalid_or_expired'},
        )
        db.commit()
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Invitation is invalid or expired')
    db.info['audit_actor_id'] = user.id
    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    record_security_event(
        db,
        action='auth.invitation.accept',
        entity_type='User',
        entity_id=str(user.id),
        actor_id=user.id,
        outcome='success',
    )
    db.commit()
    return {'status': 'invitation_accepted'}


@router.post('/password-reset/request')
def request_password_reset(
    payload: PasswordResetRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Issue a single-use password reset token via configured email delivery without account enumeration."""
    _validate_origin(request)
    email = normalize_email(payload.email)
    source = request.headers.get('x-real-ip') or (request.client.host if request.client else 'unknown')
    now = datetime.now(timezone.utc)
    if login_is_throttled(db, email, source, now):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail='Too many requests; please try again later',
        )

    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    user = db.scalar(select(User).where(User.email == email, User.is_active.is_(True)))
    if user is not None:
        reset_record, raw_token = create_password_reset_token(db, user)
        origin = settings.cors_origins_list[0].rstrip('/') if settings.cors_origins_list else ''
        reset_link = f'{origin}/reset-password?token={raw_token}' if origin else f'/reset-password?token={raw_token}'
        delivered, delivery_error = EmailDeliveryService.send_transactional_email(
            recipient=user.email,
            subject='MindZen ALCM — Password Reset Request',
            body=(
                'A password reset was requested for your MindZen ALCM account.\n\n'
                f'Reset link (valid for 1 hour, single-use): {reset_link}\n'
                f'Reset token: {raw_token}\n\n'
                'If you did not request this, you can safely ignore this message.'
            ),
        )
        record_security_event(
            db,
            action='auth.password_reset.requested',
            entity_type='PasswordResetToken',
            entity_id=str(reset_record.id),
            actor_id=user.id,
            outcome='success' if delivered else 'delivery_failed',
            changes={
                'delivery_mode': (settings.notification_email_mode or 'capture').lower(),
                'delivered': delivered,
                'error': delivery_error[:200] if delivery_error else None,
            },
        )
        db.commit()

    # Always return identical response to prevent account enumeration
    return {
        'status': 'accepted',
        'message': 'If an active account exists for that email, password reset instructions have been issued.',
    }


@router.post('/password-reset/confirm')
def confirm_password_reset(
    payload: PasswordResetConfirmRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    """Consume a single-use reset token, update the user's password, and revoke active sessions."""
    _validate_origin(request)
    db.info['audit_request_id'] = getattr(request.state, 'request_id', None)
    user = reset_password_with_token(db, payload.token, payload.password)
    if user is None:
        record_security_event(
            db,
            action='auth.password_reset.confirm',
            entity_type='PasswordResetToken',
            outcome='denied',
            changes={'reason': 'invalid_or_expired'},
        )
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='Password reset token is invalid, expired, or has already been used',
        )

    db.info['audit_actor_id'] = user.id
    record_security_event(
        db,
        action='auth.password_reset.completed',
        entity_type='User',
        entity_id=str(user.id),
        actor_id=user.id,
        outcome='success',
        changes={'sessions_revoked': True},
    )
    db.commit()
    return {'status': 'password_reset'}
