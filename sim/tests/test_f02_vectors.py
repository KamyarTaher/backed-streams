"""The actor's own test cases, replayed on the Python model.

Source: builtin-actors, actors/reward/src/streams/tests/{weights,queue,distribution,award}.rs.
Function names follow the Rust names so a reviewer can put the two side by side.
"""

import random

import pytest

from backedstreams.f02 import (
    BURN,
    DENOM,
    EPOCH_MAX,
    MAX_RECIPIENTS,
    REGISTER,
    REMOVE,
    SET,
    SET_DISTRIBUTION,
    STEP,
    Call,
    Distribution,
    F02Error,
    Ledger,
    Stream,
    WeightRecord,
    _area,
    admit_shares,
    check_schedule,
)


def pct(value):
    return DENOM // 100 * value


def const(value):
    return WeightRecord(value, 0, 0, value, value)


def base(timelock=10):
    """base_state() in tests/mod.rs: 60% implicit, 20% explicit to wallet 101, writer 200."""
    ledger = Ledger(timelock)
    ledger.streams = {
        1: Stream(1, const(pct(60))),
        2: Stream(2, const(pct(20)), Distribution(200, {101: DENOM})),
    }
    ledger.accrued = {2: 0}
    return ledger


def weights(op, *updates):
    return Call(op, updates=tuple(updates))


def register(sid, record, activation, writer=203, shares=((103, DENOM),)):
    return Call(REGISTER, sid, weight=record, writer=writer, shares=tuple(shares), activation=activation)


# ---- weights.rs ------------------------------------------------------------------------------


def test_computes_signed_clamped_weights():
    rising = WeightRecord(10, 2, 5, 4, 20)
    assert [rising.at(e) for e in (0, 5, 10)] == [4, 10, 20]
    falling = WeightRecord(10, -2, 5, 4, 20)
    assert [falling.at(e) for e in (0, 5, 10)] == [20, 10, 4]
    flat = WeightRecord(20, 0, 0, 4, 20)
    assert flat.at(-(2**63)) == 20 and flat.at(EPOCH_MAX) == 20


def test_evaluates_a_delayed_canonical_ramp_flat_then_rising():
    delayed = WeightRecord(10, 2, 5, 10, 20)
    delayed.validate()
    assert [delayed.at(e) for e in (0, 4, 5, 6, 10)] == [10, 10, 10, 12, 20]


def test_finds_clamp_transition_edges_at_large_epochs():
    points = WeightRecord(10, 3, 100, 4, 20).breakpoints(0)
    assert {0, 97, 98, 99, 100, 102, 103, 104, 105} <= points
    assert EPOCH_MAX in WeightRecord(10, 1, EPOCH_MAX - 1, 0, DENOM).breakpoints(EPOCH_MAX - 2)


def test_validates_weight_records_and_piecewise_schedule():
    with pytest.raises(F02Error):
        WeightRecord(0, 0, 0, 2, 1).validate()
    with pytest.raises(F02Error):
        const(DENOM + 1).validate()
    check_schedule([Stream(1, const(pct(60))), Stream(2, const(pct(40)))], 0)
    with pytest.raises(F02Error, match="exceed DENOM"):
        check_schedule([Stream(1, const(pct(60))), Stream(2, const(pct(41)))], 0)
    crossing = [Stream(1, WeightRecord(pct(50), 1, 0, pct(50), pct(70))), Stream(2, const(pct(40)))]
    with pytest.raises(F02Error):
        check_schedule(crossing, 0)
    near_end = EPOCH_MAX - 100
    overlap = [Stream(i, WeightRecord(pct(49), pct(1), near_end, 0, DENOM)) for i in (1, 2)]
    with pytest.raises(F02Error):
        check_schedule(overlap, near_end)


