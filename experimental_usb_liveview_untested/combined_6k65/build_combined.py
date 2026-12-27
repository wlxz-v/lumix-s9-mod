# -*- coding: utf-8 -*-
"""Combined pack: gyro_ibis_logger 1.7 (MODE=6K65: 6K full height 6:5 + gyro/IBIS JSONL) + 1440x1080 "High" USB live view.

    python build_combined.py <latent-venus folder> [--check]

S9AUTO.BIN is unchanged.  S9GYRO.DAT gets one more record (16 bytes at 0x11C9C55D0), S9GYRO.CFG gets MODE=6K65.
The record carries the logger flag, so MODE=CHECK does not load it.
"""
import hashlib
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import build_pack as LV  # noqa: E402

OUT = os.path.join(HERE, "sd_root")
SOURCE = os.path.join("02_sd_autostart_packs", "gyro_ibis_logger", "sd_root")
#: the camera-tested 1.7 files
PINS = {"S9AUTO.BIN": "5454349807bf2323395db428d736cc2a8562663e24c86b30e14d6204fa012e9a", "S9GYRO.DAT": "88c685ce8fb43d7a4313fbf2094ee15f6c5aa2b532b662599ddf9eb479e07028"}
MAGIC, SECTOR, F_LOGGER = 0x32525947, 0x200, 1
PATCH_AT = 0x11C9C55D0
STOCK = struct.pack("<4I", 0xD65F03C0, 0x5280A001, 0xB9000001, 0x52807801)
PATCH = struct.pack("<4I", 0xD65F03C0, LV.TABLE[0][2], 0xB9000001, LV.TABLE[1][2])
assert [t[0] for t in LV.TABLE[:2]] == [PATCH_AT + 4, PATCH_AT + 12]


def records(dat: bytes) -> list:
    """[(destination, length, flags, data)]; checks the header and the checksum."""
    magic, size, check, _fw = struct.unpack_from("<4I", dat)
    assert magic == MAGIC and size == len(dat) - SECTOR and size % SECTOR == 0 and check == LV.fnv1a32(dat[16:])
    out = []
    for at in range(SECTOR, len(dat), SECTOR):
        dst, n, flags = struct.unpack_from("<QII", dat, at)
        out.append((dst, n, flags, dat[at + 16:at + 16 + n]))
    return out


def add_record(dat: bytes) -> bytes:
    assert not any(d < PATCH_AT + 16 and PATCH_AT < d + n for d, n, _f, _b in records(dat))
    rest = dat[16:] + (struct.pack("<QII", PATCH_AT, len(PATCH), F_LOGGER) + PATCH).ljust(SECTOR, b"\0")
    fw = struct.unpack_from("<I", dat, 12)[0]
    return struct.pack("<4I", MAGIC, len(rest) + 16 - SECTOR, LV.fnv1a32(rest), fw) + rest


def build(latent_venus: str) -> dict:
    src = {}
    for name in ("S9AUTO.BIN", "S9GYRO.DAT", "S9GYRO.CFG"):
        with open(os.path.join(latent_venus, SOURCE, name), "rb") as f:
            src[name] = f.read()
        if name in PINS and hashlib.sha256(src[name]).hexdigest() != PINS[name]:
            raise SystemExit("%s is not the camera-tested 1.7 file" % name)
    assert src["S9GYRO.CFG"].startswith(b"MODE=CHECK\r\n")
    return {"S9AUTO.BIN": src["S9AUTO.BIN"], "S9GYRO.DAT": add_record(src["S9GYRO.DAT"]),
            "S9GYRO.CFG": src["S9GYRO.CFG"].replace(b"MODE=CHECK", b"MODE=6K65", 1)}


if __name__ == "__main__":
    files = build(sys.argv[1])
    os.makedirs(OUT, exist_ok=True)
    for name, data in files.items():
        p = os.path.join(OUT, name)
        if "--check" in sys.argv:
            with open(p, "rb") as f:
                assert f.read() == data, name + " is out of date"
        else:
            with open(p, "wb") as f:
                f.write(data)
        print("%-11s %6d B  %s" % (name, len(data), hashlib.sha256(data).hexdigest()[:16]))
