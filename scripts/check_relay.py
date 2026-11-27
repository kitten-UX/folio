#!/usr/bin/env python3
"""Check whether a public relay port is reachable and speaks WebSocket.

    python scripts/check_relay.py 56.10.14.116 7700

Only the Python standard library is used.  Run this from the machine that
will use the relay (your laptop), not from the relay itself.
"""

from __future__ import annotations

import argparse
import base64
import os
import socket
import sys


def tcp_check(host: str, port: int, timeout: float = 6.0) -> tuple[bool, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, ""
    except OSError as exc:
        return False, str(exc)


def websocket_check(host: str, port: int, timeout: float = 6.0) -> tuple[bool, str]:
    key = base64.b64encode(os.urandom(16)).decode()
    request = (
        f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\n"
        "Upgrade: websocket\r\nConnection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(request.encode("ascii"))
            data = sock.recv(512).decode("latin-1", "replace")
        first = data.splitlines()[0] if data else "(no response)"
        return " 101 " in f" {first} ", first
    except OSError as exc:
        return False, str(exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="check relay TCP/WebSocket connectivity")
    parser.add_argument("host", nargs="?", default="56.10.14.116")
    parser.add_argument("port", nargs="?", type=int, default=7700)
    parser.add_argument("--timeout", type=float, default=6.0)
    args = parser.parse_args(argv)

    print(f"检查 {args.host}:{args.port} …")
    ok, error = tcp_check(args.host, args.port, args.timeout)
    if not ok:
        print(f"TCP 不可达: {error}")
        print()
        print("按顺序检查：")
        print("1) 中继是否在服务器上运行：")
        print("   sudo ss -ltnp | grep :7700")
        print("   python -m relay --public --port 7700 --db ~/forum-relay.db --public-ip <公网IP>")
        print("2) Ubuntu 本机防火墙：")
        print("   sudo ufw status")
        print("   sudo ufw allow 7700/tcp")
        print("3) 云厂商安全组（Lightsail：Networking → IPv4 Firewall）：")
        print("   添加 Custom TCP 7700，来源 0.0.0.0/0")
        print("4) 云服务器是否有公网 IP/NAT，端口是否被运营商/安全组拦截")
        return 1

    print("TCP 可达。继续 WebSocket 握手…")
    ws_ok, detail = websocket_check(args.host, args.port, args.timeout)
    if ws_ok:
        print(f"WebSocket 正常: {detail}")
        print(f"客户端中继地址: ws://{args.host}:{args.port}")
        return 0
    print(f"端口开放，但不像 WebSocket 中继: {detail}")
    print("确认这个端口启动的是 python -m relay，而不是别的 HTTP 服务。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
