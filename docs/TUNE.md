# Finding faster settings

Two commands, and the page's **Tune** section does the same with buttons:

- `./kit tune` shows the engine settings of an instance and changes them.
- `./kit speed` asks the running instance the same questions each time and writes down how fast it was, next to the
  settings it had. It can also try other settings and go back by itself.

## The short way

1. Open the page, **Tune**, choose the instance.
2. Press **Test it as it runs**. That is the line to compare with.
3. Under "Worth trying on this instance" add one or two ideas, or change a setting and press **Add to the tests**.
   Then press **Test it as it runs, then N changes**.
4. Look at the Results table. Press **Use** on the line you want to keep, then **Restart with its settings**.

In a terminal:

```sh
./kit tune q4                                   # the settings that count for this instance
./kit tune --list                               # every setting, with what was measured on the A16
./kit speed q4                                  # test it as it runs
./kit speed q4 --try coupled=on --try spec=4    # and with each of these changes
./kit speed q4 --show                           # all tests so far
./kit speed q4 --only full                      # a long conversation of every user at once: does the memory hold?
./kit speed q4 --use 20261214-215230-03         # write the settings of that test into the config
./kit serve start q4 --replace                  # they count from the next start
```

## The settings

`kitlib/tuning.json` lists them, in seven groups: layers and cards; attention and kernels; drafts; reading prompts;
several requests at once; memory and caches; one card. Each says what it does and what was measured **on the A16**.
"Not measured here" means just that. A setting that can do nothing for an instance is not offered (for example the
splits over cards on a 1-card engine).

```sh
./kit tune q4 layers=12/12/12/4 spec=4 --dry-run    # what would change
./kit tune q4 layers=12/12/12/4 spec=4              # change it. The config before is kept as q4.before-tune
./kit tune q4 spec=recipe                           # one setting back to the recipe's value
./kit tune q4 spec=default                          # take it out: the engine's own choice
./kit tune q4 --recipe                              # every setting back
./kit tune q4 STRATA_KVA_SPLIT=36 -- --adapt-decay=0.5    # a switch that is not in the list, by its own name
```

Strata has about 2,000 switches. A name the release does not know is refused, because the engine would ignore it
without a word (`--force` sets it all the same). `STRATA_VHEAD_BITPLANE=1` is refused: it gave wrong text on the A16.

Behind a router the settings go to every engine they count for.

### Two instances on one machine

When `3gpu` and `1gpu` run side by side, their engines put their CPU threads on the same cores (see
[MODELS.md](MODELS.md#which-cpu-cores)). To measure it, run a speed test on **both at the same time**, because the cores
matter only while both answer. The page lets you start one test for each instance at once. On a terminal, use two
shells:

```sh
./kit speed qwen4-1gpu --only one,two --label "every CPU"      # in one shell
./kit speed qwen4-3gpu --only one,two --label "every CPU"      # in the other, at the same time
./kit serve start qwen4-3gpu --replace --cpu-cores 16
./kit serve start qwen4-1gpu --replace --cpu-cores 24
./kit speed qwen4-1gpu --only one,two --label "16 + 24 cores"  # again both at once
./kit speed qwen4-3gpu --only one,two --label "16 + 24 cores"
```

Then the same with `aux_cpus=auto` on both. It moves the engine's helper threads (the card driver's, the prompt
helpers) off the host thread's core, onto its second hardware thread and onto a core no expert thread uses, never onto
an expert thread's core. An `STRATA_AUX_CPUS` list of the expert threads' second hardware threads would put them
exactly there: Strata takes a list as given, without those CPUs taken out.

What server1's facts showed on 2026-12-17 (read from the engines' start logs and /proc, not measured for speed):

- `3gpu` keeps **all** its experts on its cards ("100% of the experts resident"), so its CPU expert threads have no work
  while it answers. It needs only a few cores: its host thread, which starts the cards' work, matters most. `1gpu`
  computes a part of every window on the CPU (about 15 of 52 ms) and is the one that gains from cores.
- With `STRATA_POOL_CORES` set by hand, the engine no longer keeps itself on its cards' NUMA node, and `3gpu`'s host
  thread ran on CPU 0, on the other node, with 4.4 GiB of its memory there. `--cpu-cores` keeps it on node 1.
- `STRATA_NO_ARENA_THP=0` changes nothing on that machine: with huge pages set to "always" Strata skips the request in
  any case, and the kernel found almost no free 2 MiB blocks on node 1 (28 in /proc/buddyinfo). Only root can change that.

