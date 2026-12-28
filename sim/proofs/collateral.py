"""T4 to T8: what a fake stream can expect, and what an honest one keeps.

Setting. A fake is exposed with probability h in each quarter, and s = 1 - h is the chance that it
is not. W stands for s ** (j - 1), the chance that it is still there in quarter j, and Q for s ** D,
where D is the number of quarters a payout waits. Neither carries a bound on j or D: a proof for any
W and Q between 0 and 1 is a proof for every quarter and every delay.

Each unbounded proof is an induction over quarters on the formula for one quarter. The formula is
then shown to be the code: `fake_profit` and the sum of the quarters are the same polynomial.
"""

from __future__ import annotations

from fractions import Fraction

import z3

from backedstreams import rules, theory
from backedstreams import registry as registry_module
from backedstreams.registry import FIL, Params, Registry

from .engine import Num, Proof, ProofError, Run, facts, integer, integers, real, reals, term, theorem, twin

HORIZONS = [(quarters, 2) for quarters in range(1, 13)] + [(q, d) for d in (0, 1, 3, 4) for q in range(1, 6)]
MARGIN = Fraction(1, 40)  # 10% a year, per quarter


def released(s, Q, u):
    """Expected share of a payout that gets out, over the chance of being there when it is granted."""
    return (1 - u) * s * Q + u * s


def quarter(W, s, wait, u, b, c, payout, collateral, fee):
    """What one quarter adds to the expected profit. `wait` is the chance its escrow gets out."""
    at_risk = (1 - s) * (1 - b) + c
    return W * (u * s * payout - fee - at_risk * collateral) + (1 - u) * payout * wait


def same(a, b) -> bool:
    """Equal as polynomials: multiplied out, their difference has no term left."""
    return not multiplied_out(term(a) - term(b))


def multiplied_out(node) -> dict[tuple, Fraction]:
    """A polynomial as {sorted variables of a product: coefficient}, without the zero coefficients."""
    kind, parts = node.decl().kind(), node.children()
    if z3.is_rational_value(node) or z3.is_int_value(node):
        value = Fraction(str(node))
        return {(): value} if value else {}
    if kind == z3.Z3_OP_UNINTERPRETED and not parts:
        return {(node.decl().name(),): Fraction(1)}
    if kind == z3.Z3_OP_TO_REAL:
        return multiplied_out(parts[0])
    if kind == z3.Z3_OP_UMINUS:
        return {product: -value for product, value in multiplied_out(parts[0]).items()}
    if kind not in (z3.Z3_OP_ADD, z3.Z3_OP_SUB, z3.Z3_OP_MUL):
        raise ProofError(f"not a polynomial: {node.decl()}")
    out = multiplied_out(parts[0])
    for part in map(multiplied_out, parts[1:]):
        if kind == z3.Z3_OP_MUL:
            terms = [(tuple(sorted(p + q)), x * y) for p, x in out.items() for q, y in part.items()]
            out = {}
        else:
            terms = [(p, x if kind == z3.Z3_OP_ADD else -x) for p, x in part.items()]
        for product, value in terms:
            out[product] = out.get(product, Fraction(0)) + value
        out = {product: value for product, value in out.items() if value}
    return out


def chances(*numbers):
    """0 < x < 1 for the first, 0 <= x <= 1 for the others."""
    first, *others = numbers
    return facts(0 < first, first < 1, *(0 <= x for x in others), *(x <= 1 for x in others))


def the_formula_is_the_code(proof: Proof, dormant: bool, module=theory, horizons=HORIZONS) -> None:
    """`fake_profit` equals the sum of `quarter` over the payouts, less the rent and risk of the
    collateral in the quarters after the last one. Every horizon of up to twelve quarters at the
    default delay, and up to five quarters at delays 0, 1, 3 and 4."""
    s, u, b, c = reals("s u b c")
    t = real("t") if dormant else s  # chance of not being exposed in a quarter after the last payout
    given = [*chances(s, u, b), *facts(b < 1, c >= 0), *(facts(0 <= t, t <= 1) if dormant else [])]
    for quarters, delay in horizons:
        A, K, F = (reals(" ".join(f"{name}{j}" for j in range(1, quarters + 1))) for name in ("A", "K", "fee"))

        def code():
            extra = {"dormant_h": 1 - t} if dormant else {}
            profit = module.fake_profit(A, K, 1 - s, delay, u, b, F, c, **extra)
            return profit, max(K[-delay - 1 :])

        def claims(path):
            profit, last = path.value
            total, W = Num(z3.RealVal(0)), Num(z3.RealVal(1))
            for j in range(quarters):
                there = min(delay + 1, quarters - j)  # quarters its escrow waits while the stream is still paid
                wait = W * s**there * t ** (delay + 1 - there)
                total += quarter(W, s, wait, u, b, c, A[j], K[j], F[j])
                W *= s
            for _ in range(delay):
                total -= W * ((1 - t) * (1 - b) + c) * last
                W *= t
            return [("same polynomial", same(profit, total))]

        proof.prove_code(f"{quarters} quarters, delay {delay}", code, [*given, *facts(*(k >= 0 for k in K))], claims)


