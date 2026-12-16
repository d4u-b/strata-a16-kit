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
