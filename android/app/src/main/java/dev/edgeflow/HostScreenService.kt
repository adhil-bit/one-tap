package dev.edgeflow

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.Bitmap
import android.graphics.PixelFormat
import android.hardware.display.DisplayManager
import android.hardware.display.VirtualDisplay
import android.media.ImageReader
import android.media.projection.MediaProjection
import android.media.projection.MediaProjectionManager
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.util.DisplayMetrics
import android.util.Log
import android.view.WindowManager
import java.io.ByteArrayOutputStream
import java.security.SecureRandom
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.math.max
import kotlin.math.min
import org.json.JSONArray
import org.json.JSONObject

/**
 * "Use this device from your laptop": another device's browser sees this
 * screen and controls it, over the internet (or the same Wi-Fi).
 *
 * Android's screen capture (asked once, when it's switched on) feeds JPEG
 * frames to FrameHub; web/host.html runs in a tiny WebView owned by the
 * accessibility service, reads them through LocalBridge and sends them to the
 * viewer with WebRTC, exactly as the PC does. Taps and keys come back the same
 * way and go to EdgeAccessibilityService.
 */
class HostScreenService : Service() {

    companion object {
        const val ACTION_START = "dev.edgeflow.HOST_START"
        const val ACTION_STOP = "dev.edgeflow.HOST_STOP"
        private const val CH = "host"
        private const val NOTE_ID = 7
        private const val MAX_SIDE = 1280
        @Volatile var instance: HostScreenService? = null
        @Volatile var state = "off"            // off | starting | online | offline | error
        @Volatile var message = ""
        val viewers = ConcurrentHashMap<String, String>()          // id -> name
        val listeners = CopyOnWriteArrayList<() -> Unit>()

        fun start(ctx: Context, resultCode: Int, data: Intent) {
            val i = Intent(ctx, HostScreenService::class.java).setAction(ACTION_START)
                .putExtra("result", resultCode).putExtra("data", data)
            if (Build.VERSION.SDK_INT >= 26) ctx.startForegroundService(i) else ctx.startService(i)
        }

        fun stop(ctx: Context) {
            instance?.shutdown()
        }

        /** This device's ID for "from anywhere" (9 digits, made once). */
        fun hostId(ctx: Context): String {
            val p = ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE)
            var id = p.getString("host_id", "") ?: ""
            if (id.length != 9) {
                val r = SecureRandom()
                id = (100_000_000 + r.nextInt(900_000_000)).toString()
                p.edit().putString("host_id", id).apply()
            }
            return id
        }

