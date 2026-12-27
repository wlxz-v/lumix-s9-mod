"""Offline validation for trigger-on-motion full gyro batch + raw BIS probe."""
from __future__ import annotations

import importlib.util
import struct
import unittest
import dataclasses

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import full_batch_probe as f

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None


def make_snapshot(ordinal=0, pointer=small.IMU_CONTEXT_A, count=500):
    return f.FullBatchSnapshot(
        ordinal, pointer, count, 30,
        tuple(1000000 + i for i in range(count)),
        tuple(-200000 - i for i in range(count)),
        tuple(300000 + i for i in range(count)),
        413789, -753599, 665266, 343003,
        886000, 929000, 1650000, small.BIS_STRUCT_ADDR)


class FullBatchLayoutTests(unittest.TestCase):
    def test_memory_regions_fit_scratch_and_are_disjoint(self):
        self.assertLessEqual(f.FULL_BOOTSTRAP_ADDR + len(f.FULL_BOOTSTRAP_CODE), f.FULL_PROBE_ADDR)
        self.assertLessEqual(f.FULL_PROBE_ADDR + len(f.FULL_PROBE_CODE), f.FULL_STATE_ADDR)
        self.assertLessEqual(f.FULL_STATE_ADDR + 8, f.FULL_RING_ADDR)
        self.assertEqual(f.FULL_SLOT_COUNT * f.FULL_SLOT_SIZE, f.FULL_END_ADDR - f.FULL_RING_ADDR)
        self.assertLessEqual(f.FULL_END_ADDR, 0x11E5C0000)
        self.assertEqual(f.FULL_BOOTSTRAP_ADDR, small.BOOTSTRAP_ADDR)  # same hook target
        self.assertGreaterEqual(f.FULL_ROLL_OFFSET + f.FULL_MAX_SAMPLES * 4, f.FULL_SLOT_SIZE - 0x60)

    def test_slot_roundtrip_and_variable_count(self):
        for count in (32, 500, 501, 520):
            original = make_snapshot(3, small.IMU_CONTEXT_B, count)
            raw = f.encode_slot(original)
            self.assertEqual(len(raw), f.FULL_SLOT_SIZE)
            decoded = f.decode_slot(raw)
            self.assertEqual(decoded, original)
            self.assertEqual(decoded.lane, "B")
            self.assertEqual(len(decoded.normalized_bis()), 3)
            self.assertEqual(decoded.as_json()["gyro_yaw"], list(original.gyro_yaw))

    def test_counter_timestamp_roundtrip(self):
        original = dataclasses.replace(make_snapshot(), counter_ticks=0x123456789ABCDEF0)
        decoded = f.decode_slot(f.encode_slot(original))
        self.assertEqual(decoded.counter_ticks, 0x123456789ABCDEF0)
        self.assertEqual(decoded.as_json()["counter_ticks"], 0x123456789ABCDEF0)

    def test_accelerometer_triplet_block_roundtrip(self):
        acc = tuple((1000000 + i, -9850000 + 700000*i, 150000 - 50000*i) for i in range(8))
        original = dataclasses.replace(make_snapshot(), accel_samples=acc)
        blob = f.encode_slot(original)
        decoded = f.decode_slot(blob)
        self.assertEqual(decoded.accel_samples, acc)
        self.assertEqual(len(decoded.as_json()["accel_samples"]), 8)
        # Legacy/empty block decodes as an empty tuple, not eight zeros.
        self.assertEqual(f.decode_slot(f.encode_slot(make_snapshot())).accel_samples, ())

    def test_bad_marker_pointer_and_ordinal_rejected(self):
        raw = bytearray(f.encode_slot(make_snapshot()))
        raw[48:52] = b"NOPE"
        with self.assertRaisesRegex(ValueError, "marker"):
            f.decode_slot(bytes(raw))
        raw = bytearray(f.encode_slot(make_snapshot()))
        struct.pack_into("<I", raw, 52, 99)
        with self.assertRaisesRegex(ValueError, "ordinal"):
            f.decode_slot(bytes(raw))
        raw = bytearray(f.encode_slot(make_snapshot()))
        struct.pack_into("<Q", raw, 0, 0xDEADBEEF)
        with self.assertRaisesRegex(ValueError, "not a full-batch"):
            f.decode_slot(bytes(raw))

    def test_state_decode(self):
        rows = [make_snapshot(i, small.IMU_CONTEXT_A if i % 2 == 0 else small.IMU_CONTEXT_B)
                for i in range(3)]
        ring = b"".join(f.encode_slot(r) for r in rows)
        ring += b"\0" * (f.FULL_SLOT_SIZE * f.FULL_SLOT_COUNT - len(ring))
        state = 3 | (1 << 32)
        self.assertEqual(f.decode_captured(state, ring), rows)
        with self.assertRaises(ValueError):
            f.decode_captured(6 | (2 << 32), ring)
        with self.assertRaises(ValueError):
            f.decode_captured(1 | (3 << 32), ring)

    def test_armed_hook_shared_but_code_layout_is_new(self):
        self.assertEqual(small.armed_hook_qword(), 0xB0000014146C2874)
        self.assertNotEqual(f.FULL_PROBE_CODE, small.PROBE_CODE)
        self.assertNotEqual(f.FULL_BOOTSTRAP_CODE, small.BOOTSTRAP_CODE)


@unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to verify assembled bytes")
class FullBatchAssemblyTests(unittest.TestCase):
    def test_embedded_machine_code_equals_assembly(self):
        self.assertEqual(f.assemble_probe_source(), f.FULL_PROBE_CODE)
        self.assertEqual(f.assemble_bootstrap_source(), f.FULL_BOOTSTRAP_CODE)
        self.assertEqual(len(f.FULL_BOOTSTRAP_CODE), 32)
        self.assertEqual(len(f.FULL_PROBE_CODE), 692)
        self.assertNotEqual(f.FULL_BOOTSTRAP_CODE, small.BOOTSTRAP_CODE)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 probe emulator")
class FullBatchEmulationTests(unittest.TestCase):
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
        for address, size in ((self.SCRATCH, 0x10000), (self.CONTEXTS, 0x20000),
                              (self.S_GLOBAL_PAGE, 0x1000), (self.S_PAGE, 0x2000),
                              (0x11CAA0000, 0x20000), (self.STACK, 0x20000)):
            self.uc.mem_map(address, size, UC_PROT_ALL)
        self.uc.mem_write(f.FULL_PROBE_ADDR, f.FULL_PROBE_CODE)
        self.uc.mem_write(f.FULL_STATE_ADDR, b"\0" * 8)
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", small.BIS_STRUCT_ADDR))
        for off, value in ((0x2FC, 413789), (0x300, -753599), (0x304, 665266),
                           (0x4FC, 343003), (0x5A8, 886000), (0x5AC, 929000),
                           (0x5B0, 1650000)):
            self.uc.mem_write(small.BIS_STRUCT_ADDR + off, struct.pack("<I", value & 0xFFFFFFFF))
        self.populate_contexts()

    def arrays(self, offset, count=600):
        return {
            "yaw": [1000000 + i for i in range(count)],
            "pitch": [-200000 - i for i in range(count)],
            "roll": [300000 + i for i in range(count)],
        }

    def populate_contexts(self, counts=(500, 501)):
        for base, count in zip((small.IMU_CONTEXT_A, small.IMU_CONTEXT_B), counts):
            arrays = self.arrays(0)
            for key, off in (("yaw", 4), ("pitch", 0x964), ("roll", 0x12C4)):
                vals = arrays[key]
                self.uc.mem_write(base + off, struct.pack("<600i", *vals))
            self.uc.mem_write(base + 0x3844, struct.pack("<I", count))
            self.uc.mem_write(base + 0x8A50, struct.pack("<I", 30))
            # Distinct accelerometer arrays: values identify the sample index.
            for off, start, slope in ((0x1C24, -100000, 11), (0x2584, -9800000, 13),
                                      (0x2EE4, 150000, 17)):
                self.uc.mem_write(base + off, struct.pack("<600i", *[start + slope*i for i in range(600)]))

    def set_sample(self, base, axis, index, value):
        off = {"yaw": 4, "pitch": 0x964, "roll": 0x12C4}[axis]
        self.uc.mem_write(base + off + 4 * index, struct.pack("<i", value))

    def set_count(self, base, count):
        self.uc.mem_write(base + 0x3844, struct.pack("<I", count))

    def reset(self):
        self.uc.mem_write(f.FULL_STATE_ADDR, b"\0" * 8)
        self.uc.mem_write(f.FULL_RING_ADDR, b"\xcc" * (f.FULL_SLOT_SIZE * f.FULL_SLOT_COUNT))
        self.populate_contexts()

    def call(self, context):
        self.uc.reg_write(self.reg_sp, self.STACK + 0x18000)
        self.uc.reg_write(self.reg_x0, context)
        self.uc.reg_write(self.reg_lr, 0xABCDEF00)
        self.uc.emu_start(f.FULL_PROBE_ADDR, small.IMU_RESUME_ADDR, count=300000)
        self.assertEqual(self.uc.reg_read(self.reg_pc), small.IMU_RESUME_ADDR)
        return struct.unpack("<II", self.uc.mem_read(f.FULL_STATE_ADDR, 8))

    def ring(self):
        return bytes(self.uc.mem_read(f.FULL_RING_ADDR, f.FULL_SLOT_SIZE * f.FULL_SLOT_COUNT))

    def test_rest_does_not_trigger(self):
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 0))
        self.assertEqual(self.call(small.IMU_CONTEXT_B), (0, 0))
        self.assertEqual(f.decode_captured(0, self.ring()), [])

    def test_threshold_is_strict_signed_and_works_for_all_three_axes(self):
        # Exactly threshold does not trigger; one LSB beyond does.
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, f.FULL_TRIGGER_THRESHOLD)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 0))
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, f.FULL_TRIGGER_THRESHOLD + 1)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        for axis in ("pitch", "roll"):
            with self.subTest(axis=axis):
                self.reset()
                self.set_sample(small.IMU_CONTEXT_B, axis, 17, -(f.FULL_TRIGGER_THRESHOLD + 1))
                self.assertEqual(self.call(small.IMU_CONTEXT_B), (1, 1))
                rows = f.decode_captured(1 | (1 << 32), self.ring())
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0].lane, "B")

    def test_trigger_copies_complete_500_and_501_sample_batches(self):
        self.set_sample(small.IMU_CONTEXT_A, "roll", 17, -121500000)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        rows = f.decode_captured(1 | (1 << 32), self.ring())
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r.ordinal, r.lane, r.batch_count, r.flags), (0, "A", 500, 30))
        self.assertEqual(len(r.gyro_roll), 500)
        self.assertEqual(r.gyro_roll[17], -121500000)
        self.assertEqual(r.gyro_roll[-1], 300499)
        self.assertEqual(r.gyro_yaw, tuple(1000000 + i for i in range(500)))
        self.assertEqual(r.gyro_pitch[-1], -200499)
        self.assertEqual(r.bis_x_raw, 413789)
        self.assertEqual(r.bis_norm, 343003)
        self.assertIsInstance(r.counter_ticks, int)
        self.assertGreater(r.counter_ticks, 0)  # Unicorn supplies a running cntvct_el0
        self.assertEqual(r.normalized_bis(),
                         (413789 * (1048576 / 343003) * 1e-6,
                          -753599 * (1048576 / 343003) * 1e-6, 0.665266))
        # Next (different) context is captured even though its first 32 are rest.
        self.assertEqual(self.call(small.IMU_CONTEXT_B), (2, 1))
        b = f.decode_captured(2 | (1 << 32), self.ring())[1]
        self.assertEqual((b.ordinal, b.lane, b.batch_count), (1, "B", 501))
        self.assertEqual(len(b.gyro_pitch), 501)
        self.assertEqual(b.gyro_roll[-1], 300500)
        self.assertGreaterEqual(b.counter_ticks, r.counter_ticks)

    def test_accelerometer_triplets_are_decimated_every_64_samples(self):
        self.set_sample(small.IMU_CONTEXT_A, "roll", 17, -121500000)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        r = f.decode_captured(1 | (1 << 32), self.ring())[0]
        self.assertEqual(r.accel_samples, tuple(
            (-100000 + 11*(64*k), -9800000 + 13*(64*k), 150000 + 17*(64*k))
            for k in range(8)))
        self.assertEqual(len(r.as_json()["accel_samples"]), 8)
        # A count below449 must not interpret undecimated/uninitialized bytes.
        self.reset()
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, 21500000)
        self.set_count(small.IMU_CONTEXT_A, 448)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        self.assertEqual(f.decode_captured(1 | (1 << 32), self.ring())[0].accel_samples, ())

    def test_five_consecutive_batches_freeze_and_later_calls_do_not_overwrite(self):
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 7, 21500000)
        contexts = [small.IMU_CONTEXT_A, small.IMU_CONTEXT_B] * 3
        expected = []
        for i, ctx in enumerate(contexts):
            state = self.call(ctx)
            if i < 5:
                self.assertEqual(state, (i + 1, 1 if i < 4 else 2))
                expected.append(ctx)
            else:
                self.assertEqual(state, (5, 2))
        rows = f.decode_captured(5 | (2 << 32), self.ring())
        self.assertEqual([r.ordinal for r in rows], [0, 1, 2, 3, 4])
        self.assertEqual([r.pointer for r in rows], expected)
        before = self.ring()
        # Freeze must ignore even a huge motion in later batches.
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, 100000000)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (5, 2))
        self.assertEqual(self.ring(), before)

    def test_pointer_and_count_guards_prevent_trigger(self):
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, -100000000)
        self.assertEqual(self.call(0xDEADBEEF), (0, 0))
        self.set_count(small.IMU_CONTEXT_A, 521)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 0))
        self.set_count(small.IMU_CONTEXT_A, 31)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 0))
        self.set_count(small.IMU_CONTEXT_A, 520)
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        r = f.decode_captured(1 | (1 << 32), self.ring())[0]
        self.assertEqual(len(r.gyro_yaw), 520)
        self.assertEqual(r.gyro_yaw[0], -100000000)

    def test_bad_bis_pointer_or_normalizer_blocks_publication(self):
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, 21500000)
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", 0x1E00A000))
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 1))  # latched, no completed slot
        self.uc.mem_write(self.S_GLOBAL_PAGE + 0x640, struct.pack("<Q", small.BIS_STRUCT_ADDR))
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))
        self.assertEqual(f.decode_captured(1 | (1 << 32), self.ring())[0].lane, "A")
        self.reset()
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, 21500000)
        self.uc.mem_write(small.BIS_STRUCT_ADDR + 0x4FC, struct.pack("<I", 0))
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 1))
        self.uc.mem_write(small.BIS_STRUCT_ADDR + 0x4FC, struct.pack("<I", 343003))
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (1, 1))


