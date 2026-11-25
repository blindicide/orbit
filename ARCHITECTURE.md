# ORBIT — Objectively Reduced Binary Instruction Table

## Status

The mandatory scalar native base is frozen in [ISA 1.0](docs/ISA-1.0.md).
The [flat-image tools](docs/FLAT-IMAGE-1.0.md) and [x86-64 guest translator](docs/X86-64-PROFILE.md)
use separate profiles. See [README.md](README.md) for examples, tests, and
benchmarks. Native ELF, privilege, and multicore behavior are not frozen.

The remaining text preserves the pre-1.0 design discussion. When it describes
an earlier proposal that differs from the released base, ISA 1.0 takes precedence.

## Purpose

ORBIT describes a theoretical modern-day CPU. Emulation is its first implementation
and validation method, not a license to ignore hardware implementation costs.

The primary compatibility goals are identical architectural behavior across host
platforms, agreement between independent implementations, and a path to preserving
old binaries as the ISA grows. Practical reuse of the x86-64 software ecosystem is
also a goal, without requiring ORBIT's native encoding to be x86-64 compatible.

## Agreed direction

- A 64-bit architecture with general-purpose registers.
- CISC expressiveness with regular, bounded instruction encoding.
- A 32-bit base instruction format with explicitly identified longer forms.
- Minimal hidden state and no pervasive implicit condition-code dependencies.
- Precisely specified arithmetic, memory behavior, and exceptions.
- A small mandatory core, with deliberate extension and versioning rules.
- A design plausible for hardware decoding, pipelining, and execution.
- Use a software x86-64 translation layer to reuse binaries produced by existing
  compilers; a native ORBIT compiler backend is not a prerequisite.

The following sections are concrete proposals for discussion, not settled decisions.

## Proposed x86-64 compatibility strategy

Distinguish three different contracts:

1. **Source compatibility:** ordinary portable source can be rebuilt for ORBIT.
   A GCC target backend reuses its front ends and optimization infrastructure;
   it does not require rewriting GCC. The backend, assembler, linker, runtime
   libraries, and platform support are nevertheless substantial porting work.
   Inline x86 assembly, x86-specific intrinsics, and target-dependent assumptions
   require additional handling; ordinary source compatibility does not cover them.
2. **Data and platform compatibility:** choose familiar data layouts, object-file
   infrastructure, and OS interfaces where useful. A Linux-first LP64/ELF platform
   is a candidate, not yet a decision. Matching data layouts does not make native
   calling conventions, machine code, or arbitrary libraries interchangeable.
3. **Binary compatibility:** existing x86-64 programs require an x86 execution mode
   or a software compatibility layer implementing translation or interpretation.
   A native ORBIT compiler backend does not provide this. User-mode compatibility
   also needs executable loading, system-call behavior, TLS, signals, and other
   runtime services. Running an x86 kernel requires a much larger system contract.

The selected direction is a separate x86-64 software translation layer, not a
native GCC port as the initial compatibility route. Keep native ORBIT clean.
A proposed first platform is a documented subset of Linux user-mode programs;
the OS and initial coverage are not yet settled. This preserves a route to running
unmodified binaries without giving every native ORBIT instruction x86 semantics.
No compatibility implementation or complete coverage is claimed.

The intended execution path is:

```text
existing compiler -> x86-64 executable -> translator -> ORBIT instructions
                                                        |
                                                  ORBIT emulator
```

Translation must generate actual ORBIT instructions executed under ORBIT semantics,
not merely run the x86 executable on an x86 host. A native ORBIT compiler backend
can be added later and is a separate project milestone.

Evaluate native facilities that reduce translation costs: little-endian data,
base/index/scale addressing, 32-bit zero-extending results, suitable atomics and
memory ordering, defined unaligned accesses, and explicit carry operations.
Similarities help but do not remove semantic differences: x86 partial-register
writes, flags, masked shift counts, and floating-point behavior still need faithful
handling in the compatibility layer. Memory read-modify-write instructions and
unaligned atomics can require expensive special handling.

Native and translated code cannot freely share calling conventions. Any supported
cross-boundary calls need defined argument, return, callback, and state-conversion
rules. Host-native execution of x86 code is not evidence that translation to ORBIT
works on a non-x86 host.

## Proposed programmer-visible state

- 32 integer registers, `r0` through `r31`, each 64 bits wide.
- All 32 registers are writable; no hardwired zero register.
- A separate 64-bit program counter, `pc`, not an ordinary arithmetic destination.
- No global integer flags register.
- Stack pointer, link register, and argument registers are ABI conventions rather
  than dedicated hardware registers.
- Privileged control state is specified separately from the application core.

Keep architectural state independent of implementation details such as pipelines,
cache geometry, host pointers, and host-language integer representations.

## Proposed integer rules

- Integer operand widths are 8, 16, 32, and 64 bits.
- An operation reads the low operand-width bits of each input register.
- Every integer register result writes all 64 bits. Narrow results are zero-extended;
  explicit sign-extension instructions produce signed 64-bit values.
- Ordinary addition, subtraction, and low-product multiplication wrap modulo
  `2^width`. They do not implicitly update other state.
- Signed and unsigned comparisons are separate operations. Comparison results are
  the full-register values 0 or 1.
