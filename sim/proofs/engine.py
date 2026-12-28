"""The proof engine: a symbolic runner for ordinary Python code, and a ledger of what was proved.

The theorems are about the code in `backedstreams/`, not about a copy of it. `paths` runs a real
function on numbers the solver chooses. Whenever the code compares two of them, the run splits and
both sides are followed, so the paths returned cover every input that satisfies the hypotheses. A
theorem is then one solver question per path: can the claim be false here?

    unsat      no input breaks the claim: proved
    sat        the solver hands over an input that breaks it: not proved
    unknown    the solver gave up: not proved

Nothing else counts as a proof. A theorem also has to show that its hypotheses can be met, and that
the same question finds the fault in deliberately broken versions of the code.
"""

from __future__ import annotations

import pathlib
import sys
import time
import types
from dataclasses import dataclass, field
from fractions import Fraction
from collections.abc import Callable, Iterable

import z3

# Limits are counted in the solver's own steps, not in seconds, so every machine gets the same answers.
LINEAR = 2_000_000  # for linear arithmetic: branches, and the first attempt at an obligation
PATIENT = 60_000_000  # for one obligation; giving up means "not proved"


class ProofError(Exception):
    """A claim that was not proved, or a broken claim that was not caught."""


# ---- numbers the solver chooses --------------------------------------------------------------


def exact(value) -> Fraction:
    """Python's 0.2 stands for one fifth here. The theorems are about numbers, not about floats."""
    return Fraction(repr(value)) if isinstance(value, float) else Fraction(value)


def term(value, like=None):
    """A solver term for a plain number, in the sort of `like`."""
    if isinstance(value, Num):
        return value.term
    if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
        raise TypeError(f"no solver term for {value!r}")
    fraction = exact(value)
    if fraction.denominator == 1 and (like is None or z3.is_int(like)):
        return z3.IntVal(fraction.numerator)
    return z3.Q(fraction.numerator, fraction.denominator)


class Truth:
    """A comparison between such numbers. Asking for its truth value splits the run."""

    __slots__ = ("term",)

    def __init__(self, term):
        self.term = term

    def __bool__(self) -> bool:
        return Run.current().decide(self.term)


class Num:
    """A number the solver chooses. Python code runs on it unchanged."""

    __slots__ = ("term",)

    def __init__(self, term):
        self.term = term

    def __repr__(self):
        return f"Num({self.term})"

    def __add__(self, other):
        return Num(self.term + term(other, self.term))

    def __sub__(self, other):
        return Num(self.term - term(other, self.term))

    def __mul__(self, other):
        return Num(self.term * term(other, self.term))

    def __radd__(self, other):
        return Num(term(other, self.term) + self.term)

    def __rsub__(self, other):
        return Num(term(other, self.term) - self.term)

    def __rmul__(self, other):
        return Num(term(other, self.term) * self.term)

    def __neg__(self):
        return Num(-self.term)

    def __pow__(self, power: int):
        out = term(1, self.term)
        for _ in range(power):  # a symbolic power raises TypeError here, on purpose
            out = out * self.term
        return Num(out)

    def __truediv__(self, other):
        return divide(self, other)

    def __rtruediv__(self, other):
        return divide(other, self)

    def __floordiv__(self, other):
        return floor_divide(self, other)

    def __rfloordiv__(self, other):
        return floor_divide(other, self)

    def __rshift__(self, places: int):
        return self if places == 0 else floor_divide(self, 1 << places)

    def __lt__(self, other):
        return Truth(self.term < term(other, self.term))

    def __le__(self, other):
        return Truth(self.term <= term(other, self.term))

    def __gt__(self, other):
        return Truth(self.term > term(other, self.term))

    def __ge__(self, other):
        return Truth(self.term >= term(other, self.term))

    def __eq__(self, other):
        return Truth(self.term == term(other, self.term)) if isinstance(other, (Num, int, float, Fraction)) else False

    def __ne__(self, other):
        return Truth(self.term != term(other, self.term)) if isinstance(other, (Num, int, float, Fraction)) else True

    def __bool__(self):
        return Run.current().decide(self.term != 0)

    __hash__ = None  # a symbolic number as a dictionary key would hide a comparison


