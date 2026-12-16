"""A measurement round: the A/B harness (harness/a16_ab.py) in a throwaway container, on an instance's config.

The harness starts and stops Strata's server itself, once per setting, on its own port.  It needs the cards free:
stop the instance that serves on them first.  Results go to <data>/rounds/<name>.

    ./kit round <instance> --name r15 -- --arms base,m_fast --rounds 3 --sample --long
    ./kit round <instance> -- --list

A new Strata release against the one in use: the same arms on each, one after the other, then the two side by side
(also in <data>/rounds/<name>-<new release>/compare.md).  --pause stops the kit's instances that hold cards first and starts
them again at the end.

    ./kit round <instance> --releases 0.2.30-a16.1,0.2.32-a16.1 --pause --name r15 -- --stage update --rounds 3 --sample --long
"""
import argparse
import datetime
import importlib.util
import os

from .core import ROOT, Stop, data_dir, models_dir, need_image, podman, release_name, run, say, task_label
from . import build
from . import serve
from .serve import CARDS, ROUND, card_args, cards_here, choose_cards, instance


def main(argv):
    extra = []
    if "--" in argv:
        i = argv.index("--")
        argv, extra = argv[:i], argv[i + 1:]
    ap = argparse.ArgumentParser(prog="kit round")
    ap.add_argument("instance")
    ap.add_argument("--name", help="the round's folder under <data>/rounds (default: the date and time)")
    ap.add_argument("--release")
    ap.add_argument("--releases", metavar="OLD,NEW", help="the same round on each release in turn, then the two side by side")
    ap.add_argument("--pause", action="store_true", help="stop the kit's instances that hold cards (this one too) while the round "
                    "runs, and start them again after it (also when the round fails)")
    ap.add_argument("--mock", action="store_true", help="a dry run of the harness with Strata's mock engine, no cards")
    ap.add_argument("--force", action="store_true", help="run even when the cards hold memory already")
    a = ap.parse_args(argv)
    cfg, kit = instance(a.instance)
    rels = [x.strip() for x in (a.releases or "").split(",") if x.strip()]
    if a.releases and (len(rels) != 2 or rels[0] == rels[1] or a.release):
        raise Stop("--releases takes two different releases, OLD,NEW (./kit release list), and not --release with it")
    for rel in rels:
        build.need_release(rel, None if a.mock else kit.get("geometry"))
    name = a.name or datetime.datetime.now().strftime("round-%Y%m%d-%H%M%S")
    paused = []
    if a.pause and "--list" not in extra:
        held = set(v for v in serve.claims().values() if not v.startswith("round "))
        held.add(a.instance)
        for n in sorted(held):
            c = serve.container(n)
            if c and c["ours"] and c["status"] == "running":
                paused.append((n, c["release"] or None, c["cards"] == "none"))
        for n, rel, _mock in paused:
            say("--pause: stopping %s (release %s) for the round; it starts again at the end" % (n, rel))
            serve.stop(n)
    rc = 0
    try:
        if not rels:
            return one(a, cfg, kit, a.release or kit.get("release") or release_name(), name, extra)
        outs = []
        for rel in rels:
            rc = one(a, cfg, kit, rel, "%s-%s" % (name, rel), extra) or rc
            outs.append(data_dir("rounds", "%s-%s" % (name, rel)))
        if "--list" not in extra:
            text = compare(outs[0], outs[1], rels[0], rels[1])
            say(text)
            try:
                with open(os.path.join(outs[1], "compare.md"), "w") as fh:
                    fh.write(text + "\n")
            except OSError:
                pass
        return rc
    finally:
        for n, rel, mock in paused:
            say("--pause: starting %s again (release %s)" % (n, rel))
            try:
                serve.start(n, rel=rel, mock=mock, replace=True)
            except Stop as e:
                say("kit: %s did not start again: %s.  Start it by hand: ./kit serve start %s" % (n, e, n))


