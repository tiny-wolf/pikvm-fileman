#!/bin/bash
# pipefail 是 bash 扩展；被 sh/dash 执行时给出明确提示
if [ -z "${BASH_VERSION:-}" ]; then
  echo "请用 bash 运行: bash $0" >&2
  exit 1
fi
set -euo pipefail
trap 'code=$?; echo "!! 失败于第 ${LINENO} 行: ${BASH_COMMAND}（退出码 $code）" >&2' ERR
echo "== 启动 $(date "+%F %T")  脚本=$0  参数=${*:-无}"

DO_EXPAND=1
DO_IDENTITY=1
DO_REBOOT=0
DRY_RUN=0
for arg in "$@"; do
  case "$arg" in
    --expand-only)   DO_EXPAND=1; DO_IDENTITY=0 ;;
    --identity-only) DO_EXPAND=0; DO_IDENTITY=1 ;;
    --no-identity)   DO_IDENTITY=0 ;;
    --reboot)        DO_REBOOT=1 ;;
    --check|--dry-run) DRY_RUN=1 ;;
    -h|--help)     echo "用法: $0 [--check] [--expand-only] [--identity-only] [--no-identity] [--reboot]"; exit 0 ;;
    *)             echo "未知参数: $arg"; exit 2 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "请以 root 运行"; exit 1; }

for cmd in findmnt lsblk blkid sfdisk resize2fs mountpoint losetup openssl systemd-machine-id-setup ssh-keygen kvmd-gencert kvmd-otgmsd; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "缺少命令: $cmd"; exit 1; }
done

MSD=/var/lib/kvmd/msd
part="$(findmnt -n -o SOURCE --target "$MSD" 2>/dev/null || true)"
if [ -z "$part" ] || [ ! -b "$part" ]; then
  echo "找不到 MSD 分区（$MSD 未挂载），停止"; exit 1
fi

disk="/dev/$(lsblk -no PKNAME "$part" | tr -d '[:space:]')"
npart="$(lsblk -no PARTN "$part" | tr -d '[:space:]')"
[ -b "$disk" ] && [ -n "$npart" ] || { echo "无法识别磁盘或分区号，停止"; exit 1; }

last="$(lsblk -ln -o PARTN "$disk" 2>/dev/null | grep -Eo '[0-9]+' | sort -n | tail -1 || true)"
[ -n "$last" ] || { echo "!! 无法从 lsblk 读取分区号（PARTN 列），停止"; lsblk "$disk"; exit 1; }
[ "$npart" = "$last" ] || { echo "MSD ($part) 不是最后一个分区（最后是 $last），停止"; exit 1; }

root_src="$(findmnt -n -o SOURCE /)"
root_disk="/dev/$(lsblk -no PKNAME "$root_src")"
[ "$root_disk" = "$disk" ] || { echo "根文件系统不在 $disk 上，停止"; exit 1; }

fstype="$(blkid -o value -s TYPE "$part" || true)"
[ "$fstype" = "ext4" ] || { echo "$part 不是 ext4（$fstype），停止"; exit 1; }

serial="$(tr -d '\0' < /proc/device-tree/serial-number 2>/dev/null || true)"
echo "== PiKVM 序列号: ${serial:-unknown}"
echo "== 磁盘: $disk   目标分区: $part (#$npart)"

disk_sec="$(cat "/sys/class/block/$(basename "$disk")/size")"
p_start="$(cat "/sys/class/block/$(basename "$part")/start")"
p_size="$(cat "/sys/class/block/$(basename "$part")/size")"
free_sec=$(( disk_sec - p_start - p_size ))

echo "== 卡片: $(( disk_sec / 2048 )) MiB"
echo "== 当前分区: $(( p_size / 2048 )) MiB"
echo "== 未分配: $(( free_sec / 2048 )) MiB"

if [ "$free_sec" -lt 0 ]; then
  echo "!! 分区结束位置超过卡片容量，dd 可能不完整；停止"; exit 1
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo
  echo "== --check：只做检查，不修改 =="
  if [ "$DO_EXPAND" -eq 0 ]; then
    echo "分区扩展: 跳过（--identity-only）"
  elif [ "$free_sec" -gt 2048 ]; then
    echo "分区扩展: 需要"
  else
    echo "分区扩展: 不需要（已经扩容）"
  fi
  if [ "$DO_IDENTITY" -eq 1 ]; then
    echo "身份重置: 会执行"
    for f in /etc/kvmd/nginx/ssl/server.crt /etc/kvmd/vnc/ssl/server.crt; do
      [ -L "$f" ] && echo "!! $f 是符号链接，真实运行会停止"
    done
  else
    echo "身份重置: 跳过"
  fi
  exit 0
fi

NEED_RERUN=0
DID_EXPAND=0

