"""The attacker's best answer to each rule, found by search.

The attacker is the operator, the only client and the only backer of its own streams. It picks how
many streams to open, how much volume to push through each, how much FIL to lock or put at risk,
and for how many quarters to run. Volume costs the network fee, or less if part of it can be
recovered. FIL costs its yield elsewhere.
Every quarter each stream is exposed with the probability in `world.detection`.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .rules import Backed, Rule, Seen, World
from .theory import fake_profit

VOLUMES = np.concatenate([[0.0], np.logspace(2, 7, 41)])  # dollars per quarter, up to 10 million
LOCKS = np.concatenate([[0.0], np.logspace(2, 7, 41)])  # FIL, up to 10 million
STREAMS = (1, 2, 3, 4)
RUNS = (1, 2, 4, 8, 16, 40)


@dataclass(frozen=True)
class Attack:
    profit: float  # expected, over the whole life of the attack, in FIL
    streams: int = 0
    volume_usd: float = 0.0
    fil_used: float = 0.0
    quarters: int = 0
    taken_per_quarter: float = 0.0  # while it runs
    honest_per_quarter: float = 0.0  # what is left for the others while it runs

    @property
    def enters(self) -> bool:
        return self.profit > 1.0


def best_attack(rule: Rule, honest: list[Seen], world: World, capital: float = 10e6) -> Attack:
    design = rule.pay if isinstance(rule.pay, Backed) else None
    best = Attack(0.0, honest_per_quarter=sum(rule.pay(honest, world)))
    volumes = VOLUMES if rule.uses_volume else [0.0]
    for n in STREAMS:
        for volume in volumes:
            fees = world.lost_fees_fil(Seen(volume))
            for amount in LOCKS if rule.uses_lock or design else [0.0]:
                if amount * n > capital:
                    continue
                fake = Seen(
                    volume_usd=volume,
                    clients=40,
                    returning=1.0,
                    locked_fil=0.0 if design else amount,
                    collateral_fil=amount if design else 0.0,
                )
                paid = rule.pay(honest + [fake] * n, world)
                take = paid[-1]
                if take <= 0:
                    continue
                for quarters in RUNS:
                    profit = n * fake_profit(
                        [take] * quarters,
                        [amount if design else rule.bond_fil] * quarters,
                        world.detection,
                        delay=design.delay if design else 0,
                        upfront=design.upfront if design else 1.0,
                        bounty=design.bounty if design else 0.0,
                        fees=fees + (0.0 if design else world.capital_rate * amount),
                        capital_rate=world.capital_rate,
                    )
                    profit -= n * rule.opening_fil
                    if profit > best.profit:
                        best = Attack(
                            profit, n, volume, amount, quarters, n * take, sum(paid[: len(honest)])
                        )
    return best
