# LUMIX DC-S9（FW 0210）机身内置蓝牙直连外置闪光灯 + 0ms ADI 自动 TTL + 静态画质完全体 V2.1

> **安全边界**：本方案 **100% 纯 RAM 运行**，不写入任何 Flash / eMMC / EEPROM（严禁触碰 `0x10F810000..0x10F9163FF`）；所有 D-Cache 同步仅使用经过实机验证的 `dc civac` / `dc cvac`（严禁使用 EL1 专属指令 `dc ivac`）。拔电池 ≥5 秒或运行 `--restore` 即可 100% 恢复原厂态。

---

## 1. 功能总览

针对 LUMIX DC-S9 取消机械热靴与机械快门的硬件特点，本 PR 贡献三套完全独立、零地址冲突、均已在 DC-S9（FW `0210` / `MC8259`）实机验证通过的纯 RAM 功能：

1. **机身内置蓝牙直连外置 BLE 闪光灯 + 原生实体快门同步**（`tools/bt_flash/hotpatch_live_bt.py` + `s9_bt_flash.c/.ld/.bin` + `hook_shutter_ble_flash.py`）
   - 无需手机、无需蓝牙遥控器、无需热靴引闪器，直接复用 S9 内置 Linux 蓝牙子系统（`/usr/pvc/bin/bt`，Android 7 Fluoride）直连外置 BLE LED 闪光灯（已实测影石 20W BLE 闪光灯，运行期通过 `--mac AA:BB:CC:DD:EE:FF` 动态注入目标灯 MAC，无需重新编译）；
   - 按下 S9 原生实体快门键自动触发闪光，实拍回放整帧均匀照亮、无电子快门果冻条纹/暗边、闪后零断连。
2. **0ms 零延迟 ADI（距离 + 曝光）自动 TTL 闪光**（`tools/bt_flash/hook_shutter_adi_ttl.py`）
   - 基于 S9 实机逆向锁定的**真静态三联曝光参数 `Tv/Av/Sv`**、**实时曝光归一化亮度 `Bv`** 与**镜头实时对焦马达位置 `p_cur`**，在 `0x11CBFF970` 以 `< 2 µs`、0 休眠、0 预闪、单次蓝牙指令完成 LED 脉冲全参数自动算光；
   - 支持在线实时调参：`--fec`（闪光曝光补偿 EV）、`--cal`（指数常数标定）、`--status`（遥测回读）、`--restore`（一键还原），内置 Unicorn ARM64 7 组全场景单元测试（`--test`）。
3. **静态拍照画质完全体 V2.1**（`data/still_master_leica_v2_1.json` + `tools/bt_flash/s9_still_patch.py`）
   - 81 个 P05/P06/P09 qword 纯 RAM 补丁：HighEdge-Only 零白边微锐 + 真 14-bit RAW + LTM 硬件 3D 微反差 + 高 ISO 暗部色彩恢复 + IM_JPEG 超精细 Q97 + 修复原厂双重 ZigZag 量化表水平/垂直不对称问题；
   - 与蓝牙直连和 0ms ADI TTL 零地址冲突，可完全共存。

---

## 2. 双核内存与蓝牙子系统逆向记录

### 2.1 RTOS ↔ Linux 双核物理地址映射
S9 RTOS 侧访问物理 DDR 满足线性偏移 `PA = RTOS_VA + 0x3_0000_0000`：

| 区域 | 物理地址 (PA) | RTOS VA | 用途与说明 |
| :--- | :--- | :--- | :--- |
| `slram0` 尾部共享邮箱 | `0x40169F100` | `0x10169F100` | `slram0` (`+4 MB`) 末尾未使用页，选作跨核 32 B 共享邮箱 |
| `slram1` | `0x4016A0000` | `0x1016A0000` | `+32.375 MB`，`/mnt/rfs2` SquashFS 只读根文件系统 |
| Linux 主内存 (160 MB) | `0x403700000..0x40D700000` | `0x103700000..0x10D700000` | 内核 `Image` @ `0x103880000`，`__log_buf` @ `0x1045BDB80` |
| RTOS Whitelisted Scratch | — | `0x11E5B4000..0x11E5B8000` | 快门同步/ADI TTL 跳板与遥测区 |

- 双核间 **非硬件一致性（Non-Coherent）**：
  - Linux 侧通过 `libpvc.so` 的 `pvc_mem_open` / `pvc_mmap`（底层 `/dev/exmem`，自带 `O_SYNC` 非缓存映射）直接映射 `PA 0x40169F000`；
  - RTOS 侧读写 `0x10169F100` 前后必须执行 `dc civac` + `dsb sy`（切勿使用 `dc ivac`）。

