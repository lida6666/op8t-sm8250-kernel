# OnePlus 8T (kebab / sm8250) Mainline Linux 7.3 Kernel Builder

使用 GitHub Actions 为直刷 Android Boot Header v2（`boot_a`，`/dev/sda28` `userdata` rootfs）的一加 8T（`oneplus,kebab` / `qcom,sm8250`）交叉编译主线 **Linux 7.3** 内核，适配原厂 H.32 / OxygenOS 13–14 ABL 引导（含 `/oplus-sink` + `__symbols__` DTBO 吸收与 `qcom,kona` 根 compatible 兼容）。

## 启用子系统（基于 Armbian `uefi-arm64-dt-7.3` 补丁集）

- **显示 & 背光**：Samsung `AMB655X`（1080×2400 120 Hz DSC）+ `msm` DPU/DSI + `PLL_SYSTEM_MUXES` 修复
- **触摸屏**：Synaptics `S3908` TCM Oncell（`syna,s3908` @ I2C13 `0x4b`）
- **GPU**：Adreno 650 + GMU（`a650_zap.mbn`）+ `DEVFREQ_THERMAL`
- **Wi-Fi / 蓝牙**：QCA6390 PMU（`vreg_s6a_0p95`，不依赖 `pm8009`）+ `ath11k_pci` + `qca6390-bt`
- **电池 & 2S 充电 & USB-C**：`bq28z610` 双电芯电量计 + `MP2650` 双电芯充电/OTG（禁用 1S `SMB5`）+ Type-C 双角色/PD/DP AltMode
- **音频 & 远程处理器**：ADSP / CDSP / SLPI / Venus + `WCD9385` + 双 `TFA9874` 立体声功放 + `FSA4480` + ALSA UCM2
- **其他**：`AW8697` 线性马达、`ramoops`/`pstore`、`&pon` 重启模式（`bootloader`/`recovery`）、容器/Docker 支持、USB NCM/RNDIS gadget

## 仓库结构

- `.github/workflows/build-kernel.yml` — GitHub Actions 自动编译主线 Linux 7.3 内核、DTB 与模块包
- `.github/workflows/build-dtb.yml` — 仅编译并校验 `sm8250-oneplus-kebab.dtb`（含 `/oplus-sink` 版本）
- `config/base-6.18-sm8250.config` — 来自实机 `6.18.65-current-sm8250` 的精简基础配置
- `config/upgrade-7.3.fragment` — 面向 Linux 7.3 一加 8T 的增量配置（关闭 `DEBUG_INFO`/`BTF`/`WERROR`/`CHARGER_QCOM_SMB5`）
- `patches/` — Armbian `uefi-arm64-dt-7.3` 的 23 个补丁 + `kebab-0023`（`qcom,kona` 根 compatible 映射）
- `assets/oplus-dtbo-labels.txt` — 合并自 Armbian（OOS 13.1/14.0）与实机 H.32 `dtbo_a` 的全量标签列表
- `assets/ucm2/` — OnePlus 8T ALSA UCM2 配置
- `scripts/pack_bootimg.py` — Android Boot Header v2 打包、`/oplus-sink` 注入与校验工具
- `scripts/install-on-phone.sh` — 手机端安全安装脚本（保留旧模块、自动生成匹配 initrd、备份 `boot_a` 并做 SHA-256 回读校验）

## 手机端安装步骤

1. 下载 Actions Artifact `op8t-kernel-<KVER>` 并上传至手机同一目录。
2. 先试打包（不写入 `boot_a`）：
   ```bash
   sudo bash install-on-phone.sh
   ```
3. 确认校验通过且固件齐全后，备份并刷入 `boot_a`（**绝不会调用 `qbootctl -s` 或修改 `recovery_a`**）：
   ```bash
   sudo bash install-on-phone.sh --flash
   ```
4. `reboot` 重启验证显示、触摸、GPU、Wi-Fi、蓝牙与音频。

## 回滚方式

每次 `--flash` 都会自动备份原 `boot_a` 至 `/boot/boot_a_backup_<时间>.img`。如新内核无法启动，长按进入 OrangeFox R11.1（`recovery_a`），通过 `adb` 将备份镜像 `dd` 回 `/dev/disk/by-partlabel/boot_a` 并清零 `misc` 前 64 字节即可恢复。
