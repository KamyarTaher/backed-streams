"""Recompute every number, table and chart: python -m backedstreams.run"""

from __future__ import annotations

import csv
import json
import os
import pathlib
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from math import comb, isclose

import numpy as np

from . import charts, payments, wire
from .report import write_report
from .attack import best_attack
from .economy import (
    APRS,
    LAUNCH,
    MISSES,
    OPERATOR_POOL_FIL,
    OPERATOR_PRINCIPAL_FIL,
    OPERATOR_VOLUME_USD,
    POOL_CAP,
    PRICE_MICRO,
    QUARTERS,
    RHO_BPS,
    SEED,
    Assumptions,
    envelope_path,
    funded_lifetime,
    operator_economics,
    promotion_trace,
    simulate,
    wind_down,
)
from .f02 import DENOM, _area
from .registry import FIL, Params
from .rules import Backed, Seen, World, catalogue, with_backing
from .schedule import (
    ACTIVATION,
    CALIBRATION_QUARTER,
    EPOCHS_PER_DAY,
    EPOCHS_PER_QUARTER,
    HOLD,
    POST_PERIOD,
    SCENARIOS,
    SECONDS_PER_EPOCH,
    VERIFICATION_WINDOW,
    W2_RECORD,
    gate_open,
    gate_target_usd,
    measured_quarter_start,
    solstice_ledger,
)
from .swa import OPEN, SWA, usable_budget
from .theory import exposure_range, honest_cost, payout_per_collateral

ROOT = pathlib.Path(__file__).resolve().parent.parent
RESULTS = ROOT / "results"
RATE = 0.025  # illustrative 10% annual cost
ASSUMED = 0.15  # chance per quarter that a fake stream is exposed
HONEST = [Seen(20_000, 12, 0.8, 100_000), Seen(10_000, 6, 0.8, 100_000), Seen(5_000, 3, 0.8, 100_000)]
RUNS = 1_000
SENSITIVITY_RUNS = 200
RECOVERY = 25.0  # FIL, assumed cost of getting a fee back in the sensitivity row


def snapshot() -> dict:
    return json.loads((ROOT / "calibration" / "mainnet_snapshot.json").read_text())


def write(name: str, rows: list[dict]) -> list[dict]:
    with open(RESULTS / f"{name}.csv", "w", newline="") as file:
        fields = list(dict.fromkeys(key for row in rows for key in row))
        out = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        out.writeheader()
        out.writerows(
            {
                k: (
                    round(float(v), 12 if name == "blind_test" else 6) if isinstance(v, (float, np.floating)) else v
                )
                for k, v in row.items()
            }
            for row in rows
        )
    return rows


# ---- 1. what the chain says today ------------------------------------------------------------


def live(snap: dict) -> dict:
    late, early = snap["f02"]["late"], snap["f02"]["early"]
    reward = int(late["this_epoch_reward"]) / FIL
    usd = snap["fil_usd"]
    pay = snap["filecoin_pay_q1_to_date"]
    per_quarter = reward * EPOCHS_PER_QUARTER
    service = int(late["total_explicit_minted"]) / FIL
    predicted = reward * _area(W2_RECORD, ACTIVATION, late["height"] + 1) / DENOM
    minted = int(late["total_minted_reward"]) - int(early["total_minted_reward"])
    explicit = int(late["total_explicit_minted"]) - int(early["total_explicit_minted"])
    span = late["height"] - early["height"]
    model = _area(W2_RECORD, early["height"] + 1, late["height"] + 1) / span / DENOM
    fees = pay["network_fees_usd"]
    return {
        "taken_at": snap["taken_at"],
        "fil_usd": usd,
        "reward_per_epoch_fil": reward,
        "one_point_per_quarter_fil": per_quarter / 100,
        "one_point_per_quarter_usd": per_quarter / 100 * usd,
        "service_accrued_fil": service,
        "service_predicted_fil": predicted,
        "service_gap_pct": 100 * (predicted / service - 1),
        "w2_observed": explicit / minted,
        "w2_model": model,
        "volume_usd": pay["volume_usd"],
        "fees_usd": fees,
        "fee_capped_payout_usd": 0.85 * fees,
        "fee_capped_payout_points": 100 * 0.85 * fees / usd / (reward * (late["height"] + 1 - ACTIVATION)),
        "service_usd_per_dollar_settled": service * usd / pay["volume_usd"],
        "volume_needed_for_one_point_usd": per_quarter / 100 * usd / (0.85 * 0.005),
        "payers": pay["payers"],
    }


