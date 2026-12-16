"""A web page for the kit: the same commands as buttons, for when you do not want a terminal.

    ./kit ui                  serve the page here until Ctrl-C; prints the address, which carries the key
    ./kit ui --background     the same, detached;  ./kit ui --stop ends it
    ./kit ui --url            print the address again

The page has no commands of its own.  Every button runs one ./kit command, shows that command and its output, and
keeps both in out/ui/tasks.  What the page shows (what is built, what runs, the cards) comes from the functions
the commands use.  It listens on 127.0.0.1 unless told otherwise and answers only to a browser that has the key.
Python's own library is all it needs, so it runs on the server as it is.
"""
import argparse
import glob
import hmac
import http.server
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse

from .core import ROOT, Stop, cfg, data_dir, git, image_id, image_ref, models_dir, out_dir, podman, read_json, role, run, \
    say, site, write_json

STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/app.css": ("app.css", "text/css; charset=utf-8")}
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")
REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,80}$")
CARDS = re.compile(r"^(auto|[0-9][0-9,+]{0,40})$")
TARNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,120}\.tar(\.json)?$")
TEXT_EXT = (".md", ".txt", ".json", ".log", ".csv", ".tsv")


class Bad(Exception):
    """A request the page should not have sent, or a value the kit does not take."""


def ui_dir(*parts):
    return out_dir("ui", *parts)


def inbox(*parts):
    return out_dir("sync", "inbox", *parts)


def the_key(new=False):
    p = ui_dir("key")
    if not new and os.path.exists(p):
        k = open(p).read().strip()
        if k:
            return k
    os.makedirs(ui_dir(), exist_ok=True)
    k = secrets.token_urlsafe(24)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, k.encode())
    os.close(fd)
    return k


# ---------------------------------------------------------------- what the page shows

def part(fn):
    """One part of the page's data.  A part that cannot be read says why; the rest of the page still loads."""
    try:
        return fn()
    except Stop as e:
        return {"error": str(e)}
    except Exception as e:      # noqa: BLE001  (a page that shows the reason is better than no page)
        return {"error": "%s: %s" % (type(e).__name__, e)}


def kit_state():
    return {"commit": git(ROOT, "rev-parse", "HEAD"), "branch": git(ROOT, "rev-parse", "--abbrev-ref", "HEAD"),
            "subject": git(ROOT, "log", "-1", "--format=%s"),
            "changed": len((git(ROOT, "status", "--porcelain", "--untracked-files=no") or "").splitlines())}


def image_state():
    from . import images
    rows = []
    for kind in images.KINDS:
        ref = image_ref(kind)
        iid = image_id(ref) or ""
        arch = images.archive_path(kind)
        saved = os.path.exists(arch) and (read_json(arch + ".json") or {}).get("id") == iid and bool(iid)
        rows.append({"kind": kind, "ref": ref, "here": bool(iid), "id": iid[:12], "saved": arch if saved else "",
                     "bytes": os.path.getsize(arch) if saved else 0})
    return rows


def release_state():
    from . import build
    from .core import release_name
    cur = part(release_name)
    rows = []
    for n in build.releases():
        info = read_json(os.path.join(build.release_dir(n), "RELEASE.json"), {}) or {}
        rows.append({"name": n, "built": info.get("built", ""), "engines": sorted(info.get("engines", {})),
                     "patches": [os.path.basename(p.get("file", "")) for p in info.get("source", {}).get("patches", [])],
                     "current": n == cur})
    return {"current": cur if isinstance(cur, str) else "", "rows": rows}


def recipe_state():
    from . import models

    def size(r, variant=None, layout=None):
        if layout:
            return models.size_of(models.router_config(r, layout, "x", None)[0])
        return models.size_of(models.apply_variant(json.loads(json.dumps(r["config"])), r["variants"][variant]))
    rows = []
    for n in models.names():
        r = models.load(n)
        rows.append({"name": n, "about": r.get("about", ""), "geometry": r["geometry"], "note": r.get("config_note", ""),
                     "default_variant": r.get("default_variant", ""), "port": r["config"].get("port"),
                     "request_memory": r.get("request_memory"),
                     "variants": [{"name": k, "cards": v.get("cards"), "about": v.get("about", ""), "size": size(r, variant=k)}
                                  for k, v in (r.get("variants") or {}).items()],
                     "layouts": [{"name": k, "engines": v.get("replicas", []), "about": v.get("about", ""), "size": size(r, layout=k)}
                                 for k, v in (r.get("layouts") or {}).items()],
                     "sources": [{"id": s["id"], "file": s.get("file") or os.path.basename(s.get("path", "")), "bytes": s.get("bytes", 0)}
                                 for s in r["sources"]],
                     "steps": [s["id"] for s in r["prepare"]]})
    return rows


def tar_rows(folder, where):
    rows = []
    for p in sorted(glob.glob(os.path.join(folder, "*.tar")), key=os.path.getmtime, reverse=True):
        meta = read_json(p + ".json") or {}
        rows.append({"name": os.path.basename(p), "where": where, "bytes": os.path.getsize(p), "sha256": meta.get("sha256", ""),
                     "time": int(os.path.getmtime(p))})
    return rows


def sync_state():
    from . import sync
    st = {"files": tar_rows(out_dir("sync"), "made") + tar_rows(out_dir("bundles"), "bundle"), "inbox": tar_rows(inbox(), "inbox")}
    if role() == "server":
        st["applied"] = (read_json(sync.sync_dir("applied.json"), []) or [])[-5:]
    else:
        peer = sync.load_peer()
        ps = sync.peer_state(peer)
        st["peer"] = {"kit": ps["kit"], "pin": ps["pin"], "images": sorted(ps["images"]), "releases": sorted(ps["releases"]),
                      "told": (peer["told"] or {}).get("name", ""), "sent": [e["name"] for e in peer["sent"]]}
    return st


