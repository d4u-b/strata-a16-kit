"""The source of a release: upstream Strata at the pinned commit plus the patch series.

    strata/                      the submodule, always at the pinned upstream commit, never edited
    patches/series               the patches, in order
    out/src/.work/<release>/     a git worktree of the submodule on branch kit/<release>: the patches as commits
    out/src/<release>/           that branch as plain files, with A16-SOURCE.json: what a build reads
"""
import os
import shutil

from .core import ROOT, Stop, cfg, git, out_dir, read_versions, release_name, run, say, sha256_file, strata_dir, write_json

WHO = {"GIT_AUTHOR_NAME": "strata-a16-kit", "GIT_AUTHOR_EMAIL": "kit@localhost",
       "GIT_COMMITTER_NAME": "strata-a16-kit", "GIT_COMMITTER_EMAIL": "kit@localhost"}
COMMITTER = {"GIT_COMMITTER_NAME": "strata-a16-kit", "GIT_COMMITTER_EMAIL": "kit@localhost"}


def series(with_optional=()):
    """[(path under patches/, kind)]: every a16 patch, and the optional ones that were asked for by name."""
    out, known = [], []
    path = os.path.join(ROOT, "patches", "series")
    for raw in open(path):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        kind = parts[1] if len(parts) > 1 else "a16"
        if kind not in ("a16", "optional"):
            raise Stop("patches/series: unknown kind %r in line: %s" % (kind, raw.strip()))
        if not os.path.exists(os.path.join(ROOT, "patches", parts[0])):
            raise Stop("patches/series names %s, which is not in patches/" % parts[0])
        name = os.path.splitext(os.path.basename(parts[0]))[0]
        if kind == "optional":
            known.append(name)
            if name not in with_optional:
                continue
        out.append((parts[0], kind))
    for w in with_optional:
        if w not in known:
            raise Stop("no optional patch named %s; patches/series has: %s" % (w, ", ".join(known) or "none"))
    return out


def pin():
    """The upstream commit the submodule is at."""
    sub = strata_dir()
    if not os.path.exists(os.path.join(sub, "engine", "CMakeLists.txt")):
        raise Stop("the Strata submodule is empty: run  git submodule update --init")
    commit = git(sub, "rev-parse", "HEAD")
    dirty = git(sub, "status", "--porcelain")
    if dirty:
        raise Stop("strata/ has local changes. The submodule stays pure upstream: changes belong on the work branch "
                   "(out/src/.work/...) and then in patches/. See them with: git -C strata status")
    return commit


def work_dir(rel):
    return out_dir("src", ".work", rel)


def export_dir(rel):
    return out_dir("src", rel)


def is_mbox(path):
    with open(path, "rb") as f:
        return f.read(5) == b"From "


