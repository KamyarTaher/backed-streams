# Which payments could a new service count?

**Hold all 329 positive Warm Storage payments.** They total **9.246282698858361226 USDFC**. The contract identifies the payer, payment recipient and dataset on each rail. No Service Rewards Actor (SRA) orchestrator was listed for those pairs at the check. A later registration can still claim them for the existing service stream. Crediting a second stream today would risk counting them twice.

Run from the repository root with Python 3.9 or newer. The default check needs no packages, network or account.

```sh
python3 -B reconciliation/replay.py
```

[Look up a payment](records.csv) by transaction and log index, or [look up a pair](pairs.csv) by payer and operator. A rail is a Filecoin Pay payment channel. The operator manages the rail. The payee receives its net payments. An orchestrator can claim a **payer and operator pair** for reward accounting. These are different roles.

## One day on Filecoin mainnet

Chain 314, epochs 6,670,216 through 6,673,095 inclusive. The day starts at 23:08 UTC on 27 December 2026 and ends just before 23:08 UTC on 28 December. This is a fixed interval inside the first Solstice quarter. Registry state is pinned at epoch 6,685,500, 2 January 2027 at 06:30 UTC. The indexer was read later on 2 January.

| Evidence | Events | Gross in the original asset | Treatment for a new Warm Storage stream |
|---|---:|---:|---|
| Warm Storage, positive settlements on storage (PDP) rails | 44 | 4.993992220447620450 USDFC | Hold |
| Warm Storage, one-time payments on PDP rails | 282 | 4.252000000000000000 USDFC | Hold separately |
| Warm Storage, one-time CDN payments | 3 | 0.000290478410740776 USDFC | Hold separately from storage |
| Warm Storage, zero settlements | 146 | 0 USDFC | Keep for audit, exclude from paid volume |
| Two other operators, rails 2721 and 2722 | 2 | 128.899168113425925927 USDFC | Outside this service, attribution unresolved |
| Existing FIL GTM pair, rail 3580 | 39 | 61.589699 axlUSDC | Exclude from second credit |

The Warm Storage contract operated **475 events on 173 rails**. The dataset lookup resolves 173 dataset IDs, 20 provider IDs and 21 payer addresses. Only 18 payer addresses paid a positive amount. These counts do not establish distinct businesses or independent customers. The net to rail payees was 9.200051285364069399 USDFC. Network fees were 0.046231413494291827 USDFC and operator commission was zero.

The 477 USDFC events with no orchestrator listed total 138.145450812284287153 USDFC. Taking that whole amount as Warm Storage sales would include two unrelated operators. The 514 already credited events used in the [earlier model input](../sim/calibration/q1_counted.csv) cover a different interval. This check allocates **zero** new rewards and changes no model input.

## Three checks for an operator