# ---- T4 --------------------------------------------------------------------------------------


def the_rule(h, delay, u, b):
    return theory.payout_per_collateral(h, delay, u, b)


@theorem(4, "Self-payment has nonpositive expected profit under the collateral and exposure assumptions", "theory.fake_profit, theory.payout_per_collateral")
def no_profitable_fake(proof: Proof) -> None:
    """Set the rule for an exposure h*. If the true exposure is h* or more and K >= A / lam(h*) in
    every quarter, the expected profit is at most 0: for any payouts, any number of quarters, any
    delay, any split between money paid at once and escrow, any bounty below 1, any cost of capital
    and any fee, both possibly zero. With any less collateral, a fake that lasts makes a profit."""
    s, s0, Q, Q0, u, b, c, W = reals("s s0 Q Q0 u b c W")
    A, K, fee, so_far, r, r0 = reals("A K fee so_far r r0")
    base = [*chances(s, u, b), *facts(b < 1, c >= 0, s <= s0, s0 < 1, 0 < W, W <= 1, A >= 0, K >= 0, fee >= 0)]
    powers = facts(0 < Q, Q <= Q0, Q0 <= 1)
    proof.can_hold([*base, *powers])

    # Q = s ** D and Q0 = s0 ** D, for every D: true at D = 0, and kept from D to D + 1.
    proof.prove("powers stay ordered", [*base, *powers], z3.And(*facts(0 < Q * s, Q * s <= Q0 * s0, Q0 * s0 <= 1)))
    # More exposure releases less.
    gains = released(s, Q, u), released(s0, Q0, u)
    proof.prove("release falls with exposure", [*base, *powers], z3.And(*facts(0 < gains[0], gains[0] <= gains[1])))
    # K >= A / lam(h*), read from the code, says that the risk on K pays for A.
    for delay in range(7):
        proof.prove_code(
            f"the rule at delay {delay}",
            lambda: the_rule(1 - s0, delay, u, b),
            [*base, *facts(0 < s0)],
            lambda path: [("K covers A", z3.Implies(term(path.value * K) >= term(A), covers(s0, s0**delay, u, b, A, K)))],
        )
    lam = real("lam")  # and for any delay: lam is the number that times r0 gives (1 - b) * h*
    proof.prove("the rule at any delay", [*base, *facts(0 < r0, lam * r0 == (1 - b) * (1 - s0), lam * K >= A)],
                ((1 - b) * (1 - s0) * K >= A * r0).term)  # fmt: skip
    # One quarter, at any age W, nets at most zero.
    one = [*base, *facts(0 < r, r <= r0, (1 - b) * (1 - s0) * K >= A * r0)]
    proof.prove("payout within the risk", one, term(A * r) <= term(((1 - s) * (1 - b) + c) * K + fee))
    net = real("net")
    proof.prove("one quarter", [*base, *facts(net <= 0)], (W * net <= 0).term)
    proof.prove("split of W", base, term(quarter(W, s, W * s * Q, u, b, c, A, K, fee))
                == term(W * (A * released(s, Q, u) - ((1 - s) * (1 - b) + c) * K - fee)))  # fmt: skip
    # So the total never rises above zero, quarter after quarter, and waiting for the escrow only costs.
    proof.prove("induction", [*base, *facts(so_far <= 0, net <= 0)],
                z3.And(*facts(so_far + W * net <= 0, 0 < W * s, W * s <= 1)))  # fmt: skip
    proof.prove("waiting", base, (W * ((1 - s) * (1 - b) + c) * K >= 0).term)
    the_formula_is_the_code(proof, dormant=False)
    a_lasting_fake(proof)
    any_less_is_not_enough(proof)

    no_bounty = twin(theory, ("(h_j * (1 - bounty) + capital_rate)", "(h_j + capital_rate)"))
    reason = proof.fails(lambda trial: the_formula_is_the_code(trial, False, no_bounty, [(2, 2)]))
    here, there = (module.fake_profit([1.0], [5.0], 0.15) for module in (theory, no_bounty))
    if reason is None or here == there:
        raise ProofError("T4: a different `fake_profit` still passed for the formula")
    proof.caught.append(("bounty left out of `fake_profit`", f"the same fake is worth {there:+.2f} instead of {here:+.2f}"))

    third = Fraction(1, 2), 2, Fraction(1, 5), Fraction(1, 5)
    beaten(proof, "10% less collateral than the rule asks", 6, third, lambda lam: lam * Fraction(10, 9))
    beaten(proof, "rule set for 15% exposure, truth at 10%", 14, (Fraction(1, 10), *third[1:]),
           lambda _: the_rule(Fraction(3, 20), *third[1:]))  # fmt: skip
    forgets = twin(theory, ("s ** (delay + 1) + upfront * s", "s ** (delay + 1)"))
    beaten(proof, "the part paid at once left out of lam", 6, third,
           lambda _: forgets.payout_per_collateral(*third))  # fmt: skip


