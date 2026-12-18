"""The engine settings of an instance: show them, change them, go back to the recipe's.

    ./kit tune <instance>                       every setting: now, the recipe's, what was measured
    ./kit tune <instance> spec=4 coupled=on     change settings (they count from the next start)
    ./kit tune <instance> spec=recipe           back to what the recipe has;  spec=default: the engine's own choice
    ./kit tune <instance> --recipe              every setting back to the recipe's
    ./kit tune --list                           what each setting does

kitlib/tuning.json holds the settings: where each one goes in Strata's run config, which values it takes, what it
needs and what was measured on the A16 cards.  Any other switch of the engine can be given by its own name
(STRATA_...=value, --flag=value); the kit then checks only that the release knows the name.
"""
import argparse
import hashlib
import json
import os
import re
import shutil

from .core import ROOT, Stop, data_dir, read_json, release_name, say, write_json

_REG = {}
WORDS = {"on": "1", "yes": "1", "true": "1", "off": "0", "no": "0", "false": "0"}
OWN_ENV = re.compile(r"STRATA_[A-Z0-9_]{1,60}\Z")
OWN_FLAG = re.compile(r"--[a-z][a-z0-9-]{1,50}\Z")
OWN_VALUE = re.compile(r"[A-Za-z0-9_.,:/+-]{0,120}\Z")
# what the kit or Strata's server sets from the config itself: the model's files, the cards, the sizes
NOT_HERE = {"--pack", "--native", "--native-dense-gguf", "--ple-gguf", "--expert-profile", "--expert-profile-save", "--mtp", "--max-context",
            "--batch", "--slots", "--parallel", "--layer-split", "--split-device", "--device", "--serve", "--vision", "--expert-profile-save-every"}


def register():
    if not _REG:
        _REG.update(read_json(os.path.join(ROOT, "kitlib", "tuning.json")) or {})
        if not _REG:
            raise Stop("kitlib/tuning.json is missing or does not read")
        _REG["by"] = dict((s["id"], s) for s in _REG["settings"])
    return _REG


# ---------------------------------------------------------------- one value

def layer_list(text, cards):
    """Layers on each card (12/12/12/4) or Strata's own form, the first layer of each later card (12,24,36)."""
    total = register()["layers"]
    if text == "auto":
        return text
    if re.match(r"[0-9]+(/[0-9]+)+\Z", text):
        each = [int(x) for x in text.split("/")]
        if len(each) != cards or min(each) < 1 or sum(each) != total:
            raise Stop("layers: give %d numbers of 1 or more that add up to %d, for example %s: not %s" % (cards, total, even(cards), text))
        firsts = [sum(each[:i]) for i in range(1, cards)]
    elif re.match(r"[0-9]+(,[0-9]+)*\Z", text):
        firsts = [int(x) for x in text.split(",")]
    else:
        raise Stop("layers takes auto, or the layers on each card, for example %s: not %r" % (even(cards), text))
    if len(firsts) != cards - 1 or firsts != sorted(set(firsts)) or not 0 < firsts[0] or not firsts[-1] < total:
        raise Stop("layers: %s does not divide %d layers over %d cards" % (text, total, cards))
    return ",".join(str(x) for x in firsts)


