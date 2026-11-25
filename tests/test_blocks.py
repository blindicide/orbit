import random
import struct
import unittest

from orbit.blocks import (FlagSource, LAZY_LEFT, LAZY_RESULT, LAZY_RIGHT,
                          lazy_rflags, live_flag_writers, translate_block)
from orbit.cpu import CPU
from orbit.errors import OrbitError
from orbit.isa import Op
from orbit.memory import Memory
from orbit.runtime import MAX_BLOCK_INSTRUCTIONS, MODES, Runtime, run_binary
from orbit.translate import AF, CF, OF, PF, RIP, SF, ZF, Builder, translate
from orbit.x86 import Address, Imm, Reg, X86Instruction
from tests.helpers import DATA, TEXT, elf, exit_code


def observed_flags(runtime):
    """Observe lazy state by executing its materialization, never host arithmetic."""
    if runtime.mode == "reference":
        return 0x202 | sum(runtime.cpu.registers[flag] << shift for flag, shift in
                           ((CF, 0), (PF, 2), (AF, 4), (ZF, 6), (SF, 7), (OF, 11)))
    builder = Builder(0x1000)
    lazy_rflags(builder, runtime.pending_flags)
    builder.emit(Op.TRAP)
    memory = Memory()
    memory.map(0x1000, len(builder.code), "rx", builder.code)
    cpu = CPU(memory, 0x1000)
    cpu.registers[:] = runtime.cpu.registers
    cpu.run()
    return cpu.registers[11]


class LazyFlagTests(unittest.TestCase):
    def test_every_condition_and_syscall_flags_match_eager_lowering(self):
        rng = random.Random(0x1a2f)
        for width in (8, 32, 64):
            sign = 1 << (width - 1)
            mask = (1 << width) - 1
            pairs = [(0, 0), (mask, 1), (sign - 1, 1), (sign, 1), (0, 1)]
            pairs += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(5)]
            for name in ("add", "sub", "cmp", "and", "or", "xor", "test"):
                for left, right in pairs:
                    arithmetic = X86Instruction(0, 3, name, width, Reg(0), Reg(1))
                    for cc in range(16):
                        with self.subTest(width=width, name=name, left=left, right=right, cc=cc):
                            setter = X86Instruction(3, 6, "setcc", 8, Reg(2), condition=cc)
                            syscall = X86Instruction(6, 8, "syscall")
                            registers = []
                            counts = []
                            for lazy in (False, True):
                                memory = Memory()
                                cpu = CPU(memory)
                                cpu.registers[0:3] = [left, right, 0xdeadbeef12345678]
                                base = 0x1000
                                if lazy:
                                    block = translate_block((arithmetic, setter), base, None)
                                    pieces = [(block.code, block.flag_evaluations)]
                                    tail = translate_block((syscall,), base + len(block.code), block.outgoing_flags)
                                    pieces.append((tail.code, tail.flag_evaluations))
                                else:
                                    pieces = []
                                    for ins in (arithmetic, setter, syscall):
                                        code = translate(ins, base + sum(len(p[0]) for p in pieces))
                                        pieces.append((code, 0))
                                for code, _ in pieces:
                                    memory.map(base, len(code), "rx", code)
                                    cpu.pc = base
                                    cpu.run()
                                    base += len(code)
                                registers.append(cpu.registers[:16])
                                counts.append(cpu.steps)
                            self.assertEqual(registers[0], registers[1])

    def test_dead_flag_writers_and_invalid_blocks(self):
        add = X86Instruction(0, 2, "add", 32, Reg(0), Reg(1))
        sub = X86Instruction(2, 4, "sub", 32, Reg(0), Reg(1))
        setter = X86Instruction(4, 7, "setcc", 8, Reg(2), condition=4)
        self.assertEqual(live_flag_writers((add, sub)), {1})
        self.assertEqual(live_flag_writers((add, setter, sub)), {0, 2})
        memory = X86Instruction(4, 7, "mov", 32, Reg(0), Address(1))
        jump = X86Instruction(4, 6, "jmp", target=0)
        for sequence in ((), (add, memory), (jump, add)):
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                translate_block(sequence, 0x1000, None)

    def test_pending_inputs_survive_original_register_overwrites(self):
        # ADD AL,BL; MOV AH,0; MOV EBX,0; SETB DL. Saved normalized operands
        # must survive both high-byte merging and source-register destruction.
        instructions = (
            X86Instruction(0, 2, "add", 8, Reg(0), Reg(1)),
            X86Instruction(2, 4, "mov", 8, Reg(0, 8), Imm(0)),
            X86Instruction(4, 9, "mov", 32, Reg(1), Imm(0)),
            X86Instruction(9, 12, "setcc", 8, Reg(2), condition=2),
        )
        block = translate_block(instructions, 0x1000, None)
        memory = Memory()
        memory.map(0x1000, len(block.code), "rx", block.code)
        cpu = CPU(memory, 0x1000)
        cpu.registers[0:2] = [0xaaff, 1]
        cpu.run()
        self.assertEqual(cpu.registers[0:3], [0, 0, 1])
        self.assertEqual([cpu.registers[r] for r in (LAZY_LEFT, LAZY_RIGHT, LAZY_RESULT)], [255, 1, 0])

    def test_repeated_conditions_reuse_computed_flag(self):
        instructions = (
            X86Instruction(0, 2, "cmp", 32, Reg(0), Reg(1)),
            X86Instruction(2, 5, "setcc", 8, Reg(2), condition=4),
            X86Instruction(5, 8, "setcc", 8, Reg(3), condition=5),
        )
        block = translate_block(instructions, 0x1000, None)
        self.assertEqual(block.flag_evaluations, 1)
        memory = Memory()
        memory.map(0x1000, len(block.code), "rx", block.code)
        cpu = CPU(memory, 0x1000)
        cpu.run()
        self.assertEqual(cpu.registers[2:4], [1, 0])


