"""Two checks on the proof engine itself.

* The symbolic runner and plain Python agree. For random and extreme inputs, exactly one of the
  paths found for a real function applies, and it ends in the value plain Python computes.
* The engine says no when it has to: to false claims, to claims about nothing, to code it does not
  model, to a counterexample that does not hold up, and it never loses an integer solution when it
  trades integers for reals.
"""

from __future__ import annotations

import random
from fractions import Fraction

import z3

from backedstreams import swa, theory
from backedstreams.f02 import DENOM, WeightRecord
from backedstreams.registry import FIL

from .engine import Num, Proof, ProofError, facts, integers, paths, reals, relaxed, term
from .registry import grants_of_three, real_module


def ready(found: list) -> list:
    """Each path with a solver that already knows its facts."""
    out = []
    for path in found:
        solver = z3.Solver()
        solver.add(*path.facts)
        out.append((path, solver))
    return out


def one_path_applies(found: list, inputs: dict, expected, *more, within=0) -> None:
    """Fix the inputs. One path must remain, and end in `expected`: numbers, or the name of an exception."""
    fixed = [*more, *(number.term == term(value, number.term) for number, value in inputs.items())]
    ends = []
    for path, solver in found:
        solver.push()
        solver.add(*fixed)
        answer = solver.check()
        if answer == z3.unknown:
            raise ProofError("the solver cannot tell whether a path applies")
        if answer == z3.sat:
            ends.append((path, solver.model()))
        solver.pop()
    if len(ends) != 1:
        raise ProofError(f"{len(ends)} paths apply to {list(inputs.values())}")
    path, model = ends[0]
    if path.error is not None:
        got = type(path.error).__name__
    else:
        got = [model.eval(term(x), model_completion=True) for x in path.value]
        got = [Fraction(x.numerator_as_long(), x.denominator_as_long()) if z3.is_real(x) else x.as_long() for x in got]
    if isinstance(got, str) or isinstance(expected, str):
        same = got == expected
    else:
        same = len(got) == len(expected) and all(abs(a - b) <= within for a, b in zip(got, expected, strict=True))
    if not same:
        raise ProofError(f"the runner says {got}, Python says {expected}, for {list(inputs.values())}")


class Key(Num):
    """The same number, usable as a dictionary key here."""

    __hash__ = object.__hash__

    def __eq__(self, other):
        return self is other


def keyed(numbers) -> list[Key]:
    return [Key(number.term) for number in numbers]


def plainly(call) -> list | str:
    try:
        return [Fraction(x) for x in call()]
    except Exception as error:  # noqa: BLE001 - the exception is the outcome to compare
        return type(error).__name__