def round_state():
    d = data_dir("rounds")
    rows = []
    for n in sorted(os.listdir(d), reverse=True) if os.path.isdir(d) else []:
        p = os.path.join(d, n)
        if os.path.isdir(p):
            files = sorted(f for f in os.listdir(p) if f.lower().endswith(TEXT_EXT) and os.path.isfile(os.path.join(p, f)))
            rows.append({"name": n, "files": files[:40], "time": int(os.path.getmtime(p))})
    return rows[:60]


def tuning_state():
    """The settings as kitlib/tuning.json has them; the page makes its controls from this."""
    from . import tune
    reg = tune.register()
    return {"layers": reg["layers"], "groups": reg["groups"], "settings": reg["settings"], "suggested": reg["suggested"]}


def tune_state(name):
    """One instance on the Tune page: every setting now and in the recipe, and its speed tests."""
    from . import models, speed, tune
    if not NAME.match(name or "") or name not in models.instances():
        raise Bad("there is no instance %s" % name)
    c, kit = read_json(models.config_path(name), {}) or {}, read_json(models.config_path(name)[:-5] + ".kit.json", {}) or {}
    want = tune.recipe_config(name, kit)
    return {"name": name, "recipe": want is not None, "rows": tune.rows(c, want), "own": tune.own_values(c), "cards": [n for n, _e in tune.parts(c)],
            "variant": kit.get("layout") or kit.get("variant") or "", "changes": tune.short_changes(c, want), "words": tune.words_for(c, want),
            "tests": speed.records(name)[-60:]}


def share_state():
    """The Share page: the router's config (keys masked), whether it runs, and what it says about its servers."""
    from . import models, share
    try:
        conf = share.read_conf(need=False)
    except Stop as e:                  # the file was edited by hand and does not read: say why, change nothing
        info, st = share.status_now(None)
        return {"conf": True, "broken": str(e), "path": share.conf_path(), "running": info, "status": st}
    if conf is None:
        return {"conf": False, "path": share.conf_path()}
    info, st = share.status_now(conf)
    try:
        rows, states = share.modes_now(conf)
        modes = [dict(m, plan=pl) for m, pl in rows]
    except Stop as e:
        modes, states = [{"name": "?", "error": str(e)}], {}
    return {"conf": True, "model": conf.get("model"), "port": conf.get("port"), "host": conf.get("host"),
            "modes": modes, "mode": conf.get("mode"), "states": states, "instances": models.instances(),
            "context": conf.get("context"), "address": share.address_of(info, conf),
            "servers": [{"name": x["name"], "url": x["url"], "key": bool(x.get("key")), "prefill": x.get("prefill"),
                         "decode": x.get("decode"), "model": x.get("model"), "off": x.get("off")}
                        for x in conf.get("servers") or []],
            "teammates": [{"name": n, "key": share.mask(k), "limits": share.limits_in(conf, n), "own": (conf.get("limits") or {}).get(n) or {}}
                          for n, k in sorted((conf.get("keys") or {}).items())],
            "limits": (conf.get("limits") or {}).get("*") or {},
            "running": info, "status": st, "path": share.conf_path()}


def state():
    c = cfg()
    from . import source
    return {"role": role(), "label": c["label"], "geometries": c["geometries"], "host": socket.gethostname(),
            "paths": {"kit": ROOT, "out": out_dir(), "data": data_dir(), "models": models_dir()},
            "kit": part(kit_state), "source": part(source.state), "images": part(image_state), "releases": part(release_state),
            "recipes": part(recipe_state), "sync": part(sync_state), "rounds": part(round_state),
            "tuning": part(tuning_state)}


def instance_state():
    from . import models, serve, speed, tune
    out = run([podman(), "ps", "-a", "--filter", "label=" + serve.LABEL, "--format",
               "{{index .Labels \"%s\"}}|{{.Status}}|{{index .Labels \"strata-a16.release\"}}|{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}|{{index .Labels \"%s\"}}" % (
                   serve.LABEL, serve.CARDS, serve.TRIAL, serve.SETTINGS, serve.cpumod.LABEL)], check=False, capture=True)
    cont = {}
    for line in (out or "").splitlines():
        f = (line.split("|") + [""] * 6)[:7]
        cont[f[0]] = {"status": f[1], "release": f[2], "cards": f[3], "trial": bool(f[4].strip()), "settings": f[5].strip(),
                      "cpus": f[6].strip()}
    rows = []
    for name in models.instances():
        p = models.config_path(name)
        c = read_json(p, {}) or {}
        kit = read_json(p[:-5] + ".kit.json", {}) or {}
        ctx, parallel = models.size_of(c)
        row = {"name": name, "port": c.get("port"), "parallel": parallel, "context": ctx,
               "engines": len(c.get("replicas") or []) or 1, "recipe": kit.get("recipe", ""), "variant": kit.get("variant", ""),
               "layout": kit.get("layout", ""), "release": kit.get("release", ""), "cards": models.asked_cards(c, kit),
               "cpu_cores": kit.get("cpu_cores") or 0, "cpus": "",
               "sizes": [len(e) for e in models.engine_cards(c)], "on": "", "state": "none", "status": "", "runs": "",
               "trial": False, "stale": False, "now": None, "changes": part(lambda: tune.short_changes(c, tune.recipe_config(name, kit)))}
        k = cont.get(name)
        if k:
            up = k["status"].lower().startswith("up")
            row.update({"status": k["status"], "runs": k["release"], "state": "stopped"})
            if k["cpus"] and k["cpus"] != "all":
                row["cpus"] = serve.cpumod.short(serve.cpumod.cpu_list(k["cpus"]))
            if up:
                answers, loaded, _ = serve.health(int(c.get("port") or 0), 1) if c.get("port") else (False, False, "")
                row["state"] = "loaded" if loaded else "loading" if answers else "starting"
                row["on"], row["trial"] = k["cards"], k["trial"]
                row["stale"] = bool(k["settings"]) and not k["trial"] and k["settings"] != tune.digest(c)      # changed since it was started
                m = speed.asking(c, 1) if loaded else None
                if m:
                    now, last = m.get("live") or {}, (m.get("requests") or [{}])[0]
                    row["now"] = {"state": now.get("state"), "running": now.get("running") or (1 if now.get("state") in ("reading", "generating") else 0),
                                  "tok_s": now.get("tok_s"), "read": now.get("prompt_read"), "of": now.get("prompt_total"), "last": last.get("decode_tok_s")}
        rows.append(row)
    return rows


