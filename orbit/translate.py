"""Lower guest operations to encoded ORBIT instructions, including guest flags."""

from .isa import Op, encode
from .x86 import Address, Imm, Reg

# r0..r15 hold x86 registers in encoding order (RAX, RCX, RDX, RBX, ...).
# r16..r23 are temporaries. Status flags are explicit 0/1 register values.
CF, PF, AF, ZF, SF, OF, RIP = range(24, 31)
YIELD, SYSCALL, DIVIDE_OVERFLOW = 0, 1, 2
STATUS = (CF, PF, AF, ZF, SF, OF)
SHIFTS = {"shl": Op.SHL, "shr": Op.SHR, "sar": Op.SAR}
DIVIDES = {"div", "idiv"}


class Builder:
    def __init__(self, base):
        self.base = base
        self.code = bytearray()

    @property
    def pc(self):
        return self.base + len(self.code)

    def emit(self, op, d=0, a=0, b=0, width=64, immediate=0):
        self.code.extend(encode(op, d, a, b, width, immediate))

    def constant(self, d, value, width=64):
        self.emit(Op.MOVI, d, width=width, immediate=value)

    def patch_jump(self, offset, op, d=0):
        self.code[offset:offset + 12] = encode(op, d, immediate=self.pc)


def address(b, operand, end, destination=22):
    b.constant(destination, operand.displacement + (end if operand.rip_relative else 0))
    if operand.base is not None:
        b.emit(Op.ADD, destination, destination, operand.base)
    if operand.index is not None:
        b.constant(23, operand.scale.bit_length() - 1)
        b.emit(Op.SHL, 23, operand.index, 23)
        b.emit(Op.ADD, destination, destination, 23)


def read(b, operand, destination, width, end):
    if isinstance(operand, Reg):
        if operand.offset:
            b.constant(23, operand.offset)
            b.emit(Op.SHR, destination, operand.index, 23)
            b.emit(Op.MOV, destination, destination, width=width)
        else:
            b.emit(Op.MOV, destination, operand.index, width=width)
    elif isinstance(operand, Imm):
        b.constant(destination, operand.value, width)
    elif isinstance(operand, Address):
        address(b, operand, end)
        b.emit(Op.LOAD, destination, 22, width=width)
    else:
        raise ValueError("missing source operand")


def write(b, operand, source, width, end, address_ready=False):
    if isinstance(operand, Reg):
        if width == 16:
            b.constant(20, ~0xffff)
            b.emit(Op.AND, 19, operand.index, 20)
            b.emit(Op.MOV, 21, source, width=16)
            b.emit(Op.OR, operand.index, 19, 21)
        elif width == 8:
            # x86 partial writes are translated explicitly; native ORBIT has none.
            b.constant(20, ~(255 << operand.offset))
            b.emit(Op.AND, 19, operand.index, 20)
            b.constant(20, operand.offset)
            b.emit(Op.SHL, 21, source, 20)
            b.emit(Op.OR, operand.index, 19, 21)
        else:
            b.emit(Op.MOV, operand.index, source, width=width)
    elif isinstance(operand, Address):
        if not address_ready:
            address(b, operand, end)
        b.emit(Op.STORE, source, 22, width=width)
    else:
        raise ValueError("missing destination operand")


def extend_move(b, instruction):
    i = instruction
    read(b, i.source, 16, i.source_width, i.end)
    if i.name == "movsx":
        b.emit(Op.SEXT, 16, 16, width=i.source_width)
    write(b, i.destination, 16, i.width, i.end)


def multiply(b, instruction):
    """Use r16/r17 for operands and r18 for the full 32x32 or low 64x64 product."""
    i = instruction
    if (i.width not in (32, 64) or not isinstance(i.destination, Reg)
            or not isinstance(i.source, (Reg, Address))
            or (i.immediate is not None and not isinstance(i.source, Reg))):
        raise ValueError("unsupported IMUL form")
    if i.immediate is None:
        read(b, i.destination, 16, i.width, i.end)
        read(b, i.source, 17, i.width, i.end)
    else:
        read(b, i.source, 16, i.width, i.end)
        b.constant(17, i.immediate.value)  # The decoder already sign-extended it.
    if i.width == 32:
        b.emit(Op.SEXT, 16, 16, width=32)
        if i.immediate is None:
            b.emit(Op.SEXT, 17, 17, width=32)
    b.emit(Op.MUL, 18, 16, 17)


