"""T9, T10, T11 and T15: what no sequence of calls to the registry can do.

Method. Take the real `Registry` on the real f02 `Ledger`, in any state a theorem allows, and make
one call to any public method with any arguments. If the property holds after every such call, it
holds after any number of them, in any order, by any caller.

The state holds the vault the call is about, VAULT, and one more, OTHER. The registry treats all
vaults in the same loops, so OTHER stands for each of the rest, and with its amounts free also for
their sum. Which tables name the two is enumerated. Every amount, quarter and epoch is left to the
solver. A call that raises changes nothing, as on chain.

What the state is assumed to satisfy is listed once, in `sane`, and T15 proves that every call keeps
it. So nothing is assumed that the registry does not guarantee itself.

The list of methods is read from the class. A new one without an entry in CALLS stops the suite.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from fractions import Fraction
from itertools import product

import z3

from backedstreams import registry as real_module
from backedstreams import theory
from backedstreams.f02 import (
    DENOM,
    MAX_PAYABLE_ROWS_PER_STREAM,
    Distribution,
    F02Error,
    Ledger,
    Stream,
    WeightRecord,
)
from backedstreams.registry import FIL, MAX_HOSTED, Params, Registry
from backedstreams.schedule import EPOCHS_PER_QUARTER, HOLD
from backedstreams.swa import OPEN, REGISTRY

from .engine import Num, Proof, ProofError, Run, Truth, facts, integer, integers, term, theorem, twin

VAULT, OTHER = 10_000, 10_001
LAM = Params().payout_per_collateral_bps


@dataclass(frozen=True)
class Place:
    """Which tables name a vault."""

    hosted: bool = True
    shares: bool = False
    payable: bool = False
    proposed: bool = False
    exiting: bool = False
    escrows: int = 0


def amounts(names: str, tag: str) -> list[Num]:
    return integers(" ".join(f"{name}_{tag}" for name in names.split()))


class State:
    """A registry and its ledger, with both vaults in the given places and every number free."""

    def __init__(self, module, vault: Place, other: Place, frozen: bool | None = None):
        pool, envelope, due, burned = integers("pool envelope due burned")
        self.ledger = Ledger(HOLD)
        table = Distribution(REGISTRY)
        self.ledger.streams = {OPEN: Stream(OPEN, WeightRecord.constant(0), table)}
        self.ledger.accrued = {OPEN: pool}
        self.registry = module.Registry(self.ledger)
        self.registry._next_vault = OTHER + 1
        self.registry.burned = burned
        proposed = {}
        for number, place in ((VAULT, vault), (OTHER, other)):
            tag = "v" if number == VAULT else "x"
            if place.shares:
                table.shares[number], table.claimed[number] = integers(f"share_{tag} claimed_{tag}")
            if place.payable:
                table.payable[number] = integer(f"payable_{tag}")
            if place.proposed:
                proposed[number] = integer(f"proposed_{tag}")
            if place.hosted:
                self.registry.hosted[number] = self.stream(module, number, tag, place, frozen if number == VAULT else None)
        self.registry.proposal = (due, proposed, envelope)
        self.given = [fact for _, fact in sane(self)]

    def stream(self, module, vault, tag, place: Place, frozen: bool | None):
        names = "opened collateral volume granted released compensation idle bond"
        opened, collateral, volume, granted, released, compensation, idle, bond = amounts(names, tag)
        stream = module.Hosted(vault, 1, opened, collateral, volume, granted, [], released, compensation, idle)
        stream.escrow = [tuple(amounts(f"frees{i} escrow{i}", tag)) for i in range(place.escrows)]
        stream.frozen = Truth(z3.Bool(f"frozen_{tag}")) if frozen is None else frozen
        stream.challenge_bond = bond
        if place.exiting:
            stream.exit_quarter = integer(f"exit_{tag}")
        return stream

    def rows(self) -> set[int]:
        table = self.ledger.streams[OPEN].distribution
        return set(table.shares) | set(table.payable)


def sane(state: State):
    """What every state satisfies. The theorems assume it before a call, and T15 proves it after."""
    registry, ledger = state.registry, state.ledger
    table, pool = ledger.streams[OPEN].distribution, ledger.accrued[OPEN]
    yield "pool and burn are not negative", z3.And(term(pool) >= 0, term(registry.burned) >= 0)
    total = sum(table.shares.values())
    for vault, share in table.shares.items():
        claimed = table.claimed.get(vault, 0)
        yield "shares are positive", term(share) > 0
        yield "f02 has overpaid nobody", z3.And(term(claimed) >= 0, term(claimed * total) <= term(share * pool))
    for owed in table.payable.values():
        yield "payable rows are not negative", term(owed) >= 0
    for stream in registry.hosted.values():
        numbers = [stream.opened, stream.collateral, stream.volume_usd, stream.granted, stream.released]
        numbers += [stream.compensation, stream.idle, stream.challenge_bond, *(x for entry in stream.escrow for x in entry)]
        yield "no amount is negative", z3.And([term(number) >= 0 for number in numbers])
        yield "allowed <= lam * K", term(stream.granted * 10_000) <= term(stream.collateral * LAM)
    if registry.proposal is not None:
        due, proposed, envelope = registry.proposal
        amounts_ = [due, envelope, *proposed.values()]
        yield "published grants are not negative", z3.And([term(number) >= 0 for number in amounts_])
        yield "published grants fit the envelope", term(sum(proposed.values())) <= term(envelope)
        for vault, grant in proposed.items():
            if vault in registry.hosted:
                yield "published <= lam * K", term(grant * 10_000) <= term(registry.hosted[vault].collateral * LAM)


def round_down(ledger: Ledger) -> None:
    """From claimed * total <= share * pool to claimed <= share * pool // total, the form f02 computes.
    The step is proved once in T15, for all numbers, and used here so that no path has to find it again."""
    table, pool = ledger.streams[OPEN].distribution, ledger.accrued[OPEN]
    total = sum(table.shares.values())
    for vault, share in table.shares.items():
        Run.current().learn(term(table.claimed[vault]) <= term(share * pool // total))


# How to make each call with every argument free. `s` is the state, `n` names a fresh amount.
CALLS = {
    "opening_price": lambda s, n: s.registry.opening_price(0),
    "open": lambda s, n: s.registry.open(7, n("quarter"), n("deposit"), 0),
    "back": lambda s, n: s.registry.back(VAULT, n("amount")),
    "register_pair": lambda s, n: s.registry.register_pair(VAULT, 5, 6),
    "bind": lambda s, n: s.registry.bind({VAULT: n("volume"), OTHER: n("volume2")}),
    "grants": lambda s, n: s.registry.grants(n("room"), n("price") + 1),
    "share_map": lambda s, n: s.registry.share_map({VAULT: n("grant")}, n("room")),
    "promotion_order": lambda s, n: s.registry.promotion_order([{VAULT: n("window"), OTHER: n("window2")}] * 4, {}),
    "propose": lambda s, n: s.registry.propose(n("room"), n("price") + 1, n("epoch")),
    "install": lambda s, n: s.registry.install(n("epoch")),
    "collect": lambda s, n: s.registry.collect(n("quarter"), n("epoch")),
    "ask_exit": lambda s, n: s.registry.ask_exit(VAULT, n("quarter")),
    "finish_exit": lambda s, n: s.registry.finish_exit(VAULT, n("quarter"), n("epoch")),
    "challenger_bond": lambda s, n: s.registry.challenger_bond(VAULT),
    "challenge": lambda s, n: s.registry.challenge(VAULT, 8, n("stake"), n("epoch")),
    "acquit": lambda s, n: s.registry.acquit(VAULT, n("epoch")),
    "freeze": lambda s, n: s.registry.freeze(VAULT, n("epoch")),
    "pause": lambda s, n: s.registry.pause(n("epoch")),
    "slash": lambda s, n: s.registry.slash(VAULT, n("epoch")),
    "close_idle": lambda s, n: s.registry.close_idle(VAULT, n("epoch")),
}
ABOUT_ALL = ("install", "collect", "pause")  # calls that treat every vault alike
TOUCH_F02 = ("install", "collect", "finish_exit", "freeze", "pause", "slash", "close_idle")
ARGUMENTS = "quarter deposit amount volume volume2 room price epoch grant stake window window2"


def every_method() -> None:
    public = {name for name, member in vars(Registry).items() if callable(member) and not name.startswith("_")}
    if public != set(CALLS):
        raise ProofError(f"methods without a proof, or gone: {sorted(public ^ set(CALLS))}")


def reads(method: str, word: str, seen: tuple = ()) -> bool:
    """Does the source of a method, or of any method it calls on the registry, mention `word`?"""
    source = inspect.getsource(getattr(Registry, method))
    called = set(re.findall(r"self\.(\w+)\(", source)) & set(vars(Registry)) - {*seen, method}
    return word in source or any(reads(name, word, (*seen, method)) for name in called)


def after(proof: Proof, method: str, module, vault: Place, other: Place, claims, frozen=None) -> None:
    """Make the call from any such state. `claims(before, now, result)` must hold wherever it succeeds."""
    code, given, check = attempt(method, module, vault, other, claims, frozen)
    proof.prove_code(f"{method}, {vault}, {other}", code, given, check)


def attempt(method: str, module, vault: Place, other: Place, claims, frozen=None):
    before = State(module, vault, other, frozen)
    given = before.given + [term(x) >= 0 for x in integers(ARGUMENTS)]

    def code():
        now = State(module, vault, other, frozen)
        round_down(now.ledger)
        result = CALLS[method](now, integer)
        return before, now, result

    def check(path):
        if path.error is None:
            return claims(*path.value)
        if not isinstance(path.error, (F02Error, KeyError)):
            return [(f"raised {path.error!r}", False)]
        return []  # the call reverts: nothing changed

    return code, given, check


def places(**fixed) -> list[Place]:
    """Every combination of tables, except those the fixed fields rule out."""
    free = [name for name in ("shares", "payable", "proposed", "exiting") if name not in fixed]
    return [Place(**fixed, **dict(zip(free, bits, strict=True))) for bits in product((False, True), repeat=len(free))]


# ---- T9 --------------------------------------------------------------------------------------


def only_hosted_rows(before: State, now: State, _):
    """Shares and payable rows belong to hosted vaults."""
    return [("no row of a vault that is gone", now.rows() <= set(now.registry.hosted))]


@theorem(9, "Old streams never fill f02's table", "registry.Registry on f02.Ledger")
def rows_stay_bounded(proof: Proof) -> None:
    """After any sequence of calls, every share row and every payable row of the open stream belongs
    to a hosted vault. There are at most 63 of those, so f02's limit of 128 rows is out of reach and
    `SetShares` can always be sent."""
    every_method()
    for method in CALLS:
        if method not in TOUCH_F02:
            never_reads_f02(proof, method)
            continue
        # `exiting` and `proposed` are cases of their own only for the calls that look at them.
        fixed = {"exiting": reads(method, "exit_quarter")} | ({} if reads(method, "self.proposal") else {"proposed": False})
        spots = places(**fixed)
        for (i, vault), (j, other) in product(enumerate(spots), repeat=2):
            if method not in ABOUT_ALL or i <= j:
                after(proof, method, real_module, vault, other, only_hosted_rows)
    gone = Place(hosted=False, proposed=True)  # closed while its grant was in the hold
    after(proof, "install", real_module, gone, gone, only_hosted_rows)
    anyone_can_claim(proof)
    the_table_has_room(proof)

    for name, edit in {
        "slash without draining the vault's row": (
            "unclaimed = self.ledger.claim(OPEN, [vault], claim_epoch)[0]", "unclaimed = 0"),
        "grants installed for a stream closed during the hold": (
            "if vault in self.hosted and not self.hosted[vault].frozen and not self.paused", "if not self.paused"),
    }.items():  # fmt: skip
        broken = twin(real_module, edit)
        method = "slash" if "slash" in name else "install"
        vault = Place(shares=True) if method == "slash" else Place(hosted=False, proposed=True)
        replay = seventy_slashes(broken) if method == "slash" else closed_during_the_hold(broken)
        proof.refute_code(name, *attempt(method, broken, vault, Place(), only_hosted_rows), replay=replay)


class Untouchable:
    """A ledger nobody may look at."""

    def __getattr__(self, name):
        raise ProofError(f"the ledger was touched: {name}")


def never_reads_f02(proof: Proof, method: str) -> None:
    """These calls finish without f02, so they change none of its rows whatever it holds."""

    def code():
        now = State(real_module, Place(proposed=True), Place(proposed=True))
        now.registry.ledger = Untouchable()
        CALLS[method](now, integer)
        return set(now.registry.hosted) >= {VAULT, OTHER}

    given = State(real_module, Place(proposed=True), Place(proposed=True)).given
    given += [term(x) >= 0 for x in integers(ARGUMENTS)]
    proof.prove_code(method, code, given,
                     lambda path: [("no vault dropped", path.value)] if path.error is None else [])  # fmt: skip


def anyone_can_claim(proof: Proof) -> None:
    """`Claim` is open to all in f02. It only ever removes rows."""
    for vault, other in product(places(proposed=False, exiting=False), repeat=2):

        def code():
            now = State(real_module, vault, other)
            now.ledger.claim(OPEN, [VAULT, OTHER], 0)
            return None, now, None

        proof.prove_code(f"claim, {vault}, {other}", code, State(real_module, vault, other).given,
                         lambda path: only_hosted_rows(*path.value))  # fmt: skip


def the_table_has_room(proof: Proof) -> None:
    """The registry refuses a 64th vault, and 63 vaults stay under f02's limit even if each held two rows."""

    def code():
        now = State(real_module, Place(), Place())
        count = MAX_HOSTED
        now.registry.hosted = {i: now.registry.hosted[VAULT] for i in range(count)}
        now.registry.open(7, 1)

    proof.prove_code("a full table refuses", code, State(real_module, Place(), Place()).given,
                     lambda path: [("refused", isinstance(path.error, F02Error))])  # fmt: skip
    rows, hosted = integers("rows hosted")
    proof.prove("63 rows fit", facts(0 <= rows, rows <= hosted, hosted <= MAX_HOSTED), rows < MAX_PAYABLE_ROWS_PER_STREAM)