So a split worth a test: `3gpu` with 7 cores (the host and 6 threads), `1gpu` with 33 (the host, 31 threads and a spare).
Restart `3gpu` first, then `1gpu` (each takes the free cores of node 1 that the other does not hold):

```sh
./kit serve start qwen4-3gpu --replace --cpu-cores 7
./kit serve start qwen4-1gpu --replace --cpu-cores 33
```

### All 40 layers in the experts split (3 cards)

The experts split copies a third of each layer's experts onto each other card. At 256K with 3 requests at once there is no
room for all of it: a group of layers then "keeps its experts on one card", which is slower for that group and harmless.
Another division of the layers did not solve it. `layers=15/13/12 moe_split_room=768` (0.2.37, 2026-12-24) moved the refusal
from layers 12-25 to layers 0-14: +2% with one request, prompts read 6% slower. A context of 128K fits all 40 layers (+4%).

Before you divide the layers by hand, count the **conversation layers**: only every fourth layer (3, 7, 11, ... 39) stores
the conversations, about 0.3 GiB for each 256K conversation, and the engine reserves one conversation more than `parallel`.
results/RESULTS.md has the whole table.

### New in release 0.2.37-a16.3

Two changes for one request on two or more cards (patches 0006 and 0007), and the setting that makes room for them. The text
stays the same. All are in the `3gpu` recipe since 2026-12-27; on 2 and 4 cards they are off and not measured:

1. **Experts: the other cards start sooner** (Layers and cards), the second way: +4% with one request and +2% in a long
   conversation, in all three of its rows (results/RESULTS.md).
2. **N-gram matrices on other cards** (Layers and cards), on: at most 1.5%. Do not use it with release 0.2.37-a16.2: there it
   could take the memory that the experts split needs.

3. **Prompt buffers of each card's own** (Layers and cards), off, with **Layers on each card** 14/14/12: then every expert is
   shared at 256K on `3gpu`. One request +5%, long conversation +3%, three long conversations at once +8%, new prompts read 4%
   slower. In the `3gpu` recipe too. It fits 256K and 3 requests at once; for other sizes set both back to their default.

An instance made before takes them over with `./kit tune INSTANCE moe_split_early=2 ple_split=on split_own_buffers=off
layers=14/14/12`, then a start with `--replace`.

### New with Strata 0.2.37 (release 0.2.37-a16.1)

0.2.37 changes the default path on the A16 (sm_86), unlike 0.2.33 and 0.2.36. Some new defaults are not bit-exact,
so compare it with your current release the same day, with sampled requests, before you move every instance.
Measured on `3gpu` (2026-12-22 to 24, results/RESULTS.md); not on the other instances. Set one at a time:

0. **Layer mixing: faster 8-bit kernel** (Attention and kernels), on. The one to try first, on every instance: +8% with one
   request and +6% to +11% in a long conversation on `3gpu`. An answer can take another wording: a step of one token
   rounds its last digit differently.
   Then, for English and code, **Words the draft layer guesses from** (Drafts), English: +3% on `3gpu`, same text. A
   context of 128K instead of 256K gave another 4% there, because the whole experts split then fits.
1. **Expert kernel: narrow rows** (Attention and kernels), on. No gain on `3gpu`. Upstream measured +2.3% on an RTX
   3060 Ti with this model file at 256K, and says the result is the same bits.
2. If 0.2.37 is slower than your release, or its answers worse: turn off, one at a time, **Attention while writing:
   FP16 tensor cores**, then **Layer mixing on BF16 tensor cores**, then **Dense matrices: copy-ahead int8 kernel**.
   For prompts: **Prompt matrices in int8** and **Prompt attention: transposed int8 kernel**. Off is what 0.2.36 did.
3. `1gpu` (One card): **Layers whose experts are all on the card skip the host**, and **Copied experts beside the card's
   own**, each on. **Old context in system memory** and **Expert swaps without stalls** are on by default; turn them off
   to see what they bring. The start log's `auto KV-spill` line says how much of the context stays on the card.
