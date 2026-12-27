"""Offline validation of the P09 vsync / encoder-start event-log hook."""
from __future__ import annotations

import importlib.util
import struct
import unittest

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import enc_event_probe as e
from experimental_gyro_untested import gyro_logger as g

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None
HAS_CAPSTONE = importlib.util.find_spec("capstone") is not None


class StaticTests(unittest.TestCase):
    def test_layout(self):
        self.assertLessEqual(e.CODE_ADDR + len(e.CODE), e.CTRL_ADDR)
        self.assertGreaterEqual(e.CODE_ADDR, g.TEXT_ADDR + g.TEXT_SIZE)             # after the logger's text buffer
        self.assertLessEqual(e.CTRL_ADDR + e.CTRL_SIZE, g.CTRL_ADDR)                # before the logger page
        self.assertEqual(e.RING_ADDR + e.RING_N * e.ENTRY, g.RING_END)              # last 32 KB of the logger region
        self.assertLessEqual(g.RING_ADDR + 6 * int(236 * 500), e.RING_ADDR)         # logger --capacity-s 236 fits
        self.assertEqual(e.RING_N & (e.RING_N - 1), 0)
        self.assertLess(e.FREEZE, e.RING_N)
        for _n, addr, _o, _d in e.SITES:
            self.assertEqual(addr % 8, 0)

    @unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to re-assemble")
    def test_embedded_code_equals_assembly(self):
        self.assertEqual(e.assemble_source(), e.CODE)

    @unittest.skipUnless(HAS_CAPSTONE, "capstone is needed to disassemble")
    def test_stubs_and_patch_words(self):
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        common = None
        for k, (name, addr, orig, displaced) in enumerate(e.SITES):
            ins = list(md.disasm(e.CODE[e.STUB_BYTES * k:e.STUB_BYTES * (k + 1)], e.stub_addr(k)))
            self.assertEqual(len(ins), 6, name)
            self.assertEqual(f"{ins[0].mnemonic} {ins[0].op_str}", displaced)
            self.assertEqual(e.CODE[e.STUB_BYTES * k:e.STUB_BYTES * k + 4], struct.pack("<I", orig & 0xFFFFFFFF))
            self.assertEqual(ins[5].mnemonic, "b")
            target = int(ins[5].op_str.lstrip("#"), 16)
            common = common or target
            self.assertEqual(target, common)
            patch = next(md.disasm(struct.pack("<Q", e.armed_qword(k)), addr))
            self.assertEqual((patch.mnemonic, int(patch.op_str.lstrip("#"), 16)), ("b", e.stub_addr(k)))
            self.assertEqual(e.armed_qword(k) >> 32, orig >> 32)                   # second word untouched
        self.assertEqual(common, e.CODE_ADDR + e.STUB_BYTES * len(e.SITES))

    def test_original_qwords_match_firmware_image(self):
        try:
            import sys
            from pathlib import Path
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
            import fw_locate
            blob = Path(fw_locate.require_partition("p09")).read_bytes()
        except Exception as exc:  # pragma: no cover - firmware not available
            self.skipTest(f"P09 image not available: {exc}")
        for name, addr, orig, _d in e.SITES:
            self.assertEqual(struct.unpack_from("<Q", blob, addr - 0x11ECF6000)[0], orig, name)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 emulator")
