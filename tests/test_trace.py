from itertools import product
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

from orbit.errors import OrbitError
from orbit.explain import explain
from orbit.runtime import MODES, run_binary
from orbit.trace import MAX_LAST, render, trace
from tests.helpers import TEXT, elf, exit_code
from tests.test_v11 import ENGINES, ROOT


def with_symbols(code, symbols):
    image = bytearray(elf(code))
    shoff = len(image)
    text = (0, 1, 6, TEXT, 0x1000, len(code), 0, 0, 1, 0)
    strings = bytearray(b"\0")
    entries = bytearray(24)
    for name, offset, size in symbols:
        entries.extend(struct.pack("<IBBHQQ", len(strings), 0x12, 0, 1, TEXT + offset, size))
        strings.extend(name + b"\0")
    symoff = shoff + 4 * 64
    strtab = (0, 3, 0, 0, symoff + len(entries), len(strings), 0, 0, 1, 0)
    table = (0, 2, 0, 0, symoff, len(entries), 3, 1, 8, 24)
    struct.pack_into("<Q", image, 40, shoff)
    struct.pack_into("<HH", image, 58, 64, 4)
    for section in ((0,) * 10, text, table, strtab):
        image.extend(struct.pack("<IIQQQQIIQQ", *section))
    return bytes(image + entries + strings)


class TraceTests(unittest.TestCase):
    def test_bounded_history_contains_per_instruction_commits(self):
        code = bytes.fromhex("b9 03 00 00 00 83 e9 01 75 fb") + exit_code(7)
        for mode, engine in product(MODES, ENGINES):
            with self.subTest(mode=mode, engine=engine):
                report = trace(elf(code), last=6, mode=mode, engine=engine)
                history = report["history"]
                self.assertIsNone(report["failure"])
                self.assertEqual((report["exit_code"], report["guest_steps"], len(history)), (7, 10, 6))
                self.assertEqual([row["name"] for row in history], ["jcc", "sub", "jcc", "mov", "mov", "syscall"])
                self.assertEqual(history[0]["next_pc"], TEXT + 5)
                self.assertEqual(history[1]["registers"], {"rcx": [1, 0]})
                self.assertEqual(history[2]["next_pc"], TEXT + 10)

    def test_fault_rollback_and_budgets(self):
        code = bytes.fromhex("b8 07 00 00 00 8b 04 25 00 10 00 00")  # mov eax,7; mov eax,[0x1000]
        for engine in ENGINES:
            fault = trace(with_symbols(code, [(b"read_word", 0, len(code))]), engine=engine)
            self.assertEqual([row["registers"] for row in fault["history"]], [{"rax": [0, 7]}])
            self.assertEqual(fault["failure"]["pc"], TEXT + 5)
            self.assertEqual(fault["failure"]["location"], "read_word+0x5")
            self.assertEqual(fault["failure"]["instruction"]["name"], "mov")
            self.assertIn("r access fault at 0x1000", render(fault))

            complete = trace(elf(exit_code()), engine=engine)
            budget = complete["history"][0]["orbit_steps"] + 1
            limited = trace(elf(exit_code()), engine=engine, max_orbit_steps=budget)
            self.assertEqual(limited["history"], complete["history"][:1])
            self.assertEqual(limited["failure"]["pc"], TEXT + 5)
            self.assertIn("ORBIT instruction budget", limited["failure"]["reason"])
            between = trace(elf(exit_code()), engine=engine, max_guest_steps=1)
            self.assertIsNone(between["failure"]["pc"])
            self.assertEqual(between["history"], limited["history"])

        undecodable = trace(elf(bytes.fromhex("90 0f 0b 90")))
        self.assertEqual(undecodable["guest_steps"], 1)
        self.assertEqual(undecodable["failure"]["bytes"], "0f0b")
        self.assertIsNone(undecodable["failure"]["instruction"])
        for last in (0, MAX_LAST + 1):
            with self.assertRaisesRegex(OrbitError, "trace history"):
                trace(elf(exit_code()), last=last)

    def test_syscall_reports_committed_result_and_output(self):
        # write(1, 0x600000, 2); exit(0)
        code = bytes.fromhex("b8 01 00 00 00 bf 01 00 00 00 be 00 00 60 00 ba 02 00 00 00 0f 05")
        for engine in ENGINES:
            report = trace(elf(code + exit_code(), b"ok"), engine=engine)
            self.assertEqual(report["stdout_hex"], "6f6b")
            self.assertEqual(report["history"][4]["registers"]["rax"], [1, 2])

    def test_symbols_fall_back_and_do_not_change_execution(self):
        code = bytes.fromhex("eb 01 90 90") + exit_code()
        named = with_symbols(code, [(b"outer", 0, len(code)), (b"inner", 3, 1), (b"z_alias", 3, 1),
                                    (b"point", 4, 0), (b"\x1b[bad", 5, 5), (b"outside", 128, 5)])
        malformed = bytearray(named)
        shoff = struct.unpack_from("<Q", named, 40)[0]
        struct.pack_into("<I", malformed, shoff + 2 * 64 + 40, 999)  # Bad symtab string-table link.
        rows = trace(named)["history"]
        self.assertEqual([i["location"] for i in rows], ["outer+0x0", "inner+0x0", "point+0x0",
                                                         "outer+0x9", "outer+0xe"])
        self.assertEqual(rows[0]["target_location"], "inner+0x0")
        self.assertEqual(explain(named)["blocks"][0]["guest"][0]["target_location"], "inner+0x0")
        for image in (elf(code), malformed, named[:shoff]):
            self.assertEqual(run_binary(image).exit_code, 0)
            self.assertNotIn("location", trace(image)["history"][0])
            self.assertNotIn("location", explain(image)["blocks"][0]["guest"][0])

    def test_cli_json_preserves_raw_pc_and_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / "guest"
            image.write_bytes(elf(exit_code(9)))
            command = [sys.executable, "-B", "-m", "orbit", "trace", image, "--last", "1", "--json"]
            proc = subprocess.run(command, cwd=ROOT, capture_output=True)
            self.assertEqual(proc.returncode, 9, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["history"][0]["ip"], TEXT + 10)
            image.write_bytes(elf(bytes.fromhex("0f 0b")))
            proc = subprocess.run(command, cwd=ROOT, capture_output=True)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["failure"]["pc"], TEXT)
