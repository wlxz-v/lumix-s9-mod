# -*- coding: utf-8 -*-
"""Build sd_root/S9AUTO.BIN: the "High" USB live view (1280x960) becomes 1440x1080.  DC-S9 FW 0210 + State 8 base.

RAM only: two immediates of the firmware's live view size table.  No flash or EEPROM access, no hooks, no allocation.
    python build_pack.py            build
    python build_pack.py --check    compare with the built file
"""
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "sd_root", "S9AUTO.BIN")

CARD_INIT, WRITE_FILE = 0x11CB2ABE0, 0x11CB245C0
SIZE_FN = 0x11C9C5510                       # (x0 = out: u32 width, u32 height, u32, u8 fps; w1 = size code)
MAX_BODY, ST_OK = 0x7E0, 0x53394700
OK, E_CARD, E_FIRMWARE, E_VERIFY, E_PHASE = 0, 1, 2, 3, 9

# (address, stock word, patched word); the first PATCHES rows are written, the rest must simply match
PATCHES = 2
TABLE = (
    (0x11C9C55D4, 0x5280A001, 0x5280B401),  # mov w1, #1280 -> #1440
    (0x11C9C55DC, 0x52807801, 0x52808701),  # mov w1, #960  -> #1080
) + tuple((a, w, w) for a, w in (
    (0x11C9C552C, 0x7100183F),              # cmp w1, #6
    (0x11C9C5530, 0x54000520),              # b.eq 0x11C9C55D4
    (0x11C9C55D8, 0xB9000001),              # str w1, [x0]
    (0x11C9C55E0, 0xB9000401),              # str w1, [x0, #4]
    (0x11C9C55E4, 0x528003C1),              # mov w1, #30
    (0x11C9C55E8, 0x39003001),              # strb w1, [x0, #0xc]
    (0x11C9C55EC, 0xD65F03C0),              # ret
))
REPORT_NAME = b"a:\\S9LV.TXT\0"
MESSAGE = b"S9LV 0.1: RESULT 0 (0 = 1440x1080 live view installed, 2 = firmware does not match, 3 = write failed)\r\n"


class Asm:
    """Just enough AArch64, with labels."""

    def __init__(self):
        self.out, self.labels, self.fix = bytearray(), {}, []

    def w(self, *words):
        for x in words:
            self.out += struct.pack("<I", x)

    def label(self, name):
        self.labels[name] = len(self.out)

    def ref(self, kind, name, reg=0):
        self.fix.append((len(self.out), kind, name, reg))
        self.w(0)

    def mov64(self, rd, v):
        for i in range(4):
            part = v >> (16 * i) & 0xFFFF
            if i == 0 or part:
                self.w((0xD2800000 if i == 0 else 0xF2800000) | i << 21 | part << 5 | rd)

    def movw(self, rd, v):
        self.w(0x52800000 | v << 5 | rd)

    def call(self, addr):
        self.mov64(16, addr)
        self.w(0xD63F0200)                  # blr x16

    def cmpi(self, rn, v):
        self.w(0x7100001F | v << 10 | rn << 5)

    def finish(self):
        for at, kind, name, reg in self.fix:
            d = self.labels[name] - at
            if kind == "adr":
                x = 0x10000000 | (d & 3) << 29 | (d >> 2 & 0x7FFFF) << 5 | reg
            elif kind == "b":
                x = 0x14000000 | (d >> 2 & 0x3FFFFFF)
            else:
                x = 0x54000000 | (d >> 2 & 0x7FFFF) << 5 | {"eq": 0, "ne": 1}[kind]
            struct.pack_into("<I", self.out, at, x)
        return bytes(self.out)


def body() -> bytes:
    a = Asm()
    a.w(0xA9BD7BFD, 0xA90153F3)             # stp x29, x30, [sp, #-0x30]! ; stp x19, x20, [sp, #0x10]
    a.movw(19, E_PHASE)
    a.cmpi(0, 2); a.ref("ne", "done")       # only at loader phase 2, like the other packs
    a.movw(19, E_CARD)
    a.call(CARD_INIT)
    a.cmpi(0, 1); a.ref("ne", "done")
    # every word must be stock, or left over from this pack, before anything is written
    a.movw(19, E_FIRMWARE)
    a.ref("adr", "table", 20); a.movw(10, len(TABLE))
    a.label("check")
    a.w(0xF940028B, 0x2941368C, 0xB940016E)  # ldr x11, [x20] ; ldp w12, w13, [x20, #8] ; ldr w14, [x11]
    a.w(0x6B0C01DF); a.ref("eq", "good")     # cmp w14, w12
    a.w(0x6B0D01DF); a.ref("ne", "report")   # cmp w14, w13
    a.label("good")
    a.w(0x91004294, 0x7100054A); a.ref("ne", "check")   # add x20, x20, #16 ; subs w10, w10, #1
    a.ref("adr", "table", 20); a.movw(10, PATCHES)
    a.label("write")
    a.w(0xF940028B, 0xB9400E8D, 0xB900016D)  # ldr x11, [x20] ; ldr w13, [x20, #12] ; str w13, [x11]
    a.w(0xD50B7E2B, 0xD5033B9F, 0xD50B752B, 0xD5033B9F, 0xD5033FDF)  # dc civac ; dsb ish ; ic ivau ; dsb ish ; isb
    a.w(0x91004294, 0x7100054A); a.ref("ne", "write")
    a.movw(19, E_VERIFY)
    a.ref("adr", "table", 20); a.movw(10, PATCHES)
    a.label("verify")
    a.w(0xF940028B, 0xB9400E8D, 0xB940016E)
    a.w(0x6B0D01DF); a.ref("ne", "report")
    a.w(0x91004294, 0x7100054A); a.ref("ne", "verify")
    a.movw(19, OK)
    a.label("report")
    a.ref("adr", "message", 1)
    a.w(0x1100C269, 0x39000029 | MESSAGE.index(b"0 (") << 10)  # add w9, w19, #'0' ; strb w9, [x1, #n]
    a.ref("adr", "name", 0); a.movw(2, len(MESSAGE))
    a.call(WRITE_FILE)
    a.label("done")
    a.mov64(0, ST_OK)
    a.w(0x0B130000, 0xA94153F3, 0xA8C37BFD, 0xD65F03C0)  # add w0, w0, w19 ; ldp ; ldp x29, x30, [sp], #0x30 ; ret
    if len(a.out) % 8:
        a.w(0)
    a.label("table")
    for row in TABLE:
        a.out += struct.pack("<QII", *row)
    a.label("name"); a.out += REPORT_NAME
    a.label("message"); a.out += MESSAGE
    a.out += bytes(-len(a.out) % 4)
    return a.finish()


def fnv1a32(data: bytes) -> int:
    h = 0x811C9DC5
    for b in data:
        h = (h ^ b) * 0x01000193 & 0xFFFFFFFF
    return h


def card_bytes() -> bytes:
    b = body()
    assert len(b) <= MAX_BODY, len(b)
    return b"S9C1" + struct.pack("<III", len(b), fnv1a32(b), 0x210) + b


if __name__ == "__main__":
    data = card_bytes()
    if "--check" in sys.argv:
        with open(OUT, "rb") as f:
            same = f.read() == data
        print("up to date" if same else "OUT OF DATE")
        sys.exit(not same)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "wb") as f:
        f.write(data)
    print("S9AUTO.BIN %d B, body %d / %d B" % (len(data), len(data) - 16, MAX_BODY))
