"""Adapter from the Anthropic SDK to the engine's ModelClient interface."""

import time
from typing import Any

from . import config
from .logs import get_logger
from .ports import ModelResponse

log = get_logger(__name__)


class AnthropicModelClient:
    """Created once and injected. `anthropic` is imported lazily so the engine's helpers
    can be used and tested without it."""

    def __init__(
        self, model: str | None = None, max_tokens: int = 2048, client: Any = None
    ) -> None:
        if client is None:
            import anthropic

            client = anthropic.Anthropic()
        self._client: Any = client
        self._model = model or config.model()
        self._max_tokens = max_tokens

    def create(
        self, *, system: str, tools: list[dict[str, Any]], messages: list[dict[str, Any]]
    ) -> ModelResponse:
        started = time.monotonic()
        try:
            resp = self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=system,
                tools=tools,
                messages=messages,
            )
        except Exception as e:
            log.error("model_call_failed", model=self._model, error_type=type(e).__name__)
            raise
        usage = getattr(resp, "usage", None)
        log.info(
            "model_call",
            model=self._model,
            stop_reason=resp.stop_reason,
            latency_ms=round((time.monotonic() - started) * 1000),
            input_tokens=getattr(usage, "input_tokens", None),
            output_tokens=getattr(usage, "output_tokens", None),
        )
        return ModelResponse(
            stop_reason=resp.stop_reason or "",
            content=[b.model_dump(exclude_none=True) for b in resp.content],
        )
