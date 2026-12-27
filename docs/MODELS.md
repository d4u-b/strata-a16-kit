# Models

The engine does not load a GGUF file as it is published. Strata converts it first. The kit runs that conversion
with Strata's own tools, from the release that will serve the model, and writes down every step in a recipe.

## The sequence for a Qwen4 GGUF build

This is what Strata's own setup does for an ISTA-DASLab GSQ-RCO build (read from `terminal/setup.py` and
`strata_control/qwen4_family.py` of Strata 0.2.30), and what the recipe `qwen4-35b-a3b-gsq-rco-iq3_xxs` does:

| Step | Tool | From | Makes | Size |
|---|---|---|---|---|
| trunk | `tools/qwen4_split_gguf.py --gguf <shard 1> --out <trunk40.gguf>` | shard 1 | a view of the 40 model blocks, byte for byte | 15.1 GB |
| pack | `tools/iq_pack.py --gguf <trunk40.gguf> --out <pack> --compat-bf16` | the trunk | index, dense tensors, tokenizer, chat template | 1.8 GB |
| drafter | `tools/qwen4_mtp_rt.py --gguf <shard 1> --out <mtp-rt-blk40> --experts native` | shard 1 (block 40 is the draft layer) | the draft layer's runtime, plus `draft_vocab.bin` from `terminal/data` | 0.6 GB |
| profile | `qwen4_family.write_uniform_profile` | nothing | the uniform expert profile, 81,944 bytes | |

Used as they are, with no conversion: the n-gram table (`Qwen4-35B-A3B-ngram-BF16.gguf`, 41 GB, `--ple-gguf`) and
the picture file (`mmproj-…-BF16.gguf`, `strata-vision` reads it).

All steps run on the processor, with numpy only. No card and no network are needed.

Other models have other sequences. Qwen3.8-Flash-Next is `iq_pack.py` on shard 1, `tools/mtp_rt.py` for its
drafter, and its own picture file. Read upstream's setup for the model you add, do not guess: search `setup.py` for
the tool names.

## Where the source files are

Download the files once and put them anywhere under the models folder (`KIT_MODELS` in `site.env`). The kit looks
first where the recipe says (`<KIT_MODELS>/Qwen4/<file>`), then for a file of that name and size up to five
folders deep. `./kit model check <name>` prints where it found each one. Keep the published file names.

For `qwen4-35b-a3b-gsq-rco-iq3_xxs`, from `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF` at revision `57c1c9fe`:

| File | Size | Used for |
|---|---|---|
| `Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf` | 15,537,914,144 bytes | the model and its draft layer |
| `ngram/Qwen4-35B-A3B-ngram-BF16.gguf` | 40,960,917,696 bytes | the n-gram table (`--ple-gguf`) |
| `mmproj-Qwen4-35B-A3B-BF16.gguf` | 902,822,048 bytes | pictures |

Optional, for the DFlash2 drafter only (see docs/TUNE.md), from `RadixArk/Qwen4-35B-A3B-Dflash2` at revision
`e2d57346`, in `<KIT_MODELS>/Qwen4/dflash2/`: `model.safetensors` (790,326,352 bytes) and `config.json` (2,072
bytes). The step `dflash2` makes the 222.7 MB pack from them and checks it against the checksum Strata pins. When
they are not there the check says "optional" and the step is left out. The server needs only the pack, not them.

Shard 2 is not read with this recipe: the BF16 table takes its place, as in the config that was measured. A shard 1
downloaded before 2026-12-07 holds the earlier draft layer and has another size and checksum: the check says so.

## Stamps: when a file must be made again

Strata writes a stamp beside every prepared file: `.strata-prepared.json` in a folder, `<file>.prepared.json` beside
a file. It holds the tool, the tool's output version and what the file was made from. The kit writes the same
stamps, with Strata's own function, and asks Strata's own function whether a file is still good.

`./kit model check <name>` prints one line per file:

- `missing`: not made yet.
- `current`: made by a tool version this release accepts, from the source file that is here.
- `old`: this release needs a newer output of that tool. Upstream raised `REQUIRED` in `prepared_files.py`.
- `made from another source file`: the GGUF was replaced since.
- `there, without a stamp`: someone made it by hand. The kit takes it as it is.

`./kit model prepare <name>` runs the steps that are missing or old, and every step that reads a file it just
made again. Before it runs anything it reads each source file and compares its SHA-256 with the recipe (41 GB take
a few minutes; a right checksum is remembered, so this happens once per file). A step writes to a `.kit-part` name
and is moved in place only when the tool ended well, so a stopped run never leaves half a file in place of a good
one.

