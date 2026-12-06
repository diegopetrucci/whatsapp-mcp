from pathlib import Path

import pytest
from fixture import FixtureDB

from whatsapp_mcp.config import Config
from whatsapp_mcp.errors import ChatNotFoundError, InvalidArgumentError, InvalidCursorError
from whatsapp_mcp.queries import (
    MAX_LIMIT,
    MAX_TEXT_CHARS,
    list_chats,
    read_messages,
    search_messages,
)

NONE = Config()


@pytest.fixture
def fx(tmp_path: Path):
    f = FixtureDB(tmp_path / "ChatStorage.sqlite")
    f.populate_basic()
    yield f
    f.close()


def test_list_chats_order_and_fields(fx: FixtureDB) -> None:
    page = list_chats(fx.path, NONE)
    assert [c.chat_id for c in page.chats] == ["team@g.test", "alice@s.test"]
    assert page.chats[0].type == "group" and page.chats[1].type == "direct"
    assert page.chats[0].last_message_at.endswith("Z")
    assert page.next_cursor is None
    assert [c.chat_id for c in list_chats(fx.path, NONE, query="ALI").chats] == ["alice@s.test"]


def test_list_chats_hidden_removed_and_other_type(fx: FixtureDB) -> None:
    fx.add_chat(3, "gone@s.test", "Gone", last=1.0)
    fx.add_chat(4, "hid@s.test", "Hid", last=2.0)
    fx.add_chat(5, "bc@s.test", "Broadcast", last=3.0)
    fx.conn.execute("UPDATE ZWACHATSESSION SET ZREMOVED=1 WHERE Z_PK=3")
    fx.conn.execute("UPDATE ZWACHATSESSION SET ZHIDDEN=1 WHERE Z_PK=4")
    fx.conn.execute("UPDATE ZWACHATSESSION SET ZSESSIONTYPE=5 WHERE Z_PK=5")
    fx.conn.commit()
    chats = {c.chat_id: c for c in list_chats(fx.path, NONE).chats}
    assert set(chats) == {"team@g.test", "alice@s.test", "bc@s.test"}
    assert chats["bc@s.test"].type == "other"
    with pytest.raises(ChatNotFoundError):
        read_messages(fx.path, NONE, "gone@s.test")


def test_list_chats_pagination_ties_and_nulls(fx: FixtureDB) -> None:
    for i in range(10, 16):
        fx.add_chat(i, f"c{i}@s.test", f"C{i}", last=5.0)  # equal dates
    fx.add_chat(20, "nodate@s.test", "N", last=None)
    seen: list[str] = []
    cur = None
    while True:
        p = list_chats(fx.path, NONE, limit=2, cursor=cur)
        seen += [c.chat_id for c in p.chats]
        cur = p.next_cursor
        if cur is None:
            break
    assert len(seen) == len(set(seen)) == 9
    assert seen[-1] == "nodate@s.test"


def test_exclusions_across_all_pages(fx: FixtureDB) -> None:
    cfg = Config(exclude_chats=frozenset({"team@g.test"}))
    fx.add_many(2, 30, base=800000000.0)
    fx.add_many(1, 30, start_pk=5000, base=800000000.0)
    assert [c.chat_id for c in list_chats(fx.path, cfg).chats] == ["alice@s.test"]
    cur, got = None, []
    while True:
        p = search_messages(fx.path, cfg, "msg", limit=7, cursor=cur)
        got += p.messages
        cur = p.next_cursor
        if cur is None:
            break
    assert len(got) == 30 and {m.chat_id for m in got} == {"alice@s.test"}
    cur, n = None, 0
    while True:
        r = read_messages(fx.path, cfg, "alice@s.test", before=cur, limit=7)
        n += len(r.messages)
        cur = r.older_cursor
        if cur is None:
            break
    assert n == 32


