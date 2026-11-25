import json
from itertools import product
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

from orbit.errors import OrbitError
from orbit.explain import explain
from orbit.isa import MASK64
from orbit.runtime import ARGV_LIMIT, INPUT_LIMIT, MODES, Runtime, run_binary
from orbit.translate import RIP
from tests.helpers import DATA, TEXT, elf, exit_code
from tests.test_blocks import observed_flags

ROOT = Path(__file__).resolve().parents[1]
ENGINES = ("python", "rust") if os.environ.get("ORBIT_RUST_LIB") else ("python",)


class ExplainTests(unittest.TestCase):
    def test_execution_counts_and_bytes(self):
        # mov ecx,5; sub ecx,1; jne sub; exit
        image = elf(bytes.fromhex("b9 05 00 00 00 83 e9 01 75 fb") + exit_code())
        for mode in MODES:
            for engine in ENGINES:
                report = explain(image, mode=mode, engine=engine)
                normal = run_binary(image, mode=mode, engine=engine)
                self.assertIsNone(report["failure"])
                self.assertEqual(report["exit_code"], 0)
                self.assertEqual(report["orbit_steps"], normal.orbit_instructions)
                self.assertEqual(sum(b["orbit_steps"] for b in report["blocks"]), report["orbit_steps"])
                self.assertEqual(sum(b["executions"] * len(b["guest"]) for b in report["blocks"]), 14)
                self.assertTrue(any(b["executions"] > 1 for b in report["blocks"]))
                for block in report["blocks"]:
                    self.assertEqual(block["orbit_bytes"], "".join(i["bytes"] for i in block["orbit"]))

    def test_failure_after_valid_prefix(self):
        report = explain(elf(bytes.fromhex("90 0f 0b 90")))
        self.assertEqual(report["guest_steps"], 1)
        self.assertEqual(report["failure"]["pc"], TEXT + 1)
        self.assertEqual(report["failure"]["bytes"], "0f0b")
        self.assertIn("unsupported", report["failure"]["reason"])


class GuestInputTests(unittest.TestCase):
    def test_stack_and_bounds(self):
        image = elf(exit_code())
        runtime = Runtime(image, argv=[b"app", b"", b"--literal"])
        sp = runtime.cpu.registers[4]
        self.assertEqual(sp % 16, 0)
        table = [int.from_bytes(runtime.memory.read(sp + 8 * i, 8), "little") for i in range(8)]
        self.assertEqual(table[0], 3)
        self.assertEqual(table[4:], [0] * 4)
        for address, expected in zip(table[1:4], (b"app\0", b"\0", b"--literal\0")):
            self.assertEqual(runtime.memory.read(address, len(expected)), expected)
        for options, diagnostic in (({"argv": [b"x\0y"]}, "NUL-free"),
                                    ({"argv": [b"x" * ARGV_LIMIT]}, "argv limit"),
                                    ({"argv": [b""] * ARGV_LIMIT}, "argv limit"),
                                    ({"stdin": b"x" * (INPUT_LIMIT + 1)}, "stdin limit")):
            with self.assertRaisesRegex(OrbitError, diagnostic):
                Runtime(image, **options)

    def test_read_fault_does_not_consume_and_eof(self):
        # Each independently dispatched syscall starts at the same guest IP.
        for mode in MODES:
            for engine in ENGINES:
                runtime = Runtime(elf(b"\x0f\x05", b"...."), mode, engine=engine, stdin=b"a\0b")
                regs = runtime.cpu.registers
                for fd, address, count, outcome, offset in (
                    (1, DATA, 3, -9, 0), (0, 0, 0, 0, 0), (0, DATA + 3, 2, -14, 0),
                    (0, DATA, 2, 2, 2), (0, DATA + 2, MASK64, 1, 3), (0, 0, 2, 0, 3),
                ):
                    regs[0], regs[7], regs[6], regs[2], regs[RIP] = 0, fd, address, count, TEXT
                    with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                        runtime.run(max_guest_steps=runtime.guest_steps + 1)
                    self.assertEqual(regs[0], outcome & MASK64)
                    self.assertEqual(runtime.stdin_offset, offset)
                self.assertEqual(runtime.memory.read(DATA, 4), b"a\0b.")


