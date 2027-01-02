"""Join one unfiltered day. This audit never releases or quotes a grant."""
import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter, defaultdict
from pathlib import Path

import sources as src

HERE = Path(__file__).resolve().parent
DIGEST = 'e2c13a83180c2c71cf35de5a48a28a70d082425c9e730c6b0ac758c2c4bc7110'
require = src.require


def frozen(name, digest):
    raw = gzip.decompress((HERE / name).read_bytes())
    require(hashlib.sha256(raw).hexdigest() == digest, f'{name} changed')
    return json.loads(raw)


def load():
    return frozen('day.json.gz', DIGEST)


def amount(value, decimals):
    whole, fraction = divmod(value, 10**decimals)
    return f'{whole}.{fraction:0{decimals}d}'


def check_events(logs, contract, topics, start, end):
    seen = set()
    blocks = {}
    for log in logs:
        epoch, index = src.position(log)
        require(start <= epoch <= end and log['removed'] is False, 'outside canonical interval')
        require(log['address'] == contract and log['topics'][0] in topics, 'unexpected event')
        require((epoch, index) not in seen, 'duplicate log position')
        seen.add((epoch, index))
        require(blocks.setdefault(epoch, log['blockHash']) == log['blockHash'], 'conflicting blocks')


def declarations(data, pairs):
    """Only simple, uncontested declarations occur for the observed pairs."""
    events = data['registry']
    check_events(events, src.SRA, {src.DECLARED, src.CANCELED, src.REASSIGNED,
                 src.REMOVED, src.REPLACED}, src.Q1, src.AS_OF)
    declared = {}
    for event in events:
        kind, *args = event['topics']
        require(kind not in (src.REMOVED, src.REPLACED), 'orchestrator change needs review')
        payer, operator, owner = [src.address(int(word, 16)) for word in args]
        key = payer, operator
        if key in pairs:
            require(kind == src.DECLARED and key not in declared, 'contested pair needs review')
            require(src.position(event)[0] < src.CUTOFF, 'late registration needs review')
            declared[key] = owner, event
    calls = data['bindingOf']
    require(len(calls) == len(pairs), 'incomplete SRA calls')
    for payer, operator in pairs:
        raw = calls[payer + '/' + operator]
        value, = src.words(raw, 1)
        owner = src.address(value) if value else None
        require(owner == declared.get((payer, operator), (None,))[0], 'SRA history/state mismatch')
    return declared


def warm_rails(clients, rails):
    """Resolve the correct rail role, including CDN's distinct payment address."""
    result = {}
    for client, rows in clients.items():
        for row in rows:
            pdp, cache, cdn, payer, payee, provider, _, _, _, provider_id, _, _, dataset = row
            require(client == src.address(payer) and dataset > 0, 'wrong dataset client')
            for role, number in [('PDP', pdp), ('cache miss', cache), ('CDN', cdn)]:
                if not number or number not in rails:
                    continue
                _, sender, recipient, operator = rails[number]
                require(operator == src.WARM and sender == client, 'wrong dataset rail')
                if role == 'PDP':
                    require(recipient == src.address(payee), 'wrong storage payee')
                require(number not in result, 'ambiguous dataset')
                result[number] = dict(dataset=dataset, role=role, provider_id=provider_id,
                                      service_provider=src.address(provider),
                                      dataset_payee=src.address(payee))
    require(set(result) == {n for n, r in rails.items() if r[3] == src.WARM}, 'missing dataset')
    return result


def rate_changes(events):
    check_events(events, src.WARM, {src.RATE}, src.FIRST, src.LAST)
    updates = {}
    for event in events:
        _, dataset = event['topics']
        rail, _ = src.words(event['data'], 2)
        key = event['transactionHash'], rail
        require(key not in updates, 'ambiguous rate update')
        updates[key] = (int(dataset, 16), src.position(event), event['blockHash'])
    return updates


def decision(owner, operator, gross):
    if owner:
        return 'exclude: SRA'
    if operator != src.WARM:
        return 'outside Warm Storage'
    if gross == 0:
        return 'exclude: zero'
    return 'hold: open quarter'


def decode(event):
    if event['topics'][0] == src.SETTLED:
        gross, net, commission, fee, through = src.words(event['data'], 5)
        require(gross == net + commission + fee, 'inconsistent settlement')
        return 'RailSettled', gross, net, commission, fee, through
    net, commission, fee = src.words(event['data'], 3)
    return 'RailOneTimePaymentProcessed', net + commission + fee, net, commission, fee, ''


