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
        cls.sos_power_helper = load_module("sos_power_helper", "sos-settings/sos-power-helper.py")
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
            self.assertNotIn("chmod 666", txt, f"Permiso inseguro chmod 666 detectado en {sh}")
            self.assertNotIn("chmod 777", txt, f"Permiso inseguro chmod 777 detectado en {sh}")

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

    def test_10_default_wallpaper_is_real_jpeg_not_symlink(self):
        wp = REPO_ROOT / "sos-settings" / "assets" / "wallpapers" / "sos-wallpaper.jpg"
        self.assertTrue(wp.exists(), "Falta sos-wallpaper.jpg")
        self.assertFalse(wp.is_symlink(), "sos-wallpaper.jpg no debe ser un symlink en git")
        data = wp.read_bytes()
        self.assertGreater(len(data), 50_000, "sos-wallpaper.jpg parece un placeholder demasiado pequeño")
        self.assertTrue(data.startswith(b"\xff\xd8\xff"), "sos-wallpaper.jpg no tiene cabecera JPEG válida")

    def test_11_binary_tarinfo_handles_tricky_filenames_and_zstd(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_tar = tmp / "tricky.tar"
            zst_tar = tmp / "tricky.tar.zst"
            tricky_name = "usr/share/doc/archivo con espacios -> trampa.txt"
            payload = b"contenido integro binario\n"

            with tarfile.open(raw_tar, "w") as tf:
                ti = tarfile.TarInfo(f"./{tricky_name}")
                ti.size = len(payload)
                ti.mode = 0o0644
                tf.addfile(ti, io.BytesIO(payload))

            subprocess.run(["zstd", "-q", "-f", str(raw_tar), "-o", str(zst_tar)], check=True)

            # sos-deb: auditoría y extracción binaria sobre .tar.zst con " -> " en el nombre
            self.sos_deb._audit_deb_tar(zst_tar)
            deb_out = tmp / "deb_out"
            self.sos_deb._extract_tar_member(zst_tar, deb_out)
            self.assertEqual((deb_out / tricky_name).read_bytes(), payload)

            # sos-archive: inspección y extracción binaria sobre .tar.zst
            entries = self.sos_archive.inspect_archive(zst_tar)
            self.assertEqual(len(entries), 1)
            self.assertIn("archivo con espacios -> trampa.txt", entries[0][0])
            arc_out = tmp / "arc_out"
            self.sos_archive.extract_archive_safe(zst_tar, arc_out)
            self.assertEqual((arc_out / tricky_name).read_bytes(), payload)

            # Y un .tar.zst malicioso con symlink externo sigue bloqueado binariamente
            evil_raw = tmp / "evil.tar"
            evil_zst = tmp / "evil.tar.zst"
            with tarfile.open(evil_raw, "w") as tf:
                ti = tarfile.TarInfo("link_escape")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "../../../../etc/shadow"
                tf.addfile(ti)
            subprocess.run(["zstd", "-q", "-f", str(evil_raw), "-o", str(evil_zst)], check=True)
            with self.assertRaises(RuntimeError):
                self.sos_deb._audit_deb_tar(evil_zst)
            with self.assertRaises(RuntimeError):
                self.sos_archive.extract_archive_safe(evil_zst, tmp / "evil_dst")

    def test_12_explicit_live_session_marker_validation(self):
        chk = self.sos_power_helper._is_live_session
        # En un sistema instalado normal sin /etc/sos-live-session debe dar False
        self.assertFalse(chk())

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            fake_ro = tmp / "ro_usr"
            fake_ro.mkdir()
            marker = tmp / "sos-live-session"
            marker.write_text("MyKOS SOS Live\n", encoding="utf-8")
            os.chmod(marker, 0o444)

            # Si el marcador es un symlink o no pertenece a root (cuando corremos sin root), debe rechazarse
            sym = tmp / "sym-marker"
            sym.symlink_to(marker)
            self.assertFalse(chk(marker_path=sym, squash_ro=fake_ro))
            if os.geteuid() != 0:
                self.assertFalse(chk(marker_path=marker, squash_ro=fake_ro))

    def test_13_display_scaling_avoids_xrandr_sub1_black_screen_and_wifi_fragment_complete(self):
        settings_src = (REPO_ROOT / "sos-settings" / "sos-settings.py").read_text(encoding="utf-8")
        # Nunca debe usarse xrandr --scale 0.8x0.8 / 0.67x0.67 que provoca pantalla negra en Framebuffer/Intel KMS
        self.assertNotIn("0.8x0.8", settings_src)
        self.assertNotIn("0.67x0.67", settings_src)
        self.assertIn("SCALE_PROFILES", settings_src)
        self.assertIn("_confirm_display_mode_or_revert", settings_src)

        # Verificar recuperación RFKILL Lenovo + ZeroCD USB en sos-power-helper
        self.assertIn(("0bda", "1a2b"), self.sos_power_helper.USB_WIFI_ZEROCD_IDS)
        self.assertTrue(callable(self.sos_power_helper.recover_wifi))

        # Verificar que el fragmento universal del kernel incluye los drivers Wi-Fi PCIe + USB clave
        frag = (REPO_ROOT / "kernel" / "sos-universal.fragment.txt").read_text(encoding="utf-8")
        for sym in (
            "CONFIG_RTL8192CE=m",
            "CONFIG_RTL8188EE=m",
            "CONFIG_RTL8723BE=m",
            "CONFIG_RTL8XXXU_UNTESTED=y",
            "CONFIG_RTW88_8822BU=m",
            "CONFIG_RTW88_8821CU=m",
            "CONFIG_RTW88_8812AU=m",
            "CONFIG_MT7601U=m",
            "CONFIG_MT76x2U=m",
            "CONFIG_MT7921U=m",
            "CONFIG_RT2800USB=m",
            "CONFIG_ATH9K_HTC=m",
        ):
            self.assertIn(sym, frag, f"Falta driver Wi-Fi esencial en sos-universal.fragment.txt: {sym}")

    def test_14_usb_automount_validates_device_names(self):
        h = self.sos_power_helper
        for ok in ("sdb1", "sdc", "mmcblk0p1"):
            self.assertTrue(h.USB_DEV_RE.match(ok))
        for bad in ("../sda1", "sda1;rm", "nvme0n1p1", "loop0", "sdb1 x"):
            self.assertIsNone(h.USB_DEV_RE.match(bad))
        self.assertEqual(h.usb_mount("../etc"), 2)

    def test_15_wifi_recover_never_recursively_starts_networkmanager_init(self):
        src = (REPO_ROOT / "sos-settings" / "sos-power-helper.py").read_text(encoding="utf-8")
        self.assertNotIn("/etc/rc.d/init.d/networkmanager", src)

    def test_16_power_helper_suspend_prefers_mem_and_falls_back_to_freeze(self):
        h = self.sos_power_helper
        with tempfile.TemporaryDirectory() as td:
            sf = Path(td) / "state"
            # Solo freeze (s2idle): debe elegir y escribir freeze
            sf.write_text("freeze disk\n", encoding="utf-8")
            self.assertEqual(h._choose_suspend_state(sf), "freeze")
            self.assertEqual(h.do_power("suspend", state_file=sf), 0)
            self.assertEqual(sf.read_text(encoding="utf-8").strip(), "freeze")

            # Con mem disponible: debe elegir mem
            sf.write_text("freeze mem disk\n", encoding="utf-8")
            self.assertEqual(h._choose_suspend_state(sf), "mem")
            self.assertEqual(h.do_power("suspend", state_file=sf), 0)
            self.assertEqual(sf.read_text(encoding="utf-8").strip(), "mem")

            # Sin estados soportados: devuelve 1 sin romper
            sf.write_text("disk\n", encoding="utf-8")
            self.assertEqual(h._choose_suspend_state(sf), "")
            self.assertEqual(h.do_power("suspend", state_file=sf), 1)

    def test_17_power_menu_candidates_fallback_and_log_on_failure(self):
        # Cargar solo las funciones puras del menú sin requerir display X11 si GTK está disponible
        import types
        menu_src = (REPO_ROOT / "sos-settings" / "sos-power-menu.py").read_text(encoding="utf-8")
        # Verificar que existe run_power_candidates y que ya no escribe el marcador de logout antes de apagar
        self.assertIn("def run_power_candidates(", menu_src)
        self.assertIn("POWER_LOG = Path.home() / \".cache\" / \"sos-power.log\"", menu_src)

        # Ejecutar run_power_candidates en un namespace aislado (sin necesidad de display GTK)
        ns = {
            "os": os,
            "shutil": __import__("shutil"),
            "subprocess": subprocess,
            "time": __import__("time"),
            "Path": Path,
        }
        import ast
        tree = ast.parse(menu_src)
        wanted = {"_log_power", "_notify_power_error", "run_power_candidates"}
        sub_mod = ast.Module(
            body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted],
            type_ignores=[],
        )
        with tempfile.TemporaryDirectory() as td:
            log_path = Path(td) / "sos-power.log"
            ns["POWER_LOG"] = log_path
            notified = []
            exec(compile(sub_mod, "sos-power-menu.py", "exec"), ns)
            ns["_notify_power_error"] = lambda title, body: notified.append((title, body))

            # 1) Primer candidato falla (false), segundo funciona (true) -> debe devolver True sin notificar
            ok, err = ns["run_power_candidates"]([["false"], ["true"]], action_label="apagar el equipo")
            self.assertTrue(ok)
            self.assertEqual(err, "")
            self.assertEqual(notified, [])
            log_txt = log_path.read_text(encoding="utf-8")
            self.assertIn("FAIL apagar el equipo", log_txt)
            self.assertIn("OK apagar el equipo", log_txt)

            # 2) Todos fallan -> devuelve False, deja log y dispara notificación visible
            ok2, err2 = ns["run_power_candidates"]([["false"], ["comando_inexistente_xyz"]], action_label="apagar el equipo")
            self.assertFalse(ok2)
            self.assertTrue(bool(err2))
            self.assertEqual(len(notified), 1)
            self.assertIn("apagar el equipo", notified[0][0])

    def test_18_sudoers_and_timezone_consistency_across_deploy_paths(self):
        for rel in (
            "sos-iso/build-iso.sh",
            "sos-iso/sos-installer.py",
            "sos-settings/install.sh",
            "sos-settings/deploy-lfs.sh",
        ):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("sos-wheel", src, f"Falta sudoers.d/sos-wheel en {rel}")
            self.assertIn("@includedir /etc/sudoers.d", src, f"Falta activar @includedir /etc/sudoers.d en {rel}")
            self.assertIn("sos-power-helper", src, f"Falta sos-power-helper en {rel}")

        # build-iso.sh e installer deben configurar zona horaria + /etc/sysconfig/clock
        build_src = (REPO_ROOT / "sos-iso" / "build-iso.sh").read_text(encoding="utf-8")
        inst_src = (REPO_ROOT / "sos-iso" / "sos-installer.py").read_text(encoding="utf-8")
        settings_src = (REPO_ROOT / "sos-settings" / "sos-settings.py").read_text(encoding="utf-8")
        self.assertIn("/usr/share/zoneinfo/$DEFAULT_TZ", build_src)
        self.assertIn("UTC=1", build_src)
        self.assertIn("UTC=1", inst_src)
        self.assertIn("zoneinfo", inst_src)
        self.assertIn('if [ ! -f "$ZI" ]', settings_src)
        self.assertIn("_detect_tz_info", settings_src)

    def test_19_grub_defaults_to_kms_native_without_nomodeset(self):
        import re as _re
        for rel in ("sos-iso/build-iso.sh", "sos-iso/sos-installer.py"):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            m = _re.search(r'menuentry\s+"([^"]+)"\s*\{\s*\\?n?\s*([^\n]+)', src)
            self.assertIsNotNone(m, f"No se encontró primer menuentry en {rel}")
            first_title = m.group(1)
            self.assertIn("KMS", first_title, f"La opción 0 de GRUB en {rel} debe ser KMS Nativo, es: {first_title}")
            # El primer bloque menuentry no debe llevar nomodeset
            start = src.find(m.group(0))
            end = src.find("}", start)
            first_block = src[start:end]
            self.assertNotIn("nomodeset", first_block, f"La opción 0 de GRUB en {rel} no debe incluir nomodeset")

    def test_20_display_multimonitor_and_audio_output_parsers(self):
        import ast
        import re as _re
        settings_src = (REPO_ROOT / "sos-settings" / "sos-settings.py").read_text(encoding="utf-8")
        tree = ast.parse(settings_src)

        def _extract_static(cls_name, method_name):
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == cls_name:
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef) and item.name == method_name:
                            mod = ast.Module(body=[item], type_ignores=[])
                            ns = {"re": _re}
                            exec(compile(mod, "sos-settings.py", "exec"), ns)
                            return ns[method_name]
            raise AssertionError(f"No existe {cls_name}.{method_name}")

        parse_grub = _extract_static("DisplayPanel", "parse_grub_entries")
        parse_xrandr = _extract_static("DisplayPanel", "parse_xrandr_query")
        build_mm = _extract_static("DisplayPanel", "build_multimonitor_command")
        build_rev = _extract_static("DisplayPanel", "build_revert_command")
        parse_sinks = _extract_static("SoundPanel", "parse_pactl_sinks")
        parse_cards = _extract_static("SoundPanel", "parse_pactl_cards")
        parse_wpctl = _extract_static("SoundPanel", "parse_wpctl_sinks")

        # 1) Clasificación de grub.cfg viejo (entrada 0 con nomodeset sin decirlo en el título, entrada 1 KMS)
        old_grub = (
            "set default=0\n"
            'menuentry "MyKOS SOS 13.0" {\n'
            "    linux /boot/vmlinuz-sos root=PARTUUID=abc rw console=tty0 nomodeset quiet\n"
            "}\n"
            'menuentry "MyKOS SOS 13.0 (Modo KMS Nativo Sin nomodeset)" {\n'
            "    linux /boot/vmlinuz-sos root=PARTUUID=abc rw console=tty0\n"
            "}\n"
        )
        entries, def_idx = parse_grub(old_grub)
        self.assertEqual(def_idx, 0)
        self.assertTrue(entries[0]["has_nomodeset"])
        self.assertFalse(entries[0]["is_kms"])
        self.assertTrue(entries[1]["is_kms"])

        # 2) Multi-monitor de 3 pantallas + refrescos (Hz) + reversión completa
        sample_xrandr = (
            "Screen 0: minimum 320 x 200, current 5760 x 1080, maximum 16384 x 16384\n"
            "eDP-1 connected primary 1920x1080+0+0 (normal left inverted right)\n"
            "   1920x1080     60.00*+  144.00\n"
            "   1280x720      60.00\n"
            "HDMI-1 connected 1920x1080+1920+0 left (normal left inverted right)\n"
            "   1920x1080     144.00*+  60.00\n"
            "   1280x720      60.00\n"
            "DP-1 connected 1920x1080+3840+0 (normal left inverted right)\n"
            "   1920x1080     75.00*+\n"
        )
        parsed = parse_xrandr(sample_xrandr)
        self.assertEqual(parsed["primary"], "eDP-1")
        self.assertEqual(list(parsed["outputs"].keys()), ["eDP-1", "HDMI-1", "DP-1"])
        self.assertEqual(parsed["active_modes"]["HDMI-1"], "1920x1080")
        self.assertEqual(parsed["active_rates"]["HDMI-1"], "144.00")
        self.assertIn("144.00", parsed["mode_rates"]["eDP-1"]["1920x1080"])
        self.assertEqual(parsed["active_rotations"]["HDMI-1"], "left")

        cmd_3mon = build_mm(
            parsed["outputs"], "HDMI-1", "1920x1080", "normal", True, True, "extend_below",
            parsed["active_modes"], rate="144.00", active_rates=parsed["active_rates"]
        )
        self.assertIn("--primary", cmd_3mon)
        self.assertIn("--below", cmd_3mon)
        self.assertIn("--rate", cmd_3mon)
        self.assertIn("144.00", cmd_3mon)
        self.assertIn("eDP-1", cmd_3mon)
        self.assertIn("DP-1", cmd_3mon)

        cmd_single = build_mm(
            parsed["outputs"], "HDMI-1", "1920x1080", "normal", True, True, "single", parsed["active_modes"]
        )
        self.assertEqual(cmd_single.count("--off"), 2)

        cmd_rev = build_rev(parsed)
        self.assertIn("--pos", cmd_rev)
        self.assertIn("3840x0", cmd_rev)
        self.assertIn("DP-1", cmd_rev)

        sample_sinks = (
            "Sink #42\n"
            "\tState: SUSPENDED\n"
            "\tName: alsa_output.pci-0000_00_1f.3.analog-stereo\n"
            "\tDescription: Built-in Audio Analog Stereo\n"
            "Sink #55\n"
            "\tState: RUNNING\n"
            "\tName: alsa_output.pci-0000_01_00.1.hdmi-stereo\n"
            "\tDescription: HDMI / DisplayPort Monitor\n"
        )
        sinks = parse_sinks(sample_sinks)
        self.assertEqual(len(sinks), 2)
        self.assertEqual(sinks[1]["name"], "alsa_output.pci-0000_01_00.1.hdmi-stereo")
        self.assertIn("HDMI", sinks[1]["description"])

        sample_cards = (
            "Card #38\n"
            "\tName: alsa_card.pci-0000_00_1f.3\n"
            "\tProperties:\n"
            '\t\tdevice.description = "Audio Interno"\n'
            "\tProfiles:\n"
            "\t\toutput:analog-stereo: Analog Stereo Output (sinks: 1, available: yes)\n"
            "\t\toutput:hdmi-stereo: Digital Stereo (HDMI) Output (sinks: 1, available: yes)\n"
            "\t\toutput:hdmi-stereo-extra1: HDMI 2 (sinks: 1, available: no)\n"
            "\t\tinput:analog-stereo: Micrófono (sinks: 0, available: yes)\n"
            "\t\toff: Apagado (sinks: 0, available: yes)\n"
            "\tActive Profile: output:analog-stereo\n"
        )
        cards = parse_cards(sample_cards)
        self.assertEqual(len(cards), 1)
        prof_ids = [p[0] for p in cards[0]["profiles"]]
        self.assertIn("output:hdmi-stereo", prof_ids)
        self.assertNotIn("output:hdmi-stereo-extra1", prof_ids)
        self.assertNotIn("off", prof_ids)
        self.assertNotIn("input:analog-stereo", prof_ids)

        sample_wpctl = (
            "Audio\n"
            " ├─ Devices:\n"
            " ├─ Sinks:\n"
            " │      45. Built-in Audio Analog Stereo [vol: 0.75]\n"
            " │  *   52. HDMI / DisplayPort Audio [vol: 0.80]\n"
            " ├─ Sources:\n"
        )
        wsinks, wdef = parse_wpctl(sample_wpctl)
        self.assertEqual(wdef, "52")
        self.assertEqual(len(wsinks), 2)

        # 3) Migración OTA en tools/build-release.sh incluye sudoers, RTC UTC y GRUB KMS
        rel_src = (REPO_ROOT / "tools" / "build-release.sh").read_text(encoding="utf-8")
        self.assertIn("sos-wheel", rel_src)
        self.assertIn("/etc/sysconfig/clock", rel_src)
        self.assertIn("grub.cfg.sos-pre-kms.bak", rel_src)

    def test_21_brightness_battery_acpi_idle_lock_mime_and_orphan_cleanup(self):
        import json as _json
        import struct as _struct
        # 1) set_brightness en sos-power-helper acota [5..100] y escribe valor proporcional
        h = self.sos_power_helper
        with tempfile.TemporaryDirectory() as td:
            bl = Path(td) / "intel_backlight"
            bl.mkdir()
            (bl / "max_brightness").write_text("1000\n", encoding="utf-8")
            (bl / "brightness").write_text("500\n", encoding="utf-8")
            self.assertEqual(h.set_brightness("80", backlight_root=Path(td)), 0)
            self.assertEqual((bl / "brightness").read_text(encoding="utf-8").strip(), "800")
            # Clamp mínimo al 5% (evita pantalla totalmente negra)
            self.assertEqual(h.set_brightness("0", backlight_root=Path(td)), 0)
            self.assertEqual((bl / "brightness").read_text(encoding="utf-8").strip(), "50")
            self.assertEqual(h.set_brightness("no-num", backlight_root=Path(td)), 2)

        # 2) sos-acpid: carga de config y decodificación de evento SW_LID / KEY_POWER
        acpid = load_module("sos_acpid_mod", REPO_ROOT / "sos-settings" / "sos-acpid.py")
        raw_lid = _struct.pack(acpid.INPUT_EVENT_FMT, 0, 0, acpid.EV_SW, acpid.SW_LID, 1)
        self.assertEqual(acpid.parse_input_event(raw_lid), (acpid.EV_SW, acpid.SW_LID, 1))
        with tempfile.TemporaryDirectory() as td:
            cfg_f = Path(td) / "sos-power.json"
            cfg_f.write_text(_json.dumps({"lid_action": "lock", "power_button_action": "suspend"}), encoding="utf-8")
            cfg = acpid.load_acpi_config(cfg_f)
            self.assertEqual(cfg, {"lid_action": "lock", "power_button_action": "suspend"})

        # 3) sos-idle-lock: lectura de minutos de inactividad
        idle_mod = load_module("sos_idle_lock_mod", REPO_ROOT / "sos-settings" / "sos-idle-lock.py")
        with tempfile.TemporaryDirectory() as td:
            p_cfg = Path(td) / "power.json"
            p_cfg.write_text(_json.dumps({"idle_lock_minutes": 15}), encoding="utf-8")
            self.assertEqual(idle_mod.load_idle_lock_minutes(p_cfg), 15)

        # 4) Huérfanos eliminados y MIME PDF/vídeo/audio presentes en ISO y OTA
        for orphan in ("appearance.py", "control-center.py", "sos-hud.py"):
            self.assertFalse((REPO_ROOT / "sos-apps" / orphan).exists(), f"Módulo legado no limpiado: {orphan}")
        for rel in ("sos-iso/build-iso.sh", "tools/build-release.sh"):
            src = (REPO_ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("application/pdf=firefox.desktop", src)
            self.assertIn("video/mp4=", src)
            self.assertIn("audio/mpeg=", src)
            self.assertIn("sos-acpid", src)
            self.assertIn("sos-idle-lock", src)


if __name__ == "__main__":
    unittest.main()