def multiply_overflow(b, width, left, right, result, destination):
    """A signed product fits iff its upper half is the low half's sign mask."""
    if width == 32:
        b.emit(Op.SEXT, 19, result, width=32)
        b.emit(Op.EQ, destination, 19, result)
    else:
        b.constant(20, 63)
        b.emit(Op.SAR, 19, result, 20)
        b.emit(Op.MULHS, 20, left, right)
        b.emit(Op.EQ, destination, 19, 20)
    b.constant(20, 1)
    b.emit(Op.XOR, destination, destination, 20)


def cdq(b):
    b.constant(16, 31)
    b.emit(Op.SAR, 2, 0, 16, width=32)


def negate(b, i):
    b.constant(16, 0)
    read(b, i.destination, 17, i.width, i.end)
    b.emit(Op.SUB, 18, 16, 17, i.width)


def divide(b, i):
    # Read first, even if EDX:EAX would overflow. Snapshot aliases before
    # writing either implicit destination. Scratch stays below the flag state.
    read(b, i.source, 17, 32, i.end)
    b.constant(19, 32)
    b.emit(Op.SHL, 16, 2, 19)
    b.emit(Op.MOV, 19, 0, width=32)
    b.emit(Op.OR, 16, 16, 19)
    signed_divide = i.name == "idiv"
    if signed_divide:
        b.emit(Op.SEXT, 17, 17, width=32)
    b.emit(Op.DIVS if signed_divide else Op.DIVU, 18, 16, 17)
    # Native division catches zero and signed 64-bit overflow. x86 also
    # faults unless narrowing to 32 bits and extending gives the same quotient.
    b.emit(Op.SEXT if signed_divide else Op.MOV, 19, 18, width=32)
    b.emit(Op.EQ, 19, 19, 18)
    fits = len(b.code)
    b.emit(Op.JNZ, 19)
    b.emit(Op.TRAP, immediate=DIVIDE_OVERFLOW)
    b.patch_jump(fits, Op.JNZ, 19)
    b.emit(Op.REMS if signed_divide else Op.REMU, 19, 16, 17)
    b.emit(Op.MOV, 0, 18, width=32)
    b.emit(Op.MOV, 2, 19, width=32)


def shift_count(i):
    """Return the masked immediate, or None for a runtime CL count."""
    return (i.source.value & (i.width - 1)) if isinstance(i.source, Imm) else None


def shift(b, i, count):
    """Write the result; unless statically zero, also leave inputs/result in r16..r18."""
    if count == 0:
        b.emit(Op.MOV, i.destination.index, i.destination.index, width=i.width)
        return
    read(b, i.destination, 16, i.width, i.end)
    if count is None:
        # The 5-/6-bit mask removes everything except count bits within CL.
        b.constant(17, i.width - 1)
        b.emit(Op.AND, 17, i.source.index, 17)
    else:
        b.constant(17, count)
    b.emit(SHIFTS[i.name], 18, 16, 17, i.width)
    write(b, i.destination, 18, i.width, i.end)


def parity(b, result, destination):
    b.emit(Op.MOV, 19, result, width=8)
    for count in (4, 2, 1):
        b.constant(21, count)
        b.emit(Op.SHR, 20, 19, 21)
        b.emit(Op.XOR, 19, 19, 20)
    b.constant(21, 1)
    b.emit(Op.AND, destination, 19, 21)
    b.emit(Op.XOR, destination, destination, 21)


