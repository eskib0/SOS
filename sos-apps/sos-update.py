#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Gestor de Actualizaciones Online (sos-update)
Cliente CLI + Interfaz Gráfica GTK3 conectado a GitHub Releases (eskib0/SOS).
- Verifica criptográficamente SHA-256 antes de tocar el sistema.
- Guarda copia de respaldo atómica en /var/backups/sos/ para rollback instantáneo.
- Soporta modo escritorio (GUI) y terminal: `sos-update check | upgrade | rollback | status`.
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
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

REPO = os.environ.get("SOS_UPDATE_REPO", "eskib0/SOS")
API_LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
VERSION_FILE = Path("/etc/sos-version.json")
OS_RELEASE_FILE = Path("/etc/os-release")
BACKUP_ROOT = Path("/var/backups/sos")
LOG_FILE = Path("/var/log/sos-update.log")
USER_AGENT = "MyKOS-SOS-Updater/13.0 (+https://github.com/eskib0/SOS)"

# Clave pública oficial Ed25519 de MyKOS SOS (la clave privada nunca reside en el repositorio ni en GitHub)
SOS_RELEASE_PUBKEY_PEM = """-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAJIfFiKDYc/CtGYlRqFQ1RmnO/jEYEOpvOiiaQzAFCSc=
-----END PUBLIC KEY-----
"""


def verify_ed25519_signature(data_file: Path, sig_file: Path, pubkey_pem: str = SOS_RELEASE_PUBKEY_PEM) -> bool:
    """Verifica con OpenSSL Ed25519 que SHA256SUMS fue firmado por la clave privada offline del autor."""
    if not data_file.is_file() or not sig_file.is_file():
        return False
    openssl_bin = shutil.which("openssl") or "/usr/bin/openssl"
    if not Path(openssl_bin).is_file():
        raise RuntimeError("No se encontró 'openssl' para verificar la firma criptográfica Ed25519.")
    with tempfile.NamedTemporaryFile("w", suffix=".pub", delete=False, encoding="utf-8") as pub_f:
        pub_f.write(pubkey_pem)
        pub_path = Path(pub_f.name)
    try:
        r = subprocess.run(
            [
                openssl_bin, "pkeyutl", "-verify",
                "-pubin", "-inkey", str(pub_path),
                "-rawin", "-in", str(data_file),
                "-sigfile", str(sig_file),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=15,
        )
        return r.returncode == 0
    finally:
        pub_path.unlink(missing_ok=True)


def log_msg(msg: str):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}\n"
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except OSError:
        pass


def parse_version_tuple(v: str) -> tuple:
    cleaned = re.sub(r"^[^0-9]*", "", (v or "").strip())
    nums = []
    for part in re.split(r"[.\-+_]", cleaned):
        if part.isdigit():
            nums.append(int(part))
        else:
            m = re.match(r"^(\d+)", part)
            if m:
                nums.append(int(m.group(1)))
    return tuple(nums) if nums else (0,)


def is_newer_version(remote_v: str, local_v: str) -> bool:
    return parse_version_tuple(remote_v) > parse_version_tuple(local_v)


def get_local_version_info() -> dict:
    if VERSION_FILE.is_file():
        try:
            data = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("version"):
                return data
        except Exception:
            pass

    ver = "13.0.0"
    if OS_RELEASE_FILE.is_file():
        try:
            kv = {}
            for ln in OS_RELEASE_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    kv[k.strip()] = v.strip().strip('"')
            if kv.get("ID") == "sos" and kv.get("VERSION_ID"):
                ver = kv["VERSION_ID"]
        except OSError:
            pass
    if ver in ("13.0", "1.0", "12.4"):
        ver = "13.0.0"
    return {
        "name": "MyKOS SOS",
        "version": ver,
        "base": "LFS 12.4 (SysVinit)",
        "repo": REPO,
    }


def http_get_json(url: str, timeout: int = 20) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file(url: str, dst: Path, progress_cb=None, timeout: int = 120):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with dst.open("wb") as fh:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                fh.write(chunk)
                done += len(chunk)
                if progress_cb and total > 0:
                    progress_cb(done / total, f"Descargando ({done / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MiB)")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()


def check_remote_release() -> dict:
    local = get_local_version_info()
    local_ver = str(local.get("version", "13.0.0"))
    rel = http_get_json(API_LATEST_URL)

    tag = str(rel.get("tag_name") or "").strip()
    remote_ver = tag.lstrip("vV") or str(rel.get("name") or "").strip()
    assets = rel.get("assets") or []

    pkg_asset = None
    sums_asset = None
    sig_asset = None
    for a in assets:
        aname = str(a.get("name") or "")
        if aname.startswith("sos-update-") and aname.endswith(".tar.xz"):
            pkg_asset = a
        elif aname in ("SHA256SUMS", "SHA256SUMS.txt"):
            sums_asset = a
        elif aname in ("SHA256SUMS.sig", "SHA256SUMS.txt.sig"):
            sig_asset = a

    return {
        "local_version": local_ver,
        "remote_version": remote_ver,
        "tag_name": tag,
        "name": str(rel.get("name") or tag),
        "body": str(rel.get("body") or "Sin notas de versión."),
        "published_at": str(rel.get("published_at") or ""),
        "html_url": str(rel.get("html_url") or f"https://github.com/{REPO}/releases"),
        "update_available": is_newer_version(remote_ver, local_ver),
        "pkg_asset": pkg_asset,
        "sums_asset": sums_asset,
        "sig_asset": sig_asset,
    }


