#!/usr/bin/env python3
"""In-camera gyro + IBIS logger -> <clip>.JSONL (or .GCSV) on the SD card (DC-S9 FW0210).  RAM-only code.

Three hooks:
  * live hook, ~500 Hz, 0x11C43D3F0: from the recording flag's rise to its fall it stores the stabilizer's live gyro
    (S+0x428..0x430) and, if enabled, the IBIS position (S+0x2FC..0x304) in circular buffers.  It also watches the clip
    number, which the camera advances when it has closed a clip, and so names each finished clip.
  * frame hook, VclAVInputManagerRec::notifyFirstVsync 0x11EE2AEF0, once per recorded frame: stamps each clip's first one.  Frame 1's centre
    of capture is 17.5 ms before it (6K 29.97p and 4K 23.98p); the time since the recording flag varies by half frames in 4K 23.98p.
  * scheduler, ~1 Hz, IMU batch handler 0x11CAABE30: while nothing is recording, posts the writer job for the oldest finished clip.
Clips wait in a queue of 8.  A recording never causes a clip to be dropped: the writer stops when one starts, the clip stays
in memory and its files are written again from the beginning later.  New clips are logged meanwhile, while memory lasts.

Files (Gyroflow).  With IBIS logging a clip whose first frame was measured gets only the .JSONL; otherwise, or with
`arm --raw-files`, all that can be made are written.  Without IBIS logging: only the .GCSV.
  * .GCSV  gyro.  Note: `t0=FRAME0` t=0 is the first video frame, measured; `ESTIMATE` no frame signal, fixed delay used (`--lag-ms`);
           `UNKNOWN` capture did not start with the clip (use Gyroflow's auto-sync).
  * .JSONL gyro + IBIS for Gyroflow (Omni) 1.3.0 (`arm --ibis-hz N`).  Frame rate, size and readout are set when arming.
  * .IBS   raw IBIS (128-byte header + 8-byte records, ibis_log.py), kept as the unprocessed source.
"""
from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import time

from . import camera_probe as small
from . import full_batch_probe as fbp
from . import highrate_bis_probe as hb

# ---- memory ------------------------------------------------------------------
BOOTSTRAP_ADDR, BOOTSTRAP_CODE = fbp.FULL_BOOTSTRAP_ADDR, fbp.FULL_BOOTSTRAP_CODE   # flushes the I-cache, then CODE_ADDR + 4
CODE_ADDR, CODE_LIMIT = fbp.FULL_PROBE_ADDR, 0x11E5B7F00
TEXT_ADDR, TEXT_SIZE = 0x11E5B8000, 0x7000
TEXT_FLUSH_AT, JSON_FLUSH_AT = 0x6F00, 0x6000      # a GCSV line is < 64 B, a JSONL frame < 4 KB
CTRL_ADDR = 0x11E5C0000
CTRL_SIZE, JSON_PAGE, JSON_PAGE_SIZE = 0x880, CTRL_ADDR + 0x900, 0x700
RING_ADDR, RING_END = 0x11E5C1000, 0x11E676000
SAMPLE_BYTES, SHIFT = 6, 12                        # int16 = raw >> 12
RING_CAPACITY = (RING_END - RING_ADDR) // SAMPLE_BYTES
IBIS_RECORD_SIZE, IBIS_SHIFT, NORM_SHIFT = 8, 7, 4

# ---- firmware ------------------------------------------------------------------
JOB_POST, WRITE_FILE, APPEND_FILE, SPRINTF = 0x11CBE9810, 0x11CB245C0, 0x11CB24620, 0x11C337314
DRIVE_BYTE, CLIPNUM_ADDR = 0x10FA4C333, 0x10F825A62
IMU_RESUME = small.IMU_RESUME_ADDR
IBIS_SITE, IBIS_ORIGINAL_QWORD, IBIS_RESUME = hb.TARGET_ADDR, hb.TARGET_ORIGINAL_QWORD, hb.TARGET_RESUME_ADDR
BIS_GLOBAL, BIS_STRUCT, BIS_LIVE_GYRO = small.BIS_SOURCE_GLOBAL, small.BIS_STRUCT_ADDR, 0x428
REC_SIGNAL = (0x116AEA800, 0xFF, 0x01)
FRAME_SITE, FRAME_ORIGINAL_QWORD = 0x11EE2AEF0, 0xAA0003F3A9BC53F3      # stp x19, x20, [sp, #-0x40]!  (as in enc_event_probe)

# ---- timing --------------------------------------------------------------------
COUNTER_HZ, SAMPLE_TICKS = 24_000_000, 48_000
LAG_MS_DEFAULT = 458                               # fallback only: recording flag -> centre of capture of frame 1, 6K 29.97p
FRAME_LEAD_TICKS = 420_000                         # 17.5 ms: centre of capture of frame 1 -> first recording vsync (PHASE2 §11)
FRAME_MIN_TICKS, FRAME_MAX_TICKS = 4_800_000, 36_000_000     # plausible vsync: 0.2..1.5 s after the flag
IBIS_LATE_US = 11_000                              # Gyroflow (Omni) wants the position logged this much after a row's time (PHASE2 §10)
IBIS_PER_FRAME = 8
SETTLE_BATCHES, NAME_TIMEOUT, MAX_FAILS = 2, 10, 10
QUEUE, MIN_FREE = 8, 1000                          # clips; free samples needed to start logging another one

# ---- control page ----------------------------------------------------------------
C_BUSY, C_CLIPS, C_LOST, C_CAP, C_G_W, C_G_R = 0x00, 0x04, 0x08, 0x0C, 0x10, 0x14
C_I_CAP, C_I_W, C_I_R, C_DECIM, C_PHASE = 0x18, 0x1C, 0x20, 0x24, 0x28
C_REC_ADDR, C_REC_MASK, C_REC_VALUE = 0x30, 0x38, 0x3C
C_LAG, C_HDR_LEN, C_HDR_T0, C_HEAD, C_TAIL, C_CALLS, C_IMU, C_MAX_DT = 0x40, 0x44, 0x48, 0x4C, 0x50, 0x54, 0x58, 0x5C
C_T_PREV, C_PREV_FLAG, C_CUR, C_BAD, C_CLAMPED = 0x60, 0x68, 0x6C, 0x70, 0x74
C_SETTLE, C_FAILS, C_ABORTS, C_POST_RET, C_LAST_ERR, C_RUNS, C_ZERO = 0x78, 0x7C, 0x80, 0x84, 0x88, 0x8C, 0x90
C_SKIPPED, C_LAST_FILE, C_I_RING, C_BYTES, C_NUM = 0x98, 0x9C, 0xA0, 0xA8, 0xAC
C_VALID, C_TMP_T, C_TMP_K, C_TMP_F, C_TMP_REC = 0xB4, 0xB8, 0xC0, 0xC4, 0xC8      # scratch: live hook, then writer
C_USED_LAG, C_MEASURED, C_FRAMES = 0xD0, 0xD4, 0xD8             # start delay of the clip written last (ticks), measured?, frame-hook calls
C_RAW = 0xDC                                       # 1: write .GCSV and .IBS also when there is a .JSONL
C_PATH, C_FMT_PATH, C_FMT_LINE, C_FMT_IBS, C_HEADER = 0x100, 0x140, 0x180, 0x1A0, 0x200
C_QUEUE, C_IBS_HDR = 0x600, 0x800
HEADER_MAX = C_QUEUE - C_HEADER
# queue entry (64 bytes): state 1 capturing, 2 ended, 3 named (ready to write)
D_STATE, D_EDGE_OK, D_G_START, D_N, D_T_FIRST, D_T_LAST, D_I_START, D_I_N = 0x00, 0x04, 0x08, 0x0C, 0x10, 0x18, 0x20, 0x24
D_PREV, D_NUM, D_FLAGS, D_WAIT, D_FRAME = 0x28, 0x2C, 0x30, 0x34, 0x38      # clip numbers as folder | file << 16; first vsync
F_TRUNC, F_GUESSED, F_IBIS_TRUNC = 1, 2, 4
# JSONL page, offsets from CTRL_ADDR
J = JSON_PAGE - CTRL_ADDR
J_HEAD, J_PRE, J_FRAME, J_IMU, J_MID, J_IBIS, J_END, J_FMT_PATH = J, J + 0x300, J + 0x340, J + 0x400, J + 0x480, J + 0x490, J + 0x520, J + 0x530
J_NUM, J_DEN, J_READOUT, J_LATE, J_HEAD_LEN = J + 0x570, J + 0x574, J + 0x578, J + 0x57C, J + 0x580
# .IBS header
IBIS_MAGIC, IBIS_HEADER_SIZE = b"S9IBIS2\0", 0x80
I_FMT, I_DECIM, I_N, I_TRUNC, I_T_FIRST, I_T_LAST, I_T_RISE, I_LAG = 0x08, 0x0C, 0x10, 0x18, 0x20, 0x28, 0x30, 0x40
I_MAX_DT, I_BAD, I_FOLDER, I_FILE, I_SHIFTS, I_CUT_OK, I_CLAMPED = 0x50, 0x54, 0x58, 0x5C, 0x60, 0x64, 0x68

