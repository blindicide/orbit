"""Repeated subprocess timings: fresh translation cache for every sample."""

import hashlib
import json
import math
from pathlib import Path
import platform
import statistics
import subprocess
import sys
from time import get_clock_info, perf_counter_ns

from .errors import OrbitError
from .runtime import MODES
from .telemetry import cpu_delta, cpu_usage

STATS_PREFIX = "ORBIT_STATS "


def summary(values):
    return {"min_ns": min(values), "median_ns": statistics.median(values),
            "max_ns": max(values)}


def launch(command, timeout):
    cpu_start = cpu_usage(children=True)
    start = perf_counter_ns()
    try:
        child = subprocess.run(command, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OrbitError(f"benchmark child failed: {exc}") from exc
    wall_ns = perf_counter_ns() - start
    return child, wall_ns, cpu_delta(cpu_start, cpu_usage(children=True))


def benchmark(path, runs=5, warmup=1, native=False, timeout=10, mode="optimized"):
    if mode not in MODES:
        raise OrbitError(f"unknown translation mode {mode!r}")
    if not 1 <= runs <= 1000 or not 0 <= warmup <= 100:
        raise OrbitError("runs must be 1..1000 and warmup must be 0..100")
    if not math.isfinite(timeout) or timeout <= 0:
        raise OrbitError("timeout must be finite and positive")
    if native and (platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64")):
        raise OrbitError("native reference execution requires a Linux x86-64 host")
    path = str(Path(path).resolve())
    if Path(path).stat().st_size > 64 * 1024 * 1024:
        raise OrbitError("ELF file size limit exceeded")
    workload = Path(path).read_bytes()
    implementation = hashlib.sha256()
    for source in sorted(Path(__file__).parent.glob("*.py")):
        implementation.update(source.name.encode() + b"\0" + source.read_bytes() + b"\0")
    samples, native_samples, native_cpu_samples = [], [], []
    expected = None
    for index in range(warmup + runs):
        command = [sys.executable, "-m", "orbit", "run", path, "--stats-json", "--mode", mode]
        child, wall_ns, process_cpu = launch(command, timeout)
        lines = child.stderr.splitlines()
        if not lines or not lines[-1].startswith(STATS_PREFIX.encode()):
            raise OrbitError(f"ORBIT benchmark run failed: {child.stderr.decode(errors='replace').strip()}")
        report = json.loads(lines[-1][len(STATS_PREFIX):])
        if child.returncode != report["exit_code"]:
            raise OrbitError("benchmark child exit status disagrees with its report")
        # Remove only the report separator, preserving guest stderr exactly.
        marker = child.stderr.rfind(STATS_PREFIX.encode())
        guest_stderr = child.stderr[:marker]
        if guest_stderr.endswith(b"\n"):
            guest_stderr = guest_stderr[:-1]
        outcome = (child.returncode, child.stdout, guest_stderr)
        if expected is None:
            expected = outcome
        elif outcome != expected:
            raise OrbitError("guest output/exit status changed between benchmark runs")
        report["process_wall_ns"] = wall_ns
        report["process_cpu_time_ns"] = process_cpu
        if index >= warmup:
            samples.append(report)
        if native:
            reference, native_wall, native_cpu = launch([path], timeout)
            if (reference.returncode, reference.stdout, reference.stderr) != outcome:
                raise OrbitError("native and translated program output/exit status disagree")
            if index >= warmup:
                native_samples.append(native_wall)
                native_cpu_samples.append(native_cpu)
    phases = samples[0]["timings"]
    result = {
        "schema": 1,
        "mode": "cold-translation-cache/fresh-process",
        "translation_mode": mode,
        "runs": runs,
        "warmup": warmup,
        "workload": {"path": path, "bytes": len(workload),
                     "sha256": hashlib.sha256(workload).hexdigest()},
        "implementation_sha256": implementation.hexdigest(),
        "outcome": {"exit_code": expected[0],
                    "stdout_sha256": hashlib.sha256(expected[1]).hexdigest(),
                    "stderr_sha256": hashlib.sha256(expected[2]).hexdigest()},
        "clock": {"name": "perf_counter_ns", "resolution_seconds": get_clock_info("perf_counter").resolution},
        "host": {"system": platform.system(), "machine": platform.machine(),
                 "python": platform.python_version()},
        "orbit_process_wall": summary([s["process_wall_ns"] for s in samples]),
        "pipeline": {phase: summary([s["timings"][phase] for s in samples]) for phase in phases},
        "samples": samples,
    }
    if native:
        result["native_process_wall"] = summary(native_samples)
        result["native_samples_ns"] = native_samples
        result["native_cpu_samples_ns"] = native_cpu_samples
        result["process_wall_ratio"] = (
            result["orbit_process_wall"]["median_ns"] / result["native_process_wall"]["median_ns"]
        )
    return result
