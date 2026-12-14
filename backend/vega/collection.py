"""Private, per-library local catalogue. Run disk operations off the event loop."""
from __future__ import annotations

import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from .model import restore_cover_art


class Collection:
    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def scope(secret: str, source: str, settings: dict) -> str:
        # A new account or share must never inherit someone else's results.
        identity = [source, *(settings.get(k, "") for k in ("url", "username", "domain", "api_key"))]
        return hmac.new(secret.encode(), json.dumps(identity).encode(), hashlib.sha256).hexdigest()

    def _open(self) -> sqlite3.Connection:
        if not self.path.exists():
            self.path.touch(mode=0o600, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        db.execute("""CREATE TABLE IF NOT EXISTS songs (
            scope TEXT, id TEXT, metadata TEXT, terms TEXT, played INTEGER DEFAULT 0,
            plays INTEGER DEFAULT 0, starred INTEGER DEFAULT 0, indexed INTEGER DEFAULT 0,
            PRIMARY KEY(scope,id))""")
        db.execute("CREATE INDEX IF NOT EXISTS songs_by_title ON songs(scope,terms,id)")
        db.execute("CREATE INDEX IF NOT EXISTS songs_by_history ON songs(scope,played DESC,id) WHERE played>0")
        db.execute("CREATE INDEX IF NOT EXISTS songs_by_star ON songs(scope,terms,id) WHERE starred=1")
        return db

    def save(self, scope: str, items: list[dict], action: str = "index", generation: int = 0) -> None:
        with closing(self._open()) as db, db:
            for song in items:
                terms = " ".join(str(song.get(k) or "") for k in ("artist", "title", "album", "year"))
                key = (scope, song["id"])
                db.execute("""INSERT INTO songs(scope,id,metadata,terms) VALUES(?,?,?,?)
                    ON CONFLICT(scope,id) DO UPDATE SET metadata=excluded.metadata, terms=excluded.terms
                    WHERE songs.metadata != excluded.metadata""",
                    (*key, json.dumps(song, ensure_ascii=False), terms.casefold()))
                if action == "played":
                    db.execute("UPDATE songs SET played=?,plays=plays+1 WHERE scope=? AND id=?",
                               (time.time_ns(), *key))
                elif action == "toggle":
                    db.execute("UPDATE songs SET starred=1-starred WHERE scope=? AND id=?", key)
                elif generation:
                    db.execute("UPDATE songs SET indexed=? WHERE scope=? AND id=?", (generation, *key))

    def finish(self, scope: str, generation: int) -> None:
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM songs WHERE scope=? AND indexed!=? AND played=0 AND starred=0",
                       (scope, generation))

    def page(self, scopes: tuple[str, ...], view: str, query: str, offset: int) -> dict:
        where, order = {
            "history": ("played>0", "played DESC"),
            "top": ("played>0", "plays DESC, played DESC"),
            "favorites": ("starred=1", "terms"),
            "all": ("1", "terms"),
        }[view]
        with closing(self._open()) as db:
            rows = db.execute(f"""SELECT metadata,starred,plays FROM songs
                WHERE scope IN ({",".join("?" for _ in scopes)}) AND {where} AND instr(terms,?)>0
                ORDER BY {order},scope,id LIMIT 101 OFFSET ?""",
                (*scopes, query.strip().casefold(), offset)).fetchall()
        return {"items": [dict(restore_cover_art(json.loads(meta)), starred=bool(star), plays=plays)
                          for meta, star, plays in rows[:100]], "has_more": len(rows) > 100}