## Where files go

```
<KIT_MODELS>/                      what you downloaded. Mounted read-only. The kit never writes here.
<KIT_DATA>/prepared/<model>/       trunk40.gguf, mtp-rt-blk40/
<KIT_DATA>/packs/<model>/          the pack
<KIT_DATA>/profiles/               the uniform profile, and the measured one the engine saves while it runs
<KIT_DATA>/configs/<instance>.json the run config          <instance>.kit.json  release, cards, restart
<KIT_DATA>/logs/                   server and engine logs
<KIT_DATA>/rounds/                 measurement rounds
```

The prepared files do not depend on the A16 patches. They depend on the Strata version of the tools. Two releases
of the same Strata version share them.

## A new model

1. Download the files on the laptop and carry them to `<KIT_MODELS>/<folder>` on the server.
2. Copy the nearest recipe in `models/` to a new name. Set `geometry` (which engine), the `sources` (leave `bytes`
   and `sha256` out if you do not have them), the `prepare` steps as upstream's setup runs them, and the `config`.
3. `./kit model lock <name>` reads the files that are there and writes their sizes and checksums into the recipe.
   Compare them with the publisher's page. Commit the recipe.
4. `./kit model prepare <name> --dry-run` prints the steps. Without `--dry-run` it runs them.
5. `./kit model config <name> --instance <instance>` writes the config. Edit it as you like: the kit does not
   write over it again without `--force`.
6. `./kit serve start <instance>`.

A model of a new shape needs a new engine: add the shape to `geometries` in `kit.json` (the name is what Strata's
CMake takes as `STRATA_GEOMETRY`) and run `./kit build --geometry <shape>`.

## The recipe's config and the A16 switches

The config in the Qwen4 recipe is the setting that was fastest in round 14 (`m_fast`). Each line under `env` that
starts with `STRATA_` is a switch. Without it the engine runs that part as upstream does. Two rules from the
measurements:

- Do not set `STRATA_VHEAD_BITPLANE=1`. It gave wrong text on this server (round 9).
- `STRATA_MOE_SPLIT=1` (the experts split) is on in every variant with two or more cards. On 4 cards it takes about
  2 GiB more on each card; on the fullest one 14,039 of 15,356 MiB were used at the peak (layers 12 / 12 / 12 / 4; with 11 / 11 / 11 / 7 the kit has no figure). With fewer cards each copy
  is larger: by the same arithmetic about 2.7 GiB a card on 3 cards and 3 GiB on 2. That was not measured. Pictures
  with this switch on, and three or more long conversations at once, were not tested. If memory runs out, take this
  one line out.

The engine decides at every start, for each card's layers, whether it can split them. It needs all their experts in
card memory, and 1 GiB of room left on each other card after the copies. If not, it leaves those layers whole and
serves as before. Its log says which it was:

```sh
grep -h STRATA_MOE_SPLIT <KIT_DATA>/logs/<instance>.engine*.log
# split:      ... the experts of 13 layers on 3 cards, rows identical, up to ... MiB on each other card; us a layer ...
# not split:  ... keep their experts on one card: not enough memory on card 1 (...)
```

## When the recipe's switches change

A config is written once and is yours afterwards, so a change to the recipe does not reach the configs that exist.
This brings their switches up to date:

```sh
./kit model switches --all --dry-run    # what would change
./kit model switches --all              # or name the instances
./kit serve start <instance> --replace  # an instance that runs has them after its next start
```

It sets the switches (the `env` lines) that the recipe names for the instance's variant or layout, and nothing else:
port, host, key, arguments and other `env` lines stay. A value you changed by hand in one of the recipe's switches is
set back, and the output shows what it was. The config before the change is kept as `<instance>.before-switches`.

The recipe's config has no `"arch"` key, the same as the config that was measured. Upstream's setup writes
`"arch": "qwen4exp_q4_lite"`, and the server chooses its default sampling by it. That was not measured here.

## Who can reach the server

The recipe's config has `"host": "0.0.0.0"`: the server listens on every network of the machine, as the config
that was measured does. With `"host": "127.0.0.1"` only the machine itself can reach it. Strata recommends an API
key for anything wider than that. The config carries none: add it the way your present server gets its key.

## Variants: 4, 3, 2 cards and 1 card

A recipe can hold several settings of the same model. `./kit model list` shows them. For Qwen4:

