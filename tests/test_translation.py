import random
import struct
import unittest

from orbit.cpu import CPU
from orbit.benchmark import benchmark
from orbit.errors import DecodeError, OrbitError
from orbit.isa import MASK64
from orbit.memory import Memory
from orbit.runtime import Runtime, run_binary
from orbit.translate import AF, CF, OF, PF, RIP, SF, ZF, translate
from orbit.x86 import Address, Reg, X86Instruction, decode_x86
from tests.helpers import DATA, TEXT, elf, exit_code


class DecoderTests(unittest.TestCase):
    def decode(self, code):
        def fetch(address, size):
            if address + size > len(code):
                raise DecodeError("test instruction fetch overrun")
            return code[address:address+size]
        return decode_x86(fetch, 0)

    def test_rip_relative_uses_end_after_immediate(self):
        ins = self.decode(bytes.fromhex("48 c7 05 10 00 00 00 ff ff ff ff"))
        self.assertEqual(ins.end, 11)
        self.assertEqual(ins.source.value, -1)
        self.assertEqual(ins.destination, Address(displacement=16, rip_relative=True))

    def test_sib_and_extended_registers(self):
        ins = self.decode(bytes.fromhex("4f 8b 44 ec f8"))
        self.assertEqual(ins.destination, Reg(8))
        self.assertEqual(ins.source, Address(12, 13, 8, -8))

    def test_high_byte_vs_rex_low_byte(self):
        self.assertEqual(self.decode(bytes.fromhex("b4 12")).destination, Reg(0, 8))
        self.assertEqual(self.decode(bytes.fromhex("40 b4 12")).destination, Reg(4))

    def test_unsupported_and_truncated(self):
        for code in (b"\x0f\x0b", b"\xf0\x01\x00", b"\x66\x0f\xaf\xc0", b"\x66\xb8\x01", b"\xb8\x01"):
            with self.subTest(code=code), self.assertRaises(DecodeError):
                self.decode(code)


class LoweringTests(unittest.TestCase):
    def execute(self, instruction, a=0, b=0):
        memory = Memory()
        code = translate(instruction, 0x1000)
        memory.map(0x1000, len(code), "rx", code)
        cpu = CPU(memory, 0x1000)
        cpu.registers[0:2] = [a, b]
        cpu.run()
        return cpu

    def test_random_arithmetic_results_and_all_status_flags(self):
        rng = random.Random(0x0b17)
        for width in (8, 32, 64):
            mask = (1 << width) - 1
            sign = 1 << (width - 1)
            values = [0, 1, 15, 16, sign - 1, sign, mask]
            pairs = [(a, b) for a in values for b in values]
            pairs += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(20)]
            for name in ("add", "sub", "cmp", "and", "or", "xor", "test"):
                for left, right in pairs:
                    with self.subTest(width=width, name=name, a=left, b=right):
                        a, b = left & mask, right & mask
                        arithmetic = name in ("add", "sub", "cmp")
                        if name == "add":
                            full = a + b
                        elif name in ("sub", "cmp"):
                            full = a - b
                        elif name in ("and", "test"):
                            full = a & b
                        elif name == "or":
                            full = a | b
                        else:
                            full = a ^ b
                        result = full & mask
                        sa, sb = (a - 2*sign if a >= sign else a), (b - 2*sign if b >= sign else b)
                        signed_result = sa + sb if name == "add" else sa - sb
                        expected = {
                            CF: int(full > mask if name == "add" else a < b) if arithmetic else 0,
                            PF: int((result & 255).bit_count() % 2 == 0),
                            AF: (int((a & 15) + (b & 15) > 15) if name == "add" else
                                 int((a & 15) < (b & 15))) if arithmetic else 0,
                            ZF: int(result == 0), SF: int(result >= sign),
                            OF: int(not -sign <= signed_result < sign) if arithmetic else 0,
                        }
                        ins = X86Instruction(0, 3, name, width, Reg(0), Reg(1))
                        cpu = self.execute(ins, left, right)
                        expected_result = left if name in ("cmp", "test") else (
                            (left & ~255) | result if width == 8 else result)
                        self.assertEqual(cpu.registers[0], expected_result)
                        for flag, value in expected.items():
                            self.assertEqual(cpu.registers[flag], value, f"flag r{flag}")

    def test_all_conditions(self):
        for flags in range(32):
            cf, pf, zf, sf, of = ((flags >> n) & 1 for n in range(5))
            conditions = [of, not of, cf, not cf, zf, not zf, cf or zf, not (cf or zf),
                          sf, not sf, pf, not pf, sf != of, sf == of,
                          zf or sf != of, not zf and sf == of]
            for condition, expected in enumerate(conditions):
                ins = X86Instruction(0, 3, "jcc", target=100, condition=condition)
                code = translate(ins, 0x1000)
                memory = Memory()
                memory.map(0x1000, len(code), "rx", code)
                cpu = CPU(memory, 0x1000)
                for register, value in zip((CF, PF, ZF, SF, OF), (cf, pf, zf, sf, of)):
                    cpu.registers[register] = value
                cpu.run()
                self.assertEqual(cpu.registers[RIP], 100 if expected else 3)

    def test_high_byte_aliasing_and_low_byte_preservation(self):
        # ADD AH, AL must snapshot both sources before merging the byte result.
        ins = X86Instruction(0, 2, "add", 8, Reg(0, 8), Reg(0))
        cpu = self.execute(ins, 0x123456789abc1002)
        self.assertEqual(cpu.registers[0], 0x123456789abc1202)
        ins = X86Instruction(0, 2, "mov", 32, Reg(0), Reg(0))
        self.assertEqual(self.execute(ins, MASK64).registers[0], 0xffffffff)


