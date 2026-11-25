#!/usr/bin/env python3
"""Verify a completed x86-breadth archive and derive the topline and plots."""

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import statistics


def load(path):
    return json.loads(path.read_text())


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate(archive, baseline):
    modes = ("reference", "lazy", "optimized")
    env = load(archive / "environment.json")
    manifest = load(archive / "manifest.json")
    reference = load(baseline / "environment.json")["source_sha256"]
    release_modules = {path: digest for path, digest in reference.items() if path.startswith("orbit/")}
    assert release_modules and all(env["source_sha256"][p] == h for p, h in release_modules.items())
    assert not manifest["smoke"]
    for path, h in env["source_sha256"].items():
        assert sha((archive / "sources" / path).read_bytes()) == h, path

    def observation(sample, expected):
        assert sample["status"] == 0 and sample["stdout_sha256"] == expected and sample["wall_ns"] > 0
        assert all(value >= 0 for value in sample["cpu_ns"].values())

    def batch(record, n, expected):
        for group in (*record["calibration"], *record["samples"]):
            assert group["mean_wall_ns"] == statistics.mean(s["wall_ns"] for s in group["invocations"])
            for sample in group["invocations"]:
                observation(sample, expected)
        assert len(record["samples"]) == n
        assert all(r["span_ns"] >= 100_000_000 for r in record["samples"])

    prior = max(s["guest_instructions"] for r in load(baseline / "results.json").values() for s in r["samples"])
    runs = manifest["runs"]
    scalar = load(archive / "results.json")
    matrix = list(csv.DictReader((archive / "matrices/scalar.csv").read_text().splitlines()))
    assert set(row["workload"] for row in matrix) == set(scalar)
    assert len(matrix) == len(scalar) * len(modes)
    for name, case in scalar.items():
        assert sha((archive / "workloads" / name).read_bytes()) == case["elf_sha256"]
        expected = sha(bytes.fromhex(case["expected_hex"]))
        batch(case["native_batches"], runs, expected)
        assert len(case["rounds"]) == runs + 1 and case["rounds"][0]["warmup"]
        assert sum(r["warmup"] for r in case["rounds"]) == 1
        for i, r in enumerate(case["rounds"]):
            order = modes + ("native",)
            start = (i + manifest["scalar_cases"].index(name)) % len(order)
            assert r["order"] == list(order[start:] + order[:start])
            for s in r["records"].values():
                observation(s, expected)
        counts = set()
        for mode in modes:
            samples = case["modes"][mode]
            assert samples == [r["records"][mode] for r in case["rounds"][1:]]
            assert len(samples) == runs
            row, = [row for row in matrix if row["workload"] == name and row["mode"] == mode]
            for s in samples:
                assert s["timings"]["total_ns"] == sum(v for k, v in s["timings"].items() if k != "total_ns")
                assert s["guest_instructions"] == int(row["guest_instructions"])
                assert s["orbit_instructions"] == int(row["orbit_instructions"])
                assert s["dynamic_instruction_expansion"] == s["orbit_instructions"] / s["guest_instructions"]
                counts.add(s["guest_instructions"])
            assert float(row["process"]) == statistics.median(s["wall_ns"] for s in samples) / 1e6
            for phase in ("translation", "execution", "total"):
                assert float(row[phase]) == statistics.median(s["timings"][phase + "_ns"] for s in samples) / 1e6
        assert len(counts) == 1 and min(counts) > prior

    coverage = load(archive / "coverage.json")
    assert len(coverage) == manifest["probe_count"]
    kinds = Counter()
    native_count = 0
    for name, row in coverage.items():
        elf = archive / "workloads/probes" / f"{name}.elf"
        assert sha(elf.read_bytes()) == row["elf_sha256"]
        assert sha(elf.with_suffix(".S").read_bytes()) == row["source_sha256"]
        results = list(row["orbit"].values())
        kind, = {res["classification"] for res in results}
        kinds[kind] += 1
        if row["native"] is not None:
            native_count += 1
            assert row["native"]["status"] == 0 and len(row["native"]["stdout_hex"]) == 16
        if kind == "match":
            for res in results:
                assert row["native"] == {k: v for k, v in res.items() if k != "classification"}
        else:
            assert kind in {"unsupported_subject", "unsupported_feature_setup", "unsupported_service", "unverified_native"}
    modern = load(archive / "modern.json")
    modern_ms = {}
    for name, row in modern.items():
        assert sha((archive / "workloads" / name).read_bytes()) == row["elf_sha256"]
        expected = sha(bytes.fromhex(row["expected_hex"]))
        assert all(x["status"] == 2 and "unsupported" in x["stderr"] for x in row["orbit"].values())
        assert len(row["samples"]) == manifest["modern_runs"] + 1 and row["samples"][0]["warmup"]
        for sample in row["samples"]:
            observation(sample, expected)
        if "native_batches" in row:
            batch(row["native_batches"], manifest["modern_runs"], expected)
        modern_ms[name] = statistics.median(s["wall_ns"] for s in row["samples"][1:]) / 1e6
    ref, opt = ({r["workload"]: r for r in matrix if r["mode"] == m} for m in ("reference", "optimized"))
    total_steps = sum(int(r["guest_instructions"]) for r in opt.values())
    result = {"unchanged_release_modules": len(release_modules), "timed_orbit_runs": len(scalar) * runs * len(modes),
              "prior_campaign_largest_guest_steps": prior, "guest_steps_per_scalar_suite": total_steps,
              "guest_steps_across_measured_orbit_runs": total_steps * runs * len(modes),
              "guest_steps_by_workload": {n: int(r["guest_instructions"]) for n, r in opt.items()},
              "optimized_process_speedup_by_workload": {n: float(ref[n]["process"]) / float(r["process"]) for n, r in opt.items()},
              "optimized_pipeline_speedup_by_workload": {n: float(ref[n]["total"]) / float(r["total"]) for n, r in opt.items()},
              "probe_counts": dict(kinds), "executed_native_probes": native_count, "native_modern_median_ms": modern_ms}
    return result, matrix, manifest["scalar_cases"]


def figure(out, rows, names):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (a, b) = plt.subplots(1, 2, figsize=(12, 4.4), layout="constrained")
    for i, mode in enumerate(("reference", "lazy", "optimized")):
        cases = {r["workload"]: r for r in rows if r["mode"] == mode}
        x = [j + (i-1)*0.24 for j in range(len(names))]
        a.bar(x, [float(cases[n]["process"]) / 1000 for n in names], width=0.23, label=mode)
        b.bar(x, [float(cases[n]["dynamic_instruction_expansion"]) for n in names], width=0.23, label=mode)
    for axis, ylabel in ((a, "Median full process (seconds)"), (b, "Executed ORBIT steps / guest step")):
        axis.set_xticks(range(len(names)), names, rotation=18)
        axis.set_ylabel(ylabel)
        axis.grid(axis="y", alpha=0.2)
    a.legend()
    fig.savefig(out, dpi=140)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--baseline", required=True, type=Path)
    args = parser.parse_args()
    data, matrix, names = validate(args.archive, args.baseline)
    report = json.dumps(data, indent=2, sort_keys=True) + "\n"
    (args.archive / "benchmarks/verification.json").write_text(report)
    figure(args.archive / "figures/scalar.png", matrix, names)
    print(report, end="")


if __name__ == "__main__":
    main()
