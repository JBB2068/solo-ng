/*
 * hdmi_osd - telemetry overlay for the 3DR Solo controller's HDMI output.
 *
 * Runs beside the stock hdmiout (which is NOT modified). It draws a small set of
 * semi-transparent panels into an i.MX6 framebuffer plane; the IPU blends that
 * plane over the decoded video at scan-out, so the video path gets no extra work.
 *
 * Telemetry: MAVLink copied passively from the loopback flow telem_ctrl already
 * sends to the tlog process (127.0.0.1:14583), using a packet socket with a BPF
 * filter, so no stock program or config changes. Optional extras (SIYI recording
 * state/resolution, messages) arrive as "key=value;..." UDP text from SoloWebUtility2.
 *
 * Safety: nice(10), CPU guard, off switch file, idle while HDMI is unplugged, and
 * the plane is cleared on exit.
 *
 * Build: see Makefile. Licence: GPLv3 (same as OpenSolo).
 *
 * Solo-NG: this is SoloWebUtility2's hdmi_osd v0.7 with additions for the
 * WFB-NG ground station (start-video.sh runs it in Solo-NG mode):
 *   --udp 14650 --sniff-port 0   MAVLink from rc_bridge.py instead of telem_ctrl
 *   --wfb-log FILE    video link panel (RSSI, FEC, lost) from wfb_rx -l output
 *   --splash FILE     raw RGB565 fb0 image shown (under the panels) while the
 *                     VPU decodes nothing; colour key + opacity while it does
 *   --settings openipc.conf      also reads the OSD_* keys (see load_settings)
 *   --demo            moving sample values (previews, bench test)
 * plus selectable distance / speed units, battery type (OSD_BATT_TYPE), and the on-screen settings
 * menu: bin/menu.py sends "MENU" text on the extras port, drawn as a centred
 * panel over everything else (see menu_feed; docs/hdmi-menu.md).
 *   --menu-file FILE  draw this menu message (previews)
 */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <signal.h>
#include <time.h>
#include <unistd.h>
#include <fcntl.h>
#include <poll.h>
#include <syslog.h>
#include <stdarg.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <net/if.h>
#include <linux/fb.h>
#include <linux/filter.h>
#include <linux/if_packet.h>
#include <linux/if_ether.h>

#include "font_atlas.h"

/* ------------------------------------------------------------------ config */

#define W 1280
#define H 720

static const char *opt_fb = NULL;           /* framebuffer device, NULL = none */
static const char *opt_alpha = "pixel";     /* pixel | key | none */
static int opt_global_alpha = 255;          /* used with key mode */
static int opt_key_bg[3] = {70, 78, 94};    /* key mode: what see-through panel areas are mixed with */
static int opt_sniff_port = 14583;          /* tlog destination port on lo, 0 = off */
static int opt_udp_port = 0;                /* plain UDP MAVLink input (testing), 0 = off */
static int opt_extras_port = 14591;         /* SoloWebUtility2 extras, 0 = off */
static const char *opt_ppm = NULL;          /* write composited preview frames here */
static const char *opt_bg = NULL;           /* background P6 PPM for previews */
static const char *opt_disable_file = "/log/hdmi_osd.disable";
static const char *opt_settings = "/log/hdmi_osd/settings.conf"; /* live settings from SoloWebUtility2 */
static int set_enabled = 1;                 /* settings.conf enabled= */
static int set_messages = 1;                /* settings.conf messages= (autopilot messages bar) */
static int set_msg_secs = 8;                /* settings.conf msg_secs= (how long a message stays) */
static int set_link = 1;                    /* OSD_LINK: the Solo's Wi-Fi link panel (stock Solo mode) */
static const char *opt_cable = "/sys/devices/soc0/soc.1/20e0000.hdmi_video/cable_state";
static int opt_imperial = 0;
/* units: distance/altitude/climb in feet; speed 0 m/s, 1 km/h, 2 mph, 3 kn.
   -1 = follow opt_imperial (metric: m, m/s; imperial: ft, mph) */
static int opt_dist_ft = -1, opt_speed_u = -1;
static int opt_batt_type = 0;               /* OSD_BATT_TYPE: 0 auto (flight controller), 1 lipo, 2 liion */
static int opt_batt_cells = 0;              /* OSD_BATT_CELLS: 0 = from the voltage */
static int opt_nopanel = 0;                 /* OSD_BG=none: text only, no panels */
static const char *opt_wfb_log = NULL;      /* Solo-NG: wfb_rx -l log for the link panel */
static const char *opt_splash = NULL;       /* Solo-NG: raw RGB565 image shown while no video */
static int opt_hold = 0;                    /* Solo lost: keep the last picture and values, marked as old */
static const char *opt_irq_file = "/proc/interrupts";
static double video_lost = 0;               /* opt_hold: since when no new picture came (0 = it runs) */
static int opt_demo = 0;
static int opt_hz = 5;
static int opt_cpu_limit = 10;              /* percent of one core */
static int opt_once = 0;                    /* render one frame and exit (tests) */
static int opt_test_pattern = 0;
static int opt_reassert = 5;                /* seconds between alpha-mode re-applies */
static int opt_verbose = 0;
static const char *opt_menu_file = NULL;    /* previews: a menu message to draw */

/* ------------------------------------------------------------------ utils */

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

static void logmsg(int pri, const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vsyslog(pri, fmt, ap);
    va_end(ap);
    if (opt_verbose) {
        va_start(ap, fmt);
        vfprintf(stderr, fmt, ap);
        fputc('\n', stderr);
        va_end(ap);
    }
}

static float clampf(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }

/* ------------------------------------------------------------------ telemetry state */

typedef struct {
    double t_hb, t_sys, t_gps, t_pos, t_hud, t_home, t_extra;
    uint32_t custom_mode; uint8_t base_mode, vtype;
    float volt, amps; int batt_pct;
    int fix, sats; float hdop;
    int32_t lat, lon; float rel_alt; uint16_t hdg_cd;
    float airspeed, groundspeed, climb; int heading;
    int have_home; int32_t home_lat, home_lon;
    int was_armed;
    /* extras */
    int rec; char res[16]; int rec_secs; double rec_start; char msg[64];
    double t_own_cam;                      /* camera state from this controller's own programs */
    /* newest autopilot STATUSTEXT */
    char stxt[51]; int stxt_sev; double t_stxt;
    /* Solo-NG: video link from the wfb_rx log */
    int rssi, have_rssi, fec, lost; double t_link;
    char fecr[16]; double t_fecr;          /* camera video FEC k/n (bin/fec_ctl.py extras "fecr=") */
    /* stock Solo mode: the controller's Wi-Fi link to the Solo (bin/stock_menu.py extras
       "wifi=signal,rate,retry,lost" or "wifi=none") */
    int wsig, wrate, wretry, wlost, wnone; double t_wifi;
} state_t;

static state_t st;

static int armed(void) { return (st.base_mode & 0x80) != 0; }

static const char *mode_name(uint32_t m)
{
    if (st.vtype == 1) { /* MAV_TYPE_FIXED_WING (ArduPlane) */
        static const char *pn[] = {"MANUAL","CIRCLE","STABILIZE","TRAINING","ACRO","FBWA","FBWB","CRUISE",
            "AUTOTUNE","?","AUTO","RTL","LOITER","TAKEOFF","AVOID ADSB","GUIDED","INIT",
            "QSTABILIZE","QHOVER","QLOITER","QLAND","QRTL","QAUTOTUNE","QACRO","THERMAL"};
        return m < sizeof(pn) / sizeof(pn[0]) ? pn[m] : "MODE ?";
    }
    static const char *n[] = {"STABILIZE","ACRO","ALT HOLD","AUTO","GUIDED","LOITER","RTL","CIRCLE","?",
        "LAND","?","DRIFT","?","SPORT","FLIP","AUTOTUNE","POSHOLD","BRAKE","THROW","AVOID ADSB",
        "GUIDED NOGPS","SMART RTL","FLOWHOLD","FOLLOW","ZIGZAG","SYSTEM ID","AUTOROTATE","AUTO RTL","TURTLE"};
    return m < sizeof(n) / sizeof(n[0]) ? n[m] : "MODE ?";
}

static int mode_is_warning(uint32_t m)
{
    if (st.vtype == 1) return m == 11 || m == 14 || m == 20 || m == 21;
    return m == 6 || m == 9 || m == 21 || m == 27 || m == 17;
}

/* ------------------------------------------------------------------ MAVLink parser (v1 + v2) */

static uint8_t crc_extra(uint32_t id, int *len)
{
    switch (id) {
    case 0:   *len = 9;  return 50;
    case 1:   *len = 31; return 124;
    case 24:  *len = 30; return 24;
    case 33:  *len = 28; return 104;
    case 74:  *len = 20; return 20;
    case 251: *len = 18; return 170;
    case 242: *len = 52; return 104;
    case 253: *len = 51; return 83;
    default:  return 0;
    }
}

static void crc_acc(uint8_t b, uint16_t *crc)
{
    uint8_t t = b ^ (uint8_t)(*crc & 0xff);
    t ^= (t << 4);
    *crc = (*crc >> 8) ^ (t << 8) ^ (t << 3) ^ (t >> 4);
}

static int16_t  rd16s(const uint8_t *p) { return (int16_t)(p[0] | p[1] << 8); }
static uint16_t rd16(const uint8_t *p)  { return (uint16_t)(p[0] | p[1] << 8); }
static int32_t  rd32s(const uint8_t *p) { return (int32_t)(p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24); }
static uint32_t rd32(const uint8_t *p)  { return (uint32_t)rd32s(p); }
static float    rdf(const uint8_t *p)   { uint32_t u = rd32(p); float f; memcpy(&f, &u, 4); return f; }

static void handle_msg(uint32_t id, uint8_t sys, uint8_t comp, const uint8_t *p)
{
    double t = now_s();
    (void)sys;
    if (comp != 1) return;                 /* autopilot only */
    switch (id) {
    case 0:
        if (p[4] == 6 || p[5] == 8) return; /* GCS or non-autopilot heartbeat */
        st.custom_mode = rd32(p); st.vtype = p[4]; st.base_mode = p[6]; st.t_hb = t;
        /* ArduCopter sets home where it arms. HOME_POSITION isn't always streamed to the
           controller, so latch it here too (a HOME_POSITION from the Cube always wins). */
        if (armed() && !st.was_armed && st.have_home != 1 && st.fix >= 3 && t - st.t_pos < 2) {
            st.home_lat = st.lat; st.home_lon = st.lon; st.have_home = 2; st.t_home = t;
        }
        st.was_armed = armed();
        break;
    case 1:
        st.volt = rd16(p + 14) / 1000.0f;
        st.amps = rd16s(p + 16) / 100.0f;
        st.batt_pct = (int8_t)p[30];
        st.t_sys = t;
        break;
    case 24:
        st.fix = p[28]; st.sats = p[29];
        { uint16_t eph = rd16(p + 20); st.hdop = (eph && eph != 65535) ? eph / 100.0f : -1.0f; }
        st.t_gps = t;
        break;
    case 33:
        st.lat = rd32s(p + 4); st.lon = rd32s(p + 8);
        st.rel_alt = rd32s(p + 16) / 1000.0f; st.hdg_cd = rd16(p + 26); st.t_pos = t;
        /* before arming, ArduCopter puts home at the first good fix: do the same until told */
        if (!st.have_home && st.fix >= 3 && st.sats >= 6 && t - st.t_gps < 2 && (st.lat || st.lon)) {
            st.home_lat = st.lat; st.home_lon = st.lon; st.have_home = 3; st.t_home = t;
        }
        break;
    case 74:
        st.airspeed = rdf(p); st.groundspeed = rdf(p + 4); st.climb = rdf(p + 12);
        st.heading = rd16s(p + 16); st.t_hud = t;
        break;
    case 253: {   /* STATUSTEXT: the newest autopilot message goes on the messages bar */
        char txt[51];
        memcpy(txt, p + 1, 50); txt[50] = 0;
        for (char *c = txt; *c; c++) if ((unsigned char)*c < 32 || (unsigned char)*c > 126) *c = ' ';
        int len = (int)strlen(txt);
        while (len && txt[len - 1] == ' ') txt[--len] = 0;
        if (!len || p[0] > 6) break;                   /* empty or DEBUG */
        if (!strcmp(txt, st.stxt) && t - st.t_stxt < 2) break;   /* same line sent twice */
        memcpy(st.stxt, txt, sizeof txt); st.stxt_sev = p[0]; st.t_stxt = t;
        break;
    }
    case 242:
        st.home_lat = rd32s(p); st.home_lon = rd32s(p + 4); st.have_home = 1; st.t_home = t;
        break;
    }
}

typedef struct { uint8_t buf[300]; int n; } mavparser_t;
static mavparser_t mp;

static void mav_feed(const uint8_t *d, int len)
{
    for (int i = 0; i < len; i++) {
        uint8_t c = d[i];
        if (mp.n == 0 && c != 0xFE && c != 0xFD) continue;
        mp.buf[mp.n++] = c;
        int v2 = mp.buf[0] == 0xFD;
        int hdr = v2 ? 10 : 6;
        if (mp.n < 2) continue;
        int plen = mp.buf[1];
        int total = hdr + plen + 2 + ((v2 && mp.n > 2 && (mp.buf[2] & 1)) ? 13 : 0);
        if (mp.n < total) continue;
        uint32_t id = v2 ? (mp.buf[7] | mp.buf[8] << 8 | mp.buf[9] << 16) : mp.buf[5];
        uint8_t sys = v2 ? mp.buf[5] : mp.buf[3], comp = v2 ? mp.buf[6] : mp.buf[4];
        int want = 0;
        uint8_t ex = crc_extra(id, &want);
        if (want) {
            uint16_t crc = 0xffff;
            for (int k = 1; k < hdr + plen; k++) crc_acc(mp.buf[k], &crc);
            crc_acc(ex, &crc);
            if (rd16(mp.buf + hdr + plen) == crc) {
                uint8_t pl[64] = {0};    /* v2 trims trailing zeros: pad back */
                memcpy(pl, mp.buf + hdr, plen < want ? plen : want);
                handle_msg(id, sys, comp, pl);
            } else if (opt_verbose > 1) {
                fprintf(stderr, "crc mismatch id %u\n", id);
            }
        }
        mp.n = 0;
    }
}

