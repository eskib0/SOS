#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
CALLER_USER="${SUDO_USER:-${USER:-root}}"
CALLER_HOME="$(getent passwd "$CALLER_USER" 2>/dev/null | cut -d: -f6)"
[ -z "$CALLER_HOME" ] && CALLER_HOME="$HOME"
SOS_LFS_DIR="${SOS_LFS_DIR:-$CALLER_HOME/MyKOS-lfs}"

SOS_VERSION="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/version.json'))['version'])" 2>/dev/null || echo "13.0.8")"
IMG="${SOS_DISK_IMG:-$SOS_LFS_DIR/lfs-disk.img}"
KERNEL="${SOS_KERNEL_IMG:-$SOS_LFS_DIR/vmlinuz-sos}"
BOOT_PNG="$REPO_ROOT/sos-settings/assets/mykos-sos-boot.png"
MNT="/mnt/lfs"
WORK="/var/tmp/sos-iso"
ROOTFS="$WORK/rootfs"
INITRD_DIR="$WORK/initramfs"
ISO_DIR="$WORK/iso"
OUT_ISO="$WORK/SOS-12.4-amd64.iso"

if [ "$(id -u)" -ne 0 ]; then
    echo "Ejecuta este script con sudo: sudo bash $0" >&2
    exit 1
fi

if pgrep -f "qemu-system.*lfs-disk\.img" >/dev/null 2>&1; then
    echo "[ERROR] QEMU sigue abierto usando $IMG. Apaga SOS primero." >&2
    exit 1
fi

for tool in mksquashfs grub-mkrescue xorriso mformat cpio gzip; do
    command -v "$tool" >/dev/null 2>&1 || { echo "[ERROR] Falta $tool" >&2; exit 1; }
done

[ -f "$IMG" ] || { echo "[ERROR] No existe $IMG" >&2; exit 1; }
[ -f "$KERNEL" ] || { echo "[ERROR] No existe $KERNEL" >&2; exit 1; }

echo "==> [1/6] Preparando directorio de trabajo en $WORK..."
rm -rf "$WORK"
mkdir -p "$ROOTFS" "$INITRD_DIR" "$ISO_DIR/live" "$ISO_DIR/boot/grub" "$MNT"

DID_MOUNT=0
cleanup() {
    if [ "$DID_MOUNT" -eq 1 ] && mountpoint -q "$MNT"; then
        umount "$MNT" || true
    fi
}
trap cleanup EXIT

if ! mountpoint -q "$MNT"; then
    mount -o loop,ro "$IMG" "$MNT"
    DID_MOUNT=1
fi

echo "==> [2/6] Copiando sistema base desde $IMG (solo lectura)..."
rsync -aHAX --numeric-ids --info=progress2 \
    --exclude='/sources/*' \
    --exclude='/tmp/*' \
    --exclude='/var/tmp/*' \
    --exclude='/var/cache/*' \
    --exclude='/var/log/*' \
    --exclude='/proc/*' \
    --exclude='/sys/*' \
    --exclude='/dev/*' \
    --exclude='/run/*' \
    --exclude='/mnt/*' \
    "$MNT/" "$ROOTFS/"

umount "$MNT"
DID_MOUNT=0

echo "==> [3/6] Sanitizando datos personales y preparando /etc/skel + usuario live 'sos'..."
SKEL="$ROOTFS/etc/skel"
mkdir -p "$SKEL/.config" "$SKEL/Desktop"

