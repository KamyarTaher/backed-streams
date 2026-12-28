"""T12: one multisig alone cannot break a promotion in two, in the contract or in the model.

Giving a hosted stream its own slot takes two writes in f02, due at the same epoch: lower the hosting
stream, then register the new one. Taking the slot back takes two as well. Either multisig can veto
any write in its hold. The danger is a list, `own`, that no longer matches f02: a later gate batch
then names a stream that does not exist, or forgets one that does, and `quarterlyGateCheck` reverts.

The proof has two halves that meet in the middle.

  * `step` describes what each action does to the books. The solver proves that no action, on any
    stream, from any consistent state, leaves them inconsistent. That covers sequences of any length.
  * The real code is driven through every state of the books it can reach, and through every action
    from each. All of them must do exactly what `step` says, and from every state all the gates that
    are left must pass with every open row in their batch.

"The real code" is the Solidity library, run from its syntax tree on the exact f02 ledger, and the
Python model `swa.SWA`. They keep their books differently. F3 checks the model when governance also writes weights.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

import z3

from backedstreams import swa as real_module
from backedstreams.f02 import DENOM, REGISTER, REMOVE, SET, STEP, Call, F02Error, WeightRecord
from backedstreams.schedule import (
    GATE_STEPS,
    HOLD,
    PCT,
    STEP_SIZE,
    W1_RECORD,
    gate_open,
    service_level,
    solstice_ledger,
    sra_quarter_start,
)

from .engine import Proof, ProofError, finding, theorem, twin
from .interpreter import Library, Panic, Reverted, Struct, compiled

NOBODY, PAIR, GOVERNANCE = 0, 1, 2  # who wrote the SetWeightRecords in its hold
NOTHING, PROMOTION, DEMOTION = 0, 1, 2  # what `in_flight` says
KINDS = {"promotion": PROMOTION, "demotion": DEMOTION}


# ---- the books, for any number of streams -------------------------------------------------------


@dataclass
class Row:
    """One promoted stream: on the SWA's list, live in f02, registration pending, removal pending."""

    own: object
    live: object
    joining: object
    leaving: object

    def terms(self) -> tuple:
        return self.own, self.live, self.joining, self.leaving


@dataclass
class Books:
    write: object
    flight: object
    target: object

    def terms(self) -> tuple:
        return self.write, self.flight, self.target


def step(action: str, b: Books, at, x, v, paired=True, forgets="never"):
    """What `action` on stream v does to the books and to the row of any stream x: (when it is
    possible, the new books, the new row). `at(i)` is the row of stream i before.

    paired    a veto on one half of an action cancels the other half
    forgets   when an action that has landed stops counting as in flight:
              "on landing" (the contract, which keeps the epoch it lands at),
              "on a write" (the model with F3 repaired), or "never" (the model as it stands)
    """
    r, mine = at(x), x == v
    own, live, joining, leaving = r.terms()
    no = z3.BoolVal(False)
    in_hold = z3.And(b.write != NOBODY, b.flight != NOTHING)  # `if self.in_flight and epoch < due`
    hit = x == b.target
    if action == "promote":
        fresh = z3.Not(z3.Or(*at(v).terms()))
        return (
            z3.And(b.write == NOBODY, fresh),
            Books(PAIR, PROMOTION, v),
            Row(z3.Or(own, mine), live, z3.Or(joining, mine), leaving),
        )
    if action == "demote":
        return z3.And(b.write == NOBODY, at(v).own, at(v).live), Books(PAIR, DEMOTION, v), Row(
            z3.And(own, z3.Not(mine)), live, joining, z3.Or(leaving, mine))  # fmt: skip
    if action in ("land", "gate"):  # the hold is over, always before a check: f02 applies what is queued
        flight = NOTHING if forgets == "on landing" else b.flight
        return (
            z3.BoolVal(True),
            Books(NOBODY, flight, b.target),
            Row(own, z3.And(z3.Or(live, joining), z3.Not(leaving)), no, no),
        )
    if action == "governance":  # both multisigs, after a FIP: f02 takes one such write at a time
        return b.write == NOBODY, Books(GOVERNANCE, NOTHING if forgets == "on a write" else b.flight, b.target), r
    if action == "veto the weights":
        undo_join = z3.And(paired, in_hold, b.flight == PROMOTION, hit)
        undo_leave = z3.And(paired, in_hold, b.flight == DEMOTION, hit)
        return z3.BoolVal(True), Books(NOBODY, NOTHING, b.target), Row(
            z3.And(z3.Or(own, undo_leave), z3.Not(undo_join)), live,
            z3.And(joining, z3.Not(undo_join)), z3.And(leaving, z3.Not(undo_leave)))  # fmt: skip
    if action in ("veto a registration", "veto a removal"):
        joins = action == "veto a registration"
        both = z3.And(paired, in_hold, v == b.target, b.flight == (PROMOTION if joins else DEMOTION))
        undo = z3.And(both, mine)
        return z3.BoolVal(True), Books(z3.If(both, NOBODY, b.write), z3.If(both, NOTHING, b.flight), b.target), Row(
            z3.And(own, z3.Not(undo)) if joins else z3.Or(own, undo), live,
            z3.And(joining, z3.Not(mine)) if joins else joining,
            leaving if joins else z3.And(leaving, z3.Not(mine)))  # fmt: skip
    raise ValueError(action)


