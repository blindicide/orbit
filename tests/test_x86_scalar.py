import random
import unittest

from orbit.errors import DecodeError, OrbitError
from orbit.isa import MASK64, Op, decode
from orbit.runtime import MODES, Runtime
from orbit.translate import RIP
from orbit.x86 import Address, Imm, Reg, decode_x86
from tests.helpers import DATA, TEXT, elf
from tests.test_blocks import observed_flags


def instruction(hex_code):
    code = bytes.fromhex(hex_code)

    def fetch(address, size):
        if address + size > len(code):
            raise DecodeError("test instruction fetch overrun")
        return code[address:address+size]

    return decode_x86(fetch, 0)


class ScalarDecoderTests(unittest.TestCase):
    def test_byte_extension_destinations_are_not_byte_aliases(self):
        cases = (("0f be e4", "movsx", 32, Reg(4), Reg(0, 8)),
                 ("40 0f b6 e4", "movzx", 32, Reg(4), Reg(4)),
                 ("4d 0f be c9", "movsx", 64, Reg(9), Reg(9)),
                 ("4c 0f b6 cd", "movzx", 64, Reg(9), Reg(5)))
        for code, name, width, dest, source in cases:
            with self.subTest(code=code):
                ins = instruction(code)
                self.assertEqual((ins.name, ins.width, ins.destination, ins.source, ins.source_width),
                                 (name, width, dest, source, 8))
                self.assertEqual(ins.end, len(bytes.fromhex(code)))

    def test_movsxd_and_memory_extension_addressing(self):
        ins = instruction("4d 63 c1")
        self.assertEqual((ins.name, ins.width, ins.source_width, ins.destination, ins.source),
                         ("movsx", 64, 32, Reg(8), Reg(9)))
        ins = instruction("48 0f be 05 fc ff ff ff")
        self.assertEqual((ins.end, ins.source), (8, Address(displacement=-4, rip_relative=True)))
        ins = instruction("4f 0f b6 44 ec f8")
        self.assertEqual((ins.destination, ins.source), (Reg(8), Address(12, 13, 8, -8)))
        ins = instruction("4a 63 44 88 fc")
        self.assertEqual(ins.source, Address(0, 9, 4, -4))

    def test_register_imul_forms(self):
        cases = (("45 0f af c1", 32, 8, 9, None), ("4d 0f af c1", 64, 8, 9, None),
                 ("48 0f af c0", 64, 0, 0, None), ("6b c1 80", 32, 0, 1, Imm(-128)),
                 ("4d 6b c1 7f", 64, 8, 9, Imm(127)),
                 ("69 c1 ff ff ff 7f", 32, 0, 1, Imm(0x7fffffff)),
                 ("4d 69 c9 00 00 00 80", 64, 9, 9, Imm(-0x80000000)))
        for code, width, dest, src, immediate in cases:
            with self.subTest(code=code):
                ins = instruction(code)
                self.assertEqual((ins.name, ins.width, ins.destination, ins.source, ins.immediate, ins.end),
                                 ("imul", width, Reg(dest), Reg(src), immediate, len(bytes.fromhex(code))))

    def test_unsigned_mul64_forms(self):
        for code, source in (("48 f7 e1", Reg(1)), ("49 f7 20", Address(8))):
            ins = instruction(code)
            self.assertEqual((ins.name, ins.width, ins.source), ("mul", 64, source))

    def test_unsupported_multiply_and_extension_forms(self):
        unsupported = ("66 0f af c1", "69 01 02 00 00 00",
                       "48 6b 01 02", "66 6b c1 02", "66 69 c1 02 00", "f7 e9", "48 f7 e9",
                       "f7 e1", "66 48 f7 e1", "66 0f be c1", "66 0f bf c1",
                       "66 0f b7 c1", "63 c1", "40 63 c1", "f0 0f af c1", "48 48 63 c1")
        for code in unsupported:
            with self.subTest(code=code), self.assertRaises(DecodeError):
                instruction(code)

    def test_truncated_new_forms_fail(self):
        for code in ("0f b6", "48 0f be", "48 63", "0f af", "48 63 05 01 02",
                     "0f b6 04", "0f be 80 01", "48 0f af", "6b c1", "48 69 c1 ff ff ff"):
            with self.subTest(code=code), self.assertRaises(DecodeError):
                instruction(code)


