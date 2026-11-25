#!/usr/bin/env python3
"""Local fresh-process x86 breadth campaign on trusted, generated fixtures."""

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import sys
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "benchmarks/x86-breadth")]
from oracle import CASES, expected
from orbit.benchmark import STATS_PREFIX, launch
from orbit.runtime import MODES

BUDGET = ["--max-guest-steps", "1000000", "--max-orbit-steps", "20000000"]
FLAGS = ["gcc", "-nostdlib", "-static", "-no-pie", "-Wl,--build-id=none"]


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def checked(command, output, mode=None):
    run, wall, cpu = launch(command, 90)
    stderr = run.stderr
    result = {"wall_ns": wall, "cpu_ns": cpu, "stdout_sha256": sha(run.stdout), "status": run.returncode}
    if mode:
        stderr, marker, stats = stderr.rpartition(b"\n" + STATS_PREFIX.encode())
        if not marker:
            raise RuntimeError(f"{command}: {run.returncode}: {run.stderr!r}")
        result.update(json.loads(stats))
        assert result["mode"] == mode and result["exit_code"] == 0
        assert result["timings"]["total_ns"] == sum(v for k, v in result["timings"].items() if k != "total_ns")
    if (run.returncode, run.stdout, stderr) != (0, output, b""):
        raise RuntimeError(f"{command}: outcome mismatch: {run.returncode}, {run.stdout[:32]!r}, {stderr!r}")
    return result


def native_batch(path, output, runs):
    n, calibration, samples = 1, [], []
    while len(samples) < runs:
        start = perf_counter_ns()
        items = [checked([path], output) for _ in range(n)]
        span = perf_counter_ns() - start
        row = {"span_ns": span, "mean_wall_ns": statistics.mean(s["wall_ns"] for s in items), "invocations": items}
        if span < 100_000_000 or not calibration:
            calibration.append(row)
            if span < 100_000_000:
                n *= 2
                if n > 4096:
                    raise RuntimeError("native batch exceeded repetition cap")
        else:
            samples.append(row)
    return {"calibration": calibration, "samples": samples}


def summarize(dest, raw):
    table = ["# Scaled scalar workload results", "",
             "Medians in ms, except instruction expansion. Native times are medians of batched fresh-process means.", "",
             "| Workload | Mode | Guest steps | ORBIT steps | Expansion | Translation ms | Execution ms | Pipeline ms | Process ms | Native process ms |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    rows = []
    for name, case in raw.items():
        native = statistics.median(p["mean_wall_ns"] for p in case["native_batches"]["samples"]) / 1e6
        for mode in MODES:
            samples = case["modes"][mode]
            stable = ("guest_instructions", "orbit_instructions", "dynamic_instruction_expansion", "code_bytes",
                      "code_byte_expansion", "dispatches", "translations", "cache_hits", "flag_evaluations")
            assert all(all(s[k] == samples[0][k] for s in samples) for k in stable)
            ms = lambda f: statistics.median(map(f, samples)) / 1e6
            row = {"workload": name, "mode": mode, **{k: samples[0][k] for k in stable},
                   **{k: ms(lambda r: r["timings"][k + "_ns"]) for k in ("translation", "execution", "total")},
                   "process": ms(lambda r: r["wall_ns"]), "native_process": native}
            rows.append(row)
            table.append(f"| {name} | {mode} | {row['guest_instructions']:,} | {row['orbit_instructions']:,} | "
                         f"{row['dynamic_instruction_expansion']:.2f}× | " +
                         " | ".join(f"{row[k]:.3f}" for k in ("translation", "execution", "total", "process", "native_process")) + " |")
    (dest / "comparison.md").write_text("\n".join(table) + "\n")
    with (dest / "matrices/scalar.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--smoke", action="store_true", help="small non-campaign calibration")
    args = parser.parse_args()
    if not 1 <= args.runs <= 50 or (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("needs Linux x86-64 and 1..50 measured runs")
    dest = args.output.resolve()
    dest.mkdir()
    for part in ("workloads", "benchmarks", "matrices", "figures", "sources"):
        (dest / part).mkdir()
    os.chdir(ROOT)
    tracked = list(Path("orbit").glob("*.py")) + [Path("pyproject.toml"), Path("tools/x86_breadth.py")]
    tracked += [p for p in Path("benchmarks/x86-breadth").iterdir() if p.is_file()]
    tracked += list(Path("docs").glob("*.md")) + list(Path("docs/plans").glob("*x86-breadth.md"))
    for src in tracked:
        target = dest / "sources" / src
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
    write(dest / "environment.json", {"recorded_utc": datetime.now(timezone.utc).isoformat(),
          "platform": platform.platform(), "python": sys.version, "gcc": subprocess.check_output(["gcc", "--version"], text=True),
          "lscpu": subprocess.check_output(["lscpu"], text=True), "affinity": sorted(os.sched_getaffinity(0)),
          "source_sha256": {str(p): sha(p.read_bytes()) for p in tracked}})
    raw = {}
    for case_index, (name, (kernel, n)) in enumerate(CASES.items()):
        if args.smoke:
            n = 8
        output = expected(name, n)
        target = dest / "workloads" / name
        command = FLAGS + [f"-DKERNEL={kernel}", f"-DN={n}", f"-DOUTPUT_BYTES={len(output)}",
                           "benchmarks/x86-breadth/kernels.S", "-o", str(target)]
        subprocess.run(command, check=True, timeout=20)
        (dest / "benchmarks" / f"{name}.disassembly.txt").write_bytes(subprocess.check_output(["objdump", "-d", target]))
        raw[name] = case = {"n": n, "build": command, "elf_sha256": sha(target.read_bytes()),
                            "expected_hex": output.hex(), "modes": {m: [] for m in MODES}, "rounds": []}
        for i in range(args.runs + 1):
            modes = MODES + ("native",)
            offset = (case_index + i) % len(modes)
            records = {}
            for mode in modes[offset:] + modes[:offset]:
                argv = [str(target)] if mode == "native" else [sys.executable, "-B", "-m", "orbit", "run",
                       str(target), "--stats-json", "--mode", mode, *BUDGET]
                records[mode] = checked(argv, output, None if mode == "native" else mode)
                if i and mode != "native":
                    case["modes"][mode].append(records[mode])
            case["rounds"].append({"order": list(records), "warmup": not i, "records": records})
        case["native_batches"] = native_batch(str(target), output, args.runs)
        write(dest / "results.json", raw)
        print(f"{name}: verified and measured", flush=True)
    write(dest / "manifest.json", {"warmups": 1, "runs": args.runs, "scalar_cases": list(raw), "smoke": args.smoke,
                                  "orbit_limits": BUDGET, "sample_policy": "fresh processes, no retained translation"})
    summarize(dest, raw)


if __name__ == "__main__":
    main()
