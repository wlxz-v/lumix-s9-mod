# -*- coding: utf-8 -*-
"""Offline test: hook -> wrapper -> loader -> S9AUTO in a CPU emulator, on the real FW 0210 main program.

Needs unicorn, capstone, firmware/ and the State 8 kit:  python test_pack.py <latent-venus folder>
"""
import glob
import os
import struct
import sys

import build_pack as B

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(sys.argv[1], "01_state8_base"))
from kit.s9mod import bootrehearsal as br, card  # noqa: E402
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_WRITE  # noqa: E402
from unicorn import arm64_const as R  # noqa: E402

FW = open(glob.glob(os.path.join(HERE, "..", "firmware", "*compress_pr_unpacked.bin"))[0], "rb").read()
P06, HEAP, STACK, END = 0x11C336000, 0x130000000, 0x131000000, 0x132000000
X = [getattr(R, "UC_ARM64_REG_X%d" % i) for i in range(31)]
SITES = [t[0] for t in B.TABLE[:B.PATCHES]]


class Cam:
    def __init__(self, damage=None, card_init=1):
        u = self.u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        base = 0x100000000
        u.mem_map(base, 0x20000000)
        for a in (HEAP, STACK, END):
            u.mem_map(a, 0x100000)
        u.mem_write(P06, FW)
        for n, a in (("fw21-wrapper.bin", br.WRAPPER), ("fw21-loader.bin", br.LOADER)):
            u.mem_write(a, open(os.path.join(br.ARCHIVE_CARD, n), "rb").read())
        d = ((br.WRAPPER - br.HOOK_SITE) >> 2) & 0x3FFFFFF
        u.mem_write(br.HOOK_SITE, struct.pack("<I", 0x94000000 | d))
        u.mem_write(br.POINTER_SLOT, struct.pack("<Q", br.core.POINTER_STOCK_WORD))
        if damage:
            u.mem_write(damage, b"\x1f\x20\x03\xd5")
        self.files, self.writes, self.flushed = {}, [], set()
        stubs = {br.CARD_INIT: lambda a: card_init, br.CARD_READ: self.read, br.ALLOC: lambda a: HEAP, br.FREE: lambda a: 0,
                 br.PRINTF: lambda a: 0, br.SLEEP: lambda a: 0, br.ORIGINAL_ENTRY: lambda a: 0, B.WRITE_FILE: self.write}
        for a, f in stubs.items():
            u.mem_write(a, struct.pack("<I", 0xD65F03C0))
            u.hook_add(UC_HOOK_CODE, self.stub, begin=a, end=a, user_data=f)
        u.hook_add(UC_HOOK_CODE, self.ic, begin=HEAP, end=HEAP + 0xFFF)
        u.hook_add(UC_HOOK_MEM_WRITE, lambda u, t, a, n, v, d: self.writes.append((a, n, v)), begin=base, end=base + 0x1FFFFFFF)

    def cstr(self, p):
        return bytes(self.u.mem_read(p, 64)).split(b"\0")[0].decode()

    def read(self, a):
        assert self.cstr(a[0]).upper().endswith("S9AUTO.BIN"), self.cstr(a[0])
        data = B.card_bytes()[:a[2] & 0xFFFFFFFF]
        self.u.mem_write(a[1], data)
        return len(data)

    def write(self, a):
        self.files[self.cstr(a[0])] = bytes(self.u.mem_read(a[1], a[2] & 0xFFFFFFFF))
        return a[2]

    def stub(self, u, address, size, f):
        u.reg_write(X[0], f([u.reg_read(r) for r in X[:8]]) & 0xFFFFFFFFFFFFFFFF)

    def ic(self, u, address, size, _):
        w = struct.unpack("<I", u.mem_read(address, 4))[0]
        if w & ~31 == 0xD50B7520:
            self.flushed.add(u.reg_read(X[w & 31]))

    def boot(self):
        sp = STACK + 0x80000
        for i, r in enumerate(X):
            self.u.reg_write(r, 0x1000 + i)
        self.u.reg_write(R.UC_ARM64_REG_SP, sp)
        self.writes.clear()
        self.u.emu_start(br.HOOK_SITE, br.HOOK_SITE + 4, count=5_000_000)
        assert self.u.reg_read(R.UC_ARM64_REG_PC) == br.HOOK_SITE + 4, "did not return to the firmware"
        assert self.u.reg_read(R.UC_ARM64_REG_SP) == sp, "stack"
        assert [self.u.reg_read(X[i]) for i in range(19, 29)] == [0x1000 + i for i in range(19, 29)], "saved registers"
        self.code_writes = sorted(a for a, n, v in self.writes if P06 <= a < br.WRAPPER - 0x1000)
        return self

    def size(self, code):
        """Run the firmware's own size function."""
        out = STACK + 0x1000
        self.u.mem_write(out, bytes(16))
        self.u.reg_write(X[0], out); self.u.reg_write(X[1], code); self.u.reg_write(X[30], END)
        self.u.emu_start(B.SIZE_FN, END, count=1000)
        w, h, _, fps = struct.unpack("<IIIB", self.u.mem_read(out, 13))
        return w, h, fps


def main():
    data = B.card_bytes()
    assert open(B.OUT, "rb").read() == data, "sd_root is out of date"
    module = card.parse(data)
    assert not card.verify(module) and module.body == data[16:], "S9C1 header"
    for a, stock, _new in B.TABLE:
        assert struct.unpack_from("<I", FW, a - P06)[0] == stock, hex(a)
    print("ok   file header, stock words in the firmware image")

    c = Cam()
    before = [c.size(i) for i in range(9)]
    c.boot()
    after = [c.size(i) for i in range(9)]
    assert before[6] == (1280, 960, 30) and after[6] == (1440, 1080, 30), (before[6], after[6])
    assert before[:6] + before[7:] == after[:6] + after[7:], "another size changed"
    assert c.code_writes == SITES and set(SITES) <= c.flushed, (c.code_writes, c.flushed)
    assert b"RESULT 0" in c.files["a:\\S9LV.TXT"], c.files
    print("ok   cold boot: High %s -> %s, other sizes unchanged, only 2 words written" % (before[6], after[6]))
    c.boot()
    assert c.size(6) == (1440, 1080, 30) and b"RESULT 0" in c.files["a:\\S9LV.TXT"]
    print("ok   warm restart")
    for a, _s, _n in B.TABLE:
        d = Cam(damage=a).boot()
        assert not d.code_writes and b"RESULT 2" in d.files["a:\\S9LV.TXT"], hex(a)
    print("ok   each of the %d checked words, when wrong, stops it with nothing written" % len(B.TABLE))
    d = Cam(card_init=0).boot()
    assert not d.code_writes and not d.files
    print("ok   card not ready: nothing written")


main()
