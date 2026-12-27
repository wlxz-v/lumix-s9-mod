# Full-height 4:3 / 6:5 prototype — 4:3 (23.98p), 6:5 (23.98p, 29.97p) and scaled 4K 6:5 (29.97p) recorded, the rest **not camera-tested**

This folder accompanies `tools/mlmode_s9_fullheight_exp.py`. It is an
experimental attempt to record **full-frame-height** crops at approximately 4:3
or 6:5 without falling back to the stock APS-C 3328×2496 4:3 mode.

Only 4:3 at 23.98p, 6:5 at 23.98p / 29.97p and scaled 4K 6:5 at 29.97p have
recorded on a camera, in clips of 16 seconds or less (see below). None of it is in the web activator,
`mlmood.py`, or `data/verified_modes_manifest.json`.

## Candidate modes

| Mode | Output | Ratio | 2-column TILE split | Live-View ratio |
| --- | --- | --- | --- | --- |
| `cs6k_full_43` | 5280×3968 | 1.33065:1 (~4:3, 0.20% narrow) | 2688 + 2592 (84 + 81 × 32 px) | 165:124 → 1440×1080 |
| `cs6k_full_65` | 4768×3968 | 1.20161:1 (~6:5, 0.13% wide) | 2400 + 2368 (75 + 74 × 32 px) | 149:124 → 1296×1080 |
| `cs4k_full_65` | 3840×3200, scaled down from the 4768×3968 crop | 1.2:1 (6:5) | 1920 + 1920 (60 + 60 × 32 px) | 1296×1080 |
| `cs3k_full_65_48p` | 3072×2560 @ 47.95p, scaled down from the 4768×3968 crop | 1.2:1 (6:5) | 1536 + 1536 (48 + 48 × 32 px) | 1296×1080 |
| `cs4k_full_65_48p` | 3840×3200 @ 47.95p, scaled down from the 4768×3968 crop | 1.2:1 (6:5) | 1920 + 1920 (60 + 60 × 32 px) | 1296×1080 |

The first two output the full 3968-row height of the stock 6K 3:2 Open Gate. 3968 is not
divisible by 3 or 5, so exact 4:3 / 6:5 needs a non-integer width. The widths
above are 32-pixel aligned candidates chosen for the existing 2-column CTU
layout, not claimed exact ratios. (Exact 4:3 or 6:5 would need e.g. 5280×3960
or 4752×3960, losing 8 rows; that variant is not implemented.)

## Camera results

- **2026-12-23, `cs6k_full_43`, first split 2624 + 2656, 23.98p, no Live View
  hooks:** recorded, stopped and played back. `P1037824.MOV` is HEVC Main 10
  5280×3968, 120 frames, no decode errors. **Defect:** 8 wrong columns at
  x=2624–2631, and everything to the right is 8 px late. A stock 6K clip has no
  such seam.
- The left tile is now a multiple of 96 (2688 and 2400). The packing explanation
  in the code is a hypothesis.
- **2026-12-23, `cs6k_full_43`, split 2688 + 2592, 23.98p, no Live View hooks:
  works.** `P1037825.MOV` is HEVC Main 10 5280×3968, 276 frames (11.5 s), about
  192 Mbps, no decode errors, no strip or shift at x=2624 or x=2688 in 7 sampled
  frames. The viewfinder stays 3:2.
- **2026-12-23, `cs6k_full_65`, split 2400 + 2368, no Live View hooks: works.**
  `P1037826.MOV` (23.98p, 264 frames, about 188 Mbps) and `P1037827.MOV` (29.97p,
  315 frames, about 193 Mbps) are HEVC Main 10 4768×3968, no decode errors, no
  strip or shift at x=2400 in 6 sampled frames each.
- **2026-12-23, `cs4k_full_65`, 29.97p, no Live View hooks:** recorded and
  stopped. `P1037828.MOV` is HEVC Main 10 3840×3200, 480 frames, about
  192 Mbps, no decode errors, clean at the x=1920 tile boundary in 6 sampled
  frames. Distant objects have the same relative size as in the 4768×3968 clip,
  so the 6K path does scale down when crop and output differ.
