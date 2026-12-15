package com.opensolo.solongsetup;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

/**
 * The running setup and everything the screen shows. It lives as long as the app, so the screen
 * can be turned or opened again at any time. android_main.py calls the public methods from its
 * own thread; MainActivity reads the fields when changed() has told it to.
 */
public final class Setup {
    static final int START = 0, RUNNING = 1, DONE = 2, FAILED = 3, LOADING = 4;
    private static Setup one;

    volatile int state = LOADING, step = -1;
    volatile String text = "Getting ready...", notice = "", what = "";
    volatile float part = -1;
    volatile boolean busy;
    volatile String askTitle, askText;
    volatile String[] askLabels;          // null: a password
    volatile String termTitle, termHelp, termText = "";      // the camera's SSH window; termTitle null: closed
    volatile boolean termSecret;          // it asks for a password now
    final StringBuilder log = new StringBuilder();
    final Wifi wifi;
    Runnable changed;

    private static final Object STOP = new Object();
    private final Context app;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final LinkedBlockingQueue<Object> answers = new LinkedBlockingQueue<>();
    private final LinkedBlockingQueue<String> keys = new LinkedBlockingQueue<>();
    private volatile boolean termStop;

    static synchronized Setup get(Context c) {
        if (one == null) one = new Setup(c.getApplicationContext());
        return one;
    }

    private Setup(Context app) {
        this.app = app;
        wifi = new Wifi(app, this);
        new Thread(this::load, "load").start();
    }

    void changed() {
        main.post(() -> { if (changed != null) changed.run(); });
    }

    // ------------------------------------------------------------------ start
    private void load() {
        try {
            File files = unpack();
            if (!Python.isStarted()) Python.start(new AndroidPlatform(app));
            PyObject m = Python.getInstance().getModule("android_main");
            m.callAttr("start", files.getPath());
            text = m.callAttr("intro").toString();
            state = START;
        } catch (Throwable e) {
            log(Log.getStackTraceString(e));
            text = e instanceof IOException ? "The files could not be unpacked (" + e.getMessage()
                    + "). Solo-NG Setup needs 250 MB of free space." : "This phone can't run Solo-NG Setup: " + e;
            step = -2;                    // nothing to try again
            state = FAILED;
        }
        changed();
    }

    /** files.zip from the app, once; the steps need them as normal files. */
    private File unpack() throws IOException {
        File dir = new File(app.getNoBackupFilesDir(), "files-" + BuildConfig.VERSION_CODE), ok = new File(dir, ".ok");
        if (ok.exists()) return dir;
        File[] old = app.getNoBackupFilesDir().listFiles();
        if (old != null) for (File f : old) if (f.getName().startsWith("files-")) delete(f);
        String root = dir.getCanonicalPath() + File.separator;
        byte[] buf = new byte[1 << 16];
        try (InputStream in = app.getAssets().open("files.zip"); ZipInputStream zip = new ZipInputStream(in)) {
            for (ZipEntry e; (e = zip.getNextEntry()) != null; ) {
                File f = new File(dir, e.getName());
                if (!f.getCanonicalPath().startsWith(root)) throw new IOException(e.getName());
                if (e.isDirectory()) continue;
                File up = f.getParentFile();
                if (!up.isDirectory() && !up.mkdirs()) throw new IOException("no folder " + up);
                try (OutputStream out = new FileOutputStream(f)) {
                    for (int n; (n = zip.read(buf)) > 0; ) out.write(buf, 0, n);
                }
            }
        }
        if (!ok.createNewFile()) throw new IOException("no mark");
        return dir;
    }

    private static void delete(File f) {
        File[] in = f.listFiles();
        if (in != null) for (File x : in) delete(x);
        //noinspection ResultOfMethodCallIgnored
        f.delete();
    }

    void run(String testHost) {
        if (state == RUNNING || state == LOADING) return;
        state = RUNNING;
        step = 0;
        part = -1;
        text = "Looking for the controller...";
        what = notice = "";
        answers.clear();
        wifi.again();
        changed();
        new Thread(() -> {
            try {
                Python.getInstance().getModule("android_main").callAttr("run", this, wifi, testHost);
            } catch (Throwable e) {
                log(Log.getStackTraceString(e));
                end(false, "Something unexpected happened. Leave everything switched on and tap Try again.");
            }
        }, "setup").start();
    }

    // ------------------------------------------------------------------ from android_main.py
    public void step(int n) { step = n; part = -1; what = ""; changed(); }

    public void say(String s) { text = s; log(s); }

    public void notice(String s) { notice = s; changed(); }

    public void progress(double p, String s) { part = (float) p; what = s; changed(); }

    public void busy(boolean on) { busy = on; changed(); }

    public void log(String s) {
        if (BuildConfig.DEBUG) for (String l : s.split("\n")) Log.i("solo-ng", l);
        synchronized (log) { log.append(s).append('\n'); }
        changed();
    }

    public int ask(String title, String text, String labels) {
        Object a = waitFor(title, text, labels.split("\n"));
        return a instanceof Integer ? (Integer) a : -1;
    }

    public String askPassword(String title, String text) {
        Object a = waitFor(title, text, null);
        return a instanceof String ? (String) a : null;
    }

    public void terminalOpen(String title, String help) {
        keys.clear();
        termStop = termSecret = false;
        termText = "";
        termHelp = help;
        termTitle = title;
        changed();
    }

    public void terminalText(String s, boolean secret) { termText = s; termSecret = secret; changed(); }

    /** What was typed since the last call, or null. Never logged: it can be the camera's password. */
    public String terminalKeys() { return keys.poll(); }

    public boolean terminalStopped() { return termStop; }

    public void terminalClose() { termTitle = null; termText = ""; keys.clear(); changed(); }

    void type(String s) { keys.offer(s); }

    void stopTerminal() { termStop = true; }

    public void end(boolean ok, String s) {
        busy = false;
        text = s;
        notice = "";
        wifi.wanted = false;
        termTitle = null;
        if (ok) step = 6;
        state = ok ? DONE : FAILED;
        if (BuildConfig.DEBUG) Log.i("solo-ng", "END " + (ok ? "done" : "failed") + ": " + s.replace('\n', ' '));
        changed();
    }

    // ------------------------------------------------------------------ questions
    private Object waitFor(String title, String text, String[] labels) {
        answers.clear();
        askText = text;
        askLabels = labels;
        askTitle = title;
        changed();
        try {
            return answers.take();
        } catch (InterruptedException e) {
            return STOP;
        }
    }

    /** Integer: that button, String: the password, null: Stop. */
    void answer(Object a) {
        askTitle = null;
        answers.offer(a == null ? STOP : a);
        changed();
    }
}
