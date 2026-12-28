/*
 * rc_tx - the controller's stick sender, on its own (Solo-NG / OpenIPC camera mode).
 *
 * Why (Jon, 2026-12-18): the sticks used to go out from rc_bridge.py's one main loop,
 * which also writes logs, saves the last position, runs the HDMI menu, the DVR and the
 * screen. On the bench that loop sometimes waited 0.5-1.4 s on the controller's flash,
 * and the sticks waited with it; in flight one pause passed RC_OVERRIDE_TIME (1 s) and the
 * copter went to RTL. This program does only the stick path, at real-time priority, with
 * its memory locked, and never touches storage:
 *
 *   stm32 RC frames  127.0.0.1:IN   (26 bytes <u64 ts_us><u16 seq><8 x u16 ch>, ~50 Hz;
 *                                     start-rc.sh DNATs stm32's 5005 here)
 *       -> RC_CHANNELS_OVERRIDE (#70, MAVLink v1) -> 127.0.0.1:OUT  (wfb_tx -u, the uplink)
 *       -> each frame also, unchanged       -> 127.0.0.1:FWD  (rc_bridge.py: menu, activity)
 *
 * What the 8 channels are made of is rc_bridge.py's business (RC_MAP, trim, scale,
 * reverse, the mode slot, button-held channels, the HDMI menu centring roll / pitch).
 * It sends a "plan" to 127.0.0.1:CTL when that changes and every 0.5 s:
 *
 *   P <tsys> <tcomp> <sysid> <compid> <stale_ms> <rate_hz> <lo> <hi> <spec1> .. <spec8>
 *     spec  x<value>                         this value as it is (0 release, 65535 ignore,
 *                                            a button-held PWM)
 *           s<idx>,<off>,<scale>,<rev>,<trim> stick channel idx (0-7) + off
 *           v<value>,<scale>,<rev>,<trim>      a fixed value (mode PWM, RC_MAP number)
 *     then, as RcMapper.channels(): v = 1500 + (v - 1500) * scale / 100.0; reversed
 *     v = 3000 - v; round (half away from zero) + trim; clamp to lo..hi.
 *
 * Until the first plan arrives nothing is sent. The last plan stays in force if
 * rc_bridge.py stops or stalls, so the sticks keep going. As before, nothing is sent
 * once the newest stick frame is older than stale_ms (the STM32 stops sending when a
 * stick reads invalid): the vehicle then falls back to RC_OVERRIDE_TIME / failsafe.
 *
 * Timing as rc_bridge.py had it: an override goes out at once for a new stick frame
 * (at most rate / 0.6), and every 1/rate s the last one is repeated.
 *
 * Status: STATUS file (default /var/run/solo-openipc-rctx.status), rewritten each second.
 *
 * Standard C, no dependencies; built static for the controller (build/rc_tx/Makefile).
 */
#include <errno.h>
#include <math.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <poll.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define NCH 8
#define FRAME_LEN 26

enum { K_NONE, K_FIXED_OUT, K_STICK, K_VALUE };

struct spec {
    int kind;
    int a;          /* x: output value; s: stick index; v: value */
    int off;        /* s: added to the stick value (paddle 0-1000 -> 1000-2000) */
    int scale, rev, trim;
};

struct plan {
    int valid;
    int tsys, tcomp, sysid, compid;
    int stale_ms, rate_hz, lo, hi;
    struct spec ch[NCH];
};

static volatile sig_atomic_t stop_now;
static void on_term(int sig) { (void)sig; stop_now = 1; }

