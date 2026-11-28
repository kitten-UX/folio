"""Command line interface.  All state lives in ``core``; this is a thin shell."""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from urllib.parse import quote

from core.config import Paths
from core.errors import ForumError
from core.node import ForumNode
from core.vanity import benchmark, estimate_seconds


def _read_password(args, confirm: bool = False) -> str:
    if getattr(args, "password_stdin", False):
        line = sys.stdin.readline().rstrip("\n")
        if not line:
            raise SystemExit("stdin 中没有密码")
        return line
    if not sys.stdin.isatty():
        raise SystemExit("非交互环境请使用 --password-stdin")
    password = getpass.getpass("密码: ")
    if confirm and getpass.getpass("再次输入: ") != password:
        raise SystemExit("两次密码不一致")
    return password


def _home_for(args):
    account = getattr(args, "account", None)
    if account:
        return Paths(getattr(args, "home", None)).home / "accounts" / account
    return getattr(args, "home", None)


def _node(args) -> ForumNode:
    return ForumNode(home=_home_for(args))


def _print_identity(meta: dict, show_mnemonic: bool) -> None:
    print(f"地址: {meta['address']}")
    print(f"指纹: {meta['fingerprint']}")
    if meta.get("vanity_attempts"):
        print(f"靓号: {meta['vanity_attempts']} 次尝试，用时 {meta['vanity_elapsed']}s")
    if show_mnemonic and meta.get("mnemonic"):
        print("\n助记词（只显示这一次，请离线抄写；不要发到任何聊天工具）:")
        print(meta["mnemonic"])
        print()


def cmd_init(args) -> int:
    node = _node(args)
    try:
        password = _read_password(args, confirm=True)
        meta = node.create_identity(password=password, words=args.words)
        _print_identity(meta, show_mnemonic=not args.hide_mnemonic)
        print(f"数据目录: {node.paths.home}")
        return 0
    finally:
        node.close()


def cmd_keygen(args) -> int:
    node = _node(args)
    try:
        if node.identity():
            print("该数据目录已有身份，先备份/移走 keystore.json", file=sys.stderr)
            return 2
        per_attempt = benchmark(32)
        expected = estimate_seconds(args.suffix, per_attempt)
        print(
            f"后缀 {args.suffix!r}: 预计需要约 {expected:.1f}s（1/32^{len(args.suffix)} 概率，"
            f"上限 {args.max_seconds}s）",
            flush=True,
        )

        def progress(attempts: int, elapsed: float) -> None:
            print(f"  已尝试 {attempts} 次，{elapsed:.1f}s", file=sys.stderr, flush=True)

        password = _read_password(args, confirm=True)
        meta = node.create_identity(
            password=password,
            words=args.words,
            vanity_suffix=args.suffix,
            max_seconds=args.max_seconds,
            progress=progress,
        )
        _print_identity(meta, show_mnemonic=args.print_mnemonic)
        if not args.print_mnemonic:
            print("助记词未输出（保护）。需要备份请加 --print-mnemonic。")
        return 0
    finally:
        node.close()


def cmd_import(args) -> int:
    node = _node(args)
    try:
        if args.mnemonic_stdin:
            mnemonic = sys.stdin.readline().strip()
        else:
            mnemonic = input("助记词: ").strip()
        password = _read_password(args, confirm=True)
        meta = node.import_identity(mnemonic, password)
        _print_identity(meta, show_mnemonic=False)
        print("已导入并解锁。")
        return 0
    finally:
        node.close()


def _content(args) -> str:
    if args.text == "-":
        data = sys.stdin.read()
        return data[:20000]
    return args.text


def cmd_post(args) -> int:
    node = _node(args)
    try:
        node.unlock(_read_password(args))
        result = node.post(_content(args), getattr(args, "title", "") or "")
        event = result["event"]
        print(f"已发布 {event['id']}")
        print(f"转播: {'成功' if result['relayed'] else '已排队/中继离线'}")
        return 0
    finally:
        node.close()


