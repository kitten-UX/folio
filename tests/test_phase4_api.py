from __future__ import annotations

import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "test-token-1234567890abcdef"


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class Client:
    def __init__(self, base: str, token: str = TOKEN) -> None:
        self.base = base
        self.token = token
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self.csrf = ""

    def request(self, method, path, body=None, csrf=None, origin=None, token=True):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("X-Forum-Token", self.token)
        if csrf is not None:
            request.add_header("X-CSRF-Token", csrf)
        if origin:
            request.add_header("Origin", origin)
        try:
            with self.opener.open(request, timeout=10) as response:
                raw = response.read()
                try:
                    return response.status, json.loads(raw or b"{}")
                except ValueError:
                    return response.status, {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw or b"{}")
            except ValueError:
                payload = {"raw": raw.decode("utf-8", "replace")}
            return exc.code, payload

    def session(self):
        status, data = self.request("POST", "/api/session")
        assert status == 200, data
        self.csrf = data["csrf"]


@pytest.fixture()
def api(tmp_path):
    home = tmp_path / "home"
    home.mkdir(parents=True)
    (home / "config.json").write_text(
        json.dumps({"relay_urls": ["ws://127.0.0.1:1"], "rebroadcast_per_sec": 50}),
        encoding="utf-8",
    )
    port = free_port()
    env = os.environ.copy()
    env["FORUM_HOME"] = str(home)
    env["FORUM_TOKEN"] = TOKEN
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "server.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    base = f"http://127.0.0.1:{port}"
    client = Client(base)
    deadline = time.time() + 30
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError("server exited: " + (proc.stderr.read() if proc.stderr else ""))
        try:
            status, _ = client.request("GET", "/api/status")
            if status in (200, 401):
                break
        except Exception:
            pass
        time.sleep(0.15)
    else:
        proc.terminate()
        try:
            _out, err = proc.communicate(timeout=3)
        except Exception:
            err = ""
        raise AssertionError("server did not start: " + (err or "")[-2000:])
    try:
        yield client, home
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def test_api_requires_token_csrf_and_loopback_origin(api):
    client, _home = api
    status, _ = client.request("GET", "/api/status", token=False)
    assert status == 401
    status, _ = client.request("GET", "/api/status", token=True)
    assert status == 200

    client.session()
    status, data = client.request("POST", "/api/identity", {"password": "password-123", "words": 12})
    assert status == 403 and "CSRF" in data["detail"]

    status, data = client.request(
        "POST",
        "/api/identity",
        {"password": "password-123", "words": 12},
        csrf=client.csrf,
        origin="http://evil.example",
    )
    assert status == 403


def test_api_identity_post_lock_unlock_and_no_secret_leak(api):
    client, home = api
    client.session()
    status, data = client.request(
        "POST", "/api/identity", {"password": "password-123", "words": 12}, csrf=client.csrf
    )
    assert status == 200, data
    assert len(data["mnemonic"].split()) == 12
    assert data["address"] and data["identicon"].startswith("<svg")
    mnemonic = data["mnemonic"]

    status, status_data = client.request("GET", "/api/status")
    assert status == 200
    assert status_data["locked"] is False
    assert mnemonic not in json.dumps(status_data)
    assert "seed" not in json.dumps(status_data).lower()

    status, posted = client.request(
        "POST", "/api/post", {"content": "hello from test"}, csrf=client.csrf
    )
    assert status == 200, posted
    event_id = posted["event"]["id"]

    status, feed = client.request("GET", "/api/feed")
    assert status == 200
    assert [item["id"] for item in feed["events"]] == [event_id]

    status, network = client.request("GET", "/api/network")
    assert status == 200
    assert network["configured_relays"] == 1
    assert network["active_relays"] == 0
    assert network["online_nodes"] == 0
    assert network["relays"][0]["online"] is False

    status, pinned = client.request(
        "POST", "/api/pin", {"id": event_id, "pinned": True}, csrf=client.csrf
    )
    assert status == 200
    status, pinned_feed = client.request("GET", "/api/pinned")
    assert len(pinned_feed["events"]) == 1

    status, _ = client.request("POST", "/api/lock", {}, csrf=client.csrf)
    assert status == 200
    status, data = client.request("POST", "/api/post", {"content": "blocked"}, csrf=client.csrf)
    assert status == 423

    status, data = client.request(
        "POST", "/api/unlock", {"password": "wrong-password"}, csrf=client.csrf
    )
    assert status == 401
    status, _ = client.request(
        "POST", "/api/unlock", {"password": "password-123"}, csrf=client.csrf
    )
    assert status == 200

    # The keystore on disk never contains the mnemonic or the password.
    keystore = (home / "keystore.json").read_text()
    assert mnemonic not in keystore
    assert "password-123" not in keystore
    assert oct((home / "keystore.json").stat().st_mode & 0o777) == "0o600"


def test_api_settings_and_static(api):
    client, _home = api
    client.session()
    client.request("POST", "/api/identity", {"password": "password-123", "words": 12}, csrf=client.csrf)

    status, settings = client.request(
        "POST",
        "/api/settings",
        {"cache_max_events": 12, "keywords": ["广告"], "relay_urls": ["ws://127.0.0.1:7700"]},
        csrf=client.csrf,
    )
    assert status == 200, settings
    assert settings["cache_max_events"] == 12
    assert settings["keywords"] == ["广告"]
    assert settings["ai_filter_api_key"] == ""

    status, settings = client.request(
        "POST",
        "/api/settings",
        {"ai_filter_api_key": "sk-secret", "ai_filter_enabled": True},
        csrf=client.csrf,
    )
    assert status == 200
    assert settings["ai_filter_api_key"] == "***"

    status, page = client.request("GET", "/", token=False)
    assert status == 200
    assert page == {}  # HTML is not JSON

    # Static assets are served and traversal is blocked.
    with urllib.request.urlopen(f"{client.base}/assets/app.css", timeout=5) as response:
        assert response.status == 200
        assert b"--md-primary" in response.read()
    with urllib.request.urlopen(f"{client.base}/", timeout=5) as response:
        html = response.read().decode()
    assert "折页" in html and "app.js" in html

    try:
        urllib.request.urlopen(f"{client.base}/assets/../app.py", timeout=5)
        raise AssertionError("traversal should fail")
    except urllib.error.HTTPError as exc:
        assert exc.code == 404
