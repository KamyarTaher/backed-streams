# Backed Streams (Filecoin R&D RFP 5)

Automatic `f02` reward-stream registration from settled Filecoin Pay activity.

**Can a service qualify while there is still something to earn?** A hosted service shares stream 100. Only promotion opens its own stream. In the fixed-reward simulation, a start just after the Q5 check gives two different answers.

| Gate path | Funded periods before exhaustion | Pool left after four quarters and the promotion hold | 10% position before its own limits |
|---|---:|---:|---:|
| All pass | 4 | 0 FIL | 0 FIL |
| Only Q6 misses | 5 | 118,467.34 FIL | 11,846.73 FIL |

[Inspect the two rows](sim/results/funded_lifetime.csv) for launch check 5, scenarios `all_pass` and `q6_miss`. The 20 rows combine five launch dates with four gate paths. Each row compares two qualification periods, giving [40 cases in the explorer](https://kamyartaher.github.io/backed-streams/#lifetime). These are model capacities. Mainnet payments would depend on future activity and approvals.

**What runs today.** The proxy exercise uses mock actor inputs. The hosted registry has separate tests. The integrated path, fork rehearsal, Lotus devnet receipts and blind pilot remain open. [Generated results](sim/results/RESULTS.md) · [CI runs](https://github.com/KamyarTaher/backed-streams/actions/workflows/ci.yml)

## Explore the design

- **Interactive Explorer (GitHub Pages):** https://kamyartaher.github.io/backed-streams/
- **Technical Specification:** [sim/SPEC.md](sim/SPEC.md)
- **Simulation, Solstice Patch, Registry & Proofs Guide:** [sim/README.md](sim/README.md)
- **Hosted Registry Reference Contracts:** [sim/solidity/registry/README.md](sim/solidity/registry/README.md)
- **Explorer Build & Verification Guide:** [explorer/README.md](explorer/README.md)
- **Licenses:** Dual-licensed under [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE) at your option.