1. **Check the charge type.** Run `python3 -B reconciliation/replay.py --rail 3374`. In [this transaction](https://filfox.info/en/message/0xa9173abc23c6d6285a1839d2771a5285c7fa2740fa01083e0067e8be9afbfeb8), log 14 records 0.011 USDFC gross, 0.010945 to the payee and 0.000055 in fees. Warm Storage log 15 updates the rate for dataset 1963, provider ID 1. Each of the 282 one-time PDP charges has a later `RailRateUpdated` log for that rail and dataset in the same transaction. The rate change adds no payment. [The service code](https://github.com/FilOzone/filecoin-services/blob/c9a022fec30eab123e142cde686cf29ed8d995aa/service_contracts/src/lib/LibRails.sol#L379-L404) shows how a pending amount and a rate change can occur together. The amounts show what the charges are. All 282 match Warm Storage's [published one-time fees](https://docs.filecoin.io/store-data/pricing) for adding files, deleting files or creating a data set. 250 are the 0.011 USDFC for adding one file. These fees pay back the provider's gas, and [FIP-0118 §2.3](https://github.com/filecoin-project/FIPs/blob/master/FIPS/fip-0118.md#L788-L803) counts them in settled volume.
2. **Check the recipient.** [One transaction](https://filfox.info/en/message/0x5504f6ebdebed3d4cd499d41e45ad1b9250b49819f6ac413bb65188a42d1368f) settled three CDN charges at logs 876, 879 and 882. Rails 2422, 2425 and 2883 belong to datasets 1375, 1376 and 1777. They share one rail payee. Each dataset lists a different storage payee. Grouping by transaction would drop two payments. Crediting the storage payees would name the wrong recipients.
3. **Check the reward claim.** For [rail 3580](https://filfox.info/en/message/0x3e8cba676971f6af6b04ace6c22182553cf99e9eaf369eefd585d865a78aa45f), compare the payer and operator with [log 136 at epoch 6,623,784](https://filfox.info/en/message/0x108fd66fde75748b3ff43c04a96de9c81ef47769ffa037ea76a87ec4e2e33ce4). The SRA declaration, `bindingOf` and the indexer's attributed address agree with [FIL GTM's seat](https://github.com/filecoin-project/solstice-governance/blob/14fa0a7716d72b1fafdbb2562be9394bf01430b2/docs/05-orchestrator-registry.md). The declaration establishes attribution. It does not establish a reward payout.

## Why an empty field stays undecided

The largest Warm Storage payer by event count, `0x305025d07c1dee47f25a4990179eff2becddca0b`, used 122 rails and 20 payees. A single first registration of its pair with the Warm Storage operator could affect **199 payments** worth **3.330775134551536936 USDFC**. That illustrates why the unit of attribution matters.

| Hypothetical first registration with the SRA | Earlier payments in this day covered for Q1 | Positive Warm Storage records still on hold |
|---|---:|---:|
| At epoch 6,713,093 | 199 | 130 |
| At epoch 6,713,094 | 0 | 329 |

This example assumes the pair stays unbound until then, a valid registration and no later changes. Neither event was observed. [FIP-0118 §2.2](https://github.com/filecoin-project/FIPs/blob/master/FIPS/fip-0118.md#L671-L689) lets an ordinary registration reach back into the unbound part of the same quarter. The [Q1 parameters](https://fpvindexer.fidl.tech/quarters/1/parameters) set a 20,160-epoch cutoff before 6,733,254. Registration from 11 January at 20:27 UTC applies to Q2. A zero SRA address today cannot settle the Q1 decision.

After Q1 closes, a reviewer still needs the final registry history, any cancellations, reassignments and removals, the reconciled posting and evidence that a host may legitimately claim the activity. Shared control, self-funding and the proposed [vault exclusions](../sim/SPEC.md#3-hosted-streams) cannot be decided from these addresses alone. A rejected or missing SRA claim never automatically becomes a host claim.

## Why matching totals were insufficient

One unfiltered [six-page read](https://fpvindexer.fidl.tech/payments?limit=100&page=4&fromEpoch=6670216&toEpoch=6673095) returned 516 rows but only 515 distinct transaction/log keys. At epoch 6,670,684 the final row of page 4 and the first row of page 5 both contained [rail 3402, log 59](https://filfox.info/en/message/0x5b006461e2d40e03866b76ce40b9f96ee4381746442b80fdc4bed237a166cf22). [Rail 3400, log 58](https://filfox.info/en/message/0x2698fc4acccc701c1fa882041a8f0b108af3f2da165043dd6eb13e0384ee2136) was missing. Both amounts were zero. The [captured page keys](page-keys.json.gz) reproduce that observation. It does not establish a persistent indexer error or any lost payment.

The accepted read uses eight disjoint windows of 360 epochs, each on one page. The counts were 67, 82, 56, 45, 49, 55, 68 and 94. All 516 distinct keys match the chain. The replay rejects missing, duplicate or mismatched events even when totals agree. It sums base units before formatting. Truncating each of the 477 USDFC rows to six decimals first loses 21 millionths of a token compared with truncating their sum once.

## Sources and replay boundary

- [Public reads](sources.py) query [Filfox](https://filfox.info/rpc/v1) and [GLIF](https://api.node.glif.io/rpc/v1) for the same [Filecoin Pay events](https://github.com/FilOzone/filecoin-pay/blob/70aa28a605c956380ff188c41c1111e8a0c50c64/src/FilecoinPayV1.sol#L77-L105). There is no payer, rail, orchestrator or counted-volume filter. Both returned the same 516 payments and two creations after ordering by epoch and log index. The snapshot stores one copy. This checks one admitted contract over one day. The endpoints may share upstream infrastructure.
- Filfox also supplies [`getRail`](https://github.com/FilOzone/filecoin-pay/blob/70aa28a605c956380ff188c41c1111e8a0c50c64/src/FilecoinPayV1.sol#L313) for 174 older rails at 6,670,215. Rails 3674 and 3675 use their creation logs. [Warm Storage](https://github.com/FilOzone/synapse-sdk/blob/e8de799a83290f3d97ad472d0994bc3060c26eff/packages/synapse-core/src/abis/generated.ts#L3991-L3994) [client dataset tuples](https://github.com/FilOzone/synapse-sdk/blob/e8de799a83290f3d97ad472d0994bc3060c26eff/packages/synapse-core/src/abis/generated.ts#L3505-L3537) at 6,673,095 identify the rail role and provider. This is end-of-day state. The 291 rate updates are supporting logs only.
- [Registry events](https://github.com/filecoin-project/solstice/blob/7fb7b4eda6d0718dcad70f0603af5484d144a966/src/ServiceRewardsActor.sol#L61-L68) from Q1 activation to the pinned height are checked against [`bindingOf(payer, operator)`](https://github.com/filecoin-project/solstice/blob/7fb7b4eda6d0718dcad70f0603af5484d144a966/src/ServiceRewardsActor.sol#L594-L599) for every observed pair. The replay handles this day's simple declarations. It stops on a contested pair, an orchestrator change or a disagreement. It is not a general quarter indexer.
- [Frozen inputs](day.json.gz) are UTF-8 JSON compressed with gzip. They contain block hashes, raw logs and call results, the relevant dataset tuples, and FPV fields with integer amounts. [The replay](replay.py) checks a pinned SHA-256 digest, decodes the logs and compares every payment with FPV. The digest detects changes to the local copy. It does not authenticate an RPC provider.
- [Records](records.csv) preserve the token address, decimals, gross, net, commission and fee in base units. Import large integer columns as text. Use `tx` and `log_index` together. `rate_log` refers to the same transaction. `binding_tx` and `binding_log` identify the separate SRA declaration. Blank fields mean no corresponding observation. `settled_up_to` describes service coverage, while `epoch` locates the event.

For an independent online comparison run `python3 -B reconciliation/replay.py --live`. This adds historical public reads, may take several minutes and never overwrites the snapshot. A pruned endpoint or a changed indexer result stops the check. Review the discrepancy before drawing conclusions. Run `python3 -B -m unittest discover -s reconciliation -v` for the offline tests. To regenerate just the two CSVs from the snapshot use `python3 -B reconciliation/replay.py --write`.
