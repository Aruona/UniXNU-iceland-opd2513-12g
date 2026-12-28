# IcelandChainloader (`gbl_root_canoe` / `GuiMenu.efi` → `uefi-iceland`)

PE32+ AArch64 EFI 跳转器，用于在 **OnePlus Pad 3 Pro（`OPD2513` 12GB+256GB）** 的 `gbl_root_canoe`（`BDS.efi` / `GuiMenu.efi`）环境中链式启动 `UniXNU/uefi-iceland`（`SILICIUM_UEFI.fd` + `UNXNFAT1` packed payload）。

## 目录与打包

1. 云端构建得到 `SILICIUM_UEFI.fd`（3 MiB）和 `UNXNFAT1` 格式的 `payload.packed`（或从 `boot.img` 内嵌区提取）。
2. 打包为单文件（**勿提交至 Git**）：
   ```sh
   python3 pack_chainload_bundle.py --fd SILICIUM_UEFI.fd --payload payload.packed -o unixnu-boot.bin
   ```
3. 安全测试（**不覆盖 Ubuntu `BootApp.efi` 或 `sda16..sda21`**）：
   - 将 `IcelandChainloader.efi` 放到 `/mnt/vendor/persist/efisp/tools/IcelandChainloader.efi`
   - 将 `unixnu-boot.bin` 放到 `/mnt/vendor/persist/efisp/macos/unixnu-boot.bin`
   - 在 `gbl_root_canoe` Superfastboot（开机音量下）执行 `fastboot boot IcelandChainloader.efi`
4. 确认启动稳定且已决定退役 Ubuntu 后，再备份原 `\efisp\BootApp.efi`，并替换为 `IcelandChainloader.efi`。

## 逃生与安全机制

- 启动后 **1.5 秒内按住 `VolDown` / `Esc` / `B`** 会立即中止并返回 `GuiMenu.efi`。
- 若未找到合法镜像或目标地址不在 ABL 内存映射表内，会拒绝写入并返回 `GuiMenu.efi`。
- 可选 `\efisp\macos\chainload.cfg` 覆盖默认地址：
  ```ini
  fd_base=0xC6900000
  payload_addr=0xCB000000
  mailbox_addr=0x819F0000
  ```
- 跳入 `SILICIUM_UEFI.fd` 前同时写入 `0xA70FF000`（`UniXNU` `main` mailbox）、`0x819F0000`（`46e7331` 兼容 mailbox，仅在 ABL 映射内写入）与 `0xC6C00000`（`FD_BASE + FD_SIZE` cookie）。
