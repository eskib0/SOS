#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Integrador Nativo de Aplicaciones .AppImage (sos-appimage)
Verifica firma binaria ELF x86-64 / AppImage, bloquea bits setuid/setgid,
integra en ~/Applications con lanzador en ~/.local/share/applications para sos-app-menu
y permite gestionar o desinstalar AppImages con un clic.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")


def _slugify(raw_name: str) -> str:
    stem = re.sub(r"\.appimage$", "", raw_name, flags=re.IGNORECASE)
    stem = re.sub(r"[-_](x86_64|amd64|linux|v?\d+(\.\d+)*).*$", "", stem, flags=re.IGNORECASE) or stem
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    return slug[:48] or "appimage"


def inspect_appimage(path: Path) -> dict:
    """Valida cabecera binaria ELF x86-64 + firma AppImage, rechaza setuid/setgid y calcula SHA-256."""
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("El archivo AppImage debe ser un fichero regular (no enlace simbólico ni dispositivo).")
    if st.st_mode & 0o6000:
        raise ValueError("Binario con bits setuid/setgid bloqueado por seguridad.")
    if st.st_size < 64:
        raise ValueError("Archivo demasiado pequeño para ser un ejecutable ELF AppImage válido.")

    with path.open("rb") as fh:
        hdr = fh.read(64)
        if hdr[:4] != b"\x7fELF":
            raise ValueError("El archivo no es un ejecutable ELF válido (falta firma \\x7fELF).")
        ei_class = hdr[4]
        e_machine = struct.unpack("<H", hdr[18:20])[0]
        if ei_class != 2 or e_machine != 0x3E:
            raise ValueError(f"Arquitectura ELF incompatible (se requiere x86-64, detectado machine=0x{e_machine:x}).")
        ai_magic = hdr[8:11]
        is_type2 = ai_magic == b"AI\x02"
        is_type1 = ai_magic == b"AI\x01"
        if not (is_type1 or is_type2 or path.name.lower().endswith(".appimage")):
            raise ValueError("El binario ELF no contiene firma AppImage (AI\\x02) ni extensión .AppImage.")

        h = hashlib.sha256(hdr)
        while True:
            chunk = fh.read(131072)
            if not chunk:
                break
            h.update(chunk)

    slug = _slugify(path.name)
    display_name = " ".join(w.capitalize() for w in slug.split("-"))
    return {
        "name": display_name,
        "slug": slug,
        "filename": path.name,
        "size_bytes": st.st_size,
        "sha256": h.hexdigest(),
        "appimage_type": 2 if is_type2 else (1 if is_type1 else 0),
    }


