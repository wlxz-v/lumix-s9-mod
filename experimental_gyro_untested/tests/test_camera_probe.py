"""Offline tests for the integrated gyro + raw BIS RAM probe."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import camera_probe as p

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


def sample_snapshot(sequence=0, pointer=p.IMU_CONTEXT_A, base=1000):
    return p.ProbeSnapshot(
        sequence=sequence, pointer=pointer, batch_count=500, flags=30,
        gyro_yaw=tuple(base + i for i in range(32)),
        gyro_pitch=tuple(-base - i for i in range(32)),
        gyro_roll=tuple(2 * base + i for i in range(32)),
        bis_x_raw=413789, bis_y_raw=-753599, bis_roll_raw=665266,
        bis_norm=343003, body_x_raw=886000, body_y_raw=929000,
        body_roll_raw=1650000, bis_pointer=p.BIS_STRUCT_ADDR,
        bis_marker=p.BIS_SLOT_MARKER,
    )


class ProbeLayoutTests(unittest.TestCase):
    def test_regions_disjoint_and_inside_validated_scratch(self):
        self.assertLessEqual(p.BOOTSTRAP_ADDR + p.BOOTSTRAP_SIZE, p.PROBE_CODE_ADDR)
        self.assertLessEqual(p.PROBE_CODE_ADDR + len(p.PROBE_CODE), p.PROBE_STATE_ADDR)
        self.assertLessEqual(p.PROBE_STATE_ADDR + 8, p.PROBE_RING_ADDR)
        self.assertEqual(p.PROBE_END_ADDR, p.PROBE_RING_ADDR + 64 * 448)
        self.assertLessEqual(p.PROBE_END_ADDR, 0x11E5C0000)
        self.assertNotIn(p.IMU_HOOK_ADDR % 16, (4, 8, 12))

    def test_decode_slot_roundtrip(self):
        original = sample_snapshot(7)
        raw = p.encode_slot(original)
        self.assertEqual(len(raw), 448)
        decoded = p.decode_slot(raw, sequence=7)
        self.assertEqual(decoded, original)
        self.assertEqual(decoded.lane, "A")
        self.assertTrue(decoded.has_bis)
        expected = (413789 * (1048576 / 343003) * 1e-6,
                    -753599 * (1048576 / 343003) * 1e-6, 0.665266)
        for got, want in zip(decoded.normalized_bis(), expected):
            self.assertAlmostEqual(got, want, places=12)
        exported = decoded.as_json()
        self.assertEqual(exported["lane"], "A")
        self.assertEqual(len(exported["normalized_bis"]), 3)
        self.assertEqual(exported["gyro_yaw"], list(original.gyro_yaw))
        self.assertEqual(p.encode_slot(decoded), raw)

    def test_bad_slot_rejected(self):
        raw = bytearray(p.encode_slot(sample_snapshot()))
        raw[0:8] = struct.pack("<Q", 0xDEADBEEF)
        with self.assertRaisesRegex(ValueError, "not a probe slot"):
            p.decode_slot(bytes(raw))
        raw = bytearray(p.encode_slot(sample_snapshot()))
        struct.pack_into("<I", raw, 432, 0)
        with self.assertRaisesRegex(ValueError, "BIS1 marker"):
            p.decode_slot(bytes(raw))
        raw = bytearray(p.encode_slot(sample_snapshot()))
        struct.pack_into("<I", raw, 412, 0)
        with self.assertRaisesRegex(ValueError, "zero BIS normalizer"):
            p.decode_slot(bytes(raw))

    def test_ring_decode_uses_sequence_and_wrap(self):
        ring = bytearray(p.PROBE_SLOT_SIZE * p.PROBE_SLOT_COUNT)
        for seq in range(2, 71):
            raw = p.encode_slot(sample_snapshot(seq))
            ring[(seq % 64) * p.PROBE_SLOT_SIZE:(seq % 64 + 1) * p.PROBE_SLOT_SIZE] = raw
        rows = p.decode_ring(struct.pack("<I", 71), bytes(ring))
        self.assertEqual([r.sequence for r in rows], list(range(7, 71)))
        self.assertEqual(rows[0].gyro_yaw[0], 1000)
        self.assertEqual(p.ring_dump_ranges(71)[0][0],
                         p.PROBE_RING_ADDR + 7 * p.PROBE_SLOT_SIZE)
        self.assertEqual(len(p.ring_dump_ranges(71)), 64)


@unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to verify source bytes")
class ProbeAssemblyTests(unittest.TestCase):
    def test_embedded_machine_code_matches_assembly_source(self):
        self.assertEqual(p.assemble_probe_source(), p.PROBE_CODE)
        self.assertEqual(p.assemble_bootstrap_source(), p.BOOTSTRAP_CODE)
        self.assertEqual(len(p.BOOTSTRAP_CODE), 32)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the ARM64 probe test")
class ProbeEmulationTests(unittest.TestCase):
    SCRATCH = 0x11E5B0000
    CONTEXTS = 0x10FF2D000
    S_GLOBAL_PAGE = 0x116347000
    S_PAGE = 0x1E009000
    STACK = 0x20000000

    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn.arm64_const import (UC_ARM64_REG_SP, UC_ARM64_REG_X0,
                                         UC_ARM64_REG_X30, UC_ARM64_REG_PC)
        self.reg_sp, self.reg_x0, self.reg_lr, self.reg_pc = (
            UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X30, UC_ARM64_REG_PC)
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(self.SCRATCH, 0x10000, UC_PROT_ALL)
        self.uc.mem_map(self.CONTEXTS, 0x20000, UC_PROT_ALL)
        self.uc.mem_map(self.S_GLOBAL_PAGE, 0x1000, UC_PROT_ALL)
        self.uc.mem_map(self.S_PAGE, 0x2000, UC_PROT_ALL)
        self.uc.mem_map(0x11CAA0000, 0x20000, UC_PROT_ALL)
        self.uc.mem_map(self.STACK, 0x20000, UC_PROT_ALL)
        self.uc.mem_write(p.PROBE_CODE_ADDR, p.PROBE_CODE)
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", p.BIS_STRUCT_ADDR))
        self.uc.mem_write(p.PROBE_STATE_ADDR, b"\0" * 8)
        self.uc.mem_write(self.CONTEXTS, b"\xcc" * 0x20000)
        for label, base, n in (("A", p.IMU_CONTEXT_A, 77), ("B", p.IMU_CONTEXT_B, 88)):
            self.uc.mem_write(base + 4, struct.pack("<32i", *range(n, n + 32)))
            self.uc.mem_write(base + 0x964, struct.pack("<32i", *range(-n - 32, -n)))
            self.uc.mem_write(base + 0x12C4, struct.pack("<32i", *range(n + 1000, n + 1032)))
            self.uc.mem_write(base + 0x3844, struct.pack("<I", 500 + (label == "B")))
            self.uc.mem_write(base + 0x8A50, struct.pack("<I", 30))
        # Distinct S field values for the raw BIS/body words.
        for off, value in ((0x2FC, 413789), (0x300, -753599), (0x304, 665266),
                           (0x4FC, 343003), (0x5A8, 886000), (0x5AC, 929000),
                           (0x5B0, 1650000)):
            self.uc.mem_write(p.BIS_STRUCT_ADDR + off, struct.pack("<I", value & 0xFFFFFFFF))

    def call(self, context, count=100000):
        self.uc.reg_write(self.reg_sp, self.STACK + 0x18000)
        self.uc.reg_write(self.reg_x0, context)
        self.uc.reg_write(self.reg_lr, 0xABCDEF00)
        self.uc.emu_start(p.PROBE_CODE_ADDR, p.IMU_RESUME_ADDR, count=count)
        self.assertEqual(self.uc.reg_read(self.reg_pc), p.IMU_RESUME_ADDR)
        return self.uc.reg_read(self.reg_x0)

    def state(self):
        return bytes(self.uc.mem_read(p.PROBE_STATE_ADDR, 8))

    def ring(self):
        return bytes(self.uc.mem_read(p.PROBE_RING_ADDR,
                                      p.PROBE_SLOT_SIZE * p.PROBE_SLOT_COUNT))

    def test_valid_capture_copies_all_three_axes_and_raw_bis_and_publishes(self):
        self.assertEqual(self.call(p.IMU_CONTEXT_A), p.IMU_CONTEXT_A)
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 1)
        snap = p.decode_ring(self.state(), self.ring())[0]
        self.assertEqual(snap.sequence, 0)
        self.assertEqual(snap.lane, "A")
        self.assertEqual(snap.batch_count, 500)
        self.assertEqual(snap.flags, 30)
        self.assertEqual(snap.gyro_yaw[:4], (77, 78, 79, 80))
        self.assertEqual(snap.gyro_pitch[:4], (-109, -108, -107, -106))
        self.assertEqual(snap.gyro_roll[:2], (1077, 1078))
        self.assertEqual((snap.bis_x_raw, snap.bis_y_raw, snap.bis_roll_raw), (413789, -753599, 665266))
        self.assertEqual(snap.bis_norm, 343003)
        self.assertEqual((snap.body_x_raw, snap.body_y_raw, snap.body_roll_raw),
                         (886000, 929000, 1650000))
        self.assertEqual(snap.bis_pointer, p.BIS_STRUCT_ADDR)
        self.assertTrue(snap.has_bis)
        # The original prologue pushed exactly its 0x50-byte frame; the handler resumes.
        self.assertEqual(self.uc.reg_read(self.reg_sp), self.STACK + 0x18000 - 0x50)
        self.assertEqual(self.uc.reg_read(self.reg_lr), 0xABCDEF00)

    def test_both_alternating_contexts_and_guard_rejection(self):
        self.call(p.IMU_CONTEXT_A)
        self.call(p.IMU_CONTEXT_B)
        self.call(0xDEADBEEF)  # unknown pointer: original prologue only, no logging
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 2)
        a, b = p.decode_ring(self.state(), self.ring())
        self.assertEqual((a.pointer, b.pointer), (p.IMU_CONTEXT_A, p.IMU_CONTEXT_B))
        self.assertEqual((a.batch_count, b.batch_count), (500, 501))
        self.assertEqual(b.gyro_yaw[:2], (88, 89))

    def test_batch_count_guard_and_bis_pointer_guard(self):
        self.uc.mem_write(p.IMU_CONTEXT_A + 0x3844, struct.pack("<I", 601))
        self.call(p.IMU_CONTEXT_A)
        self.uc.mem_write(p.IMU_CONTEXT_A + 0x3844, struct.pack("<I", 31))
        self.call(p.IMU_CONTEXT_A)
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 0)
        self.uc.mem_write(p.IMU_CONTEXT_A + 0x3844, struct.pack("<I", 500))
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", 0x1E00A000))
        self.call(p.IMU_CONTEXT_A)
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 0)  # not published
        # Restore valid S and make sure the next call is accepted again.
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", p.BIS_STRUCT_ADDR))
        self.call(p.IMU_CONTEXT_A)
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 1)

    def test_ring_wraps_at_64_keeping_latest_complete_slots(self):
        for seq in range(66):
            self.call(p.IMU_CONTEXT_A if seq % 2 == 0 else p.IMU_CONTEXT_B)
        self.assertEqual(struct.unpack("<I", self.state()[:4])[0], 66)
        rows = p.decode_ring(self.state(), self.ring())
        self.assertEqual([r.sequence for r in rows], list(range(2, 66)))
        self.assertEqual(rows[0].lane, "A")
        self.assertEqual(rows[-1].lane, "B")


if __name__ == "__main__":
    unittest.main(verbosity=2)