# ---- 2. room for new streams -----------------------------------------------------------------


def room() -> list[dict]:
    rows = []
    for scenario, passes in SCENARIOS.items():
        for policy in ("ride", "reserve"):
            for row in usable_budget(passes, 12, policy):
                rows.append({"gates": scenario, "policy": policy, **row})
    return write("room", rows)


# ---- 3. the best attack on each rule -----------------------------------------------------------


def attacks(baseline: World, design: Backed) -> list[dict]:
    """Every rule against an attacker who loses the full fee on fake volume, which is the kindest
    assumption for rules built on fees. The fee cap is then tested again with the fee recovered."""
    cases = [(rule, rule.name, baseline) for rule in catalogue(design)]
    capped = next(rule for rule in catalogue(design) if rule.name == "Capped at fees burned")
    cases.insert(-1, (capped, "Same, fees recovered", replace(baseline, recovery_fil=RECOVERY)))
    rows = []
    for rule, name, world in cases:
        honest = with_backing(HONEST, design, world) if isinstance(rule.pay, Backed) else HONEST
        before = sum(rule.pay(honest, world))
        hit = best_attack(rule, honest, world)
        rows.append(
            {
                "rule": name,
                "budget_fil": world.budget_fil,
                "honest_alone_fil": before,
                "honest_under_attack_fil": hit.honest_per_quarter,
                "taken_fil": hit.taken_per_quarter,
                "burned_fil": world.budget_fil - hit.honest_per_quarter - hit.taken_per_quarter,
                "expected_profit_fil": hit.profit,
                "fake_streams": hit.streams,
                "fake_volume_usd_each": hit.volume_usd,
                "fil_locked_each": hit.fil_used,
            }
        )
    return write("attacks", rows)


# ---- 4. what exposure buys -------------------------------------------------------------------


def dial() -> list[dict]:
    rows = []
    for h in np.arange(0.01, 0.501, 0.005):
        lam = payout_per_collateral(float(h))
        cost = honest_cost(float(h), RATE)
        rows.append(
            {
                "exposure": float(h),
                "collateral_per_fil_paid": 1 / lam,
                "cost": cost,
                "reaches_service": max(0.0, 1 - cost),
            }
        )
    return write("dial", rows)


# ---- 5. three years, many runs -----------------------------------------------------------------


def market(reward: float, usd: float) -> list[dict]:
    rows = []
    for name, d in simulate(RUNS, reward, usd, ASSUMED).items():
        rows.append(
            {
                "rule": name,
                **{
                    f"{key}_{tag}": np.percentile(d[key], q)
                    for key in ("honest", "leaked")
                    for tag, q in (("p10", 10), ("median", 50), ("p90", 90))
                },
                "honest_fil_median": np.median(d["honest_fil"]),
                "leaked_fil_median": np.median(d["leaked_fil"]),
                **{
                    f"{key}_median": np.median(d[key])
                    for key in (
                        "budget_fil",
                        "honest_receipts_at_horizon_fil",
                        "honest_escrow_at_horizon_fil",
                        "honest_receipts_fil",
                        "fake_grants_fil",
                        "fake_receipts_at_horizon_fil",
                        "fake_escrow_at_horizon_fil",
                        "escrow_after_tail_fil",
                        "unused_fil",
                        "forfeited_fil",
                        "burn_fil",
                        "forgone_burn_fil",
                    )
                },
                "fil_committed_median": np.median(d["locked_fil"]),
                "support_per_dollar_median": np.median(d["per_dollar"]),
            }
        )
    return write("market", rows)