for builder_home in "$ROOTFS"/home/*; do
    [ -d "$builder_home" ] || continue
    [ "$(basename "$builder_home")" = "sos" ] && continue
    if [ -d "$builder_home/.config" ]; then
        for cfg in xfce4 gtk-3.0 mykos-sos mimeapps.list; do
            if [ -e "$builder_home/.config/$cfg" ]; then
                cp -a "$builder_home/.config/$cfg" "$SKEL/.config/"
            fi
        done
    fi
    for dotf in .xinitrc .bashrc .bash_profile; do
        if [ -f "$builder_home/$dotf" ]; then
            cp -a "$builder_home/$dotf" "$SKEL/"
        fi
    done
    break
done

# Asegurar /etc/profile completo (PATH con /usr/local/bin y sbin, LANG y carga de /etc/profile.d/*.sh)
cat > "$ROOTFS/etc/profile" << 'EOF'
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="es_ES.UTF-8"
export PKG_CONFIG_PATH="/usr/share/pkgconfig:/usr/lib/pkgconfig:${PKG_CONFIG_PATH:-}"

for script in /etc/profile.d/*.sh ; do
    if [ -r "$script" ] ; then
        . "$script"
    fi
done
unset script
EOF
chmod 644 "$ROOTFS/etc/profile"

cat > "$SKEL/.bashrc" << 'EOF'
export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="es_ES.UTF-8"
EOF
cat > "$SKEL/.bash_profile" << 'EOF'
[ -f /etc/profile ] && . /etc/profile
[ -f "$HOME/.bashrc" ] && . "$HOME/.bashrc"

if [ "$(tty 2>/dev/null)" = "/dev/tty1" ] && [ -z "${DISPLAY:-}" ] && [ ! -f "/tmp/.sos-autostartx-$(id -u)" ]; then
    touch "/tmp/.sos-autostartx-$(id -u)"
    startx
    if [ -f "/tmp/.sos-logout-$(id -u)" ]; then
        rm -f "/tmp/.sos-logout-$(id -u)"
        exit 0
    fi
fi
EOF
chmod 644 "$SKEL/.bashrc" "$SKEL/.bash_profile"

# Asegurar XDG_RUNTIME_DIR seguro (priorizando /run/user/UID creado por sos-dm; fallback /tmp/runtime-UID sin symlinks)
for prof_rt in "$ROOTFS/etc/profile.d/xdg-runtime.sh" "$ROOTFS/etc/profile.d/xdg_runtime.sh"; do
    cat > "$prof_rt" << 'EOF'
if [ -d "/run/user/$(id -u)" ] && [ ! -L "/run/user/$(id -u)" ] && [ -O "/run/user/$(id -u)" ]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
else
    export XDG_RUNTIME_DIR="/tmp/runtime-$(id -u)"
    if [ -L "$XDG_RUNTIME_DIR" ]; then
        rm -f "$XDG_RUNTIME_DIR" 2>/dev/null || true
    fi
    if [ ! -d "$XDG_RUNTIME_DIR" ]; then
        mkdir -p "$XDG_RUNTIME_DIR" 2>/dev/null || true
        chmod 700 "$XDG_RUNTIME_DIR" 2>/dev/null || true
    fi
fi
EOF
done
chmod 755 "$ROOTFS/etc/profile.d/xdg_runtime.sh" "$ROOTFS/etc/profile.d/xdg-runtime.sh"

cat > "$SKEL/.xinitrc" << 'EOF'
#!/bin/sh
LOGFILE="/tmp/xsession-$(id -u).log"
[ -L "$LOGFILE" ] && rm -f "$LOGFILE" 2>/dev/null || true
rm -f "$LOGFILE" 2>/dev/null || true
exec > "$LOGFILE" 2>&1
set -x

export PATH="/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export LANG="es_ES.UTF-8"
if [ -d "/run/user/$(id -u)" ] && [ ! -L "/run/user/$(id -u)" ] && [ -O "/run/user/$(id -u)" ]; then
    export XDG_RUNTIME_DIR="/run/user/$(id -u)"
else
    export XDG_RUNTIME_DIR="/tmp/runtime-$(id -u)"
    [ -L "$XDG_RUNTIME_DIR" ] && rm -f "$XDG_RUNTIME_DIR" 2>/dev/null || true
    mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
fi
export XFSM_VERBOSE=1

# Asegurar cookie X11 privada (0600) sin seguir symlinks
AUTH_SRC="$(ls -t "$HOME"/.serverauth.* "$HOME/.Xauthority" 2>/dev/null | head -n 1)"
if [ -n "$AUTH_SRC" ] && [ -f "$AUTH_SRC" ] && [ ! -L "$AUTH_SRC" ]; then
    if [ "$AUTH_SRC" != "$HOME/.Xauthority" ]; then
        [ -L "$HOME/.Xauthority" ] && rm -f "$HOME/.Xauthority" 2>/dev/null || true
        cp -f --remove-destination "$AUTH_SRC" "$HOME/.Xauthority" 2>/dev/null || true
    fi
    [ ! -L "$HOME/.Xauthority" ] && chmod 600 "$HOME/.Xauthority" 2>/dev/null || true
    export XAUTHORITY="$HOME/.Xauthority"
fi

setxkbmap es 2>/dev/null || true
xset s 600 >/dev/null 2>&1; xset +dpms >/dev/null 2>&1; xset dpms 600 600 600 >/dev/null 2>&1 || true
[ -f "$HOME/.Xresources" ] && xrdb -merge "$HOME/.Xresources"

rm -f "/tmp/.sos-logout-$(id -u)"

exec dbus-launch --exit-with-session /bin/sh -c '
    /usr/local/bin/start-pipewire.sh >/dev/null 2>&1 &
    (sleep 3 && sudo -n /usr/local/bin/sos-power-helper usb-scan >/dev/null 2>&1 || true) &
    /usr/bin/startxfce4
    RC=$?
    echo "[xinitrc] startxfce4 termino con codigo $RC en $(date)"
    # Guardian anti-cierre: si xfwm4 sigue vivo y no fue cierre voluntario, mantener la sesion X11 abierta
    if [ ! -f "/tmp/.sos-logout-$(id -u)" ] && pgrep -u "$(id -u)" -x xfwm4 >/dev/null 2>&1; then
        echo "[xinitrc] Guardian activo: manteniendo sesion grafica sobre xfwm4..."
        while pgrep -u "$(id -u)" -x xfwm4 >/dev/null 2>&1 && [ ! -f "/tmp/.sos-logout-$(id -u)" ]; do
            sleep 2
        done
    fi
'
EOF
chmod 755 "$SKEL/.xinitrc"
chmod 755 "$ROOTFS/etc/xdg/xfce4/xinitrc" 2>/dev/null || true

# Unificar prioridades en xfce4-session.xml a 15 para arranque paralelo instantáneo (evita 5x8s=40s de espera XSMP)
if [ -f "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-session.xml" ]; then
    sed -i -E 's/(name="Client[0-9]_Priority" type="int" value=")[0-9]+(")/\115\2/g' "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-session.xml"
fi

# Sincronizar bibliotecas y binarios compilados para x86-64 genérico (sin AVX-512 ni BMI2 de Ryzen Zen 4)
if [ -d "$SCRIPT_DIR/generic-libs" ]; then
    for glib_item in "$SCRIPT_DIR/generic-libs/"*; do
        [ -e "$glib_item" ] || continue
        [ "$(basename "$glib_item")" = "bin" ] && continue
        cp -a "$glib_item" "$ROOTFS/usr/lib/"
    done
    for lbin in llama-server llama-cli; do
        if [ -f "$SCRIPT_DIR/generic-libs/bin/$lbin" ]; then
            install -m 755 "$SCRIPT_DIR/generic-libs/bin/$lbin" "$ROOTFS/usr/bin/$lbin"
        fi
    done
fi

# Desacoplamiento MyKOS: eliminar symlink roto de Node en la capa base SO
rm -f "$ROOTFS/usr/bin/node"

# Actualizar init.d/sos-llm para arrancar en segundo plano con espera breve (máx 5s) y devolver siempre 0
cat > "$ROOTFS/etc/rc.d/init.d/sos-llm" << 'EOF'
#!/bin/sh
### BEGIN INIT INFO
# Provides:          sos-llm
# Required-Start:    $local_fs $network
# Required-Stop:     $local_fs $network
# Default-Start:     3 4 5
# Default-Stop:      0 1 6
# Short-Description: Motor LLM local Centinela MyKOS SOS (llama-server :8080)
### END INIT INFO

MODEL="/opt/sos/models/qwen2.5-coder-1.5b-instruct-q4_k_m.gguf"
HOST="127.0.0.1"
PORT="8080"
CTX="4096"
THREADS="$(nproc 2>/dev/null || echo 2)"
PIDFILE="/run/sos-llm.pid"
KEYFILE="/run/sos-llm.key"
LOGFILE="/var/log/sos/llama-server.log"

check_health() {
    python3 - "$HOST" "$PORT" "$KEYFILE" << 'PY_HEALTH' 2>/dev/null
import os, sys, urllib.request
host, port, keyf = sys.argv[1], sys.argv[2], sys.argv[3]
hdrs = {}
if os.path.isfile(keyf):
    try:
        tok = open(keyf, encoding="utf-8").read().strip()
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
    except OSError:
        pass
req = urllib.request.Request(f"http://{host}:{port}/health", headers=hdrs)
r = urllib.request.urlopen(req, timeout=1)
sys.exit(0 if r.status == 200 else 1)
PY_HEALTH
}

start() {
    if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then
        echo "sos-llm ya está en marcha (PID $(cat "$PIDFILE"))"
        return 0
    fi
    if [ ! -x /usr/bin/llama-server ] || [ ! -f "$MODEL" ]; then
        echo "ERROR: sos-llm no puede arrancar (falta llama-server o modelo en $MODEL)"
        return 1
    fi
    mkdir -p /var/log/sos /run
    rm -f "$KEYFILE"
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 24 > "$KEYFILE" 2>/dev/null || true
    fi
    if [ ! -s "$KEYFILE" ] && [ -r /dev/urandom ]; then
        dd if=/dev/urandom bs=24 count=1 2>/dev/null | od -An -tx1 | tr -d ' \n' > "$KEYFILE"
        printf '\n' >> "$KEYFILE"
    fi
    if getent group wheel >/dev/null 2>&1; then
        chown root:wheel "$KEYFILE" 2>/dev/null || true
        chmod 640 "$KEYFILE" 2>/dev/null || true
    else
        chmod 600 "$KEYFILE" 2>/dev/null || true
    fi
    API_ARGS=""
    if [ -s "$KEYFILE" ] && /usr/bin/llama-server --help 2>&1 | grep -q -- "--api-key-file"; then
        API_ARGS="--api-key-file $KEYFILE"
    fi
    echo "Arrancando Centinela MyKOS SOS (llama-server en ${HOST}:${PORT})..."
    # shellcheck disable=SC2086
    setsid /usr/bin/llama-server \
        -m "$MODEL" \
        --host "$HOST" \
        --port "$PORT" \
        -t "$THREADS" \
        -c "$CTX" \
        --alias "sos-centinela" \
        $API_ARGS \
        >>"$LOGFILE" 2>&1 < /dev/null &
    echo $! > "$PIDFILE"

    i=0
    while [ $i -lt 5 ]; do
        if check_health; then
            echo "sos-llm listo en http://${HOST}:${PORT} (PID $(cat "$PIDFILE"))"
            return 0
        fi
        if ! kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then
            echo "ERROR: llama-server terminó al arrancar (ver $LOGFILE)"
            rm -f "$PIDFILE"
            return 1
        fi
        i=$((i + 1))
        sleep 1
    done
    echo "sos-llm iniciando en segundo plano (PID $(cat "$PIDFILE"))"
    return 0
}

stop() {
    if [ ! -f "$PIDFILE" ]; then
        echo "sos-llm no está en marcha"
        return 0
    fi
    pid=$(cat "$PIDFILE")
    echo "Deteniendo sos-llm (PID $pid)..."
    kill -TERM "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    i=0
    while [ $i -lt 10 ]; do
        kill -0 "$pid" 2>/dev/null || break
        i=$((i + 1))
        sleep 0.5
    done
    kill -KILL "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
    rm -f "$PIDFILE"
    echo "sos-llm detenido"
    return 0
}

status() {
    if [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE" 2>/dev/null)" 2>/dev/null; then
        echo "sos-llm activo (PID $(cat "$PIDFILE"))"
        return 0
    fi
    echo "sos-llm detenido"
    return 3
}

case "$1" in
    start)   start ;;
    stop)    stop ;;
    restart) stop; start ;;
    status)  status ;;
    *)       echo "Uso: $0 {start|stop|restart|status}"; exit 1 ;;
esac
exit $?
EOF
chmod 755 "$ROOTFS/etc/rc.d/init.d/sos-llm"

# Enlaces de runlevel para sos-llm y sos-watchdog (limpiando enlaces heredados duplicados como S90sos-llm / K10sos-llm)
rm -f "$ROOTFS"/etc/rc.d/rc*.d/[SK]*sos-llm \
      "$ROOTFS"/etc/rc.d/rc*.d/[SK]*sos-watchdog \
      "$ROOTFS"/etc/rc*.d/[SK]*sos-llm \
      "$ROOTFS"/etc/rc*.d/[SK]*sos-watchdog 2>/dev/null || true
for rl in 3 4 5; do
    mkdir -p "$ROOTFS/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-llm "$ROOTFS/etc/rc.d/rc${rl}.d/S98sos-llm"
    if [ -x "$ROOTFS/etc/rc.d/init.d/sos-watchdog" ]; then
        ln -sf ../init.d/sos-watchdog "$ROOTFS/etc/rc.d/rc${rl}.d/S99sos-watchdog"
    fi
done
for rl in 0 1 6; do
    mkdir -p "$ROOTFS/etc/rc.d/rc${rl}.d"
    if [ -x "$ROOTFS/etc/rc.d/init.d/sos-watchdog" ]; then
        ln -sf ../init.d/sos-watchdog "$ROOTFS/etc/rc.d/rc${rl}.d/K04sos-watchdog"
    fi
    ln -sf ../init.d/sos-llm "$ROOTFS/etc/rc.d/rc${rl}.d/K05sos-llm"
done

# Copiar el modelo del Centinela a /opt/sos/models (fuente: $SOS_LFS_DIR/models, con verificación SHA-256)
SOS_MODEL_NAME="${SOS_MODEL_NAME:-qwen2.5-coder-1.5b-instruct-q4_k_m.gguf}"
SOS_MODEL_DIR="${SOS_MODEL_DIR:-$SOS_LFS_DIR/models}"
SOS_MODEL_SRC="$SOS_MODEL_DIR/$SOS_MODEL_NAME"
mkdir -p "$ROOTFS/opt/sos/models"
if [ -f "$SOS_MODEL_SRC" ]; then
    if [ ! -f "$ROOTFS/opt/sos/models/$SOS_MODEL_NAME" ] || \
       ! cmp -s "$SOS_MODEL_SRC" "$ROOTFS/opt/sos/models/$SOS_MODEL_NAME"; then
        install -m 644 "$SOS_MODEL_SRC" "$ROOTFS/opt/sos/models/$SOS_MODEL_NAME"
    fi
    (cd "$SOS_MODEL_DIR" && sha256sum -c --ignore-missing SHA256SUMS) || { echo "ERROR: SHA-256 del modelo incorrecto"; exit 1; }
else
    echo "ERROR: falta el modelo $SOS_MODEL_SRC; la ISO no tendría Centinela"
    exit 1
fi

# Sincronizar aplicaciones de sos-apps (/opt/sos/apps/)
mkdir -p "$ROOTFS/opt/sos/apps" "$ROOTFS/usr/local/bin"
for app_py in store.py editor.py centinela-hud.py sos-update.py sos-monitor.py sos-viewer.py sos-screenshot.py sos-archive.py sos-deb.py sos-backup.py sos-appimage.py sos-logs.py; do
    if [ -f "$REPO_ROOT/sos-apps/$app_py" ]; then
        install -m 755 "$REPO_ROOT/sos-apps/$app_py" "$ROOTFS/opt/sos/apps/$app_py"
    fi
done
rm -f "$ROOTFS/opt/sos/apps/appearance.py" "$ROOTFS/opt/sos/apps/control-center.py" "$ROOTFS/opt/sos/apps/sos-hud.py"
ln -sf /opt/sos/apps/store.py "$ROOTFS/usr/local/bin/sos-store"
ln -sf /opt/sos/apps/editor.py "$ROOTFS/usr/local/bin/sos-editor"
ln -sf /opt/sos/apps/centinela-hud.py "$ROOTFS/usr/local/bin/sos-centinela-hud"
ln -sf /opt/sos/apps/sos-update.py "$ROOTFS/usr/local/bin/sos-update"
ln -sf /opt/sos/apps/sos-monitor.py "$ROOTFS/usr/local/bin/sos-monitor"
ln -sf /opt/sos/apps/sos-viewer.py "$ROOTFS/usr/local/bin/sos-viewer"
ln -sf /opt/sos/apps/sos-screenshot.py "$ROOTFS/usr/local/bin/sos-screenshot"
ln -sf /opt/sos/apps/sos-archive.py "$ROOTFS/usr/local/bin/sos-archive"
ln -sf /opt/sos/apps/sos-deb.py "$ROOTFS/usr/local/bin/sos-deb"
ln -sf /opt/sos/apps/sos-backup.py "$ROOTFS/usr/local/bin/sos-backup"
ln -sf /opt/sos/apps/sos-appimage.py "$ROOTFS/usr/local/bin/sos-appimage"
ln -sf /opt/sos/apps/sos-logs.py "$ROOTFS/usr/local/bin/sos-logs"
if [ -f "$REPO_ROOT/version.json" ]; then
    install -m 644 "$REPO_ROOT/version.json" "$ROOTFS/etc/sos-version.json"
fi

# Sincronizar todas las aplicaciones de sos-settings actualizadas desde el repositorio (incluido sos-login, sos-power-helper, sos-acpid, sos-idle-lock y sos-dm)
for app_name in sos-app-menu sos-power-menu sos-power-helper sos-calendar-panel sos-settings sos-login sos-acpid sos-idle-lock; do
    if [ -f "$REPO_ROOT/sos-settings/${app_name}.py" ]; then
        install -m 755 "$REPO_ROOT/sos-settings/${app_name}.py" "$ROOTFS/usr/local/bin/${app_name}"
    fi
done
if [ -f "$REPO_ROOT/sos-settings/sos-dm.sh" ]; then
    install -m 755 "$REPO_ROOT/sos-settings/sos-dm.sh" "$ROOTFS/usr/local/bin/sos-dm"
fi

# Servicio SysVinit para sos-acpid (tapa de portátil y botón de encendido)
mkdir -p "$ROOTFS/etc/rc.d/init.d"
cat > "$ROOTFS/etc/rc.d/init.d/sos-acpid" << 'EOF_ACPID'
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
chmod 755 "$ROOTFS/etc/rc.d/init.d/sos-acpid"
for rl in 3 4 5; do
    mkdir -p "$ROOTFS/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "$ROOTFS/etc/rc.d/rc${rl}.d/S85sos-acpid"
done
for rl in 0 1 6; do
    mkdir -p "$ROOTFS/etc/rc.d/rc${rl}.d"
    ln -sf ../init.d/sos-acpid "$ROOTFS/etc/rc.d/rc${rl}.d/K15sos-acpid"
done
if [ -f "$REPO_ROOT/centinela/sos" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos" "$ROOTFS/usr/bin/sos"
fi
if [ -f "$REPO_ROOT/centinela/sos-watchdog.py" ]; then
    mkdir -p "$ROOTFS/opt/sos/bin"
    install -m 755 "$REPO_ROOT/centinela/sos-watchdog.py" "$ROOTFS/opt/sos/bin/sos-watchdog.py"
fi

# Asegurar herramientas esenciales para sos-installer (mkfs.vfat/mkfs.fat, unsquashfs multihilo + liblzo2, GRUB UEFI x86_64-efi + BOOTX64.EFI standalone)
for fat_src in /usr/sbin/mkfs.fat /sbin/mkfs.fat; do
    if [ -x "$fat_src" ]; then
        rm -f "$ROOTFS/usr/sbin/mkfs.fat" "$ROOTFS/usr/sbin/mkfs.vfat"
        install -m 755 "$fat_src" "$ROOTFS/usr/sbin/mkfs.fat"
        ln -sf mkfs.fat "$ROOTFS/usr/sbin/mkfs.vfat"
        break
    fi
done
if [ -x /usr/bin/unsquashfs ] && [ ! -x "$ROOTFS/usr/bin/unsquashfs" ]; then
    install -m 755 /usr/bin/unsquashfs "$ROOTFS/usr/bin/unsquashfs"
fi
for lzo_src in /lib/x86_64-linux-gnu/liblzo2.so.2 /usr/lib/x86_64-linux-gnu/liblzo2.so.2 /usr/lib/liblzo2.so.2; do
    if [ -e "$lzo_src" ] && [ ! -e "$ROOTFS/usr/lib/liblzo2.so.2" ]; then
        cp -L "$lzo_src" "$ROOTFS/usr/lib/liblzo2.so.2"
        chmod 755 "$ROOTFS/usr/lib/liblzo2.so.2"
        break
    fi
done

# Purgar los ~34.500 objetos OSTree residuales de pruebas Flatpak (org.gnome.Calculator / 2.7 GB) conservando el remoto Flathub y sus claves GPG listos para sos-store
if [ -d "$ROOTFS/var/lib/flatpak" ]; then
    rm -rf "$ROOTFS/var/lib/flatpak/app" \
           "$ROOTFS/var/lib/flatpak/runtime" \
           "$ROOTFS/var/lib/flatpak/exports" \
           "$ROOTFS/var/lib/flatpak/appstream" \
           "$ROOTFS/var/lib/flatpak/repo/objects" \
           "$ROOTFS/var/lib/flatpak/repo/state" \
           "$ROOTFS/var/lib/flatpak/repo/tmp" \
           "$ROOTFS/var/lib/flatpak/repo/refs/heads"/* \
           "$ROOTFS/var/lib/flatpak/repo/refs/remotes"/* 2>/dev/null || true
    mkdir -p "$ROOTFS/var/lib/flatpak/repo/objects" \
             "$ROOTFS/var/lib/flatpak/repo/tmp" \
             "$ROOTFS/var/lib/flatpak/repo/state" \
             "$ROOTFS/var/lib/flatpak/repo/refs/heads" \
             "$ROOTFS/var/lib/flatpak/repo/refs/mirrors" \
             "$ROOTFS/var/lib/flatpak/repo/refs/remotes" \
             "$ROOTFS/var/lib/flatpak/exports/share/applications" \
             "$ROOTFS/var/lib/flatpak/exports/share/icons"
fi
if [ -d /usr/lib/grub/x86_64-efi ] && [ ! -d "$ROOTFS/usr/lib/grub/x86_64-efi" ]; then
    mkdir -p "$ROOTFS/usr/lib/grub"
    cp -a /usr/lib/grub/x86_64-efi "$ROOTFS/usr/lib/grub/"
fi
if [ -f /usr/share/grub/unicode.pf2 ]; then
    mkdir -p "$ROOTFS/usr/share/grub" "$ROOTFS/boot/grub/fonts"
    cp -f /usr/share/grub/unicode.pf2 "$ROOTFS/usr/share/grub/unicode.pf2"
    cp -f /usr/share/grub/unicode.pf2 "$ROOTFS/boot/grub/fonts/unicode.pf2"
fi

# Permitir startx desde cualquier usuario/TTY (Xwrapper.config) y cursor software en nouveau KMS (NVIDIA GT 730)
mkdir -p "$ROOTFS/etc/X11/xorg.conf.d"
cat > "$ROOTFS/etc/X11/Xwrapper.config" << 'EOF_XWRAP'
allowed_users = anybody
needs_root_rights = auto
EOF_XWRAP
cat > "$ROOTFS/etc/X11/xorg.conf.d/20-nouveau-swcursor.conf" << 'EOF_NV_SWC'
Section "OutputClass"
    Identifier "Nouveau SWCursor"
    MatchDriver "nouveau"
    Driver "modesetting"
    Option "SWcursor" "true"
EndSection
EOF_NV_SWC
if command -v grub-mkstandalone >/dev/null 2>&1; then
    mkdir -p "$ROOTFS/usr/share/sos" "$WORK/efi-embed"
    cat > "$WORK/efi-embed/grub.cfg" << 'EOF_EFI_CFG'
search --no-floppy --label --set=root SOSROOT
if [ -f ($root)/boot/grub/grub.cfg ]; then
    export root
    configfile ($root)/boot/grub/grub.cfg
fi
search --no-floppy --file --set=root /boot/vmlinuz-sos
export root
configfile ($root)/boot/grub/grub.cfg
EOF_EFI_CFG
    if [ -f /usr/share/grub/unicode.pf2 ]; then
        grub-mkstandalone -O x86_64-efi -o "$ROOTFS/usr/share/sos/BOOTX64.EFI" \
            "boot/grub/grub.cfg=$WORK/efi-embed/grub.cfg" \
            "boot/grub/fonts/unicode.pf2=/usr/share/grub/unicode.pf2" || true
    else
        grub-mkstandalone -O x86_64-efi -o "$ROOTFS/usr/share/sos/BOOTX64.EFI" \
            "boot/grub/grub.cfg=$WORK/efi-embed/grub.cfg" || true
    fi
fi

# Reconstruir barra de aplicaciones inferior XFCE limpia, centrada/ancho completo y con enlaces útiles
rm -rf "$SKEL/.config/xfce4/panel"
mkdir -p "$SKEL/.config/xfce4/panel" \
         "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml" \
         "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml"

mkdir -p "$SKEL/.config/xfce4/panel/launcher-1"
cat > "$SKEL/.config/xfce4/panel/launcher-1/sos-app-menu.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=MyKOS SOS
Comment=Menú de aplicaciones de MyKOS SOS
Exec=/usr/local/bin/sos-app-menu
Icon=/usr/share/pixmaps/mykos-sos.png
Terminal=false
StartupNotify=false
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-10"
cat > "$SKEL/.config/xfce4/panel/launcher-10/thunar.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Archivos
Comment=Gestor de archivos Thunar
Exec=thunar %F
Icon=org.xfce.thunar
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-11"
cat > "$SKEL/.config/xfce4/panel/launcher-11/xfce4-terminal.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Terminal
Comment=Emulador de terminal
Exec=xfce4-terminal
Icon=org.xfce.terminal
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-12"
cat > "$SKEL/.config/xfce4/panel/launcher-12/firefox.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Firefox
Comment=Navegador web Firefox
Exec=/usr/bin/firefox %u
Icon=/opt/firefox/browser/chrome/icons/default/default128.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-13"
cat > "$SKEL/.config/xfce4/panel/launcher-13/sos-store.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Tienda MyKOS SOS
Comment=Aplicaciones y capa MyKOS
Exec=/usr/local/bin/sos-store
Icon=/usr/share/pixmaps/sos-store.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-14"
cat > "$SKEL/.config/xfce4/panel/launcher-14/sos-editor.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Editor SOS
Comment=Editor de texto y código
Exec=/usr/local/bin/sos-editor
Icon=/usr/share/pixmaps/sos-editor.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-15"
cat > "$SKEL/.config/xfce4/panel/launcher-15/sos-centinela-hud.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Centinela IA
Comment=Asistente local Centinela
Exec=/usr/local/bin/sos-centinela-hud
Icon=/usr/share/pixmaps/sos-centinela.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-16"
cat > "$SKEL/.config/xfce4/panel/launcher-16/sos-settings.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Configuración
Comment=Ajustes del sistema MyKOS SOS
Exec=/usr/local/bin/sos-settings
Icon=/usr/share/pixmaps/sos-settings.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-17"
cat > "$SKEL/.config/xfce4/panel/launcher-17/sos-installer.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Instalar MyKOS SOS
Comment=Instala MyKOS SOS en disco
Exec=/usr/local/bin/sos-installer
Icon=/usr/share/pixmaps/sos-installer.png
Terminal=false
StartupNotify=true
EOF

mkdir -p "$SKEL/.config/xfce4/panel/launcher-8"
cat > "$SKEL/.config/xfce4/panel/launcher-8/sos-power-menu.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Energía
Comment=Apagar, reiniciar o cerrar sesión
Exec=/usr/local/bin/sos-power-menu
Icon=xfsm-shutdown
Terminal=false
StartupNotify=false
EOF

cat > "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-panel" version="1.0">
  <property name="configver" type="int" value="2"/>
  <property name="panels" type="array">
    <value type="int" value="1"/>
    <property name="dark-mode" type="bool" value="true"/>
    <property name="panel-1" type="empty">
      <property name="position" type="string" value="p=8;x=0;y=0"/>
      <property name="length" type="double" value="100"/>
      <property name="length-adjust" type="bool" value="true"/>
      <property name="position-locked" type="bool" value="true"/>
      <property name="icon-size" type="uint" value="26"/>
      <property name="size" type="uint" value="44"/>
      <property name="mode" type="uint" value="0"/>
      <property name="autohide-behavior" type="uint" value="0"/>
      <property name="enable-struts" type="bool" value="true"/>
      <property name="background-style" type="uint" value="1"/>
      <property name="background-rgba" type="array">
        <value type="double" value="0.043"/>
        <value type="double" value="0.071"/>
        <value type="double" value="0.125"/>
        <value type="double" value="0.94"/>
      </property>
      <property name="plugin-ids" type="array">
        <value type="int" value="1"/>
        <value type="int" value="2"/>
        <value type="int" value="10"/>
        <value type="int" value="11"/>
        <value type="int" value="12"/>
        <value type="int" value="13"/>
        <value type="int" value="14"/>
        <value type="int" value="15"/>
        <value type="int" value="16"/>
        <value type="int" value="17"/>
        <value type="int" value="3"/>
        <value type="int" value="4"/>
        <value type="int" value="5"/>
        <value type="int" value="6"/>
        <value type="int" value="7"/>
        <value type="int" value="27"/>
        <value type="int" value="8"/>
      </property>
    </property>
  </property>
  <property name="plugins" type="empty">
    <property name="plugin-1" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-app-menu.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-2" type="string" value="separator">
      <property name="style" type="uint" value="1"/>
    </property>
    <property name="plugin-10" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="thunar.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-11" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="xfce4-terminal.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-12" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="firefox.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-13" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-store.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-14" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-editor.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-15" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-centinela-hud.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-16" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-settings.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-17" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-installer.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
    <property name="plugin-3" type="string" value="separator">
      <property name="style" type="uint" value="1"/>
    </property>
    <property name="plugin-4" type="string" value="tasklist">
      <property name="sort-order" type="uint" value="3"/>
      <property name="show-labels" type="bool" value="true"/>
      <property name="flat-buttons" type="bool" value="true"/>
      <property name="show-handle" type="bool" value="false"/>
      <property name="grouping" type="uint" value="1"/>
    </property>
    <property name="plugin-5" type="string" value="separator">
      <property name="style" type="uint" value="0"/>
      <property name="expand" type="bool" value="true"/>
    </property>
    <property name="plugin-6" type="string" value="systray">
      <property name="square-icons" type="bool" value="true"/>
      <property name="icon-size" type="int" value="20"/>
    </property>
    <property name="plugin-7" type="string" value="separator">
      <property name="style" type="uint" value="1"/>
    </property>
    <property name="plugin-27" type="string" value="clock">
      <property name="mode" type="uint" value="2"/>
      <property name="digital-layout" type="uint" value="1"/>
      <property name="digital-time-format" type="string" value="%H:%M"/>
      <property name="digital-date-format" type="string" value="%d/%m/%Y"/>
      <property name="command" type="string" value="/usr/local/bin/sos-calendar-panel"/>
    </property>
    <property name="plugin-8" type="string" value="launcher">
      <property name="items" type="array"><value type="string" value="sos-power-menu.desktop"/></property>
      <property name="show-label" type="bool" value="false"/>
    </property>
  </property>
</channel>
EOF
cp -a "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml" \
      "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-panel.xml"

# Limpiar líneas 'Path=' vacías en los lanzadores del sistema
find "$SKEL/.config/xfce4/panel" "$ROOTFS/usr/share/applications" -name "*.desktop" \
    -exec sed -i -e '/^Path=[[:space:]]*$/d' -e 's/^Name=ruben$/Name=Energía/' {} + 2>/dev/null || true

# Asegurar que todas las aplicaciones propias y principales estén ancladas en el menú de inicio
mkdir -p "$SKEL/.config/mykos-sos"
cat > "$SKEL/.config/mykos-sos/panel.json" << 'EOF'
{
  "accent_color": "#15a6f0",
  "menu_style": "win_mykos",
  "pinned_apps": [
    "sos-installer.desktop",
    "sos-settings.desktop",
    "sos-update.desktop",
    "sos-monitor.desktop",
    "sos-store.desktop",
    "sos-deb.desktop",
    "sos-editor.desktop",
    "sos-centinela-hud.desktop",
    "sos-screenshot.desktop",
    "sos-archive.desktop",
    "sos-viewer.desktop",
    "xfce4-terminal.desktop",
    "thunar.desktop",
    "firefox.desktop",
    "xfce-settings-manager.desktop",
    "xfce-display-settings.desktop",
    "xfce-ui-settings.desktop",
    "xterm.desktop"
  ],
  "recent_apps": [
    "sos-installer.desktop",
    "sos-settings.desktop",
    "sos-store.desktop",
    "sos-editor.desktop",
    "sos-centinela-hud.desktop",
    "xfce4-terminal.desktop"
  ],
  "app_menu_mode": "icon_mykos",
  "power_mode": "icon_user",
  "power_pos": "before_clock",
  "power_options": {
    "lock": true,
    "logout": true,
    "suspend": true,
    "restart": true,
    "shutdown": true
  },
  "panel_style": {
    "radius": 10,
    "border_width": 0,
    "border_mode": "subtle_light",
    "border_color": "#ffffff",
    "margin": 16
  },
  "clock_style": "two_line"
}
EOF

# Evitar lanzamientos duplicados en /etc/xdg/autostart (pipewire ya se lanza en sesión y xfsettingsd en Failsafe)
rm -f "$ROOTFS/etc/xdg/autostart/pipewire-stack.desktop" \
      "$ROOTFS/etc/xdg/autostart/xfsettingsd.desktop" \
      "$ROOTFS/etc/xdg/autostart/pipewire.desktop"

# Configurar /etc/sysconfig/createfiles para crear /tmp/.ICE-unix y /tmp/.X11-unix al arrancar
cat > "$ROOTFS/etc/sysconfig/createfiles" << 'EOF'
/tmp/.ICE-unix dir 1777 root root
/tmp/.X11-unix dir 1777 root root
EOF

# Regla udev para permisos de /dev/dri/card* y /dev/fb* para grupo video + auto-conmutación de antenas Wi-Fi USB ZeroCD
mkdir -p "$ROOTFS/etc/udev/rules.d"
cat > "$ROOTFS/etc/udev/rules.d/50-sos-permissions.rules" << 'EOF'
SUBSYSTEM=="drm", KERNEL=="card*|renderD*|controlD*", GROUP="video", MODE="0660"
SUBSYSTEM=="graphics", KERNEL=="fb*", GROUP="video", MODE="0660"
EOF
cat > "$ROOTFS/etc/udev/rules.d/71-sos-usb-wifi-modeswitch.rules" << 'EOF'
ACTION=="add|change", SUBSYSTEM=="block", KERNEL=="sr[0-9]*", RUN+="/usr/local/bin/sos-power-helper usb-wifi-eject"
EOF
# Automontaje de pendrives/tarjetas USB en /media/<usuario>/<etiqueta> (usando nsenter al mount namespace de PID 1)
cat > "$ROOTFS/etc/udev/rules.d/72-sos-usb-automount.rules" << 'EOF'
ACTION=="add", SUBSYSTEM=="block", KERNEL=="sd[a-z]*[0-9]|sd[a-z]|mmcblk[0-9]p[0-9]*", ENV{ID_FS_USAGE}=="filesystem", RUN+="/usr/bin/nsenter -t 1 -m -- /usr/local/bin/sos-power-helper usb-mount %k"
ACTION=="remove", SUBSYSTEM=="block", KERNEL=="sd[a-z]*[0-9]|sd[a-z]|mmcblk[0-9]p[0-9]*", RUN+="/usr/bin/nsenter -t 1 -m -- /usr/local/bin/sos-power-helper usb-umount %k"
EOF
mkdir -p "$ROOTFS/media" "$SKEL/.config/gtk-3.0"
grep -q "file:///media" "$SKEL/.config/gtk-3.0/bookmarks" 2>/dev/null || echo "file:///media Memorias USB" >> "$SKEL/.config/gtk-3.0/bookmarks"

cat > "$ROOTFS/usr/share/applications/sos-usb-eject.desktop" << 'EOF'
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
chmod 644 "$ROOTFS/usr/share/applications/sos-usb-eject.desktop"

# Desbloquear RFKILL (incluyendo el falso hard-block de ideapad_laptop en Lenovo B590) antes de arrancar NetworkManager
if [ -f "$ROOTFS/etc/rc.d/init.d/networkmanager" ] && ! grep -q "wifi-recover" "$ROOTFS/etc/rc.d/init.d/networkmanager"; then
    sed -i '/start_daemon \/usr\/sbin\/NetworkManager/i \      timeout 5 /usr/local/bin/sos-power-helper wifi-recover >/dev/null 2>&1 || true' "$ROOTFS/etc/rc.d/init.d/networkmanager" || true
fi

# Instalar soporte de teclado español (loadkeys + es.kmap.gz) y fuente grande TTY (sos-big.psf.gz)
for kbin in loadkeys setfont kbd_mode openvt dumpkeys; do
    if [ -x "/usr/bin/$kbin" ] && [ ! -x "$ROOTFS/usr/bin/$kbin" ]; then
        cp -L "/usr/bin/$kbin" "$ROOTFS/usr/bin/$kbin"
        chmod 755 "$ROOTFS/usr/bin/$kbin"
    fi
done
if [ -f "/etc/console-setup/cached_UTF-8_del.kmap.gz" ]; then
    mkdir -p "$ROOTFS/usr/share/keymaps"
    cp -L "/etc/console-setup/cached_UTF-8_del.kmap.gz" "$ROOTFS/usr/share/keymaps/es.kmap.gz"
    ln -sf es.kmap.gz "$ROOTFS/usr/share/keymaps/es.map.gz"
fi
mkdir -p "$ROOTFS/usr/share/consolefonts"
for cfont in /usr/share/consolefonts/Lat15-TerminusBold28x14.psf.gz \
             /usr/share/consolefonts/Lat15-TerminusBold24x12.psf.gz \
             /usr/share/consolefonts/Uni2-TerminusBold24x12.psf.gz; do
    if [ -f "$cfont" ]; then
        cp -L "$cfont" "$ROOTFS/usr/share/consolefonts/sos-big.psf.gz"
        chmod 644 "$ROOTFS/usr/share/consolefonts/sos-big.psf.gz"
        break
    fi
done
cat > "$ROOTFS/etc/rc.d/init.d/console" << 'EOF'
#!/bin/sh
case "$1" in
    start)
        if [ -x /usr/bin/setfont ] && [ -f /usr/share/consolefonts/sos-big.psf.gz ]; then
            echo "  *   Configurando fuente grande TTY (sos-big)..."
            /usr/bin/setfont /usr/share/consolefonts/sos-big.psf.gz >/dev/null 2>&1 || true
        fi
        if [ -x /usr/bin/loadkeys ] && [ -f /usr/share/keymaps/es.kmap.gz ]; then
            echo "  *   Configurando teclado espanol (es) en consola TTY..."
            /usr/bin/loadkeys /usr/share/keymaps/es.kmap.gz >/dev/null 2>&1 || true
        fi
        ;;
esac
exit 0
EOF
chmod 755 "$ROOTFS/etc/rc.d/init.d/console"
ln -sf ../init.d/console "$ROOTFS/etc/rc.d/rcS.d/S70console"

# Asegurar activación D-Bus de wpa_supplicant y módulos del kernel para Wi-Fi completo
mkdir -p "$ROOTFS/usr/share/dbus-1/system-services" "$ROOTFS/etc/dbus-1/system.d" "$ROOTFS/run/wpa_supplicant"
WPA_BIN="/sbin/wpa_supplicant"
if [ ! -x "$ROOTFS$WPA_BIN" ] && [ -x "$ROOTFS/usr/sbin/wpa_supplicant" ]; then
    WPA_BIN="/usr/sbin/wpa_supplicant"
fi
cat > "$ROOTFS/usr/share/dbus-1/system-services/fi.w1.wpa_supplicant1.service" << EOF
[D-BUS Service]
Name=fi.w1.wpa_supplicant1
Exec=$WPA_BIN -u -s -O /run/wpa_supplicant
User=root
EOF
chmod 644 "$ROOTFS/usr/share/dbus-1/system-services/fi.w1.wpa_supplicant1.service"
if [ ! -f "$ROOTFS/etc/dbus-1/system.d/wpa_supplicant.conf" ]; then
    if [ -f "/etc/dbus-1/system.d/wpa_supplicant.conf" ]; then
        cp -L "/etc/dbus-1/system.d/wpa_supplicant.conf" "$ROOTFS/etc/dbus-1/system.d/wpa_supplicant.conf"
    else
        cat > "$ROOTFS/etc/dbus-1/system.d/wpa_supplicant.conf" << 'EOF'
<!DOCTYPE busconfig PUBLIC
 "-//freedesktop//DTD D-BUS Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
    <policy user="root">
        <allow own="fi.w1.wpa_supplicant1"/>
        <allow send_destination="fi.w1.wpa_supplicant1"/>
        <allow send_interface="fi.w1.wpa_supplicant1"/>
        <allow receive_sender="fi.w1.wpa_supplicant1" receive_type="signal"/>
    </policy>
    <policy context="default">
        <deny own="fi.w1.wpa_supplicant1"/>
        <deny send_destination="fi.w1.wpa_supplicant1"/>
        <deny receive_sender="fi.w1.wpa_supplicant1" receive_type="signal"/>
    </policy>
</busconfig>
EOF
    fi
    chmod 644 "$ROOTFS/etc/dbus-1/system.d/wpa_supplicant.conf"
fi
if [ -d "$ROOTFS/lib/modules/6.16.1" ]; then
    chroot "$ROOTFS" /sbin/depmod -a 6.16.1 2>/dev/null || depmod -b "$ROOTFS" -a 6.16.1 2>/dev/null || true
fi

# Eliminar restos de monitor virtual de QEMU y desactivar compositing (sin DRI en Live)
rm -f "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/displays.xml"
if [ -f "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml" ]; then
    sed -i 's/name="use_compositing" type="bool" value="true"/name="use_compositing" type="bool" value="false"/' "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfwm4.xml"
fi

# Eliminar cualquier referencia literal a directorios /home/<usuario> del constructor en /etc/skel
find "$SKEL" -type f -exec sed -i -E 's|/home/[a-zA-Z0-9_-]+|\$HOME|g' {} + 2>/dev/null || true

# Instalar colección oficial de fondos de pantalla MyKOS SOS en el sistema
WALLPAPERS_SRC="$REPO_ROOT/sos-settings/assets/wallpapers"
mkdir -p "$ROOTFS/usr/share/backgrounds/sos" \
         "$ROOTFS/usr/share/backgrounds/xfce" \
         "$ROOTFS/usr/share/sos"

if [ -d "$WALLPAPERS_SRC" ]; then
    echo "  -> Instalando fondos de pantalla MyKOS SOS en /usr/share/backgrounds/sos/..."
    cp -a "$WALLPAPERS_SRC"/*.jpg "$ROOTFS/usr/share/backgrounds/sos/" 2>/dev/null || true
    ln -sf /usr/share/backgrounds/sos/sos-wallpaper.jpg "$ROOTFS/usr/share/backgrounds/xfce/sos-wallpaper.jpg"
fi

# Configurar fondo de pantalla por defecto de forma universal para todas las salidas (HDMI, VGA, DP, Virtual, default)
mkdir -p "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml" \
         "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml"

cat > "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml" << 'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<channel name="xfce4-desktop" version="1.0">
  <property name="backdrop" type="empty">
    <property name="screen0" type="empty">
      <property name="monitor0" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorNone-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorNone-0" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitordefault" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorVirtual-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitoreDP-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorHDMI-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorHDMI-2" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorVGA-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
      <property name="monitorDP-1" type="empty">
        <property name="workspace0" type="empty">
          <property name="last-image" type="string" value="/usr/share/backgrounds/sos/sos-wallpaper.jpg"/>
          <property name="image-style" type="int" value="5"/>
        </property>
      </property>
    </property>
  </property>
</channel>
EOF
cp -a "$SKEL/.config/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml" \
      "$ROOTFS/etc/xdg/xfce4/xfconf/xfce-perchannel-xml/xfce4-desktop.xml"

# Garantizar fondo oficial en cualquier conector xrandr (ej. HDMI-A-1, DisplayPort-0, LVDS-1) en el primer inicio
mkdir -p "$ROOTFS/etc/xdg/autostart"
cat > "$ROOTFS/usr/local/bin/sos-wallpaper-init" << 'EOF'
#!/bin/sh
# Asegurar permisos de ejecución en lanzadores .desktop del Escritorio
for df in "$HOME"/Desktop/*.desktop; do
    [ -f "$df" ] && chmod +x "$df" 2>/dev/null || true
done

STAMP="$HOME/.config/mykos-sos/.wallpaper-initialized"
WP="/usr/share/backgrounds/sos/sos-wallpaper.jpg"
[ -f "$STAMP" ] && exit 0
[ -f "$WP" ] || exit 0
sleep 1
for out in $(xrandr 2>/dev/null | awk '/ connected/{print $1}'); do
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor${out}/workspace0/last-image" -n -t string -s "$WP" 2>/dev/null || true
    xfconf-query -c xfce4-desktop -p "/backdrop/screen0/monitor${out}/workspace0/image-style" -n -t int -s 5 2>/dev/null || true
done
mkdir -p "$(dirname "$STAMP")"
touch "$STAMP"
EOF
chmod 755 "$ROOTFS/usr/local/bin/sos-wallpaper-init"
cat > "$ROOTFS/etc/xdg/autostart/sos-wallpaper-init.desktop" << 'EOF'
[Desktop Entry]
Type=Application
Name=MyKOS SOS Wallpaper Init
Exec=/usr/local/bin/sos-wallpaper-init
OnlyShowIn=XFCE;
NoDisplay=true
StartupNotify=false
EOF

# Mejorar legibilidad de etiquetas de iconos del escritorio XFCE (texto blanco nítido con sombra) y tema oscuro GTK3
mkdir -p "$SKEL/.config/gtk-3.0"
cat > "$SKEL/.config/gtk-3.0/settings.ini" << 'EOF'
[Settings]
gtk-theme-name=Adwaita
gtk-application-prefer-dark-theme=1
EOF
if ! grep -q "XfdesktopIconView" "$SKEL/.config/gtk-3.0/gtk.css" 2>/dev/null; then
    cat >> "$SKEL/.config/gtk-3.0/gtk.css" << 'EOF'

/* Etiquetas nítidas en iconos del escritorio sobre fondos oscuros o claros */
XfdesktopIconView.view {
    background: transparent;
    color: #f8fafc;
    border-radius: 6px;
}
XfdesktopIconView.view .label {
    color: #ffffff;
    text-shadow: 0 1px 3px rgba(0, 0, 0, 0.92), 0 0 6px rgba(0, 0, 0, 0.75);
}
XfdesktopIconView.view:active,
XfdesktopIconView.view:selected {
    background-color: rgba(21, 166, 240, 0.35);
    color: #ffffff;
}
EOF
fi

