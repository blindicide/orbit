# ORBIT 1.0 x86-64 guest profile

The `run` and `bench` commands translate a bounded subset of static, no-libc
Linux x86-64 programs. This profile describes the 1.0 translator, not general
Linux/x86 compatibility or the [normative native ISA](ISA-1.0.md). For exact
opcode and operand checks on the older selected families below, see
[`orbit/x86.py`](../orbit/x86.py).

## Translation model

There are three selectable translation modes; all execute real encoded ORBIT code:

- `reference`: one guest instruction per fragment, eagerly calculated status flags.
  Preserved as the correctness and performance reference.
- `lazy`: one guest instruction per fragment, demand-driven status flags.
- `optimized` (default): demand-driven flags and blocks of up to 32 nonfaulting
  guest instructions, ending at control flow, a memory-access boundary, or the cap.

The dispatcher selects the next fragment/block from explicit guest RIP. TRAP 0 yields
back to it; TRAP 1 requests a syscall. Conditional guest branches use native ORBIT
branches within the emitted code. No new native opcode or encoding was added for
the optimizations.

No runtime guest arithmetic or condition evaluation is performed by a host x86
execution engine. Flags are lowered into generic ORBIT arithmetic/bit operations.
Decoder and dispatcher bookkeeping and syscall services are host Python code.

Register allocation is a translation convention, not an ISA requirement:

- r0..r15: x86 encoding order RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI, R8..R15.
- r16..r23: temporary values.
- In `reference`, r24..r29: CF, PF, AF, ZF, SF, OF as individual 0/1 values.
- In lazy modes, r24..r26: saved normalized left operand, right operand, and result
  (for IMUL32, sign-extended operands and the full 64-bit product; for IMUL64,
  the two 64-bit inputs and the low 64 bits of the product);
  r27..r29: up to three cached 0/1 status-flag values.
- After a live CL shift, lazy modes use the same six explicit flag registers as
  `reference` until another producer replaces them. This lets both count paths
  join without saving different metadata at runtime.
- r30: guest RIP; r31: temporary for staging the previous flags on a CL shift.

Lazy modes retain the last flag producer's operation/width as translation metadata,
and its input/result **values** in ORBIT registers. Jcc, SETcc, and CMOVcc calculate only required
flags, using generic native instructions. Repeated consumers can reuse cached flag
registers. SYSCALL materializes every defined status bit for R11. The metadata and
cached flag identities specialize the translation-cache key, not runtime host
arithmetic. A new flag producer invalidates the old cache. Within a nonfaulting
block, operand saves can be omitted for flag writes overwritten before any consumer.
Flags are conservatively live at every block exit. A known zero shift is not a
flag producer; a live CL shift also keeps the preceding producer live because
the masked count may be zero. In lazy modes, a live CL shift takes an encoded
branch: the nonzero path computes new flags, and the zero path preserves or
materializes the previous flags. Immediate shifts with nonzero masked counts
retain demand-driven flag evaluation.

All modes choose AF=0 for logical operations, and PF=AF=ZF=SF=0 for MUL and IMUL, where x86
leaves those flags undefined. IMUL defines CF=OF according to signed overflow.
Undefined flags are not compared to incidental hardware values in native tests.
Other unsupported
flag-changing instructions are rejected. Byte register writes merge explicitly,
including AH/CH/DH/BH; 32-bit writes zero-extend. Native ORBIT has no partial writes.
Guest address expressions wrap modulo 2^64; no mapped range wraps at that boundary.

Faulting instructions (memory operands, stack operations, calls/returns, and syscalls)
remain singleton blocks. They snapshot registers and buffer stores as before, so a
failure does not roll back earlier successful instructions. Multi-instruction blocks
contain no faulting guest operations; speculative decode failure ends the valid
prefix rather than faulting it early. Branch-target fetch failures occur on the next
dispatch after the branch has committed.

If a block cannot safely fit the remaining guest-instruction budget or a conservative
native-step bound, execution falls back to singleton fragments. Native-budget
exhaustion thus rolls back only the unfinished guest instruction. Pending flag
metadata and cached values remain consistent with the last committed guest state.
The translation cache and diagnostic counters are not rolled back. There are no
asynchronous guest interrupts/signals, so intermediate states of nonfaulting blocks
need not be externally exposed. This is not full x86 exception delivery.

