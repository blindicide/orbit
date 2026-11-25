# ORBIT

**Objectively Reduced Binary Instruction Table** — a theoretical modern 64-bit
CPU, validated through emulation and an x86-64 software translation layer.

ORBIT retains the [frozen 1.0 scalar ISA](docs/ISA-1.0.md) and comes with a native assembler,
disassembler, and interpreter. Separately, existing GCC/Clang can compile supported
freestanding guests to x86-64. The translator emits actual
ORBIT instruction bytes, and the reference interpreter executes those bytes.
No native ORBIT GCC backend is required, and guest arithmetic is not delegated to
the host's x86 execution engine.

## Compatibility

- **31 mandatory native opcodes.** The original 22 encodings are unchanged. The
  base adds signed/unsigned division and remainder, scaled indexed address
  calculation and memory transfers, a memory-source add, and register-indirect jump.
- The tools support a simple flat image. There is no native ELF ABI or operating
  system contract. The guest translator adds 16-bit-source extension moves,
  register `CMOVcc`, and memory-source two-operand `IMUL` at 32 and 64 bits.
- [Local verification and benchmarks](results/README.md). This is a local release,
  not general Linux/x86 compatibility or a published package.

## Run native ORBIT

From this directory, using Python 3.11+:

```sh
python3 -m orbit asm examples/checksum.orb -o /tmp/opencode/checksum.bin
python3 -m orbit disasm /tmp/opencode/checksum.bin
python3 -m orbit native /tmp/opencode/checksum.bin
```

`native` returns JSON at `TRAP`. The checksum example runs 52 instructions and
leaves sum 34 in `r6`, quotient 3 in `r9`, and remainder 4 in `r10`.

### Optional ORBIT-SXS

[ORBIT-SXS (SHA eXtension set)](docs/ISA-SXS-1.0.md) provides four register-only
SHA-256 helpers: two for the rounds and two for the message schedule. They are
not a full hash implementation. The base decoder still rejects these encodings.

```sh
python3 -m orbit asm --ext sxs examples/sxs.orb -o /tmp/opencode/sxs.bin
python3 -m orbit disasm --ext sxs /tmp/opencode/sxs.bin
python3 -m orbit native --ext sxs /tmp/opencode/sxs.bin
```

Use `--ext sxs` at each step. The example leaves the four results in `r1`–`r4`.
With `--engine rust`, rebuild the library for SXS support; an older library still
runs base programs. The freestanding x86 workflow does not emit SXS instructions.

## Run x86-64 guests

Requires Python 3.11+. The package itself uses only the standard library. Building
these examples requires a compiler targeting Linux x86-64; the interpreter does not.

From this directory:

```sh
gcc -nostdlib -static -no-pie -Wl,--build-id=none examples/sum.S -o /tmp/opencode/orbit-sum
python3 -m orbit run /tmp/opencode/orbit-sum --stats-json
```

Expected guest output: `ORBIT: sum(1..100) = 5050`, exit status 0.
Use another output directory if `/tmp/opencode` is not available.

There is also a C example compiled by unmodified GCC:

```sh
gcc -O2 -nostdlib -static -no-pie -fno-stack-protector -fcf-protection=none -fno-asynchronous-unwind-tables -Wl,--build-id=none examples/sum.c -o /tmp/opencode/orbit-sum-c
python3 -m orbit run /tmp/opencode/orbit-sum-c --stats-json
```

It exits with status 0 on success and prints nothing. Other compiler versions may
select instructions outside the initial subset; unsupported operations fail loudly.

The multiplication example keeps the multiply itself in C, hiding the loop factor
from the optimizer with an empty inline-assembly barrier:

```sh
gcc -O2 -nostdlib -static -no-pie -fno-stack-protector -fcf-protection=none -fno-asynchronous-unwind-tables -Wl,--build-id=none examples/multiply.c -o /tmp/opencode/orbit-multiply
python3 -m orbit run /tmp/opencode/orbit-multiply --stats-json
```

Expected output: `ORBIT: weighted sum = 15150`, exit status 0. The test verifies
that the compiled program actually executes supported 32-bit IMUL instructions.

The wide multiplication example uses both immediate encodings and checks signed
64-bit overflow in its loop:

```sh
gcc -nostdlib -static -no-pie -Wl,--build-id=none examples/multiply64.S -o /tmp/opencode/orbit-multiply64
python3 -m orbit run /tmp/opencode/orbit-multiply64 --stats-json
```

