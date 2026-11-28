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


def normalize_suffix(suffix: str) -> str:
    if not isinstance(suffix, str):
        raise ValidationError("suffix must be a string", "bad_suffix")
    text = suffix.strip().lower()
    if not 1 <= len(text) <= 6:
        raise ValidationError("suffix must be 1-6 base32 characters", "bad_suffix")
    if any(ch not in B32_ALPHABET for ch in text):
        raise ValidationError("suffix may only use a-z and 2-7", "bad_suffix")
    return text


def estimate_seconds(suffix: str, per_attempt: float) -> float:
    space = 32 ** len(normalize_suffix(suffix))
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
    raise ValidationError(f"no match within {max_seconds:g}s ({attempts} attempts)", "timeout")
