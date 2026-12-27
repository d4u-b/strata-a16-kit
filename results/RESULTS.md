# A16 results so far

> **Do not use `STRATA_VHEAD_BITPLANE=1`.** On the server it produced "TheTheThe..." (reported 2026-12-12). Rounds 5 to 7 recommend
> it below, and that advice is wrong. Every test here ran at temperature 0 without penalties, and only that case is safe.
>
> Confirmed: without the switch the text is normal again (same server, same day).
>
> Cause, from reading the code of 0.1.77 and 0.1.78 (`engine/src/core/verify.cpp`), not reproduced on a GPU: this head picks the top token
> without writing the full list of scores. Requests with a temperature or a penalty draw from that list. With one request it is
> filled in once (`ensure_head_logits`), then the flag that asks for it is cleared and the recorded window never sets it
> again. With several requests (`sample_rows`) it is never filled in. So the sampler draws from old scores. Filling the list
> in each time would fix the text, but costs the full head again, so it would bring no speed for such requests.
>
> All speeds of rounds 6 and 7 other than `base` of round 6 were measured with this head on. Without it expect a few percent less
> (round 5: 4.8% for one stream). The split 12 / 12 / 12 / 4 does not depend on it. `STRATA_PIPED_MTP=2` was not tested here with a temperature.

Box: 4x NVIDIA A16 dies (sm_86, 10 SMs each), engine 0.1.77, Qwen4-35B-A3B GSQ-RCO IQ3_XXS, `--spec 3 --spec-min-p 0.5`,
int8 KV. Short prompts, 256 tokens per answer, greedy. Median of 2 rounds on 2026-12-12 (round 4). Long prompts were not
measured.

## The split and the number of slots

| setting | one stream, tok/s | 4 streams, tok/s in all | 8 streams | text = base |
|---|---|---|---|---|
| `base` (auto: 10 / 10 / 10 / 10 layers) | 55.1 | 79.1 | - | yes |
| 11 / 11 / 11 / 7 | 55.0 | 89.9 | - | yes |
| **12 / 12 / 12 / 4** | 55.1 | **100.9 (+28%)** | - | yes |
| 12 / 13 / 13 / 2 | 55.2 | 95.9 | - | yes |
| 13 / 13 / 13 / 1 | 55.0 | 100.0 | - | yes |
| 12 / 12 / 12 / 4, `parallel: 8` | 54.8 | 103.0 | **149.8** (156.8 and 142.9) | yes (8 streams: no base to compare) |

## What did not pay

- **Drafts in the stream groups** (`STRATA_PIPED_MTP=1`): +2% to +4% on the best splits, and the 4-stream text changed, also
  from one run to the next. `=2` was slower.
- **P2P hand-off:** +1.5%, inside the noise. It is measured again in round 5.
- **Draft window** (`--spec 2`, `4`, `--spec-min-p 0.3`, `0.7`, `STRATA_SPEC_COST`): none faster for one stream.
- **The host thread's core** (`hc_last`): 55.1 against 55.0. CPU pinning is not the limit.

Greedy text depends on how many tokens a window checks at once: every changed draft window (`--spec 2`, `4`, ...) also
changed the text. So a changed text alone does not prove a fault in a drafting switch. It does mean the output is not
identical to today's.

## Where one stream's time goes

From the engine's timers, "code" prompt: 40.0 ms per window, 2.44 tokens per window (the other two prompts: 34.8 ms and
1.62 tokens, 38.8 ms and 2.13). An earlier estimate here of 63 ms and 3.3 tokens was wrong.

| part | ms per window |
|---|---|
| check of the window on the 4 cards (layers and output head) | 34.5 |
| draft chain | 4.6 |
| commit | 0.9 |

Kernel shares inside the check (profile run, 36.5 ms of GPU time): experts 11.2 ms (31%), dense query/key/value matrices
6.2 ms (17%), output head 4.4 ms (12%). The draft chain spends 1.6 of its 2.3 ms per step on its own, smaller head.

The output head reads 398 MiB in 3.8 ms for one token: about 109 GB/s, on a card rated at 200 GB/s.

## Two limits outside the engine

- **Power.** With 4 streams the cards reach 62 to 67 W against a 62.5 W limit, and the clock falls from 1755 MHz to as low
  as 1335 MHz. Only an administrator could change that, and the card may not allow it.
- **One stream uses one card at a time**, so no split can make it faster. Only cheaper kernels can.

## Round 5: the engine's own switches (2026-12-12)

22 switches, each alone on 12 / 12 / 12 / 4, two rounds, then the winners together. Same short prompts.

- **One switch is worth turning on: `STRATA_VHEAD_BITPLANE=1`.** A window takes 36.5 ms instead of 38.0. One stream
  55.4 -> 57.9 tok/s (+4.8%), 4 streams 100.3 -> 105.6 (+5.3%), faster in both rounds, text identical (12 of 12 and 8 of 8).
  It takes about 280 MiB on the last card.
- **`STRATA_QSA_SPLIT_ATTN` and `STRATA_Q8_INPLACE` looked faster (+3.5%, +4.2%) and are not.** They changed the text, and
  the new text happened to accept more drafts. Their windows are not shorter (38.7 and 38.3 ms against 38.0).
- **The other 19 gave nothing** beyond the noise. 4 streams vary by up to 6% from one start to the next. Two defaults are
  confirmed: `STRATA_EXP_MODE=0` costs 16%, `STRATA_MMVQ_IL=0` costs 4%.
- **The winners together were no faster than the bit-plane head alone:** 58.5 and 104.3 tok/s. With 8 slots, 8 streams gave
  142 against 148 without them, inside the noise.

### The 4-stream number counts the prompts too

The four streams of one run decoded at about 27, 30, 34 and 38 tok/s each. That fits requests whose prompts are read one
after another at the start, about 0.8 s each (derived from the speeds, not timed). The last one, with all four running, shows
about 150 tok/s in all. So the 100 tok/s above is prompt reading and decoding together.

With the bit-plane head the last card is busy 46% of the time instead of 70%. Its windows take 4.25 ms, those of the others
6.4 ms. So 11 / 11 / 11 / 7 should now balance better. Round 6 measures it.

## What the box really does

From the server's own `/metrics` (`a16-history.json`, 244 requests, before the new split):

- A prompt is 118,000 tokens on average and 97% of it is reused.
- 566,000 tokens came out in 11,299 s of decoding: 50 tok/s. Prompt reading took 717 s, 6% of the two together.
- 77% of the drafts were kept (67% in the test prompts here).
- The number of drafts suggests that most tokens came while one request ran (an estimate: several at once run no drafts).
- In the last 12 requests two usually ran at once, each at about 38 tok/s.
- Reading 13 new tokens took 0.94 s, and 24 took 0.72 s.

Rounds 3 to 5 used short prompts, one stream and four or more. They did not measure this use. Round 6 does.

## Round 6: long conversations (2026-12-12)

14 settings, two rounds (the profile one round), no failures. Conversation A is about 82,000 tokens, B about 52,000. Follow-ups
of up to 400 tokens, greedy: three in A alone, then two in each at the same time. "Two requests" is all their output divided by the wall
time, reading included. The bit-plane head is on in every row but `base`.

