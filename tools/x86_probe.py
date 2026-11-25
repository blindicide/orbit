#!/usr/bin/env python3
"""Run trusted x86 feature probes and a sustained native vector workload."""

import argparse
from collections import Counter, defaultdict
import csv
import json
import math
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys

from x86_breadth import FLAGS, ROOT, checked, launch, native_batch, sha, write
from probes import ROWS, TEMPLATE
from orbit.elf import load_elf
from orbit.errors import OrbitError
from orbit.memory import Memory
from orbit.runtime import MODES
from orbit.x86 import decode_x86


def observation(command):
    run, _, _ = launch(command, 10)
    return {"status": run.returncode, "stdout_hex": run.stdout.hex(),
            "stderr": run.stderr.decode("utf-8", errors="backslashreplace")}


def probe_fields():
    for line in ROWS.strip().splitlines():
        name, category, flags, setup, subject, observe = line.split("|")
        prepare = ""
        if ";" in subject and not subject.startswith(".byte "):
            prepare, subject = subject.rsplit(";", 1)
        yield name, category, flags.split(), TEMPLATE.format(setup=setup, prepare=prepare, subject=subject, observe=observe)


def blocked(out):
    match = re.fullmatch(r"orbit: x86 pc (0x[\da-f]+): (unsupported [^\n]+|[^\n]+ are unsupported|"
                         r"only TEST is supported in the F7 group)\n", out["stderr"])
    if out["status"] == 2 and not out["stdout_hex"] and match:
        return int(match[1], 16), match[2]
    return None


def classify(out, native, pcs, category):
    if out["status"] == 0:
        if len(out["stdout_hex"]) != 16 or out["stderr"]:
            return "unexpected_result"
        return "unverified_native" if native is None else "match" if out == native else "mismatch"
    rejection = blocked(out)
    if not rejection:
        return "unexpected_result"
    pc, _ = rejection
    if pcs["subject_begin"] <= pc < pcs["probe_end"]:
        return "unsupported_service" if category == "Linux services" else "unsupported_subject"
    if pcs["probe_begin"] <= pc < pcs["subject_begin"]:
        return "unsupported_feature_setup"
    return "unsupported_harness"


def decode_subject(data, pcs):
    memory = Memory()
    load_elf(data, memory)
    pc = pcs["subject_begin"]
    size = pcs["probe_end"] - pc
    raw = memory.fetch(pc, size).hex()
    try:
        decoded = decode_x86(memory.fetch, pc)
    except OrbitError as exc:
        return {"bytes": raw, "decoded": False, "diagnostic": str(exc)}
    assert decoded.end == pcs["probe_end"], (pcs, decoded)
    return {"bytes": raw, "decoded": True, "name": decoded.name}


def coverage(dest, cpu_flags):
    details = dest / "workloads/probes"
    details.mkdir()
    rows = {}
    for name, category, required, source in probe_fields():
        src, elf, dis = (details / (name + suffix) for suffix in (".S", ".elf", ".objdump"))
        src.write_text(source)
        build = [*FLAGS, str(src), "-o", str(elf)]
        subprocess.run(build, check=True, timeout=10)
        dis.write_bytes(subprocess.check_output(["objdump", "-d", elf]))
        pcs = {fields[2]: int(fields[0], 16) for line in subprocess.check_output(["nm", elf], text=True).splitlines()
               if len(fields := line.split()) == 3 and fields[2] in ("probe_begin", "subject_begin", "probe_end")}
        native = None
        missing = sorted(set(required) - cpu_flags)
        if not missing:
            native = observation([str(elf)])
            if native["status"] or len(native["stdout_hex"]) != 16 or native["stderr"]:
                raise RuntimeError(f"native probe {name} failed: {native}")
            assert observation([str(elf)]) == native, name
        translated = {}
        for mode in MODES:
            run = observation([sys.executable, "-B", "-m", "orbit", "run", str(elf), "--mode", mode])
            translated[mode] = {**run, "classification": classify(run, native, pcs, category)}
        kinds = {r["classification"] for r in translated.values()}
        if len(kinds) != 1 or kinds & {"unexpected_result", "mismatch", "unsupported_harness"}:
            raise RuntimeError(f"unexpected probe {name}: {translated}")
        data = elf.read_bytes()
        rows[name] = {"category": category, "required_flags": required, "missing_flags": missing, "addresses": pcs,
                      "native": native, "orbit": translated, "build": build, "source_sha256": sha(src.read_bytes()),
                      "elf_sha256": sha(data), "subject_decode": decode_subject(data, pcs)}
    write(dest / "coverage.json", rows)
    tab = defaultdict(Counter)
    columns = ("match", "unsupported_subject", "unsupported_feature_setup", "unsupported_service", "unverified_native")
    with (dest / "matrices/coverage.csv").open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("probe", "category", "host_executed", "classification_all_modes", "subject_pc", "subject_hex",
                         "direct_decode", "first_rejection_pc", "diagnostic", "native_output_hex", "elf_sha256"))
        for name, row in rows.items():
            result = row["orbit"]["optimized"]
            kind = result["classification"]
            tab[row["category"]][kind] += 1
            reject = blocked(result)
            decode = row["subject_decode"]
            writer.writerow((name, row["category"], row["native"] is not None, kind, hex(row["addresses"]["subject_begin"]),
                             decode["bytes"], decode["name"] if decode["decoded"] else decode["diagnostic"],
                             hex(reject[0]) if reject else "", reject[1] if reject else "",
                             row["native"]["stdout_hex"] if row["native"] else "", row["elf_sha256"]))
    table = ["# Selected x86-64 forms: coverage, not timing", "",
             "Classes agree across all three ORBIT modes. Native checks are required before counting matches.",
             "Feature setup rejection means ORBIT never reached the named instruction. The CSV includes both first rejection",
             "and a separate decode-only check of the named instruction; decode is not execution.",
             "Each row in the matrix checks one chosen input and output observation, not the whole instruction family.", "",
             "| Category | Match | Subject rejected | Feature setup rejected | Service rejected | No native verification for successful ORBIT |",
             "|---|---:|---:|---:|---:|---:|"]
    total = sum(tab.values(), Counter())
    for category, counts in [*tab.items(), ("Total", total)]:
        table.append("| " + " | ".join([category, *(str(counts[k]) for k in columns)]) + " |")
    (dest / "coverage.md").write_text("\n".join(table) + "\n")
    print(f"{len(rows)} probes, {sum(row['native'] is not None for row in rows.values())} executed natively: {dict(total)}", flush=True)


