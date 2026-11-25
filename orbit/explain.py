"""Diagnostics for the actual blocks translated during a bounded run."""

from dataclasses import asdict

from .elf import function_symbols
from .errors import OrbitError
from .isa import FIELDS, INDEXED, PAYLOAD, decode, unpack_indexed
from .runtime import Runtime, RIP
from .x86 import decode_x86

GPRS = ("rax", "rcx", "rdx", "rbx", "rsp", "rbp", "rsi", "rdi",
        "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15")


def locate(row, key, symbols, field="location"):
    if row[key] is not None and (location := symbols.locate(row[key])) is not None:
        row[field] = location
    return row


def guest_row(ins, raw, symbols):
    row = locate({**asdict(ins), "bytes": raw}, "ip", symbols)
    return locate(row, "target", symbols, "target_location")


def inspect_fault(runtime, ip, symbols):
    # Capture only bytes the actual decoder can read. Never look ahead.
    captured = bytearray()

    def fetch(address, size):
        data = runtime.image.fetch(runtime.memory, address, size)
        captured.extend(data)
        return data

    try:
        ins = decode_x86(fetch, ip)
    except OrbitError:
        return captured.hex(), None
    raw = captured.hex()
    return raw, guest_row(ins, raw, symbols)


def native_listing(block):
    offset = 0
    while offset < len(block.code):
        pc = block.base + offset
        i = decode(lambda addr, n: block.code[addr - block.base:addr - block.base + n], pc)
        operands = [f"r{getattr(i, r)}" for r in FIELDS[i.op]]
        if i.op in INDEXED:
            operands.extend(map(str, unpack_indexed(i.immediate)))
        elif i.op in PAYLOAD:
            operands.append(f"{i.immediate:#x}")
        yield {"pc": pc, "bytes": block.code[offset:offset + i.size].hex(),
               "instruction": " ".join([f"{i.op.name.lower()}.{i.width}", ", ".join(operands)]).rstrip()}
        offset += i.size


class Profile:
    def __init__(self, predictor):
        self.blocks = {}
        self.failure = None
        self.predictor = predictor

    def translated(self, runtime, block):
        self.blocks[block.base] = {"base": block.base, "executions": 0, "orbit_steps": 0,
                                    "guest": [guest_row(i, runtime.image.fetch(
                                        runtime.memory, i.ip, i.end - i.ip).hex(), self.symbols)
                                             for i in block.instructions],
                                   "orbit_bytes": block.code.hex()}

    def executed(self, runtime, block, steps, before):
        row = self.blocks[block.base]
        row["executions"] += 1
        row["orbit_steps"] += steps
        if self.predictor is not None and block.instructions[-1].name == "jcc":
            self.predictor.executed(block.instructions[-1], runtime.cpu.registers[RIP])

    def failed(self, runtime, ip, block, exc, steps):
        raw, _ = inspect_fault(runtime, ip, self.symbols)
        self.failure = locate({"pc": ip, "bytes": raw, "reason": str(exc),
                               "block": block.base if block is not None else None, "orbit_steps": steps},
                              "pc", self.symbols)


def explain(data, *, mode="optimized", engine="python", max_guest_steps=100_000,
            max_orbit_steps=1_000_000, predict_branches=False, **inputs):
    predictor = None
    if predict_branches:
        from .predict import BranchProfile

        predictor = BranchProfile()
    profile = Profile(predictor)
    report = {"mode": mode, "engine": engine, "exit_code": None, "failure": None, "blocks": [],
              "stdout_hex": "", "stderr_hex": "", "guest_steps": 0, "orbit_steps": 0}
    runtime = None
    try:
        runtime = Runtime(data, mode, engine=engine, observer=profile, **inputs)
        profile.symbols = function_symbols(data, runtime.image)
        result = runtime.run(max_guest_steps, max_orbit_steps)
        report["exit_code"] = result.exit_code
    except OrbitError as exc:
        report["failure"] = profile.failure or {"pc": None, "bytes": "", "reason": str(exc)}
    if runtime is not None:
        report.update(stdout_hex=runtime.stdout.hex(), stderr_hex=runtime.stderr.hex(),
                      guest_steps=runtime.guest_steps, orbit_steps=runtime.cpu.steps)
        for block in sorted(runtime.cache.values(), key=lambda b: b.base):
            row = profile.blocks[block.base]
            row["orbit"] = list(native_listing(block))
            report["blocks"].append(row)
    if predictor is not None:
        report["branch_prediction"] = predictor.report()
    return report


def guest_operand(operand):
    if "value" in operand:
        return f"{operand['value']:#x}"
    if "offset" in operand:
        suffix = "[8:16]" if operand["offset"] else ""
        return GPRS[operand["index"]] + suffix
    parts = []
    if operand["rip_relative"]:
        parts.append("rip")
    if operand["base"] is not None:
        parts.append(guest_operand({"index": operand["base"], "offset": 0}))
    if operand["index"] is not None:
        index = guest_operand({"index": operand["index"], "offset": 0})
        parts.append(f"{index}*{operand['scale']}")
    disp = operand["displacement"]
    expression = "+".join(parts)
    if disp:
        expression += f"{disp:+#x}" if expression else f"{disp:#x}"
    return f"[{expression or '0'}]"


def address(row, key="pc", field="location"):
    return row.get(field) or f"{row[key]:#x}"


def guest_text(i):
    names = ("destination",) if i["name"] in ("inc", "dec") else ("destination", "source", "immediate")
    operands = ", ".join(guest_operand(i[k]) for k in names if i[k] is not None)
    target = "" if i["target"] is None else f" -> {address(i, 'target', 'target_location')}"
    condition = "" if i["condition"] is None else f"[{i['condition']:x}]"
    return f"{i['name']}.{i['width']}{condition} {operands}{target}".rstrip()


def render(report):
    lines = [f"{report['mode']} / {report['engine']}: {report['guest_steps']} guest steps, "
             f"{report['orbit_steps']} ORBIT steps"]
    if "branch_prediction" in report:
        p = report["branch_prediction"]
        n = p["branches"]
        lines.append(f"Shadow branch prediction: {n} scored, {p['taken']} taken, {p['ambiguous']} ambiguous")
        for label, misses in (("Static (backward taken)", p["static_misses"]), ("Two-bit", p["two_bit_misses"])):
            accuracy = f"{1 - misses / n:.2%} correct" if n else "no scored branches"
            lines.append(f"  {label}: {misses} misses ({accuracy})")
    for block in report["blocks"]:
        lines.append(f"ORBIT block {block['base']:#x}: {block['executions']} executions, "
                     f"{block['orbit_steps']} ORBIT steps")
        for i in block["guest"]:
            lines.append(f"  x86   {address(i, 'ip')}  {i['bytes']}  {guest_text(i)}")
        for i in block["orbit"]:
            lines.append(f"  ORBIT {i['pc']:#x}  {i['bytes']}  {i['instruction']}")
    if report["failure"] is None:
        lines.append(f"guest exit {report['exit_code']}")
    else:
        fault = report["failure"]
        where = "" if fault["pc"] is None else f" at x86 {address(fault)} [{fault['bytes']}]"
        lines.append(f"stopped{where}: {fault['reason']}")
    for stream in ("stdout", "stderr"):
        if report[f"{stream}_hex"]:
            lines.append(f"guest {stream}: {bytes.fromhex(report[f'{stream}_hex'])!r}")
    return "\n".join(lines)