if [ "$DO_EXPAND" -eq 1 ]; then
  img="$(kvmd-otgmsd -i 0 2>/dev/null | awk -F': *' '/Image file:/ {print $2; exit}')"
  if [ -n "$img" ] && [ "$img" != "<none>" ]; then
    echo "!! 虚拟盘仍连接（$img）；请先在 Drive 菜单断开后再扩容"; exit 1
  fi
  if losetup -a 2>/dev/null | grep -F "$MSD/" >/dev/null; then
    echo "!! 检测到镜像仍被 loop 挂载；请先完成/断开文件编辑"; exit 1
  fi

  if [ "$free_sec" -gt 2048 ]; then
    echo "== 扩展分区表到整卡 =="
    table="$(sfdisk -d "$disk")" || { echo "读取分区表失败"; exit 1; }
    p_type="$(printf '%s\n' "$table" | awk -v p="$part" '
      $1==p { for (i=1;i<=NF;i++) if ($i ~ /^type=/) { sub(/^type=/,"",$i); print $i; exit } }
    ')"
    p_type="${p_type:-83}"

    echo "$p_start,+,$p_type" | sfdisk --force --no-reread -N "$npart" "$disk"
    partx --update --nr "$npart" "$disk" 2>/dev/null || partprobe "$disk" 2>/dev/null || true

    new_p_size="$(cat "/sys/class/block/$(basename "$part")/size")"
    if [ "$new_p_size" -le "$p_size" ]; then
      echo "!! 内核还没接受新分区大小，稍后需要重启后再跑一次"
      NEED_RERUN=1
    else
      DID_EXPAND=1
      echo "== 分区已扩展: $(( new_p_size / 2048 )) MiB"
    fi
  else
    echo "== 分区已占满整卡（已经扩容），不再重复扩容"
  fi

  if [ "$DID_EXPAND" -eq 1 ]; then
    echo "== 扩展 ext4 文件系统 =="
    if mountpoint -q "$MSD"; then
      mount -o remount,rw "$MSD" 2>/dev/null || true
    fi
    resize2fs "$part"
    kvmd-helper-otgmsd-remount ro 2>/dev/null || mount -o remount,ro "$MSD" 2>/dev/null || true
  elif [ "$NEED_RERUN" -eq 1 ]; then
    echo "== 跳过 resize2fs，等重启后再跑"
  else
    echo "== 已是最新大小，跳过 resize2fs"
  fi
else
  echo "== 跳过扩容（--identity-only）"
fi

if [ "$DO_IDENTITY" -eq 1 ]; then
  echo "== 重新生成 machine-id / SSH host key / SSL 证书 =="
  for f in /etc/kvmd/nginx/ssl/server.crt /etc/kvmd/vnc/ssl/server.crt; do
    if [ -L "$f" ]; then
      echo "!! $f 是符号链接（可能是 Let's Encrypt/Tailscale 真证书），停止身份修复"; exit 1
    fi
  done

  rw
  umount /etc/machine-id 2>/dev/null || true
  if [ -f /var/lib/dbus/machine-id ] && [ ! -L /var/lib/dbus/machine-id ]; then
    rm -f /var/lib/dbus/machine-id
  fi
  old_fp="$(openssl x509 -in /etc/kvmd/nginx/ssl/server.crt -noout -fingerprint -sha256 2>/dev/null | sed 's/^.*=//' || true)"

  rm -f /etc/machine-id
  systemd-machine-id-setup
  rm -f /etc/ssh/ssh_host_*
  ssh-keygen -A >/dev/null
  kvmd-gencert --do-the-thing >/dev/null
  kvmd-gencert --do-the-thing --vnc >/dev/null
  ro

  systemctl restart kvmd-nginx
  systemctl try-restart kvmd-vnc 2>/dev/null || true

  new_fp="$(openssl x509 -in /etc/kvmd/nginx/ssl/server.crt -noout -fingerprint -sha256 | sed 's/^.*=//' || true)"
  echo "machine-id: $(cat /etc/machine-id)"
  echo "证书 SHA256: $old_fp -> $new_fp"
  echo "qKVM 里如有该设备，需要点 Trust new certificate（或删除重加）。"
else
  echo "== 按要求跳过身份修复"
fi

echo
df -h "$MSD" || true
echo
lsblk "$disk" || true

echo
echo "完成。"
if [ "$NEED_RERUN" -eq 1 ]; then
  echo "!! 重启后执行: $0 --no-identity"
fi
if [ "$DO_REBOOT" -eq 1 ]; then
  echo "--reboot：5 秒后重启"
  sleep 5
  reboot
elif [ "$NEED_RERUN" -eq 0 ]; then
  echo "建议重启一次，让 systemd/dbus 使用新的 machine-id。"
fi