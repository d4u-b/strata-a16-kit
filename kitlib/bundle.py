"""Everything the other machine needs, as files in one folder: the kit and Strata as git bundles, and on request
the images and the built release.  unpack.sh in that folder puts it in place on the server with one command.
The server never needs the network: git reads the bundles, podman loads the image archives."""
import argparse
import datetime
import os
import shutil
import subprocess

from .core import ROOT, Stop, cfg, git, image_id, image_ref, out_dir, read_json, release_name, run, say, sha256_file, strata_dir, write_json
from . import build, images, source


def main(argv):
    ap = argparse.ArgumentParser(prog="kit bundle")
    ap.add_argument("--images", action="store_true", help="put the build and run image archives in (about 8 GB)")
    ap.add_argument("--release", action="store_true", help="put the built release in, so the server need not compile")
    ap.add_argument("--out", help="the folder to write (default: out/bundles/<release>-<date>)")
    a = ap.parse_args(argv)
    rel = release_name()
    commit = source.pin()
    if git(ROOT, "status", "--porcelain", "--untracked-files=no"):
        raise Stop("the kit has changes that are not committed. A bundle carries commits: commit first (git status).")
    recorded = git(ROOT, "ls-tree", "HEAD", cfg()["strata"]["path"]).split()[2]
    if recorded != commit:
        raise Stop("strata/ is at %s, the kit's last commit records %s. Commit the new pin first (git add strata)." % (commit[:12], recorded[:12]))
    dest = os.path.abspath(a.out or out_dir("bundles", "%s-%s" % (rel, datetime.datetime.now().strftime("%Y%m%d-%H%M"))))
    if os.path.exists(dest) or os.path.exists(dest + ".tar"):
        raise Stop("%s (or its .tar) exists already" % dest)
    if a.images:
        for kind in images.KINDS:
            arch = images.archive_path(kind)
            if not os.path.exists(arch) or not os.path.exists(arch + ".json"):
                raise Stop("the %s image is not saved yet: ./kit image save %s" % (kind, kind))
            if (read_json(arch + ".json") or {}).get("id") != image_id(image_ref(kind)):
                raise Stop("the saved %s image is not the one that is built now: ./kit image save %s" % (kind, kind))
    if a.release:
        build.need_release(rel)
    os.makedirs(dest)
    try:
        return write(a, dest, rel, commit)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        for p in (dest + ".tar", dest + ".tar.json"):
            if os.path.exists(p):
                os.remove(p)
        raise


def write(a, dest, rel, commit):
    branch = git(ROOT, "rev-parse", "--abbrev-ref", "HEAD")
    run(["git", "-C", ROOT, "bundle", "create", os.path.join(dest, "kit.bundle"), branch], capture=True)
    sub = strata_dir()
    ref = "refs/kit/pin"
    git(sub, "update-ref", ref, commit)
    tags = (git(sub, "tag", "--points-at", commit) or "").split()
    run(["git", "-C", sub, "bundle", "create", os.path.join(dest, "strata.bundle"), ref] + ["refs/tags/" + t for t in tags], capture=True)
    info = {"release": rel, "kit_branch": branch, "kit_commit": git(ROOT, "rev-parse", "HEAD"), "strata_commit": commit,
            "images": [], "prebuilt": False, "made": datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}
    if a.images:
        os.makedirs(os.path.join(dest, "images"))
        for kind in images.KINDS:
            arch = images.archive_path(kind)
            for p in (arch, arch + ".json"):
                shutil.copy(p, os.path.join(dest, "images"))
            info["images"].append(os.path.basename(arch))
    if a.release:
        rdir = build.need_release(rel)
        name = "release-%s.tar.gz" % rel
        gz = "pigz" if shutil.which("pigz") else "gzip"
        with open(os.path.join(dest, name), "wb") as f:
            t = subprocess.Popen(["tar", "-C", os.path.dirname(rdir), "-cf", "-", os.path.basename(rdir)], stdout=subprocess.PIPE)
            z = subprocess.call([gz, "-c"], stdin=t.stdout, stdout=f)
            t.stdout.close()
            if t.wait() != 0 or z != 0:
                raise Stop("could not pack the release")
        info["prebuilt"] = name
    shutil.copy(os.path.join(ROOT, "scripts", "unpack.sh"), dest)
    write_json(os.path.join(dest, "BUNDLE.json"), info)
    names = sorted(n for n in os.listdir(dest) if n != "images") + sorted("images/" + n for n in os.listdir(os.path.join(dest, "images"))) \
        if a.images else sorted(os.listdir(dest))
    with open(os.path.join(dest, "SHA256SUMS"), "w") as f:
        for n in names:
            f.write("%s  %s\n" % (sha256_file(os.path.join(dest, n)), n))
    total = sum(os.path.getsize(os.path.join(dest, n)) for n in names)
    say("bundle of %s: %s  (%.2f GB)" % (rel, dest, total / 1e9))
    for n in names:
        say("  %10.1f MB  %s" % (os.path.getsize(os.path.join(dest, n)) / 1e6, n))
    tar = dest + ".tar"
    run(["tar", "-C", os.path.dirname(dest), "-cf", tar, os.path.basename(dest)])
    write_json(tar + ".json", {"file": os.path.basename(tar), "bytes": os.path.getsize(tar), "sha256": sha256_file(tar)})
    say("one file to carry: %s  (%.2f GB, sha256 %s...)" % (tar, os.path.getsize(tar) / 1e9, sha256_file(tar)[:16]))
    say("On the server:  tar xf %s && sh %s/unpack.sh /path/to/strata-a16-kit" % (os.path.basename(tar), os.path.basename(dest)))
    from . import sync
    sync.note_bundle(dest)       # the next ./kit sync make carries only what came after this bundle
    return 0