def covers(s, Q, u, b, A, K):
    return term((1 - b) * (1 - s) * K) >= term(A * released(s, Q, u))


def a_lasting_fake(proof: Proof) -> None:
    """What `fake_profit` returns for N payouts of 1 with collateral k each, in closed form: h times it
    is (1 - s ** N) * (release - fee - risk * k) - s ** N * (1 - s ** D) * risk * k."""
    s, u, b, c, k, fee = reals("s u b c k fee")
    risk = (1 - s) * (1 - b) + c
    for quarters, delay in HORIZONS:
        n = quarters
        proof.prove_code(
            f"{n} equal payouts, delay {delay}",
            lambda: theory.fake_profit([1] * n, [k] * n, 1 - s, delay, u, b, [fee] * n, c),
            [*chances(s, u, b), *facts(b < 1, c >= 0, k >= 0, fee >= 0)],
            lambda path: [("closed form", same(
                (1 - s) * path.value,
                (1 - s**n) * (released(s, s**delay, u) - fee - risk * k) - s**n * (1 - s**delay) * risk * k))],
        )  # fmt: skip


def any_less_is_not_enough(proof: Proof) -> None:
    """Post only a part of what the rule asks, and a fake that runs long enough makes a profit. This is
    the closed form of `a_lasting_fake` with neither fees nor capital cost, for every N and D."""
    s, Q, u, b, X, part, r = reals("s Q u b X part r")  # X = s ** N after N quarters
    given = [*chances(s, u, b), *facts(b < 1, 0 < Q, Q <= 1, 0 < X, X <= 1, 0 < part, part < 1, 0 < r)]
    proof.can_hold([*given, *facts(X < 1 - part)])
    h = 1 - s
    # s ** 0 + ... + s ** (N - 1) = (1 - s ** N) / h, by induction on N.
    proof.prove("geometric sum", given, term((1 - X) + h * X) == term(1 - X * s))
    # h times the profit of N payouts of 1, with collateral part / lam = part * r / ((1 - b) * h).
    risk = part * r  # (1 - b) * h * K
    scaled = (1 - X) * (r - risk) - X * (1 - Q) * risk
    proof.prove("a shorter collateral loses", [*given, *facts(X < 1 - part)], (scaled > 0).term)


def beaten(proof: Proof, name: str, quarters: int, setting, ratio) -> None:
    """The solver picks payouts that beat a wrong rule. Plain fractions confirm the profit."""
    h, delay, u, b = setting
    A = reals(" ".join(f"A{j}" for j in range(1, quarters + 1)))
    lam = ratio(the_rule(h, delay, u, b))
    given = facts(*(a >= 0 for a in A), sum(A) == 1)

    def profit(payouts):
        return theory.fake_profit(payouts, [a / lam for a in payouts], h, delay, u, b, [0] * len(payouts), 0)

    def replay(read):
        gain = profit([Fraction(read(a)) for a in A])
        if gain <= 0:
            raise ProofError(f"'{name}' does not replay")
        return f"a fake expects {float(gain):+.1%} of what it is paid over {quarters} quarters"

    proof.refute_code(name, lambda: profit(A), given, lambda path: [("no profit", term(path.value) <= 0)], replay)


# ---- T5 --------------------------------------------------------------------------------------