| Variant | Cards | Requests at once | Context | What it sets | Measured |
|---|---|---|---|---|---|
| `4gpu` (default) | 4 | 4 | 256K | every A16 switch, the direct hand-over, layers 11 / 11 / 11 / 7 | round 14 (`m_fast`, then with 12 / 12 / 12 / 4); the two changes by the owner's speed test, 2026-12-15 |
| `3gpu` | 3 | 3 | 256K | every A16 switch, layers 14 / 14 / 12, the experts of every layer shared | 88 tok/s with one request, 101 with two (0.2.37-a16.3, 2026-12-27) |
| `2gpu` | 2 | 3 | 256K | the same switches as `3gpu` | no |
| `1gpu` | 1 | 3 | 128K | 3,000 of the 10,240 experts on the card (about 3.3 GiB), the rest computed from system memory; no extra conversation (`STRATA_BATCH_DIRECT_SLOT`); English draft words | 53 tok/s with one request, 57 with two (0.2.37, 2026-12-26) |

```sh
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --instance q3 --variant 3gpu --port 8087
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --instance q1 --variant 1gpu --port 8088
./kit serve start q3
./kit serve start q1
```

### Which cards

Without `--gpus` an instance takes free cards, chosen each time it starts. So `3gpu` and then `1gpu` start side by
side: the first on cards 0,1,2, the second on card 3. A card is free when no running instance or round of the kit has
it and it holds no more than 1 GiB of memory. An instance that still loads its model holds no memory yet, so the kit
notes the cards on each container and does not rely on `nvidia-smi` alone.

`--gpus 1,2,3` sets the cards by the host's numbers (`/dev/nvidia<N>`). Such an instance starts on those or not at all.
To change it later, at a start:

```sh
./kit serve start q1 --gpus auto        # free cards from now on
./kit serve start q1 --gpus 3           # card 3 from now on
./kit serve status                      # which instance is on which card, and which cards are free
```

Inside the container the cards count from 0, so the config always says `"gpu": [0, 1, 2]` for three cards, whichever
three they are. The host's numbers, or `auto`, are in `<instance>.kit.json` (`host_gpus`).

### Which CPU cores

Two instances on one machine (`3gpu` beside `1gpu`) do not know of each other. Each engine places its threads as if
it were alone: on the NUMA node of its cards, the host thread on the node's first core, the expert threads on the next
cores, up to 32. So both use the same cores, and their expert threads wait on each other. `--cpu-cores N` gives an
instance N whole cores of its own, with their second hardware threads:

```sh
./kit serve start qwen4-3gpu --replace --cpu-cores 16     # from now on, as --gpus
./kit serve start qwen4-1gpu --replace --cpu-cores 24
./kit serve start qwen4-1gpu --replace --cpu-cores all    # back: every CPU, as before
./kit serve status                                        # the CPUs each one runs on
```

The kit takes the cores on the NUMA node of the instance's cards (from `nvidia-smi` and `/sys`), the first ones that
no other running instance of the kit holds, and starts the server under `taskset`. A start that finds too few free
cores is refused before anything is stopped, and nothing is written. The engine then plans inside those CPUs: the host
thread on the first core, the expert threads on the others (one core is kept free from 17 cores up). This is read
from Strata's code (`pool.cpp`, `card_node.hpp`); the engine's log shows it at each start, in the line that names the
pool's processors. Without `--cpu-cores` nothing changes: no `taskset`, every CPU. The setting is `cpu_cores` in
`<instance>.kit.json`. On the page: Serve, "CPU cores" beside the cards.

A router of several engines behind one port (`--layout`) needs none of this: Strata's server gives its engines
separate cores by itself (`serve/replicas.py`). `--cpu-cores` on a router bounds the cores all its engines share.

