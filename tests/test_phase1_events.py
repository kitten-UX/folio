from __future__ import annotations

import json
import time

import pytest
from nacl.signing import SigningKey

from core import KIND_DELETE, KIND_POST, KIND_PROFILE, KIND_REPLY, KIND_REPORT
from core.errors import ValidationError
from core.events import (
    ancestor_ids,
    build_delete,
    build_profile,
    build_reply,
    build_report,
    can_delete,
    compute_id,
    create_event,
    embedded_parent,
    event_json,
    event_size,
    parent_id,
    reply_ancestor_ids,
    verify_event,
)


def key() -> SigningKey:
    return SigningKey.generate()


def test_signed_event_roundtrip_and_id_formula():
    sk = key()
    event = create_event(sk, KIND_POST, "hello 世界", [["t", "test"]])
    assert event["id"] == compute_id(
        event["pubkey"], event["created_at"], event["kind"], event["tags"], event["content"]
    )
    assert verify_event(event) == event
    assert embedded_parent(event) is None
    assert event_size(event) == len(event_json(event).encode())


def test_tampering_is_rejected():
    sk = key()
    event = create_event(sk, KIND_POST, "original")
    tampered = dict(event, content="forged")
    with pytest.raises(ValidationError) as exc:
        verify_event(tampered)
    assert exc.value.code == "bad_id"

    bad_sig = dict(event, sig="0" * 128)
    with pytest.raises(ValidationError) as exc:
        verify_event(bad_sig)
    assert exc.value.code == "bad_sig"

    forged = dict(event)
    forged["pubkey"] = bytes(key().verify_key).hex()
    with pytest.raises(ValidationError):
        verify_event(forged)

    extra = dict(event, extra="field")
    with pytest.raises(ValidationError) as exc:
        verify_event(extra)
    assert exc.value.code == "bad_shape"


def test_invalid_kinds_sizes_and_timestamps():
    sk = key()
    with pytest.raises(ValidationError) as exc:
        create_event(sk, 3, "unknown kind")
    assert exc.value.code == "bad_kind"

    with pytest.raises(ValidationError) as exc:
        create_event(sk, KIND_POST, "x" * 5001)
    assert exc.value.code == "too_large"

    with pytest.raises(ValidationError) as exc:
        create_event(sk, KIND_POST, "future", created_at=int(time.time()) + 3600)
    assert exc.value.code == "bad_created_at"

    with pytest.raises(ValidationError):
        create_event(sk, KIND_POST, "bad tags", [["x" * 1000] * 40])

    event = create_event(sk, KIND_POST, "ok")
    with pytest.raises(ValidationError):
        verify_event(dict(event, id=event["id"].upper()))


def test_reply_embeds_full_parent_and_records_only_older_ancestors():
    alice, bob = key(), key()
    post = create_event(alice, KIND_POST, "root")
    reply = build_reply(bob, post, "first reply")
    assert reply["kind"] == KIND_REPLY
    assert parent_id(reply) == post["id"]
    embedded = embedded_parent(reply)
    assert embedded == post
    assert ancestor_ids(reply) == []
    assert verify_event(reply)["id"] == reply["id"]

    reply2 = build_reply(alice, reply, "nested reply")
    assert parent_id(reply2) == reply["id"]
    assert ancestor_ids(reply2) == [post["id"]]
    assert reply_ancestor_ids(reply) == [post["id"]]
    assert verify_event(reply2)["id"] == reply2["id"]


def test_forged_embedded_parent_is_rejected():
    alice, bob = key(), key()
    post = create_event(alice, KIND_POST, "root")
    forged = dict(post, content="tampered parent")
    tags = [["parent", event_json(forged)]]
    with pytest.raises(ValidationError) as exc:
        create_event(bob, KIND_REPLY, "reply to forgery", tags)
    assert exc.value.code in {"bad_id", "bad_parent"}

    # A reply must embed exactly one parent.
    with pytest.raises(ValidationError) as exc:
        create_event(bob, KIND_REPLY, "orphan")
    assert exc.value.code == "bad_parent"


def test_tombstone_only_valid_from_author():
    alice, bob = key(), key()
    post = create_event(alice, KIND_POST, "mine")
    tombstone = build_delete(alice, post["id"])
    assert tombstone["kind"] == KIND_DELETE
    assert tombstone["content"] == ""
    assert can_delete(tombstone, post)
    assert not can_delete(build_delete(bob, post["id"]), post)

    with pytest.raises(ValidationError):
        create_event(alice, KIND_DELETE, "reason", [["e", post["id"]]])

    with pytest.raises(ValidationError):
        build_delete(alice, "not-an-id")


def test_report_and_profile_formats():
    sk = key()
    post = create_event(key(), KIND_POST, "target")
    report = build_report(sk, post["id"], "spam")
    assert report["kind"] == KIND_REPORT
    assert ancestor_ids(report) == [post["id"]]
    assert verify_event(report)["content"] == "spam"

    profile = build_profile(sk, "Alice", "https://example.com/a.png", "hi")
    assert profile["kind"] == KIND_PROFILE
    parsed = json.loads(profile["content"])
    assert parsed["name"] == "Alice"

    with pytest.raises(ValidationError):
        build_profile(sk, "Alice", "javascript:alert(1)")

    with pytest.raises(ValidationError):
        create_event(sk, KIND_PROFILE, "not json")