Expected output: `ORBIT: 64-bit weighted sum = 1954350`, exit status 0.

The bit-packing example combines CL shifts with immediate shifts and a signed field extraction:

```sh
gcc -nostdlib -static -no-pie -Wl,--build-id=none examples/bitpack.S -o /tmp/opencode/orbit-bitpack
python3 -m orbit run /tmp/opencode/orbit-bitpack --stats-json
```

Expected output: `ORBIT: bit packing and signed extraction OK`, exit status 0.

The weighted-sample fixture uses compiler-generated 16-bit-source sign extension,
memory-source multiplication, and a conditional move. Either `gcc` or `clang`
can build it with these flags on Linux x86-64:

```sh
gcc -O1 -mtune=silvermont -fno-unroll-loops -ffreestanding -fno-pie -nostdlib -static -fno-stack-protector -fcf-protection=none -fno-asynchronous-unwind-tables -Wl,--build-id=none examples/weighted16.c -o /tmp/opencode/orbit-weighted16
python3 -m orbit run /tmp/opencode/orbit-weighted16 | od -An -tx1
```

Expected bytes: `4b 07 00 00` (1867 in little-endian), guest exit status 0. The
tuning option is retained for reproducing the original fixture bytes. ORBIT 1.1
supports `INC` and tests this fixture with both compilers without that tuning.

### Build a freestanding C program

On Linux x86-64, `orbit cc` uses GCC (default) or Clang to build one or more C
sources into a static ELF. Use `orbit` in place of `python3 -m orbit` if installed.

```sh
python3 -m orbit cc --compiler gcc -O2 examples/stats.c -o /tmp/orbit-stats
printf '%s\n' '-5 +20 4 -7' | python3 -m orbit run --stdin /tmp/orbit-stats
```

The example prints `count=4`, `min=-7`, `max=20`, and `avg=3` on separate lines.
It reads up to 65,536 signed 32-bit decimal integers separated by ASCII whitespace
(large runs need higher instruction budgets). It uses an exact sum and rounds
the average toward zero. Empty input prints `count=0`; invalid input reports an
error and exits 1. The same ELF runs directly on Linux x86-64 or with `--engine rust`.

The stdin-only [`wc` demo](examples/wc.c) prints lines, words, and bytes, in that
order. It counts newline bytes and splits words on the six ASCII whitespace
characters, even when a word crosses a buffer refill. Large inputs can require
higher `--max-guest-steps` and `--max-orbit-steps` budgets.

```sh
python3 -m orbit cc --compiler clang -O2 examples/wc.c -o /tmp/orbit-wc
printf 'one two\nthree\n' | python3 -m orbit run --stdin /tmp/orbit-wc
# 2 3 14
```

The startup shim calls `int main(int argc, char **argv)` and uses the return
value as the exit status. `#include "orbit.h"` provides `puts()` (0 on success,
-1 on error), `orbit_getchar()` (a byte, `ORBIT_EOF`, or `ORBIT_IO_ERROR`), and
`orbit_write()` for stdout or stderr. This is not a libc or general C toolchain:
there is no dynamic linking, and programs must stay within the documented
[guest instruction profile](docs/X86-64-PROFILE.md). For example, runtime
integer division with 32-bit operands is supported, but 64-bit division is not.

### Arguments, stdin, and translation diagnostics

The freestanding [byte filter](examples/filter.c) removes a byte named by its
first argument. The example has its own entry shim; no C runtime is needed.

```sh
gcc -O2 -ffreestanding -fno-pie -nostdlib -static -fno-stack-protector \
    -fcf-protection=none -fno-unroll-loops -fno-tree-vectorize \
    -fno-asynchronous-unwind-tables -Wl,--build-id=none \
    examples/filter.c examples/filter-start.S -o /tmp/opencode/orbit-filter
printf 'a-b-c\n' | python3 -m orbit run /tmp/opencode/orbit-filter --arg=- --stdin
printf 'a-b-c\n' | python3 -m orbit explain /tmp/opencode/orbit-filter --arg=- --stdin --json
```

For Clang, use `clang` and replace `-fno-tree-vectorize` with
`-fno-vectorize -fno-slp-vectorize`. The first command that runs the guest prints
`abc`. Repeat `--arg=VALUE` for extra arguments; `--argv0` can override the guest
program name. Without either flag, the existing `argc=0` default remains.
`--stdin` buffers host stdin to EOF (max 1 MiB) before running the guest; without it
guest stdin starts at EOF. It isn't interactive and does not grant guest file access.

