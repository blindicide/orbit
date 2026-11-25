"""Host-independent integer reference interpreter for native ORBIT bytes."""

from dataclasses import dataclass

from .errors import ArithmeticFault, DecodeError, ExecutionLimit, OrbitError
from .isa import INDEXED, MASK64, Op, SXSOp, decode, signed, unpack_indexed

DIVISION = {Op.DIVU, Op.DIVS, Op.REMU, Op.REMS}
ENGINES = ("python", "rust")
SHA_SHIFTS = {
    SXSOp.SHA256SUM0: (2, 13, 22, True), SXSOp.SHA256SUM1: (6, 11, 25, True),
    SXSOp.SHA256SIG0: (7, 18, 3, False), SXSOp.SHA256SIG1: (17, 19, 10, False),
}


def make_cpu(memory, engine, *, sxs=False):
    if engine == "python":
        return CPU(memory, sxs=sxs)
    if engine == "rust":
        from .rust_engine import RustCPU

        return RustCPU(memory, sxs=sxs)
    raise OrbitError(f"unknown execution engine {engine!r}")


@dataclass(frozen=True)
class Trap:
    reason: int
    pc: int


class CPU:
    def __init__(self, memory, pc=0, *, sxs=False):
        self.memory = memory
        self.pc = pc
        self.registers = [0] * 32
        self.steps = 0
        self._sxs = sxs

    def step(self):
        ins = decode(self.memory.fetch, self.pc, sxs=self._sxs)
        r = self.registers
        mask = (1 << ins.width) - 1
        a, b = r[ins.a] & mask, r[ins.b] & mask
        next_pc = (self.pc + ins.size) & MASK64
        op = ins.op
        result = None
        if op == Op.MOVI:
            result = ins.immediate & mask
        elif op == Op.MOV:
            result = a
        elif op == Op.ADD:
            result = (a + b) & mask
        elif op == Op.SUB:
            result = (a - b) & mask
        elif op == Op.AND:
            result = a & b
        elif op == Op.OR:
            result = a | b
        elif op == Op.XOR:
            result = a ^ b
        elif op in (Op.SHL, Op.SHR, Op.SAR):
            count = r[ins.b]  # Full count, not narrowed or host-masked.
            if op == Op.SHL:
                result = (a << count) & mask if count < ins.width else 0
            elif op == Op.SHR:
                result = a >> count if count < ins.width else 0
            else:
                result = (signed(a, ins.width) >> min(count, ins.width)) & mask
        elif op == Op.EQ:
            result = int(a == b)
        elif op == Op.LTU:
            result = int(a < b)
        elif op == Op.LTS:
            result = int(signed(a, ins.width) < signed(b, ins.width))
        elif op == Op.LOAD:
            result = int.from_bytes(self.memory.read(r[ins.a], ins.width // 8), "little")
        elif op == Op.STORE:
            self.memory.write(r[ins.a], (r[ins.d] & mask).to_bytes(ins.width // 8, "little"))
        elif op in (Op.JMP, Op.JNZ):
            if op == Op.JMP or r[ins.d] != 0:
                if ins.immediate & 3:
                    raise DecodeError("unaligned ORBIT branch target")
                next_pc = ins.immediate
        elif op == Op.TRAP:
            self.steps += 1
            return Trap(ins.immediate, self.pc)
        elif op == Op.SEXT:
            # Width describes the source; the destination is always a full u64.
            result = signed(a, ins.width) & MASK64
        elif op == Op.MUL:
            result = (a * b) & mask
        elif op == Op.MULHU:
            result = ((a * b) >> ins.width) & mask
        elif op == Op.MULHS:
            product = signed(a, ins.width) * signed(b, ins.width)
            result = (product >> ins.width) & mask
        elif op in DIVISION:
            if not b:
                raise ArithmeticFault("ORBIT division by zero")
            if op in (Op.DIVS, Op.REMS):
                a, b = signed(a, ins.width), signed(b, ins.width)
                if a == -(1 << (ins.width - 1)) and b == -1:
                    raise ArithmeticFault("ORBIT signed division overflow")
                quotient = abs(a) // abs(b)
                if (a < 0) != (b < 0):
                    quotient = -quotient
            else:
                quotient = a // b
            result = (quotient if op in (Op.DIVU, Op.DIVS) else a - quotient * b) & mask
        elif op in INDEXED:
            scale, displacement = unpack_indexed(ins.immediate)
            address = (r[ins.a] + r[ins.b] * scale + displacement) & MASK64
            if op == Op.LEAX:
                result = address & mask
            elif op == Op.STOREX:
                self.memory.write(address, (r[ins.d] & mask).to_bytes(ins.width // 8, "little"))
            else:
                result = int.from_bytes(self.memory.read(address, ins.width // 8), "little")
                if op == Op.ADDM:
                    result = (r[ins.d] + result) & mask
        elif op == Op.JMPR:
            next_pc = r[ins.a]
            if next_pc & 3:
                raise DecodeError("unaligned ORBIT branch target")
        elif op in SHA_SHIFTS:
            i, j, k, rotate_last = SHA_SHIFTS[op]

            def ror(n):
                return (a >> n) | (a << (32 - n))

            result = (ror(i) ^ ror(j) ^ (ror(k) if rotate_last else a >> k)) & mask
        else:
            raise DecodeError("unimplemented ORBIT opcode")
        if result is not None:
            r[ins.d] = result
        self.pc = next_pc
        self.steps += 1
        return None

    def run(self, max_steps=1_000_000):
        for _ in range(max_steps):
            event = self.step()
            if event is not None:
                return event
        raise ExecutionLimit("ORBIT instruction budget exhausted")
