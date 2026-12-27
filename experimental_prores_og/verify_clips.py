"""Check a full set of open-gate MOVs offline with FFmpeg and FFprobe."""

import argparse
import hashlib
import json
import subprocess
from fractions import Fraction
from pathlib import Path

from open_gate import OG_PROFILES

FPS = Fraction(24000, 1001)
SIZES = {profile[8:10] for profile in OG_PROFILES}


def probe(path, *options):
    data = subprocess.check_output(["ffprobe", "-v", "error", "-of", "json", *options, str(path)])
    return json.loads(data)


def verify(path):
    info = probe(path, "-show_streams", "-show_format")
    (video,) = [s for s in info["streams"] if s["codec_type"] == "video"]
    size = video["width"], video["height"]
    if size not in SIZES or (video["codec_name"], video["codec_tag_string"], video["pix_fmt"]) != (
        "prores",
        "apcn",
        "yuv422p10le",
    ):
        raise ValueError("expected one of the three 10-bit ProRes 422 open-gate modes")
    count = int(video["nb_frames"])
    if count < 2 or Fraction(video["avg_frame_rate"]) != FPS:
        raise ValueError("expected at least two frames at 24000/1001 fps")
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if not audio or any(abs(Fraction(s["duration"]) - count / FPS) > 1 / FPS for s in audio):
        raise ValueError("missing audio or audio duration differs by more than one frame")
    packets = probe(path, "-select_streams", "v:0", "-show_entries", "packet=pts")["packets"]
    step = 1 / (FPS * Fraction(video["time_base"]))
    if len(packets) != count or any(
        int(packet["pts"]) != int(packets[0]["pts"]) + i * step for i, packet in enumerate(packets)
    ):
        raise ValueError("video packet count or timestamp discontinuity")
    progress = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-progress",
            "pipe:1",
            "-i",
            str(path),
            "-map",
            "0:v:0",
            "-map",
            "0:a",
            "-fps_mode",
            "passthrough",
            "-f",
            "null",
            "-",
        ],
        text=True,
    )
    final = dict(line.split("=", 1) for line in progress.splitlines() if "=" in line)
    if final.get("frame") != str(count) or final.get("progress") != "end":
        raise ValueError("incomplete decode")
    digest = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(4 << 20), b""):
            digest.update(block)
    return {
        "width": size[0],
        "height": size[1],
        "decoded_frames": count,
        "duration_s": float(video["duration"]),
        "file_bit_rate_bps": int(info["format"]["bit_rate"]),
        "sha256": digest.hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("clips", type=Path, nargs="+", help="one or more clips for each of the three sizes")
    args = parser.parse_args()
    results = []
    for path in args.clips:
        try:
            results.append(verify(path.resolve(strict=True)))
        except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
            parser.error(f"{path.name} failed: {error}")
    missing = SIZES - {(r["width"], r["height"]) for r in results}
    if missing:
        parser.error(f"missing sizes: {sorted(missing)}")
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
