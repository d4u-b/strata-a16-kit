"""Run a release on the cards: one container per instance.

An instance is a run config in <data>/configs/<instance>.json (./kit model config writes it) with the kit's own
settings beside it in <instance>.kit.json: the release, the host's cards and the restart rule.
The container gets the release read-only at /release, the models read-only at /models and the data folder at /data.
The cards come in as device files and the driver's two libraries as bind mounts: this host has no NVIDIA hook.
Inside the container the cards count from 0 again, in the order of host_gpus.
"""
import argparse
import contextlib
import fcntl
import glob
import json
import os
import re
import shutil
import time

from .core import Stop, data_dir, models_dir, need_image, podman, read_json, release_name, run, say, site, task_label, write_json
from . import build
from . import cpus as cpumod
from .models import config_path, engine_cards, instances, set_cards, set_size

LABEL = "strata-a16.instance"
CARDS = "strata-a16.cards"          # the host cards a container of the kit runs on, or "none"
ROUND = "strata-a16.round"
SETTINGS = "strata-a16.settings"    # tune.digest of the config it was started with
TRIAL = "strata-a16.trial"          # set when the instance runs with settings on trial (kitlib/speed.py), not with its own config
BUSY_MIB = 1024                     # a card that holds more than this is in use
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


def cards_here():
    """The numbers of this machine's cards."""
    return sorted(int(p[len("/dev/nvidia"):]) for p in glob.glob("/dev/nvidia[0-9]*") if p[len("/dev/nvidia"):].isdigit())


def claims():
    """{card: the instance or round that runs on it}, from the labels of the kit's running containers.  A server that
    still loads its model holds no memory yet, so nvidia-smi alone cannot say which cards are free."""
    out = run([podman(), "ps", "--format", "{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}" % (LABEL, CARDS, ROUND)],
              check=False, capture=True)
    got = {}
    for line in (out or "").splitlines():
        inst, cards, rnd = (line.split("|") + ["", ""])[:3]
        if inst and not cards:                                  # started by a kit from before this label
            cfg, kit = read_json(config_path(inst), {}), read_json(config_path(inst)[:-5] + ".kit.json", {})
            cards = ",".join(str(g) for g in kit.get("host_gpus") or []) if cfg and kit.get("host_gpus") != "auto" else ""
        for c in cards.split(","):
            if c.strip().isdigit():
                got[int(c)] = inst or "round " + rnd
    return got


def taken(name=None):
    """({card: what holds it}, the cards that instance `name` runs on itself)."""
    by = claims()
    own = set(c for c, who in by.items() if who == name)
    held = dict((c, who) for c, who in by.items() if who != name)
    for i, used, _total in cards_in_use(list(range(64))):
        if used > BUSY_MIB and i not in held and i not in own:
            held[i] = "another program, %d MiB" % used
    return held, own


def choose_cards(name, cfg, kit, force=False, replace=True):
    """The host's cards for this start, in order.  auto: free ones, the instance's own first when it is replaced.
    replace: the cards that the instance itself holds now count as free."""
    n, want = sum(len(e) for e in engine_cards(cfg)), kit.get("host_gpus")
    held, own = taken(name)
    if not replace:
        held.update((c, name) for c in own)
        own = set()
    here = cards_here()
    free = [c for c in here if c not in held]
    state = "; ".join("card %d: %s" % (c, held.get(c, "free")) for c in here)
    if want == "auto":
        if len(here) < n:
            raise Stop("%s needs %d card(s), this machine has %d" % (name, n, len(here)))
        if len(free) < n and not force:
            raise Stop("%s needs %d free card(s), %d free now (%s). Stop what runs there first, or use a variant for fewer cards."
                       % (name, n, len(free), state))
        order = sorted(free, key=lambda c: (c not in own, c)) + sorted(c for c in here if c in held)
        return sorted(order[:n])
    host = [int(g) for g in want or range(n)]
    if len(host) != n:
        raise Stop("the config's gpu list has %d card(s), host_gpus in %s.kit.json has %d. Give it its cards again: "
                   "./kit serve start %s --gpus auto" % (n, name, len(host), name))
    if [c for c in host if c in held] and not force:
        raise Stop("%s is set to card(s) %s, and not all of them are free (%s).\n  %s" % (
            name, ",".join(str(c) for c in host), state,
            "Let the kit take free cards:  ./kit serve start %s --gpus auto      (on the page: Cards, Automatic)" % name if len(free) >= n else
            "It needs %d card(s), %d free now: stop what runs there first, or use a variant for fewer cards." % (n, len(free))))
    return host


