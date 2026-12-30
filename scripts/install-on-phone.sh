#!/usr/bin/env bash
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "错误: 请使用 root 权限运行此脚本 (sudo bash $0)" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

DO_FLASH=0
SLOT="_a"
ROOT_UUID=""
EXTRA_CMDLINE="clk_ignore_unused pd_ignore_unused"
TARBALL=""

while [ $# -gt 0 ]; do
    case "$1" in
        --flash)
            DO_FLASH=1
            shift
            ;;
        --slot)
            SLOT="${2:-}"
            shift 2
            ;;
        --uuid)
            ROOT_UUID="${2:-}"
            shift 2
            ;;
        --extra-cmdline)
            EXTRA_CMDLINE="${2:-}"
            shift 2
            ;;
        --help|-h)
            echo "用法: $0 [--flash] [--slot _a|_b] [--uuid <root-uuid>] [--extra-cmdline \"<args>\"] [modules-*.tar.gz]"
            exit 0
            ;;
        -*)
            echo "未知参数: $1" >&2
            exit 2
            ;;
        *)
            TARBALL="$1"
            shift
            ;;
    esac
done

if [ "$SLOT" != "_a" ] && [ "$SLOT" != "_b" ]; then
    echo "错误: --slot 只能是 _a 或 _b（当前: ${SLOT}）" >&2
    exit 1
fi

if [ -z "$TARBALL" ]; then
    shopt -s nullglob
    MATCHES=("${SCRIPT_DIR}"/modules-*.tar.gz)
    shopt -u nullglob
    if [ "${#MATCHES[@]}" -eq 0 ]; then
        echo "错误: 未在 ${SCRIPT_DIR} 找到 modules-*.tar.gz" >&2
        exit 1
    elif [ "${#MATCHES[@]}" -gt 1 ]; then
        echo "错误: 找到多个 modules-*.tar.gz，请明确指定路径:" >&2
        printf '  %s\n' "${MATCHES[@]}" >&2
        exit 1
    fi
    TARBALL="${MATCHES[0]}"
fi

[ -f "$TARBALL" ] || { echo "错误: 模块包不存在: $TARBALL" >&2; exit 1; }

if [ -z "$ROOT_UUID" ]; then
    ROOT_UUID="$(findmnt -no UUID / || true)"
fi
[ -n "$ROOT_UUID" ] || { echo "错误: 无法自动获取根分区 UUID，请使用 --uuid 指定" >&2; exit 1; }