FMT_PATH = b"a:\\DCIM\\%03d_PANA\\P%03d%04d.GCSV"
FMT_IBS = b"a:\\DCIM\\%03d_PANA\\P%03d%04d.IBS"
FMT_JSONL = b"a:\\DCIM\\%03d_PANA\\P%03d%04d.JSONL"
FMT_LINE = b"%u,%d,%d,%d\n"
GSCALE = (1 << SHIFT) * 1e-6 * math.pi / 180.0
T0_FRAME0, T0_ESTIMATE, T0_UNKNOWN = b"FRAME0  ", b"ESTIMATE", b"UNKNOWN "
JSON_PRE = b'{"magicString":"GyroflowProtobuf","protocolVersion":1,"frame":{'
JSON_IMU = b'{"sampleTimestampUs":%d,"gyroscopeX":%de-6,"gyroscopeY":%de-6,"gyroscopeZ":%de-6},'
JSON_MID = b'],"ibis":['
JSON_IBIS = b'{"sampleTimestampUs":%d,"shiftXNm":%d,"shiftYNm":%d,"rollAngleDegrees":%de-6},'
JSON_END = b']}}\n'
FRAME_RATES = {"23.98": (24000, 1001), "24": (24, 1), "25": (25, 1), "29.97": (30000, 1001), "47.95": (48000, 1001),
               "48": (48, 1), "50": (50, 1), "59.94": (60000, 1001)}


def header_for(t0: bytes, readout_ms: float | None = None) -> bytes:
    readout = "" if readout_ms is None else f"frame_readout_time,{readout_ms:g}\nframe_readout_direction,0\n"
    return ("GYROFLOW IMU LOG\nversion,1.3\nid,Panasonic_DC-S9_in_camera_logger\norientation,xyZ\n"
            f"note,in-camera RAM logger; 500 Hz; source=LIVE; t0={t0.decode()}\n"
            f"vendor,Panasonic\n{readout}tscale,0.000001\ngscale,{GSCALE!r}\nt,gx,gy,gz\n").encode("ascii")


def json_strings(fps: str, frame: tuple[int, int], crop: tuple[int, int], readout_ms: float) -> tuple[bytes, bytes]:
    """(start of the first line, per-frame format).  Pixel pitch 5980 nm at the sensor; crop in sensor pixels."""
    num, den = FRAME_RATES[fps]
    rate = json.dumps(num / den)
    head = ('{"magicString":"GyroflowProtobuf","protocolVersion":1,"header":{"camera":{"cameraBrand":"Panasonic","cameraModel":"DC-S9",'
            '"pixelPitchXNm":5980,"pixelPitchYNm":5980,"sensorPixelWidth":5952,"sensorPixelHeight":3968,"imuOrientation":"xyZ"},'
            f'"clip":{{"frameWidth":{frame[0]},"frameHeight":{frame[1]},"recordFrameRate":{rate},"sensorFrameRate":{rate},"fileFrameRate":{rate},'
            f'"imuSampleRate":500,"pixelAspectRatio":1.0,"frameReadoutTimeUs":{round(readout_ms * 1000)},"frameReadoutDirection":"TopToBottom"}}}},"frame":{{').encode()
    x, y = (5952 - crop[0]) // 2, (3968 - crop[1]) // 2
    fmt = (f'"startTimestampUs":%d,"endTimestampUs":%d,"frameNumber":%d,"cropX":{x},"cropY":{y},"cropWidth":{crop[0]},"cropHeight":{crop[1]},"imu":[').encode()
    return head, fmt


# ---- camera code -------------------------------------------------------------------
def _mov64(reg: str, value: int) -> str:
    parts = [(value >> s) & 0xFFFF for s in (0, 16, 32, 48)]
    return "\n    ".join([f"movz {reg}, #{parts[0]:#x}"] + [f"movk {reg}, #{p:#x}, lsl #{16 * i}" for i, p in enumerate(parts) if i and p])


def _call(addr: int) -> str:
    return f"{_mov64('x16', addr)}\n    blr x16"


def _inc(off: int, base: str = "x9", tmp: str = "w14") -> str:
    return f"ldr {tmp}, [{base}, #{off:#x}]\n    add {tmp}, {tmp}, #1\n    str {tmp}, [{base}, #{off:#x}]"


def _sat16(reg: str, label: str, shift: int) -> str:
    return f"""asr {reg}, {reg}, #{shift}
    sxth w11, {reg}
    cmp w11, {reg}
    b.eq {label}
    asr {reg}, {reg}, #31
    eor {reg}, {reg}, #0x7fff
    {_inc(C_CLAMPED, tmp='w11')}
{label}:"""


def _word(b: bytes) -> int:
    return int.from_bytes(b, "little")


def _text(fmt_off: int) -> str:
    """sprintf the format at CTRL+fmt_off to the end of the text buffer (arguments already in w2..w5)."""
    return f"""add x0, x24, w25, uxtw
    add x1, x19, #{fmt_off:#x}
    {_call(SPRINTF)}
    add w25, w25, w0"""


def _path(fmt_off: int) -> str:
    return f"""ldr w4, [x20, #{D_NUM:#x}]
    and w2, w4, #0xffff
    mov w3, w2
    lsr w4, w4, #16
    add x0, x19, #{C_PATH:#x}
    add x1, x19, #{fmt_off:#x}
    {_call(SPRINTF)}"""


