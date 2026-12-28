// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {BackedStreamsRegistry} from "../src/BackedStreamsRegistry.sol";
import {IF02OpenStream} from "../src/interfaces/IF02OpenStream.sol";
import {StreamVault} from "../src/StreamVault.sol";
import {MockF02OpenStream, MockSraPairRegistry, MockZeroCustodySWA} from "./mocks/MockF02OpenStream.sol";
import {FoundryTest, defaultRegistryParams} from "./utils/FoundryTest.sol";

/// @notice Malicious receiver that attempts reentrancy on native FIL receipt.
contract ReentrantAttacker {
    BackedStreamsRegistry public immutable registry;
    uint8 public mode; // 0 = withdraw, 1 = claimCollateral, 2 = open refund
    address public targetVault;
    bool public reentered;
    bool public reenterReverted;
    bytes4 public revertSelector;

    constructor(BackedStreamsRegistry registry_) {
        registry = registry_;
    }

    function setAttack(uint8 mode_, address vault_) external {
        mode = mode_;
        targetVault = vault_;
        reentered = false;
        reenterReverted = false;
        revertSelector = bytes4(0);
    }

    function openWithOverpayment(uint256 collateral) external payable returns (address) {
        return registry.open{value: msg.value}(address(this), collateral, type(uint256).max);
    }

    function backVault(address vault) external payable {
        registry.back{value: msg.value}(vault);
    }

    function postVol(address vault, uint256 vol) external {
        registry.postVolume(vault, vol);
    }

    function triggerWithdraw() external {
        registry.withdraw();
    }

    function triggerClaimCollateral(address vault) external {
        registry.claimCollateral(vault);
    }

    receive() external payable {
        if (!reentered) {
            reentered = true;
            bool ok;
            bytes memory data;
            if (mode == 0) {
                (ok, data) = address(registry).call(abi.encodeWithSelector(BackedStreamsRegistry.withdraw.selector));
            } else if (mode == 1) {
                (ok, data) = address(registry)
                    .call(abi.encodeWithSelector(BackedStreamsRegistry.claimCollateral.selector, targetVault));
            } else if (mode == 2) {
                (ok, data) = address(registry).call{value: msg.value}(
                    abi.encodeWithSelector(
                        BackedStreamsRegistry.open.selector, address(this), uint256(0), type(uint256).max
                    )
                );
            }
            if (!ok) {
                reenterReverted = true;
                if (data.length >= 4) {
                    revertSelector = bytes4(data);
                }
            }
        }
    }
}

/// @notice Contract that unconditionally reverts on receiving FIL (proves pull-over-push defeats DoS on `slash`).
contract RevertingReceiver {
    BackedStreamsRegistry public immutable registry;

    constructor(BackedStreamsRegistry registry_) {
        registry = registry_;
    }

    function challengeStream(address vault, bytes32 evidence) external payable {
        registry.challenge{value: msg.value}(vault, evidence);
    }

    receive() external payable {
        revert("refuse FIL");
    }
}