- **2026-12-23, `cs3k_full_65_48p`, 47.95p, no Live View hooks: fails, corrupt
  picture.** It recorded and stopped, and `P1037829.MOV` decodes cleanly (HEVC
  Main 10 3072×2560, 552 frames, 47.952p, framing correct). But the right edge is
  a saturated strip from about x=2926–2953, black is lifted (0.1% luma 356
  against 128) and horizontal edges have false colour.
- **2026-12-23, 6:5 at 4768×3968 with the gyro logger, 29.97p: works.** Three
  clips (14 to 19 s) recorded with the SD card pack `gyro_ibis_logger`,
  `MODE=6K65`, in [latent-venus](https://github.com/wlxz-v/latent-venus/pull/5).
  That pack keeps the tile table at another address.
- Not tested yet: 4:3 at 29.97p, 24p and 25p, longer clips, and `--with-lv`.
- **Do not load these modes together with the serial gyro logger.** Both use
  `0x11E5B6000` and the installer does not check for the logger, so clear it with
  a battery pull first.

## 47.95p modes (failed)

**Do not load these.** Both use hmax 455, and the picture from it is corrupt. The
strip starts at sensor column 5210–5250 of 6104, so about 86% of each line arrives.
If the missing part is only transfer time, a full line needs hmax of about 530,
which limits a full-height 1×1 readout to about 44 fps. That is an estimate from
one clip. Stock 47.95p at hmax 455 uses narrower readouts (4184 columns or fewer).
The lifted black and false colour may have the same cause; that is not proven, and
drv `0x0B` has not yet recorded a clean picture at any timing.

Both use the 4K 48/50/60p menu path, like the 3K Open Gate modes, with the 11-bit
full-height 1×1 sensor mode (drv `0x0B`) in the LUT slots. That sensor mode has no
47.95p timing row, so the unused drv `0x02` row at `0x11E3F5920` is redirected to a
new block: hmax 455, vmax 4400, ws5 260 = 47.952 fps.

- **Select 47.95p only.** 50p and 48.00p have no timing row for this sensor mode,
  and its stock 59.94p row is shorter than the full height.
- `cs3k_full_65_48p` has fewer pixels than UHD, as every mode proven on this path
  does.
- `cs4k_full_65_48p` was not recorded. It has 48% more pixels than UHD. No proven mode on this path is
  larger than UHD, and it is not known whether its frame buffers are big enough.

## What the prototype changes

The 24/25/29.97p modes work as follows.

It follows the verified `cs6k_25p` donor path in `tools/mlmode_s9.py`:

1. **ISP crop** at `ISP_CROP_BLK6_3_2_VA` (`0x11E3D7A38`) becomes `W×3968`.
2. **P06 geometry immediates**:
   - `0x11C7844F0` and `0x11CA8E04C`: width → candidate width.
   - `0x11C7844F8` and `0x11CA8E054`: height → 3968 (already stock; written so
     both paths stay explicitly consistent).
   - `0x11CA8E05C` / `0x11CA8E064`: Live-View geometry → 1440×1080 or
     1296×1080.
   - The two **width** addresses are inferred direct siblings of the two
     height addresses already proven by `cs6k_25p`. The recordings above
     exercise them. Preflight expects the stock `mov w0,#5952` encoding
     there and aborts on mismatch before writing.
3. **HEVC descriptors**: all four stock 6K Open Gate descriptors
   (23.98/24/25/29.97p) get the new width, height, slice and macroblock fields.
4. **HEVC TILE**: `TILE_6KOG_2T_4R` widths and width-array change. The
   column-count array is written to scratch RAM at `SCR_4K_COLS_VA`; the row
   partition remains the stock 6K 3968-row pointer `0x11D62ECA8`.
5. **Optional Live View hooks** (`--with-lv` only): remap the 3:2 Open Gate
   aspect through the same `disp_letterbox_wrapper` path used by `cs6k_25p`.
   Default is **off**, matching the project's recommendation for new geometry
   experiments. The preview may therefore not show the final crop until post.

Sensor LUT slots, readout timing, 4:2:2 tables and P09/VCL switches are not
changed. The hypothesis is that the 6K branch takes width/height from the P06
geometry and descriptors, as `cs6k_25p` does for height. The recordings above
support it for the width as well.

## Reality checks before claiming success

- `python -X utf8 tools/mlmode_s9_fullheight_exp.py selftest` needs the P06 and
  P09 partition images (see `firmware/README.md`). It should pass the stock
  qword preflight on all writes.
- If it fails at `0x11C7844F0` or `0x11CA8E04C` with a stock mismatch, **stop**:
  the inferred width instruction/register is wrong for this firmware. Do not
  bypass the check. Re-derive those sites from P06 disassembly and update the
  constants.
- Even a passing offline selftest does not prove encoder/VCL acceptance. A
  wrong geometry can freeze the viewfinder, lock recording at start/stop, or
  reset the camera. All changes are RAM-only: remove the battery for ~5 s to
  return to stock.
- `--with-lv` was historically capable of triggering USB-CDC re-enumeration
  when hot-written. Test only after a successful no-LV recording.

## Commands

Run these from the repo root. `P06_PATH` / `P09_PATH` may point to the vendor
partition images; `firmware/` is the default lookup directory.

```powershell
# Offline only:
python -X utf8 tools/mlmode_s9_fullheight_exp.py list
python -X utf8 experimental_fullheight_untested/test_fullheight_modes.py -v
python -X utf8 tools/mlmode_s9_fullheight_exp.py selftest

# Inspect the compiled qword plan (still offline; requires P06/P09):
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --dry-run

# Deliberate on-camera experiment, Live View hooks OFF by default:
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --force --port COM3
# Select in camera: MOV · 6K (5952x3968) 25p / 24p / 29.97p · HEVC 4:2:0 10-bit
# Switch away and back once, then record a short clip.

# Inspect / restore:
python -X utf8 tools/mlmode_s9_fullheight_exp.py status cs6k_full_43 --port COM3
python -X utf8 tools/mlmode_s9_fullheight_exp.py restore cs6k_full_43 --port COM3

# Only after the no-LV test works, try Live View hooks:
python -X utf8 tools/mlmode_s9_fullheight_exp.py install cs6k_full_43 --with-lv --force --port COM3
python -X utf8 tools/mlmode_s9_fullheight_exp.py restore cs6k_full_43 --with-lv --port COM3
```

Install/restore only one mode at a time and restore before switching candidates.
`--no-lv` exists on the main engine for historical reasons; this experimental
script uses the inverse, `--with-lv` (off by default).

## USB remote-control apps stop connecting

LUMIX Flow, LUMIX Tether and OmniCineControl need the camera's PTP identity,
`04DA:2382`. The commands above need the serial console (`04DA:FFFE`), reached
through service mode (`04DA:2370`). Neither offers PTP. When you finish:

```powershell
python -X utf8 tools/usb_mode.py status
python -X utf8 tools/usb_mode.py restore --confirm
```

Then follow the printed steps: battery out for 30 s, normal start, **[USB Mode] >
[PC(Tether)]**. That also removes a mode loaded over serial. The SD card pack
(`MODE=6K65` in latent-venus) loads in a normal start without the serial console;
USB live view
works with that pack loaded (measured 2026-12-23); recording at the same time has not
been tested.

## Acceptance criteria for a real PASS

1. Offline `selftest` passes and the camera writes/reads back the plan.
2. Viewfinder/recording starts; a 3–5 s clip records and stops normally.
3. `ffprobe` reports the intended width × **3968**, 10-bit HEVC 4:2:0, expected
   frame rate.
4. Playback is normal and there is no unexpected crop, stretch, green frame or
   rolling restart. Only then update `data/verified_modes_manifest.json`, add an
   evidence folder under `已过实拍/`, and consider exposing it in the web UI.

## Files

- `tools/mlmode_s9_fullheight_exp.py` — mode builders + experimental CLI.
- `experimental_fullheight_untested/test_fullheight_modes.py` — offline unit
  tests using a synthetic stock image built from `data/_mode_qwords.pkl`.
