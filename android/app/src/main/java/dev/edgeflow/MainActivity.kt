package dev.edgeflow

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import android.text.InputType
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import kotlin.math.abs

/**
 * edgeflow does two separate things, and the app keeps them apart:
 *
 *  - Mouse & keyboard (blue): the PC's mouse and keyboard move onto this
 *    device over the same Wi-Fi, with clipboard, files and PC sound.
 *  - Remote screen (purple): see and control another device from anywhere
 *    by ID + code, or let someone see and control this one.
 *
 * Three tabs at the bottom (Mouse & keyboard, Remote screen, Settings), a
 * welcome page that explains the two once, a permissions page, and small
 * sub-pages (shortcuts, activity). All networking stays in LinkService and
 * HostScreenService so it keeps running in the background.
 */
class MainActivity : Activity() {

    companion object {
        const val VIEWER_URL = "https://adhil-bit.github.io/one-tap/"
    }

    private lateinit var ui: Ui
    private val p get() = ui.p
    private val prefs by lazy { getSharedPreferences(LinkService.PREFS, MODE_PRIVATE) }
    private val refresh: () -> Unit = { runOnUiThread { render() } }
    private val hostRefresh: () -> Unit = { runOnUiThread { renderShare() } }

    // frame
    private lateinit var content: FrameLayout
    private lateinit var navBar: LinearLayout
    private val tabs = mutableMapOf<String, View>()
    private val navItems = mutableMapOf<String, Pair<IconView, TextView>>()
    private var tab = "mouse"
    private var subPage: View? = null

    // mouse & keyboard
    private lateinit var heroCard: LinearLayout
    private lateinit var heroState: TextView
    private lateinit var heroTitle: TextView
    private lateinit var heroText: TextView
    private lateinit var heroActions: LinearLayout
    private lateinit var connectedBox: LinearLayout
    private lateinit var findBox: LinearLayout
    private lateinit var pcList: LinearLayout
    private lateinit var searchLink: TextView
    private lateinit var manualBox: LinearLayout
    private lateinit var hostField: EditText
    private lateinit var codeField: EditText
    private lateinit var soundTile: Tile
    private lateinit var notifTile: Tile
    private lateinit var posTitle: TextView
    private lateinit var posMini: PositionMini
    private var found: List<FoundPc> = emptyList()
    private var searching = false

    // remote screen
    private var remotePane = "control"
    private lateinit var segControl: TextView
    private lateinit var segShare: TextView
    private lateinit var controlPane: LinearLayout
    private lateinit var sharePane: LinearLayout
    private lateinit var idField: EditText
    private lateinit var rcodeField: EditText
    private lateinit var recentBox: LinearLayout
    private lateinit var wifiScreenRow: View
    private lateinit var hostSwitch: Switch
    private lateinit var hostIdView: TextView
    private lateinit var hostCodeView: TextView
    private lateinit var hostStatus: TextView
    private lateinit var viewersBox: LinearLayout
    private var hostRendering = false

    // settings
    private lateinit var permBox: LinearLayout
    private lateinit var setPosition: TextView
    private lateinit var swAudio: Switch
    private lateinit var swRelay: Switch
    private var settingsRendering = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Pricing.trialStart(this)            // the free trial counts from the first launch
        ui = Ui(this)
        window.statusBarColor = p.bg
        window.navigationBarColor = p.card
        if (!p.isDark) {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
        }
        setContentView(build())
        tab = prefs.getString("tab", "mouse") ?: "mouse"
        showTab(tab)
        if (!prefs.getBoolean("welcomed", false)) openSub(welcomePage())
        handleDeepLink(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        handleDeepLink(intent)
    }

    override fun onResume() {
        super.onResume()
        LinkService.listeners.add(refresh)
        HostScreenService.listeners.add(hostRefresh)
        render()
        UpdateCheck.maybeCheck(this)        // "Update available" popup, at most twice a day
        if (LinkService.instance?.state != LinkService.State.CONNECTED) search()
    }

    override fun onPause() {
        LinkService.listeners.remove(refresh)
        HostScreenService.listeners.remove(hostRefresh)
        super.onPause()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (subPage != null && prefs.getBoolean("welcomed", false)) { closeSub(); return }
        @Suppress("DEPRECATION")
        super.onBackPressed()
    }