4. Two or more cards with one request at a time: **Commits without waiting** (upstream's) against **Commits at the
   same time** (the kit's). With two or more requests at once only the kit's counts.

After the first start on 0.2.37 of a split instance, look in the log for `rows identical` (the split checks its own
bits); a line saying layers "keep their experts on one card" or "stay on one card" means a split turned itself off.

### New with Strata 0.2.36 (release 0.2.36-a16.1)

Two switches, both for one card (`1gpu`), both off, neither measured on the A16. Test them one at a time, with sampling:

1. **Keep the hottest experts on the card** (One card).
2. **Joint path for several requests** (Several requests at once): with two and three requests at once. Compare the
   answers too.

### New with Strata 0.2.33 (release 0.2.33-a16.1)

Read in its code, not measured on the A16. With none of these set, 0.2.33 runs as 0.2.32 did. Test one at a time,
with sampled requests, and keep what is faster:

1. **Which experts the card holds first** (Memory and caches): `/release/terminal/data/qwen4_strp_ranks.bin`, the
   calibrated ranking. For `1gpu`, which keeps most experts in system memory: upstream measured +4% to +30% on a
   12 GB card in that case. An instance's own learned ranking, `/data/profiles/<instance>-measured.bin`, is the
   other one worth a test. For `3gpu` set it before the hot experts (patch 0003 takes them from this ranking).
2. **RTX 30 paths, exact** with **RTX 30 paths: fewest SMs** at 10 (Attention and kernels). Upstream measured
   +4% to +5% decode on an RTX 3090 and slower prompts on an RTX 3060; nothing on chips as small as the A16's
   (10 SMs). Look at the start log for `STRATA_RTX30_Q4: device ... admitted by STRATA_RTX30_MIN_SM=10`, and
   compare the answers too. The fast mode (`STRATA_RTX30_Q4=1`) changes answers and is not offered here.

### When the experts split is refused on 3 cards (release 0.2.33-a16.2)

Each group of layers puts an equal share of its experts on each other card, plus 1 GiB of room. On 3 cards each card takes
copies from two groups, so moving layers moves the shortfall from card to card: no layer list let all three fit
(16/16/8 and 14/13/13 on 2026-12-17/18). **Experts: take what fits on a full card** lets a full card take only a part.
**Experts: memory a card keeps free** lowers the room (try 768, then 512). Look in the start log for one
`STRATA_MOE_SPLIT_FIT:` line a group (what each card took) and three `rows identical` lines, then compare speeds.
Not measured.

### DFlash2, another drafter (all instances)

**Drafter: MTP or DFlash2** (Drafts) chooses it. Not set is the MTP draft layer, as before: nothing changes until
you choose DFlash2. DFlash2 is a small separate model that guesses up to 6 tokens at once. Strata starts it with
`--draft dflash2 --spec 6 --draft-conf 0.35` and leaves the draft layer out, so it takes about 405 MiB of card
memory where the draft layer took 804 MiB.

It needs `/data/dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack` (222.7 MB). The laptop makes it with
`./kit model prepare qwen4-35b-a3b-gsq-rco-iq3_xxs --step dflash2` and carries it with
`./kit sync make --data dflash2/qwen4-35b-a3b-dflash2.q4_0-selq4.pack`. Without the file Strata starts the
MTP and says why in the server log.

Not measured on the A16. Upstream tested it on an RTX 3060 (sm_86, like the A16) with mixed results. On a layer
split (2, 3 and 4 cards) it drafts for one request at a time: requests served at once get no drafts. So test it
with one request and with two at once (`--only one,long,two`), with sampling, against the MTP of the same day.
Look in the server log for `drafting: DFlash2 alone`.

## The speed test

| Test | What it asks | What you read from it |
|---|---|---|
| one | three short questions, one at a time | decode speed of one request |
| long | one conversation that starts with 80,000 tokens, with two follow-ups | reading speed of the first prompt, decode speed at that length, how soon a follow-up starts |
| two | two requests at once | decode speed of both together |

Every question is sampled (temperature 0.7) with fixed seeds. The table also has the share of drafts that were kept,
how busy each card was, and "other text" when the answers differ from those of the first line.

- **A trial does not touch the config.** The engine is started with a copy that has the change. At the end, after a
  failure or after Ctrl-C, the instance runs as before, or is stopped again if it was.
- **A trial restarts the engine,** so requests of others are cut off. Three settings need no restart (they travel
  with the request): `spec_min_p`, `prompt_pipe`, `pcie_frac`. They are tried on one request only.
- **An instance that answers a request is not tested** (`--force` does it all the same). Other requests during a test make its numbers useless.
- **Two runs of the same settings differ by a few percent.** Repeat a test before you trust a small gain.
- The tests are kept in `<KIT_DATA>/speed/<instance>.jsonl`. `./kit sync make` on the server takes them to the laptop.

This is the quick test. For a careful comparison of several settings in turns, use a round ([harness/README.md](../harness/README.md)).
