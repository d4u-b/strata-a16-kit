# What was tested, and what was not

First version of the kit, 2026-12-14. Everything below ran on the laptop: AlmaLinux 8.10 under WSL2, 12
processors, 7.7 GB of memory, podman 4.9.4 rootless, no graphics card. **Nothing in this kit has run on the server
yet.** The server's limits were taken from the facts collected there, not from a run.

## Ran on the laptop

| Part | What ran | Result |
|---|---|---|
| Source | `./kit source apply` on Strata v0.2.30 | tree `454d248987d4`, the same tree as the fork's engine commit `aab636e49`. The same hash again in two copies unpacked from bundles. A second apply writes 0 files. |
| Source | `./kit source refresh` right after an apply | 0 patch files changed: patch files and commits convert both ways without loss. |
| Source | `./kit source apply --with qwen4-iq3-kernel` | applies (2 files change), and a plain apply takes it out again. Not compiled. |
| Update | `./kit source update` to Strata 0.2.29 | both patches apply, the release becomes `0.2.29-a16.1`, the changed watched files are listed. Not compiled. |
| Update | `./kit source update` to Strata 0.2.26 | stops at the first patch and leaves the work tree in `git am` with the conflict marked. `refresh` and `build` refuse. |
| Images | `./kit image build` | build image: CUDA 12.1.105, g++ 11.4.0, cmake 4.4.3, ninja 1.13.2, 7.2 GB. Run image: Python 3.12.16, numpy 2.5.3, pillow 13.0.0, 356 MB. |
| Images | `./kit image save` | 3.1 GB and 0.1 GB as zstd archives. About 7 minutes. |
| Build | `./kit build --geometry q4_lite --jobs 3` | 18 minutes. `strata 0.1.79`, `strata-vision`, three CUDA libraries, found through `$ORIGIN`. |
| Build | `./kit build --geometry flash_next --jobs 3` | 15 minutes. `strata 0.1.79`. Both engines print their version in the run image, and every file matches its `SHA256SUMS`. The release is 860 MB: the libraries the two engines share are stored once. |
| Model | `./kit model check --verify` on the published Qwen4 IQ3_XXS shard 1 and picture file (downloaded for this test) | both SHA-256 equal the recipe. The 41 GB n-gram table was not downloaded and is reported as missing. A file in another subfolder is found by its name; one of the wrong size is reported as such. |
| Model | `./kit model prepare` on that shard | all four steps ran, about 5 minutes. Strata's `drafter_source.state` calls the drafter "current". Sizes and checksums below. |
| Serve | `./kit serve start <instance> --mock`, a chat request with temperature 0.7, `--replace`, `logs`, `stop` | Strata's server from the release answers from the run image with the kit's config. A container the kit did not make is refused, for start and for stop. Without cards and without `--mock` the start is refused. |
| Round | `./kit round <instance> --mock -- --arms base,m_ref,m_fast --rounds 1 --sample` | the harness starts and stops the server three times, each arm on the release's engine, and writes its summary. The numbers of a mock engine mean nothing. |
| Bundle | `./kit bundle --images --release`, the one tar unpacked, `sh unpack.sh` into an empty folder with an **empty podman store** | 3.91 GB. Kit and submodule come up at the right commits with no network. Both images load with the ids they had. The release is unpacked with its hard links. `./kit doctor` is clean, `./kit build` finds both engines built, the mock server starts from the loaded image. About 9 minutes. |
| Variants | `./kit model config … --variant 3gpu --gpus 1,2,3` and `--variant 1gpu --gpus 0`, both started at once with `--mock` | the configs hold the cards, context, requests at once and switches of each variant; two instances run side by side on their own ports. A wrong number of cards is refused. |
| Sync | `./kit sync make`, `apply`, `status` between this kit and stand-in servers on the laptop (own folders, own empty podman stores, server role) | **After a bundle:** the first sync (0.2 MB) applied by its own `unpack.sh` on a kit that had no `sync` yet. **Release:** a test release with one changed 128 MB engine file, one edited script, one new and one removed file: 58 MB; applied with Python 3.6.8; `diff -r` and the file modes equal the laptop's; 859 MB on disk (libraries stored once). **Same name again:** refused while my own test container ran from it, replaced after. **Empty server:** `--full` (574 MB, made in 26 s) into an empty folder and an empty store in 67 s: kit, Strata v0.2.30, run image, release identical, engine prints `strata 0.1.79` in the run image. **A file that does not fit:** on an empty server it listed the three missing things and changed nothing but the kit. **Strata's commits:** a stand-in with only the 0.2.29 commit got 2.2 MB and stands at v0.2.30. **Back:** the server's answer file (0.3 MB) sets the laptop's note and brings a made-up round folder and config into `out/from-server/`; a second answer carries no round twice. |
| Web page | `./kit ui` on the laptop, served by Python 3.11 and by Python 3.6.8, opened in a headless Chromium 160 | **Access:** no key, a wrong key, another Host header and a write without the page's header are refused; unknown actions, an instance named `--help` and paths with `..` are refused. **Pages:** all seven sections draw in the laptop and the server role, light and dark, at 1280 and 400 pixels wide, with no script error and no sideways scroll. **Through the page:** the doctor; an instance stopped and started with the mock engine, its state following; a router config written from the form (`--layout 1+3 --gpus 3+0,1,2`); a plan; a sync file made, downloaded (checksum equal) and uploaded again (same bytes), its apply refused in the kit's words; the arms listed; a mock round started, a second one refused while it ran, the first one stopped: no container and no process of it left. The page itself stopped while a round ran: the round ended with it, nothing left. The cards' meters were drawn from a stand-in `nvidia-smi`. |
| Router | `./kit model config … --layout 1+3`, `--layout 2+2`, `--layout 1+3 --gpus 3+0,1,2`, then `./kit serve plan` | the release's own server code reads each config as two engines and gives them the cards, context, experts cache, layer split, switches, logs and profile files the layout names. Strata's own router tests (`serve/test_replicas.py`, 43 tests) pass in the run image. No engine was started. |
| Switches | `./kit model switches --all`, with Python 3.6.8 and 3.11, on seven configs that the kit before it had written (every variant, both layouts), one of them with hand edits | the three lines of the experts split and of the commits at the same time come into the 3-card and 2-card engines, also behind a router; 4 cards, 1 card and the old `3gpu-moe` need no change. Host, aliases, context and an `env` line of one's own stay. `--dry-run` writes nothing, a second run finds nothing to do, the copy equals the file before. `./kit serve plan` shows the switches per engine. No engine was started. |
| Delete | `./kit serve delete` (Python 3.6.8) on instances with neighbours of similar names, and the button in a headless Chromium | its config, logs, profiles and what Strata's server keeps beside a config go; the files of the instances `r13b` and `r13-r0` beside `r13`, the uniform profile, prepared files and rounds stay. `--dry-run` deletes nothing. A running instance is refused, by the command and by the page. **On the page:** a `1+3` config written with the form, its delete cancelled and then done, a `3gpu` config written under the same name; the two buttons for the recipe's switches. The server ran with its mock engine. |
| Cards | a copy of the kit with four pretend cards and a stand-in `nvidia-smi`; real containers with the mock engine; Python 3.6.8; the page in a headless Chromium | **Automatic:** `3gpu` on 0,1,2 and then `1gpu` on 3, also while the first still holds no memory; three starts at the same moment (3 + 1 + 1 cards) give two instances and one refusal, never a shared card; a card that another program holds is passed over; a replaced instance keeps its cards; a round claims its cards. **By number:** a taken card is refused with the free ones named; a router's groups; a refused start changes no file. A config and a container from the kit before this one are understood. |
| Context, requests at once | `--context` and `--parallel` for a new config and at a start, and on the page | `./kit serve plan` shows that the release's server code passes them on, for one engine and behind a router; values out of range are refused; the engine's lines about slots or experts that do not fit are repeated after the start (the lines were written by the test, not by an engine). |
| Tune | `./kit tune` with every value of all 51 settings on a 4-card, a 1-card, a `1+3` and a `2+2` config, Python 3.6.8 and 3.11 | 514 changes: each one reaches the config, shows up as the only difference to the recipe, and goes back. The release's own server code read the 441 changed configs: every setting arrives in the engine's arguments or environment. 21 wrong inputs are refused. No engine ran with these on a card. |
| Speed test | `./kit speed` in two ways: with Strata's mock engine in the run image, and on a copy of the kit with four pretend cards and a stand-in server that makes up speeds | trials with and without a restart; the config's bytes are the same before and after; a change the engine does not start with is noted and the next one runs; after Ctrl-C in the middle the instance is as it was; `--use` writes the settings of a test. **No speed was measured: the numbers were made up.** |
| Tune on the page | the same copy of the kit in a headless Chromium: 1280 and 400 pixels wide, light and dark | change settings, layers that do not add up are refused, add to the tests, vary one setting, run four tests, Use, restart, back to the recipe, a switch with a wrong name refused; a 1-card and a router instance; the list of the last requests. No script error, no sideways scroll. |
| The 1-card switches | the recipe's `1gpu` variant compared with the file from the server | equal but for the description. Which switches act on one card was read in the engine's code; it was not tested. |
| Share | `./kit share` (the router, Python 3.6.8 and 3.11) in front of stand-in servers with different speeds, contexts, slots and keys | 4 conversations of 6 turns, two at a time: each stayed on one server, both servers were used, later turns found 100 % of their earlier turns in the server's cache. A 150K-token prompt went to the 256K server; a "too long" answer was sent on to a larger one, and when that one could not take it the app got the first server's own 400; a stopped server and a 503 were skipped; a server that wants another key was shown as such; servers and keys changed while it ran; an app that left ended the server's request; curl's large and chunked bodies; 401 for no key and a wrong key; 503 with the reasons when no server answers. 24 streams at once of 2,000 tokens all whole; about 45 µs of CPU per token with one stream, 120 µs with 24. |
| Share, real server | the router in front of two Strata 0.2.30 servers with the mock engine (Python 3.12 venv on the laptop) | chat completions, messages and responses, streamed and not, and count_tokens: the same answer as sent directly (ids and times aside); the server's own 400 for a prompt too long. First bytes of a stream 0.8 to 1.5 ms later through the router than directly; a 2,000-token stream took the same 5.6 to 5.7 s both ways (four runs, median of 6 each). |
| Share, llama-server and the config file | the router (Python 3.6.8 and 3.11) in front of a stand-in that answers as llama-server does, written from llama.cpp's source (`tools/server`, 2026-12), not a real llama-server; a Strata stand-in beside it | read as llama.cpp, with its model, its context per request (`meta.n_ctx`, `/props`) and its slots; four teammates at once with 50K-token conversations: each stayed on one server, later turns on the llama-server cached; its speeds learned from the `timings` of its answers; a stream from it whole; `model =` sent it its own name; llama-server's "exceeds the available context size" 400 sent the prompt on to the 256K server; `off = yes` sent it nothing; `--no-slots` gave the slots from `/props`; a restart was seen. The file `share.conf`: the commands kept notes written by hand; a mistake (a bad port, two sections with one name, an unknown line, a broken header) was named with its line, the router kept the last good one and took the fixed file; `./kit share config` masked every key; the old `share.json` moved in. A real llama-server, Pi and the cards did not run. |
| Share, llama-server router mode | the router (Python 3.6.8 and 3.11) in front of a stand-in for llama-server in router mode, written from llama.cpp's `tools/server/server-models.cpp` and shaped like a real one's `/v1/models` (two presets, one loaded, `context_length` = the trained length), beside a Strata stand-in | context per request from `meta.n_ctx` (128000, not 1048576); slots and busy from `/slots?model=…&autoload=false`; its other models listed; the model's own name sent when the team's name differs; a model not loaded: context from `--ctx-size` / `--parallel` (marked "about"), no load caused by the polls, new conversations to the other server, the request loads it when it is alone; a load and an unload seen as restarts; an unknown `model =` shown as down with the names it has. On the page: "router mode", the other model, the context. A real llama-server did not run. |
| Share, modes | `./kit share mode` (Python 3.6.8 and 3.11) with Strata's mock engine in the kit's run image (podman on the laptop, no cards), the router running in front of the instance's port and a llama-server stand-in | three modes (one instance on a port, another on the same port, two instances on two ports): each switch stopped the other modes' instances, started its own (about 10 s with the mock engine), and set the servers' `off`; 70 requests during a switch all answered (by the other server); the router saw the restart; the mode that is on: nothing done; `--plan` changed nothing; a missing instance, an unknown server, a reserved name and mistakes in the file were named. Which cards are held (an instance of no mode, another program) was checked only with made-up cards. On the page: add two modes with the form (ticks kept through the refresh), the switch question says what stops and starts, switch twice with the mock engine, remove a mode; 1280 and 400 px, light and dark, no sideways scroll, no script error. Real instances on the A16 cards did not run. |
| Share on the page | the Share view in a headless Chromium, 1280 and 400 pixels wide, light and dark | write the config, add servers (one a llama-server stand-in with a key and a model name: the key reaches the config, never a command line; the page shows "llama.cpp" and "sent as"), show the config file (keys masked), a broken file (the page names the mistake, the router keeps the last good one, the page is back when it is fixed), make a key (shown masked), start, the requests appear, the Pi config, a stopped server shows as down with its reason, remove a server, stop. What is typed stays through the page's refresh. No script error, no sideways scroll. Pi itself did not run. |
| Doctor | `./kit doctor` in the laptop role, and in the server role on this machine without cards | clean; and 6 plain failures for the missing cards and driver, no crash. |
| Kit | `source status`, `image list`, `model list` with Python 3.6.8 | run. The other commands were run with Python 3.11 only. |

