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
    val FEATURES = mapOf("files" to "premium", "reply" to "premium", "qr_pair" to "premium", "webcam" to "premium")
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

    /** Whether this phone may use a paid feature right now. */
    fun has(ctx: Context, feature: String): Boolean {
        if (!PAID_FEATURES_LOCKED || feature !in FEATURES) return true
        val data = info(ctx) ?: return false
        val plan = PLANS.firstOrNull { it.key == data.optString("p") } ?: return false
        return FEATURES[feature] in plan.covers
    }

    fun lockedNote(feature: String): String =
        "${FEATURE_NAMES[feature] ?: feature} needs a premium license key (Settings)"
}
