from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.config import Settings
from app.dependencies import get_domains_repository, get_rounds_repository, get_runtime_settings
from app.db import DatabaseError
from app.db.repository import DomainsRepository, RoundsRepository
from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.db.models import RoundStatus


class SubdomainConfig(BaseModel):
    code: str
    name: str
    desc: str


class DomainConfig(BaseModel):
    code: str
    name: str
    desc: str
    subdomains: list[SubdomainConfig]


class ActiveRoundConfig(BaseModel):
    cycle: int
    number: int
    status: RoundStatus
    created_at: datetime
    last_modified_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ConfigFlags(BaseModel):
    enrollment_open: bool
    domain_selection_enabled: bool


class ConfigResponse(BaseModel):
    current_cycle: int | None
    ongoing_cycle: int | None
    flags: ConfigFlags
    domains: list[DomainConfig]
    active_round: ActiveRoundConfig | None


router = APIRouter(tags=["config"])


@router.get("/config", response_model=ConfigResponse, summary="Get public portal configuration")
async def get_config(
    settings: Settings = Depends(get_runtime_settings),
    domains_repository: DomainsRepository = Depends(get_domains_repository),
    rounds_repository: RoundsRepository = Depends(get_rounds_repository),
) -> ConfigResponse:
    """Return enrollment settings, catalog, and active round for the frontend."""
    try:
        domains = domains_repository.get_domains()
        subdomains = domains_repository.get_subdomains()
        active_round = rounds_repository.get_active_round(settings.current_cycle)
    except DatabaseError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="database_unavailable",
        ) from exc

    subdomains_by_domain: dict[str, list[SubdomainConfig]] = {}
    for subdomain in subdomains:
        subdomains_by_domain.setdefault(subdomain.domain_code, []).append(
            SubdomainConfig(code=subdomain.code, name=subdomain.name, desc=subdomain.desc)
        )

    return ConfigResponse(
        current_cycle=settings.current_cycle,
        ongoing_cycle=settings.current_cycle if settings.enrollment_open else None,
        flags=ConfigFlags(
            enrollment_open=settings.enrollment_open,
            domain_selection_enabled=settings.domain_selection_enabled,
        ),
        domains=[
            DomainConfig(
                code=domain.code,
                name=domain.name,
                desc=domain.desc,
                subdomains=subdomains_by_domain.get(domain.code, []),
            )
            for domain in domains
        ],
        active_round=(ActiveRoundConfig.model_validate(active_round) if active_round else None),
    )
