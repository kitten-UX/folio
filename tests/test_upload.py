from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts import upload

ROOT = Path(__file__).resolve().parents[1]


def test_resolve_key_path_absolute_relative_and_home(tmp_path, monkeypatch):
    key = tmp_path / "id_ed25519"
    key.write_text("fake-key")
    os.chmod(key, 0o600)

    assert upload.resolve_key_path(str(key)) == key.resolve()
    monkeypatch.chdir(tmp_path)
    assert upload.resolve_key_path("id_ed25519") == key.resolve()
    assert upload.resolve_key_path("./id_ed25519") == key.resolve()

    with pytest.raises(FileNotFoundError):
        upload.resolve_key_path("missing-key")


def test_archive_excludes_local_state_and_keeps_sources(tmp_path):
    (tmp_path / "README.md").write_text("hello")
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "node.py").write_text("x = 1\n")
    (tmp_path / ".runtime").mkdir()
    (tmp_path / ".runtime" / "py.bin").write_text("junk")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_text("junk")
    (tmp_path / "forum.db").write_text("junk")

    data, count = upload.build_archive(tmp_path)
    assert count >= 3
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        names = archive.getnames()
    assert "README.md" in names
    assert "core/node.py" in names
    assert not any(".runtime" in name for name in names)
    assert not any("__pycache__" in name for name in names)
    assert "forum.db" not in names


def test_remote_paths_and_start_commands():
    assert upload.remote_path_expr("~/my forum") == '"$HOME"/\'my forum\''
    assert upload.remote_path_expr("/srv/forum") == "/srv/forum"
    assert upload.remote_path_expr("/srv/my forum") == "'/srv/my forum'"
    assert upload.remote_absolute("~/forum-mvp", "/home/ubuntu") == "/home/ubuntu/forum-mvp"
    assert upload.remote_absolute("/srv/forum", "/home/ubuntu") == "/srv/forum"

    text = upload.start_commands(
        Path("/tmp/key"), "deploy", "example.com", 2222, "~/forum-mvp", 8765, "/home/deploy"
    )
    assert "cd /home/deploy/forum-mvp" in text
    assert "bash start.sh" in text
    assert "sudo -i" in text
    assert "ssh -i /tmp/key -p 2222 deploy@example.com" in text
    assert "127.0.0.1" in text


def test_guess_lightsail_key(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    key = downloads / "LightsailDefaultKey-ap-southeast-1.pem"
    key.write_text("fake")
    assert upload.guess_key_path() == key.resolve()


def test_upload_dry_run_prints_commands(tmp_path):
    key = tmp_path / "key"
    key.write_text("fake")
    os.chmod(key, 0o600)
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "upload.py"),
            "--server",
            "127.0.0.1",
            "--user",
            "root",
            "--key",
            str(key),
            "--dry-run",
        ],
        cwd=str(tmp_path),
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "dry-run" in result.stdout
    assert "cd ~/forum-mvp" in result.stdout
    assert "bash start.sh" in result.stdout
    assert "SSH 隧道" in result.stdout
    assert "127.0.0.1" in result.stdout


def test_dry_run_supports_relative_key_path(tmp_path):
    key = tmp_path / "id"
    key.write_text("fake")
    os.chmod(key, 0o600)
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "upload.py"),
            "--server",
            "127.0.0.1",
            "--user",
            "root",
            "--key",
            "id",
            "--remote-dir",
            "/srv/forum",
            "--dry-run",
        ],
        cwd=str(tmp_path),
        text=True,
        capture_output=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "cd /srv/forum" in result.stdout
