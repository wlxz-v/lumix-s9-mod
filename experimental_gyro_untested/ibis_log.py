#!/usr/bin/env python3
"""Decode the camera-written IBIS sidecar P*.IBS (gyro_logger.py --ibis-hz).

Times are relative to video frame 0 (recording-flag edge + lag), the same reference as the cut GCSV.

Calibration state (P1037727, 18 mm, distant scene, checked against P1037725; 2026-12-22):
  * X/Y: RAW values are nanometres (320 um per degree of gyro, 314 predicted; video 0.034 px/um, 0.0337 predicted).
    The normalizer of the debug printout is NOT applied; it is kept only as information.  Roll is microdegrees.
  * Signs in the video: image x = +logged X, image y = -logged Y, image roll = -logged roll.  Values keep the logged signs.
  * Timing: logged values lead the video by about 12 ms on both clips; LEAD_S corrects for it.
    The GCSV gyro is NOT a timing reference: its own delay differed by ~31 ms between these two clips.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import struct
import sys
from pathlib import Path

from . import gyro_logger as g

GYRO_DEG = (1 << g.SHIFT) * 1e-6
# Added to every time: logged sensor position -> the video time it belongs to (+-0.004 s, two clips).  Version 1 headers
# carry the lag of the batch clock (460 ms), version 2 the lag of the live clock (458 ms); both put frame 0 at edge + 448 ms.
LEAD_S = {b"S9IBIS1\0": 0.012, b"S9IBIS2\0": 0.010}


@dataclasses.dataclass(frozen=True)
class IbisSample:
    t_s: float            # relative to frame 0
    x_nm: float
    y_nm: float
    roll_deg: float
    normalizer: int       # 0 = invalid sample (time kept, values zero)
    gyro: tuple | None = None   # live gyro ch0..2 in deg/s, sampled at the same instant (16-byte records)


def parse(data: bytes) -> tuple[dict, list[IbisSample]]:
    if len(data) < g.IBIS_HEADER_SIZE or data[:8] not in LEAD_S:
        raise ValueError("not an S9IBIS1/S9IBIS2 file")
    lead = LEAD_S[data[:8]]
    u = lambda off: struct.unpack_from("<I", data, off)[0]
    q = lambda off: struct.unpack_from("<Q", data, off)[0]
    hsize, rsize = struct.unpack_from("<HH", data, g.I_FMT)
    shift, norm_shift = struct.unpack_from("<HH", data, g.I_SHIFTS)
    n, decim = u(g.I_N), u(g.I_DECIM)
    if hsize != g.IBIS_HEADER_SIZE or rsize not in (8, 16) or not decim:
        raise ValueError("unsupported S9IBIS1 layout")
    if len(data) != hsize + n * rsize:
        raise ValueError(f"file length {len(data)} does not match {n} samples (incomplete write?)")
    first, last, rise = q(g.I_T_FIRST), q(g.I_T_LAST), q(g.I_T_RISE)
    if not rise:
        raise ValueError("no recording-start time in the header; samples cannot be placed on the video")
    frame0 = rise + u(g.I_LAG)
    step = (last - first) / (n - 1) if n > 1 else 0.0
    meta = {"clip": f"P{u(g.I_FOLDER):03d}{u(g.I_FILE):04d}", "samples": n, "nominal_hz": 500 / decim,
            "measured_hz": g.COUNTER_HZ / step if step else None,
            "start_s": (first - frame0) / g.COUNTER_HZ + lead, "end_s": (last - frame0) / g.COUNTER_HZ + lead,
            "lag_ms": u(g.I_LAG) * 1000 / g.COUNTER_HZ, "gyro_cut_ok": bool(u(g.I_CUT_OK)),
            "max_call_gap_ms": u(g.I_MAX_DT) * 1000 / g.COUNTER_HZ, "truncated": bool(u(g.I_TRUNC)),
            "invalid_samples": u(g.I_BAD), "clamped_values": u(g.I_CLAMPED), "lead_ms_applied": lead * 1000,
            "calibrated": "18 mm only: see module docstring"}
    rows = []
    for i in range(n):
        x, y, r, norm = struct.unpack_from("<hhhH", data, hsize + i * rsize)
        nz = norm << norm_shift
        rows.append(IbisSample((first + i * step - frame0) / g.COUNTER_HZ + lead, float(x << shift), float(y << shift),
                               (r << shift) * 1e-6 if nz else 0.0, nz,
                               tuple(v * GYRO_DEG for v in struct.unpack_from("<hhh", data, hsize + i * rsize + 8))
                               if rsize == 16 else None))
    return meta, rows


def write_csv(rows: list[IbisSample], path: Path) -> None:
    with path.open("w", encoding="ascii", newline="\n") as fh:
        fh.write("t_s,x_nm,y_nm,roll_deg,normalizer" + (",g0_dps,g1_dps,g2_dps" if rows and rows[0].gyro else "") + "\n")
        for r in rows:
            fh.write(f"{r.t_s:.6f},{r.x_nm:.0f},{r.y_nm:.0f},{r.roll_deg:.6f},{r.normalizer}"
                     + ("".join(f",{v:.3f}" for v in r.gyro) if r.gyro else "") + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Decode a camera-written P*.IBS file (calibrated at 18 mm)")
    ap.add_argument("ibs", type=Path)
    ap.add_argument("--csv", type=Path)
    args = ap.parse_args(argv)
    try:
        meta, rows = parse(args.ibs.read_bytes())
        ok = [r for r in rows if r.normalizer]
        if ok:
            meta["range_x_um"] = [round(f(r.x_nm for r in ok) / 1000, 1) for f in (min, max)]
            meta["range_y_um"] = [round(f(r.y_nm for r in ok) / 1000, 1) for f in (min, max)]
            meta["range_roll_deg"] = [round(f(r.roll_deg for r in ok), 4) for f in (min, max)]
            meta["normalizer_range"] = [min(r.normalizer for r in ok), max(r.normalizer for r in ok)]
        if args.csv:
            write_csv(rows, args.csv)
        print(json.dumps(meta, indent=2))
    except (OSError, ValueError) as exc:
        print(f"ibis_log: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
