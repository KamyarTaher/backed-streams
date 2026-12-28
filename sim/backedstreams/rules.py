"""Weight rules compared on equal terms: same budget, same honest streams, same attacker.

Each rule turns what the chain shows about the streams into payouts in FIL for one quarter.
Every rule is a plain function so the attack search can treat them all the same way.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import sqrt
from typing import Callable

from .theory import payout_per_collateral


@dataclass(frozen=True)
class Seen:
    """One stream as the chain shows it. Nothing here says whether it is honest."""

    volume_usd: float = 0.0
    clients: int = 1
    returning: float = 0.0  # share of clients that came back
    locked_fil: float = 0.0  # stake or lock behind it, returned at the end
    collateral_fil: float = 0.0  # at risk


@dataclass(frozen=True)
class World:
    budget_fil: float
    usd_per_fil: float
    fee_rate: float = 0.005
    detection: float = 0.15  # chance per quarter that a fake is exposed
    capital_rate: float = 0.025  # per quarter
    recovery_fil: float | None = None  # what it costs a self-dealer to get its fee back, if it can

    def fees_fil(self, stream: Seen) -> float:
        """Face value of the network fee, which is what an indexer sees."""
        return stream.volume_usd * self.fee_rate / self.usd_per_fil

    def lost_fees_fil(self, stream: Seen) -> float:
        """What a self-dealer really loses: the whole fee, or the cost of recovering it if lower."""
        face = self.fees_fil(stream)
        return face if self.recovery_fil is None else min(face, self.recovery_fil)


Payouts = list[float]


def _capped_shares(scores: list[float], budget: float, cap: float) -> Payouts:
    """Split in proportion to score. No stream gets more than cap * budget; the rest burns."""
    total = sum(scores)
    if total <= 0:
        return [0.0] * len(scores)
    return [min(cap, score / total) * budget for score in scores]


def volume_share(streams: list[Seen], world: World) -> Payouts:
    """Share of settled volume, as SplitRule does inside the service stream."""
    return _capped_shares([s.volume_usd for s in streams], world.budget_fil, 1.0)


def lock_share(streams: list[Seen], world: World) -> Payouts:
    """Share of FIL locked behind each stream: gauge votes, or staking flow once it settles."""
    return _capped_shares([s.locked_fil for s in streams], world.budget_fil, 1.0)


def maturing_flow(streams: list[Seen], world: World) -> Payouts:
    """Bittensor's credited flow (runtime 509/600): inflow counts only as it matures.

    A lock kept for good earns credit A * d * (1 - m) with 60-day decay and 30-day maturity, the
    same factor for everyone, so in a steady state it ranks streams exactly like lock_share.
    """
    return lock_share(streams, world)


def fee_capped(streams: list[Seen], world: World, k: float = 0.85) -> Payouts:
    """Never pay back more than k times the fees a stream burned."""
    wanted = [k * world.fees_fil(s) for s in streams]
    total = sum(wanted)
    scale = min(1.0, world.budget_fil / total) if total else 0.0
    return [w * scale for w in wanted]


def composite_score(streams: list[Seen], world: World, cap: float = 0.35) -> Payouts:
    """sqrt(fees) * sqrt(min(clients, 40)) * (1 + share of returning clients), over a fixed pool."""
    scores = [sqrt(world.fees_fil(s)) * sqrt(min(s.clients, 40)) * (1 + s.returning) for s in streams]
    return _capped_shares(scores, world.budget_fil, cap)


@dataclass(frozen=True)
class Backed:
    """This design: matched volume, limited by what is at risk behind the stream."""

    assumed_detection: float = 0.15
    match: float = 0.5
    cap: float = 0.25
    delay: int = 2
    upfront: float = 0.2
    bounty: float = 0.2

    @property
    def lam(self) -> float:
        return payout_per_collateral(self.assumed_detection, self.delay, self.upfront, self.bounty)

    def wanted(self, stream: Seen, world: World) -> float:
        """What the stream would get with all the collateral it needs."""
        return min(self.match * stream.volume_usd / world.usd_per_fil, self.cap * world.budget_fil)

    def collateral_for(self, payout: float) -> float:
        return payout / self.lam if self.lam else 0.0

    def __call__(self, streams: list[Seen], world: World) -> Payouts:
        grants = []
        for s in streams:
            grants.append(min(self.wanted(s, world), self.lam * s.collateral_fil))
        total = sum(grants)
        scale = min(1.0, world.budget_fil / total) if total else 0.0
        return [g * scale for g in grants]


@dataclass(frozen=True)
class Rule:
    name: str
    pay: Callable[[list[Seen], World], Payouts]
    bond_fil: float  # lost when a fake is exposed
    opening_fil: float  # burned to open
    uses_volume: bool
    uses_lock: bool


def catalogue(design: Backed) -> list[Rule]:
    """The rules under test. Bonds and opening burns are the ones their authors propose."""
    return [
        Rule("Share of volume", volume_share, 0.0, 0.0, True, False),
        Rule("Share of locked FIL", lock_share, 0.0, 500.0, False, True),
        Rule("Fees x clients score", composite_score, 1_000.0, 500.0, True, False),
        Rule("Capped at fees burned", fee_capped, 1_000.0, 500.0, True, False),
        Rule("Backed streams", design, 0.0, 100.0, True, False),
    ]


def with_backing(streams: list[Seen], design: Backed, world: World) -> list[Seen]:
    """Honest streams post exactly the collateral their matched payout needs."""
    return [replace(s, collateral_fil=design.collateral_for(design.wanted(s, world))) for s in streams]
