package dev.edgeflow

import android.app.Notification
import android.app.RemoteInput
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONObject

/**
 * Sends phone notifications to the PC (title, text, and whether a reply is
 * possible). The PC shows them as toasts, pulls out verification codes
 * (Ctrl+Alt+V) and can send a reply back.
 *
 * Only runs once the user grants notification access, and only forwards while
 * "Send notifications to PC" is on.
 */
class NotifyListener : NotificationListenerService() {

    companion object {
        @Volatile var instance: NotifyListener? = null
        private val replyActions = LinkedHashMap<String, Notification.Action>()

        fun hasAccess(ctx: Context): Boolean {
            val flat = Settings.Secure.getString(ctx.contentResolver,
                "enabled_notification_listeners") ?: return false
            val me = ComponentName(ctx, NotifyListener::class.java).flattenToString()
            return flat.split(":").any { it == me }
        }

        fun openAccessSettings(ctx: Context) {
            ctx.startActivity(Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS")
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }

        /** Reply typed on the PC. */
        fun reply(ctx: Context, key: String, text: String) {
            if (!Pricing.has(ctx, "reply")) return
            val svc = instance ?: return
            val action = synchronized(replyActions) { replyActions[key] } ?: run {
                LinkService.instance?.note("That notification can't be answered any more")
                return
            }
            val inputs = action.remoteInputs ?: return
            val intent = Intent()
            val results = Bundle()
            for (ri in inputs) results.putCharSequence(ri.resultKey, text)
            RemoteInput.addResultsToIntent(inputs, intent, results)
            try {
                action.actionIntent.send(svc, 0, intent)
                LinkService.instance?.note("Reply sent")
            } catch (e: Exception) {
                LinkService.instance?.note("Reply failed: ${e.message}")
            }
        }
    }

    override fun onListenerConnected() { instance = this }
    override fun onListenerDisconnected() { instance = null }
    override fun onDestroy() { instance = null; super.onDestroy() }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val prefs = getSharedPreferences(LinkService.PREFS, MODE_PRIVATE)
        if (!prefs.getBoolean("relay", false)) return
        val link = LinkService.instance ?: return
        if (link.state != LinkService.State.CONNECTED) return
        if (sbn.packageName == packageName || sbn.isOngoing) return
        val n = sbn.notification
        if ((n.flags and Notification.FLAG_GROUP_SUMMARY) != 0) return
        val skip = prefs.getStringSet("relay_skip", emptySet()) ?: emptySet()
        if (sbn.packageName in skip) return

        val ex = n.extras
        val title = ex.getCharSequence(Notification.EXTRA_TITLE)?.toString() ?: ""
        val text = (ex.getCharSequence(Notification.EXTRA_BIG_TEXT)
            ?: ex.getCharSequence(Notification.EXTRA_TEXT))?.toString() ?: ""
        if (title.isBlank() && text.isBlank()) return

        val reply = n.actions?.firstOrNull { a -> a.remoteInputs?.isNotEmpty() == true }
        if (reply != null) synchronized(replyActions) {
            replyActions[sbn.key] = reply
            while (replyActions.size > 40) replyActions.remove(replyActions.keys.first())
        }
        val app = runCatching {
            packageManager.getApplicationLabel(
                packageManager.getApplicationInfo(sbn.packageName, 0)).toString()
        }.getOrDefault(sbn.packageName)
        link.sendNotification(JSONObject()
            .put("app", app).put("title", title).put("text", text.take(500))
            .put("key", sbn.key).put("reply", reply != null && Pricing.has(this, "reply")))
    }
}