def card_state():
    """Each card: its memory, and what runs on it (also while that holds no memory yet)."""
    from . import serve
    rows, (held, _own) = smi_state(), serve.taken()
    for c in rows:
        c["by"] = held.get(c["index"], "")
    return rows


def smi_state():
    smi = shutil.which("nvidia-smi") or site("KIT_NVIDIA_SMI", "/usr/bin/nvidia-smi")
    if not os.path.exists(smi):
        return []
    try:
        p = subprocess.run([smi, "--query-gpu=index,name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, universal_newlines=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in p.stdout.splitlines():
        f = [x.strip() for x in line.split(",")]
        try:
            rows.append({"index": int(f[0]), "name": f[1], "used": int(f[2]), "total": int(f[3]), "busy": int(f[4]) if f[4].isdigit() else None})
        except (ValueError, IndexError):
            continue
    return rows


_LIVE = {"at": 0.0, "data": None}
_LIVE_LOCK = threading.Lock()


def live(tasks):
    with _LIVE_LOCK:
        if time.time() - _LIVE["at"] > 2:
            _LIVE["data"] = {"instances": part(instance_state), "cards": part(card_state)}
            _LIVE["at"] = time.time()
        d = dict(_LIVE["data"])
    d["tasks"] = tasks.listing(8)
    return d


# ---------------------------------------------------------------- a button -> one ./kit command

def word(p, key, pattern=NAME, need=True):
    v = p.get(key)
    if v is None or v == "":
        if need:
            raise Bad("%s is missing" % key)
        return None
    v = str(v)
    if not pattern.match(v):
        raise Bad("%r is not something the kit takes as %s" % (v, key))
    return v


def number(p, key, lo, hi, need=False):
    v = p.get(key)
    if v is None or v == "":
        if need:
            raise Bad("%s is missing" % key)
        return None
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise Bad("%s must be a number" % key)
    if not lo <= n <= hi:
        raise Bad("%s must be between %d and %d" % (key, lo, hi))
    return n


def one_of(p, key, choices, need=True):
    v = p.get(key)
    if v is None or v == "":
        if need:
            raise Bad("%s is missing" % key)
        return None
    if v not in choices:
        raise Bad("%s must be one of: %s" % (key, ", ".join(choices)))
    return v


def flags(p, *pairs):
    return [f for key, f in pairs if p.get(key)]


def sizes(p):
    """The context of a request and the requests at once, for a new config and for a start."""
    ctx, par = number(p, "context", 8192, 1048576), number(p, "parallel", 1, 64)
    return (["--context", str(ctx)] if ctx else []) + (["--parallel", str(par)] if par else [])


def setting(w):
    """One name=value word of ./kit tune, as the page sends it.  (The command checks the value itself.)"""
    from . import tune
    m = re.match(r"([A-Za-z_-][A-Za-z0-9_-]{0,60})=([A-Za-z0-9_.,:/+-]{0,120})\Z", str(w))
    if not m or not (m.group(1) in tune.register()["by"] or tune.OWN_ENV.match(m.group(1)) or tune.OWN_FLAG.match(m.group(1))):
        raise Bad("%r is not a setting the kit knows" % (w,))
    return str(w)


def settings_in(p, key):
    v = p.get(key) or []
    if not isinstance(v, list) or len(v) > 100:
        raise Bad("not what the page sends as %s" % key)
    return [setting(w) for w in v]


def a_file(p):
    """A sync or bundle file: one that was uploaded or made here, or a full path on this machine."""
    where, name, path = p.get("where"), p.get("file"), p.get("path")
    if path:
        path = str(path)
        if not os.path.isabs(path) or not os.path.exists(path):
            raise Bad("%s is not there. Give the full path of a file on this machine." % path)
        return os.path.realpath(path)
    if where not in ("inbox", "made") or not name or not TARNAME.match(str(name)):
        raise Bad("choose a file")
    full = inbox(name) if where == "inbox" else out_dir("sync", name)
    if not os.path.isfile(full):
        raise Bad("%s is not there" % name)
    return full


def recipe_of(p):
    from . import models
    n = word(p, "name")
    if n not in models.names():
        raise Bad("there is no recipe %s" % n)
    return n, models.load(n)


def action(name, p):
    """(title, the ./kit arguments, group).  Two tasks of one group do not run at the same time; a group of None
    is a quick look that changes nothing and may always run."""
    c = cfg()
    if name == "doctor":
        return "Check this machine", ["doctor"], None
    if name == "source.status":
        return "Source: status", ["source", "status"], None
    if name == "source.apply":
        from . import source
        known = [os.path.splitext(os.path.basename(f))[0] for f in source.state()["optional"]]
        extra = [w for w in (p.get("with") or []) if w in known]
        return "Apply the patches", ["source", "apply"] + [x for w in extra for x in ("--with", w)], "build"
    if name == "source.update":
        return "Move to Strata %s" % p.get("ref"), ["source", "update", word(p, "ref", REF)], "build"
    if name == "source.refresh":
        return "Write the patches again", ["source", "refresh"], "build"
    if name == "image.list":
        return "Images", ["image", "list"], None
    if name in ("image.build", "image.save"):
        kind = one_of(p, "kind", ("build", "run", "all"))
        return "%s the %s image%s" % ("Build" if name == "image.build" else "Save", kind, "s" if kind == "all" else ""), \
            ["image", name.split(".")[1], kind], "build"
    if name == "image.load":
        path = str(p.get("path") or "")
        if not os.path.isabs(path) or not os.path.isfile(path):
            raise Bad("give the full path of the image archive on this machine")
        return "Load an image", ["image", "load", os.path.realpath(path)], "build"
    if name == "build":
        geo = [g for g in (p.get("geometry") or []) if g in c["geometries"]]
        jobs = number(p, "jobs", 1, 512)
        return "Build the engine%s" % (" (%s)" % ", ".join(geo) if geo else "s"), \
            ["build"] + [x for g in geo for x in ("--geometry", g)] + (["--jobs", str(jobs)] if jobs else []) + flags(p, ("force", "--force")), "build"
    if name == "release.list":
        return "Releases", ["release", "list"], None
    if name == "release.show":
        return "Release %s" % p.get("name"), ["release", "show", word(p, "name")], None
    if name == "model.check":
        n, _r = recipe_of(p)
        return "Check %s" % n, ["model", "check", n] + flags(p, ("verify", "--verify")), None
    if name == "model.prepare":
        n, r = recipe_of(p)
        steps = [s for s in (p.get("steps") or []) if s in [x["id"] for x in r["prepare"]]]
        return "Prepare %s" % n, ["model", "prepare", n] + flags(p, ("force", "--force"), ("dry_run", "--dry-run"), ("no_verify", "--no-verify")) + \
            [x for s in steps for x in ("--step", s)], "model"
    if name == "model.lock":
        n, _r = recipe_of(p)
        return "Lock the files of %s" % n, ["model", "lock", n], "model"
    if name == "model.switches":
        return "The recipe's switches for every instance", ["model", "switches", "--all"] + flags(p, ("dry_run", "--dry-run")), \
            None if p.get("dry_run") else "model"
    if name == "model.config":
        n, r = recipe_of(p)
        argv = ["model", "config", n]
        inst = word(p, "instance", need=False)
        if inst:
            argv += ["--instance", inst]
        if p.get("layout"):
            argv += ["--layout", one_of(p, "layout", list(r.get("layouts") or {}))]
        elif p.get("variant"):
            argv += ["--variant", one_of(p, "variant", list(r.get("variants") or {}))]
        cards = word(p, "gpus", CARDS, need=False)
        if cards:
            argv += ["--gpus", cards]
        port = number(p, "port", 1024, 65535)
        if port:
            argv += ["--port", str(port)]
        argv += sizes(p)
        return "Write the config %s" % (inst or n), argv + flags(p, ("force", "--force")), "model"
    if name == "tune":
        inst, words = word(p, "instance"), settings_in(p, "set")
        if not words and not p.get("recipe"):
            raise Bad("no setting was changed")
        return ("The recipe's settings for %s" if p.get("recipe") else "Settings of %s") % inst, \
            ["tune", inst] + flags(p, ("recipe", "--recipe")) + (["--"] + words if words else []), "serve:" + inst
    if name == "speed":
        inst = word(p, "instance")
        only = [x for x in (p.get("only") or []) if x in ("one", "long", "two")]
        if not only:
            raise Bad("choose at least one test")
        tries = [" ".join(settings_in({"t": str(t).split()}, "t")) for t in (p.get("tries") or [])]
        if len(tries) > 24 or "" in tries:
            raise Bad("give 1 to 24 changes to try, each with a setting")
        long_tokens, rounds = number(p, "long_tokens", 8192, 1048576), number(p, "rounds", 1, 20)
        label = re.sub(r"[^\w .,:;+=()/-]", "", str(p.get("label") or ""))[:60].strip(" -")
        return "Speed test of %s%s" % (inst, ", %d change(s) to try" % len(tries) if tries else ""), \
            ["speed", inst, "--only", ",".join(only)] + (["--rounds", str(rounds)] if rounds else []) + \
            (["--long-tokens", str(long_tokens)] if long_tokens else []) + (["--label=" + label] if label else []) + \
            ["--try=" + t for t in tries] + flags(p, ("mock", "--mock"), ("no_base", "--no-base"), ("force", "--force")), "serve:" + inst
    if name in ("speed.use", "speed.forget"):
        inst, rid = word(p, "instance"), word(p, "id", re.compile(r"^([0-9]{8}-[0-9]{6}-[0-9]{2}|all)$"))
        return ("Settings of test %s for %s" if name == "speed.use" else "Remove test %s of %s") % (rid, inst), \
            ["speed", inst, "--use" if name == "speed.use" else "--forget", rid], "serve:" + inst
    if name == "serve.delete":
        inst = word(p, "instance")
        return "Delete %s" % inst, ["serve", "delete", inst], "serve:" + inst         # (the group of its start)
    if name in ("serve.plan", "serve.start", "serve.stop", "serve.logs"):
        inst = word(p, "instance")
        rel = word(p, "release", need=False)
        if name == "serve.plan":
            return "Plan of %s" % inst, ["serve", "plan", inst] + (["--release", rel] if rel else []), None
        if name == "serve.stop":
            return "Stop %s" % inst, ["serve", "stop", inst], "stop:" + inst
        if name == "serve.logs":
            return "Logs of %s" % inst, ["serve", "logs", inst, "-n", str(number(p, "n", 1, 5000) or 200)], None
        restart = one_of(p, "restart", ("no", "on-failure:3", "unless-stopped"), need=False)
        cards = word(p, "gpus", CARDS, need=False)
        cores = word(p, "cpu_cores", re.compile(r"^(all|[1-9][0-9]{0,3})$"), need=False)
        return "Start %s" % inst, ["serve", "start", inst] + (["--release", rel] if rel else []) + \
            flags(p, ("mock", "--mock"), ("replace", "--replace"), ("no_wait", "--no-wait"), ("force", "--force")) + \
            ["--set=" + w for w in settings_in(p, "set")] + \
            (["--restart", restart] if restart else []) + (["--gpus", cards] if cards else []) + \
            (["--cpu-cores", cores] if cores else []) + sizes(p), "serve:" + inst
    if name == "serve.status":
        return "What runs", ["serve", "status"], None
    if name == "serve.release":
        rel = word(p, "release")
        if p.get("all"):
            return "Release %s for every instance" % rel, ["serve", "release", rel, "--all"], None
        inst = word(p, "instance")
        return "Release %s for %s" % (rel, inst), ["serve", "release", rel, inst], None
    if name.startswith("share."):
        return share_action(name, p)
    if name == "sync.status":
        return "Sync: status", ["sync", "status"], None
    if name == "sync.make":
        rels = [x for r in (p.get("releases") or []) if NAME.match(str(r)) for x in ("--release", str(r))]
        return "Make a sync file", ["sync", "make"] + flags(p, ("kit_only", "--kit-only"), ("full", "--full"), ("build_image", "--build-image"),
                                                           ("no_release", "--no-release"), ("all_rounds", "--all-rounds")) + rels, "sync"
    if name == "sync.apply":
        f = a_file(p)
        return "Apply %s" % os.path.basename(f), ["sync", "apply", f], "sync"
    if name == "sync.forget":
        return "Forget what was sent", ["sync", "forget"] + flags(p, ("all", "--all")), "sync"
    if name == "bundle":
        return "Make a full bundle", ["bundle"] + flags(p, ("images", "--images"), ("release", "--release")), "sync"
    if name == "round":
        inst = word(p, "instance")
        rname = word(p, "round", need=False)
        rel = word(p, "release", need=False)
        try:
            extra = shlex.split(str(p.get("args") or ""))
        except ValueError as e:
            raise Bad("the harness arguments do not read: %s" % e)
        rels = word(p, "releases", re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*,[A-Za-z0-9][A-Za-z0-9._+-]*$"), need=False)
        if rels and rel:
            raise Bad("releases: two release names, OLD,NEW, and no single release with them")
        return "Round on %s" % inst, ["round", inst] + (["--name", rname] if rname else []) + (["--release", rel] if rel else []) + \
            (["--releases", rels] if rels else []) + flags(p, ("mock", "--mock"), ("force", "--force"), ("pause", "--pause")) + \
            (["--"] + extra if extra else []), "round"
    raise Bad("the page asked for something the kit does not have: %s" % name)


def share_action(name, p):
    from . import share
    if name == "share.init":
        model = word(p, "model", share.NAME)
        port = number(p, "port", 1024, 65535, need=True)
        return "The name %s" % model, ["share", "init", "--model", model, "--port", str(port)] + flags(p, ("force", "--force")), "share"
    if name == "share.server.add":
        n = word(p, "name", share.NAME)
        argv = ["share", "server", "add", n]
        inst = word(p, "instance", need=False)
        if inst:
            argv += ["--instance", inst]
        else:
            url = str(p.get("url") or "").strip()
            if not re.match(r"^(http://)?[A-Za-z0-9.\[\]:_-]{1,200}(/v1)?/?$", url):
                raise Bad("give the server's address, for example http://10.0.0.2:8087")
            argv.append(url)
        key = str(p.get("key") or "").strip()
        if key:                       # into a file the command reads and removes: a key is never on a command line
            if not re.match(r"^[\x21-\x7e]{1,400}$", key):
                raise Bad("that key has characters the kit does not take")
            os.makedirs(share.share_dir(), exist_ok=True)
            path = share.share_dir(".key-%s" % secrets.token_hex(6))
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, key.encode())
            os.close(fd)
            argv += ["--key-file", path]
        model = str(p.get("model") or "").strip()
        if model:
            if not re.match(r"^[\x21-\x7e]{1,200}$", model):
                raise Bad("a model name has no spaces")
            argv += ["--model", model]
        for f in ("prefill", "decode"):
            v = number(p, f, 1, 100000)
            if v:
                argv += ["--" + f, str(v)]
        return "Add the server %s" % n, argv, "share"
    if name == "share.mode":
        n = word(p, "name", share.NAME)
        return "Mode %s" % n, ["share", "mode", n] + flags(p, ("stop_others", "--stop-others"), ("plan", "--plan"), ("mock", "--mock")), \
            None if p.get("plan") else "mode"
    if name == "share.mode.add":
        n = word(p, "name", share.NAME)
        argv = ["share", "mode", "add", n]
        for f in ("instances", "servers"):
            v = p.get(f)
            if isinstance(v, list):
                for w in v:
                    if not share.NAME.match(str(w)):
                        raise Bad("%s: names only" % f)
                argv += ["--" + f, ",".join(str(w) for w in v) or "-"]
        about = " ".join(str(p.get("about") or "").split())
        if about:
            if len(about) > 200 or not re.match(r"^[^\x00-\x1f]*$", about):
                raise Bad("a few words, at most 200 characters")
            argv += ["--about", about]
        return "The mode %s" % n, argv, "share"
    if name == "share.limit":
        n = str(p.get("name") or "")
        if n != "all":
            n = word(p, "name", share.NAME)
        argv = ["share", "limit", n]
        for k in share.LIMIT_KEYS:
            v = p.get(k)
            if v is None:
                continue
            v = 0 if str(v).strip() == "" else number(p, k, 0, share.LIMIT_MAX[k])
            argv += ["--" + k.replace("_", "-"), str(v or 0)]
        return "Limits of %s" % ("everyone" if n == "all" else n), argv, "share"
    if name == "share.mode.remove":
        n = word(p, "name", share.NAME)
        return "Remove the mode %s" % n, ["share", "mode", "remove", n], "share"
    if name == "share.server.check":
        return "Ask the servers", ["share", "server", "check"], None
    if name == "share.config":
        return "The config file", ["share", "config"], None
    if name == "share.server.remove":
        n = word(p, "name", share.NAME)
        return "Remove the server %s" % n, ["share", "server", "remove", n], "share"
    if name in ("share.key.add", "share.key.remove"):
        n = word(p, "name", share.NAME)
        return ("A key for %s" if name == "share.key.add" else "Remove the key of %s") % n, ["share", "key", name.split(".")[2], n], "share"
    if name == "share.pi":
        n = word(p, "name", share.NAME, need=False)
        addr = str(p.get("address") or "").strip()
        if addr and not re.match(r"^[A-Za-z0-9.:_-]{1,200}$", addr):
            raise Bad("give the address as a host name or an IP address")
        return "Pi config%s" % (" of " + n if n else ""), ["share", "pi"] + ([n] if n else []) + (["--address", addr] if addr else []), None
    if name == "share.start":
        return "Start the router", ["share", "start", "--background"], "share"
    if name == "share.stop":
        return "Stop the router", ["share", "stop"], "share"
    if name == "share.check":
        return "Check the router", ["share", "check"], None
    if name == "share.status":
        return "The router", ["share", "status"], None
    raise Bad("the page asked for something the kit does not have: %s" % name)


# ---------------------------------------------------------------- tasks: commands that run, and their output

class Tasks:
    def __init__(self):
        self.lock = threading.Lock()
        self.live = {}                 # id -> (Popen, record)
        self.enders = {}               # id -> the thread that ends a task that was asked to stop
        self.n = 0
        os.makedirs(ui_dir("tasks"), exist_ok=True)
        for p in glob.glob(ui_dir("tasks", "*.json")):       # tasks of a page server that is gone
            rec = read_json(p) or {}
            if rec.get("state") == "running":
                rec.update({"state": "lost", "ended": rec.get("ended") or int(time.time())})
                write_json(p, rec)

    def path(self, tid, ext):
        if not re.match(r"^[0-9]{8}-[0-9]{6}-[0-9]{3}$", tid or ""):
            raise Bad("no such task")
        return ui_dir("tasks", tid + ext)

    def start(self, name, params):
        title, argv, group = action(name, params)
        with self.lock:
            if group:
                for _p, rec in self.live.values():
                    if rec["group"] == group:
                        raise Bad("this is running already: %s. Wait for it to end, or stop it." % rec["title"])
            self.n += 1
            tid = "%s-%03d" % (time.strftime("%Y%m%d-%H%M%S"), self.n % 1000)
            log = open(self.path(tid, ".log"), "wb")
            env = dict(os.environ)
            env.update({"PYTHONUNBUFFERED": "1", "KIT_TASK": tid})      # containers it starts carry this name (core.task_label)
            p = subprocess.Popen([sys.executable, os.path.join(ROOT, "kit")] + argv, stdout=log, stderr=subprocess.STDOUT,
                                 stdin=subprocess.DEVNULL, cwd=ROOT, env=env, start_new_session=True,
                                 preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
            log.close()
            rec = {"id": tid, "action": name, "title": title, "group": group or "", "state": "running", "exit": None,
                   "command": "./kit " + " ".join(shlex.quote(a) for a in argv), "started": int(time.time()), "ended": None, "pid": p.pid}
            write_json(self.path(tid, ".json"), rec)
            self.live[tid] = (p, rec)
        threading.Thread(target=self.wait, args=(tid,), daemon=True).start()
        return rec

    def wait(self, tid):
        p, rec = self.live[tid]
        rc = p.wait()
        ender = self.enders.pop(tid, None)
        if ender:                      # asked to stop: it has ended only when its containers are gone too
            ender.join(60)
        with self.lock:
            rec.update({"exit": rc, "ended": int(time.time()),
                        "state": "stopped" if rec.get("stopping") else "done" if rc == 0 else "failed"})
            write_json(self.path(tid, ".json"), rec)
            del self.live[tid]
        self.prune()

    @staticmethod
    def end(p, tid):
        """End a task and what it started, nothing else: first as Ctrl-C in a terminal would, then the containers
        that carry the task's name (a program that is first in its container does not hear a plain stop), then
        the task's own processes if they are still there."""
        def group(sig):
            try:
                os.killpg(p.pid, sig)
            except OSError:
                pass
        group(signal.SIGINT)
        try:
            p.wait(timeout=6)
        except subprocess.TimeoutExpired:
            pass
        ids = (run([podman(), "ps", "-q", "--filter", "label=strata-a16.task=" + tid], check=False, capture=True) or "").split()
        if ids:
            run([podman(), "stop", "-t", "5"] + ids, check=False, capture=True)
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if p.poll() is not None:
                break
            group(sig)
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    def stop(self, tid):
        with self.lock:
            item = self.live.get(tid)
            if not item:
                raise Bad("this task is not running")
            p, rec = item
            if rec.get("stopping"):
                return dict(rec)
            rec["stopping"] = True
            t = self.enders[tid] = threading.Thread(target=self.end, args=(p, tid), daemon=True)
        t.start()
        return dict(rec)

    def stop_all(self):
        with self.lock:
            items = [(p, rec) for p, rec in self.live.values()]
            for _p, rec in items:
                rec["stopping"] = True
        threads = [threading.Thread(target=self.end, args=(p, rec["id"])) for p, rec in items]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def record(self, tid):
        with self.lock:
            item = self.live.get(tid)
            if item:
                return dict(item[1])
        rec = read_json(self.path(tid, ".json"))
        if not rec:
            raise Bad("no such task")
        return rec

    def read(self, tid, start):
        """The task's record and its output from byte `start`: whole lines while it runs, everything once it ended."""
        rec = self.record(tid)
        text, nxt = "", start
        try:
            with open(self.path(tid, ".log"), "rb") as f:
                f.seek(start)
                data = f.read(256 * 1024)
        except OSError:
            data = b""
        if data:
            more = len(data) == 256 * 1024
            if rec["state"] == "running" or more:
                cut = data.rfind(b"\n")
                if cut >= 0:
                    data = data[:cut + 1]
                elif len(data) < 4096 and not more:
                    data = b""
            text = data.decode("utf-8", "replace")
            nxt = start + len(data)
        return {"task": rec, "text": text, "next": nxt}

    def listing(self, limit=40):
        with self.lock:
            rows = dict((tid, dict(rec)) for tid, (_p, rec) in self.live.items())
        for p in sorted(glob.glob(ui_dir("tasks", "*.json")), reverse=True)[:limit + len(rows)]:
            rec = read_json(p)
            if rec and rec.get("id") not in rows:
                rows[rec["id"]] = rec
        return [rows[k] for k in sorted(rows, reverse=True)][:limit]

    def prune(self, keep=200):
        for p in sorted(glob.glob(ui_dir("tasks", "*.json")), reverse=True)[keep:]:
            for f in (p, p[:-5] + ".log"):
                try:
                    os.remove(f)
                except OSError:
                    pass


# ---------------------------------------------------------------- the web server

class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Page(http.server.BaseHTTPRequestHandler):
    server_version = "strata-a16-kit"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):        # quiet: the tasks keep their own record
        pass

    # --- who may ask
    def host_ok(self):
        if not self.server.loopback:
            return True
        h = re.sub(r":\d+$", "", (self.headers.get("Host") or "").strip()).strip("[]").lower()
        return h in ("127.0.0.1", "localhost", "::1")

    def has_key(self):
        for item in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = item.strip().partition("=")
            if k == self.server.cookie and hmac.compare_digest(v.encode(), self.server.key.encode()):
                return True
        return False

    # --- answers
    def send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def fail(self, code, text):
        self.send(code, {"error": text})

    def gate(self, write):
        """True when the request may go on.  Otherwise the answer is sent already."""
        if not self.host_ok():
            self.fail(403, "this page answers on its own address only")
            return False
        if write and self.headers.get("X-Kit-UI") != "1":
            self.fail(403, "not sent by the kit's page")
            return False
        if not self.has_key():
            self.fail(401, "open the address that ./kit ui printed: it carries the key")
            return False
        return True

    # --- GET
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        srv = self.server
        if url.path in STATIC:
            if not self.host_ok():
                return self.fail(403, "this page answers on its own address only")
            extra = None
            if url.path == "/":
                given = q.get("key", "")
                if given and hmac.compare_digest(given.encode(), srv.key.encode()):
                    extra = {"Set-Cookie": "%s=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000" % (srv.cookie, srv.key)}
                elif not self.has_key():
                    return self.send(401, "<!doctype html><meta charset=utf-8><title>strata-a16-kit</title>"
                                          "<body style='font:16px system-ui;margin:3em;max-width:34em'><h1 style='font-size:20px'>The key is missing</h1>"
                                          "<p>Open the address that <code>./kit ui</code> printed. It ends in <code>?key=…</code>.</p>"
                                          "<p>To see it again, run <code>./kit ui --url</code> on the machine that serves this page.</p>",
                                     "text/html; charset=utf-8")
            name, ctype = STATIC[url.path]
            with open(os.path.join(ROOT, "ui", name), "rb") as f:
                return self.send(200, f.read(), ctype, extra)
        if not url.path.startswith("/api/"):
            return self.fail(404, "nothing here")
        if not self.gate(False):
            return None
        try:
            if url.path == "/api/state":
                return self.send(200, state())
            if url.path == "/api/live":
                return self.send(200, live(srv.tasks))
            if url.path == "/api/share":
                return self.send(200, share_state())
            if url.path == "/api/tune":
                return self.send(200, tune_state(q.get("instance", "")))
            if url.path == "/api/requests":
                from . import speed
                if not NAME.match(q.get("instance", "")):
                    raise Bad("there is no such instance")
                return self.send(200, speed.recent(q["instance"]))
            if url.path == "/api/tasks":
                return self.send(200, srv.tasks.listing())
            m = re.match(r"^/api/task/([0-9-]+)$", url.path)
            if m:
                return self.send(200, srv.tasks.read(m.group(1), max(0, int(q.get("from", "0") or 0))))
            if url.path == "/api/text":
                return self.send(200, round_text(q.get("round", ""), q.get("file", "")))
            if url.path == "/api/download":
                return self.download(q.get("where", ""), q.get("name", ""))
            return self.fail(404, "nothing here")
        except Bad as e:
            return self.fail(400, str(e))
        except Stop as e:
            return self.fail(400, str(e))
        except (BrokenPipeError, ConnectionResetError):
            return None

    do_HEAD = do_GET

    def download(self, where, name):
        folder = {"made": out_dir("sync"), "bundle": out_dir("bundles"), "inbox": inbox()}.get(where)
        if not folder or not TARNAME.match(name or ""):
            raise Bad("no such file")
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            raise Bad("no such file")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(os.path.getsize(path)))
        self.send_header("Content-Disposition", 'attachment; filename="%s"' % name)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, 1 << 20)

    # --- POST, PUT
    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 1 << 20:
            raise Bad("too much was sent")
        try:
            d = json.loads(self.rfile.read(n).decode() or "{}")
        except ValueError:
            raise Bad("not what the page sends")
        if not isinstance(d, dict):
            raise Bad("not what the page sends")
        return d

    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        if not self.gate(True):
            return None
        try:
            if url.path == "/api/run":
                d = self.body_json()
                params = d.get("params") if isinstance(d.get("params"), dict) else {}
                return self.send(200, self.server.tasks.start(str(d.get("action") or ""), params))
            m = re.match(r"^/api/task/([0-9-]+)/stop$", url.path)
            if m:
                self.body_json()
                return self.send(200, self.server.tasks.stop(m.group(1)))
            return self.fail(404, "nothing here")
        except Bad as e:
            return self.fail(400, str(e))
        except Stop as e:
            return self.fail(400, str(e))

    def do_PUT(self):
        """A sync file from the browser into out/sync/inbox."""
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        if not self.gate(True):
            return None
        name = q.get("name", "")
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        if url.path != "/api/upload" or not TARNAME.match(name) or n < 0:
            self.close_connection = True
            return self.fail(400, "the page uploads sync and bundle files only: a .tar, and its .tar.json")
        os.makedirs(inbox(), exist_ok=True)
        if shutil.disk_usage(inbox()).free < n + (1 << 30):
            self.close_connection = True
            return self.fail(400, "not enough room on the disk for this file")
        tmp = inbox(name + ".part")
        left = n
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    b = self.rfile.read(min(left, 1 << 20))
                    if not b:
                        break
                    f.write(b)
                    left -= len(b)
            if left:
                raise Bad("the upload stopped before its end")
            os.replace(tmp, inbox(name))
        except Bad as e:
            self.close_connection = True
            return self.fail(400, str(e))
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        return self.send(200, {"name": name, "bytes": n})


