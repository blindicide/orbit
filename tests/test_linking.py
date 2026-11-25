from itertools import product
import unittest

from orbit.errors import OrbitError
from orbit.explain import explain
from orbit.runtime import MODES, Runtime
from orbit.translate import RIP
from tests.helpers import DATA, TEXT, elf, exit_code
from tests.test_v11 import ENGINES


# dec ecx; je exit; test ecx,1; je dec; cmp ecx,0; jmp dec. Both
# predecessors of dec recur and deliver different lazy flag sources.
LOOP = bytes.fromhex("b9 07 00 00 00 ff c9 74 0d f7 c1 01 00 00 00 74 f4 83 f9 00 eb ef")


class BlockLinkTests(unittest.TestCase):
    def test_links_reduce_lookups_without_altering_execution(self):
        image = elf(LOOP + exit_code(13))
        for mode, engine in product(MODES, ENGINES):
            with self.subTest(mode=mode, engine=engine):
                plain, linked = [Runtime(image, mode, engine=engine, link_blocks=on) for on in (False, True)]
                a, b = [r.run() for r in (plain, linked)]
                self.assertEqual(a.exit_code, 13)
                sa, sb = a.stats(), b.stats()
                self.assertEqual(a.link_hits, 0)
                if mode == "optimized":
                    self.assertGreater(b.link_hits, 0)
                    self.assertEqual(a.cache_lookups - b.cache_lookups, b.link_hits)
                    self.assertEqual(a.cache_hits - b.cache_hits, b.link_hits)
                    self.assertGreaterEqual(sum(key[0] == TEXT + 5 for key in linked.cache), 2)
                else:
                    self.assertEqual(b.link_hits, 0)
                for stats in (sa, sb):
                    for key in ("timings", "cache_hits", "cache_lookups", "link_hits", "link_blocks"):
                        stats.pop(key, None)
                self.assertEqual(sa, sb)
                self.assertEqual(plain.cpu.registers, linked.cpu.registers)
                self.assertEqual(plain.pending_flags, linked.pending_flags)
                reports = [explain(image, mode=mode, engine=engine, link_blocks=on, predict_branches=True)
                           for on in (False, True)]
                self.assertEqual(*reports)

    def test_warm_link_rechecks_both_budgets(self):
        # A non-faulting loop, long enough to require a singleton fallback
        # when the remaining guest or ORBIT budget cannot cover the whole block.
        image = elf(bytes.fromhex("b9 09 00 00 00 83 e9 01 83 f9 00 75 f8") + exit_code())
        for engine in ENGINES:
            for limits in ({"max_guest_steps": 17}, {"max_orbit_steps": 80}):
                with self.subTest(engine=engine, limits=limits):
                    runtimes = [Runtime(image, engine=engine, link_blocks=on) for on in (False, True)]
                    for r in runtimes:
                        with self.assertRaises(OrbitError):
                            r.run(**limits)
                    a, b = runtimes
                    self.assertGreater(b.link_hits, 0)
                    self.assertTrue(any(single for _, _, single in b.cache))
                    self.assertEqual((a.cpu.registers, a.cpu.pc, a.cpu.steps, a.guest_steps, a.pending_flags),
                                     (b.cpu.registers, b.cpu.pc, b.cpu.steps, b.guest_steps, b.pending_flags))

    def test_taken_exit_to_unsupported_bytes_is_not_prefetched(self):
        image = elf(LOOP + b"\x0f\x0b")
        for engine in ENGINES:
            runtimes = [Runtime(image, engine=engine, link_blocks=on) for on in (False, True)]
            for r in runtimes:
                with self.assertRaisesRegex(OrbitError, "unsupported"):
                    r.run()
                self.assertEqual(r.cpu.registers[RIP], TEXT + len(LOOP))
            a, b = runtimes
            self.assertGreater(b.link_hits, 0)
            self.assertEqual(a.cpu.registers, b.cpu.registers)
            self.assertEqual(a.guest_steps, b.guest_steps)

    def test_warm_link_preserves_store_fault_and_prior_commits(self):
        # Store into successive words. The final 4-byte write crosses the
        # mapping's end through a link warmed by the earlier writes.
        code = bytes.fromhex("b9 00 00 60 00 b8 07 00 00 00 89 01 48 83 c1 04 eb f8")
        image = elf(code, b".................")
        for engine in ENGINES:
            a, b = [Runtime(image, engine=engine, link_blocks=on) for on in (False, True)]
            for r in (a, b):
                with self.assertRaisesRegex(OrbitError, "w access fault"):
                    r.run()
                self.assertEqual(r.cpu.registers[RIP], TEXT + 10)
                self.assertEqual(r.cpu.registers[1], DATA + 16)
                self.assertEqual(r.memory.read(DATA, 17), b"\x07\0\0\0" * 4 + b".")
            self.assertGreater(b.link_hits, 0)
            self.assertEqual((a.cpu.registers, a.cpu.pc, a.cpu.steps, a.guest_steps, a.pending_flags),
                             (b.cpu.registers, b.cpu.pc, b.cpu.steps, b.guest_steps, b.pending_flags))
