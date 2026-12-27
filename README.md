# lumix-s9-mod — Panasonic LUMIX DC-S9（FW 0210）实测模块归档与双语激活套件

**在线激活器（纯前端、免安装、免 Python）**：<https://wlxz-v.github.io/lumix-s9-mod/>

适用机型：**Panasonic LUMIX DC-S9 / MC8259，固件严格锁定 0210（V2.10）**。所有激活都在运行期修改易失性 RAM 的代码/数据表/暂存区，`100% RAM-only`，不写 Flash、eMMC、EEPROM；关机取下电池 5–10 秒重新装上即可回到原厂。仓库不附带厂商固件二进制。

> **English** — LUMIX DC-S9 (FW 0210) verified-module archive and bilingual activator. Open the GitHub Pages link above in Chrome or Edge, click **ENGLISH** in the header to switch the whole page to English (中文 to switch back). Everything is RAM-only and reverts by pulling the battery for 5–10 seconds. Modules are grouped into **Feature activation** (ProRes menu, 0% NR/sharpness, still-image tuning, Bluetooth flash trigger) and **Video formats** (3K Open Gate, CinemaScope, HFR, H.264 4:2:2 and helper layers).

**实验模块 / Experimental** · [全画幅 ProRes 422 开门模式 / Full-frame ProRes 422 open gate](experimental_prores_og/README.md) · 离线构建工具，未接入激活器 / Offline builder only.

## 当前状态（v1.8.0 · 网页载荷 schema 11）

- **已过实拍归档**共 **24 个独立目录**：`已过实拍/<模块>/`，每个目录含原始提交的 JSON/Python/二进制数据、实拍/溯源记录与统一格式 `README.md`。
- **双语网页激活器**共收录 **25 个可执行条目**：**功能激活 11** + **视频制式 14**。`已过实拍/bt_flash/` 是唯一多规格目录：两种静态热补丁（ADI TTL、BLE 固定功率）进入可执行列表；第三种 `bt_gatt` 依赖现场动态抓取 BLE GATT，不生成静态写入计划，按目录内 README 操作。
- 中文/英文切换覆盖首页标题、分组、每个模块名称与描述、按钮、提示和日志；选择写入 `localStorage`，重载后保持。
- 网页、`S9_INJECT.bat`、`tools/archive_cli.py` **读取同一份生成的 `dist/web/payload.js`**，写入计划逐条一致。
- 网页载荷由 `tools/webgen/_emit_payload.py` 从 `已过实拍/*/*.json` 自动生成：原始归档 JSON 保持原样，不手改载荷地址或字值。

### 功能激活 / Feature activation（11 条）

| ID | 条目 | 作者 | 写入条数 | 说明 |
|---|---|---|---:|---|
| `prores_menu_ram` | ProRes 42 档 422/HQ + All-Intra 43 档原生菜单 | @Roadless | 307 | 表/代码 → 门槛 → 指针；保留原厂 MP4 Lite |
| `prores_bank7_4k` | P09 Bank-7 环缓冲补丁 | @Roadless | 1 | 4K ProRes 与低速卡的大缓冲录制 |
| `S1_nr0_full` | 真 0% NR & 0% 锐化全链路 v2 | @Roadless | 28 | 11 个 ISP 阶段；武装后切一次 Photo Style 触发重载 |
| `S14_raw14bit_photo` | 真 14-bit RAW 静态读出（sensor mode 数据表路径） | @blink1xxxx1 | 4 | **已实测确认，无需标注「效果自观」** |
| `still_sharp_heo` | HighEdge-Only 零白边微锐 | @blink1xxxx1 | 8 | **效果自观** |
| `still_ltm_micro` | LTM 硬件 3D 微反差 | @blink1xxxx1 | 6 | **效果自观** |
| `still_chroma_rec` | 高 ISO 暗部色彩恢复 | @blink1xxxx1 | 2 | **效果自观** |
| `still_jpeg_q97` | IM_JPEG 超精细 Q97 | @blink1xxxx1 | 3 | **效果自观** |
| `still_jpeg_dezz` | JPEG ZigZag 量化表修复 | @blink1xxxx1 | 58 | **效果自观** |
| `bt_flash_adi_ttl` | 蓝牙闪光灯 · ADI TTL 自动测距/曝光（0 ms） | @blink1xxxx1 | 63 | **效果自观**；作者自述已完成实拍，本仓无独立实测证据 |
| `bt_flash_ble_fixed` | 蓝牙闪光灯 · 固定功率快门同步 | @blink1xxxx1 | 8 | **效果自观**；作者自述已完成实拍，本仓无独立实测证据 |

静态画质作者原提交为 32 位半字 edit：单半字 qword 用 4 字节 `ed`，两半都覆盖才用 8 字节 `eq`；网页/CLI 已按此生成。

### 视频制式 / Video formats（14 条）