contract BackedStreamsRegistryTest is FoundryTest {
    uint64 constant OPEN_STREAM_ID = 100;
    uint64 constant INITIAL_QUARTER = 3;
    uint64 constant ACTIVATION = 6_470_280;
    uint64 constant EPOCHS_PER_DAY = 2_880;
    uint64 constant HOLD_EPOCHS = 20_160;
    uint64 constant CHALLENGE_TIMEOUT = 30 * EPOCHS_PER_DAY;
    uint256 constant FIL = 1e18;
    uint256 constant DENOM = 1e18;
    uint256 constant PRICE_MICRO = 441_021; // $0.441021/FIL mainnet snapshot
    uint256 constant ENVELOPE_FIL = 100_000 * FIL; // ~2 points of quarterly open-stream budget

    address constant MULTISIG_1 = address(0x1001);
    address constant MULTISIG_2 = address(0x1002);
    address constant KEEPER = address(0x1003);
    address constant ALICE = address(0xA11CE);
    address constant BOB = address(0xB0B);
    address constant CHARLIE = address(0xC4A4);
    address constant BACKER = address(0xBAC4);
    address constant CHALLENGER = address(0xC4A11);
    address payable constant BURN = payable(address(0xff00000000000000000000000000000000000063));

    MockF02OpenStream f02;
    MockSraPairRegistry sra;
    MockZeroCustodySWA swa;
    BackedStreamsRegistry registry;

    function setUp() public {
        vm.roll(ACTIVATION);
        f02 = new MockF02OpenStream(OPEN_STREAM_ID, address(this));
        sra = new MockSraPairRegistry();

        BackedStreamsRegistry.Params memory p = defaultRegistryParams();
        registry = new BackedStreamsRegistry(
            f02, sra, OPEN_STREAM_ID, MULTISIG_1, MULTISIG_2, KEEPER, INITIAL_QUARTER, PRICE_MICRO, p
        );
        f02.setWriter(address(registry));
        swa = new MockZeroCustodySWA(OPEN_STREAM_ID, address(registry));

        // Initialize f02 open stream with 100% burn share, mirroring post-registration state (SPEC section 8).
        IF02OpenStream.Share[] memory initShares = new IF02OpenStream.Share[](1);
        initShares[0] = IF02OpenStream.Share({wallet: BURN, share: DENOM});
        vm.prank(address(registry));
        f02.setShares(OPEN_STREAM_ID, initShares);

        // Fund actors generously for FIL tests.
        vm.deal(ALICE, 10_000_000 * FIL);
        vm.deal(BOB, 10_000_000 * FIL);
        vm.deal(CHARLIE, 10_000_000 * FIL);
        vm.deal(BACKER, 10_000_000 * FIL);
        vm.deal(CHALLENGER, 10_000_000 * FIL);
        vm.deal(address(this), 100_000_000 * FIL);
        vm.deal(BURN, 0);
    }

    // -------------------------------------------------------------------------
    // Helpers
    // -------------------------------------------------------------------------

    function _openStream(address caller, address operator, uint256 collateral) internal returns (address vault) {
        uint256 price = registry.currentOpeningPrice();
        vm.prank(caller);
        vault = registry.open{value: price + collateral}(operator, collateral, price);
    }

    function _postAndBind(uint64 nextQuarter, address[] memory vaults, uint256[] memory vols) internal {
        for (uint256 i = 0; i < vaults.length; i++) {
            address op = registry.getStream(vaults[i]).operator;
            vm.prank(op);
            registry.postVolume(vaults[i], vols[i]);
        }
        vm.prank(KEEPER);
        registry.bindQuarter(nextQuarter);
    }

    function _proposeAndInstall(uint256 envelopeFil, uint256 feedPrice) internal returns (uint256 totalGranted) {
        vm.prank(KEEPER);
        registry.propose(envelopeFil, feedPrice);
        vm.roll(vm.getBlockNumber() + HOLD_EPOCHS);
        totalGranted = registry.install();
    }

    function _openWithQuarterFourGrant() internal returns (address vault) {
        vault = _openStream(ALICE, ALICE, 20_000 * FIL);
        vm.prank(ALICE);
        registry.postVolume(vault, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(4);
        assertEq(_proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO), 3_600 * FIL);
    }

    function _slashBoth(address vault, address fallbackBeneficiary) internal returns (uint256 bounty) {
        vm.prank(MULTISIG_1);
        (bool firstExec,) = registry.slash(vault, fallbackBeneficiary);
        assertFalse(firstExec, "first multisig only records approval");
        vm.prank(MULTISIG_2);
        bool executed;
        (executed, bounty) = registry.slash(vault, fallbackBeneficiary);
        assertTrue(executed, "second multisig executes slash");
    }

    function _acquitBoth(address vault) internal returns (uint256 awarded) {
        vm.prank(MULTISIG_1);
        (bool firstExec,) = registry.acquit(vault);
        assertFalse(firstExec);
        vm.prank(MULTISIG_2);
        bool executed;
        (executed, awarded) = registry.acquit(vault);
        assertTrue(executed);
    }

    // -------------------------------------------------------------------------
    // 1. Zero-Custody Separation & Constructor Guards
    // -------------------------------------------------------------------------

    function test_ZeroCustodySwaAndSraHoldZeroBalanceAcrossFullLifecycle() public {
        address vault = _openStream(ALICE, ALICE, 20_000 * FIL);
        vm.prank(BACKER);
        registry.back{value: 5_000 * FIL}(vault);

        vm.prank(ALICE);
        registry.postVolume(vault, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(4);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);

        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect();

        // Challenge & acquit
        uint256 bond = registry.challengerBond(vault);
        vm.prank(CHALLENGER);
        registry.challenge{value: bond}(vault, keccak256("evidence"));
        vm.prank(MULTISIG_1);
        registry.freeze(vault);
        _acquitBoth(vault);

        // SWA and SRA NEVER hold a single wei of collateral, escrow, or bonds
        assertEq(address(swa).balance, 0, "SWA must hold zero FIL");
        assertEq(address(sra).balance, 0, "SRA must hold zero FIL");
        assertEq(address(registry).balance, registry.totalLiabilities(), "registry holds all liabilities");
        assertGt(registry.totalLockedCollateral(), 0);
    }

    function test_ConstructorRejectsInvalidConfig() public {
        BackedStreamsRegistry.Params memory p = defaultRegistryParams();
        vm.expectRevert(BackedStreamsRegistry.ZeroAddress.selector);
        new BackedStreamsRegistry(
            IF02OpenStream(address(0)), sra, OPEN_STREAM_ID, MULTISIG_1, MULTISIG_2, KEEPER, 3, PRICE_MICRO, p
        );

        vm.expectRevert(BackedStreamsRegistry.InvalidMultisigs.selector);
        new BackedStreamsRegistry(f02, sra, OPEN_STREAM_ID, MULTISIG_1, MULTISIG_1, KEEPER, 3, PRICE_MICRO, p);

        vm.expectRevert(BackedStreamsRegistry.InvalidStreamId.selector);
        new BackedStreamsRegistry(f02, sra, 99, MULTISIG_1, MULTISIG_2, KEEPER, 3, PRICE_MICRO, p);

        p.payoutPerCollateralBps = 0;
        vm.expectRevert(BackedStreamsRegistry.InvalidParams.selector);
        new BackedStreamsRegistry(f02, sra, OPEN_STREAM_ID, MULTISIG_1, MULTISIG_2, KEEPER, 3, PRICE_MICRO, p);
    }

    // -------------------------------------------------------------------------
    // 2. Opening Price Curve, Slippage, Refunds & 63-Slot Cap
    // -------------------------------------------------------------------------

    function test_OpeningPriceClimbDecayAndTableSquattingDefense() public {
        // First 10 teams in the same block pay < 3,400 FIL (~3,325.29 FIL); first 40 pay > 2,000,000 FIL
        uint256 sum10 = 0;
        uint256 sum40 = 0;
        for (uint256 i = 0; i < 40; i++) {
            uint256 p = registry.currentOpeningPrice();
            if (i == 0) assertEq(p, 100 * FIL);
            if (i == 9) assertLt(p, 750 * FIL);
            if (i < 10) sum10 += p;
            sum40 += p;
            vm.deal(ALICE, p + 1 ether);
            vm.prank(ALICE);
            registry.open{value: p}(ALICE, 0, p);
        }
        assertLt(sum10, 3_400 * FIL, "10 simultaneous openings stay affordable");
        assertGt(sum10, 3_300 * FIL, "matches geometric sum ~3,325 FIL");
        assertGt(sum40, 2_000_000 * FIL, "squatting 40 rows costs >2M FIL");
        assertEq(BURN.balance, sum40, "all opening prices burn to f099");

        // Fresh registry: one opening per month never exceeds 125 FIL (decays back to 100 FIL floor every 30 days)
        setUp();
        for (uint256 month = 0; month < 24; month++) {
            uint256 p = registry.currentOpeningPrice();
            assertLe(p, 125 * FIL, "monthly opening stays near floor");
            assertEq(p, 100 * FIL, "full 30d halving of 125 FIL floors at 100 FIL");
            _openStream(ALICE, ALICE, 0);
            vm.roll(vm.getBlockNumber() + 30 * EPOCHS_PER_DAY);
        }
    }

    function test_OpeningPriceSlippageAndOverpaymentRefund() public {
        uint256 price = registry.currentOpeningPrice();
        vm.prank(ALICE);
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.OpeningPriceSlippage.selector, price, price - 1));
        registry.open{value: price}(ALICE, 0, price - 1);

        uint256 balBefore = ALICE.balance;
        uint256 overpay = 7 * FIL;
        vm.prank(ALICE);
        address vault = registry.open{value: price + 500 * FIL + overpay}(ALICE, 500 * FIL, price);
        assertEq(ALICE.balance, balBefore - price - 500 * FIL, "exact excess refunded");
        assertEq(registry.backerCollateral(vault, ALICE), 500 * FIL);
    }

    function test_MaxHosted63HardCapAndIdleClosureFreesRow() public {
        address firstVault;
        address secondVault;
        for (uint256 i = 0; i < 63; i++) {
            // Advance 30 days every opening so price stays at 100 FIL floor
            address v = _openStream(ALICE, ALICE, 0);
            if (i == 0) firstVault = v;
            if (i == 1) secondVault = v;
            vm.roll(vm.getBlockNumber() + 30 * EPOCHS_PER_DAY);
        }
        assertEq(registry.liveVaultCount(), 63);

        // 64th stream reverts with NoFreeRow (row 64 reserved for f099 burn)
        uint256 p = registry.currentOpeningPrice();
        vm.prank(BOB);
        vm.expectRevert(BackedStreamsRegistry.NoFreeRow.selector);
        registry.open{value: p}(BOB, 0, p);

        // Bind two quarters: secondVault posts volume, firstVault stays idle
        for (uint64 q = 4; q <= 5; q++) {
            vm.prank(ALICE);
            registry.postVolume(secondVault, 100 * 1e6);
            vm.prank(KEEPER);
            registry.bindQuarter(q);
        }

        // Active stream cannot be closed as idle
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.StreamNotIdle.selector, 0, 2));
        registry.closeIdle(secondVault);

        // Idle stream CAN be closed permissionlessly by anyone, freeing its row
        vm.prank(CHARLIE);
        registry.closeIdle(firstVault);
        assertEq(registry.liveVaultCount(), 62);

        // Now BOB can open the 63rd stream
        _openStream(BOB, BOB, 1_000 * FIL);
        assertEq(registry.liveVaultCount(), 63);
    }

    // -------------------------------------------------------------------------
    // 3. Pair Exclusivity (Hosted + SRA + No Vault-as-Payer + Auto-Release)
    // -------------------------------------------------------------------------

    function test_PairExclusivityAcrossHostedStreamsSraAndVaultRejection() public {
        address a = _openStream(ALICE, ALICE, 0);
        address b = _openStream(BOB, BOB, 0);
        address payer1 = address(0x7001);
        address payer2 = address(0x7002);
        address payOp = address(0x8001);

        vm.prank(ALICE);
        registry.registerPair(a, payer1, payOp);
        assertEq(registry.pairOwner(payer1, payOp), a);

        // Duplicate across hosted streams reverts
        vm.prank(BOB);
        vm.expectRevert(BackedStreamsRegistry.PairAlreadyBound.selector);
        registry.registerPair(b, payer1, payOp);

        // Pair already bound in SRA reverts
        sra.bindPair(payer2, payOp);
        vm.prank(BOB);
        vm.expectRevert(BackedStreamsRegistry.PairAlreadyBound.selector);
        registry.registerPair(b, payer2, payOp);

        // A hosted vault cannot be registered as a paying client
        vm.prank(BOB);
        vm.expectRevert(BackedStreamsRegistry.VaultCannotBePayer.selector);
        registry.registerPair(b, a, payOp);

        // Once stream `a` is slashed, `(payer1, payOp)` is automatically released in O(1)
        _slashBoth(a, address(0));
        assertEq(registry.pairOwner(payer1, payOp), address(0));

        // Now stream `b` can bind `(payer1, payOp)`
        vm.prank(BOB);
        registry.registerPair(b, payer1, payOp);
        assertEq(registry.pairOwner(payer1, payOp), b);
    }

    // -------------------------------------------------------------------------
    // 4. Grants, Oracle Safety, Pro-Rata Scaling, 7-Day Hold & Freeze-in-Hold
    // -------------------------------------------------------------------------

    function test_GrantsFormulaProRataScalingAndOracleCeilingSafety() public {
        address a = _openStream(ALICE, ALICE, 50_000 * FIL); // lam*K = 9,000 FIL
        address b = _openStream(BOB, BOB, 1_000 * FIL); // lam*K = 180 FIL

        address[] memory vs = new address[](2);
        vs[0] = a;
        vs[1] = b;
        uint256[] memory vols = new uint256[](2);
        vols[0] = 20_000 * 1e6; // $20k -> matched = 10,000 / 0.441021 = 22,674 FIL
        vols[1] = 20_000 * 1e6;
        _postAndBind(4, vs, vols);

        // Oracle crash to $0.001/FIL cannot inflate grants: governancePriceMicro floor ($0.441021) wins!
        (BackedStreamsRegistry.ProposedGrant[] memory preview, uint256 effPrice) =
            registry.previewGrants(ENVELOPE_FIL, 1_000);
        assertEq(effPrice, PRICE_MICRO, "governance floor blocks oracle crash");
        assertEq(preview.length, 2);
        assertEq(preview[0].grant, 9_000 * FIL, "capped by lam * K");
        assertEq(preview[1].grant, 180 * FIL, "capped by thin collateral");

        // Higher oracle price ($1.00/FIL) shrinks matched grant cleanly
        (BackedStreamsRegistry.ProposedGrant[] memory shrunk, uint256 highPrice) =
            registry.previewGrants(ENVELOPE_FIL, 1_000_000);
        assertEq(highPrice, 1_000_000);
        // matched(a) = 20,000 * 0.50 / 1.00 = 10,000 FIL, still capped by lam*K = 9,000 FIL
        assertEq(shrunk[0].grant, 9_000 * FIL);

        // Huge oracle price ($10/FIL) drops matched below lam*K (20,000 * 0.5 / 10 = 1,000 FIL)
        (BackedStreamsRegistry.ProposedGrant[] memory tiny,) = registry.previewGrants(ENVELOPE_FIL, 10_000_000);
        assertEq(tiny[0].grant, 1_000 * FIL);
        assertEq(tiny[1].grant, 180 * FIL);

        // Malicious operator posting type(uint256).max volume must NEVER overflow or DoS `propose()`
        vm.prank(ALICE);
        registry.postVolume(a, type(uint256).max);
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        (BackedStreamsRegistry.ProposedGrant[] memory extreme,) =
            registry.previewGrants(ENVELOPE_FIL, type(uint256).max);
        assertEq(extreme[0].grant, FIL / 2, "equal volume and price yield exactly the 50% match");
        uint256 granted = _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);
        assertEq(granted, 9_000 * FIL, "extreme volume saturates safely at lam * K");
    }

    function test_ProRataScalingWhenWantedExceedsEnvelope() public {
        // 5 streams each wanting 25% of envelope (= 125% total) -> scaled down to sum <= envelope
        uint256 envelope = 40_000 * FIL; // cap = 10,000 FIL per stream
        address[] memory vs = new address[](5);
        uint256[] memory vols = new uint256[](5);
        for (uint256 i = 0; i < 5; i++) {
            vs[i] = _openStream(ALICE, ALICE, 100_000 * FIL); // lam*K = 18,000 FIL > cap 10,000 FIL
            vols[i] = 100_000 * 1e6;
            vm.roll(vm.getBlockNumber() + 30 * EPOCHS_PER_DAY);
        }
        _postAndBind(4, vs, vols);
        uint256 totalGranted = _proposeAndInstall(envelope, PRICE_MICRO);
        assertEq(totalGranted, envelope, "5 equal streams split 100% of envelope");
        assertEq(f02.shareTotal(), DENOM, "full envelope allocated cleanly");
    }

    function test_SevenDayHoldAndFreezeDuringHoldBurnsShareInsteadOfRedistributing() public {
        address good = _openStream(ALICE, ALICE, 30_000 * FIL);
        address bad = _openStream(BOB, BOB, 30_000 * FIL);

        address[] memory vs = new address[](2);
        vs[0] = good;
        vs[1] = bad;
        uint256[] memory vols = new uint256[](2);
        vols[0] = 9_000 * 1e6;
        vols[1] = 9_000 * 1e6;
        _postAndBind(4, vs, vols);

        vm.prank(KEEPER);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);

        // Cannot install 1 epoch early
        uint256 due = vm.getBlockNumber() + HOLD_EPOCHS;
        vm.roll(due - 1);
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.HoldNotElapsed.selector, due - 1, due));
        registry.install();

        // Freeze `bad` during the hold
        vm.prank(MULTISIG_1);
        registry.freeze(bad);

        // Install at due epoch: only `good` gets its grant; `bad`'s share goes to f099 burn, NOT to `good`
        vm.roll(due);
        uint256 expectedGood = 30_000 * FIL * 1_800 / 10_000; // 5,400 FIL
        uint256 totalGranted = registry.install();
        assertEq(totalGranted, expectedGood);
        assertTrue(registry.inShareMap(good));
        assertFalse(registry.inShareMap(bad));
        assertEq(f02.shares(bad), 0);
        assertEq(f02.shares(good), expectedGood * DENOM / ENVELOPE_FIL);

        uint256 burnBefore = BURN.balance;
        f02.awardBlockReward{value: 1_000 * FIL}();
        assertGt(BURN.balance, burnBefore, "unallocated + frozen share burned to f099");
    }

    // -------------------------------------------------------------------------
    // 5. Double-Collect Cumulative Cap (QA Fix #3) & Escrow Coalescing
    // -------------------------------------------------------------------------

    function test_F2SecondProposalInSameQuarterCannotRefillGrant() public {
        address vault = _openWithQuarterFourGrant();
        f02.awardBlockReward{value: ENVELOPE_FIL}();
        (uint256 first,,) = registry.collect();
        assertEq(first, 3_600 * FIL);

        // A different authorized proposer is bound by the same quarter limit.
        vm.prank(MULTISIG_1);
        vm.expectRevert(BackedStreamsRegistry.QuarterAlreadyProposed.selector);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);
        vm.roll(vm.getBlockNumber() + HOLD_EPOCHS);
        vm.expectRevert(BackedStreamsRegistry.NoPendingProposal.selector);
        registry.install();

        f02.awardBlockReward{value: ENVELOPE_FIL}();
        (uint256 second, uint256 burned,) = registry.collect();
        assertEq(second, 0);
        assertEq(burned, 3_600 * FIL);
        BackedStreamsRegistry.HostedStream memory s = registry.getStream(vault);
        assertEq(s.released + s.escrowTotal, first);
        assertEq(s.remainingGrant, 0);
        assertEq(registry.lastProposedQuarter(), 4);

        vm.prank(ALICE);
        registry.postVolume(vault, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        assertEq(_proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO), first);
        assertEq(registry.getStream(vault).remainingGrant, first);
    }

    function test_QuarterRolloverExpiresPendingProposalBeforeAnotherInstall() public {
        address vault = _openStream(ALICE, ALICE, 20_000 * FIL);
        vm.prank(ALICE);
        registry.postVolume(vault, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(4);
        vm.prank(KEEPER);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);
        assertEq(registry.proposedGrantCount(), 1);
        vm.prank(KEEPER);
        vm.expectRevert(BackedStreamsRegistry.ProposalActive.selector);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);

        vm.roll(vm.getBlockNumber() + HOLD_EPOCHS);
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        vm.expectRevert(BackedStreamsRegistry.NoPendingProposal.selector);
        registry.install();
        assertEq(registry.proposedGrantCount(), 0);
        assertEq(_proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO), 0);
        assertEq(f02.shares(vault), 0);
    }

    function test_QuarterZeroAllowsOneZeroCapacityProposalWithoutAPrice() public {
        f02 = new MockF02OpenStream(OPEN_STREAM_ID, address(this));
        registry = new BackedStreamsRegistry(
            f02, sra, OPEN_STREAM_ID, MULTISIG_1, MULTISIG_2, KEEPER, 0, 0, defaultRegistryParams()
        );
        f02.setWriter(address(registry));
        vm.prank(KEEPER);
        vm.expectRevert(BackedStreamsRegistry.ZeroPrice.selector);
        registry.propose(ENVELOPE_FIL, 0);
        assertEq(_proposeAndInstall(0, 0), 0);
        vm.prank(KEEPER);
        vm.expectRevert(BackedStreamsRegistry.QuarterAlreadyProposed.selector);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);
    }

    function test_DoubleCollectInSameQuarterNeverExceedsGrant() public {
        address vault = _openWithQuarterFourGrant();

        // Block rewards come in 150% of estimate, split across two `collect()` calls in Quarter 4
        f02.awardBlockReward{value: (ENVELOPE_FIL * 75) / 100}(); // 75% of quarter -> 2,700 FIL for vault
        (uint256 kept1, uint256 burned1,) = registry.collect();
        assertEq(kept1, 2_700 * FIL);
        assertEq(burned1, 0);

        f02.awardBlockReward{value: (ENVELOPE_FIL * 75) / 100}(); // another 2,700 FIL -> only 900 FIL remaining!
        (uint256 kept2, uint256 burned2,) = registry.collect();
        assertEq(kept2, 900 * FIL, "cumulative ceiling stops double-granting");
        assertEq(burned2, 1_800 * FIL, "surplus above grant ceiling burns to f099");

        // Third collect with more rewards keeps 0 and burns 100%
        f02.awardBlockReward{value: (ENVELOPE_FIL * 50) / 100}();
        (uint256 kept3, uint256 burned3,) = registry.collect();
        assertEq(kept3, 0);
        assertEq(burned3, 1_800 * FIL);

        BackedStreamsRegistry.HostedStream memory st = registry.getStream(vault);
        assertEq(st.quarterGrant, 3_600 * FIL);
        assertEq(st.remainingGrant, 0);
        assertEq(st.claimedInQuarter, 3_600 * FIL);
        assertEq(st.released + st.escrowTotal, 3_600 * FIL, "released + escrow == exact quarterly grant");
        assertEq(st.released, 720 * FIL, "20% upfront");
        assertEq(st.escrowTotal, 2_880 * FIL, "80% escrowed");
        assertEq(registry.escrowCount(vault), 1, "same-quarter escrows coalesce into 1 bounded bucket");
        assertEq(registry.escrowAt(vault, 0).releaseQuarter, 7, "Q4 grant escrow unlocks at installedQuarter + 3");
    }

    function test_EarlyCollectBeforeNextQuarterBindStillHoldsEscrowTwoFullQuarters() public {
        address vault = _openWithQuarterFourGrant();
        assertEq(registry.installedQuarter(), 4);

        // Reward arrives 1 epoch before bindQuarter(5); collecting in Q4 must NOT vest escrow at Q6.
        vm.roll(vm.getBlockNumber() + 262_974 - HOLD_EPOCHS - 1);
        f02.awardBlockReward{value: ENVELOPE_FIL}();
        (uint256 kept, uint256 burned, uint256 vested) = registry.collect();
        assertEq(kept, 3_600 * FIL);
        assertEq(burned, 0);
        assertEq(vested, 720 * FIL, "20% upfront");
        assertEq(registry.getStream(vault).escrowTotal, 2_880 * FIL);
        assertEq(registry.escrowCount(vault), 1);
        assertEq(registry.escrowAt(vault, 0).releaseQuarter, 7, "deferred 80% anchored at Q4 + 3 = Q7");

        // Bind Q5 (1 epoch later): deferred 80% remains locked.
        vm.roll(vm.getBlockNumber() + 1);
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        (kept, burned, vested) = registry.collect();
        assertEq(kept + burned + vested, 0);
        assertEq(registry.getStream(vault).escrowTotal, 2_880 * FIL);

        // Bind Q6 (1 full quarter after Q4 closed): deferred 80% is STILL locked, NOT withdrawable at Q6,
        // and principal cannot exit via closeIdle until the modeled two-quarter hold finishes.
        vm.prank(KEEPER);
        registry.bindQuarter(6);
        (kept, burned, vested) = registry.collect();
        assertEq(kept + burned + vested, 0, "escrow must not vest at Q6");
        assertEq(registry.getStream(vault).escrowTotal, 2_880 * FIL);
        vm.prank(ALICE);
        assertEq(registry.withdraw(), 720 * FIL, "only upfront 20% withdrawable before Q7");
        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.NothingToWithdraw.selector);
        registry.withdraw();
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.EscrowPending.selector, 2_880 * FIL));
        registry.closeIdle(vault);

        // Bind Q7 (two full bound quarters after Q4 closed): deferred 80% now vests and principal unlocks.
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        (kept, burned, vested) = registry.collect();
        assertEq(kept + burned, 0);
        assertEq(vested, 2_880 * FIL, "deferred 80% vests at Q7");
        assertEq(registry.getStream(vault).escrowTotal, 0);
        vm.prank(ALICE);
        assertEq(registry.withdraw(), 2_880 * FIL);
        assertEq(registry.closeIdle(vault), 20_000 * FIL);
        vm.prank(ALICE);
        assertEq(registry.claimCollateral(vault), 20_000 * FIL);
        assertEq(registry.totalLiabilities(), 0);
    }

    // -------------------------------------------------------------------------
    // 6. 70-Slash Payable-Row Non-Exhaustion (QA Fix #2) + Negative Proof
    // -------------------------------------------------------------------------

    function test_SeventySlashesNeverLeakPayableRows() public {
        for (uint256 i = 0; i < 70; i++) {
            address vault = _openStream(ALICE, ALICE, 20_000 * FIL);
            vm.prank(ALICE);
            registry.postVolume(vault, 50_000 * 1e6);
            vm.prank(KEEPER);
            registry.bindQuarter(uint64(4 + i));
            _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);

            // Accrue rewards so `freeze` folds unpaid rewards into `f02.payable[vault]`
            f02.awardBlockReward{value: 1_000 * FIL}();
            vm.prank(MULTISIG_1);
            registry.freeze(vault);
            assertEq(f02.activePayableRowCount(), 1, "freeze folded accrual into payable row");

            // `slash` must drain and burn `payable[vault]` automatically
            _slashBoth(vault, CHARLIE);
            assertEq(f02.activePayableRowCount(), 0, "slash cleared payable row");
            assertEq(f02.payableBalance(vault), 0);

            vm.roll(vm.getBlockNumber() + 30 * EPOCHS_PER_DAY);
        }

        // Even after 70 slashes (well past 64 recipients; repeat to 135 total if desired), payable rows == 0!
        assertEq(f02.activePayableRowCount(), 0);
        assertEq(registry.liveVaultCount(), 0);
        assertEq(address(registry).balance, registry.totalLiabilities());
    }

    /// @notice Proves our `MockF02OpenStream` genuinely enforces `MAX_PAYABLE_ROWS_PER_STREAM = 128`
    ///         (without draining payable rows, `setShares` bricks at row 129).
    function test_MockF02RevertsWhenPayableRowsExceed128WithoutDrain() public {
        MockF02OpenStream rawF02 = new MockF02OpenStream(OPEN_STREAM_ID, address(this));
        IF02OpenStream.Share[] memory row = new IF02OpenStream.Share[](1);

        // Accumulate 128 unclaimed folded payable rows
        for (uint256 i = 1; i <= 128; i++) {
            address wallet = address(uint160(0xF0000 + i));
            row[0] = IF02OpenStream.Share({wallet: wallet, share: DENOM});
            rawF02.setShares(OPEN_STREAM_ID, row);
            rawF02.awardBlockReward{value: 1 ether}();
        }

        // Adding a 129th recipient without claiming prior payable rows MUST revert with PayableRowsExceeded(129)
        row[0] = IF02OpenStream.Share({wallet: address(uint160(0xF0000 + 129)), share: DENOM});
        vm.expectRevert(abi.encodeWithSelector(MockF02OpenStream.PayableRowsExceeded.selector, 129));
        rawF02.setShares(OPEN_STREAM_ID, row);
    }

    // -------------------------------------------------------------------------
    // 7. Hardened `closeIdle` (QA Fix #1)
    // -------------------------------------------------------------------------

    function test_CloseIdleRejectsFrozenChallengedAndPendingEscrow() public {
        // Case A: stream with pending escrow cannot be closed via closeIdle after 2 idle quarters
        address vault = _openWithQuarterFourGrant();

        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect(); // creates 2,880 FIL escrow maturing in Q7

        // 2 idle quarters (Q5 and Q6 bound; even if collect runs in Q6, escrow remains locked until Q7)
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        vm.prank(KEEPER);
        registry.bindQuarter(6);
        registry.collect();

        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.EscrowPending.selector, 2_880 * FIL));
        registry.closeIdle(vault);

        // Case B: frozen idle stream cannot escape slashing via closeIdle
        address frozenIdle = _openStream(BOB, BOB, 10_000 * FIL);
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        vm.prank(KEEPER);
        registry.bindQuarter(8);
        vm.prank(MULTISIG_1);
        registry.freeze(frozenIdle);

        vm.expectRevert(BackedStreamsRegistry.StreamIsFrozen.selector);
        registry.closeIdle(frozenIdle);

        // Case C: challenged (even unfrozen!) idle stream cannot dodge challenge via closeIdle
        address challengedIdle = _openStream(CHARLIE, CHARLIE, 10_000 * FIL);
        vm.prank(KEEPER);
        registry.bindQuarter(9);
        vm.prank(KEEPER);
        registry.bindQuarter(10);
        uint256 bond = registry.challengerBond(challengedIdle);
        vm.prank(CHALLENGER);
        registry.challenge{value: bond}(challengedIdle, keccak256("fake"));

        vm.expectRevert(BackedStreamsRegistry.ActiveChallenge.selector);
        registry.closeIdle(challengedIdle);
    }

    function test_CloseIdleDrainsF02PayableRowAndUnlocksMultiBackerCollateral() public {
        address vault = _openStream(ALICE, ALICE, 10_000 * FIL);
        vm.prank(BACKER);
        registry.back{value: 5_000 * FIL}(vault);

        address[] memory vs = new address[](1);
        vs[0] = vault;
        uint256[] memory vols = new uint256[](1);
        vols[0] = 50_000 * 1e6;
        _postAndBind(4, vs, vols);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);

        // Award small amount into f02 WITHOUT collecting -> leaves live accrual in f02, 0 escrow in registry
        f02.awardBlockReward{value: 1_000 * FIL}();

        // 2 idle quarters
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        vm.prank(KEEPER);
        registry.bindQuarter(6);

        uint256 burnBefore = BURN.balance;
        uint256 unlocked = registry.closeIdle(vault);
        assertEq(unlocked, 15_000 * FIL);
        assertEq(f02.activePayableRowCount(), 0, "closeIdle drained folded f02 payable row");
        assertGt(BURN.balance, burnBefore, "unclaimed f02 accrual burned");

        // Each backer claims exact deposit in O(1)
        uint256 aliceBefore = ALICE.balance;
        vm.prank(ALICE);
        assertEq(registry.claimCollateral(vault), 10_000 * FIL);
        assertEq(ALICE.balance, aliceBefore + 10_000 * FIL);

        uint256 backerBefore = BACKER.balance;
        vm.prank(BACKER);
        assertEq(registry.claimCollateral(vault), 5_000 * FIL);
        assertEq(BACKER.balance, backerBefore + 5_000 * FIL);

        // Double-claim reverts
        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.NothingToWithdraw.selector);
        registry.claimCollateral(vault);
    }

    // -------------------------------------------------------------------------
    // 8. Orderly Exit (`askExit` / `finishExit`), Escrow Delay D & Hit-and-Run Slash
    // -------------------------------------------------------------------------

    function test_ZeroCapacityVestsEscrowAndFreesExitAndIdleSlots() public {
        address exiting = _openWithQuarterFourGrant();
        f02.awardBlockReward{value: ENVELOPE_FIL / 2}();
        registry.collect();
        assertEq(registry.claimable(ALICE), 360 * FIL);
        assertEq(registry.totalEscrowed(), 1_440 * FIL);
        vm.prank(ALICE);
        registry.askExit(exiting);

        // Q5 has an eligible operator and unclaimed Q4 rewards, but no new capacity.
        address active = _openStream(BACKER, BOB, 10_000 * FIL);
        vm.prank(BOB);
        registry.postVolume(active, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        (BackedStreamsRegistry.ProposedGrant[] memory funded,) = registry.previewGrants(ENVELOPE_FIL, PRICE_MICRO);
        assertEq(funded.length, 1);
        assertEq(funded[0].vault, active);
        assertEq(funded[0].grant, 1_800 * FIL);
        f02.awardBlockReward{value: ENVELOPE_FIL / 2}();
        assertEq(_proposeAndInstall(0, 0), 0);
        assertEq(registry.getStream(active).quarterGrant, 0);
        assertEq(registry.getStream(exiting).remainingGrant, 0);
        assertEq(registry.shareRecipientCount(), 0);
        assertEq(f02.shareTotal(), 0);
        assertEq(f02.payableBalance(exiting), 1_800 * FIL);
        uint256 burnBefore = BURN.balance;
        f02.awardBlockReward{value: 1 * FIL}();
        (uint256 kept, uint256 burned, uint256 vested) = registry.collect();
        assertEq(kept, 0);
        assertEq(burned, 1_800 * FIL);
        assertEq(vested, 0);
        assertEq(BURN.balance - burnBefore, 1_801 * FIL);
        assertEq(f02.activePayableRowCount(), 0);

        // Q6 keeps Q4 escrow locked (releaseQuarter == Q4 + 3 == Q7). Exit delay also runs through Q7.
        vm.prank(KEEPER);
        registry.bindQuarter(6);
        assertEq(_proposeAndInstall(0, 0), 0);
        (kept, burned, vested) = registry.collect();
        assertEq(kept + burned + vested, 0);
        assertEq(registry.totalEscrowed(), 1_440 * FIL);
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.ExitNotReady.selector, 6, 7));
        registry.finishExit(exiting);
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.ExitNotReady.selector, 6, 7));
        registry.closeIdle(exiting);

        // Q7 releases Q4 escrow and satisfies the Q7 exit deadline.
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        assertEq(_proposeAndInstall(0, 0), 0);
        (kept, burned, vested) = registry.collect();
        assertEq(kept + burned, 0);
        assertEq(vested, 1_440 * FIL);
        assertEq(registry.totalEscrowed(), 0);
        assertEq(registry.finishExit(exiting), 20_000 * FIL);
        assertEq(registry.closeIdle(active), 10_000 * FIL);
        assertEq(registry.liveVaultCount(), 0);
        vm.prank(ALICE);
        assertEq(registry.withdraw(), 1_800 * FIL);
        vm.prank(ALICE);
        assertEq(registry.claimCollateral(exiting), 20_000 * FIL);
        vm.prank(BACKER);
        assertEq(registry.claimCollateral(active), 10_000 * FIL);
        assertEq(registry.totalLiabilities(), 0);
        assertEq(address(registry).balance + address(f02).balance + exiting.balance + active.balance, 0);
    }

    function test_OrderlyExitHoldsCollateralUntilLastEscrowVests() public {
        address vault = _openWithQuarterFourGrant();

        // Ask exit in Q4 -> exitQuarter = 4 + 2 + 1 = 7
        vm.prank(ALICE);
        registry.askExit(vault);

        // Cannot back an exiting stream
        vm.prank(BACKER);
        vm.expectRevert(BackedStreamsRegistry.StreamNotActive.selector);
        registry.back{value: 100 * FIL}(vault);

        // End of Q4 -> move into Q5, collect Q4 rewards (escrow vests in Q5 + 2 = Q7), install Q5 (removes vault from share map)
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect();
        assertEq(_proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO), 0, "exiting stream gets 0 new grant");
        assertFalse(registry.inShareMap(vault));

        // Finish exit in Q5 -> reverts (ExitNotReady)
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.ExitNotReady.selector, 5, 7));
        registry.finishExit(vault);

        // Q6 -> collect, still reverts (ExitNotReady)
        vm.prank(KEEPER);
        registry.bindQuarter(6);
        registry.collect();
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.ExitNotReady.selector, 6, 7));
        registry.finishExit(vault);

        // Q7 BEFORE collect -> reverts (EscrowPending)
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        vm.expectRevert(abi.encodeWithSelector(BackedStreamsRegistry.EscrowPending.selector, 2_880 * FIL));
        registry.finishExit(vault);

        // Q7 AFTER collect -> all 3,600 FIL released, finishExit succeeds and unlocks 20,000 FIL
        registry.collect();
        assertEq(registry.finishExit(vault), 20_000 * FIL);
        assertEq(f02.activePayableRowCount(), 0);

        uint256 aliceBefore = ALICE.balance;
        vm.prank(ALICE);
        assertEq(registry.withdraw(), 3_600 * FIL);
        vm.prank(ALICE);
        assertEq(registry.claimCollateral(vault), 20_000 * FIL);
        assertEq(ALICE.balance, aliceBefore + 23_600 * FIL);
    }

    function test_ExitingStreamCanStillBeChallengedAndSlashedBeforeFinishExit() public {
        address vault = _openWithQuarterFourGrant();
        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect(); // 720 upfront + 2,880 escrow

        // Hit-and-run attacker requests exit
        vm.prank(ALICE);
        registry.askExit(vault);

        // Watcher exposes the fake during exit window!
        uint256 bond = registry.challengerBond(vault);
        assertEq(bond, 1_000 * FIL); // 5% of 20,000 FIL
        vm.prank(CHALLENGER);
        registry.challenge{value: bond}(vault, keccak256("wash-loop-proof"));

        vm.prank(MULTISIG_1);
        registry.freeze(vault);

        // Advance to exit quarter: finishExit MUST revert because stream is frozen & challenged
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        registry.collect(); // frozen -> escrow NOT released!
        vm.expectRevert(BackedStreamsRegistry.StreamIsFrozen.selector);
        registry.finishExit(vault);

        // Both multisigs slash: challenger receives 20% bounty (4,000 FIL) + 1,000 FIL bond; 16,000 FIL + 2,880 escrow burn!
        uint256 burnBefore = BURN.balance;
        uint256 bounty = _slashBoth(vault, address(0));
        assertEq(bounty, 4_000 * FIL);
        assertEq(BURN.balance, burnBefore + 16_000 * FIL + 2_880 * FIL);

        // Challenger pulls 5,000 FIL
        uint256 chalBefore = CHALLENGER.balance;
        vm.prank(CHALLENGER);
        assertEq(registry.withdraw(), 5_000 * FIL);
        assertEq(CHALLENGER.balance, chalBefore + 5_000 * FIL);

        // Operator CANNOT claim slashed collateral!
        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.CollateralLocked.selector);
        registry.claimCollateral(vault);
    }

    function test_DropExitingShareLivenessHelperWhenNoNewInstallRuns() public {
        address vault = _openWithQuarterFourGrant();

        vm.prank(ALICE);
        registry.askExit(vault);

        // Cannot drop share in same quarter
        vm.expectRevert(BackedStreamsRegistry.ShareDropTooEarly.selector);
        registry.dropExitingShare(vault);

        // Advance to Q7 without running `propose`/`install`: still reverts StillInShareMap before drop
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        vm.expectRevert(BackedStreamsRegistry.StillInShareMap.selector);
        registry.finishExit(vault);

        // Drop exiting share permissionlessly, then finishExit succeeds
        registry.dropExitingShare(vault);
        assertFalse(registry.inShareMap(vault));
        assertEq(registry.finishExit(vault), 20_000 * FIL);
    }

    // -------------------------------------------------------------------------
    // 9. Challenger Bond Floor/Pct, Acquittal (2-of-2 & 30-Day Expiry), Nonce & DoS Proof
    // -------------------------------------------------------------------------

    function test_ChallengerBondFloorAndPercentageAndTimeoutAcquittal() public {
        address smallVault = _openStream(ALICE, ALICE, 2_000 * FIL);
        address largeVault = _openStream(BOB, BOB, 40_000 * FIL);

        // Floor 500 FIL applies when 5% * K < 500 FIL
        assertEq(registry.challengerBond(smallVault), 500 * FIL);
        // 5% applies when 5% * K > 500 FIL
        assertEq(registry.challengerBond(largeVault), 2_000 * FIL);

        // Underfunded challenge reverts
        vm.prank(CHALLENGER);
        vm.expectRevert(
            abi.encodeWithSelector(BackedStreamsRegistry.InsufficientChallengerBond.selector, 1_999 * FIL, 2_000 * FIL)
        );
        registry.challenge{value: 1_999 * FIL}(largeVault, keccak256("weak"));

        // Valid challenge + single-multisig freeze + 1-of-2 slash vote that never gets 2nd vote
        vm.prank(CHALLENGER);
        registry.challenge{value: 2_000 * FIL}(largeVault, keccak256("false-claim"));
        vm.prank(MULTISIG_1);
        registry.freeze(largeVault);
        vm.prank(MULTISIG_1);
        registry.slash(largeVault, address(0)); // stale 1-of-2 approval

        // Permissionless acquittal reverts 1 epoch before 30-day timeout
        vm.roll(vm.getBlockNumber() + CHALLENGE_TIMEOUT - 1);
        vm.prank(BOB);
        vm.expectRevert(BackedStreamsRegistry.NotYetExpired.selector);
        registry.acquit(largeVault);

        // At 30-day expiry, anyone can acquit permissionlessly: unfreezes stream & awards 2,000 FIL bond to BOB
        vm.roll(vm.getBlockNumber() + 1);
        vm.prank(CHARLIE);
        (bool executed, uint256 awarded) = registry.acquit(largeVault);
        assertTrue(executed);
        assertEq(awarded, 2_000 * FIL);

        BackedStreamsRegistry.HostedStream memory ls = registry.getStream(largeVault);
        assertFalse(ls.frozen, "stream unfrozen after acquittal");
        assertEq(ls.compensation, 2_000 * FIL);

        uint256 bobBefore = BOB.balance;
        vm.prank(BOB);
        assertEq(registry.withdraw(), 2_000 * FIL);
        assertEq(BOB.balance, bobBefore + 2_000 * FIL);

        // Stale 1-of-2 slash approval from challengeNonce=0 CANNOT be executed by MULTISIG_2 now!
        vm.prank(MULTISIG_2);
        (bool staleExec,) = registry.slash(largeVault, address(0));
        assertFalse(staleExec, "challengeNonce prevented replay of stale 1-of-2 slash approval");
    }

    function test_RevertingChallengerContractCannotDoSSlash() public {
        address vault = _openStream(ALICE, ALICE, 20_000 * FIL);
        RevertingReceiver badChallenger = new RevertingReceiver(registry);
        uint256 bond = registry.challengerBond(vault);
        vm.deal(address(badChallenger), bond);
        badChallenger.challengeStream{value: bond}(vault, keccak256("proof"));

        // `slash` succeeds cleanly despite reverting challenger receive() because payout is pull-based!
        uint256 bounty = _slashBoth(vault, address(0));
        assertEq(bounty, 4_000 * FIL);
        assertEq(registry.claimable(address(badChallenger)), 5_000 * FIL);
        assertFalse(registry.isLive(vault));
    }

    // -------------------------------------------------------------------------
    // 10. Pause, Unpause, Volume Dispute Resolution & Freeze Isolation
    // -------------------------------------------------------------------------

    function test_PauseBurnsEntireOpenStreamAndCancelsPendingProposal() public {
        address vault = _openStream(ALICE, ALICE, 30_000 * FIL);
        address[] memory vs = new address[](1);
        vs[0] = vault;
        uint256[] memory vols = new uint256[](1);
        vols[0] = 9_000 * 1e6;
        _postAndBind(4, vs, vols);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);

        // Queue the next quarter's proposal, then pause during its hold.
        _postAndBind(5, vs, vols);
        vm.prank(KEEPER);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);
        vm.prank(MULTISIG_2);
        registry.pause();

        assertTrue(registry.paused());
        assertEq(f02.shareTotal(), 0, "100% routed to f099 burn");

        uint256 burnBefore = BURN.balance;
        (uint256 kept, uint256 burnedNow) = f02.awardBlockReward{value: 5_000 * FIL}();
        assertEq(kept, 0);
        assertEq(burnedNow, 5_000 * FIL);
        assertEq(BURN.balance, burnBefore + 5_000 * FIL);

        // Pre-pause proposal was cleared and cannot install
        vm.roll(vm.getBlockNumber() + HOLD_EPOCHS);
        vm.expectRevert(BackedStreamsRegistry.NoPendingProposal.selector);
        registry.install();

        // Unpause requires both multisigs
        vm.prank(MULTISIG_1);
        assertFalse(registry.unpause());
        assertTrue(registry.paused());
        vm.prank(MULTISIG_2);
        assertTrue(registry.unpause());
        assertFalse(registry.paused());

        vm.prank(KEEPER);
        vm.expectRevert(BackedStreamsRegistry.QuarterAlreadyProposed.selector);
        registry.propose(ENVELOPE_FIL, PRICE_MICRO);
    }

    function test_VolumeDisputeResolutionOverridesPostedVolume() public {
        address vault = _openStream(ALICE, ALICE, 20_000 * FIL);
        vm.prank(ALICE);
        registry.postVolume(vault, 100_000 * 1e6); // inflated claim

        // Both multisigs resolve dispute down to verified $1,000
        vm.prank(MULTISIG_1);
        assertFalse(registry.resolveDispute(vault, 1_000 * 1e6));
        vm.prank(MULTISIG_2);
        assertTrue(registry.resolveDispute(vault, 1_000 * 1e6));

        vm.prank(KEEPER);
        registry.bindQuarter(4);
        uint256 granted = _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);
        // matched = 1,000 * 0.5 / 0.441021 = 1,133.73286... FIL < 3,600 FIL collateral cap
        uint256 expected = (1_000 * 1e6 * 5_000 * FIL) / (10_000 * PRICE_MICRO);
        assertEq(granted, expected);
    }

    function test_FreezeStopsBadStreamSameMessageWithoutDisturbingHonestStream() public {
        address good = _openStream(ALICE, ALICE, 30_000 * FIL);
        address bad = _openStream(BOB, BOB, 30_000 * FIL);

        address[] memory vs = new address[](2);
        vs[0] = good;
        vs[1] = bad;
        uint256[] memory vols = new uint256[](2);
        vols[0] = 9_000 * 1e6;
        vols[1] = 9_000 * 1e6;
        _postAndBind(4, vs, vols);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);

        f02.awardBlockReward{value: 10_000 * FIL}();
        registry.collect();
        BackedStreamsRegistry.HostedStream memory g1 = registry.getStream(good);
        BackedStreamsRegistry.HostedStream memory b1 = registry.getStream(bad);
        assertEq(g1.escrowTotal + g1.released, b1.escrowTotal + b1.released);
        assertGt(g1.released, 0);

        // Freeze `bad` -> instant f02 replaceAddress to f099
        vm.prank(MULTISIG_1);
        registry.freeze(bad);
        assertEq(f02.shares(bad), 0);

        // Next block reward accrues to `good` normally and burns `bad`'s old share
        f02.awardBlockReward{value: 10_000 * FIL}();
        registry.collect();
        BackedStreamsRegistry.HostedStream memory g2 = registry.getStream(good);
        BackedStreamsRegistry.HostedStream memory b2 = registry.getStream(bad);
        assertGt(g2.escrowTotal + g2.released, g1.escrowTotal + g1.released, "good stream unaffected");
        assertEq(b2.escrowTotal + b2.released, b1.escrowTotal + b1.released, "bad stream gets 0 after freeze");
    }

    // -------------------------------------------------------------------------
    // 11. Reentrancy Safety (Withdraw, ClaimCollateral, Open Refund)
    // -------------------------------------------------------------------------

    function test_ReentrancyBlockedOnWithdrawClaimCollateralAndOpenRefund() public {
        ReentrantAttacker attacker = new ReentrantAttacker(registry);
        vm.deal(address(attacker), 50_000 * FIL);

        // Attack 1: reenter `open()` via excess-value refund callback
        attacker.setAttack(2, address(0));
        uint256 openPrice = registry.currentOpeningPrice();
        address vault = attacker.openWithOverpayment{value: openPrice + 20_000 * FIL + 500 * FIL}(20_000 * FIL);
        assertTrue(attacker.reentered(), "refund triggered attacker receive()");
        assertTrue(attacker.reenterReverted(), "reentrant open reverted");
        assertEq(bytes32(attacker.revertSelector()), bytes32(BackedStreamsRegistry.Reentrancy.selector));

        // Accrue payout so attacker can attempt reentrancy on `withdraw()`
        attacker.postVol(vault, 50_000 * 1e6);
        vm.prank(KEEPER);
        registry.bindQuarter(4);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);
        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect();

        // Attack 2: reenter `withdraw()`
        attacker.setAttack(0, vault);
        attacker.triggerWithdraw();
        assertTrue(attacker.reentered());
        assertTrue(attacker.reenterReverted());
        assertEq(bytes32(attacker.revertSelector()), bytes32(BackedStreamsRegistry.Reentrancy.selector));
        assertEq(registry.claimable(address(attacker)), 0);

        // Close stream cleanly via idle quarters + escrow vesting in Q7 so attacker can attack `claimCollateral()`
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        vm.prank(KEEPER);
        registry.bindQuarter(6);
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        registry.collect(); // vests remaining escrow
        registry.closeIdle(vault);

        // Attack 3: reenter `claimCollateral()`
        attacker.setAttack(1, vault);
        attacker.triggerClaimCollateral(vault);
        assertTrue(attacker.reentered());
        assertTrue(attacker.reenterReverted());
        assertEq(bytes32(attacker.revertSelector()), bytes32(BackedStreamsRegistry.Reentrancy.selector));
        assertEq(registry.backerCollateral(vault, address(attacker)), 0);
    }

    // -------------------------------------------------------------------------
    // 12. Exact Rounding & Dust Conservation (Single-Wei Precision)
    // -------------------------------------------------------------------------

    function test_ExactRoundingAndSingleWeiDustConservation() public {
        // Odd prime amounts & 3 unequal streams -> check every single wei across the entire system
        address v1 = _openStream(ALICE, ALICE, 13_337 * FIL + 17);
        address v2 = _openStream(BOB, BOB, 7_777 * FIL + 31);
        address v3 = _openStream(CHARLIE, CHARLIE, 19_999 * FIL + 53);

        uint256 totalDeposited =
            registry.totalOpeningBurned() + (13_337 * FIL + 17) + (7_777 * FIL + 31) + (19_999 * FIL + 53);

        address[] memory vs = new address[](3);
        vs[0] = v1;
        vs[1] = v2;
        vs[2] = v3;
        uint256[] memory vols = new uint256[](3);
        vols[0] = 33_333 * 1e6 + 7;
        vols[1] = 17_777 * 1e6 + 13;
        vols[2] = 41_111 * 1e6 + 29;
        _postAndBind(4, vs, vols);
        _proposeAndInstall(99_991 * FIL + 97, PRICE_MICRO);

        // Award prime-number wei rewards across multiple blocks + folds
        uint256 reward1 = 12_345 * FIL + 7919;
        uint256 reward2 = 54_321 * FIL + 104729;
        uint256 reward3 = 77_777 * FIL + 999983;
        f02.awardBlockReward{value: reward1}();
        registry.collect();
        f02.awardBlockReward{value: reward2}();
        vm.prank(MULTISIG_1);
        registry.freeze(v2); // triggers f02 fold with non-zero dust!
        f02.awardBlockReward{value: reward3}();
        registry.collect();
        _slashBoth(v2, CHALLENGER);

        uint256 totalMinted = reward1 + reward2 + reward3;
        assertEq(f02.totalMinted(), totalMinted);

        // Pull all available withdrawals
        uint256 withdrawn = 0;
        if (registry.claimable(ALICE) > 0) {
            vm.prank(ALICE);
            withdrawn += registry.withdraw();
        }
        if (registry.claimable(BOB) > 0) {
            vm.prank(BOB);
            withdrawn += registry.withdraw();
        }
        if (registry.claimable(CHARLIE) > 0) {
            vm.prank(CHARLIE);
            withdrawn += registry.withdraw();
        }
        if (registry.claimable(CHALLENGER) > 0) {
            vm.prank(CHALLENGER);
            withdrawn += registry.withdraw();
        }

        // Exact conservation to the VERY LAST WEI (zero wei created, zero wei lost!)
        uint256 systemAssets = address(f02).balance + address(registry).balance + v1.balance + v2.balance + v3.balance
            + BURN.balance + withdrawn;
        assertEq(systemAssets, totalDeposited + totalMinted, "exact single-wei conservation");

        // Internal f02 conservation including dust
        assertEq(
            address(f02).balance,
            (f02.accrued() - f02.totalClaimedInEpoch()) + f02.totalPayable() + f02.totalDust(),
            "exact f02 dust + payable conservation"
        );
        // Internal registry solvency
        assertEq(address(registry).balance, registry.totalLiabilities(), "exact registry liability match");
    }

    // -------------------------------------------------------------------------
    // 13. Access Control, Governance Guards & Additional Hardening Proofs
    // -------------------------------------------------------------------------

    function test_AccessControlUnanimityGuardsAndDirectVaultProtection() public {
        address vault = _openStream(ALICE, ALICE, 20_000 * FIL);

        // Unauthorized caller cannot sweep a StreamVault directly
        vm.prank(BOB);
        vm.expectRevert(StreamVault.OnlyRegistry.selector);
        StreamVault(payable(vault)).sweep(payable(BOB));

        // Unauthorized caller cannot write f02 share map directly
        IF02OpenStream.Share[] memory hijack = new IF02OpenStream.Share[](1);
        hijack[0] = IF02OpenStream.Share({wallet: BOB, share: DENOM});
        vm.prank(BOB);
        vm.expectRevert(abi.encodeWithSelector(MockF02OpenStream.UnauthorizedWriter.selector, BOB));
        f02.setShares(OPEN_STREAM_ID, hijack);

        // Non-multisig cannot freeze, slash, pause, unpause, resolveDispute, setGovernancePrice
        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.OnlyMultisig.selector);
        registry.freeze(vault);

        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.OnlyMultisig.selector);
        registry.pause();

        vm.prank(ALICE);
        vm.expectRevert(BackedStreamsRegistry.OnlyProposer.selector);
        registry.bindQuarter(4);

        // Same multisig cannot approve a unanimous action twice; cancelApproval clears pending 1-of-2
        vm.prank(MULTISIG_1);
        (bool exec1,) = registry.slash(vault, address(0));
        assertFalse(exec1);

        vm.prank(MULTISIG_1);
        vm.expectRevert(BackedStreamsRegistry.AlreadyApproved.selector);
        registry.slash(vault, address(0));

        bytes32 slashHash = keccak256(abi.encode("SLASH", vault, uint64(0), address(0)));
        vm.prank(MULTISIG_2);
        registry.cancelApproval(slashHash);
        assertEq(registry.pendingApprovals(slashHash), address(0));

        // unregisterPair frees pair cleanly for another stream
        address payer = address(0x9001);
        address payOp = address(0x9002);
        vm.prank(ALICE);
        registry.registerPair(vault, payer, payOp);
        vm.prank(ALICE);
        registry.unregisterPair(vault, payer, payOp);
        assertEq(registry.pairOwner(payer, payOp), address(0));
    }

    function test_SlashCannotRedirectChallengerBountyAndZeroBeneficiaryBurnsAll() public {
        // Case A: when a bonded challenger exists, multisigs cannot divert bounty to fallbackBeneficiary
        address v1 = _openStream(ALICE, ALICE, 20_000 * FIL);
        uint256 bond = registry.challengerBond(v1);
        vm.prank(CHALLENGER);
        registry.challenge{value: bond}(v1, keccak256("real-proof"));

        uint256 bounty = _slashBoth(v1, CHARLIE); // CHARLIE passed as fallback, MUST be ignored
        assertEq(bounty, 4_000 * FIL);
        assertEq(registry.claimable(CHALLENGER), 4_000 * FIL + bond, "challenger keeps bounty + bond");
        assertEq(registry.claimable(CHARLIE), 0, "fallback beneficiary receives nothing");

        // Case B: direct governance slash with no challenger and zero fallback burns 100% of collateral
        address v2 = _openStream(BOB, BOB, 15_000 * FIL);
        uint256 burnBefore = BURN.balance;
        uint256 zeroBounty = _slashBoth(v2, address(0));
        assertEq(zeroBounty, 0);
        assertEq(BURN.balance, burnBefore + 15_000 * FIL, "100% of collateral burns cleanly");
        assertEq(address(registry).balance, registry.totalLiabilities());
    }

    function test_FrozenStreamCollectBurnsAccrualAndBlocksMaturedEscrowUntilAcquit() public {
        address vault = _openWithQuarterFourGrant();

        f02.awardBlockReward{value: ENVELOPE_FIL}();
        registry.collect(); // 720 upfront, 2,880 escrow maturing in Q7

        // Accrue extra rewards in f02, then freeze before collect in Q7
        f02.awardBlockReward{value: 10_000 * FIL}();
        vm.prank(MULTISIG_1);
        registry.freeze(vault);

        vm.prank(KEEPER);
        registry.bindQuarter(7); // escrow is now at releaseQuarter == 7!
        uint256 burnBefore = BURN.balance;
        uint256 claimableBefore = registry.claimable(ALICE);
        registry.collect();

        // While frozen: folded f02 accrual burned AND matured 2,880 FIL escrow stayed locked!
        assertGt(BURN.balance, burnBefore, "frozen stream accrual burned");
        assertEq(registry.claimable(ALICE), claimableBefore, "frozen stream released zero escrow");
        assertEq(registry.getStream(vault).escrowTotal, 2_880 * FIL, "escrow still slashable while frozen");

        // Once acquitted, next collect releases the matured 2,880 FIL cleanly
        _acquitBoth(vault);
        registry.collect();
        assertEq(registry.getStream(vault).escrowTotal, 0);
        assertEq(registry.claimable(ALICE), claimableBefore + 2_880 * FIL);
    }

    function test_FinishExitDrainsFoldedF02PayableRow() public {
        address vault = _openWithQuarterFourGrant();

        // Request exit in Q4 -> exitQuarter = 7
        vm.prank(ALICE);
        registry.askExit(vault);

        // Accrue rewards in f02 WITHOUT collecting, then Q5 install folds them into `f02.payable[vault]`!
        f02.awardBlockReward{value: 5_000 * FIL}();
        vm.prank(KEEPER);
        registry.bindQuarter(5);
        _proposeAndInstall(ENVELOPE_FIL, PRICE_MICRO);
        assertEq(f02.activePayableRowCount(), 1, "folded payable row exists in f02");
        assertGt(f02.payableBalance(vault), 0);

        // Advance to Q7 and call finishExit directly without collect: must drain & burn payable row!
        vm.prank(KEEPER);
        registry.bindQuarter(7);
        uint256 burnBefore = BURN.balance;
        uint256 unlocked = registry.finishExit(vault);
        assertEq(unlocked, 20_000 * FIL);
        assertEq(f02.activePayableRowCount(), 0, "finishExit cleared folded f02 payable row");
        assertGt(BURN.balance, burnBefore, "unclaimed folded payable row burned to f099");
    }

    function test_SetGovernancePriceRequiresUnanimityAndEnforcesFloor() public {
        vm.prank(MULTISIG_1);
        vm.expectRevert(BackedStreamsRegistry.ZeroPrice.selector);
        registry.setGovernancePrice(0);

        // Raise governance floor from $0.441021 to $2.00/FIL
        vm.prank(MULTISIG_1);
        assertFalse(registry.setGovernancePrice(2_000_000));
        vm.prank(MULTISIG_2);
        assertTrue(registry.setGovernancePrice(2_000_000));
        assertEq(registry.governancePriceMicro(), 2_000_000);

        // Feed reporting $0.50/FIL is clamped up to $2.00/FIL governance floor
        (, uint256 eff) = registry.previewGrants(ENVELOPE_FIL, 500_000);
        assertEq(eff, 2_000_000);
    }

    // -------------------------------------------------------------------------
    // 14. Stateless Fuzz Tests
    // -------------------------------------------------------------------------

    function testFuzz_OpeningPriceMonotonicDecayAndFloor(uint256 opensRaw, uint256 dtRaw) public {
        uint256 opens = bound(opensRaw, 1, 15);
        uint256 dt = bound(dtRaw, 0, 365 * EPOCHS_PER_DAY);

        for (uint256 i = 0; i < opens; i++) {
            uint256 p = registry.currentOpeningPrice();
            vm.deal(ALICE, p);
            vm.prank(ALICE);
            registry.open{value: p}(ALICE, 0, p);
        }

        uint256 pNow = registry.openingPriceAt(block.number);
        uint256 pLater = registry.openingPriceAt(block.number + dt);
        assertLe(pLater, pNow, "opening price never rises with time");
        assertGe(pLater, 100 * FIL, "opening price never drops below 100 FIL floor");
    }

    function testFuzz_GrantsRespectCollateralCapAndEnvelope(
        uint256 colA,
        uint256 colB,
        uint256 volA,
        uint256 volB,
        uint256 envelopeFil,
        uint256 feedPrice
    ) public {
        colA = bound(colA, 0, 5_000_000 * FIL);
        colB = bound(colB, 0, 5_000_000 * FIL);
        volA = bound(volA, 0, 100_000_000 * 1e6);
        volB = bound(volB, 0, 100_000_000 * 1e6);
        envelopeFil = bound(envelopeFil, 0, 10_000_000 * FIL);
        feedPrice = bound(feedPrice, 1, 100_000_000); // $0.000001 to $100/FIL

        vm.deal(ALICE, colA + 1_000 * FIL);
        vm.deal(BOB, colB + 1_000 * FIL);
        address a = _openStream(ALICE, ALICE, colA);
        address b = _openStream(BOB, BOB, colB);

        address[] memory vs = new address[](2);
        vs[0] = a;
        vs[1] = b;
        uint256[] memory vols = new uint256[](2);
        vols[0] = volA;
        vols[1] = volB;
        _postAndBind(4, vs, vols);

        uint256 totalGranted = _proposeAndInstall(envelopeFil, feedPrice);
        assertLe(totalGranted, envelopeFil, "total grants <= envelope");
        assertLe(f02.shareTotal(), DENOM, "f02 share sum <= 1e18");

        uint256 gA = registry.getStream(a).quarterGrant;
        uint256 gB = registry.getStream(b).quarterGrant;
        assertLe(gA, (colA * 1_800) / 10_000, "stream A grant <= lam * K");
        assertLe(gB, (colB * 1_800) / 10_000, "stream B grant <= lam * K");
        assertLe(gA, (envelopeFil * 2_500) / 10_000, "stream A grant <= c * E");
        assertLe(gB, (envelopeFil * 2_500) / 10_000, "stream B grant <= c * E");
    }
}
