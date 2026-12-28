"""Checks for calendar accounting, the frozen denominator and pilot decisions."""

import json
from decimal import Decimal
from math import comb

import numpy as np
import pytest

from backedstreams import payments, run
from backedstreams.economy import (
    MISSES,
    QUARTERS,
    Assumptions,
    Luck,
    capacity_atto,
    envelope_path,
    funded_lifetime,
    operator_economics,
    play,
    wind_down,
)
from backedstreams.f02 import DENOM, F02Error, WeightRecord
from backedstreams.registry import FIL, Params
from backedstreams.rules import Backed, World, catalogue
from backedstreams.schedule import (
    ACTIVATION,
    EPOCHS_PER_QUARTER,
    HOLD,
    W1_RECORD,
    gate_open,
    solstice_ledger,
)
from backedstreams.swa import SWA

REWARD = int(run.snapshot()["f02"]["late"]["this_epoch_reward"])


@pytest.fixture(scope="module")
def lifetime():
    return {(r["launch_check"], r["scenario"]): r for r in funded_lifetime(REWARD)}


def test_all_twenty_calendars_and_no_phantom_promotion(lifetime):
    assert len(lifetime) == 20
    for (q, name), row in lifetime.items():
        end_check = 9 + len(MISSES[name])
        assert row["first_eligible_epoch"] == ACTIVATION + q * EPOCHS_PER_QUARTER + 48_961
        assert row["funded_periods"] == end_check - q
        assert bool(row["step_hold_end_epoch"]) == (q not in MISSES[name])
        periods = [Decimal(row[f"period_{i}_fil"]) for i in range(1, QUARTERS + 1)]
        assert Decimal(row["total_capacity_fil"]) == sum(periods)
        passes = tuple(i not in MISSES[name] for i in range(2, q + QUARTERS + 1))
        assert envelope_path(passes, REWARD / FIL, launch=q) == pytest.approx(list(map(float, periods)), abs=1e-9)
        for k in (2, 4):
            expected = max(0, end_check - q - k)
            assert row[f"periods_after_{k}q"] == expected
            assert bool(row[f"qualified_epoch_{k}q"]) == (end_check - q >= k)
            assert row[f"positive_promoted_periods_{k}q"] == expected
            assert Decimal(row[f"capacity_after_{k}q_fil"]) == sum(periods[k:])
            own = Decimal(row[f"promoted_10pct_{k}q_fil"])
            pool = Decimal(row[f"pool_after_promotion_{k}q_fil"])
            assert pool == own + Decimal(row[f"remaining_host_{k}q_fil"])
            if expected:
                assert row[f"first_promoted_epoch_{k}q"] == row[f"qualified_epoch_{k}q"] + HOLD
                assert 0 < own < pool < sum(periods[k:])
                assert float(own) == pytest.approx(float(pool) / 10, rel=1e-8)
            else:
                assert row[f"first_promoted_epoch_{k}q"] == ""
                assert own == pool == 0


