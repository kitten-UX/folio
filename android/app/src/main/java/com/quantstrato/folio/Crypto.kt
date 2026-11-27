package com.quantstrato.folio

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import java.security.KeyStore
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class Identity(val seed: ByteArray, val pubkey: ByteArray) {
    val pubkeyHex: String = hex(pubkey)
    val address: String = base32(pubkey)
    val fingerprint: String = address.takeLast(8)
}

fun hex(bytes: ByteArray): String = buildString(bytes.size * 2) {
    for (byte in bytes) append("%02x".format(byte.toInt() and 0xff))
}

fun hexToBytes(value: String): ByteArray? {
    if (value.length % 2 != 0) return null
    val out = ByteArray(value.length / 2)
    for (i in out.indices) {
        val high = Character.digit(value[i * 2], 16)
        val low = Character.digit(value[i * 2 + 1], 16)
        if (high < 0 || low < 0) return null
        out[i] = ((high shl 4) or low).toByte()
    }
    return out
}

fun sha256(bytes: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(bytes)

fun identityFromSeed(seed: ByteArray): Identity {
    require(seed.size == 32) { "seed must be 32 bytes" }
    val privateKey = Ed25519PrivateKeyParameters(seed, 0)
    val publicKey = privateKey.generatePublicKey().encoded
    return Identity(seed.copyOf(), publicKey)
}

fun signDigest(seed: ByteArray, digest: ByteArray): ByteArray {
    val signer = Ed25519Signer()
    signer.init(true, Ed25519PrivateKeyParameters(seed, 0))
    signer.update(digest, 0, digest.size)
    return signer.generateSignature()
}

fun verifyDigest(pubkey: ByteArray, digest: ByteArray, signature: ByteArray): Boolean {
    return try {
        val verifier = Ed25519Signer()
        verifier.init(false, Ed25519PublicKeyParameters(pubkey, 0))
        verifier.update(digest, 0, digest.size)
        verifier.verifySignature(signature)
    } catch (_: Exception) {
        false
    }
}

private const val BASE32_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"

fun base32(data: ByteArray): String {
    val out = StringBuilder()
    var buffer = 0
    var bits = 0
    for (byte in data) {
        buffer = (buffer shl 8) or (byte.toInt() and 0xff)
        bits += 8
        while (bits >= 5) {
            out.append(BASE32_ALPHABET[(buffer shr (bits - 5)) and 31])
            bits -= 5
        }
    }
    if (bits > 0) {
        out.append(BASE32_ALPHABET[(buffer shl (5 - bits)) and 31])
    }
    return out.toString()
}

fun pubkeyFromAddress(address: String): ByteArray? {
    val value = address.trim().lowercase()
    if (value.length != 52 || value.any { it !in BASE32_ALPHABET }) return null
    val out = ByteArray(32)
    var buffer = 0
    var bits = 0
    var index = 0
    for (ch in value) {
        buffer = (buffer shl 5) or BASE32_ALPHABET.indexOf(ch)
        bits += 5
        if (bits >= 8 && index < out.size) {
            out[index] = ((buffer shr (bits - 8)) and 0xff).toByte()
            index += 1
            bits -= 8
        }
    }
    return if (index == out.size) out else null
}

/**
 * Android-only MVP identity storage.  The seed is generated on device and
 * wrapped by an AES-GCM key held in Android Keystore.  This build does not
 * implement mnemonic export; clearing app data loses the identity.
 */
class IdentityStore(context: Context) {
    private val prefs = context.getSharedPreferences("folio", Context.MODE_PRIVATE)
    private val alias = "folio_seed_key"
    private var cached: Identity? = null

    fun load(): Identity {
        cached?.let { return it }
        val stored = prefs.getString("seed", null)
        val seed = if (stored == null) {
            val fresh = ByteArray(32).also { SecureRandom().nextBytes(it) }
            prefs.edit().putString("seed", encrypt(fresh)).apply()
            fresh
        } else {
            try {
                decrypt(stored)
            } catch (_: Exception) {
                val fresh = ByteArray(32).also { SecureRandom().nextBytes(it) }
                prefs.edit().putString("seed", encrypt(fresh)).apply()
                fresh
            }
        }
        return identityFromSeed(seed).also { cached = it }
    }

    private fun key(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = keyStore.getEntry(alias, null) as? KeyStore.SecretKeyEntry
        if (existing != null) return existing.secretKey
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                alias,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    private fun encrypt(data: ByteArray): String {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, key())
        val encrypted = cipher.doFinal(data)
        val combined = cipher.iv + encrypted
        return Base64.encodeToString(combined, Base64.NO_WRAP)
    }

    private fun decrypt(value: String): ByteArray {
        val combined = Base64.decode(value, Base64.NO_WRAP)
        require(combined.size > 12) { "bad ciphertext" }
        val iv = combined.copyOfRange(0, 12)
        val ciphertext = combined.copyOfRange(12, combined.size)
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.DECRYPT_MODE, key(), GCMParameterSpec(128, iv))
        return cipher.doFinal(ciphertext)
    }
}
