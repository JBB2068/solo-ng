package com.opensolo.solongsetup;

import android.content.Context;
import android.net.ConnectivityManager;
import android.net.LinkAddress;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.wifi.WifiNetworkSpecifier;
import android.os.Build;
import android.os.PatternMatcher;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/**
 * Connects the phone to the controller's Wi-Fi and sends this app's traffic there, although it has
 * no internet. Android 10 and later show their own "choose a device" window for that; before, and
 * when the owner changed the Wi-Fi password, the phone is connected in the Wi-Fi settings.
 */
public final class Wifi {
    private static final String FACTORY = "sololink";     // 3DR's standard password, see installer/link.py
    private final ConnectivityManager cm;
    private final Setup setup;
    private ConnectivityManager.NetworkCallback asked;
    private volatile boolean declined;
    volatile boolean wanted;              // show the Connect and Wi-Fi settings buttons

    Wifi(Context c, Setup setup) {
        cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
        this.setup = setup;
    }

    static boolean canAsk() { return Build.VERSION.SDK_INT >= 29; }

    /** The owner tapped Connect (or Install): Android's window may come up once more. */
    void again() { declined = false; }

    /** From android_main.py: use the SoloLink the phone is on, or ask for it. False if neither works. */
    public boolean join(String ssid) {
        if (use(find())) return show(false, true);
        if (!canAsk() || declined) return show(true, false);
        declined = true;                  // not again and again by itself
        boolean ok = ask(ssid) && use(find());
        if (ok) declined = false;
        return show(!ok, ok);
    }

    private boolean show(boolean buttons, boolean result) {
        if (wanted != buttons) {
            wanted = buttons;
            setup.changed();
        }
        return result;
    }

    private boolean ask(String ssid) {
        if (Build.VERSION.SDK_INT < 29) return false;
        release();
        WifiNetworkSpecifier.Builder b = new WifiNetworkSpecifier.Builder().setWpa2Passphrase(FACTORY);
        if (ssid.isEmpty()) b.setSsidPattern(new PatternMatcher("SoloLink", PatternMatcher.PATTERN_PREFIX));
        else b.setSsid(ssid);
        NetworkRequest r = new NetworkRequest.Builder()
                .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .setNetworkSpecifier(b.build()).build();
        CountDownLatch ready = new CountDownLatch(1);
        boolean[] ok = {false};
        asked = new ConnectivityManager.NetworkCallback() {
            @Override
            public void onLinkPropertiesChanged(Network n, LinkProperties p) {
                if (solo(p)) {            // it has its address now
                    ok[0] = true;
                    ready.countDown();
                }
            }

            @Override
            public void onUnavailable() { ready.countDown(); }
        };
        try {
            cm.requestNetwork(r, asked, 120_000);
            //noinspection ResultOfMethodCallIgnored
            ready.await(125, TimeUnit.SECONDS);
        } catch (InterruptedException | RuntimeException e) {
            setup.log("Wi-Fi: " + e);
        }
        if (!ok[0]) release();
        return ok[0];
    }

    private static boolean solo(LinkProperties p) {
        if (p != null) for (LinkAddress a : p.getLinkAddresses()) {
            String ip = a.getAddress().getHostAddress();
            if (ip != null && ip.startsWith("10.1.1.")) return true;
        }
        return false;
    }

    @SuppressWarnings("deprecation")
    private Network find() {
        for (Network n : cm.getAllNetworks()) {
            NetworkCapabilities c = cm.getNetworkCapabilities(n);
            if (c != null && c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) && solo(cm.getLinkProperties(n))) return n;
        }
        return null;
    }

    private boolean use(Network n) { return n != null && cm.bindProcessToNetwork(n); }

    /** Back to the phone's own network. */
    public void release() {
        cm.bindProcessToNetwork(null);
        if (asked != null) {
            try {
                cm.unregisterNetworkCallback(asked);
            } catch (IllegalArgumentException ignored) {
                // gone already
            }
            asked = null;
        }
    }
}