def test_q5_epoch_exact_reference_and_post_hold_amount(lifetime):
    base = lifetime[5, "all_pass"]
    assert base["first_eligible_utc"] == "2028-02-05T02:15:30Z"
    assert base["total_capacity_fil"] == "349932.353363459945123622"
    assert base["periods_after_4q"] == 0 and base["periods_after_2q"] == 2
    # Independently sum the last constant 2.5% interval, including its first
    # eligible epoch and excluding the terminal step at the opposite end.
    miss = lifetime[5, "q6_miss"]
    per_epoch = REWARD * (DENOM // 40) // DENOM
    assert Decimal(miss["capacity_after_4q_fil"]) * FIL == per_epoch * (EPOCHS_PER_QUARTER - 1)
    assert Decimal(miss["pool_after_promotion_4q_fil"]) * FIL == per_epoch * (EPOCHS_PER_QUARTER - HOLD - 1)


@pytest.mark.parametrize(
    "record",
    [
        WeightRecord(10**14, 1_000_000_001, 100, 10**14, 10**14 + 7_000_000_013),
        WeightRecord(10**15, -1_000_000_001, 100, 10**15 - 8_000_000_013, 10**15),
        WeightRecord.constant(DENOM // 3),
    ],
)
def test_per_epoch_integer_floors_and_clamp_crossings(record):
    expected = sum(record.at(e) * REWARD // DENOM for e in range(50, 350))
    assert capacity_atto(record, 50, 350, REWARD) == expected


def test_entire_q5_capacity_matches_an_independent_per_epoch_replay(lifetime):
    total = 0
    for q in range(5, 9):
        # All gates pass. Re-anchor the first record one epoch after the step.
        start = gate_open(q) + HOLD + int(q == 5)
        end = gate_open(q + 1) + HOLD
        service = (q + 1) * DENOM // 20
        first = (DENOM - W1_RECORD.at(start) - service) // 2
        top = min(DENOM // 20, (DENOM - W1_RECORD.floor - service) // 2)
        slope = -W1_RECORD.slope // 2
        total += sum(REWARD * min(top, first + slope * i) // DENOM for i in range(end - start))
    assert total == Decimal(lifetime[5, "all_pass"]["total_capacity_fil"]) * FIL


def test_exhaustion_returns_principal_and_does_not_strand_escrow_or_slots():
    first, stopped, closed, waiting, released, final = wind_down(REWARD)
    assert Decimal(first["new_grants_fil"]) > 0
    assert stopped["epoch"] == gate_open(9) + HOLD
    for row in (stopped, closed, waiting, released, final):
        assert row["open_weight"] == row["own_weight"] == 0
        assert row["service_weight"] == DENOM // 2
        assert Decimal(row["new_grants_fil"]) == 0
    assert closed["own_slot_live"] == 0 and Decimal(closed["slot_claim_fil"]) > 0
    assert Decimal(waiting["escrow_fil"]) == Decimal(stopped["escrow_fil"]) > 0
    assert Decimal(released["escrow_fil"]) == 0
    assert Decimal(released["released_fil"]) == Decimal(stopped["released_fil"]) + Decimal(stopped["escrow_fil"])
    assert released["epoch"] == stopped["epoch"] + 2 * EPOCHS_PER_QUARTER
    assert final["epoch"] == stopped["epoch"] + 3 * EPOCHS_PER_QUARTER
    assert final["hosted_rows"] == 0 and Decimal(final["principal_refund_fil"]) == 60_000


def test_terminal_gate_skips_registration_and_allows_late_slot_cleanup():
    swa = SWA(solstice_ledger())
    for q in range(2, 10):
        swa.quarterly_gate_check(True, gate_open(q))
        if q == 2:
            swa.register_open(gate_open(q) + 1)
        if q == 6:
            sid = swa.promote(DENOM // 5, 500, gate_open(q) + HOLD)
    late = gate_open(12)
    assert swa.promote(DENOM // 5, 501, late) == 0
    assert swa.next_id == sid + 1 and not swa.ledger.queue
    swa.demote(sid, late)
    swa.ledger.apply_due(late + HOLD)
    assert sid not in swa.ledger.streams and not swa.own and not swa.ledger.tombstones
    with pytest.raises(F02Error, match="10% to 25%"):
        swa.promote(DENOM // 4 + 1, 501, late + HOLD)


@pytest.mark.parametrize("funded_at", [0, QUARTERS - 1])
@pytest.mark.parametrize("exposed", [False, True])
def test_market_settles_tail_without_new_grants(funded_at, exposed):
    budgets = [0.0] * QUARTERS
    budgets[funded_at] = 100
    chances = np.zeros(QUARTERS, dtype=int)
    chances[funded_at] = 1
    draws = np.ones((QUARTERS + 2, 64))
    if exposed:
        draws[funded_at + 1, 0] = 0
    luck = Luck(tuple(budgets), [(funded_at, funded_at + 1, np.array([50]), 500)], chances, draws)
    rule = next(r for r in catalogue(Backed()) if r.name == "Backed streams")
    result = play(rule, luck, Assumptions(), World(0, 1, detection=0.01))
    assert result["honest_fil"] == result["honest_receipts_fil"] == 25
    assert result["honest_escrow_at_horizon_fil"] == (20 if funded_at else 0)
    assert result["leaked_fil"] == (5 if exposed else 25)
    assert result["forfeited_fil"] == (20 if exposed else 0)
    assert result["escrow_after_tail_fil"] == 0
    assert result["forgone_burn_fil"] + result["burn_fil"] == 100


def test_q1_projection_and_price_sensitivity():
    snap = run.snapshot()
    q1 = run.calibration_totals(snap)
    assert (q1["settlements"], q1["payers"], q1["settlement_micro"]) == (514, 2, 103_341_786_519)
    rows = operator_economics(q1, snap["filecoin_pay_q1_to_date"]["volume_usd"])
    assert [r["npv_fil"] for r in rows[:3]] == pytest.approx([0.74216834, 0.54133154, 0.12508848])
    assert rows[1]["npv_plus_1q_fil"] == pytest.approx(0.41550506)
    assert rows[1]["steady_support_fil"] == pytest.approx(0.82111111)
    assert [r["realized_usd"] for r in rows[3:7]] == ["4000.00", "2381.51", "952.60", "2400.00"]
    assert [round(r["grant_fil"], 2) for r in rows[3:6]] == [Decimal("9069.86"), 10_800, 10_800]
    assert rows[-1]["volume_usd"] == 103341.78
    assert round(rows[-1]["top_payer_pct"], 3) == 99.655
    assert rows[-1]["hypothetical_85pct_fees_usd"] == "439.20"


def test_payment_projection_deduplicates_and_respects_quarter_and_height():
    payment = {
        "transactionHash": "0xaaa",
        "logIndex": 1,
        "payer": "0xbbb",
        "epoch": ACTIVATION,
        "quarter": {"q": 1},
        "totalAmountBaseUnits": "321",
        "networkFeeBaseUnits": "1",
        "tokenSymbol": "axlUSDC",
        "tokenDecimals": 6,
        "tokenWhitelisted": True,
        "filecoinPayContractWhitelisted": True,
    }
    rows = [
        payment,
        payment,
        dict(payment, logIndex=2),
        dict(payment, epoch=ACTIVATION + 1),
        dict(payment, quarter={"q": 2}),
    ]
    out = payments.project(rows, ACTIVATION)
    assert len(out) == 2 and payments.summarize(out, ACTIVATION)["settlement_micro"] == 642
    with pytest.raises(ValueError, match="inconsistent"):
        payments.project([payment, dict(payment, totalAmountBaseUnits="888")], ACTIVATION)


def test_parameter_manifest_discloses_rounding_and_clocks():
    manifest = run.parameters(run.snapshot(), Backed(), Params())
    p = manifest["collateral"]
    assert p["simulation_coefficient_9dp"] == "0.181460759"
    assert round(p["simulation_fil_per_fil"], 4) == 5.5108
    assert p["registry_bps"] == 1_800 and round(p["registry_fil_per_fil"], 4) == 5.5556
    assert p["registry_coefficient"] < p["simulation_coefficient"]
    assert manifest["calendar"]["calibration_days_per_quarter"] == 1
    assert round(manifest["calendar"]["mainnet_days_per_quarter"], 2) == 91.31
    assert json.loads(json.dumps(manifest)) == json.loads((run.RESULTS / "parameters.json").read_text())


def test_exact_intervals_power_and_screen(monkeypatch):
    monkeypatch.setattr(run, "write", lambda name, rows: rows)
    rows = {(r["outcome"], r["count"]): r for r in run.blind_test()}
    expected = {
        ("timely_upheld", 15): (14.72, 37.86),
        ("timely_upheld", 16): (16.07, 39.66),
        ("one_family", 4): (7.79, 55.10),
        ("honest_wrongly_upheld", 0): (0, 5.96),
    }
    for key, interval in expected.items():
        r = rows[key]
        assert (round(100 * r["low"], 2), round(100 * r["high"], 2)) == interval
        assert r["live_allocation_pct"] == 0 and r["decision_from_this_row_alone"] == "abstain"
        n, k = r["trials"], r["count"]
        if k:
            p = r["low"]
            assert sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k, n + 1)) == pytest.approx(0.025)
        p = r["high"]
        assert sum(comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1)) == pytest.approx(0.025)
    assert not rows["timely_upheld", 15]["clears_15pct_lower_bound"]
    passing = rows["timely_upheld", 16]
    assert passing["clears_15pct_lower_bound"] and passing["first_clearing_count"] == 16
    assert passing["power_at_true_25pct"] == pytest.approx(0.43120272503563256)


def test_independent_cohorts_and_harm_screen_are_all_required():
    inputs = {
        "active_low": 0.16,
        "escrow_low": 0.15,
        "honest_high": 0.009,
        "harm_limit": 0.01,
        "adjudication_timely": True,
        "viable": True,
    }
    assert run.pilot_decision(**inputs) == "candidate_for_review"
    for key, value in (
        ("active_low", 0.14),
        ("escrow_low", None),
        ("honest_high", 0.0596),
        ("harm_limit", None),
        ("adjudication_timely", False),
        ("viable", False),
    ):
        assert run.pilot_decision(**{**inputs, key: value}) == "abstain"


def test_settlements_to_distinct_held_stream_and_tie_break():
    from backedstreams.economy import promotion_trace

    example = promotion_trace(REWARD)
    vaults = example["vaults_in_column_order"]
    selected = example["order"]
    assert [row["vault"] for row in selected] == vaults[:3]
    assert example["eligible_volume_micro_usd"][0] == 8_000 * 10**6
    for period in example["periods"]:
        assert period["normalized_shares_wad"][2] == period["normalized_shares_wad"][3]
    assert selected[0]["theta_wad"] == min(p["normalized_shares_wad"][0] for p in example["periods"])
    slot = example["first_registration"]
    assert slot["id"] == 101 and slot["vault"] == vaults[0]
    assert slot["record"]["t_start"] == slot["effective_epoch"] == slot["request_epoch"] + HOLD
    assert slot["first_gross_accrual_attofil"] == slot["record"]["v_start"] * REWARD // DENOM > 0


def test_selection_needs_consecutive_approved_quarters_and_respects_reserved_slots():
    from backedstreams.registry import Registry

    registry = Registry(solstice_ledger())
    a, b, c, d = [registry.open(i, 1) for i in range(4)]
    shares = {a: DENOM // 4, b: DENOM // 5, c: DENOM // 5, d: DENOM // 10}
    assert registry.promotion_order([shares] * 3, {}) == []
    assert registry.promotion_order([shares, {}, shares, shares], {}) == []
    assert registry.promotion_order([shares] * 4, {a: shares[a]}) == [(b, shares[b])]
    registry.hosted[b].frozen = True
    registry.ask_exit(c, 4)
    assert registry.promotion_order([shares] * 4, {a: shares[a]}) == [(d, shares[d])]