### 2.2 Linux `/usr/pvc/bin/bt` 热补丁机制
- `/usr/pvc/bin/bt` 为非 PIE ARM64 ELF（加载基址 `0x400000`），底层采用 Android 7 Fluoride（`libbluetoothdefault.so.0.0.0`），开机由 `nwa` 预拉起常驻。
- `hotpatch_live_bt.py` 通过 RTOS 侧 50 ms ARM64 扫描器自动在 `0x103700000..0x10D700000` 中定位：
  1. `.text/.rodata` 页基址：将 968 B `s9_bt_flash.bin` 写入未使用的工厂射频测试函数洞 **`BtRadioLaw_* (0x4027E0..0x402BA8)`**；
  2. `btgatt_client_callbacks_t (0x417B80)`：挂钩 `cb[2] open_cb (0x402AD4)`、`cb[3] close_cb (0x402B14)`、`cb[29] get_gatt_db_cb (0x402B38)`；
  3. `COW .got.plt (0x429000)` 与 `.bss (0x42B000)`：通过 **1-shot `printf@got.plt (+0x1F8)` 数据层钩子** 拉起后台线程 `s9_flash_thread`，触发一次即立刻还原原厂 `libc printf`（彻底规避 I-cache 失效）。
- **Android 7 Fluoride 关键实测结论**：
  - `BTA_GATTC_Open` 前必须先执行 `gattc_if->scan(1) → 1.5s → scan(0)`，否则 BTM 缓存无目标地址类型会导致连接超时；
  - `BTGATT_DB_CHARACTERISTIC == 3`（非 `2`），`btgatt_db_element_t` 步长 32 B，128-bit UUID 位于 `+0x02`（小端 `uuid[12..13]` 位于 `+0x0E`），`attribute_handle` 位于 `+0x18`。

### 2.3 跨核共享邮箱布局（`PA 0x40169F100 ↔ RTOS VA 0x10169F100`）

| 偏移 | 类型 | 字段 | 说明 |
| :--- | :--- | :--- | :--- |
| `+0x00` | `uint32` | `magic` | `0x5339464C` (`"S9FL"`) |
| `+0x04` | `uint32` | `state` | `1=wait_bt, 2=connecting, 3=discovering, 4=ready_armed, 5=flashing` |
| `+0x08` | `int32` | `conn_id` | 当前 BLE 连接 ID |
| `+0x0C` | `uint32` | `trigger_seq` | RTOS 侧 `+1` 触发一次闪光 |
| `+0x10` | `uint32` | `done_seq` | Linux 侧发出 `E2` 闪光帧后同步 |
| `+0x14` | `uint32` | `bright_pct` | 动态亮度百分比（`15..100`） |
| `+0x18` | `uint32` | `pulse_ms` | 脉冲脉宽（`60..2000 ms`，默认 `200 ms` 覆盖 25.4 ms 全画幅电子快门扫屏） |
| `+0x1C` | `uint32` | `heartbeat` | 高 16 位为 GATT 写句柄，低 16 位为心跳计数 |

---

## 3. 0ms ADI 自动 TTL 逆向寄存器与算光原理

### 3.1 实机验证的 P06 关键寄存器（`P06 BASE = 0x11C336000`）

| RTOS VA | 类型 | 单位 / 含义 | 实机验证备注 |
| :--- | :--- | :--- | :--- |
| `0x1162274B8` | `int16` | `Bv` (`1/256 EV`) | `ae_mon` 实时曝光归一化场景亮度（自动跟随测光模式，15%/30% 打闪呈严格物理线性） |
| `0x1162E5246` | `int16` | `Tv_still` (`1/256 EV`) | 真静态快门（如 `1/50s = 1451`、`1/80s = 1622`） |
| `0x1162E5250` | `int16` | `Av_still` (`1/256 EV`) | 真静态光圈（如 `f/2.2 = 597`、`f/4.5 = 1108`、`f/8.0 = 1536`） |
| `0x1162E529E` | `int16` | `Sv_still` (`1/256 EV`) | 真静态 ISO（`ISO 100 = 0`、`ISO 640 = 683`）；**注意 `0x1162E5274/76/78` 是实时取景 `Sv_lv/Av_lv/Tv_lv`，缩光圈时实时取景会自动提增益（如 `ISO 4000`），必须读取 `0x1162E529E`** |
| `0x1166FE630` | `uint32` | `p_cur`（对焦马达位置） | 越近越大、越远越小，服从薄透镜屈光度关系 `p_cur ≈ 2000 / D(米)`（35mm 镜头实测：`∞ → ~0`、`1.5m → 1335`、`1.0m → 2000`、`0.4m → 4942`、`0.3m → 6672`） |
| `0x1166FE7E4` | `uint16` | `p_near`（最近对焦极限） | 35mm 镜头实测 `6672` |
| `0x11CBFF970` | `BL` | 静态拍照任务入队点 | 原指令 `bl 0x11CC29700`；此处仅允许 0ms 零休眠操作（实测在拍照任务内调用 `dly_tsk` 休眠会触发看门狗软重启） |

