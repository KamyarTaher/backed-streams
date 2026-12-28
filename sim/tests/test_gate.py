"""The gate must never be blocked by a new stream, and the weights must never pass 1."""

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backedstreams.f02 import BURN, DENOM, REGISTER, REMOVE, Call, Distribution, F02Error, Stream, WeightRecord, check_schedule
from backedstreams.schedule import (
    CONSENSUS,
    EPOCHS_PER_DAY,
    EPOCHS_PER_QUARTER,
    HOLD,
    PCT,
    SCENARIOS,
    SERVICE,
    W1_RECORD,
    W1_SLOPE,
    gate_open,
    quarter_start,
    service_level,
    solstice_ledger,
)
from backedstreams.swa import MAX_OWN_SLOTS, OPEN, REGISTRY, SWA, GateBlocked, bps, envelope, usable_budget


def launched(policy="ride", rho_bps=10_000, cap=50 * PCT, at=None):
    """An SWA that ran the check for Q2 (failed) and then registered the open stream."""
    swa = SWA(solstice_ledger(), policy=policy, rho_bps=rho_bps, cap=cap)
    epoch = at or gate_open(2)
    swa.quarterly_gate_check(False, epoch)
    swa.register_open(epoch + 1)
    return swa


def test_live_weights_match_the_chain():
    """Weights read from mainnet state at epoch 6,669,796."""
    weights = solstice_ledger().weights(6_669_796)
    assert weights == {CONSENSUS: 912065451337385464, SERVICE: 87934548662614536}


def test_todays_gate_is_blocked_by_a_stream_that_uses_the_residual():
    swa = launched(policy="today")  # the live contract: its gate batch carries w2 and nothing else
    with pytest.raises(GateBlocked, match="exceed DENOM"):
        swa.quarterly_gate_check(True, gate_open(3))
    assert (swa.steps, swa.last_checked) == (0, 2)


def test_riding_the_gate_batch_unblocks_it():
    swa = launched()
    assert swa.quarterly_gate_check(True, gate_open(3))
    before = swa.ledger.weights(gate_open(3) + HOLD - 1)
    swa.ledger.apply_due(gate_open(3) + HOLD)
    after = swa.ledger.weights(gate_open(3) + HOLD)
    assert after[SERVICE] - before[SERVICE] == 5 * PCT
    assert before[OPEN] - after[OPEN] > 4.99 * PCT  # one batch: both moves land in the same epoch
    assert sum(after.values()) <= DENOM


def test_reserving_a_step_also_unblocks_it_but_leaves_nothing_to_use():
    ride = usable_budget(SCENARIOS["every gate passes"], 10, "ride")
    reserve = usable_budget(SCENARIOS["every gate passes"], 10, "reserve")
    steady = range(3, 9)  # quarters 4 to 9
    assert sum(ride[q]["mean"] for q in steady) / 6 == pytest.approx(3.45, abs=0.02)
    assert sum(reserve[q]["mean"] for q in steady) / 6 < 0.1
    # The FIP gives 0.94% just after a step and 5.93% just before the next one.
    assert ride[5]["low"] == pytest.approx(0.95, abs=0.03)
    assert ride[5]["high"] == pytest.approx(5.94, abs=0.03)


def test_registration_left_pending_would_block_the_gate_so_the_model_refuses_it():
    swa = SWA(solstice_ledger(), rho_bps=10_000, cap=50 * PCT)
    swa.quarterly_gate_check(False, gate_open(2))
    with pytest.raises(F02Error, match="too close to the next gate check"):
        swa.register_open(gate_open(3) - 10)


def test_no_weight_write_is_needed_between_gates():
    swa = launched()
    for quarter in range(3, 11):
        swa.quarterly_gate_check(quarter % 3 == 0, gate_open(quarter))
        swa.ledger.apply_due(gate_open(quarter) + HOLD)
    queued = [event for event in swa.ledger.events if event[0] == "write-queued"]
    assert {event[1] for event in queued} == {"RegisterStream", "StepWeightRecords"}
    assert not [event for event in swa.ledger.events if event[0] == "write-dropped"]


def test_a_share_map_naming_f099_stops_a_stream_in_one_message():
    swa = launched()
    start = gate_open(2) + 1 + HOLD
    swa.ledger.set_shares(OPEN, REGISTRY, [(501, DENOM)], start)
    assert swa.ledger.award(start, 10**18).accrued[OPEN] > 0
    swa.ledger.set_shares(OPEN, REGISTRY, [(BURN, DENOM)], start + 1)
    award = swa.ledger.award(start + 1, 10**18)
    assert award.accrued[OPEN] == 0 and award.burn > 0