if __name__ == "__main__":
    unittest.main(verbosity=2)


class _FakeCamera:
    """In-memory stand-in for the console helpers used by arm/trigger."""

    def __init__(self):
        self.mem = bytearray()
        self.base = 0
        self.regions = {}
        self.writes = []

    def _get(self, addr, n):
        out = bytearray()
        for a in range(addr, addr + n):
            out.append(self.regions.get(a, 0))
        return bytes(out)

    def _put(self, addr, data):
        for i, b in enumerate(data):
            self.regions[addr + i] = b

    def install(self, test):
        orig = (small._camera_identity, small._read_qwords, small._read_bytes, small._write_bytes)
        small._camera_identity = lambda c: ("DC-S9", "0210")
        small._read_qwords = lambda c, a, n, fast=False: [
            int.from_bytes(self._get(a + 16 * i, 8), "little") for i in range(n)]
        small._read_bytes = lambda c, a, n, fast=False: self._get(a, n)

        def write(c, a, data):
            self.writes.append((a, bytes(data)))
            self._put(a, data)
        small._write_bytes = write

        def restore():
            (small._camera_identity, small._read_qwords, small._read_bytes,
             small._write_bytes) = orig
        test.addCleanup(restore)
        self._put(small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))
        return self

    def state(self):
        return int.from_bytes(self._get(f.FULL_STATE_ADDR, 8), "little")