KVER="$(tar -tzf "$TARBALL" | awk -F/ '
    {
        p = $0
        sub(/^\.\//, "", p)
        n = split(p, a, "/")
        if (!found && n >= 3 && a[1] == "lib" && a[2] == "modules" && a[3] != "") {
            kver = a[3]
            found = 1
        }
    }
    END {
        if (!found) exit 1
        print kver
    }
')"

KERNEL_FILE="${SCRIPT_DIR}/Image.gz"
DTB_FILE="${SCRIPT_DIR}/sm8250-oneplus-kebab.dtb"
LABELS_FILE="${SCRIPT_DIR}/oplus-dtbo-labels.txt"
PACKER="${SCRIPT_DIR}/pack_bootimg.py"

for req in "$KERNEL_FILE" "$DTB_FILE" "$LABELS_FILE" "$PACKER"; do
    [ -f "$req" ] || { echo "错误: 缺少必需文件: $req" >&2; exit 1; }
done

echo "==> 目标内核版本 : ${KVER}"
echo "==> 目标槽位     : boot${SLOT}"
echo "==> 根分区 UUID  : ${ROOT_UUID}"
echo "==> 额外启动参数 : ${EXTRA_CMDLINE}"

echo "==> [1/6] 解压模块到 / (保留现有旧内核模块)..."
tar -xzpf "$TARBALL" -C /
depmod -a "$KVER"
[ -f "/lib/modules/${KVER}/modules.dep" ] || { echo "错误: modules.dep 未生成!" >&2; exit 1; }

echo "==> [2/6] 安装内核与 DTB 到 /boot 和 /usr/lib/linux-image-${KVER}/qcom/ ..."
gzip -dc "$KERNEL_FILE" > "/boot/vmlinuz-${KVER}"
mkdir -p "/usr/lib/linux-image-${KVER}/qcom"
cp "$DTB_FILE" "/usr/lib/linux-image-${KVER}/qcom/sm8250-oneplus-kebab.dtb"

if [ -d "${SCRIPT_DIR}/ucm2" ]; then
    echo "==> [3/6] 安装 OnePlus 8T ALSA UCM2 配置..."
    install -Dm644 "${SCRIPT_DIR}/ucm2/kebab.conf" /usr/share/alsa/ucm2/OnePlus/kebab/kebab.conf
    install -Dm644 "${SCRIPT_DIR}/ucm2/kebab_HiFi.conf" /usr/share/alsa/ucm2/OnePlus/kebab/HiFi.conf
    install -Dm644 "${SCRIPT_DIR}/ucm2/sm8250.conf" /usr/share/alsa/ucm2/Qualcomm/sm8250/sm8250.conf
    mkdir -p /usr/share/alsa/ucm2/conf.d/sm8250
    ln -sf ../../Qualcomm/sm8250/sm8250.conf /usr/share/alsa/ucm2/conf.d/sm8250/sm8250.conf
else
    echo "==> [3/6] 未附带 ucm2 目录，跳过 UCM2 安装"
fi

echo "==> [4/6] 校验 DSP/GPU 关键固件..."
FW_MISSING=0
for fw in \
    /lib/firmware/qcom/sm8250/OnePlus/a650_zap.mbn \
    /lib/firmware/qcom/sm8250/OnePlus/adsp.mbn \
    /lib/firmware/qcom/sm8250/OnePlus/cdsp.mbn \
    /lib/firmware/qcom/sm8250/OnePlus/slpi.mbn \
    /lib/firmware/qcom/sm8250/OnePlus/venus.mbn \
    /lib/firmware/qcom/a650_gmu.bin \
    /lib/firmware/qcom/a650_sqe.fw; do
    if [ -e "$fw" ]; then
        echo "    [OK] $fw"
    else
        echo "    [MISSING] $fw" >&2
        FW_MISSING=1
    fi
done

echo "==> [5/6] 生成匹配的 initramfs (${KVER})..."
if [ -f "/boot/initrd.img-${KVER}" ]; then
    update-initramfs -u -k "$KVER"
else
    update-initramfs -c -k "$KVER"
fi
[ -f "/boot/initrd.img-${KVER}" ] || { echo "错误: /boot/initrd.img-${KVER} 未生成!" >&2; exit 1; }

BOOT_OUT="/boot/boot-${KVER}.img"
CMDLINE="root=UUID=${ROOT_UUID} slot_suffix=${SLOT} ${EXTRA_CMDLINE}"
echo "==> [6/6] 打包并校验 Android Boot Header v2 镜像 -> ${BOOT_OUT}"
python3 "$PACKER" \
    --kernel "$KERNEL_FILE" \
    --ramdisk "/boot/initrd.img-${KVER}" \
    --dtb "$DTB_FILE" \
    --labels "$LABELS_FILE" \
    --cmdline "$CMDLINE" \
    --output "$BOOT_OUT" \
    --verify

sha256sum "$BOOT_OUT"

if [ "$FW_MISSING" -ne 0 ]; then
    echo "警告: 存在缺失固件文件，刷入前请先补齐 /lib/firmware/qcom/。" >&2
fi

if [ "$DO_FLASH" -eq 0 ]; then
    echo ""
    echo "============================================================"
    echo "镜像已生成并校验通过（未刷写 boot${SLOT} 分区）。"
    echo "  镜像路径: ${BOOT_OUT}"
    echo "确认无误后可加 --flash 参数刷写:"
    echo "  sudo bash $0 --flash --slot ${SLOT} ${TARBALL}"
    echo "注意: 本脚本绝不会运行 qbootctl -s，也不会触碰 recovery_a。"
    echo "============================================================"
    exit 0
fi

PART_DEV="/dev/disk/by-partlabel/boot${SLOT}"
[ -b "$PART_DEV" ] || { echo "错误: 未找到分区设备 ${PART_DEV}" >&2; exit 1; }

TS="$(date +%Y%m%d_%H%M%S)"
BACKUP_IMG="/boot/boot${SLOT}_backup_${TS}.img"
echo "==> 正在备份当前 ${PART_DEV} -> ${BACKUP_IMG} ..."
dd if="$PART_DEV" of="$BACKUP_IMG" bs=4M status=none
sync
echo "    备份完成: $(sha256sum "$BACKUP_IMG")"

IMG_SIZE="$(stat -c %s "$BOOT_OUT")"
SRC_SHA="$(sha256sum "$BOOT_OUT" | awk '{print $1}')"

echo "==> 正在刷入 ${BOOT_OUT} (${IMG_SIZE} bytes) -> ${PART_DEV} ..."
dd if="$BOOT_OUT" of="$PART_DEV" bs=4M conv=fsync status=none
sync

READBACK_SHA="$(head -c "$IMG_SIZE" "$PART_DEV" | sha256sum | awk '{print $1}')"
echo "    源镜像 SHA-256 : ${SRC_SHA}"
echo "    回读   SHA-256 : ${READBACK_SHA}"

if [ "$SRC_SHA" != "$READBACK_SHA" ]; then
    echo "严重错误: 回读校验不一致！请立即从 ${BACKUP_IMG} 恢复 ${PART_DEV}！" >&2
    exit 1
fi

echo ""
echo "============================================================"
echo "刷写与 SHA-256 回读校验通过！(boot${SLOT} <- ${KVER})"
echo "原 boot${SLOT} 备份: ${BACKUP_IMG}"
echo "未触碰 recovery_a（OrangeFox R11.1），未执行 qbootctl -s。"
echo "可执行 reboot 重启验证新内核。"
echo "============================================================"