def matches(b: Books, r: Row, x):
    """The SWA lists a stream exactly if f02 holds it, or will once the pending write lands."""
    own, live, joining, leaving = r.terms()
    return z3.And(
        own == z3.Or(joining, z3.And(live, z3.Not(leaving))),
        z3.Implies(joining, z3.And(z3.Not(live), b.write == PAIR, b.flight == PROMOTION, b.target == x)),
        z3.Implies(leaving, z3.And(live, b.write == PAIR, b.flight == DEMOTION, b.target == x)),
    )


def halves_meet(b: Books, target: Row, governance: bool, forgets: str):
    """A pending weight write of ours always has its other half, and a FIP's is never taken for ours."""
    ours = z3.Or(z3.And(b.flight == PROMOTION, target.joining), z3.And(b.flight == DEMOTION, target.leaving))
    writers = [NOBODY, PAIR, GOVERNANCE] if governance else [NOBODY, PAIR]
    return z3.And(
        z3.Or([b.write == writer for writer in writers]),
        z3.Or([b.flight == kind for kind in (NOTHING, PROMOTION, DEMOTION)]),
        z3.Implies(b.write == PAIR, ours),
        z3.Implies(b.write != PAIR if forgets == "on landing" else b.write == GOVERNANCE, b.flight == NOTHING),
    )


VETOES = ("veto the weights", "veto a registration", "veto a removal")
ACTIONS = ("promote", "demote", "land", "gate", *VETOES)


def arbitrary():
    """Any books and any table of streams, and two streams x and v in it."""
    tables = [z3.Array(name, z3.IntSort(), z3.BoolSort()) for name in ("own", "live", "joining", "leaving")]
    return Books(*z3.Ints("write flight target")), lambda i: Row(*(table[i] for table in tables)), *z3.Ints("x v")


def consistent(b: Books, at, streams, governance: bool, forgets: str) -> list:
    return [*(matches(b, at(i), i) for i in streams), halves_meet(b, at(b.target), governance, forgets)]


def induction(proof: Proof, governance: bool, forgets: str) -> None:
    """From consistent books, any action on any stream leaves consistent books, for every stream."""
    for action in (*ACTIONS, *(["governance"] if governance else [])):
        b, at, x, v = arbitrary()
        possible, after, row = step(action, b, at, x, v, forgets=forgets)
        given = [*consistent(b, at, (x, v, b.target), governance, forgets), possible]
        proof.prove(f"{action}: any stream", given, matches(after, row, x))
        _, _, target = step(action, b, at, z3.simplify(z3.IntVal(0) + after.target), v, forgets=forgets)
        proof.prove(f"{action}: both halves", given, halves_meet(after, target, governance, forgets))
    b, at, x, v = arbitrary()
    given = [*consistent(b, at, (x, b.target), governance, forgets), b.write == NOBODY]
    proof.prove("a gate batch names exactly the live streams", given, at(x).own == at(x).live)
    empty = Books(*map(z3.IntVal, (NOBODY, NOTHING, 0)))
    none = Row(*[z3.BoolVal(False)] * 4)
    proof.prove(
        "the books start consistent", [x == x], z3.And(matches(empty, none, x), halves_meet(empty, none, governance, forgets))
    )


# ---- the real code ------------------------------------------------------------------------------


