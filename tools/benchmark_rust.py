#!/usr/bin/env python3
"""Compare ORBIT engines locally on the five verified x86 breadth ELFs."""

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

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from orbit.benchmark import STATS_PREFIX, launch
from orbit.cpu import ENGINES
from orbit.runtime import MODES

STABLE = ("mode", "exit_code", "guest_instructions", "orbit_instructions", "translations", "dispatches",
          "cache_lookups", "cache_hits", "flag_evaluations", "code_bytes", "guest_code_bytes",
          "dynamic_instruction_expansion", "code_byte_expansion")
PHASES = ("load", "translation", "execution", "services", "dispatch", "total")
WARMUP = """
import json
from pathlib import Path
import sys
from orbit.runtime import CODE_BASE, Runtime
elf, mode, engine, code, registers, guest_budget, orbit_budget = sys.argv[1:]
runtime = Runtime(Path(elf).read_bytes(), mode, engine=engine)
result = runtime.run(int(guest_budget), int(orbit_budget))
Path(code).write_bytes(runtime.memory.fetch(CODE_BASE, result.code_bytes))
Path(registers).write_text(json.dumps([runtime.cpu.pc, runtime.cpu.registers]))
sys.stdout.buffer.write(result.stdout)
sys.stderr.buffer.write(result.stderr)
sys.stderr.buffer.write(b'\\nORBIT_STATS ' + json.dumps(result.stats()).encode() + b'\\n')
raise SystemExit(result.exit_code)
"""


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def read(path):
    return json.loads(path.read_bytes())


def observe(command, expected, baseline, *, warmup=False):
    child, wall, cpu = launch(command, 180)
    stderr, marker, stats = child.stderr.rpartition(b"\n" + STATS_PREFIX.encode())
    if not marker or (child.returncode, child.stdout, stderr) != (baseline["exit_code"], expected, b""):
        raise RuntimeError(f"incorrect outcome: {command!r}: {child.returncode}, {child.stderr!r}")
    stats = json.loads(stats)
    for key in STABLE:
        if stats[key] != baseline[key]:
            raise RuntimeError(f"counter mismatch: {key}: {stats[key]} != {baseline[key]} ({command!r})")
    timings = stats["timings"]
    if not warmup and timings["total_ns"] != sum(timings[f"{phase}_ns"] for phase in PHASES[:-1]):
        raise RuntimeError(f"pipeline timings do not sum: {timings}")
    return {"argv": command, "exit_code": child.returncode, "stdout_hex": child.stdout.hex(),
            "stderr_hex": stderr.hex(), "wall_ns": wall, "process_cpu_ns": cpu, "stats": stats}


