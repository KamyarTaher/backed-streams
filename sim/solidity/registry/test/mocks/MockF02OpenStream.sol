// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {IF02OpenStream, ISraPairRegistry} from "../../src/interfaces/IF02OpenStream.sol";

/// @title MockF02OpenStream
/// @notice Local integer model of Filecoin's `f02` reward actor explicit stream engine
///         (FIP-0118 section 2.4 / `sim/backedstreams/f02.py`) for stream ID 100.
/// @dev Models the following constraints in the test suite:
///      - Designated writer authorization on `setShares` and `replaceAddress`
///      - `MAX_RECIPIENTS = 64` per share map and per `claim` call
///      - Exact `sum(shares) == 1e18 (DENOM)`, positive shares, unique non-burn wallets
///      - Stripping of `f099` (`BURN_ADDRESS`) rows so unallocated shares burn on every award
///      - Folding prior `accrued` into `payable[wallet]` on every `setShares` / `replaceAddress`
///      - Exact `MAX_PAYABLE_ROWS_PER_STREAM = 128` cap on `|payable U new_shares|` (reverts if exceeded!)
///      - Exact integer dust accounting so `address(this).balance == (accrued - totalClaimed) + totalPayable + totalDust`
contract MockF02OpenStream is IF02OpenStream {
    uint256 public constant DENOM = 1e18;
    uint256 public constant MAX_RECIPIENTS = 64;
    uint256 public constant MAX_PAYABLE_ROWS_PER_STREAM = 2 * MAX_RECIPIENTS; // 128
    address payable public constant BURN_ADDRESS = payable(address(0xff00000000000000000000000000000000000063));

    error UnknownStream(uint64 streamId);
    error UnauthorizedWriter(address caller);
    error TooManyRecipients(uint256 count);
    error NonPositiveShare(address wallet);
    error DuplicateRecipient(address wallet);
    error InvalidShareSum(uint256 sum);
    error RecipientNotFound(address wallet);
    error RecipientAlreadyExists(address wallet);
    error PayableRowsExceeded(uint256 rows);
    error TooManyClaimWallets(uint256 count);
    error TransferFailed(address to);

    uint64 public immutable streamId;
    address public writer;

    // Live distribution state for `streamId`
    address[] private _recipients;
    mapping(address => uint256) public shares; // non-burn wallets only
    mapping(address => uint256) public claimed; // live claimed in current share epoch
    mapping(address => uint256) public payableBalance; // folded payable rows across share changes

    // Payable row enumeration for invariant verification & exact 128-row enforcement
    address[] private _payableWallets;
    mapping(address => uint256) private _payableIndex; // 1-based index into `_payableWallets`

    uint256 public shareTotal; // sum of non-burn shares (<= DENOM)
    uint256 public accrued; // unpaid pool since last fold
    uint256 public totalClaimedInEpoch; // sum of `claimed[w]` since last fold
    uint256 public totalPayable; // sum of `payableBalance[w]`
    uint256 public totalDust; // exact rounding dust retained in f02 on folds
    uint256 public totalBurned; // shares routed to f099 on award
    uint256 public totalMinted; // cumulative native FIL awarded into this stream

    constructor(uint64 streamId_, address writer_) {
        streamId = streamId_;
        writer = writer_;
    }

    function setWriter(address newWriter) external {
        require(writer == address(0) || msg.sender == writer, "only writer");
        writer = newWriter;
    }

    function recipientCount() external view returns (uint256) {
        return _recipients.length;
    }

    function activePayableRowCount() external view returns (uint256) {
        return _payableWallets.length;
    }

    function payableWalletAt(uint256 index) external view returns (address) {
        return _payableWallets[index];
    }

    /// @notice Awards native FIL block rewards allocated to the open stream (`block_reward * w_open / DENOM`).
    /// @dev Mirrors `Ledger.award` in `sim/backedstreams/f02.py`: keeps `portion * shareTotal / DENOM` and
    ///      burns the exact remainder `portion - kept` to `BURN_ADDRESS` (`f099`).
    function awardBlockReward() external payable returns (uint256 kept, uint256 burnedNow) {
        uint256 portion = msg.value;
        totalMinted += portion;

        kept = _mulDiv(portion, shareTotal, DENOM);
        burnedNow = portion - kept;

        accrued += kept;
        if (burnedNow > 0) {
            totalBurned += burnedNow;
            _sendValue(BURN_ADDRESS, burnedNow);
        }
    }

    /// @inheritdoc IF02OpenStream
    function setShares(uint64 sid, Share[] calldata newRows) external override {
        if (sid != streamId) revert UnknownStream(sid);
        if (msg.sender != writer) revert UnauthorizedWriter(msg.sender);
        if (newRows.length > MAX_RECIPIENTS) revert TooManyRecipients(newRows.length);

        // Validate wire map (mirrors `admit_shares` in `f02.py`).
        uint256 wireTotal = 0;
        uint256 nonBurnCount = 0;
        for (uint256 i = 0; i < newRows.length; i++) {
            uint256 sh = newRows[i].share;
            address w = newRows[i].wallet;
            if (sh == 0) revert NonPositiveShare(w);
            wireTotal += sh;
            if (w != BURN_ADDRESS) {
                for (uint256 j = 0; j < i; j++) {
                    if (newRows[j].wallet == w) revert DuplicateRecipient(w);
                }
                nonBurnCount++;
            }
        }
        if (wireTotal != DENOM) revert InvalidShareSum(wireTotal);

        address[] memory nextWallets = new address[](nonBurnCount);
        uint256[] memory nextShares = new uint256[](nonBurnCount);
        uint256 idx = 0;
        for (uint256 i = 0; i < newRows.length; i++) {
            if (newRows[i].wallet != BURN_ADDRESS) {
                nextWallets[idx] = newRows[i].wallet;
                nextShares[idx] = newRows[i].share;
                idx++;
            }
        }

        _install(nextWallets, nextShares);
    }

    /// @inheritdoc IF02OpenStream
    function replaceAddress(uint64 sid, address oldWallet, address newWallet) external override {
        if (sid != streamId) revert UnknownStream(sid);
        if (msg.sender != writer) revert UnauthorizedWriter(msg.sender);
        uint256 oldShare = shares[oldWallet];
        if (oldShare == 0) revert RecipientNotFound(oldWallet);
        if (newWallet != BURN_ADDRESS && newWallet != oldWallet && shares[newWallet] > 0) {
            revert RecipientAlreadyExists(newWallet);
        }

        uint256 len = _recipients.length;
        uint256 nextLen = newWallet == BURN_ADDRESS ? len - 1 : len;
        address[] memory nextWallets = new address[](nextLen);
        uint256[] memory nextShares = new uint256[](nextLen);
        uint256 idx = 0;
        for (uint256 i = 0; i < len; i++) {
            address w = _recipients[i];
            if (w == oldWallet) {
                if (newWallet != BURN_ADDRESS) {
                    nextWallets[idx] = newWallet;
                    nextShares[idx] = oldShare;
                    idx++;
                }
            } else {
                nextWallets[idx] = w;
                nextShares[idx] = shares[w];
                idx++;
            }
        }

        _install(nextWallets, nextShares);
    }

    /// @inheritdoc IF02OpenStream
    function claim(uint64 sid, address[] calldata wallets) external override returns (uint256[] memory amounts) {
        if (sid != streamId) revert UnknownStream(sid);
        if (wallets.length > MAX_RECIPIENTS) revert TooManyClaimWallets(wallets.length);

        amounts = new uint256[](wallets.length);
        uint256 pool = accrued;
        uint256 totalSh = shareTotal;

        for (uint256 i = 0; i < wallets.length; i++) {
            address w = wallets[i];
            uint256 earned = totalSh > 0 ? _mulDiv(pool, shares[w], totalSh) : 0;
            uint256 live = earned - claimed[w];
            if (live > 0) {
                claimed[w] += live;
                totalClaimedInEpoch += live;
            }
            uint256 folded = payableBalance[w];
            if (folded > 0) {
                payableBalance[w] = 0;
                totalPayable -= folded;
                _removePayableRow(w);
            }
            uint256 payout = live + folded;
            amounts[i] = payout;
            if (payout > 0) {
                _sendValue(payable(w), payout);
            }
        }
    }

    function _install(address[] memory nextWallets, uint256[] memory nextShares) internal {
        _fold();

        // Enforce `|payable U new_shares| <= MAX_PAYABLE_ROWS_PER_STREAM` (128).
        uint256 unionRows = _payableWallets.length;
        for (uint256 i = 0; i < nextWallets.length; i++) {
            if (_payableIndex[nextWallets[i]] == 0) {
                unionRows++;
            }
        }
        if (unionRows > MAX_PAYABLE_ROWS_PER_STREAM) revert PayableRowsExceeded(unionRows);

        // Clear prior shares.
        uint256 oldLen = _recipients.length;
        for (uint256 i = 0; i < oldLen; i++) {
            shares[_recipients[i]] = 0;
        }
        delete _recipients;

        // Install new shares.
        uint256 newTotal = 0;
        for (uint256 i = 0; i < nextWallets.length; i++) {
            address w = nextWallets[i];
            uint256 sh = nextShares[i];
            shares[w] = sh;
            _recipients.push(w);
            newTotal += sh;
        }
        shareTotal = newTotal;
    }

    function _fold() internal {
        uint256 pool = accrued;
        uint256 totalSh = shareTotal;
        uint256 len = _recipients.length;

        if (pool > 0 && totalSh > 0) {
            uint256 allocated = 0;
            for (uint256 i = 0; i < len; i++) {
                address w = _recipients[i];
                uint256 earned = _mulDiv(pool, shares[w], totalSh);
                allocated += earned;
                uint256 rest = earned - claimed[w];
                if (rest > 0) {
                    if (_payableIndex[w] == 0) {
                        _payableWallets.push(w);
                        _payableIndex[w] = _payableWallets.length;
                    }
                    payableBalance[w] += rest;
                    totalPayable += rest;
                }
                claimed[w] = 0;
            }
            totalDust += pool - allocated;
        } else {
            for (uint256 i = 0; i < len; i++) {
                claimed[_recipients[i]] = 0;
            }
        }

        accrued = 0;
        totalClaimedInEpoch = 0;
    }

    function _removePayableRow(address w) internal {
        uint256 idxPlusOne = _payableIndex[w];
        if (idxPlusOne == 0) return;
        uint256 idx = idxPlusOne - 1;
        uint256 lastIdx = _payableWallets.length - 1;
        if (idx != lastIdx) {
            address moved = _payableWallets[lastIdx];
            _payableWallets[idx] = moved;
            _payableIndex[moved] = idx + 1;
        }
        _payableWallets.pop();
        delete _payableIndex[w];
    }

    function _sendValue(address payable to, uint256 amount) internal {
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed(to);
    }

    function _mulDiv(uint256 a, uint256 b, uint256 denominator) internal pure returns (uint256 result) {
        unchecked {
            uint256 prod0;
            uint256 prod1;
            assembly {
                let mm := mulmod(a, b, not(0))
                prod0 := mul(a, b)
                prod1 := sub(sub(mm, prod0), lt(mm, prod0))
            }
            if (prod1 == 0) {
                require(denominator > 0);
                assembly {
                    result := div(prod0, denominator)
                }
                return result;
            }
            require(denominator > prod1);
            uint256 remainder;
            assembly {
                remainder := mulmod(a, b, denominator)
                prod1 := sub(prod1, gt(remainder, prod0))
                prod0 := sub(prod0, remainder)
            }
            uint256 twos = denominator & (~denominator + 1);
            assembly {
                denominator := div(denominator, twos)
                prod0 := div(prod0, twos)
                twos := add(div(sub(0, twos), twos), 1)
            }
            prod0 |= prod1 * twos;
            uint256 inv = (3 * denominator) ^ 2;
            inv *= 2 - denominator * inv;
            inv *= 2 - denominator * inv;
            inv *= 2 - denominator * inv;
            inv *= 2 - denominator * inv;
            inv *= 2 - denominator * inv;
            inv *= 2 - denominator * inv;
            result = prod0 * inv;
        }
    }
}

/// @notice Mock read-only SRA pair registry demonstrating zero-custody separation (cannot receive FIL).
contract MockSraPairRegistry is ISraPairRegistry {
    mapping(bytes32 => bool) private _bound;

    function bindPair(address payer, address operator) external {
        _bound[keccak256(abi.encode(payer, operator))] = true;
    }

    function isPairBound(address payer, address operator) external view override returns (bool) {
        return _bound[keccak256(abi.encode(payer, operator))];
    }
}

/// @notice Mock Stream Weights Actor with no payable functions. The tests check its FIL balance.
contract MockZeroCustodySWA {
    uint64 public immutable openStreamId;
    address public immutable registry;

    constructor(uint64 openStreamId_, address registry_) {
        openStreamId = openStreamId_;
        registry = registry_;
    }
}
