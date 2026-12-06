import asyncio
import sqlite3
from pathlib import Path

import pytest
from fixture import FixtureDB
from mcp import Client

from whatsapp_mcp.__main__ import main
from whatsapp_mcp.config import Config
from whatsapp_mcp.server import create_server


@pytest.fixture
def fx(tmp_path: Path):
    f = FixtureDB(tmp_path / "ChatStorage.sqlite")
    f.populate_basic()
    yield f
    f.close()


def _call(fx: FixtureDB, config: Config, name: str, args: dict):
    async def go():
        async with Client(create_server(fx.path, config)) as client:
            return await client.call_tool(name, args)

    return asyncio.run(go())


def test_initialize_and_tools_list(fx: FixtureDB) -> None:
    async def go():
        async with Client(create_server(fx.path, Config())) as client:
            return await client.list_tools()

    tools = asyncio.run(go()).tools
    assert sorted(t.name for t in tools) == ["list_chats", "read_messages", "search_messages"]
    for t in tools:
        assert t.annotations is not None and t.annotations.read_only_hint is True
        assert t.input_schema["type"] == "object"
    by = {t.name: t for t in tools}
    assert "untrusted" in by["read_messages"].description
    assert "untrusted" in by["search_messages"].description
    assert "query" in by["search_messages"].input_schema["required"]


def test_list_chats(fx: FixtureDB) -> None:
    r = _call(fx, Config(), "list_chats", {"query": "ali"})
    assert not r.is_error
    assert [c["chat_id"] for c in r.structured_content["chats"]] == ["alice@s.test"]


def test_search_and_read(fx: FixtureDB) -> None:
    r = _call(fx, Config(), "search_messages", {"query": "hello"})
    msgs = r.structured_content["messages"]
    assert [m["untrusted_text"] for m in msgs] == ["hello"]
    assert "text" not in msgs[0]
    r = _call(fx, Config(), "read_messages", {"chat_id": "alice@s.test"})
    assert [m["untrusted_text"] for m in r.structured_content["messages"]] == ["hi", "hello"]
    assert "older_cursor" in r.structured_content


def test_excluded_chat(fx: FixtureDB) -> None:
    cfg = Config(exclude_chats=frozenset({"alice@s.test"}))
    chats = _call(fx, cfg, "list_chats", {}).structured_content["chats"]
    assert [c["chat_id"] for c in chats] == ["team@g.test"]
    assert (
        _call(fx, cfg, "search_messages", {"query": "hello"}).structured_content["messages"] == []
    )
    r = _call(fx, cfg, "read_messages", {"chat_id": "alice@s.test"})
    assert r.is_error and "Chat not found" in r.content[0].text


def test_error_shaping(fx: FixtureDB) -> None:
    r = _call(fx, Config(), "search_messages", {"query": "   "})
    assert r.is_error and "must not be blank" in r.content[0].text
    r = _call(fx, Config(), "list_chats", {"cursor": "bogus"})
    assert r.is_error
    assert "bogus" not in r.content[0].text
    # Unexpected failure: generic message, no details (here: DB file vanishes).
    fx.close()
    fx.path.unlink()
    r = _call(fx, Config(), "list_chats", {})
    assert r.is_error and str(fx.path.parent) not in r.content[0].text


def test_unexpected_exception_is_generic(fx: FixtureDB, monkeypatch) -> None:
    def boom(*a, **k):
        raise RuntimeError("secret /Users/x message body")

    monkeypatch.setattr("whatsapp_mcp.queries.list_chats", boom)
    r = _call(fx, Config(), "list_chats", {})
    assert r.is_error and r.content[0].text == "Error executing tool list_chats: Internal error"


