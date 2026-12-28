# Backed Streams Registry

This offline Foundry reference implements hosted streams for Filecoin R&D RFP 5. It has no external Solidity dependencies. Local tests use a mock Reward Actor. They do not establish compatibility with a deployed FEVM actor bundle.

The architecture divides responsibility between two contracts.

1. The **Stream Weights Actor** (`../OpenStreams.sol`) adjusts stream 100's weight inside `quarterlyGateCheck` and holds no funds. The sibling Solstice patch and runner live in `../StreamWeightActor.patch` and `../run.sh`.
2. The **Backed Streams Registry** (`src/BackedStreamsRegistry.sol`) manages vaults, collateral, grants, escrow, challenges, freezes, slashing and f02 payable rows.

## Quarterly grants and zero capacity

The shared [launch parameters](test/utils/FoundryTest.sol) use **1,800 bps** for `payoutPerCollateralBps`. At 15% assumed quarterly exposure, the simulation coefficient is `0.181460759…` (5.5108 FIL locked per FIL of quarterly grant). The reference conservatively rounds down to `0.18` (5.5556 FIL locked). The constructor accepts explicit parameters. These figures describe the test configuration. The opening burn starts at 100 FIL, rises 25% per opening and halves every 30 days down to the floor. Collateral is separate. Check `currentOpeningPrice()` and supply a maximum price to `open`.

In this reference the keeper or either multisig binds a strictly later quarter and proposes grants. Anyone can install after 20,160 epochs. The calendar and the feed inputs depend on the authorized callers. The contract does not derive the quarter from block height.

- **F2.** One successful proposal consumes the bound quarter, including quarter zero. A second proposal fails with `ProposalActive` during the hold or `QuarterAlreadyProposed` after installation or cancellation by pause. A new bind expires any uninstalled proposal. Each installation consumes its proposal before calling f02.
- **Settlement.** Until installation, collections still draw down the previous installed grant. Collect outstanding rewards before replacing the map if they should count against that grant. Installation records `installedQuarter` and resets the grant counters. Repeated collections never replenish the installed ceiling. Deferred escrow unlocks at `max(currentQuarter + delayQuarters, installedQuarter + delayQuarters + 1)` (`installedQuarter + 3` at `D = 2`), so collecting before the grant quarter closes still holds escrow for two full bound quarters after that quarter ends.
- **Zero pool.** With `envelopeFil == 0`, even a missing price yields an empty proposal. Installation clears grant ceilings and routes all new rewards to f099. A subsequent `collect` burns any folded surplus and still vests due escrow on unfrozen streams. Keep binding quarters and calling `collect` through the last release (`installedQuarter + 3` for `D = 2`). After two idle quarters a stream can close once escrow is zero. A requested exit also waits through its deadline (`requestQuarter + delayQuarters + 1`), including on the idle path.

## Custody and withdrawal rights

This reference uses **separate per-stream accounting and a documented custody model**. The registry holds one pooled FIL balance. The per-stream ledgers do not establish legal or financial isolation. A qualified legal review is needed before deployment.

| Balance | Holder and movement |
|---|---|
| Block rewards | f02 accrues rewards and pays each stream's vault on a permissionless claim. Only the registry can sweep the vault to itself or f099. The mock retains rounding dust at f02. |
| Collateral | The registry records each deposit in `backerCollateral[vault][backer]`. After unslashed closure each backer pulls their own principal via `claimCollateral`. Both multisigs can slash collateral while live. |
| Escrow and vested payouts | The registry stamps deferred escrow to unlock at `max(currentQuarter + delayQuarters, installedQuarter + delayQuarters + 1)` (`installedQuarter + 3` at `D = 2`), holding the 80% share for two full bound quarters after the grant quarter closes even if `collect` runs early. Anyone may call `collect`. A freeze stops vesting. The operator pulls credits via `withdraw`. A slash burns unvested escrow. |
| Challenger bonds and bounties | The registry holds bonds. Both multisigs can slash, crediting the challenger with the bond and bounty. Acquittal credits the operator with the bond. Each beneficiary withdraws their own credit. |
| SWA and SRA | Neither holds FIL in this flow. The local tests check balances on mocks. |

## Architecture Diff vs Stream Weights Actor (SWA)

