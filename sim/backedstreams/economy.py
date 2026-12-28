"""Three years of streams opening, growing, failing and cheating, under each rule.

The gate path, the honest streams and the moments of exposure are drawn once per run and reused
for every rule, so the rules face the same luck. The budget of each quarter comes from the exact
f02 ledger. Fakes are not random: whenever one could enter, it works out its best size against
the streams already there and enters only if it expects a profit.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from functools import cache, lru_cache
from itertools import pairwise

import numpy as np

from .f02 import DENOM, WeightRecord, _area
from .payments import MICRO
from .registry import DEFAULT_PARAMS, FIL, Params, Registry
from .rules import Backed, Rule, Seen, World, catalogue
from .schedule import (
    EPOCHS_PER_QUARTER,
    GATE_STEPS,
    HOLD,
    PCT,
    SERVICE,
    epoch_utc,
    gate_open,
    measured_quarter_start,
    solstice_ledger,
    sra_quarter_start,
)
from .swa import OPEN, SWA
from .theory import payout_per_collateral, release_value

LAUNCH = 5  # the open stream is registered right after the check of this quarter
QUARTERS = 12
MISSES = {"all_pass": (), "q6_miss": (6,), "q4_miss": (4,), "slow_adoption_2_misses": (4, 6)}
RHO_BPS = 5_000
POOL_CAP = 5 * PCT
PRICE_MICRO = (441_021, 220_510, 88_204)
APRS = (0.055, 0.10, 0.20)
OPERATOR_POOL_FIL = 88_039
OPERATOR_PRINCIPAL_FIL = 60_000
OPERATOR_VOLUME_USD = 8_000
SEED = 5
GRID = np.logspace(2, 7, 201)


@dataclass(frozen=True)
class Assumptions:
    """Not measured. Each one is a knob, and the first milestone replaces what it can with data."""

    gate_pass: float = 0.6
    honest_at_start: int = 3
    honest_arrivals: float = 0.75  # per quarter
    first_volume_median: float = 8_000.0  # dollars per quarter
    first_volume_sigma: float = 1.0
    growth_mean: float = 0.12  # log growth per quarter
    growth_sigma: float = 0.30
    failure: float = 0.08  # chance per quarter that an honest service shuts down
    backing_median: float = 60_000.0  # FIL an honest stream can raise
    backing_sigma: float = 0.7
    honest_lock: float = 100_000.0  # FIL locked behind an honest stream where a rule uses locks
    fake_chances: float = 0.75  # per quarter, moments at which a fake could enter


DEFAULT_ASSUMPTIONS = Assumptions()
DEFAULT_DESIGN = Backed()


def first_eligible(launch: int) -> int:
    """Capacity upper bound. Registration one epoch after the check, then the f02 hold."""
    return gate_open(launch) + 1 + HOLD


def _periods(passes: tuple[bool, ...], launch: int, rho_bps: int, cap: int, promote_after: int | None = None):
    """Contiguous full quarters. A passed step lands one epoch before each period ends.

    The base path measures available capacity. A separate replay can split off a 10% record
    after the specified number of complete periods and the mandatory registration hold.
    """
    swa = SWA(solstice_ledger(), rho_bps=rho_bps, cap=cap)
    for q in range(2, launch + 1):
        swa.quarterly_gate_check(passes[q - 2], gate_open(q))
    swa.register_open(gate_open(launch) + 1)
    sid = 0
    for index in range(QUARTERS):
        q = launch + 1 + index
        start = first_eligible(launch) + index * EPOCHS_PER_QUARTER
        switch = gate_open(q) + HOLD
        swa.ledger.apply_due(start)
        if index == promote_after:
            sid = swa.promote(DENOM // 10, 501, start)
            start += HOLD
            swa.ledger.apply_due(start)
        if swa.steps < GATE_STEPS:
            swa.quarterly_gate_check(passes[q - 2], gate_open(q))
        before = swa.ledger.streams[OPEN].weight
        own = swa.ledger.streams[sid].weight if sid else None
        swa.ledger.apply_due(switch)
        after = swa.ledger.streams[OPEN].weight
        next_own = swa.ledger.streams[sid].weight if sid else None
        yield start, switch, before, after, own, next_own


@cache
def envelope_path(
    passes: tuple[bool, ...], reward: float, rho_bps: int = RHO_BPS, cap: int = POOL_CAP, launch: int = LAUNCH
) -> tuple[float, ...]:
    """Continuous capacity path in FIL for the floating-point market simulation."""
    return tuple(
        reward * (_area(before, start, switch) + after.at(switch)) / DENOM
        for start, switch, before, after, _, _ in _periods(passes, launch, rho_bps, cap)
    )


def _floor_sum(n: int, m: int, a: int, b: int) -> int:
    """Sum floor((a*i+b)/m) for 0 <= i < n via Euclidean reduction."""
    result = 0
    while True:
        whole, a = divmod(a, m)
        result += whole * n * (n - 1) // 2
        whole, b = divmod(b, m)
        result += whole * n
        if a * n + b < m:
            return result
        n, b = divmod(a * n + b, m)
        m, a = a, m


@lru_cache(maxsize=4096)
def capacity_atto(record: WeightRecord, start: int, end: int, reward: int) -> int:
    """Sum every epoch's floored attoFIL award over [start, end), including cap crossings."""
    if end <= start:
        return 0
    cuts = sorted({start, end} | {e for e in record.breakpoints(start) if start < e < end})
    total = 0
    for left, right in pairwise(cuts):
        base = record.at(left)
        slope = record.at(left + 1) - base if right - left > 1 else 0
        total += _floor_sum(right - left, DENOM, reward * slope, reward * base)
    return total


