#!/bin/bash
# ============================================================================
# MyKOS SOS — Constructor y Publicador de Releases OTA (eskib0/SOS)
# Uso:
#   bash tools/build-release.sh 13.0.1             # Empaqueta + SHA-256 en dist/
#   bash tools/build-release.sh 13.0.1 --publish   # Empaqueta + crea Release en GitHub
# ============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VER="${1:-}"
PUBLISH="${2:-}"

if [ -z "$VER" ]; then
    VER="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/version.json'))['version'])")"
fi
VER="${VER#v}"
TAG="v${VER}"

DIST_DIR="$REPO_ROOT/dist/$TAG"
STAGE="$DIST_DIR/stage"
ROOT_OUT="$STAGE/rootfs"
PKG_NAME="sos-update-${VER}.tar.xz"

echo "==> Construyendo paquete OTA MyKOS SOS $TAG..."
rm -rf "$DIST_DIR"
mkdir -p "$ROOT_OUT/opt/sos/apps" \
         "$ROOT_OUT/opt/sos/bin" \
         "$ROOT_OUT/usr/local/bin" \
         "$ROOT_OUT/usr/bin" \
         "$ROOT_OUT/usr/share/applications" \
         "$ROOT_OUT/usr/share/pixmaps" \
         "$ROOT_OUT/usr/share/icons/hicolor/64x64/apps" \
         "$ROOT_OUT/usr/share/icons/hicolor/128x128/apps" \
         "$ROOT_OUT/etc"

# 1. Generar /etc/sos-version.json en el paquete SIN mutar el árbol git salvo con --publish
python3 - "$REPO_ROOT/version.json" "$ROOT_OUT/etc/sos-version.json" "$VER" << 'PY'
import datetime, json, sys
src, dst, ver = sys.argv[1], sys.argv[2], sys.argv[3]
data = json.load(open(src, encoding="utf-8"))
data["version"] = ver
data["released_at"] = datetime.date.today().isoformat()
with open(dst, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2)
    fh.write("\n")
PY

# 2. Suite sos-apps (/opt/sos/apps + /usr/local/bin)
for app_py in store.py editor.py centinela-hud.py sos-update.py sos-monitor.py sos-viewer.py sos-screenshot.py sos-archive.py sos-deb.py sos-backup.py sos-appimage.py sos-logs.py; do
    if [ -f "$REPO_ROOT/sos-apps/$app_py" ]; then
        install -m 755 "$REPO_ROOT/sos-apps/$app_py" "$ROOT_OUT/opt/sos/apps/$app_py"
    fi
done
ln -sf /opt/sos/apps/store.py "$ROOT_OUT/usr/local/bin/sos-store"
ln -sf /opt/sos/apps/editor.py "$ROOT_OUT/usr/local/bin/sos-editor"
ln -sf /opt/sos/apps/centinela-hud.py "$ROOT_OUT/usr/local/bin/sos-centinela-hud"
ln -sf /opt/sos/apps/sos-update.py "$ROOT_OUT/usr/local/bin/sos-update"
ln -sf /opt/sos/apps/sos-monitor.py "$ROOT_OUT/usr/local/bin/sos-monitor"
ln -sf /opt/sos/apps/sos-viewer.py "$ROOT_OUT/usr/local/bin/sos-viewer"
ln -sf /opt/sos/apps/sos-screenshot.py "$ROOT_OUT/usr/local/bin/sos-screenshot"
ln -sf /opt/sos/apps/sos-archive.py "$ROOT_OUT/usr/local/bin/sos-archive"
ln -sf /opt/sos/apps/sos-deb.py "$ROOT_OUT/usr/local/bin/sos-deb"
ln -sf /opt/sos/apps/sos-backup.py "$ROOT_OUT/usr/local/bin/sos-backup"
ln -sf /opt/sos/apps/sos-appimage.py "$ROOT_OUT/usr/local/bin/sos-appimage"
ln -sf /opt/sos/apps/sos-logs.py "$ROOT_OUT/usr/local/bin/sos-logs"

