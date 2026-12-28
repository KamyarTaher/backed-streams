"""Integer-exact model of the stream engine inside f02 (FIP-0118 section 2.4).

Written from the Rust source of the reward actor (builtin-actors, actors/reward/src/streams).
Every check below keeps the order and the rounding of the original, so a write this model
accepts is a write f02 accepts. tests/test_f02_vectors.py replays the actor's own test cases.

Amounts are attoFIL integers and weights are integers over DENOM. No floats in this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Iterable

DENOM = 10**18
MAX_STREAMS = 8
MAX_RECIPIENTS = 64
MAX_PAYABLE_ROWS_PER_STREAM = 2 * MAX_RECIPIENTS
MAX_TOMBSTONE_ROWS = 256
MAX_PENDING_WRITES = MAX_STREAMS * 3 + 2
EPOCH_MAX = 2**63 - 1
BURN = 99  # f099

SET, STEP, REGISTER, REMOVE, SET_DISTRIBUTION = (
    "SetWeightRecords",
    "StepWeightRecords",
    "RegisterStream",
    "RemoveStream",
    "SetDistribution",
)
SCHEDULE_WIDE = {SET, STEP}


class F02Error(Exception):
    """The call aborts and leaves the state as it was."""


class Stranded(F02Error):
    """A queued write lost something it needed. At application it is dropped, not fatal."""


def ensure(ok: bool, message: str) -> None:
    if not ok:
        raise F02Error(message)


def tdiv(a: int, b: int) -> int:
    """Integer division that truncates toward zero, as Rust does."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


@dataclass(frozen=True)
class WeightRecord:
    """clamp(v_start + slope * (epoch - t_start), floor, cap)"""

    v_start: int
    slope: int
    t_start: int
    floor: int
    cap: int

    def at(self, epoch: int) -> int:
        value = self.v_start + self.slope * (epoch - self.t_start)
        return max(min(value, self.cap), self.floor)

    def validate(self) -> None:
        ensure(self.floor <= self.cap, "weight floor exceeds cap")
        ensure(self.v_start >= self.floor, "weight v_start is below floor")
        ensure(self.v_start <= self.cap, "weight v_start exceeds cap")
        ensure(0 <= self.floor and self.cap <= DENOM, "weight cap exceeds DENOM")

    def breakpoints(self, start: int) -> set[int]:
        """Epochs at or after `start` where this record can change regime."""
        out = {start}
        if self.t_start >= start:
            out.add(self.t_start)
        if self.slope != 0:

            def crossing(bound: int) -> None:
                q = tdiv(bound - self.v_start, self.slope)
                for offset in (-1, 0, 1):
                    epoch = self.t_start + q + offset
                    if start <= epoch <= EPOCH_MAX:
                        out.add(epoch)

            crossing(self.cap if self.slope > 0 else self.floor)
            if start < self.t_start:
                crossing(self.floor if self.slope > 0 else self.cap)
        last = max(out)
        if last < EPOCH_MAX:
            out.add(last + 1)
        out.add(EPOCH_MAX)
        return out

    @staticmethod
    def constant(value: int, t_start: int = 0) -> "WeightRecord":
        return WeightRecord(value, 0, t_start, value, value)


@dataclass
class Distribution:
    """Recipient state of an EXPLICIT stream. Shares never hold an f099 row."""

    writer: int
    shares: dict[int, int] = field(default_factory=dict)
    payable: dict[int, int] = field(default_factory=dict)
    claimed: dict[int, int] = field(default_factory=dict)

    def share_total(self) -> int:
        return sum(self.shares.values())


@dataclass
class Stream:
    id: int
    weight: WeightRecord
    distribution: Distribution | None = None  # None means IMPLICIT, paid to the block winner


@dataclass(frozen=True)
class Call:
    op: str
    id: int | None = None
    updates: tuple[tuple[int, WeightRecord], ...] = ()
    weight: WeightRecord | None = None
    writer: int | None = None
    shares: tuple[tuple[int, int], ...] | None = None
    activation: int | None = None

    @property
    def key(self) -> tuple[int | None, str]:
        return (None if self.op in SCHEDULE_WIDE else self.id, self.op)


