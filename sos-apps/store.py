#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Tienda de Software Moderna (store.py)
Gestor visual en Python + GTK3 para explorar, instalar, abrir y actualizar apps Flatpak / Flathub.
"""

import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import threading
import zipfile
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango


CONFIG_FILE = Path.home() / ".config" / "mykos-sos" / "panel.json"

CATEGORIES = [
    ("explore", "Explorar", "starred-symbolic"),
    ("Internet", "Internet", "applications-internet-symbolic"),
    ("Multimedia", "Multimedia", "applications-multimedia-symbolic"),
    ("Graphics", "Gráficos", "applications-graphics-symbolic"),
    ("Office", "Oficina", "applications-office-symbolic"),
    ("Development", "Desarrollo", "applications-development-symbolic"),
    ("Games", "Juegos", "applications-games-symbolic"),
    ("Utilities", "Utilidades", "applications-utilities-symbolic"),
    ("installed", "Instaladas", "emblem-default-symbolic"),
]

# Catálogo curado de Flathub (nombre, app_id, categoría, icono, descripción)
CATALOG = [
    ("Mozilla Firefox", "org.mozilla.firefox", "Internet", "firefox", "Navegador web rápido, abierto y centrado en la privacidad."),
    ("Brave Browser", "com.brave.Browser", "Internet", "web-browser", "Navegador basado en Chromium con bloqueo de anuncios integrado."),
    ("Thunderbird", "org.mozilla.Thunderbird", "Internet", "thunderbird", "Cliente de correo electrónico, calendario y contactos."),
    ("Telegram Desktop", "org.telegram.desktop", "Internet", "telegram", "Mensajería instantánea rápida y sincronizada en la nube."),
    ("Discord", "com.discordapp.Discord", "Internet", "applications-internet", "Chat de voz, vídeo y comunidades en tiempo real."),
    ("qBittorrent", "org.qbittorrent.qBittorrent", "Internet", "transmission", "Cliente BitTorrent ligero y sin publicidad."),

    ("VLC Media Player", "org.videolan.VLC", "Multimedia", "vlc", "Reproductor multimedia universal compatible con casi todo."),
    ("OBS Studio", "com.obsproject.Studio", "Multimedia", "camera-video", "Grabación de pantalla y retransmisión en directo profesional."),
    ("Audacity", "org.audacityteam.Audacity", "Multimedia", "audio-x-generic", "Editor y grabador multipista de audio."),
    ("Kdenlive", "org.kde.kdenlive", "Multimedia", "applications-multimedia", "Editor de vídeo no lineal potente y completo."),
    ("Spotify", "com.spotify.Client", "Multimedia", "multimedia-player", "Música y podcasts en streaming desde el escritorio."),
    ("HandBrake", "fr.handbrake.ghb", "Multimedia", "video-x-generic", "Conversor y compresor de vídeo de código abierto."),

    ("GIMP", "org.gimp.GIMP", "Graphics", "gimp", "Editor de imágenes y retoque fotográfico avanzado."),
    ("Inkscape", "org.inkscape.Inkscape", "Graphics", "inkscape", "Diseño de gráficos vectoriales SVG profesional."),
    ("Krita", "org.kde.krita", "Graphics", "applications-graphics", "Pintura digital e ilustración profesional."),
    ("Blender", "org.blender.Blender", "Graphics", "blender", "Suite completa de modelado 3D, animación y renderizado."),
    ("Darktable", "org.darktable.Darktable", "Graphics", "camera-photo", "Revelado fotográfico RAW y flujo de trabajo para fotógrafos."),

    ("LibreOffice", "org.libreoffice.LibreOffice", "Office", "libreoffice-writer", "Suite ofimática completa: texto, cálculo y presentaciones."),
    ("Obsidian", "md.obsidian.Obsidian", "Office", "accessories-text-editor", "Base de conocimiento personal en Markdown con grafo."),
    ("ONLYOFFICE", "org.onlyoffice.desktopeditors", "Office", "x-office-document", "Suite ofimática con alta compatibilidad con formatos DOCX/XLSX."),
    ("Okular", "org.kde.okular", "Office", "x-office-document", "Visor universal de PDF, cómics y documentos."),

    ("Visual Studio Code", "com.visualstudio.code", "Development", "accessories-text-editor", "Editor de código extensible de Microsoft."),
    ("DBeaver Community", "io.dbeaver.DBeaverCommunity", "Development", "applications-development", "Gestor universal de bases de datos SQL."),
    ("FileZilla", "org.filezillaproject.Filezilla", "Development", "folder-remote", "Cliente FTP, FTPS y SFTP rápido y fiable."),
    ("Postman", "com.getpostman.Postman", "Development", "applications-development", "Plataforma para probar y documentar APIs REST."),

    ("Steam", "com.valvesoftware.Steam", "Games", "applications-games", "Plataforma principal de juegos para PC y Proton."),
    ("Heroic Games Launcher", "com.heroicgameslauncher.hgl", "Games", "applications-games", "Lanzador abierto para Epic Games, GOG y Amazon Games."),
    ("Lutris", "net.lutris.Lutris", "Games", "applications-games", "Gestor unificado de juegos en Linux."),
    ("RetroArch", "org.libretro.RetroArch", "Games", "applications-games", "Interfaz unificada para emuladores clásicos."),

    ("Flatseal", "com.github.tchx84.Flatseal", "Utilities", "preferences-system", "Gestiona de forma visual los permisos de tus apps Flatpak."),
    ("Bottles", "com.usebottles.bottles", "Utilities", "applications-utilities", "Ejecuta programas y juegos de Windows en entornos aislados."),
    ("PeaZip", "io.github.peazip.PeaZip", "Utilities", "package-x-generic", "Gestor y compresor de archivos ZIP, 7z, RAR y TAR."),
    ("Mission Center", "io.missioncenter.MissionCenter", "Utilities", "utilities-system-monitor", "Monitor moderno de CPU, RAM, disco, red y GPU."),
]

FEATURED_IDS = {
    "org.mozilla.firefox",
    "org.libreoffice.LibreOffice",
    "org.videolan.VLC",
    "org.gimp.GIMP",
    "md.obsidian.Obsidian",
    "org.telegram.desktop",
    "com.obsproject.Studio",
    "com.github.tchx84.Flatseal",
}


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


def safe_icon_widget(icon_name, size=16, fallback_glyph="•"):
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
    lbl = Gtk.Label(label=fallback_glyph)
    return lbl


def resolve_app_icon(icon_name, category="Utilities", size=40):
    theme = Gtk.IconTheme.get_default()
    cat_fallbacks = {
        "Internet": "applications-internet",
        "Multimedia": "applications-multimedia",
        "Graphics": "applications-graphics",
        "Office": "applications-office",
        "Development": "applications-development",
        "Games": "applications-games",
        "Utilities": "applications-utilities",
    }
    candidates = [icon_name, cat_fallbacks.get(category, "applications-other"), "package-x-generic", "application-x-executable"]
    if theme:
        for name in candidates:
            if not name:
                continue
            try:
                pb = theme.load_icon(name, size, 0)
                if pb:
                    return Gtk.Image.new_from_pixbuf(pb)
            except Exception:
                pass
    pix = Path("/usr/share/pixmaps/sos-store.png")
    if pix.exists():
        try:
            from gi.repository import GdkPixbuf
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(pix), size, size, True)
            return Gtk.Image.new_from_pixbuf(pb)
        except Exception:
            pass
    lbl = Gtk.Label(label="◈")
    return lbl


class StoreApp(Gtk.Window):
    def __init__(self):
        super().__init__(title="Tienda MyKOS SOS")
        screen = Gdk.Screen.get_default()
        sw = screen.get_width() if screen else 1024
        sh = screen.get_height() if screen else 768
        self.set_default_size(min(960, max(640, sw - 24)), min(640, max(480, sh - 60)))
        self.set_position(Gtk.WindowPosition.CENTER)
        if Path("/usr/share/pixmaps/sos-store.png").exists():
            try:
                self.set_icon_from_file("/usr/share/pixmaps/sos-store.png")
            except Exception:
                pass
        self.accent = load_accent_color()

        self._busy = False
        self._pulse_id = None
        self._active_nav = "explore"
        self._search_results = None
        self._installed_map = {}  # app_id -> {"name", "version", "origin"}
        self._flathub_scope = None  # "system", "user", or None

        self._apply_css()
        self._build_ui()

        self.refresh_remotes_and_installed()

    def _apply_css(self):
        css = f"""
        window {{
            background-color: #0e141c;
            color: #e6edf3;
        }}
        .sos-header {{
            background-color: #141d29;
            border-bottom: 1px solid rgba(255, 255, 255, 0.08);
            padding: 12px 18px;
        }}
        .sos-title {{
            font-size: 16px;
            font-weight: 800;
            color: #ffffff;
        }}
        .sos-sub {{
            font-size: 11.5px;
            color: #94a3b8;
        }}
        .sos-search {{
            background-color: rgba(255, 255, 255, 0.07);
            color: #ffffff;
            border: 1px solid rgba(255, 255, 255, 0.14);
            border-radius: 999px;
            padding: 7px 14px;
            font-size: 13px;
        }}
        .sos-search:focus {{
            border-color: {self.accent};
            background-color: rgba(255, 255, 255, 0.11);
        }}
        .sos-sidebar {{
            background-color: #121a24;
            border-right: 1px solid rgba(255, 255, 255, 0.07);
            padding: 12px 10px;
        }}
        .sos-nav-btn {{
            background: transparent;
            background-image: none;
            border: 1px solid transparent;
            border-radius: 10px;
            padding: 8px 12px;
            color: #cbd5e1;
            font-size: 13px;
            font-weight: 600;
            box-shadow: none;
        }}
        .sos-nav-btn:hover {{
            background-color: rgba(255, 255, 255, 0.07);
            color: #ffffff;
        }}
        .sos-nav-active {{
            background-color: {self.accent};
            color: #ffffff;
            font-weight: 700;
        }}
        .sos-nav-active label, .sos-nav-active image {{
            color: #ffffff;
        }}
        .sos-hero {{
            background: linear-gradient(135deg, rgba(21, 166, 240, 0.24), rgba(15, 23, 42, 0.85));
            border: 1px solid rgba(255, 255, 255, 0.10);
            border-radius: 16px;
            padding: 18px 20px;
        }}
        .sos-hero-title {{
            font-size: 18px;
            font-weight: 800;
            color: #ffffff;
        }}
        .sos-hero-sub {{
            font-size: 12.5px;
            color: #cbd5e1;
        }}
        .sos-section-hdr {{
            font-size: 14px;
            font-weight: 700;
            color: #f8fafc;
        }}
        .sos-card {{
            background-color: #151f2c;
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 14px;
            padding: 14px;
        }}
        .sos-card:hover {{
            border-color: {self.accent};
            background-color: #192534;
        }}
        .sos-app-name {{
            font-size: 14px;
            font-weight: 700;
            color: #ffffff;
        }}
        .sos-app-id {{
            font-size: 10.5px;
            color: #64748b;
            font-family: monospace;
        }}
        .sos-app-desc {{
            font-size: 12px;
            color: #94a3b8;
        }}
        .sos-badge-installed {{
            background-color: rgba(34, 197, 94, 0.16);
            color: #4ade80;
            border: 1px solid rgba(34, 197, 94, 0.35);
            border-radius: 999px;
            padding: 2px 9px;
            font-size: 10.5px;
            font-weight: 700;
        }}
        .sos-badge-flathub-ok {{
            background-color: rgba(34, 197, 94, 0.15);
            color: #4ade80;
            border: 1px solid rgba(34, 197, 94, 0.35);
            border-radius: 999px;
            padding: 4px 10px;
            font-size: 11px;
            font-weight: 700;
        }}
        button.sos-btn {{
            background-color: rgba(255, 255, 255, 0.06);
            background-image: none;
            color: #e2e8f0;
            border: 1px solid rgba(255, 255, 255, 0.12);
            border-radius: 9px;
            padding: 6px 12px;
            font-size: 12px;
            font-weight: 600;
            box-shadow: none;
        }}
        button.sos-btn:hover {{
            background-color: rgba(255, 255, 255, 0.12);
            color: #ffffff;
        }}
        button.sos-primary {{
            background-color: {self.accent};
            background-image: none;
            border: 1px solid {self.accent};
            border-radius: 9px;
            padding: 6px 14px;
            color: #ffffff;
            font-size: 12px;
            font-weight: 700;
            box-shadow: none;
        }}
        button.sos-primary:hover {{
            opacity: 0.92;
        }}
        button.sos-danger {{
            background-color: rgba(217, 56, 58, 0.20);
            background-image: none;
            border: 1px solid rgba(217, 56, 58, 0.45);
            border-radius: 9px;
            padding: 6px 12px;
            color: #fecaca;
            font-size: 12px;
            font-weight: 700;
            box-shadow: none;
        }}
        button.sos-danger:hover {{
            background-color: #d9383a;
            color: #ffffff;
        }}
        .sos-footer {{
            background-color: #121a24;
            border-top: 1px solid rgba(255, 255, 255, 0.08);
            padding: 8px 14px;
        }}
        .sos-log-tv, .sos-log-tv text {{
            background-color: #0b1016;
            color: #cbd5e1;
            font-family: monospace;
            font-size: 11.5px;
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

        # --- Header ---
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header.get_style_context().add_class("sos-header")

        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        lbl_t = Gtk.Label(label="Tienda MyKOS SOS")
        lbl_t.set_xalign(0)
        lbl_t.get_style_context().add_class("sos-title")
        lbl_s = Gtk.Label(label="Software ligero vía Flatpak / Flathub")
        lbl_s.set_xalign(0)
        lbl_s.get_style_context().add_class("sos-sub")
        tbox.pack_start(lbl_t, False, False, 0)
        tbox.pack_start(lbl_s, False, False, 0)
        header.pack_start(tbox, False, False, 0)

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Buscar en Flathub...")
        self.search_entry.get_style_context().add_class("sos-search")
        self.search_entry.set_size_request(190, -1)
        self.search_entry.connect("activate", self.on_search)
        self.search_entry.connect("search-changed", self.on_search_cleared)
        header.pack_start(self.search_entry, True, True, 6)

        self.flathub_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.flathub_badge = Gtk.Label(label="Flathub")
        self.flathub_badge.get_style_context().add_class("sos-badge-flathub-ok")
        self.btn_flathub = Gtk.Button(label="Activar Flathub")
        self.btn_flathub.get_style_context().add_class("sos-btn")
        self.btn_flathub.connect("clicked", self.on_enable_flathub)
        self.flathub_box.pack_start(self.flathub_badge, False, False, 0)
        self.flathub_box.pack_start(self.btn_flathub, False, False, 0)
        header.pack_end(self.flathub_box, False, False, 0)

        self.btn_update = Gtk.Button(label="Actualizar")
        self.btn_update.set_tooltip_text("Actualizar todas las aplicaciones Flatpak")
        self.btn_update.get_style_context().add_class("sos-btn")
        self.btn_update.connect("clicked", self.on_update_all)
        header.pack_end(self.btn_update, False, False, 0)

        self.btn_local = Gtk.Button(label="Archivo local")
        self.btn_local.set_tooltip_text("Abrir archivo local (.tar.gz / .AppImage / .flatpak)")
        self.btn_local.get_style_context().add_class("sos-btn")
        self.btn_local.connect("clicked", self.on_open_local_file)
        header.pack_end(self.btn_local, False, False, 0)

        root.pack_start(header, False, False, 0)

        # --- Body: Sidebar + Content ---
        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        root.pack_start(body, True, True, 0)

        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        sidebar.get_style_context().add_class("sos-sidebar")
        sidebar.set_size_request(170, -1)
        self.nav_buttons = {}

        cat_glyphs = {
            "explore": "★", "Internet": "⊕", "Multimedia": "▶", "Graphics": "◐",
            "Office": "✎", "Development": "⌘", "Games": "❖", "Utilities": "⚒", "installed": "✓",
        }
        for nid, nlabel, nicon in CATEGORIES:
            btn = Gtk.Button()
            btn.set_can_focus(False)
            btn.get_style_context().add_class("sos-nav-btn")
            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            hb.pack_start(safe_icon_widget(nicon, 16, cat_glyphs.get(nid, "•")), False, False, 0)
            lbl = Gtk.Label(label=nlabel)
            lbl.set_xalign(0)
            hb.pack_start(lbl, True, True, 0)
            btn.add(hb)
            btn.connect("clicked", lambda _b, cat=nid: self.select_nav(cat))
            sidebar.pack_start(btn, False, False, 0)
            self.nav_buttons[nid] = btn

        body.pack_start(sidebar, False, False, 0)

        # Content Scroll
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.content_vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.content_vbox.set_border_width(18)
        scroll.add(self.content_vbox)
        body.pack_start(scroll, True, True, 0)

        # --- Collapsible Log Drawer ---
        self.log_revealer = Gtk.Revealer()
        self.log_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        log_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        log_wrap.set_border_width(8)
        sc_log = Gtk.ScrolledWindow()
        sc_log.set_size_request(-1, 130)
        sc_log.set_shadow_type(Gtk.ShadowType.IN)
        self.log_tv = Gtk.TextView()
        self.log_tv.set_editable(False)
        self.log_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_tv.get_style_context().add_class("sos-log-tv")
        self.log_buf = self.log_tv.get_buffer()
        sc_log.add(self.log_tv)
        log_wrap.pack_start(sc_log, True, True, 0)
        self.log_revealer.add(log_wrap)
        root.pack_start(self.log_revealer, False, False, 0)

        # --- Footer Status Bar ---
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        footer.get_style_context().add_class("sos-footer")

        self.status_lbl = Gtk.Label(label="Listo")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-sub")
        footer.pack_start(self.status_lbl, True, True, 0)

        self.progress = Gtk.ProgressBar()
        self.progress.set_size_request(160, -1)
        self.progress.set_no_show_all(True)
        footer.pack_start(self.progress, False, False, 0)

        self.btn_toggle_log = Gtk.ToggleButton(label="Registro")
        self.btn_toggle_log.get_style_context().add_class("sos-btn")
        self.btn_toggle_log.connect("toggled", self.on_toggle_log)
        footer.pack_end(self.btn_toggle_log, False, False, 0)

        root.pack_start(footer, False, False, 0)

        self.select_nav("explore")

    # ---------------- NAVEGACIÓN Y TARJETAS ----------------
    def select_nav(self, nav_id):
        self._active_nav = nav_id
        self._search_results = None
        for cid, btn in self.nav_buttons.items():
            ctx = btn.get_style_context()
            if cid == nav_id:
                ctx.add_class("sos-nav-active")
            else:
                ctx.remove_class("sos-nav-active")
        self._render_content()

    def _clear_content(self):
        for child in self.content_vbox.get_children():
            self.content_vbox.remove(child)

    def _render_content(self):
        self._clear_content()

        if self._search_results is not None:
            q = self.search_entry.get_text().strip()
            hdr = Gtk.Label(label=f"Resultados en Flathub para «{q}» ({len(self._search_results)})")
            hdr.set_xalign(0)
            hdr.get_style_context().add_class("sos-section-hdr")
            self.content_vbox.pack_start(hdr, False, False, 0)
            self._pack_cards_grid(self._search_results)
            self.content_vbox.show_all()
            return

        if self._active_nav == "explore":
            hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            hero.get_style_context().add_class("sos-hero")
            h_icon = resolve_app_icon("system-software-install", "Utilities", 48)
            hero.pack_start(h_icon, False, False, 0)

            h_txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            ht = Gtk.Label(label="Descubre software para tu MyKOS SOS")
            ht.set_xalign(0)
            ht.get_style_context().add_class("sos-hero-title")
            hs = Gtk.Label(label="Aplicaciones verificadas de Flathub listas para instalar en un clic o buscar arriba en todo el catálogo.")
            hs.set_xalign(0)
            hs.set_line_wrap(True)
            hs.set_max_width_chars(62)
            hs.get_style_context().add_class("sos-hero-sub")
            h_txt.pack_start(ht, False, False, 0)
            h_txt.pack_start(hs, False, False, 0)
            hero.pack_start(h_txt, True, True, 0)
            self.content_vbox.pack_start(hero, False, False, 0)

            self.content_vbox.pack_start(self._make_mykos_platform_card(), False, False, 0)

            hdr = Gtk.Label(label="Recomendadas para empezar")
            hdr.set_xalign(0)
            hdr.get_style_context().add_class("sos-section-hdr")
            self.content_vbox.pack_start(hdr, False, False, 0)

            featured = [item for item in CATALOG if item[1] in FEATURED_IDS]
            self._pack_cards_grid(featured)

        elif self._active_nav == "installed":
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            hdr = Gtk.Label(label=f"Aplicaciones Flatpak instaladas ({len(self._installed_map)})")
            hdr.set_xalign(0)
            hdr.get_style_context().add_class("sos-section-hdr")
            top.pack_start(hdr, True, True, 0)

            btn_ref = Gtk.Button(label="Recargar lista")
            btn_ref.get_style_context().add_class("sos-btn")
            btn_ref.connect("clicked", lambda *_: self.refresh_remotes_and_installed())
            top.pack_end(btn_ref, False, False, 0)
            self.content_vbox.pack_start(top, False, False, 0)

            if not self._installed_map:
                empty = Gtk.Label(label="No tienes aplicaciones Flatpak instaladas todavía. Explora las categorías para instalar una.")
                empty.set_xalign(0)
                empty.get_style_context().add_class("sos-app-desc")
                self.content_vbox.pack_start(empty, False, False, 0)
            else:
                inst_items = [
                    (info["name"], app_id, "Utilities", "application-x-executable", f"Versión {info['version'] or 'instalada'}")
                    for app_id, info in sorted(self._installed_map.items(), key=lambda kv: kv[1]["name"].lower())
                ]
                self._pack_cards_grid(inst_items)

        else:
            cat_title = next((lbl for cid, lbl, _ic in CATEGORIES if cid == self._active_nav), self._active_nav)
            items = [item for item in CATALOG if item[2] == self._active_nav]
            hdr = Gtk.Label(label=f"{cat_title} ({len(items)})")
            hdr.set_xalign(0)
            hdr.get_style_context().add_class("sos-section-hdr")
            self.content_vbox.pack_start(hdr, False, False, 0)
            self._pack_cards_grid(items)

        self.content_vbox.show_all()

    def _make_mykos_platform_card(self):
        """Ficha destacada para instalar/desplegar MyKOS Plataforma (Capa Superior)."""
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("sos-card")

        mykos_bin = Path("/opt/mykos/bin/mykos")
        if not mykos_bin.exists():
            found = shutil.which("mykos")
            if found:
                mykos_bin = Path(found)
        has_mykos = mykos_bin.exists()
        has_node = shutil.which("node") is not None or (Path.home() / ".mykos" / "runtime" / "node" / "bin" / "node").exists()

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        pix_path = Path("/usr/share/pixmaps/mykos-sos.png")
        if pix_path.exists():
            try:
                from gi.repository import GdkPixbuf
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(pix_path), 44, 44, True)
                ico = Gtk.Image.new_from_pixbuf(pb)
            except Exception:
                ico = resolve_app_icon("applications-system", "Utilities", 44)
        else:
            ico = resolve_app_icon("applications-system", "Utilities", 44)
        ico.set_valign(Gtk.Align.START)
        top.pack_start(ico, False, False, 0)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        trow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_t = Gtk.Label(label="MyKOS Plataforma (Capa Superior)")
        lbl_t.set_xalign(0)
        lbl_t.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_t.get_style_context().add_class("sos-app-name")
        trow.pack_start(lbl_t, True, True, 0)

        badge_txt = "Disponible para desplegar" if has_mykos else "Capa Superior · Opcional"
        if has_mykos and has_node:
            badge_txt = "Desplegada"
        badge = Gtk.Label(label=badge_txt)
        badge.get_style_context().add_class("sos-badge-installed" if (has_mykos and has_node) else "sos-badge-flathub-ok")
        trow.pack_end(badge, False, False, 0)
        info.pack_start(trow, False, False, 0)

        lbl_id = Gtk.Label(label="Capa Superior · Gateway Node.js + Agentes MyKOS (el Centinela SO es independiente)")
        lbl_id.set_xalign(0)
        lbl_id.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_id.get_style_context().add_class("sos-app-id")
        info.pack_start(lbl_id, False, False, 0)

        lbl_d = Gtk.Label(
            label="Despliega la plataforma agéntica completa de MyKOS sobre la capa base SOS. "
                  "Descarga/configura Node.js portátil bajo demanda e inicia el Gateway web (:3210)."
        )
        lbl_d.set_xalign(0)
        lbl_d.set_line_wrap(True)
        lbl_d.set_max_width_chars(60)
        lbl_d.get_style_context().add_class("sos-app-desc")
        info.pack_start(lbl_d, False, False, 0)

        top.pack_start(info, True, True, 0)
        card.pack_start(top, False, False, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if has_mykos:
            btn_deploy = Gtk.Button(label="Desplegar / Iniciar MyKOS")
            btn_deploy.get_style_context().add_class("sos-primary")
            btn_deploy.connect("clicked", lambda *_: self.deploy_mykos_platform(str(mykos_bin)))
            actions.pack_end(btn_deploy, False, False, 0)

            btn_web = Gtk.Button(label="Abrir panel web (:3210)")
            btn_web.get_style_context().add_class("sos-btn")
            btn_web.connect("clicked", lambda *_: self._open_url("http://127.0.0.1:3210"))
            actions.pack_end(btn_web, False, False, 0)
        else:
            btn_install_mykos = Gtk.Button(label="Instalar MyKOS Plataforma")
            btn_install_mykos.get_style_context().add_class("sos-primary")
            btn_install_mykos.connect("clicked", lambda *_: self.deploy_mykos_platform(None))
            actions.pack_end(btn_install_mykos, False, False, 0)

        card.pack_end(actions, False, False, 0)
        return card

    def _open_url(self, url):
        opener = shutil.which("xdg-open") or shutil.which("firefox")
        if opener:
            try:
                subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.status_lbl.set_text(f"Abriendo {url}...")
                return
            except Exception as exc:
                self.append_log(f"Error abriendo {url}: {exc}\n")
        self.status_lbl.set_text(f"Abre manualmente {url} en tu navegador.")

    def deploy_mykos_platform(self, mykos_bin):
        if mykos_bin and Path(mykos_bin).exists():
            GLib.idle_add(self.btn_toggle_log.set_active, True)
            self.run_stream(
                [mykos_bin, "start"],
                "Desplegando MyKOS Plataforma (Capa Superior)...",
                on_done=lambda _rc: GLib.idle_add(self._render_content),
            )
            return

        install_sh = Path("/opt/mykos/install.sh")
        if install_sh.exists():
            GLib.idle_add(self.btn_toggle_log.set_active, True)
            self.run_stream(
                ["bash", str(install_sh)],
                "Instalando MyKOS Plataforma desde /opt/mykos/install.sh...",
                on_done=lambda _rc: GLib.idle_add(self._render_content),
            )
            return

        GLib.idle_add(self.btn_toggle_log.set_active, True)
        GLib.idle_add(
            self.log_buf.set_text,
            "MyKOS Plataforma (Capa Superior) no está empaquetada en esta imagen mínima.\n"
            "El Centinela SOS de la capa base sigue operativo de forma independiente.\n"
            "Para desplegar MyKOS manualmente cuando tengas conexión:\n"
            "  git clone https://github.com/mykos-ai/mykos ~/.mykos-src && bash ~/.mykos-src/install.sh\n",
        )
        self.status_lbl.set_text("Capa superior MyKOS no presente en /opt/mykos.")

    def _pack_cards_grid(self, items):
        if not items:
            empty = Gtk.Label(label="No se encontraron aplicaciones.")
            empty.set_xalign(0)
            empty.get_style_context().add_class("sos-app-desc")
            self.content_vbox.pack_start(empty, False, False, 0)
            return

        grid = Gtk.Grid()
        grid.set_column_spacing(12)
        grid.set_row_spacing(12)
        grid.set_column_homogeneous(True)

        for idx, (name, app_id, cat, icon_name, desc) in enumerate(items):
            card = self._make_app_card(name, app_id, cat, icon_name, desc)
            grid.attach(card, idx % 2, idx // 2, 1, 1)

        self.content_vbox.pack_start(grid, False, False, 0)

    def _make_app_card(self, name, app_id, cat, icon_name, desc):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.get_style_context().add_class("sos-card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        img = resolve_app_icon(icon_name, cat, 40)
        img.set_valign(Gtk.Align.START)
        top.pack_start(img, False, False, 0)

        info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_name = Gtk.Label(label=name)
        lbl_name.set_xalign(0)
        lbl_name.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_name.get_style_context().add_class("sos-app-name")
        title_row.pack_start(lbl_name, True, True, 0)

        is_installed = app_id in self._installed_map
        if is_installed:
            badge = Gtk.Label(label="Instalada")
            badge.get_style_context().add_class("sos-badge-installed")
            title_row.pack_end(badge, False, False, 0)

        info_box.pack_start(title_row, False, False, 0)

        lbl_id = Gtk.Label(label=app_id)
        lbl_id.set_xalign(0)
        lbl_id.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_id.get_style_context().add_class("sos-app-id")
        info_box.pack_start(lbl_id, False, False, 0)

        lbl_desc = Gtk.Label(label=desc or "Aplicación disponible en Flathub")
        lbl_desc.set_xalign(0)
        lbl_desc.set_line_wrap(True)
        lbl_desc.set_lines(2)
        lbl_desc.set_ellipsize(Pango.EllipsizeMode.END)
        lbl_desc.get_style_context().add_class("sos-app-desc")
        info_box.pack_start(lbl_desc, False, False, 0)

        top.pack_start(info_box, True, True, 0)
        card.pack_start(top, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        if is_installed:
            btn_open = Gtk.Button(label="Abrir")
            btn_open.get_style_context().add_class("sos-primary")
            btn_open.connect("clicked", lambda _b, aid=app_id: self.run_app(aid))
            actions.pack_end(btn_open, False, False, 0)

            btn_rm = Gtk.Button(label="Desinstalar")
            btn_rm.get_style_context().add_class("sos-danger")
            btn_rm.connect("clicked", lambda _b, n=name, aid=app_id: self.uninstall_app(n, aid))
            actions.pack_end(btn_rm, False, False, 0)
        else:
            btn_inst = Gtk.Button(label="Instalar")
            btn_inst.get_style_context().add_class("sos-primary")
            btn_inst.connect("clicked", lambda _b, n=name, aid=app_id: self.install_app(n, aid))
            actions.pack_end(btn_inst, False, False, 0)

        card.pack_end(actions, False, False, 0)
        return card

    # ---------------- FLATPAK Y OPERACIONES ----------------
    def set_busy(self, busy, status):
        def ui():
            self._busy = busy
            self.status_lbl.set_text(status)
            self.btn_update.set_sensitive(not busy)
            self.btn_flathub.set_sensitive(not busy)
            if busy:
                self.progress.show()
                if self._pulse_id is None:
                    self._pulse_id = GLib.timeout_add(90, self._pulse_progress)
            else:
                if self._pulse_id is not None:
                    GLib.source_remove(self._pulse_id)
                    self._pulse_id = None
                self.progress.hide()
        GLib.idle_add(ui)

    def _pulse_progress(self):
        if self._busy:
            self.progress.pulse()
            return True
        return False

    def on_toggle_log(self, btn):
        self.log_revealer.set_reveal_child(btn.get_active())

    def append_log(self, text):
        def ui():
            end_it = self.log_buf.get_end_iter()
            self.log_buf.insert(end_it, text)
            mark = self.log_buf.create_mark(None, self.log_buf.get_end_iter(), False)
            self.log_tv.scroll_to_mark(mark, 0.0, False, 0.0, 0.0)
        GLib.idle_add(ui)

    def run_stream(self, cmd, title, on_done=None):
        if self._busy:
            self.status_lbl.set_text("Hay una operación en curso; espera a que termine.")
            return
        self.set_busy(True, title)
        GLib.idle_add(self.log_buf.set_text, f"$ {' '.join(cmd)}\n")

        def work():
            rc = 1
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                for line in proc.stdout:
                    self.append_log(line)
                rc = proc.wait()
            except FileNotFoundError:
                self.append_log(f"No se encontró el binario: {cmd[0]}\n")
            except Exception as exc:
                self.append_log(f"Error: {exc}\n")

            if rc != 0:
                GLib.idle_add(self.btn_toggle_log.set_active, True)
            self.set_busy(False, "Completado correctamente" if rc == 0 else f"Error en la operación (código {rc})")
            if on_done:
                on_done(rc)

        threading.Thread(target=work, daemon=True).start()

    def refresh_remotes_and_installed(self):
        def work():
            has_user_flathub = False
            try:
                r_rem = subprocess.run(
                    ["flatpak", "remotes", "--user", "--columns=name"],
                    text=True,
                    capture_output=True,
                    timeout=8,
                )
                if r_rem.returncode == 0 and r_rem.stdout:
                    for ln in r_rem.stdout.splitlines():
                        if ln.strip() == "flathub":
                            has_user_flathub = True
                            break
            except Exception:
                pass
            scope = "user" if has_user_flathub else None

            inst_map = {}
            try:
                r_list = subprocess.run(
                    ["flatpak", "list", "--app", "--columns=name,application,version,origin"],
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                if r_list.returncode == 0 and r_list.stdout:
                    for ln in r_list.stdout.splitlines():
                        parts = ln.split("\t")
                        if len(parts) >= 2:
                            aid = parts[1].strip()
                            inst_map[aid] = {
                                "name": parts[0].strip(),
                                "version": parts[2].strip() if len(parts) > 2 else "",
                                "origin": parts[3].strip() if len(parts) > 3 else "",
                            }
            except Exception:
                pass

            def ui():
                self._flathub_scope = scope
                self._installed_map = inst_map
                if scope:
                    self.flathub_badge.set_text(f"Flathub ({scope})")
                    self.flathub_badge.show()
                    self.btn_flathub.hide()
                else:
                    self.flathub_badge.hide()
                    self.btn_flathub.show()
                self._render_content()

            GLib.idle_add(ui)

        threading.Thread(target=work, daemon=True).start()

    def on_search_cleared(self, entry):
        if not entry.get_text().strip() and self._search_results is not None:
            self._search_results = None
            self._render_content()

    def on_search(self, *_args):
        q = self.search_entry.get_text().strip()
        if not q:
            self._search_results = None
            self._render_content()
            return
        self.set_busy(True, f"Buscando «{q}» en Flathub...")

        def work():
            rows = []
            try:
                r = subprocess.run(
                    ["flatpak", "search", "--columns=name,application,description", q],
                    text=True,
                    capture_output=True,
                    timeout=20,
                )
                if r.returncode == 0 and r.stdout:
                    for ln in r.stdout.splitlines():
                        parts = ln.split("\t")
                        if len(parts) >= 2:
                            name = parts[0].strip()
                            app_id = parts[1].strip()
                            desc = parts[2].strip() if len(parts) > 2 else ""
                            if app_id:
                                rows.append((name, app_id, "Utilities", app_id, desc))
                elif r.stderr:
                    self.append_log(r.stderr + "\n")
            except Exception as exc:
                self.append_log(f"Error buscando: {exc}\n")

            def ui():
                self._search_results = rows
                self._render_content()

            GLib.idle_add(ui)
            self.set_busy(False, f"{len(rows)} resultados para «{q}»")

        threading.Thread(target=work, daemon=True).start()

    def on_enable_flathub(self, *_args):
        self.run_stream(
            [
                "flatpak", "remote-add", "--if-not-exists", "--user",
                "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo",
            ],
            "Configurando repositorio Flathub...",
            on_done=lambda _rc: self.refresh_remotes_and_installed(),
        )

    def install_app(self, name, app_id):
        if self._busy:
            self.status_lbl.set_text("Hay una operación en curso; espera a que termine.")
            return
        self.set_busy(True, f"Instalando {name}...")
        GLib.idle_add(self.log_buf.set_text, f"Instalando {name} ({app_id}) en modo usuario...\n")

        def work():
            rc = 1
            try:
                if self._flathub_scope != "user":
                    self.append_log("$ flatpak remote-add --if-not-exists --user flathub https://dl.flathub.org/repo/flathub.flatpakrepo\n")
                    subprocess.run(
                        [
                            "flatpak", "remote-add", "--if-not-exists", "--user",
                            "flathub", "https://dl.flathub.org/repo/flathub.flatpakrepo",
                        ],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        timeout=30,
                    )
                cmd = ["flatpak", "install", "--user", "-y", "--noninteractive", "flathub", app_id]
                self.append_log(f"$ {' '.join(cmd)}\n")
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                for line in proc.stdout:
                    self.append_log(line)
                rc = proc.wait()
            except Exception as exc:
                self.append_log(f"Error: {exc}\n")

            if rc != 0:
                GLib.idle_add(self.btn_toggle_log.set_active, True)
            self.set_busy(False, f"{name} instalada correctamente" if rc == 0 else f"Error al instalar {name} (código {rc})")
            self.refresh_remotes_and_installed()

        threading.Thread(target=work, daemon=True).start()

    def uninstall_app(self, name, app_id):
        self.run_stream(
            ["flatpak", "uninstall", "-y", "--noninteractive", app_id],
            f"Desinstalando {name}...",
            on_done=lambda _rc: self.refresh_remotes_and_installed(),
        )

    def on_update_all(self, *_args):
        self.run_stream(
            ["flatpak", "update", "--user", "-y", "--noninteractive"],
            "Actualizando aplicaciones Flatpak...",
            on_done=lambda _rc: self.refresh_remotes_and_installed(),
        )

    def on_open_local_file(self, *_args):
        if self._busy:
            self.status_lbl.set_text("Espera a que termine la operación actual.")
            return
        dlg = Gtk.FileChooserDialog(
            title="Seleccionar paquete o archivo comprimido",
            parent=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dlg.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            "Abrir / Descomprimir", Gtk.ResponseType.OK,
        )
        flt = Gtk.FileFilter()
        flt.set_name("Paquetes y archivos (.tar.gz, .tar.xz, .zip, .AppImage, .flatpak)")
        for pat in ("*.tar.gz", "*.tgz", "*.tar.xz", "*.tar.bz2", "*.tar", "*.zip", "*.AppImage", "*.appimage", "*.flatpak", "*.flatpakref"):
            flt.add_pattern(pat)
        dlg.add_filter(flt)
        flt_all = Gtk.FileFilter()
        flt_all.set_name("Todos los archivos")
        flt_all.add_pattern("*")
        dlg.add_filter(flt_all)

        resp = dlg.run()
        fpath = dlg.get_filename() if resp == Gtk.ResponseType.OK else None
        dlg.destroy()
        if not fpath:
            return

        p = Path(fpath)
        lower = p.name.lower()
        if lower.endswith((".flatpak", ".flatpakref")):
            self.run_stream(
                ["flatpak", "install", "--user", "-y", "--noninteractive", str(p)],
                f"Instalando {p.name}...",
                on_done=lambda _rc: self.refresh_remotes_and_installed(),
            )
            return

        if lower.endswith(".appimage"):
            for helper in ("/usr/local/bin/sos-appimage", str(Path(__file__).resolve().parent / "sos-appimage.py")):
                if Path(helper).exists():
                    subprocess.Popen(
                        [sys.executable, helper, str(p)] if helper.endswith(".py") else [helper, str(p)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    self.status_lbl.set_text(f"Abriendo integrador AppImage para {p.name}...")
                    return
            try:
                mode = p.stat().st_mode & 0o0777
                p.chmod(mode | stat.S_IXUSR)
                subprocess.Popen([str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.status_lbl.set_text(f"Ejecutando {p.name}...")
            except Exception as exc:
                self.append_log(f"Error al ejecutar {p.name}: {exc}\n")
                self.btn_toggle_log.set_active(True)
            return

        # Delegar extracción segura anti-traversal/symlink a sos-archive si está instalado
        for arch_helper in ("/usr/local/bin/sos-archive", str(Path(__file__).resolve().parent / "sos-archive.py")):
            if Path(arch_helper).exists():
                subprocess.Popen(
                    [sys.executable, arch_helper, str(p)] if arch_helper.endswith(".py") else [arch_helper, str(p)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                self.status_lbl.set_text(f"Abriendo {p.name} en Gestor de Comprimidos SOS...")
                return

        # Fallback local con validación estricta anti-zip-slip / anti-symlink-escape
        stem = p.name
        for ext in (".tar.gz", ".tar.xz", ".tar.bz2", ".tgz", ".tar", ".zip"):
            if lower.endswith(ext):
                stem = p.name[:-len(ext)]
                break
        dest = p.parent / stem
        self.set_busy(True, f"Descomprimiendo {p.name}...")
        GLib.idle_add(self.log_buf.set_text, f"Extrayendo {p} -> {dest}\n")

        def extract_work():
            ok = False
            try:
                dest.mkdir(parents=True, exist_ok=True)
                dest_real = os.path.realpath(dest)
                if lower.endswith(".zip"):
                    with zipfile.ZipFile(p, "r") as zf:
                        for zi in zf.infolist():
                            if zi.filename.startswith("/") or ".." in Path(zi.filename).parts:
                                raise RuntimeError(f"Ruta insegura bloqueada en ZIP: {zi.filename}")
                            if ((zi.external_attr >> 16) & 0o170000) == 0o120000:
                                raise RuntimeError(f"Symlink bloqueado en ZIP: {zi.filename}")
                            tgt = os.path.realpath(os.path.join(dest_real, zi.filename))
                            if not (tgt == dest_real or tgt.startswith(dest_real + os.sep)):
                                raise RuntimeError(f"Escape fuera de destino bloqueado: {zi.filename}")
                        zf.extractall(dest)
                else:
                    with tarfile.open(p, "r:*") as tf:
                        members = tf.getmembers()
                        for m in members:
                            if m.name.startswith("/") or ".." in Path(m.name).parts:
                                raise RuntimeError(f"Ruta insegura bloqueada en TAR: {m.name}")
                            if m.issym() or m.islnk() or m.isdev() or m.isfifo():
                                raise RuntimeError(f"Enlace o dispositivo especial bloqueado en TAR: {m.name}")
                            m.mode &= 0o0777
                            tgt = os.path.normpath(os.path.join(dest_real, m.name))
                            if not (tgt == dest_real or tgt.startswith(dest_real + os.sep)):
                                raise RuntimeError(f"Escape fuera de destino bloqueado: {m.name}")
                        for m in members:
                            tf.extract(m, dest, set_attrs=True)
                ok = True
                self.append_log(f"[OK] Extraído en: {dest}\n")
            except Exception as exc:
                self.append_log(f"Error descomprimiendo {p.name}: {exc}\n")

            if not ok:
                GLib.idle_add(self.btn_toggle_log.set_active, True)
            else:
                if shutil.which("thunar"):
                    try:
                        subprocess.Popen(["thunar", str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    except Exception:
                        pass
            self.set_busy(False, f"Extraído en {dest}" if ok else f"Error al extraer {p.name}")

        threading.Thread(target=extract_work, daemon=True).start()

    def run_app(self, app_id):
        try:
            subprocess.Popen(["flatpak", "run", app_id], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.status_lbl.set_text(f"Abriendo {app_id}...")
        except Exception as exc:
            self.append_log(f"No se pudo abrir {app_id}: {exc}\n")
            self.btn_toggle_log.set_active(True)


def main():
    win = StoreApp()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
