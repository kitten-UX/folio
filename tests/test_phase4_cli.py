from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from core.identity import address_from_pubkey
from core.mnemonic import generate_mnemonic, mnemonic_to_entropy, derive_seed
from nacl.signing import SigningKey

ROOT = Path(__file__).resolve().parents[1]


def run_cli(home: Path, args: list[str], stdin: str = "") -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["FORUM_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "cli", *args],
        input=stdin,
        text=True,
        capture_output=True,
        cwd=str(ROOT),
        env=env,
        timeout=180,
    )


def test_cli_identity_post_pin_delete(tmp_path):
    home = tmp_path / "cli"
    # Isolate this node from the public relay BEFORE creating the identity:
    # the live subscription would otherwise ingest real posts from the
    # network into the test cache during init.
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps({"relay_urls": ["ws://127.0.0.1:9"]}), encoding="utf-8"
    )
    result = run_cli(home, ["init", "--password-stdin"], "password-123\n")
    assert result.returncode == 0, result.stderr
    assert "地址:" in result.stdout
    address = re.search(r"地址: (\S+)", result.stdout).group(1)
    mnemonic = re.search(r"助记词.*?\n([^\n]+)", result.stdout, re.S).group(1).strip()
    assert len(mnemonic.split()) == 12

    result = run_cli(home, ["status", "--json"])
    assert result.returncode == 0, result.stderr
    status = json.loads(result.stdout)
    assert status["identity"]["address"] == address
    assert status["locked"] is True

    result = run_cli(home, ["post", "hello cli", "--password-stdin"], "password-123\n")
    assert result.returncode == 0, result.stderr
    assert "已发布" in result.stdout

    result = run_cli(home, ["feed", "--json"])
    events = json.loads(result.stdout)
    assert len(events) == 1
    event_id = events[0]["id"]
    assert events[0]["content"] == "hello cli"

    result = run_cli(home, ["pin", event_id])
    assert result.returncode == 0, result.stderr
    assert "已收藏" in result.stdout

    result = run_cli(home, ["status", "--json"])
    assert json.loads(result.stdout)["cache"]["pinned_events"] == 1

    result = run_cli(home, ["delete", event_id, "--password-stdin"], "password-123\n")
    assert result.returncode == 0, result.stderr
    result = run_cli(home, ["feed", "--json"])
    assert json.loads(result.stdout) == []

    keystore = (home / "keystore.json").read_text()
    assert mnemonic not in keystore
    assert "password-123" not in keystore


def test_cli_keygen_and_import(tmp_path):
    home = tmp_path / "vanity"
    result = run_cli(
        home,
        ["keygen", "--suffix", "a", "--max-seconds", "20", "--print-mnemonic", "--password-stdin"],
        "password-123\n",
    )
    assert result.returncode == 0, result.stderr
    address = re.search(r"地址: (\S+)", result.stdout).group(1)
    assert address.endswith("a")
    mnemonic = re.search(r"助记词.*?\n([^\n]+)", result.stdout, re.S).group(1).strip()
    assert len(mnemonic.split()) == 12

    recovered = SigningKey(derive_seed(mnemonic_to_entropy(mnemonic)))
    assert address_from_pubkey(bytes(recovered.verify_key)) == address

    other = tmp_path / "imported"
    mnemonic2, _entropy = generate_mnemonic(12)
    result = run_cli(
        other,
        ["import", "--mnemonic-stdin", "--password-stdin"],
        mnemonic2 + "\npassword-123\n",
    )
    assert result.returncode == 0, result.stderr
    imported_address = re.search(r"地址: (\S+)", result.stdout).group(1)
    expected_key = SigningKey(derive_seed(mnemonic_to_entropy(mnemonic2)))
    assert imported_address == address_from_pubkey(bytes(expected_key.verify_key))


def test_cli_rejects_bad_password_and_missing_identity(tmp_path):
    result = run_cli(tmp_path / "empty", ["post", "x", "--password-stdin"], "password-123\n")
    assert result.returncode != 0
    assert "错误" in result.stderr

    home = tmp_path / "bad"
    assert run_cli(home, ["init", "--password-stdin"], "password-123\n").returncode == 0
    result = run_cli(home, ["post", "x", "--password-stdin"], "wrong-password\n")
    assert result.returncode != 0
    assert "密码" in result.stderr or "password" in result.stderr.lower()


def test_cli_default_is_interactive_with_slash_commands(tmp_path):
    result = run_cli(tmp_path / "interactive", [], "/help\n/quit\n")
    assert result.returncode == 0, result.stderr
    assert "交互模式" in result.stdout
    assert "/post" in result.stdout
    assert "再见" in result.stdout


def test_cli_help_mentions_service_flag(tmp_path):
    result = run_cli(tmp_path / "help", ["--help"])
    assert result.returncode == 0
    assert "--serve" in result.stdout
    assert "交互 CLI" in result.stdout