class ScalarTranslationTests(unittest.TestCase):
    def run_prefix(self, code, registers, steps=1, mode="optimized", data=b""):
        runtime = Runtime(elf(bytes.fromhex(code) + b"\x0f\x0b", data), mode)
        runtime.cpu.registers[:16] = registers
        with self.assertRaisesRegex(OrbitError, "budget exhausted"):
            runtime.run(max_guest_steps=steps)
        return runtime

    def emitted_ops(self, runtime):
        for block in runtime.cache.values():
            pc = block.base
            while pc < block.base + len(block.code):
                ins = decode(runtime.memory.fetch, pc)
                yield ins.op
                pc += ins.size

    def test_extension_results_aliasing_and_flags_preserved(self):
        rng = random.Random(0x5e87)
        cases = (("0f be c0", 0, 0, 0, 8, 32, True),
                 ("0f be c4", 0, 0, 8, 8, 32, True),
                 ("48 0f be c4", 0, 4, 0, 8, 64, True),
                 ("0f b6 e4", 4, 0, 8, 8, 32, False),
                 ("40 0f b6 e4", 4, 4, 0, 8, 32, False),
                 ("4d 0f be c9", 9, 9, 0, 8, 64, True),
                 ("48 0f b6 c1", 0, 1, 0, 8, 64, False),
                 ("4d 63 c1", 8, 9, 0, 32, 64, True),
                 ("48 63 c0", 0, 0, 0, 32, 64, True))
        for code, dest, src, offset, bits, width, signed in cases:
            for value in (0, 0x7f7f, 0x8080, MASK64, 0x80000000, rng.getrandbits(64)):
                registers = [rng.getrandbits(64) for _ in range(16)]
                registers[src] = value
                expected = registers.copy()
                low = (value >> offset) & ((1 << bits) - 1)
                if signed and low & (1 << (bits - 1)):
                    low -= 1 << bits
                expected[dest] = low & ((1 << width) - 1)
                for mode in MODES:
                    with self.subTest(code=code, value=value, mode=mode):
                        # SUB EDX,EDX establishes a known live flag producer.
                        registers[2] = expected[2] = 0
                        runtime = self.run_prefix("29 d2 " + code, registers, 2, mode)
                        self.assertEqual(runtime.cpu.registers[:16], expected)
                        self.assertEqual(observed_flags(runtime), 0x246)

    def test_memory_extension_reads_exact_source_width(self):
        for code, data, expected in (("48 0f be 00", b"\x80", 0xffffffffffffff80),
                                     ("0f be 00", b"\xff", 0xffffffff),
                                     ("48 0f b6 00", b"\xff", 255),
                                     ("48 63 00", b"\x00\x00\x00\x80", 0xffffffff80000000)):
            registers = [0] * 16
            # Last readable byte/word: a destination-width load would fault.
            registers[0] = DATA
            for mode in MODES:
                with self.subTest(code=code, mode=mode):
                    runtime = self.run_prefix(code, registers, mode=mode, data=data)
                    self.assertEqual(runtime.cpu.registers[0], expected)

    def test_imul_result_and_all_modeled_flags(self):
        rng = random.Random(0x1a021)
        values = (0, 1, 2, 0x7fffffff, 0x80000000, 0xffffffff, 0x10000)
        pairs = [(a, b) for a in values for b in values]
        pairs += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(32)]
        for code, dest, src in (("0f af c1", 0, 1), ("45 0f af c1", 8, 9), ("0f af c0", 0, 0)):
            for left, right in pairs:
                registers = [0] * 16
                registers[dest], registers[src] = left, right
                a, b = registers[dest] & 0xffffffff, registers[src] & 0xffffffff
                sa, sb = (a - (1 << 32) if a >> 31 else a), (b - (1 << 32) if b >> 31 else b)
                full = sa * sb
                overflow = int(not -(1 << 31) <= full < (1 << 31))
                expected = registers.copy()
                expected[dest] = full & 0xffffffff
                for mode in MODES:
                    with self.subTest(code=code, left=left, right=right, mode=mode):
                        runtime = self.run_prefix(code, registers, mode=mode)
                        self.assertEqual(runtime.cpu.registers[:16], expected)
                        self.assertEqual(observed_flags(runtime), 0x202 | overflow | (overflow << 11))
                        ops = list(self.emitted_ops(runtime))
                        self.assertIn(Op.MUL, ops)
                        self.assertIn(Op.SEXT, ops)

    def test_wide_and_immediate_imul_results_and_flags(self):
        rng = random.Random(0x030b)
        for code, width, dest, src, immediate in (
            ("4d 0f af c1", 64, 8, 9, None), ("48 0f af c0", 64, 0, 0, None),
            ("6b c1 80", 32, 0, 1, -128), ("4d 6b c1 ff", 64, 8, 9, -1),
            ("69 c0 00 00 00 80", 32, 0, 0, -(1 << 31)),
            ("4d 69 c1 00 00 00 80", 64, 8, 9, -(1 << 31)),
        ):
            limit = 1 << (width - 1)
            mask = limit * 2 - 1
            values = (0, 1, 2, -1, limit - 1, -limit, 1 << (width // 2))
            pairs = [(a, b) for a in values for b in values]
            pairs += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(16)]
            for left, right in pairs:
                registers = [0xfeed] * 16
                registers[dest], registers[src] = left & MASK64, right & MASK64

                def signed(value):
                    return ((value + limit) & mask) - limit

                full = signed(registers[src]) * (signed(registers[dest]) if immediate is None else immediate)
                expected = registers.copy()
                expected[dest] = full & mask
                overflow = int(not -limit <= full < limit)
                for mode in MODES:
                    with self.subTest(code=code, left=left, right=right, mode=mode):
                        runtime = self.run_prefix(code, registers, mode=mode)
                        self.assertEqual(runtime.cpu.registers[:16], expected)
                        self.assertEqual(observed_flags(runtime), 0x202 | overflow | (overflow << 11))
                        ops = list(self.emitted_ops(runtime))
                        self.assertIn(Op.MUL, ops)
                        self.assertEqual(Op.MULHS in ops, width == 64 and mode == "reference")

    def test_wide_imul_materializes_high_half_after_operand_overwrites(self):
        # IMUL RAX,RCX; MOV EAX,0; MOV ECX,0; SETO DL; SETB BL; SETO SIL.
        code = "48 0f af c1 b8 00 00 00 00 b9 00 00 00 00 0f 90 c2 0f 92 c3 40 0f 90 c6"
        for mode in MODES:
            with self.subTest(mode=mode):
                runtime = self.run_prefix(code, [0x8000000000000000, MASK64] + [0] * 14, 6, mode)
                self.assertEqual(runtime.cpu.registers[:7], [0, 0, 1, 1, 0, 0, 1])
                self.assertEqual(observed_flags(runtime), 0xa03)
                self.assertEqual(list(self.emitted_ops(runtime)).count(Op.MULHS),
                                 1 if mode == "reference" else 2)  # Second SETO uses cached OF.

    def test_dead_wide_imul_flags_need_no_high_product(self):
        # IMUL RAX,RCX,-1; XOR EDX,EDX overwrites the flags before any read.
        runtime = self.run_prefix("48 6b c1 ff 31 d2", [0, 7] + [0] * 14, 2)
        self.assertEqual(runtime.cpu.registers[0], (-7) & MASK64)
        self.assertEqual(observed_flags(runtime), 0x246)
        self.assertNotIn(Op.MULHS, self.emitted_ops(runtime))

    def test_imul_cached_flags_survive_extensions_and_operand_overwrites(self):
        # CMP; SETE DL (cache ZF); IMUL overflow; MOVSX EAX,AH;
        # MOV ECX,0; SETO DL; SETB BL; SETE SIL (undefined ZF chosen zero).
        code = "39 c0 0f 94 c2 0f af c1 0f be c4 b9 00 00 00 00 0f 90 c2 0f 92 c3 40 0f 94 c6"
        for mode in MODES:
            with self.subTest(mode=mode):
                runtime = self.run_prefix(code, [0x7fffffff, 2] + [0] * 14, 8, mode)
                self.assertEqual(runtime.cpu.registers[:4], [0xffffffff, 0, 1, 1])
                self.assertEqual(runtime.cpu.registers[6], 0)
                self.assertEqual(observed_flags(runtime), 0xa03)

    def test_faulting_extension_preserves_prior_imul_and_flags(self):
        code = bytes.fromhex("0f af c1 48 0f be 12")  # IMUL EAX,ECX; MOVSX RDX,[RDX].
        for mode in MODES:
            with self.subTest(mode=mode):
                runtime = Runtime(elf(code), mode)
                runtime.cpu.registers[:3] = [0x7fffffff, 2, 0]
                with self.assertRaisesRegex(OrbitError, "r access fault"):
                    runtime.run()
                self.assertEqual(runtime.guest_steps, 1)
                self.assertEqual(runtime.cpu.registers[:3], [0xfffffffe, 2, 0])
                self.assertEqual(runtime.cpu.registers[RIP], TEXT + 3)
                self.assertEqual(observed_flags(runtime), 0xa03)

    def test_new_operations_preserve_precise_budget_boundaries(self):
        code = bytes.fromhex("48 6b c0 ff 48 63 c0 0f 90 c2 0f b6 da 83 c1 01 eb fe")
        data = elf(code)
        states = []
        for count in range(9):
            runtime = Runtime(data, "reference")
            runtime.cpu.registers[:2] = [0x8000000000000000, 0xffffffff]
            with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                runtime.run(max_guest_steps=count)
            states.append((runtime.cpu.registers[:16], runtime.cpu.registers[RIP], observed_flags(runtime)))
        for mode in ("lazy", "optimized"):
            for count in range(9):
                runtime = Runtime(data, mode)
                runtime.cpu.registers[:2] = [0x8000000000000000, 0xffffffff]
                with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                    runtime.run(max_guest_steps=count)
                self.assertEqual((runtime.cpu.registers[:16], runtime.cpu.registers[RIP], observed_flags(runtime)), states[count])
            for budget in range(100):
                runtime = Runtime(data, mode)
                runtime.cpu.registers[:2] = [0x8000000000000000, 0xffffffff]
                with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                    runtime.run(max_orbit_steps=budget)
                with self.subTest(mode=mode, budget=budget):
                    self.assertEqual((runtime.cpu.registers[:16], runtime.cpu.registers[RIP], observed_flags(runtime)),
                                     states[min(runtime.guest_steps, len(states) - 1)])
                    self.assertLessEqual(runtime.cpu.steps, budget)
