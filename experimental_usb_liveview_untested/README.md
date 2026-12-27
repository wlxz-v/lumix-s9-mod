# USB live view 1440 × 1080

**Camera result, 23 Dec 2026 (one DC-S9, USB to a PC):** "High" gave 1440 × 960 JPEGs at 30.0 fps for 5 s (150 frames, mean 377 KB). Medium stayed 960 × 640. Not tested: phone apps, long sessions, recording during live view, whether the extra pixels resolve more detail (the test scene was out of focus).

DC-S9, firmware 0210, with the State 8 base installed. Copy `sd_root/S9AUTO.BIN` to the root of the SD card.

- **What it does:** changes two values in the firmware's live view size table (`0x11C9C5510`), so that size code 6, 1280 × 960, gives 1440 × 1080. RAM only.
- **Why:** over USB the camera accepts only the three sizes it lists. A request for 1440 × 1080 (`0x9415`) was refused with `0x201D`.
- **In the app:** it still asks for "High" and the camera still reports 1280 × 960, so a calculated label such as 856p is wrong.
- **Result file:** each start writes `S9LV.TXT` on the card. `RESULT 0` means the values were changed.
- **Not combined:** it replaces the `S9AUTO.BIN` of any other pack, so gyro logging and 6:5 do not load with it.
- **Remove:** delete `S9AUTO.BIN` from the card, then take the battery out for 30 seconds.

`python build_pack.py --check` compares the file with the source. `python test_pack.py <latent-venus folder>` runs the boot chain in an emulator (needs `unicorn` and the images in `firmware/`).