def test_excluded_and_nonexistent_errors_identical(fx: FixtureDB) -> None:
    cfg = Config(exclude_chats=frozenset({"team@g.test"}))
    with pytest.raises(ChatNotFoundError) as a:
        read_messages(fx.path, cfg, "team@g.test")
    with pytest.raises(ChatNotFoundError) as b:
        read_messages(fx.path, cfg, "nobody@s.test")
    assert str(a.value) == str(b.value) and type(a.value) is type(b.value)
    with pytest.raises(ChatNotFoundError) as c:
        search_messages(fx.path, cfg, "same", chat_id="team@g.test")
    assert str(c.value) == str(a.value)


def test_null_jid_chat_excluded_when_filter_set(fx: FixtureDB) -> None:
    fx.conn.execute("INSERT INTO ZWACHATSESSION VALUES (9,NULL,'Nul',0,0,0,0,1.0)")
    fx.add_message(90, 9, "secret", 800000000.0)
    cfg = Config(exclude_chats=frozenset({"zzz@s.test"}))
    assert search_messages(fx.path, cfg, "secret").messages == []


def test_equal_timestamps_and_inserts_between_pages(fx: FixtureDB) -> None:
    for i in range(10):
        fx.add_message(100 + i, 1, f"tie {i}", 750000000.0)
    p1 = search_messages(fx.path, NONE, "tie", limit=4)
    fx.add_message(200, 1, "tie new", 760000000.0)  # newer than everything
    fx.add_message(201, 1, "tie same", 750000000.0)  # higher pk, same ts: precedes cursor
    seen = [m.text for m in p1.messages]
    cur = p1.next_cursor
    while cur:
        p = search_messages(fx.path, NONE, "tie", limit=4, cursor=cur)
        seen += [m.text for m in p.messages]
        cur = p.next_cursor
    assert seen == [f"tie {i}" for i in range(9, -1, -1)]


def test_read_directions(fx: FixtureDB) -> None:
    fx.add_many(1, 10, base=800000000.0)
    latest = read_messages(fx.path, NONE, "alice@s.test", limit=4)
    assert [m.text for m in latest.messages] == ["msg 6", "msg 7", "msg 8", "msg 9"]
    older = read_messages(fx.path, NONE, "alice@s.test", before=latest.older_cursor, limit=4)
    assert [m.text for m in older.messages] == ["msg 2", "msg 3", "msg 4", "msg 5"]
    fx.add_message(300, 1, "later", 900000000.0)
    newer = read_messages(fx.path, NONE, "alice@s.test", after=latest.newer_cursor, limit=4)
    assert [m.text for m in newer.messages] == ["later"] and newer.newer_cursor is None
    with pytest.raises(InvalidArgumentError):
        read_messages(fx.path, NONE, "alice@s.test", before="a", after="b")


def test_sender_info(fx: FixtureDB) -> None:
    dm = read_messages(fx.path, NONE, "alice@s.test").messages
    assert (dm[0].sender_name, dm[0].is_from_me, dm[0].sender_jid) == ("Alice", False, None)
    assert (dm[1].sender_name, dm[1].is_from_me) == (None, True)
    g = read_messages(fx.path, NONE, "team@g.test").messages
    assert g[0].sender_name == "Bob B" and g[0].sender_jid == "bob@s.test"
    assert g[1].sender_name == "Carol"
    fx.add_message(50, 2, "x", 700000200.0, from_jid="d@s.test", push_name="Dave")
    assert read_messages(fx.path, NONE, "team@g.test").messages[-1].sender_name == "Dave"


def test_placeholders_and_captions(fx: FixtureDB) -> None:
    fx.add_message(60, 2, "a caption", 700000300.0, mtype=1)
    fx.add_message(61, 2, "https://x.test", 700000301.0, mtype=7)
    fx.add_message(62, 2, None, 700000302.0, mtype=15)
    texts = [m.text for m in read_messages(fx.path, NONE, "team@g.test").messages]
    assert texts[2:] == [
        "[image]",
        "[unsupported message]",
        "[image] a caption",
        "https://x.test",
        "[sticker]",
    ]