# Instalar sos-installer en el sistema Live y en el Escritorio
install -m 755 "$SCRIPT_DIR/sos-installer.py" "$ROOTFS/usr/local/bin/sos-installer"

# Crear enlaces en /usr/bin para todos los ejecutables de /usr/local/bin (garantiza acceso aunque PATH sea /usr/bin)
for lbin in "$ROOTFS"/usr/local/bin/sos-* "$ROOTFS"/usr/local/bin/mykos*; do
    if [ -e "$lbin" ] || [ -L "$lbin" ]; then
        bname="$(basename "$lbin")"
        [ ! -e "$ROOTFS/usr/bin/$bname" ] && ln -sf "/usr/local/bin/$bname" "$ROOTFS/usr/bin/$bname"
    fi
done

# Copiar iconos PNG propios de MyKOS SOS y actualizar lanzadores .desktop + cachés GTK/Pixbuf
ICONS_SRC="$REPO_ROOT/sos-settings/assets/icons"
mkdir -p "$ROOTFS/usr/share/pixmaps" \
         "$ROOTFS/usr/share/icons/hicolor/64x64/apps" \
         "$ROOTFS/usr/share/icons/hicolor/128x128/apps"
if [ -d "$ICONS_SRC" ]; then
    for ico in sos-installer.png sos-settings.png sos-store.png sos-editor.png sos-centinela.png sos-update.png sos-monitor.png sos-viewer.png sos-screenshot.png sos-archive.png sos-deb.png sos-backup.png sos-appimage.png sos-logs.png; do
        if [ -f "$ICONS_SRC/$ico" ]; then
            install -m 644 "$ICONS_SRC/$ico" "$ROOTFS/usr/share/pixmaps/$ico"
            install -m 644 "$ICONS_SRC/$ico" "$ROOTFS/usr/share/icons/hicolor/128x128/apps/$ico"
        fi
        if [ -f "$ICONS_SRC/64x64/$ico" ]; then
            install -m 644 "$ICONS_SRC/64x64/$ico" "$ROOTFS/usr/share/icons/hicolor/64x64/apps/$ico"
        fi
    done
