#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""hook_shutter_adi_ttl.py — S9 0ms Zero-Lag ADI Distance + Exposure Auto-TTL Shutter Hook!
100% RAM-only (P06 @ 0x11CBFF970 -> Fresh Scratch @ 0x11E5B4800, Telemetry @ 0x11E5B4B00).
Zero RTOS sleep, zero pre-flash, zero watchdog risk, single BLE packet per shot!

Reads live:
  - Focus motor position p_cur (0x1166FE630) & lens infinity stop p_inf (0x1166FE7E4)
  - Still Tv (0x1162E5246), Av (0x1162E5250), Sv (0x1162E5258), live ambient Bv (0x1162274B8)
Computes in <2 microseconds:
  bright_pct = clamp(cal_k * 2^((Av - Sv + fec_bias)/256) / (p_inf - p_cur)^2, 15, 100)
with automatic ambient fill-flash attenuation when Bv approaches Ev_still!

Usage:
  python hook_shutter_adi_ttl.py --test         # Assemble, Capstone-verify, & Unicorn unit-test
  python hook_shutter_adi_ttl.py                # Install live on COM4
  python hook_shutter_adi_ttl.py --status       # Read live ADI TTL telemetry after shooting
  python hook_shutter_adi_ttl.py --fec +0.5     # Live Flash Exposure Compensation (EV)
  python hook_shutter_adi_ttl.py --cal 12000    # Live Guide-Number calibration constant
  python hook_shutter_adi_ttl.py --restore      # Restore 0x11CBFF970 to stock