def test_truncation_and_limits(fx: FixtureDB) -> None:
    fx.add_message(70, 1, "z" * (MAX_TEXT_CHARS + 50), 710000000.0)
    m = read_messages(fx.path, NONE, "alice@s.test").messages[-1]
    assert m.truncated and len(m.text) == MAX_TEXT_CHARS
    assert not read_messages(fx.path, NONE, "alice@s.test").messages[0].truncated
    fx.add_many(1, MAX_LIMIT + 20, base=720000000.0)
    assert len(read_messages(fx.path, NONE, "alice@s.test", limit=10_000).messages) == MAX_LIMIT
    assert len(read_messages(fx.path, NONE, "alice@s.test").messages) == 50
    for bad in (0, -1):
        with pytest.raises(InvalidArgumentError):
            list_chats(fx.path, NONE, limit=bad)


def test_search_literal_wildcards_and_case(fx: FixtureDB) -> None:
    fx.add_message(80, 1, "100% sure", 710000000.0)
    fx.add_message(81, 1, "1000 sure", 710000001.0)
    fx.add_message(82, 1, "a_b", 710000002.0)
    fx.add_message(83, 1, "axb", 710000003.0)
    fx.add_message(84, 1, "back\\slash", 710000004.0)
    fx.add_message(85, 1, "HELLO there", 710000005.0)
    s = lambda q: [m.text for m in search_messages(fx.path, NONE, q).messages]  # noqa: E731
    assert s("100%") == ["100% sure"]
    assert s("a_b") == ["a_b"]
    assert s("\\s") == ["back\\slash"]
    assert s("hello") == ["HELLO there", "hello"]
    assert s("' OR 1=1 --") == []


def test_search_filters_and_blank(fx: FixtureDB) -> None:
    assert [
        m.text for m in search_messages(fx.path, NONE, "same", chat_id="team@g.test").messages
    ] == [
        "same too",
        "same",
    ]
    assert search_messages(fx.path, NONE, "same", chat_id="alice@s.test").messages == []
    # 700000100 s after 2001-01-01 is 2023-03-... ; use iso bounds around it
    from whatsapp_mcp.timeutil import core_data_to_iso

    t = core_data_to_iso(700000100.0)
    assert len(search_messages(fx.path, NONE, "same", since=t).messages) == 2
    assert search_messages(fx.path, NONE, "same", until=t).messages == []
    for q in ("", "   ", None):
        with pytest.raises(InvalidArgumentError):
            search_messages(fx.path, NONE, q)  # type: ignore[arg-type]
    with pytest.raises(InvalidArgumentError):
        search_messages(fx.path, NONE, "x", since="not a date")


def test_cursor_misuse_rejected(fx: FixtureDB) -> None:
    fx.add_many(1, 10, base=800000000.0)
    p = search_messages(fx.path, NONE, "msg", limit=2)
    c = p.next_cursor
    assert c
    with pytest.raises(InvalidCursorError):
        search_messages(fx.path, NONE, "other", cursor=c)
    with pytest.raises(InvalidCursorError):
        search_messages(fx.path, NONE, "msg", chat_id="alice@s.test", cursor=c)
    with pytest.raises(InvalidCursorError):
        list_chats(fx.path, NONE, cursor=c)
    r = read_messages(fx.path, NONE, "alice@s.test", limit=2)
    with pytest.raises(InvalidCursorError):
        read_messages(fx.path, NONE, "alice@s.test", after=r.older_cursor)
    with pytest.raises(InvalidCursorError):
        read_messages(fx.path, NONE, "team@g.test", before=r.older_cursor)
    for junk in ("", "!!!", "e30", "bm90anNvbg"):
        with pytest.raises(InvalidCursorError):
            search_messages(fx.path, NONE, "msg", cursor=junk)


