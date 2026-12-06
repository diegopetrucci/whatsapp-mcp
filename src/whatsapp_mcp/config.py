"""Optional exclude-only chat filter config (TOML). Errors never echo JIDs or paths."""

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .errors import ConfigError

DEFAULT_CONFIG_PATH = "~/.config/whatsapp-mcp/config.toml"
CONFIG_ENV_VAR = "WHATSAPP_MCP_CONFIG"
# Dot-separated non-empty labels; no specific WhatsApp domains are hardcoded.
_SERVER_RE = re.compile(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*")
_KNOWN_KEYS = frozenset({"exclude_chats"})


@dataclass(frozen=True)
class Config:
    exclude_chats: frozenset[str] = frozenset()


def resolve_config_path(cli_value: str | None = None) -> tuple[Path, bool]:
    """Resolve (path, explicit): CLI flag, then WHATSAPP_MCP_CONFIG, then the default.

    ``explicit`` is True when the path came from the CLI flag or environment variable.
    """
    explicit_raw = cli_value or os.environ.get(CONFIG_ENV_VAR)
    raw = explicit_raw or DEFAULT_CONFIG_PATH
    return Path(raw).expanduser().absolute(), bool(explicit_raw)


def _valid_jid(value: object) -> bool:
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(c.isspace() or c.isprintable() is False for c in value):
        return False
    local, sep, server = value.partition("@")
    if not sep or not local or any(c in "@/" for c in local):
        return False
    return _SERVER_RE.fullmatch(server) is not None


def parse_config(text: str) -> Config:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError("config file is not valid TOML") from None
    unknown = set(data) - _KNOWN_KEYS
    if unknown:
        raise ConfigError("config contains unknown keys")
    if "exclude_chats" not in data:
        return Config()
    raw = data["exclude_chats"]
    if not isinstance(raw, list):
        raise ConfigError("exclude_chats must be a list of strings")
    if not all(isinstance(j, str) for j in raw):
        raise ConfigError("exclude_chats must be a list of strings")
    if not all(_valid_jid(j) for j in raw):
        raise ConfigError("exclude_chats contains an empty or invalid-looking chat JID")
    return Config(exclude_chats=frozenset(raw))


def load_config(path: Path, required: bool = False) -> Config:
    """Load config; any problem raises ConfigError.

    A missing file means no exclusions unless ``required`` (an explicitly supplied path).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if required:
            raise ConfigError("explicitly specified config file does not exist") from None
        return Config()
    except OSError, UnicodeDecodeError:
        raise ConfigError("config file could not be read") from None
    return parse_config(text)


def allowed_chat_clause(
    exclude_chats: frozenset[str] | set[str] | list[str] | tuple[str, ...],
    alias: str = "ZWACHATSESSION",
) -> tuple[str, list[str]]:
    """SQL predicate (with bound params) keeping only non-excluded chats.

    AND it into any query joining ZWACHATSESSION, before ordering/limits/counts/cursors.
    `alias` must be a trusted identifier, never user input. With exclusions configured,
    NULL JIDs are excluded (fail closed).
    """
    if not alias.isidentifier():
        raise ValueError("invalid table alias")
    jids = sorted(set(exclude_chats))
    if not jids:
        return "1=1", []
    marks = ",".join("?" * len(jids))
    col = f"{alias}.ZCONTACTJID"
    return f"({col} IS NOT NULL AND {col} NOT IN ({marks}))", jids
