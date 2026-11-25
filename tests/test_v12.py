from itertools import product
from pathlib import Path
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from orbit.errors import ArithmeticFault, DecodeError, MemoryFault, OrbitError
from orbit.explain import explain
from orbit.runtime import MODES, Runtime, run_binary
from orbit.translate import RIP
from orbit.x86 import Address, Reg
from tests.helpers import DATA, TEXT, elf, exit_code
from tests.test_blocks import observed_flags
from tests.test_v11 import ENGINES, ROOT
from tests.test_x86_scalar import instruction

MASK32 = (1 << 32) - 1


class DivisionTests(unittest.TestCase):
    def test_exact_decode_forms(self):
        for code, name, source in (("41 f7 f0", "div", Reg(8)),
                                   ("f7 3a", "idiv", Address(base=2)),
                                   ("f7 35 10 00 00 00", "div", Address(displacement=16, rip_relative=True)),
                                   ("99", "cdq", None)):
            i = instruction(code)
            self.assertEqual((i.name, i.width, i.source, i.end),
                             (name, 32, source, len(bytes.fromhex(code))))
        for code in ("f6 f0", "f6 f8", "66 f7 f0", "66 f7 f8", "48 f7 f0", "48 f7 f8", "66 99", "48 99", "f7"):
            with self.subTest(code=code), self.assertRaises(DecodeError):
                instruction(code)

    def test_full_dividend_register_aliases_and_memory(self):
        # Quotient and remainder are specified independently with integer math.
        cases = (
            ("f7 f1", (1 << 63) + 1, 0xffffffff, False, None),
            ("f7 f1", 0xfffffffeffffffff, 0xffffffff, False, None),  # max quotient
            ("f7 f0", 10, 10, False, None),  # EAX divisor
            ("f7 fa", -17, -1, True, None),  # EDX divisor
            ("f7 f9", 0x100000001, -4, True, None),
            ("f7 f9", -0x100000005, 4, True, None),
            ("f7 f9", -(1 << 31), 1, True, None),
            ("f7 f9", 17, -5, True, None),
            ("f7 f9", -17, -5, True, None),
            ("f7 3a", (DATA << 32) + 77, 0x40000000, True, DATA),  # address uses EDX
            ("f7 38", -(1 << 32) + DATA, -7, True, DATA),  # address uses EAX
            ("f7 35 d8 ff 1f 00", 0xffffffff, 7, False, DATA),  # RIP-relative after prefix
        )
        prefix = bytes.fromhex("83 fb 00")  # cmp ebx,0; set nonzero flags before division
        for mode, engine, (code, dividend, divisor, signed, address) in product(MODES, ENGINES, cases):
            with self.subTest(mode=mode, engine=engine, code=code, dividend=dividend, divisor=divisor):
                # Use a computed displacement for RIP-relative DATA.
                op = bytes.fromhex(code)
                if op[:2] == b"\xf7\x35":
                    op = op[:2] + struct.pack("<i", DATA - TEXT - len(prefix) - len(op))
                data = struct.pack("<I", divisor & MASK32) if address is not None else b""
                runtime = Runtime(elf(prefix + op, data), mode, engine=engine)
                r = runtime.cpu.registers
                r[0] = (dividend & MASK32) | (0xabcdef00 << 32)
                r[2] = ((dividend >> 32) & MASK32) | (0xfedcba00 << 32)
                if op[:2] == b"\xf7\x3a":
                    r[2] = DATA
                elif op[:2] == b"\xf7\x38":
                    r[0] = DATA
                r[1] = (divisor & MASK32) | (0xaabbccdd << 32)
                with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                    runtime.run(max_guest_steps=2)
                quotient = abs(dividend) // abs(divisor)
                if signed and (dividend < 0) != (divisor < 0):
                    quotient = -quotient
                self.assertEqual((r[0], r[2]), (quotient & MASK32, (dividend - quotient * divisor) & MASK32))
                self.assertEqual(r[RIP], TEXT + len(prefix) + len(op))
                self.assertEqual(observed_flags(runtime), 0x202)

    def test_fault_priority_singleton_and_rollback(self):
        prefix = bytes.fromhex("83 fb 01 90")  # successful prefix must survive the fault
        cases = (
            ("f7 f1", 1, 0, 0, ArithmeticFault, "division by zero"),
            ("f7 f1", 0, 1, 1, ArithmeticFault, "quotient overflow"),
            ("f7 f9", 1 << 31, 0, 1, ArithmeticFault, "quotient overflow"),
            ("f7 f9", 0x7fffffff, MASK32, 1, ArithmeticFault, "quotient overflow"),
            ("f7 f9", 0, 1 << 31, MASK32, ArithmeticFault, "signed division overflow"),
            ("f7 31", 0, 1, DATA, ArithmeticFault, "division by zero"),
            ("f7 31", 0, 1, DATA + 1, MemoryFault, "r access fault"),
        )
        for mode, engine, (code, low, high, rcx, cause, diagnostic) in product(MODES, ENGINES, cases):
            with self.subTest(mode=mode, engine=engine, code=code, rcx=rcx, diagnostic=diagnostic):
                runtime = Runtime(elf(prefix + bytes.fromhex(code) + exit_code(), bytes(4)), mode, engine=engine)
                r = runtime.cpu.registers
                r[0], r[2], r[1] = low | (1 << 40), high | (1 << 41), rcx
                with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                    runtime.run(max_guest_steps=2)
                self.assertEqual(runtime.guest_steps, 2)
                self.assertEqual(r[RIP], TEXT + len(prefix))
                block = runtime.compile(r[RIP])
                self.assertEqual(len(block.instructions), 1)
                snapshot = (r.copy(), runtime.cpu.pc, runtime.pending_flags, runtime.dispatches)
                with self.assertRaisesRegex(OrbitError, rf"{r[RIP]:#x}: .*{diagnostic}") as cm:
                    runtime.run()
                self.assertIsInstance(cm.exception.__cause__, cause)
                self.assertEqual((r, runtime.cpu.pc, runtime.pending_flags, runtime.dispatches), snapshot)
                self.assertEqual(runtime.memory.read(DATA, 4), bytes(4))
                self.assertEqual(runtime.guest_steps, 2)

    def test_cdq_cdqe_and_neg(self):
        # cmp ecx,1; cdq; cdqe. High-half writes and flag preservation matter.
        for mode, engine, value in product(MODES, ENGINES, (0, 0x7fffffff, 0x80000000, MASK32)):
            runtime = Runtime(elf(bytes.fromhex("83 f9 01 99 48 98")), mode, engine=engine)
            r = runtime.cpu.registers
            r[0], r[2] = (0x362a << 32) | value, 0xfedcba9876543210
            with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                runtime.run(max_guest_steps=3)
            high = MASK32 if value >> 31 else 0
            self.assertEqual((r[0], r[2]), ((high << 32) | value, high))
            self.assertEqual(observed_flags(runtime), 0x297)

        for mode, engine, (code, value, result, flags) in product(MODES, ENGINES, (
            ("f7 d8", 1 << 32, 0, 0x246),
            ("f7 d8", 1 << 31, 1 << 31, 0xa87),
            ("48 f7 d8", 1, (1 << 64) - 1, 0x297),
        )):
            runtime = Runtime(elf(bytes.fromhex(code)), mode, engine=engine)
            runtime.cpu.registers[0] = value
            with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                runtime.run(max_guest_steps=1)
            self.assertEqual(runtime.cpu.registers[0], result)
            self.assertEqual(observed_flags(runtime), flags)