`explain` runs the guest with the same limits, mode and engine as `run`. It shows
decoded x86 beside the actual emitted ORBIT blocks and reports counts for
successful block executions. Failure reports include the guest PC and bytes read
by the decoder when available. Guest stdout and stderr are included in the report
(hex in JSON), not mixed into the diagnostic stream. A runtime failure returns 2;
otherwise the command returns the guest's exit status. Use ordinary `run` for timing.

`trace` shows the last N committed x86 instructions (16 by default, 1–4096
allowed), their next PCs, and changes to general-purpose registers. The faulting
instruction is reported separately, with the decoded form when available. Trace
uses single-instruction commits in every mode, so its ORBIT step counts and
performance can differ from `run`. `--json` retains numeric PCs and the captured
guest output. `explain` and `trace` show `function+offset` when ELF function symbols
are usable and hex addresses otherwise; they do not require DWARF.

```sh
python3 -m orbit cc examples/trace_fault.c -o /tmp/orbit-fault
python3 -m orbit trace --last 4 /tmp/orbit-fault
# stopped at x86 read_word+0x0 [8b07] mov.32 rax, [rdi]: r access fault at 0x1000
```

`python3 -m orbit explain PROGRAM --predict-branches --json` scores two predictors
on committed guest conditional branches: a static backward-taken/forward-not-taken
rule (including self-loops as taken), and a two-bit saturating counter per guest
branch address, starting weakly not taken on each run. JSON includes total and
per-address miss counts. Branches whose target is also their fallthrough are
counted separately because their direction can't be inferred from the next PC.
This is a shadow predictor: it neither executes speculatively nor speeds up the
guest or measures the host CPU's branch predictor.

Optimized mode uses cached block links by default. Once a block commits, ORBIT
can reuse its first resolved successor if the actual guest PC matches, avoiding
a translation-cache lookup. Each link is specific to the predecessor's flag
representation; budgets, syscalls and rollback still apply block by block.
Use `run --no-link-blocks` or `explain --no-link-blocks` to disable linking.

## Optional Rust execution engine

Python is still the default and the correctness reference. On Linux x86-64 with
CPython, build the dependency-free alternative offline and point ORBIT to the
resulting local library:

```sh
cargo build --offline --locked --release --manifest-path rust/Cargo.toml
export ORBIT_RUST_LIB="$PWD/rust/target/release/liborbit_loop.so"
python3 -m orbit native /tmp/opencode/checksum.bin --engine rust
python3 -m orbit run /tmp/opencode/orbit-sum --mode optimized --engine rust --stats-json
python3 -m unittest tests.test_rust_engine -v
```

`--engine rust` is independent of the x86 translation mode. It replaces only
the ORBIT fetch/decode/execute loop, not the loader, translator, dispatcher, or
Linux service shim. Rust reads the same bytecode and returns pending stores to
Python for commit or rollback. There is no JIT; the engine choice does not change
the selected ISA or x86 guest profile. Use only a trusted local library; it runs
inside the Python process.
The library is not bundled or needed when running the Python engine.

## Benchmark

Before each version bump is tagged, run the short release comparison against the
previous tag. It times two scaled scalar workloads, with one warmup and three
alternating pairs per engine. It builds both Rust libraries offline, checks native
and translated output against independent oracles, and saves process times,
pipeline phases, instruction counts, and source hashes locally:

```sh
python3 -B tools/bench_release.py v1.2.0 --output results/release-v1.3.0-NEW
```

The release benchmark is a quick regression check, not a replacement for the
full campaign. Small timing differences need more samples before drawing conclusions.

```sh
python3 -m orbit bench /tmp/opencode/orbit-sum --runs 7 --warmup 1
python3 -m orbit bench /tmp/opencode/orbit-sum --runs 7 --warmup 1 --json > /tmp/opencode/orbit-benchmark.json
```

On a Linux x86-64 host, **for a trusted executable only**, add `--native` to execute
it directly as a reference and check that output and exit status agree:

```sh
python3 -m orbit bench /tmp/opencode/orbit-sum --runs 7 --warmup 1 --native
```

Native reference execution is **not sandboxed**. Neither the interpreter nor its
loader has been audited as a security boundary for hostile inputs.

Measurements use `perf_counter_ns` and report:

- **Process wall:** the entire child invocation, including Python startup, imports,
  file I/O, the execution pipeline, report/output writing, and process teardown.
- **Pipeline total:** loading + cold translation + interpretation + environment
  services + dispatch/transaction overhead. Excludes file I/O and Python startup.
