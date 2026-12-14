"""A measurement round: the A/B harness (harness/a16_ab.py) in a throwaway container, on an instance's config.

The harness starts and stops Strata's server itself, once per setting, on its own port.  It needs the cards free:
stop the instance that serves on them first.  Results go to <data>/rounds/<name>.

    ./kit round <instance> --name r15 -- --arms base,m_fast --rounds 3 --sample --long
    ./kit round <instance> -- --list
"""
import argparse
import datetime
import os

from .core import ROOT, Stop, data_dir, models_dir, need_image, podman, release_name, run, say, task_label
from . import build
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
    ap.add_argument("--mock", action="store_true", help="a dry run of the harness with Strata's mock engine, no cards")
    ap.add_argument("--force", action="store_true", help="run even when the cards hold memory already")
    a = ap.parse_args(argv)
    cfg, kit = instance(a.instance)
    rel = a.release or kit.get("release") or release_name()
    rdir = build.need_release(rel, None if a.mock else kit.get("geometry"))
    image = need_image("run")
    listing = "--list" in extra                        # (a list starts no engine and needs no card)
    cards, host_gpus = [], []
    if not a.mock and not listing:
        card_args([])                                  # (a machine without cards: says so)
        host_gpus = choose_cards(a.instance, cfg, kit, a.force, replace=False) if cards_here() else []
        cards = card_args(host_gpus)
    name = a.name or datetime.datetime.now().strftime("round-%Y%m%d-%H%M%S")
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
