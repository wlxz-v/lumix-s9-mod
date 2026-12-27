"""Start delay and readout from a clip shot with IBIS on or off, using GCSV + IBS (needs CLIP_bands.npz from mode_timing.py).
Both logs share one clock; IBIS is taken 10 ms before the gyro time (PHASE2 §9), so one offset per band is fitted."""
import os
import sys, struct, numpy as np
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experimental_gyro_untested import optical_flow as of
A = Path(__file__).parent; F = Path(os.environ.get("S9_CLIPS", "clips")); clip = sys.argv[1]; num, den = map(int, sys.argv[2].split("/")); FPS = num / den; B = 8
z = np.load(A / f"{clip}_bands.npz"); d, H = z["d"], int(z["H"]); n = len(d); g = of.load_gcsv(F / f"{clip}.GCSV") * 4096e-6
cum = np.vstack([np.zeros(3), np.cumsum(g, 0) * .002]); tg = (np.arange(len(cum)) - .5) * .002
b = (F / f"{clip}.IBS").read_bytes(); u = lambda o: struct.unpack_from("<I", b, o)[0]; dec, N, lag = u(0x0C), u(0x10), u(0x40) / 24e6
pos = np.array([struct.unpack_from("<hhh", b, 128 + 8 * i) for i in range(N)]) * .128; pos[:, 2] /= 1000; ti = np.arange(N) * .002 * dec - lag; on = np.ptp(pos) > 0
def delta(t, v, e): return np.diff(np.column_stack([np.interp(e, t, v[:, k], left=np.nan, right=np.nan) for k in range(3)]), axis=0)
O = np.arange(-.08, .0401, .001); E = np.arange(n + 1) / FPS
G = {o: delta(tg, cum, E - o) for o in O}; I = {o: delta(ti, pos, E - o - .010) for o in O}
use = np.all([np.isfinite(v).all(1) for v in (G[O[0]], G[O[-1]], I[O[0]], I[O[-1]])], 0) & (np.abs(np.nan_to_num(G[O[len(O) // 2]])).max(1) < 1.5)
for ax, name in ((0, "x"), (1, "y")):
    rows, offs, err, w = [], [], [], []
    for j in range(B):
        y = d[:, j, ax]; ok = use & np.isfinite(y)
        if ok.sum() < 80: continue
        v = []
        for o in O:
            X = np.column_stack([G[o][ok]] + ([I[o][ok]] if on else []) + [np.ones(ok.sum())]); Y = y[ok]; k = np.ones(len(Y), bool)
            for _ in range(3):
                c = np.linalg.lstsq(X[k], Y[k], rcond=None)[0]; r = np.abs(Y - X @ c); k = r < 4 * 1.4826 * np.median(r) + 1e-9
            v.append(np.sqrt(np.mean(np.minimum(r, 4 * 1.4826 * np.median(r)) ** 2)))
        v = np.array(v); i = int(np.argmin(v)); o = O[i] + (.0005 * (v[i - 1] - v[i + 1]) / (v[i - 1] - 2 * v[i] + v[i + 1]) if 0 < i < len(O) - 1 else 0)
        rows.append((j + .5) / B - .5); offs.append(-o * 1e3); err.append(v[i] / np.std(y[ok]))
    sl, ic = np.polyfit(rows, offs, 1); print(f"{clip} {'IS on ' if on else 'IS off'} {name}: start delay {lag * 1e3 + ic:.1f} ms | readout {sl:.1f} ms (scatter {np.std(np.array(offs) - np.polyval([sl, ic], rows)):.1f}) err {np.median(err):.3f}")
