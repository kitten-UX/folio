"""Event format, canonical serialization, signing and strict validation.

An event is ``{id, pubkey, created_at, kind, tags, content, sig}`` where::

    id  = sha256(json([0, pubkey, created_at, kind, tags, content]))
    sig = ed25519_sign(id_digest)

Every event received from the network, a relay, or a filter-list file is
validated before use.  Anything malformed or forged is rejected.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Iterable, Sequence
from urllib.parse import urlparse

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from . import (
    ALLOWED_KINDS,
    KIND_DELETE,
    KIND_FEATURE,
    KIND_POST,
    KIND_PROFILE,
    KIND_REPLY,
    KIND_REPORT,
    KIND_UNFEATURE,
)
from .errors import ValidationError
from .identity import is_hex64

EVENT_FIELDS = ("id", "pubkey", "created_at", "kind", "tags", "content", "sig")
MAX_EVENT_BYTES = 200_000
MAX_TAGS = 32
MAX_TAG_FIELDS = 16
MAX_TAG_STRING = 100_000
MAX_EMBED_DEPTH = 8
MAX_ANCESTORS = 16
MAX_FUTURE_SECONDS = 600
MAX_REASON_CHARS = 500
MAX_TITLE_CHARS = 30
MAX_PROFILE_NAME = 64
MAX_PROFILE_AVATAR = 2048
MAX_PROFILE_ABOUT = 500
AVATAR_SCHEMES = {"http", "https"}


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def compute_id(pubkey: str, created_at: int, kind: int, tags: Sequence, content: str) -> str:
    payload = canonical_json([0, pubkey, created_at, kind, tags, content])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def event_json(event: dict) -> str:
    return canonical_json({name: event[name] for name in EVENT_FIELDS})


def event_size(event: dict) -> int:
    return len(event_json(event).encode("utf-8"))


def _fail(message: str, code: str) -> None:
    raise ValidationError(message, code)


def _check_shape(event: object) -> dict:
    if not isinstance(event, dict):
        _fail("event must be an object", "bad_shape")
    if set(event.keys()) != set(EVENT_FIELDS):
        _fail("event must contain exactly the seven protocol fields", "bad_shape")
    event_id, pubkey, sig = event["id"], event["pubkey"], event["sig"]
    if not is_hex64(event_id):
        _fail("event id must be 64 lowercase hex characters", "bad_id")
    if not is_hex64(pubkey):
        _fail("pubkey must be 64 lowercase hex characters", "bad_pubkey")
    if not isinstance(sig, str) or len(sig) != 128 or any(c not in "0123456789abcdef" for c in sig):
        _fail("sig must be 128 lowercase hex characters", "bad_sig")
    created_at, kind = event["created_at"], event["kind"]
    if type(created_at) is not int or created_at < 0 or created_at > 2**63 - 1:
        _fail("created_at must be a non-negative integer", "bad_created_at")
    if type(kind) is not int or kind not in ALLOWED_KINDS:
        _fail("unsupported event kind", "bad_kind")
    tags = event["tags"]
    if not isinstance(tags, list) or len(tags) > MAX_TAGS:
        _fail("tags must be a list of at most 32 entries", "bad_tags")
    for tag in tags:
        if not isinstance(tag, list) or not 1 <= len(tag) <= MAX_TAG_FIELDS:
            _fail("each tag must be a non-empty string array", "bad_tags")
        for item in tag:
            if not isinstance(item, str) or len(item) > MAX_TAG_STRING:
                _fail("tag values must be bounded strings", "bad_tags")
    content = event["content"]
    if not isinstance(content, str):
        _fail("content must be a string", "bad_content")
    return event


def _validate_profile(content: str) -> None:
    try:
        data = json.loads(content)
    except ValueError:
        _fail("profile content must be JSON", "bad_profile")
    if not isinstance(data, dict) or not set(data).issubset({"name", "avatar", "about"}):
        _fail("profile must contain name/avatar/about only", "bad_profile")
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_PROFILE_NAME:
        _fail("profile name must be 1-64 characters", "bad_profile")
    avatar = data.get("avatar", "")
    if not isinstance(avatar, str) or len(avatar) > MAX_PROFILE_AVATAR:
        _fail("profile avatar is too long", "bad_profile")
    if avatar:
        if avatar.startswith("data:image/"):
            if not avatar.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
                _fail("unsupported inline avatar type", "bad_profile")
        else:
            parsed = urlparse(avatar)
            if parsed.scheme not in AVATAR_SCHEMES or not parsed.netloc:
                _fail("avatar must be an http(s) image URL", "bad_profile")
    about = data.get("about", "")
    if not isinstance(about, str) or len(about) > MAX_PROFILE_ABOUT:
        _fail("profile about is too long", "bad_profile")


def embedded_parent(event: dict) -> dict | None:
    """Return the parsed embedded parent event, if any (does not verify)."""
    parents = [tag for tag in event.get("tags", []) if tag and tag[0] == "parent"]
    if not parents or len(parents[0]) != 2:
        return None
    try:
        value = json.loads(parents[0][1])
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def parent_id(event: dict) -> str | None:
    parent = embedded_parent(event)
    return parent.get("id") if parent else None


def ancestor_ids(event: dict) -> list[str]:
    return [tag[1] for tag in event.get("tags", []) if tag and tag[0] == "e" and len(tag) == 2]


def reply_ancestor_ids(parent_event: dict) -> list[str]:
    """Ids of ancestors strictly older than ``parent_event`` (for reply tags)."""
    ids: list[str] = []
    seen: set[str] = set()
    cursor: dict | None = parent_event
    while cursor is not None and len(ids) < MAX_ANCESTORS:
        nxt = embedded_parent(cursor)
        if not nxt:
            break
        pid = nxt.get("id")
        if not isinstance(pid, str) or pid in seen:
            break
        seen.add(pid)
        ids.append(pid)
        cursor = nxt
    return ids


def _validate_kind_specific(event: dict, max_content_chars: int, now: int, depth: int) -> None:
    kind = event["kind"]
    content = event["content"]
    tags = event["tags"]
    parents = [tag for tag in tags if tag[0] == "parent"]
    e_tags = [tag for tag in tags if tag[0] == "e"]

    if len(content) > max_content_chars:
        _fail(f"content exceeds {max_content_chars} characters", "too_large")

    if kind == KIND_POST:
        if parents:
            _fail("posts cannot embed a parent", "bad_parent")
        titles = [tag for tag in tags if tag[0] == "title"]
        if len(titles) != 1 or len(titles[0]) != 2:
            _fail("a post must contain exactly one title tag", "bad_title")
        title = titles[0][1].strip()
        if not 1 <= len(title) <= MAX_TITLE_CHARS:
            _fail(f"title must be 1-{MAX_TITLE_CHARS} characters", "bad_title")
        return

    if kind == KIND_REPLY:
        if len(parents) != 1 or len(parents[0]) != 2:
            _fail("a reply must embed exactly one direct parent", "bad_parent")
        try:
            parent_raw = json.loads(parents[0][1])
        except ValueError:
            _fail("embedded parent must be JSON", "bad_parent")
        parent = verify_event(parent_raw, max_content_chars, now=now, depth=depth + 1)
        if parent["kind"] not in (KIND_POST, KIND_REPLY):
            _fail("embedded parent must be a post or reply", "bad_parent")
        if parent["id"] == event["id"]:
            _fail("an event cannot be its own parent", "bad_parent")
        seen: set[str] = set()
        for tag in e_tags:
            if len(tag) != 2 or not is_hex64(tag[1]):
                _fail("ancestor tags must reference 64-hex ids", "bad_tags")
            if tag[1] == parent["id"]:
                _fail("the direct parent belongs in the parent tag, not in e tags", "bad_tags")
            if tag[1] in seen:
                _fail("duplicate ancestor ids", "bad_tags")
            seen.add(tag[1])
        if len(e_tags) > MAX_ANCESTORS:
            _fail("too many ancestor tags", "bad_tags")
        return

    if kind == KIND_DELETE:
        if parents or len(e_tags) != 1 or len(e_tags[0]) != 2 or not is_hex64(e_tags[0][1]):
            _fail("a tombstone must reference exactly one event id", "bad_tombstone")
        if e_tags[0][1] == event["id"]:
            _fail("a tombstone cannot target itself", "bad_tombstone")
        if content != "":
            _fail("a tombstone must have empty content", "bad_tombstone")
        return

    if kind in (KIND_FEATURE, KIND_UNFEATURE):
        if parents or len(e_tags) != 1 or len(e_tags[0]) != 2 or not is_hex64(e_tags[0][1]):
            _fail(f"kind {kind} must reference exactly one event id", "bad_feature")
        if content != "":
            _fail(f"kind {kind} must have empty content", "bad_feature")
        return

    if kind == KIND_REPORT:
        if parents or len(e_tags) != 1 or len(e_tags[0]) != 2 or not is_hex64(e_tags[0][1]):
            _fail("a report must reference exactly one event id", "bad_report")
        if not 1 <= len(content.strip()) <= MAX_REASON_CHARS:
            _fail(f"report reason must be 1-{MAX_REASON_CHARS} characters", "bad_report")
        return

    if kind == KIND_PROFILE:
        if parents:
            _fail("profiles cannot embed a parent", "bad_profile")
        _validate_profile(content)


def verify_event(
    event: object,
    max_content_chars: int = 5000,
    now: int | None = None,
    depth: int = 0,
) -> dict:
    """Validate shape, size, id, signature and kind-specific rules.

    Returns a normalized copy containing exactly the seven protocol fields.
    Raises :class:`ValidationError` on any problem.
    """
    if depth > MAX_EMBED_DEPTH:
        _fail("embedded parent chain is too deep", "too_deep")
    current = int(time.time()) if now is None else int(now)
    checked = _check_shape(event)
    if event_size(checked) > MAX_EVENT_BYTES:
        _fail("event exceeds the maximum size", "too_large")
    created_at = checked["created_at"]
    if created_at > current + MAX_FUTURE_SECONDS:
        _fail("created_at is too far in the future", "bad_created_at")
    expected = compute_id(checked["pubkey"], created_at, checked["kind"], checked["tags"], checked["content"])
    if not hmac.compare_digest(expected, checked["id"]):
        _fail("event id does not match its content", "bad_id")
    try:
        VerifyKey(bytes.fromhex(checked["pubkey"])).verify(
            bytes.fromhex(checked["id"]), bytes.fromhex(checked["sig"])
        )
    except (BadSignatureError, ValueError) as exc:
        raise ValidationError("event signature is invalid", "bad_sig") from exc
    _validate_kind_specific(checked, max_content_chars, current, depth)
    return {
        "id": checked["id"],
        "pubkey": checked["pubkey"],
        "created_at": checked["created_at"],
        "kind": checked["kind"],
        "tags": [list(tag) for tag in checked["tags"]],
        "content": checked["content"],
        "sig": checked["sig"],
    }


def create_event(
    signing_key: SigningKey,
    kind: int,
    content: str,
    tags: Iterable[Sequence[str]] | None = None,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    if kind not in ALLOWED_KINDS:
        raise ValidationError("unsupported event kind", "bad_kind")
    if not isinstance(content, str):
        raise ValidationError("content must be a string", "bad_content")
    tag_list = [list(tag) for tag in (tags or [])]
    if kind == KIND_POST and not any(tag and tag[0] == "title" for tag in tag_list):
        first_line = content.strip().splitlines()[0] if content.strip() else "无标题"
        tag_list.insert(0, ["title", first_line[:MAX_TITLE_CHARS]])
    timestamp = int(time.time()) if created_at is None else int(created_at)
    pubkey = bytes(signing_key.verify_key).hex()
    event_id = compute_id(pubkey, timestamp, kind, tag_list, content)
    signature = signing_key.sign(bytes.fromhex(event_id)).signature.hex()
    event = {
        "id": event_id,
        "pubkey": pubkey,
        "created_at": timestamp,
        "kind": kind,
        "tags": tag_list,
        "content": content,
        "sig": signature,
    }
    return verify_event(event, max_content_chars)


def event_title(event: dict) -> str:
    for tag in event.get("tags", []):
        if tag and tag[0] == "title" and len(tag) > 1:
            return tag[1]
    return ""


def build_post(
    signing_key: SigningKey,
    title: str,
    content: str,
    tags: Iterable[Sequence[str]] | None = None,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= MAX_TITLE_CHARS:
        raise ValidationError(f"title must be 1-{MAX_TITLE_CHARS} characters", "bad_title")
    combined: list[list[str]] = [["title", title.strip()]]
    combined.extend(list(tag) for tag in (tags or []) if tag and tag[0] != "title")
    return create_event(
        signing_key,
        KIND_POST,
        content,
        combined,
        created_at,
        max_content_chars=max_content_chars,
    )


def build_feature(
    signing_key: SigningKey,
    target: dict,
    unfeature: bool = False,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    checked = verify_event(target, max_content_chars)
    kind = KIND_UNFEATURE if unfeature else KIND_FEATURE
    return create_event(
        signing_key,
        kind,
        "",
        [["e", checked["id"]]],
        created_at,
        max_content_chars=max_content_chars,
    )


def build_reply(
    signing_key: SigningKey,
    parent: dict,
    content: str,
    ancestors: Iterable[str] | None = None,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    parent_checked = verify_event(parent, max_content_chars)
    tags: list[list[str]] = [["parent", event_json(parent_checked)]]
    if ancestors is None:
        ancestor_list = reply_ancestor_ids(parent_checked)
    else:
        ancestor_list = []
        for item in ancestors:
            if not is_hex64(item):
                raise ValidationError("ancestor id must be 64-hex", "bad_tags")
            if item != parent_checked["id"] and item not in ancestor_list:
                ancestor_list.append(item)
        ancestor_list = ancestor_list[:MAX_ANCESTORS]
    tags.extend(["e", item] for item in ancestor_list)
    return create_event(
        signing_key, KIND_REPLY, content, tags, created_at, max_content_chars=max_content_chars
    )


def build_delete(
    signing_key: SigningKey,
    target_id: str,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    if not is_hex64(target_id):
        raise ValidationError("target id must be 64-hex", "bad_tombstone")
    return create_event(
        signing_key,
        KIND_DELETE,
        "",
        [["e", target_id]],
        created_at,
        max_content_chars=max_content_chars,
    )


def build_report(
    signing_key: SigningKey,
    target_id: str,
    reason: str,
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    if not is_hex64(target_id):
        raise ValidationError("target id must be 64-hex", "bad_report")
    return create_event(
        signing_key,
        KIND_REPORT,
        reason,
        [["e", target_id]],
        created_at,
        max_content_chars=max_content_chars,
    )


def build_profile(
    signing_key: SigningKey,
    name: str,
    avatar: str = "",
    about: str = "",
    created_at: int | None = None,
    max_content_chars: int = 5000,
) -> dict:
    content = canonical_json({"name": name, "avatar": avatar, "about": about})
    return create_event(
        signing_key, KIND_PROFILE, content, [], created_at, max_content_chars=max_content_chars
    )


def can_delete(tombstone: dict, target: dict) -> bool:
    """A tombstone is only valid when signed by the target's author."""
    return (
        tombstone.get("kind") == KIND_DELETE
        and target.get("pubkey") == tombstone.get("pubkey")
        and target.get("id") in ancestor_ids(tombstone)
    )