fi
if [ -f "$REPO_ROOT/sos-settings/assets/mykos-sos.png" ]; then
    install -m 644 "$REPO_ROOT/sos-settings/assets/mykos-sos.png" "$ROOTFS/usr/share/pixmaps/mykos-sos.png"
fi

cat > "$ROOTFS/usr/share/applications/sos-update.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-monitor.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-viewer.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-screenshot.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-archive.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-deb.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-backup.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-appimage.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/sos-logs.desktop" << 'EOF'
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

cat > "$ROOTFS/usr/share/applications/mimeapps.list" << 'EOF'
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
cp -f "$ROOTFS/usr/share/applications/mimeapps.list" "$SKEL/.config/mimeapps.list"
chmod 644 "$ROOTFS/usr/share/applications"/sos-*.desktop "$ROOTFS/usr/share/applications/mimeapps.list"

# Eliminar lanzador duplicado sos-hud.desktop (se deja únicamente sos-centinela-hud.desktop)
rm -f "$ROOTFS/usr/share/applications/sos-hud.desktop"

cat > "$ROOTFS/usr/share/applications/sos-installer.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Instalar MyKOS SOS
GenericName=Instalador del Sistema
Comment=Instala MyKOS SOS 13.0 en el disco duro de este equipo
Exec=/usr/local/bin/sos-installer
Icon=/usr/share/pixmaps/sos-installer.png
Terminal=false
Categories=System;
StartupNotify=true
EOF
chmod 644 "$ROOTFS/usr/share/applications/sos-installer.desktop"
cp -a "$ROOTFS/usr/share/applications/sos-installer.desktop" "$SKEL/Desktop/"
chmod +x "$SKEL/Desktop/sos-installer.desktop"

