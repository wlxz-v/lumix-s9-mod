# tools/ — 运行工具与量化分析工具说明

## 一、主控与核心模块（100% RAM-only）

| 文件 | 对应课题 | 用途 |
|---|---|---|
| [`mlmood.py`](mlmood.py) | **总控入口** | 仅收录 2026-12-07/08 真机实测 **PASS 的 13 档功能**（S0b / S1 / S2-S7 / S8-S12）+ **1 档待实拍**（S13_2kog_60p），提供 `preflight / list / install / status / restore / restore-all`，默认对 `S2–S7` 附加 `--no-lv` 安全开关 |
| [`mlunlock_s9.py`](mlunlock_s9.py) | **S0b** | 机内原生 RTOS 菜单解锁：42 档 ProRes 422/HQ + 43 档 200–800M All-Intra + 4K Bank-7 补丁 |
| [`mlnr0_v2.py`](mlnr0_v2.py) | **S1** | 真 0% NR & 0% 锐化全链路 v2（28 条 4B 指令 / 11 个 ISP 阶段，修复 `ALPHASEL=1`） |
| [`mlmode_s9.py`](mlmode_s9.py) | **S2–S7** | 全画幅自定义录制模式引擎：6K CS (`cs6k_25p`)、4K CS (`cs4k_25p` / `cs4k_240`)、4K XPan (`cs4k_83`)、3K Open Gate (`3kog_2880` / `3kog_2976`) |
| [`fw_locate.py`](fw_locate.py) | 公共库 | 统一自动定位自备的 P05 / P06 / P09 固件镜像（支持环境变量、`firmware/` 与同级 `../magiclumix/20_固件数据_FIRMWARE/`） |
| [`mlprores.py`](mlprores.py) | 底层传输 | 串口控制台传输封装（`_open_console` / `_dq_bytes` / `_eq_bytes`）与原版 ProRes 派发器 |
| [`mlconsole.py`](mlconsole.py) | 底层串口 | Windows Win32 串口终端（HJ Shell, 115200 8N1） |
| [`mlservice.py`](mlservice.py) / [`mlusb.py`](mlusb.py) | 服务模式 | 冷机服务模式 USB (`04DA:2370`) 写 RAM `9340=1` 开启临时串口 |
| [`usb_mode.py`](usb_mode.py) | USB 模式 | 查看相机当前 USB 身份（`04DA:2382` PTP / `FFFE` 串口 / `2370` 服务模式）；从串口把 `9340` 归零，恢复 LUMIX Flow / OmniCineControl 等 USB 遥控。Show the USB identity; leave serial mode so remote-control apps can connect |
| [`s9direct.py`](s9direct.py) | **稳定路径入口** | 串口直连注入：`list` / `selftest` / `install --pack {gates,menu,nr0,daily} --dry-run` / `mode <key>` / `status` / `restore --feature all`。逐条等回显下发，发完整段回读比对；不落 SD 卡、不依赖 `script` 解释器。web 端第 2/3 步走同一条通路 |
| [`mls9txt.py`](mls9txt.py) | 构建器 | 把补丁编译成 shell 命令序列（`build_s0b` / `build_menu` / `build_s1` / `build_mode`），被 `s9direct.py` 与网页载荷共用，补丁字只有一份来源。`build --preset daily|menu|base --mode <key> --all` / `build --merge k1,k2`（多档合并：按地址去重、后档覆盖前档，输出 `S9_MERGE_<N>MODE_<hash>.TXT` 并打印同址冲突明细）/ `build --lowfps`（低帧 3 档）/ `build --x422`（4:2:2 十档，另出互斥合并 `S9AUTO_X422.TXT`）/ `verify` / `list`；产物写到归档目录 `archive/sd_activation/dist_txt_card/`。三套引擎（`mlmode_s9` / `mlmode_s9_lowfps_exp` / `experimental_hfr_120p_untested/tools/mlmode_s9_hfr_exp.py`）按 mode 归属自动选引擎编译 |
| [`mlbin.py`](mlbin.py) | 容器库 | S9C1 载荷容器格式编码/解码（**已证伪，保留作历史参考**：相机 `script` 是行导向文本解释器，不认二进制容器） |
| [`archive_cli.py`](archive_cli.py) | **v1.8.0 统一模块入口** | 读取 `dist/web/payload.js`（schema 11）的 25 个已过实拍模块（功能激活 11 + 视频制式 14）：`list [--en]` / `plan <id>` / `install <id> [--port COM3] [--dry-run] [--no-verify] [--en]`；离线 EEPROM/窗口/对齐校验，串口身份校验 + 回读；`S9_INJECT.bat` 调用本 CLI；`bt_flash_gatt` 动态计划不在此列 |
| [`webgen/_emit_payload.py`](webgen/_emit_payload.py) | **网页载荷** | 从 `已过实拍/*/*.json` 生成 schema 11 双语 JSON（deflate-raw + base64，功能/视频两类，含自观标注与 14bit 例外），构建期逐模块校验；产物 `dist/web/payload.js`；配合 `_sync_inline.py`、`test_payload.js`、`test_browser.js` |
| ~~`mls9c1.py`~~ | 旧方案（已归档） | S9C1 二进制载荷编译器，被真机证伪，移至 `archive/sd_activation/` |

