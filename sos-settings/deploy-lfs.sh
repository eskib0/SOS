#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMG="/home/ruben/MyKOS-lfs/lfs-disk.img"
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
install -m 755 "$SCRIPT_DIR/sos-calendar-panel.py" "$MNT/usr/local/bin/sos-calendar-panel"
install -m 755 "$SCRIPT_DIR/sos-app-menu.py" "$MNT/usr/local/bin/sos-app-menu"

APPS_DIR="/home/ruben/.mykos/workspace/sos-apps"
if [ -f "$APPS_DIR/store.py" ]; then
    mkdir -p "$MNT/opt/sos/apps"
    install -m 755 "$APPS_DIR/store.py" "$MNT/opt/sos/apps/store.py"
fi
if [ -f "$APPS_DIR/editor.py" ]; then
    mkdir -p "$MNT/opt/sos/apps"
    install -m 755 "$APPS_DIR/editor.py" "$MNT/opt/sos/apps/editor.py"
    ln -sf /opt/sos/apps/editor.py "$MNT/usr/local/bin/sos-editor"
    cat > "$MNT/usr/share/applications/sos-editor.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Editor de Texto MyKOS SOS
GenericName=Editor de Texto
Comment=Abre y edita archivos .txt, .md, .sh, .py y configuración
Exec=/usr/local/bin/sos-editor %F
Icon=accessories-text-editor
Terminal=false
Categories=Utility;TextEditor;
MimeType=text/plain;text/markdown;text/x-python;application/x-shellscript;text/x-log;
StartupNotify=true
EOF
    chmod 644 "$MNT/usr/share/applications/sos-editor.desktop"

    mkdir -p "$MNT/etc/xdg" "$MNT/home/ruben/.config"
    for ma in "$MNT/etc/xdg/mimeapps.list" "$MNT/home/ruben/.config/mimeapps.list"; do
        if [ ! -f "$ma" ]; then
            printf "[Default Applications]\ntext/plain=sos-editor.desktop;\n" > "$ma"
        elif ! grep -q "text/plain=" "$ma"; then
            if grep -q "\[Default Applications\]" "$ma"; then
                sed -i '/\[Default Applications\]/a text/plain=sos-editor.desktop;' "$ma"
            else
                printf "\n[Default Applications]\ntext/plain=sos-editor.desktop;\n" >> "$ma"
            fi
        fi
    done
    chown -R 1000:1000 "$MNT/home/ruben/.config" 2>/dev/null || true
fi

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
if [ -d "$MNT/home/ruben" ] && ! grep -q '/usr/local/bin' "$MNT/home/ruben/.bashrc" 2>/dev/null; then
    echo 'export PATH="/usr/local/bin:$PATH"' >> "$MNT/home/ruben/.bashrc"
    chown 1000:1000 "$MNT/home/ruben/.bashrc" 2>/dev/null || true
fi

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

# Logos MyKOS SOS (M pequeña del sistema + banner de arranque)
ASSETS_DIR="$SCRIPT_DIR/assets"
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
