# Changelog

## Unreleased

- Add `orbit trace` with bounded committed x86 history, register changes, and
  precise fault locations. `trace` and `explain` resolve ELF function symbols
  when present.
- Add a freestanding stdin-only `wc` demo and support the 64-bit unsigned x86
  `MUL` form emitted by the compilers. No new mandatory native opcodes.
- Introduce ORBIT-SXS (SHA eXtension set), four SHA-256 helpers explicitly
  enabled with `--ext sxs` in the native tools and supported by both engines.

## 1.3.0

- Enable guarded cached successor links by default in optimized guest mode; use
  `--no-link-blocks` to disable them.
- Add opt-in static and two-bit branch profiling with
  `orbit explain --predict-branches`. This does not add speculation or change
  the native ISA or execution engines.

## 1.2.0

- Add `orbit cc`, a freestanding Linux x86-64 starter workflow, and a stats
  demo.
- Extend the x86-64 guest profile with 32-bit `DIV`/`IDIV`, `CDQ`, `CDQE`,
  and 32-/64-bit `NEG`; the native ORBIT ISA is unchanged.
- Lower single-flag guest branches directly on the saved flag, reducing
  executed ORBIT instructions.

## 1.1.0

- Add `orbit explain` text and JSON listings of translated blocks with execution
  counts, including the bytes read when decoding stops on an unsupported form.
- Extend the x86-64 guest profile with selected 16-bit scalar forms and `INC`/
  `DEC`; the native ORBIT ISA is unchanged.
- Add opt-in guest argument and stdin forwarding.
- Add a short previous-release comparison for both engines.

## 1.0.0

- Freeze the mandatory scalar ISA and its 31 native opcodes.
- Provide native flat-image tools and a bounded x86-64 guest translator. Both
  workflows use the Python reference engine or the opt-in Rust backend.