static void logf_(const char *fmt, ...)
{
    va_list ap;
    time_t t = time(NULL);
    struct tm tm;
    char ts[16];
    localtime_r(&t, &tm);
    strftime(ts, sizeof ts, "%H:%M:%S", &tm);
    fprintf(stderr, "%s rc_tx: ", ts);
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

static double mono(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static uint16_t x25(const uint8_t *p, size_t n, uint16_t crc)
{
    while (n--) {
        uint8_t t = *p++ ^ (uint8_t)(crc & 0xff);
        t ^= (uint8_t)(t << 4);
        crc = (crc >> 8) ^ ((uint16_t)t << 8) ^ ((uint16_t)t << 3) ^ (t >> 4);
    }
    return crc;
}

/* Python 2's round(): half away from zero */
static long py_round(double v) { return v >= 0 ? (long)floor(v + 0.5) : (long)ceil(v - 0.5); }

/* RcMapper.channels() for one plan and one stick frame. Exported for the test build. */
void plan_channels(const struct plan *pl, const uint16_t raw[NCH], uint16_t out[NCH])
{
    for (int i = 0; i < NCH; i++) {
        const struct spec *s = &pl->ch[i];
        long src;
        if (s->kind == K_FIXED_OUT) {
            out[i] = (uint16_t)s->a;
            continue;
        }
        if (s->kind == K_STICK)
            src = (long)raw[s->a] + s->off;
        else if (s->kind == K_VALUE)
            src = s->a;
        else {
            out[i] = 65535;
            continue;
        }
        /* same operations, same order as Python: int multiply, then / 100.0 */
        double v = 1500 + (double)((src - 1500) * s->scale) / 100.0;
        if (s->rev)
            v = 3000 - v;
        long r = py_round(v) + s->trim;
        if (r < pl->lo) r = pl->lo;
        if (r > pl->hi) r = pl->hi;
        out[i] = (uint16_t)r;
    }
}

static int parse_spec(const char *t, struct spec *s)
{
    memset(s, 0, sizeof *s);
    if (t[0] == 'x') {
        s->kind = K_FIXED_OUT;
        return sscanf(t + 1, "%d", &s->a) == 1 && s->a >= 0 && s->a <= 65535 ? 0 : -1;
    }
    if (t[0] == 's') {
        s->kind = K_STICK;
        if (sscanf(t + 1, "%d,%d,%d,%d,%d", &s->a, &s->off, &s->scale, &s->rev, &s->trim) != 5)
            return -1;
        return s->a >= 0 && s->a < NCH ? 0 : -1;
    }
    if (t[0] == 'v') {
        s->kind = K_VALUE;
        return sscanf(t + 1, "%d,%d,%d,%d", &s->a, &s->scale, &s->rev, &s->trim) == 4 ? 0 : -1;
    }
    return -1;
}

/* "P ..." -> plan; 0 on success, the plan is left alone on any error. Exported for tests. */
int parse_plan(const char *msg, struct plan *pl)
{
    struct plan p;
    char buf[1024], *tok, *save = NULL;
    int n = 0;
    if (strlen(msg) >= sizeof buf)
        return -1;
    strcpy(buf, msg);
    memset(&p, 0, sizeof p);
    for (tok = strtok_r(buf, " \t\r\n", &save); tok; tok = strtok_r(NULL, " \t\r\n", &save), n++) {
        if (n == 0) {
            if (strcmp(tok, "P"))
                return -1;
            continue;
        }
        if (n <= 8) {
            int *f[] = {&p.tsys, &p.tcomp, &p.sysid, &p.compid, &p.stale_ms, &p.rate_hz, &p.lo, &p.hi};
            char *end;
            long v = strtol(tok, &end, 10);
            if (*end)
                return -1;
            *f[n - 1] = (int)v;
            continue;
        }
        if (n > 8 + NCH || parse_spec(tok, &p.ch[n - 9]))
            return -1;
    }
    if (n != 9 + NCH || p.rate_hz < 1 || p.rate_hz > 200 || p.stale_ms < 20 || p.lo > p.hi)
        return -1;
    p.valid = 1;
    *pl = p;
    return 0;
}

/* MAVLink v1 RC_CHANNELS_OVERRIDE (#70, CRC_EXTRA 124). Exported for tests. */
size_t rc_override_frame(const struct plan *pl, uint8_t seq, const uint16_t ch[NCH], uint8_t *f)
{
    uint8_t *p = f + 6;
    f[0] = 0xfe;
    f[1] = 18;
    f[2] = seq;
    f[3] = (uint8_t)pl->sysid;
    f[4] = (uint8_t)pl->compid;
    f[5] = 70;
    for (int i = 0; i < NCH; i++) {
        p[2 * i] = ch[i] & 0xff;
        p[2 * i + 1] = ch[i] >> 8;
    }
    p[16] = (uint8_t)pl->tsys;
    p[17] = (uint8_t)pl->tcomp;
    uint16_t crc = x25(f + 1, 5 + 18, 0xffff);
    uint8_t extra = 124;
    crc = x25(&extra, 1, crc);
    f[24] = crc & 0xff;
    f[25] = crc >> 8;
    return 26;
}

static int udp_bind(int port)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in a;
    if (s < 0)
        return -1;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(s, (struct sockaddr *)&a, sizeof a)) {
        close(s);
        return -1;
    }
    return s;
}

