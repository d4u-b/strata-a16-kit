"""The kit's commands."""
import argparse
import sys

from . import core
from .core import Stop, say

HELP = """strata-a16-kit

  ./kit doctor                      check this machine: podman, images, cards, driver, disk
  ./kit source status               the upstream pin, the patches, whether the applied tree is current
  ./kit source apply [--with NAME]  upstream + patches -> out/src/<release>  (stops at a patch that fails)
  ./kit source update <tag>         move to another Strata release and try the patches on it
  ./kit source refresh              write the patches again from the work branch, after fixing a conflict
  ./kit image build|save|load|list  the build and run images (built on the laptop, loaded on the server)
  ./kit build [--geometry G]        compile the engine(s) and assemble out/releases/<release>
  ./kit release list|show           what is built
  ./kit model list|check|lock|prepare|config <name>   GGUF files -> what the engine loads
  ./kit serve plan|start|stop|status|logs <instance>  run a release on the cards (plan: show, start nothing)
  ./kit tune <instance> [name=value ...]  the engine's settings: show or change them (--list: what each does)
  ./kit speed <instance> [--try '...']    test its speed, as it is and with other settings; the config stays as it is
  ./kit bundle [--images] [--release]  everything to carry to the other machine, as files (4 GB, once)
  ./kit sync make|apply|status|forget  after that: one small file with only what the other machine lacks
  ./kit round ...                   a measurement round with the harness (--releases OLD,NEW: two releases side by side)
  ./kit ui [--background|--stop]    the same commands as a web page (docs/UI.md)
  ./kit share init|server|key|limit|start|stop|status|check|pi|config|mode   one model name for the team, in front of
                                    Strata and llama-server servers; modes switch this machine's instances (docs/SHARE.md)

  -v before the command prints every command the kit runs.  Details: README.md, docs/
"""


def main(argv):
    if argv and argv[0] == "-v":
        core.VERBOSE[0] = True
        argv = argv[1:]
    if not argv or argv[0] in ("help", "-h", "--help"):
        say(HELP)
        return 0
    cmd, rest = argv[0], argv[1:]
    try:
        if cmd == "source":
            return source(rest)
        if cmd == "doctor":
            from . import doctor
            return doctor.main(rest)
        if cmd == "image":
            from . import images
            return images.main(rest)
        if cmd == "build":
            from . import build
            return build.main(rest)
        if cmd == "release":
            from . import build
            return build.release_main(rest)
        if cmd == "model":
            from . import models
            return models.main(rest)
        if cmd == "serve":
            from . import serve
            return serve.main(rest)
        if cmd == "tune":
            from . import tune
            return tune.main(rest)
        if cmd == "speed":
            from . import speed
            return speed.main(rest)
        if cmd == "bundle":
            from . import bundle
            return bundle.main(rest)
        if cmd == "sync":
            from . import sync
            return sync.main(rest)
        if cmd == "ui":
            from . import ui
            return ui.main(rest)
        if cmd == "share":
            from . import share
            return share.main(rest)
        if cmd == "round":
            from . import rounds
            return rounds.main(rest)
        raise Stop("unknown command %r. Run ./kit help" % cmd)
    except Stop as e:
        say("kit: %s" % e)
        return 1
    except KeyboardInterrupt:
        say("kit: stopped")
        return 130
    except BrokenPipeError:                      # ./kit tune --list | head
        sys.stdout = open("/dev/null", "w")
        return 0


def source(argv):
    from . import source as src
    ap = argparse.ArgumentParser(prog="kit source")
    sub = ap.add_subparsers(dest="what")
    sub.add_parser("status")
    a = sub.add_parser("apply")
    a.add_argument("--with", dest="with_optional", action="append", default=[], metavar="NAME")
    u = sub.add_parser("update")
    u.add_argument("ref")
    sub.add_parser("refresh")
    args = ap.parse_args(argv)
    if args.what == "apply":
        src.apply(tuple(args.with_optional))
    elif args.what == "update":
        src.update(args.ref)
    elif args.what == "refresh":
        src.refresh()
    else:
        src.status()
    return 0
