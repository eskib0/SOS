#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Lanzador de Aplicaciones Moderno (sos-app-menu)
Inspirado en el menú de aplicaciones de Zorin OS / Windows 11, diseñado para MyKOS SOS 12.4.
Sin dependencias externas: solo Python 3 + PyGObject (GTK 3).
"""

import configparser
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango


CONFIG_FILE = Path.home() / ".config" / "mykos-sos" / "panel.json"
PID_FILE = Path(f"/tmp/sos-app-menu-{os.getuid()}.pid")

DEFAULT_PINNED_NAMES = [
    "sos-settings.desktop",
    "xfce4-terminal.desktop",
    "xfce4-terminal-emulator.desktop",
    "thunar.desktop",
    "firefox.desktop",
    "chromium.desktop",
    "mousepad.desktop",
    "xfce4-taskmanager.desktop",
    "xterm.desktop",
]

CATEGORY_MAP = [
    ("all", "Todas", "view-grid-symbolic", ()),
    ("favorites", "Favoritos", "starred-symbolic", ()),
    ("Accessories", "Accesorios", "applications-utilities-symbolic", ("Utility", "Accessories", "Core", "FileTools", "TextEditor", "Archiving")),
    ("Development", "Desarrollo", "applications-development-symbolic", ("Development", "IDE", "Building", "Debugger")),
    ("Graphics", "Gráficos", "applications-graphics-symbolic", ("Graphics", "2DGraphics", "3DGraphics", "Photography", "Viewer")),
    ("Internet", "Internet", "applications-internet-symbolic", ("Network", "WebBrowser", "Email", "Chat", "FileTransfer", "P2P")),
    ("Multimedia", "Multimedia", "applications-multimedia-symbolic", ("AudioVideo", "Audio", "Video", "Player", "Recorder")),
    ("Office", "Oficina", "applications-office-symbolic", ("Office", "WordProcessor", "Spreadsheet", "Presentation")),
    ("Games", "Juegos", "applications-games-symbolic", ("Game",)),
    ("Settings", "Configuración", "preferences-system-symbolic", ("Settings", "DesktopSettings", "HardwareSettings")),
    ("System", "Sistema", "applications-system-symbolic", ("System", "Monitor", "TerminalEmulator", "FileManager", "Security")),
]


def load_config():
    cfg = {
        "accent_color": "#15a6f0",
        "menu_style": "win_mykos",
        "pinned_apps": [],
        "recent_apps": [],
    }
    try:
        if CONFIG_FILE.exists():
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update(data)
    except Exception:
        pass
    accent = str(cfg.get("accent_color", "#15a6f0")).strip()
    if not re.match(r"^#[0-9a-fA-F]{6}$", accent):
        accent = "#15a6f0"
    cfg["accent_color"] = accent
    if not isinstance(cfg.get("pinned_apps"), list):
        cfg["pinned_apps"] = []
    if not isinstance(cfg.get("recent_apps"), list):
        cfg["recent_apps"] = []
    return cfg


def save_config_updates(updates):
    cfg = load_config()
    cfg.update(updates)
    try:
        CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except Exception:
        pass
    return cfg


def get_panel_position():
    if not shutil.which("xfconf-query"):
        return "bottom"
    try:
        proc = subprocess.run(
            ["xfconf-query", "-c", "xfce4-panel", "-p", "/panels/panel-1/position"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3,
        )
        out = proc.stdout.strip()
        m = re.search(r"p=(\d+)", out)
        if m and int(m.group(1)) in (1, 2, 3, 6):
            return "top"
    except Exception:
        pass
    return "bottom"


def get_panel_size():
    if not shutil.which("xfconf-query"):
        return 40
    try:
        proc = subprocess.run(
            ["xfconf-query", "-c", "xfce4-panel", "-p", "/panels/panel-1/size"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3,
        )
        return max(24, min(64, int(proc.stdout.strip())))
    except Exception:
        return 40


def clean_exec_command(exec_str):
    cleaned = re.sub(r"%[fFuUdDnNickvm]", "", exec_str).strip()
    return re.sub(r"\s+", " ", cleaned)


def discover_desktop_apps():
    search_dirs = [
        Path.home() / ".local" / "share" / "applications",
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    ]
    seen_ids = set()
    apps = []

    for d in search_dirs:
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.desktop")):
            desktop_id = f.name
            if desktop_id in seen_ids or desktop_id in ("sos-app-menu.desktop", "sos-power-menu.desktop"):
                continue
            cp = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                cp.read(f, encoding="utf-8")
            except Exception:
                continue
            if not cp.has_section("Desktop Entry"):
                continue
            sec = cp["Desktop Entry"]
            if sec.get("Type", "Application") != "Application":
                continue
            if sec.get("NoDisplay", "false").lower() == "true" or sec.get("Hidden", "false").lower() == "true":
                continue
            only_in = sec.get("OnlyShowIn", "")
            if only_in and "XFCE" not in only_in.upper() and "GTK" not in only_in.upper():
                continue
            not_in = sec.get("NotShowIn", "")
            if not_in and "XFCE" in not_in.upper():
                continue

            name = sec.get("Name[es]", "") or sec.get("Name[es_ES]", "") or sec.get("Name", "")
            comment = (
                sec.get("Comment[es]", "")
                or sec.get("Comment[es_ES]", "")
                or sec.get("GenericName[es]", "")
                or sec.get("Comment", "")
                or sec.get("GenericName", "")
            )
            exec_raw = sec.get("Exec", "").strip()
            if not name or not exec_raw:
                continue
            exec_cmd = clean_exec_command(exec_raw)
            if not exec_cmd:
                continue

            icon = sec.get("Icon", "application-x-executable").strip() or "application-x-executable"
            terminal = sec.get("Terminal", "false").lower() == "true"
            cats_raw = [c.strip() for c in sec.get("Categories", "").split(";") if c.strip()]
            keywords = sec.get("Keywords[es]", "") + " " + sec.get("Keywords", "")

            mapped_cats = set()
            for cat_id, _label, _icon, match_tags in CATEGORY_MAP:
                if match_tags and any(t in cats_raw for t in match_tags):
                    mapped_cats.add(cat_id)
            if not mapped_cats:
                mapped_cats.add("Accessories")

            seen_ids.add(desktop_id)
            apps.append({
                "id": desktop_id,
                "path": str(f),
                "name": name,
                "comment": comment or "Aplicación del sistema",
                "exec": exec_cmd,
                "icon": icon,
                "terminal": terminal,
                "categories": mapped_cats,
                "search": f"{name} {comment} {keywords} {desktop_id}".lower(),
            })

    apps.sort(key=lambda a: a["name"].lower())
    return apps


def safe_menu_icon(icon_name, size=16, fallback="•"):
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
    return Gtk.Label(label=fallback)


def load_app_icon(icon_value, pixel_size=32):
    img = Gtk.Image()
    if icon_value and Path(icon_value).exists():
        try:
            from gi.repository import GdkPixbuf
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(icon_value, pixel_size, pixel_size, True)
            img.set_from_pixbuf(pb)
            return img
        except Exception:
            pass
    theme = Gtk.IconTheme.get_default()
    icon_name = icon_value or "application-x-executable"
    if icon_name.endswith((".png", ".svg", ".xpm")):
        icon_name = Path(icon_name).stem
    if theme and theme.has_icon(icon_name):
        img.set_from_icon_name(icon_name, Gtk.IconSize.DIALOG)
    else:
        img.set_from_icon_name("application-x-executable", Gtk.IconSize.DIALOG)
    img.set_pixel_size(pixel_size)
    return img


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
        except (ValueError, ProcessLookupError, PermissionError):
            try:
                PID_FILE.unlink()
            except OSError:
                pass
    try:
        PID_FILE.write_text(str(os.getpid()))
    except OSError:
        pass
    return False


class AppMenuWindow(Gtk.Window):
    def __init__(self):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.set_title("Menú de Aplicaciones MyKOS SOS")
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_resizable(False)
        self.set_accept_focus(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)

        screen = self.get_screen()
        visual = screen.get_rgba_visual()
        if visual and screen.is_composited():
            self.set_visual(visual)
        self.set_app_paintable(True)

        self.cfg = load_config()
        self.accent = self.cfg.get("accent_color", "#15a6f0")
        self.apps = discover_desktop_apps()
        self.apps_by_id = {a["id"]: a for a in self.apps}

        pinned = [p for p in self.cfg.get("pinned_apps", []) if p in self.apps_by_id]
        if not pinned:
            for candidate in DEFAULT_PINNED_NAMES:
                if candidate in self.apps_by_id and candidate not in pinned:
                    pinned.append(candidate)
            if len(pinned) < 12:
                for a in self.apps:
                    if a["id"] not in pinned:
                        pinned.append(a["id"])
                    if len(pinned) >= 12:
                        break
            save_config_updates({"pinned_apps": pinned})
        self.pinned_ids = pinned
        self.recent_ids = [r for r in self.cfg.get("recent_apps", []) if r in self.apps_by_id][:6]
        self.active_category = "all"
        self._view_before_search = "home"

        self._apply_css()
        self._build_ui()

        self._opened_at = time.monotonic()
        self._had_focus = False
        self.connect("key-press-event", self._on_key_press)
        self.connect("focus-in-event", self._on_focus_in)
        self.connect("focus-out-event", self._on_focus_out)
        self.connect("realize", self._on_realize)
        self.connect("destroy", self._on_destroy)

    def _apply_css(self):
        css = f"""
        window {{ background-color: transparent; }}
        .sos-appmenu-card {{
            background-color: rgba(15, 22, 33, 0.97);
            color: #f1f5f9;
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-radius: 18px;
            padding: 18px 18px 14px 18px;
        }}
        .sos-top-bar {{
            margin-bottom: 2px;
        }}
        .sos-brand-pill {{
            background: linear-gradient(135deg, {self.accent}, rgba(21, 166, 240, 0.45));
            color: #ffffff;
            border-radius: 999px;
            padding: 4px 11px;
            font-size: 11px;
            font-weight: 800;
            letter-spacing: 0.6px;
        }}
        .sos-search-entry {{
            background-color: rgba(255, 255, 255, 0.08);
            color: #ffffff;
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-bottom: 2px solid {self.accent};
            border-radius: 999px;
            padding: 8px 14px;
            font-size: 13.5px;
        }}
        .sos-search-entry:focus {{
            border-color: {self.accent};
            background-color: rgba(255, 255, 255, 0.12);
        }}
        .sos-section-title {{
            font-size: 13px;
            font-weight: 700;
            color: #f8fafc;
        }}
        .sos-section-label {{
            font-size: 11px;
            font-weight: 700;
            letter-spacing: 0.7px;
            color: #94a3b8;
            margin-top: 2px;
            margin-bottom: 4px;
        }}
        .sos-nav-pill-btn {{
            background-color: rgba(255, 255, 255, 0.06);
            background-image: none;
            border: 1px solid rgba(255, 255, 255, 0.10);
            border-radius: 8px;
            padding: 4px 11px;
            color: #e2e8f0;
            font-size: 11.5px;
            font-weight: 600;
            box-shadow: none;
        }}
        .sos-nav-pill-btn:hover {{
            background-color: rgba(255, 255, 255, 0.12);
            border-color: {self.accent};
            color: #ffffff;
        }}
        .sos-pin-btn {{
            background-color: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 12px;
            padding: 10px 6px;
            color: #f1f5f9;
            box-shadow: none;
        }}
        .sos-pin-btn:hover {{
            background-color: rgba(255, 255, 255, 0.09);
            border-color: rgba(255, 255, 255, 0.14);
        }}
        .sos-pin-label {{ font-size: 11.5px; font-weight: 600; color: #f1f5f9; }}
        .sos-rec-btn {{
            background-color: rgba(255, 255, 255, 0.035);
            background-image: none;
            border: 1px solid rgba(255, 255, 255, 0.06);
            border-radius: 11px;
            padding: 8px 10px;
            color: #f1f5f9;
            box-shadow: none;
        }}
        .sos-rec-btn:hover {{
            background-color: rgba(255, 255, 255, 0.09);
            border-color: {self.accent};
        }}
        .sos-cat-panel {{
            background-color: rgba(255, 255, 255, 0.03);
            border: 1px solid rgba(255, 255, 255, 0.07);
            border-radius: 12px;
            padding: 6px;
        }}
        .sos-cat-btn {{
            background: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 9px;
            padding: 6px 10px;
            color: #cbd5e1;
            box-shadow: none;
        }}
        .sos-cat-btn:hover {{
            background-color: rgba(255, 255, 255, 0.07);
            color: #ffffff;
        }}
        .sos-cat-btn-active {{
            background-color: {self.accent};
            color: #ffffff;
            font-weight: 700;
        }}
        .sos-cat-btn-active label, .sos-cat-btn-active image {{ color: #ffffff; }}
        .sos-app-row-btn {{
            background: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 10px;
            padding: 6px 10px;
            color: #f1f5f9;
            box-shadow: none;
        }}
        .sos-app-row-btn:hover, .sos-app-row-btn:focus {{
            background-color: rgba(255, 255, 255, 0.08);
            border-color: {self.accent};
        }}
        .sos-app-title {{ font-size: 13px; font-weight: 700; color: #f8fafc; }}
        .sos-app-desc {{ font-size: 11px; color: #94a3b8; }}
        .sos-star-btn {{
            background: transparent;
            background-image: none;
            border: none;
            border-radius: 8px;
            padding: 4px 6px;
            color: #64748b;
            box-shadow: none;
        }}
        .sos-star-btn:hover {{ background-color: rgba(255, 255, 255, 0.08); color: #fbbf24; }}
        .sos-star-active {{ color: #fbbf24; }}
        .sos-footer-bar {{
            background-color: rgba(255, 255, 255, 0.04);
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 13px;
            padding: 8px 12px;
        }}
        .sos-user-avatar {{
            background-color: {self.accent};
            color: #ffffff;
            border-radius: 999px;
            min-width: 34px;
            min-height: 34px;
            font-weight: 800;
            font-size: 14px;
        }}
        .sos-user-title {{ font-size: 13px; font-weight: 700; color: #ffffff; }}
        .sos-user-sub {{ font-size: 11px; color: #94a3b8; }}
        .sos-place-icon-btn {{
            background-color: rgba(255, 255, 255, 0.05);
            background-image: none;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 9px;
            padding: 7px 9px;
            color: #e2e8f0;
            box-shadow: none;
        }}
        .sos-place-icon-btn:hover {{
            background-color: rgba(255, 255, 255, 0.12);
            border-color: {self.accent};
            color: #ffffff;
        }}
        .sos-power-trigger {{
            background-color: rgba(217, 56, 58, 0.20);
            background-image: none;
            border: 1px solid rgba(217, 56, 58, 0.45);
            border-radius: 9px;
            padding: 7px 11px;
            color: #fecaca;
            font-size: 12px;
            font-weight: 700;
            box-shadow: none;
        }}
        .sos-power-trigger:hover {{
            background-color: #d9383a;
            border-color: #ef4444;
            color: #ffffff;
        }}
        """.encode("utf-8")
        provider = Gtk.CssProvider()
        provider.load_from_data(css)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 10,
        )

    def _build_ui(self):
        pw = pwd.getpwuid(os.getuid())
        username = pw.pw_name
        full_name = (pw.pw_gecos.split(",")[0].strip() if pw.pw_gecos else "") or username.capitalize()
        hostname = socket.gethostname()

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.get_style_context().add_class("sos-appmenu-card")
        card.set_size_request(660, 590)
        self.add(card)

        # Barra superior estilo Win 11 con buscador ancho + insignia MyKOS
        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        top_bar.get_style_context().add_class("sos-top-bar")

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Buscar aplicaciones, herramientas o ajustes...")
        self.search_entry.get_style_context().add_class("sos-search-entry")
        self.search_entry.connect("search-changed", self._on_search_changed)
        self.search_entry.connect("activate", self._on_search_activate)
        top_bar.pack_start(self.search_entry, True, True, 0)

        brand_lbl = Gtk.Label(label="MyKOS SOS")
        brand_lbl.get_style_context().add_class("sos-brand-pill")
        brand_lbl.set_valign(Gtk.Align.CENTER)
        top_bar.pack_end(brand_lbl, False, False, 0)
        card.pack_start(top_bar, False, False, 0)

        # Stack principal: Inicio (Win 11) <-> Todas las aplicaciones (Categorías + Lista)
        self.main_stack = Gtk.Stack()
        self.main_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.main_stack.set_transition_duration(150)
        card.pack_start(self.main_stack, True, True, 0)

        # --- Vista 1: Inicio (Estilo Windows + MyKOS) ---
        home_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)

        pin_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pin_title = Gtk.Label(label="Anclado")
        pin_title.set_xalign(0)
        pin_title.get_style_context().add_class("sos-section-title")
        pin_hdr.pack_start(pin_title, True, True, 0)

        btn_all_apps = Gtk.Button(label="Todas las aplicaciones  ›")
        btn_all_apps.set_can_focus(False)
        btn_all_apps.get_style_context().add_class("sos-nav-pill-btn")
        btn_all_apps.connect("clicked", lambda *_: self._switch_view("all"))
        pin_hdr.pack_end(btn_all_apps, False, False, 0)
        home_box.pack_start(pin_hdr, False, False, 0)

        self.pinned_grid = Gtk.Grid()
        self.pinned_grid.set_column_spacing(8)
        self.pinned_grid.set_row_spacing(8)
        self.pinned_grid.set_column_homogeneous(True)
        home_box.pack_start(self.pinned_grid, False, False, 0)

        rec_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        rec_hdr.set_margin_top(4)
        rec_title = Gtk.Label(label="Recientes y accesos MyKOS")
        rec_title.set_xalign(0)
        rec_title.get_style_context().add_class("sos-section-title")
        rec_hdr.pack_start(rec_title, True, True, 0)
        home_box.pack_start(rec_hdr, False, False, 0)

        self.recent_grid = Gtk.Grid()
        self.recent_grid.set_column_spacing(10)
        self.recent_grid.set_row_spacing(8)
        self.recent_grid.set_column_homogeneous(True)
        home_box.pack_start(self.recent_grid, True, True, 0)

        self.main_stack.add_named(home_box, "home")

        # --- Vista 2: Todas las aplicaciones / Categorías / Búsqueda ---
        all_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)

        all_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_back_home = Gtk.Button(label="‹  Volver a Inicio")
        btn_back_home.set_can_focus(False)
        btn_back_home.get_style_context().add_class("sos-nav-pill-btn")
        btn_back_home.connect("clicked", self._on_back_home_clicked)
        all_hdr.pack_start(btn_back_home, False, False, 0)

        self.list_header_lbl = Gtk.Label(label="TODAS LAS APLICACIONES")
        self.list_header_lbl.set_xalign(1)
        self.list_header_lbl.get_style_context().add_class("sos-section-label")
        all_hdr.pack_end(self.list_header_lbl, True, True, 0)
        all_box.pack_start(all_hdr, False, False, 0)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        all_box.pack_start(body, True, True, 0)

        cat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        cat_box.get_style_context().add_class("sos-cat-panel")
        cat_box.set_size_request(175, -1)
        self.cat_buttons = {}

        cat_glyphs = {
            "all": "⊞", "favorites": "★", "Internet": "⊕", "Multimedia": "▶",
            "Graphics": "◐", "Office": "✎", "Development": "⌘",
            "System": "⚙", "Utilities": "⚒", "Accessories": "▤",
        }
        for cat_id, cat_label, cat_icon, _tags in CATEGORY_MAP:
            if cat_id not in ("all", "favorites") and not any(cat_id in a["categories"] for a in self.apps):
                continue
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.get_style_context().add_class("sos-cat-btn")
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            img = safe_menu_icon(cat_icon, 16, cat_glyphs.get(cat_id, "•"))
            lbl = Gtk.Label(label=cat_label)
            lbl.set_xalign(0)
            hb.pack_start(img, False, False, 0)
            hb.pack_start(lbl, True, True, 0)
            btn.add(hb)
            btn.connect("clicked", lambda _b, cid=cat_id: self._select_category(cid))
            cat_box.pack_start(btn, False, False, 0)
            self.cat_buttons[cat_id] = btn

        body.pack_start(cat_box, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        self.apps_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        scroll.add(self.apps_vbox)
        body.pack_start(scroll, True, True, 0)

        self.main_stack.add_named(all_box, "all")

        # --- Footer estilo Windows 11 (Usuario a la izquierda + Accesos y Energía a la derecha) ---
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.get_style_context().add_class("sos-footer-bar")

        avatar = Gtk.Label(label=full_name[:1].upper())
        avatar.get_style_context().add_class("sos-user-avatar")
        avatar.set_halign(Gtk.Align.CENTER)
        avatar.set_valign(Gtk.Align.CENTER)
        footer.pack_start(avatar, False, False, 0)

        u_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        u_vbox.set_valign(Gtk.Align.CENTER)
        u_title = Gtk.Label(label=full_name)
        u_title.set_xalign(0)
        u_title.get_style_context().add_class("sos-user-title")
        u_sub = Gtk.Label(label=f"{username}@{hostname}")
        u_sub.set_xalign(0)
        u_sub.get_style_context().add_class("sos-user-sub")
        u_vbox.pack_start(u_title, False, False, 0)
        u_vbox.pack_start(u_sub, False, False, 0)
        footer.pack_start(u_vbox, False, False, 0)

        right_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        right_actions.set_valign(Gtk.Align.CENTER)

        places = [
            ("Carpeta personal", "user-home-symbolic", "⌂", lambda *_: self._open_path(str(Path.home()))),
            ("Descargas", "folder-download-symbolic", "↓", lambda *_: self._open_path(str(Path.home() / "Descargas") if (Path.home() / "Descargas").exists() else str(Path.home()))),
            ("Terminal", "utilities-terminal-symbolic", "⌘", lambda *_: self._launch_terminal()),
            ("Configuración SOS", "preferences-system-symbolic", "⚙", lambda *_: self._launch_settings()),
        ]
        for p_label, p_icon, p_glyph, p_cb in places:
            p_btn = Gtk.Button()
            p_btn.set_can_focus(False)
            p_btn.set_tooltip_text(p_label)
            p_btn.get_style_context().add_class("sos-place-icon-btn")
            p_btn.add(safe_menu_icon(p_icon, 16, p_glyph))
            p_btn.connect("clicked", p_cb)
            right_actions.pack_start(p_btn, False, False, 0)

        pwr_btn = Gtk.Button()
        pwr_btn.set_can_focus(False)
        pwr_btn.set_tooltip_text("Menú de energía y sesión")
        pwr_btn.get_style_context().add_class("sos-power-trigger")
        pwb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        pwb.pack_start(safe_menu_icon("system-shutdown-symbolic", 16, "⚡"), False, False, 0)
        pwb.pack_start(Gtk.Label(label="Energía"), False, False, 0)
        pwr_btn.add(pwb)
        pwr_btn.connect("clicked", lambda *_: self._launch_power_menu())
        right_actions.pack_start(pwr_btn, False, False, 0)

        footer.pack_end(right_actions, False, False, 0)
        card.pack_start(footer, False, False, 0)

        self._rebuild_pinned_grid()
        self._rebuild_recent_grid()
        self._select_category("all")
        self.main_stack.set_visible_child_name("home")
        self.search_entry.grab_focus()

    def _switch_view(self, view_name):
        self._view_before_search = view_name
        self.main_stack.set_visible_child_name(view_name)

    def _on_back_home_clicked(self, _btn):
        if self.search_entry.get_text().strip():
            self.search_entry.set_text("")
        self._switch_view("home")

    def _rebuild_pinned_grid(self):
        for child in self.pinned_grid.get_children():
            self.pinned_grid.remove(child)

        pinned_apps = [self.apps_by_id[pid] for pid in self.pinned_ids if pid in self.apps_by_id][:12]
        if not pinned_apps:
            empty = Gtk.Label(label="Sin apps ancladas. Pulsa «Todas las aplicaciones» y marca ★ para anclar.")
            empty.get_style_context().add_class("sos-app-desc")
            self.pinned_grid.attach(empty, 0, 0, 6, 1)
            self.pinned_grid.show_all()
            return

        for idx, app in enumerate(pinned_apps):
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.get_style_context().add_class("sos-pin-btn")
            btn.set_tooltip_text(f"{app['name']} — {app['comment']}\n(Clic derecho para desanclar)")
            vb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            vb.set_halign(Gtk.Align.CENTER)
            img = load_app_icon(app["icon"], 36)
            lbl = Gtk.Label(label=app["name"])
            lbl.get_style_context().add_class("sos-pin-label")
            lbl.set_max_width_chars(11)
            lbl.set_ellipsize(Pango.EllipsizeMode.END)
            vb.pack_start(img, False, False, 0)
            vb.pack_start(lbl, False, False, 0)
            btn.add(vb)
            btn.connect("clicked", lambda _b, a=app: self._launch_app(a))
            btn.connect("button-press-event", self._on_pinned_button_press, app["id"])
            self.pinned_grid.attach(btn, idx % 6, idx // 6, 1, 1)
        self.pinned_grid.show_all()

    def _on_pinned_button_press(self, _widget, event, app_id):
        if event.button == 3:
            self._toggle_pin(app_id)
            return True
        return False

    def _rebuild_recent_grid(self):
        for child in self.recent_grid.get_children():
            self.recent_grid.remove(child)

        rec_apps = [self.apps_by_id[rid] for rid in self.recent_ids if rid in self.apps_by_id]
        seen = {a["id"] for a in rec_apps}
        for candidate in DEFAULT_PINNED_NAMES:
            if len(rec_apps) >= 6:
                break
            if candidate in self.apps_by_id and candidate not in seen:
                rec_apps.append(self.apps_by_id[candidate])
                seen.add(candidate)
        for app in self.apps:
            if len(rec_apps) >= 6:
                break
            if app["id"] not in seen:
                rec_apps.append(app)
                seen.add(app["id"])

        for idx, app in enumerate(rec_apps[:6]):
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.get_style_context().add_class("sos-rec-btn")
            btn.set_tooltip_text(app["comment"])
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            img = load_app_icon(app["icon"], 28)
            hb.pack_start(img, False, False, 0)

            tvb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            tvb.set_valign(Gtk.Align.CENTER)
            t_lbl = Gtk.Label(label=app["name"])
            t_lbl.set_xalign(0)
            t_lbl.set_max_width_chars(24)
            t_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            t_lbl.get_style_context().add_class("sos-app-title")
            d_lbl = Gtk.Label(label=app["comment"])
            d_lbl.set_xalign(0)
            d_lbl.set_max_width_chars(28)
            d_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            d_lbl.get_style_context().add_class("sos-app-desc")
            tvb.pack_start(t_lbl, False, False, 0)
            tvb.pack_start(d_lbl, False, False, 0)
            hb.pack_start(tvb, True, True, 0)

            btn.add(hb)
            btn.connect("clicked", lambda _b, a=app: self._launch_app(a))
            self.recent_grid.attach(btn, idx % 2, idx // 2, 1, 1)
        self.recent_grid.show_all()

    def _select_category(self, cat_id):
        self.active_category = cat_id
        for cid, btn in self.cat_buttons.items():
            ctx = btn.get_style_context()
            if cid == cat_id:
                ctx.add_class("sos-cat-btn-active")
            else:
                ctx.remove_class("sos-cat-btn-active")
        self._refresh_apps_list()

    def _refresh_apps_list(self):
        for child in self.apps_vbox.get_children():
            self.apps_vbox.remove(child)

        q = self.search_entry.get_text().strip().lower()
        if q:
            self.list_header_lbl.set_text(f"RESULTADOS: {q.upper()}")
            filtered = [a for a in self.apps if q in a["search"]]
        else:
            if self.active_category == "all":
                self.list_header_lbl.set_text("TODAS LAS APLICACIONES")
                filtered = list(self.apps)
            elif self.active_category == "favorites":
                self.list_header_lbl.set_text("FAVORITOS ANCLADOS")
                filtered = [self.apps_by_id[pid] for pid in self.pinned_ids if pid in self.apps_by_id]
            else:
                cat_title = next((lbl for cid, lbl, _ic, _t in CATEGORY_MAP if cid == self.active_category), self.active_category)
                self.list_header_lbl.set_text(cat_title.upper())
                filtered = [a for a in self.apps if self.active_category in a["categories"]]

        self._current_filtered = filtered

        if not filtered:
            empty = Gtk.Label(label="No se encontraron aplicaciones coincidentes.")
            empty.get_style_context().add_class("sos-app-desc")
            empty.set_margin_top(24)
            self.apps_vbox.pack_start(empty, False, False, 0)
            self.apps_vbox.show_all()
            return

        for app in filtered:
            row_hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

            launch_btn = Gtk.Button()
            launch_btn.get_style_context().add_class("sos-app-row-btn")
            ihb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            img = load_app_icon(app["icon"], 32)
            ihb.pack_start(img, False, False, 0)

            tvb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            tvb.set_valign(Gtk.Align.CENTER)
            t_lbl = Gtk.Label(label=app["name"])
            t_lbl.set_xalign(0)
            t_lbl.get_style_context().add_class("sos-app-title")
            d_lbl = Gtk.Label(label=app["comment"])
            d_lbl.set_xalign(0)
            d_lbl.set_max_width_chars(46)
            d_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            d_lbl.get_style_context().add_class("sos-app-desc")
            tvb.pack_start(t_lbl, False, False, 0)
            tvb.pack_start(d_lbl, False, False, 0)
            ihb.pack_start(tvb, True, True, 0)

            launch_btn.add(ihb)
            launch_btn.connect("clicked", lambda _b, a=app: self._launch_app(a))
            row_hb.pack_start(launch_btn, True, True, 0)

            is_pinned = app["id"] in self.pinned_ids
            star_btn = Gtk.Button(label="★" if is_pinned else "☆")
            star_btn.set_can_focus(False)
            star_btn.set_tooltip_text("Quitar de anclados" if is_pinned else "Anclar a accesos rápidos")
            star_ctx = star_btn.get_style_context()
            star_ctx.add_class("sos-star-btn")
            if is_pinned:
                star_ctx.add_class("sos-star-active")
            star_btn.connect("clicked", lambda _b, aid=app["id"]: self._toggle_pin(aid))
            row_hb.pack_end(star_btn, False, False, 0)

            self.apps_vbox.pack_start(row_hb, False, False, 0)

        self.apps_vbox.show_all()

    def _toggle_pin(self, app_id):
        if app_id in self.pinned_ids:
            self.pinned_ids.remove(app_id)
        else:
            self.pinned_ids.append(app_id)
        save_config_updates({"pinned_apps": self.pinned_ids})
        self._rebuild_pinned_grid()
        self._refresh_apps_list()

    def _on_search_changed(self, _entry):
        q = self.search_entry.get_text().strip()
        if q:
            self.main_stack.set_visible_child_name("all")
        else:
            self.main_stack.set_visible_child_name(self._view_before_search)
        self._refresh_apps_list()

    def _on_search_activate(self, _entry):
        if getattr(self, "_current_filtered", None):
            self._launch_app(self._current_filtered[0])

    def _launch_app(self, app):
        app_id = app.get("id")
        if app_id:
            recent = [app_id] + [r for r in self.recent_ids if r != app_id]
            self.recent_ids = recent[:6]
            save_config_updates({"recent_apps": self.recent_ids})
        cmd_str = app["exec"]
        try:
            argv = shlex.split(cmd_str)
            if not argv:
                self._close()
                return
            if app.get("terminal"):
                for term in ("xfce4-terminal", "xterm", "lxterminal"):
                    if shutil.which(term):
                        argv = [term, "-e", *argv] if term != "xfce4-terminal" else [term, "-x", *argv]
                        break
            subprocess.Popen(
                argv,
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except Exception:
            pass
        self._close()

    def _open_path(self, path_str):
        for opener in ("thunar", "xdg-open", "exo-open"):
            if shutil.which(opener):
                try:
                    subprocess.Popen([opener, path_str], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    break
                except Exception:
                    continue
        self._close()

    def _launch_terminal(self):
        for argv in (["xfce4-terminal"], ["exo-open", "--launch", "TerminalEmulator"], ["xterm"]):
            if shutil.which(argv[0]):
                try:
                    subprocess.Popen(argv, shell=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    break
                except Exception:
                    continue
        self._close()

    def _launch_settings(self):
        candidates = [
            ["/usr/local/bin/sos-settings"],
            ["python3", str(Path(__file__).resolve().parent / "sos-settings.py")],
        ]
        for cmd in candidates:
            if Path(cmd[-1]).exists() or shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    break
                except Exception:
                    continue
        self._close()

    def _launch_power_menu(self):
        candidates = [
            ["/usr/local/bin/sos-power-menu"],
            ["python3", str(Path(__file__).resolve().parent / "sos-power-menu.py")],
        ]
        for cmd in candidates:
            if Path(cmd[-1]).exists() or shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    break
                except Exception:
                    continue
        self._close()

    def _on_realize(self, *_args):
        GLib.idle_add(self._position_near_panel)

    def _position_near_panel(self):
        display = Gdk.Display.get_default()
        screen = self.get_screen()
        sw = screen.get_width()
        sh = screen.get_height()
        mx, my, mw, mh = 0, 0, sw, sh

        try:
            seat = display.get_default_seat() if display else None
            pointer = seat.get_pointer() if seat else None
            if pointer:
                _, px, py = pointer.get_position()
                mon = display.get_monitor_at_point(px, py)
                if mon:
                    geom = mon.get_geometry()
                    mx, my, mw, mh = geom.x, geom.y, geom.width, geom.height
        except Exception:
            pass

        alloc = self.get_allocation()
        ww = max(alloc.width, 660)
        wh = max(alloc.height, 590)
        panel_pos = get_panel_position()
        panel_sz = get_panel_size()
        margin = 10

        x = mx + margin
        if panel_pos == "top":
            y = my + panel_sz + margin
        else:
            y = my + mh - wh - panel_sz - margin
        self.move(max(mx + 6, x), max(my + 6, y))
        self.present()
        return False

    def _on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self._close()
            return True
        return False

    def _on_focus_in(self, *_args):
        self._had_focus = True
        return False

    def _on_focus_out(self, *_args):
        if time.monotonic() - self._opened_at < 0.8 or not self._had_focus:
            return False
        GLib.timeout_add(180, self._check_focus_close)
        return False

    def _check_focus_close(self):
        if time.monotonic() - self._opened_at < 0.8 or not self._had_focus:
            return False
        if not self.is_active():
            self._close()
        return False

    def _close(self):
        self.destroy()

    def _on_destroy(self, *_args):
        try:
            if PID_FILE.exists() and PID_FILE.read_text().strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
        Gtk.main_quit()


def main():
    if toggle_existing_instance():
        return 0
    win = AppMenuWindow()
    win.show_all()
    win.present()
    Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
