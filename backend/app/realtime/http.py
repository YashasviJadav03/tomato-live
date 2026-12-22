from typing import Annotated, cast

from fastapi import Depends, Request

from app.realtime.hub import Hub


async def get_hub(request: Request) -> Hub:
    return cast(Hub, request.app.state.tracking_hub)


AppHub = Annotated[Hub, Depends(get_hub)]
