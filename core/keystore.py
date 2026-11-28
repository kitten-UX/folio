"""Keystore: optional password protection with Argon2id + XChaCha20-Poly1305.

The file contains only public metadata plus the 32-byte Ed25519 seed.  When a
password is set the seed is encrypted; when the password is empty the seed is
stored as plain base64 in a 0600 file (private keys never leave the machine).
Passwords, mnemonics and plaintext seeds are never written to logs.
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import threading
import time
from pathlib import Path

try:
    from argon2.low_level import Type, hash_secret_raw
except ImportError:  # 不设密码的 keystore 不需要 argon2；设密码时报清晰错误
    Type = None
    hash_secret_raw = None
from nacl import bindings
from nacl.signing import SigningKey

from .errors import IdentityExistsError, LockedError, ValidationError
from .identity import address_from_pubkey, is_hex64

VERSION = 1
AAD = b"forum.keystore.v1"
MIN_PASSWORD_LEN = 8

KDF_DEFAULTS = {"time_cost": 3, "memory_cost": 65536, "parallelism": 4}
KDF_LIMITS = {"time_cost": (1, 10), "memory_cost": (8 * 1024, 512 * 1024), "parallelism": (1, 8)}

ALGO_XCHACHA = "xchacha20poly1305-ietf"
ALGO_CHACHA = "chacha20poly1305-ietf"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: object, field: str) -> bytes:
    if not isinstance(text, str) or len(text) > 4096:
        raise ValidationError(f"keystore field {field} is invalid", "bad_keystore")
    try:
        return base64.b64decode(text, validate=True)
    except Exception as exc:  # noqa: BLE001
        raise ValidationError(f"keystore field {field} is invalid", "bad_keystore") from exc


def _write_private(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def _derive_key(password: str, salt: bytes, params: dict) -> bytes:
    if hash_secret_raw is None:
        raise ValidationError(
            "设置了密码但没有安装 argon2-cffi；请执行 pip install -r requirements.txt，"
            "或留空密码使用不加密模式",
            "missing_kdf",
        )
    return hash_secret_raw(
        secret=password.encode("utf-8"),
        salt=salt,
        time_cost=params["time_cost"],
        memory_cost=params["memory_cost"],
        parallelism=params["parallelism"],
        hash_len=32,
        type=Type.ID,
    )


def _encrypt(seed: bytes, password: str, params: dict) -> dict:
    salt = secrets.token_bytes(16)
    key = _derive_key(password, salt, params)
    nonce = secrets.token_bytes(24)
    ciphertext = bindings.crypto_aead_xchacha20poly1305_ietf_encrypt(seed, AAD, nonce, key)
    return {
        "kdf": {"algo": "argon2id", "salt": _b64(salt), **params},
        "cipher": {"algo": ALGO_XCHACHA, "nonce": _b64(nonce), "ciphertext": _b64(ciphertext)},
    }


def _decrypt(blob: dict, password: str) -> bytes:
    kdf = blob.get("kdf")
    cipher = blob.get("cipher")
    if not isinstance(kdf, dict) or not isinstance(cipher, dict):
        raise ValidationError("keystore is malformed", "bad_keystore")
    params = {}
    for name, (low, high) in KDF_LIMITS.items():
        value = kdf.get(name)
        if not isinstance(value, int) or not low <= value <= high:
            raise ValidationError("keystore KDF parameters are invalid", "bad_keystore")
        params[name] = value
    salt = _unb64(kdf.get("salt"), "salt")
    if len(salt) < 16:
        raise ValidationError("keystore salt is invalid", "bad_keystore")
    nonce = _unb64(cipher.get("nonce"), "nonce")
    ciphertext = _unb64(cipher.get("ciphertext"), "ciphertext")
    key = _derive_key(password, salt, params)
    algo = cipher.get("algo")
    try:
        if algo == ALGO_XCHACHA and len(nonce) == 24:
            return bindings.crypto_aead_xchacha20poly1305_ietf_decrypt(ciphertext, AAD, nonce, key)
        if algo == ALGO_CHACHA and len(nonce) == 12:
            return bindings.crypto_aead_chacha20poly1305_ietf_decrypt(ciphertext, AAD, nonce, key)
    except Exception as exc:  # noqa: BLE001 - wrong password / tampering
        raise ValidationError("wrong password or corrupted keystore", "bad_password") from exc
    raise ValidationError("unsupported keystore cipher", "bad_keystore")


def create_keystore(
    path: Path,
    seed: bytes,
    password: str = "",
    kdf_params: dict | None = None,
) -> dict:
    if path.exists():
        raise IdentityExistsError(f"keystore already exists: {path}")
    if len(seed) != 32:
        raise ValidationError("seed must be 32 bytes", "bad_seed")
    password = password or ""
    if password and len(password) < MIN_PASSWORD_LEN:
        raise ValidationError(f"password must be at least {MIN_PASSWORD_LEN} characters", "weak_password")
    params = dict(KDF_DEFAULTS)
    if kdf_params:
        for name in KDF_DEFAULTS:
            if name in kdf_params:
                params[name] = int(kdf_params[name])
    signing_key = SigningKey(seed)
    pubkey = bytes(signing_key.verify_key).hex()
    if password:
        payload = {"enc": True, **_encrypt(seed, password, params)}
    else:
        payload = {"enc": False, "seed": _b64(seed)}
    full = {
        "version": VERSION,
        "address": address_from_pubkey(bytes(signing_key.verify_key)),
        "pubkey": pubkey,
        "created_at": int(time.time()),
        **payload,
    }
    _write_private(path, full)
    return read_keystore_meta(path)


def read_keystore_meta(path: Path) -> dict:
    if not path.exists():
        raise ValidationError("no identity in this data directory", "no_identity")
    try:
        blob = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValidationError("keystore is unreadable", "bad_keystore") from exc
    if not isinstance(blob, dict) or blob.get("version") != VERSION:
        raise ValidationError("unsupported keystore version", "bad_keystore")
    address, pubkey = blob.get("address"), blob.get("pubkey")
    if not isinstance(address, str) or not is_hex64(pubkey):
        raise ValidationError("keystore metadata is incomplete", "bad_keystore")
    if address != address_from_pubkey(bytes.fromhex(pubkey)):
        raise ValidationError("keystore address does not match its public key", "bad_keystore")
    return {
        "version": VERSION,
        "address": address,
        "pubkey": pubkey,
        "created_at": blob.get("created_at", 0),
    }


def _is_plaintext(blob: dict) -> bool:
    if blob.get("enc") is False:
        return True
    return "kdf" not in blob and "seed" in blob


def keystore_encrypted(path: Path) -> bool:
    try:
        blob = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(blob, dict):
        return True
    return not _is_plaintext(blob)


def unlock_seed(path: Path, password: str) -> bytes:
    try:
        blob = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError) as exc:
        raise ValidationError("keystore is unreadable", "bad_keystore") from exc
    if not isinstance(blob, dict):
        raise ValidationError("keystore is malformed", "bad_keystore")
    if _is_plaintext(blob):
        seed = _unb64(blob.get("seed"), "seed")
        if len(seed) != 32:
            raise ValidationError("keystore payload is invalid", "bad_keystore")
        if bytes(SigningKey(seed).verify_key).hex() != blob.get("pubkey"):
            raise ValidationError("keystore public key does not match", "bad_keystore")
        return seed
    seed = _decrypt(blob, password or "")
    if len(seed) != 32:
        raise ValidationError("keystore payload is invalid", "bad_keystore")
    derived = bytes(SigningKey(seed).verify_key).hex()
    if derived != blob.get("pubkey"):
        raise ValidationError("keystore public key does not match", "bad_keystore")
    return seed


class Vault:
    """Holds the decrypted seed in memory only, with inactivity auto-lock."""

    def __init__(self, path: Path, timeout: int = 900, clock=time.monotonic) -> None:
        self.path = Path(path)
        self.timeout = max(1, int(timeout))
        self._clock = clock
        self._seed: bytes | None = None
        self._last_active = 0.0
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ state
    @property
    def exists(self) -> bool:
        return self.path.exists()

    def meta(self) -> dict:
        return read_keystore_meta(self.path)

    def _expire(self) -> None:
        if self._seed is not None and self._clock() - self._last_active > self.timeout:
            self._seed = None

    @property
    def locked(self) -> bool:
        with self._lock:
            self._expire()
            return self._seed is None

    @property
    def remaining_seconds(self) -> int:
        with self._lock:
            self._expire()
            if self._seed is None:
                return 0
            return max(0, int(self.timeout - (self._clock() - self._last_active)))

    # ----------------------------------------------------------------- actions
    def create(self, seed: bytes, password: str, kdf_params: dict | None = None) -> dict:
        with self._lock:
            meta = create_keystore(self.path, seed, password, kdf_params)
            self._seed = bytes(seed)
            self._last_active = self._clock()
            return meta

    @property
    def encrypted(self) -> bool:
        return keystore_encrypted(self.path)

    def unlock(self, password: str = "") -> dict:
        with self._lock:
            seed = unlock_seed(self.path, password or "")
            self._seed = seed
            self._last_active = self._clock()
            return read_keystore_meta(self.path)

    def lock(self) -> None:
        with self._lock:
            self._seed = None

    def touch(self) -> None:
        with self._lock:
            self._expire()
            if self._seed is not None:
                self._last_active = self._clock()

    def signer(self) -> SigningKey:
        with self._lock:
            self._expire()
            if self._seed is None:
                raise LockedError("identity is locked")
            self._last_active = self._clock()
            return SigningKey(self._seed)