def cmd_reply(args) -> int:
    node = _node(args)
    try:
        node.unlock(_read_password(args))
        result = node.reply(args.parent_id, _content(args))
        print(f"已回复 {result['event']['id']}")
        return 0
    finally:
        node.close()


def cmd_delete(args) -> int:
    node = _node(args)
    try:
        node.unlock(_read_password(args))
        result = node.delete(args.event_id)
        print(f"已发布墓碑 {result['event']['id']} -> {args.event_id}")
        return 0
    finally:
        node.close()


def cmd_pull(args) -> int:
    node = _node(args)
    try:
        result = node.pull(args.n)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        node.close()


def cmd_refresh(args) -> int:
    node = _node(args)
    try:
        print(json.dumps(node.refresh(args.n), ensure_ascii=False, indent=2))
        return 0
    finally:
        node.close()


def cmd_pin(args) -> int:
    node = _node(args)
    try:
        ok = node.pin(args.event_id) if not args.off else node.unpin(args.event_id)
        print("已收藏" if ok and not args.off else ("已取消收藏" if ok else "本地没有该事件"))
        return 0 if ok else 1
    finally:
        node.close()


def cmd_status(args) -> int:
    node = _node(args)
    try:
        status = node.status()
        status["network"] = node.network_status()
        if args.json:
            print(json.dumps(status, ensure_ascii=False, indent=2))
            return 0
        identity = status["identity"]
        if identity:
            print(f"地址: {identity['address']}")
            print(f"指纹: {identity['fingerprint']}")
            print(f"状态: {'已锁定' if status['locked'] else '已解锁'}")
        else:
            print("尚未创建身份")
        cache = status["cache"]
        print(
            f"缓存: {cache['cache_events']} 条 / {cache['cache_bytes'] / 1024:.1f} KB"
            f"（上限 {cache['cache_max_events']} 条 / {cache['cache_max_mb']} MB）"
        )
        print(f"收藏: {cache['pinned_events']} 条；墓碑: {cache['tombstones']} 个")
        print(f"中继: {', '.join(status['settings']['relay_urls']) or '未配置'}")
        network = status["network"]
        print(
            f"网络: {network['active_relays']}/{network['configured_relays']} 个中继在线"
            f" · {network['online_nodes']} 个节点在线（近 {network['window_seconds']}s 心跳，估算）"
        )
        if status["filter_list_errors"]:
            print("过滤列表错误: " + "; ".join(status["filter_list_errors"]))
        return 0
    finally:
        node.close()


def cmd_network(args) -> int:
    node = _node(args)
    try:
        result = node.network_status()
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        print(
            f"{result['active_relays']}/{result['configured_relays']} 个中继在线"
            f" · {result['online_nodes']} 个节点在线"
        )
        print(f"统计窗口: 近 {result['window_seconds']} 秒")
        for relay in result["relays"]:
            if relay["online"]:
                print(
                    f"  ● {relay['url']}  {relay['active_nodes']} 节点"
                    f" / {relay['events']} 事件 / {relay['latency_ms']}ms"
                )
            else:
                print(f"  ○ {relay['url']}  离线: {relay['error']}")
        if result.get("known_relays"):
            print("已知中继: " + ", ".join(result["known_relays"]))
        print(f"说明: {result['note']}")
        return 0
    finally:
        node.close()


def cmd_discover(args) -> int:
    node = _node(args)
    try:
        urls = node.discover_relays()
        print(json.dumps({"relays": urls}, ensure_ascii=False, indent=2))
        return 0
    finally:
        node.close()


