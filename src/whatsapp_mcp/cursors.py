"""Opaque, versioned keyset cursors bound to a tool and a digest of its filter parameters.

A cursor carries only the version, tool name, a truncated SHA-256 digest of the normalized
filter parameters, and the (sort value, Z_PK) key; never raw filter values. It is not signed:
the client already has full read access to every allowed chat, so a forged key only lets it
page from a position it could reach anyway (the allowed-chat predicate is re-applied on
every call).
"""

import base64
import binascii
import hashlib
import json
import math
import re

from .errors import InvalidCursorError

CURSOR_VERSION = 1
_MAX_CURSOR_LEN = 2048
_B64URL = re.compile(r"[A-Za-z0-9_-]+")
_INT64_MIN, _INT64_MAX = -(2**63), 2**63 - 1


def _digest(params: dict[str, object]) -> str:
    raw = json.dumps(params, separators=(",", ":"), sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()[:16]


def encode_cursor(tool: str, params: dict[str, object], key: tuple[float | int, int]) -> str:
    payload = {
        "v": CURSOR_VERSION,
        "tool": tool,
        "f": _digest(params),
        "key": [float(key[0]), key[1]],
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _valid_key(key: object) -> bool:
    if not isinstance(key, list) or len(key) != 2:
        return False
    date, pk = key
    if not isinstance(date, float) or not math.isfinite(date):
        return False
    return isinstance(pk, int) and not isinstance(pk, bool) and _INT64_MIN <= pk <= _INT64_MAX


def decode_cursor(token: str, tool: str, params: dict[str, object]) -> tuple[float | int, int]:
    """Return the (sort value, Z_PK) key; reject anything not issued for this tool and params."""
    err = InvalidCursorError("Invalid cursor")
    if not isinstance(token, str) or not token or len(token) > _MAX_CURSOR_LEN:
        raise err
    if not _B64URL.fullmatch(token):
        raise err
    try:
        padded = token + "=" * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
    except binascii.Error, ValueError, UnicodeError, RecursionError:
        raise err from None
    if not isinstance(data, dict):
        raise err
    v = data.get("v")
    if not isinstance(v, int) or isinstance(v, bool) or v != CURSOR_VERSION:
        raise err
    t, f = data.get("tool"), data.get("f")
    if not isinstance(t, str) or t != tool or not isinstance(f, str) or f != _digest(params):
        raise err
    key = data.get("key")
    if not _valid_key(key):
        raise err
    return key[0], key[1]
