#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Watcher ligero de bloqueo automático por inactividad X11 (sos-idle-lock).
Consulta el tiempo de inactividad real mediante libXss (XScreenSaverQueryInfo) o xprintidle
y dispara `sos-login --lock` al superar los minutos configurados en ~/.config/mykos-sos/power.json.
"""

import ctypes
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

CONFIG_PATH = Path.home() / ".config" / "mykos-sos" / "power.json"
PID_FILE = Path(f"/tmp/sos-idle-lock-{os.getuid()}.pid")
_RUNNING = True


class _XScreenSaverInfo(ctypes.Structure):
    _fields_ = [
        ("window", ctypes.c_ulong),
        ("state", ctypes.c_int),
        ("kind", ctypes.c_int),
        ("til_or_since", ctypes.c_ulong),
        ("idle", ctypes.c_ulong),
        ("event_mask", ctypes.c_ulong),
    ]


def load_idle_lock_minutes(config_path: Path = CONFIG_PATH) -> int:
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return max(0, int(data.get("idle_lock_minutes", 0)))
        except Exception:
            pass
    return 0


def _get_x11_idle_ms_ctypes() -> int | None:
    if not os.environ.get("DISPLAY"):
        return None
    try:
        xlib = ctypes.cdll.LoadLibrary("libX11.so.6")
        xss = ctypes.cdll.LoadLibrary("libXss.so.1")
    except OSError:
        return None
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    xlib.XOpenDisplay.restype = ctypes.c_void_p
    xlib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    xlib.XDefaultRootWindow.restype = ctypes.c_ulong
    xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
    xss.XScreenSaverAllocInfo.restype = ctypes.POINTER(_XScreenSaverInfo)
    xss.XScreenSaverQueryInfo.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XScreenSaverInfo)]
    xss.XScreenSaverQueryInfo.restype = ctypes.c_int
    xlib.XFree.argtypes = [ctypes.c_void_p]

    dpy = xlib.XOpenDisplay(None)
    if not dpy:
        return None
    try:
        root = xlib.XDefaultRootWindow(dpy)
        info = xss.XScreenSaverAllocInfo()
        if not info:
            return None
        try:
            if xss.XScreenSaverQueryInfo(dpy, root, info) != 0:
                return int(info.contents.idle)
        finally:
            xlib.XFree(info)
    finally:
        xlib.XCloseDisplay(dpy)
    return None


def get_idle_seconds() -> int | None:
    ms = _get_x11_idle_ms_ctypes()
    if ms is not None:
        return ms // 1000
    if shutil.which("xprintidle"):
        try:
            r = subprocess.run(["xprintidle"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip().isdigit():
                return int(r.stdout.strip()) // 1000
        except Exception:
            pass
    return None


def _is_lock_screen_running() -> bool:
    try:
        r = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "sos-login.*--lock"], capture_output=True, timeout=2)
        return r.returncode == 0
    except Exception:
        return False


def evaluate_lock_watchdog(lock_engaged: bool, proc_returncode: int | None) -> tuple[bool, bool]:
    """
    Evalúa el estado del subproceso `sos-login --lock` vigilado:
    - Si sigue corriendo (returncode is None): mantiene lock_engaged=True, relaunch=False.
    - Si salió con código 0 (desbloqueo legítimo con contraseña): lock_engaged=False, relaunch=False.
    - Si murió con código != 0 (pkill / SIGTERM / SIGKILL / crash): mantiene lock_engaged=True y fuerza relaunch=True.
    """
    if not lock_engaged:
        return False, False
    if proc_returncode is None:
        return True, False
    if proc_returncode == 0:
        return False, False
    return True, True


def _spawn_locker() -> subprocess.Popen | None:
    lock_bin = "/usr/local/bin/sos-login" if Path("/usr/local/bin/sos-login").exists() else "sos-login"
    if not shutil.which(lock_bin):
        return None
    try:
        return subprocess.Popen(
            [lock_bin, "--lock"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return None


def _on_sigterm(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _on_sigterm)
    signal.signal(signal.SIGINT, _on_sigterm)

    if PID_FILE.exists() and not PID_FILE.is_symlink():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            if old_pid != os.getpid():
                cmdline_f = Path(f"/proc/{old_pid}/cmdline")
                if not cmdline_f.is_file() or b"sos-idle-lock" in cmdline_f.read_bytes():
                    os.kill(old_pid, 0)
                    return 0
        except Exception:
            pass
    try:
        if PID_FILE.is_symlink():
            PID_FILE.unlink()
        PID_FILE.write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass

    locked_this_idle = False
    lock_engaged = False
    lock_proc: subprocess.Popen | None = None
    try:
        while _RUNNING:
            if lock_engaged and lock_proc is not None:
                rc = lock_proc.poll()
                lock_engaged, relaunch = evaluate_lock_watchdog(lock_engaged, rc)
                if relaunch:
                    if not _is_lock_screen_running():
                        lock_proc = _spawn_locker()
                        lock_engaged = lock_proc is not None
                elif not lock_engaged:
                    lock_proc = None

            mins = load_idle_lock_minutes()
            if mins > 0:
                idle_s = get_idle_seconds()
                if idle_s is not None:
                    if idle_s >= mins * 60:
                        if not locked_this_idle and not lock_engaged and not _is_lock_screen_running():
                            locked_this_idle = True
                            lock_proc = _spawn_locker()
                            lock_engaged = lock_proc is not None
                    elif not lock_engaged:
                        locked_this_idle = False
            time.sleep(1.5 if lock_engaged else 5.0)
    finally:
        try:
            if PID_FILE.exists() and not PID_FILE.is_symlink() and PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
