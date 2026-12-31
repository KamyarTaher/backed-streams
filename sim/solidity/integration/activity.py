"""Build four mock reporting periods from disjoint amounts in the partial Q1 projection."""

import json
from pathlib import Path

from backedstreams.f02 import DENOM
from backedstreams.payments import load, summarize
from backedstreams.registry import FIL, Registry
from backedstreams.schedule import solstice_ledger

CALIBRATION = Path(__file__).resolve().parents[2] / "calibration"


def main() -> None:
    snapshot = json.loads((CALIBRATION / "mainnet_snapshot.json").read_text())
    rows = load(CALIBRATION / "q1_counted.csv")
    totals = summarize(rows, snapshot["f02"]["late"]["height"])
    if (totals["settlements"], totals["settlement_micro"]) != (514, 103_341_786_519):
        raise ValueError("unexpected partial Q1 projection")

    # Only the amounts carry over. Round-robin the positive axlUSDC amounts of
    # payer group 2 at par. No actual payer, SRA binding or Q1 eligibility is inferred.
    amounts = [
        amount
        for _, amount in sorted(
            (epoch, amount)
            for _, _, payer, epoch, amount, _ in rows
            if payer == 2 and amount > 0
        )
    ]
    volumes = [sum(amounts[i::4]) for i in range(4)]

    # The Python grants and minimum are assertions only. The Solidity
    # registry computes its own grants from the four volumes.
    model = Registry(solstice_ledger())
    vault = model.open(1, 5, 60_000 * FIL)
    # The 25% limit is slack under both forecasts, so their grant amounts
    # agree. Only the denominator for qualification changes.
    pool = 80_000 * FIL
    grants, history = [], []
    for q, volume in enumerate(volumes, 6):
        model.bind({vault: volume}, quarter=q)
        grant = model.grants(pool, 441_021)[vault]
        grants.append(grant)
        history.append({vault: grant * DENOM // pool})
    [(_, theta)] = model.promotion_order(history, active={})
    print(json.dumps({"volumes": volumes, "grants": grants, "theta": theta}))


if __name__ == "__main__":
    main()
