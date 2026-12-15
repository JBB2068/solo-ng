/*
 * rc_lock - one controller at a time for an OpenIPC air unit (camera).
 *
 * Sits between the camera's WFB-NG telemetry radio and mavfwd (the MAVLink <-> FC
 * serial router):
 *
 *   uplink   wfb_rx -p 144 -> 127.0.0.1:UP_IN   -> rc_lock -> 127.0.0.1:UP_OUT  -> mavfwd -i
 *   downlink mavfwd -o     -> 127.0.0.1:DOWN_IN -> rc_lock -> 127.0.0.1:DOWN_OUT -> wfb_tx -p 16
 *
 * The rule (Jon, 2026-12-15):
 *   - The first controller whose RC_CHANNELS_OVERRIDE arrives holds the sticks (the "lock").
 *   - While the vehicle is armed, RC_CHANNELS_OVERRIDE (and MANUAL_CONTROL) from any other
 *     controller is dropped. The holder can drop out and come back (reboot, fade) and is
 *     still the holder.
 *   - The lock is released only when the vehicle disarms (HEARTBEAT base_mode bit 7,
 *     MAV_MODE_FLAG_SAFETY_ARMED, goes to 0). The next controller to send sticks takes it.
 *   - While disarmed, a holder that has been silent for HANDOVER_MS also gives way, so a
 *     second controller can take over on the bench.
 *
 * Every controller's packets arrive from wfb_rx on 127.0.0.1, so the IP address cannot tell
 * them apart. A controller is told apart by the MAVLink sysid/compid of its overrides (Solo-NG
 * gives each controller its own GCS_COMPID, derived from its MAC).
 *
 * Everything that is not a stick message from a non-holder passes untouched, in both
 * directions. The downlink is only read to learn the armed state.
 *
 * Status: /tmp/rc_lock.status (rewritten on every change and every few seconds).
 * Events: stderr (the init line pipes it to logger -t rc_lock).
 *
 * Standard C, no dependencies; built static for ARMv7 (build/rc_lock/Makefile).
 */
#include <errno.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define MSG_MANUAL_CONTROL 69
#define MSG_RC_OVERRIDE 70
#define MSG_HEARTBEAT 0
#define MAV_TYPE_GCS 6
#define MAV_AUTOPILOT_INVALID 8
#define ARMED_FLAG 0x80

static int up_in = 14550, up_out = 14549, down_in = 14553, down_out = 14551;
static int handover_ms = 1500;
static const char *status_path = "/tmp/rc_lock.status";

/* lock state */
static int have_lock;
static unsigned lock_sys, lock_comp;
static long long lock_last_ms;
static int armed = -1; /* -1 = not heard yet (treated as armed) */
static long long hb_last_ms;
static unsigned long dropped, passed, takeovers;

static long long now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static void logf_(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
    fflush(stderr);
}

static void write_status(void)
{
    char tmp[128];
    FILE *f;
    snprintf(tmp, sizeof tmp, "%s.tmp", status_path);
    f = fopen(tmp, "w");
    if (!f)
        return;
    fprintf(f, "armed=%s\n", armed < 0 ? "unknown" : armed ? "1" : "0");
    if (have_lock)
        fprintf(f, "lock=%u/%u\nlock_age_ms=%lld\n", lock_sys, lock_comp, now_ms() - lock_last_ms);
    else
        fprintf(f, "lock=none\n");
    fprintf(f, "heartbeat_age_ms=%lld\npassed=%lu\ndropped=%lu\ntakeovers=%lu\n",
            hb_last_ms ? now_ms() - hb_last_ms : -1LL, passed, dropped, takeovers);
    fclose(f);
    rename(tmp, status_path);
}

/* Frame length of a MAVLink frame starting at p (n bytes available), 0 if not a frame
 * start, -1 if it is one but incomplete. Sets id/sys/comp/payload offset. */