def reconcile(data):
    require(data['chain'] == 314, 'wrong chain')
    logs = data['pay']
    check_events(logs, src.PAY, {src.CREATED, src.SETTLED, src.ONE_TIME}, src.FIRST, src.LAST)
    new, old = src.rail_sources(logs)
    require(sorted(map(int, data['getRail'])) == old, 'incomplete historical rails')
    rails = src.rail_parties(new, data['getRail'])
    bindings = declarations(data, {(r[1], r[3]) for r in rails.values()})
    datasets = warm_rails(data['clients'], rails)
    changes = rate_changes(data['rates'])
    fpv = {}
    for row in data['fpv']:
        key = row['transactionHash'], row['logIndex']
        require(key not in fpv, 'duplicate indexer key')
        fpv[key] = row

    result = []
    for event in sorted(logs, key=src.position):
        if event['topics'][0] == src.CREATED:
            continue
        epoch, index = src.position(event)
        tx = event['transactionHash']
        _, raw_rail = event['topics']
        rail = int(raw_rail, 16)
        if rail in new:
            require(src.position(new[rail]) < (epoch, index), 'payment before creation')
        token, payer, payee, operator = rails[rail]
        require(token in src.ASSETS, 'unsupported asset')
        symbol, decimals = src.ASSETS[token]
        owner, binding = bindings.get((payer, operator), (None, None))
        kind, gross, net, commission, fee, through = decode(event)
        dataset = datasets.get(rail, {})
        rate_log = ''
        if dataset.get('role') == 'PDP' and event['topics'][0] == src.ONE_TIME:
            change = changes.pop((tx, rail), None)
            require(change is not None, 'missing rate update for one-time PDP payment')
            data_id, (height, rate_log), block = change
            require((height, block, data_id) == (epoch, event['blockHash'], dataset['dataset'])
                    and rate_log > index, 'rate update disagrees with dataset or log order')
        expected = dict(filecoinPayContract=src.PAY, epoch=str(epoch), logIndex=index,
                        transactionHash=tx, railId=str(rail), payer=payer, payee=payee,
                        operator=operator, tokenAddress=token, tokenSymbol=symbol,
                        tokenDecimals=decimals, totalAmountBaseUnits=str(gross),
                        netPayeeAmountBaseUnits=str(net), networkFeeBaseUnits=str(fee),
                        operatorComissionBaseUnits=str(commission), serviceOrchestrator=owner,
                        filecoinPayContractWhitelisted=True, tokenWhitelisted=True)
        require(fpv.pop((tx, index), None) == expected, f'FPV disagreement at {tx} log {index}')
        result.append(dict(epoch=epoch, log_index=index, rail=rail, event=kind,
                           decision=decision(owner, operator, gross), token=symbol,
                           gross=amount(gross, decimals), gross_units=gross, net_units=net,
                           commission_units=commission, fee_units=fee, payer=payer,
                           operator=operator, rail_payee=payee, orchestrator=owner or '',
                           binding_tx=binding['transactionHash'] if binding else '',
                           binding_log=src.position(binding)[1] if binding else '',
                           **dataset, rate_log=rate_log, settled_up_to=through, decimals=decimals,
                           token_address=token, block_hash=event['blockHash'], tx=tx,
                           explorer='https://filfox.info/en/message/' + tx))
    require(not fpv, 'extra indexer rows')
    require(len(result) == 516 and len(rails) == 176, 'day population changed')
    return result


def by_pair(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['payer'], row['operator'], row['token']].append(row)
    for (payer, operator, token), items in sorted(groups.items()):
        first = items[0]
        total = sum(r['gross_units'] for r in items)
        yield dict(payer=payer, operator=operator, token=token, orchestrator=first['orchestrator'],
                   rows=len(items), positive=sum(r['gross_units'] > 0 for r in items),
                   gross=amount(total, first['decimals']), gross_units=total,
                   net_units=sum(r['net_units'] for r in items),
                   fee_units=sum(r['fee_units'] for r in items),
                   commission_units=sum(r['commission_units'] for r in items),
                   rails=len({r['rail'] for r in items}), payees=len({r['rail_payee'] for r in items}),
                   decision=decision(first['orchestrator'], operator, total))