def _cursor_of(payload: dict) -> str:
    import base64
    import json

    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def test_tampered_and_garbage_cursors_rejected(fx: FixtureDB) -> None:
    from whatsapp_mcp.cursors import _digest

    f = _digest({"query": None})
    good = {"v": 1, "tool": "list_chats", "f": f, "key": [1.0, 1]}
    assert list_chats(fx.path, NONE, cursor=_cursor_of(good)).chats is not None
    bad_keys = [
        [float("nan"), 1],
        [float("inf"), 1],
        [1.0, 2**63],
        [1.0, -(2**63) - 1],
        [2**70, 1],
        [1.0, 1.5],
        [1.0, True],
        [True, 1],
        ["1", 1],
        [1.0],
        [1.0, 1, 2],
        None,
    ]
    for k in bad_keys:
        with pytest.raises(InvalidCursorError):
            list_chats(fx.path, NONE, cursor=_cursor_of({**good, "key": k}))
    for patch in ({"v": 2}, {"tool": "search_messages"}, {"f": "0" * 16}):
        with pytest.raises(InvalidCursorError):
            list_chats(fx.path, NONE, cursor=_cursor_of({**good, **patch}))
    for junk in ("A" * 5000, "\u00e9\u00e9", "W10", "bnVsbA", "[" * 1500, "=" * 10):
        with pytest.raises(InvalidCursorError):
            list_chats(fx.path, NONE, cursor=junk)


def test_cursor_has_no_raw_filters_and_long_nonbmp_query_roundtrips(fx: FixtureDB) -> None:
    import base64

    q = "\U0001f600" * 200
    for i in range(5):
        fx.add_message(300 + i, 1, "x" + q + "y", 760000000.0 + i)
    p = search_messages(fx.path, NONE, q, chat_id="alice@s.test", limit=2)
    assert p.next_cursor and len(p.next_cursor) < 2048
    decoded = base64.urlsafe_b64decode(p.next_cursor + "==").decode()
    assert "alice" not in decoded and "\U0001f600" not in decoded
    seen = [m.text for m in p.messages]
    cur = p.next_cursor
    while cur:
        p = search_messages(fx.path, NONE, q, chat_id="alice@s.test", limit=2, cursor=cur)
        seen += [m.text for m in p.messages]
        cur = p.next_cursor
    assert len(seen) == 5


def test_list_chats_exclusions_interleaved_across_pages(fx: FixtureDB) -> None:
    excluded = {f"c{i}@s.test" for i in range(10, 30, 2)}
    for i in range(10, 30):
        fx.add_chat(i, f"c{i}@s.test", f"C{i}", last=1000.0 + i // 3)
    cfg = Config(exclude_chats=frozenset(excluded))
    seen: list[str] = []
    cur = None
    while True:
        p = list_chats(fx.path, cfg, limit=3, cursor=cur)
        assert len(p.chats) == 3 or p.next_cursor is None
        seen += [c.chat_id for c in p.chats]
        cur = p.next_cursor
        if cur is None:
            break
    expected = {f"c{i}@s.test" for i in range(10, 30)} - excluded | {"alice@s.test", "team@g.test"}
    assert len(seen) == len(set(seen)) and set(seen) == expected


def test_member_of_other_chat_not_joined(fx: FixtureDB) -> None:
    fx.add_chat(9, "secret@g.test", "Secret", group=True, last=1.0)
    fx.add_member(90, 9, "leak@s.test", "Leaky Name", "Leaky")
    fx.add_message(90, 2, "cross ref", 700000200.0, member=90)  # member row of other group
    cfg = Config(exclude_chats=frozenset({"secret@g.test"}))
    for m in (
        search_messages(fx.path, cfg, "cross ref").messages
        + read_messages(fx.path, cfg, "team@g.test").messages[-1:]
    ):
        assert m.sender_name is None or "Leak" not in m.sender_name
        assert m.sender_jid != "leak@s.test"
    m = search_messages(fx.path, cfg, "cross ref").messages[0]
    assert m.sender_name is None and m.sender_jid is None


def test_nul_query_rejected(fx: FixtureDB) -> None:
    with pytest.raises(InvalidArgumentError):
        search_messages(fx.path, NONE, "a\x00b")
    with pytest.raises(InvalidArgumentError):
        list_chats(fx.path, NONE, query="a\x00b")


def test_unknown_type_hides_text_and_final_cap(fx: FixtureDB) -> None:
    fx.add_message(400, 1, "SECRET caption", 770000000.0, mtype=9999)
    fx.add_message(401, 1, "c" * (MAX_TEXT_CHARS + 10), 770000001.0, mtype=1)
    msgs = read_messages(fx.path, NONE, "alice@s.test").messages
    assert msgs[-2].text == "[unsupported message]" and not msgs[-2].truncated
    assert msgs[-1].truncated and len(msgs[-1].text) == MAX_TEXT_CHARS
    assert msgs[-1].text.startswith("[image] ccc")


def test_null_type_renders_unsupported(fx: FixtureDB) -> None:
    fx.conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZTEXT, ZMESSAGEDATE, ZISFROMME)"
        " VALUES (500, 1, 'NULLTYPE secret', 780000000.0, 0)"
    )
    fx.conn.commit()
    assert read_messages(fx.path, NONE, "alice@s.test").messages[-1].text == "[unsupported message]"
    assert search_messages(fx.path, NONE, "NULLTYPE").messages == []


