"""Find a quoted passage inside a judgment and return it with its surroundings.

Matching is the same as the verbatim check (whitespace, case, curly quotes and dashes are
normalised), but the returned text is the original wording from the judgment."""

from .citations import CHAR_MAP

DEFAULT_CONTEXT = 400


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Normalise like `norm_text`, remembering each output character's source index."""
    out: list[str] = []
    index: list[int] = []
    previous_space = True  # drops leading whitespace
    for i, raw in enumerate(text):
        ch = CHAR_MAP.get(raw, raw)
        if ch.isspace():
            if not previous_space:
                out.append(" ")
                index.append(i)
            previous_space = True
            continue
        previous_space = False
        for low in ch.lower():
            out.append(low)
            index.append(i)
    return "".join(out), index


def _normalise_quote(quote: str) -> str:
    return _normalise_with_map(quote)[0].strip()


def locate_quote(
    text: str, quote: str, context: int = DEFAULT_CONTEXT
) -> tuple[str, str, str] | None:
    """(before, match, after) in the judgment's own wording, or None if the quote is absent."""
    needle = _normalise_quote(quote)
    if not needle:
        return None
    haystack, index = _normalise_with_map(text)
    pos = haystack.find(needle)
    if pos < 0:
        return None
    start = index[pos]
    end = index[pos + len(needle) - 1] + 1
    return _before(text, start, context), text[start:end], _after(text, end, context)


def _before(text: str, start: int, context: int) -> str:
    lo = max(0, start - context)
    chunk = text[lo:start]
    if lo > 0:  # cut mid-word: drop the partial word
        cut = next((i for i, c in enumerate(chunk) if c.isspace()), None)
        chunk = chunk[cut + 1 :] if cut is not None else ""
    return chunk


def _after(text: str, end: int, context: int) -> str:
    hi = min(len(text), end + context)
    chunk = text[end:hi]
    if hi < len(text):
        cut = max((i for i, c in enumerate(chunk) if c.isspace()), default=None)
        chunk = chunk[:cut] if cut is not None else ""
    return chunk
