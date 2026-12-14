"""Compile the engines of a release and put the release together.

    out/releases/<release>/
        engine-<geometry>/    strata, strata-vision, CUDA libraries, BUILD.json, SHA256SUMS
        terminal/             Strata's Python side (the server), from the same source
        RELEASE.json          upstream commit, patches, image, what was built and when
"""
import argparse
import datetime
import os
import shutil

from .core import ROOT, Stop, cfg, image_id, need_image, out_dir, podman_run, read_json, release_name, requirements_hash, \
    say, sha256_file, site, write_json
from . import source


def release_dir(rel=None):
    return out_dir("releases", rel or release_name())


def jobs(asked=None):
    if asked:
        return int(asked)
    if site("KIT_JOBS"):
        return int(site("KIT_JOBS"))
    n = os.cpu_count() or 2
    return max(1, min(n // 2, 32))


def current_source(rel):
    """The applied tree of this release, and proof that it matches the pin and the patches as they are now."""
    exp = source.export_dir(rel)
    info = read_json(os.path.join(exp, "A16-SOURCE.json"))
    if not info:
        raise Stop("there is no applied source for %s: run ./kit source apply" % rel)
    if info["upstream"]["commit"] != source.pin():
        raise Stop("the applied source is of another upstream commit than strata/ is at now: run ./kit source apply")
    want = [sha256_file(os.path.join(ROOT, "patches", f)) for f, k in source.series(()) if k == "a16"]
    have = [p["sha256"] for p in info["patches"] if p["kind"] == "a16"]
    if want != have:
        raise Stop("a patch changed since the source was applied: run ./kit source apply")
    return exp, info


def build(geometries, n_jobs, force=False):
    c = cfg()
    rel = release_name()
    src, info = current_source(rel)
    image = need_image("build")
    rdir = release_dir(rel)
    extra = [os.path.basename(p["file"]) for p in info["patches"] if p["kind"] == "optional"]
    done = read_json(os.path.join(rdir, "RELEASE.json"))
    if done and done.get("engines") and done.get("source", {}).get("tree") != info["tree"] and not force:
        raise Stop("release %s is built from another source tree (%s) than the one applied now (%s). A release is not "
                   "changed after it is built: raise \"build\" in kit.json for a new one, or pass --force to build this "
                   "one again from the new tree." % (rel, done["source"]["tree"][:12], info["tree"][:12]))
    if done and done.get("source", {}).get("tree") != info["tree"] and force:
        for g in c["geometries"]:          # an engine of the old tree must not stay under the new tree's name
            stale = os.path.join(rdir, "engine-" + g)
            if g not in geometries and os.path.exists(stale):
                shutil.rmtree(stale)
                say("removed engine-%s: it was built from the old source tree (build it again: ./kit build --geometry %s)" % (g, g))
    if extra:
        say("note: this source holds optional patch(es): %s" % ", ".join(extra))
    os.makedirs(rdir, exist_ok=True)
    built = []
    for g in geometries:
        if g not in c["geometries"]:
            raise Stop("geometry %s is not in kit.json (%s)" % (g, ", ".join(c["geometries"])))
        dest = os.path.join(rdir, "engine-" + g)
        if os.path.exists(dest) and not force:
            say("engine-%s is built already (%s); --force builds it again" % (g, dest))
            continue
        work = out_dir("build", rel, g)
        vision = out_dir("build", rel, "vision")
        os.makedirs(work, exist_ok=True)
        os.makedirs(vision, exist_ok=True)
        say("building engine-%s of %s with %d jobs; the log is %s" % (g, rel, n_jobs, os.path.join(work, "build.log")))
        log = os.path.join(work, "build.log")
        rc = podman_run(image, ["-c", "sh /kit/build_in_container.sh > /work/build.log 2>&1"],
                        [(src, "/src", "ro"), (os.path.join(ROOT, "scripts"), "/kit", "ro"), (work, "/work", "rw"),
                         (vision, "/vision", "rw")],
                        env={"GEOMETRY": g, "ARCHS": c["cuda_archs"], "JOBS": str(n_jobs)}, check=False)
        last = ""
        if os.path.exists(log):
            lines = open(log, errors="replace").read().splitlines()
            last = lines[-1] if lines else ""
        if rc != 0 or not last.startswith("BUILD-OK"):
            tail = "\n  ".join(open(log, errors="replace").read().splitlines()[-15:]) if os.path.exists(log) else "(no log)"
            raise Stop("the build of engine-%s failed. The end of %s:\n  %s" % (g, log, tail))
        if os.path.exists(dest):
            shutil.rmtree(dest)
        shutil.move(os.path.join(work, "engine"), dest)
        say("  " + last)
        built.append(g)
    saved = link_same(rdir)
    if saved:
        say("the engines share their identical libraries: %.0f MB stored once" % (saved / 1e6))
    # the Python side: the same source tree's terminal/, as it is
    term = os.path.join(rdir, "terminal")
    stamp = read_json(os.path.join(rdir, "RELEASE.json"), {})
    if not os.path.exists(term) or stamp.get("source", {}).get("tree") != info["tree"] or force:
        if os.path.exists(term):
            shutil.rmtree(term)
        shutil.copytree(os.path.join(src, "terminal"), term, symlinks=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "tests"))
        say("terminal/ copied from the source of %s" % rel)
    engines = {}
    for g in c["geometries"]:
        d = os.path.join(rdir, "engine-" + g)
        if os.path.exists(os.path.join(d, "strata")):
            b = read_json(os.path.join(d, "BUILD.json"), {})
            engines[g] = {"version": b.get("version"), "strata_sha256": sha256_file(os.path.join(d, "strata")),
                          "vision": b.get("vision"), "cuda": b.get("cuda")}
    old = read_json(os.path.join(rdir, "RELEASE.json"), {})
    write_json(os.path.join(rdir, "RELEASE.json"), {
        "release": rel, "source": info, "engines": engines,
        "build_image": {"name": image, "id": image_id(image)},
        "requirements_sha256": requirements_hash(),
        "built": old.get("built") if not built and old.get("built") else datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "kit_commit": kit_commit(),
    })
    say("release %s: %s" % (rel, rdir))
    for g, e in sorted(engines.items()):
        say("  engine-%s  %s  strata %s" % (g, e["version"], e["strata_sha256"][:12]))
    return rdir


def link_same(rdir):
    """The engine folders of a release each carry the same CUDA libraries (620 MB).  Keep one copy and hard-link
    the others: every folder stays complete, the release and its bundle hold the bytes once.  Returns bytes saved."""
    seen, saved = {}, 0
    for d in sorted(n for n in os.listdir(rdir) if n.startswith("engine-")):
        for name in sorted(os.listdir(os.path.join(rdir, d))):
            p = os.path.join(rdir, d, name)
            if not name.startswith("lib") or os.path.islink(p) or not os.path.isfile(p):
                continue
            key = (name, os.path.getsize(p))
            first = seen.get(key)
            if first is None:
                seen[key] = p
            elif not os.path.samefile(first, p) and sha256_file(first) == sha256_file(p):
                tmp = p + ".link"
                try:
                    os.link(first, tmp)
                    os.replace(tmp, p)
                    saved += key[1]
                except OSError:          # a file system without hard links: each folder keeps its own copy
                    if os.path.exists(tmp):
                        os.remove(tmp)
    return saved


def kit_commit():
    from .core import run
    c = run(["git", "-C", ROOT, "rev-parse", "--short=12", "HEAD"], check=False, capture=True) or "not committed"
    dirty = run(["git", "-C", ROOT, "status", "--porcelain", "--untracked-files=no"], check=False, capture=True)
    return c + (" + local changes" if dirty else "")


def releases():
    d = out_dir("releases")
    return sorted(n for n in os.listdir(d) if os.path.exists(os.path.join(d, n, "RELEASE.json"))) if os.path.isdir(d) else []


def need_release(rel=None, geometry=None):
    rel = rel or release_name()
    rdir = release_dir(rel)
    if not os.path.exists(os.path.join(rdir, "RELEASE.json")):
        raise Stop("release %s is not built here (./kit build). Built: %s" % (rel, ", ".join(releases()) or "none"))
    if geometry and not os.path.exists(os.path.join(rdir, "engine-" + geometry, "strata")):
        raise Stop("release %s has no engine for %s: ./kit build --geometry %s" % (rel, geometry, geometry))
    return rdir


def main(argv):
    ap = argparse.ArgumentParser(prog="kit build")
    ap.add_argument("--geometry", action="append", help="model shape to build (default: every one in kit.json)")
    ap.add_argument("--jobs", type=int)
    ap.add_argument("--force", action="store_true", help="build again what is built already")
    a = ap.parse_args(argv)
    build(a.geometry or cfg()["geometries"], jobs(a.jobs), a.force)
    return 0


def release_main(argv):
    what = argv[0] if argv else "list"
    if what == "show":
        rel = argv[1] if len(argv) > 1 else release_name()
        import json
        say(json.dumps(read_json(os.path.join(need_release(rel), "RELEASE.json")), indent=1, sort_keys=True))
        return 0
    for r in releases():
        info = read_json(os.path.join(release_dir(r), "RELEASE.json"), {})
        say("%-16s built %s  engines: %s  patches: %d" % (r, info.get("built", "?"), ", ".join(sorted(info.get("engines", {}))) or "none",
                                                         len(info.get("source", {}).get("patches", []))))
    if not releases():
        say("no release is built here yet (./kit build)")
    return 0
