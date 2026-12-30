"""Opaque cursors. Each list kind has its own prefix, so a cursor from one list cannot be
replayed against another."""

import base64
import binascii

from app.core.errors import ProblemError


def invalid_cursor() -> ProblemError:
    return ProblemError("request.invalid_cursor", "Invalid cursor", 422)


def encode_cursor(kind: str, value: str) -> str:
    return base64.urlsafe_b64encode(f"{kind}:{value}".encode()).decode()


def decode_cursor(cursor: str, kind: str) -> str:
    try:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
    except (binascii.Error, UnicodeDecodeError) as e:
        raise invalid_cursor() from e
    prefix, _, value = raw.partition(":")
    if prefix != kind:
        raise invalid_cursor()
    return value
