# ORBIT

**Objectively Reduced Binary Instruction Table** is an experimental 64-bit
instruction set and emulator. ORBIT asks how much work a small scalar ISA can do:
assemble programs for its [31-opcode base](docs/ISA-1.0.md), or translate a
subset of static Linux x86-64 programs into actual ORBIT instruction bytes and
inspect what runs.

Python is the reference interpreter and requires no third-party runtime
packages. An optional Rust engine runs the same bytecode. There is no JIT, and
translated arithmetic is executed by the ORBIT interpreter, not by running the
guest on the host CPU.

> **Status:** These examples are for the development branch. ORBIT-SXS,
> `trace`, and the `wc` demo are [unreleased](CHANGELOG.md#unreleased). The
> latest version tag is `v1.3.0`; the base ISA encodings are unchanged.

## Quickstart

Use Python **3.11 or newer**. From the repository root, you can run the CLI
without installing it. The examples below use a temporary directory for outputs.

```sh
work=$(mktemp -d)
python3 -m orbit --help
```

To install the `orbit` command from this checkout, run `python3 -m pip install .`
in an active virtual environment. The examples still use files from the checkout.

### Assemble and run native ORBIT code

```sh
python3 -m orbit asm examples/checksum.orb -o "$work/checksum.bin"
python3 -m orbit disasm "$work/checksum.bin"
python3 -m orbit native "$work/checksum.bin"
```

The [checksum example](examples/checksum.orb) stops at `trap 0`. The runner
prints JSON with the trap reason, PC, step count, and register values. Look for
`34` in `registers[6]`. Native programs use a [flat image](docs/FLAT-IMAGE-1.0.md),
not an ELF executable or an OS ABI.

### Compile and run freestanding C

On **Linux x86-64** with GCC or Clang and a linker, `orbit cc` builds a static guest
ELF with the bundled startup code and a small I/O library. There is no libc and
no ORBIT compiler backend: the compiler emits x86-64, and `orbit run` translates it.

```sh
python3 -m orbit cc --compiler gcc -O2 examples/wc.c -o "$work/wc"
printf 'one two\nthree\n' | python3 -m orbit run --stdin "$work/wc"
# 2 3 14
```

[`wc.c`](examples/wc.c) counts newline bytes, ASCII-whitespace-delimited words,
and total bytes from stdin. Try `--compiler clang` for the same example.
`run` accepts repeatable `--arg` options and configurable instruction budgets;
`--stdin` buffers input to EOF (up to 1 MiB).

Only the documented [x86-64 guest profile](docs/X86-64-PROFILE.md) is supported.
ORBIT does not boot Linux or run arbitrary Linux applications. It supports a small
syscall shim, not dynamic linking, SIMD, or floating point. Its 4 MiB per-run
translation cache stores emitted code; it is not a hardware cache simulator.
Use trusted inputs: ORBIT has not been audited as a security sandbox.

### Inspect translations and faults

```sh
printf 'one two\nthree\n' | python3 -m orbit explain --stdin "$work/wc"

python3 -m orbit cc examples/trace_fault.c -o "$work/fault"
python3 -m orbit trace --last 4 "$work/fault"
```

`explain` shows x86 instructions alongside the ORBIT blocks they produced and
how often those blocks executed. `--predict-branches` scores branch predictors
without changing execution. `trace` shows the last committed x86 instructions
and their general-purpose register changes, with the fault reported separately.
The intentional [fault demo](examples/trace_fault.c) stops in `read_word` with a
read access fault and exits with status 2. Both commands support `--json` and
display `function+offset` when ELF symbols are available.

## Optional ORBIT-SXS extension

[ORBIT-SXS (SHA eXtension set)](docs/ISA-SXS-1.0.md) adds four register-only,
32-bit helpers for SHA-256 rounds and message scheduling. It's not a complete
hash implementation. The [demo](examples/sxs.orb) leaves four results in `r1`–`r4`.

```sh
python3 -m orbit asm --ext sxs examples/sxs.orb -o "$work/sxs.bin"
python3 -m orbit disasm --ext sxs "$work/sxs.bin"
python3 -m orbit native --ext sxs "$work/sxs.bin"
```

All three commands require `--ext sxs` for this image. Base images need no flag,
and the x86 translator does not emit SXS instructions.

## Optional Rust engine

On Linux x86-64 with CPython and a Rust toolchain, build the dependency-free
execution loop offline:

```sh
cargo build --offline --locked --release --manifest-path rust/Cargo.toml
export ORBIT_RUST_LIB="$PWD/rust/target/release/liborbit_loop.so"
python3 -m orbit native --engine rust "$work/checksum.bin"
```

Select it explicitly with `--engine rust` on `native`, `run`, `explain`, or
`trace`. Python still handles x86 decoding, translation, dispatch, and guest
services. Use only a trusted library; it is loaded into the Python process.

## Tests and benchmarks

```sh
python3 -m unittest discover
```

The [test suite](tests/) covers native encodings and execution, guest translation,
and diagnostics. Setting `ORBIT_RUST_LIB` as above enables Rust checks; tests
that compare against compiled guests require the relevant host and tools.

See the [benchmark guide](benchmarks/README.md) for reproducible commands, timing
definitions, and the short comparison against the previous version tag. Timings
measure software execution, not hardware cycles.

## Documentation

| Document | What it covers |
| --- | --- |
| [Base ISA](docs/ISA-1.0.md) and [flat images](docs/FLAT-IMAGE-1.0.md) | Native encodings, semantics, and tooling contract |
| [ORBIT-SXS](docs/ISA-SXS-1.0.md) | Optional SHA-256 helper encodings and semantics |
| [x86-64 guest profile](docs/X86-64-PROFILE.md) | Supported instructions, translation modes, and runtime limits |
| [Architecture](ARCHITECTURE.md) | Design goals and tradeoffs |
| [Changelog](CHANGELOG.md) and [plans](docs/plans/) | Released and proposed changes |

## License

[All rights reserved](LICENSE). The source is publicly viewable, but ORBIT is
not open-source software.
