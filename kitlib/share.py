"""./kit share: one model name for the team, in front of several Strata servers (on this machine and on others).

A small router.  The team's apps (Pi, an OpenAI or Anthropic client) talk to one address with one model name, for
example hdx-fast.  The router sends each request on to one of the servers and passes the answer back as it comes,
byte for byte.

Which server.  A conversation's next turn goes back to the server that read its last turn: that server still holds
the conversation in its cache and reads only the new part.  Another server would read the whole conversation again,
which takes minutes at 100K tokens.  For each server the router estimates when the answer would be done:

    time = (prompt tokens it does not hold) / its prefill speed  +  500 tokens / its decode speed

both slowed by 50 % for each request already running on each of its engines, and one answer longer when all its
slots are busy.  The lowest time wins.  The router remembers what it sent where (chained hashes of the messages),
it does not read the cache of the servers.  The speeds come from the servers' answers (their "timings") and
Strata's /metrics, or from the config.  The servers may be Strata or llama.cpp's llama-server (or another server
with OpenAI's API).

The config is one file to edit by hand, share.conf beside site.env (KIT_SHARE_CONF in site.env moves it).  git
ignores it and sync files never carry it: it holds keys.  ./kit share server|key|init edit it too, line by line, so
notes in it stay.  A running router reads it again within 2 s.

Python 3.6 or newer, standard library only.
"""
import argparse
import collections
import configparser
import hashlib
import hmac
import json
import os
import re
import secrets
import select
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from http.client import HTTPConnection
from urllib.parse import quote, urlsplit

from .core import ROOT, Stop, out_dir, read_json, say, site, write_json

BYTES_PER_TOKEN = 4.0          # a rough count of the tokens of a request: its JSON's bytes / 4
OUT_TOKENS = 500               # the answer length the router plans with
PREFILL = 800.0                # tokens/s to plan with until a server's /metrics says better
DECODE = 50.0
SLOWER = 0.5                   # each request already running on an engine makes another one this much slower
POLL_S = 2.0                   # how often each server is asked how it is
METRICS_EVERY = 5              # every 5th time also its /metrics (engines, speeds)
INDEX_MAX = 200000             # message hashes kept
HEAD_MAX = 65536
BODY_MAX = 64 << 20
TRIES = 3
LOAD_S = 120.0                 # what the router plans for a llama-server that must load its model first
TOO_LONG = (b"exceeds the context", b"exceeds the available context", b"exceed_context_size", b"context_length_exceeded")
GEN = ("/v1/chat/completions", "/v1/messages", "/v1/responses", "/v1/completions", "/completion")
ROUTED = GEN + ("/v1/messages/count_tokens",)
HOP = {"host", "connection", "keep-alive", "proxy-connection", "transfer-encoding", "te", "trailer", "upgrade",
       "content-length", "expect", "authorization", "x-api-key", "proxy-authorization"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,47}\Z")


def share_dir(*parts):
    return out_dir("share", *parts)


def conf_path():
    return os.path.abspath(site("KIT_SHARE_CONF", os.path.join(ROOT, "share.conf")))


# ---------------------------------------------------------------- the config: share.conf

TEMPLATE = """# The router of ./kit share: one model name for your team, in front of several servers.
# Edit this file by hand, or with ./kit share init|server|key.  A running router reads it again within 2 s
# (host and port count at its next start).  Lines that start with # are notes.  It holds keys: keep it to yourself.
# More: docs/SHARE.md

[router]
# the one model name your team uses
model = {model}
# where the router answers: 0.0.0.0 = the whole network, 127.0.0.1 = this machine only
host = {host}
port = {port}
# the context to tell the apps, in tokens.  Empty: the smallest of the servers'
context = {context}
# the kit's own key (./kit share check, the web page).  Not for teammates.
kit_key = {kit_key}

# One [server NAME] section for each server behind the name:
#   url      its address: http://host:port
#   key      the API key it wants.  Empty or left out: it wants none
#   model    the model name to send it.  Left out: the name the app sent (a server with one model takes any name)
#   prefill  its read speed in tok/s, to plan with.  Left out: measured from its answers
#   decode   its answer speed in tok/s, to plan with.  Left out: measured from its answers
#   off      yes: leave it out for now (the router sends it nothing)
#
# For example:
# [server server1]
# url = http://127.0.0.1:8087
#
# [server server2]
# url = http://10.0.0.2:8084
# key = the-key-it-wants

# Modes: which of this machine's instances run, and which servers the router uses.  ./kit share mode NAME (or the
# Share page) switches: it stops the instances of the other modes, starts this one's, and turns servers on and off.
#   instances  the kit's instances on this machine in this mode, by commas (./kit serve status lists them)
#   servers    the router's servers in this mode, by commas; the others are off.  Left out: the servers stay as they are
#   about      a few words for the page
#
# For example:
# [mode mode1]
# about = 2 + 2 cards here, and server2
# instances = qwen4-2-2
#
# [mode mode2]
# about = 1 + 3 cards here, and server2
# instances = qwen4-1-3

# Limits (optional).  [limits] is for every teammate; [limits NAME] for one of them, over the [limits] ones.
#   at_once           requests of one teammate at the same time; more wait for one of theirs to end (10 minutes at most)
#   max_prompt        tokens of one prompt, counted as the router estimates them; their Pi config gets it as its
#                     contextWindow, so that Pi compacts the conversation before
#   max_output        tokens of one answer, the thinking included: the request's own limit is lowered to it
#   prefill_per_hour  prompt tokens the servers read for them in the last hour (what a server had cached is not counted)
#   decode_per_hour   answer tokens in the last hour
#   No line, or 0: no limit.  ./kit share limit NAME --at-once 2 ... writes them.
#
# For example:
# [limits]
# at_once = 2
#
# [limits alice]
# at_once = 3
# decode_per_hour = 200000

# Teammates: one line each, name = key.  No line: no key needed, anyone on the network may use the router.
# ./kit share key add NAME makes a key and writes the line.
[teammates]
"""
SERVER_KEYS = ("url", "key", "model", "prefill", "decode", "off")
ROUTER_KEYS = ("model", "host", "port", "context", "kit_key", "mode")
MODE_KEYS = ("instances", "servers", "about")
LIMIT_KEYS = ("at_once", "max_prompt", "max_output", "prefill_per_hour", "decode_per_hour")
LIMIT_MAX = {"at_once": 64, "max_prompt": 1 << 24, "max_output": 1 << 20, "prefill_per_hour": 10 ** 10, "decode_per_hour": 10 ** 10}
MODE_WORDS = ("add", "remove", "list")       # ./kit share mode add|remove|list; any other word is a mode to switch to
YES, NO = ("yes", "true", "on", "1"), ("no", "false", "off", "0", "")
HEADER = re.compile(r"^\s*\[([^\]]*)\]\s*(?:[#;].*)?$")
OPTION = re.compile(r"^\s*([^#;\s\[][^=:]*?)\s*[=:]")


def parse_conf(text, where):
    """The config as a dict: model, host, port, context, kit_key, servers [{name, url, key, model, prefill, decode,
    off}], keys {teammate: key}.  A Stop names what is wrong, with its line."""
    cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(" #", "\t#"), strict=True,
                                   default_section="--none--")
    cp.optionxform = str                      # names as written: Alice is not alice
    try:
        cp.read_string(text, source=where)
    except configparser.Error as e:
        raise Stop("%s does not read: %s" % (where, " ".join(str(e).split())))

    def bad(text):
        raise Stop("%s: %s" % (where, text))

    def number(sec, key, kind, lo, hi):
        v = cp.get(sec, key, fallback="").strip()
        if not v:
            return None
        try:
            n = kind(v)
        except ValueError:
            n = None
        if n is None or not lo <= n <= hi:
            bad("in [%s], %s = %s: give a number from %s to %s" % (sec, key, v, lo, hi))
        return n
    c = {"servers": [], "keys": {}}
    if not cp.has_section("router"):
        bad("the [router] section is missing")
    for sec in cp.sections():
        if sec == "router":
            extra = [k for k in cp[sec] if k not in ROUTER_KEYS]
            if extra:
                bad("[router] has %s; it takes %s" % (", ".join(extra), ", ".join(ROUTER_KEYS)))
            c["model"] = cp.get(sec, "model", fallback="").strip() or "hdx-fast"
            if not NAME.match(c["model"]):
                bad("in [router], model = %s: letters, digits, '.', '_' and '-' only" % c["model"])
            c["host"] = cp.get(sec, "host", fallback="").strip() or "0.0.0.0"
            c["port"] = number(sec, "port", int, 1, 65535) or 8100
            c["context"] = number(sec, "context", int, 1024, 1 << 24)
            c["kit_key"] = cp.get(sec, "kit_key", fallback="").strip()
            c["mode"] = cp.get(sec, "mode", fallback="").strip()
        elif sec.startswith("server ") or sec == "server":
            name = sec[7:].strip()
            if not NAME.match(name):
                bad("[%s]: a server's name, letters, digits, '.', '_' and '-', comes after the word server: [server server2]" % sec)
            if any(x["name"] == name for x in c["servers"]):
                bad("two sections [server %s]" % name)
            extra = [k for k in cp[sec] if k not in SERVER_KEYS]
            if extra:
                bad("[%s] has %s; it takes %s" % (sec, ", ".join(extra), ", ".join(SERVER_KEYS)))
            url = cp.get(sec, "url", fallback="").strip()
            if not url:
                bad("[%s] has no url = http://host:port" % sec)
            try:
                url = server_url(url)
            except Stop as e:
                bad("in [%s]: %s" % (sec, e))
            off = cp.get(sec, "off", fallback="").strip().lower()
            if off not in YES + NO:
                bad("in [%s], off = %s: yes or no" % (sec, off))
            model = cp.get(sec, "model", fallback="").strip()
            if model and not re.match(r"[\x21-\x7e]{1,200}\Z", model):
                bad("in [%s], model = %s: no spaces" % (sec, model))
            c["servers"].append({"name": name, "url": url, "key": cp.get(sec, "key", fallback="").strip(), "model": model,
                                 "prefill": number(sec, "prefill", float, 1, 1e6), "decode": number(sec, "decode", float, 0.1, 1e5),
                                 "off": off in YES})
        elif sec.startswith("mode ") or sec == "mode":
            name = sec[5:].strip()
            if not NAME.match(name) or name in MODE_WORDS:
                bad("[%s]: a mode's name, letters, digits, '.', '_' and '-' (not %s), comes after the word mode: [mode mode1]"
                    % (sec, ", ".join(MODE_WORDS)))
            extra = [k for k in cp[sec] if k not in MODE_KEYS]
            if extra:
                bad("[%s] has %s; it takes %s" % (sec, ", ".join(extra), ", ".join(MODE_KEYS)))
            m = {"name": name, "about": cp.get(sec, "about", fallback="").strip()}
            for k in ("instances", "servers"):
                v = cp.get(sec, k, fallback=None)
                words = [w.strip() for w in (v or "").split(",") if w.strip()]
                for w in words:
                    if not NAME.match(w):
                        bad("in [%s], %s = %s: names by commas, for example qwen4-2-2, qwen4-1gpu" % (sec, k, v.strip()))
                m[k] = words if v is not None and words else None
            if not m["instances"] and not m["servers"]:
                bad("[%s] needs instances = (the kit's instances it runs) or servers = (the router's servers it uses)" % sec)
            c.setdefault("modes", []).append(m)
        elif sec == "limits" or sec.startswith("limits "):
            who = sec[7:].strip() or "*"
            if who != "*" and not NAME.match(who):
                bad("[%s]: a teammate's name comes after the word limits: [limits alice]; [limits] is for everyone" % sec)
            extra = [k for k in cp[sec] if k not in LIMIT_KEYS]
            if extra:
                bad("[%s] has %s; it takes %s" % (sec, ", ".join(extra), ", ".join(LIMIT_KEYS)))
            lim = {}
            for k in LIMIT_KEYS:
                v = number(sec, k, int, 0, LIMIT_MAX[k])
                if v:
                    lim[k] = v
            c.setdefault("limits", {})[who] = lim
        elif sec == "teammates":
            for k in cp[sec]:
                v = cp.get(sec, k).strip()
                if not NAME.match(k) or k in ("kit", "anyone"):
                    bad("in [teammates], %r is not a name the router takes (letters, digits, '.', '_', '-'; not kit or anyone)" % k)
                if v:
                    c["keys"][k] = v
        else:
            bad("[%s]: the file takes [router], [server NAME], [mode NAME], [limits], [limits NAME] and [teammates]" % sec)
    c.setdefault("modes", [])
    c.setdefault("limits", {})
    for who in c["limits"]:
        if who != "*" and who not in c["keys"]:
            bad("[limits %s]: there is no teammate %s in [teammates] (./kit share key add %s)" % (who, who, who))
    names = set(x["name"] for x in c["servers"])
    for m in c["modes"]:
        unknown = [w for w in m["servers"] or [] if w not in names]
        if unknown:
            bad("in [mode %s], servers = has %s, which is no [server ...] of the file" % (m["name"], ", ".join(unknown)))
    if c["mode"] and c["mode"] not in [m["name"] for m in c["modes"]]:
        c["mode"] = ""                       # its section was taken out: no mode is chosen
    on = [x for x in c["servers"] if not x["off"]]
    for i, x in enumerate(on):
        twin = next((y for y in on[:i] if y["url"] == x["url"]), None)
        if twin:
            bad("[server %s] and [server %s] have the same url: one address is one server" % (twin["name"], x["name"]))
    if len(set(c["keys"].values())) < len(c["keys"]):
        bad("two teammates have the same key")
    return c


