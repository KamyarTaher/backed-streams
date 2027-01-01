# Backed Streams (Filecoin R&D RFP 5)

Automatic `f02` reward-stream registration from settled Filecoin Pay activity.

**Can a service qualify while there is still something to earn?** A hosted service shares stream 100. Only promotion opens its own stream. In the fixed-reward simulation, a start just after the Q5 check gives two different answers.

| Gate path | Funded periods before exhaustion | Pool left after four quarters and the promotion hold | 10% position before its own limits |
|---|---:|---:|---:|
| All pass | 4 | 0 FIL | 0 FIL |
| Only Q6 misses | 5 | 118,467.34 FIL | 11,846.73 FIL |

[Inspect the two rows](sim/results/funded_lifetime.csv) for launch check 5, scenarios `all_pass` and `q6_miss`. The 20 rows combine five launch dates with four gate paths. Each row compares two qualification periods, giving [40 cases in the explorer](https://kamyartaher.github.io/backed-streams/#lifetime). These are model capacities. Mainnet payments would depend on future activity and approvals.

## Follow one vault from settlement to closure

Run from the repository root with Git, Python 3.11+ and Foundry 1.11.0. The [runner](sim/solidity/integration/run.sh) fetches pinned Solstice sources and uses Solc 0.8.36. For offline use, install the compiler first and set `SOLSTICE_SOURCE` to an initialized [Solstice checkout](https://github.com/filecoin-project/solstice/tree/7fb7b4eda6d0718dcad70f0603af5484d144a966).

```sh
bash sim/solidity/integration/run.sh
```

The [input script](sim/solidity/integration/activity.py) checks the 514 transaction/log pairs in the [partial Q1 Filecoin Pay projection](sim/calibration/q1_counted.csv). It distributes payer group 2's 15 positive axlUSDC amounts at par across four **synthetic** quarters, using each once. Only the amounts come from Q1. Attribution to this vault, the reporting calendar, price, pool estimates, service gate inputs and block awards are simulated.

The [Foundry test](sim/solidity/integration/Settlement.t.sol) runs the hosted Solidity registry and patched Solstice proxy against one mock f02 ledger. It checks the installed grants against Python. The eligibility mock uses host 100's installed shares. Each must reach 10% of the whole pool for four consecutive quarters. Here Q2 misses and Q3–Q10 pass. Changing only the pool estimate gives two outcomes.

| Mock quarterly pool | Smallest approved share | Decision |
|---|---:|---|
| 88,039 FIL | 9.7259% | Q8 breaks the four-quarter streak. No registration. |
| 80,000 FIL | 10.7032% | ID 101 opens after the 20,160-epoch hold. |

In the second case, a test keeper removes the vault from host 100 when ID 101 activates. At 50% consensus and 50% service, another hold retires ID 101. Host 100 remains at zero weight with its full share assigned to burn. The registry collects the final ID 101 award through the same vault and charges both awards to one grant. It vests escrow and returns 60,000 FIL of mock principal to the backer, ending with zero liabilities.

## What happens to the other vaults?

The same command runs a [four-vault replay](sim/solidity/integration/Routing.t.sol). A uses the amounts above in a separate run. B, C and D have synthetic volumes. The last award before D joins goes only to A, B and C. At the Q9 hold expiry the registry installs four grants against an 80,000 FIL pool.

A and B qualify for IDs 101 and 102. Each later requests exit. C and D keep their approved fractions of the whole pool. Their fractions **within host 100** change as each dedicated weight takes effect or returns. The test keeper divides each approved whole-pool share by the remaining host fraction and rounds down again. Unassigned shares go to f099.

| After the hold | C on host 100 (10¹⁸ units) | D on host 100 (10¹⁸ units) |
|---|---:|---:|
| D joins | 68,862,968,727,679,634 | 19,459,461,921,881,270 |
| A moves to 101 | 77,116,982,716,896,435 | 21,791,900,878,456,178 |
| B moves to 102 | 87,127,942,821,774,598 | 24,620,821,858,217,041 |
| 101 closes, 102 stays | 76,736,225,520,595,348 | 21,684,305,601,926,587 |
| 102 closes | 68,862,968,727,679,634 | 19,459,461,921,881,270 |

An [independent Python calculation](sim/solidity/integration/routing.py) uses exact fractions to predict the grants, weights, shares, burns and claims. The replay awards blocks one epoch before and at each slot change. The keeper updates the map and collects old balances before the activation block's award. The test checks all four withdrawals and the return of 240,000 mock FIL with zero liabilities. A separate oversized award puts A one attoFIL above its combined grant and checks the excess burns.

Nine deliberately broken keepers must fail at the expected share or claim. They switch early or late, leave two routes, skip scaling, round up, combine two floors, swap recipients, restore the full budget while 102 is live or skip the last 101 claim.

## Rehearse the proxy upgrades separately

```sh
bash sim/solidity/integration/run.sh --fork
```

This runs Solstice's [Rehearse.s.sol](https://github.com/filecoin-project/solstice/blob/7fb7b4eda6d0718dcad70f0603af5484d144a966/script/Rehearse.s.sol) with the patch on a local fork of Filecoin mainnet. It reads public GLIF state at block `6679455`, checks the block hash and broadcasts nothing. On 31 December 2026 both proxies enforced the hold and changed implementation locally. The Service Rewards Actor (SRA) activation epoch stayed at 6,470,280 and its orchestrator and admitted counts stayed at one. If the endpoint prunes that state, `--fork <block-number>` selects a different height and prints its hash. That is a separate observation.

**Evidence still needed.** Both lifecycles use mock f02 and SRA actors and a test-only writer and keeper. The fork checks the proxy upgrades only. Reconciled receipts, enforced handoff ordering across real actor calls, full wire and fork comparisons, the pinned actor bundle, Lotus devnet receipts and the blind pilot remain open. [Milestone 2 criteria](sim/SPEC.md#evidence-still-required-in-milestone-2) · [Generated results](sim/results/RESULTS.md) · [CI runs](https://github.com/KamyarTaher/backed-streams/actions/workflows/ci.yml)

## Explore the design

- **Interactive Explorer (GitHub Pages):** https://kamyartaher.github.io/backed-streams/
- **Technical Specification:** [sim/SPEC.md](sim/SPEC.md)
- **Simulation, Solstice Patch, Registry & Proofs Guide:** [sim/README.md](sim/README.md)
- **Hosted Registry Reference Contracts:** [sim/solidity/registry/README.md](sim/solidity/registry/README.md)
- **Explorer Build & Verification Guide:** [explorer/README.md](explorer/README.md)
- **Licenses:** Dual-licensed under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) at your option.
