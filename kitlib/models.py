"""Models: from the published GGUF files to what the engine loads.

A recipe (models/<name>.json) names the source files with their sizes and checksums, the preparation steps with
their exact arguments, and the run config.  The steps are Strata's own tools (terminal/tools) of the release that
will serve the model.  They run in the run image, on the processor only, with no network.  The models folder is
mounted read-only: a step can never change a source file.  Everything that is made goes under the data folder.

In a recipe, {models} and {data} are the two folders as the container sees them, {src.ID} is a source file,
{out.ID} a prepared file, {engine} the engine folder of the recipe's geometry and {instance} the instance name.
"""
import argparse
import json
import os
import re
import shutil
import subprocess

from .core import ROOT, Stop, data_dir, models_dir, need_image, podman, read_json, say, sha256_file, write_json, task_label
from . import build

IN_MODELS, IN_DATA = "/models", "/data"


def recipe_path(name):
    return os.path.join(ROOT, "models", name + ".json")


def names():
    d = os.path.join(ROOT, "models")
    return sorted(n[:-5] for n in os.listdir(d) if n.endswith(".json"))


def load(name):
    r = read_json(recipe_path(name))
    if not r:
        raise Stop("there is no recipe models/%s.json. Recipes: %s" % (name, ", ".join(names()) or "none"))
    for key in ("name", "geometry", "sources", "prepare", "config"):
        if key not in r:
            raise Stop("models/%s.json has no %r" % (name, key))
    return r


_FOUND = {}


def find_in_models(name, size=None):
    """Where a file of this name is under the models folder, as the container sees it: the files need not sit
    where the recipe says.  One file of that name (and of the recipe's size, when it gives one), at most five
    folders deep; None when there is none, or more than one."""
    key = (name, size)
    if key not in _FOUND:
        root, hits = models_dir(), []
        for d, dirs, files in os.walk(root, followlinks=True):
            if d[len(root):].count(os.sep) >= 5:
                dirs[:] = []
            dirs[:] = [x for x in dirs if not x.startswith(".")]
            if name in files:
                p = os.path.join(d, name)
                if size is None or os.path.getsize(p) == size:
                    hits.append(p)
        _FOUND[key] = IN_MODELS + hits[0][len(root):] if len(hits) == 1 else None
    return _FOUND[key]


def source_path(s, p):
    """The container path of a source file: where the recipe says, else where a file of that name is."""
    want = fill(s["path"], p)
    if os.path.exists(on_host(want)):
        return want
    name = os.path.basename(want)      # first a file of the right size; else one of that name, so its size is reported
    return find_in_models(name, s.get("bytes")) or find_in_models(name) or want


def places(r, instance=None):
    """The placeholders of a recipe, as the container sees them."""
    p = {"{models}": IN_MODELS, "{data}": IN_DATA, "{engine}": "/release/engine-" + r["geometry"],
         "{instance}": instance or r["name"], "{name}": r["name"]}
    for s in r["sources"]:
        p["{src.%s}" % s["id"]] = source_path(s, p)
    for s in r["prepare"]:
        p["{out.%s}" % s["id"]] = fill(s["output"], p)
    return p


def fill(text, p):
    for k, v in p.items():
        text = text.replace(k, v)
    return text


def on_host(path):
    """A container path of the models or the data folder, on this machine."""
    if path.startswith(IN_MODELS + "/"):
        return os.path.join(models_dir(), path[len(IN_MODELS) + 1:])
    if path.startswith(IN_DATA + "/"):
        return os.path.join(data_dir(), path[len(IN_DATA) + 1:])
    raise Stop("%s is neither under {models} nor under {data}" % path)


def steps(r):
    p = places(r)
    out = []
    for s in r["prepare"]:
        out.append({"id": s["id"], "tool": s["tool"], "output": fill(s["output"], p), "source": fill(s.get("source", ""), p),
                    "args": [fill(a, p) for a in s.get("args", [])], "python": s.get("python", ""), "after": s.get("after", ""),
                    "done_when": s.get("done_when", ""), "stamp_args": s.get("stamp_args", [])})
    return out