def read_conf(need=True):
    p = conf_path()
    if not os.path.exists(p) and os.path.exists(share_dir("share.json")):
        moved_from_json()
    if not os.path.exists(p):
        if need:
            raise Stop("there is no share config yet: ./kit share init writes %s" % p)
        return None
    with open(p) as f:
        return parse_conf(f.read(), p)


def write_text(text):
    p = conf_path()
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".part"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)          # it holds keys
    with os.fdopen(fd, "w") as f:
        f.write(text)
    parse_conf(text, p)                                                       # never write a file that does not read
    os.replace(tmp, p)


def conf_text():
    with open(conf_path()) as f:
        return f.read()


def sections_of(lines):
    """[(name, header line, end)]: a section runs to the next header; its end leaves out the notes and empty lines
    just above that header (they belong to the next section)."""
    heads = [(i, HEADER.match(ln).group(1).strip()) for i, ln in enumerate(lines) if HEADER.match(ln)]
    out = []
    for k, (i, name) in enumerate(heads):
        end = heads[k + 1][0] if k + 1 < len(heads) else len(lines)
        if k + 1 < len(heads):
            while end > i + 1 and (not lines[end - 1].strip() or lines[end - 1].lstrip().startswith(("#", ";"))):
                end -= 1
        else:
            while end > i + 1 and not lines[end - 1].strip():
                end -= 1
        out.append((name, i, end))
    return out


def edit_conf(section, items):
    """Set (value) or take out (None) options of one section, line by line; the section is added when it is missing.
    Everything else in the file stays as it is."""
    lines = conf_text().splitlines()
    sec = next((x for x in sections_of(lines) if x[0] == section), None)
    if sec is None:
        new = ["[%s]" % section] + ["%s = %s" % (k, v) for k, v in items if v is not None]
        tm = next((x for x in sections_of(lines) if x[0] == "teammates"), None)
        if section.startswith(("server ", "mode ", "limits")) and tm:      # above the teammates and their notes
            at = tm[1]
            while at > 0 and lines[at - 1].lstrip().startswith(("#", ";")):
                at -= 1
            lines[at:at] = new + [""]
        else:
            lines += ([""] if lines and lines[-1].strip() else []) + new
    else:
        _name, head, end = sec
        for k, v in items:
            at = next((i for i in range(head + 1, end) if OPTION.match(lines[i]) and OPTION.match(lines[i]).group(1) == k), None)
            if v is None:
                if at is not None:
                    del lines[at]
                    end -= 1
            elif at is not None:
                lines[at] = "%s = %s" % (k, v)
            else:
                lines.insert(end, "%s = %s" % (k, v))
                end += 1
    write_text("\n".join(lines) + "\n")


def drop_section(section):
    lines = conf_text().splitlines()
    sec = next((x for x in sections_of(lines) if x[0] == section), None)
    if sec is None:
        return False
    _name, head, end = sec
    while end < len(lines) and not lines[end].strip():
        end += 1
    del lines[head:end]
    write_text("\n".join(lines) + "\n")
    return True


def new_conf(model="hdx-fast", host="0.0.0.0", port=8100, context=None, kit_key=None):
    write_text(TEMPLATE.format(model=model, host=host, port=port, context=context or "",
                               kit_key=kit_key or secrets.token_urlsafe(24)))


def moved_from_json():
    """The first version of ./kit share kept its config in out/share/share.json: write it into share.conf once."""
    old = read_json(share_dir("share.json")) or {}
    new_conf(old.get("model") or "hdx-fast", old.get("host") or "0.0.0.0", int(old.get("port") or 8100), old.get("context"),
             old.get("kit_key"))
    for x in old.get("servers") or []:
        edit_conf("server " + x["name"], [("url", x["url"]), ("key", x.get("key") or None), ("prefill", x.get("prefill")),
                                          ("decode", x.get("decode"))])
    for n, k in sorted((old.get("keys") or {}).items()):
        edit_conf("teammates", [(n, k)])
    os.replace(share_dir("share.json"), share_dir("share.json.old"))
    say("note: the share config moved to %s (the old one is %s)" % (conf_path(), share_dir("share.json.old")))


# ---------------------------------------------------------------- modes: which instances run on this machine

RUNS = ("loaded", "loading", "starting")


def instance_states(names):
    """{instance: loaded, loading, starting, stopped (its container ended), not running, or no config}."""
    from . import models, serve
    from .core import podman, run
    names = list(names)
    if not names:
        return {}
    out = run([podman(), "ps", "-a", "--filter", "label=" + serve.LABEL, "--format",
               "{{index .Labels \"%s\"}}|{{.Status}}" % serve.LABEL], check=False, capture=True)
    cont = {}
    for line in (out or "").splitlines():
        n, st = (line.split("|") + [""])[:2]
        cont[n.strip()] = st.strip()
    have = set(models.instances())
    res = {}
    for n in names:
        st = cont.get(n)
        if n not in have:
            res[n] = "no config"
        elif st is None:
            res[n] = "not running"
        elif not st.lower().startswith("up"):
            res[n] = "stopped"
        else:
            port = int((read_json(models.config_path(n), {}) or {}).get("port") or 0)
            answers, loaded, _ = serve.health(port, 1) if port else (False, False, "")
            res[n] = "loaded" if loaded else "loading" if answers else "starting"
    return res


def managed(conf):
    """The instances that some mode names, in order."""
    got = []
    for m in conf.get("modes") or []:
        for i in m["instances"] or []:
            if i not in got:
                got.append(i)
    return got


def cards_of(name):
    """(how many cards the instance needs, "auto" or the host's cards it is set to)."""
    from . import models, serve
    cfg, kit = serve.instance(name)
    n = sum(len(e) for e in models.engine_cards(cfg))
    want = kit.get("host_gpus")
    return n, "auto" if want == "auto" else [int(g) for g in (want or range(n))]


def plan_of(conf, m, states, held, here):
    """What switching to mode m does: the instances it stops and starts, the servers it turns on and off, and what
    holds the cards it needs (instances of no mode, other programs).  held: {card: who}, from serve.taken()."""
    mine = m["instances"] or []
    stop = [i for i in managed(conf) if i not in mine and states.get(i) in RUNS]
    start = [i for i in mine if states.get(i) not in RUNS]
    missing = [i for i in mine if states.get(i) == "no config"]
    blockers = []
    if here:
        busy = dict((c, w) for c, w in held.items() if w not in stop)
        free = [c for c in here if c not in busy]
        for i in start:
            if i in missing:
                continue
            n, want = cards_of(i)
            if want == "auto":
                if len(free) >= n:
                    free = free[n:]
                else:
                    blockers += [(c, w) for c, w in sorted(busy.items()) if (c, w) not in blockers]
            else:
                for c in want:
                    if c in free:
                        free.remove(c)
                    elif (c, busy.get(c, "no such card here")) not in blockers:
                        blockers.append((c, busy.get(c, "no such card here")))
    names = [x["name"] for x in conf["servers"]]
    on = list(m["servers"]) if m["servers"] is not None else None
    return {"name": m["name"], "stop": stop, "start": start, "missing": missing, "blockers": blockers,
            "servers_on": on, "servers_off": [x for x in names if x not in on] if on is not None else None,
            "state": "on" if not stop and all(states.get(i) == "loaded" for i in mine) else
                     "starting" if not stop and all(states.get(i) in RUNS for i in mine) else "off"}


def modes_now(conf):
    """[(mode, its plan)], and the states of the instances, asked now."""
    from . import serve
    states = instance_states(managed(conf))
    here = serve.cards_here()
    held = serve.taken()[0] if here else {}
    return [(m, plan_of(conf, m, states, held, here)) for m in conf["modes"]], states


def show_modes(conf):
    rows, states = modes_now(conf)
    if not rows:
        say("no mode yet. ./kit share mode add mode1 --instances qwen4-2-2 --about '2 + 2 cards here, and server2'")
        return
    for m, pl in rows:
        say("  %-10s %-8s %s%s" % (m["name"], pl["state"], m["about"] or "",
                                   "   (the one chosen last)" if conf.get("mode") == m["name"] else ""))
        if m["instances"]:
            say("             instances: %s" % ", ".join("%s (%s)" % (i, states.get(i)) for i in m["instances"]))
        say("             servers:   %s" % (", ".join(m["servers"]) + ", the others off" if m["servers"] is not None else "as they are"))


def say_plan(pl):
    say("  stops:   %s" % (", ".join(pl["stop"]) or "nothing"))
    say("  starts:  %s" % (", ".join(pl["start"]) or "nothing (its instances run)"))
    if pl["servers_on"] is not None:
        say("  servers: %s on%s" % (", ".join(pl["servers_on"]) or "none",
                                    "; %s off" % ", ".join(pl["servers_off"]) if pl["servers_off"] else ""))
    for c, w in pl["blockers"]:
        say("  card %d is held by %s" % (c, w))


