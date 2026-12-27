#!/usr/bin/env python3
"""Event-log hook on the P09 video framework's vsync and encoder-start entries (DC-S9 FW0210).

Purpose: find an event at a fixed distance from the first encoded frame (fpSup's `rec_trigger`
analogue, PHASE2_SD_LOGGER_RESEARCH.md §8).  Each hooked entry logs (cntvct, site, recording flag, x0, x1)
into a ring that freezes FREEZE events after the recording flag's rising edge, so the ring holds the
events around record start.  onEncStart additionally keeps its own record (time, x0, x1, and the two
u64 at the start-info reference [x1], [x1+8]) that the ring cannot overwrite.

Sites (all 8-byte aligned; the first instruction is displaced into a per-site stub):
  0 VclAVInputManager::Callback1stVSync(VP)              0x11EE24E80  str x30,[sp,#-0x10]!
  1 VclAVInputManager::Callback2ndVSync(VP)              0x11EE24F10  str x30,[sp,#-0x10]!
  2 VclAVInputManagerRec::notifyFirstVsync()             0x11EE2AEF0  stp x19,x20,[sp,#-0x40]!
  3 VclAVInputManagerRec::notifySecondVsync()            0x11EE2A490  stp x19,x20,[sp,#-0x20]!
  4 VclDirectorEncMov::onEncStart(VCL_ENC_START_INFO&)   0x11EE5D8B0  stp x19,x20,[sp,#-0x30]!
For site 2 the entry's x1 slot holds the skip limit/count words (this+0x74C/+0x750) and the pad word holds
this+0x710..0x713 (+0x711 = initial skip done), read at entry (before the call updates them).

The stubs run the displaced instruction, then common code that uses only x9-x15 (scratch at a
function entry); the ring slot is reserved with ldaxr/stlxr because vsync callbacks can run on several
threads.  The ring takes the last 32 KB of the logger's sample region.
Research tool: gyro_logger.py now hooks site 2 itself, so the two refuse to be armed together.  RAM-only; disarm restores every site.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys

from . import camera_probe as small

CODE_ADDR = 0x11E5BF800            # 2 KB free gap between the tick ring and the logger control page
CTRL_ADDR = 0x11E5BFE00
CTRL_SIZE = 0x200                  # ends exactly at the logger control page
RING_ADDR = 0x11E66E000            # last 32 KB of the logger region (logger capacity must end before it)
RING_N = 1024
ENTRY = 32
FREEZE = 640                       # events logged from the edge on; ~384 earlier events stay in the ring
REC_FLAG_ADDR = 0x116AEA800
COUNTER_HZ = 24_000_000
LOGGER_CTRL_ADDR = 0x11E5C0000     # gyro_logger control page (capacity at +0x0C)
LOGGER_RING_ADDR = 0x11E5C1000
LOGGER_IBIS_CAP_ADDR = 0x11E5C0018    # nonzero while the armed logger also stores IBIS

SITES = [
    ("Callback1stVSync", 0x11EE24E80, 0x90013F21F81F0FFE, "str x30, [sp, #-0x10]!"),
    ("Callback2ndVSync", 0x11EE24F10, 0x90013F21F81F0FFE, "str x30, [sp, #-0x10]!"),
    ("Rec.notifyFirstVsync", 0x11EE2AEF0, 0xAA0003F3A9BC53F3, "stp x19, x20, [sp, #-0x40]!"),
    ("Rec.notifySecondVsync", 0x11EE2A490, 0xAA0003F4A9BE53F3, "stp x19, x20, [sp, #-0x20]!"),
    ("EncMov.onEncStart", 0x11EE5D8B0, 0xAA0003F3A9BD53F3, "stp x19, x20, [sp, #-0x30]!"),
]
ENC_SITE = 4
SKIP_SITE = 2                      # Rec.notifyFirstVsync: log this+0x74C (skip limit), +0x750 (count), +0x710 bytes
SKIP_OFF, FLAGS_OFF = 0x74C, 0x710
STUB_BYTES = 24                    # displaced, mov w10, movz/movk/movk x11, b common

# control page
E_IDX, E_AFTER, E_RISE_POS, E_LAST_FLAG, E_FLUSHED = 0x00, 0x04, 0x08, 0x0C, 0x10
E_COUNTS = 0x20                    # u32 per site
E_ENC_COUNT, E_ENC_FLAG, E_ENC_T, E_ENC_X0, E_ENC_X1, E_ENC_V0, E_ENC_V1 = 0x40, 0x44, 0x48, 0x50, 0x58, 0x60, 0x68
E_T_RISE = 0x70
# Per-clip starts (survive the frozen ring, so a multi-clip run keeps every clip's first vsync):
# at a Rec.notifyFirstVsync entry with skip count 0 and +0x711 == 0, append (t, skip limit, recording flag).
E_CLIPS_N, E_CLIPS, CLIPS_MAX = 0x80, 0x100, 16


def _mov64(reg: str, value: int) -> str:
    parts = [(value >> s) & 0xFFFF for s in (0, 16, 32, 48)]
    lines = [f"movz {reg}, #{parts[0]:#x}"]
    lines += [f"movk {reg}, #{p:#x}, lsl #{16 * i}" for i, p in enumerate(parts) if i and p]
    return "\n    ".join(lines)


def _stub(k: int, site: tuple) -> str:
    name, addr, _orig, displaced = site
    return f"""stub_{k}:                               // {name}
    {displaced}
    mov w10, #{k}
    {_mov64('x11', addr + 4)}
    b common
