"""FIP-0118 on mainnet: the two live streams, the quarter calendar and the volume gate.

The weight records are the ones stored in f02 today (see calibration/mainnet_snapshot.json).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .f02 import DENOM, STEP, Call, Distribution, Ledger, Stream, WeightRecord

PCT = DENOM // 100

ACTIVATION = 6_470_280  # 2026-10-19 13:00 UTC
ACTIVATION_UTC = datetime(2026, 10, 19, 13, tzinfo=UTC)
SECONDS_PER_EPOCH = 30
EPOCHS_PER_QUARTER = 262_974
CALIBRATION_QUARTER = 2_880
POST_PERIOD = 8_640  # 3 days
VERIFICATION_WINDOW = 20_160  # 7 days
HOLD = 20_160  # 7 days, enforced by f02
EPOCHS_PER_DAY = 2_880

CONSENSUS, SERVICE = 1, 2
SRA, ORCHESTRATOR = 3_835_939, 3_825_491  # labels only

W1_FLOOR = 50 * PCT
W1_SLOPE = 190_132_864_846
W1_RECORD = WeightRecord(95 * PCT, -W1_SLOPE, ACTIVATION, W1_FLOOR, 95 * PCT)
W2_RECORD = WeightRecord(5 * PCT, W1_SLOPE, ACTIVATION, 5 * PCT, 10 * PCT)

GATE_STEPS = 8
STEP_SIZE = 5 * PCT


def epoch_utc(epoch: int) -> str:
    at = ACTIVATION_UTC + timedelta(seconds=(epoch - ACTIVATION) * SECONDS_PER_EPOCH)
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def measured_quarter_start(quarter: int) -> int:
    """First epoch whose settlements count toward Q, including bootstrap Q1."""
    return ACTIVATION + (quarter - 1) * EPOCHS_PER_QUARTER


def sra_quarter_start(quarter: int) -> int:
    """Solstice ServiceRewardsActor._quarterStart(q) opens reporting for Q."""
    return ACTIVATION + quarter * EPOCHS_PER_QUARTER


# Compatibility for callers that used the old measured-period helper.
quarter_start = measured_quarter_start


def gate_open(quarter: int) -> int:
    """First epoch at which the check for `quarter` can run: its volume has just been bound."""
    return sra_quarter_start(quarter) + POST_PERIOD + VERIFICATION_WINDOW


def service_level(steps: int) -> int:
    """w2 after `steps` passed gates, on the 5pp grid."""
    return (steps + 2) * STEP_SIZE


def gate_target_usd(steps: int) -> float:
    return 3_500 * 2.7**steps


def solstice_ledger(epoch: int = ACTIVATION) -> Ledger:
    """f02 as the nv29 migration left it."""
    ledger = Ledger(HOLD)
    ledger.streams = {
        CONSENSUS: Stream(CONSENSUS, W1_RECORD),
        SERVICE: Stream(SERVICE, W2_RECORD, Distribution(SRA, {ORCHESTRATOR: DENOM})),
    }
    ledger.accrued = {SERVICE: 0}
    ledger.apply_due(epoch)
    return ledger


def service_step(steps_after: int, quarter: int) -> tuple[int, WeightRecord]:
    """The service record the live SWA writes when a gate passes."""
    level = service_level(steps_after)
    return SERVICE, WeightRecord(level, 0, sra_quarter_start(quarter), level, level)


SCENARIOS = {
    "every gate passes": lambda quarter: True,
    "every other gate passes": lambda quarter: quarter % 2 == 0,
    "no gate passes": lambda quarter: False,
}

__all__ = [name for name in globals() if name.isupper()] + [
    "quarter_start",
    "measured_quarter_start",
    "sra_quarter_start",
    "epoch_utc",
    "gate_open",
    "service_level",
    "gate_target_usd",
    "solstice_ledger",
    "service_step",
    "Call",
    "STEP",
]
