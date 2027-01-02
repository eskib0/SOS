#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Panel desplegable grande de Reloj, Calendario y Notificaciones.
Se invoca al hacer clic en el reloj de xfce4-panel.
"""

import calendar
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango


CONFIG_PATH = Path.home() / ".config" / "mykos-sos" / "panel.json"
NOTIFY_LOG = Path.home() / ".cache" / "xfce4" / "notifyd" / "log"
PID_FILE = Path(f"/tmp/sos-calendar-panel-{os.getuid()}.pid")

DIAS_SEMANA = [
    "Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"
]
MESES = [
    "", "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre"
]
MESES_CAP = [m.capitalize() for m in MESES]


def detect_accent_color():
    gtk_css = Path.home() / ".config" / "gtk-3.0" / "gtk.css"
    try:
        if gtk_css.exists():
            txt = gtk_css.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"@define-color\s+theme_selected_bg_color\s+(#[0-9a-fA-F]{6})", txt)
            if m:
                return m.group(1)
    except Exception:
        pass
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("accent_color"):
                return data["accent_color"]
    except Exception:
        pass
    return "#3584e4"


def detect_panel_position():
    try:
        r = subprocess.run(
            ["xfconf-query", "-c", "xfce4-panel", "-p", "/panels/panel-1/position"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r.returncode == 0:
            out = r.stdout.strip()
            m = re.search(r"p=(\d+)", out)
            if m and int(m.group(1)) in (1, 2, 3, 6):
                return "top"
    except Exception:
        pass
    return "bottom"


def detect_panel_size():
    try:
        r = subprocess.run(
            ["xfconf-query", "-c", "xfce4-panel", "-p", "/panels/panel-1/size"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r.returncode == 0:
            return max(24, min(72, int(r.stdout.strip())))
    except Exception:
        pass
    return 40


def get_dnd_state():
    try:
        r = subprocess.run(
            ["xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if r.returncode == 0:
            return r.stdout.strip().lower() == "true"
    except Exception:
        pass
    return False


def set_dnd_state(enabled):
    if not shutil.which("xfconf-query"):
        return
    val = "true" if enabled else "false"
    r = subprocess.run(
        ["xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb", "-s", val],
        capture_output=True,
        text=True,
        timeout=2,
    )
    if r.returncode != 0:
        subprocess.run(
            [
                "xfconf-query", "-c", "xfce4-notifyd", "-p", "/do-not-disturb",
                "-n", "-t", "bool", "-s", val,
            ],
            capture_output=True,
            text=True,
            timeout=2,
        )


def read_notifications(limit=15):
    if not NOTIFY_LOG.exists():
        return []
    try:
        text = NOTIFY_LOG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []

    entries = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            if cur:
                entries.append(cur)
            ts = line[1:-1].strip()
            cur = {"time": ts, "app": "", "summary": "", "body": ""}
        elif cur is not None and "=" in line:
            k, v = line.split("=", 1)
            k = k.strip().lower()
            v = v.strip()
            if k == "app_name":
                cur["app"] = v
            elif k == "summary":
                cur["summary"] = v
            elif k == "body":
                cur["body"] = v
    if cur:
        entries.append(cur)

    entries.reverse()
    return entries[:limit]


def read_cpu_times():
    try:
        line = Path("/proc/stat").read_text().splitlines()[0]
        parts = [int(x) for x in line.split()[1:]]
        idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
        total = sum(parts)
        return idle, total
    except Exception:
        return 0, 0


def read_ram_usage():
    try:
        info = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 2:
                info[parts[0].rstrip(":")] = int(parts[1])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        if total_kb <= 0:
            return "—", 0.0
        used_kb = max(0, total_kb - avail_kb)
        pct = used_kb / total_kb
        used_gb = used_kb / (1024 * 1024)
        total_gb = total_kb / (1024 * 1024)
        return f"{used_gb:.1f} / {total_gb:.1f} GB", pct
    except Exception:
        return "—", 0.0


def read_uptime():
    try:
        secs = int(float(Path("/proc/uptime").read_text().split()[0]))
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        mins = rem // 60
        if days > 0:
            return f"{days}d {hours}h {mins}m"
        if hours > 0:
            return f"{hours}h {mins}m"
        return f"{mins}m"
    except Exception:
        return "—"


def detect_audio_backend():
    if shutil.which("pactl"):
        try:
            r = subprocess.run(["pactl", "info"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0:
                return "pactl"
        except Exception:
            pass
    if shutil.which("wpctl"):
        try:
            r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and "Volume:" in r.stdout:
                return "wpctl"
        except Exception:
            pass
    if shutil.which("amixer"):
        return "amixer"
    return None


def get_audio_state(backend):
    try:
        if backend == "wpctl":
            r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0:
                m = re.search(r"Volume:\s*([0-9.]+)", r.stdout)
                vol = int(round(float(m.group(1)) * 100)) if m else 75
                muted = "MUTED" in r.stdout.upper()
                return max(0, min(100, vol)), muted
        elif backend == "pactl":
            r = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=2)
            m = re.search(r"(\d+)%", r.stdout) if r.returncode == 0 else None
            vol = int(m.group(1)) if m else 75
            rm = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"], capture_output=True, text=True, timeout=2)
            muted = "yes" in rm.stdout.lower() if rm.returncode == 0 else False
            return max(0, min(100, vol)), muted
        elif backend == "amixer":
            r = subprocess.run(["amixer", "get", "Master"], capture_output=True, text=True, timeout=2)
            if r.returncode == 0:
                m = re.search(r"\[(\d+)%\]", r.stdout)
                vol = int(m.group(1)) if m else 75
                muted = "[off]" in r.stdout.lower()
                return max(0, min(100, vol)), muted
    except Exception:
        pass
    return 75, False


def set_audio_volume(backend, pct):
    pct = max(0, min(100, int(pct)))
    try:
        if backend == "wpctl":
            subprocess.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"], capture_output=True, timeout=2)
        elif backend == "pactl":
            subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"], capture_output=True, timeout=2)
        elif backend == "amixer":
            subprocess.run(["amixer", "sset", "Master", f"{pct}%"], capture_output=True, timeout=2)
    except Exception:
        pass


def list_audio_outputs(backend):
    """Devuelve ([(id, label), ...], default_id) para el selector rápido del panel."""
    items = []
    default_id = ""
    try:
        if backend == "pactl":
            rd = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=2)
            if rd.returncode == 0:
                default_id = rd.stdout.strip()
            rs = subprocess.run(["pactl", "list", "sinks"], capture_output=True, text=True, timeout=2)
            if rs.returncode == 0:
                cur_name, cur_desc = "", ""
                for ln in rs.stdout.splitlines():
                    if re.match(r"^Sink #\d+", ln):
                        if cur_name:
                            items.append((cur_name, cur_desc or cur_name))
                        cur_name, cur_desc = "", ""
                    else:
                        s = ln.strip()
                        if s.startswith("Name:"):
                            cur_name = s.split(":", 1)[1].strip()
                        elif s.startswith("Description:"):
                            cur_desc = s.split(":", 1)[1].strip()
                if cur_name:
                    items.append((cur_name, cur_desc or cur_name))
        elif backend == "wpctl":
            rs = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=2)
            if rs.returncode == 0:
                in_audio = False
                in_sinks = False
                for ln in rs.stdout.splitlines():
                    if ln.startswith("Audio"):
                        in_audio = True
                        continue
                    if in_audio and re.match(r"^[A-Z][a-z]+", ln):
                        break
                    if not in_audio:
                        continue
                    if "Sinks:" in ln:
                        in_sinks = True
                        continue
                    if in_sinks:
                        if any(k in ln for k in ("Sources:", "Filters:", "Streams:", "Devices:")):
                            break
                        m = re.search(r"(\*)?\s*(\d+)\.\s+(.+?)(?:\s+\[vol:[^\]]+\])?$", ln)
                        if m:
                            sid, desc = m.group(2).strip(), m.group(3).strip()
                            items.append((sid, desc))
                            if m.group(1):
                                default_id = sid
    except Exception:
        pass
    return items, default_id


def save_audio_output_autostart(backend, sink_id, sink_label="", cfg_dir=None, autostart_dir=None):
    """Persiste la salida de audio elegida desde el panel del reloj para conservarla tras reiniciar."""
    if not sink_id or backend not in ("pactl", "wpctl"):
        return
    try:
        import shlex as _shlex
        cdir = Path(cfg_dir) if cfg_dir is not None else (Path.home() / ".config" / "mykos-sos")
        adir = Path(autostart_dir) if autostart_dir is not None else (Path.home() / ".config" / "autostart")
        cdir.mkdir(parents=True, exist_ok=True)
        state_file = cdir / "audio-default.json"
        state = {}
        if state_file.is_file():
            try:
                state = json.loads(state_file.read_text(encoding="utf-8"))
            except Exception:
                state = {}
        backend_label = "PulseAudio/PipeWire" if backend == "pactl" else "PipeWire (wpctl)"
        state["backend"] = backend_label
        state["sink"] = sink_id
        if sink_label:
            state["sink_label"] = sink_label
        state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

        lines = [
            "#!/bin/sh",
            'mkdir -p "$HOME/.cache"',
            'exec >> "$HOME/.cache/sos-audio.log" 2>&1',
            "for _try in 1 2 3 4 5; do",
            "    sleep 1",
        ]
        if backend == "pactl":
            if state.get("card") and state.get("profile"):
                lines.append(
                    f"    pactl set-card-profile {_shlex.quote(state['card'])} {_shlex.quote(state['profile'])} >/dev/null 2>&1 || true"
                )
                lines.append("    sleep 0.5")
            lines.append(f"    if pactl set-default-sink {_shlex.quote(sink_id)} >/dev/null 2>&1; then exit 0; fi")
        else:
            s_lbl = _shlex.quote(sink_label or "")
            s_id = _shlex.quote(sink_id)
            lines.append(
                f"    RESOLVED_ID=$(python3 -c 'import re,subprocess,sys; lbl=sys.argv[1]; fb=sys.argv[2]; "
                f"out=subprocess.check_output([\"wpctl\",\"status\"],text=True); in_s=False\n"
                f"for ln in out.splitlines():\n"
                f"    if \"Sinks:\" in ln: in_s=True; continue\n"
                f"    if in_s and any(k in ln for k in (\"Sources:\",\"Filters:\",\"Streams:\")): break\n"
                f"    m=re.search(r\"(\\d+)\\.\\s+(.+?)(?:\\s+\\[vol:|$)\", ln) if in_s else None\n"
                f"    if m and lbl and lbl.lower() in m.group(2).strip().lower(): print(m.group(1)); sys.exit(0)\n"
                f"print(fb)' {s_lbl} {s_id} 2>/dev/null)"
            )
            lines.append('    if [ -n "$RESOLVED_ID" ] && wpctl set-default "$RESOLVED_ID" >/dev/null 2>&1; then exit 0; fi')
        lines.append("done")

        script_path = cdir / "audio-default.sh"
        script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(script_path, 0o755)

        adir.mkdir(parents=True, exist_ok=True)
        (adir / "sos-audio-default.desktop").write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=MyKOS SOS Audio Output\n"
            f'Exec="{script_path}"\n'
            "OnlyShowIn=XFCE;\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
    except OSError:
        pass


def set_audio_output(backend, sink_id, sink_label=""):
    if not sink_id:
        return
    try:
        if backend == "pactl":
            r = subprocess.run(["pactl", "set-default-sink", sink_id], capture_output=True, timeout=2)
            if r.returncode == 0:
                ri = subprocess.run(["pactl", "list", "short", "sink-inputs"], capture_output=True, text=True, timeout=2)
                if ri.returncode == 0:
                    for ln in ri.stdout.splitlines():
                        parts = ln.split()
                        if parts and parts[0].isdigit():
                            subprocess.run(["pactl", "move-sink-input", parts[0], sink_id], capture_output=True, timeout=2)
                save_audio_output_autostart(backend, sink_id, sink_label=sink_label)
        elif backend == "wpctl":
            r = subprocess.run(["wpctl", "set-default", sink_id], capture_output=True, timeout=2)
            if r.returncode == 0:
                save_audio_output_autostart(backend, sink_id, sink_label=sink_label)
    except Exception:
        pass


def set_audio_mute(backend, muted):
    try:
        if backend == "wpctl":
            subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"], capture_output=True, timeout=2)
        elif backend == "pactl":
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"], capture_output=True, timeout=2)
        elif backend == "amixer":
            subprocess.run(["amixer", "sset", "Master", "mute" if muted else "unmute"], capture_output=True, timeout=2)
    except Exception:
        pass


def read_battery_summary(power_supply_root=Path("/sys/class/power_supply")):
    """Devuelve (pct, status_es, is_low) si existe batería, o None en equipos de sobremesa."""
    if not power_supply_root.is_dir():
        return None
    for dev in sorted(power_supply_root.iterdir()):
        type_f = dev / "type"
        cap_f = dev / "capacity"
        if not (type_f.is_file() and cap_f.is_file()):
            continue
        try:
            if type_f.read_text(encoding="utf-8", errors="replace").strip().lower() != "battery":
                continue
            pct = max(0, min(100, int(cap_f.read_text(encoding="utf-8", errors="replace").strip())))
            st_raw = (dev / "status").read_text(encoding="utf-8", errors="replace").strip() if (dev / "status").is_file() else ""
            st_es = {"Charging": "Cargando", "Discharging": "Batería", "Full": "Completa", "Not charging": "Conectada"}.get(st_raw, st_raw or "Batería")
            is_low = (pct <= 15) and (st_raw == "Discharging")
            return pct, st_es, is_low
        except (OSError, ValueError):
            continue
    return None


def read_brightness_pct(backlight_root=Path("/sys/class/backlight")):
    if not backlight_root.is_dir():
        return None
    for dev in sorted(backlight_root.iterdir()):
        max_f = dev / "max_brightness"
        cur_f = dev / "brightness"
        if max_f.is_file() and cur_f.is_file():
            try:
                mx = int(max_f.read_text(encoding="utf-8").strip())
                cur = int(cur_f.read_text(encoding="utf-8").strip())
                if mx > 0:
                    return max(5, min(100, int(round(cur * 100.0 / mx))))
            except (OSError, ValueError):
                continue
    return None


def set_brightness_pct(pct):
    pct = max(5, min(100, int(pct)))
    try:
        subprocess.Popen(
            ["sudo", "-n", "/usr/local/bin/sos-power-helper", "brightness-set", str(pct)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def get_network_summary():
    if shutil.which("nmcli"):
        try:
            r = subprocess.run(
                ["nmcli", "-t", "-f", "TYPE,STATE,CONNECTION,DEVICE", "dev"],
                capture_output=True, text=True, timeout=2,
            )
            if r.returncode == 0 and r.stdout:
                wifi_conn = None
                eth_conn = None
                has_wifi = False
                for ln in r.stdout.splitlines():
                    parts = ln.split(":")
                    if len(parts) >= 4:
                        dtype, state, conn, dev = parts[0], parts[1], parts[2], parts[3]
                        if dtype == "wifi":
                            has_wifi = True
                            if state.startswith("connected") and conn:
                                wifi_conn = f"Wi-Fi: {conn} ({dev})"
                        elif dtype == "ethernet" and state.startswith("connected"):
                            eth_conn = f"Cable: {conn or dev}"
                if wifi_conn:
                    return wifi_conn, True
                if eth_conn:
                    return eth_conn, True
                if has_wifi:
                    return "Wi-Fi desconectado", False
        except Exception:
            pass
    try:
        r = subprocess.run(["ip", "-br", "addr"], capture_output=True, text=True, timeout=2)
        if r.returncode == 0:
            for ln in r.stdout.splitlines():
                parts = ln.split()
                if len(parts) >= 3 and parts[0] != "lo" and parts[1].upper() == "UP":
                    ip = parts[2].split("/")[0]
                    return f"Conectado: {parts[0]} ({ip})", True
    except Exception:
        pass
    return "Sin conexión de red", False


def toggle_existing_instance():
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            if old_pid != os.getpid():
                os.kill(old_pid, signal.SIGTERM)
                try:
                    PID_FILE.unlink()
                except OSError:
                    pass
                return True
        except ProcessLookupError:
            pass
        except Exception:
            pass
    try:
        PID_FILE.write_text(str(os.getpid()))
    except OSError:
        pass
    return False


class CalendarPanelWindow(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.accent = detect_accent_color()
        now = datetime.date.today()
        self.view_year = now.year
        self.view_month = now.month
        self.selected_date = now
        self._prev_cpu = read_cpu_times()
        self._audio_backend = detect_audio_backend()
        self._updating_audio = False
        self._loading = True

        self.set_title("MyKOS Reloj y Notificaciones")
        self.set_decorated(False)
        self.set_resizable(False)
        self.set_accept_focus(True)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_app_paintable(True)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            self.set_visual(visual)

        self._apply_css()
        self._build_ui()
        self._loading = False

        self._update_clock()
        self._update_stats()
        self._clock_timer = GLib.timeout_add(1000, self._update_clock)
        self._stats_timer = GLib.timeout_add(2000, self._update_stats)

        self._opened_at = time.monotonic()
        self._had_focus = False
        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-in-event", self._on_focus_in)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("destroy", self._on_destroy)
        self.connect("realize", lambda *_: GLib.idle_add(self._position_window))

    def _apply_css(self):
        css = f"""
        window.sos-cal-win {{
            background-color: transparent;
        }}
        .sos-cal-shell {{
            background-color: rgba(22, 24, 30, 0.96);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 18px;
            padding: 16px;
            color: #eef1f7;
        }}
        .sos-cal-divider {{
            background-color: rgba(255, 255, 255, 0.08);
            min-width: 1px;
        }}
        .sos-sec-title {{
            font-size: 13px;
            font-weight: 700;
            color: #ffffff;
        }}
        .sos-muted {{
            font-size: 11px;
            color: rgba(220, 226, 238, 0.62);
        }}
        .sos-notif-card {{
            background-color: rgba(255, 255, 255, 0.045);
            border: 1px solid rgba(255, 255, 255, 0.07);
            border-radius: 11px;
            padding: 9px 11px;
        }}
        .sos-notif-app {{
            font-size: 10px;
            font-weight: 700;
            color: {self.accent};
        }}
        .sos-notif-title {{
            font-size: 12px;
            font-weight: 600;
            color: #f3f5fa;
        }}
        .sos-notif-body {{
            font-size: 11px;
            color: rgba(220, 226, 238, 0.72);
        }}
        .sos-stats-box {{
            background-color: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(255, 255, 255, 0.07);
            border-radius: 12px;
            padding: 10px 12px;
        }}
        .sos-stat-label {{
            font-size: 11px;
            color: rgba(220, 226, 238, 0.72);
        }}
        .sos-stat-val {{
            font-size: 11px;
            font-weight: 700;
            color: #ffffff;
        }}
        .sos-clock-big {{
            font-size: 40px;
            font-weight: 700;
            color: #ffffff;
            letter-spacing: 1px;
        }}
        .sos-clock-sec {{
            font-size: 16px;
            font-weight: 600;
            color: {self.accent};
        }}
        .sos-date-full {{
            font-size: 13px;
            color: rgba(220, 226, 238, 0.80);
        }}
        .sos-month-title {{
            font-size: 14px;
            font-weight: 700;
            color: #ffffff;
        }}
        .sos-cal-dow {{
            font-size: 11px;
            font-weight: 700;
            color: rgba(220, 226, 238, 0.55);
            padding: 4px 0;
        }}
        button.sos-cal-day {{
            background-color: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 9px;
            min-width: 34px;
            min-height: 32px;
            padding: 0;
            color: #eef1f7;
            font-size: 12px;
            font-weight: 500;
            box-shadow: none;
        }}
        button.sos-cal-day:hover {{
            background-color: rgba(255, 255, 255, 0.09);
        }}
        button.sos-cal-day.other-month {{
            color: rgba(220, 226, 238, 0.28);
        }}
        button.sos-cal-day.weekend {{
            color: rgba(255, 190, 140, 0.88);
        }}
        button.sos-cal-day.selected {{
            border-color: {self.accent};
            background-color: rgba(53, 132, 228, 0.18);
        }}
        button.sos-cal-day.today {{
            background-color: {self.accent};
            color: #ffffff;
            font-weight: 700;
        }}
        button.sos-flat-btn {{
            background-color: rgba(255, 255, 255, 0.06);
            background-image: none;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 8px;
            padding: 4px 9px;
            color: #eef1f7;
            font-size: 11px;
            box-shadow: none;
        }}
        button.sos-flat-btn:hover {{
            background-color: rgba(255, 255, 255, 0.13);
        }}
        progressbar trough {{
            min-height: 6px;
            border-radius: 4px;
            background-color: rgba(255, 255, 255, 0.09);
        }}
        progressbar progress {{
            min-height: 6px;
            border-radius: 4px;
            background-color: {self.accent};
            background-image: none;
        }}
        """
        self.get_style_context().add_class("sos-cal-win")
        provider = Gtk.CssProvider()
        provider.load_from_data(css.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10,
        )

    def _build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_margin_top(6)
        outer.set_margin_bottom(6)
        outer.set_margin_start(6)
        outer.set_margin_end(6)

        shell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        shell.get_style_context().add_class("sos-cal-shell")

        # --- Columna Izquierda: Notificaciones y estado del equipo ---
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.set_size_request(315, 410)

        notif_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        n_title = Gtk.Label(label="Notificaciones")
        n_title.set_xalign(0)
        n_title.get_style_context().add_class("sos-sec-title")
        notif_hdr.pack_start(n_title, True, True, 0)

        btn_clear = Gtk.Button(label="Limpiar")
        btn_clear.get_style_context().add_class("sos-flat-btn")
        btn_clear.connect("clicked", self._on_clear_notifications)
        notif_hdr.pack_end(btn_clear, False, False, 0)
        left.pack_start(notif_hdr, False, False, 0)

        dnd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dnd_lbl = Gtk.Label(label="No molestar")
        dnd_lbl.set_xalign(0)
        dnd_lbl.get_style_context().add_class("sos-muted")
        self.dnd_switch = Gtk.Switch()
        self.dnd_switch.set_active(get_dnd_state())
        self.dnd_switch.connect("notify::active", self._on_dnd_toggled)
        dnd_row.pack_start(dnd_lbl, True, True, 0)
        dnd_row.pack_end(self.dnd_switch, False, False, 0)
        left.pack_start(dnd_row, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(210)
        self.notif_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        scroll.add(self.notif_box)
        left.pack_start(scroll, True, True, 0)
        self._populate_notifications()

        # Estado rápido del sistema
        stats_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        stats_box.get_style_context().add_class("sos-stats-box")

        cpu_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        c_l = Gtk.Label(label="CPU")
        c_l.get_style_context().add_class("sos-stat-label")
        self.cpu_val_lbl = Gtk.Label(label="0%")
        self.cpu_val_lbl.get_style_context().add_class("sos-stat-val")
        cpu_row.pack_start(c_l, False, False, 0)
        cpu_row.pack_end(self.cpu_val_lbl, False, False, 0)
        self.cpu_bar = Gtk.ProgressBar()
        stats_box.pack_start(cpu_row, False, False, 0)
        stats_box.pack_start(self.cpu_bar, False, False, 0)

        ram_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        r_l = Gtk.Label(label="Memoria RAM")
        r_l.get_style_context().add_class("sos-stat-label")
        self.ram_val_lbl = Gtk.Label(label="—")
        self.ram_val_lbl.get_style_context().add_class("sos-stat-val")
        ram_row.pack_start(r_l, False, False, 0)
        ram_row.pack_end(self.ram_val_lbl, False, False, 0)
        self.ram_bar = Gtk.ProgressBar()
        stats_box.pack_start(ram_row, False, False, 0)
        stats_box.pack_start(self.ram_bar, False, False, 0)

        foot_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.uptime_lbl = Gtk.Label(label="Encendido: —")
        self.uptime_lbl.set_xalign(0)
        self.uptime_lbl.get_style_context().add_class("sos-muted")
        btn_settings = Gtk.Button(label="Configuración")
        btn_settings.get_style_context().add_class("sos-flat-btn")
        btn_settings.connect("clicked", self._on_open_settings)
        foot_row.pack_start(self.uptime_lbl, True, True, 0)
        foot_row.pack_end(btn_settings, False, False, 0)
        stats_box.pack_start(foot_row, False, False, 2)

        left.pack_end(stats_box, False, False, 0)
        shell.pack_start(left, False, False, 0)

        # Divisor vertical
        div = Gtk.Box()
        div.get_style_context().add_class("sos-cal-divider")
        shell.pack_start(div, False, False, 0)

        # --- Columna Derecha: Reloj grande y calendario ---
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        right.set_size_request(315, 410)

        clock_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        clock_row.set_halign(Gtk.Align.START)
        self.clock_hm_lbl = Gtk.Label(label="00:00")
        self.clock_hm_lbl.get_style_context().add_class("sos-clock-big")
        self.clock_sec_lbl = Gtk.Label(label=":00")
        self.clock_sec_lbl.set_valign(Gtk.Align.END)
        self.clock_sec_lbl.set_margin_bottom(7)
        self.clock_sec_lbl.get_style_context().add_class("sos-clock-sec")
        clock_row.pack_start(self.clock_hm_lbl, False, False, 0)
        clock_row.pack_start(self.clock_sec_lbl, False, False, 0)
        right.pack_start(clock_row, False, False, 0)

        self.date_lbl = Gtk.Label(label="")
        self.date_lbl.set_xalign(0)
        self.date_lbl.get_style_context().add_class("sos-date-full")
        right.pack_start(self.date_lbl, False, False, 0)

        # Barra de navegación del calendario
        nav = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        nav.set_margin_top(6)
        btn_prev = Gtk.Button(label="◀")
        btn_prev.get_style_context().add_class("sos-flat-btn")
        btn_prev.connect("clicked", lambda *_: self._shift_month(-1))

        self.month_lbl = Gtk.Label(label="")
        self.month_lbl.get_style_context().add_class("sos-month-title")
        self.month_lbl.set_xalign(0.5)

        btn_next = Gtk.Button(label="▶")
        btn_next.get_style_context().add_class("sos-flat-btn")
        btn_next.connect("clicked", lambda *_: self._shift_month(1))

        btn_today = Gtk.Button(label="Hoy")
        btn_today.get_style_context().add_class("sos-flat-btn")
        btn_today.connect("clicked", self._on_go_today)

        nav.pack_start(btn_prev, False, False, 0)
        nav.pack_start(self.month_lbl, True, True, 0)
        nav.pack_start(btn_next, False, False, 0)
        nav.pack_start(btn_today, False, False, 4)
        right.pack_start(nav, False, False, 0)

        # Rejilla del calendario
        self.cal_grid = Gtk.Grid()
        self.cal_grid.set_column_homogeneous(True)
        self.cal_grid.set_row_spacing(4)
        self.cal_grid.set_column_spacing(4)
        right.pack_start(self.cal_grid, True, True, 2)
        self._render_calendar()

        # Controles rápidos: Volumen de Audio + Estado de Red / Wi-Fi
        quick_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        quick_box.get_style_context().add_class("sos-stats-box")

        vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mute_btn = Gtk.ToggleButton(label="♫")
        self.mute_btn.get_style_context().add_class("sos-flat-btn")
        self.mute_btn.set_tooltip_text("Silenciar / activar audio")
        self.mute_btn.connect("toggled", self._on_mute_toggled)

        vol_lbl = Gtk.Label(label="Volumen")
        vol_lbl.get_style_context().add_class("sos-stat-label")

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 2)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.set_hexpand(True)
        self.vol_scale.connect("value-changed", self._on_volume_changed)

        self.vol_pct_lbl = Gtk.Label(label="75%")
        self.vol_pct_lbl.get_style_context().add_class("sos-stat-val")
        self.vol_pct_lbl.set_size_request(36, -1)

        vol_row.pack_start(self.mute_btn, False, False, 0)
        vol_row.pack_start(vol_lbl, False, False, 0)
        vol_row.pack_start(self.vol_scale, True, True, 0)
        vol_row.pack_end(self.vol_pct_lbl, False, False, 0)
        quick_box.pack_start(vol_row, False, False, 0)

        out_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        out_lbl = Gtk.Label(label="Salida")
        out_lbl.get_style_context().add_class("sos-stat-label")
        self.audio_out_combo = Gtk.ComboBoxText()
        self.audio_out_combo.set_hexpand(True)
        self.audio_out_combo.connect("changed", self._on_audio_output_changed)
        btn_snd = Gtk.Button(label="Audio")
        btn_snd.get_style_context().add_class("sos-flat-btn")
        btn_snd.set_tooltip_text("Abrir ajustes completos de sonido y perfiles HDMI")
        btn_snd.connect("clicked", lambda *_: self._on_open_settings("sound"))
        out_row.pack_start(out_lbl, False, False, 0)
        out_row.pack_start(self.audio_out_combo, True, True, 0)
        out_row.pack_end(btn_snd, False, False, 0)
        quick_box.pack_start(out_row, False, False, 0)
        self._last_audio_sinks = None

        # Control rápido de brillo (solo visible en equipos con /sys/class/backlight)
        self._updating_bri = False
        self.bri_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bri_lbl = Gtk.Label(label="Brillo")
        bri_lbl.get_style_context().add_class("sos-stat-label")
        self.bri_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 5, 100, 5)
        self.bri_scale.set_draw_value(False)
        self.bri_scale.set_hexpand(True)
        self.bri_scale.connect("value-changed", self._on_brightness_changed)
        self.bri_pct_lbl = Gtk.Label(label="—")
        self.bri_pct_lbl.get_style_context().add_class("sos-stat-val")
        self.bri_pct_lbl.set_size_request(36, -1)
        self.bri_row.pack_start(bri_lbl, False, False, 0)
        self.bri_row.pack_start(self.bri_scale, True, True, 0)
        self.bri_row.pack_end(self.bri_pct_lbl, False, False, 0)
        self.bri_row.set_no_show_all(True)
        quick_box.pack_start(self.bri_row, False, False, 0)

        # Indicador de batería (solo visible en portátiles con /sys/class/power_supply)
        self._low_bat_warned = False
        self.bat_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bat_ico = self._safe_icon("battery-good-symbolic", 16, "⚡")
        self.bat_status_lbl = Gtk.Label(label="")
        self.bat_status_lbl.set_xalign(0)
        self.bat_status_lbl.get_style_context().add_class("sos-stat-label")
        btn_pwr = Gtk.Button(label="Energía")
        btn_pwr.get_style_context().add_class("sos-flat-btn")
        btn_pwr.connect("clicked", lambda *_: self._on_open_settings("power"))
        self.bat_row.pack_start(bat_ico, False, False, 0)
        self.bat_row.pack_start(self.bat_status_lbl, True, True, 0)
        self.bat_row.pack_end(btn_pwr, False, False, 0)
        self.bat_row.set_no_show_all(True)
        quick_box.pack_start(self.bat_row, False, False, 0)

        net_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        net_ico = self._safe_icon("network-wireless-symbolic", 16, "⇄")
        self.net_status_lbl = Gtk.Label(label="Red: comprobando...")
        self.net_status_lbl.set_xalign(0)
        self.net_status_lbl.set_ellipsize(Pango.EllipsizeMode.END)
        self.net_status_lbl.get_style_context().add_class("sos-stat-label")
        btn_net = Gtk.Button(label="Wi-Fi / Red")
        btn_net.get_style_context().add_class("sos-flat-btn")
        btn_net.connect("clicked", lambda *_: self._on_open_settings("network"))
        net_row.pack_start(net_ico, False, False, 0)
        net_row.pack_start(self.net_status_lbl, True, True, 0)
        net_row.pack_end(btn_net, False, False, 0)
        quick_box.pack_start(net_row, False, False, 0)

        right.pack_end(quick_box, False, False, 0)

        shell.pack_start(right, False, False, 0)
        outer.pack_start(shell, True, True, 0)
        self.add(outer)

    def _safe_icon(self, icon_name, size=16, fallback="•"):
        theme = Gtk.IconTheme.get_default()
        if theme and icon_name:
            candidates = [icon_name]
            if icon_name.endswith("-symbolic"):
                candidates.append(icon_name[:-9])
            for cand in candidates:
                try:
                    pb = theme.load_icon(cand, size, 0)
                    if pb:
                        return Gtk.Image.new_from_pixbuf(pb)
                except Exception:
                    pass
        lbl = Gtk.Label(label=fallback)
        return lbl

    def _populate_notifications(self):
        for child in self.notif_box.get_children():
            self.notif_box.remove(child)
        entries = read_notifications()
        if not entries:
            empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            empty.set_valign(Gtk.Align.CENTER)
            empty.set_margin_top(48)
            ico = self._safe_icon("notifications-disabled-symbolic", 36, "◉")
            lbl = Gtk.Label(label="Sin notificaciones pendientes")
            lbl.get_style_context().add_class("sos-muted")
            empty.pack_start(ico, False, False, 0)
            empty.pack_start(lbl, False, False, 0)
            self.notif_box.pack_start(empty, True, True, 0)
        else:
            for item in entries:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                card.get_style_context().add_class("sos-notif-card")

                top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                app_lbl = Gtk.Label(label=item.get("app") or "Sistema")
                app_lbl.set_xalign(0)
                app_lbl.get_style_context().add_class("sos-notif-app")
                ts_raw = item.get("time", "")
                ts_short = ts_raw[11:16] if len(ts_raw) >= 16 else ts_raw
                t_lbl = Gtk.Label(label=ts_short)
                t_lbl.get_style_context().add_class("sos-muted")
                top.pack_start(app_lbl, True, True, 0)
                top.pack_end(t_lbl, False, False, 0)
                card.pack_start(top, False, False, 0)

                if item.get("summary"):
                    s_lbl = Gtk.Label(label=item["summary"])
                    s_lbl.set_xalign(0)
                    s_lbl.set_ellipsize(Pango.EllipsizeMode.END)
                    s_lbl.get_style_context().add_class("sos-notif-title")
                    card.pack_start(s_lbl, False, False, 0)

                if item.get("body"):
                    b_lbl = Gtk.Label(label=item["body"])
                    b_lbl.set_xalign(0)
                    b_lbl.set_line_wrap(True)
                    b_lbl.set_max_width_chars(36)
                    b_lbl.get_style_context().add_class("sos-notif-body")
                    card.pack_start(b_lbl, False, False, 0)

                self.notif_box.pack_start(card, False, False, 0)
        self.notif_box.show_all()

    def _render_calendar(self):
        for child in self.cal_grid.get_children():
            self.cal_grid.remove(child)

        self.month_lbl.set_text(f"{MESES_CAP[self.view_month]} {self.view_year}")

        for col, dow in enumerate(["L", "M", "X", "J", "V", "S", "D"]):
            lbl = Gtk.Label(label=dow)
            lbl.get_style_context().add_class("sos-cal-dow")
            self.cal_grid.attach(lbl, col, 0, 1, 1)

        cal = calendar.Calendar(firstweekday=0)
        weeks = cal.monthdatescalendar(self.view_year, self.view_month)
        today = datetime.date.today()

        for row_idx, week in enumerate(weeks, start=1):
            for col_idx, day in enumerate(week):
                btn = Gtk.Button(label=str(day.day))
                ctx = btn.get_style_context()
                ctx.add_class("sos-cal-day")
                if day.month != self.view_month:
                    ctx.add_class("other-month")
                elif col_idx >= 5:
                    ctx.add_class("weekend")
                if day == self.selected_date:
                    ctx.add_class("selected")
                if day == today:
                    ctx.add_class("today")
                btn.connect("clicked", lambda *_a, d=day: self._on_day_clicked(d))
                self.cal_grid.attach(btn, col_idx, row_idx, 1, 1)

        self.cal_grid.show_all()

    def _on_day_clicked(self, day):
        self.selected_date = day
        if day.month != self.view_month or day.year != self.view_year:
            self.view_year = day.year
            self.view_month = day.month
        self._render_calendar()

    def _shift_month(self, delta):
        m = self.view_month + delta
        y = self.view_year
        if m < 1:
            m = 12
            y -= 1
        elif m > 12:
            m = 1
            y += 1
        self.view_month = m
        self.view_year = y
        self._render_calendar()

    def _on_go_today(self, *_args):
        today = datetime.date.today()
        self.view_year = today.year
        self.view_month = today.month
        self.selected_date = today
        self._render_calendar()

    def _update_clock(self):
        now = datetime.datetime.now()
        self.clock_hm_lbl.set_text(now.strftime("%H:%M"))
        self.clock_sec_lbl.set_text(now.strftime(":%S"))
        dow = DIAS_SEMANA[now.weekday()]
        self.date_lbl.set_text(f"{dow}, {now.day} de {MESES[now.month]} de {now.year}")
        return True

    def _update_stats(self):
        cur_idle, cur_total = read_cpu_times()
        prev_idle, prev_total = self._prev_cpu
        self._prev_cpu = (cur_idle, cur_total)
        dt = cur_total - prev_total
        di = cur_idle - prev_idle
        cpu_pct = max(0.0, min(1.0, (dt - di) / dt)) if dt > 0 else 0.0
        self.cpu_val_lbl.set_text(f"{int(cpu_pct * 100)}%")
        self.cpu_bar.set_fraction(cpu_pct)

        ram_txt, ram_pct = read_ram_usage()
        self.ram_val_lbl.set_text(ram_txt)
        self.ram_bar.set_fraction(ram_pct)

        self.uptime_lbl.set_text(f"Encendido: {read_uptime()}")

        if self._audio_backend is None:
            self._audio_backend = detect_audio_backend()
        if self._audio_backend and not self._updating_audio:
            self._updating_audio = True
            try:
                vol, muted = get_audio_state(self._audio_backend)
                self.vol_scale.set_value(vol)
                self.vol_pct_lbl.set_text("Sil." if muted else f"{vol}%")
                self.mute_btn.set_active(muted)
                self.mute_btn.set_label("⊘" if muted else "♫")
                sinks, def_sink = list_audio_outputs(self._audio_backend)
                sig = (tuple(sinks), def_sink)
                if sig != self._last_audio_sinks:
                    self._last_audio_sinks = sig
                    self.audio_out_combo.remove_all()
                    for sid, slabel in sinks:
                        short = slabel if len(slabel) <= 28 else slabel[:25] + "…"
                        self.audio_out_combo.append(sid, short)
                    if def_sink and any(s[0] == def_sink for s in sinks):
                        self.audio_out_combo.set_active_id(def_sink)
                    elif sinks:
                        self.audio_out_combo.set_active(0)
                    self.audio_out_combo.set_sensitive(bool(sinks))
            finally:
                self._updating_audio = False

        net_txt, _connected = get_network_summary()
        self.net_status_lbl.set_text(net_txt)

        bri = read_brightness_pct()
        if bri is not None:
            self._updating_bri = True
            try:
                self.bri_scale.set_value(bri)
                self.bri_pct_lbl.set_text(f"{bri}%")
                for ch in self.bri_row.get_children():
                    ch.show_all()
                self.bri_row.show()
            finally:
                self._updating_bri = False
        else:
            self.bri_row.hide()

        bat = read_battery_summary()
        if bat is not None:
            pct, st_es, is_low = bat
            self.bat_status_lbl.set_text(f"Batería: {pct}% ({st_es})" + (" · ¡Baja!" if is_low else ""))
            for ch in self.bat_row.get_children():
                ch.show_all()
            self.bat_row.show()
            if is_low and not self._low_bat_warned and shutil.which("notify-send"):
                self._low_bat_warned = True
                subprocess.Popen(
                    ["notify-send", "-u", "critical", "Batería baja", f"Queda un {pct}% de batería. Conecta el cargador."],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            elif not is_low:
                self._low_bat_warned = False
        else:
            self.bat_row.hide()
        return True

    def _on_brightness_changed(self, scale):
        if self._loading or self._updating_bri:
            return
        pct = int(scale.get_value())
        self.bri_pct_lbl.set_text(f"{pct}%")
        set_brightness_pct(pct)

    def _on_volume_changed(self, scale):
        if self._loading or self._updating_audio:
            return
        if self._audio_backend is None:
            self._audio_backend = detect_audio_backend()
        val = int(scale.get_value())
        self.vol_pct_lbl.set_text(f"{val}%")
        if self._audio_backend:
            set_audio_volume(self._audio_backend, val)

    def _on_mute_toggled(self, btn):
        if self._loading or self._updating_audio:
            return
        if self._audio_backend is None:
            self._audio_backend = detect_audio_backend()
        muted = btn.get_active()
        btn.set_label("⊘" if muted else "♫")
        self.vol_pct_lbl.set_text("Sil." if muted else f"{int(self.vol_scale.get_value())}%")
        if self._audio_backend:
            set_audio_mute(self._audio_backend, muted)

    def _on_audio_output_changed(self, combo):
        if self._loading or self._updating_audio:
            return
        if self._audio_backend is None:
            self._audio_backend = detect_audio_backend()
        sink_id = combo.get_active_id()
        sink_label = (combo.get_active_text() or "").strip()
        if self._audio_backend and sink_id:
            set_audio_output(self._audio_backend, sink_id, sink_label=sink_label)
            self._last_audio_sinks = None

    def _on_dnd_toggled(self, sw, _param):
        if self._loading:
            return
        set_dnd_state(sw.get_active())

    def _on_clear_notifications(self, *_args):
        try:
            if NOTIFY_LOG.exists():
                NOTIFY_LOG.write_text("", encoding="utf-8")
        except Exception:
            pass
        self._populate_notifications()

    def _on_open_settings(self, panel=None, *_args):
        self.close()
        for cmd in (["/usr/local/bin/sos-settings"], ["sos-settings"]):
            if shutil.which(cmd[0]) or Path(cmd[0]).exists():
                try:
                    full_cmd = cmd + ([panel] if isinstance(panel, str) and panel else [])
                    subprocess.Popen(
                        full_cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    return
                except Exception:
                    pass

    def _position_window(self, *_args):
        display = Gdk.Display.get_default()
        seat = display.get_default_seat() if display else None
        pointer = seat.get_pointer() if seat else None
        px, py = 0, 0
        monitor = None
        if pointer:
            _, px, py = pointer.get_position()
            monitor = display.get_monitor_at_point(px, py)
        if monitor is None and display:
            monitor = display.get_primary_monitor() or display.get_monitor(0)
        geom = monitor.get_geometry() if monitor else Gdk.Rectangle()
        if geom.width == 0:
            geom.width, geom.height = 1280, 720

        alloc = self.get_allocation()
        w = max(alloc.width, 690)
        h = max(alloc.height, 450)
        panel_pos = detect_panel_position()
        panel_size = detect_panel_size()
        margin = 10

        x = geom.x + geom.width - w - margin
        if px > 0:
            x = max(geom.x + margin, min(px - w // 2, geom.x + geom.width - w - margin))

        if panel_pos == "top":
            y = geom.y + panel_size + margin
        else:
            y = geom.y + geom.height - panel_size - h - margin

        self.move(int(x), int(y))
        self.present()
        return False

    def _on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def _on_focus_in(self, *_args):
        self._had_focus = True
        return False

    def _on_focus_out(self, *_args):
        if time.monotonic() - self._opened_at < 0.8 or not self._had_focus:
            return False
        GLib.timeout_add(160, self._close_if_unfocused)
        return False

    def _close_if_unfocused(self):
        if time.monotonic() - self._opened_at < 0.8 or not self._had_focus:
            return False
        if not self.is_active():
            self.close()
        return False

    def _on_destroy(self, *_args):
        try:
            if self._clock_timer:
                GLib.source_remove(self._clock_timer)
            if self._stats_timer:
                GLib.source_remove(self._stats_timer)
        except Exception:
            pass
        try:
            if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
        Gtk.main_quit()


def main():
    if toggle_existing_instance():
        return 0
    win = CalendarPanelWindow()
    win.show_all()
    win.present()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
