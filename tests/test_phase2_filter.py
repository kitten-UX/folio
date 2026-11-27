from __future__ import annotations

import json
import time

import pytest
from nacl.signing import SigningKey

from core import KIND_DELETE, KIND_POST
from core.config import Settings
from core.events import build_delete, build_reply, create_event
from core.filters import FilterList, FilterPipeline, create_filter_list
from core.store import Store


def make_key() -> SigningKey:
    return SigningKey.generate()


def setup(tmp_path, **overrides):
    settings = Settings(cache_max_events=50, cache_max_mb=10)
    for key, value in overrides.items():
        setattr(settings, key, value)
    store = Store(tmp_path / "forum.db", cache_max_events=50, cache_max_mb=10)
    pipeline = FilterPipeline(settings, store, filters_dir=tmp_path / "filters")
    return settings, store, pipeline


def test_keyword_and_blacklist_filtering(tmp_path):
    author = make_key()
    settings, store, pipeline = setup(tmp_path, keywords=["广告", "SPAM"])
    spam = create_event(author, KIND_POST, "这是广告内容")
    assert pipeline.check(spam).reason == "keyword"
    ok = create_event(author, KIND_POST, "正常讨论")
    assert pipeline.check(ok).allowed

    settings.keywords = []
    settings.blacklist = [bytes(author.verify_key).hex()]
    assert pipeline.check(ok).reason == "blacklist"


def test_embedded_parent_is_checked_too(tmp_path):
    good, bad = make_key(), make_key()
    settings, store, pipeline = setup(tmp_path, keywords=["违禁"])
    parent = create_event(bad, KIND_POST, "违禁内容")
    reply = build_reply(good, parent, "我回复一句")
    assert pipeline.check(reply).reason == "keyword"

    # A reply to the reply embeds the offending text one level deeper.
    nested = build_reply(make_key(), reply, "继续讨论")
    assert pipeline.check(nested).reason == "keyword"


def test_tombstones_bypass_content_filters(tmp_path):
    author = make_key()
    settings, store, pipeline = setup(
        tmp_path, keywords=["delete"], blacklist=[bytes(author.verify_key).hex()]
    )
    original = create_event(author, KIND_POST, "delete me")
    tombstone = build_delete(author, original["id"])
    assert pipeline.check(tombstone).allowed
    assert pipeline.check(original).reason == "blacklist"


def test_signed_filter_list_is_verified_and_applied(tmp_path):
    issuer, author = make_key(), make_key()
    settings, store, pipeline = setup(tmp_path)
    (tmp_path / "filters").mkdir(exist_ok=True)
    payload = create_filter_list(issuer, "spam-list", ["兜售", "刷屏"], [])
    (tmp_path / "filters" / "list.json").write_text(json.dumps(payload, ensure_ascii=False))

    settings.filter_lists = ["list.json"]
    pipeline.reload_lists()
    assert pipeline.list_errors == []
    event = create_event(author, KIND_POST, "有人在刷屏")
    assert pipeline.check(event).reason == "filter_list:spam-list"

    # Pubkey entries work as well.
    blocked_author = bytes(author.verify_key).hex()
    payload2 = create_filter_list(issuer, "people", [], [blocked_author])
    (tmp_path / "filters" / "people.json").write_text(json.dumps(payload2))
    settings.filter_lists = ["list.json", "people.json"]
    pipeline.reload_lists()
    assert pipeline.check(event).reason.startswith("filter_list:")


def test_tampered_filter_list_is_ignored(tmp_path):
    issuer = make_key()
    settings, store, pipeline = setup(tmp_path)
    (tmp_path / "filters").mkdir(exist_ok=True)
    payload = create_filter_list(issuer, "spam-list", ["real"], [])
    payload["keywords"] = ["tampered"]
    (tmp_path / "filters" / "bad.json").write_text(json.dumps(payload))
    settings.filter_lists = ["bad.json"]
    pipeline.reload_lists()
    assert pipeline.list_errors
    assert pipeline.lists == []

    with pytest.raises(Exception):
        FilterList.from_json(json.dumps(payload))


def test_filter_list_rejects_other_issuer_and_bad_path(tmp_path):
    issuer = make_key()
    settings, store, pipeline = setup(tmp_path)
    payload = create_filter_list(issuer, "x", ["a"], [])
    payload["issuer"] = bytes(make_key().verify_key).hex()
    (tmp_path / "filters").mkdir(exist_ok=True)
    (tmp_path / "filters" / "forged.json").write_text(json.dumps(payload))
    settings.filter_lists = ["../forged.json", "forged.json"]
    pipeline.reload_lists()
    assert len(pipeline.list_errors) == 2


def test_ai_filter_is_off_by_default_and_caches_results(tmp_path):
    settings, store, pipeline = setup(tmp_path)
    calls: list[str] = []

    def classifier(text: str) -> bool:
        calls.append(text)
        return "bad" in text

    # Default off: classifier is never consulted.
    pipeline.ai.classifier = classifier
    event = create_event(make_key(), KIND_POST, "bad words")
    assert pipeline.check(event).allowed
    assert calls == []

    settings.ai_filter_enabled = True
    assert pipeline.check(event).reason == "ai"
    assert len(calls) == 1

    other = create_event(make_key(), KIND_POST, "bad words")
    assert pipeline.check(other).reason == "ai"
    assert len(calls) == 1  # cached by content hash


def test_filtered_event_is_not_stored(tmp_path):
    settings, store, pipeline = setup(tmp_path, keywords=["过滤我"])
    event = create_event(make_key(), KIND_POST, "请过滤我")
    if pipeline.check(event).allowed:  # mirrors what the node does
        store.add_event(event)
    assert store.stats()["cache_events"] == 0
    assert not store.has(event["id"])


def test_delete_kind_constant_matches_protocol():
    assert KIND_DELETE == 5


def test_filter_list_roundtrip_preserves_order():
    sk = make_key()
    payload = create_filter_list(sk, "n", ["a", "b"], [bytes(sk.verify_key).hex()])
    parsed = FilterList.from_json(json.dumps(payload, ensure_ascii=False))
    assert parsed.keywords == ["a", "b"]
    assert parsed.issuer == payload["issuer"]
    assert parsed.created_at == payload["created_at"]
    assert time.time() - parsed.created_at < 60