| 分类 | ID | 能力 |
|---|---|---|
| 3K Open Gate | `S6_3kog_2880` | 2880×1920 @ 48/50/60p，2×2 Binning 12-bit，黄金安全档 |
| 3K Open Gate | `S7_3kog_2976` | 2976×1984 @ 48/50/60p，核心全幅 3:2 |
| 3K Open Gate | `S12_3kog_100p` | 2880×1920 @ 100p，553 MP/s 甜点 |
| Open Gate LV 层 | `S6_3kog_2880_lv_3to2` | 配合 S6 的 3:2 实时取景比例补丁层（依赖层，不是独立新档） |
| HFR 辅助层 | `3k169_120p` | 3K 16:9 2880×1600 @ 119.88p 实验/辅助层，按归档说明使用 |
| 2K Open Gate | `S8_2kog_120p` | 1920×1280 @ 100/119.88p，3×3 Binning 11-bit |
| 3K CinemaScope | `S9_3k_cs_120p` | 2880×1152 @ 100/119.88p |
| 3K UltraScope | `S10_3k_us_120p` | 2880×960 @ 100/119.88p |
| 6K CinemaScope | `S2_cs6k_25p` | 5952×2512 @ 24/25/30p |
| 4K/C4K CinemaScope | `S3_cs4k_25p` | 3840×1600 / 4096×1728 @ 24/25/30p |
| 4K/C4K CinemaScope HFR | `S4_cs4k_240` | 48/50/60p |
| 4K/C4K XPan 满宽 8:3 | `S5_cs4k_83` | 4096×1536 @ 48/50/60p |
| H.264 10-bit 4:2:2 | `X422_4K_OG_50p` | 4K Open Gate 变形宽银幕 50p |
| H.264 10-bit 4:2:2 | `X422_4K_5994p` | 4K Open Gate 变形宽银幕 59.94p |

视频档位一次只装一档；切换前先恢复原厂或断电取电池。`S6_3kog_2880_lv_3to2` 与 `3k169_120p` 为归档中的实验/辅助层，按各自目录 README 与真机记录使用，不与已验证的独立成片档混为一谈。完整真机数据、失败边界和逐档来源见 `data/verified_modes_manifest.json`、`docs/`、`evidence/` 与各模块目录 `README.md`。

## 快速开始

### 1. 网页激活器（推荐）

- 在线：打开 <https://wlxz-v.github.io/lumix-s9-mod/>，Chrome / Edge / 安卓 Chrome。
- 离线 Windows：双击 `启动网页激活器.bat`；macOS：`启动网页激活器.command`；Linux：`启动网页激活器-linux.sh`；安卓 Termux：`sh 启动网页激活器.sh`。
- 页面右上角 **ENGLISH ⇄ 中文** 一键切整页。步骤：WebUSB 探测/开串口（安卓走 CDC-ACM）→ WebSerial 连接 → 在「功能激活」或「视频制式」中展开写入计划预览 → 安装 → 自动整段回读校验。
- 必须经 `http(s)://` 或 `localhost` 打开，`file://` 下浏览器禁用 WebUSB/WebSerial。

### 2. 批处理激活器

双击根目录 `S9_INJECT.bat`：菜单中文/English 可切，列出两类模块，输入 ID 后先 `--dry-run` 展示全部写入行，再确认直连相机下发并回读。

### 3. 统一 CLI（网页与批处理共用载荷）

```bash
python -X utf8 tools/archive_cli.py list            # 两类全部模块；加 --en 英文
python -X utf8 tools/archive_cli.py list --en
python -X utf8 tools/archive_cli.py plan S6_3kog_2880
python -X utf8 tools/archive_cli.py install S6_3kog_2880 --port COM3 --dry-run
python -X utf8 tools/archive_cli.py install S14_raw14bit_photo --port COM3
python -X utf8 tools/archive_cli.py install still_sharp_heo --port COM3 --dry-run
```

不带 `--port` 时自动选第一个串口；写入前校验相机 `DC-S9` + `0210`，逐条检查 EEPROM 禁区/可写窗口/对齐，完成后整段回读。`--no-verify` 仅用于排障。`bt_flash_gatt` 没有静态计划，CLI 会提示改用 `已过实拍/bt_flash/README.md` 的现场流程。

### 4. 构建与自检

```bash
python -X utf8 tools/webgen/_emit_payload.py   # 已过实拍 JSON → dist/web/payload.js（schema 11）
python -X utf8 tools/webgen/_sync_inline.py    # 重建 index.html 与 dist/s9_web_bundle.zip
node tools/webgen/test_payload.js              # 25 模块、1601 条写入计划逐条校验、自观标注/14bit 例外
node tools/webgen/test_browser.js              # 需本地 8741 服务 + CDP 9333 的 Edge/Chrome，中英切换与 25 模块烟测
python -X utf8 tools/s9direct.py selftest      # 旧直连工具离线自检（保留）
```