def list_backups(include_rolled_back: bool = False) -> list[Path]:
    if not BACKUP_ROOT.is_dir():
        return []
    out = []
    for p in sorted(BACKUP_ROOT.iterdir(), reverse=True):
        mf = p / "manifest.json"
        if not (p.is_dir() and mf.is_file()):
            continue
        if not include_rolled_back:
            try:
                data = json.loads(mf.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("rolled_back_at"):
                    continue
            except Exception:
                continue
        out.append(p)
    return out


_ALLOWED_SYSTEM_SYMLINK_DIRS = {"/bin", "/sbin", "/lib", "/lib64", "/var/run", "/var/lock"}


def _assert_safe_destination_parents(dst_path: Path, target_root: Path = Path("/")) -> None:
    """Rechaza cualquier directorio padre que sea symlink no perteneciente a los enlaces raíz de LFS (root:root)."""
    rel_parts = dst_path.relative_to(target_root).parts[:-1]
    cur = target_root
    for part in rel_parts:
        cur = cur / part
        if os.path.lexists(cur):
            st = os.lstat(cur)
            if stat.S_ISLNK(st.st_mode):
                if target_root != Path("/") or str(cur) not in _ALLOWED_SYSTEM_SYMLINK_DIRS or st.st_uid != 0:
                    raise RuntimeError(f"Directorio destino inseguro (symlink bloqueado): {cur}")


def _atomic_install_entry(
    src_path: Path,
    dst_path: Path,
    uid: int = 0,
    gid: int = 0,
    mode: int | None = None,
    target_root: Path = Path("/"),
) -> None:
    """Instala archivo o symlink de forma atómica con mkstemp/mkdtemp aleatorio (sin CWE-377 ni seguimiento de symlinks)."""
    _assert_safe_destination_parents(dst_path, target_root=target_root)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if os.path.islink(dst_path.parent):
        _assert_safe_destination_parents(dst_path, target_root=target_root)

    if src_path.is_symlink():
        target_link = os.readlink(src_path)
        td = tempfile.mkdtemp(prefix=".sos-lnk-", dir=str(dst_path.parent))
        try:
            tmp_link = Path(td) / "lnk"
            os.symlink(target_link, tmp_link)
            try:
                os.lchown(tmp_link, uid, gid)
            except PermissionError:
                pass
            os.replace(tmp_link, dst_path)
        finally:
            shutil.rmtree(td, ignore_errors=True)
        return

    st_src = os.lstat(src_path)
    eff_mode = (stat.S_IMODE(st_src.st_mode) if mode is None else int(mode)) & 0o0777
    fd, tmp_name = tempfile.mkstemp(prefix=".sos-tmp-", dir=str(dst_path.parent))
    try:
        with src_path.open("rb") as f_in:
            while True:
                chunk = f_in.read(131072)
                if not chunk:
                    break
                os.write(fd, chunk)
        os.fchmod(fd, eff_mode)
        try:
            os.fchown(fd, uid, gid)
        except PermissionError:
            pass
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, dst_path)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def write_version_metadata(
    ver: str,
    version_file: Path = VERSION_FILE,
    os_release_file: Path = OS_RELEASE_FILE,
) -> None:
    """Sincroniza /etc/sos-version.json y /etc/os-release tras upgrade o rollback."""
    ver_data = {
        "name": "MyKOS SOS",
        "version": ver,
        "base": "LFS 12.4 (SysVinit)",
        "codename": "soberano",
        "repo": REPO,
        "updated_at": datetime.datetime.now().isoformat(timespec="seconds"),
    }
    version_file.write_text(json.dumps(ver_data, indent=2) + "\n", encoding="utf-8")
    os_release_file.write_text(
        'NAME="MyKOS SOS"\n'
        f'VERSION="{ver} (LFS 12.4)"\n'
        "ID=sos\n"
        f'VERSION_ID="{ver}"\n'
        f'PRETTY_NAME="MyKOS SOS {ver} (LFS 12.4)"\n'
        'VERSION_CODENAME="soberano"\n',
        encoding="utf-8",
    )


