"""Reproducible WeightRecord fields, integer encoding and independent reference bytes."""

from __future__ import annotations

from dataclasses import astuple
from fractions import Fraction

from .f02 import DENOM, WeightRecord
from .schedule import (
    HOLD,
    PCT,
    W1_RECORD,
    W2_RECORD,
    gate_open,
    measured_quarter_start,
    service_step,
    sra_quarter_start,
)
from .swa import OPEN, envelope

SOLSTICE = "7fb7b4eda6d0718dcad70f0603af5484d144a966"
# Content-addressed Git blobs of the local Rust snapshot. No parent commit was supplied.
RUST = {
    "actors/reward/src/state.rs": "e436ce824c8773e042d8e9b80ef7d2d39cca30ce",
    "actors/reward/src/streams/weights.rs": "2d098469a37534f31c15f3d47a010b0bb67abf3d",
    "actors/reward/tests/types_test.rs": "cef00d669e5f8da65515f03cc8c9cd7868760ab6",
}
RUST_BOUNDARY = "8181821b0000000100000000851b00000001000000003b00000001000000001a000100001901001b0de0b6b3a7640000"
FIELDS = (
    ("v_start", "vStart", "u64", "weight"),
    ("slope", "slope", "i64", "weight/epoch"),
    ("t_start", "tStart", "ChainEpoch (i64)", "epoch"),
    ("floor", "floor", "u64", "weight"),
    ("cap", "cap", "u64", "weight"),
)


def _integer(n: int) -> bytes:
    """Shortest-form DAG-CBOR integer, as written by FVMRewards._writeHead."""
    major, magnitude = (0, n) if n >= 0 else (32, -1 - n)
    if magnitude < 24:
        return bytes([major + magnitude])
    for tag, width in enumerate((1, 2, 4, 8), 24):
        if magnitude < 1 << (8 * width):
            return bytes([major + tag]) + magnitude.to_bytes(width, "big")
    raise OverflowError(n)


def _record(record: WeightRecord) -> bytes:
    values = astuple(record)
    for (_, _, kind, _), value in zip(FIELDS, values, strict=True):
        low = 0 if kind == "u64" else -(1 << 63)
        if not low <= value < low + (1 << 64):
            raise ValueError("WeightRecord field out of wire range")
    return b"\x85" + b"".join(map(_integer, values))


def step_params(rows: list[tuple[int, WeightRecord]]) -> str:
    # [[ [id, [v_start, slope, t_start, floor, cap]], ... ]]
    if len(rows) > 8:
        raise ValueError("at most eight streams")
    for sid, _ in rows:
        if not 0 <= sid < (1 << 64):
            raise ValueError("stream id out of wire range")
    body = b"".join(b"\x82" + _integer(sid) + _record(record) for sid, record in rows)
    return (bytes([0x81, 0x80 + len(rows)]) + body).hex()


def q2_batch() -> list[tuple[int, WeightRecord]]:
    service = service_step(1, 2)
    start = gate_open(2) + HOLD
    # 3,333 bps exercises non-integral slope and start values before flooring.
    record = envelope(W1_RECORD, service[1].v_start, start, 3333 * DENOM // 10_000, 5 * PCT)
    return [service, (OPEN, record)]


def fixture(snapshot: dict) -> dict:
    observed = {s["id"]: s["weight"] for s in snapshot["f02"]["streams"]}
    batch = q2_batch()
    anchor = sra_quarter_start(2)
    start = gate_open(2) + HOLD
    rho = Fraction(3333, 10_000)
    initial = rho * (DENOM - W1_RECORD.at(start) - batch[0][1].v_start)
    raw = (initial, -W1_RECORD.slope * rho, start, initial, 5 * PCT)
    records = []
    for name, sid, r, before in (
        ("consensus_at_activation", 1, W1_RECORD, astuple(W1_RECORD)),
        ("service_at_activation", 2, W2_RECORD, astuple(W2_RECORD)),
        ("q2_service_step", 2, batch[0][1], astuple(batch[0][1])),
        ("q2_open_example", OPEN, batch[1][1], raw),
    ):
        actual = observed[sid] if name.endswith("_at_activation") else {}
        records.append(
            {
                "case": name,
                "stream_id": sid,
                "record_cbor_hex": _record(r).hex(),
                "fields": [
                    {
                        "python": key,
                        "solidity": sol,
                        "solidity_type": "Epoch (uint64)" if key == "t_start" else "int256",
                        "rust": key,
                        "rust_type": kind,
                        "wire": "uint64" if kind == "u64" else "int64",
                        "unit": unit,
                        "scale": 1 if unit == "epoch" else DENOM,
                        "pre_floor": str(pre),
                        "encoded": value,
                        "observed_actor_value": actual.get(key),
                    }
                    for (key, sol, kind, unit), pre, value in zip(FIELDS, before, astuple(r), strict=True)
                ],
            }
        )
    return {
        "solstice_revision": SOLSTICE,
        "solidity_encoder": "src/lib/FVMRewards.sol::_writeRecord",
        "rust_repo": "filecoin-project/builtin-actors",
        "rust_revision_git_blobs": RUST,
        "rust_commit": None,
        "network_bundle": None,
        "source_note": "Local source blobs pin the Rust revision by file. No commit or bundle manifest supplied.",
        "mainnet_f02_code_cid": "bafk2bzacea5ga7xnnqnr6e4nqjgtijd3ifkglxd3scclhvuzawlymjzda4sgu",
        "code_observed_epoch": 6_669_796,
        "streams_root": snapshot["f02"]["late"]["streams_root"],
        "observed_height": snapshot["f02"]["late"]["height"],
        "note": "Observed records are already integers. Null indicates a modeled record without an actor receipt.",
        "q2": {
            "measured_start": measured_quarter_start(2),
            "reporting_anchor": anchor,
            "gate_check": gate_open(2),
            "hold_expires": start,
            "first_effective_epoch": start,
            "example_rho_bps": 3333,
            "step_params_cbor_hex": step_params(batch),
        },
        "rust_step_boundary_cbor_hex": RUST_BOUNDARY,
        "records": records,
    }
