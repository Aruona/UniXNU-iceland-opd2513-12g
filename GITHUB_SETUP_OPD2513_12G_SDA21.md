# OPD2513（12GB + 256GB / `sda21`）适配与 GitHub 云端构建指南

本目录已针对你当前这台 **OnePlus Pad 3 Pro（`OPD2513` / `OP6547L1`，ColorOS 17 `OPD2513_17.0.1.200(CN01)`，12 GB RAM，Samsung 256 GB `KLUEG4RHKF-F0H1`）** 完成源码级适配。

> **重要**：在确认 macOS 固件和镜像全部编译通过并准备好之前，**不要清理/格式化 `sda21`，也不要改动 `sda16..sda20`、`persist/efisp/boot.efi` 或 `GuiMenu.efi`**。

## 已完成的适配改动

1. **存储与分区（预留复用 `sda21`）**：
   - `board.toml`：`first_lba = 44916732`、`last_lba = 61853690`、`lba_bytes = 4096`（`64.609 GiB`），`data_gib = 40`。
   - `patches/xnu-12377/iceland-board-ufs-pac.patch` 与 `iceland-dynamic-unixnu-gpt.patch`：同步 `OPD_UNIXNU_FIRST_LBA = 44916732ULL`、`OPD_UNIXNU_LAST_LBA = 61853690ULL`。
   - `package/IcelandSourceStorage.cpp`：`kDataOverlayReserve = 10485760ULL + 16384ULL`（`40 GiB + 64 MiB` guard）。
2. **12 GB 内存映射**：
   - `dts/iceland.dts`：`memory@8c0000000` 为 `0x8c0000000 + 0x240000000`（9 GiB，顶址 `0xb00000000`），与 `board.toml` 的 `dram_size = "0x240000000"` 一致。
   - 配套 `repo-uefi/Platforms/OnePlus/icelandPkg/Library/MemoryMapLib/MemoryMapLib.c`：`High_RAM` 上限改为 `0x23FDA0000ULL`（`0x8C0000000..0xAFFDA0000`），同时 `.github/workflows/macos-lab.yml` 也做了幂等校验。
   - `sda11 (rawdump)` 本机实测为 4K LBA `49736..115271`，与 `Opd2513UfsLogDxe.c` 完全一致。
   - `0x819F0000`（`UNXNRDK1` mailbox）与 `0xC6900000..0xC6C01000`（`UEFI_FD` + cookie）均与本机 live DT `reserved-memory` 零重叠。
3. **完整 Adreno 840 GPU 硬件加速（已从 16+512 同步开启）**：
   - `package/adreno840/{IcelandGpuPower.cpp,NativeAdrenoRing.cpp}` 已与上游 `UniXNU/UniXNU-iceland`（16+512 实机版）15/15 文件完全同步（含 `kIOMapInhibitCache` VM16K 修复和 DDR BW 档位）。
   - `board.toml`：`gpu_addon = true`、`gpu_backend = "native"`、`kernel_args` 包含 `"gpu-addon=1"`。
   - `.github/workflows/macos-lab.yml`：`core_ref` 默认切到 `UniXNU/UniXNU` `main`（`45d3308c932cc32ee3b604900ed4e347a4ba59d1`，内置 `scripts/build-native-metal-plugin.py`、`embed_ramdisk_in_kernel` 和 `0xA70FF000` mailbox），`nativemetal_repo` 默认 `zhangxucheng018/NativeMetal`（分支 `iceland/a840-main`，commit `5620c19`），`enable_native_metal` 默认 `true`（如需软件渲染回退可手动设为 `false`）。
4. **本机闭源固件校验值（仅更新 SHA-256，二进制不入库）**：
   - `package/build-iceland-adreno840.py` 已更新为你这台 `OPD2513_17.0.1.200(CN01)` 实测的 `gen80200_*` SHA-256。
   - `proprietary-files.txt` 已修正触控固件路径为 `odm/firmware/tp/25926/FW_NT36536_HUAXING.img`（保留原始 `0x50` 字节头），Wi-Fi 固件路径为 `vendor/firmware_mnt/image/peach/...`。
