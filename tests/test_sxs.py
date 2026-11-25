import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from orbit.cpu import make_cpu
from orbit.errors import DecodeError, OrbitError
from orbit.isa import Op, SXSOp, encode
from orbit.memory import Memory
from orbit.native import assemble, disassemble, run_native
from tests.test_v11 import ENGINES, ROOT


MASK = 0xffffffff
OPS = ("sha256sum0", "sha256sum1", "sha256sig0", "sha256sig1")
K = tuple(int(x, 16) for x in """
428a2f98 71374491 b5c0fbcf e9b5dba5 3956c25b 59f111f1 923f82a4 ab1c5ed5
d807aa98 12835b01 243185be 550c7dc3 72be5d74 80deb1fe 9bdc06a7 c19bf174
e49b69c1 efbe4786 0fc19dc6 240ca1cc 2de92c6f 4a7484aa 5cb0a9dc 76f988da
983e5152 a831c66d b00327c8 bf597fc7 c6e00bf3 d5a79147 06ca6351 14292967
27b70a85 2e1b2138 4d2c6dfc 53380d13 650a7354 766a0abb 81c2c92e 92722c85
a2bfe8a1 a81a664b c24b8b70 c76c51a3 d192e819 d6990624 f40e3585 106aa070
19a4c116 1e376c08 2748774c 34b0bcb5 391c0cb3 4ed8aa4a 5b9cca4f 682e6ff3
748f82ee 78a5636f 84c87814 8cc70208 90befffa a4506ceb bef9a3f7 c67178f2
""".split())
IV = (0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19)


class SxsTests(unittest.TestCase):
    def test_assembly_encodings_and_gating(self):
        self.assertEqual(len(Op), 31)
        for n, name in enumerate(OPS):
            text = f"{name}.32 r31, r7\ntrap 0"
            raw = bytes.fromhex(f"{0x80 + 4*n:02x} fc 03 04") + assemble("trap 0")
            self.assertEqual(assemble(text, sxs=True), raw)
            self.assertEqual(assemble(disassemble(raw, sxs=True), sxs=True), raw)
            with self.assertRaises(OrbitError):
                assemble(text)
            with self.assertRaisesRegex(DecodeError, "unknown ORBIT opcode"):
                disassemble(raw)
            for engine in ENGINES:
                with self.assertRaisesRegex(DecodeError, "unknown ORBIT opcode"):
                    run_native(raw, engine=engine)
        with self.assertRaisesRegex(OrbitError, "require width 32"):
            assemble("sha256sum0 r0,r1", sxs=True)
        with self.assertRaises(ValueError):
            encode(SXSOp.SHA256SUM0, width=32)

    def test_precise_malformed_words(self):
        valid = 0x04000080
        for word, reason in ((valid | 1, "instruction length"), (valid | (1 << 20), "register field"),
                             (valid ^ (1 << 25), "SXS width"), (valid | (1 << 27), "reserved"),
                             (valid + 16, "unknown ORBIT opcode")):
            for engine in ENGINES:
                with self.subTest(word=word, engine=engine):
                    memory = Memory()
                    memory.map(0, 4, "x", struct.pack("<I", word))
                    cpu = make_cpu(memory, engine, sxs=True)
                    cpu.registers[:] = range(42, 74)
                    with self.assertRaisesRegex(DecodeError, reason):
                        cpu.step()
                    self.assertEqual((cpu.pc, cpu.steps, cpu.registers), (0, 0, list(range(42, 74))))

    def test_alias_zero_extension_and_word_only_fetch(self):
        for engine in ENGINES:
            memory = Memory()
            memory.map(0, 4, "x", assemble("sha256sig1.32 r0, r0", sxs=True))
            cpu = make_cpu(memory, engine, sxs=True)
            cpu.registers[:] = [0xdeadbeefffffffff] + [9] * 31
            cpu.step()
            self.assertEqual((cpu.pc, cpu.steps), (4, 1))
            self.assertEqual(cpu.registers, [0x003fffff] + [9] * 31)

    def test_one_block_digests_against_hashlib(self):
        for engine in ENGINES:
            def sigma(index, value):
                program = assemble(f"movi r1, {value}\n{OPS[index]}.32 r2, r1\ntrap 0", sxs=True)
                return run_native(program, engine=engine, sxs=True)["registers"][2]

            for msg in (b"", b"abc", bytes(range(55))):
                with self.subTest(engine=engine, message=msg):
                    block = (msg + b"\x80").ljust(56, b"\0") + struct.pack(">Q", len(msg) * 8)
                    w = list(struct.unpack(">16I", block))
                    for t in range(16, 64):
                        w.append((w[t-16] + sigma(2, w[t-15]) + w[t-7] + sigma(3, w[t-2])) & MASK)
                    a, b, c, d, e, f, g, h = IV
                    for key, word in zip(K, w, strict=True):
                        t1 = h + sigma(1, e) + ((e & f) ^ (~e & g)) + key + word
                        t2 = sigma(0, a) + ((a & b) ^ (a & c) ^ (b & c))
                        a, b, c, d, e, f, g, h = (t1 + t2) & MASK, a, b, c, (d + t1) & MASK, e, f, g
                    digest = struct.pack(">8I", *((x + y) & MASK for x, y in zip(IV, (a, b, c, d, e, f, g, h))))
                    self.assertEqual(digest, hashlib.sha256(msg).digest())

    def test_cli_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            source, image = (Path(directory) / name for name in ("a.orb", "a.bin"))
            source.write_text("movi r0, 1\nsha256sum0.32 r0, r0\ntrap 7\n")

            def cli(*args):
                return subprocess.run([sys.executable, "-B", "-m", "orbit", *args], cwd=ROOT, capture_output=True)

            self.assertEqual(cli("asm", source, "-o", image).returncode, 2)
            self.assertEqual(cli("asm", source, "-o", image, "--ext", "sxs").returncode, 0)
            self.assertEqual(cli("disasm", image).returncode, 2)
            self.assertIn(b"sha256sum0.32", cli("disasm", image, "--ext", "sxs").stdout)
            for engine in ENGINES:
                self.assertEqual(cli("native", image, "--engine", engine).returncode, 2)
                proc = cli("native", image, "--engine", engine, "--ext", "sxs")
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(json.loads(proc.stdout)["registers"][0], 0x40080400)
