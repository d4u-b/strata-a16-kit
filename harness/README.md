# Measuring

`a16_ab.py` is the A/B harness that produced rounds 4 to 14. It starts Strata's server once per setting ("arm"),
sends the same requests to each, and writes speed, card use, memory and a hash of each answer.

```sh
./kit round <instance> -- --list                                   # the arms and what each sets
./kit serve stop <instance>                                        # a round needs the cards
./kit round <instance> --name r15 -- --arms base,m_fast --rounds 3 --sample --long
./kit serve start <instance>
```

The kit runs the harness in a container of the run image, with the release, the cards and the data folder, on the
instance's config. The harness uses its own port (18095) and writes only to `<data>/rounds/<name>`.

What makes a round worth reading:

- A quiet server. One other client during a round spoils it. Judge by clean rounds only.
- `--sample`. Requests with a temperature, as real clients send them.
- `--long`. Two long conversations (about 100K and 55K tokens): the real workload here is long reused
  conversations, one or two at a time.
- Three rounds or more. The first request after a start comes out at one of two speeds.

`probe.py` shows the cards and the server at a glance. `pcie_probe.py` measures the links between the cards.
Both run on the host with Python 3.6 or newer.

A dry run without cards, to try the harness itself: `./kit round <instance> --mock -- --arms base --rounds 1`.
