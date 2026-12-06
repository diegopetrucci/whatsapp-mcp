"""Benchmark search over a ~85 MB synthetic DB built in a temp dir (not run in CI).

Never touches the real WhatsApp database. Usage: uv run python scripts/bench_search.py [MB]
"""

import random
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))

from fixture import SCHEMA  # noqa: E402

from whatsapp_mcp.config import Config  # noqa: E402
from whatsapp_mcp.queries import search_messages  # noqa: E402

WORDS = (
    "apple river window lantern coffee garden planet violin harbor pencil meadow thunder "
    "bridge cactus ribbon puzzle orange silver forest rocket marble canyon pillow whisper"
).split()


def build(path: Path, target_mb: int) -> tuple[int, int]:
    rng = random.Random(1)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    chats = 300
    conn.executemany(
        "INSERT INTO ZWACHATSESSION VALUES (?,?,?,?,0,0,0,?)",
        [(i, f"chat{i}@s.test", f"Chat {i}", i % 2, 7e8) for i in range(1, chats + 1)],
    )
    pk, target = 0, target_mb * 1024 * 1024
    while path.stat().st_size < target:
        rows = []
        for _ in range(20000):
            pk += 1
            text = " ".join(rng.choices(WORDS, k=rng.randint(5, 60)))
            rows.append(
                (
                    pk,
                    rng.randint(1, chats),
                    text,
                    6e8 + pk * 30.0,
                    rng.randint(0, 1),
                    "x@s.test",
                    None,
                    None,
                    0,
                )
            )
        conn.executemany("INSERT INTO ZWAMESSAGE VALUES (?,?,?,?,?,?,?,?,?)", rows)
        conn.commit()
    conn.close()
    return pk, chats


def timed(label: str, **kw: object) -> None:
    t = time.perf_counter()
    page = search_messages(DB, Config(), limit=50, **kw)  # type: ignore[arg-type]
    print(f"{label:<28} {time.perf_counter() - t:7.3f}s  rows={len(page.messages)}")


if __name__ == "__main__":
    mb = int(sys.argv[1]) if len(sys.argv) > 1 else 85
    with tempfile.TemporaryDirectory() as d:
        DB = Path(d) / "bench.sqlite"
        n, _ = build(DB, mb)
        print(f"messages={n} size={DB.stat().st_size / 1e6:.1f} MB")
        timed("no-match search", query="zzqxnomatch")
        timed("chat-filtered (no match)", query="zzqxnomatch", chat_id="chat7@s.test")
        timed("chat-filtered (match)", query="apple river", chat_id="chat7@s.test")
        timed(
            "date-filtered (no match)", query="zzqxnomatch", since="2021-01-01", until="2022-01-01"
        )
        timed("date-filtered (match)", query="apple river", since="2020-01-10", until="2020-01-12")
        timed("common match", query="apple")
