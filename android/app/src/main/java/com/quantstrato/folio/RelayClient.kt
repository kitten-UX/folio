package com.quantstrato.folio

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

data class RelayStats(val activeNodes: Int, val events: Int, val relays: Int)

/** Long-lived relay subscription delivering live events to a callback. */
class Subscription(
    private val relayUrl: String,
    private val nodeId: String,
    private val filterJson: String,
    private val onEvent: (Event) -> Unit,
) : Thread("folio-subscription") {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    @Volatile
    private var stopped: Boolean = false
    @Volatile
    private var dead: Boolean = false
    private var socket: WebSocket? = null

    fun stopSafely() {
        stopped = true
        socket?.cancel()
    }

    override fun run() {
        var backoff = 2_000L
        while (!stopped) {
            dead = false
            val deliverable = AtomicBoolean(false)
            try {
                val request = Request.Builder().url(relayUrl).build()
                val ws = http.newWebSocket(request, object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        backoff = 2_000L
                        val hello = JSONObject().put("type", "hello")
                        if (nodeId.isNotBlank()) hello.put("node_id", nodeId)
                        webSocket.send(hello.toString())
                        webSocket.send(
                            JSONObject()
                                .put("type", "req")
                                .put("sub_id", "live")
                                .put("limit", 50)
                                .put("filter", JSONObject(filterJson))
                                .toString(),
                        )
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        if (stopped || deliverable.get()) return
                        val message = runCatching { JSONObject(text) }.getOrNull() ?: return
                        if (message.optString("type") == "event") {
                            val parsed = Event.parse(message.optJSONObject("event")) ?: return
                            // Deliver outside the OkHttp reader thread callback
                            // chain so a slow consumer never blocks the socket.
                            synchronized(this@Subscription) {
                                if (!deliverable.get()) onEvent(parsed)
                            }
                        }
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        dead = true
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        dead = true
                    }
                })
                socket = ws
                while (!stopped && !dead) {
                    Thread.sleep(200)
                }
                ws.cancel()
            } catch (_: Exception) {
                // fall through to reconnect
            }
            if (stopped) break
            try {
                Thread.sleep(backoff)
            } catch (_: InterruptedException) {
                break
            }
            backoff = (backoff * 3 / 2).coerceAtMost(30_000L)
        }
    }
}

