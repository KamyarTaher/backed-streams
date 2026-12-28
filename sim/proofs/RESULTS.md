# Results of the proof suite

Written by `bash proofs/run_proofs.sh --write`. Python 3.12.15, Z3 5.5.0, forge 1.11.0-Homebrew, 6 processes.

- 16 of 16 theorems proved: 14,446 obligations on 4,025 paths, 26 s in the solver.
- 34 broken versions, each caught with an input that breaks the code when replayed.
- 4 of 4 checks passed. 0 findings open. 63 s in all.

An obligation is one question to the solver, answered "unsat": no input breaks the claim. Solver time is CPU time.

| | Theorem | Code it runs on | Obligations | Paths | Broken versions caught | Solver |
|---|---|---|---|---|---|---|
| T1 | The service stream is never blocked or cut | `swa.envelope` | 26 | 26 | 2 | 0.3 s |
| T2 | The weights never pass 1, and the cap holds | `swa.envelope`, `f02.WeightRecord` | 78 | 26 | 2 | 0.5 s |
| T3 | At least 1 - rho of the spare weight keeps burning | `swa.envelope` | 52 | 26 | 2 | 1.0 s |
| T4 | Self-payment has nonpositive expected profit under the collateral and exposure assumptions | `theory.fake_profit`, `theory.payout_per_collateral` | 160 | 150 | 4 | 0.4 s |
| T5 | Hit and run does not pay, even if nobody watches the exit | `theory.payout_per_collateral_dormant_safe` | 118 | 113 | 2 | 0.2 s |
| T6 | Linear grants do not grow by splitting unless the per-stream ceiling binds | `registry.Registry.grants`, `theory.fake_profit` | 508 | 172 | 2 | 1.3 s |
| T7 | Honest support at launch terms, running and including exit | `theory.honest_cost` | 14 | 10 | 3 | 0.1 s |
| T8 | The exposure at which fakes enter, exactly | `theory.release_value`, `theory.payout_per_collateral` | 21 | 7 | 1 | 0.2 s |
| T9 | Old streams never fill f02's table | `registry.Registry on f02.Ledger` | 1,385 | 1,498 | 2 | 5.8 s |
| T10 | A frozen stream cannot leave with its collateral | `registry.Registry` | 1,280 | 314 | 3 | 2.7 s |
| T11 | A grant is paid once, however often it is collected | `registry.Registry.collect` | 940 | 518 | 1 | 3.1 s |
| T12 | One veto cannot split a promotion | `solidity/OpenStreams.sol`, `swa.SWA`, `f02.Ledger` | 34 | 0 | 3 | 0.1 s |
| T13 | The Solidity gate cannot overflow or pass 1e18 | `solidity/OpenStreams.sol` | 345 | 83 | 2 | 0.7 s |
| T14 | The contract and the model are the same function | `solidity/OpenStreams.sol`, `swa.py` | 251 | 49 | 2 | 0.3 s |
| T15 | The registry never pays outside the collateral rule | `registry.Registry.grants`, `share_map` | 9,216 | 1,032 | 2 | 9.2 s |
| T16 | Promoted streams share one envelope | `swa.SWA.open_records` | 18 | 1 | 1 | 0.1 s |

## Broken versions

One word of the code or of the claim is changed. The proof has to fail, and the input the solver finds has to break the
changed code when it is replayed.

