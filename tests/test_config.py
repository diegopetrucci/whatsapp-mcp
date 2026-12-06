from pathlib import Path

import pytest
from fixture import FixtureDB

from whatsapp_mcp.config import (
    CONFIG_ENV_VAR,
    DEFAULT_CONFIG_PATH,
    Config,
    allowed_chat_clause,
    load_config,
    parse_config,
    resolve_config_path,
)
from whatsapp_mcp.db import connect
from whatsapp_mcp.errors import ConfigError


def test_valid_and_empty() -> None:
    assert parse_config('exclude_chats = ["a@s.test", "b@g.test"]').exclude_chats == {
        "a@s.test",
        "b@g.test",
    }
    assert parse_config("") == Config()
    assert parse_config("exclude_chats = []") == Config()


def test_missing_file_means_no_exclusions(tmp_path: Path) -> None:
    assert load_config(tmp_path / "nope.toml") == Config()


def test_load_file(tmp_path: Path) -> None:
    p = tmp_path / "c.toml"
    p.write_text('exclude_chats = ["a@s.test"]')
    assert load_config(p).exclude_chats == {"a@s.test"}


@pytest.mark.parametrize(
    "text",
    [
        "exclude_chats = [",  # invalid TOML
        'exclude_chats = "secret@s.test"',  # wrong type
        "exclude_chats = [1, 2]",  # wrong element type
        'exclude_chats = [""]',  # empty
        'exclude_chats = ["  "]',  # blank
        'exclude_chats = ["secret"]',  # no @
        'exclude_chats = ["secret @s.test"]',  # whitespace
        'exclude_chats = ["@s.test"]',  # empty local part
        'exclude_chats = ["secret@"]',  # empty server
        'exclude_chats = ["a@b@c"]',  # multiple @
        'exclude_chats = ["a@."]',
        'exclude_chats = ["a@.b"]',
        'exclude_chats = ["a@b."]',
        'exclude_chats = ["a@b..c"]',
        'exclude_chats = ["a@bad/domain"]',
        'exclude_chats = ["a/b@s.test"]',
        'exclude_chats = ["a@b_c.test"]',
        'exclude_chats = ["secret@s.test"]\nallow_chats = ["x@s.test"]',  # unknown key
    ],
)
def test_malformed_rejected_without_echo(text: str) -> None:
    with pytest.raises(ConfigError) as ei:
        parse_config(text)
    assert "secret" not in str(ei.value)


def test_unreadable_config_raises(tmp_path: Path) -> None:
    p = tmp_path / "c.toml"
    p.write_bytes(b"\xff\xfe")
    with pytest.raises(ConfigError) as ei:
        load_config(p)
    assert str(tmp_path) not in str(ei.value)
    with pytest.raises(ConfigError):
        load_config(tmp_path)  # a directory


def test_resolve_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(CONFIG_ENV_VAR, raising=False)
    assert resolve_config_path() == (Path(DEFAULT_CONFIG_PATH).expanduser(), False)
    monkeypatch.setenv(CONFIG_ENV_VAR, "/tmp/env.toml")
    assert resolve_config_path() == (Path("/tmp/env.toml"), True)
    assert resolve_config_path("/tmp/cli.toml") == (Path("/tmp/cli.toml"), True)


def test_required_missing_file_fails_generically(tmp_path: Path) -> None:
    with pytest.raises(ConfigError) as e:
        load_config(tmp_path / "nope.toml", required=True)
    assert str(tmp_path) not in str(e.value)


def _allowed(fx: FixtureDB, excluded: set[str]) -> set[str | None]:
    clause, params = allowed_chat_clause(excluded, "c")
    with connect(fx.path) as conn:
        rows = conn.execute(
            f"SELECT c.ZCONTACTJID FROM ZWACHATSESSION c WHERE {clause}", params
        ).fetchall()
    return {r[0] for r in rows}


def test_helper_excludes_and_keeps(tmp_path: Path) -> None:
    fx = FixtureDB(tmp_path / "db.sqlite")
    fx.populate_basic()
    fx.add_chat(3, None, "NoJid")  # type: ignore[arg-type]
    try:
        assert _allowed(fx, set()) == {"alice@s.test", "team@g.test", None}
        assert _allowed(fx, {"alice@s.test"}) == {"team@g.test"}  # NULL fails closed
        assert _allowed(fx, {"nobody@s.test"}) == {"alice@s.test", "team@g.test"}
    finally:
        fx.close()


def test_helper_rejects_bad_alias() -> None:
    with pytest.raises(ValueError):
        allowed_chat_clause({"a@s.test"}, "c; DROP")