@theorem(5, "Hit and run does not pay, even if nobody watches the exit", "theory.payout_per_collateral_dormant_safe")
def hit_and_run(proof: Proof) -> None:
    """Under lam_0(h*) = (1 - b) * h* / (1 - h*), the expected profit is at most 0 whatever the
    scrutiny after the last payout, down to none at all, and however it changes from one quarter to
    the next. lam_0 is never looser than lam, and it is the loosest ratio with this property."""
    s, s0, Q, t, u, b, c, W = reals("s s0 Q t u b c W")
    A, K, fee, wait, so_far, net = reals("A K fee wait so_far net")
    base = [*chances(s, u, b), *facts(b < 1, c >= 0, s <= s0, s0 < 1, 0 < W, W <= 1, A >= 0, K >= 0, fee >= 0)]
    rule = facts((1 - b) * (1 - s0) * K >= A * s0)
    proof.can_hold([*base, *rule])

    proof.prove_code(
        "the rule",
        lambda: theory.payout_per_collateral_dormant_safe(1 - s0, b),
        [*base, *facts(0 < s0)],
        lambda path: [("K covers A", z3.Implies(term(path.value * K) >= term(A), z3.And(*rule)))],
    )
    # An escrow can only get out if the stream survived its own quarter: wait <= W * s, for every
    # delay and every exposure 1 - t in the quarters that follow.
    proof.prove("escrow never beats survival", [*base, *facts(0 <= wait, wait <= W * s, 0 <= t, t <= 1)],
                z3.And(*facts(0 <= wait * t, wait * t <= W * s)))  # fmt: skip
    per_unit = [*base, *rule, *facts(0 <= Q, Q <= s)]  # Q = wait / W here
    proof.prove("one quarter", per_unit,
                term(u * s * A + (1 - u) * A * Q) <= term(((1 - s) * (1 - b) + c) * K + fee))  # fmt: skip
    proof.prove("induction", [*base, *facts(so_far <= 0, net <= 0)],
                z3.And(*facts(so_far + W * net <= 0, 0 < W * s, W * s <= 1)))  # fmt: skip
    proof.prove("waiting", [*base, *facts(0 <= t, t <= 1)], (W * ((1 - t) * (1 - b) + c) * K >= 0).term)
    the_formula_is_the_code(proof, dormant=True)
    # Never looser than lam: the release it assumes is at least as large, for every delay.
    proof.prove("stricter than lam", [*base, *facts(0 < Q, Q <= 1)], (released(s, Q, u) <= s).term)

    # Tight: one quarter, no scrutiny afterwards, any shortfall.
    part = real("part")

    def one_quarter():
        lam = theory.payout_per_collateral_dormant_safe(1 - s, b)
        return theory.fake_profit([1], [part / lam], 1 - s, 2, u, b, [0], 0, dormant_h=0)

    proof.prove_code("any less loses", one_quarter, [*chances(s, u, b), *facts(b < 1, 0 < part, part < 1)],
                     lambda path: [("profit", term(path.value) > 0)])  # fmt: skip

    h = Fraction(3, 20)
    for name, ratio in {
        "default rule at 15%, exit not watched": the_rule(h, 2, Fraction(1, 5), Fraction(1, 5)),
        "dormant-safe rule computed for a one-quarter escrow": twin(
            theory, ("delay=0, upfront=1.0", "delay=1, upfront=0.2")
        ).payout_per_collateral_dormant_safe(h, Fraction(1, 5)),
    }.items():
        runs(proof, name, h, ratio)


def runs(proof: Proof, name: str, h: Fraction, lam) -> None:
    A = real("A")

    def profit(payout):
        return theory.fake_profit([payout], [payout / lam], h, 2, Fraction(1, 5), Fraction(1, 5), [0], 0, dormant_h=0)

    def replay(read):
        gain = profit(Fraction(read(A)))
        if gain <= 0:
            raise ProofError(f"'{name}' does not replay")
        return f"one quarter, then exit: {float(gain / Fraction(read(A))):+.2%} of the payout"

    proof.refute_code(name, lambda: profit(A), facts(A == 1), lambda path: [("no profit", term(path.value) <= 0)], replay)


# ---- T6 --------------------------------------------------------------------------------------


def hosting(streams, params, module=registry_module) -> Registry:
    """The real registry, with streams that hold the given collateral and settled the given volume."""
    registry = module.Registry(None, params)
    for i, (collateral, volume) in enumerate(streams):
        registry.hosted[i] = module.Hosted(i, i, 0, collateral=collateral, volume_usd=volume)
    return registry


