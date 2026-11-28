import json, hashlib, sys
sys.path.insert(0, "/home/admin/文档/Code/pubx")
from core.events import canonical_json

def k_json_quote(value):
    out = ['"']
    for ch in value:
        if ch == '"': out.append('\\"')
        elif ch == '\\': out.append('\\\\')
        elif ch == '\n': out.append('\\n')
        elif ch == '\r': out.append('\\r')
        elif ch == '\t': out.append('\\t')
        elif ch == '\b': out.append('\\b')
        elif ch == '\x0c': out.append('\\f')
        elif ord(ch) < 0x20: out.append('\\u%04x' % ord(ch))
        else: out.append(ch)
    out.append('"')
    return ''.join(out)

def k_tags(tags):
    return '[' + ','.join('[' + ','.join(k_json_quote(t) for t in tag) + ']' for tag in tags) + ']'

def k_canonical(pubkey, created_at, kind, tags, content):
    return ('[0,' + k_json_quote(pubkey) + ',' + str(created_at) + ',' + str(kind)
            + ',' + k_tags(tags) + ',' + k_json_quote(content) + ']')

tests = [
    "你好，世界！",
    "line1\nline2\ttab",
    'quote " backslash \\ slash /',
    "emoji 🎉😀",
    "ctrl\x01char",
    "u2028\u2029end",
    "del\x7f",
    "　全角空格、，。！？",
]
pubkey = "ab" * 32
bad = 0
for content in tests:
    tags = [["title", content[:10]]]
    py = canonical_json([0, pubkey, 1700000000, 1, tags, content])
    kt = k_canonical(pubkey, 1700000000, 1, tags, content)
    if py == kt:
        print("SAME", repr(content))
    else:
        bad += 1
        print("DIFF!", repr(content))
        print("  py:", py)
        print("  kt:", kt)
print("diffs:", bad)
