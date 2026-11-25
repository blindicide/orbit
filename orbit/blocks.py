"""Lazy guest flags and bounded blocks over encoded native instructions.

Flag *descriptions* specialize translation; flag values and all guest arithmetic
remain encoded ORBIT operations. Faulting guest operations are singleton blocks.
"""

from dataclasses import dataclass, field, replace

from .isa import Op
from .translate import (AF, CF, OF, PF, RIP, SF, SYSCALL, YIELD, ZF,
                        DIVIDES, SHIFTS, STATUS, Builder, address, cdq, condition, conditional_move,
                        divide, extend_move, materialize_rflags, multiply, multiply_overflow, multiply_unsigned,
                        negate, parity,
                        read, shift, shift_count, shift_flag, shift_flags, write)
from .x86 import Address

PARTIAL_WRITERS = {"inc", "dec"}
WRITERS = {"add", "sub", "cmp", "and", "or", "xor", "test", "imul", "neg"} | SHIFTS.keys() | PARTIAL_WRITERS
READERS = {"jcc", "setcc", "cmovcc", "syscall"}
TERMINATORS = {"jcc", "jmp", "call", "ret", "syscall"}
LAZY_LEFT, LAZY_RIGHT, LAZY_RESULT = 24, 25, 26
SAVED_CARRY = 31


@dataclass(frozen=True)
class FlagSource:
    operation: str
    width: int
    cached: tuple = (None, None, None)  # Flag identities held in r27, r28, r29.


EXPLICIT = FlagSource("explicit", 64)  # All six flags in the reference register layout.


@dataclass
class Block:
    base: int
    code: bytes
    instructions: tuple
    outgoing_flags: FlagSource | None
    flag_evaluations: int
    successor: "tuple[int, Block] | None" = field(default=None, repr=False, compare=False)

    @property
    def native_step_bound(self):
        # Conservative: every instruction consumes at least one 32-bit word.
        # Includes both sides of emitted branches, so it bounds every path.
        return len(self.code) // 4


def may_fault(instruction):
    if instruction.name in DIVIDES or instruction.name in ("push", "pop", "call", "ret", "syscall"):
        return True
    return instruction.name != "lea" and any(
        isinstance(operand, Address) for operand in (instruction.destination, instruction.source)
    )


