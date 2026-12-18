"""Small files that bring the other machine up to date.

A bundle (./kit bundle) is everything: 4 GB.  A sync is only what the other machine lacks: the kit's commits, the
new commits of Strata, an image it does not have, and of a release only the files whose content it does not have.
The CUDA libraries are three quarters of a release and the same from build to build, so they travel once.

    laptop   ./kit sync make             ->  out/sync/<name>.tar     carry it to the server
    server   ./kit sync apply <file>     (on a server whose kit has no sync yet, or no kit at all:
                                          tar xf <file> && sh <name>/unpack.sh <kit folder>)
    server   ./kit sync make             ->  out/sync/<name>.tar     what the server has, and its results
    laptop   ./kit sync apply <file>

The laptop keeps a note of what the server has (out/sync/peer.json): what the server last told it, and what the
laptop sent since.  A file that expects something the server does not have changes nothing there but the kit's
commits, and says what is missing.
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile

from .core import ROOT, Stop, cfg, data_dir, git, image_id, image_ref, out_dir, podman, read_json, release_name, role, \
    run, say, sha256_file, strata_dir, write_json
from . import build, images, source

HEX = set("0123456789abcdef")
LINK_FROM = 1 << 16        # in a release, files of this size and more with the same content are stored once
ZSTD = ["zstd", "-q", "-T0", "-12", "--long=27"]     # measured on a release: 374 MB in 21 s (gzip: 551 MB)


def sync_dir(*parts):
    return out_dir("sync", *parts)


def now():
    return datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def mb(n):
    return "%.1f MB" % (n / 1e6)


# ---------------------------------------------------------------- what the other machine has

def load_peer():
    p = read_json(sync_dir("peer.json"), {}) or {}
    p.setdefault("told", {})       # what the other machine said it has (its last sync file)
    p.setdefault("sent", [])       # what this machine sent since then
    return p


def save_peer(p):
    os.makedirs(sync_dir(), exist_ok=True)
    write_json(sync_dir("peer.json"), p)


def peer_state(peer):
    """What the other machine has, as far as this one knows: what it said, then what was sent since."""
    st = {"kit": "", "pin": "", "images": {}, "releases": {}, "blobs": set()}
    for part in [peer.get("told") or {}] + list(peer.get("sent") or []):
        st["kit"] = part.get("kit") or st["kit"]
        st["pin"] = part.get("pin") or st["pin"]
        st["images"].update(part.get("images") or {})
        st["releases"].update(part.get("releases") or {})
        st["blobs"].update(part.get("blobs") or [])
    return st


def note_sent(entry):
    peer = load_peer()
    peer["sent"].append(entry)
    save_peer(peer)


def note_bundle(dest):
    """A bundle was made: note what it carries, so that the next sync sends only what came after it."""
    info = read_json(os.path.join(dest, "BUNDLE.json"))
    if not info:
        raise Stop("%s is not a bundle folder (no BUNDLE.json)" % dest)
    entry = {"name": os.path.basename(dest), "made": info.get("made", ""), "kit": info["kit_commit"],
             "pin": info["strata_commit"], "images": {}, "releases": {}, "blobs": []}
    for n in info.get("images") or []:
        meta = read_json(os.path.join(dest, "images", n + ".json")) or {}
        if meta.get("image"):
            entry["images"][meta["image"]] = meta.get("id", "")
    if info.get("prebuilt"):
        rdir = build.release_dir(info["release"])
        if os.path.exists(os.path.join(rdir, "RELEASE.json")):
            m = manifest(rdir)
            entry["releases"][info["release"]] = m["id"]
            entry["blobs"] = sorted(set(f[3] for f in m["files"]))
    note_sent(entry)
    return entry


# ---------------------------------------------------------------- the files of a release

def inside(root, rel):
    """root/rel, for a path that came out of a file: never outside root."""
    parts = rel.split("/")
    if not rel or rel.startswith("/") or any(p in ("", ".", "..") for p in parts):
        raise Stop("a path in the file is not one the kit writes: %r" % rel)
    return os.path.join(root, *parts)


def manifest(rdir):
    """Every file of a release: path, mode, size, sha256; its folders and links; and one id for all of it.
    Checksums are remembered by size and time (out/sync/hashes.json), so a release is read once."""
    cache_path = sync_dir("hashes.json")
    cache = read_json(cache_path, {}) or {}
    seen, files, links, dirs = {}, [], [], []
    for base, dnames, fnames in os.walk(rdir):
        for d in list(dnames):
            p = os.path.join(base, d)
            rel = os.path.relpath(p, rdir).replace(os.sep, "/")
            if os.path.islink(p):
                links.append([rel, os.readlink(p)])
                dnames.remove(d)
            else:
                dirs.append(rel)
        for n in fnames:
            p = os.path.join(base, n)
            rel = os.path.relpath(p, rdir).replace(os.sep, "/")
            if os.path.islink(p):
                links.append([rel, os.readlink(p)])
                continue
            st = os.stat(p)
            if not stat.S_ISREG(st.st_mode):
                raise Stop("%s is neither a file, a folder nor a link: a sync cannot carry it" % p)
            c = cache.get(p)
            sha = c[2] if c and c[0] == st.st_size and c[1] == st.st_mtime_ns else sha256_file(p)
            seen[p] = [st.st_size, st.st_mtime_ns, sha]
            files.append([rel, st.st_mode & 0o777, st.st_size, sha])
    for p, c in cache.items():                 # keep what is known of the other releases that are still here
        if p not in seen and os.path.exists(p):
            seen[p] = c
    os.makedirs(sync_dir(), exist_ok=True)
    write_json(cache_path, seen)
    m = {"files": sorted(files), "links": sorted(links), "dirs": sorted(dirs)}
    m["id"] = hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()
    return m


def local_blobs():
    """sha256 -> a file with that content, from the releases that are here."""
    idx = {}
    for n in build.releases():
        rdir = build.release_dir(n)
        for path, _mode, _size, sha in manifest(rdir)["files"]:
            idx.setdefault(sha, os.path.join(rdir, path))
    return idx


def users_of(rel):
    """The kit's containers that run from a release."""
    out = run([podman(), "ps", "--filter", "label=strata-a16.release=%s" % rel, "--format", "{{.Names}}"],
              check=False, capture=True)
    return (out or "").split()