def switch(conf, name, wait=True, stop_others=False, mock=False, dry=False):
    """Switch this machine to a mode."""
    from . import models, serve
    m = next((x for x in conf["modes"] if x["name"] == name), None)
    if not m:
        raise Stop("no mode %r in %s. Modes: %s" % (name, conf_path(), ", ".join(x["name"] for x in conf["modes"]) or "none yet"))
    rows, _states = modes_now(conf)
    pl = [p for x, p in rows if x["name"] == name][0]
    say("mode %s%s:" % (name, " (%s)" % m["about"] if m["about"] else ""))
    say_plan(pl)
    if pl["missing"]:
        raise Stop("%s has no config on this machine. Make it first: on the Serve page (New config; Kind: Router for a "
                   "layout such as 2+2), or ./kit model config <recipe> --layout 2+2 --instance %s"
                   % (", ".join(pl["missing"]), pl["missing"][0]))
    kit_insts = set(models.instances())
    others = sorted(set(w for _c, w in pl["blockers"] if w in kit_insts))
    progs = [(c, w) for c, w in pl["blockers"] if w not in kit_insts]
    if progs:
        raise Stop("the cards are not free: %s. The kit cannot free them; stop that program first."
                   % "; ".join("card %d: %s" % x for x in progs))
    if others and not stop_others:
        raise Stop("the cards it needs are held by %s, which is in no mode. Stop it first (./kit serve stop %s, or on the "
                   "Serve page), or switch with --stop-others (on the page: tick 'also stop')." % (", ".join(others), others[0]))
    if dry:
        say("  (nothing changed: --plan)")
        return 0
    if pl["state"] == "on" and not others and (pl["servers_on"] is None or not changes_servers(conf, pl)):
        edit_conf("router", [("mode", name)])
        say("it is in mode %s already" % name)
        return 0
    edit_conf("router", [("mode", name)])
    if pl["servers_on"] is not None:                           # the running router takes it within 2 s
        for x in conf["servers"]:
            edit_conf("server " + x["name"], [("off", None if x["name"] in pl["servers_on"] else "yes")])
    stopping = pl["stop"] + [i for i in others if i not in pl["stop"]]
    freed = []
    for i in stopping:
        freed += [int(c) for c in (serve.container(i) or {}).get("cards", "").split(",") if c.strip().isdigit()]
        serve.stop(i)
    for _ in range(60 if freed else 0):                        # the driver frees the memory a moment after the stop
        if not [1 for _i, used, _t in serve.cards_in_use(freed) if used > serve.BUSY_MIB]:
            break
        time.sleep(1)
    started = []
    for i in pl["start"]:
        rc = serve.start(i, mock=mock, wait=False, replace=True)
        if rc:
            raise Stop("%s did not start (above). Mode %s is chosen; ./kit share mode %s tries again." % (i, name, name))
        started.append(i)
    if not wait:
        say("started %s; they load now (./kit share mode shows when they are ready)" % (", ".join(started) or "nothing"))
        return 0
    bad = []
    for i in started:
        cfg, _kit = serve.instance(i)
        if serve.ready(i, cfg, int(cfg.get("port") or 8087), mock):
            bad.append(i)
    if bad:
        raise Stop("%s did not get ready (above). The router sends their requests to the other servers meanwhile." % ", ".join(bad))
    say("mode %s is on%s" % (name, ": %s ready" % ", ".join(started) if started else ""))
    return 0


def changes_servers(conf, pl):
    return any((x["name"] in pl["servers_on"]) == bool(x["off"]) for x in conf["servers"])


def masked_text():
    """The file with every key masked: for ./kit share config and the page."""
    out, sec = [], ""
    for ln in conf_text().splitlines():
        m = HEADER.match(ln)
        if m:
            sec = m.group(1).strip()
        o = OPTION.match(ln)
        if o and (o.group(1) in ("key", "kit_key") or sec == "teammates"):
            k, v = ln[:o.end()], ln[o.end():].split(" #")[0].split("\t#")[0].strip()      # name =  (or name:)
            ln = "%s %s" % (k, mask(v) if v else "")
        out.append(ln)
    return "\n".join(out)


def server_url(url):
    """http://host:port, from what a person writes: host:port, http://host:port/ or http://host:port/v1."""
    url = str(url).strip()
    if "://" not in url:
        url = "http://" + url
    u = urlsplit(url)
    try:
        u.port
    except ValueError:
        raise Stop("the port in %r is not a number from 1 to 65535" % url)
    if u.scheme != "http":
        raise Stop("the router talks plain http to the servers (they are on your network): not %r" % url)
    if not u.hostname:
        raise Stop("no host in %r; for example http://10.0.0.2:8087" % url)
    path = u.path.rstrip("/")
    if path not in ("", "/v1"):
        raise Stop("give the server's address without a path, for example http://%s:%d" % (u.hostname, u.port or 80))
    host = "[%s]" % u.hostname if ":" in u.hostname else u.hostname
    return "http://%s:%d" % (host, u.port or 80)


def mask(key):
    return (key[:4] + "…" + key[-2:]) if key and len(key) > 8 else ("…" if key else "")


# ---------------------------------------------------------------- what went where

def canon(x):
    """A message as the router compares it: without cache_control marks (a client moves them between turns) and with
    long base64 data (pictures) as a hash."""
    if isinstance(x, dict):
        return dict((k, canon(v)) for k, v in x.items() if k != "cache_control")
    if isinstance(x, list):
        return [canon(v) for v in x]
    if isinstance(x, str) and len(x) > 32768 and " " not in x[:4096]:
        return "blob:" + hashlib.sha1(x.encode("utf-8", "replace")).hexdigest()
    return x


def chain_of(path, req):
    """[(hash, bytes up to here)] of a request's parts in order: the tools and system prompt, then each message.  A
    conversation's next turn starts with the same hashes."""
    if not isinstance(req, dict):
        return []
    if path == "/v1/chat/completions":
        head, items = {"tools": req.get("tools"), "functions": req.get("functions")}, req.get("messages")
    elif path in ("/v1/messages", "/v1/messages/count_tokens"):
        head, items = {"system": req.get("system"), "tools": req.get("tools")}, req.get("messages")
    elif path == "/v1/responses":
        inp = req.get("input")
        head, items = {"instructions": req.get("instructions"), "tools": req.get("tools")}, inp if isinstance(inp, list) else [inp]
    elif path in ("/v1/completions", "/completion"):
        p = req.get("prompt")
        text = p if isinstance(p, str) else json.dumps(p)
        head, items = None, [text[i:i + 4096] for i in range(0, len(text), 4096)]
    else:
        return []
    if not isinstance(items, list):
        items = [items]
    out, h, total = [], b"", 0
    for part in ([head] if head is not None else []) + items:
        text = json.dumps(canon(part), sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "replace")
        h = hashlib.sha1(h + text).digest()
        total += len(text)
        out.append((h, total))
    return out


class Index(object):
    """Which server was sent which conversations: each hash with the servers that read it (a bit mask)."""

    def __init__(self, cap=INDEX_MAX):
        self.cap, self.blocks, self.lock = cap, collections.OrderedDict(), threading.Lock()

    def matched(self, chain):
        """bit -> bytes of the request's start that the server read already"""
        got = {}
        with self.lock:
            for h, upto in chain:
                m = self.blocks.get(h)
                if not m:
                    break
                self.blocks.move_to_end(h)
                while m:
                    low = m & -m
                    got[low.bit_length() - 1] = upto
                    m ^= low
        return got

    def note(self, bit, chain):
        with self.lock:
            for h, _ in chain:
                self.blocks[h] = self.blocks.pop(h, 0) | (1 << bit)
            while len(self.blocks) > self.cap:
                self.blocks.popitem(last=False)

    def forget(self, bit):
        with self.lock:
            for h in [h for h, m in self.blocks.items() if m >> bit & 1]:
                m = self.blocks[h] & ~(1 << bit)
                if m:
                    self.blocks[h] = m
                else:
                    del self.blocks[h]

    def size(self):
        return len(self.blocks)


# ---------------------------------------------------------------- the servers

def status_of(m):
    st = m.get("status")
    return str((st.get("value") if isinstance(st, dict) else st) or "").lower()


def pick_model(data, wanted, router_mode):
    """(the entry of /v1/models the router uses, whether it was found by name).  By name first (model = of the server,
    then the team's name; ids and aliases), else in router mode the first loaded one, else the first."""
    for w in wanted:
        for x in data:
            if x.get("id") == w or w in (x.get("aliases") or []):
                return x, True
    loaded = [x for x in data if status_of(x) == "loaded"] if router_mode else []
    return (loaded or data)[0], False


def arg_of(args, *names):
    """The value of a flag in a command line (a list): --ctx-size 4096 or --ctx-size=4096."""
    a = [str(x) for x in args] if isinstance(args, list) else []
    for i, x in enumerate(a):
        for n in names:
            if x == n and i + 1 < len(a):
                return a[i + 1]
            if x.startswith(n + "="):
                return x.split("=", 1)[1]
    return None