@contextlib.contextmanager
def one_at_a_time():
    """Two starts at the same moment must not choose the same cards."""
    os.makedirs(data_dir(), exist_ok=True)
    with open(data_dir(".cards.lock"), "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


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
               "|{{index .Config.Labels \"%s\"}}|{{.Id}}|{{index .Config.Labels \"%s\"}}" % (LABEL, TRIAL, CARDS), cname(name)], check=False, capture=True)
    if not out:
        return None
    status, label, rel, trial, cid, cards = (out.split("|") + [""] * 5)[:6]
    return {"status": status, "ours": label == name, "release": rel, "trial": trial, "id": cid.strip()[:12], "cards": cards.strip()}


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


def start(name, rel=None, mock=False, replace=False, wait=True, force=False, restart=None, gpus=None, context=None, parallel=None,
          settings=(), trial=None, notes=None, cpu_cores=None):
    """settings: name=value words of ./kit tune, written into the config.  trial: a config to run in place of the
    instance's own, which stays as it is.  notes: a list that gets what the engine could not do as asked."""
    cfg, kit = instance(name)
    if gpus:
        set_cards(cfg, kit, gpus)
    set_size(cfg, context, parallel)
    if cpu_cores is not None:                                  # (from now on, as --gpus)
        n = cpumod.setting(cpu_cores)
        if n:
            kit["cpu_cores"] = n
        else:
            kit.pop("cpu_cores", None)
    changes = []
    if settings:
        from . import tune
        changes = tune.change(cfg, settings, tune.recipe_config(name, kit), rel or kit.get("release") or "", force)
    if trial is not None:
        cfg = trial
    rel = rel or kit.get("release") or release_name()
    geometry = kit.get("geometry")
    rdir = build.need_release(rel, None if mock else geometry)
    if not mock:
        exe = str(cfg.get("exe", ""))
        if not exe.startswith("/release/") or not os.path.exists(os.path.join(rdir, exe[len("/release/"):])):
            raise Stop("the config's exe is %s, which release %s does not have" % (exe, rel))
    image = need_image("run")
    for d in ("logs", "profiles", "configs"):
        os.makedirs(data_dir(d), exist_ok=True)
    os.makedirs(models_dir(), exist_ok=True)
    port = int(cfg.get("port") or 8087)
    with one_at_a_time():
        have = container(name)
        if have and not have["ours"]:
            raise Stop("a container named %s exists and was not made by the kit. The kit does not touch it." % cname(name))
        runs = bool(have) and have["status"] == "running"
        if runs and not replace:
            raise Stop("%s is running (release %s). Stop it first, or start with --replace." % (name, have["release"]))
        if not mock:
            card_args([])                                      # (a machine without cards: says so)
        host_gpus = [] if mock or not cards_here() else choose_cards(name, cfg, kit, force)      # before anything is stopped
        cards = [] if mock else card_args(host_gpus)
        cpus, where = [], ""
        if kit.get("cpu_cores"):                               # (before anything is stopped, as the cards)
            cpus, where = cpumod.choose(int(kit["cpu_cores"]), host_gpus, cpumod.held(name))
        if have:
            run([podman(), "rm", "-f", cname(name)], capture=True)
        if health(port, 1)[0]:
            raise Stop("something already answers on port %d. Give this instance another port in its config." % port)
        for _ in range(20 if runs and cards and not force else 0):                # the driver frees the memory a moment later
            if not [1 for _i, used, _t in cards_in_use(host_gpus) if used > BUSY_MIB]:
                break
            time.sleep(1)
        if trial is not None:
            os.makedirs(trial_path(""), exist_ok=True)
            write_json(trial_path(name + ".json"), cfg)
        elif gpus or context or parallel or changes or cpu_cores is not None:
            if changes:
                shutil.copy2(config_path(name), config_path(name)[:-5] + ".before-tune")
            write_json(config_path(name), cfg)
            write_json(config_path(name)[:-5] + ".kit.json", kit)
        for line in changes:
            say("  " + line)
        seen = dict((p, os.path.getsize(p)) for _label, p in engine_logs(name, cfg))
        launch(name, rel, mock, "no" if trial is not None else restart or kit.get("restart") or site("KIT_RESTART", "no"),
               port, host_gpus, cards, rdir, image, trial is not None, cfg, cpus)
        if cpus:
            say("  CPU: %d cores of %s, CPUs %s" % (int(kit["cpu_cores"]), where, cpumod.short(cpus)))
    say("  server log: %s\n  engine log: %s" % (data_dir("logs", name + ".server.log"), str(cfg.get("log", "")).replace("/data", data_dir(), 1)))
    if not wait:
        return 0
    rc = ready(name, cfg, port, mock)
    if rc == 0:
        short = fell_short(name, cfg, seen)
        if notes is not None:
            notes += short
    return rc


