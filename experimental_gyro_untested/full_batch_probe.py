#!/usr/bin/env python3
"""Trigger-on-motion full gyro-batch capture + raw BIS state for DC-S9 FW0210.

This is the second RAM-probe implementation stage.  It supersedes the small
32-sample ring in camera_probe.py for active experiments.  On the IMU handler
it looks at the incoming batch's first 32 samples of yaw/pitch/roll.  When
absolute raw rate exceeds a threshold it latches and records that batch plus
the next four completed batches in five fixed RAM slots, then freezes so a
slow host read cannot lose the event.  Each slot contains all three complete
gyro arrays plus the current raw BIS/body state.

RAM-only, scratch-only, temporary: no SD/Flash/eMMC/EEPROM writes.  Keep the
original hook restoration workflow and power-cycle recovery from camera_probe.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import struct
import sys
from pathlib import Path

from . import camera_probe as small

# ---- FW0210-specific layout ------------------------------------------------
FULL_BOOTSTRAP_ADDR = 0x11E5B6000
FULL_BOOTSTRAP_SIZE = 32
FULL_PROBE_ADDR = 0x11E5B6800
FULL_STATE_ADDR = 0x11E5B7F00
FULL_RING_ADDR = 0x11E5B8000
FULL_SLOT_SIZE = 0x1900
FULL_SLOT_COUNT = 5
FULL_MAX_SAMPLES = 520
FULL_HEADER_SIZE = 0x40
FULL_AXIS_STRIDE = 0x820
FULL_YAW_OFFSET = 0x40
FULL_PITCH_OFFSET = 0x860
FULL_ROLL_OFFSET = 0x1080
FULL_END_ADDR = FULL_RING_ADDR + FULL_SLOT_SIZE * FULL_SLOT_COUNT
FULL_MARKER = 0x32495342                 # bytes "BSI2"
# 0x1400000 = 20,971,520 raw units (~21 with the provisional 1e-6 deg/s/LSB).
# The original 0x200000 threshold fired on the gyro impulse caused by pressing
# the record button, filling all five slots before the deliberate motion began.
FULL_TRIGGER_THRESHOLD = 0x1400000
# cntfrq_el0 reads zero in the service console; this provisional host
# calibration comes from the 24 MHz generic-timer / 500 Hz loop relation.
OBSERVED_COUNTER_HZ = 24_000_000
# State qword: low u32=number of completed/published slots (0..5),
# high u32=status: 0 waiting, 1 latched/capturing, 2 frozen with five slots.
#
# On-command mode reuses the unchanged probe code: status 2 makes the handler
# skip everything (no motion scan), status 1 makes it capture unconditionally.
# Arming with count=0/status=2 gives an idle hook; `trigger` stores
# count=0/status=1 so the next five handler batches (~5 s) are captured.  The
# console's `eq` is one aligned 64-bit store, and while idle the handler never
# writes the state word, so the check-then-write cannot race it.
FULL_STATE_WAITING = 0
FULL_STATE_IDLE = 2 << 32                # count 0, status 2: armed, motion scan off
FULL_STATE_TRIGGERED = 1 << 32           # count 0, status 1: capture next batches

FULL_BOOTSTRAP_SOURCE = """
    stp x19, x20, [sp, #-0x50]!
    stp x29, x30, [sp, #-0x20]!
    mov w16, #0x9188
    movk w16, #0x1c33, lsl #16
    movk x16, #1, lsl #32
    blr x16
    ldp x29, x30, [sp], #0x20
    b #0x11E5B6804
"""

FULL_PROBE_SOURCE = """
    stp x19, x20, [sp, #-0x50]!
    adrp x9, #0x11E5B6000
    mov w14, #0x1f00
    add x9, x9, x14                    // state at 0x11E5B7F00
    movz x16, #0xdb28
    movk x16, #0x0ff2, lsl #16
    movk x16, #1, lsl #32
    cmp x0, x16                         // known IMU context A?
    b.eq ctx_ok
    movz x16, #0x886c
    movk x16, #0x0ff3, lsl #16
    movk x16, #1, lsl #32
    cmp x0, x16                         // known IMU context B?
    b.ne skip
ctx_ok:
    ldr w2, [x0, #0x3844]               // producer sample count
    cmp w2, #520                        // max samples in fixed slot
    b.hi skip
    cmp w2, #32                         // trigger scan needs first 32
    b.lo skip
    ldr w11, [x9]                       // published slots 0..5
    ldr w13, [x9, #4]                   // latch state
    cmp w13, #2                         // frozen?
    b.eq skip
    cmp w13, #1                         // already latched?
    b.eq capture
    mov w14, #0x1400000                  // signed |raw| > threshold?
    mov w17, w14
    neg w17, w17
    add x13, x0, #4
    mov w15, #32
scan_yaw:
    ldr w16, [x13], #4
    cmp w16, w14
    b.gt motion
    cmp w16, w17
    b.lt motion
    subs w15, w15, #1
    b.ne scan_yaw
    mov w14, #0x1400000
    mov w17, w14
    neg w17, w17
    mov w14, #0x964
    add x13, x0, x14
    mov w15, #32
scan_pitch:
    ldr w16, [x13], #4
    mov w14, #0x1400000
    cmp w16, w14
    b.gt motion
    cmp w16, w17
    b.lt motion
    subs w15, w15, #1
    b.ne scan_pitch
    mov w14, #0x12c4
    add x13, x0, x14
    mov w15, #32
    mov w14, #0x1400000
    mov w17, w14
    neg w17, w17
scan_roll:
    ldr w16, [x13], #4
    cmp w16, w14
    b.gt motion
    cmp w16, w17
    b.lt motion
    subs w15, w15, #1
    b.ne scan_roll
    b skip
motion:
    mov w13, #1
    str w13, [x9, #4]                   // latch: following failures keep status
capture:
    mov w14, #0x1900                    // 6400-byte slot
    mul w15, w11, w14
    add x10, x9, #0x100                 // ring at B8000
    add x10, x10, x15
    mrs x13, cntvct_el0
    str x13, [x10, #56]                 // +0x38 64-bit ARM virtual-counter ticks
    str x0, [x10]                       // +0x00 context pointer
    str w2, [x10, #8]                   // +0x08 actual batch count
    mov w14, #0x8a50
    add x13, x0, x14
    ldr w13, [x13]
    str w13, [x10, #12]                 // +0x0c flags/status word
    str w11, [x10, #52]                 // +0x34 ordinal 0..4
    add x12, x10, #0x40                 // +0x40 yaw array, up to 520 dwords
    mov w14, #4
    add x13, x0, x14
    mov w15, w2
copy_yaw:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy_yaw
    add x12, x10, #0x860                // pitch fixed stride
    mov w14, #0x964
    add x13, x0, x14
    mov w15, w2
copy_pitch:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy_pitch
    mov w14, #0x1080                    // roll fixed stride
    add x12, x10, x14
    mov w14, #0x12c4
    add x13, x0, x14
    mov w15, w2
copy_roll:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy_roll
    cmp w2, #449
    b.lt accel_done
    // Eight evenly-spaced (every64 samples) accelerometer triplets occupy
    // the 96 unused bytes at +0x18A0.  Arrays are signed int32, x0+0x1C24,
    // +0x2584, +0x2EE4 (each 0x960-byte capacity), scale ~1e-6 m/s^2.
    mov w14, #0x18a0
    add x12, x10, x14
    mov w14, #0x1c24
    add x13, x0, x14
    mov w15, #8
copy_acc0:
    ldr w16, [x13]
    str w16, [x12]
    add x13, x13, #256
    add x12, x12, #12
    subs w15, w15, #1
    b.ne copy_acc0
    mov w14, #0x18a4
    add x12, x10, x14
    mov w14, #0x2584
    add x13, x0, x14
    mov w15, #8
copy_acc1:
    ldr w16, [x13]
    str w16, [x12]
    add x13, x13, #256
    add x12, x12, #12
    subs w15, w15, #1
    b.ne copy_acc1
    mov w14, #0x18a8
    add x12, x10, x14
    mov w14, #0x2ee4
    add x13, x0, x14
    mov w15, #8
copy_acc2:
    ldr w16, [x13]
    str w16, [x12]
    add x13, x13, #256
    add x12, x12, #12
    subs w15, w15, #1
    b.ne copy_acc2
accel_done:
    adrp x17, #0x116347000
    ldr x17, [x17, #0x640]              // live BIS struct pointer
    movz x14, #0x9300
    movk x14, #0x1e00, lsl #16
    cmp x17, x14
    b.ne skip
    ldr w14, [x17, #0x4fc]
    cbz w14, skip
    ldr w14, [x17, #0x2fc]
    str w14, [x10, #16]                 // +0x10 raw BIS X
    ldr w14, [x17, #0x300]
    str w14, [x10, #20]                 // +0x14 raw BIS Y
    ldr w14, [x17, #0x304]
    str w14, [x10, #24]                 // +0x18 raw BIS roll
    ldr w14, [x17, #0x4fc]
    str w14, [x10, #28]                 // +0x1c normalizer
    ldr w14, [x17, #0x5a8]
    str w14, [x10, #32]                 // +0x20 raw body X
    ldr w14, [x17, #0x5ac]
    str w14, [x10, #36]                 // +0x24 raw body Y
    ldr w14, [x17, #0x5b0]
    str w14, [x10, #40]                 // +0x28 raw body roll
    str w17, [x10, #44]                 // +0x2c S pointer low 32 bits
    movz w14, #0x5342
    movk w14, #0x3249, lsl #16          // "BSI2"
    str w14, [x10, #48]                 // +0x30 slot format marker
    add w11, w11, #1
    str w11, [x9]                       // publish completed slot
    cmp w11, #5
    b.lt skip
    mov w12, #2
    str w12, [x9, #4]                   // five slots captured: freeze latch
skip:
    b #0x11CAABE34
"""

# Filled from assembly output and checked byte-for-byte by Keystone tests.
FULL_BOOTSTRAP_CODE = bytes.fromhex(
    "f353bba9fd7bbea9103192527086a3723000c0f200023fd6"
    "fd7bc2a8fa010014"
)
FULL_PROBE_CODE = bytes.fromhex(
    "f353bba9090000900ee0835229010e8b10659bd250fea1f2"
    "3000c0f21f0010ebc0000054900d91d270fea1f23000c0f2"
    "1f0010ebe1130054024478b95f200871881300545f800071"
    "431300542b0140b92d0540b9bf090071c0120054bf050071"
    "600500540e28a052f1030e2af103114b0d1000910f048052"
    "b04540b81f020e6b2c0400541f02116beb030054ef050071"
    "41ffff540e28a052f1030e2af103114b8e2c81520d000e8b"
    "0f048052b04540b80e28a0521f020e6b6c0200541f02116b"
    "2b020054ef05007121ffff548e5882520d000e8b0f048052"
    "0e28a052f1030e2af103114bb04540b81f020e6bcc000054"
    "1f02116b8b000054ef05007141ffff546c0000142d008052"
    "2d0500b90e2083526f7d0e1b2a0104914a010f8b4de03bd5"
    "4d1d00f9400100f9420900b90e4a91520d000e8bad0140b9"
    "4d0d00b94b3500b94c0101918e0080520d000e8bef03022a"
    "b04540b8904500b8ef050071a1ffff544c8121918e2c8152"
    "0d000e8bef03022ab04540b8904500b8ef050071a1ffff54"
    "0e1082524c010e8b8e5882520d000e8bef03022ab04540b8"
    "904500b8ef050071a1ffff545f0407714b0400540e148352"
    "4c010e8b8e8483520d000e8b0f018052b00140b9900100b9"
    "ad0104918c310091ef05007161ffff548e1483524c010e8b"
    "8eb084520d000e8b0f018052b00140b9900100b9ad010491"
    "8c310091ef05007161ffff540e1583524c010e8b8edc8552"
    "0d000e8b0f018052b00140b9900100b9ad0104918c310091"
    "ef05007161ffff5491ecfbb0312243f90e6092d20ec0a3f2"
    "3f020eeb610300542efe44b92e0300342efe42b94e1100b9"
    "2e0243b94e1500b92e0643b94e1900b92efe44b94e1d00b9"
    "2eaa45b94e2100b92eae45b94e2500b92eb245b94e2900b9"
    "512d00b94e688a522e49a6724e3100b96b0500112b0100b9"
    "7f1500716b0000544c0080522c0500b9e1d49317"
)

assert FULL_END_ADDR <= 0x11E5C0000


def assemble_bootstrap_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(FULL_BOOTSTRAP_SOURCE, addr=FULL_BOOTSTRAP_ADDR)
    return bytes(enc)


def assemble_probe_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(FULL_PROBE_SOURCE, addr=FULL_PROBE_ADDR)
    return bytes(enc)


@dataclasses.dataclass(frozen=True)
class FullBatchSnapshot:
    ordinal: int
    pointer: int
    batch_count: int
    flags: int
    gyro_yaw: tuple[int, ...]
    gyro_pitch: tuple[int, ...]
    gyro_roll: tuple[int, ...]
    bis_x_raw: int
    bis_y_raw: int
    bis_roll_raw: int
    bis_norm: int
    body_x_raw: int
    body_y_raw: int
    body_roll_raw: int
    bis_pointer: int
    counter_ticks: int = 0
    # Eight accelerometer triplets sampled every 64 gyro samples (about128ms)
    # across a full batch when count>=449. Empty for legacy slots without data.
    accel_samples: tuple[tuple[int, int, int], ...] = ()

    @property
    def lane(self) -> str:
        return "A" if self.pointer == small.IMU_CONTEXT_A else "B" if self.pointer == small.IMU_CONTEXT_B else "?"

    def normalized_bis(self):
        k = small.BIS_NORMALIZE_CONSTANT / self.bis_norm
        return (self.bis_x_raw * k * 1e-6, self.bis_y_raw * k * 1e-6,
                self.bis_roll_raw * 1e-6)

    def as_json(self) -> dict:
        d = dataclasses.asdict(self)
        for n in ("gyro_yaw", "gyro_pitch", "gyro_roll"):
            d[n] = list(d[n])
        d["lane"] = self.lane
        d["normalized_bis"] = list(self.normalized_bis())
        return d


def decode_slot(data: bytes) -> FullBatchSnapshot:
    if len(data) != FULL_SLOT_SIZE:
        raise ValueError(f"full slot must be {FULL_SLOT_SIZE} bytes")
    ptr = struct.unpack_from("<Q", data)[0]
    if ptr not in (small.IMU_CONTEXT_A, small.IMU_CONTEXT_B):
        raise ValueError(f"not a full-batch slot: pointer {ptr:#x}")
    batch, flags = struct.unpack_from("<II", data, 8)
    if not 32 <= batch <= FULL_MAX_SAMPLES:
        raise ValueError(f"invalid slot sample count {batch}")
    (bx, by, br, norm, bodyx, bodyy, bodyr, s_low, marker, ordinal) = struct.unpack_from(
        "<iiiIiiIIII", data, 16)
    counter_ticks = struct.unpack_from("<Q", data, 56)[0]
    accel_samples = tuple(tuple(struct.unpack_from("<iii", data, 0x18A0 + 12 * k))
                          for k in range(8))
    if batch < 449 or not any(any(v != 0 for v in row) for row in accel_samples):
        accel_samples = ()
    if marker != FULL_MARKER:
        raise ValueError(f"wrong full-slot marker {marker:#x}")
    if norm == 0 or ordinal >= FULL_SLOT_COUNT:
        raise ValueError("zero normalizer or invalid ordinal")
    arrays = []
    for off in (FULL_YAW_OFFSET, FULL_PITCH_OFFSET, FULL_ROLL_OFFSET):
        arrays.append(struct.unpack_from(f"<{batch}i", data, off))
    return FullBatchSnapshot(ordinal, ptr, batch, flags, arrays[0], arrays[1], arrays[2],
                             bx, by, br, norm, bodyx, bodyy, bodyr, s_low, counter_ticks,
                             accel_samples)


def encode_slot(snapshot: FullBatchSnapshot) -> bytes:
    """Build a raw full slot for offline tests/fixtures."""
    if not 32 <= snapshot.batch_count <= FULL_MAX_SAMPLES:
        raise ValueError("invalid batch_count")
    out = bytearray(FULL_SLOT_SIZE)
    struct.pack_into("<QII", out, 0, snapshot.pointer, snapshot.batch_count,
                     snapshot.flags)
    struct.pack_into("<iiiIiiIIII", out, 16, snapshot.bis_x_raw,
                     snapshot.bis_y_raw, snapshot.bis_roll_raw, snapshot.bis_norm,
                     snapshot.body_x_raw, snapshot.body_y_raw, snapshot.body_roll_raw,
                     snapshot.bis_pointer, FULL_MARKER, snapshot.ordinal)
    struct.pack_into("<Q", out, 56, snapshot.counter_ticks)
    if snapshot.accel_samples:
        if len(snapshot.accel_samples) != 8:
            raise ValueError("accelerometer sample block must contain 8 triplets")
        for k, row in enumerate(snapshot.accel_samples):
            if len(row) != 3:
                raise ValueError("each accelerometer sample must have X,Y,Z")
            struct.pack_into("<iii", out, 0x18A0 + 12 * k, *row)
    for off, values in zip((FULL_YAW_OFFSET, FULL_PITCH_OFFSET, FULL_ROLL_OFFSET),
                           (snapshot.gyro_yaw, snapshot.gyro_pitch, snapshot.gyro_roll)):
        if len(values) != snapshot.batch_count:
            raise ValueError("array length must equal batch_count")
        struct.pack_into(f"<{len(values)}i", out, off, *values)
    return bytes(out)


def decode_captured(state_qword: int, ring: bytes) -> list[FullBatchSnapshot]:
    if len(ring) < FULL_SLOT_SIZE * FULL_SLOT_COUNT:
        raise ValueError("ring bytes too short")
    count = state_qword & 0xFFFFFFFF
    status = (state_qword >> 32) & 0xFFFFFFFF
    if count > FULL_SLOT_COUNT:
        raise ValueError("invalid state count")
    if status not in (0, 1, 2):
        raise ValueError("invalid latch state")
    return [decode_slot(ring[i * FULL_SLOT_SIZE:(i + 1) * FULL_SLOT_SIZE])
            for i in range(count)]


# ---- Hardware workflow -----------------------------------------------------
def _camera_probe_facade():
    return small


def full_status(c) -> dict:
    model, version = small._camera_identity(c)
    hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    state = small._read_qwords(c, FULL_STATE_ADDR, 1)[0]
    code_ok = small._read_bytes(c, FULL_PROBE_ADDR, len(FULL_PROBE_CODE)) == FULL_PROBE_CODE
    boot_ok = small._read_bytes(c, FULL_BOOTSTRAP_ADDR, len(FULL_BOOTSTRAP_CODE)) == FULL_BOOTSTRAP_CODE
    return {"model": model, "version": version,
            "fw_ok": model == "DC-S9" and version == "0210",
            "hook_original": hook == small.IMU_HOOK_ORIGINAL_QWORD,
            "hook_armed": hook == small.armed_hook_qword(),
            "state_count": state & 0xFFFFFFFF, "state_latch": (state >> 32) & 0xFFFFFFFF,
            "state_mode": state_mode(state),
            "code_matches_full_probe": code_ok, "bootstrap_matches_full_probe": boot_ok}


def state_mode(state_qword: int) -> str:
    """Human-readable meaning of the state qword."""
    count = state_qword & 0xFFFFFFFF
    status = (state_qword >> 32) & 0xFFFFFFFF
    if status == 0:
        return "waiting_for_motion" if count == 0 else "invalid"
    if status == 1:
        return "capturing"
    if status == 2:
        return "idle_on_command" if count == 0 else ("frozen" if count == FULL_SLOT_COUNT else "invalid")
    return "invalid"


def arm_full_probe(c, *, on_command: bool = False) -> dict:
    st = full_status(c)
    if not st["fw_ok"]:
        raise small.ProbeSafetyError(f"expected DC-S9/0210, got {st['model']}/{st['version']}")
    if not st["hook_original"]:
        raise small.ProbeSafetyError("hook is not original; disarm/status first, refusing to layer")
    initial = FULL_STATE_IDLE if on_command else FULL_STATE_WAITING
    small._write_bytes(c, FULL_BOOTSTRAP_ADDR, FULL_BOOTSTRAP_CODE)
    small._write_bytes(c, FULL_PROBE_ADDR, FULL_PROBE_CODE)
    small._write_bytes(c, FULL_STATE_ADDR, struct.pack("<Q", initial))
    if small._read_qwords(c, FULL_STATE_ADDR, 1)[0] != initial:
        raise small.ProbeSafetyError("full state readback mismatch")
    if small._read_bytes(c, FULL_PROBE_ADDR, len(FULL_PROBE_CODE)) != FULL_PROBE_CODE:
        raise small.ProbeSafetyError("full probe code readback mismatch")
    if small._read_bytes(c, FULL_BOOTSTRAP_ADDR, len(FULL_BOOTSTRAP_CODE)) != FULL_BOOTSTRAP_CODE:
        raise small.ProbeSafetyError("full bootstrap readback mismatch")
    small._write_bytes(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()))
    got = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    if got != small.armed_hook_qword():
        raise small.ProbeSafetyError("full hook readback mismatch after arm")
    if on_command:
        return {"armed": True, "mode": "idle_on_command",
                "next": "run `trigger` to capture the next five batches (~5 s)"}
    return {"armed": True, "waiting_for_motion": True,
            "threshold_raw_abs": FULL_TRIGGER_THRESHOLD}


def trigger_full_probe(c) -> dict:
    """Start an immediate capture on a probe armed with on_command=True."""
    st = full_status(c)
    if not (st["fw_ok"] and st["hook_armed"] and st["code_matches_full_probe"]
            and st["bootstrap_matches_full_probe"]):
        raise small.ProbeSafetyError("probe is not armed with the full-batch code; arm --on-command first")
    state = small._read_qwords(c, FULL_STATE_ADDR, 1)[0]
    if state != FULL_STATE_IDLE:
        raise small.ProbeSafetyError(
            f"probe is not idle (state {state:016x}, {state_mode(state)}); refusing to restart a capture")
    small._write_bytes(c, FULL_STATE_ADDR, struct.pack("<Q", FULL_STATE_TRIGGERED))
    after = small._read_qwords(c, FULL_STATE_ADDR, 1)[0]
    if state_mode(after) not in ("capturing", "frozen"):
        raise small.ProbeSafetyError(f"trigger readback unexpected: {after:016x}")
    return {"triggered": True, "state_after": f"{after:016x}", "mode_after": state_mode(after),
            "note": "capture starts at the next IMU handler batch and spans ~5 s"}


def disarm_full_probe(c) -> dict:
    # The hook target/bootstrap is the same scratch page as the validated
    # small probe, so the strict pattern-checked disarm applies unchanged.
    return small.disarm_probe(c)


def dump_full_probe(c, *, slots: list[int] | None = None):
    """Download frozen full slots; hook must be restored first."""
    hook = small._read_qwords(c, small.IMU_HOOK_ADDR, 1)[0]
    if hook != small.IMU_HOOK_ORIGINAL_QWORD:
        raise small.ProbeSafetyError("disarm before dumping full slots")
    state = small._read_qwords(c, FULL_STATE_ADDR, 1)[0]
    count = state & 0xFFFFFFFF
    status = (state >> 32) & 0xFFFFFFFF
    if count > FULL_SLOT_COUNT:
        raise small.ProbeSafetyError("invalid state count")
    wanted = list(range(count)) if slots is None else list(slots)
    rows = []
    for i in wanted:
        if i < 0 or i >= count:
            raise ValueError(f"slot {i} not published (count={count})")
        raw = small._read_bytes(c, FULL_RING_ADDR + i * FULL_SLOT_SIZE, FULL_SLOT_SIZE, fast=True)
        row = decode_slot(raw)
        if row.ordinal != i:
            raise small.ProbeSafetyError(f"slot ordinal mismatch {row.ordinal} != {i}")
        rows.append(row)
    meta = {"format": "S9FULLBATCH1", "state_qword": f"{state:016x}",
            "state_count": count, "state_latch": status,
            "slot_size": FULL_SLOT_SIZE, "trigger_threshold_raw": FULL_TRIGGER_THRESHOLD,
            "counter_ticks_source": "cntvct_el0 at each captured handler call",
            "counter_hz_provisional": OBSERVED_COUNTER_HZ}
    return meta, rows


def write_full_jsonl(path, meta, rows):
    p = Path(path)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"type": "meta", **meta}) + "\n")
        for row in rows:
            f.write(json.dumps({"type": "full_batch", **row.as_json()}) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Trigger-on-motion full gyro-batch RAM probe")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    arm = sub.add_parser("arm")
    arm.add_argument("--on-command", action="store_true",
                     help="arm idle (no motion trigger); start the capture with `trigger`")
    sub.add_parser("trigger")
    sub.add_parser("disarm")
    dp = sub.add_parser("dump")
    dp.add_argument("--out", type=Path, required=True)
    dp.add_argument("--slot", type=int, action="append", default=None,
                    help="slot ordinal to read (repeatable); default all published")
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "status":
                print(json.dumps(full_status(c), indent=2))
            elif args.cmd == "arm":
                print(json.dumps(arm_full_probe(c, on_command=args.on_command)))
            elif args.cmd == "trigger":
                print(json.dumps(trigger_full_probe(c)))
            elif args.cmd == "disarm":
                print(json.dumps(disarm_full_probe(c)))
            elif args.cmd == "dump":
                meta, rows = dump_full_probe(c, slots=args.slot)
                write_full_jsonl(args.out, meta, rows)
                print(json.dumps({"out": str(args.out), **meta}))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"full_batch_probe: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
