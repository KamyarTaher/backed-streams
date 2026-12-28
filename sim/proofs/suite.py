"""Runs every theorem and every check, each in a process of its own, and fails if a single one does.

python -m proofs               the whole suite
python -m proofs T4 T13        only these, for work in progress: never a full run
python -m proofs --write       the whole suite, then writes RESULTS.md
"""

from __future__ import annotations

import hashlib
import multiprocessing
import multiprocessing.connection
import os
import pathlib
import platform
import shutil
import subprocess
import threading
import time

import z3

from . import collateral, envelope, evm, registry, selfcheck, solidity, veto  # noqa: F401 - registers the theorems
from .engine import THEOREMS, Proof

HERE = pathlib.Path(__file__).resolve().parent
EXPECTED = range(1, 17)
LONGEST_FIRST = [15, 9, 13, 11, 10, 14, 6, 1, 2, 3]
CHECKS = {**selfcheck.CHECKS, **evm.CHECKS}
SOURCES = [
    "backedstreams/f02.py", "backedstreams/swa.py", "backedstreams/registry.py", "backedstreams/schedule.py",
    "backedstreams/theory.py", "backedstreams/rules.py", "solidity/OpenStreams.sol",
]  # fmt: skip


def prove(number: int) -> Proof | str:
    title, code, function = THEOREMS[number]
    proof = Proof(number, title, code)
    try:
        function(proof)
    except Exception as error:  # noqa: BLE001 - anything that goes wrong is a theorem not proved
        return f"{type(error).__name__}: {error}"
    if not proof.obligations or not proof.caught:
        return "it proved nothing, or was never shown to fail"
    return proof


def check(name: str) -> tuple[bool, str]:
    try:
        return True, CHECKS[name]()
    except Exception as error:  # noqa: BLE001
        return False, f"{type(error).__name__}: {error}"


def work(job: int | str, answer) -> None:
    """One theorem or check, in a process of its own that does not outlive the run."""
    runner = multiprocessing.parent_process()

    def watch() -> None:
        runner.join()
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()
    answer.send(prove(job) if isinstance(job, int) else check(job))


def in_parallel(jobs: list, workers: int):
    """Each job with its result, as they finish. A process that dies without an answer is a failure. A
    fresh process for each job also means the solver starts from the same state every time."""
    spawn, waiting, running = multiprocessing.get_context("spawn"), list(jobs), {}
    while waiting or running:
        while waiting and len(running) < workers:
            job = waiting.pop(0)
            ours, theirs = spawn.Pipe(duplex=False)
            process = spawn.Process(target=work, args=(job, theirs), daemon=True)
            process.start()
            theirs.close()
            running[ours] = process, job
        for ours in multiprocessing.connection.wait(list(running)):
            process, job = running.pop(ours)
            try:
                result = ours.recv()
            except EOFError:
                process.join()
                died = f"its process died with exit code {process.exitcode}"
                result = died if isinstance(job, int) else (False, died)
            process.join()
            yield job, result


def version(*command: str) -> str:
    if shutil.which(command[0]) is None:
        return "not installed"
    return subprocess.run(command, capture_output=True, text=True).stdout.splitlines()[0]


def fingerprints() -> dict[str, str]:
    return {name: hashlib.sha256((HERE.parent / name).read_bytes()).hexdigest() for name in SOURCES}


def run(numbers: list[int], checks: list[str], workers: int) -> tuple[dict, dict]:
    proofs, passed = {}, {}
    order = sorted(numbers, key=lambda n: LONGEST_FIRST.index(n) if n in LONGEST_FIRST else 99)
    for job, result in in_parallel([*order[:2], *checks, *order[2:]], workers):
        if not isinstance(job, int):
            passed[job] = ok, said = result
            print(f"     {'passed' if ok else 'FAILED'}  {job}: {said}", flush=True)
            continue
        proofs[job] = result
        if isinstance(result, str):
            print(f"T{job:<3} NOT PROVED  {THEOREMS[job][0]}\n     {result}", flush=True)
        else:
            print(
                f"T{job:<3} proved  {result.obligations:>6,} obligations  {result.seconds:5.1f} s  {result.title}", flush=True
            )
    return dict(sorted(proofs.items())), passed


def summary(proofs: dict[int, Proof], passed: dict, spent: float) -> list[str]:
    done = [p for p in proofs.values() if isinstance(p, Proof)]
    obligations, on_paths = sum(p.obligations for p in done), sum(p.paths for p in done)
    caught = sum(len(p.caught) for p in done)
    still_open = [f for p in done for f in p.findings if f[1] == "open"]
    return [
        f"{len(done)} of {len(proofs)} theorems proved: {obligations:,} obligations on {on_paths:,} paths, "
        f"{sum(p.seconds for p in done):.0f} s in the solver.",
        f"{caught} broken versions, each caught with an input that breaks the code when replayed.",
        f"{sum(ok for ok, _ in passed.values())} of {len(passed)} checks passed. {len(still_open)} findings open. "
        f"{spent:.0f} s in all.",
    ]


