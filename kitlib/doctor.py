"""Check this machine against what the kit needs.  Changes nothing, except one throwaway container per image."""
import glob
import os
import re
import shutil
import sys

from .core import ROOT, cfg, data_dir, image_id, image_ref, models_dir, out_dir, podman, role, run, say, site, strata_dir, task_label
from .serve import card_args, driver_file

MIN_DRIVER = (530, 30, 2)      # the oldest Linux driver that runs CUDA 12.1


def ver(text):
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(x or 0) for x in m.groups()) if m else ()


def main(argv):
    r = role()
    rows = []          # (ok: True / False / None for a note, what, detail)

    def add(ok, what, detail=""):
        rows.append((ok, what, detail))

    add(sys.version_info >= (3, 6), "python %d.%d runs the kit" % sys.version_info[:2], "3.6 or newer is needed")
    g = run(["git", "--version"], check=False, capture=True)
    add(bool(g) and ver(g) >= (2, 17, 0), g or "git", "2.17 or newer (worktrees, bundles)")
    for tool in ("tar", "sha256sum"):
        add(bool(shutil.which(tool)), tool, "")
    add(os.path.exists(os.path.join(strata_dir(), "engine", "CMakeLists.txt")), "strata/ submodule is filled",
        "git submodule update --init   (on the server: the bundle's unpack.sh does it)")
    p = run([podman(), "--version"], check=False, capture=True)
    add(bool(p) and ver(p) >= (4, 0, 0), p or "podman", "4.0 or newer, rootless")
    if p:
        info = run([podman(), "info", "--format", "{{.Host.Security.Rootless}} {{.Store.GraphDriverName}} {{.Host.CgroupsVersion}} {{.Store.GraphRoot}}"],
                   check=False, capture=True) or ""
        add(None, "podman: rootless/driver/cgroups/store", info)
        for kind in ("build", "run"):
            ref = image_ref(kind)
            have = image_id(ref)
            if kind == "build" and r == "server" and not have:       # a server that only runs releases needs none
                add(None, "build image %s is not here" % ref, "only needed to compile on this machine: ./kit image load <archive>")
                continue
            add(bool(have), "%s image %s" % (kind, ref),
                "./kit image build %s" % kind if r == "laptop" else "./kit image load <archive from the laptop>")
            if have:
                test = "cmake --version | head -1 && ninja --version && nvcc --version | tail -1" if kind == "build" else \
                    "python -c 'import sys, numpy; print(sys.version.split()[0], numpy.__version__)'"
                out = run([podman(), "run", "--rm"] + task_label() + ["--network", "none", "--security-opt", "label=disable", "--entrypoint", "sh",
                           ref, "-c", test], check=False, capture=True)
                add(bool(out), "a container of the %s image starts" % kind,
                    " / ".join((out or "").split("\n")) or "it does not start. On RHEL 8 with runc this can be the seccomp "
                    "error: put  seccomp_profile = \"unconfined\"  under [containers] in ~/.config/containers/containers.conf")
    free = shutil.disk_usage(os.path.dirname(out_dir()) if not os.path.exists(out_dir()) else out_dir()).free / 1e9
    add(free > 40, "%.0f GB free where the kit builds (%s)" % (free, out_dir()), "a build wants about 10 GB, the images 8 GB")
    add(None, "models folder", models_dir())
    add(None, "data folder", data_dir())
    if r == "server":
        devs = sorted(glob.glob("/dev/nvidia[0-9]*"))
        add(bool(devs), "cards: %d device file(s)" % len(devs), " ".join(devs))
        for dev in ("/dev/nvidiactl", "/dev/nvidia-uvm"):
            add(os.path.exists(dev), dev, "the driver's device file")
        for lib in ("libcuda.so.1", "libnvidia-ml.so.1"):
            add(bool(driver_file(lib)), "driver library %s" % lib, driver_file(lib) or "not found: set KIT_DRIVER_LIB_DIR in site.env")
        q = run(["nvidia-smi", "--query-gpu=index,name,driver_version,memory.used,memory.total", "--format=csv,noheader,nounits"],
                check=False, capture=True)
        add(bool(q), "nvidia-smi answers", "")
        for line in (q or "").splitlines():
            f = [x.strip() for x in line.split(",")]
            if len(f) == 5:
                add(ver(f[2]) >= MIN_DRIVER, "card %s: %s, driver %s, %s of %s MiB used" % (f[0], f[1], f[2], f[3], f[4]),
                    "CUDA 12.1 needs driver 530.30.02 or newer")
        ref = image_ref("run")
        if image_id(ref) and devs:
            try:
                n = [int(d[len("/dev/nvidia"):]) for d in devs]
                out = run([podman(), "run", "--rm"] + task_label() + ["--network", "none", "--security-opt", "label=disable", "--entrypoint", "sh"]
                          + card_args(n) + [ref, "-c", "nvidia-smi --query-gpu=index,name --format=csv,noheader | wc -l"],
                          check=False, capture=True)
                add(bool(out) and out.strip().isdigit() and int(out.strip()) == len(n),
                    "a container sees the cards", "%s of %d" % ((out or "none").strip(), len(n)))
            except Exception as e:  # noqa: BLE001
                add(False, "a container sees the cards", str(e))
    else:
        add(None, "this is the laptop role", "no cards are looked for; set KIT_ROLE=server in site.env to check them")
    bad = 0
    say("strata-a16-kit doctor (%s role)" % r)
    for ok, what, detail in rows:
        mark = "note" if ok is None else ("ok  " if ok else "FAIL")
        bad += ok is False
        say("  %s  %s%s" % (mark, what, ("   [%s]" % detail) if detail and (ok is not True or ok is None) else ""))
    say("%d problem(s)" % bad if bad else "everything the kit needs is here")
    return 1 if bad else 0