# ---------------------------------------------------------------- folders, sums, tars

def write_sums(dest):
    names = []
    for base, _d, fnames in os.walk(dest):
        for n in fnames:
            names.append(os.path.relpath(os.path.join(base, n), dest).replace(os.sep, "/"))
    names.sort()
    with open(os.path.join(dest, "SHA256SUMS"), "w") as f:
        for n in names:
            f.write("%s  %s\n" % (sha256_file(os.path.join(dest, n)), n))
    return names


def check_sums(folder):
    sums = os.path.join(folder, "SHA256SUMS")
    if not os.path.exists(sums):
        raise Stop("%s has no SHA256SUMS: not a sync folder" % folder)
    for line in open(sums):
        want, name = line.rstrip("\n").split("  ", 1)
        p = inside(folder, name)
        if not os.path.exists(p) or sha256_file(p) != want:
            raise Stop("%s is missing or damaged: copy the sync file again" % name)


def one_tar(dest):
    tar = dest + ".tar"
    run(["tar", "-C", os.path.dirname(dest), "-cf", tar, os.path.basename(dest)])
    write_json(tar + ".json", {"file": os.path.basename(tar), "bytes": os.path.getsize(tar), "sha256": sha256_file(tar)})
    return tar


def extract_plain(t, members, into):
    """Write a tar's plain files and folders under `into`; nothing else is taken, and no path leaves it."""
    n = 0
    for m in members:
        dst = inside(into, m.name.rstrip("/"))
        if m.isdir():
            os.makedirs(dst, exist_ok=True)
        elif m.isreg():
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with open(dst, "wb") as out:
                shutil.copyfileobj(t.extractfile(m), out, 1 << 20)
            os.chmod(dst, 0o755 if m.mode & 0o100 else 0o644)
            n += 1
    return n


def unpack_tar(path):
    """A sync .tar -> out/sync/in/<name>.  Only plain files and folders under one top folder are taken."""
    with tarfile.open(path, "r:") as t:
        members = t.getmembers()
        tops = set(m.name.split("/")[0] for m in members)
        if len(tops) != 1:
            raise Stop("%s is not a sync file" % path)
        top = tops.pop()
        for m in members:
            if not (m.isreg() or m.isdir()):
                raise Stop("%s holds something that is not a file or a folder: not a sync file" % path)
        into = sync_dir("in")
        shutil.rmtree(os.path.join(into, top), ignore_errors=True)
        os.makedirs(into, exist_ok=True)
        extract_plain(t, members, into)
    return os.path.join(into, top)


