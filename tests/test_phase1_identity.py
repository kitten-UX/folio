from __future__ import annotations

import json
import os

import pytest
from nacl.signing import SigningKey

from core.errors import LockedError, ValidationError
from core.identity import (
    address_from_hex,
    address_from_pubkey,
    fingerprint,
    identicon_svg,
    pubkey_from_address,
)
from core.keystore import Vault, create_keystore, read_keystore_meta, unlock_seed
from core.mnemonic import (
    derive_seed,
    entropy_to_mnemonic,
    generate_entropy,
    mnemonic_to_entropy,
    normalize_mnemonic,
)
from core.vanity import generate_vanity, normalize_suffix


def test_address_roundtrip_and_fingerprint():
    key = SigningKey.generate()
    pubkey = bytes(key.verify_key)
    address = address_from_pubkey(pubkey)
    assert len(address) == 52
    assert address == address.lower()
    assert pubkey_from_address(address) == pubkey
    assert address_from_hex(pubkey.hex()) == address
    assert fingerprint(address) == address[-8:]


@pytest.mark.parametrize(
    "bad",
    ["", "abc", "0" * 52, "l" * 52, "a" * 51, "a" * 53, "2" * 52],
)
def test_invalid_addresses_rejected(bad):
    with pytest.raises(ValidationError):
        pubkey_from_address(bad)


def test_address_lookup_is_case_insensitive():
    address = address_from_pubkey(bytes(SigningKey.generate().verify_key))
    assert pubkey_from_address(address.upper()) == pubkey_from_address(address)


def test_identicon_is_deterministic_and_distinct():
    first = SigningKey.generate()
    second = SigningKey.generate()
    a = identicon_svg(bytes(first.verify_key).hex())
    b = identicon_svg(bytes(first.verify_key).hex())
    c = identicon_svg(bytes(second.verify_key).hex())
    assert a == b and a != c
    assert a.startswith("<svg") and "<script" not in a
    assert "hsl(" in a


@pytest.mark.parametrize("words", [12, 24])
def test_mnemonic_roundtrip(words):
    entropy = generate_entropy(words)
    mnemonic = entropy_to_mnemonic(entropy)
    assert len(normalize_mnemonic(mnemonic)) == words
    assert mnemonic_to_entropy(mnemonic) == entropy
    assert entropy_to_mnemonic(mnemonic_to_entropy(mnemonic)) == mnemonic


def test_mnemonic_rejects_bad_checksum_and_unknown_words():
    from core.mnemonic import wordlist

    mnemonic = entropy_to_mnemonic(bytes(range(16)))
    words = mnemonic.split()
    index = {word: i for i, word in enumerate(wordlist())}
    current = index[words[-1]]
    # Keep the 7 entropy bits, flip the 4 checksum bits: guaranteed mismatch.
    replacement = next(
        i for i in range(2048) if (i >> 4) == (current >> 4) and (i & 0xF) != (current & 0xF)
    )
    words[-1] = wordlist()[replacement]
    with pytest.raises(ValidationError) as exc:
        mnemonic_to_entropy(" ".join(words))
    assert exc.value.code == "bad_checksum"

    with pytest.raises(ValidationError) as exc:
        mnemonic_to_entropy(" ".join(["不是词"] * 12))
    assert exc.value.code == "unknown_word"

    with pytest.raises(ValidationError):
        mnemonic_to_entropy(" ".join(words[:5]))


def test_derivation_is_deterministic_and_uses_hkdf():
    entropy = bytes(range(16))
    seed = derive_seed(entropy)
    assert len(seed) == 32
    assert derive_seed(entropy) == seed
    assert seed != entropy * 2
    assert SigningKey(seed).verify_key == SigningKey(derive_seed(entropy)).verify_key


def test_vanity_suffix_is_found_and_recoverable():
    assert normalize_suffix("AB") == "ab"
    with pytest.raises(ValidationError):
        normalize_suffix("bad0")
    with pytest.raises(ValidationError):
        normalize_suffix("toolong1")
    # 末位只能是 a/q（base32 填充位），其他结尾必须提前拒绝。
    with pytest.raises(ValidationError) as exc:
        normalize_suffix("67c")
    assert exc.value.code == "bad_suffix"
    assert normalize_suffix("67a") == "67a"

    result = generate_vanity("a", max_seconds=20)
    assert result["address"].endswith("a")
    assert result["attempts"] >= 1
    quick = generate_vanity("67a", max_seconds=20)
    assert quick["address"].endswith("67a")
    mnemonic = result["mnemonic"]
    recovered = SigningKey(derive_seed(mnemonic_to_entropy(mnemonic)))
    assert recovered.verify_key == result["signing_key"].verify_key


def test_vanity_timeout_reports_attempts():
    with pytest.raises(ValidationError) as exc:
        generate_vanity("zzzza", max_seconds=0.2)
    assert exc.value.code == "timeout"


def test_keystore_encrypts_seed_and_requires_password(tmp_path, fast_kdf):
    path = tmp_path / "keystore.json"
    seed = os.urandom(32)
    key = SigningKey(seed)
    meta = create_keystore(path, seed, "correct horse", fast_kdf)
    assert meta["address"] == address_from_pubkey(bytes(key.verify_key))
    raw = path.read_text()
    assert seed.hex() not in raw
    assert "correct horse" not in raw
    assert oct(path.stat().st_mode & 0o777) == "0o600"

    with pytest.raises(ValidationError) as exc:
        unlock_seed(path, "wrong password")
    assert exc.value.code == "bad_password"
    assert unlock_seed(path, "correct horse") == seed
    assert read_keystore_meta(path)["pubkey"] == bytes(key.verify_key).hex()


def test_keystore_detects_tampering(tmp_path, fast_kdf):
    path = tmp_path / "keystore.json"
    create_keystore(path, os.urandom(32), "correct horse", fast_kdf)
    blob = json.loads(path.read_text())
    ciphertext = bytearray(__import__("base64").b64decode(blob["cipher"]["ciphertext"]))
    ciphertext[0] ^= 1
    blob["cipher"]["ciphertext"] = __import__("base64").b64encode(bytes(ciphertext)).decode()
    path.write_text(json.dumps(blob))
    with pytest.raises(ValidationError):
        unlock_seed(path, "correct horse")


def test_keystore_metadata_cannot_be_swapped(tmp_path, fast_kdf):
    path = tmp_path / "keystore.json"
    create_keystore(path, os.urandom(32), "correct horse", fast_kdf)
    blob = json.loads(path.read_text())
    blob["address"] = "a" * 52
    path.write_text(json.dumps(blob))
    with pytest.raises(ValidationError):
        read_keystore_meta(path)


def test_vault_auto_locks_after_inactivity(tmp_path, fast_kdf):
    now = [1000.0]
    vault = Vault(tmp_path / "keystore.json", timeout=30, clock=lambda: now[0])
    vault.create(os.urandom(32), "password123", fast_kdf)
    assert not vault.locked
    assert vault.signer().verify_key

    now[0] += 20
    assert not vault.locked
    assert vault.remaining_seconds <= 10

    now[0] += 11
    assert vault.locked
    with pytest.raises(LockedError):
        vault.signer()

    vault.unlock("password123")
    assert not vault.locked
    vault.lock()
    assert vault.locked
