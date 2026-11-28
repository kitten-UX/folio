#!/usr/bin/env python3
"""Upload this project to a Linux server over SSH.

Examples:
    python scripts/upload.py
    python scripts/upload.py --server 203.0.113.10 --key ~/.ssh/id_ed25519
    python scripts/upload.py --server example.com --user deploy --key ./keys/prod --remote-dir /srv/forum
    python scripts/upload.py --server 203.0.113.10 --key ~/.ssh/id_ed25519 --dry-run

The script only uses the system ``ssh`` and ``tar``; no Python packages are
required on either side.  It prompts for the server, user and key path when
they are not supplied.  Key paths may be absolute, ``~/...`` or relative to
the current directory (or this repository).
"""

from __future__ import annotations

import argparse
import io
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REMOTE_DIR = "~/forum-mvp"
DEFAULT_USER = "ubuntu"
DEFAULT_PORT = 8765

SKIP_DIRS = {
    ".git",
    ".venv",
    ".runtime",
    ".demo",
    ".pytest_cache",
    ".workbuddy",
    "__pycache__",
    "node_modules",
}
SKIP_SUFFIXES = {".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".log"}
SKIP_NAMES = {".DS_Store", ".env"}

HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")
USER_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def validate_host(value: str) -> str:
    host = value.strip()
    if not host or host.startswith("-") or not HOST_RE.fullmatch(host):
        raise ValueError("服务器地址格式不正确（只允许 IP / 域名 / IPv6）")
    return host


def validate_user(value: str) -> str:
    user = value.strip()
    if not user or user.startswith("-") or not USER_RE.fullmatch(user):
        raise ValueError("SSH 用户名格式不正确")
    return user


def guess_key_path() -> Path | None:
    """Find the common Lightsail key location if exactly one matches."""
    patterns = [
        "Downloads/LightsailDefaultKey*.pem",
        "下载/LightsailDefaultKey*.pem",
        "文档/LightsailDefaultKey*.pem",
        "Documents/LightsailDefaultKey*.pem",
        "LightsailDefaultKey*.pem",
    ]
    matches: list[Path] = []
    for pattern in patterns:
        matches.extend(sorted(Path.home().glob(pattern)))
    unique = {item.resolve() for item in matches if item.is_file()}
    return next(iter(unique)) if len(unique) == 1 else None


def resolve_key_path(value: str, cwd: Path | None = None) -> Path:
    """Resolve absolute, ~/... and relative SSH key paths."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("SSH 密钥路径不能为空")
    path = Path(raw).expanduser()
    base = Path(cwd) if cwd else Path.cwd()
    candidates: list[Path] = []
    if path.is_absolute():
        candidates.append(path)
    else:
        candidates.extend([base / path, ROOT / path, Path.home() / path])
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    # A common mistake is using the right file name with the wrong prefix;
    # try the same basename in the usual local folders before giving up.
    if path.name:
        for base in (
            Path.home(),
            Path.home() / "Downloads",
            Path.home() / "下载",
            Path.home() / "文档",
            Path.home() / "Documents",
            ROOT,
        ):
            candidate = base / path.name
            if candidate.is_file():
                return candidate.resolve()
    raise FileNotFoundError(
        f"找不到 SSH 密钥: {raw}\n"
        "提示：Lightsail 密钥通常在 ~/Downloads 或 ~/文档，"
        "可用 find \"$HOME\" -iname 'LightsailDefaultKey*.pem' 查找"
    )


def _skip(relative: Path) -> bool:
    if any(part in SKIP_DIRS for part in relative.parts):
        return True
    if relative.name in SKIP_NAMES:
        return True
    return relative.suffix in SKIP_SUFFIXES


# 中继服务端只依赖这几个文件；其余（Web/CLI/节点/Android/测试）都不要上传。
RELAY_BUNDLE_PREFIXES = ("relay/",)
RELAY_BUNDLE_FILES = (
    "core/__init__.py",
    "core/errors.py",
    "core/identity.py",
    "core/events.py",
)


def _relay_only(relative: Path) -> bool:
    parts = relative.as_posix()
    if parts in RELAY_BUNDLE_FILES:
        return True
    return any(parts.startswith(prefix) for prefix in RELAY_BUNDLE_PREFIXES)


def build_archive(root: Path = ROOT, relay_only: bool = False) -> tuple[bytes, int]:
    """Create a gzipped tar of the project, excluding local state.

    ``relay_only=True`` 仅打包中继服务端（relay/ + 事件校验所需的 core 模块），
    不包含桌面端的 Web/CLI/节点/测试代码。
    """
    buffer = io.BytesIO()
    count = 0
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=9) as archive:
        for path in sorted(root.rglob("*")):
            relative = path.relative_to(root)
            if _skip(relative) or path.is_symlink():
                continue
            if relay_only and not _relay_only(relative):
                continue
            archive.add(path, arcname=str(relative), recursive=False)
            count += 1
    return buffer.getvalue(), count


def remote_path_expr(path: str) -> str:
    """Shell expression for a remote path, expanding a leading ~/ safely."""
    value = (path or DEFAULT_REMOTE_DIR).strip()
    if value == "~":
        return '"$HOME"'
    if value.startswith("~/"):
        return '"$HOME"/' + shlex.quote(value[2:])
    return shlex.quote(value)


def remote_path_display(path: str) -> str:
    value = (path or DEFAULT_REMOTE_DIR).strip()
    if value == "~":
        return "~"
    if value.startswith("~/"):
        return "~/" + value[2:]
    return value


def ssh_base(key: Path, user: str, host: str, port: int) -> list[str]:
    return [
        "ssh",
        "-i",
        str(key),
        "-p",
        str(port),
        "-o",
        "BatchMode=yes",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "IdentitiesOnly=yes",
        f"{user}@{host}",
    ]


def remote_absolute(path: str, home: str) -> str:
    """Turn ~/x or a relative path into a concrete remote path for display."""
    value = (path or DEFAULT_REMOTE_DIR).strip()
    base = (home or "~").rstrip("/")
    if value == "~":
        return base
    if value.startswith("~/"):
        return f"{base}/{value[2:]}"
    if value.startswith("/"):
        return value
    return f"{base}/{value}"


def preflight(key: Path, user: str, host: str, port: int) -> dict:
    command = (
        'echo "HOME=$HOME"; '
        "command -v python3 >/dev/null 2>&1 || { echo 'MISSING_PYTHON' >&2; exit 2; }; "
        "command -v tar >/dev/null 2>&1 || { echo 'MISSING_TAR' >&2; exit 3; }; "
        'python3 -c "import ensurepip" >/dev/null 2>&1 || echo "MISSING_VENV"; '
        "python3 -V"
    )
    result = subprocess.run(
        ssh_base(key, user, host, port) + [command],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if "MISSING_PYTHON" in detail:
            raise RuntimeError("远端没有 python3；请先安装 Python 3.11+")
        if "MISSING_TAR" in detail:
            raise RuntimeError("远端没有 tar；请先安装 tar")
        raise RuntimeError(f"SSH/服务器检查失败: {detail or '未知错误'}")
    lines = [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]
    home = ""
    version = ""
    for line in lines:
        if line.startswith("HOME="):
            home = line.split("=", 1)[1]
        elif line.startswith("Python "):
            version = line
    if not version:
        version = lines[-1] if lines else ""
    return {"home": home or "~", "version": version, "missing_venv": "MISSING_VENV" in lines}


def upload(
    key: Path,
    user: str,
    host: str,
    port: int,
    remote_dir: str,
    archive: bytes,
) -> None:
    target = remote_path_expr(remote_dir)
    command = f"mkdir -p {target} && tar -xzf - -C {target}"
    result = subprocess.run(
        ssh_base(key, user, host, port) + [command],
        input=archive,
        capture_output=True,
        timeout=600,
    )
    if result.returncode != 0:
        detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise RuntimeError(f"上传失败: {detail or '未知错误'}")


def start_commands(
    key: Path,
    user: str,
    host: str,
    port: int,
    remote_dir: str,
    web_port: int = DEFAULT_PORT,
    home: str = "~",
) -> str:
    directory = remote_absolute(remote_dir, home)
    if directory.startswith("~/"):
        cd_target = '"$HOME"/' + shlex.quote(directory[2:])
    else:
        cd_target = shlex.quote(directory)
    runner = f"PORT={web_port} bash start.sh" if web_port != DEFAULT_PORT else "bash start.sh"
    ssh_prefix = f"ssh -i {shlex.quote(str(key))} -p {port} {user}@{host}"
    inner = f"cd {cd_target} && {runner}"
    return f"""\
路径：{user}@{host}:{directory}

启动（复制这一条）：
  {ssh_prefix} {shlex.quote(inner)}

或者先登录再启动：
  {ssh_prefix}
  cd {directory}
  {runner}

如果你确实需要 root（一般不需要）：
  {ssh_prefix}
  cd {directory}
  sudo -i
  cd {directory}
  {runner}

启动后日志会打印带 token 的 http://127.0.0.1:{web_port}/?token=... 链接。
服务只监听 127.0.0.1；要从本机浏览器访问，先建 SSH 隧道：
  ssh -i {shlex.quote(str(key))} -p {port} -L {web_port}:127.0.0.1:{web_port} {user}@{host}
"""


def relay_start_commands(
    key: Path,
    user: str,
    host: str,
    port: int,
    remote_dir: str,
    relay_port: int = 7700,
    protect_port: int = 7701,
    home: str = "~",
) -> str:
    directory = remote_absolute(remote_dir, home)
    if directory.startswith("~/"):
        cd_target = '"$HOME"/' + shlex.quote(directory[2:])
    else:
        cd_target = shlex.quote(directory)
    ssh_prefix = f"ssh -i {shlex.quote(str(key))} -p {port} {user}@{host}"
    inner = (
        f"cd {cd_target} && RELAY_PORT={relay_port} PROTECT_PORT={protect_port} "
        "bash relay/start.sh"
    )
    return f"""\
中继服务端路径：{user}@{host}:{directory}

启动（复制这一条）：
  {ssh_prefix} {shlex.quote(inner)}

或者先登录再启动：
  {ssh_prefix}
  cd {directory}
  RELAY_PORT={relay_port} PROTECT_PORT={protect_port} bash relay/start.sh

启动后监听 ws://0.0.0.0:{relay_port}（中继 WS）和 0.0.0.0:{protect_port}（POST /protect）。
客户端填 ws://{host}:{relay_port}；请确认云防火墙/ufw 已放行这两个 TCP 端口。

重跑上传会覆盖代码；中继数据库 relay.db 不在上传包里，不会被清空。
首次上传或旧库缺列时，中继会自动重建 presence/holders 等临时表。
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="上传论坛项目到 Linux 服务器（SSH）")
    parser.add_argument("--server", help="服务器 IP 或域名")
    parser.add_argument("--user", help="SSH 用户（默认 ubuntu；Amazon Linux 用 ec2-user）")
    parser.add_argument("--key", help="SSH 私钥路径（绝对、~/ 或相对路径）")
    parser.add_argument("--port", type=int, default=22, help="SSH 端口，默认 22")
    parser.add_argument("--remote-dir", default=DEFAULT_REMOTE_DIR, help="远程目录，默认 ~/forum-mvp")
    parser.add_argument("--web-port", type=int, default=DEFAULT_PORT, help="启动命令里的 Web 端口")
    parser.add_argument("--relay-port", type=int, default=7700, help="上传后检查的中继 TCP 端口")
    parser.add_argument("--protect-port", type=int, default=7701, help="中继 /protect HTTP 端口")
    parser.add_argument(
        "--relay-only",
        action="store_true",
        help="只上传中继服务端（relay/ + core 事件校验模块），不含桌面端代码",
    )
    parser.add_argument("--skip-relay-check", action="store_true", help="上传后不检查中继连通性")
    parser.add_argument("--dry-run", action="store_true", help="只打包并打印命令，不连接服务器")
    args = parser.parse_args(argv)

    try:
        server = validate_host(args.server or input("服务器 IP/域名: "))
        if args.user:
            user = validate_user(args.user)
        elif sys.stdin.isatty():
            user = validate_user(input("SSH 用户 [ubuntu]: ").strip() or DEFAULT_USER)
        else:
            user = DEFAULT_USER
        if args.key:
            key_raw = args.key
        else:
            guessed = guess_key_path()
            suffix = f" [{guessed}]" if guessed else ""
            key_raw = input(f"SSH 私钥路径（绝对或相对）{suffix}: ").strip()
            if not key_raw and guessed:
                key_raw = str(guessed)
        key = resolve_key_path(key_raw)
        if not 1 <= args.port <= 65535:
            raise ValueError("SSH 端口必须在 1-65535 之间")
        if not 1 <= args.web_port <= 65535:
            raise ValueError("Web 端口必须在 1-65535 之间")
        remote_dir = args.remote_dir.strip() or DEFAULT_REMOTE_DIR

        archive, count = build_archive(relay_only=args.relay_only)
        mode = key.stat().st_mode & 0o777
        print(f"项目: {ROOT}{'（仅中继服务端）' if args.relay_only else ''}")
        print(f"文件: {count} 个，压缩后 {len(archive) / 1024:.1f} KB")
        print(f"服务器: {user}@{server}:{args.port}")
        print(f"远程目录: {remote_path_display(remote_dir)}")
        print(f"SSH 密钥: {key}")
        if mode & 0o077:
            print(f"警告: 密钥权限是 {oct(mode)}，SSH 可能拒绝；建议 chmod 600", file=sys.stderr)

        if args.dry_run:
            print("\n[dry-run] 未上传。将执行的启动命令：\n")
            if args.relay_only:
                print(relay_start_commands(key, user, server, args.port, remote_dir, args.relay_port, args.protect_port, "~"))
            else:
                print(start_commands(key, user, server, args.port, remote_dir, args.web_port, "~"))
            return 0

        if shutil.which("ssh") is None:
            raise RuntimeError("本机没有 ssh 命令")
        print("\n检查远端 Python/tar/venv…")
        info = preflight(key, user, server, args.port)
        version = info["version"]
        match = re.search(r"Python\s+(\d+)\.(\d+)", version)
        if not match or tuple(int(part) for part in match.groups()) < (3, 11):
            raise RuntimeError(f"远端需要 Python 3.11+，检测到: {version or '未知'}")
        if info["missing_venv"]:
            raise RuntimeError(
                "远端缺少 python3-venv；Ubuntu 先执行: sudo apt install -y python3-venv"
            )
        home = info["home"]
        print(f"远端可用: {version}，HOME={home}")
        print("上传中…")
        upload(key, user, server, args.port, remote_dir, archive)
        print("上传完成。")
        if not args.skip_relay_check:
            print(f"检查中继 {server}:{args.relay_port} …")
            try:
                with socket.create_connection((server, args.relay_port), timeout=6):
                    print(f"中继 TCP 可达: ws://{server}:{args.relay_port}")
            except OSError as exc:
                print(f"中继 TCP 不可达: {exc}")
                print("如果中继尚未启动，先启动它；否则检查 Lightsail/ufw 防火墙是否放行该端口。")
                print(f"  复测: python scripts/check_relay.py {server} {args.relay_port}")
        if args.relay_only:
            print(relay_start_commands(key, user, server, args.port, remote_dir, args.relay_port, args.protect_port, home))
        else:
            print(start_commands(key, user, server, args.port, remote_dir, args.web_port, home))
        return 0
    except (ValueError, FileNotFoundError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except EOFError:
        print("错误: 缺少参数；请传 --server、--key，或在交互终端运行。", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
