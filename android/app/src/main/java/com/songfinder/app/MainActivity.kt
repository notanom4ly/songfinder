package com.songfinder.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.view.WindowInsetsController
import android.webkit.JavascriptInterface
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.WebViewAssetLoader
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import org.json.JSONObject
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.Executors

class MainActivity : Activity() {
    private lateinit var web: WebView
    private val main = Handler(Looper.getMainLooper())
    private val worker = Executors.newSingleThreadExecutor()
    private var pageReady = false
    private var pendingIntent: Intent? = null

    companion object {
        private val pyReady = CountDownLatch(1)
        @Volatile private var pyError: Throwable? = null
        @Volatile private var started = false
        const val SNIPPET = 12.0

        /** Start Python in the background so the UI appears immediately (first start unpacks files). */
        fun startPython(ctx: Context) {
            if (started) return
            started = true
            Thread {
                try {
                    if (!Python.isStarted()) Python.start(AndroidPlatform(ctx.applicationContext))
                    Python.getInstance().getModule("bridge").callAttr("init", ctx.cacheDir.absolutePath)
                } catch (t: Throwable) {
                    pyError = t
                }
                pyReady.countDown()
            }.start()
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        startPython(this)
        web = WebView(this)
        web.setBackgroundColor(Color.parseColor("#f4f5fb"))
        setContentView(web)
        val loader = WebViewAssetLoader.Builder()
            .addPathHandler("/assets/", WebViewAssetLoader.AssetsPathHandler(this))
            .build()
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.settings.allowFileAccess = false
        web.webViewClient = object : WebViewClient() {
            override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? =
                loader.shouldInterceptRequest(request.url)

            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url
                if (u.host == "appassets.androidplatform.net") return false
                openExternal(u.toString())
                return true
            }
        }
        web.addJavascriptInterface(Bridge(), "SongFinderAndroid")
        pendingIntent = intent
        web.loadUrl("https://appassets.androidplatform.net/assets/web/index.html")
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        if (pageReady) handleIntent(intent) else pendingIntent = intent
    }

    private fun handleIntent(intent: Intent?) {
        intent ?: return
        when (intent.action) {
            Intent.ACTION_SEND -> {
                val text = intent.getStringExtra(Intent.EXTRA_TEXT) ?: return
                js("setSharedLink(${JSONObject.quote(text)})")
            }
            Intent.ACTION_VIEW -> {
                val data = intent.data ?: return
                if (data.scheme == "songfinder") {
                    js("spotifyHandleRedirect(${JSONObject.quote("?" + (data.encodedQuery ?: ""))})")
                } else {
                    js("setSharedLink(${JSONObject.quote(data.toString())})")
                }
            }
        }
        intent.action = null
    }

    private fun js(code: String) = main.post { web.evaluateJavascript(code, null) }

    private fun openExternal(url: String) {
        try {
            startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        } catch (_: Exception) { }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (web.canGoBack()) web.goBack() else super.onBackPressed()
    }

    override fun onDestroy() {
        worker.shutdownNow()
        web.destroy()
        super.onDestroy()
    }

    // ------------------------------------------------------------------ recognition

    private fun event(job: String, stage: String? = null, result: JSONObject? = null, error: JSONObject? = null) {
        val o = JSONObject().put("job", job)
        if (stage != null) o.put("stage", stage)
        if (result != null || error != null) {
            o.put("done", true)
            if (result != null) o.put("result", result)
            if (error != null) o.put("error", error)
        }
        js("onBridgeEvent(${JSONObject.quote(o.toString())})")
    }

    private class Fail(val code: String, val detail: String = "") : Exception("$code: $detail")

    private fun pyJson(fn: String, vararg args: Any?): JSONObject {
        val r: PyObject = Python.getInstance().getModule("bridge").callAttr(fn, *args)
        val o = JSONObject(r.toString())
        o.optJSONObject("error")?.let { throw Fail(it.optString("code", "internal"), it.optString("detail")) }
        return o
    }

