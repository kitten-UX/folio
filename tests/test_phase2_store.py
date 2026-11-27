from __future__ import annotations

import time

from nacl.signing import SigningKey

from core import KIND_POST
from core.events import build_delete, build_reply, create_event
from core.store import Store


def make_key() -> SigningKey:
    return SigningKey.generate()


def post(sk: SigningKey, text: str, offset: int = 0) -> dict:
    return create_event(sk, KIND_POST, text, created_at=int(time.time()) - 1000 + offset)


def test_cache_eviction_order_keeps_own_following_and_pins(tmp_path):
    owner, followed, other = make_key(), make_key(), make_key()
    store = Store(
        tmp_path / "forum.db",
        cache_max_events=4,
        cache_max_mb=10,
        following=[bytes(followed.verify_key).hex()],
    )
    store.add_event(post(other, "other-1", 1))
    store.add_event(post(other, "other-2", 2))
    store.add_event(post(followed, "followed", 3))
    store.add_event(post(owner, "own", 4), own=True)

    # Over the limit: the oldest non-followed author goes first.
    store.add_event(post(other, "other-3", 5))
    texts = {e["content"] for e in store.feed(50)}
    assert "other-1" not in texts
    assert {"other-2", "other-3", "followed", "own"} <= texts

    store.add_event(post(other, "other-4", 6))
    texts = {e["content"] for e in store.feed(50)}
    assert "other-2" not in texts
    assert "followed" in texts and "own" in texts

    # Pinned content never counts as cache and never gets evicted.
    pinned = store.feed(50)[0]
    assert store.pin(pinned["id"])
    for i in range(10):
        store.add_event(post(other, f"flood-{i}", 10 + i))

    remaining = {e["content"] for e in store.feed(100)}
    assert "own" in remaining
    assert "followed" in remaining
    assert pinned["content"] in remaining
    stats = store.stats()
    assert stats["cache_events"] <= 4
    assert stats["pinned_events"] == 1


def test_cache_limit_by_bytes(tmp_path):
    sk = make_key()
    store = Store(tmp_path / "forum.db", cache_max_events=100, cache_max_mb=1)
    store.cache_max_bytes = 1200
    for i in range(8):
        store.add_event(post(sk, f"{i}-" + "x" * 300, i))
    assert store.stats()["cache_bytes"] <= 1200
    assert store.stats()["cache_events"] < 8


def test_tombstone_removes_copy_and_blocks_reinsertion(tmp_path):
    alice, bob = make_key(), make_key()
    store = Store(tmp_path / "forum.db")
    original = post(alice, "delete me")
    assert store.add_event(original) == "added"

    forged = build_delete(bob, original["id"])
    assert store.add_event(forged) == "invalid_tombstone"
    assert store.has(original["id"])
    assert not store.is_tombstoned(original["id"])

    tombstone = build_delete(alice, original["id"])
    assert store.add_event(tombstone) == "added"
    assert not store.has(original["id"])
    assert store.is_tombstoned(original["id"])
    assert store.tombstone_info(original["id"])["verified"] == 1
    assert store.add_event(original) == "tombstoned"
    assert not store.has(original["id"])


def test_pending_tombstone_waits_for_the_target(tmp_path):
    alice = make_key()
    store = Store(tmp_path / "forum.db")
    original = post(alice, "not here yet")
    tombstone = build_delete(alice, original["id"])
    assert store.add_event(tombstone) == "added"
    assert not store.is_tombstoned(original["id"])  # cannot be verified yet
    assert store.stats()["pending_tombstones"] == 1

    assert store.add_event(original) == "tombstoned"
    assert not store.has(original["id"])
    assert store.is_tombstoned(original["id"])
    assert store.stats()["pending_tombstones"] == 0


def test_pending_tombstone_from_another_key_is_discarded(tmp_path):
    alice, mallory = make_key(), make_key()
    store = Store(tmp_path / "forum.db")
    original = post(alice, "survives censorship")
    store.add_event(build_delete(mallory, original["id"]))
    assert store.add_event(original) == "added"
    assert store.has(original["id"])


def test_reply_survives_but_parent_is_marked_deleted(tmp_path):
    alice, bob = make_key(), make_key()
    store = Store(tmp_path / "forum.db")
    parent = post(alice, "parent")
    reply = build_reply(bob, parent, "child")
    store.add_event(parent)
    store.add_event(reply)

    store.add_event(build_delete(alice, parent["id"]))
    assert store.has(reply["id"])
    assert not store.has(parent["id"])
    assert store.is_tombstoned(parent["id"])
    assert reply["tags"][0][0] == "parent"
    assert '"id":"' + parent["id"] in reply["tags"][0][1]


def test_refresh_clears_cache_but_not_pins_or_own_posts(tmp_path):
    alice, bob = make_key(), make_key()
    store = Store(tmp_path / "forum.db")
    own = post(alice, "my post")
    other = post(bob, "someone else")
    store.add_event(own, own=True)
    store.add_event(other)
    store.pin(other["id"])
    store.add_event(post(bob, "third", 5))

    removed = store.refresh_cache()
    assert removed >= 1
    assert store.has(own["id"])
    assert store.has(other["id"])
    assert store.stats()["pinned_events"] == 1
