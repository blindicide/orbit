import struct
import unittest

from orbit.cpu import CPU
from orbit.errors import DecodeError, ExecutionLimit, MemoryFault
from orbit.isa import CONTROL, MASK64, Op, WIDTHS, decode, encode
from orbit.memory import Memory


class EncodingTests(unittest.TestCase):
    def test_round_trip(self):
        for op in Op:
            for width in WIDTHS:
                if op in CONTROL and width != 64:
                    continue
                code = encode(op, width=width)
                ins = decode(lambda a, n: code[a:a+n], 0)
                self.assertEqual((ins.op, ins.width, ins.size), (op, width, len(code)))

    def test_rejects_reserved_opcode_length_fields_and_alignment(self):
        for word in (0, 1 << 31, 3 | (int(Op.ADD) << 2),
                     (int(Op.TRAP) << 2) | 2 | (1 << 10) | (3 << 25)):
            with self.subTest(word=word), self.assertRaises(DecodeError):
                decode(lambda a, n: struct.pack("<I", word), 0)
        with self.assertRaises(DecodeError):
            decode(lambda a, n: b"", 1)

    def test_fetches_only_required_bytes(self):
        memory = Memory()
        memory.map(0, 4, "x", encode(Op.ADD))
        self.assertEqual(decode(memory.fetch, 0).op, Op.ADD)
        memory = Memory()
        memory.map(0, 4, "x", encode(Op.MOVI)[:4])
        with self.assertRaises(MemoryFault):
            decode(memory.fetch, 0)


class CPUTests(unittest.TestCase):
    def machine(self, code):
        memory = Memory()
        memory.map(0, len(code), "rx", code)
        return CPU(memory)

    def test_arithmetic_aliases_and_zero_extension(self):
        for width in WIDTHS:
            with self.subTest(width=width):
                cpu = self.machine(encode(Op.ADD, 1, 1, 2, width))
                cpu.registers[1] = MASK64
                cpu.registers[2] = 2
                cpu.step()
                self.assertEqual(cpu.registers[1], 1)
                cpu = self.machine(encode(Op.SUB, 1, 1, 2, width))
                cpu.registers[2] = 1
                cpu.step()
                self.assertEqual(cpu.registers[1], (1 << width) - 1)

    def test_shifts_use_full_unmasked_count(self):
        for width in WIDTHS:
            for count in (0, width - 1, width, width + 1, MASK64):
                for op in (Op.SHL, Op.SHR, Op.SAR):
                    with self.subTest(width=width, count=count, op=op):
                        cpu = self.machine(encode(op, 0, 1, 2, width))
                        cpu.registers[1] = MASK64
                        cpu.registers[2] = count
                        cpu.step()
                        mask = (1 << width) - 1
                        expected = (mask << count) & mask if op == Op.SHL and count < width else 0
                        if op == Op.SHR:
                            expected = mask >> count if count < width else 0
                        if op == Op.SAR:
                            expected = mask
                        self.assertEqual(cpu.registers[0], expected)

    def test_signed_and_unsigned_comparisons(self):
        for op, expected in ((Op.LTS, 1), (Op.LTU, 0), (Op.EQ, 0)):
            cpu = self.machine(encode(op, 0, 1, 2, 8))
            cpu.registers[1] = 255
            cpu.step()
            self.assertEqual(cpu.registers[0], expected)

    def test_load_store_little_endian_and_unaligned(self):
        code = encode(Op.STORE, 1, 2, width=32) + encode(Op.LOAD, 3, 2, width=32)
        cpu = self.machine(code)
        cpu.memory.map(0x100, 16, "rw")
        cpu.registers[1:3] = [0x11223344, 0x101]
        cpu.step()
        cpu.step()
        self.assertEqual(cpu.memory.read(0x101, 4), b"\x44\x33\x22\x11")
        self.assertEqual(cpu.registers[3], 0x11223344)

    def test_faulting_load_preserves_register_and_pc(self):
        cpu = self.machine(encode(Op.LOAD, 1, 2))
        cpu.registers[1:3] = [123, 0x100]
        before = cpu.registers.copy()
        with self.assertRaises(MemoryFault):
            cpu.step()
        self.assertEqual(cpu.registers, before)
        self.assertEqual(cpu.pc, 0)

    def test_branch_and_trap(self):
        cpu = self.machine(encode(Op.JMP, immediate=16) + encode(Op.ADD)
                           + encode(Op.TRAP, immediate=123))
        cpu.step()
        self.assertEqual(cpu.pc, 16)
        self.assertEqual(cpu.run().reason, 123)
        self.assertEqual(cpu.pc, 16)
        cpu = self.machine(encode(Op.JNZ, 1, immediate=1))
        cpu.step()  # A bad target is not inspected on an untaken branch.
        self.assertEqual(cpu.pc, 12)
        cpu.pc = 0
        cpu.registers[1] = 1
        with self.assertRaises(DecodeError):
            cpu.step()
        self.assertEqual(cpu.pc, 0)

    def test_budget(self):
        cpu = self.machine(encode(Op.JMP, immediate=0))
        with self.assertRaises(ExecutionLimit):
            cpu.run(10)
        self.assertEqual(cpu.steps, 10)


class MemoryTests(unittest.TestCase):
    def test_cross_region_store_is_prevalidated(self):
        memory = Memory()
        memory.map(0, 4, "rw", b"abcd")
        memory.map(4, 4, "r", b"efgh")
        with self.assertRaises(MemoryFault):
            memory.write(2, b"1234")
        self.assertEqual(memory.read(0, 8), b"abcdefgh")

    def test_transactions_overlap_and_rollback(self):
        memory = Memory()
        memory.map(0, 8, "rw", b"abcdefgh")
        memory.begin()
        memory.write(1, b"1234")
        memory.write(3, b"XX")
        self.assertEqual(memory.read(0, 8), b"a12XXfgh")
        memory.rollback()
        self.assertEqual(memory.read(0, 8), b"abcdefgh")
        memory.begin()
        memory.write(0, b"123")
        memory.commit()
        self.assertEqual(memory.read(0, 8), b"123defgh")

    def test_address_bounds_overlap_and_resources(self):
        memory = Memory(limit=8)
        memory.map(MASK64 - 3, 4, "rw")
        memory.write(MASK64, b"x")
        with self.assertRaises(MemoryFault):
            memory.read(MASK64, 2)
        with self.assertRaises(MemoryFault):
            memory.map(MASK64, 1, "rw")
        with self.assertRaises(MemoryFault):
            memory.map(0, 5, "rw")