| Dimension | Patched SWA (`../OpenStreams.sol` + Solstice) | Backed Streams Registry (`src/BackedStreamsRegistry.sol`) |
|---|---|---|
| Native FIL custody | SWA and SRA hold 0 FIL in this design (FIP-0118 section 3) | Holds per-stream collateral, unvested escrow, pull withdrawals, and challenger bonds |
| f02 surface | `StepWeightRecords`, `SetWeightRecords`, `RegisterStream`, `RemoveStream` | `SetShares`, `ReplaceAddress`, `Claim` on open stream ID `100` |
| Latency of weight / share reduction | 20,160-epoch (7-day) timelock in f02 | Same-message instant burn via `freeze` (`replaceAddress -> f099`) or `pause` (`setShares -> 100% f099`) |
| Latency of grant / weight increase | 20,160-epoch (7-day) timelock in f02 | 20,160-epoch (7-day) hold enforced in Registry between `propose` and `install` |
| Hosted stream capacity | 1 f02 explicit slot (`id = 100`) | Up to 63 hosted streams (`StreamVault` recipients) + 1 `f099` burn row (`MAX_RECIPIENTS = 64`) |
| Payout recipients | Service Rewards Actor / Orchestrators | One minimal, non-reverting `StreamVault` (`470 B`) per hosted stream |
| Economic safety rail | The SWA computes the residual fraction. f02 enforces record validity and the aggregate weight limit. | `grant <= min(match * V / P, lam * K, c * E)`, `D = 2` quarter escrow, cumulative quarterly `collect` cap, bonded challenges |
| Emergency governance | One veto, two approvals for writes | Either multisig can `freeze` or `pause` immediately. Both must approve `slash`, `unpause`, `resolveDispute` or `setGovernancePrice`. Anyone can `acquit` an expired challenge after 30 days. |

## Contract Layout & Real `f02` Mapping

| File | Role | Runtime Size | EIP-170 Margin |
|---|---|---|---|
| `src/BackedStreamsRegistry.sol` | Hosted-stream registry state machine (`pragma solidity ^0.8.36`, `via_ir = true`, `optimizer_runs = 200`) | 20,617 B | +3,959 B |
| `src/StreamVault.sol` | Minimal non-reverting f02 recipient (`receive() external payable {}` + registry-only `sweep`) | 470 B | +24,106 B |
| `src/interfaces/IF02OpenStream.sol` | Proposed adapter surface for `builtin-actors/actors/reward` (`SetShares`, `ReplaceAddress`, `Claim`) plus optional read-only `ISraPairRegistry` | Interface | N/A |
| `test/mocks/MockF02OpenStream.sol` | Local Solidity model based on `sim/backedstreams/f02.py` enforcing `MAX_RECIPIENTS = 64`, `MAX_PAYABLE_ROWS_PER_STREAM = 128`, share folding, and exact dust conservation | 4,789 B | Test mock |
| `test/BackedStreamsRegistry.t.sol` | 34 deterministic tests and 2 stateless fuzz tests | Test suite | N/A |
| `test/BackedStreamsRegistryInvariant.t.sol` | Multi-actor `RegistryHandler` and 10 stateful protocol invariants | Test suite | N/A |

### Milestone 2 Devnet Replacement (`IF02OpenStream` -> `f02`)

A devnet adapter must translate these Solidity methods to `FVMRewards` actor calls to the Filecoin Reward Actor (ID `2`).

- `IF02OpenStream.setShares(100, shares)` -> `builtin-actors/actors/reward::Method::SetShares` (`SetSharesParams { stream_id, shares }`)
- `IF02OpenStream.replaceAddress(100, old, new)` -> `builtin-actors/actors/reward::Method::ReplaceAddress` (`ReplaceAddressParams { stream_id, old, new }`)
- `IF02OpenStream.claim(100, wallets)` -> `builtin-actors/actors/reward::Method::Claim` (`ClaimParams { stream_id, wallets }`)

## Local regression coverage