/* ------------------------------------------------------------------ settings menu
   bin/menu.py (Solo-NG) sends the whole visible menu as one UDP text datagram on the
   extras port, on every change and once a second while it is open:
     MENU
     T<tab>title<tab>right-hand text (e.g. "3/9")
     R<tab>flags<tab>label<tab>value          one per visible row, up to MENU_ROWS
     H<tab>hint line                          (bottom, dim)
     S<tab>status text<tab>g|w|b              (optional: good / warning / bad colour)
   Row flags: s selected, e value changes with the stick (arrows when selected),
   a opens a submenu or runs an action (chevron), d dimmed (read-only / unavailable),
   c changed and not saved yet (amber value), u / v more rows above / below.
   "MENU" alone (or "MENU\nOFF") hides it. The menu also hides by itself when no
   message came for MENU_TIMEOUT s, so a dead menu.py never leaves it on screen. */
#define MENU_ROWS 11
#define MENU_TIMEOUT 3.0
typedef struct { char flags[8], label[48], value[40]; } menu_row_t;
typedef struct {
    double t;                 /* last message, 0 = hidden */
    char title[48], right[24], hint[96], status[80]; char scol;
    int n; menu_row_t row[MENU_ROWS];
} menu_t;
static menu_t mn, mn_drawn;   /* to show; as it was last drawn */
static int menu_dirty;        /* a new menu message: redraw now */
static int menu_alpha;        /* menu on screen: plane opacity raised to MENU_ALPHA (key mode) */
#define MENU_ALPHA 235

static void menu_feed(char *s)
{
    char *save = NULL;
    int first = 1;
    memset(&mn, 0, sizeof mn);
    for (char *ln = strtok_r(s, "\n", &save); ln; ln = strtok_r(NULL, "\n", &save)) {
        if (first) { first = 0; continue; }            /* "MENU" */
        char *f[4] = {ln, NULL, NULL, NULL};
        for (int k = 1; k < 4; k++) { char *tb = f[k - 1] ? strchr(f[k - 1], '\t') : NULL; if (tb) { *tb = 0; f[k] = tb + 1; } }
        if (!strcmp(f[0], "OFF")) { memset(&mn, 0, sizeof mn); break; }
        if (!strcmp(f[0], "T")) {
            snprintf(mn.title, sizeof mn.title, "%s", f[1] ? f[1] : "");
            snprintf(mn.right, sizeof mn.right, "%s", f[2] ? f[2] : "");
        } else if (!strcmp(f[0], "H")) snprintf(mn.hint, sizeof mn.hint, "%s", f[1] ? f[1] : "");
        else if (!strcmp(f[0], "S")) {
            snprintf(mn.status, sizeof mn.status, "%s", f[1] ? f[1] : "");
            mn.scol = f[2] ? f[2][0] : 0;
        } else if (!strcmp(f[0], "R") && mn.n < MENU_ROWS) {
            menu_row_t *r = &mn.row[mn.n++];
            snprintf(r->flags, sizeof r->flags, "%s", f[1] ? f[1] : "");
            snprintf(r->label, sizeof r->label, "%s", f[2] ? f[2] : "");
            snprintf(r->value, sizeof r->value, "%s", f[3] ? f[3] : "");
        }
    }
    mn.t = mn.n || mn.title[0] ? now_s() : 0;
    menu_dirty = 1;
}

static int menu_visible(double t) { return mn.t > 0 && t - mn.t < MENU_TIMEOUT; }

/* extras: "rec=1;res=4K;rect=222;msg=text". own: from a program on this controller. The Cockpit runs
   here (bin/cockpit_server.py) while the Utility on the Solo keeps sending its own idea of the camera,
   which doesn't know what was pressed here: then that part of it is left out. */
static void extras_feed(char *s, int own)
{
    if (!strncmp(s, "MENU", 4) && (s[4] == 0 || s[4] == '\n')) { menu_feed(s); return; }
    char *save = NULL;
    int cam = 0;
    for (char *kv = strtok_r(s, ";\n", &save); kv; kv = strtok_r(NULL, ";\n", &save)) {
        char *eq = strchr(kv, '=');
        if (!eq) continue;
        *eq = 0;
        const char *k = kv, *v = eq + 1;
        if (!strcmp(k, "wifi")) {               /* not a camera key either */
            st.wnone = !strcmp(v, "none");
            if (st.wnone || sscanf(v, "%d,%d,%d,%d", &st.wsig, &st.wrate, &st.wretry, &st.wlost) == 4)
                st.t_wifi = now_s();
            continue;
        }
        if (!strcmp(k, "fecr")) {               /* not a camera key: keeps t_extra alone */
            snprintf(st.fecr, sizeof(st.fecr), "%s", v);
            st.t_fecr = now_s();
            continue;
        }
        if (!strcmp(k, "rec") || !strcmp(k, "res") || !strcmp(k, "rect")) {
            if (own) st.t_own_cam = now_s();
            else if (st.t_own_cam > 0 && now_s() - st.t_own_cam < 3) continue;
        }
        cam = 1;
        if (!strcmp(k, "rec")) {
            int r = atoi(v);
            if (r && !st.rec) st.rec_start = now_s();
            st.rec = r;
        } else if (!strcmp(k, "res")) {
            snprintf(st.res, sizeof(st.res), "%s", v);
        } else if (!strcmp(k, "rect")) {
            st.rec_secs = atoi(v);
        } else if (!strcmp(k, "msg")) {
            snprintf(st.msg, sizeof(st.msg), "%s", v);
        }
    }
    if (cam) st.t_extra = now_s();
}

/* Solo-NG video link: wfb_rx -l 1000 appends a block every second:
     <ts>\tRX_ANT\t<freq:mcs:bw>\t<ant_id>\t<count>:<rssi_min>:<rssi_avg>:...   (one per antenna)
     <ts>\tPKT\tall:all_bytes:dec_err:dec_ok:fec_rec:lost:bad:out:out_bytes
   The newest PKT line gives FEC-recovered and lost packets, the RX_ANT lines
   before it (same <ts>) the best antenna's average RSSI. No RX_ANT lines in a
   block = nothing received in that second. */
static void wfb_log_poll(double t)
{
    static double next;
    if (!opt_wfb_log || t < next) return;
    next = t + 1.0;
    int fd = open(opt_wfb_log, O_RDONLY);
    if (fd < 0) return;
    struct stat sb;
    char buf[3001];
    if (fstat(fd, &sb) < 0) { close(fd); return; }
    off_t from = sb.st_size > 3000 ? sb.st_size - 3000 : 0;
    int n = pread(fd, buf, 3000, from);
    close(fd);
    if (n <= 0) return;
    buf[n] = 0;
    /* wfb_rx prints a block's RX_ANT lines BEFORE its PKT line, all with the same
       timestamp (rx.cpp Aggregator::dump_stats) */
    int have_pkt = 0, fec = 0, lost = 0, best = -999, have = 0, ant_best = -999, ant_have = 0;
    char ant_ts[24] = "";
    char *save = NULL;
    for (char *line = strtok_r(buf, "\n", &save); line; line = strtok_r(NULL, "\n", &save)) {
        char *c[6] = {0};
        int k = 0;
        for (char *s = line; k < 6; k++) {
            c[k] = s;
            s = strchr(s, '\t');
            if (!s) { k++; break; }
            *s++ = 0;
        }
        if (k >= 3 && !strcmp(c[1], "PKT")) {
            long v[8] = {0};
            int m = 0;
            for (char *s = c[2]; s && m < 8; m++) { v[m] = strtol(s, NULL, 10); s = strchr(s, ':'); if (s) s++; }
            if (m >= 6) { have_pkt = 1; fec = (int)v[4]; lost = (int)v[5]; }
            /* this block's antennas: the RX_ANT lines just before, same timestamp */
            have = ant_have && !strcmp(ant_ts, c[0]);
            best = have ? ant_best : -999;
        } else if (k >= 5 && !strcmp(c[1], "RX_ANT")) {
            if (strcmp(ant_ts, c[0])) {          /* a new block */
                snprintf(ant_ts, sizeof ant_ts, "%s", c[0]);
                ant_have = 0; ant_best = -999;
            }
            char *s = strchr(c[4], ':');        /* count:rssi_min:rssi_avg:rssi_max:... */
            if (s) s = strchr(s + 1, ':');
            if (s) { int r = atoi(s + 1); if (!ant_have || r > ant_best) ant_best = r; ant_have = 1; }
        }
    }
    if (have_pkt) { st.fec = fec; st.lost = lost; }
    st.have_rssi = have; st.rssi = best;
    /* wfb_rx writes every second while it runs; an old file means no link */
    if ((have_pkt || have) && time(NULL) - sb.st_mtime <= 3) st.t_link = t;
}

/* --demo: moving sample values, no MAVLink needed */
static void demo_values(double t)
{
    static double t0;
    if (!t0) t0 = t - (getenv("HDMI_OSD_DEMO_T") ? atof(getenv("HDMI_OSD_DEMO_T")) : 0);
    double k = t - t0;
    static const uint32_t modes[] = {5, 2, 6, 16};
    st.t_hb = st.t_sys = st.t_gps = st.t_pos = st.t_hud = t;
    st.custom_mode = modes[(int)(k / 5) % 4];
    st.base_mode = ((int)(k / 10) % 2) ? 0x80 : 0;
    st.vtype = 2;
    st.volt = 16.8f - (float)fmod(k, 60) / 60 * 2.6f;
    st.amps = 8 + 6 * sinf((float)k);
    st.batt_pct = (int)(100 - fmod(k, 60) / 60 * 90);
    st.fix = ((int)(k / 7) % 3) ? 3 : 2; st.sats = st.fix == 3 ? 14 : 5; st.hdop = st.fix == 3 ? 0.8f : 2.9f;
    st.rel_alt = 25 + 10 * sinf((float)k / 4);
    st.groundspeed = fabsf(8 * sinf((float)k / 6));
    st.climb = 2 * cosf((float)k / 4);
    st.heading = (int)(k * 6) % 360;
    st.home_lat = 375000000; st.home_lon = -1220000000; st.have_home = 1;
    st.lat = st.home_lat + (int32_t)(fmod(k, 60) * 120); st.lon = st.home_lon + (int32_t)(fmod(k, 60) * 90);
    if (getenv("HDMI_OSD_DEMO_WIFI")) {       /* the Solo's Wi-Fi link panel instead */
        st.wsig = -45 - (int)fmod(k, 40); st.wrate = st.wsig > -60 ? 144 : st.wsig > -72 ? 65 : 13;
        st.wretry = (int)fmod(k, 40) / 2; st.wlost = (int)(k / 13) % 2; st.wnone = 0; st.t_wifi = t;
    } else if (!opt_wfb_log) {
        st.have_rssi = 1; st.rssi = -48 - (int)fmod(k, 30); st.fec = (int)k % 4; st.lost = (int)(k / 13) % 2; st.t_link = t;
    }
    {   /* camera: recording 15 s of every 30 */
        int r = fmod(k, 30) < 15;
        if (r && !st.rec) st.rec_start = t - fmod(k, 30);
        st.rec = r; st.t_extra = t; snprintf(st.res, sizeof st.res, "DVR");
    }
    if (fmod(k, 20) >= 12 && t - st.t_stxt > 20) {   /* armed, every 20 s */
        snprintf(st.stxt, sizeof st.stxt, "Demo: Solo-NG HDMI overlay"); st.stxt_sev = 6; st.t_stxt = t;
    }
}

/* ------------------------------------------------------------------ canvas (premultiplied ARGB) */

static uint32_t *cv;   /* W*H */

typedef struct { uint8_t r, g, b, a; } col_t;
#define C(r, g, b, a) ((col_t){r, g, b, a})

static const col_t PANEL = C(14, 18, 26, 175), EDGE = C(255, 255, 255, 28);
static const col_t WHITE = C(245, 247, 250, 255), DIM = C(170, 180, 195, 255), ACC = C(110, 196, 255, 255);
static const col_t GOOD = C(92, 214, 140, 255), WARN = C(255, 196, 77, 255), BAD = C(255, 72, 72, 255);
static const col_t GREY = C(140, 148, 160, 255);

static int clip_x0 = 0, clip_x1 = W;   /* horizontal clip (the scrolling message text) */
static float fade_l, fade_r;           /* soft edges inside the clip, pixels (0 = hard) */

static inline void blend(int x, int y, col_t c, float cov)
{
    if ((unsigned)x >= W || (unsigned)y >= H || cov <= 0 || x < clip_x0 || x >= clip_x1) return;
    if (fade_l > 0 && x - clip_x0 < fade_l) cov *= (x - clip_x0 + 0.5f) / fade_l;
    if (fade_r > 0 && clip_x1 - x < fade_r) cov *= (clip_x1 - x - 0.5f) / fade_r;
    if (cov > 1) cov = 1;
    unsigned sa = (unsigned)(c.a * cov + 0.5f);
    if (!sa) return;
    unsigned sr = c.r * sa / 255, sg = c.g * sa / 255, sb = c.b * sa / 255;
    uint32_t d = cv[y * W + x];
    unsigned ia = 255 - sa;
    unsigned da = d >> 24, dr = (d >> 16) & 255, dg = (d >> 8) & 255, db = d & 255;
    da = sa + da * ia / 255; dr = sr + dr * ia / 255; dg = sg + dg * ia / 255; db = sb + db * ia / 255;
    cv[y * W + x] = da << 24 | dr << 16 | dg << 8 | db;
}

