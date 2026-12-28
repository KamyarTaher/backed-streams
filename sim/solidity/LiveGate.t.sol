// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {USR_ILLEGAL_ARGUMENT} from "fvm-solidity/FVMErrors.sol";

import {SWATestBase} from "./SWATestBase.sol";
import {IServiceRewardsActor} from "../src/interfaces/IServiceRewardsActor.sol";
import {Epoch} from "../src/lib/Epoch.sol";
import {FixedU18} from "../src/lib/FixedU18.sol";
import {FVMRewards} from "../src/lib/FVMRewards.sol";
import {SERVICE_ID, WeightRecord} from "../src/lib/FVMRewardTypes.sol";

/// Runs on the contract as deployed, before any change. It needs nothing from this proposal.
contract LiveGateTest is SWATestBase {
    uint64 constant ACTIVATION = 6_470_280;
    uint64 constant QUARTER = 262_974;
    uint64 constant HOLD_EPOCHS = 20_160;
    int256 constant SLOPE = 190_132_864_846;

    function _gateOpen(uint64 quarter) internal pure returns (uint64) {
        return ACTIVATION + quarter * QUARTER + 8_640 + 20_160;
    }

    function _gate(uint64 quarter, bool passes) internal {
        address sra = makeAddr("sra");
        vm.mockCall(
            sra,
            abi.encodeWithSelector(IServiceRewardsActor.aggregatedFilecoinPayVolume.selector, quarter),
            abi.encode(FixedU18.wrap(passes ? 1e30 : 0))
        );
        vm.mockCall(
            sra,
            abi.encodeWithSelector(IServiceRewardsActor.quarterStart.selector, quarter),
            abi.encode(Epoch.wrap(ACTIVATION + quarter * QUARTER))
        );
        actor.quarterlyGateCheck();
    }

    function _register(uint64 id, WeightRecord memory r, uint64 activation) internal {
        vm.prank(owner1);
        actor.registerStream(id, r, WRITER, _shares(), activation);
        vm.prank(owner2);
        actor.registerStream(id, r, WRITER, _shares(), activation);
    }

    /// FIP-0118 section 3.1.1: a new stream that takes the room under 1 - w1 blocks the next step.
    function test_AStreamThatUsesTheResidualBlocksTheLiveGate() public {
        vm.roll(ACTIVATION - HOLD_EPOCHS);
        WeightRecord memory w1 = WeightRecord(0.95e18, -SLOPE, Epoch.wrap(ACTIVATION), 0.5e18, 0.95e18);
        vm.prank(owner1);
        actor.registerStream(1, w1, ACTIVATION);
        vm.prank(owner2);
        actor.registerStream(1, w1, ACTIVATION);
        _register(SERVICE_ID, WeightRecord(0.05e18, SLOPE, Epoch.wrap(ACTIVATION), 0.05e18, 0.1e18), ACTIVATION);

        vm.roll(_gateOpen(2));
        _gate(2, false);
        uint64 start = _gateOpen(2) + HOLD_EPOCHS;
        // 1 - w1 - w2 from `start` on: 5.93% and rising with w1's fall, up to 40%.
        _register(100, WeightRecord(59308905062884168, SLOPE, Epoch.wrap(start), 59308905062884168, 0.4e18), start);

        vm.roll(_gateOpen(3));
        vm.expectRevert(
            abi.encodeWithSelector(FVMRewards.StepWeightRecordsFailed.selector, int256(uint256(USR_ILLEGAL_ARGUMENT)))
        );
        this.passGate(3);
    }

    function passGate(uint64 quarter) external {
        _gate(quarter, true);
    }
}