@theorem(6, "Linear grants do not grow by splitting unless the per-stream ceiling binds", "registry.Registry.grants, theory.fake_profit")
def splitting(proof: Proof) -> None:
    """Several fakes with collateral K and volume V between them are granted at most what one stream
    with K and V is granted, unless the ceiling per stream cuts that one. Their expected profit is
    lower than its profit by at least the opening price of every stream after the first.

    Where the ceiling does cut, splitting recovers what it took and T4 still holds: together they get
    at most lam * K. Under a square-root score splitting pays from the first copy."""
    K1, K2, K3, V1, V2, V3, envelope, price = integers("K1 K2 K3 V1 V2 V3 envelope price")
    lam, match, ceiling = integers("lam match ceiling")
    params = Params(payout_per_collateral_bps=lam, match_bps=match, stream_cap_bps=ceiling)
    given = facts(*(x >= 0 for x in (K1, K2, K3, V1, V2, V3)), envelope > 0, price > 0,
                  0 <= lam, 0 <= match, 0 <= ceiling, ceiling <= 10_000)  # fmt: skip

    def grants(streams):
        paid = hosting(streams, params).grants(envelope, price)
        return [paid.get(i, 0) for i in range(len(streams))]

    def both():
        apart, whole = grants([(K1, V1), (K2, V2)]), grants([(K1 + K2, V1 + V2)])
        cut = (K1 + K2) * lam // 10_000, (V1 + V2) * match * FIL // (10_000 * price), envelope * ceiling // 10_000
        return sum(apart), whole[0], cut

    def claims(path):
        apart, whole, (backed, matched, top) = path.value
        uncut = z3.Or(term(backed) <= term(top), term(matched) <= term(top))
        return [
            ("no gain unless the ceiling cuts", z3.Implies(uncut, term(apart) <= term(whole))),
            ("never above lam * K", term(apart) <= term(backed)),
            ("never above the match", term(apart) <= term(matched)),
        ]

    proof.prove_code("two instead of one", both, given, claims)
    any_number_of_copies(proof)
    profit_is_linear(proof)
    square_roots_pay_for_copies(proof)

    def recovers(read):
        n = {name: read(x) for name, x in {"K1": K1, "K2": K2, "V1": V1, "V2": V2}.items()}
        plain = Params(read(lam), read(match), read(ceiling))
        pay = lambda streams: sum(hosting(streams, plain).grants(read(envelope), read(price)).values())  # noqa: E731
        apart = pay([(n["K1"], n["V1"]), (n["K2"], n["V2"])])
        whole = pay([(n["K1"] + n["K2"], n["V1"] + n["V2"])])
        if apart <= whole:
            raise ProofError("the ceiling case does not replay")
        return f"two streams are granted {apart / FIL:,.0f} FIL where one is held at {whole / FIL:,.0f}"

    usual = facts(lam == 1_800, match == 5_000, ceiling == 2_500, envelope == 88_000 * FIL, price == 441_021,
                  K1 == 100_000 * FIL, K2 == K1, V1 == V2, V1 <= 10**12)  # fmt: skip
    proof.refute_code("the ceiling per stream as a defence against copies", both, [*given, *usual],
                      lambda path: [("", term(path.value[0]) <= term(path.value[1]))], recovers)  # fmt: skip


def any_number_of_copies(proof: Proof) -> None:
    """From m streams to m + 1: rounding down twice never gives more than rounding down once."""
    total, one, a, b, d = integers("total one a b d")  # a and b are lam * K or match * V, d the divisor
    given = facts(a >= 0, b >= 0, d > 0, total * d <= a, one * d <= b)
    proof.can_hold(given)
    proof.prove("one more copy", given, (((total + one) * d) <= a + b).term)

    last = integer("last_price")  # the price of the opening before, whatever it was

    def opened():
        registry = hosting([(0, 0)], Params())
        registry._opening = (last, 0)
        registry.open(7, 1, 0, 0)
        return registry.burned

    proof.prove_code("each copy pays to open", opened, facts(last >= 0),
                     lambda path: [("at least 100 FIL", path.error is None and term(path.value) >= 100 * FIL)])  # fmt: skip


def profit_is_linear(proof: Proof) -> None:
    """Two streams expect at most what one expects with the sum of their payouts and collateral, for
    every exposure, and strictly less once the second opening is paid, 100 FIL or more. Any horizon:
    the quarters add up one by one, and the largest of a sum is at most the sum of the largest."""
    s, Q, t, u, b, c, W = reals("s Q t u b c W")
    A1, A2, K1, K2, f1, f2, more, open1, open2 = reals("A1 A2 K1 K2 f1 f2 more open1 open2")
    given = [*chances(s, u, b, Q, t), *facts(b < 1, c >= 0, 0 < W, W <= 1, more >= 0, open1 >= 100, open2 >= 100)]
    proof.can_hold(given)
    wait = W * s * Q
    apart = quarter(W, s, wait, u, b, c, A1, K1, f1) + quarter(W, s, wait, u, b, c, A2, K2, f2)
    whole = quarter(W, s, wait, u, b, c, A1 + A2, K1 + K2, f1 + f2)
    proof.prove("quarters add up", given, z3.BoolVal(same(apart, whole)))
    better = quarter(W, s, wait, u, b, c, A1 + A2 + more, K1 + K2, f1 + f2)
    proof.prove("a larger grant is worth more", given, z3.BoolVal(same(better - whole, more * W * released(s, Q, u))))
    proof.prove("its worth is not negative", given, (more * W * released(s, Q, u) >= 0).term)
    x, y, top_x, top_y = reals("x y top_x top_y")
    proof.prove("tail collateral", facts(x <= top_x, y <= top_y), (x + y <= top_x + top_y).term)
    split, single = reals("split single")
    proof.prove("strictly less", [*given, *facts(split <= single)], (split - open1 - open2 < single - open1).term)


