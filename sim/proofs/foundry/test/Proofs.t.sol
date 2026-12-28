// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {Epoch} from "../src/Epoch.sol";
import {PendingOp, SERVICE_ID, WeightRecord, WeightRecordUpdate} from "../src/FVMRewardTypes.sol";
import {GateParamsLibrary} from "../src/GateParams.sol";
import {ONE, OpenStreamsLibrary as Open} from "../src/OpenStreams.sol";
import {CALL_ACTOR_BY_ID} from "fvm-solidity/FVMPrecompiles.sol";

interface Vm {
    function roll(uint256) external;
    function etch(address, bytes calldata) external;
    function readFileBinary(string calldata) external view returns (bytes memory);
}

Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

// ---- the interpreter against the EVM ------------------------------------------------------------------

/// One call, its arguments as integers, and what the interpreter says it does.
struct Vector {
    uint256 what;
    int256[16] a;
    uint256 outcome; // 0 returns, 1 reverts with InvalidOpenStream, 0x11 and 0x12 panic
    int256[31] b;
}

/// The compiled library. The first nine arguments are a configuration, in the order of its fields.
contract Runner {
    function run(uint256 what, int256[16] calldata a) external returns (int256[31] memory b) {
        Open.OpenStream memory open = Open.OpenStream(
            uint64(uint256(a[0])),
            a[1],
            a[2],
            a[3],
            WeightRecord(a[4], a[5], Epoch.wrap(uint64(uint256(a[6]))), a[7], a[8])
        );
        if (what == 0) {
            Open.validate(open);
        } else if (what == 1) {
            b[0] = Open.weightAt(open.consensus, _epoch(a[9]));
        } else if (what == 2) {
            _write(b, 0, Open.envelope(open.consensus, a[9], _epoch(a[10]), open.rho, open.cap));
        } else if (what == 3) {
            _write(b, 0, Open.portion(open, a[9], _epoch(a[10]), a[11]));
        } else if (what == 4) {
            b[0] = Open.validShare(a[9], a[10]) ? int256(1) : int256(0);
        } else if (what == 5) {
            _setUp(open, a);
            WeightRecordUpdate[] memory rows = Open.gateBatch(a[9], _epoch(a[10]), _epoch(a[11]));
            b[0] = int256(rows.length);
            for (uint256 i; i < rows.length; ++i) {
                b[1 + 6 * i] = int256(uint256(rows[i].id));
                _write(b, 2 + 6 * i, rows[i].record);
            }
        } else {
            revert("unknown call");
        }
    }

    /// The promotion code, on its own storage, with an f02 that accepts everything.
    function act(uint256 what, int256[16] calldata a) external {
        if (what == 10) {
            Open.OpenStream storage open = Open.getOpenStream();
            (open.id, open.rho, open.cap) = (100, a[1], a[2]);
            open.consensus = WeightRecord(a[4], a[5], _epoch(a[6]), a[7], a[8]);
        } else if (what == 11) {
            Open.promote(address(uint160(uint256(a[9]))), a[10], a[11], _epoch(a[12]));
        } else if (what == 12) {
            Open.demote(uint64(uint256(a[9])), a[10], _epoch(a[11]));
        } else if (what == 13) {
            Open.settle();
        } else if (what == 14) {
            Open.cancelPair(uint64(uint256(a[9])), PendingOp(uint256(a[10])));
        } else {
            revert("unknown call");
        }
    }

    function book() external view returns (int256[31] memory b) {
        Open.Promotions storage p = Open.promotions();
        b[0] = int256(uint256(p.highWater));
        b[1] = int256(p.active.length);
        _write(b, 2, p.pending);
        b[5] = int256(uint256(Epoch.unwrap(p.effective)));
        b[6] = p.adding ? int256(1) : int256(0);
        b[7] = int256(uint256(Epoch.unwrap(GateParamsLibrary.getGateCheckSlot().pendingWeightUntil)));
        for (uint256 i; i < p.active.length; ++i) {
            _write(b, 8 + 3 * i, p.active[i]);
        }
    }

    function _setUp(Open.OpenStream memory open, int256[16] calldata a) private {
        Open.OpenStream storage stored = Open.getOpenStream();
        (stored.id, stored.rho, stored.cap, stored.fipCap) = (open.id, open.rho, open.cap, open.fipCap);
        stored.consensus = open.consensus;
        Open.Position[] storage active = Open.promotions().active;
        while (active.length > 0) active.pop();
        for (uint256 i = 12; i < 16; ++i) {
            if (a[i] != 0) active.push(Open.Position(uint64(89 + i), address(uint160(489 + i)), a[i]));
        }
    }

    function _write(int256[31] memory b, uint256 from, WeightRecord memory r) private pure {
        (b[from], b[from + 1], b[from + 2], b[from + 3], b[from + 4]) =
        (r.vStart, r.slope, int256(uint256(Epoch.unwrap(r.tStart))), r.floor, r.cap);
    }

    function _write(int256[31] memory b, uint256 from, Open.Position memory p) private pure {
        (b[from], b[from + 1], b[from + 2]) = (int256(uint256(p.id)), int256(uint256(uint160(p.vault))), p.share);
    }

    function _epoch(int256 e) private pure returns (Epoch) {
        return Epoch.wrap(uint64(uint256(e)));
    }
}

