"""Offline data integrity, independent model parity and browser checks."""

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unittest
from decimal import Decimal as D, getcontext
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = ROOT / "sim" / "results"
getcontext().prec = 60


def run(*args, **kwargs):
    return subprocess.run(args, cwd=HERE, text=True, capture_output=True, check=True, **kwargs).stdout


def read_csv(name):
    with (RESULTS / f"{name}.csv").open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def read_json(name):
    return json.loads((RESULTS / f"{name}.json").read_text())


def js_safe(value):
    if isinstance(value, dict):
        return {k: js_safe(v) for k, v in value.items()}
    if isinstance(value, list):
        return [js_safe(v) for v in value]
    return str(value) if isinstance(value, int) and abs(value) >= 2**53 else value


def interval(k, n, confidence):
    """Invert the binomial CDF, using math.comb and a separate tail for each endpoint."""
    alpha = (1 - confidence) / 2

    def inverse(count, probability):
        lo, hi = 0, 1
        for _ in range(55):
            p = (lo + hi) / 2
            cdf = math.fsum(math.comb(n, x) * p**x * (1 - p)**(n - x) for x in range(count + 1))
            if cdf > probability:
                lo = p
            else:
                hi = p
        return (lo + hi) / 2

    return (inverse(k - 1, 1 - alpha) if k else 0, inverse(k, alpha) if k < n else 1)


NODE_CHECK = r"""
const fs = require("node:fs");
const crypto = require("node:crypto");
require("./data.js");
const m = require("./app.js");
const hash = s => crypto.createHash("sha256").update(s).digest("hex");
const csv = Object.entries(m.sources).filter(([, s]) => s.rows);
const snapshot = {
  digest: hash(globalThis.BACKED_STREAMS_JSON),
  csv: Object.fromEntries(csv.map(([name]) => [name, hash(m.csvText(m.tables[name.slice(0, -4)]))])),
  lifetime: m.tables.funded_lifetime.flatMap(r => m.capacity.qualification_periods.map(
    q => m.lifetime(+r.launch_check, r.scenario, q))),
  room: Array.from({length: m.maxShare + 1}, (_, i) => m.headroom(i)),
  apr: m.operator.apr.map(m.economics),
  prices: m.operator.price_micro_usd.flatMap(p => [m.priceStress(p, false), m.priceStress(p, true)]),
  trials: Array.from({length: m.pilot.illustrative_trials + 1}, (_, k) => m.interval(k)),
  examples: m.tables.blind_test.map(row => m.interval(+row.count, +row.trials)),
  invalidIntervalErrors: [[-1, 60], [61, 60], [1.5, 60], [0, 0]].map(([k, n]) => {
    try { m.interval(k, n); return false; } catch (e) { return e instanceof RangeError; }
  })
};
process.stdout.write(JSON.stringify(snapshot));
"""


class ExplorerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("node"):
            raise RuntimeError("Node.js is required for the JavaScript parity checks")
        for script in ("app.js", "data.js", "test_browser.cjs"):
            run("node", "--check", script)
        cls.data = json.loads((HERE / "data.json").read_text())
        cls.params = read_json("parameters")
        cls.js = json.loads(run("node", "-e", NODE_CHECK))

    def near(self, a, b):
        self.assertLess(abs(float(a) - float(b)), 1e-6, (a, b))

    def test_deterministic_build_and_provenance(self):
        # Generate both assets in memory twice. A stale checked-in bundle must fail.
        check = (sys.executable, "-B", "build_data.py", "--check")
        self.assertEqual(run(*check), run(*check))
        self.assertEqual(self.js["digest"], hashlib.sha256((HERE / "data.json").read_bytes()).hexdigest())
        paths = sorted(p for p in RESULTS.iterdir() if p.suffix in {".csv", ".json"})
        self.assertEqual(set(self.data["tables"]), {p.stem for p in paths})
        for path in paths:
            want = read_csv(path.stem) if path.suffix == ".csv" else js_safe(read_json(path.stem))
            self.assertEqual(self.data["tables"][path.stem], want, path.name)
        for name, source in self.data["sources"].items():
            digest = hashlib.sha256((ROOT / source["path"]).read_bytes()).hexdigest()
            self.assertEqual(source["sha256"], digest, name)
            if "rows" in source:
                self.assertEqual(self.js["csv"][name], digest, name)
        v = self.data["verification"]
        self.assertEqual(v["layout_revision"], read_json("wire_conformance")["solstice_revision"])
        for key, expected in {
            "python": 124, "outputs": 16, "foundry": 467, "foundry_calls": 128000,
            "foundry_bytes": 22695, "solc_warnings": 0, "halmos": 10, "registry": 37,
            "registry_calls": 32768, "registry_properties": 10, "registry_reverts": 0,
            "registry_bytes": 20617, "vectors": 64, "theorems": 16, "mutants": 34,
            "open_findings": 0, "closed_findings": 4,
        }.items():
            self.assertEqual(v[key], expected, key)
        self.assertGreaterEqual(v["obligations"], 14400)
        self.assertIn("sim/proofs/RESULTS.md", self.data["sources"])

    def test_all_launch_paths_and_holds(self):
        capacity, clock = self.params["capacity"], self.params["calendar"]
        rows = read_csv("funded_lifetime")
        periods = capacity["qualification_periods"]
        self.assertEqual(len(self.js["lifetime"]), len(rows) * len(periods))
        for i, record in enumerate(self.js["lifetime"]):
            row = rows[i // len(periods)]
            q = periods[i % len(periods)]
            self.assertEqual(record["row"], row)
            self.assertEqual(record["quarters"], q)
            bars = [row[f"period_{j + 1}_fil"] for j in range(capacity["periods"])]
            self.assertEqual(record["bars"], bars)
            self.assertEqual(sum(map(D, bars)), D(row["total_capacity_fil"]))
            self.assertEqual(record["funded"], sum(D(v) > 0 for v in bars))
            self.near(record["after"], sum(map(D, bars[q:])))
            self.near(record["pool"], row[f"pool_after_promotion_{q}q_fil"])
            self.near(record["position"], row[f"promoted_10pct_{q}q_fil"])
            self.assertEqual(record["periods"], int(row[f"positive_promoted_periods_{q}q"]))
            self.assertEqual(record["qualified"], row[f"qualified_epoch_{q}q"])
            self.assertEqual(record["promoted"], row[f"first_promoted_epoch_{q}q"])
            self.near(record["duringHold"] + record["pool"], record["after"])
            self.assertGreaterEqual(record["duringHold"], 0)
            self.assertLessEqual(record["duringHold"], float(bars[q]))
            if record["promoted"]:
                self.assertEqual(int(record["promoted"]) - int(record["qualified"]), clock["hold"])
            else:
                self.assertEqual(record["pool"], 0)

    def test_headroom_and_every_residual_share(self):
        rows = read_csv("room")
        window = self.data["study"]["room_window"]

        def mean(policy):
            cells = [D(row["mean"]) for row in rows if row["gates"] == "every gate passes"
                     and row["policy"] == policy and window["start"] <= int(row["quarter"]) <= window["end"]]
            self.assertEqual(len(cells), window["end"] - window["start"] + 1)
            return sum(cells) / len(cells)

        default = D(self.params["capacity"]["rho_bps"]) / 10000
        gross, reserve = mean("ride"), mean("reserve")
        ref = next(row for row in read_csv("attacks") if row["rule"] == "Backed streams")
        self.assertEqual(len(self.js["room"]), int(default * 100) + 1)
        residual = D(ref["budget_fil"]) / default
        for i, row in enumerate(self.js["room"]):
            fraction = D(i) / 100
            honest = D(ref["honest_under_attack_fil"]) * fraction / default
            diverted = honest + D(ref["taken_fil"]) * fraction / default
            self.near(row["gross"], gross)
            self.near(row["reserve"], reserve)
            self.near(row["available"], gross * fraction)
            self.near(row["budget"], residual * fraction)
            self.near(row["honest"], honest)
            self.near(row["diverted"], diverted)
            self.near(row["unused"], D(ref["burned_fil"]) * fraction / default)
            self.near(row["outside"], residual * (1 - fraction))
            self.near(row["burned"], residual - diverted)
            self.near(row["burned"] + row["diverted"], residual)

    def test_operator_cash_flows(self):
        cases = [row for row in read_csv("operator_economics") if row["case"] == "one_grant"]
        self.assertEqual(len(self.js["apr"]), len(cases))
        rules = self.params["registry"]
        k = D(10000) / rules["payout_per_collateral_bps"]
        upfront = D(rules["upfront_bps"]) / 10000
        delay = rules["delay_quarters"]
        for js, case in zip(self.js["apr"], cases):
            r = D(case["quarter_rate"])
            support = upfront / (1 + r) + (1 - upfront) / (1 + r)**(1 + delay)
            self.near(js["rate"], r)
            self.near(js["principal"], k)
            self.near(js["steady"], 1 - r * (k + delay * (1 - upfront)))
            self.near(js["npv"], support + k / (1 + r)**(1 + delay) - k)
            self.near(js["delayed"], support + k / (1 + r)**(2 + delay) - k)
            for key, column in [("steady", "steady_support_fil"), ("npv", "npv_fil"),
                                ("delayed", "npv_plus_1q_fil"), ("principal", "principal_fil")]:
                self.near(js[key], case[column])

    def test_all_price_stresses(self):
        rows = read_csv("operator_economics")
        config, rules = self.params["operator"], self.params["registry"]
        self.assertEqual(len(self.js["prices"]), len(config["price_micro_usd"]) * 2)
        for i, js in enumerate(self.js["prices"]):
            price = D(config["price_micro_usd"][i // 2]) / 10**6
            release = price * (1 - D(str(config["drop_after_upfront"])) * (i % 2))
            posted = D(config["principal_fil"])
            grant = min(D(config["settled_usd"]) * rules["match_bps"] / price,
                        posted * rules["payout_per_collateral_bps"],
                        D(config["pool_fil"]) * rules["stream_cap_bps"]) / 10000
            upfront = D(rules["upfront_bps"]) / 10000
            realized = grant * (price * upfront + release * (1 - upfront))
            self.near(js["grant"], grant)
            self.near(js["price"], price)
            self.near(js["releasePrice"], release)
            self.near(js["gross"], grant * price)
            self.near(js["realized"], realized)
            self.near(js["principal"], posted * price)
            self.near(js["refund"], posted * release)
            matched = [r for r in rows if r["price_at_setting_usd"] and
                       D(r["price_at_setting_usd"]) == price and D(r["price_at_release_usd"]) == release]
            self.assertEqual(js["recorded"], bool(matched))
            for row in matched:
                for field, key in [("realized_usd", "realized"), ("gross_usd", "gross"),
                                   ("principal_at_setting_usd", "principal"), ("principal_at_release_usd", "refund")]:
                    self.near(round(js[key], 2), row[field])

    def test_exact_intervals_and_decision_boundary(self):
        config = self.params["pilot"]
        n = config["illustrative_trials"]
        confidence = self.data["study"]["confidence_pct"] / 100
        self.assertEqual(len(self.js["trials"]), n + 1)
        for k, js in enumerate(self.js["trials"]):
            low, high = interval(k, n, confidence)
            self.near(js["low"], low)
            self.near(js["high"], high)
            self.near(js["rate"], k / n)
            self.assertEqual(js["clears"], low >= config["candidate_lower_bound"])
        rows = read_csv("blind_test")
        for row, js in zip(rows, self.js["examples"]):
            self.near(js["low"], row["low"])
            self.near(js["high"], row["high"])
        first = next(i for i, result in enumerate(self.js["trials"]) if result["clears"])
        self.assertEqual(first, int(rows[0]["first_clearing_count"]))
        p = config["illustrative_true_rate"]
        self.near(sum(math.comb(n, i) * p**i * (1 - p)**(n - i) for i in range(first, n + 1)),
                  rows[0]["power_at_true_25pct"])
        self.assertTrue(all(self.js["invalidIntervalErrors"]))

    def test_offline_and_editorial_constraints(self):
        forbidden = re.compile(
            r"\u2014|\b(?:delv(?:[e][ds]?|ing)|leverag(?:[e][ds]?|ing)|utiliz(?:[e][ds]?|ing)|"
            r"harnes[s](?:e[ds]|ing)?|foste[r](?:ed|ing|s)?|holisti[c](?:ally)?|seamles[s](?:ly)?)\b",
            re.I,
        )
        for path in HERE.iterdir():
            if path.is_file() and path.suffix in {".html", ".js", ".cjs", ".json", ".css", ".md", ".py", ".txt"}:
                self.assertIsNone(forbidden.search(path.read_text()), path.name)
        for name in ["app.js", "styles.css", "index.html", "data.js"]:
            self.assertNotRegex((HERE / name).read_text(), r"(?:https?|wss?)://(?!www\.w3\.org/2000/svg)")
        self.assertIn("connect-src 'none'", (HERE / "index.html").read_text())

    def test_browser(self):
        # Keep browser profiles, downloads and Playwright scratch inside the explorer.
        with TemporaryDirectory(prefix=".browser-", dir=HERE) as scratch:
            env = dict(os.environ, TMPDIR=scratch, TMP=scratch, TEMP=scratch)
            result = subprocess.run(["node", "test_browser.cjs", scratch], cwd=HERE,
                                    env=env, text=True, capture_output=True)
            if result.returncode == 77 and not os.getenv("REQUIRE_BROWSER"):
                self.skipTest(result.stderr.strip())
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            print(result.stdout.strip())


if __name__ == "__main__":
    unittest.main(verbosity=2)
