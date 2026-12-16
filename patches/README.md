# The A16 patches

`series` lists them in order. `./kit source apply` applies them on the pinned upstream commit. The result must be
the same tree every time: the kit records its hash in `RELEASE.json`.

| Patch | What it adds | Switches (all off by default) | Measured on 4x A16 |
|---|---|---|---|
| `a16/0001-head-and-matrix-split` | the output heads and the large matrices of one request run on all cards of a layer split | `STRATA_HEAD_SPLIT`, `STRATA_DENSE_SPLIT`, `STRATA_DENSE_SPLIT_BATCH` | rounds 6 to 9 |
| `a16/0002-expert-split-and-commit-overlap` | the experts of one request run on all cards; commits run at the same time | `STRATA_MOE_SPLIT`, `STRATA_MOE_SPLIT_BATCH`, `STRATA_MOE_SPLIT_SPARE`, `STRATA_COMMIT_OVERLAP` | round 14: one request 11% to 16% faster, same text in all 10 starts |
| `optional/qwen4-iq3-kernel` | a change to the IQ3 kernel made on the server in round 10 (`STRATA_GU_NT512` for IQ3 types, `STRATA_DOWN_SUB16`) | `STRATA_GU_NT512`, `STRATA_DOWN_SUB16` | round 10: no gain on clean runs. Kept for the record, not applied. Written for 0.2.30: on 0.2.32 one block in `iq_kernels.cu` (`native_gu_fused_kernel`) no longer applies, and it was not moved. |

The numbers and what was not tested are in [../results/RESULTS.md](../results/RESULTS.md).

### Moved to Strata 0.2.32 (2026-12-16)

Both patches had conflicts in `engine/src/core/verify.cpp` and `mtp.cpp`, now resolved. Upstream added:

- fused q/k/v and gate projections for 8-bit (Q8_0) matrices. On a layer that `STRATA_DENSE_SPLIT` divides, they
  stay off: the cards compute those matrices already. They need the query or input matrices in 8 bits too; IQ3_XXS
  has those in 4 to 6 bits (ISTA-DASLab's model card), so for it nothing changes. The K-quant builds have them in 8.
- a smaller draft vocabulary (`STRATA_MTP_2TIER_VOCAB`, opt-in). The divided draft head runs only with the whole
  vocabulary; with a smaller one the head runs on its own card, as upstream does.
- a fused shared expert (`STRATA_MOE_SH9`, on by default only on RTX 50 cards). Where it runs, the experts are not
  divided.
- its own block around the experts' launch. `STRATA_MOE_SPLIT` sits inside it.

## Rules for a change

1. Every A16 change is behind a switch that is off by default. With all switches off, the engine must do what
   upstream does. This is what lets a new upstream release be taken without fear.
2. A new switch gets its entry in `terminal/data/settings-register.json` and its row in `docs/SETTINGS.md`, in the
   same patch. Strata's own test checks this: `python tools/test_settings_register.py` in the patched tree.
3. A patch is one topic. A new idea is a new patch file and a new line in `series`.
4. No gain is claimed without a round on the server, and a round always includes requests with sampling
   (`--sample`): a test with temperature 0 only once missed a broken switch.

## Changing a patch

```sh
./kit source apply                  # makes the work branch
cd out/src/.work/<release>          # a normal git checkout: one commit per patch
# edit, then put the change into the commit it belongs to:
git commit -a --fixup <commit> && git -c sequence.editor=true rebase -i --autosquash <upstream commit>
cd - && ./kit source refresh        # writes the commits back as patch files
./kit source apply                  # must pass clean
git diff patches/                   # read what changed, raise "build" in kit.json, commit
```

A new patch: commit it on top in the work tree, add its line to `series` (the name you want under `a16/`), then
`./kit source refresh`.

The patches are also a branch on GitHub (`a16-tensor-split` in the fork). That branch and these files should hold
the same change. After `refresh`, the work branch can be pushed there, or the fork's commits exported here with
`git format-patch`.
