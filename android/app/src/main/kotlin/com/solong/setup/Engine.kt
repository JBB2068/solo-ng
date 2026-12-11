// Engine.kt   what the Android setup does, step by step. It follows installer/engine.py (the
// Windows Setup.exe) but needs Open Solo 4.0.0 already on the controller and the Solo:
// it does not update Open Solo itself.
//
//   1. connect to the controller (joins its Wi-Fi)
//   2. look for a Solo; if none answers, ask once: Solo or camera
//   3. + 4. the Solo-NG package on the controller and on the Solo (same channel, link id, key)
//   5. restart both and check that they come back
//
// Everything can be run again: what is already done is skipped or simply done again.
package com.solong.setup

import kotlinx.coroutines.delay
import java.security.MessageDigest

class Stop(msg: String) : Exception(msg)

interface Ui {
    fun step(i: Int)
    fun say(text: String)
    fun log(text: String)
    fun progress(fraction: Double?, text: String)
    suspend fun ask(title: String, text: String, options: List<Pair<String, String>>): String?
    suspend fun askPassword(title: String, text: String, start: String): String?
}

class Payload(
    val version: String,
    val controller: ByteArray,
    val solo: ByteArray,
    val cubeInfo: ByteArray,
)

val STEPS = listOf("Connect to the controller", "Look for the Solo", "Install on the controller",
    "Install on the Solo", "Restart and check")
const val WANT = "4.0.0"
const val TMP = "/log/solo-ng-install"
const val PAIR = "Pair the two: hold the Pair button under the Solo for 5 seconds, " +
    "then A + B on the controller for 3 seconds."
const val NEED_OPEN_SOLO = "Solo-NG needs Open Solo 4.0.0 on the controller and the Solo first. " +
    "Install it with Solo-NG Setup on a Windows PC (solo-ng.open-solo.com) or with Solo Web Utility, " +
    "then run this app again. Nothing was changed."

class Engine(private val link: Link, private val ui: Ui, private val files: Payload) {
    private var ssid: String? = null
    var card5 = false
        private set

    // ---------------------------------------------------------------- helpers
    private suspend fun sh(dev: String, cmd: String, timeout: Int = 120, tell: ((String) -> Unit)? = null): Pair<Int, String> {
        val (rc, out) = link.run(dev, cmd, timeout, tell)
        ui.log("[$dev] ${cmd.lineSequence().first().take(110)} -> $rc" + if (tell != null) "" else "\n" + out.trim())
        return rc to out
    }

    private suspend fun version(dev: String): Pair<String, String> {
        repeat(4) {
            try {
                val (rc, out) = sh(dev, "cat /VERSION", 20)
                val lines = out.split("\n")
                if (rc == 0 && lines[0].isNotBlank()) return lines[0].trim() to lines.getOrElse(1) { "" }.trim()
            } catch (e: LinkError) {
                ui.log("$dev: ${e.message}")
            }
            delay(4000)
        }
        throw Stop("No answer from the $dev. Nothing was changed.")
    }

    private suspend fun put(dev: String, data: ByteArray, dst: String, what: String? = null) {
        val md5 = MessageDigest.getInstance("MD5").digest(data).joinToString("") { "%02x".format(it) }
        repeat(3) {
            try {
                link.put(dev, data, dst, what?.let { w -> { f: Double -> ui.progress(f, w) } })
                val (rc, out) = sh(dev, "md5sum < $dst", 120)
                if (rc == 0 && out.trim().split(Regex("\\s+")).firstOrNull() == md5) return
                ui.log("checksum differs, copying again")
            } catch (e: LinkError) {
                ui.log("copy to the $dev: ${e.message}")
            }
            delay(5000)
        }
        throw Stop("Copying to the $dev failed. Move the phone closer and run this again.")
    }

    private suspend fun waitFor(minutes: Double, everySec: Int, test: suspend () -> Boolean): Boolean {
        val end = System.currentTimeMillis() + (minutes * 60_000).toLong()
        while (true) {
            if (test()) return true
            if (System.currentTimeMillis() >= end) return false
            delay(everySec * 1000L)
        }
    }

    // ---------------------------------------------------------------- the steps
    suspend fun run(): String {
        ui.step(0)
        connect()
        ui.step(1)
        val flies = findSolo()
        if (flies == "solo") lookAtSolo()
        ui.step(2)
        installController(flies)
        ui.step(3)
        if (flies == "solo") installSolo()
        ui.step(4)
        finish(flies)
        ui.step(5)
        return flies
    }

