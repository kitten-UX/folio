"""WebSocket client, rate-limited rebroadcaster and node sync helpers."""

from __future__ import annotations

import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable
from urllib.parse import urlparse

from websockets.sync.client import connect

from .config import Settings
from .errors import ForumError

MAX_MESSAGE_BYTES = 300_000
DEFAULT_TIMEOUT = 5.0
PRESENCE_INTERVAL = 30.0
PRESENCE_WINDOW = 90


class SyncError(ForumError):
    pass


def _validate_relay_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise SyncError(f"invalid relay URL: {url}")
    # ws:// is plaintext.  local testing and the project's own relay use it;
    # production deployments should put a TLS reverse proxy in front (wss://).
    return url


class RelayClient:
    def __init__(self, url: str, node_id: str = "", timeout: float = DEFAULT_TIMEOUT) -> None:
        self.url = _validate_relay_url(url)
        self.node_id = node_id
        self.timeout = timeout

    def _connect(self):
        return connect(
            self.url,
            open_timeout=self.timeout,
            close_timeout=1,
            max_size=MAX_MESSAGE_BYTES,
            ping_interval=20,
        )

    def _hello(self, ws) -> None:
        if self.node_id:
            ws.send(json.dumps({"type": "hello", "node_id": self.node_id}))

    def publish(self, event: dict) -> tuple[bool, str]:
        try:
            with self._connect() as ws:
                self._hello(ws)
                ws.send(json.dumps({"type": "event", "event": event}, ensure_ascii=False))
                for _ in range(10):
                    message = json.loads(ws.recv(timeout=self.timeout))
                    if message.get("type") == "ok" and message.get("id") == event.get("id"):
                        return bool(message.get("accepted")), str(message.get("message", ""))
                return False, "relay did not acknowledge the event"
        except Exception as exc:  # noqa: BLE001 - network errors become False
            return False, str(exc)

    def pull(self, limit: int = 20, kinds: Iterable[int] | None = None) -> list[dict]:
        request = {"type": "pull", "sub_id": "pull", "limit": int(limit)}
        if kinds:
            request["kinds"] = list(kinds)
        events: list[dict] = []
        max_messages = max(20, int(limit) * 2) + 10
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps(request))
            for _ in range(max_messages):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "event" and message.get("sub_id") == "pull":
                    if isinstance(message.get("event"), dict):
                        events.append(message["event"])
                elif message.get("type") == "eose":
                    break
                elif message.get("type") == "error":
                    raise SyncError(str(message.get("message", "relay error")))
        return events

    def holders(self, ids: Iterable[str]) -> dict[str, int]:
        wanted = [item for item in ids if isinstance(item, str) and len(item) == 64][:200]
        if not wanted:
            return {}
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps({"type": "holders", "ids": wanted}))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "holders":
                    counts = message.get("counts")
                    return {k: int(v) for k, v in counts.items() if k in wanted} if isinstance(counts, dict) else {}
                if message.get("type") == "error":
                    raise SyncError(str(message.get("message", "relay error")))
        return {}

    def hold(self, ids: Iterable[str]) -> bool:
        wanted = [item for item in ids if isinstance(item, str) and len(item) == 64][:200]
        if not wanted:
            return True
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps({"type": "hold", "ids": wanted}))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "ok":
                    return bool(message.get("accepted", True))
                if message.get("type") == "error":
                    return False
        return False

    def stats(self) -> dict:
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps({"type": "stats"}))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "stats":
                    return message
                if message.get("type") == "error":
                    raise SyncError(str(message.get("message", "relay error")))
        raise SyncError("relay did not return stats")

    def presence(self) -> bool:
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps({"type": "presence"}))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "ok":
                    return True
                if message.get("type") == "error":
                    return False
        return False

    def relays(self) -> list[str]:
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps({"type": "relays"}))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "relays":
                    values = message.get("relays")
                    if not isinstance(values, list):
                        return []
                    urls: list[str] = []
                    for item in values[:100]:
                        value = item.get("url") if isinstance(item, dict) else item
                        if isinstance(value, str) and value.startswith(("ws://", "wss://")):
                            urls.append(value)
                    return urls
                if message.get("type") == "error":
                    raise SyncError(str(message.get("message", "relay error")))
        return []