class EmulationTests(unittest.TestCase):
    def setUp(self):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL
        from unicorn import arm64_const as R
        self.R = R
        self.uc = uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for a, n in ((0x11E5B0000, 0x10000), (0x11E660000, 0x20000), (0x116AEA000, 0x1000),
                     (0x11EE24000, 0x1000), (0x11EE2A000, 0x1000), (0x11EE5D000, 0x1000),
                     (0x20000000, 0x40000), (0x30000000, 0x1000)):
            uc.mem_map(a, n, UC_PROT_ALL)
        uc.mem_write(e.CODE_ADDR, e.CODE)
        self.set_flag(0)
        uc.mem_write(0x30000100, struct.pack("<QQ", 0x1122334455667788, 0x99AABBCCDDEEFF00))

    def set_flag(self, v):
        self.uc.mem_write(e.REC_FLAG_ADDR, bytes([v, 0x5A, 0x5A, 0x5A]))

    def ctrl(self):
        return e.decode_ctrl(bytes(self.uc.mem_read(e.CTRL_ADDR, e.CTRL_SIZE)))

    def ring(self):
        c = self.ctrl()
        return e.decode_ring(bytes(self.uc.mem_read(e.RING_ADDR, e.RING_N * e.ENTRY)), c["written"], c["rise_pos1"])

    def call(self, k, x0=0x30000000, x1=0x30000100):
        R = self.R
        regs = {i: 0x700 + i for i in range(2, 9)}
        regs.update({0: x0, 1: x1, 16: 0x1616, 17: 0x1717, 19: 0x1919, 20: 0x2020, 29: 0x2929})
        for i, v in regs.items():
            self.uc.reg_write(getattr(R, f"UC_ARM64_REG_X{i}"), v)
        self.uc.reg_write(R.UC_ARM64_REG_X30, 0x3030)
        sp0 = 0x20030000
        self.uc.reg_write(R.UC_ARM64_REG_SP, sp0)
        _n, addr, _o, displaced = e.SITES[k]
        self.uc.emu_start(e.stub_addr(k), addr + 4, count=2000)
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_PC), addr + 4)
        for i, v in regs.items():
            self.assertEqual(self.uc.reg_read(getattr(R, f"UC_ARM64_REG_X{i}")), v, f"x{i}")
        self.assertEqual(self.uc.reg_read(R.UC_ARM64_REG_X30), 0x3030)
        sp = self.uc.reg_read(R.UC_ARM64_REG_SP)
        if displaced.startswith("str x30"):                                         # str x30, [sp, #-0x10]!
            self.assertEqual(sp, sp0 - 0x10)
            self.assertEqual(struct.unpack("<Q", bytes(self.uc.mem_read(sp, 8)))[0], 0x3030)
        else:                                                                       # stp x19, x20, [sp, #-N]!
            n = int(displaced.split("#-")[1].rstrip("]!"), 16)
            self.assertEqual(sp, sp0 - n)
            self.assertEqual(struct.unpack("<QQ", bytes(self.uc.mem_read(sp, 16))), (0x1919, 0x2020))

    def test_every_site_logs_and_resumes(self):
        rec_this = 0x30000000 + 0x10 * e.SKIP_SITE
        self.uc.mem_write(rec_this + e.SKIP_OFF, struct.pack("<II", 1, 0))          # skip limit 1, count 0
        self.uc.mem_write(rec_this + e.FLAGS_OFF, bytes([0x00, 0x01, 0x02, 0x00]))  # +0x711 = 1, +0x712 = 2
        for k in range(len(e.SITES)):
            self.call(k, x0=0x30000000 + 0x10 * k)
        c = self.ctrl()
        self.assertTrue(c["flushed"])
        self.assertEqual(list(c["counts"].values()), [1] * len(e.SITES))
        r = self.ring()
        self.assertEqual([ev["site"] for ev in r["events"]], list(range(len(e.SITES))))
        self.assertEqual([ev["x0"] for ev in r["events"]], [0x30000000 + 0x10 * k for k in range(len(e.SITES))])
        self.assertTrue(all(not ev["rec"] for ev in r["events"]))
        self.assertTrue(all(ev["x1"] == 0x30000100 for ev in r["events"] if ev["site"] != e.SKIP_SITE))
        sk = r["events"][e.SKIP_SITE]
        self.assertEqual((sk["skip_limit"], sk["skip_count"], sk["skip_done"], sk["flag712"]), (1, 0, 1, 2))
        self.assertTrue(all(b["t"] > a["t"] for a, b in zip(r["events"], r["events"][1:])))
        self.assertIsNone(r["rise_index"])

    def test_clip_start_table(self):
        this = 0x30000200
        for limit, count, done in ((2, 0, 0), (2, 1, 0), (2, 2, 0), (2, 2, 1), (0, 0, 0), (3, 0, 1)):
            self.uc.mem_write(this + e.SKIP_OFF, struct.pack("<II", limit, count))
            self.uc.mem_write(this + e.FLAGS_OFF, bytes([0, done, 0, 0]))
            self.set_flag(1)
            self.call(e.SKIP_SITE, x0=this)
        self.call(0, x0=this)                                                        # other sites never add
        starts = self.ctrl()["clip_starts"]
        self.assertEqual([(c["skip_limit"], c["recording"]) for c in starts], [(2, True), (0, True)])
        self.assertLess(starts[0]["t"], starts[1]["t"])
        for _ in range(e.CLIPS_MAX + 3):                                             # capped
            self.uc.mem_write(this + e.SKIP_OFF, struct.pack("<II", 1, 0))
            self.uc.mem_write(this + e.FLAGS_OFF, bytes(4))
            self.call(e.SKIP_SITE, x0=this)
        self.assertEqual(len(self.ctrl()["clip_starts"]), e.CLIPS_MAX)

    def test_enc_start_record(self):
        self.set_flag(1)
        self.call(e.ENC_SITE, x0=0x30000040)
        es = self.ctrl()["enc_start"]
        self.assertEqual((es["count"], es["recording"], es["x0"], es["x1"]), (1, True, hex(0x30000040), hex(0x30000100)))
        self.assertEqual((es["v0"], es["v1"]), (0x1122334455667788, 0x99AABBCCDDEEFF00))
        self.assertGreater(es["t"], 0)

    def test_edge_freeze_and_reset(self):
        for _ in range(500):
            self.call(0)
        self.set_flag(1)
        for _ in range(e.FREEZE + 100):
            self.call(2)
        c = self.ctrl()
        self.assertTrue(c["frozen"])
        self.assertEqual(c["written"], 500 + e.FREEZE - 1)
        self.assertEqual(c["rise_pos1"], 501)
        r = self.ring()
        k = r["rise_index"]
        self.assertEqual(k, e.RING_N - (e.FREEZE - 1))                              # FREEZE-1 events from the edge on
        self.assertEqual((r["events"][k]["site"], r["events"][k]["rec"], r["events"][k - 1]["rec"]), (2, True, False))
        self.assertEqual(r["events"][k]["t"], c["t_rise"])
        self.assertEqual(c["counts"]["Rec.notifyFirstVsync"], e.FREEZE + 100)       # counting continues while frozen
        self.set_flag(0); self.call(0); self.set_flag(1); self.call(0)               # a later start is not recorded
        self.assertEqual((self.ctrl()["written"], self.ctrl()["rise_pos1"]), (500 + e.FREEZE - 1, 501))
        # host reset (what reset_ring writes): rise pos 0, last flag 1, after 0
        idx = self.ctrl()["written"]
        self.uc.mem_write(e.CTRL_ADDR + e.E_RISE_POS, struct.pack("<II", 0, 1))
        self.uc.mem_write(e.CTRL_ADDR, struct.pack("<II", idx, 0))
        self.call(0)                                                                 # still recording: no fake edge
        c = self.ctrl()
        self.assertEqual((c["written"], c["rise_pos1"], c["frozen"]), (idx + 1, 0, False))
        self.set_flag(0); self.call(0); self.set_flag(1); self.call(1)               # next real start
        self.assertEqual(self.ctrl()["rise_pos1"], idx + 3)


class HostWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.mem = {}
        orig = (small._camera_identity, small._read_qwords, small._read_bytes, small._write_bytes)
        small._camera_identity = lambda c: ("DC-S9", "0210")
        small._read_qwords = lambda c, a, n, fast=False: [int.from_bytes(self.get(a + 16 * i, 8), "little")
                                                          for i in range(n)]
        small._read_bytes = lambda c, a, n, fast=False: self.get(a, n)
        small._write_bytes = lambda c, a, d: self.put(a, d)

        def restore():
            (small._camera_identity, small._read_qwords, small._read_bytes, small._write_bytes) = orig
        self.addCleanup(restore)
        for _n, addr, o, _d in e.SITES:
            self.put(addr, struct.pack("<Q", o))
        self.put(small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))

    def get(self, a, n):
        return bytes(self.mem.get(a + i, 0) for i in range(n))

    def put(self, a, d):
        for i, b in enumerate(d):
            self.mem[a + i] = b

    def test_arm_status_disarm(self):
        out = e.arm(None)
        self.assertEqual(len(out["armed"]), len(e.SITES))
        st = e.status(None)
        self.assertTrue(st["code_matches"])
        self.assertEqual(set(st["sites"].values()), {"armed"})
        self.assertEqual(set(e.disarm(None).values()), {"restored"})
        self.assertEqual(set(e.status(None)["sites"].values()), {"original"})

    def test_refuses_unknown_site_bytes(self):
        self.put(e.SITES[3][1], struct.pack("<Q", 0x1234))
        with self.assertRaises(small.ProbeSafetyError):
            e.arm(None)
        self.assertEqual(self.get(e.SITES[0][1], 8), struct.pack("<Q", e.SITES[0][2]))   # nothing patched

    def test_logger_capacity_must_leave_ring_free(self):
        self.put(small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))       # logger armed
        self.put(g.CTRL_ADDR + g.C_CAP, struct.pack("<I", g.RING_CAPACITY))
        with self.assertRaises(small.ProbeSafetyError):
            e.arm(None)
        self.put(g.CTRL_ADDR + g.C_CAP, struct.pack("<I", int(236 * 500)))
        self.assertEqual(e.LOGGER_IBIS_CAP_ADDR, g.CTRL_ADDR + g.C_I_CAP)
        self.put(e.LOGGER_IBIS_CAP_ADDR, struct.pack("<I", 53382))                        # IBIS uses the whole region
        with self.assertRaises(small.ProbeSafetyError):
            e.arm(None)
        self.put(e.LOGGER_IBIS_CAP_ADDR, bytes(4))
        self.assertEqual(len(e.arm(None)["armed"]), len(e.SITES))

    def test_reset_only_when_frozen(self):
        self.put(e.CTRL_ADDR, struct.pack("<IIII", 900, 10, 501, 1))
        self.assertFalse(e.reset_ring(None))
        self.put(e.CTRL_ADDR, struct.pack("<IIII", 900, e.FREEZE, 501, 1))
        self.assertTrue(e.reset_ring(None))
        self.assertEqual(self.get(e.CTRL_ADDR, 16), struct.pack("<IIII", 900, 0, 0, 1))


if __name__ == "__main__":
    unittest.main()