    private suspend fun connect() {
        if (!link.join(null)) {
            ui.say("Switch the controller on and connect this phone to its Wi-Fi (SoloLink_...) in the " +
                "Android Wi-Fi settings. This goes on by itself once you are connected.")
            if (!waitFor(15.0, 5) { link.join(null) }) throw Stop("No controller found. Nothing was changed.")
        }
        ui.say("Connected. Reading the controller...")
        link.login("controller")
        val (v, build) = version("controller")
        if ("controller" !in build) throw Stop("The device at 10.1.1.1 is not a 3DR Solo controller. Nothing was changed.")
        if (v != WANT) throw Stop("The controller runs $v. $NEED_OPEN_SOLO")
        val (rc, out) = sh("controller", "sed -n 's/^ssid=//p' /etc/hostapd.conf | head -n 1")
        ssid = out.trim().takeIf { rc == 0 && it.startsWith("SoloLink") }
        waitScreen()            // an earlier update may still be finishing
    }

    private suspend fun findSolo(): String {
        if (waitFor(0.3, 4) { link.up("solo") }) return "solo"
        val a = ui.ask("What will this controller fly?", "No Solo is connected to it right now.",
            listOf("solo" to "A 3DR Solo", "camera" to "Only an OpenIPC camera"))
        if (a == "camera") return "camera"
        if (a != "solo") throw Stop("Nothing was changed.")
        ui.say("Take the props off and switch the Solo on. If it doesn't connect by itself after a minute: $PAIR")
        if (!waitFor(15.0, 5) { link.up("solo") }) throw Stop("The Solo did not connect. Nothing was changed.")
        return "solo"
    }

    /** Armed "0", "1" or "?" (cube-info.py asks the flight controller). */
    private suspend fun armed(): String {
        put("solo", files.cubeInfo, "/tmp/cube-info.py")
        val (_, t) = sh("solo", "python /tmp/cube-info.py; rm -f /tmp/cube-info.py", 60)
        return Regex("(?m)^ARMED=([01])").find(t)?.groupValues?.get(1) ?: "?"
    }

    private suspend fun lookAtSolo() {
        link.login("solo")
        val (v, build) = version("solo")
        if ("3dr-solo" !in build) throw Stop("The device at 10.1.1.10 is not a 3DR Solo. Nothing was changed.")
        if (v != WANT) throw Stop("The Solo runs $v. $NEED_OPEN_SOLO")
        if (armed() == "1") throw Stop("The Solo is ARMED. Disarm it, take the props off and run this again. Nothing was changed.")
        waitCube()
    }

    /** The first start on Open Solo 4 writes the controller's screen firmware. A restart then could ruin it. */
    private suspend fun waitScreen() {
        var said = false
        val ok = waitFor(12.0, 10) {
            try {
                if ("4.0.0" in link.run("controller", "cat /STM_VERSION", 15).second) return@waitFor true
            } catch (e: LinkError) {
                link.join(ssid)
            }
            if (!said) {
                said = true
                ui.say("The controller is finishing its screen firmware, leave it on...")
            }
            false
        }
        if (!ok) throw Stop("The controller's screen firmware is not up to date yet. Leave it on, then run this again.")
    }

    /** A Solo that has just come to Open Solo 4 updates its Cube after the first start. */
    private suspend fun waitCube() {
        val f = "/log/firmware/pending_cube/pending.json"
        var said = false
        var gaveUp = false
        val ok = waitFor(30.0, 10) {
            val out = try {
                link.run("solo", "if [ -e $f ]; then echo WAITING; grep gave_up $f; else echo CLEAR; fi", 15).second
            } catch (e: LinkError) {
                link.join(ssid)
                return@waitFor false
            }
            if ("true" in out.lowercase()) { gaveUp = true; return@waitFor true }
            if ("WAITING" in out && !said) {
                said = true
                ui.say("The Solo is updating its flight controller. Leave it on: it restarts once more and its " +
                    "lights change colours for a few minutes.")
            }
            "CLEAR" in out
        }
        if (gaveUp || !ok) throw Stop("The flight controller (Cube) was not updated. Open http://10.1.1.10/ , " +
            "Firmware Update, and run Cube Only. Then run this again. Do not fly before that.")
    }