def round_text(rname, fname):
    """A text file of a round's results, the last 400 KB of it."""
    if not NAME.match(rname or "") or not NAME.match(fname or "") or not fname.lower().endswith(TEXT_EXT):
        raise Bad("no such file")
    path = data_dir("rounds", rname, fname)
    if not os.path.isfile(path):
        raise Bad("no such file")
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        f.seek(max(0, size - 400 * 1024))
        return {"name": fname, "bytes": size, "text": f.read().decode("utf-8", "replace")}


# ---------------------------------------------------------------- ./kit ui

def alive(pid):
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as f:
            words = f.read().split(b"\0")
    except (OSError, ValueError, TypeError):
        return False
    return b"ui" in words and any(w.endswith(b"kit") for w in words)


def running():
    info = read_json(ui_dir("server.json"))
    return info if info and alive(info.get("pid")) else None


def address(info):
    host = info["host"]
    shown = host if host not in ("0.0.0.0", "::") else socket.gethostname()
    return "http://%s:%d/?key=%s" % ("[%s]" % shown if ":" in shown else shown, info["port"], the_key())


def tell(info):
    say("the kit's page:  %s" % address(info))
    lo = info["host"] in ("127.0.0.1", "localhost", "::1")
    if lo and role() == "server":
        say("  It answers on this machine only. From your own computer, first:  ssh -L %d:127.0.0.1:%d <this server>"
            % (info["port"], info["port"]))
        say("  then open the address above there.  (Or start it with --host <this server's address>.)")
    if not lo:
        say("  It answers on the network. Whoever has the address above can run the kit's commands here,")
        say("  and the key travels unhidden (plain http). Use it on a network you trust.")


