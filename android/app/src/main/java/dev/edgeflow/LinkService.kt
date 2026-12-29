package dev.edgeflow

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.ContentValues
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Environment
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.provider.MediaStore
import android.provider.OpenableColumns
import java.io.File
import java.io.OutputStream
import java.util.concurrent.atomic.AtomicInteger
import org.json.JSONObject

/**
 * Keeps the link to the PC alive in the background (screen off, app closed):
 * a foreground service with a status notification, auto-reconnect, a Wi-Fi
 * lock, received files, clipboard, and the actions the PC asks for.
 */
class LinkService : Service() {

    enum class State { OFF, CONNECTING, CONNECTED, RETRYING }

    companion object {
        const val PREFS = "edgeflow"
        const val ACTION_CONNECT = "dev.edgeflow.CONNECT"
        const val ACTION_STOP = "dev.edgeflow.STOP"
        const val ACTION_RELEASE = "dev.edgeflow.RELEASE"
        private const val CH_LINK = "link"
        private const val CH_FILES = "files"
        private const val NOTE_ID = 1

        @Volatile var instance: LinkService? = null
        val listeners = LinkedHashSet<() -> Unit>()
        val logLines = ArrayList<String>()

        fun connect(ctx: Context, host: String, code: String) {
            val i = Intent(ctx, LinkService::class.java).setAction(ACTION_CONNECT)
                .putExtra("host", host).putExtra("code", code)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        fun stop(ctx: Context) {
            ctx.startService(Intent(ctx, LinkService::class.java).setAction(ACTION_STOP))
        }

        fun deviceId(ctx: Context): String {
            val p = ctx.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
            return p.getString("device_id", null) ?: java.util.UUID.randomUUID().toString()
                .take(12).also { p.edit().putString("device_id", it).apply() }
        }
    }

    private val main = Handler(Looper.getMainLooper())
    @Volatile var state = State.OFF; private set
    @Volatile var pcName = ""; private set
    @Volatile var side = ""; private set
    @Volatile var pointerHere = false; private set
    @Volatile private var wanted = false
    @Volatile private var client: NetClient? = null
    private var host = ""
    private var code = ""
    private var retryDelay = 2000L
    private var wifiLock: WifiManager.WifiLock? = null
    private var audio: AudioReceiver? = null
    private val fileSeq = AtomicInteger(1)
    private val incoming = HashMap<Int, Incoming>()

    private class Incoming(val name: String, val out: OutputStream, val uri: Uri?, val file: File?)

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26) {
            nm.createNotificationChannel(NotificationChannel(CH_LINK, "Connection",
                NotificationManager.IMPORTANCE_LOW).apply { setShowBadge(false) })
            nm.createNotificationChannel(NotificationChannel(CH_FILES, "Received files",
                NotificationManager.IMPORTANCE_DEFAULT))
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_CONNECT -> {
                host = intent.getStringExtra("host") ?: host
                code = intent.getStringExtra("code") ?: code
                getSharedPreferences(PREFS, MODE_PRIVATE).edit()
                    .putString("host", host).putString("code", code).apply()
                goForeground()
                wanted = true
                retryDelay = 2000L
                client?.close("reconnecting")
                startLink()
            }
            ACTION_STOP -> { shutdown(); return START_NOT_STICKY }
            ACTION_RELEASE -> client?.send(Wire.CTRL, JSONObject().put("action", "release"))
            null -> {   // restarted by the system after being killed
                val p = getSharedPreferences(PREFS, MODE_PRIVATE)
                host = p.getString("host", "") ?: ""
                code = p.getString("code", "") ?: ""
                if (host.isEmpty() || code.isEmpty()) { stopSelf(); return START_NOT_STICKY }
                goForeground(); wanted = true; startLink()
            }
        }
        return START_STICKY
    }

    private fun goForeground() {
        val n = buildNote()
        if (Build.VERSION.SDK_INT >= 29) {
            startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE)
        } else {
            startForeground(NOTE_ID, n)
        }
        if (wifiLock == null) {
            val wm = applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
            @Suppress("DEPRECATION")
            val mode = if (Build.VERSION.SDK_INT >= 29) WifiManager.WIFI_MODE_FULL_LOW_LATENCY
                       else WifiManager.WIFI_MODE_FULL_HIGH_PERF
            wifiLock = wm.createWifiLock(mode, "edgeflow").apply {
                setReferenceCounted(false); acquire() }
        }
    }

    // ------------------------------------------------------------------ link
    private fun startLink() {
        val dm = resources.displayMetrics
        val prefs = getSharedPreferences(PREFS, MODE_PRIVATE)
        val c = NetClient(host, 47821, code, deviceId(this),
            deviceName = prefs.getString("name", null) ?: (Build.MODEL ?: "Android"),
            width = dm.widthPixels, height = dm.heightPixels,
            edge = prefs.getString("edge", "right") ?: "right",
            onEvent = { f -> onFrame(f) },
            onClosed = { why -> onClosed(why) })
        client = c
        setState(State.CONNECTING)
        Thread({
            try {
                c.connect()
                retryDelay = 2000L
                main.post {
                    note("Connected to ${c.host}")
                    setState(State.CONNECTED)
                    shareLicense()
                    if (prefs.getBoolean("audio", false)) startAudio()
                }
            } catch (e: Exception) {
                val msg = e.message ?: e.javaClass.simpleName
                note("Could not connect: $msg")
                if (msg.contains("wrong pairing code")) {
                    main.post { wanted = false; shutdown() }
                } else {
                    main.post { scheduleRetry() }
                }
            }
        }, "edgeflow-connect").start()
    }

    private fun onClosed(why: String) {
        main.post {
            if (client?.isOpen == false) client = null
            pointerHere = false
            EdgeAccessibilityService.instance?.hideCursor()
            stopAudio()
            if (wanted && why != "reconnecting") {
                note("Connection lost ($why)")
                scheduleRetry()
            }
        }
    }

    private fun scheduleRetry() {
        if (!wanted) return
        setState(State.RETRYING)
        main.removeCallbacks(retry)
        main.postDelayed(retry, retryDelay)
        retryDelay = minOf(retryDelay * 2, 30000L)
    }

    private val retry = Runnable { if (wanted && client?.isOpen != true) startLink() }

    private fun shutdown() {
        wanted = false
        main.removeCallbacks(retry)
        client?.close("user disconnected")
        client = null
        stopAudio()
        EdgeAccessibilityService.instance?.hideCursor()
        runCatching { wifiLock?.release() }
        wifiLock = null
        setState(State.OFF)
        if (Build.VERSION.SDK_INT >= 24) stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    override fun onDestroy() {
        wanted = false
        client?.close("service stopped")
        stopAudio()
        runCatching { wifiLock?.release() }
        instance = null
        state = State.OFF
        notifyUi()
        super.onDestroy()
    }

    // ------------------------------------------------------------------ frames
    private fun onFrame(f: Frame) {
        when (f.type) {
            Wire.INPUT -> {
                val svc = EdgeAccessibilityService.instance
                if (svc == null) note("Turn on the edgeflow accessibility service")
                else svc.handle(f.header)
            }
            Wire.CLIP -> main.post {
                val text = String(f.payload, Charsets.UTF_8)
                val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
                cm.setPrimaryClip(ClipData.newPlainText("edgeflow", text))
            }
            Wire.CTRL -> onCtrl(f.header)
            Wire.FILE_OFFER -> fileStart(f.header)
            Wire.FILE_DATA -> synchronized(incoming) {
                incoming[f.header.optInt("i")]?.out?.write(f.payload)
            }
            Wire.FILE_DONE -> fileEnd(f.header)
        }
    }

    private fun onCtrl(h: JSONObject) {
        when (h.optString("action")) {
            "enter" -> { pointerHere = true; EdgeAccessibilityService.instance?.showCursor(); notifyUi() }
            "leave" -> { pointerHere = false; EdgeAccessibilityService.instance?.hideCursor(); notifyUi() }
            "layout" -> { side = h.optString("side"); notifyUi() }
            "edge_taken" -> note("The ${h.optString("side")} edge is used by ${h.optString("by")}")
            "screenshot" -> EdgeAccessibilityService.instance?.screenshot()
                ?: note("Turn on the accessibility service to take screenshots")
            "reply" -> NotifyListener.reply(this, h.optString("key"), h.optString("text"))
            "license" -> {
                if (Pricing.info(this) == null && Pricing.setLicense(this, h.optString("key"))) {
                    note("Premium license received from your PC"); notifyUi()
                }
            }
            "cam_stop" -> main.post { WebcamActivity.instance?.finish() }
        }
    }

    // ------------------------------------------------------------------ files in
    private fun fileStart(h: JSONObject) {
        val id = h.optInt("i")
        val name = File(h.optString("name", "file")).name.ifEmpty { "file" }
        try {
            val inc = if (Build.VERSION.SDK_INT >= 29) {
                val values = ContentValues().apply {
                    put(MediaStore.Downloads.DISPLAY_NAME, name)
                    put(MediaStore.Downloads.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/edgeflow")
                    put(MediaStore.Downloads.IS_PENDING, 1)
                }
                val uri = contentResolver.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, values)!!
                Incoming(name, contentResolver.openOutputStream(uri)!!, uri, null)
            } else {
                val dir = File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), "edgeflow")
                dir.mkdirs()
                val file = File(dir, name)
                Incoming(name, file.outputStream(), null, file)
            }
            synchronized(incoming) { incoming[id] = inc }
            note("Receiving $name")
        } catch (e: Exception) {
            note("Can't save $name: ${e.message}")
        }
    }

    private fun fileEnd(h: JSONObject) {
        val inc = synchronized(incoming) { incoming.remove(h.optInt("i")) } ?: return
        runCatching { inc.out.close() }
        if (Build.VERSION.SDK_INT >= 29 && inc.uri != null) {
            contentResolver.update(inc.uri, ContentValues().apply {
                put(MediaStore.Downloads.IS_PENDING, 0) }, null, null)
        }
        note("Saved ${inc.name} in Downloads/edgeflow")
        val view = Intent(Intent.ACTION_VIEW).apply {
            if (inc.uri != null) setDataAndType(inc.uri, contentResolver.getType(inc.uri))
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK)
        }
        val pi = PendingIntent.getActivity(this, inc.name.hashCode(), view,
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val n = builder(CH_FILES)
            .setSmallIcon(android.R.drawable.stat_sys_download_done)
            .setContentTitle("File from your PC")
            .setContentText(inc.name)
            .setAutoCancel(true)
            .apply { if (inc.uri != null) setContentIntent(pi) }
            .build()
        runCatching { getSystemService(NotificationManager::class.java)
            .notify(1000 + (inc.name.hashCode() and 0xFFF), n) }
    }

    // ------------------------------------------------------------------ out
    fun sendText(text: String): Boolean {
        val c = client?.takeIf { it.isOpen } ?: return false
        Thread({ c.send(Wire.CLIP, JSONObject(), text.toByteArray(Charsets.UTF_8)) }, "ef-clip").start()
        return true
    }

    fun sendBytes(name: String, data: ByteArray): Boolean {
        val c = client?.takeIf { it.isOpen } ?: return false
        c.sendFile(name, data.size.toLong(), data.inputStream(), fileSeq.getAndIncrement())
        note("Sent $name to the PC")
        return true
    }

    fun sendUris(uris: List<Uri>): Boolean {
        if (!Pricing.has(this, "files")) { note(Pricing.lockedNote("files")); return false }
        val c = client?.takeIf { it.isOpen } ?: return false
        Thread({
            for (u in uris) {
                var name = "file"; var size = -1L
                contentResolver.query(u, null, null, null, null)?.use { cur ->
                    if (cur.moveToFirst()) {
                        val ni = cur.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                        val si = cur.getColumnIndex(OpenableColumns.SIZE)
                        if (ni >= 0) name = cur.getString(ni) ?: name
                        if (si >= 0) size = cur.getLong(si)
                    }
                }
                val input = contentResolver.openInputStream(u) ?: continue
                c.sendFile(name, size, input, fileSeq.getAndIncrement())
                note("Sent $name to the PC")
            }
        }, "ef-send").start()
        return true
    }

    /** Hands this phone's valid license key to the PC (it keeps one if it has none). */
    fun shareLicense() {
        if (Pricing.info(this) == null) return
        val key = Pricing.currentKey(this)
        client?.takeIf { it.isOpen }?.let { c ->
            Thread({ c.send(Wire.CTRL, JSONObject().put("action", "license").put("key", key)) }, "ef-lic").start()
        }
    }

    /** Webcam: one JPEG frame. Returns false while the previous one is still being sent. */
    private val camBusy = java.util.concurrent.atomic.AtomicBoolean(false)
    fun sendCamFrame(jpeg: ByteArray, w: Int, h: Int): Boolean {
        val c = client?.takeIf { it.isOpen } ?: return false
        if (!camBusy.compareAndSet(false, true)) return false
        Thread({
            try { c.send(Wire.CAM, JSONObject().put("w", w).put("h", h), jpeg) } finally { camBusy.set(false) }
        }, "ef-cam").start()
        return true
    }

    fun sendCamState(on: Boolean) {
        client?.takeIf { it.isOpen }?.let { c ->
            Thread({ c.send(Wire.CTRL, JSONObject().put("action", "cam_state").put("on", on)) }, "ef-camst").start()
        }
    }

    fun sendNotification(info: JSONObject) {
        client?.takeIf { it.isOpen }?.let { c ->
            Thread({ c.send(Wire.CTRL, info.put("action", "notify")) }, "ef-notify").start()
        }
    }

    fun setEdge(edge: String) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString("edge", edge).apply()
        client?.takeIf { it.isOpen }?.let { c ->
            Thread({ c.send(Wire.CTRL, JSONObject().put("action", "set_edge").put("side", edge)) },
                "ef-edge").start()
        }
    }

    // ------------------------------------------------------------------ audio
    fun setAudio(on: Boolean) {
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putBoolean("audio", on).apply()
        if (on && state == State.CONNECTED) startAudio() else if (!on) stopAudio()
    }

    private fun startAudio() {
        if (audio != null) return
        audio = AudioReceiver(47822) { line -> note(line) }
        if (audio?.start() != true) audio = null
    }

    private fun stopAudio() {
        audio?.stop()
        audio = null
    }

    // ------------------------------------------------------------------ ui
    fun onAccessibilityChanged() = notifyUi()

    fun note(line: String) {
        synchronized(logLines) {
            logLines.add(line)
            while (logLines.size > 60) logLines.removeAt(0)
        }
        notifyUi()
    }

    private fun setState(s: State) {
        state = s
        pcName = if (s == State.CONNECTED) host else pcName
        runCatching {
            getSystemService(NotificationManager::class.java).notify(NOTE_ID, buildNote())
        }
        notifyUi()
    }

    private fun notifyUi() = main.post { listeners.toList().forEach { it() } }

    @Suppress("DEPRECATION")
    private fun builder(channel: String): Notification.Builder =
        if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, channel)
        else Notification.Builder(this)

    private fun buildNote(): Notification {
        val open = PendingIntent.getActivity(this, 0,
            Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
            PendingIntent.FLAG_IMMUTABLE)
        fun action(label: String, act: String, req: Int) = Notification.Action.Builder(
            null, label, PendingIntent.getService(this, req,
                Intent(this, LinkService::class.java).setAction(act), PendingIntent.FLAG_IMMUTABLE)
        ).build()
        val text = when (state) {
            State.CONNECTED -> "Connected to $host · ${side.ifEmpty { "right" }} edge of the PC"
            State.CONNECTING -> "Connecting to $host…"
            State.RETRYING -> "Waiting for $host - will reconnect"
            State.OFF -> "Off"
        }
        return builder(CH_LINK)
            .setSmallIcon(android.R.drawable.stat_sys_data_bluetooth)
            .setContentTitle("edgeflow")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(action("Return cursor", ACTION_RELEASE, 1))
            .addAction(action("Disconnect", ACTION_STOP, 2))
            .build()
    }
}