离线核心测试已通过：schema 11 / v1.8.0，功能 11 + 视频 14，合计 **1601 条写操作**，首行/尾行、顺序、半字 `ed` 与全字 `eq`、窗口校验全部通过；无头 Edge 实际渲染确认中文/英文整页切换、25 个模块与安装按钮/计划表存在。

## 目录导航

```text
lumix-s9-mod/
├── README.md / CHANGELOG.md / LICENSE / THIRD_PARTY_NOTICES.md
├── 启动网页激活器.bat / .command / -linux.sh / .sh   # 网页激活器各平台启动器（双语提示）
├── S9_INJECT.bat                                    # 双语菜单批处理激活器（调用 archive_cli.py）
├── 已过实拍/                  # ★ 24 个实测/归档模块目录（原始文件保持原样；模板 prores_menu_ram/）
│   ├── prores_menu_ram/ … S14_raw14bit_photo/ still_*/ bt_flash/ …
│   └── README.md              # 归档索引与模块列表
├── 实时取景模式/              # LV 登记表、核心库、fixtures 与测试
├── 开发者提交/                # 原始提交材料与溯源
├── docs/                      # 技术文档、接线/操作指南、导出表
├── data/                      # verified_modes_manifest.json（v1.8.0）、patch_inventory.json 等
├── evidence/                  # 真机验收记录与截图
├── firmware/                  # 自备 FW 0210 分区镜像说明（镜像不入库）
├── dist/web/                  # 纯前端产物：index.html + payload.js + 分片源 + README
├── dist/s9_web_bundle.zip     # 离线网页包
├── android/                   # Android WebView 壳工程、assets 与 release APK
├── tools/
│   ├── archive_cli.py         # ★ 统一模块激活 CLI（schema 11）
│   ├── webgen/                # _emit_payload.py、_sync_inline.py、test_payload.js、test_browser.js
│   ├── mlmood.py s9direct.py mls9txt.py mlmode_s9.py mlnr0_v2.py mlprores.py …  # 研究/直连工具
│   ├── analysis/              # 量化验收（NR / FOV / Affine / HFR / 文档同步）
│   └── _archive/              # 历史补丁、探针与一次性脚本（禁重跑的部分仅留档）
├── archive/                   # 旧版工具/备份/过期包/wip（见 archive/README.md）
├── experimental_422_untested/ # 未实测实验分支（保留原位，高风险）
├── experimental_usb_liveview_untested/ # USB 实时取景 1440×1080 SD 自启包（真机经 USB 实测 1440×960、30 fps）
├── experimental_gyro_untested/ # 机内陀螺仪 + IBIS 记录器（Gyroflow 用；RAM-only，已真机验证 6K 全开门 29.97p / 23.98p、6K 全高 6:5 29.97p、4K 23.98p）
├── experimental_fullheight_untested/ # 全高 4:3 / 6:5 实验档（真机已录制 6K 全高 4:3 23.98p、6:5 23.98p / 29.97p 与缩放 4K 6:5 29.97p；47.95p 失败）
└── experimental_hfr_120p_untested/
```

## 安全与操作纪律

1. **严格 DC-S9 + FW 0210**：CLI/网页连接后校验机型和固件；离线仍对每条目标做 EEPROM 禁区、可写窗口、对齐与位宽检查。
2. **一次一档**：切换视频制式前恢复原厂或彻底断电取电池 5 秒；仅关电源或插拔 SD 不保证清 RAM。
3. **触发重载**：`S1_nr0_full` 安装后切一次 Photo Style；ProRes 菜单安装后切一次录制格式或 PAL/NTSC；S2–S12 按归档 README 切一次机内菜单/画质迫使 LUT 与裁切矩阵重算。
4. **仍按原厂规则选编码**：S2–S12 选择归档指定的 10-bit HEVC 4:2:0 质量档；选错编码/质量条目的异常按各模块 README 处理。
5. **异常恢复**：关机 → 取电池等 5–10 秒 → 装回开机。RAM-only 补丁随之消失。
6. **证据分级**：`verified_pass_stages` 记录本仓真机验收；蓝牙闪光灯与部分作者提交条目按 `author_claimed_archived_stages` 保留“作者自述已完成、效果自观”的标注，不冒充本仓独立复验。`S14_raw14bit_photo` 已实测确认，不标「效果自观」。
7. **实验分支**：`experimental_422_untested/`、`experimental_fullheight_untested/` 与 `experimental_hfr_120p_untested/` 里未实测的档位不进入激活器列表；不要将其混同于 `已过实拍`。

## 变更记录

本轮 v1.8.0：网页/批处理/CLI 统一 schema 11 双语激活器；已过实拍按功能激活与视频制式两类呈现；新增英语整页切换；补齐 25 模块写入计划与浏览器/载荷测试。历史变更见 [CHANGELOG.md](CHANGELOG.md)。