The [proof suite](../../proofs/README.md) covers the Python registry model. The Solidity registry has its own regression tests and sampled invariants. See the [F2 regression](test/BackedStreamsRegistry.t.sol#L494) and [quarterly proposal invariant](test/BackedStreamsRegistryInvariant.t.sol#L589).

1. **Closure.** Both `closeIdle` and `finishExit` reject frozen streams, active challenges and unvested escrow. Both respect the exit deadline when an operator has requested exit.
2. **Payable rows.** Each terminal path calls `f02.claim(openStreamId, [vault])`. Closures sweep directly to f099 (`0xff...0063`). A slash sweeps to the registry and includes the proceeds in its burn. After 70 consecutive slashes, `activePayableRowCount` is zero. As a control, `test_MockF02RevertsWhenPayableRowsExceed128WithoutDrain` checks for `PayableRowsExceeded(129)` when rows accumulate.
3. **Collection.** Each collection reduces `remainingGrant` by the amount kept and sends surplus to f099. Deferred escrow is anchored at `max(currentQuarter + delayQuarters, installedQuarter + delayQuarters + 1)`, tested directly by `test_EarlyCollectBeforeNextQuarterBindStillHoldsEscrowTwoFullQuarters`. Escrow entries sharing a release quarter coalesce, keeping the number of buckets bounded by `delayQuarters + 1`.
4. **Challenges.** Challengers post at least `max(500 FIL, 5% * K)`. Either multisig can freeze a stream. Together they can slash and credit the challenger with `20% * K + bond` regardless of fallback beneficiary. Both multisigs can acquit early. Anyone can acquit an outstanding challenge after 30 days (86,400 epochs). Acquittal unfreezes the stream, credits the operator with the bond and increments `challengeNonce` to invalidate stale approvals.
5. **Pull payments.** Operators, challengers and backers use O(1) claims via `withdraw` and `claimCollateral`. A storage lock guards value transfers without EIP-1153. A reverting challenger cannot block `slash` in the test. The callback tests check for `Reentrancy()` on withdrawals, collateral claims and opening refunds.
6. **Volume and price bounds.** `previewGrants` computes the match with a 512-bit product and caps it at the lower of the collateral and stream limits. Scaling the match by `FIL / BPS` is exact and keeps the price denominator in range. A positive pool needs a nonzero `max(governancePriceMicro, feedPriceMicro)`. A lower feed may increase the match up to the governance floor and grant limits.

## Verification Results

Run the checks from `sim/solidity/registry/`.

```bash
forge build --sizes && forge test -vv
forge test --gas-report
```

### Test & Fuzz Counts

| Suite | Tests | Fuzz Runs / Calls | Reverts | Status |
|---|---|---|---|---|
| `BackedStreamsRegistryTest` (deterministic) | 34 | Deterministic | 0 unexpected | PASS (34/34) |
| `BackedStreamsRegistryTest` (stateless fuzz, `testFuzz_*`) | 2 | 512 runs each (1,024 total runs) | 0 | PASS (2/2) |
| `BackedStreamsRegistryInvariantTest` (stateful invariants) | 10 invariants (1 Foundry invariant target) | 256 runs × 128 depth (**32,768 stateful calls**) | 0 handler reverts | PASS (10/10) |
| **Total** | **36 unit/fuzz + 1 grouped invariant target (37 Foundry targets)** | **1,024 stateless fuzz runs + 32,768 stateful invariant calls** | **0 unexpected** | **ALL PASS** |

### Stateful Invariants Verified (32,768 Randomized Calls)

1. `invariant_ActivePayableRowsBoundedByLiveVaults` checks `f02.activePayableRowCount() <= registry.liveVaultCount() <= 63` and verifies that each nonzero payable row belongs to a live vault.
2. `invariant_FrozenStreamNeverRefundsOperatorOrBacker` checks that no frozen stream releases escrow during collection, closes or keeps a nonzero share.
3. `invariant_ClaimedInQuarterNeverExceedsGrant` checks that claimed plus remaining equals the grant, claimed never exceeds the grant, and the grant stays within the 1,800 bps collateral limit.
4. `invariant_ContractSolvency` checks that registry funds cover locked collateral and challenger bonds, and equal `totalLiabilities()` in the modeled flows.
5. `invariant_GlobalWeiConservation` reconciles deposits and rewards against f02, registry, vault, burn and withdrawal balances down to one attoFIL. It also checks f02's balance against accrued less claimed, plus payables and dust.
6. `invariant_AccountingMirrorsMatchPerStreamState` compares locked collateral, escrow and bond totals with per-stream sums and coalesced escrow buckets.
7. `invariant_F02ShareMapIntegrity` checks that shares sum to at most 1e18, at most 63 recipients receive shares, and pausing zeroes the total. It compares both membership and recipient count with f02.
8. `invariant_ZeroCustodySwaAndSra` checks both mock actor balances for zero.
9. `invariant_LiveVaultCountBounded` checks `registry.liveVaultCount() <= 63`.
10. `invariant_AtMostOneProposalAndInstallPerQuarter` independently counts successful proposals and installs. Installed plus pending cannot exceed proposals, proposals cannot exceed one, and pending proposals must belong to the current quarter. The handler checks the specific rejection on duplicate retries. Unexpected reverts fail the campaign (`fail_on_revert = true`).

## Gas Benchmarks (`forge test --gas-report`)

The local gas report used `solc 0.8.36`, `evm_version = "shanghai"`, `optimizer = true`, `optimizer_runs = 200` and `via_ir = true`. Randomized sequences affect the measurements. The figures describe the Solidity mock environment.

- Deploying `BackedStreamsRegistry` used ~4.7M gas in the mock suite. Its runtime is 20,617 B and its initcode is 22,343 B before constructor arguments (+3,959 B EIP-170 runtime margin).
- `open` deploys a `StreamVault` with 470 B runtime and 622 B initcode before constructor arguments. The recorded `sweep` used 21,464 gas.

| Function | Min Gas | Avg Gas | Median Gas | Max Gas | Calls Measured |
|---|---:|---:|---:|---:|---:|
| `open` (deploys `StreamVault` + burns fee) | 29,888 | 326,644 | 334,794 | 435,198 | 4,290 |
| `back` | 30,376 | 64,111 | 67,240 | 101,440 | 537 |
| `registerPair` | 28,268 | 44,170 | 41,180 | 60,783 | 6 |
| `unregisterPair` | 32,224 | 32,224 | 32,224 | 32,224 | 1 |
| `postVolume` | 30,890 | 49,386 | 50,832 | 51,186 | 1,208 |
| `resolveDispute` | 40,644 | 45,694 | 45,694 | 50,744 | 2 |
| `bindQuarter` (up to 63 live streams) | 23,199 | 91,640 | 87,705 | 1,881,908 | 2,078 |
| `propose` | 24,476 | 121,361 | 114,206 | 404,736 | 1,547 |
| `install` (calls `f02.setShares`) | 28,562 | 232,000 | 238,970 | 826,259 | 697 |
| `collect` (batch `f02.claim` + sweep + escrow) | 58,400 | 102,010 | 88,849 | 750,641 | 1,449 |
| `askExit` | 38,306 | 45,878 | 38,330 | 55,430 | 625 |
| `dropExitingShare` | 34,754 | 58,656 | 58,656 | 82,558 | 2 |
| `finishExit` (drains f02 payable row) | 29,822 | 100,896 | 105,961 | 157,422 | 48 |
| `closeIdle` (drains f02 payable row) | 30,179 | 110,148 | 108,642 | 291,431 | 167 |
| `challenge` | 39,147 | 130,718 | 132,899 | 150,001 | 984 |
| `freeze` (instant `f02.replaceAddress -> f099`) | 27,736 | 49,561 | 37,051 | 395,446 | 1,045 |
| `slash` (2-of-2 + payable drain + burn) | 34,887 | 111,639 | 56,829 | 366,281 | 2,874 |
| `acquit` (2-of-2 or 30-day expiry) | 36,858 | 86,590 | 74,181 | 159,477 | 1,075 |
| `pause` (100% burn via `f02.setShares`) | 27,226 | 84,514 | 80,290 | 237,250 | 416 |
| `unpause` | 34,836 | 41,480 | 41,480 | 48,124 | 798 |
| `setGovernancePrice` | 22,795 | 35,321 | 36,067 | 47,103 | 3 |
| `cancelApproval` | 29,469 | 29,469 | 29,469 | 29,469 | 1 |
| `withdraw` | 45,277 | 45,277 | 45,277 | 45,277 | 703 |
| `claimCollateral` | 29,748 | 47,614 | 48,954 | 48,954 | 27 |
