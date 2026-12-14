"""Run a release on the cards: one container per instance.

An instance is a run config in <data>/configs/<instance>.json (./kit model config writes it) with the kit's own
settings beside it in <instance>.kit.json: the release, the host's cards and the restart rule.
The container gets the release read-only at /release, the models read-only at /models and the data folder at /data.
The cards come in as device files and the driver's two libraries as bind mounts: this host has no NVIDIA hook.
Inside the container the cards count from 0 again, in the order of host_gpus.
"""
import argparse
import glob
import json
import os
import re
import shutil
import time

from .core import Stop, data_dir, models_dir, need_image, podman, read_json, release_name, run, say, site, task_label
from . import build
from .models import config_path, instances

LABEL = "strata-a16.instance"
LIB_DIRS = ("/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib")
IN_IMAGE_LIB = ("/usr/lib64", "/usr/lib/x86_64-linux-gnu")


def cname(instance):
    return "strata-a16-" + instance


def driver_file(name):
    d = site("KIT_DRIVER_LIB_DIR")
    for folder in ([d] if d else []) + list(LIB_DIRS):
        p = os.path.join(folder, name)
        if os.path.exists(p):
            return p
    return None


def card_args(host_gpus, need=True):
    """podman arguments that bring the cards and the driver into a container.  [] on a machine without cards."""
    if not os.path.exists("/dev/nvidiactl"):
        if need and not site("KIT_NO_GPU"):
            raise Stop("this machine has no NVIDIA device files (/dev/nvidiactl). To try a config without cards, "
                       "start with --mock.")
        return []
    args = []
    for dev in ("/dev/nvidiactl", "/dev/nvidia-uvm", "/dev/nvidia-uvm-tools"):
        if os.path.exists(dev):
            args += ["--device", dev]
    for g in host_gpus:
        dev = "/dev/nvidia%d" % int(g)
        if not os.path.exists(dev):
            raise Stop("%s is not there. Cards here: %s" % (dev, ", ".join(sorted(glob.glob("/dev/nvidia[0-9]*"))) or "none"))
        args += ["--device", dev]
    for lib in ("libcuda.so.1", "libnvidia-ml.so.1"):
        p = driver_file(lib)
        if not p:
            raise Stop("the driver's %s was not found in %s. Set KIT_DRIVER_LIB_DIR in site.env." % (lib, ", ".join(LIB_DIRS)))
        for d in IN_IMAGE_LIB:
            args += ["-v", "%s:%s/%s:ro" % (p, d, lib)]
    smi = site("KIT_NVIDIA_SMI", "/usr/bin/nvidia-smi")
    if os.path.exists(smi):
        args += ["-v", "%s:/usr/bin/nvidia-smi:ro" % smi]
    return args


def cards_in_use(host_gpus):
    """[(index, MiB used, MiB total)] of the chosen cards, from nvidia-smi.  [] when it cannot be asked."""
    out = run(["nvidia-smi", "--query-gpu=index,memory.used,memory.total", "--format=csv,noheader,nounits"], check=False, capture=True)
    rows = []
    for line in (out or "").splitlines():
        try:
            i, used, total = [int(x.strip()) for x in line.split(",")]
        except ValueError:
            continue
        if i in host_gpus:
            rows.append((i, used, total))
    return rows


def instance(name):
    cfg_path = config_path(name)
    cfg = read_json(cfg_path)
    if not cfg:
        raise Stop("there is no config %s. Make one with ./kit model config <recipe> [--instance %s]. Configs: %s"
                   % (cfg_path, name, ", ".join(instances()) or "none"))
    kit = read_json(cfg_path[:-5] + ".kit.json", {})
    return cfg, kit


def container(name):
    out = run([podman(), "inspect", "--format", "{{.State.Status}}|{{index .Config.Labels \"%s\"}}|{{index .Config.Labels \"strata-a16.release\"}}"
               % LABEL, cname(name)], check=False, capture=True)
    if not out:
        return None
    status, label, rel = (out.split("|") + ["", ""])[:3]
    return {"status": status, "ours": label == name, "release": rel}


def health(port, timeout=3):
    """(answers, loaded, text): does a server answer on the port, and has it loaded its model?"""
    import urllib.request
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port, timeout=timeout) as r:
            text = r.read(4000).decode("utf-8", "replace")
            try:
                loaded = bool(json.loads(text).get("loaded"))
            except ValueError:
                loaded = False
            return True, loaded, text
    except Exception as e:  # noqa: BLE001  (any failure means: nothing answers yet)
        return False, False, str(e)