static float sd_rrect(float px, float py, float x0, float y0, float x1, float y1, float r)
{
    float cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, hw = (x1 - x0) / 2 - r, hh = (y1 - y0) / 2 - r;
    float qx = fabsf(px - cx) - hw, qy = fabsf(py - cy) - hh;
    float ox = qx > 0 ? qx : 0, oy = qy > 0 ? qy : 0;
    float in = qx > qy ? qx : qy;
    return sqrtf(ox * ox + oy * oy) + (in < 0 ? in : 0) - r;
}

/* the pixels a <= x < b of row y that are at least `in` inside the edge, corners left out: there the
   distance need not be worked out (it was most of the cost of the menu's bars) */
static void inner_span(int y, float x0, float y0, float x1, float y1, float r, float in, int *a, int *b)
{
    float m = y > y0 + r + in && y + 1 < y1 - r - in ? in : y > y0 + in && y + 1 < y1 - in ? r + in : -1;
    *a = *b = 0;
    if (m < 0) return;
    *a = (int)ceilf(x0 + m) + 1;
    *b = (int)floorf(x1 - m) - 1;
    if (*b < *a) *a = *b = 0;
}

static void rrect(float x0, float y0, float x1, float y1, float r, col_t fill)
{
    int a, b;
    for (int y = (int)y0 - 1; y <= (int)y1 + 1; y++) {
        inner_span(y, x0, y0, x1, y1, r, 1, &a, &b);
        for (int x = (int)x0 - 1; x <= (int)x1 + 1; x++)
            blend(x, y, fill, x >= a && x < b ? 1 : 0.5f - sd_rrect(x + 0.5f, y + 0.5f, x0, y0, x1, y1, r));
    }
}

static void rrect_stroke(float x0, float y0, float x1, float y1, float r, float w, col_t c)
{
    int sa, sb;
    for (int y = (int)y0 - 1; y <= (int)y1 + 1; y++) {
        inner_span(y, x0, y0, x1, y1, r, w + 1, &sa, &sb);
        for (int x = (int)x0 - 1; x <= (int)x1 + 1; x++) {
            if (x == sa && sb > sa) { x = sb - 1; continue; }      /* nothing of the line in here */
            float d = sd_rrect(x + 0.5f, y + 0.5f, x0, y0, x1, y1, r);
            float a = clampf(0.5f - d, 0, 1), b = clampf(0.5f + d + w, 0, 1);
            blend(x, y, c, a < b ? a : b);
        }
    }
}

/* soft drop shadow under a panel, analytic */
static void rrect_shadow(float x0, float y0, float x1, float y1, float r, float blur)
{
    col_t s = C(0, 0, 0, 90);
    for (int y = (int)(y0 - blur); y <= (int)(y1 + blur) + 2; y++)
        for (int x = (int)(x0 - blur); x <= (int)(x1 + blur); x++) {
            float d = sd_rrect(x + 0.5f, y + 0.5f - 2, x0, y0, x1, y1, r);
            if (d < -1) continue;               /* panel itself covers it */
            float t = clampf(1 - (d + 1) / blur, 0, 1);
            blend(x, y, s, t * t);
        }
}

/* Panels (shadow + fill + edge) are the costly part, so each one is rendered once
   into a small cache and then copied ("over") into the canvas on later frames. */
#define PCACHE 16
#define PMARGIN 10
typedef struct { float x, y, w, h, r; int bw, bh; uint32_t *px; unsigned used; } pcache_t;
static pcache_t pc[PCACHE];
static unsigned pc_clock;

static void panel_raw(float x, float y, float w, float h, float r)
{
    rrect_shadow(x, y, x + w, y + h, r, 8);
    rrect(x, y, x + w, y + h, r, PANEL);
    rrect_stroke(x, y, x + w, y + h, r, 1, EDGE);
}

static void panel(float x, float y, float w, float h, float r)
{
    pcache_t *e = NULL, *lru = &pc[0];
    if (opt_nopanel) return;
    for (int i = 0; i < PCACHE; i++) {
        if (pc[i].px && pc[i].x == x && pc[i].y == y && pc[i].w == w && pc[i].h == h && pc[i].r == r) { e = &pc[i]; break; }
        if (pc[i].used < lru->used) lru = &pc[i];
    }
    int x0 = (int)x - PMARGIN, y0 = (int)y - PMARGIN;
    if (!e) {
        /* render on a cleared scratch area of the canvas, then keep a copy */
        e = lru;
        free(e->px);
        e->x = x; e->y = y; e->w = w; e->h = h; e->r = r;
        e->bw = (int)w + 2 * PMARGIN + 2; e->bh = (int)h + 2 * PMARGIN + 4;
        e->px = calloc((size_t)e->bw * e->bh, 4);
        uint32_t *save = calloc((size_t)e->bw * e->bh, 4);
        for (int j = 0; j < e->bh; j++)
            for (int i = 0; i < e->bw; i++) {
                int cx = x0 + i, cy = y0 + j;
                if ((unsigned)cx < W && (unsigned)cy < H) { save[j * e->bw + i] = cv[cy * W + cx]; cv[cy * W + cx] = 0; }
            }
        panel_raw(x, y, w, h, r);
        for (int j = 0; j < e->bh; j++)
            for (int i = 0; i < e->bw; i++) {
                int cx = x0 + i, cy = y0 + j;
                if ((unsigned)cx < W && (unsigned)cy < H) { e->px[j * e->bw + i] = cv[cy * W + cx]; cv[cy * W + cx] = save[j * e->bw + i]; }
            }
        free(save);
    }
    e->used = ++pc_clock;
    for (int j = 0; j < e->bh; j++) {
        int cy = y0 + j;
        if ((unsigned)cy >= H) continue;
        for (int i = 0; i < e->bw; i++) {
            int cx = x0 + i;
            uint32_t sp = e->px[j * e->bw + i];
            if (!sp || (unsigned)cx >= W) continue;
            uint32_t *d = &cv[cy * W + cx];
            unsigned ia = 255 - (sp >> 24);
            if (!*d || ia == 0) { *d = sp; continue; }
            uint32_t o = 0;
            for (int sh = 0; sh < 32; sh += 8)
                o |= (((sp >> sh) & 255) + ((*d >> sh) & 255) * ia / 255) << sh;
            *d = o;
        }
    }
}

static void circle(float cx, float cy, float rad, col_t c)
{
    for (int y = (int)(cy - rad) - 1; y <= (int)(cy + rad) + 1; y++)
        for (int x = (int)(cx - rad) - 1; x <= (int)(cx + rad) + 1; x++) {
            float dx = x + 0.5f - cx, dy = y + 0.5f - cy;
            blend(x, y, c, 0.5f - (sqrtf(dx * dx + dy * dy) - rad));
        }
}

static void ring(float cx, float cy, float rad, float w, col_t c)
{
    for (int y = (int)(cy - rad) - 1; y <= (int)(cy + rad) + 1; y++)
        for (int x = (int)(cx - rad) - 1; x <= (int)(cx + rad) + 1; x++) {
            float dx = x + 0.5f - cx, dy = y + 0.5f - cy, d = sqrtf(dx * dx + dy * dy);
            float a = clampf(0.5f - (d - rad), 0, 1), b = clampf(0.5f + (d - rad + w), 0, 1);
            blend(x, y, c, a < b ? a : b);
        }
}

/* convex polygon, AA by 4x4 supersampling (used only for small icons) */
static void poly(const float *xy, int n, col_t c)
{
    float minx = 1e9, miny = 1e9, maxx = -1e9, maxy = -1e9;
    for (int i = 0; i < n; i++) {
        if (xy[2 * i] < minx) minx = xy[2 * i];
        if (xy[2 * i] > maxx) maxx = xy[2 * i];
        if (xy[2 * i + 1] < miny) miny = xy[2 * i + 1];
        if (xy[2 * i + 1] > maxy) maxy = xy[2 * i + 1];
    }
    /* orientation */
    float area = 0;
    for (int i = 0; i < n; i++) {
        int j = (i + 1) % n;
        area += xy[2 * i] * xy[2 * j + 1] - xy[2 * j] * xy[2 * i + 1];
    }
    float sgn = area > 0 ? 1 : -1;
    for (int y = (int)miny; y <= (int)maxy; y++)
        for (int x = (int)minx; x <= (int)maxx; x++) {
            int hits = 0;
            for (int sy = 0; sy < 4; sy++)
                for (int sx = 0; sx < 4; sx++) {
                    float px = x + (sx + 0.5f) / 4, py = y + (sy + 0.5f) / 4;
                    int in = 1;
                    for (int i = 0; i < n && in; i++) {
                        int j = (i + 1) % n;
                        float cr = (xy[2 * j] - xy[2 * i]) * (py - xy[2 * i + 1]) -
                                   (xy[2 * j + 1] - xy[2 * i + 1]) * (px - xy[2 * i]);
                        if (cr * sgn < 0) in = 0;
                    }
                    hits += in;
                }
            blend(x, y, c, hits / 16.0f);
        }
}

static void fillrect(float x0, float y0, float x1, float y1, col_t c) { rrect(x0, y0, x1, y1, 0.01f, c); }

/* ------------------------------------------------------------------ text */

static const glyph_t *find_glyph(const face_t *f, unsigned cp)
{
    for (int i = 0; i < f->n; i++)
        if (f->g[i].cp == cp) return &f->g[i];
    return NULL;
}

static unsigned next_cp(const char **s)
{
    const unsigned char *p = (const unsigned char *)*s;
    unsigned cp = *p++;
    if (cp >= 0xC0 && cp < 0xE0 && (*p & 0xC0) == 0x80) cp = ((cp & 0x1F) << 6) | (*p++ & 0x3F);
    *s = (const char *)p;
    return cp;
}

static int text_width(const face_t *f, const char *s)
{
    int w = 0;
    while (*s) {
        const glyph_t *g = find_glyph(f, next_cp(&s));
        if (g) w += g->adv;
    }
    return w;
}

/* ha: 'l' 'm' 'r'; va: 'a' (top of ascender) 'm' (middle) 's' (baseline) - like PIL anchors */
static int text(float x, float y, const char *s, const face_t *f, col_t c, char ha, char va)
{
    int w = text_width(f, s);
    int bx = (int)lroundf(ha == 'm' ? x - w / 2.0f : ha == 'r' ? x - w : x);
    int by = (int)lroundf(va == 'a' ? y + f->ascent : va == 'm' ? y + (f->ascent - f->descent) / 2.0f : y);
    while (*s) {
        const glyph_t *g = find_glyph(f, next_cp(&s));
        if (!g) continue;
        const uint8_t *bits = f->bits + g->off;
        for (int j = 0; j < g->h; j++)
            for (int i = 0; i < g->w; i++) {
                uint8_t a = bits[j * g->w + i];
                if (a) blend(bx + g->ox + i, by + g->oy + j, c, a / 255.0f);
            }
        bx += g->adv;
    }
    return w;
}

/* ------------------------------------------------------------------ text size (layout scaling)
   draw_frame works in 1280x720 layout units. Each widget group has an anchor (its screen corner or
   centre); with a text size other than medium the group grows or shrinks around that anchor, so the
   corner widgets stay in their corners. */

static int g_size = 1;                 /* 0 small, 1 medium, 2 large */
static const float SIZE_SCALE[3] = {0.85f, 1.0f, 1.25f};
static float g_s = 1, g_ax, g_ay;
#define TX(x) (g_ax + ((x) - g_ax) * g_s)
#define TY(y) (g_ay + ((y) - g_ay) * g_s)
static void grp(float ax, float ay) { g_ax = ax; g_ay = ay; g_s = SIZE_SCALE[g_size]; }

static const face_t *sized(const face_t *f)
{
    for (int i = 0; i < NFACESET; i++)
        if (FACE_SET[i][1] == f) return FACE_SET[i][g_size];
    return f;
}
static void Lpanel(float x, float y, float w, float h, float r) { panel(roundf(TX(x)), roundf(TY(y)), roundf(w * g_s), roundf(h * g_s), roundf(r * g_s)); }
static void Lrrect(float x0, float y0, float x1, float y1, float r, col_t c) { rrect(TX(x0), TY(y0), TX(x1), TY(y1), r * g_s, c); }
static void Lrrect_stroke(float x0, float y0, float x1, float y1, float r, float w, col_t c) { rrect_stroke(TX(x0), TY(y0), TX(x1), TY(y1), r * g_s, w, c); }
static void Lfillrect(float x0, float y0, float x1, float y1, col_t c) { fillrect(TX(x0), TY(y0), TX(x1), TY(y1), c); }
static void Lcircle(float cx, float cy, float rad, col_t c) { circle(TX(cx), TY(cy), rad * g_s, c); }
static void Lring(float cx, float cy, float rad, float w, col_t c) { ring(TX(cx), TY(cy), rad * g_s, w, c); }
static void Lpoly(const float *xy, int n, col_t c)
{
    float t[16];
    for (int i = 0; i < n && i < 8; i++) { t[2 * i] = TX(xy[2 * i]); t[2 * i + 1] = TY(xy[2 * i + 1]); }
    poly(t, n, c);
}
/* widths come back in layout units so callers can place things after the text */
static float Ltext_width(const face_t *f, const char *s) { return text_width(sized(f), s) / g_s; }
static float Ltext(float x, float y, const char *s, const face_t *f, col_t c, char ha, char va)
{
    return text(TX(x), TY(y), s, sized(f), c, ha, va) / g_s;
}

/* ------------------------------------------------------------------ layout */

