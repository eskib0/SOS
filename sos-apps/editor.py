#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Editor de Texto Ligero (sos-editor)
Para abrir y editar .txt, .md, .sh, .py, .conf y archivos de texto plano sin dependencias extra.
"""

import json
import re
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gtk


CONFIG_FILE = Path.home() / ".config" / "mykos-sos" / "panel.json"


def load_accent_color():
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            accent = str(data.get("accent_color", "#15a6f0")).strip()
            if re.match(r"^#[0-9a-fA-F]{6}$", accent):
                return accent
    except Exception:
        pass
    return "#15a6f0"


class TextEditorWindow(Gtk.Window):
    def __init__(self, file_path=None):
        super().__init__(title="Editor de Texto — MyKOS SOS")
        self.set_default_size(820, 560)
        self.set_position(Gtk.WindowPosition.CENTER)
        if Path("/usr/share/pixmaps/sos-editor.png").exists():
            try:
                self.set_icon_from_file("/usr/share/pixmaps/sos-editor.png")
            except Exception:
                pass
        self.accent = load_accent_color()
        self.current_path = Path(file_path).expanduser().resolve() if file_path else None
        self._modified = False

        self._apply_css()
        self._build_ui()

        if self.current_path and self.current_path.exists():
            self.load_file(self.current_path)
        else:
            self._update_title()

        self.connect("delete-event", self.on_delete)

    def _apply_css(self):
        css = f"""
        window {{
            background-color: #0e141c;
            color: #e6edf3;
        }}
        .sos-ed-bar {{
            background-color: #141d29;
            border-bottom: 1px solid rgba(255, 255, 255, 0.08);
            padding: 8px 12px;
        }}
        button.sos-ed-btn {{
            background-color: rgba(255, 255, 255, 0.06);
            background-image: none;
            color: #e2e8f0;
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 8px;
            padding: 5px 12px;
            font-size: 12px;
            font-weight: 600;
            box-shadow: none;
        }}
        button.sos-ed-btn:hover {{
            background-color: rgba(255, 255, 255, 0.12);
            border-color: {self.accent};
        }}
        button.sos-ed-primary {{
            background-color: {self.accent};
            background-image: none;
            color: #ffffff;
            border: 1px solid {self.accent};
            border-radius: 8px;
            padding: 5px 14px;
            font-size: 12px;
            font-weight: 700;
            box-shadow: none;
        }}
        .sos-ed-view, .sos-ed-view text {{
            background-color: #0b1016;
            color: #f1f5f9;
            font-family: monospace;
            font-size: 13px;
            padding: 12px;
        }}
        .sos-ed-status {{
            background-color: #121a24;
            border-top: 1px solid rgba(255, 255, 255, 0.08);
            padding: 5px 12px;
            font-size: 11.5px;
            color: #94a3b8;
        }}
        """.encode("utf-8")
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5,
        )

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bar.get_style_context().add_class("sos-ed-bar")

        for label, cb, is_primary in [
            ("Nuevo", self.on_new, False),
            ("Abrir", self.on_open, False),
            ("Guardar", self.on_save, True),
            ("Guardar como...", self.on_save_as, False),
        ]:
            btn = Gtk.Button(label=label)
            btn.get_style_context().add_class("sos-ed-primary" if is_primary else "sos-ed-btn")
            btn.connect("clicked", cb)
            bar.pack_start(btn, False, False, 0)

        self.path_lbl = Gtk.Label(label="Sin título")
        self.path_lbl.set_xalign(1)
        bar.pack_end(self.path_lbl, True, True, 0)
        root.pack_start(bar, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.tv = Gtk.TextView()
        self.tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.tv.get_style_context().add_class("sos-ed-view")
        self.buf = self.tv.get_buffer()
        self.buf.connect("changed", self.on_buf_changed)
        scroll.add(self.tv)
        root.pack_start(scroll, True, True, 0)

        self.status_lbl = Gtk.Label(label="Listo")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-ed-status")
        root.pack_start(self.status_lbl, False, False, 0)

    def _update_title(self):
        name = self.current_path.name if self.current_path else "Sin título"
        mark = " *" if self._modified else ""
        self.set_title(f"{name}{mark} — Editor MyKOS SOS")
        self.path_lbl.set_text(str(self.current_path) if self.current_path else "Nuevo documento")

    def on_buf_changed(self, _buf):
        if not self._modified:
            self._modified = True
            self._update_title()
        text = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), False)
        lines = text.count("\n") + 1
        self.status_lbl.set_text(f"Líneas: {lines}  |  Caracteres: {len(text)}")

    def load_file(self, path):
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
            self.buf.set_text(content)
            self.current_path = path
            self._modified = False
            self._update_title()
            self.status_lbl.set_text(f"Abierto: {path}")
        except Exception as exc:
            self.status_lbl.set_text(f"Error al abrir {path}: {exc}")

    def save_to_path(self, path):
        try:
            text = self.buf.get_text(self.buf.get_start_iter(), self.buf.get_end_iter(), False)
            path.write_text(text, encoding="utf-8")
            self.current_path = path
            self._modified = False
            self._update_title()
            self.status_lbl.set_text(f"Guardado: {path}")
            return True
        except Exception as exc:
            self.status_lbl.set_text(f"Error al guardar: {exc}")
            return False

    def on_new(self, *_args):
        self.current_path = None
        self.buf.set_text("")
        self._modified = False
        self._update_title()

    def on_open(self, *_args):
        dlg = Gtk.FileChooserDialog(title="Abrir archivo", parent=self, action=Gtk.FileChooserAction.OPEN)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OPEN, Gtk.ResponseType.OK)
        resp = dlg.run()
        fname = dlg.get_filename() if resp == Gtk.ResponseType.OK else None
        dlg.destroy()
        if fname:
            self.load_file(Path(fname))

    def on_save(self, *_args):
        if self.current_path:
            self.save_to_path(self.current_path)
        else:
            self.on_save_as()

    def on_save_as(self, *_args):
        dlg = Gtk.FileChooserDialog(title="Guardar como", parent=self, action=Gtk.FileChooserAction.SAVE)
        dlg.set_do_overwrite_confirmation(True)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_SAVE, Gtk.ResponseType.OK)
        if self.current_path:
            dlg.set_filename(str(self.current_path))
        resp = dlg.run()
        fname = dlg.get_filename() if resp == Gtk.ResponseType.OK else None
        dlg.destroy()
        if fname:
            self.save_to_path(Path(fname))

    def on_delete(self, *_args):
        if not self._modified:
            return False
        dlg = Gtk.MessageDialog(
            transient_for=self,
            flags=0,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="¿Guardar los cambios antes de cerrar?",
        )
        dlg.add_buttons("Descartar", Gtk.ResponseType.NO, "Cancelar", Gtk.ResponseType.CANCEL, "Guardar", Gtk.ResponseType.YES)
        resp = dlg.run()
        dlg.destroy()
        if resp == Gtk.ResponseType.YES:
            self.on_save()
            return False
        return resp == Gtk.ResponseType.CANCEL


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    win = TextEditorWindow(arg)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
