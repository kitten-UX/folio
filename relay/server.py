"""A connection broker, not a database.

The relay's job is to help nodes find and reach each other:

1. **Live forwarding** -- verified events are broadcast to subscribed
   connections immediately and are *not* stored.
2. **Peer introduction** -- nodes heartbeat (``presence``), optionally
   advertise their direct addresses (``advertise``); anyone can ask for the
   list of online peers (``peers``) and connect to them directly.
3. **Protected data only** -- events submitted through ``protect`` (WS
   message or ``POST /protect``) are stored and replayed first in ``pull`` /
   ``req``, because protected data cannot simply be re-fetched from its
   author.

Normal content storage happens on the nodes themselves.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from core.errors import ValidationError
from core.events import event_json, verify_event

MAX_FRAME_BYTES = 300_000
MAX_LIMIT = 100
HOLDER_ID_MAX = 80
ACTIVE_WINDOW_SECONDS = 90
MAX_RELAYS = 200
RELAY_TTL_SECONDS = 30 * 86400
DEFAULT_PUBLIC_PORT = 7700
DEFAULT_PROTECTED_TTL_SECONDS = 30 * 86400
IP_SERVICES = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
    "https://checkip.amazonaws.com",
)

log = logging.getLogger("relay")


def normalize_relay_url(raw: object) -> str:
    """Validate/canonicalize a relay URL; return '' if unusable."""
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text or len(text) > 200:
        return ""
    parsed = urlparse(text)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        return ""
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        return ""
    if parsed.path not in ("", "/"):
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is not None and not 1 <= port <= 65535:
        return ""
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_text = f":{port}" if port else ""
    return f"{parsed.scheme}://{host}{port_text}"


def ws_url_for_host(ip: str, port: int) -> str:
    """Build a ws:// URL, bracketing IPv6 literals."""
    host = f"[{ip}]" if ":" in ip else ip
    return f"ws://{host}:{port}"


def normalize_device_id(value: object) -> str:
    """Short random client-side identifier; avoids same-NAT devices colliding."""
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if not re.fullmatch(r"[a-z0-9_-]{4,24}", text):
        return ""
    return text


