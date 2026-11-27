"""Ed25519 identities, addresses, fingerprints and deterministic avatars."""

from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from nacl.signing import SigningKey

from .errors import ValidationError

B32_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"


def generate_signing_key() -> SigningKey:
    return SigningKey.generate()


def key_from_seed(seed: bytes) -> SigningKey:
    if len(seed) != 32:
        raise ValidationError("seed must be 32 bytes", "bad_seed")
    return SigningKey(seed)


def pubkey_hex(signing_key: SigningKey) -> str:
    return bytes(signing_key.verify_key).hex()


def address_from_pubkey(pubkey: bytes) -> str:
    """Lower-case unpadded base32 of the raw 32-byte public key."""
    if len(pubkey) != 32:
        raise ValidationError("public key must be 32 bytes", "bad_pubkey")
    return base64.b32encode(pubkey).decode("ascii").rstrip("=").lower()


def pubkey_from_address(address: str) -> bytes:
    """Decode an address, rejecting non-canonical spellings."""
    if not isinstance(address, str):
        raise ValidationError("address must be a string", "bad_address")
    text = address.strip().lower()
    if len(text) != 52 or any(ch not in B32_ALPHABET for ch in text):
        raise ValidationError("address must be 52 base32 characters", "bad_address")
    padded = text.upper() + "=" * ((8 - len(text) % 8) % 8)
    try:
        raw = base64.b32decode(padded, casefold=True)
    except Exception as exc:  # noqa: BLE001 - normalized into ValidationError
        raise ValidationError("address is not valid base32", "bad_address") from exc
    if len(raw) != 32 or address_from_pubkey(raw) != text:
        raise ValidationError("address is not canonical", "bad_address")
    return raw


def address_from_hex(pubkey: str) -> str:
    return address_from_pubkey(bytes.fromhex(pubkey))


def fingerprint(address: str) -> str:
    """Short, human-comparable fingerprint (last 8 characters)."""
    return address[-8:]


def short_address(address: str, head: int = 6, tail: int = 4) -> str:
    if len(address) <= head + tail + 1:
        return address
    return f"{address[:head]}…{address[-tail:]}"


def is_hex64(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(ch in "0123456789abcdef" for ch in value)
    )


@lru_cache(maxsize=512)
def identicon_svg(pubkey_hex_value: str, size: int = 96) -> str:
    """5x5 mirrored block avatar derived from sha256(public key).

    The output is a self-contained SVG string with no external references.
    It is deterministic and contains no user-controlled text.
    """
    raw = bytes.fromhex(pubkey_hex_value)
    digest = hashlib.sha256(raw).digest()
    hue = ((digest[0] << 8) | digest[1]) % 360
    color = f"hsl({hue}, 58%, 42%)"
    cell, pad = 16, 10
    cells: list[str] = []
    bit = 0
    for row in range(5):
        for col in range(3):
            if digest[2 + bit // 8] & (1 << (bit % 8)):
                for x in (col, 4 - col):
                    cells.append(
                        f'<rect x="{pad + x * cell}" y="{pad + row * cell}" '
                        f'width="{cell}" height="{cell}" rx="3"/>'
                    )
            bit += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" '
        f'width="{int(size)}" height="{int(size)}" role="img" aria-hidden="true">'
        f'<g fill="{color}">{"".join(cells)}</g></svg>'
    )
