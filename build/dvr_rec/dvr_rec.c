/*
 * dvr_rec.c -- Record RTP H.264 (RFC 6184) from a local UDP port into MPEG-TS (.ts).
 *
 * Designed for Solo-NG on i.MX6 (GStreamer 0.10 lacks matroskamux/mp4mux/mpegtsmux).
 * MPEG-TS is streamable and crash-safe (no trailing header needed on power loss).
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <netinet/in.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define TS_PKT   188
#define PID_PAT  0x0000
#define PID_PMT  0x1000
#define PID_VID  0x0100

static volatile sig_atomic_t g_quit = 0;
static void on_sig(int s) { (void)s; g_quit = 1; }

static uint32_t mpeg_crc32(const uint8_t *d, size_t n)
{
    uint32_t c = 0xffffffffu;
    for (size_t i = 0; i < n; i++) {
        c ^= (uint32_t)d[i] << 24;
        for (int b = 0; b < 8; b++)
            c = (c & 0x80000000u) ? ((c << 1) ^ 0x04c11db7u) : (c << 1);
    }
    return c;
}

static uint8_t cc_pat = 0, cc_pmt = 0, cc_vid = 0;

static void write_psi(FILE *fp, uint16_t pid, uint8_t *cc, const uint8_t *sec, size_t slen)
{
    uint8_t pkt[TS_PKT];
    memset(pkt, 0xff, sizeof pkt);
    pkt[0] = 0x47;
    pkt[1] = 0x40 | ((pid >> 8) & 0x1f);
    pkt[2] = pid & 0xff;
    pkt[3] = 0x10 | ((*cc)++ & 0x0f);
    pkt[4] = 0x00; /* pointer_field */
    memcpy(pkt + 5, sec, slen);
    uint32_t crc = mpeg_crc32(sec, slen);
    pkt[5 + slen]     = (crc >> 24) & 0xff;
    pkt[5 + slen + 1] = (crc >> 16) & 0xff;
    pkt[5 + slen + 2] = (crc >> 8) & 0xff;
    pkt[5 + slen + 3] = crc & 0xff;
    fwrite(pkt, 1, TS_PKT, fp);
}

static void write_pat_pmt(FILE *fp)
{
    static const uint8_t pat[] = {
        0x00, 0xb0, 0x0d, 0x00, 0x01, 0xc1, 0x00, 0x00,
        0x00, 0x01, 0xe0 | (PID_PMT >> 8), PID_PMT & 0xff
    };
    static const uint8_t pmt[] = {
        0x02, 0xb0, 0x12, 0x00, 0x01, 0xc1, 0x00, 0x00,
        0xe0 | (PID_VID >> 8), PID_VID & 0xff,
        0xf0, 0x00,
        0x1b, 0xe0 | (PID_VID >> 8), PID_VID & 0xff, 0xf0, 0x00
    };
    write_psi(fp, PID_PAT, &cc_pat, pat, sizeof pat);
    write_psi(fp, PID_PMT, &cc_pmt, pmt, sizeof pmt);
}

