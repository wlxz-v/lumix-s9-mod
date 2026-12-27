"""Offline tests for ARM-counter timestamped high-rate raw BIS sampling."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import highrate_bis_probe as h

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


class RateLayoutTests(unittest.TestCase):
    def test_regions_and_timestamp_layout(self):
        self.assertEqual(h.RATE_RECORD_SIZE, 24)
        self.assertEqual(h.RATE_END_ADDR, h.RATE_RING_ADDR + 512 * 24)
        self.assertLessEqual(h.RATE_CODE_ADDR + len(h.RATE_CODE), h.RATE_STATE_ADDR)
        self.assertLessEqual(h.RATE_STATE_ADDR + h.RATE_CONTROL_SIZE, h.RATE_RING_ADDR)
        self.assertEqual(h.TARGET_HOOK_QWORD & 0xFFFFFFFF, 0x1485EB06)
        self.assertEqual(h.TARGET_HOOK_QWORD >> 32, h.TARGET_ORIGINAL_QWORD >> 32)
        self.assertEqual(h.small.armed_hook_qword(), 0xB0000014146C2874)
        self.assertNotEqual(h.TARGET_HOOK_QWORD, h.TARGET_ORIGINAL_QWORD)

    def test_state_and_sample_decode(self):
        state = h.RateState(write_index=2, total_calls=99, latch=1, captured_count=2, counter_hz=1000)
        rawstate = struct.pack("<IIIIQ", *state.__dict__.values())
        self.assertEqual(h.decode_state(rawstate), state)
        ring = bytearray(24 * 512)
        struct.pack_into("<QiiiI", ring, 0, 1000, 10, -20, 30, 343003)
        struct.pack_into("<QiiiI", ring, 24, 1003, -11, 21, -31, 343003)
        rows = h.decode_samples(state, bytes(ring))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].triple, (10, -20, 30))
        self.assertEqual(rows[1].counter, 1003)
        self.assertAlmostEqual(rows[1].normalized()[2], -0.000031)
        self.assertEqual(h.decode_samples(h.RateState(0, 0, 0, 0, 0), bytes(ring)), [])

    def test_transition_cadence_report_uses_actual_counters(self):
        rows = [
            h.BisSample(0, 1000, 0, 0, 0, 343003),
            h.BisSample(1, 1002, 1, 0, 0, 343003),
            h.BisSample(2, 1004, 1, 0, 0, 343003),
            h.BisSample(3, 1006, 1, 0, 0, 343003),
            h.BisSample(4, 1008, 2, 0, 0, 343003),
            h.BisSample(5, 1010, 2, 0, 0, 343003),
        ]
        report = h.cadence_report(rows, 1000)
        self.assertEqual(report["run_lengths_sampled"], [1, 3, 2])
        self.assertEqual(report["distinct_changes_sampled"], 2)
        self.assertEqual(report["samples"], 6)
        self.assertAlmostEqual(report["duration_s"], 0.010)
        self.assertAlmostEqual(report["mean_sample_interval_us"], 2000.0)
        self.assertAlmostEqual(report["mean_change_interval_us"], 6000.0)
        self.assertEqual(h.cadence_report([], 1000), {"samples": 0})

    def test_bad_count_or_frequency_rejected(self):
        with self.assertRaises(ValueError):
            h.decode_samples(h.RateState(0, 0, 0, 513, 1000), b"\0" * 24)
        zero_hz_state = h.RateState(0, 0, 0, 0, 0)
        self.assertEqual(h.decode_samples(zero_hz_state, b"\0" * 24), [])
        rows0 = [h.BisSample(0, 1000, 1, 0, 0, 343003),
                 h.BisSample(1, 1003, 2, 0, 0, 343003)]
        report0 = h.cadence_report(rows0, 0)
        self.assertEqual(report0["raw_tick_span"], 3)
        self.assertNotIn("duration_s", report0)
        self.assertIn("note", report0)
        self.assertEqual(h.effective_counter_hz(zero_hz_state), h.OBSERVED_COUNTER_HZ)
        self.assertEqual(h.effective_counter_hz(zero_hz_state, 48_000_000), 48_000_000)
        self.assertEqual(h.effective_counter_hz(h.RateState(0, 0, 0, 0, 62500000)), 62_500_000)


@unittest.skipUnless(HAS_KEYSTONE, "keystone needed to verify code bytes")
class RateAssemblyTests(unittest.TestCase):
    def test_embedded_code_equals_source_and_length(self):
        code = h.assemble_rate_source()
        self.assertEqual(code, h.RATE_CODE)
        self.assertEqual(len(code), 204)
        self.assertEqual(h.BOOTSTRAP_CODE, small.BOOTSTRAP_CODE)


@unittest.skipUnless(HAS_UNICORN, "unicorn needed for the ARM64 timer probe test")
class RateEmulationTests(unittest.TestCase):
    SCRATCH = 0x11E5B0000
    S_GLOBAL_PAGE = 0x116347000
    S_PAGE = 0x1E009000
    TARGET_PAGE = 0x11C43D000

    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_PC
        self.reg_pc = UC_ARM64_REG_PC
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for a, n in ((self.SCRATCH, 0x10000), (self.S_GLOBAL_PAGE, 0x1000),
                     (self.S_PAGE, 0x2000), (self.TARGET_PAGE, 0x1000)):
            self.uc.mem_map(a, n, UC_PROT_ALL)
        self.uc.reg_write(UC_ARM64_REG_SP, 0x20000000)
        self.uc.mem_write(h.RATE_CODE_ADDR, h.RATE_CODE)
        self.uc.mem_write(h.RATE_STATE_ADDR, b"\0" * 32)
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", small.BIS_STRUCT_ADDR))
        self.uc.mem_write(small.BIS_STRUCT_ADDR + 0x4FC, struct.pack("<I", 343003))
        self.uc.mem_write(h.TARGET_RESUME_ADDR, bytes.fromhex("c0035fd6"))  # ret; stop target
        self.uc.mem_write(h.RATE_RING_ADDR, b"\xcc" * (512 * 24))

    def set_raw(self, x, y, r):
        for off, v in ((0x2FC, x), (0x300, y), (0x304, r)):
            self.uc.mem_write(small.BIS_STRUCT_ADDR + off, struct.pack("<I", v & 0xFFFFFFFF))

    def call(self):
        self.uc.emu_start(h.RATE_CODE_ADDR, h.TARGET_RESUME_ADDR, count=2000)
        self.assertEqual(self.uc.reg_read(self.reg_pc), h.TARGET_RESUME_ADDR)
        return h.decode_state(bytes(self.uc.mem_read(h.RATE_STATE_ADDR, 32)))

    def ring(self):
        return bytes(self.uc.mem_read(h.RATE_RING_ADDR, 512 * 24))

    def test_idle_does_not_latch_and_nonzero_starts_timestamped_capture(self):
        for _ in range(5):
            st = self.call()
        self.assertEqual((st.latch, st.captured_count, st.total_calls, st.write_index), (0, 0, 5, 0))
        self.assertGreater(st.counter_hz, 0)
        self.set_raw(413789, -753599, 665266)
        st = self.call()
        self.assertEqual((st.latch, st.captured_count, st.total_calls, st.write_index), (1, 1, 6, 1))
        rows = h.decode_samples(st, self.ring())
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].triple, (413789, -753599, 665266))
        self.assertEqual(rows[0].norm, 343003)
        self.assertEqual(rows[0].sequence, 0)
        self.assertIsInstance(rows[0].counter, int)

    def test_latched_capture_records_unchanged_and_zero_triples_then_freezes_at_512(self):
        self.set_raw(100, 200, 300)
        self.assertEqual(self.call().captured_count, 1)
        self.set_raw(0, 0, 0)
        st = self.call()
        self.assertEqual(st.captured_count, 2)  # zero after latch is still a sample
        for i in range(510):
            st = self.call()
        self.assertEqual((st.captured_count, st.write_index, st.latch, st.total_calls),
                         (512, 0, 2, 512))
        rows = h.decode_samples(st, self.ring())
        self.assertEqual(len(rows), 512)
        self.assertEqual(rows[0].triple, (100, 200, 300))
        self.assertEqual(rows[1].triple, (0, 0, 0))
        self.assertEqual(rows[-1].triple, (0, 0, 0))
        before = self.ring()
        for i in range(10):
            st2 = self.call()
        self.assertEqual((st2.captured_count, st2.latch, st2.total_calls), (512, 2, 522))
        self.assertEqual(self.ring(), before)

    def test_partial_download_decodes_only_available_records(self):
        self.set_raw(1, -2, 3)
        self.assertEqual(self.call().captured_count, 1)
        self.call()
        st = self.call()
        self.assertEqual(st.captured_count, 3)
        rows = h.decode_samples(st, self.ring()[:48])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].triple, (1, -2, 3))

    def test_bad_bis_pointer_does_not_latch(self):
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", 0x1E00A000))
        st = self.call()
        self.assertEqual((st.latch, st.captured_count, st.total_calls), (0, 0, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)
