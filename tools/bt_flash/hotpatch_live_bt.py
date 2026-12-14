#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hotpatch_live_bt.py — Live RAM hotpatch for S9 /usr/pvc/bin/bt (1-shot GOT hook).

100% RAM-only (zero Flash/eMMC writes, zero battery pull required).
Patches the target BLE flash MAC address dynamically at load time via `--mac`.

Usage:
  python tools/bt_flash/hotpatch_live_bt.py --port COM4 --mac AA:BB:CC:DD:EE:FF
  python tools/bt_flash/hotpatch_live_bt.py --mac AA:BB:CC:DD:EE:FF --dry-run
"""
import argparse
import pathlib
import struct
import sys

HERE        = pathlib.Path(__file__).resolve().parent
TOOLS_DIR   = HERE.parent
PAYLOAD_BIN = HERE / "s9_bt_flash.bin"

sys.path.insert(0, str(TOOLS_DIR))
import mlconsole  # noqa: E402

STUB_VA     = 0x11E5B7400
OUT_VA      = 0x11E5B7500
MAILBOX_VA  = 0x10169F100
WAIT_FNPTR  = 0x11E0BC820
WAIT_STOCK  = 0x11CA5B780

# Compiled symbols for s9_bt_flash.bin @ 0x4027E0 (968 B)
SYM_SPAWN    = 0x4027E0
SYM_OPEN_CB  = 0x402AD4
SYM_CLOSE_CB = 0x402B14
SYM_DB_CB    = 0x402B38

# Offsets inside s9_bt_flash.bin where target BLE MAC is embedded
OFF_MAC_DATA = 0x3B8   # 6-byte raw MAC in MAC_E1[]
OFF_CMP_LO16 = 0x30C   # movz w5, #(b0 | b1<<8)
OFF_CMP_HI16 = 0x310   # movk w5, #(b2 | b3<<8), lsl #16
OFF_CMP_B45  = 0x320   # movz w5, #(b4 | b5<<8)


def parse_mac(mac_str: str) -> bytes:
    parts = mac_str.strip().replace("-", ":").split(":")
    if len(parts) != 6:
        raise ValueError(f"Invalid MAC address (expected AA:BB:CC:DD:EE:FF): {mac_str!r}")
    return bytes(int(p, 16) for p in parts)


def patch_payload_mac(payload: bytes, mac: bytes) -> bytes:
    assert len(mac) == 6
    buf = bytearray(payload)
    buf[OFF_MAC_DATA:OFF_MAC_DATA + 6] = mac
    lo16 = mac[0] | (mac[1] << 8)
    hi16 = mac[2] | (mac[3] << 8)
    b45  = mac[4] | (mac[5] << 8)
    struct.pack_into("<I", buf, OFF_CMP_LO16, 0x52800005 | (lo16 << 5))
    struct.pack_into("<I", buf, OFF_CMP_HI16, 0x72A00005 | (hi16 << 5))
    struct.pack_into("<I", buf, OFF_CMP_B45,  0x52800005 | (b45  << 5))
    return bytes(buf)


def enc_bl(from_va: int, to_va: int) -> int:
    diff = (to_va - from_va) >> 2
    assert -(1 << 25) <= diff < (1 << 25)
    return 0x94000000 | (diff & 0x03FFFFFF)


def mov64(rd: int, val: int):
    ins = [0xD2800000 | ((val & 0xFFFF) << 5) | rd]
    for hw in (1, 2, 3):
        part = (val >> (hw * 16)) & 0xFFFF
        if part:
            ins.append(0xF2800000 | (hw << 21) | (part << 5) | rd)
    return ins


def dq(con, va: int) -> int:
    a16 = va & ~0xF
    out = con.command(f"dq {a16:x} ", timeout=1.5, idle=0.12).decode("utf-8", "replace")
    m = mlconsole.DUMP_RE.search(out)
    assert m, f"dq 0x{a16:x} failed: {out!r}"
    return int(m.group(2 if (va & 8) == 0 else 3), 16)


def run_stub(con, code_words):
    raw = b"".join(struct.pack("<I", w) for w in code_words)
    padded = raw + b"\x00" * ((8 - len(raw) % 8) % 8)
    for off in range(0, len(padded), 8):
        q = struct.unpack_from("<Q", padded, off)[0]
        con.command(f"eq {STUB_VA + off:x} {q:016x}", timeout=1.0, idle=0.04)
    con.command(f"eq {WAIT_FNPTR:x} {STUB_VA:016x}", timeout=1.0, idle=0.05)
    try:
        con.command("wait", timeout=5.0, idle=0.25)
    finally:
        con.command(f"eq {WAIT_FNPTR:x} {WAIT_STOCK:016x}", timeout=1.0, idle=0.05)


def scan_q2(con, sig_off, q0, q1):
    code = []
    code.extend(mov64(9,  0x103700000))
    code.extend(mov64(10, 0x10D700000))
    code.extend(mov64(11, q0))
    code.extend(mov64(12, q1))
    code.extend(mov64(13, OUT_VA))
    code.append(0xD280000E)
    code.append(0xD2800000 | ((sig_off & 0xFFFF) << 5) | 15)
    lp = len(code)
    code.append(0x8B0F0130)
    code.append(0xF9400211)
    code.append(0xEB0B023F)
    b1 = len(code); code.append(0)
    code.append(0xF9400611)
    code.append(0xEB0C023F)
    b2 = len(code); code.append(0)
    code.append(0xF1003DDF)
    b3 = len(code); code.append(0)
    code.append(0x910005CE)
    code.append(0xF82E79A9)
    nx = len(code)
    code.append(0x91400529)
    code.append(0xEB0A013F)
    code.append(0x54000003 | (((lp - len(code)) & 0x7FFFF) << 5))
    code.append(0xF90001AE)
    code.append(0x52800000)
    code.append(0xD65F03C0)
    code[b1] = 0x54000001 | (((nx - b1) & 0x7FFFF) << 5)
    code[b2] = 0x54000001 | (((nx - b2) & 0x7FFFF) << 5)
    code[b3] = 0x5400000A | (((nx - b3) & 0x7FFFF) << 5)
    con.command(f"eq {OUT_VA:x} ffffffffffffffff", timeout=1.0, idle=0.05)
    run_stub(con, code)
    cnt = dq(con, OUT_VA)
    return [dq(con, OUT_VA + 8 * (i + 1)) for i in range(min(cnt, 15))]


def find_bss_page(con) -> int:
    code = []
    code.extend(mov64(9,  0x103700000))
    code.extend(mov64(10, 0x10D700000))
    code.extend(mov64(13, OUT_VA))
    code.append(0xD280000E)
    lp = len(code)
    code.append(0xF941D130)
    b0 = len(code); code.append(0)
    code.append(0xF941D531)
    code.append(0xCB100231)
    code.append(0xF104623F)
    b1 = len(code); code.append(0)
    code.append(0xF1003DDF)
    b2 = len(code); code.append(0)
    code.append(0x910005CE)
    code.append(0xF82E79A9)
    nx = len(code)
    code.append(0x91400529)
    code.append(0xEB0A013F)
    code.append(0x54000003 | (((lp - len(code)) & 0x7FFFF) << 5))
    code.append(0xF90001AE)
    code.append(0x52800000)
    code.append(0xD65F03C0)
    code[b0] = 0xB4000010 | (((nx - b0) & 0x7FFFF) << 5)
    code[b1] = 0x54000001 | (((nx - b1) & 0x7FFFF) << 5)
    code[b2] = 0x5400000A | (((nx - b2) & 0x7FFFF) << 5)
    con.command(f"eq {OUT_VA:x} ffffffffffffffff", timeout=1.0, idle=0.05)
    run_stub(con, code)
    cnt = dq(con, OUT_VA)
    assert cnt >= 1, "Could not find live bt .bss page (0x42B000)! Is BT enabled?"
    return dq(con, OUT_VA + 8)


def flush_ranges(con, ranges, inval_va=None):
    code = []
    for lo, hi in ranges:
        code.extend(mov64(11, lo & ~63))
        code.extend(mov64(12, (hi + 63) & ~63))
        lp = len(code)
        code.append(0xD50B7A2B)
        code.append(0x9101016B)
        code.append(0xEB0C017F)
        code.append(0x54000003 | (((lp - len(code)) & 0x7FFFF) << 5))
    if inval_va is not None:
        code.extend(mov64(13, inval_va))
        code.append(0xD50B7E2D)
    code.append(0xD5033F9F)
    code.append(0x52800000)
    code.append(0xD65F03C0)
    run_stub(con, code)


def main():
    ap = argparse.ArgumentParser(description="Live RAM hotpatch for S9 /usr/pvc/bin/bt BLE flash client")
    ap.add_argument("--port", default="COM4", help="Serial port (default: COM4)")
    ap.add_argument("--mac", required=True, help="Target BLE flash MAC address, e.g. 02:BA:66:XX:XX:XX")
    ap.add_argument("--dry-run", action="store_true", help="Validate payload & MAC patching offline only")
    args = ap.parse_args()

    mac = parse_mac(args.mac)
    raw_payload = PAYLOAD_BIN.read_bytes()
    assert len(raw_payload) <= 968, f"Payload too big: {len(raw_payload)}"
    payload = patch_payload_mac(raw_payload, mac)

    if args.dry_run:
        print(f"[DRY-RUN] Patched {len(payload)} B payload for MAC {':'.join(f'{b:02X}' for b in mac)}")
        return

    con = mlconsole.Console(args.port, trace=False)
    try:
        con.command("", timeout=0.5, idle=0.1)
        assert dq(con, WAIT_FNPTR) == WAIT_STOCK, "wait fn_ptr not stock!"

        # 1) Locate live bt text base, live COW data/got page (0x429000), and live bss page (0x42B000)
        pgs_401 = scan_q2(con, 0x890, 0x12800000D10D83FF, 0x910003FDA9007BFD)
        assert pgs_401, "bt text not found!"
        bt_base = pgs_401[0] - 0x1000

        pgs_429 = scan_q2(con, 0xA40, 0x0000000000404C58, 0x0000000000404F88)
        bt_data = None
        libc_printf = None
        for p in pgs_429:
            pf = dq(con, p + 0x1F8)
            if pf > 0x7F00000000:
                bt_data = p
                libc_printf = pf
                break
        assert bt_data is not None, f"Could not find live bt COW .got.plt page in {[hex(x) for x in pgs_429]}"

        bt_bss = find_bss_page(con)
        print("[1/4] Live bt located:")
        print(f"      text/rodata base = 0x{bt_base:09x}")
        print(f"      COW .got.plt     = 0x{bt_data:09x} (printf@got.plt = 0x{libc_printf:016x})")
        print(f"      live .bss        = 0x{bt_bss:09x} (gattc_if = 0x{dq(con, bt_bss+0x3A0):016x})")

        # 2) Write 968-byte payload into live bt + 0x27E0 (BtRadioLaw_* unused factory RF test cave)
        padded = payload + b"\x00" * ((8 - len(payload) % 8) % 8)
        print(f"[2/4] Writing {len(padded)} B payload (MAC={args.mac}) into live bt @ 0x{bt_base+0x27E0:09x} ...", flush=True)
        for off in range(0, len(padded), 8):
            q = struct.unpack_from("<Q", padded, off)[0]
            con.command(f"eq {bt_base + 0x27E0 + off:x} {q:016x}", timeout=1.0, idle=0.04)

        orig_65a0_q = dq(con, bt_base + 0x65A0)
        restored_65a0_q = (orig_65a0_q & 0xFFFFFFFF00000000) | enc_bl(0x4065A0, 0x401880)
        con.command(f"eq {bt_base + 0x65A0:x} {restored_65a0_q:016x}", timeout=1.0, idle=0.05)

        # 3) Patch btgatt_client_callbacks_t pointers
        con.command(f"eq {bt_base + 0x17B90:x} {SYM_OPEN_CB:016x}", timeout=1.0, idle=0.05)
        con.command(f"eq {bt_base + 0x17B98:x} {SYM_CLOSE_CB:016x}", timeout=1.0, idle=0.05)
        con.command(f"eq {bt_base + 0x17C68:x} {SYM_DB_CB:016x}", timeout=1.0, idle=0.05)

        # 4) Clear mailbox + save libc_printf to bt_bss+0xF10 + arm 1-shot GOT hook at bt_data+0x1F8
        for va in (MAILBOX_VA, MAILBOX_VA + 8, MAILBOX_VA + 16, MAILBOX_VA + 24):
            con.command(f"eq {va:x} 0", timeout=1.0, idle=0.05)
        con.command(f"eq {bt_bss + 0xF00:x} 0", timeout=1.0, idle=0.05)
        con.command(f"eq {bt_bss + 0xF08:x} 0", timeout=1.0, idle=0.05)
        con.command(f"eq {bt_bss + 0xF10:x} {libc_printf:016x}", timeout=1.0, idle=0.05)

        flush_ranges(con, [
            (bt_base + 0x27E0, bt_base + 0x27E0 + len(padded)),
            (bt_base + 0x65A0, bt_base + 0x65A8),
            (bt_base + 0x17B80, bt_base + 0x17C80),
            (bt_bss + 0xF00, bt_bss + 0xF20),
        ], inval_va=MAILBOX_VA)

        con.command(f"eq {bt_data + 0x1F8:x} {SYM_SPAWN:016x}", timeout=1.0, idle=0.05)
        flush_ranges(con, [(bt_data + 0x1F0, bt_data + 0x208)], inval_va=MAILBOX_VA)

        v_got = dq(con, bt_data + 0x1F8)
        print(f"[3/4] Armed 1-shot printf@got.plt = 0x{v_got:016x} (want 0x{SYM_SPAWN:016x})")
        assert v_got == SYM_SPAWN
        print("[4/4] HOTPATCH ARMED! Trigger any BT menu action (e.g. Bluetooth -> Pairing or toggle BT OFF/ON) to spawn s9_flash_thread.")
    finally:
        con.close()


if __name__ == "__main__":
    main()
