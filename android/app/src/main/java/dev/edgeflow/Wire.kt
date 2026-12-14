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
    const val PING = "ping"
    const val PONG = "pong"
    const val BYE = "bye"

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
    private val host: String,
    private val port: Int,
    private val code: String,
    private val deviceName: String,
    private val width: Int,
    private val height: Int,
    private val onEvent: (Frame) -> Unit,
    private val onClosed: (String) -> Unit,
) {
    private var socket: Socket? = null
    private var out: OutputStream? = null
    @Volatile private var running = false
    val fingerprint: String = ""

    fun connect(timeoutMs: Int = 8000) {
        val s = Socket()
        s.connect(InetSocketAddress(host, port), timeoutMs)
        s.tcpNoDelay = true
        socket = s
        out = s.getOutputStream()
        val reader = FrameReader(s.getInputStream())

        val challenge = readUntil(reader, Wire.CHALLENGE, timeoutMs)
            ?: throw IllegalStateException("no challenge from host")
        val nonce = challenge.header.optString("nonce")
        val key = Wire.pairingKey(code)
        val auth = JSONObject()
            .put("id", java.util.UUID.randomUUID().toString().take(8))
            .put("name", deviceName)
            .put("platform", "android")
            .put("w", width)
            .put("h", height)
            .put("proof", Wire.proof(key, nonce, deviceName))
        out!!.write(Wire.pack(Wire.AUTH, auth))
        out!!.flush()
        val reply = readUntil(reader, Wire.WELCOME, timeoutMs)
            ?: throw IllegalStateException("pairing rejected (wrong code?)")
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

    fun close(why: String = "closed") {
        if (!running && socket == null) return
        running = false
        try { socket?.close() } catch (_: Exception) {}
        socket = null
        onClosed(why)
    }
}