class Contract:
    """The library's own promotion code on the exact f02 ledger. The lines around it are those that
    `solidity/StreamWeightActor.patch` puts in the actor, one method per external function."""

    def __init__(self, library: Library, ledger, last_checked: int):
        self.library, self.ledger, self.last_checked = library, ledger, last_checked
        self.now = self.steps = 0
        w1 = Struct(
            vStart=W1_RECORD.v_start, slope=W1_RECORD.slope, tStart=W1_RECORD.t_start, floor=W1_RECORD.floor, cap=W1_RECORD.cap
        )
        self.open = Struct(id=real_module.OPEN, rho=DENOM, cap=50 * PCT, fipCap=0, consensus=w1)
        self.book = library.struct("Promotions")
        self.book["registry"] = real_module.REGISTRY
        self.blockers = Struct(pendingWeightUntil=0)

    def clone(self) -> Contract:
        twin_ = copy.copy(self)
        for name in ("ledger", "open", "book", "blockers"):
            setattr(twin_, name, copy.deepcopy(getattr(self, name)))
        return twin_

    def _run(self, function: str, *arguments):
        operations = {"SET_WEIGHT": SET, "STEP_WEIGHT": STEP, "REGISTER": REGISTER, "REMOVE": REMOVE}
        record = lambda r: WeightRecord(r["vStart"], r["slope"], r["tStart"], r["floor"], r["cap"])  # noqa: E731
        self.library.given = {
            "getOpenStream": lambda: self.open,
            "promotions": lambda: self.book,
            "currentEpoch": lambda: self.now,
            "GateParamsLibrary.getGateCheckSlot": lambda: self.blockers,
            "FVMRewards.setWeightRecords": lambda rows: self.ledger.admit(
                Call(SET, updates=tuple((row["id"], record(row["record"])) for row in rows)), self.now),
            "FVMRewards.registerStream": lambda sid, r, writer, shares, start: self.ledger.admit(
                Call(REGISTER, sid, weight=record(r), writer=writer, activation=start,
                     shares=tuple((row["wallet"], row["share"]) for row in shares)), self.now),
            "FVMRewards.removeStream": lambda sid: self.ledger.admit(Call(REMOVE, sid), self.now),
            "FVMRewards.cancelPending": lambda sid, op: self.ledger.cancel(operations[op], sid, self.now),
            "FVMRewards.cancelPendingWeight": lambda op: self.ledger.cancel(operations[op], None, self.now),
        }  # fmt: skip
        try:
            return self.library.call(function, *arguments)
        finally:
            self.library.given = {}

    def _at(self, now: int) -> None:
        self.now = now
        self.ledger.apply_due(now)

    def _slot_window(self) -> tuple[int, int]:
        if self.now < self.blockers["pendingWeightUntil"]:
            raise Reverted("PendingWeightWrite")
        self._run("settle")
        start = self.now + HOLD
        if self.steps < GATE_STEPS and start >= sra_quarter_start(self.last_checked + 1):
            raise Reverted("InvalidOpenStream")
        return service_level(self.steps), start

    def promote(self, share: int, vault: int, now: int) -> int:
        self._at(now)
        service, start = self._slot_window()
        return self._run("promote", vault, share, service, start)

    def demote(self, sid: int, now: int) -> None:
        self._at(now)
        service, start = self._slot_window()
        self._run("demote", sid, service, start)

    def set_weight_records(self, updates, now: int) -> None:
        self._at(now)
        self.ledger.admit(Call(SET, updates=tuple(updates)), now)
        self.blockers["pendingWeightUntil"] = now + HOLD

    def cancel_pending(self, sid: int, op: str, now: int) -> None:
        self._at(now)
        self.ledger.cancel(op, sid, now)
        self._run("cancelPair", sid, {REGISTER: "REGISTER", REMOVE: "REMOVE"}[op])

    def cancel_pending_weight(self, now: int) -> None:
        self._at(now)
        self.ledger.cancel(SET, None, now)
        self._run("cancelPair", 0, "SET_WEIGHT")
        self.blockers["pendingWeightUntil"] = 0

    def quarterly_gate_check(self, passed: bool, now: int) -> None:
        self._at(now)
        quarter = self.last_checked + 1
        if now < self.pending_weight_until or now < gate_open(quarter) or self.steps >= GATE_STEPS:
            raise real_module.GateBlocked("too early, or all steps taken")
        if passed:
            self._run("settle")
            rows = self._run("gateBatch", (self.steps + 3) * STEP_SIZE, sra_quarter_start(quarter), now + HOLD)
            updates = tuple(
                (row["id"], WeightRecord(*(row["record"][f] for f in ("vStart", "slope", "tStart", "floor", "cap"))))
                for row in rows
            )
            try:
                self.ledger.admit(Call(STEP, updates=updates), now)
            except F02Error as error:  # the actor would now fall back to the service row alone
                raise real_module.GateBlocked(f"f02 refuses the batch with the open streams: {error}") from error
            self.steps += 1
        self.last_checked = quarter

    @property
    def pending_weight_until(self) -> int:
        return self.blockers["pendingWeightUntil"]

    @property
    def shares(self) -> dict[int, int]:
        """The promoted streams the contract counts on, with what is queued taken as done."""
        listed = {row["id"]: row["share"] for row in self.book["active"]}
        pending = self.book["pending"]
        if pending["id"] and self.book["adding"]:
            listed[pending["id"]] = pending["share"]
        elif pending["id"]:
            listed.pop(pending["id"], None)
        return listed

    @property
    def flight(self) -> tuple[int, int]:
        pending = self.book["pending"]
        if not pending["id"] or self.now >= self.book["effective"]:
            return NOTHING, 0
        return PROMOTION if self.book["adding"] else DEMOTION, pending["id"]

    @property
    def next_id(self) -> int:
        return max(self.book["highWater"], real_module.OPEN) + 1


