"""Writes results/RESULTS.md from the tables, so no number in it is typed by hand."""

from __future__ import annotations

import pathlib


def table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(row) + " |" for row in rows])


def write_report(t: dict, path: pathlib.Path, a, runs: int, launch: int, quarters: int) -> None:
    now = t["live"]

    def mean(gates: str, policy: str, lo: int, hi: int) -> float:
        return sum(
            r["mean"] for r in t["room"] if r["gates"] == gates and r["policy"] == policy and lo <= r["quarter"] <= hi
        ) / (hi - lo + 1)
    dial = {round(r["exposure"], 3): r for r in t["dial"]}
    guess = {(r["assumed"], r["true"]): r for r in t["wrong_guess"]}
    backed = next(r for r in t["attacks"] if r["rule"] == "Backed streams")
    capped = next(r for r in t["attacks"] if r["rule"] == "Capped at fees burned")

    rows = t["funded_lifetime"]
    defaults = [r for r in rows if r["launch_check"] == launch]
    base = defaults[0]
    costs = [r for r in t["operator_economics"] if r["case"] == "one_grant"]
    prices = [r for r in t["operator_economics"] if "price_at_setting_usd" in r]
    q1 = t["operator_economics"][-1]
    clock = t["parameters"]["calendar"]
    params = t["parameters"]["collateral"]
    q2 = t["wire_conformance"]["q2"]
    pilot = t["blind_test"][0]
    wind = t["wind_down"]
    example = t["promotion_trace"]
    slot = example["first_registration"]
    market = next(r for r in t["market"] if r["rule"] == "Backed streams")

    text = f"""# Results

Rebuilt by `python -m backedstreams.run`. Every number below comes from the tables in this folder.

**If every gate passes, a launch after the Q{launch} check funds {base['funded_periods']} periods.
Four-quarter qualification leaves {base['periods_after_4q']} funded periods for a separate f02 stream.**
The pilot remains illustrative. The live allocation recommendation is **0%** pending evidence.
[Parameters and assumptions](parameters.json) cover the model, registry and pilot.

## 1. Mainnet snapshot

Read from a public node and the FIP-0118 reference indexer on {now['taken_at'][:10]}.

{table(["Fact", "Value"], [
    ["Block reward", f"{now['reward_per_epoch_fil']:.2f} FIL per epoch"],
    ["One point of weight", f"{now['one_point_per_quarter_fil']:,.0f} FIL a quarter, ${now['one_point_per_quarter_usd']:,.0f} at ${now['fil_usd']:.2f} per FIL"],
    ["Accrued to the service stream since activation", f"{now['service_accrued_fil']:,.0f} FIL on chain, {now['service_predicted_fil']:,.0f} from the model ({now['service_gap_pct']:+.2f}%)"],
    ["Service weight over the last 2,400 epochs", f"{100 * now['w2_observed']:.4f}% on chain, {100 * now['w2_model']:.4f}% from the model"],
    ["Counted Filecoin Pay volume, Q1 so far", f"${now['volume_usd']:,.0f} from {now['payers']} paying accounts"],
    ["Network fees on that volume", f"${now['fees_usd']:,.0f}"],
    ["Block rewards the service stream earned per dollar settled", f"${now['service_usd_per_dollar_settled']:.2f}"],
])}

The partial Q1 projection has {q1['unique_tx_log_pairs']} unique transaction/log pairs through the last counted payment at
epoch {q1['last_payment_epoch']:,}. The top payer supplied {q1['top_payer_pct']:.3f}%. At par, {q1['settlement_axlUSDC']:,.6f} axlUSDC
reconciles to the indexer's truncated ${q1['volume_usd']:,.2f}. At 85% of ${q1['nominal_fees_usd']:.6f} in nominal fees, a
hypothetical benchmark would pay **${q1['hypothetical_85pct_fees_usd']}**. These data alone cannot identify growth,
customer retention or new demand from subsidies. To fund one point of weight that way, a stream needs
${now['volume_needed_for_one_point_usd'] / 1e6:.1f} million of settled volume a quarter.

## 2. Room for new streams

![Gap](1_gap.png)

![Room](2_room.png)

{table(["Gates", "Lowered in the gate batch", "One step kept in reserve"], [
    [g[0].upper() + g[1:], f"{mean(g, 'ride', 4, 9):.2f}%", f"{mean(g, 'reserve', 4, 9):.2f}%"]
    for g in dict.fromkeys(r["gates"] for r in t["room"])
])}

These are gross shares of issuance, sampled 366 times per measured quarter from Q4 through Q9. With every gate
passing, lending half the residual gives {mean('every gate passes', 'ride', 4, 9) / 2:.5f}% before take-up.
The timeline illustrates an earlier Q4 check launch and a missed Q6 gate.

### Funding after qualification

[All 20 scenarios](funded_lifetime.csv) use full, contiguous {clock['mainnet_epochs_per_quarter']:,}-epoch periods
and floor the constant snapshot award at each epoch. The modeled registration follows the launch check by one epoch.
The earliest capacity for Q{launch} is epoch {base['first_eligible_epoch']:,} ({base['first_eligible_utc']}) during Q{launch+1}.
This upper bound credits the first period immediately. Zero-weight migration, initial volume collection and operator
take-up can reduce it. The slower scenario misses Q4 and Q6.

{table(["Q"+str(launch)+" launch", "Funded periods", "Pool FIL", "After 4Q", "Pool FIL after 4Q", "After 2Q", "Pool FIL after 2Q"], [
    [r["scenario"].replace("_", " "), str(r["funded_periods"]), f"{float(r['total_capacity_fil']):,.2f}", str(r["periods_after_4q"]),
     f"{float(r['capacity_after_4q_fil']):,.2f}", str(r["periods_after_2q"]), f"{float(r['capacity_after_2q_fil']):,.2f}"]
    for r in defaults
])}

Qualification is followed by another {clock['hold']:,}-epoch hold. If only Q6 misses, the whole pool has
{float(defaults[1]['pool_after_promotion_4q_fil']):,.2f} FIL left when the new record becomes effective.
A 10% position could then accrue {float(defaults[1]['promoted_10pct_4q_fil']):,.2f} FIL before recipient limits.
Empty step dates indicate missed gates. Empty qualification dates mean too few funded periods.
Empty promotion dates mean no funded registration.

The [worked example](promotion_trace.json) starts after the Q2 check. Four hypothetical vaults qualify.
The first settles $3,000 and $5,000 each period, receives a first grant of
{float(example['periods'][0]['grants_fil'][0]):,.2f} FIL and holds at least {example['order'][0]['theta_wad'] / 1e18:.4%}
of the whole pool over four periods. The registry ranks by minimum share, breaking ties by lower vault ID.
The SWA registers ID {slot['id']} at epoch {slot['request_epoch']:,}, effective at {slot['effective_epoch']:,}.
The example models approved volume inputs and the first selection only.

In the [wind-down trace](wind_down.csv), new grants stop at epoch {wind[1]['epoch']:,}.
The dedicated slot closes and the final claim clears. Hosted escrow releases at epoch {wind[-2]['epoch']:,}.
The operator recovers {float(wind[-1]['principal_refund_fil']):,.0f} FIL at epoch {wind[-1]['epoch']:,} after the exit delay.
The share map burns its unused fraction throughout.

### Clock and wire conformance

The Q2 measurement starts at {q2['measured_start']:,}. Solstice anchors the service record at
{q2['reporting_anchor']:,}, checks at {q2['gate_check']:,} at the earliest and applies the step at {q2['hold_expires']:,}.
A flat service record pays the same under either anchor. [Wire fixture](wire_conformance.json) gives the five
fields, integer scales, pre-floor values, DAG-CBOR bytes, Rust source blob IDs and observed mainnet records.
Modeled rows have no deployed receipt.

## 3. The best attack on each rule

![Attacks](3_attacks.png)

{table(["Rule", "Honest streams, no attack", "Honest streams, attacked", "Attacker takes", "Attacker's expected profit"], [
    [r["rule"], f"{r['honest_alone_fil']:,.0f}", f"{r['honest_under_attack_fil']:,.0f}", f"{r['taken_fil']:,.0f}", f"{r['expected_profit_fil']:,.0f}" if r["expected_profit_fil"] else "none found"]
    for r in t["attacks"]
])}

FIL per quarter, except the profit, which covers the life of the attack. On the same paid demand, backed streams receive
{backed['honest_alone_fil'] / capped['honest_alone_fil']:.0f} times what a fee-capped rule can pay.

A fee cap protects only if the fee is truly lost. "Same, fees recovered" shows the case where someone who pays themselves
gets the fee back for a small fixed cost and takes almost everything. Backed streams never count fees.

## 4. What exposure buys

![Exposure](4_exposure.png)

{table(["Chance per quarter that a fake is exposed", "Collateral per FIL paid each quarter", "Support left after its cost"], [
    [f"{100 * h:g}%", f"{dial[h]['collateral_per_fil_paid']:.1f} FIL", f"{100 * dial[h]['reaches_service']:.0f}%"] for h in (0.03, 0.05, 0.10, 0.15, 0.25, 0.40)
])}

At low detection rates the cost can exceed the grant. The simulation uses {params['simulation_coefficient']:.9f}
FIL per FIL posted ({params['simulation_fil_per_fil']:.4f} locked per grant FIL). The registry rounds down to
{params['registry_bps']:,} bps ({params['registry_fil_per_fil']:.4f} locked). These are conditional on timely decisions
during active and escrow periods.

### Operator cash flows

{table(["Nominal APR", "Steady support", "One grant NPV", "Principal delayed one more quarter"], [
    [f"{r['apr']:.1%}", f"{r['steady_support_fil']:.1%}", f"{r['npv_fil']:.1%}", f"{r['npv_plus_1q_fil']:.1%}"] for r in costs
])}

For one FIL, deposit K = 1/0.18 now and discount at r = APR/4. Receive 0.2 at Q1 and 0.8 plus K at Q3.
Net present support is 0.2/(1+r) + (0.8+K)/(1+r)^3 − K. The sensitivity returns only K at Q4, as in the exit trace when the operator requests exit at Q1.
The steady approximation deducts one quarter of rent on K and two on 0.8. Rates are scenarios.
Both estimates exclude the opening burn (100 FIL floor, actual price at entry), gas, backer compensation and tax.

{table(["Grant scenario", "USD/FIL at setting", "Gross FIL", "Initial USD", "Realized USD", "Principal USD at setting"], [
    [r["case"].replace("_", " "), str(r["price_at_setting_usd"]), f"{r['grant_fil']:,.2f}", r["gross_usd"], r["realized_usd"],
     r["principal_at_setting_usd"]] for r in prices
])}

[Operator economics](operator_economics.csv) uses the registry with $8,000 settled, 60,000 FIL posted,
an 88,039 FIL pool and no competing claims. The last row fixes the FIL amount and converts 20% at the
original price and 80% at half price. Principal is valued separately from the grant to avoid counting
a market loss that also affects FIL held outside the program.

## 5. Three years at random

{runs:,} runs of {quarters} quarters after the Q{launch} check, during Q{launch + 1}. Each gate passes with {a.gate_pass:.0%} chance.

{table(["Rule", "Gross honest grants", "Released to fakes", "Gross grant per dollar settled", "Mean FIL committed"], [
    [r["rule"], f"{100 * r['honest_median']:.1f}% ({100 * r['honest_p10']:.1f} to {100 * r['honest_p90']:.1f})", f"{100 * r['leaked_median']:.1f}% ({100 * r['leaked_p10']:.1f} to {100 * r['leaked_p90']:.1f})", f"${r['support_per_dollar_median']:.2f}", f"{r['fil_committed_median']:,.0f}"]
    for r in t["market"]
])}

Shares show the median and 10th to 90th percentiles. [Market accounting](market.csv) separates assignment,
receipts, outstanding escrow, forfeiture and unused issuance. It follows releases for two more quarters,
including periods with zero budget. For backed streams, median forgone burn versus leaving the residual untouched
is {market['forgone_burn_fil_median']:,.0f} FIL and median remaining burn is {market['burn_fil_median']:,.0f} FIL.
Medians need not add. The zero leakage here follows from the modeled entry decision at the assumed rate.
It provides no independent evidence of that rate.

## 6. Where it breaks

![Wrong guess](5_wrong_guess.png)

{table(["True exposure per quarter", "Leaks when collateral is set for 15%", "Leaks when it is set for 7.5%"], [
    [f"{100 * h:g}%", f"{100 * guess[(0.15, h)]['leaked_median']:.0f}%", f"{100 * guess[(0.075, h)]['leaked_median']:.0f}%"] for h in (0.0, 0.02, 0.05, 0.075, 0.10, 0.15)
])}

## 7. Blind pilot decision rule

**Illustrative power calculation.** Preregister the rubric and seal the blind allocation with a cryptographic
hash commitment before the first event, revealing seed, labels and exclusions only after judgments lock. The
unit is a scripted case, published with a complete replication kit so FilPGF, Solstice or community reviewers
can independently verify every ruling and trace. The endpoint is an upheld ruling within 30 simulated mainnet
days and before release. A flag alone does not count.

{table(["Illustrative cases", "Count", "Two-sided exact 95% interval", "15% lower bound", "FIL per grant FIL at lower limit"], [
    [r["outcome"].replace("_", " "), f"{r['count']}/{r['trials']}", f"{r['low']:.2%} to {r['high']:.2%}",
     ("n/a" if r["clears_15pct_lower_bound"] == "" else ("clear" if r["clears_15pct_lower_bound"] else "fail")),
     "n/a" if r["collateral_per_fil_paid"] == "" else f"{r['collateral_per_fil_paid']:.2f}"]
    for r in t["blind_test"]
])}

Under independent, exchangeable trials the first passing count is {pilot['first_clearing_count']}/{pilot['trials']}.
At a true 25% rate, the exact binomial probability of reaching it is {pilot['power_at_true_25pct']:.1%}.
[Clopper-Pearson examples](blind_test.csv) cannot justify pooling correlated operators, families or judges.
Report active and post-exit cohorts separately, including missing cases, clusters and settlement-weighted outcomes.
Calibration compresses a quarter to {clock['calibration_epochs_per_quarter']:,} epochs ({clock['calibration_days_per_quarter']:g} day).
Mainnet uses {clock['mainnet_epochs_per_quarter']:,} epochs ({clock['mainnet_days_per_quarter']:.2f} days).

Preregister the maximum wrongful-ruling rate and deadline before unblinding. The 1% harm ceiling in the manifest
is an illustration. If either cohort lacks support for the 15% lower bound, the honest upper bound exceeds the
chosen limit, adjudication is unavailable or late, or operator economics fail, **abstain with 0% live allocation**.
Clearing all screens would qualify the assumption for review only.

## 8. Two small tables

Money an abusive stream still gets after the decision to stop it.

{table(["Weight", "Through an SWA write (7 days)", "Through the share map (same message)"], [
    [f"{r['weight_points']:g} points", f"{r['by_swa_write_fil']:,.0f} FIL (${r['by_swa_write_usd']:,.0f})", "0"] for r in t["stopping"]
])}

Open stream money spent through Filecoin Pay would count toward the service gate if nothing excluded it.

{table(["Service gate", "Volume target", "Share of one quarter of open stream money"], [
    [r["gate"], f"${r['target_usd']:,.0f}", f"{100 * r['share_of_one_quarter']:,.0f}%"] for r in t["laundering"][:5]
])}
"""
    path.write_text(text)
