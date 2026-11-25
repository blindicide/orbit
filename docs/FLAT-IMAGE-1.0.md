# ORBIT 1.0 flat-image tool profile

This profile uses the [native scalar ISA](ISA-1.0.md) directly. It is neither ELF
nor a native OS or calling convention. For the separate Linux x86-64 guest path
see the [guest profile](X86-64-PROFILE.md).

```sh
python3 -m orbit asm examples/checksum.orb -o /tmp/opencode/checksum.bin
python3 -m orbit disasm /tmp/opencode/checksum.bin
python3 -m orbit native /tmp/opencode/checksum.bin
```

- `asm SOURCE -o IMAGE` accepts UTF-8, one instruction per line, `#` comments,
  and optional `label:` definitions, alone or before an instruction. Mnemonics
  and `r0`–`r31` are case-insensitive; label identifiers are case-sensitive ASCII
  letters/underscores followed by letters, digits, or underscores. Width suffixes
  are `.8`, `.16`, `.32`, `.64` (the default). Operands are comma-separated in
  the order in the ISA table. For indexed `X`, use two operands `scale, displacement`.
  Numbers use Python base-zero integer syntax (e.g. `25`, `0x19`, `-4`). Non-indexed
  payloads allow `-2^63` through `2^64-1` and encode the low 64 bits. `MOVI`, `JMP`,
  and `JNZ` payloads also accept a label address (byte offset from zero), including
  forward references. There are no data directives, relocation records, macros,
  external symbols, or implicit operand defaults. Source input is capped at 16 MiB.
- `disasm IMAGE` decodes the whole image linearly, rejecting invalid encodings and
  truncated instructions. It prints assembly with canonical width suffixes, raw
  numeric payloads, and offset comments. Reassembling valid output reproduces the
  input bytes exactly. This is not a reachability or branch-target check.
- `native IMAGE` loads the exact image bytes RX at address zero, and 64 KiB of
  zero-filled scratch RAM RW at `0x100000`. All other memory is unmapped. Entry
  `pc` and all registers are zero. There is no implicit stack, I/O, or syscall.
  Execution decodes only reached instructions. All images must be nonempty and
  at most 1 MiB. `--max-orbit-steps N` sets a positive budget (default 1,000,000).
- On `TRAP`, `native` exits successfully and prints a JSON object containing `pc`
  (address of the trap), `trap` (unsigned payload, not a process exit status),
  `steps` (including the trap), and `registers` (32 unsigned integers in register
  order). On a fault or budget exhaustion it emits a diagnostic to stderr, exits
  with status 2, and does not emit a partial state report.

The checksum example traps with reason 0 at `pc = 212` after 52 steps; `r6 = 34`,
`r9 = 3`, and `r10 = 4`. This interpreter and its input handling have not been
audited as a security boundary for hostile code.