# Actualizar Icon=/usr/share/pixmaps/sos-*.png en los demás lanzadores propios
[ -f "$ROOTFS/usr/share/applications/sos-settings.desktop" ] && \
    sed -i 's|^Icon=.*|Icon=/usr/share/pixmaps/sos-settings.png|' "$ROOTFS/usr/share/applications/sos-settings.desktop"
[ -f "$ROOTFS/usr/share/applications/sos-store.desktop" ] && \
    sed -i 's|^Icon=.*|Icon=/usr/share/pixmaps/sos-store.png|' "$ROOTFS/usr/share/applications/sos-store.desktop"
[ -f "$ROOTFS/usr/share/applications/sos-editor.desktop" ] && \
    sed -i 's|^Icon=.*|Icon=/usr/share/pixmaps/sos-editor.png|' "$ROOTFS/usr/share/applications/sos-editor.desktop"
[ -f "$ROOTFS/usr/share/applications/sos-centinela-hud.desktop" ] && \
    sed -i 's|^Icon=.*|Icon=/usr/share/pixmaps/sos-centinela.png|' "$ROOTFS/usr/share/applications/sos-centinela-hud.desktop"

# Auto-login directo en tty1 para modo Live (combinado con startx en .bash_profile)
if [ -f "$ROOTFS/etc/inittab" ]; then
    sed -i 's|^1:2345:respawn:.*|1:2345:respawn:/sbin/agetty --noclear --autologin sos tty1 9600|' "$ROOTFS/etc/inittab"
