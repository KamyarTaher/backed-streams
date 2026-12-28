// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {Epoch, currentEpoch} from "./Epoch.sol";
import {FixedU18} from "./FixedU18.sol";
import {FVMRewards} from "./FVMRewards.sol";
import {GateParamsLibrary} from "./GateParams.sol";
import {SERVICE_ID, PendingOp, Share, WeightRecord, WeightRecordUpdate} from "./FVMRewardTypes.sol";

int256 constant ONE = 1e18;

library OpenStreamsLibrary {
    error InvalidOpenStream();

    /// @notice The stream that hosts permissionless streams, and the share of the residual it may hold.
    /// @dev f02 exposes no reads, so the actor keeps its own copy of the consensus record and the sum
    ///      of caps of any FIP-approved streams beyond consensus and service. Any FIP that rewrites w1
    ///      or adds a permanent stream updates this copy in the same action, as FIP-0118 asks for `steps`.
    /// @custom:storage-location erc7201:Solstice.OpenStream
    struct OpenStream {
        uint64 id; // zero while the feature is off
        int256 rho; // share of the residual, WAD
        int256 cap; // ceiling on the weight, WAD
        int256 fipCap; // sum of caps of FIP-approved streams beyond consensus and service, WAD
        WeightRecord consensus;
    }

    // keccak256(abi.encode(uint256(keccak256("Solstice.OpenStream")) - 1)) & ~bytes32(uint256(0xff));
    bytes32 private constant OPEN_STREAM_SLOT = 0x86b23c71b7eee46d3a80657ff2f7516cb4517cb5f8e0e8ac709b22f7befb0400;

    function getOpenStream() internal pure returns (OpenStream storage open) {
        assembly ("memory-safe") {
            open.slot := OPEN_STREAM_SLOT
        }
    }

    struct Position {
        uint64 id;
        address vault;
        int256 share;
    }

    /// @custom:storage-location erc7201:Solstice.Promotions
    struct Promotions {
        address registry;
        uint64 highWater;
        Position[] active;
        Position pending;
        Epoch effective;
        bool adding;
    }

    bytes32 private constant PROMOTIONS_SLOT = 0xe2dfa4f70238ec1ca4616a2aa99656c69a4abe537e12b840a757d802989be800;

    function promotions() internal pure returns (Promotions storage book) {
        assembly ("memory-safe") {
            book.slot := PROMOTIONS_SLOT
        }
    }

    /// @notice Rejects configurations that would collide with core/FIP ids or break the envelope proof.
    /// @dev `id == 0` disables the feature cleanly and requires no other fields.
    function validate(OpenStream memory open) internal pure {
        if (open.id == 0) return;
        WeightRecord memory c = open.consensus;
        if (
            open.id < 100 || open.rho < 0 || open.rho > ONE || open.cap < 0 || open.cap > ONE || open.fipCap < 0
                || open.fipCap > ONE || c.floor < 0 || c.floor > c.vStart || c.vStart > c.cap || c.cap > ONE
                || c.slope > 0 || c.slope < -ONE
        ) {
            revert InvalidOpenStream();
        }
    }

    /// @notice clamp(vStart + slope * (epoch - tStart), floor, cap), as f02 evaluates it.
    function weightAt(WeightRecord memory r, Epoch epoch) internal pure returns (int256 w) {
        w = r.vStart + r.slope * (int256(uint256(Epoch.unwrap(epoch))) - int256(uint256(Epoch.unwrap(r.tStart))));
        if (w > r.cap) w = r.cap;
        if (w < r.floor) w = r.floor;
    }

    /// @notice The record that holds the share `rho` of 1 - w1 - taken from `start` on.
    /// @dev Every division floors a non-negative number, so the record stays at or below
    ///      rho * (1 - w1(e) - taken) at every epoch while w1 falls and `taken` holds.
    ///      When `taken` leaves no room at `start` or at `w1.floor`, returns a zero record instead
    ///      of negative fields that would revert wire encoding.
    function envelope(WeightRecord memory w1, int256 taken, Epoch start, int256 rho, int256 cap)
        internal
        pure
        returns (WeightRecord memory r)
    {
        r.tStart = start;
        int256 roomEnd = ONE - w1.floor - taken;
        int256 roomStart = ONE - weightAt(w1, start) - taken;
        if (roomEnd <= 0 || roomStart < 0) return r;
        int256 top = _min(cap, roomEnd * rho / ONE);
        int256 first = _min(top, roomStart * rho / ONE);
        int256 slope = w1.slope < 0 ? -w1.slope * rho / ONE : int256(0);
        r.vStart = first;
        r.floor = first;
        if (first >= top || slope == 0) {
            r.cap = first;
        } else {
            r.slope = slope;
            r.cap = top;
            if (w1.tStart > start) r.tStart = w1.tStart;
        }
    }

    /// @dev The registry certifies eligibility. The SWA bounds the resulting fractions
    /// against the whole open envelope, including positions already carved out of id 100.
    function validShare(int256 total, int256 share) internal pure returns (bool) {
        return share >= ONE / 10 && share <= ONE / 4 && total >= 0 && total <= ONE / 2 - share;
    }

    function portion(OpenStream memory open, int256 service, Epoch start, int256 share)
        internal
        pure
        returns (WeightRecord memory)
    {
        return envelope(open.consensus, service + open.fipCap, start, open.rho * share / ONE, open.cap * share / ONE);
    }

    function poolShare() private view returns (int256 share) {
        share = ONE;
        Position[] storage active = promotions().active;
        for (uint256 i; i < active.length; ++i) share -= active[i].share;
    }

    /// @dev The service record is identical with or without the optional rows.
    function gateBatch(int256 next, Epoch anchor, Epoch effective)
        internal
        view
        returns (WeightRecordUpdate[] memory updates)
    {
        OpenStream storage open = getOpenStream();
        Position[] storage active = promotions().active;
        updates = new WeightRecordUpdate[](open.id == 0 ? 1 : 2 + active.length);
        updates[0] = WeightRecordUpdate(SERVICE_ID, WeightRecord(next, 0, anchor, next, next));
        if (open.id == 0) return updates;
        updates[1] = WeightRecordUpdate(open.id, portion(open, next, effective, poolShare()));
        for (uint256 i; i < active.length; ++i) {
            Position storage p = active[i];
            updates[2 + i] = WeightRecordUpdate(p.id, portion(open, next, effective, p.share));
        }
    }

    /// @dev The pending pair remains separate until its common hold expires. A veto before
    /// that point can simply forget the pair. The high-water mark never rolls back.
    function settle() internal {
        Promotions storage book = promotions();
        if (book.pending.id == 0 || currentEpoch() < book.effective) return;
        if (book.adding) {
            book.active.push(book.pending);
        } else {
            uint256 i = indexOf(book.pending.id);
            for (; i + 1 < book.active.length; ++i) book.active[i] = book.active[i + 1];
            book.active.pop();
        }
        delete book.pending;
    }

    function indexOf(uint64 id) private view returns (uint256) {
        Position[] storage active = promotions().active;
        for (uint256 i; i < active.length; ++i) if (active[i].id == id) return i;
        revert InvalidOpenStream();
    }

    function requireEmpty() internal {
        settle();
        Promotions storage book = promotions();
        require(book.pending.id == 0 && book.active.length == 0, InvalidOpenStream());
    }

    event SlotQueued(uint64 indexed id, address indexed vault, int256 share, Epoch effective, bool adding);
    event NoCapacity(address indexed vault, Epoch effective);

    function queuePool(Position memory p, int256 service, Epoch start, bool adding) private {
        Promotions storage book = promotions();
        OpenStream storage open = getOpenStream();
        int256 remaining = poolShare() + (adding ? -p.share : p.share);
        WeightRecordUpdate[] memory updates = new WeightRecordUpdate[](adding ? 1 : 2);
        updates[0] = WeightRecordUpdate(open.id, portion(open, service, start, remaining));
        // Give back exactly this slice before removing its zero-weight record. This
        // order works both for the Solstice mock and for f02's stable queue.
        if (!adding) updates[1] = WeightRecordUpdate(p.id, WeightRecord(0, 0, start, 0, 0));
        FVMRewards.setWeightRecords(updates);
        GateParamsLibrary.getGateCheckSlot().pendingWeightUntil = start;
        book.pending = p;
        book.effective = start;
        book.adding = adding;
        emit SlotQueued(p.id, p.vault, p.share, start, adding);
    }

    function promote(address vault, int256 share, int256 service, Epoch start) external returns (uint64 id) {
        Promotions storage book = promotions();
        OpenStream storage open = getOpenStream();
        require(open.id == 100 && vault != address(0) && validShare(ONE - poolShare(), share), InvalidOpenStream());
        WeightRecord memory r = portion(open, service, start, share);
        if (r.vStart == 0) {
            emit NoCapacity(vault, start);
            return 0;
        }
        require(book.active.length < 3, InvalidOpenStream());
        for (uint256 i; i < book.active.length; ++i) require(book.active[i].vault != vault, InvalidOpenStream());
        if (book.highWater == 0) book.highWater = open.id;
        id = ++book.highWater;
        queuePool(Position(id, vault, share), service, start, true);
        Share[] memory shares = new Share[](1);
        shares[0] = Share(vault, FixedU18.wrap(uint256(ONE)));
        FVMRewards.registerStream(id, r, book.registry, shares, Epoch.unwrap(start));
    }

    function demote(uint64 id, int256 service, Epoch start) external {
        queuePool(promotions().active[indexOf(id)], service, start, false);
        FVMRewards.removeStream(id);
    }

    function cancelPair(uint64 id, PendingOp op) external {
        Promotions storage book = promotions();
        if (book.pending.id == 0 || currentEpoch() >= book.effective) return;
        PendingOp other = book.adding ? PendingOp.REGISTER : PendingOp.REMOVE;
        if (op == PendingOp.SET_WEIGHT) FVMRewards.cancelPending(book.pending.id, other);
        else if (op == other && id == book.pending.id) FVMRewards.cancelPendingWeight(PendingOp.SET_WEIGHT);
        else return;
        delete book.pending;
        GateParamsLibrary.getGateCheckSlot().pendingWeightUntil = Epoch.wrap(0);
    }

    function _min(int256 a, int256 b) private pure returns (int256) {
        return a < b ? a : b;
    }
}
