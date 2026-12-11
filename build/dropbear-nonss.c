/* Linked into the static dropbear client for Artoo (build/build-dropbear.sh).
 * Static glibc answers getpwuid() & co. by loading the target's NSS libraries, and
 * Artoo's EGLIBC 2.18 ones abort a newer static glibc ("Fatal glibc error:
 * _dl_call_libc_early_init"). The client only runs as root, so answer without NSS. */
#include <pwd.h>
#include <shadow.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

static struct passwd root_pw;

static struct passwd *root(void)
{
    const char *home = getenv("HOME");
    root_pw.pw_name = "root";
    root_pw.pw_passwd = "x";
    root_pw.pw_uid = 0;
    root_pw.pw_gid = 0;
    root_pw.pw_gecos = "root";
    root_pw.pw_dir = (char *)(home && *home ? home : "/home/root");
    root_pw.pw_shell = "/bin/sh";
    return &root_pw;
}

struct passwd *getpwuid(uid_t uid)
{
    return uid == 0 ? root() : NULL;
}

struct passwd *getpwnam(const char *name)
{
    return name && strcmp(name, "root") == 0 ? root() : NULL;
}

struct spwd *getspnam(const char *name)
{
    (void)name;
    return NULL;
}
