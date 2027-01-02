#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Helper privilegiado de energía y verificación de bloqueo (sos-power-helper)
Invocado mediante: sudo -n /usr/local/bin/sos-power-helper <poweroff|reboot|suspend|verify-user> [usuario]
"""

import ctypes
import ctypes.util
import fcntl
import hmac
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

FAILLOCK_FILE = Path("/var/lib/sos/faillock.json")
FAILLOCK_WINDOW_SEC = 900


def compute_faillock_delay(fails: int) -> int:
    if fails >= 8:
        return 300
    if fails >= 5:
        return 60
    if fails >= 3:
        return 15
    return 0


def faillock_check(username: str, faillock_file: Path = FAILLOCK_FILE, now: float | None = None) -> int:
    """Devuelve segundos restantes de bloqueo anti-fuerza bruta para username (0 si permitido)."""
    now_ts = time.time() if now is None else float(now)
    if not faillock_file.is_file():
        return 0
    try:
        data = json.loads(faillock_file.read_text(encoding="utf-8"))
        entry = data.get(username) if isinstance(data, dict) else None
        if not isinstance(entry, dict):
            return 0
        locked_until = float(entry.get("locked_until", 0.0))
        if now_ts < locked_until:
            return max(1, int(locked_until - now_ts) + 1)
    except Exception:
        return 0
    return 0


def faillock_record(username: str, success: bool, faillock_file: Path = FAILLOCK_FILE, now: float | None = None) -> int:
    """Registra éxito o fallo de autenticación en /var/lib/sos/faillock.json (0600) con flock exclusivo."""
    now_ts = time.time() if now is None else float(now)
    try:
        faillock_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(faillock_file.parent, 0o700)
        except OSError:
            pass
        lock_path = faillock_file.parent / ".faillock.lock"
        lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            data = {}
            if faillock_file.is_file():
                try:
                    loaded = json.loads(faillock_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        data = loaded
                except Exception:
                    data = {}

            delay = 0
            if success:
                data.pop(username, None)
            else:
                prev = data.get(username) if isinstance(data.get(username), dict) else {}
                last_fail = float(prev.get("last_fail", 0.0))
                fails = int(prev.get("fails", 0))
                if now_ts - last_fail > FAILLOCK_WINDOW_SEC:
                    fails = 0
                fails += 1
                delay = compute_faillock_delay(fails)
                data[username] = {
                    "fails": fails,
                    "last_fail": now_ts,
                    "locked_until": (now_ts + delay) if delay > 0 else 0.0,
                }

            fd, tmp_name = tempfile.mkstemp(prefix=".faillock-", dir=str(faillock_file.parent))
            try:
                os.write(fd, (json.dumps(data, indent=2) + "\n").encode("utf-8"))
                os.fchmod(fd, 0o600)
                os.fsync(fd)
                os.close(fd)
                fd = -1
                os.replace(tmp_name, faillock_file)
            finally:
                if fd >= 0:
                    os.close(fd)
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            return delay
        finally:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
    except OSError:
        return 0


def _load_libcrypt():
    for name in ("libcrypt.so.2", "libcrypt.so.1", ctypes.util.find_library("crypt")):
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
            lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.crypt.restype = ctypes.c_char_p
            return lib
        except OSError:
            continue
    return None


def _is_live_session(
    marker_path: Path = Path("/etc/sos-live-session"),
    squash_ro: Path = Path("/mnt/ro/usr"),
) -> bool:
    """Verifica sesión Live auténtica mediante marcador explícito root:root 0444 (no symlink) + capa squashfs."""
    try:
        st = os.lstat(marker_path)
        if not stat.S_ISREG(st.st_mode):
            return False
        if st.st_uid != 0 or (st.st_mode & 0o022) != 0:
            return False
        return squash_ro.is_dir()
    except OSError:
        return False


def verify_user_detailed(
    username: str,
    password: str,
    faillock_file: Path | None = FAILLOCK_FILE,
) -> tuple[bool, int]:
    """Verifica credenciales aplicando faillock persistente. Devuelve (ok, segundos_bloqueo)."""
    if not username or not __import__("re").fullmatch(r"[a-zA-Z0-9_-]{1,32}", username):
        return False, 0

    # Si se invoca vía sudo, únicamente permitir verificar la identidad del propio SUDO_USER llamante (o root)
    sudo_caller = os.environ.get("SUDO_USER", "").strip()
    if sudo_caller and sudo_caller != "root" and username != sudo_caller:
        return False, 0

    use_lock = faillock_file is not None and (os.geteuid() == 0 or faillock_file != FAILLOCK_FILE)
    if use_lock:
        rem = faillock_check(username, faillock_file=faillock_file)
        if rem > 0:
            return False, rem

    try:
        pwd.getpwnam(username)
    except KeyError:
        return False, 0

    shadow_path = Path("/etc/shadow")
    if not shadow_path.exists():
        return False, 0

    shadow_hash = None
    for line in shadow_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[0] == username:
            shadow_hash = parts[1]
            break

    if shadow_hash is None or shadow_hash in ("!", "*", "!!", "!*"):
        return False, 0
    if shadow_hash == "":
        ok_live = bool(username == "sos" and _is_live_session())
        if use_lock:
            delay = faillock_record(username, ok_live, faillock_file=faillock_file)
            return ok_live, (0 if ok_live else delay)
        return ok_live, 0
    if not password:
        if use_lock:
            delay = faillock_record(username, False, faillock_file=faillock_file)
            return False, delay
        return False, 0

    lib = _load_libcrypt()
    if lib is None:
        return False, 0
    computed = lib.crypt(password.encode("utf-8"), shadow_hash.encode("utf-8"))
    if not computed:
        return False, 0
    ok = hmac.compare_digest(computed.decode("utf-8", errors="replace"), shadow_hash)
    if use_lock:
        delay = faillock_record(username, ok, faillock_file=faillock_file)
        return ok, (0 if ok else delay)
    return ok, 0


def verify_user(username: str, password: str, faillock_file: Path | None = FAILLOCK_FILE) -> bool:
    ok, _wait = verify_user_detailed(username, password, faillock_file=faillock_file)
    return ok


# IDs USB conocidos de antenas Wi-Fi "Driver-Free / ZeroCD" que arrancan como CD-ROM virtual
USB_WIFI_ZEROCD_IDS = {
    ("0bda", "1a2b"),  # Realtek RTL8188GU / RTL8811CU / RTL8821CU Multi-Function ZeroCD
    ("0bda", "1a2a"),  # Realtek USB Wi-Fi ZeroCD variante
    ("0bda", "b711"),  # Realtek RTL8188GU ZeroCD
    ("0e8d", "2870"),  # MediaTek / Ralink USB Wi-Fi ZeroCD
    ("0e8d", "7610"),  # MediaTek MT7610U ZeroCD
    ("a69c", "5721"),  # AIC8800 / Tenda / Mercusys USB Wi-Fi 6 ZeroCD
    ("a69c", "5723"),  # AIC8800D80 ZeroCD
    ("0cf3", "20ff"),  # Atheros AR9271 ZeroCD
}
CDROMEJECT = 0x5309
LENOVO_PHANTOM_RFKILL_MODELS = ("b590", "20208", "20206", "6274", "b580", "b570", "g580", "g585")


def _find_usb_vid_pid(sys_dev: Path) -> tuple[str, str]:
    cur = sys_dev.resolve()
    for _ in range(10):
        vid_f = cur / "idVendor"
        pid_f = cur / "idProduct"
        if vid_f.is_file() and pid_f.is_file():
            try:
                return (
                    vid_f.read_text(encoding="utf-8", errors="replace").strip().lower(),
                    pid_f.read_text(encoding="utf-8", errors="replace").strip().lower(),
                )
            except OSError:
                return ("", "")
        if cur.parent == cur:
            break
        cur = cur.parent
    return ("", "")


def eject_usb_wifi_zerocd() -> int:
    """Conmuta antenas Wi-Fi USB que arrancan en modo CD-ROM virtual (ZeroCD) a modo adaptador Wi-Fi."""
    switched = 0
    sys_block = Path("/sys/block")
    if not sys_block.is_dir():
        return 0
    for sr in sorted(sys_block.glob("sr*")):
        vid, pid = _find_usb_vid_pid(sr / "device")
        if not vid:
            continue
        is_known = (vid, pid) in USB_WIFI_ZEROCD_IDS
        # También cubrir CD-ROMs virtuales pequeños (<64 MiB) de fabricantes Wi-Fi (Realtek/MediaTek/Aicsemi)
        if not is_known and vid in ("0bda", "0e8d", "a69c", "148f", "2357"):
            try:
                sectors = int((sr / "size").read_text(encoding="utf-8").strip() or "0")
                if 0 < sectors <= 131072:
                    is_known = True
            except (OSError, ValueError):
                pass
        if not is_known:
            continue
        dev_node = Path("/dev") / sr.name
        if not dev_node.exists():
            continue
        try:
            fd = os.open(str(dev_node), os.O_RDONLY | os.O_NONBLOCK)
            try:
                fcntl.ioctl(fd, CDROMEJECT, 0)
                switched += 1
            finally:
                os.close(fd)
        except OSError:
            if shutil.which("eject"):
                subprocess.run(["eject", str(dev_node)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                switched += 1
    return switched


def _is_lenovo_phantom_rfkill_model() -> bool:
    dmi_dir = Path("/sys/class/dmi/id")
    if not dmi_dir.is_dir():
        return False
    blob = []
    for field in ("product_name", "product_version", "board_name"):
        p = dmi_dir / field
        if p.is_file():
            try:
                blob.append(p.read_text(encoding="utf-8", errors="replace").strip().lower())
            except OSError:
                pass
    joined = " ".join(blob)
    return any(tok in joined for tok in LENOVO_PHANTOM_RFKILL_MODELS)


def recover_wifi() -> int:
    """Desbloquea rfkill (incluyendo el falso bloqueo hardware de ideapad_laptop en Lenovo B590), conmuta USB ZeroCD y reactiva Wi-Fi."""
    eject_usb_wifi_zerocd()

    rfkill_root = Path("/sys/class/rfkill")
    unload_ideapad = False
    if rfkill_root.is_dir():
        for rf in sorted(rfkill_root.glob("rfkill*")):
            try:
                rf_name = (rf / "name").read_text(encoding="utf-8", errors="replace").strip()
                rf_type = (rf / "type").read_text(encoding="utf-8", errors="replace").strip()
                rf_hard = (rf / "hard").read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if rf_name == "ideapad_wlan" and (rf_hard == "1" or _is_lenovo_phantom_rfkill_model()):
                unload_ideapad = True
            if rf_type in ("wlan", "wifi", "bluetooth"):
                try:
                    (rf / "soft").write_text("0\n", encoding="utf-8")
                except OSError:
                    pass

    if unload_ideapad or (_is_lenovo_phantom_rfkill_model() and Path("/sys/module/ideapad_laptop").is_dir()):
        modprobe_d = Path("/etc/modprobe.d")
        try:
            modprobe_d.mkdir(parents=True, exist_ok=True)
            (modprobe_d / "sos-lenovo-wifi.conf").write_text(
                "# Evita el falso hard-block RFKILL de ideapad_laptop en portátiles Lenovo B590/G580 sin interruptor físico\n"
                "blacklist ideapad_laptop\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        for mp in ("/sbin/modprobe", "/usr/sbin/modprobe", "/bin/kmod"):
            if Path(mp).exists():
                cmd = [mp, "-r", "ideapad_laptop"] if "modprobe" in mp else [mp, "rmmod", "ideapad_laptop"]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                break

    for rfk_bin in ("/usr/sbin/rfkill", "/sbin/rfkill"):
        if Path(rfk_bin).exists():
            for args in ([rfk_bin, "unblock", "wifi"], [rfk_bin, "unblock", "all"]):
                try:
                    subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
                except Exception:
                    pass
            break

    if rfkill_root.is_dir():
        for rf in sorted(rfkill_root.glob("rfkill*")):
            try:
                (rf / "soft").write_text("0\n", encoding="utf-8")
            except OSError:
                pass

    for udev_bin in ("/bin/udevadm", "/usr/bin/udevadm", "/sbin/udevadm"):
        if Path(udev_bin).exists():
            try:
                subprocess.run(
                    [udev_bin, "trigger", "--action=add", "--subsystem-match=pci", "--subsystem-match=usb", "--subsystem-match=net"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                )
                subprocess.run([udev_bin, "settle", "--timeout=2"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
            except Exception:
                pass
            break

    # Nunca reiniciar el script init de NetworkManager desde aquí (evita recursión infinita al arrancar NM).
    # Solo reactivar la radio vía nmcli si NetworkManager ya está corriendo.
    if shutil.which("nmcli"):
        try:
            if subprocess.run(["pgrep", "-x", "NetworkManager"], stdout=subprocess.DEVNULL, timeout=2).returncode == 0:
                subprocess.run(["nmcli", "radio", "wifi", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
        except Exception:
            pass

    return 0


USB_DEV_RE = __import__("re").compile(r"^(sd[a-z]{1,2}[0-9]{0,3}|mmcblk[0-9]{1,2}p[0-9]{1,3})$")
MEDIA_ROOT = Path("/media")


def _active_desktop_user() -> tuple[str, int, int]:
    """Usuario dueño de la sesión gráfica activa (xfce4-session); por defecto el primer UID >= 1000."""
    proc = Path("/proc")
    for pdir in proc.iterdir():
        if not pdir.name.isdigit():
            continue
        try:
            if (pdir / "comm").read_text().strip() in ("xfce4-session", "xfwm4"):
                uid = pdir.stat().st_uid
                pw = pwd.getpwuid(uid)
                return pw.pw_name, pw.pw_uid, pw.pw_gid
        except (OSError, KeyError):
            continue
    for pw in sorted(pwd.getpwall(), key=lambda p: p.pw_uid):
        if 1000 <= pw.pw_uid < 60000:
            return pw.pw_name, pw.pw_uid, pw.pw_gid
    return "root", 0, 0


def _is_removable_usb(dev: str) -> bool:
    base = __import__("re").sub(r"(p?[0-9]+)$", "", dev) if dev.startswith("mmcblk") else __import__("re").sub(r"[0-9]+$", "", dev)
    sysb = Path("/sys/block") / base
    if not sysb.exists():
        return False
    try:
        real = str(sysb.resolve())
        removable = (sysb / "removable").read_text().strip() == "1"
    except OSError:
        return False
    return "/usb" in real or removable or base.startswith("mmcblk")


def _mounted_devices() -> dict:
    out = {}
    try:
        for ln in Path("/proc/mounts").read_text().splitlines():
            parts = ln.split()
            if len(parts) >= 2 and parts[0].startswith("/dev/"):
                out[parts[0]] = parts[1].replace("\\040", " ")
    except OSError:
        pass
    return out


def _blkid(dev_node: str, tag: str) -> str:
    r = subprocess.run(["/sbin/blkid", "-c", "/dev/null", "-s", tag, "-o", "value", dev_node],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    return r.stdout.strip()


def usb_mount(dev: str) -> int:
    """Monta un pendrive/tarjeta USB en /media/<usuario>/<etiqueta> con permisos del usuario de escritorio."""
    if not USB_DEV_RE.match(dev) or not _is_removable_usb(dev):
        return 2
    node = f"/dev/{dev}"
    if not Path(node).exists() or node in _mounted_devices():
        return 0
    fstype = _blkid(node, "TYPE")
    if fstype not in ("vfat", "exfat", "ntfs", "ntfs3", "ext2", "ext3", "ext4", "iso9660", "udf", "btrfs", "xfs"):
        return 0
    label = _blkid(node, "LABEL") or _blkid(node, "UUID") or dev
    label = "".join(c if (c.isalnum() or c in "-_.") else "_" for c in label)[:48] or dev
    user, uid, gid = _active_desktop_user()

    user_media = MEDIA_ROOT / user
    user_media.mkdir(parents=True, exist_ok=True)
    os.chown(user_media, 0, gid)
    os.chmod(user_media, 0o750)
    target = user_media / label
    n = 1
    while target.exists() and os.path.ismount(target):
        n += 1
        target = user_media / f"{label}_{n}"
    target.mkdir(parents=True, exist_ok=True)

    base_opts = "nosuid,nodev,noexec,noatime"
    if fstype in ("vfat", "exfat"):
        opts = f"{base_opts},uid={uid},gid={gid},fmask=0133,dmask=0022,utf8"
        fs_arg = fstype
    elif fstype in ("ntfs", "ntfs3"):
        opts = f"{base_opts},uid={uid},gid={gid},fmask=0133,dmask=0022"
        fs_arg = "ntfs3"
    elif fstype in ("iso9660", "udf"):
        opts = f"{base_opts},ro"
        fs_arg = fstype
    else:
        opts = base_opts
        fs_arg = fstype

    for mp in ("/sbin/modprobe", "/usr/sbin/modprobe"):
        if Path(mp).exists() and fs_arg in ("exfat", "ntfs3"):
            subprocess.run([mp, fs_arg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            break

    r = subprocess.run(["/bin/mount", "-t", fs_arg, "-o", opts, node, str(target)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r.returncode != 0:
        try:
            target.rmdir()
        except OSError:
            pass
        return 1

    # Abrir Thunar en la sesión del usuario mostrando el USB recién montado
    try:
        home = pwd.getpwnam(user).pw_dir
        rt_dir = f"/run/user/{uid}" if Path(f"/run/user/{uid}").is_dir() else f"/tmp/runtime-{uid}"
        env = {"DISPLAY": ":0", "XAUTHORITY": f"{home}/.Xauthority", "HOME": home, "USER": user,
               "PATH": "/usr/local/bin:/usr/bin:/bin", "XDG_RUNTIME_DIR": rt_dir}
        if uid != 0 and Path("/usr/bin/thunar").exists():
            def _drop():
                os.setgid(gid)
                os.initgroups(user, gid)
                os.setuid(uid)
            subprocess.Popen(["/usr/bin/thunar", str(target)], env=env, preexec_fn=_drop,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:
        pass
    return 0


def usb_umount(dev: str) -> int:
    """Desmonta un USB concreto (sdb1) o todos los montados bajo /media (all)."""
    mounted = _mounted_devices()
    targets = []
    for node, mpt in mounted.items():
        if not mpt.startswith("/media/"):
            continue
        if dev == "all" or node == f"/dev/{dev}":
            targets.append((node, mpt))
    if dev != "all" and not USB_DEV_RE.match(dev):
        return 2
    subprocess.run(["sync"])
    rc = 0
    for _node, mpt in targets:
        r = subprocess.run(["/bin/umount", mpt], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode != 0:
            r = subprocess.run(["/bin/umount", "-l", mpt], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            try:
                Path(mpt).rmdir()
            except OSError:
                pass
        else:
            rc = 1
    return rc


def usb_scan() -> int:
    """Monta todos los USB ya conectados (útil al iniciar sesión o si udev no disparó)."""
    for part in sorted(Path("/sys/class/block").iterdir()):
        name = part.name
        if not USB_DEV_RE.match(name):
            continue
        has_children = any(c.name.startswith(name) and c.name != name for c in Path("/sys/class/block").iterdir())
        if (part / "partition").exists() or not has_children:
            usb_mount(name)
    return 0


def _choose_suspend_state(state_file: Path = Path("/sys/power/state")) -> str:
    if not state_file.exists():
        return ""
    try:
        available = state_file.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return ""
    for pref in ("mem", "freeze", "standby"):
        if pref in available:
            return pref
    return ""


def do_power(action: str, state_file: Path = Path("/sys/power/state")) -> int:
    try:
        os.sync()
    except Exception:
        pass

    if action == "poweroff":
        for cmd in (["/sbin/poweroff"], ["/sbin/shutdown", "-h", "now"], ["/sbin/poweroff", "-f"]):
            if Path(cmd[0]).exists():
                r = subprocess.run(cmd)
                if r.returncode == 0:
                    return 0
        print("sos-power-helper: ningun comando de apagado tuvo exito", file=sys.stderr)
        return 1

    if action == "reboot":
        for cmd in (["/sbin/reboot"], ["/sbin/shutdown", "-r", "now"], ["/sbin/reboot", "-f"]):
            if Path(cmd[0]).exists():
                r = subprocess.run(cmd)
                if r.returncode == 0:
                    return 0
        print("sos-power-helper: ningun comando de reinicio tuvo exito", file=sys.stderr)
        return 1

    if action == "suspend":
        target_state = _choose_suspend_state(state_file)
        if not target_state:
            print("sos-power-helper: el kernel no expone estados de suspension (mem/freeze) en /sys/power/state", file=sys.stderr)
            return 1
        try:
            state_file.write_text(f"{target_state}\n", encoding="utf-8")
            return 0
        except OSError as exc:
            # Si 'mem' falla con EINVAL/EOPNOTSUPP en equipos modernos s2idle, reintentar con 'freeze'
            if target_state == "mem":
                try:
                    available = state_file.read_text(encoding="utf-8", errors="replace").split()
                    if "freeze" in available:
                        state_file.write_text("freeze\n", encoding="utf-8")
                        return 0
                except OSError:
                    pass
            print(f"sos-power-helper: no se pudo suspender ({target_state}): {exc}", file=sys.stderr)
            return 1

    return 2


def set_brightness(pct_str: str, backlight_root: Path = Path("/sys/class/backlight")) -> int:
    """Ajusta el brillo de la pantalla (5..100%) de forma segura en /sys/class/backlight."""
    try:
        pct = int(pct_str)
    except ValueError:
        print("sos-power-helper: brillo debe ser un entero entre 5 y 100", file=sys.stderr)
        return 2
    pct = max(5, min(100, pct))
    if not backlight_root.is_dir():
        print("sos-power-helper: /sys/class/backlight no existe en este equipo", file=sys.stderr)
        return 1
    devices = sorted(p for p in backlight_root.iterdir() if p.is_dir())
    if not devices:
        print("sos-power-helper: no hay dispositivos de retroiluminación disponibles", file=sys.stderr)
        return 1
    written = False
    for dev in devices:
        max_f = dev / "max_brightness"
        cur_f = dev / "brightness"
        if not (max_f.is_file() and cur_f.exists()):
            continue
        try:
            max_val = int(max_f.read_text(encoding="utf-8").strip())
            if max_val <= 0:
                continue
            target = max(1, min(max_val, int(round(max_val * pct / 100.0))))
            cur_f.write_text(f"{target}\n", encoding="utf-8")
            written = True
        except (OSError, ValueError) as exc:
            print(f"sos-power-helper: error ajustando brillo en {dev.name}: {exc}", file=sys.stderr)
    return 0 if written else 1


def main() -> int:
    if len(sys.argv) < 2 or len(sys.argv) > 3:
        return 2
    action = sys.argv[1].strip()
    if action in ("poweroff", "reboot", "suspend"):
        if len(sys.argv) != 2:
            return 2
        return do_power(action)
    if action == "brightness-set" and len(sys.argv) == 3:
        return set_brightness(sys.argv[2].strip())
    if action == "wifi-recover" and len(sys.argv) == 2:
        return recover_wifi()
    if action == "usb-wifi-eject" and len(sys.argv) == 2:
        eject_usb_wifi_zerocd()
        return 0
    if action == "usb-mount" and len(sys.argv) == 3:
        return usb_mount(sys.argv[2].strip())
    if action == "usb-umount" and len(sys.argv) == 3:
        return usb_umount(sys.argv[2].strip())
    if action == "usb-scan" and len(sys.argv) == 2:
        return usb_scan()
    if action == "verify-user" and len(sys.argv) == 3:
        username = sys.argv[2].strip()
        password = sys.stdin.readline().rstrip("\r\n")
        ok, wait_s = verify_user_detailed(username, password)
        if ok:
            return 0
        if wait_s > 0:
            print(f"LOCKED:{wait_s}", file=sys.stderr)
            return 3
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