LOGGER_SOURCE = f"""
    stp x19, x20, [sp, #-0x50]!        // displaced instruction (the bootstrap enters at +4)
    // ==== scheduler, once per IMU batch (~1 s); uses x9-x16 ====
    {_mov64('x9', CTRL_ADDR)}
    {_inc(C_IMU)}
    ldr w10, [x9, #{C_BUSY:#x}]
    cbnz w10, s_out
    ldr w10, [x9, #{C_TAIL:#x}]
    ldr w11, [x9, #{C_HEAD:#x}]
    cmp w10, w11
    b.eq s_wait
    and w10, w10, #{QUEUE - 1}
    add x12, x9, #{C_QUEUE:#x}
    add x12, x12, x10, lsl #6          // oldest clip
    ldr w13, [x12]
    cmp w13, #2
    b.ne s_named
    ldr w14, [x12, #{D_WAIT:#x}]       // ended, but the camera has not advanced the clip number yet
    add w14, w14, #1
    str w14, [x12, #{D_WAIT:#x}]
    cmp w14, #{NAME_TIMEOUT}
    b.lo s_wait
    ldr w14, [x12, #{D_PREV:#x}]
    add w14, w14, #1, lsl #12          // guess: previous file number + 1
    add w14, w14, #15, lsl #12
    str w14, [x12, #{D_NUM:#x}]
    ldr w14, [x12, #{D_FLAGS:#x}]
    orr w14, w14, #{F_GUESSED}
    str w14, [x12, #{D_FLAGS:#x}]
    mov w14, #3
    dmb ish
    str w14, [x12]
    b s_wait
s_named:
    cmp w13, #3
    b.ne s_wait
    ldr x11, [x9, #{C_REC_ADDR:#x}]
    ldr w14, [x11]
    ldr w15, [x9, #{C_REC_MASK:#x}]
    and w14, w14, w15
    ldr w15, [x9, #{C_REC_VALUE:#x}]
    cmp w14, w15
    b.eq s_wait                        // recording: the clip waits in memory
    ldr w14, [x9, #{C_SETTLE:#x}]
    add w14, w14, #1
    str w14, [x9, #{C_SETTLE:#x}]
    cmp w14, #{SETTLE_BATCHES}
    b.lo s_out
    mov w14, #1
    str w14, [x9, #{C_BUSY:#x}]
    dmb ish
    sub sp, sp, #0x60
    stp x0, x1, [sp]
    stp x2, x3, [sp, #0x10]
    stp x4, x5, [sp, #0x20]
    stp x6, x7, [sp, #0x30]
    stp x8, x30, [sp, #0x40]
    adr x0, writer
    mov x1, #0
    mov x2, #0
    add x3, x9, #{C_ZERO:#x}
    {_call(JOB_POST)}
    {_mov64('x9', CTRL_ADDR)}
    str w0, [x9, #{C_POST_RET:#x}]
    cbz w0, s_posted
    str wzr, [x9, #{C_BUSY:#x}]        // could not post: try again after settling
s_posted:
    str wzr, [x9, #{C_SETTLE:#x}]
    ldp x0, x1, [sp]
    ldp x2, x3, [sp, #0x10]
    ldp x4, x5, [sp, #0x20]
    ldp x6, x7, [sp, #0x30]
    ldp x8, x30, [sp, #0x40]
    add sp, sp, #0x60
    b s_out
s_wait:
    str wzr, [x9, #{C_SETTLE:#x}]
s_out:
    b #{IMU_RESUME:#x}

    // ==== writer job.  x19 control page, x20 clip, x24/w25 text buffer and length ====
writer:
    stp x29, x30, [sp, #-0x60]!
    mov x29, sp
    stp x19, x20, [sp, #0x10]
    stp x21, x22, [sp, #0x20]
    stp x23, x24, [sp, #0x30]
    stp x25, x26, [sp, #0x40]
    stp x27, x28, [sp, #0x50]
    dmb ish
    {_mov64('x19', CTRL_ADDR)}
    {_inc(C_RUNS, 'x19', 'w0')}
    ldr w0, [x19, #{C_TAIL:#x}]
    and w0, w0, #{QUEUE - 1}
    add x20, x19, #{C_QUEUE:#x}
    add x20, x20, x0, lsl #6
    {_mov64('x24', TEXT_ADDR)}
    mov w25, #0
    str wzr, [x19, #{C_BYTES:#x}]
    // samples before frame 1
    mov w21, #0
    ldr w4, [x19, #{C_LAG:#x}]         // start delay: measured from the first recorded frame, else the fixed one
    mov w5, #0
    {_mov64('x6', _word(T0_ESTIMATE))}
    ldr x0, [x20, #{D_FRAME:#x}]
    cbz x0, w_lag_known
    ldr x1, [x20, #{D_T_FIRST:#x}]
    sub x0, x0, x1
    {_mov64('x1', FRAME_MAX_TICKS)}
    cmp x0, x1
    b.hi w_lag_known
    {_mov64('x1', FRAME_LEAD_TICKS)}
    sub w4, w0, w1
    mov w5, #1
    {_mov64('x6', _word(T0_FRAME0))}
w_lag_known:
    str w4, [x19, #{C_USED_LAG:#x}]
    str w5, [x19, #{C_MEASURED:#x}]
    {_mov64('x1', _word(T0_UNKNOWN))}
    ldr w0, [x20, #{D_EDGE_OK:#x}]
    cbz w0, w_cut_done
    mov w0, w4
    mov w2, #{SAMPLE_TICKS // 2}
    add w0, w0, w2
    mov w2, #{SAMPLE_TICKS}
    udiv w0, w0, w2
    ldr w2, [x20, #{D_N:#x}]
    cmp w0, w2
    b.hs w_cut_done
    mov w21, w0
    mov x1, x6
w_cut_done:
    ldr w0, [x19, #{C_HDR_T0:#x}]
    add x0, x19, x0
    str x1, [x0]
    // ---- a clip that gets a well-aligned JSONL gets only that ----
    ldr w0, [x19, #{C_RAW:#x}]
    cbnz w0, w_raw
    ldr w0, [x20, #{D_I_N:#x}]
    cmp w0, #2
    b.lo w_raw
    cbz w21, w_raw
    ldr w0, [x19, #{C_MEASURED:#x}]
    cbnz w0, w_jsonl
w_raw:
    // ---- GCSV ----
    {_path(C_FMT_PATH)}
    add x1, x19, #{C_HEADER:#x}
    ldr w2, [x19, #{C_HDR_LEN:#x}]
    bl new_file
    cbnz w0, w_stopped
    mov w22, w21                       // sample
    mov w23, #0                        // time, us
g_line:
    ldr w0, [x20, #{D_N:#x}]
    cmp w22, w0
    b.hs g_end
    mov w0, w22
    bl gyro_ptr
    mov w2, w23
    ldrsh w3, [x0]
    ldrsh w4, [x0, #2]
    ldrsh w5, [x0, #4]
    {_text(C_FMT_LINE)}
    add w22, w22, #1
    add w23, w23, #2000
    mov w0, #{TEXT_FLUSH_AT:#x}
    cmp w25, w0
    b.lo g_line
    bl flush
    cbnz w0, w_stopped
    b g_line
g_end:
    bl flush
    cbnz w0, w_stopped
    ldr w0, [x20, #{D_I_N:#x}]
    cmp w0, #2
    b.lo w_success
    // ---- raw IBIS ----
    add x26, x19, #{C_IBS_HDR:#x}
    ldr w1, [x19, #{C_DECIM:#x}]
    str w1, [x26, #{I_DECIM:#x}]
    str w0, [x26, #{I_N:#x}]
    ldr x2, [x20, #{D_T_FIRST:#x}]
    str x2, [x26, #{I_T_FIRST:#x}]
    ldr w3, [x20, #{D_EDGE_OK:#x}]
    str w3, [x26, #{I_CUT_OK:#x}]
    cmp w3, #0
    csel x3, x2, xzr, ne
    str x3, [x26, #{I_T_RISE:#x}]
    ldr x4, [x20, #{D_T_LAST:#x}]
    sub x4, x4, x2                     // last IBIS time = first + span * (i_n - 1) * decim / (n - 1)
    sub w0, w0, #1
    mul w0, w0, w1
    mul x4, x4, x0
    ldr w0, [x20, #{D_N:#x}]
    sub w0, w0, #1
    udiv x4, x4, x0
    add x4, x4, x2
    str x4, [x26, #{I_T_LAST:#x}]
    ldr w0, [x19, #{C_USED_LAG:#x}]
    str w0, [x26, #{I_LAG:#x}]
    ldr w0, [x19, #{C_MAX_DT:#x}]
    str w0, [x26, #{I_MAX_DT:#x}]
    ldr w0, [x19, #{C_BAD:#x}]
    str w0, [x26, #{I_BAD:#x}]
    ldr w0, [x19, #{C_CLAMPED:#x}]
    str w0, [x26, #{I_CLAMPED:#x}]
    ldr w0, [x20, #{D_FLAGS:#x}]
    and w0, w0, #{F_IBIS_TRUNC}
    str w0, [x26, #{I_TRUNC:#x}]
    ldr w0, [x20, #{D_NUM:#x}]
    and w1, w0, #0xffff
    str w1, [x26, #{I_FOLDER:#x}]
    lsr w0, w0, #16
    str w0, [x26, #{I_FILE:#x}]
    {_path(C_FMT_IBS)}
    mov x1, x26
    mov w2, #{IBIS_HEADER_SIZE:#x}
    bl new_file
    cbnz w0, w_stopped
    mov w22, #0
i_copy:                                // 512 records at a time through the text buffer (the ring wraps)
    ldr w0, [x20, #{D_I_N:#x}]
    cmp w22, w0
    b.hs i_copied
    mov w0, w22
    bl ibis_ptr
    ldr x1, [x0]
    str x1, [x24, w25, uxtw]
    add w25, w25, #{IBIS_RECORD_SIZE}
    add w22, w22, #1
    mov w0, #{TEXT_FLUSH_AT:#x}
    cmp w25, w0
    b.lo i_copy
    bl flush
    cbnz w0, w_stopped
    b i_copy
i_copied:
    bl flush
    cbnz w0, w_stopped
    // ---- JSONL.  w22 frame, w26 its first-row time, w27 the next one's (us, 0 = centre of capture of frame 1) ----
w_jsonl:
    cbz w21, w_success                 // no known start: nothing to align the frames to
    {_path(J_FMT_PATH)}
    add x1, x19, #{J_HEAD:#x}
    ldr w2, [x19, #{J_HEAD_LEN:#x}]
    bl new_file
    cbnz w0, w_stopped
    mov w22, #0
    mov w0, #0
    bl frame_start
    mov w27, w0
j_frame:
    mov w26, w27
    add w0, w22, #1
    bl frame_start
    mov w27, w0
    bl lag_us                          // enough data for this whole frame?
    add w1, w27, w0
    mov w2, #2000
    udiv w3, w1, w2
    ldr w4, [x20, #{D_N:#x}]
    add w3, w3, #1
    cmp w3, w4
    b.hs j_end
    ldr w3, [x19, #{J_LATE:#x}]
    add w1, w1, w3
    ldr w3, [x19, #{C_DECIM:#x}]
    mul w2, w2, w3
    udiv w3, w1, w2
    ldr w4, [x20, #{D_I_N:#x}]
    add w3, w3, #2
    cmp w3, w4
    b.hs j_end
    cbz w22, j_open                    // the first line's start was written with the header
    {_text(J_PRE)}
j_open:
    mov w2, w26
    ldr w3, [x19, #{J_READOUT:#x}]
    add w3, w3, w2
    add w4, w22, #1
    {_text(J_FRAME)}
    bl lag_us
    mov w28, w0
    add w1, w26, w28                   // first sample at or after the frame's start
    mov w2, #2000
    add w1, w1, #1999
    udiv w23, w1, w2
j_imu:
    mov w2, #2000
    mul w2, w23, w2
    sub w2, w2, w28
    cmp w2, w27
    b.ge j_imu_done
    mov w0, w23
    str w2, [x19, #{C_TMP_T:#x}]
    bl gyro_ptr
    ldr w2, [x19, #{C_TMP_T:#x}]
    ldrsh w3, [x0]
    ldrsh w4, [x0, #2]
    ldrsh w5, [x0, #4]
    lsl w3, w3, #{SHIFT}
    lsl w4, w4, #{SHIFT}
    lsl w5, w5, #{SHIFT}
    {_text(J_IMU)}
    add w23, w23, #1
    b j_imu
j_imu_done:
    sub w25, w25, #1                   // drop the last comma
    {_text(J_MID)}
    mov w23, #0
j_ibis:
    sub w2, w27, w26
    mul w2, w2, w23
    lsr w2, w2, #3
    add w2, w2, w26                    // evenly spaced: Gyroflow assumes one spacing for the whole clip
    str w2, [x19, #{C_TMP_T:#x}]
    ldr w0, [x19, #{J_LATE:#x}]
    add w0, w0, w2
    add w0, w0, w28
    ldr w1, [x19, #{C_DECIM:#x}]
    mov w3, #2000
    mul w1, w1, w3
    udiv w3, w0, w1
    msub w15, w3, w1, w0               // interpolate between records w3 and w3 + 1
    stp w3, w15, [x19, #{C_TMP_K:#x}]
    add w0, w3, #1
    bl ibis_ptr
    ldr x4, [x0]
    str x4, [x19, #{C_TMP_REC:#x}]
    ldr w0, [x19, #{C_TMP_K:#x}]
    bl ibis_ptr
    add x1, x19, #{C_TMP_REC:#x}
    ldr w15, [x19, #{C_TMP_F:#x}]
    ldr w14, [x19, #{C_DECIM:#x}]
    mov w13, #2000
    mul w14, w14, w13
    ldrsh w4, [x0, #2]
    ldrsh w5, [x0, #4]
    ldrsh w3, [x0]
    ldrsh w6, [x1]
    ldrsh w7, [x1, #2]
    ldrsh w8, [x1, #4]
    sub w6, w6, w3
    sub w7, w7, w4
    sub w8, w8, w5
    smull x6, w6, w15
    smull x7, w7, w15
    smull x8, w8, w15
    lsl x6, x6, #{IBIS_SHIFT}
    lsl x7, x7, #{IBIS_SHIFT}
    lsl x8, x8, #{IBIS_SHIFT}
    sdiv x6, x6, x14
    sdiv x7, x7, x14
    sdiv x8, x8, x14
    add w3, w6, w3, lsl #{IBIS_SHIFT}
    add w4, w7, w4, lsl #{IBIS_SHIFT}
    neg w4, w4                         // image y points down
    add w5, w8, w5, lsl #{IBIS_SHIFT}
    ldr w2, [x19, #{C_TMP_T:#x}]
    {_text(J_IBIS)}
    add w23, w23, #1
    cmp w23, #{IBIS_PER_FRAME}
    b.lo j_ibis
    sub w25, w25, #1
    {_text(J_END)}
    add w22, w22, #1
    mov w0, #{JSON_FLUSH_AT:#x}
    cmp w25, w0
    b.lo j_frame
    bl flush
    cbnz w0, w_stopped
    b j_frame
j_end:
    bl flush
    cbnz w0, w_stopped
w_success:
    {_inc(C_CLIPS, 'x19', 'w0')}
    ldr w0, [x20, #{D_NUM:#x}]
    str w0, [x19, #{C_LAST_FILE:#x}]
w_release:                             // free the clip's memory and queue slot
    ldr w0, [x20, #{D_G_START:#x}]
    ldr w1, [x20, #{D_N:#x}]
    add w0, w0, w1
    str w0, [x19, #{C_G_R:#x}]
    ldr w0, [x20, #{D_I_START:#x}]
    ldr w1, [x20, #{D_I_N:#x}]
    add w0, w0, w1
    str w0, [x19, #{C_I_R:#x}]
    str wzr, [x19, #{C_FAILS:#x}]
    str wzr, [x20]
    dmb ish
    {_inc(C_TAIL, 'x19', 'w0')}
    b w_exit
w_stopped:                             // w0: 1 = a recording started, 2 = the camera refused the file
    cmp w0, #1
    b.ne w_failed
    {_inc(C_ABORTS, 'x19', 'w0')}
    b w_exit                           // stays queued, written again from the beginning
w_failed:
    bl recording
    cbnz w0, w_exit                    // a recording got in the way: does not count
    ldr w0, [x19, #{C_FAILS:#x}]
    add w0, w0, #1
    str w0, [x19, #{C_FAILS:#x}]
    cmp w0, #{MAX_FAILS}
    b.lo w_exit
    {_inc(C_LOST, 'x19', 'w0')}
    b w_release
w_exit:
    dmb ish
    str wzr, [x19, #{C_BUSY:#x}]
    ldp x19, x20, [sp, #0x10]
    ldp x21, x22, [sp, #0x20]
    ldp x23, x24, [sp, #0x30]
    ldp x25, x26, [sp, #0x40]
    ldp x27, x28, [sp, #0x50]
    ldp x29, x30, [sp], #0x60
    mov w0, #0
    ret

recording:                             // -> w0 1 while the recording flag is set; uses w0-w2
    ldr x0, [x19, #{C_REC_ADDR:#x}]
    ldr w0, [x0]
    ldr w1, [x19, #{C_REC_MASK:#x}]
    and w0, w0, w1
    ldr w1, [x19, #{C_REC_VALUE:#x}]
    cmp w0, w1
    cset w0, eq
    ret
gyro_ptr:                              // w0 sample of the clip -> x0 address; uses x0-x2
    ldr w1, [x20, #{D_G_START:#x}]
    add w0, w0, w1
    ldr w1, [x19, #{C_CAP:#x}]
    udiv w2, w0, w1
    msub w0, w2, w1, w0
    add w0, w0, w0, lsl #1
    {_mov64('x1', RING_ADDR)}
    add x0, x1, x0, lsl #1
    ret
ibis_ptr:                              // w0 record of the clip -> x0 address; uses x0-x2
    ldr w1, [x20, #{D_I_START:#x}]
    add w0, w0, w1
    ldr w1, [x19, #{C_I_CAP:#x}]
    udiv w2, w0, w1
    msub w0, w2, w1, w0
    ldr x1, [x19, #{C_I_RING:#x}]
    add x0, x1, x0, lsl #3
    ret
frame_start:                           // w0 frame index -> w0 first-row time in us; uses x0-x3
    ldr w1, [x19, #{J_DEN:#x}]
    umull x0, w0, w1
    {_mov64('x1', 1_000_000)}
    mul x0, x0, x1
    ldr w1, [x19, #{J_NUM:#x}]
    add x0, x0, x1, lsr #1
    udiv x0, x0, x1
    ldr w1, [x19, #{J_READOUT:#x}]
    sub w0, w0, w1, lsr #1
    ret
lag_us:                                // -> w0; uses w0, w1
    ldr w0, [x19, #{C_USED_LAG:#x}]
    mov w1, #{COUNTER_HZ // 1_000_000}
    udiv w0, w0, w1
    ret
new_file:                              // x1 data, w2 length: create the file at C_PATH -> w0 0 ok, 1 recording, 2 failed
    stp x29, x30, [sp, #-0x20]!
    stp x1, x2, [sp, #0x10]
    bl recording
    cbnz w0, f_ret
    dsb sy
    add x0, x19, #{C_PATH:#x}
    ldp x1, x2, [sp, #0x10]
    {_call(WRITE_FILE)}
    ldr w2, [sp, #0x18]
    b f_check
flush:                                 // append the text buffer -> as new_file
    stp x29, x30, [sp, #-0x20]!
    str x25, [sp, #0x18]
    mov w0, #0
    cbz w25, f_ret
    bl recording
    cbnz w0, f_ret
    dsb sy
    add x0, x19, #{C_PATH:#x}
    mov x1, x24
    mov w2, w25
    {_call(APPEND_FILE)}
    ldr w2, [sp, #0x18]
    mov w25, #0
f_check:
    cmp w0, w2
    b.ne f_bad
    ldr w1, [x19, #{C_BYTES:#x}]
    add w1, w1, w0
    str w1, [x19, #{C_BYTES:#x}]
    mov w0, #0
    b f_ret
f_bad:
    str w0, [x19, #{C_LAST_ERR:#x}]
    mov w0, #2
f_ret:
    ldp x29, x30, [sp], #0x20
    ret

    // ==== live hook, ~500 Hz.  Uses x9-x17 only.  w12 recording now, w15 recording at the previous call ====
live_entry:
    {_mov64('x9', CTRL_ADDR)}
    ldr x11, [x9, #{C_REC_ADDR:#x}]
    cbz x11, l_out
    mrs x13, cntvct_el0
    {_inc(C_CALLS)}
    ldr w12, [x11]
    ldr w14, [x9, #{C_REC_MASK:#x}]
    and w12, w12, w14
    ldr w14, [x9, #{C_REC_VALUE:#x}]
    cmp w12, w14
    cset w12, eq
    ldr w15, [x9, #{C_PREV_FLAG:#x}]
    str w12, [x9, #{C_PREV_FLAG:#x}]
    ldr x14, [x9, #{C_T_PREV:#x}]
    str x13, [x9, #{C_T_PREV:#x}]
    ldr w10, [x9, #{C_CUR:#x}]
    cbz w10, l_not_capturing
    sub x14, x13, x14                  // longest gap between calls while capturing
    ldr w11, [x9, #{C_MAX_DT:#x}]
    cmp w14, w11
    b.ls l_gap_ok
    str w14, [x9, #{C_MAX_DT:#x}]
l_gap_ok:
    cbnz w12, l_number
    ldr w14, [x9, #{C_HEAD:#x}]        // recording ended: the newest clip is complete
    sub w14, w14, #1
    and w14, w14, #{QUEUE - 1}
    add x11, x9, #{C_QUEUE:#x}
    add x11, x11, x14, lsl #6
    mov w14, #2
    dmb ish
    str w14, [x11]
    str wzr, [x9, #{C_CUR:#x}]
l_not_capturing:
l_number:                              // has the camera advanced its clip number?
    {_mov64('x11', CLIPNUM_ADDR)}
    ldrh w14, [x11]
    ldrh w16, [x11, #2]
    orr w14, w14, w16, lsl #16
    ldr w16, [x9, #{C_NUM:#x}]
    cmp w14, w16
    b.eq l_number_done
    str w14, [x9, #{C_NUM:#x}]         // w14 new number: it belongs to the oldest ended clip without a name
    ldr w16, [x9, #{C_TAIL:#x}]
    mov w17, #0                        // 1 once given away
l_scan:
    ldr w10, [x9, #{C_HEAD:#x}]
    cmp w16, w10
    b.eq l_number_done
    and w10, w16, #{QUEUE - 1}
    add x11, x9, #{C_QUEUE:#x}
    add x11, x11, x10, lsl #6
    add w16, w16, #1
    ldr w10, [x11]
    cmp w10, #2
    b.ne l_later
    cbnz w17, l_later
    str w14, [x11, #{D_NUM:#x}]
    mov w10, #3
    dmb ish
    str w10, [x11]
    mov w17, #1
    b l_scan
l_later:
    cmp w10, #3
    b.eq l_scan
    str w14, [x11, #{D_PREV:#x}]       // a later clip: this is now the number before it
    b l_scan
l_number_done:
    cbz w12, l_out
    ldr w10, [x9, #{C_CUR:#x}]
    cbnz w10, l_capture
    cmp w15, #1
    b.eq l_out                         // this recording was already turned down
    ldr w10, [x9, #{C_HEAD:#x}]
    ldr w16, [x9, #{C_TAIL:#x}]
    sub w16, w10, w16
    cmp w16, #{QUEUE}
    b.hs l_skip
    ldr w16, [x9, #{C_G_W:#x}]
    ldr w17, [x9, #{C_G_R:#x}]
    sub w17, w16, w17
    ldr w14, [x9, #{C_CAP:#x}]
    sub w17, w14, w17
    cmp w17, #{MIN_FREE}
    b.lt l_skip
    {_mov64('x11', DRIVE_BYTE)}
    ldrb w14, [x11]
    cmp w14, #0x61
    b.ne l_skip                        // only card slot 'a'
    and w14, w10, #{QUEUE - 1}
    add x11, x9, #{C_QUEUE:#x}
    add x11, x11, x14, lsl #6
    cmp w15, #0
    cset w14, eq
    str w14, [x11, #{D_EDGE_OK:#x}]    // saw the flag rise, so the first sample is at the recording's start
    str w16, [x11, #{D_G_START:#x}]
    str wzr, [x11, #{D_N:#x}]
    str x13, [x11, #{D_T_FIRST:#x}]
    ldr w14, [x9, #{C_I_W:#x}]
    str w14, [x11, #{D_I_START:#x}]
    str wzr, [x11, #{D_I_N:#x}]
    ldr w14, [x9, #{C_NUM:#x}]
    str w14, [x11, #{D_PREV:#x}]
    str wzr, [x11, #{D_FLAGS:#x}]
    str wzr, [x11, #{D_WAIT:#x}]
    str xzr, [x11, #{D_FRAME:#x}]
    str wzr, [x9, #{C_PHASE:#x}]
    str wzr, [x9, #{C_MAX_DT:#x}]
    str wzr, [x9, #{C_BAD:#x}]
    str wzr, [x9, #{C_CLAMPED:#x}]
    mov w14, #1
    str w14, [x11]
    str w14, [x9, #{C_CUR:#x}]
    dmb ish
    add w10, w10, #1
    str w10, [x9, #{C_HEAD:#x}]
    b l_capture
l_skip:
    {_inc(C_SKIPPED)}
    b l_out
l_capture:                             // x12 clip, x10 stabilizer struct, w17 valid
    ldr w14, [x9, #{C_HEAD:#x}]
    sub w14, w14, #1
    and w14, w14, #{QUEUE - 1}
    add x12, x9, #{C_QUEUE:#x}
    add x12, x12, x14, lsl #6
    mov w14, #0                        // an invalid sample is stored as zeros so the time grid holds
    mov w15, #0
    mov w16, #0
    mov w17, #0
    {_mov64('x11', BIS_GLOBAL)}
    ldr x11, [x11]
    {_mov64('x10', BIS_STRUCT)}
    cmp x11, x10
    b.eq l_valid
    {_inc(C_BAD, tmp='w11')}
    b l_gyro
l_valid:
    mov w17, #1
    ldr w14, [x10, #{BIS_LIVE_GYRO:#x}]
    ldr w15, [x10, #{BIS_LIVE_GYRO + 4:#x}]
    ldr w16, [x10, #{BIS_LIVE_GYRO + 8:#x}]
    {_sat16('w14', 'l_g0', SHIFT)}
    {_sat16('w15', 'l_g1', SHIFT)}
    {_sat16('w16', 'l_g2', SHIFT)}
l_gyro:
    ldr w10, [x9, #{C_G_W:#x}]
    ldr w11, [x9, #{C_G_R:#x}]
    sub w11, w10, w11
    str w17, [x9, #{C_VALID:#x}]
    ldr w17, [x9, #{C_CAP:#x}]
    cmp w11, w17
    b.hs l_full
    udiv w11, w10, w17
    msub w11, w11, w17, w10
    add w11, w11, w11, lsl #1
    {_mov64('x17', RING_ADDR)}
    add x11, x17, x11, lsl #1
    strh w14, [x11]
    strh w15, [x11, #2]
    strh w16, [x11, #4]
    str x13, [x12, #{D_T_LAST:#x}]
    ldr w14, [x12, #{D_N:#x}]
    add w14, w14, #1
    str w14, [x12, #{D_N:#x}]
    dmb ish
    add w10, w10, #1
    str w10, [x9, #{C_G_W:#x}]
    ldr w16, [x9, #{C_I_CAP:#x}]
    cbz w16, l_out                     // IBIS logging not enabled
    ldr w14, [x9, #{C_PHASE:#x}]
    cbz w14, l_ibis
    sub w14, w14, #1
    str w14, [x9, #{C_PHASE:#x}]
    b l_out
l_full:
    ldr w14, [x12, #{D_FLAGS:#x}]
    orr w14, w14, #{F_TRUNC}
    str w14, [x12, #{D_FLAGS:#x}]
    b l_out
l_ibis:
    ldr w14, [x9, #{C_DECIM:#x}]
    sub w14, w14, #1
    str w14, [x9, #{C_PHASE:#x}]
    ldr w13, [x9, #{C_I_W:#x}]
    ldr w14, [x9, #{C_I_R:#x}]
    sub w14, w13, w14
    cmp w14, w16
    b.lo l_ibis_space
    ldr w14, [x12, #{D_FLAGS:#x}]
    orr w14, w14, #{F_IBIS_TRUNC}
    str w14, [x12, #{D_FLAGS:#x}]
    b l_out
l_ibis_space:
    udiv w14, w13, w16
    msub w13, w14, w16, w13            // slot
    ldr w17, [x9, #{C_VALID:#x}]
    mov w14, #0
    mov w15, #0
    mov w16, #0
    cbz w17, l_ibis_store
    {_mov64('x10', BIS_STRUCT)}
    ldr w14, [x10, #0x2fc]
    ldr w15, [x10, #0x300]
    ldr w16, [x10, #0x304]
    ldr w17, [x10, #0x4fc]
    {_sat16('w14', 'l_i0', IBIS_SHIFT)}
    {_sat16('w15', 'l_i1', IBIS_SHIFT)}
    {_sat16('w16', 'l_i2', IBIS_SHIFT)}
    lsr w17, w17, #{NORM_SHIFT}
    mov w11, #0xffff
    cmp w17, w11
    csel w17, w17, w11, ls
l_ibis_store:
    ldr x11, [x9, #{C_I_RING:#x}]
    add x11, x11, x13, lsl #3
    strh w14, [x11]
    strh w15, [x11, #2]
    strh w16, [x11, #4]
    strh w17, [x11, #6]
    ldr w14, [x12, #{D_I_N:#x}]
    add w14, w14, #1
    str w14, [x12, #{D_I_N:#x}]
    dmb ish
    ldr w14, [x9, #{C_I_W:#x}]
    add w14, w14, #1
    str w14, [x9, #{C_I_W:#x}]
l_out:
    adrp x1, #{IBIS_SITE & ~0xFFF:#x}   // displaced instruction
    b #{IBIS_RESUME:#x}

    // ==== frame hook, once per recorded frame.  Uses x9-x13 only ====
frame_entry:
    stp x19, x20, [sp, #-0x40]!        // displaced instruction
    {_mov64('x9', CTRL_ADDR)}
    {_inc(C_FRAMES, tmp='w10')}
    ldr w10, [x9, #{C_CUR:#x}]
    cbz w10, v_out
    ldr w10, [x9, #{C_HEAD:#x}]
    sub w10, w10, #1
    and w10, w10, #{QUEUE - 1}
    add x11, x9, #{C_QUEUE:#x}
    add x11, x11, x10, lsl #6
    ldr x12, [x11, #{D_FRAME:#x}]
    cbnz x12, v_out                    // only the clip's first frame
    mrs x12, cntvct_el0
    ldr x13, [x11, #{D_T_FIRST:#x}]
    sub x13, x12, x13
    {_mov64('x10', FRAME_MIN_TICKS)}
    cmp x13, x10
    b.lo v_out                         // still the previous recording's last frames
    str x12, [x11, #{D_FRAME:#x}]
v_out:
    b #{FRAME_SITE + 4:#x}
"""


