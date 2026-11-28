#!/usr/bin/env python3
"""直接向中继投递一条电脑端签名的事件，验证中继是否正常。

用法：
    python scripts/probe_relay.py [relay_ws_url] [内容]

默认中继 ws://56.10.14.116:7700，内容 "6767"。
探针每次使用一个一次性新身份签名（无需你的 keystore 和密码）。
判定：
  - 中继接受 → 中继正常，问题出在手机端生成/发送的事件
  - 中继拒绝 → 中继侧有问题（多半是服务器上部署的代码版本过旧），重新部署即可
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import default_home  # noqa: E402,F401  (保留给后续调试)
from core.events import create_event  # noqa: E402
from core.identity import generate_signing_key  # noqa: E402

RELAY = "ws://56.10.14.116:7700"


def load_signer() -> object:
    # 探针使用一次性新身份：中继只验证签名，不在乎是谁发的。
    return generate_signing_key()


async def probe(relay: str, content: str) -> int:
    signer = load_signer()
    event = create_event(signer, 1, content)
    print(f"事件 id: {event['id']}")
    print(f"内容: {event['content']!r}")

    import websockets

    async with websockets.connect(relay, open_timeout=10) as ws:
        await ws.send(json.dumps({"type": "hello"}, ensure_ascii=False))
        await ws.send(json.dumps({"type": "event", "event": event}, ensure_ascii=False))
        while True:
            try:
                reply = await asyncio.wait_for(ws.recv(), timeout=8)
            except asyncio.TimeoutError:
                print("结果：8 秒内没有应答；检查中继连通性/防火墙")
                return 3
            except Exception as exc:  # noqa: BLE001
                print(f"结果：连接中断（{exc}）")
                return 3
            print(f"中继应答: {reply}")
            parsed = json.loads(reply)
            if parsed.get("id") == event["id"] and parsed.get("type") in {"ok", "error"}:
                if parsed.get("type") == "ok" and parsed.get("accepted", False):
                    print("\n结论：中继接受了电脑端构造的帖子 → 中继正常，问题在手机端")
                    return 0
                print(f"\n结论：中继拒绝了电脑端帖子（{parsed.get('message', '')}）→ 中继侧有问题，重新部署中继代码")
                return 1


def main() -> int:
    relay = sys.argv[1] if len(sys.argv) > 1 else RELAY
    content = sys.argv[2] if len(sys.argv) > 2 else "6767"
    return asyncio.run(probe(relay, content))


if __name__ == "__main__":
    raise SystemExit(main())
