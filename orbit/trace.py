"""Bounded history of committed guest instructions, not translated blocks."""

from collections import deque
import operator

from .elf import function_symbols
from .errors import OrbitError
from .explain import GPRS, address, guest_row, guest_text, inspect_fault, locate
from .runtime import Runtime, RIP

DEFAULT_LAST = 16
MAX_LAST = 4096


class History:
    def __init__(self, last):
        self.entries = deque(maxlen=last)
        self.failure = None

    def translated(self, runtime, block):
        pass

    def executed(self, runtime, block, steps, before):
        ins, = block.instructions  # Runtime is explicitly in single-step mode.
        # Keep dynamic history bounded. Decode listings only for retained rows.
        after = runtime.cpu.registers
        changes = {name: [before[i], after[i]] for i, name in enumerate(GPRS) if before[i] != after[i]}
        self.entries.append((ins, after[RIP], changes, steps))

    def failed(self, runtime, ip, block, exc, steps):
        raw, ins = inspect_fault(runtime, ip, self.symbols)
        self.failure = locate({"pc": ip, "instruction": ins, "bytes": raw,
                               "reason": str(exc), "orbit_steps": steps}, "pc", self.symbols)

    def rows(self, runtime):
        for ins, next_pc, changes, steps in self.entries:
            raw = runtime.image.fetch(runtime.memory, ins.ip, ins.end - ins.ip).hex()
            row = guest_row(ins, raw, self.symbols)
            row.update(next_pc=next_pc, registers=changes, orbit_steps=steps)
            yield locate(row, "next_pc", self.symbols, "next_location")


def trace(data, *, last=DEFAULT_LAST, mode="optimized", engine="python",
          max_guest_steps=100_000, max_orbit_steps=1_000_000, argv=None, stdin=b""):
    last = operator.index(last)
    if not 1 <= last <= MAX_LAST:
        raise OrbitError(f"trace history must be between 1 and {MAX_LAST} instructions")
    history = History(last)
    report = {"mode": mode, "engine": engine, "exit_code": None, "failure": None, "history": [],
              "stdout_hex": "", "stderr_hex": "", "guest_steps": 0, "orbit_steps": 0}
    runtime = None
    try:
        runtime = Runtime(data, mode, engine=engine, argv=argv, stdin=stdin,
                          observer=history, single_step=True)
        history.symbols = function_symbols(data, runtime.image)
        report["exit_code"] = runtime.run(max_guest_steps, max_orbit_steps).exit_code
    except OrbitError as exc:
        report["failure"] = history.failure or {"pc": None, "instruction": None, "bytes": "", "reason": str(exc)}
    if runtime is not None:
        report.update(guest_steps=runtime.guest_steps, orbit_steps=runtime.cpu.steps,
                      stdout_hex=runtime.stdout.hex(), stderr_hex=runtime.stderr.hex(),
                      history=list(history.rows(runtime)))
    return report


def render(report):
    rows = report["history"]
    lines = [f"{report['mode']} / {report['engine']}: last {len(rows)} of "
             f"{report['guest_steps']} committed x86 instructions (single-step)"]
    for i in rows:
        changes = ", ".join(f"{name} {old:#x} -> {new:#x}" for name, (old, new) in i["registers"].items())
        lines.append(f"  {address(i, 'ip')}  [{i['bytes']}]  {guest_text(i)}"
                     f"; next {address(i, 'next_pc', 'next_location')}"
                     + (f"; {changes}" if changes else ""))
    fault = report["failure"]
    if fault is None:
        lines.append(f"guest exit {report['exit_code']}")
    else:
        where = "" if fault["pc"] is None else f" at x86 {address(fault)} [{fault['bytes']}]"
        instruction = "" if fault["instruction"] is None else f" {guest_text(fault['instruction'])}"
        lines.append(f"stopped{where}{instruction}: {fault['reason']}")
    for stream in ("stdout", "stderr"):
        if report[f"{stream}_hex"]:
            lines.append(f"guest {stream}: {bytes.fromhex(report[f'{stream}_hex'])!r}")
    return "\n".join(lines)