def apply(with_optional=(), quiet=False):
    """Make the work branch and the plain source tree of this release.  Stops at the first patch that fails."""
    sub = strata_dir()
    commit = pin()
    rel = release_name()
    wt, branch = work_dir(rel), "kit/" + rel
    todo = series(with_optional)
    if os.path.exists(wt):
        run(["git", "-C", sub, "worktree", "remove", "--force", wt], check=False, capture=True)
        shutil.rmtree(wt, ignore_errors=True)
    git(sub, "worktree", "prune")
    os.makedirs(os.path.dirname(wt), exist_ok=True)
    git(sub, "worktree", "add", "-q", "-B", branch, wt, commit)
    when = git(sub, "show", "-s", "--format=%cI", commit)
    done = []
    for rel_path, kind in todo:
        p = os.path.join(ROOT, "patches", rel_path)
        if is_mbox(p):
            ok = run(["git", "-C", wt, "am", "-3", "-q", "--committer-date-is-author-date", p],
                     check=False, capture=True, env=COMMITTER) is not None
        else:
            ok = run(["git", "-C", wt, "apply", "--index", "-3", p], check=False, capture=True) is not None
            if ok:
                env = dict(WHO, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
                git(wt, "commit", "-q", "-m", "%s: %s" % (kind, os.path.basename(rel_path)), env=env)
        if not ok:
            raise Stop(
                "patch %s does not apply to Strata %s (%s).\n"
                "Nothing was built. The work tree is left as it stopped, for fixing:\n"
                "  cd %s\n  git status            what conflicts\n"
                "  ... fix the files, git add them, then: git am --continue\n"
                "  ... apply the patches after it by hand (git am -3 <file>), then: ./kit source refresh\n"
                "Applied before it: %s" % (rel_path, git(sub, "describe", "--tags", "--always", commit), commit[:12], wt,
                                           ", ".join(done) or "none"))
        done.append(rel_path)
    tree = git(wt, "rev-parse", "HEAD^{tree}")
    exp = export_dir(rel)
    tmp = exp + ".new"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    import subprocess
    ar = subprocess.Popen(["git", "-C", wt, "archive", "--format=tar", "HEAD"], stdout=subprocess.PIPE)
    rc = subprocess.call(["tar", "-x", "-C", tmp], stdin=ar.stdout)
    ar.stdout.close()
    if ar.wait() != 0 or rc != 0:
        raise Stop("could not write the source tree to %s" % tmp)
    changed = sync_tree(tmp, exp)
    shutil.rmtree(tmp, ignore_errors=True)
    product, engine = read_versions(exp)
    info = {
        "release": rel, "product_version": product, "engine_version": engine,
        "upstream": {"url": cfg()["strata"].get("url", ""), "commit": commit,
                     "describe": git(sub, "describe", "--tags", "--always", commit)},
        "patches": [{"file": f, "kind": k, "sha256": sha256_file(os.path.join(ROOT, "patches", f))} for f, k in todo],
        "tree": tree, "applied_commit": git(wt, "rev-parse", "HEAD"),
    }
    write_json(os.path.join(exp, "A16-SOURCE.json"), info)
    if not quiet:
        say("source of %s: Strata %s (%s), engine %s, %d patch(es): %s" % (
            rel, info["upstream"]["describe"], commit[:12], engine, len(todo), ", ".join(os.path.basename(f) for f, _ in todo) or "none"))
        say("  tree %s, %d file(s) written\n  files: %s\n  work branch: %s" % (tree[:12], changed, exp, wt))
    return info


def sync_tree(new, dst):
    """Make dst hold exactly the files of new, and touch only those that differ: a build after a small change
    then compiles only what changed.  Returns how many files were written."""
    import filecmp
    keep, written = set(), 0
    os.makedirs(dst, exist_ok=True)
    for root, dirs, files in os.walk(new):
        rel = os.path.relpath(root, new)
        os.makedirs(os.path.join(dst, rel), exist_ok=True)
        links = [d for d in dirs if os.path.islink(os.path.join(root, d))]
        for name in files + links:
            a, b = os.path.join(root, name), os.path.join(dst, rel, name)
            keep.add(os.path.normpath(os.path.join(rel, name)))
            same = (not os.path.islink(a) and not os.path.islink(b) and os.path.isfile(b)
                    and os.stat(a).st_mode == os.stat(b).st_mode and filecmp.cmp(a, b, shallow=False))
            if same:
                continue
            if os.path.isdir(b) and not os.path.islink(b):
                shutil.rmtree(b)
            elif os.path.lexists(b):
                os.remove(b)
            os.rename(a, b)
            if not os.path.islink(b) and os.path.isfile(b):
                os.utime(b, None)   # the export carries the commit's time, older than the last build's objects: make should see it
            written += 1
    for root, dirs, files in os.walk(dst, topdown=False):
        rel = os.path.relpath(root, dst)
        for name in files + [d for d in dirs if os.path.islink(os.path.join(root, d))]:
            if os.path.normpath(os.path.join(rel, name)) not in keep and not (rel == "." and name == "A16-SOURCE.json"):
                os.remove(os.path.join(root, name))
        if root != dst and not os.listdir(root):
            os.rmdir(root)
    return written


def state():
    """What ./kit source status prints, as data (the web page reads it too)."""
    sub = strata_dir()
    commit = pin()
    rel = release_name()
    st = {"release": rel, "pin": commit, "describe": git(sub, "describe", "--tags", "--always", commit), "recorded": "",
          "patches": [f for f, _k in series(())], "optional": [], "applied": None}
    recorded = run(["git", "-C", ROOT, "ls-tree", "HEAD", cfg()["strata"]["path"]], check=False, capture=True)
    if recorded and recorded.split()[2] != commit:
        st["recorded"] = recorded.split()[2]
    st["optional"] = [l.split()[0] for l in open(os.path.join(ROOT, "patches", "series"))
                      if l.split("#", 1)[0].strip().endswith(" optional")]
    exp = os.path.join(export_dir(rel), "A16-SOURCE.json")
    if os.path.exists(exp):
        import json
        info = json.load(open(exp))
        same = info["upstream"]["commit"] == commit and \
            [p["sha256"] for p in info["patches"] if p["kind"] == "a16"] == \
            [sha256_file(os.path.join(ROOT, "patches", f)) for f, _ in series(())]
        st["applied"] = {"tree": info["tree"], "current": same,
                         "extra": [os.path.basename(p["file"]) for p in info["patches"] if p["kind"] == "optional"]}
    return st


def status():
    st = state()
    say("release name:   %s" % st["release"])
    say("upstream pin:   %s (%s)" % (st["describe"], st["pin"][:12]))
    if st["recorded"]:
        say("                the kit's last commit records %s: commit the kit to keep this pin" % st["recorded"][:12])
    for f in st["patches"]:
        say("patch:          %s" % f)
    for f in st["optional"]:
        say("optional patch: %s   (./kit source apply --with %s)" % (f, os.path.splitext(os.path.basename(f))[0]))
    ap = st["applied"]
    if ap:
        say("applied tree:   %s  %s" % (ap["tree"][:12], "(current)" if ap["current"] else "(OLD: the pin or a patch changed since; run ./kit source apply)"))
        if ap["extra"]:
            say("                it holds optional patch(es): %s. A build from it is not the plain release: "
                "raise \"build\" in kit.json for it, or run ./kit source apply to take them out." % ", ".join(ap["extra"]))
    else:
        say("applied tree:   none yet (./kit source apply)")


def refresh():
    """Write the a16 patches again from the work branch, after a conflict was fixed there."""
    sub = strata_dir()
    commit = pin()
    rel = release_name()
    wt = work_dir(rel)
    if not os.path.isdir(wt):
        raise Stop("there is no work tree for %s: run ./kit source apply first" % rel)
    if os.path.isdir(os.path.join(git(wt, "rev-parse", "--git-dir"), "rebase-apply")):
        raise Stop("a patch is still half applied in %s: finish it (git am --continue) first" % wt)
    if git(wt, "status", "--porcelain"):
        raise Stop("%s has changes that are not committed: commit them (git commit --amend, or a new commit) first" % wt)
    subjects = git(wt, "log", "--reverse", "--format=%H %s", "%s..HEAD" % commit).splitlines()
    commits = [l.split(" ", 1) for l in subjects if not l.split(" ", 1)[1].startswith("optional: ")]
    files = [f for f, k in series(()) if k == "a16"]
    if len(commits) != len(files):
        raise Stop("the work branch has %d commit(s) that are not optional, patches/series lists %d a16 patch(es).\n"
                   "Make them match: edit patches/series (one line per commit, in order), then run this again.\n%s"
                   % (len(commits), len(files), "\n".join("  " + s for _, s in commits)))
    changed = 0
    for (h, subject), f in zip(commits, files):
        text = run(["git", "-C", wt, "format-patch", "--stdout", "--no-signature", "--zero-commit", "-N", "-1", h], capture=True)
        p = os.path.join(ROOT, "patches", f)
        old = open(p).read() if os.path.exists(p) else ""
        if old.strip() != text.strip():
            with open(p, "w") as fh:
                fh.write(text + "\n")
            changed += 1
            say("rewrote patches/%s   (%s)" % (f, subject[:70]))
    say("%d patch file(s) changed. Check them with git diff, then: ./kit source apply   (it must pass clean)" % changed)


def update(ref):
    """Move the submodule to another upstream release and try the patches on it."""
    sub = strata_dir()
    pin()
    old = git(sub, "describe", "--tags", "--always", "HEAD")
    if run(["git", "-C", sub, "rev-parse", "-q", "--verify", ref + "^{commit}"], check=False, capture=True) is None:
        say("fetching %s from upstream" % ref)
        run(["git", "-C", sub, "fetch", "-q", "--tags", "origin"], check=False)
    target = run(["git", "-C", sub, "rev-parse", "-q", "--verify", ref + "^{commit}"], check=False, capture=True)
    if not target:
        raise Stop("upstream has no %s (and this machine could not fetch it). On the server, bring it with a bundle." % ref)
    before = git(sub, "rev-parse", "HEAD")
    git(sub, "checkout", "-q", "--detach", target)
    say("strata/: %s -> %s" % (old, git(sub, "describe", "--tags", "--always", "HEAD")))
    changed_watch(before, target)
    try:
        apply()
    finally:
        say("The pin is moved in your working copy only. Keep it with: git add strata kit.json && git commit")
        say("Go back with: git submodule update strata")


BUILD_WATCH = ["terminal/requirements.txt", "terminal/requirements-build.txt", "terminal/requirements-monitor.txt",
               "tools/docker/Dockerfile.src", "tools/packaging/engine_targets.sh", "tools/packaging/collect_libs.py",
               "engine/CMakeLists.txt", "terminal/tools/vision/CMakeLists.txt"]


def changed_watch(old, new):
    """Say which files of the build and of the model sequence changed between two upstream commits."""
    import glob
    import json
    watch = {}
    for f in BUILD_WATCH:
        watch.setdefault(f, []).append("the build")
    for path in sorted(glob.glob(os.path.join(ROOT, "models", "*.json"))):
        try:
            r = json.load(open(path))
        except ValueError:
            continue
        for f in (r.get("upstream") or {}).get("watch", []):
            watch.setdefault(f, []).append(r.get("name", os.path.basename(path)))
    out = run(["git", "-C", strata_dir(), "diff", "--name-only", old, new, "--"] + sorted(watch), check=False, capture=True)
    names = [n for n in (out or "").splitlines() if n.strip()]
    if not names:
        say("none of the watched build and model files changed between the two")
        return
    say("these watched files changed (docs/UPDATING.md says what each means):")
    for n in names:
        say("  %-52s used by: %s" % (n, ", ".join(sorted(set(watch.get(n, []))))))
    say("  see them: git -C strata diff %s %s -- <file>" % (old[:12], new[:12]))