## 二、量化验收分析工具（`analysis/`）

| 文件 | 用途 | 依赖 |
|---|---|---|
| [`analysis/nr_compare.py`](analysis/nr_compare.py) | 时间域噪声 + Laplacian 锐度批量对比 | `numpy`, `Pillow`, `scipy`, `ffmpeg` |
| [`analysis/nr_floor.py`](analysis/nr_floor.py) | 分位数静态噪声底（p5..p90，对画面运动免疫） | `numpy`, `Pillow`, `ffmpeg` |
| [`analysis/scene_pair.py`](analysis/scene_pair.py) | 同场景取景 RMS 差异配对检查 | `numpy`, `Pillow`, `ffmpeg` |
| [`analysis/mlfov_check.py`](analysis/mlfov_check.py) | 多尺度模板匹配 (`TM_CCOEFF_NORMED`) 视场倍率 `k` 与中心偏移校验 | `opencv-python`, `numpy`, `Pillow`, `ffmpeg` |
| [`analysis/mlfov_aspect.py`](analysis/mlfov_aspect.py) | 各向异性横向/纵向视场倍率 `sx / sy` 检测 | `opencv-python`, `numpy` |
| [`analysis/mlaffine.py`](analysis/mlaffine.py) | SIFT + RANSAC 仿射几何矩阵与方形像素比例 `sx/sy` 校验 | `opencv-python`, `numpy` |

### v1.1.0 新增

| 文件 | 用途 | 依赖 |
|---|---|---|
| [`analysis/hfr_verify.py`](analysis/hfr_verify.py) | Track E 成片一键验收：ffprobe 台账 + CLAHE-SIFT 配对互比 `k=sx/sy` + 100 帧唯一性 + 接触印相，落盘 `.json/.md/.jpg` | `opencv-python`, `numpy`, `ffmpeg` |
| [`analysis/doc_sync_v110.py`](analysis/doc_sync_v110.py) | 文档 v1.1.0 同步器（幂等；读 manifest / patch_inventory / hfr_verify.json 生成章节） | 标准库 |

### v1.2.1 新增

| 文件 | 用途 | 依赖 |
|---|---|---|
| [`analysis/doc_chroma_v121.py`](analysis/doc_chroma_v121.py) | 色度采样硬约束幂等注入器：README / docs/03 / docs/04 / manifest `chroma_sampling_policy` | 标准库 |

### v1.3.0 新增（试验分支）

| 文件 | 用途 | 状态 |
|---|---|---|
| [`mlmode_s9_422_exp.py`](mlmode_s9_422_exp.py) | H.264 10-bit 4:2:2 试验引擎（10 个 `x422_*` 档，复用已验证前 5 层，剥离 HEVC TILE） | ⚠ 探索版 · 未实测，需 `--force` 才能真机安装 |
| [`mlmode_s9_fullheight_exp.py`](mlmode_s9_fullheight_exp.py) | 6K Open Gate 全高降宽实验档（`cs6k_full_43` 5280×3968 / `cs6k_full_65` 4768×3968 / `cs4k_full_65` 3840×3200） | ⚠ 实验 · 真机已录制 6K 全高 4:3 23.98p、6:5 23.98p / 29.97p 与缩放 4K 6:5 29.97p；47.95p 失败（勿装）；默认 Live View OFF，需 `--force`；见 [`experimental_fullheight_untested/README.md`](../experimental_fullheight_untested/README.md) |
| [`s9stock.py`](s9stock.py) | 现场自检 | 全库补丁地址并成 union 表逐条读回比对：`scan` 报漂移、`fix --yes` 写回并复验，`[CLEAN]` 才允许装机。FW 区必须 0 漂移；4KiB scratch 区内 0xFFFFFFFF 视为擦除基线，固件开机自用位漂移属正常 |
| [`audit_timing.py`](audit_timing.py) | 时序审计 | 装 100p/120p 前静态复核 T1–T6：LUT 五槽同 drv、时序行 (drv,fps×100,ptr) 与菜单一致（120p 绝不能写 10000）、pxclk×1000/(hmax×vmax) 与目标帧率差 ≤0.15、vmax/ws5 必须偶数、drv=0x09 全高 vmax≥2068、时序块 16B 对齐 |
| [`gen_experiment_log.py`](gen_experiment_log.py) | 文档生成 | 从 `data/verified_modes_manifest.json` 生成 `docs/23_实验记录_成功·失败·挂起.md`（成功 / 失败 / 挂起三段 + 二次开发硬约束）。改了 manifest 必须重跑 |
| [`_422_tables.py`](_422_tables.py) | **自动生成，勿手改**：由 `_gen_422_tables.py` 从 P06 固件 dump 派生 6 个菜单槽 run（UHD25 8 / UHD50 12 / C4K25 3 / C4K50 12 / FHD100 12 / FHD120 4 = 51 条唯一 DESC）、51 条库存几何快照、DESC→subA 缓冲表映射、4 个 subA 池上界 | 生成物 |
| [`_archive/patches/`](_archive/patches/) | 归档：33 个开发期 patch/probe 脚本（`_probe_*` / `_recover_422*` / `_gen_422_tables_v2/v3`）。**禁止重跑**——其作用已进正式工具，重跑会在已修文件上二次 patch。详见该目录 README | 历史留档 |
| [`_gen_422_tables.py`](_gen_422_tables.py) | 上述表的生成器（读 P06 二进制）。重生成必须 `PYTHONIOENCODING=utf-8 python tools/_gen_422_tables.py > tools/_422_tables.py`，否则非 UTF-8 | 取证工具 |
| [`audit_422.py`](audit_422.py) | 4:2:2 离线审计 **A1–A9**：build/compile、HEVC 区净空、可写区间+EEPROM 禁区、DESC 切片自洽、16 对齐与传感器窗、像素率包络（497.0 MP/s）、同址冲突、**A8 兄弟覆盖率**（整槽必须全改，命中率 100%）、**A9 缓冲容量**（每条 DESC 按自己几何算帧字节 vs 其 subA 池上界） | 离线门（`AUDIT PASS 10 档 / 1 警告`） |

