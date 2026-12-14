#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hook_shutter_ble_flash.py — Minimal 56-byte zero-delay S9 shutter -> BLE flash sync hook.
Hooks P06 @ 0x11CBFF970 -> 0x11E5B7000 (100% RAM-only, supports --restore).
"""
import argparse
import pathlib
import struct
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import mlconsole  # noqa: E402
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM  # noqa: E402

HOOK_VA    = 0x11CBFF970   # bl #0x11CC29700
ORIG_VA    = 0x11CC29700
TRAMP_VA   = 0x11E5B7000   # Whitelisted Scratch RAM
MAILBOX_VA = 0x10169F100   # Shared DDR mailbox (+0x0C = trigger_seq)


def enc_bl(pc: int, target: int) -> int:
    diff = target - pc
    assert diff % 4 == 0 and -(1 << 27) <= diff < (1 << 27), f"BL out of range: {diff:#x}"
    return 0x94000000 | ((diff >> 2) & 0x03FFFFFF)


def mov64(rd: int, val: int):
    ins = [0xD2800000 | ((val & 0xFFFF) << 5) | rd]
    for hw in (1, 2, 3):
        part = (val >> (hw * 16)) & 0xFFFF
        if part:
            ins.append(0xF2800000 | (hw << 21) | (part << 5) | rd)
    return ins


def build_trampoline() -> bytes:
    code = []
    code.append(0xA9BF7BFD)               # stp x29, x30, [sp, #-16]!
    code.extend(mov64(9, MAILBOX_VA))     # x9 = 0x10169F100
    code.append(0xD50B7E29)               # dc civac, x9
    code.append(0xD5033F9F)               # dsb sy
    code.append(0xB9400D2A)               # ldr w10, [x9, #0xc]  (trigger_seq)
    code.append(0x1100054A)               # add w10, w10, #1
    code.append(0xB9000D2A)               # str w10, [x9, #0xc]
    code.append(0xD50B7E29)               # dc civac, x9
    code.append(0xD5033F9F)               # dsb sy
    code.append(enc_bl(TRAMP_VA + len(code) * 4, ORIG_VA))
    code.append(0xA8C17BFD)               # ldp x29, x30, [sp], #16
    code.append(0xD65F03C0)               # ret
    raw = b"".join(struct.pack("<I", w) for w in code)
    md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
    print(f"=== Verified Shutter->BLE Trigger Trampoline ({len(raw)} B @ 0x{TRAMP_VA:09x}) ===")
    for ins in md.disasm(raw, TRAMP_VA):
        print(f"  0x{ins.address:09x}: {ins.mnemonic:8s} {ins.op_str}")
    return raw


def dq(con, va: int) -> int:
    a16 = va & ~0xF
    out = con.command(f"dq {a16:x} ", timeout=1.5, idle=0.12).decode("utf-8", "replace")
    m = mlconsole.DUMP_RE.search(out)
    assert m, f"dq 0x{a16:x} failed: {out!r}"
    return int(m.group(2 if (va & 8) == 0 else 3), 16)


def main():
    ap = argparse.ArgumentParser(description="Minimal 56B S9 shutter -> BLE flash sync hook")
    ap.add_argument("--port", default="COM4", help="Serial port (default: COM4)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()

    raw = build_trampoline()
    if args.dry_run:
        return

    orig_insn = enc_bl(HOOK_VA, ORIG_VA)
    new_insn  = enc_bl(HOOK_VA, TRAMP_VA)

    con = mlconsole.Console(args.port, trace=False)
    try:
        con.command("", timeout=0.5, idle=0.1)
        q_cur = dq(con, HOOK_VA)
        cur_lo = q_cur & 0xFFFFFFFF
        print(f"[PREFLIGHT] 0x{HOOK_VA:09x} cur=0x{cur_lo:08x} (stock=0x{orig_insn:08x}, hooked=0x{new_insn:08x})")
        assert cur_lo in (orig_insn, new_insn), f"Unexpected insn at 0x{HOOK_VA:09x}: 0x{cur_lo:08x}"

        if args.restore:
            q_rest = (q_cur & 0xFFFFFFFF00000000) | orig_insn
            con.command(f"eq {HOOK_VA:x} {q_rest:016x}", timeout=1.0, idle=0.1)
            assert (dq(con, HOOK_VA) & 0xFFFFFFFF) == orig_insn
            print("[RESTORED] 0x11CBFF970 restored to stock!")
            return

        padded = raw + b"\x00" * ((8 - len(raw) % 8) % 8)
        for off in range(0, len(padded), 8):
            q = struct.unpack_from("<Q", padded, off)[0]
            con.command(f"eq {TRAMP_VA + off:x} {q:016x}", timeout=1.0, idle=0.08)

        q_new = (q_cur & 0xFFFFFFFF00000000) | new_insn
        con.command(f"eq {HOOK_VA:x} {q_new:016x}", timeout=1.0, idle=0.1)
        assert (dq(con, HOOK_VA) & 0xFFFFFFFF) == new_insn
        print(f"[SUCCESS] Shutter hook LIVE @ 0x{HOOK_VA:09x} -> 0x{TRAMP_VA:09x}")
    finally:
        con.close()


if __name__ == "__main__":
    main()
