from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends

from app.actors.models import Actor, ActorRole
from app.api.dependencies import AppResources
from app.auth.dependencies import require_owner, require_roles
from app.locations.schemas import LocationPing, LocationResult
from app.locations.service import ingest_location
from app.realtime.http import AppHub

router = APIRouter(prefix="/api/riders", tags=["Rider locations"])


@router.post("/{id}/location")
async def update_location(
    id: UUID,
    ping: LocationPing,
    actor: Annotated[Actor, Depends(require_roles(ActorRole.RIDER))],
    resources: AppResources,
    hub: AppHub,
    background: BackgroundTasks,
) -> LocationResult:
    """Store a rider's current position and return the committed observation status."""
    require_owner(actor, id, conceal=True)
    result = await ingest_location(resources.sessions, actor.id, ping)
    if result.accepted:
        # The response confirms the database commit. Redis only wakes tracking readers.
        background.add_task(hub.publish_location, result.rider_id, result.revision)
    return result