def summarize(out, raw, mode, runs):
    lines = [f"# Rust versus Python: `{mode}` translation", "",
             f"Medians of {runs} paired fresh-process samples per engine and workload. Each engine had an untimed verification pass.",
             "All outputs, emitted bytes, final registers/PC, and deterministic counters matched.", "",
             "| Workload | Guest steps | ORBIT steps | Expansion | Python execution ms | Rust execution ms | Execution gain | Python process ms | Rust process ms | Process gain |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    rows = []
    for name, case in raw.items():
        row = {"workload": name, **case["counters"]}
        for engine in ENGINES:
            samples = [pair["samples"][engine] for pair in case["pairs"]]
            row[f"{engine}_process_ms"] = statistics.median(s["wall_ns"] for s in samples) / 1e6
            for phase in PHASES:
                row[f"{engine}_{phase}_ms"] = statistics.median(s["stats"]["timings"][f"{phase}_ns"]
                                                                   for s in samples) / 1e6
        for phase in ("process", "execution", "total"):
            row[f"{phase}_speedup"] = row[f"python_{phase}_ms"] / row[f"rust_{phase}_ms"]
        rows.append(row)
        lines.append(f"| {name} | {row['guest_instructions']:,} | {row['orbit_instructions']:,} | "
                     f"{row['dynamic_instruction_expansion']:.2f}× | " + " | ".join(
                         f"{row[f'python_{phase}_ms']:.2f} | {row[f'rust_{phase}_ms']:.2f} | "
                         f"{row[f'{phase}_speedup']:.2f}×" for phase in ("execution", "process")) + " |")
    lines += ["", "[All pipeline phases and counters](comparison.csv) · [Raw observations](results.json) · "
              "[Build and host provenance](environment.json).", "",
              "Execution includes the Python adapter and FFI. Process time also includes Python startup and shutdown.",
              "The ISA, guest profile and translation mode are unchanged; these are not native x86 timings."]
    (out / "comparison.md").write_text("\n".join(lines) + "\n")
    with (out / "comparison.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--mode", choices=MODES, default="optimized")
    args = parser.parse_args()
    lib = os.environ.get("ORBIT_RUST_LIB")
    if not lib or not 1 <= args.runs <= 50 or (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        parser.error("needs Linux x86-64, ORBIT_RUST_LIB and 1..50 measured runs")
    archive, out, lib = args.archive.resolve(), args.output.resolve(), Path(lib).resolve(strict=True)
    manifest = read(archive / "manifest.json")
    prior = read(archive / "results.json")
    budget = manifest["orbit_limits"]
    out.mkdir()
    for part in ("workloads", "validation", "sources", "artifacts"):
        (out / part).mkdir()
    source_files = [*ROOT.glob("orbit/*.py"), ROOT / "tools/benchmark_rust.py", ROOT / "tests/test_rust_engine.py",
                    ROOT / "rust/Cargo.toml", ROOT / "rust/Cargo.lock", *ROOT.glob("rust/src/*.rs")]
    hashes = {}
    for path in source_files:
        relative = path.relative_to(ROOT)
        target = out / "sources" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        hashes[str(relative)] = sha(target.read_bytes())
    local_lib = out / "artifacts" / lib.name
    shutil.copyfile(lib, local_lib)
    os.environ["ORBIT_RUST_LIB"] = str(local_lib)
    write(out / "environment.json", {
        "recorded_utc": datetime.now(timezone.utc).isoformat(), "archive": str(archive), "python": sys.version,
        "platform": platform.platform(), "affinity": sorted(os.sched_getaffinity(0)), "source_sha256": hashes,
        "lscpu": subprocess.check_output(["lscpu"], text=True),
        "rustc": subprocess.check_output(["rustc", "-Vv"], text=True),
        "cargo": subprocess.check_output(["cargo", "-V"], text=True),
        "library": str(lib), "library_sha256": sha(local_lib.read_bytes()),
        "build_log": os.environ.get("ORBIT_RUST_BUILD_LOG"),
        "budget": budget, "mode": args.mode, "measured_pairs_per_workload": args.runs,
        "sample_policy": "serial fresh CLI processes, alternating order, one verification warmup per engine",
    })
    os.chdir(out / "sources")
    raw = {}
    for index, name in enumerate(manifest["scalar_cases"]):
        path = out / "workloads" / name
        shutil.copyfile(archive / "workloads" / name, path)
        fixture = prior[name]
        if sha(path.read_bytes()) != fixture["elf_sha256"]:
            raise RuntimeError(f"archive ELF hash mismatch: {name}")
        expected = bytes.fromhex(fixture["expected_hex"])
        baseline = fixture["modes"][args.mode][0]
        raw[name] = case = {"elf_sha256": fixture["elf_sha256"], "counters": {k: baseline[k] for k in STABLE},
                            "warmups": {}, "pairs": []}
        for engine in ENGINES[index % 2:] + ENGINES[:index % 2]:
            artifact = out / "validation" / f"{name}-{engine}"
            command = [sys.executable, "-B", "-c", WARMUP, str(path), args.mode, engine,
                       str(artifact.with_suffix(".orb")), str(artifact.with_suffix(".json")), budget[1], budget[3]]
            case["warmups"][engine] = observe(command, expected, baseline, warmup=True)
        for extension in ("orb", "json"):
            py, rust = [(out / "validation" / f"{name}-{e}.{extension}").read_bytes() for e in ENGINES]
            if py != rust or extension == "orb" and len(py) != baseline["code_bytes"]:
                raise RuntimeError(f"byte-for-byte validation failed: {name} ({extension})")
            case[f"{extension}_sha256"] = sha(py)
        for i in range(args.runs):
            offset = (index + i) % 2
            order = ENGINES[offset:] + ENGINES[:offset]
            record = {"order": order, "samples": {}}
            for engine in order:
                command = [sys.executable, "-B", "-m", "orbit", "run", str(path), "--stats-json", "--mode",
                           args.mode, "--engine", engine, *budget]
                record["samples"][engine] = observe(command, expected, baseline)
            case["pairs"].append(record)
        write(out / "results.json", raw)
        print(f"{name}: byte-for-byte validation and {args.runs} measured pairs passed", flush=True)
    summarize(out, raw, args.mode, args.runs)


if __name__ == "__main__":
    main()
