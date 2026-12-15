package dev.edgeflow

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.SocketTimeoutException
import java.nio.ByteBuffer

/**
 * Speaker sync: plays the PC's audio on this device.
 *
 * Packet layout matches edgeflow/audio.py: "EFAU" | seq:u32 | ts_us:u64 |
 * rate:u32 | channels:u16 | pcm s16le. Pacing comes from AudioTrack.write()
 * blocking, never from packet arrival, so silence cannot stretch the stream.
 */
class AudioReceiver(
    private val port: Int,
    private val onLog: (String) -> Unit,
) {
    companion object {
        private const val HEADER = 22
        private const val TARGET_PACKETS = 3      // ~60 ms of jitter buffer
    }

    @Volatile private var running = false
    private var socket: DatagramSocket? = null
    private var track: AudioTrack? = null
    private var thread: Thread? = null
    private val pending = LinkedHashMap<Int, ByteArray>()
    private var nextSeq = -1
    private var rate = 48000
    private var channels = 2
    var playedFrames = 0
        private set
    var lostFrames = 0
        private set

    fun start(): Boolean {
        if (running) return true
        socket = try {
            DatagramSocket(port).apply { soTimeout = 40 }
        } catch (e: Exception) {
            onLog("audio: cannot bind UDP $port: ${e.message}")
            return false
        }
        running = true
        thread = Thread({ loop() }, "edgeflow-audio").apply { start() }
        onLog("audio: listening on UDP $port")
        return true
    }

    fun stop() {
        running = false
        thread?.join(400)
        releaseTrack()
        try { socket?.close() } catch (_: Exception) {}
        socket = null
        pending.clear()
        nextSeq = -1
        onLog("audio: stopped")
    }

    private fun ensureTrack(r: Int, ch: Int): AudioTrack? {
        track?.let { if (rate == r && channels == ch) return it }
        releaseTrack()
        rate = r
        channels = ch
        val channelMask = if (ch == 1) AudioFormat.CHANNEL_OUT_MONO
                          else AudioFormat.CHANNEL_OUT_STEREO
        val frame = ch * 2
        val minBuf = AudioTrack.getMinBufferSize(r, channelMask,
                AudioFormat.ENCODING_PCM_16BIT).coerceAtLeast(frame * 480)
        return try {
            val t = AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                        .build())
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(r)
                        .setChannelMask(channelMask)
                        .build())
                .setBufferSizeInBytes(minBuf * 2)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()
            t.play()
            track = t
            onLog("audio: track ${r} Hz, $ch ch, ${minBuf * 2} byte buffer")
            t
        } catch (e: Exception) {
            onLog("audio: cannot open AudioTrack: ${e.message}")
            null
        }
    }

    private fun releaseTrack() {
        track?.let { t ->
            try { t.stop() } catch (_: Exception) {}
            try { t.release() } catch (_: Exception) {}
        }
        track = null
    }

    private fun loop() {
        val buf = ByteArray(65535)
        val pkt = DatagramPacket(buf, buf.size)
        val sock = socket ?: return
        while (running) {
            try {
                pkt.length = buf.size
                sock.receive(pkt)
            } catch (e: SocketTimeoutException) {
                drainSilence()
                continue
            } catch (e: Exception) {
                break
            }
            val seq = parseAndQueue(buf, pkt.length) ?: continue
            flush(seq)
        }
    }

    private fun parseAndQueue(b: ByteArray, len: Int): Int? {
        if (len <= HEADER) return null
        // The PC packs the header little-endian (audio.py: "<4sIQIH"). A
        // ByteBuffer is big-endian by default, which turned 48000 Hz into
        // ~3 billion Hz - every packet failed the rate check and was dropped,
        // so speaker sync was silent.
        val bb = ByteBuffer.wrap(b, 0, len).order(java.nio.ByteOrder.LITTLE_ENDIAN)
        val magic = ByteArray(4).also { bb.get(it) }
        if (String(magic, Charsets.US_ASCII) != "EFAU") return null
        val seq = bb.int
        bb.long                                  // timestamp, unused on playback
        val r = bb.int
        val ch = bb.short.toInt()
        if (r !in 8000..192000 || ch !in 1..8) return null
        ensureTrack(r, ch) ?: return null
        val pcm = ByteArray(len - HEADER)
        bb.get(pcm)
        synchronized(pending) {
            if (nextSeq < 0) nextSeq = seq
            if (seq >= nextSeq) pending[seq] = pcm
        }
        return seq
    }

    private fun flush(_seq: Int) {
        val t = track ?: return
        synchronized(pending) {
            if (nextSeq < 0 || pending.size < TARGET_PACKETS) return
            while (true) {
                val pcm = pending.remove(nextSeq) ?: break
                try {
                    t.write(pcm, 0, pcm.size)
                    playedFrames++
                } catch (e: Exception) {
                    return
                }
                nextSeq++
            }
        }
    }

    private fun drainSilence() {
        val t = track ?: return
        val silence = ByteArray(channels * 2 * (rate / 50))   // 20 ms
        try { t.write(silence, 0, silence.size) } catch (_: Exception) {}
    }

    fun stats(): String = "played=$playedFrames lost=$lostFrames"
}