def divide(a, b) -> Num:
    """a / b as the one number q with q * b = a. Dividing by zero raises, as in Python."""
    if b == 0:
        raise ZeroDivisionError
    top, bottom = (z3.ToReal(x) if z3.is_int(x) else x for x in (term(a), term(b)))
    if not isinstance(b, Num):
        return Num(top * z3.Q(exact(b).denominator, exact(b).numerator))
    return Run.current().define("quotient", z3.RealSort(), (top, bottom), lambda q: [q * bottom == top])


def floor_divide(a, b) -> Num:
    """a // b as the one integer q with q * b <= a < q * b + b. Only positive divisors are used."""
    if b == 0:
        raise ZeroDivisionError
    if b < 0:
        raise NotImplementedError("floor division by a negative number")
    top, bottom = term(a), term(b)
    return Run.current().define("floor", z3.IntSort(), (top, bottom), lambda q: [q * bottom <= top, top < q * bottom + bottom])


def facts(*comparisons: Truth) -> list:
    return [comparison.term for comparison in comparisons]


def integer(name: str) -> Num:
    return Num(z3.Int(name))


def real(name: str) -> Num:
    return Num(z3.Real(name))


def integers(names: str) -> list[Num]:
    return [integer(name) for name in names.split()]


def reals(names: str) -> list[Num]:
    return [real(name) for name in names.split()]


# ---- running code on them --------------------------------------------------------------------


@dataclass
class Path:
    """One way through the code: what had to be true to get here, and what came out."""

    facts: list
    value: object = None
    error: Exception | None = None


class Unreachable(Exception):
    pass


class Run:
    """One pass through the code, following a script of decisions and extending it as it goes."""

    _now: Run | None = None

    def __init__(self, given: list, script: list[bool]):
        self.facts = list(given)
        self.script = script
        self.step = 0
        self.other_side: list[list[bool]] = []
        self.defined: dict[tuple, Num] = {}
        self.solver = linear()  # at worst, a branch looks possible when it is not
        self.solver.set("rlimit", LINEAR)
        self.solver.add(relaxed(self.facts))

    @classmethod
    def current(cls) -> Run:
        if cls._now is None:
            raise ProofError("a symbolic number was compared outside a run")
        return cls._now

    def learn(self, fact) -> None:
        self.facts.append(fact)
        self.solver.add(relaxed([fact]))

    def possible(self, fact) -> bool:
        return self.solver.check(*relaxed([fact])) != z3.unsat  # unknown counts as possible

    def decide(self, condition) -> bool:
        condition = z3.simplify(condition)
        if z3.is_true(condition) or z3.is_false(condition):
            return z3.is_true(condition)
        if self.step < len(self.script):
            choice = self.script[self.step]
        else:
            yes, no = self.possible(condition), self.possible(z3.Not(condition))
            if not yes and not no:
                raise Unreachable
            choice = yes
            if yes and no:
                self.other_side.append(self.script[: self.step] + [False])
            self.script = self.script + [choice]
        self.step += 1
        self.learn(condition if choice else z3.Not(condition))
        return choice

    def define(self, kind: str, sort, parts: tuple, law: Callable) -> Num:
        """Name the one number that satisfies `law`. The same question gets the same name."""
        key = (kind, *(z3.simplify(part, som=True).sexpr() for part in parts))
        if key not in self.defined:
            fresh = z3.FreshConst(sort, kind)
            for fact in law(fresh):
                self.learn(fact)
            self.defined[key] = Num(fresh)
        return self.defined[key]


def paths(code: Callable, given: Iterable, limit: int = 5_000) -> list[Path]:
    """Every path `code` can take on inputs that satisfy `given`. Exceptions are outcomes too."""
    given, todo, done = list(given), [[]], []
    while todo:
        run = Run(given, todo.pop())
        outer, Run._now = Run._now, run
        try:
            done.append(Path(run.facts, value=code()))
        except Unreachable:
            pass
        except (ProofError, TypeError, NotImplementedError):
            raise  # the runner met something it does not model: never call that a proof
        except Exception as error:
            done.append(Path(run.facts, error=error))
        finally:
            Run._now = outer
        todo += run.other_side
        if len(done) > limit:
            raise ProofError(f"more than {limit} paths")
    if not done:
        raise ProofError("no path at all: the hypotheses contradict each other")
    return done