    // ================================================================== frame
    private fun build(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(p.bg)
        }
        content = FrameLayout(this)
        root.addView(content, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        root.addView(View(this).apply { setBackgroundColor(p.line) },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1))
        navBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setBackgroundColor(p.card)
        }
        for ((key, label, icon) in listOf(
            Triple("mouse", "Mouse & keyboard", "mouse"),
            Triple("remote", "Remote screen", "remote"),
            Triple("settings", "Settings", "gear"))) {
            val item = ui.vbox().apply {
                gravity = Gravity.CENTER
                isClickable = true
                isFocusable = true
                contentDescription = label
                background = ui.ripple(ui.rounded(p.card, 0), 0x22000000)
                setOnClickListener { closeSubIfAny(); showTab(key) }
            }
            val iv = IconView(this, icon, p.muted)
            item.addView(iv, LinearLayout.LayoutParams(ui.dp(24), ui.dp(24)))
            val tv = ui.text(label, 12f, p.muted, true).apply { gravity = Gravity.CENTER }
            item.addView(tv, ui.lp(top = 4))
            navItems[key] = iv to tv
            navBar.addView(item, LinearLayout.LayoutParams(0, ui.dp(68), 1f))
        }
        root.addView(navBar)

        tabs["mouse"] = scroll(buildMouse())
        tabs["remote"] = scroll(buildRemote())
        tabs["settings"] = scroll(buildSettings())
        for (v in tabs.values) content.addView(v)
        return root
    }

    private fun scroll(v: View) = ScrollView(this).apply {
        isFillViewport = true
        setBackgroundColor(p.bg)
        addView(v)
    }

    private fun showTab(key: String) {
        tab = key
        prefs.edit().putString("tab", key).apply()
        for ((k, v) in tabs) v.visibility = if (k == key) View.VISIBLE else View.GONE
        for ((k, pair) in navItems) {
            val on = k == key
            val col = when {
                !on -> p.muted
                k == "mouse" -> p.accent
                k == "remote" -> p.remote
                else -> p.text
            }
            pair.first.set(color = col)
            pair.second.setTextColor(col)
            pair.second.typeface = android.graphics.Typeface.create(
                if (on) "sans-serif-medium" else "sans-serif", android.graphics.Typeface.NORMAL)
        }
        render()
    }

    /** A page over the tabs (welcome, setup, shortcuts, activity). */
    private fun openSub(v: View) {
        closeSubIfAny()
        val s = scroll(v)
        subPage = s
        content.addView(s)
        navBar.visibility = if (prefs.getBoolean("welcomed", false)) View.VISIBLE else View.GONE
    }

    private fun closeSub() {
        subPage?.let { content.removeView(it) }
        subPage = null
        navBar.visibility = View.VISIBLE
        render()
    }

    private fun closeSubIfAny() { if (subPage != null) closeSub() }

    // ================================================================== shared pieces
    private fun page() = ui.vbox(16, 0).apply { setPadding(ui.dp(16), ui.dp(8), ui.dp(16), ui.dp(24)) }

    private fun header(title: String, sub: String, icon: String, color: Int, tint: Int): View {
        val row = ui.hbox().apply { setPadding(ui.dp(4), ui.dp(16), 0, ui.dp(14)) }
        val box = FrameLayout(this).apply { background = ui.rounded(tint, 12) }
        box.addView(IconView(this, icon, color), FrameLayout.LayoutParams(ui.dp(24), ui.dp(24), Gravity.CENTER))
        row.addView(box, LinearLayout.LayoutParams(ui.dp(42), ui.dp(42)))
        val col = ui.vbox().apply { setPadding(ui.dp(12), 0, 0, 0) }
        col.addView(ui.text(title, 21f, p.text, true))
        col.addView(ui.caption(sub), ui.lp(top = 2))
        row.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        return row
    }

    private fun backHeader(title: String, sub: String, onBack: () -> Unit): View {
        val row = ui.hbox().apply { setPadding(0, ui.dp(12), 0, ui.dp(12)) }
        val back = FrameLayout(this).apply {
            isClickable = true
            contentDescription = "Back"
            background = ui.ripple(ui.rounded(p.bg, 12), 0x22000000)
            setOnClickListener { onBack() }
        }
        back.addView(IconView(this, "back", p.text), FrameLayout.LayoutParams(ui.dp(22), ui.dp(22), Gravity.CENTER))
        row.addView(back, LinearLayout.LayoutParams(ui.dp(44), ui.dp(44)))
        val col = ui.vbox().apply { setPadding(ui.dp(8), 0, 0, 0) }
        col.addView(ui.text(title, 20f, p.text, true))
        col.addView(ui.caption(sub), ui.lp(top = 2))
        row.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        return row
    }

    private fun label(s: String) = ui.overline(s).apply { setPadding(ui.dp(4), ui.dp(16), 0, ui.dp(8)) }

    private fun plainCard(padH: Int = 16, padV: Int = 16) = ui.vbox(padH, padV).apply {
        background = ui.rounded(p.card, 18, 1, p.line)
    }

    private fun note(s: String, fg: Int = p.warn, bg: Int = p.warnSoft) =
        ui.text(s, 13f, fg).apply {
            setPadding(ui.dp(14), ui.dp(12), ui.dp(14), ui.dp(12))
            background = ui.rounded(bg, 14)
        }

    private fun field(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint
        inputType = type
        setSingleLine()
        textSize = 18f
        letterSpacing = 0.04f
        setTextColor(p.text)
        setHintTextColor(p.muted)
        background = ui.rounded(p.card, 12, 1, p.line)
        setPadding(ui.dp(14), ui.dp(12), ui.dp(14), ui.dp(12))
    }

    private fun gap(w: Int = 10) = ui.space(1).also { it.layoutParams = LinearLayout.LayoutParams(ui.dp(w), 1) }

    /** Settings-style row: title, subtitle, something on the right. */
    private fun row(title: String, sub: String, right: View?, first: Boolean = false, onClick: (() -> Unit)? = null): LinearLayout {
        val r = ui.hbox().apply {
            setPadding(ui.dp(16), ui.dp(14), ui.dp(16), ui.dp(14))
            if (onClick != null) {
                isClickable = true
                background = ui.ripple(ui.rounded(p.card, 0), 0x16000000)
                setOnClickListener { onClick() }
            }
        }
        val col = ui.vbox()
        col.addView(ui.text(title, 15f, p.text, true))
        if (sub.isNotEmpty()) col.addView(ui.caption(sub), ui.lp(top = 2))
        r.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        if (right != null) r.addView(right)
        val wrap = ui.vbox()
        if (!first) wrap.addView(ui.divider())
        wrap.addView(r)
        return wrap
    }

    private fun chevron() = IconView(this, "chevron", p.muted).apply {
        layoutParams = LinearLayout.LayoutParams(ui.dp(18), ui.dp(18))
    }

    private fun prefSwitch(key: String, def: Boolean, onChange: (Boolean) -> Unit) = Switch(this).apply {
        isChecked = prefs.getBoolean(key, def)
        setOnCheckedChangeListener { _, on ->
            if (settingsRendering) return@setOnCheckedChangeListener
            prefs.edit().putBoolean(key, on).apply()
            onChange(on)
            render()
        }
    }

    // ================================================================== mouse & keyboard
    private fun buildMouse(): View {
        val pg = page()
        pg.addView(header("Mouse & keyboard", "Your PC's mouse on this phone · same Wi-Fi",
            "mouse", p.accent, p.accentSoft))

        // status card: connected / connecting / waiting / last PC
        heroCard = ui.vbox(18, 18).apply { background = ui.rounded(p.accent, 22) }
        heroState = ui.text("", 12f, 0xFFDCE7FF.toInt(), true).apply { letterSpacing = 0.06f }
        heroCard.addView(heroState)
        heroTitle = ui.text("", 20f, Color.WHITE, true)
        heroCard.addView(heroTitle, ui.lp(top = 8))
        heroText = ui.text("", 14f, 0xFFDCE7FF.toInt())
        heroCard.addView(heroText, ui.lp(top = 4))
        heroActions = ui.hbox()
        heroCard.addView(heroActions, ui.lp(top = 14))
        pg.addView(heroCard)

        // ---- connected: what you can do now
        connectedBox = ui.vbox()
        val grid1 = ui.hbox()
        grid1.addView(Tile(this, ui, "upload", "Send files", "to the PC's Downloads", p.accent) { pickFiles() },
            LinearLayout.LayoutParams(0, ui.dp(112), 1f))
        grid1.addView(gap(12))
        grid1.addView(Tile(this, ui, "clip", "Send clipboard", "Copied text", p.accent) { sendClipboard() },
            LinearLayout.LayoutParams(0, ui.dp(112), 1f))
        connectedBox.addView(grid1, ui.lp(top = 14))
        val grid2 = ui.hbox()
        soundTile = Tile(this, ui, "sound", "PC sound", "", p.accent) {
            val on = !prefs.getBoolean("audio", false)
            prefs.edit().putBoolean("audio", on).apply()
            LinkService.instance?.setAudio(on)
            render()
        }
        grid2.addView(soundTile, LinearLayout.LayoutParams(0, ui.dp(112), 1f))
        grid2.addView(gap(12))
        notifTile = Tile(this, ui, "bell", "Notifications", "", p.accent) {
            val on = !prefs.getBoolean("relay", false)
            prefs.edit().putBoolean("relay", on).apply()
            if (on && !NotifyListener.hasAccess(this)) NotifyListener.openAccessSettings(this)
            render()
        }
        grid2.addView(notifTile, LinearLayout.LayoutParams(0, ui.dp(112), 1f))
        connectedBox.addView(grid2, ui.lp(top = 12))
        val pos = ui.hbox().apply {
            setPadding(ui.dp(16), ui.dp(14), ui.dp(12), ui.dp(14))
            background = ui.rounded(p.card, 18, 1, p.line)
        }
        posMini = PositionMini(this, ui)
        pos.addView(posMini, LinearLayout.LayoutParams(ui.dp(60), ui.dp(40)))
        val pc = ui.vbox().apply { setPadding(ui.dp(12), 0, 0, 0) }
        posTitle = ui.text("", 15f, p.text, true)
        pc.addView(posTitle)
        pc.addView(ui.caption("Where the mouse crosses over"))
        pos.addView(pc, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        pos.addView(ui.text("Change", 14f, p.accent, true).apply {
            setPadding(ui.dp(10), ui.dp(12), ui.dp(6), ui.dp(12))
            setOnClickListener { pickPosition() }
        })
        connectedBox.addView(pos, ui.lp(top = 12))
        connectedBox.addView(note("Want to see the PC's screen instead? That's the Remote screen tab.",
            p.accentText, p.accentSoft).apply { setOnClickListener { showTab("remote") } }, ui.lp(top = 12))
        pg.addView(connectedBox)

        // ---- not connected: find a PC
        findBox = ui.vbox()
        val fh = ui.hbox()
        fh.addView(label("PCs on this Wi-Fi"), ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        searchLink = ui.text("Search again", 14f, p.accent, true).apply {
            setPadding(ui.dp(8), ui.dp(16), ui.dp(4), ui.dp(8))
            setOnClickListener { search() }
        }
        fh.addView(searchLink)
        findBox.addView(fh)
        pcList = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        findBox.addView(pcList)
        findBox.addView(label("Can't see your PC?"))
        val help = plainCard()
        for ((n, t) in listOf(
            "1" to "Open edgeflow on the PC → Mouse & keyboard.",
            "2" to "Put this phone on the same Wi-Fi as the PC.",
            "3" to "Still nothing? Scan the QR code on the PC screen.")) {
            val r = ui.hbox().apply { gravity = Gravity.TOP; setPadding(0, if (n == "1") 0 else ui.dp(10), 0, 0) }
            r.addView(ui.text(n, 13f, p.accentText, true).apply {
                gravity = Gravity.CENTER; background = ui.rounded(p.accentSoft, 12)
            }, LinearLayout.LayoutParams(ui.dp(24), ui.dp(24)))
            r.addView(ui.text(t, 14f, p.text).apply { setPadding(ui.dp(12), ui.dp(2), 0, 0) },
                ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            help.addView(r)
        }
        val br = ui.hbox()
        br.addView(ui.button("Scan QR code", "soft") { scan() }, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        br.addView(gap())
        br.addView(ui.button("Type address", "ghost") {
            manualBox.visibility = if (manualBox.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        help.addView(br, ui.lp(top = 14))
        manualBox = ui.vbox().apply { visibility = View.GONE }
        manualBox.addView(ui.overline("PC address"), ui.lp(top = 14))
        hostField = field("192.168.1.20", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI)
        hostField.setText(prefs.getString("host", ""))
        manualBox.addView(hostField, ui.lp(top = 6))
        manualBox.addView(ui.overline("Pairing code"), ui.lp(top = 12))
        codeField = field("123-456", InputType.TYPE_CLASS_NUMBER)
        manualBox.addView(codeField, ui.lp(top = 6))
        manualBox.addView(ui.button("Connect") {
            connect(hostField.text.toString().trim(), codeField.text.toString().trim())
        }, ui.lp(top = 14))
        help.addView(manualBox)
        findBox.addView(help)
        findBox.addView(note("Want to see the PC's screen instead? That's the Remote screen tab.").apply {
            setOnClickListener { showTab("remote") } }, ui.lp(top = 14))
        pg.addView(findBox)
        return pg
    }

    private fun renderMouse() {
        val link = LinkService.instance
        val st = link?.state ?: LinkService.State.OFF
        val host = prefs.getString("host", "") ?: ""
        val code = prefs.getString("code", "") ?: ""
        val side = prefs.getString("edge", "right") ?: "right"
        heroActions.removeAllViews()
        fun act(label: String, kind: String, weight: Boolean, run: () -> Unit) {
            if (heroActions.childCount > 0) heroActions.addView(gap())
            heroActions.addView(ui.button(label, kind, run),
                if (weight) ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f)
                else LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        }
        heroCard.visibility = View.VISIBLE
        when (st) {
            LinkService.State.CONNECTED -> {
                heroCard.background = ui.rounded(p.accent, 22)
                heroState.text = "●  CONNECTED"
                heroTitle.text = link?.pcName?.ifEmpty { host } ?: host
                heroText.text = if (link?.pointerHere == true) "The PC's mouse is on this phone now."
                    else "Push the PC's mouse off the $side edge of its screen to use this phone."
                act("Bring mouse back", "onAccent", true) {
                    startService(Intent(this, LinkService::class.java).setAction(LinkService.ACTION_RELEASE)) }
                act("Disconnect", "ghostOnAccent", false) { LinkService.stop(this) }
            }
            LinkService.State.CONNECTING, LinkService.State.RETRYING -> {
                heroCard.background = ui.rounded(p.accent, 22)
                heroState.text = if (st == LinkService.State.CONNECTING) "●  CONNECTING" else "●  WAITING FOR THE PC"
                heroTitle.text = host
                heroText.text = if (st == LinkService.State.CONNECTING) "Reaching the PC…"
                    else "edgeflow reconnects by itself when the PC is back."
                act("Stop", "ghostOnAccent", false) { LinkService.stop(this) }
            }
            LinkService.State.OFF -> {
                if (host.isNotEmpty() && code.isNotEmpty()) {
                    heroCard.background = ui.rounded(p.text, 22)
                    heroState.text = "LAST PC"
                    heroTitle.text = host
                    heroText.text = "Not connected."
                    act("Connect again", "onAccent", true) { connect(host, code) }
                } else heroCard.visibility = View.GONE
            }
        }
        // the white-outline button on the coloured card
        for (i in 0 until heroActions.childCount) {
            val v = heroActions.getChildAt(i)
            if (v is TextView && (v.text == "Disconnect" || v.text == "Stop")) {
                v.setTextColor(Color.WHITE)
                v.background = ui.ripple(ui.rounded(0x00000000, 14, 1, 0x99FFFFFF.toInt()), 0x33FFFFFF)
            }
        }
        val connected = st == LinkService.State.CONNECTED
        connectedBox.visibility = if (connected) View.VISIBLE else View.GONE
        findBox.visibility = if (connected) View.GONE else View.VISIBLE
        val audio = prefs.getBoolean("audio", false)
        soundTile.set(if (audio) "sound" else "soundOff", if (audio) "PC sound: On" else "PC sound: Off",
            if (audio) "Plays on this phone" else "Tap to play it here")
        val relay = prefs.getBoolean("relay", false)
        notifTile.set("bell", if (relay) "Notifications: On" else "Notifications: Off",
            if (relay) "Shown on the PC" else "Show them on the PC")
        posTitle.text = "Phone is ${sideWords(side)}"
        posMini.side = side
        renderPcs()
    }

    private fun sideWords(side: String) = when (side) {
        "left" -> "left of the PC"; "top" -> "above the PC"; "bottom" -> "below the PC"; else -> "right of the PC"
    }

    private fun renderPcs() {
        if (!::pcList.isInitialized) return
        pcList.removeAllViews()
        searchLink.text = if (searching) "Searching…" else "Search again"
        if (found.isEmpty()) {
            pcList.addView(ui.text(if (searching) "Looking for PCs…" else
                "No PCs found yet. Is edgeflow open on your PC, on the same Wi-Fi?", 14f, p.muted).apply {
                setPadding(ui.dp(16), ui.dp(16), ui.dp(16), ui.dp(16)) })
            return
        }
        for ((i, pc) in found.withIndex()) {
            if (i > 0) pcList.addView(ui.divider())
            val r = ui.hbox().apply {
                setPadding(ui.dp(16), ui.dp(14), ui.dp(16), ui.dp(14))
                isClickable = true
                background = ui.ripple(ui.rounded(p.card, 18), 0x16000000)
                setOnClickListener { askCode(pc) }
            }
            val ib = FrameLayout(this).apply { background = ui.rounded(p.accentSoft, 12) }
            ib.addView(IconView(this, "monitor", p.accent), FrameLayout.LayoutParams(ui.dp(22), ui.dp(22), Gravity.CENTER))
            r.addView(ib, LinearLayout.LayoutParams(ui.dp(44), ui.dp(44)))
            val col = ui.vbox().apply { setPadding(ui.dp(12), 0, ui.dp(8), 0) }
            col.addView(ui.text(pc.name, 16f, p.text, true))
            col.addView(ui.caption("${pc.platform} · ${pc.address}"))
            r.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            r.addView(ui.text("Connect", 14f, Color.WHITE, true).apply {
                setPadding(ui.dp(14), ui.dp(9), ui.dp(14), ui.dp(9))
                background = ui.rounded(p.accent, 10)
            })
            pcList.addView(r)
        }
    }

    private fun pickPosition() {
        val side = prefs.getString("edge", "right") ?: "right"
        lateinit var dlg: AlertDialog
        val picker = EdgePicker(this, ui, side) { s ->
            prefs.edit().putString("edge", s).apply()
            LinkService.instance?.setEdge(s)
            render()
            dlg.dismiss()
        }
        val box = ui.vbox(16, 8)
        box.addView(ui.caption("Tap the side of the PC screen this phone sits on. The mouse crosses over at that edge."))
        box.addView(picker, ui.lp(h = ui.dp(170), top = 8))
        dlg = AlertDialog.Builder(this).setTitle("Where is this phone?").setView(box)
            .setNegativeButton("Close", null).create()
        dlg.show()
    }

    // ================================================================== remote screen
    private fun buildRemote(): View {
        val pg = page()
        pg.addView(header("Remote screen", "See and control a device from anywhere",
            "remote", p.remote, p.remoteSoft))
        val seg = ui.hbox().apply {
            setPadding(ui.dp(4), ui.dp(4), ui.dp(4), ui.dp(4))
            background = ui.rounded(p.off, 12)
        }
        segControl = segButton("Control a device") { remotePane = "control"; renderRemote() }
        segShare = segButton("Let others in") { remotePane = "share"; renderRemote() }
        seg.addView(segControl, LinearLayout.LayoutParams(0, ui.dp(42), 1f))
        seg.addView(gap(4))
        seg.addView(segShare, LinearLayout.LayoutParams(0, ui.dp(42), 1f))
        pg.addView(seg)

        // ---- control another device
        controlPane = ui.vbox()
        val form = plainCard(18, 18)
        form.addView(ui.text("Device ID", 13f, p.text, true))
        idField = field("123 456 789", InputType.TYPE_CLASS_NUMBER)
        form.addView(idField, ui.lp(top = 6))
        form.addView(ui.text("Pairing code", 13f, p.text, true), ui.lp(top = 14))
        rcodeField = field("123-456", InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD)
        form.addView(rcodeField, ui.lp(top = 6))
        form.addView(ui.button("Connect", "remote") { remoteConnect(idField.text.toString(), rcodeField.text.toString()) },
            ui.lp(top = 16))
        controlPane.addView(form, ui.lp(top = 14))
        recentBox = ui.vbox()
        controlPane.addView(recentBox)
        wifiScreenRow = row("Your PC on this Wi-Fi", "Open the screen of the PC you're connected to in Mouse & keyboard",
            chevron(), first = true) { openScreen() }.apply { background = ui.rounded(p.card, 18, 1, p.line) }
        controlPane.addView(wifiScreenRow, ui.lp(top = 14))
        controlPane.addView(note("Where do I get the ID? On the other device: edgeflow → Remote screen → " +
            "Let others in (on a PC: Remote screen → Let others control this PC). Any browser works on this side too: $VIEWER_URL",
            p.text, p.card), ui.lp(top = 14))
        pg.addView(controlPane)

        // ---- let others see and control this phone
        sharePane = ui.vbox()
        val sc = plainCard(18, 18)
        val sh = ui.hbox()
        val shc = ui.vbox()
        shc.addView(ui.text("Allow remote access", 16f, p.text, true))
        shc.addView(ui.caption("Anyone with the ID and code can see and control this phone"), ui.lp(top = 2))
        sh.addView(shc, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        hostSwitch = Switch(this).apply {
            setOnCheckedChangeListener { _, on -> if (!hostRendering) setHosting(on) }
        }
        sh.addView(hostSwitch)
        sc.addView(sh)
        val ids = ui.hbox()
        fun idBox(title: String): Pair<LinearLayout, TextView> {
            val b = ui.vbox(12, 12).apply { background = ui.rounded(p.remoteSoft, 14) }
            b.addView(ui.overline(title))
            val v = ui.text("", 22f, p.remoteText, true).apply { setTextIsSelectable(true) }
            b.addView(v, ui.lp(top = 4))
            return b to v
        }
        val (b1, v1) = idBox("ID"); hostIdView = v1
        val (b2, v2) = idBox("Code"); hostCodeView = v2
        ids.addView(b1, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.2f))
        ids.addView(gap())
        ids.addView(b2, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        sc.addView(ids, ui.lp(top = 14))
        hostStatus = ui.text("", 14f, p.muted, true)
        sc.addView(hostStatus, ui.lp(top = 12))
        val hrow = ui.hbox()
        hrow.addView(ui.button("Share link", "remoteSoft") { shareHostLink() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        hrow.addView(gap())
        hrow.addView(ui.button("New code", "ghost") {
            HostScreenService.hostCode(this, fresh = true)
            renderShare()
        }, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        sc.addView(hrow, ui.lp(top = 12))
        sharePane.addView(sc, ui.lp(top = 14))
        sharePane.addView(label("Connected now"))
        viewersBox = plainCard()
        sharePane.addView(viewersBox)
        sharePane.addView(note("Android asks each time you turn this on: tap Start now to allow screen sharing."),
            ui.lp(top = 14))
        pg.addView(sharePane)
        return pg
    }

    private fun segButton(label: String, onClick: () -> Unit) = ui.text(label, 14f, p.muted, true).apply {
        gravity = Gravity.CENTER
        isClickable = true
        setOnClickListener { onClick() }
    }

    private fun renderRemote() {
        if (!::segControl.isInitialized) return
        for ((v, on) in listOf(segControl to (remotePane == "control"), segShare to (remotePane == "share"))) {
            v.setTextColor(if (on) p.text else p.muted)
            v.background = if (on) ui.rounded(p.card, 10) else null
            v.elevation = if (on) ui.dpf(1f) else 0f
        }
        controlPane.visibility = if (remotePane == "control") View.VISIBLE else View.GONE
        sharePane.visibility = if (remotePane == "share") View.VISIBLE else View.GONE

        recentBox.removeAllViews()
        val recent = recentDevices()
        if (recent.isNotEmpty()) {
            recentBox.addView(label("Recent"))
            val card = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
            for ((i, id) in recent.withIndex()) {
                val r = row(HostScreenService.pretty(id), "Tap to fill in the ID", ui.text("Use", 14f, p.remote, true),
                    first = i == 0) {
                    idField.setText(HostScreenService.pretty(id))
                    rcodeField.requestFocus()
                }
                card.addView(r)
            }
            recentBox.addView(card)
        }
        val hasPc = !prefs.getString("host", "").isNullOrEmpty() && !prefs.getString("code", "").isNullOrEmpty()
        wifiScreenRow.visibility = if (hasPc) View.VISIBLE else View.GONE
        renderShare()
    }

    private fun recentDevices(): List<String> =
        (prefs.getString("recent_remote", "") ?: "").split(",").filter { it.length == 9 }

    private fun remoteConnect(rawId: String, code: String) {
        val id = rawId.filter { it.isDigit() }
        if (id.length != 9) { toast("The device ID has 9 digits"); return }
        if (code.filter { it.isLetterOrDigit() }.length < 6) { toast("Type the 6-digit pairing code"); return }
        val list = (listOf(id) + recentDevices().filter { it != id }).take(5)
        prefs.edit().putString("recent_remote", list.joinToString(",")).apply()
        InternetActivity.open(this, id, code.trim())
    }

    private fun setHosting(on: Boolean) {
        if (!on) {
            HostScreenService.stop(this)
            renderShare()
            return
        }
        if (!EdgeAccessibilityService.isRunning) {
            toast("Turn on edgeflow in Accessibility first - it does the taps and typing")
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            renderShare()
            return
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 14)
        }
        if (!Pricing.has(this, "remote_screen")) { toast(Pricing.lockedNote("remote_screen")); return }
        val mpm = getSystemService(android.media.projection.MediaProjectionManager::class.java)
        @Suppress("DEPRECATION")
        startActivityForResult(mpm.createScreenCaptureIntent(), 13)
        HostScreenService.state = "starting"
        HostScreenService.message = ""
        renderShare()
    }

    private fun renderShare() {
        if (!::hostSwitch.isInitialized) return
        val st = HostScreenService.state
        val running = HostScreenService.instance != null
        hostRendering = true
        hostSwitch.isChecked = running || st == "starting"
        hostRendering = false
        hostIdView.text = HostScreenService.pretty(HostScreenService.hostId(this))
        hostCodeView.text = HostScreenService.hostCode(this)
        val who = HostScreenService.viewers.values.toList()
        hostStatus.text = when {
            who.isNotEmpty() -> "●  ${who.joinToString(", ")} is using this phone"
            st == "online" -> "●  Online · waiting for someone to connect"
            st == "starting" -> "Starting…"
            st == "offline" -> "No internet - retrying"
            st == "error" -> HostScreenService.message.ifEmpty { "Something went wrong" }
            else -> "Off · turn the switch on to let someone in"
        }
        hostStatus.setTextColor(when {
            who.isNotEmpty() -> p.warn
            st == "online" -> p.good
            st == "error" -> p.danger
            else -> p.muted
        })
        viewersBox.removeAllViews()
        if (who.isEmpty()) {
            viewersBox.addView(ui.text("Nobody yet. When someone connects you'll see them here, with a Stop button.",
                14f, p.muted))
        } else {
            for (name in who) {
                val r = ui.hbox()
                r.addView(ui.text(name, 15f, p.text, true), ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
                r.addView(ui.button("Stop", "danger") { HostScreenService.stop(this) })
                viewersBox.addView(r)
            }
        }
    }

    private fun shareHostLink() {
        val id = HostScreenService.hostId(this)
        val link = "$VIEWER_URL#id=$id"
        startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).apply {
            type = "text/plain"
            putExtra(Intent.EXTRA_TEXT, "See and control my phone with edgeflow: $link\n" +
                "Device ID: ${HostScreenService.pretty(id)} (I'll tell you the code)")
        }, "Share the link"))
    }

    // ================================================================== settings
    private fun buildSettings(): View {
        val pg = page()
        pg.addView(header("Settings", "This phone and how it connects", "gear", p.text, p.off))
        pg.addView(label("Mouse & keyboard"))
        val mk = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        setPosition = ui.caption("")
        mk.addView(row("Phone position", "", chevron(), first = true) { pickPosition() }.also {
            ((it.getChildAt(0) as LinearLayout).getChildAt(0) as LinearLayout).addView(setPosition)
        })
        swAudio = prefSwitch("audio", false) { on -> LinkService.instance?.setAudio(on) }
        mk.addView(row("PC sound on this phone", "Start the PC with sound sharing on", swAudio))
        swRelay = prefSwitch("relay", false) { on ->
            if (on && !NotifyListener.hasAccess(this)) NotifyListener.openAccessSettings(this) }
        mk.addView(row("Phone notifications on the PC", "See messages and copy codes there (Ctrl+Alt+V)", swRelay))
        mk.addView(row("Mouse gestures", "Hold the right button and draw: left = back, up/down = scroll",
            prefSwitch("gestures", true) {}))
        mk.addView(row("Keyboard shortcuts", "10 shortcuts, e.g. Ctrl+Alt+Backspace", chevron()) {
            openSub(shortcutsPage()) })
        pg.addView(mk)
        pg.addView(label("Permissions"))
        permBox = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        pg.addView(permBox)
        pg.addView(label("Help"))
        val help = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        help.addView(row("Welcome tour", "What the two parts of edgeflow do", chevron(), first = true) {
            openSub(welcomePage()) })
        help.addView(row("Activity log", "What happened, for troubleshooting", chevron()) { openSub(activityPage()) })
        val version = runCatching { packageManager.getPackageInfo(packageName, 0).versionName }.getOrNull() ?: ""
        help.addView(row("About edgeflow", "Version $version · free, no login", null))
        pg.addView(help)
        pg.addView(label("Premium"))
        premiumHolder = FrameLayout(this)
        pg.addView(premiumHolder)
        renderPremium()
        // Paid plans: hidden until Pricing.ENABLED is switched on.
        val plans = Pricing.visiblePlans()
        if (plans.isNotEmpty()) {
            pg.addView(label("Plans"))
            val box = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
            plans.forEachIndexed { i, plan ->
                box.addView(row(plan.name, Pricing.priceLabel(plan), null, first = i == 0))
            }
            pg.addView(box)
        }
        return pg
    }

    private var premiumHolder: FrameLayout? = null
    private var premiumState: String? = null

    private fun renderPremium() {
        val holder = premiumHolder ?: return
        val on = !Pricing.PAID_FEATURES_LOCKED || Pricing.info(this) != null
        val state = "$on/${Pricing.trialDaysLeft(this)}"
        if (state == premiumState) return
        premiumState = state
        holder.removeAllViews()
        holder.addView(premiumBox())
    }

    /** License key and the premium features (file transfer, reply from PC, QR pairing, webcam). */
    private fun premiumBox(): View {
        val box = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        val names = Pricing.FEATURE_NAMES.values.joinToString(", ")
        val unlocked = !Pricing.PAID_FEATURES_LOCKED || Pricing.info(this) != null
        if (unlocked) {
            box.addView(row("Premium is active", names, null, first = true))
        } else {
            box.addView(row("Premium, one-time purchase", "$names. Have a license key? Paste it below.",
                null, first = true))
            val form = ui.hbox().apply { setPadding(ui.dp(16), 0, ui.dp(16), ui.dp(14)) }
            val input = EditText(this).apply {
                hint = "EF1-…"; isSingleLine = true; textSize = 14f
                setTextColor(p.text); setHintTextColor(p.muted)
            }
            form.addView(input, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
            form.addView(ui.button("Unlock", "primary") {
                if (Pricing.setLicense(this, input.text.toString())) {
                    LinkService.instance?.shareLicense()
                    toast("Premium unlocked"); renderPremium()
                } else toast("That license key isn't valid")
            })
            box.addView(form)
        }
        if (Pricing.TRIAL_DAYS > 0 && Pricing.PAID_FEATURES_LOCKED) {
            val days = Pricing.trialDaysLeft(this)
            val basic = Pricing.BASIC_NAMES.values.joinToString(" and ")
            box.addView(row(basic, if (days > 0) "Free for $days more day${if (days == 1) "" else "s"}"
                else "The free year has ended: a license key unlocks them", null))
        }
        box.addView(row("Phone as webcam", "Use this camera in Zoom, Meet or OBS on your PC", chevron()) {
            WebcamActivity.open(this) })
        return box
    }

    private data class Perm(val title: String, val why: String, val done: Boolean, val needed: Boolean,
                            val action: String, val run: () -> Unit)

    private fun perms(): List<Perm> {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        val list = mutableListOf(
            Perm("Accessibility", "Moves the pointer, taps and types for the PC's mouse and for remote screen. " +
                "Greyed out? App info → ⋮ → Allow restricted settings.",
                EdgeAccessibilityService.isRunning, true, "Turn on") {
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) })
        if (Build.VERSION.SDK_INT >= 33) list += Perm("Notifications", "Shows when you're connected and who is " +
            "controlling this phone.", checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED, true, "Allow") {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 3) }
        list += Perm("Battery", "Keeps the link alive when the screen is off.",
            pm.isIgnoringBatteryOptimizations(packageName), false, "Allow") {
            runCatching { startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                Uri.parse("package:$packageName"))) } }
        list += Perm("Notification access", "Only if you want this phone's notifications on the PC.",
            NotifyListener.hasAccess(this), false, "Allow") { NotifyListener.openAccessSettings(this) }
        return list
    }

    private fun renderSettings() {
        if (!::permBox.isInitialized) return
        setPosition.text = "Phone is " + sideWords(prefs.getString("edge", "right") ?: "right")
        settingsRendering = true
        swAudio.isChecked = prefs.getBoolean("audio", false)
        swRelay.isChecked = prefs.getBoolean("relay", false)
        settingsRendering = false
        renderPremium()
        permBox.removeAllViews()
        for ((i, pm) in perms().withIndex()) {
            val right = if (pm.done) ui.text("✓ On", 13f, p.good, true)
                else ui.text(pm.action, 13f, if (pm.needed) p.warn else p.accent, true)
            permBox.addView(row(pm.title, pm.why, right, first = i == 0) { if (!pm.done) pm.run() })
        }
    }

    // ================================================================== sub-pages
    private fun welcomePage(): View {
        val pg = ui.vbox().apply { setPadding(ui.dp(20), ui.dp(32), ui.dp(20), ui.dp(24)) }
        val logo = FrameLayout(this).apply { background = ui.rounded(p.text, 16) }
        logo.addView(IconView(this, "pointer", p.card), FrameLayout.LayoutParams(ui.dp(26), ui.dp(26), Gravity.CENTER))
        pg.addView(logo, LinearLayout.LayoutParams(ui.dp(52), ui.dp(52)))
        pg.addView(ui.text("edgeflow does two things", 28f, p.text, true), ui.lp(top = 18))
        pg.addView(ui.text("Pick one to start. You can switch any time from the tabs at the bottom.", 15f, p.muted),
            ui.lp(top = 8))
        pg.addView(choice("mouse", "Mouse & keyboard", "Use your PC's mouse and keyboard on this phone. Push the " +
            "pointer off the edge of the PC screen and it appears here.", listOf("Same Wi-Fi", "Clipboard & files", "PC sound"),
            p.accent, p.accentSoft, p.accentText), ui.lp(top = 20))
        pg.addView(choice("remote", "Remote screen", "See another device's screen and control it, like AnyDesk. " +
            "Or let someone else see and control this phone.", listOf("From anywhere", "ID + code", "Both ways"),
            p.remote, p.remoteSoft, p.remoteText), ui.lp(top = 14))
        pg.addView(ui.caption("Next, edgeflow asks for the permissions it needs, one at a time, with a reason for each.")
            .apply { gravity = Gravity.CENTER }, ui.lp(top = 20))
        return pg
    }

    private fun choice(key: String, title: String, text: String, tags: List<String>,
                       color: Int, tint: Int, tagText: Int): View {
        val c = ui.vbox(18, 18).apply {
            background = ui.ripple(ui.rounded(p.card, 22, 2, color), 0x16000000)
            isClickable = true
            setOnClickListener {
                prefs.edit().putBoolean("welcomed", true).putString("tab", key).apply()
                showTab(key)
                if (perms().any { it.needed && !it.done }) openSub(setupPage()) else closeSub()
            }
        }
        val h = ui.hbox()
        val ib = FrameLayout(this).apply { background = ui.rounded(tint, 12) }
        ib.addView(IconView(this, key, color), FrameLayout.LayoutParams(ui.dp(24), ui.dp(24), Gravity.CENTER))
        h.addView(ib, LinearLayout.LayoutParams(ui.dp(44), ui.dp(44)))
        h.addView(ui.text(title, 18f, p.text, true).apply { setPadding(ui.dp(12), 0, 0, 0) })
        c.addView(h)
        c.addView(ui.text(text, 15f, p.text), ui.lp(top = 12))
        val tr = ui.hbox()
        for (t in tags) {
            tr.addView(ui.pill(t, tagText, tint))
            tr.addView(gap(6))
        }
        c.addView(tr, ui.lp(top = 12))
        return c
    }

    private fun setupPage(): View {
        val pg = ui.vbox().apply { setPadding(ui.dp(16), 0, ui.dp(16), ui.dp(24)) }
        pg.addView(backHeader("Set up this phone", "One tap each · you can change these later in Settings") {
            closeSub() })
        val list = ui.vbox()
        pg.addView(list)
        fun fill() {
            list.removeAllViews()
            for ((i, pm) in perms().withIndex()) {
                val c = ui.hbox().apply {
                    gravity = Gravity.TOP
                    setPadding(ui.dp(16), ui.dp(16), ui.dp(16), ui.dp(16))
                    background = ui.rounded(p.card, 18, 1, p.line)
                }
                c.addView(ui.text(if (pm.done) "✓" else "${i + 1}", 14f, if (pm.done) p.good else p.text, true).apply {
                    gravity = Gravity.CENTER
                    background = ui.rounded(if (pm.done) p.goodSoft else p.off, 14)
                }, LinearLayout.LayoutParams(ui.dp(28), ui.dp(28)))
                val col = ui.vbox().apply { setPadding(ui.dp(12), 0, ui.dp(8), 0) }
                val tr = ui.hbox()
                tr.addView(ui.text(pm.title, 16f, p.text, true))
                tr.addView(gap(8))
                tr.addView(if (pm.needed) ui.pill("Needed", p.accentText, p.accentSoft) else ui.pill("Optional", p.muted, p.off))
                col.addView(tr)
                col.addView(ui.caption(pm.why), ui.lp(top = 4))
                c.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
                if (!pm.done) c.addView(ui.button(pm.action, "dark", pm.run).apply {
                    minHeight = ui.dp(40); textSize = 14f; setPadding(ui.dp(14), ui.dp(8), ui.dp(14), ui.dp(8)) })
                list.addView(c, ui.lp(top = 12))
            }
        }
        fill()
        pg.tag = Runnable { fill() }     // refreshed by render() when we come back from Settings
        pg.addView(ui.button("Continue", "dark") { closeSub() }, ui.lp(top = 20))
        return pg
    }

    private fun shortcutsPage(): View {
        val pg = ui.vbox().apply { setPadding(ui.dp(16), 0, ui.dp(16), ui.dp(24)) }
        pg.addView(backHeader("Keyboard shortcuts", "While the PC's mouse is on this phone") { closeSub() })
        val card = ui.vbox().apply { background = ui.rounded(p.card, 18, 1, p.line) }
        for ((i, pair) in listOf(
            "Ctrl+Alt+Backspace" to "Bring the mouse back to the PC",
            "Ctrl+Alt+1…9" to "Jump to device 1–9",
            "Ctrl+Alt+S" to "Screenshot of this phone, saved on the PC",
            "Ctrl+Alt+V" to "Copy the code from a notification",
            "Ctrl+Alt+D" to "Floating drop zone on the PC",
            "Alt+↑ / ↓" to "Volume",
            "Alt+Shift+↑ / ↓" to "Brightness",
            "Alt+Tab" to "Recent apps",
            "Esc · Win" to "Back · Home",
            "Ctrl+A / C / X / V" to "Select all, copy, cut, paste").withIndex()) {
            if (i > 0) card.addView(ui.divider())
            val r = ui.hbox().apply { setPadding(ui.dp(14), ui.dp(11), ui.dp(14), ui.dp(11)) }
            val kcol = FrameLayout(this)
            kcol.addView(ui.text(pair.first, 12f, p.text, true).apply {
                setPadding(ui.dp(7), ui.dp(4), ui.dp(7), ui.dp(4))
                background = ui.rounded(p.off, 6)
            }, FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
            r.addView(kcol, LinearLayout.LayoutParams(ui.dp(140), ViewGroup.LayoutParams.WRAP_CONTENT))
            r.addView(ui.text(pair.second, 14f, p.text), ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            card.addView(r)
        }
        pg.addView(card)
        pg.addView(ui.caption("Everything else you type on the PC keyboard goes into the field that's open on the " +
            "phone. Turn single shortcuts off on the PC: Settings → Keyboard shortcuts.").apply {
            setPadding(ui.dp(4), 0, ui.dp(4), 0) }, ui.lp(top = 14))
        return pg
    }

    private fun activityPage(): View {
        val pg = ui.vbox().apply { setPadding(ui.dp(16), 0, ui.dp(16), ui.dp(24)) }
        pg.addView(backHeader("Activity log", "Newest at the bottom") { closeSub() })
        val txt = synchronized(LinkService.logLines) { LinkService.logLines.takeLast(80).joinToString("\n") }
        pg.addView(plainCard().apply {
            addView(ui.text(txt.ifEmpty { "Nothing yet." }, 12f, p.muted).apply { setTextIsSelectable(true) })
        })
        return pg
    }

    // ================================================================== state
    private fun render() {
        if (!::heroCard.isInitialized) return
        renderMouse()
        renderRemote()
        renderSettings()
        (((subPage as? ScrollView)?.getChildAt(0))?.tag as? Runnable)?.run()
    }

    // ================================================================== actions
    private fun search() {
        if (searching) return
        searching = true
        renderPcs()
        Thread({
            val res = runCatching { Discovery.find(this) }.getOrDefault(emptyList())
            runOnUiThread {
                searching = false
                found = res
                renderPcs()
            }
        }, "edgeflow-find").start()
    }

    private fun askCode(pc: FoundPc) {
        val input = field("123-456", InputType.TYPE_CLASS_NUMBER)
        if (pc.address == prefs.getString("host", "")) input.setText(prefs.getString("code", ""))
        val box = ui.vbox(20, 8).apply { addView(input) }
        AlertDialog.Builder(this)
            .setTitle("Pairing code for ${pc.name}")
            .setMessage("On the PC: edgeflow → Mouse & keyboard. The code is under the address.")
            .setView(box)
            .setPositiveButton("Connect") { _, _ -> connect(pc.address, input.text.toString().trim()) }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun connect(host: String, code: String) {
        if (host.isEmpty() || code.filter { it.isLetterOrDigit() }.length < 6) {
            toast("Enter the PC address and the 6-digit code")
            return
        }
        if (!EdgeAccessibilityService.isRunning) {
            toast("Turn on Accessibility first: Settings tab → Permissions")
        }
        prefs.edit().putString("host", host).putString("code", code).apply()
        hostField.setText(host)
        LinkService.connect(this, host, code)
        manualBox.visibility = View.GONE
        showTab("mouse")
    }

    private fun openScreen() {
        if (prefs.getString("host", "").isNullOrEmpty() || prefs.getString("code", "").isNullOrEmpty()) {
            toast("Connect to your PC in Mouse & keyboard first.")
            return
        }
        RemoteScreenActivity.open(this)
    }

    private fun scan() {
        if (!Pricing.has(this, "qr_pair")) { toast(Pricing.lockedNote("qr_pair")); return }
        startActivityForResult(Intent(this, ScanActivity::class.java), 11)
    }

    private fun pickFiles() {
        if (!Pricing.has(this, "files")) { toast(Pricing.lockedNote("files")); return }
        if (LinkService.instance?.state != LinkService.State.CONNECTED) {
            toast("Connect to your PC first"); return
        }
        startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = "*/*"
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }, 12)
    }

    private fun sendClipboard() {
        val cm = getSystemService(CLIPBOARD_SERVICE) as ClipboardManager
        val text = cm.primaryClip?.takeIf { it.itemCount > 0 }?.getItemAt(0)?.coerceToText(this)?.toString()
        when {
            text.isNullOrEmpty() -> toast("The clipboard is empty")
            LinkService.instance?.sendText(text) == true -> toast("Clipboard sent - paste with Ctrl+V on the PC")
            else -> toast("Connect to your PC first")
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 13) {
            if (resultCode == RESULT_OK && data != null) {
                HostScreenService.start(this, resultCode, data)
            } else {
                HostScreenService.state = "off"
                toast("Screen sharing wasn't allowed")
            }
            renderShare()
            return
        }
        if (resultCode != RESULT_OK || data == null) return
        when (requestCode) {
            11 -> data.data?.let { handlePairUri(it) }
            12 -> {
                val uris = mutableListOf<Uri>()
                data.clipData?.let { c -> for (i in 0 until c.itemCount) uris += c.getItemAt(i).uri }
                if (uris.isEmpty()) data.data?.let { uris += it }
                if (uris.isNotEmpty() && LinkService.instance?.sendUris(uris) == true) {
                    toast("Sending ${uris.size} file(s)…")
                }
            }
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        render()
    }

    private fun handleDeepLink(i: Intent?) {
        val uri = i?.data ?: return
        if (uri.scheme == "edgeflow") handlePairUri(uri)
    }

    private fun handlePairUri(uri: Uri) {
        if (!Pricing.has(this, "qr_pair")) {
            toast("QR pairing is a premium feature: type the PC's address and code instead"); return
        }
        val host = uri.getQueryParameter("h") ?: return
        val code = uri.getQueryParameter("c") ?: return
        toast("Pairing with ${uri.getQueryParameter("n") ?: host}")
        if (!prefs.getBoolean("welcomed", false)) {
            prefs.edit().putBoolean("welcomed", true).apply()
            closeSubIfAny()
        }
        connect(host, code)
    }

    private fun toast(s: String) {
        LinkService.instance?.note(s) ?: synchronized(LinkService.logLines) {
            LinkService.logLines.add(s)
        }
        android.widget.Toast.makeText(this, s, android.widget.Toast.LENGTH_SHORT).show()
        render()
    }

    // ================================================================== views
    /** A big square button: icon at the top, title and a short line under it. */
    private class Tile(ctx: Context, val ui: Ui, icon: String, title: String, sub: String, color: Int,
                       onClick: () -> Unit) : LinearLayout(ctx) {
        private val iv = IconView(ctx, icon, color)
        private val t = ui.text(title, 15f, ui.p.text, true)
        private val s = ui.text(sub, 12f, ui.p.muted)

        init {
            orientation = VERTICAL
            setPadding(ui.dp(14), ui.dp(14), ui.dp(14), ui.dp(14))
            background = ui.ripple(ui.rounded(ui.p.card, 18, 1, ui.p.line), 0x16000000)
            isClickable = true
            isFocusable = true
            setOnClickListener { onClick() }
            addView(iv, LayoutParams(ui.dp(26), ui.dp(26)))
            addView(View(ctx), LayoutParams(1, 0, 1f))
            addView(t)
            addView(s, ui.lp(top = 2))
            contentDescription = title
        }

        fun set(icon: String, title: String, sub: String) {
            iv.set(kind = icon)
            t.text = title
            s.text = sub
            contentDescription = title
        }
    }

    /** Small drawing of the PC with the phone on the chosen side. */
    private class PositionMini(ctx: Context, val ui: Ui) : View(ctx) {
        var side = "right"
            set(v) { field = v; invalidate() }
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)

        override fun onDraw(c: Canvas) {
            val w = width.toFloat(); val h = height.toFloat()
            val pc = RectF(w * 0.2f, h * 0.2f, w * 0.8f, h * 0.8f)
            paint.style = Paint.Style.STROKE; paint.strokeWidth = ui.dpf(2f); paint.color = ui.p.muted
            c.drawRoundRect(pc, ui.dpf(4f), ui.dpf(4f), paint)
            paint.style = Paint.Style.FILL; paint.color = ui.p.accent
            val r = when (side) {
                "left" -> RectF(0f, h * 0.25f, w * 0.14f, h * 0.75f)
                "top" -> RectF(w * 0.35f, 0f, w * 0.65f, h * 0.14f)
                "bottom" -> RectF(w * 0.35f, h * 0.86f, w * 0.65f, h)
                else -> RectF(w * 0.86f, h * 0.25f, w, h * 0.75f)
            }
            c.drawRoundRect(r, ui.dpf(3f), ui.dpf(3f), paint)
        }
    }

    /** PC screen in the middle, four sides around it; tap a side to choose. */
    private class EdgePicker(ctx: Context, val ui: Ui, var side: String,
                             val onPick: (String) -> Unit) : View(ctx) {
        private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
        private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE; strokeWidth = ui.dpf(1.5f)
        }
        private val label = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            textAlign = Paint.Align.CENTER; textSize = ui.dpf(13f)
        }

        private fun slots(): Map<String, RectF> {
            val cx = width / 2f; val cy = height / 2f
            val mw = ui.dpf(130f); val mh = ui.dpf(82f)
            val pw = ui.dpf(30f); val ph = ui.dpf(48f); val gap = ui.dpf(14f)
            return mapOf(
                "left" to RectF(cx - mw / 2 - gap - pw, cy - ph / 2, cx - mw / 2 - gap, cy + ph / 2),
                "right" to RectF(cx + mw / 2 + gap, cy - ph / 2, cx + mw / 2 + gap + pw, cy + ph / 2),
                "top" to RectF(cx - ph / 2, cy - mh / 2 - gap - pw, cx + ph / 2, cy - mh / 2 - gap),
                "bottom" to RectF(cx - ph / 2, cy + mh / 2 + gap, cx + ph / 2, cy + mh / 2 + gap + pw))
        }

        override fun onDraw(c: Canvas) {
            val p = ui.p
            val cx = width / 2f; val cy = height / 2f
            val mw = ui.dpf(130f); val mh = ui.dpf(82f)
            fill.color = p.off
            val screen = RectF(cx - mw / 2, cy - mh / 2, cx + mw / 2, cy + mh / 2)
            c.drawRoundRect(screen, ui.dpf(10f), ui.dpf(10f), fill)
            stroke.color = p.line
            c.drawRoundRect(screen, ui.dpf(10f), ui.dpf(10f), stroke)
            label.color = p.muted
            c.drawText("PC screen", cx, cy + ui.dpf(5f), label)
            for ((s, r) in slots()) {
                val on = s == side
                fill.color = if (on) p.accent else p.card
                c.drawRoundRect(r, ui.dpf(8f), ui.dpf(8f), fill)
                stroke.color = if (on) p.accent else p.line
                c.drawRoundRect(r, ui.dpf(8f), ui.dpf(8f), stroke)
            }
        }

        override fun onTouchEvent(e: MotionEvent): Boolean {
            if (e.action == MotionEvent.ACTION_UP) {
                val dx = e.x - width / 2f; val dy = (e.y - height / 2f) * 1.6f
                val s = if (abs(dx) > abs(dy)) (if (dx > 0) "right" else "left")
                        else (if (dy > 0) "bottom" else "top")
                side = s; invalidate(); onPick(s)
                performClick()
            }
            return true
        }

        override fun performClick(): Boolean { super.performClick(); return true }
    }
}
