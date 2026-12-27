#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for the full-height 4:3 / 6:5 experimental mode builders.

No camera and no vendor firmware image are needed. We reconstruct a synthetic
P06/P09 stock image from the checked-in compiled stock cache
(data/_mode_qwords.pkl), fill the two *inferred* 6K width sites with the
expected stock MOVZ instruction, and compile the new modes through the real
_compile_qwords preflight. This proves builder/table consistency, not that the
inferred width addresses or the encoder/VCL accept the requested geometry.
"""
import os
import pickle
import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

import mlmode_s9 as M  # noqa: E402
import mlmode_s9_fullheight_exp as E  # noqa: E402

P06_SIZE = 36_127_440
P09_SIZE = 8_257_536
EEPROM_LO = 0x10F810000
EEPROM_HI = 0x10F9163FF


def _base_stock():
    """qva -> real stock qword from the repo's compiled mode cache."""
    pkl = pickle.loads((ROOT / "data" / "_mode_qwords.pkl").read_bytes())
    return {q[0]: q[1] for q in pkl["cs6k_25p"] if not q[3]}


def _write(buf, base, va, fmt, value):
    off = va - base
    if off < 0 or off + struct.calcsize(fmt) > len(buf):
        raise AssertionError("address 0x%x outside synthetic image" % va)
    struct.pack_into(fmt, buf, off, value)


def _read(buf, base, va, fmt):
    off = va - base
    if off < 0 or off + struct.calcsize(fmt) > len(buf):
        raise AssertionError("address 0x%x outside synthetic image" % va)
    return struct.unpack_from(fmt, buf, off)[0]


def _build_synthetic(ops, with_lv=False):
    """Build fake stock partitions and compile the mode's patch plan."""
    p06 = bytearray(P06_SIZE)
    p09 = bytearray(P09_SIZE)

    # All non-scratch qwords from the verified 6K CS compile (real stock bytes),
    # plus a wider union in case the first cache only includes changed sites.
    pkl = pickle.loads((ROOT / "data" / "_mode_qwords.pkl").read_bytes())
    for rows in pkl.values():
        for qva, stock, _patched, is_scratch in rows:
            if is_scratch:
                continue
            if M.P06_BASE <= qva <= M.P06_BASE + len(p06) - 8:
                off = qva - M.P06_BASE
                if struct.unpack_from("<Q", p06, off)[0] == 0:
                    struct.pack_into("<Q", p06, off, stock)
            elif M.P09_BASE <= qva <= M.P09_BASE + len(p09) - 8:
                off = qva - M.P09_BASE
                if struct.unpack_from("<Q", p09, off)[0] == 0:
                    struct.pack_into("<Q", p09, off, stock)

    # The two inferred 6K width immediates: high dword of 0x11CA8E048 at +4.
    _write(p06, M.P06_BASE, E.P06_6K_WIDTH_A_VA, "<I", E.STOCK_WIDTH_MOVZ)
    _write(p06, M.P06_BASE, E.P06_6K_WIDTH_B_VA, "<I", E.STOCK_WIDTH_MOVZ)

    # Some Live-View addresses are absent from the no-LV cache. Seed only
    # *absent* dwords with each op's declared expected stock value. For known
    # addresses the real stock cache remains in place and is cross-checked.
    for kind, va, _val, exp in ops:
        if exp is None:
            continue
        qva = va & ~7
        if M.SCR_CTU_BASE <= qva < M.SCR_CTU_BASE + 0x1000:
            continue
        if M.P06_BASE <= va < M.P06_BASE + len(p06) - 4:
            off = va - M.P06_BASE
            cur = struct.unpack_from("<I", p06, off)[0]
            if cur == 0:
                struct.pack_into("<I", p06, off, exp)
        elif M.P09_BASE <= va < M.P09_BASE + len(p09) - 4:
            off = va - M.P09_BASE
            cur = struct.unpack_from("<I", p09, off)[0]
            if cur == 0:
                struct.pack_into("<I", p09, off, exp)
    return p06, p09