static void write_pes_ts(FILE *fp, const uint8_t *es, size_t len, uint64_t pts90, int key)
{
    uint8_t hdr[14];
    hdr[0] = 0x00; hdr[1] = 0x00; hdr[2] = 0x01; hdr[3] = 0xe0;
    hdr[4] = 0x00; hdr[5] = 0x00; /* unbounded video PES */
    hdr[6] = 0x80; hdr[7] = 0x80; /* PTS present */
    hdr[8] = 5;
    hdr[9]  = 0x21 | (((pts90 >> 30) & 0x07) << 1);
    hdr[10] = (pts90 >> 22) & 0xff;
    hdr[11] = 0x01 | (((pts90 >> 15) & 0x7f) << 1);
    hdr[12] = (pts90 >> 7) & 0xff;
    hdr[13] = 0x01 | ((pts90 & 0x7f) << 1);

    size_t total = sizeof hdr + len;
    size_t off = 0;
    int first = 1;

    while (off < total) {
        uint8_t pkt[TS_PKT];
        size_t pos = 4;
        size_t rem = total - off;
        int need_pcr = first && key;
        size_t af_min = need_pcr ? 8 : 0; /* 1 len + 1 flags + 6 PCR */
        size_t max_pay = TS_PKT - 4 - af_min;
        size_t pay = rem < max_pay ? rem : max_pay;
        size_t stuff = (TS_PKT - 4) - pay;

        pkt[0] = 0x47;
        pkt[1] = (first ? 0x40 : 0x00) | ((PID_VID >> 8) & 0x1f);
        pkt[2] = PID_VID & 0xff;
        pkt[3] = (stuff > 0 ? 0x30 : 0x10) | (cc_vid++ & 0x0f);

        if (stuff > 0) {
            pkt[4] = (uint8_t)(stuff - 1);
            if (stuff > 1) {
                pkt[5] = (need_pcr ? 0x10 : 0x00) | (first && key ? 0x40 : 0x00);
                size_t p = 6;
                if (need_pcr) {
                    uint64_t pcr = pts90;
                    pkt[p++] = (pcr >> 25) & 0xff;
                    pkt[p++] = (pcr >> 17) & 0xff;
                    pkt[p++] = (pcr >> 9) & 0xff;
                    pkt[p++] = (pcr >> 1) & 0xff;
                    pkt[p++] = ((pcr & 1) << 7) | 0x7e;
                    pkt[p++] = 0x00;
                }
                while (p < 4 + stuff) pkt[p++] = 0xff;
            }
            pos = 4 + stuff;
        }

        while (pos < TS_PKT && off < total) {
            if (off < sizeof hdr) {
                pkt[pos++] = hdr[off++];
            } else {
                size_t cp = TS_PKT - pos;
                size_t erem = total - off;
                if (cp > erem) cp = erem;
                memcpy(pkt + pos, es + (off - sizeof hdr), cp);
                pos += cp;
                off += cp;
            }
        }
        fwrite(pkt, 1, TS_PKT, fp);
        first = 0;
    }
}

#define FRAME_CAP (2 * 1024 * 1024)
static uint8_t frame_buf[FRAME_CAP];
static size_t frame_len = 0;
static int frame_has_idr = 0, frame_has_sps = 0;
static int started = 0;

static void frame_append(const uint8_t *d, size_t n)
{
    if (frame_len + n <= FRAME_CAP) {
        memcpy(frame_buf + frame_len, d, n);
        frame_len += n;
    }
}

static void frame_append_sc(const uint8_t *nal, size_t n)
{
    static const uint8_t sc[4] = {0, 0, 0, 1};
    uint8_t t = n > 0 ? (nal[0] & 0x1f) : 0;
    if (t == 5) frame_has_idr = 1;
    if (t == 7) frame_has_sps = 1;
    frame_append(sc, 4);
    frame_append(nal, n);
}

static void flush_frame(FILE *fp, uint64_t pts90)
{
    static const uint8_t aud[6] = {0, 0, 0, 1, 0x09, 0xf0};
    if (frame_len == 0) return;
    if (!started) {
        if (!frame_has_sps && !frame_has_idr) {
            frame_len = 0;
            frame_has_idr = frame_has_sps = 0;
            return;
        }
        started = 1;
    }
    if (frame_has_idr || frame_has_sps) write_pat_pmt(fp);
    /* prepend AUD */
    if (frame_len + sizeof aud <= FRAME_CAP) {
        memmove(frame_buf + sizeof aud, frame_buf, frame_len);
        memcpy(frame_buf, aud, sizeof aud);
        frame_len += sizeof aud;
    }
    write_pes_ts(fp, frame_buf, frame_len, pts90, frame_has_idr || frame_has_sps);
    fflush(fp);
    frame_len = 0;
    frame_has_idr = frame_has_sps = 0;
}