class OnCommandHostTests(unittest.TestCase):
    def test_state_mode_names(self):
        self.assertEqual(f.state_mode(0), "waiting_for_motion")
        self.assertEqual(f.state_mode(f.FULL_STATE_IDLE), "idle_on_command")
        self.assertEqual(f.state_mode(f.FULL_STATE_TRIGGERED), "capturing")
        self.assertEqual(f.state_mode(3 | (1 << 32)), "capturing")
        self.assertEqual(f.state_mode(5 | (2 << 32)), "frozen")
        self.assertEqual(f.state_mode(3 | (2 << 32)), "invalid")
        self.assertEqual(f.state_mode(7 << 32), "invalid")

    def test_arm_on_command_writes_idle_state_and_trigger_flips_it(self):
        cam = _FakeCamera().install(self)
        out = f.arm_full_probe(None, on_command=True)
        self.assertEqual(out["mode"], "idle_on_command")
        self.assertEqual(cam.state(), f.FULL_STATE_IDLE)
        st = f.full_status(None)
        self.assertTrue(st["hook_armed"])
        self.assertEqual(st["state_mode"], "idle_on_command")
        trig = f.trigger_full_probe(None)
        self.assertTrue(trig["triggered"])
        self.assertEqual(cam.state(), f.FULL_STATE_TRIGGERED)
        # A second trigger must refuse to restart a running/finished capture.
        with self.assertRaises(small.ProbeSafetyError):
            f.trigger_full_probe(None)

    def test_default_arm_still_waits_for_motion(self):
        cam = _FakeCamera().install(self)
        f.arm_full_probe(None)
        self.assertEqual(cam.state(), 0)
        with self.assertRaises(small.ProbeSafetyError):
            f.trigger_full_probe(None)

    def test_trigger_refuses_when_not_armed(self):
        cam = _FakeCamera().install(self)
        cam._put(f.FULL_STATE_ADDR, struct.pack("<Q", f.FULL_STATE_IDLE))
        with self.assertRaises(small.ProbeSafetyError):
            f.trigger_full_probe(None)
        self.assertEqual(cam.state(), f.FULL_STATE_IDLE)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 probe emulator")
