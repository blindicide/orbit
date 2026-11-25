"""A cold-cache translation run and its explicitly measured phases."""

from dataclasses import asdict, dataclass
from time import perf_counter_ns

from .blocks import Block, TERMINATORS, may_fault, translate_block, writes_flags
from .cpu import make_cpu
from .elf import load_elf
from .errors import ArithmeticFault, ExecutionLimit, MemoryFault, OrbitError
from .isa import MASK64
from .memory import Memory
from .telemetry import cpu_delta, cpu_usage, peak_rss_bytes
from .translate import DIVIDE_OVERFLOW, RIP, SYSCALL, YIELD, translate
from .x86 import decode_x86

CODE_BASE = 0x100000000000
CODE_SIZE = 4 * 1024 * 1024
STACK_BASE = 0x7fff00000000
STACK_SIZE = 64 * 1024
OUTPUT_LIMIT = 1024 * 1024
INPUT_LIMIT = 1024 * 1024
ARGV_LIMIT = 16 * 1024  # Strings plus pointer table, well below the stack size.
MODES = ("reference", "lazy", "optimized")
MAX_BLOCK_INSTRUCTIONS = 32
DEFAULT_LINK_BLOCKS = True


def initial_stack(memory, argv):
    top = STACK_BASE + STACK_SIZE
    if argv is None:
        return top - 48  # Retain the exact 1.0 initial stack when not opted in.
    strings, pointers = bytearray(), []
    for arg in argv:
        if not isinstance(arg, bytes) or b"\0" in arg:
            raise OrbitError("guest argv entries must be NUL-free bytes")
        if len(strings) + len(arg) + 1 + 8 * (len(pointers) + 6) + 15 > ARGV_LIMIT:
            raise ExecutionLimit("guest argv limit exceeded")
        pointers.append(len(strings))
        strings.extend(arg + b"\0")
    strings_base = top - len(strings)
    words = [len(pointers), *(strings_base + offset for offset in pointers), 0, 0, 0, 0]
    table = b"".join(word.to_bytes(8, "little") for word in words)
    sp = (strings_base - len(table)) & ~15
    memory.initialize(sp, table)
    if strings:
        memory.initialize(strings_base, strings)
    return sp


@dataclass
class Timings:
    load_ns: int = 0
    translation_ns: int = 0
    execution_ns: int = 0
    services_ns: int = 0
    dispatch_ns: int = 0
    total_ns: int = 0


@dataclass
class Result:
    exit_code: int
    stdout: bytes
    stderr: bytes
    guest_instructions: int
    orbit_instructions: int
    translations: int
    code_bytes: int
    guest_code_bytes: int
    timings: Timings
    pipeline_cpu_time_ns: dict | None = None
    mode: str = "optimized"
    dispatches: int = 0
    cache_lookups: int = 0
    cache_hits: int = 0
    flag_evaluations: int = 0
    peak_rss_bytes: int | None = None
    link_blocks: bool = False
    link_hits: int = 0

    def stats(self):
        return {
            "schema": 2,
            "mode": self.mode,
            "exit_code": self.exit_code,
            "guest_instructions": self.guest_instructions,
            "orbit_instructions": self.orbit_instructions,
            "translations": self.translations,
            "dispatches": self.dispatches,
            "cache_lookups": self.cache_lookups,
            "cache_hits": self.cache_hits,
            "link_blocks": self.link_blocks,
            "link_hits": self.link_hits,
            "flag_evaluations": self.flag_evaluations,
            "code_bytes": self.code_bytes,
            "guest_code_bytes": self.guest_code_bytes,
            "dynamic_instruction_expansion": self.orbit_instructions / self.guest_instructions,
            "code_byte_expansion": self.code_bytes / self.guest_code_bytes,
            "timings": asdict(self.timings),
            "pipeline_cpu_time_ns": self.pipeline_cpu_time_ns,
            "peak_rss_bytes": self.peak_rss_bytes,
        }