def cmd_feed(args) -> int:
    node = _node(args)
    try:
        events = node.feed(args.limit)
        if args.json:
            print(json.dumps(events, ensure_ascii=False, indent=2))
            return 0
        for event in events:
            kind = "回复" if event["kind"] == 2 else "帖子"
            mark = "★" if event["pinned"] else ("我" if event["own"] else "")
            stamp = time.strftime("%m-%d %H:%M", time.localtime(event["created_at"]))
            print(f"[{kind}] {event['fingerprint']} {mark} {stamp} {event['id'][:12]}")
            print(f"  {event['content'][:200]}")
            if event["parent"]:
                parent = event["parent"]
                print(f"  ↳ 父帖{'（已删除）' if parent['deleted'] else ''}: {parent['content'][:120]}")
        if not events:
            print("本地没有内容，试试 forum pull")
        return 0
    finally:
        node.close()


def cmd_keepalive(args) -> int:
    node = _node(args)
    try:
        ids = args.ids or None
        result = node.keepalive(ids)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        node.close()


def cmd_follow(args) -> int:
    node = _node(args)
    try:
        node.follow_address(args.address)
        print(f"已关注 {args.address}")
        return 0
    finally:
        node.close()


def cmd_settings(args) -> int:
    node = _node(args)
    try:
        patch: dict = {}
        if args.cache_events is not None:
            patch["cache_max_events"] = args.cache_events
        if args.cache_mb is not None:
            patch["cache_max_mb"] = args.cache_mb
        if args.relay:
            patch["relay_urls"] = args.relay
        if args.timeout is not None:
            patch["vault_timeout"] = args.timeout
        if args.keyword:
            patch["keywords"] = node.settings.keywords + args.keyword
        if args.block:
            patch["blacklist"] = node.settings.blacklist + args.block
        if patch:
            if "blacklist" in patch:
                from core.identity import pubkey_from_address

                cleaned = []
                for value in patch["blacklist"]:
                    text = value.strip()
                    if len(text) == 52:
                        text = pubkey_from_address(text).hex()
                    cleaned.append(text)
                patch["blacklist"] = cleaned
            node.update_settings(patch)
        print(json.dumps(node.public_settings(), ensure_ascii=False, indent=2))
        return 0
    finally:
        node.close()


def _run_web(home, port: int, listen: str = "") -> int:
    import uvicorn

    from server.app import create_app

    paths = Paths(home).ensure()
    app = create_app(paths.home)
    token = app.state.token
    host = "127.0.0.1"
    url = f"http://{host}:{port}/?token={quote(token)}"
    print("本地论坛已启动（只监听 127.0.0.1）")
    print(f"打开: {url}")
    if listen:
        host_part, _, port_part = listen.rpartition(":")
        listen_host = host_part or "0.0.0.0"
        listen_port = int(port_part) if port_part else 7800
        from core.config import load_settings, save_settings

        from .node import ForumNode

        node = ForumNode(home=paths.home)
        node.update_settings({"listen_host": listen_host, "listen_port": listen_port})
        save_settings(node.paths, node.settings)
        node.sync.update(node.settings)
        if node.sync.listener:
            print(f"节点直连交换已开启: ws://0.0.0.0:{node.sync.listener.port}（节点间直接同步数据）")
            node.sync.announce_address()
        node.close()
    print("令牌只在本机有效；下面只输出服务日志，Ctrl+C 停止。")
    uvicorn.run(app, host=host, port=port, log_level="info", access_log=False)
    return 0


def cmd_serve(args) -> int:
    return _run_web(_home_for(args), args.port, getattr(args, "listen", ""))


INTERACTIVE_COMMANDS = [
    "/help", "/init", "/import", "/unlock", "/lock", "/post", "/reply", "/delete",
    "/pull", "/refresh", "/feed", "/pin", "/unpin", "/status", "/network",
    "/keepalive", "/follow", "/settings", "/serve", "/quit", "/discover",
]

