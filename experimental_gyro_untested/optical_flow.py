#!/usr/bin/env python3
"""Per-frame optical-flow motion estimate for gyro calibration (analysis only).

Decodes a clip to a small grayscale stream with ffmpeg and estimates the
similarity transform between each pair of adjacent frames (cv2 corners + LK
forward/backward check + estimateAffinePartial2D).  Output: an (N-1, 4) float64
array, row i = motion from frame i to i+1 as
``[rotation_deg, center_dx_px, center_dy_px, scale]`` where dx/dy are the
displacement of the image centre at the analysis resolution.

Requires numpy and opencv (the temp venv, not the camera tools).
"""
from __future__ import annotations

import argparse
import math
import subprocess
from pathlib import Path

import numpy as np

W, H = 480, 320


def decode_gray(video: Path, width: int = W, height: int = H, ffmpeg: str = "ffmpeg") -> np.ndarray:
    cmd = [ffmpeg, "-v", "error", "-i", str(video), "-an",
           "-vf", f"scale={width}:{height}:flags=area,format=gray",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    data = subprocess.run(cmd, check=True, capture_output=True).stdout
    n = len(data) // (width * height)
    return np.frombuffer(data[: n * width * height], np.uint8).reshape(n, height, width)


def load_gcsv(path: Path) -> np.ndarray:
    """Raw gyro columns (N, 3) of a GCSV file."""
    lines = path.read_text(encoding="ascii").splitlines()
    start = lines.index("t,gx,gy,gz") + 1
    return np.array([[float(x) for x in ln.split(",")] for ln in lines[start:]])[:, 1:4]


def pair_motion(a: np.ndarray, b: np.ndarray):
    import cv2
    h, w = a.shape
    p0 = cv2.goodFeaturesToTrack(a, maxCorners=400, qualityLevel=0.01, minDistance=8, blockSize=7)
    if p0 is None or len(p0) < 8:
        return [math.nan] * 4
    lk = dict(winSize=(21, 21), maxLevel=3,
              criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, 0.01))
    p1, st1, _ = cv2.calcOpticalFlowPyrLK(a, b, p0, None, **lk)
    p0r, st2, _ = cv2.calcOpticalFlowPyrLK(b, a, p1, None, **lk)
    fb = np.linalg.norm((p0 - p0r).reshape(-1, 2), axis=1)
    good = (st1.ravel() == 1) & (st2.ravel() == 1) & (fb < 1.0)
    if good.sum() < 8:
        return [math.nan] * 4
    m, _ = cv2.estimateAffinePartial2D(p0[good], p1[good], method=cv2.RANSAC,
                                       ransacReprojThreshold=1.5)
    if m is None:
        return [math.nan] * 4
    rot = math.degrees(math.atan2(m[1, 0], m[0, 0]))
    scale = math.hypot(m[0, 0], m[1, 0])
    c = np.array([w / 2.0, h / 2.0, 1.0])
    moved = m @ c
    return [rot, moved[0] - c[0], moved[1] - c[1], scale]


def clip_motion(video: Path, ffmpeg: str = "ffmpeg") -> np.ndarray:
    frames = decode_gray(video, ffmpeg=ffmpeg)
    return np.array([pair_motion(frames[i], frames[i + 1]) for i in range(len(frames) - 1)],
                    dtype=np.float64)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("video", type=Path)
    ap.add_argument("--out", type=Path, required=True, help=".npy output")
    ap.add_argument("--ffmpeg", default="ffmpeg")
    args = ap.parse_args(argv)
    arr = clip_motion(args.video, ffmpeg=args.ffmpeg)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    np.save(args.out, arr)
    print(f"{args.out}: {arr.shape[0]} frame pairs, nan rows={int(np.isnan(arr[:, 0]).sum())}")


if __name__ == "__main__":
    main()
