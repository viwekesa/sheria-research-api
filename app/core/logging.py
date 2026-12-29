"""Logging setup for the service: structlog everywhere, stdlib records routed through it."""

import logging
import sys
from typing import TextIO

import structlog
from kenya_case_research.logs import configure_logging

from .config import Settings

_MARK = "_kcr_handler"


def route_stdlib_logging(level: str, *, json_logs: bool, stream: TextIO | None = None) -> None:
    """Send stdlib/uvicorn logs through the same renderer. uvicorn's access log is silenced
    because it prints query strings; `RequestLogMiddleware` logs requests without them."""
    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer()
        if json_logs
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            foreign_pre_chain=[
                structlog.stdlib.add_log_level,
                structlog.processors.TimeStamper(fmt="iso", utc=True),
            ],
            processors=[structlog.stdlib.ProcessorFormatter.remove_processors_meta, renderer],
        )
    )
    setattr(handler, _MARK, True)
    root = logging.getLogger()
    root.handlers = [h for h in root.handlers if not getattr(h, _MARK, False)] + [handler]
    root.setLevel(logging.getLevelNamesMapping()[level.upper()])
    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
    access.disabled = True


def setup_logging(settings: Settings) -> None:
    configure_logging(settings.log_level, json_logs=settings.use_json_logs)
    route_stdlib_logging(settings.log_level, json_logs=settings.use_json_logs)
