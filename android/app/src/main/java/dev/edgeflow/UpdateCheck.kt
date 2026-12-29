package dev.edgeflow

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.net.Uri
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * "Update available" popup. Reads the public version.json published with the web
 * viewer (edgeflow/web/version.json): a plain GET with no ID or device data. At most
 * once every 12 hours, and never again for a version the user chose to skip.
 */
object UpdateCheck {
    const val UPDATE_URL = "https://adhil-bit.github.io/one-tap/version.json"
    private const val EVERY_MS = 12 * 3600 * 1000L

    data class Info(val version: String, val title: String, val notes: List<String>, val link: String)

    fun parse(v: String): List<Int> = Regex("\\d+").findAll(v).take(4).map { it.value.toInt() }.toList()

    fun newer(remote: String, local: String): Boolean {
        val a = parse(remote); val b = parse(local)
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }; val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    private fun installed(ctx: Context): String =
        runCatching { ctx.packageManager.getPackageInfo(ctx.packageName, 0).versionName }.getOrNull() ?: "0"

    /** Checks in the background and shows the popup on [activity] if an update is out. */
    fun maybeCheck(activity: Activity) {
        val prefs = activity.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        if (now - prefs.getLong("update_checked", 0L) < EVERY_MS) return
        prefs.edit().putLong("update_checked", now).apply()
        val current = installed(activity)
        val skip = prefs.getString("skip_version", "") ?: ""
        Thread({
            val info = fetch(current, skip) ?: return@Thread
            activity.runOnUiThread { if (!activity.isFinishing) show(activity, info) }
        }, "ef-update").start()
    }

    private fun fetch(current: String, skip: String): Info? = try {
        val conn = (URL(UPDATE_URL).openConnection() as HttpURLConnection).apply {
            connectTimeout = 6000; readTimeout = 6000; setRequestProperty("User-Agent", "edgeflow")
        }
        val body = conn.inputStream.use { it.readBytes().decodeToString() }
        conn.disconnect()
        val j = JSONObject(body)
        val version = j.optString("version")
        if (!newer(version, current) || version == skip) null
        else {
            val notes = j.optJSONArray("notes")?.let { a -> (0 until minOf(a.length(), 8)).map { a.optString(it).take(200) } }
                ?: emptyList()
            val link = j.optJSONObject("downloads")?.optString("android").orEmpty()
                .ifEmpty { j.optString("page") }
            Info(version, j.optString("title").take(80), notes, if (link.startsWith("https://")) link else "")
        }
    } catch (e: Exception) {
        null
    }

    private fun show(activity: Activity, info: Info) {
        val text = buildString {
            if (info.title.isNotEmpty()) append(info.title).append("\n\n")
            if (info.notes.isNotEmpty()) {
                append("What's fixed and new:\n")
                info.notes.forEach { append("•  ").append(it).append('\n') }
            }
        }.trim()
        AlertDialog.Builder(activity)
            .setTitle("Update available: edgeflow ${info.version}")
            .setMessage(text)
            .setPositiveButton("Download") { _, _ ->
                runCatching {
                    activity.startActivity(Intent(Intent.ACTION_VIEW,
                        Uri.parse(info.link.ifEmpty { "https://adhil-bit.github.io/one-tap/" })))
                }
            }
            .setNegativeButton("Later", null)
            .setNeutralButton("Skip this version") { _, _ ->
                activity.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE)
                    .edit().putString("skip_version", info.version).apply()
            }
            .show()
    }
}
