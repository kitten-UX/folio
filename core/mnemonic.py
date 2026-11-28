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

# 128 常用汉字：两两成对得到 128*128 = 16384 种组合，取前 2048 个作为
# “双字词”词表（11 bit/词，与 BIP39 位流完全一致）。12 词即 24 个汉字，
# 正好对应 12 格备份卡，每格写 2 个字。
PAIR_CHARS = (
    "天地人山川水火土金木日月星云雨雪"
    "春夏秋冬晨午夜晚光暗色声风味形影"
    "东西南北上下左右前后内外远近高低"
    "大小多少长短新旧好坏快慢生死老幼"
    "心手口目耳舌足头面皮毛骨肉血发牙"
    "一二三四五六七八九十百千万零双半"
    "文史书读写学思问答说话听看走坐立"
    "花草树石鸟鱼虫马牛羊狗猫龙凤燕雁"
)


@lru_cache(maxsize=1)
def _pair_index() -> dict[str, int]:
    if len(PAIR_CHARS) != 128 or len(set(PAIR_CHARS)) != 128:
        raise RuntimeError("PAIR_CHARS must contain 128 unique characters")
    index: dict[str, int] = {}
    for first in PAIR_CHARS:
        for second in PAIR_CHARS:
            word = first + second
            index[word] = len(index)
    return index


def entropy_to_pairs(entropy: bytes) -> str:
    """Encode entropy with the same bit stream as BIP39, using 2-char words."""
    if len(entropy) not in (16, 32):
        raise ValidationError("entropy must be 16 or 32 bytes", "bad_entropy")
    ent_bits = len(entropy) * 8
    checksum_len = ent_bits // 32
    checksum = hashlib.sha256(entropy).digest()
    stream = _bits(entropy) + _bits(checksum)[:checksum_len]
    return "".join(
        PAIR_CHARS[int(stream[i : i + 11], 2) >> 7] + PAIR_CHARS[int(stream[i : i + 11], 2) & 127]
        for i in range(0, len(stream), 11)
    )


def pairs_to_entropy(text: str) -> bytes:
    compact = unicodedata.normalize("NFKD", text).replace("\u3000", " ").replace(" ", "")
    words = [compact[i : i + 2] for i in range(0, len(compact), 2)]
    if len(words) not in VALID_WORD_COUNTS or any(len(w) != 2 for w in words):
        raise ValidationError("双字词格式应为 24 或 48 个汉字", "bad_word_count")
    index = _pair_index()
    unknown = [w for w in words if w not in index]
    if unknown:
        raise ValidationError("包含不在双字词表中的字", "unknown_word")
    stream = "".join(f"{index[w]:011b}" for w in words)
    ent_bits = VALID_WORD_COUNTS[len(words)] * 8
    checksum_len = ent_bits // 32
    payload, checksum_bits = stream[:ent_bits], stream[ent_bits:]
    entropy = int(payload, 2).to_bytes(ent_bits // 8, "big")
    expected = _bits(hashlib.sha256(entropy).digest())[:checksum_len]
    if not hmac.compare_digest(checksum_bits, expected):
        raise ValidationError("助记词校验失败", "bad_checksum")
    return entropy


def is_pair_text(text: str) -> bool:
    compact = unicodedata.normalize("NFKD", text).replace("\u3000", " ").replace(" ", "")
    if len(compact) not in (24, 48) or len(compact) % 2:
        return False
    return all(ch in PAIR_CHARS for ch in compact)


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
    # 单段连续 24/48 汉字 → 双字词格式优先。
    if len(words) == 1 and is_pair_text(words[0]):
        return pairs_to_entropy(words[0])
    if len(words) not in VALID_WORD_COUNTS:
        # 尝试 12/24 个双字词（每词 2 个汉字，共 24/48 字）。
        if len(words) in VALID_WORD_COUNTS and all(is_pair_text(w) and len(w) == 2 for w in words):
            try:
                return pairs_to_entropy("".join(words))
            except ValidationError:
                pass
        raise ValidationError("mnemonic must contain 12 or 24 words", "bad_word_count")
    try:
        return _bip39_entropy(words)
    except ValidationError:
        # 允许用空格分隔的双字词。
        if all(len(w) == 2 and w in _pair_index() for w in words):
            return pairs_to_entropy("".join(words))
        raise


def _bip39_entropy(words: list[str]) -> bytes:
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


def encode_mnemonic(entropy: bytes, fmt: str = "words") -> str:
    if fmt == "pair":
        return entropy_to_pairs(entropy)
    return entropy_to_mnemonic(entropy)


def generate_mnemonic(words: int = 12, fmt: str = "words") -> tuple[str, bytes]:
    entropy = generate_entropy(words)
    return encode_mnemonic(entropy, fmt), entropy


def key_from_mnemonic(text: str) -> SigningKey:
    return SigningKey(derive_seed(mnemonic_to_entropy(text)))


def key_from_entropy(entropy: bytes) -> SigningKey:
    return SigningKey(derive_seed(entropy))
