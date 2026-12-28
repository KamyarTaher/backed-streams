"""The collateral rule: no fake stream can expect a profit, and nothing smaller would do."""

import random

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backedstreams.attack import best_attack
from backedstreams.rules import Backed, Seen, World, catalogue, composite_score, volume_share, with_backing
from backedstreams.theory import (
    exposure_range,
    fake_profit,
    honest_cost,
    payout_per_collateral,
    payout_per_collateral_dormant_safe,
    release_value,
    split_gain,
)

HONEST = [Seen(20_000, 12, 0.8, 100_000), Seen(10_000, 6, 0.8, 100_000), Seen(5_000, 3, 0.8, 100_000)]
WORLD = World(budget_fil=88_000, usd_per_fil=0.441)


rates = st.floats(0.01, 0.9)
delays = st.integers(0, 6)
shares = st.floats(0.0, 1.0)


@settings(max_examples=400, deadline=None)
@given(
    h=rates,
    delay=delays,
    upfront=shares,
    bounty=st.floats(0.0, 0.6),
    payouts=st.lists(st.floats(0.0, 1e6), min_size=1, max_size=30),
)
def test_no_sequence_of_payouts_beats_the_rule(h, delay, upfront, bounty, payouts):
    lam = payout_per_collateral(h, delay, upfront, bounty)
    profit = fake_profit(payouts, [a / lam for a in payouts], h, delay, upfront, bounty)
    assert profit <= 1e-6 * (1 + sum(payouts))


@settings(max_examples=200, deadline=None)
@given(h=st.floats(0.03, 0.9), delay=delays, upfront=shares, bounty=st.floats(0.0, 0.6))
def test_ten_percent_less_collateral_is_not_enough(h, delay, upfront, bounty):
    """The rule is tight: a fake that never stops turns a profit as soon as K is 10% short."""
    lam = payout_per_collateral(h, delay, upfront, bounty)
    quarters = int(40 / h)
    assert fake_profit([1.0] * quarters, [0.9 / lam] * quarters, h, delay, upfront, bounty) > 0


@pytest.mark.parametrize("h, delay, upfront", [(0.15, 2, 0.2), (0.30, 1, 0.5), (0.05, 3, 0.0)])
def test_closed_form_matches_a_direct_simulation(h, delay, upfront):
    """Play the fake out quarter by quarter with random exposure and compare the averages."""
    rng = random.Random(1)
    lam = payout_per_collateral(h, delay, upfront, 0.2)
    payouts = [1_000.0, 4_000.0, 2_000.0, 6_000.0, 6_000.0]
    collateral = [a / lam for a in payouts]
    runs, total = 200_000, 0.0
    tail = max(collateral[-delay - 1 :])
    for _ in range(runs):
        money, waiting = 0.0, []
        for j in range(len(payouts) + delay):
            standing = collateral[j] if j < len(payouts) else tail
            if rng.random() < h:
                money -= 0.8 * standing
                break
            if j < len(payouts):
                money += upfront * payouts[j]
                waiting.append((j + delay, (1 - upfront) * payouts[j]))
            money += sum(a for due, a in waiting if due == j)
            waiting = [(due, a) for due, a in waiting if due > j]
        total += money
    expected = fake_profit(payouts, collateral, h, delay, upfront, 0.2)
    assert total / runs == pytest.approx(expected, abs=0.02 * max(collateral))


def test_reference_numbers_quoted_in_the_proposal():
    assert payout_per_collateral(0.15) == pytest.approx(0.1815, abs=5e-4)
    assert honest_cost(0.15, 0.025) == pytest.approx(0.178, abs=2e-3)
    assert honest_cost(0.05, 0.025) == pytest.approx(0.587, abs=2e-3)
    assert honest_cost(0.025, 0.025) > 1  # below about 3% a quarter, backing costs more than it brings
    assert payout_per_collateral(0.0) == 0.0


def test_search_finds_no_profitable_fake_against_backed_streams():
    design = Backed(assumed_detection=0.15)
    rule = catalogue(design)[-1]
    attack = best_attack(rule, with_backing(HONEST, design, WORLD), WORLD)
    assert not attack.enters


def test_search_does_find_one_when_exposure_is_overestimated():
    """The search is not blind: assume 15% where the truth is 5% and it walks in."""
    design = Backed(assumed_detection=0.15)
    rule = catalogue(design)[-1]
    world = World(WORLD.budget_fil, WORLD.usd_per_fil, detection=0.05)
    attack = best_attack(rule, with_backing(HONEST, design, world), world)
    assert attack.enters and attack.taken_per_quarter > 0


