"""T13 and T14: the Solidity library that every passed gate goes through.

Setting. Any configuration a caller can encode, any gate, any epoch. `interpreter.py` runs
`solidity/OpenStreams.sol` from the compiler's syntax tree, so every overflow check the compiler
inserts is a branch the proof has to close.
"""

from __future__ import annotations

import pathlib

import z3

from backedstreams import swa
from backedstreams.f02 import DENOM, Stream, WeightRecord
from backedstreams.schedule import ACTIVATION, CONSENSUS, HOLD, SERVICE, gate_open, solstice_ledger

from .engine import Num, Proof, ProofError, Run, facts, integer, integers, term, theorem, twin
from .envelope import LAST_RETURN, WAIT_FOR_THE_RAMP
from .interpreter import RANGES, SOURCE, Library, Panic, Reverted, Struct, compiled

WIRE = RANGES["int64"]  # f02 takes every field of a record as an int64
FIELDS = {"vStart": "v_start", "slope": "slope", "tStart": "t_start", "floor": "floor", "cap": "cap"}
SLOPE_CHECK, SLOPE_BOUNDED = "|| c.slope > 0\n", "|| c.slope > 0 || c.slope < -ONE\n"
RAMP_IGNORED = "            r.cap = top;\n"
RAMP_AWAITED = "            r.cap = top;\n            if (w1.tStart > start) r.tStart = w1.tStart;\n"


class Config:
    """Everything `setOpenStream` can be given, and one gate that passes later."""

    names = "id rho cap fip level slope ramp floor ceiling"

    def __init__(self, read=None):
        numbers = integers(self.names)
        for name, number in zip(self.names.split(), numbers, strict=True):
            setattr(self, name, read(number) if read else number)
        self.record = Struct(vStart=self.level, slope=self.slope, tStart=self.ramp, floor=self.floor, cap=self.ceiling)
        self.open = Struct(id=self.id, rho=self.rho, cap=self.cap, fipCap=self.fip, consensus=self.record)

    def encodable(self) -> list:
        narrow = [self.id, self.ramp]
        wide = [self.rho, self.cap, self.fip, self.level, self.slope, self.floor, self.ceiling]
        return within("uint64", *narrow) + within("int256", *wide)

    def accepted(self):
        """What T1 to T3 assume about w1, rho, cap and F."""
        shares = [z3.And(term(x) >= 0, term(x) <= DENOM) for x in (self.rho, self.cap, self.fip)]
        return z3.And(term(self.id) >= 100, *shares, term(self.floor) >= 0, term(self.floor) <= term(self.level),
                      term(self.level) <= term(self.ceiling), term(self.ceiling) <= DENOM, term(self.slope) <= 0)  # fmt: skip

    def slope_fits(self) -> list:
        """f02 stores the slope of w1 as an int64, so no record it holds is steeper than this."""
        return facts(self.slope > WIRE[0])


def within(type_name: str, *numbers: Num) -> list:
    low, high = RANGES[type_name]
    return [fact for number in numbers for fact in facts(low <= number, number <= high)]


# ---- T13 ----------------------------------------------------------------------------------------------


