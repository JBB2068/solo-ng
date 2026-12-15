package com.opensolo.solongsetup;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.text.InputType;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

/** The only screen; it draws what Setup holds. */
public class MainActivity extends Activity {
    private static final int GREEN = Color.rgb(0x3f, 0x8a, 0), INK = Color.rgb(0x1c, 0x1f, 0x1a),
            GREY = Color.rgb(0x6b, 0x70, 0x66), RED = Color.rgb(0xb3, 0x26, 0x1e), NOTE = Color.rgb(0xff, 0xf4, 0xd6);
    // engine.STEPS
    private static final String[] STEPS = {"Connect to the controller", "Look for the Solo", "Open Solo 4",
            "Install on the controller", "Tidy up the Solo", "Restart and check", "Flash the camera"};

    private Setup setup;
    private TextView text, notice, what, log, term;
    private ScrollView termScroll;
    private EditText termLine;
    private final TextView[] steps = new TextView[STEPS.length];
    private LinearLayout stepBox, panel, wifi, termBox;
    private ProgressBar bar;
    private Button go, details, copy;
    private String shown;                 // the question on the screen
    private int logged;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        setup = Setup.get(this);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setPadding(dp(20), dp(20), dp(20), dp(24));
        page.addView(label("Solo-NG Setup", 26, INK, true));
        stepBox = column(page, 10);
        for (int i = 0; i < STEPS.length; i++) stepBox.addView(steps[i] = label("", 16, GREY, false));
        page.addView(text = label("", 17, INK, false));
        text.setPadding(0, dp(14), 0, dp(8));
        page.addView(notice = label("", 16, INK, true));
        notice.setBackgroundColor(NOTE);
        notice.setPadding(dp(12), dp(10), dp(12), dp(10));
        panel = column(page, 8);
        termBox = column(page, 8);
        wifi = column(page, 8);
        if (Wifi.canAsk()) wifi.addView(button("Connect", true, v -> {
            setup.wifi.wanted = false;
            setup.wifi.again();
            draw();
        }));
        wifi.addView(button("Wi-Fi settings", false, v -> startActivity(new Intent(Settings.ACTION_WIFI_SETTINGS))));
        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(1000);
        page.addView(bar);
        page.addView(what = label("", 14, GREY, false));
        page.addView(go = button("Install", true, v -> {
            if (setup.state == Setup.DONE) finishAndRemoveTask();
            else setup.run(testHost());
        }));
        page.addView(details = button("Details", false, v -> {
            show(log, log.getVisibility() != View.VISIBLE);
            draw();
        }));
        page.addView(copy = button("Copy details", false, v -> {
            String all;
            synchronized (setup.log) { all = setup.log.toString(); }
            getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("Solo-NG Setup",
                    "Solo-NG Setup " + BuildConfig.VERSION_NAME + " (Android " + Build.VERSION.RELEASE + ")\n" + all));
            Toast.makeText(this, "Copied", Toast.LENGTH_SHORT).show();
        }));
        page.addView(log = label("", 12, INK, false));
        log.setTypeface(Typeface.MONOSPACE);
        log.setTextIsSelectable(true);
        show(log, false);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(page);
        setContentView(scroll);
    }

    /** Test version only: where fake-devices.py runs. The published app never reads this. */
    private String testHost() {
        String h = BuildConfig.DEBUG ? getIntent().getStringExtra("test_host") : null;
        return h == null ? "" : h;
    }

    @Override
    protected void onStart() {
        super.onStart();
        setup.changed = this::draw;
        draw();
    }

    @Override
    protected void onStop() {
        setup.changed = null;
        super.onStop();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (setup.state == Setup.RUNNING) {
            Toast.makeText(this, "The setup is running. Keep this screen open.", Toast.LENGTH_LONG).show();
            return;
        }
        super.onBackPressed();
    }

    // ------------------------------------------------------------------ drawing
    private void draw() {
        boolean running = setup.state == Setup.RUNNING, asking = setup.askTitle != null && running,
                terminal = setup.termTitle != null && running;
        if (running) getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        int n = setup.step;
        show(stepBox, n >= 0);
        for (int i = 0; i < STEPS.length; i++) {
            set(steps[i], (i < n ? "✓  " : i == n ? "●  " : "○  ") + STEPS[i]);
            steps[i].setTextColor(i < n ? GREEN : i == n ? INK : GREY);
            steps[i].setTypeface(null, i == n ? Typeface.BOLD : Typeface.NORMAL);
        }
        set(text, setup.text);
        text.setTextColor(setup.state == Setup.FAILED ? RED : INK);
        String note = setup.busy && setup.notice.isEmpty()
                ? "Keep this screen open and leave everything switched on." : setup.notice;
        show(notice, running && !note.isEmpty());
        set(notice, note);
        question(asking);
        terminal(terminal);
        show(wifi, running && !asking && !terminal && setup.wifi.wanted);
        boolean working = (running && !asking && !terminal) || setup.state == Setup.LOADING;
        float part = setup.part;
        show(bar, working);
        show(what, working && !setup.what.isEmpty());
        bar.setIndeterminate(part < 0);
        if (part >= 0) bar.setProgress((int) (part * 1000));
        set(what, part >= 0 ? setup.what + "  " + (int) (part * 100) + " %" : setup.what);
        show(go, setup.state == Setup.START || setup.state == Setup.DONE || (setup.state == Setup.FAILED && n != -2));
        set(go, setup.state == Setup.DONE ? "Close" : setup.state == Setup.FAILED ? "Try again" : "Install");
        synchronized (setup.log) {
            show(details, setup.log.length() > 0);
            if (log.getVisibility() == View.VISIBLE && setup.log.length() != logged) {
                logged = setup.log.length();
                log.setText(setup.log.substring(Math.max(0, logged - 20000)));
            }
        }
        show(copy, log.getVisibility() == View.VISIBLE);
    }

    private void question(boolean asking) {
        String key = asking ? setup.askTitle + setup.askText : null;
        if (key == null ? shown == null : key.equals(shown)) return;
        shown = key;
        panel.removeAllViews();
        show(panel, asking);
        if (!asking) return;
        panel.addView(label(setup.askTitle, 19, INK, true));
        TextView t = label(setup.askText, 16, INK, false);
        t.setPadding(0, dp(6), 0, dp(6));
        panel.addView(t);
        String[] labels = setup.askLabels;
        if (labels == null) {
            EditText e = new EditText(this);
            e.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
            panel.addView(e);
            panel.addView(button("OK", true, v -> setup.answer(e.getText().toString())));
        } else for (int i = 0; i < labels.length; i++) {
            int n = i;
            panel.addView(button(labels[i], true, v -> setup.answer(n)));
        }
        panel.addView(button("Stop", false, v -> setup.answer(null)));
    }

    /** The camera's SSH window: its text, and a line to type that goes to the camera. */
    private void terminal(boolean on) {
        show(termBox, on);
        if (!on) {
            termBox.removeAllViews();
            term = null;
            return;
        }
        if (term == null) {
            termBox.removeAllViews();
            termBox.addView(label(setup.termTitle, 19, INK, true));
            TextView help = label(setup.termHelp, 16, INK, false);
            help.setPadding(0, dp(6), 0, dp(8));
            termBox.addView(help);
            term = label("", 12, Color.rgb(0xe8, 0xec, 0xe4), false);
            term.setTypeface(Typeface.MONOSPACE);
            term.setPadding(dp(8), dp(8), dp(8), dp(8));
            termScroll = new ScrollView(this);
            termScroll.setBackgroundColor(Color.rgb(0x10, 0x14, 0x10));
            termScroll.addView(term);
            termScroll.setOnTouchListener((v, e) -> {        // scroll this, not the page around it
                v.getParent().requestDisallowInterceptTouchEvent(e.getAction() != MotionEvent.ACTION_UP);
                return false;
            });
            termBox.addView(termScroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, dp(280)));
            termLine = new EditText(this);
            termLine.setSingleLine(true);
            termLine.setImeOptions(EditorInfo.IME_ACTION_SEND | EditorInfo.IME_FLAG_NO_EXTRACT_UI);
            termLine.setOnEditorActionListener((v, id, e) -> {
                if (e == null || e.getAction() == android.view.KeyEvent.ACTION_DOWN) sendLine();
                return true;
            });
            termLine.setTag(null);
            LinearLayout row = new LinearLayout(this);            // next to each other: the keyboard covers what is below
            row.addView(termLine, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1));
            row.addView(button("Send", true, v -> sendLine()));
            termBox.addView(row);
            termBox.addView(button("Stop", false, v -> setup.stopTerminal()));
        }
        Boolean secret = setup.termSecret;
        if (!secret.equals(termLine.getTag())) {             // hidden while the camera asks for a password
            termLine.setTag(secret);
            termLine.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_PASSWORD
                    : InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
            termLine.setHint(secret ? "Type the password here" : "Type here");
        }
        if (!setup.termText.contentEquals(term.getText())) {
            term.setText(setup.termText);
            ScrollView s = termScroll;
            s.post(() -> s.scrollTo(0, term == null ? 0 : term.getHeight()));
        }
    }

    private void sendLine() {
        setup.type(termLine.getText() + "\r");
        termLine.setText("");
    }

    private static void set(TextView v, String s) { if (!s.contentEquals(v.getText())) v.setText(s); }

    private static void show(View v, boolean on) { v.setVisibility(on ? View.VISIBLE : View.GONE); }

    private int dp(int n) { return Math.round(n * getResources().getDisplayMetrics().density); }

    private LinearLayout column(LinearLayout page, int top) {
        LinearLayout l = new LinearLayout(this);
        l.setOrientation(LinearLayout.VERTICAL);
        l.setPadding(0, dp(top), 0, 0);
        page.addView(l);
        return l;
    }

    private TextView label(String s, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setLineSpacing(0, 1.15f);
        if (bold) t.setTypeface(null, Typeface.BOLD);
        return t;
    }

    private Button button(String s, boolean main, View.OnClickListener l) {
        Button b = new Button(this);
        b.setText(s);
        b.setAllCaps(false);
        b.setTextSize(17);
        b.setTextColor(main ? Color.WHITE : INK);
        b.setBackgroundTintList(ColorStateList.valueOf(main ? GREEN : Color.rgb(0xe6, 0xe8, 0xe3)));
        b.setOnClickListener(l);
        b.setMinHeight(dp(52));
        return b;
    }
}
