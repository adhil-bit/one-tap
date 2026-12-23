package dev.edgeflow

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.SecureRandom
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock
import kotlin.concurrent.thread
import org.json.JSONArray
import org.json.JSONObject

/** The latest picture of this screen, as a JPEG (HostScreenService fills it). */
object FrameHub {
    private val lock = ReentrantLock()
    private val changed = lock.newCondition()
    private var frame: ByteArray? = null
    private var seq = 0          // never goes back, so a page that waits for "after N" never stalls

    fun put(jpeg: ByteArray) = lock.withLock {
        frame = jpeg
        seq++
        changed.signalAll()
    }

    /** Waits up to [ms] for a frame newer than [after]: (number, jpeg) or null. */
    fun await(after: Int, ms: Long): Pair<Int, ByteArray>? = lock.withLock {
        val end = SystemClock.uptimeMillis() + ms
        while (seq <= after || frame == null) {
            val left = end - SystemClock.uptimeMillis()
            if (left <= 0) return@withLock null
            changed.await(left, TimeUnit.MILLISECONDS)
        }
        Pair(seq, frame!!)
    }
}

/**
 * The link between this app and web/host.html running in a WebView, over plain
 * HTTP on 127.0.0.1. It mirrors tools/android_bridge_mock.py, which the tests use:
 *
 *   GET  /host.html, /common.js   the page (no token: they hold no secret)
 *   GET  /poll?t=&after=N         long poll: {"next": M, "msgs": [...]}  (config, mode, kick, cursor)
 *   POST /event?t=                one message from the page (hello, status, viewer, in, text, log)
 *   GET  /frame?t=&after=N        the newest JPEG (header X-Seq), or 204 after about a second
 */
class LocalBridge(private val ctx: Context, private val onEvent: (JSONObject) -> Unit) {
    val token: String = ByteArray(18).also { SecureRandom().nextBytes(it) }
        .joinToString("") { "%02x".format(it) }
    private val server = ServerSocket(0, 16, InetAddress.getByName("127.0.0.1"))
    val port: Int get() = server.localPort
    private val lock = ReentrantLock()
    private val changed = lock.newCondition()
    private val msgs = ArrayList<JSONObject>()
    @Volatile private var running = true

    fun url() = "http://127.0.0.1:$port/host.html?t=$token&bridge=http"

    fun start() {
        thread(name = "ef-bridge", isDaemon = true) {
            while (running) {
                val s = try { server.accept() } catch (e: Exception) { break }
                thread(isDaemon = true) { serve(s) }
            }
        }
    }

    fun stop() {
        running = false
        try { server.close() } catch (_: Exception) {}
        lock.withLock { changed.signalAll() }
    }

    fun push(m: JSONObject) = lock.withLock {
        msgs.add(m)
        changed.signalAll()
    }

    private fun serve(sock: Socket) {
        try {
            sock.soTimeout = 15000
            val inp = BufferedInputStream(sock.getInputStream())
            val head = ByteArrayOutputStream()
            var last4 = 0
            while (true) {
                val b = inp.read()
                if (b < 0) return
                head.write(b)
                last4 = (last4 shl 8) or b
                if (last4 == 0x0D0A0D0A) break
                if (head.size() > 16384) return
            }
            val lines = head.toString("ISO-8859-1").split("\r\n")
            val parts = lines[0].split(" ")
            if (parts.size < 2) return
            val method = parts[0]
            var length = 0
            for (l in lines.drop(1)) {
                val i = l.indexOf(':')
                if (i > 0 && l.substring(0, i).trim().equals("content-length", true)) {
                    length = l.substring(i + 1).trim().toIntOrNull() ?: 0
                }
            }
            val body = ByteArray(length.coerceIn(0, 1 shl 20))
            var got = 0
            while (got < body.size) {
                val n = inp.read(body, got, body.size - got)
                if (n < 0) break
                got += n
            }
            val uri = Uri.parse("http://x" + parts[1])
            val path = uri.path ?: "/"
            val out = sock.getOutputStream()
            val static = method == "GET" && (path == "/host.html" || path == "/common.js")
            if (!static && uri.getQueryParameter("t") != token) {
                reply(out, "403 Forbidden")
                return
            }
            when {
                static -> {
                    val bytes = ctx.assets.open(path.substring(1)).use { it.readBytes() }
                    reply(out, "200 OK", bytes,
                        if (path.endsWith(".html")) "text/html; charset=utf-8" else "text/javascript; charset=utf-8")
                }
                method == "POST" && path == "/event" -> {
                    // the page sends its events in batches, in order: [ {...}, {...} ]
                    val raw = String(body, 0, got, Charsets.UTF_8).trim()
                    try {
                        if (raw.startsWith("[")) {
                            val arr = JSONArray(raw)
                            for (i in 0 until arr.length()) arr.optJSONObject(i)?.let(onEvent)
                        } else onEvent(JSONObject(raw))
                    } catch (_: Exception) {}
                    reply(out, "200 OK", "{}".toByteArray(), "application/json")
                }
                method == "GET" && path == "/poll" -> {
                    val after = uri.getQueryParameter("after")?.toIntOrNull() ?: 0
                    val (next, list) = lock.withLock {
                        val end = SystemClock.uptimeMillis() + 1000
                        while (msgs.size <= after && running) {
                            val left = end - SystemClock.uptimeMillis()
                            if (left <= 0) break
                            changed.await(left, TimeUnit.MILLISECONDS)
                        }
                        val from = after.coerceIn(0, msgs.size)
                        Pair(msgs.size, JSONArray(msgs.subList(from, msgs.size).toList()))
                    }
                    val json = JSONObject().put("next", next).put("msgs", list)
                    reply(out, "200 OK", json.toString().toByteArray(), "application/json")
                }
                method == "GET" && path == "/frame" -> {
                    val after = uri.getQueryParameter("after")?.toIntOrNull() ?: 0
                    val f = FrameHub.await(after, 1000)
                    if (f == null) reply(out, "204 No Content")
                    else reply(out, "200 OK", f.second, "image/jpeg", "X-Seq: ${f.first}\r\n")
                }
                else -> reply(out, "404 Not Found")
            }
        } catch (_: Exception) {
        } finally {
            try { sock.close() } catch (_: Exception) {}
        }
    }

    private fun reply(out: OutputStream, status: String, body: ByteArray = ByteArray(0),
                      type: String = "text/plain", extra: String = "") {
        out.write(("HTTP/1.1 $status\r\nContent-Type: $type\r\nContent-Length: ${body.size}\r\n" +
            "Cache-Control: no-store\r\n${extra}Connection: close\r\n\r\n").toByteArray())
        out.write(body)
        out.flush()
    }
}
