import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from orbit.cpu import CPU, Trap
from orbit.errors import DecodeError, MemoryFault, OrbitError
from orbit.isa import MASK64, Op, encode
from orbit.memory import Memory
from orbit.native import CODE_LIMIT, RAM_BASE, RAM_SIZE, assemble, disassemble

ROOT = Path(__file__).resolve().parents[1]


class NativeToolTests(unittest.TestCase):
    def test_byte_round_trip_for_every_opcode(self):
        code = assemble((ROOT / "examples/checksum.orb").read_text())
        self.assertEqual(assemble(disassemble(code)), code)
        for op in Op:
            raw = encode(op)
            self.assertEqual(assemble(disassemble(raw)), raw)

    def test_invalid_source_and_image(self):
        for text in ("", "abc:", "x: trap 0\nx: trap 5", "1loop: trap 0", "nop", "add.128 r0,r0,r0",
                     "trap.8 0", "trap 0,", "jmp elsewhere", "jmp -9223372036854775809", "movi r1,0x10000000000000000",
                     "mov r32, r0", "storex r0, r1, r2, 3, 0", "leax r0,r1,r2,8,2147483648"):
            with self.subTest(text=text), self.assertRaises(OrbitError):
                assemble(text)
        for raw in (b"", bytes(CODE_LIMIT + 1), b"\0" * 3, bytes.fromhex("00000000"),
                    bytes.fromhex("4a000006"), bytes.fromhex("4a0001060000000000000000"),
                    bytes.fromhex("72043104fcffffff04000000")):
            with self.subTest(size=len(raw)), self.assertRaises(OrbitError):
                disassemble(raw)

    def test_fixed_execution_trace(self):
        # Hand-encoded trace; neither assembly nor encoding is the oracle.
        raw = bytes.fromhex("06040006 0000100000000000 06080006 efffffffffffffff "
                            "060c0006 0500000000000000 60103102 68143102 "
                            "76900002 0100000000000000 7a940002 0100000000000000 "
                            "4a000006 0900000000000000")
        memory = Memory()
        memory.map(0, len(raw), "x", raw)
        memory.map(RAM_BASE, RAM_SIZE, "rw")
        cpu = CPU(memory)
        expected = [0] * 32
        for count, (pc, update) in enumerate(((12, (1, RAM_BASE)), (24, (2, MASK64 - 16)),
                                               (36, (3, 5)), (40, (4, 65533)), (44, (5, 65534)),
                                               (56, None), (68, (5, 65531)), (68, None)), 1):
            if update is not None:
                expected[update[0]] = update[1]
            self.assertEqual(cpu.step(), Trap(9, 68) if count == 8 else None)
            self.assertEqual((cpu.pc, cpu.steps, cpu.registers), (pc, count, expected))
            self.assertEqual(memory.read(RAM_BASE, 4), b"\0\xfd\xff\0" if count >= 6 else bytes(4))

    def test_fetch_boundaries_and_branch_fault_order(self):
        memory = Memory()
        memory.map(0, 12, "x", bytes.fromhex("460000060500000000000000"))  # JNZ r0,5.
        memory.map(12, 4, "x", bytes.fromhex("7c800006"))  # JMPR r1.
        cpu = CPU(memory)
        cpu.registers[0] = 1
        with self.assertRaises(DecodeError):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (0, 0))
        cpu.registers[:2] = [0, 20]
        cpu.step()
        cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (20, 2))
        with self.assertRaises(MemoryFault):
            cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (20, 2))
        cpu.pc = MASK64 - 3
        memory.map(cpu.pc, 4, "x", bytes.fromhex("08000006"))  # MOV r0,r0.
        cpu.step()
        self.assertEqual((cpu.pc, cpu.steps), (0, 3))

    def test_cli_checksum_round_trip_and_errors(self):
        def command(*args):
            result = subprocess.run([sys.executable, "-m", "orbit", *map(str, args)], cwd=ROOT,
                                    capture_output=True, text=True, timeout=10)
            return result.returncode, result.stdout, result.stderr

        with tempfile.TemporaryDirectory(dir="/tmp/opencode" if os.path.isdir("/tmp/opencode") else None) as tmp:
            src = ROOT / "examples/checksum.orb"
            image, dis, copy = (Path(tmp) / name for name in ("checksum.bin", "roundtrip.orb", "copy.bin"))
            self.assertEqual(command("asm", src, "-o", image), (0, "", ""))
            rc, out, err = command("disasm", image)
            self.assertEqual((rc, err), (0, ""))
            dis.write_text(out)
            self.assertEqual(command("asm", dis, "-o", copy), (0, "", ""))
            self.assertEqual(image.read_bytes(), copy.read_bytes())
            rc, out, err = command("native", image, "--max-orbit-steps", 52)
            self.assertEqual((rc, err), (0, ""))
            self.assertEqual(json.loads(out), {"pc": 212, "steps": 52, "trap": 0, "registers": [
                RAM_BASE, 4, 11, 1, 4, 0, 34, RAM_BASE + 12, 10, 3, 4, MASK64 - 16, MASK64 - 3, MASK64,
                212, *([0] * 17)]})
            self.assertEqual(command("native", image, "--max-orbit-steps", 51),
                             (2, "", "orbit: ORBIT instruction budget exhausted\n"))
            self.assertEqual(command("native", image, "--max-orbit-steps", 0),
                             (2, "", "orbit: instruction budget must be positive\n"))
            copy.write_bytes(assemble("divu r0,r0,r1"))
            self.assertEqual(command("native", copy), (2, "", "orbit: ORBIT division by zero\n"))
            copy.write_bytes(assemble("store r0,r0"))
            self.assertEqual(command("native", copy), (2, "", "orbit: w access fault at 0x0\n"))
            prior = dis.read_bytes()
            self.assertEqual(command("asm", dis, "-o", dis)[0], 2)
            self.assertEqual(dis.read_bytes(), prior)
            dis.write_bytes(b"\xff")
            self.assertEqual(command("asm", dis, "-o", copy)[0], 2)
            self.assertEqual(copy.read_bytes(), assemble("store r0,r0"))
