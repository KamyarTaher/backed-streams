# Results

Rebuilt by `python -m backedstreams.run`. Every number below comes from the tables in this folder.

**If every gate passes, a launch after the Q5 check funds 4 periods.
Four-quarter qualification leaves 0 funded periods for a separate f02 stream.**
The pilot remains illustrative. The live allocation recommendation is **0%** pending evidence.
[Parameters and assumptions](parameters.json) cover the model, registry and pilot.

## 1. Mainnet snapshot

Read from a public node and the FIP-0118 reference indexer on 2026-12-27.

| Fact | Value |
|---|---|
| Block reward | 19.52 FIL per epoch |
| One point of weight | 51,322 FIL a quarter, $22,634 at $0.44 per FIL |
| Accrued to the service stream since activation | 268,361 FIL on chain, 268,587 from the model (+0.08%) |
| Service weight over the last 2,400 epochs | 8.7712% on chain, 8.7712% from the model |
| Counted Filecoin Pay volume, Q1 so far | $103,342 from 2 paying accounts |
| Network fees on that volume | $517 |
| Block rewards the service stream earned per dollar settled | $1.15 |

The partial Q1 projection has 514 unique transaction/log pairs through the last counted payment at
epoch 6,667,046. The top payer supplied 99.655%. At par, 103,341.786519 axlUSDC
reconciles to the indexer's truncated $103,341.78. At 85% of $516.709155 in nominal fees, a
hypothetical benchmark would pay **$439.20**. These data alone cannot identify growth,
customer retention or new demand from subsidies. To fund one point of weight that way, a stream needs
$5.3 million of settled volume a quarter.

## 2. Room for new streams

![Gap](1_gap.png)

![Room](2_room.png)

| Gates | Lowered in the gate batch | One step kept in reserve |
|---|---|---|
| Every gate passes | 3.45% | 0.09% |
| Every other gate passes | 12.97% | 7.97% |
| No gate passes | 24.99% | 19.99% |

These are gross shares of issuance, sampled 366 times per measured quarter from Q4 through Q9. With every gate
passing, lending half the residual gives 1.72472% before take-up.
The timeline illustrates an earlier Q4 check launch and a missed Q6 gate.

### Funding after qualification

[All 20 scenarios](funded_lifetime.csv) use full, contiguous 262,974-epoch periods
and floor the constant snapshot award at each epoch. The modeled registration follows the launch check by one epoch.
The earliest capacity for Q5 is epoch 7,834,111 (2028-02-05T02:15:30Z) during Q6.
This upper bound credits the first period immediately. Zero-weight migration, initial volume collection and operator
take-up can reduce it. The slower scenario misses Q4 and Q6.

| Q5 launch | Funded periods | Pool FIL | After 4Q | Pool FIL after 4Q | After 2Q | Pool FIL after 2Q |
|---|---|---|---|---|---|---|
| all pass | 4 | 349,932.35 | 0 | 0.00 | 2 | 173,854.33 |
| q6 miss | 5 | 858,700.33 | 1 | 128,303.31 | 3 | 556,541.63 |
| q4 miss | 5 | 984,780.04 | 1 | 128,303.31 | 3 | 556,541.63 |
| slow adoption 2 misses | 6 | 1,368,852.81 | 2 | 384,910.42 | 4 | 898,125.61 |

Qualification is followed by another 20,160-epoch hold. If only Q6 misses, the whole pool has
118,467.34 FIL left when the new record becomes effective.
A 10% position could then accrue 11,846.73 FIL before recipient limits.
Empty step dates indicate missed gates. Empty qualification dates mean too few funded periods.
Empty promotion dates mean no funded registration.

The [worked example](promotion_trace.json) starts after the Q2 check. Four hypothetical vaults qualify.
The first settles $3,000 and $5,000 each period, receives a first grant of
9,069.86 FIL and holds at least 10.3021%
of the whole pool over four periods. The registry ranks by minimum share, breaking ties by lower vault ID.
The SWA registers ID 101 at epoch 8,097,085, effective at 8,117,245.
The example models approved volume inputs and the first selection only.

In the [wind-down trace](wind_down.csv), new grants stop at epoch 8,886,006.
The dedicated slot closes and the final claim clears. Hosted escrow releases at epoch 9,411,954.
The operator recovers 60,000 FIL at epoch 9,674,928 after the exit delay.
The share map burns its unused fraction throughout.

### Clock and wire conformance

