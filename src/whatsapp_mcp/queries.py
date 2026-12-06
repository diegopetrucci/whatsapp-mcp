"""Read-only query layer: list chats, search messages, read messages.

Every query ANDs the allowed-chat predicate (exclude list plus hidden/removed chats) into its
WHERE clause before ordering, LIMIT and cursor comparison, and re-applies it on every call.
Returns plain dataclasses; no MCP types. Message text is untrusted data.

Semantics
- Chats are ordered by (ZLASTMESSAGEDATE desc, Z_PK desc); chats without a date sort last.
  ZLASTMESSAGEDATE is mutable (live recency), so a chat that receives a message between pages
  may move and be skipped or repeated; pages are otherwise stable.
- Messages are ordered by (ZMESSAGEDATE desc, Z_PK desc) with strict tuple comparison, so equal
  timestamps never skip/duplicate and newly inserted (newer) messages do not shift older pages.
  Messages with a NULL or non-finite date are ignored; so are non-finite chat dates (sort last).
- Search is a literal substring match using SQLite LIKE, which case-folds ASCII only.
- ``since`` is inclusive, ``until`` exclusive (ISO-8601; naive values are UTC).
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import Config, allowed_chat_clause
from .cursors import decode_cursor, encode_cursor
from .db import connect
from .errors import ChatNotFoundError, InvalidArgumentError
from .timeutil import core_data_to_iso, iso_to_core_data

DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_TEXT_CHARS = 2000
MAX_QUERY_CHARS = 200
_NO_DATE = -1e18
_FINITE_MSG_DATE = "m.ZMESSAGEDATE BETWEEN -1e308 AND 1e308"

_CHAT_VISIBLE = "COALESCE(s.ZREMOVED, 0) = 0 AND COALESCE(s.ZHIDDEN, 0) = 0"
_SESSION_TYPES = {0: "direct", 1: "group"}
_PLACEHOLDERS = {
    1: "[image]",
    2: "[video]",
    3: "[audio]",
    4: "[contact]",
    5: "[location]",
    7: "[link]",
    8: "[document]",
    15: "[sticker]",
}
_UNSUPPORTED = "[unsupported message]"
# Types whose message text is exposed by _render_text: plain text (0) and placeholder types
# (text shown as the body or as a caption after the placeholder). Everything else is hidden.
_TEXT_VISIBLE_TYPES = tuple(sorted({0, *_PLACEHOLDERS}))
# Search may only match text that rendering exposes (single source of truth: the constants above).
_SEARCHABLE_TEXT = (
    f"m.ZMESSAGETYPE IN ({','.join(str(t) for t in _TEXT_VISIBLE_TYPES)}) "
    "AND m.ZTEXT IS NOT NULL AND m.ZTEXT <> ''"
)


@dataclass(frozen=True)
class Chat:
    chat_id: str
    name: str | None
    type: str
    archived: bool
    last_message_at: str | None


@dataclass(frozen=True)
class Message:
    chat_id: str
    chat_name: str | None
    timestamp: str | None
    is_from_me: bool
    sender_name: str | None
    sender_jid: str | None
    text: str
    truncated: bool


@dataclass(frozen=True)
class ChatPage:
    chats: list[Chat]
    next_cursor: str | None


@dataclass(frozen=True)
class MessagePage:
    messages: list[Message]
    next_cursor: str | None


@dataclass(frozen=True)
class ReadPage:
    """Chronological (oldest first) page. A cursor is None when that direction is exhausted."""

    messages: list[Message]
    older_cursor: str | None
    newer_cursor: str | None


def _limit(value: int | None) -> int:
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise InvalidArgumentError("limit must be a positive integer")
    return min(value, MAX_LIMIT)


def _like_pattern(text: str) -> str:
    esc = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


def _clean_query(value: str | None, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise InvalidArgumentError(f"{what} must not be blank")
    if "\x00" in value:
        raise InvalidArgumentError(f"{what} must not contain NUL characters")
    value = value.strip()
    if len(value) > MAX_QUERY_CHARS:
        raise InvalidArgumentError(f"{what} is too long")
    return value


def _parse_time(value: str | None, what: str) -> float | None:
    if value is None:
        return None
    try:
        return iso_to_core_data(value)
    except ValueError, TypeError, OverflowError:
        raise InvalidArgumentError(f"{what} must be an ISO-8601 timestamp") from None


def _require_chat(conn: sqlite3.Connection, config: Config, chat_id: str) -> None:
    """Raise one identical error for nonexistent, excluded, hidden and removed chats."""
    if not isinstance(chat_id, str) or not chat_id:
        raise ChatNotFoundError("Chat not found")
    clause, params = allowed_chat_clause(config.exclude_chats, "s")
    row = conn.execute(
        f"SELECT 1 FROM ZWACHATSESSION s WHERE s.ZCONTACTJID = ? AND {_CHAT_VISIBLE} AND {clause}",
        [chat_id, *params],
    ).fetchone()
    if row is None:
        raise ChatNotFoundError("Chat not found")


def _chat_from_row(row: tuple) -> Chat:
    jid, name, stype, archived, last = row
    return Chat(
        chat_id=jid,
        name=name,
        type=_SESSION_TYPES.get(stype, "other"),
        archived=bool(archived),
        last_message_at=core_data_to_iso(last),
    )


def list_chats(
    db_path: Path,
    config: Config,
    query: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> ChatPage:
    """List chats, most recently active first; optional literal name substring filter."""
    n = _limit(limit)
    if query is not None:
        query = _clean_query(query, "query")
    fparams: dict[str, object] = {"query": query}
    clause, cparams = allowed_chat_clause(config.exclude_chats, "s")
    where = [_CHAT_VISIBLE, clause, "s.ZCONTACTJID IS NOT NULL"]
    args: list[object] = list(cparams)
    if query is not None:
        where.append("s.ZPARTNERNAME LIKE ? ESCAPE '\\'")
        args.append(_like_pattern(query))
    sort = (
        "CASE WHEN s.ZLASTMESSAGEDATE BETWEEN -1e308 AND 1e308 "
        f"THEN s.ZLASTMESSAGEDATE ELSE {_NO_DATE} END"
    )
    if cursor is not None:
        key, pk = decode_cursor(cursor, "list_chats", fparams)
        where.append(f"({sort}, s.Z_PK) < (?, ?)")
        args += [key, pk]
    sql = (
        "SELECT s.ZCONTACTJID, s.ZPARTNERNAME, s.ZSESSIONTYPE, s.ZARCHIVED, s.ZLASTMESSAGEDATE, "
        f"{sort}, s.Z_PK FROM ZWACHATSESSION s WHERE {' AND '.join(where)} "
        f"ORDER BY {sort} DESC, s.Z_PK DESC LIMIT ?"
    )
    with connect(db_path) as conn:
        rows = conn.execute(sql, [*args, n + 1]).fetchall()
    page = rows[:n]
    nxt = None
    if len(rows) > n:
        nxt = encode_cursor("list_chats", fparams, (page[-1][5], page[-1][6]))
    return ChatPage([_chat_from_row(r[:5]) for r in page], nxt)


_MSG_SELECT = (
    "SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, m.ZTEXT, m.ZMESSAGETYPE, m.ZFROMJID, "
    "m.ZPUSHNAME, s.ZCONTACTJID, s.ZPARTNERNAME, s.ZSESSIONTYPE, g.ZCONTACTNAME, "
    "g.ZFIRSTNAME, g.ZMEMBERJID "
    "FROM ZWAMESSAGE m JOIN ZWACHATSESSION s ON s.Z_PK = m.ZCHATSESSION "
    "LEFT JOIN ZWAGROUPMEMBER g ON g.Z_PK = m.ZGROUPMEMBER "
    "AND g.ZCHATSESSION = m.ZCHATSESSION "
)


def _render_text(mtype: int | None, text: str | None) -> tuple[str, bool]:
    """Render the final text field; the cap applies to the whole rendered string."""
    text = text if text else None
    if mtype == 0 or (mtype == 7 and text is not None):
        out = text if text is not None else _UNSUPPORTED
    elif mtype in _PLACEHOLDERS:
        out = f"{_PLACEHOLDERS[mtype]} {text}" if text else _PLACEHOLDERS[mtype]
    else:
        return _UNSUPPORTED, False  # never expose raw text of unknown message types
    if len(out) > MAX_TEXT_CHARS:
        return out[:MAX_TEXT_CHARS], True
    return out, False


def _message_from_row(row: tuple) -> Message:
    (_, date, from_me, text, mtype, from_jid, push, jid, partner, stype, cname, first, mjid) = row
    sender_name: str | None
    sender_jid: str | None = None
    if from_me:
        sender_name = None
    elif stype == 1:
        sender_name = cname or first or push or None
        sender_jid = from_jid or mjid or None
    elif stype == 0:
        sender_name = partner or None
    else:
        sender_name = push or None
    body, truncated = _render_text(mtype, text)
    return Message(
        chat_id=jid,
        chat_name=partner,
        timestamp=core_data_to_iso(date),
        is_from_me=bool(from_me),
        sender_name=sender_name,
        sender_jid=sender_jid,
        text=body,
        truncated=truncated,
    )


def search_messages(
    db_path: Path,
    config: Config,
    query: str,
    chat_id: str | None = None,
    since: str | None = None,
    until: str | None = None,
    limit: int | None = None,
    cursor: str | None = None,
) -> MessagePage:
    """Literal substring search over message text, newest first."""
    n = _limit(limit)
    query = _clean_query(query, "query")
    lo, hi = _parse_time(since, "since"), _parse_time(until, "until")
    fparams: dict[str, object] = {"query": query, "chat_id": chat_id, "since": lo, "until": hi}
    clause, cparams = allowed_chat_clause(config.exclude_chats, "s")
    where = [
        _CHAT_VISIBLE,
        clause,
        _FINITE_MSG_DATE,
        _SEARCHABLE_TEXT,
        "m.ZTEXT LIKE ? ESCAPE '\\'",
    ]
    args: list[object] = [*cparams, _like_pattern(query)]
    if chat_id is not None:
        where.append("s.ZCONTACTJID = ?")
        args.append(chat_id)
    if lo is not None:
        where.append("m.ZMESSAGEDATE >= ?")
        args.append(lo)
    if hi is not None:
        where.append("m.ZMESSAGEDATE < ?")
        args.append(hi)
    if cursor is not None:
        key, pk = decode_cursor(cursor, "search_messages", fparams)
        where.append("(m.ZMESSAGEDATE, m.Z_PK) < (?, ?)")
        args += [key, pk]
    sql = (
        f"{_MSG_SELECT}WHERE {' AND '.join(where)} "
        "ORDER BY m.ZMESSAGEDATE DESC, m.Z_PK DESC LIMIT ?"
    )
    with connect(db_path) as conn:
        if chat_id is not None:
            _require_chat(conn, config, chat_id)
        rows = conn.execute(sql, [*args, n + 1]).fetchall()
    page = rows[:n]
    nxt = None
    if len(rows) > n:
        nxt = encode_cursor("search_messages", fparams, (page[-1][1], page[-1][0]))
    return MessagePage([_message_from_row(r) for r in page], nxt)


def read_messages(
    db_path: Path,
    config: Config,
    chat_id: str,
    before: str | None = None,
    after: str | None = None,
    limit: int | None = None,
) -> ReadPage:
    """Read one chat's messages in chronological order.

    With neither cursor, returns the latest messages. ``before`` is an ``older_cursor`` from a
    previous page (older messages); ``after`` is a ``newer_cursor`` (newer messages). Only one
    may be given. ``older_cursor`` is None once the start of the chat is reached; ``newer_cursor``
    is None only when an ``after`` page reaches the newest message (or the page is empty).
    """
    n = _limit(limit)
    if before is not None and after is not None:
        raise InvalidArgumentError("before and after are mutually exclusive")
    fparams: dict[str, object] = {"chat_id": chat_id}
    clause, cparams = allowed_chat_clause(config.exclude_chats, "s")
    where = [
        _CHAT_VISIBLE,
        clause,
        _FINITE_MSG_DATE,
        "s.ZCONTACTJID = ?",
    ]
    args: list[object] = [*cparams, chat_id]
    newest_first = True
    if before is not None:
        key, pk = decode_cursor(before, "read_messages.before", fparams)
        where.append("(m.ZMESSAGEDATE, m.Z_PK) < (?, ?)")
        args += [key, pk]
    elif after is not None:
        key, pk = decode_cursor(after, "read_messages.after", fparams)
        where.append("(m.ZMESSAGEDATE, m.Z_PK) > (?, ?)")
        args += [key, pk]
        newest_first = False
    order = "DESC" if newest_first else "ASC"
    sql = (
        f"{_MSG_SELECT}WHERE {' AND '.join(where)} "
        f"ORDER BY m.ZMESSAGEDATE {order}, m.Z_PK {order} LIMIT ?"
    )
    with connect(db_path) as conn:
        _require_chat(conn, config, chat_id)
        rows = conn.execute(sql, [*args, n + 1]).fetchall()
    more = len(rows) > n
    page = rows[:n]
    if newest_first:
        page.reverse()  # now chronological
    if not page:
        return ReadPage([], None, None)
    oldest, newest = page[0], page[-1]
    older = newer = None
    if newest_first:
        if more:
            older = encode_cursor("read_messages.before", fparams, (oldest[1], oldest[0]))
        newer = encode_cursor("read_messages.after", fparams, (newest[1], newest[0]))
    else:
        older = encode_cursor("read_messages.before", fparams, (oldest[1], oldest[0]))
        if more:
            newer = encode_cursor("read_messages.after", fparams, (newest[1], newest[0]))
    return ReadPage([_message_from_row(r) for r in page], older, newer)