def start(name, rel=None, mock=False, replace=False, wait=True, force=False, restart=None):
    cfg, kit = instance(name)
    rel = rel or kit.get("release") or release_name()
    geometry = kit.get("geometry")
    rdir = build.need_release(rel, None if mock else geometry)
    if not mock:
        exe = str(cfg.get("exe", ""))
        if not exe.startswith("/release/") or not os.path.exists(os.path.join(rdir, exe[len("/release/"):])):
            raise Stop("the config's exe is %s, which release %s does not have" % (exe, rel))
    image = need_image("run")
    have = container(name)
    if have:
        if not have["ours"]:
            raise Stop("a container named %s exists and was not made by the kit. The kit does not touch it." % cname(name))
        if have["status"] == "running" and not replace:
            raise Stop("%s is running (release %s). Stop it first, or start with --replace." % (name, have["release"]))
        run([podman(), "rm", "-f", cname(name)], capture=True)
    port = int(cfg.get("port") or 8087)
    if health(port, 1)[0]:
        raise Stop("something already answers on port %d. Give this instance another port in its config." % port)
    host_gpus = [int(g) for g in kit.get("host_gpus", [0, 1, 2, 3])]
    cards = [] if mock else card_args(host_gpus)
    if cards and len(cfg.get("gpu") or []) != len(host_gpus):
        raise Stop("the config's gpu list has %d card(s), host_gpus in %s.kit.json has %d. Inside the container the "
                   "cards count from 0: for cards %s the config wants \"gpu\": %s"
                   % (len(cfg.get("gpu") or []), name, len(host_gpus), host_gpus, list(range(len(host_gpus)))))
    if cards and not force:
        busy = [(i, u) for i, u, t in cards_in_use(host_gpus) if u > 1024]
        if busy:
            raise Stop("these cards hold memory already: %s. Another server is on them. Stop that one yourself first "
                       "(the kit stops only what it started), or pass --force to start beside it."
                       % ", ".join("card %d: %d MiB" % b for b in busy))
    for d in ("logs", "profiles", "configs"):
        os.makedirs(data_dir(d), exist_ok=True)
    os.makedirs(models_dir(), exist_ok=True)
    restart = restart or kit.get("restart") or site("KIT_RESTART", "no")
    log = "/data/logs/%s.server.log" % name
    inner = "cd /release/terminal && exec python serve/server.py --engine %s --config /data/configs/%s.json --port %d >> %s 2>&1" % (
        "mock" if mock else "strata", name, port, log)
    cmd = [podman(), "run", "-d", "--name", cname(name), "--network", "host", "--security-opt", "label=disable",
           "--restart", restart, "--label", "%s=%s" % (LABEL, name), "--label", "strata-a16.release=%s" % rel,
           "-v", "%s:/release:ro" % rdir, "-v", "%s:/models:ro" % models_dir(), "-v", "%s:/data" % data_dir(),
           "-e", "PYTHONDONTWRITEBYTECODE=1"] + cards + [image, "sh", "-c", inner]
    run(cmd, capture=True)
    say("started %s: release %s, port %d, %s, restart %s" % (
        cname(name), rel, port, "no cards (mock engine)" if mock else "host cards %s" % host_gpus, restart))
    say("  server log: %s\n  engine log: %s" % (data_dir("logs", name + ".server.log"), str(cfg.get("log", "")).replace("/data", data_dir(), 1)))
    if not wait:
        return 0
    limit = time.time() + (60 if mock else int(cfg.get("engine_ready_s") or 2400))
    last = 0
    while time.time() < limit:
        up, loaded, text = health(port)
        if up and loaded:
            say("ready: http://127.0.0.1:%d   %s" % (port, " ".join(text.split())[:200]))
            return 0
        c = container(name)
        if not c or c["status"] not in ("running", "created", "configured"):
            say("the container stopped before the server was ready. The end of its log:")
            logs(name, 25)
            return 1
        if time.time() - last > 60:
            last = time.time()
            say("  loading ... (%d s left before giving up; this does not stop the server)" % int(limit - time.time()))
        time.sleep(3)
    say("not ready in time. The server was left running; look at: ./kit serve logs %s" % name)
    return 1


# Runs in the run image, from the release's terminal/ folder: the release's own server code says how it reads the
# config - which engines it would start, on which cards, with which arguments.  Nothing is started.
PLAN = r'''
import json, sys
from serve import replicas as rp
import serve.server as S
cfg = json.load(open(sys.argv[1]))
try:
    groups = rp.gpu_groups(cfg)
    items = [(i, g, rp.replica_cfg(cfg, i, g)) for i, g in enumerate(groups)] if groups else [(0, S.gpu_list(cfg), cfg)]
    out = []
    for i, g, rc in items:
        out.append({"i": i, "gpus": g, "args": S.engine_args(rc, rc.get("exe"), announce=False),
                    "env": rc.get("env") or {}, "log": rc.get("log")})
    print("KIT-PLAN " + json.dumps({"engines": out, "router": bool(groups)}))
except Exception as e:
    print("KIT-PLAN " + json.dumps({"error": "%s: %s" % (type(e).__name__, e)}))
'''