"""


SOURCE = "".join(_stub(k, s) for k, s in enumerate(SITES)) + f"""
common:                                // w10 = site, x11 = resume address; uses x9-x15 only
    {_mov64('x9', CTRL_ADDR)}
    ldr w12, [x9, #{E_FLUSHED:#x}]
    cbnz w12, c_flushed
    ic iallu                           // one-time I-cache maintenance (as the tick hook)
    dsb sy
    isb
    mov w12, #1
    str w12, [x9, #{E_FLUSHED:#x}]
c_flushed:
    add x12, x9, #{E_COUNTS:#x}
    ldr w13, [x12, w10, uxtw #2]
    add w13, w13, #1
    str w13, [x12, w10, uxtw #2]       // per-site call count
    mrs x13, cntvct_el0
    {_mov64('x12', REC_FLAG_ADDR)}
    ldrb w12, [x12]
    cmp w12, #0
    cset w12, ne                       // w12 = recording now
    cmp w10, #{SKIP_SITE}
    b.ne c_noclip
    ldr w15, [x0, #{SKIP_OFF + 4:#x}]
    cbnz w15, c_noclip                 // skip count 0 ...
    ldrb w15, [x0, #{FLAGS_OFF + 1:#x}]
    cbnz w15, c_noclip                 // ... and skip not done: first recording vsync of a clip
    ldr w15, [x9, #{E_CLIPS_N:#x}]
    cmp w15, #{CLIPS_MAX}
    b.hs c_noclip
    add w14, w15, #1
    str w14, [x9, #{E_CLIPS_N:#x}]
    add x14, x9, #{E_CLIPS:#x}
    add x14, x14, x15, lsl #4
    str x13, [x14]
    ldr w15, [x0, #{SKIP_OFF:#x}]
    str w15, [x14, #8]
    str w12, [x14, #12]
c_noclip:
    ldr w14, [x9, #{E_LAST_FLAG:#x}]
    str w12, [x9, #{E_LAST_FLAG:#x}]
    cmp w10, #{ENC_SITE}
    b.ne c_edge
    str x13, [x9, #{E_ENC_T:#x}]       // onEncStart: own record, never overwritten by the ring
    str x0, [x9, #{E_ENC_X0:#x}]
    str x1, [x9, #{E_ENC_X1:#x}]
    ldr x15, [x1]
    str x15, [x9, #{E_ENC_V0:#x}]
    ldr x15, [x1, #8]
    str x15, [x9, #{E_ENC_V1:#x}]
    str w12, [x9, #{E_ENC_FLAG:#x}]
    ldr w15, [x9, #{E_ENC_COUNT:#x}]
    add w15, w15, #1
    str w15, [x9, #{E_ENC_COUNT:#x}]
c_edge:
    cbz w12, c_ring
    cbnz w14, c_ring
    ldr w15, [x9, #{E_AFTER:#x}]
    cbnz w15, c_ring                   // ring still holds an earlier start that was not read
    str x13, [x9, #{E_T_RISE:#x}]
    ldr w15, [x9, #{E_IDX:#x}]
    add w15, w15, #1
    str w15, [x9, #{E_RISE_POS:#x}]    // 1 + slot this event is about to take
    mov w15, #1
    str w15, [x9, #{E_AFTER:#x}]
c_ring:
    ldr w15, [x9, #{E_AFTER:#x}]
    cmp w15, #{FREEZE}
    b.hs c_done                        // frozen
    orr w10, w10, w12, lsl #8          // site | recording << 8
c_retry:
    ldaxr w15, [x9]
    add w14, w15, #1
    stlxr w12, w14, [x9]
    cbnz w12, c_retry
    and w15, w15, #{RING_N - 1}
    {_mov64('x14', RING_ADDR)}
    add x14, x14, x15, lsl #5
    str x13, [x14]
    str w10, [x14, #8]
    str x0, [x14, #0x10]
    and w15, w10, #0xff
    cmp w15, #{SKIP_SITE}
    b.ne c_x1
    ldr w12, [x0, #{SKIP_OFF:#x}]      // Rec.notifyFirstVsync: skip limit (+0x74C) and count (+0x750)
    ldr w15, [x0, #{SKIP_OFF + 4:#x}]
    str w12, [x14, #0x18]
    str w15, [x14, #0x1c]
    ldr w12, [x0, #{FLAGS_OFF:#x}]     // bytes +0x710..0x713 (+0x711 = skip done, +0x712)
    str w12, [x14, #0xc]
    b c_stored
c_x1:
    str x1, [x14, #0x18]
c_stored:
    ldr w15, [x9, #{E_AFTER:#x}]
    cbz w15, c_done
    add w15, w15, #1
    str w15, [x9, #{E_AFTER:#x}]
c_done:
    br x11
"""


def assemble_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(SOURCE, addr=CODE_ADDR)
    return bytes(enc)


CODE = bytes.fromhex(
    "fe0f1ff80a0080528bd089d24bdca3f22b00c0f219000014fe0f1ff82a0080528be289d2"
    "4bdca3f22b00c0f213000014f353bca94a0080528bde95d24bdca3f22b00c0f20d000014"
    "f353bea96a0080528b9294d24bdca3f22b00c0f207000014f353bda98a0080528b169bd2"
    "abdca3f22b00c0f20100001409c09fd269cba3f22900c0f22c1140b9cc0000351f7508d5"
    "9f3f03d5df3f03d52c0080522c1100b92c8100918d596ab8ad0500118d592ab84de03bd5"
    "0c0095d2ccd5a2f22c00c0f28c0140399f010071ec079f1a5f090071010200540f5047b9"
    "cf0100350f445c398f0100352f8140b9ff41007122010054ee0500112e8100b92e010491"
    "ce110f8bcd0100f90f4c47b9cf0900b9cc0d00b92e0d40b92c0d00b95f11007181010054"
    "2d2500f9202900f9212d00f92f0040f92f3100f92f0440f92f3500f92c4500b92f4140b9"
    "ef0500112f4100b94c0100342e0100352f0540b9ef0000352d3900f92f0140b9ef050011"
    "2f0900b92f0080522f0500b92f0540b9ff010a71a20300544a210c2a2ffd5f88ee050011"
    "2efd0c88acffff35ef2500120e009cd2cecca3f22e00c0f2ce150f8bcd0100f9ca0900b9"
    "c00900f94f1d0012ff090071010100540c4c47b90f5047b9cc1900b9cf1d00b90c1047b9"
    "cc0d00b902000014c10d00f92f0540b96f000034ef0500112f0500b960011fd6"
)


def branch_word(src: int, dst: int) -> int:
    off = (dst - src) >> 2
    if not -(1 << 25) <= off < (1 << 25):
        raise ValueError("branch out of range")
    return 0x14000000 | (off & 0x3FFFFFF)


def stub_addr(k: int) -> int:
    return CODE_ADDR + STUB_BYTES * k


def armed_qword(k: int) -> int:
    _name, addr, orig, _d = SITES[k]
    return (orig & 0xFFFFFFFF00000000) | branch_word(addr, stub_addr(k))


# ---- decoding --------------------------------------------------------------------------------
def decode_ctrl(raw: bytes) -> dict:
    u = lambda o: struct.unpack_from("<I", raw, o)[0]
    q = lambda o: struct.unpack_from("<Q", raw, o)[0]
    return {"written": u(E_IDX), "after_rise": u(E_AFTER), "frozen": u(E_AFTER) >= FREEZE,
            "rise_pos1": u(E_RISE_POS), "recording_now": bool(u(E_LAST_FLAG)), "flushed": bool(u(E_FLUSHED)),
            "counts": {SITES[k][0]: u(E_COUNTS + 4 * k) for k in range(len(SITES))},
            "t_rise": q(E_T_RISE),
            "enc_start": {"count": u(E_ENC_COUNT), "recording": bool(u(E_ENC_FLAG)), "t": q(E_ENC_T),
                          "x0": hex(q(E_ENC_X0)), "x1": hex(q(E_ENC_X1)),
                          "v0": q(E_ENC_V0), "v1": q(E_ENC_V1)},
            "clip_starts": [{"t": q(E_CLIPS + 16 * i), "skip_limit": u(E_CLIPS + 16 * i + 8),
                             "recording": bool(u(E_CLIPS + 16 * i + 12))}
                            for i in range(min(u(E_CLIPS_N), CLIPS_MAX))]}


def decode_ring(ring: bytes, written: int, rise_pos1: int) -> dict:
    n = min(written, RING_N)
    first = written - n
    events = []
    for k in range(n):
        o = ((first + k) % RING_N) * ENTRY
        t, tag, pad, x0, x1 = struct.unpack_from("<QIIQQ", ring, o)
        ev = {"t": t, "site": tag & 0xFF, "name": SITES[tag & 0xFF][0] if (tag & 0xFF) < len(SITES) else "?",
              "rec": bool(tag >> 8), "x0": x0, "x1": x1}
        if ev["site"] == SKIP_SITE:
            ev.update({"skip_limit": x1 & 0xFFFFFFFF, "skip_count": x1 >> 32,
                       "skip_done": (pad >> 8) & 0xFF, "flag712": (pad >> 16) & 0xFF, "flags710": pad})
        events.append(ev)
    rise = rise_pos1 - 1 - first if rise_pos1 and first <= rise_pos1 - 1 < written else None
    return {"events": events, "rise_index": rise}


# ---- hardware workflow ---------------------------------------------------------------------------
def _site_qwords(c) -> list[int]:
    return [small._read_qwords(c, addr, 1)[0] for _n, addr, _o, _d in SITES]


def status(c) -> dict:
    model, version = small._camera_identity(c)
    qs = _site_qwords(c)
    sites = {}
    for k, (name, _a, orig, _d) in enumerate(SITES):
        sites[name] = "original" if qs[k] == orig else "armed" if qs[k] == armed_qword(k) else f"unexpected {qs[k]:#018x}"
    return {"model": model, "version": version, "sites": sites,
            "code_matches": small._read_bytes(c, CODE_ADDR, len(CODE)) == CODE,
            **decode_ctrl(small._read_bytes(c, CTRL_ADDR, CTRL_SIZE))}


def _logger_ring_end(c) -> int | None:
    """End of the logger's sample ring if the logger is armed, else None."""
    if small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0] == small.IMU_HOOK_ORIGINAL_QWORD:
        return None
    if struct.unpack("<I", small._read_bytes(c, LOGGER_IBIS_CAP_ADDR, 4))[0]:
        return RING_ADDR + RING_N * ENTRY          # logger armed with IBIS: it uses the whole region
    cap = struct.unpack("<I", small._read_bytes(c, LOGGER_CTRL_ADDR + 0x0C, 4))[0]
    return LOGGER_RING_ADDR + 6 * cap


def arm(c) -> dict:
    model, version = small._camera_identity(c)
    if (model, version) != ("DC-S9", "0210"):
        raise small.ProbeSafetyError(f"expected DC-S9/0210, got {model}/{version}")
    qs = _site_qwords(c)
    for k, (name, addr, orig, _d) in enumerate(SITES):
        if qs[k] != orig:
            raise small.ProbeSafetyError(f"{name} at {addr:#x} is not the original bytes; refusing to patch")
    end = _logger_ring_end(c)
    if end is not None and end > RING_ADDR:
        raise small.ProbeSafetyError("logger capacity overlaps the event ring; re-arm the logger with --capacity-s 236")
    small._write_bytes(c, CODE_ADDR, CODE)
    small._write_bytes(c, CTRL_ADDR, b"\0" * CTRL_SIZE)
    if small._read_bytes(c, CODE_ADDR, len(CODE)) != CODE:
        raise small.ProbeSafetyError("code readback mismatch")
    if small._read_bytes(c, CTRL_ADDR, CTRL_SIZE) != b"\0" * CTRL_SIZE:
        raise small.ProbeSafetyError("control page readback mismatch")
    done = []
    try:
        for k, (name, addr, _o, _d) in enumerate(SITES):
            small._write_bytes(c, addr, struct.pack("<Q", armed_qword(k)))
            if small._read_qwords(c, addr, 1)[0] != armed_qword(k):
                raise small.ProbeSafetyError(f"{name} readback mismatch after patch")
            done.append(k)
    except Exception:
        for k in done:
            small._write_bytes(c, SITES[k][1], struct.pack("<Q", SITES[k][2]))
        raise
    return {"armed": [SITES[k][0] for k in done]}


def disarm(c) -> dict:
    qs = _site_qwords(c)
    out = {}
    for k, (name, addr, orig, _d) in enumerate(SITES):
        if qs[k] == orig:
            out[name] = "already original"
        elif qs[k] == armed_qword(k):
            small._write_bytes(c, addr, struct.pack("<Q", orig))
            if small._read_qwords(c, addr, 1)[0] != orig:
                raise small.ProbeSafetyError(f"{name} restore readback mismatch")
            out[name] = "restored"
        else:
            raise small.ProbeSafetyError(f"{name}: unexpected qword {qs[k]:#018x}; refusing blind overwrite")
    return out


def dump(c) -> dict:
    ctrl = decode_ctrl(small._read_bytes(c, CTRL_ADDR, CTRL_SIZE))
    ring = small._read_bytes(c, RING_ADDR, RING_N * ENTRY)
    return {"ctrl": ctrl, **decode_ring(ring, ctrl["written"], ctrl["rise_pos1"])}


def reset_ring(c) -> bool:
    """Resume capture after a read (only when frozen, so the probe no longer writes E_IDX)."""
    raw = small._read_bytes(c, CTRL_ADDR, 16)
    idx, after = struct.unpack_from("<II", raw, 0)
    if after < FREEZE:
        return False
    # rise pos = 0; last flag = 1 so the next event cannot fake an edge (a real one needs a 0 first)
    small._write_bytes(c, CTRL_ADDR + E_RISE_POS, struct.pack("<II", 0, 1))
    small._write_bytes(c, CTRL_ADDR, struct.pack("<II", idx, 0))
    return True


def summarize(d: dict) -> dict:
    ev, k = d["events"], d["rise_index"]
    out = {"counts": d["ctrl"]["counts"], "enc_start": d["ctrl"]["enc_start"], "rise_index": k, "events": len(ev)}
    if k is not None:
        t0 = ev[k]["t"]
        firsts = {}
        for e in ev[k:]:
            firsts.setdefault(e["name"], (e["t"] - t0) / COUNTER_HZ)
        out["first_after_rise_s"] = firsts
        es = d["ctrl"]["enc_start"]
        if es["count"]:
            out["enc_start_minus_rise_s"] = (es["t"] - d["ctrl"]["t_rise"]) / COUNTER_HZ
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Event-log hook on P09 vsync / encoder-start entries (RAM-only)")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for n in ("status", "arm", "disarm"):
        sub.add_parser(n)
    d = sub.add_parser("dump")
    d.add_argument("--out")
    d.add_argument("--keep", action="store_true", help="leave the ring frozen after reading")
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "dump":
                r = dump(c)
                if args.out:
                    with open(args.out, "w", encoding="utf-8") as fh:
                        json.dump(r, fh, indent=1)
                print(json.dumps(summarize(r), indent=2))
                if r["rise_index"] is not None and r["ctrl"]["frozen"] and not args.keep:
                    print("ring reset for the next start:", reset_ring(c))
            else:
                print(json.dumps({"status": status, "arm": arm, "disarm": disarm}[args.cmd](c), indent=2))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"enc_event_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
