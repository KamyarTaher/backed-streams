// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {IF02OpenStream, ISraPairRegistry} from "./interfaces/IF02OpenStream.sol";
import {StreamVault} from "./StreamVault.sol";

/// @title BackedStreamsRegistry
/// @notice Backed Streams reference registry with separate per-stream accounting and a documented custody model.
/// @dev See README.md for custody and withdrawal rights, and sim/SPEC.md for the proposed protocol.
///
///      1. The SWA and SRA hold no FIL in this flow (FIP-0118 section 3). The registry holds collateral,
///         escrow, bonds and pending withdrawals in one balance. Each StreamVault receives rewards from
///         f02 until the registry sweeps them for settlement or burn.
///      2. Collateral-bounded quarterly grants with 7-day objection hold:
///         `grant = min(match * V / P, lam * K, c * E)`, scaled pro-rata if `sum(grants) > E`.
///         Increases wait `HOLD_EPOCHS` (20,160 epochs = 7 days) between `propose` and `install`.
///         Freezes, pauses and slashes take effect immediately via `f02`.
///      3. Cumulative per-quarter grant ceiling in `collect`:
///         One proposal per bound quarter can be installed once. Collections draw down the installed
///         grant until the next installation. Any reward surplus burns to `f099`.
///      4. Automatic f02 payable-row drain-and-burn on `slash`, `finishExit`, and `closeIdle`:
///         Every terminal path calls `f02.claim(openStreamId, [vault])` and sweeps the vault to `f099`,
///         guaranteeing dead rows can never accumulate toward `MAX_PAYABLE_ROWS_PER_STREAM = 128`.
///      5. Hardened `closeIdle` and `finishExit`:
///         Both reject `frozen` streams, streams with an active challenge, and streams with pending escrow,
///         preventing early collateral unlock or freeze bypass.
///      6. Bonded challenges and 30-day expiry acquittal:
///         Challengers post `max(500 FIL, 5% * K)`. Either SWA multisig can freeze instantly; both multisigs
///         together can slash (paying `bounty + bond` to the challenger and burning the rest plus escrow).
///         Failed or 30-day-expired challenges acquit the stream and award the bond to the operator.
///      7. Pull-over-push withdrawals + non-reentrant value transfers:
///         Operator payouts, challenger bounties/bonds, and closed-stream backer collateral are claimed via
///         pull payments (`withdraw` / `claimCollateral`), preventing reverting-receiver DoS on `slash`,
///         `collect`, `finishExit`, or `closeIdle`.
contract BackedStreamsRegistry {
    // -------------------------------------------------------------------------
    // Constants (exact match to FIP-0118 / f02.py / schedule.py / registry.py)
    // -------------------------------------------------------------------------

    uint256 public constant DENOM = 1e18; // FixedU18 WAD share denominator in f02
    uint256 public constant FIL = 1e18; // 1 FIL = 1e18 attoFIL
    uint256 public constant BPS = 10_000;
    uint256 public constant MAX_RECIPIENTS = 64; // f02 hard limit per explicit stream
    uint256 public constant MAX_HOSTED = MAX_RECIPIENTS - 1; // 63 hosted streams + 1 f099 burn row
    uint256 public constant EPOCHS_PER_DAY = 2_880;
    uint256 public constant HOLD_EPOCHS = 20_160; // 7 days
    uint256 public constant MAX_OPENING_PRICE = 1e36; // Overflow ceiling (1e18 FIL >> 2e9 FIL max supply)

    /// @notice Filecoin built-in burn actor `f099` in FEVM delegated ID address form (`0xff...0063`).
    address payable public constant BURN_ADDRESS = payable(address(0xff00000000000000000000000000000000000063));

    // -------------------------------------------------------------------------
    // Custom Errors
    // -------------------------------------------------------------------------

    error ZeroAddress();
    error InvalidMultisigs();
    error InvalidStreamId();
    error InvalidParams();
    error OnlyMultisig();
    error OnlyProposer();
    error OnlyOperator();
    error AlreadyApproved();
    error NoPendingApproval();
    error NoFreeRow();
    error OpeningPriceSlippage(uint256 actual, uint256 maxAllowed);
    error InsufficientMsgValue(uint256 sent, uint256 required);
    error ZeroAmount();
    error StreamNotLive();
    error StreamNotActive();
    error StreamNotExiting();
    error StreamIsFrozen();
    error StreamAlreadyFrozen();
    error ActiveChallenge();
    error ChallengeAlreadyActive();
    error InsufficientChallengerBond(uint256 sent, uint256 required);
    error NothingToAcquit();
    error NotYetExpired();
    error PairAlreadyBound();
    error VaultCannotBePayer();
    error InvalidQuarter();
    error ProposalActive();
    error QuarterAlreadyProposed();
    error NoPendingProposal();
    error HoldNotElapsed(uint256 currentEpoch, uint256 dueEpoch);
    error ZeroPrice();
    error ExitNotReady(uint64 currentQuarter, uint64 exitQuarter);
    error EscrowPending(uint256 pendingEscrow);
    error StillInShareMap();
    error ShareDropTooEarly();
    error StreamNotIdle(uint64 idleQuarters, uint64 required);
    error NotPaused();
    error CollateralLocked();
    error NothingToWithdraw();
    error TransferFailed();
    error Reentrancy();

    // -------------------------------------------------------------------------
    // Types
    // -------------------------------------------------------------------------

    enum StreamStatus {
        None,
        Active,
        Exiting,
        Closed,
        Slashed
    }

    struct Params {
        uint32 payoutPerCollateralBps; // Reference: 1,800 bps (0.18), rounded down from 0.181460759 at 15% exposure.
        uint32 matchBps; // 5_000 ($0.50 support per $1 settled)
        uint16 streamCapBps; // 2_500 (25% max of open-stream envelope per stream)
        uint16 upfrontBps; // u: 2_000 (20% released immediately)
        uint16 bountyBps; // b: 2_000 (20% of slashed collateral paid to prover)
        uint16 challengerBondBps; // 500 (5% of stream collateral)
        uint32 openingStepBps; // 12_500 (+25% after each opening)
        uint32 delayQuarters; // D: 2 quarters escrow delay
        uint32 idleQuarters; // 2 quarters with zero eligible volume
        uint64 openingHalfLife; // 86_400 epochs (30 days)
        uint64 challengeTimeoutEpochs; // 86_400 epochs (30 days to slash before auto-acquittal)
        uint128 openingBurn; // 100 FIL floor opening price (burned)
        uint128 challengerBondMin; // 500 FIL challenger bond floor
    }

    struct EscrowEntry {
        uint64 releaseQuarter;
        uint256 amount;
    }

    struct HostedStream {
        address operator;
        StreamStatus status;
        bool frozen;
        uint64 openedQuarter;
        uint64 exitRequestedQuarter;
        uint64 exitQuarter;
        uint64 idleQuarters;
        uint64 challengeEpoch;
        uint64 challengeNonce;
        uint256 collateral;
        uint256 postedVolumeUsd; // micro-USD posted during Days 0-3 (disputable until bindQuarter)
        uint256 volumeUsd; // micro-USD bound for grant computation
        uint256 quarterGrant; // approved quarterly grant ceiling
        uint256 remainingGrant; // uncollected part of the installed quarterly grant
        uint256 claimedInQuarter; // cumulative FIL kept against the installed grant
        uint256 escrowTotal; // sum of unvested escrow entries
        uint256 released; // cumulative FIL vested & credited to operator's claimable balance
        uint256 compensation; // cumulative challenger bonds awarded on failed challenges
        address challenger;
        uint256 challengeBond;
        bytes32 evidenceHash;
    }

    struct ProposedGrant {
        address vault;
        uint256 grant;
    }

    struct PendingProposal {
        bool active;
        uint64 dueEpoch;
        uint64 quarter;
        uint256 envelopeFil;
        uint256 effectivePriceMicro;
    }

    // -------------------------------------------------------------------------
    // Events
    // -------------------------------------------------------------------------

    event StreamOpened(
        address indexed vault,
        address indexed operator,
        uint64 quarter,
        uint256 openingBurned,
        uint256 initialCollateral
    );
    event StreamBacked(address indexed vault, address indexed backer, uint256 amount, uint256 totalCollateral);
    event PairRegistered(address indexed vault, address indexed payer, address indexed operator);
    event PairUnregistered(address indexed vault, address indexed payer, address indexed operator);
    event VolumePosted(address indexed vault, uint64 indexed quarter, uint256 volumeUsdMicro);
    event VolumeDisputeResolved(address indexed vault, uint64 indexed quarter, uint256 verifiedVolumeUsdMicro);
    event QuarterBound(uint64 indexed quarter, uint256 liveStreamCount);
    event GrantsProposed(
        uint64 indexed quarter, uint64 dueEpoch, uint256 envelopeFil, uint256 effectivePriceMicro, uint256 streamCount
    );
    event GrantsInstalled(uint64 indexed quarter, uint256 totalGranted, uint256 recipientCount);
    event Collected(uint64 indexed quarter, uint256 totalKept, uint256 totalBurnedNow, uint256 totalVested);
    event ExitRequested(address indexed vault, uint64 exitQuarter);
    event ExitFinished(address indexed vault, uint256 unlockedCollateral, uint256 drainedAndBurned);
    event IdleStreamClosed(address indexed vault, uint256 unlockedCollateral, uint256 drainedAndBurned);
    event StreamChallenged(address indexed vault, address indexed challenger, uint256 bond, bytes32 evidenceHash);
    event StreamFrozen(address indexed vault, address indexed byMultisig);
    event StreamSlashed(address indexed vault, address indexed beneficiary, uint256 bounty, uint256 totalBurnedNow);
    event StreamAcquitted(address indexed vault, address indexed operator, uint256 awardedBond);
    event Paused(address indexed byMultisig);
    event Unpaused();
    event GovernancePriceUpdated(uint256 priceUsdMicro);
    event ActionApproved(bytes32 indexed actionHash, address indexed approver);
    event ActionExecuted(bytes32 indexed actionHash, address indexed executor);
    event ApprovalCancelled(bytes32 indexed actionHash, address indexed canceller);
    event Withdrawn(address indexed account, uint256 amount);
    event CollateralClaimed(address indexed vault, address indexed backer, uint256 amount);

    // -------------------------------------------------------------------------
    // Immutable Configuration
    // -------------------------------------------------------------------------

    IF02OpenStream public immutable f02;
    ISraPairRegistry public immutable sra; // optional read-only pair exclusivity oracle (address(0) allowed)
    uint64 public immutable openStreamId; // f02 stream ID (>= 100, default 100)
    address public immutable multisig1;
    address public immutable multisig2;
    address public immutable keeper; // optional automated quarter/proposal crank (address(0) allowed)

    // -------------------------------------------------------------------------
    // State Variables
    // -------------------------------------------------------------------------

    Params private _params;
    uint64 public currentQuarter;
    uint64 public lastProposedQuarter;
    uint64 public installedQuarter;
    uint64 public pauseNonce;
    bool public paused;
    bool private _hasProposed; // Quarter zero is a valid initial quarter and also the default uint64 value.

    // Governance floor price in micro-USD per FIL (P = max(governancePriceMicro, feedPriceMicro)).
    uint256 public governancePriceMicro;

    // Exponential-climb / linear-halving opening price state.
    uint256 public lastOpeningPrice;
    uint64 public lastOpeningEpoch;

    // Live hosted streams (Active or Exiting). Always `liveVaults.length <= MAX_HOSTED (63)`.
    address[] private _liveVaults;
    mapping(address => uint256) private _liveVaultIndex; // 1-based index into `_liveVaults`
    mapping(address => bool) public isVault;
    mapping(address => HostedStream) private _streams;
    mapping(address => EscrowEntry[]) private _escrows;

    // Backer collateral ledger (O(1) post-closure pull claims, immune to backer-spam DoS).
    mapping(address => mapping(address => uint256)) public backerCollateral;

    // Filecoin Pay (payer, operator) pair binding (O(1) automatic release when owning vault is no longer live).
    mapping(bytes32 => address) private _pairOwner;

    // Current f02 share-map mirror (needed because f02 exposes no read methods).
    uint256 public shareRecipientCount;
    mapping(address => bool) public inShareMap;

    // Pending 7-day hold proposal.
    PendingProposal public pendingProposal;
    ProposedGrant[] private _proposedGrants;

    // 2-of-2 multisig unanimous action approvals.
    mapping(bytes32 => address) public pendingApprovals;

    // Pull-payment balances (operator payouts, operator compensations, challenger bounties & refunded bonds).
    mapping(address => uint256) public claimable;

    // Global accounting mirrors for exact solvency verification.
    uint256 public totalLockedCollateral;
    uint256 public totalUnlockedCollateral;
    uint256 public totalEscrowed;
    uint256 public totalPendingWithdrawals;
    uint256 public totalChallengerBonds;
    uint256 public totalBurned;
    uint256 public totalOpeningBurned;
    uint256 public totalBountiesPaid;

    // Simple FEVM-safe reentrancy lock (no EIP-1153 TSTORE dependency).
    uint256 private _reentrancyLock = 1;

    // -------------------------------------------------------------------------
    // Modifiers
    // -------------------------------------------------------------------------

    modifier nonReentrant() {
        _nonReentrantEnter();
        _;
        _reentrancyLock = 1;
    }

    modifier onlyMultisig() {
        _onlyMultisig();
        _;
    }

    modifier onlyProposer() {
        _onlyProposer();
        _;
    }

    function _nonReentrantEnter() internal {
        if (_reentrancyLock != 1) revert Reentrancy();
        _reentrancyLock = 2;
    }

    function _onlyMultisig() internal view {
        if (msg.sender != multisig1 && msg.sender != multisig2) revert OnlyMultisig();
    }

    function _onlyProposer() internal view {
        if (msg.sender != multisig1 && msg.sender != multisig2 && (keeper == address(0) || msg.sender != keeper)) {
            revert OnlyProposer();
        }
    }

    // -------------------------------------------------------------------------
    // Constructor & Default Params
    // -------------------------------------------------------------------------

    constructor(
        IF02OpenStream f02_,
        ISraPairRegistry sra_,
        uint64 openStreamId_,
        address multisig1_,
        address multisig2_,
        address keeper_,
        uint64 initialQuarter_,
        uint256 initialGovernancePriceMicro_,
        Params memory params_
    ) {
        if (address(f02_) == address(0)) revert ZeroAddress();
        if (multisig1_ == address(0) || multisig2_ == address(0) || multisig1_ == multisig2_) {
            revert InvalidMultisigs();
        }
        if (openStreamId_ < 100) revert InvalidStreamId();
        _validateParams(params_);

        f02 = f02_;
        sra = sra_;
        openStreamId = openStreamId_;
        multisig1 = multisig1_;
        multisig2 = multisig2_;
        keeper = keeper_;
        currentQuarter = initialQuarter_;
        governancePriceMicro = initialGovernancePriceMicro_;
        _params = params_;
        lastOpeningPrice = params_.openingBurn;
        lastOpeningEpoch = uint64(block.number);
    }

    // -------------------------------------------------------------------------
    // Views
    // -------------------------------------------------------------------------

    function getParams() external view returns (Params memory) {
        return _params;
    }

    function isLive(address vault) public view returns (bool) {
        StreamStatus st = _streams[vault].status;
        return st == StreamStatus.Active || st == StreamStatus.Exiting;
    }

    function getStream(address vault) external view returns (HostedStream memory) {
        return _streams[vault];
    }

    function liveVaultCount() external view returns (uint256) {
        return _liveVaults.length;
    }

    function liveVaultAt(uint256 index) external view returns (address) {
        return _liveVaults[index];
    }

    function liveVaults() external view returns (address[] memory) {
        return _liveVaults;
    }

    function escrowCount(address vault) external view returns (uint256) {
        return _escrows[vault].length;
    }

    function escrowAt(address vault, uint256 index) external view returns (EscrowEntry memory) {
        return _escrows[vault][index];
    }

    function proposedGrantCount() external view returns (uint256) {
        return _proposedGrants.length;
    }

    /// @notice Returns the current live vault owning `(payer, operator)`, or `address(0)` if unbound.
    function pairOwner(address payer, address operator) public view returns (address) {
        address owner = _pairOwner[_pairKey(payer, operator)];
        return isLive(owner) ? owner : address(0);
    }

    /// @notice Exact opening burn price at `epoch`, halving linearly every 30 days down to `openingBurn`.
    /// @dev Mirrors `Registry.opening_price` in `sim/backedstreams/registry.py`.
    function openingPriceAt(uint256 epoch) public view returns (uint256) {
        uint256 price = lastOpeningPrice;
        uint256 last = lastOpeningEpoch;
        if (epoch > last) {
            uint256 elapsed = epoch - last;
            uint256 halfLife = _params.openingHalfLife;
            uint256 halvings = elapsed / halfLife;
            uint256 rest = elapsed % halfLife;
            if (halvings >= 256) {
                return _params.openingBurn;
            }
            price >>= halvings;
            price -= _mulDiv(price, rest, 2 * halfLife);
        }
        return price > _params.openingBurn ? price : _params.openingBurn;
    }

    /// @notice Current opening burn price at `block.number`.
    function currentOpeningPrice() external view returns (uint256) {
        return openingPriceAt(block.number);
    }

    /// @notice Minimum bond required to challenge `vault`: `max(500 FIL, 5% * K)`.
    function challengerBond(address vault) public view returns (uint256) {
        uint256 pct = _mulDiv(_streams[vault].collateral, _params.challengerBondBps, BPS);
        return pct > _params.challengerBondMin ? pct : _params.challengerBondMin;
    }

    /// @notice Preview of quarterly grants for active, unfrozen streams.
    /// @dev An empty envelope needs no price conversion and can retire the previous share map.
    function previewGrants(uint256 envelopeFil, uint256 feedPriceMicro)
        public
        view
        returns (ProposedGrant[] memory grants, uint256 effectivePriceMicro)
    {
        effectivePriceMicro = feedPriceMicro > governancePriceMicro ? feedPriceMicro : governancePriceMicro;
        if (effectivePriceMicro == 0 && envelopeFil != 0) revert ZeroPrice();
        if (paused || envelopeFil == 0) {
            return (new ProposedGrant[](0), effectivePriceMicro);
        }

        uint256 n = _liveVaults.length;
        address[] memory tmpVaults = new address[](n);
        uint256[] memory tmpGrants = new uint256[](n);
        uint256 count = 0;
        uint256 totalWanted = 0;
        uint256 capLimit = _mulDiv(envelopeFil, _params.streamCapBps, BPS);
        // FIL is exactly divisible by BPS. Scaling here leaves the full uint256 price range available.
        uint256 matchScale = uint256(_params.matchBps) * FIL / BPS;

        for (uint256 i = 0; i < n; i++) {
            address vault = _liveVaults[i];
            HostedStream storage s = _streams[vault];
            if (s.frozen || s.status != StreamStatus.Active) continue;

            uint256 backed = _mulDiv(s.collateral, _params.payoutPerCollateralBps, BPS);
            uint256 g =
                _mulDivCapped(s.volumeUsd, matchScale, effectivePriceMicro, backed < capLimit ? backed : capLimit);

            if (g > 0) {
                tmpVaults[count] = vault;
                tmpGrants[count] = g;
                totalWanted += g;
                count++;
            }
        }

        grants = new ProposedGrant[](count);
        for (uint256 i = 0; i < count; i++) {
            uint256 g = totalWanted > envelopeFil ? _mulDiv(tmpGrants[i], envelopeFil, totalWanted) : tmpGrants[i];
            grants[i] = ProposedGrant({vault: tmpVaults[i], grant: g});
        }
    }

    /// @notice Total liabilities tracked by this contract (must always be `<= address(this).balance`).
    function totalLiabilities() external view returns (uint256) {
        return totalLockedCollateral + totalUnlockedCollateral + totalEscrowed + totalPendingWithdrawals
            + totalChallengerBonds;
    }

    // -------------------------------------------------------------------------
    // Permissionless Stream Lifecycle: Open, Back, Pairs
    // -------------------------------------------------------------------------

    /// @notice Opens a new hosted stream with its own non-reverting `StreamVault`.
    /// @param operator Stream operator address (receives vested payouts & challenge compensation).
    /// @param initialCollateral Initial FIL collateral locked behind the stream (may be 0 and topped up via `back`).
    /// @param maxOpeningPrice Slippage ceiling on the burned opening price.
    /// @return vault Newly deployed `StreamVault` address (serves as the stream's f02 recipient ID).
    function open(address operator, uint256 initialCollateral, uint256 maxOpeningPrice)
        external
        payable
        nonReentrant
        returns (address vault)
    {
        if (operator == address(0)) revert ZeroAddress();
        if (_liveVaults.length >= MAX_HOSTED) revert NoFreeRow();

        uint256 price = openingPriceAt(block.number);
        if (price > maxOpeningPrice) revert OpeningPriceSlippage(price, maxOpeningPrice);
        uint256 required = price + initialCollateral;
        if (msg.value < required) revert InsufficientMsgValue(msg.value, required);

        // Update exponential opening price curve (+25% per opening, capped against overflow).
        uint256 nextPrice = _mulDiv(price, _params.openingStepBps, BPS);
        lastOpeningPrice = nextPrice > MAX_OPENING_PRICE ? MAX_OPENING_PRICE : nextPrice;
        lastOpeningEpoch = uint64(block.number);

        // Deploy minimal non-reverting per-stream vault.
        vault = address(new StreamVault(address(this)));
        isVault[vault] = true;

        _liveVaults.push(vault);
        _liveVaultIndex[vault] = _liveVaults.length;

        HostedStream storage s = _streams[vault];
        s.operator = operator;
        s.status = StreamStatus.Active;
        s.openedQuarter = currentQuarter;
        s.collateral = initialCollateral;

        if (initialCollateral > 0) {
            backerCollateral[vault][msg.sender] += initialCollateral;
            totalLockedCollateral += initialCollateral;
        }

        totalOpeningBurned += price;
        totalBurned += price;

        emit StreamOpened(vault, operator, currentQuarter, price, initialCollateral);

        // Burn opening fee to f099 immediately.
        _sendValue(BURN_ADDRESS, price);

        // Refund any overpayment above `price + initialCollateral`.
        uint256 refund = msg.value - required;
        if (refund > 0) {
            _sendValue(payable(msg.sender), refund);
        }
    }

    /// @notice Adds collateral behind an active, unfrozen, unchallenged stream.
    /// @dev Anyone (operator or third-party backer) may back a stream. Backed FIL is slashed with the stream.
    function back(address vault) external payable nonReentrant {
        if (msg.value == 0) revert ZeroAmount();
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Active) revert StreamNotActive();
        if (s.frozen) revert StreamIsFrozen();
        if (s.challenger != address(0)) revert ActiveChallenge();

        s.collateral += msg.value;
        backerCollateral[vault][msg.sender] += msg.value;
        totalLockedCollateral += msg.value;

        emit StreamBacked(vault, msg.sender, msg.value, s.collateral);
    }

    /// @notice Registers a Filecoin Pay `(payer, operator)` pair for `vault`.
    /// @dev Enforces global pair uniqueness across all hosted streams and (if configured) the SRA.
    ///      Rejects any deployed `StreamVault` as a payer to block direct self-funding loops.
    function registerPair(address vault, address payer, address payOperator) external {
        if (payer == address(0) || payOperator == address(0)) revert ZeroAddress();
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Active) revert StreamNotActive();
        if (msg.sender != s.operator) revert OnlyOperator();
        if (s.frozen) revert StreamIsFrozen();
        if (isVault[payer]) revert VaultCannotBePayer();

        bytes32 key = _pairKey(payer, payOperator);
        if (isLive(_pairOwner[key])) revert PairAlreadyBound();
        if (address(sra) != address(0) && sra.isPairBound(payer, payOperator)) revert PairAlreadyBound();

        _pairOwner[key] = vault;
        emit PairRegistered(vault, payer, payOperator);
    }

    /// @notice Releases a `(payer, operator)` pair currently bound to `vault`.
    function unregisterPair(address vault, address payer, address payOperator) external {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();
        if (msg.sender != s.operator) revert OnlyOperator();

        bytes32 key = _pairKey(payer, payOperator);
        if (_pairOwner[key] == vault) {
            delete _pairOwner[key];
            emit PairUnregistered(vault, payer, payOperator);
        }
    }

    // -------------------------------------------------------------------------
    // Quarterly Volume Posting, Dispute Resolution, Proposal (7d Hold) & Install
    // -------------------------------------------------------------------------

    /// @notice Operator posts settled eligible Filecoin Pay volume (in micro-USD) for the upcoming quarter bind.
    function postVolume(address vault, uint256 volumeUsdMicro) external {
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Active) revert StreamNotActive();
        if (msg.sender != s.operator) revert OnlyOperator();
        if (s.frozen) revert StreamIsFrozen();

        s.postedVolumeUsd = volumeUsdMicro;
        emit VolumePosted(vault, currentQuarter, volumeUsdMicro);
    }

    /// @notice Both multisigs resolve a disputed volume figure, replacing it with the recomputed value.
    function resolveDispute(address vault, uint256 verifiedVolumeUsdMicro)
        external
        onlyMultisig
        returns (bool executed)
    {
        if (!isLive(vault)) revert StreamNotLive();
        bytes32 actionHash = keccak256(abi.encode("RESOLVE_DISPUTE", vault, currentQuarter, verifiedVolumeUsdMicro));
        if (!_requireUnanimous(actionHash)) return false;

        _streams[vault].postedVolumeUsd = verifiedVolumeUsdMicro;
        emit VolumeDisputeResolved(vault, currentQuarter, verifiedVolumeUsdMicro);
        return true;
    }

    /// @notice Advances to `nextQuarter` and binds all live streams' posted volumes, updating idle counters.
    /// @dev An uninstalled proposal expires here. The installed map stays in force until replaced.
    function bindQuarter(uint64 nextQuarter) external onlyProposer {
        if (nextQuarter <= currentQuarter) revert InvalidQuarter();
        if (pendingProposal.active) _clearProposal();
        currentQuarter = nextQuarter;

        uint256 n = _liveVaults.length;
        for (uint256 i = 0; i < n; i++) {
            HostedStream storage s = _streams[_liveVaults[i]];
            uint256 vol = s.postedVolumeUsd;
            s.volumeUsd = vol;
            s.postedVolumeUsd = 0;
            if (vol > 0) {
                s.idleQuarters = 0;
            } else {
                s.idleQuarters += 1;
            }
        }
        emit QuarterBound(nextQuarter, n);
    }

    /// @notice Publishes grants once per bound quarter for a 7-day objection window.
    /// @dev Neither installation nor cancellation by pause permits a second proposal in that quarter.
    function propose(uint256 envelopeFil, uint256 feedPriceMicro) external onlyProposer {
        if (pendingProposal.active) revert ProposalActive();
        if (_hasProposed && lastProposedQuarter == currentQuarter) revert QuarterAlreadyProposed();

        (ProposedGrant[] memory grants, uint256 effectivePrice) = previewGrants(envelopeFil, feedPriceMicro);

        for (uint256 i = 0; i < grants.length; i++) {
            _proposedGrants.push(grants[i]);
        }

        uint64 dueEpoch = uint64(block.number + HOLD_EPOCHS);
        pendingProposal = PendingProposal({
            active: true,
            dueEpoch: dueEpoch,
            quarter: currentQuarter,
            envelopeFil: envelopeFil,
            effectivePriceMicro: effectivePrice
        });
        lastProposedQuarter = currentQuarter;
        _hasProposed = true;

        emit GrantsProposed(currentQuarter, dueEpoch, envelopeFil, effectivePrice, grants.length);
    }

    /// @notice Permissionlessly installs a matured proposal into `f02` via `setShares`.
    /// @dev Any stream frozen, exiting, slashed, or closed during the 7-day hold is dropped and its share
    ///      burns to `f099` instead of enriching other streams. Shares always sum to exactly `DENOM` (`1e18`).
    function install() external nonReentrant returns (uint256 totalGranted) {
        if (!pendingProposal.active) revert NoPendingProposal();
        if (block.number < pendingProposal.dueEpoch) {
            revert HoldNotElapsed(block.number, pendingProposal.dueEpoch);
        }

        _clearShares({resetGrants: true});

        uint64 proposalQuarter = pendingProposal.quarter;
        IF02OpenStream.Share[] memory shares;
        (shares, totalGranted, shareRecipientCount) = _applyProposalGrants(pendingProposal.envelopeFil);
        installedQuarter = proposalQuarter;
        _clearProposal();

        emit GrantsInstalled(currentQuarter, totalGranted, shareRecipientCount);
        f02.setShares(openStreamId, shares);
    }

    function _clearProposal() internal {
        delete pendingProposal;
        delete _proposedGrants;
    }

    // All recipients are live. Pausing removes shares but preserves the cap on pre-pause accrual.
    function _clearShares(bool resetGrants) internal {
        uint256 liveCount = _liveVaults.length;
        for (uint256 i = 0; i < liveCount; i++) {
            address vault = _liveVaults[i];
            delete inShareMap[vault];
            if (resetGrants) {
                HostedStream storage s = _streams[vault];
                s.quarterGrant = 0;
                s.remainingGrant = 0;
                s.claimedInQuarter = 0;
            }
        }
        shareRecipientCount = 0;
    }

    function _applyProposalGrants(uint256 envelopeFil)
        internal
        returns (IF02OpenStream.Share[] memory shares, uint256 totalGranted, uint256 recipientCount)
    {
        uint256 propLen = _proposedGrants.length;
        IF02OpenStream.Share[] memory tmp = new IF02OpenStream.Share[](propLen);
        uint256 sumShares = 0;

        if (!paused && envelopeFil > 0) {
            for (uint256 i = 0; i < propLen; i++) {
                (uint256 granted, uint256 share) =
                    _installSingleGrant(_proposedGrants[i].vault, _proposedGrants[i].grant, envelopeFil);
                if (share == 0) continue;
                tmp[recipientCount] = IF02OpenStream.Share({wallet: _proposedGrants[i].vault, share: share});
                recipientCount++;
                sumShares += share;
                totalGranted += granted;
            }
        }

        uint256 burnShare = DENOM - sumShares;
        shares = new IF02OpenStream.Share[](recipientCount + (burnShare > 0 ? 1 : 0));
        for (uint256 i = 0; i < recipientCount; i++) {
            shares[i] = tmp[i];
        }
        if (burnShare > 0) {
            shares[recipientCount] = IF02OpenStream.Share({wallet: BURN_ADDRESS, share: burnShare});
        }
    }

    function _installSingleGrant(address vault, uint256 g, uint256 envelopeFil)
        internal
        returns (uint256 granted, uint256 share)
    {
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Active || s.frozen || g == 0) return (0, 0);

        // Check the collateral bound again at installation.
        uint256 maxBacked = _mulDiv(s.collateral, _params.payoutPerCollateralBps, BPS);
        if (g > maxBacked) g = maxBacked;

        share = _mulDiv(g, DENOM, envelopeFil);
        if (share == 0) return (0, 0);

        s.quarterGrant = g;
        s.remainingGrant = g;
        inShareMap[vault] = true;
        return (g, share);
    }

    // -------------------------------------------------------------------------
    // Collection & Cumulative Quarterly Grant Ceiling + Escrow Vesting
    // -------------------------------------------------------------------------

    /// @notice Permissionlessly claims f02 accruals for all live vaults, enforces each vault's cumulative
    ///         quarterly grant ceiling, burns any surplus to `f099`, escrows `(1 - u)` until at least
    ///         `max(currentQuarter + D, installedQuarter + D + 1)`, and vests maturing escrow tranches to
    ///         operator pull-payment balances.
    /// @dev Anchoring release at `installedQuarter + D + 1` prevents early `collect()` before the next
    ///      `bindQuarter` from shortening escrow by a quarter; `currentQuarter + D` preserves the full delay
    ///      if collection is delayed across multiple quarters without a fresh install.
    function collect() external nonReentrant returns (uint256 totalKept, uint256 totalBurnedNow, uint256 totalVested) {
        uint256 n = _liveVaults.length;
        if (n == 0) return (0, 0, 0);

        address[] memory vaults = _liveVaults;
        f02.claim(openStreamId, vaults); // Account for actual transfers via sweep, including earlier claims.

        uint64 q = currentQuarter;
        uint256 upfrontBps = _params.upfrontBps;
        uint64 delayQ = _params.delayQuarters;
        uint64 minRelease = installedQuarter + delayQ + 1;
        uint64 releaseQuarter = q + delayQ;
        if (releaseQuarter < minRelease) releaseQuarter = minRelease;

        for (uint256 i = 0; i < n; i++) {
            address vault = vaults[i];
            uint256 swept = StreamVault(payable(vault)).sweep(payable(address(this)));
            HostedStream storage s = _streams[vault];

            if (s.frozen) {
                // Frozen streams burn any swept accrual and NEVER vest maturing escrow while frozen.
                totalBurnedNow += swept;
                continue;
            }

            uint256 vested = 0;
            if (swept > 0) {
                uint256 kept = swept < s.remainingGrant ? swept : s.remainingGrant;
                s.remainingGrant -= kept;
                s.claimedInQuarter += kept;
                totalKept += kept;
                totalBurnedNow += swept - kept;

                vested = _mulDiv(kept, upfrontBps, BPS);
                uint256 deferred = kept - vested;

                if (deferred > 0) {
                    _pushEscrow(vault, s, releaseQuarter, deferred);
                }
            }

            vested += _releaseMaturedEscrow(vault, s, q);
            if (vested > 0) {
                s.released += vested;
                claimable[s.operator] += vested;
                totalPendingWithdrawals += vested;
                totalVested += vested;
            }
        }

        emit Collected(q, totalKept, totalBurnedNow, totalVested);

        if (totalBurnedNow > 0) {
            totalBurned += totalBurnedNow;
            _sendValue(BURN_ADDRESS, totalBurnedNow);
        }
    }

    // -------------------------------------------------------------------------
    // Orderly Exit & Idle Closure (with Automatic f02 Payable Drain-and-Burn)
    // -------------------------------------------------------------------------

    /// @notice Operator initiates orderly exit. No new grants are awarded from now on; collateral stays
    ///         locked and slashable until `exitQuarter` and until all escrow tranches have vested.
    function askExit(address vault) external {
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Active) revert StreamNotActive();
        if (msg.sender != s.operator) revert OnlyOperator();
        if (s.frozen) revert StreamIsFrozen();

        s.status = StreamStatus.Exiting;
        s.exitRequestedQuarter = currentQuarter;
        s.exitQuarter = currentQuarter + _params.delayQuarters + 1;

        emit ExitRequested(vault, s.exitQuarter);
    }

    /// @notice Optional liveness helper: once a later quarter has started after `askExit`, anyone may
    ///         drop an exiting stream's share row to `f099` without waiting for a new `install()`.
    function dropExitingShare(address vault) external nonReentrant {
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Exiting) revert StreamNotExiting();
        if (currentQuarter <= s.exitRequestedQuarter) revert ShareDropTooEarly();
        _removeFromShareMapAndBurn(vault);
    }

    /// @notice Finalizes an orderly exit once the escrow delay has elapsed, no escrow remains,
    ///         the stream is unfrozen and unchallenged, and it has left the f02 share map.
    /// @dev Drains and burns any folded f02 `payable[vault]` row so dead rows never leak toward 128.
    function finishExit(address vault) external nonReentrant returns (uint256 unlockedCollateral) {
        HostedStream storage s = _streams[vault];
        if (s.status != StreamStatus.Exiting) revert StreamNotExiting();
        _requireClosable(s);
        if (inShareMap[vault]) revert StillInShareMap();

        // Drain and burn any residual f02 payable row for this vault.
        uint256 drained;
        (unlockedCollateral, drained) = _finalizeClosure(vault, s);
        emit ExitFinished(vault, unlockedCollateral, drained);
    }

    /// @notice Permissionlessly closes an idle stream (`idleQuarters >= _params.idleQuarters`) to free its row.
    /// @dev A requested exit must also reach its exit quarter, even if the stream has become idle.
    function closeIdle(address vault) external nonReentrant returns (uint256 unlockedCollateral) {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();
        _requireClosable(s);
        if (s.idleQuarters < _params.idleQuarters) revert StreamNotIdle(s.idleQuarters, _params.idleQuarters);

        _removeFromShareMapAndBurn(vault);

        // Drain and burn any folded f02 payable row for this vault.
        uint256 drained;
        (unlockedCollateral, drained) = _finalizeClosure(vault, s);
        emit IdleStreamClosed(vault, unlockedCollateral, drained);
    }

    function _requireClosable(HostedStream storage s) internal view {
        if (s.frozen) revert StreamIsFrozen();
        if (s.challenger != address(0)) revert ActiveChallenge();
        if (s.status == StreamStatus.Exiting && currentQuarter < s.exitQuarter) {
            revert ExitNotReady(currentQuarter, s.exitQuarter);
        }
        if (s.escrowTotal > 0) revert EscrowPending(s.escrowTotal);
    }

    function _finalizeClosure(address vault, HostedStream storage s)
        internal
        returns (uint256 unlockedCollateral, uint256 drained)
    {
        drained = _claimAndSweep(vault, BURN_ADDRESS);
        if (drained > 0) totalBurned += drained;
        unlockedCollateral = s.collateral;
        s.status = StreamStatus.Closed;
        s.remainingGrant = 0;
        s.quarterGrant = 0;
        totalLockedCollateral -= unlockedCollateral;
        totalUnlockedCollateral += unlockedCollateral;
        _removeLiveVault(vault);
    }

    // -------------------------------------------------------------------------
    // Challenge, Freeze, Slash, Acquit, Emergency Pause
    // -------------------------------------------------------------------------

    /// @notice Permissionlessly challenges a live (Active or Exiting) stream by posting `max(500 FIL, 5% * K)`.
    /// @dev Exiting streams stay challengeable and slashable until `finishExit` completes.
    function challenge(address vault, bytes32 evidenceHash) external payable nonReentrant {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();
        if (s.challenger != address(0)) revert ChallengeAlreadyActive();

        uint256 required = challengerBond(vault);
        if (msg.value < required) revert InsufficientChallengerBond(msg.value, required);

        s.challenger = msg.sender;
        s.challengeBond = msg.value;
        s.challengeEpoch = uint64(block.number);
        s.evidenceHash = evidenceHash;
        totalChallengerBonds += msg.value;

        emit StreamChallenged(vault, msg.sender, msg.value, evidenceHash);
    }

    /// @notice Either SWA multisig alone freezes a stream immediately.
    /// @dev Replaces `vault` with `BURN_ADDRESS` (`f099`) in the same message so its share burns
    ///      from the very next block (vs 7 days for an SWA weight write).
    function freeze(address vault) external nonReentrant onlyMultisig {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();
        if (s.frozen) revert StreamAlreadyFrozen();

        s.frozen = true;
        emit StreamFrozen(vault, msg.sender);

        _removeFromShareMapAndBurn(vault);
    }

    /// @notice Both SWA multisigs unanimously slash a proven fake stream (executes on 2nd approval, same message).
    /// @dev Pays `bounty` (20% of collateral) + refunded challenger bond to the challenger (or `fallbackBeneficiary`
    ///      if no challenger exists; burns bounty if `fallbackBeneficiary == address(0)`). Burns the remaining
    ///      collateral, all unvested escrow, AND drains/burns any folded `f02.payable[vault]` row.
    function slash(address vault, address fallbackBeneficiary)
        external
        nonReentrant
        onlyMultisig
        returns (bool executed, uint256 bounty)
    {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();

        bytes32 actionHash = keccak256(abi.encode("SLASH", vault, s.challengeNonce, fallbackBeneficiary));
        if (!_requireUnanimous(actionHash)) return (false, 0);

        _removeFromShareMapAndBurn(vault);

        // Claim and sweep any folded f02 payable row for this vault so dead rows never accumulate toward 128.
        uint256 unclaimed = _claimAndSweep(vault, payable(address(this)));

        uint256 collateral = s.collateral;
        uint256 escrowed = s.escrowTotal;
        address challengerAddr = s.challenger;
        uint256 bond = s.challengeBond;

        address beneficiary = challengerAddr != address(0) ? challengerAddr : fallbackBeneficiary;
        bounty = beneficiary != address(0) ? _mulDiv(collateral, _params.bountyBps, BPS) : 0;

        // Clear stream state before external value transfers.
        delete _escrows[vault];
        s.escrowTotal = 0;
        s.collateral = 0;
        s.quarterGrant = 0;
        s.remainingGrant = 0;
        s.challenger = address(0);
        s.challengeBond = 0;
        s.challengeEpoch = 0;
        s.evidenceHash = bytes32(0);
        s.frozen = true;
        s.status = StreamStatus.Slashed;

        totalLockedCollateral -= collateral;
        totalEscrowed -= escrowed;
        if (bond > 0) {
            totalChallengerBonds -= bond;
        }

        uint256 creditAmount = bounty + bond;
        if (creditAmount > 0) {
            // Pull payment prevents a reverting challenger/beneficiary from blocking `slash`.
            claimable[beneficiary] += creditAmount;
            totalPendingWithdrawals += creditAmount;
            totalBountiesPaid += bounty;
        }

        uint256 burnAmount = (collateral - bounty) + escrowed + unclaimed;
        _removeLiveVault(vault);

        if (burnAmount > 0) {
            totalBurned += burnAmount;
        }
        emit StreamSlashed(vault, beneficiary, bounty, burnAmount);

        if (burnAmount > 0) {
            _sendValue(BURN_ADDRESS, burnAmount);
        }
        return (true, bounty);
    }

    /// @notice Acquits a challenged or frozen stream, unfreezing it and awarding any challenger bond to the operator.
    /// @dev Two valid paths:
    ///      1. Permissionless once `block.number >= challengeEpoch + challengeTimeoutEpochs` (30-day expiry).
    ///      2. Early 2-of-2 unanimous multisig acquittal (also handles unfreezing when no challenge is active).
    function acquit(address vault) external nonReentrant returns (bool executed, uint256 awardedBond) {
        HostedStream storage s = _streams[vault];
        if (!isLive(vault)) revert StreamNotLive();
        if (!s.frozen && s.challenger == address(0)) revert NothingToAcquit();

        bool expired =
            s.challenger != address(0) && block.number >= uint256(s.challengeEpoch) + _params.challengeTimeoutEpochs;
        if (!expired) {
            if (msg.sender != multisig1 && msg.sender != multisig2) revert NotYetExpired();
            bytes32 actionHash = keccak256(abi.encode("ACQUIT", vault, s.challengeNonce));
            if (!_requireUnanimous(actionHash)) return (false, 0);
        }

        awardedBond = s.challengeBond;
        s.frozen = false;
        s.challenger = address(0);
        s.challengeBond = 0;
        s.challengeEpoch = 0;
        s.evidenceHash = bytes32(0);
        s.challengeNonce += 1;

        if (awardedBond > 0) {
            totalChallengerBonds -= awardedBond;
            s.compensation += awardedBond;
            claimable[s.operator] += awardedBond;
            totalPendingWithdrawals += awardedBond;
        }

        emit StreamAcquitted(vault, s.operator, awardedBond);
        return (true, awardedBond);
    }

    /// @notice Either SWA multisig alone pauses the registry immediately, routing 100% of stream 100 to `f099`.
    function pause() external nonReentrant onlyMultisig {
        paused = true;
        pauseNonce += 1;
        _clearProposal();
        _clearShares({resetGrants: false});

        emit Paused(msg.sender);

        IF02OpenStream.Share[] memory burnAll = new IF02OpenStream.Share[](1);
        burnAll[0] = IF02OpenStream.Share({wallet: BURN_ADDRESS, share: DENOM});
        f02.setShares(openStreamId, burnAll);
    }

    /// @notice Both SWA multisigs unanimously lift an emergency pause.
    function unpause() external onlyMultisig returns (bool executed) {
        if (!paused) revert NotPaused();
        bytes32 actionHash = keccak256(abi.encode("UNPAUSE", pauseNonce));
        if (!_requireUnanimous(actionHash)) return false;
        paused = false;
        emit Unpaused();
        return true;
    }

    /// @notice Both SWA multisigs unanimously update the governance FIL/USD floor price (in micro-USD).
    function setGovernancePrice(uint256 newPriceMicro) external onlyMultisig returns (bool executed) {
        if (newPriceMicro == 0) revert ZeroPrice();
        bytes32 actionHash = keccak256(abi.encode("SET_GOV_PRICE", newPriceMicro));
        if (!_requireUnanimous(actionHash)) return false;
        governancePriceMicro = newPriceMicro;
        emit GovernancePriceUpdated(newPriceMicro);
        return true;
    }

    /// @notice Either multisig cancels a pending 1-of-2 unanimous approval.
    function cancelApproval(bytes32 actionHash) external onlyMultisig {
        if (pendingApprovals[actionHash] == address(0)) revert NoPendingApproval();
        delete pendingApprovals[actionHash];
        emit ApprovalCancelled(actionHash, msg.sender);
    }

    // -------------------------------------------------------------------------
    // Pull Withdrawals (Operator Payouts, Bounties, Closed Collateral)
    // -------------------------------------------------------------------------

    /// @notice Withdraws accrued pull-payment balance (vested payouts, challenge bounties, bond awards).
    function withdraw() external nonReentrant returns (uint256 amount) {
        amount = claimable[msg.sender];
        if (amount == 0) revert NothingToWithdraw();

        claimable[msg.sender] = 0;
        totalPendingWithdrawals -= amount;

        emit Withdrawn(msg.sender, amount);
        _sendValue(payable(msg.sender), amount);
    }

    /// @notice Backer claims their exact deposited collateral after `vault` completes `finishExit` or `closeIdle`.
    /// @dev O(1) pull pattern eliminates backer-spam gas DoS during exit/closure. Reverts if stream was slashed
    ///      or is still Active/Exiting.
    function claimCollateral(address vault) external nonReentrant returns (uint256 amount) {
        if (_streams[vault].status != StreamStatus.Closed) revert CollateralLocked();

        amount = backerCollateral[vault][msg.sender];
        if (amount == 0) revert NothingToWithdraw();

        backerCollateral[vault][msg.sender] = 0;
        totalUnlockedCollateral -= amount;

        emit CollateralClaimed(vault, msg.sender, amount);
        _sendValue(payable(msg.sender), amount);
    }

    /// @notice Allows this contract to receive native FIL swept from `StreamVault` contracts.
    receive() external payable {}

    // -------------------------------------------------------------------------
    // Internal Helpers
    // -------------------------------------------------------------------------

    function _requireUnanimous(bytes32 actionHash) internal returns (bool) {
        address first = pendingApprovals[actionHash];
        if (first == address(0)) {
            pendingApprovals[actionHash] = msg.sender;
            emit ActionApproved(actionHash, msg.sender);
            return false;
        }
        if (first == msg.sender) revert AlreadyApproved();
        delete pendingApprovals[actionHash];
        emit ActionExecuted(actionHash, msg.sender);
        return true;
    }

    function _pushEscrow(address vault, HostedStream storage s, uint64 releaseQuarter, uint256 amount) internal {
        EscrowEntry[] storage list = _escrows[vault];
        uint256 len = list.length;
        // Coalesce entries sharing the same releaseQuarter so array length stays bounded by `<= delayQuarters + 1`.
        if (len > 0 && list[len - 1].releaseQuarter == releaseQuarter) {
            list[len - 1].amount += amount;
        } else {
            list.push(EscrowEntry({releaseQuarter: releaseQuarter, amount: amount}));
        }
        s.escrowTotal += amount;
        totalEscrowed += amount;
    }

    function _releaseMaturedEscrow(address vault, HostedStream storage s, uint64 q) internal returns (uint256 matured) {
        EscrowEntry[] storage list = _escrows[vault];
        uint256 len = list.length;
        if (len == 0) return 0;

        uint256 writeIdx = 0;
        for (uint256 i = 0; i < len; i++) {
            EscrowEntry memory e = list[i];
            if (e.releaseQuarter <= q) {
                matured += e.amount;
            } else {
                if (writeIdx != i) {
                    list[writeIdx] = e;
                }
                writeIdx++;
            }
        }
        while (list.length > writeIdx) {
            list.pop();
        }
        if (matured > 0) {
            s.escrowTotal -= matured;
            totalEscrowed -= matured;
        }
    }

    function _removeFromShareMapAndBurn(address vault) internal {
        if (!inShareMap[vault]) return;
        delete inShareMap[vault];
        shareRecipientCount--;
        f02.replaceAddress(openStreamId, vault, BURN_ADDRESS);
    }

    function _claimAndSweep(address vault, address payable to) internal returns (uint256) {
        address[] memory single = new address[](1);
        single[0] = vault;
        f02.claim(openStreamId, single); // The sweep includes any balance already claimed into the vault.
        return StreamVault(payable(vault)).sweep(to);
    }

    function _removeLiveVault(address vault) internal {
        uint256 idxPlusOne = _liveVaultIndex[vault];
        if (idxPlusOne == 0) return;
        uint256 idx = idxPlusOne - 1;
        uint256 lastIdx = _liveVaults.length - 1;
        if (idx != lastIdx) {
            address moved = _liveVaults[lastIdx];
            _liveVaults[idx] = moved;
            _liveVaultIndex[moved] = idx + 1;
        }
        _liveVaults.pop();
        delete _liveVaultIndex[vault];
    }

    function _pairKey(address payer, address payOperator) internal pure returns (bytes32) {
        return keccak256(abi.encode(payer, payOperator));
    }

    function _sendValue(address payable to, uint256 amount) internal {
        if (amount == 0) return;
        (bool ok,) = to.call{value: amount}("");
        if (!ok) revert TransferFailed();
    }

    function _validateParams(Params memory p) internal pure {
        if (
            p.payoutPerCollateralBps == 0 || p.payoutPerCollateralBps > BPS || p.matchBps == 0 || p.matchBps > 100 * BPS
                || p.streamCapBps == 0 || p.streamCapBps > BPS || p.upfrontBps > BPS || p.bountyBps > BPS
                || p.openingStepBps < BPS || p.openingHalfLife == 0 || p.challengerBondBps > BPS
                || p.challengeTimeoutEpochs == 0
        ) {
            revert InvalidParams();
        }
    }

    /// @dev Exact floor(a * b / denominator), saturated at `ceiling` if the 512-bit quotient would exceed uint256.
    ///      Prevents a malicious operator posting `type(uint256).max` volume from DoSing `propose()`.
    function _mulDivCapped(uint256 a, uint256 b, uint256 denominator, uint256 ceiling) internal pure returns (uint256) {
        if (a == 0 || b == 0 || ceiling == 0) return 0;
        unchecked {
            uint256 prod0;
            uint256 prod1;
            assembly {
                let mm := mulmod(a, b, not(0))
                prod0 := mul(a, b)
                prod1 := sub(sub(mm, prod0), lt(mm, prod0))
            }
            if (prod1 >= denominator) return ceiling;
        }
        uint256 exact = _mulDiv(a, b, denominator);
        return exact > ceiling ? ceiling : exact;
    }

    /// @dev 512-bit exact floor(a * b / denominator) preventing intermediate overflow.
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
