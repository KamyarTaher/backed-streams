"""Turn read-only simulation outputs and local verification reports into static assets."""

import argparse
import csv
import hashlib
import io
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = ROOT / "sim" / "results"


def integer(value):
    # JS would silently round some actor fields if they were JSON numbers.
    n = int(value)
    return n if abs(n) < 2**53 else value


def extract(text, pattern):
    matches = re.findall(pattern, text, re.DOTALL)
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one match for {pattern!r}, got {len(matches)}")
    return matches[0]


def evidence(summary, registry, proofs, revision):
    def number(text):
        return int(text.replace(",", ""))

    def size(log, name):
        return number(extract(log, rf"\| {name} +\| ([\d,]+) +\|"))

    def total(log):
        passed, expected = extract(log, r": (\d+) tests passed, 0 failed, 0 skipped \((\d+) total tests\)")
        if passed != expected:
            raise ValueError("Incomplete Foundry run")
        return int(passed)

    ran = re.findall(r"^Ran (\d+) tests? for ", registry, re.MULTILINE)
    suites = re.findall(r"Suite result: ok\. (\d+) passed; 0 failed; 0 skipped", registry)
    properties = re.findall(r"^\[PASS\] (invariant_\w+)", registry, re.MULTILINE)
    if not suites or suites != ran or total(registry) != sum(map(int, suites)):
        raise ValueError("Incomplete registry run")
    if len(set(properties)) != 10 or "invariant_AtMostOneProposalAndInstallPerQuarter" not in properties:
        raise ValueError("Missing post-fix registry invariant")
    if not all("[PASS] " + name in registry for name in (
        "test_F2SecondProposalInSameQuarterCannotRefillGrant",
        "test_ZeroCapacityVestsEscrowAndFreesExitAndIdleSlots",
        "test_EarlyCollectBeforeNextQuarterBindStillHoldsEscrowTwoFullQuarters",
    )):
        raise ValueError("Missing quarterly ceiling, escrow alignment, or wind-down test")
    if extract(summary, r"Solstice ([0-9a-f]{40})") != revision:
        raise ValueError("Solstice layout revision differs from simulation")
    for required in ("storage layout snapshot is up to date", "storage layout is upgrade-safe relative to base",
                     "CI fuzz runs, invariant runs, invariant depth (256, 256, 500)"):
        if required not in summary:
            raise ValueError("Missing check: " + required)
    halmos = int(extract(summary, r"Symbolic test result: (\d+) passed; 0 failed;"))
    if halmos != len(set(re.findall(r"\[PASS\] (check_\w+)", summary))):
        raise ValueError("Missing symbolic checks")
    proved, expected, obligations, paths = extract(
        proofs, r"(\d+) of (\d+) theorems proved: ([\d,]+) obligations on ([\d,]+) paths")
    broken = int(extract(proofs, r"(\d+) broken versions, each caught"))
    findings = re.findall(r"^\| (\w+) \| F(\d+)\.", proofs, re.MULTILINE)
    rows = re.findall(r"^\| T(\d+) \| [^|]+ \| [^|]+ \| ([\d,]+) \| ([\d,]+) \| (\d+) \|", proofs, re.MULTILINE)
    if (proved != expected or len(rows) != int(proved) or
            [int(row[0]) for row in rows] != list(range(1, 17)) or
            [sum(number(row[i]) for row in rows) for i in (1, 2, 3)] != [number(obligations), number(paths), broken] or
            broken != 34 or "4 of 4 checks passed. 0 findings open." not in proofs or
            findings != [("closed", str(i)) for i in range(1, 5)]):
        raise ValueError("Incomplete proof report or unresolved finding")
    subjects = re.findall(r"^\| `([^`]+)` \| `([0-9a-f]{16})` \|", proofs, re.MULTILINE)
    if len(subjects) != 7 or any(not digest(ROOT / "sim" / name).startswith(prefix) for name, prefix in subjects):
        raise ValueError("Proof subjects differ from the checked sources")
    vectors = (ROOT / "sim/solidity/EnvelopeVectors.sol").read_text(encoding="utf-8")
    count = int(extract(vectors, r"new Vector\[\]\((\d+)\)"))
    if list(map(int, re.findall(r"v\[(\d+)\] = Vector\(", vectors))) != list(range(count)):
        raise ValueError("Incomplete envelope vectors")
    outputs = int(extract(
        summary, r"(\d+) deterministic data/report files in results/ and solidity/EnvelopeVectors\.sol match byte for byte"
    ))
    deterministic = [p for p in RESULTS.iterdir() if p.is_file() and p.suffix in {".csv", ".json", ".md"}]
    png_headers = {p.name: p.read_bytes()[:24] for p in RESULTS.glob("*.png") if p.is_file()}
    if outputs != len(deterministic):
        raise ValueError("Mismatch in the number of deterministic regenerated files")
    if len(png_headers) != 5 or any(
        len(h) < 24 or h[:8] != b"\x89PNG\r\n\x1a\n"
        or int.from_bytes(h[16:20], "big") <= 0 or int.from_bytes(h[20:24], "big") <= 0
        for h in png_headers.values()
    ):
        raise ValueError("Missing or invalid PNG charts")
    return {
        "python": int(extract(summary, r"(\d+) passed in [\d.]+s")),
        "outputs": outputs,
        "foundry": total(summary),
        "foundry_calls": int(extract(summary, r"SRAInvariantTest invariants \(runs: 256, calls: (\d+)")),
        "foundry_bytes": size(summary, "StreamWeightActor"),
        "solc_warnings": int(extract(summary, r"Solc warnings: (\d+)")),
        "halmos": halmos,
        "registry": total(registry),
        "registry_calls": int(extract(registry, r"calls: (\d+), reverts: 0")),
        "registry_properties": len(properties),
        "registry_bytes": size(registry, "BackedStreamsRegistry"),
        "registry_reverts": 0,
        "theorems": int(proved),
        "obligations": number(obligations),
        "paths": number(paths),
        "mutants": broken,
        "closed_findings": len(findings),
        "open_findings": sum(state != "closed" for state, _ in findings),
        "vectors": count,
        "layout_revision": revision,
    }


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pinned_files():
    sim = ROOT / "sim"
    patterns = (
        "results/*.csv", "results/*.json", "results/*.md",
        "calibration/mainnet_snapshot.json", "calibration/q1_counted.csv",
        "backedstreams/*.py", "tests/*.py", "pyproject.toml", "proofs/*.py", "proofs/requirements.txt",
        "proofs/run_proofs.sh", "proofs/foundry/**/*.sol", "proofs/foundry/foundry.toml",
        "solidity/*.sol", "solidity/*.patch", "solidity/run.sh", "solidity/registry/foundry.toml",
        "solidity/registry/src/**/*.sol", "solidity/registry/test/**/*.sol",
    )
    return sorted(p for pattern in patterns for p in sim.glob(pattern) if p.is_file())


