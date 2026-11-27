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
import org.json.JSONObject
import java.io.IOException
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

data class RelayStats(val activeNodes: Int, val events: Int, val relays: Int)

class RelayClient(private val relayUrl: String, private val nodeId: String) {
    private val http = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    private fun hello(): String {
        val obj = JSONObject().put("type", "hello")
        if (nodeId.isNotBlank()) obj.put("node_id", nodeId)
        return obj.toString()
    }

    private suspend fun <T> runSocket(
        initial: (WebSocket) -> Unit,
        onMessage: (JSONObject, WebSocket, (T) -> Unit) -> Unit,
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
                Request.Builder().url(relayUrl).build(),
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

    suspend fun publish(event: Event): Boolean = withTimeout(15_000) {
        runSocket<Boolean>(
            initial = { socket ->
                socket.send(hello())
                socket.send("""{"type":"event","event":${event.toJson()}}""")
            },
            onMessage = { message, _socket, done ->
                when (message.optString("type")) {
                    "ok" -> if (message.optString("id") == event.id) {
                        done(message.optBoolean("accepted", false))
                    }
                    "error" -> done(false)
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
