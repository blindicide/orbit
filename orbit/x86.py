"""Strict decoder for the documented x86-64 subset, not a full decoder."""

from dataclasses import dataclass

from .errors import DecodeError
from .isa import MASK64


@dataclass(frozen=True)
class Reg:
    index: int
    offset: int = 0  # AH/CH/DH/BH select bits 8..15 of the corresponding register.


@dataclass(frozen=True)
class Imm:
    value: int


@dataclass(frozen=True)
class Address:
    base: int | None = None
    index: int | None = None
    scale: int = 1
    displacement: int = 0
    rip_relative: bool = False


@dataclass(frozen=True)
class X86Instruction:
    ip: int
    end: int
    name: str
    width: int = 64
    destination: Reg | Address | None = None
    source: Reg | Address | Imm | None = None
    target: int | None = None
    condition: int | None = None
    source_width: int | None = None  # Extension moves have a narrower source.
    immediate: Imm | None = None  # Third operand for immediate IMUL.


class Reader:
    def __init__(self, fetch, ip):
        self.fetch = fetch
        self.ip = ip
        self.start = ip

    def integer(self, size, signed=False):
        if self.ip - self.start + size > 15 or self.ip + size > MASK64 + 1:
            raise DecodeError("x86 instruction exceeds length/address limit")
        data = self.fetch(self.ip, size)
        self.ip += size
        return int.from_bytes(data, "little", signed=signed)

    def byte(self):
        return self.integer(1)


def modrm(reader, rex):
    byte = reader.byte()
    mode, group, rm = byte >> 6, (byte >> 3) & 7, byte & 7
    reg = Reg(group + (8 if rex & 4 else 0))
    if mode == 3:
        return reg, Reg(rm + (8 if rex & 1 else 0)), group
    base = index = None
    scale = 1
    displacement = 0
    rip = False
    if rm == 4:
        sib = reader.byte()
        scale = 1 << (sib >> 6)
        ix, bs = (sib >> 3) & 7, sib & 7
        if ix != 4 or rex & 2:
            index = ix + (8 if rex & 2 else 0)
        if mode == 0 and bs == 5:
            displacement = reader.integer(4, signed=True)
        else:
            base = bs + (8 if rex & 1 else 0)
    elif mode == 0 and rm == 5:
        rip = True
        displacement = reader.integer(4, signed=True)
    else:
        base = rm + (8 if rex & 1 else 0)
    if mode == 1:
        displacement = reader.integer(1, signed=True)
    elif mode == 2:
        displacement = reader.integer(4, signed=True)
    return reg, Address(base, index, scale, displacement, rip), group


