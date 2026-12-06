import sqlite3
from pathlib import Path

import pytest
from fixture import FixtureDB

from whatsapp_mcp.db import DEFAULT_DB_PATH, ENV_VAR, check_schema, connect, resolve_db_path
from whatsapp_mcp.errors import (
    AccessDeniedError,
    DatabaseError,
    DatabaseMissingError,
    QueryTimeoutError,
    UnsupportedSchemaError,
)
from whatsapp_mcp.timeutil import core_data_to_iso


@pytest.fixture
def fx(tmp_path: Path):
    f = FixtureDB(tmp_path / "ChatStorage.sqlite")
    f.populate_basic()
    yield f
    f.close()


def test_read_only_and_writes_fail(fx: FixtureDB) -> None:
    with connect(fx.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0] == 6
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM ZWAMESSAGE")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE t (a)")
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")  # closed on exit


def test_wal_rows_from_concurrent_writer_visible(fx: FixtureDB) -> None:
    with connect(fx.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0] == 6
    fx.add_message(50, 1, "late", 700000500.0)  # committed to WAL, not checkpointed
    assert (fx.path.parent / (fx.path.name + "-wal")).exists()
    with connect(fx.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0] == 7


def test_path_with_special_chars(tmp_path: Path) -> None:
    d = tmp_path / "a b#c?d%"
    d.mkdir()
    f = FixtureDB(d / "db.sqlite")
    f.populate_basic()
    with connect(f.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0] == 2
    f.close()


def test_missing_db_no_path_leak(tmp_path: Path) -> None:
    p = tmp_path / "secret-name" / "nope.sqlite"
    with pytest.raises(DatabaseMissingError) as ei, connect(p):
        pass
    assert "secret-name" not in str(ei.value)
    assert str(tmp_path) not in str(ei.value)


def test_unreadable_db_access_denied(tmp_path: Path) -> None:
    p = tmp_path / "dir-not-file"
    p.mkdir()
    with pytest.raises((AccessDeniedError, UnsupportedSchemaError, DatabaseError)) as ei:
        check_schema(p)
    assert str(tmp_path) not in str(ei.value)


def test_schema_ok(fx: FixtureDB) -> None:
    check_schema(fx.path)


def test_unsupported_schema(tmp_path: Path) -> None:
    p = tmp_path / "secret-dir.sqlite"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE ZWACHATSESSION (Z_PK INTEGER)")
    c.commit()
    c.close()
    with pytest.raises(UnsupportedSchemaError) as ei:
        check_schema(p)
    assert "ZWAMESSAGE" in str(ei.value)
    assert str(tmp_path) not in str(ei.value)


def test_not_a_database(tmp_path: Path) -> None:
    p = tmp_path / "junk.sqlite"
    p.write_bytes(b"this is not sqlite" * 100)
    with pytest.raises(UnsupportedSchemaError):
        check_schema(p)


def test_query_timeout(fx: FixtureDB) -> None:
    with pytest.raises(QueryTimeoutError) as ei, connect(fx.path, timeout_s=0.05) as conn:
        conn.execute(
            "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT COUNT(*) FROM c"
        ).fetchall()
    assert str(fx.path.parent) not in str(ei.value)


def test_many_rows(fx: FixtureDB) -> None:
    fx.add_many(1, 500)
    with connect(fx.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0] == 506


def test_resolve_db_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert resolve_db_path().name == Path(DEFAULT_DB_PATH).name
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "env.sqlite"))
    assert resolve_db_path().name == "env.sqlite"
    assert resolve_db_path(str(tmp_path / "cli.sqlite")).name == "cli.sqlite"


def test_core_data_dates() -> None:
    assert core_data_to_iso(0) == "2001-01-01T00:00:00Z"
    assert core_data_to_iso(86400.5) == "2001-01-02T00:00:00.500000Z"
    assert core_data_to_iso(-1) == "2000-12-31T23:59:59Z"
    assert core_data_to_iso(None) is None
    assert core_data_to_iso(1e30) is None


def test_permission_denied_distinct_from_missing(tmp_path: Path) -> None:
    import os

    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root bypasses file permissions")
    p = tmp_path / "locked.sqlite"
    FixtureDB(p).close()
    p.chmod(0o000)
    try:
        with pytest.raises(AccessDeniedError):
            check_schema(p)
    finally:
        p.chmod(0o600)
    with pytest.raises(DatabaseMissingError):
        check_schema(tmp_path / "nope.sqlite")


def test_malformed_file_is_unsupported_schema(tmp_path: Path) -> None:
    p = tmp_path / "junk.sqlite"
    p.write_bytes(b"this is not a database" * 100)
    with pytest.raises(UnsupportedSchemaError):
        check_schema(p)


def test_writes_fail_even_after_query_only_off(fx: FixtureDB) -> None:
    with connect(fx.path) as conn:
        conn.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM ZWAMESSAGE")
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("CREATE TABLE t (a)")


def test_authorizer_denial_is_access_denied(fx: FixtureDB) -> None:
    from whatsapp_mcp import db

    with pytest.raises(AccessDeniedError) as ei, connect(fx.path) as conn:
        conn.set_authorizer(lambda *a: sqlite3.SQLITE_DENY)
        conn.execute("SELECT * FROM ZWAMESSAGE")
    assert "ZWAMESSAGE" not in str(ei.value)
    assert db._map_error is not None


def test_error_code_classification() -> None:
    from whatsapp_mcp.db import _map_error
    from whatsapp_mcp.errors import DatabaseBusyError

    def err(name: str) -> sqlite3.DatabaseError:
        e = sqlite3.OperationalError("secret detail /private/path")
        e.sqlite_errorname = name
        return e

    cases = {
        "SQLITE_CANTOPEN": AccessDeniedError,
        "SQLITE_PERM": AccessDeniedError,
        "SQLITE_AUTH": AccessDeniedError,
        "SQLITE_BUSY": DatabaseBusyError,
        "SQLITE_BUSY_SNAPSHOT": DatabaseBusyError,
        "SQLITE_LOCKED": DatabaseBusyError,
        "SQLITE_INTERRUPT": QueryTimeoutError,
        "SQLITE_NOTADB": UnsupportedSchemaError,
        "SQLITE_CORRUPT": UnsupportedSchemaError,
        "SQLITE_IOERR": DatabaseError,
        "SQLITE_IOERR_READ": DatabaseError,
    }
    for name, cls in cases.items():
        mapped = _map_error(err(name))
        assert type(mapped) is cls, name
        assert "secret" not in str(mapped)
    assert type(_map_error(sqlite3.DatabaseError("x"))) is DatabaseError
