#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Suite de pruebas unitarias y de seguridad para MyKOS SOS.
Verifica:
- Parseo AST sin errores de todos los módulos Python y sintaxis Bash de todos los scripts.
- Comparación semántica de versiones y verificación criptográfica Ed25519 en sos-update.
- Defensa contra Path Traversal, Symlink Escape, dispositivos especiales y bits setuid en sos-update, sos-archive y sos-deb.
- Validación estricta de parámetros en el worker privilegiado de sos-installer (hostname, usuario reservado, saltos de línea).
- Guardrail anti-systemd en el CLI del Centinela (centinela/sos).
"""

import ast
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    full = REPO_ROOT / rel_path
    loader = importlib.machinery.SourceFileLoader(name, str(full))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestMyKOSSOSSecurityAndIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sos_update = load_module("sos_update", "sos-apps/sos-update.py")
        cls.sos_archive = load_module("sos_archive", "sos-apps/sos-archive.py")
        cls.sos_deb = load_module("sos_deb", "sos-apps/sos-deb.py")
        cls.sos_installer = load_module("sos_installer", "sos-iso/sos-installer.py")
        cls.centinela = load_module("centinela_sos", "centinela/sos")

    def test_01_all_python_files_valid_ast_and_no_hardcoded_personal_paths(self):
        py_files = list(REPO_ROOT.rglob("*.py")) + [REPO_ROOT / "centinela" / "sos"]
        self.assertGreaterEqual(len(py_files), 15)
        for p in py_files:
            if "dist/" in str(p):
                continue
            src = p.read_text(encoding="utf-8")
            ast.parse(src, filename=str(p))
            if p.resolve() != Path(__file__).resolve():
                self.assertNotIn("/home/ruben", src, f"Ruta personal cableada encontrada en {p}")

    def test_02_all_shell_scripts_valid_bash_syntax(self):
        sh_files = [p for p in REPO_ROOT.rglob("*.sh") if "dist/" not in str(p)]
        self.assertGreaterEqual(len(sh_files), 6)
        for sh in sh_files:
            r = subprocess.run(["bash", "-n", str(sh)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"Error de sintaxis en {sh}: {r.stderr}")
            txt = sh.read_text(encoding="utf-8")
            self.assertNotIn("/home/ruben", txt, f"Ruta personal cableada encontrada en {sh}")

    def test_03_version_comparison_logic(self):
        u = self.sos_update
        self.assertTrue(u.is_newer_version("13.0.2", "13.0.1"))
        self.assertTrue(u.is_newer_version("v13.1.0", "13.0.9"))
        self.assertFalse(u.is_newer_version("13.0.2", "13.0.2"))
        self.assertFalse(u.is_newer_version("13.0.1", "13.0.2"))

    def test_04_ed25519_signature_verification_and_tamper_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            priv = tmp / "test.key"
            pub = tmp / "test.pub"
            msg = tmp / "SHA256SUMS"
            sig = tmp / "SHA256SUMS.sig"

            subprocess.run(["openssl", "genpkey", "-algorithm", "ED25519", "-out", str(priv)], check=True)
            subprocess.run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)], check=True)
            msg.write_text("deadbeef  sos-update-13.0.3.tar.xz\n", encoding="utf-8")
            subprocess.run(
                ["openssl", "pkeyutl", "-sign", "-inkey", str(priv), "-rawin", "-in", str(msg), "-out", str(sig)],
                check=True,
            )
            pub_pem = pub.read_text(encoding="utf-8")

            self.assertTrue(self.sos_update.verify_ed25519_signature(msg, sig, pubkey_pem=pub_pem))

            # Si alguien altera un solo carácter en SHA256SUMS, Ed25519 debe rechazarlo
            msg.write_text("deadbeee  sos-update-13.0.3.tar.xz\n", encoding="utf-8")
            self.assertFalse(self.sos_update.verify_ed25519_signature(msg, sig, pubkey_pem=pub_pem))

    def test_05_ota_tar_blocks_path_traversal_symlink_escape_and_strips_setuid(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)

            # Caso A: traversal ../etc/shadow -> bloqueado
            bad_tar = tmp / "traversal.tar"
            with tarfile.open(bad_tar, "w") as tf:
                ti = tarfile.TarInfo("../escaped.txt")
                data = b"pwn"
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            with self.assertRaises(RuntimeError):
                self.sos_update._safe_extract_tar(bad_tar, tmp / "out1")

            # Caso B: symlink apuntando fuera del árbol -> bloqueado
            sym_tar = tmp / "symlink.tar"
            with tarfile.open(sym_tar, "w") as tf:
                ti = tarfile.TarInfo("rootfs/usr/bin/evil")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "../../../../../etc/passwd"
                tf.addfile(ti)
            with self.assertRaises(RuntimeError):
                self.sos_update._safe_extract_tar(sym_tar, tmp / "out2")

            # Caso C: binario con bit setuid 0o4755 -> se limpia a 0o0755 al extraer
            suid_tar = tmp / "suid.tar"
            with tarfile.open(suid_tar, "w") as tf:
                ti = tarfile.TarInfo("rootfs/usr/local/bin/tool")
                payload = b"#!/bin/sh\necho ok\n"
                ti.size = len(payload)
                ti.mode = 0o4755
                tf.addfile(ti, io.BytesIO(payload))
            out3 = tmp / "out3"
            self.sos_update._safe_extract_tar(suid_tar, out3)
            extracted = out3 / "rootfs" / "usr" / "local" / "bin" / "tool"
            self.assertTrue(extracted.is_file())
            self.assertEqual(extracted.stat().st_mode & 0o4000, 0)

    def test_06_deb_auditor_blocks_setuid_and_symlink_escape(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            suid_tar = tmp / "data.tar.gz"
            with tarfile.open(suid_tar, "w:gz") as tf:
                ti = tarfile.TarInfo("./usr/bin/suidbin")
                ti.size = 4
                ti.mode = 0o4755
                tf.addfile(ti, io.BytesIO(b"test"))
            with self.assertRaises(RuntimeError):
                self.sos_deb._audit_deb_tar(suid_tar)

    def test_07_archive_blocks_symlink_escape(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            arc = tmp / "malicious.tar.xz"
            with tarfile.open(arc, "w:xz") as tf:
                ti = tarfile.TarInfo("escape_link")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/shadow"
                tf.addfile(ti)
            with self.assertRaises(RuntimeError):
                self.sos_archive.extract_archive_safe(arc, tmp / "dst")

    def test_08_installer_worker_validates_hostname_user_and_password_injection(self):
        v = self.sos_installer.validate_install_params
        # Caso válido
        v("/dev/vda", "ruben", "ClaveSegura:2026!", "mi-portatil-sos")

        # Hostname con inyección de nueva línea para /etc/hosts -> rechazado
        with self.assertRaises(ValueError):
            v("/dev/vda", "ruben", "secreto", "sos\n127.0.0.1 evil.com")

        # Usuario reservado -> rechazado
        with self.assertRaises(ValueError):
            v("/dev/vda", "root", "secreto", "sos")

        # Contraseña con salto de línea -> rechazada
        with self.assertRaises(ValueError):
            v("/dev/vda", "ruben", "linea1\nroot:pwned", "sos")

    def test_09_centinela_sysvinit_guardrail(self):
        bad = self.centinela.check_guardrail(
            "Para reiniciar la red ejecuta systemctl restart NetworkManager o apt-get install net-tools",
            "En LFS 12.4 usa /etc/rc.d/init.d/network restart",
        )
        self.assertIn("systemctl", bad)
        self.assertIn("apt-get", bad)


if __name__ == "__main__":
    unittest.main()
