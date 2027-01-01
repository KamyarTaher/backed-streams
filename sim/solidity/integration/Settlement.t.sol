// SPDX-License-Identifier: Apache-2.0 OR MIT
pragma solidity ^0.8.36;

import {OpenStreamGateTest, Registry} from "./OpenStreamGate.t.sol";
import {BackedStreamsRegistry} from "./registry/src/BackedStreamsRegistry.sol";
import {IF02OpenStream, ISraPairRegistry} from "./registry/src/interfaces/IF02OpenStream.sol";
import {defaultRegistryParams} from "./registry/test/utils/FoundryTest.sol";
import {FVMRewards} from "../src/lib/FVMRewards.sol";
import {FixedU18} from "../src/lib/FixedU18.sol";
import {SERVICE_ID, Share as ActorShare} from "../src/lib/FVMRewardTypes.sol";
import {ONE} from "../src/lib/OpenStreams.sol";

/// Test bridge. The proxy fixture's eligibility mock is the designated writer.
/// Both routes use Solstice's encoder and the same mock f02 ledger.
contract MockWriter is Registry, IF02OpenStream {
    function setShares(uint64 id, IF02OpenStream.Share[] calldata rows) external {
        ActorShare[] memory shares = new ActorShare[](rows.length);
        for (uint256 i; i < rows.length; ++i) {
            shares[i] = ActorShare(rows[i].wallet, FixedU18.wrap(rows[i].share));
        }
        FVMRewards.setShares(id, shares);
    }

    function replaceAddress(uint64 id, address from, address to) external {
        FVMRewards.replaceAddress(id, from, to);
    }

    function claim(uint64 id, address[] calldata wallets) external returns (uint256[] memory) {
        return FVMRewards.claim(id, wallets);
    }
}

/// Expose one internal operation to the test keeper at the activation epoch.
/// The caller must renormalize surviving rows before the next award.
contract MockHandoffRegistry is BackedStreamsRegistry {
    constructor(IF02OpenStream writer, ISraPairRegistry pairs, address a, address b)
        BackedStreamsRegistry(writer, pairs, 100, a, b, msg.sender, 5, 0, defaultRegistryParams())
    {}

    function leaveHost(address vault) external onlyProposer {
        _removeFromShareMapAndBurn(vault);
    }
}