def runner_matches_python() -> str:
    rng, compared = random.Random(118), 0

    names = keyed(integers("level slope ramp floor ceiling taken start epoch rho cap"))
    level, slope, ramp, floor, ceiling, taken, start, epoch, rho, cap = names

    def envelope(level, slope, ramp, floor, ceiling, taken, start, epoch, rho, cap):
        w1 = WeightRecord(level, slope, ramp, floor, ceiling)
        record = swa.envelope(w1, taken, start, rho, cap)
        return record.v_start, record.slope, record.t_start, record.floor, record.cap, record.at(epoch), w1.at(epoch)

    found = ready(paths(lambda: envelope(*(Num(n.term) for n in names)), facts(*(n >= -(10**40) for n in names))))
    for _ in range(80):
        low, middle, high = sorted(rng.randint(0, DENOM) for _ in range(3))
        values = [middle, -rng.choice([0, 1, 190_132_864_846, rng.randint(0, 10**15)]), rng.randint(0, 10**7), low, high,
                  rng.choice([0, DENOM // 10, rng.randint(0, DENOM)]), rng.randint(0, 10**7), rng.randint(0, 2 * 10**7),
                  rng.choice([0, 1, DENOM, DENOM + 1, -1, rng.randint(0, DENOM)]),
                  rng.choice([0, DENOM, rng.randint(0, DENOM)])]  # fmt: skip
        one_path_applies(found, dict(zip(names, values, strict=True)), plainly(lambda: envelope(*values)))
        compared += 1

    h, u, b, c, *flows = keyed(reals("h u b c A1 A2 A3 K1 K2 K3 f1 f2 f3"))

    def profit(h, u, b, c, *flows):
        return [theory.fake_profit(flows[:3], flows[3:6], h, 2, u, b, list(flows[6:]), c, dormant_h=0.25)]

    found = ready(paths(lambda: profit(*(Num(n.term) for n in (h, u, b, c, *flows))), []))
    for _ in range(50):
        values = [Fraction(rng.randint(0, 20), 20) for _ in range(4)] + [Fraction(rng.randint(0, 50)) for _ in flows]
        # The code adds floats, the runner exact fractions.
        one_path_applies(
            found,
            dict(zip((h, u, b, c, *flows), values, strict=True)),
            plainly(lambda: profit(*values)),
            within=Fraction(1, 10**9),
        )
        compared += 1

    code, given, _ = grants_of_three(real_module)
    found = ready(paths(lambda: [grants.get(i, 0) for grants in [code()] for i in range(3)], given))
    numbers = keyed(integers("K1 K2 K3 V1 V2 V3 envelope price"))
    for _ in range(30):
        values = [rng.randint(0, 200_000) * FIL for _ in range(3)] + [rng.randint(0, 10**11) for _ in range(3)]
        values += [rng.choice([0, 1, rng.randint(0, 90_000) * FIL]), rng.randint(1, 10**6)]
        frozen = [rng.random() < 0.2 for _ in range(3)]

        def plain():
            registry = real_module.Registry(None)
            for i in range(3):
                registry.hosted[i] = real_module.Hosted(i, i, 0, values[i], values[3 + i], frozen=frozen[i])
            paid = registry.grants(values[6], values[7])
            return [paid.get(i, 0) for i in range(3)]

        fixed = [z3.Bool(f"frozen{i}") == value for i, value in enumerate(frozen)]
        one_path_applies(found, dict(zip(numbers, values, strict=True)), plainly(plain), *fixed)
        compared += 1
    return f"{compared} random inputs to `envelope`, `fake_profit` and `grants`"


def engine_says_no() -> str:
    x, y = integers("x y")
    refused = 0

    def must_refuse(what: str, attempt) -> None:
        nonlocal refused
        if Proof(0, "", "").fails(attempt) is None:
            raise ProofError(f"the engine let through {what}")
        refused += 1

    half = lambda: x // 2  # noqa: E731
    must_refuse("a false claim", lambda p: p.prove("", facts(x >= 0), x > 0))
    must_refuse("a claim about nothing", lambda p: p.prove("", facts(x > 0, x < 0), x > 5))
    must_refuse("a condition that never happens", lambda p: p.prove_code(
        "", half, facts(x >= 0), lambda path: [("", z3.Implies((x < 0).term, (x > 5).term))]))  # fmt: skip
    must_refuse(
        "a false claim about code",
        lambda p: p.prove_code("", half, facts(x >= 0), lambda path: [("", term(path.value) * 2 == x.term)]),
    )
    must_refuse(
        "an exception on one path",
        lambda p: p.prove_code("", lambda: 1 // x, facts(x >= 0), lambda path: [("", path.error is None)]),
    )
    must_refuse("a true claim passed off as broken", lambda p: p.refute("", facts(x >= 0), x + 1 > 0, lambda read: ""))
    must_refuse("sound code passed off as broken", lambda p: p.refute_code(
        "", half, facts(x >= 0), lambda path: [("", term(path.value) <= x.term)], lambda read: ""))  # fmt: skip
    # Fermat, with exponents the solver cannot settle: "unknown" must not pass for a proof.
    a, b, c = integers("a b c")
    must_refuse("a question the solver gives up on", lambda p: p._prove(
        "", facts(a > 0, b > 0, c > 0, x > 2), (a**3 * x + b**3 * y != c**3 * x * y).term))  # fmt: skip
    for what, code in {"a symbolic power": lambda: 2 ** x, "a symbolic range": lambda: [0 for _ in range(x)],
                       "a negative divisor": lambda: 7 // -x}.items():  # fmt: skip
        try:
            paths(code, facts(x > 0))
        except (TypeError, NotImplementedError):
            refused += 1
        else:
            raise ProofError(f"the runner let through {what}")
    return f"{refused} unsound requests refused, {solutions_kept()} integer solutions kept by the relaxation"


def solutions_kept() -> int:
    """Random formulas over integers, each with a known solution: the relaxed formula must keep it."""
    rng, kept = random.Random(7), 0
    names, flag = z3.Ints("x y w"), z3.Bool("flag")

    def number(depth):
        if depth == 0:
            return rng.choice([*names, z3.IntVal(rng.randint(-3, 3))])
        a, b = number(depth - 1), number(depth - 1)
        return rng.choice([lambda: a + b, lambda: a - b, lambda: a * b, lambda: -a, lambda: z3.If(formula(0), a, b)])()

    def formula(depth):
        if depth == 0:
            a, b = number(1), number(1)
            return rng.choice([a < b, a <= b, a > b, a >= b, a == b, a != b, flag])
        a, b = formula(depth - 1), formula(depth - 1)
        return rng.choice([z3.And(a, b), z3.Or(a, b), z3.Not(a), z3.Implies(a, b)])

    while kept < 300:
        both, values, truth = [formula(2), formula(1)], [rng.randint(-4, 4) for _ in names], rng.random() < 0.5
        point = [(flag, z3.BoolVal(truth)), *((name, z3.IntVal(value)) for name, value in zip(names, values, strict=True))]
        if not all(z3.is_true(z3.simplify(z3.substitute(f, *point))) for f in both):
            continue
        over_reals = [
            (flag, z3.BoolVal(truth)),
            *((z3.Real(f"{name}~"), z3.RealVal(value)) for name, value in zip(names, values, strict=True)),
        ]
        if not all(z3.is_true(z3.simplify(z3.substitute(f, *over_reals))) for f in relaxed(both)):
            raise ProofError(f"the relaxation loses {values} for {both}")
        kept += 1
    return kept


CHECKS = {
    "The symbolic runner and Python agree": runner_matches_python,
    "The engine says no when it has to": engine_says_no,
}
