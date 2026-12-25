"""ELIX long-term memory.

  * "remember that ..." / "forget ..." user facts
  * SQLite question/answer cache that grows over time and serves as an
    offline brain when no LLM is reachable (fuzzy-matched with difflib)
"""
from __future__ import annotations

import difflib
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(os.getenv("ELIX_DB") or Path(__file__).with_name("elix_memory.db"))


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", text.lower()).strip()


class Memory:
    def __init__(self, path: Path = DB_PATH):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(
            """
            CREATE TABLE IF NOT EXISTS facts (id INTEGER PRIMARY KEY, fact TEXT UNIQUE, ts REAL);
            CREATE TABLE IF NOT EXISTS qa (q TEXT PRIMARY KEY, a TEXT, hits INTEGER DEFAULT 1, ts REAL);
            CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, role TEXT, text TEXT, ts REAL);
            CREATE TABLE IF NOT EXISTS state (k TEXT PRIMARY KEY, v TEXT);
            """
        )
        self.db.commit()

    # ---- user facts ------------------------------------------------------
    def remember(self, fact: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO facts(fact, ts) VALUES(?, ?)", (fact.strip(), time.time()))
            self.db.commit()

    def forget(self, needle: str) -> int:
        with self._lock:
            cur = self.db.execute("DELETE FROM facts WHERE fact LIKE ?", (f"%{needle.strip()}%",))
            self.db.commit()
            return cur.rowcount

    def facts(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT fact FROM facts ORDER BY ts")]

    # ---- conversation log -----------------------------------------------
    def log(self, role: str, text: str) -> None:
        with self._lock:
            self.db.execute("INSERT INTO log(role, text, ts) VALUES(?, ?, ?)", (role, text, time.time()))
            self.db.commit()

    def recent(self, n: int = 16) -> list[dict]:
        rows = self.db.execute("SELECT role, text FROM log ORDER BY id DESC LIMIT ?", (n,)).fetchall()
        msgs = [{"role": r, "content": t} for r, t in reversed(rows)]
        # API wants alternating turns starting with user
        while msgs and msgs[0]["role"] != "user":
            msgs.pop(0)
        merged: list[dict] = []
        for m in msgs:
            if merged and merged[-1]["role"] == m["role"]:
                merged[-1]["content"] += "\n" + m["content"]
            else:
                merged.append(dict(m))
        return merged

    # ---- Friday-style Q/A cache -----------------------------------------
    def cache(self, q: str, a: str) -> None:
        key = _norm(q)
        if not key or len(a) > 1200:
            return
        with self._lock:
            self.db.execute(
                "INSERT INTO qa(q, a, ts) VALUES(?, ?, ?) ON CONFLICT(q) DO UPDATE SET a=excluded.a, hits=hits+1, ts=excluded.ts",
                (key, a, time.time()),
            )
            self.db.commit()

    def recall(self, q: str, cutoff: float = 0.78) -> str | None:
        key = _norm(q)
        keys = [r[0] for r in self.db.execute("SELECT q FROM qa")]
        best = difflib.get_close_matches(key, keys, n=1, cutoff=cutoff)
        if not best:
            return None
        return self.db.execute("SELECT a FROM qa WHERE q=?", (best[0],)).fetchone()[0]

    # ---- persistent state (rage survives restarts) ----------------------
    def get_state(self, k: str, default: str = "") -> str:
        row = self.db.execute("SELECT v FROM state WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def set_state(self, k: str, v: str) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO state(k, v) VALUES(?, ?)", (k, v))
            self.db.commit()