fi

# Borrar cualquier cuenta humana de taller heredada (UID >= 1000 distinta de sos/nobody) y limpiar /root + redes guardadas
for old_u in $(awk -F: '$3 >= 1000 && $1 != "sos" && $1 != "nobody" {print $1}' "$ROOTFS/etc/passwd" 2>/dev/null); do
    rm -rf "$ROOTFS/home/$old_u"
    sed -i "/^${old_u}:/d" "$ROOTFS/etc/passwd" "$ROOTFS/etc/shadow" "$ROOTFS/etc/group" "$ROOTFS/etc/gshadow" 2>/dev/null || true
    sed -i "s/,${old_u}//g; s/${old_u},//g; s/:${old_u}\$/:/g" "$ROOTFS/etc/group" "$ROOTFS/etc/gshadow" 2>/dev/null || true
done

rm -rf "$ROOTFS/root/.bash_history" "$ROOTFS/root/.cache" "$ROOTFS/root/.mykos" \
       "$ROOTFS/root/.ssh" "$ROOTFS/root/.gnupg" "$ROOTFS/root/.gitconfig" \
       "$ROOTFS/root/.mozilla" "$ROOTFS/root/.local/share" "$ROOTFS/root/.config"
rm -rf "$ROOTFS/etc/NetworkManager/system-connections/"*
rm -f "$ROOTFS"/etc/ssh/ssh_host_* "$ROOTFS/var/lib/dbus/machine-id" 2>/dev/null || true
: > "$ROOTFS/etc/machine-id"
chmod 444 "$ROOTFS/etc/machine-id"

