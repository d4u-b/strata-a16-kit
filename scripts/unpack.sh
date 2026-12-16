#!/bin/sh
# Put a bundle or a sync in place on the server.  No network, no root.  Run it from its folder or give its path:
#     sh unpack.sh /path/to/strata-a16-kit
# First time: makes the kit there.  Later: brings the kit that is there to the file's commit (fast-forward only:
# local commits are never thrown away, the script stops and says so).
# A bundle (./kit bundle): then it loads the images and unpacks the prebuilt release when the bundle has them, and
# runs ./kit doctor.  A sync (./kit sync make): then the kit itself does the rest (./kit sync apply).
set -eu
B=$(cd "$(dirname "$0")" && pwd)
K="${1:?give the folder of the kit, for example: sh unpack.sh \$HOME/strata-a16-kit}"
cd "$B"
sha256sum -c SHA256SUMS >/dev/null || { echo "a file is damaged (see above): copy it again"; exit 1; }
echo "the files are whole"
INFO=BUNDLE.json; [ -f SYNC.json ] && INFO=SYNC.json
val() { sed -n "s/^ *\"$1\": *\"\{0,1\}\([^\",]*\)\"\{0,1\},\{0,1\}\$/\1/p" "$INFO" | head -1; }
BRANCH=$(val kit_branch); KIT=$(val kit_commit); PIN=$(val strata_commit); PRE=$(val prebuilt); REL=$(val release)
if [ ! -d "$K/.git" ]; then
    [ -e "$K" ] && [ -n "$(ls -A "$K" 2>/dev/null)" ] && { echo "$K exists and is not a kit: give an empty or a new folder"; exit 1; }
    git clone -q -b "$BRANCH" "$B/kit.bundle" "$K"
    git -C "$K" remote remove origin
    echo "made the kit in $K"
else
    [ -z "$(git -C "$K" status --porcelain --untracked-files=no --ignore-submodules=all)" ] || { echo "$K has changes that are not committed: commit or undo them first (git -C $K status)"; exit 1; }
    git -C "$K" fetch -q --no-recurse-submodules "$B/kit.bundle" "$BRANCH"
    git -C "$K" merge -q --ff-only FETCH_HEAD || { echo "$K has commits of its own that the bundle does not have: nothing was changed. Merge by hand: git -C $K merge FETCH_HEAD"; exit 1; }
    echo "brought the kit in $K to $(git -C "$K" rev-parse --short=12 HEAD)"
fi
[ "$(git -C "$K" rev-parse HEAD)" = "$KIT" ] || echo "note: the kit is at $(git -C "$K" rev-parse --short=12 HEAD), the bundle was made at $(echo "$KIT" | cut -c1-12)"
if [ -f SYNC.json ]; then         # a sync: the kit that is in place now knows the rest
    cd "$K" && exec ./kit sync apply "$B" --kit-done
fi
# Strata: the submodule's objects come from strata.bundle, never from the network
S="$K/strata"
if [ ! -e "$S/.git" ]; then
    rm -rf "$S"
    git clone -q --no-checkout "$B/strata.bundle" "$S"
    git -C "$S" remote set-url origin "$(git -C "$K" config -f .gitmodules submodule.strata.url)"
    git -C "$K" submodule -q init strata
    git -C "$K" submodule -q absorbgitdirs strata 2>/dev/null || true
fi
git -C "$S" fetch -q --no-recurse-submodules "$B/strata.bundle" 'refs/kit/pin:refs/kit/pin' 'refs/tags/*:refs/tags/*' 2>/dev/null || git -C "$S" fetch -q --no-recurse-submodules "$B/strata.bundle" 'refs/kit/pin:refs/kit/pin'
[ -z "$(git -C "$S" status --porcelain 2>/dev/null)" ] || { echo "strata/ has local changes: nothing more was done (git -C $S status)"; exit 1; }
git -C "$S" checkout -q --detach "$PIN"
echo "strata/ is at $(git -C "$S" describe --tags --always) ($(echo "$PIN" | cut -c1-12))"
[ -f "$K/site.env" ] || { cp "$K/site.env.example" "$K/site.env"; echo "wrote $K/site.env from the example: set KIT_MODELS and KIT_DATA in it"; }
if [ -d "$B/images" ]; then
    for f in "$B"/images/*.tar "$B"/images/*.tar.zst; do
        if [ -f "$f" ]; then (cd "$K" && ./kit image load "$f"); fi
    done
fi
if [ -n "$PRE" ] && [ "$PRE" != "false" ] && [ -f "$B/$PRE" ]; then
    OUT=$(cd "$K" && python3 -c "import sys; sys.dont_write_bytecode=True; sys.path.insert(0,'.'); from kitlib.core import out_dir; print(out_dir('releases'))")
    mkdir -p "$OUT"
    if [ -e "$OUT/$REL" ]; then echo "release $REL is there already ($OUT/$REL): left as it is"
    else gzip -dc "$B/$PRE" | tar -C "$OUT" -xf - && echo "unpacked the prebuilt release $REL into $OUT"; fi
fi
echo
(cd "$K" && ./kit doctor) || true
echo
echo "Next, in $K:   ./kit source apply && ./kit build      (or use the prebuilt release)"
echo "               ./kit model check <name>               (./kit model list names them)"
