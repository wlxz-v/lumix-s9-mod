#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_bt_mailbox.py — Monitor S9 shared BLE flash mailbox (0x10169F100) with dc civac
and optionally fire a direct BLE test flash."""
import argparse
import pathlib
import struct
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import mlconsole  # noqa: E402

MAILBOX_VA = 0x10169F100
FLUSH_STUB = 0x11E5B74C0
WAIT_FNPTR = 0x11E0BC820
WAIT_STOCK = 0x11CA5B780

STATE_NAMES = {
    0: "INIT/ZERO",
    1: "SPAWNED",
    2: "CONNECTING",
    3: "DISCOVERING",
    4: "READY_ARMED",
    5: "FLASHING",
}


def install_flush_stub(con):
    # Safe dc civac stub (NEVER use EL1-only dc ivac!)
    ins = [
        0xD2800000 | ((MAILBOX_VA & 0xFFFF) << 5) | 9,
        0xF2A00000 | (((MAILBOX_VA >> 16) & 0xFFFF) << 5) | 9,
        0xF2C00000 | (((MAILBOX_VA >> 32) & 0xFFFF) << 5) | 9,
        0xD50B7E29,  # dc civac, x9
        0xD5033F9F,  # dsb sy
        0x52800000,  # mov w0, #0
        0xD65F03C0,  # ret
        0xD503201F,  # nop
    ]
    raw = b"".join(struct.pack("<I", w) for w in ins)
    for off in range(0, len(raw), 8):
        q = struct.unpack_from("<Q", raw, off)[0]
        con.command(f"eq {FLUSH_STUB + off:x} {q:016x}", timeout=1.0, idle=0.1)


def run_flush(con):
    con.command(f"eq {WAIT_FNPTR:x} {FLUSH_STUB:016x}", timeout=1.0, idle=0.1)
    try:
        con.command("wait", timeout=1.5, idle=0.15)
    finally:
        con.command(f"eq {WAIT_FNPTR:x} {WAIT_STOCK:016x}", timeout=1.0, idle=0.1)


def read_mailbox(con, do_inval=False):
    if do_inval:
        run_flush(con)
    q = []
    for va in (MAILBOX_VA, MAILBOX_VA + 0x10):
        out = con.command(f"dq {va:x} ", timeout=1.5, idle=0.15).decode("utf-8", "replace")
        m = mlconsole.DUMP_RE.search(out)
        if not m:
            raise RuntimeError(f"Unexpected dq 0x{va:x} output: {out!r}")
        q.append(int(m.group(2), 16))
        q.append(int(m.group(3), 16))
    w = []
    for val in q[:4]:
        w.append(val & 0xFFFFFFFF)
        w.append((val >> 32) & 0xFFFFFFFF)
    return {
        "magic": w[0],
        "state": w[1],
        "conn_id": w[2] if w[2] < 0x80000000 else w[2] - 0x100000000,
        "trigger_seq": w[3],
        "done_seq": w[4],
        "bright_pct": w[5],
        "pulse_ms": w[6],
        "ce81_handle": (w[7] >> 16) & 0xFFFF,
        "heartbeat": w[7] & 0xFFFF,
    }


def fmt(mb):
    st = STATE_NAMES.get(mb["state"], f"UNKNOWN({mb['state']})")
    return (
        f"magic=0x{mb['magic']:08x} state={mb['state']}({st}) "
        f"conn_id={mb['conn_id']} h=0x{mb['ce81_handle']:04x} "
        f"trig={mb['trigger_seq']} done={mb['done_seq']} "
        f"bright={mb['bright_pct']}% pulse={mb['pulse_ms']}ms hb={mb['heartbeat']}"
    )


def main():
    ap = argparse.ArgumentParser(description="Monitor S9 BLE flash shared mailbox")
    ap.add_argument("--port", default="COM4")
    ap.add_argument("--inval", action="store_true", help="Flush cacheline with dc civac before read")
    ap.add_argument("--fire", action="store_true", help="Fire a 1-shot test flash (100%/200ms)")
    ap.add_argument("--count", type=int, default=5)
    args = ap.parse_args()

    con = mlconsole.Console(args.port, trace=False)
    try:
        con.command("", timeout=0.5, idle=0.1)
        if args.inval or args.fire:
            install_flush_stub(con)
        if args.fire:
            mb = read_mailbox(con, do_inval=True)
            print("Before:", fmt(mb))
            new_trig = mb["trigger_seq"] + 1
            q1 = (new_trig << 32) | (mb["conn_id"] & 0xFFFFFFFF)
            con.command(f"eq {MAILBOX_VA + 8:x} {q1:016x}", timeout=1.0, idle=0.1)
            run_flush(con)
            time.sleep(0.3)
            print("After :", fmt(read_mailbox(con, do_inval=True)))
            return
        for i in range(args.count):
            print(f"[{i:02d}] {fmt(read_mailbox(con, do_inval=args.inval))}")
            if i + 1 < args.count:
                time.sleep(1.0)
    finally:
        con.close()


if __name__ == "__main__":
    main()
