/*
 * cockpit_video.c -- the Cockpit's live video, served from the controller.
 *
 * The Solo's RTP H.264 (RFC 6184) already arrives on the controller (UDP 5550, read by the
 * stock app_streamer, which feeds HDMI and the phone apps). This program looks at those
 * packets with a packet socket, so it takes nothing away from HDMI or Solex, and sends the
 * H.264 (Annex B) to browsers over HTTP, the way Solo Web Utility's cockpit_mgr.py does:
 *
 *   GET  /api/video/h264      the stream (SPS, PPS and a keyframe first)
 *   GET  /api/video/status    numbers as JSON
 *   POST /api/video/restart   every viewer starts again on the next keyframe
 *
 * One thread, poll(). Without a viewer the packet socket is closed, so it costs nothing.
 * It runs at a low priority (--nice). A viewer that falls 8 frames behind skips to the next
 * keyframe, so delay never builds up.
 *
 * Password: there is one login, Solo Web Utility's on the Solo. The browser sends its login
 * token (X-Auth-Token) here too, and this program asks the Solo if it is valid
 * (GET /api/auth/check). No answer from the Solo: no video.
 *
 *   cockpit_video [--listen ADDR] [--http PORT] [--port PORT] [--udp] [--nice N]
 *                 [--auth ADDR[:PORT]] [--no-auth]
 *       --udp       bind the video port instead of looking at the packets (tests)
 *       --auth      where Solo Web Utility runs (10.1.1.10:80)
 *       --no-auth   no password (tests and bench only)
 *   cockpit_video --sticks SECONDS [--port 5005]
 *       only measure: gaps between the stick packets the stm32 daemon sends to the Solo
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <linux/filter.h>
#include <linux/if_packet.h>
#include <net/ethernet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/ioctl.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

#define MAX_CONN        8
#define MAX_VIEWERS     4
#define REQ_MAX         4096
#define QLEN            1024            /* NAL units queued for one viewer */
#define BACKLOG_FRAMES  8               /* further behind than this: skip to a keyframe */
#define GOP_MAX_FRAMES  72
#define GOP_MAX_NALS    600
#define GOP_MAX_BYTES   (3 * 1024 * 1024)
#define NAL_MAX         (1024 * 1024)
#define SNDBUF          32768           /* small, so delay can't hide in the kernel */
#define GOP_FRESH_MS    500
#define KEY_WAIT_MS     1000
#define CATCH_UP_MS     2000
#define NO_VIDEO_MS     2000
#define STALL_MS        5000
#define TAP_LINGER_MS   5000
#define AUTH_MS         3000            /* the Solo's answer to a password check */
#define RTP_MAX_GAP     500
#define RTP_LATE_RUN    8
#define GSTAMP          0x8906          /* SIOCGSTAMP with the old (long, long) time */

static volatile sig_atomic_t g_quit;
static void on_sig(int s) { (void)s; g_quit = 1; }

static int64_t now_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int64_t)t.tv_sec * 1000000 + t.tv_nsec / 1000;
}
static int64_t now_ms(void) { return now_us() / 1000; }

static void say(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    putchar('\n');
    fflush(stdout);
}

/* ------------------------------------------------------------------ NAL units */

struct nal {                            /* shared by all viewers and the keyframe cache */
    int ref;
    size_t len;                         /* without the start code */
    int64_t t_us;                       /* when its last packet was read */
    uint8_t d[];
};

static struct nal *nal_new(const uint8_t *d, size_t n)
{
    struct nal *x = malloc(sizeof *x + n);
    if (!x) return NULL;
    x->ref = 1;
    x->len = n;
    x->t_us = now_us();
    memcpy(x->d, d, n);
    return x;
}
static struct nal *nal_get(struct nal *n) { n->ref++; return n; }
static void nal_put(struct nal *n) { if (n && --n->ref == 0) free(n); }

struct bits { const uint8_t *d; size_t n, pos; };
static int bit(struct bits *b)
{
    if (b->pos >= b->n * 8) return -1;
    int v = (b->d[b->pos >> 3] >> (7 - (b->pos & 7))) & 1;
    b->pos++;
    return v;
}
static long read_ue(struct bits *b)
{
    int z = 0, v;
    while ((v = bit(b)) == 0) if (++z > 24) return -1;
    if (v < 0) return -1;
    long r = 0;
    for (int i = 0; i < z; i++) {
        if ((v = bit(b)) < 0) return -1;
        r = r << 1 | v;
    }
    return (1L << z) - 1 + r;
}

/* First slice of a picture? I (or SI) slice? */
static void slice_info(const uint8_t *nal, size_t len, int *first, int *intra)
{
    uint8_t raw[16];
    size_t n = 0, zeros = 0;
    *first = *intra = 0;
    for (size_t i = 1; i < len && i < 17 && n < sizeof raw; i++) {
        if (zeros >= 2 && nal[i] == 3) { zeros = 0; continue; }      /* emulation prevention */
        raw[n++] = nal[i];
        zeros = nal[i] ? 0 : zeros + 1;
    }
    struct bits b = { raw, n, 0 };
    long mb = read_ue(&b);
    if (mb < 0) return;
    *first = mb == 0;
    long type = read_ue(&b);
    *intra = type >= 0 && (type % 5 == 2 || type % 5 == 4);
}