Stats schema 2 counts `translations` as cached block variants, `dispatches` as
successfully executed blocks, and `cache_hits` as actual successful cache lookups.
`cache_lookups - translations == cache_hits`; budget fallback can cause lookups and
compilations without executing the initially selected block. `guest_code_bytes`
sums each unique translated guest instruction's length once, even across variants;
it is not a count of unique physical byte addresses for overlapping x86 streams.
`flag_evaluations` sums flag-value calculation sites in each executed block
(including known constant flags, excluding cache reuse). For CL shifts it includes
sites on both emitted paths, even though only one path runs. Dynamic ORBIT
instruction counts count only instructions actually executed, not simulated cycles.

## Supported x86-64 subset

Only explicitly decoded forms are supported; this is not a complete instruction
family implementation. A single `66` operand-size override (before any REX) is
accepted for the specified word forms and NOPs below. Other legacy prefixes,
FS/GS, LOCK, and repeated prefixes are not supported.

- MOV register/immediate/memory: selected 8-, 16-, 32-, and 64-bit forms.
- MOVZX (`0F B6`/`0F B7`) and MOVSX (`0F BE`/`0F BF`): byte or word
  register/memory source to 32-/64-bit register destination. Only the byte source
  uses byte-register alias rules: without REX,
  source fields 4–7 mean AH/CH/DH/BH; with REX they mean low byte registers.
  REX.W selects the 64-bit destination and therefore cannot select high-byte sources.
- MOVSXD (`REX.W 63 /r`): 32-bit register/memory source to 64-bit register.
  The non-REX.W `63` forms and 16-bit destinations remain unsupported.
  CDQE (`REX.W 98`) is also accepted: sign-extend EAX to RAX, preserving flags.
  These moves preserve flags, read only the source-width bytes, and zero upper
  destination bits for a 32-bit destination, including signed narrow-to-32-bit moves.
- IMUL, register destination, 32-bit by default or 64-bit with REX.W.
  `0F AF /r` multiplies the old destination by a register or memory source of the
  operand width. `6B /r ib` and `69 /r id` multiply the source register by a signed
  imm8 or imm32 respectively, without reading the old destination as an operand.
  The destination receives the low operand-width bits; a 32-bit write clears its
  upper half. CF=OF=1 iff the full signed product does not fit in the operand width.
  At 32 bits the translator uses 64-bit MUL on sign-extended inputs and compares the
  full product to the sign extension of its low 32 bits. At 64 bits it compares
  MULHS to the sign mask of the low product from MUL. Lazy modes defer this high-half
  calculation until a CF/OF consumer needs it and use saved, not current, operands.
   Immediate IMUL with a memory source, 16-bit forms, and one-operand IMUL
   remain unsupported.
- Unsigned 64-bit MUL (`REX.W F7 /4`) reads the register or memory operand and
  multiplies it by RAX. ORBIT uses MUL and MULHU to write the low half to RAX
  and the high half to RDX. CF=OF=1 iff the high half is nonzero. An unreadable
  memory operand faults before either register changes. Other widths are unsupported.
- DIV and IDIV (`F7 /6` and `/7`), 32-bit register or memory divisor only.
  Divide the full EDX:EAX dividend; write the quotient to EAX and remainder to
  EDX, clearing the upper halves. Signed division truncates toward zero with
  remainder of the dividend's sign (or zero). The divisor is read before
  arithmetic; an unreadable divisor faults first. Division by zero or a quotient
  outside the 32-bit result range faults without committing the guest instruction.
  The arithmetic status flags are undefined on success and ORBIT models them as
  zero. CDQ (`99`) fills EDX from the sign of EAX, zeroes the upper half of RDX
  and preserves flags. Other operand sizes of these instructions are unsupported.
- SHL/SAL, SHR, SAR (`/4`, `/5`, `/7` respectively): 32-/64-bit register
  destinations only. `D1` uses count 1, `C1` takes an unsigned imm8, and `D3`
  uses CL. Guest counts are masked to five or six bits respectively; native
  ORBIT shifts still use their full, unmasked count. Masked zero preserves all
  flags; a 32-bit destination still clears its upper half. For nonzero counts,
  CF is the last bit shifted out, SF/ZF/PF reflect the result, and undefined AF
  is set to zero. For count one, OF is the original sign bit XOR the result sign
  bit for SHL, the original sign bit for SHR, and zero for SAR. Undefined OF
  for larger masked counts is set to zero. Rotates, memory destinations, 8-/16-bit
  forms, and undocumented group-2 aliases are not decoded.
