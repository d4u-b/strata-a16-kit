"""CPU cores of their own for instances that share a machine.

Two engines on one machine each place their host thread and their pool workers as if they were alone: on the same
cores (Strata's pool takes one logical CPU per physical core of the cards' NUMA node, up to 32, and the host thread
the first core).  Their workers then spin on each other's cores.  With "cpu_cores" in <instance>.kit.json the kit
gives an instance that many whole physical cores (with their SMT siblings) on the NUMA node of its cards, none that
another running instance of the kit holds, and starts its server under taskset.  Strata's pool keeps to the CPUs the
process may run on (it plans its host thread, workers and the core it keeps free inside them), as Strata's own router
does for its engines (serve/replicas.py).  Without "cpu_cores" nothing changes: no taskset, every CPU.

Linux only; the topology is read from /sys (sys_root, for the tests)."""
import glob
import os

from .core import Stop, podman, run

LABEL = "strata-a16.cpus"           # the CPUs a container of the kit runs on (a list), or "all"


def cpu_list(text):
    """'0-3,8,10-14:2' -> [0, 1, 2, 3, 8, 10, 12, 14]."""
    out = []
    for part in str(text).strip().split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if ":" in part:
            part, s = part.split(":", 1)
            step = int(s)
        if "-" in part:
            a, b = part.split("-", 1)
            out += list(range(int(a), int(b) + 1, max(1, step)))
        else:
            out.append(int(part))
    return out


def short(cpus):
    """[1, 3, 5, 7, 81, 83] -> '1-7:2,81-83:2' (for messages; taskset gets the plain list)."""
    cpus = sorted(set(cpus))
    parts, i = [], 0
    while i < len(cpus):
        j = i
        step = cpus[i + 1] - cpus[i] if i + 1 < len(cpus) else 1
        while j + 1 < len(cpus) and cpus[j + 1] - cpus[j] == step:
            j += 1
        if j - i >= 2:
            parts.append("%d-%d%s" % (cpus[i], cpus[j], "" if step == 1 else ":%d" % step))
            i = j + 1
        else:
            parts.append(str(cpus[i]))
            i += 1
    return ",".join(parts)


def read(path):
    with open(path) as fh:
        return fh.read().strip()


def topology(sys_root="/sys", allowed=None):
    """([[cpus of one physical core], ...] sorted by their first CPU, {cpu: NUMA node}) for the CPUs this process may
    run on."""
    allowed = sorted(allowed if allowed is not None else os.sched_getaffinity(0))
    node_of = {}
    for d in glob.glob(os.path.join(sys_root, "devices/system/node/node[0-9]*")):
        try:
            for c in cpu_list(read(os.path.join(d, "cpulist"))):
                node_of[c] = int(os.path.basename(d)[4:])
        except (OSError, ValueError):
            continue
    cores = {}
    for c in allowed:
        t = os.path.join(sys_root, "devices/system/cpu/cpu%d/topology" % c)
        try:
            key = (int(read(t + "/physical_package_id")), int(read(t + "/core_id")))
        except (OSError, ValueError):
            key = ("cpu", c)                     # (no topology: every CPU is a core of its own)
        cores.setdefault(key, []).append(c)
    return sorted((sorted(v) for v in cores.values()), key=min), node_of


def bus_ids():
    """{host card: PCI address} from nvidia-smi ({} when it cannot be asked)."""
    out = run(["nvidia-smi", "--query-gpu=index,pci.bus_id", "--format=csv,noheader"], check=False, capture=True)
    got = {}
    for line in (out or "").splitlines():
        try:
            i, b = [x.strip() for x in line.split(",", 1)]
            got[int(i)] = b
        except ValueError:
            continue
    return got


def card_nodes(host_gpus, sys_root="/sys", ids=None):
    """The NUMA nodes of these host cards (empty when not known)."""
    ids = bus_ids() if ids is None else ids
    nodes = set()
    for g in host_gpus:
        b = ids.get(int(g))
        if not b or ":" not in b:
            continue
        dom, rest = b.split(":", 1)                # nvidia-smi: 00000000:3B:00.0; sysfs: 0000:3b:00.0
        try:
            n = int(read(os.path.join(sys_root, "bus/pci/devices", "%04x:%s" % (int(dom, 16), rest.lower()), "numa_node")))
        except (OSError, ValueError):
            continue
        if n >= 0:
            nodes.add(n)
    return nodes


def held(name=None):
    """{instance: [CPUs]} of the kit's running containers that were given CPUs, but `name`'s own."""
    out = run([podman(), "ps", "--format", "{{index .Labels \"strata-a16.instance\"}}|{{index .Labels \"%s\"}}" % LABEL],
              check=False, capture=True)
    got = {}
    for line in (out or "").splitlines():
        inst, cpus = (line.split("|") + [""])[:2]
        if inst and inst != name and cpus and cpus != "all":
            try:
                got[inst] = cpu_list(cpus)
            except ValueError:
                continue
    return got


def choose(n, host_gpus, holders, sys_root="/sys", allowed=None, ids=None):
    """`n` whole physical cores on the NUMA node of the cards, none of the holders'.  Returns (CPUs, where)."""
    cores, node_of = topology(sys_root, allowed)
    nodes = card_nodes(host_gpus, sys_root, ids) if host_gpus else set()
    pool = [c for c in cores if not nodes or node_of.get(c[0]) in nodes]
    if nodes and not pool:                          # (the node's CPUs are not ours to use: take any)
        pool, nodes = cores, set()
    where = "NUMA node %s (the node of its cards)" % ",".join(str(x) for x in sorted(nodes)) if nodes else "this machine"
    taken = set(c for v in holders.values() for c in v)
    free = [c for c in pool if not set(c) & taken]
    if n > len(free):
        who = ", ".join("%s %d" % (k, len([c for c in pool if set(c) & set(v)])) for k, v in sorted(holders.items())
                        if [c for c in pool if set(c) & set(v)])
        raise Stop("it is set to %d CPU cores, and %s has %d, %d of them free%s. Give it fewer "
                   "(--cpu-cores N, on the page: CPU cores), or stop the other instance first."
                   % (n, where, len(pool), len(free), " (held: %s)" % who if who else ""))
    return sorted(c for core in free[:n] for c in core), where


def cores_text(kit):
    n = kit.get("cpu_cores")
    return "%d cores of the node of its cards, chosen at start" % int(n) if n else "every CPU (Strata places its threads)"


def setting(value):
    """--cpu-cores N|all -> an int, or None for all."""
    v = str(value).strip().lower()
    if v in ("all", "0", ""):
        return None
    try:
        n = int(v)
    except ValueError:
        raise Stop("--cpu-cores takes a number of physical cores or all, not %r" % value)
    if not 1 <= n <= 1024:
        raise Stop("--cpu-cores takes 1 to 1024 cores, or all")
    return n
