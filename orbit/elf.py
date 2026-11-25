"""Deliberately limited ELF64 Linux-style executable loader."""

from dataclasses import dataclass
import struct

from .errors import OrbitError


@dataclass(frozen=True)
class Image:
    entry: int
    executable_ranges: tuple

    def fetch(self, memory, address, size):
        # Native cache and stack are not valid x86 instruction sources.
        cursor = address
        end = address + size
        while cursor < end:
            region = next(((lo, hi) for lo, hi in self.executable_ranges
                           if lo <= cursor < hi), None)
            if region is None:
                raise OrbitError(f"x86 instruction fetch outside executable image at {cursor:#x}")
            cursor = min(end, region[1])
        return memory.fetch(address, size)


def load_elf(data, memory):
    if len(data) < 64:
        raise OrbitError("truncated ELF header")
    ident, kind, machine, version, entry, phoff, _, _, ehsize, phsize, phnum, _, _, _ = (
        struct.unpack_from("<16sHHIQQQIHHHHHH", data)
    )
    if ident[:7] != b"\x7fELF\x02\x01\x01" or kind != 2 or machine != 62 or version != 1:
        raise OrbitError("requires a little-endian x86-64 ET_EXEC ELF (no PIE)")
    if ehsize != 64 or phsize != 56 or not 0 < phnum <= 128:
        raise OrbitError("unsupported ELF header sizes or program-header count")
    if phoff < 64 or phoff + phsize * phnum > len(data):
        raise OrbitError("truncated ELF program headers")
    headers = [struct.unpack_from("<IIQQQQQQ", data, phoff + i * phsize)
               for i in range(phnum)]
    if any(h[0] in (2, 3, 7) for h in headers):
        raise OrbitError("dynamic linking, interpreters, and ELF TLS are not supported")
    executable = []
    for ptype, flags, offset, address, _, filesz, memsz, alignment in headers:
        if ptype != 1:
            continue
        if filesz > memsz or offset + filesz > len(data):
            raise OrbitError("invalid ELF load segment extent")
        if alignment not in (0, 1):
            if alignment & (alignment - 1) or (address - offset) % alignment:
                raise OrbitError("invalid ELF load segment alignment")
        if flags & 1 and flags & 2:
            raise OrbitError("writable executable segments/self-modifying code are unsupported")
        if memsz:
            permissions = ("r" if flags & 4 else "") + ("w" if flags & 2 else "") + ("x" if flags & 1 else "")
            memory.map(address, memsz, permissions, data[offset:offset + filesz], "x86 ELF")
            if flags & 1:
                executable.append((address, address + memsz))
    image = Image(entry, tuple(executable))
    image.fetch(memory, entry, 1)
    return image
