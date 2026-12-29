package dev.edgeflow

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.accessibilityservice.InputMethod
import android.annotation.TargetApi
import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.media.AudioManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.text.InputType
import android.provider.Settings
import android.view.Display
import android.view.KeyCharacterMap
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.inputmethod.EditorInfo
import android.webkit.WebChromeClient
import android.webkit.WebView
import java.io.ByteArrayOutputStream
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.min
import org.json.JSONObject

/**
 * Turns the PC's mouse and keyboard into Android actions.
 *
 *  - a cursor overlay that follows the PC mouse
 *  - left click: tap, hold = long-press, drag = swipe along the drawn path
 *  - right click: Back; hold right + draw = mouse gestures (OneMouse-style)
 *  - middle click: Home; wheel: scroll at the cursor
 *  - typing into the focused text field, plus the direct keys:
 *      Esc back, Win home, Alt+Tab recents, Alt+Up/Down volume,
 *      Alt+Shift+Up/Down brightness, PrintScreen screenshot to the PC,
 *      Ctrl+A/C/X/V, Ctrl/Shift+Insert, Shift+Delete
 *    (Android 13+: every other combination the app itself knows, e.g. Ctrl+Z)
 */
class EdgeAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile var instance: EdgeAccessibilityService? = null
        val isRunning: Boolean get() = instance != null
    }

    private val main = Handler(Looper.getMainLooper())
    private var wm: WindowManager? = null
    private var cursor: View? = null
    private var cursorX = 0f
    private var cursorY = 0f

    // left button
    private var leftDown = false
    private var downAt = 0L
    private val path = ArrayList<FloatArray>()
    // right button (gestures)
    private var rightDown = false
    private val gesture = ArrayList<FloatArray>()
    // wheel
    private var pendingScrollY = 0f
    private var pendingScrollX = 0f
    private var scrollQueued = false
    private var scrollBusy = false        // a scroll gesture is still on screen
    // keyboard
    private val held = HashSet<String>()
    private var capsLock = false
    private val shadow = HashMap<String, StringBuilder>()   // password fields

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        cursorX = screenWidth() / 2f
        cursorY = screenHeight() / 2f
        LinkService.instance?.onAccessibilityChanged()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {}
    override fun onInterrupt() {}

    override fun onDestroy() {
        instance = null
        main.removeCallbacks(restoreKeyboard)
        runCatching { softKeyboardController.showMode = SHOW_MODE_AUTO }
        closeHostWebNow()
        HostScreenService.instance?.shutdown()
        hideCursor()
        LinkService.instance?.onAccessibilityChanged()
        super.onDestroy()
    }

    fun screenWidth(): Int = resources.displayMetrics.widthPixels
    fun screenHeight(): Int = resources.displayMetrics.heightPixels
    private fun dp(v: Float) = v * resources.displayMetrics.density

    // ------------------------------------------------------------------ cursor
    private class Arrow(ctx: Context) : View(ctx) {
        private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE }
        private val edge = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = 0xFF141822.toInt(); style = Paint.Style.STROKE
            strokeWidth = ctx.resources.displayMetrics.density * 1.6f
            strokeJoin = Paint.Join.ROUND
        }
        private val shape = Path()
        override fun onDraw(c: Canvas) {
            val w = width.toFloat(); val h = height.toFloat()
            shape.reset()
            shape.moveTo(w * 0.08f, h * 0.05f)
            shape.lineTo(w * 0.08f, h * 0.80f)
            shape.lineTo(w * 0.30f, h * 0.62f)
            shape.lineTo(w * 0.46f, h * 0.95f)
            shape.lineTo(w * 0.60f, h * 0.88f)
            shape.lineTo(w * 0.45f, h * 0.57f)
            shape.lineTo(w * 0.75f, h * 0.57f)
            shape.close()
            c.drawPath(shape, fill)
            c.drawPath(shape, edge)
        }
    }

    fun showCursor() = main.post {
        if (cursor != null) return@post
        val v = Arrow(this)
        val size = dp(26f).toInt()
        val lp = WindowManager.LayoutParams(
            size, size, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT)
        lp.gravity = android.view.Gravity.TOP or android.view.Gravity.START
        lp.x = cursorX.toInt(); lp.y = cursorY.toInt()
        try { wm?.addView(v, lp); cursor = v } catch (e: Exception) { cursor = null }
    }

    fun hideCursor() = main.post {
        cursor?.let { runCatching { wm?.removeView(it) } }
        cursor = null
        leftDown = false; rightDown = false
        held.clear()
    }

    private fun placeCursor() {
        val v = cursor ?: return
        val lp = v.layoutParams as WindowManager.LayoutParams
        lp.x = cursorX.toInt(); lp.y = cursorY.toInt()
        runCatching { wm?.updateViewLayout(v, lp) }
    }

    // ------------------------------------------------------------- remote screen host
    private var hostWeb: WebView? = null

    /** Runs web/host.html (HostScreenService) in a tiny window of this service,
     *  so it keeps running while other apps are in front. */
    fun openHostWeb(url: String) = main.post {
        closeHostWebNow()
        val w = WebView(this)
        @Suppress("SetJavaScriptEnabled")
        w.settings.javaScriptEnabled = true
        w.settings.domStorageEnabled = true
        w.settings.mediaPlaybackRequiresUserGesture = false
        w.webChromeClient = WebChromeClient()
        val lp = WindowManager.LayoutParams(
            2, 2, WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT)
        lp.gravity = android.view.Gravity.TOP or android.view.Gravity.START
        try {
            wm?.addView(w, lp)
            hostWeb = w
            w.loadUrl(url)
        } catch (e: Exception) {
            w.destroy()
        }
    }

    fun closeHostWeb() = main.post { closeHostWebNow() }

    private fun closeHostWebNow() {
        val w = hostWeb ?: return
        hostWeb = null
        runCatching { wm?.removeView(w) }
        w.destroy()
    }

    /** Where the pointer is, 0..1 each way. */
    fun cursorNorm(): FloatArray = floatArrayOf(
        cursorX / max(1f, screenWidth() - 1f), cursorY / max(1f, screenHeight() - 1f))

    /** Text typed on the viewer goes into the focused field. Fast typing is
     *  gathered and put in as one burst: one read and one write per burst
     *  instead of per letter (letters went missing, and apps redrew the box
     *  on every key). */
    fun typeText(s: String) = main.post { pcTyping(); queueTyping(s) }

    /*
     * While the PC's keyboard types, the phone's own on-screen keyboard steps aside,
     * as it does for a Bluetooth keyboard: otherwise it stays open, offers its
     * suggestions and autocorrects over the PC's letters (doubled or wrong words).
     * It comes back 20 seconds after the PC stops typing.
     */
    private var keyboardHidden = false
    private val restoreKeyboard = Runnable {
        keyboardHidden = false
        runCatching { softKeyboardController.showMode = SHOW_MODE_AUTO }
    }

    private fun pcTyping() {
        if (!getSharedPreferences(LinkService.PREFS, MODE_PRIVATE).getBoolean("hide_phone_keyboard", true)) return
        if (!keyboardHidden) {
            keyboardHidden = runCatching { softKeyboardController.showMode = SHOW_MODE_HIDDEN; true }
                .getOrDefault(false)
        }
        main.removeCallbacks(restoreKeyboard)
        main.postDelayed(restoreKeyboard, 20_000L)
    }

    private val typing = StringBuilder()
    private var typingTries = 0
    private val flushTyping = Runnable { flushTypingNow() }

    private fun queueTyping(s: String) {
        if (typing.isEmpty() && Build.VERSION.SDK_INT >= 33 && Keyboard33.type(this, s)) return
        typing.append(s)
        main.removeCallbacks(flushTyping)
        main.postDelayed(flushTyping, 25)
    }

    private fun flushTypingNow() {
        main.removeCallbacks(flushTyping)
        if (typing.isEmpty()) return
        val s = typing.toString()
        typing.setLength(0)
        if (Build.VERSION.SDK_INT >= 33 && Keyboard33.type(this, s)) return
        val n = editable()
        if (n == null && s != " " && typingTries < 10 &&
            findFocus(AccessibilityNodeInfo.FOCUS_INPUT) != null) {
            // a web page needs a moment before it shows its boxes to us the
            // first time: keep the letters and try again
            typingTries++
            typing.append(s)
            main.postDelayed(flushTyping, 200)
            return
        }
        typingTries = 0
        if (n == null) {
            // no text box: Space pages down, as in a browser
            if (s == " ") swipeAt(cursorX, screenHeight() * 0.8f, 0f, -screenHeight() * 0.55f, 200L)
            return
        }
        val parts = s.split("\n")
        parts.forEachIndexed { i, part ->
            if (part.isNotEmpty()) insert(n, part)
            if (i < parts.size - 1) enter(n)
        }
    }

    // ------------------------------------------------------------------ input entry
    /** One INPUT frame from the PC (called on the network thread). */
    fun handle(h: JSONObject) = main.post {
        when (h.optString("e")) {
            "m" -> moveTo(h.optDouble("x", 0.5).toFloat(), h.optDouble("y", 0.5).toFloat())
            "b" -> button(h.optInt("b", 1), h.optInt("d", 0) == 1)
            "s" -> scroll(h.optDouble("x", 0.0).toFloat(), h.optDouble("y", 0.0).toFloat())
            "k" -> key(h.optString("k"), h.optInt("d", 0) == 1)
        }
    }

    private fun moveTo(nx: Float, ny: Float) {
        if (cursor == null) showCursor()
        val w = screenWidth().toFloat(); val h = screenHeight().toFloat()
        cursorX = min(max(nx * (w - 1), 0f), w - 1)
        cursorY = min(max(ny * (h - 1), 0f), h - 1)
        if (leftDown && path.size < 400) path.add(floatArrayOf(cursorX, cursorY))
        if (rightDown && gesture.size < 400) gesture.add(floatArrayOf(cursorX, cursorY))
        placeCursor()
    }

    private fun button(btn: Int, down: Boolean) {
        when (btn) {
            1 -> if (down) {
                leftDown = true; downAt = SystemClock.uptimeMillis()
                path.clear(); path.add(floatArrayOf(cursorX, cursorY))
            } else if (leftDown) {
                leftDown = false
                val held = SystemClock.uptimeMillis() - downAt
                if (travel(path) < dp(12f)) {
                    // tap; held >= ~0.5 s becomes a long-press naturally
                    stroke(listOf(floatArrayOf(cursorX, cursorY)),
                        min(max(held, 1L), 1500L))
                } else {
                    stroke(downsample(path), min(max(held, 60L), 3000L))
                }
            }
            3 -> if (down) {
                rightDown = true
                gesture.clear(); gesture.add(floatArrayOf(cursorX, cursorY))
            } else if (rightDown) {
                rightDown = false
                mouseGesture()
            }
            2 -> if (!down) performGlobalAction(GLOBAL_ACTION_HOME)
        }
    }

    /**
     * Wheel scrolling. Notches are added up while a scroll gesture is on screen and
     * sent as the next one when it ends: a new gesture would cancel the running one
     * (lost, jumpy scrolling). Each one drags the content and then holds still
     * briefly before lifting, so it moves exactly as far as the wheel and doesn't
     * fling on after the wheel stops (that coasting felt like delay).
     */
    private fun scroll(sx: Float, sy: Float) {
        pendingScrollX += sx; pendingScrollY += sy
        if (scrollQueued || scrollBusy) return
        scrollQueued = true
        main.postDelayed({ scrollQueued = false; sendScroll() }, 16L)
    }

    private fun sendScroll() {
        if (scrollBusy || (pendingScrollX == 0f && pendingScrollY == 0f)) return
        val step = dp(90f)
        val dy = max(-6f, min(6f, pendingScrollY)) * step
        val dx = max(-6f, min(6f, pendingScrollX)) * step
        pendingScrollX = 0f; pendingScrollY = 0f
        val w = screenWidth() - 1f; val h = screenHeight() - 1f
        val x = cursorX; val y = cursorY
        // wheel down (+y) shows content further down: the finger moves up
        val ex = min(max(x - dx, 1f), w); val ey = min(max(y - dy, 1f), h)
        val drag = Path().apply { moveTo(x, y); lineTo(ex, ey) }
        val done = object : GestureResultCallback() {
            override fun onCompleted(g: GestureDescription?) = finish()
            override fun onCancelled(g: GestureDescription?) = finish()
            fun finish() { main.post { scrollBusy = false; sendScroll() } }
        }
        scrollBusy = true
        val ok = if (Build.VERSION.SDK_INT >= 26) {
            val move = GestureDescription.StrokeDescription(drag, 0, 90L, true)
            dispatchGesture(GestureDescription.Builder().addStroke(move).build(),
                object : GestureResultCallback() {
                    override fun onCompleted(g: GestureDescription?) {
                        // hold still at the end, then lift: no fling
                        val hold = move.continueStroke(Path().apply { moveTo(ex, ey); lineTo(ex, ey) }, 0, 50L, false)
                        if (!dispatchGesture(GestureDescription.Builder().addStroke(hold).build(), done, null)) {
                            done.finish()
                        }
                    }
                    override fun onCancelled(g: GestureDescription?) = done.finish()
                }, null)
        } else {
            dispatchGesture(GestureDescription.Builder()
                .addStroke(GestureDescription.StrokeDescription(drag, 0, 140L)).build(), done, null)
        }
        if (!ok) scrollBusy = false
    }

    private fun swipeAt(x: Float, y: Float, dx: Float, dy: Float, ms: Long) {
        val w = screenWidth() - 1f; val h = screenHeight() - 1f
        val ex = min(max(x + dx, 1f), w); val ey = min(max(y + dy, 1f), h)
        stroke(listOf(floatArrayOf(x, y), floatArrayOf(ex, ey)), ms)
    }

    // ------------------------------------------------------------------ gestures
    private fun mouseGesture() {
        val prefs = getSharedPreferences(LinkService.PREFS, MODE_PRIVATE)
        val dirs = directions(gesture, dp(48f))
        if (dirs.isEmpty() || !prefs.getBoolean("gestures", true)) {
            performGlobalAction(GLOBAL_ACTION_BACK)          // plain right-click
            return
        }
        val h = screenHeight().toFloat()
        when (dirs.joinToString("")) {
            "L" -> performGlobalAction(GLOBAL_ACTION_BACK)
            "R" -> {}                                        // Android has no global "forward"
            "U" -> swipeAt(cursorX, h * 0.7f, 0f, -min(h * 0.6f, travel(gesture) * 2.5f), 220L)
            "D" -> swipeAt(cursorX, h * 0.3f, 0f, min(h * 0.6f, travel(gesture) * 2.5f), 220L)
            "DR" -> performGlobalAction(GLOBAL_ACTION_HOME)  // minimise app
            "UR" -> performGlobalAction(GLOBAL_ACTION_RECENTS)
            "UD" -> swipeAt(screenWidth() / 2f, h * 0.22f, 0f, h * 0.45f, 450L) // refresh
            else -> performGlobalAction(GLOBAL_ACTION_BACK)
        }
    }

    /** Stroke as a list of L/R/U/D moves, ignoring wobble under minLen. */
    private fun directions(pts: List<FloatArray>, minLen: Float): List<Char> {
        val out = ArrayList<Char>()
        if (pts.size < 2) return out
        var ax = pts[0][0]; var ay = pts[0][1]
        for (p in pts) {
            val dx = p[0] - ax; val dy = p[1] - ay
            if (hypot(dx, dy) < minLen) continue
            val d = if (abs(dx) > abs(dy)) (if (dx > 0) 'R' else 'L') else (if (dy > 0) 'D' else 'U')
            if (out.isEmpty() || out.last() != d) out.add(d)
            ax = p[0]; ay = p[1]
        }
        return out
    }

    private fun travel(pts: List<FloatArray>): Float {
        var t = 0f
        for (i in 1 until pts.size) t += hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
        return t
    }

    private fun downsample(pts: List<FloatArray>): List<FloatArray> {
        if (pts.size <= 40) return pts
        val step = pts.size / 40f
        return (0 until 40).map { pts[(it * step).toInt()] } + listOf(pts.last())
    }

    private fun stroke(pts: List<FloatArray>, ms: Long) {
        val p = Path()
        p.moveTo(pts[0][0], pts[0][1])
        if (pts.size == 1) p.lineTo(pts[0][0], pts[0][1])
        for (i in 1 until pts.size) p.lineTo(pts[i][0], pts[i][1])
        val g = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(p, 0, max(1L, ms)))
            .build()
        dispatchGesture(g, null, null)
    }

    // ------------------------------------------------------------------ keyboard
    private fun mod(name: String) = held.contains("KEY_LEFT$name") || held.contains("KEY_RIGHT$name")

    private fun key(k: String, down: Boolean) {
        if (k.isEmpty()) return
        if (!down) {
            held.remove(k)
            return
        }
        pcTyping()
        val again = !held.add(k)
        // a held key repeats: letters should, but Caps Lock must not flip back
        // and forth, nor Esc/Win go back or home many times
        if (again && k in NO_REPEAT) return
        if (k.endsWith("CTRL") || k.endsWith("ALT") || k.endsWith("SHIFT")) return
        // plain letters and symbols join the typing burst; any other key first
        // puts in what was typed before it, so the order stays right
        if (!mod("CTRL") && !mod("ALT")) {
            val c = charFor(k, mod("SHIFT"))
            if (c != null && k != "KEY_TAB") { queueTyping(c); return }
        }
        flushTypingNow()
        if (k == "KEY_CAPSLOCK") { capsLock = !capsLock; return }
        val ctrl = mod("CTRL"); val alt = mod("ALT"); val shift = mod("SHIFT")

        // direct-control keys first (work everywhere, not only in text fields)
        when {
            k == "KEY_ESC" -> { performGlobalAction(GLOBAL_ACTION_BACK); return }
            k == "KEY_LEFTMETA" || k == "KEY_RIGHTMETA" -> {
                performGlobalAction(GLOBAL_ACTION_HOME); return }
            k == "KEY_SYSRQ" -> { screenshot(); return }
            alt && k == "KEY_TAB" -> { performGlobalAction(GLOBAL_ACTION_RECENTS); return }
            alt && shift && (k == "KEY_UP" || k == "KEY_DOWN") -> {
                brightness(if (k == "KEY_UP") 1 else -1); return }
            alt && (k == "KEY_UP" || k == "KEY_DOWN") -> {
                volume(k == "KEY_UP"); return }
        }

        if (Build.VERSION.SDK_INT >= 33 && Keyboard33.key(this, k, ctrl, alt, shift, capsLock)) return

        val field = editable()
        if (field == null) {
            when (k) {
                // never while letters still wait for their box: it's a correction
                "KEY_BACKSPACE" -> if (typing.isEmpty()) performGlobalAction(GLOBAL_ACTION_BACK)
                "KEY_UP" -> swipeAt(cursorX, cursorY, 0f, dp(120f), 140L)
                "KEY_DOWN" -> swipeAt(cursorX, cursorY, 0f, -dp(120f), 140L)
                "KEY_PAGEUP" -> swipeAt(cursorX, screenHeight() * 0.25f, 0f, screenHeight() * 0.55f, 200L)
                "KEY_PAGEDOWN" ->
                    swipeAt(cursorX, screenHeight() * 0.8f, 0f, -screenHeight() * 0.55f, 200L)
                "KEY_ENTER" -> stroke(listOf(floatArrayOf(cursorX, cursorY)), 1L)
            }
            return
        }
        // editing shortcuts
        if (ctrl) {
            when (k) {
                "KEY_A" -> select(field, 0, currentText(field).length)
                "KEY_C", "KEY_INSERT" -> field.performAction(AccessibilityNodeInfo.ACTION_COPY)
                "KEY_X" -> field.performAction(AccessibilityNodeInfo.ACTION_CUT)
                "KEY_V" -> field.performAction(AccessibilityNodeInfo.ACTION_PASTE)
                // Ctrl+Z: Android exposes no undo action to accessibility services
            }
            return
        }
        if (shift && k == "KEY_INSERT") { field.performAction(AccessibilityNodeInfo.ACTION_PASTE); return }
        if (shift && k == "KEY_DELETE") { field.performAction(AccessibilityNodeInfo.ACTION_CUT); return }
        when (k) {
            "KEY_BACKSPACE" -> deleteChars(field, before = true)
            "KEY_DELETE" -> deleteChars(field, before = false)
            "KEY_LEFT", "KEY_RIGHT" -> moveCaret(field, if (k == "KEY_LEFT") -1 else 1, shift)
            "KEY_HOME" -> select(field, 0, 0)
            "KEY_END" -> currentText(field).length.let { select(field, it, it) }
            "KEY_UP", "KEY_DOWN" -> field.performAction(
                if (k == "KEY_UP") AccessibilityNodeInfo.ACTION_PREVIOUS_AT_MOVEMENT_GRANULARITY
                else AccessibilityNodeInfo.ACTION_NEXT_AT_MOVEMENT_GRANULARITY,
                Bundle().apply { putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_MOVEMENT_GRANULARITY_INT,
                    AccessibilityNodeInfo.MOVEMENT_GRANULARITY_LINE) })
            "KEY_ENTER" -> enter(field)
            "KEY_TAB" -> insert(field, "\t")
            else -> charFor(k, shift)?.let { insert(field, it) }
        }
    }

    private fun charFor(k: String, shift: Boolean): String? {
        if (k.length == 5 && k.startsWith("KEY_") && k[4] in 'A'..'Z') {
            val upper = shift xor capsLock
            return if (upper) k.substring(4) else k.substring(4).lowercase()
        }
        val pair = SYMBOLS[k] ?: return null
        return if (shift) pair.second else pair.first
    }

    private val SYMBOLS = mapOf(
        "KEY_1" to ("1" to "!"), "KEY_2" to ("2" to "@"), "KEY_3" to ("3" to "#"),
        "KEY_4" to ("4" to "$"), "KEY_5" to ("5" to "%"), "KEY_6" to ("6" to "^"),
        "KEY_7" to ("7" to "&"), "KEY_8" to ("8" to "*"), "KEY_9" to ("9" to "("),
        "KEY_0" to ("0" to ")"), "KEY_MINUS" to ("-" to "_"), "KEY_EQUAL" to ("=" to "+"),
        "KEY_LEFTBRACE" to ("[" to "{"), "KEY_RIGHTBRACE" to ("]" to "}"),
        "KEY_BACKSLASH" to ("\\" to "|"), "KEY_SEMICOLON" to (";" to ":"),
        "KEY_APOSTROPHE" to ("'" to "\""), "KEY_GRAVE" to ("`" to "~"),
        "KEY_COMMA" to ("," to "<"), "KEY_DOT" to ("." to ">"), "KEY_SLASH" to ("/" to "?"),
        "KEY_SPACE" to (" " to " "),
        "KEY_KPPLUS" to ("+" to "+"), "KEY_KPASTERISK" to ("*" to "*"),
    )
    private val NO_REPEAT = setOf("KEY_CAPSLOCK", "KEY_ESC", "KEY_LEFTMETA", "KEY_RIGHTMETA", "KEY_SYSRQ")

    /**
     * Android 13+: type through the text box's own input connection, the way
     * an on-screen keyboard does. Rewriting the whole text (the older way,
     * below) fails or loses letters in browsers, Google Docs, terminals and
     * password boxes, and can't do Shift+arrows or Ctrl+Z.
     * Each call returns false when no text box is open, so the older way runs.
     */
    @TargetApi(33)
    private object Keyboard33 {
        private val CODES = mapOf(
            "KEY_BACKSPACE" to KeyEvent.KEYCODE_DEL, "KEY_DELETE" to KeyEvent.KEYCODE_FORWARD_DEL,
            "KEY_LEFT" to KeyEvent.KEYCODE_DPAD_LEFT, "KEY_RIGHT" to KeyEvent.KEYCODE_DPAD_RIGHT,
            "KEY_UP" to KeyEvent.KEYCODE_DPAD_UP, "KEY_DOWN" to KeyEvent.KEYCODE_DPAD_DOWN,
            "KEY_HOME" to KeyEvent.KEYCODE_MOVE_HOME, "KEY_END" to KeyEvent.KEYCODE_MOVE_END,
            "KEY_PAGEUP" to KeyEvent.KEYCODE_PAGE_UP, "KEY_PAGEDOWN" to KeyEvent.KEYCODE_PAGE_DOWN,
            "KEY_INSERT" to KeyEvent.KEYCODE_INSERT, "KEY_TAB" to KeyEvent.KEYCODE_TAB,
            "KEY_ENTER" to KeyEvent.KEYCODE_ENTER, "KEY_SPACE" to KeyEvent.KEYCODE_SPACE,
            "KEY_MINUS" to KeyEvent.KEYCODE_MINUS, "KEY_EQUAL" to KeyEvent.KEYCODE_EQUALS,
            "KEY_LEFTBRACE" to KeyEvent.KEYCODE_LEFT_BRACKET,
            "KEY_RIGHTBRACE" to KeyEvent.KEYCODE_RIGHT_BRACKET,
            "KEY_BACKSLASH" to KeyEvent.KEYCODE_BACKSLASH, "KEY_SEMICOLON" to KeyEvent.KEYCODE_SEMICOLON,
            "KEY_APOSTROPHE" to KeyEvent.KEYCODE_APOSTROPHE, "KEY_GRAVE" to KeyEvent.KEYCODE_GRAVE,
            "KEY_COMMA" to KeyEvent.KEYCODE_COMMA, "KEY_DOT" to KeyEvent.KEYCODE_PERIOD,
            "KEY_SLASH" to KeyEvent.KEYCODE_SLASH,
        )

        private fun code(k: String): Int? {
            CODES[k]?.let { return it }
            val rest = k.removePrefix("KEY_")
            if (rest.length == 1 && rest[0] in 'A'..'Z') return KeyEvent.KEYCODE_A + (rest[0] - 'A')
            if (rest.length == 1 && rest[0] in '0'..'9') return KeyEvent.KEYCODE_0 + (rest[0] - '0')
            val f = if (rest.startsWith("F")) rest.substring(1).toIntOrNull() else null
            return if (f != null && f in 1..12) KeyEvent.KEYCODE_F1 + f - 1 else null
        }

        private fun connection(svc: EdgeAccessibilityService): InputMethod.AccessibilityInputConnection? {
            val im = svc.inputMethod ?: return null
            return if (im.currentInputStarted) im.currentInputConnection else null
        }

        fun type(svc: EdgeAccessibilityService, s: String): Boolean {
            val ic = connection(svc) ?: return false
            val info = svc.inputMethod?.currentInputEditorInfo
            if (info != null && info.inputType == InputType.TYPE_NULL) {
                // terminals and the like take keys, not text
                val evs = KeyCharacterMap.load(KeyCharacterMap.VIRTUAL_KEYBOARD).getEvents(s.toCharArray())
                if (evs != null) { evs.forEach { ic.sendKeyEvent(it) }; return true }
            }
            val lines = s.split("\n")
            lines.forEachIndexed { i, line ->
                if (line.isNotEmpty()) ic.commitText(line, 1, null)
                if (i < lines.size - 1) enter(ic, info)
            }
            return true
        }

        fun key(svc: EdgeAccessibilityService, k: String, ctrl: Boolean, alt: Boolean,
                shift: Boolean, caps: Boolean): Boolean {
            val ic = connection(svc) ?: return false
            if (k == "KEY_ENTER" && !ctrl && !alt && !shift) {
                enter(ic, svc.inputMethod?.currentInputEditorInfo)
                return true
            }
            val c = code(k) ?: return false
            var meta = 0
            if (ctrl) meta = meta or KeyEvent.META_CTRL_ON or KeyEvent.META_CTRL_LEFT_ON
            if (alt) meta = meta or KeyEvent.META_ALT_ON or KeyEvent.META_ALT_LEFT_ON
            if (shift) meta = meta or KeyEvent.META_SHIFT_ON or KeyEvent.META_SHIFT_LEFT_ON
            if (caps) meta = meta or KeyEvent.META_CAPS_LOCK_ON
            press(ic, c, meta)
            return true
        }

        /** "Search"/"Go"/"Send" where the box offers it, else a new line. */
        private fun enter(ic: InputMethod.AccessibilityInputConnection, info: EditorInfo?) {
            val opts = info?.imeOptions ?: 0
            val action = opts and EditorInfo.IME_MASK_ACTION
            if (opts and EditorInfo.IME_FLAG_NO_ENTER_ACTION == 0 &&
                action != EditorInfo.IME_ACTION_NONE && action != EditorInfo.IME_ACTION_UNSPECIFIED) {
                ic.performEditorAction(action)
            } else {
                press(ic, KeyEvent.KEYCODE_ENTER, 0)
            }
        }

        private fun press(ic: InputMethod.AccessibilityInputConnection, code: Int, meta: Int) {
            val t = SystemClock.uptimeMillis()
            fun send(action: Int, c: Int, m: Int) = ic.sendKeyEvent(KeyEvent(t, t, action, c, 0, m,
                KeyCharacterMap.VIRTUAL_KEYBOARD, 0,
                KeyEvent.FLAG_SOFT_KEYBOARD or KeyEvent.FLAG_KEEP_TOUCH_MODE))
            // Android's own text boxes select with Shift+arrows only when they
            // saw the Shift key itself go down, not just the flag on the arrow
            val shift = meta and KeyEvent.META_SHIFT_ON != 0
            if (shift) send(KeyEvent.ACTION_DOWN, KeyEvent.KEYCODE_SHIFT_LEFT, meta)
            send(KeyEvent.ACTION_DOWN, code, meta)
            send(KeyEvent.ACTION_UP, code, meta)
            if (shift) send(KeyEvent.ACTION_UP, KeyEvent.KEYCODE_SHIFT_LEFT, 0)
        }
    }

    private fun editable(): AccessibilityNodeInfo? {
        // all windows, not only the active one: the Copy/Paste bar that pops up
        // over selected text is a window too, and Backspace then meant "Back"
        val f = findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            ?: rootInActiveWindow?.findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return null
        if (f.isEditable) return f
        // older web views report the whole page as focused: look for the box in it
        pageBox?.let { if (it.refresh() && it.isFocused && it.isEditable) return it }
        pageBox = focusedBoxIn(f)
        return pageBox
    }

    private var pageBox: AccessibilityNodeInfo? = null

    private fun focusedBoxIn(page: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(page)
        var seen = 0
        while (queue.isNotEmpty() && seen++ < 1500) {
            val n = queue.removeFirst()
            if (n.isFocused && n.isEditable) return n
            for (i in 0 until n.childCount) n.getChild(i)?.let { queue.add(it) }
        }
        return null
    }

    private fun fieldKey(n: AccessibilityNodeInfo) = "${n.windowId}:${n.viewIdResourceName}"

    /** What we last wrote into a field: right after a write, the node can
     *  still report the old text for a moment, and building on that loses
     *  the letters just typed. */
    private data class Wrote(val key: String, val before: String, val text: String, val caret: Int, val at: Long)
    private var wrote: Wrote? = null

    private fun recent(n: AccessibilityNodeInfo): Wrote? {
        val w = wrote ?: return null
        if (w.key != fieldKey(n) || SystemClock.uptimeMillis() - w.at > 600) return null
        val now = n.text?.toString() ?: ""
        return if (now == w.before && now != w.text) w else null     // still showing the old text
    }

    private fun currentText(n: AccessibilityNodeInfo): String {
        if (n.isPassword) return shadow[fieldKey(n)]?.toString() ?: ""
        n.refresh()
        recent(n)?.let { return it.text }
        val t = n.text?.toString() ?: ""
        if (Build.VERSION.SDK_INT >= 26) {
            if (n.isShowingHintText) return ""
            // some apps (WhatsApp's search) put the grey hint in the text without
            // saying so: typing must not add to "Ask Meta AI or Search"
            val hint = n.hintText?.toString()
            if (!hint.isNullOrEmpty() && t == hint) return ""
        }
        return t
    }

    private fun selection(n: AccessibilityNodeInfo, len: Int): Pair<Int, Int> {
        recent(n)?.let { return it.caret.coerceIn(0, len) to it.caret.coerceIn(0, len) }
        var s = n.textSelectionStart; var e = n.textSelectionEnd
        if (s < 0 || e < 0 || n.isPassword) { s = len; e = len }
        return min(s, e).coerceIn(0, len) to max(s, e).coerceIn(0, len)
    }

    private fun setText(n: AccessibilityNodeInfo, text: String, caret: Int) {
        if (n.isPassword) shadow[fieldKey(n)] = StringBuilder(text)
        wrote = Wrote(fieldKey(n), n.text?.toString() ?: "", text, caret, SystemClock.uptimeMillis())
        n.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text)
        })
        select(n, caret, caret)
    }

    private fun select(n: AccessibilityNodeInfo, start: Int, end: Int) {
        n.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, Bundle().apply {
            putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, start)
            putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, end)
        })
    }

    private fun insert(n: AccessibilityNodeInfo, s: String) {
        val t = currentText(n)
        val (a, b) = selection(n, t.length)
        setText(n, t.substring(0, a) + s + t.substring(b), a + s.length)
    }

    private fun deleteChars(n: AccessibilityNodeInfo, before: Boolean) {
        val t = currentText(n)
        val (a, b) = selection(n, t.length)
        when {
            a != b -> setText(n, t.substring(0, a) + t.substring(b), a)
            before && a > 0 -> setText(n, t.substring(0, a - 1) + t.substring(a), a - 1)
            !before && a < t.length -> setText(n, t.substring(0, a) + t.substring(a + 1), a)
        }
    }

    private fun moveCaret(n: AccessibilityNodeInfo, by: Int, extend: Boolean) {
        val t = currentText(n)
        var s = n.textSelectionStart; var e = n.textSelectionEnd
        // right after typing the node still reports the old place
        recent(n)?.let { s = it.caret; e = it.caret }
        if (s < 0 || e < 0) { s = t.length; e = t.length }
        val ne = (e + by).coerceIn(0, t.length)
        if (!extend) wrote = wrote?.copy(caret = ne)
        select(n, if (extend) s else ne, ne)
    }

    private fun enter(n: AccessibilityNodeInfo) {
        val multi = n.isMultiLine
        if (!multi && Build.VERSION.SDK_INT >= 30) {
            // "Go"/"Search"/"Send" of single-line fields
            n.performAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_IME_ENTER.id)
        } else {
            insert(n, "\n")
        }
    }

    // ------------------------------------------------------------------ device keys
    private fun volume(up: Boolean) {
        val am = getSystemService(Context.AUDIO_SERVICE) as AudioManager
        am.adjustStreamVolume(AudioManager.STREAM_MUSIC,
            if (up) AudioManager.ADJUST_RAISE else AudioManager.ADJUST_LOWER,
            AudioManager.FLAG_SHOW_UI)
    }

    private fun brightness(dir: Int) {
        if (!Settings.System.canWrite(this)) {
            LinkService.instance?.note("Allow \"Modify system settings\" for edgeflow to " +
                "change brightness from the PC")
            runCatching {
                startActivity(Intent(Settings.ACTION_MANAGE_WRITE_SETTINGS,
                    android.net.Uri.parse("package:$packageName"))
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            }
            return
        }
        val cr = contentResolver
        Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS_MODE,
            Settings.System.SCREEN_BRIGHTNESS_MODE_MANUAL)
        val cur = Settings.System.getInt(cr, Settings.System.SCREEN_BRIGHTNESS, 128)
        Settings.System.putInt(cr, Settings.System.SCREEN_BRIGHTNESS,
            (cur + dir * 24).coerceIn(4, 255))
    }

    /** PrintScreen / Ctrl+Alt+S: capture the screen and send it to the PC. */
    fun screenshot() {
        if (Build.VERSION.SDK_INT < 30) {
            if (Build.VERSION.SDK_INT >= 28) performGlobalAction(GLOBAL_ACTION_TAKE_SCREENSHOT)
            LinkService.instance?.note("Screenshots to the PC need Android 11 or newer " +
                "(saved on the phone instead)")
            return
        }
        hideCursorForShot()
        main.postDelayed({
            takeScreenshot(Display.DEFAULT_DISPLAY, mainExecutor,
                object : AccessibilityService.TakeScreenshotCallback {
                    override fun onSuccess(result: AccessibilityService.ScreenshotResult) {
                        showCursor()
                        val hw = Bitmap.wrapHardwareBuffer(result.hardwareBuffer, result.colorSpace)
                        result.hardwareBuffer.close()
                        val bmp = hw?.copy(Bitmap.Config.ARGB_8888, false) ?: return
                        Thread({
                            val out = ByteArrayOutputStream()
                            bmp.compress(Bitmap.CompressFormat.PNG, 100, out)
                            val name = "screenshot-" + SimpleDateFormat("yyyyMMdd-HHmmss",
                                Locale.US).format(Date()) + ".png"
                            LinkService.instance?.sendBytes(name, out.toByteArray())
                        }, "edgeflow-shot").start()
                    }

                    override fun onFailure(errorCode: Int) {
                        showCursor()
                        LinkService.instance?.note("Screenshot failed (code $errorCode)")
                    }
                })
        }, 120L)
    }

    private fun hideCursorForShot() {
        cursor?.let { runCatching { wm?.removeView(it) } }
        cursor = null
    }
}
