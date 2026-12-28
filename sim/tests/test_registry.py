"""Hosted streams running on the exact f02 ledger."""

import random

import pytest

from backedstreams.f02 import BURN, DENOM, F02Error
from backedstreams.registry import FIL, MAX_HOSTED, Params, Registry
from backedstreams.schedule import CONSENSUS, EPOCHS_PER_QUARTER, HOLD, PCT, gate_open, solstice_ledger
from backedstreams.swa import OPEN, REGISTRY, SWA

REWARD = 19_515_814_948_573_122_590  # attoFIL per epoch, mainnet, 2026-12-27
PRICE = 441_021  # micro-dollars per FIL


def launched(rho_bps=5_000):
    swa = SWA(solstice_ledger(), rho_bps=rho_bps, cap=5 * PCT)
    epoch = gate_open(2)
    swa.quarterly_gate_check(False, epoch)
    swa.register_open(epoch + 1)
    swa.ledger.apply_due(epoch + 1 + HOLD)
    return swa, Registry(swa.ledger), epoch + 1 + HOLD


def envelope_fil(swa, start):
    from backedstreams.f02 import _area

    return REWARD * _area(swa.ledger.streams[OPEN].weight, start, start + EPOCHS_PER_QUARTER) // DENOM


def grant(registry, room, epoch):
    """Publish seven days early, install now."""
    registry.propose(room, PRICE, epoch - HOLD)
    return registry.install(epoch)


