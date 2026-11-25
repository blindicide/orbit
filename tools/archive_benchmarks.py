#!/usr/bin/env python3
"""Archive raw reports, reproducible tables/plots, and optional native batching.

Run from the project root. Native batching executes the selected reports' ELF
paths directly and therefore requires explicit trust, just like bench --native.
"""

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
sys.path.insert(0, str(ROOT))

from orbit.benchmark import launch
from orbit.runtime import run_binary
from tools.compare_modes import comparison_markdown


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def native_batches(report):
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        raise RuntimeError("native batching requires a Linux x86-64 host")
    path = Path(report["workload"]["path"])
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != report["workload"]["sha256"]:
        raise RuntimeError("workload changed since the recorded benchmark")
    expected = run_binary(data)
    expected = (expected.exit_code, expected.stdout, expected.stderr)

    def batch(repetitions):
        invocations = []
        start = perf_counter_ns()
        for _ in range(repetitions):
            child, wall, cpu = launch([str(path)], 10)
            if (child.returncode, child.stdout, child.stderr) != expected:
                raise RuntimeError("native output/exit status differs from translated reference")
            invocations.append({"wall_ns": wall, "cpu_time_ns": cpu})
        return {"repetitions": repetitions, "elapsed_wall_ns": perf_counter_ns() - start,
                "per_invocation_wall_ns": statistics.mean(i["wall_ns"] for i in invocations),
                "invocations": invocations}

    # Aggregate sub-millisecond process timings over >=100 ms sample windows.
    # Each invocation still starts a new process; this is NOT kernel-only timing.
    minimum_ns = 100_000_000
    repetitions = 1
    calibration, samples, rejected = [], [], []
    while True:
        record = batch(repetitions)
        calibration.append(record)
        if record["elapsed_wall_ns"] >= minimum_ns:
            break
        repetitions *= 2
        if repetitions > 4096:
            raise RuntimeError("batch calibration exceeded its repetition limit")
    for _ in range(report["runs"]):
        while True:
            record = batch(repetitions)
            if record["elapsed_wall_ns"] >= minimum_ns:
                samples.append(record)
                break
            rejected.append(record)
            repetitions *= 2
            if repetitions > 4096:
                raise RuntimeError("batch measurement exceeded its repetition limit")
    return {"minimum_sample_wall_ns": minimum_ns, "calibration": calibration,
            "rejected_short_batches": rejected, "samples": samples}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--native-batching", action="store_true",
                        help="directly run trusted ELF workloads for adaptive >=100 ms native batches")
    args = parser.parse_args()
    reports = {p.stem: json.loads(p.read_text()) for p in args.reports}
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = args.output or ROOT / "results" / f"campaign-{timestamp}"
    output.mkdir(parents=True, exist_ok=False)
    for name in ("matrices", "benchmarks", "figures", "sources", "workloads"):
        (output / name).mkdir()
    sources = [path for directory in ("orbit", "tests", "tools")
               for path in (ROOT / directory).glob("*.py")]
    sources += list((ROOT / "examples").glob("*"))
    sources += list((ROOT / "docs").glob("*.md"))
    sources += [ROOT / name for name in ("pyproject.toml", "README.md", "ARCHITECTURE.md")]
    hashes = {}
    for path in sorted(sources):
        relative = path.relative_to(ROOT)
        target = output / "sources" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        hashes[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
    implementation = hashlib.sha256()
    for path in sorted((ROOT / "orbit").glob("*.py")):
        implementation.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    if any(r["implementation_sha256"] != implementation.hexdigest() for r in reports.values()):
        raise RuntimeError("reports do not match the archived implementation")
    for name, report in reports.items():
        data = Path(report["workload"]["path"]).read_bytes()
        if hashlib.sha256(data).hexdigest() != report["workload"]["sha256"]:
            raise RuntimeError("workload changed since the recorded benchmark")
        (output / "workloads" / f"{name}.elf").write_bytes(data)
    cpu = platform.processor()
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        cpu = next((line.split(":", 1)[1].strip() for line in cpuinfo.read_text().splitlines()
                    if line.startswith("model name")), cpu or "unknown")
    compiler = shutil.which("gcc")
    gcc_version = subprocess.check_output([compiler, "-dumpfullversion"], text=True).strip() if compiler else None
    write_json(output / "environment.json", {
        "recorded_utc": timestamp, "system": platform.system(), "kernel": platform.release(),
        "machine": platform.machine(), "cpu": cpu, "python": platform.python_version(),
        "gcc": gcc_version, "git_commit": None,
        "revision_note": "Local source snapshot; use the recorded SHA-256 hashes.",
        "source_sha256": hashes,
        "compiler_flags": {
            "assembly": "-nostdlib -static -no-pie -Wl,--build-id=none",
            "C": "-O2 -nostdlib -static -no-pie -fno-stack-protector -fcf-protection=none -fno-asynchronous-unwind-tables -Wl,--build-id=none",
        },
    })
    write_json(output / "manifest.json", {
        "workloads": {name: {"workload": r["workload"], "runs": r["runs"], "warmup": r["warmup"],
                             "translation_mode": r.get("translation_mode", "reference")}
                      for name, r in reports.items()},
        "cache_policy": "fresh process, cold translation cache per invocation",
        "instruction_limits": {"x86": 100_000, "orbit": 1_000_000},
        "native_batching": args.native_batching,
        "native_batch_minimum_wall_ns": 100_000_000 if args.native_batching else None,
    })
    write_json(output / "results.json", reports)
    rows, summary_rows = [], []
    for name, report in reports.items():
        for number, sample in enumerate(report["samples"]):
            rows.append({"workload": name, "sample": number, "process_wall_ns": sample["process_wall_ns"],
                         **sample["timings"],
                         "process_user_ns": (sample["process_cpu_time_ns"] or {}).get("user_ns"),
                         "process_system_ns": (sample["process_cpu_time_ns"] or {}).get("system_ns"),
                         "pipeline_user_ns": (sample["pipeline_cpu_time_ns"] or {}).get("user_ns"),
                         "pipeline_system_ns": (sample["pipeline_cpu_time_ns"] or {}).get("system_ns"),
                         "peak_rss_bytes": sample.get("peak_rss_bytes")})
        median = lambda field: statistics.median(s["timings"][field] for s in report["samples"])
        summary_rows.append({"workload": name, "process_ms": statistics.median(s["process_wall_ns"] for s in report["samples"]) / 1e6,
                             "pipeline_ms": median("total_ns") / 1e6,
                             "translation_ms": median("translation_ns") / 1e6,
                             "interpreter_ms": median("execution_ns") / 1e6,
                             "native_process_ms": statistics.median(report["native_samples_ns"]) / 1e6})
    with (output / "benchmarks" / "pipeline-samples.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with (output / "matrices" / "summary.csv").open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)
    table = ["# Measured baseline", "", "Measured cold-cache process samples; times are medians in milliseconds.", "",
             "| Workload | ORBIT process | Pipeline | Translation | Interpreter | Native process |",
             "|---|---:|---:|---:|---:|---:|"]
    for row in summary_rows:
        table.append("| " + row["workload"] + " | " + " | ".join(f"{value:.3f}" for key, value in row.items() if key != "workload") + " |")
    table += ["", "Process times include startup and teardown. Pipeline excludes Python startup and file I/O.",
              "These tiny correctness workloads are not representative applications or hardware performance predictions."]
    if args.native_batching:
        batch_reports, references = {}, {}
        for name, report in reports.items():
            digest = report["workload"]["sha256"]
            if digest not in batch_reports:
                batch_reports[digest] = native_batches(report)
            references[name] = digest
        write_json(output / "benchmarks" / "native-batches.json",
                   {"schema": 2, "by_workload_sha256": batch_reports, "reports": references})
        table += ["", "Native adaptive batches (each >=100 ms; normalized per fresh-process invocation):", ""]
        for name, digest in references.items():
            record = batch_reports[digest]
            value = statistics.median(s["per_invocation_wall_ns"] for s in record["samples"]) / 1e6
            table.append(f"- {name}: {value:.3f} ms median of batch means; all outputs/statuses verified.")
    (output / "summary.md").write_text("\n".join(table) + "\n")
    grouped = {}
    for report in reports.values():
        grouped.setdefault(Path(report["workload"]["path"]).stem, {})[report.get("translation_mode", "reference")] = report
    if all(set(modes) == {"reference", "lazy", "optimized"} for modes in grouped.values()):
        (output / "comparison.md").write_text(comparison_markdown(grouped))
    # Optional report rendering; not a dependency of the interpreter or benchmark CLI.
    os.environ.setdefault("MPLCONFIGDIR", "/tmp/opencode/orbit-matplotlib")
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        figure, axis = plt.subplots(figsize=(max(9, len(summary_rows) * 1.2), 6))
        for offset, field, label in ((-.25, "process_ms", "ORBIT process"),
                                     (0, "pipeline_ms", "ORBIT pipeline"),
                                     (.25, "native_process_ms", "Native process")):
            axis.bar([n + offset for n in range(len(summary_rows))],
                     [r[field] for r in summary_rows], width=.25, label=label)
        axis.set_xticks(range(len(summary_rows)), [r["workload"] for r in summary_rows], rotation=30, ha="right", fontsize=8)
        axis.set_yscale("log")
        axis.set_ylabel("Median wall time (ms, logarithmic scale)")
        axis.set_title("Correctness-first baseline: tiny, startup-dominated workloads")
        axis.legend()
        figure.tight_layout()
        figure.savefig(output / "figures" / "wall-times.png", dpi=140)
        plt.close(figure)
    except ImportError:
        (output / "figures" / "UNAVAILABLE.txt").write_text("Install matplotlib separately to render the optional plot.\n")
    print(output)


if __name__ == "__main__":
    main()
