# Carrying changes between the laptop and the server

There are two kinds of file. A **bundle** is everything, once. A **sync** is only what the other machine lacks.

| What you carry | Size | What is in it |
|---|---|---|
| `./kit bundle --images --release` | 3.91 GB | the kit, Strata's source, the build image, the run image, the release |
| `./kit sync make --full` | 574 MB | the same without the build image: everything to run, nothing to compile |
| `./kit sync make` after a change to the kit (a recipe, a variant, the kit's code) | 0.2 MB | the kit's commits |
| `./kit sync make` after a rebuilt engine | 58 MB | the kit's commits and the one changed engine file (128 MB before packing) |
| `./kit sync make --data <file>` | the file's size | also a file of the data folder, a path under it; apply checks its checksum and moves a different file that is there aside (`.before-sync`) |
| `./kit sync make` after a new Strata commit, before a build | 2.2 MB | the kit's commits and Strata's new commits (0.2.29 to 0.2.30) |

All sizes were measured on the laptop with release 0.2.30-a16.1. The 3.91 GB are: build image 2.9 GB, release
0.55 GB, Strata's source 0.14 GB, run image 0.1 GB. A sync is small because three quarters of a release are the
CUDA libraries, which do not change from build to build, and because the images change rarely.

## The usual way

```sh
# laptop
./kit sync status                     # what the laptop takes the server to have, and what a sync would carry now
./kit sync make                       # -> out/sync/<name>.tar
# carry the one file; on the server, in the kit:
./kit sync apply /path/to/<name>.tar
```

The first sync after a bundle, or on a server with no kit at all, is applied by the file's own script, because the
kit there does not know `sync` yet:

```sh
tar xf <name>.tar && sh <name>/unpack.sh /path/to/strata-a16-kit
```

## What the laptop knows about the server

The laptop keeps a note, `out/sync/peer.json`: what the server last told it, and what the laptop sent since. A
bundle and every sync is added to the note when it is made. So the laptop takes a file it made as applied.

When that is not true (a file never arrived), or when you are not sure, ask the server. On the server:

```sh
./kit sync make                       # -> out/sync/sync-from-server-<date>.tar, well under 1 MB
```

Carry it to the laptop, and there `./kit sync apply <file>`. The note now holds exactly what the server has. The
same file brings the results of new rounds, the speed tests, the run configs, the doctor's report and edits made to the
kit there that are not committed (`kit-edits.diff`) into `out/from-server/<name>/`.
That folder holds the server's paths: `out/` is not in git, keep it that way.

`./kit sync forget` drops the note of what was sent. `./kit sync forget --all` also drops what the server told: the
next sync carries everything.

## When the server's kit was edited

A kit file that was changed on the server and not committed stops an apply, so that no edit is lost. When the sync brings
the very same content, it goes on. Otherwise it names the files; keep a copy and take the sync's version:

```sh
git diff > my-edits.diff && git checkout -- <the files>
```

## When a file does not fit

`./kit sync apply` looks first. If the file expects something the server does not have (a release file, an image,
a Strata commit), it changes nothing but the kit's commits and lists what is missing. Then make the answer file on
the server as above, apply it on the laptop, and make the sync again.

A release is put together beside the others, checked file by file against its list, and moved into place whole. A
release of the same name with other files is replaced, but not while an instance runs from it: stop the instance,
apply again, start it. Better: raise `"build"` in `kit.json` when you change what a release holds, so it gets a new
name and the old one stays for going back.

## When the apply says "unable to access 'https://github.com/…'"

and "Errors during submodule fetch: strata". A kit from before 2026-12-16 lets git fetch Strata from GitHub when the
file's commits move `strata/` to another release (the first time: 0.2.30 to 0.2.32). Nothing was changed. In the
kit, once:

```sh
git config fetch.recurseSubmodules false
./kit sync apply <the same file>
```

Strata's commits come from the file itself. The kit from 2026-12-16 on never asks the network here.

## Options

| | |
|---|---|
| `--kit-only` | only the kit's commits |
| `--full` | for a server that has nothing: forget the note, carry everything it needs to run |
| `--build-image` | also the build image (2.9 GB), for a server that compiles |
| `--release NAME` | this release instead of the current one |
| `--no-release` | no release |
| `--all-rounds` | on the server: every round's results, not only the new ones |

## What a sync does not carry

- **Model files and prepared files.** They are on the server and stay there.
- **`site.env`** and anything else that is not in git or in a release.
- **Run configs from the laptop to the server.** A config is made on the server from the recipe
  (`./kit model config`). The recipe is in the kit, so it travels.
- **The build image**, unless you ask. The server needs it only to compile. To build on the server's many cores,
  carry it once (`--build-image`, or the bundle).