int main(int argc, char **argv)
{
    int port = 5602;
    const char *out_path = NULL;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--port") && i + 1 < argc) port = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--out") && i + 1 < argc) out_path = argv[++i];
    }
    if (!out_path) {
        fprintf(stderr, "usage: dvr_rec --port PORT --out FILE.ts\n");
        return 1;
    }

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);

    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) { perror("socket"); return 1; }
    int rcv = 1048576;
    setsockopt(fd, SOL_SOCKET, SO_RCVBUF, &rcv, sizeof rcv);
    struct timeval tv = {0, 250000};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);

    struct sockaddr_in sa;
    memset(&sa, 0, sizeof sa);
    sa.sin_family = AF_INET;
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    sa.sin_port = htons((uint16_t)port);
    if (bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0) {
        perror("bind"); close(fd); return 1;
    }

    FILE *fp = fopen(out_path, "wb");
    if (!fp) { perror("fopen"); close(fd); return 1; }

    uint8_t pkt[4096];
    int have_ts = 0, fu_active = 0;
    uint32_t cur_ts = 0, ts0 = 0;
    uint64_t pts90 = 0;

    while (!g_quit) {
        ssize_t n = recv(fd, pkt, sizeof pkt, 0);
        if (n < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
            break;
        }
        if (n < 12 || (pkt[0] >> 6) != 2) continue;

        int cc = pkt[0] & 0x0f;
        int x = (pkt[0] >> 4) & 1;
        int m = (pkt[1] >> 7) & 1;
        uint32_t ts = ((uint32_t)pkt[4] << 24) | ((uint32_t)pkt[5] << 16) |
                      ((uint32_t)pkt[6] << 8) | pkt[7];
        size_t off = 12 + (size_t)cc * 4;
        if (x && off + 4 <= (size_t)n) {
            uint16_t ext = ((uint16_t)pkt[off + 2] << 8) | pkt[off + 3];
            off += 4 + (size_t)ext * 4;
        }
        if (off >= (size_t)n) continue;

        if (!have_ts) {
            have_ts = 1;
            cur_ts = ts0 = ts;
            pts90 = 0;
        } else if (ts != cur_ts) {
            flush_frame(fp, pts90);
            fu_active = 0;
            uint32_t dt = ts - cur_ts;
            pts90 = (pts90 + dt) & 0x1ffffffffULL;
            cur_ts = ts;
            (void)ts0;
        }

        const uint8_t *pl = pkt + off;
        size_t plen = (size_t)n - off;
        uint8_t ntype = pl[0] & 0x1f;

        if (ntype >= 1 && ntype <= 23) {
            fu_active = 0;
            frame_append_sc(pl, plen);
        } else if (ntype == 24) { /* STAP-A */
            fu_active = 0;
            size_t p = 1;
            while (p + 2 <= plen) {
                uint16_t sz = ((uint16_t)pl[p] << 8) | pl[p + 1];
                p += 2;
                if (p + sz > plen) break;
                frame_append_sc(pl + p, sz);
                p += sz;
            }
        } else if (ntype == 28 && plen >= 2) { /* FU-A */
            uint8_t fu_ind = pl[0];
            uint8_t fu_hdr = pl[1];
            uint8_t s = (fu_hdr >> 7) & 1;
            uint8_t e = (fu_hdr >> 6) & 1;
            uint8_t nal_hdr = (fu_ind & 0xe0) | (fu_hdr & 0x1f);
            if (s) {
                static const uint8_t sc[4] = {0, 0, 0, 1};
                uint8_t t = nal_hdr & 0x1f;
                if (t == 5) frame_has_idr = 1;
                if (t == 7) frame_has_sps = 1;
                frame_append(sc, 4);
                frame_append(&nal_hdr, 1);
                frame_append(pl + 2, plen - 2);
                fu_active = 1;
            } else if (fu_active) {
                frame_append(pl + 2, plen - 2);
            }
            if (e) fu_active = 0;
        }

        if (m) flush_frame(fp, pts90);
    }

    flush_frame(fp, pts90);
    fclose(fp);
    close(fd);
    return 0;
}