def trial_path(name):
    return data_dir("configs", ".trial", name)


def engine_logs(name, cfg):
    """[(label, path)] of the engines' logs that are there.  A router has one for each engine, <log>.r<i>."""
    log = str(cfg.get("log", "")).replace("/data", data_dir(), 1)
    root, ext = os.path.splitext(log)
    each = sorted(glob.glob(glob.escape(root) + ".r[0-9]*" + ext)) if log else []
    return [("engine", log)] * bool(log and os.path.exists(log)) + [("engine " + p[len(root) + 2:len(p) - len(ext)], p) for p in each]


def fell_short(name, cfg, seen):
    """What the engine could not do as asked.  It serves all the same and says it only in its log: fewer requests at
    once than asked, or experts that stay on one card."""
    found = []
    for label, p in engine_logs(name, cfg):
        with open(p, errors="replace") as f:
            f.seek(seen.get(p, 0) if seen.get(p, 0) <= os.path.getsize(p) else 0)
            for line in f:
                if re.search(r"WARNING: --(batch|max-context) |STRATA_MOE_SPLIT: .*keep their experts on one card|STRATA_PLE_SPLIT: .*stay on one card"
                             r"|--pipeline-windows \d is off: ", line):
                    found.append("%s: %s" % (label, line.strip()[:400]))
                    say("  note, " + found[-1])
    return found


def launch(name, rel, mock, restart, port, host_gpus, cards, rdir, image, trial=False, cfg=None, cpus=()):
    from .tune import digest
    log = "/data/logs/%s.server.log" % name
    inner = "cd /release/terminal && exec %spython serve/server.py --engine %s --config /data/configs/%s%s.json --port %d >> %s 2>&1" % (
        "taskset -c %s " % ",".join(str(c) for c in cpus) if cpus else "", "mock" if mock else "strata", ".trial/" if trial else "", name, port, log)
    cmd = [podman(), "run", "-d", "--name", cname(name), "--network", "host", "--security-opt", "label=disable",
           "--restart", restart, "--label", "%s=%s" % (LABEL, name), "--label", "strata-a16.release=%s" % rel,
           "--label", "%s=%s" % (CARDS, ",".join(str(g) for g in host_gpus) or "none"),
           "--label", "%s=%s" % (cpumod.LABEL, ",".join(str(c) for c in cpus) or "all")] + (["--label", TRIAL + "=1"] if trial else []) + [
           "--label", "%s=%s" % (SETTINGS, digest(cfg or {})),
           "-v", "%s:/release:ro" % rdir, "-v", "%s:/models:ro" % models_dir(), "-v", "%s:/data" % data_dir(),
           "-e", "PYTHONDONTWRITEBYTECODE=1"] + cards + [image, "sh", "-c", inner]
    run(cmd, capture=True)
    say("started %s: release %s, port %d, %s, restart %s" % (
        cname(name), rel, port, "no cards (mock engine)" if mock else "host card(s) %s" % ",".join(str(g) for g in host_gpus), restart))