class RelayClient(
    private val relayUrl: String,
    private val nodeId: String,
    private val deviceId: String = "",
) {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private fun hello(): String {
        val obj = JSONObject().put("type", "hello")
        if (nodeId.isNotBlank()) {
            obj.put("node_id", nodeId)
            if (deviceId.isNotBlank()) obj.put("device_id", deviceId)
        }
        return obj.toString()
    }

    fun subscribe(filterJson: String, onEvent: (Event) -> Unit): Subscription {
        return Subscription(relayUrl, nodeId, filterJson, onEvent)
    }

    private suspend fun <T> runSocket(
        initial: (WebSocket) -> Unit,
        onMessage: (JSONObject, WebSocket, (T) -> Unit) -> Unit,
        relayOverride: String? = null,
    ): T = withContext(Dispatchers.IO) {
        suspendCancellableCoroutine { continuation ->
            val finished = AtomicBoolean(false)
            fun finish(value: T) {
                if (finished.compareAndSet(false, true) && continuation.isActive) {
                    continuation.resume(value)
                }
            }
            fun fail(error: Throwable) {
                if (finished.compareAndSet(false, true) && continuation.isActive) {
                    continuation.resumeWithException(error)
                }
            }

            val socket = http.newWebSocket(
                Request.Builder().url(relayOverride ?: relayUrl).build(),
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) {
                        try {
                            initial(webSocket)
                        } catch (error: Exception) {
                            fail(error)
                            webSocket.cancel()
                        }
                    }

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        if (finished.get()) return
                        val message = runCatching { JSONObject(text) }.getOrNull() ?: return
                        onMessage(message, webSocket) { value ->
                            webSocket.close(1000, null)
                            finish(value)
                        }
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        fail(t)
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                        if (!finished.get()) fail(IOException("relay closed: $code $reason"))
                    }
                },
            )
            continuation.invokeOnCancellation { socket.cancel() }
        }
    }

    suspend fun pull(limit: Int = 30): List<Event> = withTimeout(15_000) {
        val events = mutableListOf<Event>()
        runSocket<List<Event>>(
            initial = { socket ->
                socket.send(hello())
                socket.send(
                    JSONObject()
                        .put("type", "pull")
                        .put("sub_id", "android")
                        .put("limit", limit.coerceIn(1, 100))
                        .toString(),
                )
            },
            onMessage = { message, _socket, done ->
                when (message.optString("type")) {
                    "event" -> {
                        if (message.optString("sub_id") == "android") {
                            Event.parse(message.optJSONObject("event"))?.let(events::add)
                        }
                    }
                    "eose" -> done(events.toList())
                    "error" -> done(events.toList())
                }
            },
        )
    }

    suspend fun publish(event: Event): Pair<Boolean, String> = withTimeout(15_000) {
        runSocket<Pair<Boolean, String>>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"event","event":${event.toJson()}}""")
            },
            onMessage = { message, _socket, done ->
                when (message.optString("type")) {
                    "ok" -> if (message.optString("id") == event.id) {
                        done(
                            Pair(
                                message.optBoolean("accepted", false),
                                message.optString("message", ""),
                            ),
                        )
                    }
                    "error" -> done(Pair(false, message.optString("message", "relay error")))
                }
            },
        )
    }

    suspend fun relays(): List<String> = withTimeout(10_000) {
        runSocket<List<String>>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"relays"}""")
            },
            onMessage = { message, _socket, done ->
                if (message.optString("type") == "relays") {
                    val result = mutableListOf<String>()
                    val array = message.optJSONArray("relays")
                    if (array != null) {
                        for (i in 0 until minOf(array.length(), 100)) {
                            val item = array.optJSONObject(i)
                            val url = item?.optString("url") ?: array.optString(i)
                            if (url.startsWith("ws://") || url.startsWith("wss://")) result.add(url)
                        }
                    }
                    done(result)
                }
            },
        )
    }

    suspend fun stats(): RelayStats = withTimeout(10_000) {
        runSocket<RelayStats>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"stats"}""")
            },
            onMessage = { message, _socket, done ->
                if (message.optString("type") == "stats") {
                    done(
                        RelayStats(
                            activeNodes = message.optInt("active_nodes", 0),
                            events = message.optInt("events", 0),
                            relays = message.optInt("relays", 0),
                        ),
                    )
                }
            },
        )
    }

    suspend fun presence(): Boolean = withTimeout(8_000) {
        runSocket<Boolean>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"presence"}""")
            },
            onMessage = { message, _socket, done ->
                if (message.optString("type") == "ok") done(true)
            },
        )
    }

    /** Online nodes known to the relay, as connectable ws:// URLs. */
    suspend fun peers(): List<String> = withTimeout(10_000) {
        runSocket<List<String>>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"peers"}""")
            },
            onMessage = { message, _socket, done ->
                if (message.optString("type") == "peers") {
                    val result = mutableListOf<String>()
                    val array = message.optJSONArray("peers")
                    if (array != null) {
                        for (i in 0 until array.length()) {
                            val peer = array.optJSONObject(i) ?: continue
                            val addresses = peer.optJSONArray("addresses") ?: continue
                            for (j in 0 until addresses.length()) {
                                val raw = addresses.optString(j).trim()
                                if (raw.isEmpty()) continue
                                val url = if (raw.startsWith("ws://") || raw.startsWith("wss://")) {
                                    raw
                                } else {
                                    "ws://$raw"
                                }
                                if (!result.contains(url)) result.add(url)
                            }
                        }
                    }
                    done(result.take(8))
                }
            },
        )
    }

    /** Direct node-to-node fetch: node_req -> node_events. */
    suspend fun exchangeFromPeer(nodeUrl: String, limit: Int = 50): List<Event> = withTimeout(12_000) {
        val events = mutableListOf<Event>()
        runSocket<List<Event>>(
            relayOverride = nodeUrl,
            initial = { socket ->
                socket.send(
                    JSONObject()
                        .put("type", "node_req")
                        .put("limit", limit.coerceIn(1, 200))
                        .put("kinds", JSONArray(listOf(1, 2, 5, 6, 8, 9)))
                        .toString(),
                )
            },
            onMessage = { message, _socket, done ->
                when (message.optString("type")) {
                    "node_events" -> {
                        val array = message.optJSONArray("events")
                        if (array != null) {
                            for (i in 0 until array.length()) {
                                Event.parse(array.optJSONObject(i))?.let(events::add)
                            }
                        }
                        done(events.toList())
                    }
                    "error" -> done(events.toList())
                }
            },
        )
    }

    suspend fun hold(ids: List<String>): Boolean = withTimeout(10_000) {
        if (ids.isEmpty()) return@withTimeout true
        val array = org.json.JSONArray()
        ids.take(200).forEach { array.put(it) }
        runSocket<Boolean>(
            initial = { socket ->
                socket.send(hello())
                socket.send(JSONObject().put("type", "hold").put("ids", array).toString())
            },
            onMessage = { message, _socket, done ->
                if (message.optString("type") == "ok") done(true)
            },
        )
    }
}