def detect_public_ip(timeout: float = 3.0) -> str:
    for url in IP_SERVICES:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "forum-relay/0.1"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = response.read(80).decode("ascii", "ignore").strip()
            ipaddress.ip_address(text)
            return text
        except Exception:  # noqa: BLE001 - try the next service
            continue
    try:
        candidate = socket.gethostbyname(socket.gethostname())
        ipaddress.ip_address(candidate)
        return candidate
    except Exception:  # noqa: BLE001
        return ""


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class RelayStore:
    def __init__(
        self,
        path: Path | str,
        protected_ttl_seconds: int = DEFAULT_PROTECTED_TTL_SECONDS,
    ) -> None:
        self.path = Path(path)
        self.protected_ttl_seconds = max(300, int(protected_ttl_seconds))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS protected (
                id TEXT PRIMARY KEY,
                pubkey TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                kind INTEGER NOT NULL,
                raw TEXT NOT NULL,
                size INTEGER NOT NULL,
                key_hash TEXT NOT NULL DEFAULT '',
                received_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_protected_created ON protected(created_at DESC);
            CREATE TABLE IF NOT EXISTS holders (
                event_id TEXT NOT NULL,
                node_id TEXT NOT NULL,
                seen_at INTEGER NOT NULL,
                PRIMARY KEY (event_id, node_id)
            );
            CREATE TABLE IF NOT EXISTS presence (
                node_id TEXT PRIMARY KEY,
                addresses TEXT NOT NULL DEFAULT '',
                last_seen INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS relays (
                url TEXT PRIMARY KEY,
                last_seen INTEGER NOT NULL,
                source TEXT NOT NULL DEFAULT ''
            );
            DROP TABLE IF EXISTS events;
            """
        )
        self._migrate_legacy_tables()
        self._conn.commit()

    def _migrate_legacy_tables(self) -> None:
        """Rebuild ephemeral tables whose schema predates a column change.

        Old deployments may carry a ``presence`` table without the
        ``addresses`` column (added with direct-address advertise).  Presence
        and holders are transient data, so rebuilding them is safe; the
        ``protected`` table (the only durable one) is never touched.
        """
        specs = {
            "presence": (
                {"node_id", "addresses", "last_seen"},
                """CREATE TABLE IF NOT EXISTS presence (
                       node_id TEXT PRIMARY KEY,
                       addresses TEXT NOT NULL DEFAULT '',
                       last_seen INTEGER NOT NULL
                   )""",
            ),
            "holders": (
                {"event_id", "node_id", "seen_at"},
                """CREATE TABLE IF NOT EXISTS holders (
                       event_id TEXT NOT NULL,
                       node_id TEXT NOT NULL,
                       seen_at INTEGER NOT NULL,
                       PRIMARY KEY (event_id, node_id)
                   )""",
            ),
            "relays": (
                {"url", "last_seen", "source"},
                """CREATE TABLE IF NOT EXISTS relays (
                       url TEXT PRIMARY KEY,
                       last_seen INTEGER NOT NULL,
                       source TEXT NOT NULL DEFAULT ''
                   )""",
            ),
        }
        for table, (required, create_sql) in specs.items():
            columns = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if columns and not required.issubset(columns):
                log.warning("legacy %s table schema detected; rebuilding (transient data)", table)
                self._conn.execute(f"DROP TABLE IF EXISTS {table}")
                self._conn.execute(create_sql)
        # protected 是唯一持久的数据：缺列时用 ALTER 补齐，绝不重建。
        protected_cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(protected)")}
        if protected_cols and "key_hash" not in protected_cols:
            log.warning("legacy protected table: adding key_hash column")
            self._conn.execute(
                "ALTER TABLE protected ADD COLUMN key_hash TEXT NOT NULL DEFAULT ''"
            )

    # ------------------------------------------------- protected events only
    def add_protected(self, event: dict, kh: str) -> bool:
        raw = event_json(event)
        with self._lock:
            cursor = self._conn.execute(
                """INSERT OR IGNORE INTO protected
                   (id, pubkey, created_at, kind, raw, size, key_hash, received_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (
                    event["id"],
                    event["pubkey"],
                    event["created_at"],
                    event["kind"],
                    raw,
                    len(raw.encode("utf-8")),
                    kh,
                    int(time.time()),
                ),
            )
            self._conn.commit()
            self._prune_expired_locked()
            return cursor.rowcount > 0

    def _prune_expired_locked(self) -> None:
        cutoff = int(time.time()) - self.protected_ttl_seconds
        self._conn.execute("DELETE FROM protected WHERE received_at < ?", (cutoff,))
        self._conn.commit()

    def query_protected(self, filt: dict, limit: int) -> list[dict]:
        clauses: list[str] = []
        params: list[object] = []
        kinds = filt.get("kinds")
        if isinstance(kinds, list) and kinds:
            cleaned = [k for k in kinds if isinstance(k, int)][:10]
            if cleaned:
                clauses.append("kind IN ({})".format(",".join("?" for _ in cleaned)))
                params.extend(cleaned)
        authors = filt.get("authors")
        if isinstance(authors, list) and authors:
            cleaned = [a for a in authors if isinstance(a, str) and len(a) == 64][:50]
            if cleaned:
                clauses.append("pubkey IN ({})".format(",".join("?" for _ in cleaned)))
                params.extend(cleaned)
        ids = filt.get("ids")
        if isinstance(ids, list) and ids:
            cleaned = [i for i in ids if isinstance(i, str) and len(i) == 64][:50]
            if cleaned:
                clauses.append("id IN ({})".format(",".join("?" for _ in cleaned)))
                params.extend(cleaned)
        since = filt.get("since")
        if isinstance(since, int):
            clauses.append("created_at >= ?")
            params.append(since)
        until = filt.get("until")
        if isinstance(until, int):
            clauses.append("created_at <= ?")
            params.append(until)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT raw FROM protected{where} ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [json.loads(row["raw"]) for row in rows]

    def protected_count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM protected").fetchone()[0])

    # -------------------------------------------------------- holder records
    def add_holder(self, event_id: str, node_id: str) -> None:
        if not node_id or len(node_id) > HOLDER_ID_MAX:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR IGNORE INTO holders(event_id, node_id, seen_at) VALUES (?,?,?)",
                (event_id, node_id, int(time.time())),
            )
            self._conn.commit()

    def holders(self, ids: list[str]) -> dict[str, int]:
        if not ids:
            return {}
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT event_id, COUNT(*) AS n FROM holders WHERE event_id IN ({placeholders}) "
                "GROUP BY event_id",
                ids,
            ).fetchall()
        return {row["event_id"]: int(row["n"]) for row in rows}

    # --------------------------------------------------- presence / peers
    def touch_presence(self, node_id: str, addresses: list[str] | None = None) -> None:
        """Record a heartbeat.  Presence is deliberately unauthenticated."""
        if not node_id or len(node_id) > HOLDER_ID_MAX:
            return
        now = int(time.time())
        joined = ";".join(addresses or [])[:500]
        with self._lock:
            self._conn.execute(
                """INSERT INTO presence(node_id, addresses, last_seen) VALUES (?,?,?)
                   ON CONFLICT(node_id) DO UPDATE SET
                     last_seen = excluded.last_seen,
                     addresses = CASE WHEN excluded.addresses != ''
                                      THEN excluded.addresses ELSE presence.addresses END""",
                (node_id, joined, now),
            )
            self._conn.execute("DELETE FROM presence WHERE last_seen < ?", (now - 7 * 86400,))
            self._conn.commit()

    def online_peers(self, window_seconds: int = ACTIVE_WINDOW_SECONDS) -> list[dict]:
        cutoff = int(time.time()) - max(0, int(window_seconds))
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, addresses, last_seen FROM presence "
                "WHERE last_seen >= ? ORDER BY last_seen DESC LIMIT 200",
                (cutoff,),
            ).fetchall()
        peers = []
        for row in rows:
            peers.append(
                {
                    "node_id": row["node_id"],
                    "addresses": [a for a in row["addresses"].split(";") if a],
                    "last_seen": int(row["last_seen"]),
                }
            )
        return peers

    def active_nodes(self, window_seconds: int = ACTIVE_WINDOW_SECONDS) -> int:
        return len(self.online_peers(window_seconds))

    def stats(self, window_seconds: int = ACTIVE_WINDOW_SECONDS) -> dict:
        return {
            "protected_events": self.protected_count(),
            "active_nodes": self.active_nodes(window_seconds),
            "window_seconds": int(window_seconds),
            "relays": self.relay_count(),
        }

    # ---------------------------------------------------------- relay gossip
    def add_relay(self, url: object, source: str = "gossip") -> bool:
        normalized = normalize_relay_url(url)
        if not normalized:
            return False
        now = int(time.time())
        with self._lock:
            before = self._conn.execute(
                "SELECT 1 FROM relays WHERE url = ?", (normalized,)
            ).fetchone()
            self._conn.execute(
                """INSERT INTO relays(url, last_seen, source) VALUES (?,?,?)
                   ON CONFLICT(url) DO UPDATE SET last_seen = excluded.last_seen,
                   source = excluded.source""",
                (normalized, now, source[:32]),
            )
            self._conn.execute(
                "DELETE FROM relays WHERE last_seen < ?", (now - RELAY_TTL_SECONDS,)
            )
            self._conn.execute(
                """DELETE FROM relays WHERE url IN (
                     SELECT url FROM relays ORDER BY last_seen DESC LIMIT -1 OFFSET ?)""",
                (MAX_RELAYS,),
            )
            self._conn.commit()
            return before is None

    def list_relays(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT url, last_seen FROM relays ORDER BY last_seen DESC LIMIT ?",
                (max(1, min(MAX_RELAYS, int(limit))),),
            ).fetchall()
        return [{"url": row["url"], "last_seen": int(row["last_seen"])} for row in rows]

    def relay_count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM relays").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def _matches(event: dict, filt: dict) -> bool:
    kinds = filt.get("kinds")
    if isinstance(kinds, list):
        cleaned = [k for k in kinds if isinstance(k, int)]
        if cleaned and event["kind"] not in cleaned:
            return False
    authors = filt.get("authors")
    if isinstance(authors, list):
        cleaned = [a for a in authors if isinstance(a, str)]
        if cleaned and event["pubkey"] not in cleaned:
            return False
    since = filt.get("since")
    if isinstance(since, int) and event["created_at"] < since:
        return False
    until = filt.get("until")
    if isinstance(until, int) and event["created_at"] > until:
        return False
    return True


