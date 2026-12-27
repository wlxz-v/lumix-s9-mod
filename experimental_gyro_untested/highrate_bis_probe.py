#!/usr/bin/env python3
"""Timestamped high-rate BIS sampling via a frequently-called P06 routine.

The IMU batch handler only runs ~1.06 Hz.  A branch trace showed the function
at 0x11C43D3F0 (an internal high-rate record writer called from 0x11C7B8858)
runs about 437 Hz in service mode.  This probe attaches there, samples the
verified raw BIS fields at S=0x1E009300 on every invocation, and records an
ARM generic timer tick + raw BIS X/Y/roll + normalizer.  Sampling starts at
the first nonzero raw BIS triple and freezes after 512 samples (~1.2 s at the
measured call rate), so a delayed host read cannot lose the event.

Temporary RAM-only research probe.  No files are written by the camera, no
Flash/eMMC/EEPROM access exists.  The original instruction must be restored.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import struct
import sys
import time
from pathlib import Path

from . import camera_probe as small

TARGET_ADDR = 0x11C43D3F0
TARGET_ORIGINAL_QWORD = 0xF942642890000001
TARGET_RESUME_ADDR = 0x11C43D3F4
TARGET_HOOK_QWORD = (TARGET_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | 0x1485EB06

# Reuse the validated tiny IMU hook only as a one-shot I-cache flush trigger.
BOOTSTRAP_ADDR = small.BOOTSTRAP_ADDR
BOOTSTRAP_CODE = small.BOOTSTRAP_CODE
# At B8004 the bootstrap lands here.  For this experiment B8004 is simply a
# branch back to the original IMU handler continuation after its prologue.
TRAMPOLINE_ADDR = 0x11E5B8004
TRAMPOLINE_WORD = 0x1793CF8C  # b 0x11CAABE34
# Actual sampling stub is entered directly by the hooked P06 function.
RATE_CODE_ADDR = 0x11E5B8008
RATE_STATE_ADDR = 0x11E5B8F00
RATE_RING_ADDR = 0x11E5B9000
RATE_RECORD_SIZE = 24
RATE_RECORD_LIMIT = 512
RATE_MASK = 0x1FF
RATE_END_ADDR = RATE_RING_ADDR + RATE_RECORD_LIMIT * RATE_RECORD_SIZE
RATE_CONTROL_SIZE = 32
RATE_TRIGGER = "first nonzero raw BIS X/Y/roll"
# The target's CNTFRQ_EL0 read returned zero in service mode although CNTVCT
# increments.  A 500 Hz arm64 scheduling routine gives ticks/call ~=48000;
# 48000 * 500 = 24 MHz, matching the usual ARM generic timer frequency.  This
# is a provisional calibration documented in the evidence; callers can pass
# another frequency to reinterpret the preserved raw ticks.
OBSERVED_COUNTER_HZ = 24_000_000

RATE_SOURCE = """
    adrp x9, #0x11E5B6000
    mov w10, #0x2f00
    add x9, x9, x10                    // state at 0x11E5B8F00
    mrs x13, cntvct_el0                // 64-bit virtual counter
    mrs x14, cntfrq_el0
    str x14, [x9, #0x10]              // counter frequency (Hz)
    ldr w10, [x9, #4]                 // total calls observed
    add w11, w10, #1
    str w11, [x9, #4]
    ldr w11, [x9, #8]                 // 0 waiting, 1 capturing, 2 frozen
    cmp w11, #2
    b.eq original
    adrp x12, #0x116347000
    ldr x12, [x12, #0x640]            // validated BIS struct pointer
    movz x14, #0x9300
    movk x14, #0x1e00, lsl #16
    cmp x12, x14
    b.ne original
    ldr w14, [x12, #0x2fc]            // raw BIS X
    ldr w15, [x12, #0x300]            // raw BIS Y
    ldr w16, [x12, #0x304]            // raw BIS roll
    ldr w17, [x12, #0x4fc]            // normalizer
    ldr w10, [x9, #8]
    cbnz w10, capture
    orr w11, w14, w15
    orr w11, w11, w16
    cbz w11, original                 // idle zeros do not consume ring slots
    mov w11, #1
    str w11, [x9, #8]                 // latch on first nonzero output
capture:
    ldr w8, [x9]                      // next ring slot (keep x10 for address)
    add w11, w8, w8, lsl #1
    lsl w11, w11, #3                  // *24 bytes
    add x10, x9, #0x100               // ring at 0x11E5B9000
    add x10, x10, x11
    str x13, [x10]                    // +0x00 cntvct_el0 ticks
    str w14, [x10, #8]                // +0x08 raw BIS X
    str w15, [x10, #12]               // +0x0c raw BIS Y
    str w16, [x10, #16]               // +0x10 raw BIS roll
    str w17, [x10, #20]               // +0x14 normalizer
    add w8, w8, #1
    and w8, w8, #0x1ff
    str w8, [x9]                      // next write index
    ldr w11, [x9, #12]
    add w11, w11, #1
    str w11, [x9, #12]                // captured_count
    cmp w11, #512
    b.lt original
    mov w10, #2
    str w10, [x9, #8]                 // frozen, 512 timestamped samples
original:
    adrp x1, #0x11c43d000             // original first instruction
    b #0x11c43d3f4
"""
RATE_CODE = bytes.fromhex(
    "e9ffffd00ae0855229010a8b4de03bd50ee03bd52e0900f9"
    "2a0540b94b0500112b0500b92b0940b97f090071c0040054"
    "6cecfbf08c2143f90e6092d20ec0a3f29f010eeb01040054"
    "8efd42b98f0143b9900543b991fd44b92a0940b9ca000035"
    "cb010f2a6b01102aeb0200342b0080522b0900b9280140b9"
    "0b05080b6b711d532a0104914a010b8b4d0100f94e0900b9"
    "4f0d00b9501100b9511500b90805001108210012280100b9"
    "2b0d40b96b0500112b0d00b97f0108716b0000544a008052"
    "2a0900b921f4feb0c9147a17"
)
RATE_CODE_LEN = 204
assert RATE_END_ADDR <= 0x11E5C0000
if RATE_CODE:
    assert len(RATE_CODE) == RATE_CODE_LEN


def assemble_rate_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(RATE_SOURCE, addr=RATE_CODE_ADDR)
    return bytes(enc)


@dataclasses.dataclass(frozen=True)
class RateState:
    write_index: int
    total_calls: int
    latch: int
    captured_count: int
    counter_hz: int


@dataclasses.dataclass(frozen=True)
class BisSample:
    sequence: int
    counter: int
    bis_x_raw: int
    bis_y_raw: int
    bis_roll_raw: int
    norm: int

    @property
    def triple(self):
        return (self.bis_x_raw, self.bis_y_raw, self.bis_roll_raw)

    def normalized(self):
        k = small.BIS_NORMALIZE_CONSTANT / self.norm
        return (self.bis_x_raw * k * 1e-6, self.bis_y_raw * k * 1e-6,
                self.bis_roll_raw * 1e-6)


def decode_state(raw: bytes) -> RateState:
    if len(raw) < 24:
        raise ValueError("rate state needs at least 24 bytes")
    return RateState(*struct.unpack_from("<IIIIQ", raw))


def decode_samples(state: RateState, ring: bytes, *, record_limit: int = RATE_RECORD_LIMIT) -> list[BisSample]:
    if not 0 <= state.captured_count <= record_limit:
        raise ValueError("invalid captured_count")
    if state.write_index != state.captured_count % record_limit and state.captured_count < record_limit:
        raise ValueError("write_index inconsistent with captured_count")
    available = len(ring) // RATE_RECORD_SIZE
    count = min(state.captured_count, available)
    rows = []
    for seq in range(count):
        counter, bx, by, br, norm = struct.unpack_from("<QiiiI", ring, seq * RATE_RECORD_SIZE)
        if norm == 0:
            raise ValueError("zero normalizer in rate sample")
        rows.append(BisSample(seq, counter, bx, by, br, norm))
    return rows


def cadence_report(rows: list[BisSample], hz: int) -> dict:
    """Transition analysis at the actual sample timestamps (not host time)."""
    if not rows:
        return {"samples": 0}
    changes = []
    runs = []
    run_start = 0
    for i in range(1, len(rows)):
        if rows[i].triple != rows[i - 1].triple:
            changes.append(i)
            runs.append(i - run_start)
            run_start = i
    runs.append(len(rows) - run_start)
    nonzero = [i for i, r in enumerate(rows) if r.triple != (0, 0, 0)]
    dts = [(rows[i].counter - rows[i - 1].counter) for i in range(1, len(rows))]
    change_counters = [rows[i].counter for i in changes]
    change_dts = [b - a for a, b in zip(change_counters, change_counters[1:])]
    base = {
        "samples": len(rows), "counter_hz": hz or None,
        "nonzero_samples": len(nonzero),
        "distinct_changes_sampled": len(changes),
        "run_lengths_sampled": runs,
        "raw_tick_span": rows[-1].counter - rows[0].counter,
    }
    if hz <= 0:
        # Hardware cntfrq_el0 reads as zero in this service context although
        # cntvct_el0 runs.  Raw ticks are retained; host calibrates frequency.
        base["note"] = "counter frequency unavailable on target; raw ticks preserved"
        return base
    return {
        **base,
        "duration_s": (rows[-1].counter - rows[0].counter) / hz,
        "mean_sample_interval_us": sum(dts) / len(dts) / hz * 1e6 if dts else None,
        "min_sample_interval_us": min(dts) / hz * 1e6 if dts else None,
        "max_sample_interval_us": max(dts) / hz * 1e6 if dts else None,
        "mean_change_interval_us": sum(change_dts) / len(change_dts) / hz * 1e6 if change_dts else None,
        "transition_rate_hz_sampled": len(changes) / ((rows[-1].counter - rows[0].counter) / hz) if rows[-1].counter > rows[0].counter else None,
    }


def rate_status(c) -> dict:
    model, version = small._camera_identity(c)
    imu_hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    target = small._read_qwords(c, TARGET_ADDR, 1)[0]
    state = decode_state(small._read_bytes(c, RATE_STATE_ADDR, RATE_CONTROL_SIZE))
    return {"model": model, "version": version, "fw_ok": model == "DC-S9" and version == "0210",
            "imu_hook_original": imu_hook == small.IMU_HOOK_ORIGINAL_QWORD,
            "target_original": target == TARGET_ORIGINAL_QWORD,
            "target_armed": target == TARGET_HOOK_QWORD,
            "state": dataclasses.asdict(state)}


def arm_rate_probe(c) -> dict:
    """Write sampler into clean scratch, flush I-cache via one IMU call, arm."""
    st = rate_status(c)
    if not st["fw_ok"]:
        raise small.ProbeSafetyError("expected DC-S9/0210")
    if not st["imu_hook_original"] or not st["target_original"]:
        raise small.ProbeSafetyError("expected original IMU and high-rate target instructions; disarm first")
    small._write_bytes(c, BOOTSTRAP_ADDR, BOOTSTRAP_CODE)
    # Replacing B8000.. with our code is safe because the small probe's IMU
    # hook is original.  The validated bootstrap will flush I-cache for us.
    q0 = 0xD503201F | (TRAMPOLINE_WORD << 32)  # nop; b IMU resume at +4
    small._write_bytes(c, RATE_CODE_ADDR - 8, struct.pack("<Q", q0))
    small._write_bytes(c, RATE_CODE_ADDR, RATE_CODE)
    small._write_bytes(c, RATE_STATE_ADDR, b"\0" * RATE_CONTROL_SIZE)
    if small._read_bytes(c, RATE_CODE_ADDR, len(RATE_CODE)) != RATE_CODE:
        raise small.ProbeSafetyError("rate code readback mismatch before flush")
    # One-shot cache flush: run old validated bootstrap once through the IMU
    # hook; it flushes I-cache and our tiny trampoline resumes the handler.
    try:
        small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
        time.sleep(2.3)
    finally:
        small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))
    if small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0] != small.IMU_HOOK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("IMU hook did not restore after flush")
    # The new scratch lines now follow the flushed I-cache.
    small._write_bytes(c, TARGET_ADDR, struct.pack("<Q", TARGET_HOOK_QWORD))
    got = small._read_qwords(c, TARGET_ADDR, 1)[0]
    if got != TARGET_HOOK_QWORD:
        raise small.ProbeSafetyError("rate hook readback mismatch")
    return {"armed": True, "trigger": RATE_TRIGGER, "record_limit": RATE_RECORD_LIMIT}


def disarm_rate_probe(c) -> dict:
    target = small._read_qwords(c, TARGET_ADDR, 1)[0]
    if target == TARGET_ORIGINAL_QWORD:
        target_result = "already_original"
    elif target == TARGET_HOOK_QWORD:
        small._write_bytes(c, TARGET_ADDR, struct.pack("<Q", TARGET_ORIGINAL_QWORD))
        if small._read_qwords(c, TARGET_ADDR, 1)[0] != TARGET_ORIGINAL_QWORD:
            raise small.ProbeSafetyError("target restore readback mismatch")
        target_result = "restored"
    else:
        raise small.ProbeSafetyError(f"unexpected high-rate target qword {target:#018x}")
    imu_hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    imu_result = "original"
    if imu_hook == small.armed_hook_qword():
        small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.IMU_HOOK_ORIGINAL_QWORD))
        imu_result = "restored"
    elif imu_hook != small.IMU_HOOK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError(f"unexpected IMU hook {imu_hook:#018x}")
    return {"target": target_result, "imu_hook": imu_result}


def dump_rate_probe(c, *, max_samples: int | None = None):
    if small._read_qwords(c, TARGET_ADDR, 1)[0] != TARGET_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("disarm high-rate target before dumping")
    state = decode_state(small._read_bytes(c, RATE_STATE_ADDR, RATE_CONTROL_SIZE))
    n = state.captured_count if max_samples is None else min(state.captured_count, max_samples)
    raw = small._read_bytes(c, RATE_RING_ADDR, n * RATE_RECORD_SIZE)
    rows = decode_samples(state, raw)
    return state, rows


def effective_counter_hz(state: RateState, override: int | None = None) -> int:
    return int(override if override is not None else (state.counter_hz or OBSERVED_COUNTER_HZ))


def write_rate_jsonl(path, state: RateState, rows: list[BisSample], counter_hz: int | None = None,
                     extra: dict | None = None):
    hz = effective_counter_hz(state, counter_hz)
    counts = cadence_report(rows, hz)
    with Path(path).open("w", encoding="utf-8", newline="\n") as f:
        meta = {"type": "meta", "format": "S9BISRATE1",
                "state": dataclasses.asdict(state),
                "counter_hz_used": hz,
                "counter_hz_source": "target cntfrq_el0" if state.counter_hz else "host provisional calibration",
                "analysis": counts}
        if extra:
            meta.update(extra)
        f.write(json.dumps(meta) + "\n")
        for r in rows:
            f.write(json.dumps({"type": "bis", **dataclasses.asdict(r)}) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Timestamped high-rate raw BIS sampler")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("arm")
    sub.add_parser("disarm")
    dp = sub.add_parser("dump")
    dp.add_argument("--out", type=Path, required=True)
    dp.add_argument("--max-samples", type=int, default=None)
    dp.add_argument("--counter-hz", type=int, default=None,
                    help="override/provide timer frequency if target cntfrq_el0 reads zero")
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "status":
                print(json.dumps(rate_status(c), indent=2))
            elif args.cmd == "arm":
                print(json.dumps(arm_rate_probe(c)))
            elif args.cmd == "disarm":
                print(json.dumps(disarm_rate_probe(c)))
            elif args.cmd == "dump":
                state, rows = dump_rate_probe(c, max_samples=args.max_samples)
                write_rate_jsonl(args.out, state, rows, args.counter_hz)
                hz = effective_counter_hz(state, args.counter_hz)
                print(json.dumps({"out": str(args.out), "state": dataclasses.asdict(state),
                                  "rows": len(rows), **cadence_report(rows, hz)}))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"highrate_bis_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