### The converted files of the test

Made from shard 1 with SHA-256 `6c9edd5e…b033`, by the tools of Strata 0.2.30. The same tools on the same file
should give the same bytes on the server; a difference is worth a look. First 16 hex digits of each SHA-256:

| File | Bytes | SHA-256 starts |
|---|---|---|
| `prepared/<model>/trunk40.gguf` | 15,051,128,128 (the size in Strata's own table) | `9d64929a3823271c` |
| `packs/<model>/dense.bin` | 1,868,714,496 | `91a03984bc98782a` |
| `packs/<model>/index.txt` | 79,235 | `024b7113f3711017` |
| `packs/<model>/native_experts.txt` | 2,659 | `55791475adf3097e` |
| `prepared/<model>/mtp-rt-blk40/dense.bin` | 67,713,024 | `cb512f573d974727` |
| `prepared/<model>/mtp-rt-blk40/experts.bin` | 452,984,832 | `c123e97c0b9d763c` |
| `profiles/<model>-uniform.bin` | 81,944 | `2d2b771dcf90d3a9` |

## Not tested

- **The server.** No command of the kit has run there. In particular:
  - loading the image archives into the server's podman 4.2.0 store (the laptop has 4.9.4);
  - a container with the cards (`--device /dev/nvidia*` and the two driver libraries as bind mounts). The kit
    passes them the way the server's present start command does, as read from the facts;
  - the build with many jobs on the server's file system;
  - `./kit doctor` in the server role with cards.
- **The release's engine on a card.** The source is the fork branch. An engine from the same engine sources plus
  the optional kernel patch ran round 14. This binary, without that patch, has not run on a card.
- **The prepared files in an engine.** They were made with Strata's tools and have the sizes Strata expects. No
  engine has loaded them.
- **A real round through `./kit round`.** Rounds 4 to 14 ran the same harness another way: it changed the config of
  an existing container and restarted it. `./kit round` starts the server inside its own container. Only the mock
  engine ran that way.
- **Restart rules** (`--restart unless-stopped`) and what happens to an instance when the server reboots.
- **Qwen3.8-Flash-Next.** Its engine is built. There is no recipe for it yet, and its model files were not
  downloaded.
- **A real upstream update.** v0.2.30 is the newest release today. The update path was tried backwards, to 0.2.29
  and 0.2.26, and a conflict was not resolved to the end.
- **Sync on the server.** All of the above ran on the laptop. Not seen there: `zstd` unpacking a release, the
  file's `unpack.sh` after the real bundle, a release replaced under a stopped real instance, a real round's results
  on the way back.
- **The web page on the server.** Not opened there, not through an ssh tunnel, not with `--host` on a network, not
  in a browser other than headless Chromium. The cards' meters have not seen a real `nvidia-smi`. A build, a
  model's preparation and a real round were not started from the page (their commands are the kit's, tested
  above; a round was started with the mock engine). An upload of several GB was not tried: the largest was 0.2 MB.
