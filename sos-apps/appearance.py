#!/usr/bin/env python3
import os
import subprocess
import threading
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib

CSS = b"""
window {
    background-color: #0f1419;
    color: #e6edf3;
}
.sos-header {
    background-color: #161d26;
    border-bottom: 1px solid #263241;
    padding: 10px 14px;
}
.sos-title {
    font-size: 16px;
    font-weight: bold;
    color: #38bdf8;
}
.sos-sub {
    font-size: 11px;
    color: #8b9bb0;
}
.sos-section {
    font-size: 13px;
    font-weight: bold;
    color: #7dd3fc;
}
.sos-card {
    background-color: #151d27;
    border: 1px solid #263241;
    border-radius: 8px;
    padding: 10px;
}
.sos-status {
    font-size: 11px;
    color: #94a3b8;
}
button {
    background-color: #1d2836;
    color: #e6edf3;
    border: 1px solid #2c3b4d;
    border-radius: 6px;
    padding: 6px 12px;
}
button:hover {
    background-color: #263649;
}
button.primary {
    background-color: #0284c7;
    border-color: #0ea5e9;
    color: #ffffff;
    font-weight: bold;
}
combobox button {
    background-color: #18202a;
    color: #e6edf3;
    border: 1px solid #2c3b4d;
    border-radius: 6px;
}
"""


def run_cmd(cmd, timeout=8):
    try:
        r = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"No encontrado: {cmd[0]}"
    except Exception as exc:
        return 1, "", str(exc)


def xfconf_get(channel, prop, default=""):
    rc, out, _ = run_cmd(["xfconf-query", "-c", channel, "-p", prop])
    return out if rc == 0 and out else default


def xfconf_set(channel, prop, value, vtype="string"):
    rc, _, _ = run_cmd([
        "xfconf-query", "-c", channel, "-p", prop,
        "-n", "-t", vtype, "-s", str(value),
    ])
    return rc == 0


def list_themes(kind="gtk"):
    found = set()
    bases = [
        "/usr/share/themes",
        os.path.expanduser("~/.themes"),
        os.path.expanduser("~/.local/share/themes"),
    ]
    for base in bases:
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            full = os.path.join(base, name)
            if not os.path.isdir(full):
                continue
            if kind == "gtk" and (os.path.isdir(os.path.join(full, "gtk-3.0")) or os.path.isdir(os.path.join(full, "gtk-3.20"))):
                found.add(name)
            elif kind == "xfwm4" and os.path.isdir(os.path.join(full, "xfwm4")):
                found.add(name)
    if not found:
        found.add("Adwaita")
    return sorted(found)


def list_icons():
    found = set()
    bases = [
        "/usr/share/icons",
        os.path.expanduser("~/.icons"),
        os.path.expanduser("~/.local/share/icons"),
    ]
    for base in bases:
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            full = os.path.join(base, name)
            if os.path.isfile(os.path.join(full, "index.theme")):
                found.add(name)
    if not found:
        found.add("Adwaita")
    return sorted(found)