/* ---------------------------------------------------------------- connections */

struct item { struct nal *n; uint8_t hdr[5]; uint8_t frame; };  /* hdr: start code + NAL header */

struct conn {
    int fd;
    int viewer;                         /* 0 = reading the request, 1 = gets video */
    int answered;                       /* short answer: done once it is sent */
    int want;                           /* what it asked for (W_...), while the Solo is asked */
    int afd, asent;                     /* connection to the Solo for that, or -1 */
    char areply[1024];
    size_t alen;
    int64_t at0;
    int64_t t0, progress, last_video;   /* ms */
    char req[REQ_MAX];
    size_t req_len;
    char out[2560];                     /* HTTP header or short answer */
    size_t out_len, out_off;
    struct item q[QLEN];
    unsigned head, count;
    int frames;                         /* pictures in q */
    size_t off;                         /* bytes of q[head] already sent */
    int wait_key, relabel, catching_up;
    int64_t wait_since;                 /* of wait_key or catching_up */
};

enum { W_NOTHING, W_VIDEO, W_STATUS, W_RESTART };
static struct conn *conns[MAX_CONN];
static struct sockaddr_in auth_addr;
static int auth_on = 1;

static struct {
    uint64_t packets, bytes, lost, dropped, late, restarts, skips, fallback, idr, islice, sent;
    uint64_t types[32];
    int64_t last_packet, last_key, rate_t;
    uint64_t rate_bytes;
    double kbps;
    int since_key, key_interval;
    int64_t delay_sum_us, delay_max_us; /* NAL complete -> its last byte handed to the kernel */
    uint64_t delay_n;
} st;

static struct nal *sps, *pps;
static struct { struct nal *n; uint8_t relabel, frame; } gop[GOP_MAX_NALS];
static int gop_n, gop_frames, gop_relabel;
static size_t gop_bytes;
static int64_t last_frame_t;

static void gop_clear(void)
{
    for (int i = 0; i < gop_n; i++) nal_put(gop[i].n);
    gop_n = gop_frames = 0;
    gop_bytes = 0;
}

static void gop_add(struct nal *n, int relabel, int frame)
{
    if (gop_n >= GOP_MAX_NALS || gop_frames + frame > GOP_MAX_FRAMES || gop_bytes + n->len > GOP_MAX_BYTES) {
        gop_clear();                    /* keyframes too far apart: just not cached */
        return;
    }
    gop[gop_n].n = nal_get(n);
    gop[gop_n].relabel = relabel;
    gop[gop_n++].frame = frame;
    gop_frames += frame;
    gop_bytes += n->len;
}

static int viewers(void)
{
    int n = 0;
    for (int i = 0; i < MAX_CONN; i++) n += conns[i] && conns[i]->viewer;
    return n;
}

static void conn_close(int i)
{
    struct conn *c = conns[i];
    if (c->viewer) say("viewer left (%d still here)", viewers() - 1);
    for (unsigned k = 0; k < c->count; k++) nal_put(c->q[(c->head + k) % QLEN].n);
    close(c->fd);
    if (c->afd >= 0) close(c->afd);
    free(c);
    conns[i] = NULL;
}

/* Throw away what is queued, except a NAL that is half sent. */
static void q_flush(struct conn *c)
{
    unsigned keep = c->off > 0 && c->count;
    for (unsigned k = keep; k < c->count; k++) nal_put(c->q[(c->head + k) % QLEN].n);
    c->count = keep;
    c->frames = keep ? c->q[c->head].frame : 0;
}

static void q_add(struct conn *c, struct nal *n, int relabel, int frame)
{
    if (c->count >= QLEN) return;       /* viewer_push() keeps room, so never */
    struct item *it = &c->q[(c->head + c->count++) % QLEN];
    it->n = nal_get(n);
    memcpy(it->hdr, "\0\0\0\1", 4);
    it->hdr[4] = relabel ? (n->d[0] & 0xe0) | 5 : n->d[0];
    it->frame = frame;
    c->frames += frame;
}

static void q_params(struct conn *c)
{
    if (sps) q_add(c, sps, 0, 0);
    if (pps) q_add(c, pps, 0, 0);
}

static void wait_for_key(struct conn *c)
{
    q_flush(c);
    c->wait_key = 1;
    c->catching_up = 0;
    c->relabel = 0;
    c->wait_since = now_ms();
}