def details(proofs: dict[int, Proof]) -> list[str]:
    done = [p for p in proofs.values() if isinstance(p, Proof)]
    lines = ["", "Broken versions caught"]
    lines += [f"  T{p.number:<3} {name}: {how}" for p in done for name, how in p.caught]
    lines += ["", "Worked out along the way"] + [f"  T{p.number:<3} {name}: {note}" for p in done for name, note in p.notes]
    lines += ["", "Findings"] + [f"  {state:6} {name}: {shown}" for p in done for name, state, shown in p.findings]
    return lines


def report(proofs: dict[int, Proof], passed: dict, versions: str, totals: list[str]) -> str:
    done = list(proofs.values())
    where = {p.number: ", ".join(f"`{c.strip()}`" for c in p.code.split(",")) for p in done}
    rows = "\n".join(
        f"| T{p.number} | {p.title} | {where[p.number]} | {p.obligations:,} | {p.paths:,} "
        f"| {len(p.caught)} | {p.seconds:.1f} s |" for p in done)  # fmt: skip
    broken = "\n".join(f"| T{p.number} | {name} | {how} |" for p in done for name, how in p.caught)
    notes = "\n".join(f"| T{p.number} | {name} | {note} |" for p in done for name, note in p.notes)
    found = "\n".join(f"| {state} | {name} | {shown} |" for p in done for name, state, shown in p.findings)
    checks = "\n".join(f"| {name} | {said} |" for name, (_, said) in passed.items())
    files = "\n".join(f"| `{name}` | `{digest[:16]}` |" for name, digest in fingerprints().items())
    return f"""# Results of the proof suite

Written by `bash proofs/run_proofs.sh --write`. {versions}.

{chr(10).join("- " + line for line in totals)}

An obligation is one question to the solver, answered "unsat": no input breaks the claim. Solver time is CPU time.

| | Theorem | Code it runs on | Obligations | Paths | Broken versions caught | Solver |
|---|---|---|---|---|---|---|
{rows}

## Broken versions

One word of the code or of the claim is changed. The proof has to fail, and the input the solver finds has to break the
changed code when it is replayed.

| | What was broken | What the counterexample does |
|---|---|---|
{broken}

## Findings

| State | Finding | On the code as it stands |
|---|---|---|
{found}

## Worked out along the way

| | | |
|---|---|---|
{notes}

## Checks next to the proofs

| Check | Result |
|---|---|
{checks}

## The files these results are about

| File | SHA-256, first 16 digits |
|---|---|
{files}
"""


def main(arguments: list[str]) -> int:
    wanted = [int(a[1:]) for a in arguments if a[:1] == "T" and a[1:].isdigit()]
    unknown = [a for a in arguments if a != "--write" and a[1:] not in map(str, wanted)]
    if unknown or set(wanted) - set(THEOREMS) or (wanted and "--write" in arguments):
        print(__doc__)
        return 2
    if set(THEOREMS) != set(EXPECTED):
        print(f"expected theorems {list(EXPECTED)}, found {sorted(THEOREMS)}")
        return 1
    workers = int(os.environ.get("JOBS", 0)) or max(2, min(6, (os.cpu_count() or 2) // 2))
    versions = (f"Python {platform.python_version()}, Z3 {z3.get_version_string()}, "
                f"{version('forge', '--version').replace(' Version:', '')}, {workers} processes")  # fmt: skip
    print(f"Backed Streams, machine-checked proofs. {versions}.\n")
    before, started = fingerprints(), time.perf_counter()
    proofs, passed = run(wanted or list(EXPECTED), [] if wanted else list(CHECKS), workers)
    totals = summary(proofs, passed, time.perf_counter() - started)
    print("\n".join([*details(proofs), "", *totals]))
    if fingerprints() != before:
        print("A source file changed during the run. Run it again.")
        return 1
    failed = [f"T{n}" for n, p in proofs.items() if isinstance(p, str)] + [name for name, (ok, _) in passed.items() if not ok]
    if failed:
        print(f"FAILED: {', '.join(failed)}")
        return 1
    if wanted:
        print("Partial run.")
    elif "--write" in arguments:
        (HERE / "RESULTS.md").write_text(report(proofs, passed, versions, totals))
        print("RESULTS.md written.")
    return 0