def _safe_limit(value: object, default: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(1, min(MAX_LIMIT, number))


class RelayServer:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 7700,
        db_path: Path | str = "relay.db",
        max_content_chars: int = 20000,
        protected_ttl_seconds: int = DEFAULT_PROTECTED_TTL_SECONDS,
        public: bool = False,
        advertise_url: str = "",
        peers: list[str] | None = None,
        gossip_interval: float = 45.0,
        protect_keys: list[str] | None = None,
        protect_port: int = 0,
    ) -> None:
        loopback = host in ("127.0.0.1", "localhost", "::1")
        if not loopback and not (public and host == "0.0.0.0"):
            raise ValueError("relay may only bind to loopback unless --public is set")
        self.host = host
        self.port = int(port)
        self.store = RelayStore(db_path, protected_ttl_seconds=protected_ttl_seconds)
        self.max_content_chars = max(100, min(20000, int(max_content_chars)))
        self.protect_key_hashes = {key_hash(k) for k in (protect_keys or []) if k}
        self.protect_port = int(protect_port)
        self.clients: dict[ServerConnection, dict] = {}
        self._server = None
        self._http_server = None
        self.advertise_url = normalize_relay_url(advertise_url)
        if advertise_url and not self.advertise_url:
            raise ValueError(f"invalid advertise URL: {advertise_url}")
        self.peers = [url for url in (normalize_relay_url(item) for item in (peers or [])) if url]
        self.gossip_interval = max(10.0, float(gossip_interval))
        self._gossip_task: asyncio.Task | None = None

    async def start(self) -> None:
        self._server = await serve(
            self._handler,
            self.host,
            self.port,
            max_size=MAX_FRAME_BYTES,
            ping_interval=20,
            ping_timeout=20,
        )
        sockets = self._server.sockets
        if sockets:
            self.port = sockets[0].getsockname()[1]
        if self.protect_port:
            self._http_server = await asyncio.start_server(
                self._protect_http_handler, self.host, self.protect_port
            )
        if self.advertise_url:
            self.store.add_relay(self.advertise_url, "self")
        for peer in self.peers:
            if peer != self.advertise_url:
                self.store.add_relay(peer, "seed")
        if self.advertise_url:
            self._gossip_task = asyncio.create_task(self._gossip_loop())

    async def stop(self) -> None:
        if self._gossip_task is not None:
            self._gossip_task.cancel()
            try:
                await self._gossip_task
            except asyncio.CancelledError:
                pass
            self._gossip_task = None
        if self._http_server is not None:
            self._http_server.close()
            await self._http_server.wait_closed()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
        self.store.close()

    # ------------------------------------------------------- protect endpoint
    async def _protect_http_handler(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5)
            parts = request_line.decode("latin-1").split()
            headers: dict[str, str] = {}
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5)
                if line in (b"\r\n", b"\n", b""):
                    break
                text = line.decode("latin-1")
                if ":" in text:
                    name, _, value = text.partition(":")
                    headers[name.strip().lower()] = value.strip()
            length = min(int(headers.get("content-length", "0") or 0), MAX_FRAME_BYTES)
            body = await asyncio.wait_for(reader.readexactly(length), timeout=5) if length else b"{}"
            status, payload = 400, {"ok": False, "error": "bad request"}
            if len(parts) >= 2 and parts[0] == "POST" and parts[1].rstrip("/") == "/protect":
                try:
                    data = json.loads(body.decode("utf-8"))
                    result = self.protect(data.get("event"), str(data.get("key", "")))
                    status = 200 if result.get("ok") else 403
                    payload = result
                except ValidationError as exc:
                    status, payload = 400, {"ok": False, "error": f"{exc.code}: {exc}"}
                except ValueError:
                    status, payload = 400, {"ok": False, "error": "invalid json"}
            response = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            reason = {200: "OK", 400: "Bad Request", 403: "Forbidden"}.get(status, "Error")
            writer.write(
                (
                    "HTTP/1.1 {code} {reason}\r\n"
                    "Content-Type: application/json\r\n"
                    "Content-Length: {n}\r\n"
                    "Connection: close\r\n\r\n"
                ).format(code=status, reason=reason, n=len(response)).encode("latin-1")
                + response
            )
            await writer.drain()
        except Exception:  # noqa: BLE001 - keep the server alive
            pass
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    def protect(self, event: object, key: str) -> dict:
        """Validate and store a protected event.  This is the only storage."""
        checked = verify_event(event, self.max_content_chars)
        if self.protect_key_hashes and key_hash(key) not in self.protect_key_hashes:
            return {"ok": False, "error": "bad protection key"}
        stored = self.store.add_protected(checked, key_hash(key) if key else "")
        return {"ok": True, "id": checked["id"], "stored": stored}

    # ---------------------------------------------------------------- gossip
    def _relay_payload(self) -> list[dict]:
        return [item for item in self.store.list_relays(50) if item["url"] != self.advertise_url]

    async def _gossip_loop(self) -> None:
        await asyncio.sleep(5)
        while True:
            try:
                await self._gossip_once()
            except Exception:  # noqa: BLE001 - gossip is best effort
                log.exception("relay gossip failed")
            await asyncio.sleep(self.gossip_interval)

    async def _gossip_once(self) -> None:
        peers = [
            item["url"]
            for item in self.store.list_relays(20)
            if item["url"] != self.advertise_url
        ][:10]
        if peers:
            await asyncio.gather(*(self._gossip_peer(url) for url in peers), return_exceptions=True)

    async def _gossip_peer(self, url: str) -> None:
        if not self.advertise_url or url == self.advertise_url:
            return
        try:
            async with ws_connect(
                url,
                open_timeout=5,
                close_timeout=2,
                max_size=MAX_FRAME_BYTES,
            ) as ws:
                await ws.send(
                    json.dumps(
                        {
                            "type": "relay_gossip",
                            "url": self.advertise_url,
                            "relays": [item["url"] for item in self.store.list_relays(50)],
                        },
                        ensure_ascii=False,
                    )
                )
                for _ in range(3):
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                    message = json.loads(raw)
                    if not isinstance(message, dict) or message.get("type") != "relays":
                        continue
                    for item in message.get("relays", [])[:50]:
                        relay_url = item.get("url") if isinstance(item, dict) else item
                        if relay_url and relay_url != self.advertise_url:
                            self.store.add_relay(relay_url, "gossip")
                    return
        except Exception:  # noqa: BLE001 - peer may be offline
            log.debug("relay peer unavailable: %s", url)

    async def _send(self, ws: ServerConnection, payload: dict) -> None:
        try:
            await ws.send(json.dumps(payload, ensure_ascii=False))
        except ConnectionClosed:
            pass

    async def _handler(self, ws: ServerConnection) -> None:
        state = {"node_id": "", "device_id": "", "peer_id": "", "subs": {}}
        self.clients[ws] = state
        log.info("client connected: %s", ws.remote_address)
        try:
            async for raw in ws:
                if not isinstance(raw, str) or len(raw) > MAX_FRAME_BYTES:
                    await self._send(ws, {"type": "error", "message": "frame too large"})
                    await ws.close(code=1009, reason="too large")
                    break
                try:
                    message = json.loads(raw)
                except ValueError:
                    await self._send(ws, {"type": "error", "message": "invalid json"})
                    continue
                if not isinstance(message, dict):
                    await self._send(ws, {"type": "error", "message": "invalid message"})
                    continue
                await self._dispatch(ws, state, message)
        except ConnectionClosed:
            pass
        finally:
            self.clients.pop(ws, None)
            log.info("client disconnected: %s", ws.remote_address)

    async def _dispatch(self, ws: ServerConnection, state: dict, message: dict) -> None:
        kind = message.get("type")
        if kind == "hello":
            node_id = message.get("node_id", "")
            device_id = normalize_device_id(message.get("device_id"))
            if isinstance(node_id, str) and len(node_id) <= HOLDER_ID_MAX:
                state["node_id"] = node_id
                state["device_id"] = device_id
                state["peer_id"] = f"{node_id}@{device_id}" if device_id else node_id
                if state["peer_id"]:
                    self.store.touch_presence(state["peer_id"])
            await self._send(ws, {"type": "hello", "ok": True})
            return

        if kind == "presence":
            if not state["peer_id"]:
                await self._send(ws, {"type": "error", "message": "presence requires hello"})
                return
            self.store.touch_presence(state["peer_id"])
            await self._send(ws, {"type": "ok", "accepted": True})
            return

        if kind == "advertise":
            if not state["peer_id"]:
                await self._send(ws, {"type": "error", "message": "advertise requires hello"})
                return
            raw_addresses = message.get("addresses")
            addresses: list[str] = []
            if isinstance(raw_addresses, list):
                for item in raw_addresses[:10]:
                    if isinstance(item, str) and 1 <= len(item) <= 100:
                        addresses.append(item.strip())
            self.store.touch_presence(state["peer_id"], addresses)
            await self._send(ws, {"type": "ok", "accepted": True})
            return

        if kind == "peers":
            peers = [
                item
                for item in self.store.online_peers()
                if not state["peer_id"] or item["node_id"] != state["peer_id"]
            ]
            await self._send(ws, {"type": "peers", "peers": peers})
            return

        if kind == "relays":
            await self._send(ws, {"type": "relays", "relays": self._relay_payload()})
            return

        if kind == "relay_gossip":
            peer_url = normalize_relay_url(message.get("url"))
            if peer_url and peer_url != self.advertise_url:
                self.store.add_relay(peer_url, "gossip")
            incoming = message.get("relays")
            if isinstance(incoming, list):
                for item in incoming[:50]:
                    relay_url = item.get("url") if isinstance(item, dict) else item
                    if relay_url and relay_url != self.advertise_url:
                        self.store.add_relay(relay_url, "gossip")
            await self._send(ws, {"type": "relays", "relays": self._relay_payload()})
            return

        if kind == "stats":
            payload = self.store.stats()
            payload.update({"type": "stats", "connected_clients": len(self.clients)})
            await self._send(ws, payload)
            return

        if kind == "event":
            event = message.get("event")
            if not isinstance(event, dict):
                await self._send(ws, {"type": "error", "message": "missing event"})
                return
            try:
                checked = verify_event(event, self.max_content_chars)
            except ValidationError as exc:
                log.warning(
                    "event rejected: id=%s kind=%s reason=%s",
                    event.get("id", ""),
                    event.get("kind", ""),
                    exc,
                )
                if exc.code == "bad_id":
                    # Debug aid: dump the raw event so the sender can compare
                    # what they signed against what the relay recomputed.
                    try:
                        log.warning("rejected event dump: %s", event_json(event))
                    except Exception:  # noqa: BLE001
                        log.warning("rejected event dump failed: %r", event)
                await self._send(
                    ws,
                    {
                        "type": "ok",
                        "id": event.get("id", ""),
                        "accepted": False,
                        "message": f"{exc.code}: {exc}",
                    },
                )
                return
            # Forwarded live only -- the relay never stores normal events.
            if state["peer_id"]:
                self.store.add_holder(checked["id"], state["peer_id"])
            await self._broadcast(checked, sender=ws)
            await self._send(
                ws,
                {
                    "type": "ok",
                    "id": checked["id"],
                    "accepted": True,
                    "stored": False,
                    "message": "forwarded",
                },
            )
            return

        if kind == "protect":
            result = self.protect(message.get("event"), str(message.get("key", "")))
            await self._send(ws, {"type": "protect_result", **result})
            return

        if kind == "req":
            filt = message.get("filter")
            if not isinstance(filt, dict):
                await self._send(ws, {"type": "error", "message": "invalid filter"})
                return
            sub_id = str(message.get("sub_id", "sub"))[:64]
            limit = _safe_limit(message.get("limit", 50), 50)
            if len(state["subs"]) < 20:
                state["subs"][sub_id] = filt
            # Protected events are replayed first, live events follow.
            for event in self.store.query_protected(filt, limit):
                await self._send(ws, {"type": "event", "sub_id": sub_id, "event": event})
            await self._send(ws, {"type": "eose", "sub_id": sub_id})
            return

        if kind == "pull":
            limit = _safe_limit(message.get("limit", 20), 20)
            sub_id = str(message.get("sub_id", "pull"))[:64]
            # Pull returns protected data only; normal content must be
            # exchanged directly between nodes (see peers).
            for event in self.store.query_protected({}, limit):
                await self._send(ws, {"type": "event", "sub_id": sub_id, "event": event})
            await self._send(ws, {"type": "eose", "sub_id": sub_id})
            return

        if kind == "hold":
            ids = message.get("ids")
            if not isinstance(ids, list):
                await self._send(ws, {"type": "error", "message": "invalid ids"})
                return
            if state["peer_id"]:
                for event_id in ids[:200]:
                    if isinstance(event_id, str) and len(event_id) == 64:
                        self.store.add_holder(event_id, state["peer_id"])
            await self._send(ws, {"type": "ok", "accepted": True})
            return

        if kind == "holders":
            ids = message.get("ids")
            if not isinstance(ids, list):
                await self._send(ws, {"type": "error", "message": "invalid ids"})
                return
            cleaned = [i for i in ids[:200] if isinstance(i, str) and len(i) == 64]
            await self._send(ws, {"type": "holders", "counts": self.store.holders(cleaned)})
            return

        await self._send(ws, {"type": "error", "message": "unknown message type"})

    async def _broadcast(self, event: dict, sender: ServerConnection) -> None:
        payload = None
        for client, state in list(self.clients.items()):
            if client is sender:
                continue
            for sub_id, filt in list(state["subs"].items()):
                if _matches(event, filt):
                    if payload is None:
                        payload = {"type": "event", "sub_id": sub_id, "event": event}
                    else:
                        payload = dict(payload, sub_id=sub_id)
                    await self._send(client, payload)