def one(a, cfg, kit, rel, name, extra):
    """One harness run on one release, into <data>/rounds/<name>."""
    rdir = build.need_release(rel, None if a.mock else kit.get("geometry"))
    image = need_image("run")
    listing = "--list" in extra                        # (a list starts no engine and needs no card)
    cards, host_gpus = [], []
    if not a.mock and not listing:
        card_args([])                                  # (a machine without cards: says so)
        host_gpus = choose_cards(a.instance, cfg, kit, a.force, replace=False) if cards_here() else []
        cards = card_args(host_gpus)
    out = data_dir("rounds", name)
    os.makedirs(out, exist_ok=True)
    cmd = [podman(), "run", "--rm"] + task_label() + ["--network", "host", "--security-opt", "label=disable", "--entrypoint", "sh",
           "--label", "%s=%s" % (CARDS, ",".join(str(g) for g in host_gpus) or "none"), "--label", "%s=%s" % (ROUND, name),
           "-v", "%s:/release:ro" % rdir, "-v", "%s:/models:ro" % models_dir(), "-v", "%s:/data" % data_dir(),
           "-v", "%s:/harness:ro" % os.path.join(ROOT, "harness"), "-e", "PYTHONDONTWRITEBYTECODE=1", "-w", "/data/rounds/" + name
           ] + cards + [image, "-c", 'exec python /harness/a16_ab.py "$@"', "a16_ab",
                        "--config", "/data/configs/%s.json" % a.instance, "--python", "/venv/bin/python",
                        "--server", "/release/terminal/serve/server.py", "--own-engine", "--out", "/data/rounds/" + name] + (
        ["--engine", "mock"] if a.mock else []) + extra
    if not listing:
        say("round %s on release %s%s: results in %s" % (
            name, rel, ", host card(s) " + ",".join(str(g) for g in host_gpus) if host_gpus else "", out))
    return run(cmd, check=False)


def harness():
    spec = importlib.util.spec_from_file_location("a16_ab", os.path.join(ROOT, "harness", "a16_ab.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def compare(old_dir, new_dir, old, new):
    """The arms of two rounds side by side: speed, memory, and whether the text stayed the same."""
    h = harness()
    recs = []
    for d in (old_dir, new_dir):
        p = os.path.join(d, "results.jsonl")
        recs.append(h.load_recs(p) if os.path.exists(p) else [])
    arms = []
    for r in recs[1]:
        if r["arm"] not in arms and any(x["arm"] == r["arm"] for x in recs[0]):
            arms.append(r["arm"])
    if not arms:
        return "no arm ran on both releases (see the two rounds' summary.md)"

    def pct(a, b):
        return "%+.1f%%" % (100.0 * (b - a) / a) if a and b else "-"

    def num(v):
        return "%.1f" % v if v else "-"
    rows = ["%s against %s, the same arms (medians; the text compared is the one-request answers, prompt by prompt)" % (new, old), "",
            "| arm | 1 request tok/s | change | 4 requests tok/s | change | max MiB on a card | text = base (%s / %s) | text the same on both |"
            % (old, new), "|---|---|---|---|---|---|---|---|"]
    for arm in arms:
        st = [h.arm_stats(rr, arm, *h.base_hashes(rr)) for rr in recs]
        sha = [dict(((r["round"], s["prompt"], s["rep"]), s["sha"]) for r in rr if r["arm"] == arm and not r.get("error")
                    for s in r["single"]) for rr in recs]
        both = [k for k in sha[0] if k in sha[1]]
        same = sum(sha[0][k] == sha[1][k] for k in both)
        mem = [int(max(x["mem"].values())) if x["mem"] else None for x in st]
        rows.append("| %s | %s -> %s | %s | %s -> %s | %s | %s -> %s | %s / %s | %s |" % (
            arm, num(st[0]["single"]), num(st[1]["single"]), pct(st[0]["single"], st[1]["single"]),
            num(st[0]["agg"]), num(st[1]["agg"]), pct(st[0]["agg"], st[1]["agg"]),
            mem[0] or "-", mem[1] or "-",
            "%d/%d" % st[0]["same"] if st[0]["same"][1] else "-", "%d/%d" % st[1]["same"] if st[1]["same"][1] else "-",
            "%d/%d" % (same, len(both)) if both else "-"))
        failed = [x["n"] - x["ok"] for x in st]
        if any(failed):
            rows.append("|   %s: starts that failed: %d on %s, %d on %s | | | | | | | |" % (arm, failed[0], old, failed[1], new))
    rows += ["", "A new engine may round differently, so the text can differ between releases without being wrong. Within one "
             "release, an arm with the A16 switches must give base's text when base has them too."]
    return "\n".join(rows)
