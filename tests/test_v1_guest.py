import unittest

from orbit.errors import DecodeError, ExecutionLimit, MemoryFault, OrbitError
from orbit.isa import MASK64
from orbit.runtime import MODES, Runtime
from orbit.translate import RIP
from orbit.x86 import Address, Reg
from tests.helpers import DATA, TEXT, elf
from tests.test_blocks import observed_flags
from tests.test_x86_scalar import instruction


def state(runtime):
    return runtime.cpu.registers[:16], runtime.cpu.registers[RIP], observed_flags(runtime)


class GuestV1Tests(unittest.TestCase):
    def test_decoding_and_scope(self):
        for code, name, width, dest, src, source_width, cc in (
            ("0f bf e4", "movsx", 32, 4, Reg(4), 16, None),
            ("4d 0f b7 c9", "movzx", 64, 9, Reg(9), 16, None),
            ("48 0f bf 05 01 00 00 00", "movsx", 64, 0,
             Address(displacement=1, rip_relative=True), 16, None),
            ("4f 0f af 44 ec f8", "imul", 64, 8, Address(12, 13, 8, -8), None, None),
            ("0f af 00", "imul", 32, 0, Address(0), None, None),
            ("4d 0f 4f c1", "cmovcc", 64, 8, Reg(9), None, 15),
        ):
            with self.subTest(code=code):
                ins = instruction(code)
                self.assertEqual((ins.name, ins.width, ins.destination, ins.source,
                                  ins.source_width, ins.condition, ins.end),
                                 (name, width, Reg(dest), src, source_width, cc, len(bytes.fromhex(code))))
        for code in ("66 0f 44 c1", "0f 44 00", "0f 44", "0f bf 04", "0f af 05 00", "6b 00 02"):
            with self.subTest(code=code), self.assertRaises(DecodeError):
                instruction(code)

    def run_prefix(self, mode, code, registers, steps, data=b""):
        r = Runtime(elf(bytes.fromhex(code) + b"\x0f\x0b", data), mode)
        for reg, value in registers.items():
            r.cpu.registers[reg] = value & MASK64
        with self.assertRaises(ExecutionLimit):
            r.run(max_guest_steps=steps)
        return r

    def test_word_extension_values_aliases_and_exact_load_width(self):
        for mode in MODES:
            for code, registers, dest, expected in (
                ("0f bf c4", {4: 0xabcd8001}, 0, 0xffff8001),
                ("4d 0f b7 c9", {9: MASK64}, 9, 65535),
                ("48 0f bf 00", {0: DATA}, 0, MASK64 - 32766),
                ("0f b7 00", {0: DATA}, 0, 32769),
            ):
                with self.subTest(mode=mode, code=code):
                    r = self.run_prefix(mode, "29 d2 " + code, registers, 2, b"\x01\x80")
                    self.assertEqual(r.cpu.registers[dest], expected)
                    self.assertEqual(observed_flags(r), 0x246)

    def test_all_cmov_conditions_and_flag_liveness(self):
        # CMP EAX,1 creates four distinct flag patterns. A later CMP overwrites
        # those flags, so the first CMP must stay live specifically for CMOVcc.
        for mode in MODES:
            for left, base in ((0, (0, 1, 0, 1, 1, 1, 1, 1)),
                               (1, (0, 0, 1, 1, 0, 1, 0, 1)),
                               (3, (0, 0, 0, 0, 0, 0, 0, 0)),
                               (0x80000000, (1, 0, 0, 0, 0, 1, 1, 1))):
                for width, rex in ((32, "45"), (64, "4d")):
                    old, new = 0xace0000012345678, 0xbad0000087654321
                    for cc in range(16):
                        with self.subTest(mode=mode, left=left, width=width, cc=cc):
                            expected = new if base[cc // 2] ^ (cc & 1) else old
                            code = f"83 f8 01 {rex} 0f {0x40 + cc:02x} c1 39 d2"
                            r = self.run_prefix(mode, code, {0: left, 8: old, 9: new}, 3)
                            self.assertEqual(r.cpu.registers[8], expected & ((1 << width) - 1))
                            self.assertEqual(r.cpu.registers[9], new)
        for mode in MODES:
            # False CMOVZ EAX,EAX with initial flags still zeros the high half.
            r = self.run_prefix(mode, "0f 44 c0", {0: MASK64}, 1)
            self.assertEqual(r.cpu.registers[0], 0xffffffff)
            self.assertEqual(observed_flags(r), 0x202)

    def test_memory_imul_uses_old_destination_and_saved_operands(self):
        for mode in MODES:
            for width, code in ((32, "41 0f af 04 88"), (64, "49 0f af 04 88")):
                limit = 1 << (width - 1)
                for a, b in ((17, -5), (-limit, -1), (limit - 1, 2), (0, 0)):
                    # IMUL [R8+RCX*4], then clear R8, change RCX and read both flags.
                    tail = "41 b8 00 00 00 00 b9 00 00 00 00 0f 90 c2 0f 92 c3"
                    raw = b"pad!" + b.to_bytes(width // 8, "little", signed=True)
                    with self.subTest(mode=mode, width=width, a=a, b=b):
                        r = self.run_prefix(mode, code + " " + tail, {0: a, 1: 1, 8: DATA}, 5, raw)
                        overflow = int(not -limit <= a * b < limit)
                        self.assertEqual(r.cpu.registers[:4], [a * b & (2 * limit - 1), 0, overflow, overflow])
                        self.assertEqual(observed_flags(r), 0x202 | overflow * 0x801)

    def test_memory_source_fault_rollback_and_budget_prefixes(self):
        # CMP; IMUL EAX,[RCX]; MOVSX ESI,AX; CMOVO EDX,EAX; self-loop.
        code = bytes.fromhex("39 d2 0f af 01 0f bf f0 0f 40 d0 eb fe")

        def run(mode, raw, error, **kwargs):
            r = Runtime(elf(code, raw), mode)
            r.cpu.registers[:3] = [0xdeadbeef7fffffff, DATA, 0x1234]
            with self.assertRaises(OrbitError) as caught:
                r.run(**kwargs)
            self.assertIsInstance(caught.exception.__cause__ or caught.exception, error)
            return r

        raw = b"\x02\x00\x00\x00"
        expected = [state(run("reference", raw, ExecutionLimit, max_guest_steps=n)) for n in range(6)]
        for mode in MODES:
            fault = run(mode, raw[:3], MemoryFault)
            self.assertEqual(fault.guest_steps, 1)
            self.assertEqual(state(fault), expected[1])
            self.assertEqual(fault.cpu.registers[RIP], TEXT + 2)
            self.assertEqual(fault.memory.read(DATA, 3), raw[:3])
            self.assertIsNone(fault.memory.pending)
            for n in range(6):
                self.assertEqual(state(run(mode, raw, ExecutionLimit, max_guest_steps=n)), expected[n])
            for n in range(90):
                r = run(mode, raw, ExecutionLimit, max_orbit_steps=n)
                self.assertLessEqual(r.cpu.steps, n)
                self.assertEqual(state(r), expected[min(r.guest_steps, 5)])
