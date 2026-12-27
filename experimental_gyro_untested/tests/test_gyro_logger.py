"""Offline validation of the queued in-camera gyro + IBIS logger (real code emulated, firmware calls stubbed)."""
from __future__ import annotations

import importlib.util
import json
import math
import re
import struct
import unittest

from experimental_gyro_untested import camera_probe as small
from experimental_gyro_untested import enc_event_probe as ev
from experimental_gyro_untested import gyro_logger as g
from experimental_gyro_untested import ibis_log

HAS_UNICORN = importlib.util.find_spec("unicorn") is not None
HAS_KEYSTONE = importlib.util.find_spec("keystone") is not None
RET = struct.pack("<I", 0xD65F03C0)
SENTINEL = 0xABCD0000
REC = (0x116AEA7B4, 0x0000FF00, 0x00000300)
SKIP = 229                                    # 458 ms


def c_printf(fmt: bytes, args: list[int]) -> bytes:
    out, ai = [], 0
    for tok in re.split(rb"(%0?\d*[du])", fmt):
        m = re.fullmatch(rb"%(0?)(\d*)([du])", tok)
        if not m:
            out.append(tok)
            continue
        v = args[ai] & 0xFFFFFFFF
        ai += 1
        if m.group(3) == b"d" and v & 0x80000000:
            v -= 1 << 32
        s = str(v).encode()
        out.append(s.rjust(int(m.group(2) or 0), b"0" if m.group(1) else b" "))
    return b"".join(out)


class StaticTests(unittest.TestCase):
    def test_memory_layout(self):
        self.assertLessEqual(g.CODE_ADDR + len(g.LOGGER_CODE), g.CODE_LIMIT)
        self.assertLessEqual(g.TEXT_ADDR + g.TEXT_SIZE, ev.CODE_ADDR)
        self.assertLessEqual(g.CTRL_ADDR + g.CTRL_SIZE, g.JSON_PAGE)
        self.assertLessEqual(g.JSON_PAGE + g.JSON_PAGE_SIZE, g.RING_ADDR)
        self.assertLess(g.J_HEAD_LEN + 4 - g.J, g.JSON_PAGE_SIZE)
        for hz in (0, 125, 250, 500):
            lay = g.layout(hz)
            self.assertLessEqual(lay["end"], g.RING_END)
            self.assertGreaterEqual(lay["ibis_ring"] or g.RING_END, g.RING_ADDR + 6 * lay["capacity"])
        self.assertLessEqual(g.layout(0, 236)["end"], ev.RING_ADDR)
        for bad in ((300, None), (500, 200), (0, 1)):
            with self.assertRaises(ValueError):
                g.layout(*bad)

    def test_largest_jsonl_frame_fits_after_the_flush_mark(self):
        big = b"-268435456"
        frame = len(g.JSON_PRE) + 300 + 22 * (len(g.JSON_IMU) + 40) + 8 * (len(g.JSON_IBIS) + 40)       # 23.98 fps
        self.assertLess(g.JSON_FLUSH_AT + frame, g.TEXT_SIZE)
        self.assertGreater(len(big), 0)

    def test_header(self):
        h = g.header_for(g.T0_FRAME0, 25).decode().splitlines()
        self.assertEqual((h[0], h[-1]), ("GYROFLOW IMU LOG", "t,gx,gy,gz"))
        for line in ("orientation,xyZ", "vendor,Panasonic", "frame_readout_time,25", "frame_readout_direction,0", "tscale,0.000001"):
            self.assertIn(line, h)
        self.assertEqual(len({len(g.header_for(t)) for t in (g.T0_FRAME0, g.T0_ESTIMATE, g.T0_UNKNOWN)}), 1)
        self.assertNotIn(b"readout", g.header_for(g.T0_FRAME0))
        self.assertAlmostEqual(g.GSCALE, 4096 * 1.7453292519943295e-08, delta=1e-15)

    def test_parameters_are_checked(self):
        for kw in (dict(rec=(0, 1, 1)), dict(rec=(REC[0] + 2, 1, 1)), dict(rec=(REC[0], 1, 2)), dict(lag_ms=2000)):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                g.build_ctrl(g.layout(), **kw)
        for fps in g.FRAME_RATES:
            g.build_json_page(fps=fps, frame=(3840, 2160), crop=(5952, 3348), readout_ms=22)
        self.assertEqual(g.REC_SIGNAL, (0x116AEA800, 0xFF, 0x01))


