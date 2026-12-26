#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Instalador Nativo de Paquetes .deb (sos-deb)
Adaptado específicamente para Linux From Scratch (MyKOS SOS):
- Inspecciona cualquier paquete .deb (control + data.tar.{gz,xz,zst,bz2}) con doble clic desde Thunar.
- Verifica compatibilidad de arquitectura (amd64 / all) y comprueba librerías ELF requeridas (ldd) antes de instalar.
- Respeta la topología LFS (/bin -> usr/bin, /sbin -> usr/sbin, /lib -> usr/lib) sin romper enlaces base del sistema,
  y activa automáticamente /usr/lib/x86_64-linux-gnu en /etc/ld.so.conf.d/multiarch.conf + ldconfig.
- Registra cada paquete en /var/lib/sos-deb/packages/<pkg>.json para desinstalarlo limpiamente con 1 clic.
"""

import argparse
import contextlib
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

DB_DIR = Path("/var/lib/sos-deb/packages")

CSS = b"""
window { background-color: #0e141c; color: #e6edf3; }
.sos-hdr {
    background: linear-gradient(135deg, rgba(21, 166, 240, 0.25), rgba(15, 23, 42, 0.94));
    border-bottom: 1px solid rgba(255, 255, 255, 0.09);
    padding: 14px 18px;
}
.sos-title { font-size: 17px; font-weight: 800; color: #ffffff; }
.sos-sub { font-size: 11.5px; color: #94a3b8; }
.sos-card {
    background-color: #151f2c;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
    padding: 12px 14px;
}
.sos-pkg-name { font-size: 16px; font-weight: 800; color: #38bdf8; }
.sos-meta { font-size: 12px; color: #cbd5e1; }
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
button.sos-danger { background-color: #dc2626; color: #ffffff; border: none; font-weight: 700; }
notebook header { background-color: #121a24; border-bottom: 1px solid rgba(255,255,255,0.08); }
notebook tab { padding: 7px 16px; color: #94a3b8; font-weight: 700; }
notebook tab:checked { color: #38bdf8; border-bottom: 2px solid #15a6f0; }
textview, textview text {
    background-color: #0b1016;
    color: #cbd5e1;
    font-family: monospace;
    font-size: 11.5px;
}
treeview.view { background-color: #101722; color: #e2e8f0; font-size: 12px; }
treeview.view:selected { background-color: #15a6f0; color: #ffffff; }
"""


def _strip_dot_slash(path_str: str) -> str:
    s = path_str
    while s.startswith("./"):
        s = s[2:]
    return "" if s == "." else s


def _extract_deb_ar(deb_path: Path, dst_dir: Path) -> tuple[Path, Path]:
    """Extrae control.tar.* y data.tar.* leyendo directamente la estructura binaria Unix ar (!<arch>) del .deb."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    ctrl_tar: Path | None = None
    data_tar: Path | None = None

    with deb_path.open("rb") as fh:
        if fh.read(8) != b"!<arch>\n":
            raise RuntimeError("El archivo no tiene firma binaria Debian ar (!<arch>).")

        while True:
            hdr = fh.read(60)
            if not hdr:
                break
            if len(hdr) != 60 or hdr[58:60] != b"`\n":
                raise RuntimeError("Cabecera binaria ar corrupta en paquete .deb.")

            raw_name = hdr[0:16].decode("ascii", errors="replace").strip()
            name = raw_name[:-1] if raw_name.endswith("/") else raw_name
            try:
                size = int(hdr[48:58].decode("ascii").strip())
            except ValueError as exc:
                raise RuntimeError("Tamaño de miembro ar inválido en paquete .deb.") from exc

            if size < 0 or not name or "/" in name or "\\" in name or ".." in name:
                raise RuntimeError(f"Nombre o tamaño de miembro ar inseguro en .deb: {raw_name!r}")

            if name.startswith(("control.tar", "data.tar")):
                out_file = dst_dir / name
                rem = size
                with out_file.open("wb") as out_fh:
                    while rem > 0:
                        chunk = fh.read(min(65536, rem))
                        if not chunk:
                            raise RuntimeError("Fin de archivo inesperado leyendo miembro ar del .deb.")
                        out_fh.write(chunk)
                        rem -= len(chunk)
                if name.startswith("control.tar"):
                    ctrl_tar = out_file
                elif name.startswith("data.tar"):
                    data_tar = out_file
            else:
                fh.seek(size, os.SEEK_CUR)

            if size % 2 == 1:
                fh.read(1)

    if not ctrl_tar or not data_tar:
        raise RuntimeError("El archivo no es un paquete Debian (.deb) válido (faltan control.tar o data.tar).")
    return ctrl_tar, data_tar


@contextlib.contextmanager
def _open_deb_tar(tar_file: Path):
    """Abre cualquier miembro tar de un .deb (incluyendo .tar.zst vía stream zstd -dc) como objeto binario tarfile.TarFile."""
    nm = tar_file.name.lower()
    if nm.endswith((".tar.zst", ".tzst")):
        with tempfile.NamedTemporaryFile(prefix="sos-deb-zst-", suffix=".tar") as tmp_fh:
            subprocess.run(
                ["zstd", "-dc", "--", str(tar_file)],
                stdout=tmp_fh,
                stderr=subprocess.PIPE,
                check=True,
            )
            tmp_fh.flush()
            tmp_fh.seek(0)
            with tarfile.open(fileobj=tmp_fh, mode="r:") as tf:
                yield tf
    else:
        with tarfile.open(tar_file, mode="r:*") as tf:
            yield tf


def _audit_deb_tar_members(members: list[tarfile.TarInfo]):
    """Audita estructuras binarias TarInfo directamente (sin parsear texto de tar -tvf)."""
    seen_symlinks: set[str] = set()
    for m in members:
        raw_entry = m.name
        if m.isdev() or m.ischr() or m.isblk() or m.isfifo():
            raise RuntimeError(f"Dispositivo especial o FIFO no permitido en paquete .deb: {raw_entry}")
        if m.mode & 0o6000:
            raise RuntimeError(f"Binario setuid/setgid bloqueado por seguridad en paquete .deb: {raw_entry}")

        if raw_entry.startswith("/") or ".." in Path(raw_entry).parts:
            raise RuntimeError(f"Ruta fuera de raíz bloqueada en .deb: {raw_entry}")

        clean = _strip_dot_slash(raw_entry)
        cur = ""
        for comp in Path(clean).parts[:-1]:
            cur = f"{cur}/{comp}" if cur else comp
            if cur in seen_symlinks:
                raise RuntimeError(f"Ruta a través de directorio symlink bloqueada en .deb: {raw_entry}")

        if m.issym():
            if clean:
                seen_symlinks.add(clean.rstrip("/"))
            link_to = m.linkname
            if link_to.startswith("/"):
                if ".." in Path(link_to).parts:
                    raise RuntimeError(f"Symlink absoluto con '..' bloqueado en .deb: {raw_entry} -> {link_to}")
            else:
                resolved = os.path.normpath(os.path.join("/DEBROOT", os.path.dirname(clean), link_to))
                if not (resolved == "/DEBROOT" or resolved.startswith("/DEBROOT/")):
                    raise RuntimeError(f"Enlace escapando de la raíz del .deb bloqueado: {raw_entry} -> {link_to}")
        elif m.islnk():
            link_to = m.linkname
            if link_to.startswith("/") or ".." in Path(link_to).parts:
                raise RuntimeError(f"Hardlink fuera de raíz bloqueado en .deb: {raw_entry} -> {link_to}")
            lclean = _strip_dot_slash(link_to)
            lcur = ""
            for comp in Path(lclean).parts[:-1]:
                lcur = f"{lcur}/{comp}" if lcur else comp
                if lcur in seen_symlinks:
                    raise RuntimeError(f"Hardlink a través de symlink bloqueado en .deb: {raw_entry} -> {link_to}")
            resolved = os.path.normpath(os.path.join("/DEBROOT", lclean))
            if not (resolved == "/DEBROOT" or resolved.startswith("/DEBROOT/")):
                raise RuntimeError(f"Hardlink escapando de la raíz del .deb bloqueado: {raw_entry} -> {link_to}")


def _audit_deb_tar(tar_file: Path):
    """Audita el contenido del tar de un .deb leyendo directamente cabeceras binarias TarInfo."""
    with _open_deb_tar(tar_file) as tf:
        _audit_deb_tar_members(tf.getmembers())


def _extract_tar_member(tar_file: Path, dst_dir: Path):
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_real = os.path.realpath(dst_dir)
    uid = os.geteuid()
    gid = os.getegid()

    with _open_deb_tar(tar_file) as tf:
        members = tf.getmembers()
        _audit_deb_tar_members(members)
        for m in members:
            clean = _strip_dot_slash(m.name)
            if not clean:
                continue
            target = os.path.normpath(os.path.join(dst_real, clean))
            if not (target == dst_real or target.startswith(dst_real + os.sep)):
                raise RuntimeError(f"Ruta fuera de destino bloqueada en .deb: {m.name}")
            cur = Path(dst_real)
            for part in Path(clean).parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise RuntimeError(f"Extracción a través de directorio symlink bloqueada en .deb: {m.name}")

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


def parse_control_text(txt: str) -> dict:
    fields = {}
    cur_key = None
    for line in txt.splitlines():
        if not line.strip():
            continue
        if line[0] in (" ", "\t") and cur_key:
            fields[cur_key] += "\n" + line.strip()
        elif ":" in line:
            k, v = line.split(":", 1)
            cur_key = k.strip()
            fields[cur_key] = v.strip()
    return fields


def inspect_deb(deb_path: Path) -> dict:
    if not deb_path.is_file():
        raise FileNotFoundError(f"No existe el archivo: {deb_path}")

    with tempfile.TemporaryDirectory(prefix="sos-deb-inspect-") as td:
        tmp = Path(td)
        ctrl_tar, data_tar = _extract_deb_ar(deb_path, tmp)

        ctrl_dir = tmp / "ctrl"
        _extract_tar_member(ctrl_tar, ctrl_dir)
        ctrl_file = ctrl_dir / "control"
        meta = parse_control_text(ctrl_file.read_text(encoding="utf-8", errors="replace")) if ctrl_file.exists() else {}

        # Listar archivos y comprobar dependencias ELF reales en una extracción temporal rápida
        data_dir = tmp / "data"
        _extract_tar_member(data_tar, data_dir)

        files = []
        missing_libs = set()
        bundled_libs = {p.name for p in data_dir.rglob("*.so*")}

        for p in sorted(data_dir.rglob("*")):
            rel = "/" + str(p.relative_to(data_dir))
            if not p.is_dir() or p.is_symlink():
                files.append(rel)
            if p.is_file() and not p.is_symlink():
                try:
                    with p.open("rb") as fh:
                        magic = fh.read(4)
                    if magic == b"\x7fELF":
                        r = subprocess.run(["ldd", str(p)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
                        for ln in r.stdout.splitlines():
                            if "=> not found" in ln:
                                lib_name = ln.split("=>")[0].strip()
                                if lib_name not in bundled_libs:
                                    missing_libs.add(lib_name)
                except Exception:
                    pass

        return {
            "path": str(deb_path.resolve()),
            "package": meta.get("Package", deb_path.stem),
            "version": meta.get("Version", "1.0"),
            "arch": meta.get("Architecture", "amd64"),
            "maintainer": meta.get("Maintainer", "Desconocido"),
            "depends": meta.get("Depends", "Ninguna declarada"),
            "description": meta.get("Description", "Sin descripción."),
            "installed_size_kb": meta.get("Installed-Size", ""),
            "file_count": len(files),
            "files": files,
            "missing_libs": sorted(missing_libs),
        }


def _map_lfs_path(rel_parts: tuple[str, ...]) -> Path:
    """Respeta symlinks raíz de LFS (/bin->usr/bin, /sbin->usr/sbin, /lib->usr/lib) al copiar ficheros de un .deb."""
    if not rel_parts:
        return Path("/")
    top = rel_parts[0]
    root_top = Path("/") / top
    if root_top.is_symlink() and top in ("bin", "sbin", "lib", "lib64"):
        real_top = Path(os.path.realpath(root_top))
        return real_top.joinpath(*rel_parts[1:])
    return Path("/").joinpath(*rel_parts)


def install_deb_root(deb_path: Path, emit_log) -> int:
    if os.geteuid() != 0:
        emit_log("[ERROR] Se requieren permisos de root para instalar paquetes .deb.")
        return 1

    try:
        emit_log(f"==> Analizando paquete {deb_path.name}...")
        with tempfile.TemporaryDirectory(prefix="sos-deb-inst-") as td:
            tmp = Path(td)
            ctrl_tar, data_tar = _extract_deb_ar(deb_path, tmp)

            ctrl_dir = tmp / "ctrl"
            data_dir = tmp / "data"
            _extract_tar_member(ctrl_tar, ctrl_dir)
            _extract_tar_member(data_tar, data_dir)

            ctrl_file = ctrl_dir / "control"
            meta = parse_control_text(ctrl_file.read_text(encoding="utf-8", errors="replace")) if ctrl_file.exists() else {}
            pkg_name = re.sub(r"[^a-zA-Z0-9._+-]", "_", meta.get("Package", deb_path.stem))
            arch = meta.get("Architecture", "amd64")
            if arch not in ("amd64", "all", "x86_64"):
                raise RuntimeError(f"Arquitectura incompatible ({arch}); este equipo requiere amd64 o all.")

            # Si ya había una versión previa de este .deb instalada por sos-deb, limpiar sus archivos obsoletos después
            old_files = set()
            DB_DIR.mkdir(parents=True, exist_ok=True)
            rec_file = DB_DIR / f"{pkg_name}.json"
            if rec_file.is_file():
                try:
                    old_files = set(json.loads(rec_file.read_text(encoding="utf-8")).get("installed_files", []))
                except Exception:
                    pass

            emit_log(f"==> Instalando archivos de {pkg_name} ({meta.get('Version', '')})...")
            installed_files = []
            created_dirs = []

            for src in sorted(data_dir.rglob("*")):
                rel_parts = src.relative_to(data_dir).parts
                dst = _map_lfs_path(rel_parts)

                if src.is_dir() and not src.is_symlink():
                    if not dst.exists():
                        dst.mkdir(parents=True, exist_ok=True)
                        created_dirs.append(str(dst))
                    continue

                dst.parent.mkdir(parents=True, exist_ok=True)
                if src.is_symlink():
                    link_to = os.readlink(src)
                    tmp_l = dst.parent / f".sosdeb-{dst.name}"
                    tmp_l.unlink(missing_ok=True)
                    os.symlink(link_to, tmp_l)
                    os.replace(tmp_l, dst)
                else:
                    tmp_f = dst.parent / f".sosdeb-{dst.name}"
                    shutil.copy2(src, tmp_f)
                    os.replace(tmp_f, dst)
                installed_files.append(str(dst))

            # Limpiar archivos de una versión anterior que ya no existan en esta
            for stale in (old_files - set(installed_files)):
                sp = Path(stale)
                if sp.is_file() or sp.is_symlink():
                    try:
                        sp.unlink()
                    except OSError:
                        pass

            # Asegurar compatibilidad multiarch Debian/Ubuntu en el cargador dinámico de LFS
            if Path("/usr/lib/x86_64-linux-gnu").is_dir() or Path("/lib/x86_64-linux-gnu").is_dir():
                ld_conf_d = Path("/etc/ld.so.conf.d")
                ld_conf_d.mkdir(parents=True, exist_ok=True)
                (ld_conf_d / "debian-multiarch.conf").write_text(
                    "/usr/lib/x86_64-linux-gnu\n/usr/local/lib/x86_64-linux-gnu\n",
                    encoding="utf-8",
                )
            if shutil.which("ldconfig"):
                subprocess.run(["ldconfig"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Si el paquete instaló módulos del kernel (.ko) o reglas udev, actualizar índices y recargar hardware
            touched_kvers = {
                Path(f).parts[4]
                for f in installed_files
                if f.startswith("/usr/lib/modules/") and len(Path(f).parts) >= 6
            }
            if touched_kvers and shutil.which("depmod"):
                for kv in sorted(touched_kvers):
                    subprocess.run(["depmod", "-a", kv], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if any(f.startswith("/etc/udev/rules.d/") for f in installed_files) and shutil.which("udevadm"):
                subprocess.run(["udevadm", "control", "--reload-rules"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if (touched_kvers or "/usr/local/bin/sos-power-helper" in installed_files) and Path("/usr/local/bin/sos-power-helper").is_file():
                subprocess.run(["/usr/local/bin/sos-power-helper", "wifi-recover"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                subprocess.run(["/usr/local/bin/sos-power-helper", "usb-scan"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # Actualizar iconos y menú XFCE
            if shutil.which("gtk-update-icon-cache"):
                subprocess.run(["gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if shutil.which("update-desktop-database"):
                subprocess.run(["update-desktop-database", "/usr/share/applications"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            record = {
                "package": pkg_name,
                "version": meta.get("Version", "1.0"),
                "arch": arch,
                "description": meta.get("Description", "").splitlines()[0] if meta.get("Description") else "",
                "installed_at": datetime.datetime.now().isoformat(timespec="seconds"),
                "installed_files": installed_files,
                "created_dirs": created_dirs,
            }
            rec_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            os.sync()
            emit_log(f"[OK] Paquete '{pkg_name}' v{record['version']} instalado ({len(installed_files)} archivos).")
            return 0
    except Exception as exc:
        emit_log(f"[ERROR] Fallo instalando .deb: {exc}")
        return 1


def remove_deb_root(pkg_name: str, emit_log) -> int:
    if os.geteuid() != 0:
        emit_log("[ERROR] Se requieren permisos de root para desinstalar paquetes.")
        return 1

    rec_file = DB_DIR / f"{pkg_name}.json"
    if not rec_file.is_file():
        emit_log(f"[ERROR] El paquete '{pkg_name}' no figura en el registro de sos-deb.")
        return 1

    try:
        rec = json.loads(rec_file.read_text(encoding="utf-8"))
        removed = 0
        for fstr in reversed(rec.get("installed_files", [])):
            fp = Path(fstr)
            if fp.is_file() or fp.is_symlink():
                try:
                    fp.unlink()
                    removed += 1
                except OSError:
                    pass
        for dstr in sorted(rec.get("created_dirs", []), key=len, reverse=True):
            dp = Path(dstr)
            if dp.is_dir():
                try:
                    dp.rmdir()
                except OSError:
                    pass
        rec_file.unlink(missing_ok=True)
        if shutil.which("ldconfig"):
            subprocess.run(["ldconfig"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        emit_log(f"[OK] Paquete '{pkg_name}' desinstalado limpiamente ({removed} archivos eliminados).")
        return 0
    except Exception as exc:
        emit_log(f"[ERROR] No se pudo desinstalar '{pkg_name}': {exc}")
        return 1


def list_installed_debs() -> list[dict]:
    if not DB_DIR.is_dir():
        return []
    out = []
    for f in sorted(DB_DIR.glob("*.json")):
        try:
            out.append(json.loads(f.read_text(encoding="utf-8")))
        except Exception:
            pass
    return out


def run_gui(initial_deb: Path | None = None):
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    class SosDebWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Instalador de Paquetes .deb — MyKOS SOS")
            self.set_default_size(740, 550)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-deb.png", "/usr/share/pixmaps/sos-store.png"):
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

            self.Gtk = Gtk
            self.GLib = GLib
            self._current_deb: Path | None = None
            self._busy = False

            self._build_ui(Gtk)
            self._refresh_installed()
            if initial_deb and initial_deb.is_file():
                self.load_deb(initial_deb.resolve())

        def _build_ui(self, Gtk):
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            hdr.get_style_context().add_class("sos-hdr")
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            t = Gtk.Label(label="Instalador de Paquetes .deb — MyKOS SOS")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label=" Adaptador multiarch LFS + comprobador ELF (ldd) + desinstalador limpio")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            tbox.pack_start(t, False, False, 0)
            tbox.pack_start(s, False, False, 0)
            hdr.pack_start(tbox, True, True, 0)

            btn_open = Gtk.Button(label="Abrir paquete .deb...")
            btn_open.connect("clicked", self._on_open_deb)
            hdr.pack_end(btn_open, False, False, 0)
            root.pack_start(hdr, False, False, 0)

            self.nb = Gtk.Notebook()
            root.pack_start(self.nb, True, True, 0)

            # Pestaña 1: Instalar paquete .deb
            inst_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            inst_box.set_border_width(14)

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            card.get_style_context().add_class("sos-card")
            self.lbl_pkg = Gtk.Label(label="Ningún paquete .deb seleccionado")
            self.lbl_pkg.set_xalign(0)
            self.lbl_pkg.get_style_context().add_class("sos-pkg-name")
            self.lbl_meta = Gtk.Label(label="Haz clic en 'Abrir paquete .deb...' o haz doble clic en un .deb desde Archivos.")
            self.lbl_meta.set_xalign(0)
            self.lbl_meta.set_line_wrap(True)
            self.lbl_meta.get_style_context().add_class("sos-meta")
            card.pack_start(self.lbl_pkg, False, False, 0)
            card.pack_start(self.lbl_meta, False, False, 0)
            inst_box.pack_start(card, False, False, 0)

            sc = Gtk.ScrolledWindow()
            self.detail_tv = Gtk.TextView()
            self.detail_tv.set_editable(False)
            self.detail_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.detail_tv.set_left_margin(10)
            self.detail_tv.set_top_margin(8)
            self.detail_buf = self.detail_tv.get_buffer()
            sc.add(self.detail_tv)
            inst_box.pack_start(sc, True, True, 0)

            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status_lbl = Gtk.Label(label="Listo")
            self.status_lbl.set_xalign(0)
            self.status_lbl.get_style_context().add_class("sos-sub")
            foot.pack_start(self.status_lbl, True, True, 0)

            self.btn_install = Gtk.Button(label="Instalar paquete .deb")
            self.btn_install.get_style_context().add_class("sos-primary")
            self.btn_install.set_sensitive(False)
            self.btn_install.connect("clicked", self._on_install_clicked)
            foot.pack_end(self.btn_install, False, False, 0)
            inst_box.pack_start(foot, False, False, 0)

            self.nb.append_page(inst_box, Gtk.Label(label="Inspeccionar e Instalar"))

            # Pestaña 2: Paquetes .deb instalados
            man_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            man_box.set_border_width(14)

            self.inst_store = Gtk.ListStore(str, str, str, int, str)
            self.inst_tv = Gtk.TreeView(model=self.inst_store)
            for title, idx, w in [
                ("Paquete", 0, 180),
                ("Versión", 1, 110),
                ("Instalado el", 2, 155),
                ("Archivos", 3, 80),
                ("Descripción", 4, 220),
            ]:
                r = Gtk.CellRendererText()
                c = Gtk.TreeViewColumn(title, r, text=idx)
                c.set_resizable(True)
                c.set_min_width(w)
                self.inst_tv.append_column(c)

            isc = Gtk.ScrolledWindow()
            isc.add(self.inst_tv)
            man_box.pack_start(isc, True, True, 0)

            mfoot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            btn_ref = Gtk.Button(label="Actualizar lista")
            btn_ref.connect("clicked", lambda *_: self._refresh_installed())
            mfoot.pack_start(btn_ref, False, False, 0)

            btn_rm = Gtk.Button(label="Desinstalar paquete seleccionado")
            btn_rm.get_style_context().add_class("sos-danger")
            btn_rm.connect("clicked", self._on_remove_clicked)
            mfoot.pack_end(btn_rm, False, False, 0)
            man_box.pack_start(mfoot, False, False, 0)

            self.nb.append_page(man_box, Gtk.Label(label="Paquetes .deb Instalados"))

        def _on_open_deb(self, _btn):
            Gtk = self.Gtk
            dlg = Gtk.FileChooserDialog(title="Seleccionar paquete .deb", parent=self, action=Gtk.FileChooserAction.OPEN)
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Abrir", Gtk.ResponseType.ACCEPT)
            flt = Gtk.FileFilter()
            flt.set_name("Paquetes Debian (*.deb)")
            flt.add_pattern("*.deb")
            dlg.add_filter(flt)
            if dlg.run() == Gtk.ResponseType.ACCEPT and dlg.get_filename():
                self.load_deb(Path(dlg.get_filename()).resolve())
            dlg.destroy()

        def load_deb(self, path: Path):
            self.nb.set_current_page(0)
            self.status_lbl.set_text(f"Inspeccionando {path.name}...")
            self.btn_install.set_sensitive(False)

            def worker():
                try:
                    info = inspect_deb(path)
                    self.GLib.idle_add(self._show_deb_info, path, info)
                except Exception as exc:
                    self.GLib.idle_add(self.status_lbl.set_text, f"Error leyendo .deb: {exc}")

            threading.Thread(target=worker, daemon=True).start()

        def _show_deb_info(self, path: Path, info: dict):
            self._current_deb = path
            self.lbl_pkg.set_text(f"{info['package']}  v{info['version']}  ({info['arch']})")
            miss = info["missing_libs"]
            elf_msg = "✔ Todas las librerías dinámicas (.so) están disponibles en SOS" if not miss else (
                "⚠ Librerías no encontradas en el sistema: " + ", ".join(miss[:8])
            )
            self.lbl_meta.set_text(f"Mantenedor: {info['maintainer']}  ·  Archivos: {info['file_count']}\n{elf_msg}")

            sample_files = "\n".join("  " + f for f in info["files"][:120])
            if len(info["files"]) > 120:
                sample_files += f"\n  ... (+{len(info['files']) - 120} archivos más)"
            txt = (
                f"Descripción:\n{info['description']}\n\n"
                f"Dependencias declaradas (Debian):\n{info['depends']}\n\n"
                f"Verificación binaria ELF en MyKOS SOS:\n{elf_msg}\n\n"
                f"Contenido del paquete ({info['file_count']} rutas):\n{sample_files}\n"
            )
            self.detail_buf.set_text(txt)
            self.btn_install.set_sensitive(True)
            self.status_lbl.set_text(f"Listo para instalar: {path.name}")
            return False

        def _refresh_installed(self):
            self.inst_store.clear()
            for rec in list_installed_debs():
                self.inst_store.append([
                    rec.get("package", ""),
                    rec.get("version", ""),
                    rec.get("installed_at", ""),
                    len(rec.get("installed_files", [])),
                    rec.get("description", ""),
                ])

        def _ask_sudo(self) -> str | None:
            if os.geteuid() == 0:
                return ""
            if subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return ""
            Gtk = self.Gtk
            dlg = Gtk.Dialog(title="Autenticación sudo", transient_for=self, flags=Gtk.DialogFlags.MODAL)
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Autorizar", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.OK)
            box = dlg.get_content_area()
            box.set_spacing(8)
            box.set_border_width(14)
            box.pack_start(Gtk.Label(label="Introduce tu contraseña sudo para modificar paquetes del sistema:"), False, False, 0)
            ent = Gtk.Entry()
            ent.set_visibility(False)
            ent.set_activates_default(True)
            box.pack_start(ent, False, False, 0)
            dlg.show_all()
            resp = dlg.run()
            pw = ent.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK or not pw:
                return None
            if subprocess.run(["sudo", "-S", "-v"], input=pw + "\n", text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
                self.status_lbl.set_text("Contraseña sudo incorrecta.")
                return None
            return pw

        def _run_priv_cmd(self, cli_args: list[str]):
            pw = self._ask_sudo()
            if pw is None:
                return
            self.btn_install.set_sensitive(False)

            def worker():
                if os.geteuid() == 0:
                    cmd = [sys.executable, os.path.abspath(__file__), *cli_args]
                    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                else:
                    cmd = ["sudo", "-S", sys.executable, os.path.abspath(__file__), *cli_args]
                    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                    if pw:
                        p.stdin.write(pw + "\n")
                        p.stdin.flush()
                    p.stdin.close()

                lines = []
                for raw in p.stdout:
                    ln = raw.rstrip("\r\n")
                    if ln and not ln.startswith("[sudo]"):
                        lines.append(ln)
                        self.GLib.idle_add(self.status_lbl.set_text, ln)
                p.wait()
                self.GLib.idle_add(self._after_priv_op, "\n".join(lines))

            threading.Thread(target=worker, daemon=True).start()

        def _after_priv_op(self, log_txt: str):
            if log_txt:
                end = self.detail_buf.get_end_iter()
                self.detail_buf.insert(end, "\n" + "─" * 48 + "\n" + log_txt + "\n")
            if self._current_deb:
                self.btn_install.set_sensitive(True)
            self._refresh_installed()
            return False

        def _on_install_clicked(self, _btn):
            if not self._current_deb:
                return
            self._run_priv_cmd(["install", str(self._current_deb)])

        def _on_remove_clicked(self, _btn):
            model, it = self.inst_tv.get_selection().get_selected()
            if not model or not it:
                self.status_lbl.set_text("Selecciona un paquete instalado para desinstalarlo.")
                return
            pkg = model[it][0]
            self._run_priv_cmd(["remove", pkg])

    win = SosDebWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    ap = argparse.ArgumentParser(description="MyKOS SOS — Instalador Nativo de Paquetes .deb")
    ap.add_argument("action_or_file", nargs="?", help="Ruta a archivo .deb, o comando: install | remove | list | inspect")
    ap.add_argument("target", nargs="?", help="Archivo .deb o nombre del paquete")
    args = ap.parse_args()

    a1 = args.action_or_file
    if not a1:
        run_gui(None)
        return

    if a1 == "list":
        pkgs = list_installed_debs()
        if not pkgs:
            print("No hay paquetes .deb instalados mediante sos-deb.")
            return
        for r in pkgs:
            print(f"{r['package']:24s}  v{r['version']:14s}  ({len(r.get('installed_files', []))} archivos)  {r.get('description', '')}")
        return

    if a1 == "inspect" and args.target:
        info = inspect_deb(Path(args.target))
        print(f"Paquete     : {info['package']} v{info['version']} ({info['arch']})")
        print(f"Archivos    : {info['file_count']}")
        print(f"Libs faltan : {', '.join(info['missing_libs']) if info['missing_libs'] else 'Ninguna (OK)'}")
        print(f"Descripción : {info['description']}")
        return

    if a1 == "install" and args.target:
        sys.exit(install_deb_root(Path(args.target).resolve(), print))

    if a1 == "remove" and args.target:
        sys.exit(remove_deb_root(args.target, print))

    # Si el primer argumento es un archivo .deb (doble clic desde Thunar), abrir GUI directamente con él cargado
    p = Path(a1)
    if p.is_file():
        run_gui(p)
        return

    ap.print_help()


if __name__ == "__main__":
    main()
