#!/bin/bash
# MyKOS SOS — Gestor Ligero de Inicio de Sesión Gráfico (sos-dm)
# Se ejecuta desde /etc/inittab en el sistema instalado en disco:
#   1:2345:respawn:/usr/local/bin/sos-dm
# Arranca un único servidor Xorg como root por ciclo y lanza primero `sos-login`
# y a continuación la sesión XFCE del usuario autenticado sobre el mismo DISPLAY :0
# (sin reiniciar Xorg ni chocar con permisos de consola de Xorg.wrap).

export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="es_ES.UTF-8"

LOG="/var/log/sos-dm.log"
RESULT_FILE="/run/sos-login-user"
SESSION_SH="/run/sos-dm-session.sh"
DM_AUTH="/run/sos-dm.Xauthority"

exec >> "$LOG" 2>&1

mkdir -p -m 1777 /tmp/.ICE-unix /tmp/.X11-unix /tmp 2>/dev/null || true
# Asegurar permisos restringidos al grupo video (0660) en lugar de 0666 abierto a terceros
if getent group video >/dev/null 2>&1; then
    chgrp video /dev/dri/card* /dev/dri/renderD* /dev/fb* 2>/dev/null || true
    chmod 660 /dev/dri/card* /dev/dri/renderD* /dev/fb* 2>/dev/null || true
fi

# Asegurar que udev haya terminado de registrar ratón/teclado USB antes de levantar Xorg
if command -v udevadm >/dev/null 2>&1; then
    udevadm trigger --action=add --subsystem-match=input --subsystem-match=drm --subsystem-match=graphics 2>/dev/null || true
    udevadm settle --timeout=5 2>/dev/null || true
fi

XORG_BIN="/usr/libexec/Xorg"
[ ! -x "$XORG_BIN" ] && XORG_BIN="/usr/bin/Xorg"

cat > "$SESSION_SH" << 'EOS'
#!/bin/bash
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="es_ES.UTF-8"

RESULT_FILE="/run/sos-login-user"
DM_AUTH="/run/sos-dm.Xauthority"

setxkbmap es 2>/dev/null || true
xset s off -dpms 2>/dev/null || true

rm -f "$RESULT_FILE"
/usr/local/bin/sos-login --result-file "$RESULT_FILE"
RC=$?

RESULT_LINE=""
[ -s "$RESULT_FILE" ] && RESULT_LINE="$(head -n 1 "$RESULT_FILE" | tr -d '\r\n')"

if [ "$RESULT_LINE" = "ACTION:POWEROFF" ] || [ "$RC" -eq 10 ] || \
   [ "$RESULT_LINE" = "ACTION:REBOOT" ]   || [ "$RC" -eq 11 ] || \
   [ "$RESULT_LINE" = "ACTION:SUSPEND" ]  || [ "$RC" -eq 12 ]; then
    exit "$RC"
fi

