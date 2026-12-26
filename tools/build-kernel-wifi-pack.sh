#!/bin/bash
# ============================================================================
# MyKOS SOS — Constructor del Pack Universal de Kernel + Drivers Wi-Fi (.deb + OTA)
# Compila todos los drivers Wi-Fi PCIe + USB de kernel/sos-universal.fragment.txt
# dentro del entorno LFS 12.4 (lfs-disk.img) y genera:
#   1. dist/sos-wifi-and-display-fix_<ver>_amd64.deb (instalable por USB con doble clic en sos-deb)
#   2. sos-iso/kernel-pack/ (listo para incluirse en tools/build-release.sh --publish OTA)
# Uso:
#   sudo bash tools/build-kernel-wifi-pack.sh
# ============================================================================
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
    echo "ERROR: Ejecuta este script con sudo para montar lfs-disk.img y compilar el kernel:"
    echo "  sudo bash $0"
    exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CALLER_USER="${SUDO_USER:-$(logname 2>/dev/null || echo root)}"
CALLER_HOME="$(getent passwd "$CALLER_USER" | cut -d: -f6)"
[ -n "$CALLER_HOME" ] || CALLER_HOME="/root"

SOS_LFS_DIR="${SOS_LFS_DIR:-$CALLER_HOME/MyKOS-lfs}"
REBUILD_SH="$SOS_LFS_DIR/rebuild-kernel-universal.sh"
IMG="$SOS_LFS_DIR/lfs-disk.img"
VER="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/version.json'))['version'])")"

[ -f "$IMG" ] || { echo "ERROR: No se encontró $IMG"; exit 1; }
[ -x "$REBUILD_SH" ] || { echo "ERROR: No se encontró $REBUILD_SH"; exit 1; }

echo "==> [1/3] Compilando kernel Linux 6.16.1 con soporte Wi-Fi PCIe + USB universal..."
bash "$REBUILD_SH"

echo "==> [2/3] Extrayendo vmlinuz-sos y árbol completo /usr/lib/modules/6.16.1..."
MNT_TMP="$(mktemp -d /var/tmp/sos-kmnt.XXXXXX)"
KPACK="$REPO_ROOT/sos-iso/kernel-pack"
rm -rf "$KPACK"
mkdir -p "$KPACK/boot" "$KPACK/usr/lib/modules"

cleanup() {
    umount "$MNT_TMP" 2>/dev/null || true
    rmdir "$MNT_TMP" 2>/dev/null || true
}
trap cleanup EXIT

mount -o loop,ro "$IMG" "$MNT_TMP"
install -m 644 "$SOS_LFS_DIR/vmlinuz-sos" "$KPACK/boot/vmlinuz-sos"
cp -a "$MNT_TMP/usr/lib/modules/6.16.1" "$KPACK/usr/lib/modules/"
# Eliminar symlinks de compilación build/source que apuntan a /sources
rm -f "$KPACK/usr/lib/modules/6.16.1/build" "$KPACK/usr/lib/modules/6.16.1/source"
umount "$MNT_TMP"

echo "==> [3/3] Generando paquete .deb offline para USB (dist/sos-wifi-and-display-fix_${VER}_amd64.deb)..."
DEB_WORK="$(mktemp -d /var/tmp/sos-deb-wifi.XXXXXX)"
mkdir -p "$DEB_WORK/DEBIAN" \
         "$DEB_WORK/boot" \
         "$DEB_WORK/usr/lib/modules" \
         "$DEB_WORK/usr/local/bin" \
         "$DEB_WORK/etc/udev/rules.d"

cp -a "$KPACK/boot/vmlinuz-sos" "$DEB_WORK/boot/vmlinuz-sos"
cp -a "$KPACK/usr/lib/modules/6.16.1" "$DEB_WORK/usr/lib/modules/"
install -m 755 "$REPO_ROOT/sos-settings/sos-settings.py" "$DEB_WORK/usr/local/bin/sos-settings"
install -m 755 "$REPO_ROOT/sos-settings/sos-power-helper.py" "$DEB_WORK/usr/local/bin/sos-power-helper"
cat > "$DEB_WORK/etc/udev/rules.d/71-sos-usb-wifi-modeswitch.rules" << 'EOF'
ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="sr[0-9]*", RUN+="/usr/local/bin/sos-power-helper usb-wifi-eject"
EOF

cat > "$DEB_WORK/DEBIAN/control" << EOF
Package: sos-wifi-and-display-fix
Version: ${VER}
Section: kernel
Priority: optional
Architecture: amd64
Maintainer: MyKOS SOS <https://github.com/eskib0/SOS>
Description: Kernel 6.16.1 con soporte Wi-Fi PCIe + USB universal, fix RFKILL Lenovo y escalado HiDPI sin pantalla negra
 Incluye todos los modulos Wi-Fi Realtek (rtlwifi, rtw88, rtw89, rtl8xxxu),
 MediaTek (mt7601u, mt76x0/x2, mt7921u/25u), Ralink (rt2800usb/pci, rt73usb),
 Atheros (ath9k_htc, carl9170, ath5k, ath10k_usb), Broadcom e Intel, desbloqueo
 automatico de ideapad_laptop RFKILL + USB ZeroCD y escalado 125%/150% nativo.
EOF

mkdir -p "$REPO_ROOT/dist"
OUT_DEB="$REPO_ROOT/dist/sos-wifi-and-display-fix_${VER}_amd64.deb"
dpkg-deb --build --root-owner-group "$DEB_WORK" "$OUT_DEB"
rm -rf "$DEB_WORK"

chown -R "${CALLER_USER}:${CALLER_USER}" "$KPACK" "$OUT_DEB" 2>/dev/null || true

echo "=================================================================="
echo "[OK] Pack Wi-Fi + Escalado compilado con éxito:"
echo "  • Paquete USB (.deb) : $OUT_DEB"
echo "  • Staging OTA        : $KPACK"
echo ""
echo "Para publicar también estos drivers en la actualización online OTA:"
echo "  bash $REPO_ROOT/tools/build-release.sh ${VER} --publish"
echo "=================================================================="
