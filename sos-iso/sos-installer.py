#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Instalador Gráfico del Sistema (sos-installer)
La ventana GTK3 se abre directamente con la sesión del usuario actual (sin depender de Xauth de root)
y ejecuta el trabajador de instalación con privilegios de root mediante `sudo -n`.
"""

import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

LOG_PATHS = (Path("/tmp/sos-installer.log"), Path("/var/log/sos-installer.log"))


def _append_persistent_log(text: str):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = str(text).splitlines() or [""]
    payload = "".join(f"[{ts}] {ln}\n" for ln in lines)
    for lp in LOG_PATHS:
        try:
            lp.parent.mkdir(parents=True, exist_ok=True)
            with lp.open("a", encoding="utf-8", errors="replace") as fh:
                fh.write(payload)
        except OSError:
            pass


def run_cmd(cmd, timeout=60, as_root=False, stdin_data=None):
    try:
        if as_root and os.geteuid() != 0 and shutil.which("sudo"):
            if isinstance(cmd, list):
                cmd = ["sudo", "-n"] + cmd
            else:
                cmd = f"sudo -n /bin/sh -c {shlex.quote(cmd)}"
        env = os.environ.copy()
        env.setdefault("LC_ALL", "C.UTF-8")
        p = subprocess.run(
            cmd,
            input=stdin_data,
            shell=isinstance(cmd, str),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            env=env,
        )
        return p.returncode == 0, p.stdout.strip()
    except Exception as exc:
        return False, str(exc)


def _collect_live_excluded_disks():
    """Devuelve nombres de discos (p.ej. 'sdb') que respaldan el medio Live o la etiqueta MYKOS_SOS."""
    excluded = set()
    live_mounts = {"/mnt/iso", "/run/initramfs/live", "/mnt/ro", "/lib/live/mount/medium"}
    mount_sources = set()
    try:
        for line in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1] in live_mounts and parts[0].startswith("/dev/"):
                mount_sources.add(parts[0])
                try:
                    mount_sources.add(os.path.realpath(parts[0]))
                except OSError:
                    pass
    except OSError:
        pass

    lsblk_cmd = [
        "lsblk", "-J", "-b",
        "-o", "NAME,SIZE,MODEL,TYPE,RM,RO,MOUNTPOINT,MOUNTPOINTS,LABEL,PKNAME",
    ]
    ok, out = run_cmd(lsblk_cmd, as_root=True)
    if not ok or not out:
        ok, out = run_cmd(lsblk_cmd, as_root=False)
    if not ok or not out:
        return excluded

    try:
        data = json.loads(out)
    except Exception:
        return excluded

    def walk(node, root_disk_name=None):
        name = node.get("name") or ""
        ntype = node.get("type") or ""
        cur_root = name if ntype == "disk" else root_disk_name

        mps = set()
        if node.get("mountpoint"):
            mps.add(node["mountpoint"])
        for mp in (node.get("mountpoints") or []):
            if mp:
                mps.add(mp)

        label = (node.get("label") or "").strip()
        dev_path = f"/dev/{name}" if name else ""

        is_live = (
            bool(mps & live_mounts)
            or label == "MYKOS_SOS"
            or label.startswith("MYKOS_SOS")
            or (dev_path and dev_path in mount_sources)
        )
        if is_live:
            if cur_root:
                excluded.add(cur_root)
            pk = (node.get("pkname") or "").strip()
            if pk:
                excluded.add(pk)
            if name and ntype == "disk":
                excluded.add(name)

        for child in (node.get("children") or []):
            walk(child, cur_root)

    for dev in data.get("blockdevices", []):
        walk(dev, dev.get("name") if dev.get("type") == "disk" else None)

    return excluded


def list_target_disks():
    excluded = _collect_live_excluded_disks()
    lsblk_cmd = ["lsblk", "-J", "-b", "-d", "-o", "NAME,SIZE,MODEL,TYPE,RM,RO"]
    ok, out = run_cmd(lsblk_cmd, as_root=True)
    if not ok or not out:
        ok, out = run_cmd(lsblk_cmd, as_root=False)
    disks = []
    if not ok or not out:
        return disks
    try:
        data = json.loads(out)
        for dev in data.get("blockdevices", []):
            if dev.get("type") != "disk":
                continue
            if dev.get("ro"):
                continue
            name = dev.get("name", "")
            if name.startswith(("loop", "ram", "zram", "sr")):
                continue
            if name in excluded:
                continue
            size_gb = int(dev.get("size") or 0) / (1024 ** 3)
            model = (dev.get("model") or "Disco").strip()
            disks.append((f"/dev/{name}", f"/dev/{name} — {size_gb:.1f} GB ({model})"))
    except Exception:
        pass
    return disks


def _zero_gpt_mbr_headers(disk: str, log):
    """Limpia los primeros y últimos 2 MiB del disco para eliminar restos de MBR, GPT corruptas o firmas RAID/OEM."""
    chunk = b"\x00" * (2 * 1024 * 1024)
    try:
        with open(disk, "r+b", buffering=0) as fh:
            fh.seek(0)
            fh.write(chunk)
            try:
                end_pos = fh.seek(0, os.SEEK_END)
                if end_pos > len(chunk) * 2:
                    fh.seek(end_pos - len(chunk))
                    fh.write(chunk)
            except OSError:
                pass
            os.fsync(fh.fileno())
    except Exception as exc:
        log(f"[WARN] No se pudo limpiar cabeceras con I/O directo en {disk}: {exc}")


def _device_belongs_to_disk(dev_path: str, disk: str) -> bool:
    """Comprueba con frontera exacta de partición si dev_path pertenece al disco físico `disk` (evita sda vs sdaa)."""
    if not dev_path or not disk:
        return False
    if dev_path == disk:
        return True
    if not dev_path.startswith(disk):
        return False
    suffix = dev_path[len(disk):]
    if disk[-1].isdigit():
        return suffix.startswith("p") and suffix[1:].isdigit()
    return suffix.isdigit()


def _release_target_disk(disk: str, mnt: Path, log):
    """Libera únicamente montajes, swap, holders y particiones pertenecientes al disco destino antes de particionar."""
    q_disk = shlex.quote(disk)

    # 1. Desactivar únicamente particiones swap pertenecientes al disco destino (sin tocar otros discos del equipo)
    try:
        if Path("/proc/swaps").exists():
            for ln in Path("/proc/swaps").read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                parts = ln.split()
                if not parts:
                    continue
                sw_dev = parts[0]
                try:
                    real_sw = os.path.realpath(sw_dev) if sw_dev.startswith("/dev/") else sw_dev
                except OSError:
                    real_sw = sw_dev
                if _device_belongs_to_disk(sw_dev, disk) or _device_belongs_to_disk(real_sw, disk):
                    run_cmd(["swapoff", sw_dev])
    except OSError:
        pass

    # 2. Desmontar /mnt/sos-target y cualquier partición montada del disco destino (en orden inverso de profundidad)
    for sub in (mnt / "boot" / "efi", mnt / "dev", mnt / "proc", mnt / "sys", mnt):
        run_cmd(["umount", str(sub)])
        run_cmd(["umount", "-lf", str(sub)])

    mounted_targets = []
    try:
        for ln in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines():
            parts = ln.split()
            if len(parts) >= 2:
                src_dev, mp = parts[0], parts[1]
                try:
                    real_src = os.path.realpath(src_dev) if src_dev.startswith("/dev/") else src_dev
                except OSError:
                    real_src = src_dev
                if _device_belongs_to_disk(src_dev, disk) or _device_belongs_to_disk(real_src, disk):
                    mounted_targets.append((src_dev, mp))
    except OSError:
        pass

    for src_dev, mp in sorted(mounted_targets, key=lambda x: len(x[1]), reverse=True):
        log(f"  -> Desmontando partición activa {src_dev} ({mp})...")
        ok_u, _ = run_cmd(["umount", mp])
        if not ok_u:
            if shutil.which("fuser"):
                run_cmd(["fuser", "-km", mp])
                time.sleep(0.3)
            ok_u, _ = run_cmd(["umount", "-f", mp])
            if not ok_u:
                run_cmd(["umount", "-l", mp])

    # 3. Cerrar únicamente holders dm/mdadm asociados al propio disco destino en /sys/block/<disk>
    disk_base = Path(disk).name
    sys_disk = Path("/sys/block") / disk_base
    if shutil.which("dmsetup") and sys_disk.is_dir():
        holders = sorted(sys_disk.glob("**/holders/*"), reverse=True)
        for h in holders:
            run_cmd(["dmsetup", "remove", h.name])
    if shutil.which("mdadm"):
        run_cmd(
            f"for p in {q_disk}[0-9]* {q_disk}p[0-9]* ; do "
            f"[ -b \"$p\" ] && mdadm --zero-superblock \"$p\" 2>/dev/null || true; done"
        )

    # 4. Liberar descriptores abiertos sobre los nodos de bloque y borrar particiones previas de la memoria del kernel
    if shutil.which("fuser"):
        run_cmd(
            f"for p in {q_disk}[0-9]* {q_disk}p[0-9]* ; do "
            f"[ -b \"$p\" ] && fuser -k \"$p\" 2>/dev/null || true; done"
        )

    if shutil.which("wipefs"):
        run_cmd(
            f"for p in {q_disk}[0-9]* {q_disk}p[0-9]* ; do "
            f"[ -b \"$p\" ] && wipefs -af \"$p\" 2>/dev/null || true; done"
        )
        run_cmd(["wipefs", "-af", disk])

    if shutil.which("partx"):
        run_cmd(["partx", "-d", disk])

    _zero_gpt_mbr_headers(disk, log)
    run_cmd("sync")
    if shutil.which("udevadm"):
        run_cmd(["udevadm", "settle", "--timeout=10"])
    else:
        time.sleep(1)


def _partition_target_disk(disk: str, p_efi: str, p_root: str, log):
    """Particiona el disco destino en GPT híbrido (BIOS Boot 1M + EFI 512M + EXT4 resto) con fallback anti-EBUSY."""
    _, sz_out = run_cmd(["blockdev", "--getsize64", disk])
    try:
        disk_bytes = int((sz_out or "0").strip())
    except ValueError:
        disk_bytes = 0
    if disk_bytes and disk_bytes < 6 * (1024 ** 3):
        raise RuntimeError(
            f"El disco {disk} es demasiado pequeño ({disk_bytes / (1024 ** 3):.1f} GiB; mínimo requerido: 6 GiB)."
        )

    sfdisk_script = (
        "label: gpt\n"
        ", 1M, 21686148-6449-6E6F-744E-656564454649\n"
        ", 512M, C12A7328-F81F-11D2-BA4B-00A0C93EC93B\n"
        ", , 0FC63DAF-8483-4772-8E79-3D69D8477DE4\n"
    )
    sfdisk_bin = shutil.which("sfdisk") or "/usr/sbin/sfdisk"
    if not Path(sfdisk_bin).exists() and Path("/sbin/sfdisk").exists():
        sfdisk_bin = "/sbin/sfdisk"

    # Intento 1: sfdisk estándar con bloqueo udev y relectura directa
    ok, out = run_cmd(
        [sfdisk_bin, "--force", "--wipe", "always", "--lock=yes", disk],
        timeout=60,
        stdin_data=sfdisk_script,
    )
    if out:
        log(out)

    # Intento 2 (fallback para discos donde BLKRRPART devuelve EBUSY en el primer intento, p.ej. SATA antiguos)
    if not ok:
        log("[WARN] Primer intento de sfdisk rechazado; reintentando con --no-reread + partx...")
        if shutil.which("partx"):
            run_cmd(["partx", "-d", disk])
        if shutil.which("udevadm"):
            run_cmd(["udevadm", "settle", "--timeout=10"])
        time.sleep(1.0)
        ok, out2 = run_cmd(
            [sfdisk_bin, "--force", "--wipe", "always", "--no-reread", disk],
            timeout=60,
            stdin_data=sfdisk_script,
        )
        if out2:
            log(out2)
        if not ok:
            ok, out3 = run_cmd(
                [sfdisk_bin, "--force", "--wipe", "always", "--no-reread", "--no-tell-kernel", disk],
                timeout=60,
                stdin_data=sfdisk_script,
            )
            if out3:
                log(out3)
            if not ok:
                raise RuntimeError(f"Fallo al particionar {disk}:\n{out}\n{out2}\n{out3}".strip())

    run_cmd("sync")
    run_cmd(["blockdev", "--rereadpt", disk])
    if shutil.which("partx"):
        run_cmd(["partx", "-u", disk])
        if not (Path(p_efi).exists() and Path(p_root).exists()):
            run_cmd(["partx", "-a", disk])
    if shutil.which("udevadm"):
        run_cmd(["udevadm", "trigger", "--action=change", "--subsystem-match=block"])
        run_cmd(["udevadm", "trigger", "--action=add", "--subsystem-match=block"])
        run_cmd(["udevadm", "settle", "--timeout=15"])
    else:
        time.sleep(2)

    for attempt in range(50):
        if Path(p_efi).is_block_device() and Path(p_root).is_block_device():
            break
        if attempt in (15, 30) and shutil.which("partx"):
            run_cmd(["partx", "-u", disk])
            run_cmd(["partx", "-a", disk])
        time.sleep(0.3)

    if not (Path(p_efi).is_block_device() and Path(p_root).is_block_device()):
        _, lsblk_now = run_cmd(["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT", disk])
        raise RuntimeError(
            f"El kernel no creó los nodos de partición esperados ({p_efi}, {p_root}).\nEstado actual:\n{lsblk_now}"
        )


def _copy_rootfs_fast(mnt: Path, status, log, progress):
    """Extrae el sistema al disco destino usando unsquashfs multihilo secuencial (con % en vivo) o fallback cp con monitorización de inodos."""
    squash_candidates = (
        Path("/mnt/iso/live/rootfs.squashfs"),
        Path("/run/initramfs/live/live/rootfs.squashfs"),
        Path("/lib/live/mount/medium/live/rootfs.squashfs"),
    )
    squash_src = next((p for p in squash_candidates if p.is_file()), None)
    unsquash_bin = shutil.which("unsquashfs")

    if squash_src and unsquash_bin:
        log(f"==> Extrayendo imagen {squash_src} con unsquashfs multihilo secuencial...")
        status("Descomprimiendo sistema MyKOS SOS al disco (0 %)...")
        progress(0.05, "0 %")
        proc = subprocess.Popen(
            [unsquash_bin, "-f", "-percentage", "-d", str(mnt), str(squash_src)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        last_pct = -1
        tail_lines = []
        for raw in proc.stdout:
            s = raw.strip()
            if not s:
                continue
            if s.isdigit():
                pct = max(0, min(100, int(s)))
                if pct != last_pct:
                    last_pct = pct
                    frac = 0.08 + 0.77 * (pct / 100.0)
                    progress(frac, f"{pct} %")
                    status(f"Copiando sistema MyKOS SOS al disco ({pct} %)...")
                    if pct % 10 == 0:
                        log(f"  -> Progreso de extracción: {pct} %")
            else:
                tail_lines.append(s)
                log(s)
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError("Fallo extrayendo rootfs.squashfs con unsquashfs:\n" + "\n".join(tail_lines[-15:]))
        return

    # Fallback sin unsquashfs: cp -ax sin timeout artificial y monitorizando inodos/bytes escritos en directo
    src = "/mnt/ro" if Path("/mnt/ro/usr").exists() else "/"
    log(f"==> Copiando árbol desde {src} con cp -ax (modo compatible)...")
    total_inodes = 0
    try:
        st_src = os.statvfs(src)
        total_inodes = max(1, st_src.f_files - st_src.f_ffree)
    except OSError:
        total_inodes = 120000

    proc = subprocess.Popen(
        ["cp", "-ax", f"{src}/.", f"{mnt}/"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    last_logged_tens = -1
    while proc.poll() is None:
        try:
            st_dst = os.statvfs(str(mnt))
            used_inodes = max(0, st_dst.f_files - st_dst.f_ffree)
            used_gib = ((st_dst.f_blocks - st_dst.f_bfree) * st_dst.f_frsize) / (1024 ** 3)
            pct = min(99, int((used_inodes / total_inodes) * 100)) if total_inodes else 50
            frac = 0.08 + 0.77 * (pct / 100.0)
            progress(frac, f"{pct} % ({used_gib:.1f} GiB)")
            status(f"Copiando sistema MyKOS SOS al disco ({pct} % · {used_gib:.1f} GiB)...")
            if (pct // 10) > last_logged_tens:
                last_logged_tens = pct // 10
                log(f"  -> Progreso de copia: {pct} % ({used_gib:.1f} GiB escritos)")
        except OSError:
            pass
        time.sleep(1.5)

    out = (proc.stdout.read() or "").strip()
    if out:
        log(out)
    if proc.returncode != 0:
        raise RuntimeError(f"Error copiando sistema (rc={proc.returncode}): {out}")


RESERVED_USERS = {"root", "nobody", "daemon", "bin", "sys", "sync", "games", "man", "lp", "mail", "news", "uucp", "proxy", "www-data", "backup", "list", "irc", "gnats", "messagebus", "sshd", "dnsmasq"}


def validate_install_params(disk: str, user: str, passwd: str, host: str):
    """Valida todos los parámetros de instalación tanto en GUI como dentro del worker privilegiado root."""
    if not disk or not re.match(r"^/dev/[a-zA-Z0-9/_-]+$", disk):
        raise ValueError("Ruta de disco inválida.")
    disk_name = Path(disk).name
    if disk_name in _collect_live_excluded_disks():
        raise ValueError(f"El disco {disk} contiene el medio Live activo y no puede formatearse.")
    if not user or not re.match(r"^[a-z_][a-z0-9_-]{0,31}$", user) or user in RESERVED_USERS:
        raise ValueError("Nombre de usuario inválido (usa minúsculas, números o guiones, distinto de root/sistema).")
    if not passwd or "\n" in passwd or "\r" in passwd or "\x00" in passwd:
        raise ValueError("Contraseña inválida (no puede estar vacía ni contener saltos de línea).")
    if not host or not re.match(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$", host):
        raise ValueError("Nombre de equipo (hostname) inválido: usa solo letras, números y guiones (1-63 caracteres).")


def execute_install_worker(disk: str, user: str, passwd: str, host: str, emit_status, emit_log, emit_progress=None):
    """Ejecuta la instalación completa como root."""
    mnt = Path("/mnt/sos-target")

    def log(msg):
        _append_persistent_log(msg)
        emit_log(msg)

    def status(msg):
        _append_persistent_log(f"[STATUS] {msg}")
        emit_status(msg)

    def progress(frac: float, text: str = ""):
        if emit_progress:
            emit_progress(max(0.0, min(1.0, float(frac))), text)

    try:
        validate_install_params(disk, user, passwd, host)
        for lp in LOG_PATHS:
            try:
                lp.unlink(missing_ok=True)
            except OSError:
                pass

        log(f"=== Inicio de instalación MyKOS SOS 13.0 en {disk} (usuario={user}, host={host}) ===")
        _, diag_uname = run_cmd(["uname", "-a"])
        _, diag_lsblk = run_cmd(["lsblk", "-o", "NAME,SIZE,MODEL,TYPE,FSTYPE,LABEL,MOUNTPOINT"])
        log(f"[DIAG] Kernel: {diag_uname}")
        if diag_lsblk:
            log(f"[DIAG] Bloques iniciales:\n{diag_lsblk}")

        if not Path(disk).is_block_device():
            raise RuntimeError(f"El destino seleccionado ({disk}) no es un dispositivo de bloques válido.")

        status("Liberando particiones previas y preparando el disco...")
        progress(0.02, "Preparando disco...")
        log(f"==> Preparando disco de destino {disk}...")

        part_prefix = f"{disk}p" if re.search(r"\d$", disk) else disk
        p_bios = f"{part_prefix}1"
        p_efi = f"{part_prefix}2"
        p_root = f"{part_prefix}3"

        _release_target_disk(disk, mnt, log)

        status("Particionando disco (GPT híbrido UEFI + BIOS)...")
        progress(0.04, "Particionando GPT...")
        log(f"==> Particionando {disk} (GPT: BIOS Boot + EFI + EXT4)...")
        _partition_target_disk(disk, p_efi, p_root, log)

        if shutil.which("wipefs"):
            run_cmd(["wipefs", "-af", p_efi])
            run_cmd(["wipefs", "-af", p_root])
            if shutil.which("udevadm"):
                run_cmd(["udevadm", "settle", "--timeout=10"])

        mkfs_fat_bin = None
        for cand in ("/usr/sbin/mkfs.fat", "/sbin/mkfs.fat", "/usr/sbin/mkfs.vfat", "/sbin/mkfs.vfat"):
            if Path(cand).is_file() and os.access(cand, os.X_OK):
                mkfs_fat_bin = cand
                break
        if not mkfs_fat_bin:
            mkfs_fat_bin = shutil.which("mkfs.fat") or shutil.which("mkfs.vfat")
        if not mkfs_fat_bin:
            raise RuntimeError("No se encontró mkfs.fat / mkfs.vfat en el sistema Live.")

        for fmt_cmd in (
            [mkfs_fat_bin, "-F", "32", "-n", "SOSEFI", p_efi],
            ["mkfs.ext4", "-F", "-L", "SOSROOT", p_root],
        ):
            ok, out = run_cmd(fmt_cmd, timeout=180)
            if out:
                log(out)
            if not ok:
                raise RuntimeError(f"Fallo al formatear {' '.join(fmt_cmd)}:\n{out}")

        mnt.mkdir(parents=True, exist_ok=True)
        ok, out = run_cmd(["mount", p_root, str(mnt)])
        if not ok:
            raise RuntimeError(f"Error montando raíz {p_root}: {out}")

        (mnt / "boot" / "efi").mkdir(parents=True, exist_ok=True)
        ok, out = run_cmd(["mount", p_efi, str(mnt / "boot" / "efi")])
        if not ok:
            raise RuntimeError(f"Error montando EFI {p_efi}: {out}")

        _copy_rootfs_fast(mnt, status, log, progress)

        for req_dir in ("dev", "proc", "sys", "run", "tmp", "mnt"):
            (mnt / req_dir).mkdir(parents=True, exist_ok=True)
        os.chmod(mnt / "tmp", 0o1777)

        progress(0.88, "Configurando arranque...")
        status("Configurando fstab, usuario y GRUB híbrido (UEFI + BIOS)...")
        _, root_uuid = run_cmd(f"blkid -c /dev/null -s UUID -o value {shlex.quote(p_root)}")
        root_uuid = root_uuid.strip()
        _, efi_uuid = run_cmd(f"blkid -c /dev/null -s UUID -o value {shlex.quote(p_efi)}")
        efi_uuid = efi_uuid.strip()
        _, root_partuuid = run_cmd(f"blkid -c /dev/null -s PARTUUID -o value {shlex.quote(p_root)}")
        root_partuuid = root_partuuid.strip()

        root_spec = f"UUID={root_uuid}" if root_uuid else "LABEL=SOSROOT"
        efi_spec = f"UUID={efi_uuid}" if efi_uuid else "LABEL=SOSEFI"
        kernel_root = f"PARTUUID={root_partuuid}" if root_partuuid else p_root

        fstab = (
            f"{root_spec}  /              ext4     defaults             1  1\n"
            f"{efi_spec}   /boot/efi      vfat     umask=0077           0  2\n"
            "proc        /proc          proc     nosuid,noexec,nodev  0  0\n"
            "sysfs       /sys           sysfs    nosuid,noexec,nodev  0  0\n"
            "devpts      /dev/pts       devpts   gid=5,mode=620       0  0\n"
            "tmpfs       /run           tmpfs    defaults             0  0\n"
            "tmpfs       /dev/shm       tmpfs    nosuid,nodev         0  0\n"
            "cgroup2     /sys/fs/cgroup cgroup2  nosuid,noexec,nodev  0  0\n"
        )
        (mnt / "etc" / "fstab").write_text(fstab, encoding="utf-8")
        (mnt / "etc" / "hostname").write_text(host + "\n", encoding="utf-8")
        (mnt / "etc" / "hosts").write_text(
            f"127.0.0.1   localhost {host}\n"
            f"::1         localhost {host}\n",
            encoding="utf-8",
        )

        sudo_live = mnt / "etc" / "sudoers.d" / "sos-live"
        if sudo_live.exists():
            sudo_live.unlink()
        live_marker = mnt / "etc" / "sos-live-session"
        if live_marker.exists() or live_marker.is_symlink():
            live_marker.unlink()
        sudoers_file = mnt / "etc" / "sudoers"
        if sudoers_file.exists():
            os.chmod(sudoers_file, 0o640)
            lines = []
            has_includedir = False
            for ln in sudoers_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.startswith("sos "):
                    continue
                stripped = ln.strip()
                if stripped.startswith("#@includedir /etc/sudoers.d") or stripped.startswith("#includedir /etc/sudoers.d"):
                    lines.append("@includedir /etc/sudoers.d")
                    has_includedir = True
                else:
                    if stripped.startswith("@includedir /etc/sudoers.d"):
                        has_includedir = True
                    lines.append(ln)
            if not has_includedir:
                lines.append("@includedir /etc/sudoers.d")
            sudoers_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.chmod(sudoers_file, 0o440)

        # Asegurar sudo y energía con subcomandos acotados para grupo wheel en el disco instalado
        wheel_sudo = mnt / "etc" / "sudoers.d" / "sos-wheel"
        wheel_sudo.parent.mkdir(parents=True, exist_ok=True)
        wheel_sudo.write_text(
            "Cmnd_Alias SOS_POWER_CMDS = \\\n"
            "    /usr/local/bin/sos-power-helper poweroff, \\\n"
            "    /usr/local/bin/sos-power-helper reboot, \\\n"
            "    /usr/local/bin/sos-power-helper suspend, \\\n"
            "    /usr/local/bin/sos-power-helper brightness-set [0-9]*, \\\n"
            "    /usr/local/bin/sos-power-helper wifi-recover, \\\n"
            "    /usr/local/bin/sos-power-helper usb-wifi-eject, \\\n"
            "    /usr/local/bin/sos-power-helper usb-mount [a-z0-9]*, \\\n"
            "    /usr/local/bin/sos-power-helper usb-umount [a-z0-9]*, \\\n"
            "    /usr/local/bin/sos-power-helper usb-scan, \\\n"
            "    /usr/local/bin/sos-power-helper verify-user [a-zA-Z0-9_-]*, \\\n"
            "    /sbin/poweroff, /sbin/reboot, /sbin/halt, /sbin/shutdown\n"
            "%wheel ALL=(ALL:ALL) ALL\n"
            "%wheel ALL=(root) NOPASSWD: SOS_POWER_CMDS\n",
            encoding="utf-8",
        )
        os.chmod(wheel_sudo, 0o440)

        # Configurar zona horaria y convención RTC UTC en el disco instalado
        tz_name = "Europe/Madrid"
        live_tz = Path("/etc/timezone")
        if live_tz.is_file():
            cand_tz = live_tz.read_text(encoding="utf-8", errors="replace").strip()
            if cand_tz and (mnt / "usr" / "share" / "zoneinfo" / cand_tz).is_file():
                tz_name = cand_tz
        if (mnt / "usr" / "share" / "zoneinfo" / tz_name).is_file():
            lt_dst = mnt / "etc" / "localtime"
            if lt_dst.exists() or lt_dst.is_symlink():
                lt_dst.unlink()
            lt_dst.symlink_to(f"../usr/share/zoneinfo/{tz_name}")
            (mnt / "etc" / "timezone").write_text(tz_name + "\n", encoding="utf-8")
        sysconfig_dir = mnt / "etc" / "sysconfig"
        sysconfig_dir.mkdir(parents=True, exist_ok=True)
        (sysconfig_dir / "clock").write_text("UTC=1\nCLOCKPARAMS=\n", encoding="utf-8")

        # Activar pantalla gráfica de inicio de sesión (sos-dm) en el sistema instalado
        inittab_file = mnt / "etc" / "inittab"
        if inittab_file.exists():
            use_sos_dm = (mnt / "usr" / "local" / "bin" / "sos-dm").exists()
            tty1_line = (
                "1:2345:respawn:/usr/local/bin/sos-dm"
                if use_sos_dm
                else "1:2345:respawn:/sbin/agetty --noclear tty1 9600"
            )
            inittab_lines = []
            for ln in inittab_file.read_text(encoding="utf-8", errors="replace").splitlines():
                if ln.startswith("1:2345:respawn:"):
                    inittab_lines.append(tty1_line)
                else:
                    inittab_lines.append(ln)
            inittab_file.write_text("\n".join(inittab_lines) + "\n", encoding="utf-8")

        # Retirar lanzador del instalador Live en el sistema instalado
        for p_xml in (
            mnt / "etc" / "skel" / ".config" / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xfce4-panel.xml",
            mnt / "etc" / "xdg" / "xfce4" / "xfconf" / "xfce-perchannel-xml" / "xfce4-panel.xml",
        ):
            if p_xml.exists():
                txt = p_xml.read_text(encoding="utf-8", errors="replace")
                txt = txt.replace('        <value type="int" value="17"/>\n', "")
                p_xml.write_text(txt, encoding="utf-8")
        skel_inst = mnt / "etc" / "skel" / "Desktop" / "sos-installer.desktop"
        if skel_inst.exists():
            skel_inst.unlink()

        for fs in ("dev", "proc", "sys"):
            (mnt / fs).mkdir(exist_ok=True)
            run_cmd(f"mount --bind /{fs} {mnt}/{fs}")

        is_efi = Path("/sys/firmware/efi").exists()
        has_efibootmgr = (mnt / "usr" / "bin" / "efibootmgr").exists() or (mnt / "usr" / "sbin" / "efibootmgr").exists()
        efi_flags = "--target=x86_64-efi --efi-directory=/boot/efi --bootloader-id=MyKOS-SOS --recheck"
        if not is_efi or not has_efibootmgr:
            efi_flags += " --no-nvram"

        chroot_user_script = f"""