def _fil(atto: int) -> str:
    return f"{atto // FIL}.{atto % FIL:018d}"


def _amounts(passes: tuple[bool, ...], launch: int, reward: int, promote_after: int | None = None):
    """Account for hosting and promoted streams independently, including per-stream rounding."""
    hosted, promoted = [], []
    for start, switch, before, after, own, next_own in _periods(passes, launch, RHO_BPS, POOL_CAP, promote_after):
        hosted.append(capacity_atto(before, start, switch, reward) + reward * after.at(switch) // DENOM)
        if own is not None:
            promoted.append(capacity_atto(own, start, switch, reward) + reward * next_own.at(switch) // DENOM)
    return hosted, promoted


def funded_lifetime(reward_atto: int) -> list[dict]:
    """Maximum whole-pool capacity and a separate 10% promoted slot, in exact FIL."""
    rows = []
    for launch in range(2, 7):
        start = first_eligible(launch)
        for scenario, misses in MISSES.items():
            passes = tuple(q not in misses for q in range(2, launch + QUARTERS + 1))

            periods, _ = _amounts(passes, launch, reward_atto)
            row = {
                "launch_check": launch,
                "scenario": scenario,
                "measured_start_epoch": measured_quarter_start(launch),
                "reporting_start_epoch": sra_quarter_start(launch),
                "check_epoch": gate_open(launch),
                "launch_gate_passed": launch not in misses,
                "step_hold_end_epoch": gate_open(launch) + HOLD if launch not in misses else "",
                "register_epoch": gate_open(launch) + 1,
                "first_eligible_epoch": start,
                "first_eligible_utc": epoch_utc(start),
                "funded_periods": sum(v > 0 for v in periods),
                "total_capacity_fil": _fil(sum(periods)),
            }
            for k in (4, 2):
                qualified = start + k * EPOCHS_PER_QUARTER
                can_qualify = all(periods[:k])
                effective = qualified + HOLD
                remaining = periods[k:]
                host, promoted = _amounts(passes, launch, reward_atto, k)
                dedicated = sum(promoted)
                hosted = sum(host[k:])
                row.update(
                    {
                        f"qualified_epoch_{k}q": qualified if can_qualify else "",
                        f"qualified_utc_{k}q": epoch_utc(qualified) if can_qualify else "",
                        f"periods_after_{k}q": sum(v > 0 for v in remaining),
                        f"capacity_after_{k}q_fil": _fil(sum(remaining)),
                        f"positive_promoted_periods_{k}q": sum(value > 0 for value in promoted),
                        f"first_promoted_epoch_{k}q": effective if dedicated else "",
                        f"first_promoted_utc_{k}q": epoch_utc(effective) if dedicated else "",
                        f"pool_after_promotion_{k}q_fil": _fil(hosted + dedicated),
                        f"remaining_host_{k}q_fil": _fil(hosted),
                        f"promoted_10pct_{k}q_fil": _fil(dedicated),
                    }
                )
            row.update({f"period_{i}_fil": _fil(value) for i, value in enumerate(periods, 1)})
            rows.append(row)
    return rows


def operator_economics(q1: dict, headline_usd: float, params: Params = DEFAULT_PARAMS) -> list[dict]:
    """One grant at the registry rate, repricing vs realization, and the observed denominator."""
    k = 10_000 / params.payout_per_collateral_bps
    upfront = params.upfront_bps / 10_000
    tail = 1 + params.delay_quarters
    first = first_eligible(LAUNCH)
    rows = []
    for apr in APRS:
        r = apr / 4
        receipts = upfront / (1 + r) + (1 - upfront) / (1 + r) ** tail
        rows.append(
            {
                "case": "one_grant",
                "apr": apr,
                "quarter_rate": r,
                "grant_fil": 1,
                "principal_fil": k,
                "deposit_epoch": first,
                "upfront_epoch": first + EPOCHS_PER_QUARTER,
                "escrow_release_epoch": first + tail * EPOCHS_PER_QUARTER,
                "principal_refund_epoch": first + tail * EPOCHS_PER_QUARTER,
                "delayed_refund_epoch": first + (tail + 1) * EPOCHS_PER_QUARTER,
                "steady_support_fil": 1 - r * (k + (1 - upfront) * params.delay_quarters),
                "npv_fil": receipts + k / (1 + r) ** tail - k,
                "npv_plus_1q_fil": receipts + k / (1 + r) ** (tail + 1) - k,
            }
        )
    registry = Registry(solstice_ledger(), params)
    vault = registry.open(1, 1, collateral=OPERATOR_PRINCIPAL_FIL * FIL)
    registry.bind({vault: OPERATOR_VOLUME_USD * MICRO})
    for price, drop in [(p, False) for p in PRICE_MICRO] + [(PRICE_MICRO[0], True)]:
        grant = registry.grants(OPERATOR_POOL_FIL * FIL, price)[vault]
        gross = Decimal(grant) / FIL
        initial = Decimal(price) / MICRO
        later = initial / (2 if drop else 1)
        released = grant * params.upfront_bps // 10_000
        rows.append(
            {
                "case": "mid_quarter_50pct_drop" if drop else "grant_setting",
                "volume_usd": OPERATOR_VOLUME_USD,
                "pool_fil": OPERATOR_POOL_FIL,
                "principal_fil": OPERATOR_PRINCIPAL_FIL,
                "opening_floor_fil": registry.opening_total // FIL,
                "price_at_setting_usd": f"{initial:.6f}",
                "price_at_release_usd": later,
                "grant_fil": gross,
                "gross_usd": f"{gross * initial:.2f}",
                "realized_usd": f"{(released * initial + (grant - released) * later) / FIL:.2f}",
                "principal_at_setting_usd": f"{OPERATOR_PRINCIPAL_FIL * initial:.2f}",
                "principal_at_release_usd": f"{OPERATOR_PRINCIPAL_FIL * later:.2f}",
            }
        )
    fees = Decimal(q1["network_fee_micro"]) / MICRO
    rows.append(
        {
            "case": "q1_to_date",
            "unique_tx_log_pairs": q1["settlements"],
            "payers": q1["payers"],
            "top_payer_pct": 100 * q1["largest_payer_share"],
            "volume_usd": headline_usd,
            "settlement_axlUSDC": Decimal(q1["settlement_micro"]) / MICRO,
            "last_payment_epoch": q1["last_payment_epoch"],
            "nominal_fees_usd": fees,
            "hypothetical_85pct_fees_usd": f"{fees * Decimal('0.85'):.2f}",
        }
    )
    return rows


@dataclass
class Luck:
    """Everything a run draws before the rules are applied."""

    budgets: tuple[float, ...]
    honest: list[tuple[int, int, np.ndarray, float]]  # first quarter, last quarter, volumes, backing
    chances: np.ndarray  # number of possible fakes each quarter
    exposure: np.ndarray  # uniform draws, one per quarter and fake


def draw(rng: np.random.Generator, a: Assumptions, reward: float, tail: int = 2) -> Luck:
    passes = tuple(bool(x) for x in rng.random(LAUNCH + QUARTERS) < a.gate_pass)
    honest = []
    for quarter in range(QUARTERS):
        for _ in range(a.honest_at_start if quarter == 0 else rng.poisson(a.honest_arrivals)):
            life = int(rng.geometric(a.failure))
            steps = np.exp(np.cumsum(np.concatenate([[0.0], rng.normal(a.growth_mean, a.growth_sigma, QUARTERS)])))
            first = a.first_volume_median * np.exp(a.first_volume_sigma * rng.standard_normal())
            backing = a.backing_median * np.exp(a.backing_sigma * rng.standard_normal())
            honest.append((quarter, quarter + life, first * steps, backing))
    return Luck(
        envelope_path(passes, reward),
        honest,
        rng.poisson(a.fake_chances, QUARTERS),
        rng.random((QUARTERS + tail, 64)),
    )


@dataclass
class Fake:
    seen: Seen
    escrow: list[tuple[int, float]] = field(default_factory=list)
    id: int = 0


def respond(rule: Rule, others: list[Seen], world: World) -> Seen | None:
    """Best size for one new fake, over a fine grid, assuming it runs until it is exposed."""
    s, h = 1 - world.detection, world.detection
    if isinstance(rule.pay, Backed):
        design = rule.pay
        real = payout_per_collateral(h, design.delay, design.upfront, design.bounty)
        if real >= design.lam:
            return None  # covered by the proof in theory.py
        take = design.cap * world.budget_fil
        volume = take * world.usd_per_fil / design.match
        fake = Seen(volume, 40, 1.0, 0.0, take / design.lam)
        gain = take * release_value(h, design.delay, design.upfront)
        cost = world.lost_fees_fil(fake) + fake.collateral_fil * (world.capital_rate + h * (1 - design.bounty))
        return fake if gain > cost else None
    budget = world.budget_fil
    if rule.uses_lock:
        mass = sum(o.locked_fil for o in others)
        take, cost = budget * GRID / (GRID + mass), world.capital_rate * GRID
    elif rule.name == "Share of volume":
        mass = sum(o.volume_usd for o in others)
        take, cost = budget * GRID / (GRID + mass), GRID * world.fee_rate / world.usd_per_fil
    else:
        take = np.array([rule.pay(others + [Seen(v, 40, 1.0)], world)[-1] for v in GRID[::8]])
        cost = GRID[::8] * world.fee_rate / world.usd_per_fil
    profit = (s * take - cost) / h - rule.bond_fil - rule.opening_fil
    i = int(np.argmax(profit))
    if profit[i] <= 0:
        return None
    if rule.uses_lock:
        return Seen(0.0, 40, 1.0, float(GRID[i]))
    return Seen(float((GRID if len(take) == len(GRID) else GRID[::8])[i]), 40, 1.0)


def play(rule: Rule, luck: Luck, a: Assumptions, world: World) -> dict[str, float]:
    design = rule.pay if isinstance(rule.pay, Backed) else None
    fakes: list[Fake] = []
    honest_total = honest_received = leaked = locked = fake_grants = 0.0
    honest_due = {}
    honest_at_horizon = fake_at_horizon = leaked_at_horizon = 0.0
    support_per_dollar = []
    slot = 0
    # Continue collecting and adjudicating after the last grant. A zero budget
    # stops new grants immediately but cannot halt the escrow clock.
    tail = design.delay if design else 0
    for quarter in range(QUARTERS + tail):
        budget = luck.budgets[quarter] if quarter < QUARTERS else 0
        now = World(budget, world.usd_per_fil, world.fee_rate, world.detection, world.capital_rate)
        honest_received += honest_due.pop(quarter, 0.0)
        honest = []
        for first, last, volumes, backing in luck.honest:
            if budget > 0 and first <= quarter < last:
                volume = float(volumes[quarter - first])
                stream = Seen(volume, max(1, int(volume / 1_500)), 0.8, a.honest_lock if rule.uses_lock else 0.0)
                if design:
                    need = design.collateral_for(design.wanted(stream, now))
                    stream = Seen(volume, stream.clients, 0.8, 0.0, min(need, backing))
                honest.append(stream)
        for _ in range(int(luck.chances[quarter]) if budget > 0 else 0):
            fake = respond(rule, honest + [f.seen for f in fakes], now)
            if fake is not None:
                fakes.append(Fake(fake, id=slot))
                slot += 1
        seen = honest + [f.seen for f in fakes]
        paid = rule.pay(seen, now) if budget > 0 and seen else [0.0] * len(seen)
        received = sum(paid[: len(honest)])
        honest_total += received
        fake_grants += sum(paid[len(honest) :])
        deferred = (1 - design.upfront) * received if tail else 0.0
        honest_received += received - deferred
        if deferred:
            honest_due[quarter + tail] = deferred
        volume = sum(s.volume_usd for s in honest)
        if volume:
            support_per_dollar.append(received * now.usd_per_fil / volume)
        if budget:
            locked += sum(s.collateral_fil + s.locked_fil for s in seen)
        kept = []
        for fake, amount in zip(fakes, paid[len(honest) :]):
            if luck.exposure[quarter, fake.id % 64] < now.detection:
                continue  # exposed: escrow burns, collateral is taken, the stream closes
            if design:
                leaked += design.upfront * amount
                if amount:
                    fake.escrow.append((quarter + design.delay, (1 - design.upfront) * amount))
                leaked += sum(x for due, x in fake.escrow if due <= quarter)
                fake.escrow = [(due, x) for due, x in fake.escrow if due > quarter]
            else:
                leaked += amount
            if budget or fake.escrow:
                kept.append(fake)
        fakes = kept
        if quarter + 1 == QUARTERS:
            honest_at_horizon = sum(honest_due.values())
            fake_at_horizon = sum(x for f in fakes for _, x in f.escrow)
            leaked_at_horizon = leaked
    budget = sum(luck.budgets)
    return {
        "honest": honest_total / budget if budget else 0.0,
        "leaked": leaked / budget if budget else 0.0,
        "honest_fil": honest_total,
        "budget_fil": budget,
        "honest_receipts_fil": honest_received,
        "honest_receipts_at_horizon_fil": honest_received - honest_at_horizon,
        "honest_escrow_at_horizon_fil": honest_at_horizon,
        "fake_grants_fil": fake_grants,
        "fake_receipts_at_horizon_fil": leaked_at_horizon,
        "fake_escrow_at_horizon_fil": fake_at_horizon,
        "escrow_after_tail_fil": sum(honest_due.values()) + sum(x for f in fakes for _, x in f.escrow),
        "unused_fil": max(0.0, budget - honest_total - fake_grants),
        "forfeited_fil": max(0.0, fake_grants - leaked),
        "burn_fil": max(0.0, budget - honest_received - leaked),
        "forgone_burn_fil": honest_received + leaked,
        "leaked_fil": leaked,
        "locked_fil": locked / QUARTERS,
        "per_dollar": float(np.mean(support_per_dollar)) if support_per_dollar else 0.0,
    }


def simulate(
    runs: int,
    reward: float,
    usd_per_fil: float,
    detection: float = 0.15,
    design: Backed = DEFAULT_DESIGN,
    assumptions: Assumptions = DEFAULT_ASSUMPTIONS,
    seed: int = SEED,
    only: str | None = None,
) -> dict[str, dict[str, np.ndarray]]:
    world = World(0.0, usd_per_fil, detection=detection)
    rules = [rule for rule in catalogue(design) if only is None or rule.name == only]
    out: dict[str, dict[str, list]] = {rule.name: {} for rule in rules}
    for run in range(runs):
        luck = draw(np.random.default_rng((seed, run)), assumptions, reward, design.delay)
        for rule in rules:
            for key, value in play(rule, luck, assumptions, world).items():
                out[rule.name].setdefault(key, []).append(value)
    return {name: {key: np.array(values) for key, values in rows.items()} for name, rows in out.items()}


def wind_down(reward_atto: int) -> list[dict]:
    """Last funded period, then zero new grants, f02 removal, escrow and exit.

    The separate 10% position illustrates the two-quarter alternative. Its final
    f02 claim goes to its vault. The hosted operator follows the registry exit.
    """
    swa = SWA(solstice_ledger(), rho_bps=RHO_BPS, cap=POOL_CAP)
    ledger = swa.ledger
    for q in range(2, 9):
        swa.quarterly_gate_check(True, gate_open(q))
        if q == LAUNCH:
            swa.register_open(gate_open(q) + 1)
        if q == LAUNCH + 2:
            sid = swa.promote(DENOM // 10, 501, first_eligible(q))
    start = first_eligible(8)
    stop = gate_open(9) + HOLD
    registry = Registry(ledger)
    vault = registry.open(1, 8, OPERATOR_PRINCIPAL_FIL * FIL, start - HOLD)
    stream = registry.hosted[vault]
    registry.bind({vault: OPERATOR_VOLUME_USD * MICRO}, quarter=8)
    ledger.apply_due(start - HOLD)
    room = capacity_atto(ledger.streams[OPEN].weight, start, stop, reward_atto)
    registry.propose(room, PRICE_MICRO[0], start - HOLD)
    grants = registry.install(start)
    rows = []

    def record(stage: str, epoch: int, new: int = 0, claim: int = 0, refund: int = 0):
        weights = ledger.weights(epoch)
        rows.append(
            {
                "stage": stage,
                "epoch": epoch,
                "utc": epoch_utc(epoch),
                "service_weight": weights[SERVICE],
                "open_weight": weights[OPEN],
                "own_weight": weights.get(sid, 0),
                "own_slot_live": int(sid in weights),
                "hosted_rows": len(registry.hosted),
                "new_grants_fil": _fil(new),
                "escrow_fil": _fil(stream.waiting()),
                "released_fil": _fil(stream.released),
                "slot_claim_fil": _fil(claim),
                "principal_refund_fil": _fil(refund),
            }
        )

    record("last_grant", start, grants[vault])
    ledger.award_span(start, gate_open(9), reward_atto)
    swa.quarterly_gate_check(True, gate_open(9))
    registry.bind({}, quarter=9)
    registry.propose(0, 0, gate_open(9))
    ledger.award_span(gate_open(9), stop, reward_atto)
    registry.collect(9, stop)
    grants = registry.install(stop)
    registry.ask_exit(vault, 9)
    record("zero_capacity", stop, sum(grants.values()))
    swa.demote(sid, stop)
    claim = ledger.claim(sid, [501], stop + HOLD)[0]
    record("slot_closed", stop + HOLD, claim=claim)
    for q in (10, 11, 12):
        epoch = stop + (q - 9) * EPOCHS_PER_QUARTER
        registry.collect(q, epoch)
        if q < 12:
            record("escrow_wait" if stream.waiting() else "escrow_released", epoch)
        else:
            record("exit_complete", epoch, refund=registry.finish_exit(vault, q, epoch))
    return rows


def promotion_trace(reward_atto: int) -> dict:
    """Synthetic hosted ranking and first held registration on the all-pass Q2 path."""
    swa = SWA(solstice_ledger(), rho_bps=RHO_BPS, cap=POOL_CAP)
    swa.quarterly_gate_check(True, gate_open(2))
    swa.register_open(gate_open(2) + 1)
    registry = Registry(swa.ledger)
    vaults = [registry.open(n, 2, OPERATOR_PRINCIPAL_FIL * FIL, first_eligible(2)) for n in range(4)]
    # Two distinct eligible settlement events for each vault in every modeled period.
    receipts = [[3_000, 5_000], [4_000, 3_950], [2_900, 5_000], [4_000, 3_900]]
    volumes = {vault: sum(events) * MICRO for vault, events in zip(vaults, receipts, strict=True)}
    periods, _ = _amounts((True,) * (2 + QUARTERS), 2, reward_atto)
    history, windows = [], []
    for index, pool in enumerate(periods[:4]):
        registry.bind(volumes)
        grants = registry.grants(pool, PRICE_MICRO[0])
        shares = {vault: grants[vault] * DENOM // pool for vault in vaults}
        history.append(shares)
        windows.append(
            {
                "period": index + 1,
                "capacity_fil": _fil(pool),
                "grants_fil": [_fil(grants[v]) for v in vaults],
                "normalized_shares_wad": list(shares.values()),
            }
        )
        swa.quarterly_gate_check(True, gate_open(index + 3))
    queue = registry.promotion_order(history, active={})
    vault, share = queue[0]
    request = first_eligible(6)
    sid = swa.promote(share, vault, request)
    effective = request + HOLD
    swa.ledger.apply_due(effective)
    record = swa.ledger.streams[sid].weight
    award = swa.ledger.award(effective, reward_atto)
    return {
        "scope": "Synthetic eligible settlements repeated in four periods. Only the first selection is executed.",
        "vaults_in_column_order": vaults,
        "settlements_usd_per_period": receipts,
        "eligible_volume_micro_usd": list(volumes.values()),
        "price_micro_usd": PRICE_MICRO[0],
        "principal_each_fil": OPERATOR_PRINCIPAL_FIL,
        "periods": windows,
        "rule": "Largest four-period minimum share first, then lowest vault ID. At most three seats and half the pool.",
        "order": [{"vault": v, "theta_wad": theta} for v, theta in queue],
        "first_registration": {
            "vault": vault,
            "id": sid,
            "request_epoch": request,
            "effective_epoch": effective,
            "record": asdict(record),
            "first_gross_accrual_attofil": award.accrued[sid],
        },
    }