# 3. Suite sos-settings (/usr/local/bin)
for s_app in sos-app-menu sos-power-menu sos-power-helper sos-calendar-panel sos-settings sos-login sos-acpid sos-idle-lock; do
    if [ -f "$REPO_ROOT/sos-settings/${s_app}.py" ]; then
        install -m 755 "$REPO_ROOT/sos-settings/${s_app}.py" "$ROOT_OUT/usr/local/bin/${s_app}"
    fi
done
if [ -f "$REPO_ROOT/sos-settings/sos-dm.sh" ]; then
    install -m 755 "$REPO_ROOT/sos-settings/sos-dm.sh" "$ROOT_OUT/usr/local/bin/sos-dm"
fi

# Enlaces espejo en /usr/bin para garantizar disponibilidad universal en PATH
for bin_name in sos-store sos-editor sos-centinela-hud sos-update sos-monitor sos-viewer sos-screenshot sos-archive sos-deb sos-backup sos-appimage sos-logs sos-app-menu sos-power-menu sos-power-helper sos-calendar-panel sos-settings sos-login sos-acpid sos-idle-lock sos-dm; do
    ln -sf "/usr/local/bin/$bin_name" "$ROOT_OUT/usr/bin/$bin_name"
done

# 4. Centinela CLI y Watchdog
if [ -f "$REPO_ROOT/centinela/sos" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos" "$ROOT_OUT/usr/bin/sos"
fi
if [ -f "$REPO_ROOT/centinela/sos-watchdog.py" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos-watchdog.py" "$ROOT_OUT/opt/sos/bin/sos-watchdog.py"
fi

# 5. Binarios baseline SSE2 opcionales (llama-server / llama-cli + generic-libs si existen localmente)
if [ -d "$REPO_ROOT/sos-iso/generic-libs" ]; then
    mkdir -p "$ROOT_OUT/usr/lib"
    for glib_item in "$REPO_ROOT/sos-iso/generic-libs/"*; do
        [ -e "$glib_item" ] || continue
        [ "$(basename "$glib_item")" = "bin" ] && continue
        cp -a "$glib_item" "$ROOT_OUT/usr/lib/"
    done
    for lbin in llama-server llama-cli; do
        if [ -f "$REPO_ROOT/sos-iso/generic-libs/bin/$lbin" ]; then
            install -m 755 "$REPO_ROOT/sos-iso/generic-libs/bin/$lbin" "$ROOT_OUT/usr/bin/$lbin"
        fi
    done
fi

# 5B. Pack opcional de kernel y módulos Wi-Fi universales (sos-iso/kernel-pack, generado por tools/build-kernel-wifi-pack.sh)
if [ -f "$REPO_ROOT/sos-iso/kernel-pack/boot/vmlinuz-sos" ] && [ -d "$REPO_ROOT/sos-iso/kernel-pack/usr/lib/modules" ]; then
    echo "  -> Incluyendo kernel y módulos Wi-Fi universales desde sos-iso/kernel-pack..."
    mkdir -p "$ROOT_OUT/boot" "$ROOT_OUT/usr/lib/modules"
    install -m 644 "$REPO_ROOT/sos-iso/kernel-pack/boot/vmlinuz-sos" "$ROOT_OUT/boot/vmlinuz-sos"
    cp -a "$REPO_ROOT/sos-iso/kernel-pack/usr/lib/modules/"* "$ROOT_OUT/usr/lib/modules/"
    if [ -d "$REPO_ROOT/sos-iso/kernel-pack/usr/lib/firmware" ]; then
        mkdir -p "$ROOT_OUT/usr/lib/firmware"
        cp -a "$REPO_ROOT/sos-iso/kernel-pack/usr/lib/firmware/"* "$ROOT_OUT/usr/lib/firmware/"
    fi
fi

# 5C. Regla udev para conmutación automática de antenas Wi-Fi USB ZeroCD
mkdir -p "$ROOT_OUT/etc/udev/rules.d"
cat > "$ROOT_OUT/etc/udev/rules.d/71-sos-usb-wifi-modeswitch.rules" << 'EOF'
ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="sr[0-9]*", RUN+="/usr/local/bin/sos-power-helper usb-wifi-eject"
EOF
cat > "$ROOT_OUT/etc/udev/rules.d/72-sos-usb-automount.rules" << 'EOF'
ACTION=="add", SUBSYSTEM=="block", KERNEL=="sd[a-z]*[0-9]|sd[a-z]|mmcblk[0-9]p[0-9]*", ENV{ID_FS_USAGE}=="filesystem", RUN+="/usr/bin/nsenter -t 1 -m -- /usr/local/bin/sos-power-helper usb-mount %k"
ACTION=="remove", SUBSYSTEM=="block", KERNEL=="sd[a-z]*[0-9]|sd[a-z]|mmcblk[0-9]p[0-9]*", RUN+="/usr/bin/nsenter -t 1 -m -- /usr/local/bin/sos-power-helper usb-umount %k"
EOF

# Lanzador "Expulsar memorias USB"
cat > "$ROOT_OUT/usr/share/applications/sos-usb-eject.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Expulsar memorias USB
Comment=Desmonta con seguridad todos los pendrives y tarjetas montados en /media
Exec=sh -c 'sudo -n /usr/local/bin/sos-power-helper usb-umount all && notify-send "MyKOS SOS" "Ya puedes retirar las memorias USB" || true'
Icon=media-eject
Terminal=false
Categories=System;Utility;
EOF

# 6. Iconos, lanzadores .desktop y asociaciones MIME por defecto para Thunar
ICONS_SRC="$REPO_ROOT/sos-settings/assets/icons"
if [ -d "$ICONS_SRC" ]; then
    for ico in sos-installer.png sos-settings.png sos-store.png sos-editor.png sos-centinela.png sos-update.png sos-monitor.png sos-viewer.png sos-screenshot.png sos-archive.png sos-deb.png sos-backup.png sos-appimage.png sos-logs.png; do
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$ROOT_OUT/usr/share/pixmaps/$ico"
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$ROOT_OUT/usr/share/icons/hicolor/128x128/apps/$ico"
        [ -f "$ICONS_SRC/64x64/$ico" ] && install -m 644 "$ICONS_SRC/64x64/$ico" "$ROOT_OUT/usr/share/icons/hicolor/64x64/apps/$ico"
    done
fi
if [ -f "$REPO_ROOT/sos-settings/assets/mykos-sos.png" ]; then
    install -m 644 "$REPO_ROOT/sos-settings/assets/mykos-sos.png" "$ROOT_OUT/usr/share/pixmaps/mykos-sos.png"
fi
if [ -d "$REPO_ROOT/sos-settings/assets/wallpapers" ]; then
    mkdir -p "$ROOT_OUT/usr/share/backgrounds/sos"
    cp -a "$REPO_ROOT/sos-settings/assets/wallpapers"/*.jpg "$ROOT_OUT/usr/share/backgrounds/sos/" 2>/dev/null || true
fi

cat > "$ROOT_OUT/usr/share/applications/sos-update.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Actualizaciones SOS
GenericName=Actualizador del Sistema
Comment=Actualiza MyKOS SOS online desde GitHub Releases con verificación SHA-256
Exec=/usr/local/bin/sos-update
Icon=/usr/share/pixmaps/sos-update.png
Terminal=false
Categories=System;Settings;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-monitor.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Monitor del Sistema
GenericName=Monitor de Recursos y Servicios
Comment=Gráficas de CPU, RAM, Red, gestor de procesos y servicios SysVinit
Exec=/usr/local/bin/sos-monitor
Icon=/usr/share/pixmaps/sos-monitor.png
Terminal=false
Categories=System;Monitor;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-viewer.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Visor de Imágenes SOS
GenericName=Visor de Imágenes
Comment=Abre fotos, haz zoom, rota y aplica fondos de escritorio
Exec=/usr/local/bin/sos-viewer %f
Icon=/usr/share/pixmaps/sos-viewer.png
Terminal=false
Categories=Graphics;Viewer;
MimeType=image/png;image/jpeg;image/webp;image/bmp;image/gif;image/svg+xml;image/tiff;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-screenshot.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Capturador de Pantalla
GenericName=Captura de Pantalla
Comment=Captura la pantalla completa o recorta un área con el ratón
Exec=/usr/local/bin/sos-screenshot
Icon=/usr/share/pixmaps/sos-screenshot.png
Terminal=false
Categories=Utility;Graphics;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-archive.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Gestor de Comprimidos SOS
GenericName=Gestor de Archivos Comprimidos
Comment=Abre, extrae y crea archivos .zip, .tar.gz, .tar.xz y .tar.zst
Exec=/usr/local/bin/sos-archive %f
Icon=/usr/share/pixmaps/sos-archive.png
Terminal=false
Categories=Utility;Archiving;Compression;
MimeType=application/zip;application/x-tar;application/x-compressed-tar;application/x-xz-compressed-tar;application/x-bzip-compressed-tar;application/x-zstd-compressed-tar;application/gzip;application/x-xz;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-deb.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Instalador de Paquetes .deb
GenericName=Instalador Debian para SOS
Comment=Inspecciona, instala y desinstala paquetes .deb en MyKOS SOS
Exec=/usr/local/bin/sos-deb %f
Icon=/usr/share/pixmaps/sos-deb.png
Terminal=false
Categories=System;PackageManager;
MimeType=application/vnd.debian.binary-package;application/x-deb;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-backup.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Copias de Seguridad SOS
GenericName=Respaldos y Restauración
Comment=Crea snapshots fechados en memorias USB o discos externos y restaura con seguridad
Exec=/usr/local/bin/sos-backup
Icon=/usr/share/pixmaps/sos-backup.png
Terminal=false
Categories=System;Utility;Archiving;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-appimage.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Integrador AppImage SOS
GenericName=Gestor de Aplicaciones AppImage
Comment=Verifica e integra aplicaciones .AppImage en ~/Applications y el menú de inicio
Exec=/usr/local/bin/sos-appimage %f
Icon=/usr/share/pixmaps/sos-appimage.png
Terminal=false
Categories=System;PackageManager;Utility;
MimeType=application/vnd.appimage;application/x-iso9660-appimage;
StartupNotify=true
EOF

cat > "$ROOT_OUT/usr/share/applications/sos-logs.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Registros del Sistema SOS
GenericName=Visor de Logs y Diagnóstico IA
Comment=Inspecciona logs de sesión, energía, OTA y kernel con diagnóstico local de Centinela
Exec=/usr/local/bin/sos-logs
Icon=/usr/share/pixmaps/sos-logs.png
Terminal=false
Categories=System;Monitor;Utility;
StartupNotify=true
EOF

chmod 644 "$ROOT_OUT/usr/share/applications"/sos-*.desktop

cat > "$ROOT_OUT/usr/share/applications/mimeapps.list" << 'EOF'
[Default Applications]
application/vnd.debian.binary-package=sos-deb.desktop
application/x-deb=sos-deb.desktop
application/vnd.appimage=sos-appimage.desktop
application/x-iso9660-appimage=sos-appimage.desktop
application/zip=sos-archive.desktop
application/x-tar=sos-archive.desktop
application/x-compressed-tar=sos-archive.desktop
application/x-xz-compressed-tar=sos-archive.desktop
application/x-bzip-compressed-tar=sos-archive.desktop
application/x-zstd-compressed-tar=sos-archive.desktop
image/png=sos-viewer.desktop
image/jpeg=sos-viewer.desktop
image/webp=sos-viewer.desktop
image/bmp=sos-viewer.desktop
image/gif=sos-viewer.desktop
image/svg+xml=sos-viewer.desktop
text/plain=sos-editor.desktop
application/pdf=firefox.desktop;org.kde.okular.desktop;org.gnome.Evince.desktop;
video/mp4=org.videolan.VLC.desktop;firefox.desktop;
video/x-matroska=org.videolan.VLC.desktop;
video/webm=org.videolan.VLC.desktop;firefox.desktop;
audio/mpeg=org.videolan.VLC.desktop;firefox.desktop;
audio/ogg=org.videolan.VLC.desktop;firefox.desktop;
audio/flac=org.videolan.VLC.desktop;
EOF
chmod 644 "$ROOT_OUT/usr/share/applications/mimeapps.list"

# 7. Hook post-instalación idempotente (permisos, multiarch ldconfig, anclados en menú y tecla Print)
cat > "$STAGE/post-install.sh" << 'EOF'
#!/bin/sh
chmod 755 /usr/local/bin/sos-* /opt/sos/apps/*.py 2>/dev/null || true
# Retirar permisos permisivos heredados en .xinitrc de instalaciones previas
for xrc in /etc/skel/.xinitrc /home/*/.xinitrc; do
    [ -f "$xrc" ] && sed -i -e '/chmod [6]66 \/dev\/dri/d' -e '/xhost +SI:localuser:root/d' "$xrc" 2>/dev/null || true
done
mkdir -p /etc/ld.so.conf.d /var/lib/sos-deb/packages
if [ ! -f /etc/ld.so.conf.d/debian-multiarch.conf ]; then
    printf "/usr/lib/x86_64-linux-gnu\n/usr/local/lib/x86_64-linux-gnu\n" > /etc/ld.so.conf.d/debian-multiarch.conf
fi
command -v ldconfig >/dev/null 2>&1 && ldconfig 2>/dev/null || true

# Regenerar índices de módulos si la actualización incluyó nuevos drivers Wi-Fi del kernel
if [ -d /usr/lib/modules/6.16.1 ] && command -v depmod >/dev/null 2>&1; then
    depmod -a 6.16.1 2>/dev/null || true
fi
command -v udevadm >/dev/null 2>&1 && udevadm control --reload-rules 2>/dev/null || true

# Asegurar auto-desbloqueo RFKILL / USB Wi-Fi ZeroCD al arrancar NetworkManager y aplicarlo en caliente ahora
if [ -f /etc/rc.d/init.d/networkmanager ] && ! grep -q "wifi-recover" /etc/rc.d/init.d/networkmanager; then
    sed -i '/start_daemon \/usr\/sbin\/NetworkManager/i \      timeout 5 /usr/local/bin/sos-power-helper wifi-recover >/dev/null 2>&1 || true' /etc/rc.d/init.d/networkmanager 2>/dev/null || true
fi
[ -x /usr/local/bin/sos-power-helper ] && timeout 5 /usr/local/bin/sos-power-helper wifi-recover >/dev/null 2>&1 || true

# Automontaje USB: marcador en Thunar + montar ahora los USB ya conectados
mkdir -p /media
for bm_dir in /etc/skel/.config/gtk-3.0 /home/*/.config/gtk-3.0; do
    [ -d "$(dirname "$bm_dir")" ] || continue
    mkdir -p "$bm_dir"
    grep -q "file:///media" "$bm_dir/bookmarks" 2>/dev/null || echo "file:///media Memorias USB" >> "$bm_dir/bookmarks"
    owner="$(stat -c %U "$(dirname "$bm_dir")" 2>/dev/null || echo root)"
    chown -R "$owner" "$bm_dir" 2>/dev/null || true
done
[ -x /usr/local/bin/sos-power-helper ] && /usr/local/bin/sos-power-helper usb-scan >/dev/null 2>&1 || true

# Migración OTA v13.0.8: sudoers de energía para grupo wheel + @includedir activo
if [ -f /etc/sudoers ]; then
    chmod 640 /etc/sudoers 2>/dev/null || true
    if grep -Eq '^[[:space:]]*#@includedir[[:space:]]+/etc/sudoers\.d' /etc/sudoers; then
        sed -i -E 's/^[[:space:]]*#(@includedir[[:space:]]+\/etc\/sudoers\.d)/\1/' /etc/sudoers
    elif ! grep -Eq '^[[:space:]]*@includedir[[:space:]]+/etc/sudoers\.d' /etc/sudoers; then
        echo '@includedir /etc/sudoers.d' >> /etc/sudoers
    fi
    chmod 440 /etc/sudoers 2>/dev/null || true
fi
mkdir -p /etc/sudoers.d
cat > /etc/sudoers.d/sos-wheel << 'EOF_WHEEL'
Cmnd_Alias SOS_POWER_CMDS = \
    /usr/local/bin/sos-power-helper poweroff, \
    /usr/local/bin/sos-power-helper reboot, \
    /usr/local/bin/sos-power-helper suspend, \
    /usr/local/bin/sos-power-helper brightness-set [0-9]*, \
    /usr/local/bin/sos-power-helper wifi-recover, \
    /usr/local/bin/sos-power-helper usb-wifi-eject, \
    /usr/local/bin/sos-power-helper usb-mount [a-z0-9]*, \
    /usr/local/bin/sos-power-helper usb-umount [a-z0-9]*, \
    /usr/local/bin/sos-power-helper usb-scan, \
    /usr/local/bin/sos-power-helper verify-user [a-zA-Z0-9_-]*, \
    /sbin/poweroff, /sbin/reboot, /sbin/halt, /sbin/shutdown
%wheel ALL=(ALL:ALL) ALL
%wheel ALL=(root) NOPASSWD: SOS_POWER_CMDS
EOF_WHEEL
chmod 440 /etc/sudoers.d/sos-wheel 2>/dev/null || true

# Migración OTA: zona horaria validada estrictamente y convención RTC UTC
TZ_TARGET="Europe/Madrid"
if [ -f /etc/timezone ]; then
    TZ_CAND="$(tr -d '\r\n ' < /etc/timezone)"
    case "$TZ_CAND" in
        ""|*..*|/*) ;;
        *)
            if printf '%s' "$TZ_CAND" | grep -Eq '^[A-Za-z0-9_+/-]+$' && [ -f "/usr/share/zoneinfo/$TZ_CAND" ]; then
                TZ_TARGET="$TZ_CAND"
            fi
            ;;
    esac
fi
if [ -f "/usr/share/zoneinfo/$TZ_TARGET" ]; then
    CUR_LT="$(readlink -f /etc/localtime 2>/dev/null || true)"
    if [ ! -e /etc/localtime ] || [ "$CUR_LT" != "/usr/share/zoneinfo/$TZ_TARGET" ]; then
        ln -sf "../usr/share/zoneinfo/$TZ_TARGET" /etc/localtime
    fi
    printf '%s\n' "$TZ_TARGET" > /etc/timezone
    chmod 644 /etc/timezone
fi
mkdir -p /etc/sysconfig
if [ ! -f /etc/sysconfig/clock ]; then
    printf 'UTC=1\nCLOCKPARAMS=\n' > /etc/sysconfig/clock
    chmod 644 /etc/sysconfig/clock
fi

# Migración OTA: fusionar nuevas asociaciones MIME por defecto en ~/.config/mimeapps.list de usuarios existentes sin pisar sus preferencias
python3 - << 'PY_MIME' 2>/dev/null || true
import glob
from pathlib import Path

sys_mime = Path("/usr/share/applications/mimeapps.list")
if sys_mime.is_file():
    defaults = {}
    for ln in sys_mime.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if s and not s.startswith("[") and "=" in s:
            k, v = s.split("=", 1)
            defaults[k.strip()] = v.strip()

    for m_str in glob.glob("/home/*/.config/mimeapps.list") + ["/etc/skel/.config/mimeapps.list"]:
        mp = Path(m_str)
        if not mp.is_file() or mp.is_symlink():
            continue
        txt = mp.read_text(encoding="utf-8", errors="replace")
        existing_keys = set()
        lines = txt.splitlines()
        for ln in lines:
            s = ln.strip()
            if s and not s.startswith("[") and "=" in s:
                existing_keys.add(s.split("=", 1)[0].strip())
        missing = [f"{k}={v}" for k, v in defaults.items() if k not in existing_keys]
        if not missing:
            continue
        if "[Default Applications]" not in txt:
            lines.append("[Default Applications]")
            lines.extend(missing)
        else:
            idx = next((i for i, l in enumerate(lines) if l.strip() == "[Default Applications]"), len(lines) - 1)
            lines[idx + 1:idx + 1] = missing
        mp.write_text("\n".join(lines) + "\n", encoding="utf-8")
PY_MIME

# Migración OTA v13.0.8: poner entrada KMS Nativo como predeterminada en /boot/grub/grub.cfg (con backup)
if [ -f /boot/grub/grub.cfg ]; then
    python3 - << 'PY_GRUB' 2>/dev/null || true
import re, shutil
from pathlib import Path

cfg = Path("/boot/grub/grub.cfg")
txt = cfg.read_text(encoding="utf-8", errors="replace")
entries = []
for m in re.finditer(r'menuentry\s+"([^"]+)"\s*\{(.*?)\n\}', txt, re.DOTALL):
    title, body = m.group(1), m.group(2)
    linux_lines = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("linux ")]
    linux_cmd = " ".join(linux_lines)
    is_kms = bool(linux_cmd) and ("nomodeset" not in linux_cmd.split())
    tl = title.lower()
    is_extra = ("sin wi-fi" in tl) or ("1024x768" in tl) or ("verbose" in tl)
    entries.append((is_kms, is_extra))

kms_idx = next((i for i, (k, e) in enumerate(entries) if k and not e), None)
if kms_idx is None:
    kms_idx = next((i for i, (k, _e) in enumerate(entries) if k), None)

if kms_idx is not None:
    bak = Path("/boot/grub/grub.cfg.sos-pre-kms.bak")
    if not bak.exists():
        shutil.copy2(cfg, bak)
    if re.search(r"^\s*set\s+default=\d+", txt, re.MULTILINE):
        new_txt = re.sub(r"^\s*set\s+default=\d+", f"set default={kms_idx}", txt, count=1, flags=re.MULTILINE)
    else:
        new_txt = f"set default={kms_idx}\n" + txt
    if new_txt != txt:
        cfg.write_text(new_txt, encoding="utf-8")
PY_GRUB
fi

# Migración OTA v13.0.8+: servicio SysVinit sos-acpid + limpieza de módulos legado
rm -f /opt/sos/apps/appearance.py /opt/sos/apps/control-center.py /opt/sos/apps/sos-hud.py 2>/dev/null || true
mkdir -p /etc/rc.d/init.d
cat > /etc/rc.d/init.d/sos-acpid << 'EOF_ACPID'
#!/bin/sh
### BEGIN INIT INFO
# Provides:          sos-acpid
# Required-Start:    $local_fs
# Required-Stop:     $local_fs
# Default-Start:     3 4 5
# Default-Stop:      0 1 6
# Short-Description: Daemon ACPI ligero MyKOS SOS (tapa y botón de encendido)
### END INIT INFO

PIDFILE="/run/sos-acpid.pid"
BIN="/usr/local/bin/sos-acpid"

is_running() {
    [ -f "$PIDFILE" ] || return 1
    pid="$(cat "$PIDFILE" 2>/dev/null)"
    [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null
}

case "$1" in
    start)
        if is_running; then
            exit 0
        fi
        rm -f "$PIDFILE" 2>/dev/null || true
        [ -x "$BIN" ] && "$BIN" >/dev/null 2>&1 &
        ;;
    stop)
        if is_running; then
            pid="$(cat "$PIDFILE" 2>/dev/null)"
            kill "$pid" 2>/dev/null || true
            i=0
            while [ $i -lt 10 ] && kill -0 "$pid" 2>/dev/null; do
                i=$((i + 1))
                sleep 0.2
            done
        fi
        rm -f "$PIDFILE" 2>/dev/null || true
        ;;
    restart)
        "$0" stop
        "$0" start
        ;;
    status)
        if is_running; then
            echo "sos-acpid activo (PID $(cat "$PIDFILE"))"
            exit 0
        fi
        echo "sos-acpid detenido"
        exit 3
        ;;
    *)
        echo "Uso: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
