#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CALLER_USER="${SUDO_USER:-${USER:-root}}"
CALLER_HOME="$(getent passwd "$CALLER_USER" 2>/dev/null | cut -d: -f6)"
[ -z "$CALLER_HOME" ] && CALLER_HOME="$HOME"
SOS_LFS_DIR="${SOS_LFS_DIR:-$CALLER_HOME/MyKOS-lfs}"
IMG="${SOS_DISK_IMG:-$SOS_LFS_DIR/lfs-disk.img}"
MNT="/mnt/lfs"

if [ "$(id -u)" -ne 0 ]; then
    echo "Ejecuta este script con sudo: sudo bash $0" >&2
    exit 1
fi

if pgrep -f "qemu-system.*lfs-disk\.img" >/dev/null 2>&1; then
    echo "[ERROR] QEMU sigue abierto usando $IMG." >&2
    echo "Apaga SOS dentro de QEMU primero y vuelve a ejecutar este script." >&2
    exit 1
fi

if [ ! -f "$IMG" ]; then
    echo "[ERROR] No se encuentra la imagen $IMG" >&2
    exit 1
fi

mkdir -p "$MNT"
DID_MOUNT=0
if ! mountpoint -q "$MNT"; then
    mount -o loop "$IMG" "$MNT"
    DID_MOUNT=1
fi

cleanup() {
    sync
    if [ "$DID_MOUNT" -eq 1 ] && mountpoint -q "$MNT"; then
        umount "$MNT"
    fi
}
trap cleanup EXIT

mkdir -p "$MNT/usr/local/bin" "$MNT/usr/share/applications"

install -m 755 "$SCRIPT_DIR/sos-settings.py" "$MNT/usr/local/bin/sos-settings"
install -m 755 "$SCRIPT_DIR/sos-power-menu.py" "$MNT/usr/local/bin/sos-power-menu"
install -m 755 "$SCRIPT_DIR/sos-power-helper.py" "$MNT/usr/local/bin/sos-power-helper"
install -m 755 "$SCRIPT_DIR/sos-calendar-panel.py" "$MNT/usr/local/bin/sos-calendar-panel"
install -m 755 "$SCRIPT_DIR/sos-app-menu.py" "$MNT/usr/local/bin/sos-app-menu"
install -m 755 "$SCRIPT_DIR/sos-login.py" "$MNT/usr/local/bin/sos-login"
install -m 755 "$SCRIPT_DIR/sos-acpid.py" "$MNT/usr/local/bin/sos-acpid"
install -m 755 "$SCRIPT_DIR/sos-idle-lock.py" "$MNT/usr/local/bin/sos-idle-lock"
install -m 755 "$SCRIPT_DIR/sos-dm.sh" "$MNT/usr/local/bin/sos-dm"

# Asegurar @includedir /etc/sudoers.d y regla NOPASSWD de energía para grupo wheel
if [ -f "$MNT/etc/sudoers" ]; then
    chmod 640 "$MNT/etc/sudoers"
    if ! grep -Eq '^[[:space:]]*[@#]includedir[[:space:]]+/etc/sudoers\.d' "$MNT/etc/sudoers"; then
        echo '@includedir /etc/sudoers.d' >> "$MNT/etc/sudoers"
    elif grep -Eq '^[[:space:]]*#@includedir[[:space:]]+/etc/sudoers\.d' "$MNT/etc/sudoers"; then
        sed -i -E 's/^[[:space:]]*#(@includedir[[:space:]]+\/etc\/sudoers\.d)/\1/' "$MNT/etc/sudoers"
    fi
    chmod 440 "$MNT/etc/sudoers"
fi
mkdir -p "$MNT/etc/sudoers.d"
cat > "$MNT/etc/sudoers.d/sos-wheel" << 'EOF'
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
EOF
chmod 440 "$MNT/etc/sudoers.d/sos-wheel"

APPS_DIR="$REPO_ROOT/sos-apps"
mkdir -p "$MNT/opt/sos/apps" "$MNT/opt/sos/bin" "$MNT/usr/bin"
rm -f "$MNT/opt/sos/apps/appearance.py" "$MNT/opt/sos/apps/control-center.py" "$MNT/opt/sos/apps/sos-hud.py"
for app_py in store.py editor.py centinela-hud.py sos-update.py sos-monitor.py sos-viewer.py sos-screenshot.py sos-archive.py sos-deb.py sos-backup.py sos-appimage.py sos-logs.py; do
    if [ -f "$APPS_DIR/$app_py" ]; then
        install -m 755 "$APPS_DIR/$app_py" "$MNT/opt/sos/apps/$app_py"
    fi