typedef struct { int x0, y0, x1, y1; } rect_t;
enum { SL_MODE, SL_HDG, SL_GPSBAT, SL_REC, SL_ALT, SL_HOME, SL_SPD, SL_MSG, SL_RET, SL_LINK, SL_TEMP, SL_REC2, NSLOT };
/* slot rects (layout units) include the shadow margin; they are cleared and flushed every frame */
static const rect_t slot_base[NSLOT] = {
    {12, 12, 262, 88}, {548, 12, 732, 88}, {844, 12, 1268, 88}, {1084, 78, 1268, 142},
    {12, 568, 286, 708}, {518, 616, 762, 708}, {994, 568, 1268, 708}, {340, 92, 940, 150}, {610, 330, 670, 390},
    {944, 78, 1268, 142}, {12, 78, 206, 142}, {1084, 124, 1268, 188},
};
/* group anchors, same order as the slots (must match the grp() calls in draw_frame) */
static const float slot_anchor[NSLOT][2] = {
    {24, 22}, {640, 22}, {1256, 22}, {1256, 22}, {24, 696}, {640, 696}, {1256, 696}, {640, 22}, {640, 360},
    {1256, 22}, {24, 22}, {1256, 22},
};
static rect_t slot[NSLOT];

static void layout_slots(void)
{
    for (int k = 0; k < NSLOT; k++) {
        grp(slot_anchor[k][0], slot_anchor[k][1]);
        rect_t b = slot_base[k], r;
        r.x0 = (int)floorf(TX(b.x0)) - 4; r.y0 = (int)floorf(TY(b.y0)) - 4;
        r.x1 = (int)ceilf(TX(b.x1)) + 4;  r.y1 = (int)ceilf(TY(b.y1)) + 4;
        if (r.x0 < 0) r.x0 = 0;
        if (r.y0 < 0) r.y0 = 0;
        if (r.x1 > W) r.x1 = W;
        if (r.y1 > H) r.y1 = H;
        slot[k] = r;
    }
}

static const char *compass8(float deg)
{
    static const char *d[] = {"N", "NE", "E", "SE", "S", "SW", "W", "NW"};
    int i = (int)floorf(fmodf(deg + 360 + 22.5f, 360) / 45);
    return d[i & 7];
}

/* Battery percent from the pack voltage (OSD_BATT_TYPE / OSD_BATT_CELLS).
 * Per-cell resting curves, 0..100 % in 5 % steps. LiPo: 3.30 V empty, 4.20 V full.
 * Li-ion (18650/21700 packs): 3.00 V empty, 4.20 V full, a flatter, lower curve. */
static const float VT_LIPO[21] = {
    3.30f, 3.61f, 3.69f, 3.71f, 3.73f, 3.75f, 3.77f, 3.79f, 3.80f, 3.82f, 3.84f,
    3.85f, 3.87f, 3.91f, 3.95f, 3.98f, 4.02f, 4.08f, 4.11f, 4.15f, 4.20f
};
static const float VT_LIION[21] = {
    3.00f, 3.10f, 3.20f, 3.27f, 3.33f, 3.39f, 3.44f, 3.49f, 3.54f, 3.58f, 3.62f,
    3.67f, 3.72f, 3.77f, 3.82f, 3.87f, 3.93f, 3.99f, 4.05f, 4.12f, 4.20f
};
static int g_cells_seen = 0;   /* auto cell count, latched while the voltage is reported */

static int est_batt_pct(float volt)
{
    if (volt < 2.5f) { g_cells_seen = 0; return -1; }
    const float *vt = opt_batt_type == 2 ? VT_LIION : VT_LIPO;
    int cells = opt_batt_cells;
    if (cells <= 0) {
        /* Highest count the voltage needs (4.35 V/cell = LiHV full). The count is kept
         * as the pack drains, so a sagging pack is not read as one cell fewer. */
        int c = (int)ceilf(volt / 4.35f);
        if (c > g_cells_seen) g_cells_seen = c;
        cells = g_cells_seen;
    }
    float vc = volt / cells;
    if (vc <= vt[0]) return 0;
    if (vc >= vt[20]) return 100;
    for (int i = 1; i <= 20; i++) {
        if (vc <= vt[i]) {
            float f = (vc - vt[i - 1]) / (vt[i] - vt[i - 1]);
            return (i - 1) * 5 + (int)(f * 5 + 0.5f);
        }
    }
    return 100;
}

static void draw_frame(double t)
{
    char b[64];
    int link = t - st.t_hb < 3;
    int dist_ft = opt_dist_ft >= 0 ? opt_dist_ft : opt_imperial;
    int spd_u = opt_speed_u >= 0 ? opt_speed_u : opt_imperial ? 2 : 0;
    static const float SFAC[4] = {1, 3.6f, 2.23694f, 1.94384f};
    static const char *const USPD[4] = {"m/s", "km/h", "mph", "kn"};
    float ufac = dist_ft ? 3.28084f : 1, sfac = SFAC[spd_u & 3];
    const char *ualt = dist_ft ? "ft" : "m", *uspd = USPD[spd_u & 3], *uclimb = dist_ft ? "ft/s" : "m/s";

    /* mode */
    grp(24, 22);
    Lpanel(24, 22, 224, 52, 26);
    if (!link && !(opt_hold && st.t_hb > 0)) {
        Lcircle(50, 48, 8, WARN);
        Ltext(70, 48, "NO TELEMETRY", &S16, WARN, 'l', 'm');
    } else {
        col_t mc = !link ? BAD : !armed() ? GREY : mode_is_warning(st.custom_mode) ? WARN : GOOD;
        Lcircle(50, 48, 8, mc);
        Ltext(70, 48, mode_name(st.custom_mode), strlen(mode_name(st.custom_mode)) > 6 ? &S16 : &S22, WHITE, 'l', 'm');
        Ltext(232, 48, armed() ? "ARMED" : "DISARMED", &M14, DIM, 'r', 'm');
    }

    /* heading */
    grp(640, 22);
    Lpanel(560, 22, 160, 52, 26);
    Ltext(640, 40, "HDG", &M12, DIM, 'm', 'm');
    if (st.t_hud > 0) {
        int h = ((st.heading % 360) + 360) % 360;
        snprintf(b, sizeof b, "%d°  %s", h, compass8(h));
    } else snprintf(b, sizeof b, "--");
    Ltext(640, 60, b, &S20, WHITE, 'm', 'm');

    /* gps + battery */
    grp(1256, 22);
    Lpanel(856, 22, 400, 52, 26);
    int gps_ok = st.t_gps > 0;
    col_t gc = !gps_ok || st.fix < 2 ? BAD : (st.fix >= 3 && st.sats >= 10) ? GOOD : WARN;
    float cx = 884, cy = 48;
    Lrrect(cx - 4, cy - 4, cx + 4, cy + 4, 1, gc);
    Lfillrect(cx - 14, cy - 3, cx - 7, cy + 3, gc);
    Lfillrect(cx + 7, cy - 3, cx + 14, cy + 3, gc);
    snprintf(b, sizeof b, "%d", gps_ok ? st.sats : 0);
    Ltext(904, 48, b, &S20, WHITE, 'l', 'm');
    static const char *fx[] = {"NO GPS", "NO FIX", "2D FIX", "3D FIX", "DGPS", "RTK FLT", "RTK FIX"};
    if (gps_ok && st.hdop > 0.0f) {
        Ltext(934, 39, fx[st.fix < 7 ? st.fix : 6], &M13, DIM, 'l', 'm');
        snprintf(b, sizeof b, "HDOP %.1f", st.hdop);
        Ltext(934, 57, b, &M12, st.hdop > 2.5f ? WARN : DIM, 'l', 'm');
    } else {
        Ltext(934, 48, gps_ok ? fx[st.fix < 7 ? st.fix : 6] : "NO GPS", &M13, DIM, 'l', 'm');
    }
    Lfillrect(1012, 34, 1013, 62, C(255, 255, 255, 40));
    int sys_ok = st.t_sys > 0;
    /* OSD_BATT_TYPE auto: the flight controller's percent, else a LiPo estimate from the
     * voltage; lipo / liion: always from the voltage with that chemistry's curve. */
    static int sys_gap = 0;
    if (t - st.t_sys > 5) sys_gap = 1;        /* telemetry gone: maybe a new pack next */
    if (sys_gap && (!opt_hold || t - st.t_sys <= 5)) sys_gap = g_cells_seen = 0;   /* held values: count stays until then */
    int use_fc = opt_batt_type == 0 && st.batt_pct >= 0;
    int est_pct = (sys_ok && !use_fc) ? est_batt_pct(st.volt) : -1;
    int bok = sys_ok && (use_fc || est_pct >= 0);
    int pct = !bok ? 0 : (use_fc ? st.batt_pct : est_pct);
    col_t bc = pct > 30 ? GOOD : pct > 15 ? WARN : BAD;
    float bx = 1030, by = 38;
    Lrrect_stroke(bx, by, bx + 46, by + 20, 4, 2, WHITE);
    Lrrect(bx + 47, by + 6, bx + 51, by + 14, 1, WHITE);
    if (pct > 0) Lrrect(bx + 4, by + 4, bx + 4 + 38 * pct / 100.0f, by + 16, 2, bc);
    snprintf(b, sizeof b, !bok ? "--%%" : (est_pct >= 0 ? "~%d%%" : "%d%%"), pct);
    Ltext(1090, 48, b, &S20, bok && pct <= 15 ? BAD : WHITE, 'l', 'm');
    if (bok || (sys_ok && st.volt > 0.5f)) {
        if (st.amps >= 0.0f && st.batt_pct >= 0)
            snprintf(b, sizeof b, "%.1f V · %.1f A", st.volt, st.amps);
        else
            snprintf(b, sizeof b, "%.1f V", st.volt);
        Ltext(1240, 48, b, &M13, DIM, 'r', 'm');
    }

    /* Solo-NG video link (wfb_rx): signal bars, best RSSI, FEC-recovered and lost packets/s */
    int ng_link = opt_wfb_log || (opt_demo && !getenv("HDMI_OSD_DEMO_WIFI"));
    /* stock Solo mode: the controller's Wi-Fi link to the Solo, same place (OSD_LINK=0 hides it) */
    int wifi = !ng_link && set_link && t - st.t_wifi < 3;
    if (wifi) {
        grp(1256, 22);
        Lpanel(956, 88, 300, 40, 20);
        if (!st.wnone) {
            int r = st.wsig, lit = r > -60 ? 4 : r > -70 ? 3 : r > -78 ? 2 : 1;
            col_t rc = lit >= 3 ? GOOD : lit == 2 ? WARN : BAD;
            for (int k = 0; k < 4; k++)
                Lrrect(974 + k * 7, 117 - 5 - k * 4, 978 + k * 7, 117, 1, k < lit ? rc : C(255, 255, 255, 50));
            snprintf(b, sizeof b, "%d", r);
            float w2 = Ltext(1012, 108, b, &S16, WHITE, 'l', 'm');
            w2 += Ltext(1012 + w2 + 4, 108, "dBm", &M13, DIM, 'l', 'm');
            snprintf(b, sizeof b, "%d Mb", st.wrate);
            Ltext(1012 + w2 + 16, 108, b, &M13, st.wrate < 20 ? WARN : DIM, 'l', 'm');
            snprintf(b, sizeof b, "LOST %d", st.wlost);
            float w3 = Ltext(1240, 108, b, &M13, st.wlost ? BAD : DIM, 'r', 'm');
            snprintf(b, sizeof b, "RTY %d%%", st.wretry);
            Ltext(1240 - w3 - 12, 108, b, &M13, st.wretry >= 50 ? BAD : st.wretry >= 25 ? WARN : DIM, 'r', 'm');
        } else {
            Lcircle(980, 108, 7, BAD);
            Ltext(998, 108, "NO WI-FI LINK", &S16, BAD, 'l', 'm');
        }
    }
    if (ng_link) {
        grp(1256, 22);
        Lpanel(956, 88, 300, 40, 20);
        if (t - st.t_link < 3 && st.have_rssi) {
            int r = st.rssi, lit = r > -60 ? 4 : r > -70 ? 3 : r > -80 ? 2 : 1;
            col_t rc = lit >= 3 ? GOOD : lit == 2 ? WARN : BAD;
            for (int k = 0; k < 4; k++)
                Lrrect(974 + k * 7, 117 - 5 - k * 4, 978 + k * 7, 117, 1, k < lit ? rc : C(255, 255, 255, 50));
            snprintf(b, sizeof b, "%d", r);
            float w2 = Ltext(1012, 108, b, &S16, WHITE, 'l', 'm');
            float w3 = Ltext(1012 + w2 + 4, 108, "dBm", &M13, DIM, 'l', 'm');
            if (t - st.t_fecr < 5 && st.fecr[0])          /* video FEC k/n on the camera */
                Ltext(1012 + w2 + 4 + w3 + 12, 108, st.fecr, &M13, ACC, 'l', 'm');
            snprintf(b, sizeof b, "LOST %d", st.lost);
            w2 = Ltext(1240, 108, b, &M13, st.lost ? BAD : DIM, 'r', 'm');
            snprintf(b, sizeof b, "FEC %d", st.fec);
            Ltext(1240 - w2 - 14, 108, b, &M13, st.fec ? WARN : DIM, 'r', 'm');
        } else {
            Lcircle(980, 108, 7, BAD);
            Ltext(998, 108, "NO VIDEO LINK", &S16, BAD, 'l', 'm');
        }
    }

    /* recording (SoloWebUtility2 extras; in Solo-NG from rc_bridge.py, the camera
       button). Solo-NG: under the video link panel (slot SL_REC2). */
    if (t - st.t_extra < 5 && (st.rec || st.res[0] || ng_link)) {
        grp(1256, 22);
        float y = ng_link || wifi ? 154 : 108;
        Lpanel(1096, y - 20, 160, 40, 20);
        if (st.rec) {
            if (((int)(t * 2)) & 1) Lcircle(1121, y, 7, BAD); else Lcircle(1121, y, 7, C(255, 72, 72, 120));
            Ltext(1138, y, "REC", &B16, BAD, 'l', 'm');
            int secs = st.rec_secs ? st.rec_secs : (int)(t - st.rec_start);
            snprintf(b, sizeof b, "%02d:%02d", secs / 60 % 100, secs % 60);
            Ltext(1244, y, b, &M14, DIM, 'r', 'm');
        } else {
            Lcircle(1121, y, 7, GREY);
            Ltext(1138, y, "STBY", &S16, DIM, 'l', 'm');
            Ltext(1188, y, st.res, &S16, WHITE, 'l', 'm');
        }
    }

    /* altitude */
    grp(24, 696);
    Lpanel(24, 580, 250, 116, 18);
    Ltext(44, 600, "ALTITUDE", &S12, ACC, 'l', 'a');
    int pos_ok = st.t_pos > 0;
    snprintf(b, sizeof b, pos_ok ? "%.1f" : "--", st.rel_alt * ufac);
    float w = Ltext(44, 618, b, &S48, WHITE, 'l', 'a');
    Ltext(44 + w + 12, 660, ualt, &M18, DIM, 'l', 's');
    if (st.t_hud > 0) {
        float cl = st.climb * ufac;
        col_t cc = fabsf(cl) < 0.2f ? GREY : cl > 0 ? GOOD : ACC;
        if (cl >= 0.2f) { float tri[] = {208, 612, 216, 600, 224, 612}; Lpoly(tri, 3, cc); }
        else if (cl <= -0.2f) { float tri[] = {208, 600, 224, 600, 216, 612}; Lpoly(tri, 3, cc); }
        else Lfillrect(208, 605, 224, 607, cc);
        snprintf(b, sizeof b, "%+.1f", cl);
        Ltext(216, 630, b, &S15, WHITE, 'm', 'm');
        Ltext(216, 648, uclimb, &M11, DIM, 'm', 'm');
    }

    /* home: distance and an arrow pointing home (relative to the nose) */
    grp(640, 696);
    Lpanel(530, 628, 220, 68, 18);
    {
        float hx = 566, hy = 662;
        Lring(hx, hy, 18, 2, C(255, 255, 255, 60));
        Ltext(600, 646, "HOME", &S12, ACC, 'l', 'm');
        if (st.have_home && pos_ok) {
            double lat0 = st.lat * 1e-7 * M_PI / 180, lat1 = st.home_lat * 1e-7 * M_PI / 180;
            double dn = (st.home_lat - st.lat) * 1e-7 * M_PI / 180 * 6371000.0;
            double de = (st.home_lon - st.lon) * 1e-7 * M_PI / 180 * 6371000.0 * cos((lat0 + lat1) / 2);
            double dist = sqrt(dn * dn + de * de);
            double brg = fmod(atan2(de, dn) * 180 / M_PI + 360, 360);
            double hdg = st.t_hud > 0 ? st.heading : st.hdg_cd / 100.0;
            double rel = (brg - hdg) * M_PI / 180;
            float pts[] = {0, -14, 8, 10, 0, 5, -8, 10}, rp[8];
            for (int i = 0; i < 4; i++) {
                rp[2 * i] = hx + pts[2 * i] * cos(rel) - pts[2 * i + 1] * sin(rel);
                rp[2 * i + 1] = hy + pts[2 * i] * sin(rel) + pts[2 * i + 1] * cos(rel);
            }
            /* arrow is concave: draw as two triangles */
            float t1[] = {rp[0], rp[1], rp[2], rp[3], rp[4], rp[5]}, t2[] = {rp[0], rp[1], rp[4], rp[5], rp[6], rp[7]};
            if (dist > 3) { Lpoly(t1, 3, ACC); Lpoly(t2, 3, ACC); } else Lcircle(hx, hy, 5, ACC);
            double dd = dist * ufac;
            if (!dist_ft && dist >= 1000) snprintf(b, sizeof b, "%.2f km", dist / 1000);
            else if (dist_ft && dd >= 5280) snprintf(b, sizeof b, "%.2f mi", dd / 5280);
            else snprintf(b, sizeof b, "%.0f %s", dd, ualt);
            Ltext(600, 662, b, &S22, WHITE, 'l', 'a');
            if (dist > 3) Ltext(730, 672, compass8(brg), &M13, DIM, 'r', 'm');
        } else {
            Lcircle(hx, hy, 4, GREY);
            Ltext(600, 662, "--", &S22, DIM, 'l', 'a');
            Ltext(730, 672, pos_ok ? "NO HOME" : "NO GPS", &M13, DIM, 'r', 'm');
        }
    }

    /* speed */
    grp(1256, 696);
    Lpanel(1006, 580, 250, 116, 18);
    Ltext(1026, 600, "GROUND SPEED", &S12, ACC, 'l', 'a');
    snprintf(b, sizeof b, st.t_hud > 0 ? "%.1f" : "--", st.groundspeed * sfac);
    w = Ltext(1026, 618, b, &S48, WHITE, 'l', 'a');
    Ltext(1026 + w + 12, 660, uspd, &M18, DIM, 'l', 's');
    if (st.t_hud > 0 && st.airspeed > 0.1f) {
        Ltext(1236, 620, "AIR", &M11, DIM, 'r', 'a');
        snprintf(b, sizeof b, "%.1f", st.airspeed * sfac);
        Ltext(1236, 636, b, &S16, WHITE, 'r', 'a');
    }

    /* message line from the utility */
    grp(640, 22);
    int tel_lost = opt_hold && st.t_hb > 0 && !link;
    if (video_lost > 0 || tel_lost) {
        /* held picture or values must never pass for live ones */
        int s = (int)(t - (video_lost > 0 ? video_lost : st.t_hb));
        const char *what = video_lost > 0 ? tel_lost || st.t_hb <= 0 ? "SIGNAL LOST" : "VIDEO LOST" : "TELEMETRY LOST";
        if (s >= 3600) snprintf(b, sizeof b, "%s  %d:%02d:%02d", what, s / 3600, s / 60 % 60, s % 60);
        else snprintf(b, sizeof b, "%s  %d:%02d", what, s / 60, s % 60);
        int mw = (int)Ltext_width(&S22, b) + 48;
        Lrrect(640 - mw / 2, 98, 640 + mw / 2, 144, 22, C(176, 24, 24, 255));
        Ltext(640, 121, b, &S22, WHITE, 'm', 'm');
    } else if (t - st.t_extra < 5 && st.msg[0]) {
        int mw = (int)Ltext_width(&S16, st.msg) + 40;
        if (mw > 580) mw = 580;
        Lpanel(640 - mw / 2, 100, mw, 40, 20);
        Ltext(640, 120, st.msg, &S16, WARN, 'm', 'm');
    }

    /* reticle (not under the settings menu) */
    grp(640, 360);
    if (!menu_visible(t)) for (int k = 0; k < 4; k++) {
        int dx = k == 0 ? -1 : k == 1 ? 1 : 0, dy = k == 2 ? -1 : k == 3 ? 1 : 0;
        float x0 = 640 + dx * 10, y0 = 360 + dy * 10, x1 = 640 + dx * 22, y1 = 360 + dy * 22;
        Lfillrect(fminf(x0, x1) - (dy ? 1 : 0), fminf(y0, y1) - (dx ? 1 : 0),
                 fmaxf(x0, x1) + (dy ? 1 : 0), fmaxf(y0, y1) + (dx ? 1 : 0), C(255, 255, 255, 150));
    }
}

