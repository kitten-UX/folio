package com.quantstrato.folio

import android.content.Context
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

data class ProtectServer(val host: String, val port: Int, val key: String, val note: String = "")

data class Profile(val name: String = "", val about: String = "", val avatar: String = "")

class ForumViewModel(context: Context) {
    companion object {
        const val DEFAULT_RELAY = "ws://56.10.14.116:7700"
    }

    private val appContext = context.applicationContext
    private val prefs = appContext.getSharedPreferences("folio", Context.MODE_PRIVATE)
    private val store = IdentityStore(appContext)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private val deleted = mutableSetOf<String>()
    private val pendingTombstones = mutableMapOf<String, String>()
    private var subscription: Subscription? = null

    var identity by mutableStateOf(store.load())
        private set
    var accounts by mutableStateOf(store.accounts())
        private set
    var activeAccountIndex by mutableStateOf(store.activeIndex())
        private set
    val deviceId: String = prefs.getString("device_id", null) ?: run {
        val fresh = List(8) { "0123456789abcdef".random() }.joinToString("")
        prefs.edit().putString("device_id", fresh).apply()
        fresh
    }

    private fun client(): RelayClient = RelayClient(relayUrl, identity.address, deviceId)

    var relayUrl by mutableStateOf(prefs.getString("relay_url", DEFAULT_RELAY) ?: DEFAULT_RELAY)
        private set
    var events by mutableStateOf<List<Event>>(emptyList())
        private set
    var knownRelays by mutableStateOf(loadKnownRelays())
        private set
    var featured by mutableStateOf<Set<String>>(loadFeatured())
        private set
    var follows by mutableStateOf(loadFollows())
        private set
    var protectServers by mutableStateOf(loadProtectServers())
        private set
    var notes by mutableStateOf(loadNotes())
        private set
    var activeNodes by mutableStateOf(0)
        private set
    var busy by mutableStateOf(false)
        private set
    var message by mutableStateOf<String?>(null)
        private set

    init {
        scope.launch {
            while (isActive) {
                runCatching { client().presence() }
                delay(30_000)
            }
        }
        startSubscription()
        refresh()
    }

    private fun startSubscription() {
        subscription?.stopSafely()
        val client = client()
        val sub = client.subscribe("""{"kinds":[1,2,5,6,8,9]}""") { event ->
            scope.launch(Dispatchers.Main) { merge(listOf(event)) }
        }
        sub.start()
        subscription = sub
    }

    // -------------------------------------------------------------- accounts
    fun switchAccount(index: Int) {
        if (busy) return
        try {
            identity = store.switchTo(index)
            afterAccountChange("已切换账号 ${identity.fingerprint}")
        } catch (error: Exception) {
            message = "切换失败：${error.message ?: "未知错误"}"
        }
    }

    fun newAccount() {
        if (busy) return
        identity = store.createNew()
        afterAccountChange("已创建新账号 ${identity.fingerprint}")
    }

    fun importAccount(mnemonicText: String) {
        if (busy) return
        try {
            identity = store.importMnemonic(mnemonicText)
            afterAccountChange("已导入账号 ${identity.fingerprint}")
        } catch (error: Exception) {
            message = "导入失败：${error.message ?: "助记词无效"}"
        }
    }

    fun exportMnemonic(): String = store.mnemonicOf(identity)

    private fun afterAccountChange(text: String) {
        activeAccountIndex = store.activeIndex()
        accounts = store.accounts()
        events = emptyList()
        deleted.clear()
        pendingTombstones.clear()
        startSubscription()
        message = text
        refresh()
    }

    // --------------------------------------------------------------- profile
    fun profileOf(pubkeyHex: String): Profile {
        val profileEvent = events.lastOrNull { it.kind == 6 && it.pubkey == pubkeyHex }
            ?: return Profile()
        return runCatching {
            val obj = JSONObject(profileEvent.content)
            Profile(
                name = obj.optString("name"),
                about = obj.optString("about"),
                avatar = obj.optString("avatar"),
            )
        }.getOrDefault(Profile())
    }