set -e
passwd -l root >/dev/null 2>&1 || true
rm -f /etc/ssh/ssh_host_* /var/lib/dbus/machine-id /etc/machine-id 2>/dev/null || true
if [ -x /usr/bin/dbus-uuidgen ]; then
    /usr/bin/dbus-uuidgen --ensure=/etc/machine-id 2>/dev/null || true
elif [ -r /proc/sys/kernel/random/uuid ]; then
    tr -d '-' < /proc/sys/kernel/random/uuid > /etc/machine-id 2>/dev/null || true
fi
[ -f /etc/machine-id ] && chmod 444 /etc/machine-id || true
userdel -r sos 2>/dev/null || true
groupdel sos 2>/dev/null || true
if id {shlex.quote(user)} >/dev/null 2>&1; then
    usermod -s /bin/bash -aG audio,video,input,wheel,netdev {shlex.quote(user)}
    cp -rn /etc/skel/. "/home/"{shlex.quote(user)}"/" 2>/dev/null || true
    chown -R {shlex.quote(user)}:{shlex.quote(user)} "/home/"{shlex.quote(user)} 2>/dev/null || true
else
    useradd -m -s /bin/bash -G audio,video,input,wheel,netdev {shlex.quote(user)}
fi
"""
        ok, out = run_cmd(["chroot", str(mnt), "/bin/bash", "-c", chroot_user_script], timeout=120)
        if out:
            log(out)
        if not ok:
            raise RuntimeError(f"Fallo al crear el usuario en chroot:\n{out}")

        # Establecer contraseña con hash SHA-512 vía openssl/libcrypt por stdin (soporta ':' en la contraseña sin romper chpasswd)
        ok_pw, out_pw = run_cmd(
            [
                "chroot", str(mnt), "/usr/bin/python3", "-c",
                "import ctypes, sys; "
                "u = sys.argv[1]; pw = sys.stdin.readline().rstrip('\\r\\n'); "
                "lib = ctypes.CDLL('libcrypt.so.2'); "
                "lib.crypt_gensalt.argtypes = [ctypes.c_char_p, ctypes.c_ulong, ctypes.c_char_p, ctypes.c_int]; "
                "lib.crypt_gensalt.restype = ctypes.c_char_p; "
                "lib.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]; "
                "lib.crypt.restype = ctypes.c_char_p; "
                "salt = lib.crypt_gensalt(b'$6$', 0, None, 0); "
                "h = lib.crypt(pw.encode('utf-8'), salt).decode('utf-8'); "
                "lines = open('/etc/shadow', encoding='utf-8').read().splitlines(); "
                "out = [(f'{u}:{h}:' + ':'.join(l.split(':')[2:])) if l.startswith(u + ':') else l for l in lines]; "
                "open('/etc/shadow', 'w', encoding='utf-8').write('\\n'.join(out) + '\\n')",
                user,
            ],
            timeout=30,
            stdin_data=passwd + "\n",
        )
        if not ok_pw:
            raise RuntimeError(f"Fallo al configurar contraseña del usuario: {out_pw}")

        chroot_grub_script = f"""