class Model:
    """The Python `SWA`, behind the same interface."""

    def __init__(self, actor):
        self.actor = actor

    def clone(self) -> Model:
        return Model(copy.deepcopy(self.actor))

    def __getattr__(self, name):
        return getattr(self.__dict__["actor"], name)

    @property
    def shares(self) -> dict[int, int]:
        return self.actor.own

    @property
    def flight(self) -> tuple[int, int]:
        flight = self.actor.in_flight
        return (KINDS[flight[0]], flight[1]) if flight else (NOTHING, 0)


@dataclass
class Moment:
    """The real code at some epoch, who wrote the weight write in its hold, and how it got there."""

    actor: object
    now: int
    writer: int = NOBODY
    history: tuple = ()

    def streams(self) -> dict[int, tuple]:
        """The row of every promoted stream the actor or f02 knows of."""
        ledger, own = self.actor.ledger, set(self.actor.shares)
        joining = {w.call.id for w in ledger.queue if w.call.op == REGISTER}
        leaving = {w.call.id for w in ledger.queue if w.call.op == REMOVE}
        live = {sid for sid in ledger.streams if sid > real_module.OPEN}
        return {sid: (sid in own, sid in live, sid in joining, sid in leaving) for sid in {*own, *live, *joining, *leaving}}

    def books(self) -> tuple[int, int, int]:
        pending = any(w.call.op == SET for w in self.actor.ledger.queue)
        return (self.writer if pending else NOBODY, *self.actor.flight)

    def shape(self) -> tuple:
        """What tells two states of the books apart: numbers and amounts do not matter."""
        write, flight, target = self.books()
        rows = sorted((*row, sid == target and flight != NOTHING) for sid, row in self.streams().items())
        early = self.now + HOLD < sra_quarter_start(self.actor.last_checked + 1)  # time left to promote or demote
        return tuple(rows), write, flight, early


def model(module):
    actor = module.SWA(solstice_ledger(), rho_bps=10_000, cap=50 * PCT)
    now = gate_open(2)
    actor.quarterly_gate_check(False, now)
    actor.register_open(now + 1)
    actor.ledger.apply_due(now + 1 + HOLD)
    return Moment(Model(actor), now + 1 + HOLD)


def contract(library: Library):
    """The same start: the hosting stream live after the check of Q2, with the same record."""
    begun = model(real_module)
    actor = Contract(library, begun.actor.ledger, begun.actor.last_checked)
    actor.now = begun.now
    return Moment(actor, begun.now)


REFUSALS = (F02Error, real_module.GateBlocked, Reverted, KeyError)


