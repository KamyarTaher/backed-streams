"""T1, T2, T3 and T16: the open stream borrows only what would burn, and gives way to everything else.

Setting. w1 is any record that falls or stands still, with any level, slope, floor and cap. w2 is
the level the gate writes, F the sum of the caps of all streams approved by FIP, rho and cap any two
shares between 0 and 1. The write lands at `start`, and `ahead` more epochs pass, without limit. All
of them are integers over 1e18, as f02 stores them, and every rounding of the code is included.
"""

from __future__ import annotations

import z3

from backedstreams import swa
from backedstreams.f02 import DENOM, STEP, Call, Distribution, F02Error, Stream, WeightRecord
from backedstreams.schedule import (
    CONSENSUS,
    EPOCHS_PER_DAY,
    EPOCHS_PER_QUARTER,
    HOLD,
    PCT,
    SERVICE,
    W1_SLOPE,
    gate_open,
    service_level,
    service_step,
    solstice_ledger,
)

from .engine import Num, Proof, ProofError, Run, facts, finding, integers, term, theorem, twin

LAST_RETURN = "return WeightRecord(first, slope, start, first, top)"
WAIT_FOR_THE_RAMP = "return WeightRecord(first, slope, max(start, w1.t_start), first, top)"


class Setting:
    """Every input `envelope` can be given, and one arbitrary later epoch."""

    names = "level slope ramp floor ceiling w2 fip rho cap elapsed ahead"

    def __init__(self):
        for name, number in zip(self.names.split(), integers(self.names), strict=True):
            setattr(self, name, number)
        self.w1 = WeightRecord(self.level, self.slope, self.ramp, self.floor, self.ceiling)
        self.start = self.ramp + self.elapsed
        self.taken = self.w2 + self.fip
        self.valid = facts(
            0 <= self.floor, self.floor <= self.level, self.level <= self.ceiling, self.ceiling <= DENOM,
            self.slope <= 0, self.ramp >= 0, self.start >= 0, self.ahead >= 0, self.w2 >= 0, self.fip >= 0,
            0 <= self.rho, self.rho <= DENOM, 0 <= self.cap, self.cap <= DENOM,
        )  # fmt: skip
        self.ramp_has_begun = facts(self.elapsed >= 0)

    def run(self, module):
        """The record the code writes, then what f02 reads from it and from w1 at the later epoch."""

        def code():
            record = module.envelope(self.w1, self.taken, self.start, self.rho, self.cap)
            record.validate()  # f02's own check on a record; it raises if the record is malformed
            epoch = self.start + self.ahead
            return record.at(epoch), DENOM - self.w1.at(epoch) - self.taken, DENOM - self.w1.at(self.start) - self.taken

        return code

    def replay(self, module, says):
        """Feed the counterexample to plain Python: the broken file must fail, the real one must not."""

        def check(read):
            n = {name: read(getattr(self, name)) for name in self.names.split()}
            broken, sound = plain(module, n), plain(swa, n)
            if says(*broken, n) is None or says(*sound, n) is not None:
                raise ProofError(f"the counterexample does not replay: {n}")
            return says(*broken, n)

        return check


def plain(module, n: dict) -> tuple[int, int]:
    """The same call with ordinary integers: the open weight and the room, `ahead` epochs later."""
    w1 = WeightRecord(n["level"], n["slope"], n["ramp"], n["floor"], n["ceiling"])
    start, taken = n["ramp"] + n["elapsed"], n["w2"] + n["fip"]
    epoch = start + n["ahead"]
    return module.envelope(w1, taken, start, n["rho"], n["cap"]).at(epoch), DENOM - w1.at(epoch) - taken


def on(claims):
    """An exception on any path breaks the theorem. It is never a case to skip."""

    def check(path):
        return [(f"raised {path.error!r}", False)] if path.error is not None else claims(*path.value)

    return check


def le(a, b):
    return term(a) <= term(b)


# ---- T1 --------------------------------------------------------------------------------------


def out_of_the_way(open_, room, _):
    return [("open <= max(0, 1 - w1 - w2 - F)", z3.Or(le(open_, 0), le(open_, room)))]


def blocks(open_, room, n):
    if open_ > max(0, room):
        return f"the weights pass 1 by {open_ - max(0, room)} atto, {n['ahead']} epochs after the write"


def never_blocks(proof: Proof, module, given=()) -> None:
    s = Setting()
    proof.prove_code("priority", s.run(module), [*s.valid, *given], on(out_of_the_way))


