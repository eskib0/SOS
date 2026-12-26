#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Capturador de Pantalla Nativo (sos-screenshot)
100% Python 3 + GTK3 / Gdk / Cairo (cero dependencias externas).
Modos:
- Pantalla completa (con retardo opcional).
- Selección interactiva de área con el ratón (overlay translúcido Cairo).
- Copia directa al portapapeles X11 y guardado en ~/Imágenes/Capturas.
CLI rápido (ideal para tecla Print):
  sos-screenshot             # Abre ventana de captura
  sos-screenshot --full      # Captura pantalla completa directa y abre previsualización
  sos-screenshot --area      # Lanza selector de recorte directo
"""

import argparse
import datetime
import os
import sys
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk


CSS = b"""
window.sos-main { background-color: #0e141c; color: #e6edf3; }
.sos-hdr {
    background: linear-gradient(135deg, rgba(21, 166, 240, 0.24), rgba(15, 23, 42, 0.94));
    border-bottom: 1px solid rgba(255, 255, 255, 0.09);
    padding: 13px 18px;
}
.sos-title { font-size: 16px; font-weight: 800; color: #ffffff; }
.sos-sub { font-size: 11.5px; color: #94a3b8; }
.sos-card {
    background-color: #151f2c;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
    padding: 12px 14px;
}
button {
    background-color: #1c2838;
    background-image: none;
    color: #e6edf3;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 600;
}
button:hover { background-color: #26364b; }
button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
spinbutton {
    background-color: #0e151f;
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.16);
    border-radius: 8px;
}
"""


def default_captures_dir() -> Path:
    for cand in (Path.home() / "Imágenes", Path.home() / "Pictures", Path.home()):
        if cand.is_dir():
            out = cand / "Capturas" if cand != Path.home() else cand / "Capturas_SOS"
            out.mkdir(parents=True, exist_ok=True)
            return out
    out = Path.home() / "Capturas"
    out.mkdir(parents=True, exist_ok=True)
    return out


def capture_root_pixbuf(rect=None):
    root_win = Gdk.get_default_root_window()
    if not root_win:
        return None
    w = root_win.get_width()
    h = root_win.get_height()
    if rect:
        x, y, rw, rh = rect
        x = max(0, min(w - 1, int(x)))
        y = max(0, min(h - 1, int(y)))
        rw = max(1, min(w - x, int(rw)))
        rh = max(1, min(h - y, int(rh)))
        return Gdk.pixbuf_get_from_window(root_win, x, y, rw, rh)
    return Gdk.pixbuf_get_from_window(root_win, 0, 0, w, h)


class AreaSelectorOverlay(Gtk.Window):
    """Selector de recorte a pantalla completa sobre una instantánea congelada del escritorio."""

    def __init__(self, frozen_pb, on_done):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self._pb = frozen_pb
        self._on_done = on_done
        self._dragging = False
        self._x0 = self._y0 = self._x1 = self._y1 = 0

        self.set_decorated(False)
        self.set_app_paintable(True)
        self.set_keep_above(True)
        self.fullscreen()

        self.darea = Gtk.DrawingArea()
        self.darea.add_events(
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
        )
        self.darea.connect("draw", self._on_draw)
        self.darea.connect("button-press-event", self._on_press)
        self.darea.connect("motion-notify-event", self._on_motion)
        self.darea.connect("button-release-event", self._on_release)
        self.connect("key-press-event", self._on_key)
        self.connect("realize", self._on_realize)
        self.add(self.darea)

    def _on_realize(self, _w):
        win = self.get_window()
        if win:
            cur = Gdk.Cursor.new_for_display(Gdk.Display.get_default(), Gdk.CursorType.CROSSHAIR)
            win.set_cursor(cur)

    def _rect(self):
        x = min(self._x0, self._x1)
        y = min(self._y0, self._y1)
        w = abs(self._x1 - self._x0)
        h = abs(self._y1 - self._y0)
        return int(x), int(y), int(w), int(h)

    def _on_draw(self, _widget, cr):
        Gdk.cairo_set_source_pixbuf(cr, self._pb, 0, 0)
        cr.paint()

        # Velo oscuro
        cr.set_source_rgba(0.03, 0.05, 0.09, 0.52)
        cr.paint()

        x, y, w, h = self._rect()
        if w > 2 and h > 2:
            cr.save()
            cr.rectangle(x, y, w, h)
            cr.clip()
            Gdk.cairo_set_source_pixbuf(cr, self._pb, 0, 0)
            cr.paint()
            cr.restore()

            cr.set_source_rgb(0.082, 0.651, 0.941)
            cr.set_line_width(2.0)
            cr.rectangle(x, y, w, h)
            cr.stroke()
        return False

    def _on_press(self, _w, ev):
        if ev.button == 1:
            self._dragging = True
            self._x0 = self._x1 = ev.x
            self._y0 = self._y1 = ev.y
            self.darea.queue_draw()
        elif ev.button == 3:
            self._cancel()

    def _on_motion(self, _w, ev):
        if self._dragging:
            self._x1 = ev.x
            self._y1 = ev.y
            self.darea.queue_draw()

    def _on_release(self, _w, ev):
        if ev.button == 1 and self._dragging:
            self._dragging = False
            self._x1 = ev.x
            self._y1 = ev.y
            x, y, w, h = self._rect()
            self.destroy()
            if w > 5 and h > 5:
                sub = self._pb.new_subpixbuf(
                    max(0, x),
                    max(0, y),
                    min(w, self._pb.get_width() - max(0, x)),
                    min(h, self._pb.get_height() - max(0, y)),
                )
                self._on_done(sub.copy())
            else:
                self._on_done(None)

    def _on_key(self, _w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self._cancel()
            return True
        return False

    def _cancel(self):
        self.destroy()
        self._on_done(None)


class SosScreenshotWindow(Gtk.Window):
    def __init__(self, initial_mode: str | None = None):
        super().__init__(title="Capturador de Pantalla — MyKOS SOS")
        self.get_style_context().add_class("sos-main")
        self.set_default_size(640, 480)
        self.set_position(Gtk.WindowPosition.CENTER)
        for ico in ("/usr/share/pixmaps/sos-screenshot.png", "/usr/share/pixmaps/mykos-sos.png"):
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

        self._pixbuf = None
        self._build_ui()

        if initial_mode == "full":
            pb = capture_root_pixbuf()
            if pb:
                self._set_captured(pb, auto_save=True)
        elif initial_mode == "area":
            GLib.timeout_add(120, lambda: (self._start_capture("area", force_now=True), False)[1])

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        hdr = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        hdr.get_style_context().add_class("sos-hdr")
        t = Gtk.Label(label="Capturador de Pantalla MyKOS SOS")
        t.set_xalign(0)
        t.get_style_context().add_class("sos-title")
        s = Gtk.Label(label="Captura pantalla completa o recorta un área con el ratón (guarda PNG y copia al portapapeles)")
        s.set_xalign(0)
        s.get_style_context().add_class("sos-sub")
        hdr.pack_start(t, False, False, 0)
        hdr.pack_start(s, False, False, 0)
        root.pack_start(hdr, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_border_width(14)
        root.pack_start(body, True, True, 0)

        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl.get_style_context().add_class("sos-card")

        btn_full = Gtk.Button(label="Capturar pantalla completa")
        btn_full.get_style_context().add_class("sos-primary")
        btn_full.connect("clicked", lambda *_: self._start_capture("full"))
        ctrl.pack_start(btn_full, False, False, 0)

        btn_area = Gtk.Button(label="Recortar área")
        btn_area.connect("clicked", lambda *_: self._start_capture("area"))
        ctrl.pack_start(btn_area, False, False, 0)

        lbl_d = Gtk.Label(label="Retardo (s):")
        ctrl.pack_start(lbl_d, False, False, 4)
        self.spin_delay = Gtk.SpinButton.new_with_range(0, 15, 1)
        self.spin_delay.set_value(0)
        ctrl.pack_start(self.spin_delay, False, False, 0)

        body.pack_start(ctrl, False, False, 0)

        prev_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        prev_card.get_style_context().add_class("sos-card")
        self.preview_img = Gtk.Image()
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.add(self.preview_img)
        prev_card.pack_start(sc, True, True, 0)
        body.pack_start(prev_card, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status_lbl = Gtk.Label(label=f"Carpeta destino: {default_captures_dir()}")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-sub")
        foot.pack_start(self.status_lbl, True, True, 0)

        self.btn_copy = Gtk.Button(label="Copiar al portapapeles")
        self.btn_copy.set_sensitive(False)
        self.btn_copy.connect("clicked", self._on_copy)
        foot.pack_start(self.btn_copy, False, False, 0)

        self.btn_save = Gtk.Button(label="Guardar como...")
        self.btn_save.set_sensitive(False)
        self.btn_save.connect("clicked", self._on_save_as)
        foot.pack_start(self.btn_save, False, False, 0)

        body.pack_start(foot, False, False, 0)

    def _start_capture(self, mode: str, force_now: bool = False):
        delay = 0 if force_now else int(self.spin_delay.get_value())
        self.hide()
        while Gtk.events_pending():
            Gtk.main_iteration()

        wait_ms = max(220, delay * 1000)
        GLib.timeout_add(wait_ms, self._do_capture_after_hide, mode)

    def _do_capture_after_hide(self, mode: str):
        pb = capture_root_pixbuf()
        if not pb:
            self.show_all()
            self.status_lbl.set_text("No se pudo acceder a la pantalla X11.")
            return False

        if mode == "full":
            self.show_all()
            self._set_captured(pb, auto_save=True)
        else:
            def after_area(sub_pb):
                self.show_all()
                if sub_pb:
                    self._set_captured(sub_pb, auto_save=True)
                else:
                    self.status_lbl.set_text("Recorte cancelado.")

            ov = AreaSelectorOverlay(pb, after_area)
            ov.show_all()
        return False

    def _set_captured(self, pb, auto_save: bool = True):
        self._pixbuf = pb
        w, h = pb.get_width(), pb.get_height()
        scale = min(1.0, 560.0 / max(1, w), 270.0 / max(1, h))
        thumb = pb.scale_simple(max(1, int(w * scale)), max(1, int(h * scale)), GdkPixbuf.InterpType.BILINEAR)
        self.preview_img.set_from_pixbuf(thumb)
        self.btn_copy.set_sensitive(True)
        self.btn_save.set_sensitive(True)

        # Copiar al portapapeles automáticamente
        clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clip.set_image(pb)
        clip.store()

        if auto_save:
            ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            out_path = default_captures_dir() / f"Captura_SOS_{ts}.png"
            try:
                pb.savev(str(out_path), "png", [], [])
                self.status_lbl.set_text(f"Guardada en {out_path} y copiada al portapapeles ({w}×{h})")
            except Exception as exc:
                self.status_lbl.set_text(f"Copiada al portapapeles ({w}×{h}) · Error al guardar: {exc}")

    def _on_copy(self, _btn):
        if not self._pixbuf:
            return
        clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clip.set_image(self._pixbuf)
        clip.store()
        self.status_lbl.set_text("Imagen copiada al portapapeles.")

    def _on_save_as(self, _btn):
        if not self._pixbuf:
            return
        dlg = Gtk.FileChooserDialog(
            title="Guardar captura",
            parent=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Guardar", Gtk.ResponseType.ACCEPT)
        dlg.set_do_overwrite_confirmation(True)
        dlg.set_current_folder(str(default_captures_dir()))
        ts = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        dlg.set_current_name(f"Captura_SOS_{ts}.png")
        if dlg.run() == Gtk.ResponseType.ACCEPT:
            fn = dlg.get_filename()
            if fn:
                if not fn.lower().endswith(".png"):
                    fn += ".png"
                self._pixbuf.savev(fn, "png", [], [])
                self.status_lbl.set_text(f"Guardada en: {fn}")
        dlg.destroy()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Capturador de Pantalla")
    ap.add_argument("--full", action="store_true", help="Capturar pantalla completa al instante")
    ap.add_argument("--area", action="store_true", help="Iniciar recorte de área al instante")
    args = ap.parse_args()

    mode = "full" if args.full else ("area" if args.area else None)
    win = SosScreenshotWindow(initial_mode=mode)
    win.connect("destroy", Gtk.main_quit)
    if mode != "area":
        win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