# ---- asking the solver -----------------------------------------------------------------------


RELAXED: dict[int, tuple] = {}


class NoCounterpart(ProofError):
    """Sets and tables have no version over the reals. Such questions go to the exact solver only."""


def relaxed(constraints: list) -> list:
    """The same constraints over the reals. If those have no solution, the integers have none.

    Between integers `a < b` becomes `a + 1 <= b`, which says the same and survives the change of sort.
    """
    K = z3

    def number(node):
        kind = node.decl().kind()
        if K.is_int_value(node):
            return K.RealVal(node.as_long())
        if kind == K.Z3_OP_UNINTERPRETED and K.is_const(node):
            return K.Real(node.decl().name() + "~") if K.is_int(node) else node
        if K.is_rational_value(node):
            return node
        if kind == K.Z3_OP_ITE:
            return K.If(formula(node.arg(0), True), number(node.arg(1)), number(node.arg(2)))
        parts = [number(child) for child in node.children()]
        if kind == K.Z3_OP_TO_REAL:
            return parts[0]
        if kind == K.Z3_OP_ADD:
            return K.Sum(parts)
        if kind == K.Z3_OP_MUL:
            return K.Product(parts)
        if kind == K.Z3_OP_UMINUS:
            return -parts[0]
        if kind == K.Z3_OP_SUB:
            return parts[0] - K.Sum(parts[1:])
        raise NoCounterpart(str(node.decl()))

    def compare(kind, node):
        a, b = number(node.arg(0)), number(node.arg(1))
        gap = 1 if K.is_int(node.arg(0)) else 0
        if kind == "<=":
            return a <= b
        if kind == ">=":
            return a >= b
        if kind == "<":
            return a + gap <= b if gap else a < b
        return a >= b + gap if gap else a > b

    straight = {K.Z3_OP_LE: "<=", K.Z3_OP_LT: "<", K.Z3_OP_GE: ">=", K.Z3_OP_GT: ">"}
    turned = {K.Z3_OP_LE: ">", K.Z3_OP_LT: ">=", K.Z3_OP_GE: "<", K.Z3_OP_GT: "<="}

    def formula(node, holds: bool):
        kind = node.decl().kind()
        if kind in straight:
            return compare((straight if holds else turned)[kind], node)
        if kind in (K.Z3_OP_EQ, K.Z3_OP_DISTINCT) and K.is_arith(node.arg(0)) and node.num_args() == 2:
            if holds == (kind == K.Z3_OP_EQ):
                return number(node.arg(0)) == number(node.arg(1))
            return K.Or(compare("<", node), compare(">", node))
        if kind == K.Z3_OP_NOT:
            return formula(node.arg(0), not holds)
        if kind == K.Z3_OP_IMPLIES:
            sides = [formula(node.arg(0), not holds), formula(node.arg(1), holds)]
            return K.Or(sides) if holds else K.And(sides)
        if kind in (K.Z3_OP_AND, K.Z3_OP_OR):
            sides = [formula(child, holds) for child in node.children()]
            return K.And(sides) if holds == (kind == K.Z3_OP_AND) else K.Or(sides)
        if K.is_true(node) or K.is_false(node):
            return K.BoolVal(K.is_true(node) == holds)
        if K.is_const(node):
            return node if holds else K.Not(node)
        raise NoCounterpart(str(node.decl()))

    out = []
    for constraint in constraints:
        known = RELAXED.get(constraint.get_id())
        if known is None:  # the solver reuses a number once its term is dropped, so keep the term too
            known = RELAXED[constraint.get_id()] = constraint, formula(constraint, True)
        out.append(known[1])
    return out


def linear() -> z3.Solver:
    """A solver that does not look inside products. On relaxed constraints it is plain linear arithmetic."""
    solver = z3.Solver()
    solver.set("smt.arith.nl", False)
    return solver


def quickly(constraints: list) -> bool:
    """No solution even with reals for integers and any value for each product, so none at all."""
    solver = linear()
    solver.set("rlimit", LINEAR)
    try:
        solver.add(relaxed(constraints))
    except NoCounterpart:
        return False
    return solver.check() == z3.unsat