| setting | one request, tok/s | two requests, tok/s in all | 4 short streams, tok/s in all | first read, tok/s |
|---|---|---|---|---|
| `base` (12 / 12 / 12 / 4) | 56.8 | 62.2 | 100.2 | 2064 |
| `r_bp`, same split | 59.2 (+4.3%, +4.4%) | 66.0 (+6.6%, +5.5%) | 107.5 | 2040 |
| `r_bp11` (11 / 11 / 11 / 7) | 55.7 | 64.0 | 108.8 | 2292 |
| `r_pm1` (= `r_bp11` + 1 draft per slot) | 55.6 | 72.5 (+20.0%, +13.0%) | 102.1 | 2318 |
| **`r_pm2`** (= `r_bp11` + up to 2 drafts per slot) | 56.2 | **78.2 (+25.4%, +25.9%)** | **91.4** | 2361 |

Changes are against `base` in the same round.

- **Drafts for two requests pay: `STRATA_PIPED_MTP=2` with `--batch-mtp`.** +25% over `base` in both rounds, +22% over the same
  split without drafts. 78% of the drafts were kept. With 4 short streams it costs 16% against `r_bp11`.
- **The bit-plane head holds at long context:** windows of 42.5 to 44.3 ms instead of 44.3 to 46.3, text identical (6 of 6).
- **The split does not change one request's speed.** Window times on the two splits are equal for equal windows. The lower
  one-request numbers of 11 / 11 / 11 / 7 come from a different text with fewer accepted drafts. Why the text differs from
  `base` at 82,000 tokens is not known. 11 / 11 / 11 / 7 read the long prompts about 12% faster in every setting that used it.
- **Long context is cheap.** A one-token window takes 23.1 ms at 82,000 tokens and 21.4 ms on a short prompt.
- **Not worth it:** `STRATA_SLOT_READ` (one 750-token follow-up took 8.6 s instead of 1.5 s, in both rounds; with
  `_AHEAD` 3.4 to 3.7 s), `STRATA_PIPED_CONCURRENT`, `--spec 4`, `--spec 5`, `--lookup-max-t 8`, `--lookup-chain 2`.
- **DFlash2 runs, with mixed results:** 59.0 tok/s at long context, but 53.8 against 57.8 on short prompts. It drafts for
  one request only.

Where the cards' time goes at 82,000 tokens (kernel profile, 34.0 ms per window, all four cards together): experts 9.9, the
GDN layers' q8 + qkv products 4.6, output head 2.3, output projections 2.3, shared expert 1.8, attention 1.4. The rest is spread
over many small steps. Drafting adds about 6 ms per window on top.

Not tested: `STRATA_PIPED_MTP=2` on 12 / 12 / 12 / 4. With drafts the last card is the busiest (54% against 36%), so that
split may suit two requests better. Three requests at once were not tested either.

## The links between the cards (`pcie_probe.py`, 2026-12-12)

Direct copies work between all four cards. One copy: 9.0 us for 8 KiB, 12.7 us for 32 KiB, 6.56 GB/s for 16 MiB; through RAM
about twice as long. All pairs are equal. One exchange of 24 KiB from every card to every other: 42.9 us on the cards alone,
85.2 us with Python queueing the steps (59.3 and 138.6 us through RAM).

So the links would allow a tensor split. The work sets the limit. Estimates, nothing built, from round 6's profile (about 43 ms
per window at 82,000 tokens with the draft layer, 2 exchanges per layer or 1 for the experts alone, perfect balance):

| divided over the cards | part of the window | window | one request |
|---|---|---|---|
| experts only | 9.9 ms | 37.3 to 39.0 ms | x1.10 to x1.15 |
| experts, shared expert, q8 + qkv products, output projections, head | 20.9 ms | 30.8 to 34.1 ms | x1.26 to x1.40 |

Two requests already keep more than one card busy, so they would gain less.

**Correction (2026-12-12):** "perfect balance" is too kind to the experts. With random routing (a simulation, 8 of 256 experts on 4
cards), the busiest card computes 36% to 44% of them for 1 to 3 tokens, not 25%. With 40 exchanges of 43 to 85 us that leaves
about x1.05 to x1.11 for the experts alone.

The output heads are the better first step: one exchange per head instead of 40, and rows divide evenly. Estimate: the main head
from about 4 ms to 1.5 ms, the draft head about 1 ms less per step, so about x1.1 for one request. Built as `STRATA_HEAD_SPLIT`
(`head-split.patch`), not run on a GPU yet. Round 8 measures it.

## Round 7: drafts that follow the load (2026-12-12)

8 settings, two rounds, no failures. All use the bit-plane head. `base` runs engine 0.1.77, the others 0.1.78 with the patch
`piped-mtp-load.patch` (`STRATA_PIPED_MTP_LOAD`: the most drafts per slot with 1, 2, 3, 4 slots running). Tok/s in all, median of 2.

| setting | one long | two long | 2 short | 3 short | 4 short | first read |
|---|---|---|---|---|---|---|
| `base`: 11 / 11 / 11 / 7, 2 drafts | 56.2 | 77.2 | 83.3 | 119.6 | 94.1 | 2312 |
| `l_new`: the same on 0.1.78 | 56.3 | 79.0 | 86.0 | 112.9 | 91.3 | 2268 |
| **`l_s12`: 12 / 12 / 12 / 4, 2 drafts** | **59.1** | **76.0** | 83.9 | 120.0 | **106.3** | 2032 |
| `l_one`: 12 / 12 / 12 / 4, 1 draft | 59.2 | 73.0 | 86.7 | 127.2 | 105.5 | 2059 |
| `l_none`: 12 / 12 / 12 / 4, no drafts | 59.2 | 66.5 | 87.6 | 119.6 | 107.2 | 2049 |
| `l_load`: 12 / 12 / 12 / 4, patch 2,2,1,0 | 59.2 | 75.7 | 82.3 | 127.5 | 96.9 | 2075 |
| `l_load1`: 12 / 12 / 12 / 4, patch 2,2,1,1 | 59.3 | 74.9 | 84.0 | 120.9 | 103.0 | 2061 |
| `l_load11`: 11 / 11 / 11 / 7, patch 2,2,1,0 | 56.9 | 78.3 | 85.5 | 114.3 | 85.1 | 2323 |

- **The split solves it, the patch does not.** With 12 / 12 / 12 / 4, two drafts cost nothing measurable at 4 streams (106.3
  against 107.2 without drafts) and keep most of the gain for two long conversations (+14% against no drafts on this split).
- **The patch made 4 streams slower** (96.9, and 85.1 on the other split). The likely reason: at 0 drafts the draft layer still
  follows every token, so the last card pays for drafting and gets no drafts. The last card was the busiest (70% and 78%).
  The patch was taken out of the engine again.
