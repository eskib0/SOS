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
import os
import pwd
import shutil
import stat
import subprocess
import sys
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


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


def verify_user(username: str, password: str) -> bool:
    # Si se invoca vía sudo, únicamente permitir verificar la identidad del propio SUDO_USER llamante (o root)
    sudo_caller = os.environ.get("SUDO_USER", "").strip()
    if sudo_caller and sudo_caller != "root" and username != sudo_caller:
        return False

    try:
        pwd.getpwnam(username)
    except KeyError:
        return False

    shadow_path = Path("/etc/shadow")
    if not shadow_path.exists():
        return False

    shadow_hash = None
    for line in shadow_path.read_text(encoding="utf-8", errors="replace").splitlines():
        parts = line.split(":")
        if len(parts) >= 2 and parts[0] == username:
            shadow_hash = parts[1]
            break

    if shadow_hash is None or shadow_hash in ("!", "*", "!!", "!*"):
        return False
    if shadow_hash == "":
        return bool(username == "sos" and _is_live_session())
    if not password:
        return False

    lib = _load_libcrypt()
    if lib is None:
        return False
    computed = lib.crypt(password.encode("utf-8"), shadow_hash.encode("utf-8"))
    if not computed:
        return False
    return hmac.compare_digest(computed.decode("utf-8", errors="replace"), shadow_hash)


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
            subprocess.run([rfk_bin, "unblock", "wifi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run([rfk_bin, "unblock", "all"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            break

    if rfkill_root.is_dir():
        for rf in sorted(rfkill_root.glob("rfkill*")):
            try:
                (rf / "soft").write_text("0\n", encoding="utf-8")
            except OSError:
                pass

    for udev_bin in ("/bin/udevadm", "/usr/bin/udevadm", "/sbin/udevadm"):
        if Path(udev_bin).exists():
            subprocess.run(
                [udev_bin, "trigger", "--action=add", "--subsystem-match=pci", "--subsystem-match=usb", "--subsystem-match=net"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run([udev_bin, "settle", "--timeout=4"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            break

    nm_init = Path("/etc/rc.d/init.d/networkmanager")
    if nm_init.is_file() and subprocess.run(["pgrep", "-x", "NetworkManager"], stdout=subprocess.DEVNULL).returncode != 0:
        subprocess.run([str(nm_init), "start"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    if shutil.which("nmcli"):
        subprocess.run(["nmcli", "radio", "wifi", "on"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    return 0


def do_power(action: str) -> int:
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
        return 1

    if action == "reboot":
        for cmd in (["/sbin/reboot"], ["/sbin/shutdown", "-r", "now"], ["/sbin/reboot", "-f"]):
            if Path(cmd[0]).exists():
                r = subprocess.run(cmd)
                if r.returncode == 0:
                    return 0
        return 1

    if action == "suspend":
        state_file = Path("/sys/power/state")
        if state_file.exists():
            try:
                state_file.write_text("mem\n", encoding="utf-8")
                return 0
            except OSError:
                return 1
        return 1

    return 2


def main() -> int:
    if len(sys.argv) < 2:
        return 2
    action = sys.argv[1].strip()
    if action in ("poweroff", "reboot", "suspend"):
        return do_power(action)
    if action == "wifi-recover":
        return recover_wifi()
    if action == "usb-wifi-eject":
        eject_usb_wifi_zerocd()
        return 0
    if action == "verify-user" and len(sys.argv) >= 3:
        username = sys.argv[2].strip()
        password = sys.stdin.readline().rstrip("\r\n")
        return 0 if verify_user(username, password) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
