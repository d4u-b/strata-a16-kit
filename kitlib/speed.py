"""A speed test of a running instance, and a comparison of settings.

    ./kit speed <instance>                               test it as it runs (about 2 minutes)
    ./kit speed <instance> --try "spec=4" --try "coupled=on spec=4"
                                                         test it as it is, then once with each of these changes
    ./kit speed <instance> --show                        the tests so far
    ./kit speed <instance> --use ID                      write the settings of a test into the config

The requests are the ones of the kit's rounds (harness/a16_ab.py): sampled, with fixed seeds, so the same settings get
the same work.  "one" is one request after the other, "long" a conversation on a long text of source code with two
follow-ups, "two" two requests at the same time.

A trial never changes the instance's config.  The engine is started with a copy of it, and at the end (also after
Ctrl-C) the instance is started with its own config again, or stopped when it did not run before.  Settings that a
request can carry (spec_min_p, prompt_pipe, pcie_frac) are tried without a restart.
Every test is one line in <data>/speed/<instance>.jsonl, with the settings it ran with.
"""
import argparse
import copy
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time

from .core import ROOT, Stop, data_dir, read_json, release_name, say
from . import serve, tune
from .models import context_text, size_of

PARTS = ("one", "long", "two")
ALL = PARTS + ("full",)          # full: only when asked for; it is a test of the memory and takes minutes
NAMES = {"one": "one request", "long": "long conversation", "two": "two requests", "full": "a long conversation of every user at once"}


