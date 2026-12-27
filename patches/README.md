# The A16 patches

`series` lists them in order. `./kit source apply` applies them on the pinned upstream commit. The result must be
the same tree every time: the kit records its hash in `RELEASE.json`.

| Patch | What it adds | Switches (all off by default) | Measured on 4x A16 |
|---|---|---|---|
| `a16/0001-head-and-matrix-split` | the output heads and the large matrices of one request run on all cards of a layer split | `STRATA_HEAD_SPLIT`, `STRATA_DENSE_SPLIT`, `STRATA_DENSE_SPLIT_BATCH` | rounds 6 to 9 |
| `a16/0002-expert-split-and-commit-overlap` | the experts of one request run on all cards; commits run at the same time | `STRATA_MOE_SPLIT`, `STRATA_MOE_SPLIT_BATCH`, `STRATA_MOE_SPLIT_SPARE`, `STRATA_COMMIT_OVERLAP` | round 14: one request 11% to 16% faster, same text in all 10 starts |
| `a16/0003-hot-expert-replication` | the n hottest experts of each layer also sit on every other card, and a window whose classes fall unevenly computes those experts on the least loaded card that holds them and still fits its share | `STRATA_MOE_SPLIT_HOT` | not measured yet (added 2026-12-16; candidate release 0.2.32-a16.2) |
| `a16/0004-rtx30-min-sm` | the RTX 30 (sm_86) paths of Strata 0.2.33 on cards with fewer than 14 SMs, such as the A16's 10-SM chips; on such a card the bit-plane output head stays off unless asked for | `STRATA_RTX30_MIN_SM` (with `STRATA_RTX30_Q4_EXACT=1`) | not measured (added 2026-12-18, release 0.2.33-a16.1) |
| `a16/0005-moe-split-fit` | a card that lacks room for its whole share of a group's experts takes the part that fits (hottest first) instead of the group not being split; the room a card keeps is a setting | `STRATA_MOE_SPLIT_FIT`, `STRATA_MOE_SPLIT_ROOM` | not measured (added 2026-12-18, release 0.2.33-a16.2) |
| `a16/0006-moe-split-early` | the other cards get a layer's input while the first card still routes and start its divided experts right after the routing; the window's own plan, which a divided layer does not read, is not launched | `STRATA_MOE_SPLIT_EARLY` (1, or 2: the shared expert starts after the routing too) | 3 cards, 2 tests: 2 gave +4% (one request) and +2% (long) in all three rows, 1 gave +1% and 0%; in the 3gpu recipe |
| `a16/0007-ple-split` | the two n-gram (PLE) matrices of layer 1 are computed on other cards while the first card runs layer 0 | `STRATA_PLE_SPLIT` | 3 cards, one test beside 0006: 0% and +2%, inside the noise, at most 1.5% possible; in the 3gpu recipe. The version of 0.2.37-a16.2 took memory the experts split needed; since 0.2.37-a16.3 the experts go first |
| `optional/qwen4-iq3-kernel` | a change to the IQ3 kernel made on the server in round 10 (`STRATA_GU_NT512` for IQ3 types, `STRATA_DOWN_SUB16`) | `STRATA_GU_NT512`, `STRATA_DOWN_SUB16` | round 10: no gain on clean runs. Kept for the record, not applied. Written for 0.2.30: on 0.2.32 one block in `iq_kernels.cu` (`native_gu_fused_kernel`) no longer applies, and it was not moved. |

The numbers and what was not tested are in [../results/RESULTS.md](../results/RESULTS.md).

### Moved to Strata 0.2.37 (2026-12-22)

0.2.37 rewrote much of the Qwen4-35B-A3B engine. 0001 and 0002 needed hand merges; 0003 to 0005 applied as they were.
Read in the code (not measured here):

- 0001: upstream added fused kernels for the GDN and attention matrices (the qkv/z group, the q/k/v group). Each now
  skips when the matrix is split over the cards (`in_split`), as the older fused kernels did; so does the GDN megakernel.
