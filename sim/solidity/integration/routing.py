"""Independent exact-arithmetic expectations for the four-vault Foundry replay.

Read only A's volumes from activity.py. No Solidity output, registry model,
or generated grants enter the calculation. B, C and D are synthetic.
"""

import json
import sys
from fractions import Fraction
from math import floor

UNIT = 10**18
POOL = 80_000 * UNIT
REWARD = 19_515_814_948_573_122_590
PRICE = 441_021


def grant(volume: int) -> int:
    match = Fraction(volume, 2 * PRICE)
    backing = Fraction(18, 100) * 60_000
    return floor(min(match, backing, 20_000) * UNIT)


def segment(
    whole: list[int],
    slots: tuple[int, int],
    hosted: set[int],
    blocks: int,
    service: int = 45,
) -> dict:
    """One unchanged host map. Slots hold A's and B's four-quarter minima."""
    budget = UNIT - sum(slots)
    shares = [
        floor(Fraction(x, budget) * UNIT) if i in hosted else 0
        for i, x in enumerate(whole)
    ]
    # Consensus has reached its 50% floor. Service rises from 40% to 45%
    # at the Q9 hold boundary. Round each slice of half the residual separately.
    open_fraction = Fraction(50 - service, 200)
    weights = [floor(x * open_fraction) for x in (budget, *slots)]
    gross = [floor(Fraction(w, UNIT) * REWARD) for w in weights]
    # f02 strips f099 on admission, floors per block, then splits cumulative
    # accrual over the stored (non-burn) rows when the map changes.
    net = floor(Fraction(sum(shares), UNIT) * gross[0])
    accrued = blocks * net
    claims = [floor(Fraction(s, sum(shares)) * accrued) for s in shares]
    burn = REWARD - REWARD // 2 - REWARD * service // 100 - net - sum(gross[1:])
    return {
        "burn": burn,
        "dedicated": [blocks * x for x in gross[1:]],
        "dust": accrued - sum(claims),
        "hostClaims": claims,
        "shares": shares,
        "weights": weights,
    }


def fixture(amounts: list[int]) -> dict:
    assert len(amounts) == 4
    reports = []
    for q, amount in enumerate(amounts, 6):
        volumes = [amount, 7_239_911_133, 4_859_202_453, 1_373_125_017 if q == 9 else 0]
        grants = list(map(grant, volumes))
        assert sum(grants) < POOL  # No oversubscription in this example.
        shares = [floor(Fraction(g, POOL) * UNIT) for g in grants]
        reports.append({"volumes": volumes, "grants": grants, "shares": shares})

    before_join = segment(reports[2]["shares"], (0, 0), {0, 1, 2}, 1, service=40)
    assert all(before_join["hostClaims"][:3]) and before_join["hostClaims"][3] == 0
    whole = reports[-1]["shares"]
    a, b, c, d = map(min, zip(*(r["shares"] for r in reports)))
    assert whole[0] > a > b >= UNIT // 10 > max(c, d)
    # One block immediately before and one at each of the four changes.
    # Exiting vaults stay out of the host even after their slot is released.
    stages = [
        segment(whole, (0, 0), {0, 1, 2, 3}, 1),
        segment(whole, (a, 0), {1, 2, 3}, 2),
        segment(whole, (a, b), {2, 3}, 2),
        segment(whole, (0, b), {2, 3}, 2),
        segment(whole, (0, 0), {2, 3}, 1),
    ]
    assert all(s["dust"] > 0 for s in stages)
    assert stages[1]["shares"][1] * (UNIT - a) < whole[1] * UNIT
    assert stages[2]["shares"][2] != stages[3]["shares"][2] != whole[2]
    # Skipping the intermediate whole-pool floor would add one unit to B.
    raw_b = reports[-1]["grants"][1]
    assert (
        floor(Fraction(raw_b * UNIT**2, POOL * (UNIT - a)))
        == stages[1]["shares"][1] + 1
    )
    return {"beforeJoin": before_join, "reports": reports, "stages": stages}


if __name__ == "__main__":
    print(json.dumps(fixture(json.load(sys.stdin)["volumes"])))