set -e
if command -v grub-install >/dev/null 2>&1; then
    grub-install --target=i386-pc {shlex.quote(disk)} || true
    if [ -d /usr/lib/grub/x86_64-efi ]; then
        grub-install {efi_flags} || true
        grub-install --target=x86_64-efi --efi-directory=/boot/efi --removable --no-nvram || true
    fi
fi
"""
        ok, out = run_cmd(["chroot", str(mnt), "/bin/bash", "-c", chroot_grub_script], timeout=240)
        if out:
            log(out)
        if not ok:
            raise RuntimeError(f"Fallo al configurar GRUB en chroot:\n{out}")

        # Garantizar cargador UEFI universal BOOTX64.EFI (idéntico al motor GRUB de la ISO Live)
        standalone_efi = mnt / "usr" / "share" / "sos" / "BOOTX64.EFI"
        efi_boot_dst = mnt / "boot" / "efi" / "EFI" / "BOOT" / "BOOTX64.EFI"
        efi_sos_dst = mnt / "boot" / "efi" / "EFI" / "MyKOS-SOS" / "grubx64.efi"
        if standalone_efi.exists():
            efi_boot_dst.parent.mkdir(parents=True, exist_ok=True)
            efi_sos_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(standalone_efi, efi_boot_dst)
            shutil.copy2(standalone_efi, efi_sos_dst)

        grub_dir = mnt / "boot" / "grub"
        grub_dir.mkdir(parents=True, exist_ok=True)
        fonts_dir = grub_dir / "fonts"
        fonts_dir.mkdir(parents=True, exist_ok=True)
        for ufont in (mnt / "usr" / "share" / "grub" / "unicode.pf2", Path("/usr/share/grub/unicode.pf2")):
            if ufont.exists() and not (fonts_dir / "unicode.pf2").exists():
                shutil.copy2(ufont, fonts_dir / "unicode.pf2")

        bg_line = ""
        if (grub_dir / "splash.png").exists():
            bg_line = "    insmod png\n    background_image /boot/grub/splash.png\n"
        grub_cfg = (
            "set timeout=5\n"
            "set default=0\n\n"
            "set gfxmode=1920x1080,1680x1050,1600x900,1440x900,1366x768,1280x1024,1280x720,1024x768,auto\n"
            "set gfxpayload=keep\n"
            "if loadfont unicode ; then\n"
            '    if [ "${grub_platform}" = "efi" ]; then\n'
            "        insmod efi_gop\n"
            "    else\n"
            "        insmod vbe\n"
            "    fi\n"
            "    insmod gfxterm\n"
            "    terminal_output gfxterm\n"
            f"{bg_line}"
            "fi\n\n"
            'menuentry "MyKOS SOS 13.0 (Modo KMS Nativo)" {\n'
            f"    linux /boot/vmlinuz-sos root={kernel_root} rw console=tty0 quiet\n"
            "}\n"
            'menuentry "MyKOS SOS 13.0 (Modo Framebuffer Seguro · nomodeset)" {\n'
            f"    linux /boot/vmlinuz-sos root={kernel_root} rw console=tty0 nomodeset modprobe.blacklist=nouveau nouveau.modeset=0 quiet\n"
            "}\n"
            'menuentry "MyKOS SOS 13.0 (Modo Seguro Sin Wi-Fi / BT)" {\n'
            f"    linux /boot/vmlinuz-sos root={kernel_root} rw console=tty0 nomodeset modprobe.blacklist=nouveau,btusb,bluetooth,iwlwifi,rtw88_pci,rtw89_pci,mt7921e,ath10k_pci,brcmfmac nouveau.modeset=0 pci=noaer\n"
            "}\n"
            'menuentry "MyKOS SOS 13.0 (Resolución Segura 1024x768)" {\n'
            "    set gfxpayload=1024x768x32,1024x768\n"
            f"    linux /boot/vmlinuz-sos root={kernel_root} rw console=tty0 nomodeset modprobe.blacklist=nouveau nouveau.modeset=0 quiet\n"
            "}\n"
        )
        (grub_dir / "grub.cfg").write_text(grub_cfg, encoding="utf-8")

        # Autoverificación obligatoria antes de desmontar (garantiza que el disco es 100% arrancable)
        progress(0.96, "Verificando arranque...")
        status("Verificando integridad del arranque y del sistema instalado...")
        required_files = [
            mnt / "boot" / "vmlinuz-sos",
            mnt / "boot" / "grub" / "grub.cfg",
            mnt / "boot" / "grub" / "fonts" / "unicode.pf2",
            mnt / "boot" / "efi" / "EFI" / "BOOT" / "BOOTX64.EFI",
            mnt / "etc" / "fstab",
            mnt / "etc" / "X11" / "Xwrapper.config",
            mnt / "home" / user / ".xinitrc",
        ]
        missing = [str(f.relative_to(mnt)) for f in required_files if not f.exists()]
        if missing:
            raise RuntimeError("Faltan archivos críticos de arranque tras la instalación: " + ", ".join(missing))
        if (mnt / "etc" / "sos-live-session").exists() or (mnt / "etc" / "sos-live-session").is_symlink():
            raise RuntimeError("El marcador Live /etc/sos-live-session no debe permanecer en el sistema instalado.")
        if shutil.which("grub-script-check"):
            ok_chk, out_chk = run_cmd(["grub-script-check", str(grub_dir / "grub.cfg")])
            if not ok_chk:
                raise RuntimeError(f"Error de sintaxis en grub.cfg: {out_chk}")

        # Guardar copia del registro de instalación dentro del propio sistema instalado
        try:
            inst_log_dst = mnt / "var" / "log" / "sos-installer.log"
            inst_log_dst.parent.mkdir(parents=True, exist_ok=True)
            if LOG_PATHS[0].exists():
                shutil.copy2(LOG_PATHS[0], inst_log_dst)
        except OSError:
            pass

        for fs in ("sys", "proc", "dev"):
            run_cmd(f"umount -l {mnt}/{fs} 2>/dev/null || true")
        run_cmd("sync")
        run_cmd(f"umount -l {mnt}/boot/efi 2>/dev/null || true")
        run_cmd(f"umount -l {mnt} 2>/dev/null || true")

        progress(1.0, "100 % — Completado")
        status("¡Instalación completada! Ya puedes reiniciar y retirar el USB.")
        log("[OK] MyKOS SOS instalado correctamente en " + disk)
        return 0
    except Exception as exc:
        tb = traceback.format_exc()
        _append_persistent_log(tb)
        for fs in ("sys", "proc", "dev"):
            run_cmd(f"umount -l {mnt}/{fs} 2>/dev/null || true")
        run_cmd(f"umount -l {mnt}/boot/efi 2>/dev/null || true")
        run_cmd(f"umount -l {mnt} 2>/dev/null || true")
        status("Error durante la instalación (log en /tmp/sos-installer.log)")
        log(f"[ERROR] {exc}")
        log("[INFO] Registro completo guardado en /tmp/sos-installer.log")
        return 1


def run_worker_cli() -> int:
    payload = json.loads(sys.stdin.readline())
    def emit_status(msg):
        print(f"__SOS_STATUS__:{msg}", flush=True)
    def emit_progress(frac, txt):
        print(f"__SOS_PROGRESS__:{frac:.4f}:{txt}", flush=True)
    def emit_log(msg):
        for ln in str(msg).splitlines():
            print(ln, flush=True)
    return execute_install_worker(
        payload["disk"],
        payload["user"],
        payload["passwd"],
        payload["host"],
        emit_status,
        emit_log,
        emit_progress,
    )


def run_gui():
    import gi
    gi.require_version("Gdk", "3.0")
    gi.require_version("Gtk", "3.0")
    from gi.repository import Gdk, GLib, Gtk

    class InstallerWindow(Gtk.Window):
        def __init__(self):
            super().__init__(title="Instalador de MyKOS SOS 13.0")
            self.set_default_size(680, 560)
            self.set_position(Gtk.WindowPosition.CENTER)
            if Path("/usr/share/pixmaps/sos-installer.png").exists():
                try:
                    self.set_icon_from_file("/usr/share/pixmaps/sos-installer.png")
                except Exception:
                    pass
            self._installing = False

            self._apply_css(Gtk, Gdk)
            self._build_ui(Gtk)
            self.refresh_disks()

        def _apply_css(self, Gtk, Gdk):
            css = b"""
            window { background-color: #0e141c; color: #e6edf3; }
            .sos-hdr {
                background: linear-gradient(135deg, rgba(21, 166, 240, 0.25), rgba(15, 23, 42, 0.9));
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
            entry, combobox button {
                background-color: #0e151f;
                color: #ffffff;
                border: 1px solid rgba(255, 255, 255, 0.16);
                border-radius: 8px;
                padding: 6px 10px;
            }
            button.sos-primary {
                background-color: #15a6f0;
                background-image: none;
                color: #ffffff;
                border: none;
                border-radius: 9px;
                padding: 8px 18px;
                font-weight: 700;
            }
            textview, textview text {
                background-color: #0b1016;
                color: #cbd5e1;
                font-family: monospace;
                font-size: 11.5px;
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
            """
            prov = Gtk.CssProvider()
            prov.load_from_data(css)
            Gtk.StyleContext.add_provider_for_screen(
                Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5
            )

        def _build_ui(self, Gtk):
            self.Gtk = Gtk
            self.GLib = GLib
            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            self.add(root)

            hdr = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            hdr.get_style_context().add_class("sos-hdr")
            t = Gtk.Label(label="Instalar MyKOS SOS 13.0")
            t.set_xalign(0)
            t.get_style_context().add_class("sos-title")
            s = Gtk.Label(label="Instalación limpia en disco dedicado con arranque híbrido UEFI + BIOS y escritorio MyKOS")
            s.set_xalign(0)
            s.get_style_context().add_class("sos-sub")
            hdr.pack_start(t, False, False, 0)
            hdr.pack_start(s, False, False, 0)
            root.pack_start(hdr, False, False, 0)

            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            body.set_border_width(16)
            root.pack_start(body, True, True, 0)

            card_disk = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card_disk.get_style_context().add_class("sos-card")
            dlbl = Gtk.Label(label="1. Disco de destino (se formateará por completo)")
            dlbl.set_xalign(0)
            card_disk.pack_start(dlbl, False, False, 0)

            drow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.disk_combo = Gtk.ComboBoxText()
            drow.pack_start(self.disk_combo, True, True, 0)
            btn_ref = Gtk.Button(label="Actualizar")
            btn_ref.connect("clicked", lambda *_: self.refresh_disks())
            drow.pack_start(btn_ref, False, False, 0)
            card_disk.pack_start(drow, False, False, 0)
            body.pack_start(card_disk, False, False, 0)

            card_user = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card_user.get_style_context().add_class("sos-card")
            ulbl = Gtk.Label(label="2. Cuenta de usuario y nombre del equipo")
            ulbl.set_xalign(0)
            card_user.pack_start(ulbl, False, False, 0)

            grid = Gtk.Grid()
            grid.set_column_spacing(12)
            grid.set_row_spacing(8)
            self.ent_user = Gtk.Entry()
            self.ent_user.set_text("usuario")
            self.ent_pass = Gtk.Entry()
            self.ent_pass.set_visibility(False)
            self.ent_pass.set_placeholder_text("Contraseña del usuario (y sudo)")
            self.ent_host = Gtk.Entry()
            self.ent_host.set_text("sos")

            for row_idx, (lbl_txt, widget) in enumerate([
                ("Usuario:", self.ent_user),
                ("Contraseña:", self.ent_pass),
                ("Nombre del PC:", self.ent_host),
            ]):
                l = Gtk.Label(label=lbl_txt)
                l.set_xalign(0)
                widget.set_hexpand(True)
                grid.attach(l, 0, row_idx, 1, 1)
                grid.attach(widget, 1, row_idx, 1, 1)

            card_user.pack_start(grid, False, False, 0)
            body.pack_start(card_user, False, False, 0)

            self.pbar = Gtk.ProgressBar()
            self.pbar.set_show_text(True)
            self.pbar.set_text("Esperando inicio...")
            self.pbar.set_fraction(0.0)
            body.pack_start(self.pbar, False, False, 0)

            sc = Gtk.ScrolledWindow()
            sc.set_size_request(-1, 135)
            self.log_tv = Gtk.TextView()
            self.log_tv.set_editable(False)
            self.log_tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.log_buf = self.log_tv.get_buffer()
            sc.add(self.log_tv)
            body.pack_start(sc, True, True, 0)

            foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            self.status_lbl = Gtk.Label(label="Listo para instalar")
            self.status_lbl.set_xalign(0)
            foot.pack_start(self.status_lbl, True, True, 0)
            self.btn_install = Gtk.Button(label="Instalar SOS ahora")
            self.btn_install.get_style_context().add_class("sos-primary")
            self.btn_install.connect("clicked", self.on_install)
            foot.pack_end(self.btn_install, False, False, 0)
            body.pack_start(foot, False, False, 0)

        def log(self, text):
            def ui():
                end = self.log_buf.get_end_iter()
                self.log_buf.insert(end, text + "\n")
                mk = self.log_buf.create_mark(None, self.log_buf.get_end_iter(), False)
                self.log_tv.scroll_to_mark(mk, 0.0, False, 0.0, 0.0)
            self.GLib.idle_add(ui)

        def set_status(self, msg):
            self.GLib.idle_add(self.status_lbl.set_text, msg)

        def set_progress(self, frac, text=""):
            def ui():
                self.pbar.set_fraction(max(0.0, min(1.0, frac)))
                if text:
                    self.pbar.set_text(text)
            self.GLib.idle_add(ui)

        def refresh_disks(self):
            self.disk_combo.remove_all()
            disks = list_target_disks()
            for dev, label in disks:
                self.disk_combo.append(dev, label)
            if disks:
                self.disk_combo.set_active(0)
            else:
                self.disk_combo.append("", "No se detectaron discos escribibles")
                self.disk_combo.set_active(0)

        def on_install(self, _btn):
            if self._installing:
                return
            disk = self.disk_combo.get_active_id()
            user = self.ent_user.get_text().strip()
            passwd = self.ent_pass.get_text()
            host = self.ent_host.get_text().strip() or "sos"

            try:
                validate_install_params(disk, user, passwd, host)
            except ValueError as verr:
                self.set_status(str(verr))
                return

            Gtk = self.Gtk
            dlg = Gtk.MessageDialog(
                transient_for=self,
                flags=0,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.YES_NO,
                text=f"¿Formatear por completo {disk} e instalar MyKOS SOS?",
            )
            dlg.format_secondary_text("Se borrarán todas las particiones y datos existentes en ese disco.")
            resp = dlg.run()
            dlg.destroy()
            if resp != Gtk.ResponseType.YES:
                return

            self._installing = True
            self.btn_install.set_sensitive(False)
            threading.Thread(
                target=self._run_install_thread,
                args=(disk, user, passwd, host),
                daemon=True,
            ).start()

        def _run_install_thread(self, disk, user, passwd, host):
            try:
                self.set_progress(0.01, "Iniciando...")
                if os.geteuid() == 0:
                    execute_install_worker(disk, user, passwd, host, self.set_status, self.log, self.set_progress)
                    return

                cmd = ["sudo", "-n", sys.executable, os.path.abspath(__file__), "--install-worker"]
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                req = json.dumps({"disk": disk, "user": user, "passwd": passwd, "host": host}) + "\n"
                proc.stdin.write(req)
                proc.stdin.flush()
                proc.stdin.close()

                had_error = False
                for raw_line in proc.stdout:
                    line = raw_line.rstrip("\r\n")
                    if line.startswith("__SOS_STATUS__:"):
                        st = line.split(":", 1)[1]
                        if "Error" in st:
                            had_error = True
                        self.set_status(st)
                    elif line.startswith("__SOS_PROGRESS__:"):
                        parts = line.split(":", 2)
                        if len(parts) >= 3:
                            try:
                                self.set_progress(float(parts[1]), parts[2])
                            except ValueError:
                                pass
                    elif line:
                        if line.startswith("[ERROR]"):
                            had_error = True
                        self.log(line)

                rc = proc.wait()
                if rc != 0 and not had_error:
                    self.set_status("Error durante la instalación (revisa el registro)")
            except Exception as exc:
                self.set_status("Error durante la instalación")
                self.log(f"[ERROR] {exc}")
            finally:
                self.GLib.idle_add(self.btn_install.set_sensitive, True)
                self._installing = False

    win = InstallerWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


def main():
    if "--install-worker" in sys.argv:
        sys.exit(run_worker_cli())
    run_gui()


if __name__ == "__main__":
    main()