def context_of(kind, m):
    """(the context one request may use, guessed): Strata's context_length is that; llama-server's context_length is
    the model's trained length, its meta.n_ctx is one slot's context (of a loaded model).  For a model llama-server has
    not loaded, the command line says it: --ctx-size divided by --parallel, unless the cache is unified."""
    meta = m.get("meta") if isinstance(m.get("meta"), dict) else {}
    keys = {"strata": (m.get("context_length"), m.get("max_model_len"), m.get("max_context_length"), meta.get("n_ctx")),
            "llama.cpp": (meta.get("n_ctx"),)}.get(kind, (m.get("max_model_len"), m.get("context_length"),
                                                          m.get("max_context_length"), meta.get("n_ctx")))
    ctx = next((v for v in keys if isinstance(v, int) and not isinstance(v, bool) and v > 0), 0)
    if ctx or kind != "llama.cpp":
        return ctx, False
    args = (m.get("status") or {}).get("args") if isinstance(m.get("status"), dict) else None
    try:
        c, n = int(arg_of(args, "-c", "--ctx-size") or 0), int(arg_of(args, "-np", "--parallel") or 0)
    except ValueError:
        return 0, False
    flags = [str(x) for x in args or []]
    unified = any(x in ("-kvu", "--kv-unified") for x in flags) and not any(x in ("-no-kvu", "--no-kv-unified") for x in flags)
    if c <= 0:
        return 0, False
    return (c if unified or n <= 1 else c // n), True


class Server(object):
    BITS = [0]

    def __init__(self, spec):
        self.name, self.url, self.key = spec["name"], server_url(spec["url"]), spec.get("key") or ""
        u = urlsplit(self.url)
        self.host, self.port = u.hostname, u.port or 80
        self.pin_prefill, self.pin_decode = spec.get("prefill"), spec.get("decode")
        self.send_model = spec.get("model") or ""
        self.auto_model = ""                    # a llama-server in router mode: its own name for the model, when the team's is not one
        self.kind = ""                          # strata, llama.cpp, or what the server says it is
        self.router_mode, self.loaded, self.others, self.ctx_guess = False, True, [], False
        self.bit = Server.BITS[0]
        Server.BITS[0] += 1
        self.alive, self.why, self.since = False, "not asked yet", time.time()
        self.ctx, self.cap, self.model, self.created, self.pictures = 0, 0, "", None, False
        self.slots, self.busy, self.engines = 0, None, 1
        self.inflight, self.routed, self.failed = 0, 0, 0
        self.prefill, self.decode, self.seen, self.polls = None, None, 0, 0
        self.gone = False

    def same(self, spec):
        return spec["name"] == self.name and server_url(spec["url"]) == self.url and (spec.get("key") or "") == self.key

    def speeds(self):
        return (float(self.pin_prefill or self.prefill or PREFILL), float(self.pin_decode or self.decode or DECODE))

    def running(self):
        return max(self.inflight, self.busy or 0)

    def name_to_send(self):
        return self.send_model or self.auto_model

    def ask(self, path, timeout=3.0):
        """(status, JSON or None) of a GET."""
        c = HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            c.request("GET", path, headers={"Authorization": "Bearer " + self.key} if self.key else {})
            r = c.getresponse()
            body = r.read(8 << 20)
            try:
                return r.status, json.loads(body.decode("utf-8", "replace"))
            except ValueError:
                return r.status, None
        finally:
            c.close()

    def view(self):
        p, d = self.speeds()
        return {"name": self.name, "url": self.url, "alive": self.alive, "why": self.why, "since": int(self.since),
                "model": self.model, "context": self.ctx, "slots": self.slots, "busy": self.busy, "engines": self.engines,
                "running": self.inflight, "routed": self.routed, "failed": self.failed, "pictures": self.pictures, "cap": self.cap,
                "prefill": int(round(p)), "decode": round(d, 1), "measured": bool(self.prefill or self.decode),
                "kind": self.kind, "sends_model": self.send_model or self.auto_model, "router_mode": self.router_mode,
                "loaded": self.loaded, "others": self.others, "context_guessed": self.ctx_guess,
                "pinned": bool(self.pin_prefill or self.pin_decode), "key": bool(self.key)}


class Share(object):
    def __init__(self, conf):
        self.lock = threading.Lock()
        self.index = Index()
        self.servers = []
        self.recent = collections.deque(maxlen=60)
        self.totals = {"requests": 0, "retried": 0, "refused": 0}
        self.started = time.time()
        self.stopping = threading.Event()
        self.conf_mtime = 0
        self.bpt = BYTES_PER_TOKEN              # bytes of a request per prompt token, learned from the servers' answers
        self.ulock = threading.Lock()           # the teammates' running requests and their last hour
        self.turn = threading.Condition(self.ulock)
        self.running_by, self.waiting_by, self.refused_by = {}, {}, {}
        self.usage, self.usage_dirty = {}, False         # who -> deque of (time, tokens read, tokens answered)
        self.limits = {}
        self.load(conf)

    def load(self, conf):
        """Take a config (again): servers that stay keep what they learned, new ones are asked at once."""
        specs = [x for x in conf.get("servers") or [] if not x.get("off")]
        with self.lock:
            keep = []
            for spec in specs:
                old = next((s for s in self.servers if s.same(spec)), None)
                if old is None:
                    old = Server(spec)
                    self.watch(old)
                old.pin_prefill, old.pin_decode = spec.get("prefill"), spec.get("decode")
                old.send_model = spec.get("model") or ""
                keep.append(old)
            for s in self.servers:
                if s not in keep:
                    s.gone = True
                    self.index.forget(s.bit)
            self.servers = keep
            self.model = conf.get("model") or "hdx-fast"
            self.keys = dict(conf.get("keys") or {})
            self.kit_key = str(conf.get("kit_key") or "")
            self.context = conf.get("context")
            self.limits = dict(conf.get("limits") or {})

    # ---- the teammates' limits
    def limits_of(self, who):
        """The limits of a teammate: [limits] with [limits NAME] over it.  The kit's own key has none."""
        if who == "kit":
            return {}
        lim = dict(self.limits.get("*") or {})
        lim.update(self.limits.get(who) or {})
        return lim

    def hour_of(self, who):
        """[(time, read, answered)] of the last hour."""
        now = time.time()
        with self.ulock:
            d = self.usage.get(who)
            while d and d[0][0] < now - 3600:
                d.popleft()
            return list(d or [])

    def over(self, who, lim):
        """None, or (prefill or decode, used in the last hour, the limit, seconds until it is under the limit again)."""
        items, now = self.hour_of(who), time.time()
        for key, i, word in (("prefill_per_hour", 1, "prefill"), ("decode_per_hour", 2, "decode")):
            cap = lim.get(key)
            used = sum(x[i] for x in items)
            if cap and used >= cap:
                left, wait = used, 60
                for x in items:
                    left -= x[i]
                    if left < cap:
                        wait = int(x[0] + 3600 - now) + 1
                        break
                return word, used, cap, max(1, wait)
        return None

    def spend(self, who, read, out):
        with self.ulock:
            self.usage.setdefault(who, collections.deque()).append((time.time(), int(read), int(out)))
            self.usage_dirty = True

    def enter(self, who, at_once, client, limit_s=600.0):
        """Wait until the teammate has fewer than at_once requests running, then count this one.  True: it may go;
        False: it waited limit_s; None: the app left while it waited."""
        end = time.time() + limit_s
        with self.turn:
            self.waiting_by[who] = self.waiting_by.get(who, 0) + 1
        try:
            while True:
                with self.turn:
                    if not at_once or self.running_by.get(who, 0) < at_once:
                        self.running_by[who] = self.running_by.get(who, 0) + 1
                        return True
                    self.turn.wait(1.0)
                if time.time() > end:
                    return False
                r, _, _ = select.select([client], [], [], 0)
                if r and client_gone(client):
                    return None
        finally:
            with self.turn:
                self.waiting_by[who] -= 1

    def leave(self, who):
        with self.turn:
            self.running_by[who] = max(0, self.running_by.get(who, 0) - 1)
            self.turn.notify_all()

    def refused(self, who):
        with self.ulock:
            self.refused_by[who] = self.refused_by.get(who, 0) + 1

    def users(self):
        """Each teammate: running, waiting, the last hour, the limits."""
        names = set(self.keys) | set(self.usage) | set(self.running_by) | set(self.limits) - {"*"}
        if not self.keys:
            names.add("anyone")
        out = {}
        for n in sorted(names - {"kit", "*"}):
            items = self.hour_of(n)
            with self.ulock:
                run_, wait_, ref = self.running_by.get(n, 0), self.waiting_by.get(n, 0), self.refused_by.get(n, 0)
            out[n] = {"running": run_, "waiting": wait_, "refused": ref, "requests_hour": len(items),
                      "read_hour": sum(x[1] for x in items), "out_hour": sum(x[2] for x in items), "limits": self.limits_of(n)}
        return out

    def load_usage(self):
        d = read_json(share_dir("usage.json"), {}) or {}
        now = time.time()
        with self.ulock:
            for who, items in d.items() if isinstance(d, dict) else []:
                q = collections.deque(tuple(x) for x in items if isinstance(x, list) and len(x) == 3 and x[0] > now - 3600)
                if q:
                    self.usage[who] = q

    def save_usage(self):
        with self.ulock:
            if not self.usage_dirty:
                return
            self.usage_dirty = False
            d = dict((w, [list(x) for x in q]) for w, q in self.usage.items() if q)
        try:
            write_json(share_dir("usage.json"), d)
        except OSError:
            pass

    def learn_bpt(self, nbytes, prompt):
        if prompt >= 2000 and nbytes > 0:
            self.bpt = min(6.0, max(2.0, 0.8 * self.bpt + 0.2 * nbytes / float(prompt)))

    # ---- asking the servers how they are
    def watch(self, s):
        t = threading.Thread(target=self.poll_loop, args=(s,), name="poll-" + s.name)
        t.daemon = True
        t.start()

    def poll_loop(self, s):
        while not self.stopping.is_set() and not s.gone:
            try:
                self.poll(s)
            except Exception as e:      # noqa: BLE001  (a server that answers nonsense is a server that is down)
                self.down(s, "answers in a way the router does not read (%s)" % e.__class__.__name__)
            self.stopping.wait(POLL_S)

    def down(self, s, why):
        if s.alive or s.why != why:
            s.since = time.time()
            if s.alive:
                log("server %s is down: %s" % (s.name, why))
        s.alive, s.why = False, why

    def poll(self, s):
        try:
            st, d = s.ask("/v1/models")
        except (OSError, ValueError) as e:
            return self.down(s, "does not answer (%s)" % (getattr(e, "strerror", None) or e.__class__.__name__))
        if st in (401, 403):
            return self.down(s, "wants another key (it answers %d): ./kit share server add %s <url> --key-file ..." % (st, s.name))
        data = (d or {}).get("data") if isinstance(d, dict) else None
        data = [x for x in data if isinstance(x, dict)] if isinstance(data, list) else None
        if st != 200 or not data:
            return self.down(s, "has no model loaded (it answers %d)" % st if st == 200 else "answers %d" % st)
        owner = str(data[0].get("owned_by") or "")
        s.kind = {"strata": "strata", "llamacpp": "llama.cpp"}.get(owner, owner or "other")
        # llama-server in router mode lists every model it can run, each with its status and command line
        s.router_mode = s.kind == "llama.cpp" and any(isinstance(x.get("status"), dict) and "args" in x["status"] for x in data)
        m, named = pick_model(data, [w for w in (s.send_model, self.model) if w], s.router_mode)
        if s.router_mode and s.send_model and not (m.get("id") == s.send_model or s.send_model in (m.get("aliases") or [])):
            return self.down(s, "llama-server has no model %s (model = in [server %s]); its models: %s"
                             % (s.send_model, s.name, ", ".join(str(x.get("id")) for x in data)[:300]))
        state = status_of(m)
        s.others = [str(x.get("id")) for x in data if x is not m][:12] if s.router_mode else []
        s.auto_model = "" if not s.router_mode or s.send_model or named else str(m.get("id") or "")
        if s.router_mode and state in ("failed", "error") or (isinstance(m.get("status"), dict) and m["status"].get("failed")):
            return self.down(s, "llama-server could not load its model %s (status %s, exit code %s)"
                             % (m.get("id"), state, m["status"].get("exit_code") if isinstance(m.get("status"), dict) else "?"))
        s.loaded = state in ("", "loaded")
        ctx, s.ctx_guess = context_of(s.kind, m)
        props = None
        if s.kind != "strata" and not s.router_mode and (not ctx or s.polls % METRICS_EVERY == 0):
            try:                                # llama-server: the context of one slot, and the slots, from /props
                st2, props = s.ask("/props")
                props = props if st2 == 200 and isinstance(props, dict) else None
            except (OSError, ValueError):
                props = None
            dgs = (props or {}).get("default_generation_settings")
            if not ctx and isinstance(dgs, dict) and isinstance(dgs.get("n_ctx"), int):
                ctx = dgs["n_ctx"]
        # Strata's "created" is when it started; llama-server's is the time of the question, so for it (and for
        # others) a start is seen as a server that was down and answers again.  In router mode llama-server starts
        # each model as a process of its own, on a new port each time: a new port, or a model not loaded, is a start.
        created = m.get("created") if s.kind == "strata" else \
            "%s %s" % (state, arg_of((m.get("status") or {}).get("args"), "--port")) if s.router_mode else None
        if (s.created is not None and created != s.created) or (not s.alive and s.polls and s.kind != "strata"):
            self.index.forget(s.bit)            # it started again: its cache is empty
            log("server %s started again (or answers again): the conversations it held are read again on their next turn" % s.name)
        if not s.alive:
            s.since = time.time()
            log("server %s is up: %s, context %s%s" % (s.name, m.get("id"), ctx, "" if s.loaded else " (its model is not loaded: the first request loads it)"))
        s.alive, s.why, s.created, s.model, s.ctx = True, "", created, str(m.get("id") or ""), int(ctx or 0)
        lim = m.get("limit") if isinstance(m.get("limit"), dict) else {}
        s.cap = int(lim.get("output") or 0) if isinstance(lim.get("output"), int) else 0
        mods = (m.get("architecture") or {}).get("input_modalities") if isinstance(m.get("architecture"), dict) else None
        s.pictures = isinstance(mods, list) and "image" in mods
        try:
            if s.router_mode and not s.loaded:
                st, d = 0, None                 # it would answer "not loaded" (autoload=false: never load it from here)
            elif s.router_mode:
                st, d = s.ask("/slots?model=%s&autoload=false" % quote(str(m.get("id") or ""), safe=""))
            else:
                st, d = s.ask("/slots")
            if st == 200 and isinstance(d, list):
                s.slots, s.busy = len(d), sum(1 for x in d if isinstance(x, dict) and x.get("is_processing"))
            elif props and isinstance(props.get("total_slots"), int):
                s.slots, s.busy = props["total_slots"], None      # llama-server --no-slots: how many, not how busy
        except (OSError, ValueError):
            pass
        if s.polls % METRICS_EVERY == 0 and s.kind == "strata":
            self.learn(s)
        s.polls += 1

    def learn(self, s):
        """Engines and speeds from the server's own /metrics (Strata's server)."""
        try:
            st, d = s.ask("/metrics", timeout=5.0)
        except (OSError, ValueError):
            return
        if st != 200 or not isinstance(d, dict):
            return
        reps = (d.get("live") or {}).get("replicas") if isinstance(d.get("live"), dict) else None
        s.engines = len(reps) if isinstance(reps, list) and reps else 1
        newest = s.seen
        for r in reversed(d.get("requests") or []):
            if not isinstance(r, dict) or not isinstance(r.get("time"), (int, float)) or r["time"] <= s.seen:
                continue
            newest = max(newest, r["time"])
            read, ms = r.get("prompt_read"), r.get("prompt_ms")
            if read is None and isinstance(r.get("prompt_tokens"), int):
                read = max(0, r["prompt_tokens"] - int(r.get("reused") or 0))
            if isinstance(read, (int, float)) and read >= 512 and isinstance(ms, (int, float)) and ms > 0:
                s.prefill = ewma(s.prefill, 1000.0 * read / ms)
            dec = r.get("decode_tok_s")
            if isinstance(dec, (int, float)) and dec > 0 and (r.get("output_tokens") or 0) >= 32:
                s.decode = ewma(s.decode, float(dec))
        s.seen = newest

    # ---- choosing
    def cost(self, s, tokens, held):
        p, d = s.speeds()
        slow = 1.0 + SLOWER * s.running() / float(max(1, s.engines))
        t = (max(0.0, tokens - held) / p + OUT_TOKENS / d) * slow
        if s.slots and s.running() >= s.slots:
            t += OUT_TOKENS / d
        if not s.loaded:
            t += LOAD_S                         # llama-server loads the model at the first request
        return t

    def choose(self, chain, tokens, skip, bigger=0):
        """The server for a request (its running count raised), and the tokens of it that server read already."""
        got = self.index.matched(chain)
        with self.lock:
            pool = [s for s in self.servers if s.name not in skip and s.ctx >= bigger]
            live = [s for s in pool if s.alive] or [s for s in pool if s.why == "not asked yet"]
            if not live:
                return None, 0
            fits = [s for s in live if not s.ctx or s.ctx >= tokens]
            live = fits or sorted(live, key=lambda s: -s.ctx)[:1]
            held = dict((s.bit, got.get(s.bit, 0) / self.bpt) for s in live)
            s = min(live, key=lambda s: (self.cost(s, tokens, held[s.bit]), s.running(), -s.speeds()[1], s.routed))
            s.inflight += 1
            s.routed += 1
            return s, held[s.bit]

    def done(self, s, ok):
        with self.lock:
            s.inflight -= 1
            if not ok:
                s.failed += 1

    def who(self, low):
        """The teammate a request comes from (the name of its key), "" with no keys set, None for a wrong key.  The kit's
        own key (./kit share check, the page) counts as "kit"."""
        auth = low.get("authorization", "")
        given = (auth[7:].strip() if auth.lower().startswith("bearer ") else low.get("x-api-key", "").strip()).encode()
        hit = None
        for name, k in sorted(self.keys.items()) + ([("kit", self.kit_key)] if self.kit_key else []):
            if given and hmac.compare_digest(given, str(k).encode()):
                hit = name
        if hit is None and not self.keys:
            return ""
        return hit

    def context_now(self):
        if self.context:
            return int(self.context)
        ctx = [s.ctx for s in self.servers if s.ctx]          # also of a server that is down now: it comes back
        return min(ctx) if ctx else 0

    def models(self):
        ctx = self.context_now()
        live = [s for s in self.servers if s.alive]
        caps = [s.cap for s in live if s.cap]
        m = {"id": self.model, "object": "model", "created": int(self.started), "owned_by": "strata-a16-kit",
             "max_model_len": ctx, "context_length": ctx, "max_context_length": ctx,
             "limit": {"context": ctx, "output": min(caps) if caps else 0},
             "architecture": {"input_modalities": ["text", "image"] if live and all(s.pictures for s in live) else ["text"],
                              "output_modalities": ["text"]}}
        return {"object": "list", "data": [m] if live else []}

    def status(self):
        with self.lock:
            servers = [s.view() for s in self.servers]
        return {"pid": os.getpid(), "started": int(self.started), "model": self.model, "context": self.context_now(),
                "servers": servers, "teammates": sorted(self.keys), "open": not self.keys, "remembered": self.index.size(),
                "totals": dict(self.totals), "recent": list(self.recent)[::-1], "time": int(time.time()),
                "users": self.users(), "bytes_per_token": round(self.bpt, 2)}

    def keep_up(self, port, host):
        """Every 2 s: write the status for ./kit share status and the page, and take a changed config."""
        while not self.stopping.wait(POLL_S):
            try:
                m = os.path.getmtime(conf_path())
                if m != self.conf_mtime:
                    self.conf_mtime = m
                    c = read_conf(need=False)
                    if c:
                        self.load(c)
                        log("took the changed config")
            except OSError:
                pass
            except Stop as e:               # edited by hand and it does not read: keep the last config that did
                log("the changed config does not read, the router keeps the last one: %s" % e)
            self.save_usage()
            st = self.status()
            st.update({"port": port, "host": host})
            try:
                write_json(share_dir("status.json"), st)
            except OSError:
                pass


TIMINGS = [(k, re.compile(('"%s":\\s*([0-9.eE+-]+)' % k).encode())) for k in
           ("prompt_n", "prompt_per_second", "predicted_n", "predicted_per_second")]


def learn_timings(s, tail):
    """The speeds in an answer's "timings" (llama-server's field; Strata's server writes it too)."""
    got = {}
    for k, rx in TIMINGS:
        found = rx.findall(tail)
        if found:
            try:
                got[k] = float(found[-1])
            except ValueError:
                pass
    if got.get("prompt_n", 0) >= 512 and got.get("prompt_per_second", 0) > 0:
        s.prefill = ewma(s.prefill, got["prompt_per_second"])
    if got.get("predicted_n", 0) >= 32 and got.get("predicted_per_second", 0) > 0:
        s.decode = ewma(s.decode, got["predicted_per_second"])
    return got


def ewma(old, new):
    return new if old is None else 0.7 * old + 0.3 * new


LOG_LOCK = threading.Lock()
QUIET = [False]


def log(text):
    if QUIET[0]:
        return
    with LOG_LOCK:
        sys.stdout.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), text))
        sys.stdout.flush()