class Rebroadcaster(threading.Thread):
    """Background, deduplicated, rate-limited relay publisher."""

    def __init__(
        self,
        publish: Callable[[dict], tuple[bool, str]],
        rate_per_sec: float = 3.0,
        name: str = "forum-rebroadcaster",
    ) -> None:
        super().__init__(daemon=True, name=name)
        self.publish = publish
        self.rate = max(0.2, float(rate_per_sec))
        self.queue: queue.Queue[dict | None] = queue.Queue(maxsize=2000)
        self.published = 0
        self.failed = 0
        self.dropped = 0
        self._seen: set[str] = set()
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._busy = threading.Event()

    def enqueue(self, event: dict) -> bool:
        event_id = event.get("id")
        if not isinstance(event_id, str):
            return False
        with self._lock:
            if event_id in self._seen:
                return False
            self._seen.add(event_id)
            if len(self._seen) > 20000:
                self._seen = set(list(self._seen)[-10000:])
        try:
            self.queue.put_nowait(event)
            return True
        except queue.Full:
            self.dropped += 1
            return False

    def pending(self) -> int:
        return self.queue.qsize()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self.queue.put_nowait(None)
        except queue.Full:
            pass

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.queue.empty() and not self._busy.is_set():
                return True
            time.sleep(0.02)
        return False

    def run(self) -> None:
        interval = 1.0 / self.rate
        while not self._stop_event.is_set():
            try:
                event = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if event is None:
                break
            self._busy.set()
            try:
                ok, _ = self.publish(event)
                if ok:
                    self.published += 1
                else:
                    self.failed += 1
            except Exception:  # noqa: BLE001 - never kill the thread
                self.failed += 1
            finally:
                self._busy.clear()
                self.queue.task_done()
            time.sleep(interval)


class PresenceBeacon(threading.Thread):
    """Periodic heartbeat so a mostly-idle node still counts as active."""

    def __init__(self, sync: "SyncService", interval: float = PRESENCE_INTERVAL) -> None:
        super().__init__(daemon=True, name="forum-presence")
        self.sync = sync
        self.interval = max(5.0, float(interval))
        self._stop_event = threading.Event()
        self._wake = threading.Event()

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop_event.set()
        self._wake.set()

    def run(self) -> None:
        while not self._stop_event.is_set():
            if self.sync.node_id:
                self.sync._presence_once()  # noqa: SLF001 - internal helper
            self._wake.wait(self.interval)
            self._wake.clear()


