# strata-a16-kit

Build Strata with the A16 patches, prepare a model for it, and serve it on a server with 4 NVIDIA A16 cards.
One command, `./kit`, does every step. The kit is a git repository. Strata is a submodule in `strata/`, always at
an untouched upstream commit. The A16 changes are patch files in `patches/`.

It is made for two machines:

| | Laptop | Server |
|---|---|---|
| Network | yes | none |
| Root | not needed | not needed |
| Does | follows upstream, fixes patches, builds the two images, test builds | builds the engine, prepares models, serves, measures |
| Gets things from | GitHub, Docker Hub | one bundle folder from the laptop |

Why images come from the laptop: the server's rootless podman cannot build or commit an image. So the kit never
changes an image on the server. Sources, build folders, models and data come in as bind mounts.

## What a release is

`./kit build` makes `out/releases/<release>/`:

```
engine-q4_lite/      strata, strata-vision, the CUDA 12.1 libraries they load, BUILD.json, SHA256SUMS
engine-flash_next/   the same for the other model shape
terminal/            Strata's Python server, from the same source
RELEASE.json         upstream commit, each patch with its checksum, image id, date
```

The name is `<Strata version>-a16.<n>`, for example `0.2.30-a16.1`. The Strata version is read from the source. `n`
is `build` in `kit.json`: raise it when you change a patch on the same Strata version. A release folder is never
changed after it is built. Several can sit side by side, and an instance names the one it runs.

The engine has one model shape compiled in (`q4_lite` for Qwen4-35B-A3B, `flash_next` for Qwen3.8-Flash-Next).
So there is one engine folder per shape. A model's recipe says which one it needs.

## First time

On the laptop:

```sh
git clone --recurse-submodules git@github.com:d4u-b/strata-a16-kit.git && cd strata-a16-kit
./kit doctor
./kit image build && ./kit image save      # pulls two base images (about 7 GB) the first time
./kit source apply                         # upstream + patches -> out/src/<release>
./kit build                                # optional here: a test compile, and a prebuilt release for the bundle
./kit bundle --images --release            # one folder: kit, Strata, images, release
```

Carry the bundle folder to the server. There:

```sh
sh unpack.sh $HOME/strata-a16-kit          # makes the kit, loads the images, unpacks the release, runs the doctor
cd $HOME/strata-a16-kit
vi site.env                                # KIT_MODELS and KIT_DATA
./kit doctor
./kit source apply && ./kit build          # skip when the bundle brought a prebuilt release
./kit model check qwen4-35b-a3b-gsq-rco-iq3_xxs --verify
./kit model prepare qwen4-35b-a3b-gsq-rco-iq3_xxs
./kit model config qwen4-35b-a3b-gsq-rco-iq3_xxs --instance qwen4
./kit serve start qwen4
```

`./kit serve start` takes free cards and refuses to start when there are not enough. The kit stops only what it started.
Stop your present server yourself when you want to switch.

To try a config with no cards and no model, on either machine: `./kit serve start <instance> --mock`. It runs
Strata's server from the release with its mock engine.

## Without a terminal

`./kit ui --background` serves the kit as a web page: the same commands as buttons, with each command and its
output shown. It needs only Python and works on the server. [docs/UI.md](docs/UI.md) says how to open it.

## Later: small files instead of the bundle

The bundle is for the first time. After it, `./kit sync make` writes one file with only what the server lacks:
0.2 MB for a change to a recipe, 58 MB for a rebuilt engine. On the server: `./kit sync apply <file>`.
[docs/SYNC.md](docs/SYNC.md) has the sizes, the first-time form without the build image (574 MB), and the way back
from the server to the laptop.

## When things change

- **A new Strata release:** [docs/UPDATING.md](docs/UPDATING.md). In short: `./kit source update v0.2.31`, fix
  what does not apply, build, `./kit sync make`, apply on the server.
- **A new model:** [docs/MODELS.md](docs/MODELS.md). A recipe in `models/` names the files, the conversion steps and
  the run config.
- **A change to the A16 patches:** [patches/README.md](patches/README.md).
- **Looking for more speed:** [docs/TUNE.md](docs/TUNE.md): change a setting, test it, compare.
- **Sharing with your team:** [docs/SHARE.md](docs/SHARE.md): one model name (for example `hdx-fast`) in front of
  this machine's instance and other servers (Strata or llama-server); a conversation's next turn goes back to the
  server that holds it. Modes switch this machine's instances, for example between 2 + 2 and 1 + 3 cards. Limits per
  teammate: requests at once, prompt and answer length, tokens an hour.
- **A measurement:** [harness/README.md](harness/README.md). What was measured so far: [results/RESULTS.md](results/RESULTS.md).

## Commands

```
./kit doctor                      check this machine
./kit source status|apply|update <tag>|refresh
./kit image build|save|load <file>|list
./kit build [--geometry G] [--jobs N] [--force]
./kit release list|show
./kit model list|check|prepare|lock|config <name>   (config: --variant 4gpu|3gpu|2gpu|1gpu, or --layout 1+3|2+2
                                  for a router; --gpus auto|1,2,3  --context 128k  --parallel 3)
./kit model switches <instance>|--all [--dry-run]   configs that exist already take the recipe's present switches
./kit serve plan|start|stop|logs|delete <instance>      ./kit serve status
./kit serve release <release> <instance>...|--all   the release they start on from now on (nothing restarts)
./kit serve start <instance> --cpu-cores N|all      N CPU cores of its own, on its cards' NUMA node (two instances on one machine)
./kit tune <instance> [name=value ...] | --list     see and change the engine settings (docs/TUNE.md)
./kit speed <instance> [--try 'name=value ...']     test the speed, as it is or with other settings
./kit round <instance> [--name N] [--releases OLD,NEW] [--pause] -- <harness arguments>
                                  (--releases: the same arms on two releases, side by side; docs/UPDATING.md)
./kit bundle [--images] [--release]
./kit sync make|apply|status|forget         small files after the first bundle (docs/SYNC.md)
./kit ui [--background|--stop|--url]        the same commands as a web page (docs/UI.md)
./kit share init|server|key|limit|start|stop|status|check|pi|config|mode   one model name for the team, its settings in share.conf (docs/SHARE.md)
```

`./kit -v <command>` prints every command the kit runs. The kit itself needs Python 3.6 or newer, git, tar and
podman. Everything else is inside the two images.

## Where things are

```
kit, kitlib/          the command (Python, standard library only)
kit.json              label, build number, card type, model shapes, image names
strata/               submodule: upstream Strata at the pinned commit
patches/              series (the order), a16/ (always applied), optional/ (on request)
images/               build.Containerfile (CUDA 12.1 compiler), run.Containerfile (Python for the server)
models/               one recipe per model
harness/, results/    the A/B harness and what it measured on 4x A16
scripts/              the build script that runs in the build image; unpack.sh of a bundle
ui/                   the web page's three files (kitlib/ui.py serves them)
site.env              this machine's folders (not in git; see site.env.example)
out/                  everything that is made (not in git): src, build, releases, images, bundles, sync, ui
```

`site.env` and `out/` never go into a commit. This repository is public: keep host paths, host names, user names
and keys out of the tracked files. They belong in `site.env`.

## What was tested, and what was not

See [docs/TESTED.md](docs/TESTED.md). It lists each part with the machine it ran on. Parts that could only run on
the server are named there as not tested.