class Runtime:
    def __init__(self, data, mode="optimized", *, engine="python", argv=None, stdin=b"", observer=None,
                 link_blocks=DEFAULT_LINK_BLOCKS, single_step=False):
        start = perf_counter_ns()
        if mode not in MODES:
            raise OrbitError(f"unknown translation mode {mode!r}")
        self.mode = mode
        self.single_step = single_step
        self.link_blocks = link_blocks and mode == "optimized" and not single_step
        self.observer = observer
        if len(data) > 64 * 1024 * 1024:
            raise OrbitError("ELF file size limit exceeded")
        if not isinstance(stdin, bytes):
            raise OrbitError("guest stdin must be bytes")
        if len(stdin) > INPUT_LIMIT:
            raise ExecutionLimit("guest stdin limit exceeded")
        self.stdin = stdin
        self.stdin_offset = 0
        self.memory = Memory()
        self.image = load_elf(data, self.memory)
        self.memory.map(CODE_BASE, CODE_SIZE, "rx", name="ORBIT code cache")
        self.memory.map(STACK_BASE, STACK_SIZE, "rw", name="initial guest stack")
        self.cpu = make_cpu(self.memory, engine)
        self.cpu.registers[RIP] = self.image.entry
        # Minimal no-argument stack: argc=0, argv/envp NULL, AT_NULL pair.
        # This is not a complete Linux process startup environment.
        self.cpu.registers[4] = initial_stack(self.memory, argv)
        self.cache = {}
        self.translated_ips = set()
        self.pending_flags = None
        self.code_bytes = 0
        self.guest_code_bytes = 0
        self.guest_steps = 0
        self.dispatches = 0
        self.cache_lookups = 0
        self.cache_hits = 0
        self.link_hits = 0
        self.flag_evaluations = 0
        self.stdout = bytearray()
        self.stderr = bytearray()
        self.timings = Timings(load_ns=perf_counter_ns() - start)

    def compile(self, ip, single=False):
        single = single or self.mode != "optimized" or self.single_step
        key = (ip, self.pending_flags, single)
        self.cache_lookups += 1
        if key in self.cache:
            self.cache_hits += 1
            return self.cache[key]
        start = perf_counter_ns()
        fetch = lambda a, n: self.image.fetch(self.memory, a, n)
        instructions = [decode_x86(fetch, ip)]
        if not single:
            while len(instructions) < MAX_BLOCK_INSTRUCTIONS:
                last = instructions[-1]
                if last.name in TERMINATORS or may_fault(last):
                    break
                try:
                    following = decode_x86(fetch, last.end)
                except OrbitError:
                    # A lookahead fault must not prevent the valid prefix executing.
                    break
                if may_fault(following):
                    break
                instructions.append(following)
        base = CODE_BASE + self.code_bytes
        if self.mode == "reference":
            code = translate(instructions[0], base)
            block = Block(base, code, tuple(instructions), None,
                          6 if writes_flags(instructions[0]) else 0)
        else:
            block = translate_block(instructions, base, self.pending_flags)
        if self.code_bytes + len(block.code) > CODE_SIZE:
            raise ExecutionLimit("translation code-cache limit exceeded")
        self.memory.initialize(base, block.code)
        self.cache[key] = block
        self.code_bytes += len(block.code)
        for instruction in instructions:
            if instruction.ip not in self.translated_ips:
                self.translated_ips.add(instruction.ip)
                self.guest_code_bytes += instruction.end - instruction.ip
        self.timings.translation_ns += perf_counter_ns() - start
        if self.observer is not None:
            self.observer.translated(self, block)
        return block

    def service(self):
        r = self.cpu.registers
        number = r[0]
        if number in (60, 231):  # exit, exit_group
            return r[7] & 255
        if number == 0:  # read from the fixed stdin buffer only
            fd, address, count = r[7], r[6], r[2]
            if fd != 0:
                r[0] = (-9) & MASK64
                return None
            end = min(self.stdin_offset + count, len(self.stdin))
            chunk = self.stdin[self.stdin_offset:end]
            if chunk:
                try:
                    self.memory.write(address, chunk)
                except MemoryFault:
                    r[0] = (-14) & MASK64
                    return None
            self.stdin_offset = end
            r[0] = len(chunk)
            return None
        if number != 1:
            raise OrbitError(f"unsupported Linux x86-64 syscall {number}")
        fd, address, count = r[7], r[6], r[2]
        if fd not in (1, 2):
            r[0] = (-9) & MASK64  # EBADF
            return None
        if count > OUTPUT_LIMIT - len(self.stdout) - len(self.stderr):
            raise ExecutionLimit("captured output limit exceeded")
        try:
            output = self.memory.read(address, count)
        except MemoryFault:
            r[0] = (-14) & MASK64  # EFAULT; no partial-write emulation yet.
            return None
        (self.stdout if fd == 1 else self.stderr).extend(output)
        r[0] = count
        return None

    def run(self, max_guest_steps=100_000, max_orbit_steps=1_000_000):
        predecessor = None
        link_blocks = self.link_blocks
        while self.guest_steps < max_guest_steps:
            ip = self.cpu.registers[RIP]
            snapshot = self.cpu.registers.copy()
            old_pc = self.cpu.pc
            block = None
            observer = self.observer
            if observer is not None:
                old_steps = self.cpu.steps
            try:
                # A predecessor is a *committed block variant*, with a fixed
                # outgoing flag representation. Its link was resolved by the
                # normal cache with exactly those flags. Check the actual RIP.
                link = predecessor.successor if predecessor is not None else None
                if link is not None and link[0] == ip:
                    block = link[1]
                    self.link_hits += 1
                else:
                    block = self.compile(ip)
                    if predecessor is not None and link is None:
                        predecessor.successor = (ip, block)
                if len(block.instructions) > 1 and (
                    len(block.instructions) > max_guest_steps - self.guest_steps
                    or block.native_step_bound > max_orbit_steps - self.cpu.steps
                ):
                    # A budget may interrupt a guest instruction. Keep the old
                    # single-instruction rollback contract instead of speculating
                    # through a multi-instruction block that cannot safely finish.
                    block = None
                    block = self.compile(ip, single=True)
                self.cpu.pc = block.base
                self.memory.begin()
                start = perf_counter_ns()
                event = self.cpu.run(max(0, max_orbit_steps - self.cpu.steps))
                self.timings.execution_ns += perf_counter_ns() - start
                if event.reason == DIVIDE_OVERFLOW:
                    raise ArithmeticFault("x86 division quotient overflow")
                if event.reason not in (YIELD, SYSCALL):
                    raise OrbitError(f"unsupported environment trap {event.reason}")
                exit_code = None
                if event.reason == SYSCALL:
                    start = perf_counter_ns()
                    exit_code = self.service()
                    self.timings.services_ns += perf_counter_ns() - start
                self.memory.commit()
            except OrbitError as exc:
                self.memory.rollback()
                self.cpu.registers[:] = snapshot
                self.cpu.pc = old_pc
                if observer is not None:
                    observer.failed(self, ip, block, exc, self.cpu.steps - old_steps)
                raise OrbitError(f"x86 pc {ip:#x}: {exc}") from exc
            if observer is not None:
                observer.executed(self, block, self.cpu.steps - old_steps, snapshot)
            self.guest_steps += len(block.instructions)
            self.dispatches += 1
            self.flag_evaluations += block.flag_evaluations
            self.pending_flags = block.outgoing_flags
            if link_blocks:
                predecessor = block
            if exit_code is not None:
                return Result(exit_code, bytes(self.stdout), bytes(self.stderr),
                              self.guest_steps, self.cpu.steps, len(self.cache),
                              self.code_bytes, self.guest_code_bytes, self.timings,
                              mode=self.mode, dispatches=self.dispatches,
                               cache_lookups=self.cache_lookups, cache_hits=self.cache_hits,
                               flag_evaluations=self.flag_evaluations, link_blocks=link_blocks,
                               link_hits=self.link_hits)
        raise ExecutionLimit("x86 instruction budget exhausted")


def run_binary(data, *, max_guest_steps=100_000, max_orbit_steps=1_000_000, mode="optimized",
               engine="python", argv=None, stdin=b"", link_blocks=DEFAULT_LINK_BLOCKS):
    """Total includes loading, cold translation, execution, and dispatcher overhead.

    File I/O and Python process startup are deliberately outside this API timer.
    The benchmark command additionally measures full child-process wall time.
    """
    start = perf_counter_ns()
    cpu_start = cpu_usage()
    runtime = Runtime(data, mode, engine=engine, argv=argv, stdin=stdin, link_blocks=link_blocks)
    result = runtime.run(max_guest_steps, max_orbit_steps)
    result.pipeline_cpu_time_ns = cpu_delta(cpu_start, cpu_usage())
    result.peak_rss_bytes = peak_rss_bytes()
    t = result.timings
    t.total_ns = perf_counter_ns() - start
    t.dispatch_ns = t.total_ns - t.load_ns - t.translation_ns - t.execution_ns - t.services_ns
    return result
