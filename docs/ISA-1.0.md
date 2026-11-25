# ORBIT 1.0 scalar ISA

This is the normative contract for the mandatory native base. All 31 operations
and their allowed widths are required. Conforming implementations must agree on
instruction results, memory changes, control flow, and synchronous faults for the
same initial state and ordinary-memory map. A compatible extension must preserve
these encodings and meanings; an ORBIT 1.0 base decoder rejects reserved encodings.
This specification does not define an object format, ABI, boot state, platform
services, privilege, devices, interrupts, self-modifying code, or a multicore
memory model. See the separate [flat-image profile](FLAT-IMAGE-1.0.md) and
[x86-64 guest profile](X86-64-PROFILE.md) for the supplied execution environments.

## State and encoding

State consists of 32 writable 64-bit registers `r0`–`r31`, a separate 64-bit `pc`,
and byte-addressable ordinary memory as supplied by the environment. There are no
implicit flags, hardwired registers, stack/link registers, or implicit accesses.
Instructions and data are little-endian. Instruction starts are four-byte aligned.

Each instruction starts with a 32-bit header:

| Bits | Field |
|---|---|
| 1:0 | Length minus one in 32-bit words: 0 = 4 bytes; 2 = 12 bytes |
| 9:2 | Opcode |
| 14:10 | `d` register number |
| 19:15 | `a` register number |
| 24:20 | `b` register number |
| 26:25 | Width selector: 0 = 8, 1 = 16, 2 = 32, 3 = 64 bits |
| 31:27 | Reserved; must be zero |