def square_roots_pay_for_copies(proof: Proof) -> None:
    """The same question, put to the score of fees and clients in `rules.py`."""
    x, honest = reals("x honest")
    roots = twin(rules)
    roots.sqrt = square_root
    world = rules.World(budget_fil=88_000, usd_per_fil=Fraction(441, 1000), fee_rate=Fraction(1, 200))

    def payouts(module, volume, pool):
        one = [module.Seen(volume_usd=volume, clients=40), module.Seen(volume_usd=pool, clients=40)]
        two = [module.Seen(volume_usd=volume / 2, clients=40)] * 2 + one[1:]
        return sum(module.composite_score(two, world)[:2]), module.composite_score(one, world)[0]

    given = facts(x > 0, honest > 0)
    ceiling = term(Fraction(35, 100) * 88_000)
    proof.prove_code(
        "a square root rewards every copy",
        lambda: payouts(roots, x, honest),
        given,
        lambda path: [("two beat one", z3.Implies(term(path.value[1]) < ceiling, term(path.value[0]) > term(path.value[1])))],
    )

    def replay(read):
        two, one = payouts(rules, float(read(x)), float(read(honest)))
        if two <= one:
            raise ProofError("the square-root score does not replay")
        return f"two copies take {two:,.0f} FIL where one takes {one:,.0f}"

    proof.refute_code("grants from a square-root score", lambda: payouts(roots, x, honest),
                      [*given, *facts(x == 40_000, honest == 400_000)],
                      lambda path: [("", term(path.value[0]) <= term(path.value[1]))], replay)  # fmt: skip


def square_root(value) -> Num:
    if not isinstance(value, Num):
        value = Num(term(Fraction(value)))
    return Run.current().define(
        "root",
        z3.RealSort(),
        (value.term,),
        lambda r: [r >= 0, r * r == (z3.ToReal(value.term) if z3.is_int(value.term) else value.term)],
    )


# ---- T7 --------------------------------------------------------------------------------------