def assemble_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(LOGGER_SOURCE, addr=CODE_ADDR)
    return bytes(enc)


LOGGER_CODE = bytes.fromhex(
    "f353bba9090080d289cba3f22900c0f22e5940b9ce0500112e5900b92a0140b92a090035"
    "2a5140b92b4d40b95f010b6b800800544a0900122c0118918c190a8b8d0140b9bf090071"
    "210200548e3540b9ce0500118e3500b9df290071230700548e2940b9ce054011ce3d4011"
    "8e2d00b98e3140b9ce011f328e3100b96e008052bf3b03d58e0100b92e000014bf0d0071"
    "810500542b1940f96e0140b92f3940b9ce010f0a2f3d40b9df010f6ba00400542e7940b9"
    "ce0500112e7900b9df090071230400542e0080522e0100b9bf3b03d5ff8301d1e00700a9"
    "e20f01a9e41702a9e61f03a9e87b04a900030010010080d2020080d223410291100293d2"
    "d097a3f23000c0f200023fd6090080d289cba3f22900c0f2208500b9400000343f0100b9"
    "3f7900b9e00740a9e20f41a9e41742a9e61f43a9e87b44a9ff830191020000143f7900b9"
    "3cd59317fd7bbaa9fd030091f35301a9f55b02a9f76303a9f96b04a9fb7305a9bf3b03d5"
    "130080d293cba3f23300c0f2608e40b900040011608e00b9605240b90008001274021891"
    "941a008b180090d278cba3f23800c0f2190080527faa00b915008052644240b905008052"
    "a6688ad2862aa9f2a629c8f286aae8f2801e40f9e00100b4810a40f9000001cb01208ad2"
    "a144a0f21f0001eb2801005401148dd2c100a0f20400014b25008052c6488ad226a8a9f2"
    "a608c6f20604e4f264d200b965d600b9a1ca89d261c9a9f2e1e9caf2c109e4f2800640b9"
    "60010034e003042a02b88b520000020b027097520008c21a820e40b91f00026b62000054"
    "f503002ae10306aa604a40b96002008b010000f960de40b9e0000035802640b91f080071"
    "830000547500003460d640b9600e0035842e40b9823c0012e303022a847c105360020491"
    "6102059190628ed27086a3f23000c0f200023fd661020891624640b96c010094c0240035"
    "f603152a17008052800e40b9df02006bc2020054e003162a42010094e203172a0300c079"
    "0404c0790508c0790043398b6102069190628ed27086a3f23000c0f200023fd63903000b"
    "d6060011f7421f1100e08d523f03006b83fdff5460010094a0210035e9ffff175d010094"
    "40210035802640b91f080071631e00547a022091612640b9410f00b9401300b9820a40f9"
    "421300f9830640b9436700b97f00007143109f9a431b00f9840e40f9840002cb00040051"
    "007c011b847c009b800e40b9000400518408c09a8400028b441700f960d240b9404300b9"
    "605e40b9405300b9607240b9405700b9607640b9406b00b9803240b900001e12401b00b9"
    "802e40b9013c0012415b00b9007c1053405f00b9842e40b9823c0012e303022a847c1053"
    "600204916182069190628ed27086a3f23000c0f200023fd6e1031aaa021080521a010094"
    "801a003516008052802640b9df02006ba2010054e003162afc000094010040f9014b39f8"
    "39230011d606001100e08d523f03006ba3feff5418010094a0180035f2ffff1715010094"
    "40180035b5150034842e40b9823c0012e303022a847c10536002049161c2389190628ed2"
    "7086a3f23000c0f200023fd66102249162824eb9f9000094601600351600805200008052"
    "e6000094fb03002afa031b2ac0060011e2000094fb03002aeb0000946103000b02fa8052"
    "2308c21a840e40b9630400117f00046ba2110054637e4eb92100030b632640b9427c031b"
    "2308c21a842640b9630800117f00046b82100054160100340043398b6102309190628ed2"
    "7086a3f23000c0f200023fd63903000be2031a2a637a4eb96300020bc40600110043398b"
    "6102319190628ed27086a3f23000c0f200023fd63903000bc7000094fc03002a41031c0b"
    "02fa8052213c1f113708c21a02fa8052e27e021b42001c4b5f001b6b8a020054e003172a"
    "62ba00b99c00009462ba40b90300c0790404c0790508c079634c1453844c1453a54c1453"
    "0043398b6102349190628ed27086a3f23000c0f200023fd63903000bf7060011e9ffff17"
    "390700510043398b6102369190628ed27086a3f23000c0f200023fd63903000b17008052"
    "62031a4b427c171b427c035342001a0b62ba00b9607e4eb90000020b00001c0b612640b9"
    "03fa8052217c031b0308c11a6f80011b633e1829600400117e000094040040f9646600f9"
    "60c240b97a000094612203916fc640b96e2640b90dfa8052ce7d0d1b0404c0790508c079"
    "0300c0792600c0792704c0792808c079c600034be700044b0801054bc67c2f9be77c2f9b"
    "087d2f9bc6e079d3e7e079d308e179d3c60cce9ae70cce9a080dce9ac31c030be41c040b"
    "e403044b051d050b62ba40b90043398b6142369190628ed27086a3f23000c0f200023fd6"
    "3903000bf7060011ff220071e3f8ff54390700510043398b6182389190628ed27086a3f2"
    "3000c0f200023fd63903000bd606001100008c523f03006b83edff546b00009400030035"
    "69ffff1768000094a0020035600640b900040011600600b9802e40b9609e00b9800a40b9"
    "810e40b90000010b601600b9802240b9812640b90000010b602200b97f7e00b99f0200b9"
    "bf3b03d5605240b900040011605200b9120000141f040071a1000054608240b900040011"
    "608200b90c0000141500009440010035607e40b900040011607e00b91f280071a3000054"
    "600a40b900040011600a00b9e1ffff17bf3b03d57f0200b9f35341a9f55b42a9f76343a9"
    "f96b44a9fb7345a9fd7bc6a800008052c0035fd6601a40f9000040b9613a40b90000010a"
    "613e40b91f00016be0179f1ac0035fd6810a40b90000010b610e40b90208c11a4080011b"
    "0004000b010082d281cba3f22100c0f22004008bc0035fd6812240b90000010b611a40b9"
    "0208c11a4080011b615240f9200c008bc0035fd661764eb9007ca19b014888d2e101a0f2"
    "007c019b61724eb90004418b0008c19a617a4eb90004414bc0035fd660d240b901038052"
    "0008c11ac0035fd6fd7bbea9e10b01a9d4ffff97600400359f3f03d560020491e10b41a9"
    "10b888d25096a3f23000c0f200023fd6e21b40b911000014fd7bbea9f90f00f900008052"
    "d9020034c5ffff97800200359f3f03d560020491e10318aae203192a10c488d25096a3f2"
    "3000c0f200023fd6e21b40b9190080521f00026bc100005461aa40b92100000b61aa00b9"
    "0000805203000014608a00b940008052fd7bc2a8c0035fd6090080d289cba3f22900c0f2"
    "2b1940f98b2200b44de03bd52e5540b9ce0500112e5500b96c0140b92e3940b98c010e0a"
    "2e3d40b99f010e6bec179f1a2f6940b92c6900b92e3140f92d3100f92a6d40b90a020034"
    "ae010ecb2b5d40b9df010b6b490000542e5d00b94c0100352e4d40b9ce050051ce090012"
    "2b0118916b190e8b4e008052bf3b03d56e0100b93f6d00b94b4c8bd24bf0a1f22b00c0f2"
    "6e01407970054079ce41102a30ad40b9df01106b200300542ead00b9305140b911008052"
    "2a4d40b91f020a6b600200540a0a00122b0118916b190a8b100600116a0140b95f090071"
    "01010054f10000356e2d00b96a008052bf3b03d56a0100b931008052f0ffff175f0d0071"
    "c0fdff546e2900b9ecffff176c1a00342a6d40b9aa060035ff050071e01900542a4d40b9"
    "305140b95001104b1f22007142050054301140b9311540b91102114b2e0d40b9d101114b"
    "3fa20f716b0400546b6698d28bf4a1f22b00c0f26e014039df850171a10300544e090012"
    "2b0118916b190e8bff010071ee179f1a6e0500b9700900b97f0d00b96d0900f92e1d40b9"
    "6e2100b97f2500b92ead40b96e2900b97f3100b97f3500b97f1d00f93f2900b93f5d00b9"
    "3f7100b93f7500b92e0080526e0100b92e6d00b9bf3b03d54a0500112a4d00b905000014"
    "2e9940b9ce0500112e9900b99d0000142e4d40b9ce050051ce0900122c0118918c190e8b"
    "0e0080520f00805210008052110080520bc88ed28bc6a2f22b00c0f26b0140f90a6092d2"
    "0ac0a3f27f010aeba00000542b7140b96b0500112b7100b920000014310080524e2944b9"
    "4f2d44b9503144b9ce7d0c13cb3d00137f010e6bc0000054ce7d1f13ce3900522b7540b9"
    "6b0500112b7500b9ef7d0c13eb3d00137f010f6bc0000054ef7d1f13ef3900522b7540b9"
    "6b0500112b7500b9107e0c130b3e00137f01106bc0000054107e1f13103a00522b7540b9"
    "6b0500112b7500b92a1140b92b1540b94b010b4b31b500b9310d40b97f01116b22030054"
    "4b09d11a6ba9111b6b050b0b110082d291cba3f23100c0f22b060b8b6e0100796f050079"
    "700900798d0d00f98e0d40b9ce0500118e0d00b9bf3b03d54a0500112a1100b9301940b9"
    "f00900342e2940b90e010034ce0500512e2900b94a0000148e3140b9ce0100328e3100b9"
    "460000142e2540b9ce0500512e2900b92d1d40b92e2140b9ae010e4bdf01106ba3000054"
    "8e3140b9ce011e328e3100b93a000014ae09d01acdb5101b31b540b90e0080520f008052"
    "10008052d10400340a6092d20ac0a3f24efd42b94f0143b9500543b951fd44b9ce7d0713"
    "cb3d00137f010e6bc0000054ce7d1f13ce3900522b7540b96b0500112b7500b9ef7d0713"
    "eb3d00137f010f6bc0000054ef7d1f13ef3900522b7540b96b0500112b7500b9107e0713"
    "0b3e00137f01106bc0000054107e1f13103a00522b7540b96b0500112b7500b9317e0453"
    "ebff9f523f020b6b31928b1a2b5140f96b0d0d8b6e0100796f05007970090079710d0079"
    "8e2540b9ce0500118e2500b9bf3b03d52e1d40b9ce0500112e1d00b921f4fed0a7177a17"
    "f353bca9090080d289cba3f22900c0f22ad940b94a0500112ad900b92a6d40b90a020034"
    "2a4d40b94a0500514a0900122b0118916b190a8b6c1d40f92c0100b54ce03bd56d0940f9"
    "8d010dcb0ac087d22a09a0f2bf010aeb430000546c1d00f94ece2114"
)