def plan(name, rel=None):
    """What the release's server would start for this config: engines, cards, arguments.  Starts nothing."""
    import subprocess
    cfg, kit = instance(name)
    rel = rel or kit.get("release") or release_name()
    rdir = build.need_release(rel, kit.get("geometry"))
    image = need_image("run")
    p = subprocess.run([podman(), "run", "--rm"] + task_label() + ["--network", "none", "--security-opt", "label=disable", "--entrypoint", "sh",
                        "-v", "%s:/release:ro" % rdir, "-v", "%s:/data:ro" % data_dir(), "-e", "PYTHONDONTWRITEBYTECODE=1",
                        "-w", "/release/terminal", image, "-c", 'exec python -c "$0" "$1"', PLAN,
                        "/data/configs/%s.json" % name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
    line = [l for l in p.stdout.splitlines() if l.startswith("KIT-PLAN ")]
    if not line:
        raise Stop("the release's server code could not read the config:\n  " + "\n  ".join((p.stderr or p.stdout).strip().splitlines()[-6:]))
    res = json.loads(line[-1][len("KIT-PLAN "):])
    if res.get("error"):
        raise Stop("release %s does not take this config: %s" % (rel, res["error"]))
    host = [int(g) for g in kit.get("host_gpus", [])]
    say("%s on release %s, port %s: %s" % (name, rel, cfg.get("port"),
        "router, %d engines behind one port" % len(res["engines"]) if res["router"] else "one engine"))
    for e in res["engines"]:
        a = e["args"]
        val = lambda f: a[a.index(f) + 1] if f in a and a.index(f) + 1 < len(a) else "-"   # noqa: E731
        cards = e["gpus"] if isinstance(e["gpus"], list) else [e["gpus"]]
        say("  engine %d: card(s) %s in the container = host card(s) %s" % (
            e["i"], ",".join(str(c) for c in cards), ",".join(str(host[c]) if c < len(host) else "?" for c in cards)))
        say("    requests at once %s, context %s, experts cache %s, layers %s" % (
            val("--batch"), val("--max-context"), val("--expert-cache"), val("--layer-split") if "--layer-split" in a else "one card"))
        say("    switches: %s" % (" ".join("%s=%s" % (k.replace("STRATA_", ""), v) for k, v in sorted(e["env"].items())
                                           if k.startswith("STRATA_")) or "none"))
        say("    measured profile: %s    log: %s" % (val("--expert-profile-save"), e["log"]))
    return 0


def stop(name):
    have = container(name)
    if not have:
        say("%s is not there" % cname(name))
        return 0
    if not have["ours"]:
        raise Stop("%s was not made by the kit. The kit does not touch it." % cname(name))
    run([podman(), "stop", "-t", "30", cname(name)], check=False, capture=True)
    run([podman(), "rm", "-f", cname(name)], check=False, capture=True)
    say("stopped and removed %s (its config, logs and prepared files stay)" % cname(name))
    return 0


def status():
    out = run([podman(), "ps", "-a", "--filter", "label=" + LABEL, "--format",
               "{{.Names}}|{{.Status}}|{{index .Labels \"strata-a16.release\"}}|{{index .Labels \"%s\"}}" % LABEL], check=False, capture=True)
    rows = [l.split("|") for l in (out or "").splitlines() if l.strip()]
    if not rows:
        say("the kit runs no instance here")
    for n, st, rel, inst in rows:
        port = int((read_json(config_path(inst), {}) or {}).get("port") or 0)
        up, loaded, _ = health(port, 2) if port and st.lower().startswith("up") else (False, False, "")
        say("%-34s %-22s release %-16s port %-6s %s" % (n, st, rel, port or "?",
                                                         "model loaded" if loaded else "answers, still loading" if up else "does not answer"))
    for i, used, total in cards_in_use(list(range(64))):
        say("  card %d: %d of %d MiB used" % (i, used, total))
    return 0


def own_files(name):
    """What belongs to this instance and to nothing else, by the names the kit and Strata's server give: the config and
    what lies beside it, the logs, the measured profiles.  The config comes last, so that a delete that was cut
    short can be run again.  A log or profile that another instance's config names is not in the list."""
    others = ""
    for other in instances():
        if other != name:
            with open(config_path(other), errors="replace") as f:
                others += f.read()
    n, found = re.escape(name), []
    for folder, pattern in (("logs", n + r"\.(server|engine|engine\.r\d+)\.log"), ("profiles", n + r"(-r\d+)?-measured\.bin")):
        for f in sorted(os.listdir(data_dir(folder)) if os.path.isdir(data_dir(folder)) else []):
            if re.match(pattern + r"\Z", f) and "/%s/%s\"" % (folder, f) not in others:
                found.append(data_dir(folder, f))
    for end in (".tool-media", ".shared-settings.json", ".before-switches", ".json.bak", ".json.tmp", ".json.part", ".kit.json.part",
                ".kit.json", ".json"):
        found.append(data_dir("configs", name + end))
    return [p for p in found if os.path.lexists(p)]


def delete(name, dry=False):
    """Delete an instance: its config, logs and measured profiles, and its container when that has ended.  Never a
    running one.  The model files, the prepared files, the releases and the rounds' results are not its own: they stay."""
    if not re.match(r"[A-Za-z0-9][A-Za-z0-9_.+-]*\Z", name):
        raise Stop("%r is not the name of an instance" % name)
    files = own_files(name)
    if not files:
        raise Stop("there is no instance %s. Instances here: %s" % (name, ", ".join(instances()) or "none"))
    rc = run([podman(), "container", "exists", cname(name)], check=False)      # 0: there, 1: not there, else podman failed
    have = container(name) if rc == 0 else None
    if rc not in (0, 1) or (rc == 0 and not have):
        raise Stop("podman did not say whether %s runs. Nothing was deleted." % name)
    if have and not have["ours"]:
        raise Stop("%s was not made by the kit. Nothing was deleted." % cname(name))
    if have and have["status"] not in ("exited", "stopped", "created", "configured"):
        raise Stop("%s runs (%s). Stop it first: ./kit serve stop %s. Nothing was deleted." % (name, have["status"], name))
    if have:
        say("%s the ended container %s" % ("would remove" if dry else "removed", cname(name)))
        if not dry:
            run([podman(), "rm", cname(name)], capture=True)                  # (no -f: one that started meanwhile stays)
    for p in files:
        if not dry:
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.remove(p)
        say("%s %s" % ("would delete" if dry else "deleted", p))
    say("%s. The model, its prepared files, the releases and the results of rounds stay." % (
        "Nothing was deleted: this was a dry run" if dry else "The instance %s is gone" % name))
    return 0


def logs(name, lines=40):
    engine = str((read_json(config_path(name), {}) or {}).get("log", "")).replace("/data", data_dir(), 1)
    root, ext = os.path.splitext(engine)                                       # a router: one log per engine, <log>.r<i>
    each = sorted(glob.glob(glob.escape(root) + ".r[0-9]*" + ext)) if engine else []
    for label, p in [("server", data_dir("logs", name + ".server.log")), ("engine", engine)] + \
            [("engine " + p[len(root) + 2:len(p) - len(ext)], p) for p in each]:
        if p and os.path.exists(p):
            say("--- %s log: %s" % (label, p))
            with open(p, errors="replace") as f:
                for line in f.read().splitlines()[-lines:]:
                    say(line[:400])
    return 0


def main(argv):
    ap = argparse.ArgumentParser(prog="kit serve")
    sub = ap.add_subparsers(dest="what")
    s = sub.add_parser("start")
    s.add_argument("instance")
    s.add_argument("--release", help="default: the one in <instance>.kit.json, else the kit's current release")
    s.add_argument("--mock", action="store_true", help="Strata's server with its mock engine: no cards, no model")
    s.add_argument("--replace", action="store_true", help="stop the running instance of this name first")
    s.add_argument("--no-wait", action="store_true")
    s.add_argument("--force", action="store_true", help="start even when the cards hold memory already")
    s.add_argument("--restart", help="podman's restart rule: no (default), on-failure:3, unless-stopped")
    for w in ("stop", "logs"):
        p = sub.add_parser(w)
        p.add_argument("instance")
        if w == "logs":
            p.add_argument("-n", type=int, default=40)
    sub.add_parser("status")
    d = sub.add_parser("delete", help="delete an instance: its config, logs and measured profiles")
    d.add_argument("instance")
    d.add_argument("--dry-run", action="store_true", help="show what would go, delete nothing")
    pl = sub.add_parser("plan")
    pl.add_argument("instance")
    pl.add_argument("--release")
    a = ap.parse_args(argv)
    if a.what == "plan":
        return plan(a.instance, a.release)
    if a.what == "start":
        return start(a.instance, a.release, a.mock, a.replace, not a.no_wait, a.force, a.restart)
    if a.what == "stop":
        return stop(a.instance)
    if a.what == "delete":
        return delete(a.instance, a.dry_run)
    if a.what == "logs":
        return logs(a.instance, a.n)
    return status()
