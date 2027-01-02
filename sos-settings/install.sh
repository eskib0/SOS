#!/bin/bash
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$(id -u)" -ne 0 ]; then
    echo "Ejecuta este instalador como root (o con sudo/su)." >&2
    exit 1
fi

install -m 755 "$SCRIPT_DIR/sos-settings.py" /usr/local/bin/sos-settings
install -m 755 "$SCRIPT_DIR/sos-power-menu.py" /usr/local/bin/sos-power-menu
install -m 755 "$SCRIPT_DIR/sos-power-helper.py" /usr/local/bin/sos-power-helper
install -m 755 "$SCRIPT_DIR/sos-calendar-panel.py" /usr/local/bin/sos-calendar-panel
install -m 755 "$SCRIPT_DIR/sos-app-menu.py" /usr/local/bin/sos-app-menu
install -m 755 "$SCRIPT_DIR/sos-login.py" /usr/local/bin/sos-login
install -m 755 "$SCRIPT_DIR/sos-acpid.py" /usr/local/bin/sos-acpid
install -m 755 "$SCRIPT_DIR/sos-idle-lock.py" /usr/local/bin/sos-idle-lock
install -m 755 "$SCRIPT_DIR/sos-dm.sh" /usr/local/bin/sos-dm

# Asegurar @includedir /etc/sudoers.d y regla NOPASSWD de energía para grupo wheel
if [ -f /etc/sudoers ]; then
    chmod 640 /etc/sudoers
    if ! grep -Eq '^[[:space:]]*[@#]includedir[[:space:]]+/etc/sudoers\.d' /etc/sudoers; then
        echo '@includedir /etc/sudoers.d' >> /etc/sudoers
    elif grep -Eq '^[[:space:]]*#@includedir[[:space:]]+/etc/sudoers\.d' /etc/sudoers; then
        sed -i -E 's/^[[:space:]]*#(@includedir[[:space:]]+\/etc\/sudoers\.d)/\1/' /etc/sudoers
    fi
    chmod 440 /etc/sudoers
fi
mkdir -p /etc/sudoers.d
cat > /etc/sudoers.d/sos-wheel << 'EOF'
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
chmod 440 /etc/sudoers.d/sos-wheel

# Asegurar que el usuario que invocó sudo pertenece al grupo wheel
if [ -n "${SUDO_USER:-}" ] && [ "${SUDO_USER}" != "root" ] && getent group wheel >/dev/null 2>&1; then
    usermod -aG wheel "$SUDO_USER" 2>/dev/null || true
fi

mkdir -p /usr/share/applications
cat > /usr/share/applications/sos-settings.desktop << 'EOF'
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
chmod 644 /usr/share/applications/sos-settings.desktop

cat > /usr/share/applications/sos-power-menu.desktop << 'EOF'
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
chmod 644 /usr/share/applications/sos-power-menu.desktop

cat > /usr/share/applications/sos-calendar-panel.desktop << 'EOF'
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
chmod 644 /usr/share/applications/sos-calendar-panel.desktop

cat > /usr/share/applications/sos-app-menu.desktop << 'EOF'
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
chmod 644 /usr/share/applications/sos-app-menu.desktop

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database /usr/share/applications 2>/dev/null || true
fi

echo "[OK] MyKOS SOS Settings instalado en /usr/local/bin/sos-settings"
echo "[OK] Menú de energía instalado en /usr/local/bin/sos-power-menu"
echo "[OK] Panel de calendario instalado en /usr/local/bin/sos-calendar-panel"
echo "[OK] Menú de aplicaciones instalado en /usr/local/bin/sos-app-menu"
echo "[OK] Lanzador creado en /usr/share/applications/sos-settings.desktop"
