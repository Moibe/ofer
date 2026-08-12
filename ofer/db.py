"""SQLite-backed queue of generated usernames.

State machine per username: available -> retrieved -> used
(or retrieved -> available again via release(), for a retrieved-but-never-used one).

This is the source of truth for the "give me one, mark it used later" workflow
served by api/app.py. generate.py's txt output is a separate, unrelated
preview tool - usernames you print with it are NOT added to this queue.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "output" / "ofer.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS usernames (
    username      TEXT PRIMARY KEY,
    status        TEXT NOT NULL DEFAULT 'available',  -- 'available' | 'retrieved' | 'used'
    generated_at  TEXT NOT NULL,
    retrieved_at  TEXT,
    used_at       TEXT
);
CREATE INDEX IF NOT EXISTS ix_usernames_status ON usernames (status);
"""


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: FastAPI can open this dependency in one
        # threadpool thread and use it from another for the same request.
        # Safe here because each request gets its own connection via get_db()
        # and closes it when done - no two threads ever share one.
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Database":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def all_usernames(self) -> set[str]:
        rows = self.conn.execute("SELECT username FROM usernames").fetchall()
        return {r["username"] for r in rows}

    def insert_generated(self, names: list[str]) -> int:
        now = now_utc()
        cur = self.conn.executemany(
            "INSERT OR IGNORE INTO usernames (username, status, generated_at) VALUES (?, 'available', ?)",
            [(name, now) for name in names],
        )
        self.conn.commit()
        return cur.rowcount

    def next_available(self) -> str | None:
        row = self.conn.execute(
            "SELECT username FROM usernames WHERE status = 'available' ORDER BY generated_at ASC LIMIT 1"
        ).fetchone()
        return row["username"] if row else None

    def mark_retrieved(self, username: str) -> bool:
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'retrieved', retrieved_at = ?"
            " WHERE username = ? AND status = 'available'",
            (now_utc(), username),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def mark_used(self, username: str) -> bool:
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'used', used_at = ?"
            " WHERE username = ? AND status IN ('available', 'retrieved')",
            (now_utc(), username),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def release(self, username: str) -> bool:
        """Send a retrieved-but-unused username back to the available pool."""
        cur = self.conn.execute(
            "UPDATE usernames SET status = 'available', retrieved_at = NULL"
            " WHERE username = ? AND status = 'retrieved'",
            (username,),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def stats(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM usernames GROUP BY status"
        ).fetchall()
        counts = {r["status"]: r["n"] for r in rows}
        counts["total"] = sum(counts.values())
        return counts

    def list_by_status(self, status: str | None = None, limit: int = 200) -> list[dict]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM usernames WHERE status = ? ORDER BY generated_at DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM usernames ORDER BY generated_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]
