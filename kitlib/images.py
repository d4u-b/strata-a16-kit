"""The build image and the run image.  Built on the laptop, carried as files, loaded on the server."""
import argparse
import os
import shutil
import tempfile

from .core import ROOT, Stop, cfg, image_id, image_ref, out_dir, podman, read_json, requirements_files, requirements_hash, \
    role, run, say, sha256_file, strata_dir, write_json

KINDS = ("build", "run")


def kinds(arg):
    return KINDS if arg in (None, "all") else (arg,)


def build(kind, base=None):
    if role() == "server" and not os.environ.get("KIT_FORCE_IMAGE_BUILD"):
        raise Stop("images are built on the laptop: this server's container storage cannot build or commit one. "
                   "Carry the archive over and run ./kit image load <file>")
    c = cfg()["images"][kind]
    ref = image_ref(kind)
    ctx = tempfile.mkdtemp(prefix="kit-image-")
    try:
        term = os.path.join(strata_dir(), "terminal")
        if kind == "build":
            shutil.copy(os.path.join(term, "requirements-build.txt"), ctx)
        else:
            for p in requirements_files():
                shutil.copy(p, ctx)
        cmd = [podman(), "build", "-f", os.path.join(ROOT, c["file"]), "-t", ref,
               "--label", "strata-a16.kind=%s" % kind, "--label", "strata-a16.version=%s" % c["version"]]
        if kind == "run":
            cmd += ["--label", "strata-a16.requirements=%s" % requirements_hash()]
        if base:
            cmd += ["--build-arg", "BASE=%s" % base]
        run(cmd + [ctx])
    finally:
        shutil.rmtree(ctx, ignore_errors=True)
    say("built %s  (%s)" % (ref, (image_id(ref) or "")[:12]))


def archive_base(kind):
    return out_dir("images", image_ref(kind).split("/", 1)[-1].replace(":", "_").replace("/", "_") + ".tar")


def archive_path(kind):
    """The saved archive of an image: <name>.tar.zst when it was packed with zstd, else <name>.tar."""
    base = archive_base(kind)
    return base + ".zst" if os.path.exists(base + ".zst") else base


def save(kind):
    ref = image_ref(kind)
    iid = image_id(ref)
    if not iid:
        raise Stop("%s is not built here: ./kit image build %s" % (ref, kind))
    base = archive_base(kind)
    os.makedirs(os.path.dirname(base), exist_ok=True)
    for old in (base, base + ".json", base + ".zst", base + ".zst.json"):
        if os.path.exists(old):
            os.remove(old)
    run([podman(), "save", "--format", "docker-archive", "-o", base, ref])
    path = base
    if shutil.which("zstd"):               # about half the size to carry; the server unpacks it with zstd again
        run(["zstd", "-q", "-T0", "-6", "--rm", base, "-o", base + ".zst"])
        path = base + ".zst"
    write_json(path + ".json", {"image": ref, "id": iid, "kind": kind, "sha256": sha256_file(path),
                                "bytes": os.path.getsize(path)})
    say("saved %s\n  %s  (%.1f GB)" % (ref, path, os.path.getsize(path) / 1e9))


def load(path):
    meta = read_json(path + ".json")
    if not meta:
        raise Stop("%s.json is missing: carry the archive together with its .json file" % path)
    say("checking %s" % os.path.basename(path))
    if sha256_file(path) != meta["sha256"]:
        raise Stop("%s is damaged (its checksum differs): copy it again" % path)
    if path.endswith(".zst"):
        if not shutil.which("zstd"):
            raise Stop("this archive is packed with zstd, which is not on this machine")
        import subprocess
        z = subprocess.Popen(["zstd", "-dc", "-q", path], stdout=subprocess.PIPE)
        rc = subprocess.call([podman(), "load"], stdin=z.stdout)
        z.stdout.close()
        if z.wait() != 0 or rc != 0:
            raise Stop("podman could not load %s" % path)
    else:
        run([podman(), "load", "-i", path])
    got = image_id(meta["image"])
    if not got:
        raise Stop("podman loaded the archive, but there is no image named %s now" % meta["image"])
    say("loaded %s  (%s)" % (meta["image"], got[:12]))
    if got != meta["id"]:
        say("  note: where it was saved its id was %s. The file's checksum was right, so the content is the same." % meta["id"][:12])


def listing():
    for kind in KINDS:
        ref = image_ref(kind)
        iid = image_id(ref)
        arch = archive_path(kind)
        say("%-5s %s   %s   %s" % (kind, ref, ("here, id " + iid[:12]) if iid else "NOT here",
                                    ("archive: " + arch) if os.path.exists(arch) else "no archive"))


def main(argv):
    ap = argparse.ArgumentParser(prog="kit image")
    sub = ap.add_subparsers(dest="what")
    b = sub.add_parser("build")
    b.add_argument("kind", nargs="?", choices=KINDS + ("all",))
    b.add_argument("--base", help="another base image (default: the one in the Containerfile)")
    s = sub.add_parser("save")
    s.add_argument("kind", nargs="?", choices=KINDS + ("all",))
    lo = sub.add_parser("load")
    lo.add_argument("file", nargs="+")
    sub.add_parser("list")
    a = ap.parse_args(argv)
    if a.what == "build":
        for k in kinds(a.kind):
            build(k, a.base)
    elif a.what == "save":
        for k in kinds(a.kind):
            save(k)
    elif a.what == "load":
        for f in a.file:
            load(f)
    else:
        listing()
    return 0
