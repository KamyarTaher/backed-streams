// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {USR_ILLEGAL_ARGUMENT} from "fvm-solidity/FVMErrors.sol";
import {BURN_ADDRESS} from "fvm-solidity/FVMActors.sol";

import {SWATestBase} from "./SWATestBase.sol";
import {MockRewardWireTest} from "./mocks/MockRewardWireTest.sol";
import {EnvelopeVectors, Vector} from "./EnvelopeVectors.sol";
import {MockState, StreamView} from "./mocks/FVMRewardActor.sol";
import {StreamWeightActor} from "../src/StreamWeightActor.sol";
import {IServiceRewardsActor} from "../src/interfaces/IServiceRewardsActor.sol";
import {Epoch} from "../src/lib/Epoch.sol";
import {FixedU18} from "../src/lib/FixedU18.sol";
import {FVMRewards} from "../src/lib/FVMRewards.sol";
import {PendingOp, SERVICE_ID, Share, WeightRecord} from "../src/lib/FVMRewardTypes.sol";
import {ONE, OpenStreamsLibrary} from "../src/lib/OpenStreams.sol";

/// Stands in for the Open Stream Registry, the designated writer of the open stream.
contract Registry {
    // Certified normalized shares stand in for the registry's quarterly decisions.
    // No owner approval of individual slots. A closure overrides minimum tenure.
    mapping(address => uint64) last;
    mapping(address => uint64) streak;
    mapping(address => int256) minimum;

    function observe(address vault, uint64 q, int256 fraction) external {
        if (last[vault] + 1 != q || fraction < ONE / 10) streak[vault] = 0;
        last[vault] = q;
        if (fraction >= ONE / 10) {
            if (streak[vault] == 0 || fraction < minimum[vault]) minimum[vault] = fraction;
            ++streak[vault];
        }
    }

    function route(StreamWeightActor swa, address vault) external returns (uint64) {
        require(streak[vault] >= 4);
        return swa.promote(vault, minimum[vault]);
    }

    function close(StreamWeightActor swa, uint64 id) external {
        swa.demote(id);
    }

    function install(uint64 id, Share[] calldata shares) external {
        FVMRewards.setShares(id, shares);
    }
}