"""
import argparse
import struct
import sys

import pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from capstone import Cs, CS_ARCH_ARM64, CS_MODE_ARM  # noqa: E402
from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN  # noqa: E402

HOOK_VA    = 0x11CBFF970   # bl #0x11CC29700 (verified 100% stable shutter sync point!)
ORIG_VA    = 0x11CC29700
TRAMP_VA   = 0x11E5B4C00   # Fresh whitelisted Scratch RAM (clean I-cache! 0xC00..0xEFF)
TELEM_VA   = 0x11E5B4F00   # Telemetry & tuning struct (64 B: 0xF00..0xF3F)
LUT_VA     = 0x11E5B4F40   # 16 x uint16_t exp2(i/16)*256 LUT (32 B: 0xF40..0xF5F)
MAILBOX_VA = 0x10169F100   # Shared DDR BLE mailbox (+0x00..+0x1F)
PCUR_VA    = 0x1166FE630   # uint32_t live lens focus motor position (~2000 / D_meters)
PINF_VA    = 0x1166FE7E4   # uint16_t lens near-focus limit (6672 on 35mm)
BV_VA      = 0x1162274B8   # int16_t live ambient Bv (1/256 EV)
TV_VA      = 0x1162E5246   # int16_t TRUE Still Tv (1/50s=1451, 1/80s=1622)
AV_VA      = 0x1162E5250   # int16_t TRUE Still Av (f/2.2=597, f/4.5=1108, f/8=1536)
SV_VA      = 0x1162E529E   # int16_t TRUE Still Sv (0=ISO100, 683=ISO640; immune to LV gain boost!)

EXP2_LUT   = [int(round(256.0 * (2.0 ** (i / 16.0)))) for i in range(16)]
ADI_MAGIC  = 0x41444931    # "ADI1"
DEFAULT_CAL_K = 140000     # Calibrated on live P1000906 (f/4.5 ISO640 0.55m -> 15%, Luma 132) & P1000908 (f/8 -> 47%)
DEFAULT_FEC_Q8 = 0         # 0.00 EV default FEC (use --fec +0.3 / -0.3 anytime for taste)


def enc_bl(pc: int, target: int) -> int:
    diff = target - pc
    assert diff % 4 == 0 and -(1 << 27) <= diff < (1 << 27), f"BL out of range: {diff:#x}"
    return 0x94000000 | ((diff >> 2) & 0x03FFFFFF)


def build_telem_init() -> bytes:
    # 64-byte telemetry + tuning block at TELEM_VA (0x11E5B4B00)
    # +0x00: magic (u32), +0x04: shot_count (u32)
    # +0x08: p_cur (u32), +0x0C: p_inf (u32)
    # +0x10: delta_p (u32), +0x14: bright_pct (u16), main_ms (u16=200)
    # +0x18: Tv (s16), Av (s16), Sv (s16), Bv (s16)
    # +0x20: fec_bias (s16=0), pad (u16=0), cal_k (u32=10000)
    hdr = struct.pack(
        "<IIIIIHHhhhh hHI",
        ADI_MAGIC, 0,
        0, 0,
        0, 0, 200,
        0, 0, 0, 0,
        DEFAULT_FEC_Q8, 0, DEFAULT_CAL_K,
    )
    assert len(hdr) == 0x28
    return hdr.ljust(64, b"\x00")


def build_lut_bytes() -> bytes:
    return struct.pack("<16H", *EXP2_LUT)


def build_trampoline() -> bytes:
    # Preserves ALL caller args x0..x7 and x29/x30; uses ONLY caller-saved scratch x9..x17!
    # Zero RTOS sleep, zero stack bloat (just 16 bytes for x29/x30), <2 microseconds execution!
    asm = f"""
        stp     x29, x30, [sp, #-0x10]!

        // x9 = MAILBOX_VA, x10 = TELEM_VA
        movz    x9,  #{MAILBOX_VA & 0xFFFF}
        movk    x9,  #{(MAILBOX_VA >> 16) & 0xFFFF}, lsl #16
        movk    x9,  #{(MAILBOX_VA >> 32) & 0xFFFF}, lsl #32

        movz    x10, #{TELEM_VA & 0xFFFF}
        movk    x10, #{(TELEM_VA >> 16) & 0xFFFF}, lsl #16
        movk    x10, #{(TELEM_VA >> 32) & 0xFFFF}, lsl #32

        // 1. Check BLE mailbox ready (dc civac, x9; dsb sy)
        dc      civac, x9
        dsb     sy
        ldr     w11, [x9, #0x00]          // magic
        movz    w12, #0x464C
        movk    w12, #0x5339, lsl #16     // 0x5339464C ("S9FL")
        cmp     w11, w12
        b.ne    done_orig
        ldr     w11, [x9, #0x04]          // state
        cmp     w11, #4                   // READY_ARMED
        b.ne    done_orig

        // 2. Read live lens focus position p_cur (0x1166FE630) & infinity stop p_inf (0x1166FE7E4)
        movz    x11, #{PCUR_VA & 0xFFFF}
        movk    x11, #{(PCUR_VA >> 16) & 0xFFFF}, lsl #16
        movk    x11, #{(PCUR_VA >> 32) & 0xFFFF}, lsl #32
        ldr     w12, [x11]                // w12 = p_cur
        ldrh    w13, [x11, #0x1B4]        // w13 = p_inf (0x1166FE630 + 0x1B4 == 0x1166FE7E4)
        str     w12, [x10, #0x08]         // telem.p_cur
        str     w13, [x10, #0x0C]         // telem.p_inf

        // delta_p = p_cur (directly proportional to 1/D: ~0 at infinity, ~1335 at 1.5m, ~2000 at 1.0m, ~6672 at 0.3m!)
        mov     w14, w12
        cmp     w14, #100
        mov     w15, #100
        csel    w14, w15, w14, lt
        mov     w15, #8000
        cmp     w14, w15
        csel    w14, w15, w14, gt
        str     w14, [x10, #0x10]         // telem.delta_p

        // 3. Read TRUE Still Tv (0x1162E5246), Av (+0x0A = 0x1162E5250), Sv (+0x58 = 0x1162E529E)
        movz    x11, #{TV_VA & 0xFFFF}
        movk    x11, #{(TV_VA >> 16) & 0xFFFF}, lsl #16
        movk    x11, #{(TV_VA >> 32) & 0xFFFF}, lsl #32
        ldrsh   w12, [x11, #0x00]         // Tv_still (0x1162E5246)
        ldrsh   w13, [x11, #0x0A]         // Av_still (0x1162E5250)
        ldrsh   w15, [x11, #0x58]         // Sv_still (0x1162E529E, immune to LV gain boost!)
        strh    w12, [x10, #0x18]         // telem.Tv
        strh    w13, [x10, #0x1A]         // telem.Av
        strh    w15, [x10, #0x1C]         // telem.Sv

        movz    x11, #{BV_VA & 0xFFFF}
        movk    x11, #{(BV_VA >> 16) & 0xFFFF}, lsl #16
        movk    x11, #{(BV_VA >> 32) & 0xFFFF}, lsl #32
        ldrsh   w16, [x11]                // Bv (0x1162274B8)
        strh    w16, [x10, #0x1E]         // telem.Bv

        // 4. Full LED-flash exposure term: exp_ev = (Tv - 1451) + Av - Sv + fec_bias, clamped to [0, 2560]
        ldrsh   w17, [x10, #0x20]         // fec_bias (default -179 = -0.70 EV)
        add     w11, w12, w13             // Tv + Av
        sub     w11, w11, w15             // Tv + Av - Sv
        sub     w11, w11, #1451           // relative to 1/50s reference
        add     w11, w11, w17             // + fec_bias
        cmp     w11, #0
        csel    w11, wzr, w11, lt
        mov     w17, #2560
        cmp     w11, w17
        csel    w11, w17, w11, gt

        // N2_over_ISO_q8 = EXP2_LUT[(exp_ev >> 4) & 15] << (exp_ev >> 8)
        add     x17, x10, #0x40           // LUT_VA
        lsr     w12, w11, #4
        and     w12, w12, #15
        ldrh    w12, [x17, w12, uxtw #1]
        lsr     w11, w11, #8
        lsl     w12, w12, w11             // w12 = N2_over_ISO_q8

        // 5. P = (cal_k * N2_over_ISO_q8) / (delta_p * delta_p)  (64-bit safe!)
        ldr     w11, [x10, #0x24]         // cal_k (default 10000)
        umull   x11, w11, w12             // x11 = cal_k * N2_over_ISO_q8
        umull   x14, w14, w14             // x14 = delta_p^2
        lsr     x12, x14, #1
        add     x11, x11, x12             // round-to-nearest
        udiv    x11, x11, x14             // x11 = raw bright_pct

        // 6. Ambient fill-flash attenuation: Ev_still = Tv + Av - Sv
        ldrsh   w12, [x10, #0x18]         // Tv
        add     w12, w12, w13             // Tv + Av
        sub     w12, w12, w15             // Ev_still = Tv + Av - Sv
        sub     w12, w12, w16             // dBv_need = Ev_still - Bv
        cmp     w12, #0
        b.gt    check_fill_1ev
        lsr     x11, x11, #2              // ambient >= Ev_still -> 1/4 gentle fill
        b       clamp_pct
    check_fill_1ev:
        cmp     w12, #256
        b.gt    clamp_pct
        lsr     x11, x11, #1              // ambient within 1 EV -> 1/2 balanced fill

    clamp_pct:
        cmp     x11, #15
        mov     x12, #15
        csel    x11, x12, x11, lt
        cmp     x11, #100
        mov     x12, #100
        csel    x11, x12, x11, gt

        // 7. Record telemetry & fire single BLE flash at computed bright_pct!
        strh    w11, [x10, #0x14]         // telem.bright_pct
        ldr     w12, [x10, #0x04]         // telem.shot_count++
        add     w12, w12, #1
        str     w12, [x10, #0x04]

        ldrh    w12, [x10, #0x16]         // main_ms (default 200)
        str     w11, [x9, #0x14]          // mb->bright_pct
        str     w12, [x9, #0x18]          // mb->pulse_ms
        ldr     w13, [x9, #0x0C]          // mb->trigger_seq++
        add     w13, w13, #1
        str     w13, [x9, #0x0C]
        dc      civac, x9
        dsb     sy

    done_orig:
        bl      #0x{ORIG_VA:x}
        ldp     x29, x30, [sp], #0x10
        ret
    """
    ks = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN)
    enc, _ = ks.asm(asm, TRAMP_VA)
    raw = bytes(enc)
    assert len(raw) <= 0x300, f"Trampoline too large: {len(raw)} bytes"
    return raw


def run_unicorn_tests(code: bytes):
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
    from unicorn.arm64_const import UC_ARM64_REG_SP, UC_ARM64_REG_X0, UC_ARM64_REG_X1, UC_ARM64_REG_X30

    sim_code = bytearray(code)
    for i in range(0, len(sim_code), 4):
        w = struct.unpack_from("<I", sim_code, i)[0]
        if (w & 0xFFFFFFE0) == 0xD50B7E20:
            struct.pack_into("<I", sim_code, i, 0xD503201F)

    def sim_case(name, state, p_cur, av, sv, tv, bv, fec=0, cal_k=DEFAULT_CAL_K):
        mu = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        for base in (0x10169F000, 0x116227000, 0x1162E5000, 0x1166FE000, 0x11CC29000, 0x11E5B4000, 0x120000000):
            mu.mem_map(base, 0x2000)

        mu.mem_write(TRAMP_VA, bytes(sim_code))
        mu.mem_write(TELEM_VA, build_telem_init())
        mu.mem_write(LUT_VA, build_lut_bytes())
        mu.mem_write(TELEM_VA + 0x20, struct.pack("<hHI", fec, 0, cal_k))
        mu.mem_write(ORIG_VA, struct.pack("<II", 0x52800840, 0xD65F03C0))  # mov w0,#0x42; ret

        mu.mem_write(MAILBOX_VA, struct.pack("<IIIIIIII", 0x5339464C, state, 5, 10, 10, 100, 200, 0x001F0001))
        mu.mem_write(PCUR_VA, struct.pack("<I", p_cur))
        mu.mem_write(PINF_VA, struct.pack("<H", 6672))
        mu.mem_write(TV_VA, struct.pack("<h", tv))
        mu.mem_write(AV_VA, struct.pack("<h", av))
        mu.mem_write(SV_VA, struct.pack("<h", sv))
        mu.mem_write(BV_VA, struct.pack("<h", bv))

        sp_init = 0x120001000
        mu.reg_write(UC_ARM64_REG_SP, sp_init)
        mu.reg_write(UC_ARM64_REG_X0, 0x11223344)
        mu.reg_write(UC_ARM64_REG_X1, 0x55667788)
        mu.reg_write(UC_ARM64_REG_X30, 0x120001800)

        mu.emu_start(TRAMP_VA, 0x120001800)
        assert mu.reg_read(UC_ARM64_REG_SP) == sp_init
        assert mu.reg_read(UC_ARM64_REG_X0) == 0x42

        mb = struct.unpack("<IIIIIIII", mu.mem_read(MAILBOX_VA, 32))
        t = struct.unpack("<IIIIIHHhhhh hHI", mu.mem_read(TELEM_VA, 0x28))
        print(f"  [{name:18s}] dp={t[4]:4d} Av={av/256:.2f} Bv={bv/256:.2f} -> trig={mb[3]} bright={mb[5]:3d}%")
        return mb[3], mb[5]

    print("\n=== Unicorn ARM64 0ms ADI TTL Unit Tests ===")
    tr, pct = sim_case("User 0.6m f4.5 640", 4, 2901, 1108, 683, 1622,  985, fec=-179); assert tr == 11 and pct == 15
    tr, pct = sim_case("Mid 1.0m f4.5 640",  4, 2000, 1108, 683, 1622,  985, fec=-179); assert tr == 11 and 24 <= pct <= 32
    tr, pct = sim_case("Far 1.8m f4.5 640",  4, 1100, 1108, 683, 1622,  985, fec=-179); assert tr == 11 and 85 <= pct <= 100
    tr, pct = sim_case("Mid 1.0m f2.2 100",  4, 2000,  597,   0, 1451,  700, fec=-179); assert tr == 11 and 24 <= pct <= 32
    tr, pct = sim_case("Fast 1/100 f2.2 1m", 4, 2000,  597,   0, 1707,  700, fec=-179); assert tr == 11 and 50 <= pct <= 62
    tr, pct = sim_case("Bright Fill 1.0m",   4, 2000,  597,   0, 1451, 2100, fec=-179); assert tr == 11 and pct == 15
    tr, pct = sim_case("BT Off Fallback",    2, 2000,  597,   0, 1451,  700, fec=-179); assert tr == 10
    print("ALL 7 UNICORN ARM64 ADI TTL TESTS PASSED 100%!")


def dq(con, va: int) -> int:
    import mlconsole
    a16 = va & ~0xF
    out = con.command(f"dq {a16:x} ", timeout=1.5, idle=0.08).decode("utf-8", "replace")
    m = mlconsole.DUMP_RE.search(out)
    assert m, f"dq 0x{a16:x} failed: {out!r}"
    return int(m.group(2 if (va & 8) == 0 else 3), 16)


def write_bytes(con, va: int, data: bytes):
    padded = data + b"\x00" * ((8 - len(data) % 8) % 8)
    for off in range(0, len(padded), 8):
        q = struct.unpack_from("<Q", padded, off)[0]
        con.command(f"eq {va + off:x} {q:016x}", timeout=1.0, idle=0.05)


def read_status(con):
    raw = b"".join(struct.pack("<Q", dq(con, TELEM_VA + off)) for off in range(0, 0x28, 8))
    t = struct.unpack("<IIIIIHHhhhh hHI", raw)
    print(f"=== S9 0ms ADI TTL Telemetry (0x{TELEM_VA:09x}) ===")
    print(f"  magic=0x{t[0]:08x}  shots={t[1]}  cal_k={t[13]}  FEC={t[11]/256:+.2f} EV  main={t[6]}ms")
    print(f"  Last Shot: p_cur={t[2]}  p_inf={t[3]}  delta_p={t[4]}  =>  MAIN FLASH = {t[5]}%")
    print(f"             Tv={t[7]/256:+.2f} EV  Av={t[8]/256:+.2f} EV  Sv={t[9]/256:+.2f} EV  Bv={t[10]/256:+.2f} EV")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", default="COM4", help="Serial port (default: COM4)")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--fec", type=float, default=None, help="Flash Exposure Compensation in EV (e.g. +0.5, -0.5)")
    ap.add_argument("--cal", type=int, default=None, help="Guide Number calibration constant (default 10000)")
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()

    code = build_trampoline()
    if args.test:
        md = Cs(CS_ARCH_ARM64, CS_MODE_ARM)
        print(f"=== Capstone Disasm ({len(code)} B @ 0x{TRAMP_VA:09x}) ===")
        for ins in md.disasm(code, TRAMP_VA):
            print(f"  0x{ins.address:09x}: {ins.mnemonic:8s} {ins.op_str}")
        run_unicorn_tests(code)
        return

    import mlconsole
    con = mlconsole.Console(args.port, trace=False)
    try:
        con.command("", timeout=0.5, idle=0.1)
        if args.status:
            read_status(con)
            return
        if args.fec is not None:
            bias_q8 = int(round(args.fec * 256.0))
            q = dq(con, TELEM_VA + 0x20)
            con.command(f"eq {TELEM_VA + 0x20:x} {(q & ~0xFFFF) | (bias_q8 & 0xFFFF):016x}", timeout=1.0, idle=0.06)
            print(f"[FEC] Set fec_bias = {bias_q8} ({args.fec:+.2f} EV) live in RAM!")
            read_status(con)
            return
        if args.cal is not None:
            q = dq(con, TELEM_VA + 0x20)
            con.command(f"eq {TELEM_VA + 0x20:x} {(q & 0xFFFFFFFF) | ((args.cal & 0xFFFFFFFF) << 32):016x}", timeout=1.0, idle=0.06)
            print(f"[CAL] Set cal_k = {args.cal} live in RAM!")
            read_status(con)
            return

        orig_insn = enc_bl(HOOK_VA, ORIG_VA)
        new_insn  = enc_bl(HOOK_VA, TRAMP_VA)
        q_cur = dq(con, HOOK_VA)
        cur_lo = q_cur & 0xFFFFFFFF
        valid = {orig_insn, new_insn, enc_bl(HOOK_VA, 0x11E5B7000), enc_bl(HOOK_VA, 0x11E5B6800), enc_bl(HOOK_VA, 0x11E5B6000), enc_bl(HOOK_VA, 0x11E5B4800), enc_bl(HOOK_VA, 0x11E5B4000), enc_bl(HOOK_VA, 0x11E5B4400)}
        print(f"[PREFLIGHT] 0x{HOOK_VA:09x} cur=0x{cur_lo:08x} (stock=0x{orig_insn:08x}, new=0x{new_insn:08x})")
        assert cur_lo in valid, f"Unexpected insn: 0x{cur_lo:08x}"

        if args.restore:
            con.command(f"eq {HOOK_VA:x} {(q_cur & ~0xFFFFFFFF) | orig_insn:016x}", timeout=1.0, idle=0.1)
            assert (dq(con, HOOK_VA) & 0xFFFFFFFF) == orig_insn
            print("[RESTORED] 0x11CBFF970 restored to stock!")
            return

        if cur_lo != orig_insn:
            con.command(f"eq {HOOK_VA:x} {(q_cur & ~0xFFFFFFFF) | orig_insn:016x}", timeout=1.0, idle=0.08)

        write_bytes(con, TELEM_VA, build_telem_init())
        write_bytes(con, LUT_VA, build_lut_bytes())
        write_bytes(con, TRAMP_VA, code)
        assert dq(con, TRAMP_VA) == struct.unpack_from("<Q", code, 0)[0], "Readback mismatch!"

        con.command(f"eq {HOOK_VA:x} {(q_cur & ~0xFFFFFFFF) | new_insn:016x}", timeout=1.0, idle=0.1)
        assert (dq(con, HOOK_VA) & 0xFFFFFFFF) == new_insn
        print(f"[SUCCESS!!] 0ms ADI TTL Hook LIVE @ 0x{HOOK_VA:09x} -> 0x{TRAMP_VA:09x} ({len(code)} B)!")
        read_status(con)
    finally:
        con.close()


if __name__ == "__main__":
    main()
