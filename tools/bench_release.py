#!/usr/bin/env python3
"""Quick local release benchmark: previous Git ref versus the working source tree."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tarfile
import tempfile
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "benchmarks/x86-breadth")]
from oracle import CASES, expected
from orbit.benchmark import STATS_PREFIX
from orbit.telemetry import cpu_delta, cpu_usage

WORKLOADS = {"mix64": 1024, "stream": 768}
ENGINES = ("python", "rust")
COUNTERS = ("guest_instructions", "orbit_instructions", "dynamic_instruction_expansion", "code_bytes",
            "guest_code_bytes", "translations", "dispatches", "cache_lookups", "cache_hits", "flag_evaluations")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def launch(cmd, *, cwd=ROOT, env=None):
    cpu_start, start = cpu_usage(children=True), perf_counter_ns()
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, timeout=30)
    wall = perf_counter_ns() - start
    return proc, wall, cpu_delta(cpu_start, cpu_usage(children=True))


def compare(out, previous, work, rounds, candidate_link_args=()):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT)

    previous = git("rev-parse", "--verify", "--end-of-options", f"{previous}^{{commit}}").decode().strip()
    base = work / "previous"
    base.mkdir()
    # Export only the project sources needed for execution and the offline build.
    archive = git("archive", previous, "orbit", "rust", "pyproject.toml")
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar.getmembers():
            if not (member.isfile() or member.isdir()) or not (base / member.name).resolve().is_relative_to(base):
                raise RuntimeError(f"unexpected archive entry {member.name!r}")
        tar.extractall(base)
    versions, builds = {"previous": base, "candidate": ROOT}, {}
    build_command = ["cargo", "build", "--offline", "--locked", "--release", "--manifest-path", "rust/Cargo.toml"]
    for label, source in versions.items():
        target = work / f"target-{label}"
        build = subprocess.run(build_command, cwd=source, env={**os.environ, "CARGO_TARGET_DIR": str(target)},
                               capture_output=True, check=True, timeout=60)
        library = target / "release/liborbit_loop.so"
        paths = [*sorted(source.glob("orbit/*.py")), *sorted(source.glob("rust/src/*.rs")),
                 source / "rust/Cargo.toml", source / "rust/Cargo.lock", source / "pyproject.toml"]
        source_hashes = {str(path.relative_to(source)): sha(path.read_bytes()) for path in paths}
        builds[label] = {"command": build_command, "library": str(library), "library_sha256": sha(library.read_bytes()),
                         "source_sha256": source_hashes, "build_stderr": build.stderr.decode()}
    results = {}
    for case_index, (name, n) in enumerate(WORKLOADS.items()):
        oracle = expected(name, n)
        elf = out / name
        command = ["gcc", "-nostdlib", "-static", "-no-pie", "-Wl,--build-id=none", f"-DKERNEL={CASES[name][0]}",
                   f"-DN={n}", f"-DOUTPUT_BYTES={len(oracle)}", "benchmarks/x86-breadth/kernels.S", "-o", str(elf)]
        subprocess.run(command, cwd=ROOT, check=True, timeout=20)
        native, _, _ = launch([elf])
        if (native.returncode, native.stdout, native.stderr) != (0, oracle, b""):
            raise RuntimeError(f"native output disagrees with oracle for {name}")
        records = []
        expected_counts = {}
        for index in range(rounds + 1):
            engines = ENGINES if (index + case_index) % 2 == 0 else ENGINES[::-1]
            for engine in engines:
                labels = tuple(versions) if (index + case_index) % 2 == 0 else tuple(reversed(versions))
                for label in labels:
                    cmd = [sys.executable, "-E", "-B", "-m", "orbit", "run", str(elf), "--mode", "optimized",
                           "--engine", engine, "--stats-json"]
                    if label == "candidate":
                        cmd.extend(candidate_link_args)
                    child, wall, cpu = launch(cmd, cwd=versions[label],
                                              env={**os.environ, "ORBIT_RUST_LIB": builds[label]["library"]})
                    stderr, sep, raw = child.stderr.rpartition(b"\n" + STATS_PREFIX.encode())
                    if not sep or (child.returncode, child.stdout, stderr) != (0, oracle, b""):
                        raise RuntimeError(f"{label}/{engine}/{name} failed: {child.stderr!r}")
                    stats = json.loads(raw)
                    stable = tuple(stats[k] for k in COUNTERS) + (stats.get("link_hits", 0),)
                    if stable != expected_counts.setdefault(label, stable):
                        raise RuntimeError(f"nondeterministic counters for {label}/{name}")
                    if stats["guest_instructions"] != next(iter(expected_counts.values()))[0]:
                        raise RuntimeError(f"guest instruction count changed for {name}")
                    records.append({"round": index, "warmup": index == 0, "version": label, "engine": engine,
                                    "wall_ns": wall, "process_cpu_ns": cpu, "argv": cmd, "stats": stats})
        results[name] = {"iterations": n, "elf_sha256": sha(elf.read_bytes()), "expected_hex": oracle.hex(),
                         "build_command": command, "samples": records}
    return {"previous_commit": previous, "candidate_head": git("rev-parse", "HEAD").decode().strip(),
            "platform": platform.platform(), "affinity": sorted(os.sched_getaffinity(0)), "python": sys.version,
            "rustc": subprocess.check_output(["rustc", "-Vv"], text=True),
            "gcc": subprocess.check_output(["gcc", "--version"], text=True),
            "rust_builds": builds, "rounds": rounds, "candidate_link_args": list(candidate_link_args),
            "workloads": results}


def summarize(report):
    lines = ["# Quick release comparison", "",
             f"Baseline: `{report['previous_commit'][:12]}`. {report['rounds']} paired samples per cell; "
             "one warmup per version and engine. Timings are medians.", "",
             "| Workload | Engine | Previous wall ms | Candidate wall ms | Wall change | Previous exec ms | Candidate exec ms | ORBIT steps prev → candidate | Cache lookups prev → candidate |",
             "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, data in report["workloads"].items():
        for engine in ENGINES:
            cells = []
            for version in ("previous", "candidate"):
                rows = [r for r in data["samples"] if r["version"] == version and r["engine"] == engine and not r["warmup"]]
                cells.append((statistics.median(r["wall_ns"] for r in rows) / 1e6,
                              statistics.median(r["stats"]["timings"]["execution_ns"] for r in rows) / 1e6,
                              rows[0]["stats"]["orbit_instructions"], rows[0]["stats"]["cache_lookups"]))
            a, b = cells
            lines.append(f"| {name} | {engine} | {a[0]:.2f} | {b[0]:.2f} | {b[0]/a[0]-1:+.1%} | "
                         f"{a[1]:.2f} | {b[1]:.2f} | {a[2]:,} → {b[2]:,} | {a[3]:,} → {b[3]:,} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", help="Git tag or commit for the previous release")
    parser.add_argument("--output", required=True, type=Path, help="new report directory")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--candidate-links", choices=("on", "off"), help="override block linking for the candidate only")
    args = parser.parse_args()
    if not 1 <= args.rounds <= 10 or (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("requires Linux x86-64 and 1–10 rounds")
    out = args.output.resolve()
    out.mkdir()
    with tempfile.TemporaryDirectory(prefix="orbit-release-", dir=out) as tmp:
        flags = {"on": ("--link-blocks",), "off": ("--no-link-blocks",)}
        report = compare(out, args.previous, Path(tmp), args.rounds, flags.get(args.candidate_links, ()))
    (out / "results.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    (out / "comparison.md").write_text(summarize(report))
    print(summarize(report), end="")


if __name__ == "__main__":
    main()
