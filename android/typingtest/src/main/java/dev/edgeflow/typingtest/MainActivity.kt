package dev.edgeflow.typingtest

import android.annotation.SuppressLint
import android.app.Activity
import android.os.Bundle
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.util.Log
import android.view.Gravity
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.inputmethod.EditorInfo
import android.webkit.JavascriptInterface
import android.webkit.WebView
import android.widget.EditText
import android.widget.LinearLayout
import org.json.JSONObject

/** Boxes of every common kind; each change goes to logcat as one JSON line. */
class MainActivity : Activity() {
    private fun say(o: JSONObject) { Log.i("EFTEST", o.toString()) }

    private fun box(name: String, type: Int, action: Int = EditorInfo.IME_ACTION_UNSPECIFIED) =
        EditText(this).apply {
            hint = name
            inputType = type
            imeOptions = action or EditorInfo.IME_FLAG_NO_EXTRACT_UI
            gravity = Gravity.TOP
            tag = name
            addTextChangedListener(object : TextWatcher {
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun afterTextChanged(s: Editable) {
                    say(JSONObject().put("box", name).put("text", s.toString()))
                }
            })
            setOnFocusChangeListener { _, on -> if (on) say(JSONObject().put("focus", name)) }
            setOnEditorActionListener { _, id, _ ->
                // Android 11's accessibility Enter comes without the action's number
                if (name == "multi") return@setOnEditorActionListener false
                say(JSONObject().put("action", name).put("id", id)); true
            }
        }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val plain = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        val boxes = listOf(
            box("multi", plain or InputType.TYPE_TEXT_FLAG_MULTI_LINE),
            box("search", plain, EditorInfo.IME_ACTION_SEARCH),
            box("password", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD),
        )
        val d = resources.displayMetrics.density
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        for (b in boxes) col.addView(b, LinearLayout.LayoutParams(MATCH_PARENT, (56 * d).toInt()))
        val web = WebView(this)
        web.settings.javaScriptEnabled = true
        web.addJavascriptInterface(object {
            @JavascriptInterface fun say(s: String) { Log.i("EFTEST", s) }
        }, "T")
        col.addView(web, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        setContentView(col)
        web.loadDataWithBaseURL("https://typing.test/", PAGE, "text/html", "utf-8", null)
        col.viewTreeObserver.addOnGlobalLayoutListener {
            val at = IntArray(2)
            for (v in boxes) {
                v.getLocationOnScreen(at)
                say(JSONObject().put("at", v.tag).put("x", at[0] + v.width / 2).put("y", at[1] + v.height / 2))
            }
            web.getLocationOnScreen(at)
            say(JSONObject().put("at", "web").put("x", at[0]).put("y", at[1]))
        }
    }

    private companion object {
        const val PAGE = """<!doctype html><meta name=viewport content="width=device-width">
<style>body{margin:0}.f{display:block;box-sizing:border-box;width:100%;height:48px;margin:0;
font:16px sans-serif;border:1px solid #888;white-space:pre-wrap}</style>
<textarea class=f id=web_area autocapitalize=off autocomplete=off></textarea>
<input class=f id=web_password type=password>
<div class=f id=web_editor contenteditable></div>
<script>
const say = (o) => T.say(JSON.stringify(o));
for (const e of document.querySelectorAll('.f')) {
  e.addEventListener('input', () => say({box: e.id, text: 'value' in e ? e.value : e.innerText}));
  e.addEventListener('focus', () => say({focus: e.id}));
}
function where() { for (const e of document.querySelectorAll('.f')) {
  const r = e.getBoundingClientRect(), k = devicePixelRatio;
  say({at: e.id, x: Math.round((r.left + r.width / 2) * k), y: Math.round((r.top + r.height / 2) * k)}); } }
where(); addEventListener('resize', where);
</script>"""
    }
}
