/*
 * web_front.c -- one web address for the Solo and its controller: http://10.1.1.1/
 *
 * Solo Web Utility lives on the controller. This sends each request to the part that answers it,
 * byte for byte:
 *
 *   /controller           the controller's own settings page (port 8080)
 *   /api/params..., /api/calib/...   jobs on the Cube: bin/param_server.py (127.0.0.1:8092)
 *   /api/telemetry, ...   the Cockpit's live data and buttons: bin/cockpit_server.py (8093)
 *   /api/flash/, ...      what has to run on the Solo: firmware updates, its logs, its Wi-Fi
 *                         settings, pairing (10.1.1.10:80, package/drone). See on_solo()
 *   everything else       the pages and the login: bin/site_server.py (8094)
 *   OpenIPC mode          everything goes to the settings page: there is no Solo
 *   no answer             a person opening a page gets a short explanation that tries again;
 *                         the pages' own requests are cut off (they wait for it to come back)
 *
 * One process, no threads, low priority (--nice): the sticks go first. Each request is one
 * connection, as the Utility's server works (HTTP/1.0, closes after the answer).
 *
 *   web_front [--listen ADDR] [--port PORT] [--solo ADDR[:PORT]] [--settings PORT]
 *             [--params PORT] [--cockpit PORT] [--site PORT] [--mode-file FILE] [--nice N]
 */
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define MAX_CONNS      48
#define BUF            32768
#define HEAD_MAX       16384       /* a longer request head is passed on without looking further */
#define HEAD_MS        10000       /* the whole request head must be here by then */
#define CONNECT_MS     3000
#define IDLE_MS        600000      /* long jobs on the Solo can be silent for minutes */
#define DRAIN_MS       2000
#ifndef IP_FREEBIND
#define IP_FREEBIND    15
#endif

struct pipe { char b[BUF]; size_t len, off; int eof, shut; };

enum state { FREE, HEAD, CONNECTING, PASS, REPLY, DRAIN };

struct conn {
    enum state st;
    int c, u;                      /* browser, who answers */
    int page;                      /* a person opened this: explain when there is no answer */
    long long t;                   /* start of the state; in PASS: last byte */
    struct pipe up, down;          /* browser -> Solo, Solo -> browser */
};

static struct conn conns[MAX_CONNS];
static struct sockaddr_in solo = { .sin_family = AF_INET };
static const char *listen_ip = "10.1.1.1", *mode_file = "/var/run/solo-openipc-ng";
static int settings_port = 8080, params_port = 8092, cockpit_port = 8093, site_port = 8094;
static volatile sig_atomic_t quit;

static void on_sig(int s) { (void)s; quit = 1; }

static long long now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000LL + t.tv_nsec / 1000000;
}

static void set_sock(int fd)
{
    int one = 1;
    fcntl(fd, F_SETFL, fcntl(fd, F_GETFL) | O_NONBLOCK);
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
}

/* abrupt: the browser sees a broken connection, not an empty answer */
static void drop(struct conn *c, int abrupt)
{
    if (abrupt) {
        struct linger l = { 1, 0 };
        setsockopt(c->c, SOL_SOCKET, SO_LINGER, &l, sizeof l);
    }
    close(c->c);
    if (c->u >= 0) close(c->u);
    c->u = -1;
    c->st = FREE;
}

static void to_state(struct conn *c, enum state st) { c->st = st; c->t = now_ms(); }

/* ------------------------------------------------------------ own answers */

static void reply(struct conn *c, const char *status, const char *extra, const char *body)
{
    c->down.off = 0;
    c->down.len = snprintf(c->down.b, sizeof c->down.b,
        "HTTP/1.0 %s\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: %zu\r\n"
        "Cache-Control: no-store\r\nConnection: close\r\n%s\r\n%s", status, strlen(body), extra, body);
    c->up.len = 0;
    to_state(c, REPLY);
}

static void to_settings(struct conn *c)
{
    char h[128];
    snprintf(h, sizeof h, "Location: http://%s:%d/\r\n", listen_ip, settings_port);
    reply(c, "302 Found", h, "");
}