class SyncService:
    def __init__(self, settings: Settings, node_id: str = "", enable_rebroadcast: bool = True) -> None:
        self.settings = settings
        self.node_id = node_id
        self.enable = enable_rebroadcast
        self.client = RelayClient(settings.relay_urls[0], node_id) if settings.relay_urls else None
        self.rebroadcaster: Rebroadcaster | None = None
        self.beacon: PresenceBeacon | None = None
        if enable_rebroadcast and self.client:
            self.rebroadcaster = Rebroadcaster(self.publish)
            self.rebroadcaster.start()
            self.beacon = PresenceBeacon(self)
            self.beacon.start()

    def _presence_once(self) -> bool:
        if not self.client or not self.node_id:
            return False
        try:
            client = RelayClient(self.client.url, self.node_id, timeout=2.5)
            return client.presence()
        except Exception:  # noqa: BLE001 - presence is best-effort
            return False

    def announce_presence(self) -> None:
        """Send a heartbeat soon (without blocking the caller)."""
        if self.beacon:
            self.beacon.wake()
        elif self.rebroadcaster:
            self._presence_once()

    def presence_now(self) -> bool:
        return self._presence_once()

    def discover_relays(self) -> list[str]:
        if not self.client:
            return []
        try:
            return RelayClient(self.client.url, self.node_id, timeout=3.0).relays()
        except Exception:  # noqa: BLE001 - discovery is best effort
            return []

    def network_status(self) -> dict:
        urls = self.settings.relay_urls[:5]
        if not urls:
            return {
                "active_relays": 0,
                "configured_relays": 0,
                "online_nodes": 0,
                "primary_relay": "",
                "relays": [],
                "window_seconds": PRESENCE_WINDOW,
                "checked_at": int(time.time()),
                "known_relays": list(self.settings.known_relays),
                "note": "未配置中继。",
            }

        def probe(url: str) -> dict:
            started = time.monotonic()
            try:
                data = RelayClient(url, self.node_id, timeout=2.5).stats()
                return {
                    "url": url,
                    "online": True,
                    "active_nodes": int(data.get("active_nodes", 0)),
                    "events": int(data.get("events", 0)),
                    "connected_clients": int(data.get("connected_clients", 0)),
                    "window_seconds": int(data.get("window_seconds", PRESENCE_WINDOW)),
                    "latency_ms": max(1, int((time.monotonic() - started) * 1000)),
                    "error": "",
                }
            except Exception as exc:  # noqa: BLE001
                return {
                    "url": url,
                    "online": False,
                    "active_nodes": 0,
                    "events": 0,
                    "connected_clients": 0,
                    "window_seconds": PRESENCE_WINDOW,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "error": str(exc)[:160],
                }

        with ThreadPoolExecutor(max_workers=min(5, len(urls))) as pool:
            relays = list(pool.map(probe, urls))
        online = [row for row in relays if row["online"]]
        primary = online[0] if online else None
        return {
            "active_relays": len(online),
            "configured_relays": len(urls),
            "online_nodes": primary["active_nodes"] if primary else 0,
            "primary_relay": primary["url"] if primary else "",
            "relays": relays,
            "window_seconds": primary["window_seconds"] if primary else PRESENCE_WINDOW,
            "checked_at": int(time.time()),
            "known_relays": list(self.settings.known_relays),
            "note": "在线节点为中继近期收到心跳的去重 node_id 数；可伪造，仅供参考。",
        }

    def update(self, settings: Settings, node_id: str | None = None) -> None:
        self.settings = settings
        if node_id is not None:
            self.node_id = node_id
        urls = settings.relay_urls
        self.client = RelayClient(urls[0], self.node_id) if urls else None
        if self.rebroadcaster and self.client:
            self.rebroadcaster.publish = self.publish
            self.rebroadcaster.rate = max(0.2, float(settings.rebroadcast_per_sec))

    def publish(self, event: dict) -> tuple[bool, str]:
        if not self.client:
            return False, "no relay configured"
        self.client.node_id = self.node_id
        return self.client.publish(event)

    def pull(self, limit: int = 20) -> tuple[list[dict], list[str]]:
        events: list[dict] = []
        errors: list[str] = []
        seen: set[str] = set()
        for url in self.settings.relay_urls[:3]:
            if len(events) >= limit:
                break
            try:
                client = RelayClient(url, self.node_id)
                for event in client.pull(limit - len(events)):
                    event_id = event.get("id")
                    if isinstance(event_id, str) and event_id not in seen:
                        seen.add(event_id)
                        events.append(event)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {exc}")
        return events[:limit], errors

    def holders(self, ids: Iterable[str]) -> dict[str, int]:
        if not self.client:
            return {}
        self.client.node_id = self.node_id
        return self.client.holders(ids)

    def hold(self, ids: Iterable[str]) -> bool:
        if not self.client:
            return False
        self.client.node_id = self.node_id
        try:
            return self.client.hold(ids)
        except Exception:  # noqa: BLE001
            return False

    def enqueue(self, event: dict) -> bool:
        return bool(self.rebroadcaster and self.rebroadcaster.enqueue(event))

    def stop(self) -> None:
        if self.rebroadcaster:
            self.rebroadcaster.stop()
        if self.beacon:
            self.beacon.stop()