INTERACTIVE_HELP = """\
交互命令（输入 / 后按 Tab 可补全）:
  /init [12|24] [靓号后缀]   创建身份并显示一次助记词
  /import                    用助记词恢复身份
  /unlock | /lock            解锁 / 锁定
  /post <标题> | <正文>      发主帖（标题 30 字以内）
  /reply <事件id> <文字>     回复
  /delete <事件id>           删除自己的帖子
  /pull [条数]               随机拉取
  /refresh [条数]            清空缓存后重新拉取
  /feed [条数]               查看本地时间线
  /pin <事件id> | /unpin <事件id>
  /status                    身份、缓存、网络
  /network                   可服务中继与在线节点数
  /discover                  向当前中继发现其他中继并保存到本地
  /keepalive [事件id...]     保活估算
  /follow <地址>             关注
  /settings [键 值]          查看/修改设置
  /serve [端口]              关闭 CLI，启动 Web 服务并只输出日志
  /help | /quit
"""


def _setup_completion() -> None:
    if not sys.stdin.isatty():
        return
    try:
        import readline
    except ImportError:
        return

    def completer(text: str, state: int):
        if not text.startswith("/"):
            return None
        options = [item for item in INTERACTIVE_COMMANDS if item.startswith(text)]
        return options[state] if state < len(options) else None

    readline.set_completer(completer)
    readline.parse_and_bind("tab: complete")


def _interactive_password(confirm: bool = False) -> str:
    if not sys.stdin.isatty():
        raise ForumError("当前不是交互终端；请改用一次性命令（支持 --password-stdin）")
    password = getpass.getpass("密码: ")
    if confirm and getpass.getpass("再次输入: ") != password:
        raise ForumError("两次密码不一致")
    return password


def _ensure_unlocked(node: ForumNode) -> None:
    if not node.identity():
        raise ForumError("尚未创建身份，请先 /init 或 /import")
    if not node.is_locked():
        return
    if not sys.stdin.isatty():
        raise ForumError("身份已锁定；请先 /unlock")
    node.unlock(getpass.getpass("密码: "))


def _print_network(result: dict) -> None:
    print(
        f"{result['active_relays']}/{result['configured_relays']} 个中继在线"
        f" · {result['online_nodes']} 个节点在线（近 {result['window_seconds']}s 心跳）"
    )
    for relay in result["relays"]:
        if relay["online"]:
            print(
                f"  ● {relay['url']}  {relay['active_nodes']} 节点"
                f" / {relay['events']} 事件 / {relay['latency_ms']}ms"
            )
        else:
            print(f"  ○ {relay['url']}  离线: {relay['error']}")
    print(f"  说明: {result['note']}")


def _print_feed(node: ForumNode, limit: int) -> None:
    events = node.feed(limit)
    for event in events:
        kind = "回复" if event["kind"] == 2 else "帖子"
        mark = "★" if event["pinned"] else ("我" if event["own"] else "")
        stamp = time.strftime("%m-%d %H:%M", time.localtime(event["created_at"]))
        print(f"[{kind}] {event['fingerprint']} {mark} {stamp} {event['id'][:12]}")
        if event.get("title"):
            print(f"  # {event['title']}")
        print(f"  {event['content'][:200]}")
        if event["parent"]:
            parent = event["parent"]
            print(f"  ↳ 父帖{'（已删除）' if parent['deleted'] else ''}: {parent['content'][:120]}")
    if not events:
        print("本地没有内容，试试 /pull")


def _print_status(node: ForumNode) -> None:
    status = node.status()
    identity = status["identity"]
    if identity:
        print(f"地址: {identity['address']}")
        print(f"指纹: {identity['fingerprint']}")
        print(f"状态: {'已锁定' if status['locked'] else '已解锁'}")
    else:
        print("尚未创建身份，用 /init 或 /import")
    cache = status["cache"]
    print(
        f"缓存: {cache['cache_events']} 条 / {cache['cache_bytes'] / 1024:.1f} KB"
        f"（上限 {cache['cache_max_events']} 条 / {cache['cache_max_mb']} MB）"
    )
    print(f"收藏: {cache['pinned_events']} 条；墓碑: {cache['tombstones']} 个")
    _print_network(node.network_status())


