#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Gestor Gráfico de Archivos Comprimidos (sos-archive)
Soporta abrir, inspeccionar, extraer de forma segura (anti-ZipSlip) y crear archivos:
- .zip
- .tar, .tar.gz / .tgz, .tar.xz / .txz, .tar.bz2 / .tbz2, .tar.zst
Modos CLI / Thunar:
  sos-archive archivo.zip                 # Abre e inspecciona el comprimido
  sos-archive --extract-here archivo.zip  # Extrae directamente en su carpeta
"""

import argparse
import contextlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")


CSS = b"""
window { background-color: #0e141c; color: #e6edf3; }
.sos-hdr {
    background: linear-gradient(135deg, rgba(21, 166, 240, 0.24), rgba(15, 23, 42, 0.94));
    border-bottom: 1px solid rgba(255, 255, 255, 0.09);
    padding: 12px 18px;
}
.sos-title { font-size: 16px; font-weight: 800; color: #ffffff; }
.sos-sub { font-size: 11.5px; color: #94a3b8; }
button {
    background-color: #1c2838;
    background-image: none;
    color: #e6edf3;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
}
button:hover { background-color: #26364b; }
button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
treeview.view { background-color: #101722; color: #e2e8f0; font-size: 12px; }
treeview.view:selected { background-color: #15a6f0; color: #ffffff; }
treeview.view header button {
    background-color: #16202e;
    color: #94a3b8;
    font-weight: 700;
}
"""


def human_size(n: int) -> str:
    val = float(max(0, n))
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024.0 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.1f} GB"


def _strip_dot_slash(path_str: str) -> str:
    s = path_str
    while s.startswith("./"):
        s = s[2:]
    return "" if s == "." else s


@contextlib.contextmanager
def _open_tar_binary(path: Path):
    """Abre cualquier archivo tar (.tar, .gz, .xz, .bz2 y .tar.zst/.tzst) como tarfile.TarFile binario."""
    name_l = path.name.lower()
    if name_l.endswith((".tar.zst", ".tzst")):
        with tempfile.NamedTemporaryFile(prefix="sos-arc-zst-", suffix=".tar") as tmp_fh:
            subprocess.run(
                ["zstd", "-dc", "--", str(path)],
                stdout=tmp_fh,
                stderr=subprocess.PIPE,
                check=True,
            )
            tmp_fh.flush()
            tmp_fh.seek(0)
            with tarfile.open(fileobj=tmp_fh, mode="r:") as tf:
                yield tf
    else:
        with tarfile.open(path, mode="r:*") as tf:
            yield tf


def inspect_archive(path: Path) -> list[tuple[str, int, str]]:
    """Devuelve lista de (nombre, bytes, tipo) leyendo directamente las cabeceras binarias del archivo comprimido."""
    name_l = path.name.lower()
    entries = []
    if name_l.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                kind = "Carpeta" if info.is_dir() else "Archivo"
                entries.append((info.filename, info.file_size, kind))
        return entries

    with _open_tar_binary(path) as tf:
        for m in tf.getmembers():
            kind = "Carpeta" if m.isdir() else ("Enlace" if (m.issym() or m.islnk()) else "Archivo")
            entries.append((m.name, m.size, kind))
    return entries


def extract_archive_safe(path: Path, dst_dir: Path):
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_real = os.path.realpath(dst_dir)
    name_l = path.name.lower()

    if name_l.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            for member in zf.infolist():
                if member.filename.startswith("/") or ".." in Path(member.filename).parts:
                    raise RuntimeError(f"Ruta insegura bloqueada: {member.filename}")
                # Bloquear symlinks en ZIP (modo Unix S_IFLNK = 0o120000 en external_attr >> 16)
                unix_mode = (member.external_attr >> 16) & 0o170000
                if unix_mode == 0o120000:
                    raise RuntimeError(f"Symlink dentro de ZIP bloqueado por seguridad: {member.filename}")
                target = os.path.normpath(os.path.join(dst_real, member.filename))
                if not (target == dst_real or target.startswith(dst_real + os.sep)):
                    raise RuntimeError(f"Ruta insegura bloqueada: {member.filename}")
            zf.extractall(dst_dir)
        return

    uid = os.geteuid()
    gid = os.getegid()
    with _open_tar_binary(path) as tf:
        members = tf.getmembers()
        seen_symlinks: set[str] = set()
        for m in members:
            if m.name.startswith("/") or ".." in Path(m.name).parts:
                raise RuntimeError(f"Ruta insegura bloqueada: {m.name}")
            if m.isdev() or m.ischr() or m.isblk() or m.isfifo():
                raise RuntimeError(f"Dispositivo especial bloqueado: {m.name}")
            if m.mode & 0o6000:
                m.mode &= 0o0777

            clean = _strip_dot_slash(m.name)
            cur_sym = ""
            for comp in Path(clean).parts[:-1]:
                cur_sym = f"{cur_sym}/{comp}" if cur_sym else comp
                if cur_sym in seen_symlinks:
                    raise RuntimeError(f"Extracción a través de directorio symlink bloqueada: {m.name}")

            target = os.path.normpath(os.path.join(dst_real, clean))
            if clean and not (target == dst_real or target.startswith(dst_real + os.sep)):
                raise RuntimeError(f"Ruta insegura bloqueada: {m.name}")

            if m.issym():
                if clean:
                    seen_symlinks.add(clean.rstrip("/"))
                if m.linkname.startswith("/"):
                    raise RuntimeError(f"Symlink absoluto bloqueado: {m.name} -> {m.linkname}")
                resolved = os.path.normpath(os.path.join(os.path.dirname(target), m.linkname))
                if not (resolved == dst_real or resolved.startswith(dst_real + os.sep)):
                    raise RuntimeError(f"Symlink externo bloqueado: {m.name} -> {m.linkname}")
            elif m.islnk():
                if m.linkname.startswith("/") or ".." in Path(m.linkname).parts:
                    raise RuntimeError(f"Hardlink externo bloqueado: {m.name} -> {m.linkname}")
                lclean = _strip_dot_slash(m.linkname)
                ltarget = os.path.normpath(os.path.join(dst_real, lclean))
                if not (ltarget == dst_real or ltarget.startswith(dst_real + os.sep)):
                    raise RuntimeError(f"Hardlink externo bloqueado: {m.name} -> {m.linkname}")

        for m in members:
            clean = _strip_dot_slash(m.name)
            if not clean:
                continue
            cur = Path(dst_real)
            for part in Path(clean).parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise RuntimeError(f"Extracción a través de directorio symlink bloqueada: {m.name}")
            m.name = clean
            m.uid = uid
            m.gid = gid
            m.uname = ""
            m.gname = ""
            if m.isdir():
                m.mode = (m.mode & 0o0777) | 0o0700
            elif m.isfile():
                m.mode = (m.mode & 0o0777) | 0o0600
            elif m.islnk():
                m.linkname = _strip_dot_slash(m.linkname)
            try:
                tf.extract(m, dst_dir, set_attrs=True, filter="fully_trusted")
            except TypeError:
                tf.extract(m, dst_dir, set_attrs=True)


def create_archive(sources: list[Path], out_path: Path, fmt: str):
    if fmt == "zip":
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src in sources:
                if src.is_dir():
                    for p in sorted(src.rglob("*")):
                        zf.write(p, str(p.relative_to(src.parent)))
                elif src.exists():
                    zf.write(src, src.name)
    else:
        mode = "w:xz" if fmt == "tar.xz" else "w:gz"
        with tarfile.open(out_path, mode) as tf:
            for src in sources:
                tf.add(src, arcname=src.name)


def run_gui(initial_archive: Path | None = None):
    import gi

    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk, Pango

    class SosArchiveWindow(Gtk.Window):
        def __init__(self, initial_arc: Path | None = None):
            super().__init__(title="Gestor de Comprimidos — MyKOS SOS")
            self.set_default_size(760, 520)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-archive.png", "/usr/share/pixmaps/mykos-sos.png"):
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

            self._current_archive: Path | None = None
            self._build_ui()

            if initial_arc and initial_arc.is_file():
                self.open_archive(initial_arc.resolve())

        def _build_ui(self):
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            hdr.get_style_context().add_class("sos-hdr")
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            self.lbl_title = Gtk.Label(label="Gestor de Comprimidos MyKOS SOS")
            self.lbl_title.set_xalign(0)
            self.lbl_title.get_style_context().add_class("sos-title")
            self.lbl_sub = Gtk.Label(label="Soporte nativo para .zip, .tar.gz, .tar.xz, .tar.bz2 y .tar.zst")
            self.lbl_sub.set_xalign(0)
            self.lbl_sub.get_style_context().add_class("sos-sub")
            tbox.pack_start(self.lbl_title, False, False, 0)
            tbox.pack_start(self.lbl_sub, False, False, 0)
            hdr.pack_start(tbox, True, True, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            body.set_border_width(14)
            root.pack_start(body, True, True, 0)

            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            btn_open = Gtk.Button(label="Abrir archivo...")
            btn_open.connect("clicked", self._on_open)
            bar.pack_start(btn_open, False, False, 0)

            btn_new = Gtk.Button(label="Crear comprimido...")
            btn_new.connect("clicked", self._on_create)
            bar.pack_start(btn_new, False, False, 0)

            self.btn_ext_here = Gtk.Button(label="Extraer aquí")
            self.btn_ext_here.set_sensitive(False)
            self.btn_ext_here.connect("clicked", self._on_extract_here)
            bar.pack_end(self.btn_ext_here, False, False, 0)

            self.btn_ext_to = Gtk.Button(label="Extraer en...")
            self.btn_ext_to.get_style_context().add_class("sos-primary")
            self.btn_ext_to.set_sensitive(False)
            self.btn_ext_to.connect("clicked", self._on_extract_to)
            bar.pack_end(self.btn_ext_to, False, False, 0)

            body.pack_start(bar, False, False, 0)

            self.store = Gtk.ListStore(str, str, str, int)
            self.tv = Gtk.TreeView(model=self.store)
            for title, idx, sort_idx, w in [
                ("Ruta dentro del archivo", 0, 0, 440),
                ("Tipo", 2, 2, 90),
                ("Tamaño", 1, 3, 110),
            ]:
                r = Gtk.CellRendererText()
                if idx == 0:
                    r.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
                c = Gtk.TreeViewColumn(title, r, text=idx)
                c.set_resizable(True)
                c.set_min_width(w)
                c.set_sort_column_id(sort_idx)
                self.tv.append_column(c)

            sc = Gtk.ScrolledWindow()
            sc.add(self.tv)
            body.pack_start(sc, True, True, 0)

            self.status_lbl = Gtk.Label(label="Selecciona 'Abrir archivo...' o crea un nuevo .zip / .tar.xz.")
            self.status_lbl.set_xalign(0)
            self.status_lbl.get_style_context().add_class("sos-sub")
            body.pack_start(self.status_lbl, False, False, 0)

        def _on_open(self, _btn):
            dlg = Gtk.FileChooserDialog(title="Abrir comprimido", parent=self, action=Gtk.FileChooserAction.OPEN)
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Abrir", Gtk.ResponseType.ACCEPT)
            flt = Gtk.FileFilter()
            flt.set_name("Archivos comprimidos (.zip, .tar.gz, .tar.xz, .tar.bz2, .tar.zst)")
            for pat in ("*.zip", "*.tar", "*.tar.gz", "*.tgz", "*.tar.xz", "*.txz", "*.tar.bz2", "*.tbz2", "*.tar.zst"):
                flt.add_pattern(pat)
            dlg.add_filter(flt)
            if dlg.run() == Gtk.ResponseType.ACCEPT and dlg.get_filename():
                self.open_archive(Path(dlg.get_filename()).resolve())
            dlg.destroy()

        def open_archive(self, path: Path):
            try:
                entries = inspect_archive(path)
            except Exception as exc:
                self.status_lbl.set_text(f"Error leyendo {path.name}: {exc}")
                return

            self._current_archive = path
            self.store.clear()
            tot_bytes = 0
            for name, sz, kind in entries:
                tot_bytes += sz
                self.store.append([name, human_size(sz), kind, sz])

            self.lbl_title.set_text(path.name)
            self.lbl_sub.set_text(str(path.parent))
            self.btn_ext_here.set_sensitive(True)
            self.btn_ext_to.set_sensitive(True)
            self.status_lbl.set_text(
                f"{len(entries)} elementos · Tamaño descomprimido: {human_size(tot_bytes)} · Comprimido: {human_size(path.stat().st_size)}"
            )

        def _on_extract_here(self, _btn):
            if not self._current_archive:
                return
            stem = re.sub(r"\.(tar\.(gz|xz|bz2|zst)|tgz|txz|tbz2|zip|tar)$", "", self._current_archive.name, flags=re.I)
            dst = self._current_archive.parent / (stem or (self._current_archive.stem + "_extraido"))
            self._run_extract(dst)

        def _on_extract_to(self, _btn):
            if not self._current_archive:
                return
            dlg = Gtk.FileChooserDialog(
                title="Seleccionar carpeta de destino",
                parent=self,
                action=Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Extraer aquí", Gtk.ResponseType.ACCEPT)
            dlg.set_current_folder(str(self._current_archive.parent))
            if dlg.run() == Gtk.ResponseType.ACCEPT and dlg.get_filename():
                dst = Path(dlg.get_filename())
                dlg.destroy()
                self._run_extract(dst)
            else:
                dlg.destroy()

        def _run_extract(self, dst: Path):
            arc = self._current_archive
            if not arc:
                return
            self.status_lbl.set_text(f"Extrayendo en {dst} ...")
            self.btn_ext_here.set_sensitive(False)
            self.btn_ext_to.set_sensitive(False)

            def worker():
                try:
                    extract_archive_safe(arc, dst)
                    msg = f"Extraído correctamente en: {dst}"
                except Exception as exc:
                    msg = f"Error al extraer: {exc}"
                GLib.idle_add(self._finish_op, msg)

            threading.Thread(target=worker, daemon=True).start()

        def _finish_op(self, msg: str, reopen: Path | None = None):
            self.status_lbl.set_text(msg)
            if self._current_archive:
                self.btn_ext_here.set_sensitive(True)
                self.btn_ext_to.set_sensitive(True)
            if reopen and reopen.is_file():
                self.open_archive(reopen)
            return False

        def _on_create(self, _btn):
            dlg = Gtk.FileChooserDialog(
                title="Selecciona carpeta o archivo a comprimir",
                parent=self,
                action=Gtk.FileChooserAction.OPEN,
            )
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Siguiente", Gtk.ResponseType.ACCEPT)
            dlg.set_select_multiple(True)
            if dlg.run() != Gtk.ResponseType.ACCEPT:
                dlg.destroy()
                return
            srcs = [Path(f) for f in dlg.get_filenames()]
            dlg.destroy()
            if not srcs:
                return

            sv = Gtk.FileChooserDialog(title="Guardar nuevo comprimido", parent=self, action=Gtk.FileChooserAction.SAVE)
            sv.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Comprimir", Gtk.ResponseType.ACCEPT)
            sv.set_do_overwrite_confirmation(True)
            sv.set_current_folder(str(srcs[0].parent))

            fmt_combo = Gtk.ComboBoxText()
            fmt_combo.append("zip", "Formato .zip (compatible universal)")
            fmt_combo.append("tar.gz", "Formato .tar.gz (rápido Linux)")
            fmt_combo.append("tar.xz", "Formato .tar.xz (máxima compresión)")
            fmt_combo.set_active_id("zip")
            sv.set_extra_widget(fmt_combo)
            sv.set_current_name(f"{srcs[0].stem}.zip")

            if sv.run() == Gtk.ResponseType.ACCEPT and sv.get_filename():
                fmt = fmt_combo.get_active_id() or "zip"
                out_p = Path(sv.get_filename())
                if not out_p.name.lower().endswith(f".{fmt}"):
                    out_p = out_p.with_name(out_p.name + f".{fmt}")
                sv.destroy()
                self.status_lbl.set_text(f"Comprimiendo {out_p.name} ...")

                def worker():
                    try:
                        create_archive(srcs, out_p, fmt)
                        GLib.idle_add(self._finish_op, f"Creado correctamente: {out_p}", out_p)
                    except Exception as exc:
                        GLib.idle_add(self._finish_op, f"Error comprimiendo: {exc}", None)

                threading.Thread(target=worker, daemon=True).start()
            else:
                sv.destroy()

    win = SosArchiveWindow(initial_archive)
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Gestor de Comprimidos")
    ap.add_argument("archive", nargs="?", help="Archivo comprimido a abrir")
    ap.add_argument("--extract-here", action="store_true", help="Extraer directamente en la misma carpeta")
    args = ap.parse_args()

    arc = Path(args.archive).resolve() if args.archive else None
    if args.extract_here and arc and arc.is_file():
        stem = re.sub(r"\.(tar\.(gz|xz|bz2|zst)|tgz|txz|tbz2|zip|tar)$", "", arc.name, flags=re.I)
        dst = arc.parent / (stem or (arc.stem + "_extraido"))
        extract_archive_safe(arc, dst)
        print(f"[OK] Extraído en {dst}")
        return

    run_gui(arc)


if __name__ == "__main__":
    main()
