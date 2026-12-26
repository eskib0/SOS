#!/bin/bash
# ============================================================================
# Rollback completo al kernel SOS anterior
# Uso: sudo bash kernel/rollback-kernel.sh [ruta-backup-vmlinuz]
# ============================================================================
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Ejecuta con sudo: sudo bash $0"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CALLER_USER="${SUDO_USER:-${USER:-root}}"
CALLER_HOME="$(getent passwd "$CALLER_USER" 2>/dev/null | cut -d: -f6)"
[ -z "$CALLER_HOME" ] && CALLER_HOME="$HOME"
SOS_LFS_DIR="${SOS_LFS_DIR:-$CALLER_HOME/MyKOS-lfs}"

IMG="${SOS_DISK_IMG:-$SOS_LFS_DIR/lfs-disk.img}"
KERNEL_BAK="${1:-$SOS_LFS_DIR/vmlinuz-sos.bak}"
KERNEL_OUT="${SOS_KERNEL_IMG:-$SOS_LFS_DIR/vmlinuz-sos}"
LFS="/mnt/lfs"

[ -f "$KERNEL_BAK" ] || { echo "ERROR: No existe backup $KERNEL_BAK"; exit 1; }

if pgrep -f "qemu-system.*lfs-disk\.img" >/dev/null 2>&1; then
  echo "ERROR: Cierra QEMU antes de ejecutar el rollback."
  exit 1
fi

MOUNTED_ROOT=0
cleanup() {
  umount -R "$LFS/dev"  2>/dev/null || true
  umount -R "$LFS/proc" 2>/dev/null || true
  umount -R "$LFS/sys"  2>/dev/null || true
  umount -R "$LFS/run"  2>/dev/null || true
  [ "$MOUNTED_ROOT" -eq 1 ] && umount "$LFS" 2>/dev/null || true
}
trap cleanup EXIT

echo "=== [1/3] Restaurando vmlinuz-sos en el host ==="
cp -av "$KERNEL_BAK" "$KERNEL_OUT"
chown "${CALLER_USER}:${CALLER_USER}" "$KERNEL_OUT" 2>/dev/null || true

echo "=== [2/3] Montando lfs-disk.img y restaurando .config + /lib/modules/6.16.1 ==="
mkdir -p "$LFS"
if ! mountpoint -q "$LFS"; then
  mount -o loop "$IMG" "$LFS"
  MOUNTED_ROOT=1
fi
mountpoint -q "$LFS/dev"     || mount --bind /dev "$LFS/dev"
mountpoint -q "$LFS/dev/pts" || mount -t devpts devpts "$LFS/dev/pts" -o gid=5,mode=0620
mountpoint -q "$LFS/proc"    || mount -t proc proc "$LFS/proc"
mountpoint -q "$LFS/sys"     || mount -t sysfs sysfs "$LFS/sys"
mountpoint -q "$LFS/run"     || mount -t tmpfs -o size=100M,mode=1777 tmpfs "$LFS/run"

chroot "$LFS" /usr/bin/env -i HOME=/root TERM="${TERM:-xterm}" \
  PATH=/usr/bin:/usr/sbin /bin/bash --login -c '
set -euo pipefail
cd /sources/linux-6.16.1
cp -av .config.bak-20261213-221546 .config
rm -f sos-universal.fragment
make olddefconfig
make -j"$(nproc)"
rm -rf /lib/modules/6.16.1
make modules_install
cp -v arch/x86/boot/bzImage /boot/vmlinuz-6.16.1-lfs-12.4
cp -v System.map /boot/System.map-6.16.1
cp -v .config /boot/config-6.16.1
'

echo "=== [3/3] Sincronizando bzImage recompilado ==="
cp -v "$LFS/boot/vmlinuz-6.16.1-lfs-12.4" "$KERNEL_OUT"
chown "${CALLER_USER}:${CALLER_USER}" "$KERNEL_OUT" 2>/dev/null || true

echo "✅ Rollback completado. Ya puedes regenerar la ISO con:"
echo "   sudo bash $REPO_ROOT/sos-iso/build-iso.sh"
