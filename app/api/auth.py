from __future__ import annotations

from fastapi import APIRouter, Depends

from app.auth.dependencies import FirebaseClaims, get_current_admin, get_token_claims
from app.auth.schemas import AdminOut, LoginResponse
from app.auth.service import login_admin
from app.db.models import Admin
from app.db.repository import AdminsRepository
from app.dependencies import get_admins_repository

router = APIRouter(prefix="/admin", tags=["admin-auth"])


@router.post("/login", response_model=LoginResponse, summary="Sign in as admin with Google")
async def login_endpoint(
    claims: FirebaseClaims = Depends(get_token_claims),
    admins: AdminsRepository = Depends(get_admins_repository),
) -> LoginResponse:
    """
    Authenticate an admin using their Firebase ID token and resolve their profile.

    Args:
        claims (FirebaseClaims): Verified claims extracted from the Firebase
            ID token.
        admins (AdminsRepository): Repository responsible for retrieving admin
            records from the database.

    Returns:
        LoginResponse: The authentication result containing the admin's
            registration status and profile information, if available.

    Raises:
        HTTPException (401): If the authentication token is missing, invalid,
            expired, or revoked.
        HTTPException (403): If the admin did not authenticate using Google,
            their email is unverified, or their email domain is not allowed.

    Response Status:
        200: Authentication successful. The response contains one of two
            possible statuses:
            - "registered": An existing admin profile was found.
            - "not_listed": No existing admin profile was found. The
              response includes available profile information.
        401: Authentication failed due to an invalid or missing token.
        403: The provider, email verification, or email domain failed the sign-in policy.
    """
    return login_admin(claims, admins)


@router.get("/me", response_model=LoginResponse, summary="Get current admin")
async def me_endpoint(
    admin: Admin = Depends(get_current_admin),
) -> LoginResponse:
    """Return the registered admin's profile.

    Raises:
        HTTPException (401): If the authentication token is missing, invalid,
            expired, or revoked.
        HTTPException (403): If the sign-in policy fails or the admin is
            not preloaded in the database ("not_listed").
    """
    return LoginResponse(status="registered", user=AdminOut.model_validate(admin))