| | What was broken | What the counterexample does |
|---|---|---|
| T1 | slope rounded up instead of down | the weights pass 1 by 1 atto, 2 epochs after the write |
| T1 | w2 and F left out of the room | the weights pass 1 by 1 atto, 0 epochs after the write |
| T2 | cap taken as a floor | open passes its cap by 1 atto |
| T2 | ramp that never stops | open passes its cap by 999999999999999997 atto |
| T3 | starting weight taken from the end of the ramp | 1000000000000000000 parts in 1e36 over rho * R, 0 epochs after the write |
| T3 | slope of w1 copied without rho | 999999999999999990 parts in 1e36 over rho * R, 4 epochs after the write |
| T4 | bounty left out of `fake_profit` | the same fake is worth -1.27 instead of -0.88 |
| T4 | 10% less collateral than the rule asks | a fake expects +0.5% of what it is paid over 6 quarters |
| T4 | rule set for 15% exposure, truth at 10% | a fake expects +12.0% of what it is paid over 14 quarters |
| T4 | the part paid at once left out of lam | a fake expects +2.2% of what it is paid over 6 quarters |
| T5 | default rule at 15%, exit not watched | one quarter, then exit: +18.87% of the payout |
| T5 | dormant-safe rule computed for a one-quarter escrow | one quarter, then exit: +10.20% of the payout |
| T6 | grants from a square-root score | two copies take 27,193 FIL where one takes 21,142 |
| T6 | the ceiling per stream as a defence against copies | two streams are granted 35,999 FIL where one is held at 22,000 |
| T7 | 82% promised at 10% exposure | 72.2% at 10% exposure and 10% a year |
| T7 | 82% promised at 14% a year | 75.1% at 15% exposure and 14% a year |
| T7 | 83% promised at 15% exposure | 82.2% at 15% exposure and 10% a year |
| T8 | threshold one point too low | at 11.7% exposure a fake is in profit after 10 quarters |
| T9 | slash without draining the vault's row | after 128 slashed streams f02 refuses every new share map: stream 100 payable row reservation 129 exceeds maximum |
| T9 | grants installed for a stream closed during the hold | a stream slashed during the hold comes back into the share map and is paid |
| T10 | close_idle without the check for a freeze | the operator walks away with 1,000 FIL while frozen |
| T10 | finish_exit without the check for a freeze | the operator walks away with 1,000 FIL while frozen |
| T10 | escrow that keeps vesting while frozen | the operator walks away with 90 FIL while frozen |
| T11 | a ceiling that is not lowered by what was paid | two calls to `collect` pay 7,200 FIL on a grant of 3,600 |
| T12 | the contract vetoes the weights and leaves the other half | promote of 101, veto the weights: stream 101 is listed wrongly |
| T12 | the model vetoes one stream and leaves the weights | promote of 101, veto a registration of 101: the gate check of quarter 3 fails: pending call (None, 'StepWeightRecords') is invalid: stream 101 not found |
| T12 | the contract forgets when a pair lands | promote of 101, land, veto the weights: the gate check of quarter 3 fails: f02 refuses the batch with the open streams: pending call (None, 'StepWeightRecords') is invalid: stream weights exceed DENOM at epoch 7308162: 1010930890506143929 |
| T13 | `validate` without its limit on rho | the gate reverts with panic 0x11 at rho = 5.79e+58, slope of w1 = 0 |
| T13 | `top` without the ceiling | a record with cap 0.9 over a ceiling of 0 |
| T14 | `>` for `>=` when the start is already at the top | slope is 18 in one and 0 in the other |
| T14 | slope rounded up | slope is 1 in one and 0 in the other |
| T15 | grants limited by the average of volume and collateral | 576 FIL granted on collateral that covers 18 |
| T15 | exit allowed while an escrow is waiting | 1,000 FIL of collateral leaves while 90 FIL of payouts can still be slashed |
| T16 | each stream may use the whole cap | three streams hold 15 points together under a ceiling of 5 |

## Findings

| State | Finding | On the code as it stands |
|---|---|---|
| closed | F1. The gate lands before the w1 ramp begins | the theorem now holds without the extra hypothesis |
| closed | F2. A second install in the same quarter refills the ceiling | the first 3,600 FIL grant pays once and the duplicate proposal is refused |
| closed | F3. In the model, a veto on a FIP's weight write drops a live promoted stream | the theorem now holds without the extra hypothesis |
| closed | F4. `validate` accepts a slope of w1 that makes every gate revert | the theorem now holds without the extra hypothesis |

## Worked out along the way

| | | |
|---|---|---|
| T8 | 10% a year, fees lost | 12.6876% |
| T8 | 5.5% a year, fees recovered | 13.8099% |
| T8 | free capital, fees recovered | 15.0000% |
| T12 | the contract, with weight writes by governance | 14 states, 131 actions, every later gate passes |
| T12 | the model, without weight writes by governance | 16 states, 157 actions, every later gate passes |

## Checks next to the proofs

| Check | Result |
|---|---|
| Random histories of gates | 3 invariants over 16,384 random calls, and the broken copy fails |
| The engine says no when it has to | 11 unsound requests refused, 300 integer solutions kept by the relaxation |
| The interpreter and the EVM agree | 3,160 calls agree, 262 of them reverts and 134 panics |
| The symbolic runner and Python agree | 160 random inputs to `envelope`, `fake_profit` and `grants` |

## The files these results are about

| File | SHA-256, first 16 digits |
|---|---|
| `backedstreams/f02.py` | `79a09cb77a13dbc7` |
| `backedstreams/swa.py` | `a34e84c9beb4bba7` |
| `backedstreams/registry.py` | `6b3f9ccd9d3d93f0` |
| `backedstreams/schedule.py` | `b9a1f4f57a8c4ca4` |
| `backedstreams/theory.py` | `4226ce90a56a7b50` |
| `backedstreams/rules.py` | `8baed3ac80d204e7` |
| `solidity/OpenStreams.sol` | `034de764cbf3c036` |
