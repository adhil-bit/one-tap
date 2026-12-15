package dev.edgeflow

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.net.Uri
import android.os.Bundle
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.View
import android.widget.FrameLayout
import com.google.zxing.BinaryBitmap
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader

/**
 * Scans the QR code in the PC window (edgeflow://pair?h=..&p=..&c=..&n=..)
 * and hands address + code back to MainActivity.
 */
@Suppress("DEPRECATION")   // android.hardware.Camera: no AndroidX/CameraX on purpose
class ScanActivity : Activity(), SurfaceHolder.Callback, android.hardware.Camera.PreviewCallback {

    private var camera: android.hardware.Camera? = null
    private val reader = QRCodeReader()
    @Volatile private var busy = false
    private var done = false
    private lateinit var ui: Ui

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ui = Ui(this)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        val surface = SurfaceView(this)
        surface.holder.addCallback(this)
        root.addView(surface)
        root.addView(Frame(this))
        val hint = ui.text("Point the camera at the QR code in the edgeflow window on your PC",
            15f, Color.WHITE).apply {
            gravity = Gravity.CENTER
            setPadding(ui.dp(32), 0, ui.dp(32), ui.dp(48))
        }
        root.addView(hint, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM))
        val close = ui.button("Cancel", "ghost") { finish() }
        root.addView(close, FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.END).apply {
            setMargins(0, ui.dp(36), ui.dp(16), 0) })
        setContentView(root)
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 7)
        }
    }

    override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, res: IntArray) {
        if (res.isEmpty() || res[0] != PackageManager.PERMISSION_GRANTED) finish()
        else recreate()
    }

    private class Frame(a: Activity) : View(a) {
        private val dim = Paint().apply { color = 0x99000000.toInt() }
        private val edge = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            color = Color.WHITE; style = Paint.Style.STROKE
            strokeWidth = a.resources.displayMetrics.density * 3
        }
        override fun onDraw(c: Canvas) {
            val s = minOf(width, height) * 0.68f
            val l = (width - s) / 2; val t = (height - s) / 2.4f
            c.drawRect(0f, 0f, width.toFloat(), t, dim)
            c.drawRect(0f, t + s, width.toFloat(), height.toFloat(), dim)
            c.drawRect(0f, t, l, t + s, dim)
            c.drawRect(l + s, t, width.toFloat(), t + s, dim)
            val r = resources.displayMetrics.density * 18
            c.drawRoundRect(RectF(l, t, l + s, t + s), r, r, edge)
        }
    }

    override fun surfaceCreated(holder: SurfaceHolder) {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        try {
            val cam = android.hardware.Camera.open()
            cam.setDisplayOrientation(90)
            val params = cam.parameters
            if (params.supportedFocusModes?.contains(
                    android.hardware.Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE) == true) {
                params.focusMode = android.hardware.Camera.Parameters.FOCUS_MODE_CONTINUOUS_PICTURE
            }
            // a mid-size preview decodes fast and is sharp enough for a screen QR
            params.supportedPreviewSizes?.minByOrNull { kotlin.math.abs(it.width - 1280) }?.let {
                params.setPreviewSize(it.width, it.height)
            }
            cam.parameters = params
            cam.setPreviewDisplay(holder)
            cam.setPreviewCallback(this)
            cam.startPreview()
            camera = cam
        } catch (e: Exception) {
            LinkService.instance?.note("Camera unavailable: ${e.message}")
            finish()
        }
    }

    override fun surfaceChanged(holder: SurfaceHolder, format: Int, width: Int, height: Int) {}
    override fun surfaceDestroyed(holder: SurfaceHolder) = release()

    override fun onPause() { release(); super.onPause() }

    private fun release() {
        camera?.let { runCatching { it.setPreviewCallback(null); it.stopPreview(); it.release() } }
        camera = null
    }

    override fun onPreviewFrame(data: ByteArray, cam: android.hardware.Camera) {
        if (busy || done) return
        val size = runCatching { cam.parameters.previewSize }.getOrNull() ?: return
        busy = true
        Thread({
            try {
                val src = PlanarYUVLuminanceSource(data, size.width, size.height, 0, 0,
                    size.width, size.height, false)
                val text = reader.decode(BinaryBitmap(HybridBinarizer(src))).text
                runOnUiThread { onCode(text) }
            } catch (_: Exception) {
                // no QR in this frame
            } finally {
                busy = false
            }
        }, "edgeflow-qr").start()
    }

    private fun onCode(text: String) {
        if (done) return
        val uri = Uri.parse(text)
        if (uri.scheme != "edgeflow" || uri.getQueryParameter("h").isNullOrEmpty()) return
        done = true
        setResult(RESULT_OK, Intent().setData(uri))
        finish()
    }
}