- **0.1.78 is not measurably faster or slower than 0.1.77** here: within 3% at one and two requests, inside the noise at 3 and 4.
- **12 / 12 / 12 / 4 reads long prompts about 12% slower** than 11 / 11 / 11 / 7.
- Short streams vary by up to 10% between starts, so the differences at 2 and 3 short streams are not proven. At 2 short streams
  drafts gave nothing.

Recommended: `layer_split` 12,24,36, `STRATA_PIPED_MTP=2`, `--batch-mtp`, without the bit-plane head (see the top). No new engine is needed.

## Round 8: the output heads on all four cards (2026-12-12)

6 settings, two rounds, no failures. `STRATA_HEAD_SPLIT` ran on GPUs for the first time. All requests use temperature 0.7, top-p 0.9 and
repetition penalty 1.05 with a fixed seed. No bit-plane head anywhere. All on 12 / 12 / 12 / 4 with 2 drafts per slot, except `h_nodraft`.
`base` is engine 0.1.77, the others 0.1.78. Tok/s, median of 2.

| setting | one short | one long | two short | two long | 4 short |
|---|---|---|---|---|---|
| `base` | 49.8 | 51.2 | 75.9 | 71.7 | 95.8 |
| `h_ref`: new engine, nothing divided | 49.8 | 50.9 | 78.7 | 72.5 | 91.7 |
| `h_main`: main head | 53.5 | 55.2 | 79.8 | 75.1 | 99.5 |
| `h_draft`: draft head | 52.7 | 54.4 | 75.9 | 74.8 | 101.1 |
| **`h_all`: both** | **56.9** | **57.5** | **86.1** | **76.1** | **98.1** |
| `h_nodraft`: both, no drafts with several requests | 56.8 | 57.3 | 87.3 | 62.1 | 96.8 |

- **Both heads divided: one request +14% short and +12% long** (+14.7%, +10.3% by round), two long conversations +6% (+3.5%, +9.0%).
  At 4 streams +2%, inside the noise.
- **Same scores.** The start check found every bit equal in all runs, and the one-request short answers equal `base` (6 of 6). Long and
  4-stream answers differ from run to run, also between the two `base` runs. No answer repeated itself without end.
- **The heads alone, for one token:** main 3.74 -> 1.07 ms, draft 1.6-1.8 -> 0.47 ms. Above a perfect quarter that is about 0.13 and
  0.05 ms for the exchange.
- **Drafts for two long conversations still pay with sampling:** 76.1 against 62.1 without.
- It takes about 170 MiB more on each of the first three cards.

Recommended after round 8: `h_all`. Round 9 replaces it.

### What dividing the layers could add (estimates, nothing built)

From round 6's profile and a window of about 38 ms, with 43 to 85 us per exchange and the uneven experts counted:

| divided as well | saved per window | one request |
|---|---|---|
| experts only, 1 exchange per layer | 2 to 4 ms | x1.06 to x1.13 |
| experts, shared expert, q8 + qkv products, output projections, 2 exchanges per layer | 6 to 9 ms | x1.18 to x1.32 |

### Correction: what the layers' matrices can add (2026-12-12)

The x1.18 to x1.32 above counted small matrices as if a quarter of their time were saved whatever the exchange costs. Per layer, from
round 6's profile at about 3 tokens per window:

| part | per layer now | divided (estimate) |
|---|---|---|
| q/k/v and gate products of the 30 GDN layers | 0.26 ms | about 0.11 ms |
| output product | 0.08 ms | about 0.05 ms |
| shared expert | 0.06 ms | no gain, not built |

The heads of round 8 give the exchange: 10 to 20 us plus the data at 6.5 GB/s. Together about 5 ms of a 38 ms window: x1.1 to x1.15 for
one request. Built as `STRATA_DENSE_SPLIT` (`dense-split.patch`), not run on a GPU yet. Round 9 measures it.

## Round 9: the layers' large matrices on all four cards (2026-12-12)

5 settings and a profile run, two rounds, no failures, sampled requests as in round 8. Tok/s, median of 2.

| setting | one short | one long | two short | two long | 4 short |
|---|---|---|---|---|---|
| `base`: the live config of that day | 49.8 | 51.6 | 76.6 | 57.1 | 98.7 |
| `d_ref`: both heads | 56.8 | 57.7 | 85.8 | 74.6 | 98.7 |
| `d_in`: heads, the mixers' input matrices | 61.5 | 61.8 | 67.5 | 55.8 | 61.8 |
| `d_all`: these and the output matrices | 61.8 | 62.5 | 62.6 | 55.4 | 57.9 |
| **`d_solo`: as `d_all`, only while one request runs** | **61.5** | **62.2** | **85.8** | **76.1** | **102.5** |

- **One request gains about 8%** over the heads alone (+8% short, +8% long), 23% and 21% over `base`. Below the estimate of x1.1 to x1.15:
  a window got 2.7 to 3 ms shorter, not 5 ms.
- **Several requests lose 21% to 41% when their windows are divided too.** With `STRATA_DENSE_SPLIT_BATCH=0` they lose nothing.
- **`base` ran without drafts for several requests** (no `--batch-mtp` line in its log). In round 8 it had them, and two long
  conversations gave 71.7 instead of 57.1.
- **Same scores:** every matrix passed the bit check on every card. The one-request short answers equal `base` (6 of 6). No endless repeats.
- Start check, one GDN layer's input matrices, 3 tokens: about 180 -> 90 us. Copying rows back beats writing them directly, except for
  small blocks. The engine picks per size.
- Memory: the most loaded card reached 11.8 GB of 15 (`d_solo`).

Experts, from `d_prof`: about 10.5 ms of a 32 ms window (2.6 tokens), the largest part left. Estimate if divided: 3 to 4.6 ms less,
x1.09 to x1.15 for one request only. Each card would also hold a quarter of the other cards' experts, about 2 GiB.

Recommended now: `d_solo` (`split_on.py`).

## Round 10: run on the server by Qwen4 (2026-12-13), reviewed here

Qwen4 built an engine on the server (commit `b161ba76c`, deployed as `engine-0.1.78-a16-opt`): the tensor split of rounds 8 and 9, plus
a gate/up kernel with 512 threads for IQ3 (`STRATA_GU_NT512=1`) and an unused switch for the down projection. It then tested four more
switches that the engine already had. Two rounds, sampled requests, same prompts as round 9.

**Half of the run cannot be used.** Until about 11:20 another client was reading a long prompt: in six of the eight first-round runs one
prompt ran at 9 to 11 tok/s. `base` in the first round is among them, so the "text equal to base" column and the medians of the run's own
summary are not reliable. The numbers below are from the clean runs only (round 2, and both rounds of `o_nt` and `o_all`).

**The headline (60.2 -> 65.5 tok/s for one request) is mostly a first-request effect.** The first measured request after each start
carries about half a second of first-use work in some starts and not in others (106 windows at 37.8 ms against 32.6 to 33.2 ms with the
same text). The `code` prompt therefore reads either about 64 or about 73 tok/s, whatever the setting.

Tok/s, clean runs:

