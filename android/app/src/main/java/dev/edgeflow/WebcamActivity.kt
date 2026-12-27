package dev.edgeflow

import android.Manifest
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.os.Bundle
import android.os.SystemClock
import android.view.Gravity
import android.view.SurfaceHolder
import android.view.SurfaceView
import android.view.WindowManager
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.Toast
import java.io.ByteArrayOutputStream

/**
 * Phone as webcam (premium): shows the camera and streams it to the paired PC
 * as JPEG frames (about 15 a second, 720p) while this screen is open. On the PC
 * the frames feed a virtual camera (Linux) or the "Phone camera" window.
 */
@Suppress("DEPRECATION")   // android.hardware.Camera: no AndroidX/CameraX on purpose
class WebcamActivity : Activity(), SurfaceHolder.Callback, android.hardware.Camera.PreviewCallback {

    companion object {
        @Volatile var instance: WebcamActivity? = null
        private const val FRAME_GAP_MS = 66L      // ~15 fps
        private const val QUALITY = 70

        fun open(ctx: Context) {
            if (!Pricing.has(ctx, "webcam")) {
                Toast.makeText(ctx, Pricing.lockedNote("webcam"), Toast.LENGTH_LONG).show(); return
            }
            ctx.startActivity(Intent(ctx, WebcamActivity::class.java))
        }
    }

    private var camera: android.hardware.Camera? = null
    private var holder: SurfaceHolder? = null
    private var front = false
    private var lastSent = 0L
    @Volatile private var encoding = false
    private lateinit var ui: Ui
    private lateinit var status: android.widget.TextView

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (!Pricing.has(this, "webcam")) {
            Toast.makeText(this, Pricing.lockedNote("webcam"), Toast.LENGTH_LONG).show(); finish(); return
        }
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        ui = Ui(this)
        val root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK) }
        val surface = SurfaceView(this)
        surface.holder.addCallback(this)
        root.addView(surface)
        status = ui.text("", 14f, Color.WHITE).apply {
            setPadding(ui.dp(14), ui.dp(8), ui.dp(14), ui.dp(8))
            background = ui.rounded(0xAA000000.toInt(), 16)
        }
        root.addView(status, FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.TOP or Gravity.START).apply {
            setMargins(ui.dp(16), ui.dp(16), 0, 0) })
        val bar = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        bar.addView(ui.button("Flip camera", "dark") { flip() })
        bar.addView(ui.button("Stop", "dark") { finish() }, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply {
            leftMargin = ui.dp(10) })
        root.addView(bar, FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT,
            FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL).apply {
            setMargins(0, 0, 0, ui.dp(20)) })
        setContentView(root)
        instance = this
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 8)
        }
        renderStatus()
    }

    override fun onRequestPermissionsResult(code: Int, perms: Array<out String>, res: IntArray) {
        if (res.isEmpty() || res[0] != PackageManager.PERMISSION_GRANTED) {
            Toast.makeText(this, "The webcam needs the camera permission", Toast.LENGTH_LONG).show(); finish()
        } else holder?.let { openCamera(it) }
    }

    private fun renderStatus() {
        val link = LinkService.instance
        status.text = if (link?.state == LinkService.State.CONNECTED) "● Live on your PC"
        else "Not connected: connect to your PC first"
    }

    override fun surfaceCreated(h: SurfaceHolder) { holder = h; openCamera(h) }
    override fun surfaceChanged(h: SurfaceHolder, format: Int, width: Int, height: Int) {}
    override fun surfaceDestroyed(h: SurfaceHolder) { holder = null; release() }

    private fun cameraId(): Int {
        val want = if (front) android.hardware.Camera.CameraInfo.CAMERA_FACING_FRONT
                   else android.hardware.Camera.CameraInfo.CAMERA_FACING_BACK
        val info = android.hardware.Camera.CameraInfo()
        for (i in 0 until android.hardware.Camera.getNumberOfCameras()) {
            android.hardware.Camera.getCameraInfo(i, info)
            if (info.facing == want) return i
        }
        return 0
    }

    private fun openCamera(h: SurfaceHolder) {
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) return
        release()
        try {
            val cam = android.hardware.Camera.open(cameraId())
            cam.setDisplayOrientation(0)          // the screen is locked to landscape
            val params = cam.parameters
            val modes = params.supportedFocusModes ?: emptyList()
            if (android.hardware.Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO in modes) {
                params.focusMode = android.hardware.Camera.Parameters.FOCUS_MODE_CONTINUOUS_VIDEO
            }
            params.previewFormat = ImageFormat.NV21
            params.supportedPreviewSizes?.minByOrNull {
                kotlin.math.abs(it.width - 1280) + kotlin.math.abs(it.height - 720)
            }?.let { params.setPreviewSize(it.width, it.height) }
            cam.parameters = params
            cam.setPreviewDisplay(h)
            cam.setPreviewCallback(this)
            cam.startPreview()
            camera = cam
            LinkService.instance?.sendCamState(true)
        } catch (e: Exception) {
            LinkService.instance?.note("Camera unavailable: ${e.message}")
            Toast.makeText(this, "Camera unavailable", Toast.LENGTH_LONG).show()
        }
    }

    private fun flip() {
        front = !front
        holder?.let { openCamera(it) }
    }

    override fun onPreviewFrame(data: ByteArray, cam: android.hardware.Camera) {
        val now = SystemClock.elapsedRealtime()
        if (encoding || now - lastSent < FRAME_GAP_MS) return
        val link = LinkService.instance ?: return
        if (link.state != LinkService.State.CONNECTED) return
        val size = runCatching { cam.parameters.previewSize }.getOrNull() ?: return
        lastSent = now
        encoding = true
        val copy = data.copyOf()
        Thread({
            try {
                val out = ByteArrayOutputStream(64 * 1024)
                YuvImage(copy, ImageFormat.NV21, size.width, size.height, null)
                    .compressToJpeg(Rect(0, 0, size.width, size.height), QUALITY, out)
                link.sendCamFrame(out.toByteArray(), size.width, size.height)
            } catch (_: Exception) {
                // a frame that fails is skipped
            } finally {
                encoding = false
            }
        }, "ef-cam-jpeg").start()
    }

    override fun onResume() {
        super.onResume()
        if (::status.isInitialized) renderStatus()
        holder?.let { if (camera == null) openCamera(it) }
    }

    override fun onPause() { release(); super.onPause() }

    override fun onDestroy() {
        if (instance === this) instance = null
        super.onDestroy()
    }

    private fun release() {
        val cam = camera ?: return
        camera = null
        runCatching { cam.setPreviewCallback(null); cam.stopPreview(); cam.release() }
        LinkService.instance?.sendCamState(false)
    }
}
