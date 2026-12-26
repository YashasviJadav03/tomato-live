"""Serve the release frontend from explicit UI paths on the API origin."""

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def mount_frontend(app: FastAPI) -> None:
    configured = os.getenv("TOMATO_WEB_ROOT")
    if not configured:
        return
    root = Path(configured)
    index = root / "index.html"
    if not index.is_file():
        raise RuntimeError("The configured frontend index is missing")

    async def page() -> FileResponse:
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    app.mount("/assets", StaticFiles(directory=root / "assets"), name="web-assets")
    for path in (
        "/",
        "/operations",
        "/customer",
        "/customer/{order_id}",
        "/rider",
        "/restaurant",
        "/signin",
        "/demo",
        "/engineering",
    ):
        app.add_api_route(path, page, methods=["GET", "HEAD"], include_in_schema=False)
