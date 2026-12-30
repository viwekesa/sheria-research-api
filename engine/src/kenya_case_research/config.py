"""Settings. Environment variables are read at call time so tests can override them."""

import os
from pathlib import Path

DEFAULT_MODEL = "claude-sonnet-5-5"  # change via KCR_MODEL or --model
CHUNK_CHARS = 15_000  # size of one read_case page
MAX_TURNS = 25  # runaway backstop; the loop normally ends on end_turn
SEARCH_LIMIT = 8


def model() -> str:
    return os.environ.get("KCR_MODEL", DEFAULT_MODEL)


def corpus_dir() -> Path:
    return Path(os.environ.get("CASE_CORPUS_DIR", "./corpus"))


def audit_path() -> Path:
    return Path(os.environ.get("KCR_AUDIT_FILE", "research_audit.jsonl"))
