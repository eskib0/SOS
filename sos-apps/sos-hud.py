#!/usr/bin/env python3
import os
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango


CSS = b"""
window {
    background-color: #0b1018;
    color: #e2e8f0;
    border: 1px solid #1e3a5f;
}
.hud-header {
    background-color: #0f172a;
    border-bottom: 1px solid #1e293b;
    padding: 10px 14px;
}
.hud-title {
    font-weight: bold;
    font-size: 14px;
    color: #38bdf8;
}
.status-ok {
    color: #22c55e;
    font-size: 11px;
    font-weight: bold;
}
.status-off {
    color: #f59e0b;
    font-size: 11px;
    font-weight: bold;
}
.hud-entry {
    background-color: #111827;
    color: #f8fafc;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 13px;
}
.hud-entry:focus {
    border-color: #38bdf8;
}
.mode-btn {
    background-color: #111827;
    color: #94a3b8;
    border: 1px solid #1e293b;
    border-radius: 5px;
    padding: 4px 10px;
    font-size: 11px;
}
.mode-btn:checked {
    background-color: #0ea5e9;
    color: #082f49;
    border-color: #38bdf8;
    font-weight: bold;
}
.action-btn {
    background-color: #1e293b;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 5px;
    padding: 5px 10px;
    font-size: 11px;
}
.action-btn:hover {
    background-color: #334155;
}
.primary-btn {
    background-color: #0284c7;
    color: #f8fafc;
    border: 1px solid #38bdf8;
    border-radius: 5px;
    padding: 6px 14px;
    font-weight: bold;
}
.primary-btn:hover {
    background-color: #0369a1;
}
.danger-btn {
    background-color: #7f1d1d;
    color: #fecaca;
    border: 1px solid #ef4444;
    border-radius: 5px;
    padding: 5px 10px;
    font-size: 11px;
}
.output-view, .output-view text {
    background-color: #090d14;
    color: #e2e8f0;
    font-size: 12px;
}
.cmd-bar {
    background-color: #0f172a;
    border-top: 1px solid #1e293b;
    padding: 8px 12px;
}
"""


def check_llm_online(host="127.0.0.1", port=8080, timeout=0.6):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def extract_commands(text):
    blocks = re.findall(r"```(?:bash|sh|shell)?\s*\n(.*?)```", text, flags=re.S)
    cmds = []
    for block in blocks:
        cleaned = block.strip()
        if cleaned:
            cmds.append(cleaned)
    return cmds


def collect_quick_diag():
    parts = []
    checks = [
        ("Kernel", ["uname", "-sr"]),
        ("Uptime", ["uptime"]),
        ("Memoria", ["free", "-h"]),
        ("Disco", ["df", "-h", "/"]),
        ("Red", ["ip", "-br", "a"]),
    ]
    for label, cmd in checks:
        try:
            out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True, timeout=3).strip()
        except Exception as e:
            out = f"(no disponible: {e})"
        parts.append(f"[{label}]\n{out}")
    return "\n\n".join(parts)


