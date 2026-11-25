#!/usr/bin/env python3
"""Audit a Rust-engine timing archive and derive per-workload phase breakdowns."""

import argparse
import csv
from pathlib import Path
import shutil
import statistics

from benchmark_rust import ENGINES, PHASES, STABLE, read, sha, write


def verify(path):
    env = read(path / "environment.json")
    raw = read(path / "results.json")
    archive = Path(env["archive"])
    manifest = read(archive / "manifest.json")
    baseline = read(archive / "results.json")
    names = manifest["scalar_cases"]
    runs = env["measured_pairs_per_workload"]
    mode = env["mode"]
    assert set(raw) == set(names) and set(baseline) == set(names)
    for src, digest in env["source_sha256"].items():
        assert sha((path / "sources" / src).read_bytes()) == digest, src
    lib = path / "artifacts" / Path(env["library"]).name
    assert sha(lib.read_bytes()) == env["library_sha256"]
    release_hashes = read(archive / "environment.json")["source_sha256"]
    for file in ("isa", "memory", "blocks", "elf", "translate", "x86"):
        source = f"orbit/{file}.py"
        assert release_hashes[source] == env["source_sha256"][source], source
    matrix = {}
    for i, name in enumerate(names):
        case = raw[name]
        assert case["elf_sha256"] == baseline[name]["elf_sha256"] == sha((path / "workloads" / name).read_bytes())
        for suffix in ("orb", "json"):
            a, b = [(path / "validation" / f"{name}-{e}.{suffix}").read_bytes() for e in ENGINES]
            assert a == b and sha(a) == case[f"{suffix}_sha256"], (name, suffix)
            if suffix == "orb":
                assert len(a) == case["counters"]["code_bytes"]
        counters = case["counters"]
        assert counters == {k: baseline[name]["modes"][mode][0][k] for k in STABLE}
        assert counters["dynamic_instruction_expansion"] == counters["orbit_instructions"] / counters["guest_instructions"]
        pairs = case["pairs"]
        assert len(pairs) == runs
        for j, pair in enumerate(pairs):
            offset = (i + j) % len(ENGINES)
            assert tuple(pair["order"]) == ENGINES[offset:] + ENGINES[:offset]
        for group in [case["warmups"], *(pair["samples"] for pair in pairs)]:
            assert set(group) == set(ENGINES)
            for sample in group.values():
                assert sample["stdout_hex"] == baseline[name]["expected_hex"] and not sample["stderr_hex"]
                assert sample["exit_code"] == counters["exit_code"] == 0
                assert {k: sample["stats"][k] for k in STABLE} == counters
        matrix[name] = row = {"counters": counters, "engines": {}}
        for engine in ENGINES:
            samples = [pair["samples"][engine] for pair in pairs]
            for sample in samples:
                timing = sample["stats"]["timings"]
                assert sample["wall_ns"] >= timing["total_ns"] == sum(timing[f"{p}_ns"] for p in PHASES[:-1]) > 0
                assert all(v >= 0 for v in timing.values())
            median = statistics.median
            wall = [s["wall_ns"] for s in samples]
            row["engines"][engine] = {
                "wall_ns": {"min": min(wall), "median": median(wall), "max": max(wall)},
                "phases_median_ns": {p: median(s["stats"]["timings"][f"{p}_ns"] for s in samples) for p in PHASES},
                "execution_share": median(s["stats"]["timings"]["execution_ns"] /
                                          s["stats"]["timings"]["total_ns"] for s in samples),
            }
    with (path / "comparison.csv").open(newline="") as stream:
        rows = {row["workload"]: row for row in csv.DictReader(stream)}
    assert set(rows) == set(matrix)
    for name, row in rows.items():
        for engine, derived in matrix[name]["engines"].items():
            assert float(row[f"{engine}_process_ms"]) == derived["wall_ns"]["median"] / 1e6
            for phase, median in derived["phases_median_ns"].items():
                assert float(row[f"{engine}_{phase}_ms"]) == median / 1e6
        for metric in ("execution", "total", "process"):
            assert float(row[f"{metric}_speedup"]) == float(row[f"python_{metric}_ms"]) / float(row[f"rust_{metric}_ms"])
    return {"mode": mode, "pairs": runs * len(names), "timed_runs": 2 * runs * len(names),
            "guest_steps_per_engine": runs * sum(r["counters"]["guest_instructions"] for r in matrix.values()),
            "workloads": matrix}


def figure(path, verified):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    cases = verified["workloads"]
    fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
    for ax, phase in zip(axes, ("execution", "process")):
        for index, engine in enumerate(ENGINES):
            x = [j + (index - 0.5) * 0.36 for j in range(len(cases))]
            rows = [r["engines"][engine] for r in cases.values()]
            values = [r["wall_ns"]["median"] if phase == "process" else r["phases_median_ns"][phase] for r in rows]
            ax.bar(x, [v / 1e6 for v in values], 0.35, label=engine)
        ax.set_xticks(range(len(cases)), cases, rotation=15)
        ax.set_yscale("log")
        ax.set_ylabel("Median milliseconds (log scale)")
        ax.set_title("Execution phase" if phase == "execution" else "Full process")
        ax.grid(axis="y", alpha=0.25)
    axes[0].legend()
    fig.savefig(path, dpi=140)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("--figure", action="store_true", help="requires Matplotlib")
    args = parser.parse_args()
    path = args.campaign
    data = verify(path)
    for part in ("matrices", "benchmarks"):
        (path / part).mkdir(exist_ok=True)
    shutil.copyfile(path / "comparison.csv", path / "matrices/engines.csv")
    source, copy = Path(__file__), path / "sources/tools/verify_rust_benchmark.py"
    if source.resolve() != copy.resolve():
        shutil.copyfile(source, copy)
    write(path / "benchmarks/verification.json", data)
    env = read(path / "environment.json")
    write(path / "manifest.json", {"mode": data["mode"], "cases": list(data["workloads"]),
                                   "warmups_per_engine": 1, "measured_runs": data["timed_runs"],
                                   "pairs_per_case": env["measured_pairs_per_workload"], "budget": env["budget"]})
    raw = read(path / "results.json")
    with (path / "benchmarks/samples.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("case", "round", "engine", "status", "wall_ns", "peak_rss_bytes", *PHASES))
        for name in data["workloads"]:
            for index, pair in enumerate(raw[name]["pairs"], 1):
                for engine in pair["order"]:
                    sample = pair["samples"][engine]
                    stats = sample["stats"]
                    writer.writerow((name, index, engine, sample["exit_code"], sample["wall_ns"], stats["peak_rss_bytes"],
                                     *(stats["timings"][f"{p}_ns"] for p in PHASES)))
    if args.figure:
        (path / "figures").mkdir(exist_ok=True)
        figure(path / "figures/engines.png", data)
    print(f"Verified {data['timed_runs']} samples, {data['pairs']} pairs, {len(data['workloads'])} workloads")


if __name__ == "__main__":
    main()