- **Router mode on cards.** The owner of the server reported `1+3` running there on 2026-12-14. No log or figure of it
  was seen here, and `2+2` was not reported. That one port takes the smallest context of its
  engines was read in `serve/replicas.py`, not seen in a run. Which physical card an engine gets when the groups
  are not in card order (`--gpus 3+0,1,2`) rests on the cards being numbered in the container as on the host.
- **The `2gpu` variant.** Whether 256K of context for 3 requests fits on two A16 cards is not known.
- **The experts split on 3 and 2 cards.** It is on in `3gpu` and `2gpu` because the owner of the server tried it there
  and reported it better (2026-12-14, no figures, the number of cards not stated). The rounds measured it on 4 cards
  only. How much card memory is left with it on 3 or 2 cards is not known here.
- **The 3-card and 1-card variants** were not part of a round. On the laptop only their configs were made and started
  with the mock engine.
- **Host cards chosen as a subset** (`--gpus 1,2,3`). The kit passes them by device number; the order inside the
  container was not checked.
- **Automatic cards on real cards.** The choice was tested with pretend cards. That an A16 card in use always shows more
  than 1 GiB, and that the number in `nvidia-smi` is the one in `/dev/nvidia<N>`, is taken from how the kit ran before.
- **Other contexts and numbers of requests** than 256K with 4 on 4 cards. The memory figures are Strata's table, not a
  measurement here.
- Strata's own test suite on the patched tree was not run from the kit. It was run on the fork branch with the same
  tree (see the pull request text there).
