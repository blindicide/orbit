#!/usr/bin/env python3
"""Interleaved fresh-process ablation: eager reference, lazy flags, lazy + blocks."""

import argparse
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from orbit.benchmark import benchmark, summary
from orbit.runtime import MODES


def combine(reports, warmup):
    result = dict(reports[0])
    identity = (result["workload"]["sha256"], result["implementation_sha256"], result["outcome"])
    if any((r["workload"]["sha256"], r["implementation_sha256"], r["outcome"]) != identity
           or r["translation_mode"] != result["translation_mode"] for r in reports):
        raise ValueError("inconsistent workload, implementation, output, or mode between runs")
    samples = [s for report in reports for s in report["samples"]]
    result.update(runs=len(samples), warmup=warmup, samples=samples)
    result["orbit_process_wall"] = summary([s["process_wall_ns"] for s in samples])
    result["pipeline"] = {key: summary([s["timings"][key] for s in samples])
                          for key in samples[0]["timings"]}
    if "native_samples_ns" in result:
        native = [s for report in reports for s in report["native_samples_ns"]]
        result["native_samples_ns"] = native
        result["native_cpu_samples_ns"] = [s for report in reports for s in report["native_cpu_samples_ns"]]
        result["native_process_wall"] = summary(native)
        result["process_wall_ratio"] = result["orbit_process_wall"]["median_ns"] / statistics.median(native)
    return result


def comparison_markdown(reports):
    rows = ["# Lazy flags and block translation", "",
            "Each workload uses identical ELF bytes in all modes, rotating mode order per round.",
            "All rows use fresh processes and cold translation caches. Times are medians in milliseconds.", "",
            "| Workload | Mode | Pipeline ms | Full process ms | Pipeline speedup | ORBIT instructions | Dispatches | Flag evaluations |",
            "|---|---|---:|---:|---:|---:|---:|---:|"]
    for workload, modes in reports.items():
        identity = (modes["reference"]["workload"]["sha256"], modes["reference"]["implementation_sha256"], modes["reference"]["outcome"])
        if any((report["workload"]["sha256"], report["implementation_sha256"], report["outcome"]) != identity
               for report in modes.values()):
            raise ValueError("comparison requires identical workloads, implementations, and outcomes")
        reference = modes["reference"]["pipeline"]["total_ns"]["median_ns"]
        for mode in MODES:
            report = modes[mode]
            pipeline = report["pipeline"]["total_ns"]["median_ns"]
            process = report["orbit_process_wall"]["median_ns"]
            count_keys = ("guest_instructions", "orbit_instructions", "dispatches", "flag_evaluations")
            sample = report["samples"][0]
            if any(any(s[key] != sample[key] for key in count_keys) for s in report["samples"]):
                raise ValueError("deterministic workload changed instruction/dispatch counts")
            rows.append(f"| {workload} | {mode} | {pipeline / 1e6:.3f} | {process / 1e6:.3f} | "
                        f"{reference / pipeline:.2f}x | {sample['orbit_instructions']} | "
                        f"{sample['dispatches']} | {sample['flag_evaluations']} |")
    rows += ["", "Pipeline includes loading, translation, interpretation, services, and dispatch.",
             "Full process additionally includes Python startup, file I/O, reporting, and teardown.",
             "Speedups are ratios of median pipeline times, not simulated CPU speeds.",
             "The flag-heavy control avoids evaluating only loop-friendly workloads.",
             "Native output/status equality is checked on every invocation when --native is selected."]
    return "\n".join(rows) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", nargs="+", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="new directory for raw reports and derived table")
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--native", action="store_true", help="directly execute trusted ELFs to check every result")
    args = parser.parse_args()
    if not 1 <= args.runs <= 1000 or not 0 <= args.warmup <= 100:
        parser.error("runs must be 1..1000; warmup must be 0..100")
    if len({path.stem for path in args.elf}) != len(args.elf):
        parser.error("workload names must be unique")
    args.output.mkdir(parents=True, exist_ok=False)
    combined, order = {}, []
    for path in args.elf:
        collected = {mode: [] for mode in MODES}
        identity = None
        for round_number in range(args.warmup + args.runs):
            offset = round_number % len(MODES)
            modes = MODES[offset:] + MODES[:offset]
            for mode in modes:
                report = benchmark(path, runs=1, warmup=0, native=args.native, mode=mode)
                observed = (report["workload"]["sha256"], report["implementation_sha256"], report["outcome"])
                if identity is None:
                    identity = observed
                if observed != identity:
                    raise ValueError("workload, implementation, or output changed between translation modes")
                measured = round_number >= args.warmup
                order.append({"workload": path.stem, "round": round_number, "mode": mode, "measured": measured})
                if measured:
                    collected[mode].append(report)
        combined[path.stem] = {}
        for mode in MODES:
            report = combine(collected[mode], args.warmup)
            report["measurement_order"] = [entry for entry in order if entry["workload"] == path.stem]
            combined[path.stem][mode] = report
            (args.output / f"{path.stem}-{mode}.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    (args.output / "mode-order.json").write_text(json.dumps(order, indent=2) + "\n")
    (args.output / "comparison.md").write_text(comparison_markdown(combined))
    print((args.output / "comparison.md").read_text())


if __name__ == "__main__":
    main()