# ---------------------------------------------------------------- the router's HTTP side

class Refuse(Exception):
    def __init__(self, code, text):
        Exception.__init__(self, text)
        self.code = code


def read_request(sock):
    """(method, path, headers [(name, value)], lower-case dict, body) or None when the client sent nothing."""
    buf = b""
    while b"\r\n\r\n" not in buf:
        if len(buf) > HEAD_MAX:
            raise Refuse(431, "the request's head is too large")
        chunk = sock.recv(65536)
        if not chunk:
            if buf:
                raise Refuse(400, "the request ended early")
            return None
        buf += chunk
    head, rest = buf.split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    first = lines[0].split(" ")
    if len(first) != 3 or not first[2].startswith("HTTP/1."):
        raise Refuse(400, "not an HTTP/1 request")
    headers = []
    for ln in lines[1:]:
        k, sep, v = ln.partition(":")
        if not sep:
            raise Refuse(400, "a broken header line")
        headers.append((k.strip(), v.strip()))
    low = dict((k.lower(), v) for k, v in headers)
    if "100-continue" in low.get("expect", "").lower():
        sock.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
    body = bytearray(rest)
    if "chunked" in low.get("transfer-encoding", "").lower():
        body = read_chunked(sock, body)
    else:
        try:
            n = int(low.get("content-length") or 0)
        except ValueError:
            raise Refuse(400, "a broken Content-Length")
        if n > BODY_MAX:
            raise Refuse(413, "the request is larger than %d MB" % (BODY_MAX >> 20))
        while len(body) < n:
            chunk = sock.recv(min(1 << 20, n - len(body)))
            if not chunk:
                raise Refuse(400, "the request ended early")
            body += chunk
        del body[n:]
    return first[0], first[1], headers, low, bytes(body)


def read_chunked(sock, buf):
    out = bytearray()

    def need(n):
        while len(buf) < n:
            chunk = sock.recv(65536)
            if not chunk:
                raise Refuse(400, "the request ended early")
            buf.extend(chunk)
    while True:
        while b"\r\n" not in buf:
            need(len(buf) + 1)
        line, _, more = bytes(buf).partition(b"\r\n")
        del buf[:len(line) + 2]
        try:
            n = int(line.split(b";")[0].strip(), 16)
        except ValueError:
            raise Refuse(400, "a broken chunk")
        if n == 0:
            return out
        need(n + 2)
        out += buf[:n]
        del buf[:n + 2]
        if len(out) > BODY_MAX:
            raise Refuse(413, "the request is larger than %d MB" % (BODY_MAX >> 20))


def answer(sock, code, obj, extra=""):
    body = json.dumps(obj).encode()
    reason = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed",
              413: "Payload Too Large", 429: "Too Many Requests", 431: "Request Header Fields Too Large",
              503: "Service Unavailable"}.get(code, "Error")
    sock.sendall(("HTTP/1.1 %d %s\r\nContent-Type: application/json\r\nContent-Length: %d\r\n%sConnection: close\r\n\r\n"
                  % (code, reason, len(body), extra)).encode() + body)


OUT_FIELDS = {"/v1/chat/completions": ("max_completion_tokens", "max_tokens"), "/v1/messages": ("max_tokens",),
              "/v1/responses": ("max_output_tokens",), "/v1/completions": ("max_tokens",), "/completion": ("n_predict", "max_tokens")}


def clamp_output(path, req, cap):
    """Lower the answer's length of a request to cap: its own limit when that is larger, or set when it has none.
    True when the request changed."""
    keys = OUT_FIELDS.get(path)
    if not keys or not isinstance(req, dict):
        return False
    have = [k for k in keys if isinstance(req.get(k), int) and not isinstance(req.get(k), bool) and req[k] > 0]
    changed = False
    for k in have:
        if req[k] > cap:
            req[k], changed = cap, True
    if not have:
        req[keys[-1] if path == "/v1/chat/completions" else keys[0]], changed = cap, True
    return changed


def error(code, text, kind="invalid_request_error"):
    return code, {"error": {"message": text, "type": kind}}


USAGE = [(k, re.compile(('"%s":\\s*(\\d+)' % k).encode())) for k in
         ("completion_tokens", "output_tokens", "prompt_tokens", "input_tokens", "cached_tokens", "cache_read_input_tokens")]