def modern(dest, cpu_flags, runs):
    if not {"avx", "avx2", "fma"} <= cpu_flags:
        raise RuntimeError("the sustained workload requires host AVX2/FMA")
    src = ROOT / "benchmarks/x86-breadth/modern.c"
    records = {}
    for vector in (False, True):
        name = "fma-avx2" if vector else "fma-scalar"
        elf = dest / "workloads" / name
        passes = 200000
        flags = ["-march=x86-64", "-mavx2", "-mfma", "-mprefer-vector-width=256"] if vector else ["-march=x86-64", "-fno-tree-vectorize", "-ffp-contract=off"]
        command = [*FLAGS, "-O3", "-ffreestanding", "-fno-pie", "-fno-stack-protector", "-fcf-protection=none",
                   *flags, f"-DPASSES={passes}", str(src.relative_to(ROOT)), "-o", str(elf)]
        subprocess.run(command, check=True, timeout=20)
        dis = subprocess.check_output(["objdump", "-d", elf], text=True)
        (dest / "benchmarks" / f"{name}.disassembly.txt").write_text(dis)
        assert bool(re.search(r"\bvfmadd\w*pd\b.*%ymm", dis)) == vector
        assert vector or all(re.search(r"\b" + mnemonic + r"\b", dis) for mnemonic in ("mulsd", "addsd"))
        out = (passes * (4096 // 32) * sum((1+i) * (1+i%16) for i in range(32))).to_bytes(8, "little")
        translated = {mode: observation([sys.executable, "-B", "-m", "orbit", "run", str(elf), "--mode", mode])
                      for mode in MODES}
        assert all(blocked(r) for r in translated.values())
        records[name] = {"build": command, "passes": passes, "elements": 4096, "expected_hex": out.hex(),
                         "elf_sha256": sha(elf.read_bytes()), "orbit": translated, "samples": []}
    for index in range(runs + 1):
        names = list(records)
        for name in (names if index % 2 == 0 else names[::-1]):
            rec = records[name]
            sample = checked([str(dest / "workloads" / name)], bytes.fromhex(rec["expected_hex"]))
            rec["samples"].append({**sample, "warmup": index == 0})
    lines = ["# Native-only numerical workload", "", "Identical input and exact output for each build. Full fresh-process medians. No ORBIT timing.", "",
             "| Build | Updates per run | Process ms | Million updates/s | ORBIT outcome (all modes) |",
             "|---|---:|---:|---:|---|"]
    for name, r in records.items():
        wall = statistics.median(s["wall_ns"] for s in r["samples"] if not s["warmup"])
        assert math.isfinite(wall) and wall > 0
        # Use adaptive batches as supplemental data if process invocations are too short.
        if min(s["wall_ns"] for s in r["samples"] if not s["warmup"]) < 100_000_000:
            r["native_batches"] = native_batch(str(dest / "workloads" / name), bytes.fromhex(r["expected_hex"]), runs)
        updates = r["passes"] * r["elements"]
        diag = r["orbit"]["optimized"]["stderr"].strip()
        lines.append(f"| {name} | {updates:,} | {wall / 1e6:.3f} | {updates * 1000 / wall:.2f} | `{diag}` |")
    write(dest / "modern.json", records)
    (dest / "modern.md").write_text("\n".join(lines) + "\n")
    print("Native-only scalar FP and AVX2/FMA workload verified and measured", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    if not 1 <= args.runs <= 50:
        parser.error("runs must be 1..50")
    dest = args.archive.resolve()
    cpu_flags = set.intersection(*(set(line.split(":", 1)[1].split()) for line in Path("/proc/cpuinfo").read_text().splitlines()
                                   if line.startswith("flags")))
    manifest = json.loads((dest / "manifest.json").read_text())
    env = json.loads((dest / "environment.json").read_text())
    for name, digest in env["source_sha256"].items():
        if name.startswith("orbit/") and sha((ROOT / name).read_bytes()) != digest:
            raise RuntimeError(f"interpreter changed since scalar measurements: {name}")
    env["common_linux_cpu_flags"] = sorted(cpu_flags)
    for name in ("tools/x86_probe.py", "tools/verify_x86_breadth.py",
                 "benchmarks/x86-breadth/probes.py", "benchmarks/x86-breadth/modern.c", "benchmarks/x86-breadth/README.md"):
        shutil.copyfile(ROOT / name, dest / "sources" / name)
        env["source_sha256"][name] = sha((ROOT / name).read_bytes())
    coverage(dest, cpu_flags)
    modern(dest, cpu_flags, args.runs)
    manifest.update(probe_count=len(list(probe_fields())), modern_runs=args.runs, modern_warmups=1)
    write(dest / "manifest.json", manifest)
    write(dest / "environment.json", env)


if __name__ == "__main__":
    main()
