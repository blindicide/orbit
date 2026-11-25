"""Diagnostics for the actual blocks translated during a bounded run."""

from dataclasses import asdict

from .errors import OrbitError
from .isa import FIELDS, INDEXED, PAYLOAD, decode, unpack_indexed
from .runtime import Runtime
from .x86 import decode_x86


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
    def __init__(self):
        self.blocks = {}
        self.failure = None

    def translated(self, runtime, block):
        self.blocks[block.base] = {"base": block.base, "executions": 0, "orbit_steps": 0,
                                   "guest": [{**asdict(i), "bytes": runtime.image.fetch(
                                       runtime.memory, i.ip, i.end - i.ip).hex()}
                                             for i in block.instructions],
                                   "orbit_bytes": block.code.hex()}

    def executed(self, block, steps):
        row = self.blocks[block.base]
        row["executions"] += 1
        row["orbit_steps"] += steps

    def failed(self, runtime, ip, block, exc, steps):
        # Fetch only what the failing decoder could actually read, not trailing
        # bytes from the next instruction. Do not report speculative lookahead.
        captured = bytearray()

        def fetch(address, size):
            data = runtime.image.fetch(runtime.memory, address, size)
            captured.extend(data)
            return data

        try:
            decode_x86(fetch, ip)
        except OrbitError:
            pass
        self.failure = {"pc": ip, "bytes": captured.hex(), "reason": str(exc),
                        "block": block.base if block is not None else None, "orbit_steps": steps}


def explain(data, *, mode="optimized", engine="python", max_guest_steps=100_000,
            max_orbit_steps=1_000_000, **inputs):
    profile = Profile()
    report = {"mode": mode, "engine": engine, "exit_code": None, "failure": None, "blocks": [],
              "stdout_hex": "", "stderr_hex": "", "guest_steps": 0, "orbit_steps": 0}
    runtime = None
    try:
        runtime = Runtime(data, mode, engine=engine, observer=profile, **inputs)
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
    return report


def guest_operand(operand):
    if "value" in operand:
        return f"{operand['value']:#x}"
    if "offset" in operand:
        names = ("rax", "rcx", "rdx", "rbx", "rsp", "rbp", "rsi", "rdi",
                 "r8", "r9", "r10", "r11", "r12", "r13", "r14", "r15")
        suffix = "[8:16]" if operand["offset"] else ""
        return names[operand["index"]] + suffix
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


def render(report):
    lines = [f"{report['mode']} / {report['engine']}: {report['guest_steps']} guest steps, "
             f"{report['orbit_steps']} ORBIT steps"]
    for block in report["blocks"]:
        lines.append(f"ORBIT block {block['base']:#x}: {block['executions']} executions, "
                     f"{block['orbit_steps']} ORBIT steps")
        for i in block["guest"]:
            names = ("destination",) if i["name"] in ("inc", "dec") else ("destination", "source", "immediate")
            operands = ", ".join(guest_operand(i[k]) for k in names if i[k] is not None)
            target = "" if i["target"] is None else f" -> {i['target']:#x}"
            condition = "" if i["condition"] is None else f"[{i['condition']:x}]"
            lines.append(f"  x86   {i['ip']:#x}  {i['bytes']}  {i['name']}.{i['width']}{condition} {operands}{target}".rstrip())
        for i in block["orbit"]:
            lines.append(f"  ORBIT {i['pc']:#x}  {i['bytes']}  {i['instruction']}")
    if report["failure"] is None:
        lines.append(f"guest exit {report['exit_code']}")
    else:
        fault = report["failure"]
        where = "" if fault["pc"] is None else f" at x86 {fault['pc']:#x} [{fault['bytes']}]"
        lines.append(f"stopped{where}: {fault['reason']}")
    for stream in ("stdout", "stderr"):
        if report[f"{stream}_hex"]:
            lines.append(f"guest {stream}: {bytes.fromhex(report[f'{stream}_hex'])!r}")
    return "\n".join(lines)
