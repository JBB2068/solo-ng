# Solo watchdog (Python 2.7): every 5 s log time, whether /bin/busybox's bytes in the
# page cache still hash the same, and whether new busybox processes still run.
import hashlib, os, subprocess, time
LOG = "/log/solo-openipc/wd.log"
def h(p):
    return hashlib.md5(open(p, "rb").read()).hexdigest()
ref = {p: h(p) for p in ("/bin/busybox", "/bin/busybox.nosuid") if os.path.exists(p)}
f = open(LOG, "a")
while True:
    t = time.strftime("%H:%M:%S")
    bad = [p for p in ref if h(p) != ref[p]]
    try:
        rc = subprocess.call(["/bin/sh", "-c", "echo ok | grep -q ok"])
    except Exception as e:
        rc = repr(e)
    up = open("/proc/uptime").read().split()[0]
    stuck = []   # processes in uninterruptible sleep (D); /proc/PID/stat is safe to read
    for d in os.listdir("/proc"):
        if d.isdigit():
            try:
                st = open("/proc/%s/stat" % d).read()
                name, rest = st[st.index("(") + 1:st.rindex(")")], st[st.rindex(")") + 2:]
                if rest[0] == "D":
                    stuck.append("%s:%s" % (d, name))
            except (IOError, ValueError):
                pass
    f.write("%s up=%s md5_changed=%s sh_grep_rc=%s D=%s\n" % (t, up, ",".join(bad) or "none", rc, ",".join(stuck) or "-"))
    f.flush(); os.fsync(f.fileno())
    time.sleep(5)
