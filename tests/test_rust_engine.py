from pathlib import Path
import os
import random
import unittest

from orbit.cpu import CPU
from orbit.errors import OrbitError
from orbit.isa import CONTROL, FIELDS, INDEXED, MASK64, Op, WIDTHS, encode, indexed
from orbit.memory import Memory
from orbit.native import assemble
from orbit.runtime import MODES, Runtime
from tests.helpers import DATA, elf
from tests.test_blocks import observed_flags

LIBRARY = os.environ.get("ORBIT_RUST_LIB")


@unittest.skipUnless(LIBRARY, "set ORBIT_RUST_LIB to test the compiled execution engine")
class RustEngineTests(unittest.TestCase):
    def pair(self, code, registers=None, pc=0):
        from orbit.rust_engine import RustCPU

        for engine in (CPU, RustCPU):
            m = Memory()
            m.map(pc, len(code), "x", code)
            # Two adjacent regions, with a permission transition after them.
            m.map(0x2000, 3, "rw", b"abc")
            m.map(0x2003, 5, "rw", b"defgh")
            m.map(0x2008, 8, "r", b"readonly")
            cpu = engine(m, pc)
            if registers is not None:
                cpu.registers[:] = registers
            yield cpu

    @staticmethod
    def run_state(cpu, budget):
        try:
            event = cpu.run(budget)
        except OrbitError as fault:
            event = (type(fault).__name__, str(fault))
        return (event, cpu.pc, cpu.steps, cpu.registers.copy(),
                cpu.memory.read(0x2000, 16), cpu.memory.pending)

    def compare(self, *args, budget=1, pending=False):
        states = []
        for cpu in self.pair(*args):
            if pending:
                cpu.memory.begin()
                cpu.memory.write(0x2000, b"\xf0" * 8)
            states.append(self.run_state(cpu, budget))
        self.assertEqual(*states)

    def test_every_opcode_and_width(self):
        rng = random.Random(0x1234)
        for op in Op:
            for width in ((64,) if op in CONTROL else WIDTHS):
                for trial in range(16):
                    fields = {k: v for k, v in zip("dab", (trial & 1, 1, 2)) if k in FIELDS[op]}
                    registers = [rng.getrandbits(64) for _ in range(32)]
                    registers[1:3] = (0x2000 + trial % 8, 0) if op in INDEXED | {Op.LOAD, Op.STORE} else (
                        rng.choice((0, 1, MASK64, 1 << (width - 1), rng.getrandbits(64))),
                        rng.choice((0, 1, MASK64, width - 1, width, width + 1, 16, rng.getrandbits(64))))
                    payload = (indexed(8, -1) if op in INDEXED else trial if op in
                               (Op.MOVI, Op.JMP, Op.JNZ, Op.TRAP) else 0)
                    with self.subTest(op=op, width=width, trial=trial):
                        self.compare(encode(op, **fields, width=width, immediate=payload), registers)

    def test_fault_order_and_last_address(self):
        for raw in ("00000000", "08000008", "09000006", "08001006", "48000004", "06000006", "06",
                    "6e0000060000000004000000", "460000060100000000000000"):
            with self.subTest(raw=raw):
                self.compare(bytes.fromhex(raw), [1] * 32)
        self.compare(encode(Op.MOV), None, MASK64 - 3)
        self.compare(encode(Op.MOVI)[:4], None, MASK64 - 3)
        self.compare(encode(Op.LOAD), [MASK64] * 32)

    def test_traps_cross_mapping_and_journal(self):
        code = assemble("movi r1,0x2001\nmovi r2,123\nstore.32 r2,r1\nload r3,r0\ntrap 9")
        for pending in (False, True):
            for budget in range(6):
                self.compare(code, [0x2000] + [0] * 31, budget=budget, pending=pending)
        self.compare(assemble("store r1,r0\ntrap 3"), [0x2002, 42] + [0] * 30, budget=2)
        native = Path(__file__).resolve().parents[1] / "examples/checksum.orb"
        from orbit.native import run_native
        raw = assemble(native.read_text())
        self.assertEqual(run_native(raw, engine="python"), run_native(raw, engine="rust"))

    def test_step_and_execute_from_pending_across_mappings(self):
        from orbit.rust_engine import RustCPU

        states = []
        for engine in (CPU, RustCPU):
            memory = Memory()
            memory.map(0, 4, "x", encode(Op.MOV))
            cpu = engine(memory)
            self.assertIsNone(cpu.step())
            old = assemble("trap 7")
            new = assemble("trap 0x111222333444555")
            memory.map(4, 5, "wx", old[:5])
            memory.map(9, 7, "wx", old[5:])
            memory.begin()
            memory.write(4, new)  # An existing pending write larger than any scalar store.
            memory.write(12, b"\xaa\xbb")
            states.append((cpu.step(), cpu.pc, cpu.steps, cpu.registers))
            memory.rollback()
            self.assertEqual(memory.fetch(4, 12), old)
        self.assertEqual(*states)

    def test_signed_overflow_and_untaken_misaligned_branch(self):
        for width in WIDTHS:
            registers = [0, 1 << (width - 1), MASK64] + [0] * 29
            for op in (Op.DIVS, Op.REMS):
                self.compare(encode(op, a=1, b=2, width=width), registers)
        code = assemble("jnz r0,7\ntrap 3")
        for condition in (0, 1 << 63):
            self.compare(code, [condition] + [0] * 31, budget=2)

    def test_guest_faults_and_budget_boundaries(self):
        # Store (buffered), memory-source IMUL, flags consumer, then loop.
        code = bytes.fromhex("89 01 0f af 01 0f 90 c2 eb fe")
        for mode in MODES:
            for data, max_guest, max_orbit in [(b"\0" * 3, 10, 80)] + [
                (b"\0" * 4, 5, budget) for budget in range(65)
            ]:
                outcomes = []
                for engine in ("python", "rust"):
                    runtime = Runtime(elf(code, data), mode, engine=engine)
                    runtime.cpu.registers[:2] = [0x7fffffff, DATA]
                    with self.assertRaises(OrbitError) as caught:
                        runtime.run(max_guest_steps=max_guest, max_orbit_steps=max_orbit)
                    outcomes.append((str(caught.exception), runtime.guest_steps, runtime.cpu.steps,
                                     runtime.cpu.pc, runtime.cpu.registers.copy(), runtime.pending_flags,
                                     observed_flags(runtime), runtime.memory.read(DATA, len(data)), runtime.memory.pending))
                self.assertEqual(*outcomes)