exit 0
EOF_ACPID
chmod 755 /etc/rc.d/init.d/sos-acpid 2>/dev/null || true
for rl in 3 4 5; do
    mkdir -p "/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "/etc/rc.d/rc${rl}.d/S85sos-acpid" 2>/dev/null || true
done
for rl in 0 1 6; do
    mkdir -p "/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "/etc/rc.d/rc${rl}.d/K15sos-acpid" 2>/dev/null || true
done
if [ -x /usr/local/bin/sos-acpid ]; then
    /etc/rc.d/init.d/sos-acpid restart 2>/dev/null || true
fi

# Anclar las nuevas utilidades en panel.json de los usuarios existentes sin borrar su personalización
python3 - << 'PY' 2>/dev/null || true
import glob, json
from pathlib import Path

new_apps = [
    "sos-update.desktop",
    "sos-monitor.desktop",
    "sos-backup.desktop",
    "sos-logs.desktop",
    "sos-deb.desktop",
    "sos-appimage.desktop",
    "sos-screenshot.desktop",
    "sos-archive.desktop",
    "sos-viewer.desktop",
]
for p_str in glob.glob("/home/*/.config/mykos-sos/panel.json") + ["/etc/skel/.config/mykos-sos/panel.json"]:
    p = Path(p_str)
    if not p.is_file():
        continue
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        pinned = data.get("pinned_apps", [])
        for a in new_apps:
            if a not in pinned:
                pinned.append(a)
        data["pinned_apps"] = pinned
        p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