@theorem(1, "The service stream is never blocked or cut", "swa.envelope")
def zero_blocking(proof: Proof) -> None:
    """At every epoch from the write on, open <= max(0, 1 - w1 - w2 - F). So any gate batch f02 would
    accept without the open stream, it accepts with it. This needs the w1 ramp to have begun by the
    time the write lands, as it has on mainnet: see F1."""
    s = Setting()
    never_blocks(proof, swa, s.ramp_has_begun)

    for name, edit in {
        "slope rounded up instead of down": (
            "slope = scaled(-w1.slope, rho)", "slope = 1 + scaled(-w1.slope, rho)"),
        "w2 and F left out of the room": (
            "room_now = DENOM - w1.at(start) - taken", "room_now = DENOM - w1.at(start)"),
    }.items():  # fmt: skip
        broken = twin(swa, edit)
        proof.refute_code(name, s.run(broken), [*s.valid, *s.ramp_has_begun], on(out_of_the_way), s.replay(broken, blocks))

    finding(
        proof,
        "F1. The gate lands before the w1 ramp begins",
        swa,
        never_blocks,
        [(LAST_RETURN, WAIT_FOR_THE_RAMP)],
        a_gate_before_the_ramp,
    )


def a_gate_before_the_ramp() -> str:
    """A FIP announces a new w1 ramp 60 days ahead. The next gate passes before the ramp begins, with
    3 points in the open stream."""
    gate = gate_open(5)
    ledger = solstice_ledger()
    actor = swa.SWA(ledger, rho_bps=5_000, cap=5 * PCT, steps=2, last_checked=4, launched=True)
    ramp = gate + HOLD + 60 * EPOCHS_PER_DAY
    level = DENOM - service_level(3) - PCT  # one point of room once this gate has landed
    ledger.streams[CONSENSUS] = Stream(CONSENSUS, WeightRecord(level, -W1_SLOPE, ramp, 50 * PCT, level))
    ledger.streams[SERVICE].weight = WeightRecord.constant(service_level(2))
    ledger.streams[swa.OPEN] = Stream(swa.OPEN, WeightRecord.constant(3 * PCT), Distribution(swa.REGISTRY))
    ledger.accrued[swa.OPEN] = 0
    refused = []
    for attempt in (
        lambda: actor.quarterly_gate_check(True, gate),
        lambda: ledger.admit(Call(STEP, updates=(service_step(3, 5),)), gate),  # what the contract falls back to
    ):
        try:
            attempt()
        except (swa.GateBlocked, F02Error) as error:
            refused.append(str(error).split("is invalid: ")[-1])
    if len(refused) != 2:
        raise ProofError("F1 no longer replays on the gate")
    return f"at the default rho and cap f02 refuses the batch ({refused[0]}), and then the service row alone as well"


# ---- T2 --------------------------------------------------------------------------------------


@theorem(2, "The weights never pass 1, and the cap holds", "swa.envelope, f02.WeightRecord")
def conservation(proof: Proof) -> None:
    """If w1 + w2 + F fits when the write lands, then w1(e) + w2(e) + F(e) + open(e) <= 1 and
    0 <= open(e) <= cap at every later epoch, for any w2(e) up to its level and any F(e) up to F.
    f02 accepts the record as well formed on every path. Same condition on the ramp as T1."""
    s = Setting()
    w2_now, fip_now = integers("w2_now F_now")
    below = facts(0 <= w2_now, w2_now <= s.w2, 0 <= fip_now, fip_now <= s.fip)

    def claims(open_, room, room_at_start):
        used = DENOM - s.taken - room + w2_now + fip_now + open_  # w1 + w2 + F + open, as f02 adds them
        return [
            ("sum <= 1", z3.Implies(le(0, room_at_start), le(used, DENOM))),
            ("open >= 0", le(0, open_)),
            ("open <= cap", le(open_, s.cap)),
        ]

    given = [*s.valid, *s.ramp_has_begun, *below]
    proof.prove_code("envelope", s.run(swa), given, on(claims))

    def passes(open_, room, n):
        if open_ > n["cap"]:
            return f"open passes its cap by {open_ - n['cap']} atto"
        return blocks(open_, room, n) if room >= 0 else None

    for name, edit in {
        "cap taken as a floor": ("top = min(cap, scaled(room_end, rho))", "top = max(cap, scaled(room_end, rho))"),
        "ramp that never stops": ("first, top)", "first, DENOM)"),
    }.items():
        broken = twin(swa, edit)
        proof.refute_code(name, s.run(broken), given, on(claims), s.replay(broken, passes))


# ---- T3 --------------------------------------------------------------------------------------