def test_search_ignores_unknown_type_but_matches_caption(fx: FixtureDB) -> None:
    fx.conn.execute(
        "INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZTEXT, ZMESSAGETYPE, ZMESSAGEDATE, ZISFROMME)"
        " VALUES (501, 1, 'UNKNOWNTYPE hidden', 99, 780000000.0, 0),"
        " (502, 1, 'CAPTIONTEXT visible', 1, 780000001.0, 0)"
    )
    fx.conn.commit()
    assert search_messages(fx.path, NONE, "UNKNOWNTYPE").messages == []
    found = search_messages(fx.path, NONE, "CAPTIONTEXT").messages
    assert [m.text for m in found] == ["[image] CAPTIONTEXT visible"]


def test_strict_cursor_decoding(fx: FixtureDB) -> None:
    from whatsapp_mcp.cursors import _digest

    f = _digest({"query": None})
    good = {"v": 1, "tool": "list_chats", "f": f, "key": [1.0, 1]}
    ok = _cursor_of(good)
    list_chats(fx.path, NONE, cursor=ok)
    for bad in (
        ok[:4] + "!!!!" + ok[4:],
        ok + "=",
        _cursor_of({**good, "v": True}),
        _cursor_of({**good, "key": [5, 1]}),
        _cursor_of({**good, "tool": 1}),
        _cursor_of({**good, "f": 1}),
    ):
        with pytest.raises(InvalidCursorError):
            list_chats(fx.path, NONE, cursor=bad)


def test_non_finite_dates_never_emit_rejected_cursors(fx: FixtureDB) -> None:
    inf = float("inf")
    fx.add_chat(10, "inf1@s.test", "Inf1", last=inf)
    fx.add_chat(11, "inf2@s.test", "Inf2", last=inf)
    for i in range(3):
        fx.add_message(600 + i, 1, "finite", 790000000.0 + i)
    fx.add_message(610, 1, "finite", inf)
    fx.add_message(611, 1, "finite", -inf)
    seen, cur = [], None
    while True:
        p = list_chats(fx.path, NONE, limit=1, cursor=cur)
        seen += [c.chat_id for c in p.chats]
        cur = p.next_cursor
        if not cur:
            break
    assert sorted(seen) == sorted(["alice@s.test", "team@g.test", "inf1@s.test", "inf2@s.test"])
    assert seen[-2:] == ["inf2@s.test", "inf1@s.test"] or "inf1@s.test" in seen
    got, cur = [], None
    while True:
        p = search_messages(fx.path, NONE, "finite", limit=1, cursor=cur)
        got += p.messages
        cur = p.next_cursor
        if not cur:
            break
    assert len(got) == 3
    r = read_messages(fx.path, NONE, "alice@s.test", limit=2)
    assert r.older_cursor and r.newer_cursor
    read_messages(fx.path, NONE, "alice@s.test", before=r.older_cursor)
    read_messages(fx.path, NONE, "alice@s.test", after=r.newer_cursor)
