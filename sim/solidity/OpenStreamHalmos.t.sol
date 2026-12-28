// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {Test} from "forge-std/Test.sol";
import {Epoch} from "../src/lib/Epoch.sol";
import {SERVICE_ID, WeightRecord, WeightRecordUpdate} from "../src/lib/FVMRewardTypes.sol";
import {ONE, OpenStreamsLibrary as Open} from "../src/lib/OpenStreams.sol";

/// Uses the same storage and record constructors as the SWA proxy. Symbolic checks
/// cover these domains only. The separate gate tests exercise actual f02 calls.
contract OpenStreamHalmos is Test {
    uint64 constant ANCHOR = 6_996_228; // SRA.quarterStart(2)
    uint64 constant START = ANCHOR + 8_640 + 20_160 + 20_160;

    function setUp() public {
        Open.OpenStream storage open = Open.getOpenStream();
        open.id = 100;
        open.rho = ONE / 2;
        open.cap = ONE / 20;
        open.consensus = WeightRecord(0.95e18, -190_132_864_846, Epoch.wrap(6_470_280), ONE / 2, 0.95e18);
        Open.promotions().active.push(Open.Position(101, address(1), ONE / 5));
    }

    function check_ServiceRecord(uint8 step, uint64 anchor) public view {
        vm.assume(step >= 1 && step <= 8 && anchor <= uint64(type(int64).max));
        int256 level = (int256(uint256(step)) + 2) * 0.05e18;
        WeightRecordUpdate[] memory batch = Open.gateBatch(level, Epoch.wrap(anchor), Epoch.wrap(START));
        assert(batch.length == 3 && batch[0].id == SERVICE_ID);
        WeightRecord memory service = batch[0].record;
        assert(service.vStart == level && service.slope == 0 && Epoch.unwrap(service.tStart) == anchor);
        assert(service.floor == level && service.cap == level);
    }

    function check_ConsensusFloor(uint64 epoch) public view {
        int256 w = Open.weightAt(Open.getOpenStream().consensus, Epoch.wrap(epoch));
        assert(w >= ONE / 2 && w <= 0.95e18);
    }

    /// Entire future of the Q2 step, including both cap crossings and the w1 floor.
    function check_TotalWithPromotion(uint64 epoch) public view {
        vm.assume(epoch >= START);
        Epoch e = Epoch.wrap(epoch);
        WeightRecordUpdate[] memory batch = Open.gateBatch(0.15e18, Epoch.wrap(ANCHOR), Epoch.wrap(START));
        int256 consensus = Open.weightAt(Open.getOpenStream().consensus, e);
        int256 service = Open.weightAt(batch[0].record, e);
        int256 host = Open.weightAt(batch[1].record, e);
        int256 own = Open.weightAt(batch[2].record, e);
        assert(batch[1].id == 100 && batch[2].id == 101);
        assert(own > 0 && host > 0 && own + host <= ONE / 20);
        assert(consensus + service + host + own <= ONE);
    }

    /// Stress the same gate at full residual lending with no five-point ceiling.
    function check_TotalAtFullLending(uint64 epoch) public {
        vm.assume(epoch >= START);
        Epoch e = Epoch.wrap(epoch);
        Open.OpenStream storage open = Open.getOpenStream();
        open.rho = ONE;
        open.cap = ONE;
        WeightRecordUpdate[] memory batch = Open.gateBatch(0.15e18, Epoch.wrap(ANCHOR), Epoch.wrap(START));
        int256 total = Open.weightAt(open.consensus, e) + Open.weightAt(batch[0].record, e);
        assert(total + Open.weightAt(batch[1].record, e) + Open.weightAt(batch[2].record, e) <= ONE);
        open.rho = ONE / 2;
        open.cap = ONE / 20;
    }

    function check_NoRegistrationAtZero(address vault) public {
        vm.assume(vault != address(0));
        Open.Promotions storage book = Open.promotions();
        uint64 previous = book.highWater;
        uint64 id = Open.promote(vault, ONE / 10, ONE / 2, Epoch.wrap(8_886_006));
        assert(id == 0 && book.pending.id == 0 && book.highWater == previous);
    }

    function check_ZeroCapacity(uint64 epoch) public view {
        vm.assume(epoch >= 8_886_006);
        Epoch e = Epoch.wrap(epoch);
        WeightRecordUpdate[] memory batch = Open.gateBatch(ONE / 2, Epoch.wrap(0), e);
        assert(Open.weightAt(Open.getOpenStream().consensus, e) == ONE / 2);
        assert(Open.weightAt(batch[0].record, e) == ONE / 2);
        assert(batch[1].record.cap == 0 && batch[2].record.cap == 0);
    }

    /// Increasing the existing allocation cannot expand the eligible set.
    function check_PromotionBounds(uint64 used, uint64 more, uint64 fraction) public pure {
        int256 before = int256(uint256(used));
        int256 after_ = before + int256(uint256(more));
        int256 share = int256(uint256(fraction));
        assert(Open.validShare(before, share) == (share >= ONE / 10 && share <= ONE / 4 && before + share <= ONE / 2));
        if (Open.validShare(after_, share)) {
            assert(Open.validShare(before, share));
            assert(share >= ONE / 10 && share <= ONE / 4 && after_ + share <= ONE / 2);
        }
    }

    /// Compare both policy endpoints at any epoch after the Q2 step. Arbitrary
    /// intermediate shares are also compared by the Foundry fuzzer below.
    function check_MonotoneEndpoints(uint64 epoch) public view {
        vm.assume(epoch >= START);
        Open.OpenStream storage open = Open.getOpenStream();
        WeightRecord memory x = Open.portion(open, 0.15e18, Epoch.wrap(START), ONE / 10);
        WeightRecord memory y = Open.portion(open, 0.15e18, Epoch.wrap(START), ONE / 4);
        int256 wx = Open.weightAt(x, Epoch.wrap(epoch));
        int256 wy = Open.weightAt(y, Epoch.wrap(epoch));
        assert(open.id == 100 && wx > 0 && wx < wy);
    }

    /// F1: when a gate lands before a future w1 ramp begins, open stays flat until w1.tStart.
    function check_PreRampWaitsForConsensus(uint64 start, uint64 ahead) public pure {
        uint64 futureRamp = START + 60 * 2_880;
        vm.assume(start < futureRamp && ahead <= type(uint64).max - start);
        WeightRecord memory w1 = WeightRecord(0.84e18, -190_132_864_846, Epoch.wrap(futureRamp), ONE / 2, 0.84e18);
        WeightRecord memory r = Open.envelope(w1, 0.15e18, Epoch.wrap(start), ONE / 2, ONE / 20);
        assert(Epoch.unwrap(r.tStart) == futureRamp && r.slope > 0 && r.vStart > 0);
        Epoch e = Epoch.wrap(start + ahead);
        int256 cw = Open.weightAt(w1, e);
        int256 ow = Open.weightAt(r, e);
        assert(ow >= r.vStart && ow <= ONE / 20);
        assert(cw + 0.15e18 + ow <= ONE);
        assert(ow * ONE <= (ONE - cw - 0.15e18) * (ONE / 2));
    }

    function validateExternal(Open.OpenStream memory open) external pure {
        Open.validate(open);
    }

    /// F4: validate rejects every consensus slope steeper than -ONE before it can enter storage.
    function check_ValidateRejectsSteepSlope(int256 slope) public view {
        vm.assume(slope < -ONE);
        Open.OpenStream memory open = Open.getOpenStream();
        open.consensus.slope = slope;
        try this.validateExternal(open) {
            assert(false);
        } catch (bytes memory reason) {
            assert(bytes4(reason) == Open.InvalidOpenStream.selector);
        }
    }

    function _compareRecords(uint64 smaller, uint64 larger) private view {
        int256 a = int256(uint256(smaller));
        int256 b = int256(uint256(larger));
        vm.assume(a >= ONE / 10 && a <= b && b <= ONE / 4);
        Open.OpenStream storage open = Open.getOpenStream();
        WeightRecord memory x = Open.portion(open, 0.15e18, Epoch.wrap(START), a);
        WeightRecord memory y = Open.portion(open, 0.15e18, Epoch.wrap(START), b);
        assert(open.id == 100 && x.vStart > 0 && x.vStart <= y.vStart && x.slope <= y.slope && x.cap <= y.cap);
    }

    // Foundry does not discover check_* functions. Also exercise them in its fuzzer.
    function testFuzz_GateProperties(uint64 epoch, uint64 a, uint64 b, uint8 step) public {
        check_ServiceRecord(step % 8 + 1, epoch >> 1);
        check_ConsensusFloor(epoch);
        check_TotalWithPromotion(epoch < START ? START : epoch);
        check_TotalAtFullLending(epoch < START ? START : epoch);
        check_NoRegistrationAtZero(address(uint160(uint256(a) + 1)));
        check_ZeroCapacity(epoch < 8_886_006 ? 8_886_006 : epoch);
        check_PromotionBounds(a % 0.5e18, b % 0.1e18, 0.1e18 + epoch % 0.15e18);
        uint64 x = 0.1e18 + a % 0.15e18;
        uint64 y = 0.1e18 + b % 0.15e18;
        check_MonotoneEndpoints(epoch < START ? START : epoch);
        uint64 preStart = epoch % (START + 60 * 2_880);
        check_PreRampWaitsForConsensus(preStart, a % (type(uint64).max - preStart));
        check_ValidateRejectsSteepSlope(-ONE - 1 - int256(uint256(a)));
        _compareRecords(x < y ? x : y, x < y ? y : x);
    }
}