def _validate_tar_member(member: tarfile.TarInfo, dst_real: str, rootfs_prefix: str = "rootfs"):
    """Bloquea traversals, dispositivos, FIFOs, hardlinks externos, symlinks que escapen de rootfs y bits setuid/setgid."""
    raw_name = member.name.lstrip("./")
    if not raw_name:
        return
    parts = Path(member.name).parts
    if member.name.startswith("/") or ".." in parts:
        raise RuntimeError(f"Ruta insegura bloqueada en tar: {member.name}")
    if member.isdev() or member.ischr() or member.isblk() or member.isfifo():
        raise RuntimeError(f"Dispositivo especial o FIFO bloqueado en tar: {member.name}")

    target_norm = os.path.normpath(os.path.join(dst_real, member.name))
    if not (target_norm == dst_real or target_norm.startswith(dst_real + os.sep)):
        raise RuntimeError(f"Escape de directorio bloqueado en tar: {member.name}")

    if member.issym():
        lnk = member.linkname
        if ".." in Path(lnk).parts:
            # Resolver destino relativo al directorio padre dentro del árbol extraído
            resolved = os.path.normpath(os.path.join(os.path.dirname(target_norm), lnk))
            allowed_root = os.path.join(dst_real, rootfs_prefix) if raw_name.startswith(rootfs_prefix + "/") else dst_real
            if not (resolved == allowed_root or resolved.startswith(allowed_root + os.sep)):
                raise RuntimeError(f"Symlink escapando del árbol permitido: {member.name} -> {lnk}")
        elif lnk.startswith("/"):
            # En un paquete rootfs, los symlinks absolutos (/opt/sos/apps/...) son válidos dentro del rootfs instalado,
            # pero nunca pueden contener '..' ni apuntar fuera al resolverse en el staging
            if not raw_name.startswith(rootfs_prefix + "/"):
                raise RuntimeError(f"Symlink absoluto fuera de rootfs bloqueado: {member.name} -> {lnk}")
    elif member.islnk():
        lnk_target = os.path.normpath(os.path.join(dst_real, member.linkname))
        if not (lnk_target == dst_real or lnk_target.startswith(dst_real + os.sep)):
            raise RuntimeError(f"Hardlink externo bloqueado en tar: {member.name} -> {member.linkname}")

    # Limpiar bits setuid / setgid / sticky en ficheros regulares
    if member.isfile():
        member.mode &= 0o0777


def _safe_extract_tar(tar_path: Path, dst_dir: Path):
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst_real = os.path.realpath(dst_dir)
    with tarfile.open(tar_path, "r:*") as tf:
        members = tf.getmembers()
        for member in members:
            _validate_tar_member(member, dst_real, rootfs_prefix="rootfs")
        # Comprobar además que ningún componente intermedio ya extraído sea symlink que redirija fuera
        for member in members:
            cur = Path(dst_real)
            for part in Path(member.name).parts[:-1]:
                cur = cur / part
                if cur.is_symlink():
                    raise RuntimeError(f"Escritura a través de directorio symlink bloqueada: {member.name}")
            try:
                tf.extract(member, dst_dir, set_attrs=True, filter="fully_trusted")
            except TypeError:
                tf.extract(member, dst_dir, set_attrs=True)


