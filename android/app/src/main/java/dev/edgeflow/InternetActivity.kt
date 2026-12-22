package dev.edgeflow

import android.annotation.SuppressLint
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.view.WindowManager
import android.webkit.WebChromeClient
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient

/**
 * Your PC from anywhere: the edgeflow web viewer (edgeflow/web/index.html,
 * bundled as an asset) in a WebView. It reaches the PC over the internet with
 * WebRTC: the free PeerJS server introduces the two sides, then the screen
 * comes straight to this device (or through a relay), encrypted.
 */
class InternetActivity : Activity() {

    companion object {
        fun open(ctx: Context) {
            ctx.startActivity(Intent(ctx, InternetActivity::class.java))
        }

        /** Straight into a session with a device the person typed in the app. */
        fun open(ctx: Context, id: String, code: String) {
            ctx.startActivity(Intent(ctx, InternetActivity::class.java)
                .putExtra("id", id).putExtra("code", code))
        }
    }

    private lateinit var web: WebView

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        window.statusBarColor = Color.BLACK
        window.navigationBarColor = Color.BLACK
        web = WebView(this)
        web.setBackgroundColor(Color.BLACK)
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.settings.mediaPlaybackRequiresUserGesture = false
        web.webChromeClient = WebChromeClient()
        web.webViewClient = object : WebViewClient() {
            // links out of the viewer open in the real browser
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                if (url.scheme == "file") return false
                try { startActivity(Intent(Intent.ACTION_VIEW, url)) } catch (_: Exception) {}
                return true
            }
        }
        val prefs = getSharedPreferences(LinkService.PREFS, MODE_PRIVATE)
        val name = prefs.getString("name", null) ?: (Build.MODEL ?: "Android")
        // the pairing code is the same one the app uses on the Wi-Fi
        val id = intent.getStringExtra("id") ?: ""
        val code = intent.getStringExtra("code") ?: (prefs.getString("code", "") ?: "")
        var hash = "name=" + Uri.encode(name) + (if (code.isNotEmpty()) "&code=" + Uri.encode(code) else "")
        if (id.isNotEmpty()) hash += "&id=" + Uri.encode(id) + "&auto=1"
        web.loadUrl("file:///android_asset/index.html#$hash")
        setContentView(web)
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else {
            @Suppress("DEPRECATION")
            super.onBackPressed()
        }
    }

    override fun onDestroy() {
        web.destroy()
        super.onDestroy()
    }
}