| setting | short prose / facts | long: edit / log / tests | two long | 2 short | 4 short |
|---|---|---|---|---|---|
| `base`: engine 0.1.77, no split | 43.8 / 49.8 | 54.0 / 43.1 / 54.2 | 59.6 | 79.1 | 97.2 |
| `o_ref`: new engine, nothing divided | 43.7 / 49.8 | 54.8 / 43.1 / 56.0 | 63.6 | 78.6 | 97.5 |
| `o_solo`: heads and matrices on 4 cards (round 9's `d_solo`) | 55.1 / 61.7 | 66.5 / 56.5 / 65.3 | 70.4 | 82.5 | 104.6 |
| `o_nt`: + `STRATA_GU_NT512=1` | 55.1 / 61.5 | 66.1 / 56.1 / 64.9 | 70.8 to 72.8 | 82.4 to 87.7 | 98.6 to 104.9 |
| `o_lk`: + `STRATA_PIPED_LOOKUP=1` | 55.4 / 61.9 | 66.0 / 56.4 / 65.6 | 71.4 | 87.6 | 102.8 |
| `o_topk`: + `STRATA_TOPK_SPLIT=1` | 55.2 / 61.8 | 66.8 / 56.8 / 65.6 | 71.7 | 87.1 | 107.8 |
| `o_attn`: + `STRATA_QSA_SPLIT_ATTN=1` | 58.2 / 64.2 | 67.8 / 56.1 / 70.8 | 77.3 | 76.5 | 92.5 |
| `o_all`: all four | 57.8 / 63.8 | 66.4 / 59.6 / 68.5 | 74.5 to 75.2 | 82.1 to 89.0 | 96.3 to 97.8 |

- **Split attention is the one that helps one request:** a window of a long conversation gets about 1.4 ms shorter (draft -0.9 ms, verify
  -0.4 to -0.6 ms), 3.5 to 4%. Two long conversations gain 6 to 10%. Four short requests lose 7 to 10%.
- **Split attention is also the only one that changes the text.** Every other setting gave exactly the text of `base` in the clean runs.
  With split attention the text is different but the same in every run: a difference in rounding. No answer repeated itself without end.
  (Corrected after round 14: this holds for the short answers. The long answers differ from run to run in this data too, see there.)
- **The new gate/up kernel is correct and gains nothing here:** same text, a window about 0.5% longer.
- **Split top-k:** exact, about 0.5% faster on one long request.
- **Lookup drafts for several requests:** exact. In the two-long test 305 of 334 lookup drafts were kept, with no net gain there. It can
  pay when two requests copy much text from their context.
- The kernel change also makes IQ3 packs on RTX 40 and 50 cards take the 512-thread kernel, where that switch is on by default. That is a
  default change on cards nobody measured, so it is fine for this server's build and not for a pull request as it is.

Recommended after round 10 (round 14 replaces it): `o_all` without `STRATA_GU_NT512`. `o_all` as it runs today is within 1% of that.

## Round 14: the experts on all four cards, and the commits at the same time (2026-12-13)

9 settings, two rounds (the profile one round), sampled requests as in rounds 8 to 10. `STRATA_MOE_SPLIT` and `STRATA_COMMIT_OVERLAP` ran on
GPUs for the first time. Every `m_` setting runs engine 0.1.79 (`engine-0.1.79-a16-moe`) on 12 / 12 / 12 / 4. `base` is the live config of
that day: another engine build (`engine-q4-latest`) with both heads, the matrices, split attention, lookup drafts and split top-k on. Its
short answers equal `m_fast`'s, token for token.

The first two starts of the run ended in `base` itself: the server answered "draining", and podman could not restart the container
("paused or unknown state"). Both times the run stopped itself after two failed starts. The third start, in a new container, ran without a
failure, and the cards were quiet before every test.

Tok/s, median of 2. The first prompt after a start is left out: in some starts it carries about 0.4 s of first-use work (74 or 86 tok/s
on the same windows).

| setting | short: prose / facts | long: edit / log / tests | two long | 2 short | 4 short |
|---|---|---|---|---|---|
| `base`: the live config | 57.8 / 63.8 | 63.5 / 59.7 / 67.3 | 70.1 | 81.5 | 92.2 |
| `m_ref`: heads and matrices on 4 cards | 55.4 / 61.8 | 65.8 / 56.2 / 69.0 | 75.0 | 85.0 | 103.2 |
| `m_moe`: and the experts | 61.8 / 70.8 | 76.5 / 62.5 / 74.9 | 76.3 | 90.4 | 108.0 |
| `m_moe5`: the same, 5 spare results a card | 60.2 / 69.0 | 74.2 / 61.5 / 75.3 | 75.9 | 89.1 | 114.3 |
| `m_commit`: `m_ref` and the commits at the same time | 56.3 / 63.0 | 68.2 / 56.5 / 67.9 | 76.5 | 84.6 | 105.9 |
| `m_all`: experts and commits | 62.8 / 72.3 | 73.0 / 63.5 / 78.0 | 72.7 | 90.5 | 112.2 |
| `m_win`: `m_all`, the draft layer looks back 8192 tokens | 62.8 / 72.2 | 80.9 / 63.8 / 78.3 | 74.6 | 90.2 | 107.9 |
| **`m_fast`: `m_all` with split attention, lookup drafts, split top-k** | **66.2 / 74.6** | **73.7 / 65.7 / 80.3** | 73.3 | 94.7 | 100.2 |

- **The experts on 4 cards: one request +11% to +16%.** Short 55.4 / 61.8 -> 61.8 / 70.8, the first two follow-ups at 82,000 tokens
  65.8 -> 76.5 and 56.2 -> 62.5. The two rounds agree within 0.3% on the short prompts. On equal windows the check of a window got 2.8 to
  4.9 ms shorter: 24.5 -> 21.7 ms for windows of 2.1 tokens on average, 29.3 -> 24.9 for 2.9, 32.9 -> 28.0 at 82,000 tokens.
- **Same results, bit for bit.** The start check ran every expert of every layer both ways and found the rows identical, for all four
  groups of layers in all 10 starts. No group was refused and no window size was kept whole. The short answers equal `m_ref`'s in every run
  of every setting without split attention (6 of 6 each), and so does the first follow-up at 82,000 tokens (11 of 11 runs). No answer
  repeated itself without end.
- **Start times, us for one layer, by tokens in the window:** layers 0-11: 114 -> 89, 219 -> 130, 321 -> 163, 443 -> 197. Layers 12-23:
  127 -> 95, 247 -> 138, 353 -> 175, 489 -> 211. Layers 24-35: 135 -> 97, 261 -> 141, 380 -> 183, 531 -> 219. Layers 36-39:
  140 -> 104, 271 -> 157, 388 -> 191, 526 -> 241. A real window gains about 60% of what these add up to (4.3 of 6.8 ms at 2.9 tokens).
- **Memory, measured: 2.0 to 2.2 GiB more on each of the first three cards and 2.6 GiB on the last** (worked out before: 2.1 and 2.5).
  At the peak of the tests `nvidia-smi` showed 13,809 of 15,356 MiB on the fullest card with `m_all` (1.5 GiB free) and 14,039 with `m_fast`
  (1.3 GiB free). Without the experts' copies: 11,777 (`m_ref`) and 11,997 (the live config). The engine's own count of free memory is 0.1 to
  0.2 GiB lower. During the tests a card took 0.3 to 0.5 GiB more than after loading, most of it at the first test with several requests.
  Images and three or more long conversations at once were not tested.
- **2 spare results beat 5** for one request: 61.8 / 70.8 against 60.2 / 69.0, in both rounds. Fewer than 2 was not tested.
- **Several requests lose nothing.** Their windows are not divided. Two long 75.0 -> 76.3, 2 short 85.0 -> 90.4, 4 short 103.2 -> 108.0;
  the two rounds of one setting differ by up to 7% in these tests.
- **Commits at the same time: +1% to +2% for one request.** The commit step of a window went from 0.90 to 0.29 ms (0.63 -> 0.21 for
  windows of 2.1 tokens), the check stayed the same. Short 55.4 / 61.8 -> 56.3 / 63.0, the same in both rounds. Same short answers (6 of 6).
- **The draft layer looking back 8192 tokens is not worth it.** Its step at 82,000 tokens got 1.2 ms shorter (3.95 -> 2.77 ms), but two
  of the three follow-ups then kept fewer tokens per window (1.90 -> 1.81 and 2.55 -> 2.41). One follow-up gained 5%, two nothing, and
  the text changed. With split attention the step already takes 2.8 to 3.1 ms.
- **`m_fast` against the live config: one request +14% to +17% short, +10% to +19% long.** Both give the same short answers on the same
  windows, which then take 27.4 ms instead of 32.5 (the first prompt, in a start without the first-use work), 24.7 instead of 28.2, 25.8
  instead of 30.2. Two long
  70.1 -> 73.3, 2 short 81.5 -> 94.7, 4 short 92.2 -> 100.2.
- **The three other switches of `m_fast` gain 3% to 5% for one request and cost with four short requests:** 100.2 against 112.2. Round 10
  found that split attention is the one that costs there.
- While one request runs the cards are now busy 50 / 46 / 46 / 42% of the time (before: 38 / 38 / 38 / 28%). No card left 1755 MHz, and
  none took more than 54 W.

### Long answers differ from run to run, with every engine

The second and third follow-up of the long conversation gave `m_ref`'s text in 6 of the 9 runs that had a new switch on. In 3 runs they
gave another text. `m_ref` gave the same text in both of its rounds. This is not caused by the new switches:

- `m_moe` in round 1 and `m_commit` in round 2 gave the same other text, and they share no new switch. `m_all` in round 1 gave a third.
- The engines of round 10 have none of the new code and do the same. `o_nt`, clean in both rounds and with the same settings, gave two
  texts for the second follow-up. `base` and `o_ref` there differ in the third.
- `base` of this round gave different texts in its two rounds, from the first follow-up on.
- The windows change before the text does. The first follow-up gave the same text in all runs, in 140 or 141 windows in most of them and in
  130 and 132 in the two runs that later gave the same other text. So the number of drafts offered is not the same in every run.

Why the drafts differ from run to run was not known then. A likely cause, from reading the code and not confirmed by a test: the engine
chooses how many tokens to draft from the round times it measures while it runs, and those differ a little each time.
`STRATA_SPEC_FIXED=1` switches that choice off (`spec_fixed` in `./kit tune`).

Recommended after round 14: `m_fast`, that is the live config with engine `engine-0.1.79-a16-moe`, `STRATA_MOE_SPLIT=1` and
`STRATA_COMMIT_OVERLAP=1`. `split_on.py on` writes it into the live config and keeps the old one; `split_on.py off` goes back. Watch the memory of the first three cards for the first days. Without `STRATA_MOE_SPLIT` the memory is as before.

### What a window costs (from the profile arm `m_prof` and a fit over the runs)

One request at 82,000 tokens, all splits on, engine `engine-0.1.79-a16-moe`. A window (2.84 tokens checked, 2.49 kept) took 33.7 ms: the
check 29.4, the drafts 4.0, the commit 0.3. The cards' layers run one after the other: 8.9, 8.2, 8.2 and 4.2 ms.

| step of the check | ms a window | on how many cards |
|---|---|---|
| experts | 6.5 | all |
| hyper-connections | about 6.5 | one |
| large matrices | 3.1 | all |
| out projection | 2.3 | all |
| keys, values and index of the attention layers | 2.1 | partly all |
| shared expert | 1.9 | one |
| attention | 1.7 | one |
| output head | 1.5 | all |
| the rest (plan, recurrence, router, choice of blocks) | 3.4 | one |

- **The hyper-connections are now the largest step that runs on one card only.** Dividing them has not been tried.
- A window costs about 15.4 ms for its first token and 6.0 ms for each further one (without the experts split 8.7, without any split 9.1).
  So one more guess pays when it is kept about every second time. Drafts that are kept more often are worth more than longer ones.

## One card: reported from the server (2026-12-14)

The server's owner reports **53 tok/s decode and 829 tok/s prefill** on one A16 with the switches that the recipe's `1gpu` variant has now:
3 requests at once, 128K context, 2,000 experts on the card. The kit has no log of it: the prompts, the temperature, the number of requests
and the speed before the change were not noted. `./kit speed <instance>` on a 1-card instance would give a line to compare with.

## Four cards: reported from the server (2026-12-15)

The server's owner tested with `./kit speed` and found two changes to `m_fast` faster: layers 11 / 11 / 11 / 7 in place of
12 / 12 / 12 / 4, and `STRATA_P2P_HANDOFF=1` (the direct hand-over, alone about +1.5% before the expert split). The recipe's `4gpu` has
both since then. The figures and the memory of the cards with this split have not reached the kit; `./kit sync make` on the server
brings the speed tests.


## Round 15: Strata 0.2.32 against 0.2.30 (2026-12-16)

The same four arms on each release, on the server's 4 A16 cards, one after the other: `./kit round r4 --releases
0.2.30-a16.1,0.2.32-a16.1 --pause -- --stage update --rounds 3 --sample --long`. Layers 11 / 11 / 11 / 7, the direct
hand-over, 4 requests at once, 256K context, sampled with fixed seeds. 24 starts, none failed, no answer that repeats
itself. `base` is the recipe's `4gpu` and has the same switches as `u_fast`, so each release ran that setting twice:
the two differ by 0.1% with one request and 1.5 to 2.5% with four. That is the noise.

| arm | one request, tok/s | four requests, tok/s | long talk, one request | most memory on a card, MiB | text = base |
|---|---|---|---|---|---|
| `base` | 76.3 -> 74.3 | 113.5 -> 125.1 (+10.2%) | 78.6 -> 78.6 | 14,197 -> 14,151 | 9/9, 9/9 |
| `u_ref` (A16 switches off) | 52.1 -> 50.6 | 89.2 -> 93.6 (+4.9%) | 56.4 -> 55.5 | 11,667 -> 11,623 | 9/9, 9/9 |
| `u_fast` | 76.2 -> 74.3 | 115.2 -> 122.1 (+6.0%) | 77.5 -> 79.2 | 14,197 -> 14,151 | 9/9, 9/9 |
| `u_mem` (+ `STRATA_NATIVE_DENSE_ARENA=1`) | 76.1 -> 74.3 | 114.7 -> 122.1 (+6.4%) | 78.4 -> 80.4 | 14,219 -> 14,011 | 9/9, 9/9 |

Medians of 9 answers (3 prompts, 3 runs) for one request, of 3 runs for four requests, of 9 turns of 385 to 400 tokens
at 81K and 50K tokens of context for the long talk.

- **The A16 switches keep upstream's text on 0.2.32.** With one request, every arm gave `base`'s text for all 9
  answers, `u_ref` too. Between the releases the text differs (0 of 9 the same), in `u_ref` as well: upstream's
  engine rounds differently, not the patches.
- **One request: the same speed.** The median of 9 is one prompt's answer. By prompt (means of 3 runs), 0.2.32 is -1.1 to
  +2.0% on code (one slow run of 85.5 tok/s now and then, on both releases), +1.4 to +2.0% on prose and -2.4 to
  -2.9% on facts. Its answer to the facts prompt keeps fewer drafts (58.9%
  instead of 64.0%); prose keeps more. One step of the engine (time over the steps it took) is 0.3 to 2.0% slower.
- **Four requests: faster.** The runs of the three arms with the A16 switches: 0.2.30 112.0 to 119.2 tok/s, 0.2.32
  118.4 to 125.3 (only 0.2.30's best and 0.2.32's worst overlap); `u_ref` 86.5 to 91.2, then 93.0 to 95.9. With four
  requests 0.2.32 offers 9% fewer drafts (1,025 instead of 1,123 per 1,600 tokens) and keeps 5% more (725 instead of
  690). Why it drafts that way was not looked up in upstream's code.
- **Long talks** (one request at 81K tokens): the same, 78.6 and 78.6. Reading the 81K-token prompt: 2,347 and 2,366
  tok/s. Two requests at once: -5 to +7% by arm, no direction.
- **The dense arena** (`u_mem`, new in 0.2.32): its slab holds 204 to 362 MiB per card, and the cards use 88 to 142 MiB
  less than `u_fast` (most on a card: 14,011 MiB instead of 14,151). Speed and text as `u_fast`. Not in the recipe:
  it saves memory, it was not measured faster.
- **Four requests' text is not fixed from run to run**, on either release: `base` against `u_fast`, the same switches,
  11 of 12 on 0.2.30 and 8 of 12 on 0.2.32. One request: 9 of 9 always.

## Tuning 3 cards on 0.2.37-a16.1 (`./kit speed`, 2026-12-22 to 24)

One engine on 3 cards, 256K context, 3 requests at once, sampled with fixed seeds. The same settings move by about 3% from
test to test (one request, long conversation) and by about 10% with two requests.

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | text |
|---|---|---|---|---|
| `STRATA_HC_SOA128=1`, first test | 72.1 -> 77.6 (+8%) | 71.4 -> 79.2 (+11%) | - | other |
| `STRATA_HC_SOA128=1`, second test | 72.5 -> 78.2 (+8%) | 72.2 -> 76.8 (+6%) | 87.8 -> 92.4 (+5%) | other |
| `STRATA_HC_WIDE=0`, a control that does nothing here | 72.5 -> 72.6 | 72.2 -> 72.2 | 87.8 -> 87.6 | same |
| `STRATA_GR_DOWN_NOSPILL=1` | 72.1 -> 74.5 (+3%) | 71.4 -> 75.0 (+5%) | - | other |
| `STRATA_HC_Q8_UP_FAST=2` | 72.1 -> 75.1 (+4%) | 71.4 -> 76.0 (+6%) | - | other |
| both of these | 72.1 -> 77.2 (+7%) | 71.4 -> 78.1 (+9%) | - | other |
| two windows under way, draft layer on the first card | 72.1 -> 72.5 (+1%) | 71.4 -> 73.1 (+2%) | - | other |

- **`STRATA_HC_SOA128` is in the 3gpu recipe.** It replaces the two kernels below it, so they are not used with it.
- **It rounds differently in one case.** Upstream's own test (`gr_parity`, linked to this release's kernels, on one A16 chip):
  windows of 2 to 8 tokens give the same bits as the default kernel. A window of one token differs by at most 4.8e-7.
  The default kernel differs from itself by the same amount between a window of one token and a wider one.
- `STRATA_SPLIT_MTP_BATCH=1`: prompts read at 2,338 and 2,417 instead of about 2,225 tok/s, decoding unchanged. In the recipe.
- The other settings tried gave nothing or cost speed. The Tune page has each result.

With `STRATA_HC_SOA128` in the base (2026-12-24, three rounds, each against its own base):

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | text |
|---|---|---|---|---|
| `STRATA_SM86_PERF`, `STRATA_SH_Q8_REUSE`, `STRATA_MTP_DUAL_STREAM`, `STRATA_GDN_PIPE_T8`, each alone | 79.2 -> 78.5 to 78.7 | 79.7 -> 79.4 to 79.6 | - | other |
| all four together | 79.2 -> 78.8 (-1%) | 79.7 -> 79.9 | - | other |
| English draft words (`--mtp-draft-vocab`, `draft_vocab_en.bin`) | 78.5 -> 80.7 (+3%) | 79.4 -> 81.4 (+3%) | - | same |
| the same and `--mtp-q4=all` | 78.5 -> 79.6 (+1%) | 79.4 -> 81.0 (+2%) | - | other |
| context 224K | 78.5 -> 79.2 (+1%) | 79.4 -> 80.1 (+1%) | - | same |
| context 128K | 78.5 -> 81.7 (+4%) | 79.4 -> 82.8 (+4%) | - | same |
| English draft words, context 176K | 78.6 -> 81.5 (+4%) | 77.1 -> 83.8 (+9%) | 92.5 -> 95.7 (+3%) | other |
| English draft words, context 128K | 78.6 -> 84.1 (+7%) | 77.1 -> 85.0 (+10%) | 92.5 -> 96.8 (+5%) | other |

- **In the 3gpu recipe: the English draft words, at 256K.** 128K is faster, but the server's owner keeps the longer context.
- The base of the last round was low in the long conversation (77.1; the two before it 79.4 and 79.7).
- A trial that only switched the engine's timers on said "other text" too, so that word proves nothing in the first round.
- Only at 128K do all 40 layers share their experts. At 256K layers 12-25 stay on one card, at 224K and 176K layers 0-11.
- `layers=15/13/12` with `moe_split_room=768`: 78.0 -> 79.2 (+2%), 78.5 -> 79.8 (+2%), two requests 94.4 -> 94.9 (+1%), prompts
  read at 2,339 instead of 2,483 tok/s, same text. Layers 0-14 were refused instead of 12-25. Not used.
- **The English draft words hold up**: taking them out again cost 2% with one request, 4% in the long conversation and 4% with
  two requests (80.7 -> 78.9, 81.4 -> 78.3, 96.2 -> 92.5; one run).
- `STRATA_IQ3_SH9=1 STRATA_MOE_SH9=0` without `STRATA_GU_NT512` (another expert kernel, same text): +3% and +4% in a first test,
  then twice nothing (-1% and 0%) beside a control that does nothing (-1%). Not used.
- `STRATA_BATCH_DIRECT_SLOT=1` with `STRATA_SPLIT_OWN_BUFFERS=0`, both splits also for several requests and 896 MiB of room: it
  drops the extra conversation, every expert is shared at 256K, and one request is no faster (0%). Not used, no patch made.
- The same settings gave 78.0 to 80.7 (one request) and 78.4 to 81.4 (long) as a first row on this day. A gain of 3% needs a
  second test with a control such as `STRATA_HC_WIDE=0`.
- **Where a step's 30.1 ms go** (long conversation, engine timers on, 2.4 tokens a step): large matrices 7.8, experts 7.5,
  hyper-connections 3.5, drafts 3.1, shared expert 1.7, main head 1.6, the rest about 5. The three cards work in turn
  (7.5, 9.1 and 10.0 ms), which is why each is about half busy with one request.

### Where the memory goes: 3 cards, 256K, 3 requests at once (start log of 0.2.37-a16.1, 2026-12-24)

GiB, layers 12/14/14, 14.59 GiB usable on each card:

| | first card | second card | third card |
|---|---|---|---|
| weights without experts | 0.81 | 0.95 | 0.90 |
| output head | - | - | 0.39 |
| conversations: 3 slots | 2.66 | 2.68 | 3.54 |
| conversation of the path for a request alone | 0.96 | 0.96 | 1.25 |
| draft layer with its state for 3 slots | - | - | 1.70 |
| experts of the card's own layers | 2.95 | 4.12 | 4.21 |
| buffers for reading prompts | 1.51 | 1.51 | none of its own |
| copies of the other cards' experts | 1.40 | 2.37 | 0.98 |
| the rest (slices of matrices and heads, work buffers) | 0.82 | 0.79 | 0.83 |
| **free with everything loaded** | **3.48** | **1.20** | **0.79** |

The first card's weights and the "rest" row are what the log's other figures leave.

## Tuning 1 card on 0.2.37-a16.1 (`./kit speed`, 2026-12-24)

128K context, 3 requests at once, 2,000 of the 10,240 experts on the card, `STRATA_HC_SOA128=1` on in the base.

| change | one request, tok/s | long conversation, tok/s | follow-up starts after |
|---|---|---|---|
| English draft words | 50.6 -> 52.6 (+4%) | 49.8 -> 52.5 (+5%) | 1,154 -> 1,148 ms |
| `--expert-cache auto` | 50.6 -> 51.2 (+1%) | 49.8 -> 51.8 (+4%) | 1,154 -> 876 ms |
| `--pcie-frac 0.2` | 50.6 -> 48.8 (-4%) | 49.8 -> 49.3 (-1%) | 1,154 -> 1,168 ms |
| `STRATA_HC_WIDE=0`, a control that does nothing | 50.6 -> 51.0 (+1%) | 49.8 -> 49.7 | 1,154 -> 1,157 ms |

- **`--expert-cache auto` is not safe on one card.** With the English draft words the engine ran out of memory while it answered
  short questions, in 4 of 4 tests: alone, with `STRATA_BATCH_DIRECT_SLOT=1`, with `STRATA_SLOT_KV_ELASTIC=1` and with
  `STRATA_VERIFY_LAYER_AR=1`. The first test in the table ended without it, so a short test does not show the danger.
- **3,000 experts with `STRATA_BATCH_DIRECT_SLOT=1` and `STRATA_VERIFY_LAYER_AR=1`, English draft words: it ran, and gave one request
  nothing more.** 52.2 tok/s (one request), 52.8 (long), 57.5 (two requests), follow-up after 1,084 ms. The English words alone gave
  52.6 and 52.5 earlier that evening. The base with two requests was 52.1. The other rows of that test, its base too, had other
  people's requests in them and count for nothing.

A clean repeat on 2026-12-26, English draft words in the base, nobody else on the card:

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | follow-up starts after |
|---|---|---|---|---|
| base: 2,000 experts | 53.2 | 51.2 | 51.2 | 1,168 ms |
| 3,000 experts, `STRATA_BATCH_DIRECT_SLOT=1` | 53.3 (+0%) | 53.5 (+4%) | 57.4 (+12%) | 1,072 ms |
| the same and `STRATA_VERIFY_LAYER_AR=1` | 53.2 (+0%) | 52.8 (+3%) | 57.9 (+13%) | 1,076 ms |

- Two requests at once: 57.4 to 57.9 with the 3,000 experts in three tests on two days, 51.2 and 52.1 without them.
- `STRATA_VERIFY_LAYER_AR=1` adds nothing.
- The memory held (`./kit speed INSTANCE --only full`, 3,000 experts and the direct slot): three conversations of 93,867, 94,703
  and 95,807 tokens at once, three turns each, then a short question. All were answered; at most 13,550 MiB of the card were in
  use, and the last turn ran at 65.2 tok/s together. One test. The `1gpu` recipe has this setting now.

## Better guesses on 3 cards (`./kit speed`, 2026-12-27, 0.2.37-a16.1, 256K, 6 rounds, temperature 0.7)

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | new prompt, tok/s | guesses kept |
|---|---|---|---|---|---|
| base | 80.8 | 83.3 | 99.2 | 2,488 | 63% |
| `STRATA_SPEC_COUPLED=1` | 79.8 | 82.1 | 102.3 | 2,490 | 64% |
| the same and `STRATA_SPEC_GUMBEL=1` | 80.2 | 82.6 | 101.0 | 2,487 | 65% |
| both and `--spec 4` | 78.4 | 84.1 | 99.7 | 2,488 | 58% |
| `STRATA_HC_WIDE=0`, a control that does nothing | 80.3 | 81.5 | 101.6 | 2,483 | 62% |
| `STRATA_PF_GEMM_W8A8=0` | 80.3 | 81.2 | 101.6 | 2,300 | 62% |

- **Sampled guesses give nothing**: every difference is as small as the control's.
- **`STRATA_PF_GEMM_W8A8=0` reads new prompts 8% slower** and decodes as fast as the control. Strata turned that kernel off for
  this chip family after 0.2.37, because a recall test at 128K found 4 of 5 facts with it and 5 of 5 without. Not repeated here.

## The other cards start sooner, 3 cards (`./kit speed`, 2026-12-27, 0.2.37-a16.2, 256K, one run)

`STRATA_PF_GEMM_W8A8=0`, `STRATA_P2P_HANDOFF=1` and `STRATA_AUX_CPUS=auto` on in the base. The text was the same in every row.

| change | one request, tok/s | long conversation, tok/s | new prompt, tok/s | guesses kept |
|---|---|---|---|---|
| base | 81.1 | 82.1 | 2,312 | 65% |
| `STRATA_MOE_SPLIT_EARLY=1` | 81.6 (+1%) | 81.8 (0%) | 2,299 | 65% |
| `STRATA_MOE_SPLIT_EARLY=2` | 84.1 (+4%) | 83.8 (+2%) | 2,297 | 65% |
| `STRATA_MOE_SPLIT_EARLY=1 STRATA_PLE_SPLIT=1` | 79.8 (-2%) | 80.5 (-2%) | 2,298 | 66% |
| both and `STRATA_MOE_SPLIT_SPARE=0` | 80.2 (-1%) | 80.1 (-2%) | 2,299 | 65% |
| `STRATA_HC_WIDE=0`, a control that does nothing | 81.2 (0%) | 80.6 (-2%) | 2,301 | 64% |

- `STRATA_MOE_SPLIT_EARLY=2` looked like a gain; the next test confirmed it (below).
- **The two rows with `STRATA_PLE_SPLIT` are not a fair test.** In release 0.2.37-a16.2 its copy took its memory first. The third
  card then had 1,998 MiB free for a share of layers 0-11 that needs 2,025, so those layers were not divided. Release 0.2.37-a16.3
  gives the experts their room first. `STRATA_MOE_SPLIT_SPARE=0` was measured only in this state.
- Layers 12-25 stay on one card in every row, as before at 256K.

### The second test (2026-12-27, 0.2.37-a16.3, 6 rounds, the same base)

| change | one request, tok/s | long conversation, tok/s | new prompt, tok/s | next turn, ms | guesses kept |
|---|---|---|---|---|---|
| base | 80.1 | 83.0 | 2,308 | 748 | 63% |
| `STRATA_MOE_SPLIT_EARLY=2` | 83.1 (+4%) | 84.3 (+2%) | 2,303 | 748 | 62% |
| the same again, as the last row | 83.2 (+4%) | 84.3 (+2%) | 2,305 | 747 | 62% |
| **`STRATA_MOE_SPLIT_EARLY=2 STRATA_PLE_SPLIT=1`** | **83.4 (+4%)** | **86.0 (+4%)** | 2,303 | 744 | 63% |
| `STRATA_MOE_SPLIT_EARLY=2`, 2 requests at once instead of 3 | 79.5 (-1%) | 81.2 (-2%) | 2,320 | 697 | 62% |
| `STRATA_HC_WIDE=0`, a control that does nothing | 80.1 (0%) | 83.1 (0%) | 2,308 | 747 | 63% |

- **Both are in the 3gpu recipe since then.** `STRATA_MOE_SPLIT_EARLY=2` was faster in all three of its rows, with the same text.
  What `STRATA_PLE_SPLIT` adds (0% and +2%) is one test and inside the noise. Its start check found the rows identical and says
  that the first card alone needs 442 to 464 us for the two matrices (3 tokens), about 1.5% of a step: it cannot bring more.
- **2 requests at once instead of 3 made no room for the experts.** The third card had 2,140 MiB free instead of 2,162. A card
  with room for its own prompt buffers and 1.5 GiB more takes them (`generate.cpp`, 1.51 GiB here), and that used up what the
  missing request left. Worked out from the start log of 2026-12-24 it comes to 2.08 GiB free, the log says 2.09. The same rule
  explains why 15/13/12 with 768 MiB of room failed on 2026-12-24. `STRATA_SPLIT_OWN_BUFFERS=0` turns it off. With it all copies
  should fit at 256K, with 3 requests on layers 15/13/12 or with 2 on 12/14/14. They did (next test).

### Every expert shared at 256K (2026-12-27, 0.2.37-a16.3, 6 rounds, both settings above in the base)

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | new prompt, tok/s | next turn, ms | long conversations at once, tok/s together | most memory in use, MiB |
|---|---|---|---|---|---|---|---|
| base | 83.3 | 85.9 | 99.1 | 2,303 | 741 | 3: 99.4 | 12,013 / 14,389 / 14,883 |
| `layers=15/13/12 STRATA_SPLIT_OWN_BUFFERS=0` | 87.3 (+5%) | 91.1 (+6%) | 100.3 (+1%) | 2,136 (-7%) | 767 | 3: 84.8 (-15%) | 12,675 / 13,841 / 14,539 |
| `parallel=2 STRATA_SPLIT_OWN_BUFFERS=0` | 87.9 (+6%) | 89.0 (+4%) | 101.1 (+2%) | 2,300 | 766 | 2: 82.3 | 10,859 / 11,813 / 14,607 |
| `STRATA_HC_WIDE=0`, a control that does nothing | 83.3 (0%) | 83.5 (-3%) | 100.0 (+1%) | 2,301 | 744 | 3: 98.0 | 12,013 / 14,389 / 14,883 |

- **With `STRATA_SPLIT_OWN_BUFFERS=0` every layer shares its experts at 256K**, in both rows, and one request is 4% to 6% faster.
  Same text. The three conversations held 133,000 tokens each, and memory was enough in every row.
- **15/13/12 is slower in two other cases.** New prompts are read 7% slower: the first card then runs 15 layers, and 14/15 of 2,303
  is 2,149. Three long conversations at once gave 85 instead of 98 to 99 tok/s together (one sample). Why is not known; the longest
  card is a guess.
- **The fullest card has more room than before**: 817 MiB free at the peak instead of 473.
- By the same calculation, which came within 0.03 GiB of what this test left on each card, 14/14/12 is the only split with every
  expert shared and no card above 14 layers. It is the next test.

### Layers 14/14/12 (2026-12-27, 0.2.37-a16.3, 6 rounds, the same base)

| change | one request, tok/s | long conversation, tok/s | two requests, tok/s | new prompt, tok/s | next turn, ms | 3 long conversations at once, tok/s together | most memory in use, MiB |
|---|---|---|---|---|---|---|---|
| base | 83.3 | 85.9 | 99.2 | 2,304 | 746 | 96.7 | 12,013 / 14,389 / 14,883 |
| **`layers=14/14/12 STRATA_SPLIT_OWN_BUFFERS=0`** | **87.7 (+5%)** | **88.9 (+3%)** | **100.7 (+2%)** | 2,218 (-4%) | 768 | **104.6 (+8%)** | 12,429 / 14,091 / 14,537 |
| `layers=15/13/12 STRATA_SPLIT_OWN_BUFFERS=0` | 87.3 (+5%) | 91.1 (+6%) | 100.0 (+1%) | 2,135 (-7%) | 768 | 83.3 (-14%) | 12,675 / 13,841 / 14,539 |

- **14/14/12 is in the 3gpu recipe since then**, with `STRATA_SPLIT_OWN_BUFFERS=0`. Same text, every expert shared.
- **15/13/12 is slower with three long conversations at once in both tests** (84.8 and 83.3; the base gave 99.4, 98.0 and 96.7).
  It was 2% faster than 14/14/12 in the long conversation of one user.
- New prompts are read 4% slower with 14/14/12. Its longest card has as many layers as the base's, so the number of layers does
  not explain it all. The fourth attention layer on the second card is a guess.
- **All of 2026-12-27 together, 3 cards at 256K:** one request 80.1 -> 87.7 tok/s (+9%), long conversation 83.0 -> 88.9 (+7%),
  between tests of the same day.