contract SideBySideTest {
    error Differs(uint256 index, uint256 what, uint256 word, int256 evm, int256 interpreter);

    function test_TheInterpreterMatchesTheEvm() public {
        // Every actor call returns 32 zero bytes: f02's exit code for success.
        vm.etch(CALL_ACTOR_BY_ID, hex"60206000f3");
        Vector[] memory all = abi.decode(vm.readFileBinary("vectors.bin"), (Vector[]));
        require(all.length >= 1_000, "not enough vectors");
        Runner runner = new Runner();
        uint256[3] memory seen;
        for (uint256 i; i < all.length; ++i) {
            Vector memory v = all[i];
            bool stateful = v.what >= 10;
            if (v.what == 10) runner = new Runner(); // a history starts on empty storage
            if (stateful) vm.roll(uint256(v.a[15]));
            (bool ok, bytes memory out) = address(runner)
                .call(abi.encodeWithSelector(stateful ? Runner.act.selector : Runner.run.selector, v.what, v.a));
            uint256 outcome = ok ? 0 : _reason(out);
            if (outcome != v.outcome) revert Differs(i, v.what, 99, int256(outcome), int256(v.outcome));
            seen[outcome > 1 ? 2 : outcome]++;
            if (!ok && !stateful) continue;
            int256[31] memory b = stateful ? runner.book() : abi.decode(out, (int256[31]));
            for (uint256 w; w < 31; ++w) {
                if (b[w] != v.b[w]) revert Differs(i, v.what, w, b[w], v.b[w]);
            }
        }
        require(seen[0] > 100 && seen[1] > 100 && seen[2] > 100, "an outcome is hardly covered");
    }

    function _reason(bytes memory out) private pure returns (uint256) {
        bytes4 selector = bytes4(out);
        if (selector == Open.InvalidOpenStream.selector) return 1;
        if (selector == 0x4e487b71 && out.length == 36) {
            uint256 code;
            assembly ("memory-safe") {
                code := mload(add(out, 36))
            }
            return code;
        }
        return type(uint256).max;
    }
}

// ---- random histories of gates ------------------------------------------------------------------------

