package dev.edgeflow

import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.util.DisplayMetrics
import android.view.Gravity
import android.view.KeyCharacterMap
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.ViewGroup
import android.view.WindowManager
import android.view.inputmethod.BaseInputConnection
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.view.inputmethod.InputMethodManager
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import java.util.concurrent.Executors
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sign
import org.json.JSONObject

/**
 * Remote screen: see the PC's screen on this phone/tablet and control it,
 * like AnyDesk on the same Wi-Fi. Mirrors edgeflow/screen.py.
 *
 * Touch mode:    tap = click, hold = right-click, drag = drag,
 *                two fingers = scroll, pinch = zoom.
 * Touchpad mode: slide = move the pointer, tap = click,
 *                two-finger tap = right-click, two fingers = scroll.
 */
class RemoteScreenActivity : Activity() {

    companion object {
        fun open(ctx: Context) {
            ctx.startActivity(Intent(ctx, RemoteScreenActivity::class.java))
        }

        /** Android key code -> evdev key name (edgeflow/events.py). */
        val KEYS: Map<Int, String> by lazy {
            val m = HashMap<Int, String>()
            for (i in 0 until 26) m[KeyEvent.KEYCODE_A + i] = "KEY_" + ('A' + i)
            for (i in 0 until 10) m[KeyEvent.KEYCODE_0 + i] = "KEY_$i"
            for (i in 0 until 12) m[KeyEvent.KEYCODE_F1 + i] = "KEY_F${i + 1}"
            m[KeyEvent.KEYCODE_ENTER] = "KEY_ENTER"
            m[KeyEvent.KEYCODE_NUMPAD_ENTER] = "KEY_ENTER"
            m[KeyEvent.KEYCODE_DEL] = "KEY_BACKSPACE"
            m[KeyEvent.KEYCODE_FORWARD_DEL] = "KEY_DELETE"
            m[KeyEvent.KEYCODE_TAB] = "KEY_TAB"
            m[KeyEvent.KEYCODE_SPACE] = "KEY_SPACE"
            m[KeyEvent.KEYCODE_ESCAPE] = "KEY_ESC"
            m[KeyEvent.KEYCODE_DPAD_UP] = "KEY_UP"
            m[KeyEvent.KEYCODE_DPAD_DOWN] = "KEY_DOWN"
            m[KeyEvent.KEYCODE_DPAD_LEFT] = "KEY_LEFT"
            m[KeyEvent.KEYCODE_DPAD_RIGHT] = "KEY_RIGHT"
            m[KeyEvent.KEYCODE_MOVE_HOME] = "KEY_HOME"
            m[KeyEvent.KEYCODE_MOVE_END] = "KEY_END"
            m[KeyEvent.KEYCODE_PAGE_UP] = "KEY_PAGEUP"
            m[KeyEvent.KEYCODE_PAGE_DOWN] = "KEY_PAGEDOWN"
            m[KeyEvent.KEYCODE_INSERT] = "KEY_INSERT"
            m[KeyEvent.KEYCODE_SYSRQ] = "KEY_SYSRQ"
            m[KeyEvent.KEYCODE_CAPS_LOCK] = "KEY_CAPSLOCK"
            m[KeyEvent.KEYCODE_SHIFT_LEFT] = "KEY_LEFTSHIFT"
            m[KeyEvent.KEYCODE_SHIFT_RIGHT] = "KEY_RIGHTSHIFT"
            m[KeyEvent.KEYCODE_CTRL_LEFT] = "KEY_LEFTCTRL"
            m[KeyEvent.KEYCODE_CTRL_RIGHT] = "KEY_RIGHTCTRL"
            m[KeyEvent.KEYCODE_ALT_LEFT] = "KEY_LEFTALT"
            m[KeyEvent.KEYCODE_ALT_RIGHT] = "KEY_RIGHTALT"
            m[KeyEvent.KEYCODE_META_LEFT] = "KEY_LEFTMETA"
            m[KeyEvent.KEYCODE_META_RIGHT] = "KEY_RIGHTMETA"
            m[KeyEvent.KEYCODE_MINUS] = "KEY_MINUS"
            m[KeyEvent.KEYCODE_EQUALS] = "KEY_EQUAL"
            m[KeyEvent.KEYCODE_LEFT_BRACKET] = "KEY_LEFTBRACE"
            m[KeyEvent.KEYCODE_RIGHT_BRACKET] = "KEY_RIGHTBRACE"
            m[KeyEvent.KEYCODE_BACKSLASH] = "KEY_BACKSLASH"
            m[KeyEvent.KEYCODE_SEMICOLON] = "KEY_SEMICOLON"
            m[KeyEvent.KEYCODE_APOSTROPHE] = "KEY_APOSTROPHE"
            m[KeyEvent.KEYCODE_GRAVE] = "KEY_GRAVE"
            m[KeyEvent.KEYCODE_COMMA] = "KEY_COMMA"
            m[KeyEvent.KEYCODE_PERIOD] = "KEY_DOT"
            m[KeyEvent.KEYCODE_SLASH] = "KEY_SLASH"
            m
        }
        private val MODIFIERS = setOf("KEY_LEFTCTRL", "KEY_LEFTALT", "KEY_LEFTMETA",
            "KEY_LEFTSHIFT", "KEY_RIGHTCTRL", "KEY_RIGHTALT", "KEY_RIGHTMETA", "KEY_RIGHTSHIFT")
    }