def decode_x86(fetch, ip):
    r = Reader(fetch, ip)
    opcode = r.byte()
    word_prefix = opcode == 0x66
    if word_prefix:
        opcode = r.byte()
    rex = 0
    has_rex = 0x40 <= opcode <= 0x4f
    if has_rex:
        rex = opcode & 15
        opcode = r.byte()
    width = 64 if rex & 8 else 16 if word_prefix else 32
    if word_prefix and not (0xb8 <= opcode <= 0xbf or opcode in (
        0x01, 0x03, 0x09, 0x0b, 0x21, 0x23, 0x29, 0x2b, 0x31, 0x33, 0x39, 0x3b,
        0x85, 0x89, 0x8b, 0xc7, 0x81, 0x83, 0x05, 0x0d, 0x25, 0x2d, 0x35, 0x3d,
        0xa9, 0xf7, 0xff, 0x90, 0x0f,
    )):
        raise DecodeError(f"unsupported x86 opcode with 66 prefix: {opcode:02x}")

    def byte_operand(operand):
        if isinstance(operand, Reg) and not has_rex and 4 <= operand.index <= 7:
            return Reg(operand.index - 4, 8)
        return operand

    def ins(name, destination=None, source=None, *, bits=width, target=None, condition=None,
            source_bits=None, immediate=None):
        return X86Instruction(ip, r.ip, name, bits, destination, source, target, condition,
                              source_bits, immediate)

    if 0xb8 <= opcode <= 0xbf:
        dest = Reg(opcode - 0xb8 + (8 if rex & 1 else 0))
        return ins("mov", dest, Imm(r.integer(width // 8)))
    if 0xb0 <= opcode <= 0xb7:
        dest = byte_operand(Reg(opcode - 0xb0 + (8 if rex & 1 else 0)))
        return ins("mov", dest, Imm(r.byte()), bits=8)
    if opcode in (0x88, 0x8a):
        reg, rm, _ = modrm(r, rex)
        reg, rm = byte_operand(reg), byte_operand(rm)
        return ins("mov", rm, reg, bits=8) if opcode == 0x88 else ins("mov", reg, rm, bits=8)
    if opcode in (0x89, 0x8b, 0x8d):
        reg, rm, _ = modrm(r, rex)
        if opcode == 0x8d:
            if isinstance(rm, Reg):
                raise DecodeError("LEA requires a memory addressing expression")
            return ins("lea", reg, rm)
        return ins("mov", rm, reg) if opcode == 0x89 else ins("mov", reg, rm)
    if opcode == 0x63:
        if width != 64:
            raise DecodeError("only REX.W MOVSXD is supported")
        reg, rm, _ = modrm(r, rex)
        return ins("movsx", reg, rm, source_bits=32)
    if opcode == 0x98 and width == 64:
        return ins("movsx", Reg(0), Reg(0), source_bits=32)
    if opcode == 0x99 and width == 32:
        return ins("cdq")
    if opcode in (0xc6, 0xc7):
        _, rm, group = modrm(r, rex)
        if group != 0:
            raise DecodeError("unsupported C7 opcode extension")
        if opcode == 0xc6:
            return ins("mov", byte_operand(rm), Imm(r.byte()), bits=8)
        return ins("mov", rm, Imm(r.integer(min(width // 8, 4), signed=width == 64)))
    binary = {
        0x01: "add", 0x03: "add", 0x09: "or", 0x0b: "or",
        0x21: "and", 0x23: "and", 0x29: "sub", 0x2b: "sub",
        0x31: "xor", 0x33: "xor", 0x39: "cmp", 0x3b: "cmp", 0x85: "test",
    }
    if opcode in binary:
        reg, rm, _ = modrm(r, rex)
        reverse = opcode in (0x03, 0x0b, 0x23, 0x2b, 0x33, 0x3b)
        return ins(binary[opcode], reg if reverse else rm, rm if reverse else reg)
    byte_binary = {
        0x00: "add", 0x02: "add", 0x08: "or", 0x0a: "or",
        0x20: "and", 0x22: "and", 0x28: "sub", 0x2a: "sub",
        0x30: "xor", 0x32: "xor", 0x38: "cmp", 0x3a: "cmp", 0x84: "test",
    }
    if opcode in byte_binary:
        reg, rm, _ = modrm(r, rex)
        reg, rm = byte_operand(reg), byte_operand(rm)
        reverse = opcode in (0x02, 0x0a, 0x22, 0x2a, 0x32, 0x3a)
        return ins(byte_binary[opcode], reg if reverse else rm, rm if reverse else reg, bits=8)
    if opcode in (0x80, 0x81, 0x83):
        _, rm, group = modrm(r, rex)
        names = {0: "add", 1: "or", 4: "and", 5: "sub", 6: "xor", 7: "cmp"}
        if group not in names:
            raise DecodeError("unsupported arithmetic opcode extension")
        immediate = r.integer(1 if opcode in (0x80, 0x83) else min(width // 8, 4), signed=True)
        return ins(names[group], byte_operand(rm) if opcode == 0x80 else rm,
                   Imm(immediate), bits=8 if opcode == 0x80 else width)
    accumulator = {0x05: "add", 0x0d: "or", 0x25: "and", 0x2d: "sub", 0x35: "xor", 0x3d: "cmp", 0xa9: "test"}
    if opcode in accumulator:
        return ins(accumulator[opcode], Reg(0), Imm(r.integer(min(width // 8, 4), signed=True)))
    byte_accumulator = {0x04: "add", 0x0c: "or", 0x24: "and", 0x2c: "sub", 0x34: "xor", 0x3c: "cmp", 0xa8: "test"}
    if opcode in byte_accumulator:
        return ins(byte_accumulator[opcode], Reg(0), Imm(r.byte()), bits=8)
    if opcode in (0xf6, 0xf7):
        _, rm, group = modrm(r, rex)
        if opcode == 0xf7 and width == 64 and not word_prefix and group == 4:
            return ins("mul", source=rm)
        if opcode == 0xf7 and width == 32 and group in (6, 7):
            return ins("div" if group == 6 else "idiv", source=rm)
        if opcode == 0xf7 and width in (32, 64) and group == 3:
            return ins("neg", rm)
        if group != 0:
            raise DecodeError("unsupported F6/F7 opcode extension or operand width")
        if opcode == 0xf6:
            return ins("test", byte_operand(rm), Imm(r.byte()), bits=8)
        return ins("test", rm, Imm(r.integer(min(width // 8, 4), signed=True)))
    if 0x70 <= opcode <= 0x7f:
        displacement = r.integer(1, signed=True)
        return ins("jcc", target=(r.ip + displacement) & MASK64, condition=opcode & 15)
    if opcode in (0xe9, 0xeb, 0xe8):
        displacement = r.integer(1 if opcode == 0xeb else 4, signed=True)
        return ins("call" if opcode == 0xe8 else "jmp", target=(r.ip + displacement) & MASK64)
    if opcode in (0xfe, 0xff):
        _, rm, group = modrm(r, rex)
        if group in (0, 1):
            return ins("inc" if group == 0 else "dec", byte_operand(rm) if opcode == 0xfe else rm,
                       Imm(1), bits=8 if opcode == 0xfe else width)
        if opcode == 0xfe or word_prefix or group not in (2, 4, 6):
            raise DecodeError("unsupported FF opcode extension")
        return ins({2: "call", 4: "jmp", 6: "push"}[group], source=rm, bits=64)
    if 0x50 <= opcode <= 0x57:
        return ins("push", source=Reg(opcode - 0x50 + (8 if rex & 1 else 0)), bits=64)
    if 0x58 <= opcode <= 0x5f:
        return ins("pop", destination=Reg(opcode - 0x58 + (8 if rex & 1 else 0)), bits=64)
    if opcode in (0x68, 0x6a):
        return ins("push", source=Imm(r.integer(4 if opcode == 0x68 else 1, signed=True)), bits=64)
    if opcode in (0x69, 0x6b):
        reg, rm, _ = modrm(r, rex)
        if not isinstance(rm, Reg):
            raise DecodeError("immediate IMUL memory sources are unsupported")
        immediate = Imm(r.integer(1 if opcode == 0x6b else 4, signed=True))
        return ins("imul", reg, rm, immediate=immediate)
    if opcode in (0xd1, 0xc1, 0xd3):
        _, rm, group = modrm(r, rex)
        name = {4: "shl", 5: "shr", 7: "sar"}.get(group)
        if name is None or not isinstance(rm, Reg):
            raise DecodeError("unsupported group-2 shift form")
        count = Reg(1) if opcode == 0xd3 else Imm(r.byte() if opcode == 0xc1 else 1)
        return ins(name, rm, count)
    if opcode == 0xc3:
        return ins("ret", bits=64)
    if opcode == 0x90 and not rex & 1:
        return ins("nop")
    if opcode == 0x0f:
        second = r.byte()
        if word_prefix and second != 0x1f:
            raise DecodeError(f"unsupported x86 opcode with 66 prefix: 0f {second:02x}")
        if second in (0xb6, 0xb7, 0xbe, 0xbf):
            reg, rm, _ = modrm(r, rex)
            bits = 16 if second & 1 else 8
            return ins("movsx" if second & 8 else "movzx", reg,
                       byte_operand(rm) if bits == 8 else rm, source_bits=bits)
        if second == 0xaf:
            reg, rm, _ = modrm(r, rex)
            return ins("imul", reg, rm)
        if 0x40 <= second <= 0x4f:
            reg, rm, _ = modrm(r, rex)
            if not isinstance(rm, Reg):
                raise DecodeError("CMOVcc memory sources are unsupported")
            return ins("cmovcc", reg, rm, condition=second & 15)
        if second == 0x05:
            return ins("syscall", bits=64)
        if 0x80 <= second <= 0x8f:
            displacement = r.integer(4, signed=True)
            return ins("jcc", target=(r.ip + displacement) & MASK64, condition=second & 15)
        if 0x90 <= second <= 0x9f:
            _, rm, group = modrm(r, rex)
            if group != 0:
                raise DecodeError("unsupported SETcc register field")
            return ins("setcc", byte_operand(rm), bits=8, condition=second & 15)
        if second == 0x1f:
            _, _, group = modrm(r, rex)
            if group == 0:
                return ins("nop")
        raise DecodeError(f"unsupported x86 opcode 0f {second:02x}")
    raise DecodeError(f"unsupported x86 opcode/prefix {opcode:02x}")