PY
exit 0
EOF
chmod 755 "$STAGE/post-install.sh"

# 8. Empaquetar tar.xz determinista (--sort=name + --mtime fijo) y firmar SHA256SUMS con Ed25519
SOURCE_EPOCh="${SOURCE_DATE_EPOCH:-$(git -C "$REPO_ROOT" log -1 --format=%ct 2>/dev/null || date +%s)}"
(cd "$STAGE" && tar --sort=name --mtime="@${SOURCE_EPOCh}" --owner=0 --group=0 --numeric-owner -cJf "$DIST_DIR/$PKG_NAME" rootfs post-install.sh)
cp -a "$REPO_ROOT/tools/bootstrap-sos-update.sh" "$DIST_DIR/bootstrap-sos-update.sh"
chmod 755 "$DIST_DIR/bootstrap-sos-update.sh"
rm -rf "$STAGE"

(cd "$DIST_DIR" && sha256sum "$PKG_NAME" bootstrap-sos-update.sh > SHA256SUMS)

SIGN_KEY="${SOS_SIGNING_KEY:-$HOME/.config/sos-signing/sos-release-ed25519.key}"
PUB_KEY="$REPO_ROOT/tools/sos-release-ed25519.pub"
ASSETS_TO_UPLOAD=("$DIST_DIR/$PKG_NAME" "$DIST_DIR/SHA256SUMS" "$DIST_DIR/bootstrap-sos-update.sh")