- 0002: upstream added `STRATA_VERIFY_LAYER_AR` (kept before the experts split's start-up) and `STRATA_SPLIT_COMMIT_ASYNC`,
  its own way for a layer split to commit without waiting. With both that and `STRATA_COMMIT_OVERLAP` set, upstream's is
  used. Upstream's is ignored while the engine takes several requests at once; ours is not.
- 0004 still covers every RTX 30 gate. `STRATA_KQP_CUDA` (28 SMs) and the new split top-k (68 SMs) stay refused on the A16.

Not like 0.2.33 and 0.2.36: 0.2.37 changes the default path on every sm_86 card. Its sm_86 table adds 13 switches
(`STRATA_HC_BF16TC`, `STRATA_K256_CPASYNC`, `STRATA_PF_GEMM_W8A8`, `STRATA_PA_I8_TR`, `STRATA_DQ_FAST`, `STRATA_Q8_V70`,
`STRATA_MMVQ_IL_86Q`, `STRATA_ATTN_PF`, `STRATA_UC_SWZ`, and four that refuse a 10-SM or 16 GB chip), and the decode
attention moves to FP16 tensor cores (`STRATA_QSA_DEC_FP16TC`). Some of them are not the same bits, so answers can
differ from 0.2.36. The Tune page has the ones that are not bit-exact, each with its off (`=0`).

### Moved to Strata 0.2.36.1 (2026-12-21)

All five applied without a conflict (only line numbers moved). 0.2.34 to 0.2.36.1 are mostly another model
(NemoChonk) and AMD, Intel and Mac work. For Qwen4-35B-A3B on NVIDIA, read in the code (not measured here):

- the changes to the decode path found in the diff are behind new switches (`STRATA_KQP_*`, `STRATA_REPEATABLE`) or for
  other hardware. For the A16 configs of 2026-12-17 the server gives the engine the same arguments and environment as 0.2.33.
- `STRATA_KQP_PARALLEL` (several requests on one card) admits an A16 chip. `STRATA_KQP_CUDA` needs 28 SMs and refuses it.
  Upstream's server switches both on only for K-quant builds in its own wide-window packages: never for this kit's engine.
- `STRATA_KQP_SPILL`: a card that holds a part of the experts (1gpu) keeps the hottest ones.
- the server reads some tool calls it used to miss, and warns when a card is nearly full.

### Moved to Strata 0.2.33 (2026-12-18)

0001 to 0003 applied without a conflict (only line numbers moved). What 0.2.33 brings for the A16, read in its
code (not measured here):

- the RTX 30 (sm_86) paths: kernels, serving rules, a DFlash2 memory bound, all behind `STRATA_RTX30_Q4` (fast,
  answers may change) or `STRATA_RTX30_Q4_EXACT` (the same arithmetic). They admit a card only with 14 SMs or more;
  an A16 chip has 10, so without 0004 they refuse it. With all of them off the engine runs as 0.2.32 did: nearly
  every engine change of 0.2.33 is behind them.
- exact mode switches on the bit-plane output head on a stage whose experts are all on the card (3gpu's case).
  The bit-plane head gave wrong text on the A16 in round 9, so 0004 keeps it off on cards it admits.
- a calibrated expert profile, `terminal/data/qwen4_strp_ranks.bin` (in the release), the same format as the kit's
  uniform one. The Tune setting "Which experts the card holds first" chooses it.
- DFlash2 for Qwen4 on Pascal and Volta cards. On sm_86 (the A16's family) DFlash2 was already there in 0.2.32;
  it needs its own drafter file (RadixArk/Qwen4-35B-A3B-Dflash2, 0.79 GB download), which the kit does not prepare.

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

## 0003: hot-expert replication (2026-12-16, in the series, not measured yet)

`a16/0003-hot-expert-replication.patch` adds `STRATA_MOE_SPLIT_HOT=n` (default 0: off): the n hottest experts of each
layer also sit on every other card, and a window whose classes fall unevenly computes those experts on the least loaded
card that holds them and still fits its share. It targets the imbalance RESULTS.md records: with random routing, 8 of
256 experts over 4 cards, the busiest card computes 36% to 44% of the entries for 1 to 3 tokens, not 25%. The hot set is
the slot order the profile-filled cache left the experts in; after adaptive swaps move slots the order is only a proxy.

Status: in `series`. Committed on top of the 0.2.32-a16.1 work branch (commit 44cd49084), `./kit source refresh` wrote
the file back from the commit, `./kit source apply` passes clean, and "build" is raised to 2 in `kit.json` - the
candidate release is **0.2.32-a16.2** (tree 3674011d26cb), its q4_lite engine built here 2026-12-16 (BUILD-OK, engine
0.1.81, `STRATA_MOE_SPLIT_HOT` confirmed in the binary). **Not measured**:
rule 4 wants a round with sampled requests before any gain is claimed, and the running instances stay on 0.2.32-a16.1
until such a round. Verified to pass `python tools/test_settings_register.py` in the edited tree (18/18). The extra
copies take about `n x (1 - 1/cards) x layers x expert bytes` on each card (about 190 MiB at n=16 over a 14-layer
stage), so the fullest cards would refuse them today: it wants the memory freed first. Probed live on the 3gpu
instance 2026-12-16 (`STRATA_MOE_SPLIT_HOT=8` and `=16`): the accepted group (layers 26-39) stays split with "rows
identical" - the check's bit-exactness passes at runtime - and each card's footprint grows 1430 -> 1531 -> 1615 MiB
as the math says, while the refused groups stay refused because the copies add to the need. No speed claim: the trial
ran contaminated; rule 4's round is still wanted.

Read on the laptop 2026-12-17 (static analysis, unconfirmed on a card). The patch file came over from the server with
the kit's own name as its author; its content is the server's, and `./kit source apply` gives the same tree
(3674011d26cb), so the release the server built is the one this series describes.

- The plan kernel never moves an expert of the owner's own class (`c != 0` comes first), so the hot copies of those
  experts on the other cards are never read: about half of the extra memory with 3 cards, a third with 4. Skipping
  them would save that memory; it is left as built, so that 0.2.32-a16.2 stays this tree.
- On the 3gpu instance the refused groups are refused for memory on the last card whatever the hot count. The way to
  room is fewer layers there (docs/TUNE.md, "All 40 layers in the experts split").
