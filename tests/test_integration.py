from pathlib import Path
import platform
import random
import shutil
import subprocess
import tempfile
import unittest

from orbit.benchmark import benchmark
from orbit.runtime import MODES, Runtime, run_binary
from orbit.x86 import Address

ROOT = Path(__file__).resolve().parents[1]
NATIVE = platform.system() == "Linux" and platform.machine() in ("x86_64", "AMD64")
WEIGHTED_FLAGS = ("-O1", "-mtune=silvermont", "-fno-unroll-loops", "-ffreestanding",
                  "-fno-pie", "-nostdlib", "-static", "-fno-stack-protector", "-fcf-protection=none",
                  "-fno-asynchronous-unwind-tables", "-Wl,--build-id=none")


@unittest.skipUnless(NATIVE and shutil.which("gcc"), "requires Linux x86-64 and GCC")
class NativeDifferentialTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        approved = Path("/tmp/opencode")
        cls.temp = tempfile.TemporaryDirectory(prefix="orbit-test-", dir=approved if approved.exists() else None)
        cls.directory = Path(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def build(self, name, source=None, existing=None):
        path = self.directory / name
        if source is not None:
            assembly = path.with_suffix(".S")
            assembly.write_text(source + '\n.section .note.GNU-stack,"",@progbits\n')
        else:
            assembly = existing
        subprocess.run([
            "gcc", "-O2", "-nostdlib", "-static", "-no-pie", "-fno-stack-protector",
            "-fcf-protection=none", "-fno-asynchronous-unwind-tables",
            "-Wl,--build-id=none", str(assembly), "-o", str(path),
        ], check=True, capture_output=True, timeout=10)
        return path

    def compare(self, path):
        native = subprocess.run([str(path)], capture_output=True, check=False, timeout=5)
        for mode in MODES:
            with self.subTest(mode=mode):
                translated = run_binary(path.read_bytes(), mode=mode)
                self.assertEqual((translated.exit_code, translated.stdout, translated.stderr),
                                 (native.returncode, native.stdout, native.stderr))
        return translated

    def test_existing_gcc_assembly_and_c_examples(self):
        for extension in ("S", "c"):
            with self.subTest(extension=extension):
                path = self.build(f"sum-{extension}", existing=ROOT / "examples" / f"sum.{extension}")
                result = self.compare(path)
                self.assertEqual(result.exit_code, 0)
                self.assertGreater(result.guest_instructions, result.translations)
                if extension == "S":
                    self.assertEqual(result.stdout, b"ORBIT: sum(1..100) = 5050\n")

    def test_flag_heavy_example(self):
        path = self.build("flag-heavy", existing=ROOT / "examples" / "flags.S")
        result = self.compare(path)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.stdout, bytes((1, 0, 0, 1, 0, 1, 0, 1, 1, 0, 1, 0, 0, 1, 0, 1)))

    def test_multiplication_c_example_executes_supported_imul(self):
        path = self.build("multiply", existing=ROOT / "examples" / "multiply.c")
        result = self.compare(path)
        self.assertEqual((result.exit_code, result.stdout), (0, b"ORBIT: weighted sum = 15150\n"))
        runtime = Runtime(path.read_bytes())
        runtime.run()
        products = [i for block in runtime.cache.values() for i in block.instructions if i.name == "imul"]
        self.assertTrue(products, "the compiler optimized away the multiplication")
        self.assertTrue(all(i.width == 32 for i in products))

    def test_wide_multiplication_example(self):
        path = self.build("multiply64", existing=ROOT / "examples" / "multiply64.S")
        result = self.compare(path)
        self.assertEqual((result.exit_code, result.stdout), (0, b"ORBIT: 64-bit weighted sum = 1954350\n"))

    def test_bit_packing_example(self):
        path = self.build("bitpack", existing=ROOT / "examples" / "bitpack.S")
        result = self.compare(path)
        self.assertEqual((result.exit_code, result.stdout), (0, b"ORBIT: bit packing and signed extraction OK\n"))

    def test_weighted16_compiler_matrix(self):
        for compiler in ("gcc", "clang"):
            if not shutil.which(compiler):
                continue
            with self.subTest(compiler=compiler):
                path = self.directory / f"weighted16-{compiler}"
                subprocess.run([compiler, *WEIGHTED_FLAGS, str(ROOT / "examples/weighted16.c"), "-o", str(path)],
                               check=True, capture_output=True, timeout=10)
                result = self.compare(path)
                self.assertEqual((result.exit_code, result.stdout, result.stderr), (0, b"\x4b\x07\0\0", b""))
                runtime = Runtime(path.read_bytes())
                runtime.run()
                instructions = [i for block in runtime.cache.values() for i in block.instructions]
                self.assertTrue(any(i.name == "movsx" and i.source_width == 16 for i in instructions))
                self.assertTrue(any(i.name == "imul" and isinstance(i.source, Address) for i in instructions))
                self.assertTrue(any(i.name == "cmovcc" for i in instructions))

    def test_cmov_and_memory_imul_match_hardware(self):
        path = self.build("v1-guest-forms", """
.text
.global _start
_start:
    movabs $0xdeadbeef80000001, %rax
    movabs $0xfeedface76543210, %r8
    cmp $0, %eax
    cmovz %r8d, %eax
    mov %rax, output(%rip)
    cmovs %r8, %rax
    mov %rax, output+8(%rip)
    movswq value(%rip), %r8
    movzwl %r8w, %ecx
    mov %r8, output+16(%rip)
    mov %rcx, output+24(%rip)
    movabs $0x8000000000000000, %r8
    imulq factor(%rip), %r8
    seto output+40(%rip)
    setb output+41(%rip)
    mov %r8, output+32(%rip)
    mov $1, %eax
    mov $1, %edi
    lea output(%rip), %rsi
    mov $42, %edx
    syscall
    mov $60, %eax
    xor %edi, %edi
    syscall
.data
factor: .quad -1
value: .word 0x8001
output: .skip 42
""")
        result = self.compare(path)
        words = (0x80000001, 0xfeedface76543210, 0xffffffffffff8001, 0x8001, 1 << 63)
        self.assertEqual(result.stdout, b"".join(w.to_bytes(8, "little") for w in words) + b"\x01\x01")

    def test_shifts_native_results_and_defined_flags(self):
        fragments = []
        size = 0
        for name in ("shl", "shr", "sar"):
            for width, dest in ((32, "%r8d"), (64, "%r8")):
                counts = (0, 1, 2, width - 1, width, width + 1, 128, 255)
                operations = [(1, f"{name} {dest}")]
                operations += [(c, f"{name} ${c}, {dest}") for c in counts]
                operations += [(c, f"{name} %cl, {dest}") for c in counts]
                for count, operation in operations:
                    masked = count & (width - 1)
                    # Zero count preserves AF/OF too; nonzero AF and multi-bit OF are undefined.
                    flags_mask = 0x8d5 if masked == 0 else 0x8c5 if masked == 1 else 0xc5
                    for value in (0, 0xfeedface80000001, 0x8000000000000000, 0xffffffffffffffff):
                        fragments += [f"movabs ${value}, %r8", f"mov $0x123456{count:02x}, %ecx",
                                      "mov $0x80000000, %edx", "sub $1, %edx", operation,
                                      f"mov %r8, output+{size}(%rip)", "mov $0, %r8d", "mov $0, %ecx",
                                      "setb %r10b", f"mov %r10b, output+{size + 16}(%rip)",
                                      "mov $1, %eax", "mov $1, %edi", "lea output(%rip), %rsi",
                                      "mov $0, %edx", "syscall", f"and ${flags_mask}, %r11",
                                      f"mov %r11, output+{size + 8}(%rip)"]
                        size += 17
        body = "\n".join(fragments)
        path = self.build("shift-flags", f"""
.text
.global _start
_start:
{body}
    mov $1, %eax
    mov $1, %edi
    lea output(%rip), %rsi
    mov ${size}, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
.data
output: .skip {size}
""")
        self.assertEqual(len(self.compare(path).stdout), size)

    def test_scalar_extensions_preserve_native_flags_and_results(self):
        operations = (("movsbl %ah, %eax", "%rax"), ("movzbl %ah, %esi", "%rsi"),
                      ("movsbq %bl, %rax", "%rax"), ("movzbq %r8b, %r9", "%r9"),
                      ("movsbl %r8b, %r9d", "%r9"), ("movslq %eax, %rax", "%rax"),
                      ("movslq %ebx, %r9", "%r9"), ("movsbq byte(%rip), %r9", "%r9"),
                      ("movzbl byte(%rip), %edi", "%rdi"), ("movslq word(%rip), %r8", "%r8"))
        conditions = ("o", "no", "b", "ae", "e", "ne", "be", "a", "s", "ns", "p", "np", "l", "ge", "le", "g")
        fragments = []
        for number, (operation, result) in enumerate(operations):
            offset = number * 24
            fragments += ["movabs $0x12345678800080ff, %rax", "movabs $0xabcdef0180000080, %rbx",
                          "movabs $0xfedcba98765432ff, %r8", "cmp $0x80000000, %eax", operation,
                          f"mov {result}, output+{offset}(%rip)"]
            fragments += [f"set{cc} output+{offset + 8 + n}(%rip)" for n, cc in enumerate(conditions)]
        size = len(operations) * 24
        body = "\n".join(fragments)
        path = self.build("extensions", f"""
.text
.global _start
_start:
{body}
    mov $1, %eax
    mov $1, %edi
    lea output(%rip), %rsi
    mov ${size}, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
.data
byte: .byte 0x80
word: .long 0x80000000
output: .skip {size}
""")
        self.assertEqual(len(self.compare(path).stdout), size)

    def test_imul_native_results_defined_flags_and_syscall_r11(self):
        rng = random.Random(0x1a021)
        cases = [(0, 0), (0x7fffffff, 1), (0x7fffffff, 2), (0x80000000, 1),
                 (0x80000000, 0xffffffff), (0xffffffff, 0xffffffff), (0x10000, 0x10000)]
        cases += [(rng.getrandbits(64), rng.getrandbits(64)) for _ in range(20)]
        cases = [(left, right, "imul %ebx, %eax", "%rax") for left, right in cases]
        high, mask = 1 << 63, (1 << 64) - 1
        cases += [(left, right, "imul %rbx, %rax", "%rax") for left, right in
                  ((0, mask), (high - 1, 1), (high - 1, 2), (high, 1), (high, mask), (mask, mask),
                   (1 << 32, 1 << 32), (1 << 62, mask - 1))]
        cases += [(rng.getrandbits(64), rng.getrandbits(64), "imul %rbx, %rax", "%rax") for _ in range(20)]
        cases += [(0xdeadbeefcafebabe, right, operation, result)
                  for operation, result in (("imul $-128, %ebx, %eax", "%rax"),
                                            ("imul $2147483647, %ebx, %eax", "%rax"),
                                            ("imul $-1, %rbx, %r9", "%r9"),
                                            ("imul $-2147483648, %rbx, %rbx", "%rbx"))
                  for right in (0, 1, mask, high, high - 1, 1 << 32, 0xffffffff, 0x80000000)]
        fragments = []
        for number, (left, right, operation, result) in enumerate(cases):
            offset = number * 20
            # Observe only defined CF/OF. Native IMUL's other status flags are undefined.
            fragments += [f"movabs ${left}, %rax", f"movabs ${right}, %rbx", operation,
                          f"mov {result}, output+{offset}(%rip)",
                          "mov $0, %eax", "mov $0, %ebx", "mov $0, %r9d"]
            fragments += [f"set{cc} output+{offset + 8 + n}(%rip)" for n, cc in enumerate(("o", "no", "b", "ae"))]
            fragments += ["mov $1, %eax", "mov $1, %edi", "lea output(%rip), %rsi",
                          "mov $0, %edx", "syscall", "and $0x801, %r11",
                          f"mov %r11, output+{offset + 12}(%rip)"]
        size = len(cases) * 20
        body = "\n".join(fragments)
        path = self.build("imul-flags", f"""
.text
.global _start
_start:
{body}
    mov $1, %eax
    mov $1, %edi
    lea output(%rip), %rsi
    mov ${size}, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
.data
output: .skip {size}
""")
        self.assertEqual(len(self.compare(path).stdout), size)

    def test_memory_addressing_call_return_and_stack(self):
        path = self.build("memory", """
.text
.global _start
_start:
    mov $values, %r12
    mov $3, %r13
    mov $0x12345678, %eax
    mov %rax, 8(%r12,%r13,8)
    xor %eax, %eax
    mov 8(%r12,%r13,8), %eax
    push %rax
    call check
    pop %rbx
    cmp $0x12345678, %ebx
    jne failure
    xor %edi, %edi
    mov $60, %eax
    syscall
check:
    mov 8(%rsp), %rdx
    cmp $0x12345678, %edx
    jne failure
    ret
failure:
    mov $1, %edi
    mov $60, %eax
    syscall
.data
values: .skip 64
""")
        self.assertEqual(self.compare(path).exit_code, 0)

    def test_native_arithmetic_flags_and_partial_registers(self):
        cases = [
            (0xffffffffffffffff, 1, "add %rbx, %rax"),
            (0x7fffffffffffffff, 1, "add %rbx, %rax"),
            (0, 1, "sub %rbx, %rax"),
            (0x8000000000000000, 1, "cmp %rbx, %rax"),
            (0xffffffff, 1, "add %ebx, %eax"),
            (0x1122334455667788, 0xfedcba9876543210, "xor %rbx, %rax"),
            (0x1122334455667788, 0xfedcba9876543210, "and %ebx, %eax"),
            (0x1122334455667788, 0xfedcba9876543210, "or %ebx, %eax"),
            (0x1122334455667788, 0x11, "add %bl, %ah"),
            (0x1122334455667788, 0xf0, "test %bl, %al"),
        ]
        conditions = ("o", "no", "b", "ae", "e", "ne", "be", "a", "s", "ns", "p", "np", "l", "ge", "le", "g")
        for number, (left, right, operation) in enumerate(cases):
            with self.subTest(operation=operation, left=left):
                setters = "\n".join(f"set{cc} flags+{i}(%rip)" for i, cc in enumerate(conditions))
                path = self.build(f"flags-{number}", f"""
.text
.global _start
_start:
    movabs ${left}, %rax
    movabs ${right}, %rbx
    {operation}
    mov %rax, result(%rip)
    {setters}
    mov $1, %eax
    mov $1, %edi
    lea result(%rip), %rsi
    mov $24, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
.data
result: .quad 0
flags: .skip 16
""")
                self.compare(path)

    def test_syscall_clobbers_and_flag_materialization(self):
        path = self.build("syscall-state", """
.text
.global _start
_start:
    xor %eax, %eax
    sub $1, %eax
    mov $1, %eax
    mov $1, %edi
    xor %edx, %edx
    cmp $0x80000000, %edx
    syscall
after:
    mov %rcx, result(%rip)
    and $0x8d5, %r11
    mov %r11, result+8(%rip)
    mov $1, %eax
    mov $1, %edi
    lea result(%rip), %rsi
    mov $16, %edx
    syscall
    xor %edi, %edi
    mov $60, %eax
    syscall
.data
result: .skip 16
""")
        self.compare(path)

    def test_repeated_benchmark_and_native_reference(self):
        path = self.build("benchmark", ".text\n.global _start\n_start:\nmov $60, %eax\nmov $7, %edi\nsyscall\n")
        result = benchmark(path, runs=2, warmup=0, native=True)
        self.assertEqual(len(result["samples"]), 2)
        self.assertEqual(len(result["native_samples_ns"]), 2)
        self.assertEqual(result["samples"][0]["exit_code"], 7)
        self.assertGreater(result["orbit_process_wall"]["median_ns"], 0)
        self.assertGreater(result["pipeline"]["total_ns"]["median_ns"], 0)
        self.assertEqual(len(result["workload"]["sha256"]), 64)
        self.assertEqual(len(result["implementation_sha256"]), 64)
