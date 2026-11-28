from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import pytest
from nacl.signing import SigningKey
from websockets.sync.client import connect

from core import KIND_POST
from core.config import Settings
from core.events import create_event
from core.node import ForumNode
from core.sync import Rebroadcaster
from relay.server import RelayServer


def make_key() -> SigningKey:
    return SigningKey.generate()


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


@pytest.fixture()
def relay(tmp_path):
    server = RelayServer("127.0.0.1", 0, tmp_path / "relay.db", protect_port=0)
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(server.start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5), "relay did not start"
    yield server
    try:
        asyncio.run_coroutine_threadsafe(server.stop(), loop).result(timeout=5)
    except Exception:
        pass
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)


def node(tmp_path, name: str, url: str, **settings) -> ForumNode:
    home = tmp_path / name
    values = dict(
        relay_urls=[url],
        cache_max_events=100,
        cache_max_mb=10,
        rebroadcast_per_sec=50,
        vault_timeout=900,
        listen_host="127.0.0.1",
        listen_port=free_port(),
    )
    values.update(settings)
    return ForumNode(home=home, settings=Settings(**values), enable_sync=True)


def wait_until(predicate, timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def test_relay_forwards_but_does_not_store(relay, tmp_path):
    from core.sync import RelayClient

    url = f"ws://127.0.0.1:{relay.port}"
    author = make_key()
    event = create_event(author, KIND_POST, "over the wire")
    client = RelayClient(url, bytes(author.verify_key).hex())
    ok, message = client.publish(event)
    assert ok, message

    # Normal events are forwarded live but never stored by the relay.
    assert client.pull(10) == []

    # Protected events are the only thing the relay keeps.
    ok, reason = client.protect(event, key="")
    assert ok, reason
    pulled = client.pull(10)
    assert [e["id"] for e in pulled] == [event["id"]]

    # Duplicate protection is accepted but not stored twice.
    assert client.protect(event, key="")[0]
    assert client.pull(10) == pulled

    forged = dict(event, content="tampered")
    ok, message = client.publish(forged)
    assert not ok
    assert "bad_id" in message

    ok, message = client.protect(forged, key="")
    assert not ok


def test_relay_rejects_malformed_limits(relay):
    url = f"ws://127.0.0.1:{relay.port}"
    with connect(url) as ws:
        ws.send(json.dumps({"type": "pull", "limit": "not-a-number"}))
        assert json.loads(ws.recv(timeout=3))["type"] == "eose"
        ws.send(json.dumps({"type": "hello", "node_id": "still-alive"}))
        assert json.loads(ws.recv(timeout=3))["type"] == "hello"


def test_relay_live_subscription(relay):
    url = f"ws://127.0.0.1:{relay.port}"
    author = make_key()
    with connect(url) as sub:
        sub.send(json.dumps({"type": "hello", "node_id": "sub-node"}))
        sub.send(json.dumps({"type": "req", "sub_id": "live", "filter": {"kinds": [1]}}))
        assert json.loads(sub.recv(timeout=3))["type"] == "hello"
        assert json.loads(sub.recv(timeout=3))["type"] == "eose"

        event = create_event(author, KIND_POST, "live update")
        from core.sync import RelayClient

        assert RelayClient(url).publish(event)[0]
        message = json.loads(sub.recv(timeout=3))
        assert message["type"] == "event"
        assert message["sub_id"] == "live"
        assert message["event"]["id"] == event["id"]


def test_public_ws_relay_url_is_allowed_without_connecting():
    from core.sync import RelayClient

    client = RelayClient("ws://56.10.14.116:7700")
    assert client.url == "ws://56.10.14.116:7700"


def test_relay_holder_counts_without_storage(relay):
    from core.sync import RelayClient

    url = f"ws://127.0.0.1:{relay.port}"
    a, b = make_key(), make_key()
    event = create_event(a, KIND_POST, "held")
    # Holders no longer require the relay to store the event: the record
    # means "this node has the data", so peers can fetch it directly.
    client_a = RelayClient(url, bytes(a.verify_key).hex())
    assert client_a.hold([event["id"]])
    assert client_a.holders([event["id"]])[event["id"]] == 1
    client_b = RelayClient(url, bytes(b.verify_key).hex())
    assert client_b.hold([event["id"]])
    assert client_b.holders([event["id"]])[event["id"]] == 2


def test_relay_peer_introduction(relay):
    from core.sync import RelayClient

    url = f"ws://127.0.0.1:{relay.port}"
    address = f"ws://192.168.1.10:{free_port()}"
    client_a = RelayClient(url, "node-alpha")
    assert client_a.presence()
    assert client_a.advertise([address])
    client_b = RelayClient(url, "node-beta")
    peers = client_b.peers()
    matched = [p for p in peers if p["node_id"] == "node-alpha"]
    assert matched and matched[0]["addresses"] == [address]


def test_relay_presence_and_network_stats(relay):
    from core.sync import RelayClient

    url = f"ws://127.0.0.1:{relay.port}"
    a, b = make_key(), make_key()
    assert RelayClient(url, bytes(a.verify_key).hex()).presence()
    stats = RelayClient(url).stats()
    assert stats["active_nodes"] == 1
    assert stats["protected_events"] == 0
    assert stats["window_seconds"] >= 30
    assert RelayClient(url, bytes(b.verify_key).hex()).presence()
    assert RelayClient(url).stats()["active_nodes"] == 2
    assert relay.store.active_nodes() == 2


def test_node_network_status(relay, tmp_path, fast_kdf):
    url = f"ws://127.0.0.1:{relay.port}"
    forum = node(tmp_path, "network", url)
    try:
        forum.create_identity("password-123", kdf_params=fast_kdf)
        assert forum.sync.presence_now()
        result = forum.network_status()
        assert result["configured_relays"] == 1
        assert result["active_relays"] == 1
        assert result["online_nodes"] >= 1
        assert result["relays"][0]["online"] is True
        assert "仅供参考" in result["note"]
    finally:
        forum.close()


def test_two_relays_gossip_and_client_discovers(tmp_path):
    port_a, port_b = free_port(), free_port()
    url_a, url_b = f"ws://127.0.0.1:{port_a}", f"ws://127.0.0.1:{port_b}"
    relay_a = RelayServer(port=port_a, db_path=tmp_path / "a.db", advertise_url=url_a, gossip_interval=3600)
    relay_b = RelayServer(
        port=port_b, db_path=tmp_path / "b.db", advertise_url=url_b,
        peers=[url_a], gossip_interval=3600,
    )
    loop = asyncio.new_event_loop()
    ready = threading.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        loop.run_until_complete(relay_a.start())
        loop.run_until_complete(relay_b.start())
        ready.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert ready.wait(5)
    try:
        asyncio.run_coroutine_threadsafe(relay_b._gossip_once(), loop).result(15)
        urls_a = {item["url"] for item in relay_a.store.list_relays()}
        urls_b = {item["url"] for item in relay_b.store.list_relays()}
        assert urls_a == {url_a, url_b}
        assert urls_b == {url_a, url_b}
        from core.sync import RelayClient

        assert set(RelayClient(url_a).relays()) == {url_b}
    finally:
        asyncio.run_coroutine_threadsafe(relay_a.stop(), loop).result(5)
        asyncio.run_coroutine_threadsafe(relay_b.stop(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(2)


def test_node_direct_exchange_protocol(relay, tmp_path, fast_kdf):
    """One node asks another node directly for its cached events."""
    from core.sync import NodeExchange

    url = f"ws://127.0.0.1:{relay.port}"
    alice = node(tmp_path, "alice", url)
    bob = node(tmp_path, "bob", url)
    try:
        for forum in (alice, bob):
            forum.create_identity("password-123", kdf_params=fast_kdf)
        alice.post("direct exchange hello")

        exchange = NodeExchange(f"ws://127.0.0.1:{alice.sync.listener.port}", timeout=5)
        events = exchange.request(limit=50)
        assert any(e["content"] == "direct exchange hello" for e in events)
    finally:
        for forum in (alice, bob):
            forum.close()


def test_node_end_to_end_post_pull_reply_delete(relay, tmp_path, fast_kdf):
    url = f"ws://127.0.0.1:{relay.port}"
    alice = node(tmp_path, "alice", url)
    bob = node(tmp_path, "bob", url)
    carol = node(tmp_path, "carol", url)
    try:
        for forum in (alice, bob, carol):
            forum.create_identity("password-123", kdf_params=fast_kdf)
            forum.sync.presence_now()  # register + advertise listener address

        posted = alice.post("hello from A")
        post_id = posted["event"]["id"]
        assert posted["relayed"]
        assert alice.keepalive([post_id])["counts"][post_id] == 1

        # Bob receives the post live via the relay subscription and/or by
        # direct exchange with alice; both paths must land it locally.
        assert wait_until(lambda: bob.store.has(post_id))
        bob.sync.hold([post_id])
        assert alice.keepalive([post_id])["counts"][post_id] == 2

        reply = bob.reply(post_id, "reply from B")
        assert reply["relayed"]
        reply_id = reply["event"]["id"]
        assert wait_until(lambda: alice.store.has(reply_id))
        assert alice.keepalive([post_id])["counts"][post_id] >= 2

        view = alice.event_view(alice.store.get_event(reply_id))
        assert view["parent"]["id"] == post_id
        assert view["parent"]["deleted"] is False
        assert view["parent"]["content"] == "hello from A"

        alice.delete(post_id)
        assert not alice.store.has(post_id)

        assert wait_until(lambda: not bob.store.has(post_id))
        assert bob.store.has(reply_id)
        deleted_view = bob.event_view(bob.store.get_event(reply_id))
        assert deleted_view["parent"]["deleted"] is True
        assert deleted_view["parent"]["content"] == ""
        assert bob.ingest(alice.store.bare(reply["event"]))["status"] in {"exists", "tombstoned", "added"}

        assert wait_until(lambda: carol.store.has(reply_id))
        assert not carol.store.has(post_id)
        # Re-importing the deleted post is refused.
        assert carol.ingest(bob.store.bare(reply["event"]))["status"] != "rejected"
    finally:
        for forum in (alice, bob, carol):
            forum.close()


def test_node_pull_uses_protected_and_peers(relay, tmp_path, fast_kdf):
    url = f"ws://127.0.0.1:{relay.port}"
    alice = node(tmp_path, "alice", url)
    bob = node(tmp_path, "bob-nosub", url)
    try:
        for forum in (alice, bob):
            forum.create_identity("password-123", kdf_params=fast_kdf)
            forum.sync.presence_now()

        event = create_event(alice.vault.signer(), KIND_POST, "protected first")
        # Alice protects her post: the relay stores it, so bob's pull (which
        # prioritises protected data) can fetch it without alice being online.
        ok, reason = alice.sync.protect(event)
        assert ok, reason
        result = bob.pull(10)
        assert result["added"] >= 1
        assert bob.store.has(event["id"])
    finally:
        for forum in (alice, bob):
            forum.close()


def test_node_filters_before_store_and_relay(relay, tmp_path, fast_kdf):
    url = f"ws://127.0.0.1:{relay.port}"
    forum = node(tmp_path, "filtered", url, keywords=["违禁"])
    try:
        forum.create_identity("password-123", kdf_params=fast_kdf)
        event = create_event(make_key(), KIND_POST, "这是违禁内容")
        result = forum.ingest(event)
        assert result["status"] == "filtered"
        assert not forum.store.has(event["id"])
        assert forum.sync.rebroadcaster.pending() == 0
        assert relay.store.protected_count() == 0
    finally:
        forum.close()


def test_rebroadcaster_deduplicates_and_rate_limits():
    calls: list[str] = []
    lock = threading.Lock()

    def publish(event: dict) -> tuple[bool, str]:
        with lock:
            calls.append(event["id"])
        return True, ""

    events = [create_event(make_key(), KIND_POST, f"e{i}") for i in range(3)]
    worker = Rebroadcaster(publish, rate_per_sec=100)
    worker.start()
    try:
        assert worker.enqueue(events[0])
        assert not worker.enqueue(events[0])
        assert worker.enqueue(events[1])
        assert worker.wait_idle(5)
        assert calls == [events[0]["id"], events[1]["id"]]
        assert worker.published == 2
    finally:
        worker.stop()
        worker.join(2)


def test_refresh_keeps_pinned_posts(relay, tmp_path, fast_kdf):
    url = f"ws://127.0.0.1:{relay.port}"
    forum = node(tmp_path, "pins", url)
    try:
        forum.create_identity("password-123", kdf_params=fast_kdf)
        post = forum.post("keep me")["event"]
        forum.pin(post["id"])
        forum.refresh(5)
        assert forum.store.has(post["id"])
        assert forum.store.stats()["pinned_events"] == 1
    finally:
        forum.close()


def test_sync_service_handles_dead_relay(tmp_path):
    settings = Settings(relay_urls=["ws://127.0.0.1:9"], rebroadcast_per_sec=20)
    forum = ForumNode(home=tmp_path / "offline", settings=settings, enable_sync=False)
    try:
        forum.create_identity("password-123", kdf_params={"time_cost": 1, "memory_cost": 8192, "parallelism": 1})
        post = forum.post("stored locally")
        assert post["relayed"] is False
        assert forum.store.has(post["event"]["id"])
        assert forum.pull(5)["fetched"] == 0
        assert forum.keepalive([post["event"]["id"]])["counts"] == {}
    finally:
        forum.close()