    private fun recognize(job: String, url: String, time: String, lang: String) {
        try {
            event(job, "start")
            pyReady.await()
            pyError?.let { throw Fail("internal", "Python: ${it.message}") }
            val start = pyJson("parse_time", time).getDouble("seconds")
            event(job, "info")
            val work = File(cacheDir, "work").apply { mkdirs() }
            val prep = pyJson("prepare", url, start, SNIPPET, work.absolutePath)
            event(job, "audio")
            var pcm = ShortArray(0)
            try {
                pcm = if (prep.getString("kind") == "file") {
                    AudioDecoder.decode(prep.getString("path"), null, prep.getDouble("offset"), SNIPPET)
                } else {
                    val h = prep.optJSONObject("headers")
                    val headers = HashMap<String, String>()
                    h?.keys()?.forEach { k -> headers[k] = h.getString(k) }
                    AudioDecoder.decode(prep.getString("url"), headers, prep.getDouble("offset"), SNIPPET)
                }
            } catch (_: Exception) { }
            if (pcm.size < 16000 * 3) {
                // fallback: download the whole file with yt-dlp and decode locally
                val path = pyJson("download_full", prep.getString("page"), work.absolutePath).getString("path")
                pcm = AudioDecoder.decode(path, null, start, SNIPPET)
            }
            if (pcm.size < 16000 * 3) throw Fail("no_audio")
            event(job, "recognize")
            var song = lookup(pcm, lang)
            if (song == null && pcm.size > 16000 * 8) song = lookup(pcm.copyOfRange(pcm.size / 3, pcm.size), lang)
            val res = JSONObject()
                .put("found", song != null)
                .put("song", song ?: JSONObject.NULL)
                .put("source", prep.optJSONObject("meta") ?: JSONObject())
                .put("time", start)
            event(job, result = res)
        } catch (f: Fail) {
            event(job, error = JSONObject().put("code", f.code).put("detail", f.detail))
        } catch (t: Throwable) {
            event(job, error = JSONObject().put("code", "internal").put("detail", "${t.javaClass.simpleName}: ${t.message}"))
        } finally {
            File(cacheDir, "work").listFiles()?.forEach { it.deleteRecursively() }
        }
    }

    private fun lookup(pcm: ShortArray, lang: String): JSONObject? {
        val sig = Signature.fromPcm(pcm)
        val r = pyJson("shazam", sig.uri(), sig.sampleMs(), lang)
        return r.optJSONObject("song")
    }

    // ------------------------------------------------------------------ JS bridge

    inner class Bridge {
        @JavascriptInterface
        fun recognize(job: String, url: String, time: String, lang: String) {
            worker.execute { this@MainActivity.recognize(job, url, time, lang) }
        }

        @JavascriptInterface
        fun openUrl(url: String) {
            if (url.startsWith("https://") || url.startsWith("http://")) main.post { openExternal(url) }
        }

        @JavascriptInterface
        fun copy(text: String) {
            main.post {
                (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager)
                    .setPrimaryClip(ClipData.newPlainText("SongFinder", text))
            }
        }

        @JavascriptInterface
        fun paste(): String {
            val latch = CountDownLatch(1)
            var text = ""
            main.post {
                try {
                    val clip = (getSystemService(CLIPBOARD_SERVICE) as ClipboardManager).primaryClip
                    if (clip != null && clip.itemCount > 0) text = clip.getItemAt(0).coerceToText(this@MainActivity).toString()
                } catch (_: Exception) { }
                latch.countDown()
            }
            latch.await()
            return text
        }

        @JavascriptInterface
        fun setDark(dark: Boolean) {
            main.post {
                val bg = if (dark) Color.parseColor("#0f1016") else Color.parseColor("#f4f5fb")
                web.setBackgroundColor(bg)
                @Suppress("DEPRECATION")
                window.statusBarColor = bg
                @Suppress("DEPRECATION")
                window.navigationBarColor = bg
                if (Build.VERSION.SDK_INT >= 30) {
                    val flags = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
                    window.insetsController?.setSystemBarsAppearance(if (dark) 0 else flags, flags)
                } else {
                    @Suppress("DEPRECATION")
                    window.decorView.systemUiVisibility = if (dark) 0 else
                        View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or (if (Build.VERSION.SDK_INT >= 26) View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR else 0)
                }
            }
        }

        @JavascriptInterface
        fun ready() {
            main.post {
                pageReady = true
                handleIntent(pendingIntent)
                pendingIntent = null
            }
        }
    }
}