def _interactive_command(node: ForumNode, name: str, rest: str) -> str:
    """Run one slash command.  Returns '', 'quit' or 'serve:<port>'."""
    if name in ("quit", "exit", "q"):
        return "quit"
    if name in ("help", "?"):
        print(INTERACTIVE_HELP)
        return ""
    if name == "init":
        if node.identity():
            print("该数据目录已有身份。")
            return ""
        parts = rest.split()
        words = int(parts[0]) if parts and parts[0] in ("12", "24") else 12
        suffix = parts[1] if len(parts) > 1 else ""
        password = _interactive_password(confirm=True)
        meta = node.create_identity(password, words=words, vanity_suffix=suffix)
        _print_identity(meta, show_mnemonic=True)
        return ""
    if name == "import":
        if node.identity():
            print("该数据目录已有身份。")
            return ""
        mnemonic = input("助记词: ").strip()
        password = _interactive_password(confirm=True)
        meta = node.import_identity(mnemonic, password)
        _print_identity(meta, show_mnemonic=False)
        return ""
    if name == "unlock":
        node.unlock(getpass.getpass("密码: "))
        print("已解锁。")
        return ""
    if name == "lock":
        node.lock()
        print("已锁定。")
        return ""
    if name == "post":
        if not rest:
            print("用法: /post <标题> | <正文>")
            return ""
        _ensure_unlocked(node)
        title, _, body = rest.partition("|")
        if body.strip():
            result = node.post(body.strip(), title.strip())
        else:
            result = node.post(rest)
        print(f"已发布 {result['event']['id']}")
        print(f"转播: {'成功' if result['relayed'] else '已排队/中继离线'}")
        return ""
    if name == "reply":
        parent_id, _, text = rest.partition(" ")
        if not parent_id or not text:
            print("用法: /reply <事件id> <文字>")
            return ""
        _ensure_unlocked(node)
        result = node.reply(parent_id, text)
        print(f"已回复 {result['event']['id']}")
        return ""
    if name == "delete":
        if not rest:
            print("用法: /delete <事件id>")
            return ""
        _ensure_unlocked(node)
        result = node.delete(rest)
        print(f"已发布墓碑 {result['event']['id']} -> {rest}")
        return ""
    if name == "pull":
        n = int(rest) if rest.isdigit() else 20
        print(json.dumps(node.pull(n), ensure_ascii=False, indent=2))
        return ""
    if name == "refresh":
        n = int(rest) if rest.isdigit() else 20
        print(json.dumps(node.refresh(n), ensure_ascii=False, indent=2))
        return ""
    if name == "feed":
        _print_feed(node, int(rest) if rest.isdigit() else 20)
        return ""
    if name in ("pin", "unpin"):
        if not rest:
            print(f"用法: /{name} <事件id>")
            return ""
        ok = node.pin(rest) if name == "pin" else node.unpin(rest)
        print("已收藏" if ok and name == "pin" else ("已取消收藏" if ok else "本地没有该事件"))
        return ""
    if name == "status":
        _print_status(node)
        return ""
    if name == "network":
        _print_network(node.network_status())
        return ""
    if name == "discover":
        print(json.dumps({"relays": node.discover_relays()}, ensure_ascii=False, indent=2))
        return ""
    if name == "keepalive":
        ids = rest.split() if rest else None
        print(json.dumps(node.keepalive(ids), ensure_ascii=False, indent=2))
        return ""
    if name == "follow":
        if not rest:
            print("用法: /follow <地址>")
            return ""
        node.follow_address(rest)
        print(f"已关注 {rest}")
        return ""
    if name == "settings":
        if not rest:
            print(json.dumps(node.public_settings(), ensure_ascii=False, indent=2))
            return ""
        key, _, value = rest.partition(" ")
        mapping = {
            "cache_events": "cache_max_events",
            "cache_mb": "cache_max_mb",
            "timeout": "vault_timeout",
            "relay": "relay_urls",
            "keyword": "keywords",
            "block": "blacklist",
        }
        if key not in mapping or not value:
            print("可设置: cache_events / cache_mb / timeout / relay / keyword / block")
            return ""
        field = mapping[key]
        if key in ("cache_events", "cache_mb", "timeout"):
            patch = {field: int(value)}
        elif key == "relay":
            patch = {field: [value]}
        elif key == "keyword":
            patch = {field: node.settings.keywords + [value]}
        else:
            from core.identity import pubkey_from_address

            blocked = pubkey_from_address(value).hex() if len(value) == 52 else value
            patch = {field: node.settings.blacklist + [blocked]}
        node.update_settings(patch)
        print("已保存。")
        return ""
    if name == "serve":
        port = int(rest) if rest.isdigit() else 8765
        return f"serve:{port}"
    print(f"未知命令 /{name}；输入 /help 查看。")
    return ""