/* The settings menu: one panel in the middle of the screen, drawn last (over the
   reticle and the message line). Grows with the text size around the centre. */
#define MENU_W 640
#define MENU_RH 40
static rect_t menu_rect(void)
{
    grp(640, 360);
    float h = 64 + MENU_ROWS * MENU_RH + 76;
    rect_t r = {(int)floorf(TX(640 - MENU_W / 2)) - 14, (int)floorf(TY(360 - h / 2)) - 14,
                (int)ceilf(TX(640 + MENU_W / 2)) + 14, (int)ceilf(TY(360 + h / 2)) + 16};
    if (r.x0 < 0) r.x0 = 0;
    if (r.y0 < 0) r.y0 = 0;
    if (r.x1 > W) r.x1 = W;
    if (r.y1 > H) r.y1 = H;
    return r;
}

/* -v -v: how long each draw took, wall clock and this program's own CPU, to stderr */
static double cpu_s(void)
{
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    return ru.ru_utime.tv_sec + ru.ru_utime.tv_usec * 1e-6 + ru.ru_stime.tv_sec + ru.ru_stime.tv_usec * 1e-6;
}

/* Copies of the canvas in the menu's area, from which a menu step is put together: UNDER, the panels
   below it as the last full draw left them; BLANK, the same with the menu's empty panel on top. */
enum { UNDER, BLANK, NKEEP };
static uint32_t *keep[NKEEP];
static int keep_ok[NKEEP];
static void keep_copy(int k, rect_t r, int save)
{
    if (!keep[k]) keep[k] = malloc((size_t)W * H * 4);
    if (!keep[k]) return;
    for (int y = r.y0; y < r.y1; y++) {
        size_t o = (size_t)y * W + r.x0, n = (size_t)(r.x1 - r.x0) * 4;
        memcpy((save ? keep[k] : cv) + o, (save ? cv : keep[k]) + o, n);
    }
    if (save) keep_ok[k] = 1;
}

static void fb_flush(rect_t r);
static void draw_menu_row(int i, float x0, float x1, float y0, float y)
{
    const menu_row_t *r = &mn.row[i];
    int sel = strchr(r->flags, 's') != NULL, ed = strchr(r->flags, 'e') != NULL;
    int dim = strchr(r->flags, 'd') != NULL, act = strchr(r->flags, 'a') != NULL;
    int chg = strchr(r->flags, 'c') != NULL;
    float cy = y + MENU_RH / 2.0f;
    if (sel) {
        Lrrect(x0 + 10, y + 2, x1 - 10, y + MENU_RH - 2, 10, C(110, 196, 255, 70));
        Lrrect_stroke(x0 + 10, y + 2, x1 - 10, y + MENU_RH - 2, 10, 1.5f, C(110, 196, 255, 200));
    }
    Ltext(x0 + 28, cy, r->label, &S16, dim ? GREY : WHITE, 'l', 'm');
    float vx = x1 - 28;
    if (act) {   /* submenu / action marker */
        float ch[] = {vx - 7, cy - 6, vx, cy, vx - 7, cy + 6};
        Lpoly(ch, 3, dim ? GREY : ACC);
        vx -= 20;
    }
    if (r->value[0]) {
        col_t vc = dim ? GREY : chg ? WARN : sel ? WHITE : ACC;
        if (ed && sel && !dim) {   /* < value > */
            float tr[] = {vx - 9, cy - 7, vx, cy, vx - 9, cy + 7};
            Lpoly(tr, 3, ACC);
            vx -= 18;
            float w = Ltext(vx, cy, r->value, &S16, vc, 'r', 'm');
            float tl[] = {vx - w - 9, cy - 7, vx - w - 18, cy, vx - w - 9, cy + 7};
            Lpoly(tl, 3, ACC);
        } else Ltext(vx, cy, r->value, &S16, vc, 'r', 'm');
    }
    if (i == 0 && strchr(r->flags, 'u')) { float up[] = {640 - 7, y0 + 60, 640, y0 + 54, 640 + 7, y0 + 60}; Lpoly(up, 3, DIM); }
    if (i == mn.n - 1 && strchr(r->flags, 'v')) { float dn[] = {640 - 7, y + MENU_RH + 1, 640, y + MENU_RH + 7, 640 + 7, y + MENU_RH + 1}; Lpoly(dn, 3, DIM); }
}

/* The menu's rows are drawn again only where they changed, and only those bands go to the plane.
   1 = done; 0 = more than rows changed (or nothing kept yet): draw it all. */
static int draw_menu_step(void)
{
    if (!keep_ok[UNDER] || !keep_ok[BLANK] || mn.n != mn_drawn.n || mn.scol != mn_drawn.scol || strcmp(mn.title, mn_drawn.title)
        || strcmp(mn.right, mn_drawn.right) || strcmp(mn.hint, mn_drawn.hint) || strcmp(mn.status, mn_drawn.status)) return 0;
    for (int i = 0; i < mn.n; i++)
        for (const char *c = "uv"; *c; c++)      /* the scroll arrows lie outside the rows */
            if (!strchr(mn.row[i].flags, *c) != !strchr(mn_drawn.row[i].flags, *c)) return 0;
    grp(640, 360);
    float h = 64 + mn.n * MENU_RH + (mn.status[0] ? 38 : 0) + (mn.hint[0] ? 38 : 0) + 10;
    float x0 = 640 - MENU_W / 2, y0 = 360 - h / 2, x1 = x0 + MENU_W;
    for (int i = 0; i < mn.n; i++) {
        if (!memcmp(&mn.row[i], &mn_drawn.row[i], sizeof mn.row[i])) continue;
        float y = y0 + 64 + i * MENU_RH;
        rect_t b = {(int)TX(x0 + 4), (int)ceilf(TY(y)), (int)TX(x1 - 4), (int)ceilf(TY(y + MENU_RH))};
        keep_copy(BLANK, b, 0);
        draw_menu_row(i, x0, x1, y0, y);
        fb_flush(b);
    }
    mn_drawn = mn;
    return 1;
}

static void draw_menu(void)
{
    grp(640, 360);
    float h = 64 + mn.n * MENU_RH + (mn.status[0] ? 38 : 0) + (mn.hint[0] ? 38 : 0) + 10;
    float x0 = 640 - MENU_W / 2, y0 = 360 - h / 2, x1 = x0 + MENU_W;
    Lpanel(x0, y0, MENU_W, h, 18);
    /* title bar */
    Lfillrect(x0 + 2, y0 + 2, x1 - 2, y0 + 52, C(110, 196, 255, 40));
    Ltext(x0 + 24, y0 + 28, mn.title, &S20, WHITE, 'l', 'm');
    if (mn.right[0]) Ltext(x1 - 24, y0 + 28, mn.right, &M13, DIM, 'r', 'm');
    float y = y0 + 64;
    keep_copy(BLANK, menu_rect(), 1);
    for (int i = 0; i < mn.n; i++, y += MENU_RH) draw_menu_row(i, x0, x1, y0, y);
    y += 8;
    if (mn.status[0]) {
        col_t sc = mn.scol == 'g' ? GOOD : mn.scol == 'w' ? WARN : mn.scol == 'b' ? BAD : WHITE;
        Ltext(640, y + 16, mn.status, &S15, sc, 'm', 'm');
        y += 38;
    }
    if (mn.hint[0]) {
        Lfillrect(x0 + 20, y, x1 - 20, y + 1, C(255, 255, 255, 30));
        Ltext(640, y + 20, mn.hint, &M13, DIM, 'm', 'm');
    }
    mn_drawn = mn;
}