def even(cards):
    total = register()["layers"]
    return "/".join(str(total // cards + (1 if i < total % cards else 0)) for i in range(cards))


def layers_text(value, cards):
    """12,24,36 -> 12/12/12/4"""
    if not value or not re.match(r"[0-9]+(,[0-9]+)*\Z", str(value)):
        return value
    cuts = [0] + [int(x) for x in str(value).split(",")] + [register()["layers"]]
    return "/".join(str(b - a) for a, b in zip(cuts, cuts[1:])) if len(cuts) == cards + 1 else value


def clean(s, text, cards=1):
    """The value of a setting as the config has it.  None: not set, the engine chooses."""
    v = str(text).strip()
    if v in ("", "default"):
        return None
    if s["type"] == "switch":
        v = WORDS.get(v.lower(), v)
        if v not in ("0", "1"):
            raise Stop("%s takes on or off: not %r" % (s["id"], text))
        return v
    if s["type"] == "layers":
        return layer_list(v, cards)
    if s["type"] == "context":
        from .models import context_tokens
        return str(context_tokens(v))
    if s["type"] == "choice":
        have = [x[0] for x in s["values"]]
        if v not in have and WORDS.get(v.lower()) in have:
            v = WORDS[v.lower()]
        if v not in have:
            raise Stop("%s takes one of %s: not %r" % (s["id"], ", ".join(have), text))
        return v
    if s["type"] in ("int", "num"):
        try:
            n = int(v) if s["type"] == "int" else float(v)
        except ValueError:
            raise Stop("%s takes a number: not %r" % (s["id"], text))
        if not s["min"] <= n <= s["max"]:                        # (nan is not between two numbers either)
            raise Stop("%s takes %s to %s: not %s" % (s["id"], s["min"], s["max"], v))
        return str(n) if s["type"] == "int" else ("%.6f" % n).rstrip("0").rstrip(".")
    if not re.match("(?:%s)\\Z" % s["pattern"], v):
        raise Stop("%s does not take %r. For example: %s" % (s["id"], text, ", ".join(s.get("try", []))))
    return v


def same(s, a, b):
    if a == b:
        return True
    try:
        return s["type"] in ("int", "num") and float(a) == float(b)
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------- where a value stands in a config
#
# One engine: "args", "env" and a few keys of the config.  A router: those are shared by its engines, and each entry of
# "replicas" adds its own "args" (the last one counts) and lays its own "env" over the shared one.

def parts(c):
    """[(number of cards, the engine's own entry or None)], one for each engine."""
    from .models import engine_cards
    reps = c.get("replicas")
    cards = [len(e) for e in engine_cards(c)]
    return list(zip(cards, reps)) if isinstance(reps, list) and len(reps) == len(cards) and reps else [(cards[0], None)]


def lacks(s, c, cards):
    """Why a setting does nothing on an engine with this many cards; "" when it counts."""
    need = s.get("needs") or {}
    if need.get("cards", 1) > cards:
        return "needs an engine on %d or more cards" % need["cards"]
    if need.get("one_card") and cards != 1:
        return "only for an engine on one card"
    if need.get("parallel", 1) > int(c.get("parallel") or 1):
        return "needs %d or more requests at once" % need["parallel"]
    if need.get("arg") and last_arg(c.get("args"), need["arg"]) is None:
        return "only where the config has %s" % need["arg"]
    return ""


def counts_on(s, c):
    """The engines (their numbers) a setting counts for."""
    return [i for i, (cards, _e) in enumerate(parts(c)) if not lacks(s, c, cards)]


def why_not(s, c):
    """Why a setting does nothing in this config; "" when it counts."""
    each = [lacks(s, c, cards) for cards, _e in parts(c)]
    if "" not in each:
        return each[0]
    if s["type"] == "layers" and len(set(cards for cards, _e in parts(c))) > 1:
        return "its engines have different numbers of cards: each divides the layers by itself"
    return ""


def last_arg(args, flag):
    """The value after the last use of a flag; None when it is not there."""
    at = [i for i, a in enumerate(args or []) if a == flag]
    return str(args[at[-1] + 1]) if at and at[-1] + 1 < len(args) else None


def drop_arg(args, flag):
    while flag in (args or []):
        i = args.index(flag)
        del args[i:i + 2]


def get_one(s, c, entry, cards):
    w = s["where"]
    if "env" in w:
        own = (entry or {}).get("env") or {}
        v = own.get(w["env"], (c.get("env") or {}).get(w["env"]))
    elif "arg" in w:
        v = last_arg((entry or {}).get("args"), w["arg"])
        if v is None:
            v = last_arg(c.get("args"), w["arg"])
    elif w["config"] == "mtp":
        v = "off" if c.get("mtp") is False else "on"
    elif w["config"] == "parallel":
        v = int(c.get("parallel") or 1)
    else:
        v = c.get(w["config"])
        if v is None and w["config"] == "layer_split" and cards > 1:
            v = "auto"
    return None if v is None or v == "" else str(v)


def value(s, c, on=None):
    """What a setting is in this config: a text, None (not set), or for a router whose engines differ "a | b".
    on: the engines to look at (default: those the setting counts for)."""
    on = counts_on(s, c) if on is None else on
    each = [get_one(s, c, e, cards) for i, (cards, e) in enumerate(parts(c)) if i in on or not on]
    if all(x == each[0] for x in each):
        return each[0]
    return " | ".join("not set" if x is None else x for x in each)


def put(s, c, v):
    """Give a setting a value in this config (not written to disk here).  None: take it out."""
    w, engines, on = s["where"], parts(c), counts_on(s, c)
    if "config" in w:
        if w["config"] == "mtp":
            if v == "off":
                c["mtp"] = False
            else:
                c.pop("mtp", None)
        elif v is None and w["config"] == "layer_split":
            c["layer_split"] = "auto"
        elif v is None:
            c.pop(w["config"], None)
        else:
            c[w["config"]] = int(v) if s["type"] == "int" else v
        return
    router = engines[0][1] is not None
    own = router and (s.get("per_engine") or len(on) < len(engines))       # only some of its engines: into their entries
    if "env" in w:
        for _cards, e in engines if router else []:
            (e.get("env") or {}).pop(w["env"], None)
        (c.get("env") or {}).pop(w["env"], None)
        if v is not None:
            for d in [engines[i][1] for i in on] if own else [c]:
                d.setdefault("env", {})[w["env"]] = v
        for _cards, e in engines if router else []:
            if e.get("env") == {}:
                del e["env"]
        return
    # (an engine that a setting does not count for keeps what it has: a router of 1 + 3 cards has two experts caches)
    keep = dict((i, get_one(s, c, e, cards)) for i, (cards, e) in enumerate(engines)) if own else {}
    for _cards, e in engines if router else []:
        drop_arg(e.get("args"), w["arg"])
    drop_arg(c["args"], w["arg"])
    if own:
        for i, (_cards, e) in enumerate(engines):
            x = v if i in on else keep[i]
            if x is not None:
                e.setdefault("args", []).extend([w["arg"], x])
    elif v is not None:
        c["args"] += [w["arg"], v]
    if v is not None and w.get("also") in c:                                # (Strata's server reads this key too)
        c[w["also"]] = int(v)


def own_values(c):
    """What is set in this config and is not one of the kit's settings: {name: value}."""
    known = set(s["where"].get("env") for s in register()["settings"])
    out = {}
    for d in [c] + [e for _n, e in parts(c) if e]:
        for k, v in (d.get("env") or {}).items():
            if k.startswith("STRATA_") and k not in known:
                out[k] = str(v)
    flags = set(s["where"].get("arg") for s in register()["settings"]) | NOT_HERE
    for d in [c] + [e for _n, e in parts(c) if e]:
        args = d.get("args") or []
        for i, a in enumerate(args):
            if str(a).startswith("--") and a not in flags:
                nxt = str(args[i + 1]) if i + 1 < len(args) else "--"
                out[a] = "" if nxt.startswith("--") else nxt
    return out


def put_own(c, name, v):
    """A switch by its own name, for every engine.  None: take it out."""
    entries = [e for _n, e in parts(c) if e]
    if name.startswith("--"):
        for d in [c] + entries:
            args = d.get("args") or []
            while name in args:
                i = args.index(name)
                del args[i:i + (1 if i + 1 >= len(args) or str(args[i + 1]).startswith("--") else 2)]
        if v is not None:
            c["args"] += [name] + ([v] if v else [])
        return
    for d in [c] + entries:
        (d.get("env") or {}).pop(name, None)
    if v is not None:
        c.setdefault("env", {})[name] = v


# ---------------------------------------------------------------- an instance

def recipe_config(name, kit):
    """The config the recipe gives this instance; None when the kit did not write it."""
    from . import models
    if not kit or not kit.get("recipe") or kit["recipe"] not in models.names():
        return None
    r = models.load(kit["recipe"])
    if kit.get("layout"):
        if kit["layout"] not in (r.get("layouts") or {}):
            return None
        return models.router_config(r, kit["layout"], name, None)[0]
    v = (r.get("renamed") or {}).get(kit.get("variant"), kit.get("variant"))
    if v and v not in (r.get("variants") or {}):
        return None
    return models.apply_variant(json.loads(models.fill(json.dumps(r["config"]), models.places(r, name))), (r.get("variants") or {}).get(v, {}))


def known_names(rel):
    """The engine's switches the release knows, from Strata's own register of them."""
    from . import build
    d = read_json(os.path.join(build.release_dir(rel), "terminal", "data", "settings-register.json")) or {}
    return set(x.get("name") for x in d.get("settings") or [])


def in_engine(c, rel, flag):
    """Does the engine program hold this flag as text?  None: the program is not here."""
    from . import build
    exe = str(c.get("exe") or "")
    p = os.path.join(build.release_dir(rel), exe[len("/release/"):]) if exe.startswith("/release/") else ""
    if not p or not os.path.isfile(p):
        return None
    with open(p, "rb") as f:
        return flag.encode() + b"\0" in f.read()


def change(c, words, want=None, rel="", force=False):
    """Apply "name=value" words to a config, one after the other.  want: the recipe's config.  Returns the lines that say
    what changed.  Nothing is written to disk here, so a word that is refused leaves the instance as it was."""
    reg, lines = register(), []
    cards = max(n for n, _e in parts(c))
    for w in words:
        name, eq, text = w.partition("=")
        name = name.strip()
        if not eq:
            raise Stop("%r: give name=value. The names: ./kit tune --list" % w)
        s = reg["by"].get(name) or next((x for x in reg["settings"] if name in (x["where"].get("env"), x["where"].get("arg"))), None)
        if s:
            why = why_not(s, c)
            if text == "recipe":
                if want is None:
                    raise Stop("this instance has no recipe the kit knows: give %s a value" % name)
                v = value(s, want)
                if v and " | " in v:
                    raise Stop("the recipe gives the engines of this router different values of %s" % name)
            else:
                v = clean(s, text, cards)
                if v is None and s.get("required"):
                    raise Stop("%s needs a value (%s), or recipe for the recipe's" % (s["id"], ", ".join(s.get("try", []))))
                if why and v is not None and not force:
                    raise Stop("%s does nothing here: %s" % (s["id"], why))
            was = value(s, c)
            if not same(s, was, v):
                put(s, c, v)
                lines.append("%s: %s -> %s" % (s["id"], show(s, was, cards), show(s, v, cards)))
            continue
        if not (OWN_ENV.match(name) or OWN_FLAG.match(name)):
            raise Stop("there is no setting %r. The names: ./kit tune --list. Any other switch goes by its own name: STRATA_...=value or --flag=value" % name)
        if name in NOT_HERE:
            raise Stop("%s comes from the config itself (its files, cards and sizes): not a setting to change here" % name)
        if not OWN_VALUE.match(text):
            raise Stop("%s: %r holds characters the kit does not pass on" % (name, text))
        if name in reg["refused"] and text not in ("", "0", "default", "recipe"):
            raise Stop("%s is refused: %s" % (name, reg["refused"][name]))
        if text == "recipe":
            text = own_values(want or {"args": [], "env": {}}).get(name, "default")
        elif text != "default" and rel and not force:
            names = known_names(rel)
            if name.startswith("STRATA_") and names and name not in names:
                raise Stop("release %s knows no switch %s (--force sets it all the same)" % (rel, name))
            if name.startswith("--") and in_engine(c, rel, name) is False:
                raise Stop("the engine of release %s knows no %s (--force sets it all the same)" % (rel, name))
        v, was = None if text == "default" else text, own_values(c).get(name)
        if was != v:
            put_own(c, name, v)
            lines.append("%s: %s -> %s" % (name, show(None, was, cards), show(None, v, cards)))
    return lines


def show(s, v, cards=1):
    """A value as a person reads it."""
    if v is None:
        return "not set" + (" (%s)" % s["default"] if s else "")
    if not s:
        return v or "on"
    if s["type"] == "layers":
        return layers_text(v, cards)
    if s["type"] == "context":
        from .models import context_text
        return context_text(v)
    if s["type"] == "switch":
        return " | ".join({"1": "on", "0": "off"}.get(x, x) for x in v.split(" | "))
    return dict((a, b) for a, b in s.get("values", [])).get(v, v)


def differs(c, want):
    """[(id or own name, value now, the recipe's value)] of everything that is not as the recipe has it."""
    if want is None:
        return []
    out = []
    for s in register()["settings"]:
        on = counts_on(s, c) or counts_on(s, want)                  # (two configs are compared on the same engines)
        a, b = value(s, c, on), value(s, want, on)
        if not same(s, a, b) and (counts_on(s, c) or "config" not in s["where"]):
            out.append((s["id"], a, b))
    mine, theirs = own_values(c), own_values(want)
    for k in sorted(set(mine) | set(theirs)):
        if mine.get(k) != theirs.get(k):
            out.append((k, mine.get(k), theirs.get(k)))
    return out


def short_changes(c, want):
    """The same as short texts for a table: ["spec 4", "coupled on"]."""
    reg, cards = register(), max(n for n, _e in parts(c))
    out = []
    for name, now, _was in differs(c, want):
        s = reg["by"].get(name)
        out.append("%s %s" % (name.replace("STRATA_", ""), "not set" if now is None else show(s, now, cards)))
    return out


def words_for(c, want):
    """The name=value words that make the recipe's config into this one."""
    reg = register()
    return ["%s=%s" % (n, "default" if now is None else now) for n, now, _w in differs(c, want)
            if not (n in reg["by"] and now and " | " in now)]


def rows(c, want):
    """Every setting for this config, as the page and the command show it."""
    out, cards = [], max(n for n, _e in parts(c))
    for s in register()["settings"]:
        on = counts_on(s, c)
        now, theirs = value(s, c, on), value(s, want, on) if want else None
        out.append({"id": s["id"], "now": now, "recipe": theirs, "changed": bool(want) and not same(s, now, theirs), "off": why_not(s, c),
                    "shown": show(s, now, cards), "recipe_shown": show(s, theirs, cards),
                    "engines": counts_on(s, c) if len(parts(c)) > 1 else []})
    return out


def digest(c):
    """What of a config the engine's speed hangs on, as a short text: two configs with the same one run alike."""
    d = dict((k, c.get(k)) for k in ("args", "env", "layer_split", "mtp", "parallel", "replicas", "vram_reserve_mib"))
    if c.get("drafting"):            # (only when set: the configs from before keep their digest)
        d["drafting"] = c["drafting"]
    return hashlib.sha256(json.dumps(d, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def save(name, c):
    from .models import config_path
    path = config_path(name)
    shutil.copy2(path, path[:-5] + ".before-tune")
    write_json(path, c)


def tell(name, every=False):
    from .serve import instance
    c, kit = instance(name)
    want, reg = recipe_config(name, kit), register()
    now = dict((r["id"], r) for r in rows(c, want))
    say("%s: the engine's settings. * is not as the recipe has it." % name)
    for g in reg["groups"]:
        mine = [s for s in reg["settings"] if s["group"] == g["id"] and (every or not now[s["id"]]["off"])]
        if mine:
            say("\n%s" % g["name"])
        for s in mine:
            r = now[s["id"]]
            say(" %s %-19s %-26s %s%s" % ("*" if r["changed"] else " ", s["id"], r["shown"],
                                         "recipe: %s.  " % r["recipe_shown"] if r["changed"] else "", s["name"]))
            if r["off"]:
                say("   %-19s does nothing here: %s" % ("", r["off"]))
    own = own_values(c)
    if own:
        say("\nOther switches in the config\n   %s" % "\n   ".join(k + ("=" + v if v else "") for k, v in sorted(own.items())))
    say("\nChange one:  ./kit tune %s spec=4      What they do:  ./kit tune --list" % name)
    return 0


def listing():
    reg = register()
    for g in reg["groups"]:
        say("\n%s\n  %s" % (g["name"], g["about"]))
        for s in [x for x in reg["settings"] if x["group"] == g["id"]]:
            takes = ("on, off" if s["type"] == "switch" else ", ".join(x[0] for x in s["values"]) if s["type"] == "choice" else
                     "auto or layers a card" if s["type"] == "layers" else "8k to 1m" if s["type"] == "context" else "%s to %s" % (s["min"], s["max"]) if "min" in s else ", ".join(s["try"]))
            say("\n  %s   %s" % (s["id"], s["name"]))
            say("    %s" % s["what"])
            say("    Takes: %s.  Not set: %s.  In the config: %s" % (takes, s["default"], s["where"].get("env") or s["where"].get("arg") or s["where"]["config"]))
            say("    A16: %s" % s["a16"])
    return 0


def tune(name, words, recipe=False, dry=False, force=False):
    from .serve import container, instance
    c, kit = instance(name)
    want = recipe_config(name, kit)
    if recipe:
        if want is None:
            raise Stop("%s has no recipe the kit knows" % name)
        words = ["%s=recipe" % n for n, _a, _b in differs(c, want)] + list(words)
    lines = change(c, words, want, kit.get("release") or part_release(), force)
    if not lines:
        say("%s: nothing to change, it is set like that already" % name)
        return 0
    say("%s: %s" % (name, "would change" if dry else "changed"))
    for line in lines:
        say("  " + line)
    if dry:
        return 0
    save(name, c)
    say("The config as it was: %s" % data_dir("configs", name + ".before-tune"))
    have = container(name)
    if have and have["status"] == "running":
        say("It runs, with its old settings until it is started again: ./kit serve start %s --replace" % name)
    else:
        say("They count from the next start: ./kit serve start %s" % name)
    return 0


def part_release():
    try:
        return release_name()
    except Stop:
        return ""


def main(argv):
    ap = argparse.ArgumentParser(prog="kit tune", description="Show or change the engine's settings of an instance.")
    ap.add_argument("instance", nargs="?")
    ap.add_argument("settings", nargs="*", metavar="name=value", help="value: what ./kit tune --list says, or recipe, or default")
    ap.add_argument("--list", action="store_true", help="what each setting does, and what was measured")
    ap.add_argument("--all", action="store_true", help="show the settings that do nothing for this instance too")
    ap.add_argument("--recipe", action="store_true", help="give every setting the recipe's value again")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="also a switch the release does not know, or one that does nothing here")
    own = []
    if "--" in argv:                                                # what follows is settings, also ones that start with --
        own, argv = argv[argv.index("--") + 1:], argv[:argv.index("--")]
    a = ap.parse_args(argv)
    a.settings += own
    if a.list:
        return listing()
    if not a.instance:
        ap.print_usage()
        return 2
    if a.settings or a.recipe:
        return tune(a.instance, a.settings, a.recipe, a.dry_run, a.force)
    return tell(a.instance, a.all)
