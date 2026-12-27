"""Offline regression checks. Run directly with Python without -O."""

import hashlib
import struct
from unittest import TestCase

import open_gate as s
from unicorn import UC_ARCH_ARM64, UC_MODE_ARM, Uc
from unicorn.arm64_const import (
    UC_ARM64_REG_LR,
    UC_ARM64_REG_PC,
    UC_ARM64_REG_SP,
    UC_ARM64_REG_X0,
    UC_ARM64_REG_X1,
    UC_ARM64_REG_X20,
    UC_ARM64_REG_X22,
    UC_ARM64_REG_X24,
    UC_ARM64_REG_X25,
    UC_ARM64_REG_X27,
)

if not __debug__:
    raise SystemExit("Run these checks without Python optimization")

raises = TestCase().assertRaises
template, records = s.fixed_layout()
assert (
    hashlib.sha256(template).hexdigest() == "f8691dcbc797ec2380270575f0571af4a08d7ab5e20f182147b8183eb174b75a"
)
plan = b"".join(struct.pack("<QI", va, len(old)) + old + new for va, old, new, _ in records)
assert hashlib.sha256(plan).hexdigest() == "fa667cc94aaab123fea4d8c5bfec7e5cc53a4ef1394c94e13b9178510998255c"
quality = template[s.OG_LIST : s.OG_LIST + 138 * 12]
# Digest of the filtered and reordered FW 0210 list, including its terminator.
assert (
    hashlib.sha256(quality).hexdigest() == "688b40e25dcbea0bf3421bc5431ed69b18df610d1607a94f58c4ad1dc9dcc7dc"
)
rows = list(struct.iter_unpack("<III", quality))
assert [q for q, f, t in rows if (f, t) == (9, 0)][:4] == [0x1DB, 0x1D4, 0x1D8, 0x1E6]
assert not {0x1D7, 0x1DD, 0x1E2, 0x1E0, 0x1E5}.intersection(q for q, _, _ in rows)
print("PASS: verified image and firmware records and three menu entries in descending order")


class Rehearsal:
    """In-memory adapter with fault injection."""

    def __init__(self):
        self.mem = {}
        self.events = []
        self.fail_at = None
        self.ready = True
        self.model = ("DC-S9", "0210")

    def read(self, va, n):
        data = self.mem[va]
        assert len(data) == n
        return data

    def write(self, va, data):
        assert self.ready
        self.events.append(va)
        self.mem[va] = data
        if len(self.events) == self.fail_at:
            raise OSError("simulated lost acknowledgement")

    def sync(self, va, n):
        assert va in self.mem and len(self.mem[va]) == n

    def identity(self):
        return self.model

    def quiescent(self):
        return self.ready


