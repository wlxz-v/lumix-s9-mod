# 6:5 + gyro + 1440 × 1080 USB live view

**Camera result, 23 Dec 2026, USB to a PC:** the camera started with this pack; "High" gave 1440 × 960 at 30 fps for 5 s (151 frames, mean 378 KB), Medium 960 × 640. No clip has been recorded with this combination yet.

DC-S9, firmware 0210, with the State 8 base. Copy the three files in `sd_root/` to the root of the SD card.

- **Contents:** `gyro_ibis_logger` 1.7 with `MODE=6K65`, plus the live view change from the folder above. `S9AUTO.BIN` is unchanged; `S9GYRO.DAT` has one extra 16-byte record.
- **Tested separately on a camera (23 Dec 2026):** the 1.7 pack with `6K65` at 29.97p, and the live view change. The combination has passed the emulator tests; on the camera only live view was measured.
- **Framing (seen by the owner on the camera):** the USB picture is the 6:5 view stretched to 3:2. Its full width is the recorded area; nothing needs cropping. To get the right shape, scale the width by 0.80 (1440 → about 1153 px at 960 rows). With an anamorphic lens, multiply the lens's desqueeze factor by 0.80.
- **No own check:** unlike the live-view-only pack, the loader does not check the two live view words before writing them. It does check six other firmware words. `S9GYRO.TXT` does not mention live view.
- **`MODE=CHECK`** leaves live view unchanged.
- **Undo:** copy the original `S9GYRO.DAT` back, then take the battery out for 30 seconds.

`python build_combined.py <latent-venus folder> --check` compares the files with their source. `python test_combined.py <latent-venus folder>` runs the logger's test suite and the live view checks (needs `unicorn`, `capstone` and `firmware/`).
