# Benchmarking ORBIT

Run these commands from the repository root on Linux x86-64 with Python 3.11+,
GCC, and a linker. Use the same host, compiler, guest ELF, and execution limits
when comparing runs. The example workloads are small and deterministic, not a
representative application suite.

## Measure a guest

```sh
work=$(mktemp -d)
gcc -nostdlib -static -no-pie -Wl,--build-id=none examples/sum.S -o "$work/sum"
python3 -m orbit bench "$work/sum" --runs 7 --warmup 1 --native --json > "$work/sum.json"
```

Every sample starts a fresh process with an empty software translation cache.
Warmup can warm host caches, but translated code does not survive between samples.
Process wall time includes Python startup and teardown. Pipeline time excludes
those and separates loading, translation, execution, guest services, and dispatch.
JSON also records hashes, instruction counts, and code-cache statistics.

`--native` runs the ELF directly and checks stdout, stderr, and exit status
against ORBIT. **Use it only with trusted binaries; direct execution is not
sandboxed.** Omit the option for ORBIT-only timing. Tiny programs can be
startup-dominated; these times are not estimates of hardware cycles.

## Compare translation modes

```sh
python3 tools/compare_modes.py "$work/sum" --output "$work/modes" --runs 7 --native
```

[`compare_modes.py`](../tools/compare_modes.py) rotates the order of `reference`,
`lazy`, and `optimized` each round, verifies matching outcomes, and saves the
raw reports alongside `comparison.md`. The output directory must be new.

## Compare against the previous version

Before tagging a version bump, run the short release check. It needs Git history
with the previous version tag and a Rust toolchain; it builds both versions' Rust
libraries offline. The v1.4.0 release check compared against v1.3.0; this example
shows the baseline for the next release. The candidate is the current source tree.

```sh
python3 -B tools/bench_release.py v1.4.0 --rounds 3 --output results/release-check
```

Replace `v1.4.0` with the actual previous tag for a future release, and use a new
output path on each run. [`bench_release.py`](../tools/bench_release.py) checks
two scalar workloads against independent oracles and records three alternating,
paired fresh-process samples per engine after warmup. Treat small timing changes
as signals to recheck, not as performance claims.

For a larger workload suite, see the [x86-64 breadth campaign](x86-breadth/README.md).
The [historical results index](../results/README.md) describes earlier local runs;
generated reports, binaries, and archives are not included in a fresh checkout.
