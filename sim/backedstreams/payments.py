"""Q1 settlement projection. Keep integer amounts and replace identities with local ordinals."""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

from .schedule import ACTIVATION, sra_quarter_start

COLUMNS = ("transaction", "log_index", "payer_group", "epoch", "volume_micro", "fee_micro")
MICRO = 10**6


def project(rows: list[dict], through: int) -> list[tuple[int, ...]]:
    transactions, payers = {}, {}
    payments = {}
    for row in rows:
        epoch = int(row["epoch"])
        if row["quarter"]["q"] != 1 or not ACTIVATION <= epoch <= min(through, sra_quarter_start(1) - 1):
            continue
        if not row["filecoinPayContractWhitelisted"] or not row["tokenWhitelisted"]:
            raise ValueError("unexpected uncounted payment")
        if (row["tokenSymbol"], row["tokenDecimals"]) != ("axlUSDC", 6):
            raise ValueError("a different asset needs an explicit USD conversion")
        tx = transactions.setdefault(row["transactionHash"].lower(), len(transactions) + 1)
        payer = payers.setdefault(row["payer"].lower(), len(payers) + 1)
        key = tx, int(row["logIndex"])
        value = payer, epoch, int(row["totalAmountBaseUnits"]), int(row["networkFeeBaseUnits"])
        if payments.setdefault(key, value) != value:
            raise ValueError("inconsistent duplicate transaction/log pair")
    return [(*key, *value) for key, value in sorted(payments.items())]


def save(path: Path, rows: list[tuple[int, ...]]) -> None:
    with path.open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(COLUMNS)
        writer.writerows(rows)


def load(path: Path) -> list[tuple[int, ...]]:
    with path.open(newline="") as file:
        reader = csv.reader(file)
        if tuple(next(reader)) != COLUMNS:
            raise ValueError("invalid payment projection")
        return [tuple(map(int, row)) for row in reader]


def summarize(rows: list[tuple[int, ...]], through: int) -> dict:
    seen = set()
    amounts = Counter()
    fees = 0
    for tx, log, payer, epoch, amount, fee in rows:
        if (tx, log) in seen or not ACTIVATION <= epoch <= min(through, sra_quarter_start(1) - 1):
            raise ValueError("duplicate or out-of-window Q1 receipt")
        seen.add((tx, log))
        amounts[payer] += amount
        fees += fee
    total = sum(amounts.values())
    return {
        "settlements": len(seen),
        "payers": len(amounts),
        "largest_payer_share": max(amounts.values()) / total,
        "settlement_micro": total,
        "network_fee_micro": fees,
        "last_payment_epoch": max(row[3] for row in rows),
    }
