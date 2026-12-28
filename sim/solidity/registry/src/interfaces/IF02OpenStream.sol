// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

/// @title IF02OpenStream
/// @notice Minimal FEVM boundary between `BackedStreamsRegistry` and Filecoin's built-in Reward Actor (`f02`).
/// @dev The local tests use a Solidity mock. A devnet adapter would need to translate these calls to
///      `FVMRewards` actor-call precompile invocations against built-in actor ID 2 (`f02`,
///      `builtin-actors/actors/reward/src/lib.rs`, FIP-0118 section 2.4):
///
///      - `setShares`       -> `reward::Method::SetShares` (`SetSharesParams { stream_id, shares }`)
///                             Callable only by the stream's designated writer (`BackedStreamsRegistry`).
///                             Binds immediately (no 7-day hold in f02). Folds prior `accrued` into
///                             `payable`, checks `|payable U new_shares| <= MAX_PAYABLE_ROWS_PER_STREAM`
///                             (128), requires `shares.length <= MAX_RECIPIENTS` (64), `sum(shares) == 1e18`,
///                             positive shares, unique non-burn wallets, and strips `f099` burn rows.
///
///      - `replaceAddress`  -> `reward::Method::ReplaceAddress` (`ReplaceAddressParams { stream_id, old, new }`)
///                             Callable only by the designated writer. Moves `old`'s share to `new` in the
///                             same message. Passing `BURN_ADDRESS` (`f099`) drops `old`'s row so its share
///                             burns from the very next block while folding prior unpaid accrual into
///                             `payable[old]`.
///
///      - `claim`           -> `reward::Method::Claim` (`ClaimParams { stream_id, wallets }`)
///                             Permissionless, `wallets.length <= MAX_RECIPIENTS` (64). Transfers each
///                             wallet's live unpaid share plus its folded `payable[wallet]` directly to
///                             `wallet` (the stream's `StreamVault`) and deletes the `payable[wallet]` row.
///
///      Custody in this reference (FIP-0118 section 3):
///      - The SWA and SRA hold no FIL in this flow.
///      - `f02` keeps reward accruals until claimed into each `StreamVault`.
///      - The registry alone sweeps vaults. It holds collateral, escrow, bonds and withdrawal credits
///        in one balance with separate per-stream accounting.
interface IF02OpenStream {
    /// @notice One recipient row in an f02 explicit stream share map (FixedU18 WAD share, sum == 1e18).
    struct Share {
        address wallet;
        uint256 share;
    }

    /// @notice Replaces the share map of `streamId` immediately (designated writer only).
    /// @dev Maps to `builtin-actors/actors/reward` `Method::SetShares`.
    function setShares(uint64 streamId, Share[] calldata shares) external;

    /// @notice Replaces one recipient address in `streamId`'s share map immediately (designated writer only).
    /// @dev Passing `BURN_ADDRESS` (`f099`) drops `oldWallet` and burns its future share from the next block.
    ///      Maps to `builtin-actors/actors/reward` `Method::ReplaceAddress`.
    function replaceAddress(uint64 streamId, address oldWallet, address newWallet) external;

    /// @notice Claims accrued + folded payable FIL for up to 64 wallets on `streamId`.
    /// @dev Transfers native FIL directly to each wallet (`StreamVault`) and clears its `payable` row.
    ///      Maps to `builtin-actors/actors/reward` `Method::Claim`.
    function claim(uint64 streamId, address[] calldata wallets) external returns (uint256[] memory amounts);
}

/// @title ISraPairRegistry
/// @notice Optional read-only hook into the Service Rewards Actor (SRA) to enforce that a Filecoin Pay
///         `(payer, operator)` pair is never double-counted across a Service Orchestrator and a hosted stream.
/// @dev Matches `SPEC.md` section 3: each Filecoin Pay (payer, operator) pair counts once across the
///      host registry and the Service Rewards Actor (SRA). The SRA holds zero collateral and is queried read-only.
interface ISraPairRegistry {
    function isPairBound(address payer, address operator) external view returns (bool);
}