async def _run(args) -> None:
    host = "0.0.0.0" if args.public else args.host
    advertise = normalize_relay_url(args.advertise) if args.advertise else ""
    if args.public and not advertise:
        public_ip = args.public_ip or detect_public_ip()
        if not public_ip:
            raise SystemExit(
                "无法自动检测公网 IP；请加 --public-ip 你的公网IP，"
                "或用 --advertise ws://IP:端口"
            )
        advertise = ws_url_for_host(public_ip, args.port)
    peers = list(args.peer or [])
    env_peers = os.environ.get("FORUM_RELAY_PEERS", "")
    if env_peers:
        peers.extend(item for item in env_peers.split(",") if item.strip())
    server = RelayServer(
        host,
        args.port,
        args.db,
        args.max_content,
        protected_ttl_seconds=args.protected_ttl,
        public=args.public,
        advertise_url=advertise,
        peers=peers,
        gossip_interval=args.gossip_interval,
        protect_keys=[k for k in (args.protect_key or []) if k],
        protect_port=args.protect_port,
    )
    await server.start()
    print(f"relay listening on {host}:{server.port}", flush=True)
    if server.protect_port:
        print(f"protect endpoint: http://{host}:{server.protect_port}/protect", flush=True)
    if advertise:
        print(f"public relay: {advertise}", flush=True)
        print("把这个地址填到客户端的中继设置；其他中继可用 --peer 加入。", flush=True)
    print(f"known relays: {server.store.relay_count()}", flush=True)
    log.info("database: %s", args.db)
    try:
        await asyncio.Future()
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="forum relay (connection broker)")
    parser.add_argument("--host", default="127.0.0.1", help="bind host; use --public for 0.0.0.0")
    parser.add_argument("--port", type=int, default=DEFAULT_PUBLIC_PORT)
    parser.add_argument("--db", default="relay.db")
    parser.add_argument("--max-content", type=int, default=20000, help="hard protocol limit (100-20000)")
    parser.add_argument(
        "--protected-ttl",
        type=int,
        default=DEFAULT_PROTECTED_TTL_SECONDS,
        help="seconds to keep protected events (default 30 days)",
    )
    parser.add_argument(
        "--protect-port",
        type=int,
        default=DEFAULT_PUBLIC_PORT + 1,
        help="HTTP port for POST /protect (0 disables, default: ws port + 1)",
    )
    parser.add_argument(
        "--protect-key",
        action="append",
        help="protection key accepted by POST /protect (repeatable; empty set = open)",
    )
    parser.add_argument("--public", action="store_true", help="bind 0.0.0.0 and print the public ws:// address")
    parser.add_argument("--public-ip", default="", help="public IP to advertise (skip detection)")
    parser.add_argument("--advertise", default="", help="full ws://host:port to advertise")
    parser.add_argument("--peer", action="append", help="seed relay URL (repeatable)")
    parser.add_argument("--gossip-interval", type=float, default=45.0, help="seconds between relay gossip rounds")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
