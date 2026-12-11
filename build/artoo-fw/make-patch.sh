#!/bin/sh
# Regenerate patches/0001-host-text-page.patch from edited copies of the firmware sources.
#   make-patch.sh <artoo source dir> <dir with edited src files>
# Every file in the edited dir replaces src/<name>; the diff against the source is the patch.
set -e
SRC=$1; ED=$2
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d)
mkdir -p "$T/a/src" "$T/b/src"
for f in "$ED"/*; do
    n=$(basename "$f")
    cp "$SRC/src/$n" "$T/a/src/$n"
    tr -d '\r' < "$f" > "$T/b/src/$n"
done
mkdir -p "$HERE/patches"
(cd "$T" && diff -ru a b > "$HERE/patches/0001-host-text-page.patch") || true
rm -rf "$T"
grep -c '^@@' "$HERE/patches/0001-host-text-page.patch"
