"""Reference Gyroflow JSONL (gyro + IBIS) from a clip whose P*.IBS holds live gyro: what the camera should write.

Rules Gyroflow (Omni 1.3.0) needs, from its Sony stabilizer code and telemetry-parser (PHASE2 §10):
  * IBIS: the same number of evenly spaced samples in every frame, from the frame's first-row readout on, none repeated.
  * The first gyro sample of the file must be at the first frame's startTimestampUs (it defines the clock).
Clock: t = 0 is the centre of capture of frame 1.  Signs: image x = +X, y = -Y, roll = +roll.
"""
import json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import ibis_log
FPS = 30000 / 1001

def build(ibs: Path, frames: int, *, exposure_s=None, readout_s=.025, ibis=True, per_frame=8, ibis_dt=0.0, gyro_dt=0.0, orient="xyZ"):
    """ibis_dt / gyro_dt move those samples later (s).  exposure_s None leaves the exposure out."""
    data = ibs.read_bytes(); meta, rows = ibis_log.parse(data)
    log = np.array([r.t_s for r in rows]) - ibis_log.LEAD_S[data[:8]] + (meta["lag_ms"] - 458) / 1e3    # live clock, 0 = edge + 458 ms
    pos = np.array([[r.x_nm, -r.y_nm, r.roll_deg] for r in rows]); gy = np.array([r.gyro for r in rows])
    start = [i / FPS - readout_s / 2 + (exposure_s or 0) / 2 for i in range(frames)]
    tg = start[0] + np.arange(int(frames / FPS * 500) + 10) / 500
    g = np.column_stack([np.interp(tg - gyro_dt, log, gy[:, k]) for k in range(3)])
    out = []
    for i, s in enumerate(start):
        k = np.nonzero((tg >= s - 1e-9) & (tg < s + 1 / FPS - 1e-9))[0]
        f = {"startTimestampUs": int(round(s * 1e6)), "endTimestampUs": int(round((s + readout_s) * 1e6)), "frameNumber": i + 1}
        if exposure_s: f["exposureTimeUs"] = round(exposure_s * 1e6)
        f.update(cropX=0, cropY=0, cropWidth=5952, cropHeight=3968)
        f["imu"] = [{"sampleTimestampUs": int(round(tg[j] * 1e6)), "gyroscopeX": round(g[j, 0], 4), "gyroscopeY": round(g[j, 1], 4), "gyroscopeZ": round(g[j, 2], 4)} for j in k]
        if ibis:
            ti = s + np.arange(per_frame) / per_frame / FPS
            q = np.column_stack([np.interp(ti - ibis_dt, log, pos[:, c]) for c in range(3)])
            f["ibis"] = [{"sampleTimestampUs": int(round(t * 1e6)), "shiftXNm": round(v[0]), "shiftYNm": round(v[1]), "rollAngleDegrees": round(v[2], 5)} for t, v in zip(ti, q)]
        m = {"magicString": "GyroflowProtobuf", "protocolVersion": 1}
        if i == 0:
            m["header"] = {"camera": {"cameraBrand": "Panasonic", "cameraModel": "DC-S9", "pixelPitchXNm": 5980, "pixelPitchYNm": 5980,
                                       "sensorPixelWidth": 5952, "sensorPixelHeight": 3968, "imuOrientation": orient},
                           "clip": {"frameWidth": 5952, "frameHeight": 3968, "durationUs": frames / FPS * 1e6, "recordFrameRate": FPS, "sensorFrameRate": FPS,
                                    "fileFrameRate": FPS, "imuSampleRate": 500, "pixelAspectRatio": 1.0, "frameReadoutTimeUs": readout_s * 1e6, "frameReadoutDirection": "TopToBottom"}}
        m["frame"] = f; out.append(json.dumps(m, separators=(",", ":")))
    return "\n".join(out) + "\n"
