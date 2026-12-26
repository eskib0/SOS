#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Helper privilegiado de energía y verificación de bloqueo (sos-power-helper)
Invocado mediante: sudo -n /usr/local/bin/sos-power-helper <poweroff|reboot|suspend|verify-user> [usuario]
"""

import ctypes
import ctypes.util
import hmac
import os
import pwd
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
    if action == "verify-user" and len(sys.argv) >= 3:
        username = sys.argv[2].strip()
        password = sys.stdin.readline().rstrip("\r\n")
        return 0 if verify_user(username, password) else 1
    return 2


if __name__ == "__main__":
    sys.exit(main())