@theorem(7, "Honest support at launch terms, running and including exit", "theory.honest_cost")
def honest_yield(proof: Proof) -> None:
    """Per FIL of support, while it runs, an honest stream keeps 1 - c * (1 / lam + (1 - u) * D).
    With exposure of 15% or more, capital at up to 10% a year, a delay of up to two quarters, 20% or
    more paid at once and a bounty of 20% or less, that is at least 82% under lam, and at least 78%
    under the dormant-safe rule. It rises with exposure and falls with the cost of capital.

    That is the rate while it runs. The collateral stays locked for two more quarters after the last
    payout. With 20% paid at once, as at launch, a stream supported for one year keeps at least 75%
    over its whole life under lam and 69% under the dormant-safe rule, and for two years 78% and 73%."""
    s, u, b, c = reals("s u b c")
    h = 1 - s
    usual = facts(0 < s, s <= Fraction(17, 20), Fraction(1, 5) <= u, u <= 1, 0 <= b, b <= Fraction(1, 5), 0 <= c, c <= MARGIN)

    def kept(delay, dormant_safe=False, module=theory):
        if not dormant_safe:
            return 1 - module.honest_cost(h, c, delay, u, b)
        return 1 - c / module.payout_per_collateral_dormant_safe(h, b) - (1 - u) * delay * c

    for delay in (0, 1, 2):
        proof.prove_code(f"lam, delay {delay}", lambda: kept(delay), usual,
                         lambda path: [("82%", term(path.value) >= term(Fraction(82, 100)))])  # fmt: skip
        proof.prove_code(f"lam_0, delay {delay}", lambda: kept(delay, True), usual,
                         lambda path: [("78%", term(path.value) >= term(Fraction(78, 100)))])  # fmt: skip

    def over_a_life(quarters, dormant_safe):
        """Never exposed, so `fake_profit` at h = 0 is the support less the rent on the collateral."""
        lam = theory.payout_per_collateral_dormant_safe(h, b) if dormant_safe else theory.payout_per_collateral(h, 2, u, b)
        net = theory.fake_profit([1] * quarters, [1 / lam] * quarters, 0, 2, u, b, [0] * quarters, c)
        return net / quarters - (1 - u) * 2 * c

    for quarters, dormant_safe, least in ((4, False, 75), (4, True, 69), (8, False, 78), (8, True, 73)):
        proof.prove_code(
            f"{quarters} quarters of support under {'lam_0' if dormant_safe else 'lam'}",
            lambda: over_a_life(quarters, dormant_safe),
            [*usual, *facts(u == Fraction(1, 5))],
            lambda path: [(f"{least}%", term(path.value) >= term(Fraction(least, 100)))],
        )

    # The formula, for every delay: with Q = s ** D and D itself free.
    Q, D, s2, Q2, c2 = reals("Q D s2 Q2 c2")
    wide = [*chances(s, u, b), *facts(b < 1, 0 < Q, Q <= 1, D >= 0, 0 <= c, c <= c2, 0 < s2, s2 <= s, 0 < Q2, Q2 <= Q)]
    proof.can_hold(wide)
    proof.prove("never below the dormant-safe bound", wide, (released(s, Q, u) <= s).term)
    proof.prove("less collateral at higher exposure", wide,
                (released(s2, Q2, u) * (1 - s) <= released(s, Q, u) * (1 - s2)).term)  # fmt: skip
    rent = real("rent")
    proof.prove("dearer capital, less support", [*wide, *facts(rent >= 0)],
                (c * (rent + (1 - u) * D) <= c2 * (rent + (1 - u) * D)).term)  # fmt: skip
    # The registry rounds lam down to 1,800 basis points. The bound survives it.
    whole = Fraction(Params().payout_per_collateral_bps, 10_000)
    proof.prove("lam as the registry stores it", usual,
                term(1 - c / whole - (1 - u) * 2 * c) >= term(Fraction(82, 100)))  # fmt: skip

    def replay(claimed):
        def check(read):
            got = 1 - theory.honest_cost(1 - Fraction(read(s)), Fraction(read(c)), 2, Fraction(read(u)), Fraction(read(b)))
            if got >= claimed:
                raise ProofError("the yield does not replay")
            return f"{float(got):.1%} at {float(1 - read(s)):.0%} exposure and {float(4 * read(c)):.0%} a year"

        return check

    corner = facts(u == Fraction(1, 5), b == Fraction(1, 5))
    for name, claimed, where in (
        ("82% promised at 10% exposure", Fraction(82, 100), facts(s == Fraction(9, 10), c == MARGIN)),
        ("82% promised at 14% a year", Fraction(82, 100), facts(s == Fraction(17, 20), c == Fraction(7, 200))),
        ("83% promised at 15% exposure", Fraction(83, 100), facts(s == Fraction(17, 20), c == MARGIN)),
    ):
        proof.refute_code(name, lambda: kept(2), [*corner, *where],
                          lambda path: [("", term(path.value) >= term(claimed))], replay(claimed))  # fmt: skip


# ---- T8 --------------------------------------------------------------------------------------

DEFAULT = Fraction(3, 20), 2, Fraction(1, 5), Fraction(1, 5)
QUOTED = {  # capital per quarter, fee lost per FIL of payout: the three cases of SPEC section 5
    "10% a year, fees lost": (Fraction(1, 40), Fraction(1, 100), Fraction(12, 100), Fraction(13, 100)),
    "5.5% a year, fees recovered": (Fraction(11, 800), Fraction(0), Fraction(13, 100), Fraction(14, 100)),
    "free capital, fees recovered": (Fraction(0), Fraction(0), Fraction(15, 100), Fraction(15, 100)),
}


def edge(h, lam, c, f, delay=2, u=Fraction(1, 5), b=Fraction(1, 5)):
    """What a fake that posts the minimum expects per FIL of payout in one quarter, given that it got there."""
    return theory.release_value(h, delay, u) - f - (c + (1 - b) * h) / lam