def wrong_guess(reward: float, usd: float) -> list[dict]:
    """Collateral is set for one chance of exposure. The truth is another."""
    rows = []
    for assumed in (ASSUMED, ASSUMED / 2):
        design = Backed(assumed_detection=assumed)
        for true in [x / 100 for x in range(21)] + [0.075]:
            d = simulate(SENSITIVITY_RUNS, reward, usd, true, design, only="Backed streams")["Backed streams"]
            rows.append(
                {
                    "assumed": assumed,
                    "true": true,
                    **{
                        f"leaked_{t}": np.percentile(d["leaked"], q)
                        for t, q in (("p10", 10), ("median", 50), ("p90", 90))
                    },
                    "honest_median": np.median(d["honest"]),
                }
            )
    return write("wrong_guess", rows)


# ---- 6. two small tables ------------------------------------------------------------------------


def stopping(reward: float, usd: float) -> list[dict]:
    """FIL an abusive stream still receives after the decision to stop it."""
    rows = []
    for points in (0.5, 1.0, 2.5, 5.0):
        week = reward * HOLD * points / 100
        rows.append(
            {
                "weight_points": points,
                "by_swa_write_fil": week,
                "by_swa_write_usd": week * usd,
                "by_share_map_fil": 0.0,
            }
        )
    return write("stopping", rows)


def laundering(reward: float, usd: float) -> list[dict]:
    """Open stream money sent through Filecoin Pay would count toward the service gate."""
    quarter = envelope_path(tuple([True] * 17), reward)[0] * usd
    return write(
        "laundering",
        [
            {
                "gate": f"{10 + 5 * s}% to {15 + 5 * s}%",
                "target_usd": gate_target_usd(s),
                "share_of_one_quarter": gate_target_usd(s) / quarter,
            }
            for s in range(8)
        ],
    )


ILLUSTRATIVE_N = 60
TRUE_RATE = 0.25
ILLUSTRATIVE_HARM_LIMIT = 0.01  # research example, not a governance choice


def pilot_decision(
    active_low: float | None,
    escrow_low: float | None,
    honest_high: float | None,
    *,
    harm_limit: float | None,
    adjudication_timely: bool,
    viable: bool,
) -> str:
    """A screen for further review only. No pilot outcome authorizes an allocation."""
    adequate = (
        active_low is not None
        and active_low >= ASSUMED
        and escrow_low is not None
        and escrow_low >= ASSUMED
        and honest_high is not None
        and harm_limit is not None
        and honest_high <= harm_limit
        and adjudication_timely
        and viable
    )
    return "candidate_for_review" if adequate else "abstain"


def blind_test() -> list[dict]:
    """Illustrative exact power only. A cryptographic hash commitment seals actual assignments."""
    n = ILLUSTRATIVE_N
    cutoff = next(k for k in range(n + 1) if exposure_range(k, n)[0] >= ASSUMED)
    power = sum(comb(n, k) * TRUE_RATE**k * (1 - TRUE_RATE) ** (n - k) for k in range(cutoff, n + 1))
    examples = [("timely_upheld", k, n) for k in (3, 6, 9, 15, cutoff, 24, 36)]
    examples.extend([("one_family", 4, 15), ("honest_wrongly_upheld", 0, n)])
    rows = []
    for outcome, count, trials in examples:
        low, high = exposure_range(count, trials)
        honest = outcome == "honest_wrongly_upheld"
        crosses = low >= ASSUMED
        decision = pilot_decision(
            None if honest else low,
            None,
            high if honest else None,
            harm_limit=ILLUSTRATIVE_HARM_LIMIT,
            adjudication_timely=False,
            viable=False,
        )
        rows.append(
            {
                "design": "illustrative power calculation",
                "allocation": "hash-committed blind split sealed before events",
                "outcome": outcome,
                "count": count,
                "trials": trials,
                "rate": count / trials,
                "interval": "two-sided 95% Clopper-Pearson",
                "low": low,
                "high": high,
                "clears_15pct_lower_bound": "" if honest else crosses,
                "first_clearing_count": cutoff if outcome == "timely_upheld" else "",
                "power_at_true_25pct": power if outcome == "timely_upheld" else "",
                "collateral_per_fil_paid": "" if honest else 1 / payout_per_collateral(low),
                "reaches_service": "" if honest else max(0.0, 1 - honest_cost(low, RATE)),
                "decision_from_this_row_alone": decision,
                "live_allocation_pct": 0,
                "calibration_epochs": CALIBRATION_QUARTER,
                "mainnet_epochs": EPOCHS_PER_QUARTER,
            }
        )
    return write("blind_test", rows)