class OnCommandEmulationTests(FullBatchEmulationTests):
    def test_idle_state_ignores_large_motion(self):
        self.uc.mem_write(f.FULL_STATE_ADDR, struct.pack("<Q", f.FULL_STATE_IDLE))
        self.set_sample(small.IMU_CONTEXT_A, "yaw", 0, 100000000)
        for ctx in (small.IMU_CONTEXT_A, small.IMU_CONTEXT_B) * 3:
            self.assertEqual(self.call(ctx), (0, 2))

    def test_trigger_state_captures_five_rest_batches_then_freezes(self):
        self.uc.mem_write(f.FULL_STATE_ADDR, struct.pack("<Q", f.FULL_STATE_IDLE))
        self.assertEqual(self.call(small.IMU_CONTEXT_A), (0, 2))
        self.uc.mem_write(f.FULL_STATE_ADDR, struct.pack("<Q", f.FULL_STATE_TRIGGERED))
        contexts = [small.IMU_CONTEXT_B, small.IMU_CONTEXT_A] * 3
        for i, ctx in enumerate(contexts):
            self.assertEqual(self.call(ctx), (min(i + 1, 5), 1 if i < 4 else 2))
        rows = f.decode_captured(5 | (2 << 32), self.ring())
        self.assertEqual([r.lane for r in rows], ["B", "A", "B", "A", "B"])
        self.assertEqual(rows[0].gyro_yaw[0], 1000000)  # at rest: no motion needed