static int frame_len(const unsigned char *p, int n, unsigned *msgid, unsigned *sys,
                     unsigned *comp, int *pl_off, int *pl_len)
{
    if (n < 1)
        return -1;
    if (p[0] == 0xFE) {
        if (n < 6)
            return -1;
        *pl_len = p[1];
        *sys = p[3];
        *comp = p[4];
        *msgid = p[5];
        *pl_off = 6;
        return n < p[1] + 8 ? -1 : p[1] + 8;
    }
    if (p[0] == 0xFD) {
        int len;
        if (n < 10)
            return -1;
        len = p[1] + 12 + ((p[2] & 1) ? 13 : 0);
        *pl_len = p[1];
        *sys = p[5];
        *comp = p[6];
        *msgid = p[7] | (p[8] << 8) | ((unsigned)p[9] << 16);
        *pl_off = 10;
        return n < len ? -1 : len;
    }
    return 0;
}

/* Decide whether a stick message from sys/comp may go to the FC. */
static int allow_sticks(unsigned sys, unsigned comp)
{
    long long t = now_ms();
    int same = have_lock && sys == lock_sys && comp == lock_comp;

    if (same) {
        lock_last_ms = t;
        return 1;
    }
    /* Free, or disarmed and the holder has gone quiet: the sender takes the lock. */
    if (!have_lock || (armed == 0 && t - lock_last_ms > handover_ms)) {
        if (have_lock)
            logf_("lock %u/%u -> %u/%u (disarmed, holder silent %lld ms)", lock_sys, lock_comp,
                  sys, comp, t - lock_last_ms);
        else
            logf_("lock -> %u/%u", sys, comp);
        have_lock = 1;
        lock_sys = sys;
        lock_comp = comp;
        lock_last_ms = t;
        takeovers++;
        write_status();
        return 1;
    }
    if (dropped % 500 == 0)
        logf_("dropping sticks from %u/%u (held by %u/%u, armed=%d), %lu dropped", sys, comp,
              lock_sys, lock_comp, armed, dropped + 1);
    return 0;
}

/* Uplink datagram: copy everything except stick messages from a non-holder. */
static int filter_up(const unsigned char *in, int n, unsigned char *out)
{
    int i = 0, o = 0;
    while (i < n) {
        unsigned id, sys, comp;
        int off, pl, len = frame_len(in + i, n - i, &id, &sys, &comp, &off, &pl);
        if (len <= 0) {
            /* not a frame start, or a truncated tail: pass it as it is */
            if (len < 0) {
                memcpy(out + o, in + i, n - i);
                return o + (n - i);
            }
            out[o++] = in[i++];
            continue;
        }
        if ((id == MSG_RC_OVERRIDE || id == MSG_MANUAL_CONTROL) && !allow_sticks(sys, comp)) {
            dropped++;
        } else {
            if (id == MSG_RC_OVERRIDE)
                passed++;
            memcpy(out + o, in + i, len);
            o += len;
        }
        i += len;
    }
    return o;
}

/* Downlink: a byte stream (frames may span datagrams). Watch the autopilot's HEARTBEAT. */
static unsigned char dbuf[4096];
static int dlen;

static void watch_down(const unsigned char *in, int n)
{
    int i = 0;
    if (n > (int)sizeof dbuf - dlen) {
        dlen = 0; /* lost sync; start again */
        if (n > (int)sizeof dbuf)
            return;
    }
    memcpy(dbuf + dlen, in, n);
    dlen += n;
    while (i < dlen) {
        unsigned id, sys, comp;
        int off, pl, len = frame_len(dbuf + i, dlen - i, &id, &sys, &comp, &off, &pl);
        if (len < 0)
            break;
        if (len == 0) {
            i++;
            continue;
        }
        if (id == MSG_HEARTBEAT) {
            unsigned char hb[9] = {0};
            memcpy(hb, dbuf + i + off, pl < 9 ? pl : 9); /* v2 trims trailing zeros */
            if (hb[4] != MAV_TYPE_GCS && hb[5] != MAV_AUTOPILOT_INVALID && comp == 1) {
                int a = (hb[6] & ARMED_FLAG) ? 1 : 0;
                hb_last_ms = now_ms();
                if (a != armed) {
                    logf_("vehicle %u %s", sys, a ? "ARMED" : "disarmed");
                    if (!a && armed == 1 && have_lock) {
                        logf_("lock %u/%u released (disarmed)", lock_sys, lock_comp);
                        have_lock = 0;
                    }
                    armed = a;
                    write_status();
                }
            }
        }
        i += len;
    }
    memmove(dbuf, dbuf + i, dlen - i);
    dlen -= i;
}