done
ln -sf /opt/sos/apps/store.py "$MNT/usr/local/bin/sos-store"
ln -sf /opt/sos/apps/editor.py "$MNT/usr/local/bin/sos-editor"
ln -sf /opt/sos/apps/centinela-hud.py "$MNT/usr/local/bin/sos-centinela-hud"
ln -sf /opt/sos/apps/sos-update.py "$MNT/usr/local/bin/sos-update"
ln -sf /opt/sos/apps/sos-monitor.py "$MNT/usr/local/bin/sos-monitor"
ln -sf /opt/sos/apps/sos-viewer.py "$MNT/usr/local/bin/sos-viewer"
ln -sf /opt/sos/apps/sos-screenshot.py "$MNT/usr/local/bin/sos-screenshot"
ln -sf /opt/sos/apps/sos-archive.py "$MNT/usr/local/bin/sos-archive"
ln -sf /opt/sos/apps/sos-deb.py "$MNT/usr/local/bin/sos-deb"
ln -sf /opt/sos/apps/sos-backup.py "$MNT/usr/local/bin/sos-backup"
ln -sf /opt/sos/apps/sos-appimage.py "$MNT/usr/local/bin/sos-appimage"
ln -sf /opt/sos/apps/sos-logs.py "$MNT/usr/local/bin/sos-logs"