# These two run inside the run image, from the release's terminal/ folder, so that Strata's own stamp functions
# decide: was a prepared file made by a tool version this release still accepts, and from this source file?
CHECK = r'''
import json, sys
from pathlib import Path
from strata_control import prepared_files as P
out = []
for s in json.loads(sys.argv[1]):
    o, tool = Path(s["output"]), s["tool"]
    if not o.exists():
        state = "missing"
    elif tool not in P.CURRENT:
        state = "there"
    elif P.stale(o, tool):
        state = "old: " + P.stale(o, tool)
    elif not P.stamp_path(o).exists():
        state = "there, without a stamp (not made by the kit; taken as it is)"
    elif s["source"] and Path(s["source"]).exists() and P.source_state(o, Path(s["source"]), s["stamp_args"] or None) == "changed":
        state = "made from another source file than the one that is here"
    else:
        state = "current (%s, output version %d)" % (tool, P.version_of(o))
    out.append({"id": s["id"], "tool": tool, "output": s["output"], "state": state})
print(json.dumps(out))
'''

STEP = r'''
import json, os, shutil, subprocess, sys
from pathlib import Path
from strata_control import prepared_files as P
s = json.loads(sys.argv[1])
VERIFIED = bool(s["verified"])
final = Path(s["output"])
part = final.with_name(final.name + ".kit-part")
if part.is_dir():
    shutil.rmtree(str(part))
elif part.exists():
    part.unlink()
part.parent.mkdir(parents=True, exist_ok=True)
OUTPUT, SOURCE = str(part), s["source"]
if s["python"]:
    exec(s["python"])
else:
    args = [a.replace(s["output"], OUTPUT) for a in s["args"]]
    rc = subprocess.call([sys.executable] + args)
    if rc != 0:
        sys.exit("the tool ended with exit code %d" % rc)
if not part.exists():
    sys.exit("the tool wrote nothing to " + OUTPUT)
if s["done_when"] and not (part / s["done_when"]).is_file():
    sys.exit("the tool did not write " + s["done_when"])
if s["after"]:
    exec(s["after"])
if final.is_dir():
    shutil.rmtree(str(final))
elif final.exists():
    final.unlink()
old = P.stamp_path(final)
if old.exists() and not final.exists():
    old.unlink()
os.rename(str(part), str(final))
if s["tool"] in P.CURRENT:
    P.stamp(final, s["tool"], source=P.source_identity(Path(SOURCE), s["stamp_args"] or None) if SOURCE else None)
print("KIT-STEP-OK " + s["id"])
'''


def in_run_image(rdir, code, arg, write=False, quiet=False):
    """Run a piece of Python in the run image with the release, the models (read-only) and the data folder."""
    image = need_image("run")
    for d in (data_dir(), models_dir()):
        os.makedirs(d, exist_ok=True)
    cmd = [podman(), "run", "--rm"] + task_label() + ["--network", "none", "--security-opt", "label=disable", "--entrypoint", "sh",
           "-v", "%s:/release:ro" % rdir, "-v", "%s:%s:ro" % (models_dir(), IN_MODELS),
           "-v", "%s:%s:%s" % (data_dir(), IN_DATA, "rw" if write else "ro"),
           "-e", "PYTHONDONTWRITEBYTECODE=1", "-e", "PYTHONUNBUFFERED=1", "-w", "/release/terminal",
           image, "-c", 'exec python -c "$0" "$1"', code, json.dumps(arg)]
    if quiet:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        return p.returncode, p.stdout, p.stderr
    return subprocess.call(cmd), "", ""


def verified_cache():
    return data_dir("prepared", ".verified.json")