An instruction takes only the length listed below. Unlisted opcodes and unused
register fields with nonzero bits are invalid. `JMP`, `JNZ`, `JMPR`, and `TRAP`
require width selector 3. A 12-byte form has an eight-byte payload immediately
after the header: `I` is an unrestricted 64-bit bit pattern. For the four indexed
forms, `X` instead encodes the displacement in bits 31:0 (signed two's complement),
`log2(scale)` in bits 33:32, and zeros in reserved bits 63:34.

## Operation table

Let `R[k]` be the entire **old** register `k`, `w` the selected width, `A` and `B`
the low `w` bits of `R[a]` and `R[b]`, and `D` the low `w` bits of `R[d]`.
`S(x,w)` interprets the low `w` bits of `x` as signed two's complement.
`low(x,w)` means `x mod 2^w`. Unless stated otherwise, writing a result to `d`
writes the entire register with `low(result,w)` zero-extended. All operands are
read before any writeback, so all register aliases are legal. For indexed forms,
`EA = low(R[a] + R[b] * scale + displacement, 64)`. `mem(p)` reads an unsigned
little-endian `w/8`-byte value at `p`; `store(p,v)` writes the low `w` bits of `v`.

| Opcode (decimal) | Mnemonic | Operands | Bytes | Effect |
|---:|---|---|---:|---|
| 1 | MOVI | d, I | 12 | Write `I` to `d` |
| 2 | MOV | d, a | 4 | Write `A` to `d` |
| 3 | ADD | d, a, b | 4 | Write `A+B` to `d` |
| 4 | SUB | d, a, b | 4 | Write `A-B` to `d` |
| 5 | AND | d, a, b | 4 | Write bitwise `A AND B` to `d` |
| 6 | OR | d, a, b | 4 | Write bitwise `A OR B` to `d` |
| 7 | XOR | d, a, b | 4 | Write bitwise `A XOR B` to `d` |
| 8 | SHL | d, a, b | 4 | Write `A` shifted left by `R[b]` to `d`, or 0 if count ≥ `w` |
| 9 | SHR | d, a, b | 4 | Write `A` shifted right logically by `R[b]` to `d`, or 0 if count ≥ `w` |
| 10 | SAR | d, a, b | 4 | Write `S(A,w)` shifted right arithmetically by `min(R[b],w)` to `d` |
| 11 | EQ | d, a, b | 4 | Write 1 if `A == B`, else 0, to `d` |
| 12 | LTU | d, a, b | 4 | Write 1 if `A < B` unsigned, else 0, to `d` |
| 13 | LTS | d, a, b | 4 | Write 1 if `S(A,w) < S(B,w)`, else 0, to `d` |
| 14 | LOAD | d, a | 4 | Write `mem(R[a])` to `d` |
| 15 | STORE | d, a | 4 | `store(R[a],D)`; no register write |
| 16 | JMP | I | 12 | Jump to absolute address `I` |
| 17 | JNZ | d, I | 12 | Jump to absolute address `I` if `R[d] != 0`; otherwise advance |
| 18 | TRAP | I | 12 | Report `Trap(reason=I, pc=pc)`; do not advance or modify state |
| 19 | SEXT | d, a | 4 | Write `low(S(A,w),64)` to `d` (no narrowing) |
| 20 | MUL | d, a, b | 4 | Write `A*B` to `d` |
| 21 | MULHU | d, a, b | 4 | Write upper `w` bits of the unsigned `2w`-bit product to `d` |
| 22 | MULHS | d, a, b | 4 | Write upper `w` bits of the signed `2w`-bit two's-complement product to `d` |
| 23 | DIVU | d, a, b | 4 | Write unsigned quotient to `d` |
| 24 | DIVS | d, a, b | 4 | Write signed quotient to `d` |
| 25 | REMU | d, a, b | 4 | Write unsigned remainder to `d` |
| 26 | REMS | d, a, b | 4 | Write signed remainder to `d` |
| 27 | LEAX | d, a, b, X | 12 | Write `EA` to `d` without touching memory |
| 28 | LOADX | d, a, b, X | 12 | Write `mem(EA)` to `d` |
| 29 | STOREX | d, a, b, X | 12 | `store(EA,D)`; no register write |
| 30 | ADDM | d, a, b, X | 12 | Write `D + mem(EA)` to `d` with one memory read and no memory write |
| 31 | JMPR | a | 4 | Jump to absolute address `R[a]`; no link write |

Shift counts are full unsigned register values, never masked; arithmetic right
shift is sign-filling, including for counts at least `w`. Its narrow result still
zero-extends. `SEXT.64` is an identity. Multiply never faults on overflow; signed
and unsigned low products have identical bits. For division and remainder, let
`x,y` be the operands interpreted as unsigned for `U` and signed for `S`. The
quotient `q` truncates `x/y` toward zero, and the remainder is `x - q*y`, with
the dividend's sign when nonzero. Both operations fault if `y = 0` or, for the
signed forms, if `x = -2^(w-1)` and `y = -1`. There is no other arithmetic fault.

## Memory, control and fault ordering

- Fetch checks four-byte `pc` alignment, then fetches the header using execute
  permission. Header validation precedes payload fetch. A valid long header
  requires all eight payload bytes to be executable; indexed reserved bits are
  checked after payload fetch. Do not fault on speculative reads beyond the
  required bytes. Execute permission is independent of ordinary read permission.
- Ordinary loads and stores may be unaligned and span adjacent mappings. Every
  byte must be mapped and have the relevant permission. Effective-address
  calculation can wrap; the individual byte range of a transfer (including an
  instruction fetch) cannot cross the end of the 64-bit address space. A store
  validates its complete range before modifying any bytes.
- Absent a taken jump, trap or fault, the next `pc` is `low(pc + length,64)`.
  A taken jump checks its target for four-byte alignment and faults if misaligned.
  An untaken `JNZ` does not check its target. An aligned target commits without
  fetching or checking its mapping; any failure there belongs to the next step.
  No separate instruction-boundary map is checked.
- All decoding, access and arithmetic faults are synchronous and precise: the
  fault is attributed to the current `pc`, which remains there, and no register or
  memory write from that instruction commits. Earlier instructions remain
  committed. The base defines no privileged exception delivery or retry policy.
- `TRAP` is an explicit environment event, not a fault. In the reference runner a
  trap counts as a successful instruction; that counter, budgets, and diagnostic
  strings are not architectural state. The environment chooses what to do next.

## Byte vectors

Bytes are shown in increasing address order. `r1`, `r2`, and `r3` below are the
explicitly encoded fields, not implied registers.

| Decoding | Bytes (hex) |
|---|---|
| `divu.64 r1,r2,r3` | `5c 04 31 06` |
| `rems.64 r1,r2,r3` | `68 04 31 06` |
| `loadx.32 r1,r2,r3,8,-4` | `72 04 31 04 fc ff ff ff 03 00 00 00` |
| `jmpr.64 r2` | `7c 00 01 06` |
| Invalid indexed payload (reserved bit 34 set) | `72 04 31 04 fc ff ff ff 04 00 00 00` |

The fixed trace and fault cases in `tests/test_native_tools.py` and
`tests/test_v1_native.py` supplement these vectors. They test the supplied
interpreter, not agreement with a second independent ORBIT implementation.
