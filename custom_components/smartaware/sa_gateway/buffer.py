"""Durable local buffer (SQLite, WAL).

Bounded: when the row count exceeds `max_rows`, the OLDEST rows are deleted and counted in
`dropped_total`, which is reported in every heartbeat so the loss is visible server-side.
Rows are removed only after the server acknowledged them (accepted/duplicate/permanently rejected).
"""
import json
import sqlite3
import threading
from pathlib import Path


class Buffer:
    def __init__(self, path: str, max_rows: int):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.max_rows = max_rows
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS pending(
              id INTEGER PRIMARY KEY AUTOINCREMENT, dedup_key TEXT UNIQUE NOT NULL, payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)
        self.db.commit()

    def add(self, items: list[dict]) -> None:
        with self._lock:
            self.db.executemany("INSERT OR IGNORE INTO pending(dedup_key, payload) VALUES (?, ?)",
                                [(i["dedup_key"], json.dumps(i)) for i in items])
            excess = self.depth_unlocked() - self.max_rows
            if excess > 0:
                self.db.execute("DELETE FROM pending WHERE id IN (SELECT id FROM pending ORDER BY id LIMIT ?)", (excess,))
                self._meta_incr("dropped_total", excess)
            self.db.commit()

    def peek(self, n: int) -> list[tuple[int, dict]]:
        with self._lock:
            return [(i, json.loads(p)) for i, p in
                    self.db.execute("SELECT id, payload FROM pending ORDER BY id LIMIT ?", (n,))]

    def delete(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock:
            self.db.executemany("DELETE FROM pending WHERE id=?", [(i,) for i in ids])
            self.db.commit()

    def depth_unlocked(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM pending").fetchone()[0]

    def depth(self) -> int:
        with self._lock:
            return self.depth_unlocked()

    def _meta_incr(self, k: str, n: int) -> None:
        cur = int(self.get_meta(k, "0", _locked=True))
        self.db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (k, str(cur + n)))

    def get_meta(self, k: str, default: str | None = None, _locked: bool = False) -> str | None:
        def q():
            r = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
            return r[0] if r else default
        if _locked:
            return q()
        with self._lock:
            return q()

    def set_meta(self, k: str, v: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (k, v))
            self.db.commit()

    @property
    def dropped_total(self) -> int:
        return int(self.get_meta("dropped_total", "0"))
