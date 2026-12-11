// Link.kt   the app's connection to the controller and the Solo: Android Wi-Fi
// (WifiNetworkSpecifier) and SSH (sshj). The same job as installer/link.py does on Windows.
// Both devices come with the same published factory login; it is tried first and the owner
// is asked only if it was changed. Nothing is stored: no password, no key, no host key.
package com.solong.setup

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiNetworkSpecifier
import android.os.Build
import android.os.PatternMatcher
import kotlinx.coroutines.delay
import kotlinx.coroutines.CompletableDeferred
import net.schmizz.sshj.DefaultConfig
import net.schmizz.sshj.SSHClient
import net.schmizz.keepalive.KeepAliveProvider
import net.schmizz.sshj.transport.verification.PromiscuousVerifier
import net.schmizz.sshj.userauth.UserAuthException
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.util.concurrent.TimeUnit

val HOST = mapOf("controller" to "10.1.1.1", "solo" to "10.1.1.10")
const val FACTORY_WIFI = "sololink"        // printed in 3DR's manual
const val FACTORY_ROOT = "TjSDBkAu"        // 3DR's published root password, the same as Solo Web Utility uses

class LinkError(msg: String) : Exception(msg)

class Link(private val ctx: Context, private val ui: Ui) {
    private val cm = ctx.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager
    private var network: Network? = null
    private var callback: ConnectivityManager.NetworkCallback? = null
    private val clients = HashMap<String, SSHClient>()
    private val known = HashMap<String, String>()
    private var wifiPassword = FACTORY_WIFI

    // ------------------------------------------------------------------ Wi-Fi
    /** Port 22 of a device answers, over the network the app is bound to. */
    fun up(dev: String): Boolean = portOpen(HOST.getValue(dev))

    private fun portOpen(ip: String, port: Int = 22, ms: Int = 2000): Boolean {
        return try {
            val s = network?.socketFactory?.createSocket() ?: Socket()
            s.use { it.connect(InetSocketAddress(ip, port), ms) }
            true
        } catch (e: IOException) {
            false
        }
    }