def launched(module):
    """A plain registry on a plain ledger, for replays."""
    ledger = Ledger(HOLD)
    ledger.streams = {OPEN: Stream(OPEN, WeightRecord.constant(DENOM // 20), Distribution(REGISTRY))}
    ledger.accrued = {OPEN: 0}
    return module.Registry(ledger), ledger


def funded(registry, ledger, epoch: int, count: int = 1) -> list[int]:
    """Open streams, give each a grant and let one block reward reach them."""
    vaults = [registry.open(i, 0, collateral=1_000 * FIL, epoch=epoch) for i in range(count)]
    registry.bind({vault: 10**9 for vault in registry.hosted})
    registry.propose(100_000 * FIL, 441_021, epoch)
    registry.install(epoch + HOLD)
    ledger.award(epoch + HOLD, 100 * FIL)
    return vaults


def seventy_slashes(broken):
    def check(_):
        blocked = {}
        for module in (broken, real_module):
            registry, ledger = launched(module)
            blocked[module] = None
            for i in range(MAX_PAYABLE_ROWS_PER_STREAM + 10):
                epoch = i * 2 * EPOCHS_PER_QUARTER
                try:
                    (vault,) = funded(registry, ledger, epoch)
                    registry.freeze(vault, epoch + HOLD)
                    registry.slash(vault, epoch + HOLD)
                except F02Error as error:
                    blocked[module] = (i, str(error))
                    break
        if blocked[real_module] is not None or blocked[broken] is None:
            raise ProofError(f"the row leak does not replay: {blocked}")
        slashes, error = blocked[broken]
        return f"after {slashes} slashed streams f02 refuses every new share map: {error}"

    return check


def closed_during_the_hold(broken):
    def check(_):
        left = []
        for module in (broken, real_module):
            registry, ledger = launched(module)
            vault = registry.open(1, 0, collateral=1_000 * FIL)
            registry.bind({vault: 10**9})
            registry.propose(100_000 * FIL, 441_021, 0)
            registry.slash(vault, 1)
            try:
                registry.install(HOLD)
            except KeyError:
                pass
            left.append(vault in ledger.streams[OPEN].distribution.shares)
        if left != [True, False]:
            raise ProofError(f"the late install does not replay: {left}")
        return "a stream slashed during the hold comes back into the share map and is paid"

    return check


# ---- T10 -------------------------------------------------------------------------------------


GUARD = 'if stream.frozen:\n            raise F02Error("frozen stream cannot be closed'


@theorem(10, "A frozen stream cannot leave with its collateral", "registry.Registry")
def no_escape(proof: Proof) -> None:
    """From a frozen state, no call but `acquit` unfreezes the stream, lowers its collateral or pays
    its operator an atto, whoever sends it. `slash` is the only way out: the prover gets the bounty,
    the rest burns, and the vault never comes back."""
    every_method()
    for method in CALLS:
        if method == "acquit":
            continue
        spots = [Place(shares=shares, payable=payable, proposed=True, exiting=exiting, escrows=1)
                 for shares, payable, exiting in product((False, True), repeat=3)]  # fmt: skip
        if method not in TOUCH_F02:
            spots = [spot for spot in spots if not spot.shares and not spot.payable]
        for spot in spots:
            after(proof, method, real_module, spot, Place(shares=True), slashed if method == "slash" else held, True)
    gone_for_good(proof)

    for name, method, edit, replay in (
        ("close_idle without the check for a freeze", "close_idle",
         (GUARD, GUARD.replace("stream.frozen", "False")),
         closes_while_frozen),
        ("finish_exit without the check for a freeze", "finish_exit",
         ("stream.waiting() or stream.frozen:", "stream.waiting():"), exits_while_frozen),
        ("escrow that keeps vesting while frozen", "collect",
         ("                self.burned += amount\n                continue\n", "                self.burned += amount\n"),
         vests_while_frozen),
    ):  # fmt: skip
        broken = twin(real_module, edit)
        spot = Place(exiting=method == "finish_exit", escrows=method == "collect", shares=method == "collect")
        proof.refute_code(name, *attempt(method, broken, spot, Place(), held, True), replay=replay(broken))


def held(before: State, now: State, result):
    """Still frozen, still backed, nothing paid out."""
    if VAULT not in now.registry.hosted:
        return [("the vault is still there", False)]
    was, stream = before.registry.hosted[VAULT], now.registry.hosted[VAULT]
    return [
        ("still frozen", stream.frozen is True),
        ("collateral not lowered", term(stream.collateral) >= term(was.collateral)),
        ("nothing released", term(stream.released) == term(was.released)),
        ("nothing awarded", term(stream.compensation) == term(was.compensation)),
        ("nothing vested", term(stream.waiting()) == term(was.waiting())),
    ]


def slashed(before: State, now: State, bounty):
    """The bounty is a fifth of the collateral. The rest, the escrow and any unclaimed row burn."""
    was = before.registry.hosted[VAULT]
    burned = now.registry.burned - before.registry.burned
    return [
        ("the vault is gone", VAULT not in now.registry.hosted),
        ("no one gets more than the bounty", term(bounty * 10_000) <= term(was.collateral * 2_000)),
        ("the rest burns", term(burned) >= term(was.collateral - bounty + was.waiting())),
    ]


def gone_for_good(proof: Proof) -> None:
    """Every call about a vault that was slashed reverts, and a new vault never takes an old number."""
    about_the_vault = "back ask_exit finish_exit challenger_bond challenge acquit freeze slash close_idle".split()
    gone = Place(hosted=False, proposed=True)
    given = State(real_module, gone, Place()).given + [term(x) >= 0 for x in integers(ARGUMENTS)]
    for method in about_the_vault:
        proof.prove_code(f"{method} on a slashed vault",
                         lambda: CALLS[method](State(real_module, gone, Place()), integer), given,
                         lambda path: [("reverts", isinstance(path.error, KeyError))])  # fmt: skip

    def reopened():
        now = State(real_module, gone, Place())
        expected = now.registry._next_vault
        return CALLS["open"](now, integer) == expected and now.registry._next_vault == expected + 1

    proof.prove_code("numbers only go up", reopened, given, lambda path: [("fresh number", path.value)])


def frozen_stream(module, escrow: int = 0):
    registry, ledger = launched(module)
    vault = registry.open(1, 0, collateral=1_000 * FIL)
    if escrow:
        registry.hosted[vault].escrow = [(1, escrow)]
    return registry, ledger, vault


def got_out(name: str, broken, act) -> str:
    """The same calls on both files: the broken one pays the operator, the real one refuses."""
    paid = []
    for module in (broken, real_module):
        registry, ledger, vault = frozen_stream(module, 90 * FIL if name == "collect" else 0)
        try:
            paid.append(act(registry, vault))
        except F02Error:
            paid.append(0)
    if not paid[0] > 0 or paid[1]:
        raise ProofError(f"{name} does not replay: {paid}")
    return f"the operator walks away with {paid[0] / FIL:,.0f} FIL while frozen"


def closes_while_frozen(broken):
    def act(registry, vault):
        registry.bind({}), registry.bind({}), registry.freeze(vault, 0)
        return registry.close_idle(vault, 0)

    return lambda _: got_out("close_idle", broken, act)


def exits_while_frozen(broken):
    def act(registry, vault):
        registry.ask_exit(vault, 0), registry.freeze(vault, 0)
        return registry.finish_exit(vault, 9, 0)

    return lambda _: got_out("finish_exit", broken, act)


def vests_while_frozen(broken):
    def act(registry, vault):
        registry.freeze(vault, 0), registry.collect(5, 0)
        return registry.hosted[vault].released

    return lambda _: got_out("collect", broken, act)


# ---- T11 -------------------------------------------------------------------------------------


@theorem(11, "A grant is paid once, however often it is collected", "registry.Registry.collect")
def one_grant(proof: Proof) -> None:
    """Between two installs, everything a vault releases or puts in escrow adds up to at most its
    grant: for any number of `collect` calls, any block rewards, and any other calls in between.
    Not an atto is lost: what f02 paid out is released, in escrow or burned.

    The proof follows one quantity: released + in escrow + still allowed. No call but `install`
    raises it, and `install` sets what is still allowed to the new grant."""
    every_method()
    for method in CALLS:
        if method == "install":
            continue
        spots = [Place(shares=shares, payable=shares, proposed=True, escrows=n) for shares in (False, True) for n in (0, 2)]
        for spot in spots[2:] if method not in TOUCH_F02 else spots:
            after(proof, method, real_module, spot, Place(), not_raised)
    for spot in (Place(proposed=True, escrows=1), Place(proposed=False, escrows=1), Place(shares=True, proposed=True)):
        after(proof, "install", real_module, spot, Place(), set_to_the_grant)
    nothing_lost(proof)
    paid, allowed, now_paid, now_allowed, grant = integers("paid allowed now_paid now_allowed grant")
    proof.prove("any number of calls",
                facts(paid + allowed <= grant, now_paid + now_allowed <= paid + allowed, now_allowed >= 0),
                now_paid <= grant)  # fmt: skip

    broken = twin(
        real_module, ("            stream.granted -= kept  # cumulative cap per quarter even if collect runs twice\n", "")
    )
    attempted = attempt("collect", broken, Place(shares=True), Place(), not_raised)
    proof.refute_code("a ceiling that is not lowered by what was paid", *attempted, replay=collected_twice(broken))
    second_install(proof)


def worth(stream):
    return stream.released + stream.waiting() + stream.granted


def not_raised(before: State, now: State, _):
    if VAULT not in now.registry.hosted:
        return []
    was, stream = before.registry.hosted[VAULT], now.registry.hosted[VAULT]
    return [
        ("released + in escrow + allowed does not rise", term(worth(stream)) <= term(worth(was))),
        ("allowed stays positive", term(stream.granted) >= 0),
    ]


def set_to_the_grant(before: State, now: State, grants):
    was, stream = before.registry.hosted[VAULT], now.registry.hosted[VAULT]
    return [
        ("allowed = the new grant", term(stream.granted) == term(grants.get(VAULT, 0))),
        ("nothing paid", term(stream.released + stream.waiting()) == term(was.released + was.waiting())),
    ]


def nothing_lost(proof: Proof) -> None:
    """What `collect` pulls out of f02 is what the vault keeps plus what burns."""
    spot = Place(shares=True, payable=True, escrows=1)

    def code():
        before, now = State(real_module, spot, Place(hosted=False)), State(real_module, spot, Place(hosted=False))
        CALLS["collect"](now, integer)
        return before, now, now.ledger.claimed_total

    def claims(path):
        before, now, pulled = path.value
        was, stream = before.registry.hosted[VAULT], now.registry.hosted[VAULT]
        kept = stream.released + stream.waiting() - was.released - was.waiting()
        return [("pulled = kept + burned", term(pulled) == term(kept + now.registry.burned - before.registry.burned))]

    given = State(real_module, spot, Place(hosted=False)).given + [term(x) >= 0 for x in integers(ARGUMENTS)]
    proof.prove_code("conservation", code, given, claims)


def paid_over(module, installs: int, collects: int) -> tuple[int, int]:
    """One quarter in which block rewards are ten times the estimate the grant was built on."""
    registry, ledger = launched(module)
    vault = registry.open(1, 0, collateral=20_000 * FIL)
    registry.bind({vault: 10**12})
    grant = 0
    for i in range(installs):
        epoch = i * HOLD
        registry.propose(100_000 * FIL, 441_021, epoch)
        grant = registry.install(epoch + HOLD)[vault]
        for _ in range(collects):
            ledger.award(epoch + HOLD, 10**7 * FIL)
            registry.collect(1, epoch + HOLD)
    stream = registry.hosted[vault]
    return grant, stream.released + stream.waiting()


def collected_twice(broken):
    def check(_):
        (grant, paid), (_, fine) = paid_over(broken, 1, 2), paid_over(real_module, 1, 2)
        if not paid > grant >= fine:
            raise ProofError("the double collect does not replay")
        return f"two calls to `collect` pay {paid / FIL:,.0f} FIL on a grant of {grant / FIL:,.0f}"

    return check


def second_install(proof: Proof) -> None:
    """Check the quarterly latch as well as the accounting between successful installs."""
    q, old, epoch, room, price = integers("bound prior_proposal epoch room price")
    given = facts(q >= 0, old >= 0, old <= q, epoch >= 0, room >= 0, price > 0)

    def propose():
        registry = Registry(None)
        registry.current_quarter = q
        registry.last_proposed_quarter = old
        registry.propose(room, price, epoch)
        return registry.last_proposed_quarter

    def claims(path):
        if path.error is not None:
            return [("only a duplicate is refused", isinstance(path.error, F02Error) and term(old) == term(q))]
        return [("a proposal consumes a fresh quarter", z3.And(term(old) < term(q), term(path.value) == term(q)))]

    proof.prove_code("one proposal per bound quarter", propose, given, claims)
    if paid_over(real_module, 1, 1) != (3_600 * FIL, 3_600 * FIL):
        raise ProofError("F2: the first grant did not pay exactly once")
    name = "F2. A second install in the same quarter refills the ceiling"
    try:
        grant, paid = paid_over(real_module, 2, 1)
    except F02Error as error:
        if str(error) != "quarter already proposed":
            raise ProofError(f"F2: unexpected refusal: {error}") from error
        proof.findings.append((name, "closed", "the first 3,600 FIL grant pays once and the duplicate proposal is refused"))
        return
    if paid <= grant:
        raise ProofError("F2: the duplicate proposal should have been refused")
    proof.findings.append((name, "open", f"{paid / FIL:,.0f} FIL kept in one quarter on a grant of {grant / FIL:,.0f}"))


# ---- T15 -------------------------------------------------------------------------------------


@theorem(15, "The registry never pays outside the collateral rule", "registry.Registry.grants, share_map")
def rule_reaches_the_code(proof: Proof) -> None:
    """Every grant is at most lam * K, the matched volume, and the ceiling per stream, and all grants
    together at most the envelope. What a vault may still collect stays at most lam * K after any
    call. Collateral goes back only when nothing is in escrow. The lam the registry stores is below
    lam(15%). So the hypotheses of T4 hold for every stream, at every moment.

    `sane`, which T9 to T11 assume, holds after every call and every block reward.

    Shares add up to exactly 1 in every map, and no share is worth more than its grant."""
    every_method()
    any_grant(proof)
    any_share_map(proof)
    stored = Fraction(LAM, 10_000)
    proved = theory.payout_per_collateral(Fraction(3, 20), 2, Fraction(1, 5), Fraction(1, 5))
    K, A = integers("K A")
    proof.prove("lam as stored", facts(K >= 0, A >= 0, A * 10_000 <= K * LAM),
                A * proved.denominator <= K * proved.numerator)  # fmt: skip
    if stored > proved:
        raise ProofError("T15: the stored lam is above the proved one")

    for method in CALLS:
        on_f02 = method in TOUCH_F02
        # A stream that has asked to leave is a case of its own only for the calls that look at it.
        for exiting, payable in product((False, True)[: 1 + reads(method, "exit_quarter")], (False, True)[: 1 + on_f02]):
            spot = Place(shares=on_f02, payable=payable, proposed=True, exiting=exiting, escrows=1)
            after(proof, method, real_module, spot, Place(shares=on_f02, proposed=True), within_the_rule)
    claimed, total, share, pool, reward, floor = integers("claimed total share pool reward floor")
    proof.prove("rounding down keeps what was claimed",
                facts(total > 0, claimed * total <= pool, floor * total <= pool, pool < floor * total + total),
                claimed <= floor)  # fmt: skip
    proof.prove("a block reward overpays nobody", facts(share > 0, reward >= 0, claimed * total <= share * pool),
                claimed * total <= share * (pool + reward))  # fmt: skip

    for name, edit, replay in (
        ("grants limited by the average of volume and collateral",
         ("grant = min(backed, matched, envelope_fil * p.stream_cap_bps // 10_000)",
          "grant = min((backed + matched) // 2, envelope_fil * p.stream_cap_bps // 10_000)"), more_than_backed),
    ):  # fmt: skip
        broken = twin(real_module, edit)
        proof.refute_code(name, *grants_of_three(broken), replay=replay(broken))
    broken = twin(real_module, ("< stream.exit_quarter or stream.waiting() or", "< stream.exit_quarter or"))
    proof.refute_code("exit allowed while an escrow is waiting",
                      *attempt("finish_exit", broken, Place(exiting=True, escrows=1), Place(), within_the_rule),
                      replay=leaves_early(broken))  # fmt: skip


def grants_of_three(module):
    """Three streams, any of them frozen or not, with any collateral and volume."""
    K, V = integers("K1 K2 K3"), integers("V1 V2 V3")
    envelope, price = integers("envelope price")
    given = [term(x) >= 0 for x in (*K, *V, envelope)] + [term(price) > 0]
    frozen = [Truth(z3.Bool(f"frozen{i}")) for i in range(3)]

    def code():
        registry = module.Registry(None)
        for i in range(3):
            registry.hosted[i] = module.Hosted(i, i, 0, collateral=K[i], volume_usd=V[i], frozen=frozen[i])
        return registry.grants(envelope, price)

    def claims(path):
        if path.error is not None:
            return [(repr(path.error), False)]
        p = Params()
        for i, grant in path.value.items():
            yield "grant > 0", term(grant) >= 0
            yield "grant <= lam * K", term(grant * 10_000) <= term(K[i] * p.payout_per_collateral_bps)
            yield "grant <= ceiling", term(grant * 10_000) <= term(envelope * p.stream_cap_bps)
            yield "grant <= match", term(grant * 10_000 * price) <= term(V[i] * p.match_bps * FIL)
            yield "nothing for a frozen stream", z3.Not(frozen[i].term)
        yield "sum <= envelope", term(sum(path.value.values())) <= term(envelope)

    return code, given, claims


def any_grant(proof: Proof) -> None:
    """Three streams, then any number of them: scaling down is by one common factor, so the sums follow
    stream by stream. The same step bounds the sum of the shares in `share_map`."""
    proof.prove_code("grants", *grants_of_three(real_module))
    given_out, asked, part, wish, limit, total = integers("given_out asked part wish limit total")
    proof.prove("one more stream", facts(given_out * total <= asked * limit, part * total <= wish * limit),
                (given_out + part) * total <= (asked + wish) * limit)  # fmt: skip
    proof.prove("all streams", facts(total > 0, limit >= 0, asked <= total, given_out * total <= asked * limit),
                given_out <= limit)  # fmt: skip


def any_share_map(proof: Proof) -> None:
    grants, room = integers("g1 g2 g3"), integer("room")
    given = [term(g) >= 0 for g in grants] + [term(sum(grants)) <= term(room)]

    def claims(path):
        if path.error is not None:
            return [(repr(path.error), False)]
        rows = path.value
        yield "shares add up to 1", term(sum(share for _, share in rows)) == DENOM
        for wallet, share in rows:
            yield "every share is positive", term(share) > 0
            if wallet < 3:
                yield "worth at most the grant", term(share * room) <= term(grants[wallet] * DENOM)

    proof.prove_code("share map", lambda: Registry(None).share_map(dict(enumerate(grants)), room), given, claims)


def within_the_rule(before: State, now: State, _):
    was = before.registry.hosted[VAULT]
    if VAULT in now.registry.hosted:
        lasting = term(now.registry.hosted[VAULT].collateral) >= term(was.collateral)
        return [("collateral never falls while hosted", lasting), *sane(now)]
    burned = term(now.registry.burned - before.registry.burned) >= term(was.waiting())
    return [("nothing left in escrow, or it burned", z3.Or(term(was.waiting()) == 0, burned)), *sane(now)]


def more_than_backed(broken):
    def check(_):
        paid = []
        for module in (broken, real_module):
            registry = module.Registry(None)
            registry.hosted[0] = module.Hosted(0, 0, 0, collateral=100 * FIL, volume_usd=10**9)
            paid.append(registry.grants(100_000 * FIL, 441_021)[0])
        if not paid[0] > 18 * FIL >= paid[1]:
            raise ProofError(f"the loose grant does not replay: {paid}")
        return f"{paid[0] / FIL:,.0f} FIL granted on collateral that covers {paid[1] / FIL:,.0f}"

    return check


def leaves_early(broken):
    def check(_):
        out = []
        for module in (broken, real_module):
            registry, _, vault = frozen_stream(module, 90 * FIL)
            registry.ask_exit(vault, 0)
            try:
                out.append(registry.finish_exit(vault, 3, 0))
            except F02Error:
                out.append(0)
        if not out[0] > 0 or out[1]:
            raise ProofError(f"the early exit does not replay: {out}")
        return f"{out[0] / FIL:,.0f} FIL of collateral leaves while 90 FIL of payouts can still be slashed"

    return check