if [ -f "$SIGN_KEY" ]; then
    openssl pkeyutl -sign -inkey "$SIGN_KEY" -rawin -in "$DIST_DIR/SHA256SUMS" -out "$DIST_DIR/SHA256SUMS.sig"
    openssl pkeyutl -verify -pubin -inkey "$PUB_KEY" -rawin -in "$DIST_DIR/SHA256SUMS" -sigfile "$DIST_DIR/SHA256SUMS.sig" >/dev/null
    echo "[OK] Firma criptográfica Ed25519 generada y verificada: SHA256SUMS.sig"
    ASSETS_TO_UPLOAD+=("$DIST_DIR/SHA256SUMS.sig")
elif [ "$PUBLISH" = "--publish" ]; then
    echo "[ERROR] No se encontró la clave privada Ed25519 en $SIGN_KEY para firmar la Release." >&2
    exit 1
else
    echo "[WARN] Clave privada Ed25519 no presente ($SIGN_KEY); build local sin SHA256SUMS.sig."
fi

echo "==> Artefactos generados en $DIST_DIR:"
ls -lh "$DIST_DIR"
cat "$DIST_DIR/SHA256SUMS"

if [ "$PUBLISH" = "--publish" ]; then
    NOTES_FILE="${3:-}"
    echo "==> Publicando Release $TAG firmada en GitHub (eskib0/SOS)..."
    if gh release view "$TAG" --repo eskib0/SOS >/dev/null 2>&1; then
        gh release upload "$TAG" "${ASSETS_TO_UPLOAD[@]}" --clobber --repo eskib0/SOS
    else
        if [ -n "$NOTES_FILE" ] && [ -f "$NOTES_FILE" ]; then
            gh release create "$TAG" "${ASSETS_TO_UPLOAD[@]}" \
                --repo eskib0/SOS --title "MyKOS SOS $TAG" --notes-file "$NOTES_FILE"
        else
            gh release create "$TAG" "${ASSETS_TO_UPLOAD[@]}" \
                --repo eskib0/SOS --title "MyKOS SOS $TAG" --generate-notes
        fi
    fi
    echo "[OK] Release $TAG publicada en https://github.com/eskib0/SOS/releases/tag/$TAG"
fi