    /** A Wi-Fi network the phone is already on, where the controller answers. */
    @Suppress("DEPRECATION")
    private fun alreadyOn(): Boolean {
        for (n in cm.allNetworks) {
            val caps = cm.getNetworkCapabilities(n) ?: continue
            if (!caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)) continue
            network = n
            cm.bindProcessToNetwork(n)
            if (up("controller")) return true
        }
        network = null
        cm.bindProcessToNetwork(null)
        return false
    }

    /** Connect to this SoloLink, or let the owner pick one. False if that wasn't possible. */
    suspend fun join(ssid: String? = null, factory: Boolean = false): Boolean {
        closeSsh()
        if (factory) wifiPassword = FACTORY_WIFI
        if (alreadyOn()) return true
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return false
        for (attempt in 0 until 3) {
            when (request(ssid, wifiPassword)) {
                true -> return true
                null -> return false              // the owner cancelled the system dialog
                false -> {
                    if (ssid != null) return false      // waiting for a restart: don't ask
                    val p = ui.askPassword("The controller's Wi-Fi password",
                        "The phone could not join the controller's Wi-Fi with the password '$wifiPassword'. " +
                        "If it was changed, type it here.", wifiPassword) ?: return false
                    wifiPassword = p
                }
            }
        }
        return false
    }

    /** true: joined and the controller answers; false: rejected; null: cancelled. */
    private suspend fun request(ssid: String?, pass: String): Boolean? {
        release()
        val spec = WifiNetworkSpecifier.Builder().apply {
            if (ssid != null) setSsid(ssid) else setSsidPattern(PatternMatcher("SoloLink", PatternMatcher.PATTERN_PREFIX))
            if (pass.length >= 8) setWpa2Passphrase(pass)
        }.build()
        val req = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .setNetworkSpecifier(spec)
            .build()
        val got = CompletableDeferred<Network?>()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(n: Network) { got.complete(n) }
            override fun onUnavailable() { got.complete(null) }
            override fun onLost(n: Network) {
                if (n == network) { network = null; cm.bindProcessToNetwork(null) }
            }
        }
        callback = cb
        ui.say(if (ssid == null) "Pick the controller's Wi-Fi (SoloLink_...) in the window that opens."
               else "Joining $ssid ...")
        cm.requestNetwork(req, cb, 180_000)
        val n = got.await() ?: return if (ssid == null) null else false
        network = n
        cm.bindProcessToNetwork(n)
        repeat(12) {
            if (up("controller")) return true
            delay(2000)
        }
        return false
    }

    private fun release() {
        callback?.let { runCatching { cm.unregisterNetworkCallback(it) } }
        callback = null
        network = null
        cm.bindProcessToNetwork(null)
    }

    // ------------------------------------------------------------------ SSH
    fun password(dev: String) = known[dev] ?: FACTORY_ROOT

    private fun connect(dev: String, pass: String): SSHClient {
        val c = SSHClient(DefaultConfig().apply { keepAliveProvider = KeepAliveProvider.KEEP_ALIVE })
        c.addHostKeyVerifier(PromiscuousVerifier())     // every SoloLink uses the same addresses
        c.connectTimeout = 12_000
        c.timeout = 30_000
        network?.let { c.socketFactory = it.socketFactory }
        c.connect(HOST.getValue(dev))
        try {
            c.authPassword("root", pass)
        } catch (e: Exception) {
            runCatching { c.disconnect() }
            throw e
        }
        c.connection.keepAlive.keepAliveInterval = 15
        return c
    }

    suspend fun login(dev: String, ask: Boolean = true) {
        clients.remove(dev)?.let { runCatching { it.disconnect() } }
        var tries = listOfNotNull(known[dev], FACTORY_ROOT).distinct()
        var asked = 0
        while (true) {
            for (p in tries) {
                for (attempt in 0 until 3) {
                    try {
                        clients[dev] = connect(dev, p)
                        known[dev] = p
                        return
                    } catch (e: UserAuthException) {
                        break
                    } catch (e: IOException) {
                        if (attempt == 2) throw LinkError(e.message ?: e.javaClass.simpleName)
                        delay(2000)
                    }
                }
            }
            if (!ask) throw LinkError("the login was refused")
            val name = if (dev == "solo") "Solo" else dev
            val p = ui.askPassword("The $name's password",
                "The standard password doesn't work on this $name, so it was changed. Type its root (SSH) password." +
                if (asked > 0) "\nThat one was not right." else "", "")
            asked++
            if (p.isNullOrEmpty() || asked > 4) throw Stop("No login on the $dev. Nothing was changed.")
            tries = listOf(p)
        }
    }

    private suspend fun client(dev: String): SSHClient {
        val c = clients[dev]
        if (c == null || !c.isConnected || !c.isAuthenticated) login(dev, ask = false)
        return clients.getValue(dev)
    }

    /** Runs a shell command; stdout and stderr together. */
    suspend fun run(dev: String, cmd: String, timeout: Int = 120, tell: ((String) -> Unit)? = null): Pair<Int, String> {
        val c = client(dev)
        try {
            c.startSession().use { s ->
                val ex = s.exec("( $cmd\n) 2>&1")
                val out = readAll(ex.inputStream, timeout, tell)
                ex.join(10, TimeUnit.SECONDS)
                val rc = ex.exitStatus ?: throw LinkError("connection lost")
                return rc to out.replace("\r", "")
            }
        } catch (e: LinkError) {
            clients.remove(dev)
            throw e
        } catch (e: Exception) {
            clients.remove(dev)
            throw LinkError(e.message ?: e.javaClass.simpleName)
        }
    }

    private fun readAll(inp: InputStream, timeout: Int, tell: ((String) -> Unit)?): String {
        val end = System.currentTimeMillis() + timeout * 1000L
        val buf = ByteArrayOutputStream()
        val part = ByteArray(8192)
        var rest = StringBuilder()
        while (true) {
            if (System.currentTimeMillis() > end) throw LinkError("no answer for $timeout s")
            val n = inp.read(part)
            if (n < 0) break
            buf.write(part, 0, n)
            if (tell != null) {
                rest.append(String(part, 0, n, Charsets.UTF_8))
                var i = rest.indexOf("\n")
                while (i >= 0) {
                    tell(rest.substring(0, i).trimEnd())
                    rest = StringBuilder(rest.substring(i + 1))
                    i = rest.indexOf("\n")
                }
            }
        }
        return buf.toString("UTF-8")
    }

    /** Copies bytes to a file on the device with cat (works with any sshd, no SFTP needed). */
    suspend fun put(dev: String, data: ByteArray, dst: String, progress: ((Double) -> Unit)? = null) {
        val c = client(dev)
        try {
            c.startSession().use { s ->
                val ex = s.exec("cat > '$dst'")
                ex.outputStream.use { o ->
                    var done = 0
                    while (done < data.size) {
                        val n = minOf(32768, data.size - done)
                        o.write(data, done, n)
                        done += n
                        progress?.invoke(done.toDouble() / data.size)
                    }
                    o.flush()
                }
                ex.join(60, TimeUnit.SECONDS)
                if (ex.exitStatus != 0) throw LinkError("copy to $dst failed")
            }
        } catch (e: LinkError) {
            clients.remove(dev); throw e
        } catch (e: Exception) {
            clients.remove(dev); throw LinkError(e.message ?: e.javaClass.simpleName)
        }
    }

    suspend fun get(dev: String, path: String): ByteArray {
        val c = client(dev)
        try {
            c.startSession().use { s ->
                val ex = s.exec("cat '$path'")
                val bytes = ex.inputStream.readBytes()
                ex.join(10, TimeUnit.SECONDS)
                if (ex.exitStatus != 0) throw LinkError("can't read $path")
                return bytes
            }
        } catch (e: LinkError) {
            throw e
        } catch (e: Exception) {
            throw LinkError(e.message ?: e.javaClass.simpleName)
        }
    }

    private fun closeSsh() {
        for (c in clients.values) runCatching { c.disconnect() }
        clients.clear()
    }

    fun close() {
        closeSsh()
        known.clear()
        release()
    }
}
