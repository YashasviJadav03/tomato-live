from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources, AppSettings
from app.auth.dependencies import require_roles
from app.core.geography import geography_point
from app.dispatch.pressure import Pressure, measure_pressure

router = APIRouter(prefix="/api/admin/dispatch", tags=["Dispatch operations"])


@router.get("/pressure")
async def dispatch_pressure(
    lat: Annotated[float, Query(ge=-90, le=90, allow_inf_nan=False)],
    lng: Annotated[float, Query(ge=-180, le=180, allow_inf_nan=False)],
    actor: Annotated[Actor, Depends(require_roles(ActorRole.ADMIN))],
    resources: AppResources,
    settings: AppSettings,
) -> Pressure:
    async with resources.sessions() as session:
        return await measure_pressure(session, settings, geography_point(lat=lat, lng=lng))
