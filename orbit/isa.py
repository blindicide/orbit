"""Native instruction encoding; see docs/ISA-1.0.md."""

from dataclasses import dataclass
from enum import IntEnum
import struct

from .errors import DecodeError

MASK64 = (1 << 64) - 1
WIDTHS = (8, 16, 32, 64)


class Op(IntEnum):
    MOVI = 1
    MOV = 2
    ADD = 3
    SUB = 4
    AND = 5
    OR = 6
    XOR = 7
    SHL = 8
    SHR = 9
    SAR = 10
    EQ = 11
    LTU = 12
    LTS = 13
    LOAD = 14
    STORE = 15
    JMP = 16
    JNZ = 17
    TRAP = 18
    SEXT = 19
    MUL = 20
    MULHU = 21
    MULHS = 22
    DIVU = 23
    DIVS = 24
    REMU = 25
    REMS = 26
    LEAX = 27
    LOADX = 28
    STOREX = 29
    ADDM = 30
    JMPR = 31


class SXSOp(IntEnum):
    SHA256SUM0 = 32
    SHA256SUM1 = 33
    SHA256SIG0 = 34
    SHA256SIG1 = 35


INDEXED = {Op.LEAX, Op.LOADX, Op.STOREX, Op.ADDM}
CONTROL = {Op.JMP, Op.JNZ, Op.JMPR, Op.TRAP}
PAYLOAD = {Op.MOVI, Op.JMP, Op.JNZ, Op.TRAP} | INDEXED
FIELDS = {
    Op.MOVI: "d", Op.MOV: "da", Op.SEXT: "da", Op.LOAD: "da", Op.STORE: "da",
    Op.JMP: "", Op.JNZ: "d", Op.JMPR: "a", Op.TRAP: "",
}
for _op in Op:
    FIELDS.setdefault(_op, "dab")
FIELDS.update(dict.fromkeys(SXSOp, "da"))


@dataclass(frozen=True)
class Instruction:
    op: Op | SXSOp
    d: int = 0
    a: int = 0
    b: int = 0
    width: int = 64
    immediate: int = 0

    @property
    def size(self):
        return 12 if self.op in PAYLOAD else 4


def encode(op, d=0, a=0, b=0, width=64, immediate=0, *, sxs=False):
    try:
        op = Op(op)
    except ValueError:
        if not sxs:
            raise
        op = SXSOp(op)
    if width not in WIDTHS or any(not 0 <= r < 32 for r in (d, a, b)):
        raise ValueError("invalid width or register")
    for field, value in zip("dab", (d, a, b)):
        if field not in FIELDS[op] and value:
            raise ValueError(f"unused {field} field must be zero")
    if op in CONTROL and width != 64:
        raise ValueError("control instructions require the canonical 64-bit width")
    if sxs and isinstance(op, SXSOp) and width != 32:
        raise ValueError("ORBIT-SXS instructions require width 32")
    if op not in PAYLOAD and immediate:
        raise ValueError("instruction has no immediate")
    if op in INDEXED and not 0 <= immediate < 1 << 34:
        raise ValueError("reserved indexed payload bits must be zero")
    word = ((2 if op in PAYLOAD else 0) | (int(op) << 2) | (d << 10)
            | (a << 15) | (b << 20) | (WIDTHS.index(width) << 25))
    return struct.pack("<I", word) + (
        struct.pack("<Q", immediate & MASK64) if op in PAYLOAD else b""
    )


def decode(fetch, pc, *, sxs=False):
    if pc & 3:
        raise DecodeError(f"unaligned ORBIT pc {pc:#x}")
    word, = struct.unpack("<I", fetch(pc, 4))
    if word >> 27:
        raise DecodeError("reserved ORBIT header bits are nonzero")
    code = (word >> 2) & 255
    try:
        op = SXSOp(code) if sxs and 32 <= code <= 35 else Op(code)
    except ValueError as exc:
        raise DecodeError("unknown ORBIT opcode") from exc
    if (word & 3) != (2 if op in PAYLOAD else 0):
        raise DecodeError("invalid ORBIT instruction length")
    d, a, b = (word >> 10) & 31, (word >> 15) & 31, (word >> 20) & 31
    width = WIDTHS[(word >> 25) & 3]
    for field, value in zip("dab", (d, a, b)):
        if field not in FIELDS[op] and value:
            raise DecodeError("unused ORBIT register field is nonzero")
    if op in CONTROL and width != 64:
        raise DecodeError("noncanonical ORBIT control width")
    if sxs and code >= 32 and width != 32:
        raise DecodeError("noncanonical ORBIT-SXS width")
    immediate = struct.unpack("<Q", fetch(pc + 4, 8))[0] if op in PAYLOAD else 0
    if op in INDEXED and immediate >> 34:
        raise DecodeError("reserved indexed payload bits are nonzero")
    return Instruction(op, d, a, b, width, immediate)


def indexed(scale, displacement):
    if scale not in (1, 2, 4, 8) or not -(1 << 31) <= displacement < 1 << 31:
        raise ValueError("indexed operands require scale 1/2/4/8 and a signed 32-bit displacement")
    return ((scale.bit_length() - 1) << 32) | (displacement & 0xffffffff)


def unpack_indexed(payload):
    return 1 << (payload >> 32), signed(payload, 32)


def signed(value, width):
    value &= (1 << width) - 1
    return value - (1 << width) if value >> (width - 1) else value