/// f02 as a gate sees it, driven by random callers: w1, the service stream, streams approved by FIP and
/// the open stream, whose record always comes from the library.
contract GateMachine {
    uint64 constant QUARTER = 262_974;
    uint64 constant HOLD = 20_160;

    WeightRecord public w1 = WeightRecord(0.95e18, -190_132_864_846, Epoch.wrap(6_470_280), 0.5e18, 0.95e18);
    WeightRecord public open;
    WeightRecord public waiting;
    uint64 public epoch = 6_470_280 + 3 * QUARTER;
    uint64 public lands;
    uint256 public steps;
    int256 public level = 0.1e18;
    int256 public fip;
    int256 public rho = ONE;
    int256 public cap = ONE;
    uint256 public passed;
    bool public refused;

    constructor() {
        open = _envelope(level, epoch);
    }

    function _envelope(int256 service, uint64 start) internal view virtual returns (WeightRecord memory) {
        return Open.envelope(w1, service + fip, Epoch.wrap(start), rho, cap);
    }

    function weigh(WeightRecord memory r, uint64 e) public pure returns (int256) {
        return Open.weightAt(r, Epoch.wrap(e));
    }

    function total(uint64 e) public view returns (int256) {
        return weigh(w1, e) + level + fip + weigh(open, e);
    }

    function wait(uint256 time) public {
        epoch += uint64(time % QUARTER);
        if (lands != 0 && epoch >= lands) {
            open = waiting;
            level = int256(steps + 2) * 0.05e18;
            lands = 0;
        }
    }

    /// The gate passes, up to a quarter late. f02 checks the batch at every later epoch.
    function pass(uint256 late, uint256 look) external {
        wait(late);
        if (lands != 0) wait(HOLD);
        if (lands != 0 || steps == 8) return;
        uint64 start = epoch + HOLD;
        int256 next = int256(steps + 3) * 0.05e18;
        if (weigh(w1, start) + next + fip > ONE) return; // f02 refuses this step with or without open streams
        WeightRecord memory r = _envelope(next, start);
        uint64[4] memory later = [start, start + 1, start + uint64(look % (12 * QUARTER)), type(uint32).max];
        for (uint256 i; i < 4; ++i) {
            if (weigh(w1, later[i]) + next + fip + weigh(r, later[i]) > ONE) refused = true;
        }
        (waiting, lands) = (r, start);
        ++steps;
        ++passed;
    }

    /// A FIP changes rho and cap, adds a stream of its own, or gives w1 a new ramp from today. It rewrites
    /// the open stream in the same action.
    function amend(uint256 newRho, uint256 newCap, uint256 newStream, uint256 slope, uint256 floor) external {
        if (lands != 0) wait(HOLD);
        if (lands != 0) return;
        rho = newRho % 4 == 0 ? ONE : int256(newRho % (uint256(ONE) + 1));
        cap = newCap % 4 == 0 ? ONE : int256(newCap % (uint256(ONE) + 1));
        int256 now_ = weigh(w1, epoch);
        int256 room = ONE - now_ - level - fip;
        if (newStream % 8 == 0 && room > 0) fip += int256(newStream % uint256(room)) / 4;
        if (slope % 4 == 0) {
            w1 = WeightRecord(now_, -int256(slope % 1e13), Epoch.wrap(epoch), int256(floor % uint256(now_ + 1)), now_);
        }
        open = _envelope(level, epoch);
    }
}

contract GateInvariantTest {
    GateMachine machine;

    function setUp() public virtual {
        machine = new GateMachine();
    }

    function targetContracts() public view returns (address[] memory targets) {
        targets = new address[](1);
        targets[0] = address(machine);
    }

    function invariant_TheWeightsNeverPassOne() public view {
        uint64 now_ = machine.epoch();
        uint64[4] memory epochs = [now_, now_ + 1, now_ + 262_974, type(uint32).max];
        for (uint256 i; i < 4; ++i) {
            require(machine.lands() != 0 || machine.total(epochs[i]) <= ONE, "the weights pass 1");
        }
        require(machine.total(now_) <= ONE, "the weights pass 1 now");
    }

    function invariant_TheBurnKeepsItsShare() public view {
        uint64 now_ = machine.epoch();
        (int256 a, int256 b, Epoch c, int256 d, int256 e) = machine.w1();
        int256 room = ONE - machine.weigh(WeightRecord(a, b, c, d, e), now_) - machine.level() - machine.fip();
        (a, b, c, d, e) = machine.open();
        int256 open = machine.weigh(WeightRecord(a, b, c, d, e), now_);
        require(open >= 0 && open <= machine.cap(), "outside its cap");
        require(machine.lands() != 0 || open * ONE <= room * machine.rho(), "more than rho of the room");
    }

    function invariant_NoGateIsRefused() public view {
        require(!machine.refused(), "a gate waits because of the open stream");
    }
}

/// The same machine with a slope one atto too steep. The invariants must fail on it.
contract BrokenGateMachine is GateMachine {
    function _envelope(int256 service, uint64 start) internal view override returns (WeightRecord memory r) {
        r = super._envelope(service, start);
        if (r.slope > 0) r.slope += 1;
    }
}

contract BrokenGateInvariantTest is GateInvariantTest {
    function setUp() public override {
        machine = new BrokenGateMachine();
    }
}