# Limpiar configuraciones de vídeo específicas de QEMU para permitir autodetección/fbdev en cualquier PC
rm -f "$ROOTFS/etc/X11/xorg.conf.d/20-modesetting.conf"

# Crear usuario Live genérico 'sos' (sin contraseña / sudo sin clave en Live) y bloquear login directo de root
mkdir -p "$ROOTFS/dev" "$ROOTFS/proc" "$ROOTFS/sys" "$ROOTFS/run" "$ROOTFS/tmp"
chmod 1777 "$ROOTFS/tmp"
chroot "$ROOTFS" /bin/bash -c "
passwd -l root >/dev/null 2>&1 || true
userdel -r sos 2>/dev/null || true
useradd -m -s /bin/bash -G audio,video,input,wheel,netdev sos
passwd -d sos >/dev/null 2>&1 || true
[ -x /usr/bin/dbus-uuidgen ] && /usr/bin/dbus-uuidgen --ensure=/etc/machine-id 2>/dev/null || true
[ -x /usr/bin/gdk-pixbuf-query-loaders ] && /usr/bin/gdk-pixbuf-query-loaders --update-cache || true
[ -x /usr/bin/gtk-update-icon-cache ] && gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
[ -x /usr/bin/gtk-update-icon-cache ] && [ -d /usr/share/icons/Adwaita ] && gtk-update-icon-cache -f -t /usr/share/icons/Adwaita 2>/dev/null || true
"
chmod 640 "$ROOTFS/etc/sudoers"
if ! grep -q 'env_keep.*XAUTHORITY' "$ROOTFS/etc/sudoers"; then
    echo 'Defaults env_keep += "DISPLAY XAUTHORITY XDG_RUNTIME_DIR"' >> "$ROOTFS/etc/sudoers"
fi
if ! grep -q "^sos " "$ROOTFS/etc/sudoers"; then
    echo "sos ALL=(ALL) NOPASSWD: ALL" >> "$ROOTFS/etc/sudoers"
fi
if grep -Eq '^[[:space:]]*#@includedir[[:space:]]+/etc/sudoers\.d' "$ROOTFS/etc/sudoers"; then
    sed -i -E 's/^[[:space:]]*#(@includedir[[:space:]]+\/etc\/sudoers\.d)/\1/' "$ROOTFS/etc/sudoers"
elif ! grep -Eq '^[[:space:]]*@includedir[[:space:]]+/etc/sudoers\.d' "$ROOTFS/etc/sudoers"; then
    echo '@includedir /etc/sudoers.d' >> "$ROOTFS/etc/sudoers"
fi
chmod 440 "$ROOTFS/etc/sudoers"

mkdir -p "$ROOTFS/etc/sudoers.d"
cat > "$ROOTFS/etc/sudoers.d/sos-wheel" << 'EOF'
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
chmod 440 "$ROOTFS/etc/sudoers.d/sos-wheel"

# Verificar tzdata y fijar zona horaria y convención RTC UTC por defecto
DEFAULT_TZ="${SOS_DEFAULT_TZ:-Europe/Madrid}"
if [ ! -f "$ROOTFS/usr/share/zoneinfo/$DEFAULT_TZ" ]; then
    echo "[ERROR] Falta /usr/share/zoneinfo/$DEFAULT_TZ en el rootfs (tzdata ausente o incompleto)." >&2
    exit 1
fi
ln -sf "../usr/share/zoneinfo/$DEFAULT_TZ" "$ROOTFS/etc/localtime"
echo "$DEFAULT_TZ" > "$ROOTFS/etc/timezone"
mkdir -p "$ROOTFS/etc/sysconfig"
cat > "$ROOTFS/etc/sysconfig/clock" << 'EOF'
UTC=1
CLOCKPARAMS=
EOF
chmod 644 "$ROOTFS/etc/timezone" "$ROOTFS/etc/sysconfig/clock"

# Limpiar artefactos sobrantes en /boot, /logs y tests de Python que inflan innecesariamente el squashfs (>4 GiB)
rm -rf "$ROOTFS/logs" "$ROOTFS/usr/lib/python3.13/test" 2>/dev/null || true
find "$ROOTFS/boot" -maxdepth 1 -type f \( -name "vmlinuz-*" -o -name "System.map-*" -o -name "config-*" \) \
    ! -name "vmlinuz-sos" ! -name "config-6.16.1" -delete 2>/dev/null || true
rm -f "$ROOTFS/boot/vmlinuz" 2>/dev/null || true

# Copiar kernel y splash al /boot del sistema para que sos-installer los instale en el disco destino
mkdir -p "$ROOTFS/boot/grub"
cp "$KERNEL" "$ROOTFS/boot/vmlinuz-sos"
if [ -f "$BOOT_PNG" ]; then
    cp "$BOOT_PNG" "$ROOTFS/boot/grub/splash.png"
fi

# fstab seguro para modo Live (overlayfs + LFS virtual filesystems completos)
cat > "$ROOTFS/etc/fstab" << 'EOF'
proc        /proc          proc     nosuid,noexec,nodev  0  0
sysfs       /sys           sysfs    nosuid,noexec,nodev  0  0
devpts      /dev/pts       devpts   gid=5,mode=620       0  0
tmpfs       /run           tmpfs    defaults             0  0
tmpfs       /dev/shm       tmpfs    nosuid,nodev         0  0
cgroup2     /sys/fs/cgroup cgroup2  nosuid,noexec,nodev  0  0
EOF

# Actualizar /etc/os-release sincronizado con version.json ($SOS_VERSION)
cat > "$ROOTFS/etc/os-release" << EOF
NAME="MyKOS SOS"
VERSION="${SOS_VERSION} (LFS 12.4)"
ID=sos
VERSION_ID="${SOS_VERSION}"
PRETTY_NAME="MyKOS SOS ${SOS_VERSION} (LFS 12.4)"
VERSION_CODENAME="soberano"
EOF

# Marcador explícito de sesión Live (propiedad root:root 0444; eliminado por sos-installer al instalar en disco)
printf "MyKOS SOS Live Session (%s)\n" "${SOS_VERSION}" > "$ROOTFS/etc/sos-live-session"
chown 0:0 "$ROOTFS/etc/sos-live-session"
chmod 444 "$ROOTFS/etc/sos-live-session"

# En modo Live, saltar checkfs y remount de / que no aplica al medio Live
for rc_script in "$ROOTFS/etc/rc.d/init.d/checkfs" "$ROOTFS/etc/rc.d/init.d/mountfs"; do
    if [ -f "$rc_script" ] && ! grep -q "sos-live-session" "$rc_script"; then
        sed -i '/^[[:space:]]*start)/a \      if [ -f /etc/sos-live-session ]; then echo "  *   Modo Live: omitiendo '"$(basename "$rc_script")"'..."; exit 0; fi' "$rc_script" || true
    fi
done

# Desactivar arranque/parada automáticos de MyKOS y su watchdog en la capa base SO (arranque manual con 'mykos start')
rm -f "$ROOTFS"/etc/rc.d/rc*.d/[SK]*mykos* "$ROOTFS"/etc/rc*.d/[SK]*mykos* 2>/dev/null || true

echo "==> [4/6] Construyendo initramfs Live ($INITRD_DIR)..."
mkdir -p "$INITRD_DIR"/{bin,sbin,lib,lib64,etc,proc,sys,dev,mnt/iso,mnt/ro,mnt/rw,mnt/newroot}