@dataclass(frozen=True)
class Pending:
    call: Call
    effective: int


@dataclass(frozen=True)
class Award:
    block_reward: int
    miner: int
    accrued: dict[int, int]
    burn: int


def admit_shares(rows: Iterable[tuple[int, int]]) -> dict[int, int]:
    """Validate a wire map, then strip the f099 rows. Their share burns."""
    rows = list(rows)
    ensure(len(rows) <= MAX_RECIPIENTS, "recipient count exceeds maximum")
    seen: set[int] = set()
    for wallet, share in rows:
        ensure(share > 0, f"share for recipient {wallet} is not positive")
        if wallet != BURN:
            ensure(wallet not in seen, f"duplicate share recipient {wallet}")
            seen.add(wallet)
    total = sum(share for _, share in rows)
    ensure(total == DENOM, f"shares sum to {total}, expected {DENOM}")
    return dict(sorted((w, s) for w, s in rows if w != BURN))


def check_schedule(streams: Iterable[Stream], start: int) -> None:
    """The envelope rule: the stored weights sum to at most 1 from `start` onward."""
    streams = list(streams)
    epochs = {start, EPOCH_MAX}
    for stream in streams:
        stream.weight.validate()
        epochs |= stream.weight.breakpoints(start)
    for epoch in sorted(epochs):
        total = sum(s.weight.at(epoch) for s in streams)
        ensure(total <= DENOM, f"stream weights exceed DENOM at epoch {epoch}: {total}")