@settings(max_examples=60, deadline=None)
@given(
    rho=st.integers(0, 10_000),
    cap=st.integers(0, 50),
    passes=st.lists(st.booleans(), min_size=9, max_size=14),
    lates=st.lists(st.integers(0, EPOCHS_PER_QUARTER * 2), min_size=14, max_size=14),
)
def test_any_gate_path_any_crank_delay(rho, cap, passes, lates):
    """Random gate results and cranks up to two quarters late. No check is ever refused because
    of the open stream, no write is dropped and the envelope holds at every breakpoint."""
    swa = launched(rho_bps=rho, cap=cap * PCT)
    epoch = gate_open(2) + 1 + HOLD
    for passed, late in zip(passes, lates):
        if swa.steps == 8:
            break
        epoch = max(epoch, gate_open(swa.last_checked + 1) + late)
        try:
            swa.quarterly_gate_check(passed, epoch)
        except GateBlocked as error:
            # Two late passes back to back share the one step slot, as FIP-0118 already describes.
            assert "occupied" in str(error)
            epoch += HOLD
            swa.quarterly_gate_check(passed, epoch)
        check_schedule(swa.ledger.ordered(), epoch)
        swa.ledger.apply_due(epoch + HOLD)
        check_schedule(swa.ledger.ordered(), epoch + HOLD)
        weights = swa.ledger.weights(epoch + HOLD)
        assert weights[SERVICE] == service_level(swa.steps)
        assert weights[OPEN] <= cap * PCT
    assert not [event for event in swa.ledger.events if event[0] == "write-dropped"]