The Q2 measurement starts at 6,733,254. Solstice anchors the service record at
6,996,228, checks at 7,025,028 at the earliest and applies the step at 7,045,188.
A flat service record pays the same under either anchor. [Wire fixture](wire_conformance.json) gives the five
fields, integer scales, pre-floor values, DAG-CBOR bytes, Rust source blob IDs and observed mainnet records.
Modeled rows have no deployed receipt.

## 3. The best attack on each rule

![Attacks](3_attacks.png)

| Rule | Honest streams, no attack | Honest streams, attacked | Attacker takes | Attacker's expected profit |
|---|---|---|---|---|
| Share of volume | 88,039 | 6,747 | 81,292 | 428,137 |
| Share of locked FIL | 88,039 | 28,325 | 59,714 | 231,621 |
| Fees x clients score | 68,545 | 8,823 | 79,216 | 418,920 |
| Capped at fees burned | 337 | 337 | 0 | none found |
| Same, fees recovered | 337 | 307 | 87,732 | 494,570 |
| Backed streams | 39,016 | 39,016 | 0 | none found |

FIL per quarter, except the profit, which covers the life of the attack. On the same paid demand, backed streams receive
116 times what a fee-capped rule can pay.

A fee cap protects only if the fee is truly lost. "Same, fees recovered" shows the case where someone who pays themselves
gets the fee back for a small fixed cost and takes almost everything. Backed streams never count fees.

## 4. What exposure buys

![Exposure](4_exposure.png)

| Chance per quarter that a fake is exposed | Collateral per FIL paid each quarter | Support left after its cost |
|---|---|---|
| 3% | 38.5 FIL | 0% |
| 5% | 21.9 FIL | 41% |
| 10% | 9.5 FIL | 72% |
| 15% | 5.5 FIL | 82% |
| 25% | 2.4 FIL | 90% |
| 40% | 0.9 FIL | 94% |

At low detection rates the cost can exceed the grant. The simulation uses 0.181460759
FIL per FIL posted (5.5108 locked per grant FIL). The registry rounds down to
1,800 bps (5.5556 locked). These are conditional on timely decisions
during active and escrow periods.

### Operator cash flows

| Nominal APR | Steady support | One grant NPV | Principal delayed one more quarter |
|---|---|---|---|
| 5.5% | 90.2% | 74.2% | 67.0% |
| 10.0% | 82.1% | 54.1% | 41.6% |
| 20.0% | 64.2% | 12.5% | -10.3% |

For one FIL, deposit K = 1/0.18 now and discount at r = APR/4. Receive 0.2 at Q1 and 0.8 plus K at Q3.
Net present support is 0.2/(1+r) + (0.8+K)/(1+r)^3 − K. The sensitivity returns only K at Q4, as in the exit trace when the operator requests exit at Q1.
The steady approximation deducts one quarter of rent on K and two on 0.8. Rates are scenarios.
Both estimates exclude the opening burn (100 FIL floor, actual price at entry), gas, backer compensation and tax.

| Grant scenario | USD/FIL at setting | Gross FIL | Initial USD | Realized USD | Principal USD at setting |
|---|---|---|---|---|---|
| grant setting | 0.441021 | 9,069.86 | 4000.00 | 4000.00 | 26461.26 |
| grant setting | 0.220510 | 10,800.00 | 2381.51 | 2381.51 | 13230.60 |
| grant setting | 0.088204 | 10,800.00 | 952.60 | 952.60 | 5292.24 |
| mid quarter 50pct drop | 0.441021 | 9,069.86 | 4000.00 | 2400.00 | 26461.26 |

[Operator economics](operator_economics.csv) uses the registry with $8,000 settled, 60,000 FIL posted,
an 88,039 FIL pool and no competing claims. The last row fixes the FIL amount and converts 20% at the
original price and 80% at half price. Principal is valued separately from the grant to avoid counting
a market loss that also affects FIL held outside the program.

## 5. Three years at random

1,000 runs of 12 quarters after the Q5 check, during Q6. Each gate passes with 60% chance.