/// The two mainnet streams with their mainnet records, and an open stream that borrows the residual.
contract OpenStreamGateTest is SWATestBase {
    uint64 constant CONSENSUS_ID = 1;
    uint64 constant OPEN_ID = 100;
    uint64 constant ACTIVATION = 6_470_280;
    uint64 constant QUARTER = 262_974;
    uint64 constant HOLD_EPOCHS = 20_160;
    int256 constant SLOPE = 190_132_864_846;
    address constant VAULT = address(0xA11CE);

    Registry registry;
    IServiceRewardsActor sra;

    function setUp() public override {
        super.setUp();
        registry = new Registry();
        sra = IServiceRewardsActor(makeAddr("sra"));
        vm.roll(ACTIVATION - HOLD_EPOCHS);
        _both(
            abi.encodeWithSignature(
                "registerStream(uint64,(int256,int256,uint64,int256,int256),uint64)", CONSENSUS_ID, _w1(), ACTIVATION
            )
        );
        _register(
            SERVICE_ID,
            WeightRecord(0.05e18, SLOPE, Epoch.wrap(ACTIVATION), 0.05e18, 0.1e18),
            WRITER,
            WRITER,
            ACTIVATION
        );
        vm.roll(_gateOpen(2));
        _gate(2, false);
    }

    // ---- helpers -------------------------------------------------------------------------------

    function _w1() internal pure returns (WeightRecord memory) {
        return WeightRecord(0.95e18, -SLOPE, Epoch.wrap(ACTIVATION), 0.5e18, 0.95e18);
    }

    function _gateOpen(uint64 quarter) internal pure returns (uint64) {
        return ACTIVATION + quarter * QUARTER + 8_640 + 20_160;
    }

    function _both(bytes memory call_) internal {
        vm.prank(owner1);
        (bool ok,) = address(actor).call(call_);
        assertTrue(ok, "first approval");
        vm.prank(owner2);
        (ok,) = address(actor).call(call_);
        assertTrue(ok, "second approval");
    }

    function _shareTo(address wallet) internal pure returns (Share[] memory shares) {
        shares = new Share[](1);
        shares[0] = Share(wallet, FixedU18.wrap(1e18));
    }

    function _register(uint64 id, WeightRecord memory r, address writer, address wallet, uint64 activation) internal {
        vm.prank(owner1);
        actor.registerStream(id, r, writer, _shareTo(wallet), activation);
        vm.prank(owner2);
        actor.registerStream(id, r, writer, _shareTo(wallet), activation);
    }

    /// Runs the check for `quarter` with a volume that clears every target, or none.
    function _gate(uint64 quarter, bool passes) internal {
        vm.mockCall(
            address(sra),
            abi.encodeWithSelector(IServiceRewardsActor.aggregatedFilecoinPayVolume.selector, quarter),
            abi.encode(FixedU18.wrap(passes ? 1e30 : 0))
        );
        vm.mockCall(
            address(sra),
            abi.encodeWithSelector(IServiceRewardsActor.quarterStart.selector, quarter),
            abi.encode(Epoch.wrap(ACTIVATION + quarter * QUARTER))
        );
        vm.mockCall(
            address(sra),
            abi.encodeWithSelector(IServiceRewardsActor.quarterStart.selector, quarter + 1),
            abi.encode(Epoch.wrap(ACTIVATION + (quarter + 1) * QUARTER))
        );
        actor.quarterlyGateCheck();
    }

    function _setOpen(OpenStreamsLibrary.OpenStream memory open, uint64 start) internal {
        vm.prank(owner1);
        actor.setOpenStream(open);
        vm.prank(owner2);
        actor.setOpenStream(open);
        vm.roll(start);
        actor.setOpenStream(open); // the hold has passed: anyone can complete it
    }

    /// Registers the open stream with the whole residual, right after the check of Q2.
    function _openStream(bool taughtToTheGate) internal {
        uint64 start = uint64(vm.getBlockNumber()) + HOLD_EPOCHS;
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), 0.1e18, Epoch.wrap(start), ONE, ONE);
        _register(OPEN_ID, r, address(registry), VAULT, start);
        if (taughtToTheGate) {
            _setOpen(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, 0, _w1()), start);
        }
        vm.roll(start);
        rewardActor().mockSettle();
    }

    function _weight(uint64 id) internal view returns (int256) {
        MockState memory s = rewardActor().mockState();
        for (uint256 i = 0; i < s.streams.length; i++) {
            if (s.streams[i].id == id) return s.streams[i].weight;
        }
        return 0;
    }

    function _total() internal view returns (int256) {
        return _weight(CONSENSUS_ID) + _weight(SERVICE_ID) + _weight(OPEN_ID);
    }

    // ---- the gate --------------------------------------------------------------------------------

    /// What FIP-0118 section 3.1.1 warns about, on the contract as deployed.
    function test_TodaysBatchRevertsOnceAStreamUsesTheResidual() public {
        _openStream(false);
        vm.roll(_gateOpen(3));
        vm.expectRevert(
            abi.encodeWithSelector(FVMRewards.StepWeightRecordsFailed.selector, int256(uint256(USR_ILLEGAL_ARGUMENT)))
        );
        this.gateFromOutside(3);
    }

    function gateFromOutside(uint64 quarter) external {
        _gate(quarter, true);
    }

    function test_TheGateLandsWhenItsBatchLowersTheOpenStream() public {
        _openStream(true);
        vm.roll(_gateOpen(3));
        _gate(3, true);
        vm.roll(_gateOpen(3) + HOLD_EPOCHS - 1);
        int256 before = _weight(OPEN_ID);
        vm.roll(_gateOpen(3) + HOLD_EPOCHS);
        rewardActor().mockSettle();
        assertEq(_weight(SERVICE_ID), 0.15e18);
        assertGt(before - _weight(OPEN_ID), 0.0499e18, "the open stream gives the step back");
        assertLe(_total(), ONE);
    }

    /// All eight steps with the whole residual lent out, and one missed quarter on the way.
    function test_EveryStepLandsAndTheWeightsNeverPassOne() public {
        _openStream(true);
        uint64 steps;
        for (uint64 q = 3; q <= 11; q++) {
            vm.roll(_gateOpen(q));
            bool passes = q != 5;
            _gate(q, passes);
            if (passes) steps++;
            for (uint64 d = 0; d <= 4; d++) {
                vm.roll(_gateOpen(q) + HOLD_EPOCHS + d * 60_000);
                rewardActor().mockSettle();
                assertLe(_total(), ONE);
            }
            assertEq(_weight(SERVICE_ID), 0.1e18 + int256(uint256(steps)) * 0.05e18);
        }
        assertEq(steps, 8);
        assertEq(_weight(OPEN_ID), 0, "nothing is left to lend at 50/50");
    }

    // ---- automatic promotion on the proxy, using Solstice's real FVMRewards encoder ----

    function _row(uint64 id) internal view returns (StreamView memory row) {
        MockState memory state = rewardActor().mockState();
        for (uint256 i; i < state.streams.length; ++i) {
            if (state.streams[i].id == id) return state.streams[i];
        }
    }

    function _settle(uint64 epoch) internal {
        vm.roll(epoch);
        rewardActor().mockSettle();
    }

    function _migrate() internal returns (uint64 start) {
        // SPEC section 8. Zero weight with f099, then held configuration, then a held weight.
        uint64 live = _activation();
        _register(OPEN_ID, WeightRecord(0, 0, Epoch.wrap(live), 0, 0), address(registry), BURN_ADDRESS, live);
        _settle(live);
        assertEq(_row(OPEN_ID).id, OPEN_ID);
        assertEq(_weight(OPEN_ID), 0);
        _both(abi.encodeCall(actor.setPromotionRegistry, (address(registry))));
        _setOpen(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE / 2, ONE / 20, 0, _w1()), live + HOLD_EPOCHS);
        actor.setPromotionRegistry(address(registry));
        start = _activation();
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), 0.1e18, Epoch.wrap(start), ONE / 2, ONE / 20);
        _both(abi.encodeCall(actor.setWeightRecords, (_singleWeightRecord(OPEN_ID, r))));
        _settle(start);
        assertGt(_weight(OPEN_ID), 0);
    }

    function _landGate(uint64 q) internal {
        vm.roll(_gateOpen(q));
        _gate(q, true);
        _settle(_gateOpen(q) + HOLD_EPOCHS);
        StreamView memory service = _row(SERVICE_ID);
        int256 level = 0.1e18 + int256(uint256(q - 2)) * 0.05e18; // Q2 missed
        assertEq(service.weightRecord.vStart, level);
        assertEq(service.weightRecord.slope, 0);
        assertEq(Epoch.unwrap(service.weightRecord.tStart), ACTIVATION + q * QUARTER);
        assertEq(service.weightRecord.floor, level);
        assertEq(service.weightRecord.cap, level);
    }

    function _qualified() internal {
        uint64 start = _migrate();
        Share[] memory hosted = new Share[](3);
        hosted[0] = Share(VAULT, FixedU18.wrap(0.2e18));
        hosted[1] = Share(address(0xB0B), FixedU18.wrap(0.1e18));
        hosted[2] = Share(BURN_ADDRESS, FixedU18.wrap(0.7e18));
        registry.install(OPEN_ID, hosted);
        for (uint64 q = 3; q <= 6; ++q) {
            _landGate(q);
            _settle(start + (q - 2) * QUARTER);
            registry.observe(VAULT, q, ONE / 5);
            registry.observe(address(0xB0B), q, ONE / 10);
        }
    }

    function _place(address vault) internal returns (uint64 id) {
        uint64 due = _activation();
        id = registry.route(actor, vault);
        assertGt(id, OPEN_ID);
        MockState memory state = rewardActor().mockState();
        assertEq(state.pendingWritesQueue.length, 2);
        assertEq(state.pendingWritesQueue[0].effectiveEpoch, due);
        assertEq(state.pendingWritesQueue[1].effectiveEpoch, due);
        _settle(due - 1);
        assertEq(_row(id).id, 0);
        _settle(due);
        StreamView memory row = _row(id);
        assertEq(row.id, id);
        assertEq(row.writer, address(registry));
        assertEq(row.shares[0].wallet, vault);
        assertEq(Epoch.unwrap(row.weightRecord.tStart), due);
        assertGt(row.weight, 0);
        assertLe(_total() + row.weight, ONE);
    }

    function test_PromotionRewardClosureReuseAndExhaustion() public {
        _qualified();
        uint64 id = _place(VAULT);
        Share[] memory remaining = new Share[](2);
        remaining[0] = Share(address(0xB0B), FixedU18.wrap(0.125e18)); // 10% of whole / 80% still hosted
        remaining[1] = Share(BURN_ADDRESS, FixedU18.wrap(0.875e18));
        registry.install(OPEN_ID, remaining);
        _landGate(7);
        assertEq(Epoch.unwrap(_row(id).weightRecord.tStart), _gateOpen(7) + HOLD_EPOCHS);
        rewardActor().mockAwardBlockReward(1 ether);
        uint256 earned = _row(id).accrued;
        assertEq(earned, uint256(_weight(id)));
        assertGt(earned, 0);
        assertLe(_total() + _weight(id), ONE);

        // A closed vault can claim its final award after removal, even with a new occupant.
        uint64 due = _activation();
        registry.close(actor, id);
        _settle(due - 1);
        assertGt(_weight(id), 0);
        _settle(due);
        assertEq(_row(id).id, 0);
        assertEq(rewardActor().mockState().streams.length, 3);
        assertEq(rewardActor().getTombstonePayable(id).length, 1);
        uint64 fresh = _place(address(0xB0B));
        assertGt(fresh, id);
        registry.install(OPEN_ID, _shareTo(BURN_ADDRESS));
        address[] memory wallets = new address[](1);
        wallets[0] = VAULT;
        uint256 oldBalance = VAULT.balance;
        assertEq(FVMRewards.claim(id, wallets)[0], earned);
        assertEq(VAULT.balance - oldBalance, earned);
        assertEq(rewardActor().mockState().tombstones.length, 0);

        for (uint64 q = 8; q <= 10; ++q) {
            _landGate(q);
            assertLe(_total() + _weight(fresh), ONE);
        }
        assertEq(_weight(CONSENSUS_ID), ONE / 2);
        assertEq(_weight(SERVICE_ID), ONE / 2);
        assertEq(_weight(OPEN_ID), 0);
        assertEq(_weight(fresh), 0);
        assertEq(ONE - _total(), 0);
        uint256 serviceBefore = _row(SERVICE_ID).accrued;
        (uint256 miner, uint256 explicitAward, uint256 burn) = rewardActor().mockAwardBlockReward(1 ether);
        assertEq(miner, 0.5 ether);
        assertEq(explicitAward, 0.5 ether);
        assertEq(_row(SERVICE_ID).accrued - serviceBefore, explicitAward);
        assertEq(_row(fresh).accrued, 0);
        assertEq(burn, 0);
        vm.prank(address(registry));
        assertEq(actor.promote(address(0xCAFE), ONE / 10), 0);
        assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);
        registry.close(actor, fresh);
        _settle(_activation());
        assertEq(_row(fresh).id, 0);
        assertEq(_weight(SERVICE_ID), ONE / 2);
        assertEq(_total(), ONE);
        assertEq(rewardActor().mockState().streams.length, 3);
    }

    function test_BothVetoPathsUndoThePairAndRetireTheId() public {
        _qualified();
        uint64 skipped = registry.route(actor, VAULT);
        vm.prank(owner1);
        actor.cancelPending(skipped, PendingOp.REGISTER);
        assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);
        uint64 id = _place(VAULT);
        assertGt(id, skipped);
        registry.close(actor, id);
        vm.prank(owner2);
        actor.cancelPendingWeight(PendingOp.SET_WEIGHT);
        assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);
        _landGate(7);
        assertGt(_weight(id), 0);
        assertEq(Epoch.unwrap(_row(id).weightRecord.tStart), _gateOpen(7) + HOLD_EPOCHS);
        assertLe(_total() + _weight(id), ONE);
    }

    function test_ThreePromotionsRideTheGateAndReleaseTheMiddleSlot() public {
        _qualified();
        uint64 first = _place(VAULT);
        uint64 middle = _place(address(0xB0B));
        vm.prank(address(registry));
        uint64 last = actor.promote(address(0xCAFE), ONE / 10);
        _settle(_activation());
        assertEq(rewardActor().mockState().streams.length, 6);
        vm.prank(address(registry));
        vm.expectRevert(OpenStreamsLibrary.InvalidOpenStream.selector);
        actor.promote(address(0xD00D), ONE / 10);
        _landGate(7);
        assertLe(_total() + _weight(first) + _weight(middle) + _weight(last), ONE);
        registry.close(actor, middle);
        _settle(_activation());
        vm.prank(address(registry));
        uint64 next = actor.promote(address(0xD00D), ONE / 5);
        assertGt(next, last);
        _settle(_activation());
        _landGate(8);
        assertEq(_row(middle).id, 0);
        assertGt(_weight(first), 0);
        assertGt(_weight(last), 0);
        assertGt(_weight(next), 0);
        assertLe(_total() + _weight(first) + _weight(last) + _weight(next), ONE);
        assertEq(rewardActor().mockState().streams.length, 6);
    }

    function test_RegistryOnlyAndPromotionBounds() public {
        _migrate();
        vm.expectRevert(OpenStreamsLibrary.InvalidOpenStream.selector);
        actor.promote(VAULT, ONE / 10);
        vm.prank(address(registry));
        vm.expectRevert(OpenStreamsLibrary.InvalidOpenStream.selector);
        actor.promote(VAULT, ONE / 4 + 1);
        vm.roll(ACTIVATION + 3 * QUARTER - HOLD_EPOCHS);
        vm.prank(address(registry));
        vm.expectRevert(OpenStreamsLibrary.InvalidOpenStream.selector);
        actor.promote(VAULT, ONE / 5);
    }

    function test_PromotionSlot() public pure {
        OpenStreamsLibrary.Promotions storage s = OpenStreamsLibrary.promotions();
        bytes32 slot;
        assembly { slot := s.slot }
        bytes32 id = keccak256(bytes("Solstice.Promotions"));
        assertEq(slot, keccak256(abi.encode(uint256(id) - 1)) & ~bytes32(uint256(0xff)));
    }

    // ---- the share map ------------------------------------------------------------------------------

    function test_NamingF099StopsTheMoneyInTheSameMessage() public {
        _openStream(true);
        vm.roll(vm.getBlockNumber() + 1_000);
        (, uint256 before,) = rewardActor().mockAwardBlockReward(1 ether);
        registry.install(OPEN_ID, _shareTo(BURN_ADDRESS));
        (, uint256 later, uint256 burned) = rewardActor().mockAwardBlockReward(1 ether);
        uint256 open = uint256(_weight(OPEN_ID));
        assertGt(open, 0);
        assertApproxEqAbs(before - later, open, 2);
        assertGe(burned, open);
    }

    // ---- storage --------------------------------------------------------------------------------------

    /// Same pin as test/StorageSlots.t.sol: the literal must be the ERC-7201 slot of its namespace.
    function test_OpenStreamSlot() public pure {
        OpenStreamsLibrary.OpenStream storage s = OpenStreamsLibrary.getOpenStream();
        bytes32 slot;
        assembly {
            slot := s.slot
        }
        bytes32 id = keccak256(bytes("Solstice.OpenStream"));
        assertEq(slot, keccak256(abi.encode(uint256(id) - 1)) & ~bytes32(uint256(0xff)));
    }

    // ---- the envelope ---------------------------------------------------------------------------------

    function test_PythonAndSolidityAgree() public pure {
        Vector[] memory v = EnvelopeVectors.all();
        for (uint256 i = 0; i < v.length; i++) {
            WeightRecord memory r =
                OpenStreamsLibrary.envelope(_w1(), v[i].taken, Epoch.wrap(v[i].start), v[i].rho, v[i].cap);
            assertEq(r.vStart, v[i].vStart);
            assertEq(r.slope, v[i].slope);
            assertEq(Epoch.unwrap(r.tStart), v[i].start);
            assertEq(r.floor, v[i].floor);
            assertEq(r.cap, v[i].top);
        }
    }

    function testFuzz_EnvelopeStaysUnderItsShare(uint256 rho, uint256 cap, uint8 steps, uint32 wait, uint32 ahead)
        public
        pure
    {
        int256 share = int256(bound(rho, 0, 1e18));
        int256 top = int256(bound(cap, 0, 1e18));
        int256 taken = 0.1e18 + int256(uint256(steps % 9)) * 0.05e18;
        Epoch start = Epoch.wrap(ACTIVATION + QUARTER + wait % (12 * QUARTER));
        int256 room = ONE - OpenStreamsLibrary.weightAt(_w1(), start) - taken;
        vm.assume(room >= 0);
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), taken, start, share, top);
        Epoch later = start + Epoch.wrap(ahead);
        int256 residual = ONE - OpenStreamsLibrary.weightAt(_w1(), later) - taken;
        assertLe(OpenStreamsLibrary.weightAt(r, later) * ONE, residual * share);
        assertLe(OpenStreamsLibrary.weightAt(r, later), top);
        assertTrue(r.floor <= r.vStart && r.vStart <= r.cap);
    }

    // ---- hardening: validation, FIP stream priority, absent-stream fallback, negative room ----------

    function test_SetOpenStreamRejectsInvalidParams() public {
        OpenStreamsLibrary.OpenStream[11] memory bad = [
            OpenStreamsLibrary.OpenStream(1, ONE, ONE, 0, _w1()), // consensus id collision
            OpenStreamsLibrary.OpenStream(SERVICE_ID, ONE, ONE, 0, _w1()), // service id collision
            OpenStreamsLibrary.OpenStream(99, ONE, ONE, 0, _w1()), // reserved for FIP streams
            OpenStreamsLibrary.OpenStream(OPEN_ID, ONE + 1, ONE, 0, _w1()), // rho > 1
            OpenStreamsLibrary.OpenStream(OPEN_ID, -1, ONE, 0, _w1()), // rho < 0
            OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE + 1, 0, _w1()), // cap > 1
            OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, ONE + 1, _w1()), // fipCap > 1
            OpenStreamsLibrary.OpenStream(
                OPEN_ID, ONE, ONE, 0, WeightRecord(0.5e18, 1, Epoch.wrap(ACTIVATION), 0.5e18, 0.9e18)
            ), // rising consensus breaks proof
            OpenStreamsLibrary.OpenStream(
                OPEN_ID, ONE, ONE, 0, WeightRecord(0.5e18, -ONE - 1, Epoch.wrap(ACTIVATION), 0.5e18, 0.9e18)
            ), // slope < -ONE rejected (F4)
            OpenStreamsLibrary.OpenStream(
                OPEN_ID, ONE, ONE, 0, WeightRecord(0.5e18, type(int256).min, Epoch.wrap(ACTIVATION), 0.5e18, 0.9e18)
            ), // extreme negative slope would overflow envelope (F4)
            OpenStreamsLibrary.OpenStream(
                OPEN_ID, ONE, ONE, 0, WeightRecord(0.6e18, 0, Epoch.wrap(ACTIVATION), 0.7e18, 0.5e18)
            ) // floor > cap
        ];
        for (uint256 i = 0; i < bad.length; i++) {
            vm.prank(owner1);
            vm.expectRevert(OpenStreamsLibrary.InvalidOpenStream.selector);
            actor.setOpenStream(bad[i]);
        }
        // Boundary slope == -ONE is valid and builds an envelope without overflow.
        OpenStreamsLibrary.OpenStream memory boundary = OpenStreamsLibrary.OpenStream(
            OPEN_ID, ONE / 2, ONE / 20, 0, WeightRecord(0.8e18, -ONE, Epoch.wrap(ACTIVATION), 0.5e18, 0.8e18)
        );
        OpenStreamsLibrary.validate(boundary);
        WeightRecord memory env = OpenStreamsLibrary.portion(boundary, 0.15e18, Epoch.wrap(ACTIVATION), ONE);
        assertEq(env.vStart, 0.025e18);
        assertEq(env.slope, ONE / 2);
        assertEq(env.cap, ONE / 20);
        // id == 0 cleanly disables the feature even with zeroed fields
        OpenStreamsLibrary.OpenStream memory off;
        _setOpen(off, uint64(vm.getBlockNumber()) + HOLD_EPOCHS);
    }

    /// F1: a gate landing before a future w1 ramp begins must delay the open ramp until w1.tStart.
    function test_GateBeforeFutureConsensusRampWaitsAndLands() public {
        uint64 live = uint64(vm.getBlockNumber()) + HOLD_EPOCHS;
        uint64 gate3 = _gateOpen(3);
        uint64 start3 = gate3 + HOLD_EPOCHS;
        uint64 futureRamp = start3 + 60 * 2_880;
        WeightRecord memory futureW1 = WeightRecord(0.84e18, -SLOPE, Epoch.wrap(futureRamp), 0.5e18, 0.84e18);

        _register(OPEN_ID, WeightRecord(0.03e18, 0, Epoch.wrap(live), 0.03e18, 0.03e18), address(registry), VAULT, live);
        _both(abi.encodeCall(actor.setWeightRecords, (_singleWeightRecord(CONSENSUS_ID, futureW1))));
        _setOpen(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE / 2, ONE / 20, 0, futureW1), live);
        _settle(live);
        assertEq(_weight(CONSENSUS_ID), 0.84e18);
        assertEq(_weight(OPEN_ID), 0.03e18);

        vm.roll(gate3);
        _gate(3, true);
        _settle(start3);
        assertEq(_weight(SERVICE_ID), 0.15e18);
        assertEq(Epoch.unwrap(_row(OPEN_ID).weightRecord.tStart), futureRamp);
        assertEq(_row(OPEN_ID).weightRecord.slope, SLOPE / 2);
        assertEq(_weight(OPEN_ID), 0.005e18);
        assertLe(_total(), ONE);

        _settle(futureRamp - 1);
        assertEq(_weight(OPEN_ID), 0.005e18);
        assertLe(_total(), ONE);

        _settle(futureRamp + 100_000);
        assertGt(_weight(OPEN_ID), 0.005e18);
        assertLe(_total(), ONE);
    }

    function test_FipStreamCoexistsViaFipCap() public {
        uint64 start = uint64(vm.getBlockNumber()) + HOLD_EPOCHS;
        int256 fipWeight = 0.02e18;
        _register(3, WeightRecord(fipWeight, 0, Epoch.wrap(start), fipWeight, fipWeight), WRITER, WRITER, start);
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), 0.1e18 + fipWeight, Epoch.wrap(start), ONE, ONE);
        _register(OPEN_ID, r, address(registry), VAULT, start);
        _setOpen(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, fipWeight, _w1()), start);
        vm.roll(start);
        rewardActor().mockSettle();

        for (uint64 q = 3; q <= 9; q++) {
            vm.roll(_gateOpen(q));
            _gate(q, true);
            vm.roll(_gateOpen(q) + HOLD_EPOCHS);
            rewardActor().mockSettle();
            assertEq(_weight(3), fipWeight);
            assertLe(_total() + _weight(3), ONE);
        }
    }

    function test_MissingOrCancelledOpenStreamDoesNotBrickGate() public {
        uint64 start = uint64(vm.getBlockNumber()) + HOLD_EPOCHS;
        // Register stream 100, configure open stream, then one multisig unilaterally cancels registration.
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), 0.1e18, Epoch.wrap(start), ONE, ONE);
        _register(OPEN_ID, r, address(registry), VAULT, start);
        _setOpen(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, 0, _w1()), start);
        // Cancel before start would work; also test configuring setOpenStream while stream 100 was never registered:
        vm.roll(start);
        rewardActor().mockSettle();
        // Now configure pointing to a nonexistent id 101 (simulating SPEC migration gap or vetoed registration).
        _setOpen(OpenStreamsLibrary.OpenStream(101, ONE, ONE, 0, _w1()), start + HOLD_EPOCHS);
        // Remove stream 100 so only nonexistent 101 is configured
        vm.prank(owner1);
        actor.removeStream(OPEN_ID);
        vm.prank(owner2);
        actor.removeStream(OPEN_ID);
        vm.roll(_gateOpen(3));
        _gate(3, true);
        vm.roll(_gateOpen(3) + HOLD_EPOCHS);
        rewardActor().mockSettle();
        assertEq(_weight(SERVICE_ID), 0.15e18);
    }

    function test_UnilateralCancelBeforeActivationDoesNotBrickGate() public {
        uint64 start = uint64(vm.getBlockNumber()) + HOLD_EPOCHS;
        WeightRecord memory r = OpenStreamsLibrary.envelope(_w1(), 0.1e18, Epoch.wrap(start), ONE, ONE);
        _register(OPEN_ID, r, address(registry), VAULT, start);
        vm.prank(owner1);
        actor.setOpenStream(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, 0, _w1()));
        vm.prank(owner2);
        actor.setOpenStream(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, 0, _w1()));
        // Single multisig cancels stream 100's registration during the hold
        vm.prank(owner1);
        actor.cancelPending(OPEN_ID, PendingOp.REGISTER);
        vm.roll(start);
        actor.setOpenStream(OpenStreamsLibrary.OpenStream(OPEN_ID, ONE, ONE, 0, _w1()));
        rewardActor().mockSettle();
        assertEq(_weight(OPEN_ID), 0);
        // Gate check still lands cleanly instead of reverting with USR_NOT_FOUND
        vm.roll(_gateOpen(3));
        _gate(3, true);
        vm.roll(_gateOpen(3) + HOLD_EPOCHS);
        rewardActor().mockSettle();
        assertEq(_weight(SERVICE_ID), 0.15e18);
    }

    function test_EnvelopeClampsNegativeRoomToZero() public pure {
        WeightRecord memory r =
            OpenStreamsLibrary.envelope(_w1(), 0.52e18, Epoch.wrap(ACTIVATION + 10 * QUARTER), ONE, ONE);
        assertEq(r.vStart, 0);
        assertEq(r.slope, 0);
        assertEq(r.floor, 0);
        assertEq(r.cap, 0);
    }
}

/// Exercise the actual CBOR writer separately from the mock's mirrored decoder.
contract OpenStreamWireTest is MockRewardWireTest {
    function test_Q2StepBytesAgreeWithPython() public {
        OpenStreamsLibrary.OpenStream storage open = OpenStreamsLibrary.getOpenStream();
        open.id = 100;
        open.rho = 0.3333e18;
        open.cap = 0.05e18;
        open.consensus = WeightRecord(0.95e18, -190_132_864_846, Epoch.wrap(6_470_280), 0.5e18, 0.95e18);
        FVMRewards.stepWeightRecords(
            OpenStreamsLibrary.gateBatch(0.15e18, Epoch.wrap(6_996_228), Epoch.wrap(7_045_188))
        );
        assertEq(rewardActor().mockLastParams(), EnvelopeVectors.Q2_STEP);
    }
}