- Signedness belongs to an operation, not to a register.
- Division by zero traps. Signed division truncates toward zero; minimum signed
  integer divided by -1 traps. A remainder operation has the same exceptional cases,
  and its nonzero result has the dividend's sign.
- Shift counts use the full unsigned count-register value. Counts at least the
  operand width produce zero for logical shifts and a sign-filled operand-width
  result for arithmetic right shifts; the ordinary zero-extension write rule applies.
- Checked arithmetic, carry-producing operations, and wide products need explicit
  result conventions before inclusion. They must not reintroduce implicit flags.

## Proposed memory and addressing

- Byte-addressed memory with little-endian multibyte values.
- Addresses in the application core are 64-bit values. Implemented virtual and
  physical address widths belong to the system architecture, not the host platform.
- Loads explicitly distinguish zero extension from sign extension.
- Stores explicitly select their width and use the corresponding low register bits.
- Support base + index * scale + signed displacement addressing, with scales
  1, 2, 4, and 8. Exact encodings and displacement sizes remain open.
- Ordinary ALU instructions may have one memory source and a register destination.
  Baseline stores are separate; general memory-to-memory ALU forms are excluded.
- Exclude implicit address-register updates from the initial core.
- Ordinary access alignment, address-overflow behavior, atomicity, and device-memory
  restrictions must be resolved before memory instructions are frozen.

One memory operand can make common operations compact without requiring every
instruction to support every combination of memory reads and writes.

## Proposed instruction encoding

- Instructions begin on 4-byte boundaries and consist of 32-bit words.
- Provisional maximum length: four words, or 16 bytes.
- A common field in the first word identifies the total instruction length.
  Its bit position and encoding are not yet assigned.
- Extension words carry explicitly described operands, immediates, or displacements;
  they are not an unbounded prefix stream.
- Every legal format has one interpretation independent of execution history.
- Reserved or unsupported encodings trap; implementations must not silently treat
  them as no-ops.
- Instruction fetch must not fault merely because an implementation speculatively
  reads beyond the instruction's required bytes.
- Branches and calls name explicit destinations. Relative displacement origin,
  range, and scaling must be fixed consistently before encoding is frozen.

Four-byte alignment trades some code density for simpler instruction fetch and
length handling. The 16-byte limit and lack of compressed instructions should be
tested against representative code before adoption.

## Faults and observable behavior

- Ordinary synchronous instruction faults are precise: the fault identifies the
  instruction, which has no committed register or ordinary-memory side effects.
- This requires validating all potentially faulting parts of a store before
  committing it; emulator host writes must not leak partially completed stores.
- Fault precision is not a promise of atomic visibility to other cores.
- Device accesses need separate rules: a device transaction may have irreversible
  effects, and must not be treated as ordinary RAM.
- Interrupts are delivered at defined architectural boundaries.
- Long-running, partially progressing operations are excluded from the initial
  core unless explicit restart and progress semantics are added.
- Architectural results never depend on host-language undefined behavior.

## Modern CPU contracts still to specify

These are design work, not optional emulator implementation details:

1. **Memory model:** ordinary ordering, atomic operations, fences, synchronization,
   and the distinction between normal memory and device memory.
2. **System architecture:** privilege, exception entry and return, interrupts,
   virtual memory, protection, and system calls.
3. **Code publication:** rules for self-modifying code and instruction visibility.
4. **Extensions:** feature discovery, dependencies, reserved encoding ownership,
   and baseline compatibility. Unsupported features must fail explicitly.
5. **Floating point and vectors:** arithmetic and exception semantics, register
   state, portability, and context-switch requirements.
6. **ABI:** calling conventions, stack alignment, data layout, and executable format.
   ISA compatibility alone does not make complete programs portable.

Do not expose pipeline delays, cache sizes, or fixed instruction timing as ISA
guarantees. Do not mistake this for a promise of side-channel-free execution.

## First specification milestone

Specify a minimal vertical slice before expanding the instruction catalog. Select
its operations using small compiler-generated x86-64 examples so the native core
and translation requirements are developed together:

- Immediate construction and register movement.
- Integer loads and stores.
- Add, subtract, basic logical operations, and shifts.
- Comparisons and conditional branches.
- Direct and indirect jumps, including call/return conventions.
- A deliberate trap instruction and a defined test-harness stopping mechanism.

For each instruction, record encoding, inputs, outputs, precise pseudocode,
faults, and edge-case test vectors. Do not assign opcode numbers before checking
that the common formats can express this slice cleanly.

Then build a reference interpreter using explicit-width operations, plus tests for
decoding, arithmetic boundaries, register aliasing, memory faults, and control flow.
Record architectural traces so a later independent emulator can be compared against
the same vectors. Agreement between implementations is evidence, not a substitute
for checking both against the specification.

The first translation milestone should lower a documented subset of x86-64 code
to ORBIT, execute it in that interpreter, and compare observable results with an
independent x86 reference. Unsupported instructions must fail explicitly. Begin
with controlled integer examples, not an assertion of general executable support.
If Linux is selected, a small statically linked, no-libc executable using only a
few defined system calls is a candidate next step. Dynamic linking, threads,
signals, floating point, and vector instructions require additional milestones.