def ask(constraints: list, patience: int = PATIENT):
    """("unsat", None), ("sat", model) or ("unknown", None).

    From cheap to thorough. The linear attempt and the one over the reals solve a weaker problem: no
    solution there means none here, and no other answer of theirs counts.
    """
    if quickly(constraints):
        return "unsat", None
    for solver, problem, budget, exact_problem in (
        (z3.Solver(), lambda: constraints, min(4_000_000, patience), True),
        (z3.SolverFor("QF_NRA"), lambda: relaxed(constraints), patience, False),
        (z3.Solver(), lambda: constraints, patience, True),
    ):
        solver.set("rlimit", budget)
        try:
            solver.add(problem())
        except NoCounterpart:
            continue
        answer = solver.check()
        if answer == z3.unsat:
            return "unsat", None
        if answer == z3.sat and exact_problem:
            return "sat", solver.model()
    return "unknown", None


def checks_out(model, constraints: list) -> bool:
    """Put the solver's numbers back into every constraint. An answer of "sat" is not taken on trust."""
    return all(z3.is_true(model.eval(constraint, model_completion=True)) for constraint in constraints)


def value_of(model, number) -> int | Fraction:
    """The number a counterexample gives to a term, exactly."""
    result = model.eval(number.term if isinstance(number, Num) else number, model_completion=True)
    if z3.is_int_value(result):
        return result.as_long()
    if z3.is_rational_value(result):
        return Fraction(result.numerator_as_long(), result.denominator_as_long())
    raise ProofError(f"the counterexample has no exact value for {number}: {result}")


# ---- the ledger ------------------------------------------------------------------------------


@dataclass
class Proof:
    """One theorem: the obligations it discharged, and the broken versions it caught."""

    number: int
    title: str
    code: str
    obligations: int = 0  # answered "unsat" on the code as it stands
    on_repaired: int = 0  # the same, on a file with a finding repaired
    paths: int = 0
    not_empty: int = 0  # hypotheses shown to have at least one solution
    seconds: float = 0.0
    slowest: float = 0.0
    caught: list[tuple[str, str]] = field(default_factory=list)
    findings: list[tuple[str, str, str]] = field(default_factory=list)
    notes: list[tuple[str, str]] = field(default_factory=list)

    def can_hold(self, given: Iterable, what: str = "the hypotheses") -> None:
        """Some input satisfies them. A theorem about nothing is refused."""
        given = list(given)
        answer, model = self._ask(given)
        if answer != "sat" or not checks_out(model, given):
            raise ProofError(f"T{self.number}: no input found for {what} ({answer})")
        self.not_empty += 1

    def prove(self, name: str, given: Iterable, claim) -> None:
        """No input that satisfies `given` breaks `claim`, and some input satisfies `given`."""
        given = list(given)
        self.can_hold(given, name)
        self._prove(name, given, claim.term if isinstance(claim, Truth) else claim)

    def prove_code(self, name: str, code: Callable, given: Iterable, claims: Callable) -> list[Path]:
        """`claims(path)` lists what must hold at the end of every path of `code`. A claim of the form
        "if P then Q" also needs a path on which P can happen."""
        given = list(given)
        self.can_hold(given, name)
        found = paths(code, given)
        self.paths += len(found)
        reached: dict[str, bool] = {}
        for i, path in enumerate(found, start=1):
            wanted = [(label, z3.BoolVal(claim) if isinstance(claim, bool) else claim) for label, claim in claims(path)]
            if not wanted:
                continue
            if len(wanted) > 1 and self._timed(quickly, [*path.facts, z3.Not(z3.And([claim for _, claim in wanted]))]):
                self.obligations += len(wanted)
            else:
                for label, claim in wanted:
                    self._prove(f"{name}, path {i} of {len(found)}, {label}", path.facts, claim)
            for label, claim in wanted:
                if z3.is_implies(claim) and not reached.get(label):
                    premise = [*path.facts, claim.arg(0)]
                    answer, model = self._ask(premise, 10_000_000)
                    reached[label] = answer == "sat" and checks_out(model, premise)
        for label, happened in reached.items():
            if not happened:
                raise ProofError(f"T{self.number}, {name}, {label}: its condition never happens")
            self.not_empty += 1
        return found

    def _prove(self, name: str, given: list, claim) -> None:
        answer, model = self._ask([*given, z3.Not(claim)])
        if answer != "unsat":
            raise ProofError(f"T{self.number}, {name}: {answer}{f' at {model}' if model else ''}")
        self.obligations += 1

    def fails(self, attempt: Callable[[Proof], None]) -> str | None:
        """Run the same proof on something broken. Returns why it failed, or None if it went through."""
        trial = Proof(self.number, self.title, self.code)
        try:
            attempt(trial)
        except ProofError as error:
            return str(error)
        return None

    def refute(self, name: str, given: Iterable, claim, replay: Callable[[Callable], str]) -> None:
        """A broken claim: the solver must break it, and the input it finds must break the real code."""
        claim = claim.term if isinstance(claim, Truth) else claim
        constraints = [*given, z3.Not(claim)]
        answer, model = self._ask(constraints)
        if answer != "sat":
            raise ProofError(f"T{self.number}: the broken version '{name}' was not caught ({answer})")
        if not checks_out(model, constraints):
            raise ProofError(f"T{self.number}: the counterexample to '{name}' does not check out")
        self.caught.append((name, replay(lambda number: value_of(model, number))))

    def refute_code(self, name: str, code: Callable, given: Iterable, claims: Callable, replay: Callable) -> None:
        """Broken code: some path must break some claim, on numbers that `replay` then feeds to plain Python."""
        given = list(given)
        for path in paths(code, given):
            for _, claim in claims(path):
                claim = z3.BoolVal(claim) if isinstance(claim, bool) else claim
                constraints = [*path.facts, z3.Not(claim)]
                answer, model = self._ask(constraints, 10_000_000)
                if answer != "sat":
                    continue
                if not checks_out(model, constraints):
                    raise ProofError(f"T{self.number}: the counterexample to '{name}' does not check out")
                self.caught.append((name, replay(lambda number: value_of(model, number))))
                return
        raise ProofError(f"T{self.number}: the broken version '{name}' was not caught")

    def _ask(self, constraints: list, patience: int = PATIENT):
        return self._timed(ask, constraints, patience)

    def _timed(self, question: Callable, *details):
        started = time.process_time()  # CPU time, so a busy machine does not change the figure
        answer = question(*details)
        spent = time.process_time() - started
        self.seconds += spent
        self.slowest = max(self.slowest, spent)
        return answer