def test_check_pass(fx: FixtureDB, tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text("", encoding="utf-8")
    main(["--db", str(fx.path), "--config", str(cfg), "--check"])
    out = capsys.readouterr().out
    assert "PASS" in out and str(tmp_path) not in out


def test_check_fail_missing_explicit_config_cli(fx: FixtureDB, tmp_path: Path, capsys) -> None:
    with pytest.raises(SystemExit) as e:
        main(["--db", str(fx.path), "--config", str(tmp_path / "none.toml"), "--check"])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and str(tmp_path) not in out


def test_check_fail_missing_explicit_config_env(
    fx: FixtureDB, tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WHATSAPP_MCP_CONFIG", str(tmp_path / "none.toml"))
    with pytest.raises(SystemExit) as e:
        main(["--db", str(fx.path), "--check"])
    assert e.value.code == 1
    assert str(tmp_path) not in capsys.readouterr().out


def test_check_pass_absent_default_config(
    fx: FixtureDB, tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("WHATSAPP_MCP_CONFIG", raising=False)
    monkeypatch.setattr("whatsapp_mcp.config.DEFAULT_CONFIG_PATH", str(tmp_path / "absent.toml"))
    main(["--db", str(fx.path), "--check"])
    assert "PASS" in capsys.readouterr().out


def test_explicit_config_with_exclusions_loads(tmp_path: Path) -> None:
    from whatsapp_mcp.config import load_config, resolve_config_path

    cfg = tmp_path / "c.toml"
    cfg.write_text('exclude_chats = ["alice@s.test"]', encoding="utf-8")
    path, explicit = resolve_config_path(str(cfg))
    assert load_config(path, required=explicit).exclude_chats == {"alice@s.test"}


def test_check_fail_broken_schema(tmp_path: Path, capsys) -> None:
    bad = tmp_path / "bad.sqlite"
    conn = sqlite3.connect(bad)
    conn.execute("CREATE TABLE ZWAMESSAGE (Z_PK INTEGER)")
    conn.commit()
    conn.close()
    with pytest.raises(SystemExit) as e:
        main(["--db", str(bad), "--config", str(tmp_path / "none.toml"), "--check"])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and str(tmp_path) not in out


def test_check_fail_bad_config(fx: FixtureDB, tmp_path: Path, capsys) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("bogus = 1\n")
    with pytest.raises(SystemExit) as e:
        main(["--db", str(fx.path), "--config", str(cfg), "--check"])
    assert e.value.code == 1
    assert str(tmp_path) not in capsys.readouterr().out


_MALFORMED = [
    ("list_chats", {"query": 123}, "123"),
    ("list_chats", {"limit": "SECRETLIMIT"}, "SECRETLIMIT"),
    ("list_chats", {"cursor": ["SECRETCUR"]}, "SECRETCUR"),
    ("search_messages", {"query": {"k": "SECRETQ"}}, "SECRETQ"),
    ("search_messages", {"query": "x", "chat_id": ["SECRETCHAT"]}, "SECRETCHAT"),
    ("search_messages", {"query": "x", "since": 5551234}, "5551234"),
    ("search_messages", {"query": "x", "until": ["SECRETDATE"]}, "SECRETDATE"),
    ("search_messages", {"query": "x", "limit": "SECRETLIM"}, "SECRETLIM"),
    ("search_messages", {"query": "x", "cursor": 8675309}, "8675309"),
    ("read_messages", {"chat_id": {"a": "SECRETID"}}, "SECRETID"),
    ("read_messages", {"chat_id": "a@s.test", "before": 8675309}, "8675309"),
    ("read_messages", {"chat_id": "a@s.test", "after": ["SECRETAFTER"]}, "SECRETAFTER"),
    ("read_messages", {"chat_id": "a@s.test", "limit": [7654321]}, "7654321"),
]


@pytest.mark.parametrize(("tool", "args", "secret"), _MALFORMED)
def test_malformed_arguments_do_not_echo_input(fx: FixtureDB, caplog, tool, args, secret) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    r = _call(fx, Config(), tool, args)
    assert r.is_error
    assert r.content[0].text == f"Error executing tool {tool}: Invalid arguments"
    assert secret not in r.content[0].text
    assert secret not in caplog.text
