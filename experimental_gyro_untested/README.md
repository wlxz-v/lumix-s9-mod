# In-camera gyro + IBIS logger for Gyroflow (LUMIX DC-S9, FW 0210)

Writes a motion file next to every clip, straight from the camera, so Gyroflow can stabilize it **without auto-sync**, with the camera's own IBIS **on or off**.

> **中文摘要**：在机内为每段视频写出一个 `.JSONL`（陀螺仪 + IBIS + 卷帘读出时间；只在写不好 `.JSONL` 时才另写 `.GCSV` / `.IBS`），Gyroflow 无需自动同步即可防抖。100% RAM-only，不写 Flash / EEPROM，断电即失效；通过服务模式串口装载。已在 DC-S9 FW 0210 真机验证：6K Open Gate 29.97p / 23.98p 与 4K 23.98p（18 mm）。6K 23.98p 沿用 29.97p 的读出时间，尚未测量。无需串口线的 SD 卡版本见 [latent-venus PR 5](https://github.com/wlxz-v/latent-venus/pull/5)。目录名保留 `untested` 仅为兼容导入路径。

**Status (2026-12-23):** works on one DC-S9 with FW 0210. RAM only: nothing is written to flash or EEPROM, and switching the camera off removes it.
The folder keeps its `_untested` name only so imports and links do not break.

| Video mode (18 mm) | Arm options | On camera |
|---|---|---|
| 4K UHD 23.98p, full frame | `--fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 20.3` | Finished version: 6 clips, all aligned |
| 6K 3:2 open gate 29.97p | `--readout-ms 25` (the other defaults fit) | Finished version: 2 clips, 31 s and 13.5 s (`t0=FRAME0`), in sync in Gyroflow, with the same logger code loaded from the SD card ([latent-venus pull request 5](https://github.com/wlxz-v/latent-venus/pull/5)). Earlier: 3 clips with the version before first-frame detection |
| 6K 3:2 open gate 23.98p | `--fps 23.98 --readout-ms 25` | Finished version: 2 clips, 10 s and 12.5 s (`t0=FRAME0`), in sync in Gyroflow by eye, also logged from the SD card. For the 10 s clip the JSONL was built on a PC from the camera's log. The 25 ms is carried over from 29.97p, not measured. Arming with these options over serial has not been tried |
| 6K full height 6:5 (4768×3968) 29.97p, a [custom mode](../experimental_fullheight_untested/README.md) | – | 3 clips, 14 to 19 s, logged by the SD card version with its `MODE=6K65`; the owner reports it working. **Do not arm this serial logger together with the serial full-height modes**: both use `0x11E5B6000` |
| Anything else | – | Not tested |

To log without a cable, use the SD card version: [latent-venus pull request 5](https://github.com/wlxz-v/latent-venus/pull/5). Its `MODE=6KOG` picks 29.97p or 23.98p by itself.

## What it writes

Armed with `--ibis-hz`, **one file** next to each `P1030001.MOV`, in `DCIM\103_PANA`: the `.JSONL`. It holds everything Gyroflow needs. The other two are written only if the first frame of the clip was not measured, or with `--raw-files`. Without `--ibis-hz` the one file is the `.GCSV`.

| File | Contents | Use |
|---|---|---|
| `.JSONL` | 500 Hz gyro, IBIS position (8 values per frame) and readout time per video frame | **Gyroflow (Omni) 1.3.0**, IBIS on or off. Loaded automatically, ahead of the GCSV |
| `.GCSV` | Gyro at 500 Hz | Any Gyroflow. Only for clips shot with **IBIS off**: with IBIS on it makes the picture shakier |
| `.IBS` | Raw IBIS log at the armed rate | Source data; decode with `ibis_log.py` |

**Camera status of the one-file output:** tested with the SD card version 1.7 (one 17 s clip). This serial version does the same with its own code, checked in the emulator only.

Gyroflow 1.6.3 (NiYien) rejects `.jsonl` files; for it, arm without `--ibis-hz` and shoot with IBIS off. A lens profile is still needed.

The GCSV's `note` line tells how the start was found: `t0=FRAME0` measured from the first recorded frame; `t0=ESTIMATE` no frame signal, a fixed delay was used; `t0=UNKNOWN` logging did not begin with the clip. Use auto-sync for the last two.

## Use

Needs Windows, Python 3 (developed with 3.13) and the camera in service mode on a serial port (see the repository's main README). From the repository root:

```powershell
# 4K UHD 23.98p
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 arm --ibis-hz 250 --fps 23.98 --frame 3840x2160 --crop 5952x3348 --readout-ms 20.3
# or 6K open gate 29.97p
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 arm --ibis-hz 250 --readout-ms 25
# or 6K open gate 23.98p
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 arm --ibis-hz 250 --fps 23.98 --readout-ms 25
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 status
python -X utf8 -m experimental_gyro_untested.gyro_logger --port COM4 disarm
```

- Arming takes a few minutes over the serial link and lasts until power-off.
- **Re-arm after changing the video mode.** Frame rate, frame size, sensor crop and readout time are fixed when arming.
- Without `--ibis-hz` only the GCSV is written. Then shoot with IBIS off.
- `--raw-files` also writes `.GCSV` and `.IBS` next to every `.JSONL`. `analysis/mode_timing_ibis.py` and `analysis/make_jsonl.py` need them.
- Electronic stabilization and Boost must be off: their image shifts are not logged.
- Clips can be shot back to back. They wait in memory (up to 8) and are written while the camera is not recording. All waiting clips share 247 s (gyro only) or 106 / 148 / 185 s with IBIS at 500 / 250 / 125 Hz.
- Before switching off, give it time to finish: `status` shows an empty `waiting` list.

## Results

Median frame-to-frame shake left after Gyroflow (Omni), sideways / up-down, in pixels at 480 px image width, camera files unedited, IBIS on:

| Clips | Original | Stabilized |
|---|---|---|
| 6K open gate 29.97p, 3 clips | 0.15-0.32 / 0.06-0.16 | 0.05-0.09 / 0.04-0.06 |
| 4K 23.98p, 6 clips | 0.10-0.52 / 0.13-0.66 | 0.05-0.22 / 0.02-0.25 |

## How it works

| Hook | Address | Rate | Job |
|---|---|---|---|
| Live | `0x11C43D3F0` | 500 Hz | Reads the stabilizer's live gyro and IBIS position with a timestamp; follows the recording flag and the clip number |
| Frame | `0x11EE2AEF0` | once per recorded frame | Timestamps the first frame. Its centre of capture is 17.5 ms earlier |
| Scheduler | `0x11CAABE30` | about 1 Hz | When nothing is recording, asks a camera worker task to write the oldest finished clip |

The first frame has to be measured because the delay after the recording flag varies: in 4K 23.98p it moves in half-frame steps (486, 507, 530 ms).
A recording that starts during a write stops the writer; that clip is written again later. The code is 3.5 KB at `0x11E5B6800`, sample memory `0x11E5C1000..0x11E676000`.

## Known limits

- One camera, one lens (18-40 mm at 18 mm), shutter 1/60-1/200 s. Not tested: other focal lengths, zooming during a clip, 50p/60p, C4K, APS-C, clips over about 45 s.
- A write that was interrupted halfway has only been rewritten in the emulator, not on the camera.
- Focal length, lens name and exposure are not in the files. They are in the MOV's own metadata.
- The IBIS timing in the JSONL is tuned to Gyroflow (Omni) 1.3.0. Another version may need a different value (`IBIS_LATE_US`).
- FW 0210 only. `arm` checks model, firmware and the original bytes at every hook, and refuses otherwise.

## To do: video modes not mapped yet

A mode is mapped once its start delay, readout time and sensor crop have been measured. Until then use the `.GCSV` with IBIS off: a `.JSONL` with guessed values will not line up. **This is a plan; only 6K open gate 23.98p has been tried so far.**

**Stock modes**

- [x] 6K open gate 23.98p: works, in sync by eye on two clips with the 29.97p readout time of 25 ms, logged by the SD pack in https://github.com/wlxz-v/latent-venus/pull/5
- [ ] 6K open gate 23.98p: measure the readout time instead of carrying it over from 29.97p
- [ ] 6K open gate 24.00p and 25p. Probably the same sensor readout as 29.97p
- [ ] 4K UHD 24p, 25p, 29.97p. Probably the same readout as 23.98p
- [ ] 4K UHD 47.95p, 50p, 59.94p (APS-C crop)
- [ ] C4K, all frame rates
- [ ] 3.3K 4:3 (APS-C)
- [ ] Full HD, including 100p and 119.88p

**Custom modes from this repository**

- [ ] 3K open gate, 2976×1984 and 2880×1920, 47.95p to 59.94p (`S7_3kog_2976`, `S6_3kog_2880`)
- [ ] 4K open gate 4:2:2, 50p and 59.94p (`X422_4K_OG_50p`, `X422_4K_5994p`). Squeezed picture: multiply the sensor width measured from vertical motion by 27/32
- [ ] 3K open gate 100p (`S12_3kog_100p`)
- [ ] CinemaScope and other wide modes (`S2` to `S5`, `S9`, `S10`), 2K open gate 120p (`S8_2kog_120p`)
- [ ] First, for all custom modes: resolve the shared memory at `0x11E5B6000`. The logger's bootstrap is there, and the custom modes write their HEVC tables to the same page. Do not load both until this is solved

**For each mode**

1. Arm without `--ibis-hz` (or use `MODE=GCSV` on the SD card) so that a `.GCSV` is written. Record two or three 30 s clips with IBIS and electronic stabilization off, 18 mm, fast shutter, a detailed still scene, and steady tilting (vertical) or panning (horizontal).
2. Run `analysis/mode_timing.py` for the start offset, the readout time and the sensor width.
3. Record a clip with IBIS on, using the new values, and check the sync in Gyroflow.
4. Add the values to the table of tested modes.

### 待办：尚未映射的视频模式

一个模式测得启动延迟、读出时间和传感器裁切后，才算完成映射。在此之前请关闭 IBIS 并使用 `.GCSV`：用猜测值生成的 `.JSONL` 无法对齐。**以下为计划，目前只试过 6K 全开门 23.98p。**

**原厂模式**

- [x] 6K 全开门 23.98p：可用，沿用 29.97p 的 25 ms 读出时间，两条片段目测同步，由 https://github.com/wlxz-v/latent-venus/pull/5 的 SD 自启包记录
- [ ] 6K 全开门 23.98p：实测读出时间，取代从 29.97p 沿用的数值
- [ ] 6K 全开门 24.00p 和 25p。传感器读出方式很可能与 29.97p 相同
- [ ] 4K UHD 24p、25p、29.97p。读出方式很可能与 23.98p 相同
- [ ] 4K UHD 47.95p、50p、59.94p（APS-C 裁切）
- [ ] C4K，全部帧率
- [ ] 3.3K 4:3（APS-C）
- [ ] 全高清，包括 100p 和 119.88p

**本仓库的自定义模式**

- [ ] 3K 全开门，2976×1984 与 2880×1920，47.95p 至 59.94p（`S7_3kog_2976`、`S6_3kog_2880`）
- [ ] 4K 全开门 4:2:2，50p 与 59.94p（`X422_4K_OG_50p`、`X422_4K_5994p`）。画面纵向压缩：由垂直运动测得的传感器宽度需乘以 27/32
- [ ] 3K 全开门 100p（`S12_3kog_100p`）
- [ ] CinemaScope 等宽幅模式（`S2` 至 `S5`、`S9`、`S10`），2K 全开门 120p（`S8_2kog_120p`）
- [ ] 所有自定义模式的前提：解决 `0x11E5B6000` 的内存共用问题。记录器的引导代码位于此处，自定义模式的 HEVC 表也写入同一页。解决之前请勿同时加载

**每个模式的步骤**

1. 不带 `--ibis-hz` 安装（SD 卡版用 `MODE=GCSV`），以便写出 `.GCSV`。关闭 IBIS 和电子防抖，18 mm、高速快门、细节丰富的静止场景，持续俯仰（垂直）或摇摄（水平），录制两到三条 30 秒片段。
2. 运行 `analysis/mode_timing.py`，得到启动偏移、读出时间和传感器宽度。
3. 使用新数值，开启 IBIS 录制一条片段，在 Gyroflow 中检查同步。
4. 将数值加入已测试模式的表格。

## Files

| Path | What |
|---|---|
| `gyro_logger.py` | The logger: camera code (source and assembled bytes), arm / status / disarm, and a PC reference of the exact output |
| `ibis_log.py` | `.IBS` decoder, also to CSV |
| `camera_probe.py`, `full_batch_probe.py`, `highrate_bis_probe.py` | Earlier probes; the logger uses their console access, hook addresses and bootstrap |
| `enc_event_probe.py` | Event probe; the logger uses parts of it |
| `optical_flow.py`, `analysis/` | Measurement scripts. Clips are read from the folder in `S9_CLIPS` (default `clips`). `analysis/mode_timing.py` measures start delay, readout and sensor area of a new video mode from an IBIS-off clip |
| `tests/` | Offline tests of the files above |

Current state and next steps: [HANDOFF_REMAINING_WORK.md](HANDOFF_REMAINING_WORK.md).

The research behind the logger (notes, recorded camera data, earlier probes and converters, and their tests) is not part of this folder. It is kept at [commit `e35216e`](https://github.com/yshui1/lumix-s9-mod/tree/e35216e/experimental_gyro_untested); code comments that name `ON_CAMERA_TEST_LOG.md` or `PHASE2_SD_LOGGER_RESEARCH.md` refer to files there.

## Tests

```powershell
python -X utf8 -m unittest discover -s experimental_gyro_untested/tests -t .
```

The logger tests run the real camera code in an ARM64 emulator with the firmware calls stubbed. They need `numpy`, `unicorn`, `keystone-engine` and `capstone`; without the ARM packages those tests are skipped or fail to import. The measurement scripts also need `opencv-python` and `ffmpeg`.