if [ -f "$REPO_ROOT/centinela/sos" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos" "$MNT/usr/bin/sos"
fi
if [ -f "$REPO_ROOT/centinela/sos-watchdog.py" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos-watchdog.py" "$MNT/opt/sos/bin/sos-watchdog.py"
fi

if [ -f "$REPO_ROOT/version.json" ]; then
    install -m 644 "$REPO_ROOT/version.json" "$MNT/etc/sos-version.json"
    SOS_VER="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/version.json'))['version'])" 2>/dev/null || echo "13.0.8")"
    cat > "$MNT/etc/os-release" << EOF
NAME="MyKOS SOS"
VERSION="${SOS_VER} (LFS 12.4)"
ID=sos
VERSION_ID="${SOS_VER}"
PRETTY_NAME="MyKOS SOS ${SOS_VER} (LFS 12.4)"
VERSION_CODENAME="soberano"
EOF
fi

# Servicio SysVinit para sos-acpid (tapa de portátil y botón de encendido)
mkdir -p "$MNT/etc/rc.d/init.d"
cat > "$MNT/etc/rc.d/init.d/sos-acpid" << 'EOF_ACPID'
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
chmod 755 "$MNT/etc/rc.d/init.d/sos-acpid"
for rl in 3 4 5; do
    mkdir -p "$MNT/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "$MNT/etc/rc.d/rc${rl}.d/S85sos-acpid"
done
for rl in 0 1 6; do
    mkdir -p "$MNT/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "$MNT/etc/rc.d/rc${rl}.d/K15sos-acpid"
done

if [ -f "$APPS_DIR/editor.py" ]; then
    cat > "$MNT/usr/share/applications/sos-editor.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Editor de Texto MyKOS SOS
GenericName=Editor de Texto
Comment=Abre y edita archivos .txt, .md, .sh, .py y configuración
Exec=/usr/local/bin/sos-editor %F
Icon=/usr/share/pixmaps/sos-editor.png
Terminal=false
Categories=Utility;TextEditor;
MimeType=text/plain;text/markdown;text/x-python;application/x-shellscript;text/x-log;
StartupNotify=true
EOF
    chmod 644 "$MNT/usr/share/applications/sos-editor.desktop"

    mkdir -p "$MNT/etc/xdg"
    if [ ! -f "$MNT/etc/xdg/mimeapps.list" ]; then
        printf "[Default Applications]\ntext/plain=sos-editor.desktop;\n" > "$MNT/etc/xdg/mimeapps.list"
    fi
fi

cat > "$MNT/usr/share/applications/sos-update.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-monitor.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-viewer.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-screenshot.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-archive.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-deb.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-backup.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-appimage.desktop" << 'EOF'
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

cat > "$MNT/usr/share/applications/sos-logs.desktop" << 'EOF'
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
chmod 644 "$MNT/usr/share/applications"/sos-*.desktop

# Unificar Centro de Control y Apariencia en sos-settings moderno
ln -sf /usr/local/bin/sos-settings "$MNT/usr/local/bin/sos-control-center"
ln -sf /usr/local/bin/sos-settings "$MNT/usr/local/bin/sos-appearance"
rm -f "$MNT/usr/share/applications/sos-control-center.desktop" "$MNT/usr/share/applications/sos-appearance.desktop"

# Exponer comando mykos para usuario normal si apuntaba dentro de /root
if [ -L "$MNT/usr/local/bin/mykos" ] && [[ "$(readlink "$MNT/usr/local/bin/mykos")" == /root/* ]]; then
    for cand in "$MNT/opt/mykos/.venv/bin/mykos" "$MNT/opt/mykos/venv/bin/mykos" "$MNT/opt/mykos/bin/mykos"; do
        if [ -x "$cand" ]; then
            ln -sf "${cand#"$MNT"}" "$MNT/usr/local/bin/mykos"
            break
        fi
    done
fi

# Asegurar /usr/local/bin en PATH para sesiones gráficas y terminales no-login
mkdir -p "$MNT/etc/profile.d"
cat > "$MNT/etc/profile.d/local-bin.sh" << 'EOF'
case ":$PATH:" in
    *:/usr/local/bin:*) ;;
    *) export PATH="/usr/local/bin:$PATH" ;;
esac
EOF
chmod 644 "$MNT/etc/profile.d/local-bin.sh"

cat > "$MNT/usr/share/applications/sos-settings.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Configuración de MyKOS SOS
GenericName=Centro de Configuración
Comment=Ajustes del sistema, apariencia, idioma, red y hardware para MyKOS SOS
Exec=/usr/local/bin/sos-settings
Icon=preferences-system
Terminal=false
Categories=Settings;System;DesktopSettings;X-XFCE;X-XFCE-SettingsDialog;
Keywords=configuracion;settings;idioma;teclado;pantalla;red;apariencia;sonido;usuarios;sos;mykos;
StartupNotify=true
EOF
chmod 644 "$MNT/usr/share/applications/sos-settings.desktop"

cat > "$MNT/usr/share/applications/sos-power-menu.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Menú de Energía MyKOS
GenericName=Apagado y Sesión
Comment=Menú flotante moderno de apagado, reinicio, suspensión y cierre de sesión
Exec=/usr/local/bin/sos-power-menu
Icon=system-shutdown
Terminal=false
Categories=System;Utility;
StartupNotify=false
EOF
chmod 644 "$MNT/usr/share/applications/sos-power-menu.desktop"

cat > "$MNT/usr/share/applications/sos-calendar-panel.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Panel de Reloj y Calendario MyKOS
GenericName=Calendario y Notificaciones
Comment=Centro desplegable de reloj, calendario mensual, notificaciones y estado del sistema
Exec=/usr/local/bin/sos-calendar-panel
Icon=office-calendar
Terminal=false
Categories=Utility;Clock;
StartupNotify=false
EOF
chmod 644 "$MNT/usr/share/applications/sos-calendar-panel.desktop"

cat > "$MNT/usr/share/applications/sos-app-menu.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Menú de Aplicaciones MyKOS
GenericName=Lanzador de Aplicaciones
Comment=Menú de inicio moderno estilo Windows con toque MyKOS SOS
Exec=/usr/local/bin/sos-app-menu
Icon=start-here
Terminal=false
Categories=System;Utility;
StartupNotify=false
EOF
chmod 644 "$MNT/usr/share/applications/sos-app-menu.desktop"

# Logos e iconos propios MyKOS SOS (M pequeña del sistema + iconos de apps + banner de arranque)
ASSETS_DIR="$SCRIPT_DIR/assets"
ICONS_SRC="$ASSETS_DIR/icons"
if [ -d "$ICONS_SRC" ]; then
    mkdir -p "$MNT/usr/share/pixmaps" "$MNT/usr/share/icons/hicolor/128x128/apps" "$MNT/usr/share/icons/hicolor/64x64/apps"
    for ico in sos-installer.png sos-settings.png sos-store.png sos-editor.png sos-centinela.png sos-update.png sos-monitor.png sos-viewer.png sos-screenshot.png sos-archive.png sos-deb.png sos-backup.png sos-appimage.png sos-logs.png; do
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$MNT/usr/share/pixmaps/$ico"
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$MNT/usr/share/icons/hicolor/128x128/apps/$ico"
        [ -f "$ICONS_SRC/64x64/$ico" ] && install -m 644 "$ICONS_SRC/64x64/$ico" "$MNT/usr/share/icons/hicolor/64x64/apps/$ico"
    done
fi
if [ -f "$ASSETS_DIR/mykos-sos.png" ]; then
    mkdir -p "$MNT/usr/share/pixmaps" "$MNT/usr/share/icons/hicolor/256x256/apps"
    install -m 644 "$ASSETS_DIR/mykos-sos.png" "$MNT/usr/share/pixmaps/mykos-sos.png"
    install -m 644 "$ASSETS_DIR/mykos-sos.png" "$MNT/usr/share/icons/hicolor/256x256/apps/mykos-sos.png"
fi
if [ -f "$ASSETS_DIR/mykos-sos-boot.png" ]; then
    mkdir -p "$MNT/usr/share/sos"
    install -m 644 "$ASSETS_DIR/mykos-sos-boot.png" "$MNT/usr/share/sos/mykos-sos-boot.png"
fi

# Pack de iconos Zorin (ZorinBlue-Light / ZorinBlue-Dark + base Zorin)
for ic_theme in Zorin ZorinBlue-Light ZorinBlue-Dark; do
    if [ -d "/usr/share/icons/$ic_theme" ] && [ ! -d "$MNT/usr/share/icons/$ic_theme" ]; then
        echo "[INFO] Copiando tema de iconos $ic_theme..."
        cp -a "/usr/share/icons/$ic_theme" "$MNT/usr/share/icons/"
    fi
done

echo "[OK] Suite MyKOS SOS instalada dentro de $IMG:"
ls -lh "$MNT/usr/local/bin/sos-"*