def source_rows(r, verify=False):
    """[(source, host path, state, ok)].  A checksum that was right once is remembered by size and time."""
    p = places(r)
    cache = read_json(verified_cache(), {})
    rows = []
    for s in r["sources"]:
        path = on_host(p["{src.%s}" % s["id"]])
        if not os.path.exists(path):
            if s.get("optional"):
                rows.append((s, path, "not here (optional: %s)" % s["optional"], True))
            else:
                rows.append((s, path, "MISSING", False))
            continue
        st = os.stat(path)
        key = "%s:%d:%d" % (s.get("sha256"), st.st_size, int(st.st_mtime))
        if s.get("bytes") and st.st_size != s["bytes"]:
            rows.append((s, path, "WRONG SIZE: %d bytes here, %d in the recipe" % (st.st_size, s["bytes"]), False))
        elif not s.get("sha256"):
            rows.append((s, path, "there; the recipe pins no checksum (./kit model lock %s)" % r["name"], True))
        elif cache.get(path) == key:
            rows.append((s, path, "ok, checksum was right when last read", True))
        elif verify:
            say("  reading %s (%.1f GB) for its checksum ..." % (os.path.basename(path), st.st_size / 1e9))
            if sha256_file(path) == s["sha256"]:
                cache[path] = key
                os.makedirs(os.path.dirname(verified_cache()), exist_ok=True)
                write_json(verified_cache(), cache)
                rows.append((s, path, "ok, checksum right", True))
            else:
                rows.append((s, path, "WRONG CHECKSUM: this is not the file the recipe names", False))
        else:
            rows.append((s, path, "size right; checksum not read yet (--verify)", True))
    return rows


def absent_steps(r, rows):
    """The ids of the steps that are left out: their source is an optional file that is not here."""
    gone = set(places(r)["{src.%s}" % s["id"]] for s, _p, state, _ok in rows if state.startswith("not here (optional"))
    return set(x["id"] for x in steps(r) if x["source"] and x["source"] in gone)


def check(name, rel=None, verify=False):
    r = load(name)
    rdir = build.need_release(rel, r["geometry"])
    say("model %s on release %s (geometry %s)" % (name, os.path.basename(rdir), r["geometry"]))
    rows = source_rows(r, verify)
    for s, path, state, ok in rows:
        say("  source    %-12s %-58s %s" % (s["id"], os.path.relpath(path, models_dir()), state))
    bad = [s["id"] for s, _, _, ok in rows if not ok]
    rc, out, err = in_run_image(rdir, CHECK, steps(r), quiet=True)
    if rc != 0:
        raise Stop("could not ask the release about the prepared files:\n  " + "\n  ".join(err.strip().splitlines()[-5:]))
    states = json.loads(out.strip().splitlines()[-1])
    todo = []
    absent = absent_steps(r, rows)
    for row in states:
        if row["state"] == "missing" and row["id"] in absent:
            row["state"] = "missing (optional: its source file is not here)"
        say("  prepared  %-12s %-58s %s" % (row["id"], row["output"].replace(IN_DATA, "{data}"), row["state"]))
        if (row["state"] == "missing" or row["state"].startswith(("old", "made from"))) and row["id"] not in absent:
            todo.append(row["id"])
    if bad:
        say("  -> source file(s) not right: %s. Models folder: %s" % (", ".join(bad), models_dir()))
    elif todo:
        say("  -> to do: ./kit model prepare %s   (%s)" % (name, ", ".join(todo)))
    else:
        say("  -> ready: ./kit model config %s, then ./kit serve start %s" % (name, name))
    return bad, todo, r, rdir