@unittest.skipUnless(HAS_KEYSTONE, "keystone is needed to re-assemble")
class AssemblyTests(unittest.TestCase):
    def test_embedded_code_equals_assembly(self):
        self.assertEqual(g.assemble_source(), g.LOGGER_CODE)

    def test_live_branch(self):
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        ins = next(md.disasm(struct.pack("<Q", g.live_armed_qword()), g.IBIS_SITE))
        self.assertEqual((ins.mnemonic, int(ins.op_str.lstrip("#"), 16)), ("b", g.live_entry_addr(g.LOGGER_CODE)))
        tail = list(md.disasm(g.LOGGER_CODE[-8:], g.CODE_ADDR + len(g.LOGGER_CODE) - 8))
        self.assertEqual((tail[1].mnemonic, int(tail[1].op_str.lstrip("#"), 16)), ("b", g.FRAME_SITE + 4))

    def test_frame_site(self):
        self.assertEqual((ev.SITES[2][1], ev.SITES[2][2]), (g.FRAME_SITE, g.FRAME_ORIGINAL_QWORD))    # checked against the firmware image there
        self.assertEqual(g.LOGGER_CODE.count(struct.pack("<I", g.FRAME_ORIGINAL_QWORD & 0xFFFFFFFF)), 1)
        self.assertEqual(g.frame_armed_qword() >> 32, g.FRAME_ORIGINAL_QWORD >> 32)


