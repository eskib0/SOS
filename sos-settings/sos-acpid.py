#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Daemon ACPI ligero (sos-acpid) sin systemd ni dependencias externas.
Escucha eventos de kernel en /dev/input/event* para:
  - Cierre de tapa de portátil (EV_SW / SW_LID = 1): bloquea sesión y suspende.
  - Botón físico de encendido (EV_KEY / KEY_POWER = 1): apaga limpiamente (o suspende).
Configuración opcional en /etc/sos-power.json:
  {"lid_action": "suspend", "power_button_action": "poweroff"}
"""

import json
import os
import select
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

EV_KEY = 0x01
EV_SW = 0x05
KEY_POWER = 116
SW_LID = 0x00

INPUT_EVENT_FMT = "llHHI"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

CONFIG_FILE = Path("/etc/sos-power.json")
LOG_FILE = Path("/var/log/sos-acpid.log")
PID_FILE = Path("/run/sos-acpid.pid")
HELPER_BIN = Path("/usr/local/bin/sos-power-helper")

_RUNNING = True


def _log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] [sos-acpid] {msg}\n"
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        sys.stderr.write(line)


def load_acpi_config(config_path: Path = CONFIG_FILE) -> dict:
    cfg = {"lid_action": "suspend", "power_button_action": "poweroff"}
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if data.get("lid_action") in ("suspend", "lock", "poweroff", "ignore"):
                    cfg["lid_action"] = data["lid_action"]
                if data.get("power_button_action") in ("poweroff", "suspend", "lock", "ignore"):
                    cfg["power_button_action"] = data["power_button_action"]
        except Exception:
            pass
    return cfg


def discover_acpi_input_devices(sys_input: Path = Path("/sys/class/input"), dev_input: Path = Path("/dev/input")) -> list[Path]:
    """Localiza nodos /dev/input/event* correspondientes a tapa (Lid Switch) y botón de encendido (Power Button)."""
    found = []
    if not sys_input.is_dir():
        return found
    for entry in sorted(sys_input.iterdir()):
        if not entry.name.startswith("event"):
            continue
        name_file = entry / "device" / "name"
        if not name_file.is_file():
            continue
        try:
            dev_name = name_file.read_text(encoding="utf-8", errors="replace").strip().lower()
        except OSError:
            continue
        if any(tok in dev_name for tok in ("lid switch", "power button", "sleep button", "acpi")):
            node = dev_input / entry.name
            if node.exists():
                found.append(node)
    return found


def _lock_active_sessions() -> None:
    """Dispara sos-login --lock en la sesión X11 activa si existe un usuario conectado en :0."""
    try:
        out = subprocess.check_output(["ps", "-eo", "user:32,comm"], text=True, timeout=3)
    except Exception:
        return
    users = set()
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[1] in ("xfce4-session", "xfwm4"):
            if parts[0] != "root":
                users.add(parts[0])
    for user in users:
        try:
            subprocess.Popen(
                [
                    "su", "-", user, "-c",
                    "DISPLAY=:0 XAUTHORITY=\"$HOME/.Xauthority\" /usr/local/bin/sos-login --lock >/dev/null 2>&1 &",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            pass


def handle_acpi_action(action: str, source: str) -> None:
    _log(f"Evento {source} -> acción '{action}'")
    if action == "ignore":
        return
    if action == "lock":
        _lock_active_sessions()
        return
    if action == "suspend":
        _lock_active_sessions()
        time.sleep(0.4)
        if HELPER_BIN.exists():
            subprocess.run([str(HELPER_BIN), "suspend"], timeout=15)
        return
    if action == "poweroff":
        if HELPER_BIN.exists():
            subprocess.run([str(HELPER_BIN), "poweroff"], timeout=15)
        else:
            subprocess.run(["/sbin/poweroff"], timeout=15)


def parse_input_event(raw: bytes) -> tuple[int, int, int] | None:
    if len(raw) < INPUT_EVENT_SIZE:
        return None
    _sec, _usec, ev_type, code, value = struct.unpack(INPUT_EVENT_FMT, raw[:INPUT_EVENT_SIZE])
    return ev_type, code, value


def _on_sigterm(_signum, _frame):
    global _RUNNING
    _RUNNING = False


def main() -> int:
    signal.signal(signal.SIGTERM, _on_sigterm)
    signal.signal(signal.SIGINT, _on_sigterm)
    try:
        PID_FILE.write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass

    fds: dict[int, Path] = {}
    for node in discover_acpi_input_devices():
        try:
            fd = os.open(str(node), os.O_RDONLY | os.O_NONBLOCK)
            fds[fd] = node
            _log(f"Escuchando dispositivo ACPI: {node}")
        except OSError as exc:
            _log(f"No se pudo abrir {node}: {exc}")

    if not fds:
        _log("No se detectaron dispositivos /dev/input ACPI (tapa/botón). Saliendo limpiamente.")
        return 0

    last_event_ts = 0.0
    try:
        while _RUNNING:
            try:
                ready, _, _ = select.select(list(fds.keys()), [], [], 2.0)
            except (InterruptedError, OSError):
                continue
            for fd in ready:
                try:
                    data = os.read(fd, INPUT_EVENT_SIZE * 8)
                except OSError:
                    continue
                offset = 0
                while offset + INPUT_EVENT_SIZE <= len(data):
                    parsed = parse_input_event(data[offset:offset + INPUT_EVENT_SIZE])
                    offset += INPUT_EVENT_SIZE
                    if not parsed:
                        continue
                    ev_type, code, value = parsed
                    now = time.monotonic()
                    if now - last_event_ts < 1.5:
                        continue
                    cfg = load_acpi_config()
                    if ev_type == EV_SW and code == SW_LID and value == 1:
                        last_event_ts = now
                        handle_acpi_action(cfg["lid_action"], "SW_LID(cerrada)")
                    elif ev_type == EV_KEY and code == KEY_POWER and value == 1:
                        last_event_ts = now
                        handle_acpi_action(cfg["power_button_action"], "KEY_POWER")
    finally:
        for fd in list(fds.keys()):
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
