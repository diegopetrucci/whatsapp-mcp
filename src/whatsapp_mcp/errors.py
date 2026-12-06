"""Distinct error types. Messages never include paths, SQL parameters or message data."""


class WhatsAppDBError(Exception):
    """Base class for database access errors."""


class DatabaseMissingError(WhatsAppDBError):
    """The WhatsApp database file does not exist."""


class AccessDeniedError(WhatsAppDBError):
    """The database exists but cannot be opened read-only."""


class DatabaseBusyError(WhatsAppDBError):
    """The database is locked or busy."""


class UnsupportedSchemaError(WhatsAppDBError):
    """The database lacks tables/columns this server requires."""


class QueryTimeoutError(WhatsAppDBError):
    """A query exceeded its deadline."""


class DatabaseError(WhatsAppDBError):
    """Any other database failure (e.g. I/O error); details are deliberately not exposed."""


class ConfigError(Exception):
    """The config file is present but unreadable or invalid. Never echoes JIDs or paths."""


class QueryError(Exception):
    """A caller-side query problem. Messages never echo query text, JIDs or cursors."""


class InvalidArgumentError(QueryError):
    """An argument is missing, blank, malformed or out of range."""


class InvalidCursorError(QueryError):
    """A cursor is malformed, from another version/tool, or used with different parameters."""


class ChatNotFoundError(QueryError):
    """The chat does not exist or is not accessible (deliberately indistinguishable)."""