def act(moment: Moment, action: str, v: int) -> Moment:
    """The same action on a copy of the real code. Raises if it is refused, and nothing has changed."""
    actor, now, writer = moment.actor.clone(), moment.now, moment.writer
    if action == "promote":
        if not actor.promote(DENOM // 10, 501 + v, now):
            raise F02Error("no capacity")
        writer = PAIR
    elif action == "demote":
        actor.demote(v, now)
        writer = PAIR
    elif action == "land":
        now = max(now, actor.pending_weight_until)
        actor.ledger.apply_due(now)
        if isinstance(actor, Contract):
            actor.now = now
    elif action == "governance":
        share = DENOM - sum(actor.shares.values())
        level = service_level(actor.steps)
        record = real_module.envelope(W1_RECORD, level, now + HOLD, share, 50 * PCT * share // DENOM)
        actor.set_weight_records([(real_module.OPEN, record)], now)
        writer = GOVERNANCE
    elif action == "gate":
        now = max(now, gate_open(actor.last_checked + 1), actor.pending_weight_until)
        actor.quarterly_gate_check(actor.last_checked % 2 == 0, now)
    elif action == "veto the weights":
        now += 1
        actor.cancel_pending_weight(now)
    else:
        now += 1
        actor.cancel_pending(v, REGISTER if action == "veto a registration" else REMOVE, now)
    return Moment(actor, now, writer, (*moment.history, action + (f" of {v}" if v and action not in ("land", "gate") else "")))


def every_state(first: Moment, governance: bool) -> tuple[int, list[tuple]]:
    """Every state of the books the real code reaches, and every action it takes from each. Stops at
    the first state whose books are wrong or from which a gate will revert, nearest ones first."""
    seen, todo, moves = {first.shape(): first}, [first], []
    while todo:
        moment = todo.pop(0)
        known = sorted(moment.streams())
        new = moment.actor.next_id
        choices = [("promote", new), ("land", 0), ("gate", 0), ("veto the weights", 0)]
        choices += [(action, v) for v in known for action in ("demote", "veto a registration", "veto a removal")]
        choices += [(action, new) for action in ("veto a registration", "veto a removal")]
        choices += [("governance", 0)] if governance else []
        for action, v in choices:
            try:
                then = act(moment, action, v)
            except Panic as error:
                raise ProofError(f"{', '.join(moment.history)}, {action}: panic {error}") from error
            except Exception as error:
                if not isinstance(error, REFUSALS) and type(error).__name__ != "GateBlocked":
                    raise
                moves.append((moment, action, v, None))
                continue
            moves.append((moment, action, v, then))
            if then.shape() not in seen:
                inspect(then)
                seen[then.shape()] = then
                todo.append(then)
        if len(seen) > 2_000:
            raise ProofError("T12: the books keep growing")
    return len(seen), moves


def inspect(moment: Moment) -> None:
    trace = ", ".join(moment.history)
    blocked = blocked_later(moment)
    if blocked:
        raise ProofError(f"{trace}: {blocked}")
    for sid, (own, live, joining, leaving) in moment.streams().items():
        if own != (joining or (live and not leaving)):
            raise ProofError(f"{trace}: stream {sid} is listed wrongly")


def blocked_later(moment: Moment) -> str | None:
    """Let every remaining gate pass. Returns the first one that reverts, or None."""
    actor, now = moment.actor.clone(), moment.now
    while actor.steps < GATE_STEPS:
        now = max(now, gate_open(actor.last_checked + 1), actor.pending_weight_until)
        try:
            actor.quarterly_gate_check(True, now)
        except Exception as error:  # noqa: BLE001 - whatever it is, the gate is shut
            return f"the gate check of quarter {actor.last_checked + 1} fails: {error}"
        now += HOLD
        actor.ledger.apply_due(now)
    return None


def does_what_step_says(moves: list, forgets: str) -> int:
    """Every action the real code took did to each stream, known or not, what `step` says."""
    for before, action, v, then in moves:
        if then is None:
            continue
        rows, (write, flight, target) = before.streams(), before.books()
        after_rows, after_books = then.streams(), then.books()
        books = Books(*map(z3.IntVal, (write, flight, target)))

        def at(i):
            i = z3.simplify(i).as_long() if z3.is_expr(i) else i
            return Row(*map(z3.BoolVal, rows.get(i, (False,) * 4)))

        for x in {*rows, *after_rows, v, 10**6}:
            possible, now, row = step(action, books, at, z3.IntVal(x), z3.IntVal(v), forgets=forgets)
            got = [z3.is_true(z3.simplify(bit)) for bit in row.terms()]
            told = [z3.simplify(z3.IntVal(n) if isinstance(n, int) else n).as_long() for n in now.terms()]
            same_books = told[:2] == list(after_books[:2]) and (told[1] == NOTHING or told[2] == after_books[2])
            if not z3.is_true(z3.simplify(possible)) or tuple(got) != after_rows.get(x, (False,) * 4) or not same_books:
                raise ProofError(f"T12: the code and `step` part ways after {', '.join(then.history)}")
    return sum(then is not None for *_, then in moves)


def the_code_agrees(proof: Proof, first: Moment, governance: bool, forgets: str) -> None:
    states, moves = every_state(first, governance)
    done = does_what_step_says(moves, forgets)
    who = "the contract" if isinstance(first.actor, Contract) else "the model"
    proof.notes.append((f"{who}, {'with' if governance else 'without'} weight writes by governance",
                        f"{states} states, {done} actions, every later gate passes"))  # fmt: skip


# ---- T12 ----------------------------------------------------------------------------------------


@theorem(12, "One veto cannot split a promotion", "solidity/OpenStreams.sol, swa.SWA, f02.Ledger")
def paired_vetoes(proof: Proof) -> None:
    """After any sequence of promotions, demotions, gate checks, weight writes by governance and vetoes
    by either multisig alone, the contract lists exactly the promoted streams f02 holds or is about
    to hold. So a gate batch never names a missing stream or forgets a live one, and every gate that
    is left can still pass. The base exploration omits governance writes for the Python model.
    F3 checks the additional governance case."""
    broken = {
        "NoOtherHalf": ("if (op == PendingOp.SET_WEIGHT) FVMRewards.cancelPending(book.pending.id, other);",
                        "if (op == PendingOp.SET_WEIGHT) {}"),
        "NeverLands": ("if (book.pending.id == 0 || currentEpoch() >= book.effective) return;",
                       "if (book.pending.id == 0) return;"),
    }  # fmt: skip
    libraries = compiled(broken)
    induction(proof, governance=True, forgets="on landing")
    the_code_agrees(proof, contract(libraries["OpenStreams"]), governance=True, forgets="on landing")
    induction(proof, governance=False, forgets="never")
    the_code_agrees(proof, model(real_module), governance=False, forgets="never")

    def goes_wrong(first: Moment, governance: bool, forgets: str):
        def replay(_):
            reason = proof.fails(lambda trial: the_code_agrees(trial, first, governance, forgets))
            if reason is None:
                raise ProofError("T12: the broken version does not replay on the code")
            return reason

        return replay

    unpaired = {
        "the contract vetoes the weights and leaves the other half":
            ("veto the weights", contract(libraries["NoOtherHalf"])),
        "the model vetoes one stream and leaves the weights":
            ("veto a registration", model(twin(real_module, (
                "if self.in_flight and epoch < due:\n            kind, target, share = self.in_flight",
                "if False:\n            kind, target, share = self.in_flight")))),
    }  # fmt: skip
    for name, (veto, first) in unpaired.items():
        b, at, x, v = arbitrary()
        possible, after, row = step(veto, b, at, x, v, paired=False)
        given = [*consistent(b, at, (x, v, b.target), False, "never"), possible]
        proof.refute(name, given, matches(after, row, x), goes_wrong(first, False, "never"))

    # A pair that has landed must stop counting as in flight before governance writes weights of its own.
    b, at, x, v = arbitrary()
    given = [*consistent(b, at, (x, v, b.target), True, "never"), step("governance", b, at, x, v)[0]]
    _, after, _ = step("governance", b, at, x, v)
    proof.refute("the contract forgets when a pair lands", given, halves_meet(after, at(b.target), True, "never"),
                 goes_wrong(contract(libraries["NeverLands"]), True, "on landing"))  # fmt: skip
    finding(
        proof,
        "F3. In the model, a veto on a FIP's weight write drops a live promoted stream",
        real_module,
        lambda trial, module: (induction(trial, True, "on a write"), the_code_agrees(trial, model(module), True, "on a write")),
        [("        self.pending_weight_until = epoch + HOLD\n",
          "        self.pending_weight_until = epoch + HOLD\n        self.in_flight = None\n")],
        lambda: goes_wrong(model(real_module), True, "never")(None),
    )  # fmt: skip