def write_gtk3_dark_pref(prefer_dark):
    cfg_dir = os.path.expanduser("~/.config/gtk-3.0")
    os.makedirs(cfg_dir, exist_ok=True)
    ini_path = os.path.join(cfg_dir, "settings.ini")
    lines = []
    if os.path.isfile(ini_path):
        with open(ini_path, "r", encoding="utf-8", errors="ignore") as f:
            lines = f.read().splitlines()
    if not any(ln.strip() == "[Settings]" for ln in lines):
        lines.insert(0, "[Settings]")
    key = "gtk-application-prefer-dark-theme"
    val = "1" if prefer_dark else "0"
    updated = False
    for i, ln in enumerate(lines):
        if ln.strip().startswith(key):
            lines[i] = f"{key}={val}"
            updated = True
            break
    if not updated:
        lines.append(f"{key}={val}")
    with open(ini_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


class AppearanceApp(Gtk.Window):
    def __init__(self):
        super().__init__(title="Apariencia MyKOS SOS")
        self.set_default_size(700, 520)
        self.set_position(Gtk.WindowPosition.CENTER)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # Cabecera
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("sos-header")
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl_t = Gtk.Label(label="Apariencia — MyKOS SOS")
        lbl_t.set_xalign(0)
        lbl_t.get_style_context().add_class("sos-title")
        lbl_s = Gtk.Label(label="Layouts de escritorio XFCE4, modo claro/oscuro, temas e iconos")
        lbl_s.set_xalign(0)
        lbl_s.get_style_context().add_class("sos-sub")
        tbox.pack_start(lbl_t, False, False, 0)
        tbox.pack_start(lbl_s, False, False, 0)
        header.pack_start(tbox, True, True, 0)
        root.pack_start(header, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        body.set_border_width(14)
        root.pack_start(body, True, True, 0)

        # 1. Layouts de escritorio
        lbl1 = Gtk.Label(label="1. Distribución de paneles XFCE4")
        lbl1.set_xalign(0)
        lbl1.get_style_context().add_class("sos-section")
        body.pack_start(lbl1, False, False, 0)

        lay_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        lay_box.set_homogeneous(True)
        for title, desc, key in (
            ("Clásico / Zorin", "Barra inferior completa (38px)", "zorin"),
            ("Moderno / macOS", "Barra superior + dock inferior", "macos"),
            ("Compacto", "Panel superior único (30px)", "compact"),
        ):
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.get_style_context().add_class("sos-card")
            lt = Gtk.Label(label=title)
            lt.get_style_context().add_class("sos-section")
            ld = Gtk.Label(label=desc)
            ld.set_line_wrap(True)
            btn = Gtk.Button(label="Activar layout")
            btn.connect("clicked", lambda _b, k=key: self.apply_layout(k))
            card.pack_start(lt, False, False, 0)
            card.pack_start(ld, True, True, 0)
            card.pack_end(btn, False, False, 0)
            lay_box.pack_start(card, True, True, 0)
        body.pack_start(lay_box, False, False, 0)

        # 2. Modo rápido Claro / Oscuro
        lbl2 = Gtk.Label(label="2. Modo rápido de color")
        lbl2.set_xalign(0)
        lbl2.get_style_context().add_class("sos-section")
        body.pack_start(lbl2, False, False, 0)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_dark = Gtk.Button(label="Modo Oscuro (Recomendado)")
        btn_dark.get_style_context().add_class("primary")
        btn_dark.connect("clicked", lambda *_: self.apply_color_mode(True))
        btn_light = Gtk.Button(label="Modo Claro")
        btn_light.connect("clicked", lambda *_: self.apply_color_mode(False))
        mode_box.pack_start(btn_dark, True, True, 0)
        mode_box.pack_start(btn_light, True, True, 0)
        body.pack_start(mode_box, False, False, 0)

        # 3. Temas e iconos
        lbl3 = Gtk.Label(label="3. Personalización fina")
        lbl3.set_xalign(0)
        lbl3.get_style_context().add_class("sos-section")
        body.pack_start(lbl3, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        self.gtk_themes = list_themes("gtk")
        self.wm_themes = list_themes("xfwm4")
        self.icon_themes = list_icons()
        self.fonts = ["Sans 9", "Sans 10", "Sans 11", "Sans 12", "DejaVu Sans 10", "DejaVu Sans 11"]

        self.combo_gtk = self._make_combo(self.gtk_themes, xfconf_get("xsettings", "/Net/ThemeName", "Adwaita-dark"))
        self.combo_wm = self._make_combo(self.wm_themes, xfconf_get("xfwm4", "/general/theme", "Default"))
        self.combo_icon = self._make_combo(self.icon_themes, xfconf_get("xsettings", "/Net/IconThemeName", "Adwaita"))
        self.combo_font = self._make_combo(self.fonts, xfconf_get("xsettings", "/Gtk/FontName", "Sans 10"))

        rows = [
            ("Tema GTK:", self.combo_gtk),
            ("Borde de ventanas:", self.combo_wm),
            ("Paquete de iconos:", self.combo_icon),
            ("Fuente del sistema:", self.combo_font),
        ]
        for i, (label_txt, widget) in enumerate(rows):
            l = Gtk.Label(label=label_txt)
            l.set_xalign(0)
            widget.set_hexpand(True)
            grid.attach(l, 0, i, 1, 1)
            grid.attach(widget, 1, i, 1, 1)
        body.pack_start(grid, False, False, 0)

        # Pie
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.status_lbl = Gtk.Label(label="Listo")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-status")
        footer.pack_start(self.status_lbl, True, True, 0)

        btn_apply = Gtk.Button(label="Aplicar temas")
        btn_apply.get_style_context().add_class("primary")
        btn_apply.connect("clicked", self.on_apply_custom)
        footer.pack_end(btn_apply, False, False, 0)
        body.pack_end(footer, False, False, 0)

    def _make_combo(self, items, current):
        combo = Gtk.ComboBoxText()
        active_idx = 0
        for idx, item in enumerate(items):
            combo.append_text(item)
            if item == current:
                active_idx = idx
        combo.set_active(active_idx)
        return combo

    def set_status(self, text):
        GLib.idle_add(self.status_lbl.set_text, text)

    def apply_layout(self, layout):
        def work():
            self.set_status(f"Aplicando layout {layout}...")
            if layout == "zorin":
                xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=8;x=0;y=0")
                xfconf_set("xfce4-panel", "/panels/panel-1/position-locked", "true", "bool")
                xfconf_set("xfce4-panel", "/panels/panel-1/size", "38", "int")
                xfconf_set("xfce4-panel", "/panels/panel-1/length", "100", "int")
                xfconf_set("xfce4-panel", "/panels/panel-2/autohide-behavior", "2", "int")
            elif layout == "macos":
                xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=6;x=0;y=0")
                xfconf_set("xfce4-panel", "/panels/panel-1/position-locked", "true", "bool")
                xfconf_set("xfce4-panel", "/panels/panel-1/size", "28", "int")
                xfconf_set("xfce4-panel", "/panels/panel-1/length", "100", "int")
                xfconf_set("xfce4-panel", "/panels/panel-2/position", "p=10;x=0;y=0")
                xfconf_set("xfce4-panel", "/panels/panel-2/size", "48", "int")
                xfconf_set("xfce4-panel", "/panels/panel-2/length", "1", "int")
                xfconf_set("xfce4-panel", "/panels/panel-2/autohide-behavior", "0", "int")
            elif layout == "compact":
                xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=6;x=0;y=0")
                xfconf_set("xfce4-panel", "/panels/panel-1/position-locked", "true", "bool")
                xfconf_set("xfce4-panel", "/panels/panel-1/size", "30", "int")
                xfconf_set("xfce4-panel", "/panels/panel-1/length", "100", "int")
                xfconf_set("xfce4-panel", "/panels/panel-2/autohide-behavior", "2", "int")
            run_cmd(["xfce4-panel", "-r"], timeout=5)
            self.set_status(f"Layout '{layout}' aplicado")

        threading.Thread(target=work, daemon=True).start()

    def apply_color_mode(self, dark):
        def work():
            write_gtk3_dark_pref(dark)
            preferred = None
            if dark:
                for cand in ("Adwaita-dark", "Arc-Dark", "Greybird-dark", "Breeze-Dark"):
                    if cand in self.gtk_themes:
                        preferred = cand
                        break
            else:
                for cand in ("Adwaita", "Arc", "Greybird", "Default"):
                    if cand in self.gtk_themes:
                        preferred = cand
                        break
            if preferred:
                xfconf_set("xsettings", "/Net/ThemeName", preferred)
            self.set_status(f"Modo {'oscuro' if dark else 'claro'} aplicado" + (f" ({preferred})" if preferred else ""))

        threading.Thread(target=work, daemon=True).start()

    def on_apply_custom(self, *_args):
        gtk_t = self.combo_gtk.get_active_text()
        wm_t = self.combo_wm.get_active_text()
        ico_t = self.combo_icon.get_active_text()
        fnt = self.combo_font.get_active_text()

        def work():
            if gtk_t:
                xfconf_set("xsettings", "/Net/ThemeName", gtk_t)
                write_gtk3_dark_pref("dark" in gtk_t.lower())
            if wm_t:
                xfconf_set("xfwm4", "/general/theme", wm_t)
            if ico_t:
                xfconf_set("xsettings", "/Net/IconThemeName", ico_t)
            if fnt:
                xfconf_set("xsettings", "/Gtk/FontName", fnt)
            self.set_status("Temas y fuente aplicados")

        threading.Thread(target=work, daemon=True).start()


def main():
    win = AppearanceApp()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