class CentinelaHUD(Gtk.Window):
    def __init__(self):
        super().__init__(title="Centinela SOS")
        self.set_default_size(760, 520)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_decorated(bool(1))
        self.set_keep_above(bool(0))
        self.set_type_hint(Gdk.WindowTypeHint.NORMAL)

        self.proc = None
        self.current_mode = "auto"
        self.detected_commands = []

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.connect("key-press-event", self.on_key_press)
        self.connect("destroy", self.on_destroy)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # --- Cabecera ---
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("hud-header")
        root.pack_start(header, False, False, 0)

        title = Gtk.Label(label="CENTINELA SOS // HUD")
        title.get_style_context().add_class("hud-title")
        title.set_xalign(0)
        header.pack_start(title, False, False, 0)

        self.status_label = Gtk.Label(label="Comprobando motor...")
        header.pack_start(self.status_label, False, False, 8)

        self.spinner = Gtk.Spinner()
        header.pack_end(self.spinner, False, False, 4)

        btn_close = Gtk.Button(label="✕")
        btn_close.get_style_context().add_class("action-btn")
        btn_close.connect("clicked", lambda *_: self.close())
        header.pack_end(btn_close, False, False, 0)

        # --- Cuerpo ---
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(14)
        root.pack_start(body, True, True, 0)

        # Barra de modos
        modes_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        body.pack_start(modes_box, False, False, 0)

        self.mode_buttons = {}
        mode_defs = [
            ("auto", "Auto"),
            ("lfs", "LFS / Cortex"),
            ("raw", "Ficha literal"),
            ("search", "Buscar"),
        ]
        group = None
        for key, label in mode_defs:
            btn = Gtk.RadioButton.new_with_label_from_widget(group, label)
            if group is None:
                group = btn
            btn.set_mode(False)
            btn.get_style_context().add_class("mode-btn")
            btn.connect("toggled", self.on_mode_toggled, key)
            modes_box.pack_start(btn, False, False, 0)
            self.mode_buttons[key] = btn

        btn_diag = Gtk.Button(label="Diagnóstico rápido")
        btn_diag.get_style_context().add_class("action-btn")
        btn_diag.connect("clicked", self.on_quick_diag)
        modes_box.pack_end(btn_diag, False, False, 0)

        # Entrada de consulta
        input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        body.pack_start(input_row, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Pregunta al Centinela SOS (Enter para enviar, Esc para cerrar)...")
        self.entry.get_style_context().add_class("hud-entry")
        self.entry.connect("activate", self.on_send)
        input_row.pack_start(self.entry, True, True, 0)

        self.btn_send = Gtk.Button(label="Enviar")
        self.btn_send.get_style_context().add_class("primary-btn")
        self.btn_send.connect("clicked", self.on_send)
        input_row.pack_start(self.btn_send, False, False, 0)

        self.btn_stop = Gtk.Button(label="Detener")
        self.btn_stop.get_style_context().add_class("danger-btn")
        self.btn_stop.set_sensitive(False)
        self.btn_stop.connect("clicked", self.on_stop)
        input_row.pack_start(self.btn_stop, False, False, 0)

        # Área de salida
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroll.set_shadow_type(Gtk.ShadowType.IN)
        body.pack_start(scroll, True, True, 0)

        self.textview = Gtk.TextView()
        self.textview.set_editable(False)
        self.textview.set_cursor_visible(False)
        self.textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.textview.set_left_margin(10)
        self.textview.set_right_margin(10)
        self.textview.set_top_margin(8)
        self.textview.set_bottom_margin(8)
        self.textview.get_style_context().add_class("output-view")
        self.textview.modify_font(Pango.FontDescription("Monospace 10"))
        scroll.add(self.textview)

        self.buffer = self.textview.get_buffer()
        self.buffer.set_text("Listo. Escribe tu consulta o pulsa 'Diagnóstico rápido'.\n")

        # Barra de comandos detectados
        self.cmd_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cmd_bar.get_style_context().add_class("cmd-bar")
        root.pack_end(self.cmd_bar, False, False, 0)

        self.cmd_combo = Gtk.ComboBoxText()
        self.cmd_bar.pack_start(self.cmd_combo, True, True, 0)

        btn_copy = Gtk.Button(label="Copiar")
        btn_copy.get_style_context().add_class("action-btn")
        btn_copy.connect("clicked", self.on_copy_cmd)
        self.cmd_bar.pack_start(btn_copy, False, False, 0)

        btn_run = Gtk.Button(label="Ejecutar en terminal")
        btn_run.get_style_context().add_class("primary-btn")
        btn_run.connect("clicked", self.on_run_cmd)
        self.cmd_bar.pack_start(btn_run, False, False, 0)

        self.show_all()
        self.cmd_bar.hide()
        self.entry.grab_focus()
        self.refresh_llm_status()

    def refresh_llm_status(self):
        def worker():
            ok = check_llm_online()
            GLib.idle_add(self._apply_status, ok)
        threading.Thread(target=worker, daemon=True).start()

    def _apply_status(self, ok):
        ctx = self.status_label.get_style_context()
        ctx.remove_class("status-ok")
        ctx.remove_class("status-off")
        if ok:
            self.status_label.set_text("● sos-llm ONLINE")
            ctx.add_class("status-ok")
        else:
            self.status_label.set_text("● sos-llm OFFLINE (usa Raw / Buscar)")
            ctx.add_class("status-off")
        return False

    def on_key_press(self, widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def on_mode_toggled(self, btn, mode):
        if btn.get_active():
            self.current_mode = mode

    def set_busy(self, busy):
        self.btn_send.set_sensitive(not busy)
        self.btn_stop.set_sensitive(busy)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()

    def run_sos_query(self, args, header_text):
        if self.proc and self.proc.poll() is None:
            return
        self.cmd_bar.hide()
        self.detected_commands = []
        self.buffer.set_text(f"{header_text}\n\nConsultando al Centinela...\n")
        self.set_busy(True)

        def worker():
            try:
                self.proc = subprocess.Popen(
                    ["/usr/bin/sos"] + args,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                out, _ = self.proc.communicate(timeout=180)
            except subprocess.TimeoutExpired:
                if self.proc:
                    self.proc.kill()
                out = "[Tiempo de espera agotado (180s)]"
            except Exception as e:
                out = f"[Error lanzando /usr/bin/sos: {e}]"
            finally:
                self.proc = None
            GLib.idle_add(self._show_result, out or "(sin salida)")

        threading.Thread(target=worker, daemon=True).start()

    def _show_result(self, text):
        self.set_busy(False)
        self.buffer.set_text(text)
        cmds = extract_commands(text)
        self.detected_commands = cmds
        self.cmd_combo.remove_all()
        if cmds:
            for idx, c in enumerate(cmds, 1):
                preview = c.splitlines()[0][:65]
                self.cmd_combo.append_text(f"#{idx}: {preview}")
            self.cmd_combo.set_active(0)
            self.cmd_bar.show()
        else:
            self.cmd_bar.hide()
        self.entry.grab_focus()
        return False

    def on_send(self, *_):
        query = self.entry.get_text().strip()
        if not query:
            return
        flag_map = {
            "auto": [],
            "lfs": ["--lfs"],
            "raw": ["--raw"],
            "search": ["--search"],
        }
        args = flag_map.get(self.current_mode, []) + [query]
        self.run_sos_query(args, f"> [{self.current_mode.upper()}] {query}")

    def on_quick_diag(self, *_):
        diag = collect_quick_diag()
        if check_llm_online():
            prompt = (
                "Analiza este diagnóstico rápido de MyKOS SOS y señala en 3-5 puntos "
                "si todo está sano o hay algo que revisar:\n\n" + diag
            )
            self.run_sos_query([prompt], "> [DIAGNÓSTICO RÁPIDO]")
        else:
            self._show_result("=== Diagnóstico local (sos-llm offline) ===\n\n" + diag)

    def on_stop(self, *_):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self.set_busy(False)
            self.buffer.insert(self.buffer.get_end_iter(), "\n[Consulta detenida por el usuario]\n")

    def _selected_command(self):
        idx = self.cmd_combo.get_active()
        if 0 <= idx < len(self.detected_commands):
            return self.detected_commands[idx]
        return ""

    def on_copy_cmd(self, *_):
        cmd = self._selected_command()
        if not cmd:
            return
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(cmd, -1)
        cb.store()

    def on_run_cmd(self, *_):
        cmd = self._selected_command()
        if not cmd:
            return
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.YES_NO,
            text="¿Ejecutar este comando en xfce4-terminal?",
        )
        dlg.format_secondary_text(cmd)
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.YES:
            shell_cmd = f"bash -lc {shlex.quote(cmd)}"
            subprocess.Popen(["xfce4-terminal", "--hold", "-e", shell_cmd])

    def on_destroy(self, *_):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        Gtk.main_quit()


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    CentinelaHUD()
    Gtk.main()
