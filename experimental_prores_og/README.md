# Full-frame ProRes 422 open gate · DC-S9 FW 0210

Adds three **Rec Quality** entries at 59.94 Hz. Each records 10-bit ProRes 422 at 23.98p (24000/1001 fps). The offline builder produces a RAM patch. Installation requires a separate host adapter. The web activator is unchanged.

仅适用于 DC-S9 固件 0210。在 59.94 Hz 下新增三档全画幅 ProRes 422 开门录制规格，均为 10 位 23.98p。仅提供离线构建工具，安装需另配主机端适配器。

| Menu badge | Recorded pixels | Sample duration | Average file rate |
|---|---:|---:|---:|
| 6K | 5952 × 3968 | 7.01 s | 1388.7 Mbps |
| C4K | 4096 × 2736 | 7.51 s | 661.3 Mbps |
| UHD | 3840 × 2560 | 6.51 s | 581.0 Mbps |

C4K and UHD describe width. C4K is slightly taller than 3:2. Rates include audio and container overhead. The 6K sample averaged 173.6 MB/s.

Live view uses the camera’s separate format, resolution, profile and frame-rate fields for these modes in both display layouts. Firmware replay verified the drawing calls. LCD spacing still needs a camera check.

## Camera results before the live-view update

- All 504 frames decoded with continuous video timestamps and 48 kHz stereo PCM audio. See [clip measurements and hashes](capture-summary.json).
- Across nine comparisons with a stock 6K HEVC reference, horizontal and vertical scale differed by less than 0.07% after normalizing frame size. This measures framing only.
- Independent reads verified installation and exact restoration of all 6,864 scratch bytes and 38 firmware records.

Sustained recording, in-camera playback and stock recording after restore remain unverified.

## Build and test offline

Run from the repository root with Python 3.10+, Clang, `llvm-readobj` and `llvm-objcopy`. Tests require Unicorn 2.x.

```sh
python -B experimental_prores_og/open_gate.py
python -B experimental_prores_og/test_open_gate.py
```

Add `--out DIR` to the builder to save the RAM image and JSON manifest. To verify recordings with FFmpeg 6+ and FFprobe, supply one MOV with audio per size.

```sh
python -B experimental_prores_og/verify_clips.py 6K.MOV C4K.MOV UHD.MOV
```

## Host adapter

**Start from stock FW 0210 with exclusive access.** The patch uses shared scratch RAM at `0x11E5AC000`, changes shared size and rate checks and reduces the recording ring from 254 to 128 MiB. Do not combine it with other unlocks.

The adapter supplies `identity()` returning `("DC-S9", "0210")`, `quiescent()`, `read(address, size)`, `write(address, data)` and `sync(address, size)` for cache synchronization.

1. Select stock MOV, stop recording and close menus. Verify identity and idle state. Read all 6,864 scratch bytes twice. Require identical reads and save the original bytes as `before`.
2. Run `gate = FixedGate(before)` and `gate.apply(target)`. The image goes in first and the 12 menu pointers last. Verify the full image and 40 records before recording.
3. Return to stock MOV while idle, close menus and run `gate.apply(target, restore=True)`. Verify the original records and scratch bytes.

Stop on any mismatch or interrupted write. A power switch cycle can retain RAM changes. For a cold reset, wait for card activity to stop, power down, remove the battery for 5–10 seconds and verify stock state before reinstalling.