class Ledger:
    """f02's stream table, tombstones, pending queue and accruals."""

    def __init__(self, timelock: int):
        self.timelock = timelock
        self.streams: dict[int, Stream] = {}
        self.accrued: dict[int, int] = {}
        self.tombstones: dict[int, dict[int, int]] = {}
        self.queue: list[Pending] = []
        self.total_minted = 0
        self.total_burn = 0
        self.total_explicit = 0
        self.dust = 0
        self.claimed_total = 0
        self.events: list[tuple] = []

    # ---- reading -------------------------------------------------------------------------

    def ordered(self) -> list[Stream]:
        return [self.streams[i] for i in sorted(self.streams)]

    def weights(self, epoch: int) -> dict[int, int]:
        return {s.id: s.weight.at(epoch) for s in self.ordered()}

    def residual(self, epoch: int) -> int:
        return DENOM - sum(self.weights(epoch).values())

    def liability(self) -> int:
        live = sum(
            self.accrued[s.id] - sum(s.distribution.claimed.values()) + sum(s.distribution.payable.values())
            for s in self.streams.values()
            if s.distribution
        )
        return live + sum(sum(t.values()) for t in self.tombstones.values())

    def _tombstone_capacity(self) -> None:
        rows = sum(len(t) for t in self.tombstones.values())
        for write in self.queue:
            if write.call.op == REMOVE:
                stream = self.streams.get(write.call.id)
                union = (
                    len(set(stream.distribution.payable) | set(stream.distribution.shares))
                    if stream and stream.distribution
                    else 0
                )
                rows += max(MAX_RECIPIENTS, union)
        ensure(rows <= MAX_TOMBSTONE_ROWS, f"tombstone row reservation {rows} exceeds maximum")

    # ---- the queue -----------------------------------------------------------------------

    def _apply(self, call: Call, effective: int) -> None:
        if call.op in SCHEDULE_WIDE:
            for sid, record in call.updates:
                if sid not in self.streams:
                    raise Stranded(f"stream {sid} not found")
                self.streams[sid].weight = record
        elif call.op == REGISTER:
            if call.id == 0:
                raise Stranded("stream ID 0 is reserved")
            if call.id in self.streams or call.id in self.tombstones:
                raise Stranded(f"stream ID {call.id} is live or tombstoned")
            if len(self.streams) >= MAX_STREAMS:
                raise Stranded("stream count exceeds maximum")
            implicit = call.writer is None
            if implicit and any(s.distribution is None for s in self.streams.values()):
                raise Stranded("multiple implicit streams")
            dist = None if implicit else Distribution(call.writer, dict(call.shares or ()))
            self.streams[call.id] = Stream(call.id, call.weight, dist)
            if dist:
                self.accrued[call.id] = 0
        elif call.op == REMOVE:
            if call.id not in self.streams:
                raise Stranded(f"stream {call.id} not found")
            stream = self.streams.pop(call.id)
            if stream.distribution:
                self._fold(stream, self.accrued.pop(call.id))
                if stream.distribution.payable:
                    self.tombstones[call.id] = stream.distribution.payable
        elif call.op == SET_DISTRIBUTION:
            stream = self.streams.get(call.id)
            if stream is None:
                raise Stranded(f"stream {call.id} not found")
            if stream.distribution is None:
                raise Stranded(f"stream {call.id} is implicit")
            self._fold(stream, self.accrued[call.id])
            self.accrued[call.id] = 0
            stream.distribution.writer = call.writer
        try:
            check_schedule(self.ordered(), effective)
        except Stranded:
            raise
        except F02Error as error:
            raise Stranded(str(error)) from error

    def _clone(self) -> "Ledger":
        """Copy of the state a call can change. The queue and the event log are shared."""
        other = Ledger.__new__(Ledger)
        other.__dict__.update(self.__dict__)
        other.streams = {
            sid: Stream(
                s.id,
                s.weight,
                s.distribution
                and Distribution(
                    s.distribution.writer,
                    dict(s.distribution.shares),
                    dict(s.distribution.payable),
                    dict(s.distribution.claimed),
                ),
            )
            for sid, s in self.streams.items()
        }
        other.accrued = dict(self.accrued)
        other.tombstones = {sid: dict(rows) for sid, rows in self.tombstones.items()}
        return other

    def _adopt(self, trial: "Ledger") -> None:
        self.streams, self.accrued = trial.streams, trial.accrued
        self.tombstones, self.dust = trial.tombstones, trial.dust

    def _try(self, call: Call, effective: int) -> "Ledger":
        trial = self._clone()
        trial._apply(call, effective)
        return trial

    def _project(self, epoch: int, valid_base: bool) -> tuple[set, dict]:
        if valid_base:
            check_schedule(self.ordered(), epoch)
        projected, accepted, stranded = self, set(), {}
        for write in self.queue:
            try:
                projected = projected._try(write.call, write.effective)
                accepted.add(write.call.key)
            except Stranded as error:
                stranded[write.call.key] = str(error)
        return accepted, stranded

    def admit(self, call: Call, epoch: int) -> Pending:
        """Queue one SWA call. It must apply in the state its predecessors produce, and it must
        not strand a write that was already going to apply."""
        self.apply_due(epoch)
        if call.op in SCHEDULE_WIDE:
            ensure(bool(call.updates), "weight-record batch has no updates")
            ids = [sid for sid, _ in call.updates]
            ensure(len(set(ids)) == len(ids), "duplicate weight-record stream ID")
            for _, record in call.updates:
                record.validate()
            call = replace(call, updates=tuple(sorted(call.updates)))
            effective = epoch + self.timelock
        elif call.op == REGISTER:
            ensure(call.id != 0, "stream ID 0 is reserved")
            call.weight.validate()
            ensure(call.id not in self.streams, f"stream ID {call.id} is already registered")
            ensure(call.id not in self.tombstones, f"stream ID {call.id} is tombstoned")
            if call.writer is not None:
                call = replace(call, shares=tuple(admit_shares(call.shares).items()))
            ensure(call.activation >= epoch + self.timelock, "activation epoch is before timelock floor")
            effective = call.activation
        else:
            effective = epoch + self.timelock
        ensure(all(w.call.key != call.key for w in self.queue), f"pending key {call.key} is occupied")
        ensure(len(self.queue) + 1 <= MAX_PENDING_WRITES, "pending write count exceeds maximum")

        try:
            before, _ = self._project(epoch, True)
            valid_base = True
        except F02Error:
            if call.op != SET:
                raise
            before, _ = self._project(epoch, False)
            valid_base = False

        saved = list(self.queue)
        entry = Pending(call, effective)
        self.queue = sorted(saved + [entry], key=lambda w: w.effective)  # stable, keeps arrival order
        try:
            after, stranded = self._project(epoch, valid_base)
            ensure(call.key not in stranded, f"pending call {call.key} is invalid: {stranded.get(call.key)}")
            ensure(before <= after, "new call invalidates an existing pending call")
            if call.op == REMOVE:
                self._tombstone_capacity()
        except F02Error:
            self.queue = saved
            raise
        self.events.append(("write-queued", call.op, call.id, epoch, effective))
        return entry

    def cancel(self, op: str, sid: int | None, epoch: int) -> bool:
        ensure(op != STEP, "StepWeightRecords cannot be cancelled")
        ensure((op in SCHEDULE_WIDE) == (sid is None), "mismatched id and operation")
        self.apply_due(epoch)
        kept = [w for w in self.queue if w.call.key != (sid, op)]
        found = len(kept) != len(self.queue)
        self.queue = kept
        if found:
            self.events.append(("write-cancelled", op, sid, epoch))
        return found

    def apply_due(self, epoch: int) -> None:
        while self.queue and self.queue[0].effective <= epoch:
            write = self.queue.pop(0)
            try:
                trial = self._try(write.call, write.effective)
            except Stranded as error:
                self.events.append(("write-dropped", write.call.op, write.call.id, epoch, str(error)))
                continue
            self._adopt(trial)
            self.events.append(("write-applied", write.call.op, write.call.id, epoch))

    # ---- shares, folds and claims --------------------------------------------------------

    def _fold(self, stream: Stream, pool: int) -> None:
        dist = stream.distribution
        total = dist.share_total()
        allocated = 0
        for wallet, share in dist.shares.items():
            earned = share * pool // total
            allocated += earned
            rest = earned - dist.claimed.get(wallet, 0)
            if rest:
                dist.payable[wallet] = dist.payable.get(wallet, 0) + rest
        dist.claimed = {}
        self.dust += pool - allocated

    def _install(self, sid: int, shares: dict[int, int]) -> None:
        stream = self.streams.get(sid)
        ensure(stream is not None, f"stream {sid} not found")
        ensure(stream.distribution is not None, f"stream {sid} is implicit")
        trial = self._clone()
        target = trial.streams[sid]
        trial._fold(target, trial.accrued[sid])
        rows = len(set(target.distribution.payable) | set(shares))
        ensure(rows <= MAX_PAYABLE_ROWS_PER_STREAM, f"stream {sid} payable row reservation {rows} exceeds maximum")
        target.distribution.shares = shares
        trial.accrued[sid] = 0
        if any(w.call.op == REMOVE for w in self.queue):
            trial._tombstone_capacity()
        self._adopt(trial)

    def set_shares(self, sid: int, caller: int, rows: Iterable[tuple[int, int]], epoch: int) -> None:
        """Designated writer only. Never queued: it binds in the same message."""
        self.apply_due(epoch)
        stream = self.streams.get(sid)
        ensure(stream is not None and stream.distribution is not None, f"stream {sid} is not explicit")
        ensure(caller == stream.distribution.writer, "caller is not the designated writer")
        self._install(sid, admit_shares(rows))
        self.events.append(("shares-set", sid, epoch))

    def replace_address(self, sid: int, caller: int, old: int, new: int, epoch: int) -> None:
        """Move one recipient's future share. Naming f099 as `new` drops the row and burns it."""
        self.apply_due(epoch)
        stream = self.streams.get(sid)
        ensure(stream is not None and stream.distribution is not None, f"stream {sid} is not explicit")
        ensure(caller == stream.distribution.writer, "caller is not the designated writer")
        shares = dict(stream.distribution.shares)
        ensure(old in shares, f"address {old} is not a recipient of stream {sid}")
        share = shares.pop(old)
        if new != BURN:
            ensure(new not in shares, f"address {new} is already a recipient of stream {sid}")
            shares[new] = share
        self._install(sid, dict(sorted(shares.items())))
        self.events.append(("address-replaced", sid, old, new, epoch))

    def claim(self, sid: int, wallets: Iterable[int], epoch: int) -> list[int]:
        """Permissionless. Pays only wallets the map or the tombstone names."""
        self.apply_due(epoch)
        wallets = list(wallets)
        ensure(len(wallets) <= MAX_RECIPIENTS, "too many wallets")
        out = []
        if sid in self.streams:
            dist = self.streams[sid].distribution
            ensure(dist is not None, f"stream {sid} is implicit")
            pool, total = self.accrued[sid], dist.share_total()
            for wallet in wallets:
                earned = pool * dist.shares.get(wallet, 0) // total if total else 0
                live = earned - dist.claimed.get(wallet, 0)
                amount = live + dist.payable.pop(wallet, 0)
                if live:
                    dist.claimed[wallet] = dist.claimed.get(wallet, 0) + live
                out.append(amount)
        elif sid in self.tombstones:
            rows = self.tombstones[sid]
            out = [rows.pop(wallet, 0) for wallet in wallets]
            if not rows:
                del self.tombstones[sid]
        else:
            out = [0] * len(wallets)
        self.claimed_total += sum(out)
        return out

    # ---- the award -----------------------------------------------------------------------

    def award(self, epoch: int, block_reward: int) -> Award:
        """Split one block reward. Floors every portion and burns the exact remainder."""
        self.apply_due(epoch)
        weights = self.weights(epoch)
        ensure(sum(weights.values()) <= DENOM, "stream weights exceed DENOM")
        miner = burn = allocated = 0
        accrued: dict[int, int] = {}
        for stream in self.ordered():
            portion = block_reward * weights[stream.id] // DENOM
            allocated += portion
            if stream.distribution is None:
                miner += portion
                continue
            kept = portion * stream.distribution.share_total() // DENOM
            burn += portion - kept
            accrued[stream.id] = kept
            self.accrued[stream.id] += kept
        burn += block_reward - allocated
        self.total_minted += block_reward
        self.total_burn += burn
        self.total_explicit += sum(accrued.values())
        return Award(block_reward, miner, accrued, burn)

    def award_span(self, start: int, end: int, reward_per_epoch: int) -> dict[int, int]:
        """Fast version of `award` for every epoch in [start, end), at a constant reward.

        Used for long horizons. It sums the clamped lines in closed form per segment and is exact
        up to one atto per epoch and stream; tests compare it with the per-epoch loop.
        """
        out: dict[int, int] = {}
        cursor = start
        while cursor < end:
            self.apply_due(cursor)
            stop = min([end] + [w.effective for w in self.queue if w.effective > cursor])
            total_weight = 0
            for stream in self.ordered():
                area = _area(stream.weight, cursor, stop)
                portion = reward_per_epoch * area // DENOM
                total_weight += portion
                if stream.distribution is not None:
                    kept = portion * stream.distribution.share_total() // DENOM
                    self.accrued[stream.id] += kept
                    self.total_explicit += kept
                    self.total_burn += portion - kept
                    out[stream.id] = out.get(stream.id, 0) + kept
                else:
                    out[stream.id] = out.get(stream.id, 0) + portion
            minted = reward_per_epoch * (stop - cursor)
            self.total_minted += minted
            self.total_burn += minted - total_weight
            cursor = stop
        self.apply_due(end)
        return out


def _area(record: WeightRecord, start: int, end: int) -> int:
    """Sum of record.at(e) for e in [start, end), exact, in closed form."""
    if record.slope == 0:
        return record.at(start) * (end - start)
    cuts = sorted({start, end} | {e for e in record.breakpoints(start) if start < e < end})
    total = 0
    for a, b in zip(cuts, cuts[1:]):
        n = b - a
        first, last = record.at(a), record.at(b - 1)
        total += (first + last) * n // 2 if n > 1 else first
    return total
