package dev.edgeflow

import android.content.Context
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.app.Activity

/**
 * Minimal UI: host address, pairing code, connect / disconnect, live log.
 * Everything network-related runs on background threads.
 */
class MainActivity : Activity() {

    private lateinit var logView: TextView
    private lateinit var hostField: EditText
    private lateinit var codeField: EditText
    private lateinit var connectBtn: Button
    private var client: NetClient? = null
    private var audio: AudioReceiver? = null
    private var audioWanted = false
    private lateinit var audioBtn: Button
    private val ui = Handler(Looper.getMainLooper())

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val pad = (16 * resources.displayMetrics.density).toInt()

        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
        }
        root.addView(TextView(this).apply {
            text = "edgeflow"
            textSize = 26f
        })
        root.addView(TextView(this).apply {
            text = "Enter the PC's address and the pairing code shown by `edgeflow host`."
            textSize = 14f
        })
        hostField = EditText(this).apply {
            hint = "192.168.1.20"
            setSingleLine()
        }
        codeField = EditText(this).apply {
            hint = "482-913"
            setSingleLine()
        }
        connectBtn = Button(this).apply {
            text = "Connect"
            setOnClickListener { toggle() }
        }
        logView = TextView(this).apply {
            textSize = 12f
            setTextIsSelectable(true)
        }
        audioBtn = Button(this).apply {
            text = "Speaker sync: off"
            setOnClickListener {
                audioWanted = !audioWanted
                text = if (audioWanted) "Speaker sync: on" else "Speaker sync: off"
                if (audioWanted) startAudio() else stopAudio()
            }
        }
        root.addView(hostField)
        root.addView(codeField)
        root.addView(connectBtn)
        root.addView(audioBtn)
        root.addView(ScrollView(this).apply { addView(logView) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))

        setContentView(root)
        log("Enable the edgeflow accessibility service once: Settings -> "
                + "Accessibility -> edgeflow")
        if (EdgeAccessibilityService.isRunning) log("accessibility service: ready")
    }

    private fun toggle() {
        val running = client
        if (running != null) {
            running.close("user disconnected")
            client = null
            connectBtn.text = "Connect"
            return
        }
        val host = hostField.text.toString().trim()
        val code = codeField.text.toString().trim()
        if (host.isEmpty() || code.isEmpty()) {
            log("address and code are required")
            return
        }
        val svc = EdgeAccessibilityService.instance
        if (svc == null) {
            log("turn on the accessibility service first")
            return
        }
        val dm = resources.displayMetrics
        val c = NetClient(
            host, 47821, code,
            deviceName = android.os.Build.MODEL ?: "android",
            width = dm.widthPixels, height = dm.heightPixels,
            onEvent = { frame -> handle(frame) },
            onClosed = { why ->
                ui.post {
                    log("disconnected: $why")
                    client = null
                    connectBtn.text = "Connect"
                }
            })
        client = c
        connectBtn.text = "Disconnect"
        Thread({
            try {
                c.connect()
                ui.post {
                    log("paired with host")
                    if (audioWanted) startAudio()
                }
            } catch (e: Exception) {
                ui.post {
                    log("failed: ${e.message}")
                    client = null
                    connectBtn.text = "Connect"
                }
            }
        }, "edgeflow-connect").start()
    }

    private fun handle(frame: Frame) {
        val svc = EdgeAccessibilityService.instance ?: return
        when (frame.type) {
            Wire.INPUT -> {
                when (frame.header.optString("e")) {
                    "m" -> svc.moveTo(
                        frame.header.optDouble("x", 0.5).toFloat(),
                        frame.header.optDouble("y", 0.5).toFloat())
                    "b" -> svc.click(frame.header.optInt("d", 0) == 1)
                    "s" -> svc.scroll(frame.header.optDouble("y", 0.0).toFloat())
                    "k" -> {
                        // keys arrive as text via CLIP/type frames; hardware keys
                        // are handled below for the handful that map to actions
                        when (frame.header.optString("k")) {
                            "KEY_BACKSPACE" -> svc.back()
                            "KEY_ESC" -> svc.home()
                        }
                    }
                }
            }
            Wire.CLIP -> {
                val text = String(frame.payload, Charsets.UTF_8)
                val cm = getSystemService(CLIPBOARD_SERVICE) as android.content.ClipboardManager
                cm.setPrimaryClip(android.content.ClipData.newPlainText("edgeflow", text))
                ui.post { log("clipboard: ${text.take(40)}") }
            }
            Wire.CTRL -> {
                when (frame.header.optString("action")) {
                    "enter" -> ui.post { log("PC pointer is on this screen") }
                    "leave" -> ui.post { log("PC pointer left") }
                }
            }
        }
    }

    private fun startAudio() {
        if (audio != null) return
        audio = AudioReceiver(47822) { line -> log(line) }
        if (audio?.start() != true) {
            audio = null
            audioWanted = false
            audioBtn.text = "Speaker sync: off"
        }
    }

    private fun stopAudio() {
        audio?.stop()
        audio = null
    }

    private fun log(line: String) {
        ui.post { logView.append("$line\n") }
    }

    override fun onDestroy() {
        stopAudio()
        client?.close("activity closed")
        super.onDestroy()
    }
}
