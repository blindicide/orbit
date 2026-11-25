import unittest

from orbit.cpu import CPU
from orbit.errors import ArithmeticFault, DecodeError, MemoryFault
from orbit.isa import MASK64, Op, WIDTHS, decode, encode, indexed
from orbit.memory import Memory


class NativeV1Tests(unittest.TestCase):
    def cpu(self, code):
        memory = Memory()
        memory.map(0, len(code), "rx", code)
        return CPU(memory)

    def test_fixed_encodings(self):
        cases = ((Op.DIVU, (1, 2, 3, 64), 0, "5c043106"),
                 (Op.REMS, (1, 2, 3, 64), 0, "68043106"),
                 (Op.LOADX, (1, 2, 3, 32), indexed(8, -4), "72043104fcffffff03000000"),
                 (Op.JMPR, (0, 2, 0, 64), 0, "7c000106"))
        for op, fields, payload, raw in cases:
            with self.subTest(op=op):
                code = bytes.fromhex(raw)
                self.assertEqual(encode(op, *fields, immediate=payload), code)
                ins = decode(self.cpu(code).memory.fetch, 0)
                self.assertEqual((ins.op, ins.d, ins.a, ins.b, ins.width, ins.immediate), (op, *fields, payload))

    def test_quotient_remainder_and_precise_faults(self):
        for width in WIDTHS:
            mask, low = (1 << width) - 1, 1 << (width - 1)
            for op, a, b, expected in (
                (Op.DIVU, mask, 3, mask // 3), (Op.REMU, mask - 1, 7, (mask - 1) % 7),
                (Op.DIVS, -17, 5, -3), (Op.DIVS, 17, -5, -3), (Op.DIVS, -17, -5, 3),
                (Op.REMS, -17, 5, -2), (Op.REMS, 17, -5, 2), (Op.REMS, low, -1, None),
                (Op.DIVS, low, -1, None), (Op.DIVS, low, 1, low), (Op.DIVU, 5, 0, None),
                (Op.REMU, 5, 0, None), (Op.DIVS, 5, 0, None), (Op.REMS, 5, 0, None),
            ):
                for dest in (1, 2, 31):
                    with self.subTest(op=op, width=width, a=a, b=b, dest=dest):
                        cpu = self.cpu(encode(op, dest, 1, 2, width))
                        cpu.registers[1:3] = [a & MASK64, b & MASK64]
                        before = cpu.registers.copy()
                        if expected is None:
                            with self.assertRaises(ArithmeticFault):
                                cpu.step()
                            self.assertEqual((cpu.registers, cpu.pc, cpu.steps), (before, 0, 0))
                        else:
                            cpu.step()
                            before[dest] = expected & mask
                            self.assertEqual((cpu.registers, cpu.pc, cpu.steps), (before, 4, 1))

    def test_indexed_and_memory_source_alu(self):
        for width in WIDTHS:
            mask, size = (1 << width) - 1, width // 8
            for scale in (1, 2, 4, 8):
                payload = indexed(scale, -5)
                code = b"".join(encode(op, d, 1, 2, width, payload)
                                for op, d in ((Op.LEAX, 4), (Op.STOREX, 3), (Op.LOADX, 5), (Op.ADDM, 5)))
                cpu = self.cpu(code)
                cpu.registers[1:4] = [0x2000, 5, MASK64]
                address = 0x2000 + 5 * scale - 5
                cpu.memory.map(address, size, "rw")
                for _ in range(4):
                    cpu.step()
                self.assertEqual(cpu.registers[4:6], [address & mask, mask - 1])
                self.assertEqual(cpu.memory.read(address, size), b"\xff" * size)
                self.assertEqual((cpu.pc, cpu.steps), (48, 4))

    def test_address_wrap_alias_and_faults(self):
        payload = indexed(2, 1)
        cpu = self.cpu(encode(Op.LOADX, 1, 1, 2, 16, payload))
        cpu.registers[1:3] = [MASK64, 0x2000]
        cpu.memory.map(0x4000, 1, "r", b"\x81")
        with self.assertRaises(MemoryFault):
            cpu.step()
        self.assertEqual((cpu.registers[1], cpu.pc, cpu.steps), (MASK64, 0, 0))
        cpu.memory.map(0x4001, 1, "r", b"\x23")
        cpu.step()
        self.assertEqual(cpu.registers[1], 0x2381)
        cpu = self.cpu(encode(Op.STOREX, 3, 1, 2, 16, payload))
        cpu.registers[1:4] = [MASK64, 0x2000, 0x4242]
        cpu.memory.map(0x4000, 1, "rw", b"x")
        cpu.memory.map(0x4001, 1, "r", b"y")
        with self.assertRaises(MemoryFault):
            cpu.step()
        self.assertEqual((cpu.memory.read(0x4000, 2), cpu.pc, cpu.steps), (b"xy", 0, 0))

    def test_indexed_reserved_fields_and_indirect_control(self):
        for scale, disp in ((0, 0), (3, 1), (8, 1 << 31), (1, -(1 << 31) - 1)):
            with self.assertRaises(ValueError):
                indexed(scale, disp)
        with self.assertRaises(ValueError):
            encode(Op.LEAX, immediate=1 << 34)
        raw = bytearray(encode(Op.LEAX))
        raw[8] = 4
        with self.assertRaises(DecodeError):
            self.cpu(raw).step()
        with self.assertRaises(ValueError):
            encode(Op.JMPR, width=32)
        cpu = self.cpu(encode(Op.JMPR, a=1) + encode(Op.TRAP, immediate=42))
        cpu.registers[1] = 5
        with self.assertRaises(DecodeError):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (0, 0))
        cpu.registers[1] = 4
        event = cpu.run()
        self.assertEqual((event.pc, event.reason, cpu.steps), (4, 42, 2))
