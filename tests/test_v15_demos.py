from itertools import product
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import tempfile
import unittest

from orbit.cbuild import build_c
from orbit.errors import OrbitError
from orbit.runtime import MODES, Runtime, run_binary
from orbit.trace import trace
from orbit.translate import RIP
from tests.helpers import DATA, TEXT, elf, exit_code
from tests.test_blocks import observed_flags
from tests.test_v11 import ENGINES, ROOT


class GuestMulTests(unittest.TestCase):
    def test_mul64_outputs_aliases_and_flags(self):
        for mode, engine in product(MODES, ENGINES):
            for code, a, b, data in (
                (b"\x48\xf7\xe0", 7, 7, b""),          # mul rax
                (b"\x48\xf7\xe2", (1 << 64) - 1, 3, b""),  # mul rdx
                (b"\x48\xf7\x22", 1 << 63, 2, struct.pack("<Q", 2)),  # mul [rdx]
            ):
                with self.subTest(mode=mode, engine=engine, code=code):
                    runtime = Runtime(elf(code + b"\x90", data), mode, engine=engine)
                    runtime.cpu.registers[0] = a
                    runtime.cpu.registers[2] = DATA if data else b
                    # In optimized mode the register form shares a block with NOP.
                    with self.assertRaisesRegex(OrbitError, "x86 instruction budget"):
                        runtime.run(max_guest_steps=2)
                    high, low = divmod(a * b, 1 << 64)
                    self.assertEqual((runtime.cpu.registers[2], runtime.cpu.registers[0]), (high, low))
                    self.assertEqual(observed_flags(runtime), 0x202 | (0x801 if high else 0))

    def test_mul64_fault_does_not_write_either_half(self):
        for mode, engine in product(MODES, ENGINES):
            runtime = Runtime(elf(bytes.fromhex("48 f7 22")), mode, engine=engine)
            runtime.cpu.registers[0], runtime.cpu.registers[2] = 0x42, 0x1000
            before = runtime.cpu.registers.copy()
            with self.assertRaisesRegex(OrbitError, "r access fault at 0x1000"):
                runtime.run()
            self.assertEqual(runtime.cpu.registers, before)
            self.assertEqual((runtime.cpu.registers[RIP], runtime.guest_steps), (TEXT, 0))
        with self.assertRaisesRegex(OrbitError, "unsupported F6/F7"):
            run_binary(elf(bytes.fromhex("f7 e2") + exit_code()))  # MUL32 is not added.


@unittest.skipUnless((platform.system(), platform.machine()) == ("Linux", "x86_64"), "Linux x86-64 needed")
class DemoTests(unittest.TestCase):
    def test_wc_compiler_matrix(self):
        whitespace = b" \t\n\v\f\r"
        inputs = (b"", whitespace, b"\0\xff a\x85b\n", b"x" * 256 + b" y\n", b"x" * 255 + b"\n\tz",
                  b"x" * 800)  # EOF while in a word spanning several fills.
        compilers = [c for c in ("gcc", "clang") if shutil.which(c)]
        if not compilers:
            self.skipTest("no C compiler available")
        with tempfile.TemporaryDirectory() as directory:
            elf_path = Path(directory) / "wc"
            for compiler, optimization in product(compilers, ("1", "2")):
                build_c([ROOT / "examples/wc.c"], elf_path, compiler, optimization)
                image = elf_path.read_bytes()
                for case, data in enumerate(inputs):
                    words = re.findall(rb"[^ \t\n\v\f\r]+", data)
                    oracle = f"{data.count(10)} {len(words)} {len(data)}\n".encode()
                    with self.subTest(compiler=compiler, optimization=optimization, case=case):
                        native = subprocess.run([elf_path], input=data, capture_output=True, timeout=5)
                        self.assertEqual((native.returncode, native.stdout, native.stderr), (0, oracle, b""))
                        for engine in ENGINES:
                            result = run_binary(image, stdin=data, engine=engine)
                            self.assertEqual((result.exit_code, result.stdout, result.stderr), (0, oracle, b""), engine)

    def test_fault_demo_names_real_elf_function(self):
        compiler = next((c for c in ("gcc", "clang") if shutil.which(c)), None)
        if compiler is None:
            self.skipTest("no C compiler available")
        with tempfile.TemporaryDirectory() as directory:
            elf_path = Path(directory) / "fault"
            build_c([ROOT / "examples/trace_fault.c"], elf_path, compiler, "2")
            for engine in ENGINES:
                report = trace(elf_path.read_bytes(), last=4, engine=engine)
                self.assertTrue(report["failure"]["location"].startswith("read_word"))
                self.assertEqual(report["failure"]["reason"], "r access fault at 0x1000")
                self.assertEqual(report["history"][-1]["next_pc"], report["failure"]["pc"])
