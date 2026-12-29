package dev.edgeflow

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.widget.Toast

/**
 * Phone -> PC without opening the app:
 *  - Share menu: files, photos or text  -> "edgeflow"
 *  - Select text -> More (⋮) -> "edgeflow to PC" (PROCESS_TEXT)
 * Text lands on the PC clipboard (Ctrl+V); files in Downloads/edgeflow.
 */
class ShareActivity : Activity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val link = LinkService.instance
        val ok = if (link == null || link.state != LinkService.State.CONNECTED) {
            false
        } else when (intent?.action) {
            Intent.ACTION_PROCESS_TEXT -> {
                val t = intent.getCharSequenceExtra(Intent.EXTRA_PROCESS_TEXT)?.toString()
                t != null && link.sendText(t)
            }
            Intent.ACTION_SEND -> {
                val uri = stream()
                if (uri != null) link.sendUris(listOf(uri))
                else intent.getStringExtra(Intent.EXTRA_TEXT)?.let { link.sendText(it) } ?: false
            }
            Intent.ACTION_SEND_MULTIPLE -> {
                val uris = streams()
                uris.isNotEmpty() && link.sendUris(uris)
            }
            else -> false
        }
        val files = intent?.action == Intent.ACTION_SEND_MULTIPLE ||
            (intent?.action == Intent.ACTION_SEND && stream() != null)
        Toast.makeText(this,
            if (ok) "Sent to your PC"
            else if (files && !Pricing.has(this, "files")) Pricing.lockedNote("files")
            else "Not connected - open edgeflow and connect first",
            Toast.LENGTH_SHORT).show()
        finish()
    }

    @Suppress("DEPRECATION")
    private fun stream(): Uri? =
        if (Build.VERSION.SDK_INT >= 33) intent.getParcelableExtra(Intent.EXTRA_STREAM, Uri::class.java)
        else intent.getParcelableExtra(Intent.EXTRA_STREAM)

    @Suppress("DEPRECATION")
    private fun streams(): List<Uri> =
        (if (Build.VERSION.SDK_INT >= 33)
            intent.getParcelableArrayListExtra(Intent.EXTRA_STREAM, Uri::class.java)
        else intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM)) ?: emptyList()
}