def _find(code: bytes, mnemonic: str, prefix: str) -> int:
    import capstone
    md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
    for ins in md.disasm(code, CODE_ADDR):
        if ins.mnemonic == mnemonic and ins.op_str.startswith(prefix):
            return int(ins.op_str.split("#")[1], 16)
    raise ValueError(f"{mnemonic} {prefix} not found")


def writer_addr(code: bytes) -> int:
    return _find(code, "adr", "x0,")


def live_entry_addr(code: bytes) -> int:
    """`live_entry:` follows the blob's last `ret`."""
    off = code.rindex(bytes.fromhex("c0035fd6"))
    return CODE_ADDR + off + 4


def frame_entry_addr(code: bytes) -> int:
    """`frame_entry:` starts with the frame site's displaced instruction, which occurs only there."""
    return CODE_ADDR + code.index(struct.pack("<I", FRAME_ORIGINAL_QWORD & 0xFFFFFFFF))


def branch_word(src: int, dst: int) -> int:
    off = (dst - src) >> 2
    if not -(1 << 25) <= off < (1 << 25):
        raise ValueError("branch out of range")
    return 0x14000000 | (off & 0x3FFFFFF)


def live_armed_qword() -> int:
    return (IBIS_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | branch_word(IBIS_SITE, live_entry_addr(LOGGER_CODE))


def frame_armed_qword() -> int:
    return (FRAME_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | branch_word(FRAME_SITE, frame_entry_addr(LOGGER_CODE))


# ---- control page ------------------------------------------------------------------
def layout(ibis_hz: int = 0, seconds: float | None = None) -> dict:
    """Split the sample region: gyro (6 B at 500 Hz), then IBIS (8 B at ibis_hz)."""
    if ibis_hz not in (0, 125, 250, 500):
        raise ValueError("IBIS rate must be 0, 125, 250 or 500 Hz")
    total = RING_END - RING_ADDR
    longest = RING_CAPACITY / 500 if not ibis_hz else (total - 64) / (500 * SAMPLE_BYTES + ibis_hz * IBIS_RECORD_SIZE)
    sec = longest if seconds is None else seconds
    if not MIN_FREE / 500 < sec <= longest:
        raise ValueError(f"capacity must be {MIN_FREE / 500:.0f}..{longest:.0f} s")
    cap = int(sec * 500)
    ring = (RING_ADDR + cap * SAMPLE_BYTES + 7) & ~7
    icap = int(sec * ibis_hz) + 1 if ibis_hz else 0
    assert ring + icap * IBIS_RECORD_SIZE <= RING_END or not ibis_hz
    return {"capacity": cap, "ibis_ring": ring if ibis_hz else 0, "ibis_capacity": icap, "decim": 500 // ibis_hz if ibis_hz else 1,
            "end": ring + icap * IBIS_RECORD_SIZE if ibis_hz else RING_ADDR + cap * SAMPLE_BYTES}


def build_ctrl(lay: dict, *, rec=REC_SIGNAL, lag_ms: float = LAG_MS_DEFAULT, readout_ms: float | None = None,
               raw_files: bool = False) -> bytes:
    header = header_for(T0_UNKNOWN, readout_ms)
    if len(header) > HEADER_MAX or rec[0] % 4 or not rec[0] or rec[2] & ~rec[1] & 0xFFFFFFFF or not 0 <= lag_ms <= 1500:
        raise ValueError("bad control page parameters")
    p = bytearray(CTRL_SIZE)
    w = lambda off, v: struct.pack_into("<I", p, off, v)
    w(C_CAP, lay["capacity"]); w(C_I_CAP, lay["ibis_capacity"]); w(C_DECIM, lay["decim"])
    struct.pack_into("<QII", p, C_REC_ADDR, *rec)
    w(C_LAG, round(lag_ms * COUNTER_HZ / 1000)); w(C_HDR_LEN, len(header)); w(C_HDR_T0, C_HEADER + header.index(b"; t0=") + 5)
    w(C_PREV_FLAG, 2); w(C_RAW, int(raw_files))
    struct.pack_into("<i", p, C_POST_RET, 0x7FFFFFFF)
    struct.pack_into("<Q", p, C_I_RING, lay["ibis_ring"])
    for off, text in ((C_FMT_PATH, FMT_PATH), (C_FMT_LINE, FMT_LINE), (C_FMT_IBS, FMT_IBS), (C_HEADER, header)):
        p[off:off + len(text)] = text
    p[C_IBS_HDR:C_IBS_HDR + 8] = IBIS_MAGIC
    struct.pack_into("<HH", p, C_IBS_HDR + I_FMT, IBIS_HEADER_SIZE, IBIS_RECORD_SIZE)
    struct.pack_into("<HH", p, C_IBS_HDR + I_SHIFTS, IBIS_SHIFT, NORM_SHIFT)
    return bytes(p)


def build_json_page(*, fps="29.97", frame=(5952, 3968), crop=None, readout_ms=25.0) -> bytes:
    head, fmt = json_strings(fps, frame, crop or frame, readout_ms)
    p = bytearray(JSON_PAGE_SIZE)
    items = ((J_HEAD, head, J_PRE), (J_PRE, JSON_PRE, J_FRAME), (J_FRAME, fmt, J_IMU), (J_IMU, JSON_IMU, J_MID), (J_MID, JSON_MID, J_IBIS),
             (J_IBIS, JSON_IBIS, J_END), (J_END, JSON_END, J_FMT_PATH), (J_FMT_PATH, FMT_JSONL, J_NUM))
    for off, text, end in items:
        if off + len(text) >= end:
            raise ValueError("JSONL text does not fit")
        p[off - J:off - J + len(text)] = text
    num, den = FRAME_RATES[fps]
    struct.pack_into("<5I", p, J_NUM - J, num, den, round(readout_ms * 1000), IBIS_LATE_US, len(head))
    return bytes(p)


def clip_name(num: int) -> str:
    return f"P{num & 0xFFFF:03d}{num >> 16:04d}"


def decode_ctrl(raw: bytes) -> dict:
    u = lambda off: struct.unpack_from("<I", raw, off)[0]
    i = lambda off: struct.unpack_from("<i", raw, off)[0]
    q = lambda off: struct.unpack_from("<Q", raw, off)[0]
    head, tail = u(C_HEAD), u(C_TAIL)
    waiting = []
    for k in range(tail, min(head, tail + QUEUE)):
        d = C_QUEUE + 64 * (k % QUEUE)
        n, span = u(d + D_N), q(d + D_T_LAST) - q(d + D_T_FIRST)
        waiting.append({"state": {1: "capturing", 2: "ended", 3: "ready"}.get(u(d), "invalid"), "clip": clip_name(u(d + D_NUM)) if u(d) == 3 else None,
                        "samples": n, "seconds": n / 500, "ibis_samples": u(d + D_I_N), "from_start": bool(u(d + D_EDGE_OK)),
                        "first_frame_ms": (q(d + D_FRAME) - q(d + D_T_FIRST) - FRAME_LEAD_TICKS) / 24000 if q(d + D_FRAME) else None,
                        "measured_hz": (n - 1) * COUNTER_HZ / span if n > 1 and span > 0 else None,
                        "truncated": bool(u(d + D_FLAGS) & F_TRUNC), "name_guessed": bool(u(d + D_FLAGS) & F_GUESSED)})
    used = (u(C_G_W) - u(C_G_R)) & 0xFFFFFFFF
    return {"clips_written": u(C_CLIPS), "last_written": clip_name(u(C_LAST_FILE)) if u(C_LAST_FILE) else None, "clips_lost": u(C_LOST),
            "last_start_delay_ms": u(C_USED_LAG) / 24000 if u(C_CLIPS) else None, "last_start_measured": bool(u(C_MEASURED)), "frame_calls": u(C_FRAMES),
            "recordings_not_logged": u(C_SKIPPED), "waiting": waiting, "writer_busy": bool(u(C_BUSY)), "capacity_s": u(C_CAP) / 500,
            "free_s": (u(C_CAP) - used) / 500, "interrupted_writes": u(C_ABORTS), "failed_writes_now": u(C_FAILS), "last_error": i(C_LAST_ERR),
            "writer_runs": u(C_RUNS), "post_ret": None if i(C_POST_RET) == 0x7FFFFFFF else i(C_POST_RET), "bytes_last_run": u(C_BYTES),
            "live_calls": u(C_CALLS), "scheduler_calls": u(C_IMU), "max_call_gap_ms": u(C_MAX_DT) * 1000 / COUNTER_HZ,
            "invalid_samples": u(C_BAD), "clamped_values": u(C_CLAMPED), "lag_ms": u(C_LAG) * 1000 / COUNTER_HZ,
            "ibis_hz": 500 // u(C_DECIM) if u(C_I_CAP) and u(C_DECIM) else 0}


# ---- reference output ----------------------------------------------------------------
def pack_sample(raw: int, shift: int = SHIFT) -> int:
    return max(-32768, min(32767, raw >> shift))


def expected_path(folder: int, file: int, ext: str = "GCSV") -> str:
    return "a:\\DCIM\\%03d_PANA\\P%03d%04d.%s" % (folder, folder, file, ext)


def expected_gcsv(samples: list[tuple[int, int, int]], *, from_start: bool = True, measured: bool = True, lag_ms: float = LAG_MS_DEFAULT, readout_ms=None) -> bytes:
    """GCSV for a whole capture of packed samples."""
    skip = round(lag_ms * COUNTER_HZ / 1000 + SAMPLE_TICKS // 2) // SAMPLE_TICKS
    ok = from_start and skip < len(samples)
    rows = samples[skip:] if ok else samples
    return header_for(T0_UNKNOWN if not ok else T0_FRAME0 if measured else T0_ESTIMATE, readout_ms) + "".join("%u,%d,%d,%d\n" % (k * 2000, *s) for k, s in enumerate(rows)).encode("ascii")


def expected_jsonl(gyro, ibis, decim: int, *, fps="29.97", frame=(5952, 3968), crop=None, readout_ms=25.0, lag_ms=LAG_MS_DEFAULT) -> bytes:
    """JSONL for packed gyro samples and packed (x, y, roll) records, mirroring the camera's integer arithmetic."""
    head, fmt = json_strings(fps, frame, crop or frame, readout_ms)
    num, den = FRAME_RATES[fps]
    ro, lag, step = round(readout_ms * 1000), round(lag_ms * 24000) // 24, 2000 * decim
    start = lambda i: (i * den * 1_000_000 + num // 2) // num - ro // 2
    out, i = [], 0
    trunc = lambda a, b: int(math.copysign(abs(a) // b, a))
    while (start(i + 1) + lag) // 2000 + 1 < len(gyro) and (start(i + 1) + lag + IBIS_LATE_US) // step + 2 < len(ibis):
        a, b = start(i), start(i + 1)
        line = (head if i == 0 else JSON_PRE) + fmt % (a, a + ro, i + 1)
        imu, k = [], (a + lag + 1999) // 2000
        while k * 2000 - lag < b:
            imu.append(JSON_IMU % (k * 2000 - lag, *(v << SHIFT for v in gyro[k]))); k += 1
        pos = []
        for m in range(IBIS_PER_FRAME):
            t = a + ((b - a) * m >> 3)
            r, f = divmod(t + lag + IBIS_LATE_US, step)
            v = [(p << IBIS_SHIFT) + trunc(((n - p) * f) << IBIS_SHIFT, step) for p, n in zip(ibis[r], ibis[r + 1])]
            pos.append(JSON_IBIS % (t, v[0], -v[1], v[2]))
        out.append(line + b"".join(imu)[:-1] + JSON_MID + b"".join(pos)[:-1] + JSON_END); i += 1
    return b"".join(out) or head


# ---- hardware workflow -------------------------------------------------------------------
def _site_table() -> list[tuple[str, int, int, int]]:
    """(name, address, original, armed) in disarming order; the scheduler comes last."""
    return [("frame_hook", FRAME_SITE, FRAME_ORIGINAL_QWORD, frame_armed_qword()),
            ("live_hook", IBIS_SITE, IBIS_ORIGINAL_QWORD, live_armed_qword()),
            ("scheduler_hook", small.IMU_HOOK_ADDR, small.IMU_HOOK_ORIGINAL_QWORD, small.armed_hook_qword())]


def _read_sites(c) -> dict:
    out = {}
    for name, addr, orig, armed in _site_table():
        v = small._read_qwords(c, addr, 1)[0]
        out[name] = "original" if v == orig else "armed" if v == armed else f"unexpected {v:#018x}"
    return out


def logger_status(c) -> dict:
    model, version = small._camera_identity(c)
    return {"model": model, "version": version,
            **_read_sites(c),
            "code_matches": small._read_bytes(c, CODE_ADDR, len(LOGGER_CODE)) == LOGGER_CODE,
            **decode_ctrl(small._read_bytes(c, CTRL_ADDR, C_IBS_HDR))}


def _wait_code_flushed(c, timeout_s: float = 8.0) -> bool:
    """True once the scheduler has run: its bootstrap flushes the I-cache, so the live code is safe to enter."""
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if struct.unpack("<I", small._read_bytes(c, CTRL_ADDR + C_IMU, 4))[0]:
            return True
        time.sleep(0.2)
    return False


def _write_checked(c, addr: int, data: bytes, what: str) -> None:
    small._write_bytes(c, addr, data)
    if small._read_bytes(c, addr, len(data)) != data:
        raise small.ProbeSafetyError(f"{what} readback mismatch")


def arm_logger(c, *, ibis_hz: int = 0, capacity_s: float | None = None, lag_ms: float = LAG_MS_DEFAULT, readout_ms: float | None = None,
               fps: str = "29.97", frame=(5952, 3968), crop=None, rec=REC_SIGNAL, raw_files: bool = False) -> dict:
    from . import enc_event_probe as ev
    lay = layout(ibis_hz, capacity_s)
    if ibis_hz and readout_ms is None:
        raise ValueError("--readout-ms is needed with IBIS (25 for 6K open gate)")
    page = build_ctrl(lay, rec=rec, lag_ms=lag_ms, readout_ms=readout_ms, raw_files=raw_files)
    jpage = build_json_page(fps=fps, frame=frame, crop=crop, readout_ms=readout_ms) if ibis_hz else b""
    model, version = small._camera_identity(c)
    if (model, version) != ("DC-S9", "0210"):
        raise small.ProbeSafetyError(f"expected DC-S9/0210, got {model}/{version}")
    if set(_read_sites(c).values()) != {"original"}:
        raise small.ProbeSafetyError("a hook site is not original; disarm first, refusing to layer")
    if lay["end"] > ev.RING_ADDR and any(small._read_qwords(c, a, 1)[0] == ev.armed_qword(k) for k, (_n, a, _o, _d) in enumerate(ev.SITES)):
        raise small.ProbeSafetyError("enc_event_probe is armed and its log overlaps the sample region; disarm it first")
    now = struct.unpack("<I", small._read_bytes(c, rec[0], 4))[0]       # also proves the signal address is readable
    _write_checked(c, BOOTSTRAP_ADDR, BOOTSTRAP_CODE, "bootstrap")
    _write_checked(c, CODE_ADDR, LOGGER_CODE, "logger code")
    _write_checked(c, CTRL_ADDR, page, "control page")
    if jpage:
        _write_checked(c, JSON_PAGE, jpage, "JSONL page")
    try:
        _write_checked(c, small.IMU_HOOK_ADDR, struct.pack("<Q", small.armed_hook_qword()), "scheduler hook")
        if not _wait_code_flushed(c):
            raise small.ProbeSafetyError("the scheduler never ran, so the other hooks were not installed; logger disarmed")
        _write_checked(c, IBIS_SITE, struct.pack("<Q", live_armed_qword()), "live hook")
        _write_checked(c, FRAME_SITE, struct.pack("<Q", frame_armed_qword()), "frame hook")
    except small.ProbeSafetyError:
        disarm_logger(c, discard=True)
        raise
    return {"armed": True, "recording_now": (now & rec[1]) == rec[2], "capacity_s": lay["capacity"] / 500, "ibis_hz": ibis_hz}


def disarm_logger(c, *, discard: bool = False) -> dict:
    sites = _read_sites(c)
    if set(sites.values()) - {"original", "armed"}:
        raise small.ProbeSafetyError(f"unexpected hook bytes {sites}; refusing blind overwrite")
    if sites["scheduler_hook"] == "armed":
        st = decode_ctrl(small._read_bytes(c, CTRL_ADDR, C_IBS_HDR))
        if st["writer_busy"]:
            raise small.ProbeSafetyError("a clip is being written; wait and retry")
        if st["waiting"] and not discard:
            raise small.ProbeSafetyError(f"{len(st['waiting'])} clip(s) not written yet; wait, or use --discard to drop them")
    for name, addr, orig, _armed in _site_table():
        if sites[name] == "armed":
            _write_checked(c, addr, struct.pack("<Q", orig), f"{name} restore")
    return {"restored": True}


def main(argv=None) -> int:
    size = lambda s: tuple(int(v) for v in s.lower().split("x"))
    ap = argparse.ArgumentParser(description="In-camera gyro + IBIS logger (RAM-only)")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    a = sub.add_parser("arm")
    a.add_argument("--ibis-hz", type=int, choices=(0, 125, 250, 500), default=0, help="also log IBIS and write a .JSONL (250 recommended)")
    a.add_argument("--raw-files", action="store_true", help="also write .GCSV and .IBS next to every .JSONL, for measurements")
    a.add_argument("--readout-ms", type=float, default=None, help="sensor readout time of the video mode; 25 for 6K open gate")
    a.add_argument("--fps", choices=list(FRAME_RATES), default="29.97", help="frame rate of the clips (JSONL only)")
    a.add_argument("--frame", type=size, default=(5952, 3968), help="video size (JSONL only)")
    a.add_argument("--crop", type=size, default=None, help="sensor pixels used by the mode, default = video size (JSONL only)")
    a.add_argument("--lag-ms", type=float, default=LAG_MS_DEFAULT, help="fallback start delay, used only if a clip's first frame was not seen")
    a.add_argument("--capacity-s", type=float, default=None, help="longest time held in memory; default is all of it")
    d = sub.add_parser("disarm")
    d.add_argument("--discard", action="store_true", help="drop clips that are not written yet")
    args = ap.parse_args(argv)
    try:
        c = small._console(args.port)
        try:
            if args.cmd == "status":
                out = logger_status(c)
            elif args.cmd == "arm":
                out = arm_logger(c, ibis_hz=args.ibis_hz, capacity_s=args.capacity_s, lag_ms=args.lag_ms, readout_ms=args.readout_ms,
                                 fps=args.fps, frame=args.frame, crop=args.crop, raw_files=args.raw_files)
            else:
                out = disarm_logger(c, discard=args.discard)
            print(json.dumps(out, indent=2))
        finally:
            c.close()
    except (OSError, small.ProbeSafetyError, ValueError) as exc:
        print(f"gyro_logger: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
