"""The collateral rule, in closed form.

Setting. A fake stream is run by the same person who pays it. In every quarter it is exposed
with probability h, whether or not it is still being paid. A payout of size A granted in quarter
j is released in two parts if the stream has not been exposed by then:

    u * A          at the end of quarter j
    (1 - u) * A    at the end of quarter j + D

When a stream is exposed, everything not yet released burns and the collateral K is taken. A
share b of K goes to whoever proved it. The operator can be that person, so only (1 - b) * K is
a real loss to them.

Claim. If at every moment K >= A / lam with

    lam(h) = (1 - b) * h / ((1 - u) * (1 - h)**(D + 1) + u * (1 - h))

then no sequence of payouts, however it varies over time and whenever it stops, has a positive
expected profit. Fees and the cost of capital come on top and only make it worse.

Proof. Write s = 1 - h. The payout of quarter j is worth A_j * ((1-u) * s**(j+D) + u * s**j) in
expectation. The collateral standing in quarter j is lost in that quarter with probability
h * s**(j-1), which costs at least (1-b) * h * s**(j-1) * A_j / lam. Put lam in and this is
A_j * s**(j-1) * ((1-u) * s**(D+1) + u*s), the same number. Every quarter nets to zero at best,
so every sum of quarters does. A strategy can only react to not having been exposed, so it is a
sequence, and the bound covers all of them. If K is any smaller, running forever is profitable.
"""

from __future__ import annotations

from math import comb


def release_value(h: float, delay: int, upfront: float) -> float:
    """Expected share of one quarter's payout that gets out, seen from the start of the quarter."""
    s = 1 - h
    return (1 - upfront) * s ** (delay + 1) + upfront * s


def payout_per_collateral(h: float, delay: int = 2, upfront: float = 0.2, bounty: float = 0.2) -> float:
    """lam(h): the largest quarterly payout one FIL of collateral can stand behind."""
    if h <= 0:
        return 0.0
    if h >= 1:
        return float("inf")
    return (1 - bounty) * h / release_value(h, delay, upfront)


def payout_per_collateral_dormant_safe(h: float, bounty: float = 0.2) -> float:
    """Worst-case bound if post-exit scrutiny drops to zero (h_dormant = 0, hit-and-run fake)."""
    return payout_per_collateral(h, delay=0, upfront=1.0, bounty=bounty)


def fake_profit(
    payouts,
    collateral,
    h: float,
    delay: int = 2,
    upfront: float = 0.2,
    bounty: float = 0.2,
    fees=0.0,
    capital_rate: float = 0.0,
    dormant_h: float | None = None,
) -> float:
    """Expected profit of a fake stream that takes `payouts` one quarter after the other and stops.

    `collateral` is the amount standing in each quarter. After the last payout it stays locked for
    `delay` more quarters, exposed at `dormant_h` (defaulting to `h`), until the last escrow is out.
    """
    payouts, collateral = list(payouts), list(collateral)
    fee_list = [fees] * len(payouts) if isinstance(fees, (int, float)) else list(fees)
    s = 1 - h
    h_tail = h if dormant_h is None else dormant_h
    s_tail = 1 - h_tail
    active = len(payouts)

    def surv(q: int) -> float:
        return s**q if q <= active else (s**active) * (s_tail ** (q - active))

    total = 0.0
    tail = max(collateral[-delay - 1 :]) if collateral else 0.0
    standing = collateral + [tail] * delay
    for j, amount in enumerate(payouts, start=1):
        total += amount * ((1 - upfront) * surv(j + delay) + upfront * surv(j))
        total -= fee_list[j - 1] * surv(j - 1)
    for j, locked in enumerate(standing, start=1):
        h_j = h if j <= active else h_tail
        total -= surv(j - 1) * (h_j * (1 - bounty) + capital_rate) * locked
    return total


def honest_cost(h: float, capital_rate: float, delay: int = 2, upfront: float = 0.2, bounty: float = 0.2) -> float:
    """What an honest stream pays per FIL of payout: rent on the collateral plus the wait."""
    lam = payout_per_collateral(h, delay, upfront, bounty)
    if lam == 0:
        return float("inf")
    return capital_rate / lam + (1 - upfront) * delay * capital_rate


def split_gain(score, amount: float, parts: int) -> float:
    """Total score after splitting one stream into `parts`, over the score of the whole."""
    return parts * score(amount / parts) / score(amount)


def exposure_range(exposed: int, fakes: int, confidence: float = 0.95) -> tuple[float, float]:
    """Exact (Clopper-Pearson) interval for the chance of exposure after a blind test.

    The collateral is set on the lower end, so an unlucky test makes the rule stricter, not looser.
    """
    tail = (1 - confidence) / 2

    def at_most(k: int, p: float) -> float:
        return sum(comb(fakes, i) * p**i * (1 - p) ** (fakes - i) for i in range(k + 1))

    def solve(target, rising: bool) -> float:
        low, high = 0.0, 1.0
        for _ in range(60):
            middle = (low + high) / 2
            if (target(middle) > tail) == rising:
                high = middle
            else:
                low = middle
        return (low + high) / 2

    lower = 0.0 if exposed == 0 else solve(lambda p: 1 - at_most(exposed - 1, p), True)
    upper = 1.0 if exposed == fakes else solve(lambda p: at_most(exposed, p), False)
    return lower, upper