def test_promotion_moves_share_without_touching_the_others():
    swa = launched(rho_bps=5_000)
    epoch = gate_open(3)
    swa.quarterly_gate_check(True, epoch)
    swa.ledger.apply_due(epoch + HOLD)
    before = swa.ledger.weights(epoch + HOLD + 1)
    sid = swa.promote(DENOM // 5, vault=501, epoch=epoch + HOLD + 1)
    land = epoch + 2 * HOLD + 1
    swa.ledger.apply_due(land)
    after = swa.ledger.weights(land)
    whole = envelope(W1_RECORD, service_level(1), land, bps(5_000), 50 * PCT).at(land)
    assert 0 <= whole - after[OPEN] - after[sid] <= 2  # nothing lost but two roundings
    assert after[sid] == pytest.approx(whole / 5, rel=1e-9)
    assert after[SERVICE] == before[SERVICE] and swa.ledger.award(land, 10**18).accrued[sid] > 0


def test_promoted_streams_ride_every_later_gate():
    swa = launched(rho_bps=10_000)
    for quarter in range(3, 11):
        epoch = gate_open(quarter)
        assert swa.quarterly_gate_check(True, epoch)
        swa.ledger.apply_due(epoch + HOLD)
        check_schedule(swa.ledger.ordered(), epoch + HOLD)
        if quarter in (3, 4, 5):
            swa.promote(DENOM // 10, vault=500 + quarter, epoch=epoch + HOLD)
    assert len(swa.own) == MAX_OWN_SLOTS and len(swa.ledger.streams) == 6
    assert not [event for event in swa.ledger.events if event[0] == "write-dropped"]


@pytest.mark.parametrize("action", ["promotion", "demotion"])
def test_a_veto_halfway_leaves_no_ghost_that_blocks_the_next_gate(action):
    swa = launched()
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    sid = swa.promote(DENOM // 10, vault=501, epoch=epoch)
    if action == "demotion":
        epoch += HOLD
        swa.demote(sid, epoch)
    swa.cancel_pending_weight(epoch + 100)
    assert (sid in swa.own) == (action == "demotion") == (sid in swa.ledger.streams)
    assert swa.quarterly_gate_check(True, gate_open(4))


def test_the_naive_veto_does_block_the_gate():
    """What happens if only the weight write is cancelled. This is why the two halves are tied."""
    swa = launched()
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    swa.promote(DENOM // 10, vault=501, epoch=epoch)
    swa.in_flight = None  # forget that the registration belongs to the same action
    swa.cancel_pending_weight(epoch + 100)
    with pytest.raises(GateBlocked, match="stream 101 not found"):
        swa.quarterly_gate_check(True, gate_open(4))


@pytest.mark.parametrize("action", ["promotion", "demotion"])
def test_cancelling_per_stream_half_also_reverts_paired_weight_write(action):
    """Symmetric paired veto: cancelling REGISTER or REMOVE directly must also cancel SET."""
    swa = launched()
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    sid = swa.promote(DENOM // 10, vault=501, epoch=epoch)
    op = REGISTER
    if action == "demotion":
        epoch += HOLD
        swa.demote(sid, epoch)
        op = REMOVE
    assert swa.cancel_pending(sid, op, epoch + 100)
    assert (sid in swa.own) == (action == "demotion") == (sid in swa.ledger.streams)
    assert swa.pending_weight_until == 0
    assert swa.quarterly_gate_check(True, gate_open(4))


def test_naive_per_stream_cancel_blocks_the_gate():
    """Without symmetric pairing: cancelling REGISTER leaves a ghost in `own` that breaks the next
    gate, and cancelling REMOVE strands the paired weight write and blocks the later gate."""
    # Case 1: promotion -> naive cancel REGISTER leaves ghost in swa.own -> next gate reverts
    swa = launched()
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    sid = swa.promote(DENOM // 10, vault=501, epoch=epoch)
    swa.in_flight = None  # forget the pairing
    swa.cancel_pending(sid, REGISTER, epoch + 100)
    with pytest.raises(GateBlocked, match=f"stream {sid} not found"):
        swa.quarterly_gate_check(True, gate_open(4))

    # Case 2: demotion -> naive cancel REMOVE strands SET and leaves sid unlowered -> blocks later gate
    swa2 = launched()
    epoch = gate_open(3)
    swa2.quarterly_gate_check(False, epoch)
    sid2 = swa2.promote(DENOM // 10, vault=501, epoch=epoch)
    epoch += HOLD
    swa2.demote(sid2, epoch)
    swa2.in_flight = None  # forget the pairing
    swa2.cancel_pending(sid2, REMOVE, epoch + 100)
    swa2.ledger.apply_due(epoch + HOLD)
    assert any(e[0] == "write-dropped" for e in swa2.ledger.events)
    assert sid2 in swa2.ledger.streams and sid2 not in swa2.own
    for q in range(4, 11):
        swa2.quarterly_gate_check(True, gate_open(q))
        swa2.ledger.apply_due(gate_open(q) + HOLD)
    with pytest.raises(GateBlocked, match="exceed DENOM"):
        swa2.quarterly_gate_check(True, gate_open(11))


def test_a_stream_approved_by_fip_is_served_first():
    """A later FIP adds stream 3 at 2%. It lowers the open stream in the same action, and every
    later gate leaves its 2% alone."""
    swa = launched(rho_bps=10_000)
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    w1 = swa.ledger.streams[CONSENSUS].weight
    fip = WeightRecord.constant(2 * PCT, epoch + HOLD)
    smaller = envelope(w1, service_level(0) + 2 * PCT, epoch + HOLD, DENOM, 50 * PCT)
    swa.set_weight_records([(OPEN, smaller)], epoch)
    swa.ledger.admit(Call(REGISTER, 3, weight=fip, writer=77, shares=((78, DENOM),), activation=epoch + HOLD), epoch)
    for quarter in range(4, 9):
        assert swa.quarterly_gate_check(True, gate_open(quarter))
        swa.ledger.apply_due(gate_open(quarter) + HOLD)
        weights = swa.ledger.weights(gate_open(quarter) + HOLD)
        assert weights[3] == 2 * PCT and sum(weights.values()) <= DENOM


def test_any_permanent_stream_makes_the_last_gate_step_impossible():
    """A property of FIP-0118 itself, with no open stream involved. w1 rests at 50% and the last
    step takes w2 to 50%, so one more permanent stream, however small, has no room. The FIP that
    adds it must also lower the final w2 level or the w1 floor."""
    swa = SWA(solstice_ledger(), policy="today")
    tiny = WeightRecord.constant(1, gate_open(2) + HOLD)
    swa.quarterly_gate_check(True, gate_open(2))
    swa.ledger.apply_due(gate_open(2) + HOLD)
    start = gate_open(2) + 2 * HOLD
    swa.ledger.admit(Call(REGISTER, 3, weight=tiny, writer=77, shares=((78, DENOM),), activation=start), gate_open(2) + HOLD)
    for quarter in range(3, 9):
        assert swa.quarterly_gate_check(True, gate_open(quarter))
    assert swa.steps == 7
    with pytest.raises(GateBlocked, match="exceed DENOM"):
        swa.quarterly_gate_check(True, gate_open(9))


@settings(max_examples=300, deadline=None)
@given(
    rho=st.integers(0, 10_000),
    cap=st.integers(0, DENOM),
    steps=st.integers(0, 8),
    start=st.integers(quarter_start(3), quarter_start(14)),
    ahead=st.integers(0, 12 * EPOCHS_PER_QUARTER),
)
def test_envelope_never_exceeds_rho_times_the_residual(rho, cap, steps, start, ahead):
    level = service_level(steps)
    if W1_RECORD.at(start) + level > DENOM:
        return
    record = envelope(W1_RECORD, level, start, bps(rho), cap)
    record.validate()
    epoch = start + ahead
    residual = DENOM - W1_RECORD.at(epoch) - level
    assert record.at(epoch) * 10_000 <= residual * rho
    assert record.at(epoch) <= cap


def test_broken_floor_is_caught():
    """Guard against a vacuous suite: rounding the slope up must break the bound somewhere."""
    level = service_level(2)
    start = quarter_start(5)
    good = envelope(W1_RECORD, level, start, DENOM, DENOM)
    bad = WeightRecord(good.v_start, good.slope + 1, start, good.floor, good.cap)
    epoch = start + 1_000
    assert good.at(epoch) <= DENOM - W1_RECORD.at(epoch) - level < bad.at(epoch)


def test_envelope_waits_for_future_consensus_ramp():
    """F1: a gate landing before a future w1 ramp starts must wait until w1.t_start to climb."""
    gate = gate_open(5)
    ramp = gate + HOLD + 60 * EPOCHS_PER_DAY
    level = DENOM - service_level(3) - PCT  # 1pp room once Q5 passes
    future_w1 = WeightRecord(level, -W1_SLOPE, ramp, 50 * PCT, level)
    start = gate + HOLD
    record = envelope(future_w1, service_level(3), start, bps(5_000), 5 * PCT)
    assert record.t_start == ramp and record.slope > 0
    for epoch in (start, ramp - 1, ramp, ramp + 1, ramp + 100_000, ramp + 3_000_000):
        room = DENOM - future_w1.at(epoch) - service_level(3)
        assert record.at(epoch) * 10_000 <= room * 5_000
        assert future_w1.at(epoch) + service_level(3) + record.at(epoch) <= DENOM

    # Also holds when w1.v_start < w1.cap so w1 is already above v_start before ramp.
    steep_w1 = WeightRecord(70 * PCT, -W1_SLOPE, ramp, 50 * PCT, 85 * PCT)
    r2 = envelope(steep_w1, 15 * PCT, start, DENOM, 50 * PCT)
    assert r2.t_start == ramp
    for epoch in (start, ramp - 1, ramp, ramp + 100_000):
        assert steep_w1.at(epoch) + 15 * PCT + r2.at(epoch) <= DENOM

    # Full SWA gate replay: previously f02 rejected both the multi-row batch and service-only fallback.
    ledger = solstice_ledger()
    actor = SWA(ledger, rho_bps=5_000, cap=5 * PCT, steps=2, last_checked=4, launched=True)
    ledger.streams[CONSENSUS] = Stream(CONSENSUS, future_w1)
    ledger.streams[SERVICE].weight = WeightRecord.constant(service_level(2))
    ledger.streams[OPEN] = Stream(OPEN, WeightRecord.constant(3 * PCT), Distribution(REGISTRY))
    ledger.accrued[OPEN] = 0
    assert actor.quarterly_gate_check(True, gate)
    ledger.apply_due(start)
    check_schedule(ledger.ordered(), start)
    assert ledger.streams[OPEN].weight.t_start == ramp
    assert ledger.weights(ramp - 1)[OPEN] == 5 * PCT // 10  # flat at 0.5pp before w1 starts falling
    assert ledger.weights(ramp + 100_000)[OPEN] > 5 * PCT // 10


@pytest.mark.parametrize("action", ["promotion", "demotion"])
def test_veto_on_fip_weight_write_preserves_landed_slot(action):
    """F3: set_weight_records clears stale in_flight so vetoing a FIP write never corrupts own."""
    swa = launched(rho_bps=10_000, cap=50 * PCT)
    epoch = gate_open(3)
    swa.quarterly_gate_check(False, epoch)
    sid = swa.promote(DENOM // 10, vault=501, epoch=epoch)
    epoch += HOLD
    swa.ledger.apply_due(epoch)
    if action == "demotion":
        swa.demote(sid, epoch)
        epoch += HOLD
        swa.ledger.apply_due(epoch)
    expected_live = action == "promotion"
    assert (sid in swa.own) == expected_live == (sid in swa.ledger.streams)

    # Governance queues a discretionary weight write, then one multisig vetoes it.
    pool = DENOM - sum(swa.own.values())
    w1 = swa.ledger.streams[CONSENSUS].weight
    gov_record = envelope(w1, swa.level(), epoch + HOLD, pool, 50 * PCT * pool // DENOM)
    swa.set_weight_records([(OPEN, gov_record)], epoch)
    assert swa.in_flight is None
    swa.cancel_pending_weight(epoch + 1)

    assert (sid in swa.own) == expected_live == (sid in swa.ledger.streams)
    for q in range(4, 12):
        assert swa.quarterly_gate_check(True, gate_open(q))
        swa.ledger.apply_due(gate_open(q) + HOLD)
        check_schedule(swa.ledger.ordered(), gate_open(q) + HOLD)
    assert swa.steps == 8