def perform_upgrade(force: bool = False, emit_status=None, emit_log=None, emit_progress=None) -> int:
    def status(m):
        log_msg(f"[STATUS] {m}")
        if emit_status:
            emit_status(m)

    def log(m):
        log_msg(m)
        if emit_log:
            emit_log(m)

    def progress(f, t=""):
        if emit_progress:
            emit_progress(max(0.0, min(1.0, float(f))), t)

    if os.geteuid() != 0:
        log("[ERROR] Se requieren privilegios de administrador (root) para aplicar actualizaciones.")
        return 1

    try:
        status("Consultando última release en GitHub (eskib0/SOS)...")
        progress(0.05, "Consultando GitHub...")
        info = check_remote_release()
        local_v = info["local_version"]
        remote_v = info["remote_version"]
        log(f"Versión instalada: v{local_v} · Última versión disponible: v{remote_v}")

        if not info["update_available"] and not force:
            status(f"Tu sistema ya está actualizado (v{local_v}).")
            progress(1.0, f"Al día (v{local_v})")
            log("[OK] No es necesario aplicar cambios (usa --force para reinstalar la release actual).")
            return 0

        pkg_asset = info["pkg_asset"]
        sums_asset = info["sums_asset"]
        sig_asset = info.get("sig_asset")
        if not pkg_asset or not sums_asset or not sig_asset:
            raise RuntimeError(
                f"La release {info['tag_name']} no incluye paquete + SHA256SUMS + firma criptográfica SHA256SUMS.sig."
            )

        pkg_name = pkg_asset["name"]
        pkg_url = pkg_asset["browser_download_url"]
        sums_url = sums_asset["browser_download_url"]
        sig_url = sig_asset["browser_download_url"]

        with tempfile.TemporaryDirectory(prefix="sos-update-") as tmpd:
            tmp = Path(tmpd)
            pkg_file = tmp / pkg_name
            sums_file = tmp / "SHA256SUMS"
            sig_file = tmp / "SHA256SUMS.sig"

            status(f"Descargando firmas Ed25519 y {pkg_name}...")
            log(f"==> Descargando {sums_url} y {sig_url}")
            download_file(sums_url, sums_file, timeout=30)
            download_file(sig_url, sig_file, timeout=30)

            status("Verificando firma de autor Ed25519 sobre SHA256SUMS...")
            if not verify_ed25519_signature(sums_file, sig_file):
                raise RuntimeError(
                    "¡ALERTA DE SEGURIDAD! Firma criptográfica Ed25519 inválida en SHA256SUMS. Actualización bloqueada."
                )
            log("[OK] Firma criptográfica Ed25519 verificada (clave oficial MyKOS SOS).")

            log(f"==> Descargando {pkg_url}")
            download_file(
                pkg_url,
                pkg_file,
                progress_cb=lambda frac, txt: progress(0.10 + 0.45 * frac, txt),
                timeout=300,
            )

            status("Verificando hash criptográfico SHA-256...")
            progress(0.60, "Verificando SHA-256...")
            expected_hash = None
            for line in sums_file.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1].lstrip("*") == pkg_name:
                    expected_hash = parts[0].lower()
                    break
            if not expected_hash:
                raise RuntimeError(f"No se encontró el hash de {pkg_name} dentro de SHA256SUMS.")

            actual_hash = sha256_file(pkg_file).lower()
            log(f"  SHA-256 esperado:  {expected_hash}")
            log(f"  SHA-256 calculado: {actual_hash}")
            if actual_hash != expected_hash:
                raise RuntimeError("¡ALERTA DE SEGURIDAD! El hash SHA-256 no coincide. Actualización abortada.")
            log("[OK] Integridad SHA-256 verificada.")

            stage_dir = tmp / "stage"
            stage_dir.mkdir(parents=True, exist_ok=True)
            status("Desempaquetando actualización...")
            progress(0.68, "Desempaquetando...")
            _safe_extract_tar(pkg_file, stage_dir)

            root_payload = stage_dir / "rootfs"
            if not root_payload.is_dir():
                raise RuntimeError("El paquete de actualización no contiene el árbol 'rootfs/'.")

            # Crear respaldo atómico de los archivos que van a ser modificados
            stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
            bkp_dir = BACKUP_ROOT / f"{stamp}-from-v{local_v}-to-v{remote_v}"
            bkp_files_dir = bkp_dir / "files"
            bkp_files_dir.mkdir(parents=True, exist_ok=True)

            status("Creando punto de restauración (rollback)...")
            progress(0.76, "Guardando backup...")
            replaced_files = []
            created_files = []
            file_meta = {}

            for src_path in sorted(root_payload.rglob("*")):
                rel = src_path.relative_to(root_payload)
                dst_path = Path("/") / rel
                if src_path.is_dir() and not src_path.is_symlink():
                    continue
                _assert_safe_destination_parents(dst_path, target_root=Path("/"))
                if os.path.lexists(dst_path):
                    st_dst = os.lstat(dst_path)
                    bkp_target = bkp_files_dir / rel
                    bkp_target.parent.mkdir(parents=True, exist_ok=True)
                    if stat.S_ISLNK(st_dst.st_mode):
                        os.symlink(os.readlink(dst_path), bkp_target)
                    elif stat.S_ISREG(st_dst.st_mode):
                        with dst_path.open("rb") as f_in, bkp_target.open("wb") as f_out:
                            shutil.copyfileobj(f_in, f_out)
                        os.chmod(bkp_target, stat.S_IMODE(st_dst.st_mode) & 0o0777)
                    file_meta[str(dst_path)] = {
                        "uid": int(st_dst.st_uid),
                        "gid": int(st_dst.st_gid),
                        "mode": int(stat.S_IMODE(st_dst.st_mode) & 0o0777),
                        "is_symlink": bool(stat.S_ISLNK(st_dst.st_mode)),
                    }
                    replaced_files.append(str(dst_path))
                else:
                    created_files.append(str(dst_path))

            manifest = {
                "timestamp": stamp,
                "previous_version": local_v,
                "installed_version": remote_v,
                "replaced_files": replaced_files,
                "created_files": created_files,
                "file_meta": file_meta,
            }
            (bkp_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            log(f"==> Respaldo creado en {bkp_dir} ({len(replaced_files)} archivos respaldados)")

            # Aplicar archivos al sistema de forma atómica con mkstemp/mkdtemp (CWE-377 mitigado)
            status(f"Aplicando actualización MyKOS SOS v{remote_v}...")
            progress(0.86, f"Instalando v{remote_v}...")
            for src_path in sorted(root_payload.rglob("*")):
                rel = src_path.relative_to(root_payload)
                dst_path = Path("/") / rel
                if src_path.is_dir() and not src_path.is_symlink():
                    _assert_safe_destination_parents(dst_path / ".dircheck", target_root=Path("/"))
                    dst_path.mkdir(parents=True, exist_ok=True)
                    continue
                _atomic_install_entry(src_path, dst_path, uid=0, gid=0, mode=None, target_root=Path("/"))

            # Hook opcional post-update dentro del paquete
            post_hook = stage_dir / "post-install.sh"
            if post_hook.is_file():
                log("==> Ejecutando post-install.sh...")
                subprocess.run(["/bin/sh", str(post_hook)], check=False, timeout=120)

            # Actualizar /etc/sos-version.json y /etc/os-release
            write_version_metadata(remote_v)

            # Actualizar cachés de iconos y escritorio si están presentes
            if shutil.which("gtk-update-icon-cache"):
                subprocess.run(["gtk-update-icon-cache", "-f", "-t", "/usr/share/icons/hicolor"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if shutil.which("update-desktop-database"):
                subprocess.run(["update-desktop-database", "/usr/share/applications"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            os.sync()
            progress(1.0, f"Actualizado a v{remote_v}")
            status(f"¡MyKOS SOS actualizado correctamente a v{remote_v}!")
            log(f"[OK] Sistema actualizado de v{local_v} a v{remote_v}.")
            return 0
    except Exception as exc:
        status("Error durante la actualización")
        log(f"[ERROR] {exc}")
        return 1


def perform_rollback(emit_status=None, emit_log=None) -> int:
    def status(m):
        log_msg(f"[ROLLBACK] {m}")
        if emit_status:
            emit_status(m)

    def log(m):
        log_msg(m)
        if emit_log:
            emit_log(m)

    if os.geteuid() != 0:
        log("[ERROR] Se requieren privilegios de root para restaurar una versión anterior.")
        return 1

    backups = list_backups()
    if not backups:
        status("No hay puntos de restauración disponibles.")
        log("[WARN] No existe ningún respaldo previo en /var/backups/sos.")
        return 1

    latest_bkp = backups[0]
    try:
        manifest_file = latest_bkp / "manifest.json"
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        prev_ver = manifest.get("previous_version", "13.0.0")
        file_meta = manifest.get("file_meta") or {}
        bkp_files = latest_bkp / "files"

        status(f"Restaurando sistema a v{prev_ver}...")
        log(f"==> Restaurando desde {latest_bkp}...")

        for created in manifest.get("created_files", []):
            p = Path(created)
            _assert_safe_destination_parents(p, target_root=Path("/"))
            if os.path.lexists(p) and (p.is_file() or p.is_symlink()):
                try:
                    p.unlink()
                except OSError:
                    pass

        for src_path in sorted(bkp_files.rglob("*")):
            rel = src_path.relative_to(bkp_files)
            dst_path = Path("/") / rel
            if src_path.is_dir() and not src_path.is_symlink():
                continue
            meta = file_meta.get(str(dst_path), {})
            uid = int(meta.get("uid", 0))
            gid = int(meta.get("gid", 0))
            mode = meta.get("mode")
            _atomic_install_entry(src_path, dst_path, uid=uid, gid=gid, mode=mode, target_root=Path("/"))

        write_version_metadata(prev_ver)
        manifest["rolled_back_at"] = datetime.datetime.now().isoformat(timespec="seconds")
        manifest_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.sync()
        status(f"Sistema restaurado a v{prev_ver} (punto conservado en {latest_bkp.name}).")
        log(f"[OK] Rollback completado a v{prev_ver} (respaldo conservado en {latest_bkp}).")
        return 0
    except Exception as exc:
        status("Error durante el rollback")
        log(f"[ERROR] {exc}")
        return 1


def run_worker_cli(action: str, force: bool = False) -> int:
    def emit_status(m):
        print(f"__SOS_STATUS__:{m}", flush=True)

    def emit_progress(f, t):
        print(f"__SOS_PROGRESS__:{f:.4f}:{t}", flush=True)

    def emit_log(m):
        for ln in str(m).splitlines():
            print(ln, flush=True)

    if action == "upgrade":
        return perform_upgrade(force=force, emit_status=emit_status, emit_log=emit_log, emit_progress=emit_progress)
    if action == "rollback":
        return perform_rollback(emit_status=emit_status, emit_log=emit_log)
    return 2


def run_gui():
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    class SosUpdateWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Actualizaciones de MyKOS SOS")
            self.set_default_size(700, 560)
            self.set_position(Gtk.WindowPosition.CENTER)
            for ico in ("/usr/share/pixmaps/sos-update.png", "/usr/share/pixmaps/mykos-sos.png"):
                if Path(ico).exists():
                    try:
                        self.set_icon_from_file(ico)
                        break
                    except Exception:
                        pass

            self._busy = False
            self._latest_info = None
            self.Gtk = Gtk
            self.GLib = GLib

            self._apply_css(Gtk, Gdk)
            self._build_ui(Gtk)
            self.check_async()

        def _apply_css(self, Gtk, Gdk):
            css = b"""
            window { background-color: #0e141c; color: #e6edf3; }
            .sos-hdr {
                background: linear-gradient(135deg, rgba(21, 166, 240, 0.25), rgba(15, 23, 42, 0.92));
                border-bottom: 1px solid rgba(255, 255, 255, 0.10);
                padding: 16px 20px;
            }
            .sos-title { font-size: 18px; font-weight: 800; color: #ffffff; }
            .sos-sub { font-size: 12px; color: #94a3b8; }
            .sos-card {
                background-color: #151f2c;
                border: 1px solid rgba(255, 255, 255, 0.08);
                border-radius: 12px;
                padding: 14px 16px;
            }
            .sos-badge-ok {
                background-color: rgba(34, 197, 94, 0.18);
                color: #4ade80;
                border: 1px solid rgba(34, 197, 94, 0.35);
                border-radius: 999px;
                padding: 4px 12px;
                font-size: 11.5px;
                font-weight: 700;
            }
            .sos-badge-upd {
                background-color: rgba(21, 166, 240, 0.22);
                color: #38bdf8;
                border: 1px solid rgba(56, 189, 248, 0.40);
                border-radius: 999px;
                padding: 4px 12px;
                font-size: 11.5px;
                font-weight: 700;
            }
            button {
                background-color: #1c2838;
                background-image: none;
                color: #e6edf3;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 9px;
                padding: 7px 14px;
                font-weight: 600;
            }
            button.sos-primary {
                background-color: #15a6f0;
                color: #ffffff;
                border: none;
                font-weight: 700;
            }
            progressbar trough {
                background-color: #0b1016;
                border: 1px solid rgba(255, 255, 255, 0.12);
                border-radius: 7px;
                min-height: 14px;
            }
            progressbar progress {
                background-color: #15a6f0;
                background-image: none;
                border-radius: 6px;
                min-height: 14px;
            }
            textview, textview text {
                background-color: #0b1016;
                color: #cbd5e1;
                font-family: monospace;
                font-size: 11.5px;
            }
            """
            prov = Gtk.CssProvider()
            prov.load_from_data(css)
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5
            )

        def _build_ui(self, Gtk):
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            hdr.get_style_context().add_class("sos-hdr")
            tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            t = Gtk.Label(label="Actualizaciones de MyKOS SOS")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label=f"Canal oficial GitHub Releases ({REPO}) · Verificación SHA-256 + Rollback")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            tbox.pack_start(t, False, False, 0)
            tbox.pack_start(s, False, False, 0)
            hdr.pack_start(tbox, True, True, 0)

            self.badge_lbl = Gtk.Label(label="Comprobando...")
            self.badge_lbl.get_style_context().add_class("sos-badge-upd")
            hdr.pack_end(self.badge_lbl, False, False, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            body.set_border_width(16)
            root.pack_start(body, True, True, 0)

            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card.get_style_context().add_class("sos-card")

            vrow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            self.lbl_local = Gtk.Label(label="Instalada: —")
            self.lbl_local.set_xalign(0)
            self.lbl_remote = Gtk.Label(label="Disponible en GitHub: —")
            self.lbl_remote.set_xalign(0)
            vrow.pack_start(self.lbl_local, True, True, 0)
            vrow.pack_start(self.lbl_remote, True, True, 0)
            card.pack_start(vrow, False, False, 0)

            notes_sc = Gtk.ScrolledWindow()
            notes_sc.set_size_request(-1, 130)
            self.notes_tv = Gtk.TextView()
            self.notes_tv.set_editable(False)
            self.notes_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.notes_tv.set_left_margin(10)
            self.notes_tv.set_right_margin(10)
            self.notes_tv.set_top_margin(8)
            self.notes_tv.set_bottom_margin(8)
            self.notes_buf = self.notes_tv.get_buffer()
            notes_sc.add(self.notes_tv)
            card.pack_start(notes_sc, True, True, 0)
            body.pack_start(card, True, True, 0)

            self.pbar = Gtk.ProgressBar()
            self.pbar.set_show_text(True)
            self.pbar.set_text("Listo")
            self.pbar.set_fraction(0.0)
            body.pack_start(self.pbar, False, False, 0)

            log_sc = Gtk.ScrolledWindow()
            log_sc.set_size_request(-1, 120)
            self.log_tv = Gtk.TextView()
            self.log_tv.set_editable(False)
            self.log_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.log_tv.set_left_margin(8)
            self.log_tv.set_top_margin(6)
            self.log_buf = self.log_tv.get_buffer()
            log_sc.add(self.log_tv)
            body.pack_start(log_sc, True, True, 0)

            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.status_lbl = Gtk.Label(label="Comprobando versión...")
            self.status_lbl.set_xalign(0)
            foot.pack_start(self.status_lbl, True, True, 0)

            self.btn_check = Gtk.Button(label="Comprobar")
            self.btn_check.connect("clicked", lambda *_: self.check_async())
            foot.pack_start(self.btn_check, False, False, 0)

            self.btn_rollback = Gtk.Button(label="Revertir última")
            self.btn_rollback.connect("clicked", self.on_rollback)
            foot.pack_start(self.btn_rollback, False, False, 0)

            self.btn_upgrade = Gtk.Button(label="Actualizar ahora")
            self.btn_upgrade.get_style_context().add_class("sos-primary")
            self.btn_upgrade.connect("clicked", self.on_upgrade)
            foot.pack_end(self.btn_upgrade, False, False, 0)
            body.pack_start(foot, False, False, 0)

            self._refresh_local_labels()

        def _refresh_local_labels(self):
            loc = get_local_version_info()
            self.lbl_local.set_markup(f"<b>Versión instalada:</b>  v{loc.get('version', '13.0.0')}")
            self.btn_rollback.set_sensitive(len(list_backups()) > 0 and not self._busy)

        def log(self, text):
            def ui():
                end = self.log_buf.get_end_iter()
                self.log_buf.insert(end, text + "\n")
                mk = self.log_buf.create_mark(None, self.log_buf.get_end_iter(), False)
                self.log_tv.scroll_to_mark(mk, 0.0, False, 0.0, 0.0)
            self.GLib.idle_add(ui)

        def set_status(self, msg):
            self.GLib.idle_add(self.status_lbl.set_text, msg)

        def set_progress(self, frac, txt=""):
            def ui():
                self.pbar.set_fraction(max(0.0, min(1.0, frac)))
                if txt:
                    self.pbar.set_text(txt)
            self.GLib.idle_add(ui)

        def _set_busy(self, busy: bool):
            self._busy = busy
            def ui():
                self.btn_check.set_sensitive(not busy)
                self.btn_upgrade.set_sensitive(not busy)
                self.btn_rollback.set_sensitive((not busy) and len(list_backups()) > 0)
            self.GLib.idle_add(ui)

        def check_async(self):
            if self._busy:
                return
            self._set_busy(True)
            self._refresh_local_labels()
            self.set_status("Conectando con GitHub Releases...")
            self.set_progress(0.15, "Consultando...")

            def worker():
                try:
                    info = check_remote_release()
                    self._latest_info = info
                    def ui_ok():
                        self.lbl_local.set_markup(f"<b>Versión instalada:</b>  v{info['local_version']}")
                        self.lbl_remote.set_markup(f"<b>Última en GitHub:</b>  v{info['remote_version']}")
                        self.notes_buf.set_text(f"{info['name']}\n{'─' * 48}\n{info['body']}")
                        ctx = self.badge_lbl.get_style_context()
                        ctx.remove_class("sos-badge-ok")
                        ctx.remove_class("sos-badge-upd")
                        if info["update_available"]:
                            self.badge_lbl.set_text(f"Nueva v{info['remote_version']}")
                            ctx.add_class("sos-badge-upd")
                            self.btn_upgrade.set_label(f"Actualizar a v{info['remote_version']}")
                            self.status_lbl.set_text(f"Actualización disponible: v{info['remote_version']}")
                            self.pbar.set_fraction(0.0)
                            self.pbar.set_text("Lista para descargar")
                        else:
                            self.badge_lbl.set_text("Sistema al día")
                            ctx.add_class("sos-badge-ok")
                            self.btn_upgrade.set_label("Reinstalar versión actual")
                            self.status_lbl.set_text(f"MyKOS SOS está al día (v{info['local_version']})")
                            self.pbar.set_fraction(1.0)
                            self.pbar.set_text(f"Al día (v{info['local_version']})")
                    self.GLib.idle_add(ui_ok)
                except Exception as exc:
                    self.log(f"[AVISO] No se pudo consultar GitHub Releases: {exc}")
                    self.set_status("Sin conexión o sin releases publicadas aún.")
                    self.set_progress(0.0, "Sin conexión")
                finally:
                    self._set_busy(False)

            threading.Thread(target=worker, daemon=True).start()

        def _prompt_sudo_password(self) -> str | None:
            if os.geteuid() == 0:
                return ""
            ok_np = subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            if ok_np:
                return ""

            Gtk = self.Gtk
            dlg = Gtk.Dialog(
                title="Autenticación requerida",
                transient_for=self,
                flags=Gtk.DialogFlags.MODAL,
            )
            dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Autorizar", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.OK)
            box = dlg.get_content_area()
            box.set_spacing(10)
            box.set_border_width(16)
            lbl = Gtk.Label(label="Introduce tu contraseña de sudo para actualizar el sistema:")
            lbl.set_xalign(0)
            ent = Gtk.Entry()
            ent.set_visibility(False)
            ent.set_activates_default(True)
            box.pack_start(lbl, False, False, 0)
            box.pack_start(ent, False, False, 0)
            dlg.show_all()
            resp = dlg.run()
            pw = ent.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK or not pw:
                return None
            # Validar ticket sudo
            v = subprocess.run(
                ["sudo", "-S", "-v"],
                input=pw + "\n",
                text=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            if v.returncode != 0:
                self.set_status("Contraseña sudo incorrecta.")
                return None
            return pw

        def _run_privileged_worker(self, action: str, force: bool = False):
            pw = self._prompt_sudo_password()
            if pw is None:
                return
            self._set_busy(True)

            def worker():
                try:
                    if os.geteuid() == 0:
                        if action == "upgrade":
                            perform_upgrade(force=force, emit_status=self.set_status, emit_log=self.log, emit_progress=self.set_progress)
                        else:
                            perform_rollback(emit_status=self.set_status, emit_log=self.log)
                    else:
                        cmd = ["sudo", "-S", sys.executable, os.path.abspath(__file__), f"--worker-{action}"]
                        if force:
                            cmd.append("--force")
                        proc = subprocess.Popen(
                            cmd,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT,
                            text=True,
                            bufsize=1,
                        )
                        if pw:
                            proc.stdin.write(pw + "\n")
                            proc.stdin.flush()
                        proc.stdin.close()

                        for raw in proc.stdout:
                            ln = raw.rstrip("\r\n")
                            if ln.startswith("__SOS_STATUS__:"):
                                self.set_status(ln.split(":", 1)[1])
                            elif ln.startswith("__SOS_PROGRESS__:"):
                                parts = ln.split(":", 2)
                                if len(parts) >= 3:
                                    try:
                                        self.set_progress(float(parts[1]), parts[2])
                                    except ValueError:
                                        pass
                            elif ln and not ln.startswith("[sudo]"):
                                self.log(ln)
                        proc.wait()
                finally:
                    self._set_busy(False)
                    self.GLib.idle_add(self._refresh_local_labels)
                    self.check_async()

            threading.Thread(target=worker, daemon=True).start()

        def on_upgrade(self, _btn):
            force = bool(self._latest_info and not self._latest_info.get("update_available"))
            self._run_privileged_worker("upgrade", force=force)

        def on_rollback(self, _btn):
            Gtk = self.Gtk
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text="¿Restaurar la versión anterior de MyKOS SOS?",
            )
            dlg.format_secondary_text("Se revertirán todos los archivos modificados en la última actualización.")
            resp = dlg.run()
            dlg.destroy()
            if resp == Gtk.ResponseType.YES:
                self._run_privileged_worker("rollback")

    win = SosUpdateWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    if "--worker-upgrade" in sys.argv:
        sys.exit(run_worker_cli("upgrade", force="--force" in sys.argv))
    if "--worker-rollback" in sys.argv:
        sys.exit(run_worker_cli("rollback"))

    ap = argparse.ArgumentParser(description="MyKOS SOS — Actualizador Online (GitHub Releases + SHA-256)")
    ap.add_argument("command", nargs="?", choices=["gui", "check", "upgrade", "rollback", "status"], help="Acción a ejecutar")
    ap.add_argument("--force", action="store_true", help="Reinstalar la última release aunque coincida la versión")
    args = ap.parse_args()

    cmd = args.command
    if not cmd:
        if os.environ.get("DISPLAY"):
            run_gui()
            return
        cmd = "status"

    if cmd == "gui":
        run_gui()
        return

    if cmd == "status":
        loc = get_local_version_info()
        print(f"MyKOS SOS v{loc.get('version')} ({loc.get('base', 'LFS 12.4')})")
        print(f"Repositorio OTA: https://github.com/{REPO}")
        print(f"Puntos de rollback guardados: {len(list_backups())}")
        return

    if cmd == "check":
        try:
            info = check_remote_release()
            print(f"Instalada : v{info['local_version']}")
            print(f"Disponible: v{info['remote_version']} ({info['tag_name']})")
            if info["update_available"]:
                print("Estado    : ACTUALIZACIÓN DISPONIBLE (ejecuta: sudo sos-update upgrade)")
            else:
                print("Estado    : Sistema al día")
        except Exception as exc:
            sys.stderr.write(f"[ERROR] No se pudo consultar {API_LATEST_URL}: {exc}\n")
            sys.exit(1)
        return

    if cmd == "upgrade":
        rc = perform_upgrade(
            force=args.force,
            emit_status=lambda m: print(f"==> {m}"),
            emit_log=lambda m: print(m),
        )
        sys.exit(rc)

    if cmd == "rollback":
        rc = perform_rollback(
            emit_status=lambda m: print(f"==> {m}"),
            emit_log=lambda m: print(m),
        )
        sys.exit(rc)


if __name__ == "__main__":
    main()
