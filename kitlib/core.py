"""Shared pieces of the kit: settings, paths, running commands.  Python 3.6 or newer, standard library only."""
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERBOSE = [False]


class Stop(Exception):
    """A plain sentence for the user; the command ends with exit code 1."""


def say(text=""):
    print(text)
    sys.stdout.flush()


def run(cmd, check=True, capture=False, cwd=None, env=None, stdin=None):
    """Run a command (a list).  capture: return its stdout as text.  check: a failure stops the kit."""
    if VERBOSE[0]:
        say("$ " + " ".join(shlex.quote(str(c)) for c in cmd))
    full = None
    if env:
        full = dict(os.environ)
        full.update(env)
    try:
        p = subprocess.run([str(c) for c in cmd], cwd=cwd, env=full, stdin=stdin,
                           stdout=subprocess.PIPE if capture else None,
                           stderr=subprocess.PIPE if capture else None, universal_newlines=True)
    except FileNotFoundError:
        if check:
            raise Stop("%s is not on this machine" % cmd[0])
        return None if capture else 127
    if check and p.returncode != 0:
        tail = (p.stderr or "").strip().splitlines()[-6:] if capture else []
        raise Stop("this command failed (exit %d): %s%s" % (p.returncode, " ".join(shlex.quote(str(c)) for c in cmd[:8]),
                                                           ("\n  " + "\n  ".join(tail)) if tail else ""))
    if capture:
        return p.stdout.strip() if p.returncode == 0 else None
    return p.returncode


def cfg():
    with open(os.path.join(ROOT, "kit.json")) as f:
        return json.load(f)


_SITE = {}


def site(key, default=None):
    """A site setting: the environment first, then site.env beside the kit (KEY=VALUE lines), then the default."""
    if not _SITE:
        _SITE["__read__"] = "1"
        p = os.path.join(ROOT, "site.env")
        if os.path.exists(p):
            for line in open(p):
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    _SITE[k.strip()] = v.strip().strip('"').strip("'")
    v = os.environ.get(key) or _SITE.get(key)
    return v if v else default


def out_dir(*parts):
    return os.path.join(os.path.abspath(site("KIT_OUT", os.path.join(ROOT, "out"))), *parts)


def data_dir(*parts):
    return os.path.join(os.path.abspath(site("KIT_DATA", out_dir("data"))), *parts)


def models_dir(*parts):
    return os.path.join(os.path.abspath(site("KIT_MODELS", out_dir("models"))), *parts)


def podman():
    return site("KIT_PODMAN", "podman")


def role():
    """laptop: has the network, builds images.  server: has the cards, loads images."""
    r = site("KIT_ROLE")
    if r in ("laptop", "server"):
        return r
    return "server" if os.path.exists("/dev/nvidiactl") else "laptop"


def sha256_file(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    d = h.hexdigest()
    return d[:limit] if limit else d


def git(repo, *args, **kw):
    return run(["git", "-C", repo] + list(args), capture=kw.pop("capture", True), **kw)


def strata_dir():
    return os.path.join(ROOT, cfg()["strata"]["path"])


def read_versions(tree):
    """(product version, engine version) of a Strata source tree."""
    product = engine = None
    p = os.path.join(tree, "terminal", "strata_cli", "__init__.py")
    if os.path.exists(p):
        m = re.search(r'^PRODUCT_VERSION\s*=\s*"([^"]+)"', open(p).read(), re.M)
        product = m.group(1) if m else None
    p = os.path.join(tree, "engine", "CMakeLists.txt")
    if os.path.exists(p):
        m = re.search(r"^\s*project\([^)]*VERSION\s+([0-9][0-9.]*)", open(p).read(), re.M)
        engine = m.group(1) if m else None
    if not product or not engine:
        raise Stop("%s is not a Strata source tree: no product or engine version found" % tree)
    return product, engine


def release_name(product=None):
    """<Strata version>-<label>.<build>, for example 0.2.30-a16.1."""
    c = cfg()
    if product is None:
        product = read_versions(strata_dir())[0]
    return "%s-%s.%d" % (product, c["label"], int(c["build"]))


def image_ref(kind):
    """The full name of the build or the run image this kit state wants."""
    c = cfg()["images"][kind]
    tag = c["version"]
    if kind == "run":            # the run image holds the server's Python packages: its tag follows the requirements
        tag += "-" + requirements_hash()[:8]
    return "%s:%s" % (c["name"], tag)


def requirements_files():
    t = os.path.join(strata_dir(), "terminal")
    return [os.path.join(t, n) for n in ("requirements.txt", "requirements-monitor.txt") if os.path.exists(os.path.join(t, n))]


def requirements_hash():
    h = hashlib.sha256()
    for p in requirements_files():
        h.update(open(p, "rb").read())
    return h.hexdigest()


def image_id(ref):
    return run([podman(), "image", "inspect", "--format", "{{.Id}}", ref], check=False, capture=True)


def need_image(kind):
    ref = image_ref(kind)
    if not image_id(ref):
        where = "build it: ./kit image build %s" % kind if role() == "laptop" else \
            "it is not loaded here: build and save it on the laptop (./kit image build %s, ./kit image save %s), " \
            "carry the archive over and run ./kit image load <file>" % (kind, kind)
        raise Stop("the %s image %s is missing; %s" % (kind, ref, where))
    return ref


def task_label():
    """The web page (./kit ui) names the task a command runs for.  A container the command starts and waits for
    carries that name, so that stopping the task stops this container and no other.  Nothing without the page."""
    t = os.environ.get("KIT_TASK", "")
    return ["--label", "strata-a16.task=" + t] if re.match(r"^[0-9-]{1,40}$", t) else []


def podman_run(image, script_args, mounts, env=None, network=False, extra=None, check=True):
    """One throwaway container: no network unless asked, the image's own entry point replaced by sh.
    mounts: (host path, container path, "ro" or "rw").  Paths come in by bind mounts only: on the server
    podman cp cannot write xattrs and paths of an image's own layers come back after a delete."""
    cmd = [podman(), "run", "--rm", "--security-opt", "label=disable", "--entrypoint", "sh"] + task_label()
    if not network:
        cmd += ["--network", "none"]
    for h, c, mode in mounts:
        cmd += ["-v", "%s:%s:%s" % (h, c, mode)]
    for k, v in sorted((env or {}).items()):
        cmd += ["-e", "%s=%s" % (k, v)]
    cmd += list(extra or [])
    cmd += [image] + list(script_args)
    return run(cmd, check=check)


def write_json(path, obj):
    tmp = path + ".part"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default
