package dev.edgeflow

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Canvas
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
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import kotlin.math.abs

/**
 * Home screen: connection status with a power button, setup checklist, PCs on
 * this Wi-Fi (tap / scan QR / type), where the device sits next to the PC,
 * feature switches, sending to the PC, shortcut help and activity.
 * All networking lives in LinkService so it keeps running in the background.
 */
class MainActivity : Activity() {

    companion object {
        const val VIEWER_URL = "https://adhil-bit.github.io/one-tap/"
    }

    private lateinit var ui: Ui
    private val p get() = ui.p
    private val prefs by lazy { getSharedPreferences(LinkService.PREFS, MODE_PRIVATE) }

    private lateinit var statusTitle: TextView
    private lateinit var statusText: TextView
    private lateinit var statusPill: TextView
    private lateinit var power: TextView
    private lateinit var heroActions: LinearLayout
    private lateinit var setupCard: LinearLayout
    private lateinit var setupList: LinearLayout
    private lateinit var pcList: LinearLayout
    private lateinit var searchLink: TextView
    private lateinit var manualBox: LinearLayout
    private lateinit var hostField: EditText
    private lateinit var codeField: EditText
    private lateinit var edgePicker: EdgePicker
    private lateinit var logView: TextView
    private var found: List<FoundPc> = emptyList()
    private var searching = false
    private val refresh: () -> Unit = { render() }
    private val hostRefresh: () -> Unit = { runOnUiThread { renderHost() } }
    private lateinit var hostSwitch: Switch
    private lateinit var hostIdView: TextView
    private lateinit var hostStatus: TextView
    private var hostRendering = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ui = Ui(this)
        window.statusBarColor = p.bg
        window.navigationBarColor = p.bg
        if (p.bg == 0xFFF4F6FB.toInt()) {
            @Suppress("DEPRECATION")
            window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR
        }
        setContentView(build())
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
        if (LinkService.instance?.state != LinkService.State.CONNECTED) search()
    }

    override fun onPause() {
        LinkService.listeners.remove(refresh)
        HostScreenService.listeners.remove(hostRefresh)
        super.onPause()
    }

    // ================================================================== layout
    private fun build(): View {
        val page = ui.vbox(18, 12)
        page.setBackgroundColor(p.bg)

        // ---- top bar
        val top = ui.hbox()
        top.addView(ImageView(this).apply {
            setImageResource(R.mipmap.ic_launcher_round)
        }, LinearLayout.LayoutParams(ui.dp(40), ui.dp(40)))
        val names = ui.vbox().apply { setPadding(ui.dp(12), 0, 0, 0) }
        names.addView(ui.text("edgeflow", 20f, p.text, true))
        names.addView(ui.caption("Your PC's mouse and keyboard, here"))
        top.addView(names, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        power = TextView(this).apply {
            text = "⏻"
            textSize = 20f
            gravity = Gravity.CENTER
            setOnClickListener { togglePower() }
        }
        top.addView(power, LinearLayout.LayoutParams(ui.dp(48), ui.dp(48)))
        page.addView(top, ui.lp(top = 8))

        // ---- status hero
        val hero = ui.card()
        statusPill = ui.pill("Off", p.muted, p.off)
        hero.addView(statusPill, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        statusTitle = ui.text("", 22f, p.text, true)
        hero.addView(statusTitle, ui.lp(top = 10))
        statusText = ui.caption("")
        hero.addView(statusText, ui.lp(top = 4))
        heroActions = ui.hbox()
        hero.addView(heroActions, ui.lp(top = 14))
        page.addView(hero, ui.lp(top = 16))

        // ---- setup checklist
        setupCard = ui.card()
        setupCard.addView(ui.title("Finish setting up"))
        setupCard.addView(ui.caption("edgeflow needs a few permissions to control this device."),
            ui.lp(top = 2))
        setupList = ui.vbox()
        setupCard.addView(setupList, ui.lp(top = 8))
        page.addView(setupCard, ui.lp(top = 14))

        // ---- connect
        val conn = ui.card()
        val ch = ui.hbox()
        ch.addView(ui.title("PCs on this Wi-Fi"), ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        searchLink = ui.text("Search", 14f, p.accent, true).apply {
            setPadding(ui.dp(8), ui.dp(6), 0, ui.dp(6))
            setOnClickListener { search() }
        }
        ch.addView(searchLink)
        conn.addView(ch)
        conn.addView(ui.caption("Open edgeflow on your PC and it shows up here."), ui.lp(top = 2))
        pcList = ui.vbox()
        conn.addView(pcList, ui.lp(top = 10))
        val row = ui.hbox()
        row.addView(ui.button("Scan QR code", "soft") { scan() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        row.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
        row.addView(ui.button("Type address", "ghost") {
            manualBox.visibility = if (manualBox.visibility == View.VISIBLE) View.GONE else View.VISIBLE
        }, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        conn.addView(row, ui.lp(top = 12))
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
        conn.addView(manualBox)
        page.addView(conn, ui.lp(top = 14))

        // ---- position
        val pos = ui.card()
        pos.addView(ui.title("Where is this device?"))
        pos.addView(ui.caption("Tap the side of your PC screen it sits on. The mouse crosses " +
            "over at that edge."), ui.lp(top = 2))
        edgePicker = EdgePicker(this, ui, prefs.getString("edge", "right") ?: "right") { side ->
            prefs.edit().putString("edge", side).apply()
            LinkService.instance?.setEdge(side)
            render()
        }
        pos.addView(edgePicker, ui.lp(h = ui.dp(170), top = 10))
        page.addView(pos, ui.lp(top = 14))

        // ---- features
        val feats = ui.card()
        feats.addView(ui.title("Features"))
        feats.addView(toggle("Speaker sync", "Play the PC's sound on this device " +
            "(start the PC with audio on)", "audio", false) { on ->
            LinkService.instance?.setAudio(on) })
        feats.addView(toggle("Send notifications to PC", "See messages and copy codes " +
            "on the PC (Ctrl+Alt+V)", "relay", false) { on ->
            if (on && !NotifyListener.hasAccess(this)) NotifyListener.openAccessSettings(this) })
        feats.addView(toggle("Mouse gestures", "Hold the right button and draw: left = back, " +
            "up/down = scroll, up-right = recent apps, down-right = home", "gestures", true) {})
        page.addView(feats, ui.lp(top = 14))

        // ---- send
        val send = ui.card()
        send.addView(ui.title("Send to your PC"))
        send.addView(ui.caption("Or use Share → edgeflow in any app, or select text → ⋮ → " +
            "edgeflow to PC."), ui.lp(top = 2))
        val srow = ui.hbox()
        srow.addView(ui.button("Send files", "soft") { pickFiles() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        srow.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
        srow.addView(ui.button("Send clipboard", "ghost") { sendClipboard() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        send.addView(srow, ui.lp(top = 12))
        page.addView(send, ui.lp(top = 14))

        // ---- remote screen
        val rs = ui.card()
        rs.addView(ui.title("Your PC's screen"))
        rs.addView(ui.caption("See your PC's screen here and control it with touch, " +
            "like AnyDesk."), ui.lp(top = 2))
        val rsRow = ui.hbox()
        rsRow.addView(ui.button("On this Wi-Fi") { openScreen() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        rsRow.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
        rsRow.addView(ui.button("From anywhere", "soft") { InternetActivity.open(this) },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        rs.addView(rsRow, ui.lp(top = 12))
        rs.addView(ui.caption("From anywhere: turn on Internet access in edgeflow on the PC " +
            "and type its ID. Also works in any browser."), ui.lp(top = 8))
        page.addView(rs, ui.lp(top = 14))

        // ---- this device's screen, from anywhere
        val hs = ui.card()
        val hh = ui.hbox()
        val hcol = ui.vbox()
        hcol.addView(ui.title("Use this device from anywhere"))
        hcol.addView(ui.caption("Your laptop (or any browser) sees this screen and controls " +
            "it over the internet."), ui.lp(top = 2))
        hh.addView(hcol, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        hostSwitch = Switch(this).apply {
            setOnCheckedChangeListener { _, on -> if (!hostRendering) setHosting(on) }
        }
        hh.addView(hostSwitch)
        hs.addView(hh)
        hostIdView = ui.text("", 22f, p.text, true).apply { setTextIsSelectable(true) }
        hs.addView(hostIdView, ui.lp(top = 12))
        hostStatus = ui.caption("")
        hs.addView(hostStatus, ui.lp(top = 4))
        val hrow = ui.hbox()
        hrow.addView(ui.button("Copy viewer link", "soft") { copyHostLink() },
            ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        hrow.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
        hrow.addView(ui.button("New code", "ghost") {
            HostScreenService.hostCode(this, fresh = true)
            renderHost()
        }, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        hs.addView(hrow, ui.lp(top = 12))
        hs.addView(ui.caption("On the laptop: open edgeflow → Use another PC → Open viewer " +
            "(or $VIEWER_URL), then type this ID and code."), ui.lp(top = 8))
        page.addView(hs, ui.lp(top = 14))

        // ---- shortcuts help
        val keys = ui.card()
        keys.addView(ui.title("Keyboard shortcuts"))
        for ((combo, what) in listOf(
            "Ctrl+Alt+Backspace" to "Bring the mouse back to the PC",
            "Ctrl+Alt+1…9" to "Jump to device 1-9",
            "Ctrl+Alt+S / PrintScreen" to "Screenshot of this device, saved on the PC",
            "Ctrl+Alt+V" to "Copy the code from a notification",
            "Ctrl+Alt+D" to "Floating drop zone on the PC",
            "Alt+↑ / Alt+↓" to "Volume",
            "Alt+Shift+↑ / ↓" to "Brightness",
            "Alt+Tab" to "Recent apps",
            "Esc · Win" to "Back · Home",
            "Ctrl+A / C / X / V" to "Select all, copy, cut, paste",
        )) {
            val r = ui.hbox()
            r.addView(ui.text(combo, 13f, p.text, true).apply {
                setPadding(ui.dp(8), ui.dp(3), ui.dp(8), ui.dp(3))
                background = ui.rounded(p.off, 8)
            })
            r.addView(ui.caption(what).apply { setPadding(ui.dp(10), 0, 0, 0) },
                ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            keys.addView(r, ui.lp(top = 8))
        }
        page.addView(keys, ui.lp(top = 14))

        // ---- activity
        val act = ui.card()
        val ah = ui.hbox()
        ah.addView(ui.title("Activity"), ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        logView = ui.text("", 12f, p.muted).apply { visibility = View.GONE; setTextIsSelectable(true) }
        ah.addView(ui.text("Show", 14f, p.accent, true).apply {
            setOnClickListener {
                logView.visibility = if (logView.visibility == View.VISIBLE) View.GONE else View.VISIBLE
                text = if (logView.visibility == View.VISIBLE) "Hide" else "Show"
            }
        })
        act.addView(ah)
        act.addView(logView, ui.lp(top = 8))
        page.addView(act, ui.lp(top = 14))
        page.addView(ui.space(24))

        return ScrollView(this).apply {
            setBackgroundColor(p.bg)
            isFillViewport = true
            addView(page)
        }
    }

    private fun field(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint
        inputType = type
        setSingleLine()
        textSize = 17f
        setTextColor(p.text)
        setHintTextColor(p.muted)
        background = ui.rounded(p.bg, 14, 1, p.line)
        setPadding(ui.dp(14), ui.dp(12), ui.dp(14), ui.dp(12))
    }

    private fun toggle(title: String, sub: String, key: String, def: Boolean,
                       onChange: (Boolean) -> Unit): View {
        val row = ui.hbox()
        val col = ui.vbox()
        col.addView(ui.text(title, 15f, p.text, true))
        col.addView(ui.caption(sub), ui.lp(top = 2))
        row.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
        val sw = Switch(this).apply {
            isChecked = prefs.getBoolean(key, def)
            setOnCheckedChangeListener { _, on ->
                prefs.edit().putBoolean(key, on).apply()
                onChange(on)
            }
        }
        row.addView(sw)
        row.setPadding(0, ui.dp(12), 0, 0)
        return row
    }

    // ================================================================== state
    private fun render() {
        renderHost()
        val link = LinkService.instance
        val st = link?.state ?: LinkService.State.OFF
        val host = prefs.getString("host", "") ?: ""
        val side = prefs.getString("edge", "right") ?: "right"
        when (st) {
            LinkService.State.CONNECTED -> {
                setPill("Connected", p.good, p.goodSoft)
                statusTitle.text = link?.pcName?.ifEmpty { host } ?: host
                statusText.text = if (link?.pointerHere == true) "Your PC's mouse is on this screen now."
                    else "Move your PC mouse off the $side edge of its screen."
            }
            LinkService.State.CONNECTING -> {
                setPill("Connecting", p.accent, p.accentSoft)
                statusTitle.text = "Connecting…"
                statusText.text = "Reaching $host"
            }
            LinkService.State.RETRYING -> {
                setPill("Waiting", p.warn, p.warnSoft)
                statusTitle.text = "Waiting for your PC"
                statusText.text = "edgeflow reconnects by itself when $host is back."
            }
            LinkService.State.OFF -> {
                setPill("Off", p.muted, p.off)
                statusTitle.text = "Not connected"
                statusText.text = if (host.isNotEmpty()) "Last PC: $host" else
                    "Pick your PC below, or scan the QR code in its edgeflow window."
            }
        }
        power.background = ui.rounded(if (st == LinkService.State.OFF) p.off else p.accent, 24)
        power.setTextColor(if (st == LinkService.State.OFF) p.muted else android.graphics.Color.WHITE)

        heroActions.removeAllViews()
        when (st) {
            LinkService.State.OFF -> if (host.isNotEmpty() && !prefs.getString("code", "").isNullOrEmpty()) {
                heroActions.addView(ui.button("Reconnect") {
                    connect(host, prefs.getString("code", "") ?: "") })
            }
            LinkService.State.CONNECTED -> {
                heroActions.addView(ui.button("Return cursor", "soft") {
                    startService(Intent(this, LinkService::class.java)
                        .setAction(LinkService.ACTION_RELEASE)) })
                heroActions.addView(ui.space(1), LinearLayout.LayoutParams(ui.dp(10), 1))
                heroActions.addView(ui.button("Disconnect", "danger") { LinkService.stop(this) })
            }
            else -> heroActions.addView(ui.button("Stop", "danger") { LinkService.stop(this) })
        }

        renderSetup()
        renderPcs()
        edgePicker.select(side)
        synchronized(LinkService.logLines) {
            logView.text = LinkService.logLines.takeLast(30).joinToString("\n")
        }
    }

    private fun setPill(t: String, fg: Int, bg: Int) {
        statusPill.text = "●  $t"
        statusPill.setTextColor(fg)
        statusPill.background = ui.rounded(bg, 12)
    }

    private data class Step(val title: String, val sub: String, val done: Boolean,
                            val action: String, val run: () -> Unit)

    private fun renderSetup() {
        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        val steps = mutableListOf(
            Step("Accessibility service", "Lets the PC mouse tap, type and scroll here. " +
                "Greyed out? App info → ⋮ → Allow restricted settings.",
                EdgeAccessibilityService.isRunning, "Turn on") {
                startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) },
            Step("Run in background", "Keeps the connection when the screen is off.",
                pm.isIgnoringBatteryOptimizations(packageName), "Allow") {
                runCatching { startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                    Uri.parse("package:$packageName"))) } },
        )
        if (Build.VERSION.SDK_INT >= 33) steps += Step("Notifications",
            "Shows the connection and received files.",
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED, "Allow") {
            requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 3) }
        if (prefs.getBoolean("relay", false)) steps += Step("Notification access",
            "Needed to send notifications to the PC.", NotifyListener.hasAccess(this), "Open") {
            NotifyListener.openAccessSettings(this) }

        setupList.removeAllViews()
        setupCard.visibility = if (steps.all { it.done }) View.GONE else View.VISIBLE
        for (s in steps) {
            val r = ui.hbox()
            r.setPadding(0, ui.dp(10), 0, 0)
            r.addView(ui.text(if (s.done) "✓" else "!", 14f,
                if (s.done) p.good else p.warn, true).apply {
                gravity = Gravity.CENTER
                background = ui.rounded(if (s.done) p.goodSoft else p.warnSoft, 14)
            }, LinearLayout.LayoutParams(ui.dp(28), ui.dp(28)))
            val col = ui.vbox().apply { setPadding(ui.dp(12), 0, ui.dp(8), 0) }
            col.addView(ui.text(s.title, 15f, p.text, true))
            col.addView(ui.caption(s.sub))
            r.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            if (!s.done) r.addView(ui.button(s.action, "soft", s.run).apply {
                minHeight = ui.dp(38); setPadding(ui.dp(14), ui.dp(6), ui.dp(14), ui.dp(6)); textSize = 13f
            })
            setupList.addView(r)
        }
    }

    private fun renderPcs() {
        pcList.removeAllViews()
        searchLink.text = if (searching) "Searching…" else "Search again"
        if (found.isEmpty()) {
            pcList.addView(ui.caption(if (searching) "Looking for PCs…" else
                "No PCs found. Is edgeflow open on your PC, on the same Wi-Fi?").apply {
                setPadding(0, ui.dp(4), 0, ui.dp(4)) })
            return
        }
        val current = prefs.getString("host", "")
        val connected = LinkService.instance?.state == LinkService.State.CONNECTED
        for (pc in found) {
            val on = connected && pc.address == current
            val r = ui.hbox()
            r.setPadding(ui.dp(12), ui.dp(12), ui.dp(12), ui.dp(12))
            r.background = ui.ripple(ui.rounded(if (on) p.goodSoft else p.accentSoft, 16), 0x22000000)
            r.addView(MonitorIcon(this, if (on) p.good else p.accent),
                LinearLayout.LayoutParams(ui.dp(28), ui.dp(28)))
            val col = ui.vbox().apply { setPadding(ui.dp(12), 0, 0, 0) }
            col.addView(ui.text(pc.name, 15f, p.text, true))
            col.addView(ui.caption("${pc.address} · ${pc.platform}"))
            r.addView(col, ui.lp(0, ViewGroup.LayoutParams.WRAP_CONTENT, weight = 1f))
            r.addView(ui.text(if (on) "Connected" else "Connect", 13f,
                if (on) p.good else p.accent, true))
            r.setOnClickListener { if (!on) askCode(pc) }
            pcList.addView(r, ui.lp(top = 6))
        }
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
            .setMessage("It's shown in the edgeflow window on the PC.")
            .setView(box)
            .setPositiveButton("Connect") { _, _ -> connect(pc.address, input.text.toString().trim()) }
            .setNegativeButton("Cancel", null)
            .show()
    }

    private fun connect(host: String, code: String) {
        if (host.isEmpty() || code.filter { it.isLetterOrDigit() }.length < 6) {
            note("Enter the PC address and the 6-digit code")
            return
        }
        if (!EdgeAccessibilityService.isRunning) {
            note("Turn on the accessibility service first (see Finish setting up)")
        }
        prefs.edit().putString("host", host).putString("code", code).apply()
        hostField.setText(host)
        LinkService.connect(this, host, code)
        manualBox.visibility = View.GONE
    }

    private fun togglePower() {
        val st = LinkService.instance?.state ?: LinkService.State.OFF
        if (st != LinkService.State.OFF) { LinkService.stop(this); return }
        val host = prefs.getString("host", "") ?: ""
        val code = prefs.getString("code", "") ?: ""
        if (host.isNotEmpty() && code.isNotEmpty()) connect(host, code)
        else note("Pick your PC first")
    }

    private fun openScreen() {
        if (prefs.getString("host", "").isNullOrEmpty() || prefs.getString("code", "").isNullOrEmpty()) {
            note("Connect to your PC first (pick it above or scan its QR code).")
            return
        }
        RemoteScreenActivity.open(this)
    }

    private fun scan() {
        startActivityForResult(Intent(this, ScanActivity::class.java), 11)
    }

    private fun pickFiles() {
        if (LinkService.instance?.state != LinkService.State.CONNECTED) {
            note("Connect to your PC first"); return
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
            text.isNullOrEmpty() -> note("The clipboard is empty")
            LinkService.instance?.sendText(text) == true -> note("Clipboard sent - paste with Ctrl+V on the PC")
            else -> note("Connect to your PC first")
        }
    }

    // ================================================================== sharing this screen
    private fun setHosting(on: Boolean) {
        if (!on) {
            HostScreenService.stop(this)
            renderHost()
            return
        }
        if (!EdgeAccessibilityService.isRunning) {
            note("Turn on edgeflow in Accessibility first - it does the taps and typing")
            startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
            renderHost()
            return
        }
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(android.Manifest.permission.POST_NOTIFICATIONS) !=
                android.content.pm.PackageManager.PERMISSION_GRANTED) {
            requestPermissions(arrayOf(android.Manifest.permission.POST_NOTIFICATIONS), 14)
        }
        val mpm = getSystemService(android.media.projection.MediaProjectionManager::class.java)
        @Suppress("DEPRECATION")
        startActivityForResult(mpm.createScreenCaptureIntent(), 13)
        HostScreenService.state = "starting"
        HostScreenService.message = ""
        renderHost()
    }

    private fun renderHost() {
        if (!::hostSwitch.isInitialized) return
        val st = HostScreenService.state
        val running = HostScreenService.instance != null
        hostRendering = true
        hostSwitch.isChecked = running || st == "starting"
        hostRendering = false
        val id = HostScreenService.hostId(this)
        val code = HostScreenService.hostCode(this)
        hostIdView.text = "ID ${HostScreenService.pretty(id)}   ·   code $code"
        val who = HostScreenService.viewers.values.joinToString(", ")
        hostStatus.text = when {
            who.isNotEmpty() -> "● $who is using this screen"
            st == "online" -> "● Online - waiting for a device"
            st == "starting" -> "Starting…"
            st == "offline" -> "No internet - retrying"
            st == "error" -> HostScreenService.message.ifEmpty { "Something went wrong" }
            else -> "Off"
        }
        hostStatus.setTextColor(when {
            who.isNotEmpty() -> p.warn
            st == "online" -> p.good
            st == "error" -> p.warn
            else -> p.muted
        })
    }

    private fun copyHostLink() {
        val id = HostScreenService.hostId(this)
        val link = "$VIEWER_URL#id=$id"
        val cm = getSystemService(android.content.ClipboardManager::class.java)
        cm.setPrimaryClip(android.content.ClipData.newPlainText("edgeflow viewer", link))
        note("Link copied - share the code separately")
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 13) {
            if (resultCode == RESULT_OK && data != null) {
                HostScreenService.start(this, resultCode, data)
            } else {
                HostScreenService.state = "off"
                note("Screen sharing wasn't allowed")
            }
            renderHost()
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
                    note("Sending ${uris.size} file(s)…")
                }
            }
        }
    }

    private fun handleDeepLink(i: Intent?) {
        val uri = i?.data ?: return
        if (uri.scheme == "edgeflow") handlePairUri(uri)
    }

    private fun handlePairUri(uri: Uri) {
        val host = uri.getQueryParameter("h") ?: return
        val code = uri.getQueryParameter("c") ?: return
        note("Pairing with ${uri.getQueryParameter("n") ?: host}")
        connect(host, code)
    }

    private fun note(s: String) {
        LinkService.instance?.note(s) ?: synchronized(LinkService.logLines) {
            LinkService.logLines.add(s)
        }
        android.widget.Toast.makeText(this, s, android.widget.Toast.LENGTH_SHORT).show()
        render()
    }

    // ================================================================== views
    private class MonitorIcon(ctx: Context, private val color: Int) : View(ctx) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            style = Paint.Style.STROKE; strokeWidth = ctx.resources.displayMetrics.density * 2
            this.color = color; strokeCap = Paint.Cap.ROUND
        }
        override fun onDraw(c: Canvas) {
            val w = width.toFloat(); val h = height.toFloat()
            val r = RectF(w * 0.1f, h * 0.18f, w * 0.9f, h * 0.68f)
            c.drawRoundRect(r, w * 0.08f, w * 0.08f, paint)
            c.drawLine(w * 0.35f, h * 0.86f, w * 0.65f, h * 0.86f, paint)
            c.drawLine(w * 0.5f, h * 0.68f, w * 0.5f, h * 0.86f, paint)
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

        fun select(s: String) { if (s != side) { side = s; invalidate() } }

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
                if (on) {
                    fill.color = android.graphics.Color.WHITE
                    c.drawCircle(r.centerX(), r.bottom - ui.dpf(7f), ui.dpf(2f), fill)
                }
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
