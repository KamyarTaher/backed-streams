# Backed Streams | Automatic f02 reward-stream registration

A research prototype for [Filecoin R&D Request 5](https://www.filpgf.io/rnd/#rfp-5). One enabling FIP would let the Stream Weights Actor (SWA) register qualified services and set their weights from reconciled Filecoin Pay activity. A hosted service is a share of ID 100. Only promotion creates a new f02 ID.

**A launch after the Q5 check can run out of rewards before promotion.** With every gate passing, four funded periods total 349,932.35 FIL and leave **0 funded periods** after four-quarter qualification. If only Q6 misses, 128,303.31 FIL remains at qualification and **118,467.34 FIL** after the promotion hold. A 10% position could then accrue 11,846.73 FIL before its own limits. These are model capacities at the frozen reward. Staged migration and the first volume window can reduce them.

[Specification](SPEC.md) · [Generated results and charts](results/RESULTS.md) · [Proof scope](proofs/README.md) · [Proof results](proofs/RESULTS.md) · [Hosted registry](solidity/registry/README.md) · [Offline explorer](../explorer/index.html)

![Residual issuance, service gates and the open pool](results/1_gap.png)

## What to check first

- [Funding window](results/funded_lifetime.csv) covers Q2–Q6, four gate paths and two qualification periods. [Synthetic settlements](results/promotion_trace.json) show a Q2 launch, four candidates, the ranking tie-break, ID 101 and positive accrual. The [proxy test](solidity/OpenStreamGate.t.sol) uses separate certified inputs, a held activation, payment, closure, reuse under ID 102 and the old ID's final claim.
- [Wind-down](results/wind_down.csv) follows a pre-existing dedicated slot and a 60,000 FIL hosted principal through exhaustion and exit. The [two-vault Solidity test](solidity/registry/test/BackedStreamsRegistry.t.sol) returns **30,000 FIL** (20,000 + 10,000) after vesting 1,440 FIL and ends with zero liabilities. Zero starting weight queues no new slot.
- [Issuance](results/room.csv) averages 3.44944% gross residual with all gates passing over Q4–Q9 on 366 samples per quarter. Reserving five points leaves 0.09014%. Offering half the residual gives 1.72472% of issuance before take-up. The service step and open reduction share a batch.
- [Partial Q1](calibration/q1_counted.csv) on 27 December 2026 contains 514 distinct transaction/log pairs and two payers. One supplied **99.655%**. The indexer reports $103,341.78. An illustrative 85% of nominal fees would pay $439.20. Concentrated receipts alone cannot establish independent demand.
- [Operator cash flows](results/operator_economics.csv) at 10% APR leave **82.1%** under the steady approximation, **54.1%** in one-grant NPV and **41.6%** when principal returns one quarter later. After a 50% FIL drop following the initial 20% conversion, a $4,000 grant realizes $2,400. A decline before grant setting to $0.220510/FIL gives $2,381.51 at the collateral limit.
- [Pilot decision](results/blind_test.csv) uses illustrative two-sided 95% Clopper-Pearson intervals. The lower bound rises from 14.72% at 15/60 to 16.07% at 16/60. The latter clears one 15% screen. A cryptographic hash commitment seals the blind allocation for two reset cohorts of 60, published with a complete replication kit for independent verification. Calibration uses a 2,880-epoch day per quarter. The endpoint requires an upheld decision within 30 simulated mainnet days and before release. Recommend **0% live allocation** pending adequate active and post-exit evidence, cost and harm checks. Exclude outside backers until their economics are supported.

## Verification on 28 December 2026

| Suite | Result | Scope |
|---|---|---|
| Python | 124/124 tests | Selected Rust actor cases, property checks, per-epoch accounting and frozen-input reconciliation |
| Deterministic regeneration | 16/21 cross-platform data/report files plus 64 Solidity vectors | All 15 CSV/JSON tables, `RESULTS.md` and `EnvelopeVectors.sol` match byte for byte across macOS arm64 and Linux x86-64; the five PNG charts are verified for format and dimensions (and match byte for byte on the same host) |
| Solstice Foundry | 467/467 tests across 29 suites | 446 upstream and 21 added. The upstream SRA campaign ran 128,000 calls (256 × 500). |
| Layout and size | 2/2 checks, 0 Solc warnings | `StreamWeightActor` runtime 22,695 B, leaving 1,881 B under EIP-170. Forge lint reports separate warnings. |
| [Halmos](solidity/OpenStreamHalmos.t.sol) | 10/10 checks | Compiled [`OpenStreams.sol`](solidity/OpenStreams.sol) in the stated domains |
| Registry Foundry | 37/37 targets | 34 deterministic (including early-collection escrow-alignment regression) and two fuzz tests plus 10/10 invariants checked together over 32,768 calls, 0 handler reverts. `BackedStreamsRegistry` runtime 20,617 B. |
| [Z3](proofs/RESULTS.md) | 16/16 theorems | 14,446 unsatisfiable obligations on 4,025 paths, 34/34 broken versions caught, 4/4 supporting checks. F1–F4 closed, 0 open findings in that set. |
| [Explorer checks](../explorer/README.md) | 8/8 checks | Five panels, 40 funding paths, seven widths, light and dark themes, local downloads and zero external requests in headless Chromium |

The upstream Solstice invariant is a Service Rewards Actor (SRA) campaign. The registry's zero handler reverts apply to its separate grouped campaign. The [local excerpts](../explorer/local-verification.txt) and [registry output](../explorer/registry-foundry.txt) record them separately.

## Reproduce locally

Run from this directory. Python 3.11+ is required. Use Python 3.12 and the [CI pins](../.github/workflows/ci.yml) to match CI. When `sim/` and `explorer/` are published side by side in one repository, GitHub Actions runs the root `.github/workflows/ci.yml` across Python, Solstice, Registry, Proofs and Explorer, and every `../explorer` link resolves directly. Charts use Matplotlib's bundled DejaVu Sans. Reproduction reads the frozen inputs and leaves the live indexer alone.

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[test]" numpy==2.5.5 matplotlib==3.11.2 pillow==13.0.0
python -m pytest -q tests/
python -m backedstreams.run
python -m backedstreams.vectors
```

In a Git checkout, compare the 16 cross-platform byte-exact data/report files and 64 wire vectors with `git diff --exit-code -- 'results/*.csv' 'results/*.json' 'results/*.md' solidity/EnvelopeVectors.sol` and check for untracked results (matplotlib PNG rasterization can differ by 1–2 pixel levels across macOS arm64 and Linux x86-64, so CI validates the five PNGs for format and exact dimensions instead of byte equality). In the complete package `python3 -B ../explorer/build_data.py --check` verifies the checked source and cross-platform data/report digests.

Use Foundry 1.11.0 and Solc 0.8.36. Install the proof dependencies in the active Python environment. The ordinary proof command leaves the dated report unchanged. Add `--write` only to replace it, then rebuild the explorer's source hashes. Check all four finding rows as well as the process exit status.

```bash
python -m pip install -r proofs/requirements.txt
bash proofs/run_proofs.sh
(cd solidity/registry && forge fmt --check && forge build --sizes && forge test -vv)
```

Install Halmos separately to keep the solver dependencies independent. The checked run used Halmos 0.3.3 and Yices 2.6.4. Ensure `yices-smt2` is on the same PATH.

```bash
python3.12 -m venv .venv/halmos
.venv/halmos/bin/python -m pip install halmos==0.3.3
PATH="$PWD/.venv/halmos/bin:$PATH" REQUIRE_HALMOS=1 bash solidity/run.sh
```

The [runner](solidity/run.sh) checks out [Solstice `7fb7b4e`](https://github.com/filecoin-project/solstice/tree/7fb7b4eda6d0718dcad70f0603af5484d144a966), tests the baseline gate, applies the [patch](solidity/StreamWeightActor.patch), runs the full suite at the CI profile, checks the layout snapshot and compatibility, sizes deployable sources in a fresh build and runs Halmos. It uses 256 fuzz runs and 256 invariant runs at depth 500. The separate baseline gate check is also included in the patched suite. Count it once. Sizing the entire test cache includes oversized upstream test contracts.

For offline Solstice replay set `SOLSTICE_SOURCE` to a local initialized clone with the pinned commit and submodule objects. Otherwise the runner clones upstream into a temporary directory. Provision the compiler and tools first. Without `REQUIRE_HALMOS=1` a missing Halmos installation can cause a reported skip. A skipped run does not reproduce the verification table.

In the complete package open `../explorer/index.html` directly or run the following with Node.js, Playwright and its bundled Chromium installed.

```bash
(cd ../explorer && python3 -B build_data.py --check && REQUIRE_BROWSER=1 python3 -B test_explorer.py)
```

## How to read the evidence

**Weights and clocks.** [Schedule](backedstreams/schedule.py) separates Q2 measurement at 6,733,254 from Solstice `quarterStart(q)` metadata at 6,996,228. The earliest check is 7,025,028 and the earliest effective step is 7,045,188. The flat service record pays the same under either anchor. The [wire fixture](results/wire_conformance.json) records five fields, exact integer units, DAG-CBOR bytes and three Rust blob IDs. The parent Rust commit and network bundle remain unconfirmed. Only the two existing actor records have observed values. [Calibration tests](tests/test_calibration.py) show +0.08421% service accrual drift at the frozen reward and matching service weight to four decimals over 2,400 epochs.

**Mechanism and custody.** [`f02.py`](backedstreams/f02.py) models weights, pending writes, awards, shares and final claims. [`swa.py`](backedstreams/swa.py) implements the service batch and slot transitions. [`registry.py`](backedstreams/registry.py) and [`BackedStreamsRegistry.sol`](solidity/registry/src/BackedStreamsRegistry.sol) consume one proposal per bound quarter. Pause and installation cannot replenish it. Old ceilings remain through the next hold. Authorized callers supply the Solidity calendar. Each [`StreamVault`](solidity/registry/src/StreamVault.sol) isolates incoming rewards. Only the registry sweeps them. The registry pools FIL with separate collateral, escrow, bond and withdrawal accounting. The SWA and SRA hold no FIL.

**Economics.** [Parameters](results/parameters.json) distinguish the full coefficient 0.181460759 (5.5108 FIL locked per grant FIL) from the conservative registry setting of 1,800 bps (5.5556 FIL), with `BackedStreamsRegistry.sol` anchoring deferred 80% escrow at `max(currentQuarter + 2, installedQuarter + 3)` so early collection never shortens the two-quarter hold. Under [T6](proofs/README.md), splitting a linear payoff cannot help at fixed aggregate volume and principal, price, pool and common exposure and costs when the individual ceiling is slack. Splitting can bypass a binding 25% ceiling. Aggregate match and collateral bounds remain. Under T7 at launch assumptions (15% exposure, 10% APR, 20% upfront, 20% watcher bounty and two quarters of escrow), an honest operator receiving equal grants for one year keeps at least **75%** if it requests exit before the last grant ends, and about **72%** one quarter later. The stricter rule leaves **69%** and **65%**. These are separate from discounted one-grant NPV.

**Proof scope.** T1–T3 and T16 cover weights, T4–T8 cover [conditional economics](backedstreams/theory.py), T9–T11 and T15 cover the Python registry, T12 covers paired vetoes, and T13–T14 cover arithmetic and specified model equivalence in the Solidity library. The four repairs cover future ramp timing, quarterly grant reuse, stale pairing after an unrelated write and slope validation. Halmos covers service metadata, the consensus floor, default and full lending with a promotion, zero capacity, zero-capacity registration, promotion bounds, endpoint ordering, the pre-ramp case and slope rejection. A broader symbolic record-pair run timed out. Foundry fuzzing samples intermediate shares.

**Limits.** The [rule comparison](backedstreams/rules.py), [economic scenarios](backedstreams/attack.py) and [market simulation](backedstreams/economy.py) assume a behavioral response. The 17.7% median gross honest share and zero modeled leakage under the candidate hazard cannot establish real adjudication performance. See [the specification](SPEC.md) for the five rules, Bittensor sources and pilot design. The [one-vault replay](../README.md#follow-one-vault-from-settlement-to-closure) connects the Solidity registry and proxy through mock f02, SRA and eligibility inputs. The [four-vault replay](../README.md#what-happens-to-the-other-vaults) checks exact payouts under a test keeper as dedicated IDs open and close. The [separate fork rehearsal](../README.md#rehearse-the-proxy-upgrades-separately) exercises the proxy upgrades. Enforced handoff ordering across actor calls, full conformance and fork comparisons, Lotus devnet receipts and the blind pilot remain open.

## Licence

Original code is available under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) at your choice. Retain upstream notices.