@unittest.skipUnless(HAS_UNICORN, "unicorn is needed for the arm64 emulator")
class EmulationTests(unittest.TestCase):
    def setUp(self, ibis_hz=0, capacity_s=None, raw_files=True, **json_kw):
        from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_PROT_ALL, UC_HOOK_CODE
        from unicorn import arm64_const as R
        self.X = [getattr(R, f"UC_ARM64_REG_X{i}") for i in range(31)]
        self.SP, self.PC = R.UC_ARM64_REG_SP, R.UC_ARM64_REG_PC
        self.uc = uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for a, n in ((0x11E5B0000, 0x10000), (0x11E5C0000, 0xB6000), (0x10F825000, 0x1000), (0x10FA4C000, 0x1000), (0x116AEA000, 0x1000),
                     (0x11CBE9000, 0x1000), (0x11CB24000, 0x1000), (0x11C337000, 0x1000), (0x11CAAB000, 0x1000), (0x11C43D000, 0x1000),
                     (0x116347000, 0x1000), (0x11EE2A000, 0x1000), (0x1E009000, 0x1000), (0x20000000, 0x40000), (SENTINEL, 0x1000)):
            uc.mem_map(a, n, UC_PROT_ALL)
        self.lay = g.layout(ibis_hz, capacity_s)
        self.json_kw = json_kw
        uc.mem_write(g.CODE_ADDR, g.LOGGER_CODE)
        uc.mem_write(g.CTRL_ADDR, g.build_ctrl(self.lay, rec=REC, readout_ms=json_kw.get("readout_ms"), raw_files=raw_files))
        uc.mem_write(g.JSON_PAGE, g.build_json_page(**json_kw))
        uc.mem_write(g.DRIVE_BYTE, b"a")
        uc.mem_write(g.BIS_GLOBAL, struct.pack("<Q", g.BIS_STRUCT))
        for a in (g.JOB_POST, g.WRITE_FILE, g.APPEND_FILE, g.SPRINTF):
            uc.mem_write(a, RET)
            uc.hook_add(UC_HOOK_CODE, self._stub, begin=a, end=a)
        self.posts, self.files, self.calls = 0, {}, []
        self.on_io = lambda kind, path, n: None        # may return a forced result
        self.k = 0
        self.number(7703)
        self.set_rec(False)
        self.live()                                     # the hook has seen "not recording"

    def _stub(self, uc, address, size, user):
        a = [uc.reg_read(r) for r in self.X[:8]]
        cstr = lambda p: bytes(uc.mem_read(p, 400)).split(b"\0")[0]
        if address == g.SPRINTF:
            s = c_printf(cstr(a[1]), a[2:8]); uc.mem_write(a[0], s + b"\0"); ret = len(s)
        elif address == g.JOB_POST:
            self.posts += 1; ret = 0
            self.assertEqual((a[0], a[1], a[2], a[3]), (g.writer_addr(g.LOGGER_CODE), 0, 0, g.CTRL_ADDR + g.C_ZERO))
        else:
            kind, path, n = "write" if address == g.WRITE_FILE else "append", cstr(a[0]).decode(), a[2] & 0xFFFFFFFF
            self.assertLessEqual(n, g.TEXT_SIZE)
            ret = self.on_io(kind, path, n)
            if ret is None:
                data = bytes(uc.mem_read(a[1], n)); ret = n
                self.files[path] = (b"" if kind == "write" else self.files[path]) + data
            self.calls.append((kind, path, ret))
        for r in self.X[1:18]:
            uc.reg_write(r, 0xDEADBEEF00000000)
        uc.reg_write(self.X[0], ret & 0xFFFFFFFFFFFFFFFF)

    # ---- camera model ----
    def set_rec(self, on):
        self.rec = on
        self.uc.mem_write(REC[0], struct.pack("<I", 0x12340007 | (REC[2] if on else 0x100)))

    def number(self, file, folder=103):
        self.uc.mem_write(g.CLIPNUM_ADDR, struct.pack("<HH", folder, file))

    def _run(self, start, end, saved, sp_change=0):
        regs = {i: 0x1111 * (i + 1) for i in range(31) if i not in range(9, 18)}
        for i, v in regs.items():
            self.uc.reg_write(self.X[i], v)
        self.uc.reg_write(self.SP, 0x20010000)
        self.uc.emu_start(start, end, count=100_000)
        self.assertEqual((self.uc.reg_read(self.PC), self.uc.reg_read(self.SP)), (end, 0x20010000 - sp_change))
        for i in saved:
            self.assertEqual(self.uc.reg_read(self.X[i]), regs[i], f"x{i}")

    def live(self, n=1, valid=True):
        """n calls of the 500 Hz hook; returns the packed gyro and IBIS values fed."""
        gy, ib = [], []
        for _ in range(n):
            k = self.k; self.k += 1
            raw = (4096 * ((k * 7) % 900 - 450), -4096 * ((k * 3) % 500), 1000 * k - 99)
            pos = (128 * ((k * 5) % 3000 - 1500), -128 * ((k * 11) % 2500) + 700, 256 * (k % 700) - 9000)
            self.uc.mem_write(g.BIS_STRUCT + g.BIS_LIVE_GYRO, struct.pack("<iii", *raw))
            self.uc.mem_write(g.BIS_STRUCT + 0x2FC, struct.pack("<iii", *pos))
            self.uc.mem_write(g.BIS_STRUCT + 0x4FC, struct.pack("<I", 343003))
            self.uc.mem_write(g.BIS_GLOBAL, struct.pack("<Q", g.BIS_STRUCT if valid else 0x123))
            self._run(g.live_entry_addr(g.LOGGER_CODE), g.IBIS_RESUME, [0] + list(range(2, 9)) + list(range(18, 31)))
            self.assertEqual(self.uc.reg_read(self.X[1]), g.IBIS_SITE & ~0xFFF)
            gy.append(tuple(g.pack_sample(v) for v in raw) if valid else (0, 0, 0))
            ib.append(tuple(g.pack_sample(v, g.IBIS_SHIFT) for v in pos) if valid else (0, 0, 0))
        return gy, ib

    def frame(self, delay_ms=None):
        """One call of the per-frame hook; delay_ms places its time after the clip's first sample."""
        d = g.CTRL_ADDR + g.C_QUEUE + 64 * ((struct.unpack("<I", self.uc.mem_read(g.CTRL_ADDR + g.C_HEAD, 4))[0] - 1) % g.QUEUE)
        if delay_ms is not None:                                         # shift the clip's clock instead of the timer
            self._run(g.frame_entry_addr(g.LOGGER_CODE), g.FRAME_SITE + 4, list(range(0, 9)) + list(range(18, 31)), 0x40)
            t0 = struct.unpack("<Q", self.uc.mem_read(d + g.D_T_FIRST, 8))[0]
            self.uc.mem_write(d + g.D_FRAME, struct.pack("<Q", t0 + round(delay_ms * 24000)))
            return
        self._run(g.frame_entry_addr(g.LOGGER_CODE), g.FRAME_SITE + 4, list(range(0, 9)) + list(range(18, 31)), 0x40)
        return struct.unpack("<Q", self.uc.mem_read(d + g.D_FRAME, 8))[0]

    def tick(self, n=1):
        """n scheduler calls; a posted writer runs at once. Returns how many ran."""
        ran = 0
        for _ in range(n):
            before = self.posts
            self._run(g.CODE_ADDR, g.IMU_RESUME, list(range(0, 9)) + list(range(18, 31)), 0x50)
            if self.posts > before:
                self.writer(); ran += 1
        return ran

    def writer(self):
        for i in range(19, 30):
            self.uc.reg_write(self.X[i], 0x5000 + i)
        self.uc.reg_write(self.X[0], 0); self.uc.reg_write(self.X[30], SENTINEL); self.uc.reg_write(self.SP, 0x2003C000)
        self.uc.emu_start(g.writer_addr(g.LOGGER_CODE), SENTINEL, count=80_000_000)
        self.assertEqual((self.uc.reg_read(self.PC), self.uc.reg_read(self.SP)), (SENTINEL, 0x2003C000))
        for i in range(19, 30):
            self.assertEqual(self.uc.reg_read(self.X[i]), 0x5000 + i)

    def record(self, n, first_frame_ms=475.5):
        self.set_rec(True); data = self.live(n)
        if first_frame_ms is not None:
            self.frame(first_frame_ms)
        self.set_rec(False); self.live()
        return data

    def st(self):
        return g.decode_ctrl(bytes(self.uc.mem_read(g.CTRL_ADDR, g.C_IBS_HDR)))

    def gcsv(self, file):
        return self.files[g.expected_path(103, file)]

    # ---- one clip ----
    def test_idle_does_nothing(self):
        self.live(5); self.tick(15)
        self.assertEqual((self.posts, self.st()["waiting"], self.st()["live_calls"]), (0, [], 6))

    def test_single_clip(self):
        gy, _ = self.record(700)
        self.assertEqual(self.tick(3), 0)                              # the camera has not closed the clip yet
        self.number(7704); self.live()
        self.assertEqual(self.st()["waiting"][0]["clip"], "P1037704")
        self.assertEqual((self.tick(1), self.tick(1)), (0, 1))          # settles for two scheduler calls
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy))
        self.assertIn(b"t0=FRAME0  \n", self.gcsv(7704))
        st = self.st()
        self.assertEqual((st["clips_written"], st["last_written"], st["waiting"], st["writer_busy"], st["free_s"]), (1, "P1037704", [], False, st["capacity_s"]))
        self.assertEqual((len(self.files), self.tick(5)), (1, 0))

    def test_large_clip_is_chunked(self):
        gy, _ = self.record(4000); self.number(7704); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy))
        self.assertGreater(len(self.calls), 3)

    def test_clip_shorter_than_the_lead_in_and_mid_recording_start(self):
        gy, _ = self.record(100); self.number(7704); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy))          # kept whole, marked UNKNOWN
        self.assertIn(b"t0=UNKNOWN \n", self.gcsv(7704))
        self.setUp(ibis_hz=250)
        self.uc.mem_write(g.CTRL_ADDR + g.C_PREV_FLAG, struct.pack("<I", 2))   # armed while recording
        gy, _ = self.record(600); self.number(7704); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy, from_start=False))
        self.assertNotIn(g.expected_path(103, 7704, "JSONL"), self.files)

    def test_saturation_and_invalid_samples(self):
        self.set_rec(True); a, _ = self.live(300)
        b, _ = self.live(3, valid=False); c, _ = self.live(20); self.frame(475.5); self.set_rec(False); self.live()
        self.assertEqual(self.st()["invalid_samples"], 3)
        self.number(7704); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(a + b + c))
        self.assertIn(b"146000,0,0,0\n", self.gcsv(7704).split(b"gz\n")[1])

    def test_name_is_guessed_if_the_number_never_advances(self):
        gy, _ = self.record(400)
        self.assertEqual(self.tick(g.NAME_TIMEOUT), 0)
        self.assertTrue(self.st()["waiting"][0]["name_guessed"])
        self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy))

    # ---- first video frame ----
    def test_start_follows_the_first_frame(self):
        for ms, skip in ((503.2, 243), (525.33, 254), (475.3, 229), (1200.0, 591)):
            with self.subTest(ms=ms):
                self.setUp(ibis_hz=250, fps="23.98", frame=(3840, 2160), crop=(5952, 3348), readout_ms=20.3)
                gy, ib = self.record(1400, ms); self.number(7704); self.live()
                self.assertAlmostEqual(self.st()["waiting"][0]["first_frame_ms"], ms - 17.5, places=3)
                self.tick(2)
                lag = (round(ms * 24000) - g.FRAME_LEAD_TICKS) / 24000
                text = self.gcsv(7704)
                self.assertEqual(text, g.expected_gcsv(gy, lag_ms=lag, readout_ms=20.3))
                self.assertEqual(text.split(b"gz\n")[1].count(b"\n"), 1400 - skip)
                kw = dict(fps="23.98", frame=(3840, 2160), crop=(5952, 3348), readout_ms=20.3)
                self.assertEqual(self.files[g.expected_path(103, 7704, "JSONL")], g.expected_jsonl(gy, ib[::2], 2, lag_ms=lag, **kw))
                self.assertAlmostEqual(self.st()["last_start_delay_ms"], lag, places=3)
                self.assertTrue(self.st()["last_start_measured"])
                meta, _ = ibis_log.parse(self.files[g.expected_path(103, 7704, "IBS")])
                self.assertAlmostEqual(meta["lag_ms"], lag, places=3)

    def test_no_or_absurd_frame_signal_falls_back(self):
        for ms in (None, 1600.0):
            self.setUp(ibis_hz=250)
            gy, ib = self.record(700, ms); self.number(7704); self.live(); self.tick(2)
            self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy, measured=False))
            self.assertIn(b"t0=ESTIMATE\n", self.gcsv(7704))
            self.assertEqual(self.files[g.expected_path(103, 7704, "JSONL")], g.expected_jsonl(gy, ib[::2], 2))
            self.assertFalse(self.st()["last_start_measured"])

    def test_frame_hook_stamps_only_the_first_plausible_frame(self):
        self.frame(); self.assertEqual(self.st()["frame_calls"], 1)      # not recording: counted, nothing else
        self.set_rec(True); self.live(3)
        self.assertEqual(self.frame(), 0)                                 # too soon: the previous recording's tail
        d = g.CTRL_ADDR + g.C_QUEUE
        t0 = struct.unpack("<Q", self.uc.mem_read(d + g.D_T_FIRST, 8))[0]
        self.uc.mem_write(d + g.D_T_FIRST, struct.pack("<Q", t0 - 24_000_000))
        first = self.frame()
        self.assertGreater(first, t0)
        self.assertEqual(self.frame(), first)
        self.set_rec(False); self.live(); self.number(7704); self.live(); self.tick(2)
        self.set_rec(True); self.live()
        self.assertEqual(self.st()["waiting"][0]["first_frame_ms"], None)  # the next clip starts clean

    # ---- clips in quick succession ----
    def test_next_recording_starts_before_the_last_clip_is_saved(self):
        """P1037735/36: a 3 s gap. Neither clip may be lost or lose its start."""
        a, _ = self.record(900)
        self.number(7704); self.live(); self.tick(1)
        self.set_rec(True); b1, _ = self.live(500); self.frame(475.5)
        self.assertEqual(self.tick(20), 0)                              # nothing is written while recording
        b2, _ = self.live(600); self.set_rec(False); self.live()
        self.assertEqual([w["state"] for w in self.st()["waiting"]], ["ready", "ended"])
        self.number(7705); self.live()
        self.tick(2); self.tick(2)
        self.assertEqual((self.gcsv(7704), self.gcsv(7705)), (g.expected_gcsv(a), g.expected_gcsv(b1 + b2)))
        self.assertEqual((self.st()["clips_written"], self.st()["clips_lost"], self.st()["recordings_not_logged"]), (2, 0, 0))

    def test_restart_before_the_number_advances(self):
        a, _ = self.record(400)
        self.set_rec(True); b1, _ = self.live(50); self.frame(475.5)
        self.number(7704); b2, _ = self.live(350)                       # camera closes clip A during recording B
        self.set_rec(False); self.live(); self.number(7705); self.live()
        self.assertEqual([w["clip"] for w in self.st()["waiting"]], ["P1037704", "P1037705"])
        self.tick(4)
        self.assertEqual((self.gcsv(7704), self.gcsv(7705)), (g.expected_gcsv(a), g.expected_gcsv(b1 + b2)))

    def test_recording_that_starts_during_a_write(self):
        self.setUp(ibis_hz=250)
        a, ia = self.record(2500); self.number(7704); self.live()
        for stop_at in (1, 2, 4, 5, 7):                                 # in the GCSV, IBS and JSONL phases
            self.calls.clear()
            def io(kind, path, n, stop_at=stop_at):
                if len(self.calls) == stop_at:
                    self.set_rec(True)                                  # this call still succeeds, the next must not happen
            self.on_io = io
            self.assertEqual(self.tick(2), 1)
            self.assertEqual(len(self.calls), stop_at + 1)
            self.assertEqual((self.st()["clips_written"], len(self.st()["waiting"])), (0, 1))
            self.on_io = lambda *x: None
            self.set_rec(False)
        self.tick(2)
        self.assertEqual(self.gcsv(7704), g.expected_gcsv(a))
        self.assertEqual(self.files[g.expected_path(103, 7704, "JSONL")], g.expected_jsonl(a, ia[::2], 2))
        self.assertEqual((self.st()["interrupted_writes"], self.st()["clips_lost"]), (5, 0))

    def test_refused_files(self):
        gy, _ = self.record(400); self.number(7704); self.live()
        def refuse_while_recording(*x):
            self.set_rec(True); return -0x7FFFFFF1
        self.on_io = refuse_while_recording
        for _ in range(3 * g.MAX_FAILS):                                 # refused because of a recording: never counts
            self.assertEqual(self.tick(2), 1); self.set_rec(False)
        self.assertEqual((self.st()["clips_lost"], self.st()["failed_writes_now"], self.st()["last_error"]), (0, 0, -0x7FFFFFF1))
        self.on_io = lambda *x: -5
        self.tick(2 * (g.MAX_FAILS - 1))
        self.assertEqual((self.st()["failed_writes_now"], len(self.st()["waiting"])), (g.MAX_FAILS - 1, 1))
        self.on_io = lambda *x: None
        self.tick(2)                                                     # recovers on the last try
        self.assertEqual((self.gcsv(7704), self.st()["failed_writes_now"]), (g.expected_gcsv(gy), 0))

    def test_card_that_never_works_does_not_block_later_clips(self):
        self.record(300); self.number(7704); self.live()
        self.on_io = lambda kind, path, n: n // 2                        # short writes count as failures
        self.tick(2 * g.MAX_FAILS)
        self.assertEqual((self.st()["clips_lost"], self.st()["waiting"], self.st()["free_s"]), (1, [], self.st()["capacity_s"]))
        self.on_io = lambda *x: None
        b, _ = self.record(300); self.number(7705); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7705), g.expected_gcsv(b))

    # ---- memory ----
    def test_memory_wraps_around(self):
        self.setUp(ibis_hz=500, capacity_s=4)
        for k in range(7):
            gy, ib = self.record(1100 + 37 * k); self.number(7704 + k); self.live(); self.tick(2)
            self.assertEqual(self.gcsv(7704 + k), g.expected_gcsv(gy))
            raw = self.files[g.expected_path(103, 7704 + k, "IBS")][128:]
            self.assertEqual([struct.unpack_from("<hhh", raw, 8 * i) for i in range(len(raw) // 8)], ib)
            self.assertEqual(self.files[g.expected_path(103, 7704 + k, "JSONL")], g.expected_jsonl(gy, ib, 1))

    def test_full_memory(self):
        self.setUp(capacity_s=5)
        a, _ = self.record(1200); self.number(7704); self.live()
        b, _ = self.record(1500); self.number(7705); self.live()          # 1300 fit
        self.assertEqual([(w["samples"], w["truncated"]) for w in self.st()["waiting"]], [(1200, False), (1300, True)])
        self.record(10)                                                    # no room: turned down once, not per call
        self.assertEqual((self.st()["recordings_not_logged"], len(self.st()["waiting"])), (1, 2))
        self.tick(4)
        self.assertEqual((self.gcsv(7704), self.gcsv(7705)), (g.expected_gcsv(a), g.expected_gcsv(b[:1300])))

    def test_queue_of_eight(self):
        clips = []
        for k in range(g.QUEUE):
            clips.append(self.record(240)[0]); self.number(7704 + k); self.live()
        self.record(240); self.number(7712); self.live()
        self.assertEqual((self.st()["recordings_not_logged"], len(self.st()["waiting"])), (1, g.QUEUE))
        self.tick(2 * g.QUEUE)
        for k, gy in enumerate(clips):
            self.assertEqual(self.gcsv(7704 + k), g.expected_gcsv(gy))
        last, _ = self.record(260); self.number(7713); self.live(); self.tick(2)
        self.assertEqual(self.gcsv(7713), g.expected_gcsv(last))
        self.assertNotIn(g.expected_path(103, 7712), self.files)

    def test_other_card_slot_is_not_logged(self):
        self.uc.mem_write(g.DRIVE_BYTE, b"b"); self.record(300)
        self.assertEqual((self.st()["recordings_not_logged"], self.st()["waiting"]), (1, []))

    # ---- one file per clip ----
    def test_only_the_jsonl(self):
        for hz in (125, 250, 500):
            self.setUp(ibis_hz=hz, raw_files=False)
            gy, ib = self.record(1000); self.number(7704); self.live(); self.tick(2)
            dec = 500 // hz
            self.assertEqual(self.files, {g.expected_path(103, 7704, "JSONL"): g.expected_jsonl(gy, ib[::dec], dec)})
            self.assertEqual((self.st()["clips_written"], self.st()["last_written"], self.st()["last_start_measured"]), (1, "P1037704", True))

    def test_raw_files_stay_when_the_start_is_not_measured(self):
        self.setUp(ibis_hz=250, raw_files=False)
        for file, n, ms, exts in ((7704, 700, None, ("GCSV", "IBS", "JSONL")), (7705, 100, 475.5, ("GCSV", "IBS")), (7706, 700, 475.5, ("JSONL",))):
            self.files.clear()
            self.record(n, ms); self.number(file); self.live(); self.tick(2)
            self.assertEqual(set(self.files), {g.expected_path(103, file, e) for e in exts})
        self.setUp(raw_files=False)                                      # no IBIS logging
        gy, _ = self.record(700); self.number(7704); self.live(); self.tick(2)
        self.assertEqual(self.files, {g.expected_path(103, 7704): g.expected_gcsv(gy)})

    def test_interrupted_jsonl_is_written_again(self):
        self.setUp(ibis_hz=250, raw_files=False)
        gy, ib = self.record(2500); self.number(7704); self.live()
        self.on_io = lambda *x: self.set_rec(True) if len(self.calls) == 1 else None
        self.tick(2)
        self.assertEqual((len(self.calls), self.st()["clips_written"], len(self.st()["waiting"])), (2, 0, 1))
        self.on_io = lambda *x: None; self.set_rec(False); self.tick(2)
        self.assertEqual(self.files, {g.expected_path(103, 7704, "JSONL"): g.expected_jsonl(gy, ib[::2], 2)})

    # ---- IBIS files ----
    def test_ibis_files(self):
        for hz, kw in ((250, {}), (500, dict(fps="59.94", frame=(3840, 2160), crop=(4128, 2322), readout_ms=14.0)), (125, dict(fps="23.98"))):
            with self.subTest(hz=hz):
                self.setUp(ibis_hz=hz, **kw)
                gy, ib = self.record(1000); self.number(7704); self.live(); self.tick(2)
                self.assertEqual(self.gcsv(7704), g.expected_gcsv(gy, readout_ms=kw.get("readout_ms")))
                dec = 500 // hz
                meta, rows = ibis_log.parse(self.files[g.expected_path(103, 7704, "IBS")])
                self.assertEqual((meta["clip"], meta["samples"], meta["nominal_hz"]), ("P1037704", len(ib[::dec]), hz))
                self.assertEqual([(r.x_nm, r.y_nm) for r in rows], [(x * 128.0, y * 128.0) for x, y, _r in ib[::dec]])
                text = self.files[g.expected_path(103, 7704, "JSONL")]
                self.assertEqual(text, g.expected_jsonl(gy, ib[::dec], dec, **kw))
                self._check_jsonl(text, gy, ib, *g.FRAME_RATES[kw.get("fps", "29.97")], kw.get("readout_ms", 25.0))

    def _check_jsonl(self, text, gy, ib, num, den, readout):
        """Independent check of the meaning, from the values fed to the hook."""
        fr = [json.loads(line) for line in text.decode().splitlines()]
        self.assertGreater(len(fr), 20)
        self.assertIn("header", fr[0]); self.assertNotIn("header", fr[1])
        self.assertAlmostEqual(fr[0]["header"]["clip"]["recordFrameRate"], num / den)
        imu = [s for f in fr for s in f["frame"]["imu"]]
        times = [s["sampleTimestampUs"] for s in imu]
        self.assertEqual(set(b - a for a, b in zip(times, times[1:])), {2000})
        for i, f in enumerate(x["frame"] for x in fr):
            self.assertEqual(f["frameNumber"], i + 1)
            self.assertAlmostEqual((f["startTimestampUs"] + f["endTimestampUs"]) / 2, i * den / num * 1e6, delta=1.5)
            self.assertAlmostEqual(f["endTimestampUs"] - f["startTimestampUs"], readout * 1000)
            t = [s["sampleTimestampUs"] for s in f["ibis"]]
            self.assertEqual((len(t), t[0]), (8, f["startTimestampUs"]))
            self.assertLessEqual(max(b - a for a, b in zip(t, t[1:])) - min(b - a for a, b in zip(t, t[1:])), 1)
            for s in f["ibis"]:
                u = (s["sampleTimestampUs"] + 458_000 + 11_000) / 2000                  # position in 500 Hz samples
                lo, hi = (int(u) // 4 * 4, int(u) // 4 * 4 + 4)                          # covers every decimation
                near = ib[lo:hi + 1]
                for key, c, sign in (("shiftXNm", 0, 1), ("shiftYNm", 1, -1), ("rollAngleDegrees", 2, 1)):
                    v = sign * s[key] / (128 if c < 2 else 128e-6)
                    self.assertTrue(min(n[c] for n in near) - 1 <= v <= max(n[c] for n in near) + 1, (i, key, v, near))
        for s in imu[::37]:
            k = (s["sampleTimestampUs"] + 458_000) // 2000
            for key, v in zip(("gyroscopeX", "gyroscopeY", "gyroscopeZ"), gy[k]):
                self.assertAlmostEqual(s[key], v * 4096e-6)


class HostWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.mem = {}
        names = ("_camera_identity", "_read_qwords", "_read_bytes", "_write_bytes")
        for n in names:
            self.addCleanup(setattr, small, n, getattr(small, n))
        self.addCleanup(setattr, g, "_wait_code_flushed", g._wait_code_flushed)
        self.real_wait, self.log = g._wait_code_flushed, []
        small._camera_identity = lambda c: ("DC-S9", "0210")
        small._read_qwords = lambda c, a, n, fast=False: [int.from_bytes(self.get(a + 16 * i, 8), "little") for i in range(n)]
        small._read_bytes = lambda c, a, n, fast=False: self.get(a, n)
        small._write_bytes = lambda c, a, d: self.put(a, d)
        g._wait_code_flushed = lambda c: True
        self.originals = {small.IMU_HOOK_ADDR: small.IMU_HOOK_ORIGINAL_QWORD, g.IBIS_SITE: g.IBIS_ORIGINAL_QWORD, g.FRAME_SITE: g.FRAME_ORIGINAL_QWORD}
        for a, q in self.originals.items():
            self.put(a, struct.pack("<Q", q))

    def get(self, a, n):
        return bytes(self.mem.get(a + i, 0) for i in range(n))

    def put(self, a, d):
        self.log.append(a)
        self.mem.update({a + i: b for i, b in enumerate(d)})

    def assertOriginal(self):
        for a, q in self.originals.items():
            self.assertEqual(self.get(a, 8), struct.pack("<Q", q))

    def test_arm_status_disarm(self):
        for kw in ({}, dict(ibis_hz=250, readout_ms=25), dict(ibis_hz=250, readout_ms=25, raw_files=True)):
            out = g.arm_logger(None, **kw)
            self.assertEqual((out["armed"], out["ibis_hz"]), (True, kw.get("ibis_hz", 0)))
            st = g.logger_status(None)
            self.assertEqual((st["scheduler_hook"], st["live_hook"], st["frame_hook"], st["code_matches"], st["ibis_hz"]), ("armed", "armed", "armed", True, kw.get("ibis_hz", 0)))
            self.assertEqual(self.get(g.CTRL_ADDR + g.C_RAW, 4), struct.pack("<I", kw.get("raw_files", False)))
            self.assertLess(self.log.index(small.IMU_HOOK_ADDR), len(self.log) - 1 - self.log[::-1].index(g.IBIS_SITE))
            g.disarm_logger(None); self.assertOriginal()

    def test_live_hook_waits_for_the_flush(self):
        def put(a, d, real=self.put):
            real(a, d)
            if a == small.IMU_HOOK_ADDR and d == struct.pack("<Q", small.armed_hook_qword()):
                self.assertEqual(self.get(g.IBIS_SITE, 8), struct.pack("<Q", g.IBIS_ORIGINAL_QWORD))
                self.assertEqual(self.get(g.FRAME_SITE, 8), struct.pack("<Q", g.FRAME_ORIGINAL_QWORD))
                real(g.CTRL_ADDR + g.C_IMU, struct.pack("<I", 1))
        self.put = put; g._wait_code_flushed = self.real_wait
        g.arm_logger(None)
        g._wait_code_flushed = lambda c: False
        g.disarm_logger(None)
        with self.assertRaises(small.ProbeSafetyError):
            g.arm_logger(None)
        self.assertOriginal()

    def test_refusals(self):
        with self.assertRaises(ValueError):
            g.arm_logger(None, ibis_hz=250)                              # readout time not given
        self.assertOriginal()
        g.arm_logger(None)
        with self.assertRaises(small.ProbeSafetyError):
            g.arm_logger(None)
        self.put(g.CTRL_ADDR + g.C_HEAD, struct.pack("<I", 1)); self.put(g.CTRL_ADDR + g.C_QUEUE, struct.pack("<I", 3))
        with self.assertRaises(small.ProbeSafetyError):
            g.disarm_logger(None)                                        # a clip is waiting
        self.put(g.CTRL_ADDR + g.C_BUSY, struct.pack("<I", 1))
        with self.assertRaises(small.ProbeSafetyError):
            g.disarm_logger(None, discard=True)                          # never while writing
        self.put(g.CTRL_ADDR + g.C_BUSY, bytes(4))
        g.disarm_logger(None, discard=True); self.assertOriginal()
        for a in self.originals:
            self.setUp(); self.put(a, struct.pack("<Q", 0x42))
            for fn in (g.arm_logger, g.disarm_logger):
                with self.assertRaises(small.ProbeSafetyError):
                    fn(None)
            self.assertEqual(self.get(a, 8), struct.pack("<Q", 0x42))

    def test_event_probe_overlap(self):
        for k, (_n, addr, _o, _d) in enumerate(ev.SITES):
            self.put(addr, struct.pack("<Q", ev.armed_qword(k)))
        for kw in ({}, dict(capacity_s=236)):                             # both use the frame site
            with self.assertRaises(small.ProbeSafetyError):
                g.arm_logger(None, **kw)


if __name__ == "__main__":
    unittest.main()
