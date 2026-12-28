// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {BackedStreamsRegistry} from "../src/BackedStreamsRegistry.sol";
import {IF02OpenStream} from "../src/interfaces/IF02OpenStream.sol";
import {MockF02OpenStream, MockSraPairRegistry, MockZeroCustodySWA} from "./mocks/MockF02OpenStream.sol";
import {FoundryTest, Vm, defaultRegistryParams} from "./utils/FoundryTest.sol";

/// @title RegistryHandler
/// @notice Stateful invariant fuzz driver executing randomized sequences of every `BackedStreamsRegistry`
///         action while maintaining exact ghost accounting for global wei conservation & freeze safety.
contract RegistryHandler {
    Vm internal constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    uint256 internal constant FIL = 1e18;
    uint64 internal constant EPOCHS_PER_DAY = 2_880;
    uint64 internal constant CHALLENGE_TIMEOUT = 30 * EPOCHS_PER_DAY;

    BackedStreamsRegistry public immutable registry;
    MockF02OpenStream public immutable f02;
    address public immutable multisig1;
    address public immutable multisig2;
    address public immutable keeper;

    address[] public actors;
    address[] public allVaults;

    // Ghost accounting for exact end-to-end wei conservation
    uint256 public ghostTotalDeposited; // opening burns + collateral + challenger bonds
    uint256 public ghostTotalMinted; // rewards awarded into f02
    uint256 public ghostTotalWithdrawn; // operator payouts + bounties + claimed collateral

    // Count successful calls independently of the registry's resettable grant counters.
    uint256 public proposalsThisQuarter;
    uint256 public installsThisQuarter;
    mapping(address => bool) public ghostFreezeViolation;
    bool public ghostEscrowEarlyViolation;

    // Action call counters for coverage transparency
    uint256 public callsOpen;
    uint256 public callsBack;
    uint256 public callsPostVolume;
    uint256 public callsBindQuarter;
    uint256 public callsPropose;
    uint256 public callsInstall;
    uint256 public callsAward;
    uint256 public callsCollect;
    uint256 public callsChallenge;
    uint256 public callsFreeze;
    uint256 public callsSlash;
    uint256 public callsAcquit;
    uint256 public callsAskExit;
    uint256 public callsFinishExit;
    uint256 public callsCloseIdle;
    uint256 public callsPause;
    uint256 public callsUnpause;
    uint256 public callsWithdraw;
    uint256 public callsClaimCollateral;

    constructor(
        BackedStreamsRegistry registry_,
        MockF02OpenStream f02_,
        address multisig1_,
        address multisig2_,
        address keeper_
    ) {
        registry = registry_;
        f02 = f02_;
        multisig1 = multisig1_;
        multisig2 = multisig2_;
        keeper = keeper_;

        for (uint256 i = 1; i <= 8; i++) {
            address a = address(uint160(0xAA00 + i));
            actors.push(a);
            vm.deal(a, 100_000_000 * FIL);
        }
        vm.deal(address(this), 100_000_000 * FIL);
    }

    function allVaultCount() external view returns (uint256) {
        return allVaults.length;
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    // -------------------------------------------------------------------------
    // Fuzzed Protocol Actions
    // -------------------------------------------------------------------------

    function actOpen(uint256 actorSeed, uint256 colSeed) external {
        if (registry.liveVaultCount() >= registry.MAX_HOSTED()) return;
        address op = actors[actorSeed % actors.length];
        uint256 collateral = _bound(colSeed, 0, 50_000 * FIL);
        uint256 price = registry.currentOpeningPrice();
        if (price > 50_000 * FIL) {
            // Advance time so opening price decays back to realistic range
            vm.roll(block.number + 30 * EPOCHS_PER_DAY);
            price = registry.currentOpeningPrice();
        }
        vm.deal(op, op.balance + price + collateral);
        vm.prank(op);
        address vault = registry.open{value: price + collateral}(op, collateral, price);
        allVaults.push(vault);
        ghostTotalDeposited += price + collateral;
        callsOpen++;
    }

    function actBack(uint256 vaultSeed, uint256 actorSeed, uint256 amountSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (s.status != BackedStreamsRegistry.StreamStatus.Active || s.frozen || s.challenger != address(0)) return;

        address backer = actors[actorSeed % actors.length];
        uint256 amount = _bound(amountSeed, 1 * FIL, 20_000 * FIL);
        vm.deal(backer, backer.balance + amount);
        vm.prank(backer);
        registry.back{value: amount}(vault);
        ghostTotalDeposited += amount;
        callsBack++;
    }

    function actPostVolume(uint256 vaultSeed, uint256 volSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (s.status != BackedStreamsRegistry.StreamStatus.Active || s.frozen) return;

        uint256 vol = _bound(volSeed, 0, 200_000 * 1e6);
        vm.prank(s.operator);
        registry.postVolume(vault, vol);
        callsPostVolume++;
    }

    function actBindQuarter() external {
        uint64 nextQ = registry.currentQuarter() + 1;
        vm.prank(keeper);
        registry.bindQuarter(nextQ);
        proposalsThisQuarter = 0;
        installsThisQuarter = 0;
        callsBindQuarter++;
    }

    function actPropose(uint256 envelopeSeed, uint256 priceSeed) external {
        (bool active,,,,) = registry.pendingProposal();
        if (active) return;

        uint256 envelope = _bound(envelopeSeed, 0, 200_000 * FIL);
        uint256 feedPrice = _bound(priceSeed, 100_000, 2_000_000);
        vm.prank(keeper);
        try registry.propose(envelope, feedPrice) {
            proposalsThisQuarter++;
            callsPropose++;
        } catch (bytes memory reason) {
            // Exercise retries after install or pause. Only the specific F2 rejection is expected.
            require(
                proposalsThisQuarter == 1 && bytes4(reason) == BackedStreamsRegistry.QuarterAlreadyProposed.selector,
                "unexpected proposal rejection"
            );
        }
    }

    function actInstall() external {
        (bool active, uint64 dueEpoch,,,) = registry.pendingProposal();
        if (!active) return;
        if (block.number < dueEpoch) {
            vm.roll(dueEpoch);
        }
        registry.install();
        installsThisQuarter++;
        callsInstall++;
    }

    function actAwardRewards(uint256 rewardSeed) external {
        uint256 reward = _bound(rewardSeed, 1, 150_000 * FIL);
        vm.deal(address(this), address(this).balance + reward);
        f02.awardBlockReward{value: reward}();
        ghostTotalMinted += reward;
        callsAward++;
    }

    function actCollect() external {
        if (registry.liveVaultCount() == 0) return;

        // Snapshot released amounts on frozen streams and escrow totals before collect
        uint256 n = registry.liveVaultCount();
        address[] memory vaults = new address[](n);
        uint256[] memory relBefore = new uint256[](n);
        bool[] memory wasFrozen = new bool[](n);
        uint256[] memory escBefore = new uint256[](n);
        for (uint256 i = 0; i < n; i++) {
            address v = registry.liveVaultAt(i);
            BackedStreamsRegistry.HostedStream memory s = registry.getStream(v);
            vaults[i] = v;
            relBefore[i] = s.released;
            wasFrozen[i] = s.frozen;
            escBefore[i] = s.escrowTotal;
        }

        uint64 q = registry.currentQuarter();
        uint64 delayQ = registry.getParams().delayQuarters;
        uint64 minRelease = registry.installedQuarter() + delayQ + 1;
        uint64 expectedRelease = q + delayQ < minRelease ? minRelease : q + delayQ;

        registry.collect();
        callsCollect++;

        // Verify NO frozen stream released payout and every new escrow obeys the aligned release quarter
        for (uint256 i = 0; i < n; i++) {
            BackedStreamsRegistry.HostedStream memory s = registry.getStream(vaults[i]);
            if (wasFrozen[i] && s.released > relBefore[i]) {
                ghostFreezeViolation[vaults[i]] = true;
            }
            if (!wasFrozen[i] && s.escrowTotal > escBefore[i]) {
                uint256 escLen = registry.escrowCount(vaults[i]);
                if (escLen == 0 || registry.escrowAt(vaults[i], escLen - 1).releaseQuarter < expectedRelease) {
                    ghostEscrowEarlyViolation = true;
                }
            }
        }
    }

    function actChallenge(uint256 vaultSeed, uint256 actorSeed, uint256 extraSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        if (registry.getStream(vault).challenger != address(0)) return;

        address challenger = actors[actorSeed % actors.length];
        uint256 bond = registry.challengerBond(vault) + _bound(extraSeed, 0, 100 * FIL);
        vm.deal(challenger, challenger.balance + bond);
        vm.prank(challenger);
        registry.challenge{value: bond}(vault, keccak256(abi.encode(vault, block.number)));
        ghostTotalDeposited += bond;
        callsChallenge++;
    }

    function actFreeze(uint256 vaultSeed, bool useMs2) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (s.frozen) return;

        vm.prank(useMs2 ? multisig2 : multisig1);
        registry.freeze(vault);
        callsFreeze++;
    }

    function actSlash(uint256 vaultSeed, uint256 benSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        address fallbackBen = actors[benSeed % actors.length];

        vm.prank(multisig1);
        (bool ok1,) = registry.slash(vault, fallbackBen);
        if (!ok1) {
            vm.prank(multisig2);
            registry.slash(vault, fallbackBen);
        }
        callsSlash++;
    }

    function actAcquit(uint256 vaultSeed, bool byTimeout) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (!s.frozen && s.challenger == address(0)) return;

        if (byTimeout && s.challenger != address(0)) {
            uint256 target = uint256(s.challengeEpoch) + CHALLENGE_TIMEOUT;
            if (block.number < target) vm.roll(target);
            registry.acquit(vault);
        } else {
            vm.prank(multisig1);
            (bool ok1,) = registry.acquit(vault);
            if (!ok1) {
                vm.prank(multisig2);
                registry.acquit(vault);
            }
        }
        callsAcquit++;
    }

    function actAskExit(uint256 vaultSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (s.status != BackedStreamsRegistry.StreamStatus.Active || s.frozen) return;

        vm.prank(s.operator);
        registry.askExit(vault);
        callsAskExit++;
    }

    function actFinishExit(uint256 vaultSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);

        if (s.status != BackedStreamsRegistry.StreamStatus.Exiting || s.frozen || s.challenger != address(0)) return;
        if (registry.currentQuarter() < s.exitQuarter || s.escrowTotal > 0) return;
        if (registry.inShareMap(vault)) {
            if (registry.currentQuarter() > s.exitRequestedQuarter) {
                registry.dropExitingShare(vault);
            } else {
                return;
            }
        }
        registry.finishExit(vault);
        callsFinishExit++;
    }

    function actCloseIdle(uint256 vaultSeed) external {
        address vault = _pickLiveVault(vaultSeed);
        if (vault == address(0)) return;
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        if (s.frozen || s.challenger != address(0) || s.escrowTotal > 0 || s.idleQuarters < 2) return;
        if (s.status == BackedStreamsRegistry.StreamStatus.Exiting && registry.currentQuarter() < s.exitQuarter) {
            return;
        }

        registry.closeIdle(vault);
        callsCloseIdle++;
    }

    function actPause(uint256 raritySeed, bool useMs2) external {
        if (registry.paused() || raritySeed % 8 != 0) return;
        vm.prank(useMs2 ? multisig2 : multisig1);
        registry.pause();
        callsPause++;
    }

    function actUnpause() external {
        if (!registry.paused()) return;
        vm.prank(multisig1);
        bool ok1 = registry.unpause();
        if (!ok1) {
            vm.prank(multisig2);
            registry.unpause();
        }
        callsUnpause++;
    }

    function actWithdraw(uint256 actorSeed) external {
        address actor = actors[actorSeed % actors.length];
        if (registry.claimable(actor) == 0) return;
        vm.prank(actor);
        uint256 amount = registry.withdraw();
        ghostTotalWithdrawn += amount;
        callsWithdraw++;
    }

    function actClaimCollateral(uint256 vaultSeed, uint256 actorSeed) external {
        if (allVaults.length == 0) return;
        address vault = allVaults[vaultSeed % allVaults.length];
        if (registry.getStream(vault).status != BackedStreamsRegistry.StreamStatus.Closed) return;

        address actor = actors[actorSeed % actors.length];
        if (registry.backerCollateral(vault, actor) == 0) return;

        vm.prank(actor);
        uint256 amount = registry.claimCollateral(vault);
        ghostTotalWithdrawn += amount;
        callsClaimCollateral++;
    }

    function actAdvanceBlocks(uint256 deltaSeed) external {
        uint256 delta = _bound(deltaSeed, 1, 40 * EPOCHS_PER_DAY);
        vm.roll(block.number + delta);
    }

    // -------------------------------------------------------------------------
    // Helpers
    // -------------------------------------------------------------------------

    function _pickLiveVault(uint256 seed) internal view returns (address) {
        uint256 n = registry.liveVaultCount();
        if (n == 0) return address(0);
        return registry.liveVaultAt(seed % n);
    }

    function _bound(uint256 x, uint256 min, uint256 max) internal pure returns (uint256) {
        if (x >= min && x <= max) return x;
        return min + (x % (max - min + 1));
    }
}