def usage_of(tail):
    got = {}
    for k, rx in USAGE:
        found = rx.findall(tail)
        if found:
            got[k] = int(found[-1])
    return {"out": got.get("completion_tokens", got.get("output_tokens")),
            "prompt": got.get("prompt_tokens", got.get("input_tokens")),
            "cached": got.get("cached_tokens", got.get("cache_read_input_tokens"))}


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        sock.settimeout(120)
        share = self.server.share
        try:
            got = read_request(sock)
        except Refuse as e:
            return answer(sock, *error(e.code, str(e)))
        except (OSError, ValueError):
            return
        if got is None:
            return
        method, target, headers, low, body = got
        path = target.split("?")[0].rstrip("/") or "/"
        try:
            if method == "GET" and path in ("/health", "/api/health"):
                live = sum(1 for s in share.servers if s.alive)
                return answer(sock, 200, {"status": "ok" if live else "no server answers", "model": share.model,
                                          "servers_up": live, "servers": len(share.servers), "service": "strata-a16-kit share"})
            who = share.who(low)
            if who is None:
                with share.lock:
                    share.totals["refused"] += 1
                return answer(sock, 401, {"error": {"type": "authentication_error", "message": "missing or wrong API key"}})
            if method == "GET" and path in ("/v1/models", "/models"):
                return answer(sock, 200, share.models())
            if method == "GET" and path.startswith(("/v1/models/", "/models/")):
                m = [x for x in share.models()["data"] if x["id"] == path.rsplit("/", 1)[1]]
                return answer(sock, 200, m[0]) if m else answer(sock, *error(404, "the model '%s' is not served here; "
                                                                             "this router serves '%s'" % (path.rsplit("/", 1)[1], share.model)))
            if method == "GET" and path == "/share/status" and who == "kit":      # the kit's own key only
                return answer(sock, 200, share.status())
            if method != "POST" or not (path.startswith("/v1/") or path == "/completion"):
                return answer(sock, *error(404, "the router has no %s %s" % (method, path)))
            self.forward(share, who or "anyone", path, target, headers, body)
        except (OSError, ValueError):
            pass

    def forward(self, share, who, path, target, headers, body):
        sock = self.request
        gen = path in GEN
        lim = share.limits_of(who) if gen else {}
        req = None
        if body[:1] == b"{" and (path in ROUTED or lim or any(x.name_to_send() for x in share.servers)):
            try:
                req = json.loads(body.decode("utf-8"))
            except ValueError:
                req = None
        chain = chain_of(path, req) if req is not None else []
        nbytes = chain[-1][1] if chain else len(body)
        tokens = nbytes / share.bpt
        t0 = time.time()
        row = {"time": int(t0), "who": who, "path": path, "tokens": int(tokens), "server": "", "status": 0, "tried": []}

        def refuse(code, obj, how, extra=""):
            share.refused(who)
            row.update({"status": code, "end": how, "took": round(time.time() - t0, 2)})
            with share.lock:
                share.totals["requests"] += 1
                share.recent.append(row)
            log("%s %s refused %d: %s" % (who, path, code, how))
            try:
                answer(sock, code, obj, extra)
            except OSError:
                pass
        hit = share.over(who, lim) if lim else None
        if hit:
            word, used, cap, wait = hit
            return refuse(429, {"error": {"type": "rate_limit_error", "message": "%s used %d %s tokens in the last hour; the "
                                          "limit is %d (%s_per_hour in the router's config). Again in %d s." % (
                                              who, used, word, cap, word, wait)}},
                          "limit: %s_per_hour" % word, "Retry-After: %d\r\n" % wait)
        if lim.get("max_prompt") and tokens > lim["max_prompt"]:
            return refuse(400, {"error": {"type": "invalid_request_error", "code": "context_length_exceeded",
                                          "message": "request exceeds the context window: this prompt has about %d tokens, and %s "
                                          "may send %d (max_prompt in the router's config). This model's maximum context length "
                                          "is %d tokens." % (tokens, who, lim["max_prompt"], lim["max_prompt"])}}, "limit: max_prompt")
        changed = bool(lim.get("max_output")) and clamp_output(path, req, lim["max_output"])
        go = share.enter(who, lim.get("at_once") or 0, sock)
        if go is None:
            row.update({"status": 0, "end": "left while it waited", "took": round(time.time() - t0, 2)})
            with share.lock:
                share.recent.append(row)
            return
        if go is False:
            return refuse(429, {"error": {"type": "rate_limit_error", "message": "%s has %d requests running (at_once in the "
                                          "router's config), and this one waited 10 minutes for one of them to end." % (
                                              who, lim.get("at_once"))}}, "limit: at_once", "Retry-After: 30\r\n")
        if time.time() - t0 > 1:
            row["waited"] = round(time.time() - t0, 1)
        try:
            self.route(share, who, path, target, headers, body, req, chain, tokens, changed, row, t0)
        finally:
            share.leave(who)
        if 200 <= row["status"] < 300 and gen:
            prompt, cached = row.get("prompt"), row.get("cached") or 0
            read = row.get("read")                          # timings.prompt_n, else the usage, else the router's estimate
            if read is None:
                read = max(0, prompt - cached) if prompt is not None else max(0, tokens - row.get("held", 0))
            share.spend(who, read, row.get("out") or 0)
            if prompt and chain and b";base64," not in body:
                share.learn_bpt(nbytes, prompt)

    def route(self, share, who, path, target, headers, body, req, chain, tokens, changed, row, t0):
        sock = self.request
        gen = path in GEN
        skip, bigger = [], 0
        for _ in range(TRIES):
            s, held = share.choose(chain if path in ROUTED else [], tokens, skip, bigger)
            if s is None:
                break
            row.update({"server": s.name, "held": int(held)})
            row["tried"].append(s.name)
            ok = False
            send = json.dumps(req, ensure_ascii=False).encode("utf-8") if changed else body
            want = s.name_to_send()
            if want and isinstance(req, dict) and req.get("model") != want:
                send = json.dumps(dict(req, model=want), ensure_ascii=False).encode("utf-8")   # the name it wants
            try:
                how = self.relay(share, s, target, headers, send, chain if gen else None, row)
                ok = how in ("done", "client left")
            finally:
                share.done(s, ok)
            if how == "retry":
                skip.append(s.name)
                continue
            if how == "bigger":
                skip.append(s.name)
                bigger = s.ctx + 1
                continue
            break
        else:
            how = "no server took it"
        refusal = row.pop("refusal", None)
        if not row["status"] and refusal and how != "client left":
            out_head = [ln for ln in refusal[0].split(b"\r\n") if not ln.lower().startswith((b"connection:", b"keep-alive:"))]
            row["status"], how = 400, "too long for every server"
            try:
                sock.sendall(b"\r\n".join(out_head) + b"\r\nConnection: close\r\n\r\n" + refusal[1])
            except OSError:
                pass
        if not row["status"]:
            code, obj = error(503, "no server of %s took the request right now (%s)" % (
                share.model, ", ".join("%s: %s" % (s.name, s.why or "busy") for s in share.servers) or "no servers in the config"),
                "server_error")
            row["status"], how = 503, "no server took it"
            try:
                answer(sock, code, obj)
            except OSError:
                pass
        row.update({"end": how, "took": round(time.time() - t0, 2)})
        with share.lock:
            share.totals["requests"] += 1
            share.totals["retried"] += 1 if len(row["tried"]) > 1 else 0
            share.recent.append(row)
        log("%s %s -> %s %s %s, %d tokens (about %d read already), %.1f s%s%s" % (
            who, path, row.get("server") or "-", row["status"], how, row["tokens"], row.get("held", 0), row["took"],
            ", %s out" % row["out"] if row.get("out") is not None else "",
            ", %s cached" % row["cached"] if row.get("cached") is not None else ""))

    def relay(self, share, s, target, headers, body, chain, row):
        """Send the request to one server and its answer back.  "retry": it did not take it, try another one
        (nothing reached the client yet); "bigger": too long for its context; "done"; "client left"; "broken"."""
        client, sent = self.request, [False]
        try:
            up = socket.create_connection((s.host, s.port), timeout=5)
        except OSError as e:
            share.down(s, "does not answer (%s)" % (e.strerror or e.__class__.__name__))
            return "retry"
        try:
            up.settimeout(None)
            lines = ["POST %s HTTP/1.1" % target, "Host: %s:%d" % (s.host, s.port)]
            lines += ["%s: %s" % (k, v) for k, v in headers if k.lower() not in HOP]
            if s.key:
                lines.append("Authorization: Bearer %s" % s.key)
            lines += ["Content-Length: %d" % len(body), "Connection: close", "", ""]
            up.sendall("\r\n".join(lines).encode("latin-1") + body)
            buf = b""
            while b"\r\n\r\n" not in buf:
                r, _, _ = select.select([up, client], [], [], 600)
                if client in r and client_gone(client):
                    return "client left"
                if up in r:
                    chunk = up.recv(65536)
                    if not chunk:
                        share.down(s, "closed the connection without an answer")
                        return "retry"
                    buf += chunk
                if len(buf) > HEAD_MAX:
                    return "broken"
            head, rest = buf.split(b"\r\n\r\n", 1)
            status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
            try:
                status = int(status_line.split(" ")[1])
            except (IndexError, ValueError):
                return "broken"
            if status in (502, 503, 504):
                return "retry"
            if status == 400 and chain is not None:
                rest = read_small(up, head, rest)
                if any(w in rest for w in TOO_LONG) and any(x.alive and x.ctx > s.ctx for x in share.servers):
                    row["refusal"] = (head, rest)              # what the app gets if no larger server takes it
                    return "bigger"
            if 200 <= status < 300 and chain:
                share.index.note(s.bit, chain)
            row["status"] = status
            out_head = [ln for ln in head.split(b"\r\n") if not ln.lower().startswith((b"connection:", b"keep-alive:"))]
            sent[0] = True
            client.sendall(b"\r\n".join(out_head) + b"\r\nConnection: close\r\n\r\n" + rest)
            tail, got = bytearray(rest[-16384:]), len(rest)          # the end of the answer: its usage figures
            m = re.search(br"(?im)^content-length:\s*(\d+)", head)
            length = int(m.group(1)) if m else None
            chunked = re.search(br"(?im)^transfer-encoding:.*chunked", head) is not None

            def complete():               # the whole answer has passed (the app may close at once, and that is fine)
                return (length is not None and got >= length) or (chunked and (tail.endswith(b"\r\n0\r\n\r\n") or tail == b"0\r\n\r\n"))
            while not complete():
                r, _, _ = select.select([up, client], [], [], 600)
                if up in r:
                    chunk = up.recv(65536)
                    if not chunk:
                        break
                    try:
                        client.sendall(chunk)
                    except OSError:
                        return "client left"
                    got += len(chunk)
                    tail += chunk
                    if len(tail) > 131072:
                        del tail[:-16384]
                    continue
                if client in r and client_gone(client):
                    return "client left"
            row.update(usage_of(bytes(tail[-16384:])))
            got = learn_timings(s, bytes(tail[-16384:]))
            if got.get("prompt_n") is not None:
                row["read"] = int(got["prompt_n"])          # what it read: the cached part is not in it
            return "done"
        except OSError:
            return "broken" if sent[0] else "retry"
        finally:
            try:
                up.close()
            except OSError:
                pass


def client_gone(sock):
    """True when the client closed its side (it left).  Anything else it sends now is read and dropped."""
    try:
        return not sock.recv(4096)
    except OSError:
        return True


def read_small(up, head, rest):
    """The rest of a short error answer (it has a Content-Length)."""
    m = re.search(br"(?im)^content-length:\s*(\d+)", head)
    n = int(m.group(1)) if m else 0
    if not m or n > 65536:
        return rest
    up.settimeout(10)
    while len(rest) < n:
        chunk = up.recv(65536)
        if not chunk:
            break
        rest += chunk
    up.settimeout(None)
    return rest


class Router(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128


# ---------------------------------------------------------------- ./kit share

def alive(pid):
    try:
        with open("/proc/%d/cmdline" % int(pid), "rb") as f:
            words = f.read().split(b"\0")
    except (OSError, ValueError, TypeError):
        return False
    return b"share" in words and any(w.endswith(b"kit") for w in words)


def running():
    info = read_json(share_dir("server.json"))
    return info if info and alive(info.get("pid")) else None


def live_status(info, conf):
    """The running router's status, asked with the kit's own key; None when it does not answer."""
    try:
        c = HTTPConnection("127.0.0.1", int(info["port"]), timeout=3)
        c.request("GET", "/share/status", headers={"Authorization": "Bearer " + str(conf.get("kit_key") or "")})
        r = c.getresponse()
        d = json.loads(r.read().decode("utf-8", "replace")) if r.status == 200 else None
        c.close()
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def status_now(conf=None):
    """(the router's process info or None, its status or None): asked live, else the file it writes every 2 s."""
    info = running()
    if not info:
        return None, None
    st = live_status(info, conf) if conf and info.get("host") in ("0.0.0.0", "127.0.0.1", "::", "localhost") else None
    if st is None:
        st = read_json(share_dir("status.json"))
        st = st if st and st.get("pid") == info["pid"] else None
    return info, st


def address_of(info, conf, host=None):
    h = host or (info or {}).get("host") or conf.get("host") or "0.0.0.0"
    shown = socket.gethostname() if h in ("0.0.0.0", "::") else h
    return "http://%s:%d/v1" % ("[%s]" % shown if ":" in shown else shown, int((info or {}).get("port") or conf.get("port") or 8100))


def run_router(conf):
    host, port = conf.get("host") or "0.0.0.0", int(conf.get("port") or 8100)
    share = Share(conf)
    share.load_usage()                          # the last hour of each teammate, from before a restart
    try:
        srv = Router((host, port), Handler)
    except OSError as e:
        raise Stop("could not listen on %s:%d (%s). Another port: ./kit share init --port N --force, or edit %s"
                   % (host, port, e, conf_path()))
    srv.share = share
    share.conf_mtime = os.path.getmtime(conf_path()) if os.path.exists(conf_path()) else 0
    os.makedirs(share_dir(), exist_ok=True)
    write_json(share_dir("server.json"), {"pid": os.getpid(), "host": host, "port": port, "started": int(time.time())})
    t = threading.Thread(target=share.keep_up, args=(port, host))
    t.daemon = True
    t.start()
    log("router for %s on %s:%d, %d server(s): %s; %s" % (
        share.model, host, port, len(share.servers), ", ".join("%s %s" % (s.name, s.url) for s in share.servers),
        "keys of %s" % ", ".join(sorted(share.keys)) if share.keys else "no key needed (anyone on the network may use it)"))

    def off(*_a):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, off)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        share.stopping.set()
        srv.server_close()
        if (read_json(share_dir("server.json")) or {}).get("pid") == os.getpid():
            os.remove(share_dir("server.json"))
        log("the router is stopped")
    return 0


