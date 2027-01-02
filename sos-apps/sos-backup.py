#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Copias de Seguridad Soberanas (sos-backup)
Snapshots fechados de la carpeta personal hacia memorias USB (/media) o discos externos,
con validación estricta anti-recursión/symlinks, soporte FAT32/exFAT/EXT4 y restauración guiada.
"""

import argparse
import datetime
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import threading
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

DEFAULT_EXCLUDES = [
    ".cache",
    ".local/share/Trash",
    ".local/share/flatpak/repo/tmp",
    "__pycache__",
    "*.pyc",
]

FORBIDDEN_DEST_ROOTS = {"/", "/bin", "/sbin", "/usr", "/etc", "/boot", "/dev", "/proc", "/sys", "/run"}
POSIX_FS_TYPES = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs"}


def discover_usb_targets(media_root: Path = Path("/media")) -> list[tuple[str, str]]:
    """Descubre unidades USB montadas en /media/<usuario>/<etiqueta>."""
    found = []
    if not media_root.is_dir():
        return found
    for user_dir in sorted(media_root.iterdir()):
        if not user_dir.is_dir() or user_dir.is_symlink():
            continue
        for mpt in sorted(user_dir.iterdir()):
            if mpt.is_dir() and not mpt.is_symlink():
                try:
                    du = shutil.disk_usage(mpt)
                    free_gib = du.free / (1024 ** 3)
                    found.append((str(mpt), f"USB: {mpt.name} ({free_gib:.1f} GiB libres)"))
                except OSError:
                    found.append((str(mpt), f"USB: {mpt.name}"))
    return found


def detect_fs_type(target_dir: Path, mounts_file: Path = Path("/proc/mounts")) -> str:
    best_mp = ""
    best_fs = ""
    real_t = os.path.realpath(target_dir)
    if mounts_file.is_file():
        try:
            for ln in mounts_file.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split()
                if len(parts) >= 3:
                    mp = parts[1].replace("\\040", " ")
                    if real_t == mp or real_t.startswith(mp.rstrip("/") + "/"):
                        if len(mp) >= len(best_mp):
                            best_mp = mp
                            best_fs = parts[2]
        except OSError:
            pass
    return best_fs


def validate_backup_paths(src_dir: Path, dst_base: Path) -> tuple[Path, Path]:
    """Verifica que origen y destino sean directorios reales y que el destino no esté dentro del origen."""
    if src_dir.is_symlink() or not src_dir.is_dir():
        raise ValueError(f"El directorio origen no es válido o es un enlace simbólico: {src_dir}")
    if dst_base.exists() and dst_base.is_symlink():
        raise ValueError(f"El directorio destino no puede ser un enlace simbólico: {dst_base}")

    src_real = Path(os.path.realpath(src_dir))
    dst_real = Path(os.path.realpath(dst_base))

    if str(dst_real) in FORBIDDEN_DEST_ROOTS:
        raise ValueError(f"Destino del sistema no permitido para copias: {dst_real}")
    if dst_real == src_real or str(dst_real).startswith(str(src_real).rstrip("/") + "/"):
        raise ValueError("El destino de la copia no puede estar dentro de la propia carpeta respaldada.")
    return src_real, dst_real


def _count_tree_stats(root: Path) -> tuple[int, int]:
    files = 0
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                st = os.lstat(fp)
                if stat.S_ISREG(st.st_mode):
                    files += 1
                    total_bytes += st.st_size
            except OSError:
                pass
    return files, total_bytes


def _python_copy_filtered(src_root: Path, dst_data: Path, excludes: list[str], log_cb=None):
    import fnmatch
    dst_data.mkdir(parents=True, exist_ok=True)
    for dirpath, dirnames, filenames in os.walk(src_root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(src_root)
        rel_str = "" if str(rel_dir) == "." else str(rel_dir)

        kept_dirs = []
        for d in dirnames:
            d_rel = f"{rel_str}/{d}".lstrip("/")
            if os.path.islink(os.path.join(dirpath, d)):
                continue
            if any(fnmatch.fnmatch(d, pat) or fnmatch.fnmatch(d_rel, pat) for pat in excludes):
                continue
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        target_sub = dst_data / rel_dir
        target_sub.mkdir(parents=True, exist_ok=True)
        for fn in filenames:
            f_rel = f"{rel_str}/{fn}".lstrip("/")
            if any(fnmatch.fnmatch(fn, pat) or fnmatch.fnmatch(f_rel, pat) for pat in excludes):
                continue
            sp = Path(dirpath) / fn
            dp = target_sub / fn
            try:
                st = os.lstat(sp)
                if stat.S_ISREG(st.st_mode):
                    shutil.copy2(sp, dp)
            except OSError as exc:
                if log_cb:
                    log_cb(f"[WARN] Omitido {f_rel}: {exc}")


def list_snapshots(dst_base: Path) -> list[dict]:
    repo_dir = Path(dst_base) / "sos-backups"
    if not repo_dir.is_dir() or repo_dir.is_symlink():
        return []
    snaps = []
    for entry in sorted(repo_dir.iterdir(), reverse=True):
        if not entry.is_dir() or entry.is_symlink():
            continue
        mf = entry / "manifest.json"
        if not mf.is_file() or mf.is_symlink():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
            if isinstance(data, dict) and (entry / "data").is_dir():
                data["path"] = str(entry)
                data["id"] = entry.name
                snaps.append(data)
        except Exception:
            continue
    return snaps


def create_snapshot(
    src_dir: Path,
    dst_base: Path,
    excludes: list[str] | None = None,
    log_cb=None,
) -> dict:
    src_real, dst_real = validate_backup_paths(src_dir, dst_base)
    excl = list(DEFAULT_EXCLUDES if excludes is None else excludes)
    repo_dir = dst_real / "sos-backups"
    repo_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.datetime.now()
    base_id = now.strftime("snapshot-%Y%m%d-%H%M%S")
    snap_dir = repo_dir / base_id
    seq = 1
    while snap_dir.exists():
        seq += 1
        snap_dir = repo_dir / f"{base_id}-{seq}"

    data_dir = snap_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    fstype = detect_fs_type(repo_dir)
    is_posix = fstype in POSIX_FS_TYPES or fstype == ""

    prev_snaps = list_snapshots(dst_real)
    rsync_bin = shutil.which("rsync")
    if rsync_bin:
        flags = ["-a", "--safe-links"] if is_posix else ["-rt", "--modify-window=2", "--no-links"]
        cmd = [rsync_bin] + flags
        for pat in excl:
            cmd.append(f"--exclude={pat}")
        if is_posix and prev_snaps:
            prev_data = Path(prev_snaps[0]["path"]) / "data"
            if prev_data.is_dir():
                cmd.append(f"--link-dest={prev_data}")
        cmd += [str(src_real) + "/", str(data_dir) + "/"]
        if log_cb:
            log_cb(f"==> Ejecutando rsync sobre FS '{fstype or 'auto'}'...")
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode not in (0, 23, 24):
            raise RuntimeError(f"rsync devolvió código {proc.returncode}: {(proc.stdout or '').strip()}")
    else:
        if log_cb:
            log_cb("==> Copiando árbol con motor nativo Python...")
        _python_copy_filtered(src_real, data_dir, excl, log_cb=log_cb)

    files_count, size_bytes = _count_tree_stats(data_dir)
    manifest = {
        "id": snap_dir.name,
        "created_at": now.isoformat(timespec="seconds"),
        "hostname": socket.gethostname(),
        "user": os.environ.get("USER") or "sos",
        "source": str(src_real),
        "files_count": files_count,
        "size_bytes": size_bytes,
        "excludes": excl,
    }
    (snap_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    manifest["path"] = str(snap_dir)
    if log_cb:
        log_cb(f"[OK] Snapshot {snap_dir.name} completado ({files_count} archivos, {size_bytes / (1024 * 1024):.1f} MiB).")
    return manifest


def _assert_no_symlink_escape(tree_root: Path):
    root_real = os.path.realpath(tree_root)
    for dirpath, dirnames, filenames in os.walk(tree_root, followlinks=False):
        for entry in list(dirnames) + list(filenames):
            p = os.path.join(dirpath, entry)
            if os.path.islink(p):
                resolved = os.path.realpath(p)
                if not (resolved == root_real or resolved.startswith(root_real + os.sep)):
                    raise RuntimeError(f"Symlink fuera del snapshot bloqueado por seguridad: {p}")


def restore_snapshot(snap_dir: Path, target_dir: Path, log_cb=None) -> int:
    snap_path = Path(snap_dir)
    if snap_path.is_symlink() or not (snap_path / "manifest.json").is_file():
        raise ValueError(f"Snapshot inválido: {snap_dir}")
    data_dir = snap_path / "data"
    if not data_dir.is_dir() or data_dir.is_symlink():
        raise ValueError("El snapshot no contiene directorio 'data/' válido.")
    if target_dir.exists() and target_dir.is_symlink():
        raise ValueError(f"El destino de restauración no puede ser un symlink: {target_dir}")

    _assert_no_symlink_escape(data_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_real = Path(os.path.realpath(target_dir))
    if str(target_real) in FORBIDDEN_DEST_ROOTS:
        raise ValueError(f"Restauración directa sobre raíz crítica bloqueada: {target_real}")

    rsync_bin = shutil.which("rsync")
    restored = 0
    if rsync_bin:
        cmd = [rsync_bin, "-rt", "--safe-links", str(data_dir) + "/", str(target_real) + "/"]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"Error restaurando con rsync ({proc.returncode}): {proc.stdout}")
        restored, _ = _count_tree_stats(data_dir)
    else:
        for dirpath, _dirnames, filenames in os.walk(data_dir, followlinks=False):
            rel = Path(dirpath).relative_to(data_dir)
            out_sub = target_real / rel
            out_sub.mkdir(parents=True, exist_ok=True)
            for fn in filenames:
                sp = Path(dirpath) / fn
                st = os.lstat(sp)
                if stat.S_ISREG(st.st_mode):
                    shutil.copy2(sp, out_sub / fn)
                    restored += 1

    if log_cb:
        log_cb(f"[OK] Restaurados {restored} archivos en {target_real}.")
    return restored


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
    button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
    treeview.view { background-color: #101722; color: #e2e8f0; font-size: 12px; }
    treeview.view:selected { background-color: #15a6f0; color: #ffffff; }
    textview, textview text { background-color: #0b1016; color: #cbd5e1; font-family: monospace; font-size: 11px; }
    """

    class BackupWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Copias de Seguridad — MyKOS SOS")
            self.set_default_size(780, 560)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-backup.png", "/usr/share/pixmaps/mykos-sos.png"):
                if Path(ico).exists():
                    try:
                        self.set_icon_from_file(ico)
                        break
                    except Exception:
                        pass
            self._busy = False
            self.GLib = GLib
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
            t = Gtk.Label(label="Copias de Seguridad MyKOS SOS")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label="Snapshots locales en memorias USB o discos externos · Restauración guiada 100% offline")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            tb.pack_start(t, False, False, 0)
            tb.pack_start(s, False, False, 0)
            hdr.pack_start(tb, True, True, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            body.set_border_width(14)
            root.pack_start(body, True, True, 0)

            cfg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            cfg_card.get_style_context().add_class("sos-card")

            row_src = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl_s = Gtk.Label(label="Carpeta a respaldar:")
            lbl_s.set_size_request(155, -1)
            lbl_s.set_xalign(0)
            self.src_entry = Gtk.Entry()
            self.src_entry.set_text(str(Path.home()))
            btn_src = Gtk.Button(label="Elegir...")
            btn_src.connect("clicked", self._choose_dir, self.src_entry)
            row_src.pack_start(lbl_s, False, False, 0)
            row_src.pack_start(self.src_entry, True, True, 0)
            row_src.pack_start(btn_src, False, False, 0)
            cfg_card.pack_start(row_src, False, False, 0)

            row_dst = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl_d = Gtk.Label(label="Unidad USB / Destino:")
            lbl_d.set_size_request(155, -1)
            lbl_d.set_xalign(0)
            self.dst_combo = Gtk.ComboBoxText()
            self.dst_combo.connect("changed", self._on_usb_selected)
            self.dst_entry = Gtk.Entry()
            self.dst_entry.set_placeholder_text("Selecciona USB o carpeta externa...")
            self.dst_entry.connect("activate", lambda *_: self.refresh_snapshots())
            btn_dst = Gtk.Button(label="Carpeta...")
            btn_dst.connect("clicked", self._choose_dst)
            btn_usb = Gtk.Button(label="Detectar USB")
            btn_usb.connect("clicked", lambda *_: self.populate_usb())
            row_dst.pack_start(lbl_d, False, False, 0)
            row_dst.pack_start(self.dst_combo, False, False, 0)
            row_dst.pack_start(self.dst_entry, True, True, 0)
            row_dst.pack_start(btn_dst, False, False, 0)
            row_dst.pack_start(btn_usb, False, False, 0)
            cfg_card.pack_start(row_dst, False, False, 0)
            body.pack_start(cfg_card, False, False, 0)

            # Tabla de snapshots
            self.store = Gtk.ListStore(str, str, str, str, str, str)
            self.tv = Gtk.TreeView(model=self.store)
            for title, idx, w in [
                ("Snapshot", 0, 190),
                ("Fecha", 1, 150),
                ("Equipo / Usuario", 2, 140),
                ("Archivos", 3, 85),
                ("Tamaño", 4, 95),
            ]:
                r = Gtk.CellRendererText()
                c = Gtk.TreeViewColumn(title, r, text=idx)
                c.set_min_width(w)
                c.set_resizable(True)
                self.tv.append_column(c)
            sc = Gtk.ScrolledWindow()
            sc.set_size_request(-1, 175)
            sc.add(self.tv)
            body.pack_start(sc, True, True, 0)

            log_sc = Gtk.ScrolledWindow()
            log_sc.set_size_request(-1, 95)
            self.log_tv = Gtk.TextView()
            self.log_tv.set_editable(False)
            self.log_buf = self.log_tv.get_buffer()
            log_sc.add(self.log_tv)
            body.pack_start(log_sc, False, False, 0)

            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status_lbl = Gtk.Label(label="Conecta una memoria USB o elige carpeta externa.")
            self.status_lbl.set_xalign(0)
            foot.pack_start(self.status_lbl, True, True, 0)

            self.btn_refresh = Gtk.Button(label="Actualizar lista")
            self.btn_refresh.connect("clicked", lambda *_: self.refresh_snapshots())
            foot.pack_start(self.btn_refresh, False, False, 0)

            self.btn_restore = Gtk.Button(label="Restaurar seleccionada...")
            self.btn_restore.connect("clicked", self.on_restore)
            foot.pack_start(self.btn_restore, False, False, 0)

            self.btn_create = Gtk.Button(label="Crear copia ahora")
            self.btn_create.get_style_context().add_class("sos-primary")
            self.btn_create.connect("clicked", self.on_create)
            foot.pack_end(self.btn_create, False, False, 0)
            body.pack_start(foot, False, False, 0)

            self.populate_usb()

        def log(self, msg: str):
            def ui():
                self.log_buf.insert(self.log_buf.get_end_iter(), msg + "\n")
            self.GLib.idle_add(ui)

        def _choose_dir(self, _btn, entry):
            dlg = self.Gtk.FileChooserDialog(
                title="Seleccionar carpeta",
                parent=self,
                action=self.Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dlg.add_buttons("Cancelar", self.Gtk.ResponseType.CANCEL, "Seleccionar", self.Gtk.ResponseType.OK)
            if dlg.run() == self.Gtk.ResponseType.OK and dlg.get_filename():
                entry.set_text(dlg.get_filename())
            dlg.destroy()

        def _choose_dst(self, btn):
            self._choose_dir(btn, self.dst_entry)
            self.refresh_snapshots()

        def populate_usb(self):
            self.dst_combo.remove_all()
            targets = discover_usb_targets()
            for path_s, label in targets:
                self.dst_combo.append(path_s, label)
            if targets:
                self.dst_combo.set_active(0)
            else:
                self.refresh_snapshots()

        def _on_usb_selected(self, combo):
            aid = combo.get_active_id()
            if aid:
                self.dst_entry.set_text(aid)
                self.refresh_snapshots()

        def refresh_snapshots(self):
            self.store.clear()
            dst_txt = self.dst_entry.get_text().strip()
            if not dst_txt or not Path(dst_txt).is_dir():
                return
            snaps = list_snapshots(Path(dst_txt))
            for s in snaps:
                mb = float(s.get("size_bytes", 0)) / (1024 * 1024)
                self.store.append([
                    str(s.get("id", "")),
                    str(s.get("created_at", "")).replace("T", " "),
                    f"{s.get('user', '')}@{s.get('hostname', '')}",
                    str(s.get("files_count", 0)),
                    f"{mb:.1f} MiB",
                    str(s.get("path", "")),
                ])
            self.status_lbl.set_text(f"{len(snaps)} copias encontradas en {dst_txt}")

        def _set_busy(self, busy: bool, txt: str):
            self._busy = busy
            def ui():
                self.btn_create.set_sensitive(not busy)
                self.btn_restore.set_sensitive(not busy)
                self.btn_refresh.set_sensitive(not busy)
                self.status_lbl.set_text(txt)
            self.GLib.idle_add(ui)

        def on_create(self, _btn):
            if self._busy:
                return
            src = Path(self.src_entry.get_text().strip())
            dst_txt = self.dst_entry.get_text().strip()
            if not dst_txt:
                self.status_lbl.set_text("Elige primero una memoria USB o carpeta externa destino.")
                return
            dst = Path(dst_txt)
            self._set_busy(True, "Creando snapshot de seguridad...")

            def worker():
                try:
                    mf = create_snapshot(src, dst, log_cb=self.log)
                    self._set_busy(False, f"Copia completada: {mf['id']}")
                    self.GLib.idle_add(self.refresh_snapshots)
                except Exception as exc:
                    self.log(f"[ERROR] {exc}")
                    self._set_busy(False, f"Error: {exc}")

            threading.Thread(target=worker, daemon=True).start()

        def on_restore(self, _btn):
            if self._busy:
                return
            model, it = self.tv.get_selection().get_selected()
            if not model or not it:
                self.status_lbl.set_text("Selecciona primero un snapshot de la tabla.")
                return
            snap_id, snap_path = model[it][0], model[it][5]
            dlg = self.Gtk.FileChooserDialog(
                title=f"Elegir carpeta donde restaurar {snap_id}",
                parent=self,
                action=self.Gtk.FileChooserAction.SELECT_FOLDER,
            )
            dlg.add_buttons("Cancelar", self.Gtk.ResponseType.CANCEL, "Restaurar aquí", self.Gtk.ResponseType.OK)
            dlg.set_current_folder(str(Path.home()))
            target = dlg.get_filename() if dlg.run() == self.Gtk.ResponseType.OK else None
            dlg.destroy()
            if not target:
                return

            self._set_busy(True, f"Restaurando {snap_id}...")

            def worker():
                try:
                    n = restore_snapshot(Path(snap_path), Path(target), log_cb=self.log)
                    self._set_busy(False, f"Restauración completada ({n} archivos en {target}).")
                except Exception as exc:
                    self.log(f"[ERROR] {exc}")
                    self._set_busy(False, f"Error al restaurar: {exc}")

            threading.Thread(target=worker, daemon=True).start()

    win = BackupWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Copias de Seguridad Soberanas")
    sub = ap.add_subparsers(dest="cmd")
    p_list = sub.add_parser("list")
    p_list.add_argument("dest")
    p_create = sub.add_parser("create")
    p_create.add_argument("dest")
    p_create.add_argument("--source", default=str(Path.home()))
    p_rest = sub.add_parser("restore")
    p_rest.add_argument("snapshot_dir")
    p_rest.add_argument("target_dir")
    args = ap.parse_args()

    if args.cmd == "list":
        for s in list_snapshots(Path(args.dest)):
            print(f"{s['id']}\t{s.get('created_at')}\t{s.get('files_count')} files\t{s.get('path')}")
        return
    if args.cmd == "create":
        create_snapshot(Path(args.source), Path(args.dest), log_cb=print)
        return
    if args.cmd == "restore":
        restore_snapshot(Path(args.snapshot_dir), Path(args.target_dir), log_cb=print)
        return
    run_gui()


if __name__ == "__main__":
    main()