def page_check(rows):
    """Identify the equal-value substitution in the original six-page read."""
    pages = frozen('page-keys.json.gz',
                   'a3e31f9b6a82da4b20c5e532362b4c5fccb37e0ed622d3fed3438dc52be27599')
    observed = Counter((r['transactionHash'], r['logIndex'], int(r['epoch']),
                        int(r['railId']), int(r['totalAmountBaseUnits']))
                       for page in pages for r in page)
    chain = Counter((r['tx'], r['log_index'], r['epoch'], r['rail'], r['gross_units']) for r in rows)
    missing = list((chain - observed).elements())
    extra = list((observed - chain).elements())
    require([len(page) for page in pages] == [100]*5 + [16] and len(observed) == 515
            and len(missing) == len(extra) == 1 and extra[0] in chain
            and missing[0][-1] == extra[0][-1] == 0
            and pages[3][-1] == pages[4][0], 'unexpected page-boundary evidence')
    return missing[0], extra[0]


def registration_example(rows, epoch):
    """Illustration only. A first registration for one previously unbound pair."""
    require(src.AS_OF < epoch < src.NEXT, 'example must be later in Q1')
    payer = '0x305025d07c1dee47f25a4990179eff2becddca0b'
    pair = [r for r in rows if r['payer'] == payer and r['operator'] == src.WARM]
    require(pair and all(not r['orchestrator'] and r['token_address'] == src.USDFC
                         for r in pair), 'example requires an unassigned USDFC pair')
    covered = pair if epoch < src.CUTOFF else []
    return len(covered), sum(r['gross_units'] for r in covered)


def csv_bytes(rows):
    stream = io.StringIO(newline='')
    fields = dict.fromkeys(k for row in rows for k in row)
    writer = csv.DictWriter(stream, fieldnames=list(fields), lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def check_files(rows, write=False):
    for name, table in [('records.csv', rows), ('pairs.csv', list(by_pair(rows)))]:
        path = HERE / name
        raw = csv_bytes(table)
        if write:
            path.write_bytes(raw)
        else:
            require(path.read_bytes() == raw, f'{name} differs from replay')


def report(rows, missing, extra):
    print('Filecoin mainnet 314 | epochs 6670216–6673095 | SRA through 6685500')
    print('516 events on 176 rails matched FPV by transaction and log index.')
    warm = [r for r in rows if r['operator'] == src.WARM]
    print(f"Warm Storage: {len(warm)} records, {len({r['rail'] for r in warm})} rails,"
          f" {len({r['payer'] for r in warm})} payer addresses.")
    for label, group in [
        ('Warm Storage, gross', warm),
        ('  Hold positive', [r for r in warm if r['decision'].startswith('hold')]),
        ('  Exclude zero', [r for r in warm if not r['gross_units']]),
        ('Outside Warm Storage, unassigned', [r for r in rows if r['decision'].startswith('outside')]),
        ('Existing SRA credit, exclude', [r for r in rows if r['orchestrator']]),
    ]:
        require(len({r['token'] for r in group}) == 1, 'never combine assets')
        total = amount(sum(r['gross_units'] for r in group), group[0]['decimals'])
        print(f"{label:34} {len(group):3d}   {total} {group[0]['token']}")
    pdp = [r for r in warm if r['rate_log'] != '']
    print(f"One-time PDP payments followed by a rate update: {len(pdp)} "
          f"({amount(sum(r['gross_units'] for r in pdp), 18)} USDFC).")
    print('No second credit. Missing attribution can change before the Q1 cutoff.')
    print(f'Original pagination: 515 distinct keys. Epoch {missing[2]}, log {extra[1]} '
          f'repeated, log {missing[1]} absent. Both zero. Eight short windows match the chain.')
    n, units = registration_example(rows, src.CUTOFF - 1)
    late, _ = registration_example(rows, src.CUTOFF)
    print(f'Example only: a first registration for payer 0x305025… just before cutoff would '
          f'cover {n} earlier rows ({amount(units, 18)} USDFC). At cutoff it covers {late}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='also repeat the public reads')
    parser.add_argument('--write', action='store_true', help='rebuild the CSVs from frozen inputs')
    parser.add_argument('--rail', type=int, help='show all events on one rail as JSON')
    args = parser.parse_args()
    data = load()
    rows = reconcile(data)
    missing, extra = page_check(rows)
    if args.live:
        current = src.capture()
        changed = [key for key in data if current[key] != data[key]]
        require(not changed, 'public data changed, review ' + ', '.join(changed))
        print('Matched Filfox, GLIF payment logs and all eight FPV windows.')
    check_files(rows, args.write)
    if args.rail is None:
        report(rows, missing, extra)
    else:
        matches = [row for row in rows if row['rail'] == args.rail]
        if not matches:
            parser.error('no such rail in this day')
        print(json.dumps(matches, indent=2))


if __name__ == '__main__':
    main()