class WordIntegerTests(unittest.TestCase):
    def test_partial_writes_and_carry_chain(self):
        # cmp edx,1; mov r8w,0x7fff; inc r8w; seto bl; setc dl;
        # dec r8w; seto dh; setc bh; exit. Upper halves and both carry values matter.
        tail = bytes.fromhex("66 41 b8 ff 7f 66 41 ff c0 0f 90 c3 0f 92 c2 66 41 ff c8 0f 90 c6 0f 92 c7")
        # setc r9b caches carry; shl eax,cl with CL=0 takes the explicit path.
        for mode, engine, carry, setup in product(MODES, ENGINES, (0, 1), ("", "41 0f 92 c1", "d3 e0")):
            with self.subTest(mode=mode, engine=engine, carry=carry, setup=setup):
                code = bytes.fromhex("83 fa 01 " + setup) + tail + exit_code()
                runtime = Runtime(elf(code), mode, engine=engine)
                r = runtime.cpu.registers
                r[8], r[2], r[3] = 0xfedcba9800000000, 1 - carry, 0x765432100000ffff
                self.assertEqual(runtime.run().exit_code, 0)
                self.assertEqual(r[8], 0xfedcba9800007fff)
                self.assertEqual(r[2], 0x100 | carry)
                self.assertEqual(r[3], 0x7654321000000001 | (carry << 8))
                self.assertEqual(observed_flags(runtime), 0xa16 | carry)

    def test_word_address_and_last_byte_fault(self):
        code = bytes.fromhex("66 83 01 03")  # addw $3,(%rcx)
        for mode in MODES:
            for engine in ENGINES:
                runtime = Runtime(elf(code + exit_code(), b"\xff"), mode, engine=engine)
                runtime.cpu.registers[1] = DATA
                with self.assertRaisesRegex(OrbitError, "r access fault"):
                    runtime.run()
                self.assertEqual(runtime.memory.read(DATA, 1), b"\xff")
                self.assertEqual(runtime.guest_steps, 0)


@unittest.skipUnless(platform.system() == "Linux" and platform.machine() == "x86_64", "native Linux x86-64 comparisons")
class CompilerMatrixTests(unittest.TestCase):
    def test_both_compilers_and_optimization_levels(self):
        for compiler in ("gcc", "clang"):
            with self.subTest(compiler=compiler):
                if not shutil.which(compiler):
                    self.skipTest(f"{compiler} is not installed")
                self.check_compiler(compiler)

    def check_compiler(self, compiler):
        sample = bytes(range(256)) * 2 + b"tail-\n"
        fixtures = {
            "filter": (sample, ["-"], sample.replace(b"-", b"")),
            "weighted16": (b"", [], (1867).to_bytes(4, "little")),
            "word_counter": (b"", [], (89).to_bytes(2, "little")),
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, (stdin, args, expected) in fixtures.items():
                sources = [ROOT / "examples" / f"{name}.c"]
                if name == "filter":
                    sources.append(ROOT / "examples/filter-start.S")
                for opt in ("-O1", "-O2"):
                    with self.subTest(fixture=name, opt=opt):
                        path = Path(tmp) / f"{name}{opt}"
                        flags = ["-fno-tree-vectorize"] if compiler == "gcc" else ["-fno-vectorize", "-fno-slp-vectorize"]
                        build = subprocess.run([compiler, opt, "-fno-pie", "-static", "-nostdlib", "-ffreestanding",
                                                "-fno-stack-protector", "-fcf-protection=none", "-fno-unroll-loops",
                                                "-fno-asynchronous-unwind-tables", "-Wl,--build-id=none",
                                                *flags, *sources, "-o", path], capture_output=True, timeout=15)
                        self.assertEqual(build.returncode, 0, build.stderr)
                        native = subprocess.run([path, *args], input=stdin, capture_output=True, timeout=5)
                        self.assertEqual((native.returncode, native.stdout, native.stderr), (0, expected, b""))
                        for mode in MODES:
                            for engine in ENGINES:
                                result = run_binary(path.read_bytes(), mode=mode, engine=engine, stdin=stdin,
                                                    argv=[os.fsencode(path), *map(os.fsencode, args)])
                                self.assertEqual((result.exit_code, result.stdout, result.stderr), (0, expected, b""))
                        if name == "filter" and opt == "-O2":
                            for command in ("run", "explain"):
                                cli = subprocess.run([sys.executable, "-B", "-m", "orbit", command, path,
                                                      "--arg=-", "--stdin", *(["--json"] if command == "explain" else [])],
                                                     cwd=ROOT, input=stdin, capture_output=True, timeout=5)
                                self.assertEqual((cli.returncode, cli.stderr), (0, b""))
                                actual = bytes.fromhex(json.loads(cli.stdout)["stdout_hex"]) if command == "explain" else cli.stdout
                                self.assertEqual(actual, expected)
