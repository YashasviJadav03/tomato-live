"""Small SSE reader shared by the tracking smoke and network tests."""

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from httpx import Response


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    version: int | None
    data: dict[str, Any]


async def read_sse(response: Response) -> AsyncIterator[Event]:
    kind = "message"
    version = None
    data: list[str] = []
    async for line in response.aiter_lines():
        if not line:
            if data:
                yield Event(kind, version, json.loads("\n".join(data)))
            kind, version = "message", None
            data.clear()
        elif line.startswith(":"):
            yield Event("heartbeat", None, {})
        else:
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                kind = value
            elif field == "id":
                version = int(value)
            elif field == "data":
                data.append(value)


async def matching(events: AsyncIterator[Event], predicate: Callable[[Event], bool]) -> Event:
    async for event in events:
        if predicate(event):
            return event
    raise AssertionError("Tracking stream closed before the expected event")