def _apply(buf, base, qwords, use_stock=False):
    for qva, stock, patched, is_scratch in qwords:
        if is_scratch:
            continue
        value = stock if use_stock else patched
        if base <= qva <= base + len(buf) - 8:
            struct.pack_into("<Q", buf, qva - base, value)


def _read_after(p06, p09, qva, fmt):
    if M.P06_BASE <= qva < M.P06_BASE + len(p06):
        return _read(p06, M.P06_BASE, qva, fmt)
    if M.P09_BASE <= qva < M.P09_BASE + len(p09):
        return _read(p09, M.P09_BASE, qva, fmt)
    raise AssertionError("non-memory address 0x%x not represented in fake image" % qva)


class FullHeightModeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stock = _base_stock()
        cls.cases = {
            "cs6k_full_43": (5280, 3968, 2688, 2592, 1440, 1080, 165, 124),
            "cs6k_full_65": (4768, 3968, 2400, 2368, 1296, 1080, 149, 124),
        }

    def _compile(self, name, with_lv=False):
        ops = E.MODES[name]["build"](with_lv)
        p06, p09 = _build_synthetic(ops, with_lv)
        q = M._compile_qwords(ops, p06, p09)
        _apply(p06, M.P06_BASE, q)
        _apply(p09, M.P09_BASE, q)
        return ops, q, p06, p09

    def test_candidate_geometry_and_alignment(self):
        for name, (w, h, w0, w1, lv_w, lv_h, aw, ah) in self.cases.items():
            with self.subTest(name=name):
                self.assertEqual(h, 3968)
                self.assertEqual(w0 + w1, w)
                self.assertEqual(w % 32, 0)
                self.assertEqual(w0 % 32, 0)
                self.assertEqual(w1 % 32, 0)
                self.assertEqual(w0 % 96, 0)  # seam defect at w0=2624, see _build_fullheight_6k
                target = 4 / 3 if "43" in name else 6 / 5
                self.assertLess(abs(w / h - target) / target, 0.0021)
                self.assertEqual(aw * h, w * ah)
                self.assertLessEqual(lv_w, 1920)
                self.assertEqual(lv_h, 1080)

    def test_compile_plan_without_live_view(self):
        for name, (w, h, w0, w1, lv_w, lv_h, _aw, _ah) in self.cases.items():
            with self.subTest(name=name):
                ops, q, _p06, _p09 = self._compile(name, False)
                self.assertEqual(len(ops), 48)
                self.assertEqual(len(q), 33)
                self.assertEqual(sum(1 for row in q if row[3]), 1)
                # The verified 6K donor's addresses must be covered.
                self.assertIn(M.ISP_CROP_BLK6_3_2_VA, {va & ~7 for _k, va, _v, _e in ops})
                # No Live-View hook writes in the default plan.
                vas = {va for _k, va, _v, _e in ops}
                self.assertNotIn(M.LV_ASPECT_16_9_VA, vas)
                self.assertNotIn(M.LV_LB_WRAP_BASE, vas)
                # EEPROM forbidden window never touched.
                self.assertFalse(any(EEPROM_LO <= va <= EEPROM_HI for _k, va, _v, _e in ops))

    def test_compile_plan_with_live_view(self):
        for name in self.cases:
            with self.subTest(name=name):
                ops, q, _p06, _p09 = self._compile(name, True)
                self.assertEqual(len(q), 55)
                self.assertEqual(sum(1 for row in q if row[3]), 1)
                self.assertTrue(any(va == M.LV_LB_WRAP_BASE for _k, va, _v, _e in ops))

    def test_geometry_writes_have_expected_alignment_and_targets(self):
        for name, (w, h, w0, w1, lv_w, lv_h, _aw, _ah) in self.cases.items():
            with self.subTest(name=name):
                _ops, q, p06, p09 = self._compile(name, False)
                self.assertEqual(_read(p06, M.P06_BASE, M.ISP_CROP_BLK6_3_2_VA, "<I"), w)
                self.assertEqual(_read(p06, M.P06_BASE, M.ISP_CROP_BLK6_3_2_VA + 4, "<I"), h)
                for va in (E.P06_6K_WIDTH_A_VA, E.P06_6K_WIDTH_B_VA):
                    got = _read(p06, M.P06_BASE, va, "<I")
                    self.assertEqual(got, M._enc_movz(0, w))
                for va in (E.P06_6K_HEIGHT_A_VA, E.P06_6K_HEIGHT_B_VA):
                    got = _read(p06, M.P06_BASE, va, "<I")
                    self.assertEqual(got, M._enc_movz(0, h))
                self.assertEqual(_read(p06, M.P06_BASE, E.P06_6K_LV_W_VA, "<I"),
                                 M._enc_movz(0, lv_w))
                self.assertEqual(_read(p06, M.P06_BASE, E.P06_6K_LV_H_VA, "<I"),
                                 M._enc_movz(0, lv_h))

    def test_hevc_descriptors_for_all_6k_rates(self):
        for name, (w, h, _w0, _w1, _lw, _lh, _aw, _ah) in self.cases.items():
            with self.subTest(name=name):
                _ops, _q, p06, p09 = self._compile(name, False)
                mb_w = w >> 4
                mb_h = (h + 15) >> 4
                for dva, slices in M.OG6K_24_25_30P_DESCS:
                    self.assertEqual(slices, 2)
                    self.assertEqual(_read_after(p06, p09, dva + 0x04, "<I"), w)
                    self.assertEqual(_read_after(p06, p09, dva + 0x08, "<I"), h)
                    self.assertEqual(_read_after(p06, p09, dva + 0x40, "<I"), mb_h // 2)
                    self.assertEqual(_read_after(p06, p09, dva + 0x48, "<I"), mb_h // 2)
                    self.assertEqual(_read_after(p06, p09, dva + 0x4C, "<I"),
                                     mb_w * (mb_h // 2))

    def test_tile_geometry_and_scratch_ctu_arrays(self):
        for name, (w, h, w0, w1, _lw, _lh, _aw, _ah) in self.cases.items():
            with self.subTest(name=name):
                _ops, _q, p06, _p09 = self._compile(name, False)
                eva, rva, wva = M.TILE_6KOG_2T_4R
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x18, "<I"), w0)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x1C, "<I"), h)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x20, "<I"), w)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x24, "<I"), h)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x38, "<I"), w0)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x40, "<I"), w1)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x44, "<I"), h)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x48, "<I"), w)
                self.assertEqual(_read(p06, M.P06_BASE, rva + 0x4C, "<I"), h)
                self.assertEqual(_read(p06, M.P06_BASE, wva + 0x00, "<I"), w0)
                self.assertEqual(_read(p06, M.P06_BASE, wva + 0x04, "<I"), h)
                self.assertEqual(_read(p06, M.P06_BASE, wva + 0x08, "<I"), w1)
                self.assertEqual(_read(p06, M.P06_BASE, wva + 0x0C, "<I"), h)
                # 6K TILE entry: changed column-count pointer, stock row pointer.
                self.assertEqual(_read(p06, M.P06_BASE, eva + 0x00, "<Q"),
                                 M.SCR_4K_COLS_VA)
                self.assertEqual(_read(p06, M.P06_BASE, eva + 0x08, "<Q"),
                                 E.TILE_6KOG_STOCK_ROWS4)
        # Scratch arrays live outside P06/P09. Recompile and inspect op values.
        for name, (w, h, w0, w1, _lw, _lh, _aw, _ah) in self.cases.items():
            ops, _q, _p06, _p09 = self._compile(name, False)
            vals = {}
            for kind, va, val, _exp in ops:
                if M.SCR_CTU_BASE <= va < M.SCR_CTU_BASE + 0x1000:
                    vals[(kind, va)] = val
            col = [vals.get(("u16", M.SCR_4K_COLS_VA + 2 * i), 0) for i in range(4)]
            self.assertEqual(col, [2, w0 // 32, 0, 0])
            # Deliberately keep the stock full-height row array untouched.
            self.assertNotIn(("u16", M.SCR_6K_ROWS4_VA), vals)

    def test_scaled_mode_separates_crop_from_output(self):
        ops, q, p06, p09 = self._compile("cs4k_full_65", False)
        r = lambda va: _read_after(p06, p09, va, "<I")
        self.assertEqual((r(M.ISP_CROP_BLK6_3_2_VA), r(M.ISP_CROP_BLK6_3_2_VA + 4)), (4768, 3968))
        for w_va, h_va in ((E.P06_6K_WIDTH_A_VA, E.P06_6K_HEIGHT_A_VA),
                           (E.P06_6K_WIDTH_B_VA, E.P06_6K_HEIGHT_B_VA)):
            self.assertEqual((r(w_va), r(h_va)), (M._enc_movz(0, 3840), M._enc_movz(0, 3200)))
        for dva, _slices in M.OG6K_24_25_30P_DESCS:
            self.assertEqual((r(dva + 4), r(dva + 8)), (3840, 3200))
            self.assertEqual((r(dva + 0x40), r(dva + 0x48), r(dva + 0x4C)), (100, 100, 240 * 100))
        eva, rva, wva = M.TILE_6KOG_2T_4R
        self.assertEqual([r(wva + i) for i in (0, 4, 8, 12)], [1920, 3200, 1920, 3200])
        self.assertEqual([r(rva + i) for i in (0x18, 0x1C, 0x20, 0x24, 0x38, 0x40, 0x44, 0x48, 0x4C)],
                         [1920, 3200, 3840, 3200, 1920, 1920, 3200, 3840, 3200])
        self.assertEqual(_read(p06, M.P06_BASE, eva, "<Q"), M.SCR_4K_COLS_VA)
        self.assertEqual(_read(p06, M.P06_BASE, eva + 8, "<Q"), M.SCR_6K_ROWS4_VA)
        vals = {va: val for kind, va, val, _exp in ops if kind == "u16"}
        self.assertEqual([vals[M.SCR_4K_COLS_VA + 2 * i] for i in range(3)], [2, 60, 0])
        rows = [vals[M.SCR_6K_ROWS4_VA + 2 * i] for i in range(5)]
        self.assertEqual(rows, [4, 25, 25, 25, 0])          # the 4th row is implied
        self.assertEqual(4 * 25 * 32, 3200)
        self.assertEqual(sum(1 for row in q if row[3]), 3)

    def test_48p_modes(self):
        for name, w, h, w0, level in (("cs3k_full_65_48p", 3072, 2560, 1536, None),
                                      ("cs4k_full_65_48p", 3840, 3200, 1920, 60)):
            with self.subTest(name=name):
                ops, q, p06, p09 = self._compile(name, False)
                r = lambda va: _read_after(p06, p09, va, "<I")
                for slot in M.LUT_SLOTS_APSC_4K60:
                    self.assertEqual(r(M.LUT_DRV_BASE + 4 * slot), 0x0B)
                # Timing: the row lookup must find (0x0B, 4795) -> scratch block.
                row = E.TIMING_ROW_DRV2_4795_VA
                self.assertEqual((r(row), r(row + 4)), (0x0B, 4795))
                self.assertEqual(_read(p06, M.P06_BASE, row + 8, "<Q"), E.SCR_TIM_FULL48_VA)
                vals = {va: val for _kind, va, val, _exp in ops}
                t = [vals[E.SCR_TIM_FULL48_VA + 4 * i] for i in range(10)]
                hmax, vmax, ws5 = t[2] & 0xFFFF, t[3], t[5]
                self.assertEqual(t[2] >> 16, hmax)
                self.assertAlmostEqual(t[0] * 1000 / (hmax * vmax), 48000 / 1001, places=3)
                self.assertGreaterEqual(hmax, 350)
                self.assertGreaterEqual(vmax, 4116)
                self.assertLess(ws5, vmax - 4116)
                self.assertEqual((vmax % 2, ws5 % 2), (0, 0))
                for va in M.ISP_CROP_3KOG_APSC_VAS + M.ISP_CROP_FF_16_9_VAS:
                    self.assertEqual((r(va), r(va + 4)), (4768, 3968))
                self.assertEqual((r(0x11CA8E124), r(0x11CA8E12C)),
                                 (M._enc_movz(0, w), M._enc_movz(0, h)))
                self.assertEqual((r(M.VCL_3840_A_VA), r(M.VCL_2160_A_VA)),
                                 (M._enc_movz(6, w), M._enc_movz(5, h)))
                for dva, _slices in M.UHD4K_48_50_60P_DESCS:
                    self.assertEqual((r(dva + 4), r(dva + 8)), (w, h))
                    self.assertEqual(vals.get(dva + 0x18), level)
                wva = M.TILE_4K_2T_4R[2]
                self.assertEqual([r(wva + i) for i in (0, 4, 8, 12)], [w0, h, w - w0, h])
                self.assertEqual(vals[M.SCR_4K_COLS_VA + 2], w0 // 32)
                rows = [vals[M.SCR_4K_ROWS4_VA + 2 * i] for i in range(5)]
                self.assertEqual(rows, [4] + [h // 128] * 3 + [0])
                # Scratch blocks of this plan must not overlap.
                scr = sorted((va, 2 if k == "u16" else 4, v) for k, va, v, _e in ops
                             if M.SCR_CTU_BASE <= va < M.SCR_CTU_BASE + 0x1000)
                seen = {}
                for va, size, v in scr:
                    for b in range(va, va + size):
                        self.assertEqual(seen.setdefault(b, (va, v)), (va, v))
                self.assertFalse(any(EEPROM_LO <= va <= EEPROM_HI for _k, va, _v, _e in ops))
                # Undoing the plan must give back the untouched image.
                stock = _build_synthetic(E.MODES[name]["build"](False), False)
                _apply(p06, M.P06_BASE, q, use_stock=True)
                _apply(p09, M.P09_BASE, q, use_stock=True)
                self.assertEqual((p06, p09), stock)

    def test_builder_rejects_bad_geometry(self):
        for args, crop_w in (((5280, 3968, 2624, 2656), 0),   # seam defect
                             ((3840, 3200, 1920, 1920), 0),   # not full height without a crop
                             ((3840, 3200, 1920, 1920), 5952)):   # would be stretched
            with self.assertRaises(ValueError):
                E._build_fullheight_6k(*args, 1296, 1080, False, crop_w=crop_w)

    def test_live_view_aspect_reduction(self):
        for name, (_w, _h, _w0, _w1, _lw, _lh, aw, ah) in self.cases.items():
            with self.subTest(name=name):
                ops = E.MODES[name]["build"](True)
                aspect_w = [op for op in ops if op[1] == M.LV_ASPECT_16_9_VA]
                aspect_h = [op for op in ops if op[1] == M.LV_ASPECT_16_9_VA + 4]
                self.assertEqual(len(aspect_w), 1)
                self.assertEqual(len(aspect_h), 1)
                self.assertEqual(aspect_w[0][2], aw)
                self.assertEqual(aspect_h[0][2], ah)

    def test_restore_simulation_returns_synthetic_stock(self):
        for name in self.cases:
            with self.subTest(name=name):
                _ops, q, p06, p09 = self._compile(name, False)
                # After _compile, both buffers contain the patched values.
                original = _build_synthetic(E.MODES[name]["build"](False), False)
                _apply(p06, M.P06_BASE, q, use_stock=True)
                _apply(p09, M.P09_BASE, q, use_stock=True)
                self.assertEqual(p06, original[0])
                self.assertEqual(p09, original[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