static int udp_bind(int port)
{
    struct sockaddr_in a;
    int s = socket(AF_INET, SOCK_DGRAM, 0), one = 1;
    if (s < 0)
        return -1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    memset(&a, 0, sizeof a);
    a.sin_family = AF_INET;
    a.sin_port = htons(port);
    a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(s, (struct sockaddr *)&a, sizeof a) < 0) {
        logf_("bind 127.0.0.1:%d: %s", port, strerror(errno));
        close(s);
        return -1;
    }
    return s;
}

static void usage(void)
{
    fprintf(stderr,
            "usage: rc_lock [-u UP_IN] [-U UP_OUT] [-d DOWN_IN] [-D DOWN_OUT] [-h HANDOVER_MS] [-s STATUS]\n"
            "  defaults: -u 14550 (wfb_rx -u) -U 14549 (mavfwd -i) -d 14553 (mavfwd -o) -D 14551 (wfb_tx -u)\n");
    exit(2);
}

int main(int argc, char **argv)
{
    int c, su, sd;
    struct sockaddr_in up_dst, down_dst;
    struct pollfd pf[2];
    unsigned char in[2048], out[2048];
    long long last_status = 0;

    while ((c = getopt(argc, argv, "u:U:d:D:h:s:")) != -1) {
        switch (c) {
        case 'u': up_in = atoi(optarg); break;
        case 'U': up_out = atoi(optarg); break;
        case 'd': down_in = atoi(optarg); break;
        case 'D': down_out = atoi(optarg); break;
        case 'h': handover_ms = atoi(optarg); break;
        case 's': status_path = optarg; break;
        default: usage();
        }
    }
    signal(SIGPIPE, SIG_IGN);

    su = udp_bind(up_in);
    sd = udp_bind(down_in);
    if (su < 0 || sd < 0)
        return 1;
    memset(&up_dst, 0, sizeof up_dst);
    up_dst.sin_family = AF_INET;
    up_dst.sin_port = htons(up_out);
    up_dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    down_dst = up_dst;
    down_dst.sin_port = htons(down_out);

    logf_("rc_lock: up %d->%d, down %d->%d, handover %d ms (disarmed only)", up_in, up_out,
          down_in, down_out, handover_ms);
    write_status();

    pf[0].fd = su;
    pf[0].events = POLLIN;
    pf[1].fd = sd;
    pf[1].events = POLLIN;
    for (;;) {
        int r = poll(pf, 2, 1000);
        long long t;
        if (r < 0 && errno != EINTR)
            return 1;
        if (r > 0 && (pf[0].revents & POLLIN)) {
            int n = recv(su, in, sizeof in, 0);
            if (n > 0) {
                int m = filter_up(in, n, out);
                if (m > 0)
                    sendto(su, out, m, 0, (struct sockaddr *)&up_dst, sizeof up_dst);
            }
        }
        if (r > 0 && (pf[1].revents & POLLIN)) {
            int n = recv(sd, in, sizeof in, 0);
            if (n > 0) {
                /* forward first: the armed watch never delays telemetry */
                sendto(sd, in, n, 0, (struct sockaddr *)&down_dst, sizeof down_dst);
                watch_down(in, n);
            }
        }
        t = now_ms();
        if (t - last_status > 3000) {
            last_status = t;
            write_status();
        }
    }
}
