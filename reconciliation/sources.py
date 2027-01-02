"""Fixed public reads for the 27–28 December Filecoin Pay reconciliation.

No accounts or dependencies. Keep the payment scan independent of FPV's rails.
"""
import json
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

FIRST, LAST = 6670216, 6673095  # inclusive
Q1, NEXT = 6470280, 6733254
CUTOFF = NEXT - 20160
AS_OF = 6685500
PAY = '0x23b1e018f08bb982348b15a86ee926eebf7f4daa'
SRA = '0x0339f205314c8210af7cb075d1a96d012e7896a9'
WARM = '0x8408502033c418e1bbc97ce9ac48e5528f371a9f'
GTM = '0x97a90f5696be5e3c8d3752c92adac287c2b4484e'
USDFC = '0x80b98d3aa09ffff255c3ba4a241111ff1262f045'
AXL = '0xeb466342c4d449bc9f53a865d5cb90586f405215'
ASSETS = {USDFC: ('USDFC', 18), AXL: ('axlUSDC', 6)}
CREATED = '0xb9f4f448b1c10a427fd0df9553b65fbd49cea0137977ce50f8deb47864b4754f'
SETTLED = '0x14e2efd598f2db6bfe762fcf9a830ffdfcba170d263d4a4956f36176ba82d3f3'
ONE_TIME = '0x70358589bc618854360f545817cd39ae53b440c5c6ef7bb83db1c86f3496f723'
RATE = '0xe48d2ac923afa407ac53fd133176c8ba21d06ab27a0a79391ce837609fe19a63'
DECLARED = '0xab1e5847d862c8574e05f63df2d6790a108511601fa8e6baffda37ada8af7be0'
CANCELED = '0x89dc1ad4c19382993d7273ad36c482b8507b1764f52b0a6a699dcc591a1b1110'
REASSIGNED = '0x110d3c02b5801f445234c2d770ad379a17358667663dfdd753e5e32a1c0a08bf'
REMOVED = '0xf43b5a4338c3885b9a0472860e7018779fb25c5852ad2fa47e6665a5cc056808'
REPLACED = '0x0a7846ce94d0194a3e2eeaa302fcf7e9fa784f63077cb08e3f34bf96c3d9cac2'
FILFOX = 'https://filfox.info/rpc/v1'
GLIF = 'https://api.node.glif.io/rpc/v1'
INDEX = 'https://fpvindexer.fidl.tech/payments?limit=100&page=1&fromEpoch={}&toEpoch={}'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def words(data, size=None):
    require(data.startswith('0x') and len(data) % 64 == 2, 'invalid ABI words')
    result = [int(data[i:i+64], 16) for i in range(2, len(data), 64)]
    require(size is None or len(result) == size, 'unexpected ABI length')
    return result


def address(word):
    require(0 <= word < 2**160, 'invalid address')
    return '0x%040x' % word


def position(log):
    return int(log['blockNumber'], 16), int(log['logIndex'], 16)


