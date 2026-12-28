# Shared by install.sh, uninstall.sh and keep-start.sh of the drone package (sourced; R set, the first two also
# set URL, WAIT, JOB, STATUS).
INIT_NOTE="# SoloWebUtility2 web server on port 80 (respawned by init)"
INIT_LINE="SWU:345:respawn:/usr/bin/python /usr/bin/SoloWebUtility2/solo_web_app.py >>/log/solowebutility.log 2>&1"
RC_LINE="[ -f /log/SoloWebUtility2/keep-start.sh ] && sh /log/SoloWebUtility2/keep-start.sh || true  # solo-drone"

say() { echo "$(date +%H:%M:%S) $1: $2"; echo "$JOB $1 $2" > $STATUS.new && mv $STATUS.new $STATUS; }
die() { rm -rf $R/log/SoloWebUtility2.new; say "failed" "$*"; exit 1; }

# The running Utility's process ids (by command line: BusyBox ps cuts it off).
app_pids() {
    for p in /proc/[0-9]*; do
        tr '\0' ' ' < $p/cmdline 2>/dev/null | grep -q "^[^ ]*python[0-9.]* [^ ]*SoloWebUtility2/solo_web_app.py" && echo "${p#/proc/}"
    done
}

# What must not be interrupted: the Utility's own answer, and the update programs.
busy() {
    wget -q -O - $URL/api/busy 2>/dev/null | sed -n 's/.*"busy": *"\([^"]*\)".*/\1/p'
    for p in /proc/[0-9]*; do
        tr '\0' ' ' < $p/cmdline 2>/dev/null | grep -q -E '^[^ ]*python[0-9.]* [^ ]*(pixhawk|uploader|px_uploader|gimbal_update)\.py|^[^ ]*sh [^ ]*sololink_config .*--(update|reset)' && \
            { echo "An update is running on the Solo"; break; }
    done
}

# init starts it again by itself (respawn); telinit makes it read a changed inittab.
restart() {
    if [ -n "$SOLO_DRONE_RESTART" ]; then sh -c "$SOLO_DRONE_RESTART"; return; fi
    telinit q 2>/dev/null || kill -HUP 1
    for p in $(app_pids); do kill $p 2>/dev/null; done
}

# True once the page answers with the version that is in the folder now.
answers() {
    v=$(sed -n 's/^ *"version": *"\([^"]*\)".*/\1/p' $R/log/SoloWebUtility2/version.json | head -n 1)
    n=0; sleep 2
    while [ $n -lt $WAIT ]; do
        wget -q -O - $URL/api/busy 2>/dev/null | grep -q '"busy"' && \
            wget -q -O - $URL/api/version 2>/dev/null | grep -q "\"$v\"" && return 0
        n=$((n + 3)); sleep 3
    done
    return 1
}

add_inittab() {
    { cat $R/etc/inittab; echo; echo "$INIT_NOTE"; echo "$INIT_LINE"; } > $R/etc/inittab.new && \
        chmod 644 $R/etc/inittab.new && mv $R/etc/inittab.new $R/etc/inittab
}

# The line that runs keep-start.sh at every start, before the last "exit 0". Only for a version that has it.
add_rc_local() {
    [ -f $R/log/SoloWebUtility2/keep-start.sh ] && [ -s $R/etc/rc.local ] || return 0
    grep -q keep-start.sh $R/etc/rc.local && return 0
    [ -e $R/etc/rc.local.solo-drone.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-drone.bak
    awk -v line="$RC_LINE" '{ l[NR] = $0; if ($0 ~ /^[ \t]*exit 0[ \t]*$/) at = NR }
        END { for (i = 1; i <= NR; i++) { if (i == at) print line; print l[i] } if (!at) print line }' $R/etc/rc.local > $R/etc/rc.local.new
    [ -s $R/etc/rc.local.new ] && chmod 755 $R/etc/rc.local.new && mv $R/etc/rc.local.new $R/etc/rc.local
}

take_out_inittab() {
    grep -v -e '^SWU:' -e 'solo_web_app' -e 'SoloWebUtility2 web server' -e 'SoloWebUtility2 continuous' $R/etc/inittab > $R/etc/inittab.new
    [ -s $R/etc/inittab.new ] && chmod 644 $R/etc/inittab.new && mv $R/etc/inittab.new $R/etc/inittab
}

old_rc_local() {     # versions before the inittab line started from here; also takes out RC_LINE
    grep -q -e SoloWebUtility -e solo_web_app $R/etc/rc.local 2>/dev/null || return 0
    [ -e $R/etc/rc.local.solo-drone.bak ] || cp -p $R/etc/rc.local $R/etc/rc.local.solo-drone.bak
    grep -v -e SoloWebUtility -e solo_web_app $R/etc/rc.local > $R/etc/rc.local.new
    chmod 755 $R/etc/rc.local.new && mv $R/etc/rc.local.new $R/etc/rc.local
}