4. **`gbl_root_canoe` PE32+ EFI 跳转器**：
   - `tools/IcelandChainloader/`：纯 C + AArch64 PIC 汇编，已用本机 `clang` + `lld-link` 交叉编译验证生成 `IcelandChainloader.efi`（双 Mailbox：`0xA70FF000` + `0x819F0000` + `0xC6C00000` cookie，产物保存在仓库外的 `../build-artifacts/` 中）。
   - `tools/IcelandChainloader/pack_chainload_bundle.py`：用于将云端编出的 `SILICIUM_UEFI.fd` + `UNXNFAT1` packed payload 校验打包为 `unixnu-boot.bin`。

## GitHub 云端构建前置清单

1. **创建私有固件仓库**（如 `<你的用户名>/opd2513-firmware-private`，**务必设为 Private**），按以下结构上传本机提取目录 `local-private-inputs/` 中需要的文件：
   - `.cache/firmware/gpu-fw/gen80200_{gmu.bin,sqe.fw,aqe.fw,zap.mbn}`
   - `.cache/firmware/touch-fw/FW_NT36536_HUAXING.img`
   - （可选）`Binaries/iceland/`（纯开源 Mu 路径 `OPD2513_VENDOR_HW = 0` 下非强依赖）
2. **推送设备源码仓**（本 `repo-device/`，确保不含任何二进制固件）到你的 GitHub（如 `<你的用户名>/UniXNU-iceland-opd2513-12g`）。
   - 配套的最小 SM8850 SoC feed 默认指向 `Lolip-Box/UniXNU-sm8850-common`；用户态 GPU 插件直接由 `UniXNU/UniXNU` `main` 的 `scripts/build-native-metal-plugin.py` 从 `zhangxucheng018/NativeMetal` (`iceland/a840-main`) 编译（零 Vulkan / 零 Turnip / 零 LLVM / 零 `Sm8850Platform` 依赖）。
   - `uefi_repo` 已默认指向 `UniXNU/uefi-iceland`（`iceland` 分支），工作流会自动把 `MemoryMapLib.c` 调整到 `0x23FDA0000ULL`。
3. **在设备仓库 Settings → Secrets and variables → Actions 添加**：
   - `UNIXNU_LAB_PASSWORD`（必填）：macOS 初始用户密码（用于制作 Data seed）
   - `FIRMWARE_TOKEN`（必填）：对你的私有固件仓有只读权限的 PAT
   - `UNIXNU_UNIQUE_CHIP_ID`（可选）：8 位十六进制种子
   - `SOC_FEED_TOKEN`（可选）：仅当 `soc_repo` 为私有仓库时需要
4. **在 Actions → `iceland 12GB+256GB macOS lab` → Run workflow**：
   - 将 `firmware_repo` 填为 `<你的用户名>/opd2513-firmware-private`。
   - **提醒**：GitHub Actions `macos-26` 在**私有仓库**按 10 倍分钟数计费（免费账号每月 2,000 标准分钟 ≈ 200 分钟 macOS runner），单次全量首次构建可能会超额；若你改为公开设备仓（切记固件仓必须保持私有、不要泄露 secret），则设备仓 Actions 免费。
5. **当前社区 12GB 实机进展提醒**：
   - 根据 `UniXNU-iceland-12g/porting.toml`（2026-12-28）记录，12GB+256GB 上内嵌 payload 已能正常进 `UniXNU` 并交接给 `xnu`，但 XNU 早期启动 checkpoint 仍在配合 `iceland-early-panic-diag.patch` 排查中，尚未完成桌面实机验证。

## 后续上线顺序（仅在云端产物就绪后执行）

1. 先用 `dd` 完整备份 `boot_b`、`init_boot_b`、`vendor_boot_b`、`vbmeta_b`、`dtbo_b`、`efisp`、`/mnt/vendor/persist/efisp/BootApp.efi` 与 GPT 分区表。
2. 用 `pack_chainload_bundle.py` 将 `SILICIUM_UEFI.fd` + `payload.packed` 打成 `unixnu-boot.bin` 放入 `/mnt/vendor/persist/efisp/macos/`，将 `IcelandChainloader.efi` 放入 `/mnt/vendor/persist/efisp/tools/`，先走 `Superfastboot` `fastboot boot IcelandChainloader.efi` 测试跳转与 `rawdump` 日志。
3. 确认能稳进 `UniXNU` / `xnu` 后，再把 `sda21` 分区名从 `rootfs` 改为 `unixnu`（此时会清理 Ubuntu）、刷入 `userdata-root.img`，并把原 `\efisp\BootApp.efi` 备份后替换为 `IcelandChainloader.efi`。
