"""Strictly read-only access to the WhatsApp desktop SQLite database."""

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from .errors import (
    AccessDeniedError,
    DatabaseBusyError,
    DatabaseError,
    DatabaseMissingError,
    QueryTimeoutError,
    UnsupportedSchemaError,
    WhatsAppDBError,
)

DEFAULT_DB_PATH = "~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite"
ENV_VAR = "WHATSAPP_MCP_DB"
BUSY_TIMEOUT_MS = 2000
DEFAULT_QUERY_TIMEOUT_S = 10.0

# Only columns later tickets use: list chats, search, read messages with sender names.
REQUIRED_SCHEMA: dict[str, frozenset[str]] = {
    "ZWACHATSESSION": frozenset(
        {
            "Z_PK",
            "ZCONTACTJID",
            "ZPARTNERNAME",
            "ZSESSIONTYPE",
            "ZARCHIVED",
            "ZHIDDEN",
            "ZREMOVED",
            "ZLASTMESSAGEDATE",
        }
    ),
    "ZWAMESSAGE": frozenset(
        {
            "Z_PK",
            "ZCHATSESSION",
            "ZTEXT",
            "ZMESSAGEDATE",
            "ZISFROMME",
            "ZFROMJID",
            "ZPUSHNAME",
            "ZGROUPMEMBER",
            "ZMESSAGETYPE",
        }
    ),
    "ZWAGROUPMEMBER": frozenset(
        {"Z_PK", "ZCHATSESSION", "ZMEMBERJID", "ZCONTACTNAME", "ZFIRSTNAME"}
    ),
}


def resolve_db_path(cli_value: str | None = None) -> Path:
    """Resolve the DB path: CLI flag, then WHATSAPP_MCP_DB, then the default."""
    raw = cli_value or os.environ.get(ENV_VAR) or DEFAULT_DB_PATH
    return Path(raw).expanduser().absolute()


def _readonly_uri(path: Path) -> str:
    return "file:" + quote(str(path.absolute()), safe="/") + "?mode=ro"


@contextmanager
def connect(path: Path, timeout_s: float = DEFAULT_QUERY_TIMEOUT_S) -> Iterator[sqlite3.Connection]:
    """Open a short-lived read-only connection with a query deadline; always closed on exit.

    Fails closed: never retries writable, checkpoints or repairs.
    """
    try:
        path.stat()
    except FileNotFoundError, NotADirectoryError:
        raise DatabaseMissingError("WhatsApp database not found") from None
    except OSError:
        raise AccessDeniedError(_DENIED) from None
    try:
        conn = sqlite3.connect(_readonly_uri(path), uri=True, timeout=BUSY_TIMEOUT_MS / 1000)
    except sqlite3.DatabaseError as exc:
        raise _map_error(exc) from None
    except sqlite3.Error:
        raise AccessDeniedError(_DENIED) from None
    deadline = time.monotonic() + timeout_s
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        yield conn
    except sqlite3.DatabaseError as exc:
        raise _map_error(exc) from None
    finally:
        conn.close()


_DENIED = (
    "Cannot open the WhatsApp database read-only; check file permissions and macOS "
    "privacy settings (e.g. Full Disk Access) for the host application"
)


_ACCESS = {"SQLITE_CANTOPEN", "SQLITE_PERM", "SQLITE_AUTH"}
_BUSY = {"SQLITE_BUSY", "SQLITE_LOCKED"}
_MALFORMED = {"SQLITE_NOTADB", "SQLITE_CORRUPT"}


def _map_error(exc: sqlite3.DatabaseError) -> WhatsAppDBError:
    """Classify by SQLite error code (primary code covers extended codes); never echo detail."""
    name = (getattr(exc, "sqlite_errorname", None) or "").split("_")
    primary = "_".join(name[:2])
    if primary in _ACCESS:
        return AccessDeniedError(_DENIED)
    if primary in _BUSY:
        return DatabaseBusyError("WhatsApp database is busy or locked; try again")
    if primary == "SQLITE_INTERRUPT":
        return QueryTimeoutError("Query exceeded its time limit")
    if primary in _MALFORMED:
        return UnsupportedSchemaError(
            "Unsupported schema: file is not a readable WhatsApp database"
        )
    return DatabaseError("Database error")


def check_schema(path: Path) -> None:
    """Verify required tables/columns exist; raise UnsupportedSchemaError otherwise."""
    problems: list[str] = []
    with connect(path) as conn:
        for table, columns in REQUIRED_SCHEMA.items():
            found = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if not found:
                problems.append(f"missing table {table}")
            else:
                missing = sorted(columns - found)
                if missing:
                    problems.append(f"{table} missing columns {', '.join(missing)}")
    if problems:
        raise UnsupportedSchemaError("Unsupported schema: " + "; ".join(problems))
