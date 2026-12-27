# Handoff: in-camera gyro + IBIS logger, state on 2026-12-23

`gyro_logger.py` works on the camera from arming to a stabilized clip (see [README.md](README.md)). It is loaded over the serial console and lost at power-off.

A clip whose first frame was measured now gets only the `.JSONL`; `--raw-files` adds `.GCSV` and `.IBS`. On camera this ran in the SD card pack 1.7, which changes one instruction of the earlier logger; the code here does the same in its own way and has only run in the emulator.

## Facts to rely on

| Topic | Value |
|---|---|
| Gyro | S = `0x1E009300` (pointer at `0x116347640`); live rates at S+`0x428/42C/430`, 1e-6 deg/s; Gyroflow orientation `xyZ` for channels 0, 1, 2 |
| IBIS | S+`0x2FC/300/304`: X, Y in nm, roll in microdegrees. Do **not** apply the normalizer at S+`0x4FC`. Image x = +X, y = -Y, roll = +roll in Gyroflow's JSONL |
| Recording flag | byte `0x116AEA800`, 1 while recording |
| First frame | centre of capture = first `0x11EE2AEF0` call after the flag - 17.5 ms (6K 29.97p, 4K 23.98p) |
| Clip number | u16 folder / file at `0x10F825A62/64`; advances about 2 s after a clip ends |
| Files | `write_file` `0x11CB245C0`, `append_file` `0x11CB24620`, `sprintf` `0x11C337314`, run from a job posted with `0x11CBE9810`. Opening fails while a recording runs or a clip is being closed |
| Readout | 25 ms in 6K open gate (24.6-24.9 measured at 29.97p; also used at 23.98p, in sync by eye, not measured), 20.3 ms in 4K UHD 23.98p; both use the full sensor width |
| Free RAM | `0x11E5C0000..0x11E676000` (unreferenced, unchanged by recordings); code at `0x11E5B6000..0x11E5B7F00`, text buffer `0x11E5B8000..0x11E5BF000` |

## Next steps

1. **Load from the SD card**, so no cable is needed: works in 6K open gate at 29.97p and 23.98p, and in 6K full height 6:5 at 29.97p, with the `gyro_ibis_logger` pack for the `latent-venus` repository ([pull request 5](https://github.com/wlxz-v/latent-venus/pull/5)).
   Still open there: its other video modes on the camera, and running next to the other SD packs.
2. **More 6K 29.97p clips with the finished version:** two so far (31 s and 13.5 s), with first-frame detection working and in sync in Gyroflow.
3. **More modes:** the checklist and the steps for each mode are in the [README](README.md#to-do-video-modes-not-mapped-yet).
4. **Other focal lengths and zooming.** The IBIS size was only checked at 18 mm. The live focal length is not located; `FLengthX10` in `bis_debug.c`'s CSV is a lead.
5. **Long clips** (over 45 s): drift, write time, and a recording that interrupts a write halfway.

## Not explained

- The IMU batches (not used any more) arrived about 35 ms late in P1037725 and 4-6 ms in P1037727. This probably explains the early 0.46 / 0.50 s start-delay groups.
- The JSONL's 11 ms IBIS offset is an empirical fit to Gyroflow (Omni) 1.3.0.

## Rules

- RAM only. Never write flash, or the settings range `0x10F810000..0x10F9163FF`.
- `disarm` before reloading a different version of the code; it refuses while clips are waiting.
- Expect a hook mistake to freeze the camera; pulling the battery clears everything.