    // ---------------------------------------------------------------- the packages
    private suspend fun installController(flies: String) {
        ui.say("Installing Solo-NG on the controller...")
        val (rc, out) = unpack("controller", files.controller, emptyMap(),
            "solo-ng-controller/install.sh --vehicle $flies")
        if (rc != 0) throw Stop("The controller's part was not installed: ${last(out)}")
        card5 = sh("controller", "iw phy phy0 info | grep -F 'MHz [161]'").first == 0
    }

    private suspend fun installSolo() {
        ui.say("Installing Solo-NG on the Solo...")
        val (_, conf) = sh("controller", "grep -E '^(CHANNEL|BANDWIDTH|LINK_ID|FEC_START)=' /opt/solo-openipc/etc/openipc.conf")
        val opts = Regex("(?m)^(CHANNEL|BANDWIDTH|LINK_ID)=\"?([A-Za-z0-9]+)").findAll(conf)
            .map { "--set ${it.groupValues[1]}=${it.groupValues[2]}" }.toMutableList()
        Regex("(?m)^FEC_START=\"?(\\d+)/(\\d+)").find(conf)?.let {
            opts += "--set VIDEO_FEC_K=${it.groupValues[1]}"
            opts += "--set VIDEO_FEC_N=${it.groupValues[2]}"
        }
        if (opts.size != 5) throw Stop("The controller's link settings can't be read. Run this again.")
        val key = link.get("controller", "/opt/solo-openipc/keys/drone.key")
        if (key.size != 64) throw Stop("The controller has no radio key for the Solo. Run this again.")
        val (rc, out) = unpack("solo", files.solo, mapOf("drone.key" to key),
            "solo-ng-solo/install.sh --drone-key $TMP/drone.key ${opts.joinToString(" ")}")
        if (rc != 0) throw Stop("The Solo's part was not installed: ${last(out)}")
    }

    private suspend fun unpack(dev: String, pkg: ByteArray, extra: Map<String, ByteArray>, command: String): Pair<Int, String> {
        sh(dev, "rm -rf $TMP && mkdir -p $TMP && chmod 700 $TMP")
        try {
            put(dev, pkg, "$TMP/package.tar.gz", "Copying")
            for ((name, data) in extra) put(dev, data, "$TMP/$name")
            return sh(dev, "cd $TMP && tar xzf package.tar.gz && sh $command 2>&1", 600)
        } catch (e: LinkError) {
            throw Stop("The connection to the $dev was lost (${e.message}). Run this again.")
        } finally {
            try { sh(dev, "rm -rf $TMP; sync") } catch (e: LinkError) { }   // the key must not stay there
            ui.progress(null, "")
        }
    }

    // ---------------------------------------------------------------- restart
    private suspend fun finish(flies: String) {
        if (flies == "solo") {
            if (armed() == "1") throw Stop("Installed, but the Solo is ARMED. Disarm it, then switch both off and on.")
            sh("solo", "sync; (sleep 2; reboot) >/dev/null 2>&1 &")
        }
        sh("controller", "sync; touch /tmp/solo-ng-before; (sleep 2; reboot) >/dev/null 2>&1 &")
        if (flies == "camera" && card5) return     // it starts in camera mode: no SoloLink Wi-Fi to check over
        ui.say("Restarting. Please wait about 2 minutes...")
        delay(25_000)
        val back = waitFor(6.0, 8) {
            try {
                if (!link.up("controller")) {
                    link.join(ssid)
                    return@waitFor false
                }
                link.login("controller", ask = false)
                // /tmp is empty after a restart, boot.done is written when Solo-NG has started
                link.run("controller", "[ ! -e /tmp/solo-ng-before ] && [ -e /var/run/solo-openipc-boot.done ]", 15).first == 0
            } catch (e: LinkError) {
                false
            }
        }
        if (!back) throw Stop("Everything is installed, but the controller did not come back on its Wi-Fi. " +
            "Switch it off and on, and look at its screen.")
        if (flies == "solo" && !waitFor(4.0, 8) { link.up("solo") })
            throw Stop("Everything is installed and the controller works, but the Solo has not connected yet. $PAIR")
    }
}

fun last(out: String): String {
    val lines = out.trim().split("\n").map { it.trim() }.filter { it.isNotEmpty() }
    val stop = lines.filter { it.startsWith("STOP") }
    return (stop.ifEmpty { lines.ifEmpty { listOf("no answer") } }).last().replace("STOP: ", "")
}