/* One NAL for one viewer. key = first slice of a picture that can start the stream. */
static void viewer_push(struct conn *c, struct nal *n, int slice, int first, int key)
{
    int type = n->d[0] & 0x1f, start = 0;
    int64_t t = now_ms();
    c->last_video = t;
    if (c->catching_up && (c->frames < BACKLOG_FRAMES || t - c->wait_since > CATCH_UP_MS)) c->catching_up = 0;
    if (!c->wait_key && ((first && c->frames >= BACKLOG_FRAMES && !c->catching_up) || c->count > QLEN - 8)) {
        st.skips++;
        wait_for_key(c);                /* too far behind: no old pictures */
    }
    if (c->wait_key) {
        if (!first) return;
        if (!key) {
            if (t - c->wait_since < KEY_WAIT_MS) return;
            st.fallback++;              /* no keyframe came: start on this one, as the Utility does */
        }
        c->wait_key = 0;
        start = key = 1;
    }
    if (first) {
        /* The browser's muxer only starts on an IDR; the Solo sends I slices instead. Only the
         * first one is relabelled: an I slice has no IDR header fields, so a decoder can't read
         * it right with that label, and the picture comes good on the next, untouched one. */
        c->relabel = start && type != 5;
        if (key) q_params(c);
    }
    q_add(c, n, slice && c->relabel, first);
}

static void on_nal(const uint8_t *d, size_t len)
{
    if (!len || len > NAL_MAX) return;
    int type = d[0] & 0x1f, slice = type == 1 || type == 5, first = 0, intra = 0;
    int64_t t = now_ms();
    struct nal *n = nal_new(d, len);
    if (!n) return;
    st.types[type]++;
    if (type == 7) { nal_put(sps); sps = n; return; }
    if (type == 8) { nal_put(pps); pps = n; return; }
    if (slice) slice_info(d, len, &first, &intra);
    if (t - last_frame_t > GOP_FRESH_MS) gop_clear();
    last_frame_t = t;
    int key = first && (type == 5 || intra);
    if (first) {
        st.since_key++;
        gop_relabel = key && type != 5;
    }
    if (key) {
        if (type == 5) st.idr++; else st.islice++;
        if (st.last_key) st.key_interval = st.since_key;
        st.last_key = t;
        st.since_key = 0;
        gop_clear();
        gop_add(n, gop_relabel, 1);
    } else if (gop_n) {
        gop_add(n, slice && gop_relabel, first);
    }
    for (int i = 0; i < MAX_CONN; i++)
        if (conns[i] && conns[i]->viewer) viewer_push(conns[i], n, slice, first, key);
    nal_put(n);
}

/* ------------------------------------------------------------------------ RTP */

static uint8_t fu[NAL_MAX];
static size_t fu_len;
static int fu_on, have_seq, have_ssrc, late_run;
static uint16_t next_seq;
static uint32_t ssrc;

static void fu_drop(void) { if (fu_on) { fu_on = 0; st.dropped++; } }
static void fu_add(const uint8_t *d, size_t n)
{
    if (fu_len + n > sizeof fu) { fu_drop(); return; }
    memcpy(fu + fu_len, d, n);
    fu_len += n;
}

/* A fragmented NAL that lost a packet is dropped whole: a broken slice is worse for the
 * browser's decoder than a missing one. */
static void on_rtp(const uint8_t *p, size_t n)
{
    if (n < 12 || p[0] >> 6 != 2) return;
    size_t off = 12 + 4 * (p[0] & 15), end = n;
    if (p[0] & 0x10) {
        if (off + 4 > n) return;
        off += 4 + 4 * ((size_t)p[off + 2] << 8 | p[off + 3]);
    }
    if (off >= n) return;
    if (p[0] & 0x20) {
        if (p[n - 1] > n - off) return;
        end = n - p[n - 1];
    }
    uint16_t seq = p[2] << 8 | p[3];
    uint32_t src = (uint32_t)p[8] << 24 | p[9] << 16 | p[10] << 8 | p[11];
    if (!have_ssrc || src != ssrc) {    /* the Solo restarted its encoder */
        if (have_ssrc) { st.restarts++; late_run = 0; fu_drop(); }
        have_ssrc = 1;
        ssrc = src;
        have_seq = 0;
    }
    uint16_t gap = seq - next_seq;
    if (!have_seq || gap == 0) {
        late_run = 0;
    } else if (gap <= RTP_MAX_GAP) {
        st.lost += gap;
        late_run = 0;
        fu_drop();
    } else if (gap < 0x8000) {
        st.restarts++;
        late_run = 0;
        fu_drop();
    } else {                            /* late or double, unless they keep coming */
        st.late++;
        if (++late_run < RTP_LATE_RUN) return;
        st.restarts++;
        late_run = 0;
        fu_drop();
    }
    have_seq = 1;
    next_seq = seq + 1;

    const uint8_t *d = p + off;
    size_t len = end - off;
    if (!len) return;
    int type = d[0] & 0x1f;
    if (type >= 1 && type <= 23) {
        fu_drop();
        on_nal(d, len);
    } else if (type == 24) {            /* STAP-A */
        for (size_t i = 1; i + 2 <= len;) {
            size_t sz = (size_t)d[i] << 8 | d[i + 1];
            i += 2;
            if (sz > len - i) break;
            on_nal(d + i, sz);
            i += sz;
        }
    } else if (type == 28 && len >= 2) { /* FU-A */
        if (d[1] & 0x80) {
            fu_drop();
            fu_on = 1;
            fu[0] = (d[0] & 0xe0) | (d[1] & 0x1f);
            fu_len = 1;
        }
        if (!fu_on) return;
        fu_add(d + 2, len - 2);
        if (d[1] & 0x40 && fu_on) {
            fu_on = 0;
            on_nal(fu, fu_len);
        }
    }
}

