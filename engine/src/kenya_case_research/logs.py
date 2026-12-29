"""Structured logging (structlog).

Rules, which mirror the project's confidentiality rules:
- Never log the raw question, the redacted question, model messages or judgment text.
  Log counts, lengths, citations, ids and statuses instead.
- `scrub_sensitive` is a backstop that blanks well-known sensitive keys; it does not
  replace discipline at the call site.
- Library code only calls `get_logger()`. The CLI and the web app call
  `configure_logging()` once at startup. Bind `run_id` / `firm_id` with
  `structlog.contextvars.bind_contextvars` and they appear on every line.
"""

import logging
import sys
from typing import Any, TextIO, cast

import structlog
from structlog.typing import EventDict, FilteringBoundLogger, Processor

SENSITIVE_KEYS = frozenset(
    {
        "question",
        "raw_question",
        "revised_question",
        "redacted_question",
        "query_sent",
        "messages",
        "text",
        "content",
        "quoted_passage",
        "quote",
        "proposition",
        "note",
    }
)


class _CurrentStderr:
    """Resolves `sys.stderr` on every write, so logs follow stderr redirection (tests, daemons)
    instead of holding a stream that may later be closed."""

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()


def scrub_sensitive(_logger: Any, _method: str, event_dict: EventDict) -> EventDict:
    for key in SENSITIVE_KEYS & event_dict.keys():
        event_dict[key] = "[omitted]"
    return event_dict


def configure_logging(
    level: str | int = "WARNING", *, json_logs: bool = False, stream: TextIO | None = None
) -> None:
    """Logs go to stderr by default so they never mix with prompts or program output."""
    level_no = level if isinstance(level, int) else logging.getLevelNamesMapping()[level.upper()]
    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        scrub_sensitive,
    ]
    if json_logs:
        processors += [structlog.processors.dict_tracebacks, structlog.processors.JSONRenderer()]
    else:
        processors.append(structlog.dev.ConsoleRenderer(colors=False))
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level_no),
        logger_factory=structlog.PrintLoggerFactory(file=stream or cast(TextIO, _CurrentStderr())),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> FilteringBoundLogger:
    if not structlog.is_configured():
        configure_logging()
    logger: FilteringBoundLogger = structlog.get_logger(name)
    return logger