def prepare(name, rel=None, force=False, dry=False, verify=True, only=()):
    bad, todo, r, rdir = check(name, rel, verify=verify and not dry)
    need = {}
    for s in r["sources"]:
        need[places(r)["{src.%s}" % s["id"]]] = s
    for o in only:
        if o not in [x["id"] for x in steps(r)]:
            raise Stop("the recipe has no step %s. Steps: %s" % (o, ", ".join(x["id"] for x in steps(r))))
    rows = source_rows(r)
    checked = set(s["id"] for s, _, st, _ in rows if st.startswith("ok"))
    absent = absent_steps(r, rows)
    done = set()
    for s in steps(r):
        redo = force or s["id"] in todo or s["id"] in only or (s["source"] in [x["output"] for x in steps(r) if x["id"] in done])
        if not redo:
            continue
        if s["id"] in absent:
            if s["id"] in only:
                raise Stop("step %s needs a file that is not here: %s" % (s["id"], on_host(s["source"])))
            say("\n== step %s left out: its source file is not here (optional)" % s["id"])
            continue
        src = need.get(s["source"])
        if src and src["id"] in bad:
            raise Stop("step %s needs the source file %s, which is not right. Nothing was run." % (s["id"], src["id"]))
        show = "python -c ..." if s["python"] else "python " + " ".join(s["args"])
        say("\n== step %s (%s)\n   %s\n   -> %s" % (s["id"], s["tool"], show, s["output"]))
        done.add(s["id"])
        if dry:
            continue
        s["verified"] = bool(src) and src["id"] in checked      # this step's own source file had the recipe's checksum
        rc, _, _ = in_run_image(rdir, STEP, s, write=True)
        if rc != 0:
            raise Stop("step %s failed. Nothing after it was run, and nothing half made is left in place of a good file." % s["id"])
    if dry:
        say("\n(dry run: nothing was run)")
    elif done:
        say("")
        check(name, rel)
    return 0


def lock(name):
    """Write the sizes and checksums of the source files that are on this machine into the recipe."""
    r = load(name)
    p = places(r)
    for s in r["sources"]:
        path = on_host(p["{src.%s}" % s["id"]])
        if not os.path.exists(path):
            raise Stop("%s is not here: %s" % (s["id"], path))
        say("reading %s (%.1f GB)" % (os.path.basename(path), os.path.getsize(path) / 1e9))
        size, digest = os.path.getsize(path), sha256_file(path)
        if s.get("sha256") and s["sha256"] != digest:
            say("  NOTE: the recipe named another file (%s...). It now records the one that is here (%s...)." % (s["sha256"][:12], digest[:12]))
        s["bytes"], s["sha256"] = size, digest
    write_json(recipe_path(name), r)
    say("models/%s.json now pins %d file(s). Look at git diff, then commit it." % (name, len(r["sources"])))


def config_path(instance):
    return data_dir("configs", instance + ".json")


def instances():
    """The names of the run configs.  Strata's server keeps the chat page's settings beside a config, also as .json."""
    folder = data_dir("configs")
    return sorted(f[:-5] for f in (os.listdir(folder) if os.path.isdir(folder) else [])
                  if f.endswith(".json") and not f.endswith((".kit.json", ".shared-settings.json")))


def set_arg(args, flag, value):
    """Give a flag of the engine's argument list another value; add the flag when it is not there."""
    if flag in args and args.index(flag) + 1 < len(args):
        args[args.index(flag) + 1] = value
    else:
        args += [flag, value]


def apply_variant(c, v):
    """A variant's changes on a config: keys dropped and set, flags given their values, the env replaced."""
    for key in v.get("drop", []):
        c.pop(key, None)
    c.update(v.get("set", {}))
    for flag, value in sorted(v.get("args", {}).items()):
        set_arg(c["args"], flag, value)
    if "env" in v:
        c["env"] = dict(v["env"])
    return c


def cut_arg(args, flag):
    """Take a flag and its value out of an argument list; returns the value (None when it was not there)."""
    if flag not in args:
        return None
    i = args.index(flag)
    value = args[i + 1] if i + 1 < len(args) else None
    del args[i:i + 2]
    return value


def card_groups(gpus, sizes):
    """--gpus for a layout: the groups parted by "+", for example 3+0,1,2.  Default: the cards from 0 up, in order."""
    if not gpus:
        out, n = [], 0
        for size in sizes:
            out.append(list(range(n, n + size)))
            n += size
        return out
    if not re.match(r"[0-9]+([,+][0-9]+)*\Z", gpus):
        raise Stop("--gpus takes card numbers, for example %s, or auto: not %r" % (card_text(card_groups(None, sizes)), gpus))
    groups = [[int(x) for x in part.split(",")] for part in gpus.split("+")]
    flat = [g for grp in groups for g in grp]
    if [len(g) for g in groups] != list(sizes) or len(set(flat)) != len(flat):
        raise Stop("this wants %s, each card once: for example --gpus %s, or --gpus auto" % (
            "%d card(s)" % sizes[0] if len(sizes) == 1 else "groups of %s card(s), parted by +" % " and ".join(str(x) for x in sizes),
            card_text(card_groups(None, sizes))))
    return groups


