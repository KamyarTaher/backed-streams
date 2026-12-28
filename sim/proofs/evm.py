"""Two checks on the compiled library, next to the proofs.

  * The interpreter behind T12, T13 and T14 and the EVM run the same calls: every function the proofs
    use, valid and absurd arguments, returns, reverts and panics, and whole sequences of promotions
    with the storage compared after each step.
  * A Foundry campaign drives random histories of gates through the library and checks T1 to T3 after
    every call. It has to fail on a copy whose slope is one atto too steep.

These are tests, not proofs. They are counted apart.
"""

from __future__ import annotations

import copy
import random
import re
import shutil

from backedstreams.f02 import DENOM
from backedstreams.schedule import HOLD, W1_RECORD, gate_open

from .engine import ProofError
from .interpreter import Library, Panic, Reverted, Struct, compiled, forge, project

EDGES = [0, 1, -1, DENOM, DENOM + 1, 2**63 - 1, -(2**63), 2**255 - 1, -(2**255), DENOM // 2]
OPERATIONS = ["SET_WEIGHT", "STEP_WEIGHT", "REGISTER", "REMOVE", "SET_DISTRIBUTION"]
RECORD = ("vStart", "slope", "tStart", "floor", "cap")


def outcome(call) -> tuple[int, object]:
    try:
        return 0, call()
    except Reverted as error:
        if error.args[0] != "InvalidOpenStream":
            raise ProofError(f"unexpected revert: {error}") from error
        return 1, None
    except Panic as error:
        return error.args[0], None


def flat(record: Struct) -> list[int]:
    return [record[name] for name in RECORD]


def config(a: list[int]) -> Struct:
    return Struct(id=a[0], rho=a[1], cap=a[2], fipCap=a[3], consensus=Struct(zip(RECORD, a[4:9], strict=True)))


def random_config(rng: random.Random) -> list[int]:
    """Mostly configurations `validate` accepts, often with one field pushed to an edge."""
    levels = sorted(rng.randint(0, DENOM) for _ in range(3))
    share = lambda: rng.choice([0, 1, DENOM // 2, DENOM, rng.randint(0, DENOM)])  # noqa: E731
    slope = -rng.choice([0, 1, 190_132_864_846, rng.randint(0, 10**14), rng.randint(0, 2**63)])
    a = [100, share(), share(), rng.choice([0, share()]), levels[1], slope, rng.randint(0, 2**33), levels[0], levels[2]]
    if rng.random() < 0.45:
        field = rng.randrange(9)
        a[field] = rng.choice([0, 1, 99, 100, 2**64 - 1]) if field in (0, 6) else rng.choice([*EDGES, -rng.getrandbits(250)])
    return a


def pure_vectors(library: Library, rng: random.Random, count: int):
    """One call each, on fresh storage."""
    for i in range(count):
        a = random_config(rng)
        epoch = lambda: rng.choice([0, 1, 2**64 - 1, rng.randint(0, 2**33)])  # noqa: E731
        weight = lambda: rng.choice([*EDGES, rng.randint(0, DENOM), rng.randint(0, 2 * DENOM)])  # noqa: E731
        what = i % 6
        extra, call = {
            0: lambda: ([], lambda a: library.call("validate", config(a))),
            1: lambda: ([epoch()], lambda a: library.call("weightAt", config(a)["consensus"], a[9])),
            2: lambda: ([weight(), epoch()],
                        lambda a: library.call("envelope", config(a)["consensus"], a[9], a[10], a[1], a[2])),
            3: lambda: ([weight(), epoch(), weight()], lambda a: library.call("portion", config(a), a[9], a[10], a[11])),
            4: lambda: ([weight(), rng.choice([weight(), DENOM // 10, DENOM // 4, rng.randint(0, DENOM // 3)])],
                        lambda a: library.call("validShare", a[9], a[10])),
            5: lambda: ([rng.randint(0, DENOM), epoch(), epoch(), *promoted(rng)], lambda a: batch(library, a)),
        }[what]()  # fmt: skip
        a = [*a, *extra, *[0] * (7 - len(extra))]
        code, value = outcome(lambda: call(a))
        if isinstance(value, Struct):
            value = flat(value)
        elif isinstance(value, bool):
            value = [int(value)]
        elif isinstance(value, int):
            value = [value]
        yield what, a, code, value or []


def promoted(rng: random.Random) -> list[int]:
    shares = [rng.choice([DENOM // 10, DENOM // 4, rng.randint(DENOM // 10, DENOM // 4)]) for _ in range(rng.randint(0, 3))]
    return shares + [0] * (4 - len(shares))


def batch(library: Library, a: list[int]) -> list[int]:
    book = library.struct("Promotions")
    book["active"] = [Struct(id=101 + i, vault=501 + i, share=share) for i, share in enumerate(a[12:16]) if share]
    library.given = {"getOpenStream": lambda: config(a), "promotions": lambda: book}
    try:
        rows = library.call("gateBatch", a[9], a[10], a[11])
    finally:
        library.given = {}
    return [len(rows), *(word for row in rows for word in (row["id"], *flat(row["record"])))]


def histories(library: Library, rng: random.Random, count: int, length: int):
    """Sequences of calls to the promotion code, with an f02 that accepts everything. After each call,
    also a refused one, both sides must hold the same storage."""
    for _ in range(count):
        now, book, blockers = gate_open(2), library.struct("Promotions"), Struct(pendingWeightUntil=0)
        start = [
            100,
            DENOM,
            DENOM // 2,
            0,
            W1_RECORD.v_start,
            W1_RECORD.slope,
            W1_RECORD.t_start,
            W1_RECORD.floor,
            W1_RECORD.cap,
        ]
        open_ = config(start)
        yield 10, [*start, *[0] * 6, now], 0, stored(book, blockers)
        for _ in range(length):
            now += rng.choice([1, HOLD - 1, HOLD, HOLD, HOLD + 1])
            service = rng.choice([DENOM // 10, DENOM // 10, 3 * DENOM // 20, DENOM // 2])
            share = rng.choice([DENOM // 10, DENOM // 10, 3 * DENOM // 20, rng.randint(DENOM // 10, DENOM // 4)])
            some_id = rng.choice([101, book["highWater"], book["pending"]["id"], *[p["id"] for p in book["active"]] * 3])
            due = book["pending"]["id"] and now >= book["effective"]  # the actor settles before anything else
            what, extra, name = (13, [], "settle") if due and rng.random() < 0.9 else rng.choice([
                (11, [rng.choice([0, 501, 502]), share, service, now + HOLD], "promote"),
                (11, [rng.randint(503, 600), share, service, now + HOLD], "promote"),
                (11, [rng.randint(503, 600), share, service, now + HOLD], "promote"),
                (12, [some_id, service, now + HOLD], "demote"),
                (13, [], "settle"),
                (14, [some_id, rng.randrange(5)], "cancelPair"),
                (14, [0, 0], "cancelPair"),
            ])  # fmt: skip
            given = [OPERATIONS[x] if what == 14 and i == 1 else x for i, x in enumerate(extra)]
            trial, trial_blockers = copy.deepcopy(book), copy.deepcopy(blockers)
            library.given = {
                "getOpenStream": lambda: open_, "promotions": lambda: trial, "currentEpoch": lambda: now,
                "GateParamsLibrary.getGateCheckSlot": lambda: trial_blockers,
            } | {f"FVMRewards.{f}": lambda *_: None for f in (
                "setWeightRecords", "registerStream", "removeStream", "cancelPending", "cancelPendingWeight")}  # fmt: skip
            try:
                code, _ = outcome(lambda: library.call(name, *given))
            finally:
                library.given = {}
            if code == 0:
                book, blockers = trial, trial_blockers
            yield what, [*start, *extra, *[0] * (6 - len(extra)), now], code, stored(book, blockers)


def stored(book: Struct, blockers: Struct) -> list[int]:
    position = lambda p: [p["id"], p["vault"], p["share"]]  # noqa: E731
    return [book["highWater"], len(book["active"]), *position(book["pending"]), book["effective"], int(book["adding"]),
            blockers["pendingWeightUntil"], *(word for p in book["active"] for word in position(p))]  # fmt: skip


def encoded(vectors: list) -> bytes:
    """`Vector[]` as the ABI lays it out: every field takes whole words, so they simply follow each other."""
    words = [0x20, len(vectors)]
    for what, a, code, b in vectors:
        words += [what, *a, code, *b, *[0] * (31 - len(b))]
    return b"".join((word % 2**256).to_bytes(32, "big") for word in words)


def side_by_side() -> str:
    library, rng = compiled()["OpenStreams"], random.Random(118)
    vectors = [*pure_vectors(library, rng, 1_800), *histories(library, rng, 80, 16)]
    if any(len(a) != 16 or len(b) > 31 for _, a, _, b in vectors):
        raise ProofError("a vector does not fit its frame")
    worked = {what for what, _, code, _ in vectors if code == 0}
    if worked != {0, 1, 2, 3, 4, 5, 10, 11, 12, 13, 14} or max(b[1] for what, _, _, b in vectors if what >= 10) < 3:
        raise ProofError("the vectors miss a function, or never hold three promoted streams")
    root = project(tests=True)
    try:
        (root / "vectors.bin").write_bytes(encoded(vectors))
        run = forge(root, "test", "--match-contract", "SideBySideTest")
    finally:
        shutil.rmtree(root)  # our own temporary folder
    if run.returncode or "1 passed" not in run.stdout:
        raise ProofError(f"the interpreter and the EVM disagree:\n{run.stdout[-3000:]}{run.stderr[-1000:]}")
    panics, reverts = sum(code > 1 for _, _, code, _ in vectors), sum(code == 1 for _, _, code, _ in vectors)
    return f"{len(vectors):,} calls agree, {reverts} of them reverts and {panics} panics"


def random_gates() -> str:
    root = project(tests=True)
    try:
        good = forge(root, "test", "--match-contract", "^GateInvariantTest$")
        bad = forge(root, "test", "--match-contract", "BrokenGateInvariantTest")
    finally:
        shutil.rmtree(root)  # our own temporary folder
    names = ("NoGateIsRefused", "TheBurnKeepsItsShare", "TheWeightsNeverPassOne")
    if good.returncode or not all(f"[PASS] invariant_{name}" in good.stdout for name in names):
        raise ProofError(f"an invariant fails on the library:\n{good.stdout[-3000:]}{good.stderr[-1000:]}")
    if bad.returncode == 0 or "the weights pass 1" not in bad.stdout + bad.stderr:
        raise ProofError(f"the invariants do not notice a slope one atto too steep:\n{bad.stdout[-3000:]}")
    calls = [int(n) for n in re.findall(r"calls: (\d+)", good.stdout)]
    return f"{len(names)} invariants over {sum(calls):,} random calls, and the broken copy fails"


CHECKS = {
    "The interpreter and the EVM agree": side_by_side,
    "Random histories of gates": random_gates,
}
