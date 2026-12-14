package dev.edgeflow

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.GestureDescription
import android.content.Context
import android.graphics.Path
import android.os.Build
import android.view.WindowManager
import android.widget.TextView
import android.graphics.PixelFormat
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import kotlin.math.max
import kotlin.math.min

/**
 * Turns edgeflow INPUT frames into real Android input.
 *
 * The service shows a virtual cursor as an accessibility overlay and dispatches
 * gestures at that point, which is how a phone without a mouse pointer accepts
 * "move / click / drag / scroll" from a PC.
 */
class EdgeAccessibilityService : AccessibilityService() {

    companion object {
        @Volatile var instance: EdgeAccessibilityService? = null
        val isRunning: Boolean get() = instance != null
    }

    private var cursor: TextView? = null
    private var cursorX = 0f
    private var cursorY = 0f
    private var pressing = false
    private var wm: WindowManager? = null

    override fun onServiceConnected() {
        super.onServiceConnected()
        instance = this
        wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
        showCursor()
    }

    override fun onAccessibilityEvent(event: android.view.accessibility.AccessibilityEvent?) {}
    override fun onInterrupt() {}

    override fun onDestroy() {
        instance = null
        hideCursor()
        super.onDestroy()
    }

    private fun showCursor() {
        if (cursor != null) return
        val dot = TextView(this).apply {
            text = ""
            background = GradientDrawable().apply {
                shape = GradientDrawable.OVAL
                setColor(Color.argb(200, 30, 144, 255))
                setStroke(3, Color.WHITE)
            }
        }
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP)
            WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
        else WindowManager.LayoutParams.TYPE_SYSTEM_ALERT
        val lp = WindowManager.LayoutParams(
            28, 28, type,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
            PixelFormat.TRANSLUCENT
        )
        lp.x = max(0, screenWidth() / 2)
        lp.y = max(0, screenHeight() / 2)
        cursorX = lp.x.toFloat()
        cursorY = lp.y.toFloat()
        try {
            wm?.addView(dot, lp)
            cursor = dot
        } catch (e: Exception) {
            cursor = null
        }
    }

    private fun hideCursor() {
        cursor?.let { runCatching { wm?.removeView(it) } }
        cursor = null
    }

    fun screenWidth(): Int = resources.displayMetrics.widthPixels
    fun screenHeight(): Int = resources.displayMetrics.heightPixels

    /** Normalised 0..1 pointer position from the host. */
    fun moveTo(nx: Float, ny: Float) {
        val w = screenWidth().toFloat()
        val h = screenHeight().toFloat()
        val x = min(max(nx * (w - 1), 0f), w - 1)
        val y = min(max(ny * (h - 1), 0f), h - 1)
        val node = cursor ?: return
        val lp = node.layoutParams as WindowManager.LayoutParams
        if (pressing) {
            // drag: keep the gesture alive by replaying a stroke to the new point
            stroke(cursorX, cursorY, x, y, 1L)
        }
        lp.x = x.toInt()
        lp.y = y.toInt()
        runCatching { wm?.updateViewLayout(node, lp) }
        cursorX = x
        cursorY = y
    }

    fun click(down: Boolean) {
        if (down) {
            pressing = true
        } else {
            pressing = false
            stroke(cursorX, cursorY, cursorX, cursorY, 1L)
        }
    }

    fun scroll(sy: Float) {
        val distance = 240f * (if (sy < 0) -1 else 1) * min(max(kotlin.math.abs(sy), 1f), 5f)
        val target = min(max(cursorY + distance, 0f), screenHeight() - 1f)
        stroke(cursorX, cursorY, cursorX, target, 180L)
        moveTo(cursorX / screenWidth(), target / screenHeight())
    }

    fun typeText(text: String) {
        val node = rootInActiveWindow ?: return
        val args = android.os.Bundle()
        val input = node.findFocus(android.view.accessibility.AccessibilityNodeInfo.FOCUS_INPUT)
        if (input != null) {
            args.putCharSequence(
                android.view.accessibility.AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                text
            )
            input.performAction(android.view.accessibility.AccessibilityNodeInfo.ACTION_SET_TEXT, args)
        }
    }

    fun back(): Boolean = performGlobalAction(GLOBAL_ACTION_BACK)
    fun home(): Boolean = performGlobalAction(GLOBAL_ACTION_HOME)

    private fun stroke(fromX: Float, fromY: Float, toX: Float, toY: Float, ms: Long) {
        val path = Path().apply {
            moveTo(fromX, fromY)
            lineTo(toX, toY)
        }
        val gesture = GestureDescription.Builder()
            .addStroke(GestureDescription.StrokeDescription(path, 0, ms))
            .build()
        dispatchGesture(gesture, null, null)
    }
}
