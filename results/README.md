# Saved measurements

This index points to local archives. Generated campaigns, binaries, and wheels
are kept outside Git; the linked archives are not present in a fresh checkout.

[ORBIT 1.3.0 versus 1.2.0](release-v1.3.0-20261125T151311Z/comparison.md).
Guest and ORBIT instruction counts were unchanged. `stream` cache lookups fell
from 8,455 to 27.

- Block-linking trials: [first pass](release-v1.3.0-links-on-20261125T151005Z-1/comparison.md),
  [second pass](release-v1.3.0-links-on-20261125T151015Z-2/comparison.md)
- [Same-source Rust `stream` with links off/on](link-ablation-v1.3.0-20261125T151136Z/comparison.md)
- [Shadow branch-predictor accuracy](campaign-branch-prediction-20261125T150406Z/comparison.md)
- [Offline-built 1.3.0 wheel](wheel-v1.3.0-20261125T151230Z/orbit_isa-1.3.0-py3-none-any.whl)

[ORBIT 1.2.0 versus 1.1.0](release-v1.2.0-20261125T083919Z/comparison.md)

24 measured fresh-process runs. Branch lowering reduces ORBIT steps by 8.1% on
`mix64` and 6.3% on `stream`, with no change to the x86 instruction counts.

- [Before/after `stream` block profiles](profile-v1.2.0-20261125T083910Z/comparison.txt)
- [Offline-built 1.2.0 wheel](wheel-v1.2.0-20261125T083910Z/orbit_isa-1.2.0-py3-none-any.whl)

[Rust execution loop versus Python](campaign-20261125T065822572601357Z/NOTES.md)

Five scalar guests and 50 measured fresh-process runs, with byte-for-byte
validation and the same `optimized` x86 translation for both engines.

[ORBIT 1.0: larger x86-64 workload and coverage campaign](campaign-20261125T061258323404984Z/NOTES.md)

Five scaled scalar workloads, 75 measured ORBIT runs, and 829,260 dynamic guest
instructions per suite. The report separates scalar timings, individual x86
feature coverage, and native-only numerical workloads.

[ORBIT 1.0: eight ELFs, three modes](campaign-20261125T060521421885Z/comparison.md)

168 measured fresh-process, cold-cache runs with native output and status checks.
All six v0.4-beta ELFs emit byte-identical ORBIT blocks in all three modes.

- [Release verification and reproduction notes](campaign-20261125T060521421885Z/NOTES.md)
- [Phase timings](campaign-20261125T060521421885Z/summary.md) and [instruction expansion](campaign-20261125T060521421885Z/matrices/expansion.csv)
- [Local 1.0.0 wheel](campaign-20261125T060521421885Z/artifacts/orbit_isa-1.0.0-py3-none-any.whl)

[v0.4-beta: guest shifts, six workloads, three modes](campaign-20261125T054901896357Z/comparison.md)

126 measured fresh-process, cold-cache runs with native output and status checks.
All five v0.3-beta workloads emit byte-identical ORBIT code in every mode.

- [Phase timings and native comparisons](campaign-20261125T054901896357Z/summary.md)
- [Verification and reproduction notes](campaign-20261125T054901896357Z/NOTES.md)
- [80-test conformance log](campaign-20261125T054901896357Z/benchmarks/conformance.log)
- [Local v0.4-beta wheel](campaign-20261125T054901896357Z/artifacts/orbit_isa-0.4.0b1-py3-none-any.whl)

[v0.3-beta: wide multiplication, five workloads, three modes](campaign-20261125T053233432981Z/comparison.md)

105 measured fresh-process, cold-cache runs with native output and status checks.
All four v0.2-beta workloads emit byte-identical ORBIT code in every mode.

- [Phase timings and native comparisons](campaign-20261125T053233432981Z/summary.md)
- [Verification and reproduction notes](campaign-20261125T053233432981Z/NOTES.md)
- [73-test conformance log](campaign-20261125T053233432981Z/benchmarks/conformance.log)
- [Local v0.3-beta wheel](campaign-20261125T053233432981Z/artifacts/orbit_isa-0.3.0b1-py3-none-any.whl)

[v0.2-beta: four workloads, three modes](campaign-20261123T111347397876Z/comparison.md)

Adds the GCC multiplication example; 84 measured fresh-process/cold-cache samples,
with native output/status checks on every invocation. This is a capability increment,
not a claim of new release-over-release speedups. The three older ELF workloads
are byte-identical to the previous campaign.

- [Verification and reproduction notes](campaign-20261123T111347397876Z/NOTES.md)
- [Old/new source regression check, 21 runs per case](campaign-20261123T111347397876Z/benchmarks/revision-comparison-21.md)
- [67-test conformance log, executed from the archived source snapshot](campaign-20261123T111347397876Z/benchmarks/conformance.log)
- [Local beta wheel](campaign-20261123T111347397876Z/artifacts/orbit_isa-0.2.0b1-py3-none-any.whl)

[Lazy flags and block-translation comparison](campaign-20261123T083804371705Z/comparison.md)

Three modes, three workloads, seven measured cold-cache runs per case. Mode order
rotates per round; each result is checked against native execution. Includes a
flag-heavy control, not just the original assembly/C loops. Raw reports and source
snapshots are in the same archive. For fresh mode comparisons, see the
[benchmark guide](../benchmarks/README.md#compare-translation-modes).

[Initial measured baseline](campaign-20261123T081257400953Z/summary.md)

The archive contains raw reports, workload/source snapshots and hashes, environment
and compiler metadata, per-sample wall/user/system CPU measurements, generated CSV
and Markdown tables, an optional rendered plot, and adaptive native batches.

Regenerate reports with `python3 -m orbit bench`; regenerate the archive and its
derived tables/plot with `tools/archive_benchmarks.py`. See `../benchmarks/README.md`
for commands and the warning about direct native execution of trusted binaries only.
