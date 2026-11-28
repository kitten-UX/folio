#!/usr/bin/env python3
"""定位手机端 bad_id：对比 Python canonical 与 Android Kotlin canonical 模拟。

用法：
    python scripts/check_canonical.py                 # 跑内置测试集
    python scripts/check_canonical.py "你的帖子内容"   # 用你的实际内容测试
"""

from __future__ import annotations

import hashlib
import json
import sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1]))

from core.events import canonical_json, compute_id  # noqa: E402

PUBKEY = "ab" * 32
CREATED_AT = 1700000000
KIND = 1


def kotlin_json_quote(value: str) -> str:
    """逐字符复刻 android Event.kt 的 jsonQuote。"""
    out = ['"']
    for ch in value:
        code = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\b":
            out.append("\\b")
        elif ch == "\x0c":
            out.append("\\f")
        elif code < 0x20:
            out.append("\\u%04x" % code)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def kotlin_tags_json(tags: list) -> str:
    return "[" + ",".join(
        "[" + ",".join(kotlin_json_quote(item) for item in tag) + "]" for tag in tags
    ) + "]"


def kotlin_canonical(pubkey: str, created_at: int, kind: int, tags: list, content: str) -> str:
    """逐字符复刻 android Event.kt 的 canonical()。"""
    return (
        "[0," + kotlin_json_quote(pubkey) + "," + str(created_at) + ","
        + str(kind) + "," + kotlin_tags_json(tags) + ","
        + kotlin_json_quote(content) + "]"
    )


def kotlin_id(tags: list, content: str) -> str:
    payload = kotlin_canonical(PUBKEY, CREATED_AT, KIND, tags, content)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compare(tags: list, content: str) -> bool:
    tags = [["title", content[:10]]] + [t for t in tags if t]
    py_payload = canonical_json([0, PUBKEY, CREATED_AT, KIND, tags, content])
    kt_payload = kotlin_canonical(PUBKEY, CREATED_AT, KIND, tags, content)
    py_id = compute_id(PUBKEY, CREATED_AT, KIND, tags, content)
    kt_id = kotlin_id(tags, content)
    ok = py_payload == kt_payload
    print(("一致   " if ok else "不一致!"), repr(content[:40]))
    if not ok:
        for i, (a, b) in enumerate(zip(py_payload, kt_payload)):
            if a != b:
                print(f"  第 {i} 个字符分歧: python={a!r}(U+{ord(a):04X})  kotlin={b!r}(U+{ord(b):04X})")
                print(f"  上下文 py: {py_payload[max(0, i - 30) : i + 30]!r}")
                print(f"  上下文 kt: {kt_payload[max(0, i - 30) : i + 30]!r}")
                break
        else:
            print(f"  长度不同: python={len(py_payload)} kotlin={len(kt_payload)}")
            tail = min(len(py_payload), len(kt_payload))
            print(f"  py 尾部: {py_payload[tail : tail + 40]!r}")
            print(f"  kt 尾部: {kt_payload[tail : tail + 40]!r}")
        print(f"  id  python={py_id}")
        print(f"  id  kotlin={kt_id}")
    return ok


def main() -> int:
    cases = [
        "你好，世界！",
        "第一行\n第二行\t制表符",
        '引号" 反斜杠\\ 斜杠/',
        "emoji 🎉😀 家庭",
        "控制符\x01测试",
        "\u2028\u2029分隔符",
        "全角空格　测试",
        "del\x7f字符",
    ]
    if len(sys.argv) > 1:
        cases = [" ".join(sys.argv[1:])]
    results = [compare([[]], content) for content in cases]
    failed = results.count(False)
    print(f"\n共 {len(results)} 例，{failed} 例不一致")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
