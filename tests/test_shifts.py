import unittest

from orbit.errors import DecodeError, OrbitError
from orbit.isa import MASK64
from orbit.runtime import MODES, Runtime
from orbit.translate import RIP
from orbit.x86 import Imm, Reg
from tests.helpers import TEXT, elf
from tests.test_blocks import observed_flags
from tests.test_x86_scalar import instruction


def shift_code(name, width, form, count=0, dest=0):
    group = {"shl": 4, "shr": 5, "sar": 7}[name]
    rex = 0x40 | (8 if width == 64 else 0) | (1 if dest >= 8 else 0)
    opcode = {"one": 0xd1, "imm": 0xc1, "cl": 0xd3}[form]
    return ((bytes([rex]) if rex != 0x40 else b"") + bytes([opcode, 0xc0 | group << 3 | (dest & 7)])
            + (bytes([count]) if form == "imm" else b""))


class ShiftTests(unittest.TestCase):
    def run_prefix(self, code, regs, mode, steps):
        runtime = Runtime(elf(code + b"\x0f\x0b"), mode)
        for reg, value in regs.items():
            runtime.cpu.registers[reg] = value
        with self.assertRaisesRegex(OrbitError, "budget exhausted"):
            runtime.run(max_guest_steps=steps)
        self.assertEqual(runtime.cpu.registers[RIP], TEXT + len(code))
        return runtime

    def test_decode_forms(self):
        for code, name, width, dest, count in (
            ("d1 e0", "shl", 32, 0, Imm(1)), ("49 d1 e8", "shr", 64, 8, Imm(1)),
            ("48 c1 f8 ff", "sar", 64, 0, Imm(255)), ("41 c1 e1 00", "shl", 32, 9, Imm(0)),
            ("d3 e9", "shr", 32, 1, Reg(1)), ("49 d3 f8", "sar", 64, 8, Reg(1)),
        ):
            with self.subTest(code=code):
                ins = instruction(code)
                self.assertEqual((ins.name, ins.width, ins.destination, ins.source, ins.end),
                                 (name, width, Reg(dest), count, len(bytes.fromhex(code))))

    def test_reject_out_of_scope_and_truncated_forms(self):
        for code in ("d0 e0", "d2 e8", "c0 f8 01", "66 d1 e0", "48 d1 20", "d3 28",
                     "c1 38 01", "d1 c0", "d1 c8", "d1 d0", "d1 d8", "d1 f0", "d1", "c1 e0"):
            with self.subTest(code=code), self.assertRaises(DecodeError):
                instruction(code)

    def test_results_counts_and_all_modeled_flags(self):
        for name in ("shl", "shr", "sar"):
            for width in (32, 64):
                mask, sign = (1 << width) - 1, 1 << (width - 1)
                for form in ("one", "imm", "cl"):
                    counts = (1,) if form == "one" else (0, 1, 2, width - 1, width, width + 1, 128, 255)
                    for count in counts:
                        n = count % width
                        code = bytes.fromhex("83 ea 01") + shift_code(name, width, form, count, 8)  # SUB EDX,1
                        for value in (0, 1, MASK64, sign, sign - 1, 0xfeedface81234567):
                            a = value & mask
                            if name == "shl":
                                result = (a << n) & mask
                                cf = int(bool((a << n) & (mask + 1)))
                                of = int(bool((a ^ result) & sign)) if n == 1 else 0
                            else:
                                signed_a = a - mask - 1 if name == "sar" and a & sign else a
                                result = (signed_a >> n) & mask
                                cf = (a >> (n - 1)) & 1 if n else 0
                                of = int(name == "shr" and n == 1 and bool(a & sign))
                            flags = (0x202 | cf | (int((result & 255).bit_count() % 2 == 0) << 2)
                                     | (int(result == 0) << 6) | (int(result >= sign) << 7) | (of << 11))
                            for mode in MODES:
                                with self.subTest(name=name, mode=mode, width=width, form=form, count=count, value=value):
                                    r = self.run_prefix(code, {8: value, 1: 0xfeed0000 | count, 2: 0x80000000}, mode, 2)
                                    self.assertEqual(r.cpu.registers[8], result)
                                    self.assertEqual(observed_flags(r), flags if n else 0xa16)

    def test_cl_alias_cached_and_consecutive_zero_shifts(self):
        # CMP EAX,0; SETS DL; SHR ECX,CL; MOV ECX,64; SAR RCX,CL; SETS BL; SETO SIL.
        code = bytes.fromhex("83 f8 00 0f 98 c2 d3 e9 b9 40 00 00 00 48 d3 f9 0f 98 c3 40 0f 90 c6")
        for mode in MODES:
            for count in (32, 33):
                with self.subTest(mode=mode, count=count):
                    r = self.run_prefix(code, {0: 0x80000000, 1: 0xdeadbeef80000000 | count}, mode, 7)
                    self.assertEqual(r.cpu.registers[1:4], [64, 1, int(count == 32)])
                    self.assertEqual(r.cpu.registers[6], int(count == 33))

    def test_dead_shift_and_precise_budgets(self):
        # ADD; SHL by CL; SHR by 32 (= no flag write); SETO DL; CMP; SAR by CL; JMP to itself.
        data = elf(bytes.fromhex("83 c0 01 d3 e0 c1 e8 20 0f 90 c2 83 f8 00 d3 f8 eb fe"))
        for cl in (0, 1, 33):
            def run(mode, **kwargs):
                r = Runtime(data, mode)
                r.cpu.registers[:2] = [0x7fffffff, cl]
                with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                    r.run(**kwargs)
                state = (r.cpu.registers[:16], r.cpu.registers[RIP], observed_flags(r))
                return r, state

            states = [run("reference", max_guest_steps=n)[1] for n in range(8)]
            for mode in ("lazy", "optimized"):
                for n in range(8):
                    self.assertEqual(run(mode, max_guest_steps=n)[1], states[n])
                for budget in range(0, 150, 3):
                    r, state = run(mode, max_orbit_steps=budget)
                    self.assertLessEqual(r.cpu.steps, budget)
                    self.assertEqual(state, states[min(r.guest_steps, 7)])