THEOREMS: dict[int, tuple[str, str, Callable[[Proof], None]]] = {}


def theorem(number: int, title: str, code: str):
    def register(function):
        if number in THEOREMS:
            raise ValueError(f"theorem {number} is defined twice")
        THEOREMS[number] = (title, code, function)
        return function

    return register


# ---- broken and repaired twins of the real files ------------------------------------------------


def twin(module: types.ModuleType, *edits: tuple[str, str]) -> types.ModuleType:
    """The same source file with a few words changed. Refuses to run if the words have moved."""
    source = pathlib.Path(module.__file__).read_text()
    for old, new in edits:
        if source.count(old) != 1:
            raise ProofError(f"{module.__name__}: expected exactly one '{old}', found {source.count(old)}")
        source = source.replace(old, new)
    name = f"{module.__name__}_twin{sum(key.startswith(module.__name__ + '_twin') for key in sys.modules)}"
    copy = types.ModuleType(name)
    copy.__file__, copy.__package__ = module.__file__, module.__package__
    sys.modules[name] = copy
    exec(compile(source, module.__file__, "exec"), copy.__dict__)
    return copy


def finding(proof: Proof, name: str, module, attempt: Callable, repair: list[tuple[str, str]], replay: Callable[[], str]):
    """A hypothesis the code does not enforce. `attempt(proof, module)` is the theorem without it.

    While the gap is open, `replay` shows it on the real code and the theorem must go through on the
    repaired twin. Once the repair is in the file, the theorem goes through as it stands.
    """
    if proof.fails(lambda trial: attempt(trial, module)) is None:
        proof.findings.append((name, "closed", "the theorem now holds without the extra hypothesis"))
        return
    shown = replay()
    repaired = Proof(proof.number, proof.title, proof.code)
    attempt(repaired, twin(module, *repair))
    proof.on_repaired += repaired.obligations
    proof.seconds += repaired.seconds
    proof.notes += [(f"{name.split('.')[0]} repaired, {label}", note) for label, note in repaired.notes]
    proof.findings.append((name, "open", shown))
