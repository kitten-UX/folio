"""Pre-storage / pre-relay filtering.

Order: tombstone -> pubkey blacklist -> keywords -> subscribed signed filter
lists -> optional AI classifier.  Tombstones (kind 5) bypass content filters:
otherwise a blocked author could never delete their own content.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from nacl.exceptions import BadSignatureError
from nacl.signing import SigningKey, VerifyKey

from . import KIND_DELETE
from .config import Settings
from .errors import ValidationError
from .events import canonical_json, embedded_parent
from .identity import is_hex64
from .store import Store

FILTER_LIST_TYPE = "forum.filterlist"
FILTER_LIST_VERSION = 1
MAX_LIST_KEYWORDS = 500
MAX_LIST_PUBKEYS = 500


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""

    @property
    def blocked(self) -> bool:
        return not self.allowed


@dataclass
class FilterList:
    name: str
    issuer: str
    keywords: list[str] = field(default_factory=list)
    pubkeys: list[str] = field(default_factory=list)
    created_at: int = 0

    @classmethod
    def from_json(cls, text: str) -> "FilterList":
        try:
            raw = json.loads(text)
        except ValueError as exc:
            raise ValidationError("filter list is not JSON", "bad_filter_list") from exc
        if not isinstance(raw, dict):
            raise ValidationError("filter list must be an object", "bad_filter_list")
        if raw.get("type") != FILTER_LIST_TYPE or raw.get("version") != FILTER_LIST_VERSION:
            raise ValidationError("unsupported filter list type", "bad_filter_list")
        name = raw.get("name")
        issuer = raw.get("issuer")
        created_at = raw.get("created_at")
        keywords = raw.get("keywords", [])
        pubkeys = raw.get("pubkeys", [])
        sig = raw.get("sig")
        if not isinstance(name, str) or not 1 <= len(name) <= 64:
            raise ValidationError("filter list name is invalid", "bad_filter_list")
        if not is_hex64(issuer):
            raise ValidationError("filter list issuer is invalid", "bad_filter_list")
        if type(created_at) is not int or created_at < 0:
            raise ValidationError("filter list timestamp is invalid", "bad_filter_list")
        if (
            not isinstance(keywords, list)
            or len(keywords) > MAX_LIST_KEYWORDS
            or not all(isinstance(k, str) and 1 <= len(k) <= 64 for k in keywords)
        ):
            raise ValidationError("filter list keywords are invalid", "bad_filter_list")
        if (
            not isinstance(pubkeys, list)
            or len(pubkeys) > MAX_LIST_PUBKEYS
            or not all(is_hex64(p) for p in pubkeys)
        ):
            raise ValidationError("filter list pubkeys are invalid", "bad_filter_list")
        if not isinstance(sig, str) or len(sig) != 128:
            raise ValidationError("filter list signature is missing", "bad_filter_list")
        payload = {
            "type": FILTER_LIST_TYPE,
            "version": FILTER_LIST_VERSION,
            "name": name,
            "issuer": issuer,
            "created_at": created_at,
            "keywords": keywords,
            "pubkeys": pubkeys,
        }
        digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).digest()
        try:
            VerifyKey(bytes.fromhex(issuer)).verify(digest, bytes.fromhex(sig))
        except (BadSignatureError, ValueError) as exc:
            raise ValidationError("filter list signature is invalid", "bad_filter_sig") from exc
        return cls(
            name=name,
            issuer=issuer,
            keywords=list(keywords),
            pubkeys=list(pubkeys),
            created_at=created_at,
        )

    def matches(self, text: str, pubkey: str) -> bool:
        if pubkey in self.pubkeys:
            return True
        lowered = text.casefold()
        return any(keyword.casefold() in lowered for keyword in self.keywords)


def create_filter_list(
    signing_key: SigningKey,
    name: str,
    keywords: list[str] | None = None,
    pubkeys: list[str] | None = None,
    created_at: int | None = None,
) -> dict:
    import time

    payload = {
        "type": FILTER_LIST_TYPE,
        "version": FILTER_LIST_VERSION,
        "name": name,
        "issuer": bytes(signing_key.verify_key).hex(),
        "created_at": int(time.time()) if created_at is None else int(created_at),
        "keywords": list(keywords or []),
        "pubkeys": list(pubkeys or []),
    }
    digest = hashlib.sha256(canonical_json(payload).encode("utf-8")).digest()
    payload["sig"] = signing_key.sign(digest).signature.hex()
    # Round-trip through the validator so bad input is caught at creation time.
    FilterList.from_json(canonical_json(payload))
    return payload


class AIFilter:
    """Reserved AI hook.  Disabled by default and never called unless a
    classifier is explicitly supplied.  Results are cached by content hash.
    """

    def __init__(self, store: Store, settings: Settings, classifier=None) -> None:
        self.store = store
        self.settings = settings
        self.classifier = classifier

    @property
    def configured(self) -> bool:
        return bool(self.settings.ai_filter_enabled and self.classifier is not None)

    def check(self, text: str) -> bool:
        if not self.settings.ai_filter_enabled or self.classifier is None:
            return False
        material = "\x00".join(
            [self.settings.ai_filter_endpoint, self.settings.ai_filter_model, text]
        )
        content_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
        cached = self.store.ai_cache_get(content_hash)
        if cached is not None:
            return cached
        flagged = bool(self.classifier(text))
        self.store.ai_cache_set(content_hash, flagged)
        return flagged


class FilterPipeline:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        filters_dir: Path | None = None,
        classifier=None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.filters_dir = filters_dir
        self.ai = AIFilter(store, settings, classifier)
        self.lists: list[FilterList] = []
        self.list_errors: list[str] = []
        self.reload_lists()

    def reload_lists(self) -> None:
        self.lists = []
        self.list_errors = []
        if not self.filters_dir:
            return
        base = self.filters_dir.resolve()
        for filename in self.settings.filter_lists:
            safe_name = Path(filename).name
            path = (base / safe_name).resolve()
            if base != path.parent:
                self.list_errors.append(f"{safe_name}: invalid path")
                continue
            try:
                self.lists.append(FilterList.from_json(path.read_text("utf-8")))
            except (OSError, ValidationError) as exc:
                self.list_errors.append(f"{safe_name}: {exc}")

    def _embedded_chain(self, event: dict) -> list[dict]:
        """Direct parent and older embedded ancestors, stopping at tombstones."""
        chain: list[dict] = []
        current = event
        seen: set[str] = set()
        while len(chain) < 8:
            parent = embedded_parent(current)
            if parent is None:
                break
            parent_id = parent.get("id")
            if not isinstance(parent_id, str) or parent_id in seen:
                break
            seen.add(parent_id)
            if self.store.is_tombstoned(parent_id):
                break
            chain.append(parent)
            current = parent
        return chain

    def check(self, event: dict) -> Decision:
        if self.store.is_tombstoned(event["id"]):
            return Decision(False, "tombstone")
        if event.get("kind") == KIND_DELETE:
            return Decision(True)

        chain = self._embedded_chain(event)
        pubkeys = [event["pubkey"]]
        texts = [event["content"]]
        title = next((tag[1] for tag in event.get("tags", []) if tag and tag[0] == "title"), "")
        if title:
            texts.append(title)
        for parent in chain:
            if isinstance(parent.get("pubkey"), str):
                pubkeys.append(parent["pubkey"])
            if isinstance(parent.get("content"), str):
                texts.append(parent["content"])

        blacklist = set(self.settings.blacklist)
        if any(pubkey in blacklist for pubkey in pubkeys):
            return Decision(False, "blacklist")

        for text in texts:
            lowered = text.casefold()
            if any(keyword.casefold() in lowered for keyword in self.settings.keywords if keyword):
                return Decision(False, "keyword")

        for flist in self.lists:
            if any(pubkey in flist.pubkeys for pubkey in pubkeys):
                return Decision(False, f"filter_list:{flist.name}")
            if any(flist.matches(text, "") for text in texts):
                return Decision(False, f"filter_list:{flist.name}")

        if self.ai.check("\n".join(texts)):
            return Decision(False, "ai")
        return Decision(True)

    def configured_lists(self) -> list[dict]:
        return [
            {"name": item.name, "issuer": item.issuer, "keywords": item.keywords, "pubkeys": item.pubkeys}
            for item in self.lists
        ]
