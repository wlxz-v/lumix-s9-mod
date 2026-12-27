#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""mlmode_s9_fullheight_exp.py — [EXP·UNVERIFIED] full-height 4:3 / 6:5 from 6K Open Gate.

This is an *offline prototype*. It keeps the stock 6K Open Gate readout/timing
(5952x3968, 23.98/24/25/29.97p) and narrows only the horizontal output crop:

  * cs6k_full_43 : 5280x3968 (1.33065:1, 32-px aligned; ~4:3)
  * cs6k_full_65 : 4768x3968 (1.20161:1, 32-px aligned; ~6:5)

The 3968-row height is kept exactly. These two widths are bench candidates,
not validated camera modes. The existing cs6k_25p profile proves the 6K donor
accepts a custom HEVC crop/geometry, but it changes height only (5952x2512).
Narrowing width at full height additionally relies on two P06 width immediate
sites that no verified mode has exercised yet.

Not in the web activator, mlmood registry, or verified manifest. Default is
Live-View hooks OFF. Use --force only for a deliberate on-camera experiment;
see experimental_fullheight_untested/README.md for recovery and acceptance.
"""
import argparse
import math
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import mlmode_s9 as M  # noqa: E402
import mlprores as mp  # noqa: E402


# Layer 3 — 6K Open Gate P06 geometry immediate sites.
# The height sites are the ones verified by cs6k_25p. The width sites are their
# direct siblings (8 bytes earlier; same w0/immediate/store pattern). They are
# inferred, not yet camera-validated; preflight checks the expected stock MOVZ.
P06_6K_WIDTH_A_VA = 0x11C7844F0
P06_6K_HEIGHT_A_VA = 0x11C7844F8
P06_6K_WIDTH_B_VA = 0x11CA8E04C
P06_6K_HEIGHT_B_VA = 0x11CA8E054
P06_6K_LV_W_VA = 0x11CA8E05C
P06_6K_LV_H_VA = 0x11CA8E064

# Stock 6K Open Gate 2-column/4-row TILE row pointer (data/_mode_qwords.pkl).
# The prototype keeps the stock 3968-row height, so its row partition can stay
# untouched; only the column-count array must change for the narrower width.
TILE_6KOG_STOCK_ROWS4 = 0x11D62ECA8

# 47.95p: full-height 11-bit 1x1 readout (6064x4040, min hmax 350, min vmax 4116).
# It has the same active window as the stock 6K readout (drv 0x01).
DRV_6K_11B = 0x0B
# Its stock timing rows are 29.97/34.67/59.94p, so 47.95p needs a row. Drv 0x02
# is in no movie LUT slot, and the 100p modes already borrow its other rows.
TIMING_ROW_DRV2_4795_VA = 0x11E3F5920   # stock: drv=0x02, 4795, ptr=0x11E3EB8A0
TIMING_ROW_DRV2_4795_PTR = 0x11E3EB8A0
SCR_TIM_FULL48_VA = M.SCR_TIM_HFR120_VA
# 96e6 / (455 * 4400) = 47.952 fps. The pair is stock at 47.95p on cropped modes
# (drv 0x03, 0x07, 0x0F). Stock full-frame rows keep ws5 below vmax - min vmax
# (4400 - 4116 = 284); 260 is what drv 0x03 and 0x07 use with this pair.
TIMING_FULL48_U32 = [96000, 0, (455 << 16) | 455, 4400, 0, 260, 0, 0, 0, 0]
HEVC_LEVEL_52_MAX_LUMA = 8912896
HEVC_LEVEL_60 = 60                      # what the stock 6K descriptors use

# Stock values expected before our writes.
STOCK_WIDTH_MOVZ = M._enc_movz(0, 5952)
STOCK_HEIGHT_MOVZ = M._enc_movz(0, 3968)
STOCK_LV_W_MOVZ = M._enc_movz(0, 1620)
STOCK_LV_H_MOVZ = M._enc_movz(0, 1080)


def _build_fullheight_6k(w: int, h: int, w0: int, w1: int,
                         lv_w: int, lv_h: int, with_lv: bool,
                         crop_w: int = 0):
    """Keep the 6K Open Gate readout; narrow its ISP crop/encoder geometry.

    Without crop_w the output is the crop, 1:1, and h must be 3968. With crop_w
    the sensor crop is crop_w x 3968 and the ISP scales it down to w x h.
    calc_crop_wh takes the 6K crop straight from the crop table (0x11CBEA96C),
    so crop and output size can differ, as they do in the 3K Open Gate modes.

    w0 + w1 must equal w and both must be 32-pixel aligned because the HEVC
    TILE column table (scratch at SCR_4K_COLS_VA) records w0 // 32 CTUs.
    """
    crop_h = 3968
    if not crop_w:
        crop_w = w
        if h != crop_h:
            raise ValueError("full-height prototype must keep h=3968, got %r" % (h,))
    if not (w <= crop_w <= 5952 and h <= crop_h):
        raise ValueError("output %dx%d must not exceed crop %dx%d" % (w, h, crop_w, crop_h))
    if abs((crop_w / w) / (crop_h / h) - 1) > 0.002:
        raise ValueError("crop %dx%d would be stretched into %dx%d" % (crop_w, crop_h, w, h))
    if w > 5952 or w <= 0:
        raise ValueError("invalid width %r for 6K Open Gate" % (w,))
    if w0 + w1 != w:
        raise ValueError("tile columns %d + %d != %d" % (w0, w1, w))
    if (w % 32) or (w0 % 32) or (w1 % 32):
        raise ValueError("width and both tile columns must be 32-pixel aligned")
    if w0 % 96:
        # Camera test 2026-12-23 (P1037824.MOV, w0=2624): the right tile came out
        # 8 px late, with 8 wrong columns at the seam. Splits that work (3072,
        # 2976) are multiples of 48; 2624 is not. Probably 10-bit samples packed
        # 3 per 4 bytes (48 px = 64 bytes). With 32-px CTUs that means 96.
        raise ValueError("left tile width must be a multiple of 96: %r" % (w0,))
    if h % 32:
        # 3968 = 124 * 32; keeping this guard explicit prevents silent typos.
        raise ValueError("height must be 32-pixel aligned: %r" % (h,))
    if not (1 <= lv_w <= 1920 and 1 <= lv_h <= 1080):
        raise ValueError("unexpected Live-View dimensions %dx%d" % (lv_w, lv_h))

    g = math.gcd(w, h)
    asp_w, asp_h = w // g, h // g
    ops = []

    # Layer 2 — ISP crop: keep the 6K Open Gate block and full 3968-row height,
    # narrow only the horizontal crop inside the 3:2 sensor frame.
    ops.extend(M._crop_ops([M.ISP_CROP_BLK6_3_2_VA], crop_w, crop_h))

    # Layer 3 — P06 6K Open Gate record + Live-View geometry immediates.
    # Both record width writes are inferred siblings of the verified height
    # writes. A wrong guess fails the stock-qword assertion in _compile_qwords.
    ops.extend([
        ("u32", P06_6K_WIDTH_A_VA, M._enc_movz(0, w), STOCK_WIDTH_MOVZ),
        ("u32", P06_6K_HEIGHT_A_VA, M._enc_movz(0, h), STOCK_HEIGHT_MOVZ),
        ("u32", P06_6K_WIDTH_B_VA, M._enc_movz(0, w), STOCK_WIDTH_MOVZ),
        ("u32", P06_6K_HEIGHT_B_VA, M._enc_movz(0, h), STOCK_HEIGHT_MOVZ),
        # The stock 6K Live-View geometry is 1620x1080 (3:2). Keep height 1080
        # and use an integer width matching the target ratio (4:3 or 6:5).
        ("u32", P06_6K_LV_W_VA, M._enc_movz(0, lv_w), STOCK_LV_W_MOVZ),
        ("u32", P06_6K_LV_H_VA, M._enc_movz(0, lv_h), STOCK_LV_H_MOVZ),
    ])

    # Layer 4 — all four stock 6K Open Gate HEVC descriptors (23.98/24/25/29.97p)
    # plus the 6K 2-column/4-row TILE entry. The full-height row partition stays
    # the stock 6K one (TILE_6KOG_STOCK_ROWS4); only the 2-column width array
    # moves to scratch RAM because the tile widths change. A scaled output has
    # its own height, so its row partition goes to scratch RAM too.
    ops.extend(M._desc_ops(M.OG6K_24_25_30P_DESCS, w, h))
    ops.extend(M._tile2_ops(
        M.TILE_6KOG_2T_4R, w, h, w0, w1,
        scr_cols=M.SCR_4K_COLS_VA,
        scr_rows4=None if h == crop_h else M.SCR_6K_ROWS4_VA,
        stock_rows4=TILE_6KOG_STOCK_ROWS4 if h == crop_h else None,
    ))

    # Layer 5 — optional true-aspect Live View. The 6K Open Gate slot reaches
    # disp_letterbox_wrapper as 3:2, so use the same remap_3_2 path as cs6k_25p.
    # With with_lv=False the recording geometry is still patched, but the
    # viewfinder aspect is not promised to match the output.
    if with_lv:
        ops.extend(M._lv_aspect_ops(
            asp_w, asp_h, c4k_w=asp_w, c4k_h=asp_h,
            route_xpan=True, remap_3_2=True,
        ))
    return ops


def _build_fullheight_48p(w: int, h: int, w0: int, w1: int, crop_w: int,
                          lv_w: int, lv_h: int, with_lv: bool):
    """Full height at 47.95p on the 4K 48/50/60p path, as the 3K Open Gate modes do.

    The sensor LUT slots switch to the 11-bit full-height 1x1 readout, and the ISP
    scales crop_w x 3968 down to w x h. Only 47.95p has a timing row: the other
    rates on this path must not be selected while the mode is loaded.
    """
    crop_h = 3968
    if w0 + w1 != w or w % 32 or h % 32 or w0 % 96:
        raise ValueError("bad tile layout %d + %d for %dx%d" % (w0, w1, w, h))
    if not (w <= crop_w <= 5952 and h <= crop_h):
        raise ValueError("output %dx%d must not exceed crop %dx%d" % (w, h, crop_w, crop_h))
    if abs((crop_w / w) / (crop_h / h) - 1) > 0.002:
        raise ValueError("crop %dx%d would be stretched into %dx%d" % (crop_w, crop_h, w, h))

    ops = []
    # Layer 1: sensor mode, and its missing 47.95p timing row.
    for slot in M.LUT_SLOTS_APSC_4K60:
        ops.append(("u32", M.LUT_DRV_BASE + slot * 4, DRV_6K_11B, M.DRV_APSC_4K60))
    for i, word in enumerate(TIMING_FULL48_U32):
        ops.append(("u32", SCR_TIM_FULL48_VA + i * 4, word, None))
    ops.append(("u32", TIMING_ROW_DRV2_4795_VA, DRV_6K_11B, 0x02))
    ops.append(("u32", TIMING_ROW_DRV2_4795_VA + 4, 4795, 4795))
    ops.extend(M._ptr64_ops(TIMING_ROW_DRV2_4795_VA + 8, SCR_TIM_FULL48_VA,
                            exp=TIMING_ROW_DRV2_4795_PTR))
    # Layers 2-4: the same sites as M._build_3kog.
    ops.extend(M._crop_ops(M.ISP_CROP_3KOG_APSC_VAS + M.ISP_CROP_FF_16_9_VAS, crop_w, crop_h))
    ops.extend(M._uhd4k_code_ops(w, h, lv_w=lv_w, lv_h=lv_h))
    ops.extend(M._desc_ops(M.UHD4K_48_50_60P_DESCS, w, h))
    if w * h > HEVC_LEVEL_52_MAX_LUMA:
        for dva, _slices in M.UHD4K_48_50_60P_DESCS:
            ops.append(("u32", dva + 0x18, HEVC_LEVEL_60, None))
    ops.extend(M._tile2_ops(M.TILE_4K_2T_4R, w, h, w0, w1,
                            scr_cols=M.SCR_4K_COLS_VA, scr_rows4=M.SCR_4K_ROWS4_VA))
    ops.extend(M._tile1_2sl_ops(M.TILE_4K_1T_8R, w, h, M.SCR_4K_ROWS8_VA, n_rows=8))
    ops.extend(M._tile1_3sl_ops(M.TILE_4K_1T_6R, w, h, M.SCR_4K_ROWS6_VA))
    ops.extend(M._tile1_1sl_ops(M.TILE_4K_1T_4R, w, h, 4, M.SCR_4K_ROWS4_VA))
    if with_lv:
        g = math.gcd(w, h)
        ops.extend(M._lv_aspect_ops(w // g, h // g, route_3_2=True))
    return ops


MODES = {
    "cs3k_full_65_48p": {
        "title": ("[FAILED 2026-12-23: corrupt picture] 3K full-height 6:5 3072x2560 @ 47.95p "
                  "(11-bit 1x1 readout at hmax 455, lines cut short)"),
        "menu": "MOV · 4K (3840x2160) 47.95p 10-bit HEVC 4:2:0 — 47.95p ONLY",
        "build": lambda lv: _build_fullheight_48p(3072, 2560, 1536, 1536, 4768, 1296, 1080, lv),
    },
    "cs4k_full_65_48p": {
        "title": ("[DO NOT USE: same failed sensor timing] 4K full-height 6:5 3840x3200 @ 47.95p "
                  "(11-bit 1x1 readout at hmax 455; not recorded)"),
        "menu": "MOV · 4K (3840x2160) 47.95p 10-bit HEVC 4:2:0 — 47.95p ONLY",
        "build": lambda lv: _build_fullheight_48p(3840, 3200, 1920, 1920, 4768, 1296, 1080, lv),
    },
    "cs6k_full_43": {
        "title": ("[EXP] 6K full-height ~4:3 5280x3968 @ 24/25/29.97p "
                  "(6K Open Gate donor; width-only crop; UNVERIFIED)"),
        "menu": "MOV · 6K (5952x3968) 25p / 24p / 29.97p 10-bit HEVC 4:2:0",
        "build": lambda lv: _build_fullheight_6k(5280, 3968, 2688, 2592, 1440, 1080, lv),
    },
    "cs6k_full_65": {
        "title": ("[EXP] 6K full-height ~6:5 4768x3968 @ 24/25/29.97p "
                  "(6K Open Gate donor; width-only crop; UNVERIFIED)"),
        "menu": "MOV · 6K (5952x3968) 25p / 24p / 29.97p 10-bit HEVC 4:2:0",
        "build": lambda lv: _build_fullheight_6k(4768, 3968, 2400, 2368, 1296, 1080, lv),
    },
    "cs4k_full_65": {
        "title": ("[EXP] 4K full-height 6:5 3840x3200 @ 24/25/29.97p "
                  "(4768x3968 crop scaled down 1.24x; UNVERIFIED)"),
        "menu": "MOV · 6K (5952x3968) 25p / 24p / 29.97p 10-bit HEVC 4:2:0",
        "build": lambda lv: _build_fullheight_6k(3840, 3200, 1920, 1920, 1296, 1080, lv,
                                                 crop_w=4768),
    },
}

# Alias so experiment bookkeeping can discover this module without mistaking
# the entries for verified modes.
EXPERIMENTAL_MODES = MODES


def _selftest() -> int:
    ok = 0
    fail = 0
    try:
        p06_path, p06, p09_path, p09 = M._load_bins()
    except Exception as e:
        print("FAIL loading firmware images: %s: %s" % (type(e).__name__, e))
        print("      Put P06/P09 under firmware/ or set P06_PATH/P09_PATH (see firmware/README.md).")
        return 1
    for key, info in MODES.items():
        for lv in (False, True):
            label = "%s/%s" % (key, "LV" if lv else "noLV")
            try:
                ops = info["build"](lv)
                q = M._compile_qwords(ops, p06, p09)
                nz = sum(1 for _qva, s, p, _scr in q if s != p)
                print("PASS %-22s ops=%3d qwords=%3d changed=%3d" %
                      (label, len(ops), len(q), nz))
                ok += 1
            except Exception as e:
                print("FAIL %-22s %s: %s" % (label, type(e).__name__, e))
                fail += 1
    print("\nSELFTEST %s (%d pass, %d fail) — offline only; no camera contact" %
          ("PASS" if fail == 0 else "FAIL", ok, fail))
    return 0 if fail == 0 else 1


def _qwords(mode: str, with_lv: bool = False):
    _, p06, _, p09 = M._load_bins()
    return M._compile_qwords(MODES[mode]["build"](with_lv), p06, p09)


def cmd_install(args) -> int:
    info = MODES[args.mode]
    qwords = _qwords(args.mode, args.with_lv)
    if args.dry_run:
        print("[DRY-RUN] %s: %d qwords (%s)" % (args.mode, len(qwords), info["title"]))
        for qva, stk, pat, is_scr in qwords:
            tag = "SCR" if is_scr else ("P09" if qva >= M.P09_BASE else "P06")
            print("  [%s] 0x%x: 0x%016x -> 0x%016x" % (tag, qva, stk, pat))
        return 0
    print("!!! [EXP · UNVERIFIED] %s" % info["title"])
    print("!!! Default is Live View OFF. Stop if the camera behaves unexpectedly; "
          "remove power (battery out) to clear all RAM patches.")
    if not args.force:
        print("!!! Add --force and --port COM3 after reviewing the risks: "
              "python -X utf8 tools/mlmode_s9_fullheight_exp.py install %s --force --port COM3"
              % args.mode)
        return 2

    c, port = mp._open_console(args.port)
    try:
        M._check_camera(c, port)
        for qva, stk, pat, is_scr in qwords:
            if is_scr:
                continue
            cur = struct.unpack("<Q", mp._dq_bytes(c, qva, 8))[0]
            if cur not in (stk, pat):
                raise RuntimeError(
                    "Preflight mismatch @0x%x live=0x%016x stock=0x%016x. "
                    "Restore the previous mode / battery power-cycle first. "
                    "If this is the new width site, the inferred P06 stock MOVZ "
                    "guess needs correction before any write." % (qva, cur, stk))
        written = 0
        for qva, _stk, pat, _scr in qwords:
            mp._eq_bytes(c, qva, struct.pack("<Q", pat))
            written += 1
            if written % 20 == 0:
                print("  progress: %d/%d qwords" % (written, len(qwords)))
        # Read back every non-scratch qword plus all scratch qwords.
        probe = [q for q in qwords if not q[3]] + [q for q in qwords if q[3]]
        bad = []
        for qva, _stk, pat, _scr in probe:
            rb = struct.unpack("<Q", mp._dq_bytes(c, qva, 8))[0]
            if rb != pat:
                bad.append((qva, rb, pat))
        if bad:
            raise RuntimeError(
                "Readback mismatch %d/%d @0x%x live=0x%016x expect=0x%016x "
                "— restore or battery power-cycle." %
                (len(bad), len(probe), bad[0][0], bad[0][1], bad[0][2]))
        print("[%s] %s installed: %d qwords, readback %d OK (Live View %s)."
              % (port, args.mode, len(qwords), len(probe),
                 "ON(--with-lv)" if args.with_lv else "OFF(default)"))
        print("       Select in camera menu: %s" % info["menu"])
        print("       Switch away and back once so sensor/ISP/crop state is re-read.")
        return 0
    finally:
        try:
            c.close()
        except Exception:
            pass


def cmd_restore(args) -> int:
    qwords = _qwords(args.mode, args.with_lv)
    c, port = mp._open_console(args.port)
    try:
        M._check_camera(c, port)
        n = 0
        for qva, stk, _pat, is_scr in reversed(qwords):
            # Restore normal RAM first, then zero the scratch arrays.
            cur = struct.unpack("<Q", mp._dq_bytes(c, qva, 8))[0]
            if cur != stk:
                mp._eq_bytes(c, qva, struct.pack("<Q", stk))
                if struct.unpack("<Q", mp._dq_bytes(c, qva, 8))[0] != stk:
                    raise RuntimeError("Restore mismatch @0x%x" % qva)
                n += 1
        print("[%s] %s RESTORED TO STOCK (%d qwords restored/zeroed)."
              % (port, args.mode, n))
        return 0
    finally:
        try:
            c.close()
        except Exception:
            pass


def cmd_status(args) -> int:
    qwords = _qwords(args.mode, args.with_lv)
    c, port = mp._open_console(args.port)
    try:
        M._check_camera(c, port)
        n_pat = n_stk = n_oth = 0
        for qva, stk, pat, _scr in qwords:
            cur = struct.unpack("<Q", mp._dq_bytes(c, qva, 8))[0]
            if cur == pat:
                n_pat += 1
            elif cur == stk:
                n_stk += 1
            else:
                n_oth += 1
        print("[%s] '%s': PATCHED=%d STOCK=%d OTHER=%d (total %d qwords, Live View %s)"
              % (port, args.mode, n_pat, n_stk, n_oth, len(qwords),
                 "ON" if args.with_lv else "OFF"))
        return 0
    finally:
        try:
            c.close()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(
        description="[EXP/UNVERIFIED] DC-S9 full-height 4:3 / 6:5 prototypes from 6K Open Gate")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("selftest"); p.set_defaults(fn=lambda a: _selftest())
    p = sub.add_parser("list")
    p.set_defaults(fn=lambda a: _list_modes())
    for cname, fn in [("install", cmd_install), ("restore", cmd_restore), ("status", cmd_status)]:
        p = sub.add_parser(cname)
        p.add_argument("mode", choices=sorted(MODES))
        p.add_argument("--port", default=None)
        p.add_argument("--with-lv", action="store_true",
                       help="Also patch Live-View aspect hooks (untested; default OFF)")
        if cname == "install":
            p.add_argument("--force", action="store_true",
                           help="Required for on-camera writes; confirms experimental risk")
            p.add_argument("--dry-run", action="store_true",
                           help="Print the compiled qwords without touching the camera")
        p.set_defaults(fn=fn)
    args = ap.parse_args()
    return args.fn(args)


def _list_modes() -> int:
    for name, info in MODES.items():
        print("  %-16s : %s" % (name, info["title"]))
        print("  %-16s   Menu slot: %s" % ("", info["menu"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