def ready(name, cfg, port, mock):
    """Wait until the server has loaded its model."""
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
    host, note = kit.get("host_gpus", []), ""
    if host == "auto":
        host, note = [], "  cards: free ones, chosen when it starts"
        if cards_here():
            try:
                host = choose_cards(name, cfg, kit)
                note += "; now that would be %s" % ",".join(str(g) for g in host)
            except Stop as e:
                note += ". Now it would not start: %s" % e
    say("%s on release %s, port %s: %s" % (name, rel, cfg.get("port"),
        "router, %d engines behind one port" % len(res["engines"]) if res["router"] else "one engine"))
    if note:
        say(note)
    cnote = "  CPU: " + cpumod.cores_text(kit)
    if kit.get("cpu_cores") and os.path.isdir("/sys/devices/system/cpu"):
        try:
            got, where = cpumod.choose(int(kit["cpu_cores"]), host if isinstance(host, list) else [], cpumod.held(name))
            cnote += "; now that would be %s on %s" % (cpumod.short(got), where)
        except Stop as e:
            cnote += ". Now it would not start: %s" % e
    say(cnote)
    for e in res["engines"]:
        a = e["args"]
        val = lambda f: a[a.index(f) + 1] if f in a and a.index(f) + 1 < len(a) else "-"   # noqa: E731
        cards = e["gpus"] if isinstance(e["gpus"], list) else [e["gpus"]]
        say("  engine %d: card(s) %s in the container%s" % (e["i"], ",".join(str(c) for c in cards), " = host card(s) " + ",".join(
            str(host[c]) if c < len(host) else "?" for c in cards) if host else ""))
        say("    requests at once %s, context %s, experts cache %s, layers %s" % (
            val("--batch") if "--batch" in a else "1", val("--max-context"), val("--expert-cache"), val("--layer-split") if "--layer-split" in a else "one card"))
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
               "{{.Names}}|{{.Status}}|{{index .Labels \"strata-a16.release\"}}|{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}" % (
                   LABEL, cpumod.LABEL)], check=False, capture=True)
    rows = [(l.split("|") + [""])[:5] for l in (out or "").splitlines() if l.strip()]
    if not rows:
        say("the kit runs no instance here")
    for n, st, rel, inst, cl in rows:
        port = int((read_json(config_path(inst), {}) or {}).get("port") or 0)
        up, loaded, _ = health(port, 2) if port and st.lower().startswith("up") else (False, False, "")
        say("%-34s %-22s release %-16s port %-6s %s%s" % (n, st, rel, port or "?",
                                                           "model loaded" if loaded else "answers, still loading" if up else "does not answer",
                                                           "   CPUs %s" % cpumod.short(cpumod.cpu_list(cl)) if cl and cl != "all" else ""))
    held, _own = taken()
    for i, used, total in cards_in_use(list(range(64))):
        say("  card %d: %5d of %d MiB used   %s" % (i, used, total, held.get(i, "free")))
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
    for folder, pattern in (("logs", n + r"\.(server|restore|engine|engine\.r\d+)\.log"), ("profiles", n + r"(-r\d+)?-measured\.bin")):
        for f in sorted(os.listdir(data_dir(folder)) if os.path.isdir(data_dir(folder)) else []):
            if re.match(pattern + r"\Z", f) and "/%s/%s\"" % (folder, f) not in others:
                found.append(data_dir(folder, f))
    for end in (".tool-media", ".shared-settings.json", ".before-switches", ".before-tune", ".json.bak", ".json.tmp", ".json.part", ".kit.json.part",
                ".kit.json", ".json"):
        found.append(data_dir("configs", name + end))
        if end in (".tool-media", ".shared-settings.json", ".json.bak", ".json"):
            found.append(trial_path(name + end))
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
    say("%s. The model, its prepared files, the releases and the results of rounds and speed tests stay." % (
        "Nothing was deleted: this was a dry run" if dry else "The instance %s is gone" % name))
    return 0


