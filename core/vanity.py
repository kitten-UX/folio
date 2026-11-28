"""Local vanity-address search for Ed25519 identities.

The address is 52 base32 characters, so a suffix of length n has an expected
search space of 32**n keys.  Because the signing key is derived from entropy
with HKDF (no PBKDF2), trying tens of thousands of candidates per second is
cheap and the resulting mnemonic still restores the exact key.
"""

from __future__ import annotations

import os
import time
from typing import Callable

from nacl.signing import SigningKey

from .errors import ValidationError
from .identity import B32_ALPHABET, address_from_pubkey
from .mnemonic import derive_seed, encode_mnemonic

# 末位字符只有 a（索引 0）与 q（索引 16）可达（见 normalize_suffix）。
VALID_LAST_CHARS = {"a", "q"}


def normalize_suffix(suffix: str) -> str:
    if not isinstance(suffix, str):
        raise ValidationError("suffix must be a string", "bad_suffix")
    text = suffix.strip().lower()
    if not 1 <= len(text) <= 6:
        raise ValidationError("后缀必须是 1-6 个 base32 字符（a-z / 2-7）", "bad_suffix")
    if any(ch not in B32_ALPHABET for ch in text):
        raise ValidationError("后缀只能使用 a-z 与 2-7；0、1、8、9 不允许", "bad_suffix")
    # base32 地址共 52 字符 = 260 bit，其中最后 4 bit 是补零填充；末位字符
    # 只携带 1 bit 数据，取值只有索引 0（a）或 16（q）。以其他字符结尾的
    # 后缀在数学上不可能命中，提前拒绝，避免白搜。
    if text[-1] not in VALID_LAST_CHARS:
        raise ValidationError(
            f"地址末位只能是 'a' 或 'q'（base32 填充位决定），以 '{text[-1]}' 结尾的后缀永远搜不到；"
            f"请把后缀改成以 a 或 q 结尾，例如 {text[:-1]}a 或 {text[:-1]}q",
            "bad_suffix",
        )
    return text


def estimate_seconds(suffix: str, per_attempt: float) -> float:
    """按可达组合数估算：末位 a/q 只占 1/2，其余每位 1/32。"""
    wanted = normalize_suffix(suffix)
    space = 2 * (32 ** (len(wanted) - 1))
    return space * per_attempt


def benchmark(attempts: int = 64) -> float:
    """Return average seconds per candidate key."""
    start = time.perf_counter()
    for _ in range(attempts):
        seed = derive_seed(os.urandom(32))
        address_from_pubkey(bytes(SigningKey(seed).verify_key))
    return (time.perf_counter() - start) / attempts


def generate_vanity(
    suffix: str,
    max_seconds: float = 30.0,
    words: int = 12,
    fmt: str = "words",
    progress: Callable[[int, float], None] | None = None,
) -> dict:
    """Search for an address ending with ``suffix`` until timeout.

    Returns a dict with signing_key, entropy, mnemonic, address, attempts and
    elapsed.  Raises ValidationError(code="timeout") when the budget is spent.
    """
    wanted = normalize_suffix(suffix)
    if words not in (12, 24):
        raise ValidationError("words must be 12 or 24", "bad_word_count")
    entropy_bytes = 16 if words == 12 else 32
    deadline = time.monotonic() + max(0.1, float(max_seconds))
    started = time.monotonic()
    attempts = 0
    while time.monotonic() < deadline:
        entropy = os.urandom(entropy_bytes)
        seed = derive_seed(entropy)
        key = SigningKey(seed)
        address = address_from_pubkey(bytes(key.verify_key))
        attempts += 1
        if address.endswith(wanted):
            return {
                "signing_key": key,
                "entropy": entropy,
                "mnemonic": encode_mnemonic(entropy, fmt),
                "address": address,
                "attempts": attempts,
                "elapsed": time.monotonic() - started,
            }
        if progress and attempts % 2000 == 0:
            progress(attempts, time.monotonic() - started)
    elapsed = max(time.monotonic() - started, 1e-6)
    rate = attempts / elapsed
    raise ValidationError(
        f"{max_seconds:g} 秒内没有找到以 {wanted!r} 结尾的地址"
        f"（共尝试 {attempts} 次，约 {rate:.0f} 次/秒）；"
        "请换更短的后缀再试",
        "timeout",
    )