static struct sockaddr_in local(int port)
{
    struct sockaddr_in a;
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    return a;
}

#ifndef RC_TX_NO_MAIN
static void usage(void)
{
    fprintf(stderr, "usage: rc_tx [--in 15005] [--out 14560] [--fwd 15007] [--ctl 15008]\n"
                    "             [--status FILE] [--prio 40 (0: normal scheduling)]\n");
    exit(2);
}

int main(int argc, char **argv)
{
    int in_port = 15005, out_port = 14560, fwd_port = 15007, ctl_port = 15008, prio = 40;
    const char *status = "/var/run/solo-openipc-rctx.status";
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (i + 1 >= argc)
            usage();
        if (!strcmp(a, "--in")) in_port = atoi(argv[++i]);
        else if (!strcmp(a, "--out")) out_port = atoi(argv[++i]);
        else if (!strcmp(a, "--fwd")) fwd_port = atoi(argv[++i]);
        else if (!strcmp(a, "--ctl")) ctl_port = atoi(argv[++i]);
        else if (!strcmp(a, "--status")) status = argv[++i];
        else if (!strcmp(a, "--prio")) prio = atoi(argv[++i]);
        else usage();
    }
    signal(SIGTERM, on_term);
    signal(SIGINT, on_term);
    signal(SIGPIPE, SIG_IGN);

    int in = udp_bind(in_port), ctl = udp_bind(ctl_port), out = socket(AF_INET, SOCK_DGRAM, 0);
    if (in < 0 || ctl < 0 || out < 0) {
        logf_("bind %d / %d failed: %s", in_port, ctl_port, strerror(errno));
        return 1;
    }
    struct sockaddr_in out_a = local(out_port), fwd_a = local(fwd_port);

    if (prio > 0) {
        struct sched_param sp;
        memset(&sp, 0, sizeof sp);
        sp.sched_priority = prio;
        if (sched_setscheduler(0, SCHED_FIFO, &sp))
            logf_("real-time priority %d refused (%s): normal scheduling", prio, strerror(errno));
        if (mlockall(MCL_CURRENT | MCL_FUTURE))
            logf_("mlockall: %s", strerror(errno));
    }
    logf_("up: sticks <- udp:%d, overrides -> udp:%d, frames -> udp:%d, plan <- udp:%d, prio %d",
          in_port, out_port, fwd_port, ctl_port, prio);

    struct plan pl;
    memset(&pl, 0, sizeof pl);
    uint16_t raw[NCH], ch[NCH];
    memset(ch, 0, sizeof ch);
    double raw_t = 0, last_tx = 0, next_tx = 0, next_status = 0, plan_t = 0;
    int fresh = 0, have_raw = 0;
    uint8_t seq = 0;
    unsigned long n_in = 0, n_bad = 0, n_tx = 0, n_stale = 0, n_skip = 0, n_plan = 0, n_plan_bad = 0;
    unsigned skip_max = 0;
    double gap_max = 0;         /* longest time between two overrides sent */

    while (!stop_now) {
        double now = mono();
        double period = pl.valid ? 1.0 / pl.rate_hz : 0.02;
        double wait = next_tx - now;
        if (next_status - now < wait)
            wait = next_status - now;
        if (wait < 0)
            wait = 0;
        struct pollfd pf[2] = {{in, POLLIN, 0}, {ctl, POLLIN, 0}};
        int r = poll(pf, 2, (int)(wait * 1000) + 1);
        if (r < 0 && errno != EINTR) {
            logf_("poll: %s", strerror(errno));
            return 1;
        }
        now = mono();
        if (r > 0 && (pf[0].revents & POLLIN)) {
            uint8_t b[256], last[FRAME_LEN];
            unsigned q = 0;
            int got = 0;
            for (;;) {
                ssize_t n = recv(in, b, sizeof b, MSG_DONTWAIT);
                if (n < 0)
                    break;
                q++;
                if (n != FRAME_LEN) {
                    n_bad++;
                    continue;
                }
                n_in++;
                memcpy(last, b, FRAME_LEN);
                got = 1;
                /* rc_bridge.py gets every frame as before; never wait for it */
                sendto(out, b, FRAME_LEN, MSG_DONTWAIT,
                       (struct sockaddr *)&fwd_a, sizeof fwd_a);
            }
            if (q > 1) {
                n_skip += q - 1;
                if (q - 1 > skip_max)
                    skip_max = q - 1;
            }
            if (got) {
                for (int i = 0; i < NCH; i++)
                    raw[i] = last[10 + 2 * i] | (last[11 + 2 * i] << 8);
                raw_t = now;
                have_raw = 1;
                fresh = 1;
            }
        }
        if (r > 0 && (pf[1].revents & POLLIN)) {
            char m[1024];
            for (;;) {
                ssize_t n = recv(ctl, m, sizeof m - 1, MSG_DONTWAIT);
                if (n < 0)
                    break;
                m[n] = 0;
                if (parse_plan(m, &pl) == 0) {
                    if (!n_plan)
                        logf_("first plan: %s", m);
                    n_plan++;
                    plan_t = now;
                } else {
                    if (!n_plan_bad)
                        logf_("bad plan: %s", m);
                    n_plan_bad++;
                }
            }
            period = pl.valid ? 1.0 / pl.rate_hz : 0.02;
        }
        if (now >= next_tx || (fresh && now - last_tx >= 0.6 * period)) {
            fresh = 0;
            if (pl.valid && have_raw && (now - raw_t) * 1000 <= pl.stale_ms) {
                uint8_t f[32];
                plan_channels(&pl, raw, ch);
                size_t n = rc_override_frame(&pl, seq++, ch, f);
                if (sendto(out, f, n, MSG_DONTWAIT, (struct sockaddr *)&out_a, sizeof out_a) == (ssize_t)n) {
                    if (n_tx && now - last_tx > gap_max)
                        gap_max = now - last_tx;
                    n_tx++;
                }
                last_tx = now;
            } else if (pl.valid) {
                n_stale++;
            }
            next_tx = now + period;
        }
        if (now >= next_status) {
            next_status = now + 1.0;
            char tmp[256], buf[512];
            snprintf(tmp, sizeof tmp, "%s.tmp", status);
            int len = snprintf(buf, sizeof buf,
                "pid=%d\nplan=%d\nplan_age_ms=%d\nplans=%lu\nplan_bad=%lu\nrc_in=%lu\nrc_bad=%lu\n"
                "rc_age_ms=%d\nrc_skip=%lu\nrc_skip_max=%u\novr_tx=%lu\nstale=%lu\ngap_max_ms=%d\n"
                "last_ch=[%u,%u,%u,%u,%u,%u,%u,%u]\n",
                (int)getpid(), pl.valid, pl.valid ? (int)((now - plan_t) * 1000) : -1, n_plan,
                n_plan_bad, n_in, n_bad, have_raw ? (int)((now - raw_t) * 1000) : -1, n_skip,
                skip_max, n_tx, n_stale, (int)(gap_max * 1000),
                ch[0], ch[1], ch[2], ch[3], ch[4], ch[5], ch[6], ch[7]);
            FILE *fp = fopen(tmp, "w");      /* /var/run is RAM: no flash wait */
            if (fp) {
                fwrite(buf, 1, len, fp);
                fclose(fp);
                rename(tmp, status);
            }
        }
    }
    logf_("stopped");
    return 0;
}
#endif
