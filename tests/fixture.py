"""Reusable builder for a hand-authored, minimal, fully synthetic WhatsApp-like database."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE ZWACHATSESSION (
    Z_PK INTEGER PRIMARY KEY, ZCONTACTJID TEXT, ZPARTNERNAME TEXT, ZSESSIONTYPE INTEGER,
    ZARCHIVED INTEGER, ZHIDDEN INTEGER, ZREMOVED INTEGER, ZLASTMESSAGEDATE REAL
);
CREATE TABLE ZWAGROUPMEMBER (
    Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZMEMBERJID TEXT,
    ZCONTACTNAME TEXT, ZFIRSTNAME TEXT
);
CREATE TABLE ZWAMESSAGE (
    Z_PK INTEGER PRIMARY KEY, ZCHATSESSION INTEGER, ZTEXT TEXT, ZMESSAGEDATE REAL,
    ZISFROMME INTEGER, ZFROMJID TEXT, ZPUSHNAME TEXT, ZGROUPMEMBER INTEGER,
    ZMESSAGETYPE INTEGER
);
"""


class FixtureDB:
    """Builds a WAL-mode synthetic DB. All data is invented."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def add_chat(
        self, pk: int, jid: str, name: str, *, group: bool = False, last: float | None = None
    ) -> None:
        self.conn.execute(
            "INSERT INTO ZWACHATSESSION VALUES (?,?,?,?,0,0,0,?)",
            (pk, jid, name, 1 if group else 0, last),
        )
        self.conn.commit()

    def add_member(self, pk: int, chat: int, jid: str, name: str | None, first: str | None) -> None:
        self.conn.execute(
            "INSERT INTO ZWAGROUPMEMBER VALUES (?,?,?,?,?)", (pk, chat, jid, name, first)
        )
        self.conn.commit()

    def add_message(
        self,
        pk: int,
        chat: int,
        text: str | None,
        date: float,
        *,
        from_me: bool = False,
        from_jid: str | None = None,
        push_name: str | None = None,
        member: int | None = None,
        mtype: int = 0,
    ) -> None:
        self.conn.execute(
            "INSERT INTO ZWAMESSAGE VALUES (?,?,?,?,?,?,?,?,?)",
            (pk, chat, text, date, int(from_me), from_jid, push_name, member, mtype),
        )
        self.conn.commit()

    def add_many(self, chat: int, count: int, start_pk: int = 1000, base: float = 0.0) -> None:
        self.conn.executemany(
            "INSERT INTO ZWAMESSAGE VALUES (?,?,?,?,0,'x@s.test',NULL,NULL,0)",
            [(start_pk + i, chat, f"msg {i}", base + i) for i in range(count)],
        )
        self.conn.commit()

    def populate_basic(self) -> None:
        """DM, group with members, equal timestamps, media and unknown types."""
        self.add_chat(1, "alice@s.test", "Alice", last=700000000.0)
        self.add_chat(2, "team@g.test", "Team", group=True, last=700000100.0)
        self.add_member(1, 2, "bob@s.test", "Bob B", "Bob")
        self.add_member(2, 2, "carol@s.test", None, "Carol")
        self.add_message(1, 1, "hi", 700000000.0, from_jid="alice@s.test", push_name="Ali")
        self.add_message(2, 1, "hello", 700000001.0, from_me=True)
        self.add_message(3, 2, "same", 700000100.0, from_jid="bob@s.test", member=1)
        self.add_message(4, 2, "same too", 700000100.0, from_jid="carol@s.test", member=2)
        self.add_message(5, 2, None, 700000101.0, mtype=1)
        self.add_message(6, 2, None, 700000102.0, mtype=9999)

    def close(self) -> None:
        self.conn.close()