    private lateinit var ui: Ui
    private val prefs by lazy { getSharedPreferences(LinkService.PREFS, MODE_PRIVATE) }
    private val main = Handler(Looper.getMainLooper())
    private val sender = Executors.newSingleThreadExecutor()

    @Volatile private var client: NetClient? = null
    @Volatile private var ready = false
    @Volatile private var endReason: String? = null
    @Volatile private var leaving = false
    private var viewOnly = false
    private var touchpad = false
    private var pcName = ""
    private var framesThisSecond = 0
    private var fps = 0

    private lateinit var screen: ScreenView
    private lateinit var statusPill: TextView
    private lateinit var hint: TextView
    private lateinit var keysRow: HorizontalScrollView
    private lateinit var modeChip: TextView
    private lateinit var fitChip: TextView
    private lateinit var kbChip: TextView
    private lateinit var overlay: LinearLayout
    private lateinit var overlayTitle: TextView
    private lateinit var overlayText: TextView
    private lateinit var overlaySpin: ProgressBar
    private lateinit var overlayActions: LinearLayout
    private val stickyChips = HashMap<String, TextView>()
    private val sticky = LinkedHashSet<String>()     // modifiers held from the keys row
    private var keyboardShown = false

    // ------------------------------------------------------------ lifecycle
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ui = Ui(this)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.statusBarColor = Color.BLACK
        window.navigationBarColor = Color.BLACK
        touchpad = prefs.getBoolean("screen_touchpad", false)
        setContentView(build())
        connect()
        main.postDelayed(object : Runnable {
            override fun run() {
                fps = framesThisSecond
                framesThisSecond = 0
                renderStatus()
                if (!isFinishing) main.postDelayed(this, 1000)
            }
        }, 1000)
    }

    override fun onDestroy() {
        leaving = true
        releaseSticky()
        val c = client
        client = null
        ready = false
        main.removeCallbacksAndMessages(null)
        sender.execute { c?.close("viewer closed") }
        sender.shutdown()
        super.onDestroy()
    }

    // ------------------------------------------------------------- layout
    private fun build(): View {
        val root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)
        screen = ScreenView(this)
        root.addView(screen, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))

        // top: status + hint
        val top = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(ui.dp(12), ui.dp(10), ui.dp(12), 0)
        }
        statusPill = chipText("Connecting…").apply { textSize = 12f }
        top.addView(statusPill, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        hint = chipText("").apply {
            textSize = 13f
            visibility = View.GONE
        }
        top.addView(hint, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            topMargin = ui.dp(8)
        })
        root.addView(top, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            Gravity.TOP or Gravity.START))

        // bottom: special keys (with the keyboard) + toolbar
        val bottom = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(ui.dp(8), 0, ui.dp(8), ui.dp(10))
        }
        val keys = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        for (m in listOf("Ctrl" to "KEY_LEFTCTRL", "Alt" to "KEY_LEFTALT",
                         "Win" to "KEY_LEFTMETA", "Shift" to "KEY_LEFTSHIFT")) {
            val c = chip(m.first) { toggleSticky(m.second) }
            stickyChips[m.second] = c
            keys.addView(c, chipLp())
        }
        for (k in listOf("Esc" to "KEY_ESC", "Tab" to "KEY_TAB", "←" to "KEY_LEFT",
                         "↑" to "KEY_UP", "↓" to "KEY_DOWN", "→" to "KEY_RIGHT",
                         "Del" to "KEY_DELETE", "Home" to "KEY_HOME", "End" to "KEY_END",
                         "PgUp" to "KEY_PAGEUP", "PgDn" to "KEY_PAGEDOWN",
                         "F5" to "KEY_F5", "PrtSc" to "KEY_SYSRQ")) {
            keys.addView(chip(k.first) { tapKey(k.second) }, chipLp())
        }
        keysRow = HorizontalScrollView(this).apply {
            isHorizontalScrollBarEnabled = false
            addView(keys)
            visibility = View.GONE
        }
        bottom.addView(keysRow, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
            bottomMargin = ui.dp(8)
        })
        val bar = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        bar.addView(chip("✕  Close") { finish() }, chipLp())
        kbChip = chip("⌨  Keyboard") { toggleKeyboard() }
        bar.addView(kbChip, chipLp())
        modeChip = chip("") {
            touchpad = !touchpad
            prefs.edit().putBoolean("screen_touchpad", touchpad).apply()
            renderMode()
            showHint()
        }
        bar.addView(modeChip, chipLp())
        fitChip = chip("Fit screen") { screen.resetZoom() }.apply { visibility = View.GONE }
        bar.addView(fitChip, chipLp())
        bottom.addView(bar, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        root.addView(bottom, FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            Gravity.BOTTOM))

        // centre: connecting / error card
        overlay = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            setPadding(ui.dp(24), ui.dp(22), ui.dp(24), ui.dp(20))
            background = ui.rounded(ui.p.card, 20)
        }
        overlaySpin = ProgressBar(this)
        overlay.addView(overlaySpin, LinearLayout.LayoutParams(ui.dp(36), ui.dp(36)))
        overlayTitle = ui.text("", 18f, ui.p.text, true).apply { gravity = Gravity.CENTER }
        overlay.addView(overlayTitle, ui.lp(top = 10))
        overlayText = ui.caption("").apply { gravity = Gravity.CENTER }
        overlay.addView(overlayText, ui.lp(top = 6))
        overlayActions = ui.hbox().apply { gravity = Gravity.CENTER }
        overlay.addView(overlayActions, ui.lp(top = 16))
        root.addView(overlay, FrameLayout.LayoutParams(ui.dp(340),
            ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER))

        renderMode()
        return root
    }

    private fun chipText(label: String) = TextView(this).apply {
        text = label
        textSize = 14f
        setTextColor(Color.WHITE)
        gravity = Gravity.CENTER
        setPadding(ui.dp(14), ui.dp(8), ui.dp(14), ui.dp(8))
        background = ui.rounded(0xCC1A1D24.toInt(), 18)
    }

    private fun chip(label: String, onClick: () -> Unit) = chipText(label).apply {
        minHeight = ui.dp(40)
        isClickable = true
        background = ui.ripple(ui.rounded(0xCC1A1D24.toInt(), 18), 0x33FFFFFF)
        setOnClickListener { onClick() }
    }

    private fun chipLp() = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply {
        marginStart = ui.dp(4)
        marginEnd = ui.dp(4)
    }

    private fun renderMode() {
        modeChip.text = if (touchpad) "🖱  Touchpad" else "👆  Touch"
    }

    private fun renderStatus() {
        if (!ready) return
        val bits = mutableListOf(pcName)
        if (viewOnly) bits += "view only"
        bits += "$fps fps"
        statusPill.text = bits.joinToString("  ·  ")
    }

    private fun showHint() {
        hint.text = when {
            viewOnly -> "View only: the PC doesn't allow control. Pinch to zoom."
            touchpad -> "Slide = move pointer  ·  Tap = click  ·  Two-finger tap = right-click  ·  " +
                "Two fingers = scroll"
            else -> "Tap = click  ·  Hold = right-click  ·  Drag = drag  ·  " +
                "Two fingers = scroll  ·  Pinch = zoom"
        }
        hint.visibility = View.VISIBLE
        main.removeCallbacks(hideHint)
        main.postDelayed(hideHint, 6000)
    }

    private val hideHint = Runnable { hint.visibility = View.GONE }

    private fun showOverlay(title: String, text: String, busy: Boolean, retry: Boolean) {
        overlay.visibility = View.VISIBLE
        overlaySpin.visibility = if (busy) View.VISIBLE else View.GONE
        overlayTitle.text = title
        overlayText.text = text
        overlayActions.removeAllViews()
        if (retry) {
            overlayActions.addView(ui.button("Try again") { connect() })
            overlayActions.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
        }
        if (!busy) overlayActions.addView(ui.button("Close", "ghost") { finish() })
    }

    // --------------------------------------------------------- networking
    private fun connect() {
        val host = prefs.getString("host", "") ?: ""
        val code = prefs.getString("code", "") ?: ""
        if (host.isEmpty() || code.isEmpty()) {
            showOverlay("Pick your PC first",
                "Connect to your PC on the edgeflow home screen, then open its screen here.",
                busy = false, retry = false)
            return
        }
        endReason = null
        ready = false
        showOverlay("Opening your PC's screen…", host, busy = true, retry = false)
        statusPill.text = "Connecting…"
        val dm = DisplayMetrics()
        @Suppress("DEPRECATION")
        windowManager.defaultDisplay.getRealMetrics(dm)
        val name = prefs.getString("name", null) ?: (Build.MODEL ?: "Android")
        Thread({
            val c = NetClient(host, 47821, code, LinkService.deviceId(this), name,
                dm.widthPixels, dm.heightPixels, "", { f -> onFrame(f) }, { why -> onClosed(why) },
                role = "screen")
            client = c
            try {
                c.connect()
            } catch (e: Exception) {
                client = null
                main.post {
                    if (!leaving) showOverlay("Can't reach your PC",
                        (e.message ?: "connection failed") + "\n\nIs edgeflow running on the PC, " +
                            "on the same Wi-Fi as this device?", busy = false, retry = true)
                }
                return@Thread
            }
            val caps = c.welcome.optJSONArray("caps")?.toString() ?: ""
            if (!caps.contains("\"screen\"")) {
                endReason = "This PC's edgeflow is too old for remote screen. " +
                    "Install the latest version on the PC."
                c.close("PC app too old")
                return@Thread
            }
            pcName = c.welcome.optString("name", host)
            ready = true
            main.post {
                overlay.visibility = View.GONE
                renderStatus()
                showHint()
            }
        }, "edgeflow-screen").start()
    }

    /** Reader thread. */
    private fun onFrame(f: Frame) {
        when (f.type) {
            Wire.SFRAME -> {
                val seq = f.header.optInt("seq")
                val w = f.header.optInt("w")
                val h = f.header.optInt("h")
                val opts = BitmapFactory.Options().apply {
                    inMutable = true
                    inBitmap = screen.takeSpare(w, h)
                }
                var bmp: Bitmap? = try {
                    BitmapFactory.decodeByteArray(f.payload, 0, f.payload.size, opts)
                } catch (e: IllegalArgumentException) {
                    null
                }
                if (bmp == null) {
                    bmp = BitmapFactory.decodeByteArray(f.payload, 0, f.payload.size,
                        BitmapFactory.Options().apply { inMutable = true })
                }
                val cx = f.header.optDouble("cx", -1.0).toFloat()
                val cy = f.header.optDouble("cy", -1.0).toFloat()
                if (bmp == null) {
                    ack(seq)      // never stall the stream on one bad frame
                    return
                }
                val b: Bitmap = bmp
                main.post { screen.show(b, seq, cx, cy) }
            }
            Wire.SCUR -> {
                val x = f.header.optDouble("x", -1.0).toFloat()
                val y = f.header.optDouble("y", -1.0).toFloat()
                main.post { screen.setCursor(x, y) }
            }
            Wire.CTRL -> when (f.header.optString("action")) {
                "screen" -> {
                    val only = f.header.optString("mode") == "view"
                    main.post {
                        val changed = only != viewOnly
                        viewOnly = only
                        renderStatus()
                        if (changed && ready) showHint()
                    }
                }
                "screen_error" -> { endReason = f.header.optString("why") }
            }
        }
    }

    private fun onClosed(why: String) {
        main.post {
            client = null
            ready = false
            if (leaving || isFinishing) return@post
            statusPill.text = "Disconnected"
            val reason = endReason
            if (reason != null) {
                showOverlay("Remote screen ended", reason, busy = false, retry = true)
            } else {
                showOverlay("Disconnected", "The link to your PC closed ($why).",
                    busy = false, retry = true)
            }
        }
    }

    private fun ack(seq: Int) {
        val c = client ?: return
        try {
            sender.execute { c.send(Wire.SACK, JSONObject().put("seq", seq)) }
        } catch (_: Exception) {}
    }

    private fun send(header: JSONObject) {
        val c = client ?: return
        if (!ready || viewOnly) return
        try {
            sender.execute { c.send(Wire.SIN, header) }
        } catch (_: Exception) {}
    }

    private fun sendEv(ev: JSONObject) = send(JSONObject().put("ev", ev))

    fun move(nx: Float, ny: Float) = sendEv(JSONObject().put("e", "m")
        .put("x", nx.coerceIn(0f, 1f).toDouble()).put("y", ny.coerceIn(0f, 1f).toDouble()))

    fun button(b: Int, down: Boolean) =
        sendEv(JSONObject().put("e", "b").put("b", b).put("d", if (down) 1 else 0))

    fun click(b: Int) {
        button(b, true)
        button(b, false)
        releaseSticky()
    }

    fun scroll(sx: Int, sy: Int) = sendEv(JSONObject().put("e", "s").put("x", sx).put("y", sy))

    private fun key(name: String, down: Boolean) =
        sendEv(JSONObject().put("e", "k").put("k", name).put("d", if (down) 1 else 0))

    fun tapKey(name: String) {
        key(name, true)
        key(name, false)
        releaseSticky()
    }

    fun sendText(text: String) {
        if (text.isEmpty()) return
        send(JSONObject().put("text", text))
        releaseSticky()
    }

    // ---------------------------------------------------- sticky modifiers
    private fun toggleSticky(k: String) {
        if (viewOnly || !ready) return
        if (sticky.remove(k)) key(k, false) else {
            sticky.add(k)
            key(k, true)
        }
        renderSticky()
    }

    private fun releaseSticky() {
        if (sticky.isEmpty()) return
        for (k in sticky.reversed()) key(k, false)
        sticky.clear()
        main.post { renderSticky() }
    }

    private fun renderSticky() {
        for ((k, chip) in stickyChips) {
            chip.background = ui.ripple(ui.rounded(
                if (k in sticky) ui.p.accent else 0xCC1A1D24.toInt(), 18), 0x33FFFFFF)
        }
    }

    // ----------------------------------------------------------- keyboard
    private fun toggleKeyboard() {
        val imm = getSystemService(INPUT_METHOD_SERVICE) as InputMethodManager
        keyboardShown = !keyboardShown
        if (keyboardShown) {
            screen.requestFocus()
            @Suppress("DEPRECATION")
            imm.showSoftInput(screen, InputMethodManager.SHOW_FORCED)
            keysRow.visibility = View.VISIBLE
        } else {
            imm.hideSoftInputFromWindow(screen.windowToken, 0)
            keysRow.visibility = View.GONE
            releaseSticky()
        }
        kbChip.text = if (keyboardShown) "⌨  Hide keys" else "⌨  Keyboard"
    }

    /** Physical keyboards (a tablet's keyboard cover): send real key presses
     *  so shortcuts like Ctrl+C work on the PC. */
    override fun dispatchKeyEvent(e: KeyEvent): Boolean {
        val dev = e.device
        val physical = e.deviceId != KeyCharacterMap.VIRTUAL_KEYBOARD && dev != null &&
            !dev.isVirtual && (e.source and android.view.InputDevice.SOURCE_KEYBOARD) ==
            android.view.InputDevice.SOURCE_KEYBOARD
        val name = KEYS[e.keyCode]
        if (physical && ready && name != null) {
            // a held key repeats on the PC by itself: send only press/release
            if (e.action == KeyEvent.ACTION_DOWN && e.repeatCount == 0) key(name, true)
            else if (e.action == KeyEvent.ACTION_UP) key(name, false)
            return true
        }
        return super.dispatchKeyEvent(e)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (keyboardShown) {
            toggleKeyboard()
            return
        }
        @Suppress("DEPRECATION")
        super.onBackPressed()
    }

    // ---------------------------------------------------------- the view
    inner class ScreenView(ctx: Context) : View(ctx) {
        private var bmp: Bitmap? = null
        private var drawn: Bitmap? = null      // last bitmap actually drawn
        private var spare: Bitmap? = null      // free for the next decode
        private val lock = Any()
        private var ackSeq = 0
        private var cx = -1f
        private var cy = -1f
        private var zoom = 1f
        private var panX = 0f
        private var panY = 0f
        private val img = RectF()
        private val paint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
        private val cursorFill = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE }
        private val cursorLine = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.BLACK
            style = Paint.Style.STROKE
            strokeWidth = ui.dpf(1.5f)
            strokeJoin = Paint.Join.ROUND
        }
        private val arrow = Path()
        private val slop = ViewConfiguration.get(ctx).scaledTouchSlop.toFloat()

        init {
            isFocusable = true
            isFocusableInTouchMode = true
            val s = ui.dpf(1f)
            // classic pointer arrow, tip at (0,0)
            arrow.moveTo(0f, 0f)
            arrow.lineTo(0f, 17 * s)
            arrow.lineTo(4.5f * s, 13 * s)
            arrow.lineTo(7.5f * s, 20 * s)
            arrow.lineTo(10f * s, 19 * s)
            arrow.lineTo(7f * s, 12 * s)
            arrow.lineTo(12.5f * s, 12 * s)
            arrow.close()
        }

        fun takeSpare(w: Int, h: Int): Bitmap? = synchronized(lock) {
            val s = spare
            spare = null
            if (s != null && s.isMutable && s.width == w && s.height == h) s else null
        }

        fun show(b: Bitmap, seq: Int, x: Float, y: Float) {
            val old = bmp
            // a frame that was never drawn can be reused at once
            if (old != null && old !== b && old !== drawn) synchronized(lock) { spare = old }
            bmp = b
            if (ackSeq != 0 && ackSeq != seq) ack(ackSeq)
            ackSeq = seq
            if (x >= 0f) { cx = x; cy = y }
            invalidate()
        }

        fun setCursor(x: Float, y: Float) {
            if (x < 0f) return
            cx = x
            cy = y
            invalidate()
        }

        fun resetZoom() {
            zoom = 1f
            panX = 0f
            panY = 0f
            fitChip.visibility = View.GONE
            invalidate()
        }

        private fun layoutImage(): Boolean {
            val b = bmp ?: return false
            if (width == 0 || height == 0) return false
            val s0 = min(width.toFloat() / b.width, height.toFloat() / b.height)
            val w = b.width * s0 * zoom
            val h = b.height * s0 * zoom
            val maxX = max(0f, (w - width) / 2f)
            val maxY = max(0f, (h - height) / 2f)
            panX = panX.coerceIn(-maxX, maxX)
            panY = panY.coerceIn(-maxY, maxY)
            val left = (width - w) / 2f + panX
            val top = (height - h) / 2f + panY
            img.set(left, top, left + w, top + h)
            return true
        }

        override fun onDraw(c: Canvas) {
            c.drawColor(Color.BLACK)
            val b = bmp ?: return
            if (!layoutImage()) return
            c.drawBitmap(b, null, img, paint)
            if (cx >= 0f) {
                c.save()
                c.translate(img.left + cx * img.width(), img.top + cy * img.height())
                c.drawPath(arrow, cursorFill)
                c.drawPath(arrow, cursorLine)
                c.restore()
            }
            val d = drawn
            if (d != null && d !== b) synchronized(lock) { spare = d }
            drawn = b
            if (ackSeq != 0) {
                ack(ackSeq)
                ackSeq = 0
                framesThisSecond++
            }
        }

        private fun norm(x: Float, y: Float): Pair<Float, Float>? {
            if (!layoutImage() || img.width() <= 0f) return null
            return Pair(((x - img.left) / img.width()).coerceIn(0f, 1f),
                ((y - img.top) / img.height()).coerceIn(0f, 1f))
        }

        // ---- touch
        private val IDLE = 0; private val PENDING = 1; private val DRAG = 2
        private val TRACK = 3; private val TWO = 4; private val DONE = 5
        private var state = IDLE
        private var downX = 0f; private var downY = 0f; private var downAt = 0L
        private var lastX = 0f; private var lastY = 0f
        private var lastTapAt = 0L; private var lastTap: Pair<Float, Float>? = null
        // two fingers
        private val UNDECIDED = 0; private val SCROLL = 1; private val PINCH = 2
        private var two = UNDECIDED
        private var span0 = 0f; private var zoom0 = 1f
        private var midX = 0f; private var midY = 0f
        private var mid0X = 0f; private var mid0Y = 0f
        private var accX = 0f; private var accY = 0f
        private var twoAt = 0L

        private val longPress = Runnable {
            if (state == PENDING) {
                state = DONE
                performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS)
                if (touchpad) click(3) else norm(downX, downY)?.let { (x, y) ->
                    move(x, y)
                    click(3)
                }
            }
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            when (e.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = e.x; downY = e.y; lastX = e.x; lastY = e.y
                    downAt = SystemClock.uptimeMillis()
                    state = PENDING
                    if (!viewOnly) postDelayed(longPress, 550)
                }
                MotionEvent.ACTION_POINTER_DOWN -> {
                    removeCallbacks(longPress)
                    if (state == DRAG) button(1, false)
                    if (e.pointerCount == 2) {
                        state = TWO
                        two = UNDECIDED
                        span0 = spanOf(e)
                        zoom0 = zoom
                        midOf(e)
                        mid0X = midX; mid0Y = midY
                        accX = 0f; accY = 0f
                        twoAt = SystemClock.uptimeMillis()
                    } else {
                        state = DONE
                    }
                }
                MotionEvent.ACTION_MOVE -> onMove(e)
                MotionEvent.ACTION_POINTER_UP -> {
                    if (state == TWO) {
                        val quick = SystemClock.uptimeMillis() - twoAt < 300
                        if (two == UNDECIDED && quick && !viewOnly) {
                            // two-finger tap: right-click
                            if (touchpad) click(3) else norm(mid0X, mid0Y)?.let { (x, y) ->
                                move(x, y)
                                click(3)
                            }
                        }
                        if (zoom > 1.01f) fitChip.visibility = View.VISIBLE
                    }
                    state = DONE
                }
                MotionEvent.ACTION_UP -> {
                    removeCallbacks(longPress)
                    when (state) {
                        PENDING -> tap()
                        DRAG -> norm(e.x, e.y)?.let { (x, y) ->
                            move(x, y)
                            button(1, false)
                        }
                    }
                    state = IDLE
                }
                MotionEvent.ACTION_CANCEL -> {
                    removeCallbacks(longPress)
                    if (state == DRAG) button(1, false)
                    state = IDLE
                }
            }
            return true
        }

        private fun tap() {
            if (viewOnly) return
            val now = SystemClock.uptimeMillis()
            if (touchpad) {
                click(1)
                lastTapAt = now
                return
            }
            var p = norm(downX, downY) ?: return
            // a quick second tap lands where the first did: a real double-click
            val prev = lastTap
            if (prev != null && now - lastTapAt < 400 &&
                abs(prev.first - p.first) * img.width() < ui.dpf(24f) &&
                abs(prev.second - p.second) * img.height() < ui.dpf(24f)) p = prev
            move(p.first, p.second)
            click(1)
            lastTap = p
            lastTapAt = now
        }

        private fun onMove(e: MotionEvent) {
            when (state) {
                PENDING -> {
                    if (hypot(e.x - downX, e.y - downY) < slop) return
                    removeCallbacks(longPress)
                    if (viewOnly) { state = DONE; return }
                    if (touchpad) {
                        state = TRACK
                        lastX = e.x; lastY = e.y
                    } else {
                        state = DRAG
                        norm(downX, downY)?.let { (x, y) -> move(x, y) }
                        button(1, true)
                        norm(e.x, e.y)?.let { (x, y) -> move(x, y) }
                        lastX = e.x; lastY = e.y
                    }
                }
                DRAG -> {
                    norm(e.x, e.y)?.let { (x, y) -> move(x, y) }
                    lastX = e.x; lastY = e.y
                }
                TRACK -> {
                    if (!layoutImage() || cx < 0f) { lastX = e.x; lastY = e.y; return }
                    // pointer speed: one screen-width of finger travel crosses
                    // the PC screen about 1.5 times
                    val speed = 1.5f * min(width, height) / max(img.width(), 1f)
                    val nx = (cx + (e.x - lastX) * speed / img.width()).coerceIn(0f, 1f)
                    val ny = (cy + (e.y - lastY) * speed / img.height()).coerceIn(0f, 1f)
                    lastX = e.x; lastY = e.y
                    cx = nx; cy = ny
                    move(nx, ny)
                    invalidate()
                }
                TWO -> {
                    if (e.pointerCount < 2) return
                    val span = spanOf(e)
                    val px = midX; val py = midY
                    midOf(e)
                    if (two == UNDECIDED) {
                        if (abs(span - span0) > ui.dpf(28f)) two = PINCH
                        else if (hypot(midX - mid0X, midY - mid0Y) > ui.dpf(14f)) two = SCROLL
                    }
                    when (two) {
                        PINCH -> {
                            if (!layoutImage()) return
                            val u = (midX - img.left) / img.width()
                            val v = (midY - img.top) / img.height()
                            val nz = (zoom0 * span / max(span0, 1f)).coerceIn(1f, 5f)
                            val b = bmp ?: return
                            val s0 = min(width.toFloat() / b.width, height.toFloat() / b.height)
                            val w = b.width * s0 * nz
                            val h = b.height * s0 * nz
                            zoom = nz
                            panX = (midX - u * w) - (width - w) / 2f + (midX - px)
                            panY = (midY - v * h) - (height - h) / 2f + (midY - py)
                            fitChip.visibility = if (zoom > 1.01f) View.VISIBLE else View.GONE
                            invalidate()
                        }
                        SCROLL -> {
                            if (viewOnly) return
                            accX += midX - px
                            accY += midY - py
                            val notch = ui.dpf(36f)
                            var sy = 0
                            var sx = 0
                            while (abs(accY) >= notch) {
                                sy -= sign(accY).toInt(); accY -= sign(accY) * notch
                            }
                            while (abs(accX) >= notch) {
                                sx -= sign(accX).toInt(); accX -= sign(accX) * notch
                            }
                            if (sx != 0 || sy != 0) {
                                if (!touchpad) norm(mid0X, mid0Y)?.let { (x, y) ->
                                    if (cx < 0f || abs(x - cx) > 0.002f) move(x, y)
                                }
                                scroll(sx, sy)
                            }
                        }
                    }
                }
            }
        }

        private fun spanOf(e: MotionEvent): Float =
            hypot(e.getX(0) - e.getX(1), e.getY(0) - e.getY(1))

        private fun midOf(e: MotionEvent) {
            midX = (e.getX(0) + e.getX(1)) / 2f
            midY = (e.getY(0) + e.getY(1)) / 2f
        }

        // ---- on-screen keyboard: text goes to the PC, nothing stays here
        override fun onCheckIsTextEditor(): Boolean = true

        override fun onCreateInputConnection(info: EditorInfo): InputConnection {
            info.inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD or
                InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
            info.imeOptions = EditorInfo.IME_FLAG_NO_EXTRACT_UI or
                EditorInfo.IME_FLAG_NO_FULLSCREEN or EditorInfo.IME_ACTION_NONE
            return PcInput(this)
        }
    }

    /** Turns IME edits into key presses / text for the PC. */
    inner class PcInput(v: View) : BaseInputConnection(v, false) {
        private var composing = ""

        private fun diffTo(now: String) {
            val common = composing.commonPrefixWith(now).length
            repeat(composing.length - common) { tapKey("KEY_BACKSPACE") }
            val add = now.substring(common)
            if (add.isNotEmpty()) sendText(add)
            composing = now
        }

        override fun setComposingText(text: CharSequence?, newCursorPosition: Int): Boolean {
            diffTo(text?.toString() ?: "")
            return true
        }

        override fun commitText(text: CharSequence?, newCursorPosition: Int): Boolean {
            diffTo(text?.toString() ?: "")
            composing = ""
            return true
        }

        override fun finishComposingText(): Boolean {
            composing = ""
            return true
        }

        override fun deleteSurroundingText(beforeLength: Int, afterLength: Int): Boolean {
            if (composing.isNotEmpty()) {
                val keep = max(0, composing.length - beforeLength)
                diffTo(composing.substring(0, keep))
                return true
            }
            repeat(beforeLength.coerceAtMost(64)) { tapKey("KEY_BACKSPACE") }
            repeat(afterLength.coerceAtMost(64)) { tapKey("KEY_DELETE") }
            return true
        }

        override fun sendKeyEvent(event: KeyEvent): Boolean {
            val name = KEYS[event.keyCode] ?: run {
                if (event.action == KeyEvent.ACTION_DOWN) {
                    val ch = event.unicodeChar
                    if (ch != 0) sendText(String(Character.toChars(ch)))
                }
                return true
            }
            if (event.action == KeyEvent.ACTION_DOWN) {
                key(name, true)
            } else if (event.action == KeyEvent.ACTION_UP) {
                key(name, false)
                if (name !in MODIFIERS) releaseSticky()
            }
            return true
        }

        override fun performEditorAction(actionCode: Int): Boolean {
            tapKey("KEY_ENTER")
            return true
        }
    }
}