### 3.2 LED 持续脉冲全参数 ADI 公式
与传统 1/2000s 氙气闪光灯不同，200ms LED 脉冲的传感器受光量直接与快门时间成正比，因此必须包含 `Tv_still`：

```text
exp_ev     = clamp((Tv_still - 1451) + Av_still - Sv_still + fec_bias, 0, 2560)
bright_pct = clamp(cal_k * 2^(exp_ev / 256) / clamp(p_cur, 100, 8000)^2, 15, 100)
```

- 默认 `cal_k = 140000`、`fec_bias = 0 (+0.00 EV)`；
- 环境光自适应衰减：当 `Bv >= Ev_still` 时功率 `>> 2`（1/4 柔和补光），当 `Bv >= Ev_still - 1 EV` 时功率 `>> 1`（1/2 平衡补光）；
- 蓝牙未连接（`state != 4`）时 100% 透明回退原厂快门。

### 3.3 实拍验证数据（与 `still_master_leica_v2_1.json` 共存）
- `1/80s f/4.5 ISO 640`（`6.49 MB` Q97 JPG）：Luma 均值 `131.9` / 中位数 `151.2`，锐度与反差优异；
- `1/80s f/4.0 ISO 640`（`6.67 MB` Q97 JPG）：Luma 均值 `145.3` / 中位数 `167.8`；
- `1/80s f/8.0 ISO 640`（`5.94 MB` Q97 JPG）：光圈缩小 2 档（`-2.0 EV`）后 ADI 自动提功率约 3 倍，Luma 均值稳托在 `93.8` / 中位数 `103.3`（高光零溢出）。

---

## 4. 快速上手（DC-S9 FW 0210，已进入串口调试模式）

```bash
# 1. 离线运行 0ms ADI TTL Unicorn ARM64 7 组单元测试（无需连接相机）
python tools/bt_flash/hook_shutter_adi_ttl.py --test

# 2. 热加载机身蓝牙直连模块（将 AA:BB:CC:DD:EE:FF 替换为你的 BLE 闪光灯 MAC）
python tools/bt_flash/hotpatch_live_bt.py --port COM4 --mac AA:BB:CC:DD:EE:FF
# -> 在相机菜单点一次「蓝牙 → 配对」或开关一次蓝牙，3~5 秒自动连灯

# 3. 装入 0ms ADI 自动 TTL 快门钩子（或改用 hook_shutter_ble_flash.py 固定功率版）
python tools/bt_flash/hook_shutter_adi_ttl.py --port COM4

# 4.（可选）同时叠加静态画质完全体 V2.1（零地址冲突；拔线后切一次照片风格生效）
python tools/bt_flash/s9_still_patch.py apply --port COM4 data/still_master_leica_v2_1.json

# 5. 在线调参 / 遥测 / 一键还原
python tools/bt_flash/hook_shutter_adi_ttl.py --port COM4 --fec +0.4
python tools/bt_flash/hook_shutter_adi_ttl.py --port COM4 --status
python tools/bt_flash/hook_shutter_adi_ttl.py --port COM4 --restore
python tools/bt_flash/s9_still_patch.py restore --port COM4 data/still_master_leica_v2_1.json
```

### 使用边界提示
- 纯 RAM 方案在拨动物理电源开关 OFF、拔电池或进入 Wi-Fi 重启 `/usr/pvc/bin/bt` 后会自动恢复原厂（0 变砖风险），需重新执行上述步骤；机身自动黑屏休眠不会断开蓝牙进程。
- 实拍 LED 闪光建议快门 `1/80s ~ 1/100s`（防手抖且 200ms 脉冲完整覆盖电子快门无条纹）。
