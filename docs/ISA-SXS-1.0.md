# ORBIT-SXS 1.0 — SHA eXtension set

ORBIT-SXS is an optional extension to the [ORBIT 1.0 scalar ISA](ISA-1.0.md).
It leaves all 31 base instructions unchanged. Without SXS, opcodes 32–35 remain
reserved and fault as unknown opcodes. Other reserved encodings stay reserved.

| Opcode (decimal) | Mnemonic | Result |
|---:|---|---|
| 32 | `sha256sum0.32 d, a` | `ROR(x, 2) ^ ROR(x, 13) ^ ROR(x, 22)` |
| 33 | `sha256sum1.32 d, a` | `ROR(x, 6) ^ ROR(x, 11) ^ ROR(x, 25)` |
| 34 | `sha256sig0.32 d, a` | `ROR(x, 7) ^ ROR(x, 18) ^ (x >> 3)` |
| 35 | `sha256sig1.32 d, a` | `ROR(x, 17) ^ ROR(x, 19) ^ (x >> 10)` |

`x` is the low 32 bits of the source register, `ROR` rotates a 32-bit word right,
and `>>` is logical right shift. `SUM` denotes SHA-256's capital sigma round
functions; `SIG` denotes its lowercase sigma message-schedule functions. Write
the zero-extended result to `d`, then advance `pc` by four modulo 2^64. The
registers may alias. There are no implicit flags, data accesses, or other state
changes. These helpers are not a complete SHA-256 implementation or a host
timing guarantee.

Each instruction uses one little-endian header word. Bits 1:0 are `00`, bits
9:2 encode the opcode, bits 14:10 encode `d`, and bits 19:15 encode `a`. The
unused `b` field (bits 24:20) is zero, the width field (bits 26:25) is `10`
(32 bits), and bits 31:27 are zero. Violations are precise decode faults; no
bytes beyond the first word are needed to decode a valid SXS instruction.

The [flat-image tools](FLAT-IMAGE-1.0.md) require `--ext sxs` on `asm`, `disasm`,
and `native` for these instructions. A flat image does not signal its required
extensions; the caller selects them. With `--engine rust`, SXS requires an
updated Rust library. Existing ABI-1 libraries still run base images. `orbit cc`
and the x86 guest translator do not emit or enable SXS.