@pytest.mark.parametrize(
    "first, second, violating",
    [
        (
            WeightRecord(pct(12), -pct(40), 14, 0, pct(90)),
            WeightRecord(pct(21), pct(5), 14, 0, DENOM),
            12,
        ),
        (
            WeightRecord(pct(31), pct(40), 11, 0, pct(81)),
            WeightRecord(pct(35), -pct(5), 10, 0, DENOM),
            13,
        ),
    ],
)
def test_rejects_single_epoch_overlap_on_either_side_of_a_clamp_crossing(first, second, violating):
    total = lambda e: first.at(e) + second.at(e)
    assert total(violating - 1) <= DENOM < total(violating) and total(violating + 1) <= DENOM
    ledger = base()
    with pytest.raises(F02Error, match=f"exceed DENOM at epoch {violating}"):
        ledger.admit(weights(SET, (1, first), (2, second)), 0)
    assert ledger.queue == []


# ---- queue.rs --------------------------------------------------------------------------------


def test_rejects_a_new_call_that_strands_an_existing_call():
    ledger = base(30)
    ledger.admit(weights(SET, (2, const(pct(40)))), 0)
    ledger.timelock = 10
    with pytest.raises(F02Error, match="invalidates an existing pending call"):
        ledger.admit(weights(STEP, (1, const(pct(70)))), 10)
    assert len(ledger.queue) == 1


def test_rejects_an_earlier_schedule_write_that_strands_a_far_future_registration():
    ledger = base()
    ledger.admit(register(3, const(pct(10)), 100), 0)
    with pytest.raises(F02Error):
        ledger.admit(weights(STEP, (1, const(pct(75)))), 20)
    assert [w.call.op for w in ledger.queue] == [REGISTER]


def test_removal_rejects_stranding_an_inflight_gate_write():
    ledger = base(2)
    ledger.admit(weights(STEP, (2, const(pct(30)))), 0)
    ledger.timelock = 1
    with pytest.raises(F02Error, match="invalidates an existing pending call"):
        ledger.admit(Call(REMOVE, 2), 0)
    ledger.apply_due(2)
    assert ledger.streams[2].weight.v_start == pct(30)
    ledger.admit(Call(REMOVE, 2), 2)
    assert ledger.queue[0].effective == 3


def test_rejects_a_schedule_that_depends_on_a_later_call():
    ledger = base(20)
    ledger.admit(weights(SET, (2, const(pct(20)))), 0)
    ledger.timelock = 10
    ramp = WeightRecord(pct(20), pct(1), 10, pct(20), pct(50))
    with pytest.raises(F02Error, match="exceed DENOM"):
        ledger.admit(weights(STEP, (2, ramp)), 0)
    assert [w.effective for w in ledger.queue] == [20]


def test_drops_a_stranded_gate_batch_and_accepts_the_next_absolute_level():
    ledger = base(10)
    ledger.admit(weights(SET, (1, const(pct(40)))), 0)
    ledger.admit(weights(STEP, (2, const(pct(55)))), 0)
    assert ledger.cancel(SET, None, 0)
    ledger.apply_due(10)
    assert [e[0] for e in ledger.events if e[1] == STEP][-1] == "write-dropped"
    assert ledger.streams[2].weight.v_start == pct(20)
    ledger.timelock = 0
    ledger.admit(weights(STEP, (2, const(pct(30)))), 10)
    ledger.apply_due(10)
    assert ledger.streams[2].weight.v_start == pct(30)


def test_step_writes_cannot_be_cancelled_and_slots_are_exclusive():
    ledger = base()
    ledger.admit(weights(STEP, (2, const(pct(25)))), 0)
    with pytest.raises(F02Error, match="cannot be cancelled"):
        ledger.cancel(STEP, None, 1)
    with pytest.raises(F02Error, match="occupied"):
        ledger.admit(weights(STEP, (2, const(pct(26)))), 1)
    assert not ledger.cancel(SET, None, 1)  # an empty slot is a no-op


