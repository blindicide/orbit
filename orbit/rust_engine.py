"""Optional Rust execution loop; Python remains the transaction owner."""

import ctypes as C
from functools import lru_cache
import operator
import os
from pathlib import Path
import sys
import weakref

from .cpu import CPU, Trap
from .errors import ArithmeticFault, DecodeError, ExecutionLimit, MemoryFault, OrbitError
from .isa import MASK64

_REGISTERS = C.c_uint64 * 32


class _Region(C.Structure):
    _fields_ = [("start", C.c_uint64), ("size", C.c_size_t),
                ("data", C.c_void_p), ("permissions", C.c_uint8)]


class _Pending(C.Structure):
    _fields_ = [("start", C.c_uint64), ("size", C.c_size_t), ("data", C.c_char_p)]


class _Store(C.Structure):
    _fields_ = [("start", C.c_uint64), ("size", C.c_size_t), ("data", C.c_uint8 * 8)]


class _State(C.Structure):
    _fields_ = [("registers", _REGISTERS), ("pc", C.c_uint64),
                ("steps", C.c_uint64), ("detail", C.c_uint64),
                ("stores", C.POINTER(_Store)), ("store_count", C.c_size_t)]


_NO_PENDING = (_Pending * 0)()
_FAULTS = {
    2: (DecodeError, "unaligned ORBIT pc {:#x}"),
    3: (DecodeError, "reserved ORBIT header bits are nonzero"),
    4: (DecodeError, "unknown ORBIT opcode"),
    5: (DecodeError, "invalid ORBIT instruction length"),
    6: (DecodeError, "unused ORBIT register field is nonzero"),
    7: (DecodeError, "noncanonical ORBIT control width"),
    8: (DecodeError, "reserved indexed payload bits are nonzero"),
    9: (DecodeError, "unaligned ORBIT branch target"),
    10: (ArithmeticFault, "ORBIT division by zero"),
    11: (ArithmeticFault, "ORBIT signed division overflow"),
    12: (MemoryFault, "address range exceeds 64-bit memory"),
    13: (MemoryFault, "r access fault at {:#x}"),
    14: (MemoryFault, "w access fault at {:#x}"),
    15: (MemoryFault, "x access fault at {:#x}"),
    16: (DecodeError, "noncanonical ORBIT-SXS width"),
}


@lru_cache(maxsize=None)
def _library(path):
    try:
        # Do not release the GIL while Rust is using Python-owned buffers.
        lib = C.PyDLL(path)
        lib.orbit_loop_abi.argtypes = []
        lib.orbit_loop_abi.restype = C.c_uint32
        if lib.orbit_loop_abi() != 1:
            raise OrbitError(f"incompatible Rust execution library ABI: {path}")
        lib.orbit_loop_new.argtypes = []
        lib.orbit_loop_new.restype = C.c_void_p
        lib.orbit_loop_free.argtypes = [C.c_void_p]
        lib.orbit_loop_free.restype = None
        lib.orbit_loop_run.argtypes = [C.POINTER(_State), C.POINTER(_Region), C.c_size_t,
                                      C.POINTER(_Pending), C.c_size_t, C.c_uint8,
                                      C.c_void_p, C.c_uint64]
        lib.orbit_loop_run.restype = C.c_uint32
        run_sxs = getattr(lib, "orbit_loop_run_sxs", None)
        if run_sxs is not None:
            run_sxs.argtypes = lib.orbit_loop_run.argtypes
            run_sxs.restype = lib.orbit_loop_run.restype
    except (OSError, AttributeError) as exc:
        raise OrbitError(f"cannot load Rust execution library {path}: {exc}") from exc
    return lib


class RustCPU(CPU):
    """CPU-compatible state; one synchronous FFI call per normal run fragment.

    Like the reference runtime, a CPU and its Memory have a single owner. Region
    layout changes only through Memory.map; map buffers are fixed-size, and may
    be updated in place by loading, code emission, and transaction commits.
    """

    def __init__(self, memory, pc=0, *, sxs=False):
        super().__init__(memory, pc, sxs=sxs)
        path = os.environ.get("ORBIT_RUST_LIB")
        if not path:
            raise OrbitError("Rust engine requires ORBIT_RUST_LIB pointing to a built ORBIT library")
        if sys.implementation.name != "cpython" or not getattr(sys, "_is_gil_enabled", lambda: True)():
            raise OrbitError("Rust engine requires CPython with the GIL enabled")
        lib = _library(str(Path(path).resolve()))
        self._run = getattr(lib, "orbit_loop_run_sxs", None) if sxs else lib.orbit_loop_run
        if self._run is None:
            raise OrbitError("Rust execution library does not support ORBIT-SXS; rebuild it or use Python")
        self._journal = lib.orbit_loop_new()
        self._finalizer = weakref.finalize(self, lib.orbit_loop_free, self._journal)
        self._mapped = -1
        self._state = _State()

    def _run_chunk(self, budget):
        if not 0 <= self.pc <= MASK64:
            if self.pc & 3:
                raise DecodeError(f"unaligned ORBIT pc {self.pc:#x}")
            raise MemoryFault("address range exceeds 64-bit memory")
        memory = self.memory
        if self._mapped != memory.mapped:
            regions = (_Region * len(memory.regions))()
            buffers = []
            for i, region in enumerate(memory.regions):
                view = (C.c_uint8 * len(region.data)).from_buffer(region.data)
                buffers.append(view)
                permissions = sum(1 << i for i, flag in enumerate("rwx") if flag in region.permissions)
                regions[i] = _Region(region.start, len(view), C.addressof(view), permissions)
            self._regions, self._buffers = regions, buffers  # Pin the borrowed data.
            self._mapped = memory.mapped
        pending = memory.pending
        initial = _NO_PENDING
        if pending:
            initial = (_Pending * len(pending))(*(_Pending(addr, len(data), data) for addr, data in pending))
        state = self._state
        state.registers[:] = self.registers
        state.pc = self.pc
        stop = self._run(C.byref(state), self._regions, len(self._regions), initial, len(initial),
                         pending is not None, self._journal, budget)
        self.registers[:] = state.registers[:]
        self.pc = state.pc
        self.steps += state.steps
        if state.store_count:
            for i in range(state.store_count):
                write = state.stores[i]
                pending.append((write.start, bytes(write.data[:write.size])))
        if stop == 0:
            return None
        if stop == 1:
            return Trap(state.detail, self.pc)
        if stop in _FAULTS:
            kind, message = _FAULTS[stop]
            raise kind(message.format(state.detail))
        raise OrbitError(f"unknown Rust execution status {stop}")

    def step(self):
        return self._run_chunk(1)

    def run(self, max_steps=1_000_000):
        remaining = operator.index(max_steps)
        while remaining > 0:
            budget = min(remaining, MASK64)
            event = self._run_chunk(budget)
            if event is not None:
                return event
            remaining -= budget
        raise ExecutionLimit("ORBIT instruction budget exhausted")
