package dev.edgeflow

import android.content.Context
import android.content.res.ColorStateList
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView

/**
 * The edgeflow design language, shared with the desktop window: soft grey
 * background, white rounded cards, one blue accent, green for "connected".
 * Built in code because the app deliberately has no AndroidX/Material deps.
 */
class Palette(dark: Boolean) {
    val bg = if (dark) 0xFF0F1115.toInt() else 0xFFF4F6FB.toInt()
    val card = if (dark) 0xFF1A1D24.toInt() else Color.WHITE
    val line = if (dark) 0xFF2A2E38.toInt() else 0xFFE4E7EF.toInt()
    val text = if (dark) 0xFFF2F4F8.toInt() else 0xFF141822.toInt()
    val muted = if (dark) 0xFF9AA2B2.toInt() else 0xFF6B7385.toInt()
    val accent = if (dark) 0xFF4C82F7.toInt() else 0xFF2563EB.toInt()
    val accentSoft = if (dark) 0xFF1E2A44.toInt() else 0xFFE8EFFE.toInt()
    val good = if (dark) 0xFF34C368.toInt() else 0xFF16A34A.toInt()
    val goodSoft = if (dark) 0xFF15301F.toInt() else 0xFFE7F6EC.toInt()
    val warn = if (dark) 0xFFF5B83D.toInt() else 0xFFB45309.toInt()
    val warnSoft = if (dark) 0xFF33270F.toInt() else 0xFFFEF3E2.toInt()
    val danger = if (dark) 0xFFF26B6B.toInt() else 0xFFDC2626.toInt()
    val off = if (dark) 0xFF262A33.toInt() else 0xFFEEF0F4.toInt()
    // the second flow, "Remote screen", has its own colour so it never looks
    // like the mouse & keyboard flow
    val remote = if (dark) 0xFF9B6BFF.toInt() else 0xFF7C3AED.toInt()
    val remoteSoft = if (dark) 0xFF2A1F44.toInt() else 0xFFF1EBFE.toInt()
    val remoteText = if (dark) 0xFFD4C2FF.toInt() else 0xFF5B21B6.toInt()
    val accentText = if (dark) 0xFFB9CEFF.toInt() else 0xFF1E40AF.toInt()
    val isDark = dark

    companion object {
        fun of(ctx: Context): Palette = Palette(
            (ctx.resources.configuration.uiMode and Configuration.UI_MODE_NIGHT_MASK) ==
                Configuration.UI_MODE_NIGHT_YES)
    }
}

class Ui(val ctx: Context) {
    val p = Palette.of(ctx)
    private val density = ctx.resources.displayMetrics.density

    fun dp(v: Int): Int = (v * density + 0.5f).toInt()
    fun dpf(v: Float): Float = v * density

    fun rounded(color: Int, radiusDp: Int, stroke: Int = 0, strokeColor: Int = 0) =
        GradientDrawable().apply {
            setColor(color)
            cornerRadius = dpf(radiusDp.toFloat())
            if (stroke > 0) setStroke(dp(stroke), strokeColor)
        }

    fun ripple(base: GradientDrawable, rippleColor: Int): RippleDrawable =
        RippleDrawable(ColorStateList.valueOf(rippleColor), base, null)

    fun vbox(padH: Int = 0, padV: Int = 0) = LinearLayout(ctx).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(padH), dp(padV), dp(padH), dp(padV))
    }

    fun hbox() = LinearLayout(ctx).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
    }

    fun card(): LinearLayout = vbox(18, 16).apply {
        background = rounded(p.card, 20, 1, p.line)
        elevation = dpf(0.5f)
    }

    fun text(s: CharSequence, sizeSp: Float = 14f, color: Int = p.text,
             bold: Boolean = false) = TextView(ctx).apply {
        text = s
        textSize = sizeSp
        setTextColor(color)
        if (bold) typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
        setLineSpacing(0f, 1.15f)
    }

    fun title(s: String) = text(s, 17f, p.text, true)
    fun caption(s: String) = text(s, 13f, p.muted)
    fun overline(s: String) = text(s.uppercase(), 11f, p.muted, true).apply {
        letterSpacing = 0.08f
    }

    /** kind: primary | soft | ghost | danger | good */
    fun button(label: String, kind: String = "primary", onClick: () -> Unit) =
        TextView(ctx).apply {
            text = label
            textSize = 15f
            gravity = Gravity.CENTER
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            minHeight = dp(48)
            setPadding(dp(20), dp(12), dp(20), dp(12))
            isClickable = true
            isFocusable = true
            style(this, kind)
            setOnClickListener { onClick() }
        }

    fun style(v: TextView, kind: String) {
        val (bg, fg, stroke) = when (kind) {
            "primary" -> Triple(p.accent, Color.WHITE, 0)
            "soft" -> Triple(p.accentSoft, p.accent, 0)
            "danger" -> Triple(p.off, p.danger, 0)
            "good" -> Triple(p.goodSoft, p.good, 0)
            "remote" -> Triple(p.remote, Color.WHITE, 0)
            "remoteSoft" -> Triple(p.remoteSoft, p.remoteText, 0)
            "dark" -> Triple(p.text, p.card, 0)
            "onAccent" -> Triple(Color.WHITE, 0xFF1E3A8A.toInt(), 0)
            else -> Triple(p.card, p.text, p.line)
        }
        v.setTextColor(fg)
        v.background = ripple(rounded(bg, 14, if (stroke != 0) 1 else 0, stroke),
            if (kind == "primary" || kind == "remote" || kind == "dark") 0x33FFFFFF else 0x22000000)
    }

    fun pill(label: String, fg: Int, bg: Int) = text(label, 12f, fg, true).apply {
        setPadding(dp(10), dp(4), dp(10), dp(4))
        background = rounded(bg, 12)
    }

    fun divider() = View(ctx).apply {
        setBackgroundColor(p.line)
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1))
    }

    fun space(h: Int) = View(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(1, dp(h))
    }

    fun lp(w: Int = ViewGroup.LayoutParams.MATCH_PARENT,
           h: Int = ViewGroup.LayoutParams.WRAP_CONTENT, top: Int = 0, weight: Float = 0f) =
        LinearLayout.LayoutParams(w, h, weight).apply { topMargin = dp(top) }
}
