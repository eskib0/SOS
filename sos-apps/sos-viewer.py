#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Visor de Imágenes Nativo (sos-viewer)
Visor ultrarrápido en Python 3 + GTK3 / GdkPixbuf:
- Navegación con flechas Izquierda/Derecha por todas las imágenes de la carpeta.
- Zoom (+ / - / rueda del ratón / ajustar a ventana / 1:1), rotación 90° y pantalla completa (F11).
- Botón directo "Establecer como fondo de escritorio" integrado con XFCE4 / MyKOS SOS.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".svg", ".ico", ".tif", ".tiff"}

CSS = b"""
window { background-color: #090d13; color: #e6edf3; }
.sos-bar {
    background-color: #131b26;
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
    padding: 8px 12px;
}
.sos-foot {
    background-color: #131b26;
    border-top: 1px solid rgba(255, 255, 255, 0.08);
    padding: 6px 14px;
    font-size: 11.5px;
    color: #94a3b8;
}
button {
    background-color: #1c2838;
    background-image: none;
    color: #e6edf3;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 8px;
    padding: 5px 11px;
    font-weight: 600;
}
button:hover { background-color: #26364b; }
button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
"""


class SosImageViewer(Gtk.Window):
    def __init__(self, initial_path: str | None = None):
        super().__init__(title="Visor de Imágenes — MyKOS SOS")
        screen = Gdk.Screen.get_default()
        sw = screen.get_width() if screen else 1024
        sh = screen.get_height() if screen else 768
        self.set_default_size(min(960, max(640, sw - 40)), min(660, max(480, sh - 60)))
        self.set_position(Gtk.WindowPosition.CENTER)
        for ico in ("/usr/share/pixmaps/sos-viewer.png", "/usr/share/pixmaps/mykos-sos.png"):
            if Path(ico).exists():
                try:
                    self.set_icon_from_file(ico)
                    break
                except Exception:
                    pass

        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5
        )

        self._orig_pixbuf = None
        self._current_file: Path | None = None
        self._siblings: list[Path] = []
        self._fit_mode = True
        self._zoom = 1.0
        self._fullscreen = False

        self._build_ui()
        self.connect("key-press-event", self._on_key_press)
        self.canvas.connect("size-allocate", lambda *_: self._queue_redraw())

        if initial_path and Path(initial_path).is_file():
            self.load_image(Path(initial_path).resolve())
        elif Path("/usr/share/backgrounds/sos").is_dir():
            imgs = sorted([p for p in Path("/usr/share/backgrounds/sos").iterdir() if p.suffix.lower() in IMAGE_EXTS])
            if imgs:
                self.load_image(imgs[0])

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar.get_style_context().add_class("sos-bar")

        btn_open = Gtk.Button(label="Abrir...")
        btn_open.connect("clicked", self._on_open_dialog)
        bar.pack_start(btn_open, False, False, 0)

        btn_prev = Gtk.Button(label="◀ Anterior")
        btn_prev.connect("clicked", lambda *_: self.step_image(-1))
        bar.pack_start(btn_prev, False, False, 0)

        btn_next = Gtk.Button(label="Siguiente ▶")
        btn_next.connect("clicked", lambda *_: self.step_image(1))
        bar.pack_start(btn_next, False, False, 0)

        for lbl, cb in [
            ("−", lambda *_: self.adjust_zoom(0.8)),
            ("+", lambda *_: self.adjust_zoom(1.25)),
            ("Ajustar", lambda *_: self.set_fit(True)),
            ("1:1", lambda *_: self.set_fit(False, 1.0)),
            ("↻ Rotar", lambda *_: self.rotate_90()),
            ("Pantalla completa", lambda *_: self.toggle_fullscreen()),
        ]:
            b = Gtk.Button(label=lbl)
            b.connect("clicked", cb)
            bar.pack_start(b, False, False, 0)

        btn_wp = Gtk.Button(label="Poner como fondo")
        btn_wp.get_style_context().add_class("sos-primary")
        btn_wp.connect("clicked", self._on_set_wallpaper)
        bar.pack_end(btn_wp, False, False, 0)

        root.pack_start(bar, False, False, 0)

        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.eb = Gtk.EventBox()
        self.eb.add_events(Gdk.EventMask.SCROLL_MASK)
        self.eb.connect("scroll-event", self._on_scroll_zoom)
        self.canvas = Gtk.Image()
        self.eb.add(self.canvas)
        self.scroll.add(self.eb)
        root.pack_start(self.scroll, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        foot.get_style_context().add_class("sos-foot")
        self.info_lbl = Gtk.Label(label="Abre una imagen o usa las flechas ◀ ▶ para navegar.")
        self.info_lbl.set_xalign(0)
        foot.pack_start(self.info_lbl, True, True, 0)
        root.pack_start(foot, False, False, 0)

    def _on_open_dialog(self, _btn):
        dlg = Gtk.FileChooserDialog(
            title="Abrir imagen",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Abrir", Gtk.ResponseType.ACCEPT)
        flt = Gtk.FileFilter()
        flt.set_name("Imágenes (PNG, JPG, WebP, SVG, GIF, BMP)")
        for ext in IMAGE_EXTS:
            flt.add_pattern(f"*{ext}")
            flt.add_pattern(f"*{ext.upper()}")
        dlg.add_filter(flt)
        if self._current_file:
            dlg.set_current_folder(str(self._current_file.parent))
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            fn = dlg.get_filename()
            if fn:
                self.load_image(Path(fn).resolve())
        dlg.destroy()

    def load_image(self, path: Path):
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file(str(path))
            pb = pb.apply_embedded_orientation() or pb
        except Exception as exc:
            self.info_lbl.set_text(f"No se pudo abrir {path.name}: {exc}")
            return

        self._orig_pixbuf = pb
        self._current_file = path
        self._fit_mode = True
        self._siblings = sorted(
            [p for p in path.parent.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS],
            key=lambda p: p.name.lower(),
        )
        self.set_title(f"{path.name} — Visor MyKOS SOS")
        self._render()

    def _queue_redraw(self):
        if self._fit_mode and self._orig_pixbuf:
            GLib.idle_add(self._render)

    def _render(self):
        if not self._orig_pixbuf:
            return False
        ow = self._orig_pixbuf.get_width()
        oh = self._orig_pixbuf.get_height()
        alloc = self.scroll.get_allocation()
        aw = max(120, alloc.width - 16)
        ah = max(120, alloc.height - 16)

        if self._fit_mode:
            scale = min(1.0, aw / float(ow), ah / float(oh))
            self._zoom = scale
        else:
            scale = self._zoom

        tw = max(1, int(ow * scale))
        th = max(1, int(oh * scale))
        if tw == ow and th == oh:
            scaled = self._orig_pixbuf
        else:
            scaled = self._orig_pixbuf.scale_simple(tw, th, GdkPixbuf.InterpType.BILINEAR)
        self.canvas.set_from_pixbuf(scaled)

        if self._current_file:
            idx_txt = ""
            if self._current_file in self._siblings:
                idx_txt = f"[{self._siblings.index(self._current_file) + 1}/{len(self._siblings)}]  "
            sz_kb = self._current_file.stat().st_size / 1024.0
            self.info_lbl.set_text(
                f"{idx_txt}{self._current_file.name}  ·  {ow}×{oh} px  ·  Zoom {int(scale * 100)} %  ·  {sz_kb:.1f} KB"
            )
        return False

    def adjust_zoom(self, factor: float):
        if not self._orig_pixbuf:
            return
        self._fit_mode = False
        self._zoom = max(0.05, min(8.0, self._zoom * factor))
        self._render()

    def set_fit(self, fit: bool, zoom: float = 1.0):
        self._fit_mode = fit
        if not fit:
            self._zoom = zoom
        self._render()

    def rotate_90(self):
        if not self._orig_pixbuf:
            return
        self._orig_pixbuf = self._orig_pixbuf.rotate_simple(GdkPixbuf.PixbufRotation.CLOCKWISE)
        self._render()

    def step_image(self, delta: int):
        if not self._siblings or not self._current_file or self._current_file not in self._siblings:
            return
        idx = (self._siblings.index(self._current_file) + delta) % len(self._siblings)
        self.load_image(self._siblings[idx])

    def toggle_fullscreen(self):
        self._fullscreen = not self._fullscreen
        if self._fullscreen:
            self.fullscreen()
        else:
            self.unfullscreen()

    def _on_scroll_zoom(self, _w, event):
        if event.direction == Gdk.ScrollDirection.UP:
            self.adjust_zoom(1.15)
            return True
        if event.direction == Gdk.ScrollDirection.DOWN:
            self.adjust_zoom(0.87)
            return True
        return False

    def _on_key_press(self, _w, event):
        k = event.keyval
        if k == Gdk.KEY_Escape:
            if self._fullscreen:
                self.toggle_fullscreen()
            else:
                self.close()
            return True
        if k == Gdk.KEY_Left:
            self.step_image(-1)
            return True
        if k == Gdk.KEY_Right:
            self.step_image(1)
            return True
        if k in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add):
            self.adjust_zoom(1.2)
            return True
        if k in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract):
            self.adjust_zoom(0.83)
            return True
        if k == Gdk.KEY_F11:
            self.toggle_fullscreen()
            return True
        return False

    def _on_set_wallpaper(self, _btn):
        if not self._current_file:
            return
        wp = str(self._current_file)
        applied = 0
        if shutil.which("xfconf-query"):
            p = subprocess.run(["xfconf-query", "-c", "xfce4-desktop", "-l"], stdout=subprocess.PIPE, text=True)
            props = [ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip().endswith("/last-image")]
            if not props:
                props = [
                    "/backdrop/screen0/monitor0/workspace0/last-image",
                    "/backdrop/screen0/monitorNone-1/workspace0/last-image",
                    "/backdrop/screen0/monitordefault/workspace0/last-image",
                ]
            for prop in props:
                subprocess.run(
                    ["xfconf-query", "-c", "xfce4-desktop", "-p", prop, "-n", "-t", "string", "-s", wp],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                applied += 1
        self.info_lbl.set_text(f"Fondo de escritorio actualizado a: {self._current_file.name}")


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else None
    win = SosImageViewer(arg)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
