#!/usr/bin/env python3
"""Bounded on-camera probe: raw gyro windows + raw BIS integer state.

This is the implementation bridge between the read-only reconnaissance and a
future final sidecar writer.  It installs only into documented DRAM scratch
for a short experiment, captures into a fixed RAM ring, and restores the
original instruction.  It does not write files from the camera.

DANGER: hardware commands are for the specific DC-S9 FW 0210 image examined in
ON_CAMERA_TEST_LOG.md.  Always keep a way to power-cycle the camera.  Prefer
`status`, then `arm`, then `dump`/`disarm`.  No SD/Flash/eMMC/EEPROM IO exists
in this module.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import re
import struct
import sys
from pathlib import Path
from typing import Iterable

# ---- Verified live FW 0210 addresses -------------------------------------
IMU_HOOK_ADDR = 0x11CAABE30
IMU_RESUME_ADDR = IMU_HOOK_ADDR + 4
IMU_HOOK_ORIGINAL_QWORD = 0xB0000014A9BB53F3
IMU_HOOK_BRANCH_WORD = 0x146C2874  # b 0x11E5B6000; must be merged into low 32 bits

# P06 full instruction-cache maintenance, entered only through the bootstrap.
ICACHE_FLUSH_ADDR = 0x11C339188

# Scratch C was validated as unused stock scratch by read-back and use in the
# preceding single-channel tests.  Keep code, state and ring disjoint.
BOOTSTRAP_ADDR = 0x11E5B6000
BOOTSTRAP_SIZE = 32
PROBE_CODE_ADDR = 0x11E5B8000
PROBE_STATE_ADDR = 0x11E5B8180
PROBE_RING_ADDR = 0x11E5B8200
PROBE_SLOT_SIZE = 0x1C0
PROBE_SLOT_COUNT = 64
PROBE_END_ADDR = PROBE_RING_ADDR + PROBE_SLOT_SIZE * PROBE_SLOT_COUNT
PROBE_SAMPLES_PER_AXIS = 32

# Confirmed live pointers for this FW 0210 session.  The probe checks both
# before copying; mismatch skips logging and resumes the original handler.
IMU_CONTEXT_A = 0x10FF2DB28
IMU_CONTEXT_B = 0x10FF3886C
BIS_SOURCE_GLOBAL = 0x116347640
BIS_STRUCT_ADDR = 0x1E009300  # *(u64*)BIS_SOURCE_GLOBAL at runtime
BIS_SLOT_MARKER = 0x31495342  # little-endian bytes "BSI1"

# BIS source offsets proved by disassembly and live reads.
BIS_RAW_X_OFFSET = 0x2FC
BIS_RAW_Y_OFFSET = 0x300
BIS_RAW_ROLL_OFFSET = 0x304
BIS_NORM_OFFSET = 0x4FC
BODY_RAW_X_OFFSET = 0x5A8
BODY_RAW_Y_OFFSET = 0x5AC
BODY_RAW_ROLL_OFFSET = 0x5B0
BIS_NORMALIZE_CONSTANT = 1_048_576

# ---- Assembly sources -----------------------------------------------------
# Applied at IMU_HOOK_ADDR by a branch to BOOTSTRAP_ADDR.  The bootstrap runs
# the original STP and then flushes I-cache before entering PROBE_CODE_ADDR+4
# (which skips the duplicate STP in the probe's own standalone entry).
BOOTSTRAP_SOURCE = """
    stp x19, x20, [sp, #-0x50]!
    stp x29, x30, [sp, #-0x20]!
    mov w16, #0x9188
    movk w16, #0x1c33, lsl #16
    movk x16, #1, lsl #32
    blr x16
    ldp x29, x30, [sp], #0x20
    b #0x11E5B8004
"""

# Probe entry when reached from the bootstrap is PROBE_CODE_ADDR+4.
PROBE_SOURCE = """
    stp x19, x20, [sp, #-0x50]!
    adrp x9, #0x11E5B8000
    add x9, x9, #0x180                 // state counter at B8180
    movz x16, #0xdb28
    movk x16, #0x0ff2, lsl #16
    movk x16, #1, lsl #32
    cmp x0, x16                        // only the two known IMU contexts
    b.eq ctx_ok
    movz x16, #0x886c
    movk x16, #0x0ff3, lsl #16
    movk x16, #1, lsl #32
    cmp x0, x16
    b.ne skip
ctx_ok:
    ldr w12, [x0, #0x3844]             // producer batch count
    cmp w12, #600                      // allocated samples per axis
    b.hi skip
    cmp w12, #32                       // this prototype saves first 32 only
    b.lo skip
    ldr w11, [x9]                      // total successful snapshots
    and w14, w11, #63
    mov w15, #0x1c0                    // 448-byte slot
    mul w14, w14, w15
    add x10, x9, #0x80                 // B8200: slots start after header
    add x10, x10, x14
    str x0, [x10]                      // +0x000 context pointer
    str w12, [x10, #8]                 // +0x008 producer batch count
    mov w14, #0x8a50
    add x13, x0, x14
    ldr w13, [x13]
    str w13, [x10, #12]                // +0x00c existing status word
    add x12, x10, #16                  // +0x010 raw arrays follow
    mov w14, #4
    add x13, x0, x14
    mov w15, #32
copy0:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy0
    mov w14, #0x964
    add x13, x0, x14
    mov w15, #32
copy1:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy1
    mov w14, #0x12c4
    add x13, x0, x14
    mov w15, #32
copy2:
    ldr w16, [x13], #4
    str w16, [x12], #4
    subs w15, w15, #1
    b.ne copy2
    adrp x17, #0x116347000
    ldr x17, [x17, #0x640]             // live S pointer
    movz x14, #0x9300
    movk x14, #0x1e00, lsl #16
    cmp x17, x14                       // guard exact validated BIS struct
    b.ne skip
    ldr w14, [x17, #0x4fc]
    cbz w14, skip                      // zero normalizer would corrupt units
    ldr w14, [x17, #0x2fc]             // raw BIS X
    str w14, [x12]
    ldr w14, [x17, #0x300]             // raw BIS Y
    str w14, [x12, #4]
    ldr w14, [x17, #0x304]             // raw BIS roll
    str w14, [x12, #8]
    ldr w14, [x17, #0x4fc]             // normalization denominator
    str w14, [x12, #12]
    ldr w14, [x17, #0x5a8]             // raw body X (nm-like units)
    str w14, [x12, #16]
    ldr w14, [x17, #0x5ac]
    str w14, [x12, #20]
    ldr w14, [x17, #0x5b0]
    str w14, [x12, #24]
    str w17, [x12, #28]                // low 32 bits of S pointer
    movz w14, #0x5342
    movk w14, #0x3149, lsl #16         // "BSI1" marker at slot+0x1b0
    str w14, [x12, #32]
    add w11, w11, #1
    str w11, [x9]                      // publish completed slot
skip:
    b #0x11CAABE34
"""

# Filled from the assembled source by tools/verification; see tests that
# optionally re-assemble with Keystone and compare byte-for-byte.
BOOTSTRAP_CODE = bytes.fromhex(
    "f353bba9fd7bbea9103192527086a3723000c0f200023fd6fd7bc2a8fa070014"
)
PROBE_CODE = bytes.fromhex(
    "f353bba9090000902901069110659bd250fea1f23000c0f21f0010ebc0000054900d91d"
    "270fea1f23000c0f21f0010eb810800540c4478b99f610971280800549f810071e3070054"
    "2b0140b96e1500120f388052ce7d0f1b2a0102914a010e8b400100f94c0900b90e4a91520"
    "d000e8bad0140b94d0d00b94c4100918e0080520d000e8b0f048052b04540b8904500b8e"
    "f050071a1ffff548e2c81520d000e8b0f048052b04540b8904500b8ef050071a1ffff548"
    "e5882520d000e8b0f048052b04540b8904500b8ef050071a1ffff5471ecfbf0312243f90"
    "e6092d20ec0a3f23f020eebe10200542efe44b9ae0200342efe42b98e0100b92e0243b98"
    "e0500b92e0643b98e0900b92efe44b98e0d00b92eaa45b98e1100b92eae45b98e1500b9"
    "2eb245b98e1900b9911d00b94e688a522e29a6728e2100b96b0500112b0100b93dcf9317"
)

assert len(BOOTSTRAP_CODE) == BOOTSTRAP_SIZE
assert PROBE_END_ADDR <= 0x11E5C0000, "probe must stay inside stock scratch C"


# ---- Offline layout -------------------------------------------------------
SLOT_HEADER = struct.Struct("<QIII")  # ptr, batch_count, flags, first gyro sample


@dataclasses.dataclass(frozen=True)
class ProbeSnapshot:
    sequence: int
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
    bis_marker: int

    @property
    def lane(self) -> str:
        if self.pointer == IMU_CONTEXT_A:
            return "A"
        if self.pointer == IMU_CONTEXT_B:
            return "B"
        return "?"

    @property
    def has_bis(self) -> bool:
        return self.bis_marker == BIS_SLOT_MARKER and self.bis_norm != 0

    def normalized_bis(self) -> tuple[float, float, float] | None:
        """Values the camera's `bis_info 20` prints, without unit assertion.

        Raw X/Y are normalized by 1048576/S[0x4FC] and shown in millionths;
        raw roll needs only the millionth scale.  See ON_CAMERA_TEST_LOG.md.
        """
        if not self.has_bis:
            return None
        k = BIS_NORMALIZE_CONSTANT / self.bis_norm
        return (self.bis_x_raw * k * 1e-6,
                self.bis_y_raw * k * 1e-6,
                self.bis_roll_raw * 1e-6)

    def as_json(self) -> dict:
        value = dataclasses.asdict(self)
        value["lane"] = self.lane
        for name in ("gyro_yaw", "gyro_pitch", "gyro_roll"):
            value[name] = list(value[name])
        normalized = self.normalized_bis()
        value["normalized_bis"] = list(normalized) if normalized is not None else None
        return value


def decode_slot(data: bytes, *, sequence: int | None = None) -> ProbeSnapshot:
    """Decode one 448-byte snapshot slot; raises on an unwritten slot."""
    if len(data) != PROBE_SLOT_SIZE:
        raise ValueError(f"slot must be {PROBE_SLOT_SIZE} bytes")
    ptr, batch, flags, _first = SLOT_HEADER.unpack_from(data)
    if ptr not in (IMU_CONTEXT_A, IMU_CONTEXT_B):
        raise ValueError(f"not a probe slot: context pointer {ptr:#x}")
    yaw = struct.unpack_from("<32i", data, 16)
    pitch = struct.unpack_from("<32i", data, 144)
    roll = struct.unpack_from("<32i", data, 272)
    (bx, by, br, norm, bodyx, bodyy, bodyr, s_low, marker) = struct.unpack_from(
        "<iiiIiiIII", data, 400)
    if marker != BIS_SLOT_MARKER:
        raise ValueError(f"slot missing BIS1 marker (got {marker:#x})")
    if norm == 0:
        raise ValueError("slot has zero BIS normalizer")
    if sequence is None:
        sequence = -1
    return ProbeSnapshot(sequence, ptr, batch, flags, yaw, pitch, roll,
                         bx, by, br, norm, bodyx, bodyy, bodyr, s_low, marker)


def encode_slot(snapshot: ProbeSnapshot) -> bytes:
    """Inverse of decode_slot for offline tests and emulator fixtures."""
    out = bytearray(PROBE_SLOT_SIZE)
    struct.pack_into("<QIII", out, 0, snapshot.pointer, snapshot.batch_count,
                     snapshot.flags, snapshot.gyro_yaw[0])
    for offset, values in ((16, snapshot.gyro_yaw), (144, snapshot.gyro_pitch),
                           (272, snapshot.gyro_roll)):
        if len(values) != 32:
            raise ValueError("each axis needs exactly 32 samples in this prototype")
        struct.pack_into("<32i", out, offset, *values)
    struct.pack_into("<iiiIiiIII", out, 400, snapshot.bis_x_raw, snapshot.bis_y_raw,
                     snapshot.bis_roll_raw, snapshot.bis_norm, snapshot.body_x_raw,
                     snapshot.body_y_raw, snapshot.body_roll_raw, snapshot.bis_pointer,
                     snapshot.bis_marker)
    return bytes(out)


def decode_ring(state: bytes, ring: bytes, *, only_available: bool = True) -> list[ProbeSnapshot]:
    """Decode live ring slots in sequence order.

    `state` is the 8-byte counter area; `ring` is all 64 slot bytes.  The
    count is a u32 write counter.  Only completed slots below count are read,
    and after wraparound only the most recent 64 survive.
    """
    if len(state) < 4:
        raise ValueError("state must contain at least the u32 counter")
    if len(ring) < PROBE_SLOT_SIZE * PROBE_SLOT_COUNT:
        raise ValueError("ring dump is shorter than 64 slots")
    count = struct.unpack_from("<I", state)[0]
    first = max(0, count - PROBE_SLOT_COUNT) if only_available else 0
    last = count if only_available else PROBE_SLOT_COUNT
    snapshots = []
    for seq in range(first, last):
        idx = seq % PROBE_SLOT_COUNT
        snapshots.append(decode_slot(ring[idx * PROBE_SLOT_SIZE:(idx + 1) * PROBE_SLOT_SIZE],
                                     sequence=seq))
    return snapshots


def ring_dump_ranges(count: int) -> list[tuple[int, int]]:
    """Host-side addresses to retrieve for the completed slots only."""
    if count < 0:
        raise ValueError("count must be non-negative")
    first = max(0, count - PROBE_SLOT_COUNT)
    return [(PROBE_RING_ADDR + (seq % PROBE_SLOT_COUNT) * PROBE_SLOT_SIZE,
             PROBE_SLOT_SIZE) for seq in range(first, count)]


# ---- Optional assembler verification -------------------------------------
def assemble_bootstrap_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(BOOTSTRAP_SOURCE, addr=BOOTSTRAP_ADDR)
    return bytes(enc)


def assemble_probe_source() -> bytes:
    try:
        from keystone import Ks, KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("keystone-engine is needed only for source re-assembly") from exc
    enc, _ = Ks(KS_ARCH_ARM64, KS_MODE_LITTLE_ENDIAN).asm(PROBE_SOURCE, addr=PROBE_CODE_ADDR)
    return bytes(enc)


def armed_hook_qword() -> int:
    """The exact qword expected while the probe hook is installed."""
    return (IMU_HOOK_ORIGINAL_QWORD & 0xFFFFFFFF00000000) | IMU_HOOK_BRANCH_WORD


# ---- Hardware session helpers (COM4; imports mlconsole lazily) -------------
class ProbeSafetyError(RuntimeError):
    pass


_DQ_RE = re.compile(rb"([0-9A-Fa-f]{16}):\s*([0-9A-Fa-f]{16})\s+([0-9A-Fa-f]{16})")


def _console(port: str):
    # tools is a namespace package when run from the repository root (or with
    # the root on sys.path).  Keep all serial code optional for offline tests.
    from tools.mlconsole import Console
    c = Console(port, trace=False)
    c.command("", timeout=1.0)  # clear welcome text / get a stable prompt
    return c


def _read_qwords(c, address: int, count: int, *, fast: bool = False) -> list[int]:
    if address % 16 or count < 1:
        raise ValueError("dq requires a 16-byte-aligned address")
    values: list[int] = []
    for i in range(count):
        a = address + 16 * i
        matches = []
        for _attempt in range(2):
            # Console idle defaults to 250 ms; a dump of thousands of qwords
            # then takes ~10 minutes and camera auto-power-off can lose RAM.
            # `fast` reduces the quiet interval after output starts; retry
            # falls back to the normal timeout if a line was missed.
            if fast and _attempt == 0:
                out = c.command("dq %x " % a, 0.75, 0.03)
            else:
                out = c.command("dq %x " % a, 1.25)
            matches = list(_DQ_RE.finditer(out))
            if matches:
                break
        if not matches:
            raise ProbeSafetyError(f"no dump line for {a:#x}")
        m = matches[-1]
        if int(m.group(1), 16) != a:
            raise ProbeSafetyError(f"dump address mismatch for {a:#x}: {m.group(1)!r}")
        values.extend((int(m.group(2), 16), int(m.group(3), 16)))
    return values


def _read_bytes(c, address: int, length: int, *, fast: bool = False) -> bytes:
    start = address & ~15
    blocks = (address + length - start + 15) // 16
    raw = b"".join(q.to_bytes(8, "little") for q in _read_qwords(c, start, blocks, fast=fast))
    return raw[address - start:address - start + length]


def _write_bytes(c, address: int, data: bytes) -> None:
    if address % 8:
        raise ValueError("eq target must be 8-byte aligned")
    padded = data + b"\0" * ((-len(data)) % 8)
    for i in range(0, len(padded), 8):
        value = int.from_bytes(padded[i:i + 8], "little")
        c.command("eq %x %x" % (address + i, value), 1.25)


def _camera_identity(c) -> tuple[str | None, str | None]:
    text = c.command("version", 1.5).decode("utf-8", "replace")
    model = re.search(r"Modelname:\s*(.+)", text)
    version = re.search(r"Version:\s*([0-9A-Fa-f]+)", text)
    return (model.group(1).strip() if model else None,
            version.group(1).strip() if version else None)


def probe_status(c) -> dict:
    """Read-only status.  Code is compared byte-for-byte with the module."""
    model, version = _camera_identity(c)
    # IMU_HOOK_ADDR is 16-aligned; the first returned qword is E30..E37.
    hook_qword = _read_qwords(c, IMU_HOOK_ADDR, 1)[0]
    count = _read_qwords(c, PROBE_STATE_ADDR, 1)[0] & 0xFFFFFFFF
    code_now = _read_bytes(c, PROBE_CODE_ADDR, len(PROBE_CODE))
    boot_now = _read_bytes(c, BOOTSTRAP_ADDR, len(BOOTSTRAP_CODE))
    return {
        "model": model, "version": version, "fw_ok": model == "DC-S9" and version == "0210",
        "hook_qword": f"{hook_qword:016x}" if hook_qword is not None else None,
        "hook_original": hook_qword == IMU_HOOK_ORIGINAL_QWORD,
        "hook_armed": hook_qword == armed_hook_qword(),
        "count": count, "code_matches": code_now == PROBE_CODE,
        "bootstrap_matches": boot_now == BOOTSTRAP_CODE,
    }


def arm_probe(c) -> dict:
    """Install rules into RAM scratch and arm the hook.

    Refuses to touch a non-original hook.  Re-callable; rewrites the code and
    resets the ring counter.  The bootstrap flushes I-cache on every invoke.
    """
    status = probe_status(c)
    if not status["fw_ok"]:
        raise ProbeSafetyError(f"expected DC-S9 FW 0210, got {status['model']} / {status['version']}")
    if not status["hook_original"]:
        raise ProbeSafetyError("IMU hook is not original; run disarm/status first, do not layer probes")
    _write_bytes(c, BOOTSTRAP_ADDR, BOOTSTRAP_CODE)
    _write_bytes(c, PROBE_CODE_ADDR, PROBE_CODE)
    _write_bytes(c, PROBE_STATE_ADDR, b"\0" * 8)
    if _read_bytes(c, PROBE_CODE_ADDR, len(PROBE_CODE)) != PROBE_CODE:
        raise ProbeSafetyError("probe code readback mismatch; hook not installed")
    if _read_bytes(c, BOOTSTRAP_ADDR, len(BOOTSTRAP_CODE)) != BOOTSTRAP_CODE:
        raise ProbeSafetyError("bootstrap readback mismatch; hook not installed")
    _write_bytes(c, IMU_HOOK_ADDR, struct.pack("<Q", armed_hook_qword()))
    try:
        got = _read_qwords(c, IMU_HOOK_ADDR, 1)[0]
        if got != armed_hook_qword():
            raise ProbeSafetyError("hook readback mismatch after arm")
    except Exception:
        # A transient USB drop can happen while the camera is still running.
        # Do not hide it; the caller/reconnect can run `disarm`.
        raise
    return {"armed": True, "count": 0}


def disarm_probe(c) -> dict:
    """Restore the original IMU instruction if (and only if) our hook is there."""
    hook = _read_qwords(c, IMU_HOOK_ADDR, 1)[0]
    if hook == IMU_HOOK_ORIGINAL_QWORD:
        return {"restored": True, "already_original": True}
    if hook != armed_hook_qword():
        raise ProbeSafetyError(f"unexpected hook qword {hook:#018x}; refusing blind overwrite")
    _write_bytes(c, IMU_HOOK_ADDR, struct.pack("<Q", IMU_HOOK_ORIGINAL_QWORD))
    got = _read_qwords(c, IMU_HOOK_ADDR, 1)[0]
    if got != IMU_HOOK_ORIGINAL_QWORD:
        raise ProbeSafetyError(f"restore readback mismatch: {got:#018x}")
    return {"restored": True, "already_original": False}


def dump_probe(c, *, last: int | None = None) -> tuple[dict, list[ProbeSnapshot]]:
    """Read completed slots.  Requires the hook restored for a coherent dump."""
    hook = _read_qwords(c, IMU_HOOK_ADDR & ~15, 1)[0]
    if hook != IMU_HOOK_ORIGINAL_QWORD:
        raise ProbeSafetyError("refusing to dump while hook is armed (slots may be overwritten); disarm first")
    count = _read_qwords(c, PROBE_STATE_ADDR, 1)[0] & 0xFFFFFFFF
    first = max(0, count - PROBE_SLOT_COUNT)
    if last is not None:
        if last < 0:
            raise ValueError("last must be non-negative")
        first = max(first, count - last)
    rows = []
    for seq in range(first, count):
        addr = PROBE_RING_ADDR + (seq % PROBE_SLOT_COUNT) * PROBE_SLOT_SIZE
        raw = _read_bytes(c, addr, PROBE_SLOT_SIZE)
        rows.append(decode_slot(raw, sequence=seq))
    meta = {"model": "DC-S9", "fw": "0210", "state_count": count,
            "returned_sequences": [first, count], "format": "S9PROBE1"}
    return meta, rows


def write_snapshots_jsonl(path: str | Path, meta: dict, rows: Iterable[ProbeSnapshot]) -> None:
    p = Path(path)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps({"type": "meta", **meta}) + "\n")
        for row in rows:
            f.write(json.dumps({"type": "snapshot", **row.as_json()}) + "\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Bounded RAM-only gyro + raw BIS snapshot probe")
    ap.add_argument("--port", default="COM4")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("arm")
    sub.add_parser("disarm")
    d = sub.add_parser("dump")
    d.add_argument("--out", type=Path, required=True)
    d.add_argument("--last", type=int, default=None)
    args = ap.parse_args(argv)
    try:
        c = _console(args.port)
        try:
            if args.cmd == "status":
                print(json.dumps(probe_status(c), indent=2))
            elif args.cmd == "arm":
                print(json.dumps(arm_probe(c)))
            elif args.cmd == "disarm":
                print(json.dumps(disarm_probe(c)))
            elif args.cmd == "dump":
                meta, rows = dump_probe(c, last=args.last)
                write_snapshots_jsonl(args.out, meta, rows)
                print(json.dumps({"out": str(args.out), **meta}))
        finally:
            c.close()
    except (OSError, ProbeSafetyError, ValueError) as exc:
        print(f"camera_probe: {exc}", file=sys.stderr)
        return 2
    return 0


__all__ = [name for name in globals() if name.isupper()] + [
    "ProbeSnapshot", "decode_slot", "encode_slot", "decode_ring",
    "ring_dump_ranges", "assemble_bootstrap_source", "assemble_probe_source",
    "ProbeSafetyError", "armed_hook_qword", "probe_status", "arm_probe",
    "disarm_probe", "dump_probe", "write_snapshots_jsonl", "main",
]


if __name__ == "__main__":
    raise SystemExit(main())