    fun publishProfile(name: String, about: String, avatar: String) {
        if (busy) return
        val cleanName = name.trim()
        if (cleanName.isEmpty() || cleanName.length > 64) {
            message = "昵称必须为 1-64 字"
            return
        }
        if (about.length > 500) {
            message = "简介不能超过 500 字"
            return
        }
        busy = true
        scope.launch {
            try {
                val content = JSONObject()
                    .put("name", cleanName)
                    .put("avatar", avatar.trim())
                    .put("about", about.trim())
                    .toString()
                val event = Event.create(identity.seed, identity.pubkeyHex, 6, content, emptyList())
                val (accepted, reason) = client().publish(event)
                if (accepted) {
                    merge(listOf(event))
                    message = "资料已发布"
                } else {
                    message = "资料发布失败：${reason.ifBlank { "中继拒绝" }}"
                }
            } catch (error: Exception) {
                message = "资料发布失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    // ---------------------------------------------------------------- state
    fun clearMessage() {
        message = null
    }

    /** Copy canonical/id debug data to the clipboard for bad_id diagnosis. */
    private fun copyEventDebug(event: Event) {
        try {
            val clipboard = appContext.getSystemService(android.content.Context.CLIPBOARD_SERVICE)
                as android.content.ClipboardManager
            clipboard.setPrimaryClip(
                android.content.ClipData.newPlainText(
                    "event-debug",
                    "ID=${event.id}\nCANON=${event.canonical()}",
                ),
            )
        } catch (_: Exception) {
        }
    }

    fun isDeleted(eventId: String): Boolean = deleted.contains(eventId)

    fun isFeatured(eventId: String): Boolean = featured.contains(eventId)

    fun isFollowing(address: String): Boolean = follows.contains(address)

    fun getNote(address: String): String = notes[address] ?: ""

    fun setNote(address: String, note: String) {
        val next = notes.toMutableMap()
        if (note.isBlank()) next.remove(address) else next[address] = note
        notes = next
        prefs.edit().putString("notes", JSONObject(next).toString()).apply()
    }

    fun follow(address: String) {
        val next = follows + address
        follows = next
        prefs.edit().putString("follows", next.joinToString("\n")).apply()
        message = "已关注 $address"
    }

    fun unfollow(address: String) {
        val next = follows - address
        follows = next
        prefs.edit().putString("follows", next.joinToString("\n")).apply()
        message = "已取消关注"
    }

    fun feature(event: Event) {
        if (event.pubkey != identity.pubkeyHex) {
            message = "只能置顶自己的内容"
            return
        }
        if (busy) return
        busy = true
        scope.launch {
            try {
                val unfeature = featured.contains(event.id)
                val tombstone = Event.feature(identity.seed, identity.pubkeyHex, event.id, unfeature)
                val (accepted, reason) = client().publish(tombstone)
                if (accepted) {
                    featured = if (unfeature) featured - event.id else featured + event.id
                    prefs.edit().putString("featured", featured.joinToString("\n")).apply()
                    message = if (unfeature) "已取消置顶" else "置顶广播已发布"
                } else {
                    message = "置顶失败：${reason.ifBlank { "中继拒绝" }}"
                }
            } catch (error: Exception) {
                message = "置顶失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun saveProtectServers(servers: List<ProtectServer>) {
        protectServers = servers
        val array = JSONArray()
        servers.forEach {
            array.put(
                JSONObject()
                    .put("host", it.host)
                    .put("port", it.port)
                    .put("key", it.key)
                    .put("note", it.note),
            )
        }
        prefs.edit().putString("protect_servers", array.toString()).apply()
        message = "保护服务器已保存"
    }

    fun protect(event: Event, server: ProtectServer? = null) {
        if (busy) return
        val target = server ?: protectServers.firstOrNull()
            ?: ProtectServer("56.10.14.116", 7701, "")
        busy = true
        scope.launch {
            try {
                val body = JSONObject()
                    .put("event", JSONObject(event.toJson()))
                    .put("key", target.key)
                val result = withContext(Dispatchers.IO) {
                    val connection = URL("http://${target.host}:${target.port}/protect")
                        .openConnection() as HttpURLConnection
                    connection.requestMethod = "POST"
                    connection.connectTimeout = 8000
                    connection.readTimeout = 8000
                    connection.doOutput = true
                    connection.setRequestProperty("Content-Type", "application/json")
                    connection.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
                    val code = connection.responseCode
                    val text = (if (code in 200..299) connection.inputStream else connection.errorStream)
                        ?.bufferedReader()?.readText().orEmpty()
                    Triple(code, text, null as String?)
                }
                message = if (result.first in 200..299) "保护成功" else "保护失败 ${result.first}"
            } catch (error: Exception) {
                message = "保护失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun refresh() {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val client = client()
                // Relay pull returns protected data first; normal content
                // arrives live via the subscription.
                val pulled = client.pull(50)
                merge(pulled)
                runCatching { activeNodes = client.stats().activeNodes }
                runCatching {
                    val discovered = client.relays()
                    rememberRelays(discovered)
                }
                message = if (pulled.isEmpty()) "已同步（新内容会实时到达）" else "同步 ${pulled.size} 条保护内容"
            } catch (error: Exception) {
                message = "连接失败：${error.message ?: "未知错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun post(title: String, content: String, onDone: () -> Unit = {}) {
        val text = content.trim()
        if (text.isEmpty()) {
            message = "内容不能为空"
            return
        }
        if (title.trim().isEmpty()) {
            message = "标题不能为空"
            return
        }
        if (title.trim().length > 30) {
            message = "标题不能超过 30 字"
            return
        }
        if (busy) return
        busy = true
        scope.launch {
            try {
                val event = Event.create(
                    identity.seed,
                    identity.pubkeyHex,
                    1,
                    text,
                    emptyList(),
                    title = title.trim(),
                )
                val (accepted, reason) = client().publish(event)
                if (accepted) {
                    merge(listOf(event))
                    message = "已发布"
                    onDone()
                } else {
                    if (reason.startsWith("bad_id")) copyEventDebug(event)
                    message = "中继拒绝：${reason.ifBlank { "未知原因" }}（调试数据已复制）"
                }
            } catch (error: Exception) {
                message = "发布失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun reply(parent: Event, content: String, onDone: () -> Unit = {}) {
        val text = content.trim()
        if (text.isEmpty()) {
            message = "内容不能为空"
            return
        }
        if (busy) return
        busy = true
        scope.launch {
            try {
                val event = Event.reply(identity.seed, identity.pubkeyHex, parent, text)
                val (accepted, reason) = client().publish(event)
                if (accepted) {
                    merge(listOf(event))
                    message = "已回复"
                    onDone()
                } else {
                    message = "中继拒绝回复：${reason.ifBlank { "未知原因" }}"
                }
            } catch (error: Exception) {
                message = "回复失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun delete(event: Event) {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val tombstone = Event.deletion(identity.seed, identity.pubkeyHex, event.id)
                val (accepted, reason) = client().publish(tombstone)
                if (accepted) {
                    deleted.add(event.id)
                    events = events.filterNot { it.id == event.id }
                    message = "已发布删除墓碑"
                } else {
                    message = "删除失败：${reason.ifBlank { "中继拒绝" }}"
                }
            } catch (error: Exception) {
                message = "删除失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    fun updateRelay(value: String) {
        val url = value.trim().trimEnd('/')
        if (!url.startsWith("ws://") && !url.startsWith("wss://")) {
            message = "中继地址必须以 ws:// 或 wss:// 开头"
            return
        }
        relayUrl = url
        prefs.edit().putString("relay_url", url).apply()
        message = "中继已保存"
        startSubscription()
        refresh()
    }

    fun discover() {
        if (busy) return
        busy = true
        scope.launch {
            try {
                val found = client().relays()
                rememberRelays(found)
                message = if (found.isEmpty()) "没有发现其他中继" else "发现 ${found.size} 个中继"
            } catch (error: Exception) {
                message = "发现失败：${error.message ?: "网络错误"}"
            } finally {
                busy = false
            }
        }
    }

    private fun loadKnownRelays(): List<String> {
        return (prefs.getString("known_relays", "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.startsWith("ws://") || it.startsWith("wss://") }
            .distinct()
            .take(20)
    }

    private fun loadFeatured(): Set<String> {
        return (prefs.getString("featured", "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.length == 64 }
            .toSet()
    }

    private fun loadFollows(): Set<String> {
        return (prefs.getString("follows", "") ?: "")
            .split('\n')
            .map { it.trim() }
            .filter { it.length == 52 }
            .toSet()
    }

    private fun loadProtectServers(): List<ProtectServer> {
        val raw = prefs.getString("protect_servers", null) ?: return emptyList()
        return runCatching {
            val array = JSONArray(raw)
            (0 until array.length()).mapNotNull { index ->
                val item = array.optJSONObject(index) ?: return@mapNotNull null
                val host = item.optString("host").trim()
                val port = item.optInt("port", 7701)
                if (host.isEmpty() || port !in 1..65535) return@mapNotNull null
                ProtectServer(host, port, item.optString("key"), item.optString("note"))
            }
        }.getOrDefault(emptyList())
    }

    private fun loadNotes(): Map<String, String> {
        val raw = prefs.getString("notes", null) ?: return emptyMap()
        return runCatching {
            val obj = JSONObject(raw)
            obj.keys().asSequence().associateWith { obj.optString(it) }
        }.getOrDefault(emptyMap())
    }

    private fun rememberRelays(urls: List<String>) {
        val merged = (knownRelays + urls + relayUrl)
            .filter { it.startsWith("ws://") || it.startsWith("wss://") }
            .distinct()
            .take(20)
        knownRelays = merged
        prefs.edit().putString("known_relays", merged.joinToString("\n")).apply()
    }

    private fun merge(incoming: List<Event>) {
        val byId = events.associateBy { it.id }.toMutableMap()
        incoming.filter { it.kind == 8 || it.kind == 9 }.forEach { featureEvent ->
            val targetId = featureEvent.targetId() ?: return@forEach
            val target = byId[targetId]
            if (target == null || target.pubkey == featureEvent.pubkey) {
                featured = if (featureEvent.kind == 8) featured + targetId else featured - targetId
                prefs.edit().putString("featured", featured.joinToString("\n")).apply()
            }
        }
        incoming.filter { it.kind == 5 }.forEach { tombstone ->
            val targetId = tombstone.targetId() ?: return@forEach
            val target = byId[targetId]
            if (target != null && target.pubkey == tombstone.pubkey) {
                deleted.add(targetId)
                byId.remove(targetId)
            } else if (target == null) {
                pendingTombstones[targetId] = tombstone.pubkey
            }
        }
        incoming.filter { it.kind == 1 || it.kind == 2 || it.kind == 6 }.forEach { event ->
            if (deleted.contains(event.id)) return@forEach
            val pending = pendingTombstones[event.id]
            if (pending != null) {
                if (pending == event.pubkey) {
                    deleted.add(event.id)
                    pendingTombstones.remove(event.id)
                    byId.remove(event.id)
                    return@forEach
                }
                pendingTombstones.remove(event.id)
            }
            byId[event.id] = event
        }
        // Keep the local cache bounded.
        events = byId.values.sortedByDescending { it.createdAt }.take(500)
    }
}
