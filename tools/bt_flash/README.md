# S9 Built-In Bluetooth Flash + 0ms ADI Auto-TTL + Still Quality V2.1 (`tools/bt_flash/`)

100% RAM-only tools for Panasonic LUMIX DC-S9 (FW `0210` / `MC8259`). Zero Flash/eMMC/EEPROM writes.

## Files
- `s9_bt_flash.c` / `s9_bt_flash.ld` / `s9_bt_flash.bin` — 968 B ARM64 BLE GATT client resident in unused `BtRadioLaw_*` cave (`0x4027E0..0x402BA8`) inside `/usr/pvc/bin/bt`.
- `hotpatch_live_bt.py` — Live Linux RAM hotpatcher (`--port COM4 --mac AA:BB:CC:DD:EE:FF`). Dynamically patches your target BLE flash MAC at load time.
- `hook_shutter_adi_ttl.py` — 400 B 0ms zero-lag ADI auto-TTL shutter hook (`Tv_still + Av_still - Sv_still + p_cur + Bv`) with built-in Unicorn ARM64 unit tests (`--test`), live `--fec` / `--cal` / `--status` / `--restore`.
- `hook_shutter_ble_flash.py` — Minimal 56 B fixed-power shutter sync hook (`--restore`).
- `test_bt_mailbox.py` — Shared DDR mailbox (`0x10169F100`) monitor & test-fire utility (`--inval --fire`).
- `s9_still_patch.py` — Standalone RAM applier/restorer for `data/still_master_leica_v2_1.json` (81 qwords, Q97 symmetrical JPG + 14-bit RAW + LTM micro-contrast).

Full technical documentation & register tables: [`docs/31_机身内置蓝牙直连闪光灯_0ms_ADI_TTL与静态画质V2.1.md`](../../docs/31_机身内置蓝牙直连闪光灯_0ms_ADI_TTL与静态画质V2.1.md).