def test_enforces_registration_bounds_and_id_availability():
    ledger = base()
    with pytest.raises(F02Error, match="reserved"):
        ledger.admit(register(0, const(0), 10), 0)
    with pytest.raises(F02Error, match="already registered"):
        ledger.admit(register(2, const(0), 10), 0)
    with pytest.raises(F02Error, match="timelock floor"):
        ledger.admit(register(3, const(0), 9), 0)
    for sid in range(3, 9):  # streams 3 to 8 fill the table
        ledger.admit(register(sid, const(0), 10, shares=((100 + sid, DENOM),)), 0)
    with pytest.raises(F02Error, match="stream count exceeds maximum"):
        ledger.admit(register(9, const(0), 10), 0)


def test_removal_admission_reserves_tombstone_rows_and_claim_relieves_the_bound():
    ledger = base()
    ledger.tombstones = {50 + i: {1000 * i + j: 1 for j in range(64)} for i in range(4)}
    with pytest.raises(F02Error, match="tombstone row reservation"):
        ledger.admit(Call(REMOVE, 2), 0)
    assert ledger.claim(50, range(64), 0) == [1] * 64
    ledger.admit(Call(REMOVE, 2), 0)


def test_burns_sentinel_share_without_accruing():
    ledger = base()
    ledger.set_shares(2, 200, [(101, pct(75)), (BURN, pct(25))], 0)
    award = ledger.award(1, 1_000)
    assert award.accrued == {2: 150} and award.burn == 1_000 - 600 - 150
    ledger.set_shares(2, 200, [(BURN, DENOM)], 1)  # the whole stream burns at once
    award = ledger.award(2, 1_000)
    assert award.accrued == {2: 0} and award.burn == 400
    assert ledger.claim(2, [101], 2) == [150]