def test_every_rule_that_pays_more_than_fees_without_backing_is_beaten():
    attacks = {rule.name: best_attack(rule, HONEST, WORLD) for rule in catalogue(Backed())[:4]}
    assert attacks["Share of volume"].enters
    assert attacks["Share of locked FIL"].enters
    assert attacks["Fees x clients score"].enters
    assert not attacks["Capped at fees burned"].enters


def test_a_fee_cap_stops_protecting_once_fees_can_be_recovered():
    """Same rule, same attacker. Only the real cost of the fee changes. Backing does not
    care, because its proof never counts fees."""
    world = World(WORLD.budget_fil, WORLD.usd_per_fil, recovery_fil=25.0)
    rules = {rule.name: rule for rule in catalogue(Backed())}
    capped = best_attack(rules["Capped at fees burned"], HONEST, world)
    assert capped.enters and capped.taken_per_quarter > 0.9 * world.budget_fil
    design = rules["Backed streams"].pay
    assert not best_attack(rules["Backed streams"], with_backing(HONEST, design, world), world).enters


def test_square_root_scores_pay_for_splitting():
    assert split_gain(lambda x: x**0.5, 100.0, 4) == pytest.approx(2.0)
    assert split_gain(lambda x: x, 100.0, 4) == pytest.approx(1.0)
    one = composite_score(HONEST + [Seen(40_000, 40, 1.0)], WORLD, cap=1.0)[-1]
    four = sum(composite_score(HONEST + [Seen(10_000, 40, 1.0)] * 4, WORLD, cap=1.0)[-4:])
    assert four > 1.2 * one  # the score doubles; the payout rises 23% because the pool is finite
    whole = volume_share(HONEST + [Seen(40_000)], WORLD)[-1]
    parts = sum(volume_share(HONEST + [Seen(10_000)] * 4, WORLD)[-4:])
    assert parts == pytest.approx(whole)


@pytest.mark.parametrize(
    "exposed, fakes, low, high",  # reference values from the standard Clopper-Pearson tables
    [(0, 10, 0.0, 0.3085), (5, 10, 0.1871, 0.8129), (1, 20, 0.0013, 0.2487), (10, 10, 0.6915, 1.0)],
)
def test_exposure_range_matches_published_tables(exposed, fakes, low, high):
    assert exposure_range(exposed, fakes) == pytest.approx((low, high), abs=2e-4)


def test_hit_and_run_dormant_zero_scrutiny_bound():
    """If watchers stop inspecting exiting streams (dormant_h=0), a 1-quarter hit-and-run beats
    the default lam(0.15), whereas the dormant-safe bound (7.1x) blocks it while keeping 82% net
    support (at D=0) or 78% (with D=2 escrow kept as defense in depth)."""
    lam = payout_per_collateral(0.15)
    assert fake_profit([1.0], [1.0 / lam], h=0.15, dormant_h=0.0) == pytest.approx(0.1887, abs=1e-3)
    lam_safe = payout_per_collateral_dormant_safe(0.15)
    assert 1.0 / lam_safe == pytest.approx(7.0833, abs=1e-3)
    assert fake_profit([1.0], [1.0 / lam_safe], h=0.15, dormant_h=0.0) <= 1e-9
    assert fake_profit([1.0, 2.0, 0.5], [1.0 / lam_safe, 2.0 / lam_safe, 0.5 / lam_safe], h=0.15, dormant_h=0.0) <= 1e-9


def test_threshold_sensitivity_under_zero_cost_and_fee_recovery():
    """With 10%/yr capital cost + 0.5% fees fakes enter at h<=12%; with 5.5%/yr + recovered fees
    at h<=13%; with zero capital cost + recovered fees right below the 15% theorem threshold."""
    lam = payout_per_collateral(0.15)
    for cap_rate, fee_mult, expected_entry_h in [(0.025, 0.01, 0.12), (0.01375, 0.0, 0.13), (0.0, 0.0, 0.14)]:
        assert release_value(expected_entry_h, 2, 0.2) > fee_mult + (1 / lam) * (cap_rate + expected_entry_h * 0.8)
        above = expected_entry_h + 0.01
        assert release_value(above, 2, 0.2) <= fee_mult + (1 / lam) * (cap_rate + above * 0.8) + 1e-12
