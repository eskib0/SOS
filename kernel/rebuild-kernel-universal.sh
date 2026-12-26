#!/bin/bash
# ============================================================================
# SOS Kernel Universal Rebuild (Linux 6.16.1 + sos-universal.fragment)
# Uso: sudo bash /home/ruben/MyKOS-lfs/rebuild-kernel-universal.sh
# ============================================================================
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "ERROR: Ejecuta este script con sudo:"
  echo "  sudo bash $0"
  exit 1
fi

IMG="/home/ruben/MyKOS-lfs/lfs-disk.img"
KERNEL_OUT="/home/ruben/MyKOS-lfs/vmlinuz-sos"
FRAGMENT="/home/ruben/.mykos/cortex/workspace/sos-universal.fragment.txt"
LFS="/mnt/lfs"
LOG="/home/ruben/MyKOS-lfs/logs/kernel-universal-$(date +%Y%m%d-%H%M%S).log"

mkdir -p "$(dirname "$LOG")"

if pgrep -f "qemu-system.*lfs-disk\.img" >/dev/null 2>&1; then
  echo "ERROR: Hay una instancia de QEMU usando lfs-disk.img. Ciérrala antes de montar la imagen."
  exit 1
fi

[ -f "$IMG" ] || { echo "ERROR: No existe $IMG"; exit 1; }
[ -f "$FRAGMENT" ] || { echo "ERROR: No existe $FRAGMENT"; exit 1; }

MOUNTED_ROOT=0
cleanup() {
  echo "=== Limpiando montajes ==="
  umount -R "$LFS/dev"  2>/dev/null || true
  umount -R "$LFS/proc" 2>/dev/null || true
  umount -R "$LFS/sys"  2>/dev/null || true
  umount -R "$LFS/run"  2>/dev/null || true
  if [ "$MOUNTED_ROOT" -eq 1 ]; then
    umount "$LFS" 2>/dev/null || true
  fi
}
trap cleanup EXIT

echo "=== [1/5] Backup de vmlinuz-sos ==="
if [ -f "$KERNEL_OUT" ]; then
  cp -av "$KERNEL_OUT" "${KERNEL_OUT}.bak-$(date +%Y%m%d-%H%M%S)"
fi

echo "=== [2/5] Montando lfs-disk.img y kernfs en $LFS ==="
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

echo "=== [3/5] Copiando fragmento universal al árbol del kernel ==="
KSRC="$LFS/sources/linux-6.16.1"
[ -d "$KSRC" ] || { echo "ERROR: No existe $KSRC dentro de lfs-disk.img"; exit 1; }
cp -v "$FRAGMENT" "$KSRC/sos-universal.fragment"

echo "=== [4/5] Fusionando config y compilando dentro del chroot (log: $LOG) ==="
chroot "$LFS" /usr/bin/env -i HOME=/root TERM="${TERM:-xterm}" \
  PATH=/usr/bin:/usr/sbin /bin/bash --login -c '
set -euo pipefail
cd /sources/linux-6.16.1

if [ ! -f .config ]; then
  cp -v /boot/config-6.16.1 .config
fi
cp -av .config ".config.bak-$(date +%Y%m%d-%H%M%S)"

echo "--- Ejecutando merge_config.sh (sin -m, valida dependencias) ---"
scripts/kconfig/merge_config.sh .config sos-universal.fragment

echo "--- Verificando baseline x86-64 (sin -march=native) ---"
if grep -q "^CONFIG_X86_NATIVE_CPU=y" .config; then
  echo "ERROR: CONFIG_X86_NATIVE_CPU=y está activo!"
  exit 1
fi

echo "--- Compilando kernel y módulos (-j$(nproc)) ---"
make -j"$(nproc)"

echo "--- Instalando módulos en /lib/modules/6.16.1 ---"
make modules_install

echo "--- Actualizando /boot ---"
cp -v arch/x86/boot/bzImage /boot/vmlinuz-6.16.1-lfs-12.4
cp -v System.map /boot/System.map-6.16.1
cp -v .config /boot/config-6.16.1
' 2>&1 | tee "$LOG"

echo "=== [5/5] Actualizando $KERNEL_OUT en el host ==="
cp -v "$LFS/boot/vmlinuz-6.16.1-lfs-12.4" "$KERNEL_OUT"
chown ruben:ruben "$KERNEL_OUT" "$LOG" 2>/dev/null || true

echo ""
echo "✅ Kernel SOS universal compilado e instalado correctamente."
echo "   Imagen host:  $KERNEL_OUT"
echo "   Módulos:      /lib/modules/6.16.1 (dentro de lfs-disk.img)"
echo "   Log completo: $LOG"
echo ""
echo "Siguiente paso (si quieres regenerar la ISO):"
echo "   sudo bash /home/ruben/.mykos/cortex/workspace/sos-iso/build-iso.sh"