def calibration_totals(snap: dict) -> dict:
    rows = payments.load(ROOT / "calibration" / "q1_counted.csv")
    q1 = payments.summarize(rows, snap["f02"]["late"]["height"])
    reported = snap["filecoin_pay_q1_to_date"]
    if (
        q1["settlements"] != reported["settlements"]
        or q1["payers"] != reported["payers"]
        or not isclose(q1["largest_payer_share"], reported["largest_payer_share"], abs_tol=1e-12)
        or q1["network_fee_micro"] != round(reported["network_fees_usd"] * payments.MICRO)
        or q1["settlement_micro"] // 10_000 != round(reported["volume_usd"] * 100)
    ):
        raise ValueError("Q1 receipts and calibration snapshot disagree")
    return q1


def parameters(snap: dict, design: Backed, registry: Params) -> dict:
    coefficient = design.lam
    limit = registry.payout_per_collateral_bps / 10_000
    if not 0 < limit <= coefficient:
        raise ValueError("registry coefficient exceeds the simulation bound")
    return {
        "snapshot_utc": snap["taken_at"],
        "solstice_revision": wire.SOLSTICE,
        "calibration_input": "calibration/q1_counted.csv",
        "payment_projection": "Quarter 1, axlUSDC, transaction/log deduplication, local ordinals for transactions and payers.",
        "payment_window": {
            "quarter": 1,
            "exclude_after_epoch": snap["f02"]["late"]["height"],
            "asset": "axlUSDC",
            "usd_per_token": 1,
            "nominal_fee_benchmark": 0.85,
        },
        "reward_attofil_per_epoch": snap["f02"]["late"]["this_epoch_reward"],
        "calendar": {
            "activation": ACTIVATION,
            "seconds_per_epoch": SECONDS_PER_EPOCH,
            "mainnet_epochs_per_quarter": EPOCHS_PER_QUARTER,
            "calibration_epochs_per_quarter": CALIBRATION_QUARTER,
            "mainnet_days_per_quarter": EPOCHS_PER_QUARTER / EPOCHS_PER_DAY,
            "calibration_days_per_quarter": CALIBRATION_QUARTER / EPOCHS_PER_DAY,
            "post": POST_PERIOD,
            "verification": VERIFICATION_WINDOW,
            "hold": HOLD,
        },
        "capacity": {
            "launch_check": LAUNCH,
            "launch_checks": list(range(2, 7)),
            "misses": MISSES,
            "periods": QUARTERS,
            "rho_bps": RHO_BPS,
            "cap_wad": POOL_CAP,
            "denominator": DENOM,
            "qualification_periods": [4, 2],
            "promoted_share_bps": 1000,
            "timing": "Earliest registration at check + 1. Full periods from hold expiry. A second hold follows qualification.",
        },
        "market": {
            "runs": RUNS,
            "seed": SEED,
            "sensitivity_runs": SENSITIVITY_RUNS,
            "assumptions": asdict(Assumptions()),
            "quarterly_cost": RATE,
            "recovery_fil": RECOVERY,
            "design": asdict(design),
        },
        "collateral": {
            "simulation_coefficient": coefficient,
            "simulation_coefficient_9dp": f"{coefficient:.9f}",
            "simulation_fil_per_fil": 1 / coefficient,
            "registry_bps": registry.payout_per_collateral_bps,
            "registry_coefficient": limit,
            "registry_fil_per_fil": 1 / limit,
            "rounding": "Conservative reduction to 1800 bps. The market uses the full coefficient, operator cash flows use the registry.",
        },
        "registry": asdict(registry),
        "operator": {
            "apr": APRS,
            "quarterly_discount": "APR / 4",
            "price_micro_usd": PRICE_MICRO,
            "pool_fil": OPERATOR_POOL_FIL,
            "principal_fil": OPERATOR_PRINCIPAL_FIL,
            "settled_usd": OPERATOR_VOLUME_USD,
            "opening_floor_fil": registry.opening_burn // FIL,
            "drop_after_upfront": 0.5,
            "exclusions": ["opening burn", "gas", "tax", "backer compensation"],
        },
        "pilot": {
            "design": "illustrative power calculation",
            "illustrative_trials": ILLUSTRATIVE_N,
            "illustrative_true_rate": TRUE_RATE,
            "candidate_lower_bound": ASSUMED,
            "illustrative_wrongful_upper_limit": ILLUSTRATIVE_HARM_LIMIT,
            "interval": "two-sided 95% Clopper-Pearson",
            "primary_endpoint": "upheld before release and within 30 simulated mainnet days",
            "assignment": "Cryptographic hash commitment seals the blind allocation before events and reveals seed, labels and exclusions after decisions lock.",
            "abstain": "0% live allocation if either active or escrow evidence is inconclusive, harm exceeds its predeclared limit, decisions are late or economics fail.",
            "live_allocation_pct": 0,
        },
    }


