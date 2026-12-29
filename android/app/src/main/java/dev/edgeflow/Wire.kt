package dev.edgeflow

import java.io.DataInputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.MessageDigest
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import org.json.JSONObject

/**
 * Mirrors edgeflow/protocol.py.
 *
 * frame = u32 bodyLen, u16 jsonLen, json header, binary payload
 */
object Wire {
    const val CHALLENGE = "challenge"
    const val AUTH = "auth"
    const val WELCOME = "welcome"
    const val REJECT = "reject"
    const val INPUT = "in"
    const val CLIP = "clip"
    const val CTRL = "ctl"
    const val FILE_OFFER = "foffer"
    const val FILE_DATA = "fdata"
    const val FILE_DONE = "fdone"
    const val CAM = "cam"        // phone camera frame (JPEG), for the PC webcam
    const val CHUNK = 256 * 1024
    const val PING = "ping"
    const val PONG = "pong"
    const val BYE = "bye"
    // remote screen (see edgeflow/screen.py)
    const val SFRAME = "sframe"
    const val SCUR = "scur"
    const val SACK = "sack"
    const val SIN = "sin"

    fun pairingKey(code: String): ByteArray {
        val norm = code.filter { it.isLetterOrDigit() }.uppercase()
        require(norm.length >= 6) { "pairing code must have 6+ characters" }
        val md = MessageDigest.getInstance("SHA-256")
        return md.digest("edgeflow-pair-v1:$norm".toByteArray(Charsets.UTF_8))
    }

    fun proof(key: ByteArray, nonce: String, deviceName: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        val msg = "edgeflow-auth:$nonce:$deviceName".toByteArray(Charsets.UTF_8)
        return mac.doFinal(msg).joinToString("") { "%02x".format(it) }
    }

    fun pack(type: String, header: JSONObject = JSONObject(), payload: ByteArray = ByteArray(0)): ByteArray {
        val h = JSONObject(header.toString())
        h.put("t", type)
        val js = h.toString().toByteArray(Charsets.UTF_8)
        val bodyLen = js.size + payload.size
        val out = ByteArray(6 + bodyLen)
        out[0] = (bodyLen ushr 24).toByte()
        out[1] = (bodyLen ushr 16).toByte()
        out[2] = (bodyLen ushr 8).toByte()
        out[3] = bodyLen.toByte()
        out[4] = (js.size ushr 8).toByte()
        out[5] = js.size.toByte()
        js.copyInto(out, 6)
        payload.copyInto(out, 6 + js.size)
        return out
    }
}

class Frame(val type: String, val header: JSONObject, val payload: ByteArray)

class FrameReader(private val input: InputStream) {
    private val din = DataInputStream(input)

    fun next(): Frame? {
        val head = ByteArray(6)
        try {
            din.readFully(head)
        } catch (e: Exception) {
            return null
        }
        val bodyLen = ((head[0].toInt() and 0xFF) shl 24) or
                ((head[1].toInt() and 0xFF) shl 16) or
                ((head[2].toInt() and 0xFF) shl 8) or
                (head[3].toInt() and 0xFF)
        val jsonLen = ((head[4].toInt() and 0xFF) shl 8) or (head[5].toInt() and 0xFF)
        val body = ByteArray(bodyLen)
        din.readFully(body)
        val header = JSONObject(String(body, 0, jsonLen, Charsets.UTF_8))
        val payload = body.copyOfRange(jsonLen, bodyLen)
        val type = header.optString("t")
        header.remove("t")
        return Frame(type, header, payload)
    }
}

/** Blocking client link to a PC host. Run on a background thread. */
class NetClient(
    val host: String,
    private val port: Int,
    private val code: String,
    private val deviceId: String,
    private val deviceName: String,
    private val width: Int,
    private val height: Int,
    private val edge: String,
    private val onEvent: (Frame) -> Unit,
    private val onClosed: (String) -> Unit,
    /** "" = sit on a screen edge; "screen" = remote screen viewer */
    private val role: String = "",
) {
    /** The PC's WELCOME header: name, w, h, caps. */
    var welcome: JSONObject = JSONObject()
        private set
    val isOpen: Boolean get() = running
    private var socket: Socket? = null
    private var out: OutputStream? = null
    @Volatile private var running = false
    val fingerprint: String = ""

    fun connect(timeoutMs: Int = 8000) {
        val s = Socket()
        s.connect(InetSocketAddress(host, port), timeoutMs)
        s.tcpNoDelay = true
        s.soTimeout = timeoutMs          // handshake must not hang forever
        socket = s
        out = s.getOutputStream()
        // Tells a TLS-capable PC at once that this is a plain client (first
        // byte 0x00, not a TLS ClientHello), so it doesn't wait to find out.
        out!!.write(Wire.pack(Wire.PING))
        out!!.flush()
        val reader = FrameReader(s.getInputStream())

        val challenge = readUntil(reader, Wire.CHALLENGE, timeoutMs)
            ?: throw IllegalStateException("no challenge from host")
        val nonce = challenge.header.optString("nonce")
        val key = Wire.pairingKey(code)
        val auth = JSONObject()
            .put("id", deviceId)
            .put("name", deviceName)
            .put("platform", "android")
            .put("w", width)
            .put("h", height)
            .put("edge", edge)
            .put("proof", Wire.proof(key, nonce, deviceName))
        if (role.isNotEmpty()) auth.put("role", role)
        out!!.write(Wire.pack(Wire.AUTH, auth))
        out!!.flush()
        val reply = readUntil(reader, Wire.WELCOME, timeoutMs)
            ?: throw IllegalStateException("no answer from the PC")
        if (reply.type == Wire.REJECT) {
            try { s.close() } catch (_: Exception) {}
            socket = null
            throw IllegalStateException("wrong pairing code")
        }
        welcome = reply.header
        s.soTimeout = 0
        running = true
        Thread({
            try {
                while (running) {
                    val f = reader.next() ?: break
                    if (f.type == Wire.PING) { send(Wire.PONG); continue }
                    if (f.type == Wire.BYE) break
                    onEvent(f)
                }
            } catch (e: Exception) {
                // fall through to close
            } finally {
                close("host closed the link")
            }
        }, "edgeflow-reader").start()
    }

    private fun readUntil(reader: FrameReader, want: String, timeoutMs: Int): Frame? {
        val end = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < end) {
            val f = reader.next() ?: return null
            if (f.type == want || f.type == Wire.REJECT) return f
        }
        return null
    }

    @Synchronized
    fun send(type: String, header: JSONObject = JSONObject(), payload: ByteArray = ByteArray(0)) {
        try {
            out?.write(Wire.pack(type, header, payload))
            out?.flush()
        } catch (e: Exception) {
            close("send failed")
        }
    }

    /** Send a file (blocking; call off the UI thread). */
    fun sendFile(name: String, size: Long, input: java.io.InputStream, fileId: Int) {
        send(Wire.FILE_OFFER, JSONObject().put("i", fileId).put("name", name).put("size", size))
        val buf = ByteArray(Wire.CHUNK)
        var sent = 0L
        input.use { ins ->
            while (true) {
                val n = ins.read(buf)
                if (n <= 0) break
                send(Wire.FILE_DATA, JSONObject().put("i", fileId), buf.copyOf(n))
                sent += n
            }
        }
        send(Wire.FILE_DONE, JSONObject().put("i", fileId).put("name", name).put("size", sent))
    }

    fun close(why: String = "closed") {
        if (!running && socket == null) return
        running = false
        try { socket?.close() } catch (_: Exception) {}
        socket = null
        onClosed(why)
    }
}