copy_bin_with_libs() {
    local bin_path="$1"
    local rel="${bin_path#"$ROOTFS"}"
    mkdir -p "$INITRD_DIR$(dirname "$rel")"
    cp -L "$bin_path" "$INITRD_DIR$rel"
    chroot "$ROOTFS" ldd "$rel" 2>/dev/null | grep -oE '/[^ ]+' | while read -r lib; do
        if [ -f "$ROOTFS$lib" ] && [ ! -e "$INITRD_DIR$lib" ]; then
            mkdir -p "$INITRD_DIR$(dirname "$lib")"
            cp -L "$ROOTFS$lib" "$INITRD_DIR$lib"
        fi
    done
}

for b in /bin/bash /bin/mount /bin/umount /bin/mkdir /bin/sleep /bin/cat /bin/ls /bin/kmod /sbin/switch_root /sbin/blkid; do
    if [ -e "$ROOTFS$b" ]; then
        copy_bin_with_libs "$ROOTFS$b"
    fi
done
ln -sf /bin/bash "$INITRD_DIR/bin/sh"
if [ -x "$INITRD_DIR/bin/kmod" ]; then
    ln -sf /bin/kmod "$INITRD_DIR/sbin/modprobe"
    ln -sf /bin/kmod "$INITRD_DIR/sbin/insmod"
fi

# Incluir módulos de almacenamiento (UAS USB 3.0, lectores SD/MMC, SCSI/RAID, exFAT/NTFS) en el initramfs Live
KVER="$(ls -1 "$ROOTFS/lib/modules" 2>/dev/null | head -n 1)"
if [ -n "$KVER" ] && [ -d "$ROOTFS/lib/modules/$KVER" ]; then
    mkdir -p "$INITRD_DIR/lib/modules/$KVER"
    cp -a "$ROOTFS/lib/modules/$KVER"/modules.* "$INITRD_DIR/lib/modules/$KVER/" 2>/dev/null || true
    for msub in kernel/drivers/usb/storage \
                kernel/drivers/mmc \
                kernel/drivers/misc/cardreader \
                kernel/drivers/scsi \
                kernel/fs/exfat \
                kernel/fs/ntfs3; do
        if [ -d "$ROOTFS/lib/modules/$KVER/$msub" ]; then
            mkdir -p "$INITRD_DIR/lib/modules/$KVER/$(dirname "$msub")"
            cp -a "$ROOTFS/lib/modules/$KVER/$msub" "$INITRD_DIR/lib/modules/$KVER/$msub"
        fi
    done
    if [ ! -e "$INITRD_DIR/usr/lib/modules" ]; then
        mkdir -p "$INITRD_DIR/usr/lib"
        ln -sf /lib/modules "$INITRD_DIR/usr/lib/modules"
    fi
fi

cat > "$INITRD_DIR/init" << 'EOF'
#!/bin/sh
export PATH=/bin:/sbin:/usr/bin:/usr/sbin
mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev
mkdir -p /dev/pts /dev/shm
mount -t devpts devpts /dev/pts -o gid=5,mode=620 2>/dev/null || true

# Cargar drivers modulares de almacenamiento (cajas USB 3.0 UAS, tarjetas SD/MMC, controladoras SCSI/RAID)
if [ -x /sbin/modprobe ]; then
    for mod in uas mmc_core mmc_block sdhci sdhci-pci sdhci-acpi rtsx_pci rtsx_pci_sdmmc megaraid_sas aic79xx; do
        /sbin/modprobe "$mod" 2>/dev/null || true
    done
fi

echo "Iniciando MyKOS SOS Live (buscando medio MYKOS_SOS)..."
FOUND=""
for i in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16 17 18 19 20 21 22 23 24 25; do
    # 1. Prioridad directa por etiqueta MYKOS_SOS (evita probar el disco duro interno sda antes que el USB sdb)
    if [ -x /sbin/blkid ]; then
        CAND="$(/sbin/blkid -L MYKOS_SOS 2>/dev/null || true)"
        if [ -n "$CAND" ] && [ -b "$CAND" ]; then
            if mount -t iso9660 -o ro "$CAND" /mnt/iso 2>/dev/null || mount -o ro "$CAND" /mnt/iso 2>/dev/null; then
                if [ -f /mnt/iso/live/rootfs.squashfs ]; then
                    FOUND="$CAND"
                    break
                fi
                umount /mnt/iso 2>/dev/null || true
            fi
        fi
    fi

    # 2. Escaneo de dispositivos de bloque (incluyendo discos enteros y tarjetas mmcblk)
    for dev in /dev/sr* /dev/sd* /dev/vd* /dev/mmcblk* /dev/nvme*n*; do
        [ -b "$dev" ] || continue
        if mount -t iso9660 -o ro "$dev" /mnt/iso 2>/dev/null || mount -o ro "$dev" /mnt/iso 2>/dev/null; then
            if [ -f /mnt/iso/live/rootfs.squashfs ]; then
                FOUND="$dev"
                break 2
            fi
            umount /mnt/iso 2>/dev/null || true
        fi
    done
    sleep 1
done

if [ -z "$FOUND" ]; then
    echo "[ERROR] No se encontro /live/rootfs.squashfs en ningun dispositivo."
    echo "Dispositivos detectados por el kernel:"
    cat /proc/partitions 2>/dev/null || ls -l /dev/sd* /dev/sr* /dev/mmcblk* 2>/dev/null || true
    exec /bin/sh
fi

echo "Medio Live encontrado en $FOUND. Montando sistema..."

mount -t squashfs -o loop,ro /mnt/iso/live/rootfs.squashfs /mnt/ro
mount -t tmpfs tmpfs /mnt/rw
mkdir -p /mnt/rw/upper /mnt/rw/work
mount -t overlay overlay -o lowerdir=/mnt/ro,upperdir=/mnt/rw/upper,workdir=/mnt/rw/work /mnt/newroot

mkdir -p /mnt/newroot/mnt/iso /mnt/newroot/mnt/ro
mount --move /mnt/iso /mnt/newroot/mnt/iso 2>/dev/null || true
mount --move /mnt/ro /mnt/newroot/mnt/ro 2>/dev/null || true

exec switch_root /mnt/newroot /sbin/init
EOF
chmod +x "$INITRD_DIR/init"

(cd "$INITRD_DIR" && find . | cpio -o -H newc --quiet | gzip -9 > "$ISO_DIR/live/initramfs-live.img")

echo "==> [5/6] Empaquetando rootfs.squashfs (esto tarda unos minutos)..."
mksquashfs "$ROOTFS" "$ISO_DIR/live/rootfs.squashfs" -comp xz -b 1M -noappend

echo "==> [6/6] Configurando GRUB híbrido (UEFI + BIOS) y generando ISO..."
cp "$KERNEL" "$ISO_DIR/live/vmlinuz-sos"

GRUB_BG_LINE=""
if [ -f "$BOOT_PNG" ]; then
    cp "$BOOT_PNG" "$ISO_DIR/boot/grub/splash.png"
    GRUB_BG_LINE="    insmod png
    background_image /boot/grub/splash.png"
fi

cat > "$ISO_DIR/boot/grub/grub.cfg" << EOF
set timeout=5
set default=0

set gfxmode=1920x1080,1680x1050,1600x900,1440x900,1366x768,1280x1024,1280x720,1024x768,auto
set gfxpayload=keep
if loadfont unicode ; then
    if [ "\${grub_platform}" = "efi" ]; then
        insmod efi_gop
    else
        insmod vbe
    fi
    insmod gfxterm
    terminal_output gfxterm
$GRUB_BG_LINE
fi

menuentry "MyKOS SOS 13.0 — Iniciar Sistema Live (KMS Nativo)" {
    linux /live/vmlinuz-sos console=tty0 quiet
    initrd /live/initramfs-live.img
}

menuentry "MyKOS SOS 13.0 — Modo Framebuffer Seguro (nomodeset)" {
    linux /live/vmlinuz-sos console=tty0 nomodeset modprobe.blacklist=nouveau nouveau.modeset=0 quiet
    initrd /live/initramfs-live.img
}

menuentry "MyKOS SOS 13.0 — Modo Detallado (Verbose)" {
    linux /live/vmlinuz-sos console=tty0
    initrd /live/initramfs-live.img
}

menuentry "MyKOS SOS 13.0 — Modo Seguro (Sin Wi-Fi / BT)" {
    linux /live/vmlinuz-sos console=tty0 nomodeset modprobe.blacklist=nouveau,btusb,bluetooth,iwlwifi,rtw88_pci,rtw89_pci,mt7921e,ath10k_pci,brcmfmac nouveau.modeset=0 pci=noaer
    initrd /live/initramfs-live.img
}
EOF

grub-mkrescue -o "$OUT_ISO" -iso-level 3 "$ISO_DIR" -- -volid "MYKOS_SOS"
if [ -d "$SOS_LFS_DIR" ]; then
    cp -f "$OUT_ISO" "$SOS_LFS_DIR/SOS-12.4-amd64.iso"
    chown "${CALLER_USER}:${CALLER_USER}" "$SOS_LFS_DIR/SOS-12.4-amd64.iso" 2>/dev/null || true
fi
echo "=================================================="
echo "[OK] ISO híbrida generada en: $OUT_ISO (y sincronizada en $SOS_LFS_DIR/SOS-12.4-amd64.iso)"
ls -lh "$OUT_ISO"
