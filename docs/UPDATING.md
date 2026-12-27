# A new Strata release

The work is on the laptop. The server gets the result as one small file ([SYNC.md](SYNC.md)).

## 1. Move the pin and try the patches

```sh
git -C strata fetch --tags origin
./kit source update v0.2.31
```

This moves `strata/` to the new release and applies `patches/series` on it, one patch after the other, each as a
commit on a work branch (`out/src/.work/<release>`, a git worktree of the submodule).

Three things can happen.

**All patches apply.** The kit prints the new source tree. Go to step 2.

**A patch does not apply.** The kit stops and names the patch. Nothing is built from a half-patched tree. The work
tree is left in the middle of `git am`, with conflict marks in the files:

```sh
cd out/src/.work/<release>
git status                       # the files in conflict
# fix them, then
git add <files> && git am --continue
git am -3 ../../../../patches/a16/<the next patch>     # the ones after it, in order
cd -                             # back to the kit
./kit source refresh             # writes the fixed commits back into patches/a16/
./kit source apply               # must now pass clean
```

This is the step to do with Claude Code: open the kit on the laptop, say which release you moved to, and let it
resolve the conflict in the work tree. The rule for that work is in `patches/README.md`: every A16 change stays
opt-in, and with the switches off the engine must behave as upstream does.

**Upstream took a patch in.** `git am` says the patch is already applied or leaves an empty commit. Remove its line
from `patches/series`, delete the file, and run `./kit source apply` again.

## 2. Look at what else changed

`./kit source update` prints the files of the model sequence that changed between the old and the new pin (each
recipe lists them under `upstream.watch`). Read those diffs:

```sh
git -C strata diff <old>..<new> -- terminal/tools/iq_pack.py terminal/strata_control/prepared_files.py
```

- `prepared_files.py`, `REQUIRED` raised for a tool: that tool's output changed. `./kit model check` will say "old"
  for files it made, and `./kit model prepare` makes them again. You need not do anything else.
- New or changed arguments in what upstream's `setup.py` passes to a tool: change the recipe's step to match.
- `terminal/requirements.txt` changed: the run image's name changes with it (its tag ends with the hash of the
  requirements). `./kit doctor` says the run image is missing. Build and save it again and put it in the bundle.
- `tools/docker/Dockerfile.src` or `engine/CMakeLists.txt` changed build options: compare with
  `scripts/build_in_container.sh`.

## 3. Build and test on the laptop

```sh
./kit build                      # both shapes; the first one took 18 minutes on a 12-core laptop with 3 jobs
```

The laptop has no card. A build that compiles and an engine that prints its version is all it can show.

## 4. Commit and make the sync

```sh
git add strata patches kit.json models && git commit -m "Strata v0.2.31"
./kit sync status                # what the file would carry
./kit sync make                  # the kit's commits, Strata's new commits, the new release's changed files,
                                 # and the run image when Strata's Python packages changed
```

## 5. On the server

```sh
cd /path/to/strata-a16-kit
./kit sync apply /path/to/<name>.tar
./kit doctor
./kit model check <name>              # says what must be prepared again for this release
```

To compile on the server instead, it needs the build image once (`./kit sync make --build-image`, or the bundle).
Then send the sync with `--no-release` and run `./kit source apply && ./kit build` there.

Then measure before you switch. A new release can move the speed in either direction. One command runs the same
arms on the release in use and on the new one, and puts the two side by side:

```sh
./kit round <instance> --releases <old>,<new> --pause --name <short name> -- --stage update --rounds 3 --sample --long
```

- `--pause` stops every instance of the kit that holds a card (the two of a 2 + 2 mode, for example) and starts them
  again at the end, also when the round fails. With `./kit share`, the router sends the team to the other servers
  meanwhile.
- The arms are written for 4 cards (layers 11 / 11 / 11 / 7). Run the round on a 4-card instance. If you have none:
  `./kit model config <recipe> --instance r4 --variant 4gpu` writes one and starts nothing.
- `--stage update` is four arms: `base` (the instance as it is), `u_ref` (the live setting with every A16 switch
  off: upstream's own path), `u_fast` (the live setting written out) and `u_mem` (with the dense matrices in one VRAM
  slab, new in 0.2.32). Every arm sets every switch, so both releases run the same thing.
- The table at the end is also in `<data>/rounds/<name>-<new>/compare.md`: one request and four requests, the most
  memory on a card, and whether the text stayed the same. Within one release, `u_ref` and `u_fast` must give
  `base`'s text: then the A16 switches still keep upstream's answers. Between releases the text may differ: a new
  engine can round differently.
- Round 14 took 57 minutes for 17 arm runs on the server. `--stage update` with `--rounds 3` on two releases is 24.

On the page: **Measure**, choose the instance and the two releases, tick "Stop the instances on the cards", put
`--stage update --rounds 3 --sample --long` as the arguments, and start.

Nobody else may send requests to this machine during a round. `./kit sync make` afterwards carries the results to the
laptop. Only then:

```sh
./kit serve release <new release> --all          # or name the instances; nothing restarts
./kit serve start <instance> --replace           # each one that runs now
```

On the page: **Build**, the Releases card, "Use for every instance" on the new release; then **Serve**, Start
with "Replace" ticked for each one that runs. One instance alone: its Start options, choose the release, "Use this
release from now on". The release chosen there without that button counts for one start only.

Going back is the same with the old release name. Old releases stay in `out/releases` until you delete them.

## The build number

`kit.json` has a `"build"` number. The release name ends with it. Raise it when the patches change and the Strata version
does not, so that the new build gets its own folder and the old one stays. Set it back to 1 for a new Strata
version.

## A new CUDA or a new driver

The build image is CUDA 12.1 because driver 530.30.02 runs nothing newer. After a driver update on the server,
change `BASE` in `images/build.Containerfile` and `version` under `images.build` in `kit.json`, build and save the
image, and put it in a bundle. The old image stays loaded on the server until you remove it, so older releases can
still be rebuilt.
