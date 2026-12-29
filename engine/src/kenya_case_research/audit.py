"""Append-only JSONL audit log. Treat the file as confidential firm material."""

import json
import time
from typing import Any

from . import config


def audit(event: dict[str, Any]) -> None:
    record = {**event, "ts": time.time()}
    with config.audit_path().open("a") as f:
        f.write(json.dumps(record) + "\n")