/* ------------------------------------------------------------------ messages bar
   The newest autopilot message (STATUSTEXT, as in the Cockpit/Mission Planner message line) in a
   bar above the home panel. Too long to fit: it waits 1.5 s, scrolls to its end, waits 2 s.
   It hides after msg_secs (or when the scroll is done, if later). While it scrolls only this bar
   is redrawn, 15 times a second; the rest of the overlay keeps its normal rate. */
#define STAT_FAST_HZ 15
#define STAT_SPEED 70.0f        /* scroll speed, screen pixels per second */
static rect_t stat_prev, stat_now;   /* screen area the bar used on the last / this draw */
static int stat_scrolling;

static void draw_stat(double t)
{
    stat_now = (rect_t){0, 0, 0, 0};
    stat_scrolling = 0;
    if (!set_messages || !st.stxt[0] || menu_visible(t)) return;
    grp(640, 696);
    const face_t *f = sized(&S16);
    float bw = Ltext_width(&S16, st.stxt) + 64;
    if (bw > 440) bw = 440;          /* compact: long messages scroll */
    if (bw < 160) bw = 160;
    float x0 = 640 - bw / 2, y0 = 500, h = 44;
    float area = (bw - 64) * g_s, over = text_width(f, st.stxt) - area;
    if (over < 0) over = 0;
    double age = t - st.t_stxt, scroll = over / STAT_SPEED;
    double life = set_msg_secs;
    if (over > 0 && 1.5 + scroll + 2 > life) life = 1.5 + scroll + 2;
    if (age < 0 || age > life) return;
    float off = over > 0 ? clampf((float)(age - 1.5) * STAT_SPEED, 0, over) : 0;
    stat_scrolling = over > 0 && age > 1.4 && age < 1.5 + scroll + 0.3;

    int sev = st.stxt_sev;
    col_t tc = sev <= 3 ? BAD : sev == 4 ? WARN : WHITE, dc = sev <= 3 ? BAD : sev == 4 ? WARN : ACC;
    Lpanel(x0, y0, bw, h, 22);
    Lcircle(x0 + 22, y0 + 22, 5, dc);
    clip_x0 = (int)TX(x0 + 40); clip_x1 = (int)TX(x0 + bw - 24);
    fade_l = off > 0.5f ? 16 * g_s : 0;              /* fade the side where text is cut off */
    fade_r = off < over - 0.5f ? 16 * g_s : 0;
    text(TX(x0 + 40) - off, TY(y0 + 22), st.stxt, f, tc, 'l', 'm');
    clip_x0 = 0; clip_x1 = W; fade_l = fade_r = 0;

    rect_t r = {(int)floorf(TX(x0)) - 12, (int)floorf(TY(y0)) - 12, (int)ceilf(TX(x0 + bw)) + 12, (int)ceilf(TY(y0 + h)) + 14};
    if (r.x0 < 0) r.x0 = 0;
    if (r.x1 > W) r.x1 = W;
    stat_now = r;
}

static rect_t rect_union(rect_t a, rect_t b)
{
    if (a.x1 <= a.x0) return b;
    if (b.x1 <= b.x0) return a;
    return (rect_t){a.x0 < b.x0 ? a.x0 : b.x0, a.y0 < b.y0 ? a.y0 : b.y0, a.x1 > b.x1 ? a.x1 : b.x1, a.y1 > b.y1 ? a.y1 : b.y1};
}

static void fb_flush(rect_t r);
/* clear where the bar was, draw it again, push the changed area to the plane */
static void stat_redraw(double t)
{
    rect_t old = stat_prev;
    for (int y = old.y0; y < old.y1; y++) memset(cv + y * W + old.x0, 0, (old.x1 - old.x0) * 4);
    draw_stat(t);
    rect_t u = rect_union(old, stat_now);
    if (u.x1 > u.x0) fb_flush(u);
    stat_prev = stat_now;
}

static void draw_test_pattern(void)
{
    panel(40, 40, 1200, 640, 30);
    text(640, 330, "hdmi_osd test pattern", &S22, WHITE, 'm', 'm');
    text(640, 370, "If you can see this over the video, the overlay plane works.", &M18, DIM, 'm', 'm');
    circle(140, 140, 40, GOOD); circle(240, 140, 40, WARN); circle(340, 140, 40, BAD); circle(440, 140, 40, ACC);
}

/* ------------------------------------------------------------------ framebuffer output */

struct mxcfb_gbl_alpha { int enable; int alpha; };
struct mxcfb_loc_alpha { int enable; int alpha_in_pixel; unsigned long alpha_phy_addr0; unsigned long alpha_phy_addr1; };
struct mxcfb_color_key { int enable; uint32_t color_key; };
#define MXCFB_SET_GBL_ALPHA _IOW('F', 0x21, struct mxcfb_gbl_alpha)
#define MXCFB_SET_CLR_KEY   _IOW('F', 0x22, struct mxcfb_color_key)
#define MXCFB_SET_LOC_ALPHA _IOWR('F', 0x23, struct mxcfb_loc_alpha)

static int fbfd = -1;
static uint32_t *prev;   /* what the plane currently shows (W*H), for row diffs */
static int force_full;
static uint8_t *fbmem;
static struct fb_var_screeninfo vi;
static struct fb_fix_screeninfo fi;
static size_t fblen;
#define KEY565 0xF81F
#define KEY888 0xFF00FF

/* Solo-NG splash: while the VPU decodes nothing the plane shows the splash image
   (colour key off, plane alpha 0 as osd.py does), with the panels drawn on it. */
static uint16_t *splash_px;      /* fb-sized RGB565, NULL = no splash handling */
static int vid_on = 1;           /* 0 = splash mode */

static void apply_alpha_mode(void)
{
    if (fbfd < 0) return;
    if (splash_px && !vid_on) {
        struct mxcfb_color_key ck = {0, 0};
        struct mxcfb_gbl_alpha ga = {1, 0};
        if (ioctl(fbfd, MXCFB_SET_CLR_KEY, &ck) < 0) logmsg(LOG_WARNING, "SET_CLR_KEY: %s", strerror(errno));
        if (ioctl(fbfd, MXCFB_SET_GBL_ALPHA, &ga) < 0) logmsg(LOG_WARNING, "SET_GBL_ALPHA: %s", strerror(errno));
        return;
    }
    if (!strcmp(opt_alpha, "pixel")) {
        struct mxcfb_loc_alpha la = {1, 1, 0, 0};
        if (ioctl(fbfd, MXCFB_SET_LOC_ALPHA, &la) < 0) logmsg(LOG_WARNING, "SET_LOC_ALPHA: %s", strerror(errno));
    } else if (!strcmp(opt_alpha, "key")) {
        struct mxcfb_color_key ck = {1, KEY888};
        struct mxcfb_gbl_alpha ga = {1, menu_alpha && opt_global_alpha < MENU_ALPHA ? MENU_ALPHA : opt_global_alpha};
        if (ioctl(fbfd, MXCFB_SET_CLR_KEY, &ck) < 0) logmsg(LOG_WARNING, "SET_CLR_KEY: %s", strerror(errno));
        if (ioctl(fbfd, MXCFB_SET_GBL_ALPHA, &ga) < 0) logmsg(LOG_WARNING, "SET_GBL_ALPHA: %s", strerror(errno));
    }
}

static int fb_open(void)
{
    fbfd = open(opt_fb, O_RDWR);
    if (fbfd < 0) { logmsg(LOG_ERR, "open %s: %s", opt_fb, strerror(errno)); return -1; }
    if (ioctl(fbfd, FBIOGET_VSCREENINFO, &vi) < 0 || ioctl(fbfd, FBIOGET_FSCREENINFO, &fi) < 0) {
        int bpp = getenv("HDMI_OSD_FAKEFB") ? atoi(getenv("HDMI_OSD_FAKEFB")) : 0;
        if (bpp != 32 && bpp != 16) { logmsg(LOG_ERR, "fb info: %s", strerror(errno)); return -1; }
        /* test mode: a plain file stands in for a 1280x720 plane */
        memset(&vi, 0, sizeof vi); memset(&fi, 0, sizeof fi);
        vi.xres = vi.xres_virtual = W; vi.yres = vi.yres_virtual = H; vi.bits_per_pixel = bpp;
        if (bpp == 32) { vi.red = (struct fb_bitfield){16, 8, 0}; vi.green = (struct fb_bitfield){8, 8, 0};
                         vi.blue = (struct fb_bitfield){0, 8, 0}; vi.transp = (struct fb_bitfield){24, 8, 0}; }
        else { vi.red = (struct fb_bitfield){11, 5, 0}; vi.green = (struct fb_bitfield){5, 6, 0}; vi.blue = (struct fb_bitfield){0, 5, 0}; }
        fi.line_length = W * bpp / 8;
        if (ftruncate(fbfd, (off_t)fi.line_length * H) < 0) return -1;
    }
    if (vi.bits_per_pixel != 32 && vi.bits_per_pixel != 16) {
        logmsg(LOG_ERR, "unsupported fb depth %d", vi.bits_per_pixel); return -1;
    }
    fblen = fi.line_length * vi.yres_virtual;
    fbmem = mmap(NULL, fblen, PROT_READ | PROT_WRITE, MAP_SHARED, fbfd, 0);
    if (fbmem == MAP_FAILED) { logmsg(LOG_ERR, "mmap: %s", strerror(errno)); return -1; }
    prev = malloc(W * H * 4);
    if (!prev) return -1;
    memset(prev, 0xff, W * H * 4);   /* forces the first write of every row */
    logmsg(LOG_INFO, "%s: %ux%u (virt %ux%u) %ubpp line %u, alpha=%s", opt_fb, vi.xres, vi.yres,
           vi.xres_virtual, vi.yres_virtual, vi.bits_per_pixel, fi.line_length, opt_alpha);
    if (vi.bits_per_pixel == 16 && !strcmp(opt_alpha, "pixel"))
        logmsg(LOG_WARNING, "16bpp plane has no per-pixel alpha: use --alpha key");
    apply_alpha_mode();
    return 0;
}
static void fb_clear_all(void);

static inline unsigned field(unsigned v8, const struct fb_bitfield *f)
{
    return f->length ? ((v8 >> (8 - f->length)) << f->offset) : 0;
}


static void fb_flush(rect_t r)
{
    if (fbfd < 0) return;
    int key = !strcmp(opt_alpha, "key");
    /* scale if the plane is not 1280x720 (nearest neighbour; layout is 720p) */
    int fw = vi.xres, fh = vi.yres;
    int x0 = r.x0 * fw / W, x1 = r.x1 * fw / W, y0 = r.y0 * fh / H, y1 = r.y1 * fh / H;
    for (int y = y0; y < y1 && y < fh; y++) {
        uint8_t *row = fbmem + (size_t)(y + vi.yoffset) * fi.line_length;
        int sy = y * H / fh;
        if (fw == W && fh == H && !force_full) {
            size_t off = (size_t)sy * W + r.x0, n = (size_t)(r.x1 - r.x0) * 4;
            if (!memcmp(prev + off, cv + off, n)) continue;
            memcpy(prev + off, cv + off, n);
        }
        for (int x = x0; x < x1 && x < fw; x++) {
            uint32_t p = cv[sy * W + x * W / fw];
            unsigned a = p >> 24, r8 = (p >> 16) & 255, g8 = (p >> 8) & 255, b8 = p & 255;
            if (splash_px && !vid_on && vi.bits_per_pixel == 16) {
                /* splash mode: real per-pixel blend over the splash image */
                uint16_t s = splash_px[(size_t)y * fw + x];
                unsigned ia = 255 - a;
                unsigned sr = (s >> 11) << 3, sg = ((s >> 5) & 63) << 2, sb = (s & 31) << 3;
                r8 += sr * ia / 255; g8 += sg * ia / 255; b8 += sb * ia / 255;
                if (r8 > 255) r8 = 255;
                if (g8 > 255) g8 = 255;
                if (b8 > 255) b8 = 255;
                uint16_t v = (uint16_t)(((r8 >> 3) << 11) | ((g8 >> 2) << 5) | (b8 >> 3));
                ((uint16_t *)row)[x + vi.xoffset] = v;
                continue;
            }
            if (key) {
                /* no translucency: keyed-out where nearly transparent, else opaque composite over dark */
                if (a < 120) { r8 = 255; g8 = 0; b8 = 255; }   /* drops shadows too */
                else { unsigned ia = 255 - a; r8 += opt_key_bg[0] * ia / 255; g8 += opt_key_bg[1] * ia / 255; b8 += opt_key_bg[2] * ia / 255;
                       if (r8 > 255) r8 = 255;
                       if (g8 > 255) g8 = 255;
                       if (b8 > 255) b8 = 255; }
            } else if (a) { /* un-premultiply for the IPU */
                r8 = r8 * 255 / a; g8 = g8 * 255 / a; b8 = b8 * 255 / a;
                if (r8 > 255) r8 = 255;
                if (g8 > 255) g8 = 255;
                if (b8 > 255) b8 = 255;
            }
            if (vi.bits_per_pixel == 32) {
                uint32_t v = field(r8, &vi.red) | field(g8, &vi.green) | field(b8, &vi.blue) | field(a, &vi.transp);
                ((uint32_t *)row)[x + vi.xoffset] = v;
            } else {
                uint16_t v = key && r8 == 255 && g8 == 0 && b8 == 255 ? KEY565
                           : (uint16_t)(field(r8, &vi.red) | field(g8, &vi.green) | field(b8, &vi.blue));
                ((uint16_t *)row)[x + vi.xoffset] = v;
            }
        }
    }
}