class BranchLoweringTests(unittest.TestCase):
    def test_compare_branch_executes_both_paths_with_fewer_steps(self):
        # add ecx,1; cmp ecx,3; jne start; exit. The two taken branches and
        # one fallthrough cost 56 native steps with the v1.1 lowering.
        data = elf(bytes.fromhex("83 c1 01 83 f9 03 75 f8") + exit_code())
        for engine in ENGINES:
            runtime = Runtime(data, engine=engine)
            self.assertEqual(runtime.run().exit_code, 0)
            self.assertEqual(observed_flags(runtime), 0x246)
            report = explain(data, engine=engine)
            loop = [b for b in report["blocks"] if b["guest"][0]["ip"] == TEXT]
            self.assertEqual(sum(b["executions"] for b in loop), 3)
            self.assertLess(sum(b["orbit_steps"] for b in loop), 56)


@unittest.skipUnless((platform.system(), platform.machine()) == ("Linux", "x86_64"), "native Linux x86-64")
class StarterKitTests(unittest.TestCase):
    def build(self, compiler, opt, output, *sources):
        cmd = [sys.executable, "-B", "-m", "orbit", "cc", "--compiler", compiler, f"-O{opt}",
               "-o", output, *sources]
        result = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=20)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))

    def test_stats_compiler_matrix_with_oracle(self):
        error = (1, b"", b"stats: invalid input or too many integers\n")
        fixtures = [(b" \t\r\n", []), (b"-5 +20\v4\f-7", [-5, 20, 4, -7]),
                    (b"-9 4", [-9, 4]), (b"-0 +0", [0, 0]),
                    (b"-2147483648 -2147483648 2", [-(1 << 31), -(1 << 31), 2]),
                    (b"2147483647 2147483647 -15", [0x7fffffff, 0x7fffffff, -15]),
                    (b" " * 254 + b"-123\r+4", [-123, 4]),
                    *((bad, None) for bad in (b"2147483648", b"-2147483649", b"4a", b"+", b"1\0"))]
        for compiler, opt in product(("gcc", "clang"), (1, 2)):
            with self.subTest(compiler=compiler, opt=opt):
                if not shutil.which(compiler):
                    self.skipTest(f"{compiler} is not installed")
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "stats"
                    self.build(compiler, opt, path, ROOT / "examples/stats.c")
                    image = path.read_bytes()
                    for stdin, values in fixtures:
                        expected = error
                        if values is not None:
                            text = f"count={len(values)}\n"
                            if values:
                                total = sum(values)
                                avg = abs(total) // len(values) * (-1 if total < 0 else 1)
                                text += f"min={min(values)}\nmax={max(values)}\navg={avg}\n"
                            expected = (0, text.encode(), b"")
                        with self.subTest(stdin=stdin):
                            native = subprocess.run([path], input=stdin, capture_output=True, timeout=5)
                            self.assertEqual((native.returncode, native.stdout, native.stderr), expected)
                            for engine, mode in product(ENGINES, MODES):
                                result = run_binary(image, engine=engine, mode=mode, stdin=stdin)
                                self.assertEqual((result.exit_code, result.stdout, result.stderr), expected)

    def test_startup_arguments_and_multiple_sources(self):
        if not shutil.which("gcc"):
            self.skipTest("gcc is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            main, help_c, output = (directory / name for name in ("main.c", "helper.c", "example"))
            main.write_text('int emit(const char *);\nint main(int n, char **v) {\n'
                            '    if (n != 2 || v[2]) return 64;\n'
                            '    return emit(v[1]) + 23;\n}\n')
            help_c.write_text('#include "orbit.h"\nint emit(const char *s) { return puts(s); }\n')
            self.build("gcc", 2, output, main, help_c)
            native = subprocess.run([output, "hello"], capture_output=True, timeout=5)
            expected = (23, b"hello\n", b"")
            self.assertEqual((native.returncode, native.stdout, native.stderr), expected)
            for engine in ENGINES:
                result = run_binary(output.read_bytes(), argv=[b"example", b"hello"], engine=engine)
                self.assertEqual((result.exit_code, result.stdout, result.stderr), expected)
            self.assertEqual(run_binary(output.read_bytes()).exit_code, 64)
