// MainActivity.kt   the one screen of Solo-NG Setup for Android: the steps, what is happening
// now, a progress bar, a Start button and the log. Questions come up as dialogs.
package com.solong.setup

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Color
import android.graphics.Typeface
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import org.bouncycastle.jce.provider.BouncyCastleProvider
import java.security.Security
import kotlin.coroutines.resume

private const val GREEN = 0xFF70D800.toInt()
private const val BG = 0xFF111111.toInt()

class MainActivity : Activity(), Ui {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var job: Job? = null
    private lateinit var steps: List<TextView>
    private lateinit var status: TextView
    private lateinit var bar: ProgressBar
    private lateinit var barText: TextView
    private lateinit var start: Button
    private lateinit var logView: TextView
    private val logText = StringBuilder()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Android's own "BC" is cut down; sshj needs the full one.
        Security.removeProvider("BC")
        Security.insertProviderAt(BouncyCastleProvider(), 1)
        setContentView(buildUi())
    }

    override fun onDestroy() {
        scope.cancel()
        super.onDestroy()
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (job?.isActive == true) {
            AlertDialog.Builder(this).setTitle("Setup is running")
                .setMessage("Stopping now can leave a half-copied install. Stop anyway?")
                .setPositiveButton("Stop") { _, _ -> job?.cancel() }
                .setNegativeButton("Keep going", null).show()
        } else {
            @Suppress("DEPRECATION")
            super.onBackPressed()
        }
    }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    private fun buildUi(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(BG)
            setPadding(dp(20), dp(28), dp(20), dp(16))
        }
        root.addView(TextView(this).apply {
            text = "◤ SOLO-NG SETUP"
            setTextColor(GREEN); textSize = 24f; typeface = Typeface.DEFAULT_BOLD
        })
        root.addView(TextView(this).apply {
            text = "Installs Solo-NG on a 3DR Solo controller and Solo that already run Open Solo 4.0.0. " +
                "Version ${payload?.version ?: "?"}."
            setTextColor(Color.LTGRAY); textSize = 13f; setPadding(0, dp(4), 0, dp(12))
        })
        steps = STEPS.map { s ->
            TextView(this).apply { text = "○  $s"; setTextColor(Color.GRAY); textSize = 16f; setPadding(0, dp(3), 0, dp(3)) }
        }
        steps.forEach { root.addView(it) }
        status = TextView(this).apply {
            setTextColor(Color.WHITE); textSize = 16f; setPadding(0, dp(14), 0, dp(8))
            text = "Switch the controller on (and the Solo, props off), then press Start."
        }
        root.addView(status)
        bar = ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal).apply { max = 1000; visibility = View.INVISIBLE }
        root.addView(bar)
        barText = TextView(this).apply { setTextColor(Color.LTGRAY); textSize = 12f }
        root.addView(barText)
        start = Button(this).apply {
            text = "Start"
            setOnClickListener { begin() }
        }
        root.addView(start, LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(8) })
        logView = TextView(this).apply {
            setTextColor(Color.GRAY); textSize = 11f; typeface = Typeface.MONOSPACE; setTextIsSelectable(true)
        }
        root.addView(ScrollView(this).apply { addView(logView); setPadding(0, dp(12), 0, 0) },
            LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f))
        if (payload == null) {
            start.isEnabled = false
            status.text = "This build has no Solo-NG package inside. Download the app again from solo-ng.open-solo.com."
        }
        return root
    }

    private val payload: Payload? by lazy {
        try {
            fun a(n: String) = assets.open("payload/$n").use { it.readBytes() }
            Payload(String(a("VERSION")).trim(), a("controller.tar.gz"), a("solo.tar.gz"), a("cube-info.py"))
        } catch (e: Exception) {
            null
        }
    }

    private fun begin() {
        val files = payload ?: return
        start.isEnabled = false
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        steps.forEachIndexed { i, t -> t.text = "○  ${STEPS[i]}"; t.setTextColor(Color.GRAY) }
        logText.setLength(0)
        log("Solo-NG Setup for Android ${files.version}")
        job = scope.launch {
            val link = Link(this@MainActivity, this@MainActivity)
            try {
                val flies = withContext(Dispatchers.IO) { Engine(link, this@MainActivity, files).run() }
                status.setTextColor(GREEN)
                status.text = if (flies == "camera")
                    "Done. The controller is set up for an OpenIPC camera. Set the camera to the same channel, link id and key (phone page http://10.1.1.1/)."
                else "Done. Solo-NG is installed on the controller and the Solo. Hold A + B for 3 seconds to switch to Solo-NG."
            } catch (e: Stop) {
                status.setTextColor(0xFFFFB000.toInt())
                status.text = e.message
                log("STOP: ${e.message}")
            } catch (e: kotlinx.coroutines.CancellationException) {
                status.text = "Stopped."
            } catch (e: Exception) {
                status.setTextColor(0xFFFF5050.toInt())
                status.text = "Something went wrong: ${e.message ?: e.javaClass.simpleName}. Run this again."
                log(e.stackTraceToString())
            } finally {
                withContext(Dispatchers.IO) { runCatching { link.close() } }
                progress(null, "")
                window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
                start.text = "Run again"
                start.isEnabled = true
            }
        }
    }

    // ---------------------------------------------------------------- Ui (any thread)
    override fun step(i: Int) = runOnUiThread {
        steps.forEachIndexed { k, t ->
            when {
                k < i -> { t.text = "✓  ${STEPS[k]}"; t.setTextColor(GREEN) }
                k == i -> { t.text = "✱  ${STEPS[k]}"; t.setTextColor(Color.WHITE) }
                else -> { t.text = "○  ${STEPS[k]}"; t.setTextColor(Color.GRAY) }
            }
        }
    }

    override fun say(text: String) = runOnUiThread {
        status.setTextColor(Color.WHITE)
        status.text = text
        log(text)
    }

    override fun log(text: String) = runOnUiThread {
        logText.append(text).append('\n')
        if (logText.length > 60_000) logText.delete(0, logText.length - 50_000)
        logView.text = logText
    }

    override fun progress(fraction: Double?, text: String) = runOnUiThread {
        bar.visibility = if (fraction == null) View.INVISIBLE else View.VISIBLE
        if (fraction != null) bar.progress = (fraction * 1000).toInt()
        barText.text = if (fraction == null) "" else "$text ${(fraction * 100).toInt()}%"
    }

    override suspend fun ask(title: String, text: String, options: List<Pair<String, String>>): String? =
        withContext(Dispatchers.Main) {
            suspendCancellableCoroutine { k ->
                val d = AlertDialog.Builder(this@MainActivity).setTitle(title).setMessage(text).setCancelable(false)
                val box = LinearLayout(this@MainActivity).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(20), 0, dp(20), 0) }
                d.setView(box)
                d.setNegativeButton("Cancel") { _, _ -> if (k.isActive) k.resume(null) }
                val dlg = d.create()
                for ((key, label) in options) {
                    box.addView(Button(this@MainActivity).apply {
                        this.text = label; gravity = Gravity.CENTER
                        setOnClickListener { dlg.dismiss(); if (k.isActive) k.resume(key) }
                    })
                }
                k.invokeOnCancellation { dlg.dismiss() }
                dlg.show()
            }
        }

    override suspend fun askPassword(title: String, text: String, start: String): String? =
        withContext(Dispatchers.Main) {
            suspendCancellableCoroutine { k ->
                val input = EditText(this@MainActivity).apply {
                    inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD
                    setText(start)
                }
                val dlg = AlertDialog.Builder(this@MainActivity).setTitle(title).setMessage(text).setView(input)
                    .setCancelable(false)
                    .setPositiveButton("OK") { _, _ -> if (k.isActive) k.resume(input.text.toString()) }
                    .setNegativeButton("Cancel") { _, _ -> if (k.isActive) k.resume(null) }
                    .create()
                k.invokeOnCancellation { dlg.dismiss() }
                dlg.show()
            }
        }
}
