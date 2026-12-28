"""Take a fresh, read-only snapshot of the numbers the model is calibrated on.

    python calibration/refresh.py            # writes calibration/mainnet_snapshot.json

Sources, all public and without a key: a Filecoin node (f02 state), the reference volume
indexer run for FIP-0118, and CoinGecko for the FIL price.
"""

from __future__ import annotations

import base64
import json
import pathlib
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from backedstreams.payments import MICRO, project, save, summarize

NODE = "https://api.node.glif.io/rpc/v1"
INDEXER = "https://fpvindexer.fidl.tech"
PRICE = "https://api.coingecko.com/api/v3/simple/price?ids=filecoin&vs_currencies=usd"
OUT = pathlib.Path(__file__).with_name("mainnet_snapshot.json")


def fetch(url: str, body: dict | None = None):
    data = json.dumps(body).encode() if body else None
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.loads(response.read())


def rpc(method: str, params: list):
    reply = fetch(NODE, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if reply.get("error"):
        raise RuntimeError(reply["error"])
    return reply["result"]


def cbor(data: bytes, i: int = 0):
    """Enough CBOR for the streams block: integers, byte strings, arrays and null."""
    kind, info = data[i] >> 5, data[i] & 31
    i += 1
    if info < 24:
        n = info
    elif info <= 27:
        width = 1 << (info - 24)
        n = int.from_bytes(data[i : i + width], "big")
        i += width
    if kind == 0:
        return n, i
    if kind == 1:
        return -1 - n, i
    if kind == 2:
        return data[i : i + n].hex(), i + n
    if kind == 4:
        items = []
        for _ in range(n):
            item, i = cbor(data, i)
            items.append(item)
        return items, i
    if kind == 7 and info == 22:
        return None, i
    raise ValueError(f"unexpected CBOR type {kind}/{info}")


def state_at(height: int) -> dict:
    tipset = rpc("Filecoin.ChainGetTipSetByHeight", [height, None])
    state = rpc("Filecoin.StateReadState", ["f02", tipset["Cids"]])["State"]
    return {
        "height": tipset["Height"],
        "this_epoch_reward": state["ThisEpochReward"],
        "total_minted_reward": state["TotalMintedReward"],
        "total_explicit_minted": state["TotalExplicitMinted"],
        "total_burn_minted": state["TotalBurnMinted"],
        "streams_root": state["StreamsRoot"]["/"],
    }


def main() -> None:
    head = rpc("Filecoin.ChainHead", [])["Height"] - 10
    late, early = state_at(head), state_at(head - 2_400)
    block = cbor(base64.b64decode(rpc("Filecoin.ChainReadObj", [{"/": late["streams_root"]}])))[0]
    streams = [
        {"id": s[0], "weight": dict(zip(("v_start", "slope", "t_start", "floor", "cap"), s[1])), "explicit": s[2] is not None}
        for s in block[0]
    ]
    volume = fetch(f"{INDEXER}/volume/1")
    rows, page = [], 1
    while True:
        reply = fetch(f"{INDEXER}/payments?limit=100&page={page}&countsTowardsVolume=true")
        rows += reply["data"]
        if page >= int(reply["pagination"]["pagesCount"]):
            break
        page += 1
        time.sleep(0.3)
    receipts = project(rows, head)
    totals = summarize(receipts, head)
    if totals["settlement_micro"] * 10**12 != int(volume["volumeAttoUsd"]):
        raise ValueError("Q1 counted receipts disagree with indexer headline, retry a coherent snapshot")
    snapshot = {
        "taken_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "f02": {"late": late, "early": early, "streams": streams, "tombstones": len(block[1]), "queue": len(block[2])},
        "fil_usd": fetch(PRICE)["filecoin"]["usd"],
        "filecoin_pay_q1_to_date": {
            "volume_usd": volume["volumeUsd"],
            "settlements": totals["settlements"],
            "network_fees_usd": totals["network_fee_micro"] / MICRO,
            "payers": totals["payers"],
            "largest_payer_share": totals["largest_payer_share"],
        },
    }
    save(OUT.with_name("q1_counted.csv"), receipts)
    OUT.write_text(json.dumps(snapshot, indent=2) + "\n")
    print(json.dumps(snapshot, indent=2))


if __name__ == "__main__":
    main()
