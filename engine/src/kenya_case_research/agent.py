"""Agent loop: continue on tool_use, stop on end_turn."""

from typing import Any, Callable

from . import config
from .checkpoints import sanitize_query
from .prompts import SYSTEM_PROMPT, TOOLS
from .session import ResearchSession
from .sources import CaseSource


def run(
    question: str,
    source: CaseSource,
    *,
    client: Any = None,
    input_fn: Callable[[str], str] = input,
    model: str | None = None,
    max_turns: int | None = None,
) -> str:
    """Run one research task. `client` and `input_fn` are injectable for testing."""
    safe_question = sanitize_query(question, input_fn)  # Checkpoint 1
    if safe_question is None:
        return "Cancelled before anything was sent."

    if client is None:
        import anthropic  # lazy: helpers can be used and tested without it

        client = anthropic.Anthropic()

    session = ResearchSession(source, input_fn)
    messages: list[dict[str, Any]] = [{"role": "user", "content": safe_question}]

    for _ in range(max_turns or config.MAX_TURNS):
        response = client.messages.create(
            model=model or config.model(), max_tokens=2048, system=SYSTEM_PROMPT,
            tools=TOOLS, messages=messages,
        )
        messages.append({"role": "assistant", "content": response.content})

        if response.stop_reason == "end_turn":
            final = "".join(b.text for b in response.content if b.type == "text")
            return final + "\n" + session.citation_audit(final)  # Checkpoint 3

        if response.stop_reason != "tool_use":
            return f"Stopped early: {response.stop_reason}"

        results = [session.handle(b) for b in response.content if b.type == "tool_use"]
        messages.append({"role": "user", "content": results})

    return "Stopped: max turns reached."