contract SettlementTest is OpenStreamGateTest {
    uint256 constant MOCK_PRICE = 441_021; // micro-USD per FIL
    uint256 constant PRINCIPAL = 60_000 ether;

    MockHandoffRegistry hosted;
    address vault;

    function test_SettledPayToHostPromotionAndExhaustion() public {
        string memory fixture = vm.envString("MOCK_PERIODS");
        uint256[] memory volumes = vm.parseJsonUintArray(fixture, ".volumes");
        uint256[] memory grants = vm.parseJsonUintArray(fixture, ".grants");

        MockWriter writer = new MockWriter();
        registry = writer;
        _migrate(); // Q2 missed. Host 100 starts at zero with f099, then gains weight under hold.
        for (uint64 q = 3; q <= 4; ++q) _landGate(q);

        hosted = new MockHandoffRegistry(writer, ISraPairRegistry(address(sra)), owner1, owner2);
        vault = hosted.open{value: PRINCIPAL + 100 ether}(address(this), PRINCIPAL, 100 ether);
        address payer = makeAddr("mock payer");
        vm.mockCall(
            address(sra), abi.encodeCall(ISraPairRegistry.isPairBound, (payer, address(this))), abi.encode(false)
        );
        hosted.registerPair(vault, payer, address(this));
        _landGate(5);

        // Same settlements, different whole-pool forecasts. At 88,039 FIL the
        // third share is below 10%. Rewind to the same vault before trying 80,000.
        uint256 beforeReporting = vm.snapshotState();
        _report(payer, volumes, grants, 88_039 ether);
        vm.expectRevert();
        registry.route(actor, vault);
        assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);
        emit log("Below threshold. No registration queued.");
        assertTrue(vm.revertToState(beforeReporting));

        _report(payer, volumes, grants, 80_000 ether);
        uint256 fromHost = _promote(vm.parseJsonUint(fixture, ".theta"));
        _exhaustAndReturn(fromHost);
    }

    function _report(address payer, uint256[] memory volumes, uint256[] memory grants, uint256 mockPool) internal {
        emit log_named_uint("Mock whole pool (FIL)", mockPool / 1 ether);
        for (uint64 q = 6; q <= 9; ++q) {
            assertEq(hosted.pairOwner(payer, address(this)), vault);
            _approve(q, volumes[q - 6], grants[q - 6], mockPool);
        }
    }

    function _approve(uint64 q, uint256 volume, uint256 expectedGrant, uint256 mockPool) internal {
        vm.roll(ACTIVATION + q * QUARTER);
        hosted.postVolume(vault, volume);
        vm.roll(_gateOpen(q));
        hosted.bindQuarter(q);
        hosted.propose(mockPool, MOCK_PRICE);
        _landGate(q); // Also waits out the registry's 20,160-epoch proposal hold.
        assertEq(hosted.install(), expectedGrant);
        ActorShare[] memory rows = rewardActor().getShares(OPEN_ID);
        assertEq(rows.length, 1);
        assertEq(rows[0].wallet, vault);
        uint256 share = FixedU18.unwrap(rows[0].share);
        assertEq(share, expectedGrant * 1 ether / mockPool);
        assertEq(share < 0.1e18, q == 8 && mockPool == 88_039 ether);
        registry.observe(vault, hosted.installedQuarter(), int256(share));
        if (q < 9) {
            vm.expectRevert();
            registry.route(actor, vault);
        }
        emit log_named_uint("Installed share of the whole pool (1e18)", share);
    }

    function _promote(uint256 theta) internal returns (uint256 fromHost) {
        rewardActor().mockAwardBlockReward(1 ether);
        uint256 expected = _row(OPEN_ID).accrued;
        (fromHost,,) = hosted.collect();
        assertEq(fromHost, expected);
        assertGt(fromHost, 0);
        uint64 id = _place(vault); // Asserts both holds, no early ID, writer, recipient and weight budget.
        assertEq(id, 101);
        hosted.leaveHost(vault);
        assertFalse(hosted.inShareMap(vault));
        assertEq(rewardActor().getShares(OPEN_ID).length, 0);
        assertEq(rewardActor().strippedBurnOf(OPEN_ID), 1 ether);

        // Consensus is at its floor. Q9 service takes 45%, half the residual is open.
        assertEq(_weight(id), int256(theta / 2) * 0.05e18 / ONE);
        assertEq(_weight(OPEN_ID), ((ONE - int256(theta)) / 2) * 0.05e18 / ONE);
        rewardActor().mockAwardBlockReward(1 ether);
        assertEq(_row(OPEN_ID).accrued, 0);
        assertEq(_row(id).accrued, uint256(_weight(id)));
        emit log_named_uint("Held promotion to ID", id);
        emit log_named_uint("Host award (attoFIL)", fromHost);
    }

    function _exhaustAndReturn(uint256 fromHost) internal {
        uint256 earned = _row(101).accrued;
        assertGt(earned, 0);
        _landGate(10);
        assertEq(_weight(CONSENSUS_ID), ONE / 2);
        assertEq(_weight(SERVICE_ID), ONE / 2);
        assertEq(_weight(OPEN_ID), 0);
        assertEq(_weight(101), 0);
        rewardActor().mockAwardBlockReward(1 ether);
        assertEq(_row(101).accrued, earned);

        hosted.bindQuarter(10);
        hosted.propose(0, 0);
        uint64 due = _activation();
        registry.close(actor, 101);
        _settle(due - 1);
        assertEq(_row(101).id, 101);
        _settle(due);
        assertEq(_row(101).id, 0);
        assertEq(_weight(OPEN_ID), 0);
        assertEq(_row(OPEN_ID).id, OPEN_ID);
        assertEq(rewardActor().mockState().streams.length, 3);
        assertEq(registry.route(actor, vault), 0);
        assertEq(rewardActor().mockState().pendingWritesQueue.length, 0);

        // Claim the removed ID into the same vault before replacing the old ceiling.
        address[] memory wallets = hosted.liveVaults();
        assertEq(FVMRewards.claim(101, wallets)[0], earned);
        assertEq(vault.balance, earned);
        assertEq(rewardActor().mockState().tombstones.length, 0);
        (uint256 kept,,) = hosted.collect();
        assertEq(kept, earned);
        (uint256 repeated,,) = hosted.collect();
        assertEq(repeated, 0);
        assertEq(vault.balance, 0);
        uint256 total = fromHost + earned;
        assertEq(hosted.getStream(vault).claimedInQuarter, total);
        assertEq(hosted.claimable(address(this)), fromHost / 5 + earned / 5);
        assertEq(hosted.getStream(vault).remainingGrant + total, hosted.getStream(vault).quarterGrant);
        assertEq(hosted.install(), 0);
        assertTrue(hosted.isLive(vault));
        assertEq(hosted.getStream(vault).remainingGrant, 0);
        assertEq(rewardActor().strippedBurnOf(OPEN_ID), 1 ether);
        emit log_named_uint("Final ID 101 claim (attoFIL)", earned);

        for (uint64 q = 11; q <= 12; ++q) {
            vm.roll(_gateOpen(q) + HOLD_EPOCHS);
            hosted.bindQuarter(q);
            hosted.collect();
            if (q == 11) assertEq(hosted.totalEscrowed(), total - fromHost / 5 - earned / 5);
        }
        assertEq(hosted.withdraw(), total);
        assertEq(hosted.closeIdle(vault), PRINCIPAL);
        assertEq(hosted.claimCollateral(vault), PRINCIPAL);
        assertEq(hosted.totalLiabilities(), 0);
        assertEq(address(hosted).balance, 0);
        emit log("Host 100 retained at zero capacity. Escrow vested, principal returned, liabilities zero.");
    }

    receive() external payable {}
}