def logs(name, lines=40):
    for label, p in [("server", data_dir("logs", name + ".server.log"))] + engine_logs(name, read_json(config_path(name), {}) or {}):
        if p and os.path.exists(p):
            say("--- %s log: %s" % (label, p))
            with open(p, errors="replace") as f:
                for line in f.read().splitlines()[-lines:]:
                    say(line[:400])
    return 0


def set_release(rel, names, every=False):
    """The release each instance starts on from now on, in its <instance>.kit.json.  Nothing is restarted."""
    names = instances() if every else list(names)
    if not names:
        raise Stop("name the instances, or --all for every one (./kit serve status shows them)")
    plan = []
    for n in names:
        cfg, kit = instance(n)
        rdir = build.need_release(rel, kit.get("geometry"))           # (all checked before anything is written)
        exe = str(cfg.get("exe", ""))
        if exe.startswith("/release/") and not os.path.exists(os.path.join(rdir, exe[len("/release/"):])):
            raise Stop("%s runs %s, which release %s does not have. Nothing was changed." % (n, exe, rel))
        plan.append((n, kit))
    olds = set()
    for n, kit in plan:
        old = kit.get("release") or ""
        if old == rel:
            say("%s: release %s already" % (n, rel))
            continue
        olds.add(old or release_name())
        kit["release"] = rel
        write_json(config_path(n)[:-5] + ".kit.json", kit)
        say("%s: release %s -> %s, from its next start" % (n, old or "(none: the kit's current)", rel))
    for n, _kit in plan:
        have = container(n)
        if have and have["ours"] and have["status"] == "running" and have["release"] != rel:
            say("  %s runs %s now. To move it: ./kit serve start %s --replace" % (n, have["release"], n))
    if olds:
        say("Going back: ./kit serve release %s %s" % (olds.pop() if len(olds) == 1 else "<the old release>", "--all" if every else " ".join(names)))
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
    s.add_argument("--gpus", help="give the instance other cards from now on: auto (free ones, chosen at each start), or the host's "
                                  "cards, for example 3, 1,2,3 or for a router 3+0,1,2")
    s.add_argument("--context", help="give the instance another context from now on: tokens for each request, for example 128k")
    s.add_argument("--parallel", type=int, help="give it another number of requests at once from now on (a router: in each engine)")
    s.add_argument("--cpu-cores", metavar="N|all", help="give it N whole CPU cores of the NUMA node of its cards from now on, "
                   "none that another running instance of the kit holds (for instances that share a machine); all: every "
                   "CPU, as Strata places its threads (the default)")
    s.add_argument("--set", dest="settings", action="append", default=[], metavar="NAME=VALUE",
                   help="change an engine setting from now on, as ./kit tune does (may be given more than once)")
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
    rl = sub.add_parser("release", help="the release instances start on from now on (written into their config; nothing restarts)")
    rl.add_argument("release")
    rl.add_argument("instances", nargs="*")
    rl.add_argument("--all", action="store_true", help="every instance of this machine")
    a = ap.parse_args(argv)
    if a.what == "release":
        if a.all and a.instances:
            raise Stop("either instance names or --all")
        return set_release(a.release, a.instances, a.all)
    if a.what == "plan":
        return plan(a.instance, a.release)
    if a.what == "start":
        return start(a.instance, a.release, a.mock, a.replace, not a.no_wait, a.force, a.restart, a.gpus, a.context, a.parallel,
                     a.settings, cpu_cores=a.cpu_cores)
    if a.what == "stop":
        return stop(a.instance)
    if a.what == "delete":
        return delete(a.instance, a.dry_run)
    if a.what == "logs":
        return logs(a.instance, a.n)
    return status()
