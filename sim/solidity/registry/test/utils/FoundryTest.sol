// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {BackedStreamsRegistry} from "../../src/BackedStreamsRegistry.sol";

/// @dev Shared launch parameters for both the unit and invariant suites.
function defaultRegistryParams() pure returns (BackedStreamsRegistry.Params memory) {
    return BackedStreamsRegistry.Params({
        payoutPerCollateralBps: 1_800,
        matchBps: 5_000,
        streamCapBps: 2_500,
        upfrontBps: 2_000,
        bountyBps: 2_000,
        challengerBondBps: 500,
        openingStepBps: 12_500,
        delayQuarters: 2,
        idleQuarters: 2,
        openingHalfLife: 30 * 2_880,
        challengeTimeoutEpochs: 30 * 2_880,
        openingBurn: 100 * 1e18,
        challengerBondMin: 500 * 1e18
    });
}

/// @dev Minimal zero-dependency Foundry cheatcode interface (matches Forge VM at `0x7109...DD12D`).
interface Vm {
    function getBlockNumber() external view returns (uint256);
    function roll(uint256 newHeight) external;
    function warp(uint256 newTimestamp) external;
    function prank(address msgSender) external;
    function startPrank(address msgSender) external;
    function stopPrank() external;
    function deal(address account, uint256 newBalance) external;
    function expectRevert() external;
    function expectRevert(bytes4 revertData) external;
    function expectRevert(bytes calldata revertData) external;
    function assume(bool condition) external pure;
    function addr(uint256 privateKey) external pure returns (address);
}

/// @notice Zero-dependency Foundry test & stateful invariant base (works offline without external git submodules).
abstract contract FoundryTest {
    Vm internal constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    struct FuzzSelector {
        address addr;
        bytes4[] selectors;
    }

    address[] private _targetedContracts;
    FuzzSelector[] private _targetedSelectors;

    error AssertionFailed(string message);

    function targetContract(address newTargetedContract) internal {
        _targetedContracts.push(newTargetedContract);
    }

    function targetSelector(FuzzSelector memory newTargetedSelector) internal {
        _targetedSelectors.push(newTargetedSelector);
    }

    function targetContracts() public view returns (address[] memory) {
        return _targetedContracts;
    }

    function targetSelectors() public view returns (FuzzSelector[] memory) {
        return _targetedSelectors;
    }

    function bound(uint256 x, uint256 min, uint256 max) internal pure returns (uint256 result) {
        require(min <= max, "bound: min > max");
        if (x >= min && x <= max) return x;
        uint256 size = max - min + 1;
        if (size == 0) return x; // full uint256 range
        result = min + (x % size);
    }

    function assertTrue(bool condition) internal pure {
        if (!condition) revert AssertionFailed("assertTrue failed");
    }

    function assertTrue(bool condition, string memory err) internal pure {
        if (!condition) revert AssertionFailed(err);
    }

    function assertFalse(bool condition) internal pure {
        if (condition) revert AssertionFailed("assertFalse failed");
    }

    function assertFalse(bool condition, string memory err) internal pure {
        if (condition) revert AssertionFailed(err);
    }

    function assertEq(uint256 a, uint256 b) internal pure {
        if (a != b) revert AssertionFailed("assertEq(uint256) failed");
    }

    function assertEq(uint256 a, uint256 b, string memory err) internal pure {
        if (a != b) revert AssertionFailed(err);
    }

    function assertEq(address a, address b) internal pure {
        if (a != b) revert AssertionFailed("assertEq(address) failed");
    }

    function assertEq(address a, address b, string memory err) internal pure {
        if (a != b) revert AssertionFailed(err);
    }

    function assertEq(bool a, bool b) internal pure {
        if (a != b) revert AssertionFailed("assertEq(bool) failed");
    }

    function assertEq(bool a, bool b, string memory err) internal pure {
        if (a != b) revert AssertionFailed(err);
    }

    function assertEq(bytes32 a, bytes32 b) internal pure {
        if (a != b) revert AssertionFailed("assertEq(bytes32) failed");
    }

    function assertEq(bytes32 a, bytes32 b, string memory err) internal pure {
        if (a != b) revert AssertionFailed(err);
    }

    function assertGt(uint256 a, uint256 b) internal pure {
        if (a <= b) revert AssertionFailed("assertGt failed");
    }

    function assertGt(uint256 a, uint256 b, string memory err) internal pure {
        if (a <= b) revert AssertionFailed(err);
    }

    function assertGe(uint256 a, uint256 b) internal pure {
        if (a < b) revert AssertionFailed("assertGe failed");
    }

    function assertGe(uint256 a, uint256 b, string memory err) internal pure {
        if (a < b) revert AssertionFailed(err);
    }

    function assertLt(uint256 a, uint256 b) internal pure {
        if (a >= b) revert AssertionFailed("assertLt failed");
    }

    function assertLt(uint256 a, uint256 b, string memory err) internal pure {
        if (a >= b) revert AssertionFailed(err);
    }

    function assertLe(uint256 a, uint256 b) internal pure {
        if (a > b) revert AssertionFailed("assertLe failed");
    }

    function assertLe(uint256 a, uint256 b, string memory err) internal pure {
        if (a > b) revert AssertionFailed(err);
    }

    function assertApproxEqAbs(uint256 a, uint256 b, uint256 maxDelta) internal pure {
        uint256 delta = a > b ? a - b : b - a;
        if (delta > maxDelta) revert AssertionFailed("assertApproxEqAbs failed");
    }
}