if [[ "$RESULT_LINE" == LOGIN:* ]]; then
    LOGIN_USER="$(printf '%s' "${RESULT_LINE#LOGIN:}" | tr -cd 'a-zA-Z0-9_-')"
    rm -f "$RESULT_FILE"
    if [ -n "$LOGIN_USER" ] && id "$LOGIN_USER" >/dev/null 2>&1; then
        USER_UID="$(id -u "$LOGIN_USER")"
        USER_GID="$(id -g "$LOGIN_USER")"
        USER_HOME="$(getent passwd "$LOGIN_USER" 2>/dev/null | cut -d: -f6)"
        [ -z "$USER_HOME" ] && USER_HOME="/home/$LOGIN_USER"

        # XDG_RUNTIME_DIR seguro en /run/user/$UID (tmpfs root-owned, sin carreras CWE-59 en /tmp)
        mkdir -p -m 0755 /run/user
        RUNTIME_DIR="/run/user/${USER_UID}"
        if [ -L "$RUNTIME_DIR" ]; then
            rm -f "$RUNTIME_DIR"
        fi
        mkdir -p "$RUNTIME_DIR"
        chown -h "${USER_UID}:${USER_GID}" "$RUNTIME_DIR"
        chmod 700 "$RUNTIME_DIR"

        if [ -f "$DM_AUTH" ] && [ -d "$USER_HOME" ] && [ ! -L "$USER_HOME" ]; then
            [ -L "$USER_HOME/.Xauthority" ] && rm -f "$USER_HOME/.Xauthority"
            cp -f --remove-destination "$DM_AUTH" "$USER_HOME/.Xauthority"
            chown -h "${USER_UID}:${USER_GID}" "$USER_HOME/.Xauthority"
            [ ! -L "$USER_HOME/.Xauthority" ] && chmod 600 "$USER_HOME/.Xauthority"
        fi
        if [ -f "$DM_AUTH" ] && [ -d /root ] && [ ! -L /root ]; then
            [ -L /root/.Xauthority ] && rm -f /root/.Xauthority
            cp -f --remove-destination "$DM_AUTH" /root/.Xauthority 2>/dev/null || true
            chmod 600 /root/.Xauthority 2>/dev/null || true
        fi

        # Crear marcador autostartx como el propio usuario sin seguir symlinks en /tmp
        rm -f "/tmp/.sos-autostartx-${USER_UID}" "/tmp/.sos-logout-${USER_UID}"
        su -s /bin/sh "$LOGIN_USER" -c 'umask 077 && : > "$1"' -- "/tmp/.sos-autostartx-${USER_UID}" 2>/dev/null || true

        echo "[sos-dm] Abriendo escritorio XFCE para '${LOGIN_USER}' sobre DISPLAY=${DISPLAY:-:0}..."
        su - "$LOGIN_USER" -c "export DISPLAY='${DISPLAY:-:0}' XAUTHORITY='${USER_HOME}/.Xauthority' XDG_RUNTIME_DIR='${RUNTIME_DIR}'; exec /bin/sh '${USER_HOME}/.xinitrc'"
        echo "[sos-dm] Sesión de '${LOGIN_USER}' finalizada."
    fi
fi
exit 0
EOS
chmod 755 "$SESSION_SH"

FAIL_COUNT=0
LAST_START=0

while true; do
    NOW="$(date +%s)"
    if [ $((NOW - LAST_START)) -lt 5 ]; then
        FAIL_COUNT=$((FAIL_COUNT + 1))
    else
        FAIL_COUNT=0
    fi
    LAST_START="$NOW"

    # Salvavidas: si Xorg falla 4 veces seguidas en <5s, caer a consola tty1 estándar
    if [ "$FAIL_COUNT" -ge 4 ]; then
        echo "[sos-dm] Demasiados fallos seguidos de Xorg; cayendo a agetty en tty1..."
        exec /sbin/agetty --noclear tty1 9600
    fi

    rm -f "$DM_AUTH" "$RESULT_FILE" /tmp/.X0-lock 2>/dev/null || true
    COOKIE=""
    if command -v openssl >/dev/null 2>&1; then
        COOKIE="$(openssl rand -hex 16 2>/dev/null || true)"
    fi
    if [ -z "$COOKIE" ] && [ -r /dev/urandom ]; then
        COOKIE="$(dd if=/dev/urandom bs=16 count=1 2>/dev/null | od -An -tx1 | tr -d ' \n')"
    fi
    if [ "${#COOKIE}" -lt 32 ]; then
        echo "[sos-dm] ERROR CRÍTICO: /dev/urandom no produjo entropía válida para Xauthority; abortando a consola..."
        exec /sbin/agetty --noclear tty1 9600
    fi
    touch "$DM_AUTH"
    chown root:root "$DM_AUTH"
    chmod 600 "$DM_AUTH"
    xauth -f "$DM_AUTH" add :0 . "$COOKIE" 2>/dev/null || true
    chmod 600 "$DM_AUTH"
    export XAUTHORITY="$DM_AUTH"

    echo "[sos-dm] Iniciando servidor Xorg ($XORG_BIN) y pantalla sos-login ($(date))..."
    /usr/bin/xinit "$SESSION_SH" -- "$XORG_BIN" :0 vt1 -keeptty -nolisten tcp -auth "$DM_AUTH"
    RC=$?

    RESULT_LINE=""
    [ -s "$RESULT_FILE" ] && RESULT_LINE="$(head -n 1 "$RESULT_FILE" | tr -d '\r\n')"
    rm -f "$RESULT_FILE"

    if [ "$RESULT_LINE" = "ACTION:POWEROFF" ] || [ "$RC" -eq 10 ]; then
        echo "[sos-dm] Apagando equipo..."
        sync
        /sbin/poweroff || /sbin/shutdown -h now
        sleep 5
        continue
    elif [ "$RESULT_LINE" = "ACTION:REBOOT" ] || [ "$RC" -eq 11 ]; then
        echo "[sos-dm] Reiniciando equipo..."
        sync
        /sbin/reboot || /sbin/shutdown -r now
        sleep 5
        continue
    elif [ "$RESULT_LINE" = "ACTION:SUSPEND" ] || [ "$RC" -eq 12 ]; then
        echo "[sos-dm] Suspendiendo equipo..."
        sync
        if [ -x /usr/local/bin/sos-power-helper ]; then
            /usr/local/bin/sos-power-helper suspend || echo "[sos-dm] Aviso: fallo al suspender"
        elif [ -r /sys/power/state ] && [ -w /sys/power/state ]; then
            if grep -qw mem /sys/power/state; then
                echo mem > /sys/power/state 2>/dev/null || (grep -qw freeze /sys/power/state && echo freeze > /sys/power/state 2>/dev/null) || true
            elif grep -qw freeze /sys/power/state; then
                echo freeze > /sys/power/state 2>/dev/null || true
            fi
        fi
        sleep 1
        continue
    fi

    sleep 1
done