- **Load:** ELF validation, memory/cache allocation, and initial guest state.
- **Translation:** x86 decoding, lowering, encoding, and code-cache installation.
- **Execution:** execution of emitted ORBIT instructions, including trap decoding.
- **Services:** the minimal Linux syscall shim; output is captured, not timed as
  real device I/O.
- **Dispatch:** remaining pipeline overhead, including translation-cache lookups,
  register snapshots, and guest-instruction transaction handling.
- Dynamic guest/ORBIT instruction counts, unique translations, cache hits, and
  emitted code bytes; dynamic instruction expansion and cached code byte expansion.
- User/system CPU time for the pipeline and complete child processes on POSIX;
  `null` on platforms without `getrusage`. CPU accounting has OS-dependent resolution.

Every sample uses a **fresh process and empty translation cache**. Warmup samples
can warm host filesystem/process caches, but do not retain translated code.
JSON includes workload/implementation hashes, every sample, and min/median/max times.
The implementation hash covers package Python sources, not the entire toolchain.
Per-phase medians need not
sum to the median total. Native and ORBIT process measurements use the same outer
subprocess boundary; native-versus-ORBIT ratios are not hardware cycle estimates.

Tiny examples are startup-dominated. Compare identical workloads and limits on the
same host, inspect phase timings as well as totals, and retain raw samples. This
Python reference interpreter establishes a correctness baseline, not competitive
translator performance.

### Optimization comparisons

`run` and `bench` accept `--mode reference`, `--mode lazy`, or `--mode optimized`
(the default). The reference preserves eager flags and singleton fragments; lazy
adds demand-driven flags with three reusable flag-cache registers; optimized also
coalesces nonfaulting instructions into blocks of up to 32. Faulting operations
stay singleton, and tight instruction budgets trigger singleton fallback.

```sh
python3 -m orbit bench /tmp/opencode/orbit-sum --mode reference --runs 7
python3 -m orbit bench /tmp/opencode/orbit-sum --mode optimized --runs 7
```

For an interleaved comparison on trusted binaries, rotating mode order per round:

```sh
gcc -nostdlib -static -no-pie -Wl,--build-id=none examples/flags.S -o /tmp/opencode/orbit-flags
python3 tools/compare_modes.py /tmp/opencode/orbit-sum /tmp/opencode/orbit-sum-c /tmp/opencode/orbit-flags /tmp/opencode/orbit-multiply /tmp/opencode/orbit-multiply64 /tmp/opencode/orbit-bitpack --output /tmp/opencode/orbit-comparison --runs 7 --native
```

The output directory must be new. `--native` directly executes the selected trusted
binaries; omit it when unavailable. The third workload intentionally has many flag
consumers, rather than measuring only favorable loop cases. Raw reports retain
workload/implementation/output hashes and actual mode order. The tool generates
the comparison table from those records; it rejects inconsistent outcomes.
`tools/archive_benchmarks.py` can archive the resulting `*-reference.json`,
`*-lazy.json`, and `*-optimized.json` files and regenerate the comparison.

Stats schema 2 separately records block dispatches, cache lookups/hits, and emitted flag
evaluation sites in executed blocks (including both CL shift paths). `link_hits` counts
dispatch lookups avoided by following a link. Guest instruction counts remain comparable
across modes. RSS high-water
marks are also recorded on Linux/macOS (whole process, not a pipeline-only delta).

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The core tests do not need x86 hardware or GCC. Additional Linux x86-64/GCC tests
compare trusted generated executables against native execution, including flags,
partial registers, extension moves, multiplication/overflow, shifts, addressing, stack
operations, calls, and syscalls. Only defined x86 flags are compared to hardware;
the deterministic choices for undefined flags are tested separately. Those tests
are explicitly skipped when the host/compiler prerequisites are absent.

## Design and limits

- [Future ideas](docs/plans/future-ideas.md): unassigned experiments and features.
- [ORBIT 1.0 ISA](docs/ISA-1.0.md): normative native encoding and semantics.
- [Native flat-image profile](docs/FLAT-IMAGE-1.0.md): assembly and execution contract.
- [x86-64 guest profile](docs/X86-64-PROFILE.md): translation modes, supported forms and limits.
- [Architecture discussion](ARCHITECTURE.md): goals, proposals, and unresolved work.

The native ISA encoding is independent of lazy flags and block translation.
Broader x86, OS, floating-point, SIMD, and concurrency coverage remain outside 1.0.