@theorem(3, "At least 1 - rho of the spare weight keeps burning", "swa.envelope")
def lending_ratio(proof: Proof) -> None:
    """Let R(e) = 1 - w1(e) - w2 - F be the weight that would burn without open streams. At every
    epoch open(e) <= rho * R(e), so the burn keeps at least (1 - rho) * R(e). Exact, in integers,
    with the same condition on the ramp as T1."""
    s = Setting()

    def claims(open_, room, room_at_start):
        fits = le(0, room_at_start)
        return [
            ("open <= rho * R", z3.Implies(fits, le(open_ * DENOM, s.rho * room))),
            ("burn >= (1 - rho) * R", z3.Implies(fits, le((DENOM - s.rho) * room, (room - open_) * DENOM))),
        ]

    given = [*s.valid, *s.ramp_has_begun]
    proof.prove_code("lending", s.run(swa), given, on(claims))

    def too_much(open_, room, n):
        if room >= 0 and open_ * DENOM > n["rho"] * room:
            return f"{open_ * DENOM - n['rho'] * room} parts in 1e36 over rho * R, {n['ahead']} epochs after the write"

    for name, edit in {
        "starting weight taken from the end of the ramp": (
            "first = min(top, scaled(room_now, rho))", "first = min(top, scaled(room_end, rho))"),
        "slope of w1 copied without rho": ("slope = scaled(-w1.slope, rho)", "slope = scaled(-w1.slope, DENOM)"),
    }.items():  # fmt: skip
        broken = twin(swa, edit)
        proof.refute_code(name, s.run(broken), given, on(claims), s.replay(broken, too_much))


# ---- T16 -------------------------------------------------------------------------------------


@theorem(16, "Promoted streams share one envelope", "swa.SWA.open_records")
def one_envelope(proof: Proof) -> None:
    """However the envelope is split between the hosting stream and up to three promoted ones, their
    records together stay under rho * R(e) and under cap at every epoch. The room they are given is
    what w2 and every stream approved by FIP leave. Same condition on the ramp as T1.

    `open_records` runs as it is. Its calls to `envelope` are answered with any weight that T2 and T3
    allow, and the conditions those two theorems need are proved at each call.
    """
    proof.prove_code("split", *split_in_four())
    everything = ("scaled(self.cap, share)", "self.cap")
    proof.refute_code("each stream may use the whole cap", *split_in_four(everything), replay=whole_cap_each(everything))


def split_in_four(*edits):
    s = Setting()
    rho_bps, room = integers("rho_bps room")  # room is R at some epoch from the write on
    shares = integers("share_a share_b share_c")
    given = [*s.valid, *s.ramp_has_begun, *facts(0 <= rho_bps, rho_bps <= 10_000, 0 <= room, room <= DENOM)]
    given += facts(*(0 <= share for share in shares), sum(shares) <= DENOM)
    module, calls = twin(swa, *edits), []

    class AnyWeight:
        """What T2 and T3 say about a record, and nothing more."""

        def __init__(self, w1, taken, start, rho, cap):
            calls.append((taken, start, rho, cap))
            self.weight = Num(z3.FreshInt("weight"))
            for fact in facts(0 <= self.weight, self.weight <= cap, self.weight * DENOM <= rho * room):
                Run.current().learn(fact)

    module.envelope = AnyWeight

    def code():
        calls.clear()
        ledger = solstice_ledger()
        ledger.streams[CONSENSUS].weight = s.w1
        ledger.streams[3] = Stream(3, WeightRecord(s.fip, 0, 0, s.fip, s.fip))  # approved by FIP
        actor = module.SWA(ledger, rho_bps=rho_bps, cap=s.cap, own=dict(zip((101, 102, 103), shares, strict=True)))
        rows = actor.open_records(s.start, s.w2)
        if [sid for sid, _ in rows] != [swa.OPEN, 101, 102, 103]:
            raise ProofError("the gate batch does not carry one row per open stream")
        return sum(record.weight for _, record in rows), list(calls)

    def claims(total, asked):
        yield "sum <= rho * R", le(total * 10_000, rho_bps * room)
        yield "sum <= cap", le(total, s.cap)
        for taken, start, rho, cap in asked:
            yield "room left by w2 and F", term(taken) == term(s.taken)
            yield "same epoch for every row", term(start) == term(s.start)
            yield "rho in range", z3.And(le(0, rho), le(rho, DENOM))
            yield "cap in range", z3.And(le(0, cap), le(cap, DENOM))

    return code, given, on(claims)


def whole_cap_each(*edits):
    def check(_):
        held = []
        for module in (twin(swa, *edits), swa):
            epoch = gate_open(9) + HOLD
            actor = module.SWA(solstice_ledger(), rho_bps=10_000, cap=5 * PCT, own={101: DENOM // 4, 102: DENOM // 4})
            rows = actor.open_records(epoch, service_level(0))
            held.append(sum(record.at(epoch + EPOCHS_PER_QUARTER) for _, record in rows))
        if not held[0] > 5 * PCT >= held[1]:
            raise ProofError(f"the split does not replay: {held}")
        return f"three streams hold {held[0] / PCT:g} points together under a ceiling of 5"

    return check