class BlockRuntimeTests(unittest.TestCase):
    def test_cache_specializes_on_pending_operation_width_and_cached_slots(self):
        runtime = Runtime(elf(bytes.fromhex("0f 92 c0 0f 0b")))
        cases = (
            (FlagSource("add", 8), 255, 1, 0, 1),
            (FlagSource("add", 32), 255, 1, 256, 0),
            (FlagSource("sub", 8), 0, 1, 255, 1),
            (FlagSource("sub", 8, (CF, None, None)), 0, 1, 255, 1),
            (FlagSource("sub", 8, (None, None, CF)), 0, 1, 255, 1),
        )
        for source, left, right, result, expected in cases:
            runtime.cpu.registers[:] = [0] * 32
            runtime.pending_flags = source
            runtime.cpu.registers[24:27] = [left, right, result]
            for index, flag in enumerate(source.cached):
                if flag == CF:
                    runtime.cpu.registers[27 + index] = expected
            block = runtime.compile(TEXT)
            runtime.cpu.pc = block.base
            runtime.cpu.run()
            self.assertEqual(runtime.cpu.registers[0], expected)
        self.assertEqual(len(runtime.cache), len(cases))

    def test_coalesces_nonfaulting_instructions_and_defers_decode_fault(self):
        code = bytes.fromhex("b8 05 00 00 00 83 c0 01 0f 0b")
        for mode in MODES:
            runtime = Runtime(elf(code), mode)
            with self.subTest(mode=mode), self.assertRaisesRegex(OrbitError, f"x86 pc {TEXT + 8:#x}.*unsupported"):
                runtime.run()
            self.assertEqual(runtime.cpu.registers[0], 6)
            self.assertEqual(runtime.guest_steps, 2)
            self.assertEqual(observed_flags(runtime), 0x206)
            self.assertEqual(runtime.dispatches, 1 if mode == "optimized" else 2)

    def test_faulting_memory_instruction_does_not_rollback_prior_block(self):
        # MOV EAX,DATA; MOV EBX,1; ADD [RAX],EBX; MOV ECX,[absolute 0].
        code = (b"\xb8" + struct.pack("<I", DATA) + bytes.fromhex(
            "bb 01 00 00 00 01 18 8b 0c 25 00 00 00 00"))
        for mode in MODES:
            runtime = Runtime(elf(code, struct.pack("<I", 2)), mode)
            with self.subTest(mode=mode), self.assertRaisesRegex(OrbitError, "r access fault"):
                runtime.run()
            self.assertEqual(runtime.guest_steps, 3)
            self.assertEqual(runtime.memory.read(DATA, 4), struct.pack("<I", 3))
            self.assertEqual(runtime.cpu.registers[0:4], [DATA, 0, 0, 1])
            self.assertEqual(runtime.cpu.registers[RIP], TEXT + 12)
            self.assertEqual(observed_flags(runtime), 0x206)

    def test_guest_budget_ends_at_exact_guest_boundary(self):
        code = bytes.fromhex("31 c0 83 c0 01 83 c0 02 b4 12 0f 95 c2 83 e8 04 eb fe")
        data = elf(code)
        for budget in range(9):
            reference = Runtime(data, "reference")
            with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                reference.run(max_guest_steps=budget)
            for mode in ("lazy", "optimized"):
                with self.subTest(budget=budget, mode=mode):
                    runtime = Runtime(data, mode)
                    with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                        runtime.run(max_guest_steps=budget)
                    self.assertEqual(runtime.guest_steps, budget)
                    self.assertEqual(runtime.cpu.registers[:16], reference.cpu.registers[:16])
                    self.assertEqual(runtime.cpu.registers[RIP], reference.cpu.registers[RIP])
                    self.assertEqual(observed_flags(runtime), observed_flags(reference))

    def test_native_budget_preserves_last_completed_guest_instruction(self):
        data = elf(bytes.fromhex("31 c0 83 c0 01 83 c0 02 b4 12 0f 95 c2 83 e8 04 eb fe"))
        states = []
        for count in range(10):
            reference = Runtime(data, "reference")
            with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                reference.run(max_guest_steps=count)
            states.append((reference.cpu.registers[:16], reference.cpu.registers[RIP], observed_flags(reference)))
        for mode in ("lazy", "optimized"):
            for budget in range(81):
                with self.subTest(mode=mode, budget=budget):
                    runtime = Runtime(data, mode)
                    with self.assertRaisesRegex(OrbitError, "budget exhausted"):
                        runtime.run(max_orbit_steps=budget)
                    expected = states[min(runtime.guest_steps, len(states) - 1)]
                    self.assertEqual(runtime.cpu.registers[:16], expected[0])
                    self.assertEqual(runtime.cpu.registers[RIP], expected[1])
                    self.assertEqual(observed_flags(runtime), expected[2])
                    self.assertLessEqual(runtime.cpu.steps, budget)

    def test_block_length_and_stats(self):
        result = run_binary(elf(b"\x90" * 80 + exit_code(7)))
        self.assertEqual(result.exit_code, 7)
        self.assertEqual(result.guest_instructions, 83)
        self.assertEqual(result.dispatches, 4)
        stats = result.stats()
        self.assertEqual(stats["schema"], 2)
        self.assertEqual(stats["cache_hits"], stats["cache_lookups"] - stats["translations"])
        runtime = Runtime(elf(b"\x90" * 80 + exit_code(7)))
        self.assertEqual(len(runtime.compile(TEXT).instructions), MAX_BLOCK_INSTRUCTIONS)

    def test_initial_flags_and_mode_validation(self):
        # SETNO AL on initial zero status flags; then exit(AL).
        code = bytes.fromhex("0f 91 c0 89 c7 b8 3c 00 00 00 0f 05")
        for mode in MODES:
            self.assertEqual(run_binary(elf(code), mode=mode).exit_code, 1)
        with self.assertRaisesRegex(OrbitError, "unknown translation mode"):
            run_binary(elf(exit_code()), mode="magic")
