"""The Open Stream Registry: many hosted streams inside one f02 slot.

The registry is the designated writer of the open stream. Each hosted stream has its own vault,
and the vault is the recipient f02 pays. Whatever is not granted goes to an f099 row in the same
map, so f02 burns it without any extra write.

f02 never holds a share map: SetShares binds at once. The registry therefore keeps the seven days
itself. New grants are published first and installed after the hold, the same hold as an SWA write.
Taking a share away needs no notice.

All amounts are attoFIL integers. Dollar volumes are integers in micro-dollars.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .f02 import BURN, DENOM, MAX_RECIPIENTS, F02Error, Ledger
from .schedule import EPOCHS_PER_DAY, HOLD
from .swa import MAX_OWN_SLOTS, OPEN, REGISTRY

FIL = 10**18
MAX_HOSTED = MAX_RECIPIENTS - 1  # one row of the map is kept for f099


@dataclass(frozen=True)
class Params:
    payout_per_collateral_bps: int = 1_800  # lam: quarterly payout per FIL of collateral
    match_bps: int = 5_000  # at most 50 cents of support per dollar settled
    stream_cap_bps: int = 2_500  # one hosted stream, share of the envelope
    upfront_bps: int = 2_000  # paid at once
    delay_quarters: int = 2  # the rest waits this long
    bounty_bps: int = 2_000  # share of slashed collateral for the proof
    opening_burn: int = 100 * FIL  # floor of the opening price
    opening_step_bps: int = 12_500  # each opening makes the next one 25% dearer
    opening_half_life: int = 30 * EPOCHS_PER_DAY
    idle_quarters: int = 2  # quarters without eligible volume before anyone may close it
    challenger_bond_min: int = 500 * FIL  # floor on challenger bond against griefing freezes
    challenger_bond_bps: int = 500  # 5% of challenged stream's collateral


@dataclass
class Hosted:
    vault: int
    operator: int
    opened: int
    collateral: int = 0
    volume_usd: int = 0
    granted: int = 0  # remaining ceiling the vault enforces for the current quarter
    escrow: list[tuple[int, int]] = field(default_factory=list)  # (quarter it frees, amount)
    released: int = 0
    compensation: int = 0  # challenger bonds awarded after failed challenges
    idle: int = 0
    frozen: bool = False
    challenger: int | None = None
    challenge_bond: int = 0
    exit_quarter: int | None = None

    def waiting(self) -> int:
        return sum(amount for _, amount in self.escrow)


DEFAULT_PARAMS = Params()


class Registry:
    def __init__(self, ledger: Ledger, params: Params = DEFAULT_PARAMS):
        self.ledger = ledger
        self.params = params
        self.hosted: dict[int, Hosted] = {}
        self.pairs: dict[tuple[int, int], int] = {}  # (payer, operator) -> vault, each pair once
        self.burned = 0
        self.bounties = 0
        self.paused = False
        self.current_quarter = 0
        self.last_proposed_quarter: int | None = None
        self.proposal: tuple[int, dict[int, int], int] | None = None  # (due epoch, grants, envelope)
        self.opening_total = 0
        self._opening = (params.opening_burn, 0)  # price after the last opening, and its epoch
        self._next_vault = 10_000

    # ---- anyone --------------------------------------------------------------------------

    def opening_price(self, epoch: int) -> int:
        """Halves every 30 days, in a straight line between two halvings, down to the floor."""
        price, last = self._opening
        halvings, rest = divmod(max(0, epoch - last), self.params.opening_half_life)
        price >>= halvings
        price -= price * rest // (2 * self.params.opening_half_life)
        return max(self.params.opening_burn, price)

    def open(self, operator: int, quarter: int, collateral: int = 0, epoch: int = 0) -> int:
        if len(self.hosted) >= MAX_HOSTED:
            raise F02Error("no free row: close an idle stream first")
        price = self.opening_price(epoch)
        self._opening = (price * self.params.opening_step_bps // 10_000, epoch)
        self.burned += price
        self.opening_total += price
        vault = self._next_vault
        self._next_vault += 1
        self.hosted[vault] = Hosted(vault, operator, quarter, collateral)
        return vault

    def back(self, vault: int, amount: int) -> None:
        """Anyone can stand behind a stream. The amount is lost with it if it turns out fake."""
        stream = self.hosted[vault]
        if amount <= 0:
            raise F02Error("backing amount must be positive")
        if stream.frozen or stream.exit_quarter is not None:
            raise F02Error("cannot back a frozen or exiting stream")
        stream.collateral += amount

    def register_pair(self, vault: int, payer: int, operator: int, bound_elsewhere: bool = False) -> None:
        """One pair counts once, here or for a Service Orchestrator in the SRA, never both."""
        if bound_elsewhere or (payer, operator) in self.pairs:
            raise F02Error("pair already bound")
        if payer in self.hosted:
            raise F02Error("a vault cannot be a paying client")
        self.pairs[(payer, operator)] = vault

    # ---- once a quarter, after volumes are bound -----------------------------------------

    def bind(self, volumes: dict[int, int], *, quarter: int | None = None) -> None:
        """Bind a later reporting quarter and its micro-dollar volumes, expiring any pending proposal.

        The calendar is supplied by the caller, as in bindQuarter. Simulations default to the next quarter.
        The installed ceilings survive until a new proposal is installed.
        """
        next_quarter = self.current_quarter + 1 if quarter is None else quarter
        if next_quarter <= self.current_quarter:
            raise F02Error("quarter must advance")
        self.current_quarter = next_quarter
        self.proposal = None
        for vault, stream in self.hosted.items():
            stream.volume_usd = volumes.get(vault, 0)
            stream.idle = 0 if stream.volume_usd else stream.idle + 1

    def grants(self, envelope_fil: int, usd_per_fil_micro: int) -> dict[int, int]:
        """What each stream may receive over the coming quarter, in attoFIL."""
        if envelope_fil == 0:
            return {}  # wind-down requires no oracle quote
        p = self.params
        wanted = {}
        for vault, stream in self.hosted.items():
            if stream.frozen or stream.exit_quarter is not None:
                continue
            backed = stream.collateral * p.payout_per_collateral_bps // 10_000
            matched = stream.volume_usd * p.match_bps * FIL // (10_000 * usd_per_fil_micro)
            grant = min(backed, matched, envelope_fil * p.stream_cap_bps // 10_000)
            if grant:
                wanted[vault] = grant
        total = sum(wanted.values())
        if total > envelope_fil:
            wanted = {vault: grant * envelope_fil // total for vault, grant in wanted.items()}
        return wanted

    def promotion_order(self, history: list[dict[int, int]], active: dict[int, int]) -> list[tuple[int, int]]:
        """Last four consecutive approved share maps, each relative to the whole pool.

        Supply an empty map for any missing quarter. Omit overturned or unverified rows.
        Active maps vaults to their already reserved fractions. A place is never split.
        """
        if len(history) < 4:
            return []
        ranked = []
        for vault, row in self.hosted.items():
            if vault in active or row.frozen or row.challenger is not None or row.exit_quarter is not None:
                continue
            share = min(window.get(vault, 0) for window in history[-4:])
            if DENOM // 10 <= share <= DENOM // 4:
                ranked.append((vault, share))
        remaining = DENOM // 2 - sum(active.values())
        chosen = []
        for vault, share in sorted(ranked, key=lambda pair: (-pair[1], pair[0])):
            if len(active) + len(chosen) >= MAX_OWN_SLOTS:
                break
            if share <= remaining:
                chosen.append((vault, share))
                remaining -= share
        return chosen

    def share_map(self, grants: dict[int, int], envelope_fil: int) -> list[tuple[int, int]]:
        """Shares over DENOM. They always sum to exactly DENOM, because f099 takes the rest."""
        rows = [(vault, grant * DENOM // envelope_fil) for vault, grant in sorted(grants.items())] if envelope_fil else []
        rows = [(vault, share) for vault, share in rows if share]
        rest = DENOM - sum(share for _, share in rows)
        return rows + ([(BURN, rest)] if rest else [])

    def propose(self, envelope_fil: int, usd_per_fil_micro: int, epoch: int) -> dict[int, int]:
        """One proposal per bound quarter, even if paused or already installed."""
        if self.last_proposed_quarter == self.current_quarter:
            raise F02Error("quarter already proposed")
        grants = {} if self.paused else self.grants(envelope_fil, usd_per_fil_micro)
        self.proposal = (epoch + HOLD, grants, envelope_fil)
        self.last_proposed_quarter = self.current_quarter
        return grants

    def install(self, epoch: int) -> dict[int, int]:
        """Anyone, once the hold is over. A stream frozen or closed in the meantime gets nothing,
        and its share burns instead of going to the others."""
        if self.proposal is None or epoch < self.proposal[0]:
            raise F02Error("grants are still in their hold")
        _, grants, envelope_fil = self.proposal
        self.proposal = None
        grants = {
            vault: grant
            for vault, grant in grants.items()
            if vault in self.hosted and not self.hosted[vault].frozen and not self.paused
        }
        self.ledger.set_shares(OPEN, REGISTRY, self.share_map(grants, envelope_fil), epoch)
        for vault, stream in self.hosted.items():
            stream.granted = grants.get(vault, 0)
        return grants

    def collect(self, quarter: int, epoch: int) -> None:
        """Pull every vault's accrual out of f02. The vault keeps at most what was granted, so a
        wrong estimate of the coming block rewards can never pay more than the collateral covers."""
        vaults = sorted(self.hosted)
        for vault, amount in zip(vaults, self.ledger.claim(OPEN, vaults, epoch)):
            stream = self.hosted[vault]
            if stream.frozen:
                self.burned += amount
                continue
            kept = min(amount, stream.granted)
            stream.granted -= kept  # cumulative cap per quarter even if collect runs twice
            self.burned += amount - kept
            now = kept * self.params.upfront_bps // 10_000
            stream.released += now
            if kept - now:
                stream.escrow.append((quarter + self.params.delay_quarters, kept - now))
            due = [amount for free, amount in stream.escrow if free <= quarter]
            stream.escrow = [(free, amount) for free, amount in stream.escrow if free > quarter]
            stream.released += sum(due)

    # ---- leaving -------------------------------------------------------------------------

    def ask_exit(self, vault: int, quarter: int) -> None:
        """The operator. No new support from now on. The collateral stays until the last escrow is
        out, because it has to stand behind every payout for as long as that payout can be slashed."""
        stream = self.hosted[vault]
        if stream.frozen:
            raise F02Error("frozen stream cannot exit")
        if stream.exit_quarter is not None:
            raise F02Error("exit already requested")
        stream.exit_quarter = quarter + self.params.delay_quarters + 1

    def finish_exit(self, vault: int, quarter: int, epoch: int) -> int:
        stream = self.hosted[vault]
        if stream.exit_quarter is None or quarter < stream.exit_quarter or stream.waiting() or stream.frozen:
            raise F02Error("collateral is still standing behind past payouts")
        if vault in self.ledger.streams[OPEN].distribution.shares:
            raise F02Error("the stream is still in the share map")
        # Drain any residual f02 payable row so dead rows never accumulate toward MAX_PAYABLE_ROWS.
        self.burned += self.ledger.claim(OPEN, [vault], epoch)[0]
        self._drop(vault)
        return stream.collateral

    # ---- stopping a stream ---------------------------------------------------------------

    def challenger_bond(self, vault: int) -> int:
        stream = self.hosted[vault]
        return max(self.params.challenger_bond_min, stream.collateral * self.params.challenger_bond_bps // 10_000)

    def challenge(self, vault: int, challenger: int, bond: int, epoch: int) -> None:
        """Anyone posts a bond and public evidence. A failed challenge pays this bond to the stream."""
        stream = self.hosted[vault]
        if stream.challenger is not None:
            raise F02Error("stream already has an active challenge")
        if bond < self.challenger_bond(vault):
            raise F02Error("challenger bond below minimum")
        stream.challenger = challenger
        stream.challenge_bond = bond

    def acquit(self, vault: int, epoch: int) -> int:
        """Challenge failed: unfreeze the stream and award the challenger's bond to it."""
        stream = self.hosted[vault]
        bond = stream.challenge_bond
        stream.frozen = False
        stream.challenger = None
        stream.challenge_bond = 0
        stream.compensation += bond
        return bond

    def freeze(self, vault: int, epoch: int) -> None:
        """Either multisig alone. It binds in the same message: the stream's share burns from the
        next block, where an SWA write would need seven days."""
        self.hosted[vault].frozen = True
        if vault in self.ledger.streams[OPEN].distribution.shares:
            self.ledger.replace_address(OPEN, REGISTRY, vault, BURN, epoch)

    def pause(self, epoch: int) -> None:
        """Either multisig alone. The whole open stream burns."""
        self.paused = True
        self.proposal = None
        self.ledger.set_shares(OPEN, REGISTRY, [(BURN, DENOM)], epoch)

    def slash(self, vault: int, epoch: int | None = None) -> int:
        """Both multisigs, on a proven challenge. Drains f02 payable rows and returns the bounty."""
        stream = self.hosted[vault]
        claim_epoch = epoch if epoch is not None else 0
        if vault in self.ledger.streams[OPEN].distribution.shares:
            self.ledger.replace_address(OPEN, REGISTRY, vault, BURN, claim_epoch)
        # Claim and burn any folded payable row in f02 so slashed streams never leak payable rows.
        unclaimed = self.ledger.claim(OPEN, [vault], claim_epoch)[0]
        bounty = stream.collateral * self.params.bounty_bps // 10_000
        self.bounties += bounty
        self.burned += stream.collateral - bounty + stream.waiting() + unclaimed
        self._drop(vault)
        return bounty

    def close_idle(self, vault: int, epoch: int) -> int:
        """Anyone. Returns the collateral once idle and no escrow or challenge is pending."""
        stream = self.hosted[vault]
        if stream.frozen:
            raise F02Error("frozen stream cannot be closed while under challenge")
        if stream.waiting():
            raise F02Error("escrow is still waiting; collateral cannot unlock early")
        if stream.idle < self.params.idle_quarters:
            raise F02Error("stream is not idle")
        if vault in self.ledger.streams[OPEN].distribution.shares:
            self.ledger.replace_address(OPEN, REGISTRY, vault, BURN, epoch)
        self.burned += self.ledger.claim(OPEN, [vault], epoch)[0]
        self._drop(vault)
        return stream.collateral

    def _drop(self, vault: int) -> None:
        del self.hosted[vault]
        self.pairs = {pair: owner for pair, owner in self.pairs.items() if owner != vault}