static void fb_clear_all(void)
{
    if (fbfd < 0) return;
    memset(cv, 0, W * H * 4);
    rect_t all = {0, 0, W, H};
    force_full = 1;
    fb_flush(all);
    force_full = 0;
    if (prev) memset(prev, 0, W * H * 4);
}

/* Solo-NG splash file: raw RGB565 at the plane's size (start-video.sh unpacks it) */
static void load_splash(void)
{
    if (!opt_splash || fbfd < 0 || vi.bits_per_pixel != 16) return;
    size_t n = (size_t)vi.xres * vi.yres;
    uint16_t *px = malloc(n * 2);
    int fd = open(opt_splash, O_RDONLY);
    if (px && fd >= 0 && read(fd, px, n * 2) == (ssize_t)(n * 2)) {
        splash_px = px;
        vid_on = 0;
        logmsg(LOG_INFO, "splash %s while no video", opt_splash);
    } else {
        logmsg(LOG_WARNING, "splash %s: not a %ux%u RGB565 image", opt_splash, vi.xres, vi.yres);
        free(px);
    }
    if (fd >= 0) close(fd);
}

/* decoded-frame counter: VPU_CODEC_IRQ in /proc/interrupts (as osd.py) */
static long vpu_irqs(void)
{
    FILE *f = fopen(opt_irq_file, "r");
    char line[256];
    long v = -1;
    if (!f) return -1;
    while (fgets(line, sizeof line, f))
        if (strstr(line, "VPU_CODEC_IRQ")) { char *c = strchr(line, ':'); if (c) v = strtol(c + 1, NULL, 10); break; }
    fclose(f);
    return v;
}

/* ------------------------------------------------------------------ preview output */

static uint8_t *bgimg;

static void load_bg(void)
{
    FILE *f = fopen(opt_bg, "rb");
    int w, h, mx;
    if (!f || fscanf(f, "P6 %d %d %d", &w, &h, &mx) != 3 || w != W || h != H) {
        fprintf(stderr, "bad background %s (need 1280x720 P6)\n", opt_bg); exit(2);
    }
    fgetc(f);
    bgimg = malloc(W * H * 3);
    if (fread(bgimg, 1, W * H * 3, f) != W * H * 3) { fprintf(stderr, "short bg\n"); exit(2); }
    fclose(f);
}

static void write_ppm(void)
{
    char tmp[512];
    snprintf(tmp, sizeof tmp, "%s.tmp", opt_ppm);
    FILE *f = fopen(tmp, "wb");
    if (!f) return;
    fprintf(f, "P6 %d %d 255\n", W, H);
    for (int i = 0; i < W * H; i++) {
        uint32_t p = cv[i];
        unsigned a = p >> 24, ia = 255 - a;
        uint8_t px[3];
        int key = !strcmp(opt_alpha, "key");
        for (int k = 0; k < 3; k++) {
            unsigned s = (p >> (16 - 8 * k)) & 255, d = bgimg ? bgimg[i * 3 + k] : 0;
            if (key) {   /* as the IPU shows it: keyed-out, else over the panel shade, at the plane opacity */
                unsigned o = s + opt_key_bg[k] * ia / 255;
                if (o > 255) o = 255;
                px[k] = (uint8_t)(a < 120 ? d : (o * opt_global_alpha + d * (255 - opt_global_alpha)) / 255);
            } else px[k] = (uint8_t)(s + d * ia / 255);
        }
        fwrite(px, 1, 3, f);
    }
    fclose(f);
    rename(tmp, opt_ppm);
}

/* ------------------------------------------------------------------ inputs */

static int open_sniffer(int port)
{
    int fd = socket(AF_PACKET, SOCK_DGRAM, htons(ETH_P_IP));
    if (fd < 0) { logmsg(LOG_ERR, "packet socket: %s", strerror(errno)); return -1; }
    /* BPF (offsets from the IP header): IPv4, UDP, not a fragment, dst port == port */
    struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, 0), BPF_STMT(BPF_ALU | BPF_RSH | BPF_K, 4),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 4, 0, 8),
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, 9), BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 17, 0, 6),
        BPF_STMT(BPF_LD | BPF_H | BPF_ABS, 6), BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, 0x1fff, 4, 0),
        BPF_STMT(BPF_LDX | BPF_B | BPF_MSH, 0), BPF_STMT(BPF_LD | BPF_H | BPF_IND, 2),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (unsigned)port, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, 2048), BPF_STMT(BPF_RET | BPF_K, 0),
    };
    struct sock_fprog prog = {sizeof(code) / sizeof(code[0]), code};
    if (setsockopt(fd, SOL_SOCKET, SO_ATTACH_FILTER, &prog, sizeof prog) < 0)
        logmsg(LOG_WARNING, "BPF attach: %s", strerror(errno));
    struct sockaddr_ll sll = {0};
    sll.sll_family = AF_PACKET; sll.sll_protocol = htons(ETH_P_IP); sll.sll_ifindex = if_nametoindex("lo");
    if (bind(fd, (struct sockaddr *)&sll, sizeof sll) < 0) {
        logmsg(LOG_ERR, "bind lo: %s", strerror(errno)); close(fd); return -1;
    }
    return fd;
}

static void read_sniffer(int fd)
{
    uint8_t buf[2048];
    struct sockaddr_ll from;
    socklen_t fl = sizeof from;
    int n = recvfrom(fd, buf, sizeof buf, MSG_DONTWAIT, (struct sockaddr *)&from, &fl);
    if (n < 28 || from.sll_pkttype == PACKET_OUTGOING) return; /* lo shows each packet twice */
    int ihl = (buf[0] & 15) * 4;
    if (n < ihl + 8) return;
    mav_feed(buf + ihl + 8, n - ihl - 8);
}

static int open_udp(int port)
{
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in a = {0};
    a.sin_family = AF_INET; a.sin_port = htons(port); a.sin_addr.s_addr = htonl(INADDR_ANY);
    if (fd < 0 || bind(fd, (struct sockaddr *)&a, sizeof a) < 0) {
        logmsg(LOG_ERR, "udp %d: %s", port, strerror(errno)); if (fd >= 0) close(fd); return -1;
    }
    return fd;
}

/* ------------------------------------------------------------------ main */

static volatile sig_atomic_t quit;
static void on_sig(int s) { (void)s; quit = 1; }

static int hdmi_plugged(void)
{
    char b[32] = {0};
    int fd = open(opt_cable, O_RDONLY);
    if (fd < 0) return 1;
    int n = read(fd, b, sizeof b - 1);
    close(fd);
    return !(n > 0 && !strncmp(b, "plugout", 7));
}

/* settings.conf (written by SoloWebUtility2, re-read whenever it changes):
     enabled=1          0 = overlay hidden (video keeps playing)
     opacity=65         percent, 10-100
     size=medium        small | medium | large
     units=metric       metric | imperial
   Missing keys keep the command-line values. */
static time_t set_mtime = -1;
static off_t set_size = -1;

static int load_settings(void)   /* returns 1 if the text size changed */
{
    struct stat sb;
    if (!opt_settings || stat(opt_settings, &sb) < 0) {
        if (set_mtime != -1) { set_mtime = -1; set_enabled = 1; logmsg(LOG_INFO, "settings file gone: enabled"); }
        return 0;
    }
    if (sb.st_mtime == set_mtime && sb.st_size == set_size) return 0;
    set_mtime = sb.st_mtime; set_size = sb.st_size;
    FILE *f = fopen(opt_settings, "r");
    if (!f) return 0;
    char line[256];
    int old_size = g_size, old_alpha = opt_global_alpha, old_nopanel = opt_nopanel;
    int old_bg[3] = {opt_key_bg[0], opt_key_bg[1], opt_key_bg[2]};
    opt_dist_ft = opt_speed_u = -1;   /* empty OSD_*_UNIT = follow OSD_UNITS */
    opt_nopanel = 0;
    opt_batt_type = opt_batt_cells = 0;
    set_link = 1;
    while (fgets(line, sizeof line, f)) {
        char k[32], v[64];
        if (sscanf(line, " %31[A-Za-z0-9_] = %63s", k, v) != 2) continue;
        /* Solo-NG openipc.conf (shell syntax): "KEY=   # comment" is empty, strip quotes */
        if (v[0] == '#') v[0] = 0;
        if (v[0] == '"' || v[0] == '\'') {
            char q = v[0], *e = strchr(v + 1, q);
            if (e) *e = 0;
            memmove(v, v + 1, strlen(v));
        }
        if (!strncmp(k, "OSD_", 4)) {
            const char *n = k + 4;
            if (!strcmp(n, "OPACITY")) { int pc = atoi(v); if (pc < 10) pc = 10; if (pc > 100) pc = 100; opt_global_alpha = (pc * 255 + 50) / 100; }
            else if (!strcmp(n, "TEXT_SIZE")) g_size = !strcmp(v, "s") ? 0 : !strcmp(v, "l") ? 2 : 1;
            else if (!strcmp(n, "UNITS")) opt_imperial = !strcmp(v, "imperial");
            else if (!strcmp(n, "DIST_UNIT")) opt_dist_ft = !strcmp(v, "ft") ? 1 : !strcmp(v, "m") ? 0 : -1;
            else if (!strcmp(n, "SPEED_UNIT")) opt_speed_u = !strcmp(v, "ms") ? 0 : !strcmp(v, "kmh") ? 1 : !strcmp(v, "mph") ? 2 : !strcmp(v, "kn") ? 3 : -1;
            else if (!strcmp(n, "BATT_TYPE")) opt_batt_type = !strcmp(v, "lipo") ? 1 : !strcmp(v, "liion") ? 2 : 0;
            else if (!strcmp(n, "BATT_CELLS")) { opt_batt_cells = atoi(v); if (opt_batt_cells < 0 || opt_batt_cells > 14) opt_batt_cells = 0; }
            else if (!strcmp(n, "MESSAGES")) set_messages = atoi(v) != 0;
            else if (!strcmp(n, "LINK")) set_link = atoi(v) != 0;
            else if (!strcmp(n, "BG")) {
                /* panel shade (key mode): what the see-through part of a panel is mixed with */
                static const struct { const char *n; int c[3]; } sh[] = {
                    {"dark", {70, 78, 94}}, {"grey", {118, 124, 136}}, {"blue", {46, 78, 140}}, {"none", {70, 78, 94}}};
                for (unsigned i = 0; i < sizeof sh / sizeof sh[0]; i++)
                    if (!strcmp(v, sh[i].n)) memcpy(opt_key_bg, sh[i].c, sizeof opt_key_bg);
                opt_nopanel = !strcmp(v, "none");
            }
            continue;
        }
        if (!strcmp(k, "enabled")) set_enabled = atoi(v) != 0;
        else if (!strcmp(k, "opacity")) { int pc = atoi(v); if (pc < 10) pc = 10; if (pc > 100) pc = 100; opt_global_alpha = (pc * 255 + 50) / 100; }
        else if (!strcmp(k, "size")) g_size = !strcmp(v, "small") ? 0 : !strcmp(v, "large") ? 2 : 1;
        else if (!strcmp(k, "units")) opt_imperial = !strcmp(v, "imperial");
        else if (!strcmp(k, "messages")) set_messages = atoi(v) != 0;
        else if (!strcmp(k, "msg_secs")) { set_msg_secs = atoi(v); if (set_msg_secs < 3) set_msg_secs = 3; if (set_msg_secs > 60) set_msg_secs = 60; }
    }
    fclose(f);
    logmsg(LOG_INFO, "settings: enabled=%d opacity=%d size=%d units=%s messages=%d/%ds", set_enabled,
           (opt_global_alpha * 100 + 127) / 255, g_size, opt_imperial ? "imperial" : "metric", set_messages, set_msg_secs);
    if (old_alpha != opt_global_alpha) apply_alpha_mode();
    /* 1 = repaint everything (layout, panels or panel shade changed) */
    return old_size != g_size || old_nopanel != opt_nopanel || memcmp(old_bg, opt_key_bg, sizeof old_bg) != 0;
}