- `mls9emmcd.py` — eMMC 持久化载荷生成器（实验性）：stub/glue 自研，install-2..5 FNV 链重算；`build` 出 dist/emmc/，`selftest` 4 段含 unicorn 端到端仿真。见 docs/10。

- `mls9keep.py` — S9 长效保持：生成 `A:\S9KEEP.DAT` 快照 + boot 阶段回放载荷，承载在 `mls9emmcd` 的 7 步 eMMC 链上。`build` / `verify` / `selftest`（7 段）。G5 闭环：`p1` 探针链 / `p2` 真链+快照 / `g5` 六条可逆性判定 / `sectors` 七个回滚扇区 / `backup` ARM64 备份桩计划 / `stage` 平铺到 U 盘。见 docs/14、docs/15。
| `mls9upd.py` | 官方 .UPD 准备与核验（只读）：`fetch` 官网取包路径与两个坑 / `verify` magic·机型·BCD·大小·指纹 / `inspect` 列出 updater 会写哪些分区，G5 闭环前置 |

---

## 2026-12-15 归置说明

- `tools/` 根目录只保留正式工具、活跃生成器与本 README；`__pycache__` 已清理。
- 活跃生成器/同步器白名单（位于根目录，**不可移动或改名**，被 `已过实拍/` 归档脚本或正式引擎引用）：
  - [`_422_tables.py`](_422_tables.py) — 自动生成的 4:2:2 表，被 `mlmode_s9_422_exp.py` import。
  - [`_gen_422_tables.py`](_gen_422_tables.py) — `_422_tables.py` 的生成器。
  - [`_gen_bt_flash.py`](_gen_bt_flash.py) — 生成/校验 `已过实拍/bt_flash/` 的 JSON 与 bin。
  - [`_gen_still_stages.py`](_gen_still_stages.py) — 生成 `已过实拍/still_*` 六个静态模块。
  - [`_sync_still_manifest.py`](_sync_still_manifest.py) — 把 `已过实拍/still_*` 同步进 `data/verified_modes_manifest.json`。
- 116 个一次性探针 / 补丁 / 分析脚本已归拢到 [`_archive/oneoff_2026-12/`](_archive/oneoff_2026-12/)（参见该目录 README）。
- 根目录的 4 个前端烟测脚本（`_dom_smoke2.js` / `_dqread_test.js` / `_pack_order_test.js` / `_rx_race_test.js`）已移到 [`_archive/js_smoke/`](_archive/js_smoke/)，在仓库根用 `node tools/_archive/js_smoke/_dom_smoke2.js` 仍可运行（内部读取路径已同步为 `dist/web/`）。
- 原 `tools/webgen/_patch_cl.py`、`_dbg.json` 移到 [`_archive/webgen_dev/`](_archive/webgen_dev/)；`webgen/` 仅保留 `_emit_payload.py` 与 `_sync_inline.py`，产物目录改为 `dist/web/`。
- 构建产物路径同步：`dist/web/`（网页）、`dist/emmc/`、`dist/keep/`、`dist/g5/`；后三者按 RAM-only 口径在 `.gitignore` 中排除，仅本地留档。
