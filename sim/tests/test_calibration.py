"""The model against mainnet, on the stored snapshot. No network access here."""

import json
import pathlib

import pytest

from backedstreams.run import live, snapshot
from backedstreams.schedule import ACTIVATION, W1_RECORD, W2_RECORD


@pytest.fixture(scope="module")
def now():
    return live(snapshot())


def test_the_model_holds_the_records_stored_in_f02():
    stored = {s["id"]: s["weight"] for s in snapshot()["f02"]["streams"]}
    for sid, record in ((1, W1_RECORD), (2, W2_RECORD)):
        assert stored[sid] == {
            "v_start": record.v_start,
            "slope": record.slope,
            "t_start": record.t_start,
            "floor": record.floor,
            "cap": record.cap,
        }
    assert stored[1]["t_start"] == ACTIVATION


def test_service_weight_matches_what_was_minted(now):
    """Explicit over total minted between two heights is the average w2 in between."""
    assert now["w2_observed"] == pytest.approx(now["w2_model"], rel=2e-5)


def test_service_accrual_since_activation_is_reproduced(now):
    """A constant block reward is an approximation, hence 0.5% of room. It lands within 0.1%."""
    assert abs(now["service_gap_pct"]) < 0.5


def test_fees_are_half_a_percent_of_volume(now):
    assert now["fees_usd"] == pytest.approx(0.005 * now["volume_usd"], rel=1e-4)


def test_shared_vectors_are_up_to_date():
    """solidity/EnvelopeVectors.sol must come from the current Python code."""
    from backedstreams import vectors

    before = vectors.OUT.read_text()
    vectors.main()
    assert vectors.OUT.read_text() == before


def test_snapshot_has_no_identity_in_it():
    """The refresh script sends no name, address or key; the snapshot keeps none either."""
    text = pathlib.Path(__file__).parent.parent.joinpath("calibration", "mainnet_snapshot.json").read_text()
    assert set(json.loads(text)) == {"taken_at", "f02", "fil_usd", "filecoin_pay_q1_to_date"}


def test_q2_measurement_reporting_and_hold_are_distinct():
    from backedstreams.schedule import (
        HOLD,
        epoch_utc,
        gate_open,
        measured_quarter_start,
        sra_quarter_start,
    )

    assert measured_quarter_start(2) == 6_733_254
    assert sra_quarter_start(2) == measured_quarter_start(3) == 6_996_228
    assert gate_open(2) == 7_025_028
    assert gate_open(2) + HOLD == 7_045_188
    assert epoch_utc(gate_open(2)) == "2027-04-30T03:54:00Z"
    assert epoch_utc(gate_open(2) + HOLD) == "2027-05-07T03:54:00Z"


def test_correcting_the_sra_anchor_changes_metadata_only():
    from dataclasses import replace

    from backedstreams.f02 import STEP, Call
    from backedstreams.schedule import (
        EPOCHS_PER_QUARTER,
        HOLD,
        SERVICE,
        gate_open,
        measured_quarter_start,
        service_step,
        solstice_ledger,
        sra_quarter_start,
    )

    corrected, old = solstice_ledger(), solstice_ledger()
    reward = int(snapshot()["f02"]["late"]["this_epoch_reward"])
    for q in range(2, 10):
        check = gate_open(q)
        assert check == ACTIVATION + q * EPOCHS_PER_QUARTER + 8_640 + 20_160
        sid, row = service_step(q - 1, q)
        assert sid == SERVICE and row.t_start == sra_quarter_start(q)
        legacy = replace(row, t_start=measured_quarter_start(q))
        for ledger, record in ((corrected, row), (old, legacy)):
            ledger.admit(Call(STEP, updates=((sid, record),)), check)
            ledger.award_span(check, check + EPOCHS_PER_QUARTER, reward)
        assert corrected.accrued == old.accrued
        assert corrected.total_burn == old.total_burn
        assert corrected.weights(check + HOLD) == old.weights(check + HOLD)


def test_wire_matches_rust_boundary_and_all_five_fields():
    from fractions import Fraction

    from backedstreams.f02 import DENOM, WeightRecord
    from backedstreams.wire import RUST_BOUNDARY, fixture, step_params

    boundary = WeightRecord(2**32, -(2**32 + 1), 65_536, 256, DENOM)
    assert step_params([(2**32, boundary)]) == RUST_BOUNDARY
    data = fixture(snapshot())
    for i, record in enumerate(data["records"]):
        fields = record["fields"]
        assert [f["python"] for f in fields] == ["v_start", "slope", "t_start", "floor", "cap"]
        assert [f["wire"] for f in fields] == ["uint64", "int64", "int64", "uint64", "uint64"]
        assert [f["scale"] for f in fields] == [DENOM, DENOM, 1, DENOM, DENOM]
        for f in fields:
            assert Fraction(f["pre_floor"]) // 1 == f["encoded"]
            assert f["observed_actor_value"] == (f["encoded"] if i < 2 else None)
    assert "/" in data["records"][-1]["fields"][1]["pre_floor"]
    assert data["records"][2]["fields"][2]["encoded"] == 6_996_228
    with pytest.raises(ValueError, match="wire range"):
        step_params([(2, WeightRecord(1, 0, 2**63, 1, 1))])
    with pytest.raises(ValueError, match="stream id out of wire range"):
        step_params([(-1, WeightRecord(1, 0, 0, 1, 1))])
