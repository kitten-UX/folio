function pyQuote(value) { // CPython json.dumps string escaping
  return JSON.stringify(value);
}
function pyCanonical(pubkey, createdAt, kind, tags, content) {
  return "[" + JSON.stringify([0, pubkey, createdAt, kind, tags, content]).slice(1, -1) + "]";
}
// emulated KOTLIN algorithm exactly as in Event.kt
function kQuote(value) {
  let out = '"';
  for (const ch of value) {
    const c = ch.codePointAt(0);
    if (ch === '"') out += '\\"';
    else if (ch === '\\') out += '\\\\';
    else if (ch === '\n') out += '\\n';
    else if (ch === '\r') out += '\\r';
    else if (ch === '\t') out += '\\t';
    else if (ch === '\b') out += '\\b';
    else if (ch === '\x0c') out += '\\f';
    else if (c < 0x20) out += '\\u' + c.toString(16).padStart(4, '0');
    else out += ch;
  }
  return out + '"';
}
function kTags(tags) {
  return '[' + tags.map(t => '[' + t.map(kQuote).join(',') + ']').join(',') + ']';
}
function kCanonical(pubkey, createdAt, kind, tags, content) {
  return '[0,' + kQuote(pubkey) + ',' + createdAt + ',' + kind + ',' + kTags(tags) + ',' + kQuote(content) + ']';
}
const tests = [
  "你好，世界！",
  "line1\nline2\ttab",
  'quote " backslash \\ slash /',
  "emoji 🎉😀",
  "ctrl\x01char",
  "u2028\u2029end",
  "del\x7f",
  "　全角空格",
  "abc",
];
const pubkey = "ab".repeat(32);
let bad = 0;
for (const content of tests) {
  const tags = [["title", content.slice(0, 10)]];
  const py = pyCanonical(pubkey, 1700000000, 1, tags, content);
  const kt = kCanonical(pubkey, 1700000000, 1, tags, content);
  if (py === kt) console.log("SAME", JSON.stringify(content));
  else { bad++; console.log("DIFF!", JSON.stringify(content)); console.log("  py:", py); console.log("  kt:", kt); }
}
console.log("diffs:", bad);
