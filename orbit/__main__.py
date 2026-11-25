import argparse
import json
import os
from pathlib import Path
import sys

from .benchmark import STATS_PREFIX, benchmark
from .cpu import ENGINES
from .errors import OrbitError
from .native import CODE_LIMIT, SOURCE_LIMIT, assemble, disassemble, run_native
from .runtime import DEFAULT_LINK_BLOCKS, INPUT_LIMIT, MODES, run_binary


def guest_options(parser, *, links=True):
    parser.add_argument("elf", type=Path)
    parser.add_argument("--max-guest-steps", type=int, default=100_000)
    parser.add_argument("--max-orbit-steps", type=int, default=1_000_000)
    parser.add_argument("--mode", choices=MODES, default="optimized")
    parser.add_argument("--engine", choices=ENGINES, default="python")
    if links:
        parser.add_argument("--link-blocks", action=argparse.BooleanOptionalAction, default=DEFAULT_LINK_BLOCKS,
                            help="reuse cached successor links in optimized mode")
    parser.add_argument("--arg", action="append", default=[], help="append a guest argument (repeatable)")
    parser.add_argument("--argv0", help="set guest argv[0] (default with --arg: ELF path)")
    parser.add_argument("--stdin", action="store_true", help="buffer host stdin to EOF (at most 1 MiB)")


