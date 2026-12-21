import json
import logging
from datetime import UTC, datetime
from typing import TextIO


def application_logger(stream: TextIO | None = None) -> logging.Logger:
    # Keep each app's handler independent so repeated factories do not duplicate log lines.
    logger = logging.Logger("tomato_live", level=logging.INFO)
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return logger


def log_event(logger: logging.Logger, level: int, event: str, **fields: str | int | float) -> None:
    logger.log(
        level,
        json.dumps(
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "level": logging.getLevelName(level),
                "event": event,
                **fields,
            }
        ),
    )