def card_text(groups):
    """The groups as --gpus takes them: 0,1,2 for one engine, 3+0,1,2 for a router."""
    return "+".join(",".join(str(c) for c in g) for g in groups)


def context_tokens(text):
    """A context as a person writes it: 131072, 128k or 1m."""
    m = re.match(r"([0-9]+)([kKmM]?)\Z", str(text).strip())
    n = int(m.group(1)) * {"": 1, "k": 1024, "m": 1024 * 1024}[m.group(2).lower()] if m else 0
    if not 8192 <= n <= 1048576:
        raise Stop("--context takes 8k to 1m (tokens for each request), for example 128k: not %r" % text)
    return n


def context_text(n):
    n = int(n or 0)
    return "%dM" % (n >> 20) if n and n % (1 << 20) == 0 else "%dK" % (n >> 10) if n and n % 1024 == 0 else str(n or "?")


def set_size(c, context=None, parallel=None):
    """Give a config another context for each request, or another number of requests at once (in each engine)."""
    if context:
        set_arg(c["args"], "--max-context", str(context_tokens(context)))
    if parallel is not None:
        if not 1 <= int(parallel) <= 64:
            raise Stop("--parallel takes 1 to 64, not %s" % parallel)
        c["parallel"] = int(parallel)


def size_of(c):
    """(context of a request, requests at once in each engine)"""
    args = c.get("args") or []
    i = args.index("--max-context") + 1 if "--max-context" in args else len(args)
    return int(args[i]) if i < len(args) and str(args[i]).isdigit() else 0, int(c.get("parallel") or 1)


def size_note(r, c, first=None):
    """What the conversations take on the cards of one engine, next to the recipe's own setting."""
    m = r.get("request_memory")
    if not m:
        return ""
    gib = lambda s: (s[0] * m["bytes_per_token"] + m["bytes_fixed"]) * s[1] / float(1 << 30)      # noqa: E731
    now, was = size_of(c), size_of(first) if first else size_of(c)
    text = "the conversations take up to %.1f GiB of card memory in each engine (%d x %s)" % (gib(now), now[1], context_text(now[0]))
    if gib(now) > gib(was) + 0.05:
        text += (", %.1f GiB more than the recipe's %d x %s. If that does not fit, the engine runs fewer requests at once or keeps "
                 "experts in system memory, which is slower; the start says so" % (gib(now) - gib(was), was[1], context_text(was[0])))
    return text


def engine_cards(c):
    """The cards of each engine of a config, as the container counts them: [[0, 1, 2]], or [[3], [0, 1, 2]] for a router."""
    reps = c.get("replicas")
    if isinstance(reps, list) and reps and all(isinstance(e, dict) and isinstance(e.get("gpus"), list) for e in reps):
        return [list(e["gpus"]) for e in reps]
    g = c.get("gpu")
    return [list(g) if isinstance(g, list) else [int(g or 0)]]


def asked_cards(c, kit):
    """What --gpus would say for this instance: "auto", or the host's cards, for example 3+0,1,2."""
    host, engines = kit.get("host_gpus"), engine_cards(c)
    if host == "auto":
        return "auto"
    host = host or list(range(sum(len(e) for e in engines)))
    return card_text([[host[i] if i < len(host) else i for i in e] for e in engines])


def set_cards(c, kit, gpus):
    """Give a config and its .kit.json other cards (not written to disk here).  auto: free ones, chosen at each start."""
    groups = card_groups(None if gpus == "auto" else gpus, [len(e) for e in engine_cards(c)])
    host = sorted(g for grp in groups for g in grp)
    kit["host_gpus"] = "auto" if gpus == "auto" else host
    if len(groups) > 1:
        for e, grp in zip(c["replicas"], groups):
            e["gpus"] = [host.index(g) for g in grp]