def read(url, method=None, params=None):
    body = None
    if method:
        require(method in ('eth_chainId', 'eth_getBlockByNumber', 'eth_getLogs', 'eth_call'),
                'unsupported RPC method')
        body = json.dumps(dict(id=1, jsonrpc='2.0', method=method, params=params)).encode()
    req = urllib.request.Request(url, data=body, headers={
        'User-Agent': 'backed-streams-public-reconciliation/1', 'Content-Type': 'application/json'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.load(resp)
            if not method:
                return data
            require(data.get('result') is not None, f'{method} unavailable at {url}')
            return data['result']
        except (OSError, ValueError):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


def call(target, data, epoch):
    return read(FILFOX, 'eth_call', [dict(to=target, data=data), hex(epoch)])


def logs(url, contract, topics, start, end, stride, pool):
    def window(a):
        query = dict(address=contract, topics=[topics], fromBlock=hex(a),
                     toBlock=hex(min(a + stride - 1, end)))
        return read(url, 'eth_getLogs', [query])

    chunks = pool.map(window, range(start, end + 1, stride))
    return sorted((item for chunk in chunks for item in chunk), key=position)


def rail_sources(events):
    new, old = {}, set()
    for event in events:
        topic, rail = event['topics'][:2]
        number = int(rail, 16)
        if topic == CREATED:
            require(number not in new, 'duplicate rail creation')
            new[number] = event
        else:
            old.add(number)
    return new, sorted(old - new.keys())


def rail_parties(new, calls):
    # token, payer, payee, operator. A rail's operator is fixed at creation.
    rails = {}
    for number, event in new.items():
        _, _, payer, payee = event['topics']
        token, operator, *_ = words(event['data'], 5)
        rails[number] = (address(token), address(int(payer, 16)),
                         address(int(payee, 16)), address(operator))
    for rail, data in calls.items():
        require(int(rail) not in rails, 'ambiguous rail')
        rails[int(rail)] = tuple(map(address, words(data, 12)[:4]))
    return rails


def project_pages(pages):
    # Preserve base units and the indexer's spelling. Ignore floating display
    # amounts, changing quarter status and page order.
    keys = ('filecoinPayContract epoch logIndex transactionHash railId payer payee '
            'operator tokenAddress tokenDecimals tokenSymbol totalAmountBaseUnits '
            'netPayeeAmountBaseUnits networkFeeBaseUnits operatorComissionBaseUnits '
            'serviceOrchestrator filecoinPayContractWhitelisted tokenWhitelisted').split()
    rows = []
    for i, page in enumerate(pages):
        start = FIRST + i * 360
        meta = page['pagination']
        require((int(meta['page']), int(meta['pagesCount']), int(meta['totalCount'])) ==
                (1, 1, len(page['data'])), 'FPV window incomplete or paginated')
        for row in page['data']:
            require(start <= int(row['epoch']) < start + 360, 'FPV window mismatch')
            require(row['quarter']['q'] == 1, 'wrong FPV quarter')
            rows.append({k: row[k] for k in keys})
    require(len(rows) == 516, 'wrong FPV count')
    return sorted(rows, key=lambda r: (int(r['epoch']), r['logIndex']))


def dataset_rows(raw, wanted):
    # getClientDataSets(address) returns a dynamic array of static 13-word tuples.
    # Retain only the day's rails. No client metadata or unrelated datasets.
    offset, count, *body = words(raw)
    require(offset == 32 and len(body) == 13 * count, 'Warm Storage ABI changed')
    return [body[i:i+13] for i in range(0, len(body), 13)
            if wanted.intersection(body[i:i+3])]


def capture():
    for url in (FILFOX, GLIF):
        require(int(read(url, 'eth_chainId', []), 16) == 314, 'wrong network')
    heads = {}
    for epoch in (Q1, FIRST-1, FIRST, LAST, AS_OF):
        block = read(FILFOX, 'eth_getBlockByNumber', [hex(epoch), False])
        require(int(block['number'], 16) == epoch, 'wrong block')
        heads[str(epoch)] = block['hash']
    with ThreadPoolExecutor(max_workers=3) as pool:
        topics = [CREATED, SETTLED, ONE_TIME]
        primary = logs(FILFOX, PAY, topics, FIRST, LAST, 2880, pool)
        other = logs(GLIF, PAY, topics, FIRST, LAST, 360, pool)
        require(primary == other, 'Filfox and GLIF payment logs differ')
        new, old = rail_sources(primary)
        calls = dict(zip(map(str, old), pool.map(
            lambda n: call(PAY, '0x22e440b3%064x' % n, FIRST-1), old)))
        rails = rail_parties(new, calls)
        pairs = sorted({payer + '/' + operator for _, payer, _, operator in rails.values()})
        payers = sorted({payer for _, payer, _, op in rails.values() if op == WARM})

        def binding(pair):
            payer, operator = pair.split('/')
            data = '0x3b24ceaf' + payer[2:].zfill(64) + operator[2:].zfill(64)
            return call(SRA, data, AS_OF)

        def datasets(payer):
            raw = call(WARM, '0x967c6f21' + payer[2:].zfill(64), LAST)
            return dataset_rows(raw, set(rails))

        rates = logs(FILFOX, WARM, [RATE], FIRST, LAST, 2880, pool)
        registry = logs(FILFOX, SRA, [DECLARED, CANCELED, REASSIGNED, REMOVED, REPLACED],
                        Q1, AS_OF, 2880, pool)
        bindings = dict(zip(pairs, pool.map(binding, pairs)))
        clients = dict(zip(payers, pool.map(datasets, payers)))
        fpv = project_pages(pool.map(lambda a: read(INDEX.format(a, a+359)), range(FIRST, LAST+1, 360)))
    return dict(chain=314, blocks=heads, pay=primary, getRail=calls,
                registry=registry, bindingOf=bindings, clients=clients, rates=rates, fpv=fpv)
