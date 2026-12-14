#!/bin/bash
# test-android.sh   (from the repo root, with an emulator running; contacts no real device)
# Installs the test version of the phone setup, taps Install, and lets it run the whole setup against
# fake-devices.py on this computer (10.0.2.2 as seen from the emulator). Then checks that the
# version for owners starts too. Photos and logs go to android-test/.
# With "old" as the argument the pretend devices need the Open Solo update first.
set -eu
old=${1:-}
out=android-test${old:+-$old} apk=${APK:-android/app/build/outputs/apk}
app=com.opensolo.solongsetup
mkdir -p $out
shot() { adb exec-out screencap -p > "$out/$1.png"; }
wait_for() {    # pattern, seconds
    for _ in $(seq "$2"); do adb logcat -d -s solo-ng:I | grep -q "$1" && return 0; sleep 1; done
    return 1
}
on_screen() {   # prints the middle of the thing with this text
    adb shell uiautomator dump /sdcard/ui.xml > /dev/null 2>&1 || return 1
    adb shell cat /sdcard/ui.xml | tr '>' '\n' | grep "text=\"$1\"" | head -n 1 |
        sed -E 's/.*bounds="\[([0-9]+),([0-9]+)\]\[([0-9]+),([0-9]+)\]".*/\1 \2 \3 \4/' |
        awk 'NF == 4 { print int(($1 + $3) / 2), int(($2 + $4) / 2); ok = 1 } END { exit !ok }'
}
tap() {         # text, seconds to wait for it
    for _ in $(seq "$2"); do
        if at=$(on_screen "$1"); then adb shell input tap $at; return 0; fi
        sleep 1
    done
    echo "not on the screen: $1"; shot missing; adb logcat -d > $out/logcat.txt; return 1
}

python3 scripts/host/fake-devices.py ${old:+--old} 2201 2202 > $out/devices.log 2>&1 &
devices=$!
trap 'kill $devices' EXIT
adb logcat -G 16M
adb logcat -c
adb shell settings put global hide_error_dialogs 1       # the emulator's own home screen sometimes hangs
adb uninstall $app > /dev/null 2>&1 || true       # an earlier test's, signed with another key
adb install -r $apk/debug/app-debug.apk
adb shell am start -W -n $app/.MainActivity --es test_host 10.0.2.2
for _ in $(seq 90); do on_screen Install > /dev/null && break; sleep 1; done
shot 1-start
tap Install 30
sleep 4; shot 2-running
[ -z "$old" ] || { tap Update 90; sleep 20; shot 2-updating; }
wait_for "solo-ng *: END [df]" 600 || true
sleep 2; shot 3-end
adb logcat -d > $out/logcat.txt
adb logcat -d -s solo-ng:I | tail -n 60
cat $out/devices.log
grep -q "END done: Solo-NG is installed on the controller\." $out/logcat.txt
grep -qE "controller: package of [0-9]+ bytes" $out/devices.log
if grep -q "solo: package of" $out/devices.log; then echo "a package went to the Solo"; exit 1; fi
[ -z "$old" ] || { grep -q "solo: Open Solo 4 images arrived complete, 4 Cube files" $out/devices.log
    echo "Open Solo update in the emulator: PASS"; adb uninstall $app; exit 0; }
echo "whole setup in the emulator: PASS"

# The version for owners, signed with a throwaway key here: does it start, and ask for the Wi-Fi?
adb uninstall $app
tools=$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -n 1)
keytool -genkeypair -keystore /tmp/t.ks -storepass throwaway -alias t -keyalg RSA -dname CN=test 2> /dev/null
"$tools/apksigner" sign --ks /tmp/t.ks --ks-pass pass:throwaway --out /tmp/t.apk $apk/release/app-release-unsigned.apk
adb install /tmp/t.apk
adb shell am start -W -n $app/.MainActivity --es test_host 10.0.2.2
tap Install 90
sleep 12; shot 4-owners-wifi
adb shell dumpsys activity activities | grep -m 3 -i "resumed" | tee $out/4.txt
[ "$(grep -c "solo-ng-controller/install.sh" $out/devices.log)" = 1 ] || { echo "the owners' version took the test address"; exit 1; }
echo "version for owners starts: PASS"
