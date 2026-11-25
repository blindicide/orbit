# Changelog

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
