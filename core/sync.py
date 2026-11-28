"""WebSocket client, rebroadcaster, node-to-node exchange and sync helpers.

Relay philosophy: the relay is a connection broker, not a database.  Nodes
publish events live through it, discover each other via ``peers``/``holders``,
and exchange normal content directly node-to-node.  Only protected events are
retained by the relay and those are pulled first.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Iterable
from urllib.parse import urlparse

from websockets.sync.client import connect
from websockets.sync.server import serve as sync_serve

from .config import Settings
from .errors import ForumError

MAX_MESSAGE_BYTES = 300_000
DEFAULT_TIMEOUT = 5.0
PRESENCE_INTERVAL = 30.0
PRESENCE_WINDOW = 90
ALL_KINDS = (1, 2, 5, 6, 7, 8, 9)


class SyncError(ForumError):
    pass


def _validate_relay_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise SyncError(f"invalid relay URL: {url}")
    # ws:// is plaintext.  local testing and the project's own relay use it;
    # production deployments should put a TLS reverse proxy in front (wss://).
    return url


def _validate_node_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise SyncError(f"invalid node URL: {url}")
    return url


class RelayClient:
    def __init__(
        self,
        url: str,
        node_id: str = "",
        timeout: float = DEFAULT_TIMEOUT,
        device_id: str = "",
    ) -> None:
        self.url = _validate_relay_url(url)
        self.node_id = node_id
        self.device_id = device_id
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
            payload = {"type": "hello", "node_id": self.node_id}
            if self.device_id:
                payload["device_id"] = self.device_id
            ws.send(json.dumps(payload, ensure_ascii=False))

    def _roundtrip(self, request: dict, expect: str, timeout: float | None = None) -> dict:
        limit = timeout or self.timeout
        with self._connect() as ws:
            self._hello(ws)
            ws.send(json.dumps(request, ensure_ascii=False))
            for _ in range(10):
                message = json.loads(ws.recv(timeout=limit))
                if message.get("type") == expect:
                    return message
                if message.get("type") == "error":
                    raise SyncError(str(message.get("message", "relay error")))
        raise SyncError(f"relay did not answer {request.get('type')}")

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

    def protect(self, event: dict, key: str = "") -> tuple[bool, str]:
        """Submit an event for protected storage on the relay."""
        try:
            reply = self._roundtrip(
                {"type": "protect", "event": event, "key": key}, "protect_result"
            )
            return bool(reply.get("ok")), str(reply.get("error", ""))
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)

    def pull(self, limit: int = 20) -> list[dict]:
        """Protected events stored by the relay (priority exchange)."""
        request = {"type": "pull", "sub_id": "pull", "limit": int(limit)}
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

    def peers(self, timeout: float | None = None) -> list[dict]:
        """Online nodes known to the relay (peer introduction)."""
        try:
            reply = self._roundtrip({"type": "peers"}, "peers", timeout=timeout)
            peers = reply.get("peers")
            return peers if isinstance(peers, list) else []
        except Exception:  # noqa: BLE001 - discovery is best effort
            return []

    def advertise(self, addresses: Iterable[str]) -> bool:
        try:
            reply = self._roundtrip(
                {"type": "advertise", "addresses": list(addresses)[:10]}, "ok"
            )
            return bool(reply.get("accepted", True))
        except Exception:  # noqa: BLE001
            return False

    def subscribe(
        self,
        filt: dict,
        on_event: Callable[[dict], None],
        on_error: Callable[[str], None] | None = None,
    ) -> "Subscription":
        return Subscription(
            self.url, self.node_id, filt, on_event, on_error, device_id=self.device_id
        )

    def holders(self, ids: Iterable[str]) -> dict[str, int]:
        wanted = [item for item in ids if isinstance(item, str) and len(item) == 64][:200]
        if not wanted:
            return {}
        try:
            reply = self._roundtrip({"type": "holders", "ids": wanted}, "holders")
            counts = reply.get("counts")
            return {k: int(v) for k, v in counts.items() if k in wanted} if isinstance(counts, dict) else {}
        except Exception as exc:  # noqa: BLE001
            raise SyncError(str(exc)) from exc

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
        reply = self._roundtrip({"type": "stats"}, "stats")
        reply.pop("type", None)
        return reply

    def presence(self) -> bool:
        try:
            reply = self._roundtrip({"type": "presence"}, "ok")
            return bool(reply.get("accepted", True))
        except Exception:  # noqa: BLE001
            return False

    def relays(self) -> list[str]:
        reply = self._roundtrip({"type": "relays"}, "relays")
        values = reply.get("relays")
        if not isinstance(values, list):
            return []
        urls: list[str] = []
        for item in values[:100]:
            value = item.get("url") if isinstance(item, dict) else item
            if isinstance(value, str) and value.startswith(("ws://", "wss://")):
                urls.append(value)
        return urls


class Subscription(threading.Thread):
    """Long-lived relay subscription delivering live events to a callback."""

    def __init__(
        self,
        url: str,
        node_id: str,
        filt: dict,
        on_event: Callable[[dict], None],
        on_error: Callable[[str], None] | None = None,
        device_id: str = "",
    ) -> None:
        super().__init__(daemon=True, name="forum-subscription")
        self.url = url
        self.node_id = node_id
        self.device_id = device_id
        self.filt = filt
        self.on_event = on_event
        self.on_error = on_error
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        backoff = 2.0
        while not self._stop_event.is_set():
            try:
                with connect(
                    self.url,
                    open_timeout=5,
                    close_timeout=1,
                    max_size=MAX_MESSAGE_BYTES,
                    ping_interval=20,
                ) as ws:
                    if self.node_id:
                        payload = {"type": "hello", "node_id": self.node_id}
                        if self.device_id:
                            payload["device_id"] = self.device_id
                        ws.send(json.dumps(payload, ensure_ascii=False))
                    ws.send(
                        json.dumps(
                            {"type": "req", "sub_id": "live", "filter": self.filt, "limit": 50},
                            ensure_ascii=False,
                        )
                    )
                    backoff = 2.0
                    while not self._stop_event.is_set():
                        try:
                            raw = ws.recv(timeout=2.0)
                        except TimeoutError:
                            continue
                        message = json.loads(raw)
                        mtype = message.get("type")
                        if mtype == "event" and isinstance(message.get("event"), dict):
                            try:
                                self.on_event(message["event"])
                            except Exception:  # noqa: BLE001 - never kill the loop
                                pass
                        elif mtype == "error" and self.on_error:
                            self.on_error(str(message.get("message", "")))
            except Exception as exc:  # noqa: BLE001 - reconnect with backoff
                if self.on_error and not self._stop_event.is_set():
                    try:
                        self.on_error(str(exc))
                    except Exception:  # noqa: BLE001
                        pass
            if self._stop_event.is_set():
                break
            time.sleep(min(backoff, 30.0))
            backoff *= 1.5


class NodeExchange:
    """Client side of the direct node-to-node exchange protocol."""

    def __init__(self, url: str, timeout: float = 5.0) -> None:
        self.url = _validate_node_url(url)
        self.timeout = timeout

    def request(self, limit: int = 50, kinds: Iterable[int] | None = None, since: int | None = None) -> list[dict]:
        request: dict = {"type": "node_req", "limit": max(1, min(200, int(limit)))}
        if kinds:
            request["kinds"] = [k for k in kinds]
        if since is not None:
            request["since"] = int(since)
        events: list[dict] = []
        with connect(
            self.url,
            open_timeout=self.timeout,
            close_timeout=1,
            max_size=MAX_MESSAGE_BYTES,
        ) as ws:
            ws.send(json.dumps(request))
            for _ in range(5):
                message = json.loads(ws.recv(timeout=self.timeout))
                if message.get("type") == "node_events":
                    events = message.get("events") or []
                    break
                if message.get("type") == "error":
                    raise SyncError(str(message.get("message", "node error")))
        return [e for e in events if isinstance(e, dict)]


class NodeListener(threading.Thread):
    """Optional direct-exchange endpoint so peers can fetch from this node.

    Protocol: ``node_req`` (limit/kinds/since) -> ``node_events``;
    ``node_event`` (event) -> ``node_ok``.  This is how normal content
    crosses nodes without a relay storing it.
    """

    def __init__(
        self,
        host: str,
        port: int,
        ingest: Callable[[dict], dict],
        query: Callable[[int, tuple[int, ...], object], list[dict]],
    ) -> None:
        super().__init__(daemon=True, name="forum-listener")
        self.host = host
        self.port = int(port)
        self.ingest = ingest
        self._query = query
        self._loop = None
        self._server = None
        self._ready = threading.Event()

    def start(self) -> None:
        from websockets.asyncio.server import serve as ws_serve

        async def _serve() -> None:
            self._server = await ws_serve(
                self._handler, self.host, self.port, max_size=MAX_MESSAGE_BYTES
            )
            sockets = self._server.sockets
            if sockets:
                self.port = sockets[0].getsockname()[1]
            self._ready.set()
            await asyncio.Future()

        self._loop = asyncio.new_event_loop()
        thread = threading.Thread(target=self._run_loop, args=(_serve,), daemon=True, name="forum-listener-loop")
        thread.start()

    def _run_loop(self, coro_fn) -> None:
        import asyncio

        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(coro_fn())
        except Exception:  # noqa: BLE001
            pass

    def wait_ready(self, timeout: float = 5.0) -> bool:
        return self._ready.wait(timeout)

    def stop(self) -> None:
        import asyncio

        if self._loop is None:
            return

        def _close() -> None:
            if self._server is not None:
                self._server.close()
            self._loop.call_later(0.1, self._loop.stop)

        self._loop.call_soon_threadsafe(_close)

    async def _handler(self, ws) -> None:
        try:
            async for raw in ws:
                if not isinstance(raw, str) or len(raw) > MAX_MESSAGE_BYTES:
                    break
                try:
                    message = json.loads(raw)
                except ValueError:
                    await ws.send(json.dumps({"type": "error", "message": "invalid json"}))
                    continue
                if not isinstance(message, dict):
                    continue
                mtype = message.get("type")
                if mtype == "node_req":
                    limit = max(1, min(200, int(message.get("limit", 50) or 50)))
                    kinds = tuple(
                        k for k in (message.get("kinds") or []) if isinstance(k, int)
                    ) or ALL_KINDS
                    since = message.get("since")
                    events = self._fetch(limit, kinds, since)
                    await ws.send(
                        json.dumps({"type": "node_events", "events": events}, ensure_ascii=False)
                    )
                elif mtype == "node_event":
                    event = message.get("event")
                    result = {"status": "rejected"}
                    if isinstance(event, dict):
                        try:
                            result = self.ingest(event)
                        except Exception as exc:  # noqa: BLE001
                            result = {"status": "error", "detail": str(exc)}
                    await ws.send(
                        json.dumps(
                            {"type": "node_ok", "status": result.get("status", "error")},
                            ensure_ascii=False,
                        )
                    )
                elif mtype == "ping":
                    await ws.send(json.dumps({"type": "pong"}))
        except Exception:  # noqa: BLE001 - connection level failures are fine
            pass

    def _fetch(self, limit: int, kinds: tuple[int, ...], since: object) -> list[dict]:
        try:
            return self._query(limit, kinds, since)
        except Exception:  # noqa: BLE001 - never kill a connection on query errors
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
    """Relay + peer exchange facade owned by one ForumNode."""

    def __init__(
        self,
        settings: Settings,
        node_id: str = "",
        enable_rebroadcast: bool = True,
        ingest: Callable[[dict], dict] | None = None,
        query: Callable[[int, tuple[int, ...], object], list[dict]] | None = None,
        device_id: str = "",
    ) -> None:
        self.settings = settings
        self.node_id = node_id
        self.device_id = device_id
        self.enable = enable_rebroadcast
        self.ingest = ingest
        self.query = query
        self.client = (
            RelayClient(settings.relay_urls[0], node_id, device_id=device_id)
            if settings.relay_urls
            else None
        )
        self.rebroadcaster: Rebroadcaster | None = None
        self.beacon: PresenceBeacon | None = None
        self.listener: NodeListener | None = None
        self.subscription: Subscription | None = None
        self.last_errors: list[str] = []
        if enable_rebroadcast and self.client:
            self.rebroadcaster = Rebroadcaster(self.publish)
            self.rebroadcaster.start()
            self.beacon = PresenceBeacon(self)
            self.beacon.start()
        self.start_listener()
        self.start_subscription()

    # ------------------------------------------------------------ infrastructure
    def start_listener(self) -> None:
        if self.listener is not None or not self.settings.listen_port:
            return
        if self.ingest is None or self.query is None:
            return
        listener = NodeListener(
            self.settings.listen_host or "0.0.0.0",
            self.settings.listen_port,
            self.ingest,
            self.query,
        )
        listener.start()
        if listener.wait_ready(5):
            self.listener = listener

    def start_subscription(self) -> None:
        if self.subscription is not None or not self.enable or not self.client:
            return
        if self.ingest is None:
            return
        self.subscription = self.client.subscribe(
            {"kinds": list(ALL_KINDS)},
            on_event=self._on_live_event,
            on_error=lambda _msg: None,
        )
        self.subscription.start()

    def _on_live_event(self, event: dict) -> None:
        if self.ingest is not None:
            try:
                self.ingest(event)
            except Exception:  # noqa: BLE001
                pass

    def advertise_addresses(self) -> list[str]:
        if self.listener is None:
            return []
        host = self.settings.listen_host or ""
        if host in ("0.0.0.0", "", "::"):
            addresses = [f"ws://127.0.0.1:{self.listener.port}"]
        else:
            addresses = [f"ws://{host}:{self.listener.port}"]
        return addresses

    def announce_address(self) -> bool:
        addresses = self.advertise_addresses()
        if not self.client or not self.node_id or not addresses:
            return False
        return self.client.advertise(addresses)

    # -------------------------------------------------------------- presence
    def _presence_once(self) -> bool:
        if not self.client or not self.node_id:
            return False
        try:
            client = RelayClient(
                self.client.url, self.node_id, timeout=2.5, device_id=self.device_id
            )
            ok = client.presence()
            addresses = self.advertise_addresses()
            if ok and addresses:
                client.advertise(addresses)
            return ok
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
            return RelayClient(
                self.client.url, self.node_id, timeout=3.0, device_id=self.device_id
            ).relays()
        except Exception:  # noqa: BLE001 - discovery is best effort
            return []

    # ------------------------------------------------------------------ pull
    def _peer_urls(self) -> list[str]:
        if not self.client:
            return []
        urls: list[str] = []
        try:
            for peer in RelayClient(
                self.client.url, self.node_id, timeout=3.0, device_id=self.device_id
            ).peers():
                for address in peer.get("addresses", [])[:3]:
                    if isinstance(address, str) and address.startswith(("ws://", "wss://")):
                        if address not in urls:
                            urls.append(address)
        except Exception:  # noqa: BLE001
            pass
        return urls[:8]

    def exchange_with_peers(self, limit: int = 50) -> list[dict]:
        """Fetch recent events directly from other online nodes."""
        events: list[dict] = []
        errors: list[str] = []
        for url in self._peer_urls():
            try:
                events.extend(NodeExchange(url, timeout=4.0).request(limit=limit, kinds=ALL_KINDS))
            except Exception as exc:  # noqa: BLE001 - peers may be offline
                errors.append(f"{url}: {exc}")
        self.last_errors = errors
        return events

    def pull(self, limit: int = 20) -> tuple[list[dict], list[str]]:
        events: list[dict] = []
        errors: list[str] = []
        seen: set[str] = set()

        def take(candidates: list[dict]) -> None:
            for event in candidates:
                event_id = event.get("id")
                if isinstance(event_id, str) and event_id not in seen:
                    seen.add(event_id)
                    events.append(event)

        # 1) protected data stored by relays (priority per protocol)
        for url in self.settings.relay_urls[:3]:
            if len(events) >= limit:
                break
            try:
                take(
                    RelayClient(
                        url, self.node_id, device_id=self.device_id
                    ).pull(limit - len(events))
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{url}: {exc}")
        # 2) direct exchange with other online nodes
        if len(events) < limit:
            take(self.exchange_with_peers(limit - len(events)))
        return events[:limit], errors

    # ---------------------------------------------------------------- status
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
                data = RelayClient(
                    url, self.node_id, timeout=2.5, device_id=self.device_id
                ).stats()
                return {
                    "url": url,
                    "online": True,
                    "active_nodes": int(data.get("active_nodes", 0)),
                    "protected_events": int(data.get("protected_events", 0)),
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
                    "protected_events": 0,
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
            "listening": self.listener.port if self.listener else 0,
            "note": "在线节点为中继近期收到心跳的去重 node_id 数；可伪造，仅供参考。",
        }

    def update(self, settings: Settings, node_id: str | None = None, device_id: str | None = None) -> None:
        self.settings = settings
        if node_id is not None:
            self.node_id = node_id
        if device_id is not None:
            self.device_id = device_id
        urls = settings.relay_urls
        self.client = (
            RelayClient(urls[0], self.node_id, device_id=self.device_id) if urls else None
        )
        if self.rebroadcaster and self.client:
            self.rebroadcaster.publish = self.publish
            self.rebroadcaster.rate = max(0.2, float(settings.rebroadcast_per_sec))
        self.start_listener()
        if self.client and self.node_id:
            self.announce_address()

    def publish(self, event: dict) -> tuple[bool, str]:
        if not self.client:
            return False, "no relay configured"
        self.client.node_id = self.node_id
        self.client.device_id = self.device_id
        return self.client.publish(event)

    def protect(self, event: dict, key: str = "") -> tuple[bool, str]:
        if not self.client:
            return False, "no relay configured"
        self.client.node_id = self.node_id
        self.client.device_id = self.device_id
        return self.client.protect(event, key)

    def holders(self, ids: Iterable[str]) -> dict[str, int]:
        if not self.client:
            return {}
        self.client.node_id = self.node_id
        self.client.device_id = self.device_id
        return self.client.holders(ids)

    def hold(self, ids: Iterable[str]) -> bool:
        if not self.client:
            return False
        self.client.node_id = self.node_id
        self.client.device_id = self.device_id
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
        if self.subscription:
            self.subscription.stop()
        if self.listener:
            self.listener.stop()