def shift_flag(b, name, width, left, count, result, flag, destination):
    """Compute one flag for a nonzero masked count; only r19..r21 are scratch."""
    if flag == CF:
        b.constant(19, width if name == "shl" else 1)
        b.emit(Op.SUB, 19, 19 if name == "shl" else count, count if name == "shl" else 19)
        b.emit(Op.SHR, 19, left, 19)
        b.constant(21, 1)
        b.emit(Op.AND, destination, 19, 21)
    elif flag == OF and name != "sar":
        b.constant(21, width - 1)
        if name == "shl":
            b.emit(Op.XOR, 19, left, result)
        b.emit(Op.SHR, 19, 19 if name == "shl" else left, 21, width)
        b.constant(21, 1)
        b.emit(Op.EQ, 20, count, 21)
        b.emit(Op.AND, destination, 19, 20)
    elif flag == ZF:
        b.constant(19, 0)
        b.emit(Op.EQ, destination, result, 19, width)
    elif flag == SF:
        b.constant(19, width - 1)
        b.emit(Op.SHR, destination, result, 19, width)
    elif flag == PF:
        parity(b, result, destination)
    else:  # AF is undefined; SAR OF is 0 for count 1 and otherwise undefined.
        b.constant(destination, 0)


def shift_flags(b, i):
    for flag in STATUS:
        shift_flag(b, i.name, i.width, 16, 17, 18, flag, flag)


def multiply_unsigned(b, i):
    # Read the operand first, even if it aliases RAX or RDX or faults in memory.
    read(b, i.source, 17, 64, i.end)
    b.emit(Op.MULHU, 2, 0, 17)
    b.emit(Op.MUL, 0, 0, 17)
    b.constant(19, 0)
    b.emit(Op.LTU, CF, 19, 2)
    b.emit(Op.MOV, OF, CF)
    for flag in (PF, AF, ZF, SF):
        b.constant(flag, 0)  # Undefined on x86 MUL.


def flags(b, name, width):
    """Inputs r16/r17, result r18. Only r19..r21 are scratch here."""
    if name == "imul":
        multiply_overflow(b, width, 16, 17, 18, CF)
        b.emit(Op.MOV, OF, CF)
        for flag in (PF, AF, ZF, SF):
            b.constant(flag, 0)  # These flags are undefined by x86 IMUL.
        return
    b.constant(19, 0)
    b.emit(Op.EQ, ZF, 18, 19, width)
    b.constant(19, width - 1)
    b.emit(Op.SHR, SF, 18, 19, width)
    if name in ("add", "sub", "cmp", "inc", "dec"):
        addition = name in ("add", "inc")
        if name not in ("inc", "dec"):
            b.emit(Op.LTU, CF, 18 if addition else 16, 16 if addition else 17, width)
        b.emit(Op.XOR, 19, 16, 17, width)
        b.emit(Op.XOR, 20, 16, 18, width)
        if addition:
            b.constant(21, (1 << width) - 1)
            b.emit(Op.XOR, 19, 19, 21, width)
        b.emit(Op.AND, 19, 19, 20, width)
        b.constant(21, width - 1)
        b.emit(Op.SHR, OF, 19, 21, width)
        b.emit(Op.XOR, 19, 16, 17, width)
        b.emit(Op.XOR, 19, 19, 18, width)
        b.constant(21, 4)
        b.emit(Op.SHR, 19, 19, 21)
        b.constant(21, 1)
        b.emit(Op.AND, AF, 19, 21)
    else:
        for flag in (CF, OF, AF):
            b.constant(flag, 0)  # AF is undefined by x86 for logical operations.
    parity(b, 18, PF)


def condition(b, code, registers=None):
    registers = registers or {flag: flag for flag in (CF, PF, ZF, SF, OF)}
    base, inverted = code // 2, code & 1
    if base in (0, 1, 2, 4, 5):
        b.emit(Op.MOV, 16, registers[{0: OF, 1: CF, 2: ZF, 4: SF, 5: PF}[base]])
    elif base == 3:
        b.emit(Op.OR, 16, registers[CF], registers[ZF])
    elif base in (6, 7):
        b.emit(Op.XOR, 16, registers[SF], registers[OF])
        if base == 7:
            b.emit(Op.OR, 16, 16, registers[ZF])
    if inverted:
        b.constant(17, 1)
        b.emit(Op.XOR, 16, 16, 17)


