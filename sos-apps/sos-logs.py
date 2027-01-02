#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Visor Unificado de Registros del Sistema (sos-logs)
Reúne los logs de sesión (sos-dm), energía, pantallas, audio, actualizaciones OTA, ACPI,
motor IA (llama-server), syslog y kernel (dmesg), con filtro de errores y diagnóstico
local en 1 clic mediante Centinela SOS (cero nube).
"""

import argparse
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

ERROR_PATTERN = re.compile(r"\b(error|err|fail|failed|fallo|cr[ií]tico|critical|panic|segfault|denied|warn|aviso)\b", re.IGNORECASE)


def get_log_sources() -> list[tuple[str, str, Path | None]]:
    home = Path.home()
    return [
        ("sos-dm", "Gestor de Sesión (sos-dm.log)", Path("/var/log/sos-dm.log")),
        ("sos-power", "Menú de Energía (sos-power.log)", home / ".cache" / "sos-power.log"),
        ("sos-acpid", "Energía ACPI / Tapa (sos-acpid.log)", Path("/var/log/sos-acpid.log")),
        ("sos-update", "Actualizaciones OTA (sos-update.log)", Path("/var/log/sos-update.log")),
        ("sos-llm", "Motor IA Centinela (llama-server.log)", Path("/var/log/sos/llama-server.log")),
        ("sos-display", "Pantallas y Audio (sos-display/audio.log)", home / ".cache" / "sos-display.log"),
        ("syslog", "Sistema SysVinit (sys.log / syslog)", Path("/var/log/sys.log")),
        ("dmesg", "Kernel Linux (dmesg)", None),
    ]


def _tail_file(path: Path, max_lines: int = 400) -> str:
    if not path.is_file() or path.is_symlink():
        return ""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except PermissionError:
        return f"[Permiso denegado leyendo {path}]"
    except OSError as exc:
        return f"[Error leyendo {path}: {exc}]"


def collect_log_source(source_id: str, max_lines: int = 400) -> str:
    if source_id == "dmesg":
        try:
            r = subprocess.run(["dmesg", "--nopager"], capture_output=True, text=True, timeout=4)
            if r.returncode != 0:
                r = subprocess.run(["dmesg"], capture_output=True, text=True, timeout=4)
            lines = (r.stdout or r.stderr or "").splitlines()
            return "\n".join(lines[-max_lines:]) if lines else "(Sin salida de dmesg)"
        except Exception as exc:
            return f"[No se pudo leer dmesg: {exc}]"

    if source_id == "sos-display":
        chunks = []
        for p in (Path.home() / ".cache" / "sos-display.log", Path.home() / ".cache" / "sos-audio.log"):
            t = _tail_file(p, max_lines // 2)
            if t:
                chunks.append(f"=== {p.name} ===\n{t}")
        return "\n\n".join(chunks) if chunks else "(Sin eventos registrados en pantallas o audio)"

    if source_id == "syslog":
        for cand in (Path("/var/log/sys.log"), Path("/var/log/syslog"), Path("/var/log/messages")):
            if cand.is_file():
                return _tail_file(cand, max_lines)
        return "(No se encontró /var/log/sys.log ni /var/log/syslog)"

    for sid, _label, p in get_log_sources():
        if sid == source_id and p is not None:
            txt = _tail_file(p, max_lines)
            return txt if txt else f"(El registro {p} aún está vacío o no existe)"
    return "(Fuente de registro desconocida)"


def filter_log_lines(raw_text: str, query: str = "", errors_only: bool = False) -> str:
    q = (query or "").strip().lower()
    out = []
    for ln in (raw_text or "").splitlines():
        if errors_only and not ERROR_PATTERN.search(ln):
            continue
        if q and q not in ln.lower():
            continue
        out.append(ln)
    return "\n".join(out)


def run_gui():
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    CSS = b"""
    window { background-color: #0e141c; color: #e6edf3; }
    .sos-hdr {
        background: linear-gradient(135deg, rgba(21, 166, 240, 0.25), rgba(15, 23, 42, 0.94));
        border-bottom: 1px solid rgba(255, 255, 255, 0.09);
        padding: 14px 18px;
    }
    .sos-title { font-size: 18px; font-weight: 800; color: #ffffff; }
    .sos-sub { font-size: 12px; color: #94a3b8; }
    entry, combobox button {
        background-color: #151f2c; color: #e6edf3;
        border: 1px solid rgba(255,255,255,0.14); border-radius: 8px; padding: 6px 10px;
    }
    button {
        background-color: #1c2838; background-image: none; color: #e6edf3;
        border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; padding: 7px 13px; font-weight: 600;
    }
    button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
    textview, textview text { background-color: #0b1016; color: #cbd5e1; font-family: monospace; font-size: 11px; }
    """

    class SosLogsWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Registros del Sistema — MyKOS SOS")
            self.set_default_size(880, 620)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-logs.png", "/usr/share/pixmaps/mykos-sos.png"):
                if Path(ico).exists():
                    try:
                        self.set_icon_from_file(ico)
                        break
                    except Exception:
                        pass
            self._raw_log = ""
            self.GLib = GLib
            self.Gdk = Gdk
            self.Gtk = Gtk

            prov = Gtk.CssProvider()
            prov.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5
            )

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            hdr.get_style_context().add_class("sos-hdr")
            tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t = Gtk.Label(label="Registros del Sistema (sos-logs)")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label="Diagnóstico unificado SysVinit, X11, energía, OTA y kernel · Integrado con Centinela IA")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            tb.pack_start(t, False, False, 0)
            tb.pack_start(s, False, False, 0)
            hdr.pack_start(tb, True, True, 0)

            self.btn_ai = Gtk.Button(label="Explicar con Centinela")
            self.btn_ai.get_style_context().add_class("sos-primary")
            self.btn_ai.connect("clicked", self.on_explain_with_centinela)
            hdr.pack_end(self.btn_ai, False, False, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            body.set_border_width(12)
            root.pack_start(body, True, True, 0)

            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.src_combo = Gtk.ComboBoxText()
            for sid, label, _p in get_log_sources():
                self.src_combo.append(sid, label)
            self.src_combo.set_active_id("sos-dm")
            self.src_combo.connect("changed", lambda *_: self.reload_source())
            bar.pack_start(self.src_combo, False, False, 0)

            self.search_entry = Gtk.Entry()
            self.search_entry.set_placeholder_text("Buscar texto en el registro...")
            self.search_entry.connect("changed", lambda *_: self.apply_filter())
            bar.pack_start(self.search_entry, True, True, 0)

            self.err_chk = Gtk.CheckButton(label="Solo errores/avisos")
            self.err_chk.connect("toggled", lambda *_: self.apply_filter())
            bar.pack_start(self.err_chk, False, False, 0)

            btn_ref = Gtk.Button(label="Recargar")
            btn_ref.connect("clicked", lambda *_: self.reload_source())
            bar.pack_start(btn_ref, False, False, 0)

            btn_copy = Gtk.Button(label="Copiar")
            btn_copy.connect("clicked", self.on_copy)
            bar.pack_start(btn_copy, False, False, 0)
            body.pack_start(bar, False, False, 0)

            paned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
            paned.set_position(360)

            log_sc = Gtk.ScrolledWindow()
            self.log_tv = Gtk.TextView()
            self.log_tv.set_editable(False)
            self.log_tv.set_left_margin(8)
            self.log_tv.set_top_margin(6)
            self.log_buf = self.log_tv.get_buffer()
            log_sc.add(self.log_tv)
            paned.pack1(log_sc, True, False)

            ai_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            ai_lbl = Gtk.Label(label="Diagnóstico local de Centinela SOS:")
            ai_lbl.set_xalign(0)
            ai_lbl.get_style_context().add_class("sos-sub")
            ai_box.pack_start(ai_lbl, False, False, 0)

            ai_sc = Gtk.ScrolledWindow()
            self.ai_tv = Gtk.TextView()
            self.ai_tv.set_editable(False)
            self.ai_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.ai_tv.set_left_margin(8)
            self.ai_tv.set_top_margin(6)
            self.ai_buf = self.ai_tv.get_buffer()
            self.ai_buf.set_text("Pulsa «Explicar con Centinela» (o selecciona unas líneas concretas) para analizar cualquier error sin salir del equipo.")
            ai_sc.add(self.ai_tv)
            ai_box.pack_start(ai_sc, True, True, 0)
            paned.pack2(ai_box, False, False)

            body.pack_start(paned, True, True, 0)

            self.status_lbl = Gtk.Label(label="Listo")
            self.status_lbl.set_xalign(0)
            self.status_lbl.get_style_context().add_class("sos-sub")
            body.pack_start(self.status_lbl, False, False, 0)

            self.reload_source()

        def reload_source(self):
            sid = self.src_combo.get_active_id() or "sos-dm"
            self._raw_log = collect_log_source(sid, max_lines=500)
            self.apply_filter()

        def apply_filter(self):
            filtered = filter_log_lines(
                self._raw_log,
                query=self.search_entry.get_text(),
                errors_only=self.err_chk.get_active(),
            )
            self.log_buf.set_text(filtered or "(Ninguna línea coincide con el filtro actual)")
            n = len(filtered.splitlines()) if filtered else 0
            self.status_lbl.set_text(f"{n} líneas mostradas")

        def on_copy(self, _btn):
            s, e = self.log_buf.get_bounds()
            txt = self.log_buf.get_text(s, e, True)
            if txt:
                Gtk.Clipboard.get(self.Gdk.SELECTION_CLIPBOARD).set_text(txt, -1)
                self.status_lbl.set_text("Registro copiado al portapapeles.")

        def on_explain_with_centinela(self, _btn):
            bounds = self.log_buf.get_selection_bounds()
            if bounds:
                snippet = self.log_buf.get_text(bounds[0], bounds[1], True)
            else:
                s, e = self.log_buf.get_bounds()
                full = self.log_buf.get_text(s, e, True)
                err_lines = filter_log_lines(full, errors_only=True)
                lines = (err_lines or full).splitlines()[-45:]
                snippet = "\n".join(lines)

            if not snippet.strip():
                self.ai_buf.set_text("No hay líneas de registro para analizar.")
                return

            self.btn_ai.set_sensitive(False)
            self.status_lbl.set_text("Consultando a Centinela local (127.0.0.1:8080)...")
            self.ai_buf.set_text("Analizando registro con Centinela SOS...\n")

            def worker():
                try:
                    proc = subprocess.run(
                        ["/usr/bin/sos", "Explica qué indican estas líneas de log en MyKOS SOS (SysVinit) y cómo resolver cualquier error:"],
                        input=snippet[:3500],
                        text=True,
                        capture_output=True,
                        timeout=90,
                    )
                    ans = (proc.stdout or proc.stderr or "(Sin respuesta)").strip()
                except FileNotFoundError:
                    ans = "No se encontró /usr/bin/sos en este equipo."
                except Exception as exc:
                    ans = f"No se pudo consultar a Centinela: {exc}"

                def done():
                    self.ai_buf.set_text(ans)
                    self.btn_ai.set_sensitive(True)
                    self.status_lbl.set_text("Análisis de Centinela completado.")
                self.GLib.idle_add(done)

            threading.Thread(target=worker, daemon=True).start()

    win = SosLogsWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Visor Unificado de Registros")
    ap.add_argument("--source", choices=[s[0] for s in get_log_sources()], help="Volcar una fuente por terminal")
    ap.add_argument("--errors", action="store_true", help="Mostrar únicamente errores y avisos")
    args = ap.parse_args()

    if args.source:
        txt = collect_log_source(args.source)
        print(filter_log_lines(txt, errors_only=args.errors))
        return
    run_gui()


if __name__ == "__main__":
    main()
