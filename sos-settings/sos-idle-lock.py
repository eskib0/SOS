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
        r = subprocess.run(["pgrep", "-f", "sos-login.*--lock"], capture_output=True, timeout=2)
        return r.returncode == 0
    except Exception:
        return False


def _on_sigterm(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _on_sigterm)
    signal.signal(signal.SIGINT, _on_sigterm)

    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, 0)
                return 0
        except Exception:
            pass
    try:
        PID_FILE.write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass

    locked_this_idle = False
    try:
        while _RUNNING:
            mins = load_idle_lock_minutes()
            if mins > 0:
                idle_s = get_idle_seconds()
                if idle_s is not None:
                    if idle_s >= mins * 60:
                        if not locked_this_idle and not _is_lock_screen_running():
                            locked_this_idle = True
                            lock_bin = "/usr/local/bin/sos-login" if Path("/usr/local/bin/sos-login").exists() else "sos-login"
                            if shutil.which(lock_bin):
                                subprocess.Popen(
                                    [lock_bin, "--lock"],
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    start_new_session=True,
                                )
                    else:
                        locked_this_idle = False
            time.sleep(5)
    finally:
        try:
            if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
