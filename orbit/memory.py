"""Bounded sparse memory, permissions, and per-guest-instruction transactions."""

from dataclasses import dataclass

from .errors import MemoryFault
from .isa import MASK64


@dataclass
class Region:
    start: int
    data: bytearray
    permissions: str
    name: str

    @property
    def end(self):
        return self.start + len(self.data)


class Memory:
    def __init__(self, limit=64 * 1024 * 1024):
        self.regions = []
        self.limit = limit
        self.mapped = 0
        self.pending = None

    def map(self, address, size, permissions, data=b"", name="memory"):
        if (address < 0 or size <= 0 or address + size > MASK64 + 1
                or len(data) > size or self.mapped + size > self.limit):
            raise MemoryFault("invalid mapping or mapped-memory limit exceeded")
        if any(address < r.end and r.start < address + size for r in self.regions):
            raise MemoryFault(f"overlapping mapping at {address:#x}")
        region = Region(address, bytearray(size), permissions, name)
        region.data[:len(data)] = data
        self.regions.append(region)
        self.regions.sort(key=lambda r: r.start)
        self.mapped += size

    def spans(self, address, size, permission):
        if address < 0 or size < 0 or address + size > MASK64 + 1:
            raise MemoryFault("address range exceeds 64-bit memory")
        spans = []
        cursor = address
        end = address + size
        while cursor < end:
            region = next((r for r in self.regions if r.start <= cursor < r.end), None)
            if region is None or (permission and permission not in region.permissions):
                raise MemoryFault(f"{permission or 'mapped'} access fault at {cursor:#x}")
            count = min(end, region.end) - cursor
            spans.append((region, cursor - region.start, count))
            cursor += count
        return spans

    def read(self, address, size, permission="r"):
        spans = self.spans(address, size, permission)
        result = bytearray()
        for region, offset, count in spans:
            result.extend(region.data[offset:offset + count])
        for start, data in self.pending or ():
            lo, hi = max(address, start), min(address + size, start + len(data))
            if lo < hi:
                result[lo - address:hi - address] = data[lo - start:hi - start]
        return bytes(result)

    def fetch(self, address, size):
        return self.read(address, size, "x")

    def _apply(self, address, data, permission):
        spans = self.spans(address, len(data), permission)
        cursor = 0
        for region, offset, count in spans:
            region.data[offset:offset + count] = data[cursor:cursor + count]
            cursor += count

    def write(self, address, data):
        data = bytes(data)
        self.spans(address, len(data), "w")  # Check the entire store first.
        if self.pending is None:
            self._apply(address, data, "w")
        else:
            self.pending.append((address, data))

    def initialize(self, address, data):
        """Loader/code-cache operation, never exposed as a guest instruction."""
        if self.pending is not None:
            raise RuntimeError("cannot initialize memory during a transaction")
        self._apply(address, data, "")

    def begin(self):
        if self.pending is not None:
            raise RuntimeError("nested memory transaction")
        self.pending = []

    def commit(self):
        if self.pending is None:
            raise RuntimeError("no memory transaction")
        for address, data in self.pending:
            self._apply(address, data, "w")
        self.pending = None

    def rollback(self):
        self.pending = None
