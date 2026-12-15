package dev.edgeflow

import android.content.Context
import android.net.wifi.WifiManager
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.SocketTimeoutException
import org.json.JSONObject

/** A PC that answered on the local network (see edgeflow/discovery.py). */
data class FoundPc(val address: String, val port: Int, val name: String, val platform: String)

/**
 * Ask the Wi-Fi "who is sharing?" and collect the answers. The PC replies with
 * its name and port only - never the pairing code.
 */
object Discovery {
    const val PORT = 47820

    fun find(ctx: Context, timeoutMs: Int = 1500): List<FoundPc> {
        val wifi = ctx.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
        // Some phones drop broadcast replies unless a multicast lock is held.
        val lock = wifi.createMulticastLock("edgeflow-find").apply { setReferenceCounted(false) }
        val found = LinkedHashMap<String, FoundPc>()
        val sock = DatagramSocket()
        try {
            lock.acquire()
            sock.broadcast = true
            sock.soTimeout = 200
            val query = JSONObject().put("edgeflow", "find").put("v", 1).toString()
                .toByteArray(Charsets.UTF_8)
            for (target in targets(wifi)) {
                runCatching {
                    sock.send(DatagramPacket(query, query.size, InetAddress.getByName(target), PORT))
                }
            }
            val buf = ByteArray(2048)
            val end = System.currentTimeMillis() + timeoutMs
            while (System.currentTimeMillis() < end) {
                val pkt = DatagramPacket(buf, buf.size)
                try {
                    sock.receive(pkt)
                } catch (e: SocketTimeoutException) {
                    continue
                }
                val msg = runCatching {
                    JSONObject(String(pkt.data, 0, pkt.length, Charsets.UTF_8))
                }.getOrNull() ?: continue
                if (msg.optString("edgeflow") != "here") continue
                val addr = pkt.address.hostAddress ?: continue
                val port = msg.optInt("port", 47821)
                found["$addr:$port"] = FoundPc(addr, port, msg.optString("name", addr),
                    msg.optString("platform", ""))
            }
        } finally {
            sock.close()
            runCatching { lock.release() }
        }
        return found.values.sortedBy { it.name.lowercase() }
    }

    /** The limited broadcast plus this Wi-Fi's own broadcast address. */
    @Suppress("DEPRECATION")
    private fun targets(wifi: WifiManager): List<String> {
        val out = mutableListOf("255.255.255.255")
        val dhcp = wifi.dhcpInfo ?: return out
        if (dhcp.ipAddress != 0 && dhcp.netmask != 0) {
            val bcast = (dhcp.ipAddress and dhcp.netmask) or dhcp.netmask.inv()
            out += "%d.%d.%d.%d".format(bcast and 0xFF, (bcast shr 8) and 0xFF,
                (bcast shr 16) and 0xFF, (bcast ushr 24) and 0xFF)
        }
        return out
    }
}
