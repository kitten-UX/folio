"""High-level node: identity + storage + filtering + sync in one object.

The web server and the CLI are thin wrappers over this class.  No web
framework is imported here.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import (
    KIND_DELETE,
    KIND_FEATURE,
    KIND_POST,
    KIND_REPLY,
    KIND_UNFEATURE,
)
from .config import Paths, Settings, load_device_id, load_settings, save_settings
from .errors import IdentityExistsError, ValidationError
from .events import (
    build_delete,
    build_feature,
    build_post,
    build_profile,
    build_reply,
    build_report,
    create_event,
    embedded_parent,
    event_json,
    event_title,
    reply_ancestor_ids,
    verify_event,
)
from .filters import FilterList, FilterPipeline
from .identity import (
    address_from_hex,
    fingerprint,
    identicon_svg,
    pubkey_from_address,
    short_address,
)
from .keystore import Vault
from .mnemonic import derive_seed, generate_mnemonic, mnemonic_to_entropy
from .store import Store
from .sync import SyncService
from .vanity import generate_vanity


class ForumNode:
    def __init__(
        self,
        home: Path | str | None = None,
        settings: Settings | None = None,
        classifier=None,
        enable_sync: bool = True,
    ) -> None:
        self.paths = Paths(home).ensure()
        self.settings = settings if settings is not None else load_settings(self.paths)
        self.device_id = load_device_id(self.paths)
        self._closed = False
        self.store = Store(
            self.paths.db,
            cache_max_events=self.settings.cache_max_events,
            cache_max_mb=self.settings.cache_max_mb,
            following=self.settings.follow,
        )
        self.vault = Vault(self.paths.keystore, timeout=self.settings.vault_timeout)
        self.filters = FilterPipeline(self.settings, self.store, self.paths.filters, classifier)
        meta = self.identity()
        self.sync = SyncService(
            self.settings,
            meta["address"] if meta else "",
            enable_rebroadcast=enable_sync,
            ingest=self._sync_ingest,
            query=self._sync_query,
            device_id=self.device_id,
        )

    # ---------------------------------------------------- direct-exchange hooks
    def _sync_ingest(self, raw: dict) -> dict:
        """Entry point for events arriving from live relay or direct peers."""
        try:
            return self.ingest(raw, own=False, publish=False)
        except Exception as exc:  # noqa: BLE001 - must never raise into threads
            return {"status": "error", "detail": str(exc)}

    def _sync_query(self, limit: int, kinds: tuple[int, ...], since: object) -> list[dict]:
        """Serve direct peer requests from the local cache."""
        items = self.store.list_events(kinds, limit=min(200, max(1, int(limit))))
        if isinstance(since, int) and since > 0:
            items = [e for e in items if e["created_at"] > since]
        return [self.store.bare(e) for e in items]

    # ---------------------------------------------------------------- identity
    def identity(self) -> dict | None:
        if not self.vault.exists:
            return None
        return self.vault.meta()

    def address(self) -> str:
        meta = self.identity()
        return meta["address"] if meta else ""

    def create_identity(
        self,
        password: str = "",
        words: int = 12,
        vanity_suffix: str = "",
        max_seconds: float = 30.0,
        progress=None,
        kdf_params: dict | None = None,
        fmt: str = "words",
    ) -> dict:
        if self.vault.exists:
            raise IdentityExistsError("an identity already exists in this data directory")
        vanity_info: dict = {}
        if vanity_suffix:
            found = generate_vanity(
                vanity_suffix, max_seconds=max_seconds, words=words, fmt=fmt, progress=progress
            )
            mnemonic, entropy = found["mnemonic"], found["entropy"]
            vanity_info = {
                "vanity_attempts": found["attempts"],
                "vanity_elapsed": round(found["elapsed"], 3),
            }
        else:
            mnemonic, entropy = generate_mnemonic(words, fmt)
        meta = self.vault.create(derive_seed(entropy), password or "", kdf_params)
        self.sync.update(self.settings, meta["address"])
        self.sync.announce_presence()
        return {
            **meta,
            "fingerprint": fingerprint(meta["address"]),
            "identicon": identicon_svg(meta["pubkey"]),
            "mnemonic": mnemonic,
            **vanity_info,
        }

    def import_identity(self, mnemonic: str, password: str = "", kdf_params: dict | None = None) -> dict:
        if self.vault.exists:
            raise IdentityExistsError("an identity already exists in this data directory")
        seed = derive_seed(mnemonic_to_entropy(mnemonic))
        meta = self.vault.create(seed, password or "", kdf_params)
        self.sync.update(self.settings, meta["address"])
        self.sync.announce_presence()
        return {
            **meta,
            "fingerprint": fingerprint(meta["address"]),
            "identicon": identicon_svg(meta["pubkey"]),
        }

    def unlock(self, password: str = "") -> dict:
        meta = self.vault.unlock(password or "")
        self.sync.update(self.settings, meta["address"])
        self.sync.announce_presence()
        return meta

    def lock(self) -> None:
        self.vault.lock()

    def is_locked(self) -> bool:
        return not self.vault.exists or self.vault.locked

    # ----------------------------------------------------------------- actions
    def post(self, content: str, title: str = "") -> dict:
        if not isinstance(content, str) or not content.strip():
            raise ValidationError("content must not be empty", "empty")
        signer = self.vault.signer()
        if title:
            event = build_post(
                signer,
                title,
                content,
                max_content_chars=self.settings.max_content_chars,
            )
        else:
            event = create_event(
                signer, KIND_POST, content, max_content_chars=self.settings.max_content_chars
            )
        result = self.ingest(event, own=True, publish=True)
        if result["status"] != "added":
            raise ValidationError(f"could not store post: {result['status']}", "store_failed")
        return {"event": event, "relayed": result.get("relayed", False)}

    def reply(self, parent_id: str, content: str) -> dict:
        if not isinstance(content, str) or not content.strip():
            raise ValidationError("content must not be empty", "empty")
        parent = self.store.get_event(parent_id)
        if parent is None:
            raise ValidationError("parent event is not available locally", "parent_missing")
        if self.store.is_tombstoned(parent_id):
            raise ValidationError("cannot reply to a deleted event", "parent_deleted")
        signer = self.vault.signer()
        event = build_reply(
            signer,
            self.store.bare(parent),
            content,
            reply_ancestor_ids(self.store.bare(parent)),
            max_content_chars=self.settings.max_content_chars,
        )
        result = self.ingest(event, own=True, publish=True)
        if result["status"] != "added":
            raise ValidationError(f"could not store reply: {result['status']}", "store_failed")
        return {"event": event, "relayed": result.get("relayed", False)}

    def delete(self, event_id: str) -> dict:
        target = self.store.get_event(event_id)
        signer = self.vault.signer()
        if target is None:
            raise ValidationError("event is not stored locally", "not_found")
        if target["pubkey"] != bytes(signer.verify_key).hex():
            raise ValidationError("you can only delete your own events", "not_author")
        event = build_delete(
            signer, event_id, max_content_chars=self.settings.max_content_chars
        )
        result = self.ingest(event, own=True, publish=True)
        if result["status"] != "added":
            raise ValidationError(f"could not store tombstone: {result['status']}", "store_failed")
        return {"event": event, "relayed": result.get("relayed", False)}

    def report(self, target_id: str, reason: str) -> dict:
        signer = self.vault.signer()
        event = build_report(
            signer, target_id, reason, max_content_chars=self.settings.max_content_chars
        )
        result = self.ingest(event, own=True, publish=True)
        return {"event": event, "relayed": result.get("relayed", False)}

    def profile(self, name: str, avatar: str = "", about: str = "") -> dict:
        signer = self.vault.signer()
        event = build_profile(
            signer, name, avatar, about, max_content_chars=self.settings.max_content_chars
        )
        result = self.ingest(event, own=True, publish=True)
        return {"event": event, "relayed": result.get("relayed", False)}

    def pin(self, event_id: str) -> bool:
        return self.store.pin(event_id)

    def unpin(self, event_id: str) -> bool:
        return self.store.unpin(event_id)

    # ------------------------------------------------------------- ingest/sync
    def ingest(self, raw: dict, own: bool = False, publish: bool = False) -> dict:
        try:
            event = verify_event(raw, self.settings.max_content_chars)
        except ValidationError as exc:
            return {"status": "rejected", "reason": exc.code, "detail": str(exc)}

        if not own:
            decision = self.filters.check(event)
            if decision.blocked:
                return {"status": "filtered", "reason": decision.reason}

        if event["kind"] == KIND_DELETE:
            if not self.store.apply_tombstone(event):
                return {"status": "invalid_tombstone", "reason": "signer is not the author"}
        if event["kind"] in (KIND_FEATURE, KIND_UNFEATURE):
            self.store.apply_feature(event)

        status = self.store.add_event(event, own=own)
        if status != "added":
            return {"status": status}

        # A newly added event can be evicted immediately by a tiny cache.
        # Tombstones are still relayed: they are the deletion signal itself.
        if event["kind"] != KIND_DELETE and not self.store.has(event["id"]):
            return {"status": "evicted"}

        relayed = False
        if publish:
            ok, _message = self.sync.publish(event)
            relayed = ok
            if not ok:
                self.sync.enqueue(event)
        return {"status": "added", "event": event, "relayed": relayed}

    def pull(self, limit: int = 20) -> dict:
        limit = max(1, min(200, int(limit)))
        raw_events, errors = self.sync.pull(limit)
        counts = {"fetched": len(raw_events), "added": 0, "filtered": 0, "rejected": 0, "other": 0}
        added_ids: list[str] = []
        reasons: list[str] = []
        for raw in raw_events:
            result = self.ingest(raw)
            status = result["status"]
            if status == "added":
                counts["added"] += 1
                added_ids.append(result["event"]["id"])
            elif status == "filtered":
                counts["filtered"] += 1
                reasons.append(str(result.get("reason", "")))
            elif status == "rejected":
                counts["rejected"] += 1
                reasons.append(str(result.get("reason", "")))
            else:
                counts["other"] += 1
        if added_ids:
            self.sync.hold(added_ids)
        self.discover_relays()
        counts["errors"] = errors
        counts["filter_reasons"] = reasons[:10]
        return counts

    def discover_relays(self) -> list[str]:
        """Ask the primary relay for other relays and remember them locally."""
        found = self.sync.discover_relays()
        if not found:
            return list(self.settings.known_relays)
        merged = list(self.settings.known_relays)
        for url in found:
            if url not in merged:
                merged.append(url)
        self.settings.apply({"known_relays": merged})
        save_settings(self.paths, self.settings)
        return list(self.settings.known_relays)

    def refresh(self, limit: int = 20) -> dict:
        removed = self.store.refresh_cache()
        result = self.pull(limit)
        result["cleared"] = removed
        return result

    def keepalive(self, event_ids: list[str] | None = None) -> dict:
        if event_ids is None:
            event_ids = [e["id"] for e in self.store.own_events(100) if e["kind"] in (1, 2)]
        mine = {e["id"] for e in self.store.own_events(500)}
        wanted = [item for item in event_ids if item in mine][:200]
        try:
            counts = self.sync.holders(wanted)
            error = ""
        except Exception as exc:  # noqa: BLE001
            counts, error = {}, str(exc)
        return {
            "counts": counts,
            "error": error,
            "estimate": True,
            "note": "仅供参考：节点可伪造持有声明，计数不是共识。",
        }

    def network_status(self) -> dict:
        return self.sync.network_status()

    # --------------------------------------------------------------- settings
    def update_settings(self, patch: dict) -> dict:
        self.settings.apply(patch)
        save_settings(self.paths, self.settings)
        self.store.cache_max_events = max(1, self.settings.cache_max_events)
        self.store.cache_max_bytes = max(1, self.settings.cache_max_mb) * 1024 * 1024
        self.store.enforce_cache_limit()
        self.store.set_following(self.settings.follow)
        self.filters.reload_lists()
        self.vault.timeout = max(30, self.settings.vault_timeout)
        self.sync.update(self.settings)
        return self.public_settings()

    def public_settings(self) -> dict:
        data = self.settings.to_dict()
        if data.get("ai_filter_api_key"):
            data["ai_filter_api_key"] = "***"
        data["ai_filter_configured"] = bool(self.settings.ai_filter_api_key)
        return data

    def follow_address(self, address: str) -> None:
        pubkey = pubkey_from_address(address).hex()
        if pubkey not in self.settings.follow:
            self.settings.follow.append(pubkey)
            self.store.set_following(self.settings.follow)
            save_settings(self.paths, self.settings)

    def unfollow_address(self, address: str) -> None:
        pubkey = pubkey_from_address(address).hex()
        if pubkey in self.settings.follow:
            self.settings.follow.remove(pubkey)
            self.store.set_following(self.settings.follow)
            save_settings(self.paths, self.settings)

    def feature_event(self, event_id: str, unfeature: bool = False) -> dict:
        target = self.store.get_event(event_id)
        if target is None:
            raise ValidationError("本地没有该事件", "missing_event")
        if target["pubkey"] != (self.identity()["pubkey"] if self.identity() else ""):
            raise ValidationError("只能置顶/取消置顶自己的内容", "not_author")
        signer = self.vault.signer()
        event = build_feature(
            signer,
            target,
            unfeature=unfeature,
            max_content_chars=self.settings.max_content_chars,
        )
        result = self.ingest(event, own=True, publish=True)
        return result

    def profile(self, address: str) -> dict:
        pubkey = pubkey_from_address(address).hex()
        meta = self.identity()
        own = bool(meta and meta["pubkey"] == pubkey)
        profile_event = self.store.latest_profile(pubkey)
        name = ""
        about = ""
        avatar_url = ""
        if profile_event:
            try:
                payload = json.loads(profile_event["content"] or "{}")
                name = str(payload.get("name", ""))[:64]
                about = str(payload.get("about", ""))[:500]
                avatar_url = str(payload.get("avatar", ""))[:2048]
            except (ValueError, TypeError):
                pass
        events = [self.event_view(e) for e in self.store.events_by_pubkey(pubkey, 100)]
        for view in events:
            view["featured"] = self.store.is_featured(view["id"])
            view["protections"] = self.store.protection_state(view["id"])
        return {
            "address": address,
            "pubkey": pubkey,
            "own": own,
            "follow": pubkey in self.settings.follow,
            "note": self.store.get_note(address),
            "name": name,
            "about": about,
            "avatar_url": avatar_url,
            "identicon": identicon_svg(pubkey),
            "fingerprint": fingerprint(address),
            "featured_ids": self.store.featured_ids(pubkey, 100),
            "events": events,
        }

    def set_note(self, address: str, note: str) -> dict:
        self.store.set_note(address, note)
        return {"address": address, "note": self.store.get_note(address)}

    def _default_protect_servers(self) -> list[dict]:
        if self.settings.protect_servers:
            return self.settings.protect_servers
        return [{"host": "56.10.14.116", "port": 7701, "key": "", "note": "默认中继/保护服务"}]

    def protect_event(self, event_id: str, server: dict | None = None, timeout: float = 8.0) -> dict:
        event = self.store.get_event(event_id)
        if event is None:
            raise ValidationError("本地没有该事件", "missing_event")
        servers = self._default_protect_servers()
        if server:
            target = server
        elif servers:
            target = servers[0]
        else:
            raise ValidationError("没有配置保护服务器", "no_protect_server")
        key = str(target.get("key", "") or "")
        label = f"{str(target.get('host', '')).strip()}:{int(target.get('port', 80) or 80)}"

        # Preferred path: protected storage via the relay's WS protocol.
        ok, message = self.sync.protect(self.store.bare(event), key)
        if ok:
            self.store.set_protection(event_id, label, "ok", "protected via relay")
            return {"event_id": event_id, "server": label, "status": "ok", "response": "protected via relay"}

        # Fallback: legacy HTTP POST /protect endpoint.
        host = str(target.get("host", "")).strip()
        port = int(target.get("port", 80) or 80)
        if not host:
            self.store.set_protection(event_id, label, "error", message)
            return {"event_id": event_id, "server": label, "status": "error", "response": message}
        payload = json.dumps(
            {"event": event_json(event), "key": key},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        try:
            request = urllib.request.Request(
                f"http://{host}:{port}/protect",
                data=payload,
                headers={"Content-Type": "application/json", "User-Agent": "forum-node/0.1"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read(4000).decode("utf-8", "replace")
                status = "ok" if 200 <= response.status < 300 else "error"
            self.store.set_protection(event_id, label, status, body)
            return {"event_id": event_id, "server": label, "status": status, "response": body}
        except Exception as exc:  # noqa: BLE001
            detail = str(exc)
            self.store.set_protection(event_id, label, "error", detail)
            return {"event_id": event_id, "server": label, "status": "error", "response": detail}

    def protect_local(self, limit: int = 100) -> dict:
        servers = self._default_protect_servers()
        if not servers:
            return {"protected": 0, "servers": []}
        ids = [e["id"] for e in self.store.own_events(limit) if e["kind"] in (1, 2)]
        results = [self.protect_event(event_id, servers[0]) for event_id in ids]
        return {
            "protected": sum(1 for item in results if item["status"] == "ok"),
            "total": len(results),
            "results": results,
        }

    def install_filter_list(self, payload: dict | str) -> dict:
        text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
        parsed = FilterList.from_json(text)
        safe_name = f"{parsed.name}-{parsed.issuer[:8]}".replace("/", "_")[:80] + ".json"
        target = self.paths.filters / safe_name
        target.write_text(text, encoding="utf-8")
        if safe_name not in self.settings.filter_lists:
            self.settings.filter_lists.append(safe_name)
            save_settings(self.paths, self.settings)
        self.filters.reload_lists()
        return {"name": parsed.name, "issuer": parsed.issuer, "file": safe_name}

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        meta = self.identity()
        stats = self.store.stats()
        return {
            "identity": {
                **meta,
                "fingerprint": fingerprint(meta["address"]),
                "short": short_address(meta["address"]),
                "identicon": identicon_svg(meta["pubkey"]),
            }
            if meta
            else None,
            "locked": not meta or self.vault.locked,
            "encrypted": self.vault.encrypted if meta else False,
            "device_id": self.device_id,
            "remaining_seconds": self.vault.remaining_seconds if meta else 0,
            "cache": stats,
            "settings": self.public_settings(),
            "filter_lists": self.filters.configured_lists(),
            "filter_list_errors": self.filters.list_errors,
            "rebroadcast_pending": self.sync.rebroadcaster.pending() if self.sync.rebroadcaster else 0,
            "now": int(time.time()),
        }

    def event_view(self, event: dict) -> dict:
        parent = None
        deleted = False
        if event["kind"] == KIND_REPLY:
            embedded = embedded_parent(event)
            if embedded:
                deleted = self.store.is_tombstoned(embedded["id"])
                parent = {
                    "id": embedded.get("id", ""),
                    "pubkey": embedded.get("pubkey", ""),
                    "created_at": embedded.get("created_at", 0),
                    "title": event_title(embedded),
                    "content": "" if deleted else embedded.get("content", ""),
                    "deleted": deleted,
                    "address": address_from_hex(embedded["pubkey"])
                    if embedded.get("pubkey")
                    else "",
                }
        return {
            "id": event["id"],
            "pubkey": event["pubkey"],
            "created_at": event["created_at"],
            "kind": event["kind"],
            "title": event_title(event),
            "content": event["content"],
            "tags": event["tags"],
            "sig": event["sig"],
            "address": address_from_hex(event["pubkey"]),
            "fingerprint": fingerprint(address_from_hex(event["pubkey"])),
            "identicon": identicon_svg(event["pubkey"]),
            "own": bool(event.get("_own")),
            "pinned": bool(event.get("_pinned")),
            "featured": self.store.is_featured(event["id"]) if event["kind"] in (1, 2) else False,
            "protections": self.store.protection_state(event["id"]),
            "parent": parent,
            "deleted": self.store.is_tombstoned(event["id"]),
            "keepalive": None,
        }

    def feed(self, limit: int = 50, offset: int = 0) -> list[dict]:
        return [self.event_view(item) for item in self.store.feed(limit, offset)]

    def pinned_events(self) -> list[dict]:
        return [self.event_view(item) for item in self.store.pinned()]

    def thread(self, event_id: str) -> dict | None:
        parent = self.store.get_event(event_id)
        if parent is None:
            return None
        replies = []
        for item in self.store.list_events((KIND_REPLY,), limit=200):
            embedded = embedded_parent(item)
            if embedded and embedded.get("id") == event_id:
                replies.append(self.event_view(item))
        replies.sort(key=lambda item: item["created_at"])
        return {"event": self.event_view(parent), "replies": replies}

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.sync.stop()
        self.store.close()