def link_or_copy(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy(src, dst)


# ---------------------------------------------------------------- laptop: make

def plan(a, st):
    """What a sync from this laptop would carry for a server in state st.  Reads, changes nothing."""
    commit = source.pin()
    head = git(ROOT, "rev-parse", "HEAD")
    p = {"head": head, "branch": git(ROOT, "rev-parse", "--abbrev-ref", "HEAD"), "pin": commit, "kit_only": bool(a.kit_only),
         "source": "none", "base": "", "images": [], "releases": [], "blobs": {}, "notes": []}
    if st["kit"] and run(["git", "-C", ROOT, "cat-file", "-e", st["kit"] + "^{commit}"], check=False, capture=True) is not None:
        p["kit_new"] = int(git(ROOT, "rev-list", "--count", "%s..%s" % (st["kit"], head)) or 0)
    else:
        p["kit_new"] = None
    if a.kit_only:
        if st["pin"] and st["pin"] != commit:
            p["notes"].append("the kit wants Strata %s, the server has %s: --kit-only does not carry it" % (commit[:12], st["pin"][:12]))
        return p
    sub = strata_dir()
    if st["pin"] != commit:
        known = st["pin"] and run(["git", "-C", sub, "cat-file", "-e", st["pin"] + "^{commit}"], check=False, capture=True) is not None
        if not known:
            p["source"] = "full"
        elif int(git(sub, "rev-list", "--count", "%s..%s" % (st["pin"], commit)) or 0) == 0:
            p["source"] = "here"          # an older commit than the server's: its objects are there already
        else:
            p["source"], p["base"] = "delta", st["pin"]
    for kind in ["run"] + (["build"] if a.build_image else []):
        ref = image_ref(kind)
        if ref not in st["images"]:
            p["images"].append(kind)
    if not a.no_release:
        for n in (a.release or [release_name()]):
            rdir = build.release_dir(n)
            if not os.path.exists(os.path.join(rdir, "RELEASE.json")):
                if a.release:
                    raise Stop("release %s is not built here (./kit release list)" % n)
                p["notes"].append("release %s is not built here: the sync carries no release" % n)
                continue
            m = manifest(rdir)
            if st["releases"].get(n) == m["id"]:
                continue
            p["releases"].append((n, rdir, m))
            for path, _mode, size, sha in m["files"]:
                if sha not in st["blobs"] and sha not in p["blobs"]:
                    p["blobs"][sha] = (os.path.join(rdir, path), size)
    return p


def describe(p):
    if p["kit_new"] is None:
        say("  the kit: all of it (%s)" % p["head"][:12])
    else:
        say("  the kit: %d new commit(s), now %s" % (p["kit_new"], p["head"][:12]))
    if p["kit_only"]:
        say("  nothing else (--kit-only)")
    else:
        say("  Strata's source: %s" % {"none": "nothing, the server has %s" % p["pin"][:12],
                                         "here": "nothing, the server has the commits of %s" % p["pin"][:12],
                                         "full": "all of it, up to %s (about 140 MB)" % p["pin"][:12],
                                         "delta": "the commits from %s to %s" % (p["base"][:12], p["pin"][:12])}[p["source"]])
        say("  images: %s" % (", ".join(image_ref(k) for k in p["images"]) or "none, the server has them"))
        if not p["releases"]:
            say("  releases: none (the server has what is built here, or nothing is built)")
        for n, _rdir, m in p["releases"]:
            mine = set(f[3] for f in m["files"]) & set(p["blobs"])
            size = sum(p["blobs"][s][1] for s in mine)
            say("  release %s: %d of %d files, %s before packing" % (n, len(mine), len(m["files"]), mb(size)))
    for n in p["notes"]:
        say("  note: " + n)


def carry_data(a, dest):
    """Copy the --data files (paths under the data folder) into the sync: [{path, bytes, sha256, file}]."""
    out = []
    for rel in getattr(a, "data", None) or []:
        rel = rel.strip().strip("/")
        src = inside(data_dir(), rel)
        if not os.path.isfile(src) or os.path.islink(src):
            raise Stop("--data %s: no such file in the data folder (%s)" % (rel, data_dir()))
        file = "data/" + rel
        os.makedirs(os.path.dirname(inside(dest, file)), exist_ok=True)
        link_or_copy(src, inside(dest, file))
        out.append({"path": rel, "bytes": os.path.getsize(src), "sha256": sha256_file(src), "file": file})
        say("carrying %s (%s)" % (rel, mb(os.path.getsize(src))))
    return out


def put_data(folder, info):
    """Put the carried data files in place: only a file with the listed checksum; a different file there is moved aside first."""
    for d in info.get("data") or []:
        src, dst = inside(folder, d["file"]), inside(data_dir(), d["path"])
        if os.path.isfile(dst) and os.path.getsize(dst) == d["bytes"] and sha256_file(dst) == d["sha256"]:
            say("data %s is here already, the same file" % d["path"])
            continue
        if not os.path.isfile(src) or os.path.getsize(src) != d["bytes"] or sha256_file(src) != d["sha256"]:
            raise Stop("data %s: the file in the sync is not the one it lists. Nothing of it was put in place." % d["path"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        part = dst + ".sync-part"
        shutil.copyfile(src, part)
        if os.path.exists(dst):
            aside = dst + ".before-sync"
            os.replace(dst, aside)
            say("data %s: the file that was there is now %s" % (d["path"], os.path.basename(aside)))
        os.replace(part, dst)
        say("data %s is in place (%s)" % (d["path"], mb(d["bytes"])))


def make_laptop(a):
    commit = source.pin()
    if git(ROOT, "status", "--porcelain", "--untracked-files=no"):
        raise Stop("the kit has changes that are not committed. A sync carries commits: commit first (git status).")
    recorded = git(ROOT, "ls-tree", "HEAD", cfg()["strata"]["path"]).split()[2]
    if recorded != commit:
        raise Stop("strata/ is at %s, the kit's last commit records %s. Commit the new pin first (git add strata)." % (commit[:12], recorded[:12]))
    peer = load_peer()
    st = peer_state({} if a.full else peer)
    p = plan(a, st)
    todo = []
    for kind in p["images"]:
        ref = image_ref(kind)
        iid = image_id(ref)
        if not iid:
            raise Stop("the %s image %s is not built here: ./kit image build %s  (or --kit-only: only the kit's commits)" % (kind, ref, kind))
        arch = images.archive_path(kind)
        meta = read_json(arch + ".json") or {}
        if not os.path.exists(arch) or meta.get("id") != iid or meta.get("image") != ref:
            say("the %s image is not saved yet: saving it" % kind)
            images.save(kind)
            arch = images.archive_path(kind)
        todo.append((kind, ref, iid, arch))
    name = "sync-%s-%s" % (datetime.datetime.now().strftime("%Y%m%d-%H%M%S"), p["head"][:8])
    dest = sync_dir(name)
    if os.path.exists(dest) or os.path.exists(dest + ".tar"):
        raise Stop("%s exists already" % dest)
    os.makedirs(dest)
    try:
        run(["git", "-C", ROOT, "bundle", "create", os.path.join(dest, "kit.bundle"), p["branch"]], capture=True)
        if p["source"] in ("full", "delta"):
            sub = strata_dir()
            git(sub, "update-ref", "refs/kit/pin", commit)
            tags = (git(sub, "tag", "--points-at", commit) or "").split()
            run(["git", "-C", sub, "bundle", "create", os.path.join(dest, "strata.bundle"), "refs/kit/pin"] +
                ["refs/tags/" + t for t in tags] + (["^" + p["base"]] if p["source"] == "delta" else []), capture=True)
        info = {"format": 1, "from": "laptop", "name": name, "made": now(), "kit_branch": p["branch"], "kit_commit": p["head"],
                "kit_only": p["kit_only"], "strata_commit": commit, "strata": {"mode": p["source"], "base": p["base"]},
                "release": release_name(), "run_image": image_ref("run"), "images": [], "releases": {}, "carried": []}
        if todo:
            os.makedirs(os.path.join(dest, "images"))
        for kind, ref, iid, arch in todo:
            for f in (arch, arch + ".json"):
                link_or_copy(f, os.path.join(dest, "images", os.path.basename(f)))
            info["images"].append({"kind": kind, "ref": ref, "id": iid, "file": "images/" + os.path.basename(arch)})
        for n, _rdir, m in p["releases"]:
            info["releases"][n] = m
        info["data"] = carry_data(a, dest)
        if p["blobs"]:
            if not shutil.which("zstd"):
                raise Stop("zstd is not on this machine: a sync packs the files of a release with it")
            say("packing %d file(s) of the release, %s ..." % (len(p["blobs"]), mb(sum(v[1] for v in p["blobs"].values()))))
            with open(os.path.join(dest, "blobs.tar.zst"), "wb") as f:
                z = subprocess.Popen(ZSTD + ["-c"], stdin=subprocess.PIPE, stdout=f)
                with tarfile.open(fileobj=z.stdin, mode="w|") as t:
                    for sha in sorted(p["blobs"]):
                        t.add(p["blobs"][sha][0], arcname=sha, recursive=False)
                z.stdin.close()
                if z.wait() != 0:
                    raise Stop("zstd could not pack the files")
            info["carried"] = sorted(p["blobs"])
        shutil.copy(os.path.join(ROOT, "scripts", "unpack.sh"), dest)
        write_json(os.path.join(dest, "SYNC.json"), info)
        names = write_sums(dest)
        tar = one_tar(dest)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        for f in (dest + ".tar", dest + ".tar.json"):
            if os.path.exists(f):
                os.remove(f)
        raise
    entry = {"name": name, "made": info["made"], "kit": p["head"]}
    if not p["kit_only"]:
        entry.update({"pin": commit, "images": dict((ref, iid) for _k, ref, iid, _a in todo),
                      "releases": dict((n, m["id"]) for n, _r, m in p["releases"]), "blobs": sorted(p["blobs"])})
    if a.full:
        peer = {"told": {}, "sent": []}
        save_peer(peer)
    note_sent(entry)
    say("this sync carries:")
    describe(p)
    for n in names:
        say("  %10.2f MB  %s" % (os.path.getsize(os.path.join(dest, n)) / 1e6, n))
    shutil.rmtree(dest)
    say("one file to carry: %s  (%s, sha256 %s...)" % (tar, mb(os.path.getsize(tar)), sha256_file(tar)[:16]))
    say("On the server, in the kit:   ./kit sync apply /path/to/%s" % os.path.basename(tar))
    say("  (no kit there yet, or a kit from before ./kit sync:   tar xf %s && sh %s/unpack.sh /path/to/strata-a16-kit)" % (os.path.basename(tar), name))
    return 0


# ---------------------------------------------------------------- server: make

def have():
    """What this machine has: the answer the laptop needs to send exactly what is missing."""
    h = {"kit": git(ROOT, "rev-parse", "HEAD"), "pin": "", "images": {}, "releases": {}, "blobs": [],
         "applied": (read_json(sync_dir("applied.json"), []) or [])[-10:]}
    sub = strata_dir()
    if os.path.exists(os.path.join(sub, ".git")):
        h["pin"] = run(["git", "-C", sub, "rev-parse", "--verify", "-q", "HEAD"], check=False, capture=True) or ""
    for kind in images.KINDS:
        out = run([podman(), "images", "--format", "{{.Repository}}:{{.Tag}}", cfg()["images"][kind]["name"]], check=False, capture=True)
        for ref in (out or "").split():
            h["images"][ref] = image_id(ref) or ""
    blobs = set()
    for n in build.releases():
        m = manifest(build.release_dir(n))
        h["releases"][n] = m["id"]
        blobs.update(f[3] for f in m["files"])
    h["blobs"] = sorted(blobs)
    return h


def make_server(a):
    head = git(ROOT, "rev-parse", "HEAD")
    branch = git(ROOT, "rev-parse", "--abbrev-ref", "HEAD")
    name = "sync-from-server-%s" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = sync_dir(name)
    os.makedirs(dest)
    dirty = git(ROOT, "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all")
    try:
        run(["git", "-C", ROOT, "bundle", "create", os.path.join(dest, "kit.bundle"), branch], capture=True)
        h = have()
        write_json(os.path.join(dest, "HAVE.json"), h)
        sent_path = sync_dir("rounds-sent.json")
        sent = read_json(sent_path, []) or []
        rdir, cdir = data_dir("rounds"), data_dir("configs")
        rounds = sorted(n for n in os.listdir(rdir) if os.path.isdir(os.path.join(rdir, n))) if os.path.isdir(rdir) else []
        pick = [n for n in rounds if a.all_rounds or n not in sent]
        with tarfile.open(os.path.join(dest, "results.tar.gz"), "w:gz") as t:
            for n in pick:
                t.add(os.path.join(rdir, n), arcname="rounds/" + n)
            if os.path.isdir(cdir):
                t.add(cdir, arcname="configs")
            if os.path.isdir(data_dir("speed")):
                t.add(data_dir("speed"), arcname="speed")
            if dirty:
                edits = os.path.join(dest, "kit-edits.diff")
                with open(edits, "wb") as f:
                    subprocess.check_call(["git", "-C", ROOT, "diff", "--binary", "--ignore-submodules=all", "HEAD"], stdout=f)
                t.add(edits, arcname="kit-edits.diff")
                os.remove(edits)
        doc = subprocess.run([sys.executable, os.path.join(ROOT, "kit"), "doctor"], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True)
        with open(os.path.join(dest, "doctor.txt"), "w") as f:
            f.write(doc.stdout)
        write_json(os.path.join(dest, "SYNC.json"), {"format": 1, "from": "server", "name": name, "made": now(), "kit_branch": branch,
                                                    "kit_commit": head, "rounds": pick, "uncommitted": bool(dirty)})
        names = write_sums(dest)
        tar = one_tar(dest)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        for f in (dest + ".tar", dest + ".tar.json"):
            if os.path.exists(f):
                os.remove(f)
        raise
    write_json(sent_path, sorted(set(sent) | set(pick)))
    say("this file tells the laptop what is here: kit %s, Strata %s, %d image(s), %d release(s)"
        % (head[:12], h["pin"][:12] or "none", len(h["images"]), len(h["releases"])))
    say("and carries: %d round(s) of results%s, the speed tests, the run configs, ./kit doctor's report"
        % (len(pick), " (%s)" % ", ".join(pick) if pick else ""))
    if dirty:
        say("  note: the kit here has edits that are not committed. They travel as kit-edits.diff.")
    for n in names:
        say("  %10.2f MB  %s" % (os.path.getsize(os.path.join(dest, n)) / 1e6, n))
    shutil.rmtree(dest)
    say("one file to carry: %s  (%s)" % (tar, mb(os.path.getsize(tar))))
    say("On the laptop, in the kit:   ./kit sync apply /path/to/%s" % os.path.basename(tar))
    return 0


# ---------------------------------------------------------------- apply

def kit_step(folder, info, strict):
    """Bring this kit to the file's commit when that only adds commits.  True when the kit's files changed."""
    theirs = info["kit_commit"]
    head = git(ROOT, "rev-parse", "HEAD")
    if theirs == head:
        return False
    # --no-recurse-submodules: commits that move strata/ would make git fetch the submodule from GitHub (on-demand),
    # which an air-gapped server cannot reach.  Strata's commits come from strata.bundle (source_step).
    run(["git", "-C", ROOT, "fetch", "-q", "--no-recurse-submodules", os.path.join(folder, "kit.bundle"),
         "+%s:refs/kit/incoming" % info["kit_branch"]], capture=True)
    if run(["git", "-C", ROOT, "merge-base", "--is-ancestor", theirs, head], check=False) == 0:
        say("this kit has the file's commits already, and newer ones (%s)" % head[:12])
        return False
    if run(["git", "-C", ROOT, "merge-base", "--is-ancestor", head, theirs], check=False) != 0:
        text = "this kit and the file's kit each have commits the other lacks. Join them here: git merge refs/kit/incoming"
        if strict:
            raise Stop(text + "\n  Nothing was changed. Then apply the file again.")
        say("note: " + text)
        return False
    edited = [f for f in git(ROOT, "diff", "--name-only", "--ignore-submodules=all", "HEAD").splitlines() if f]
    if edited:
        # An edit made here that the file brings too (the same content) is no conflict: the commit replaces it.
        other = [f for f in edited if run(["git", "-C", ROOT, "diff", "--quiet", "refs/kit/incoming", "--", f], check=False) != 0]
        if other:
            raise Stop("these files of the kit were edited here and are not committed: %s\n  Nothing was changed. To keep a copy of the edits "
                       "and then take the file's version:\n    git diff > my-edits.diff && git checkout -- %s\n  Then apply the file again."
                       % (", ".join(other), " ".join(other)))
        run(["git", "-C", ROOT, "checkout", "-q", "HEAD", "--"] + edited, capture=True)
    run(["git", "-C", ROOT, "merge", "-q", "--ff-only", "refs/kit/incoming"], capture=True)
    say("the kit is now at %s (was %s)" % (theirs[:12], head[:12]))
    return True


def has_commit(repo, commit):
    return bool(commit) and os.path.exists(os.path.join(repo, ".git")) and \
        run(["git", "-C", repo, "cat-file", "-e", commit + "^{commit}"], check=False, capture=True) is not None


def source_step(folder, info):
    """Strata's source from the file's strata.bundle, never from the network; then strata/ at the kit's commit."""
    sub, pin = strata_dir(), info["strata_commit"]
    path = cfg()["strata"]["path"]
    bundle = os.path.join(folder, "strata.bundle")
    if os.path.exists(bundle):
        if not os.path.exists(os.path.join(sub, ".git")):
            shutil.rmtree(sub, ignore_errors=True)
            run(["git", "clone", "-q", "--no-checkout", bundle, sub], capture=True)
            git(sub, "remote", "set-url", "origin", git(ROOT, "config", "-f", ".gitmodules", "submodule.%s.url" % path))
            run(["git", "-C", ROOT, "submodule", "--quiet", "init", path], capture=True)
            run(["git", "-C", ROOT, "submodule", "--quiet", "absorbgitdirs", path], check=False, capture=True)
        if run(["git", "-C", sub, "fetch", "-q", "--no-recurse-submodules", bundle, "+refs/kit/pin:refs/kit/pin", "refs/tags/*:refs/tags/*"],
               check=False, capture=True) is None:
            run(["git", "-C", sub, "fetch", "-q", "--no-recurse-submodules", bundle, "+refs/kit/pin:refs/kit/pin"], capture=True)
    if not has_commit(sub, pin):
        say("note: the kit wants Strata %s. It is not here and not in this file: make a sync without --kit-only." % pin[:12])
        return
    cur = run(["git", "-C", sub, "rev-parse", "--verify", "-q", "HEAD"], check=False, capture=True)
    if cur == pin:
        return
    if run(["git", "-C", sub, "status", "--porcelain"], check=False, capture=True):
        raise Stop("strata/ has local changes: nothing more was done (git -C %s status)" % sub)
    run(["git", "-C", sub, "checkout", "-q", "--detach", pin], capture=True)
    say("strata/ is now at %s (%s)" % (run(["git", "-C", sub, "describe", "--tags", "--always"], check=False, capture=True) or "?", pin[:12]))


def take_blobs(folder, into):
    """Unpack the carried files into <into>/<sha256>, checking the content of each.  Returns their names."""
    f = os.path.join(folder, "blobs.tar.zst")
    got = set()
    if not os.path.exists(f):
        return got
    if not shutil.which("zstd"):
        raise Stop("zstd is not on this machine: the files of a release are packed with it")
    z = subprocess.Popen(["zstd", "-dc", "-q", "--long=27", f], stdout=subprocess.PIPE)
    with tarfile.open(fileobj=z.stdout, mode="r|") as t:
        for m in t:
            if not m.isreg() or len(m.name) != 64 or set(m.name) - HEX:
                raise Stop("blobs.tar.zst holds something the kit did not write")
            src, h = t.extractfile(m), hashlib.sha256()
            with open(os.path.join(into, m.name), "wb") as out:
                while True:
                    b = src.read(1 << 20)
                    if not b:
                        break
                    h.update(b)
                    out.write(b)
            if h.hexdigest() != m.name:
                raise Stop("a carried file is damaged: copy the sync file again")
            got.add(m.name)
    z.stdout.close()
    if z.wait() != 0:
        raise Stop("zstd could not unpack blobs.tar.zst")
    return got


def copy_checked(src, dst, sha):
    h = hashlib.sha256()
    with open(src, "rb") as f, open(dst, "wb") as out:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
            out.write(b)
    if h.hexdigest() != sha:
        raise Stop("%s changed since it was put here: its content is not what the release needs" % src)


def put_release(name, m, work, got, used, index):
    """Assemble one release from the carried files and from files that are here already, then put it in place."""
    rdir = build.release_dir(name)
    part = os.path.join(work, "release-" + name)
    os.makedirs(part)
    first = {}
    for d in m["dirs"]:
        os.makedirs(inside(part, d), exist_ok=True)
    for path, mode, size, sha in m["files"]:
        dst = inside(part, path)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        prev = first.get((sha, mode))
        if prev and size >= LINK_FROM:
            os.link(prev, dst)
            continue
        blob = os.path.join(work, "blobs", sha)
        if sha in got and sha not in used:      # the carried file itself becomes the release's file
            os.link(blob, dst)
            used.add(sha)
        elif sha in got:                        # a second release in one file: its own copy
            copy_checked(blob, dst, sha)
        else:
            copy_checked(index[sha], dst, sha)
        os.chmod(dst, mode)
        first[(sha, mode)] = dst
    for path, target in m["links"]:
        dst = inside(part, path)
        if target.startswith("/") or not os.path.normpath(os.path.join(os.path.dirname(dst), target)).startswith(part + os.sep):
            raise Stop("a link in the release points outside it: %s -> %s" % (path, target))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        os.symlink(target, dst)
    if manifest(part)["id"] != m["id"]:
        raise Stop("release %s did not come out as it was made. Nothing was put in place." % name)
    old = os.path.join(work, "old-" + name)
    if os.path.exists(rdir):
        os.rename(rdir, old)
    os.rename(part, rdir)
    shutil.rmtree(old, ignore_errors=True)


def apply_server(folder, info):
    sub, pin = strata_dir(), info["strata_commit"]
    mode = (info.get("strata") or {}).get("mode", "none")
    missing, busy = [], []
    # look first: a file that does not fit this machine changes nothing
    if not info.get("kit_only"):
        if mode == "delta" and not has_commit(sub, info["strata"]["base"]):
            missing.append("Strata's source: the file carries the commits after %s, and that commit is not here" % info["strata"]["base"][:12])
        if mode in ("none", "here") and not has_commit(sub, pin):
            missing.append("Strata's source at %s: not here and not in the file" % pin[:12])
        carried_refs = set(i["ref"] for i in info.get("images") or [])
        ref = info.get("run_image")
        if ref and ref not in carried_refs and not image_id(ref):
            missing.append("the run image %s: not loaded here and not in the file" % ref)
    carried = set(info.get("carried") or [])
    index, todo = None, []
    for name in sorted(info.get("releases") or {}):
        m = info["releases"][name]
        rdir = build.release_dir(name)
        if os.path.exists(os.path.join(rdir, "RELEASE.json")) and manifest(rdir)["id"] == m["id"]:
            say("release %s is here already, the same files" % name)
            continue
        need = set(f[3] for f in m["files"]) - carried
        if need and index is None:
            index = local_blobs()
        lack = dict((f[3], f[2]) for f in m["files"] if f[3] in need and f[3] not in index)
        if lack:
            missing.append("release %s: %d file(s), %s, are neither here nor in the file" % (name, len(lack), mb(sum(lack.values()))))
        if os.path.exists(rdir):
            users = users_of(name)
            if users:
                busy.append("release %s is here with other files, and %s runs from it" % (name, ", ".join(users)))
        todo.append((name, m))
    if busy and not missing:
        raise Stop("; ".join(busy) + ".\n  Nothing was changed but the kit's commits. Stop it (./kit serve stop <instance>), "
                   "apply the file again, and start it.")
    if missing:
        raise Stop("this file expects things that this machine does not have:\n  - " + "\n  - ".join(missing) +
                   "\n  Nothing was changed but the kit's commits. Make the answer here: ./kit sync make\n"
                   "  Carry it to the laptop, and there: ./kit sync apply <it> && ./kit sync make")
    first_time = not os.path.exists(os.path.join(ROOT, "site.env"))
    if first_time:
        shutil.copy(os.path.join(ROOT, "site.env.example"), os.path.join(ROOT, "site.env"))
        say("wrote site.env from the example: set KIT_MODELS and KIT_DATA in it")
    if not info.get("kit_only"):
        source_step(folder, info)
    elif not has_commit(sub, pin):
        say("note: the kit wants Strata %s, which is not here: make a sync without --kit-only" % pin[:12])
    for i in info.get("images") or []:
        if image_id(i["ref"]):
            say("image %s is loaded here already" % i["ref"])
        else:
            images.load(inside(folder, i["file"]))
    if todo:
        root = out_dir("releases")
        os.makedirs(root, exist_ok=True)
        work = os.path.join(root, ".sync-%d" % os.getpid())      # beside the releases: the same disk, so no second copy
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(os.path.join(work, "blobs"))
        try:
            got = take_blobs(folder, os.path.join(work, "blobs"))
            if got != carried:
                raise Stop("blobs.tar.zst does not hold the files the sync lists")
            used = set()
            for name, m in todo:
                put_release(name, m, work, got, used, index or {})
                say("release %s is in place: %d files, %d of them came with this file" % (
                    name, len(m["files"]), len(set(f[3] for f in m["files"]) & carried)))
        finally:
            shutil.rmtree(work, ignore_errors=True)
    put_data(folder, info)
    log = read_json(sync_dir("applied.json"), []) or []
    log.append({"name": info["name"], "made": info["made"], "applied": now(), "kit": info["kit_commit"]})
    os.makedirs(sync_dir(), exist_ok=True)
    write_json(sync_dir("applied.json"), log)
    say("applied %s" % info["name"])
    if first_time:
        say("")
        subprocess.call([sys.executable, os.path.join(ROOT, "kit"), "doctor"])
    else:
        say("  ./kit doctor checks this machine.  ./kit serve status shows what runs.")
    return 0


def apply_laptop(folder, info):
    h = read_json(os.path.join(folder, "HAVE.json"))
    if h is None:
        raise Stop("the file has no HAVE.json: not a sync from a server")
    told = dict(h)
    told.update({"name": info["name"], "made": info["made"]})
    save_peer({"told": told, "sent": []})
    into = out_dir("from-server", info["name"])
    res = os.path.join(folder, "results.tar.gz")
    n = 0
    if os.path.exists(res):
        with tarfile.open(res, "r:gz") as t:
            os.makedirs(into, exist_ok=True)
            n = extract_plain(t, t.getmembers(), into)
    if os.path.exists(os.path.join(folder, "doctor.txt")):
        os.makedirs(into, exist_ok=True)
        shutil.copy(os.path.join(folder, "doctor.txt"), into)
    say("noted what the server has (told in %s):" % info["name"])
    show_state(peer_state(load_peer()))
    say("results: %d file(s) in %s  (rounds: %s)" % (n, into, ", ".join(info.get("rounds") or []) or "none new"))
    if info.get("uncommitted"):
        edits = os.path.join(into, "kit-edits.diff")
        say("note: the kit on the server has edits that are not committed%s" % (": " + edits if os.path.exists(edits) else "; they did not travel"))
    say("Next:  ./kit sync status   shows what a sync to the server would carry now")
    return 0


def apply(path, kit_done):
    path = os.path.abspath(path)
    unpacked = None
    if os.path.isdir(path):
        folder = path
    elif os.path.exists(path):
        folder = unpacked = unpack_tar(path)
    else:
        raise Stop("%s is not there" % path)
    info = read_json(os.path.join(folder, "SYNC.json"))
    if not info or info.get("format") != 1:
        raise Stop("%s is not a sync this kit reads (a bundle is unpacked with its own unpack.sh)" % path)
    me = role()
    if info["from"] == me:
        raise Stop("this file was made on a %s, for the other machine. This machine is a %s too (KIT_ROLE in site.env says so, "
                   "or the cards do)." % (me, me))
    if not kit_done:
        check_sums(folder)
        if kit_step(folder, info, strict=(me == "server")):
            # the kit's own code is new now: go on with it
            os.execv(sys.executable, [sys.executable, os.path.join(ROOT, "kit"), "sync", "apply", folder, "--kit-done"] +
                     (["--unpacked"] if unpacked else []))
    try:
        return apply_server(folder, info) if me == "server" else apply_laptop(folder, info)
    finally:
        if unpacked:
            shutil.rmtree(unpacked, ignore_errors=True)


# ---------------------------------------------------------------- status

def show_state(st):
    say("  kit %s, Strata %s" % (st["kit"][:12] or "none", st["pin"][:12] or "none"))
    say("  images: %s" % (", ".join(sorted(st["images"])) or "none"))
    say("  releases: %s" % (", ".join(sorted(st["releases"])) or "none"))


def status(a):
    if role() == "server":
        log = read_json(sync_dir("applied.json"), []) or []
        say("syncs applied here: %s" % (", ".join(e["name"] for e in log[-5:]) or "none"))
        say("./kit sync make writes what this machine has, and its results, into one small file for the laptop")
        return 0
    peer = load_peer()
    told, sent = peer["told"], peer["sent"]
    say("what the server has, as far as this laptop knows:")
    if not told and not sent:
        say("  nothing: no file came back from the server, and none was sent")
    else:
        show_state(peer_state(peer))
        say("  %s" % ("told by the server in %s" % told["name"] if told.get("name") else "the server has not told yet"))
        if sent:
            say("  sent since, taken as applied: %s" % ", ".join(e["name"] for e in sent))
    say("a sync made now would carry:")
    describe(plan(a, peer_state(peer)))
    return 0


def forget(everything):
    peer = load_peer()
    peer["sent"] = []
    if everything:
        peer["told"] = {}
    save_peer(peer)
    say("forgot what was sent%s. The laptop now takes the server to have:" % (" and what the server told" if everything else ""))
    show_state(peer_state(peer))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(prog="kit sync")
    sub = ap.add_subparsers(dest="what")
    mk = sub.add_parser("make", help="one small file with what the other machine lacks")
    stt = sub.add_parser("status", help="what the laptop takes the server to have, and what a sync would carry")
    for p in (mk, stt):
        p.add_argument("--kit-only", action="store_true", help="only the kit's commits: recipes, variants, layouts, the kit's code")
        p.add_argument("--full", action="store_true", help="for a server that has nothing: forget the notes, carry everything it needs to run")
        p.add_argument("--build-image", action="store_true", help="also the build image (3 GB), for a server that compiles")
        p.add_argument("--release", action="append", metavar="NAME", help="this release instead of the current one (may be given again)")
        p.add_argument("--no-release", action="store_true", help="no release")
        p.add_argument("--data", action="append", metavar="FILE",
                       help="also this file of the data folder, a path under it (e.g. dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack; may be given again)")
        p.add_argument("--all-rounds", action="store_true", help="on the server: every round's results, not only the new ones")
    apl = sub.add_parser("apply", help="take a sync file made on the other machine")
    apl.add_argument("file", help="the .tar, or its unpacked folder")
    apl.add_argument("--kit-done", action="store_true", help=argparse.SUPPRESS)
    apl.add_argument("--unpacked", action="store_true", help=argparse.SUPPRESS)
    fg = sub.add_parser("forget", help="laptop: drop the notes of what was sent (a file that never arrived)")
    fg.add_argument("--all", action="store_true", help="also what the server told: take it to have nothing")
    a = ap.parse_args(argv)
    if a.what == "make":
        return make_server(a) if role() == "server" else make_laptop(a)
    if a.what == "apply":
        try:
            return apply(a.file, a.kit_done)
        finally:
            if a.unpacked and os.path.isdir(a.file) and os.path.abspath(a.file).startswith(sync_dir("in") + os.sep):
                shutil.rmtree(a.file, ignore_errors=True)
    if a.what == "forget":
        return forget(a.all)
    if a.what == "status":
        return status(a)
    ap.print_help()
    return 0