static void usage(void)
{
    fprintf(stderr,
        "hdmi_osd [options]\n"
        "  --fb DEV            framebuffer plane to draw on (e.g. /dev/fb0); none = no output\n"
        "  --alpha pixel|key|none   how the plane is blended over the video (default pixel)\n"
        "  --global-alpha N    plane opacity 0-255 in key mode (default 255)\n"
        "  --key-bg R,G,B      key mode panel shade (default 70,78,94; lower = darker)\n"
        "  --sniff-port N      copy MAVLink sent to 127.0.0.1:N (tlog, default 14583; 0 = off)\n"
        "  --udp N             also read MAVLink from UDP port N\n"
        "  --extras-port N     SoloWebUtility2 extras port (default 14591; 0 = off)\n"
        "  --imperial          feet and mph\n"
        "  --hz N              redraw rate (default 5)\n"
        "  --cpu-limit PCT     slow down above this CPU use (default 10)\n"
        "  --disable-file F    idle while F exists (default /log/hdmi_osd.disable)\n"
        "  --settings F        live settings file (default /log/hdmi_osd/settings.conf; none = off)\n"
        "  --size small|medium|large   text size (default medium)\n"
        "  --test-pattern      draw a test card instead of telemetry\n"
        "  --ppm FILE [--bg FILE.ppm]  write preview frames (testing)\n"
        "  --once              draw one frame and exit\n"
        "  --wfb-log FILE      Solo-NG: video link panel from this wfb_rx -l log\n"
        "  --splash FILE       Solo-NG: raw RGB565 plane image shown while the VPU decodes nothing\n"
        "  --hold              video gone after it ran: keep its last picture and the last values, with a\n"
        "                      SIGNAL LOST label, instead of the splash\n"
        "  --irq-file FILE     instead of /proc/interrupts (testing)\n"
        "  --demo              moving sample values instead of telemetry\n"
        "  --menu-file FILE    draw this settings-menu message (previews)\n"
        "  -v                  log to stderr\n");
    exit(2);
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
#define ARG (i + 1 < argc ? argv[++i] : (usage(), ""))
        if (!strcmp(a, "--fb")) opt_fb = ARG;
        else if (!strcmp(a, "--alpha")) opt_alpha = ARG;
        else if (!strcmp(a, "--global-alpha")) opt_global_alpha = atoi(ARG);
        else if (!strcmp(a, "--key-bg")) { if (sscanf(ARG, "%d,%d,%d", &opt_key_bg[0], &opt_key_bg[1], &opt_key_bg[2]) != 3) usage(); }
        else if (!strcmp(a, "--sniff-port")) opt_sniff_port = atoi(ARG);
        else if (!strcmp(a, "--udp")) opt_udp_port = atoi(ARG);
        else if (!strcmp(a, "--extras-port")) opt_extras_port = atoi(ARG);
        else if (!strcmp(a, "--imperial")) opt_imperial = 1;
        else if (!strcmp(a, "--hz")) opt_hz = atoi(ARG);
        else if (!strcmp(a, "--cpu-limit")) opt_cpu_limit = atoi(ARG);
        else if (!strcmp(a, "--disable-file")) opt_disable_file = ARG;
        else if (!strcmp(a, "--cable-file")) opt_cable = ARG;
        else if (!strcmp(a, "--settings")) { opt_settings = ARG; if (!strcmp(opt_settings, "none")) opt_settings = NULL; }
        else if (!strcmp(a, "--size")) { const char *v = ARG; g_size = !strcmp(v, "small") ? 0 : !strcmp(v, "large") ? 2 : 1; }
        else if (!strcmp(a, "--test-pattern")) opt_test_pattern = 1;
        else if (!strcmp(a, "--ppm")) opt_ppm = ARG;
        else if (!strcmp(a, "--bg")) opt_bg = ARG;
        else if (!strcmp(a, "--once")) opt_once = 1;
        else if (!strcmp(a, "--reassert")) opt_reassert = atoi(ARG);
        else if (!strcmp(a, "--wfb-log")) opt_wfb_log = ARG;
        else if (!strcmp(a, "--splash")) opt_splash = ARG;
        else if (!strcmp(a, "--hold")) opt_hold = 1;
        else if (!strcmp(a, "--irq-file")) opt_irq_file = ARG;
        else if (!strcmp(a, "--demo")) opt_demo = 1;
        else if (!strcmp(a, "--menu-file")) opt_menu_file = ARG;
        else if (!strcmp(a, "-v")) opt_verbose++;
        else usage();
    }
    if (opt_hz < 1) opt_hz = 1;
    if (opt_hz > 15) opt_hz = 15;

    openlog("hdmi_osd", LOG_NDELAY, LOG_LOCAL3);
    if (nice(10) == -1 && errno) logmsg(LOG_WARNING, "nice failed");
    signal(SIGINT, on_sig); signal(SIGTERM, on_sig); signal(SIGHUP, on_sig);
    st.batt_pct = -1; st.hdop = -1.0f;

    cv = calloc(W * H, 4);
    if (!cv) return 1;
    if (opt_bg) load_bg();
    load_settings();
    layout_slots();
    if (opt_fb) { if (fb_open() < 0) return 1; load_splash(); apply_alpha_mode(); fb_clear_all(); }
    long irq_last = splash_px || opt_hold ? vpu_irqs() : -1;
    int had_video = 0;           /* opt_hold: there is a picture to keep */
    double irq_t = -10, irq_check = 0;

    int sfd = opt_sniff_port ? open_sniffer(opt_sniff_port) : -1;
    int ufd = opt_udp_port ? open_udp(opt_udp_port) : -1;
    int efd = opt_extras_port ? open_udp(opt_extras_port) : -1;

    if (opt_menu_file) {
        FILE *mf = fopen(opt_menu_file, "r");
        static char mb[4096];
        if (mf) { size_t n = fread(mb, 1, sizeof mb - 1, mf); mb[n] = 0; fclose(mf); menu_feed(mb); }
    }
    int menu_prev = 0;
    double period = 1.0 / opt_hz, next = now_s(), next_fast = 0, last_cpu_t = now_s(), last_assert = now_s();
    double cpu0 = cpu_s();       /* not the start-up work: it tripped the guard every time */
    int cpu_menu = 0;            /* the menu was up at the last CPU check or since */
    int idle = 0;
    logmsg(LOG_INFO, "started (fb=%s sniff=%d udp=%d extras=%d)", opt_fb ? opt_fb : "none",
           opt_sniff_port, opt_udp_port, opt_extras_port);

    while (!quit) {
        struct pollfd p[3];
        int np = 0;
        if (sfd >= 0) p[np++] = (struct pollfd){sfd, POLLIN, 0};
        if (ufd >= 0) p[np++] = (struct pollfd){ufd, POLLIN, 0};
        if (efd >= 0) p[np++] = (struct pollfd){efd, POLLIN, 0};
        double t = now_s();
        double wake = next;
        if (stat_scrolling && !idle && next_fast < wake) wake = next_fast;
        int to = opt_once ? 0 : (int)((wake - t) * 1000);
        if (to < 0) to = 0;
        if (np && poll(p, np, to) > 0) {
            for (int k = 0; k < np; k++) {
                if (!(p[k].revents & POLLIN)) continue;
                if (p[k].fd == sfd) read_sniffer(sfd);
                else for (int m = 0; m < 50; m++) {      /* all that wait: only the newest menu page is drawn */
                    char buf[2048];
                    struct sockaddr_in from = {0};
                    socklen_t fl = sizeof from;
                    int n = recvfrom(p[k].fd, buf, sizeof buf - 1, MSG_DONTWAIT, (struct sockaddr *)&from, &fl);
                    if (n <= 0) break;
                    if (p[k].fd == ufd) mav_feed((uint8_t *)buf, n);
                    else { buf[n] = 0; extras_feed(buf, ntohl(from.sin_addr.s_addr) >> 24 == 127); }
                }
            }
        } else if (!np && to > 0) {
            usleep(to * 1000);
        }
        t = now_s();
        if (menu_dirty && !idle) {                 /* menu input: show it now, not at the next tick */
            if (menu_prev && keep_ok[UNDER] && menu_visible(t) && t < next && !opt_test_pattern) {
                double d0 = now_s(), dc0 = cpu_s();
                rect_t mr = menu_rect();
                if (!draw_menu_step()) {
                    keep_copy(UNDER, mr, 0);
                    draw_menu();
                    fb_flush(mr);
                }
                menu_dirty = 0;
                if (opt_ppm) write_ppm();
                if (opt_verbose > 1) fprintf(stderr, "draw step %.1f ms, cpu %.1f ms\n", (now_s() - d0) * 1e3, (cpu_s() - dc0) * 1e3);
                continue;
            }
            next = t;
        }
        if (t < next && !opt_once) {
            if (stat_scrolling && !idle && t >= next_fast) {   /* scrolling message: only its bar */
                next_fast = t + 1.0 / STAT_FAST_HZ;
                stat_redraw(t);
                if (opt_ppm) write_ppm();
            }
            continue;
        }
        next_fast = t + 1.0 / STAT_FAST_HZ;
        next += period;
        if (next < t) next = t + period;
        if (menu_visible(t) && next < t + 0.5) next = t + 0.5;   /* the panels can wait a little for the menu */

        /* live settings, off switch, cable */
        if (load_settings()) {
            layout_slots();
            memset(cv, 0, W * H * 4);
            stat_prev = (rect_t){0, 0, 0, 0};
            if (!idle) { rect_t all = {0, 0, W, H}; force_full = 1; fb_flush(all); force_full = 0; }
            if (prev) memset(prev, 0xff, W * H * 4);
        }
        /* Solo-NG: splash while nothing is decoded, colour key over the video while it is */
        int full = 0;
        if ((splash_px || opt_hold) && t >= irq_check) {
            irq_check = t + 0.5;
            long irq = vpu_irqs();
            if (irq != irq_last) { irq_last = irq; irq_t = t; had_video = 1; }
            int want = t - irq_t < 1.5;
            if (opt_hold && had_video) {
                /* hdmiout leaves its last picture in the video plane: keep it uncovered */
                if (!want != (video_lost > 0)) logmsg(LOG_INFO, "video %s", want ? "back" : "lost: last picture stays");
                video_lost = want ? 0 : irq_t;
                want = 1;
            }
            if (splash_px && want != vid_on) {
                vid_on = want;
                logmsg(LOG_INFO, "video %s", vid_on ? "on: colour key" : "off: splash");
                full = 1;
            }
        }
        int sig_lost = (splash_px && !vid_on) || video_lost > 0 || (st.t_hb > 0 && t - st.t_hb >= 3);
        int off = !set_enabled || (access(opt_disable_file, F_OK) == 0 && !sig_lost) || !hdmi_plugged();
        if (off) {
            if (!idle) {
                fb_clear_all();
                if (fbfd >= 0 && !strcmp(opt_alpha, "key")) {
                    struct mxcfb_gbl_alpha ga = {1, 0};
                    ioctl(fbfd, MXCFB_SET_GBL_ALPHA, &ga);
                }
                logmsg(LOG_INFO, "idle (disabled or HDMI unplugged)");
            }
            idle = 1; keep_ok[UNDER] = keep_ok[BLANK] = 0;
            stat_prev = (rect_t){0, 0, 0, 0}; stat_scrolling = 0;
            next = t + 1.0;
            continue;
        }
        if (idle) { logmsg(LOG_INFO, "active"); apply_alpha_mode(); last_assert = t; if (prev) memset(prev, 0xff, W * H * 4); full = 1; }
        else if (full) { apply_alpha_mode(); last_assert = t; }
        idle = 0;
        if (opt_reassert > 0 && t - last_assert > opt_reassert) { apply_alpha_mode(); last_assert = t; }

        if (opt_demo) demo_values(t);
        wfb_log_poll(t);

        /* settings menu: its area is cleared and pushed while it shows and once after */
        int mv = menu_visible(t);
        rect_t mr = menu_rect();
        if (mv != menu_prev) {
            menu_alpha = mv; apply_alpha_mode(); last_assert = t;
            setpriority(PRIO_PROCESS, 0, mv ? 0 : 10);      /* someone is waiting for the menu */
            keep_ok[UNDER] = keep_ok[BLANK] = 0;
        }

        /* draw */
        double d0 = now_s(), dc0 = cpu_s();
        int was_dirty = menu_dirty;
        for (int k = 0; k < NSLOT; k++)
            for (int y = slot[k].y0; y < slot[k].y1; y++) memset(cv + y * W + slot[k].x0, 0, (slot[k].x1 - slot[k].x0) * 4);
        if (mv || menu_prev)
            for (int y = mr.y0; y < mr.y1; y++) memset(cv + y * W + mr.x0, 0, (mr.x1 - mr.x0) * 4);
        if (opt_test_pattern) { memset(cv, 0, W * H * 4); draw_test_pattern(); }
        else draw_frame(t);
        if (mv && !opt_test_pattern) {
            keep_copy(UNDER, mr, 1);
            draw_menu();
            stat_prev = (rect_t){0, 0, 0, 0};   /* the bar sat inside the cleared menu area */
            stat_scrolling = 0;
        }
        if (opt_test_pattern) { rect_t all = {0, 0, W, H}; fb_flush(all); }
        else if (full) {   /* new background (splash <-> key): repaint the whole plane */
            if (!mv) stat_redraw(t);
            rect_t all = {0, 0, W, H};
            force_full = 1; fb_flush(all); force_full = 0;
            if (prev) memcpy(prev, cv, (size_t)W * H * 4);
        }
        else {
            for (int k = 0; k < NSLOT; k++) fb_flush(slot[k]);
            if (mv || menu_prev) fb_flush(mr);
            if (!mv) stat_redraw(t);
        }
        menu_prev = mv;
        if (mv) cpu_menu = 1;
        menu_dirty = 0;
        if (opt_verbose > 1) fprintf(stderr, "draw%s %.1f ms, cpu %.1f ms\n", was_dirty ? " menu" : "", (now_s() - d0) * 1e3, (cpu_s() - dc0) * 1e3);
        if (opt_ppm) write_ppm();
        if (opt_once) break;

        /* CPU guard */
        if (t - last_cpu_t > 10) {
            double cpu = cpu_s();
            double pct = (cpu - cpu0) / (t - last_cpu_t) * 100;
            if (menu_visible(t) || cpu_menu) {
                cpu_menu = menu_visible(t);      /* the menu's work says nothing about the panels */
            } else if (pct < opt_cpu_limit / 2.0 && period > 1.0 / opt_hz * 1.5) {
                period /= 2;
                logmsg(LOG_INFO, "CPU %.1f%%: redraw every %.2f s again", pct, period);
            } else if (pct > opt_cpu_limit && period < 2) {
                period *= 2;
                logmsg(LOG_WARNING, "CPU %.1f%% > %d%%: redraw every %.2f s", pct, opt_cpu_limit, period);
            } else if (opt_verbose) {
                logmsg(LOG_INFO, "CPU %.1f%%", pct);
            }
            cpu0 = cpu; last_cpu_t = t;
        }
    }
    if (splash_px) { vid_on = 0; apply_alpha_mode(); }   /* leave the splash on the plane, as osd.py */
    fb_clear_all();
    if (fbfd >= 0 && !strcmp(opt_alpha, "key")) {
        /* hand the plane back the way hdmiout leaves it: key off, graphics plane hidden */
        struct mxcfb_color_key ck = {0, KEY888};
        struct mxcfb_gbl_alpha ga = {1, 0};
        ioctl(fbfd, MXCFB_SET_CLR_KEY, &ck);
        ioctl(fbfd, MXCFB_SET_GBL_ALPHA, &ga);
    }
    logmsg(LOG_INFO, "stopped");
    return 0;
}