def probe(spec, model=""):
    """Ask one server now what the router would see, and say it.  model: the team's name."""
    QUIET[0] = True
    try:
        sh = Share({"servers": [], "model": model})
        srv = Server(spec)
        sh.servers = [srv]
        try:
            sh.poll(srv)
        except Exception as e:      # noqa: BLE001
            sh.down(srv, "answers in a way the router does not read (%s)" % e.__class__.__name__)
    finally:
        QUIET[0] = False
    if not srv.alive:
        say("  it does not serve yet: %s" % srv.why)
        return False
    say("  it answers: %s server%s, model %s%s, context %s tokens for each request%s, %s" % (
        srv.kind, " in router mode" if srv.router_mode else "", srv.model,
        "" if srv.loaded else " (not loaded now: the first request loads it)", srv.ctx or "unknown",
        " (from its command line)" if srv.ctx_guess else "",
        "%d slot(s), %s busy" % (srv.slots, "?" if srv.busy is None else srv.busy) if srv.slots else "slots unknown"))
    if srv.router_mode:
        say("  its other models: %s. The router uses %s%s; model = NAME in [server %s] chooses another."
            % (", ".join(srv.others) or "none", srv.model, " and sends that name" if srv.auto_model else "", srv.name))
    if srv.kind == "llama.cpp":
        say("  (the context above is what one request may use: llama-server's context of one slot, from -c and -np)")
    return True