def router_config(r, layout_name, instance, gpus):
    """One config with Strata's own replicas (serve/replicas.py): one engine per group of cards behind one port.
    What the engines share stays in the config; what differs goes into each replica's entry (its "env" is laid over
    the config's, its "args" are added).  Returns (config, the host's cards)."""
    lay = r["layouts"][layout_name]
    parts = [r["variants"][n] for n in lay["replicas"]]
    groups = card_groups(gpus, [int(v["cards"]) for v in parts])
    host = sorted(g for grp in groups for g in grp)          # inside the container the cards count from 0, in this order
    base = json.loads(fill(json.dumps(r["config"]), places(r, instance)))
    each = [apply_variant(json.loads(json.dumps(base)), v) for v in parts]
    c = each[0]
    for key in ("parallel",):
        if len(set(json.dumps(e.get(key)) for e in each)) != 1:
            raise Stop("the variants of layout %s differ in %r: one port has one value" % (layout_name, key))
    for flag, value in sorted(lay.get("args", {}).items()):
        for e in each:
            set_arg(e["args"], flag, value)
    for key in lay.get("drop_env", []):       # a variant's switch that belongs to its own context or layers
        for e in each:
            e.get("env", {}).pop(key, None)
    ctx = set(e["args"][e["args"].index("--max-context") + 1] for e in each)
    if len(ctx) != 1:
        raise Stop("the variants of layout %s have different contexts (%s). One port has one context limit: give the "
                   "layout its own \"args\": {\"--max-context\": ...}" % (layout_name, ", ".join(sorted(ctx))))
    common = dict(kv for kv in each[0].get("env", {}).items() if all(e.get("env", {}).get(kv[0]) == kv[1] for e in each))
    entries = []
    for i, (e, grp) in enumerate(zip(each, groups)):
        cache = cut_arg(e["args"], "--expert-cache")
        words = cut_arg(e["args"], "--mtp-draft-vocab")
        cut_arg(e["args"], "--expert-profile-save")
        entry = {"gpus": [host.index(g) for g in grp],
                 "args": (["--expert-cache", cache] if cache else []) + (["--mtp-draft-vocab", words] if words else []) +
                         ["--expert-profile-save", "%s/profiles/%s-r%d-measured.bin" % (IN_DATA, instance, i)]}
        own = dict(kv for kv in e.get("env", {}).items() if kv[0] not in common)
        if own:
            entry["env"] = own
        entries.append(entry)
    c["args"] = each[0]["args"]
    for e in each[1:]:
        if e["args"] != c["args"]:
            raise Stop("the variants of layout %s differ in more than their experts cache and draft words: the kit cannot put them behind one port" % layout_name)
    c["env"] = common
    c["layer_split"] = "auto"                 # every engine divides the layers over its own cards
    c["gpu"] = list(range(len(host)))
    c["replicas"] = entries
    c["port"] = base.get("port")              # the router answers on the recipe's main port, whatever its variants say
    c.update(lay.get("set", {}))
    return c, host, groups


