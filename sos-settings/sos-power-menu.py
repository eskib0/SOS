#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Menú flotante moderno de energía y sesión.
Se invoca desde el botón de apagado de xfce4-panel.
"""

import getpass
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk


CONFIG_PATH = Path.home() / ".config" / "mykos-sos" / "panel.json"
PID_FILE = Path(f"/tmp/sos-power-menu-{os.getuid()}.pid")
POWER_LOG = Path.home() / ".cache" / "sos-power.log"

DEFAULT_POWER_OPTIONS = {
    "lock": True,
    "logout": True,
    "suspend": True,
    "restart": True,
    "shutdown": True,
}


def load_config():
    cfg = {
        "power_mode": "icon_only",
        "power_options": dict(DEFAULT_POWER_OPTIONS),
        "accent_color": "#3584e4",
    }
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
                opts = dict(DEFAULT_POWER_OPTIONS)
                if isinstance(data.get("power_options"), dict):
                    opts.update(data["power_options"])
                cfg["power_options"] = opts
    except Exception:
        pass
    return cfg


def detect_accent_color(cfg):
    gtk_css = Path.home() / ".config" / "gtk-3.0" / "gtk.css"
    try:
        if gtk_css.exists():
            txt = gtk_css.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"@define-color\s+theme_selected_bg_color\s+(#[0-9a-fA-F]{6})", txt)
            if m:
                return m.group(1)
    except Exception:
        pass
    return cfg.get("accent_color", "#3584e4")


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


def get_uptime_text():
    try:
        secs = int(float(Path("/proc/uptime").read_text().split()[0]))
        days, rem = divmod(secs, 86400)
        hours, rem = divmod(rem, 3600)
        mins = rem // 60
        if days > 0:
            return f"Activo {days}d {hours}h {mins}m"
        if hours > 0:
            return f"Activo {hours}h {mins}m"
        return f"Activo {mins}m"
    except Exception:
        return "Sesión activa"


def _log_power(message):
    try:
        POWER_LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with POWER_LOG.open("a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {message}\n")
    except Exception:
        pass


def _notify_power_error(title, body):
    _log_power(f"ERROR {title}: {body}")
    if shutil.which("notify-send"):
        try:
            subprocess.Popen(
                ["notify-send", "-u", "critical", "-i", "dialog-error", title, body],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return
        except Exception:
            pass
    try:
        dlg = Gtk.MessageDialog(
            flags=0,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.OK,
            text=title,
        )
        dlg.format_secondary_text(body)
        dlg.run()
        dlg.destroy()
    except Exception:
        pass


def run_detached(candidates):
    for cmd in candidates:
        if shutil.which(cmd[0]):
            try:
                subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return True
            except Exception as exc:
                _log_power(f"run_detached fallo en {cmd!r}: {exc}")
                continue
    return False


def run_power_candidates(candidates, action_label="Acción de energía", timeout=8):
    """Prueba cada candidato en orden esperando su salida; si todos fallan, registra y notifica."""
    errors = []
    for cmd in candidates:
        if not cmd or not shutil.which(cmd[0]):
            errors.append(f"{cmd[0] if cmd else '?'}: no encontrado")
            continue
        try:
            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if res.returncode == 0:
                _log_power(f"OK {action_label}: {' '.join(cmd)}")
                return True, ""
            detail = (res.stderr or res.stdout or "").strip().splitlines()
            short = detail[-1] if detail else f"código {res.returncode}"
            errors.append(f"{' '.join(cmd)} -> rc={res.returncode} ({short})")
            _log_power(f"FAIL {action_label}: {' '.join(cmd)} rc={res.returncode} stderr={res.stderr!r}")
        except subprocess.TimeoutExpired:
            # Si poweroff/reboot/suspend ya está deteniendo o congelando el sistema, el timeout es esperable.
            _log_power(f"TIMEOUT (en curso) {action_label}: {' '.join(cmd)}")
            return True, ""
        except Exception as exc:
            errors.append(f"{' '.join(cmd)} -> {exc}")
            _log_power(f"EXC {action_label}: {' '.join(cmd)}: {exc}")

    summary = errors[-1] if errors else "Ningún comando disponible"
    _notify_power_error(
        f"No se pudo {action_label}",
        f"{summary}\nConsulta {POWER_LOG} para más detalles.",
    )
    return False, summary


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


class PowerMenuWindow(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.cfg = load_config()
        self.accent = detect_accent_color(self.cfg)
        self._armed_action = None

        self.set_title("MyKOS Energía")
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

        self._opened_at = time.monotonic()
        self._had_focus = False
        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-in-event", self._on_focus_in)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("destroy", self._on_destroy)
        self.connect("realize", lambda *_: GLib.idle_add(self._position_window))

    def _apply_css(self):
        css = f"""
        window.sos-power-win {{
            background-color: transparent;
        }}
        .sos-power-card {{
            background-color: rgba(24, 26, 32, 0.96);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 16px;
            padding: 14px;
            color: #eef1f7;
        }}
        .sos-power-header {{
            padding: 4px 6px 10px 6px;
            border-bottom: 1px solid rgba(255, 255, 255, 0.08);
            margin-bottom: 8px;
        }}
        .sos-power-avatar {{
            background-color: {self.accent};
            color: #ffffff;
            border-radius: 999px;
            min-width: 38px;
            min-height: 38px;
            font-weight: 700;
            font-size: 15px;
        }}
        .sos-power-user {{
            font-size: 14px;
            font-weight: 700;
            color: #ffffff;
        }}
        .sos-power-meta {{
            font-size: 11px;
            color: rgba(220, 226, 238, 0.68);
        }}
        button.sos-power-item {{
            background-color: rgba(255, 255, 255, 0.03);
            background-image: none;
            border: 1px solid transparent;
            border-radius: 11px;
            padding: 9px 12px;
            color: #eef1f7;
            box-shadow: none;
            transition: background-color 120ms ease;
        }}
        button.sos-power-item:hover {{
            background-color: rgba(255, 255, 255, 0.09);
            border-color: rgba(255, 255, 255, 0.10);
        }}
        button.sos-power-item.danger:hover {{
            background-color: rgba(224, 27, 36, 0.22);
            border-color: rgba(224, 27, 36, 0.45);
        }}
        button.sos-power-item.warn:hover {{
            background-color: rgba(230, 97, 0, 0.22);
            border-color: rgba(230, 97, 0, 0.45);
        }}
        .sos-power-item-title {{
            font-size: 13px;
            font-weight: 600;
            color: #f4f6fb;
        }}
        .sos-power-item-sub {{
            font-size: 11px;
            color: rgba(220, 226, 238, 0.62);
        }}
        .sos-power-footer {{
            margin-top: 8px;
            padding-top: 8px;
            border-top: 1px solid rgba(255, 255, 255, 0.08);
        }}
        button.sos-power-settings {{
            background-color: transparent;
            background-image: none;
            border: none;
            border-radius: 8px;
            padding: 5px 8px;
            color: rgba(220, 226, 238, 0.72);
            font-size: 11px;
            box-shadow: none;
        }}
        button.sos-power-settings:hover {{
            background-color: rgba(255, 255, 255, 0.08);
            color: #ffffff;
        }}
        """
        self.get_style_context().add_class("sos-power-win")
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

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.get_style_context().add_class("sos-power-card")
        card.set_size_request(280, -1)

        # Cabecera usuario
        user = getpass.getuser()
        host = socket.gethostname()
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("sos-power-header")

        avatar = Gtk.Label(label=(user[:1] or "U").upper())
        avatar.get_style_context().add_class("sos-power-avatar")
        avatar.set_valign(Gtk.Align.CENTER)
        header.pack_start(avatar, False, False, 0)

        user_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        u_lbl = Gtk.Label(label=user)
        u_lbl.set_xalign(0)
        u_lbl.get_style_context().add_class("sos-power-user")
        m_lbl = Gtk.Label(label=f"{host} · {get_uptime_text()}")
        m_lbl.set_xalign(0)
        m_lbl.get_style_context().add_class("sos-power-meta")
        user_box.pack_start(u_lbl, False, False, 0)
        user_box.pack_start(m_lbl, False, False, 0)
        header.pack_start(user_box, True, True, 0)
        card.pack_start(header, False, False, 0)

        # Acciones configurables
        opts = self.cfg.get("power_options", DEFAULT_POWER_OPTIONS)
        actions = [
            (
                "lock",
                "Bloquear pantalla",
                "Protege tu sesión actual",
                "system-lock-screen-symbolic",
                "",
                self._act_lock,
            ),
            (
                "logout",
                "Cerrar sesión",
                "Salir al gestor de acceso",
                "system-log-out-symbolic",
                "",
                self._act_logout,
            ),
            (
                "suspend",
                "Suspender",
                "Modo de bajo consumo en RAM",
                "weather-clear-night-symbolic",
                "",
                self._act_suspend,
            ),
            (
                "restart",
                "Reiniciar",
                "Reinicia MyKOS SOS",
                "system-reboot-symbolic",
                "warn",
                self._act_restart,
            ),
            (
                "shutdown",
                "Apagar",
                "Apaga el equipo de forma segura",
                "system-shutdown-symbolic",
                "danger",
                self._act_shutdown,
            ),
        ]

        shown = 0
        for key, title, sub, icon_name, tone, handler in actions:
            if opts.get(key, True):
                card.pack_start(
                    self._make_action_btn(title, sub, icon_name, tone, handler),
                    False, False, 0,
                )
                shown += 1

        if shown == 0:
            card.pack_start(
                self._make_action_btn(
                    "Apagar",
                    "Apaga el equipo de forma segura",
                    "system-shutdown-symbolic",
                    "danger",
                    self._act_shutdown,
                ),
                False, False, 0,
            )

        # Pie con acceso a ajustes
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.get_style_context().add_class("sos-power-footer")
        btn_cfg = Gtk.Button()
        btn_cfg.get_style_context().add_class("sos-power-settings")
        cfg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        cfg_box.pack_start(Gtk.Image.new_from_icon_name("preferences-system-symbolic", Gtk.IconSize.MENU), False, False, 0)
        cfg_box.pack_start(Gtk.Label(label="Configurar botón de energía"), False, False, 0)
        btn_cfg.add(cfg_box)
        btn_cfg.connect("clicked", self._act_open_settings)
        footer.pack_start(btn_cfg, True, True, 0)
        card.pack_start(footer, False, False, 0)

        outer.pack_start(card, True, True, 0)
        self.add(outer)

    def _make_action_btn(self, title, sub, icon_name, tone, callback):
        btn = Gtk.Button()
        ctx = btn.get_style_context()
        ctx.add_class("sos-power-item")
        if tone:
            ctx.add_class(tone)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        img = Gtk.Image.new_from_icon_name(icon_name, Gtk.IconSize.LARGE_TOOLBAR)
        img.set_pixel_size(20)
        row.pack_start(img, False, False, 2)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        t_lbl = Gtk.Label(label=title)
        t_lbl.set_xalign(0)
        t_lbl.get_style_context().add_class("sos-power-item-title")
        s_lbl = Gtk.Label(label=sub)
        s_lbl.set_xalign(0)
        s_lbl.get_style_context().add_class("sos-power-item-sub")
        vbox.pack_start(t_lbl, False, False, 0)
        vbox.pack_start(s_lbl, False, False, 0)
        row.pack_start(vbox, True, True, 0)

        btn.add(row)
        btn.connect("clicked", lambda *_: callback())
        return btn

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
        w = max(alloc.width, 292)
        h = max(alloc.height, 260)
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
            if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
        Gtk.main_quit()

    def _act_lock(self):
        self.close()
        run_detached([
            ["/usr/local/bin/sos-login", "--lock"],
            ["sos-login", "--lock"],
        ])

    def _act_logout(self):
        self.close()
        uid = os.getuid()
        user = getpass.getuser()
        try:
            Path(f"/tmp/.sos-logout-{uid}").write_text("1\n", encoding="utf-8")
        except Exception:
            pass
        try:
            Path(f"/tmp/.sos-autostartx-{uid}").unlink(missing_ok=True)
        except Exception:
            pass
        subprocess.Popen(
            [
                "/bin/sh",
                "-c",
                f"sleep 0.2; pkill -TERM -u {user} -x xfce4-session 2>/dev/null || true; "
                f"pkill -TERM -u {user} -x xfce4-panel 2>/dev/null || true; "
                f"pkill -TERM -u {user} -x xfdesktop 2>/dev/null || true; "
                f"pkill -TERM -u {user} -x Thunar 2>/dev/null || true; "
                f"pkill -TERM -u {user} -x xfwm4 2>/dev/null || true; "
                f"sleep 0.5; pkill -TERM -u {user} -x xinit 2>/dev/null || true",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def _act_suspend(self):
        self.close()
        # Bloquear la sesión antes de suspender para no volver con el escritorio abierto
        if run_detached([
            ["/usr/local/bin/sos-login", "--lock"],
            ["sos-login", "--lock"],
        ]):
            time.sleep(0.35)
        run_power_candidates(
            [
                ["sudo", "-n", "/usr/local/bin/sos-power-helper", "suspend"],
                ["/usr/local/bin/sos-power-helper", "suspend"],
            ],
            action_label="suspender el equipo",
            timeout=10,
        )

    def _act_restart(self):
        self.close()
        marker = Path(f"/tmp/.sos-logout-{os.getuid()}")
        ok, _ = run_power_candidates(
            [
                ["sudo", "-n", "/usr/local/bin/sos-power-helper", "reboot"],
                ["sudo", "-n", "/sbin/reboot"],
                ["sudo", "-n", "/sbin/shutdown", "-r", "now"],
                ["/sbin/reboot"],
            ],
            action_label="reiniciar el equipo",
            timeout=8,
        )
        if ok:
            try:
                marker.write_text("1\n", encoding="utf-8")
            except Exception:
                pass
        else:
            try:
                marker.unlink(missing_ok=True)
            except Exception:
                pass

    def _act_shutdown(self):
        self.close()
        marker = Path(f"/tmp/.sos-logout-{os.getuid()}")
        ok, _ = run_power_candidates(
            [
                ["sudo", "-n", "/usr/local/bin/sos-power-helper", "poweroff"],
                ["sudo", "-n", "/sbin/poweroff"],
                ["sudo", "-n", "/sbin/shutdown", "-h", "now"],
                ["/sbin/poweroff"],
            ],
            action_label="apagar el equipo",
            timeout=8,
        )
        if ok:
            try:
                marker.write_text("1\n", encoding="utf-8")
            except Exception:
                pass
        else:
            try:
                marker.unlink(missing_ok=True)
            except Exception:
                pass

    def _act_open_settings(self, *_args):
        self.close()
        run_detached([
            ["/usr/local/bin/sos-settings", "appearance"],
            ["sos-settings", "appearance"],
        ])


def main():
    if toggle_existing_instance():
        return 0
    win = PowerMenuWindow()
    win.show_all()
    win.present()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