def conditional_move(b, i):
    """Select with an all-zero/all-one mask derived from the condition in r16."""
    dest, src = i.destination.index, i.source.index
    b.constant(17, 0)
    b.emit(Op.SUB, 16, 17, 16)
    b.emit(Op.XOR, 17, dest, src, i.width)
    b.emit(Op.AND, 17, 17, 16)
    # Even a false CMOVcc clears the high half of a 32-bit destination.
    b.emit(Op.XOR, dest, dest, 17, i.width)


def materialize_rflags(b, destination):
    b.constant(destination, 0x202)  # Fixed bit 1 and modeled enabled-interrupt bit.
    for flag, shift in ((CF, 0), (PF, 2), (AF, 4), (ZF, 6), (SF, 7), (OF, 11)):
        b.constant(20, shift)
        b.emit(Op.SHL, 19, flag, 20)
        b.emit(Op.OR, destination, destination, 19)


def translate(instruction, native_base):
    b = Builder(native_base)
    i = instruction
    name, width = i.name, i.width
    b.constant(RIP, i.end)
    if name == "mov":
        read(b, i.source, 16, width, i.end)
        write(b, i.destination, 16, width, i.end)
    elif name in ("movsx", "movzx"):
        extend_move(b, i)
    elif name == "cdq":
        cdq(b)
    elif name in DIVIDES:
        divide(b, i)
        for flag in STATUS:
            b.constant(flag, 0)  # x86 leaves arithmetic status undefined.
    elif name == "mul":
        multiply_unsigned(b, i)
    elif name == "imul":
        multiply(b, i)
        flags(b, name, width)
        write(b, i.destination, 18, width, i.end)
    elif name in SHIFTS:
        count = shift_count(i)
        shift(b, i, count)
        if count != 0:
            if count is None:
                # Skip flag writes if the runtime count masks to zero.
                b.constant(19, 0)
                b.emit(Op.EQ, 19, 17, 19)
                skip = len(b.code)
                b.emit(Op.JNZ, 19)
            shift_flags(b, i)
            if count is None:
                b.patch_jump(skip, Op.JNZ, 19)
    elif name == "lea":
        address(b, i.source, i.end)
        write(b, i.destination, 22, width, i.end)
    elif name == "neg":
        negate(b, i)
        flags(b, "sub", width)
        write(b, i.destination, 18, width, i.end, address_ready=True)
    elif name in ("add", "sub", "cmp", "and", "or", "xor", "test", "inc", "dec"):
        read(b, i.destination, 16, width, i.end)
        read(b, i.source, 17, width, i.end)
        # At most one operand is memory. Preserve its address in r22 through flags.
        operation = {"add": Op.ADD, "sub": Op.SUB, "cmp": Op.SUB,
                     "and": Op.AND, "test": Op.AND, "or": Op.OR, "xor": Op.XOR,
                     "inc": Op.ADD, "dec": Op.SUB}[name]
        b.emit(operation, 18, 16, 17, width)
        flags(b, name, width)
        if name not in ("cmp", "test"):
            write(b, i.destination, 18, width, i.end, address_ready=True)
    elif name == "jcc":
        condition(b, i.condition)
        branch_offset = len(b.code)
        b.emit(Op.JNZ, 16, immediate=0)
        b.emit(Op.TRAP, immediate=YIELD)
        target = b.pc
        b.code[branch_offset:branch_offset + 12] = encode(Op.JNZ, 16, immediate=target)
        b.constant(RIP, i.target)
    elif name == "setcc":
        condition(b, i.condition)
        write(b, i.destination, 16, 8, i.end)
    elif name == "cmovcc":
        condition(b, i.condition)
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
        b.constant(1, i.end)  # SYSCALL clobbers RCX and R11.
        materialize_rflags(b, 11)
        b.emit(Op.TRAP, immediate=SYSCALL)
        return bytes(b.code)
    elif name != "nop":
        raise ValueError(f"unimplemented lowering {name}")
    b.emit(Op.TRAP, immediate=YIELD)
    return bytes(b.code)