@theorem(8, "The exposure at which fakes enter, exactly", "theory.release_value, theory.payout_per_collateral")
def entry_threshold(proof: Proof) -> None:
    """Fix lam. A fake with capital cost c, losing f in fees per FIL of payout, has a profitable
    strategy if and only if release(h) - f - (c + (1 - b) * h) / lam > 0. That edge falls strictly
    with h, so there is one threshold: fakes enter below it and never at or above it. It solves
    c = lam * (release(h) - f) - (1 - b) * h, falls as c or f rises, and is the exposure the rule was
    set for when both are zero. Without escrow it is h = (lam * (1 - f) - c) / (lam + 1 - b)."""
    s, s2, Q, Q2, u, b, c, f, lam = reals("s s2 Q Q2 u b c f lam")
    A, K, W, X, r = reals("A K W X r")
    base = [*chances(s, u, b), *facts(b < 1, c >= 0, f >= 0, lam > 0, 0 < Q, Q <= 1)]
    proof.can_hold(base)
    h = 1 - s
    risk = c + (1 - b) * h
    margin = released(s, Q, u) - f

    # Above the threshold every quarter of every strategy loses, so every strategy does (T4's induction).
    proof.prove("no edge, no profit", [*base, *facts(A >= 0, lam * K >= A, 0 < r, lam * (r - f) <= risk)],
                term(A * r - A * f) <= term(risk * K))  # fmt: skip
    # Below it, h times the worth of N payouts of 1 is (1 - X) * gap - X * tail, with X = s ** N: T4 reads
    # this off the code. The gap is the edge, the tail what the last collateral still costs.
    gap, tail = reals("gap tail")
    proof.prove("an edge wins in the end", facts(gap > 0, tail >= 0, 0 < X, X < 1, X * (gap + tail) < gap),
                ((1 - X) * gap - X * tail > 0).term)  # fmt: skip
    N = real("N")  # s ** N gets as small as needed: s ** N <= 1 / (1 + N * h), by induction on N
    proof.prove("survival fades", [*base, *facts(N >= 0, 0 < X, X * (1 + N * h) <= 1)],
                (X * s * (1 + (N + 1) * h) <= 1).term)  # fmt: skip
    # One threshold.
    lower = [*base, *facts(0 < s2, s2 < s, 0 < Q2, Q2 <= Q)]
    proof.prove("release falls strictly", lower, (released(s2, Q2, u) < released(s, Q, u)).term)
    proof.prove("risk rises", lower, ((1 - b) * (1 - s2) > (1 - b) * (1 - s)).term)
    # Its closed form, and how it moves.
    proof.prove("closed form", [*base, term(lam * margin) == term(risk)], term(c) == term(lam * margin - (1 - b) * h))
    c2, f2 = reals("c2 f2")
    proof.prove("dearer capital or lost fees push it down",
                [*lower, *facts(c2 >= c, f2 >= f, lam * (released(s2, Q2, u) - f2) == c2 + (1 - b) * (1 - s2))],
                (lam * (released(s, Q, u) - f) > c + (1 - b) * (1 - s)).term)  # fmt: skip
    proof.prove("without escrow", [*base, *facts(u == 1), term(lam * margin) == term(risk)],
                term(h * (lam + 1 - b)) == term(lam * (1 - f) - c))  # fmt: skip
    for delay in range(7):
        proof.prove_code(
            f"no slack without costs, delay {delay}",
            lambda: theory.payout_per_collateral(h, delay, u, b) * theory.release_value(h, delay, u),
            base,
            lambda path: [("edge = 0 at the assumed exposure", term(path.value) == term((1 - b) * h))],
        )

    # The three cases quoted in SPEC section 5, each threshold pinned within 1e-8.
    rule = theory.payout_per_collateral(*DEFAULT)
    exposure = real("exposure")
    for name, (capital, fee, above, at_most) in QUOTED.items():
        low, high = located(rule, capital, fee)
        if not above <= low <= high <= at_most:
            raise ProofError(f"T8: the threshold for '{name}' is not where the spec says")
        inside = facts(0 < exposure, exposure < 1)
        there = edge(exposure, rule, capital, fee)
        proof.prove(f"{name}: fakes enter below", [*inside, *facts(exposure < low)], (there > 0).term)
        proof.prove(f"{name}: none at or above", [*inside, *facts(exposure >= high)], (there <= 0).term)
        proof.notes.append((name, f"{float(high):.4%}"))

    def replay(read):
        true = Fraction(read(exposure))
        fake = lambda n: theory.fake_profit([1] * n, [1 / rule] * n, true, *DEFAULT[1:], [Fraction(1, 100)] * n, MARGIN)  # noqa: E731
        long = next((n for n in range(1, 200) if fake(n) > 0), None)
        if long is None:
            raise ProofError("the threshold does not replay")
        return f"at {float(true):.1%} exposure a fake is in profit after {long} quarters"

    proof.refute("threshold one point too low", facts(Fraction(115, 1000) <= exposure, exposure <= Fraction(12, 100)),
                 (edge(exposure, rule, MARGIN, Fraction(1, 100)) <= 0).term, replay)  # fmt: skip


def located(lam, c, f) -> tuple[Fraction, Fraction]:
    """Where the edge changes sign, by halving. The solver then checks both ends, so nothing rests on this."""
    if edge(DEFAULT[0], lam, c, f) == 0:
        return DEFAULT[0], DEFAULT[0]
    low, high = Fraction(1, 100), Fraction(99, 100)
    while high - low > Fraction(1, 10**8):
        middle = Fraction(round((low + high) / 2 * 10**9), 10**9)
        low, high = (middle, high) if edge(middle, lam, c, f) > 0 else (low, middle)
    return low, high
