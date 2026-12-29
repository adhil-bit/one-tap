package dev.edgeflow

import android.content.Context
import android.util.Base64
import org.json.JSONObject
import java.security.KeyFactory
import java.security.Signature
import java.security.spec.X509EncodedKeySpec

/**
 * Paid plans and license keys (mirrors edgeflow/pricing.py on the PC).
 *
 * ENABLED shows the plan list in Settings (hidden for now). PAID_FEATURES_LOCKED
 * makes the premium features need a license key. Keys are signed by the owner
 * (tools/license_tool.py) and checked here offline against PUBLIC_KEY_B64: no
 * server, no login. A valid key on the PC is shared with the phone when they pair.
 */
object Pricing {
    /** Shows the plan list. Keep false until pricing is announced. */
    const val ENABLED = false

    /** Premium features need a valid license key while this is true. */
    const val PAID_FEATURES_LOCKED = true

    /** Free year: the normal features (mouse & keyboard, remote screen) work this many
     *  days from first launch, then need their plan. Premium has no trial. 0 = off. */
    const val TRIAL_DAYS = 365

    /** Written by `python tools/license_tool.py genkey`. Empty: no key is valid yet. */
    const val PUBLIC_KEY_B64 = ""

    private const val KEY_PREFIX = "EF1-"
    private const val PREF = "license"

    data class Plan(val key: String, val name: String, val priceUsd: Int, val billing: String,
                    val covers: Set<String>)

    val PLANS = listOf(
        Plan("screen", "Remote screen", 6, "one-time", setOf("remote_screen")),
        Plan("mouse", "Mouse & keyboard sharing", 7, "one-time", setOf("mouse_share")),
        Plan("premium", "All premium features", 9, "one-time", setOf("remote_screen", "mouse_share", "premium")),
    )

    /** Paid features and the plan scope that unlocks each. */
    val FEATURES = mapOf("mouse_share" to "mouse_share", "remote_screen" to "remote_screen",
        "files" to "premium", "reply" to "premium", "qr_pair" to "premium", "webcam" to "premium")
    /** Normal features: free for the first TRIAL_DAYS. */
    val TRIAL_FEATURES = setOf("mouse_share", "remote_screen")
    val BASIC_NAMES = mapOf("mouse_share" to "Mouse & keyboard", "remote_screen" to "Remote screen")
    val FEATURE_NAMES = mapOf("files" to "File transfer", "reply" to "Reply from PC",
        "qr_pair" to "QR pairing", "webcam" to "Phone as webcam")

    fun visiblePlans(): List<Plan> = if (ENABLED) PLANS else emptyList()

    fun priceLabel(plan: Plan): String = "\$${plan.priceUsd} ${plan.billing}"

    private fun b64url(s: String): ByteArray = Base64.decode(s, Base64.URL_SAFE or Base64.NO_WRAP or Base64.NO_PADDING)

    /** The key's payload if its signature is good, else null. */
    fun verify(key: String?, publicKeyB64: String = PUBLIC_KEY_B64): JSONObject? {
        val k = key?.trim() ?: return null
        if (publicKeyB64.isEmpty() || !k.startsWith(KEY_PREFIX) || !k.contains('.')) return null
        return try {
            val (body, sig) = k.removePrefix(KEY_PREFIX).split('.', limit = 2)
            val payload = b64url(body)
            val pub = KeyFactory.getInstance("EC").generatePublic(
                X509EncodedKeySpec(Base64.decode(publicKeyB64, Base64.DEFAULT)))
            val ok = Signature.getInstance("SHA256withECDSA").run {
                initVerify(pub); update(payload); verify(b64url(sig))
            }
            if (!ok) return null
            val data = JSONObject(String(payload, Charsets.UTF_8))
            if (data.optInt("v") != 1 || PLANS.none { it.key == data.optString("p") }) null else data
        } catch (e: Exception) {
            null
        }
    }

    fun currentKey(ctx: Context): String =
        ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE).getString(PREF, "") ?: ""

    fun info(ctx: Context): JSONObject? = verify(currentKey(ctx))

    /** Saves a key if it is valid; returns whether it was accepted. */
    fun setLicense(ctx: Context, key: String): Boolean {
        if (verify(key) == null) return false
        ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE).edit().putString(PREF, key.trim()).apply()
        return true
    }

    fun clearLicense(ctx: Context) {
        ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE).edit().remove(PREF).apply()
    }

    /** When the trial began (ms): the first time the app asked, saved then. */
    fun trialStart(ctx: Context): Long {
        val prefs = ctx.getSharedPreferences(LinkService.PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val saved = prefs.getLong("trial_start", 0L)
        if (saved in 1..(now + 86_400_000L)) return saved
        prefs.edit().putLong("trial_start", now).apply()
        return now
    }

    /** Whole days of free trial left on this phone (0 when over or off). */
    fun trialDaysLeft(ctx: Context): Int {
        if (TRIAL_DAYS <= 0) return 0
        val left = trialStart(ctx) + TRIAL_DAYS * 86_400_000L - System.currentTimeMillis()
        return if (left <= 0) 0 else ((left + 86_399_999L) / 86_400_000L).toInt()
    }

    fun trialActive(ctx: Context): Boolean = trialDaysLeft(ctx) > 0

    /** Whether this phone may use a paid feature right now. */
    fun has(ctx: Context, feature: String): Boolean {
        if (!PAID_FEATURES_LOCKED || feature !in FEATURES) return true
        if (feature in TRIAL_FEATURES && trialActive(ctx)) return true
        val data = info(ctx) ?: return false
        val plan = PLANS.firstOrNull { it.key == data.optString("p") } ?: return false
        return FEATURES[feature] in plan.covers
    }

    fun lockedNote(feature: String): String =
        if (feature in TRIAL_FEATURES)
            "The free year of ${BASIC_NAMES[feature]} has ended: it needs a license key (Settings)"
        else "${FEATURE_NAMES[feature] ?: feature} needs a premium license key (Settings)"
}
