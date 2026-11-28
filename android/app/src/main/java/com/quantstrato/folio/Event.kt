package com.quantstrato.folio

import org.json.JSONObject

/**
 * Wire-compatible with the Python core:
 *   id  = sha256(canonical_json([0,pubkey,created_at,kind,tags,content]))
 *   sig = Ed25519_sign(sha256 bytes)
 */
data class Event(
    val id: String,
    val pubkey: String,
    val createdAt: Long,
    val kind: Int,
    val tags: List<List<String>>,
    val content: String,
    val sig: String,
) {
    val address: String = base32(hexToBytes(pubkey) ?: ByteArray(0))

    fun canonical(): String = buildString {
        append("[0,")
        append(jsonQuote(pubkey))
        append(',')
        append(createdAt)
        append(',')
        append(kind)
        append(',')
        append(tagsJson(tags))
        append(',')
        append(jsonQuote(content))
        append(']')
    }

    fun computeId(): String = hex(sha256(canonical().toByteArray(Charsets.UTF_8)))

    fun toJson(): String = buildString {
        append("{\"id\":")
        append(jsonQuote(id))
        append(",\"pubkey\":")
        append(jsonQuote(pubkey))
        append(",\"created_at\":")
        append(createdAt)
        append(",\"kind\":")
        append(kind)
        append(",\"tags\":")
        append(tagsJson(tags))
        append(",\"content\":")
        append(jsonQuote(content))
        append(",\"sig\":")
        append(jsonQuote(sig))
        append('}')
    }

    fun parentEvent(): Event? {
        val raw = tags.firstOrNull { it.size >= 2 && it[0] == "parent" }?.get(1) ?: return null
        return runCatching { Event.parse(JSONObject(raw)) }.getOrNull()
    }

    fun targetId(): String? {
        return tags.firstOrNull { it.size >= 2 && it[0] == "e" }?.get(1)
    }

    fun title(): String {
        return tags.firstOrNull { it.size >= 2 && it[0] == "title" }?.get(1) ?: ""
    }

    companion object {
        fun create(
            seed: ByteArray,
            pubkeyHex: String,
            kind: Int,
            content: String,
            tags: List<List<String>>,
            title: String = "",
            createdAt: Long = System.currentTimeMillis() / 1000L,
        ): Event {
            require(content.length <= 5000) { "content too long" }
            var finalTags = tags
            if (kind == 1) {
                val cleanTitle = title.trim().ifBlank {
                    content.trim().lineSequence().firstOrNull()?.take(30) ?: "无标题"
                }
                require(cleanTitle.length <= 30) { "title too long" }
                finalTags = listOf(listOf("title", cleanTitle)) +
                    tags.filterNot { it.isNotEmpty() && it[0] == "title" }
            }
            val base = Event(
                id = "",
                pubkey = pubkeyHex,
                createdAt = createdAt,
                kind = kind,
                tags = finalTags,
                content = content,
                sig = "",
            )
            val id = base.computeId()
            val digest = hexToBytes(id) ?: error("bad id")
            val signature = hex(signDigest(seed, digest))
            return base.copy(id = id, sig = signature)
        }

        fun reply(seed: ByteArray, pubkeyHex: String, parent: Event, content: String): Event {
            val ancestors = mutableListOf<String>()
            var cursor = parent.parentEvent()
            while (cursor != null && ancestors.size < 16) {
                if (cursor.id !in ancestors) ancestors.add(cursor.id)
                cursor = cursor.parentEvent()
            }
            val tags = mutableListOf(listOf("parent", parent.toJson()))
            ancestors.forEach { tags.add(listOf("e", it)) }
            return create(seed, pubkeyHex, 2, content, tags)
        }

        fun deletion(seed: ByteArray, pubkeyHex: String, targetId: String): Event {
            return create(seed, pubkeyHex, 5, "", listOf(listOf("e", targetId)))
        }

        fun feature(
            seed: ByteArray,
            pubkeyHex: String,
            targetId: String,
            unfeature: Boolean = false,
        ): Event {
            return create(
                seed,
                pubkeyHex,
                if (unfeature) 9 else 8,
                "",
                listOf(listOf("e", targetId)),
            )
        }

        fun parse(obj: JSONObject?): Event? {
            if (obj == null) return null
            return try {
                val id = obj.getString("id")
                val pubkey = obj.getString("pubkey")
                val createdAt = obj.getLong("created_at")
                val kind = obj.getInt("kind")
                val content = obj.getString("content")
                val sig = obj.getString("sig")
                val tagsArray = obj.getJSONArray("tags")
                val tags = mutableListOf<List<String>>()
                for (i in 0 until tagsArray.length()) {
                    val tagArray = tagsArray.getJSONArray(i)
                    val tag = mutableListOf<String>()
                    for (j in 0 until tagArray.length()) tag.add(tagArray.getString(j))
                    tags.add(tag)
                }
                if (id.length != 64 || pubkey.length != 64 || sig.length != 128) return null
                if (content.length > 5000 || kind !in setOf(1, 2, 5, 6, 7, 8, 9)) return null
                if (kind == 1) {
                    val titles = tags.filter { it.size >= 2 && it[0] == "title" }
                    if (titles.size != 1) return null
                    if (titles[0][1].trim().length !in 1..30) return null
                }
                val event = Event(id, pubkey, createdAt, kind, tags, content, sig)
                if (event.computeId() != id) return null
                val pubkeyBytes = hexToBytes(pubkey) ?: return null
                val digest = hexToBytes(id) ?: return null
                val signature = hexToBytes(sig) ?: return null
                if (!verifyDigest(pubkeyBytes, digest, signature)) return null
                event
            } catch (_: Exception) {
                null
            }
        }
    }
}

fun jsonQuote(value: String): String {
    val out = StringBuilder(value.length + 2)
    out.append('"')
    for (ch in value) {
        when (ch) {
            '"' -> out.append("\\\"")
            '\\' -> out.append("\\\\")
            '\n' -> out.append("\\n")
            '\r' -> out.append("\\r")
            '\t' -> out.append("\\t")
            '\b' -> out.append("\\b")
            '\u000C' -> out.append("\\f")
            else -> if (ch < ' ') out.append("\\u%04x".format(ch.code)) else out.append(ch)
        }
    }
    out.append('"')
    return out.toString()
}

fun tagsJson(tags: List<List<String>>): String {
    // Canonical JSON uses compact separators (",") -- joinToString's default
    // is ", " (with a space), which would break id compatibility with the
    // Python core's json.dumps(separators=(",", ":")).
    return tags.joinToString(separator = ",", prefix = "[", postfix = "]") { tag ->
        tag.joinToString(separator = ",", prefix = "[", postfix = "]") { jsonQuote(it) }
    }
}
