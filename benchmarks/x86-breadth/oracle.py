"""Independent integer/output models for the benchmark kernels."""

import struct

MASK64 = (1 << 64) - 1
CASES = {"mix64": (1, 12288), "stream": (2, 24576), "histogram": (3, 12288),
         "indirect": (4, 8192), "matmul16": (5, 24)}


def expected(name, n):
    if name == "mix64":
        x = 0x123456789abcdef0
        for i in range(n, 0, -1):
            x = ((x ^ (x >> (i % 64))) * 0x9e3779b185ebca87 + i) & MASK64
        return struct.pack("<Q", x)
    if name == "stream":
        # Closed form for sum_i (6*i)*(2*i+7).
        s1 = n * (n - 1) // 2
        s2 = n * (n - 1) * (2 * n - 1) // 6
        return struct.pack("<Q", (12 * s2 + 42 * s1) & MASK64)
    if name == "histogram":
        state = 1
        counts = [0] * 256
        for _ in range(n):
            state = (1664525 * state + 1013904223) % (1 << 32)
            byte = state // (1 << 24)
            slot, weight = (byte ^ 85, 7) if byte >= 128 else (byte, 3)
            counts[slot] += weight
        return struct.pack("<256Q", *counts)
    if name == "indirect":
        x = 123
        for i in range(n, 0, -1):
            op = (x + i) % 4
            if op == 0:
                x = 3 * x + 7
            elif op == 1:
                x ^= x // 8
            elif op == 2:
                x = 17 * x + 1
            else:
                signed = x if x < 1 << 63 else x - (1 << 64)
                x += signed // (1 << 31)
            x &= MASK64
        return struct.pack("<Q", x)
    if name == "matmul16":
        results = []
        for row in range(n):
            for col in range(n):
                x, y = 2 * row * n - 700, 3 * col * n + 19
                # Sum polynomial (x+2*k)*(y+3*k) for k in [0,n).
                value = n * x * y + (3*x + 2*y) * n * (n-1) // 2 + n * (n-1) * (2*n-1)
                results.append(value & 0xffffffff)
        return struct.pack(f"<{n*n}I", *results)
    raise ValueError(name)
