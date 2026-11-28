"""可选密码 keystore 与双字词助记词的回归测试。"""

import os

import pytest
from nacl.signing import SigningKey

from core.keystore import create_keystore, keystore_encrypted, unlock_seed
from core.mnemonic import (
    entropy_to_pairs,
    generate_mnemonic,
    key_from_mnemonic,
    mnemonic_to_entropy,
    pairs_to_entropy,
)

FAST_KDF = {"time_cost": 1, "memory_cost": 8192, "parallelism": 1}


def test_passwordless_keystore(tmp_path):
    path = tmp_path / "keystore.json"
    seed = os.urandom(32)
    meta = create_keystore(path, seed, "", FAST_KDF)
    assert meta["pubkey"] == bytes(SigningKey(seed).verify_key).hex()
    assert keystore_encrypted(path) is False
    assert unlock_seed(path, "") == seed
    assert unlock_seed(path, "anything") == seed


def test_password_keystore_still_encrypted(tmp_path):
    path = tmp_path / "keystore.json"
    seed = os.urandom(32)
    create_keystore(path, seed, "correct horse", FAST_KDF)
    assert keystore_encrypted(path) is True
    with pytest.raises(Exception):
        unlock_seed(path, "")
    assert unlock_seed(path, "correct horse") == seed


def test_pair_mnemonic_roundtrip():
    mnemonic, entropy = generate_mnemonic(12, "pair")
    assert len(mnemonic) == 24
    assert pairs_to_entropy(mnemonic) == entropy
    assert mnemonic_to_entropy(mnemonic) == entropy
    assert mnemonic_to_entropy(" ".join(mnemonic[i : i + 2] for i in range(0, 24, 2))) == entropy
    key_from_mnemonic(mnemonic)


def test_pair_mnemonic_24():
    mnemonic, entropy = generate_mnemonic(24, "pair")
    assert len(mnemonic) == 48
    assert mnemonic_to_entropy(mnemonic) == entropy


def test_pair_matches_words_encoding():
    entropy = bytes(range(16))
    words_text = entropy_to_pairs(entropy)
    # 与标准词表相同熵应恢复出相同 entropy
    assert pairs_to_entropy(words_text) == entropy