def config(name, instance=None, force=False, variant=None, gpus=None, port=None, layout=None, context=None, parallel=None):
    """Write the run config of an instance from the recipe.  It is yours to edit afterwards.  gpus: the host's cards;
    nothing or auto: the instance takes free cards each time it starts."""
    from .core import release_name
    gpus = None if gpus in (None, "", "auto") else gpus
    r = load(name)
    variants = r.get("variants") or {}
    layouts = r.get("layouts") or {}
    if layout and variant:
        raise Stop("give --variant (one engine) or --layout (several engines behind one port), not both")
    if layout:
        if layout not in layouts:
            raise Stop("the recipe has no layout %s. Layouts: %s" % (layout, ", ".join(layouts) or "none"))
        instance = instance or "%s-%s" % (name, layout.replace("+", "-"))
    else:
        variant = variant or r.get("default_variant")
        variant = (r.get("renamed") or {}).get(variant, variant)
        if variants and variant not in variants:
            raise Stop("the recipe has no variant %s. Variants: %s" % (variant, ", ".join(variants)))
        instance = instance or (name if not variants or variant == r.get("default_variant") else "%s-%s" % (name, variant))
    path = config_path(instance)
    if os.path.exists(path) and not force:
        raise Stop("%s is there already and may hold your changes. --force writes the recipe's config over it." % path)
    if layout:
        c, host_gpus, groups = router_config(r, layout, instance, gpus)
        about = layouts[layout].get("about")
        what = "layout %s (router): engines on %s" % (layout, "host cards " + " | ".join(",".join(str(g) for g in grp) for grp in groups) if gpus
                                                      else "%d free cards, chosen when it starts" % len(host_gpus))
    else:
        v = variants.get(variant, {})
        cards = int(v.get("cards") or len(r["config"].get("gpu") or [0]))
        host_gpus = sorted(card_groups(gpus, [cards])[0])
        c = apply_variant(json.loads(fill(json.dumps(r["config"]), places(r, instance))), v)
        c["gpu"] = list(range(cards))            # inside the container the cards count from 0
        about = v.get("about")
        what = "%s on %s" % (variant or "config", "host card(s) " + ",".join(str(g) for g in host_gpus) if gpus
                             else "%d free card(s), chosen when it starts" % cards)
    if port:
        c["port"] = int(port)
    first = json.loads(json.dumps(c))
    set_size(c, context, parallel)
    for d in ("configs", "logs", "profiles"):
        os.makedirs(data_dir(d), exist_ok=True)
    rel = release_name()                     # (asked before anything is written)
    write_json(path, c)
    write_json(path[:-5] + ".kit.json", {"recipe": name, "variant": variant or "", "layout": layout or "", "geometry": r["geometry"],
                                        "release": rel, "host_gpus": host_gpus if gpus else "auto", "restart": "no"})
    say("wrote %s\n      %s" % (path, path[:-5] + ".kit.json"))
    say("  %s, %s request(s) at once%s, context %s for each, port %s, release %s" % (
        what, size_of(c)[1], " in each engine" if layout else "", context_text(size_of(c)[0]), c.get("port"), release_name()))
    note = size_note(r, c, first)
    if note:
        say("  " + note[0].upper() + note[1:] + ".")
    if about:
        say("  The recipe's %s: %s" % ("layout " + layout if layout else variant, about))
    say("See what would start: ./kit serve plan %s      Start it: ./kit serve start %s" % (instance, instance))


def switches(instances, every=False, dry=False):
    """Give configs that exist already the recipe's switches (the "env" of their variant or layout), for after the
    recipe changed.  Nothing else in them is touched: ports, hosts, keys, arguments and
    switches the recipe does not name stay."""
    folder = data_dir("configs")
    have = sorted(f[:-9] for f in (os.listdir(folder) if os.path.isdir(folder) else []) if f.endswith(".kit.json"))
    if not every and not instances:
        raise Stop("name the instances, or give --all. Instances here: %s" % (", ".join(have) or "none"))
    changed = []
    for inst in (have if every else instances):
        path = config_path(inst)
        c, kit = read_json(path), read_json(path[:-5] + ".kit.json")
        if not c or not kit:
            raise Stop("there is no instance %s. Instances here: %s" % (inst, ", ".join(have) or "none"))
        r = load(kit["recipe"])
        if kit.get("layout"):
            want = router_config(r, kit["layout"], inst, None)[0]
        else:
            v = (r.get("renamed") or {}).get(kit.get("variant"), kit.get("variant"))
            if v and v not in (r.get("variants") or {}):
                say("%s: left as it is, its variant %s is not in the recipe any more" % (inst, v))
                continue
            want = apply_variant(json.loads(fill(json.dumps(r["config"]), places(r, inst))), (r.get("variants") or {}).get(v, {}))
        # one engine: the config's own env.  A router: each engine's env is its entry's laid over the config's.
        mine, theirs = c.get("replicas") or [], want.get("replicas") or []
        if len(mine) != len(theirs):
            say("%s: left as it is, it has %d engine(s) behind its port and the recipe's layout has %d" % (inst, len(mine) or 1, len(theirs) or 1))
            continue
        lines = []
        for i, (m, t) in enumerate(zip(mine, theirs) if mine else [(c, want)]):
            now = dict(c.get("env") or {}, **(m.get("env") or {}))
            for k, value in sorted(dict(want.get("env") or {}, **(t.get("env") or {})).items()):
                if now.get(k) != value:
                    m.setdefault("env", {})[k] = value
                    lines.append("    %s%s=%s   (was %s)" % ("engine %d: " % i if mine else "", k, value, now.get(k, "not set")))
        if not lines:
            say("%s: has the recipe's switches already" % inst)
            continue
        say("%s (%s): %s" % (inst, kit.get("layout") and "layout " + kit["layout"] or kit.get("variant") or "config",
                             "would change" if dry else "changed"))
        for line in lines:
            say(line)
        if not dry:
            shutil.copy2(path, path[:-5] + ".before-switches")
            write_json(path, c)
            changed.append(inst)
    if changed:
        say("The configs as they were: %s" % " ".join(config_path(i)[:-5] + ".before-switches" for i in changed))
        say("An instance that runs keeps its old switches until it is started again:")
        for i in changed:
            say("  ./kit serve start %s --replace" % i)


