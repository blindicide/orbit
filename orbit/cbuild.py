"""Build a freestanding Linux x86-64 ELF with the packaged C starter kit."""

from contextlib import ExitStack
from importlib.resources import as_file, files
import os
from pathlib import Path
import platform
import shutil
import subprocess
from tempfile import TemporaryDirectory

from .errors import OrbitError


def build_c(sources, output, compiler, optimization):
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise OrbitError("orbit cc requires a Linux x86-64 host")
    executable = shutil.which(compiler)
    if executable is None:
        raise OrbitError(f"C compiler not found: {compiler}")
    sources = [path.resolve() for path in sources]
    output = output.absolute()
    for source in sources:
        if source.suffix != ".c" or not source.is_file():
            raise OrbitError(f"expected a C source file: {source}")
        if source == output.resolve() or (output.exists() and source.samefile(output)):
            raise OrbitError("C output must not overwrite a source")

    flags = (["-no-pie", "-fno-tree-vectorize"] if compiler == "gcc"
             else ["-Wl,-no-pie", "-fno-vectorize", "-fno-slp-vectorize"])
    kit = files("orbit").joinpath("c")
    with ExitStack() as resources, TemporaryDirectory(prefix=".orbit-cc-", dir=output.parent) as tmp:
        # Extract individual resources for Python 3.11 compatibility, then
        # colocate them so includes work even when the package is a zip archive.
        directory = Path(tmp)
        for name in ("orbit.h", "io.c", "start.S"):
            source = resources.enter_context(as_file(kit.joinpath(name)))
            shutil.copyfile(source, directory / name)
        elf = directory / "program"
        result = subprocess.run([
            executable, f"-O{optimization}", "-std=c11", "-march=x86-64", "-ffreestanding",
            "-fno-pie", "-static", "-nostdlib", "-fno-stack-protector",
            "-fcf-protection=none", "-fno-asynchronous-unwind-tables", "-fno-unroll-loops", "-falign-loops=1",
            "-fno-optimize-sibling-calls", "-mno-red-zone", "-mno-sse", "-mno-mmx",
            "-Wl,--build-id=none", *flags, "-I", directory, directory / "start.S",
            directory / "io.c", *sources, "-o", elf,
        ])
        if result.returncode != 0:
            raise OrbitError(f"{compiler} failed ({result.returncode})")
        os.replace(elf, output)
