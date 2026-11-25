# Initial correctness-first performance baseline

The adjacent JSON reports contain seven fresh-process samples per workload, after
one discarded host-cache warmup, with cold translation caches throughout. Native
Linux x86-64 reference execution checks stdout, stderr, and exit status on every run.

Reproduce from the project directory using the README's compiler commands, then:

```sh
python3 -m orbit bench /tmp/opencode/orbit-sum-asm --mode reference --runs 7 --warmup 1 --native --json
python3 -m orbit bench /tmp/opencode/orbit-sum-c --mode reference --runs 7 --warmup 1 --native --json
```

The assembly build uses `examples/sum.S` and the output name `orbit-sum-asm`.
The C build uses the exact C compiler flags documented in the project README.
Check workload SHA-256 before comparing translator implementations; a different
compiler can change the guest instruction stream. Implementation hashes cover
package Python files, not tests, documentation, Python itself, or GCC.
These historical reports predate mode selection. Current `reference` keeps the
same eager lowering, but exact old-source replay uses the source snapshot in the
initial archive; package hashes intentionally differ after optimizations.

These are tiny deterministic correctness workloads, not a representative application
suite. Results reflect a Python reference interpreter with single-guest-instruction
fragments and eagerly materialized flags. Process-wall ratios include Python
startup and are **not** estimates of physical ORBIT hardware performance.

For a timestamped archive with source/workload snapshots, environment metadata,
CSV tables, raw timing/CPU records, and an optional matplotlib plot:

```sh
python3 tools/archive_benchmarks.py benchmarks/baseline-sum-asm.json benchmarks/baseline-sum-c.json --native-batching
```

`--native-batching` directly executes the trusted workload paths. It doubles native
batch sizes until each measured sample spans at least 100 ms, checks every invocation
against translated output/status, and records raw wall/user/system measurements.
The interpreter and benchmark command do not require matplotlib; only the optional
archive plot does. Archives live under `results/campaign-<UTC timestamp>/`.

For current reference/lazy/optimized comparisons, use `tools/compare_modes.py`
(commands in the project README). It rotates mode order per round and generates
tables from raw samples rather than comparing today's runtime to an old machine
timing. The initial baseline files are retained unchanged.

`v0.2-beta-v1/` contains the four-workload local beta comparison, including the
new C multiplication example. Its complete archive and old/new regression checks
are linked from `../results/README.md`. Compare modes within that campaign; do not
attribute differences between historical wall times to the ISA additions.

`v0.3-beta-v1/` reuses all four v0.2-beta ELFs and adds `orbit-multiply64`.
The [wide-multiply archive](../results/campaign-20261125T053233432981Z/NOTES.md)
includes the native comparisons, exact emission checks, and reproduction steps.

`v0.4-beta-v1/` reuses all five v0.3-beta ELFs and adds `orbit-bitpack`.
The [shift archive](../results/campaign-20261125T054901896357Z/NOTES.md) includes raw
timings, native comparisons, exact emission checks, and reproduction steps.

`v1.0-final/` reuses all six v0.4-beta ELFs and adds GCC and Clang builds of
`weighted16.c`. See the [1.0 archive](../results/campaign-20261125T060521421885Z/NOTES.md).
