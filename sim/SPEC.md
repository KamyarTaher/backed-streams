# Backed Streams | Automatic f02 reward-stream registration

Draft 0.2, 28 December 2026. [Filecoin R&D Request 5](https://www.filpgf.io/rnd/#rfp-5) asks the Stream Weights Actor (SWA) to register new reward streams in f02 and set their weights from an on-chain signal. One enabling FIP would delegate that rule. A row in the host's share map has no f02 ID of its own. Promotion creates the distinct ID and weight record.

**Research question 1. Will a service qualify before funding ends?** With the earliest modeled launch after the Q5 check, all gates passing leaves four funded periods and **0 funded periods** after four-quarter qualification. A Q6 miss alone leaves **118,467.34 FIL** of pool capacity after the promotion hold. These are modeled upper bounds. The separate two-vault Solidity wind-down returns **30,000 FIL**. The one-row Python trace returns **60,000 FIL**. Neither represents a mainnet payout.

**Research question 2. Is diverting burn justified?** Settled activity can come from the seller itself. The decision depends on timely adjudication, what collateral costs honest teams and the burn forgone. The current recommendation is **0% live allocation** pending evidence. No mainnet deployment or FIP passage is proposed as a grant deliverable.

| RFP requirement | Rule and evidence |
|---|---|
| Weights, eight slots, seven-day holds | §§1–2, 6–7 and [gate tests](tests/test_gate.py) |
| Who can enter, pay, exit or lose a slot | §§3, 5–6 and [registry tests](solidity/registry/test/BackedStreamsRegistry.t.sol) |
| Weight signal, smoothing, normalization and burn | §§2–5 and [parameters](results/parameters.json) |
| Rate limits, tenure, emergency action and objections | §§6–7 |
| Migration, FIP priority, SWA and f02 changes | §§8–9 and [Solstice patch](solidity/StreamWeightActor.patch) |
| Economic attack analysis, dTAO and Taoflow | §§5, 10–11 |
| Simulation, proofs and limits | [Results](results/RESULTS.md), [proof report](proofs/RESULTS.md), §§9, 12–14 |

## 1. What the live system imposes

The baseline is [FIP-0118](https://github.com/filecoin-project/FIPs/blob/master/FIPS/fip-0118.md), the reward actor and [Solstice at 7fb7b4e](https://github.com/filecoin-project/solstice/tree/7fb7b4eda6d0718dcad70f0603af5484d144a966) (two commits past tag `v1.0.2` at `b9a63a8`). The [snapshot](calibration/mainnet_snapshot.json) is dated 27 December 2026. Proposed changes below have only local evidence.

| Constraint | Consequence |
|---|---|
| f02 checks the sum of non-burn weights at record breakpoints from the effective epoch onward | A ramp must fit through the end of the consensus ramp and thereafter. |
| Weight, registration and removal writes wait 20,160 mainnet epochs. `SetWeightRecords` and `StepWeightRecords` each have one pending slot. | An overlapping discretionary weight write can delay `quarterlyGateCheck`. Finish automatic slot changes before the next posting window. |
| The baseline gate steps only the service row | If another stream takes the room, the batch can fail. Recalculate the open rows in the service batch. |
| `SetShares` binds immediately with up to 64 recipients. f099 burns the remainder. | One host can pay up to 63 vaults plus burn. The registry must enforce notice on increases itself. |
| The referenced f02 interface provides no stream-table read method | The SWA must maintain configuration and a promotion list. Cross-check both against the ledger. |
| Eight active slots and at most four removals in flight | The registry must account for FIP slots, pending work and final claims before reuse. |

At epoch 6,470,280 on 19 October 2026, consensus weight `w1` starts at 95% and falls toward a 50% floor. Service weight `w2` starts at 5% and rises toward 10% over bootstrap Q1. Both initial slopes have magnitude 190,132,864,846 units per epoch on a 10¹⁸ scale. `lastCheckedQuarter` starts at 1. Q1 has no check. Eight successful checks starting with Q2 can raise service by five percentage points each to 50%.

## 2. The open stream

Governance registers one explicit host, ID 100. IDs below 100 remain reserved for core and FIP-approved streams. Let `F` sum the caps of other FIP-approved streams, excluding consensus and service. For a service level fixed until the next gate, the residual at epoch `e` is `R(e) = 1 − w1(e) − w2 − F`. The combined open budget cannot exceed the lesser of `rho × max(0, R)` and `cap`. Default `rho` is 50% and the cap is five percentage points of issuance.

For a write effective at `s`, use nonnegative integer arithmetic with a 10¹⁸ denominator for weights. Each multiplication of weights floors after division by that denominator. The following formulas use unit fractions for readability.

```text
room_end = 1 − w1.floor − w2 − F
if room_end <= 0 or R(s) < 0: return (0, 0, s, 0, 0)
top   = min(cap, floor(rho × room_end))
first = min(top, floor(rho × R(s)))
slope = floor(rho × abs(w1.slope))
if first >= top or slope == 0: return (first, 0, s, first, first)
return (first, slope, max(s, w1.t_start), first, top)
```

**Why the envelope fits.** During the delay before a future consensus ramp, the rising open record remains at its floor (F1). During the fall, after `n` falling epochs, the open increase is at most `n × floor(rho × abs(w1.slope))`. Downward rounding cannot outrun the increase in residual. The terminal cap limits it after the consensus floor binds. For a promoted fraction `theta` use `floor(rho × theta)` and `floor(cap × theta)`. The host takes the remaining fraction. Downward rounding of separate portions preserves the aggregate upper bound. No automatic write is needed to follow the ramp between gates.

**Service priority.** Compare identical eligible gates, governance state and a valid priority schedule. A passed gate sets the new service level and recomputes the host and every promoted record in one held `StepWeightRecords` batch. The gate step cannot be vetoed. After a miss the existing ramp continues. If the priority rows alone exceed issuance, zero open weight cannot make them fit. Any non-success exit code on a multi-row step triggers a service-only retry. f02 still validates that retry and can reject it.

On the [Q4–Q9 grid](results/room.csv), sampling 366 times per measured quarter with every gate passing gives **3.44944%** mean gross residual. Reserving a full step leaves **0.09014%**. Offering half the residual gives **1.72472%** of issuance before take-up. This sampled average is separate from the per-epoch FIL sums below.

### Funded lifetime

The [20 scenarios](results/funded_lifetime.csv) use 12 contiguous periods of 262,974 epochs. Each launch requests registration one epoch after the named check and earns from the first hold expiry. The award is fixed at 19.515814948573122590 FIL per epoch, floored to attoFIL at each epoch. Four approved periods qualify a service, then promotion waits a second 20,160 epochs. Each scenario cell gives **funded periods left after the hold / whole pool FIL remaining**. No cell guarantees a grant.

| Launch check | First capacity epoch | All pass | Only Q6 misses | Only Q4 misses | Q4 and Q6 miss |
|---|---:|---:|---:|---:|---:|
| Q2 | 7,045,189 | 3 / 259,685.06 | 4 / 758,616.58 | 4 / 758,616.58 | 5 / 1,135,061.26 |
| Q3 | 7,308,163 | 2 / 171,646.05 | 3 / 544,497.38 | 3 / 544,497.38 | 4 / 878,453.67 |
| Q4 | 7,571,137 | 1 / 83,607.03 | 2 / 330,378.17 | 2 / 330,378.17 | 3 / 621,846.07 |
| Q5 | 7,834,111 | 0 / 0.00 | 1 / 118,467.34 | 1 / 118,467.34 | 2 / 365,238.48 |
| Q6 | 8,097,085 | 0 / 0.00 | 0 / 0.00 | 0 / 0.00 | 1 / 118,467.34 |

The Q5 check launches during Q6. First capacity is on 5 February 2028 at 02:15:30 UTC. With all checks passing, the four periods total **349,932.35 FIL**. Service reaches 50% at epoch 8,886,006, one epoch before the four-period anniversary. Under the research alternative of two periods, 173,854.33 FIL survives qualification and 171,646.05 FIL survives the hold. With four periods and only Q6 missed, 128,303.31 FIL survives qualification and 118,467.34 FIL survives the hold at 8,906,167. The 10% portion could accrue 11,846.73 FIL before recipient limits. The Q6 all-pass launch funds only three periods, so the four-period threshold is never reached.

The staged launch in §8 and the first reporting cycle can shorten the window. Governance should compare earlier activation, qualification length and leaving the burn untouched. A permanent reserve would require another FIP.

## 3. Hosted streams

A hosted stream is a recipient row under ID 100. The Open Stream Registry is the designated writer.

**Opening.** Anyone may name an operator and fund the opening. Read `currentOpeningPrice()` and pass a maximum price. The burn has a 100 FIL floor, rises 25% after each opening and halves every 30 days with linear interpolation. Ten simultaneous openings cost about 3,325 FIL and forty about 3.01 million FIL. Collateral is separate. Zero collateral earns no grant. At the 63-row limit the reference refuses another opening until a row closes. A possible replacement policy would move the smallest grant aged at least two quarters into exit, free its row and preserve escrow and slashable collateral through the deadline. That policy is a research option.

**Attribution.** An operator registers each Filecoin Pay (payer, operator) pair. Count a pair once across the host and Service Rewards Actor (SRA). The Solidity reference checks live local bindings and a configured SRA interface if present. It rejects vault payers. The integration must also reconcile the SRA at the cutoff and account for changes during the period. Proposed eligibility excludes payments funded by a vault over the prior two quarters up to the amount received. This tracing requires off-chain reconstruction and public evidence.

**Custody.** Each `StreamVault` is a separate 470-byte f02 reward recipient with an empty receive function. Only the registry may sweep a vault. This isolates the incoming rewards by address. Collateral, escrow, bonds and outstanding credits share one registry balance with per-stream ledgers. There is no claim of financial or legal segregation. Operators withdraw vested credits, challengers withdraw awarded credits and each backer claims its principal after unslashed closure. The SWA and SRA hold no FIL in this flow. See [custody and withdrawal rights](solidity/registry/README.md#custody-and-withdrawal-rights).

**Calendar.** With activation `A` and length `L`, measured Q begins at `A + (Q−1)L`. Solstice [`quarterStart(q)`](https://github.com/filecoin-project/solstice/blob/7fb7b4eda6d0718dcad70f0603af5484d144a966/src/ServiceRewardsActor.sol#L147-L153) returns `A + QL`. That reporting anchor is the record metadata. Changing the anchor on a flat record with identical bounds changes no payout.

| Q2 event | Epoch | Meaning |
|---|---:|---|
| Measurement starts | 6,733,254 | Q1 ends on 18 January 2027 at 20:27 UTC. Q1 volume binds ten days later. |
| Reporting starts | 6,996,228 | Service record anchor, distinct from the measured period |
| Earliest gate check | 7,025,028 | 30 April 2027 at 03:54 UTC |
| Earliest effective step | 7,045,188 | 7 May 2027 at 03:54 UTC, after the seven-day hold |

The [five-field fixture](results/wire_conformance.json) records `v_start` (u64), `slope` (i64), `t_start` (signed ChainEpoch), `floor` and `cap` (u64) in DAG-CBOR order. Weights and per-epoch slopes use 10¹⁸, epochs use scale 1. The fixture shows pre-floor values, encoded values, Rust blob IDs and the observed f02 code CID. Existing actor records are observed at height 6,669,823. The modeled Q2 service and host rows have no actor receipt. The wire example uses 3,333 bps to exercise rounding. Missing Rust parent revision and network bundle manifest remain M2 inputs.

**Closing.** An operator may request exit. New grants stop and collateral stays at risk through request quarter plus delay plus one, normally Q7 for a Q4 request. Anyone may drop the exiting share after the request quarter. `finishExit` requires no share, unvested escrow, freeze or pending challenge. `closeIdle` requires two idle quarters and honors any requested exit deadline in Solidity. On slash, exit or idle closure the reference drains the vault's folded payable balance and burns the residual. This releases space under f02's 128-row payable limit. The Python model abstracts withdrawal accounts, authorization and some closure checks. The Solidity tests cover both exit paths.

## 4. What sets the weight of a hosted stream

```text
wanted_i = min(match × V_i / P, lam × K_i, c × E)
grant_i  = floor(wanted_i × min(1, E / sum(wanted)))   when sum(wanted) > 0
share_i  = floor(10^18 × grant_i / E)                   when E > 0
```

Floor the three requested amounts individually in attoFIL before normalization. With zero total demand there are no grants. With zero capacity the registry needs no quote, installs an empty grant set and directs the whole share map to f099. For a positive pool, f099 receives any unassigned share, including rounding residue. Missing recipients during the hold do not increase others' grants.

| Symbol | Meaning | Default |
|---|---|---|
| `V` | Eligible settled volume bound after corrections, in micro-USD | Last measured quarter |
| `match` | Support per dollar | 50% |
| `P` | Higher of the governance price and the supplied feed, in micro-USD per FIL | Positive for a funded pool |
| `K` | Posted principal at risk | FIL |
| `lam` | Maximum quarterly grant per posted FIL | 0.18 in the reference registry |
| `E` | Estimated quarterly FIL across host and dedicated slices | Derived from weight records and the reward assumption |
| `c` | One recipient's maximum grant fraction of the whole pool | 25% |

The reference registry handles hosted shares. The integrated design first computes grants over the whole pool. A promoted vault cannot also hold a hosted row. Price and volume can change the match and distribution within the caps. A stale high price can shrink a grant, while a low price can increase it up to the other limits. The reference receives a quote from an authorized proposer. Feed verification remains integration work.

**Quarterly ceiling (F2).** In [`BackedStreamsRegistry.sol`](solidity/registry/src/BackedStreamsRegistry.sol) and the [Python model](backedstreams/registry.py), one successful proposal consumes a bound quarter, including quarter zero. Pause cancels a pending proposal without restoring eligibility. Binding a strictly later quarter expires a pending proposal. Installation consumes it once. While a replacement is pending, collections still draw down the old ceiling. Collect old accrual before replacement if it should use that ceiling. The limit applies to one grant per bound quarter and cumulative collections against that grant. The authorized calendar need not coincide with block time.

The [regression](solidity/registry/test/BackedStreamsRegistry.t.sol) keeps 3,600 FIL once, refuses a second proposal and install, burns the next 3,600 FIL and accepts a new grant in the following quarter. Actual rewards may undershoot estimates. `collect()` sweeps only what arrived, credits 20% immediately and stamps the deferred 80% escrow to unlock at `max(currentQuarter + D, installedQuarter + D + 1)` (`installedQuarter + 3` for `D = 2`). Anchoring release to the installed quarter plus three prevents an early collection right before the next `bindQuarter` from releasing a quarter early (a one-quarter hold at 15% exposure would require 6.2333 FIL per grant FIL instead of 5.5556) and aligns the contract with the two-quarter model to within the seven-day proposal hold. M2 still reconciles actual collection cadence with pilot release deadlines.

**Why use settled volume?** FIP-0118 already supplies an attribution process and an indexer. A full quarter reduces short-window noise but cannot establish customer independence. A single self-payment can dominate volume. Nominal fees may be recoverable, so the conservative collateral bound assigns zero fee loss. Principal remains locked through escrow.

The [partial Q1 projection](calibration/q1_counted.csv) has 514 distinct transaction/log pairs, all axlUSDC, through epoch 6,667,046. Two payers account for 103,341.786519 tokens. The larger supplies **99.655%**. At par, the indexer's truncated headline is $103,341.78. Nominal fees are $516.709155. A hypothetical 85% fee benchmark is **$439.20**. The observed service accrual values to about $1.15 per settled dollar at the snapshot price. These data establish scale and concentration only. Reconcile closed Q1 at a pinned height before interpreting it.

## 5. The collateral rule

### Domain and proof

Take one economic unit that pays itself, receives the rewards and bears the posted principal loss. Let `h` be the conditional probability in each quarter of a substantiated, upheld loss before the relevant release, given survival to that quarter. The baseline takes this hazard as constant during both active quarters and the escrow tail. A report alone does not count. A payout `A_j` releases fraction `u` at the end of quarter `j` and the rest at `j + D` if no ruling has intervened. On loss, unpaid amounts burn. A fraction `b` of collateral goes to the prover, who may be the same economic unit.

```text
s          = 1 − h
release(h) = (1 − u) × s^(D + 1) + u × s
lam(h)     = (1 − b) × h / release(h)
```

For `0 < h < 1` and `b < 1`, require `K_j ≥ A_j / lam(h)`. Each grant is worth `A_j × s^(j−1) × release(h)` in expectation. The corresponding expected loss on principal in quarter `j` is at least `(1 − b) × h × s^(j−1) × A_j / lam(h)`. The two expressions are equal at the limit. Summing gives nonpositive expected profit, even before opening costs, fees or opportunity cost. If the only new information before choosing the next amount is survival, a strategy is a sequence of such amounts. In the cost-free limit, a constant smaller principal for a fixed grant lets the long-run gain approach `(1 − b) × A / lam` while the loss approaches `(1 − b) × K`. This explains the break-even boundary.

The argument needs principal at risk until the last associated escrow is final. It does not identify `h`, prove independence of demand or cover different parties transferring the losses to one another. Changing reviewer participation, common ownership and mixed demand require separate evidence. [T4–T8](proofs/README.md) give the checked formulas and the induction steps that rely on the stated model.

**Post-exit scrutiny.** At `h = 15%` with `D = 2`, `u = b = 20%`, the full simulation coefficient is **0.181460759**, or **5.5108 FIL** locked per FIL of quarterly grant. Both registries round down to **1,800 bps**, or **5.5556 FIL** locked. At the full coefficient, removing all scrutiny after a one-quarter payment changes the cost-free expected margin to about +18.9%. The stricter `lam_0 = (1 − b) × h / (1 − h)` requires about 7.0833 FIL per grant FIL and covers zero post-exit scrutiny in the model. It retains about 82% while running with immediate release, or at least 78% with two quarters of escrow.

**Entry thresholds.** With the full coefficient fixed for 15%, solve `c_q = lam × (release(h) − f) − (1 − b) × h` for the break-even hazard. Here `c_q` is quarterly capital cost per unit locked and `f` is fee cost per grant FIL. The 0.5% settlement fee at a 50% match costs 1% of the grant if entirely lost. Entry requires a rate below the threshold. The [grid test](tests/test_collateral.py) uses one-percentage-point increments.

| Annual opportunity cost | Fee assumption | T8 break-even | Highest profitable grid point |
|---|---|---:|---:|
| 10% | Full nominal fee lost | 12.6876% | 12% |
| 5.5% | Fees recovered | 13.8099% | 13% |
| 0% | Fees recovered | 15.0000% | 14% |

**Splitting (T6).** Hold aggregate `V` and `K`, the pool, price, linear match and coefficient fixed. Separate floors sum to at most the floor on the total. When one stream's 25% cap is slack, splitting cannot raise the combined linear grant. With common survival, delay, fees and capital terms, expected payoffs add and each extra opening costs at least 100 FIL. Splitting can bypass a binding per-stream cap. It cannot exceed either aggregate collateral coverage or the aggregate match. This proof does not cover a change in exposure, demand or third-party funding caused by the split.

### Honest operator economics

At 10% APR, the full model charges one quarter's rent on principal and `D` quarters' rent on the deferred share. Rates are assumptions. The [parameter manifest](results/parameters.json) separates the full coefficient from the registry setting.

| Assumed quarterly loss probability for self-payment | Model FIL locked per grant FIL | Steady share retained by an honest service |
|---|---:|---:|
| 5% | 21.9 | 41% |
| 10% | 9.5 | 72% |
| 15% | 5.5 | 82% |
| 25% | 2.4 | 90% |

T7 models a correctly classified operator earning equal grants. At exposure at least 15%, APR at most 10%, a watcher bounty up to 20%, 20% upfront and a two-quarter delay, the lower bounds **while running** are 82% under `lam` and 78% under `lam_0`. For **one year of grants including exit**, an operator keeps at least **75%** if it requests exit before the last grant ends (two extra quarters of principal lock), and about **72%** if it requests exit one quarter later (three extra quarters, as in `wind_down.csv`). The stricter `lam_0` rule leaves **69%** and **65%**. Over eight grants with two exit quarters, the bounds are 78% and 73%. These simple carrying-cost bounds use the theoretical ratios. Discounted single-grant cash flows are a separate calculation.

For a single FIL of grant at the registry setting, deposit `K = 1/0.18` at epoch 7,834,111 and take `r = APR/4`. Receive 0.2 at 8,097,085, then 0.8 at 8,623,033. Return principal with the latter receipt or one quarter later at 8,886,007. The later refund matches a request made in the first payout quarter under the orderly exit clock.

```text
steady      = 1 − r × (K + 2 × 0.8)
one_grant   = 0.2/(1+r) + (0.8 + K)/(1+r)^3 − K
late_refund = 0.2/(1+r) + 0.8/(1+r)^3 + K/(1+r)^4 − K
```

| Nominal APR | Steady approximation | One-grant NPV | NPV with principal one quarter later |
|---|---:|---:|---:|
| 5.5% | 90.2% | 74.2% | 67.0% |
| 10% | 82.1% | 54.1% | 41.6% |
| 20% | 64.2% | 12.5% | −10.3% |

Discount each cash flow once. All three measures exclude the opening burn, gas, tax and backer compensation. The one-FIL example is a unit calculation. It could not cover a standalone 100 FIL opening burn.

[Price scenarios](results/operator_economics.csv) use $8,000 settled, 60,000 FIL posted, an 88,039 FIL pool, no competing claims and a 50% match. Pre-setting paths use integer microdollars. The last row instead values an already fixed FIL grant after a 50% price decline.

| USD/FIL at setting | Grant FIL | USD received | Principal USD at setting | Interpretation |
|---:|---:|---:|---:|---|
| $0.441021 | 9,069.86 | $4,000.00 | $26,461.26 | Match binds |
| $0.220510 | 10,800.00 | $2,381.51 | $13,230.60 | Lower setting price, collateral binds |
| $0.088204 | 10,800.00 | $952.60 | $5,292.24 | Deeper fall before setting |
| $0.441021 | 9,069.86 | $2,400.00 | $26,461.26 | Convert 20% at setting, 80% at $0.2205105 |

The last path values the principal at $13,230.63 at release. Compare it with holding the same FIL outside the scheme to avoid charging the market loss twice. A higher governance floor can keep the next FIL grant unchanged despite a lower market quote.

**Funding and losses.** The reference accepts operator and third-party deposits. A slash can take either source of principal. Each backer can recover its own unslashed principal, but the contract has no automatic compensation agreement with the operator. The research baseline uses operator funding. Recommend **no outside backers** unless an independent analysis supports compensation, legal custody and who bears a loss. A service that cannot fund the position should receive no grant.

### Blind Calibration pilot to preregister

The following is a proposed protocol. No cases have been run. The candidate 15% is an input.

1. **Assignment and blinding.** Generate scripted families including independent sales, self-payment, related parties, mixed demand, indirect funding and early exits under a preregistered rubric. Seal the blind allocation with a published cryptographic hash commitment before any event, keeping labels sealed while scoring public case data under the preregistered rules. Once decisions lock, disclose the seed, commitment preimage, labels, exclusions, decision times and a complete public replication kit so FilPGF, Solstice reviewers or any community member can independently verify every ruling and trace.
2. **Clock.** Use two separate 60-row cohorts with reset fixtures, within the 63-row limit. Calibration has 2,880 epochs per quarter, one day at 30 seconds per epoch. Mainnet has 262,974 epochs, about 91.31 days. Accelerate the fixture clock, including notice and the 30 simulated mainnet days for a ruling. A one-day quarter needs a scaled seven-day hold. Follow the two-quarter escrow tail and exit. Simulate bonds and governance. The pilot does not control deployed actors. Report both actual elapsed time and the mapping to simulated deadlines.
3. **Endpoint.** For a case eligible under the preregistered rubric, require an upheld decision before its release and within 30 simulated mainnet days. A flag, substantiation and a ruling are separate observations. Missing or late decisions do not count as timely. Count each case once. Separate active and post-exit exposure, record exclusions and show sensitivity to unresolved cases. Label mixed or indeterminate cases separately from the primary self-payment group.
4. **Reporting.** Precommit the maximum wrongful-ruling upper bound, deadlines, conflict rules and cluster analysis. Report raw and settlement-weighted counts by family, operator, judge and period, false flags and rulings, honest FIL delayed or lost, time to decision, review hours per 100 streams and cost per decision. Where clusters are sparse, show counts and withhold population inference. Budget policy work as a measured rate of hours per 100 streams, including reconciliation, disputes and approval time.
5. **Decision.** Review the 15% candidate only if the prespecified lower limit supports it for each relevant period and the harm and practicality screens pass. If either period is inconclusive, harm exceeds its limit, decisions are unavailable or late, or operator economics fail, **abstain with 0% live allocation**. A smaller pool can bound expenditure but cannot improve the evidence. A pooled pilot rate cannot establish uniform conditional losses on mainnet.

The [power examples](results/blind_test.csv) use an illustrative denominator of 60 independent, exchangeable cases. The actual positive count stays concealed until lock. Use equal-tailed two-sided 95% Clopper-Pearson intervals.

| Example | Exact interval | Decision implication |
|---|---|---|
| 3/60 timely | 1.04%–13.92% | The lower endpoint implies over 100 FIL per grant FIL. |
| 15/60 timely | 14.72%–37.86% | Below 15%. The unrounded lower endpoint implies 5.66 FIL per FIL. |
| 16/60 timely | 16.07%–39.66% | First count clearing 15%. Power at a true 25% rate is 43.1%. |
| 4/15 in one family | 7.79%–55.10% | Pooling would hide the uncertainty. |
| 0/60 honest cases wrongly upheld | 0%–5.96% | A clean sample still misses the illustrative 1% upper limit. |

No row alone justifies activation. The 1% figure illustrates sensitivity. FilPGF sets no such threshold in the brief.

## 6. A slot of its own

**Qualification and selection.** At each quarterly review compute normalized approved grants as shares of the whole open pool, before carving out any dedicated ID. Require four consecutive approved periods at 10% or more and no upheld challenge. Missing periods break the streak. Exclude frozen, challenged, exiting and already promoted vaults. Rank by descending four-period minimum, then ascending vault ID. In that order admit whole positions that fit the remaining count and aggregate limit. No partial seat. A lower-ranked row that fits may follow a skipped row.

**Weight and cadence.** Fix `theta` to the minimum for the tenure, from 10% to 25%. Together up to three positions take at most half the open envelope, leaving two slots for FIP streams when all six baseline and automatic slots are occupied. Respect f02's actual free slots and holds. At each successful gate recalculate each weight using §2. An individual decision can move at most a quarter of a five-point envelope, or 1.25 percentage points of issuance. New hosted grants are set quarterly. A large reduction can bind immediately to stop accrual. The proposed four-quarter tenure ends after two consecutive periods below 5% once the minimum term is met. Exit, slash or permanent exhaustion can close a position earlier.

**Worked example.** In the [synthetic Q2 trace](results/promotion_trace.json), four vaults each post 60,000 FIL. At $0.441021/FIL the $3,000 and $5,000 settlements of vault 10000 yield a 9,069.86 FIL match under a 10,800 FIL collateral cap. The initial pool is 88,039.012553 FIL. The other three vaults settle $7,950, $7,900 and $7,900. All four qualify. Their minimum shares order them 10000, 10001, 10002, 10003. The lower ID wins the last tie. Only the first registration is executed in this trace.

The winning minimum is 103020951999837397 units of 10¹⁸, about 10.3021%. The SWA queues ID 101 at epoch 8,097,085. It becomes effective at 8,117,245 with record `(676959625592406, 9793834371, 8117245, 676959625592406, 5151047599991869)`. Its first simulated gross accrual is 13,211,418,780,716,741 attoFIL. These synthetic inputs start from approved settlement amounts. M2 must reproduce the full route from independent transaction receipts.

**Pairing and return.** Promotion queues a host weight reduction and a registration for the same effective epoch. The registry becomes writer, with one vault as recipient. At activation omit that vault from the host map and normalize other hosted shares over the remaining host budget. For example, 10% of the whole is 12.5% of an 80% host. The same quarterly cap applies to total receipts from either route. Excess burns. The [one-vault test](solidity/integration/Settlement.t.sol) calls a test-only handoff at activation. The [four-vault replay](solidity/integration/Routing.t.sol) also normalizes two surviving recipients across two promotions and two exits.

For the replay, let `D = 10^18`, `s_i = floor(grant_i × D / E)` and `H = D − sum(theta)` over active slots. Each remaining host row gets `floor(s_i × D / H)`. Use the approved whole-pool shares each time. Repeatedly scaling the last host map can lose precision. Using the raw grant and rounding only once would give B **one unit too many** after A moves to 101. The independent [Python calculation](solidity/integration/routing.py) also accounts for per-block floors, cumulative claims and the residue burned when the old map closes.

The keeper orders the calls in the test. It lets the held records settle, rewrites the map, drains old balances into the same grants and only then awards the activation block. The registry would still need to enforce that order across actor calls. Both closures here follow an exit request. Returning an eligible service to the host after a full tenure remains separate.

For removal the Solidity library restores the host fraction, zeros the departing record and queues removal at the same epoch. Python queues removal before the host update. Verify both sequences against actor receipts in M2. Drain final claims before treating the position as settled. IDs increase even across vetoes. In the local proxy test, a positive award on ID 101 can still be claimed after a new occupant receives ID 102.

Either multisig may veto a pending discretionary weight write or one pending stream operation. `cancelPendingWeight` and `cancelPending` cancel the corresponding half too. Otherwise a registration can be stranded or the next gate can reference a missing stream. Solidity separates pending and active positions until settlement. In Python a later governance write clears the previous pairing so veto cannot change a landed position (F3). A zero starting weight returns ID 0 before any ID is consumed or write queued. Slot changes must finish before the next posting window and wait out pending discretionary weight writes. Terminal closure remains possible after all eight steps.

## 7. Safety rails and authority

The proposed enabling FIP must specify who may act. The baseline [governance rules](https://github.com/filecoin-project/FIPs/blob/master/FIPS/fip-0118.md#4-governance) still require an accepted FIP for discretionary stream changes, weight rewrites, upgrades and gate parameter changes. The proposal delegates only the automatic rule and the operational duties below. Either SWA owner multisig may raise an objection where indicated. A public observer can send evidence to the owners.

| Operation | Initiator and approval | Delay, objection and record |
|---|---|---|
| Upgrade, host registration, policy/configuration or writer replacement | Accepted FIP and both SWA owners | Seven-day hold on the relevant action. Either owner can veto before effect. Record proxy state, `OpenStreamSet` or f02 receipt. |
| Hosted opening and attribution | Anyone opens, operator binds pairs | Price burns immediately to f099. Publish `StreamOpened` and `PairRegistered`. Reconcile overlapping SRA bindings before credit. |
| Volume | Operator posts in days 0–3 after cutoff. Anyone can dispute in days 3–10. Both owners replace a disputed figure. | Publish settlement receipts and reconstructed totals with `VolumePosted` and `VolumeDisputeResolved`. Proposed policy withholds disputed amounts lacking resolution by cutoff. |
| Service check | Anyone can invoke the deterministic gate from day 10 | `QuarterlyGateCheckResult` records the decision. A passed `StepWeightRecords` waits seven days and cannot be cancelled. |
| Bind and propose | Keeper or either multisig in the Solidity reference, using a reconciled ledger | Publish `QuarterBound` and `GrantsProposed`. Increases wait seven days. Either multisig can pause. A later quarter expires an uninstalled proposal. |
| Install and collect | Anyone may install after notice or collect | `GrantsInstalled` and immediate `SetShares`, earliest day 17 on the normal schedule. `Collected` separates credits, vesting and burns. |
| Promotion or removal | Designated registry certifies the rule and calls the SWA | `SlotQueued` for a seven-day pair, vetoable from either side, or `NoCapacity` without a write. Verify the f02 receipt at expiry. |
| Challenge and freeze | Anyone deposits evidence and a bond. Either owner can freeze a stream or pause the host. | `StreamChallenged` alone does not freeze. `StreamFrozen` replaces a hosted row with f099 immediately. `Paused` burns the entire hosted map. Both owners are required to unpause. |
| Ruling | Both owners approve a slash or early acquittal. Anyone may invoke acquittal on an expired challenge. | `StreamSlashed` or `StreamAcquitted`. Timeout is 86,400 mainnet epochs. The reference needs an actual call after expiry. |
| Closure | Operator requests exit. Anyone may finish eligible exits or close idle rows. | `ExitRequested`, `ExitFinished` or `IdleStreamClosed`. Principal owners use `CollateralClaimed` and beneficiaries use `Withdrawn`. |

The day windows and attribution evidence are integration requirements. The registry reference trusts the authorized quarter, price and posted inputs. It does not independently reconstruct Filecoin Pay or enforce the full day calendar. A pair dispute with the SRA also needs its governance process. Keep the contested amount uncredited pending reconciliation. For planning, allow 20 reviewer-hours per 100 streams per quarter (10 for reconciliation, six for disputes and four for approvals). This is an illustrative staffing assumption. Replace it with time logs, including operator replies and repeated reviews.

The bond is `max(500 FIL, 5% × K)`. A freeze stops new hosted payments and vesting. Under a substantiated ruling the challenger receives its bond and a 20% collateral bounty. The balance, deferred grants and swept accrual burn. Acquittal credits the bond to the operator. If there was no challenger, the Solidity slash path uses the jointly approved fallback beneficiary or burns the bounty. The proposed policy requires a ruling before expiry and release. The reference exposes a permissionless timeout acquittal and requires both owners for an early decision. A freeze without a challenge needs explicit resolution.

At the launch slope the aggregate ramp can rise about 0.02738 percentage points per day between scheduled changes. This is distinct from the size of a gate reset or transfer between positions. The 5-point total cap, 25% recipient cap, 50% aggregate promoted share and four-quarter tenure are policy values. The SWA bounds the individual and aggregate promotion fractions. Registry ranking and minimum tenure are additional policy duties. The host freeze affects future accrual, while outstanding awards still need settlement. At one point of weight the [seven-day amount](results/stopping.csv) is about 3,934 FIL, explaining why share replacement matters.

## 8. Migration and FIP-approved streams

1. The enabling FIP fixes the delegated actions, parameters, registry, writer and verified priority records. Record the f02 actor bundle, chain height, active IDs, pending actions, consensus record and sum of priority caps. Both owners reconcile this manifest before configuration.
2. Upgrade the SWA and wait for the hold. Rehearse on a pinned fork before any deployment decision. The previous single-row gate cannot automatically reclaim a borrowed residual.
3. In an eligible window after a check, both owners register ID 100 at zero weight with only f099. Verify activation. The [calendar upper bound](results/funded_lifetime.csv) instead uses Python's single-hold registration at the computed weight.
4. With the promotion book empty, authorize the registry via `setPromotionRegistry` and the host via `setOpenStream` under separate unanimous, held actions. Move the host onto the envelope with a held discretionary weight write. Verify each pending and effective state before proceeding.
5. Open rows, gather the first full settlement window and install the first approved map. Compare the service record and accrued FIL with the same baseline gate schedule. Record the branch taken on any multi-row error.

A later FIP takes priority. Before changing `w1` or adding another priority stream, reconcile the ledger again, empty the promotion book as required, reserve the new caps, and coordinate host reductions and priority changes. Publish before/after records and pause allocation until the cached inputs and the ledger agree. Python reads the priority rows from its ledger. Solidity depends on the stored copy.

**Exhaustion.** With successful checks at their earliest epochs, service reaches 50% alongside the 50% consensus floor at epoch **8,886,006**, 4 February 2029 at 08:03 UTC. An extra permanent positive weight cannot coexist with that terminal pair. Retaining one point for experiments would redirect about 205,000 FIL per year at the snapshot reward and require a separate FIP changing the baseline.

With zero capacity, stop grants and promotions, install the f099 map, settle old claims, close dedicated slots under hold and continue advancing quarters, vesting and refunds. The two examples exercise different balances.

| Local fixture | Sequence | End state |
|---|---|---|
| [Python wind-down](results/wind_down.csv) | An earlier dedicated slot is already present by construction. Stop grants at 8,886,006. Close the slot and claim 8,581.53 FIL at 8,906,166. Release the hosted escrow at 9,411,954. | Return 60,000 FIL for one hosted position at 9,674,928. This fixture is independent of four-quarter Q5 qualification. |
| [Solidity registry test](solidity/registry/test/BackedStreamsRegistry.t.sol) | Install a zero map in Q5 with no price, burn 1,800 FIL folded plus 1 FIL new, hold 1,440 FIL escrow through Q6, release it in Q7 and respect Q7 exit. | Two claims return 20,000 + 10,000 = 30,000 FIL. After the 1,800 FIL operator withdrawal, live vaults, tracked balances and liabilities are zero. |

## 9. Implementation evidence and acceptance

The [patch](solidity/StreamWeightActor.patch) adds two ERC-7201 namespaces. [`OpenStreams.sol`](solidity/OpenStreams.sol) constructs gate records, validates configuration and pairs changes. Enabled IDs must be at least 100, automatic promotion requires host 100, and ID 0 disables the feature. Configuration checks bound `rho`, `cap`, `fipCap` and consensus fields. A consensus slope outside [−10¹⁸, 0] is rejected (F4). Policy can be stricter than the encoding domain.

The [hosted registry](solidity/registry/src/BackedStreamsRegistry.sol) implements opening, backing, pair registration, volume, corrections, quarter binding, proposals, installation, collection, escrow, challenges, closure, credits and withdrawals. Its [adapter interface](solidity/registry/src/interfaces/IF02OpenStream.sol) is mocked. The [Solstice proxy fixture](solidity/OpenStreamGate.t.sol) uses the pinned FVM encoder and mock reward actor, mock SRA and a small test registry supplied with certified shares. The [31 December replay](../README.md#follow-one-vault-from-settlement-to-closure) feeds the proxy fixture the installed shares of a single vault. The same runner now also feeds the four-vault case through the proxy. Its separate fork command runs the upstream proxy upgrade checks. A live FEVM adapter, complete eligibility computation, synchronized promoted payouts and operating authority are outstanding.

### Verification record, 28 December 2026

| Check | Local result and scope |
|---|---|
| [Python](tests/) | 124/124. Rebuilds reproduce 16/21 result files (all 15 CSV/JSON tables and `RESULTS.md`) and 64 envelope vectors byte for byte across macOS arm64 and Linux x86-64; the five PNG charts are verified for format and dimensions (and match byte for byte on the same host). |
| [Solstice runner](solidity/run.sh) | 467/467 Foundry targets at `7fb7b4e`, including the upstream SRA campaign of 256 × 500 = 128,000 calls. 2/2 storage-layout checks. 0 Solc warnings. Source-only `StreamWeightActor` runtime 22,695 B, leaving 1,881 B below EIP-170. Forge lint warnings remain. |
| [Halmos](solidity/OpenStreamHalmos.t.sol) | 10/10 checks on compiled `OpenStreams.sol` in the stated domains. A broader symbolic pair check timed out. The Foundry fuzzer samples intermediate shares. |
| [Registry](solidity/registry/README.md) | 37/37 Foundry targets, including 34 deterministic tests (with early-collection escrow-alignment regression), two fuzz tests of 512 runs each and one campaign checking 10/10 invariants together across 32,768 calls (256 × 128), 0 handler reverts. Runtime 20,617 B. |
| [Z3 results](proofs/RESULTS.md) | 16/16 theorems. 14,446 unsatisfiable obligations on 4,025 paths, 34/34 broken versions caught and 4/4 supporting checks. F1–F4 closed, 0 open findings in that set. |

The [offline explorer](../explorer/index.html) passed 8/8 checks, including 40 funding paths and seven Chromium viewport widths with zero external requests. Its five panels show the funding horizon, burn, operator cash flows, pilot decisions and verification.

T1–T3 and T16 bound the envelope and portions. T4–T8 cover the conditional collateral and cost claims. T9–T11 and T15 cover the **Python registry**. T12 covers paired veto state transitions. T13–T14 examine the Solidity library arithmetic and agreement with Python on the stated functions. [Proof assumptions](proofs/README.md) include exact fractions, the f02 model and symmetry of hosted vaults. A finite test of Solidity custody is separate from the model proof. The checks establish neither the real-world exposure rate nor end-to-end behavior on a deployed network.

### Evidence still required in milestone 2

- **Local integration.** Pin compiler and chain inputs. Match all five fields, integer units, DAG-CBOR bytes, activation epochs and balances. Compare differential histories under the same service and governance state. Include governance changes, an absent host, the service-only retry and terminal closure.
- **Fork.** Record the fork height, proxy state, code and configuration. Run `Rehearse.s.sol` and publish before/after state, preservation of existing service behavior, sizes and both layout checks. Layout compatibility alone cannot establish upgrade safety.
- **Lotus devnet.** Pin the Rust parent commit, actor bundle and actual actor ID. Publish receipts from settlement and correction through the first grant, host activation, ranking, held ID, earning, final claim, demotion and reuse, and the no-capacity path. Record both successful and missed checks. Show which issuer approved each discretionary change.

No f02 change is required by the baseline design. A stream-table read method could remove the cached-record dependency. An actor-level cap over open streams could additionally enforce aggregate policy against a noncompliant SWA. Either extension requires a network upgrade.

## 10. Economic attack analysis and operating limits

The [model comparison](results/RESULTS.md) fixes the 27 December inputs. A point of issuance is about 51,322 FIL per quarter at that reward. The following are limits of the design and modeled cases. They do not quantify deployed security.

| Scenario | Control and residual uncertainty | Evidence |
|---|---|---|
| Self-payment, including a concentrated one-off payment | The match alone cannot distinguish self-payment. Nonpositive expected profit requires the specified loss process and common economic owner. | T4, [collateral tests](tests/test_collateral.py) |
| An established service later claiming a large grant | The bound applies across varying amounts under the same conditional exposure. A change in reviewer behavior could invalidate it. | T4 |
| Recoverable fees | The conservative rule assumes zero fee loss. A fee-only benchmark depends on irrevocable loss. | [Rules](backedstreams/rules.py), T8 |
| The payer receives the bounty | Only the remaining 80% of collateral counts as net loss in the proof. | T4 |
| Multiple identities | Linear match and total collateral still bound the sum. A binding per-stream cap can be avoided. Square-root scoring behaves differently. | T6 |
| Crowding the hosted rows | The rising opening burn increases simultaneous cost. Idle closure recovers rows. Patient occupation remains possible. | [Registry tests](tests/test_registry.py) |
| Short-term or borrowed principal | The outstanding escrow delays exit. Outside financing changes who bears loss. | T10–T11, §5 |
| Coordinated staking and side payments | No stake vote allocates issuance. Financiers can still subsidize an economically weak service. | §4 |
| Trading around the hold | Decisions use a completed reporting window and there is no stream token. Secondary contracts and side markets are outside the model. | §§3–4 |
| Overlapping weights and late checks | An eligible gate recomputes the open rows atomically. A pending discretionary write or stale configuration still matters. | T1–T3, T16, [schedule tests](tests/test_gate.py) |
| Partial veto or later governance veto | Cancel the paired operation before effect. Preserve already settled positions. | T12, F3 |
| Removal balances and crowded f02 tables | Hosted rows avoid distinct stream tombstones. Drain payable rows on closure and settle promoted claims. Actor capacity still applies. | T9, [actor vectors](tests/test_f02_vectors.py) |
| Scrutiny ends on exit | Apply the stricter bound or abstain. Measure post-exit cases separately. | T5 |
| Closure during freeze or repeated collections | Freeze and escrow checks guard exits. One proposal per bound quarter and cumulative collection limits apply. | T10–T11, F2 and separate Solidity regressions |
| Subsidized settlements affect the service gate | Reconcile each pair once and exclude known funded volume. Indirect relationships remain a reason for review. | [Scale comparison](results/laundering.csv) |
| Wrong reference price | An inaccurate quote can shift grants within the other ceilings. Record both prices and the binding constraint. | [Operator scenarios](results/operator_economics.csv) |
| Registry failure | Replace a writer under the discretionary hold. At five points, a week of new issuance is about 19,672 FIL. Existing custody risk is separate. | [Stop timing](results/stopping.csv) |
| Governance failure or repeated veto | f02 enforces record validity and delays. A single owner can interrupt allocation. Cooperation and independent supervision remain assumptions. | FIP-0118 §§3–4 |
| Wrongful challenges | The challenger posts a bond. Compensation on acquittal does not establish that interruption costs are covered. Measure delay, lost FIL and decision errors. | §5, [registry tests](solidity/registry/test/BackedStreamsRegistry.t.sol) |

In the fixed-demand comparison the backed rule assigns about 39,016 FIL to honest streams against 337 FIL for the nominal fee cap, about 116 times as much in that particular simulation. This is distinct from the $439.20 partial-Q1 benchmark. The model compares volume, locked FIL, a fees-and-clients score, fee caps and backed grants. It supplies no causal estimate of new demand.

Across [1,000 matched simulations](results/market.csv) of 12 periods plus two release periods, the median gross honest share for backed grants is **17.7%** of budget. At period 12, median honest receipts are 323,843 FIL and median outstanding honest escrow is 0 FIL. Some paths still have escrow. After the tail, median honest receipts are 340,817 FIL. Median forgone burn is 340,817 FIL and median unallocated burn within the modeled budget is 1,668,619 FIL. Medians need not add. The market simulation uses the full coefficient and assumes a 60% gate success rate, with arrivals, growth, failure, capital access and entry specified in the [manifest](results/parameters.json). Zero modeled leakage at 15% follows from the entry decision. In the [sensitivity runs](results/wrong_guess.csv), holding assumed exposure at 15% while actual exposure is zero gives **62.1%** median leakage.

## 11. Bittensor comparison

The [RFP](https://www.filpgf.io/rnd/#rfp-5) motivates the comparison with subnet pricing and staking flows. The evidence below distinguishes a proposal, merged code, a release and an activated setting.

| Date | Evidence | Question for Filecoin |
|---|---|---|
| February 2025 | dTAO used moving subnet-token prices. | A Filecoin service need not issue a token. How concentrated are price-based allocations? |
| November 2025 | Taoflow measured net staking flows, as described in the RFP. | Can stake flows distinguish customers from financiers? |
| 22 June 2026 | [PR 2781](https://github.com/RaoFoundation/subtensor/pull/2781) merged a calculation involving root proportion, moving price and miner-burn scaling. | Determine the activation block before assigning observed effects. |
| 27 July 2026 | [v440](https://github.com/RaoFoundation/subtensor/releases/tag/v440) described an emission gate and was proposed pending signatures. | Check runtime and signatures before selecting a comparison window. |
| 18 December 2026 | [v509](https://github.com/RaoFoundation/subtensor/releases/tag/v509) shipped credited-flow code. The [pinned design note](https://github.com/RaoFoundation/subtensor/blob/30a3d5cd5ab804e570d2e0c22b278cb426687f67/docs/design/credited-flow.md) starts the flow gate disabled. | Confirm the setting on chain. A release date alone cannot establish activation. |

In M1, freeze equal pre/post windows around confirmed activation blocks, compare reward concentration, rank turnover and losses of eligibility, and record missing settings and confounding changes. Retain the source comparison if historical data are incomplete.

Registration prices that rise with use and decay can ration scarce rows. Protection of a young entrant informs the tenure rule and the optional replacement policy. Gradual recognition of inflows and prompt recognition of outflows have an analogue in delayed payouts and immediate freezes. Collateral here depends on time and resolution of claims. A token price or raw stake share would let capital itself determine support. In the fixed market example, the best modeled claimant under locked-FIL weighting takes about 68% of the pool. Filecoin uses quarterly approvals and continuous ramps between gates. Credited flow alone cannot certify customer independence.

## 12. Parameter decisions

| Parameter | Research setting | Reason and authority |
|---|---|---|
| `rho` and `cap` | 50% and five points | Retain at least half the residual and limit use to one gate step. Policy changes need a FIP. |
| `match` | $0.50 per dollar | Compare support with settled demand and the $1.15 historical ratio. |
| `lam` | 0.18 in the registry | Conservative rounding of the modeled two-quarter 15% case (0.181460759), with contract escrow anchored at `max(currentQuarter + 2, installedQuarter + 3)`, contingent on the pilot. |
| `D`, `u`, `b` | 2 quarters, 20%, 20% | Longer escrow reduces required principal under continuous scrutiny and delays honest receipts. |
| `c` | 25% | Full allocation requires at least four recipients. This is a per-row rule. |
| Opening burn | 100 FIL floor, +25%, 30-day half-life | Ration scarce rows while allowing the price to recover. |

Use the [manifest](results/parameters.json) for the checked values. Policy defaults require approval in the enabling FIP. Constructor parameters, the dual-owner price floor and SWA configuration are distinct controls. A policy change can require a new registry and writer transition.

## 13. Open questions

1. Can independent observers support a conditional rate for both active service and escrow, including mixed business relationships?
2. Should the two owners rule on challenges themselves or appoint a separate panel? How many hours per 100 streams can it sustain?
3. Does earlier opening or two-quarter qualification justify a distinct ID before the residual ends? Does the network want a permanent reserve at the cost described in §8?
4. Can pooled registry custody, dispute duties and backer claims meet legal and operational requirements? Obtain qualified review before deployment.
5. Can smaller operators fund principal? A first-grant allowance of up to 1,000 FIL with half collateral would fall outside the proved bound. Treat it only as a separately priced research alternative. The baseline offers no such exception.

## 14. Limits of the model

- The frozen constant reward predicts 268,586.754 FIL of service accrual against 268,360.772 FIL recorded, a +0.08421% difference on that snapshot. The test tolerance is 0.5%. Future issuance can differ.
- The integer ledger replays selected reward-actor cases. It is not the deployed actor. The simulation and the proxy fixture start from different launch sequences as described above.
- Rational entry, stable hazard and common loss ownership are assumptions. No script can establish independence of customer demand from payment amounts alone.
- One incomplete quarter cannot identify growth, failure, recurring demand, backer access or causal effects of rewards. Closed Q1 will recalibrate what it can.
- The pilot uses scripted cases and accelerated time. Even successful replication would support a research recommendation only. Current live allocation remains **0%**.