def required_flags(code):
    return ((OF,), (CF,), (ZF,), (CF, ZF), (SF,), (PF,), (SF, OF), (ZF, SF, OF))[code // 2]


def emit_flag(b, source, flag, destination):
    """Inputs r24..r26 remain intact; r19..r21 are scratch, output r27..r29."""
    a, other, result = LAZY_LEFT, LAZY_RIGHT, LAZY_RESULT
    width = source.width
    if source.operation in SHIFTS:
        shift_flag(b, source.operation, width, a, other, result, flag, destination)
        return
    if source.operation == "imul":
        if flag in (CF, OF):
            multiply_overflow(b, width, a, other, result, destination)
        elif flag in (PF, AF, ZF, SF):
            b.constant(destination, 0)
        else:
            raise ValueError("unknown guest status flag")
        return
    arithmetic = source.operation in ("add", "sub", "inc", "dec")
    if flag == ZF:
        b.constant(19, 0)
        b.emit(Op.EQ, destination, result, 19, width)
    elif flag == SF:
        b.constant(19, width - 1)
        b.emit(Op.SHR, destination, result, 19, width)
    elif flag == CF:
        if source.operation in PARTIAL_WRITERS:
            b.emit(Op.MOV, destination, SAVED_CARRY)
        elif arithmetic:
            b.emit(Op.LTU, destination, result if source.operation == "add" else a,
                   a if source.operation == "add" else other, width)
        else:
            b.constant(destination, 0)
    elif flag == OF:
        if arithmetic:
            b.emit(Op.XOR, 19, a, other, width)
            b.emit(Op.XOR, 20, a, result, width)
            if source.operation in ("add", "inc"):
                b.constant(21, (1 << width) - 1)
                b.emit(Op.XOR, 19, 19, 21, width)
            b.emit(Op.AND, 19, 19, 20, width)
            b.constant(21, width - 1)
            b.emit(Op.SHR, destination, 19, 21, width)
        else:
            b.constant(destination, 0)
    elif flag == AF:
        if arithmetic:
            b.emit(Op.XOR, 19, a, other, width)
            b.emit(Op.XOR, 19, 19, result, width)
            b.constant(21, 4)
            b.emit(Op.SHR, 19, 19, 21)
            b.constant(21, 1)
            b.emit(Op.AND, destination, 19, 21)
        else:
            b.constant(destination, 0)  # Deterministic choice for undefined logical AF.
    elif flag == PF:
        parity(b, result, destination)
    else:
        raise ValueError("unknown guest status flag")


def ensure_flags(b, source, needed):
    """Reuse up to three previously computed values without spill/load overhead."""
    slots = list(source.cached)
    evaluations = 0
    for flag in needed:
        if flag not in slots:
            candidates = [index for index, value in enumerate(slots) if value not in needed]
            slot = slots.index(None) if None in slots else candidates[0]
            emit_flag(b, source, flag, 27 + slot)
            slots[slot] = flag
            evaluations += 1
    return replace(source, cached=tuple(slots)), {flag: 27 + slots.index(flag) for flag in needed}, evaluations


def lazy_condition(b, source, code):
    if source is None:
        # All initial status flags are zero, so each inverted condition is true.
        b.constant(16, code & 1)
        return 0, source
    if source == EXPLICIT:
        condition(b, code)
        return 0, source
    needed = required_flags(code)
    source, registers, evaluations = ensure_flags(b, source, needed)
    condition(b, code, registers)
    return evaluations, source


def lazy_branch(b, source, i):
    needed = required_flags(i.condition)
    if source is not None and len(needed) == 1:
        # Branch directly on the single flag. For an inverted condition,
        # a set flag skips the target write and keeps the fallthrough RIP.
        evaluations = 0
        register = needed[0]
        if source != EXPLICIT:
            source, registers, evaluations = ensure_flags(b, source, needed)
            register = registers[register]
        inverted = bool(i.condition & 1)
    else:
        evaluations, source = lazy_condition(b, source, i.condition)
        register, inverted = 16, False

    offset = len(b.code)
    b.emit(Op.JNZ, register)
    if inverted:
        b.constant(RIP, i.target)
        b.patch_jump(offset, Op.JNZ, register)
    else:
        b.emit(Op.TRAP, immediate=YIELD)
        b.patch_jump(offset, Op.JNZ, register)
        b.constant(RIP, i.target)
    return evaluations, source


def lazy_rflags(b, source):
    if source == EXPLICIT:
        materialize_rflags(b, 11)
        return 0, source
    b.constant(11, 0x202)
    if source is None:
        return 0, source
    evaluations = 0
    for flag, shift in ((CF, 0), (PF, 2), (AF, 4), (ZF, 6), (SF, 7), (OF, 11)):
        source, registers, count = ensure_flags(b, source, (flag,))
        evaluations += count
        b.constant(20, shift)
        b.emit(Op.SHL, 19, registers[flag], 20)
        b.emit(Op.OR, 11, 11, 19)
    return evaluations, source


def make_explicit(b, source):
    if source == EXPLICIT:
        return 0
    if source is None:
        for flag in STATUS:
            b.constant(flag, 0)
        return len(STATUS)
    # The zero path doesn't need this shift's inputs/result anymore. Stage all
    # values outside r24..r29 to avoid destroying pending inputs or cached flags.
    # Status order starts with CF and ends with OF. Only overwrite the saved
    # carry (r31) after its value has already been staged in r16.
    stages = (16, 17, 18, 22, 23, SAVED_CARRY)
    evaluations = 0
    for flag, reg in zip(STATUS, stages):
        if flag in source.cached:
            b.emit(Op.MOV, reg, 27 + source.cached.index(flag))
        else:
            emit_flag(b, source, flag, reg)
            evaluations += 1
    for flag, reg in zip(STATUS, stages):
        b.emit(Op.MOV, flag, reg)
    return evaluations


def conditional_shift_flags(b, i, source):
    # Both paths must leave the same flag representation at the join. Only the
    # zero path needs the previous producer's values.
    nonzero = len(b.code)
    b.emit(Op.JNZ, 17)
    evaluations = make_explicit(b, source)
    join = len(b.code)
    b.emit(Op.JMP)
    b.patch_jump(nonzero, Op.JNZ, 17)
    shift_flags(b, i)
    b.patch_jump(join, Op.JMP)
    return evaluations + len(STATUS)


def writes_flags(i):
    return i.name == "mul" or i.name in DIVIDES or (
        i.name in WRITERS and (i.name not in SHIFTS or shift_count(i) != 0)
    )


def live_flag_writers(instructions):
    # All flags are conservatively live on block exit; only overwrite-before-use
    # within a nonfaulting block allows us to omit a writer's pending-input saves.
    live, result = True, set()
    for index in range(len(instructions) - 1, -1, -1):
        i = instructions[index]
        name = i.name
        if writes_flags(i):
            if live:
                result.add(index)
            # INC/DEC inherit carry; a CL shift may pass all input flags through.
            if name not in PARTIAL_WRITERS and (name not in SHIFTS or shift_count(i) is not None):
                live = False
        if name in READERS:
            live = True
    return result


def translate_block(instructions, native_base, incoming_flags):
    if not instructions:
        raise ValueError("empty translation block")
    if len(instructions) > 1 and any(may_fault(i) for i in instructions):
        raise ValueError("potentially faulting operations must be singleton blocks")
    if any(i.name in TERMINATORS for i in instructions[:-1]):
        raise ValueError("control flow must terminate a block")
    b = Builder(native_base)
    b.constant(RIP, instructions[-1].end)
    pending = incoming_flags
    live = live_flag_writers(instructions)
    evaluations = 0
    for index, i in enumerate(instructions):
        name, width = i.name, i.width
        if name == "mov":
            read(b, i.source, 16, width, i.end)
            write(b, i.destination, 16, width, i.end)
        elif name in ("movsx", "movzx"):
            extend_move(b, i)
        elif name == "cdq":
            cdq(b)
        elif name in DIVIDES:
            divide(b, i)
            pending = None  # Deterministic zero for undefined x86 status flags.
        elif name == "mul":
            multiply_unsigned(b, i)
            pending = EXPLICIT  # High half is already required by the instruction.
            evaluations += 6
        elif name == "lea":
            address(b, i.source, i.end)
            write(b, i.destination, 22, width, i.end)
        elif name in SHIFTS:
            count = shift_count(i)
            shift(b, i, count)
            if index in live:
                if count is None:
                    evaluations += conditional_shift_flags(b, i, pending)
                    pending = EXPLICIT
                else:
                    for destination, source in ((LAZY_LEFT, 16), (LAZY_RIGHT, 17), (LAZY_RESULT, 18)):
                        b.emit(Op.MOV, destination, source)
                    pending = FlagSource(name, width)
        elif name in WRITERS:
            if name in PARTIAL_WRITERS and index in live:
                # Snapshot the incoming carry independently of the pending
                # operands. Do it before reading the new operands into scratch.
                if pending is None:
                    b.constant(SAVED_CARRY, 0)
                elif pending == EXPLICIT:
                    b.emit(Op.MOV, SAVED_CARRY, CF)
                elif pending.operation not in PARTIAL_WRITERS:
                    if CF in pending.cached:
                        b.emit(Op.MOV, SAVED_CARRY, 27 + pending.cached.index(CF))
                    else:
                        emit_flag(b, pending, CF, SAVED_CARRY)
                        evaluations += 1
            if name == "imul":
                multiply(b, i)
            elif name == "neg":
                negate(b, i)
            else:
                read(b, i.destination, 16, width, i.end)
                read(b, i.source, 17, width, i.end)
                operation = {"add": Op.ADD, "sub": Op.SUB, "cmp": Op.SUB, "and": Op.AND,
                             "test": Op.AND, "or": Op.OR, "xor": Op.XOR,
                             "inc": Op.ADD, "dec": Op.SUB}[name]
                b.emit(operation, 18, 16, 17, width)
            if index in live:
                for destination, source in ((LAZY_LEFT, 16), (LAZY_RIGHT, 17), (LAZY_RESULT, 18)):
                    b.emit(Op.MOV, destination, source)
            pending = FlagSource({"cmp": "sub", "neg": "sub", "test": "and"}.get(name, name), width)
            if name not in ("cmp", "test"):
                write(b, i.destination, 18, width, i.end, address_ready=True)
        elif name == "jcc":
            count, pending = lazy_branch(b, pending, i)
            evaluations += count
        elif name == "setcc":
            count, pending = lazy_condition(b, pending, i.condition)
            evaluations += count
            write(b, i.destination, 16, 8, i.end)
        elif name == "cmovcc":
            count, pending = lazy_condition(b, pending, i.condition)
            evaluations += count
            conditional_move(b, i)
        elif name in ("jmp", "call"):
            if i.target is not None:
                b.constant(16, i.target)
            else:
                read(b, i.source, 16, 64, i.end)
            if name == "call":
                b.constant(17, i.end)
                b.constant(23, 8)
                b.emit(Op.SUB, 22, 4, 23)
                b.emit(Op.STORE, 17, 22)
                b.emit(Op.MOV, 4, 22)
            b.emit(Op.MOV, RIP, 16)
        elif name == "ret":
            b.emit(Op.LOAD, 16, 4)
            b.constant(17, 8)
            b.emit(Op.ADD, 4, 4, 17)
            b.emit(Op.MOV, RIP, 16)
        elif name == "push":
            read(b, i.source, 16, 64, i.end)
            b.constant(23, 8)
            b.emit(Op.SUB, 22, 4, 23)
            b.emit(Op.STORE, 16, 22)
            b.emit(Op.MOV, 4, 22)
        elif name == "pop":
            b.emit(Op.LOAD, 16, 4)
            b.constant(17, 8)
            b.emit(Op.ADD, 4, 4, 17)
            write(b, i.destination, 16, 64, i.end)
        elif name == "syscall":
            b.constant(1, i.end)
            count, pending = lazy_rflags(b, pending)
            evaluations += count
            b.emit(Op.TRAP, immediate=SYSCALL)
            return Block(native_base, bytes(b.code), tuple(instructions), pending, evaluations)
        elif name != "nop":
            raise ValueError(f"unimplemented lowering {name}")
    b.emit(Op.TRAP, immediate=YIELD)
    return Block(native_base, bytes(b.code), tuple(instructions), pending, evaluations)