def test_caps_payable_rows_at_128_and_recovers_through_claims():
    ledger = base()
    rows = lambda first: [(first + i, DENOM // MAX_RECIPIENTS) for i in range(MAX_RECIPIENTS)]
    ledger.set_shares(2, 200, rows(1_000), 0)
    ledger.award(1, 10**6)
    ledger.set_shares(2, 200, rows(2_000), 1)
    ledger.award(2, 10**6)
    with pytest.raises(F02Error, match="payable row reservation"):
        ledger.set_shares(2, 200, rows(3_000), 2)
    ledger.claim(2, range(1_000, 1_064), 2)
    ledger.set_shares(2, 200, rows(3_000), 2)


# ---- distribution.rs and award.rs --------------------------------------------------------------


def test_rejects_invalid_share_maps():
    for rows in ([(1, DENOM - 1)], [(1, 0), (2, DENOM)], [(1, DENOM // 2), (1, DENOM // 2)]):
        with pytest.raises(F02Error):
            admit_shares(rows)
    assert admit_shares([(BURN, DENOM // 2), (BURN, DENOM // 2)]) == {}


def test_folds_period_under_outgoing_shares_and_burns_only_dust():
    ledger = base()
    third = DENOM // 3
    ledger.set_shares(2, 200, [(101, third), (102, third), (103, DENOM - 2 * third)], 0)
    ledger.accrued[2] = 10
    ledger.set_shares(2, 200, [(104, DENOM)], 1)
    assert ledger.streams[2].distribution.payable == {101: 3, 102: 3, 103: 3}
    assert ledger.dust == 1


def test_replace_address_with_burn_sentinel_drops_the_row():
    ledger = base()
    ledger.set_shares(2, 200, [(101, pct(60)), (102, pct(40))], 0)
    ledger.award(1, 1_000)
    ledger.replace_address(2, 200, 101, BURN, 1)
    assert ledger.streams[2].distribution.shares == {102: pct(40)}
    award = ledger.award(2, 1_000)
    assert award.accrued == {2: 80}  # 101's 60% of the stream now burns
    assert ledger.claim(2, [101, 102], 2) == [120, 160]


def test_claims_tombstones_and_deletes_them_when_drained():
    ledger = base(0)
    ledger.award(0, 1_000)
    ledger.admit(Call(REMOVE, 2), 0)
    ledger.apply_due(0)
    assert ledger.tombstones == {2: {101: 200}}
    assert ledger.claim(2, [101, 101], 1) == [200, 0]
    assert ledger.tombstones == {} and ledger.claim(2, [101], 1) == [0]


def test_writer_replacement_settles_before_repointing():
    ledger = base(0)
    ledger.award(0, 1_000)
    ledger.admit(Call(SET_DISTRIBUTION, 2, writer=300), 0)
    ledger.apply_due(0)
    with pytest.raises(F02Error, match="designated writer"):
        ledger.set_shares(2, 200, [(101, DENOM)], 1)
    ledger.set_shares(2, 300, [(102, DENOM)], 1)
    assert ledger.claim(2, [101], 1) == [200]


# ---- state_machine.rs: a random walk -----------------------------------------------------------


@pytest.mark.parametrize("seed", range(12))
def test_a_random_walk_conserves_every_atto(seed):
    rng = random.Random(seed)
    ledger = base(20)
    epoch = 0
    for _ in range(400):
        epoch += rng.randint(0, 6)
        action = rng.random()
        explicit = [s.id for s in ledger.streams.values() if s.distribution]
        try:
            if action < 0.45:
                award = ledger.award(epoch, rng.randint(1, 10**20))
                assert award.block_reward == award.miner + sum(award.accrued.values()) + award.burn
            elif action < 0.60 and explicit:
                cut = rng.randint(1, DENOM - 1)
                pair = rng.sample([10_001, 10_002, 10_003, 10_004, BURN], 2)
                sid = rng.choice(explicit)
                writer = ledger.streams[sid].distribution.writer
                ledger.set_shares(sid, writer, [(pair[0], cut), (pair[1], DENOM - cut)], epoch)
            elif action < 0.72 and explicit:
                ledger.claim(rng.choice(explicit), rng.sample(range(10_001, 10_005), 2) + [101], epoch)
            elif action < 0.84:
                cap = rng.randint(1, pct(45))
                floor = rng.randint(0, cap)
                record = WeightRecord(
                    rng.randint(floor, cap), rng.randint(-pct(1), pct(1)), epoch + rng.randint(-100, 300), floor, cap
                )
                sid = rng.choice(list(ledger.streams) + [3, 4])
                if sid in ledger.streams:
                    ledger.admit(weights(rng.choice((SET, STEP)), (sid, record)), epoch)
                else:
                    ledger.admit(register(sid, record, epoch + 20 + rng.randint(0, 50)), epoch)
            elif action < 0.90 and len(explicit) > 1:
                ledger.admit(Call(REMOVE, rng.choice([i for i in explicit if i != 2])), epoch)
            else:
                ledger.cancel(SET, None, epoch)
        except F02Error:
            pass
        check_schedule(ledger.ordered(), epoch)
        assert ledger.liability() == ledger.total_explicit - ledger.claimed_total - ledger.dust
        assert set(ledger.accrued) == {s.id for s in ledger.streams.values() if s.distribution}


# ---- the closed-form span used for long horizons -------------------------------------------------


def test_span_matches_the_per_epoch_award():
    rng = random.Random(7)
    for _ in range(40):
        cap = rng.randint(1, pct(60))
        floor = rng.randint(0, cap)
        record = WeightRecord(rng.randint(floor, cap), rng.randint(-(10**15), 10**15), rng.randint(-50, 250), floor, cap)
        start, end = 0, rng.randint(1, 400)
        assert _area(record, start, end) == sum(record.at(e) for e in range(start, end))
    slow, fast = base(), base()
    ramp = WeightRecord(pct(20), 10**14, 25, pct(20), pct(35))
    for ledger in (slow, fast):
        ledger.admit(weights(STEP, (2, ramp)), 0)
    reward = 19_515_872_088_831_598_858
    for epoch in range(300):
        slow.award(epoch, reward)
    fast.award_span(0, 300, reward)
    assert abs(slow.total_explicit - fast.total_explicit) <= 300
    assert abs(slow.total_burn - fast.total_burn) <= 600
