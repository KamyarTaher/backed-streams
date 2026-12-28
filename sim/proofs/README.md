# Machine-checked proofs

Sixteen theorems about the code in this repository, where Z3 settles every checked obligation across all inputs rather than a sample; three structural bridge steps listed under [What is not proved](#what-is-not-proved) are argued in words.

```bash
bash proofs/run_proofs.sh      # needs Python 3.11+ and Foundry; about 160 s of CPU time on up to six processes
```

It exits with 0 only if every theorem is proved, every proof is shown to fail on a broken version of the code, and the
four checks described below pass. [RESULTS.md](RESULTS.md) holds the figures of the last full run and the hashes of the
files it covers.

## Four closed findings

The generated [findings table](RESULTS.md#findings) records **0 open findings** in the four tracked cases.
The runner reports the state separately from its exit status. Check both.

| Case | Condition that mattered | Current implementation and evidence |
|---|---|---|
| F1 | A write can land before a future consensus ramp starts | For a rising record the Python and Solidity envelopes now wait until the later of the effective epoch and the consensus start. T1 and T14 check the bound and agreement. |
| F2 | A second installation could refill an exhausted ceiling | The Python model and [Solidity reference](../solidity/registry/src/BackedStreamsRegistry.sol) consume each bound quarter at proposal time. T11 checks the model's proposal rule and collections. The 3,600 FIL replay requires the first grant to pay and the duplicate proposal to fail. Separate Foundry tests check Solidity, including pause, rollover and quarter zero. |
| F3 | A later governance veto could change a position whose hold had ended | A new model weight write clears the old pairing. T12 checks governance writes as part of the F3 check. |
| F4 | An unencodable falling consensus slope could enter the batch | Solidity validates a configured slope between −10¹⁸ and zero. T13 checks the arithmetic on the admitted domain. |

## The theorems

**The weights.** For any falling w1, any w2, any streams approved by FIP, any `rho` and `cap`, at every later epoch, with
every rounding of the code.

| | Theorem |
|---|---|
| T1 | `open <= max(0, 1 - w1 - w2 - F)`. Under the same eligible gate, valid base schedule and governance state the open envelope leaves the service step intact |
| T2 | `w1 + w2 + F + open <= 1` and `0 <= open <= cap`, and f02 accepts every record as well formed |
| T3 | `open <= rho * R`, where R is the weight that would burn without open streams. At least `1 - rho` of it keeps burning |
| T16 | The hosting stream and up to three promoted ones together stay under the same two limits, however the envelope is split |

**The collateral.** `h` is the chance per quarter that a fake is exposed, `c` the cost of capital, `D` the quarters a payout
waits.

| | Theorem |
|---|---|
| T4 | With `K >= A / lam(h*)`, no sequence of payouts has a positive expected profit at any exposure from `h*` up: any horizon, delay, bounty, capital cost and fee, zero included. With less collateral, the constant strategy can profit in the cost-free limit |
| T5 | With `lam_0 = (1 - b) h / (1 - h)` the same holds even if nobody watches a stream once it leaves. No looser ratio does |
| T6 | At fixed total volume and collateral, price, pool and common exposure and cost assumptions, splitting a linear payoff cannot improve it if the single-stream limit is slack. Each additional opening costs at least 100 FIL. A binding 25% ceiling can be bypassed by splitting, but the aggregate match and `lam * K` bounds remain |
| T7 | An honest stream keeps at least 82% of its support while it runs, 78% under `lam_0`, for `h >= 15%`, `c <= 10%` a year, `D <= 2`, 20% or more paid at once and a watcher bounty up to 20%. Over one year of equal grants at launch settings, exit included, it keeps at least 75% if it requests exit before the last grant ends, and about 72% one quarter later. The stricter rule leaves 69% and 65% |
| T8 | Fakes enter below one exposure and never at or above it. It solves `c = lam (release(h) - f) - (1 - b) h`. For the three cases of SPEC section 5 it is 12.69%, 13.81% and 15.00% |

**The registry.** After any number of calls to any of its public methods, in any order, with any arguments, at the
launch parameters.

| | Theorem |
|---|---|
| T9 | Every row f02 holds for the open stream belongs to a hosted vault. At most 63 of 128 rows are used, so `SetShares` can always be sent |
| T10 | A frozen stream pays its operator nothing and keeps its collateral until `acquit`. `slash` pays the prover a fifth, burns the rest, and is final |
| T11 | A proposal consumes its bound quarter. Between installs a vault keeps at most its grant across all collections. An existing ceiling stays in force until replaced. Calendar progression is an input |
| T15 | Every grant obeys the collateral rule, the match and the ceilings. What a vault may still collect stays under `lam * K`, and collateral leaves only when no payout is waiting. The economic conclusion still needs T4’s behavioral assumptions |

**The contract.** `solidity/OpenStreams.sol`, read from the compiler's syntax tree.

| | Theorem |
|---|---|
| T12 | After any sequence of promotions, demotions, gates, weight writes by governance and vetoes by one multisig alone, the contract lists exactly the promoted streams f02 holds, and every gate that is left can pass |
| T13 | For every configuration `validate` accepts, the batch of a passed gate is built without overflow, within `cap` and `1e18`, and fits f02's int64 (see F4) |
| T14 | `envelope`, `weightAt`, the promotion limits and the whole gate batch are the same function in Solidity and in Python, on every valid input. So T1, T2, T3 and T16 hold for the contract |

## How a proof works

- **It runs the real code.** `engine.py` calls the functions of `backedstreams/` with numbers the solver chooses. Whenever
  the code compares two of them, both sides are followed. For Solidity, `interpreter.py` does the same with the
  compiler's syntax tree, and every overflow check is a branch to close.
- **One question per path:** can the claim be false here? Only "unsat" counts. If the solver gives up, the theorem is not
  proved. Limits are counted in solver steps, so every machine gets the same answers.
- **No bound where none is stated.** Quarters, epochs, streams and calls are covered by induction.
- **Nothing is proved about nothing.** Every set of conditions must have a solution, and every "if" must happen somewhere.
- **Every proof must be able to fail.** One word of the code or of the claim is changed, the solver has to find an input
  that breaks it, and that input has to break the changed code when replayed on plain numbers.
- **New code is noticed.** The registry's methods are read from the class. One without a proof stops the suite.

## What this rests on

- Z3, and about 1,000 lines here that put questions to it (`engine.py`, `interpreter.py`). Four checks guard them: the
  runner against plain Python on random inputs, a list of unsound requests it must refuse, the Solidity interpreter
  against the EVM on 3,160 calls with the storage compared, and a Foundry campaign on random histories of gates that
  must fail on a slope one atto too steep. They are tests and are counted apart.
- `backedstreams/f02.py` as a model of f02. It replays the reward actor's own test cases.
- Exact numbers. The theory module computes in floats, the theorems are about the fractions they stand for.

## What is not proved

- **The value of `h`.** T4 to T8 say what follows from it. A blind pilot can estimate decisions on scripted cases. It cannot establish a conditional mainnet rate.
- **The registry contract** in `solidity/registry/`. T9, T10, T11 and T15 are about the Python reference model. The
  contract has its own tests and invariants.
- **Three steps made in words.** A strategy can react only to not having been exposed, so it is a sequence (T4). The
  formula for one quarter is shown to be the code for up to twelve quarters and delays up to four. Beyond that it is the
  same loop. The registry treats all vaults alike, so one vault with arbitrary amounts stands for the others (T9, T10,
  T11, T15).
- **Governance outside this design.** The theorems assume that the registry stays the writer of the open stream, and that
  both multisigs together do not remove it.

The Halmos checks in `solidity/OpenStreamHalmos.t.sol` run the compiled bytecode at the launch parameters. T13 and T14
cover every parameter. Halmos 0.3.3 timed out on that in our trial, on products of two 60-bit numbers divided by 1e18.

## Files

| File | What it holds |
|---|---|
| `envelope.py`, `collateral.py`, `registry.py`, `veto.py`, `solidity.py` | The theorems, in the order T1 to T3 and T16, T4 to T8, T9 to T11 and T15, T12, T13 and T14 |
| `engine.py`, `interpreter.py` | The symbolic runner for Python, and the one for the Solidity syntax tree |
| `selfcheck.py`, `evm.py`, `foundry/test/` | The four checks |
| `foundry/vendor/` | The pinned upstream files the library imports, with their hashes |
| `suite.py`, `run_proofs.sh` | Runs everything and writes RESULTS.md with `--write` |