def serve(host, port):
    lo = host in ("127.0.0.1", "localhost", "::1")
    try:
        srv = Server((host, port), Page)
    except OSError as e:
        raise Stop("could not listen on %s:%d (%s). Another port: ./kit ui --port N" % (host, port, e))
    srv.key, srv.cookie, srv.loopback, srv.tasks = the_key(), "kitui_%d" % port, lo, Tasks()
    info = {"pid": os.getpid(), "host": host, "port": port, "started": int(time.time())}
    write_json(ui_dir("server.json"), info)
    tell(info)
    say("  Ctrl-C stops the page and the tasks it started. What the kit serves on the cards keeps running.")

    def off(*_a):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, off)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.tasks.stop_all()
        srv.server_close()
        if (read_json(ui_dir("server.json")) or {}).get("pid") == os.getpid():
            os.remove(ui_dir("server.json"))
        say("the page is stopped")
    return 0


def main(argv):
    ap = argparse.ArgumentParser(prog="kit ui")
    ap.add_argument("--port", type=int, default=int(site("KIT_UI_PORT", "8770")))
    ap.add_argument("--host", default=site("KIT_UI_HOST", "127.0.0.1"), help="default 127.0.0.1: this machine only")
    ap.add_argument("--background", action="store_true", help="start it detached and return")
    ap.add_argument("--stop", action="store_true", help="stop the page that runs in the background")
    ap.add_argument("--url", action="store_true", help="print the address of the running page")
    ap.add_argument("--new-key", action="store_true", help="make a new key: old addresses stop working")
    a = ap.parse_args(argv)
    os.makedirs(ui_dir(), exist_ok=True)
    have = running()
    if a.stop:
        if not have:
            say("no page of the kit runs here")
            return 0
        os.kill(have["pid"], signal.SIGTERM)
        for _ in range(60):
            if not alive(have["pid"]):
                break
            time.sleep(0.5)
        say("stopped the page (process %d)" % have["pid"])
        return 0
    if a.new_key:
        if have:
            raise Stop("the page runs (process %d): stop it first (./kit ui --stop), then make the new key" % have["pid"])
        the_key(new=True)
        say("made a new key")
    if a.url or have:
        if not have:
            say("no page of the kit runs here: ./kit ui starts it")
            return 1
        if not a.url:
            say("the page runs already (process %d)" % have["pid"])
        tell(have)
        return 0
    if not a.background:
        return serve(a.host, a.port)
    log = open(ui_dir("server.log"), "ab")
    p = subprocess.Popen([sys.executable, os.path.join(ROOT, "kit"), "ui", "--host", a.host, "--port", str(a.port)],
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=ROOT, start_new_session=True)
    for _ in range(40):
        time.sleep(0.25)
        info = running()
        if info and info.get("pid") == p.pid:
            tell(info)
            say("  It runs in the background (process %d).  ./kit ui --stop ends it.  Its log: %s" % (p.pid, ui_dir("server.log")))
            return 0
        if p.poll() is not None:
            break
    raise Stop("the page did not start. See %s" % ui_dir("server.log"))
