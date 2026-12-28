// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

/// @title StreamVault
/// @notice Minimal, non-reverting per-stream f02 reward recipient deployed by `BackedStreamsRegistry`.
/// @dev Matches `SPEC.md` section 3: each hosted stream uses its own 470-byte `StreamVault` as its
///      f02 reward recipient with an empty `receive()` so `f02.claim` always drains it without reverting.
///
///      Each vault has a distinct f02 recipient address. Its empty receive function performs no storage
///      writes. Only the registry can sweep rewards. The registry accounts for collateral and escrow.
contract StreamVault {
    error OnlyRegistry();
    error ZeroAddress();
    error SweepFailed();

    address public immutable registry;

    constructor(address registry_) {
        if (registry_ == address(0)) revert ZeroAddress();
        registry = registry_;
    }

    /// @notice Unconditionally accepts native FIL from `f02.claim` (cannot refuse funds).
    receive() external payable {}

    /// @notice Sweeps the vault's entire native FIL balance to `to` (registry or `f099` burn sink).
    /// @dev Called by `BackedStreamsRegistry` immediately after `f02.claim` in `collect`, `slash`,
    ///      `finishExit`, and `closeIdle`.
    function sweep(address payable to) external returns (uint256 amount) {
        if (msg.sender != registry) revert OnlyRegistry();
        if (to == address(0)) revert ZeroAddress();
        amount = address(this).balance;
        if (amount == 0) return 0;
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert SweepFailed();
    }
}