def main(argv=None):
    parser = argparse.ArgumentParser(description="ORBIT interpreter and x86-64 subset translator")
    commands = parser.add_subparsers(dest="command", required=True)
    cc = commands.add_parser("cc", help="build a static x86-64 ELF with the freestanding C starter kit")
    cc.add_argument("sources", type=Path, nargs="+", metavar="C_SOURCE")
    cc.add_argument("-o", "--output", type=Path, required=True)
    cc.add_argument("--compiler", choices=("gcc", "clang"), default="gcc")
    cc.add_argument("-O", choices=("1", "2"), default="2", help="optimization level (default: 2)")
    run = commands.add_parser("run", help="translate and run a supported static x86-64 ELF")
    guest_options(run)
    run.add_argument("--stats-json", action="store_true", help="append a machine-readable report to stderr")
    inspect = commands.add_parser("explain", help="report guest instructions and executed ORBIT blocks")
    guest_options(inspect)
    inspect.add_argument("--json", action="store_true", help="emit a machine-readable report")
    inspect.add_argument("--predict-branches", action="store_true",
                         help="score static and two-bit guest branch predictions without steering execution")
    history = commands.add_parser("trace", help="show the last committed x86 instructions and any fault")
    guest_options(history, links=False)
    history.add_argument("--last", type=int, metavar="N", help="number of instructions to retain (default: 16)")
    history.add_argument("--json", action="store_true", help="emit a machine-readable trace")
    bench = commands.add_parser("bench", help="measure repeated fresh-process, cold-cache runs")
    bench.add_argument("elf", type=Path)
    bench.add_argument("--runs", type=int, default=5)
    bench.add_argument("--warmup", type=int, default=1)
    bench.add_argument("--timeout", type=float, default=10)
    bench.add_argument("--native", action="store_true",
                       help="also execute this trusted ELF directly on the host; NOT sandboxed")
    bench.add_argument("--json", action="store_true")
    bench.add_argument("--mode", choices=MODES, default="optimized")
    asm = commands.add_parser("asm", help="assemble a flat native ORBIT image")
    asm.add_argument("source", type=Path)
    asm.add_argument("-o", "--output", type=Path, required=True)
    disasm = commands.add_parser("disasm", help="disassemble a flat native ORBIT image")
    disasm.add_argument("image", type=Path)
    native = commands.add_parser("native", help="run a flat native ORBIT image until TRAP")
    native.add_argument("image", type=Path)
    native.add_argument("--max-orbit-steps", type=int, default=1_000_000)
    native.add_argument("--engine", choices=ENGINES, default="python")
    for tool in (asm, disasm, native):
        tool.add_argument("--ext", choices=("sxs",), help="enable ORBIT-SXS (SHA eXtension set)")
    args = parser.parse_args(argv)
    try:
        if args.command == "cc":
            from .cbuild import build_c

            build_c(args.sources, args.output, args.compiler, args.O)
            return 0
        if args.command == "asm":
            with args.source.open("rb") as stream:
                source = stream.read(SOURCE_LIMIT + 1)
            if len(source) > SOURCE_LIMIT:
                raise OrbitError("assembly source size limit exceeded")
            if args.source.resolve() == args.output.resolve() or (
                args.output.exists() and args.source.samefile(args.output)
            ):
                raise OrbitError("assembly output must not overwrite the source")
            args.output.write_bytes(assemble(source.decode("utf-8"), sxs=args.ext == "sxs"))
            return 0
        if args.command in ("disasm", "native"):
            with args.image.open("rb") as stream:
                image = stream.read(CODE_LIMIT + 1)
            if args.command == "disasm":
                print(disassemble(image, sxs=args.ext == "sxs"), end="")
            else:
                print(json.dumps(run_native(image, args.max_orbit_steps, engine=args.engine,
                                            sxs=args.ext == "sxs"), sort_keys=True))
            return 0
        if args.command in ("run", "explain", "trace"):
            if args.elf.stat().st_size > 64 * 1024 * 1024:
                raise OrbitError("ELF file size limit exceeded")
            if args.max_guest_steps < 1 or args.max_orbit_steps < 1:
                raise OrbitError("instruction budgets must be positive")
            argv = None
            if args.arg or args.argv0 is not None:
                argv = [os.fsencode(args.elf if args.argv0 is None else args.argv0), *map(os.fsencode, args.arg)]
            stdin = sys.stdin.buffer.read(INPUT_LIMIT + 1) if args.stdin else b""
            options = dict(max_guest_steps=args.max_guest_steps, max_orbit_steps=args.max_orbit_steps,
                           mode=args.mode, engine=args.engine, argv=argv, stdin=stdin)
            data = args.elf.read_bytes()
            if args.command == "trace":
                from .trace import DEFAULT_LAST, trace, render

                report = trace(data, last=DEFAULT_LAST if args.last is None else args.last, **options)
                print(json.dumps(report) if args.json else render(report))
                return 2 if report["failure"] is not None else report["exit_code"]
            options["link_blocks"] = args.link_blocks
            if args.command == "explain":
                from .explain import explain, render

                report = explain(data, predict_branches=args.predict_branches, **options)
                print(json.dumps(report) if args.json else render(report))
                return 2 if report["failure"] is not None else report["exit_code"]
            result = run_binary(data, **options)
            sys.stdout.buffer.write(result.stdout)
            sys.stderr.buffer.write(result.stderr)
            if args.stats_json:
                # Always one explicit separator, even when guest stderr lacks a newline.
                sys.stderr.buffer.write(b"\n" + STATS_PREFIX.encode()
                                        + json.dumps(result.stats(), sort_keys=True).encode() + b"\n")
            return result.exit_code
        if args.timeout <= 0:
            raise OrbitError("timeout must be positive")
        report = benchmark(args.elf, args.runs, args.warmup, args.native, args.timeout, args.mode)
        if args.json:
            print(json.dumps(report, indent=2, sort_keys=True))
        else:
            ms = lambda ns: ns / 1_000_000
            print(f"{report['runs']} runs; {args.mode}; cold translation cache; fresh process per run")
            print(f"ORBIT process wall median: {ms(report['orbit_process_wall']['median_ns']):.3f} ms")
            for name, values in report["pipeline"].items():
                print(f"  {name.removesuffix('_ns'):12s} median: {ms(values['median_ns']):.3f} ms")
            sample = report["samples"][0]
            print(f"x86 instructions: {sample['guest_instructions']}; ORBIT instructions: {sample['orbit_instructions']}")
            print(f"translations: {sample['translations']}; cache hits: {sample['cache_hits']}; emitted bytes: {sample['code_bytes']}")
            print(f"block dispatches: {sample['dispatches']}; flag evaluations: {sample['flag_evaluations']}")
            print(f"Dynamic instruction expansion: {sample['dynamic_instruction_expansion']:.2f}x; cached code byte expansion: {sample['code_byte_expansion']:.2f}x")
            if args.native:
                print(f"Native process wall median: {ms(report['native_process_wall']['median_ns']):.3f} ms")
                print(f"Process wall ratio: {report['process_wall_ratio']:.2f}x (includes Python startup)")
            print("Tiny programs are startup-dominated. Phase medians need not sum to the total median.")
        return 0
    except (OrbitError, OSError, UnicodeError) as exc:
        print(f"orbit: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
