"""Start delay, scale and rolling-shutter readout of a video mode, from an IBIS-off clip and its GCSV.

Each frame is split into horizontal bands; every band's motion is fitted to the gyro on its own with a free time offset.
Mean offset = error of the start delay used for the GCSV (video time of its t=0; 0 is ideal).  Offset slope over rows = readout.
usage: mode_timing.py CLIP num/den [max deg per frame]
"""
import os
import sys, numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import optical_flow as of
A = Path(__file__).parent; F = Path(os.environ.get("S9_CLIPS", "clips")); clip = sys.argv[1]
num, den = map(int, sys.argv[2].split("/")); FPS = num / den; LIM = float(sys.argv[3]) if len(sys.argv) > 3 else 2.0
W, B = 960, 8; p = A / f"{clip}_bands.npz"
if not p.exists():
    import cv2, subprocess; cv2.setNumThreads(3)
    w, h = map(int, subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(F / f"{clip}.MOV")], capture_output=True, text=True).stdout.strip().strip(",").split(",")[:2])
    H = round(W * h / w / 2) * 2; f = of.decode_gray(F / f"{clip}.MOV", W, H); out = np.full((len(f) - 1, B, 2), np.nan)
    lk = dict(winSize=(25, 25), maxLevel=4, criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 30, .01))
    for i, (a, b) in enumerate(zip(f, f[1:])):
        q = cv2.goodFeaturesToTrack(a, 900, .005, 9, blockSize=7)
        if q is None: continue
        r, s1, _ = cv2.calcOpticalFlowPyrLK(a, b, q, None, **lk); back, s2, _ = cv2.calcOpticalFlowPyrLK(b, a, r, None, **lk)
        ok = (s1.ravel() == 1) & (s2.ravel() == 1) & (np.linalg.norm((q - back).reshape(-1, 2), axis=1) < .5)
        x, y = q.reshape(-1, 2)[ok], r.reshape(-1, 2)[ok]
        if len(x) < 60: continue
        M = np.column_stack([x[:, 0] - W / 2, x[:, 1] - H / 2, np.ones(len(x))]); d = y - x; k = np.ones(len(x), bool)
        for _ in range(4):
            c = np.linalg.lstsq(M[k], d[k], rcond=None)[0]; e = np.linalg.norm(d - M @ c, axis=1); k = e < max(3 * np.median(e[k]), .3)
        for j in range(B):
            m = k & (np.minimum(x[:, 1] * B // H, B - 1) == j)
            if m.sum() >= 5: out[i, j] = np.mean(d[m] - (M[m] - [0, 0, 0]) @ c * 1.0, 0) + np.array([0, H * ((j + .5) / B - .5), 1]) @ c
    np.savez(p, d=out, H=H)
z = np.load(p); d, H = z["d"], int(z["H"]); n = len(d); g = of.load_gcsv(F / f"{clip}.GCSV") * 4096e-6
cum = np.vstack([np.zeros(3), np.cumsum(g, 0) * .002]); t = (np.arange(len(cum)) - .5) * .002
def angle(off): e = np.arange(n + 1) / FPS - off; return np.diff(np.column_stack([np.interp(e, t, cum[:, k], left=np.nan, right=np.nan) for k in range(3)]), axis=0)
O = np.arange(-.06, .0601, .001); base = angle(0); use = np.isfinite(angle(-.06)).all(1) & np.isfinite(angle(.06)).all(1) & (np.abs(np.nan_to_num(base)).max(1) < LIM)
for ax, name, gc in ((0, "x", 0), (1, "y", 1)):
    rows, offs, gain, q = [], [], [], []
    for j in range(B):
        y = d[:, j, ax]; ok = use & np.isfinite(y)
        if ok.sum() < 80: continue
        best = []
        for o in O:                                        # offset o: GCSV t=0 sits at video time o
            X = np.column_stack([angle(o)[ok], np.ones(ok.sum())]); Y = y[ok]; k = np.ones(len(Y), bool)
            for _ in range(3):
                c = np.linalg.lstsq(X[k], Y[k], rcond=None)[0]; r = Y - X @ c; k = np.abs(r) < 4 * 1.4826 * np.median(np.abs(r)) + 1e-9
            best.append((np.sqrt(np.mean(np.minimum(np.abs(r), 4 * 1.4826 * np.median(np.abs(r))) ** 2)), c[gc]))
        v = np.array([b[0] for b in best]); i = int(np.argmin(v)); o = O[i]
        if 0 < i < len(O) - 1: o += .001 * .5 * (v[i - 1] - v[i + 1]) / (v[i - 1] - 2 * v[i] + v[i + 1])
        rows.append((j + .5) / B - .5); offs.append(-o * 1e3); gain.append(abs(best[i][1])); q.append(v[i] / np.std(y[ok]))
    sl, ic = np.polyfit(rows, offs, 1); res = np.std(np.array(offs) - np.polyval([sl, ic], rows)); f_px = np.median(gain) * 180 / np.pi
    print(f"{clip} {name}: GCSV offset {-ic:+.1f} ms | readout {sl:.1f} ms (scatter {res:.1f}) | width seen at 18 mm {W / f_px * 18:.2f} mm | err {np.median(q):.3f} | per band {np.round(-np.array(offs), 1).tolist()}")