def test_shares_always_sum_to_one_and_the_rest_burns():
    swa, registry, epoch = launched()
    a = registry.open(1, 3, collateral=50_000 * FIL)
    b = registry.open(2, 3, collateral=1_000 * FIL)
    registry.bind({a: 20_000 * 10**6, b: 20_000 * 10**6})
    room = envelope_fil(swa, epoch)
    grants = grant(registry, room, epoch)
    assert grants[a] == min(50_000 * FIL * 1_800 // 10_000, room // 4)
    assert grants[b] == 1_000 * FIL * 1_800 // 10_000  # held back by its thin collateral
    rows = registry.share_map(grants, room)
    assert sum(share for _, share in rows) == DENOM and rows[-1][0] == BURN
    award = swa.ledger.award(epoch, REWARD)
    assert award.block_reward == award.miner + sum(award.accrued.values()) + award.burn
    assert award.burn > 0


def test_vault_never_keeps_more_than_the_collateral_covers():
    """Block rewards come in 40% above the estimate. The surplus burns in the vault."""
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    registry.bind({vault: 50_000 * 10**6})
    grants = grant(registry, envelope_fil(swa, epoch), epoch)
    swa.ledger.award_span(epoch, epoch + EPOCHS_PER_QUARTER, REWARD * 14 // 10)
    registry.collect(3, epoch + EPOCHS_PER_QUARTER)
    stream = registry.hosted[vault]
    assert stream.released + stream.waiting() == grants[vault] == 3_600 * FIL
    assert registry.burned > registry.opening_total


def test_freeze_stops_the_money_in_the_same_message():
    swa, registry, epoch = launched()
    good, bad = (registry.open(i, 3, collateral=30_000 * FIL) for i in (1, 2))
    registry.bind({good: 9_000 * 10**6, bad: 9_000 * 10**6})
    grant(registry, envelope_fil(swa, epoch), epoch)
    swa.ledger.award_span(epoch, epoch + 1_000, REWARD)
    before = swa.ledger.claim(OPEN, [good, bad], epoch + 1_000)
    assert before[0] == before[1] > 0
    registry.freeze(bad, epoch + 1_000)
    swa.ledger.award_span(epoch + 1_000, epoch + 2_000, REWARD)
    after = swa.ledger.claim(OPEN, [good, bad], epoch + 2_000)
    assert after[1] == 0 and after[0] > before[0]  # the good stream is untouched


def test_grants_wait_seven_days_and_a_freeze_in_between_wins():
    swa, registry, epoch = launched()
    good, bad = (registry.open(i, 3, collateral=30_000 * FIL) for i in (1, 2))
    registry.bind({good: 9_000 * 10**6, bad: 9_000 * 10**6})
    room = envelope_fil(swa, epoch)
    published = registry.propose(room, PRICE, epoch)
    with pytest.raises(F02Error, match="quarter already proposed"):
        registry.propose(room, PRICE, epoch + 1)
    assert set(published) == {good, bad}
    with pytest.raises(F02Error, match="still in their hold"):
        registry.install(epoch + HOLD - 1)
    registry.freeze(bad, epoch + 100)
    assert registry.install(epoch + HOLD) == {good: published[good]}
    award = swa.ledger.award(epoch + HOLD, REWARD)
    assert swa.ledger.claim(OPEN, [good, bad], epoch + HOLD)[1] == 0 and award.burn > 0


def test_pause_burns_the_whole_open_stream():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=30_000 * FIL)
    registry.bind({vault: 9_000 * 10**6})
    grant(registry, envelope_fil(swa, epoch), epoch)
    assert swa.ledger.award(epoch, REWARD).accrued[OPEN] > 0
    registry.pause(epoch + 1)
    assert swa.ledger.award(epoch + 1, REWARD).accrued[OPEN] == 0
    with pytest.raises(F02Error, match="quarter already proposed"):
        registry.propose(envelope_fil(swa, epoch), PRICE, epoch + 2)
    registry.bind({})
    registry.propose(0, 0, epoch + 2)
    registry.pause(epoch + 3)
    with pytest.raises(F02Error, match="quarter already proposed"):
        registry.propose(0, 0, epoch + 3)
    with pytest.raises(F02Error):
        registry.install(epoch + 2 + HOLD)
    registry.bind({})
    registry.propose(envelope_fil(swa, epoch), PRICE, epoch + 3)
    assert registry.install(epoch + 3 + HOLD) == {}


def test_slash_burns_escrow_and_pays_the_proof():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    registry.bind({vault: 50_000 * 10**6})
    grant(registry, envelope_fil(swa, epoch), epoch)
    swa.ledger.award_span(epoch, epoch + EPOCHS_PER_QUARTER, REWARD)
    registry.collect(3, epoch + EPOCHS_PER_QUARTER)
    waiting, burned = registry.hosted[vault].waiting(), registry.burned
    registry.freeze(vault, epoch + EPOCHS_PER_QUARTER)
    assert registry.slash(vault, epoch + EPOCHS_PER_QUARTER) == 4_000 * FIL
    assert registry.burned == burned + 16_000 * FIL + waiting
    assert vault not in registry.hosted
    assert vault not in swa.ledger.streams[OPEN].distribution.payable


def test_one_pair_counts_once_and_vaults_cannot_be_clients():
    _, registry, _ = launched()
    a, b = registry.open(1, 3), registry.open(2, 3)
    registry.register_pair(a, payer=700, operator=800)
    with pytest.raises(F02Error, match="already bound"):
        registry.register_pair(b, payer=700, operator=800)
    with pytest.raises(F02Error, match="already bound"):
        registry.register_pair(b, payer=701, operator=800, bound_elsewhere=True)
    with pytest.raises(F02Error, match="vault cannot"):
        registry.register_pair(b, payer=a, operator=800)


def test_idle_streams_can_be_closed_by_anyone_and_free_their_row():
    _, registry, epoch = launched()
    vaults = [registry.open(i, 3) for i in range(MAX_HOSTED)]
    with pytest.raises(F02Error, match="no free row"):
        registry.open(99, 3)
    registry.bind({vaults[1]: 1})
    registry.bind({vaults[1]: 1})
    with pytest.raises(F02Error, match="not idle"):
        registry.close_idle(vaults[1], epoch)
    registry.close_idle(vaults[0], epoch)
    registry.open(99, 5)


@pytest.mark.parametrize("seed", range(6))
def test_twelve_random_quarters_end_to_end(seed):
    """Gates, late cranks, openings, exits, freezes and slashes on one ledger. Every atto that
    leaves f02 is accounted for, and the consensus and service streams never lose anything."""
    rng = random.Random(seed)
    swa, registry, epoch = launched()
    plain = SWA(solstice_ledger(), policy="today")  # the same history without open streams
    plain.quarterly_gate_check(False, gate_open(2))
    cursor = epoch
    plain.ledger.award_span(gate_open(2), cursor, REWARD)
    base_plain, base_open = dict(plain.ledger.accrued), dict(swa.ledger.accrued)
    collected = 0
    for quarter in range(3, 15):
        now = gate_open(quarter) + rng.randint(0, 5_000)
        for ledger in (plain.ledger, swa.ledger):
            ledger.award_span(cursor, now, REWARD)
        cursor = now
        before = swa.ledger.claimed_total
        registry.collect(quarter, now)
        collected += swa.ledger.claimed_total - before
        if swa.steps < 8:
            passed = rng.random() < 0.6
            swa.quarterly_gate_check(passed, now)
            plain.quarterly_gate_check(passed, now)
        for vault in list(registry.hosted):
            if rng.random() < 0.15:
                registry.freeze(vault, now)
                if rng.random() < 0.5:
                    registry.slash(vault, now)
        while len(registry.hosted) < 6:
            registry.open(rng.randint(1, 10**6), quarter, collateral=rng.randint(0, 60_000) * FIL, epoch=now)
        registry.bind({v: rng.randint(0, 40_000) * 10**6 for v in registry.hosted if rng.random() < 0.9})
        room = envelope_fil(swa, now)
        grants = grant(registry, room, now)
        assert sum(grants.values()) <= room
        for vault, amount in grants.items():
            stream = registry.hosted[vault]
            assert amount <= stream.collateral * 1_800 // 10_000
    assert registry.burned >= registry.opening_total and collected > 0
    assert swa.ledger.accrued[2] - base_open[2] == plain.ledger.accrued[2] - base_plain[2]
    assert swa.ledger.weights(cursor)[CONSENSUS] == plain.ledger.weights(cursor)[CONSENSUS]
    assert not [e for e in swa.ledger.events if e[0] == "write-dropped"]


def test_collateral_cannot_leave_before_the_last_payout_is_final():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    registry.bind({vault: 50_000 * 10**6})
    room = envelope_fil(swa, epoch)
    grant(registry, room, epoch)
    registry.ask_exit(vault, 3)
    for quarter in range(4, 7):
        start, end = epoch + (quarter - 4) * EPOCHS_PER_QUARTER, epoch + (quarter - 3) * EPOCHS_PER_QUARTER
        swa.ledger.award_span(start, end, REWARD)
        registry.collect(quarter, end)
        if quarter < 6:
            with pytest.raises(F02Error, match="still standing"):
                registry.finish_exit(vault, quarter, end)
        registry.bind({}, quarter=quarter)
        assert grant(registry, room, end) == {}  # an exiting stream gets nothing new
    assert 0 <= 3_600 * FIL - registry.hosted[vault].released < 10**9  # attoFIL lost to share rounding
    assert registry.finish_exit(vault, 6, end) == 20_000 * FIL


def test_grabbing_every_row_is_out_of_reach_while_normal_use_stays_cheap():
    _, registry, epoch = launched()
    prices = []
    for i in range(MAX_HOSTED):
        prices.append(registry.opening_price(epoch))
        registry.open(i, 3, epoch=epoch)
    assert prices[0] == 100 * FIL and prices[9] < 750 * FIL
    assert sum(prices[:10]) < 3_400 * FIL  # ten teams in the same hour
    assert sum(prices[:40]) > 2_000_000 * FIL  # two thirds of the table
    _, registry, epoch = launched()
    for month in range(24):  # one opening a month never pays more than the floor plus a step
        assert registry.opening_price(epoch + month * 86_400) <= 125 * FIL
        registry.open(month, 3, epoch=epoch + month * 86_400)


def test_only_the_registry_can_move_the_open_stream():
    swa, _, epoch = launched()
    with pytest.raises(F02Error, match="designated writer"):
        swa.ledger.set_shares(OPEN, REGISTRY + 1, [(1, DENOM)], epoch)


def test_default_ratio_stays_under_the_proved_one():
    from backedstreams.theory import payout_per_collateral

    p = Params()
    assert p.payout_per_collateral_bps / 10_000 <= payout_per_collateral(
        0.15, p.delay_quarters, p.upfront_bps / 10_000, p.bounty_bps / 10_000
    )


def test_close_idle_cannot_bypass_freeze_or_unlock_collateral_early():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    registry.bind({vault: 50_000 * 10**6})
    grant(registry, envelope_fil(swa, epoch), epoch)
    swa.ledger.award_span(epoch, epoch + EPOCHS_PER_QUARTER, REWARD)
    registry.collect(3, epoch + EPOCHS_PER_QUARTER)
    # Two idle quarters while escrow from Q3 is still maturing
    registry.bind({})
    registry.bind({})
    with pytest.raises(F02Error, match="escrow is still waiting"):
        registry.close_idle(vault, epoch + EPOCHS_PER_QUARTER)
    # Freeze under challenge: close_idle must never refund collateral
    idle_only = registry.open(2, 3, collateral=10_000 * FIL)
    registry.bind({})
    registry.bind({})
    registry.freeze(idle_only, epoch + EPOCHS_PER_QUARTER)
    with pytest.raises(F02Error, match="frozen stream"):
        registry.close_idle(idle_only, epoch + EPOCHS_PER_QUARTER)


def test_slashing_seventy_streams_never_leaks_payable_rows():
    """Without claiming folded payable rows on slash, f02 hits MAX_PAYABLE_ROWS_PER_STREAM = 128
    and permanently bricks SetShares on the open stream."""
    swa, registry, epoch = launched()
    cur = epoch
    for i in range(70):
        vault = registry.open(i + 1, 3, collateral=20_000 * FIL, epoch=cur)
        registry.bind({vault: 50_000 * 10**6})
        grant(registry, envelope_fil(swa, cur), cur)
        swa.ledger.award_span(cur, cur + 100, REWARD)
        cur += 100
        registry.freeze(vault, cur)
        registry.slash(vault, cur)
        cur += HOLD + 1
    assert swa.ledger.streams[OPEN].distribution.payable == {}


def test_collect_twice_in_same_quarter_never_double_grants():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    registry.bind({vault: 50_000 * 10**6})
    grants = grant(registry, envelope_fil(swa, epoch), epoch)
    mid = epoch + EPOCHS_PER_QUARTER // 2
    end = epoch + EPOCHS_PER_QUARTER
    swa.ledger.award_span(epoch, mid, REWARD * 15 // 10)
    registry.collect(3, mid)
    swa.ledger.award_span(mid, end, REWARD * 15 // 10)
    registry.collect(3, end)
    stream = registry.hosted[vault]
    assert stream.released + stream.waiting() == grants[vault] == 3_600 * FIL
    # F2: the same bound quarter cannot refresh the ceiling, even after collection.
    with pytest.raises(F02Error, match="quarter already proposed"):
        registry.propose(grants[vault] * 10, PRICE, end)
    with pytest.raises(F02Error):
        registry.install(end + HOLD)
    assert stream.granted == 0
    with pytest.raises(F02Error, match="quarter must advance"):
        registry.bind({}, quarter=registry.current_quarter)
    registry.bind({vault: 50_000 * 10**6})
    registry.propose(grants[vault] * 10, PRICE, end)
    registry.bind({vault: 50_000 * 10**6})
    with pytest.raises(F02Error):
        registry.install(end + HOLD)
    assert grant(registry, grants[vault] * 10, end + 2 * HOLD)[vault] == 3_600 * FIL


def test_false_challenge_acquittal_unfreezes_and_pays_bond():
    swa, registry, epoch = launched()
    vault = registry.open(1, 3, collateral=20_000 * FIL)
    need = registry.challenger_bond(vault)
    assert need == 1_000 * FIL  # 5% of 20,000 FIL > 500 FIL floor
    with pytest.raises(F02Error, match="below minimum"):
        registry.challenge(vault, challenger=999, bond=need - 1, epoch=epoch)
    registry.challenge(vault, challenger=999, bond=need, epoch=epoch)
    registry.freeze(vault, epoch)
    assert registry.acquit(vault, epoch + 100) == need
    assert not registry.hosted[vault].frozen
    assert registry.hosted[vault].compensation == need