/* -------------------------------------------------------------- video packets */

/* Packet socket for UDP packets to one port: the ones that arrive, or (sent) the ones this
 * computer sends. */
static int tap_open(int port, int sent)
{
    struct sock_filter f[] = {
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, (uint32_t)(SKF_AD_OFF + SKF_AD_PKTTYPE)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, PACKET_OUTGOING, sent ? 0 : 8, sent ? 8 : 0),
        BPF_STMT(BPF_LD | BPF_B | BPF_ABS, 9),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, IPPROTO_UDP, 0, 6),
        BPF_STMT(BPF_LD | BPF_H | BPF_ABS, 6),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, 0x3fff, 4, 0),     /* no fragments */
        BPF_STMT(BPF_LDX | BPF_B | BPF_MSH, 0),
        BPF_STMT(BPF_LD | BPF_H | BPF_IND, 2),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, port, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, 65535),
        BPF_STMT(BPF_RET | BPF_K, 0),
    };
    struct sock_fprog prog = { sizeof f / sizeof *f, f };
    /* protocol 0: nothing arrives before the filter is in place. Sent packets only reach
     * sockets for all protocols. */
    int fd = socket(AF_PACKET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0) { perror("packet socket"); return -1; }
    struct sockaddr_ll sa = { .sll_family = AF_PACKET, .sll_protocol = htons(sent ? ETH_P_ALL : ETH_P_IP) };
    if (setsockopt(fd, SOL_SOCKET, SO_ATTACH_FILTER, &prog, sizeof prog) < 0 ||
        bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        perror("packet filter");
        close(fd);
        return -1;
    }
    return fd;
}