def main(argv):
    ap = argparse.ArgumentParser(prog="kit model")
    sub = ap.add_subparsers(dest="what")
    sub.add_parser("list")
    for w in ("check", "prepare", "lock", "config"):
        p = sub.add_parser(w)
        p.add_argument("name")
        if w in ("check", "prepare"):
            p.add_argument("--release")
        if w == "check":
            p.add_argument("--verify", action="store_true", help="read every source file and compare its checksum")
        if w == "prepare":
            p.add_argument("--force", action="store_true", help="run every step again")
            p.add_argument("--step", action="append", default=[], metavar="ID", help="run this step again, and the steps that read what it makes")
            p.add_argument("--dry-run", action="store_true", help="print the steps, run nothing")
            p.add_argument("--no-verify", action="store_true", help="do not read the source files for their checksums")
        if w == "config":
            p.add_argument("--instance", help="the name of the config and of its container")
            p.add_argument("--variant", help="one engine: one of the recipe's variants (./kit model list shows them)")
            p.add_argument("--layout", help="router: several engines behind one port, one of the recipe's layouts")
            p.add_argument("--gpus", help="auto (default): free cards, chosen each time it starts. Or the host's cards: 1,2,3 "
                                          "for a variant; for a layout the groups parted by +, for example 3+0,1,2")
            p.add_argument("--context", help="tokens for each request, 8k to 1m, for example 128k (default: the recipe's)")
            p.add_argument("--parallel", type=int, help="requests at once; for a layout in each engine (default: the recipe's)")
            p.add_argument("--port", type=int)
            p.add_argument("--force", action="store_true")
    p = sub.add_parser("switches", help="give configs that exist already the recipe's present switches")
    p.add_argument("instances", nargs="*")
    p.add_argument("--all", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="show the changes, write nothing")
    a = ap.parse_args(argv)
    if a.what == "switches":
        switches(a.instances, a.all, a.dry_run)
    elif a.what == "check":
        check(a.name, a.release, a.verify)
    elif a.what == "prepare":
        prepare(a.name, a.release, a.force, a.dry_run, not a.no_verify, tuple(a.step))
    elif a.what == "lock":
        lock(a.name)
    elif a.what == "config":
        config(a.name, a.instance, a.force, a.variant, a.gpus, a.port, a.layout, a.context, a.parallel)
    else:
        for n in names():
            r = load(n)
            say("%-34s %-11s %s" % (n, r["geometry"], r.get("about", "")))
            for vn, v in (r.get("variants") or {}).items():
                say("    --variant %-9s %s" % (vn, v.get("about", "")))
            for ln, lay in (r.get("layouts") or {}).items():
                say("    --layout  %-9s %s" % (ln, lay.get("about", "")))
    return 0
