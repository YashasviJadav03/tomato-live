from typing import Annotated, cast

from fastapi import Depends, Request

from app.core.config import Settings
from app.core.resources import Resources


async def get_settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


async def get_resources(request: Request) -> Resources:
    return cast(Resources, request.app.state.resources)


AppSettings = Annotated[Settings, Depends(get_settings)]
AppResources = Annotated[Resources, Depends(get_resources)]