Whether it is faster, and which split, is not measured. See [TUNE.md](TUNE.md#two-instances-on-one-machine).

### Context and requests at once

```sh
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --variant 1gpu --context 64k --parallel 2
./kit serve start q1 --context 128k --parallel 1     # from now on, for one that exists
```

`--context` is for each request, 8k to 1m. `--parallel` is the number of requests at once, 1 to 64; behind a router in
each engine. Every request slot has its whole context in card memory from the start, so the two multiply. For Qwen4 with
the recipe's int8 cache, by the figures in Strata's `qwen4_fit.py`, for all cards of an engine together:

| Context | 1 request | 2 | 3 | 4 |
|---|---|---|---|---|
| 64K | 0.8 GiB | 1.6 | 2.3 | 3.1 |
| 128K | 1.5 GiB | 3.0 | 4.5 | 6.0 |
| 256K | 2.9 GiB | 5.9 | 8.8 | 11.8 |
| 512K | 5.8 GiB | 11.7 | 17.5 | 23.4 |

More than fits does not stop the engine. It runs fewer requests at once, or keeps experts in system memory, which is
slower and turns the experts split off. It says so only in its log; `./kit serve start` reads that log and repeats the
lines. Only 256K with 4 requests on 4 cards was measured. Above 256K nothing was tried on these cards.

Instances on different cards run side by side: each has its own container, port, logs and measured profile. They
share the prepared files, which are only read. `./kit serve start` refuses cards that already hold memory.

The 3-card and 1-card variants take their numbers from configs that existed on the server before the kit. They
were not part of any round. `3gpu` and `2gpu` had the experts split left out at first, because its copies take memory.
On 2026-12-14 the owner of the server tried it there and found it better, so both have it now, and `3gpu-moe` is only
another name for `3gpu`. To get figures for 3 cards:

```sh
./kit round q3 --name three-cards -- --arms base,m_moe,m_all --rounds 3 --sample --long
```

`1gpu` had no A16 switch at first, because this page took all of them for splits over cards. That was wrong for two:
`STRATA_QSA_SPLIT_ATTN` (attention in parts) and `STRATA_TOPK_SPLIT` (the choice of context blocks in parts) divide the
work inside one card. The server's own 1-card config has them, and since 2026-12-14 the variant has that config's
switches. By the engine's code, not by a test, the others do nothing in this engine: the head, matrix and MTP-in-groups
switches need a second card, and `STRATA_GU_NT512` needs the optional kernel patch for IQ3 experts. An instance written
before the change gets the switches with `./kit model switches <instance>`.

## Router mode: several engines behind one port

Strata has this built in and calls it replicas (`serve/replicas.py`): one server and one port, one engine per
group of cards. A request goes to the engine with the lowest cost. The cost is the part of the prompt that engine
would have to read again, plus a charge for each request already running there. So the next turn of a conversation
goes back to the engine that holds its cache, unless that engine is much busier. The kit does not add a router of
its own; it writes the config for Strata's.

| Layout | Engines | Requests at once | Context |
|---|---|---|---|
| `2+2` | 2 cards + 2 cards (variant `2gpu` twice) | 3 in each, 6 in all | 256K |
| `1+3` | 1 card + 3 cards (variants `1gpu` and `3gpu`) | 3 in each, 6 in all | 128K |

```sh
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --instance r22 --layout 2+2
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --instance r13 --layout 1+3
./kit serve plan r13            # what would start: engines, cards, arguments. Starts nothing.
./kit serve start r13
# later, the other layout on the same cards and the same port:
./kit serve stop r13 && ./kit serve start r22
```

Which cards go to which engine: `--gpus` with the groups parted by `+`. `--layout 1+3 --gpus 3+0,1,2` puts the
one-card engine on host card 3. The default is free cards, in order: the first card to the first engine.

Things to know:

- **One port has one context limit.** Strata's router reports the smallest context of its engines. In `1+3` the
  one-card engine has 128K, so the layout gives 128K to both, and the 3-card engine uses the memory for experts
  instead. If you need 256K on three cards beside a one-card engine, start them as two instances on two ports
  (`--variant 3gpu --port 8087` and `--variant 1gpu --port 8088`) and let the client choose.
- **Memory.** Every engine keeps its own copy of the experts and of the n-gram table in system memory. Strata can
  share the experts (`"replica_shared_arena": true` in the config); the kit does not set it.
- **Processors.** Strata gives each engine its own processor cores.
- **Logs and profiles.** Each engine has its own: `<instance>.engine.r0.log`, `<instance>-r0-measured.bin`, and so on.
- **A change of layout is a restart.** Both engines load the model again. The caches of the conversations are lost.
- **Measuring.** `./kit round` changes the switches of the whole config. It was not written for a config with
  replicas. Measure the variants one by one (`--variant 2gpu`), then decide on a layout.

The owner of the server reported `1+3` running there on 2026-12-14; no figures were taken. `2+2` has not been seen on
cards. `./kit serve plan` was run for both: the release's own server code reads the configs and gives each engine the
cards and arguments shown above. Strata's own 43 tests of the router pass in the
run image.

On one card the model does not fit: one A16 has 15 GB and the model's trunk alone is 15 GB. The engine keeps the
experts it uses most on the card and computes the others from system memory. The server's owner reports 53 tok/s decode
and 829 tok/s prefill for this (2026-12-14); which prompts and how many requests was not noted.

