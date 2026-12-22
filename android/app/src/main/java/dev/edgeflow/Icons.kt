package dev.edgeflow

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.view.View

/**
 * Small line icons drawn in code (the app has no image libraries), on a
 * 24 x 24 grid like common icon sets, scaled to the view.
 */
class IconView(ctx: Context, var kind: String, var color: Int) : View(ctx) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
    }

    fun set(kind: String = this.kind, color: Int = this.color) {
        this.kind = kind; this.color = color; invalidate()
    }

    override fun onDraw(c: Canvas) {
        val s = minOf(width, height) / 24f
        c.save()
        c.translate((width - 24 * s) / 2, (height - 24 * s) / 2)
        c.scale(s, s)
        paint.color = color
        paint.strokeWidth = 2f
        paint.style = Paint.Style.STROKE
        fun rr(l: Float, t: Float, r: Float, b: Float, rad: Float) = c.drawRoundRect(RectF(l, t, r, b), rad, rad, paint)
        fun ln(x1: Float, y1: Float, x2: Float, y2: Float) = c.drawLine(x1, y1, x2, y2, paint)
        fun path(vararg pts: Float) {
            val p = Path(); p.moveTo(pts[0], pts[1])
            var i = 2
            while (i < pts.size) { p.lineTo(pts[i], pts[i + 1]); i += 2 }
            c.drawPath(p, paint)
        }
        when (kind) {
            "mouse" -> { rr(6f, 3f, 18f, 21f, 6f); ln(12f, 7f, 12f, 11f) }
            "remote" -> { rr(2f, 4f, 16f, 14f, 2f); rr(17f, 8f, 22f, 20f, 1.5f); ln(6f, 18f, 12f, 18f) }
            "gear" -> {
                c.drawCircle(12f, 12f, 3f, paint)
                c.drawCircle(12f, 12f, 7f, paint)
                for (a in 0 until 8) {
                    val r = Math.toRadians(a * 45.0)
                    ln(12f + 7f * Math.cos(r).toFloat(), 12f + 7f * Math.sin(r).toFloat(),
                        12f + 10f * Math.cos(r).toFloat(), 12f + 10f * Math.sin(r).toFloat())
                }
            }
            "monitor" -> { rr(3f, 4f, 21f, 16f, 2f); ln(8f, 20f, 16f, 20f); ln(12f, 16f, 12f, 20f) }
            "upload" -> { ln(12f, 15f, 12f, 3f); path(7f, 8f, 12f, 3f, 17f, 8f); path(4f, 15f, 4f, 19f, 6f, 21f, 18f, 21f, 20f, 19f, 20f, 15f) }
            "clip" -> { rr(8f, 3f, 16f, 7f, 1f); path(8f, 5f, 6f, 5f, 4f, 7f, 4f, 19f, 6f, 21f, 18f, 21f, 20f, 19f, 20f, 7f, 18f, 5f, 16f, 5f) }
            "sound" -> { path(11f, 5f, 6f, 9f, 2f, 9f, 2f, 15f, 6f, 15f, 11f, 19f, 11f, 5f)
                c.drawArc(RectF(10.5f, 7f, 18.5f, 17f), -55f, 110f, false, paint)
                c.drawArc(RectF(9f, 3f, 23f, 21f), -55f, 110f, false, paint) }
            "soundOff" -> { path(11f, 5f, 6f, 9f, 2f, 9f, 2f, 15f, 6f, 15f, 11f, 19f, 11f, 5f); ln(16f, 9f, 22f, 15f); ln(22f, 9f, 16f, 15f) }
            "bell" -> { path(6f, 17f, 6f, 10f); c.drawArc(RectF(6f, 3f, 18f, 15f), 180f, 180f, false, paint)
                path(18f, 9f, 18f, 17f); ln(3f, 17f, 21f, 17f); c.drawArc(RectF(10f, 19f, 14f, 23f), 0f, 180f, false, paint) }
            "back" -> { paint.strokeWidth = 2.4f; path(15f, 18f, 9f, 12f, 15f, 6f) }
            "chevron" -> { path(9f, 6f, 15f, 12f, 9f, 18f) }
            "check" -> { paint.strokeWidth = 2.6f; path(5f, 12.5f, 10f, 17.5f, 19f, 7f) }
            "pointer" -> { paint.style = Paint.Style.FILL; val p = Path(); p.moveTo(5f, 3f); p.lineTo(17f, 11f); p.lineTo(11.5f, 12.2f); p.lineTo(9f, 18f); p.close(); c.drawPath(p, paint) }
            "keyboard" -> { rr(2f, 6f, 22f, 18f, 2f); for (x in listOf(6f, 10f, 14f, 18f)) ln(x, 10f, x + 0.01f, 10f); ln(7f, 14f, 17f, 14f) }
            "link" -> { c.drawArc(RectF(3f, 8f, 13f, 16f), 90f, 180f, false, paint); ln(8f, 8f, 11f, 8f); ln(8f, 16f, 11f, 16f)
                c.drawArc(RectF(11f, 8f, 21f, 16f), -90f, 180f, false, paint); ln(13f, 8f, 16f, 8f); ln(13f, 16f, 16f, 16f); ln(9f, 12f, 15f, 12f) }
        }
        c.restore()
    }
}