static void no_answer(struct conn *c)
{
    if (c->u >= 0) { close(c->u); c->u = -1; }
    if (!c->page) { drop(c, 1); return; }
    reply(c, "503 Service Unavailable", "Retry-After: 5\r\n",
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width\">"
        "<meta http-equiv=\"refresh\" content=\"5\"><title>Solo Web Utility</title><style>body{font:18px/1.5 sans-serif;"
        "max-width:32em;margin:3em auto;padding:0 1em;background:#14181f;color:#e8ecf2}a{color:#6db3ff}</style></head><body>"
        "<h1>Starting</h1><p>The controller's web pages are still starting. This page tries again every 5 seconds.</p>"
        "<p><a href=\"/controller\">Controller settings</a></p></body></html>");
}

/* ---------------------------------------------------------------- request */

static int head_has(const char *head, const char *name, const char *value)
{
    size_t n = strlen(name);
    for (const char *p = strstr(head, "\r\n"); p; p = strstr(p + 2, "\r\n")) {
        if (strncasecmp(p + 2, name, n) || p[2 + n] != ':') continue;
        const char *e = strstr(p + 2, "\r\n");
        const char *v = strcasestr(p + 2 + n, value);
        return v && (!e || v < e);
    }
    return 0;
}

static int starts(const char *path, const char *const *with)
{
    for (; *with; with++) if (!strncmp(path, *with, strlen(*with))) return 1;
    return 0;
}

static int is_one_of(const char *path, const char *const *list)
{
    for (; *list; list++) if (!strcmp(path, *list)) return 1;
    return 0;
}

/* Who answers: the port of a service on this controller, 0 = the Solo. */
static int goes_to(const char *path)
{
    static const char *const solo[] = {
        "/api/flash/", "/api/firmware/", "/api/gimbal/", "/api/golden/", "/api/logviewer/", "/api/logs/",
        "/api/wifi/", "/api/pair/", NULL };
    static const char *const cockpit[] = {
        "/api/telemetry", "/api/action", "/api/precland/check", "/api/precland/target", "/api/precland/note",
        "/api/camera/check", "/api/follow/location", "/api/rtk/rtcm", "/api/calib/gps", NULL };
    static const char *const params[] = { "/api/params/", "/api/parameters/", "/api/calib/", NULL };
    if (strncmp(path, "/api/", 5)) return site_port;
    if (starts(path, solo) || !strcmp(path, "/api/busy")) return 0;
    if (is_one_of(path, cockpit)) return cockpit_port;
    if (starts(path, params) || !strcmp(path, "/api/params")) return params_port;
    return site_port;
}

/* here: the port of a service on this controller, 0: the Solo */
static void go_connect(struct conn *c, int here)
{
    struct sockaddr_in a = solo;
    if (here) {
        a.sin_port = htons(here);
        a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    }
    if (c->u >= 0) close(c->u);
    c->u = socket(AF_INET, SOCK_STREAM, 0);
    if (c->u < 0) { no_answer(c); return; }
    set_sock(c->u);
    if (connect(c->u, (struct sockaddr *)&a, sizeof a) < 0 && errno != EINPROGRESS) { no_answer(c); return; }
    to_state(c, CONNECTING);
}

static void on_request(struct conn *c)
{
    char head[HEAD_MAX + 1], path[256] = "";
    size_t n = c->up.len < HEAD_MAX ? c->up.len : HEAD_MAX;
    memcpy(head, c->up.b, n);
    head[n] = 0;
    char *end = strstr(head, "\r\n\r\n");
    if (end) end[2] = 0;                       /* never look into the body */
    int get = !strncmp(head, "GET ", 4);
    sscanf(head, "%*15s %255[^ ?\r\n]", path);
    c->page = get && head_has(head, "Accept", "text/html") && strncmp(path, "/api/", 5);

    if (get && (!strcmp(path, "/controller") || !strcmp(path, "/controller/"))) { to_settings(c); return; }
    if (c->page && !access(mode_file, F_OK)) { to_settings(c); return; }

    go_connect(c, goes_to(path));
}