        /** The code a viewer must type for this device. */
        fun hostCode(ctx: Context, fresh: Boolean = false): String {
            val p = ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE)
            var code = p.getString("host_code", "") ?: ""
            if (fresh || code.isEmpty()) {
                val r = SecureRandom()
                code = "%03d-%03d".format(r.nextInt(1000), r.nextInt(1000))
                p.edit().putString("host_code", code).apply()
                instance?.bridge?.push(JSONObject().put("t", "code").put("code", code))
            }
            return code
        }

        fun pretty(id: String) = id.chunked(3).joinToString(" ")

        private fun changed() = listeners.forEach { runCatching { it() } }
    }

    private val main = Handler(Looper.getMainLooper())
    private var projection: MediaProjection? = null
    private var display: VirtualDisplay? = null
    private var reader: ImageReader? = null
    private var worker: HandlerThread? = null
    private var handler: Handler? = null
    @Volatile var bridge: LocalBridge? = null
    private var bmp: Bitmap? = null
    private var capW = 0
    private var capH = 0
    private var lastFrame = 0L
    private var stopping = false
    private var lastCursor = ""

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        instance = this
        if (Build.VERSION.SDK_INT >= 26) {
            getSystemService(NotificationManager::class.java).createNotificationChannel(
                NotificationChannel(CH, "Screen sharing", NotificationManager.IMPORTANCE_LOW)
                    .apply { setShowBadge(false) })
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val n = note()
                if (Build.VERSION.SDK_INT >= 29) {
                    startForeground(NOTE_ID, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PROJECTION)
                } else {
                    startForeground(NOTE_ID, n)
                }
                val result = intent.getIntExtra("result", 0)
                val data: Intent? = if (Build.VERSION.SDK_INT >= 33) {
                    intent.getParcelableExtra("data", Intent::class.java)
                } else {
                    @Suppress("DEPRECATION") intent.getParcelableExtra("data")
                }
                if (data == null) {
                    fail("Screen sharing wasn't allowed.")
                } else {
                    begin(result, data)
                }
            }
            ACTION_STOP -> shutdown()
            else -> stopSelf()        // the system restarted us: the permission can't be reused
        }
        return START_NOT_STICKY
    }

    private fun begin(result: Int, data: Intent) {
        val acc = EdgeAccessibilityService.instance
        if (acc == null) {
            fail("Turn on edgeflow in Accessibility settings first, then try again.")
            return
        }
        try {
            val mpm = getSystemService(MediaProjectionManager::class.java)
            val mp = mpm.getMediaProjection(result, data) ?: throw IllegalStateException("no projection")
            projection = mp
            mp.registerCallback(object : MediaProjection.Callback() {
                override fun onStop() { main.post { shutdown() } }
            }, main)
            val t = HandlerThread("ef-host-frames").also { it.start() }
            worker = t
            handler = Handler(t.looper)
            makeDisplay()
            val b = LocalBridge(this) { m -> onEvent(m) }
            b.start()
            bridge = b
            acc.openHostWeb(b.url())
            setState("starting", "")
            main.postDelayed(cursorTick, 100)
        } catch (e: Exception) {
            Log.w("edgeflow", "host start failed", e)
            fail("Couldn't share the screen: ${e.message ?: e.javaClass.simpleName}")
        }
    }

    // ---------------------------------------------------------- capture
    private fun captureSize(): Pair<Int, Int> {
        val dm = DisplayMetrics()
        @Suppress("DEPRECATION")
        (getSystemService(WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(dm)
        val s = min(1f, MAX_SIDE.toFloat() / max(dm.widthPixels, dm.heightPixels))
        val w = ((dm.widthPixels * s).toInt() / 2) * 2
        val h = ((dm.heightPixels * s).toInt() / 2) * 2
        return Pair(max(w, 2), max(h, 2))
    }

    private fun makeDisplay() {
        val (w, h) = captureSize()
        if (w == capW && h == capH && display != null) return
        capW = w
        capH = h
        val old = reader
        val r = ImageReader.newInstance(w, h, PixelFormat.RGBA_8888, 2)
        r.setOnImageAvailableListener({ rd -> onImage(rd) }, handler)
        val dpi = resources.displayMetrics.densityDpi
        val d = display
        if (d == null) {
            display = projection?.createVirtualDisplay("edgeflow-host", w, h, dpi,
                DisplayManager.VIRTUAL_DISPLAY_FLAG_AUTO_MIRROR, r.surface, null, handler)
        } else {
            d.resize(w, h, dpi)
            d.surface = r.surface
        }
        reader = r
        old?.close()
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        // turned: capture the new shape (the page follows the frames' size)
        handler?.post { runCatching { makeDisplay() } }
    }

    private fun onImage(rd: ImageReader) {
        val img = try { rd.acquireLatestImage() } catch (e: Exception) { null } ?: return
        try {
            val now = SystemClock.uptimeMillis()
            val gap = if (viewers.isEmpty()) 1000L else 50L      // up to 20 a second while watched
            if (now - lastFrame < gap) return
            lastFrame = now
            val plane = img.planes[0]
            val rowPixels = plane.rowStride / plane.pixelStride
            var b = bmp
            if (b == null || b.width != rowPixels || b.height != img.height) {
                b = Bitmap.createBitmap(rowPixels, img.height, Bitmap.Config.ARGB_8888)
                bmp = b
            }
            plane.buffer.rewind()
            b!!.copyPixelsFromBuffer(plane.buffer)
            val src = if (rowPixels != img.width) Bitmap.createBitmap(b, 0, 0, img.width, img.height) else b
            val out = ByteArrayOutputStream(96 * 1024)
            src.compress(Bitmap.CompressFormat.JPEG, 62, out)   // lighter: faster to make and to send
            if (src !== b) src.recycle()
            FrameHub.put(out.toByteArray())
        } catch (e: Exception) {
            Log.w("edgeflow", "frame failed", e)
        } finally {
            img.close()
        }
    }

    // ---------------------------------------------------------- the page
    private fun config(): JSONObject {
        val ice = JSONArray()
            .put(JSONObject().put("urls", JSONArray().put("stun:stun.l.google.com:19302")
                .put("stun:stun1.l.google.com:19302")))
            .put(JSONObject().put("urls", "stun:stun.cloudflare.com:3478"))
        val prefs = getSharedPreferences(LinkService.PREFS, MODE_PRIVATE)
        return JSONObject().put("t", "config")
            .put("id", hostId(this))
            .put("code", hostCode(this))
            .put("name", prefs.getString("name", null) ?: (Build.MODEL ?: "Android"))
            .put("mode", "control")
            .put("ice", ice)
            .put("signal", JSONObject.NULL)
            .put("transports", JSONArray().put("peerjs").put("ntfy").put("mqtt"))
            .put("source", "frames")
            .put("probe", false)
            .put("w", capW).put("h", capH)
    }

    private fun onEvent(m: JSONObject) {
        when (m.optString("t")) {
            "hello" -> bridge?.push(config())
            "status" -> when (m.optString("state")) {
                "online" -> setState("online", "")
                "offline" -> setState("offline", "No internet - retrying")
                "error" -> setState("error", m.optString("msg"))
            }
            "viewer" -> {
                val id = m.optString("vid")
                if (m.optString("state") == "connected") viewers[id] = m.optString("name", "A browser")
                else viewers.remove(id)
                main.post { updateNote(); changed() }
            }
            "in" -> m.optJSONObject("ev")?.let { ev ->
                if (ev.optString("e") == "m") {
                    // the viewer's 0..1 is of the whole captured screen; the pointer's
                    // 0..1 is of the app area (without the navigation bar)
                    val dm = DisplayMetrics()
                    @Suppress("DEPRECATION")
                    (getSystemService(WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(dm)
                    val app = resources.displayMetrics
                    ev.put("x", (ev.optDouble("x", 0.5) * dm.widthPixels / max(1, app.widthPixels)).coerceIn(0.0, 1.0))
                    ev.put("y", (ev.optDouble("y", 0.5) * dm.heightPixels / max(1, app.heightPixels)).coerceIn(0.0, 1.0))
                }
                EdgeAccessibilityService.instance?.handle(ev)
            }
            "text" -> EdgeAccessibilityService.instance?.typeText(m.optString("text"))
            "log" -> Log.i("edgeflow", "host page: " + m.optString("msg"))
        }
    }

    /** Touchpad mode on the viewer needs to know where the pointer is. */
    private val cursorTick = object : Runnable {
        override fun run() {
            if (stopping) return
            val acc = EdgeAccessibilityService.instance
            if (acc != null && viewers.isNotEmpty()) {
                val c = acc.cursorNorm()
                val dm = DisplayMetrics()
                @Suppress("DEPRECATION")
                (getSystemService(WINDOW_SERVICE) as WindowManager).defaultDisplay.getRealMetrics(dm)
                val app = resources.displayMetrics
                c[0] = (c[0] * app.widthPixels / max(1, dm.widthPixels)).coerceIn(0f, 1f)
                c[1] = (c[1] * app.heightPixels / max(1, dm.heightPixels)).coerceIn(0f, 1f)
                val key = "%.4f,%.4f".format(c[0], c[1])
                if (key != lastCursor) {
                    lastCursor = key
                    bridge?.push(JSONObject().put("t", "cursor").put("x", c[0].toDouble()).put("y", c[1].toDouble()))
                }
            }
            main.postDelayed(this, 100)
        }
    }

    /** "Stop" on this device: every viewer is told, then sharing ends. */
    fun shutdown() {
        if (stopping) return
        stopping = true
        bridge?.push(JSONObject().put("t", "kick").put("why", "The device stopped sharing its screen."))
        main.removeCallbacks(cursorTick)
        main.postDelayed({
            EdgeAccessibilityService.instance?.closeHostWeb()
            bridge?.stop()
            bridge = null
            runCatching { display?.release() }
            display = null
            runCatching { reader?.close() }
            reader = null
            runCatching { projection?.stop() }
            projection = null
            worker?.quitSafely()
            worker = null
            viewers.clear()
            setState("off", "")
            removeNote()
            stopSelf()
        }, 400)
    }

    private fun fail(why: String) {
        message = why
        state = "error"
        changed()
        stopping = true
        removeNote()
        stopSelf()
    }

    private fun removeNote() {
        if (Build.VERSION.SDK_INT >= 24) {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } else {
            @Suppress("DEPRECATION")
            stopForeground(true)
        }
    }

    private fun setState(s: String, msg: String) {
        state = s
        message = msg
        main.post { updateNote(); changed() }
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        if (state != "error") state = "off"
        changed()
        super.onDestroy()
    }

    // ---------------------------------------------------------- notification
    private fun note(): Notification {
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val stop = PendingIntent.getService(this, 1,
            Intent(this, HostScreenService::class.java).setAction(ACTION_STOP),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
        val who = viewers.values.joinToString(", ")
        val text = when {
            who.isNotEmpty() -> "$who is using this screen"
            state == "online" -> "Waiting for a device · ID ${pretty(hostId(this))}"
            else -> "Starting…"
        }
        @Suppress("DEPRECATION")
        val b = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(this, CH) else Notification.Builder(this)
        return b.setSmallIcon(android.R.drawable.ic_menu_view)
            .setContentTitle("Sharing this screen")
            .setContentText(text)
            .setOngoing(true)
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(null, "Stop", stop).build())
            .build()
    }

    private fun updateNote() {
        if (stopping) return
        getSystemService(NotificationManager::class.java).notify(NOTE_ID, note())
    }
}