class RuntimeTests(unittest.TestCase):
    def test_minimal_elf_and_accounting(self):
        result = run_binary(elf(exit_code(7)), mode="reference")
        self.assertEqual(result.exit_code, 7)
        self.assertEqual(result.guest_instructions, 3)
        self.assertEqual(result.translations, 3)
        self.assertGreater(result.orbit_instructions, result.guest_instructions)
        t = result.timings
        self.assertEqual(t.total_ns, t.load_ns + t.translation_ns + t.execution_ns + t.services_ns + t.dispatch_ns)
        self.assertGreater(t.total_ns, 0)
        self.assertGreaterEqual(t.dispatch_ns, 0)
        if result.pipeline_cpu_time_ns is not None:
            self.assertTrue(all(value >= 0 for value in result.pipeline_cpu_time_ns.values()))

    def test_bss_initialization(self):
        runtime = Runtime(elf(exit_code(), b"hello", bss=16))
        self.assertEqual(runtime.memory.read(DATA, 21), b"hello" + bytes(16))

    def test_fault_restores_guest_instruction_state(self):
        # ADD [RAX], EBX faults on its write to RX code, after calculating flags.
        runtime = Runtime(elf(bytes.fromhex("01 18") + exit_code()))
        runtime.cpu.registers[0] = TEXT
        runtime.cpu.registers[3] = 1
        before = runtime.cpu.registers.copy()
        original = runtime.memory.read(TEXT, 4)
        with self.assertRaisesRegex(OrbitError, "x86 pc.*w access fault"):
            runtime.run()
        self.assertEqual(runtime.cpu.registers, before)
        self.assertEqual(runtime.memory.read(TEXT, 4), original)

    def test_unsupported_instruction_and_syscall(self):
        for code, message in ((b"\x0f\x0b", "unsupported x86 opcode"),
                              (bytes.fromhex("b8 27 00 00 00 0f 05"), "unsupported Linux")):
            with self.subTest(code=code), self.assertRaisesRegex(OrbitError, message):
                run_binary(elf(code))

    def test_infinite_loop_budget_and_cache(self):
        runtime = Runtime(elf(bytes.fromhex("eb fe")))
        with self.assertRaisesRegex(OrbitError, "budget exhausted"):
            runtime.run(max_guest_steps=20)
        self.assertEqual(len(runtime.cache), 1)
        self.assertEqual(runtime.guest_steps, 20)

    def test_rejects_malformed_elf(self):
        for data in (b"", b"ELF" * 30, elf(exit_code())[:100]):
            with self.subTest(size=len(data)), self.assertRaises(OrbitError):
                run_binary(data)

    def test_rejects_unsupported_and_malformed_elf_segments(self):
        mutations = (
            (16, "<H", 3),  # PIE
            (64, "<I", 3),  # PT_INTERP
            (68, "<I", 7),  # Writable executable code
            (54, "<H", 55),  # Incorrect program-header size
            (96, "<Q", 1 << 40),  # File extent outside the input
            (104, "<Q", 1),  # File size exceeds memory size
            (112, "<Q", 3),  # Invalid segment alignment
            (24, "<Q", DATA),  # Non-executable entry
        )
        for offset, fmt, value in mutations:
            data = bytearray(elf(exit_code()))
            struct.pack_into(fmt, data, offset, value)
            with self.subTest(offset=offset), self.assertRaises(OrbitError):
                run_binary(bytes(data))

    def test_write_bad_descriptor_and_buffer(self):
        # mov eax,1; mov edi,fd; mov esi,0; mov edx,1; syscall
        for fd, expected_errno in ((99, 9), (1, 14)):
            code = (bytes.fromhex("b8 01 00 00 00 bf") + struct.pack("<I", fd)
                    + bytes.fromhex("be 00 00 00 00 ba 01 00 00 00 0f 05")
                    + bytes.fromhex("89 c7 b8 3c 00 00 00 0f 05"))
            result = run_binary(elf(code))
            self.assertEqual(result.exit_code, (-expected_errno) & 255)
            self.assertEqual(result.stdout, b"")

    def test_benchmark_rejects_invalid_limits(self):
        for options in ({"runs": 0}, {"warmup": -1}, {"timeout": 0}, {"timeout": float("nan")}, {"mode": "unknown"}):
            with self.subTest(options=options), self.assertRaises(OrbitError):
                benchmark("not-opened-for-invalid-limits", **options)