def interactive(args) -> int:
    node = ForumNode(home=getattr(args, "home", None))
    closed = False
    try:
        print("折页 CLI · 交互模式（默认）")
        print("输入 /help 查看命令，Tab 补全，/quit 退出。")
        meta = node.identity()
        if meta:
            print(f"当前身份: {meta['address']}（{'已锁定' if node.is_locked() else '已解锁'}）")
        else:
            print("还没有身份：输入 /init 创建，或 /import 用助记词恢复。")
        _setup_completion()
        while True:
            meta = node.identity()
            prompt = f"forum[{meta['address'][-6:]}]> " if meta else "forum> "
            try:
                raw = input(prompt).strip()
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print("\n（输入 /quit 退出）")
                continue
            if not raw:
                continue
            if not raw.startswith("/"):
                print("命令以 / 开头；输入 /help 查看。")
                continue
            body = raw[1:].strip()
            name, _, rest = body.partition(" ")
            name = name.lower()
            rest = rest.strip()
            try:
                action = _interactive_command(node, name, rest)
            except EOFError:
                print()
                break
            except KeyboardInterrupt:
                print("\n已取消")
                continue
            except ForumError as exc:
                print(f"错误: {exc}", file=sys.stderr)
                continue
            if action == "quit":
                break
            if action.startswith("serve:"):
                port = int(action.split(":", 1)[1])
                node.close()
                closed = True
                print("CLI 模式关闭，切换为 Web 服务（只输出日志）…")
                return _run_web(_home_for(args), port)
        print("再见。")
        return 0
    finally:
        if not closed:
            node.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="forum",
        description="去中心化文字论坛 MVP（无子命令时进入交互 CLI）",
    )
    parser.add_argument("--home", default=None, help="数据目录（默认 ~/.forum 或 $FORUM_HOME）")
    parser.add_argument("--account", default=None, help="使用 ~/.forum/accounts/<名字> 下的账号")
    parser.add_argument(
        "--serve",
        action="store_true",
        help="不进入 CLI，直接启动 Web 服务；之后只输出服务日志",
    )
    parser.add_argument("--port", type=int, default=8765, help="Web 服务端口（配合 --serve）")
    parser.add_argument(
        "--listen",
        default="",
        help="开启节点直连交换 [host:]port，如 0.0.0.0:7800（配合 --serve）",
    )
    sub = parser.add_subparsers(dest="command")

    def password_flag(p):
        p.add_argument("--password-stdin", action="store_true", help="从 stdin 读取密码（脚本用）")

    p = sub.add_parser("init", help="创建新身份并显示助记词")
    p.add_argument("--words", type=int, choices=[12, 24], default=12)
    p.add_argument("--hide-mnemonic", action="store_true")
    password_flag(p)
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("keygen", help="生成靓号地址")
    p.add_argument("--suffix", required=True)
    p.add_argument("--max-seconds", type=float, default=30)
    p.add_argument("--words", type=int, choices=[12, 24], default=12)
    p.add_argument("--print-mnemonic", action="store_true")
    password_flag(p)
    p.set_defaults(func=cmd_keygen)

    p = sub.add_parser("import", help="用助记词恢复身份")
    p.add_argument("--mnemonic-stdin", action="store_true")
    password_flag(p)
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("post", help="发主帖（标题 30 字以内）")
    p.add_argument("text")
    p.add_argument("--title", default="", help="标题，最长 30 字")
    password_flag(p)
    p.set_defaults(func=cmd_post)

    p = sub.add_parser("reply", help="回复（内嵌父帖）")
    p.add_argument("parent_id")
    p.add_argument("text")
    password_flag(p)
    p.set_defaults(func=cmd_reply)

    p = sub.add_parser("delete", help="删除自己的帖子（墓碑）")
    p.add_argument("event_id")
    password_flag(p)
    p.set_defaults(func=cmd_delete)

    p = sub.add_parser("pull", help="从中继随机拉取")
    p.add_argument("--n", type=int, default=20)
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("refresh", help="清空缓存池后重新拉取")
    p.add_argument("--n", type=int, default=20)
    p.set_defaults(func=cmd_refresh)

    p = sub.add_parser("pin", help="收藏/取消收藏")
    p.add_argument("event_id")
    p.add_argument("--off", action="store_true")
    p.set_defaults(func=cmd_pin)

    p = sub.add_parser("status", help="查看身份、缓存、中继状态")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("feed", help="查看本地时间线")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_feed)

    p = sub.add_parser("keepalive", help="查看帖子被多少节点持有（估算）")
    p.add_argument("ids", nargs="*")
    p.set_defaults(func=cmd_keepalive)

    p = sub.add_parser("network", help="查看可服务中继与在线节点数")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_network)

    p = sub.add_parser("discover", help="向当前中继发现其他中继并保存到本地")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("follow", help="按地址关注某人")
    p.add_argument("address")
    p.set_defaults(func=cmd_follow)

    p = sub.add_parser("settings", help="修改缓存/中继/过滤设置")
    p.add_argument("--cache-events", type=int)
    p.add_argument("--cache-mb", type=int)
    p.add_argument("--relay", action="append")
    p.add_argument("--timeout", type=int)
    p.add_argument("--keyword", action="append")
    p.add_argument("--block", action="append")
    p.set_defaults(func=cmd_settings)

    p = sub.add_parser("serve", help="启动本地 Web 界面（127.0.0.1）")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument(
        "--listen",
        default="",
        help="开启节点直连交换，格式 [host:]port（如 0.0.0.0:7800）",
    )
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("relay", help="启动中继（--public 时监听公网并广播地址）")
    p.add_argument("--port", type=int, default=7700)
    p.add_argument("--db", default=None)
    p.add_argument("--public", action="store_true", help="监听 0.0.0.0 并显示公网 ws:// 地址")
    p.add_argument("--public-ip", default="", help="公网 IP（跳过自动检测）")
    p.add_argument("--advertise", default="", help="完整对外地址 ws://IP:端口")
    p.add_argument("--peer", action="append", help="种子中继 URL，可重复")
    p.add_argument("--gossip-interval", type=float, default=45.0)
    p.set_defaults(func=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.serve:
        return _run_web(_home_for(args), args.port, getattr(args, "listen", ""))
    if args.command is None:
        return interactive(args)
    if args.command == "relay":
        from relay.server import main as relay_main

        relay_argv = ["--port", str(args.port), "--gossip-interval", str(args.gossip_interval)]
        if args.db:
            relay_argv.extend(["--db", args.db])
        if args.public:
            relay_argv.append("--public")
        if args.public_ip:
            relay_argv.extend(["--public-ip", args.public_ip])
        if args.advertise:
            relay_argv.extend(["--advertise", args.advertise])
        for peer in args.peer or []:
            relay_argv.extend(["--peer", peer])
        return relay_main(relay_argv)
    try:
        return int(args.func(args))
    except ForumError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
