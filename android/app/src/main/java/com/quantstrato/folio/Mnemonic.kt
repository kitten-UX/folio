package com.quantstrato.folio

import android.content.Context
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * BIP39 Chinese mnemonics with the same HKDF-SHA256 derivation as the
 * Python core (core/mnemonic.py).  Wire-compatible: a mnemonic created on
 * the desktop can be imported here and vice versa.
 */
object Mnemonic {
    private const val HKDF_SALT = "forum.mnemonic.v1"
    private const val HKDF_INFO = "ed25519-seed"
    private const val ENTROPY_BITS_12 = 128
    private const val ENTROPY_BITS_24 = 256

    @Volatile
    private var words: List<String>? = null

    fun wordlist(context: Context): List<String> {
        words?.let { return it }
        val loaded = context.assets.open("chinese_simplified.txt")
            .bufferedReader(Charsets.UTF_8)
            .readText()
            .split(Regex("\\s+"))
            .filter { it.isNotBlank() }
        require(loaded.size == 2048) { "wordlist must contain 2048 words" }
        words = loaded
        return loaded
    }

    private fun bits(bytes: ByteArray): String = buildString {
        for (b in bytes) {
            for (i in 7 downTo 0) append((b.toInt() shr i) and 1)
        }
    }

    private fun bytesFromBits(bitsText: String): ByteArray {
        val out = ByteArray(bitsText.length / 8)
        for (i in out.indices) {
            var value = 0
            for (j in 0 until 8) value = (value shl 1) or (bitsText[i * 8 + j] - '0')
            out[i] = value.toByte()
        }
        return out
    }

    fun entropyToMnemonic(context: Context, entropy: ByteArray): String {
        require(entropy.size in listOf(16, 32)) { "entropy must be 16 or 32 bytes" }
        val checksumLen = entropy.size * 8 / 32
        val stream = bits(entropy) + bits(sha256(entropy)).take(checksumLen)
        val list = wordlist(context)
        return stream.chunked(11).joinToString(" ") { chunk -> list[chunk.toInt(2)] }
    }

    fun mnemonicToEntropy(context: Context, text: String): ByteArray {
        val wordList = text.trim().replace("\u3000", " ").split(Regex("\\s+")).filter { it.isNotBlank() }
        require(wordList.size == 12 || wordList.size == 24) { "助记词必须是 12 或 24 个词" }
        val list = wordlist(context)
        val index = wordList.associate { word ->
            val position = list.indexOf(word)
            require(position >= 0) { "包含未知助记词：$word" }
            word to position
        }
        val entropyBits = if (wordList.size == 12) ENTROPY_BITS_12 else ENTROPY_BITS_24
        val checksumLen = entropyBits / 32
        val stream = wordList.joinToString("") { "%011b".format(index[it]!!) }
        require(stream.length == entropyBits + checksumLen) { "助记词格式错误" }
        val entropy = bytesFromBits(stream.take(entropyBits))
        val expected = bits(sha256(entropy)).take(checksumLen)
        require(stream.drop(entropyBits) == expected) { "助记词校验失败" }
        return entropy
    }

    fun generate(context: Context, wordCount: Int = 12): Pair<String, ByteArray> {
        val size = if (wordCount == 24) 32 else 16
        val entropy = ByteArray(size).also { java.security.SecureRandom().nextBytes(it) }
        return entropyToMnemonic(context, entropy) to entropy
    }

    /** HKDF-SHA256(entropy) -> 32-byte Ed25519 seed, identical to Python. */
    fun deriveSeed(entropy: ByteArray): ByteArray {
        require(entropy.size in listOf(16, 32)) { "entropy must be 16 or 32 bytes" }
        val prk = hmacSha256(HKDF_SALT.toByteArray(Charsets.UTF_8), entropy)
        val okm = ByteArrayOutputStream32()
        var block = ByteArray(0)
        var counter = 1
        while (okm.size < 32) {
            val input = block + HKDF_INFO.toByteArray(Charsets.UTF_8) + byteArrayOf(counter.toByte())
            block = hmacSha256(prk, input)
            okm.append(block)
            counter += 1
        }
        return okm.takeBytes(32)
    }

    fun seedFromMnemonic(context: Context, text: String): ByteArray {
        return deriveSeed(mnemonicToEntropy(context, text))
    }

    private fun hmacSha256(key: ByteArray, data: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(data)
    }

    fun sha256(bytes: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(bytes)
}

/** Small growable byte buffer (avoids pulling in extra deps). */
private class ByteArrayOutputStream32(initial: Int = 32) {
    private var buffer = ByteArray(initial)
    var size: Int = 0
        private set

    fun append(bytes: ByteArray) {
        if (size + bytes.size > buffer.size) {
            buffer = buffer.copyOf(maxOf(buffer.size * 2, size + bytes.size))
        }
        bytes.copyInto(buffer, size)
        size += bytes.size
    }

    fun takeBytes(count: Int): ByteArray = buffer.copyOf(count)
}
