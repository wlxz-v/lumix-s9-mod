# -*- coding: utf-8 -*-
"""Runs gyro_ibis_logger's own test suite with the combined S9GYRO.DAT, then the live view checks.

    python test_combined.py <latent-venus folder> [base|combined] [test class ...]

Needs unicorn, capstone and firmware/.  No assembler: the pack's machine code is taken from its camera-tested files.
"base" runs the suite on the unmodified files, for comparison.
"""
import glob
import json
import os
import struct
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_combined as C  # noqa: E402

del sys.modules["build_pack"]        # the gyro pack has a module of the same name
VENUS = os.path.abspath(sys.argv[1])
KIND = sys.argv[2] if len(sys.argv) > 2 else "combined"
PACK = os.path.join(VENUS, "02_sd_autostart_packs", "gyro_ibis_logger")
sys.path[:0] = [os.path.join(PACK, "tests"), os.path.join(PACK, "src")]


def load(*p):
    with open(os.path.join(*p), "rb") as f:
        return f.read()


import extension  # noqa: E402
import layout as L  # noqa: E402
import s9auto_gyro as loader  # noqa: E402
import supervisor  # noqa: E402

SIZES = {s["name"]: s["size"] for s in json.loads(load(PACK, "build_manifest.json"))["segments"]}
IMAGE = {}
for dst, n, _f, data in C.records(load(PACK, "sd_root", "S9GYRO.DAT")):
    IMAGE.update(zip(range(dst, dst + n), data))
AUTO = load(PACK, "sd_root", "S9AUTO.BIN")
cut = {n: bytes(IMAGE[a + i] for i in range(SIZES[n])) for n, a in (("supervisor", L.SUP_CODE), ("extension", L.EXT_CODE))}
supervisor.code = lambda: cut["supervisor"]
extension.code = lambda: cut["extension"]
loader.body = lambda: AUTO[16:]
loader.card_bytes = lambda: AUTO

import camera_model as M  # noqa: E402  (its build() must reproduce the committed files from the cut-out code)
assert M.FILES["S9GYRO.DAT"] == load(PACK, "sd_root", "S9GYRO.DAT")

PAGE = 0x11C9C5000
FW = load(glob.glob(os.path.join(HERE, "..", "..", "firmware", "*compress_pr_unpacked.bin"))[0])[PAGE - 0x11C336000:][:0x1000]
init, stray = M.Camera.__init__, M.Camera._stray


def new_init(self, *a, **k):
    self.lv = []
    init(self, *a, **k)
    self.uc.mem_map(PAGE, 0x1000)
    self.uc.mem_write(PAGE, FW)
    self.uc.mem_map(0x116523000, 0x1000)             # the size function reads one word of the camera's state


def new_stray(self, uc, access, address, size, value, user):
    if C.PATCH_AT <= address < C.PATCH_AT + 16:
        self.lv.append((address, size))              # judged by the live view tests
    else:
        stray(self, uc, access, address, size, value, user)


M.Camera.__init__, M.Camera._stray = new_init, new_stray
if KIND == "combined":
    M.FILES["S9GYRO.DAT"] = load(C.OUT, "S9GYRO.DAT")

import test_gyro_ibis_logger_pack as T  # noqa: E402
from unicorn import arm64_const as R  # noqa: E402


def sizes(cam):
    out = []
    for code in range(9):
        at = M.STACK + 0x100
        cam.uc.mem_write(at, bytes(16))
        for r, v in ((cam.X[0], at), (cam.X[1], code), (cam.X[30], M.SENTINEL)):
            cam.uc.reg_write(r, v)
        cam.uc.reg_write(R.UC_ARM64_REG_PC, C.LV.SIZE_FN)
        cam._go(C.LV.SIZE_FN, M.SENTINEL, M.STACK + 0x20000, 1000)
        w, h, _x, fps = struct.unpack("<IIIB", cam.rd(at, 13))
        out.append((w, h, fps))
    return out


class LiveView(unittest.TestCase):
    CARD = {n: load(C.OUT, n) for n in ("S9AUTO.BIN", "S9GYRO.DAT", "S9GYRO.CFG")}

    def test_files(self):
        self.assertEqual(self.CARD, C.build(VENUS))
        old, new = (C.records(d) for d in (load(PACK, "sd_root", "S9GYRO.DAT"), self.CARD["S9GYRO.DAT"]))
        self.assertEqual(new, old + [(C.PATCH_AT, 16, 1, C.PATCH)])
        self.assertEqual(FW[C.PATCH_AT - PAGE:][:16], C.STOCK)

    def test_card_as_installed(self):
        """The three card files: 6:5 mode, logger and live view together, then a clip, then a warm restart."""
        cam = M.Camera(None, files=self.CARD)
        before = sizes(cam)
        self.assertEqual(before[6], (1280, 960, 30))
        cam.boot()
        self.assertEqual(cam.loader_result, T.OK)
        want = before[:6] + [(1440, 1080, 30)] + before[7:]
        self.assertEqual(sizes(cam), want)
        self.assertEqual((sum(n for _a, n in cam.lv), cam.rd(C.PATCH_AT, 16)), (16, C.PATCH))
        self.assertIn(C.PATCH_AT & ~63, cam.flushed)
        cam.tick(10)
        self.assertEqual(cam.video(L.M_6K65), (0, len(L.video_words(L.M_6K65))))
        self.assertEqual(cam.sites(), ["armed"] * 3)
        cam.boot()
        self.assertEqual((cam.loader_result, sizes(cam)), (T.OK, want))

    def test_check_mode_and_bad_data_leave_it_stock(self):
        bad = bytearray(self.CARD["S9GYRO.DAT"])
        bad[-1] ^= 1
        for cfg, files in (("CHECK", {"S9GYRO.DAT": self.CARD["S9GYRO.DAT"]}), ("6K65", {"S9GYRO.DAT": bytes(bad)})):
            cam = M.Camera(cfg, files=files).boot()
            self.assertEqual((cam.lv, cam.rd(C.PATCH_AT, 16)), ([], C.STOCK))


if __name__ == "__main__":
    for name in dir(T):
        if isinstance(getattr(T, name), type) and issubclass(getattr(T, name), unittest.TestCase):
            globals()[name] = getattr(T, name)
    unittest.main(argv=[sys.argv[0]] + sys.argv[3:], warnings="ignore")
