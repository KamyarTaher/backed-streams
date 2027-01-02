# Backed Streams since 28 December 2026

**Evidence as of 2 January 2027.** The [filed revision](https://github.com/KamyarTaher/backed-streams/tree/4375de8d5aea09a6eabea7b458f07d22307a8c0e) is tagged `filed-2026-12-28`. That revision had the funding table, the simulation, the registry tests and the patched Solstice tests. It tested the registry and proxy separately. Its [five CI jobs](https://github.com/KamyarTaher/backed-streams/actions/runs/52281590777) describe that revision.

| Date | Added after filing | What the check establishes |
|---|---|---|
| 31 December | [One-vault integration](https://github.com/KamyarTaher/backed-streams/commit/38005c0ecca455d2fef41c58631ef84f9ad4f021) and [fork rehearsal notes](https://github.com/KamyarTaher/backed-streams/commit/350af3e200af09beec12fbf3159b4dc7957ae0cd) | The registry and patched proxy can run together against mock actors. The separate local mainnet fork at block 6,679,455 checked the proxy upgrades. |
| 1 January | [Four-vault integration](https://github.com/KamyarTaher/backed-streams/commit/2075903c55e532b6aeab217819088a07f3b6ecde) | Two vaults move to separate IDs and later exit. Two retain their pool shares. Nine deliberately incorrect handoffs fail the checks. A test keeper orders the calls. |
| 2 January | [One-day reconciliation](reconciliation/README.md) | Filecoin Pay logs, Warm Storage dataset IDs, SRA declarations and the indexer's records can be checked together. Every positive Warm Storage event stays on hold. |
| 2 January | [Explorer](explorer/index.html) and [integration launcher](sim/solidity/integration/run.sh) | The opening compares two quarters with the four-quarter proposal on the existing Q5 simulation. The launcher finds a compatible installed Python when the first interpreter is too old. |

## What a reviewer can decide

**Time to earn.** Under the fixed reward and all successful gates, the Q5 launch leaves 171,646.05 FIL of whole-pool capacity after two qualifying quarters and the hold. Four quarters leave zero. Shortening the trial also reduces the history available to judge a service. The [table](sim/results/funded_lifetime.csv) is unchanged. Two quarters remain an alternative to test.

**Which activity to accept.** The integrated mock redistributes 15 historical amounts over synthetic quarters. The original 514 counted events were already attributed. The new one-day check starts independently from unfiltered contract logs and supplies no volume to that mock. The 329 positive Warm Storage events cannot establish a new stream's eligibility. A closed-quarter check and evidence against circular funding are still needed.

**What the assumed 15% means.** This is a conditional quarterly probability of an upheld loss before release. The [fixed-cost model](sim/SPEC.md#domain-and-proof) breaks even at 12.6876% with a 10% annual capital cost and the full nominal fee lost. The threshold reaches 15% when capital is free and fees are recovered. These are modeled assumptions. No pilot has measured them.

**What a pilot can conclude.** The [proposed protocol](sim/SPEC.md#blind-calibration-pilot-to-preregister) separates positive cases from honest controls. With zero wrongful rulings among 60 independent honest controls, the two-sided 95% upper limit is still 5.96%. Even 120 clean controls would leave 3.03%. A 1% upper limit would need at least 368 clean independent controls, beyond the proposed pilot. For zero observed errors, the upper limit is `1 − 0.025^(1/n)`. The 1% figure is illustrative. No independent operator or adjudicator is confirmed. A public replay after the labels are revealed cannot itself prove that initial judgments were blind.

## Evidence still due

- **Milestone 1.** Reconcile the closed first quarter and compare the qualification choices, costs, attacks and Bittensor evidence. A day inside an open quarter cannot substitute for this.
- **Milestone 2.** Match the wire records byte by byte, compare pinned fork state, enforce the handoff and supply actual Lotus devnet receipts through claim and slot reuse. The scripted exits do not test every demotion path. Neither mock rewards nor a fork rehearsal establish live eligibility.
- **Milestone 3.** Preregister and perform the blind pilot, publish the reveal and replication material, write the draft FIP and record the decision. Inconclusive evidence still calls for 0% live allocation. No deployment or FIP passage is assumed.
