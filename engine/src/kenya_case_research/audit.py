"""Append-only JSONL audit sink for the CLI. Treat the file as confidential firm material."""

import json
import time
from pathlib import Path

from . import config
from .ports import AuditEvent


class JsonlAuditSink:
    def __init__(self, path: Path | None = None) -> None:
        self._path = path

    def emit(self, event: AuditEvent) -> None:
        record = {"event": event.event, "actor": event.actor, **event.detail, "ts": time.time()}
        with (self._path or config.audit_path()).open("a") as f:
            f.write(json.dumps(record) + "\n")
