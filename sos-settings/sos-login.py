#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Pantalla Gráfica de Inicio de Sesión (sos-login)
Greeter minimalista en GTK3 con fondo oficial 4K, reloj en vivo,
animación de entrada suave y autenticación nativa contra /etc/shadow + libcrypt.
"""

import argparse
import ctypes
import ctypes.util
import fcntl
import getpass
import hmac
import json
import locale
import os
import pwd
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

EXIT_OK = 0
EXIT_LOCKED_ABORT = 1
EXIT_POWEROFF = 10
EXIT_REBOOT = 11
EXIT_SUSPEND = 12

FAILLOCK_FILE = Path("/var/lib/sos/faillock.json")
FAILLOCK_WINDOW_SEC = 900


def _faillock_delay(fails: int) -> int:
    if fails >= 8:
        return 300
    if fails >= 5:
        return 60
    if fails >= 3:
        return 15
    return 0


def _faillock_check_root(username: str, faillock_file: Path = FAILLOCK_FILE) -> int:
    if os.geteuid() != 0 or not faillock_file.is_file():
        return 0
    try:
        data = json.loads(faillock_file.read_text(encoding="utf-8"))
        entry = data.get(username) if isinstance(data, dict) else None
        if isinstance(entry, dict):
            rem = float(entry.get("locked_until", 0.0)) - time.time()
            if rem > 0:
                return max(1, int(rem) + 1)
    except Exception:
        pass
    return 0


def _faillock_record_root(username: str, success: bool, faillock_file: Path = FAILLOCK_FILE) -> int:
    if os.geteuid() != 0:
        return 0
    now_ts = time.time()
    try:
        faillock_file.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(faillock_file.parent, 0o700)
        lock_fd = os.open(str(faillock_file.parent / ".faillock.lock"), os.O_CREAT | os.O_RDWR, 0o600)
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
                fails = int(prev.get("fails", 0))
                if now_ts - float(prev.get("last_fail", 0.0)) > FAILLOCK_WINDOW_SEC:
                    fails = 0
                fails += 1
                delay = _faillock_delay(fails)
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
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)
    except OSError:
        return 0

WALLPAPER_CANDIDATES = [
    "/usr/share/backgrounds/sos/sos-wallpaper.jpg",
    "/usr/share/backgrounds/sos/sos-wallpaper.png",
    "/usr/share/sos/mykos-sos-boot.png",
    str(Path(__file__).resolve().parent / "assets" / "wallpapers" / "sos-wallpaper.jpg"),
]

LOGO_CANDIDATES = [
    "/usr/share/pixmaps/mykos-sos.png",
    str(Path(__file__).resolve().parent / "assets" / "mykos-sos.png"),
]

DAYS_ES = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
MONTHS_ES = [
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
]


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


_LIBCRYPT = _load_libcrypt()


def list_human_users():
    """Devuelve usuarios humanos del sistema (UID >= 1000 con shell válido)."""
    users = []
    invalid_shells = {"/sbin/nologin", "/usr/sbin/nologin", "/bin/false", "/usr/bin/false"}
    try:
        for entry in pwd.getpwall():
            if entry.pw_uid >= 1000 and entry.pw_name != "nobody":
                if entry.pw_shell not in invalid_shells:
                    users.append(entry.pw_name)
    except Exception:
        pass
    if not users:
        users = ["sos"]
    return sorted(set(users))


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


def verify_password(username: str, password: str, preview: bool = False) -> tuple[bool, str]:
    """Verifica la contraseña del usuario contra /etc/shadow usando libcrypt."""
    if preview:
        if not password:
            return False, "Introduce una contraseña (modo vista previa)."
        return True, "Autenticación correcta (vista previa)."

    if not username or not username.isascii():
        return False, "Selecciona o escribe un usuario válido."

    try:
        pwd.getpwnam(username)
    except KeyError:
        return False, "Credenciales inválidas."

    rem_lock = _faillock_check_root(username)
    if rem_lock > 0:
        return False, f"Demasiados intentos fallidos. Bloqueo temporal ({rem_lock} s)."

    shadow_path = Path("/etc/shadow")
    if not shadow_path.exists():
        return False, "No se encontró /etc/shadow."

    try:
        shadow_hash = None
        for line in shadow_path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(":")
            if len(parts) >= 2 and parts[0] == username:
                shadow_hash = parts[1]
                break
    except PermissionError:
        try:
            proc = subprocess.run(
                ["sudo", "-n", "/usr/local/bin/sos-power-helper", "verify-user", username],
                input=password + "\n",
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=5,
            )
            if proc.returncode == 0:
                return True, "Acceso concedido."
            if proc.returncode == 3:
                err_txt = (proc.stderr or "").strip()
                wait_s = err_txt.split("LOCKED:", 1)[1].strip() if "LOCKED:" in err_txt else "15"
                return False, f"Demasiados intentos fallidos. Bloqueo temporal ({wait_s} s)."
            return False, "Contraseña incorrecta. Inténtalo de nuevo."
        except Exception:
            return False, "Permisos insuficientes para validar credenciales."

    if shadow_hash is None:
        return False, "Credenciales inválidas."

    if shadow_hash in ("!", "*", "!!", "!*"):
        return False, "Esta cuenta está bloqueada."

    # En sistema instalado en disco NUNCA permitir login/desbloqueo con hash vacío en /etc/shadow
    if shadow_hash == "":
        if username == "sos" and _is_live_session():
            _faillock_record_root(username, True)
            return True, "Acceso Live permitido."
        return False, "Cuenta sin contraseña configurada (acceso denegado por seguridad)."

    if not password:
        delay = _faillock_record_root(username, False)
        if delay > 0:
            return False, f"Introduce tu contraseña (bloqueo {delay} s)."
        return False, "Introduce tu contraseña."

    if _LIBCRYPT is None:
        return False, "No se pudo cargar libcrypt del sistema."

    computed = _LIBCRYPT.crypt(password.encode("utf-8"), shadow_hash.encode("utf-8"))
    if not computed:
        return False, "Error al verificar la contraseña."

    if hmac.compare_digest(computed.decode("utf-8", errors="replace"), shadow_hash):
        _faillock_record_root(username, True)
        return True, "Acceso concedido."
    delay = _faillock_record_root(username, False)
    if delay > 0:
        return False, f"Contraseña incorrecta. Bloqueo temporal ({delay} s)."
    return False, "Contraseña incorrecta. Inténtalo de nuevo."


def find_first_existing(paths):
    for p in paths:
        if Path(p).is_file():
            return p
    return None


class SosLoginWindow(Gtk.Window):
    def __init__(self, result_file: str | None = None, preview: bool = False, lock_mode: bool = False):
        super().__init__(title="MyKOS SOS — Bloqueo de pantalla" if lock_mode else "MyKOS SOS — Inicio de sesión")
        self.result_file = result_file
        self.preview = preview
        self.lock_mode = lock_mode
        self._locked_owner = pwd.getpwuid(os.getuid()).pw_name if lock_mode else None
        self._failed_attempts = 0
        self._cooldown_until = 0.0
        self._unlocked = not lock_mode
        self.exit_code = EXIT_LOCKED_ABORT if lock_mode else EXIT_OK
        self._bg_pixbuf = None
        self._bg_scaled = None
        self._bg_scaled_size = (0, 0)
        self._fade_opacity = 0.0

        self.set_decorated(False)
        self.set_app_paintable(True)
        self.set_position(Gtk.WindowPosition.CENTER)
        if self.lock_mode:
            self.set_skip_taskbar_hint(True)
            self.set_skip_pager_hint(True)

        gtk_settings = Gtk.Settings.get_default()
        if gtk_settings:
            gtk_settings.set_property("gtk-application-prefer-dark-theme", True)

        screen = Gdk.Screen.get_default()
        visual = screen.get_rgba_visual() if screen else None
        if visual:
            self.set_visual(visual)

        bg_path = find_first_existing(WALLPAPER_CANDIDATES)
        if bg_path:
            try:
                self._bg_pixbuf = GdkPixbuf.Pixbuf.new_from_file(bg_path)
            except Exception:
                self._bg_pixbuf = None

        self._apply_css()
        self._build_ui()

        self.connect("realize", self._on_realize_cursor)
        self.connect("draw", self._on_draw_bg)
        self.connect("key-press-event", self._on_key_press)
        self.connect("delete-event", self._on_delete_event)
        self.connect("destroy", Gtk.main_quit)

        if not self.preview:
            if screen:
                sw, sh = screen.get_width(), screen.get_height()
                if sw > 0 and sh > 0:
                    self.set_default_size(sw, sh)
                    self.set_size_request(sw, sh)
                    self.move(0, 0)
            self.fullscreen()
            self.set_keep_above(True)
        else:
            self.set_default_size(1100, 680)

        self._update_clock()
        GLib.timeout_add_seconds(1, self._update_clock)

        # Transición suave de entrada (intro fade-in)
        Gtk.Widget.set_opacity(self, 0.05)
        GLib.timeout_add(16, self._animate_fade_in)

    def _animate_fade_in(self):
        self._fade_opacity = min(1.0, self._fade_opacity + 0.06)
        Gtk.Widget.set_opacity(self, self._fade_opacity)
        if self._fade_opacity >= 1.0:
            self.ent_pass.grab_focus()
            return False
        return True

    def _apply_css(self):
        css = b"""
        window {
            background-color: #070b14;
            color: #e6edf3;
            font-family: "DejaVu Sans", sans-serif;
        }
        .clock-time {
            font-size: 62px;
            font-weight: 700;
            color: #ffffff;
            text-shadow: 0 3px 16px rgba(0, 0, 0, 0.75);
        }
        .clock-date {
            font-size: 18px;
            font-weight: 500;
            color: #cbd5e1;
            text-shadow: 0 2px 10px rgba(0, 0, 0, 0.75);
        }
        .login-card {
            background-color: rgba(11, 18, 32, 0.84);
            border: 1px solid rgba(21, 166, 240, 0.45);
            border-radius: 18px;
            padding: 22px 32px;
            box-shadow: 0 18px 48px rgba(0, 0, 0, 0.65);
        }
        .brand-title {
            font-size: 20px;
            font-weight: 800;
            color: #ffffff;
            letter-spacing: 1px;
        }
        .brand-sub {
            font-size: 12.5px;
            color: #7dd3fc;
        }
        .field-label {
            font-size: 12px;
            font-weight: 600;
            color: #94a3b8;
        }
        entry, combobox button {
            background-color: rgba(7, 12, 22, 0.92);
            color: #ffffff;
            border: 1px solid rgba(148, 163, 184, 0.30);
            border-radius: 10px;
            padding: 9px 12px;
            font-size: 14px;
            min-height: 22px;
        }
        entry:focus {
            border-color: #15a6f0;
            box-shadow: 0 0 0 2px rgba(21, 166, 240, 0.25);
        }
        button.btn-enter {
            background-color: #15a6f0;
            background-image: none;
            color: #ffffff;
            border: none;
            border-radius: 10px;
            padding: 10px 22px;
            font-size: 14px;
            font-weight: 700;
        }
        button.btn-enter:hover {
            background-color: #29b6ff;
        }
        button.btn-toggle {
            background-color: rgba(255, 255, 255, 0.08);
            background-image: none;
            color: #cbd5e1;
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-radius: 10px;
            padding: 6px 12px;
            font-size: 12px;
        }
        button.btn-power {
            background-color: rgba(11, 18, 32, 0.78);
            background-image: none;
            color: #e2e8f0;
            border: 1px solid rgba(255, 255, 255, 0.16);
            border-radius: 10px;
            padding: 8px 14px;
            font-size: 12.5px;
            font-weight: 600;
        }
        button.btn-power:hover {
            background-color: rgba(21, 166, 240, 0.25);
            border-color: rgba(21, 166, 240, 0.65);
        }
        button.btn-power-danger:hover {
            background-color: rgba(239, 68, 68, 0.28);
            border-color: rgba(239, 68, 68, 0.70);
        }
        .status-err {
            color: #f87171;
            font-size: 12.5px;
            font-weight: 600;
        }
        .status-ok {
            color: #4ade80;
            font-size: 12.5px;
            font-weight: 600;
        }
        .footer-badge {
            color: #cbd5e1;
            font-size: 12px;
            background-color: rgba(11, 18, 32, 0.72);
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 10px;
            padding: 7px 14px;
        }
        """
        prov = Gtk.CssProvider()
        prov.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10
        )

    def _on_realize_cursor(self, widget):
        try:
            display = widget.get_display()
            cursor = Gdk.Cursor.new_for_display(display, Gdk.CursorType.LEFT_PTR)
            gdk_win = widget.get_window()
            if gdk_win and cursor:
                gdk_win.set_cursor(cursor)
            screen = widget.get_screen()
            root_win = screen.get_root_window() if screen else None
            if root_win and cursor:
                root_win.set_cursor(cursor)
        except Exception:
            pass

    def _on_draw_bg(self, widget, cr):
        alloc = widget.get_allocation()
        w, h = alloc.width, alloc.height
        if w <= 0 or h <= 0:
            return False

        if self._bg_pixbuf is not None:
            if self._bg_scaled is None or self._bg_scaled_size != (w, h):
                src_w = self._bg_pixbuf.get_width()
                src_h = self._bg_pixbuf.get_height()
                scale = max(w / src_w, h / src_h)
                new_w = max(1, int(src_w * scale))
                new_h = max(1, int(src_h * scale))
                scaled = self._bg_pixbuf.scale_simple(new_w, new_h, GdkPixbuf.InterpType.BILINEAR)
                off_x = max(0, (new_w - w) // 2)
                off_y = max(0, (new_h - h) // 2)
                self._bg_scaled = scaled.new_subpixbuf(off_x, off_y, min(w, new_w), min(h, new_h))
                self._bg_scaled_size = (w, h)
            Gdk.cairo_set_source_pixbuf(cr, self._bg_scaled, 0, 0)
            cr.paint()
            # Velo oscuro sutil para legibilidad sobre fondos claros u oscuros
            cr.set_source_rgba(0.03, 0.05, 0.10, 0.42)
            cr.rectangle(0, 0, w, h)
            cr.fill()
        else:
            cr.set_source_rgb(0.03, 0.05, 0.09)
            cr.rectangle(0, 0, w, h)
            cr.fill()
        return False

    def _build_ui(self):
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        outer.set_border_width(24)
        self.add(outer)

        # Reloj superior centrado
        clock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        clock_box.set_margin_top(6)
        clock_box.set_margin_bottom(10)
        self.lbl_time = Gtk.Label(label="00:00")
        self.lbl_time.get_style_context().add_class("clock-time")
        self.lbl_date = Gtk.Label(label="")
        self.lbl_date.get_style_context().add_class("clock-date")
        clock_box.pack_start(self.lbl_time, False, False, 0)
        clock_box.pack_start(self.lbl_date, False, False, 0)
        outer.pack_start(clock_box, False, False, 0)

        # Contenedor central para la tarjeta de acceso
        center_align = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        center_align.set_halign(Gtk.Align.CENTER)
        center_align.set_valign(Gtk.Align.CENTER)
        outer.pack_start(center_align, True, True, 0)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.set_size_request(380, -1)
        card.get_style_context().add_class("login-card")
        center_align.pack_start(card, False, False, 0)

        # Logo MyKOS SOS
        logo_path = find_first_existing(LOGO_CANDIDATES)
        if logo_path:
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(logo_path, 72, 72, True)
                img = Gtk.Image.new_from_pixbuf(pb)
                card.pack_start(img, False, False, 2)
            except Exception:
                pass

        lbl_brand = Gtk.Label(label="MyKOS SOS SySTEMS")
        lbl_brand.get_style_context().add_class("brand-title")
        card.pack_start(lbl_brand, False, False, 0)

        if self.lock_mode:
            sub_txt = "Sesión bloqueada"
        elif self.preview:
            sub_txt = "Inicio de sesión (Vista previa)"
        else:
            sub_txt = "Inicio de sesión"
        lbl_sub = Gtk.Label(label=sub_txt)
        lbl_sub.get_style_context().add_class("brand-sub")
        lbl_sub.set_margin_bottom(6)
        card.pack_start(lbl_sub, False, False, 0)

        # Campo Usuario
        lbl_u = Gtk.Label(label="Usuario")
        lbl_u.set_xalign(0)
        lbl_u.get_style_context().add_class("field-label")
        card.pack_start(lbl_u, False, False, 0)

        if self.lock_mode:
            cur_user = self._locked_owner or getpass.getuser()
            self.user_combo = Gtk.ComboBoxText()
            self.user_combo.append_text(cur_user)
            self.user_combo.set_active(0)
            self.user_combo.set_sensitive(False)
        else:
            self.user_combo = Gtk.ComboBoxText.new_with_entry()
            for u in list_human_users():
                self.user_combo.append_text(u)
            self.user_combo.set_active(0)
        card.pack_start(self.user_combo, False, False, 0)

        # Campo Contraseña + botón mostrar
        lbl_p = Gtk.Label(label="Contraseña")
        lbl_p.set_xalign(0)
        lbl_p.get_style_context().add_class("field-label")
        card.pack_start(lbl_p, False, False, 0)

        pass_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.ent_pass = Gtk.Entry()
        self.ent_pass.set_visibility(False)
        self.ent_pass.set_placeholder_text("Introduce tu contraseña")
        self.ent_pass.connect("activate", self._on_submit)
        self.ent_pass.connect("changed", self._clear_status)
        pass_row.pack_start(self.ent_pass, True, True, 0)

        self.btn_eye = Gtk.ToggleButton(label="Ver")
        self.btn_eye.get_style_context().add_class("btn-toggle")
        self.btn_eye.set_tooltip_text("Mostrar u ocultar contraseña")
        self.btn_eye.connect("toggled", self._on_toggle_pass)
        pass_row.pack_start(self.btn_eye, False, False, 0)
        card.pack_start(pass_row, False, False, 0)

        # Estado / errores
        self.lbl_status = Gtk.Label(label="")
        self.lbl_status.set_line_wrap(True)
        self.lbl_status.set_max_width_chars(36)
        card.pack_start(self.lbl_status, False, False, 2)

        # Botón Entrar / Desbloquear
        self.btn_enter = Gtk.Button(label="Desbloquear sesión" if self.lock_mode else "Iniciar sesión")
        self.btn_enter.get_style_context().add_class("btn-enter")
        self.btn_enter.connect("clicked", self._on_submit)
        card.pack_start(self.btn_enter, False, False, 4)

        # Barra inferior (equipo + acciones de energía)
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        outer.pack_end(footer, False, False, 0)

        host = socket.gethostname()
        badge = Gtk.Label(label=f"MyKOS SOS 13.0  •  {host}")
        badge.get_style_context().add_class("footer-badge")
        footer.pack_start(badge, False, False, 0)

        spacer = Gtk.Box()
        footer.pack_start(spacer, True, True, 0)

        if self.preview:
            btn_close = Gtk.Button(label="Cerrar vista previa")
            btn_close.get_style_context().add_class("btn-power")
            btn_close.connect("clicked", lambda *_: self.destroy())
            footer.pack_end(btn_close, False, False, 0)
        else:
            btn_off = Gtk.Button(label="◉ Apagar")
            btn_off.get_style_context().add_class("btn-power")
            btn_off.get_style_context().add_class("btn-power-danger")
            btn_off.connect("clicked", lambda *_: self._finish_with_code(EXIT_POWEROFF))

            btn_reb = Gtk.Button(label="↻ Reiniciar")
            btn_reb.get_style_context().add_class("btn-power")
            btn_reb.connect("clicked", lambda *_: self._finish_with_code(EXIT_REBOOT))

            btn_sus = Gtk.Button(label="☾ Suspender")
            btn_sus.get_style_context().add_class("btn-power")
            btn_sus.connect("clicked", lambda *_: self._finish_with_code(EXIT_SUSPEND))

            footer.pack_end(btn_off, False, False, 0)
            footer.pack_end(btn_reb, False, False, 0)
            footer.pack_end(btn_sus, False, False, 0)

    def _update_clock(self):
        now = time.localtime()
        self.lbl_time.set_text(time.strftime("%H:%M", now))
        day_name = DAYS_ES[now.tm_wday]
        month_name = MONTHS_ES[now.tm_mon - 1]
        self.lbl_date.set_text(f"{day_name}, {now.tm_mday} de {month_name} de {now.tm_year}")
        return True

    def _on_toggle_pass(self, btn):
        visible = btn.get_active()
        self.ent_pass.set_visibility(visible)
        btn.set_label("Ocultar" if visible else "Ver")

    def _clear_status(self, *_args):
        self.lbl_status.set_text("")

    def _on_delete_event(self, *_args):
        if self.lock_mode and not self._unlocked:
            return True
        return False

    def _on_key_press(self, _widget, event):
        if self.preview and event.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False

    def _on_submit(self, *_args):
        now = time.monotonic()
        ctx = self.lbl_status.get_style_context()
        ctx.remove_class("status-err")
        ctx.remove_class("status-ok")

        if now < self._cooldown_until:
            rem = int(self._cooldown_until - now) + 1
            ctx.add_class("status-err")
            self.lbl_status.set_text(f"Demasiados intentos fallidos. Espera {rem} s.")
            return

        if self.lock_mode:
            # En bloqueo de pantalla SIEMPRE validar exclusivamente contra el dueño real del UID de la sesión
            username = self._locked_owner or pwd.getpwuid(os.getuid()).pw_name
        else:
            username = (self.user_combo.get_active_text() or "").strip()

        password = self.ent_pass.get_text()
        ok, msg = verify_password(username, password, preview=self.preview)

        if ok:
            self._failed_attempts = 0
            self._unlocked = True
            ctx.add_class("status-ok")
            self.lbl_status.set_text("Sesión desbloqueada." if self.lock_mode else ("Bienvenido, " + username + "..."))
            if self.result_file:
                try:
                    rf = Path(self.result_file)
                    rf.write_text(f"LOGIN:{username}\n", encoding="utf-8")
                    os.chmod(rf, 0o600)
                except OSError:
                    pass
            self.exit_code = EXIT_OK
            GLib.timeout_add(250, self.destroy)
        else:
            self._failed_attempts += 1
            # Retardo progresivo anti-fuerza bruta (1.5 s base; 10 s a partir de 5 fallos)
            delay_s = 10.0 if self._failed_attempts >= 5 else 1.5
            self._cooldown_until = time.monotonic() + delay_s
            self.btn_enter.set_sensitive(False)
            self.ent_pass.set_sensitive(False)
            GLib.timeout_add(int(delay_s * 1000), self._reenable_after_delay)

            ctx.add_class("status-err")
            extra = f" (espera {int(delay_s)} s)" if delay_s >= 5 else ""
            self.lbl_status.set_text(msg + extra)
            self.ent_pass.set_text("")

    def _reenable_after_delay(self):
        self.btn_enter.set_sensitive(True)
        self.ent_pass.set_sensitive(True)
        self.ent_pass.grab_focus()
        return False

    def _finish_with_code(self, code: int):
        if self.lock_mode:
            helper_map = {
                EXIT_POWEROFF: "poweroff",
                EXIT_REBOOT: "reboot",
                EXIT_SUSPEND: "suspend",
            }
            act = helper_map.get(code)
            if act:
                subprocess.Popen(
                    ["sudo", "-n", "/usr/local/bin/sos-power-helper", act],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            return
        action_map = {
            EXIT_POWEROFF: "ACTION:POWEROFF\n",
            EXIT_REBOOT: "ACTION:REBOOT\n",
            EXIT_SUSPEND: "ACTION:SUSPEND\n",
        }
        if self.result_file and code in action_map:
            try:
                Path(self.result_file).write_text(action_map[code], encoding="utf-8")
            except OSError:
                pass
        self.exit_code = code
        self.destroy()


def main():
    parser = argparse.ArgumentParser(description="MyKOS SOS Login Greeter")
    parser.add_argument("--result-file", help="Fichero donde escribir el usuario autenticado")
    parser.add_argument("--preview", action="store_true", help="Ejecutar en ventana de vista previa")
    parser.add_argument("--lock", action="store_true", help="Bloquear la sesión gráfica actual")
    args = parser.parse_args()

    win = SosLoginWindow(result_file=args.result_file, preview=args.preview, lock_mode=args.lock)
    win.show_all()
    Gtk.main()
    sys.exit(win.exit_code)


if __name__ == "__main__":
    main()