@theorem(13, "The Solidity gate cannot overflow or pass 1e18", "solidity/OpenStreams.sol")
def no_overflow(proof: Proof) -> None:
    """For every configuration `validate` accepts, every service weight, epoch and promoted share, the
    batch of a passed gate is built without an overflow or a division by zero on any path. Each open
    row starts at its floor, stays within its cap and within 1e18, and fits the int64 f02 reads.

    `validate` accepts exactly the configurations T1 to T3 assume, with one more condition that it
    does not check: the slope of w1 must fit f02's own int64. See F4."""
    variants = {
        "NoLimitOnRho": ("open.rho > ONE || ", ""),
        "NoCap": ("int256 top = _min(cap, roomEnd * rho / ONE);", "int256 top = roomEnd * rho / ONE;"),
    }
    if SLOPE_CHECK in SOURCE.read_text():  # F4 is still open
        variants["Bounded"] = SLOPE_CHECK, SLOPE_BOUNDED
    libraries = compiled(variants)
    real = libraries["OpenStreams"]
    c = Config()
    accepts_what_the_theorems_assume(proof, real, c)
    proof.prove_code("one row", *one_row(real, c), claims_on_a_row(c))
    for promoted in range(4):
        whole_batch(proof, real, promoted)

    epoch = integer("epoch")
    proof.prove_code(
        "weightAt",
        lambda: real.call("weightAt", c.record, epoch),
        [*c.encodable(), *within("uint64", epoch), *within("int64", c.level, c.slope), *facts(c.floor <= c.ceiling)],
        lambda path: [("inside [floor, cap]", path.error is None and z3.And(
            term(c.floor) <= term(path.value), term(path.value) <= term(c.ceiling)))],
    )  # fmt: skip

    service, start, share = integers("service start share")
    plain = facts(c.id == 100, service == DENOM // 10, start == c.ramp, c.fip == 0, share == DENOM, c.floor == 0, c.level == 0)
    for name, says, more in (
        ("NoLimitOnRho", "`validate` without its limit on rho", facts(c.cap == DENOM)),
        ("NoCap", "`top` without the ceiling", facts(c.rho == DENOM, c.slope == -1)),
    ):
        code, given = one_row(libraries[name], c)
        proof.refute_code(says, code, [*given, *plain, *more], claims_on_a_row(c), row_replayed(libraries[name], c))
    slope_too_steep(proof, libraries, c)


def accepts_what_the_theorems_assume(proof: Proof, library: Library, c: Config) -> None:
    excluded = z3.Not(c.accepted())
    if SLOPE_CHECK not in SOURCE.read_text():  # with F4 repaired, it also refuses a slope beyond 1 per epoch
        excluded = z3.Or(excluded, term(c.slope) < -DENOM)

    def claims(path):
        if isinstance(path.error, Reverted):
            return [("refuses only what they exclude", z3.And(term(c.id) != 0, excluded))]
        return [("accepts only what they allow", path.error is None and z3.Or(term(c.id) == 0, c.accepted()))]

    proof.prove_code("validate", lambda: library.call("validate", c.open), c.encodable(), claims)


def one_row(library: Library, c: Config, slope_fits: bool = True):
    """The row of one open stream in the batch: the whole envelope, or the part of a promoted stream."""
    service, start, share = integers("service start share")
    given = [*c.encodable(), *within("uint64", start), *facts(0 <= service, service <= DENOM, 0 <= share, share <= DENOM),
             term(c.id) != 0, *(c.slope_fits() if slope_fits else [])]  # fmt: skip

    def code():
        library.call("validate", c.open)
        return library.call("portion", c.open, service, start, share)

    return code, given


def claims_on_a_row(c: Config, bounded: bool | None = None):
    bounded = SLOPE_CHECK not in SOURCE.read_text() if bounded is None else bounded
    refused = z3.Or(z3.Not(c.accepted()), term(c.slope) < -DENOM) if bounded else z3.Not(c.accepted())

    def claims(path):
        if isinstance(path.error, Reverted):
            return [("refused for a reason", refused)]
        if path.error is not None:
            return [(f"panic {path.error}", False)]
        return row_is_sound(path.value, c.cap, -c.slope, integer("start"))

    return claims


def row_is_sound(r: Struct, cap, steepest, start) -> list:
    return [
        ("starts at its floor", term(r["floor"]) == term(r["vStart"])),
        ("0 <= start <= top", z3.And(term(0) <= term(r["vStart"]), term(r["vStart"]) <= term(r["cap"]))),
        ("top <= cap <= 1", z3.And(term(r["cap"]) <= term(cap), term(r["cap"]) <= DENOM)),
        ("rises no faster than w1 falls", z3.And(term(0) <= term(r["slope"]), term(r["slope"]) <= term(steepest))),
        ("never begins before the batch lands", term(r["tStart"]) >= term(start)),
        ("fits int64", z3.And([z3.And(term(r[f]) >= WIRE[0], term(r[f]) <= WIRE[1]) for f in FIELDS if f != "tStart"])),
    ]


def book_with(library: Library, count: int):
    """Up to three promoted streams, with any shares `validShare` lets in."""
    shares = integers("share1 share2 share3")[:count]
    rows = [Struct(id=101 + i, vault=501 + i, share=share) for i, share in enumerate(shares)]
    given = [fact for share in shares for fact in facts(DENOM // 10 <= share, share <= DENOM // 4)]
    given += facts(sum(shares) <= DENOM // 2) if shares else []
    book = library.struct("Promotions")
    book["active"] = rows
    return shares, book, given


def whole_batch(proof: Proof, library: Library, promoted: int) -> None:
    """The loop over the promoted streams. Each row is any record that "one row" allows."""
    c, (service, start, anchor) = Config(), integers("service start anchor")
    shares, book, given = book_with(library, promoted)
    given = [*c.encodable(), c.accepted(), *c.slope_fits(), *given, *within("uint64", start, anchor),
             *facts(0 <= service, service <= DENOM)]  # fmt: skip
    asked: list = []

    def any_row(open_, service_, start_, share):
        asked.append((service_, start_, share))
        row = Struct({name: Num(z3.FreshInt(name)) for name in FIELDS})
        for _, fact in row_is_sound(row, c.cap, -c.slope, start_):
            Run.current().learn(fact)
        return row

    def code():
        asked.clear()
        library.given = {"getOpenStream": lambda: c.open, "promotions": lambda: book, "portion": any_row}
        try:
            return library.call("gateBatch", service, anchor, start), list(asked)
        finally:
            library.given = {}

    def claims(path):
        if path.error is not None:
            return [(repr(path.error), False)]
        batch, rows = path.value
        first = batch[0]["record"]
        found = [
            ("one row for the service stream and one per open stream",
             [batch[0]["id"], *(row["id"] for row in batch[2:])] == [SERVICE, *(101 + i for i in range(promoted))]),
            ("the hosting stream comes next", term(batch[1]["id"]) == term(c.id)),
            ("the service row is flat at its new weight", z3.And(
                *(term(first[name]) == term(service) for name in ("vStart", "floor", "cap")),
                term(first["slope"]) == 0, term(first["tStart"]) == term(anchor))),
            ("the shares asked for add up to 1", term(sum(share for *_, share in rows)) == DENOM),
        ]  # fmt: skip
        for service_, start_, share in rows:
            found.append(("every row is asked for within the terms of `one row`", z3.And(
                term(0) <= term(share), term(share) <= DENOM,
                term(service_) == term(service), term(start_) == term(start))))  # fmt: skip
        return found

    proof.prove_code(f"gateBatch with {promoted} promoted", code, given, claims)


def row_replayed(library: Library, c: Config):
    """The counterexample on plain integers, through the same syntax tree."""

    def check(read):
        plain = Config(read)
        service, start, share = (read(x) for x in integers("service start share"))
        try:
            library.call("validate", plain.open)
            row = library.call("portion", plain.open, service, start, share)
        except Panic as error:
            return f"the gate reverts with panic {error.args[0]:#x} at rho = {plain.rho:.3g}, slope of w1 = {plain.slope:.3g}"
        if row["cap"] <= plain.cap:
            raise ProofError("the counterexample does not replay")
        return f"a record with cap {row['cap'] / DENOM:g} over a ceiling of {plain.cap / DENOM:g}"

    return check


def slope_too_steep(proof: Proof, libraries: dict[str, Library], c: Config) -> None:
    """Without the condition on the slope the theorem fails on the library as it stands."""
    name = "F4. `validate` accepts a slope of w1 that makes every gate revert"

    def attempt(trial: Proof, library: Library, bounded: bool) -> None:
        trial.prove_code("any slope", *one_row(library, c, slope_fits=False), claims_on_a_row(c, bounded))

    if "Bounded" not in libraries and proof.fails(lambda trial: attempt(trial, libraries["OpenStreams"], True)) is None:
        proof.findings.append((name, "closed", "the theorem now holds without the extra hypothesis"))
        return
    code, given = one_row(libraries["OpenStreams"], c, slope_fits=False)
    service, start, share = integers("service start share")
    launch = facts(c.id == 100, c.rho == DENOM // 2, c.cap == DENOM // 20, c.fip == 0, c.level == 95 * DENOM // 100,
                   c.ceiling == c.level, c.floor == DENOM // 2, service == 15 * DENOM // 100, share == DENOM,
                   c.ramp == ACTIVATION, start == gate_open(3) + HOLD)  # fmt: skip
    shown = Proof(proof.number, proof.title, proof.code)
    shown.refute_code(name, code, [*given, *launch], claims_on_a_row(c), row_replayed(libraries["OpenStreams"], c))
    repaired = Proof(proof.number, proof.title, proof.code)
    attempt(repaired, libraries["Bounded"], bounded=True)
    proof.on_repaired += repaired.obligations
    proof.seconds += repaired.seconds
    proof.findings.append((name, "open", shown.caught[0][1]))


# ---- T14 ----------------------------------------------------------------------------------------------


@theorem(14, "The contract and the model are the same function", "solidity/OpenStreams.sol, swa.py")
def same_function(proof: Proof) -> None:
    """On every valid input, `envelope` returns the same five fields in Solidity and in Python, `weightAt` the
    same weight as f02's `at`, and `validShare` the same answer as the model's promotion limits. A
    passed gate asks for the same rows, in the same order, with the same arguments. So T1, T2, T3 and
    T16 hold for the contract as well."""
    variants = {
        "StrictFirst": ("if (first >= top || slope == 0) {", "if (first > top || slope == 0) {"),
        "RoundsUp": ("int256 slope = w1.slope < 0 ? -w1.slope * rho / ONE : int256(0);",
                     "int256 slope = w1.slope < 0 ? (-w1.slope * rho + ONE - 1) / ONE : int256(0);"),
    }  # fmt: skip
    f1_open = RAMP_IGNORED in SOURCE.read_text() and LAST_RETURN in pathlib.Path(swa.__file__).read_text()
    if f1_open:
        variants["Waits"] = RAMP_IGNORED, RAMP_AWAITED
    libraries = compiled(variants)
    real = libraries["OpenStreams"]
    c, (taken, start, epoch) = Config(), integers("taken start epoch")
    w1 = WeightRecord(c.level, c.slope, c.ramp, c.floor, c.ceiling)
    given = [
        *c.encodable(),
        c.accepted(),
        *c.slope_fits(),
        *within("uint64", start, epoch),
        *facts(0 <= taken, taken <= 2 * DENOM),
    ]

    def both(library, module=swa):
        return lambda: (
            library.call("envelope", c.record, taken, start, c.rho, c.cap),
            module.envelope(w1, taken, start, c.rho, c.cap),
        )

    def equal(path):
        if path.error is not None:
            return [(repr(path.error), False)]
        here, there = path.value
        return [(name, term(here[name]) == term(getattr(there, other))) for name, other in FIELDS.items()]

    proof.prove_code("envelope", both(real), given, equal)
    proof.prove_code(
        "weightAt",
        lambda: (real.call("weightAt", c.record, epoch), w1.at(epoch)),
        given,
        lambda path: [("same weight", path.error is None and term(path.value[0]) == term(path.value[1]))],
    )
    same_limits(proof, real)
    for promoted in range(4):
        same_batch(proof, real, promoted)
    if f1_open:
        repaired = Proof(proof.number, proof.title, proof.code)
        repaired.prove_code("envelope", both(libraries["Waits"], twin(swa, (LAST_RETURN, WAIT_FOR_THE_RAMP))), given, equal)
        proof.on_repaired += repaired.obligations
        proof.seconds += repaired.seconds
        proof.notes.append(("F1 repaired in both languages", "still the same function, on every valid input"))

    def differs(library):
        def check(read):
            plain = Config(read)
            rest = [read(x) for x in (taken, start, c.rho, c.cap)]
            here = library.call("envelope", plain.record, *rest)
            there = swa.envelope(WeightRecord(plain.level, plain.slope, plain.ramp, plain.floor, plain.ceiling), *rest)
            apart = [f"{name} is {here[name]} in one and {getattr(there, other)} in the other"
                     for name, other in FIELDS.items() if here[name] != getattr(there, other)]  # fmt: skip
            if not apart:
                raise ProofError("the difference does not replay")
            return apart[0]

        return check

    for name, says in (("StrictFirst", "`>` for `>=` when the start is already at the top"), ("RoundsUp", "slope rounded up")):
        proof.refute_code(says, both(libraries[name]), given, equal, differs(libraries[name]))


def same_limits(proof: Proof, library: Library) -> None:
    """`validShare` against the two checks at the top of the model's `promote`."""
    total, share = integers("total share")

    def model():
        actor = swa.SWA(solstice_ledger(), own={101: total})
        actor._quiet = lambda epoch: None
        actor._record = lambda *_: WeightRecord(0, 0, 0, 0, 0)  # no capacity: the call ends right after the checks
        try:
            return actor.promote(share, 501, 0) == 0
        except swa.F02Error:
            return False

    proof.prove_code(
        "validShare",
        lambda: (bool(library.call("validShare", total, share)), model()),
        [*within("int256", share), *facts(0 <= total, total <= DENOM)],
        lambda path: [("same answer", path.error is None and path.value[0] == path.value[1])],
    )


def same_batch(proof: Proof, library: Library, promoted: int) -> None:
    """Both sides build the whole batch. Their calls to `envelope` are written down and compared."""
    c, (service, start, anchor, rho_bps) = Config(), integers("service start anchor rho_bps")
    shares, book, given = book_with(library, promoted)
    given = [*c.encodable(), c.accepted(), *c.slope_fits(), *given, *within("uint64", start, anchor),
             *facts(0 <= service, service <= DENOM, c.id == 100),
             *facts(0 <= rho_bps, rho_bps <= 10_000, c.rho == rho_bps * (DENOM // 10_000))]  # fmt: skip
    module = twin(swa)

    def code():
        here, there = [], []

        def noted(calls, record):
            def envelope(*arguments):
                calls.append(arguments)
                return record

            return envelope

        library.given = {"getOpenStream": lambda: c.open, "promotions": lambda: book,
                         "envelope": noted(here, library.struct("WeightRecord"))}  # fmt: skip
        try:
            batch = library.call("gateBatch", service, anchor, start)
        finally:
            library.given = {}
        module.envelope = noted(there, WeightRecord(0, 0, 0, 0, 0))
        ledger = solstice_ledger()
        ledger.streams[CONSENSUS].weight = w1 = WeightRecord(c.level, c.slope, c.ramp, c.floor, c.ceiling)
        ledger.streams[3] = Stream(3, WeightRecord(c.fip, 0, 0, c.fip, c.fip))
        own = {101 + i: share for i, share in enumerate(shares)}
        rows = module.SWA(ledger, rho_bps=rho_bps, cap=c.cap, own=own).open_records(start, service)
        same_ids = z3.simplify(term(batch[1]["id"]) == term(c.id)) and [r["id"] for r in batch[2:]] == [
            sid for sid, _ in rows[1:]
        ]
        return bool(same_ids) and len(batch) == len(rows) + 1, here, there, w1

    def claims(path):
        if path.error is not None:
            return [(repr(path.error), False)]
        same_rows, here, there, w1 = path.value
        found = [("same streams in the same order", same_rows and len(here) == len(there))]
        for (record, taken, begin, rho, cap), (w1_, *rest) in zip(here, there, strict=True):
            found.append(("same w1", all(record[a] is getattr(w1_, b) or z3.eq(term(record[a]), term(getattr(w1_, b)))
                                         for a, b in FIELDS.items())))  # fmt: skip
            names = ("taken", "start", "rho", "cap")
            pairs = zip(names, (taken, begin, rho, cap), rest, strict=True)
            found += [(f"same {name}", term(a) == term(b)) for name, a, b in pairs]
        return found

    proof.prove_code(f"gate batch with {promoted} promoted", code, given, claims)