def input_digest():
    records = [f"{digest(p)}  {p.relative_to(ROOT).as_posix()}\n" for p in pinned_files()]
    return hashlib.sha256("".join(records).encode()).hexdigest()


def bundle():
    summary = (HERE / "local-verification.txt").read_text(encoding="utf-8")
    if extract(summary, r"Input set SHA-256: ([0-9a-f]{64})") != input_digest():
        raise ValueError("Source or output drift. Rerun verification before replacing the run record.")
    registry = (HERE / "registry-foundry.txt").read_text(encoding="utf-8")
    proof_path = ROOT / "sim/proofs/RESULTS.md"
    proofs = proof_path.read_text(encoding="utf-8")
    sources, tables = {}, {}
    for path in [*pinned_files(), proof_path, HERE / "local-verification.txt", HERE / "registry-foundry.txt"]:
        relative = path.relative_to(ROOT).as_posix()
        key = path.name if path.parent in (RESULTS, HERE) else relative
        meta = {"path": relative, "sha256": digest(path)}
        sources[key] = meta
        if path.parent != RESULTS:
            continue
        if path.suffix == ".csv":
            text = path.read_bytes().decode("utf-8")
            rows = list(csv.DictReader(io.StringIO(text, newline="")))
            if not rows or any(None in row or None in row.values() for row in rows):
                raise ValueError(f"Malformed or empty table {path.name}")
            tables[path.stem] = rows
            meta["rows"] = len(rows)
        elif path.suffix == ".json":
            tables[path.stem] = json.loads(path.read_text(encoding="utf-8"), parse_int=integer)

    params = tables["parameters"]
    if params["solstice_revision"] != tables["wire_conformance"]["solstice_revision"]:
        raise ValueError("Wire fixture and model revisions differ")
    if params["snapshot_utc"] != tables["live"]["taken_at"]:
        raise ValueError("Inconsistent snapshot times")
    capacity = params["capacity"]
    expected = {(str(q), gate) for q in capacity["launch_checks"] for gate in capacity["misses"]}
    actual = [(row["launch_check"], row["scenario"]) for row in tables["funded_lifetime"]]
    if set(actual) != expected or len(actual) != len(expected):
        raise ValueError("Incomplete or duplicate launch scenarios")

    results = (RESULTS / "RESULTS.md").read_text(encoding="utf-8")
    samples, start, end = map(int, extract(
        results, r"sampled (\d+) times per measured quarter from Q(\d+) through Q(\d+)"))
    return {
        "sources": sources,
        "tables": tables,
        "study": {
            "request": int(extract(summary, r"Filecoin RFP (\d+)")),
            "room_window": {"samples": samples, "start": start, "end": end},
            "confidence_pct": int(extract(params["pilot"]["interval"], r"two-sided (\d+)%")),
            "quarters_per_year": int(extract(params["operator"]["quarterly_discount"], r"APR / (\d+)")),
        },
        "verification": evidence(summary, registry, proofs, params["solstice_revision"]),
    }


def outputs():
    raw = json.dumps(bundle(), ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    # Keep the exact downloadable bytes available even under file:// with fetch disabled.
    script = "globalThis.BACKED_STREAMS_JSON = " + json.dumps(raw) + ";\n"
    return {"data.json": raw.encode("utf-8"), "data.js": script.encode("utf-8")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare outputs without writing")
    args = parser.parse_args()
    for name, content in outputs().items():
        path = HERE / name
        if args.check:
            if not path.exists() or path.read_bytes() != content:
                raise SystemExit(f"{name} is stale. Run python3 build_data.py")
        else:
            path.write_bytes(content)
        print(hashlib.sha256(content).hexdigest(), name)


if __name__ == "__main__":
    main()