def show(conf, info, st):
    say("%s, the name your team uses:  %s" % ("router" if info else "router (not running)", conf.get("model")))
    if info:
        say("  address:  %s   (process %d)" % (address_of(info, conf), info["pid"]))
    else:
        say("  start it:  ./kit share start --background   (it will answer on port %s)" % conf.get("port"))
    keys = conf.get("keys") or {}
    say("  teammates: %s" % (", ".join(sorted(keys)) if keys else "none: no key needed, anyone on the network may use it "
                                                                   "(./kit share key add <name> makes a key)"))
    rows = dict((s["name"], s) for s in (st or {}).get("servers") or [])
    say("  servers:")
    if not conf.get("servers"):
        say("    none yet:  ./kit share server add server1 http://127.0.0.1:8087")
    for spec in conf.get("servers") or []:
        s = rows.get(spec["name"])
        if spec.get("off"):
            say("    %-10s %s  off (off = yes in the config)" % (spec["name"], spec["url"]))
            continue
        if not s:
            say("    %-10s %s%s" % (spec["name"], spec["url"], "  (with a key)" if spec.get("key") else ""))
            continue
        if s["alive"]:
            busy = "%s of %d slot(s) busy" % (s["busy"] if s["busy"] is not None else "?", s["slots"]) if s["slots"] else "slots unknown"
            say("    %-10s %s  up (%s%s): %s%s%s, context %s, %s, %d engine(s), plans with %d tok/s reading, %s tok/s answering%s; "
                "sent %d" % (s["name"], s["url"], s.get("kind") or "?", ", router mode" if s.get("router_mode") else "", s["model"],
                             "" if s.get("loaded", True) else " (not loaded: the first request loads it)",
                             " (sent as %s)" % s["sends_model"] if s.get("sends_model") else "", s["context"], busy, s["engines"],
                             s["prefill"], s["decode"],
                             " (pinned)" if s["pinned"] else " (measured)" if s["measured"] else " (until it has measured)",
                             s["routed"]))
        else:
            say("    %-10s %s  DOWN: %s" % (s["name"], s["url"], s["why"]))
    if st:
        t = st["totals"]
        say("  context the team gets: %s tokens (the smallest server's)" % st["context"] if st["context"] else
            "  context: no server answers yet")
        say("  requests: %d, %d sent on to a second server, %d with a wrong key; %d message hashes remembered"
            % (t["requests"], t["retried"], t["refused"], st["remembered"]))
        for r in st["recent"][:8]:
            say("    %s %-8s %-22s -> %-8s %s %6d tokens%s, %5.1f s%s" % (
                time.strftime("%H:%M:%S", time.localtime(r["time"])), r["who"][:8], r["path"], r["server"] or "-", r["status"],
                r["tokens"], " (%d%% cached)" % (100 * r["cached"] // r["prompt"]) if r.get("cached") is not None and r.get("prompt") else "",
                r["took"], ", %s out" % r["out"] if r.get("out") is not None else ""))


def limits_in(conf, who):
    lim = dict((conf.get("limits") or {}).get("*") or {})
    lim.update((conf.get("limits") or {}).get(who) or {})
    return lim


def limit_text(lim):
    parts = []
    if lim.get("at_once"):
        parts.append("%d at once" % lim["at_once"])
    if lim.get("max_prompt"):
        parts.append("prompts up to %d tokens" % lim["max_prompt"])
    if lim.get("max_output"):
        parts.append("answers up to %d" % lim["max_output"])
    if lim.get("prefill_per_hour"):
        parts.append("%d read an hour" % lim["prefill_per_hour"])
    if lim.get("decode_per_hour"):
        parts.append("%d answered an hour" % lim["decode_per_hour"])
    return ", ".join(parts) or "no limits"


def pi_config(conf, st, name, address):
    keys = conf.get("keys") or {}
    if keys and name not in keys:
        raise Stop("no teammate %r. Teammates: %s (./kit share key add %s)" % (name, ", ".join(sorted(keys)), name))
    ctx = (st or {}).get("context") or int(conf.get("context") or 131072)
    lim = limits_in(conf, name or "anyone")
    if lim.get("max_prompt"):
        ctx = min(ctx, lim["max_prompt"])                    # Pi compacts before the router would refuse
    pics = bool(st and st.get("servers") and all(s.get("pictures") for s in st["servers"] if s.get("alive")))
    caps = [s.get("cap") for s in (st or {}).get("servers") or [] if s.get("cap")] + \
        ([lim["max_output"]] if lim.get("max_output") else [])
    return {"providers": {"hdx": {
        "baseUrl": address, "api": "openai-completions", "apiKey": keys.get(name, "none"),
        "compat": {"supportsDeveloperRole": False, "supportsStore": False, "maxTokensField": "max_tokens",
                   "supportsUsageInStreaming": True},
        "models": [{"id": conf.get("model"), "name": conf.get("model"), "reasoning": True,
                    "input": ["text", "image"] if pics else ["text"], "contextWindow": ctx,
                    "maxTokens": min([32768] + caps), "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0}}]}}}


def check(conf, info, who):
    import urllib.request
    keys = conf.get("keys") or {}
    if keys and who and who not in keys:
        raise Stop("no teammate %r" % who)
    key = keys.get(who) if who else conf.get("kit_key") or ""
    url = "http://127.0.0.1:%d/v1/chat/completions" % int(info["port"])
    body = json.dumps({"model": conf.get("model"), "stream": False, "max_tokens": 64, "temperature": 0.7,
                       "messages": [{"role": "user", "content": "Say hello to the team in one short sentence."}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    if key:
        req.add_header("Authorization", "Bearer " + key)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:     # noqa: BLE001
        raise Stop("the router did not answer well: %s" % e)
    took = time.time() - t0
    text = ""
    try:
        text = d["choices"][0]["message"].get("content") or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    st = live_status(info, conf) or {}
    last = next((r for r in st.get("recent") or [] if r.get("path") == "/v1/chat/completions" and r.get("who") == (who or "kit")), {})
    say("the router answered in %.1f s%s: %s" % (took, " (server %s)" % last["server"] if last.get("server") else "",
                                                 text.strip()[:200] or json.dumps(d)[:200]))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(prog="kit share", description="one model name for the team, in front of several servers")
    sub = ap.add_subparsers(dest="what")
    i = sub.add_parser("init", help="write the router's config")
    i.add_argument("--model", default="hdx-fast", help="the one name the team uses (default hdx-fast)")
    i.add_argument("--port", type=int, default=8100)
    i.add_argument("--host", default="0.0.0.0", help="default 0.0.0.0: the whole network")
    i.add_argument("--context", type=int, help="the context to tell the apps (default: the smallest server's)")
    i.add_argument("--force", action="store_true", help="write it again; servers and keys stay")
    sv = sub.add_parser("server", help="the servers behind the name")
    svs = sv.add_subparsers(dest="how")
    a = svs.add_parser("add")
    a.add_argument("name")
    a.add_argument("url", nargs="?", help="for example http://10.0.0.2:8087")
    a.add_argument("--instance", help="an instance of the kit on this machine instead of a URL: its port and key")
    a.add_argument("--key-file", help="a file with the key that server wants")
    a.add_argument("--no-key", action="store_true", help="it wants no key (takes out the one in the file)")
    a.add_argument("--model", help="the model name to send it (llama-server with several models); empty: the app's")
    a.add_argument("--prefill", type=float, help="tokens/s it reads at, to plan with (0: measure it)")
    a.add_argument("--decode", type=float, help="tokens/s it answers at, to plan with (0: measure it)")
    r = svs.add_parser("remove")
    r.add_argument("name")
    sc = svs.add_parser("check", help="ask the servers now what they are and how they are")
    sc.add_argument("name", nargs="?", default="")
    k = sub.add_parser("key", help="the teammates' keys")
    ks = k.add_subparsers(dest="how")
    ka = ks.add_parser("add")
    ka.add_argument("name")
    kr = ks.add_parser("remove")
    kr.add_argument("name")
    ks.add_parser("list")
    s = sub.add_parser("start", help="start the router")
    s.add_argument("--background", action="store_true")
    sub.add_parser("stop")
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    c = sub.add_parser("check", help="send one short request through the router")
    c.add_argument("--as", dest="who", help="with this teammate's key")
    p = sub.add_parser("pi", help="the models.json for Pi (~/.pi/agent/models.json) of one teammate")
    p.add_argument("name", nargs="?", default="")
    p.add_argument("--address", help="this machine's address as the teammates reach it (default: its host name)")
    sub.add_parser("log")
    sub.add_parser("config", help="print the config file (keys masked)")
    lm = sub.add_parser("limit", help="limits per teammate: ./kit share limit NAME|all --at-once 2 --decode-per-hour 200000")
    lm.add_argument("name", nargs="?", default="", help="a teammate, or all (the [limits] for everyone); none: list them")
    for k in LIMIT_KEYS:
        lm.add_argument("--" + k.replace("_", "-"), dest=k, type=int, metavar="N", help="0: no limit")
    md = sub.add_parser("mode", help="modes: which instances run here; ./kit share mode NAME switches to one")
    md.add_argument("verb", nargs="?", default="list", metavar="MODE|add|remove|list", help="a mode to switch to, or add, remove, list")
    md.add_argument("name", nargs="?", help="the mode, after add or remove")
    md.add_argument("--instances", help="add: the kit's instances on this machine in this mode, by commas")
    md.add_argument("--servers", help="add: the router's servers in this mode, by commas (the others are off); "
                                      "'-' takes the line out (the servers stay as they are)")
    md.add_argument("--about", help="add: a few words for the page")
    md.add_argument("--plan", action="store_true", help="say what the switch would do; change nothing")
    md.add_argument("--no-wait", action="store_true", help="start the instances and return; they load meanwhile")
    md.add_argument("--stop-others", action="store_true", help="also stop instances of no mode that hold the cards it needs")
    md.add_argument("--mock", action="store_true", help="a try: start the instances with Strata's mock engine (no cards, no model)")
    a = ap.parse_args(argv)
    what = a.what or "status"

    if what == "init":
        if not NAME.match(a.model):
            raise Stop("the model name takes letters, digits, '.', '_' and '-': not %r" % a.model)
        old = read_conf(need=False)
        if old and not a.force:
            raise Stop("there is a share config already: %s. Edit it, or --force sets the name, host and port in it "
                       "again (servers and keys stay)" % conf_path())
        if old:
            edit_conf("router", [("model", a.model), ("port", str(a.port)), ("host", a.host)] +
                      ([("context", str(a.context))] if a.context else []))
        else:
            new_conf(a.model, a.host, a.port, a.context)
        say("wrote %s: the name %s on port %d. Open it to see what it takes." % (conf_path(), a.model, a.port))
        say("next:  ./kit share server add server1 http://127.0.0.1:8087      (this machine's instance)")
        say("       ./kit share server add server2 http://<server2>:<port>     (the other server)")
        say("       ./kit share key add <teammate>                             (one key each; none: no key needed)")
        say("       ./kit share start --background")
        return 0
    if what == "mode":
        conf = read_conf()
        if a.verb == "list":
            say("modes, in %s:" % conf_path())
            show_modes(conf)
            return 0
        if a.verb in ("add", "remove"):
            if not a.name or not NAME.match(a.name) or a.name in MODE_WORDS:
                raise Stop("give the mode's name: letters, digits, '.', '_' and '-' (not add, remove or list)")
            if a.verb == "remove":
                if not drop_section("mode " + a.name):
                    raise Stop("no mode %r in %s" % (a.name, conf_path()))
                if conf.get("mode") == a.name:
                    edit_conf("router", [("mode", None)])
                say("mode %s removed (what runs keeps running)" % a.name)
                return 0
            old = next((x for x in conf["modes"] if x["name"] == a.name), None)
            items = [("about", " ".join(a.about.split()) or None)] if a.about is not None else []
            for f in ("instances", "servers"):
                v = getattr(a, f)
                if v is not None:
                    items.append((f, None if v.strip() in ("", "-") else ", ".join(w.strip() for w in v.split(",") if w.strip())))
            if not old and not a.instances and not a.servers:
                raise Stop("a new mode needs --instances (the kit's instances it runs here) or --servers")
            edit_conf("mode " + a.name, items)
            say("mode %s %s in %s" % (a.name, "changed" if old else "added", conf_path()))
            show_modes(read_conf())
            return 0
        return switch(conf, a.verb, wait=not a.no_wait, stop_others=a.stop_others, mock=a.mock, dry=a.plan)
    if what == "limit":
        conf = read_conf()
        info, stt = status_now(conf)
        users = (stt or {}).get("users") or {}
        if a.name:
            who = "*" if a.name in ("all", "everyone", "*") else a.name
            if who != "*" and who not in conf["keys"]:
                raise Stop("no teammate %r. Teammates: %s; all sets the limits of everyone" % (a.name, ", ".join(sorted(conf["keys"])) or "none"))
            given = [(k, getattr(a, k)) for k in LIMIT_KEYS if getattr(a, k) is not None]
            if given:
                for k, v in given:
                    if not 0 <= v <= LIMIT_MAX[k]:
                        raise Stop("--%s: a number from 0 (no limit) to %d" % (k.replace("_", "-"), LIMIT_MAX[k]))
                sec = "limits" if who == "*" else "limits " + who
                before = dict(conf["limits"].get(who) or {})
                now = dict(before)
                now.update((k, v) for k, v in given)
                if any(now.values()):
                    edit_conf(sec, [(k, str(v) if v else None) for k, v in given])
                else:
                    drop_section(sec)
                conf = read_conf()
                say("limits of %s now: %s%s" % ("everyone" if who == "*" else who, limit_text(limits_in(conf, who if who != "*" else "")),
                                                ". A running router takes them within 2 s." if info else ""))
                was = dict(given)
                if any((was[k] or 0) != ((before.get(k)) or 0) for k in ("max_prompt", "max_output") if k in was):
                    say("  the Pi config gets max_prompt and max_output: give %s a new one (./kit share pi %s)"
                        % ("each teammate" if who == "*" else who, who if who != "*" else "NAME"))
                return 0
        say("limits, in %s:" % conf_path())
        say("  %-12s %s" % ("everyone", limit_text(conf["limits"].get("*") or {})))
        for n in sorted(conf["keys"]) or ["anyone"]:
            u = users.get(n) or {}
            say("  %-12s %s%s" % (n, limit_text(limits_in(conf, n)),
                                  "   now: %d running, %d waiting; last hour: %d requests, %d read, %d answered, %d refused" % (
                                      u["running"], u["waiting"], u["requests_hour"], u["read_hour"], u["out_hour"], u["refused"]) if u else ""))
        if not info:
            say("  (the router does not run: no figures of the last hour)")
        return 0
    if what == "config":
        read_conf()
        say("# %s  (keys masked here; the file has them)" % conf_path())
        say(masked_text())
        return 0
    if what == "stop":                  # needs no config: a file broken by hand must not keep the router running
        info = running()
        if not info:
            say("no router of the kit runs here")
            return 0
        os.kill(info["pid"], signal.SIGTERM)
        for _ in range(40):
            if not alive(info["pid"]):
                break
            time.sleep(0.25)
        say("stopped the router (process %d). The servers behind it keep running." % info["pid"])
        return 0

    conf = read_conf()
    info, stt = status_now(conf)
    if what == "server":
        if a.how == "add":
            if not NAME.match(a.name):
                raise Stop("a server's name takes letters, digits, '.', '_' and '-': not %r" % a.name)
            key = None                          # None: as the file has it
            if a.instance:
                from . import serve, speed
                ic, _kit = serve.instance(a.instance)
                url, key = "http://127.0.0.1:%d" % int(ic.get("port") or 8087), speed.key_of(ic) or ""
            elif a.url:
                url = server_url(a.url)
            else:
                old = next((x for x in conf["servers"] if x["name"] == a.name), None)
                if not old:
                    raise Stop("give the server's address (for example http://10.0.0.2:8087) or --instance <name>")
                url = old["url"]
            if a.key_file:
                try:
                    key = open(a.key_file).read().strip()
                except OSError as e:
                    raise Stop("could not read %s (%s)" % (a.key_file, e.strerror))
                finally:              # the page's own key file (kitlib/ui.py) is read once
                    if os.path.dirname(os.path.abspath(a.key_file)) == share_dir() and os.path.basename(a.key_file).startswith(".key-"):
                        try:
                            os.remove(a.key_file)
                        except OSError:
                            pass
            if a.no_key:
                key = ""
            twin = next((x for x in conf["servers"] if x["name"] != a.name and x["url"] == url and not x["off"]), None)
            if twin:
                raise Stop("server %s has that address already: one address is one server (its engines are counted "
                           "from its own /metrics)" % twin["name"])
            items = [("url", url)]
            if key is not None:
                items.append(("key", key or None))
            if a.model is not None:
                items.append(("model", a.model or None))
            for f in ("prefill", "decode"):
                if getattr(a, f) is not None:
                    items.append((f, ("%g" % getattr(a, f)) if getattr(a, f) > 0 else None))
            edit_conf("server " + a.name, items)
            spec = next(x for x in read_conf()["servers"] if x["name"] == a.name)
            say("server %s: %s%s%s, in %s" % (a.name, url, ", with its key" if spec["key"] else "",
                                             ", sent the model name %s" % spec["model"] if spec["model"] else "", conf_path()))
            probe(spec, conf.get("model"))
            if info:
                say("  The running router takes it within 2 s.")
            return 0
        if a.how == "remove":
            if not drop_section("server " + a.name):
                raise Stop("no server %r in %s" % (a.name, conf_path()))
            say("server %s removed%s" % (a.name, "; requests running there finish" if info else ""))
            return 0
        if a.how == "check":
            for spec in conf["servers"]:
                if not a.name or spec["name"] == a.name:
                    say("server %s: %s%s" % (spec["name"], spec["url"], "  (off)" if spec["off"] else ""))
                    probe(spec, conf.get("model"))
            return 0
        raise Stop("./kit share server add <name> <url> | remove <name> | check [name]")
    if what == "key":
        keys = conf["keys"]
        if a.how == "add":
            if not NAME.match(a.name):
                raise Stop("a teammate's name takes letters, digits, '.', '_' and '-': not %r" % a.name)
            if a.name in ("kit", "anyone"):
                raise Stop("%r is a name the router uses itself (for ./kit share check, or for no key): choose another" % a.name)
            if a.name in keys:
                raise Stop("%s has a key already. To make a new one: ./kit share key remove %s, then add" % (a.name, a.name))
            key = "sk-%s-%s" % (re.sub(r"[^a-z0-9]", "", conf.get("model", "").lower())[:12] or "share", secrets.token_urlsafe(24))
            edit_conf("teammates", [(a.name, key)])
            say("a key for %s, written in %s. Give it only to them; ./kit share pi %s prints their Pi config with it."
                % (a.name, conf_path(), a.name))
            say("  %s" % key)
            return 0
        if a.how == "remove":
            if a.name not in keys:
                raise Stop("no teammate %r" % a.name)
            drop_section("limits " + a.name)
            edit_conf("teammates", [(a.name, None)])
            say("%s's key is removed%s" % (a.name, "; with no key left, anyone on the network may use the router" if len(keys) == 1 else ""))
            return 0
        for n in sorted(keys):
            say("  %-16s %s" % (n, mask(keys[n])))
        if not keys:
            say("no keys: anyone on the network may use the router (./kit share key add <name>)")
        return 0
    if what == "start":
        if info:
            say("the router runs already (process %d): %s" % (info["pid"], address_of(info, conf)))
            return 0
        if not conf.get("servers"):
            raise Stop("the config has no server yet: ./kit share server add server1 http://127.0.0.1:8087")
        if not a.background:
            return run_router(conf)
        os.makedirs(share_dir(), exist_ok=True)
        logf = open(share_dir("share.log"), "ab")
        env = dict(os.environ, KIT_SHARE_CONF=conf_path(), KIT_OUT=out_dir())     # as found here: the router runs in the kit's folder
        pr = subprocess.Popen([sys.executable, os.path.join(ROOT, "kit"), "share", "start"], stdout=logf, stderr=subprocess.STDOUT,
                              stdin=subprocess.DEVNULL, cwd=ROOT, start_new_session=True, env=env)
        for _ in range(40):
            time.sleep(0.25)
            got = running()
            if got and got.get("pid") == pr.pid:
                say("the router runs (process %d): %s, the name %s" % (pr.pid, address_of(got, conf), conf.get("model")))
                say("  ./kit share status shows the servers; ./kit share stop ends it.  Its log: %s" % share_dir("share.log"))
                return 0
            if pr.poll() is not None:
                break
        tail = open(share_dir("share.log"), "rb").read()[-600:].decode("utf-8", "replace").strip().splitlines()[-3:]
        raise Stop("the router did not start:\n  " + "\n  ".join(tail))
    if what == "status":
        if a.json:
            say(json.dumps(stt or {"running": False}, indent=1))
            return 0
        show(conf, info, stt)
        return 0
    if what == "check":
        if not info:
            raise Stop("the router does not run: ./kit share start --background")
        return check(conf, info, a.who)
    if what == "pi":
        keys = conf.get("keys") or {}
        if keys and not a.name:
            raise Stop("whose config? ./kit share pi <teammate>  (teammates: %s)" % ", ".join(sorted(keys)))
        out = pi_config(conf, stt, a.name, address_of(info, conf, a.address and a.address.split(":")[0]))
        say(json.dumps(out, indent=2))
        return 0
    if what == "log":
        try:
            text = open(share_dir("share.log"), "rb").read()[-8000:].decode("utf-8", "replace")
            say(text.split("\n", 1)[1] if len(text) >= 8000 and "\n" in text else text)
        except OSError:
            say("no log yet")
        return 0
    raise Stop("unknown: ./kit share help")