MISSED = 6  # the quarter whose volume misses its gate in the timeline


def timeline() -> dict[str, np.ndarray]:
    """Weights day by day on the exact ledger. Every gate passes but one."""
    passes = {q: q != MISSED for q in range(2, 12)}
    swa = SWA(solstice_ledger(), rho_bps=RHO_BPS, cap=POOL_CAP)

    epochs = np.arange(measured_quarter_start(1), measured_quarter_start(12), EPOCHS_PER_DAY // 2)
    out = {name: [] for name in ("consensus", "service", "open", "burned")}
    for epoch in epochs:
        epoch = int(epoch)
        while swa.steps < 8 and epoch >= gate_open(swa.last_checked + 1):
            swa.quarterly_gate_check(passes.get(swa.last_checked + 1, False), epoch)
            if swa.last_checked == 4:
                swa.register_open(epoch)
        swa.ledger.apply_due(epoch)
        w = swa.ledger.weights(epoch)
        for name, value in zip(out, (w[1], w[2], w.get(OPEN, 0), DENOM - sum(w.values()))):
            out[name].append(value / DENOM)
    return {"quarter": 1 + (epochs - ACTIVATION) / EPOCHS_PER_QUARTER, **{k: np.array(v) for k, v in out.items()}}


def main() -> None:
    began = time.time()
    RESULTS.mkdir(exist_ok=True)
    snap = snapshot()
    now = live(snap)
    q1 = calibration_totals(snap)
    reward_atto = int(snap["f02"]["late"]["this_epoch_reward"])
    reward, usd = now["reward_per_epoch_fil"], now["fil_usd"]
    design = Backed(assumed_detection=ASSUMED)
    world = World(envelope_path(tuple([True] * 17), reward)[0], usd, detection=ASSUMED, capital_rate=RATE)

    jobs = {
        "room": (room,),
        "attacks": (attacks, world, design),
        "market": (market, reward, usd),
        "wrong_guess": (wrong_guess, reward, usd),
        "timeline": (timeline,),
        "dial": (dial,),
        "stopping": (stopping, reward, usd),
        "laundering": (laundering, reward, usd),
        "blind_test": (blind_test,),
    }
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        futures = {name: pool.submit(*job) for name, job in jobs.items()}
        tables = {"live": now, **{name: future.result() for name, future in futures.items()}}
    registry = Params()
    tables["funded_lifetime"] = write("funded_lifetime", funded_lifetime(reward_atto))
    tables["operator_economics"] = write("operator_economics", operator_economics(q1, now["volume_usd"], registry))
    tables["wind_down"] = write("wind_down", wind_down(reward_atto))
    tables["parameters"] = parameters(snap, design, registry)
    tables["wire_conformance"] = wire.fixture(snap)
    tables["promotion_trace"] = promotion_trace(reward_atto)
    for name in ("live", "parameters", "wire_conformance", "promotion_trace"):
        (RESULTS / f"{name}.json").write_text(json.dumps(tables[name], indent=2, allow_nan=False) + "\n")
    charts.draw_all(tables, tables.pop("timeline"), RESULTS)
    write_report(tables, RESULTS / "RESULTS.md", Assumptions(), RUNS, LAUNCH, QUARTERS)
    print(f"results/ rebuilt in {time.time() - began:.0f} s")


if __name__ == "__main__":
    main()
