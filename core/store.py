"""SQLite storage with a rolling cache pool and a permanent pinned pool.

Deletion is a two-step, signature-bound process: a tombstone is only accepted
once its signer is proven to be the author of the referenced event.  If the
original has not arrived yet the tombstone is parked as *pending* and checked
when (if) the target shows up.  Verified tombstones permanently block that id.

Filtering happens *before* ``add_event`` is called (see ``core.filters``), so
filtered content never reaches this module.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Iterable, Sequence

from . import KIND_DELETE, KIND_FEATURE, KIND_POST, KIND_REPLY, KIND_UNFEATURE
from .events import EVENT_FIELDS, ancestor_ids, event_json

POOL_CACHE = "cache"
POOL_PIN = "pin"

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    pubkey TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    kind INTEGER NOT NULL,
    tags TEXT NOT NULL,
    content TEXT NOT NULL,
    sig TEXT NOT NULL,
    raw TEXT NOT NULL,
    size INTEGER NOT NULL,
    pool TEXT NOT NULL DEFAULT 'cache',
    is_own INTEGER NOT NULL DEFAULT 0,
    is_following INTEGER NOT NULL DEFAULT 0,
    received_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_pool ON events(pool, created_at);
CREATE INDEX IF NOT EXISTS idx_events_pubkey ON events(pubkey);
CREATE TABLE IF NOT EXISTS tombstones (
    target_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    pubkey TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS ai_cache (
    content_hash TEXT PRIMARY KEY,
    flagged INTEGER NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS features (
    target_id TEXT PRIMARY KEY,
    event_id TEXT NOT NULL,
    pubkey TEXT NOT NULL,
    action INTEGER NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS protections (
    event_id TEXT NOT NULL,
    server TEXT NOT NULL,
    status TEXT NOT NULL,
    response TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (event_id, server)
);
CREATE TABLE IF NOT EXISTS notes (
    address TEXT PRIMARY KEY,
    note TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _row_to_event(row: sqlite3.Row) -> dict:
    event = {
        "id": row["id"],
        "pubkey": row["pubkey"],
        "created_at": row["created_at"],
        "kind": row["kind"],
        "tags": json.loads(row["tags"]),
        "content": row["content"],
        "sig": row["sig"],
    }
    event["_own"] = bool(row["is_own"])
    event["_pinned"] = row["pool"] == POOL_PIN
    event["_following"] = bool(row["is_following"])
    event["_received_at"] = row["received_at"]
    event["_size"] = row["size"]
    return event


class Store:
    def __init__(
        self,
        path: Path | str,
        cache_max_events: int = 300,
        cache_max_mb: int = 20,
        following: Iterable[str] = (),
    ) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_max_events = max(1, int(cache_max_events))
        self.cache_max_bytes = max(1, int(cache_max_mb)) * 1024 * 1024
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(SCHEMA)
        self._conn.commit()
        self._following: set[str] = set(following)
        self._sync_following()

    # ------------------------------------------------------------------ basics
    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _sync_following(self) -> None:
        with self._lock:
            self._conn.execute("UPDATE events SET is_following = 0")
            if self._following:
                placeholders = ",".join("?" for _ in self._following)
                self._conn.execute(
                    f"UPDATE events SET is_following = 1 WHERE pubkey IN ({placeholders})",
                    tuple(self._following),
                )
            self._conn.commit()

    def set_following(self, pubkeys: Iterable[str]) -> None:
        with self._lock:
            self._following = {p for p in pubkeys if isinstance(p, str) and len(p) == 64}
            self._sync_following()

    def following(self) -> set[str]:
        return set(self._following)

    # ------------------------------------------------------------------- reads
    def get_event(self, event_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
            return _row_to_event(row) if row else None

    def has(self, event_id: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT 1 FROM events WHERE id = ?", (event_id,)).fetchone()
            return row is not None

    def is_tombstoned(self, event_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM tombstones WHERE target_id = ? AND verified = 1", (event_id,)
            ).fetchone()
            return row is not None

    def tombstone_info(self, event_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tombstones WHERE target_id = ?", (event_id,)
            ).fetchone()
            return dict(row) if row else None

    def tombstoned_ids(self) -> list[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT target_id FROM tombstones WHERE verified = 1"
            ).fetchall()
            return [row["target_id"] for row in rows]

    def list_events(
        self,
        kinds: Sequence[int] = (KIND_POST, KIND_REPLY),
        limit: int = 50,
        offset: int = 0,
        pool: str | None = None,
    ) -> list[dict]:
        limit = max(1, min(200, int(limit)))
        offset = max(0, int(offset))
        sql = "SELECT * FROM events WHERE kind IN ({})"
        params: list[object] = list(kinds)
        sql = sql.format(",".join("?" for _ in kinds))
        if pool:
            sql += " AND pool = ?"
            params.append(pool)
        sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
            return [_row_to_event(row) for row in rows]

    def feed(self, limit: int = 50, offset: int = 0) -> list[dict]:
        return self.list_events((KIND_POST, KIND_REPLY), limit, offset)

    def pinned(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE pool = ? ORDER BY created_at DESC LIMIT ?",
                (POOL_PIN, max(1, min(500, limit))),
            ).fetchall()
            return [_row_to_event(row) for row in rows]

    def own_events(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM events WHERE is_own = 1 ORDER BY created_at DESC LIMIT ?",
                (max(1, min(500, limit)),),
            ).fetchall()
            return [_row_to_event(row) for row in rows]

    def stats(self) -> dict:
        with self._lock:
            cache = self._conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM events WHERE pool = ?",
                (POOL_CACHE,),
            ).fetchone()
            pins = self._conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM events WHERE pool = ?",
                (POOL_PIN,),
            ).fetchone()
            tombstones = self._conn.execute(
                "SELECT COUNT(*) AS n FROM tombstones WHERE verified = 1"
            ).fetchone()
            pending = self._conn.execute(
                "SELECT COUNT(*) AS n FROM tombstones WHERE verified = 0"
            ).fetchone()
        return {
            "cache_events": cache["n"],
            "cache_bytes": cache["b"],
            "pinned_events": pins["n"],
            "pinned_bytes": pins["b"],
            "tombstones": tombstones["n"],
            "pending_tombstones": pending["n"],
            "cache_max_events": self.cache_max_events,
            "cache_max_mb": self.cache_max_bytes // (1024 * 1024),
        }

    # ------------------------------------------------------------------ writes
    def add_event(self, event: dict, own: bool = False) -> str:
        """Store an already-verified event.  Returns added/exists/tombstoned."""
        with self._lock:
            event_id = event["id"]
            if self.is_tombstoned(event_id):
                return "tombstoned"

            pending = self._conn.execute(
                "SELECT * FROM tombstones WHERE target_id = ? AND verified = 0", (event_id,)
            ).fetchone()
            if pending is not None:
                if pending["pubkey"] == event["pubkey"]:
                    self._conn.execute(
                        "UPDATE tombstones SET verified = 1 WHERE target_id = ?", (event_id,)
                    )
                    self._conn.execute("DELETE FROM events WHERE id = ?", (event_id,))
                    self._conn.commit()
                    return "tombstoned"
                # A forged pending tombstone from someone else: discard it.
                self._conn.execute("DELETE FROM tombstones WHERE target_id = ?", (event_id,))

            if event["kind"] == KIND_DELETE:
                if not self._record_tombstone(event):
                    return "invalid_tombstone"

            raw = event_json(event)
            size = len(raw.encode("utf-8"))
            is_following = 1 if event["pubkey"] in self._following else 0
            cursor = self._conn.execute(
                """INSERT OR IGNORE INTO events
                (id, pubkey, created_at, kind, tags, content, sig, raw, size, pool,
                 is_own, is_following, received_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    event_id,
                    event["pubkey"],
                    event["created_at"],
                    event["kind"],
                    json.dumps(event["tags"], ensure_ascii=False, separators=(",", ":")),
                    event["content"],
                    event["sig"],
                    raw,
                    size,
                    POOL_CACHE,
                    1 if own else 0,
                    is_following,
                    int(time.time()),
                ),
            )
            self._conn.commit()
            if cursor.rowcount == 0:
                return "exists"
            self._enforce_limit_locked()
            return "added"

    def _record_tombstone(self, event: dict) -> bool:
        targets = ancestor_ids(event)
        if len(targets) != 1:
            return False
        target_id = targets[0]
        target = self.get_event(target_id)
        if target is not None:
            if target["pubkey"] != event["pubkey"]:
                return False
            self._conn.execute(
                """INSERT INTO tombstones(target_id, event_id, pubkey, created_at, verified)
                   VALUES (?,?,?,?,1)
                   ON CONFLICT(target_id) DO UPDATE SET event_id=excluded.event_id,
                   pubkey=excluded.pubkey, created_at=excluded.created_at, verified=1""",
                (target_id, event["id"], event["pubkey"], event["created_at"]),
            )
            self._conn.execute("DELETE FROM events WHERE id = ?", (target_id,))
            self._conn.commit()
            return True
        # Unknown target: park it, do not hide anything yet.
        row = self._conn.execute(
            "SELECT pubkey, verified FROM tombstones WHERE target_id = ?", (target_id,)
        ).fetchone()
        if row is not None:
            if row["verified"]:
                return True
            if row["pubkey"] != event["pubkey"]:
                return False
        self._conn.execute(
            """INSERT INTO tombstones(target_id, event_id, pubkey, created_at, verified)
               VALUES (?,?,?,?,0)
               ON CONFLICT(target_id) DO UPDATE SET event_id=excluded.event_id,
               pubkey=excluded.pubkey, created_at=excluded.created_at""",
            (target_id, event["id"], event["pubkey"], event["created_at"]),
        )
        self._conn.commit()
        return True

    def apply_tombstone(self, event: dict) -> bool:
        """Validate+apply a kind-5 event.  Returns False if it is forged."""
        if event.get("kind") != KIND_DELETE:
            return False
        with self._lock:
            return self._record_tombstone(event)

    def apply_feature(self, event: dict) -> bool:
        """Apply a kind-8/9 event.  Only the original author can feature."""
        if event.get("kind") not in (KIND_FEATURE, KIND_UNFEATURE):
            return False
        target_id = event["tags"][0][1]
        action = 1 if event["kind"] == KIND_FEATURE else 0
        with self._lock:
            target = self._conn.execute(
                "SELECT pubkey FROM events WHERE id = ?", (target_id,)
            ).fetchone()
            verified = 0
            if target is not None and target["pubkey"] == event["pubkey"]:
                verified = 1
            self._conn.execute(
                """INSERT INTO features(target_id, event_id, pubkey, action, verified, created_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(target_id) DO UPDATE SET event_id=excluded.event_id,
                   pubkey=excluded.pubkey, action=excluded.action,
                   verified=excluded.verified, created_at=excluded.created_at""",
                (
                    target_id,
                    event["id"],
                    event["pubkey"],
                    action,
                    verified,
                    event["created_at"],
                ),
            )
            self._conn.commit()
            return True

    def is_featured(self, event_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT action, verified FROM features WHERE target_id = ?", (event_id,)
            ).fetchone()
            return bool(row and row["action"] == 1 and row["verified"])

    def featured_ids(self, pubkey: str | None = None, limit: int = 100) -> list[str]:
        with self._lock:
            if pubkey:
                rows = self._conn.execute(
                    """SELECT f.target_id FROM features f JOIN events e
                       ON e.id = f.target_id WHERE f.action = 1 AND f.verified = 1
                       AND e.pubkey = ? ORDER BY f.created_at DESC LIMIT ?""",
                    (pubkey, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT f.target_id FROM features f JOIN events e
                       ON e.id = f.target_id WHERE f.action = 1 AND f.verified = 1
                       ORDER BY f.created_at DESC LIMIT ?""",
                    (int(limit),),
                ).fetchall()
            return [row["target_id"] for row in rows]

    def events_by_pubkey(self, pubkey: str, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM events WHERE pubkey = ? AND kind IN (1,2)
                   ORDER BY created_at DESC LIMIT ?""",
                (pubkey, int(limit)),
            ).fetchall()
            return [_row_to_event(row) for row in rows]

    def latest_profile(self, pubkey: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM events WHERE pubkey = ? AND kind = 7
                   ORDER BY created_at DESC LIMIT 1""",
                (pubkey,),
            ).fetchone()
            return _row_to_event(row) if row else None

    def set_protection(self, event_id: str, server: str, status: str, response: str = "") -> None:
        now = int(time.time())
        with self._lock:
            self._conn.execute(
                """INSERT INTO protections(event_id, server, status, response, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(event_id, server) DO UPDATE SET status=excluded.status,
                   response=excluded.response, updated_at=excluded.updated_at""",
                (event_id, server[:200], status[:32], response[:2000], now),
            )
            self._conn.commit()

    def protection_state(self, event_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT server, status, response, updated_at FROM protections
                   WHERE event_id = ? ORDER BY updated_at DESC""",
                (event_id,),
            ).fetchall()
            return [
                {
                    "server": row["server"],
                    "status": row["status"],
                    "response": row["response"],
                    "updated_at": int(row["updated_at"]),
                }
                for row in rows
            ]

    def get_note(self, address: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT note FROM notes WHERE address = ?", (address,)
            ).fetchone()
            return row["note"] if row else ""

    def set_note(self, address: str, note: str) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO notes(address, note, updated_at) VALUES (?,?,?)
                   ON CONFLICT(address) DO UPDATE SET note=excluded.note,
                   updated_at=excluded.updated_at""",
                (address, note[:500], int(time.time())),
            )
            self._conn.commit()

    def pin(self, event_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE events SET pool = ? WHERE id = ?", (POOL_PIN, event_id)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def unpin(self, event_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE events SET pool = ? WHERE id = ? AND pool = ?",
                (POOL_CACHE, event_id, POOL_PIN),
            )
            self._conn.commit()
            if cursor.rowcount:
                self._enforce_limit_locked()
            return cursor.rowcount > 0

    def refresh_cache(self) -> int:
        """Drop the rolling cache but keep pins and the user's own posts."""
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM events WHERE pool = ? AND is_own = 0", (POOL_CACHE,)
            )
            self._conn.commit()
            return cursor.rowcount

    def _enforce_limit_locked(self) -> int:
        removed = 0
        while True:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n, COALESCE(SUM(size),0) AS b FROM events WHERE pool = ?",
                (POOL_CACHE,),
            ).fetchone()
            if row["n"] <= self.cache_max_events and row["b"] <= self.cache_max_bytes:
                break
            victim = self._conn.execute(
                """SELECT id FROM events
                   WHERE pool = ? AND is_own = 0
                   ORDER BY is_following ASC, created_at ASC, received_at ASC LIMIT 1""",
                (POOL_CACHE,),
            ).fetchone()
            if victim is None:
                break  # only own posts / pins left: never evict them
            self._conn.execute("DELETE FROM events WHERE id = ?", (victim["id"],))
            removed += 1
        self._conn.commit()
        return removed

    def enforce_cache_limit(self) -> int:
        with self._lock:
            return self._enforce_limit_locked()

    # -------------------------------------------------------------- AI cache
    def ai_cache_get(self, content_hash: str) -> bool | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT flagged FROM ai_cache WHERE content_hash = ?", (content_hash,)
            ).fetchone()
            return bool(row["flagged"]) if row else None

    def ai_cache_set(self, content_hash: str, flagged: bool) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO ai_cache(content_hash, flagged, created_at) VALUES (?,?,?)",
                (content_hash, 1 if flagged else 0, int(time.time())),
            )
            self._conn.execute(
                """DELETE FROM ai_cache WHERE content_hash IN (
                     SELECT content_hash FROM ai_cache ORDER BY created_at DESC LIMIT -1 OFFSET 5000)"""
            )
            self._conn.commit()

    # --------------------------------------------------------------- helpers
    def bare(self, event: dict) -> dict:
        """Strip local metadata so the event can be re-verified or relayed."""
        return {name: event[name] for name in EVENT_FIELDS}
