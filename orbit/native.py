"""Flat-image native tools, separate from the x86 guest environment."""

import re

from .cpu import make_cpu
from .errors import DecodeError, OrbitError
from .isa import FIELDS, INDEXED, MASK64, PAYLOAD, Op, SXSOp, decode, encode, indexed, unpack_indexed
from .memory import Memory

CODE_LIMIT = 1 << 20
RAM_BASE, RAM_SIZE = CODE_LIMIT, 1 << 16
SOURCE_LIMIT = 16 * CODE_LIMIT
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")
REGISTER = re.compile(r"r([0-9]|[12][0-9]|3[01])\Z", re.IGNORECASE)


def assemble(text, *, sxs=False):
    labels, instructions = {}, []
    pc = 0
    for line_number, line in enumerate(text.splitlines(), 1):
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            label, line = (part.strip() for part in line.split(":", 1))
            if not IDENTIFIER.fullmatch(label) or label in labels:
                raise OrbitError(f"line {line_number}: invalid or duplicate label {label!r}")
            labels[label] = pc
        if not line:
            continue
        mnemonic, *rest = line.split(None, 1)
        name, separator, suffix = mnemonic.partition(".")
        try:
            key = name.upper()
            op = SXSOp[key] if sxs and key in SXSOp.__members__ else Op[key]
            width = {"8": 8, "16": 16, "32": 32, "64": 64}[suffix] if separator else 64
        except KeyError as exc:
            raise OrbitError(f"line {line_number}: unknown mnemonic or width: {mnemonic}") from exc
        args = [arg.strip() for arg in rest[0].split(",")] if rest else []
        instructions.append((line_number, op, width, args))
        pc += 12 if op in PAYLOAD else 4
        if pc > CODE_LIMIT:
            raise OrbitError("native image size limit exceeded")
    if not instructions:
        raise OrbitError("empty native assembly")

    def value(token, allow_label=False):
        if allow_label and token in labels:
            return labels[token]
        return int(token, 0)

    code = bytearray()
    for line, op, width, args in instructions:
        registers = FIELDS[op]
        required = len(registers) + (2 if op in INDEXED else int(op in PAYLOAD))
        try:
            if len(args) != required:
                raise ValueError(f"expected {required} operands")
            fields = {}
            for field, token in zip(registers, args):
                match = REGISTER.fullmatch(token)
                if not match:
                    raise ValueError(f"invalid register {token!r}")
                fields[field] = int(match[1])
            immediate = 0
            if op in INDEXED:
                immediate = indexed(value(args[-2]), value(args[-1]))
            elif op in PAYLOAD:
                immediate = value(args[-1], op in (Op.JMP, Op.JNZ, Op.MOVI))
                if not -(1 << 63) <= immediate <= MASK64:
                    raise ValueError("immediate must fit in 64 bits")
            code.extend(encode(op, **fields, width=width, immediate=immediate, sxs=sxs))
        except ValueError as exc:
            raise OrbitError(f"line {line}: {exc}") from exc
    return bytes(code)


def check_image(code):
    if not 0 < len(code) <= CODE_LIMIT:
        raise OrbitError("native image must contain 1 byte through 1 MiB")


def disassemble(code, *, sxs=False):
    check_image(code)

    def fetch(address, size):
        if address + size > len(code):
            raise DecodeError(f"truncated native instruction at image offset {address:#x}")
        return code[address:address + size]

    pc, lines = 0, []
    while pc < len(code):
        ins = decode(fetch, pc, sxs=sxs)
        args = [f"r{getattr(ins, field)}" for field in FIELDS[ins.op]]
        if ins.op in INDEXED:
            args.extend(map(str, unpack_indexed(ins.immediate)))
        elif ins.op in PAYLOAD:
            args.append(f"{ins.immediate:#x}")
        line = f"{ins.op.name.lower()}.{ins.width}" + (" " + ", ".join(args) if args else "")
        lines.append(f"{line}  # {pc:#x}")
        pc += ins.size
    return "\n".join(lines) + "\n"


def run_native(code, max_steps=1_000_000, *, engine="python", sxs=False):
    check_image(code)
    if max_steps < 1:
        raise OrbitError("instruction budget must be positive")
    memory = Memory()
    memory.map(0, len(code), "rx", code, "flat image")
    memory.map(RAM_BASE, RAM_SIZE, "rw", name="flat image scratch RAM")
    cpu = make_cpu(memory, engine, sxs=sxs)
    event = cpu.run(max_steps)
    return {"pc": event.pc, "trap": event.reason, "steps": cpu.steps, "registers": cpu.registers}
