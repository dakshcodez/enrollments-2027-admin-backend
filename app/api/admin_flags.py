"""Admin controls for the enrollment cycle and portal availability."""

from fastapi import APIRouter, Depends

from app.admin.errors import http_errors
from app.admin.flags import FlagUpdate, update_flags
from app.auth.dependencies import get_current_admin
from app.config import Settings, get_settings
from app.db.models.app_flags import AppFlags
from app.db.repository import ConfigRepository
from app.dependencies import get_config_repository

router = APIRouter(
    prefix="/admin",
    tags=["admin-flags"],
    dependencies=[Depends(get_current_admin)],
)


@router.put("/flags", response_model=AppFlags, summary="Update enrollment flags")
def update_flags_endpoint(
    payload: FlagUpdate,
    settings: Settings = Depends(get_settings),
    config: ConfigRepository = Depends(get_config_repository),
) -> AppFlags:
    """Persist the supplied flags and return the complete configuration.

    Published rounds accept a comma-separated string or a list of round numbers.
    The response always uses a comma-separated string.
    """
    with http_errors():
        return update_flags(payload, settings, config)