/// @title BackedStreamsRegistryInvariantTest
/// @notice Stateful invariant fuzz test suite verifying 10 core protocol invariants across arbitrary
///         randomized call sequences against `BackedStreamsRegistry` and `MockF02OpenStream`.
contract BackedStreamsRegistryInvariantTest is FoundryTest {
    uint64 constant OPEN_STREAM_ID = 100;
    uint64 constant INITIAL_QUARTER = 3;
    uint64 constant ACTIVATION = 6_470_280;
    uint64 constant EPOCHS_PER_DAY = 2_880;
    uint256 constant FIL = 1e18;
    uint256 constant DENOM = 1e18;
    uint256 constant PRICE_MICRO = 441_021;

    address constant MULTISIG_1 = address(0x1001);
    address constant MULTISIG_2 = address(0x1002);
    address constant KEEPER = address(0x1003);
    address payable constant BURN = payable(address(0xff00000000000000000000000000000000000063));

    MockF02OpenStream public f02;
    MockSraPairRegistry public sra;
    MockZeroCustodySWA public swa;
    BackedStreamsRegistry public registry;
    RegistryHandler public handler;

    function setUp() public {
        vm.roll(ACTIVATION);
        vm.deal(BURN, 0);

        f02 = new MockF02OpenStream(OPEN_STREAM_ID, address(this));
        sra = new MockSraPairRegistry();

        registry = new BackedStreamsRegistry(
            f02,
            sra,
            OPEN_STREAM_ID,
            MULTISIG_1,
            MULTISIG_2,
            KEEPER,
            INITIAL_QUARTER,
            PRICE_MICRO,
            defaultRegistryParams()
        );
        f02.setWriter(address(registry));
        swa = new MockZeroCustodySWA(OPEN_STREAM_ID, address(registry));

        IF02OpenStream.Share[] memory initShares = new IF02OpenStream.Share[](1);
        initShares[0] = IF02OpenStream.Share({wallet: BURN, share: DENOM});
        vm.prank(address(registry));
        f02.setShares(OPEN_STREAM_ID, initShares);

        handler = new RegistryHandler(registry, f02, MULTISIG_1, MULTISIG_2, KEEPER);
        targetContract(address(handler));
    }

    // -------------------------------------------------------------------------
    // Invariant 1: `totalActivePayableRows <= activeVaults` (Never leaks toward 128!)
    // -------------------------------------------------------------------------
    function invariant_ActivePayableRowsBoundedByLiveVaults() public view {
        uint256 payableRows = f02.activePayableRowCount();
        uint256 liveCount = registry.liveVaultCount();

        assertLe(payableRows, liveCount, "payable rows must never exceed live vaults");
        assertLe(payableRows, registry.MAX_HOSTED(), "payable rows always strictly below 64 << 128");

        // Stronger property: every wallet holding a non-zero f02 payable row MUST still be a live vault
        for (uint256 i = 0; i < payableRows; i++) {
            address w = f02.payableWalletAt(i);
            assertTrue(registry.isLive(w), "dead vault leaked an f02 payable row");
        }
    }

    // -------------------------------------------------------------------------
    // Invariant 2: `frozen => no operator refund` (no escrow vest, no collateral unlock)
    // -------------------------------------------------------------------------
    function invariant_FrozenStreamNeverRefundsOperatorOrBacker() public view {
        uint256 totalVaults = handler.allVaultCount();
        for (uint256 i = 0; i < totalVaults; i++) {
            address v = handler.allVaults(i);
            BackedStreamsRegistry.HostedStream memory s = registry.getStream(v);

            assertFalse(handler.ghostFreezeViolation(v), "frozen stream released payout during collect");

            if (s.frozen) {
                // A frozen stream can NEVER transition to Closed (unlocked collateral)
                assertTrue(
                    s.status != BackedStreamsRegistry.StreamStatus.Closed,
                    "frozen stream must never reach Closed collateral-unlock status"
                );
                // Nor remain in f02 share map
                assertFalse(registry.inShareMap(v), "frozen stream must not remain in share map");
                assertEq(f02.shares(v), 0, "frozen stream must have 0 share in f02");
            }
        }
    }

    // -------------------------------------------------------------------------
    // Invariant 3: `claimedInQuarter <= grant` & Collateral Ceiling (`grant <= lam * K`)
    // -------------------------------------------------------------------------
    function invariant_ClaimedInQuarterNeverExceedsGrant() public view {
        uint256 n = registry.liveVaultCount();
        for (uint256 i = 0; i < n; i++) {
            address v = registry.liveVaultAt(i);
            BackedStreamsRegistry.HostedStream memory s = registry.getStream(v);

            assertLe(s.claimedInQuarter, s.quarterGrant, "claimedInQuarter exceeded quarterGrant");
            assertEq(s.claimedInQuarter + s.remainingGrant, s.quarterGrant, "remainingGrant accounting mismatch");
            assertLe(s.quarterGrant, (s.collateral * 1_800) / 10_000, "quarterGrant exceeded lam * collateral");
        }
    }

    // -------------------------------------------------------------------------
    // Invariant 4: Contract Solvency (`balance >= lockedCollateral + challengerBonds`)
    // -------------------------------------------------------------------------
    function invariant_ContractSolvency() public view {
        assertGe(
            address(registry).balance,
            registry.totalLockedCollateral() + registry.totalChallengerBonds(),
            "balance below locked collateral + challenger bonds"
        );
        assertEq(
            address(registry).balance, registry.totalLiabilities(), "registry balance must equal exact liabilities"
        );
    }

    // -------------------------------------------------------------------------
    // Invariant 5: Exact Global Single-Wei Conservation Across All Contracts
    // -------------------------------------------------------------------------
    function invariant_GlobalWeiConservation() public view {
        uint256 totalVaultBalances = 0;
        uint256 totalVaults = handler.allVaultCount();
        for (uint256 i = 0; i < totalVaults; i++) {
            totalVaultBalances += handler.allVaults(i).balance;
        }

        uint256 totalAssets = address(f02).balance + address(registry).balance + totalVaultBalances + BURN.balance
            + handler.ghostTotalWithdrawn();
        uint256 totalInputs = handler.ghostTotalDeposited() + handler.ghostTotalMinted();

        assertEq(totalAssets, totalInputs, "global single-wei conservation violated");
        assertEq(
            address(f02).balance,
            (f02.accrued() - f02.totalClaimedInEpoch()) + f02.totalPayable() + f02.totalDust(),
            "f02 internal conservation violated"
        );
    }

    // -------------------------------------------------------------------------
    // Invariant 6: Global Mirrors Match Sum of Per-Stream State & Bounded Escrows
    // -------------------------------------------------------------------------
    function invariant_AccountingMirrorsMatchPerStreamState() public view {
        uint256 sumCollateral = 0;
        uint256 sumEscrow = 0;
        uint256 sumBonds = 0;

        uint256 n = registry.liveVaultCount();
        for (uint256 i = 0; i < n; i++) {
            address v = registry.liveVaultAt(i);
            BackedStreamsRegistry.HostedStream memory s = registry.getStream(v);

            sumCollateral += s.collateral;
            sumEscrow += s.escrowTotal;
            sumBonds += s.challengeBond;

            // Verify coalesced escrow array matches `escrowTotal` and stays strictly ordered & bounded
            uint256 escLen = registry.escrowCount(v);
            assertLe(escLen, uint256(registry.getParams().delayQuarters) + 1, "escrow buckets exceeded bound");
            uint256 bucketSum = 0;
            uint64 prevRelease = 0;
            for (uint256 j = 0; j < escLen; j++) {
                BackedStreamsRegistry.EscrowEntry memory e = registry.escrowAt(v, j);
                if (j > 0) assertGt(e.releaseQuarter, prevRelease, "escrow buckets not strictly increasing");
                prevRelease = e.releaseQuarter;
                bucketSum += e.amount;
            }
            assertEq(bucketSum, s.escrowTotal, "escrow bucket sum != escrowTotal");
        }

        assertFalse(handler.ghostEscrowEarlyViolation(), "escrow release quarter earlier than modeled delay");

        assertEq(sumCollateral, registry.totalLockedCollateral(), "locked collateral mirror drift");
        assertEq(sumEscrow, registry.totalEscrowed(), "escrow mirror drift");
        assertEq(sumBonds, registry.totalChallengerBonds(), "challenger bonds mirror drift");
    }

    // -------------------------------------------------------------------------
    // Invariant 7: f02 Share-Map Integrity & Registry Mirror Parity
    // -------------------------------------------------------------------------
    function invariant_F02ShareMapIntegrity() public view {
        assertLe(f02.shareTotal(), DENOM, "f02 shares exceeded 1e18");
        assertLe(f02.recipientCount(), registry.MAX_HOSTED(), "f02 recipients exceeded 63");
        assertEq(registry.shareRecipientCount(), f02.recipientCount(), "share recipient count drift");
        if (registry.paused()) {
            assertEq(f02.shareTotal(), 0, "paused registry must route 100% to burn");
        }

        uint256 totalVaults = handler.allVaultCount();
        for (uint256 i = 0; i < totalVaults; i++) {
            address v = handler.allVaults(i);
            bool inMirror = registry.inShareMap(v);
            bool inF02 = f02.shares(v) > 0;
            assertEq(inMirror, inF02, "inShareMap mirror diverged from f02");
        }
    }

    // -------------------------------------------------------------------------
    // Invariant 8: Zero-Custody SWA / SRA Separation Always Holds
    // -------------------------------------------------------------------------
    function invariant_ZeroCustodySwaAndSra() public view {
        assertEq(address(swa).balance, 0, "SWA must never hold FIL");
        assertEq(address(sra).balance, 0, "SRA must never hold FIL");
    }

    // -------------------------------------------------------------------------
    // Invariant 9: Live Vault Count Never Exceeds MAX_HOSTED (63)
    // -------------------------------------------------------------------------
    function invariant_LiveVaultCountBounded() public view {
        assertLe(registry.liveVaultCount(), registry.MAX_HOSTED(), "live vaults exceeded MAX_HOSTED");
    }

    // Invariant 10 (F2). Pause can cancel a proposal, but cannot free the quarter for another one.
    function invariant_AtMostOneProposalAndInstallPerQuarter() public view {
        uint256 proposals = handler.proposalsThisQuarter();
        uint256 installs = handler.installsThisQuarter();
        (bool pending,, uint64 quarter,,) = registry.pendingProposal();
        assertLe(proposals, 1, "second proposal in one quarter");
        assertLe(installs + (pending ? 1 : 0), proposals, "proposal reused or carried across quarters");
        if (pending) assertEq(quarter, registry.currentQuarter(), "stale proposal");
        if (proposals != 0) {
            assertEq(registry.lastProposedQuarter(), registry.currentQuarter(), "proposal marker lost");
        }
    }
}
