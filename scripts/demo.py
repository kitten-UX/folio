#!/usr/bin/env python3
"""One-command demo: 1 relay + 3 nodes on localhost.

    python scripts/demo.py

It creates three separate data directories under ``.demo/``, starts a relay,
then drives the nodes through their local HTTP APIs:

    A posts -> B pulls -> B replies -> A deletes -> B/C hide the tombstone

Press Ctrl+C to stop everything.  Use ``--exit-after N`` for a scripted run.
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEMO_DIR = ROOT / ".demo"
PASSWORD = "demo-password-123"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait_http(url: str, token: str, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            request = urllib.request.Request(url, headers={"X-Forum-Token": token})
            with urllib.request.urlopen(request, timeout=2) as response:
                if response.status == 200:
                    return
        except Exception:
            time.sleep(0.15)
    raise RuntimeError(f"service did not start: {url}")


class Api:
    def __init__(self, base: str, token: str) -> None:
        self.base = base
        self.token = token
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""

    def call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        request.add_header("X-Forum-Token", self.token)
        if method != "GET":
            request.add_header("X-CSRF-Token", self.csrf)
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            payload = exc.read().decode("utf-8", "replace")
            raise RuntimeError(f"{method} {path} -> {exc.code}: {payload}") from None

    def session(self) -> None:
        self.csrf = self.call("POST", "/api/session")["csrf"]

    def create_identity(self) -> dict:
        return self.call(
            "POST",
            "/api/identity",
            {"password": PASSWORD, "words": 12, "vanity_suffix": "", "max_seconds": 1},
        )


class Node:
    def __init__(self, name: str, port: int, relay_port: int) -> None:
        self.name = name
        self.port = port
        self.home = DEMO_DIR / name
        self.token = secrets.token_urlsafe(24)
        self.base = f"http://127.0.0.1:{port}"
        self.api = Api(self.base, self.token)
        self.proc: subprocess.Popen | None = None
        self.relay_port = relay_port

    def write_config(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        config = {
            "cache_max_events": 120,
            "cache_max_mb": 20,
            "relay_urls": [f"ws://127.0.0.1:{self.relay_port}"],
            "rebroadcast_per_sec": 20,
            "vault_timeout": 3600,
            "keywords": [],
        }
        (self.home / "config.json").write_text(json.dumps(config), encoding="utf-8")

    def start(self) -> None:
        env = os.environ.copy()
        env["FORUM_HOME"] = str(self.home)
        env["FORUM_TOKEN"] = self.token
        self.proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "server.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--log-level",
                "warning",
                "--no-access-log",
            ],
            cwd=str(ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT,
        )
        wait_http(f"{self.base}/api/status", self.token)

    def url(self) -> str:
        return f"{self.base}/?token={urllib.parse.quote(self.token)}"

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="forum MVP local demo")
    parser.add_argument("--exit-after", type=float, default=0, help="stop after N seconds (0 = keep running)")
    args = parser.parse_args(argv)

    if DEMO_DIR.exists():
        shutil.rmtree(DEMO_DIR)
    DEMO_DIR.mkdir(parents=True)

    relay_port = free_port()
    relay = subprocess.Popen(
        [sys.executable, "-m", "relay", "--port", str(relay_port), "--db", str(DEMO_DIR / "relay.db")],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
    )

    nodes = [Node(name, free_port(), relay_port) for name in ("a", "b", "c")]
    try:
        # Relay readiness: opening a TCP connection is enough.
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", relay_port), timeout=0.5):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("relay did not start")

        for node in nodes:
            node.write_config()
            node.start()
            node.api.session()
            node.api.create_identity()

        alice, bob, carol = nodes
        print(f"中继: ws://127.0.0.1:{relay_port}")
        for node in nodes:
            print(f"节点 {node.name.upper()}: {node.url()}")

        deadline = time.time() + 8
        network = {}
        while time.time() < deadline:
            network = alice.api.call("GET", "/api/network")
            if int(network.get("online_nodes", 0)) >= 3:
                break
            time.sleep(0.3)
        print(
            f"\n[0] 网络: {network.get('active_relays', 0)}/{network.get('configured_relays', 0)} 个中继在线"
            f" · {network.get('online_nodes', 0)} 个节点在线"
        )

        print("\n[1] A 发帖")
        posted = alice.api.call("POST", "/api/post", {"content": "A 的第一条帖子：这是去中心论坛演示。"})
        post_id = posted["event"]["id"]
        print(f"    id={post_id[:16]}… relayed={posted['relayed']}")

        print("[2] B 随机拉取")
        pulled = bob.api.call("POST", "/api/pull", {"limit": 20})
        print(f"    拉取 {pulled['fetched']} 条，新增 {pulled['added']} 条")

        print("[3] A 查看保活（估算）")
        keepalive = alice.api.call("GET", f"/api/keepalive?ids={post_id}")
        count = keepalive["counts"].get(post_id, 0)
        print(f"    {count} 个节点声明持有（仅供参考，可被伪造）")

        print("[4] B 回复 A 的帖子")
        reply = bob.api.call("POST", "/api/reply", {"parent_id": post_id, "content": "B 收到，这是回复。"})
        reply_id = reply["event"]["id"]
        print(f"    id={reply_id[:16]}… relayed={reply['relayed']}")

        print("[5] A 拉取并检查内嵌父帖")
        pulled = alice.api.call("POST", "/api/pull", {"limit": 20})
        feed = alice.api.call("GET", "/api/feed")
        reply_view = next((item for item in feed["events"] if item["id"] == reply_id), None)
        assert reply_view is not None, "A did not receive the reply"
        assert reply_view["parent"]["id"] == post_id
        print(f"    新增 {pulled['added']} 条，回复内嵌父帖正常")

        print("[6] A 删除自己的帖子")
        alice.api.call("POST", "/api/delete", {"id": post_id})
        print("    已广播墓碑")

        print("[7] B 清空缓存并重新拉取")
        refreshed = bob.api.call("POST", "/api/refresh", {"limit": 20})
        bob_feed = bob.api.call("GET", "/api/feed")
        assert not any(item["id"] == post_id for item in bob_feed["events"]), "B still shows the deleted post"
        bob_reply = next((item for item in bob_feed["events"] if item["id"] == reply_id), None)
        assert bob_reply is not None and bob_reply["parent"]["deleted"] is True
        print(f"    清空 {refreshed['cleared']} 条；帖子已消失，回复父帖标记为“已被删除”")

        print("[8] C 拉取，验证墓碑拒收")
        carol.api.call("POST", "/api/pull", {"limit": 20})
        carol_feed = carol.api.call("GET", "/api/feed")
        assert not any(item["id"] == post_id for item in carol_feed["events"]), "C accepted a tombstoned post"
        print(f"    C 本地 {len(carol_feed['events'])} 条，墓碑生效")

        print("\n演示通过：发帖 → 拉取 → 回复 → 删除 → 墓碑隐藏/拒收")
        print("浏览器打开上面任意节点链接即可继续操作；Ctrl+C 结束。")

        if args.exit_after > 0:
            time.sleep(args.exit_after)
        else:
            while True:
                time.sleep(1)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001 - demo should print a clear failure
        print(f"演示失败: {exc}", file=sys.stderr)
        return 1
    finally:
        for node in nodes:
            node.stop()
        if relay.poll() is None:
            relay.terminate()
            try:
                relay.wait(timeout=4)
            except subprocess.TimeoutExpired:
                relay.kill()


if __name__ == "__main__":
    raise SystemExit(main())