def test_hooks(memory):
    """Execute the published instructions against synthetic state, stopping at firmware boundaries."""
    u = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
    pages = set()

    def put(a, b):
        for page in range(a & ~4095, a + len(b), 4096):
            if page not in pages:
                u.mem_map(page, 4096)
                pages.add(page)
        u.mem_write(a, b)

    for va, data in memory.items():
        put(va, data)
    out, stack, end = 0x100000, 0x201000, 0x300000
    put(stack - 4096, bytes(4096))
    put(out, bytes(512))
    put(0x11652999A, b"\0")
    put(0x116527E42, b"\x09")

    def run(start, stop, x0, x1):
        for reg, val in [
            (UC_ARM64_REG_SP, stack),
            (UC_ARM64_REG_LR, end),
            (UC_ARM64_REG_X0, x0),
            (UC_ARM64_REG_X1, x1),
        ]:
            u.reg_write(reg, val)
        u.emu_start(start, stop, count=300)
        assert u.reg_read(UC_ARM64_REG_PC) == stop
        return u.reg_read(UC_ARM64_REG_X0)

    # Model the firmware compact visibility predicate, then stop at the
    # native descriptor finalizer and split renderer.
    put(0x11E8A38C0, struct.pack("<II", 0x52800020, 0xD65F03C0))  # true, ret
    for layout in (0, 64):
        for qid, size in [(0x1DB, 0x3D39), (0x1D4, 0x3D3C), (0x1D8, 0x46B2)]:
            u.reg_write(UC_ARM64_REG_X22, qid)
            run(0x11E8ACB1C, 0x11E8ACCB0, layout, 0)
            assert u.reg_read(UC_ARM64_REG_X27) == size
            assert u.reg_read(UC_ARM64_REG_X20) == 0x4358
            assert u.reg_read(UC_ARM64_REG_X24) == 8
        u.reg_write(UC_ARM64_REG_X22, 0x1F1)
        run(0x11E8ACB1C, 0x11E8ACB20 if layout else 0x11E8ACB58, layout, 0)
    for badge, fmt, dest in [(0, 0x4357, 0x11E8ACEDC), (0, 0, 0x11E8ACE30),
                             (0x2833, 0, 0x11E8ACE88)]:
        u.reg_write(UC_ARM64_REG_X20, badge)
        u.reg_write(UC_ARM64_REG_X25, fmt)
        run(0x11E8ACE84, dest, 0, 0)
    print("PASS: live-view fields, stock layout selection and blank fallback")

    aspect = 0x11C99C890
    run(aspect, aspect + 4, 0x1E6, 0)
    for profile in s.OG_PROFILES:
        idx, qid, *_ = profile
        w, h, _, kbps = profile[8:]
        assert run(aspect, end, qid, 0) == 0x200
        put(0x11652892A, struct.pack("<H", qid))
        for site in (
            [0x11CA8E04C],
            [0x11CA8E04C, 0x11C784368],
            [0x11CA8E04C, 0x11C7842C8],
        )[idx - 1]:
            put(out, bytes(4))
            assert run(site, site + 12, 0, out) == h
            assert u.mem_read(out, 4) == struct.pack("<I", w)
        put(out + 0x2C, struct.pack("<HH", w, h))
        for off, val in [(0x30, 22), (0x34, 1), (0x50, 3), (0x5C, 2), (0x180, kbps)]:
            put(out + off, struct.pack("<I", val))
        run(s.SIXK_SITE, 0x11F0455D0, out, 0)
        put(out + 0x180, struct.pack("<I", kbps + 1))
        run(s.SIXK_SITE, 0x11F045364, out, 0)
    print("PASS: ARM64 aspect, geometry, classifier and fallback branches")


def test_fixed():
    image = template
    assert len(records) == 40 and len(image) == 6864
    with raises(ValueError):
        s.FixedGate(image)
    before = b"\xfb" + b"\xff" * (len(image) - 1)
    fixed = s.FixedGate(before)
    camera = Rehearsal()
    camera.mem = {addr: old for addr, old, _, _ in fixed.plan}
    initial_state = camera.mem.copy()
    for model in [("DC-S9", "0200"), ("DC-S5", "0210")]:
        camera.model = model
        with raises(RuntimeError):
            fixed.apply(camera)
    camera.model = ("DC-S9", "0210")
    camera.ready = False
    with raises(RuntimeError):
        fixed.apply(camera)
    camera.ready = True
    camera.mem[s.FIXED_BASE] = bytes(len(image))
    with raises(RuntimeError):
        fixed.apply(camera)
    assert not camera.events
    camera.mem = initial_state.copy()
    assert fixed.apply(camera) == "active"
    active_state = camera.mem.copy()
    test_hooks(active_state)
    writes = camera.events.copy()
    assert len(writes) == 40 and writes[0] == s.FIXED_BASE
    assert writes[-12:] == [v for v, _, _, name in records if name in ("alli_add", "prores_add")]
    assert fixed.apply(camera) == "active" and camera.events == writes
    assert fixed.apply(camera, restore=True) == "stock"
    assert camera.mem == initial_state and camera.events == writes + writes[::-1]

    class Conflict(Rehearsal):
        def write(self, va, data):
            super().write(va, data)
            if len(self.events) == 1:
                self.mem[writes[1]] = active_state[writes[1]]

    other = Conflict()
    other.mem = initial_state.copy()
    with raises(RuntimeError):
        fixed.apply(other)
    assert other.events == [s.FIXED_BASE, s.FIXED_BASE]
    assert other.mem == {**initial_state, writes[1]: active_state[writes[1]]}

    for restore, start in [(False, initial_state), (True, active_state)]:
        for n in range(1, len(writes) + 1):
            camera.events.clear()
            camera.fail_at = n
            with raises(OSError):
                fixed.apply(camera, restore=restore)
            assert camera.mem == start
        camera.mem = active_state.copy()
    print("PASS: fixed image, direct branches, pointer order, restore and 80 rollback cases")


test_fixed()