static void read_head(struct conn *c)
{
    ssize_t n = recv(c->c, c->up.b + c->up.len, BUF - c->up.len, 0);
    if (n < 0 && (errno == EAGAIN || errno == EINTR)) return;
    if (n <= 0) { drop(c, 0); return; }
    c->up.len += n;
    if (memmem(c->up.b, c->up.len, "\r\n\r\n", 4) || c->up.len >= HEAD_MAX) on_request(c);
}

/* ------------------------------------------------------------ passing on */

/* 0 = fine, -1 = this connection is broken */
static int fill(struct conn *c, int fd, struct pipe *p)
{
    if (p->off && p->off + p->len == BUF) { memmove(p->b, p->b + p->off, p->len); p->off = 0; }
    size_t room = BUF - p->off - p->len;
    if (!room || p->eof) return 0;
    ssize_t n = recv(fd, p->b + p->off + p->len, room, 0);
    if (n < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
    if (!n) p->eof = 1;
    p->len += n;
    c->t = now_ms();
    return 0;
}

static int flush(struct conn *c, int fd, struct pipe *p)
{
    if (p->len) {
        ssize_t n = send(fd, p->b + p->off, p->len, MSG_NOSIGNAL);
        if (n < 0) return errno == EAGAIN || errno == EINTR ? 0 : -1;
        p->off += n;
        p->len -= n;
        if (!p->len) p->off = 0;
        c->t = now_ms();
    }
    if (p->eof && !p->len && !p->shut) { p->shut = 1; shutdown(fd, SHUT_WR); }
    return 0;
}

static void pass(struct conn *c, int cr, int ur)
{
    if (cr & (POLLIN | POLLHUP | POLLERR) && fill(c, c->c, &c->up) < 0) { drop(c, 0); return; }
    if (flush(c, c->u, &c->up) < 0) c->up.len = 0, c->up.eof = c->up.shut = 1;   /* the answer may still come */
    if (ur & (POLLIN | POLLHUP | POLLERR) && fill(c, c->u, &c->down) < 0) { drop(c, 1); return; }
    if (flush(c, c->c, &c->down) < 0) { drop(c, 0); return; }
    if (c->down.shut) { close(c->u); c->u = -1; to_state(c, DRAIN); }
}

/* -------------------------------------------------------------------- main */

static void accept_one(int lfd)
{
    int fd = accept(lfd, NULL, NULL);
    if (fd < 0) return;
    struct conn *c = NULL;
    for (int i = 0; i < MAX_CONNS && !c; i++) if (conns[i].st == FREE) c = &conns[i];
    if (!c) { close(fd); return; }
    set_sock(fd);
    c->c = fd; c->u = -1; c->page = 0;
    c->up.len = c->up.off = c->down.len = c->down.off = 0;
    c->up.eof = c->up.shut = c->down.eof = c->down.shut = 0;
    to_state(c, HEAD);
}

static int addr_of(const char *s, struct sockaddr_in *a)
{
    char ip[64];
    snprintf(ip, sizeof ip, "%s", s);
    char *p = strchr(ip, ':');
    if (p) *p++ = 0;
    a->sin_port = htons(p ? atoi(p) : 80);
    return inet_pton(AF_INET, ip, &a->sin_addr) == 1;
}

static int usage(void)
{
    fprintf(stderr, "usage: web_front [--listen ADDR] [--port PORT] [--solo ADDR[:PORT]] [--settings PORT]\n"
                    "                 [--params PORT] [--cockpit PORT] [--site PORT] [--mode-file FILE] [--nice N]\n");
    return 1;
}

int main(int argc, char **argv)
{
    const char *solo_at = "10.1.1.10:80";
    int port = 80, nice_by = 10, one = 1;
    for (int i = 1; i < argc; i += 2) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
        if (!v) return usage();
        if (!strcmp(a, "--listen")) listen_ip = v;
        else if (!strcmp(a, "--port")) port = atoi(v);
        else if (!strcmp(a, "--solo")) solo_at = v;
        else if (!strcmp(a, "--settings")) settings_port = atoi(v);
        else if (!strcmp(a, "--params")) params_port = atoi(v);
        else if (!strcmp(a, "--cockpit")) cockpit_port = atoi(v);
        else if (!strcmp(a, "--site")) site_port = atoi(v);
        else if (!strcmp(a, "--mode-file")) mode_file = v;
        else if (!strcmp(a, "--nice")) nice_by = atoi(v);
        else return usage();
    }
    struct sockaddr_in la = { .sin_family = AF_INET };
    if (!addr_of(solo_at, &solo) || !addr_of(listen_ip, &la)) return usage();
    la.sin_port = htons(port);
    setpriority(PRIO_PROCESS, 0, nice_by);
    signal(SIGPIPE, SIG_IGN);
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);

    int lfd = socket(AF_INET, SOCK_STREAM, 0);
    setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    setsockopt(lfd, IPPROTO_IP, IP_FREEBIND, &one, sizeof one);  /* 10.1.1.1 comes and goes with the Wi-Fi */
    if (lfd < 0 || bind(lfd, (struct sockaddr *)&la, sizeof la) < 0 || listen(lfd, 32) < 0) {
        fprintf(stderr, "web_front: %s:%d: %s\n", listen_ip, port, strerror(errno));
        return 1;
    }
    set_sock(lfd);
    printf("web_front on http://%s:%d, the Solo at %s\n", listen_ip, port, solo_at);
    fflush(stdout);

    while (!quit) {
        struct pollfd p[1 + 2 * MAX_CONNS];
        int ci[MAX_CONNS], ui[MAX_CONNS], n = 1, busy = 0;
        p[0] = (struct pollfd){ lfd, POLLIN, 0 };
        for (int i = 0; i < MAX_CONNS; i++) {
            struct conn *c = &conns[i];
            ci[i] = ui[i] = 0;
            if (c->st == FREE) continue;
            busy = 1;
            int ce = 0, ue = 0;
            if (c->st == HEAD || c->st == DRAIN) ce = POLLIN;
            if (c->st == REPLY) ce = POLLOUT;
            if (c->st == CONNECTING) ue = POLLOUT;
            if (c->st == PASS) {
                if (!c->up.eof && c->up.len < BUF) ce |= POLLIN;
                if (c->down.len) ce |= POLLOUT;
                if (!c->down.eof && c->down.len < BUF) ue |= POLLIN;
                if (c->up.len) ue |= POLLOUT;
            }
            /* a closed side with nothing to do would wake poll over and over (POLLHUP) */
            if (ce) { ci[i] = n; p[n++] = (struct pollfd){ c->c, ce, 0 }; }
            if (ue) { ui[i] = n; p[n++] = (struct pollfd){ c->u, ue, 0 }; }
        }
        if (poll(p, n, busy ? 500 : -1) < 0) continue;
        long long t = now_ms();
        for (int i = 0; i < MAX_CONNS; i++) {
            struct conn *c = &conns[i];
            int cr = ci[i] ? p[ci[i]].revents : 0, ur = ui[i] ? p[ui[i]].revents : 0;
            switch (c->st) {
            case FREE: break;
            case HEAD:
                if (cr) read_head(c);
                else if (t - c->t > HEAD_MS) drop(c, 0);
                break;
            case CONNECTING:
                if (ur) {
                    int err = 0;
                    socklen_t l = sizeof err;
                    getsockopt(c->u, SOL_SOCKET, SO_ERROR, &err, &l);
                    if (err) no_answer(c);
                    else { to_state(c, PASS); pass(c, 0, 0); }
                } else if (t - c->t > CONNECT_MS) no_answer(c);
                break;
            case PASS:
                if (cr || ur) pass(c, cr, ur);
                else if (t - c->t > IDLE_MS) drop(c, 1);
                break;
            case REPLY:
                if (cr) {
                    c->down.eof = 1;
                    if (flush(c, c->c, &c->down) < 0) drop(c, 0);
                    else if (c->down.shut) to_state(c, DRAIN);
                } else if (t - c->t > HEAD_MS) drop(c, 0);
                break;
            case DRAIN:                    /* read what the browser still sends, or it loses the answer */
                if (cr) {
                    ssize_t k = recv(c->c, c->up.b, BUF, 0);
                    if (!k || (k < 0 && errno != EAGAIN && errno != EINTR)) { drop(c, 0); break; }
                }
                if (t - c->t > DRAIN_MS) drop(c, 0);
                break;
            }
        }
        if (p[0].revents) accept_one(lfd);
    }
    return 0;
}