def integrate_appimage(
    src_path: Path,
    apps_dir: Path | None = None,
    desktop_dir: Path | None = None,
    db_dir: Path | None = None,
) -> dict:
    """Copia atómicamente el AppImage a ~/Applications (0755 sin setuid) y crea su lanzador .desktop."""
    info = inspect_appimage(src_path)
    target_apps = Path(apps_dir) if apps_dir is not None else (Path.home() / "Applications")
    target_desk = Path(desktop_dir) if desktop_dir is not None else (Path.home() / ".local" / "share" / "applications")
    target_db = Path(db_dir) if db_dir is not None else (Path.home() / ".local" / "share" / "mykos-sos" / "appimages")

    target_apps.mkdir(parents=True, exist_ok=True)
    target_desk.mkdir(parents=True, exist_ok=True)
    target_db.mkdir(parents=True, exist_ok=True)

    slug = info["slug"]
    dst_bin = target_apps / f"{slug}.AppImage"
    fd, tmp_bin = tempfile.mkstemp(prefix=".sos-ai-", dir=str(target_apps))
    try:
        with src_path.open("rb") as f_in:
            while True:
                chunk = f_in.read(131072)
                if not chunk:
                    break
                os.write(fd, chunk)
        os.fchmod(fd, 0o755)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_bin, dst_bin)
    finally:
        if fd >= 0:
            os.close(fd)
        if os.path.exists(tmp_bin):
            os.unlink(tmp_bin)

    desktop_file = target_desk / f"sos-appimage-{slug}.desktop"
    icon_val = "/usr/share/pixmaps/sos-appimage.png" if Path("/usr/share/pixmaps/sos-appimage.png").exists() else "application-x-executable"
    desktop_file.write_text(
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        f"Name={info['name']}\n"
        f"Comment=Aplicación AppImage integrada por MyKOS SOS ({info['filename']})\n"
        f"Exec={shlex.quote(str(dst_bin))}\n"
        f"TryExec={str(dst_bin)}\n"
        f"Icon={icon_val}\n"
        "Terminal=false\n"
        "Categories=Utility;Application;\n"
        "StartupNotify=true\n",
        encoding="utf-8",
    )
    os.chmod(desktop_file, 0o644)

    record = {
        **info,
        "installed_path": str(dst_bin),
        "desktop_file": str(desktop_file),
        "integrated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    (target_db / f"{slug}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


def list_integrated_appimages(db_dir: Path | None = None) -> list[dict]:
    target_db = Path(db_dir) if db_dir is not None else (Path.home() / ".local" / "share" / "mykos-sos" / "appimages")
    if not target_db.is_dir():
        return []
    items = []
    for jf in sorted(target_db.glob("*.json")):
        try:
            rec = json.loads(jf.read_text(encoding="utf-8"))
            if isinstance(rec, dict) and Path(rec.get("installed_path", "")).is_file():
                items.append(rec)
        except Exception:
            continue
    return items


def remove_integrated_appimage(slug: str, db_dir: Path | None = None) -> bool:
    if not re.fullmatch(r"[a-z0-9-]+", slug or ""):
        return False
    target_db = Path(db_dir) if db_dir is not None else (Path.home() / ".local" / "share" / "mykos-sos" / "appimages")
    rec_file = target_db / f"{slug}.json"
    if not rec_file.is_file():
        return False
    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        for key in ("installed_path", "desktop_file"):
            p = Path(rec.get(key, ""))
            if p.is_file() and not p.is_symlink():
                p.unlink(missing_ok=True)
        rec_file.unlink(missing_ok=True)
        return True
    except Exception:
        return False


def run_gui(initial_file: str | None = None):
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, Gtk

    CSS = b"""
    window { background-color: #0e141c; color: #e6edf3; }
    .sos-hdr {
        background: linear-gradient(135deg, rgba(21, 166, 240, 0.25), rgba(15, 23, 42, 0.94));
        border-bottom: 1px solid rgba(255, 255, 255, 0.09);
        padding: 14px 18px;
    }
    .sos-title { font-size: 17px; font-weight: 800; color: #ffffff; }
    .sos-sub { font-size: 11.5px; color: #94a3b8; }
    .sos-card { background-color: #151f2c; border: 1px solid rgba(255,255,255,0.08); border-radius: 12px; padding: 14px; }
    button {
        background-color: #1c2838; background-image: none; color: #e6edf3;
        border: 1px solid rgba(255,255,255,0.12); border-radius: 8px; padding: 7px 14px; font-weight: 600;
    }
    button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
    button.sos-danger { background-color: #dc2626; color: #ffffff; border: none; font-weight: 700; }
    treeview.view { background-color: #101722; color: #e2e8f0; font-size: 12px; }
    treeview.view:selected { background-color: #15a6f0; color: #ffffff; }
    """

    class AppImageWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Gestor AppImage — MyKOS SOS")
            self.set_default_size(680, 480)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-appimage.png", "/usr/share/pixmaps/mykos-sos.png"):
                if Path(ico).exists():
                    try:
                        self.set_icon_from_file(ico)
                        break
                    except Exception:
                        pass
            self._selected_path: Path | None = None
            self.Gtk = Gtk

            prov = Gtk.CssProvider()
            prov.load_from_data(CSS)
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5
            )

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hdr.get_style_context().add_class("sos-hdr")
            tb = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t = Gtk.Label(label="Integrador de Aplicaciones .AppImage")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label="Verificación ELF x86-64 + SHA-256 · Integración limpia en ~/Applications y menú de inicio")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            tb.pack_start(t, False, False, 0)
            tb.pack_start(s, False, False, 0)
            hdr.pack_start(tb, True, True, 0)

            btn_pick = Gtk.Button(label="Abrir .AppImage...")
            btn_pick.connect("clicked", self._on_pick)
            hdr.pack_end(btn_pick, False, False, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            body.set_border_width(14)
            root.pack_start(body, True, True, 0)

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card.get_style_context().add_class("sos-card")
            self.info_lbl = Gtk.Label(label="Selecciona un archivo .AppImage para inspeccionarlo e integrarlo en tu sistema.")
            self.info_lbl.set_xalign(0)
            self.info_lbl.set_line_wrap(True)
            self.info_lbl.set_selectable(True)
            card.pack_start(self.info_lbl, False, False, 0)

            act_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.btn_integrate = Gtk.Button(label="Integrar en el menú")
            self.btn_integrate.set_sensitive(False)
            self.btn_integrate.connect("clicked", self._on_integrate, False)

            self.btn_integrate_run = Gtk.Button(label="Integrar y ejecutar")
            self.btn_integrate_run.get_style_context().add_class("sos-primary")
            self.btn_integrate_run.set_sensitive(False)
            self.btn_integrate_run.connect("clicked", self._on_integrate, True)

            act_row.pack_end(self.btn_integrate_run, False, False, 0)
            act_row.pack_end(self.btn_integrate, False, False, 0)
            card.pack_start(act_row, False, False, 0)
            body.pack_start(card, False, False, 0)

            lbl_inst = Gtk.Label(label="AppImages integradas en ~/Applications")
            lbl_inst.set_xalign(0)
            body.pack_start(lbl_inst, False, False, 0)

            self.store = Gtk.ListStore(str, str, str, str)
            self.tv = Gtk.TreeView(model=self.store)
            for title, idx, w in [("Nombre", 1, 180), ("Tamaño", 2, 95), ("Ruta instalada", 3, 340)]:
                r = Gtk.CellRendererText()
                c = Gtk.TreeViewColumn(title, r, text=idx)
                c.set_min_width(w)
                self.tv.append_column(c)
            sc = Gtk.ScrolledWindow()
            sc.add(self.tv)
            body.pack_start(sc, True, True, 0)

            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status_lbl = Gtk.Label(label="Listo")
            self.status_lbl.set_xalign(0)
            foot.pack_start(self.status_lbl, True, True, 0)

            btn_launch = Gtk.Button(label="Abrir seleccionada")
            btn_launch.connect("clicked", self._on_launch_selected)
            foot.pack_start(btn_launch, False, False, 0)

            btn_rm = Gtk.Button(label="Desinstalar")
            btn_rm.get_style_context().add_class("sos-danger")
            btn_rm.connect("clicked", self._on_remove_selected)
            foot.pack_start(btn_rm, False, False, 0)
            body.pack_start(foot, False, False, 0)

            self.refresh_installed()
            if initial_file:
                self.load_candidate(Path(initial_file))

        def _on_pick(self, _btn):
            dlg = self.Gtk.FileChooserDialog(
                title="Seleccionar archivo .AppImage",
                parent=self,
                action=self.Gtk.FileChooserAction.OPEN,
            )
            dlg.add_buttons("Cancelar", self.Gtk.ResponseType.CANCEL, "Inspeccionar", self.Gtk.ResponseType.OK)
            flt = self.Gtk.FileFilter()
            flt.set_name("Aplicaciones AppImage (*.AppImage)")
            flt.add_pattern("*.AppImage")
            flt.add_pattern("*.appimage")
            dlg.add_filter(flt)
            fn = dlg.get_filename() if dlg.run() == self.Gtk.ResponseType.OK else None
            dlg.destroy()
            if fn:
                self.load_candidate(Path(fn))

        def load_candidate(self, path: Path):
            try:
                info = inspect_appimage(path)
                self._selected_path = path
                mb = info["size_bytes"] / (1024 * 1024)
                ai_t = f"AppImage Tipo {info['appimage_type']}" if info["appimage_type"] else "ELF x86-64"
                self.info_lbl.set_markup(
                    f"<b>{info['name']}</b>  ({ai_t} · {mb:.1f} MiB)\n"
                    f"<small>Archivo: {info['filename']}\nSHA-256: {info['sha256']}</small>"
                )
                self.btn_integrate.set_sensitive(True)
                self.btn_integrate_run.set_sensitive(True)
                self.status_lbl.set_text("Verificación ELF y seguridad superadas.")
            except Exception as exc:
                self._selected_path = None
                self.btn_integrate.set_sensitive(False)
                self.btn_integrate_run.set_sensitive(False)
                self.info_lbl.set_text(f"Archivo rechazado: {exc}")
                self.status_lbl.set_text("Error de validación")

        def _on_integrate(self, _btn, launch_after: bool):
            if not self._selected_path:
                return
            try:
                rec = integrate_appimage(self._selected_path)
                self.refresh_installed()
                self.status_lbl.set_text(f"Integrada en {rec['installed_path']}")
                if launch_after:
                    subprocess.Popen(
                        [rec["installed_path"]],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
            except Exception as exc:
                self.status_lbl.set_text(f"Error integrando AppImage: {exc}")

        def refresh_installed(self):
            self.store.clear()
            for rec in list_integrated_appimages():
                mb = float(rec.get("size_bytes", 0)) / (1024 * 1024)
                self.store.append([rec["slug"], rec["name"], f"{mb:.1f} MiB", rec["installed_path"]])

        def _on_launch_selected(self, _btn):
            model, it = self.tv.get_selection().get_selected()
            if model and it:
                subprocess.Popen([model[it][3]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                self.status_lbl.set_text(f"Ejecutando {model[it][1]}...")

        def _on_remove_selected(self, _btn):
            model, it = self.tv.get_selection().get_selected()
            if model and it:
                slug, name = model[it][0], model[it][1]
                if remove_integrated_appimage(slug):
                    self.refresh_installed()
                    self.status_lbl.set_text(f"Desinstalada {name}.")

    win = AppImageWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Integrador Nativo AppImage")
    ap.add_argument("file", nargs="?", help="Archivo .AppImage a inspeccionar o integrar")
    ap.add_argument("--integrate", action="store_true", help="Integrar directamente por CLI sin abrir GUI")
    ap.add_argument("--list", action="store_true", help="Listar AppImages integradas")
    ap.add_argument("--remove", metavar="SLUG", help="Desinstalar una AppImage integrada por su slug")
    args = ap.parse_args()

    if args.list:
        for r in list_integrated_appimages():
            print(f"{r['slug']}\t{r['name']}\t{r['installed_path']}")
        return
    if args.remove:
        sys.exit(0 if remove_integrated_appimage(args.remove) else 1)
    if args.integrate and args.file:
        rec = integrate_appimage(Path(args.file))
        print(f"[OK] Integrada: {rec['installed_path']} ({rec['desktop_file']})")
        return
    run_gui(args.file)


if __name__ == "__main__":
    main()