- LEA: 32/64-bit; base, SIB index/scale, displacement, RIP-relative addressing.
- ADD, SUB, CMP, AND, OR, XOR, TEST: selected 8/16/32/64-bit register, immediate,
  and memory forms (at most one memory operand). A 16-bit register write changes
  only the low 16 bits; a memory access touches exactly two bytes.
- INC and DEC (`FE /0,/1`, `FF /0,/1`): 8/16/32/64-bit register and memory
  destinations, including high-byte register aliases where no REX is present.
  Update OF, SF, ZF, AF and PF as for addition/subtraction by one, but preserve CF.
- NEG (`F7 /3`): 32-/64-bit register or memory operand, with flags as for
  subtraction from zero.
- All 16 Jcc conditions, short and near; all SETcc conditions for supported encodings.
- All 16 CMOVcc conditions (`0F 40`–`0F 4F`), register source and destination only,
  32-bit or REX.W 64-bit. False preserves the operand-width destination bits; a
  32-bit destination clears bits 63:32 even on false. No flag writes.
- Short/near direct JMP, near indirect JMP; direct/indirect near CALL and plain RET.
- 64-bit register PUSH/POP; supported immediate/memory PUSH forms.
- `90` and selected `0F 1F /0` NOP forms, optionally with a single `66` prefix.
- SYSCALL through the minimal Linux environment described below.

No general multiply/divide coverage, floating point, SIMD, atomics, segment operations,
privileged execution, or complete x86 exception/canonical-address semantics yet.
Unsupported instructions fail explicitly with their guest address.

## ELF and environment

Accept little-endian x86-64 ELF64 ET_EXEC load segments. Reject PIE, dynamic linking,
interpreters, TLS, overlapping mappings, malformed/truncated extents, and writable
executable segments. BSS is zero-filled. Guest instructions may only be fetched
from executable ELF segments; translated bytes have a separate RX cache region.
Self-modifying code is unsupported; no cache invalidation protocol exists yet.

Allocate a 64 KiB RW stack. The default startup stack is unchanged: argc=0,
empty argv and envp, and an `AT_NULL` pair. When arguments are provided, the
16-byte-aligned initial stack holds argc, argv pointers, a null argv terminator,
a null envp terminator, and an `AT_NULL` pair. Arg strings are NUL-terminated and
laid out above the pointer table; the argument area is limited to 16 KiB. Other
initial integer registers and flags start at zero. No complete Linux startup ABI,
other auxiliary entries, libc, filesystem, devices, threads, or signals.

TRAP 1 invokes the Linux x86-64 syscall shim using guest register conventions:

- read (0): consume from a fixed input buffer on fd 0 (max 1 MiB). Return up to
  the requested bytes or 0 for EOF or a zero-length request. Other descriptors
  return EBADF. If the bytes to be copied cannot all be written, return EFAULT
  without changing memory or consuming input. There is no blocking guest I/O.
- write (1): capture fd 1/2 output and return the count; EBADF for other descriptors,
  EFAULT for inaccessible buffers. A fully inaccessible range fails as a whole;
  Linux partial-write edge behavior is not modeled.
- exit (60), exit_group (231): terminate with the low eight status bits.
- Other calls fail explicitly, rather than silently pretending to work.

SYSCALL lowering writes RCX=next guest RIP and materializes guest status flags in
R11 with fixed base bits 0x202. It does not emulate privileged MSRs or actual kernel
entry. Environment calls are not part of the native ISA's arithmetic semantics.

Default limits: 64 MiB input ELF, 64 MiB mapped memory (including cache/stack),
4 MiB emitted cache, 1 MiB captured output, 100,000 dynamic x86 instructions, and
1,000,000 dynamic ORBIT instructions. Guest/native instruction budgets are separately
configurable through `run`. These are host resource policies, not architectural
features. Failure is an error report, not an emulated Linux signal.

See the README for timing boundaries and benchmarking methodology. Host timing is
not simulated CPU timing, and this interpreter provides no performance prediction
for a hypothetical physical ORBIT CPU.
