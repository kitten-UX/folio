"""BIP39 Chinese (simplified) mnemonics with an HKDF-based key derivation.

The 12/24 words encode entropy plus a BIP39 checksum.  Unlike stock BIP39 we
do *not* run PBKDF2 over the words: the Ed25519 seed is derived from the
entropy with HKDF-SHA256.  That keeps vanity-address generation fast while
still allowing full recovery from the mnemonic.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import unicodedata
from functools import lru_cache
from pathlib import Path

from nacl.signing import SigningKey

from .errors import ValidationError

WORDLIST_PATH = Path(__file__).parent / "wordlists" / "chinese_simplified.txt"
VALID_WORD_COUNTS = {12: 16, 24: 32}  # words -> entropy bytes
HKDF_SALT = b"forum.mnemonic.v1"
HKDF_INFO = b"ed25519-seed"


@lru_cache(maxsize=1)
def wordlist() -> tuple[str, ...]:
    try:
        words = WORDLIST_PATH.read_text("utf-8").split()
    except OSError as exc:
        raise RuntimeError(f"BIP39 wordlist missing: {WORDLIST_PATH}") from exc
    if len(words) != 2048 or len(set(words)) != 2048:
        raise RuntimeError("BIP39 wordlist must contain 2048 unique words")
    return tuple(words)


@lru_cache(maxsize=1)
def _index() -> dict[str, int]:
    return {word: i for i, word in enumerate(wordlist())}


def _bits(data: bytes) -> str:
    return "".join(f"{byte:08b}" for byte in data)


def entropy_to_mnemonic(entropy: bytes) -> str:
    if len(entropy) not in (16, 32):
        raise ValidationError("entropy must be 16 or 32 bytes", "bad_entropy")
    ent_bits = len(entropy) * 8
    checksum_len = ent_bits // 32
    checksum = hashlib.sha256(entropy).digest()
    stream = _bits(entropy) + _bits(checksum)[:checksum_len]
    words = wordlist()
    return " ".join(words[int(stream[i : i + 11], 2)] for i in range(0, len(stream), 11))


def normalize_mnemonic(text: str) -> list[str]:
    if not isinstance(text, str):
        raise ValidationError("mnemonic must be a string", "bad_mnemonic")
    normalized = unicodedata.normalize("NFKD", text).replace("\u3000", " ")
    return [part for part in normalized.strip().split() if part]


def mnemonic_to_entropy(text: str) -> bytes:
    words = normalize_mnemonic(text)
    if len(words) not in VALID_WORD_COUNTS:
        raise ValidationError("mnemonic must contain 12 or 24 words", "bad_word_count")
    index = _index()
    unknown = [w for w in words if w not in index]
    if unknown:
        raise ValidationError("mnemonic contains unknown words", "unknown_word")
    stream = "".join(f"{index[w]:011b}" for w in words)
    ent_bits = VALID_WORD_COUNTS[len(words)] * 8
    checksum_len = ent_bits // 32
    payload, checksum_bits = stream[:ent_bits], stream[ent_bits:]
    entropy = int(payload, 2).to_bytes(ent_bits // 8, "big")
    expected = _bits(hashlib.sha256(entropy).digest())[:checksum_len]
    if not hmac.compare_digest(checksum_bits, expected):
        raise ValidationError("mnemonic checksum mismatch", "bad_checksum")
    return entropy


def derive_seed(entropy: bytes) -> bytes:
    """HKDF-SHA256(entropy) -> 32-byte Ed25519 seed."""
    if len(entropy) not in (16, 32):
        raise ValidationError("entropy must be 16 or 32 bytes", "bad_entropy")
    prk = hmac.new(HKDF_SALT, entropy, hashlib.sha256).digest()
    okm = b""
    block = b""
    counter = 1
    while len(okm) < 32:
        block = hmac.new(prk, block + HKDF_INFO + bytes([counter]), hashlib.sha256).digest()
        okm += block
        counter += 1
    return okm[:32]


def generate_entropy(words: int = 12) -> bytes:
    try:
        size = VALID_WORD_COUNTS[words]
    except KeyError as exc:
        raise ValidationError("words must be 12 or 24", "bad_word_count") from exc
    return os.urandom(size)


def generate_mnemonic(words: int = 12) -> tuple[str, bytes]:
    entropy = generate_entropy(words)
    return entropy_to_mnemonic(entropy), entropy


def key_from_mnemonic(text: str) -> SigningKey:
    return SigningKey(derive_seed(mnemonic_to_entropy(text)))


def key_from_entropy(entropy: bytes) -> SigningKey:
    return SigningKey(derive_seed(entropy))
