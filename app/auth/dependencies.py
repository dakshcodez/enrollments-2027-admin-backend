from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.auth.firebase import (
    FirebaseConfigurationError,
    TokenVerificationError,
    TokenVerificationUnavailable,
    verify_id_token,
)
from app.config import Settings, get_settings
from app.db.models import Admin, User
from app.db.repository import AdminsRepository, UsersRepository
from app.dependencies import get_admins_repository, get_users_repository

bearer_scheme = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class FirebaseClaims:
    """
    Subset of verified Firebase token claims used by the application
    """
    uid: str
    email: str
    name: str | None
    picture: str | None
    sign_in_provider: str


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_token_claims(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> FirebaseClaims:
    """
    Verify the bearer ID token and enforce the sign-in policy

    Policy, in order:
        1. Token must be present and structurally valid.
        2. Sign-in provider must be Google.
        3. Email must be verified.
        4. Email domain must be in ``ALLOWED_EMAIL_DOMAINS``.

    Raises:
        HTTPException: 401 for a missing/invalid/expired/revoked token;
            403 for a non-Google provider, unverified email, or disallowed
            domain; 503 if Firebase cannot be reached or is misconfigured.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _unauthorized("missing_token")

    try:
        decoded = verify_id_token(credentials.credentials)
    except TokenVerificationError as exc:
        raise _unauthorized("invalid_token") from exc
    except TokenVerificationUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth_unavailable",
        ) from exc
    except FirebaseConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="auth_unavailable",
        ) from exc

    firebase_claim = decoded.get("firebase") or {}
    provider = firebase_claim.get("sign_in_provider")
    if provider != "google.com":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="google_sign_in_required",
        )

    email = decoded.get("email")
    if not email or decoded.get("email_verified") is not True:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="email_not_verified",
        )

    domain = email.rsplit("@", 1)[-1].lower()
    if domain not in settings.allowed_email_domain_list:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="email_domain_not_allowed",
        )

    return FirebaseClaims(
        uid=decoded["uid"],
        email=email,
        name=decoded.get("name"),
        picture=decoded.get("picture"),
        sign_in_provider=provider,
    )


def get_current_user(
    claims: Annotated[FirebaseClaims, Depends(get_token_claims)],
    users: Annotated[UsersRepository, Depends(get_users_repository)],
) -> User:
    """Require a linked and fully registered student for applicant routes."""
    profile = users.get_user_by_firebase_uid(claims.uid)
    user = users.get_user(profile.id) if profile else None
    if user is None or user.firebase_uid != claims.uid:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="not_listed")
    if not user.username or not user.mobile_no:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="registration_required")
    return user


def resolve_admin(uid: str, admins: AdminsRepository) -> Admin | None:
    """Support both UID-keyed profiles and profiles with a separate linked UID."""
    admin = admins.get_admin(uid)
    if admin is not None and admin.firebase_uid in (None, uid):
        return admin
    linked = admins.get_admin_by_firebase_uid(uid)
    admin = admins.get_admin(linked.id) if linked else None
    return admin if admin and admin.firebase_uid == uid else None


def get_current_admin(
    claims: Annotated[FirebaseClaims, Depends(get_token_claims)],
    admins: Annotated[AdminsRepository, Depends(get_admins_repository)],
) -> Admin:
    """
    Return the preloaded admin for a verified token

    Raises:
        HTTPException: 403 with ``not_listed`` if the admin is not preloaded
            in the database.
    """
    admin = resolve_admin(claims.uid, admins)
    if admin is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="not_listed",
        )
    return admin
