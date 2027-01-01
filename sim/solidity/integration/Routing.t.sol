// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {BURN_ADDRESS} from "fvm-solidity/FVMActors.sol";
import {OpenStreamGateTest} from "./OpenStreamGate.t.sol";
import {MockHandoffRegistry, MockWriter} from "./Settlement.t.sol";
import {BackedStreamsRegistry} from "./registry/src/BackedStreamsRegistry.sol";
import {ISraPairRegistry} from "./registry/src/interfaces/IF02OpenStream.sol";
import {MockState, StreamView} from "./mocks/FVMRewardActor.sol";
import {FixedU18} from "../src/lib/FixedU18.sol";
import {FVMRewards} from "../src/lib/FVMRewards.sol";
import {PendingOp, Share} from "../src/lib/FVMRewardTypes.sol";
import {ONE} from "../src/lib/OpenStreams.sol";

/// Four registry vaults, one mock f02 ledger. The keeper is test code.
/// A and B qualify in Q6-Q9. C stays hosted, D first joins for Q9.
contract RoutingTest is OpenStreamGateTest {
    uint256 constant UNIT = 1e18;
    uint256 constant PRINCIPAL = 60_000 ether;
    uint256 constant REWARD = 19_515_814_948_573_122_590;

    // parseJson encodes object fields in alphabetical order. Arrays use A, B, C, D
    // order, except weights (100, 101, 102) and dedicated claims (101, 102).
    struct Report {
        uint256[] grants;
        uint256[] shares;
        uint256[] volumes;
    }

    struct Stage {
        uint256 burn;
        uint256[] dedicated;
        uint256 dust;
        uint256[] hostClaims;
        uint256[] shares;
        uint256[] weights;
    }

    enum Fault {
        None,
        Early,
        Late,
        DualRoute,
        Unscaled,
        RoundUp,
        SingleFloor,
        Swap,
        RestoreAll,
        SkipDrain
    }

    error WrongShare(uint256 stage, uint256 vaultIndex);
    error WrongClaim(uint256 stage, uint256 vaultIndex);

    MockHandoffRegistry hosted;
    address[] vaults;
    uint256[4] whole;
    uint256[4] minimum;
    uint256[4] priorPaid;
    uint256[4] paid;
    uint256[4] upfront;
    uint256 budget = UNIT;

    function _operator(uint256 index) internal pure returns (address) {
        return address(uint160(0xA000 + index));
    }

    function _join(uint256 i) internal {
        uint256 price = hosted.currentOpeningPrice();
        address operator = _operator(i);
        address payer = address(uint160(0xC000 + i));
        address vault = hosted.open{value: PRINCIPAL + price}(operator, PRINCIPAL, price);
        vaults.push(vault);
        vm.mockCall(address(sra), abi.encodeCall(ISraPairRegistry.isPairBound, (payer, operator)), abi.encode(false));
        vm.prank(operator);
        hosted.registerPair(vault, payer, operator);
        assertEq(hosted.pairOwner(payer, operator), vault);
    }

    function _seed() internal returns (Stage[] memory) {
        string memory json = vm.envString("MOCK_ROUTES");
        Report[] memory reports = abi.decode(vm.parseJson(json, ".reports"), (Report[]));
        MockWriter writer = new MockWriter();
        registry = writer;
        _migrate();
        for (uint64 q = 3; q <= 5; ++q) _landGate(q);
        hosted = new MockHandoffRegistry(writer, ISraPairRegistry(address(sra)), owner1, owner2);
        for (uint256 i; i < 3; ++i) _join(i);

        for (uint64 q = 6; q <= 9; ++q) {
            if (q == 9) _join(3);
            Report memory r = reports[q - 6];
            vm.roll(ACTIVATION + q * QUARTER);
            for (uint256 i; i < vaults.length; ++i) {
                vm.prank(_operator(i));
                hosted.postVolume(vaults[i], r.volumes[i]);
            }
            vm.roll(_gateOpen(q));
            hosted.bindQuarter(q);
            hosted.propose(80_000 ether, 441_021);
            _gate(q, true);
            uint64 due = _activation();
            _settle(due - 1);
            // Settle the last Q8 award against the old grants. D is already
            // live, but cannot take any of the other three recipients' accrual.
            uint256 burnBefore;
            uint256 residue;
            if (q == 9) {
                Stage memory old = abi.decode(vm.parseJson(json, ".beforeJoin"), (Stage));
                _checkRoutes(0, old);
                _award(old);
                _collect(0, old, Fault.None);
                priorPaid = paid;
                delete paid;
                burnBefore = rewardActor().mockState().totalBurnMinted;
                residue = old.dust;
            }
            _settle(due);
            hosted.install();
            if (q == 9) assertEq(rewardActor().mockState().totalBurnMinted - burnBefore, residue);
            _checkHost(0, r.shares);
            for (uint256 i; i < vaults.length; ++i) {
                assertEq(hosted.getStream(vaults[i]).quarterGrant, r.grants[i]);
                whole[i] = _share(vaults[i]);
                if (q == 6 || whole[i] < minimum[i]) minimum[i] = whole[i];
                registry.observe(vaults[i], hosted.installedQuarter(), int256(whole[i]));
            }
        }
        return abi.decode(vm.parseJson(json, ".stages"), (Stage[]));
    }

    function _share(address vault) internal view returns (uint256) {
        Share[] memory rows = rewardActor().getShares(OPEN_ID);
        for (uint256 i; i < rows.length; ++i) {
            if (rows[i].wallet == vault) return FixedU18.unwrap(rows[i].share);
        }
        return 0;
    }

    function _checkHost(uint256 stage, uint256[] memory shares) internal view {
        uint256 count;
        uint256 burn = UNIT;
        for (uint256 i; i < vaults.length; ++i) {
            if (_share(vaults[i]) != shares[i]) revert WrongShare(stage, i);
            assertEq(hosted.inShareMap(vaults[i]), shares[i] != 0);
            if (shares[i] != 0) ++count;
            burn -= shares[i];
        }
        assertEq(hosted.shareRecipientCount(), count);
        assertEq(rewardActor().getShares(OPEN_ID).length, count);
        assertEq(rewardActor().strippedBurnOf(OPEN_ID), burn);
    }

    function _checkRoutes(uint256 stage, Stage memory expected) internal view {
        _checkHost(stage, expected.shares);
        assertEq(uint256(_weight(OPEN_ID)), expected.weights[0]);
        for (uint64 i; i < 2; ++i) {
            StreamView memory row = _row(101 + i);
            uint256 weight = expected.weights[i + 1];
            assertEq(uint256(row.weight), weight);
            assertEq(row.id, weight == 0 ? 0 : 101 + i);
            if (weight == 0) continue;
            assertEq(row.writer, address(registry));
            assertEq(row.shares.length, 1);
            assertEq(row.shares[0].wallet, vaults[i]);
            assertEq(FixedU18.unwrap(row.shares[0].share), UNIT);
            assertFalse(hosted.inShareMap(vaults[i]));
        }
        assertLe(_total() + _weight(101) + _weight(102), ONE);
    }

    // Only the test keeper writes the new map. Inputs are the installed whole-pool
    // shares and observed minima, never the oracle's expected rows or weights.
    function _handoff(uint256 step, Fault fault) internal {
        uint256 index = step % 2;
        if (step < 2) {
            if (fault != Fault.DualRoute) hosted.leaveHost(vaults[index]);
            budget -= minimum[index];
        } else {
            // Both removals follow askExit. Only capacity returns to the host.
            budget += minimum[index];
            if (fault == Fault.RestoreAll) budget = UNIT;
        }
        Share[] memory rows = new Share[](hosted.shareRecipientCount() + 1);
        uint256 burn = UNIT;
        uint256 n;
        for (uint256 i; i < vaults.length; ++i) {
            if (!hosted.inShareMap(vaults[i])) continue;
            uint256 share = whole[i] * UNIT / budget;
            if (fault == Fault.Unscaled) share = whole[i];
            if (fault == Fault.RoundUp) share = (whole[i] * UNIT + budget - 1) / budget;
            if (fault == Fault.SingleFloor) {
                share = hosted.getStream(vaults[i]).quarterGrant * UNIT / (80_000 * budget);
            }
            rows[n++] = Share(vaults[i], FixedU18.wrap(share));
            burn -= share;
        }
        if (fault == Fault.Swap) (rows[0].wallet, rows[1].wallet) = (rows[1].wallet, rows[0].wallet);
        rows[n] = Share(BURN_ADDRESS, FixedU18.wrap(burn));
        registry.install(OPEN_ID, rows);
    }

    function _queue(uint256 step) internal returns (uint64 due) {
        uint64 index = uint64(step % 2);
        uint64 id = 101 + index;
        due = _activation();
        assertEq(due, vm.getBlockNumber() + HOLD_EPOCHS);
        if (step < 2) {
            assertEq(registry.route(actor, vaults[index]), id);
        } else {
            vm.prank(_operator(index));
            hosted.askExit(vaults[index]);
            registry.close(actor, id);
        }
        MockState memory state = rewardActor().mockState();
        assertEq(state.pendingWritesQueue.length, 2);
        assertEq(state.pendingWritesQueue[0].effectiveEpoch, due);
        assertEq(state.pendingWritesQueue[1].effectiveEpoch, due);
        assertEq(uint256(state.pendingWritesQueue[0].op), uint256(PendingOp.SET_WEIGHT));
        assertEq(state.pendingWritesQueue[1].id, id);
        assertEq(uint256(state.pendingWritesQueue[1].op), uint256(step < 2 ? PendingOp.REGISTER : PendingOp.REMOVE));
    }

    function _award(Stage memory expected) internal {
        (,, uint256 burned) = rewardActor().mockAwardBlockReward(REWARD);
        assertEq(burned, expected.burn);
    }

    function _collect(uint256 stage, Stage memory expected, Fault fault) internal {
        uint256[] memory claims = FVMRewards.claim(OPEN_ID, vaults);
        for (uint256 i; i < vaults.length; ++i) {
            if (claims[i] != expected.hostClaims[i]) revert WrongClaim(stage, i);
        }
        for (uint64 i; i < 2; ++i) {
            if (_row(101 + i).id == 0 && rewardActor().getTombstonePayable(101 + i).length == 0) continue;
            if (fault == Fault.SkipDrain && stage == 2 && i == 0) continue;
            uint256[] memory amounts = FVMRewards.claim(101 + i, vaults);
            for (uint256 j; j < vaults.length; ++j) assertEq(amounts[j], i == j ? expected.dedicated[i] : 0);
            claims[i] += amounts[i];
        }
        (uint256 kept, uint256 burned,) = hosted.collect();
        uint256 total;
        for (uint256 i; i < vaults.length; ++i) {
            paid[i] += expected.hostClaims[i] + (i < 2 ? expected.dedicated[i] : 0);
            upfront[i] += claims[i] / 5;
            total += claims[i];
            BackedStreamsRegistry.HostedStream memory s = hosted.getStream(vaults[i]);
            if (s.claimedInQuarter != paid[i]) revert WrongClaim(stage, i);
            assertEq(s.remainingGrant + paid[i], s.quarterGrant);
            assertEq(s.escrowTotal, priorPaid[i] + paid[i] - upfront[i]);
            assertEq(hosted.claimable(_operator(i)), upfront[i]);
            assertEq(vaults[i].balance, 0);
        }
        assertEq(kept, total);
        assertEq(burned, 0);
        assertEq(rewardActor().getPayable(OPEN_ID).length, 0);
        assertEq(rewardActor().mockState().tombstones.length, 0);
        (uint256 repeated, uint256 extraBurn,) = hosted.collect();
        assertEq(repeated + extraBurn, 0);
    }

    function replay(Stage[] memory stages, Fault fault) external {
        for (uint256 step; step < 4; ++step) {
            uint64 due = _queue(step);
            _settle(due - 1);
            if (fault == Fault.Early) _handoff(step, fault);
            _checkRoutes(step, stages[step]);
            _award(stages[step]);
            _settle(due);
            assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);
            // The late keeper lets the activation block use the obsolete map.
            if (fault == Fault.Late) rewardActor().mockAwardBlockReward(REWARD);
            uint256 prior = rewardActor().mockState().totalBurnMinted;
            if (fault != Fault.Early) _handoff(step, fault);
            _checkRoutes(step + 1, stages[step + 1]);
            if (step >= 2) assertEq(rewardActor().getTombstonePayable(101 + uint64(step % 2)).length, 1);
            // The old shares have folded. Drain them and any retired ID before
            // the first award under the new map or a fresh quarterly ceiling.
            _collect(step, stages[step], fault);
            assertEq(rewardActor().mockState().totalBurnMinted - prior, stages[step].dust);
            if (fault != Fault.Late) _award(stages[step + 1]);
            if (fault == Fault.None) emit log_named_uint("C's share after handoff (1e18)", _share(vaults[2]));
        }
        _collect(4, stages[4], fault);
        uint256 priorBurn = rewardActor().mockState().totalBurnMinted;
        _landGate(10);
        hosted.bindQuarter(10);
        hosted.propose(0, 0);
        _settle(_activation());
        assertEq(hosted.install(), 0);
        assertEq(rewardActor().mockState().totalBurnMinted - priorBurn, stages[4].dust);
        assertEq(rewardActor().strippedBurnOf(OPEN_ID), UNIT);
        assertEq(_weight(OPEN_ID), 0);
        for (uint64 q = 11; q <= 12; ++q) {
            vm.roll(_gateOpen(q));
            hosted.bindQuarter(q);
            hosted.collect();
        }
        uint256 beforeRefunds = address(this).balance;
        for (uint256 i; i < vaults.length; ++i) {
            uint256 balance = _operator(i).balance;
            vm.prank(_operator(i));
            assertEq(hosted.withdraw(), priorPaid[i] + paid[i]);
            assertEq(_operator(i).balance - balance, priorPaid[i] + paid[i]);
            if (i < 2) hosted.finishExit(vaults[i]);
            else hosted.closeIdle(vaults[i]);
            assertEq(hosted.claimCollateral(vaults[i]), PRINCIPAL);
        }
        assertEq(address(this).balance - beforeRefunds, 4 * PRINCIPAL);
        assertEq(hosted.totalLiabilities(), 0);
        assertEq(address(hosted).balance, 0);
    }

    function test_FourVaultHandoffs() public {
        this.replay(_seed(), Fault.None);
        emit log("IDs 101 and 102 drained. Four operators paid, 240,000 mock FIL returned, liabilities zero.");
    }

    function test_CrossRouteGrantCap() public {
        Stage[] memory stages = _seed();
        uint64 due = _queue(0);
        _settle(due - 1);
        _award(stages[0]);
        _settle(due);
        _handoff(0, Fault.None);
        _collect(0, stages[0], Fault.None);

        // Oversize one synthetic block so A crosses its combined cap by exactly
        // one attoFIL. The ID 101 receipt alone would fit the original grant.
        uint256 target = hosted.getStream(vaults[0]).remainingGrant + 1;
        uint256 w = uint256(_weight(101));
        rewardActor().mockAwardBlockReward((target * UNIT + w - 1) / w);
        assertEq(FVMRewards.claim(101, vaults)[0], target);
        FVMRewards.claim(OPEN_ID, vaults);
        uint256 excess;
        for (uint256 i; i < vaults.length; ++i) {
            uint256 limit = hosted.getStream(vaults[i]).remainingGrant;
            if (vaults[i].balance > limit) excess += vaults[i].balance - limit;
        }
        uint256 prior = hosted.totalBurned();
        (, uint256 burned,) = hosted.collect();
        assertEq(burned, excess);
        assertEq(hosted.totalBurned() - prior, excess);
        BackedStreamsRegistry.HostedStream memory a = hosted.getStream(vaults[0]);
        assertLt(target, a.quarterGrant);
        assertEq(a.claimedInQuarter, a.quarterGrant);
        assertEq(a.claimedInQuarter + 1, paid[0] + target);
        assertEq(a.remainingGrant, 0);
    }

    function _reject(Stage[] memory stages, Fault fault, bytes4 reason, uint256 stage, uint256 vault) internal {
        uint256 checkpoint = vm.snapshotState();
        vm.expectRevert(abi.encodeWithSelector(reason, stage, vault));
        this.replay(stages, fault);
        assertTrue(vm.revertToState(checkpoint));
    }

    function test_RejectsBadHandoffs() public {
        Stage[] memory stages = _seed();
        _reject(stages, Fault.Early, WrongShare.selector, 0, 0);
        _reject(stages, Fault.Late, WrongClaim.selector, 0, 0);
        _reject(stages, Fault.DualRoute, WrongShare.selector, 1, 0);
        _reject(stages, Fault.Unscaled, WrongShare.selector, 1, 1);
        _reject(stages, Fault.RoundUp, WrongShare.selector, 1, 1);
        _reject(stages, Fault.SingleFloor, WrongShare.selector, 1, 1);
        _reject(stages, Fault.Swap, WrongShare.selector, 1, 1);
        _reject(stages, Fault.RestoreAll, WrongShare.selector, 3, 2);
        _reject(stages, Fault.SkipDrain, WrongClaim.selector, 2, 0);
        emit log("Rejected nine broken keepers at the expected share or claim.");
    }

    receive() external payable {} // Backer refunds
}
