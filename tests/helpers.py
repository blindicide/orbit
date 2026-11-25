import struct

TEXT = 0x400000
DATA = 0x600000


def elf(code, data=b"", bss=0):
    """Small independent ELF fixture; no compiler or host x86 execution needed."""
    count = 2 if data or bss else 1
    ident = b"\x7fELF\x02\x01\x01" + bytes(9)
    header = struct.pack("<16sHHIQQQIHHHHHH", ident, 2, 62, 1, TEXT, 64,
                         0, 0, 64, 56, count, 0, 0, 0)
    program = struct.pack("<IIQQQQQQ", 1, 5, 0x1000, TEXT, TEXT, len(code), len(code), 0x1000)
    if count == 2:
        program += struct.pack("<IIQQQQQQ", 1, 6, 0x2000, DATA, DATA,
                               len(data), len(data) + bss, 0x1000)
    result = (header + program).ljust(0x1000, b"\0") + code
    return result.ljust(0x2000, b"\0") + data if count == 2 else result


def exit_code(value=0):
    return b"\xb8\x3c\0\0\0\xbf" + struct.pack("<I", value) + b"\x0f\x05"