static int udp_open(int port)
{
    struct sockaddr_in sa = { .sin_family = AF_INET, .sin_port = htons(port) };
    int fd = socket(AF_INET, SOCK_DGRAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (fd < 0 || bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        perror("video port");
        if (fd >= 0) close(fd);
        return -1;
    }
    return fd;
}

static int video_open(int port, int udp)
{
    int fd = udp ? udp_open(port) : tap_open(port, 0), buf = 1 << 20;
    if (fd < 0) return -1;
    if (setsockopt(fd, SOL_SOCKET, SO_RCVBUFFORCE, &buf, sizeof buf) < 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &buf, sizeof buf);
    have_seq = have_ssrc = fu_on = late_run = 0;
    return fd;
}

/* The UDP payload inside an IP packet from the tap. */
static const uint8_t *udp_payload(const uint8_t *p, size_t *n)
{
    size_t ihl = *n ? (p[0] & 15) * 4 : 0;
    if (ihl < 20 || *n < ihl + 8) return NULL;
    size_t ulen = (size_t)p[ihl + 4] << 8 | p[ihl + 5];
    if (ulen < 8 || ihl + ulen > *n) return NULL;
    *n = ulen - 8;
    return p + ihl + 8;
}

static void video_read(int fd, int udp)
{
    static uint8_t pkt[65536];
    for (int k = 0; k < 64; k++) {      /* then let the viewers have a turn */
        ssize_t r = recv(fd, pkt, sizeof pkt, 0);
        if (r < 0) return;
        size_t n = r;
        const uint8_t *p = udp ? pkt : udp_payload(pkt, &n);
        if (!p) continue;
        st.packets++;
        st.bytes += n;
        st.last_packet = now_ms();
        on_rtp(p, n);
    }
}

/* ----------------------------------------------------------------------- HTTP */

static const char *req_header(struct conn *c, const char *name, char *out, size_t max)
{
    size_t nl = strlen(name);
    for (char *l = strstr(c->req, "\r\n"); l; l = strstr(l, "\r\n")) {
        l += 2;
        if (strncasecmp(l, name, nl) || l[nl] != ':') continue;
        l += nl + 1;
        l += strspn(l, " \t");
        size_t n = strcspn(l, "\r\n");
        if (n >= max) return NULL;
        memcpy(out, l, n);
        out[n] = 0;
        return out;
    }
    return NULL;
}

/* Only pages from this same address or from the Solo (any port) may read the answer in a browser. */
static void cors(struct conn *c, char *out, size_t max)
{
    char o[128], h[128];
    out[0] = 0;
    if (!req_header(c, "Origin", o, sizeof o) || strncmp(o, "http://", 7)) return;
    if (!req_header(c, "Host", h, sizeof h)) h[0] = 0;
    size_t n = strcspn(o + 7, ":"), hn = strcspn(h, ":");
    const char *solo = inet_ntoa(auth_addr.sin_addr);
    int own = n && n == hn && !strncmp(o + 7, h, n);
    int from_solo = n == strlen(solo) && !strncmp(o + 7, solo, n);
    if (!own && !from_solo) return;
    snprintf(out, max, "Access-Control-Allow-Origin: %s\r\nVary: Origin\r\n"
             "Access-Control-Allow-Headers: Authorization, Content-Type, X-Auth-Token, X-PIN\r\n"
             "Access-Control-Allow-Methods: GET, POST\r\n", o);
}

static void answer(struct conn *c, const char *status, const char *type, const char *body)
{
    char cr[400];
    cors(c, cr, sizeof cr);
    c->out_len = snprintf(c->out, sizeof c->out,
                          "HTTP/1.1 %s\r\nContent-Type: %s\r\nContent-Length: %zu\r\n"
                          "Cache-Control: no-store\r\n%sConnection: close\r\n\r\n%s",
                          status, type, strlen(body), cr, body);
    if (c->out_len >= sizeof c->out) c->out_len = sizeof c->out - 1;
    c->answered = 1;
}

static void status_json(char *b, size_t max, int tap)
{
    struct rusage ru;
    int64_t t = now_ms();
    char types[400] = "", pkt[32] = "null", key[32] = "null";
    size_t k = 0;
    getrusage(RUSAGE_SELF, &ru);
    for (int i = 0; i < 32; i++)
        if (st.types[i] && k < sizeof types - 40)
            k += snprintf(types + k, sizeof types - k, "%s\"%d\": %llu", k ? ", " : "", i, (unsigned long long)st.types[i]);
    if (st.last_packet) snprintf(pkt, sizeof pkt, "%.1f", (t - st.last_packet) / 1000.0);
    if (st.last_key) snprintf(key, sizeof key, "%.1f", (t - st.last_key) / 1000.0);
    snprintf(b, max,
             "{\"source\": \"controller\", \"handshake_connected\": %s, \"yielded_to_app\": null, \"streaming_active\": %s, "
             "\"packet_count\": %llu, \"kbps\": %.1f, \"subscribers\": %d, \"lost_packets\": %llu, \"dropped_nals\": %llu, "
             "\"late_packets\": %llu, \"stream_restarts\": %llu, \"viewer_skips\": %llu, \"viewer_fallback_starts\": %llu, "
             "\"keyframes_idr\": %llu, \"keyframes_islice\": %llu, \"keyframe_interval_frames\": %d, "
             "\"last_keyframe_sec_ago\": %s, \"last_packet_sec_ago\": %s, \"nal_types\": {%s}, \"bytes_sent\": %llu, "
             "\"queue_ms_avg\": %.2f, \"queue_ms_max\": %.1f, \"cpu_seconds\": %.3f}",
             tap ? "true" : "false", st.last_packet && t - st.last_packet < 2500 ? "true" : "false",
             (unsigned long long)st.packets, st.kbps, viewers(), (unsigned long long)st.lost,
             (unsigned long long)st.dropped, (unsigned long long)st.late, (unsigned long long)st.restarts,
             (unsigned long long)st.skips, (unsigned long long)st.fallback, (unsigned long long)st.idr,
             (unsigned long long)st.islice, st.key_interval, key, pkt, types, (unsigned long long)st.sent,
             st.delay_n ? st.delay_sum_us / 1000.0 / st.delay_n : 0.0, st.delay_max_us / 1000.0,
             (double)(ru.ru_utime.tv_sec + ru.ru_stime.tv_sec) + (ru.ru_utime.tv_usec + ru.ru_stime.tv_usec) / 1e6);
}

static void start_viewer(struct conn *c)
{
    char cr[400];
    int one = 1, tos = 0x80;            /* DSCP CS4: the Wi-Fi's "video" class */
    if (viewers() >= MAX_VIEWERS) {
        answer(c, "503 Service Unavailable", "application/json", "{\"error\": \"too many viewers\"}");
        return;
    }
    setsockopt(c->fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    setsockopt(c->fd, IPPROTO_IP, IP_TOS, &tos, sizeof tos);
    cors(c, cr, sizeof cr);
    c->out_len = snprintf(c->out, sizeof c->out,
                          "HTTP/1.1 200 OK\r\nContent-Type: video/h264\r\n"
                          "Cache-Control: no-cache, no-store, must-revalidate\r\n%sConnection: close\r\n\r\n", cr);
    c->viewer = 1;
    c->last_video = c->progress = c->wait_since = now_ms();
    if (gop_n && sps && pps && now_ms() - last_frame_t < GOP_FRESH_MS) {
        q_params(c);                    /* straight away from the last keyframe */
        for (int i = 0; i < gop_n; i++) q_add(c, gop[i].n, gop[i].relabel, gop[i].frame);
        c->relabel = gop_relabel;
        c->catching_up = 1;
    } else {
        c->wait_key = 1;
    }
    say("viewer joined (%d)", viewers());
}

static void serve(struct conn *c, int what, int tap)
{
    char body[1800];
    if (what == W_VIDEO) {
        start_viewer(c);
    } else if (what == W_STATUS) {
        status_json(body, sizeof body, tap);
        answer(c, "200 OK", "application/json", body);
    } else {
        gop_clear();
        for (int i = 0; i < MAX_CONN; i++)
            if (conns[i] && conns[i]->viewer) wait_for_key(conns[i]);
        answer(c, "200 OK", "application/json", "{\"success\": true, \"message\": \"Video stream restarting...\"}");
    }
}

static void no_login(struct conn *c)
{
    answer(c, "401 Unauthorized", "application/json", "{\"error\": true, \"message\": \"Authentication required.\"}");
}

static void auth_failed(struct conn *c)
{
    answer(c, "503 Service Unavailable", "application/json",
           "{\"error\": true, \"message\": \"The Solo did not answer the password check.\"}");
}

/* The login token: X-Auth-Token or Authorization: Bearer. Only letters and digits, as the
 * Utility makes them, so nothing else can get into the request to the Solo. */
static const char *req_token(struct conn *c, char *out, size_t max)
{
    if (!req_header(c, "X-Auth-Token", out, max) && !req_header(c, "Authorization", out, max)) return NULL;
    if (!strncasecmp(out, "bearer ", 7)) memmove(out, out + 7, strlen(out + 7) + 1);
    size_t n = strspn(out, "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ");
    return n && !out[n] ? out : NULL;
}

static void auth_start(struct conn *c, int what)
{
    char token[128];
    if (!req_token(c, token, sizeof token)) { no_login(c); return; }
    c->afd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (c->afd < 0 || (connect(c->afd, (struct sockaddr *)&auth_addr, sizeof auth_addr) < 0 && errno != EINPROGRESS)) {
        if (c->afd >= 0) close(c->afd);
        c->afd = -1;
        auth_failed(c);
        return;
    }
    c->want = what;
    c->at0 = now_ms();
}

/* The connection to the Solo can be written or read, or it is late. */
static void auth_step(struct conn *c, int revents, int tap)
{
    int done = 0, ok = 0, what = c->want;
    if (revents && !c->asent) {
        char token[128], q[300];
        int n = snprintf(q, sizeof q, "GET /api/auth/check HTTP/1.0\r\nHost: %s\r\nX-Auth-Token: %s\r\n\r\n",
                         inet_ntoa(auth_addr.sin_addr), req_token(c, token, sizeof token));
        c->asent = 1;                   /* a fresh socket always has room for this */
        if (send(c->afd, q, n, MSG_NOSIGNAL) != n) done = 1;
    } else if (revents) {
        ssize_t r = recv(c->afd, c->areply + c->alen, sizeof c->areply - 1 - c->alen, 0);
        if (r > 0) c->alen += r;
        else if (r == 0 || (errno != EAGAIN && errno != EINTR)) done = 1;
        c->areply[c->alen] = 0;
        char *body = strstr(c->areply, "\r\n\r\n"), *a = body ? strstr(body, "\"authenticated\":") : NULL;
        if (a && strchr(a, '}') && !strncmp(c->areply, "HTTP/1.", 7) && !strncmp(c->areply + 8, " 200", 4)) {
            a += 16;
            a += strspn(a, " ");
            ok = !strncmp(a, "true", 4) ? 1 : -1;
            done = 1;
        } else if (c->alen >= sizeof c->areply - 1) {
            done = 1;
        }
    }
    if (!done && now_ms() - c->at0 <= AUTH_MS) return;
    close(c->afd);
    c->afd = -1;
    c->want = W_NOTHING;
    c->t0 = now_ms();
    if (ok > 0) serve(c, what, tap);
    else if (ok < 0) no_login(c);
    else auth_failed(c);
}

static void on_request(struct conn *c, int tap)
{
    char method[8] = "", path[128] = "";
    int what = W_NOTHING;
    if (sscanf(c->req, "%7s %127s", method, path) != 2) {
        answer(c, "400 Bad Request", "text/plain", "bad request\n");
        return;
    }
    path[strcspn(path, "?")] = 0;
    int get = !strcmp(method, "GET"), post = !strcmp(method, "POST");
    if (!strcmp(method, "OPTIONS")) {
        answer(c, "200 OK", "text/plain", "");
        return;
    }
    if (get && !strcmp(path, "/api/video/h264")) what = W_VIDEO;
    else if (get && !strcmp(path, "/api/video/status")) what = W_STATUS;
    else if (post && !strcmp(path, "/api/video/restart")) what = W_RESTART;
    if (!what) answer(c, "404 Not Found", "text/plain", "not found\n");
    else if (auth_on) auth_start(c, what);
    else serve(c, what, tap);
}

/* Returns -1 when the connection is finished. */
static int conn_read(struct conn *c, int tap)
{
    char junk[512];
    if (c->viewer || c->answered || c->want) {  /* nothing more to say: only notice it leaving */
        ssize_t r = recv(c->fd, junk, sizeof junk, 0);
        return r == 0 || (r < 0 && errno != EAGAIN && errno != EINTR) ? -1 : 0;
    }
    ssize_t r = recv(c->fd, c->req + c->req_len, sizeof c->req - 1 - c->req_len, 0);
    if (r <= 0) return r < 0 && (errno == EAGAIN || errno == EINTR) ? 0 : -1;
    c->req_len += r;
    c->req[c->req_len] = 0;
    if (strstr(c->req, "\r\n\r\n")) on_request(c, tap);
    else if (c->req_len >= sizeof c->req - 1) answer(c, "431 Request Header Fields Too Large", "text/plain", "too long\n");
    return 0;
}

static int conn_write(struct conn *c)
{
    while (c->out_off < c->out_len) {
        ssize_t w = send(c->fd, c->out + c->out_off, c->out_len - c->out_off, MSG_NOSIGNAL);
        if (w < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
        c->out_off += w;
        c->progress = now_ms();
        if (c->answered && c->out_off == c->out_len) shutdown(c->fd, SHUT_WR);  /* closed once the other side is */
    }
    while (c->count) {
        struct iovec v[32];
        int nv = 0;
        for (unsigned k = 0; k < c->count && nv < 31; k++) {
            struct item *it = &c->q[(c->head + k) % QLEN];
            size_t off = k ? 0 : c->off;
            if (off < 5) v[nv++] = (struct iovec){ it->hdr + off, 5 - off };
            off = off > 5 ? off - 5 : 0;
            if (it->n->len - 1 > off) v[nv++] = (struct iovec){ it->n->d + 1 + off, it->n->len - 1 - off };
        }
        struct msghdr m = { .msg_iov = v, .msg_iovlen = nv };
        ssize_t w = sendmsg(c->fd, &m, MSG_NOSIGNAL);
        if (w < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
        c->progress = now_ms();
        st.sent += w;
        c->off += w;
        while (c->count && c->off >= c->q[c->head].n->len + 4) {
            struct item *it = &c->q[c->head];
            if (!c->catching_up) {
                int64_t d = now_us() - it->n->t_us;
                if ((it->n->d[0] & 0x1f) < 6) {         /* not the SPS / PPS: those are old */
                    st.delay_sum_us += d;
                    st.delay_n++;
                    if (d > st.delay_max_us) st.delay_max_us = d;
                }
            }
            c->off -= it->n->len + 4;
            c->frames -= it->frame;
            nal_put(it->n);
            c->head = (c->head + 1) % QLEN;
            c->count--;
        }
    }
    return 0;
}

static void on_accept(int lfd)
{
    int fd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (fd < 0) return;
    for (int i = 0; i < MAX_CONN; i++) {
        if (conns[i]) continue;
        if (!(conns[i] = calloc(1, sizeof **conns))) break;
        conns[i]->fd = fd;
        conns[i]->afd = -1;
        conns[i]->t0 = conns[i]->progress = now_ms();
        return;
    }
    close(fd);
}

/* ------------------------------------------------------------- stick timing */

static int cmp_i(const void *a, const void *b)
{
    int x = *(const int *)a, y = *(const int *)b;
    return (x > y) - (x < y);
}

static int sticks(int port, int secs)
{
    static int gaps[200000];
    const int max = sizeof gaps / sizeof *gaps;
    long tv[2];
    int n = 0, fd = tap_open(port, 1);
    if (fd < 0) return 1;
    ioctl(fd, GSTAMP, tv);              /* switches the kernel's packet times on */
    int64_t end = now_us() + (int64_t)secs * 1000000, last = 0, sum = 0;
    while (!g_quit && now_us() < end && n < max) {
        struct pollfd p = { fd, POLLIN, 0 };
        uint8_t b[2048];
        poll(&p, 1, 200);
        while (n < max && recv(fd, b, sizeof b, 0) >= 0) {
            /* when the kernel saw the packet, not when this program got its turn */
            if (ioctl(fd, GSTAMP, tv) < 0) continue;
            int64_t t = (int64_t)tv[0] * 1000000 + tv[1];
            if (last) { gaps[n] = t - last; sum += gaps[n++]; }
            last = t;
        }
    }
    close(fd);
    if (n < 2 || sum <= 0) { say("no stick packets on UDP %d", port); return 1; }
    qsort(gaps, n, sizeof *gaps, cmp_i);
    say("sticks: %d packets, %.1f per second, gap median %.1f ms, 99%% %.1f ms, longest %.1f ms",
        n + 1, 1e6 * n / sum, gaps[n / 2] / 1e3, gaps[(int)(n * 0.99)] / 1e3, gaps[n - 1] / 1e3);
    return 0;
}

/* ----------------------------------------------------------------------- main */

static int usage(void)
{
    fprintf(stderr, "usage: cockpit_video [--listen ADDR] [--http PORT] [--port PORT] [--udp] [--nice N]\n"
                    "                     [--auth ADDR[:PORT]] [--no-auth]\n"
                    "       cockpit_video --sticks SECONDS [--port PORT]\n");
    return 2;
}

int main(int argc, char **argv)
{
    const char *listen_ip = "10.1.1.1", *auth = "10.1.1.10:80";
    int http = 8090, port = 0, udp = 0, nice_by = 10, secs = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (!strcmp(a, "--udp")) { udp = 1; continue; }
        if (!strcmp(a, "--no-auth")) { auth_on = 0; continue; }
        if (!v) return usage();
        if (!strcmp(a, "--listen")) listen_ip = v;
        else if (!strcmp(a, "--auth")) auth = v;
        else if (!strcmp(a, "--http")) http = atoi(v);
        else if (!strcmp(a, "--port")) port = atoi(v);
        else if (!strcmp(a, "--nice")) nice_by = atoi(v);
        else if (!strcmp(a, "--sticks")) secs = atoi(v);
        else return usage();
        i++;
    }
    struct sigaction sa = { .sa_handler = on_sig };
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    signal(SIGPIPE, SIG_IGN);
    if (secs > 0) return sticks(port ? port : 5005, secs);
    if (!port) port = 5550;
    char ip[64];
    const char *colon = strchr(auth, ':');
    snprintf(ip, sizeof ip, "%.*s", colon ? (int)(colon - auth) : (int)strlen(auth), auth);
    auth_addr.sin_family = AF_INET;
    auth_addr.sin_port = htons(colon ? atoi(colon + 1) : 80);
    if (inet_pton(AF_INET, ip, &auth_addr.sin_addr) != 1) return usage();
    if (setpriority(PRIO_PROCESS, 0, nice_by) < 0) perror("priority");

    struct sockaddr_in la = { .sin_family = AF_INET, .sin_port = htons(http) };
    if (inet_pton(AF_INET, listen_ip, &la.sin_addr) != 1) return usage();
    int lfd = socket(AF_INET, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0), one = 1, snd = SNDBUF;
    if (lfd < 0) { perror("socket"); return 1; }
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    setsockopt(lfd, SOL_SOCKET, SO_SNDBUF, &snd, sizeof snd);
    if (bind(lfd, (struct sockaddr *)&la, sizeof la) < 0 || listen(lfd, 8) < 0) { perror("listen"); return 1; }
    say("cockpit_video on http://%s:%d, video from UDP %d%s", listen_ip, http, port, udp ? " (bound)" : "");

    int vfd = -1;
    int64_t idle_since = 0, retry = 0;
    while (!g_quit) {
        struct pollfd p[2 + 2 * MAX_CONN];
        int64_t t = now_ms();
        int nv = viewers();
        if (nv) idle_since = t;
        if (nv && vfd < 0 && t >= retry) {
            vfd = video_open(port, udp);
            retry = t + 2000;
            st.rate_t = t;
            st.rate_bytes = st.bytes;
        } else if (!nv && vfd >= 0 && t - idle_since > TAP_LINGER_MS) {
            close(vfd);
            vfd = -1;
            gop_clear();
            st.kbps = 0;
        }
        if (vfd >= 0 && t - st.rate_t >= 1000) {
            st.kbps = (st.bytes - st.rate_bytes) * 8.0 / (t - st.rate_t);
            st.rate_t = t;
            st.rate_bytes = st.bytes;
        }
        p[0] = (struct pollfd){ lfd, POLLIN, 0 };
        p[1] = (struct pollfd){ vfd, POLLIN, 0 };
        int busy = vfd >= 0;
        for (int i = 0; i < MAX_CONN; i++) {
            struct conn *c = conns[i];
            p[2 + i] = (struct pollfd){ c ? c->fd : -1, POLLIN, 0 };
            if (c && (c->out_off < c->out_len || c->count)) p[2 + i].events |= POLLOUT;
            p[2 + MAX_CONN + i] = (struct pollfd){ c ? c->afd : -1, c && c->asent ? POLLIN : POLLOUT, 0 };
            busy |= !!c;
        }
        if (poll(p, 2 + 2 * MAX_CONN, busy ? 500 : -1) < 0) {
            if (errno == EINTR) continue;
            perror("poll");
            break;
        }
        if (p[1].revents) video_read(vfd, udp);
        t = now_ms();
        for (int i = 0; i < MAX_CONN; i++) {
            struct conn *c = conns[i];
            if (!c) continue;
            int bad = 0;
            if (p[2 + i].revents & (POLLIN | POLLHUP | POLLERR)) bad = conn_read(c, vfd >= 0) < 0;
            if (!bad && c->want) auth_step(c, p[2 + MAX_CONN + i].revents, vfd >= 0);
            if (!bad && (c->out_off < c->out_len || c->count)) bad = conn_write(c) < 0;
            if (!bad && !c->viewer && !c->want && t - c->t0 > STALL_MS) bad = 1;
            if (!bad && c->viewer && (c->count || c->out_off < c->out_len) && t - c->progress > STALL_MS) bad = 1;
            if (!bad && c->viewer && t - c->last_video > NO_VIDEO_MS) bad = 1;   /* the browser asks again */
            if (bad) conn_close(i);
        }
        if (p[0].revents) on_accept(lfd);
    }
    for (int i = 0; i < MAX_CONN; i++) if (conns[i]) conn_close(i);
    gop_clear();
    nal_put(sps);
    nal_put(pps);
    if (vfd >= 0) close(vfd);
    close(lfd);
    say("stopped");
    return 0;
}
