"""Deliberately limited ELF64 Linux-style executable loader."""

from bisect import bisect_right
from dataclasses import dataclass
import heapq
import struct

from .errors import OrbitError

MAX_SYMBOL_SECTIONS = 4096
MAX_SYMBOL_ENTRIES = 32768
MAX_SYMBOL_NAME = 256


class FunctionSymbols:
    def __init__(self, functions):
        # Build a nonoverlapping index: most recent containing start wins;
        # aliases prefer the shorter range and then the lexicographic name.
        self.starts, self.owners = [], []
        ordered = sorted(functions)
        bounds = sorted({p for start, end, _ in ordered for p in (start, end)})
        active, i = [], 0
        for pc in bounds:
            while i < len(ordered) and ordered[i][0] == pc:
                start, end, name = ordered[i]
                heapq.heappush(active, (-start, end, name))
                i += 1
            while active and active[0][1] <= pc:
                heapq.heappop(active)
            owner = (active[0][2], -active[0][0]) if active else None
            if not self.owners or owner != self.owners[-1]:
                self.starts.append(pc)
                self.owners.append(owner)

    def locate(self, pc):
        i = bisect_right(self.starts, pc) - 1
        if i >= 0 and self.owners[i] is not None:
            name, start = self.owners[i]
            return f"{name}+{pc - start:#x}"
        return None


def function_symbols(data, image):
    """Best effort on an already loaded ELF; sections never affect execution."""
    shoff, = struct.unpack_from("<Q", data, 40)
    entsize, count = struct.unpack_from("<HH", data, 58)
    if shoff < 64 or entsize != 64 or not 0 < count <= MAX_SYMBOL_SECTIONS or shoff + 64 * count > len(data):
        return FunctionSymbols(())
    sections = [struct.unpack_from("<IIQQQQIIQQ", data, shoff + 64 * i) for i in range(count)]
    functions, remaining = set(), MAX_SYMBOL_ENTRIES
    for _, kind, _, _, offset, size, link, _, _, width in sections:
        if kind not in (2, 11) or width != 24 or size % 24 or size // 24 > remaining:
            continue  # SHT_SYMTAB or SHT_DYNSYM only.
        if offset + size > len(data) or not 0 < link < count:
            continue
        _, strkind, _, _, stroff, strsize, *_ = sections[link]
        if strkind != 3 or stroff + strsize > len(data):
            continue
        remaining -= size // 24
        for pos in range(offset, offset + size, 24):
            name, info, _, index, start, length = struct.unpack_from("<IBBHQQ", data, pos)
            if info & 15 != 2 or not 0 < index < min(count, 0xff00) or not 0 < name < strsize:
                continue  # Defined STT_FUNC only.
            end = start + max(length, 1)  # A zero-size symbol names only its entry.
            _, _, flags, address, _, secsize, *_ = sections[index]
            if flags & 6 != 6 or not address <= start < end <= address + secsize:
                continue  # SHF_ALLOC | SHF_EXECINSTR; check mapped permissions too.
            if not any(lo <= start < end <= hi for lo, hi in image.executable_ranges):
                continue
            first = stroff + name
            last = data.find(b"\0", first, min(stroff + strsize, first + MAX_SYMBOL_NAME + 1))
            if last > first:
                label = data[first:last].decode("utf-8", errors="replace")
                if label.isprintable():
                    functions.add((start, end, label))
    return FunctionSymbols(functions)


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