def harness():
    """The rounds' own requests and nvidia-smi reader, as a module."""
    spec = importlib.util.spec_from_file_location("a16_ab", os.path.join(ROOT, "harness", "a16_ab.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def book(name):
    return data_dir("speed", name + ".jsonl")


def records(name):
    """The tests of an instance, oldest first."""
    out = []
    try:
        with open(book(name)) as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:                                  # (a line cut short by a full disk)
                    continue
    except OSError:
        pass
    return out


def keep(name, rec):
    os.makedirs(data_dir("speed"), exist_ok=True)
    with open(book(name), "a") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def forget(name, ids):
    have = records(name)
    left = [] if "all" in ids else [r for r in have if r["id"] not in ids]
    if len(left) == len(have):
        raise Stop("%s has no test %s" % (name, ", ".join(ids)))
    tmp = book(name) + ".part"
    with open(tmp, "w") as f:
        for r in left:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    os.replace(tmp, book(name))
    say("%s: removed %d test(s), %d left" % (name, len(have) - len(left), len(left)))
    return 0


def key_of(c):
    """A key this config's server accepts, or "" when it wants none."""
    k = c.get("api_key") or ""
    if isinstance(k, list):
        k = k[0] if k else ""
    k = str(k).split(",")[0].strip()
    if not k and isinstance(c.get("api_keys"), dict) and c["api_keys"]:
        k = sorted(c["api_keys"])[0]
    return "" if k.lower() == "none" else k


def asking(c, timeout=5, every=False):
    """GET /metrics of a running server; None when it does not answer.  every: with all the requests it remembers."""
    import urllib.request
    req = urllib.request.Request("http://127.0.0.1:%d/metrics%s" % (int(c.get("port") or 8087), "?requests=all" if every else ""))
    if key_of(c):
        req.add_header("Authorization", "Bearer " + key_of(c))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
            return d if isinstance(d, dict) else None
    except Exception:      # noqa: BLE001  (no answer is an answer here)
        return None


def recent(name):
    """The last requests a running instance answered, newest first: what your own programs asked, with its speeds."""
    c, _kit = serve.instance(name)
    d = asking(c, every=True)
    if d is None:
        return {"up": False, "rows": []}
    out = []
    for r in (d.get("requests") or [])[:40]:
        read, ms = r.get("prompt_read"), r.get("prompt_ms")
        if read is None and r.get("prompt_tokens") is not None:
            read = max(0, r["prompt_tokens"] - (r.get("reused") or 0))
        offered = r.get("drafts_offered")
        out.append({"time": int(r.get("time") or 0), "took": r.get("duration_s"), "end": r.get("finish"), "prompt": r.get("prompt_tokens"),
                    "reused": r.get("reused"), "read": read, "read_tok_s": int(round(1000.0 * read / ms)) if read and ms else None,
                    "read_ms": int(ms) if ms else None, "out": r.get("output_tokens"), "tok_s": r.get("decode_tok_s"),
                    "kept": round(100.0 * (r.get("drafts_accepted") or 0) / offered) if offered else None})
    return {"up": True, "rows": out, "engine": dict((k, (d.get("engine") or {}).get(k)) for k in ("max_context", "batch_slots", "vram_free_mib"))}


# ---------------------------------------------------------------- one test

def speed_of(rows):
    """Tokens a second over several answers: all tokens by all the time, so a short answer counts little."""
    tok, ms = sum(r["tokens"] for r in rows if r["ms"]), sum(r["ms"] for r in rows if r["ms"])
    return round(1000.0 * tok / ms, 1) if ms else None


def middle(xs):
    xs = sorted(x for x in xs if x is not None)
    return None if not xs else xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2.0


def test(c, host_cards, want, rounds=2, long_tokens=80000, run_no=0, live=None):
    """Send the requests and read the speeds.  Returns the results of one test."""
    H = harness()
    api, model = H.Api(int(c.get("port") or 8087), key_of(c)), c.get("model_name") or "strata"
    ctx, parallel = size_of(c)
    api.sample = dict(H.SAMPLE, **({"strata_tune": live} if live else {}))
    smi = H.GpuSampler()
    smi.start()
    before = (asking(c) or {})
    really = (before.get("engine") or {}).get("max_context")         # (the engine may hold less than the config asks for)
    if isinstance(really, int) and really > 0:
        ctx = min(ctx or really, really)
    others = (before.get("totals") or {}).get("requests")
    sent = [0]
    res, notes, spans = {}, [], []

    def ask(content, n, seed=None, timed=None):
        sent[0] += 1
        one = H.Api.chat
        sample = dict(api.sample)
        if seed is not None:
            sample["seed"] = seed
        a = H.Api(int(c.get("port") or 8087), key_of(c))
        a.sample = sample
        t0 = time.time()
        d, wall = one(a, model, content, n)
        if timed is not None:
            timed.append((t0, time.time()))
        t, text = d.get("timings") or {}, d["choices"][0]["message"].get("content") or ""
        n_out = (d.get("usage") or {}).get("completion_tokens") or 0
        real = t.get("predicted_ms")
        return {"tokens": t.get("predicted_n") or n_out, "ms": real if real else round(wall * 1000, 1), "clock": bool(real), "wall": wall, "t0": t0,
                "read": t.get("prompt_n"), "read_ms": t.get("prompt_ms"), "cached": t.get("cache_n") or 0,
                "offered": t.get("draft_n") or 0, "kept": t.get("draft_n_accepted") or 0, "text": text}

    try:
        for _ in range(2):                                           # the first requests after a start carry first-use work
            ask(H.PROMPTS[0][1], 64)
        answers = []
        if "one" in want:
            each = {}
            for i in range(rounds):
                for pname, text in H.PROMPTS:
                    r = ask(text, 400, seed=7 + i, timed=spans)
                    answers.append(r)
                    each.setdefault(pname, []).append(r)
                    say("    one request, %-5s  %6s tok/s" % (pname, speed_of([r])))
            res["one"] = speed_of(answers)
            res["one_each"] = dict((k, speed_of(v)) for k, v in each.items())
            res["text"] = hashlib.sha256("\0".join(r["text"] for r in answers).encode("utf-8")).hexdigest()[:16]
        if "long" in want:
            room = min(long_tokens, int((ctx or long_tokens * 2) * 0.85) - 4000)
            source = (H.long_text("A") + H.long_text("B"))[:int(max(room, 1000) * 4.0)]
            msgs, turns = [], []
            for i, (tname, text) in enumerate(H.LONG_TURNS["A"]):
                if "%s" in text:
                    text = text % H.long_log(i)
                msgs.append({"role": "user", "content": ("Run %d. Here is source code.\n\n%s\n%s" % (run_no, source, text)) if i == 0 else text})
                r = ask(msgs, 500, timed=spans if i else None)
                msgs.append({"role": "assistant", "content": r["text"]})
                turns.append(r)
                say("    long, %-5s  read %s new tokens in %s s, then %s tok/s" % (
                    tname, r["read"] if r["read"] is not None else "?", "%.1f" % (r["read_ms"] / 1000.0) if r["read_ms"] else "?", speed_of([r])))
            answers += turns
            res["long"] = speed_of(turns)
            res["long_each"] = [speed_of([r]) for r in turns]
            first = turns[0]
            if first["read_ms"] and first["read"] and first["read"] > 4096 and not first["cached"] > first["read"]:
                res["read"], res["read_tokens"] = int(round(1000.0 * first["read"] / first["read_ms"])), first["read"]
            res["follow_ms"] = middle([r["read_ms"] for r in turns[1:]])
        if "two" in want and parallel * len(c.get("replicas") or [1]) >= 2 and not live:
            got = [None, None]

            def stream(i):
                try:
                    got[i] = ask(H.PROMPTS[i * 2][1] + " (variant %d)" % i, 400)
                except Exception as e:      # noqa: BLE001  (said below)
                    got[i] = e
            th = [threading.Thread(target=stream, args=(i,)) for i in (0, 1)]
            t0 = time.time()
            for t in th:
                t.start()
            for t in th:
                t.join()
            bad = [g for g in got if isinstance(g, Exception)]
            if bad:
                raise bad[0]
            res["two"] = round(sum(g["tokens"] for g in got) / (time.time() - t0), 1)
            say("    two requests at once      %6s tok/s together" % res["two"])
        if "full" in want and not live:
            users = max(1, parallel * len(c.get("replicas") or [1]))
            chars = int(max((ctx or 32768) * 0.8 - 4000, 1000) * 4.0)
            source = H.long_text("A") + H.long_text("B")
            talks = [[{"role": "user", "content": "User %d, run %d. Here is source code.\n\n%s\n\nWhat does the first file do? Explain it in detail." % (
                i + 1, run_no, (source[i * 20000:] + source[:i * 20000])[:chars])}] for i in range(users)]
            for turn, more in enumerate(("", "Now explain the second file in the same way.", "Write a test for one function of it, with comments.")):
                got = [None] * users

                def talk(i):
                    try:
                        if more:
                            talks[i].append({"role": "user", "content": more})
                        got[i] = ask(talks[i], 500, timed=spans)
                        talks[i].append({"role": "assistant", "content": got[i]["text"]})
                    except Exception as e:      # noqa: BLE001  (said below)
                        got[i] = e
                th = [threading.Thread(target=talk, args=(i,)) for i in range(users)]
                t0 = time.time()
                for t in th:
                    t.start()
                for t in th:
                    t.join()
                bad = [g for g in got if isinstance(g, Exception)]
                if bad:
                    raise bad[0]
                if not turn:
                    res["full_read"] = [(g["read"] or 0) + g["cached"] for g in got]
                res["full"] = round(sum(g["tokens"] for g in got) / (time.time() - t0), 1)
                say("    %d long conversations at once, turn %d: all answered in %.0f s" % (users, turn + 1, time.time() - t0))
                answers += got
            ask(H.PROMPTS[0][1], 400, timed=spans)                   # a short question while every conversation is still kept
        offered, kept = sum(r["offered"] for r in answers), sum(r["kept"] for r in answers)
        res["kept"] = round(100.0 * kept / offered, 1) if offered else None
        res["tokens"] = sum(r["tokens"] for r in answers)
        if answers and not all(r["clock"] for r in answers):
            notes.append("the engine keeps no clock here: the speeds are by the wall clock, the reading included")
        if any(H.looping(r["text"]) for r in answers):
            notes.append("an answer repeated itself without end: do not trust these settings")
    finally:
        smi.stop()
    busy, mem = {}, {}
    for a, b in spans:
        for card, w in smi.window(a, b).items():
            busy.setdefault(card, []).append((w["util_mean"], w["n"]))
            mem[card] = max(mem.get(card, 0), w["mem_max_mib"])
    mine = [str(g) for g in host_cards]
    res["busy"] = [int(round(sum(u * n for u, n in busy[k]) / max(1, sum(n for _u, n in busy[k])))) if k in busy else None for k in mine]
    res["mem_mib"] = [int(mem[k]) if k in mem else None for k in mine]
    if "full" in res:
        notes.append("%d long conversations at once (%s tokens): 3 turns and a short question answered, the last turn %s tok/s together; memory in use on the card(s) at most %s MiB" % (
            len(res["full_read"]), " / ".join(str(n) for n in res["full_read"]), res["full"], " / ".join("?" if m is None else str(m) for m in res["mem_mib"])))
    total = (asking(c) or {}).get("totals", {}).get("requests")
    if others is not None and total is not None and total - others > sent[0]:
        notes.append("%d other request(s) ran during the test: the speeds are too low" % (total - others - sent[0]))
    res["notes"] = notes
    return res


# ---------------------------------------------------------------- a record

def settings_of(c, want):
    return {"changes": tune.short_changes(c, want), "words": tune.words_for(c, want), "context": size_of(c)[0], "parallel": size_of(c)[1],
            "values": dict((r["id"], r["now"]) for r in tune.rows(c, want) if not r["off"])}


def note_down(name, c, kit, want, res, group, label, trial, mock=False, live=None):
    have = serve.container(name) or {}
    rec = {"id": "%s-%02d" % (time.strftime("%Y%m%d-%H%M%S"), len(records(name)) % 100), "time": int(time.time()), "instance": name, "group": group,
           "label": label, "trial": trial, "mock": mock, "live": sorted(live) if live else [], "release": have.get("release") or kit.get("release") or "",
           "recipe": kit.get("recipe", ""), "variant": kit.get("layout") or kit.get("variant") or "", "cards": have.get("cards", ""),
           "boot": have.get("id", ""), "engines": len(tune.parts(c))}
    rec.update(settings_of(c, want or serve.instance(name)[0]))       # (no recipe: against the instance's own config)
    rec["results"] = res
    keep(name, rec)
    return rec


def figure(x, unit=""):
    return "-" if x is None else ("%.1f" % x if isinstance(x, float) else str(x)) + unit


def table(rows, base=None):
    """The tests as text.  base: the record the others are compared with."""
    say("  %-19s %14s %14s %14s %10s %10s %6s %10s  %s" % ("test", "one, tok/s", "long, tok/s", "two, tok/s", "read t/s", "follow ms", "kept", "busy %", "settings"))
    for r in rows:
        x, b = r.get("results") or {}, (base or {}).get("results") or {}

        def cell(k):
            if x.get(k) is None:
                return "-"
            return "%.1f" % x[k] + (" %+.0f%%" % (100.0 * x[k] / b[k] - 100) if b.get(k) and base is not r else "")
        what = r.get("label") or ", ".join(r.get("changes") or []) or ("as the recipe has it" if r.get("recipe") else "as its config has it")
        if x.get("error"):
            say("  %-19s %s: %s" % (r["id"], what, x["error"]))
            continue
        busy = [v for v in x.get("busy") or [] if v is not None]
        same = "" if not base or base is r or not x.get("text") or not b.get("text") else "  [same text]" if x["text"] == b["text"] else "  [other text]"
        say("  %-19s %14s %14s %14s %10s %10s %6s %10s  %s%s" % (r["id"], cell("one"), cell("long"), cell("two"), figure(x.get("read")), figure(
            x.get("follow_ms") and int(x["follow_ms"])), figure(x.get("kept") and int(x["kept"]), "%"), "/".join(str(v) for v in busy) or "-", what, same))
        for n in x.get("notes") or []:
            say("      %s" % n)


def show(name, n=20):
    rows = records(name)
    if not rows:
        say("%s has no speed test yet: ./kit speed %s" % (name, name))
        return 0
    rows = rows[-n:]
    bases = {}
    for r in rows:
        if not r.get("trial"):
            bases[r["group"]] = bases.get(r["group"]) or r
    for g in sorted(set(r["group"] for r in rows)):
        mine = [r for r in rows if r["group"] == g]
        say("\n%s, %s, release %s, %d at once, context %s" % (time.strftime("%Y-%m-%d %H:%M", time.localtime(mine[0]["time"])), name,
                                                              mine[0].get("release"), mine[0].get("parallel") or 1, context_text(mine[0].get("context"))))
        table(mine, bases.get(g))
    return 0


def use(name, rid):
    """Write the settings of a test into the instance's config."""
    rec = next((r for r in records(name) if r["id"] == rid), None)
    if not rec:
        raise Stop("%s has no test %s" % (name, rid))
    return adopt(name, rec)


def adopt(name, rec):
    c, kit = serve.instance(name)
    want = tune.recipe_config(name, kit)
    if want is None:
        raise Stop("the kit did not write %s from a recipe: change it with ./kit tune %s name=value" % (name, name))
    if kit.get("recipe") != rec.get("recipe") or (kit.get("layout") or kit.get("variant") or "") != rec.get("variant"):
        raise Stop("test %s was made with another recipe or variant: its settings do not fit %s" % (rec["id"], name))
    back = ["%s=recipe" % n for n, _a, _b in tune.differs(c, want)]
    before = json.loads(json.dumps(c))
    tune.change(c, back, want, force=True)
    tune.change(c, rec.get("words") or [], want, force=True)
    cards = max(n for n, _e in tune.parts(c))
    lines = ["%s: %s -> %s" % (n, tune.show(tune.register()["by"].get(n), b, cards), tune.show(tune.register()["by"].get(n), a, cards))
             for n, a, b in tune.differs(c, before)]
    if not lines:
        say("%s has these settings already" % name)
        return 0
    say("%s: changed to the settings of test %s" % (name, rec["id"]))
    for line in lines:
        say("  " + line)
    tune.save(name, c)
    say("They count from the next start: ./kit serve start %s --replace" % name)
    return 0


# ---------------------------------------------------------------- the command

def live_values(c, base, words):
    """The changes as a request can carry them, when it can carry all of them; else None."""
    out = {}
    for s in tune.register()["settings"]:
        a, b = tune.value(s, c), tune.value(s, base)
        if tune.same(s, a, b):
            continue
        if not s.get("live") or a is None:
            return None
        out[s["live"]] = float(a)
    return out if out and tune.own_values(c) == tune.own_values(base) else None


def restore(name, ran, mock):
    """Back to the instance's own config: started again when it ran before, else stopped.  In a process of its own,
    so that a second Ctrl-C or the page's Stop does not cut it short."""
    argv = ["serve", "start", name, "--replace", "--no-wait"] + (["--mock"] if mock else []) if ran else ["serve", "stop", name]
    os.makedirs(data_dir("logs"), exist_ok=True)
    env = dict((k, v) for k, v in os.environ.items() if k != "KIT_TASK")
    log = data_dir("logs", name + ".restore.log")
    with open(log, "ab") as f:
        subprocess.Popen([sys.executable, os.path.join(ROOT, "kit")] + argv, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         cwd=ROOT, env=env, start_new_session=True)
    say("stopped before the end. %s %s (%s)" % (name, "is being started with its own config again" if ran else "is being stopped again", log))


def speed(name, tries=(), want=PARTS, rounds=2, long_tokens=80000, label="", mock=False, base_too=True, force=False):
    c, kit = serve.instance(name)
    recipe = tune.recipe_config(name, kit)
    have = serve.container(name)
    ran = bool(have) and have["ours"] and have["status"] == "running"
    if have and not have["ours"]:
        raise Stop("%s was not made by the kit. The kit does not touch it." % serve.cname(name))
    trials = []
    for words in tries:                                              # every change is checked before anything is stopped
        t = copy.deepcopy(c)
        lines = tune.change(t, words.split(), recipe, kit.get("release") or tune.part_release(), force)
        if not lines:
            say("  (%s is what %s has already: not tried)" % (words, name))
            continue
        trials.append((words, t, live_values(t, c, words)))
    if tries and not trials:
        raise Stop("nothing is left to try")
    if have and ran and have.get("trial"):
        raise Stop("%s runs with settings on trial. Start it with its own first: ./kit serve start %s --replace" % (name, name))
    if not ran and not trials:
        raise Stop("%s does not run. Start it first: ./kit serve start %s" % (name, name))
    up, loaded, _ = serve.health(int(c.get("port") or 8087)) if ran else (False, False, "")
    if ran and not (up and loaded):
        raise Stop("%s is still loading its model. Try again when it has loaded." % name)
    if ran:
        mock = mock or bool(read_release_mock(name))
        now = asking(c) or {}
        if (now.get("live") or {}).get("state") in ("reading", "generating") or (now.get("live") or {}).get("running"):
            if trials and not force:
                raise Stop("%s is answering a request now. Wait for it, or --force (the trial restarts the engine and cuts it off)." % name)
            say("  note: %s is answering a request now: the speeds will be too low" % name)
    if len(tune.parts(c)) > 1:
        say("  note: a router chooses the engine for each request itself. To test one engine, make an instance of its variant.")
    restarts = sum(1 for _w, _t, live in trials if live is None)
    group = time.strftime("%Y%m%d-%H%M%S")
    say("%s: %s%s" % (name, ", ".join(NAMES[w] for w in want), "" if not trials else "; as it is%s, then %d change(s)%s" % (
        "" if base_too else " not tested", len(trials), ", %d of them with a restart of the engine" % restarts if restarts else ", without a restart")))
    done, dirty, trouble = [], False, 0
    try:
        if not ran:
            say("\n== start %s as it is" % name)
            dirty = True
            if serve.start(name, mock=mock, force=force) != 0:
                raise Stop("%s did not start, so nothing was tested" % name)
        if base_too or not trials:
            say("\n== as it is%s" % (": " + ", ".join(tune.short_changes(c, recipe)) if tune.short_changes(c, recipe) else ""))
            boot = (serve.container(name) or {}).get("id")
            try:
                res = test(c, cards_of(name), want, rounds, long_tokens, sum(1 for r in records(name) if r.get("boot") == boot))
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                raise Stop("the test did not end: %s" % e)
            done.append(note_down(name, c, kit, recipe, res, group, label, False, mock))
        for words, t, live in sorted(trials, key=lambda x: x[2] is None):      # those without a restart first, on the engine that runs
            say("\n== %s" % words)
            notes = []
            if live is None:
                dirty = True
                try:
                    rc = serve.start(name, mock=mock, replace=True, force=force, trial=t, notes=notes)
                except Stop as e:
                    say("  " + str(e))
                    rc = 1
                if rc != 0:
                    trouble += 1
                    why = last_line(name, t)
                    done.append(note_down(name, t, kit, recipe, {"error": "the engine did not start with this" + (": " + why if why else "")}, group, "", True, mock))
                    continue
            elif "two" in want:
                say("    (carried by each request: the test with two requests at once is left out)")
            boot = (serve.container(name) or {}).get("id")
            try:
                res = test(t, cards_of(name), want, rounds, long_tokens, sum(1 for r in records(name) if r.get("boot") == boot), live)
            except (RuntimeError, OSError, ValueError, KeyError) as e:
                trouble += 1
                say("  the test did not end: %s" % e)
                res = {"error": "the test did not end: %s" % str(e)[:200]}
            else:
                res["notes"] += notes
            done.append(note_down(name, t, kit, recipe, res, group, "", True, mock, live))
    except KeyboardInterrupt:
        if dirty:
            restore(name, ran, mock)
        raise
    except BaseException:
        if dirty:
            restore(name, ran, mock)
        raise
    if dirty:
        say("\n== back to its own config")
        if ran:
            serve.start(name, mock=mock, replace=True, force=force)
        else:
            serve.stop(name)
    say("\n%s" % name)
    table(done, next((r for r in done if not r["trial"]), None))
    if trials:
        say("\nThe config of %s is as it was. To take one of these over:  ./kit speed %s --use ID" % (name, name))
    return 1 if trouble and trouble == len(done) else 0


def last_line(name, c):
    """The last thing the engine or the server said."""
    newest = sorted(([p for _l, p in serve.engine_logs(name, c)] + [data_dir("logs", name + ".server.log")]),
                    key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0)
    for p in reversed(newest):
        if os.path.exists(p):
            with open(p, errors="replace") as f:
                lines = [x.strip() for x in f.read().splitlines()[-40:] if x.strip()]
            bad = [x for x in lines if any(w in x.lower() for w in ("error", "refus", "out of memory", "does not fit", "cannot", "failed"))]
            if lines:
                return (bad or lines)[-1][:240]
    return ""


def cards_of(name):
    return [int(x) for x in (serve.container(name) or {}).get("cards", "").split(",") if x.strip().isdigit()]


def read_release_mock(name):
    """Does the running container of this instance use Strata's mock engine?"""
    from .core import podman, run
    out = run([podman(), "inspect", "--format", "{{json .Config.Cmd}}", serve.cname(name)], check=False, capture=True) or ""
    return "--engine mock" in out


def main(argv):
    ap = argparse.ArgumentParser(prog="kit speed", description="Test the speed of an instance, as it is or with other settings.")
    ap.add_argument("instance")
    ap.add_argument("--try", dest="tries", action="append", default=[], metavar="'NAME=VALUE ...'",
                    help="test these changes too (names: ./kit tune --list); may be given more than once. The config stays as it is")
    ap.add_argument("--only", help="the tests to run, parted by commas: one, long, two (default: these three), and full: a long conversation "
                                         "of every user at once, to see whether the memory holds")
    ap.add_argument("--rounds", type=int, default=2, help="how often each short question is asked (default 2)")
    ap.add_argument("--long-tokens", default="80k", help="length of the long conversation (default 80k; at most what the context holds)")
    ap.add_argument("--label", default="", help="a name for this test")
    ap.add_argument("--no-base", action="store_true", help="with --try: do not test the present settings first")
    ap.add_argument("--mock", action="store_true", help="with --try: Strata's mock engine, no cards")
    ap.add_argument("--force", action="store_true", help="even while it answers a request")
    ap.add_argument("--show", action="store_true", help="show the tests so far")
    ap.add_argument("--use", metavar="ID", help="write the settings of this test into the config")
    ap.add_argument("--forget", action="append", default=[], metavar="ID", help="remove a test from the list (all: every test)")
    a = ap.parse_args(argv)
    if a.show:
        return show(a.instance)
    if a.use:
        return use(a.instance, a.use)
    if a.forget:
        return forget(a.instance, a.forget)
    want = tuple(x.strip() for x in a.only.split(",")) if a.only else PARTS
    if [x for x in want if x not in ALL]:
        raise Stop("--only takes %s" % ", ".join(ALL))
    from .models import context_tokens
    if not 1 <= a.rounds <= 20:
        raise Stop("--rounds takes 1 to 20")
    return speed(a.instance, a.tries, want, a.rounds, context_tokens(a.long_tokens), a.label, a.mock, not a.no_base, a.force)
