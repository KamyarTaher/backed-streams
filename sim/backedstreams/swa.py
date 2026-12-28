"""The Stream Weights Actor: what runs today, and the one change this design needs.

Today quarterlyGateCheck sends a batch with a single row, the new w2. If another stream has
taken room under the ceiling 1 - w1, that batch no longer fits and the gate reverts (FIP-0118
section 3.1.1). Two ways out are modelled:

  reserve   leave one full 5pp step unused at all times, so the old batch always fits
  ride      lend the residual to the open stream, and lower it in the same batch that raises w2

The open stream is one ordinary EXPLICIT stream that hosts many small ones in its share map. Its
record is a ramp that copies the slope of w1, scaled by rho. Between two gates it needs no write
at all, so the SetWeightRecords slot stays free for governance and the gate check never waits.

A hosted stream with a long record can be promoted to an f02 slot of its own. It then holds a
fixed share of the same envelope, so its record is the same ramp on a smaller scale, and it rides
in the same gate batch.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .f02 import (
    BURN,
    DENOM,
    REGISTER,
    REMOVE,
    SET,
    STEP,
    Call,
    F02Error,
    Ledger,
    WeightRecord,
)
from .schedule import (
    CONSENSUS,
    EPOCHS_PER_QUARTER,
    GATE_STEPS,
    HOLD,
    PCT,
    SERVICE,
    STEP_SIZE,
    gate_open,
    measured_quarter_start,
    service_level,
    service_step,
    solstice_ledger,
    sra_quarter_start,
)

OPEN = 100  # ids below 100 stay free for streams approved by FIP
REGISTRY = 9_000_100
MAX_OWN_SLOTS = 3  # consensus, service, open and three promoted leave two slots for FIP streams


class GateBlocked(Exception):
    """quarterlyGateCheck reverts. Nothing moves and the check can be sent again later."""


def scaled(value: int, share: int) -> int:
    """value * share, with share over DENOM, floored."""
    return value * share // DENOM


def bps(value: int) -> int:
    return value * (DENOM // 10_000)


def envelope(w1: WeightRecord, taken: int, start: int, rho: int, cap: int) -> WeightRecord:
    """The record of a stream that holds the share `rho` of the residual from `start` on.

    `taken` is the weight of every stream other than w1 that has priority: the w2 level in force
    from `start`, plus the cap of any stream approved by FIP.

    open(e) = floor(rho * R(start)) + floor(rho * |slope|) * (e - start), capped at
    min(cap, floor(rho * R(end of ramp))), with R(e) = 1 - w1(e) - taken. Both terms are floored,
    so open(e) <= rho * R(e) <= R(e) at every epoch while w1 falls and the others stay put. Two
    records with shares a and b of the same envelope add up to at most the one with share a + b.
    """
    if not 0 <= rho <= DENOM:
        raise ValueError("rho must be between 0 and 1")
    room_now = DENOM - w1.at(start) - taken
    room_end = DENOM - w1.floor - taken
    if room_end <= 0 or room_now < 0:
        return WeightRecord(0, 0, start, 0, 0)
    top = min(cap, scaled(room_end, rho))
    first = min(top, scaled(room_now, rho))
    slope = scaled(-w1.slope, rho) if w1.slope < 0 else 0
    if first >= top or slope == 0:
        return WeightRecord(first, 0, start, first, first)
    return WeightRecord(first, slope, max(start, w1.t_start), first, top)


@dataclass
class SWA:
    ledger: Ledger
    rho_bps: int = 5_000
    cap: int = 5 * PCT
    policy: str = "ride"  # "ride", "reserve" or "today"
    steps: int = 0
    last_checked: int = 1
    pending_weight_until: int = 0
    launched: bool = False
    own: dict[int, int] = field(default_factory=dict)  # promoted stream -> share of the envelope, over DENOM
    next_id: int = OPEN + 1
    in_flight: tuple[str, int, int] | None = None  # (promotion or demotion, stream id, share)
    log: list = field(default_factory=list)

    # ---- records -------------------------------------------------------------------------

    def level(self) -> int:
        return service_level(self.steps)

    def _priority(self, w2_level: int) -> int:
        """w2 plus every stream approved by FIP, counted at the most it can ever take."""
        mine = {CONSENSUS, SERVICE, OPEN, *self.own}
        return w2_level + sum(s.weight.cap for s in self.ledger.streams.values() if s.id not in mine)

    def _record(self, start: int, w2_level: int, share: int) -> WeightRecord:
        w1 = self.ledger.streams[CONSENSUS].weight
        taken, rho, cap = self._priority(w2_level), scaled(bps(self.rho_bps), share), scaled(self.cap, share)
        if self.policy == "reserve":
            held = STEP_SIZE if self.steps < GATE_STEPS else 0
            value = min(cap, scaled(max(0, DENOM - w1.at(start) - taken - held), rho))
            return WeightRecord(value, 0, start, value, value)
        return envelope(w1, taken, start, rho, cap)

    def open_records(self, start: int, w2_level: int) -> list[tuple[int, WeightRecord]]:
        """The hosting stream and every promoted one, as they must stand from `start` on."""
        rows = [(OPEN, DENOM - sum(self.own.values()))] + sorted(self.own.items())
        return [(sid, self._record(start, w2_level, share)) for sid, share in rows]

    def _quiet(self, epoch: int) -> None:
        """New streams are only written in the stretch between a gate check and the next one. A
        registration or a SetWeightRecords write still in its hold would make that check revert."""
        self.ledger.apply_due(epoch)  # f02 does this at every block
        if self.steps < GATE_STEPS and epoch + HOLD >= sra_quarter_start(self.last_checked + 1):
            raise F02Error("too close to the next gate check: a pending write would block it")
        if epoch < self.pending_weight_until:
            raise F02Error("another weight write is in its hold")

    # ---- once, by FIP and both multisigs -------------------------------------------------

    def register_open(self, epoch: int) -> None:
        self._quiet(epoch)
        start = epoch + HOLD
        record = self._record(start, self.level(), DENOM)
        self.ledger.admit(
            Call(REGISTER, OPEN, weight=record, writer=REGISTRY, shares=((BURN, DENOM),), activation=start), epoch
        )
        self.launched = True

    def set_weight_records(self, updates, epoch: int) -> None:
        self.ledger.admit(Call(SET, updates=tuple(updates)), epoch)
        self.pending_weight_until = epoch + HOLD
        self.in_flight = None

    # ---- automatic, no FIP ---------------------------------------------------------------

    def promote(self, share: int, vault: int, epoch: int) -> int:
        """Give a hosted stream its own slot, carved out of the hosting stream's share.

        Two writes, in this order and due at the same epoch: lower the hosting stream, then
        register the new one in the room that frees.
        """
        self._quiet(epoch)
        if len(self.own) >= MAX_OWN_SLOTS:
            raise F02Error("no own slot left")
        if not DENOM // 10 <= share <= DENOM // 4:
            raise F02Error("a promotion requires 10% to 25% of the whole envelope")
        if share + sum(self.own.values()) > DENOM // 2:
            raise F02Error("the hosting stream keeps at least half of the envelope")
        sid, start = self.next_id, epoch + HOLD
        record = self._record(start, self.level(), share)
        if not record.v_start:
            return 0  # no capacity: no id consumed and no held write
        pool = DENOM - sum(self.own.values()) - share
        self.set_weight_records([(OPEN, self._record(start, self.level(), pool))], epoch)
        self.ledger.admit(
            Call(REGISTER, sid, weight=record, writer=REGISTRY,
                 shares=((vault, DENOM),), activation=start),
            epoch,
        )
        self.own[sid] = share
        self.next_id += 1  # ids are never used twice
        self.in_flight = ("promotion", sid, share)
        return sid

    def demote(self, sid: int, epoch: int) -> None:
        """Close an own slot. Its share goes back to the hosting stream at the same epoch."""
        self._quiet(epoch)
        share = self.own[sid]
        self.ledger.admit(Call(REMOVE, sid), epoch)
        pool = DENOM - sum(self.own.values()) + share
        self.set_weight_records([(OPEN, self._record(epoch + HOLD, self.level(), pool))], epoch)
        del self.own[sid]
        self.in_flight = ("demotion", sid, share)

    # ---- either multisig alone -----------------------------------------------------------

    def cancel_pending_weight(self, epoch: int) -> None:
        """Cancels the weight write and the other half of the same action with it.

        Leaving the other half in place would be a trap. A registration whose room was cancelled
        is dropped by f02, the SWA would still list the stream, and the next gate batch would name
        a stream that does not exist. f02 rejects such a batch, so every later gate would revert.
        """
        due = self.pending_weight_until
        self.ledger.cancel(SET, None, epoch)
        self.pending_weight_until = 0
        if self.in_flight and epoch < due:
            kind, sid, share = self.in_flight
            if kind == "promotion":
                self.ledger.cancel(REGISTER, sid, epoch)
                del self.own[sid]
            else:
                self.ledger.cancel(REMOVE, sid, epoch)
                self.own[sid] = share
        self.in_flight = None

    def cancel_pending(self, sid: int, op: str, epoch: int) -> bool:
        """Symmetric paired veto for the per-stream half of an in-flight promotion or demotion.

        Without this, cancelling REGISTER alone leaves a ghost in `own` that breaks the next gate,
        and cancelling REMOVE alone leaves a live stream outside `own` so the next gate overflows 1.
        """
        due = self.pending_weight_until
        found = self.ledger.cancel(op, sid, epoch)
        if self.in_flight and epoch < due:
            kind, target, share = self.in_flight
            expected = REGISTER if kind == "promotion" else REMOVE
            if op == expected and sid == target:
                self.ledger.cancel(SET, None, epoch)
                self.pending_weight_until = 0
                if kind == "promotion":
                    del self.own[sid]
                else:
                    self.own[sid] = share
                self.in_flight = None
        return found

    # ---- permissionless ------------------------------------------------------------------

    def quarterly_gate_check(self, passed: bool, epoch: int) -> bool:
        """`passed` stands for AggregatedFPV(Q) >= target. Reverts leave every counter as it was."""
        self.ledger.apply_due(epoch)  # f02 does this at every block
        quarter = self.last_checked + 1
        if self.steps >= GATE_STEPS:
            raise GateBlocked("all steps taken")
        if epoch < gate_open(quarter):
            raise GateBlocked("volume not bound yet")
        if epoch < self.pending_weight_until:
            raise GateBlocked("a SetWeightRecords write is in its hold")
        if passed:
            after = self.steps + 1
            updates = [service_step(after, quarter)]
            if self.launched and self.policy == "ride":
                updates += self.open_records(epoch + HOLD, service_level(after))
            try:
                self.ledger.admit(Call(STEP, updates=tuple(updates)), epoch)
            except F02Error as error:
                raise GateBlocked(str(error)) from error
            self.steps = after
        self.last_checked = quarter
        self.log.append((quarter, passed, self.steps, epoch))
        return passed


def usable_budget(passes, quarters: int, policy: str, rho_bps: int = 10_000, cap: int = DENOM) -> list[dict]:
    """Weight open to new streams, per quarter, for a gate outcome path.

    ride:    the whole residual times rho, read from the ledger the policy produces
    reserve: the residual less one full step, never negative, times rho
    """
    ledger = solstice_ledger()
    swa = SWA(ledger, policy="today")
    rows = []
    samples = 366
    for quarter in range(1, quarters + 1):
        values, residuals = [], []
        for i in range(samples):
            epoch = measured_quarter_start(quarter) + i * EPOCHS_PER_QUARTER // samples
            if swa.steps < GATE_STEPS and swa.last_checked + 1 < quarter and epoch >= gate_open(swa.last_checked + 1):
                swa.quarterly_gate_check(passes(swa.last_checked + 1), epoch)
            ledger.apply_due(epoch)
            residual = ledger.residual(epoch)
            if policy == "ride":
                room = residual
            else:
                room = max(0, residual - (STEP_SIZE if swa.steps < GATE_STEPS else 0))
            values.append(min(cap, scaled(room, bps(rho_bps))))
            residuals.append(residual)
        rows.append(
            {
                "quarter": quarter,
                "w2_end": ledger.weights(measured_quarter_start(quarter + 1) - 1)[SERVICE] / PCT,
                "residual_mean": sum(residuals) / samples / PCT,
                "mean": sum(values) / samples / PCT,
                "low": min(values) / PCT,
                "high": max(values) / PCT,
            }
        )
    return rows