| Rule | Gross honest grants | Released to fakes | Gross grant per dollar settled | Mean FIL committed |
|---|---|---|---|---|
| Share of volume | 11.1% (0.9 to 48.0) | 74.8% (39.8 to 91.4) | $0.22 | 0 |
| Share of locked FIL | 20.7% (8.5 to 54.2) | 66.4% (35.0 to 82.4) | $0.40 | 2,976,093 |
| Fees x clients score | 41.3% (21.0 to 62.8) | 44.0% (18.8 to 66.2) | $0.73 | 0 |
| Capped at fees burned | 0.4% (0.1 to 0.8) | 0.0% (0.0 to 0.0) | $0.00 | 0 |
| Backed streams | 17.7% (9.6 to 28.9) | 0.0% (0.0 to 0.0) | $0.25 | 156,516 |

Shares show the median and 10th to 90th percentiles. [Market accounting](market.csv) separates assignment,
receipts, outstanding escrow, forfeiture and unused issuance. It follows releases for two more quarters,
including periods with zero budget. For backed streams, median forgone burn versus leaving the residual untouched
is 340,817 FIL and median remaining burn is 1,668,619 FIL.
Medians need not add. The zero leakage here follows from the modeled entry decision at the assumed rate.
It provides no independent evidence of that rate.

## 6. Where it breaks

![Wrong guess](5_wrong_guess.png)

| True exposure per quarter | Leaks when collateral is set for 15% | Leaks when it is set for 7.5% |
|---|---|---|
| 0% | 62% | 65% |
| 2% | 57% | 60% |
| 5% | 50% | 0% |
| 7.5% | 44% | 0% |
| 10% | 40% | 0% |
| 15% | 0% | 0% |

## 7. Blind pilot decision rule

**Illustrative power calculation.** Preregister the rubric and seal the blind allocation with a cryptographic
hash commitment before the first event, revealing seed, labels and exclusions only after judgments lock. The
unit is a scripted case, published with a complete replication kit so FilPGF, Solstice or community reviewers
can independently verify every ruling and trace. The endpoint is an upheld ruling within 30 simulated mainnet
days and before release. A flag alone does not count.

| Illustrative cases | Count | Two-sided exact 95% interval | 15% lower bound | FIL per grant FIL at lower limit |
|---|---|---|---|---|
| timely upheld | 3/60 | 1.04% to 13.92% | fail | 116.60 |
| timely upheld | 6/60 | 3.76% to 20.51% | fail | 30.11 |
| timely upheld | 9/60 | 7.10% to 26.57% | fail | 14.57 |
| timely upheld | 15/60 | 14.72% to 37.86% | fail | 5.66 |
| timely upheld | 16/60 | 16.07% to 39.66% | clear | 4.98 |
| timely upheld | 24/60 | 27.56% to 53.46% | clear | 2.04 |
| timely upheld | 36/60 | 46.54% to 72.44% | clear | 0.62 |
| one family | 4/15 | 7.79% to 55.10% | fail | 13.03 |
| honest wrongly upheld | 0/60 | 0.00% to 5.96% | n/a | n/a |

Under independent, exchangeable trials the first passing count is 16/60.
At a true 25% rate, the exact binomial probability of reaching it is 43.1%.
[Clopper-Pearson examples](blind_test.csv) cannot justify pooling correlated operators, families or judges.
Report active and post-exit cohorts separately, including missing cases, clusters and settlement-weighted outcomes.
Calibration compresses a quarter to 2,880 epochs (1 day).
Mainnet uses 262,974 epochs (91.31 days).

Preregister the maximum wrongful-ruling rate and deadline before unblinding. The 1% harm ceiling in the manifest
is an illustration. If either cohort lacks support for the 15% lower bound, the honest upper bound exceeds the
chosen limit, adjudication is unavailable or late, or operator economics fail, **abstain with 0% live allocation**.
Clearing all screens would qualify the assumption for review only.

## 8. Two small tables

Money an abusive stream still gets after the decision to stop it.

| Weight | Through an SWA write (7 days) | Through the share map (same message) |
|---|---|---|
| 0.5 points | 1,967 FIL ($868) | 0 |
| 1 points | 3,934 FIL ($1,735) | 0 |
| 2.5 points | 9,836 FIL ($4,338) | 0 |
| 5 points | 19,672 FIL ($8,676) | 0 |

Open stream money spent through Filecoin Pay would count toward the service gate if nothing excluded it.

| Service gate | Volume target | Share of one quarter of open stream money |
|---|---|---|
| 10% to 15% | $3,500 | 9% |
| 15% to 20% | $9,450 | 24% |
| 20% to 25% | $25,515 | 66% |
| 25% to 30% | $68,891 | 177% |
| 30% to 35% | $186,004 | 479% |
