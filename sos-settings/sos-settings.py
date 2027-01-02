#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Centro de Configuración (sos-settings)
Inspirado en la claridad de Zorin OS, diseñado a medida para MyKOS SOS 13.0 (LFS 12.4 + X11 + XFCE4).
Sin dependencias externas: solo Python 3 + PyGObject (GTK 3).
"""

import datetime
import grp
import json
import os
import pty
import pwd
import re
import select
import shlex
import shutil
import socket
import subprocess
import sys
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk


APP_NAME = "Configuración de MyKOS SOS"
APP_VERSION = "1.0"

CSS_STYLES = b"""
window {
    background-color: @theme_bg_color;
}

.sos-sidebar {
    background-color: shade(@theme_bg_color, 0.96);
    border-right: 1px solid @borders;
}

.sos-sidebar-row {
    padding: 8px 14px;
    margin: 2px 8px;
    border-radius: 8px;
}

.sos-sidebar-row:selected {
    background-color: #15a6f0;
    color: #ffffff;
}

.sos-sidebar-row:selected label,
.sos-sidebar-row:selected image {
    color: #ffffff;
}

.sos-category-label {
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 0.6px;
    opacity: 0.58;
    padding: 12px 18px 4px 18px;
}

.sos-page-title {
    font-size: 22px;
    font-weight: 700;
    margin-bottom: 2px;
}

.sos-page-subtitle {
    font-size: 13px;
    opacity: 0.68;
    margin-bottom: 14px;
}

.sos-card {
    background-color: @theme_base_color;
    border: 1px solid @borders;
    border-radius: 12px;
    padding: 14px 18px;
    margin-bottom: 14px;
}

.sos-card-title {
    font-size: 14px;
    font-weight: 700;
    margin-bottom: 8px;
}

.sos-row-title {
    font-size: 13.5px;
    font-weight: 600;
}

.sos-row-desc {
    font-size: 12px;
    opacity: 0.68;
}

.sos-mono {
    font-family: monospace;
    font-size: 12.5px;
}

.sos-badge {
    background-color: alpha(#15a6f0, 0.16);
    color: #15a6f0;
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 700;
}

.sos-hero {
    background: linear-gradient(135deg, #0d253f, #155e75);
    color: #ffffff;
    border-radius: 14px;
    padding: 20px 24px;
    margin-bottom: 16px;
}

.sos-hero label {
    color: #ffffff;
}

.sos-hero-title {
    font-size: 20px;
    font-weight: 800;
}

.sos-hero-sub {
    font-size: 13px;
    opacity: 0.88;
}

.sos-danger-btn {
    background-color: #d9383a;
    color: #ffffff;
}

.sos-warn-box {
    background-color: alpha(#e66100, 0.14);
    border: 1px solid alpha(#e66100, 0.50);
    border-radius: 10px;
    padding: 10px 14px;
}
"""


# ---------------------------------------------------------------------------
# Utilidades del sistema
# ---------------------------------------------------------------------------

def run_cmd(cmd, timeout=15):
    """Ejecuta un comando local sin shell (lista) o con shell (str) y devuelve (ok, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            shell=isinstance(cmd, str),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        return proc.returncode == 0, proc.stdout.strip(), proc.stderr.strip()
    except Exception as exc:
        return False, "", str(exc)


def xfconf_get(channel, prop, default=""):
    if not shutil.which("xfconf-query"):
        return default
    ok, out, _ = run_cmd(["xfconf-query", "-c", channel, "-p", prop])
    return out if ok and out else default


def xfconf_set(channel, prop, value, val_type="string"):
    if not shutil.which("xfconf-query"):
        return False, "xfconf-query no está disponible"
    ok, out, err = run_cmd([
        "xfconf-query", "-c", channel, "-p", prop,
        "-n", "-t", val_type, "-s", str(value)
    ])
    return ok, err or out


def run_as_root_with_dialog(parent, script_text, reason="Esta acción requiere permisos de administrador."):
    """Ejecuta un script bash como root (directo si somos root, pkexec, sudo o su con PTY)."""
    if os.geteuid() == 0:
        return run_cmd(["/bin/bash", "-c", script_text], timeout=60)

    if shutil.which("pkexec"):
        ok, out, err = run_cmd(["pkexec", "/bin/bash", "-c", script_text], timeout=60)
        if ok or "Not authorized" not in err:
            return ok, out, err

    dialog = Gtk.Dialog(
        title="Autenticación de administrador",
        transient_for=parent,
        flags=Gtk.DialogFlags.MODAL,
    )
    dialog.add_buttons(
        Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
        "Autorizar", Gtk.ResponseType.OK,
    )
    dialog.set_default_response(Gtk.ResponseType.OK)
    dialog.set_default_size(380, -1)

    box = dialog.get_content_area()
    box.set_spacing(10)
    box.set_border_width(16)

    lbl = Gtk.Label(label=reason)
    lbl.set_xalign(0)
    lbl.set_line_wrap(True)
    box.pack_start(lbl, False, False, 0)

    use_sudo = shutil.which("sudo") is not None
    mode_combo = Gtk.ComboBoxText()
    if use_sudo:
        mode_combo.append("sudo", f"Contraseña de {os.environ.get('USER', 'usuario')} (sudo)")
    mode_combo.append("root", "Contraseña de root (su)")
    mode_combo.set_active(0)
    box.pack_start(mode_combo, False, False, 0)

    entry = Gtk.Entry()
    entry.set_visibility(False)
    entry.set_invisible_char("•")
    entry.set_placeholder_text("Introduce la contraseña")
    entry.set_activates_default(True)
    box.pack_start(entry, False, False, 0)

    dialog.show_all()
    resp = dialog.run()
    password = entry.get_text()
    mode = mode_combo.get_active_id()
    dialog.destroy()

    if resp != Gtk.ResponseType.OK or not password:
        return False, "", "Operación cancelada por el usuario."

    if mode == "sudo":
        try:
            proc = subprocess.run(
                ["sudo", "-S", "-p", "", "/bin/bash", "-c", script_text],
                input=password + "\n",
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
            )
            return proc.returncode == 0, proc.stdout.strip(), proc.stderr.strip()
        except Exception as exc:
            return False, "", str(exc)

    master_fd, slave_fd = pty.openpty()
    try:
        cmd = ["su", "root", "-c", f"/bin/bash -c {shlex.quote(script_text)}"]
        proc = subprocess.Popen(
            cmd,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)
        slave_fd = -1
        sent_pw = False
        output_chunks = []
        end_time = datetime.datetime.now().timestamp() + 45
        while True:
            if datetime.datetime.now().timestamp() > end_time:
                proc.kill()
                return False, "", "Tiempo de espera agotado ejecutando su."
            rlist, _, _ = select.select([master_fd], [], [], 0.25)
            if rlist:
                try:
                    data = os.read(master_fd, 4096)
                    if not data:
                        break
                    text = data.decode("utf-8", errors="replace")
                    output_chunks.append(text)
                    if not sent_pw and ("Password" in text or "Contraseña" in text or ":" in text):
                        os.write(master_fd, (password + "\n").encode("utf-8"))
                        sent_pw = True
                except OSError:
                    break
            elif proc.poll() is not None:
                break
        proc.wait(timeout=5)
        full_out = "".join(output_chunks).strip()
        return proc.returncode == 0, full_out, "" if proc.returncode == 0 else full_out
    finally:
        if slave_fd != -1:
            os.close(slave_fd)
        os.close(master_fd)


# ---------------------------------------------------------------------------
# Helpers de interfaz (estilo tarjetas limpias tipo Zorin)
# ---------------------------------------------------------------------------

def make_card(title=None):
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.get_style_context().add_class("sos-card")
    if title:
        lbl = Gtk.Label(label=title)
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-card-title")
        box.pack_start(lbl, False, False, 0)
    return box


def make_setting_row(title, description, widget):
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
    row.set_margin_top(2)
    row.set_margin_bottom(2)

    left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    t_lbl = Gtk.Label(label=title)
    t_lbl.set_xalign(0)
    t_lbl.get_style_context().add_class("sos-row-title")
    left.pack_start(t_lbl, False, False, 0)

    if description:
        d_lbl = Gtk.Label(label=description)
        d_lbl.set_xalign(0)
        d_lbl.set_line_wrap(True)
        d_lbl.set_max_width_chars(56)
        d_lbl.get_style_context().add_class("sos-row-desc")
        left.pack_start(d_lbl, False, False, 0)

    row.pack_start(left, True, True, 0)
    widget.set_valign(Gtk.Align.CENTER)
    row.pack_end(widget, False, False, 0)
    return row


def make_page_container(title, subtitle):
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    outer.set_border_width(20)
    outer.set_halign(Gtk.Align.FILL)

    inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    inner.set_size_request(-1, -1)
    inner.set_halign(Gtk.Align.FILL)
    inner.set_hexpand(True)

    t_lbl = Gtk.Label(label=title)
    t_lbl.set_xalign(0)
    t_lbl.get_style_context().add_class("sos-page-title")
    inner.pack_start(t_lbl, False, False, 0)

    s_lbl = Gtk.Label(label=subtitle)
    s_lbl.set_xalign(0)
    s_lbl.set_line_wrap(True)
    s_lbl.set_max_width_chars(64)
    s_lbl.get_style_context().add_class("sos-page-subtitle")
    inner.pack_start(s_lbl, False, False, 0)

    outer.pack_start(inner, False, False, 0)
    scroll.add(outer)
    return scroll, inner


# ---------------------------------------------------------------------------
# Paneles de Configuración
# ---------------------------------------------------------------------------

class BasePanel:
    panel_id = ""
    category = ""
    title = ""
    subtitle = ""
    icon_name = "preferences-system-symbolic"
    keywords = ""

    def __init__(self, app_window):
        self.win = app_window
        self.scroll, self.body = make_page_container(self.title, self.subtitle)
        self.build()

    def build(self):
        pass

    def refresh(self):
        pass

    def widget(self):
        return self.scroll


# 1. RED Y WI-FI
class NetworkPanel(BasePanel):
    panel_id = "network"
    category = "CONECTIVIDAD"
    title = "Red y Wi-Fi"
    subtitle = "Conexiones Wi-Fi (NetworkManager), interfaces activas, IP, puerta de enlace y DNS."
    icon_name = "network-wireless-symbolic"
    keywords = "red network ip ethernet wifi wireless wlan nmcli wpa contraseña dns dhcp internet"

    def build(self):
        self._loading_wifi = False

        card_wifi = make_card("Wi-Fi (NetworkManager)")
        wifi_top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.wifi_state_lbl = Gtk.Label(label="Comprobando...")
        self.wifi_state_lbl.get_style_context().add_class("sos-badge")
        self.wifi_switch = Gtk.Switch()
        self.wifi_switch.connect("notify::active", self.on_wifi_radio_toggled)
        wifi_top.pack_start(self.wifi_state_lbl, False, False, 0)
        wifi_top.pack_end(self.wifi_switch, False, False, 0)
        card_wifi.pack_start(
            make_setting_row("Adaptador Wi-Fi", "Activa o desactiva la radio inalámbrica", wifi_top),
            False, False, 0,
        )

        wifi_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_wifi_scan = Gtk.Button(label="Buscar redes Wi-Fi")
        self.btn_wifi_scan.get_style_context().add_class("suggested-action")
        self.btn_wifi_scan.connect("clicked", lambda *_: self.scan_wifi(rescan=True))
        wifi_bar.pack_start(self.btn_wifi_scan, False, False, 0)

        self.btn_wifi_recover = Gtk.Button(label="Desbloquear / Detectar hardware Wi-Fi")
        self.btn_wifi_recover.connect("clicked", self.on_wifi_recover_clicked)
        wifi_bar.pack_start(self.btn_wifi_recover, False, False, 0)
        card_wifi.pack_start(wifi_bar, False, False, 2)

        self.wifi_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card_wifi.pack_start(self.wifi_box, False, False, 4)

        self.wifi_hw_lbl = Gtk.Label(label="")
        self.wifi_hw_lbl.set_xalign(0)
        self.wifi_hw_lbl.set_line_wrap(True)
        self.wifi_hw_lbl.set_max_width_chars(68)
        self.wifi_hw_lbl.set_selectable(True)
        self.wifi_hw_lbl.get_style_context().add_class("sos-mono")
        card_wifi.pack_start(self.wifi_hw_lbl, False, False, 2)
        self.body.pack_start(card_wifi, False, False, 0)

        card_iface = make_card("Interfaces de red")
        self.iface_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card_iface.pack_start(self.iface_box, False, False, 0)

        btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_refresh = Gtk.Button(label="Actualizar estado")
        btn_refresh.connect("clicked", lambda *_: self.refresh())
        btn_bar.pack_start(btn_refresh, False, False, 0)

        btn_dhcp = Gtk.Button(label="Renovar DHCP")
        btn_dhcp.connect("clicked", self.on_renew_dhcp)
        btn_bar.pack_start(btn_dhcp, False, False, 0)
        card_iface.pack_start(btn_bar, False, False, 4)
        self.body.pack_start(card_iface, False, False, 0)

        card_route = make_card("Enrutamiento y DNS")
        self.gw_lbl = Gtk.Label(label="—")
        self.gw_lbl.set_xalign(0)
        self.gw_lbl.get_style_context().add_class("sos-mono")
        card_route.pack_start(make_setting_row("Puerta de enlace", "Ruta por defecto hacia internet", self.gw_lbl), False, False, 0)

        self.dns_lbl = Gtk.Label(label="—")
        self.dns_lbl.set_xalign(0)
        self.dns_lbl.get_style_context().add_class("sos-mono")
        card_route.pack_start(make_setting_row("Servidores DNS", "Leídos de /etc/resolv.conf", self.dns_lbl), False, False, 0)
        self.body.pack_start(card_route, False, False, 0)

        self.refresh()

    def _split_nmcli_escaped(self, line):
        """Divide una línea de 'nmcli -t' respetando ':' escapados con '\\:'."""
        fields = []
        buf = []
        esc = False
        for ch in line:
            if esc:
                buf.append(ch)
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == ":":
                fields.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        fields.append("".join(buf))
        return fields

    def refresh(self):
        for child in self.iface_box.get_children():
            self.iface_box.remove(child)

        ok, out, _ = run_cmd(["ip", "-br", "addr"])
        if ok and out:
            for line in out.splitlines():
                parts = line.split()
                if len(parts) >= 2:
                    name = parts[0]
                    state = parts[1]
                    addrs = "  ".join(parts[2:]) if len(parts) > 2 else "Sin IP asignada"
                    badge = Gtk.Label(label=state)
                    badge.get_style_context().add_class("sos-badge")
                    self.iface_box.pack_start(make_setting_row(name, addrs, badge), False, False, 0)
        else:
            lbl = Gtk.Label(label="No se pudo consultar 'ip -br addr'.")
            lbl.set_xalign(0)
            self.iface_box.pack_start(lbl, False, False, 0)
        self.iface_box.show_all()

        ok_r, out_r, _ = run_cmd(["ip", "route", "show", "default"])
        self.gw_lbl.set_text(out_r.splitlines()[0] if ok_r and out_r else "Sin ruta por defecto")

        dns_list = []
        try:
            for line in Path("/etc/resolv.conf").read_text(errors="replace").splitlines():
                line = line.strip()
                if line.startswith("nameserver"):
                    dns_list.append(line.split()[1])
        except Exception:
            pass
        self.dns_lbl.set_text(", ".join(dns_list) if dns_list else "No configurados")

        self.scan_wifi(rescan=False)

    def _probe_wireless_hardware(self) -> list[str]:
        """Inspecciona buses PCIe, USB y RFKILL desde /sys sin depender de lspci/lsusb."""
        notes = []
        # 1. PCIe Network Controllers (clase 0x0280xx = Wireless, o subclases 0x02xxxx sin driver)
        pci_root = Path("/sys/bus/pci/devices")
        if pci_root.is_dir():
            for dev in sorted(pci_root.iterdir()):
                try:
                    cls_hex = (dev / "class").read_text(encoding="utf-8").strip().lower()
                    if not cls_hex.startswith("0x0280"):
                        continue
                    vid = (dev / "vendor").read_text(encoding="utf-8").strip().lower().replace("0x", "")
                    did = (dev / "device").read_text(encoding="utf-8").strip().lower().replace("0x", "")
                    drv = (dev / "driver").resolve().name if (dev / "driver").exists() else "SIN DRIVER"
                    hint = ""
                    if f"{vid}:{did}" == "14e4:4365":
                        hint = " [Broadcom BCM43142: chip propietario sin driver libre en mainline]"
                    elif drv == "SIN DRIVER":
                        hint = " [actualiza el paquete de módulos Wi-Fi del kernel SOS]"
                    notes.append(f"PCIe Wi-Fi [{vid}:{did}] ({dev.name}) -> driver: {drv}{hint}")
                except OSError:
                    pass

        # 2. USB Wi-Fi / ZeroCD adapters
        usb_wifi_vendors = {"0bda", "0e8d", "148f", "2357", "0cf3", "0b05", "2001", "7392", "a69c", "13b1", "0846"}
        usb_root = Path("/sys/bus/usb/devices")
        if usb_root.is_dir():
            for udev in sorted(usb_root.iterdir()):
                vid_f = udev / "idVendor"
                pid_f = udev / "idProduct"
                if not (vid_f.is_file() and pid_f.is_file()):
                    continue
                try:
                    vid = vid_f.read_text(encoding="utf-8").strip().lower()
                    pid = pid_f.read_text(encoding="utf-8").strip().lower()
                    prod = (udev / "product").read_text(encoding="utf-8", errors="replace").strip() if (udev / "product").is_file() else ""
                    prod_l = prod.lower()
                    is_wlan_kw = any(k in prod_l for k in ("wlan", "802.11", "wireless", "wifi", "wi-fi", "nic"))
                    if vid not in usb_wifi_vendors and not is_wlan_kw:
                        continue
                    if any(k in prod_l for k in ("camera", "webcam", "audio", "mouse", "keyboard", "card reader", "hub")):
                        continue
                    ifaces_drvs = []
                    for sub in sorted(usb_root.glob(f"{udev.name}:*")):
                        if (sub / "driver").exists():
                            ifaces_drvs.append((sub / "driver").resolve().name)
                    drv_str = ",".join(sorted(set(ifaces_drvs))) if ifaces_drvs else "SIN DRIVER"
                    extra = " [Modo CD-ROM ZeroCD: pulsa Desbloquear]" if drv_str == "usb-storage" else ""
                    notes.append(f"USB [{vid}:{pid}] {prod or 'Adaptador USB'} -> driver: {drv_str}{extra}")
                except OSError:
                    pass

        # 3. Estado RFKILL
        rfk_root = Path("/sys/class/rfkill")
        if rfk_root.is_dir():
            for rf in sorted(rfk_root.glob("rfkill*")):
                try:
                    rt = (rf / "type").read_text(encoding="utf-8").strip()
                    if rt not in ("wlan", "wifi"):
                        continue
                    rn = (rf / "name").read_text(encoding="utf-8").strip()
                    rs = (rf / "soft").read_text(encoding="utf-8").strip()
                    rh = (rf / "hard").read_text(encoding="utf-8").strip()
                    if rs == "1" or rh == "1":
                        notes.append(f"RFKILL {rn}: bloqueado (soft={rs}, hard={rh}) -> pulsa «Desbloquear / Detectar hardware Wi-Fi»")
                except OSError:
                    pass
        return notes

    def on_wifi_recover_clicked(self, _btn):
        self.btn_wifi_recover.set_sensitive(False)
        self.win.notify("Desbloqueando RFKILL, conmutando USB Wi-Fi y recargando interfaces...", "info")
        import threading

        def work():
            run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", "wifi-recover"], timeout=15)
            run_cmd(["nmcli", "radio", "wifi", "on"], timeout=6)
            import time
            time.sleep(1.2)
            GLib.idle_add(self._after_wifi_recover)

        threading.Thread(target=work, daemon=True).start()

    def _after_wifi_recover(self):
        self.btn_wifi_recover.set_sensitive(True)
        self.refresh()
        self.scan_wifi(rescan=True)
        return False

    def scan_wifi(self, rescan=False):
        if not shutil.which("nmcli"):
            self.wifi_state_lbl.set_text("nmcli no disponible")
            self.wifi_switch.set_sensitive(False)
            self.btn_wifi_scan.set_sensitive(False)
            for child in self.wifi_box.get_children():
                self.wifi_box.remove(child)
            lbl = Gtk.Label(label="NetworkManager (nmcli) no está instalado o activo.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sos-row-desc")
            self.wifi_box.pack_start(lbl, False, False, 0)
            self.wifi_box.show_all()
            return

        self.btn_wifi_scan.set_sensitive(False)
        import threading

        def work():
            if rescan:
                run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", "wifi-recover"], timeout=12)
            ok_rad, out_rad, _ = run_cmd(["nmcli", "radio", "wifi"], timeout=5)
            radio_on = ok_rad and out_rad.strip().lower() == "enabled"

            ok_dev, out_dev, _ = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=5)
            wifi_devs = []
            if ok_dev and out_dev:
                for ln in out_dev.splitlines():
                    parts = self._split_nmcli_escaped(ln)
                    if len(parts) >= 4 and parts[1] == "wifi":
                        wifi_devs.append((parts[0], parts[2], parts[3]))

            # Si no aparece ningún dispositivo Wi-Fi todavía, intentar un auto-desbloqueo silencioso una vez
            if not wifi_devs and not getattr(self, "_auto_recovered_once", False):
                self._auto_recovered_once = True
                run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", "wifi-recover"], timeout=12)
                ok_rad, out_rad, _ = run_cmd(["nmcli", "radio", "wifi"], timeout=5)
                radio_on = ok_rad and out_rad.strip().lower() == "enabled"
                ok_dev, out_dev, _ = run_cmd(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "dev"], timeout=5)
                if ok_dev and out_dev:
                    for ln in out_dev.splitlines():
                        parts = self._split_nmcli_escaped(ln)
                        if len(parts) >= 4 and parts[1] == "wifi":
                            wifi_devs.append((parts[0], parts[2], parts[3]))

            networks = []
            if radio_on and wifi_devs:
                cmd = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"]
                if rescan:
                    cmd.extend(["--rescan", "yes"])
                ok_w, out_w, _ = run_cmd(cmd, timeout=15)
                if ok_w and out_w:
                    seen = {}
                    for ln in out_w.splitlines():
                        parts = self._split_nmcli_escaped(ln)
                        if len(parts) >= 4:
                            in_use = parts[0].strip() == "*"
                            ssid = parts[1].strip()
                            if not ssid:
                                continue
                            try:
                                sig = int(parts[2].strip() or 0)
                            except ValueError:
                                sig = 0
                            sec = parts[3].strip() or "Abierta"
                            prev = seen.get(ssid)
                            if not prev or in_use or sig > prev["signal"]:
                                seen[ssid] = {"in_use": in_use, "ssid": ssid, "signal": sig, "security": sec}
                    networks = sorted(seen.values(), key=lambda x: (not x["in_use"], -x["signal"], x["ssid"].lower()))

            GLib.idle_add(self._render_wifi, radio_on, wifi_devs, networks)

        threading.Thread(target=work, daemon=True).start()

    def _render_wifi(self, radio_on, wifi_devs, networks):
        self._loading_wifi = True
        try:
            self.wifi_switch.set_sensitive(True)
            self.wifi_switch.set_active(radio_on)
            self.btn_wifi_scan.set_sensitive(radio_on and bool(wifi_devs))

            active_conn = next((conn for _d, st, conn in wifi_devs if st.startswith("connected") and conn), "")
            if not wifi_devs:
                self.wifi_state_lbl.set_text("Sin hardware Wi-Fi")
            elif not radio_on:
                self.wifi_state_lbl.set_text("Wi-Fi desactivado")
            elif active_conn:
                self.wifi_state_lbl.set_text(f"Conectado: {active_conn}")
            else:
                self.wifi_state_lbl.set_text("Desconectado")
        finally:
            self._loading_wifi = False

        for child in self.wifi_box.get_children():
            self.wifi_box.remove(child)

        if not wifi_devs:
            lbl = Gtk.Label(label="No se detectó ninguna interfaz inalámbrica activa en NetworkManager.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sos-row-desc")
            self.wifi_box.pack_start(lbl, False, False, 0)
        elif not radio_on:
            lbl = Gtk.Label(label="El adaptador Wi-Fi está apagado. Actívalo arriba para buscar redes.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sos-row-desc")
            self.wifi_box.pack_start(lbl, False, False, 0)
        elif not networks:
            lbl = Gtk.Label(label="No se encontraron redes Wi-Fi cercanas. Pulsa «Buscar redes Wi-Fi» para escanear.")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sos-row-desc")
            self.wifi_box.pack_start(lbl, False, False, 0)
        else:
            for net in networks[:15]:
                ssid = net["ssid"]
                sig = net["signal"]
                sec = net["security"]
                in_use = net["in_use"]
                desc = f"Señal: {sig}% · Seguridad: {sec}"
                ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                if in_use:
                    b_act = Gtk.Label(label="Conectada")
                    b_act.get_style_context().add_class("sos-badge")
                    ctrl.pack_start(b_act, False, False, 0)
                    btn_disc = Gtk.Button(label="Desconectar")
                    btn_disc.connect("clicked", lambda _b, dev=wifi_devs[0][0]: self._wifi_disconnect(dev))
                    ctrl.pack_start(btn_disc, False, False, 0)
                else:
                    btn_conn = Gtk.Button(label="Conectar")
                    btn_conn.get_style_context().add_class("suggested-action")
                    btn_conn.connect("clicked", lambda _b, n=net: self._wifi_connect_prompt(n))
                    ctrl.pack_start(btn_conn, False, False, 0)
                self.wifi_box.pack_start(make_setting_row(ssid, desc, ctrl), False, False, 0)

        hw_notes = self._probe_wireless_hardware()
        if not wifi_devs and hw_notes:
            self.wifi_hw_lbl.set_text("Diagnóstico de hardware detectado:\n• " + "\n• ".join(hw_notes))
            self.wifi_hw_lbl.show()
        elif any("RFKILL" in n for n in hw_notes):
            self.wifi_hw_lbl.set_text("Aviso de radio:\n• " + "\n• ".join(hw_notes))
            self.wifi_hw_lbl.show()
        else:
            self.wifi_hw_lbl.set_text("")
            self.wifi_hw_lbl.hide()

        self.wifi_box.show_all()
        return False

    def on_wifi_radio_toggled(self, switch, _pspec):
        if self._loading_wifi or not shutil.which("nmcli"):
            return
        state = "on" if switch.get_active() else "off"
        if state == "on":
            run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", "wifi-recover"], timeout=10)
        ok, _, err = run_cmd(["nmcli", "radio", "wifi", state], timeout=8)
        if not ok:
            self.win.notify(f"Error cambiando estado Wi-Fi: {err}", "warning")
        self.scan_wifi(rescan=(state == "on"))

    def _wifi_disconnect(self, dev_name):
        ok, _, err = run_cmd(["nmcli", "dev", "disconnect", dev_name], timeout=10)
        if ok:
            self.win.notify(f"Interfaz {dev_name} desconectada.", "info")
        else:
            self.win.notify(f"No se pudo desconectar {dev_name}: {err}", "warning")
        self.refresh()

    def _wifi_connect_prompt(self, net):
        ssid = net["ssid"]
        sec = net["security"]
        needs_pw = sec not in ("", "--", "Abierta", "none")
        password = ""
        if needs_pw:
            dlg = Gtk.Dialog(title=f"Conectar a {ssid}", transient_for=self.win, flags=Gtk.DialogFlags.MODAL)
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Conectar", Gtk.ResponseType.OK)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.set_default_size(360, -1)
            area = dlg.get_content_area()
            area.set_spacing(10)
            area.set_border_width(16)
            lbl = Gtk.Label(label=f"Introduce la contraseña Wi-Fi para «{ssid}» ({sec}):")
            lbl.set_xalign(0)
            lbl.set_line_wrap(True)
            area.pack_start(lbl, False, False, 0)
            entry = Gtk.Entry()
            entry.set_visibility(False)
            entry.set_invisible_char("•")
            entry.set_activates_default(True)
            area.pack_start(entry, False, False, 0)
            dlg.show_all()
            resp = dlg.run()
            password = entry.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
                return

        self.win.notify(f"Conectando a «{ssid}»...", "info")
        import threading

        def work():
            if password:
                # Pasar la clave Wi-Fi por stdin (--ask) para que NUNCA sea visible en `ps aux` / `/proc/<pid>/cmdline`
                try:
                    p = subprocess.run(
                        ["nmcli", "--ask", "dev", "wifi", "connect", ssid],
                        input=password + "\n",
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        timeout=25,
                    )
                    ok, out, err = (p.returncode == 0), p.stdout.strip(), p.stderr.strip()
                except Exception as exc:
                    ok, out, err = False, "", str(exc)
            else:
                ok, out, err = run_cmd(["nmcli", "dev", "wifi", "connect", ssid], timeout=25)
            def done():
                if ok:
                    self.win.notify(f"Conectado correctamente a «{ssid}».", "info")
                else:
                    self.win.notify(f"Error al conectar a «{ssid}»: {err or out}", "error")
                self.refresh()
                return False
            GLib.idle_add(done)

        threading.Thread(target=work, daemon=True).start()

    def on_renew_dhcp(self, _btn):
        script = """
if command -v dhcpcd >/dev/null 2>&1; then
    dhcpcd -n || dhcpcd
elif command -v dhclient >/dev/null 2>&1; then
    dhclient -r && dhclient
else
    echo "No se encontró dhcpcd ni dhclient instalado." >&2
    exit 1
fi
"""
        ok, _, err = run_as_root_with_dialog(self.win, script, "Renovar la concesión DHCP de red.")
        if ok:
            self.win.notify("Concesión DHCP renovada correctamente.", "info")
            self.refresh()
        else:
            self.win.notify(f"No se pudo renovar DHCP: {err}", "error")


# 1B. BLUETOOTH
class BluetoothPanel(BasePanel):
    panel_id = "bluetooth"
    category = "CONECTIVIDAD"
    title = "Bluetooth"
    subtitle = "Gestión de adaptador Bluetooth y emparejamiento de dispositivos (BlueZ)."
    icon_name = "bluetooth-symbolic"
    keywords = "bluetooth bluez audio auriculares raton teclado emparejar conectar"

    def build(self):
        card_ctrl = make_card("Adaptador Bluetooth")
        self.bt_status_lbl = Gtk.Label(label="Comprobando...")
        self.bt_status_lbl.get_style_context().add_class("sos-badge")

        ctrl_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ctrl_btns.pack_start(self.bt_status_lbl, False, False, 0)
        btn_on = Gtk.Button(label="Activar")
        btn_on.get_style_context().add_class("suggested-action")
        btn_on.connect("clicked", lambda *_: self._set_power(True))
        btn_off = Gtk.Button(label="Desactivar")
        btn_off.connect("clicked", lambda *_: self._set_power(False))
        ctrl_btns.pack_start(btn_on, False, False, 0)
        ctrl_btns.pack_start(btn_off, False, False, 0)
        card_ctrl.pack_start(
            make_setting_row("Estado del adaptador", "Enciende o apaga la radio Bluetooth del equipo", ctrl_btns),
            False, False, 0,
        )
        self.body.pack_start(card_ctrl, False, False, 0)

        card_dev = make_card("Dispositivos Bluetooth")
        top_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_bt_scan = Gtk.Button(label="Buscar dispositivos (6 s)")
        self.btn_bt_scan.get_style_context().add_class("suggested-action")
        self.btn_bt_scan.connect("clicked", self.on_scan)
        btn_bt_ref = Gtk.Button(label="Actualizar lista")
        btn_bt_ref.connect("clicked", lambda *_: self.refresh())
        top_btns.pack_start(self.btn_bt_scan, False, False, 0)
        top_btns.pack_start(btn_bt_ref, False, False, 0)
        card_dev.pack_start(top_btns, False, False, 4)

        self.dev_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card_dev.pack_start(self.dev_box, False, False, 4)
        self.body.pack_start(card_dev, False, False, 0)

        self.refresh()

    def _set_power(self, on):
        if not shutil.which("bluetoothctl"):
            self.win.notify("bluetoothctl no está disponible.", "warning")
            return
        ok, _, err = run_cmd(["bluetoothctl", "power", "on" if on else "off"])
        if ok:
            self.win.notify(f"Bluetooth {'activado' if on else 'desactivado'}.", "info")
        else:
            self.win.notify(f"No se pudo cambiar el estado de Bluetooth: {err}", "warning")
        self.refresh()

    def on_scan(self, _btn):
        if not shutil.which("bluetoothctl"):
            self.win.notify("bluetoothctl no está disponible.", "warning")
            return
        self.btn_bt_scan.set_sensitive(False)
        self.win.notify("Buscando dispositivos Bluetooth durante 6 segundos...", "info")

        import threading
        def work():
            run_cmd(["bluetoothctl", "--timeout", "6", "scan", "on"], timeout=10)
            GLib.idle_add(self._finish_scan)

        threading.Thread(target=work, daemon=True).start()

    def _finish_scan(self):
        self.btn_bt_scan.set_sensitive(True)
        self.refresh()
        return False

    def refresh(self):
        for child in self.dev_box.get_children():
            self.dev_box.remove(child)

        if not shutil.which("bluetoothctl"):
            self.bt_status_lbl.set_text("No instalado")
            lbl = Gtk.Label(label="BlueZ / bluetoothctl no está disponible en el sistema.")
            lbl.set_xalign(0)
            self.dev_box.pack_start(lbl, False, False, 0)
            self.dev_box.show_all()
            return

        ok_s, out_s, _ = run_cmd(["bluetoothctl", "show"])
        if ok_s and "Powered: yes" in out_s:
            self.bt_status_lbl.set_text("Activo")
        elif ok_s:
            self.bt_status_lbl.set_text("Apagado")
        else:
            self.bt_status_lbl.set_text("Sin adaptador")

        ok_d, out_d, _ = run_cmd(["bluetoothctl", "devices"])
        devices = []
        if ok_d and out_d:
            for line in out_d.splitlines():
                parts = line.split(" ", 2)
                if len(parts) >= 3 and parts[0] == "Device":
                    devices.append((parts[1], parts[2]))

        if not devices:
            lbl = Gtk.Label(label="No hay dispositivos Bluetooth detectados todavía. Pulsa «Buscar dispositivos».")
            lbl.set_xalign(0)
            lbl.get_style_context().add_class("sos-row-desc")
            self.dev_box.pack_start(lbl, False, False, 0)
        else:
            for mac, name in devices:
                btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
                b_conn = Gtk.Button(label="Conectar")
                b_conn.connect("clicked", lambda _b, m=mac, n=name: self._dev_action("connect", m, n))
                b_disc = Gtk.Button(label="Desconectar")
                b_disc.connect("clicked", lambda _b, m=mac, n=name: self._dev_action("disconnect", m, n))
                btns.pack_start(b_conn, False, False, 0)
                btns.pack_start(b_disc, False, False, 0)
                self.dev_box.pack_start(make_setting_row(name, mac, btns), False, False, 0)

        self.dev_box.show_all()

    def _dev_action(self, action, mac, name):
        ok, _, err = run_cmd(["bluetoothctl", action, mac], timeout=12)
        if ok:
            self.win.notify(f"{name}: {action} ejecutado.", "info")
        else:
            self.win.notify(f"Error en {action} ({name}): {err}", "warning")
        self.refresh()


def xfconf_get_array(channel, prop):
    if not shutil.which("xfconf-query"):
        return []
    ok, out, _ = run_cmd(["xfconf-query", "-c", channel, "-p", prop])
    if not ok or not out:
        return []
    items = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("Value is an array"):
            continue
        items.append(s)
    return items


def xfconf_set_array(channel, prop, values, val_type="string"):
    if not shutil.which("xfconf-query"):
        return False, "xfconf-query no está disponible"
    if not values:
        return False, "Lista de valores vacía"
    run_cmd(["xfconf-query", "-c", channel, "-p", prop, "-r"])
    cmd = ["xfconf-query", "-c", channel, "-p", prop, "-n", "-a"]
    for v in values:
        cmd.extend(["-t", val_type, "-s", str(v)])
    ok, out, err = run_cmd(cmd)
    return ok, err or out


# 2. APARIENCIA (Apariencia SOS — estilo Zorin Appearance integrado)
class AppearancePanel(BasePanel):
    panel_id = "appearance"
    category = "PERSONALIZACIÓN"
    title = "Apariencia"
    subtitle = "Diseño del escritorio, temas, color de acento, interfaz y tipografía de MyKOS SOS."
    icon_name = "preferences-desktop-theme-symbolic"
    keywords = "apariencia diseño layout tema oscuro claro acento color fondo wallpaper iconos cursor fuente dpi barra tareas dock ventanas compositor zorin"

    ACCENT_COLORS = [
        ("Azul MyKOS", "#15a6f0"),
        ("Esmeralda", "#26a269"),
        ("Naranja Taller", "#e66100"),
        ("Carmesí", "#c01c28"),
        ("Violeta", "#813d9c"),
        ("Grafito", "#5e5c64"),
    ]

    APPEARANCE_CSS = b"""
    .sos-layout-btn {
        padding: 12px;
        border-radius: 12px;
        border: 1px solid @borders;
        background-color: @theme_bg_color;
    }
    .sos-layout-btn:hover {
        border-color: #15a6f0;
    }
    .sos-preview-screen {
        min-width: 136px;
        min-height: 76px;
        border-radius: 8px;
        background: linear-gradient(135deg, #1b3a57, #275d7a);
        border: 1px solid alpha(#000000, 0.25);
        padding: 4px;
    }
    .sos-preview-bar {
        min-height: 11px;
        border-radius: 3px;
        background-color: alpha(#ffffff, 0.90);
    }
    .sos-preview-dock {
        min-height: 12px;
        min-width: 68px;
        border-radius: 6px;
        background-color: alpha(#ffffff, 0.92);
    }
    .sos-preview-win {
        min-width: 58px;
        min-height: 30px;
        border-radius: 4px;
        background-color: alpha(#ffffff, 0.22);
        border: 1px solid alpha(#ffffff, 0.35);
    }
    .sos-accent-btn {
        min-width: 28px;
        min-height: 28px;
        padding: 0;
        border-radius: 999px;
        border: 2px solid alpha(#000000, 0.18);
    }
    .sos-accent-btn:hover {
        border-color: @theme_fg_color;
    }
    .sos-warn-box {
        background-color: alpha(#e66100, 0.12);
        border: 1px solid alpha(#e66100, 0.45);
        border-radius: 8px;
        padding: 8px 12px;
    }
    """

    def build(self):
        self._loading = True
        self._accent_provider = None
        self._load_appearance_css()

        self.tabs_stack = Gtk.Stack()
        self.tabs_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.tabs_stack.set_transition_duration(150)

        switcher = Gtk.StackSwitcher()
        switcher.set_stack(self.tabs_stack)
        switcher.set_halign(Gtk.Align.CENTER)
        switcher.set_margin_bottom(12)
        self.body.pack_start(switcher, False, False, 0)

        self.tabs_stack.add_titled(self._build_layout_tab(), "layout", "Diseño")
        self.tabs_stack.add_titled(self._build_theme_tab(), "theme", "Tema")
        self.tabs_stack.add_titled(self._build_interface_tab(), "interface", "Interfaz")
        self.tabs_stack.add_titled(self._build_fonts_tab(), "fonts", "Fuentes")
        self.body.pack_start(self.tabs_stack, True, True, 0)

        self._loading = False

    def _load_appearance_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(self.APPEARANCE_CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
        )

    # --- Pestaña 1: Diseño ---
    def _build_layout_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        card_presets = make_card("Perfiles de escritorio")
        presets_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        presets_row.set_homogeneous(True)
        presets_row.pack_start(
            self._make_layout_card(
                "Zorin / Windows",
                "Barra inferior completa y botones a la derecha",
                "bottom_full",
                lambda *_: self._apply_layout_preset("zorin"),
            ),
            True, True, 0,
        )
        presets_row.pack_start(
            self._make_layout_card(
                "Dock (macOS)",
                "Dock inferior centrado y botones a la izquierda",
                "dock",
                lambda *_: self._apply_layout_preset("macos"),
            ),
            True, True, 0,
        )
        presets_row.pack_start(
            self._make_layout_card(
                "Clásico XFCE",
                "Barra superior compacta tradicional",
                "top_full",
                lambda *_: self._apply_layout_preset("classic"),
            ),
            True, True, 0,
        )
        card_presets.pack_start(presets_row, False, False, 4)
        page.pack_start(card_presets, False, False, 0)

        card_panel = make_card("Ajustes del panel principal")

        pos_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_bottom = Gtk.Button(label="Abajo")
        btn_bottom.connect("clicked", lambda *_: self.on_panel_pos("bottom"))
        btn_top = Gtk.Button(label="Arriba")
        btn_top.connect("clicked", lambda *_: self.on_panel_pos("top"))
        pos_box.pack_start(btn_bottom, False, False, 0)
        pos_box.pack_start(btn_top, False, False, 0)
        card_panel.pack_start(
            make_setting_row("Posición del panel", "Coloca la barra principal arriba o abajo", pos_box),
            False, False, 0,
        )

        cur_size_str = xfconf_get("xfce4-panel", "/panels/panel-1/size", "36")
        try:
            cur_size = max(24, min(56, int(cur_size_str)))
        except ValueError:
            cur_size = 36
        self.panel_size_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 24, 56, 2)
        self.panel_size_scale.set_size_request(190, -1)
        self.panel_size_scale.set_digits(0)
        self.panel_size_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.panel_size_scale.set_value(cur_size)
        self.panel_size_scale.connect("value-changed", self.on_panel_size_changed)
        card_panel.pack_start(
            make_setting_row("Altura del panel (px)", "Ajusta el grosor de la barra de tareas", self.panel_size_scale),
            False, False, 0,
        )

        self.autohide_combo = Gtk.ComboBoxText()
        for aid, aname in [("0", "Nunca"), ("1", "Inteligente"), ("2", "Siempre")]:
            self.autohide_combo.append(aid, aname)
        cur_hide = xfconf_get("xfce4-panel", "/panels/panel-1/autohide-behavior", "0")
        self.autohide_combo.set_active_id(cur_hide if cur_hide in ("0", "1", "2") else "0")
        self.autohide_combo.connect("changed", self.on_autohide_changed)
        card_panel.pack_start(
            make_setting_row("Ocultar automáticamente", "Esconde el panel cuando una ventana lo cubre", self.autohide_combo),
            False, False, 0,
        )

        self.tasklist_combo = Gtk.ComboBoxText()
        self.tasklist_combo.append("icons", "Solo iconos (moderno)")
        self.tasklist_combo.append("labels", "Iconos y texto (clásico)")
        self.tasklist_combo.set_active_id(self._detect_tasklist_style())
        self.tasklist_combo.connect("changed", self.on_tasklist_style_changed)
        card_panel.pack_start(
            make_setting_row("Lista de ventanas", "Muestra solo iconos o icono con título en la barra", self.tasklist_combo),
            False, False, 0,
        )

        self.app_menu_combo = Gtk.ComboBoxText()
        for mid, mname in [
            ("icon_mykos", "Icono + 'MyKOS' (menú moderno MyKOS)"),
            ("icon_only", "Solo icono de inicio (menú moderno MyKOS)"),
            ("icon_apps", "Icono + 'Aplicaciones' (menú moderno MyKOS)"),
            ("classic", "Menú clásico XFCE"),
        ]:
            self.app_menu_combo.append(mid, mname)
        self.app_menu_combo.set_active_id(self._detect_app_menu_style())
        self.app_menu_combo.connect("changed", self.on_app_menu_style_changed)
        card_panel.pack_start(
            make_setting_row("Menú de Inicio / Aplicaciones", "Usa el lanzador moderno estilo Zorin/Windows con buscador y favoritos", self.app_menu_combo),
            False, False, 0,
        )

        btn_test_app_menu = Gtk.Button(label="Probar menú de inicio ahora")
        btn_test_app_menu.connect("clicked", self.on_test_app_menu)
        card_panel.pack_start(
            make_setting_row("Vista previa del menú de inicio", "Abre el lanzador moderno MyKOS SOS con categorías, buscador y anclados", btn_test_app_menu),
            False, False, 0,
        )

        panel_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_normalize = Gtk.Button(label="Ordenar barra ahora")
        btn_normalize.get_style_context().add_class("suggested-action")
        btn_normalize.connect("clicked", self.on_normalize_panel)
        btn_restart_panel = Gtk.Button(label="Recargar panel")
        btn_restart_panel.connect("clicked", self.on_restart_panel)
        panel_btns.pack_start(btn_normalize, False, False, 0)
        panel_btns.pack_start(btn_restart_panel, False, False, 0)
        card_panel.pack_start(
            make_setting_row("Barra única y orden limpio", "Oculta paneles extra, ordena plugins y refresca XFCE", panel_btns),
            False, False, 0,
        )

        page.pack_start(card_panel, False, False, 0)

        card_borders = make_card("Bordes y estilo de la barra")
        panel_style_cfg = self._load_panel_config().get("panel_style", {})

        self.panel_radius_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 24, 2)
        self.panel_radius_scale.set_size_request(190, -1)
        self.panel_radius_scale.set_digits(0)
        self.panel_radius_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.panel_radius_scale.set_value(int(panel_style_cfg.get("radius", 0)))
        self.panel_radius_scale.connect("value-changed", self.on_panel_style_changed)
        card_borders.pack_start(
            make_setting_row("Esquinas redondeadas (px)", "Redondea las esquinas de la barra de tareas", self.panel_radius_scale),
            False, False, 0,
        )

        self.panel_border_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 4, 1)
        self.panel_border_scale.set_size_request(190, -1)
        self.panel_border_scale.set_digits(0)
        self.panel_border_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.panel_border_scale.set_value(int(panel_style_cfg.get("border_width", 0)))
        self.panel_border_scale.connect("value-changed", self.on_panel_style_changed)
        card_borders.pack_start(
            make_setting_row("Grosor del borde (px)", "Añade un contorno visible alrededor de la barra (0 = sin borde)", self.panel_border_scale),
            False, False, 0,
        )

        border_color_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.panel_border_mode_combo = Gtk.ComboBoxText()
        for bmid, bmname in [
            ("subtle_light", "Sutil claro"),
            ("subtle_dark", "Sutil oscuro"),
            ("accent", "Color de acento"),
            ("custom", "Personalizado"),
        ]:
            self.panel_border_mode_combo.append(bmid, bmname)
        b_mode = panel_style_cfg.get("border_mode", "subtle_light")
        self.panel_border_mode_combo.set_active_id(
            b_mode if b_mode in ("subtle_light", "subtle_dark", "accent", "custom") else "subtle_light"
        )
        self.panel_border_mode_combo.connect("changed", self.on_panel_style_changed)

        self.panel_border_color_btn = Gtk.ColorButton()
        rgba = Gdk.RGBA()
        if not rgba.parse(panel_style_cfg.get("border_color", "#ffffff")):
            rgba.parse("#ffffff")
        self.panel_border_color_btn.set_rgba(rgba)
        self.panel_border_color_btn.set_tooltip_text("Color personalizado del borde")
        self.panel_border_color_btn.connect("color-set", self.on_panel_border_color_set)

        border_color_box.pack_start(self.panel_border_mode_combo, False, False, 0)
        border_color_box.pack_start(self.panel_border_color_btn, False, False, 0)
        card_borders.pack_start(
            make_setting_row("Color del borde", "Elige un estilo de borde o un color personalizado", border_color_box),
            False, False, 0,
        )

        self.panel_margin_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 16, 2)
        self.panel_margin_scale.set_size_request(190, -1)
        self.panel_margin_scale.set_digits(0)
        self.panel_margin_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.panel_margin_scale.set_value(int(panel_style_cfg.get("margin", 0)))
        self.panel_margin_scale.connect("value-changed", self.on_panel_style_changed)
        card_borders.pack_start(
            make_setting_row("Separación de los bordes (px)", "Separa la barra de los bordes de la pantalla (estilo flotante)", self.panel_margin_scale),
            False, False, 0,
        )

        border_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_apply_borders = Gtk.Button(label="Aplicar y recargar barra")
        btn_apply_borders.get_style_context().add_class("suggested-action")
        btn_apply_borders.connect("clicked", self.on_apply_panel_borders)
        btn_reset_borders = Gtk.Button(label="Restablecer")
        btn_reset_borders.connect("clicked", self.on_reset_panel_borders)
        border_btns.pack_start(btn_apply_borders, False, False, 0)
        border_btns.pack_start(btn_reset_borders, False, False, 0)
        card_borders.pack_start(
            make_setting_row("Aplicar estilo al panel", "Guarda el CSS en GTK3 y recarga xfce4-panel para ver los cambios", border_btns),
            False, False, 0,
        )

        page.pack_start(card_borders, False, False, 0)

        card_clock = make_card("Reloj y botón de apagado")

        self.clock_combo = Gtk.ComboBoxText()
        for cid, cname in [
            ("two_line", "2 líneas: Hora y fecha (09:09 / 21 nov)"),
            ("compact", "1 línea compacta (09:09)"),
            ("date_time", "1 línea con fecha (21 nov  09:09)"),
            ("seconds", "Hora con segundos y fecha"),
        ]:
            self.clock_combo.append(cid, cname)
        self.clock_combo.set_active_id(self._detect_clock_style())
        self.clock_combo.connect("changed", self.on_clock_style_changed)
        card_clock.pack_start(
            make_setting_row("Reloj del panel", "Al pulsar el reloj abre el panel grande MyKOS con calendario y notificaciones", self.clock_combo),
            False, False, 0,
        )

        cal_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_add_calendar = Gtk.Button(label="Poner en la barra")
        btn_add_calendar.get_style_context().add_class("suggested-action")
        btn_add_calendar.connect("clicked", self.on_add_calendar_to_panel)
        btn_test_calendar = Gtk.Button(label="Probar panel de reloj ahora")
        btn_test_calendar.connect("clicked", self.on_test_calendar_panel)
        cal_btns.pack_start(btn_add_calendar, False, False, 0)
        cal_btns.pack_start(btn_test_calendar, False, False, 0)
        card_clock.pack_start(
            make_setting_row("Panel de reloj y calendario", "Añade el acceso directo del panel grande junto al reloj o pruébalo ahora", cal_btns),
            False, False, 0,
        )

        self.power_combo = Gtk.ComboBoxText()
        for pid, pname in [
            ("icon_only", "Solo icono de encendido/apagado (menú MyKOS)"),
            ("user_only", "Solo nombre del usuario (menú MyKOS)"),
            ("icon_user", "Icono + nombre del usuario (menú MyKOS)"),
        ]:
            self.power_combo.append(pid, pname)
        self.power_combo.set_active_id(self._detect_actions_style())
        self.power_combo.connect("changed", self.on_actions_style_changed)
        card_clock.pack_start(
            make_setting_row("Botón de encendido/usuario", "Al pulsar abre el menú moderno MyKOS con las opciones elegidas", self.power_combo),
            False, False, 0,
        )

        power_opts_cfg = self._load_panel_config().get("power_options", {})
        opts_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.power_opt_checks = {}
        for opt_key, opt_label in [
            ("lock", "Bloquear"),
            ("logout", "Cerrar sesión"),
            ("suspend", "Suspender"),
            ("restart", "Reiniciar"),
            ("shutdown", "Apagar"),
        ]:
            chk = Gtk.CheckButton(label=opt_label)
            chk.set_active(bool(power_opts_cfg.get(opt_key, True)))
            chk.connect("toggled", self.on_power_options_toggled)
            self.power_opt_checks[opt_key] = chk
            opts_box.pack_start(chk, False, False, 0)
        card_clock.pack_start(
            make_setting_row("Opciones del menú MyKOS", "Elige qué acciones aparecen al desplegar el menú de encendido", opts_box),
            False, False, 0,
        )

        pwr_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_add_power = Gtk.Button(label="Poner en la barra")
        btn_add_power.get_style_context().add_class("suggested-action")
        btn_add_power.connect("clicked", self.on_add_power_to_panel)
        btn_test_power = Gtk.Button(label="Probar menú ahora")
        btn_test_power.connect("clicked", self.on_test_power_menu)
        pwr_btns.pack_start(btn_add_power, False, False, 0)
        pwr_btns.pack_start(btn_test_power, False, False, 0)
        card_clock.pack_start(
            make_setting_row("Botón de energía en la barra", "Añade el botón de menú MyKOS a la barra o pruébalo ahora", pwr_btns),
            False, False, 0,
        )

        self.power_pos_combo = Gtk.ComboBoxText()
        self.power_pos_combo.append("before_clock", "Junto al reloj (reloj en la esquina derecha)")
        self.power_pos_combo.append("far_right", "En la esquina derecha (después del reloj)")
        self.power_pos_combo.set_active_id("before_clock")
        self.power_pos_combo.connect("changed", self.on_power_pos_changed)
        card_clock.pack_start(
            make_setting_row("Orden en la esquina derecha", "Elige si el reloj o el botón de apagado queda al final", self.power_pos_combo),
            False, False, 0,
        )

        page.pack_start(card_clock, False, False, 0)
        return page

    def _make_layout_card(self, title, desc, preview_kind, callback):
        btn = Gtk.Button()
        btn.get_style_context().add_class("sos-layout-btn")
        btn.connect("clicked", callback)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        screen = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        screen.get_style_context().add_class("sos-preview-screen")
        screen.set_halign(Gtk.Align.CENTER)

        win_box = Gtk.Box()
        win_box.get_style_context().add_class("sos-preview-win")
        win_box.set_halign(Gtk.Align.CENTER)
        win_box.set_valign(Gtk.Align.CENTER)

        bar = Gtk.Box()
        if preview_kind == "top_full":
            bar.get_style_context().add_class("sos-preview-bar")
            screen.pack_start(bar, False, False, 0)
            screen.pack_start(win_box, True, True, 4)
        elif preview_kind == "dock":
            bar.get_style_context().add_class("sos-preview-dock")
            bar.set_halign(Gtk.Align.CENTER)
            screen.pack_start(win_box, True, True, 4)
            screen.pack_end(bar, False, False, 0)
        else:
            bar.get_style_context().add_class("sos-preview-bar")
            screen.pack_start(win_box, True, True, 4)
            screen.pack_end(bar, False, False, 0)

        t_lbl = Gtk.Label(label=title)
        t_lbl.get_style_context().add_class("sos-row-title")
        d_lbl = Gtk.Label(label=desc)
        d_lbl.set_line_wrap(True)
        d_lbl.set_justify(Gtk.Justification.CENTER)
        d_lbl.get_style_context().add_class("sos-row-desc")

        vbox.pack_start(screen, False, False, 0)
        vbox.pack_start(t_lbl, False, False, 0)
        vbox.pack_start(d_lbl, False, False, 0)
        btn.add(vbox)
        return btn

    # --- Pestaña 2: Tema ---
    def _build_theme_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        card_theme = make_card("Estilo y color")

        quick_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_light = Gtk.Button(label="Claro (Adwaita)")
        btn_light.connect("clicked", lambda *_: self._apply_quick_theme("Adwaita", False))
        btn_dark = Gtk.Button(label="Oscuro (Adwaita-dark)")
        btn_dark.connect("clicked", lambda *_: self._apply_quick_theme("Adwaita-dark", True))
        quick_box.pack_start(btn_light, False, False, 0)
        quick_box.pack_start(btn_dark, False, False, 0)
        card_theme.pack_start(
            make_setting_row("Modo rápido", "Cambia al instante entre aspecto claro y oscuro", quick_box),
            False, False, 0,
        )

        accent_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        for cname, hex_code in self.ACCENT_COLORS:
            swatch = Gtk.Button()
            swatch.set_tooltip_text(f"{cname} ({hex_code})")
            swatch.get_style_context().add_class("sos-accent-btn")
            p = Gtk.CssProvider()
            p.load_from_data(f"button {{ background-color: {hex_code}; background-image: none; }}".encode("utf-8"))
            swatch.get_style_context().add_provider(p, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 5)
            swatch.connect("clicked", lambda *_a, n=cname, h=hex_code: self._apply_accent_color(n, h))
            accent_box.pack_start(swatch, False, False, 0)
        btn_reset_accent = Gtk.Button(label="Restablecer")
        btn_reset_accent.connect("clicked", lambda *_: self._reset_accent_color())
        accent_box.pack_start(btn_reset_accent, False, False, 4)
        card_theme.pack_start(
            make_setting_row("Color de acento", "Color principal para botones, selecciones y controles GTK3", accent_box),
            False, False, 0,
        )

        self.theme_combo = Gtk.ComboBoxText()
        themes = self._discover_dirs(["/usr/share/themes", str(Path.home() / ".themes")])
        current_theme = xfconf_get("xsettings", "/Net/ThemeName", "Adwaita")
        if current_theme and current_theme not in themes:
            themes.insert(0, current_theme)
        for t in themes:
            self.theme_combo.append(t, t)
        self.theme_combo.set_active_id(current_theme)
        self.theme_combo.connect("changed", self.on_theme_changed)
        card_theme.pack_start(
            make_setting_row("Tema GTK y ventanas", "Estilo visual de aplicaciones y bordes de ventana", self.theme_combo),
            False, False, 0,
        )

        self.icon_combo = Gtk.ComboBoxText()
        icons = self._discover_dirs(["/usr/share/icons", str(Path.home() / ".icons")])
        current_icon = xfconf_get("xsettings", "/Net/IconThemeName", "Adwaita")
        if current_icon and current_icon not in icons:
            icons.insert(0, current_icon)
        for ic in icons:
            self.icon_combo.append(ic, ic)
        self.icon_combo.set_active_id(current_icon)
        self.icon_combo.connect("changed", self.on_icon_changed)
        card_theme.pack_start(
            make_setting_row("Pack de iconos", "Conjunto de iconos del sistema y escritorio", self.icon_combo),
            False, False, 0,
        )

        self.cursor_combo = Gtk.ComboBoxText()
        cursors = self._discover_cursor_themes()
        current_cursor = xfconf_get("xsettings", "/Gtk/CursorThemeName", "Adwaita")
        if current_cursor and current_cursor not in cursors:
            cursors.insert(0, current_cursor)
        for cur in cursors:
            self.cursor_combo.append(cur, cur)
        self.cursor_combo.set_active_id(current_cursor)
        self.cursor_combo.connect("changed", self.on_cursor_changed)
        card_theme.pack_start(
            make_setting_row("Tema de cursor", "Aspecto del puntero del ratón", self.cursor_combo),
            False, False, 0,
        )
        page.pack_start(card_theme, False, False, 0)

        card_bg = make_card("Fondo de escritorio")
        self.bg_chooser = Gtk.FileChooserButton(title="Elegir imagen de fondo", action=Gtk.FileChooserAction.OPEN)
        flt = Gtk.FileFilter()
        flt.set_name("Imágenes")
        for pattern in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"):
            flt.add_pattern(pattern)
        self.bg_chooser.add_filter(flt)
        self.bg_chooser.connect("file-set", self.on_bg_set)
        if os.path.isdir("/usr/share/backgrounds/sos"):
            self.bg_chooser.set_current_folder("/usr/share/backgrounds/sos")
        elif os.path.isdir("/usr/share/backgrounds"):
            self.bg_chooser.set_current_folder("/usr/share/backgrounds")
        card_bg.pack_start(
            make_setting_row("Imagen de fondo", "Aplica el fondo a todos los monitores en XFCE4", self.bg_chooser),
            False, False, 0,
        )

        self.bg_style_combo = Gtk.ComboBoxText()
        for sid, sname in [("5", "Zoom (recortar)"), ("4", "Escalado"), ("3", "Estirado"), ("1", "Centrado"), ("2", "Mosaico")]:
            self.bg_style_combo.append(sid, sname)
        self.bg_style_combo.set_active_id("5")
        self.bg_style_combo.connect("changed", self.on_bg_style_changed)
        card_bg.pack_start(
            make_setting_row("Ajuste de la imagen", "Cómo se adapta el fondo al tamaño del monitor", self.bg_style_combo),
            False, False, 0,
        )
        page.pack_start(card_bg, False, False, 0)
        return page

    # --- Pestaña 3: Interfaz ---
    def _build_interface_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        card_win = make_card("Ventanas")
        btn_pos_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_right = Gtk.Button(label="Derecha (Clásico)")
        btn_right.connect("clicked", lambda *_: self.on_win_buttons_pos("right"))
        btn_left = Gtk.Button(label="Izquierda (macOS)")
        btn_left.connect("clicked", lambda *_: self.on_win_buttons_pos("left"))
        btn_pos_box.pack_start(btn_right, False, False, 0)
        btn_pos_box.pack_start(btn_left, False, False, 0)
        card_win.pack_start(
            make_setting_row("Botones de ventana", "Ubicación de cerrar, minimizar y maximizar", btn_pos_box),
            False, False, 0,
        )
        page.pack_start(card_win, False, False, 0)

        card_icons = make_card("Iconos en el escritorio")
        desktop_toggles = [
            ("Carpeta Personal", "Muestra tu directorio de usuario en el escritorio", "/desktop-icons/file-icons/show-home"),
            ("Papelera", "Acceso directo a archivos eliminados", "/desktop-icons/file-icons/show-trash"),
            ("Sistema de archivos", "Acceso rápido a la raíz (/)", "/desktop-icons/file-icons/show-filesystem"),
            ("Unidades extraíbles", "Muestra memorias USB y discos montados", "/desktop-icons/file-icons/show-removable"),
        ]
        for title, desc, prop in desktop_toggles:
            sw = Gtk.Switch()
            cur = xfconf_get("xfce4-desktop", prop, "true").lower() == "true"
            sw.set_active(cur)
            sw.connect("notify::active", lambda s, _p, pr=prop, t=title: self.on_desktop_icon_toggled(s, pr, t))
            card_icons.pack_start(make_setting_row(title, desc, sw), False, False, 0)
        page.pack_start(card_icons, False, False, 0)

        card_fx = make_card("Efectos visuales y compositor")
        has_gl = self._has_libgl()
        self.comp_switch = Gtk.Switch()
        cur_comp = xfconf_get("xfwm4", "/general/use_compositing", "false").lower() == "true"
        self.comp_switch.set_active(cur_comp and has_gl)
        self.comp_switch.set_sensitive(has_gl)
        self.comp_switch.connect("notify::active", self.on_compositor_toggled)
        card_fx.pack_start(
            make_setting_row(
                "Compositor de ventanas (xfwm4)",
                "Sombras y transparencias aceleradas por OpenGL",
                self.comp_switch,
            ),
            False, False, 0,
        )
        if not has_gl:
            warn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            warn_box.get_style_context().add_class("sos-warn-box")
            w_lbl = Gtk.Label(
                label="Protección SOS activa: no se detecta libGL.so.1 (Mesa). El compositor permanece bloqueado para evitar cierres inesperados de xfwm4."
            )
            w_lbl.set_xalign(0)
            w_lbl.set_line_wrap(True)
            warn_box.pack_start(w_lbl, True, True, 0)
            card_fx.pack_start(warn_box, False, False, 4)
        page.pack_start(card_fx, False, False, 0)
        return page

    # --- Pestaña 4: Fuentes ---
    def _build_fonts_tab(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        card_fonts = make_card("Tipografías del sistema")

        self.font_btn = Gtk.FontButton()
        self.font_btn.set_font(xfconf_get("xsettings", "/Gtk/FontName", "Sans 10"))
        self.font_btn.connect("font-set", self.on_font_set)
        card_fonts.pack_start(
            make_setting_row("Fuente de interfaz", "Tipografía principal de ventanas, menús y botones", self.font_btn),
            False, False, 0,
        )

        self.mono_font_btn = Gtk.FontButton()
        self.mono_font_btn.set_font(xfconf_get("xsettings", "/Gtk/MonospaceFontName", "Monospace 10"))
        self.mono_font_btn.connect("font-set", self.on_mono_font_set)
        card_fonts.pack_start(
            make_setting_row("Fuente monoespaciada", "Usada en terminales, código y salidas técnicas", self.mono_font_btn),
            False, False, 0,
        )

        self.title_font_btn = Gtk.FontButton()
        self.title_font_btn.set_font(xfconf_get("xfwm4", "/general/title_font", "Sans Bold 10"))
        self.title_font_btn.connect("font-set", self.on_title_font_set)
        card_fonts.pack_start(
            make_setting_row("Títulos de ventana", "Tipografía de la barra superior de las ventanas", self.title_font_btn),
            False, False, 0,
        )
        page.pack_start(card_fonts, False, False, 0)

        card_render = make_card("Escala y nitidez")

        self.dpi_combo = Gtk.ComboBoxText()
        dpi_options = [
            ("-1", "Automático"),
            ("96", "100% (96 DPI)"),
            ("110", "115% (110 DPI)"),
            ("120", "125% (120 DPI)"),
            ("144", "150% (144 DPI)"),
        ]
        for did, dname in dpi_options:
            self.dpi_combo.append(did, dname)
        cur_dpi = xfconf_get("xsettings", "/Xft/DPI", "-1")
        self.dpi_combo.set_active_id(cur_dpi if cur_dpi in dict(dpi_options) else "-1")
        self.dpi_combo.connect("changed", self.on_dpi_changed)
        card_render.pack_start(
            make_setting_row("Escala de texto (DPI)", "Aumenta el tamaño de letras en pantallas grandes o HiDPI", self.dpi_combo),
            False, False, 0,
        )

        self.aa_switch = Gtk.Switch()
        cur_aa = xfconf_get("xsettings", "/Xft/Antialias", "1")
        self.aa_switch.set_active(cur_aa not in ("0", "false", "False"))
        self.aa_switch.connect("notify::active", self.on_aa_toggled)
        card_render.pack_start(
            make_setting_row("Suavizado (Antialiasing)", "Suaviza los bordes de las tipografías en pantalla", self.aa_switch),
            False, False, 0,
        )

        self.hint_combo = Gtk.ComboBoxText()
        hint_opts = [("hintnone", "Ninguno"), ("hintslight", "Suave (Recomendado)"), ("hintmedium", "Medio"), ("hintfull", "Completo")]
        for hid, hname in hint_opts:
            self.hint_combo.append(hid, hname)
        cur_hint = xfconf_get("xsettings", "/Xft/HintStyle", "hintslight")
        self.hint_combo.set_active_id(cur_hint if cur_hint in dict(hint_opts) else "hintslight")
        self.hint_combo.connect("changed", self.on_hint_changed)
        card_render.pack_start(
            make_setting_row("Ajuste de contorno (Hinting)", "Mejora la legibilidad de fuentes pequeñas", self.hint_combo),
            False, False, 0,
        )
        page.pack_start(card_render, False, False, 0)
        return page

    # --- Utilidades y manejadores ---
    def _discover_dirs(self, paths):
        found = set()
        for p in paths:
            dp = Path(p)
            if dp.is_dir():
                for item in dp.iterdir():
                    if item.is_dir() and not item.name.startswith("."):
                        found.add(item.name)
        return sorted(found)

    def _discover_cursor_themes(self):
        found = set()
        for base in ("/usr/share/icons", str(Path.home() / ".icons")):
            dp = Path(base)
            if dp.is_dir():
                for item in dp.iterdir():
                    if item.is_dir() and (item / "cursors").is_dir():
                        found.add(item.name)
        return sorted(found) or ["Adwaita"]

    def _has_libgl(self):
        candidates = (
            "/usr/lib/libGL.so.1",
            "/usr/lib64/libGL.so.1",
            "/usr/lib/x86_64-linux-gnu/libGL.so.1",
            "/lib/libGL.so.1",
        )
        if any(Path(c).exists() for c in candidates):
            return True
        if shutil.which("ldconfig"):
            ok, out, _ = run_cmd(["ldconfig", "-p"])
            if ok and "libGL.so.1" in out:
                return True
        return False

    def _get_panel_plugins(self):
        plugins = {}
        if not shutil.which("xfconf-query"):
            return plugins
        ok, out, _ = run_cmd(["xfconf-query", "-c", "xfce4-panel", "-p", "/plugins", "-l", "-v"])
        if not ok:
            return plugins
        for line in out.splitlines():
            m = re.match(r"^/plugins/plugin-(\d+)\s+(\S+)", line.strip())
            if m:
                plugins[int(m.group(1))] = m.group(2)
        return plugins

    def _find_plugin_id(self, plugin_types):
        plugins = self._get_panel_plugins()
        panel_ids = xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids")
        for raw_id in panel_ids:
            try:
                pid = int(raw_id)
            except ValueError:
                continue
            if plugins.get(pid) in plugin_types:
                return pid
        for pid, ptype in sorted(plugins.items()):
            if ptype in plugin_types:
                return pid
        return None

    def _detect_tasklist_style(self):
        pid = self._find_plugin_id(("tasklist",))
        if pid is None:
            return "icons"
        show_labels = xfconf_get("xfce4-panel", f"/plugins/plugin-{pid}/show-labels", "false").lower()
        return "labels" if show_labels == "true" else "icons"

    def _apply_tasklist_style(self, mode):
        pid = self._find_plugin_id(("tasklist",))
        if pid is None:
            return False
        if mode == "icons":
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/show-labels", "false", "bool")
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/flat-buttons", "true", "bool")
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/grouping", "1", "int")
        else:
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/show-labels", "true", "bool")
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/flat-buttons", "true", "bool")
            xfconf_set("xfce4-panel", f"/plugins/plugin-{pid}/grouping", "0", "int")
        return True

    def on_tasklist_style_changed(self, combo):
        if self._loading:
            return
        mode = combo.get_active_id()
        if mode and self._apply_tasklist_style(mode):
            self.win.notify(
                "Lista de ventanas actualizada: solo iconos." if mode == "icons" else "Lista de ventanas actualizada: iconos y texto.",
                "info",
            )
        else:
            self.win.notify("No se encontró el plugin tasklist en el panel.", "warning")

    def _detect_clock_style(self):
        saved = self._load_panel_config().get("clock_style")
        if saved in ("two_line", "compact", "date_time", "seconds"):
            return saved
        pid = self._find_plugin_id(("clock",))
        if pid is None:
            return "two_line"
        t_fmt = xfconf_get("xfce4-panel", f"/plugins/plugin-{pid}/digital-time-format", "")
        d_fmt = xfconf_get("xfce4-panel", f"/plugins/plugin-{pid}/digital-format", "")
        layout = xfconf_get("xfce4-panel", f"/plugins/plugin-{pid}/digital-layout", "")
        combined = t_fmt or d_fmt
        if "%S" in combined:
            return "seconds"
        if layout == "3" and ("%d" in combined or "%b" in combined):
            return "date_time"
        if layout == "3":
            return "compact"
        return "two_line"

    def _apply_clock_style(self, style):
        if style not in ("two_line", "compact", "date_time", "seconds"):
            style = "two_line"
        self._save_panel_config({"clock_style": style})
        pid = self._find_plugin_id(("clock",))
        if pid is None:
            return False
        base = f"/plugins/plugin-{pid}"
        xfconf_set("xfce4-panel", f"{base}/mode", "2", "int")
        xfconf_set("xfce4-panel", f"{base}/tooltip-format", "%A, %d de %B de %Y")
        cal_cmd = "/usr/local/bin/sos-calendar-panel"
        local_cal = Path(__file__).resolve().parent / "sos-calendar-panel.py"
        if not Path(cal_cmd).exists() and local_cal.exists():
            cal_cmd = f"python3 {local_cal}"
        xfconf_set("xfce4-panel", f"{base}/command", cal_cmd, "string")
        xfconf_set("xfce4-panel", f"{base}/time-config-tool", cal_cmd, "string")
        if style == "compact":
            xfconf_set("xfce4-panel", f"{base}/digital-layout", "3", "int")
            xfconf_set("xfce4-panel", f"{base}/digital-time-format", "%H:%M")
            xfconf_set("xfce4-panel", f"{base}/digital-time-font", "Sans Bold 10")
            xfconf_set("xfce4-panel", f"{base}/digital-format", "%H:%M")
        elif style == "date_time":
            xfconf_set("xfce4-panel", f"{base}/digital-layout", "3", "int")
            xfconf_set("xfce4-panel", f"{base}/digital-time-format", "%d %b  %H:%M")
            xfconf_set("xfce4-panel", f"{base}/digital-time-font", "Sans Bold 10")
            xfconf_set("xfce4-panel", f"{base}/digital-format", "%d %b  %H:%M")
        elif style == "seconds":
            xfconf_set("xfce4-panel", f"{base}/digital-layout", "1", "int")
            xfconf_set("xfce4-panel", f"{base}/digital-time-format", "%H:%M:%S")
            xfconf_set("xfce4-panel", f"{base}/digital-date-format", "%d %b")
            xfconf_set("xfce4-panel", f"{base}/digital-time-font", "Sans Bold 10")
            xfconf_set("xfce4-panel", f"{base}/digital-date-font", "Sans 8")
            xfconf_set("xfce4-panel", f"{base}/digital-format", "%H:%M:%S\n%d %b")
        else:
            xfconf_set("xfce4-panel", f"{base}/digital-layout", "1", "int")
            xfconf_set("xfce4-panel", f"{base}/digital-time-format", "%H:%M")
            xfconf_set("xfce4-panel", f"{base}/digital-date-format", "%d %b")
            xfconf_set("xfce4-panel", f"{base}/digital-time-font", "Sans Bold 10")
            xfconf_set("xfce4-panel", f"{base}/digital-date-font", "Sans 8")
            xfconf_set("xfce4-panel", f"{base}/digital-format", "%H:%M\n%d %b")
        return True

    def on_clock_style_changed(self, combo):
        if self._loading:
            return
        style = combo.get_active_id() or "two_line"
        if self._apply_clock_style(style):
            self.win.notify("Formato del reloj y panel de calendario MyKOS actualizados.", "info")
        else:
            self.win.notify("No se encontró el plugin de reloj en el panel.", "warning")

    def on_test_calendar_panel(self, _btn):
        candidates = [
            ["/usr/local/bin/sos-calendar-panel"],
            ["python3", str(Path(__file__).resolve().parent / "sos-calendar-panel.py")],
        ]
        for cmd in candidates:
            if Path(cmd[-1]).exists() or shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return
                except Exception:
                    continue
        self.win.notify("No se pudo abrir sos-calendar-panel.", "warning")

    def _write_calendar_launcher_desktop(self, pid):
        panel_dir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        panel_dir.mkdir(parents=True, exist_ok=True)
        desktop_name = "sos-calendar-panel.desktop"
        desktop_file = panel_dir / desktop_name

        exec_bin = "/usr/local/bin/sos-calendar-panel"
        local_candidate = Path(__file__).resolve().parent / "sos-calendar-panel.py"
        if not Path(exec_bin).exists() and local_candidate.exists():
            exec_bin = f"python3 {local_candidate}"

        content = (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            "Name=Calendario y Notificaciones\n"
            "Comment=Abre el panel de reloj, calendario y notificaciones de MyKOS SOS\n"
            f"Exec={exec_bin}\n"
            "Icon=office-calendar-symbolic\n"
            "Terminal=false\n"
            "StartupNotify=false\n"
        )
        desktop_file.write_text(content, encoding="utf-8")
        return desktop_name

    def _is_calendar_launcher(self, pid):
        items = xfconf_get_array("xfce4-panel", f"/plugins/plugin-{pid}/items")
        if any("sos-calendar-panel" in it for it in items):
            return True
        pdir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        return (pdir / "sos-calendar-panel.desktop").exists()

    def _find_calendar_plugin_id(self):
        plugins = self._get_panel_plugins()
        for pid, ptype in sorted(plugins.items()):
            if ptype == "launcher" and self._is_calendar_launcher(pid):
                return pid
        return None

    def _ensure_calendar_panel_launcher(self):
        pid = self._find_calendar_plugin_id()
        plugins = self._get_panel_plugins()
        cur_ids = xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids")
        is_new = pid is None
        if is_new:
            used = set(plugins.keys())
            for raw in cur_ids:
                try:
                    used.add(int(raw))
                except ValueError:
                    pass
            pid = (max(used) + 1) if used else 91

        base = f"/plugins/plugin-{pid}"
        xfconf_set("xfce4-panel", base, "launcher", "string")
        desktop_name = self._write_calendar_launcher_desktop(pid)
        xfconf_set_array("xfce4-panel", f"{base}/items", [desktop_name], "string")
        xfconf_set("xfce4-panel", f"{base}/show-label", "false", "bool")
        xfconf_set("xfce4-panel", f"{base}/disable-tooltips", "false", "bool")

        if str(pid) not in cur_ids:
            cur_ids.append(str(pid))
            xfconf_set_array("xfce4-panel", "/panels/panel-1/plugin-ids", cur_ids, "int")
        return True

    def on_add_calendar_to_panel(self, _btn):
        style = self.clock_combo.get_active_id() or "two_line"
        self._apply_clock_style(style)
        self._ensure_calendar_panel_launcher()
        pos = self.power_pos_combo.get_active_id() or "before_clock"
        self._normalize_panel_layout(power_pos=pos, restart=True)
        self.win.notify("Acceso al panel de calendario y notificaciones añadido a la barra.", "info")

    def _panel_config_path(self):
        return Path.home() / ".config" / "mykos-sos" / "panel.json"

    def _load_panel_config(self):
        default_opts = {
            "lock": True,
            "logout": True,
            "suspend": True,
            "restart": True,
            "shutdown": True,
        }
        default_panel_style = {
            "radius": 0,
            "border_width": 0,
            "border_mode": "subtle_light",
            "border_color": "#ffffff",
            "margin": 0,
        }
        cfg = {
            "app_menu_mode": "icon_mykos",
            "power_mode": "icon_only",
            "power_pos": "before_clock",
            "power_options": dict(default_opts),
            "panel_style": dict(default_panel_style),
            "accent_color": "#15a6f0",
        }
        p = self._panel_config_path()
        try:
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg.update(data)
                    opts = dict(default_opts)
                    if isinstance(data.get("power_options"), dict):
                        opts.update(data["power_options"])
                    cfg["power_options"] = opts
                    pstyle = dict(default_panel_style)
                    if isinstance(data.get("panel_style"), dict):
                        pstyle.update(data["panel_style"])
                    cfg["panel_style"] = pstyle
        except Exception:
            pass
        return cfg

    def _save_panel_config(self, updates):
        cfg = self._load_panel_config()
        cfg.update(updates)
        p = self._panel_config_path()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except Exception:
            pass
        return cfg

    def _detect_app_menu_style(self):
        mode = self._load_panel_config().get("app_menu_mode", "icon_mykos")
        if mode in ("icon_mykos", "icon_only", "icon_apps", "classic"):
            return mode
        return "icon_mykos"

    def _write_app_menu_launcher_desktop(self, pid, style):
        panel_dir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        panel_dir.mkdir(parents=True, exist_ok=True)
        desktop_name = "sos-app-menu.desktop"
        desktop_file = panel_dir / desktop_name

        exec_bin = "/usr/local/bin/sos-app-menu"
        local_candidate = Path(__file__).resolve().parent / "sos-app-menu.py"
        if not Path(exec_bin).exists() and local_candidate.exists():
            exec_bin = f"python3 {local_candidate}"

        if style == "icon_apps":
            name_val = "Aplicaciones"
        elif style == "icon_only":
            name_val = "Inicio"
        else:
            name_val = "MyKOS"

        icon_val = "/usr/share/pixmaps/mykos-sos.png" if Path("/usr/share/pixmaps/mykos-sos.png").exists() else "view-grid-symbolic"

        content = (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            f"Name={name_val}\n"
            "Comment=Menú de aplicaciones moderno de MyKOS SOS\n"
            f"Exec={exec_bin}\n"
            f"Icon={icon_val}\n"
            "Terminal=false\n"
            "StartupNotify=false\n"
        )
        desktop_file.write_text(content, encoding="utf-8")
        return desktop_name

    def _is_app_menu_launcher(self, pid):
        items = xfconf_get_array("xfce4-panel", f"/plugins/plugin-{pid}/items")
        if any("sos-app-menu" in it for it in items):
            return True
        pdir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        return (pdir / "sos-app-menu.desktop").exists()

    def _find_app_menu_plugin_id(self):
        plugins = self._get_panel_plugins()
        for pid, ptype in sorted(plugins.items()):
            if ptype == "launcher" and self._is_app_menu_launcher(pid):
                return pid
        return self._find_plugin_id(("whiskermenu", "applicationsmenu"))

    def _apply_app_menu_style(self, style):
        if style not in ("icon_mykos", "icon_only", "icon_apps", "classic"):
            style = "icon_mykos"
        self._save_panel_config({"app_menu_mode": style})

        pid = self._find_app_menu_plugin_id()
        plugins = self._get_panel_plugins()
        if pid is None:
            used = set(plugins.keys())
            for raw in xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids"):
                try:
                    used.add(int(raw))
                except ValueError:
                    pass
            pid = (max(used) + 1) if used else 1
            cur_ids = xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids")
            if str(pid) not in cur_ids:
                cur_ids.insert(0, str(pid))
                xfconf_set_array("xfce4-panel", "/panels/panel-1/plugin-ids", cur_ids, "int")

        base = f"/plugins/plugin-{pid}"
        if style == "classic":
            xfconf_set("xfce4-panel", base, "applicationsmenu", "string")
            xfconf_set("xfce4-panel", f"{base}/show-button-title", "true", "bool")
            xfconf_set("xfce4-panel", f"{base}/button-title", "Aplicaciones", "string")
            xfconf_set("xfce4-keyboard-shortcuts", "/commands/custom/Super_L", "xfce4-popup-applicationsmenu", "string")
            return True

        xfconf_set("xfce4-panel", base, "launcher", "string")
        desktop_name = self._write_app_menu_launcher_desktop(pid, style)
        xfconf_set_array("xfce4-panel", f"{base}/items", [desktop_name], "string")
        show_lbl = "true" if style in ("icon_mykos", "icon_apps") else "false"
        xfconf_set("xfce4-panel", f"{base}/show-label", show_lbl, "bool")
        xfconf_set("xfce4-panel", f"{base}/disable-tooltips", "false", "bool")

        exec_bin = "/usr/local/bin/sos-app-menu"
        local_candidate = Path(__file__).resolve().parent / "sos-app-menu.py"
        if not Path(exec_bin).exists() and local_candidate.exists():
            exec_bin = f"python3 {local_candidate}"
        xfconf_set("xfce4-keyboard-shortcuts", "/commands/custom/Super_L", exec_bin, "string")
        return True

    def on_app_menu_style_changed(self, combo):
        if self._loading:
            return
        style = combo.get_active_id() or "icon_mykos"
        if self._apply_app_menu_style(style):
            pos = self.power_pos_combo.get_active_id() or "before_clock"
            self._normalize_panel_layout(power_pos=pos, restart=True)
            self.win.notify(
                "Menú clásico de XFCE restaurado." if style == "classic" else "Menú de inicio moderno MyKOS SOS activado (también con tecla Super).",
                "info",
            )
        else:
            self.win.notify("No se pudo actualizar el menú de inicio en el panel.", "warning")

    def on_test_app_menu(self, _btn):
        candidates = [
            ["/usr/local/bin/sos-app-menu"],
            ["python3", str(Path(__file__).resolve().parent / "sos-app-menu.py")],
        ]
        for cmd in candidates:
            if Path(cmd[-1]).exists() or shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return
                except Exception:
                    continue
        self.win.notify("No se pudo abrir sos-app-menu.", "warning")

    def _detect_actions_style(self):
        mode = self._load_panel_config().get("power_mode", "icon_only")
        if mode in ("icon_only", "user_only", "icon_user"):
            return mode
        return "icon_only"

    def _write_power_launcher_desktop(self, pid, style):
        user = pwd.getpwuid(os.getuid()).pw_name
        panel_dir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        panel_dir.mkdir(parents=True, exist_ok=True)
        desktop_name = "sos-power-menu.desktop"
        desktop_file = panel_dir / desktop_name

        exec_bin = "/usr/local/bin/sos-power-menu"
        local_candidate = Path(__file__).resolve().parent / "sos-power-menu.py"
        if not Path(exec_bin).exists() and local_candidate.exists():
            exec_bin = f"python3 {local_candidate}"

        name_val = user if style in ("user_only", "icon_user") else "Energía"
        icon_val = ""
        if style != "user_only":
            icon_val = "system-shutdown-symbolic"

        content = (
            "[Desktop Entry]\n"
            "Version=1.0\n"
            "Type=Application\n"
            f"Name={name_val}\n"
            "Comment=Menú de energía y sesión de MyKOS SOS\n"
            f"Exec={exec_bin}\n"
            f"Icon={icon_val}\n"
            "Terminal=false\n"
            "StartupNotify=false\n"
        )
        desktop_file.write_text(content, encoding="utf-8")
        return desktop_name

    def _is_power_launcher(self, pid):
        items = xfconf_get_array("xfce4-panel", f"/plugins/plugin-{pid}/items")
        if any("sos-power-menu" in it for it in items):
            return True
        pdir = Path.home() / ".config" / "xfce4" / "panel" / f"launcher-{pid}"
        return (pdir / "sos-power-menu.desktop").exists()

    def _find_power_plugin_id(self):
        plugins = self._get_panel_plugins()
        for pid, ptype in sorted(plugins.items()):
            if ptype == "launcher" and self._is_power_launcher(pid):
                return pid
        return None

    def _apply_actions_style(self, style):
        if style not in ("icon_only", "user_only", "icon_user"):
            style = "icon_only"
        self._save_panel_config({"power_mode": style})

        plugins = self._get_panel_plugins()
        cur_ids = xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids")
        # Retirar el plugin nativo "actions" si existe, en lugar de mutar su ID
        actions_pids = {str(p) for p, pt in plugins.items() if pt == "actions"}
        if actions_pids:
            cur_ids = [r for r in cur_ids if r not in actions_pids]
            xfconf_set_array("xfce4-panel", "/panels/panel-1/plugin-ids", cur_ids, "int")

        pid = self._find_power_plugin_id()
        if pid is None:
            used = set(plugins.keys())
            for raw in cur_ids:
                try:
                    used.add(int(raw))
                except ValueError:
                    pass
            pid = (max(used) + 1) if used else 90

        base = f"/plugins/plugin-{pid}"
        xfconf_set("xfce4-panel", base, "launcher", "string")
        desktop_name = self._write_power_launcher_desktop(pid, style)
        xfconf_set_array("xfce4-panel", f"{base}/items", [desktop_name], "string")
        show_lbl = "true" if style in ("user_only", "icon_user") else "false"
        xfconf_set("xfce4-panel", f"{base}/show-label", show_lbl, "bool")
        xfconf_set("xfce4-panel", f"{base}/disable-tooltips", "false", "bool")

        if str(pid) not in cur_ids:
            cur_ids.append(str(pid))
            xfconf_set_array("xfce4-panel", "/panels/panel-1/plugin-ids", cur_ids, "int")
        return True

    def on_add_power_to_panel(self, _btn):
        style = self.power_combo.get_active_id() or "icon_only"
        self._apply_actions_style(style)
        pos = self.power_pos_combo.get_active_id() or "before_clock"
        self._normalize_panel_layout(power_pos=pos, restart=True)
        self.win.notify("Botón de energía MyKOS añadido a la barra de tareas.", "info")

    def on_actions_style_changed(self, combo):
        if self._loading:
            return
        style = combo.get_active_id() or "icon_only"
        if self._apply_actions_style(style):
            pos = self.power_pos_combo.get_active_id() or "before_clock"
            self._normalize_panel_layout(power_pos=pos, restart=True)
            self.win.notify("Botón de encendido/usuario actualizado con el menú MyKOS.", "info")
        else:
            self.win.notify("No se pudo actualizar el botón de energía en el panel.", "warning")

    def on_power_options_toggled(self, _chk):
        if self._loading:
            return
        opts = {k: chk.get_active() for k, chk in self.power_opt_checks.items()}
        if not any(opts.values()):
            opts["shutdown"] = True
            self._loading = True
            self.power_opt_checks["shutdown"].set_active(True)
            self._loading = False
        self._save_panel_config({"power_options": opts})
        self.win.notify("Opciones del menú de encendido guardadas.", "info")

    def on_test_power_menu(self, _btn):
        candidates = [
            ["/usr/local/bin/sos-power-menu"],
            ["python3", str(Path(__file__).resolve().parent / "sos-power-menu.py")],
        ]
        for cmd in candidates:
            if Path(cmd[-1]).exists() or shutil.which(cmd[0]):
                try:
                    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return
                except Exception:
                    continue
        self.win.notify("No se pudo abrir sos-power-menu.", "warning")

    def _normalize_panel_layout(self, power_pos="before_clock", restart=True):
        self._save_panel_config({"power_pos": power_pos})
        # Dejar una sola barra principal (panel-1) y ocultar paneles extra
        xfconf_set_array("xfce4-panel", "/panels", ["1"], "int")
        xfconf_set("xfce4-panel", "/panels/panel-1/position-locked", "true", "bool")

        plugins = self._get_panel_plugins()
        raw_ids = xfconf_get_array("xfce4-panel", "/panels/panel-1/plugin-ids")
        ids = []
        for r in raw_ids:
            try:
                pid = int(r)
                if pid not in ids:
                    ids.append(pid)
            except ValueError:
                pass

        if ids:
            left_types = {"showdesktop", "launcher"}
            right_tray_types = {
                "systray", "statusnotifier", "notification-plugin",
                "pulseaudio", "power-manager-plugin", "xkb", "mixer",
            }
            menu_ids, left_group, task_group, mid_group, expand_seps, tray_group = [], [], [], [], [], []
            clock_ids, cal_ids, actions_ids = [], [], []

            for pid in ids:
                ptype = plugins.get(pid, "")
                if ptype in ("whiskermenu", "applicationsmenu") or (ptype == "launcher" and self._is_app_menu_launcher(pid)):
                    menu_ids.append(pid)
                elif ptype == "actions" or (ptype == "launcher" and self._is_power_launcher(pid)):
                    actions_ids.append(pid)
                elif ptype == "launcher" and self._is_calendar_launcher(pid):
                    cal_ids.append(pid)
                elif ptype in left_types:
                    left_group.append(pid)
                elif ptype == "tasklist":
                    task_group.append(pid)
                elif ptype == "separator":
                    is_exp = xfconf_get("xfce4-panel", f"/plugins/plugin-{pid}/expand", "false").lower() == "true"
                    if is_exp:
                        expand_seps.append(pid)
                    else:
                        mid_group.append(pid)
                elif ptype in right_tray_types:
                    tray_group.append(pid)
                elif ptype == "clock":
                    clock_ids.append(pid)
                else:
                    mid_group.append(pid)

            clock_block = clock_ids + cal_ids
            if power_pos == "far_right":
                tail = clock_block + actions_ids
            else:
                tail = actions_ids + clock_block

            ordered = menu_ids + left_group + task_group + expand_seps + mid_group + tray_group + tail
            if ordered:
                xfconf_set_array("xfce4-panel", "/panels/panel-1/plugin-ids", [str(x) for x in ordered], "int")

        if restart:
            run_cmd(["xfce4-panel", "-r"])

    def on_power_pos_changed(self, combo):
        if self._loading:
            return
        pos = combo.get_active_id() or "before_clock"
        self._normalize_panel_layout(power_pos=pos, restart=True)
        self.win.notify("Orden de reloj y botón de apagado actualizado.", "info")

    def on_normalize_panel(self, _btn):
        self._apply_app_menu_style(self.app_menu_combo.get_active_id() or "icon_mykos")
        self._apply_tasklist_style(self.tasklist_combo.get_active_id() or "icons")
        self._apply_clock_style(self.clock_combo.get_active_id() or "two_line")
        self._ensure_calendar_panel_launcher()
        self._apply_actions_style(self.power_combo.get_active_id() or "icon_only")
        self._normalize_panel_layout(power_pos=self.power_pos_combo.get_active_id() or "before_clock", restart=True)
        self.win.notify("Barra única ordenada y panel XFCE recargado.", "info")

    def _set_panel_style_widgets(self, pstyle):
        self.panel_radius_scale.set_value(int(pstyle.get("radius", 0)))
        self.panel_border_scale.set_value(int(pstyle.get("border_width", 0)))
        self.panel_border_mode_combo.set_active_id(pstyle.get("border_mode", "subtle_light"))
        rgba = Gdk.RGBA()
        if not rgba.parse(pstyle.get("border_color", "#ffffff")):
            rgba.parse("#ffffff")
        self.panel_border_color_btn.set_rgba(rgba)
        self.panel_margin_scale.set_value(int(pstyle.get("margin", 0)))

    def _collect_panel_style_from_ui(self):
        rgba = self.panel_border_color_btn.get_rgba()
        hex_color = "#{:02x}{:02x}{:02x}".format(
            int(round(rgba.red * 255)),
            int(round(rgba.green * 255)),
            int(round(rgba.blue * 255)),
        )
        return {
            "radius": int(self.panel_radius_scale.get_value()),
            "border_width": int(self.panel_border_scale.get_value()),
            "border_mode": self.panel_border_mode_combo.get_active_id() or "subtle_light",
            "border_color": hex_color,
            "margin": int(self.panel_margin_scale.get_value()),
        }

    def _apply_panel_style_css(self, style_cfg, restart=False):
        cfg = self._save_panel_config({"panel_style": dict(style_cfg)})
        radius = max(0, int(style_cfg.get("radius", 0)))
        border_width = max(0, int(style_cfg.get("border_width", 0)))
        border_mode = style_cfg.get("border_mode", "subtle_light")
        margin = max(0, int(style_cfg.get("margin", 0)))

        if border_mode == "subtle_dark":
            border_color = "rgba(0, 0, 0, 0.28)"
        elif border_mode == "accent":
            border_color = cfg.get("accent_color", "#15a6f0")
        elif border_mode == "custom":
            border_color = style_cfg.get("border_color", "#ffffff")
        else:
            border_color = "rgba(255, 255, 255, 0.18)"

        gtk_dir = Path.home() / ".config" / "gtk-3.0"
        gtk_dir.mkdir(parents=True, exist_ok=True)
        css_file = gtk_dir / "gtk.css"
        existing = css_file.read_text(encoding="utf-8", errors="replace") if css_file.exists() else ""
        cleaned = re.sub(
            r"/\* BEGIN MYKOS-PANEL-STYLE \*/.*?/\* END MYKOS-PANEL-STYLE \*/\n?",
            "",
            existing,
            flags=re.S,
        )

        if radius == 0 and border_width == 0 and margin == 0:
            new_text = cleaned.strip() + ("\n" if cleaned.strip() else "")
        else:
            border_rule = f"{border_width}px solid {border_color}" if border_width > 0 else "none"
            css_block = (
                "/* BEGIN MYKOS-PANEL-STYLE */\n"
                ".xfce4-panel,\n"
                ".xfce4-panel.background {\n"
                f"    border-radius: {radius}px;\n"
                "    background-clip: padding-box;\n"
                f"    border: {border_rule};\n"
                f"    margin: {margin}px;\n"
                "}\n"
                "/* END MYKOS-PANEL-STYLE */\n"
            )
            new_text = (cleaned.rstrip() + "\n\n" + css_block).lstrip()

        css_file.write_text(new_text, encoding="utf-8")
        if restart:
            run_cmd(["xfce4-panel", "-r"])

    def _apply_layout_preset(self, preset):
        if preset == "zorin":
            pstyle = {"radius": 0, "border_width": 1, "border_mode": "subtle_light", "border_color": "#ffffff", "margin": 0}
            xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=8;x=0;y=0")
            xfconf_set("xfce4-panel", "/panels/panel-1/length", "100", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/length-adjust", "false", "bool")
            xfconf_set("xfce4-panel", "/panels/panel-1/size", "40", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/autohide-behavior", "0", "int")
            xfconf_set("xfwm4", "/general/button_layout", "O|HMC")
            self._apply_app_menu_style("icon_mykos")
            self._apply_tasklist_style("icons")
            self._apply_clock_style("two_line")
            self._apply_actions_style("icon_only")
            self._apply_panel_style_css(pstyle, restart=False)
            self._normalize_panel_layout(power_pos="before_clock", restart=True)
            self._loading = True
            self.panel_size_scale.set_value(40)
            self.autohide_combo.set_active_id("0")
            self.app_menu_combo.set_active_id("icon_mykos")
            self.tasklist_combo.set_active_id("icons")
            self.clock_combo.set_active_id("two_line")
            self.power_combo.set_active_id("icon_only")
            self.power_pos_combo.set_active_id("before_clock")
            self._set_panel_style_widgets(pstyle)
            self._loading = False
            self.win.notify("Perfil 'Zorin / Windows' aplicado y barra recargada.", "info")
        elif preset == "macos":
            pstyle = {"radius": 16, "border_width": 1, "border_mode": "subtle_light", "border_color": "#ffffff", "margin": 6}
            xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=8;x=0;y=0")
            xfconf_set("xfce4-panel", "/panels/panel-1/length", "55", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/length-adjust", "true", "bool")
            xfconf_set("xfce4-panel", "/panels/panel-1/size", "44", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/autohide-behavior", "0", "int")
            xfconf_set("xfwm4", "/general/button_layout", "CMH|O")
            self._apply_app_menu_style("icon_only")
            self._apply_tasklist_style("icons")
            self._apply_clock_style("compact")
            self._apply_actions_style("icon_only")
            self._apply_panel_style_css(pstyle, restart=False)
            self._normalize_panel_layout(power_pos="before_clock", restart=True)
            self._loading = True
            self.panel_size_scale.set_value(44)
            self.autohide_combo.set_active_id("0")
            self.app_menu_combo.set_active_id("icon_only")
            self.tasklist_combo.set_active_id("icons")
            self.clock_combo.set_active_id("compact")
            self.power_combo.set_active_id("icon_only")
            self.power_pos_combo.set_active_id("before_clock")
            self._set_panel_style_widgets(pstyle)
            self._loading = False
            self.win.notify("Perfil 'Dock (macOS)' aplicado y barra recargada.", "info")
        else:
            pstyle = {"radius": 0, "border_width": 0, "border_mode": "subtle_light", "border_color": "#ffffff", "margin": 0}
            xfconf_set("xfce4-panel", "/panels/panel-1/position", "p=6;x=0;y=0")
            xfconf_set("xfce4-panel", "/panels/panel-1/length", "100", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/length-adjust", "false", "bool")
            xfconf_set("xfce4-panel", "/panels/panel-1/size", "32", "int")
            xfconf_set("xfce4-panel", "/panels/panel-1/autohide-behavior", "0", "int")
            xfconf_set("xfwm4", "/general/button_layout", "O|HMC")
            self._apply_app_menu_style("classic")
            self._apply_tasklist_style("labels")
            self._apply_clock_style("date_time")
            self._apply_actions_style("icon_user")
            self._apply_panel_style_css(pstyle, restart=False)
            self._normalize_panel_layout(power_pos="far_right", restart=True)
            self._loading = True
            self.panel_size_scale.set_value(32)
            self.autohide_combo.set_active_id("0")
            self.app_menu_combo.set_active_id("classic")
            self.tasklist_combo.set_active_id("labels")
            self.clock_combo.set_active_id("date_time")
            self.power_combo.set_active_id("icon_user")
            self.power_pos_combo.set_active_id("far_right")
            self._set_panel_style_widgets(pstyle)
            self._loading = False
            self.win.notify("Perfil 'Clásico XFCE' aplicado y barra recargada.", "info")

    def _apply_accent_color(self, name, hex_code):
        self._save_panel_config({"accent_color": hex_code})
        css_block = (
            "/* BEGIN MYKOS-ACCENT */\n"
            f"@define-color theme_selected_bg_color {hex_code};\n"
            f".sos-sidebar-row:selected, .suggested-action, switch:checked, progressbar progress {{ background-color: {hex_code}; background-image: none; color: #ffffff; }}\n"
            f"scale highlight {{ background-color: {hex_code}; }}\n"
            "/* END MYKOS-ACCENT */\n"
        )
        gtk_dir = Path.home() / ".config" / "gtk-3.0"
        gtk_dir.mkdir(parents=True, exist_ok=True)
        css_file = gtk_dir / "gtk.css"
        existing = css_file.read_text(encoding="utf-8", errors="replace") if css_file.exists() else ""
        cleaned = re.sub(r"/\* BEGIN MYKOS-ACCENT \*/.*?/\* END MYKOS-ACCENT \*/\n?", "", existing, flags=re.S)
        css_file.write_text((cleaned.rstrip() + "\n\n" + css_block).lstrip(), encoding="utf-8")

        screen = Gdk.Screen.get_default()
        if self._accent_provider:
            Gtk.StyleContext.remove_provider_for_screen(screen, self._accent_provider)
        self._accent_provider = Gtk.CssProvider()
        self._accent_provider.load_from_data(css_block.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_screen(screen, self._accent_provider, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.win.notify(f"Color de acento aplicado: {name} (las apps nuevas y los menús MyKOS lo tomarán automáticamente).", "info")

    def _reset_accent_color(self):
        self._save_panel_config({"accent_color": "#15a6f0"})
        css_file = Path.home() / ".config" / "gtk-3.0" / "gtk.css"
        if css_file.exists():
            existing = css_file.read_text(encoding="utf-8", errors="replace")
            cleaned = re.sub(r"/\* BEGIN MYKOS-ACCENT \*/.*?/\* END MYKOS-ACCENT \*/\n?", "", existing, flags=re.S)
            css_file.write_text(cleaned.strip() + ("\n" if cleaned.strip() else ""), encoding="utf-8")
        if self._accent_provider:
            Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self._accent_provider)
            self._accent_provider = None
        self.win.notify("Color de acento restablecido al predeterminado del tema.", "info")

    def _apply_quick_theme(self, theme_name, dark):
        xfconf_set("xsettings", "/Net/ThemeName", theme_name)
        xfconf_set("xfwm4", "/general/theme", theme_name)
        settings = Gtk.Settings.get_default()
        if settings:
            settings.set_property("gtk-application-prefer-dark-theme", dark)
        ini_dir = Path.home() / ".config" / "gtk-3.0"
        ini_dir.mkdir(parents=True, exist_ok=True)
        ini_file = ini_dir / "settings.ini"
        lines = ["[Settings]", f"gtk-theme-name={theme_name}", f"gtk-application-prefer-dark-theme={'1' if dark else '0'}"]
        ini_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self._loading = True
        self.theme_combo.set_active_id(theme_name)
        self._loading = False
        self.win.notify(f"Tema aplicado: {theme_name}", "info")

    def on_theme_changed(self, combo):
        if self._loading:
            return
        t = combo.get_active_id()
        if t:
            self._apply_quick_theme(t, "dark" in t.lower())

    def on_icon_changed(self, combo):
        if self._loading:
            return
        ic = combo.get_active_id()
        if ic:
            xfconf_set("xsettings", "/Net/IconThemeName", ic)
            self.win.notify(f"Iconos aplicados: {ic}", "info")

    def on_cursor_changed(self, combo):
        if self._loading:
            return
        cur = combo.get_active_id()
        if cur:
            xfconf_set("xsettings", "/Gtk/CursorThemeName", cur)
            self.win.notify(f"Cursor aplicado: {cur}", "info")

    def on_font_set(self, btn):
        font = btn.get_font()
        if font:
            xfconf_set("xsettings", "/Gtk/FontName", font)
            self.win.notify(f"Fuente de interfaz aplicada: {font}", "info")

    def on_mono_font_set(self, btn):
        font = btn.get_font()
        if font:
            xfconf_set("xsettings", "/Gtk/MonospaceFontName", font)
            self.win.notify(f"Fuente monoespaciada aplicada: {font}", "info")

    def on_title_font_set(self, btn):
        font = btn.get_font()
        if font:
            xfconf_set("xfwm4", "/general/title_font", font)
            self.win.notify(f"Fuente de títulos aplicada: {font}", "info")

    def on_dpi_changed(self, combo):
        if self._loading:
            return
        dpi = combo.get_active_id()
        if dpi:
            xfconf_set("xsettings", "/Xft/DPI", dpi, "int")
            self.win.notify("Escala DPI actualizada.", "info")

    def on_aa_toggled(self, sw, _param):
        if self._loading:
            return
        xfconf_set("xsettings", "/Xft/Antialias", "1" if sw.get_active() else "0", "int")
        self.win.notify(f"Suavizado de fuentes {'activado' if sw.get_active() else 'desactivado'}.", "info")

    def on_hint_changed(self, combo):
        if self._loading:
            return
        h = combo.get_active_id()
        if h:
            xfconf_set("xsettings", "/Xft/HintStyle", h)
            xfconf_set("xsettings", "/Xft/Hinting", "0" if h == "hintnone" else "1", "int")
            self.win.notify(f"Hinting actualizado: {h}", "info")

    def on_bg_set(self, btn):
        path = btn.get_filename()
        if not path:
            return
        ok, out, _ = run_cmd(["xfconf-query", "-c", "xfce4-desktop", "-l"])
        applied = 0
        if ok:
            for prop in out.splitlines():
                if prop.endswith("/last-image"):
                    xfconf_set("xfce4-desktop", prop, path)
                    applied += 1
        if applied:
            self.win.notify("Fondo de escritorio actualizado.", "info")
        else:
            self.win.notify("No se encontraron propiedades de fondo en xfce4-desktop.", "warning")

    def on_bg_style_changed(self, combo):
        if self._loading:
            return
        style = combo.get_active_id()
        if not style:
            return
        ok, out, _ = run_cmd(["xfconf-query", "-c", "xfce4-desktop", "-l"])
        if ok:
            for prop in out.splitlines():
                if prop.endswith("/image-style"):
                    xfconf_set("xfce4-desktop", prop, style, "int")
            self.win.notify("Ajuste de fondo actualizado.", "info")

    def on_panel_pos(self, pos):
        val = "p=8;x=0;y=0" if pos == "bottom" else "p=6;x=0;y=0"
        ok, err = xfconf_set("xfce4-panel", "/panels/panel-1/position", val)
        if ok:
            self.win.notify(f"Barra principal movida a posición {'inferior' if pos == 'bottom' else 'superior'}.", "info")
        else:
            self.win.notify(f"No se pudo mover el panel: {err}", "error")

    def on_panel_size_changed(self, scale):
        if self._loading:
            return
        val = int(scale.get_value())
        xfconf_set("xfce4-panel", "/panels/panel-1/size", str(val), "int")

    def on_autohide_changed(self, combo):
        if self._loading:
            return
        val = combo.get_active_id()
        if val:
            xfconf_set("xfce4-panel", "/panels/panel-1/autohide-behavior", val, "int")
            self.win.notify("Modo de ocultación del panel actualizado.", "info")

    def on_restart_panel(self, _btn):
        ok, _, err = run_cmd(["xfce4-panel", "-r"])
        if ok:
            self.win.notify("Panel XFCE recargado.", "info")
        else:
            self.win.notify(f"No se pudo recargar xfce4-panel: {err}", "warning")

    def on_panel_style_changed(self, _widget):
        if self._loading:
            return
        self._apply_panel_style_css(self._collect_panel_style_from_ui(), restart=False)

    def on_panel_border_color_set(self, _btn):
        if self._loading:
            return
        self._loading = True
        self.panel_border_mode_combo.set_active_id("custom")
        self._loading = False
        self._apply_panel_style_css(self._collect_panel_style_from_ui(), restart=False)

    def on_apply_panel_borders(self, _btn):
        self._apply_panel_style_css(self._collect_panel_style_from_ui(), restart=True)
        self.win.notify("Bordes y estilo de la barra aplicados.", "info")

    def on_reset_panel_borders(self, _btn):
        default_style = {
            "radius": 0,
            "border_width": 0,
            "border_mode": "subtle_light",
            "border_color": "#ffffff",
            "margin": 0,
        }
        self._loading = True
        self._set_panel_style_widgets(default_style)
        self._loading = False
        self._apply_panel_style_css(default_style, restart=True)
        self.win.notify("Bordes y estilo de la barra restablecidos.", "info")

    def on_win_buttons_pos(self, side):
        layout = "CMH|O" if side == "left" else "O|HMC"
        ok, err = xfconf_set("xfwm4", "/general/button_layout", layout)
        if ok:
            self.win.notify(f"Botones de ventana colocados a la {'izquierda' if side == 'left' else 'derecha'}.", "info")
        else:
            self.win.notify(f"No se pudo actualizar button_layout: {err}", "error")

    def on_desktop_icon_toggled(self, sw, prop, title):
        if self._loading:
            return
        val = "true" if sw.get_active() else "false"
        xfconf_set("xfce4-desktop", prop, val, "bool")
        self.win.notify(f"Icono '{title}' {'activado' if sw.get_active() else 'oculto'}.", "info")

    def on_compositor_toggled(self, sw, _param):
        if self._loading:
            return
        if sw.get_active() and not self._has_libgl():
            sw.set_active(False)
            self.win.notify("No se detecta libGL.so.1; compositor bloqueado por seguridad.", "warning")
            return
        val = "true" if sw.get_active() else "false"
        ok, err = xfconf_set("xfwm4", "/general/use_compositing", val, "bool")
        if ok:
            self.win.notify(f"Compositor {'activado' if sw.get_active() else 'desactivado'}.", "info")
        else:
            self.win.notify(f"Error cambiando compositor: {err}", "error")


# 3. PANTALLAS
class DisplayPanel(BasePanel):
    panel_id = "display"
    category = "HARDWARE"
    title = "Pantallas"
    subtitle = "Pantalla principal, disposición multi-monitor (HDMI/DP), resolución, orientación y escala (xrandr)."
    icon_name = "video-display-symbolic"
    keywords = "pantalla monitor resolucion xrandr escala rotacion brillo grub nomodeset framebuffer kms hdmi principal duplicar extender"

    GRUB_RESOLUTIONS = [
        "1920x1080",
        "1680x1050",
        "1600x900",
        "1440x900",
        "1366x768",
        "1280x1024",
        "1280x720",
        "1024x768",
    ]

    # Perfiles de escalado vectorial nativo (DPI + cursor + barra XFCE), 100% compatibles con KMS y Framebuffer (cero pantalla negra)
    SCALE_PROFILES = [
        ("100", "100% (Normal · 96 DPI)", 96, 24, 44, 26),
        ("115", "115% (110 DPI)", 110, 28, 48, 28),
        ("125", "125% (120 DPI)", 120, 30, 52, 30),
        ("150", "150% (144 DPI)", 144, 36, 56, 34),
        ("175", "175% (168 DPI)", 168, 42, 62, 38),
        ("200", "200% (HiDPI · 192 DPI)", 192, 48, 68, 42),
    ]

    LAYOUT_MODES = [
        ("single", "Solo esta pantalla (apagar las demás)"),
        ("extend_right", "Extender a la derecha"),
        ("extend_left", "Extender a la izquierda"),
        ("extend_above", "Extender arriba"),
        ("extend_below", "Extender abajo"),
        ("mirror", "Duplicar pantallas (misma imagen)"),
    ]

    @staticmethod
    def parse_grub_entries(raw_text: str) -> tuple[list[dict], int]:
        """Parsea bloques menuentry de grub.cfg clasificando cada entrada por su línea `linux` (lleva o no `nomodeset`)."""
        entries = []
        m_def = re.search(r"^\s*set\s+default=(\d+)", raw_text or "", re.MULTILINE)
        default_idx = int(m_def.group(1)) if m_def else 0
        for m in re.finditer(r'menuentry\s+"([^"]+)"\s*\{(.*?)\n\}', raw_text or "", re.DOTALL):
            title = m.group(1)
            body = m.group(2)
            linux_lines = [ln.strip() for ln in body.splitlines() if ln.strip().startswith("linux ")]
            linux_cmd = " ".join(linux_lines)
            has_nomodeset = "nomodeset" in linux_cmd.split()
            tl = title.lower()
            is_safe_extra = ("sin wi-fi" in tl) or ("1024x768" in tl) or ("verbose" in tl)
            entries.append({
                "title": title,
                "has_nomodeset": has_nomodeset,
                "is_kms": bool(linux_cmd) and not has_nomodeset,
                "is_safe_extra": is_safe_extra,
            })
        return entries, default_idx

    @staticmethod
    def parse_xrandr_query(raw_text: str) -> dict:
        """Parsea `xrandr --query` extrayendo monitores, resoluciones, tasas de refresco (Hz), posición, rotación y primario."""
        outputs = {}
        mode_rates = {}
        active_modes = {}
        active_rates = {}
        active_rotations = {}
        active_positions = {}
        primary_output = ""
        current = None
        for line in (raw_text or "").splitlines():
            m = re.match(
                r"^(\S+)\s+connected\s+(primary\s+)?(?:(\d+x\d+)\+(\d+)\+(\d+)\s+)?(left|right|inverted)?",
                line,
            )
            if m:
                current = m.group(1)
                outputs[current] = []
                mode_rates[current] = {}
                if m.group(2):
                    primary_output = current
                if m.group(3):
                    active_modes[current] = m.group(3)
                    active_positions[current] = f"{m.group(4)}x{m.group(5)}"
                active_rotations[current] = m.group(6) or "normal"
            elif current and line.startswith("   "):
                any_m = re.match(r"^\s+(\d+x\d+)\s+(.*)$", line)
                if any_m:
                    res = any_m.group(1)
                    rest = any_m.group(2)
                    if res not in outputs[current]:
                        outputs[current].append(res)
                    rates = mode_rates[current].setdefault(res, [])
                    for rm in re.finditer(r"(\d+\.\d+)(\*)?", rest):
                        hz = rm.group(1)
                        if hz not in rates:
                            rates.append(hz)
                        if rm.group(2):
                            active_modes[current] = res
                            active_rates[current] = hz
            elif not line.startswith(" "):
                current = None
        return {
            "outputs": outputs,
            "mode_rates": mode_rates,
            "active_modes": active_modes,
            "active_rates": active_rates,
            "active_rotations": active_rotations,
            "active_positions": active_positions,
            "primary": primary_output,
        }

    @staticmethod
    def build_revert_command(snapshot: dict) -> list[str]:
        """Construye un comando xrandr completo para restaurar TODOS los monitores al estado previo."""
        cmd = ["xrandr"]
        outputs = snapshot.get("outputs", {})
        active_modes = snapshot.get("active_modes", {})
        active_rates = snapshot.get("active_rates", {})
        active_rotations = snapshot.get("active_rotations", {})
        active_positions = snapshot.get("active_positions", {})
        primary = snapshot.get("primary", "")

        for name in outputs.keys():
            if name in active_modes:
                cmd += ["--output", name, "--mode", active_modes[name]]
                if active_rates.get(name):
                    cmd += ["--rate", active_rates[name]]
                cmd += ["--rotate", active_rotations.get(name, "normal"), "--scale", "1x1"]
                if active_positions.get(name):
                    cmd += ["--pos", active_positions[name]]
                if name == primary:
                    cmd += ["--primary"]
            else:
                cmd += ["--output", name, "--off"]
        return cmd

    @staticmethod
    def build_multimonitor_command(
        outputs: dict,
        selected: str,
        mode: str,
        rot: str,
        enabled: bool,
        make_primary: bool,
        layout: str,
        active_modes: dict,
        rate: str = "",
        active_rates: dict | None = None,
        active_rotations: dict | None = None,
    ) -> list[str]:
        """Construye una invocación atómica de `xrandr` para 1, 2 o 3+ monitores respetando monitores apagados y rotaciones."""
        active_rates = active_rates or {}
        active_rotations = active_rotations or {}
        cmd = ["xrandr"]
        others = [name for name in outputs.keys() if name != selected]

        if not enabled and others:
            cmd += ["--output", selected, "--off"]
            active_others = [n for n in others if n in active_modes]
            fallback_target = others[0] if not active_others else ""
            prev = None
            for name in others:
                if name not in active_modes and name != fallback_target:
                    cmd += ["--output", name, "--off"]
                    continue
                fb_mode = active_modes.get(name) or (outputs[name][0] if outputs.get(name) else "")
                cmd += ["--output", name]
                if fb_mode:
                    cmd += ["--mode", fb_mode]
                    if active_rates.get(name):
                        cmd += ["--rate", active_rates[name]]
                else:
                    cmd += ["--auto"]
                cmd += ["--rotate", active_rotations.get(name, "normal"), "--scale", "1x1"]
                if prev is None:
                    cmd += ["--primary"]
                else:
                    cmd += ["--right-of", prev]
                prev = name
            return cmd

        if not others or layout == "single":
            cmd += ["--output", selected, "--mode", mode]
            if rate:
                cmd += ["--rate", rate]
            cmd += ["--rotate", rot, "--scale", "1x1", "--primary"]
            for other in others:
                cmd += ["--output", other, "--off"]
            return cmd

        if layout == "mirror":
            # Elegir una resolución común a todos los monitores para que el duplicado sea exacto
            common = list(outputs.get(selected, []))
            for other in others:
                other_modes = set(outputs.get(other, []))
                common = [m for m in common if m in other_modes]
            mirror_mode = mode if mode in common else (common[0] if common else mode)
            cmd += ["--output", selected, "--mode", mirror_mode]
            if rate and mirror_mode == mode:
                cmd += ["--rate", rate]
            cmd += ["--rotate", rot, "--scale", "1x1"]
            if make_primary:
                cmd += ["--primary"]
            for other in others:
                other_mode = mirror_mode if mirror_mode in outputs.get(other, []) else (
                    active_modes.get(other) or (outputs[other][0] if outputs.get(other) else "")
                )
                cmd += ["--output", other]
                if other_mode:
                    cmd += ["--mode", other_mode]
                else:
                    cmd += ["--auto"]
                cmd += ["--rotate", active_rotations.get(other, "normal"), "--same-as", selected, "--scale", "1x1"]
            return cmd

        # Disposición extendida para 2 o 3+ monitores: respeta los monitores apagados (no enciende lo apagado)
        rel_flag = {
            "extend_right": "--right-of",
            "extend_left": "--left-of",
            "extend_above": "--above",
            "extend_below": "--below",
        }.get(layout, "--right-of")

        active_others = [n for n in others if n in active_modes]
        anchor_other = active_others[0] if active_others else others[0]
        prev_other = None
        for other in others:
            if other not in active_modes and other != anchor_other:
                cmd += ["--output", other, "--off"]
                continue
            other_mode = active_modes.get(other) or (outputs[other][0] if outputs.get(other) else "")
            cmd += ["--output", other]
            if other_mode:
                cmd += ["--mode", other_mode]
                if active_rates.get(other):
                    cmd += ["--rate", active_rates[other]]
            else:
                cmd += ["--auto"]
            cmd += ["--rotate", active_rotations.get(other, "normal"), "--scale", "1x1"]
            if prev_other is not None:
                cmd += ["--right-of", prev_other]
            prev_other = other

        cmd += ["--output", selected, "--mode", mode]
        if rate:
            cmd += ["--rate", rate]
        cmd += ["--rotate", rot, "--scale", "1x1", rel_flag, anchor_other]
        if make_primary:
            cmd += ["--primary"]
        return cmd

    def build(self):
        self.fb_warn_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.fb_warn_box.get_style_context().add_class("sos-warn-box")
        self.fb_warn_lbl = Gtk.Label(
            label="Modo Framebuffer seguro (nomodeset / simpledrm) detectado: la resolución física viene fijada por GRUB, "
                  "pero la Escala de interfaz (125% / 150% / 200%) funciona al instante sin cortar la señal de vídeo. "
                  "Para cambiar de resolución en vivo o usar salida HDMI/VGA externa, activa abajo el Modo KMS Nativo."
        )
        self.fb_warn_lbl.set_xalign(0)
        self.fb_warn_lbl.set_line_wrap(True)
        self.fb_warn_lbl.set_max_width_chars(64)
        self.fb_warn_box.pack_start(self.fb_warn_lbl, False, False, 0)
        self.fb_warn_box.set_no_show_all(True)
        self.body.pack_start(self.fb_warn_box, False, False, 6)

        card = make_card("Configuración de pantallas")

        self.monitors_summary_lbl = Gtk.Label(label="Detectando monitores conectados...")
        self.monitors_summary_lbl.set_xalign(0)
        self.monitors_summary_lbl.set_line_wrap(True)
        self.monitors_summary_lbl.get_style_context().add_class("sos-muted")
        card.pack_start(self.monitors_summary_lbl, False, False, 2)

        self.output_combo = Gtk.ComboBoxText()
        self.output_combo.connect("changed", self.on_output_changed)
        card.pack_start(make_setting_row("Monitor seleccionado", "Elige la pantalla a configurar (interna, HDMI, DP, VGA)", self.output_combo), False, False, 0)

        self.primary_switch = Gtk.Switch()
        card.pack_start(
            make_setting_row(
                "Pantalla principal (por defecto)",
                "Muestra aquí la barra de tareas, notificaciones y ventanas nuevas",
                self.primary_switch,
            ),
            False, False, 0,
        )

        self.enabled_switch = Gtk.Switch()
        self.enabled_switch.set_active(True)
        card.pack_start(
            make_setting_row(
                "Pantalla activa",
                "Activa o apaga esta salida de vídeo (requiere otro monitor conectado para apagarla)",
                self.enabled_switch,
            ),
            False, False, 0,
        )

        self.layout_combo = Gtk.ComboBoxText()
        for lid, lname in self.LAYOUT_MODES:
            self.layout_combo.append(lid, lname)
        self.layout_combo.set_active_id("extend_right")
        self.layout_row = make_setting_row(
            "Disposición multi-monitor",
            "Cómo combinar esta pantalla con el resto de monitores conectados",
            self.layout_combo,
        )
        card.pack_start(self.layout_row, False, False, 0)

        self.mode_combo = Gtk.ComboBoxText()
        self.mode_combo.connect("changed", self.on_mode_changed)
        card.pack_start(make_setting_row("Resolución", "Tamaño de pantalla disponible", self.mode_combo), False, False, 0)

        self.rate_combo = Gtk.ComboBoxText()
        card.pack_start(make_setting_row("Tasa de refresco", "Frecuencia del monitor en Hz (60 / 120 / 144 Hz)", self.rate_combo), False, False, 0)

        self.rot_combo = Gtk.ComboBoxText()
        for rid, rname in [("normal", "Horizontal (Normal)"), ("left", "Vertical izquierda"), ("right", "Vertical derecha"), ("inverted", "Invertida")]:
            self.rot_combo.append(rid, rname)
        self.rot_combo.set_active_id("normal")
        card.pack_start(make_setting_row("Orientación", "Rotación del monitor (requiere Modo KMS)", self.rot_combo), False, False, 0)

        self.scale_combo = Gtk.ComboBoxText()
        for sid, sname, _dpi, _cur, _ph, _isz in self.SCALE_PROFILES:
            self.scale_combo.append(sid, sname)
        self.scale_combo.set_active_id(self._detect_current_scale_id())
        card.pack_start(
            make_setting_row(
                "Escala de interfaz",
                "Amplía textos, controles, iconos, cursor y barra con nitidez nativa (sin pantalla negra)",
                self.scale_combo,
            ),
            False, False, 0,
        )

        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_apply = Gtk.Button(label="Aplicar cambios")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self.on_apply)
        btn_reset_scale = Gtk.Button(label="Restablecer 100%")
        btn_reset_scale.connect("clicked", self.on_reset_scale)
        btn_ref = Gtk.Button(label="Detectar pantallas")
        btn_ref.connect("clicked", lambda *_: self.refresh())
        btn_box.pack_end(btn_apply, False, False, 0)
        btn_box.pack_end(btn_reset_scale, False, False, 0)
        btn_box.pack_end(btn_ref, False, False, 0)
        card.pack_start(btn_box, False, False, 6)

        self.body.pack_start(card, False, False, 0)

        self.grub_card = make_card("Resolución de Arranque GRUB / Framebuffer y Modo KMS")
        self.grub_res_combo = Gtk.ComboBoxText()
        for res in self.GRUB_RESOLUTIONS:
            self.grub_res_combo.append(res, res)
        self.grub_res_combo.set_active_id("1920x1080")
        self.grub_card.pack_start(
            make_setting_row(
                "Resolución de Arranque GRUB / Framebuffer",
                "Prioriza esta resolución al iniciar en Framebuffer (gfxmode) en /boot/grub/grub.cfg",
                self.grub_res_combo,
            ),
            False, False, 0,
        )

        self.grub_mode_combo = Gtk.ComboBoxText()
        self.grub_mode_combo.append("kms", "Modo KMS Nativo (Sin nomodeset · Recomendado)")
        self.grub_mode_combo.append("framebuffer", "Framebuffer seguro (nomodeset)")
        self.grub_mode_combo.set_active_id("kms")
        self.grub_card.pack_start(
            make_setting_row(
                "Modo gráfico de arranque",
                "Usa KMS Nativo por defecto para aceleración DRM, HDMI/DP y múltiples resoluciones xrandr",
                self.grub_mode_combo,
            ),
            False, False, 0,
        )

        grub_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_grub_apply = Gtk.Button(label="Guardar en /boot/grub/grub.cfg")
        btn_grub_apply.get_style_context().add_class("suggested-action")
        btn_grub_apply.connect("clicked", self.on_apply_grub)
        btn_kms = Gtk.Button(label="Activar Modo KMS Nativo")
        btn_kms.connect("clicked", self.on_switch_kms)
        grub_btns.pack_end(btn_grub_apply, False, False, 0)
        grub_btns.pack_end(btn_kms, False, False, 0)
        self.grub_card.pack_start(grub_btns, False, False, 6)
        self.grub_card.set_no_show_all(True)
        self.body.pack_start(self.grub_card, False, False, 0)

        self.outputs = {}
        self.mode_rates = {}
        self.active_modes = {}
        self.active_rates = {}
        self.active_rotations = {}
        self.active_positions = {}
        self.primary_output = ""
        self._layout_touched = False
        self.layout_combo.connect("changed", lambda *_: setattr(self, "_layout_touched", True))
        self.refresh()

    def _is_framebuffer_mode(self):
        try:
            cmdline = Path("/proc/cmdline").read_text(encoding="utf-8", errors="replace")
            if "nomodeset" in cmdline.split():
                return True
        except OSError:
            pass
        if len(self.outputs) == 1:
            only = next(iter(self.outputs))
            if only.lower().startswith("default") and len(self.outputs[only]) <= 1:
                return True
        return False

    def _detect_grub_settings(self):
        grub_cfg = Path("/boot/grub/grub.cfg")
        if not grub_cfg.exists():
            return
        try:
            txt = grub_cfg.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"^\s*set\s+gfxmode=([^\n]+)", txt, re.MULTILINE)
            if m:
                first_res = m.group(1).split(",")[0].strip()
                if first_res in self.GRUB_RESOLUTIONS:
                    self.grub_res_combo.set_active_id(first_res)
            entries, def_idx = self.parse_grub_entries(txt)
            if 0 <= def_idx < len(entries):
                self.grub_mode_combo.set_active_id("kms" if entries[def_idx]["is_kms"] else "framebuffer")
        except OSError:
            pass

    def _detect_current_scale_id(self) -> str:
        raw = xfconf_get("xsettings", "/Xft/DPI", "96").strip()
        try:
            cur_dpi = int(raw)
        except ValueError:
            cur_dpi = 96
        if cur_dpi <= 0:
            return "100"
        best_id = "100"
        best_diff = 9999
        for sid, _label, dpi, _cur, _ph, _isz in self.SCALE_PROFILES:
            diff = abs(cur_dpi - dpi)
            if diff < best_diff:
                best_diff = diff
                best_id = sid
        return best_id

    def _apply_ui_scale_profile(self, scale_id: str) -> tuple[int, str]:
        prof = next((p for p in self.SCALE_PROFILES if p[0] == scale_id), self.SCALE_PROFILES[0])
        sid, label, dpi, cursor_sz, panel_h, icon_sz = prof
        xfconf_set("xsettings", "/Gdk/WindowScalingFactor", "1", "int")
        xfconf_set("xsettings", "/Xft/DPI", str(dpi), "int")
        xfconf_set("xsettings", "/Gtk/CursorThemeSize", str(cursor_sz), "int")
        xfconf_set("xfce4-panel", "/panels/panel-1/size", str(panel_h), "int")
        xfconf_set("xfce4-panel", "/panels/panel-1/icon-size", str(icon_sz), "int")

        # Sincronizar Xft.dpi en Xresources para utilidades X11 puras
        xres = Path.home() / ".Xresources"
        try:
            existing = xres.read_text(encoding="utf-8", errors="replace").splitlines() if xres.exists() else []
            filtered = [ln for ln in existing if not ln.strip().startswith("Xft.dpi:")]
            filtered.append(f"Xft.dpi: {dpi}")
            xres.write_text("\n".join(filtered) + "\n", encoding="utf-8")
            if shutil.which("xrdb"):
                run_cmd(["xrdb", "-merge", str(xres)], timeout=5)
        except OSError:
            pass
        return dpi, label

    def _save_display_autostart(self, xrandr_cmd: list[str]):
        """Persiste la disposición de pantallas en autostart con breve espera y log para restaurarla tras xfsettingsd."""
        try:
            cfg_dir = Path.home() / ".config" / "mykos-sos"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            script_path = cfg_dir / "display-layout.sh"
            quoted = " ".join(shlex.quote(arg) for arg in xrandr_cmd)
            script_path.write_text(
                "#!/bin/sh\n"
                "sleep 1.5\n"
                f"{quoted} >/dev/null 2>>\"$HOME/.cache/sos-display.log\" || true\n",
                encoding="utf-8",
            )
            os.chmod(script_path, 0o755)
            autostart = Path.home() / ".config" / "autostart"
            autostart.mkdir(parents=True, exist_ok=True)
            desktop = autostart / "sos-display-layout.desktop"
            desktop.write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=MyKOS SOS Display Layout\n"
                f'Exec="{script_path}"\n'
                "OnlyShowIn=XFCE;\n"
                "X-GNOME-Autostart-enabled=true\n",
                encoding="utf-8",
            )
        except OSError as exc:
            self.win.notify(f"Aviso: no se pudo guardar el autostart de pantallas: {exc}", "warning")

    def refresh(self):
        prev_selected = self.output_combo.get_active_id()
        self.outputs = {}
        self.mode_rates = {}
        self.active_modes = {}
        self.active_rates = {}
        self.active_rotations = {}
        self.active_positions = {}
        self.primary_output = ""
        self._layout_touched = False
        self.output_combo.remove_all()
        ok, out, _ = run_cmd(["xrandr", "--query"])
        if ok and out:
            parsed = self.parse_xrandr_query(out)
            self.outputs = parsed["outputs"]
            self.mode_rates = parsed["mode_rates"]
            self.active_modes = parsed["active_modes"]
            self.active_rates = parsed["active_rates"]
            self.active_rotations = parsed["active_rotations"]
            self.active_positions = parsed["active_positions"]
            self.primary_output = parsed["primary"]

            for out_name in self.outputs:
                tags = []
                if out_name == self.primary_output:
                    tags.append("Principal")
                if out_name in self.active_modes:
                    hz = self.active_rates.get(out_name)
                    tags.append(f"{self.active_modes[out_name]}@{hz}Hz" if hz else self.active_modes[out_name])
                else:
                    tags.append("Apagada")
                label = f"{out_name} ({' · '.join(tags)})"
                self.output_combo.append(out_name, label)

            if prev_selected and prev_selected in self.outputs:
                self.output_combo.set_active_id(prev_selected)
            elif self.primary_output and self.primary_output in self.outputs:
                self.output_combo.set_active_id(self.primary_output)
            elif self.outputs:
                self.output_combo.set_active(0)

        n_conn = len(self.outputs)
        if n_conn == 0:
            self.monitors_summary_lbl.set_text("No se detectaron salidas xrandr activas.")
        elif n_conn == 1:
            only = next(iter(self.outputs))
            self.monitors_summary_lbl.set_text(f"1 monitor conectado: {only} (Principal).")
        else:
            pri_txt = self.primary_output or "sin asignar"
            self.monitors_summary_lbl.set_text(
                f"{n_conn} monitores conectados: {', '.join(self.outputs.keys())} · Principal actual: {pri_txt}."
            )

        self.scale_combo.set_active_id(self._detect_current_scale_id())

        is_fb = self._is_framebuffer_mode()
        has_multi = n_conn > 1
        self.rot_combo.set_sensitive(not is_fb)
        self.rate_combo.set_sensitive(not is_fb)
        self.primary_switch.set_sensitive(not is_fb and n_conn >= 1)
        self.enabled_switch.set_sensitive(not is_fb and has_multi)
        self.layout_combo.set_sensitive(not is_fb and has_multi)
        if is_fb:
            for ch in self.fb_warn_box.get_children():
                ch.show_all()
            self.fb_warn_box.show()
        else:
            self.fb_warn_box.hide()

        show_grub = is_fb or Path("/boot/grub/grub.cfg").exists()
        if show_grub:
            for ch in self.grub_card.get_children():
                ch.show_all()
            self.grub_card.show()
            self._detect_grub_settings()
        else:
            self.grub_card.hide()

    def on_output_changed(self, _combo):
        self.mode_combo.remove_all()
        out_name = self.output_combo.get_active_id()
        if not out_name:
            return
        modes = self.outputs.get(out_name, [])
        for res in modes:
            self.mode_combo.append(res, res)
        cur_m = self.active_modes.get(out_name)
        if cur_m and cur_m in modes:
            self.mode_combo.set_active_id(cur_m)
        elif modes:
            self.mode_combo.set_active(0)
        self.on_mode_changed(self.mode_combo)
        self.rot_combo.set_active_id(self.active_rotations.get(out_name, "normal"))
        self.primary_switch.set_active(out_name == self.primary_output or len(self.outputs) <= 1)
        self.enabled_switch.set_active(out_name in self.active_modes or len(self.outputs) <= 1)

    def on_mode_changed(self, _combo):
        self.rate_combo.remove_all()
        out_name = self.output_combo.get_active_id()
        mode = self.mode_combo.get_active_id()
        if not out_name or not mode:
            return
        rates = self.mode_rates.get(out_name, {}).get(mode, [])
        for hz in rates:
            self.rate_combo.append(hz, f"{hz} Hz")
        cur_hz = self.active_rates.get(out_name, "")
        if cur_hz and cur_hz in rates and mode == self.active_modes.get(out_name):
            self.rate_combo.set_active_id(cur_hz)
        elif rates:
            self.rate_combo.set_active(0)

    def on_reset_scale(self, _btn):
        self.scale_combo.set_active_id("100")
        self._apply_ui_scale_profile("100")
        out_name = self.output_combo.get_active_id()
        if out_name and not self._is_framebuffer_mode():
            run_cmd(["xrandr", "--output", out_name, "--scale", "1x1"], timeout=6)
        self.win.notify("Escala de pantalla restablecida al 100% (96 DPI).", "info")

    def _confirm_display_mode_or_revert(self, snapshot: dict, prev_scale_id: str, label: str):
        remaining = [15]
        dlg = Gtk.MessageDialog(
            transient_for=self.win,
            flags=Gtk.DialogFlags.MODAL,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text="¿Se ve correctamente la pantalla?",
        )
        dlg.format_secondary_text(
            f"Se restaurará la configuración anterior ({label}) automáticamente en {remaining[0]} segundos."
        )
        dlg.add_button("Revertir ahora", Gtk.ResponseType.CANCEL)
        btn_keep = dlg.add_button("Mantener cambios", Gtk.ResponseType.OK)
        btn_keep.get_style_context().add_class("suggested-action")
        dlg.set_default_response(Gtk.ResponseType.CANCEL)

        def tick():
            remaining[0] -= 1
            if remaining[0] <= 0:
                dlg.response(Gtk.ResponseType.CANCEL)
                return False
            dlg.format_secondary_text(
                f"Se restaurará la configuración anterior ({label}) automáticamente en {remaining[0]} segundos."
            )
            return True

        timer_id = GLib.timeout_add_seconds(1, tick)
        resp = dlg.run()
        GLib.source_remove(timer_id)
        dlg.destroy()

        if resp != Gtk.ResponseType.OK:
            run_cmd(self.build_revert_command(snapshot), timeout=8)
            self._apply_ui_scale_profile(prev_scale_id)
            self.refresh()
            self.win.notify("Configuración de pantallas y escala revertida al estado anterior.", "info")
            return False
        return True

    def on_apply(self, _btn):
        out_name = self.output_combo.get_active_id()
        mode = self.mode_combo.get_active_id()
        rate = self.rate_combo.get_active_id() or ""
        rot = self.rot_combo.get_active_id() or "normal"
        scale_id = self.scale_combo.get_active_id() or "100"
        prev_scale_id = self._detect_current_scale_id()
        make_primary = self.primary_switch.get_active()
        enabled = self.enabled_switch.get_active()
        layout = self.layout_combo.get_active_id() or "extend_right"

        # 1. Aplicar escala nativa por DPI / panel (si se revierte vídeo, también se revierte)
        _dpi, scale_label = self._apply_ui_scale_profile(scale_id)

        if not out_name or not mode:
            self.win.notify(f"Escala aplicada: {scale_label}.", "info")
            return

        is_fb = self._is_framebuffer_mode()
        prev_mode = self.active_modes.get(out_name, mode)
        prev_rate = self.active_rates.get(out_name, "")
        prev_rot = self.active_rotations.get(out_name, "normal")
        prev_enabled = out_name in self.active_modes
        prev_primary = self.primary_output
        video_changed = (
            (mode != prev_mode)
            or (bool(rate) and rate != prev_rate)
            or (rot != prev_rot)
            or (make_primary != (out_name == prev_primary))
            or (enabled != prev_enabled)
            or self._layout_touched
        )

        # 2. En Framebuffer (nomodeset) o si solo cambió la escala, no reconfigurar el CRTC de vídeo
        if is_fb or not video_changed:
            if is_fb and (rot != "normal" or len(self.outputs) > 1):
                self.rot_combo.set_active_id("normal")
                self.win.notify(
                    f"Escala {scale_label} aplicada. Para multi-monitor o rotación activa abajo el Modo KMS Nativo.",
                    "info",
                )
            else:
                self.win.notify(f"Escala aplicada con nitidez nativa: {scale_label}.", "info")
            return

        # 3. Capturar instantánea completa antes de aplicar para reversión exacta de todos los monitores
        snapshot = {
            "outputs": dict(self.outputs),
            "active_modes": dict(self.active_modes),
            "active_rates": dict(self.active_rates),
            "active_rotations": dict(self.active_rotations),
            "active_positions": dict(self.active_positions),
            "primary": self.primary_output,
        }
        xrandr_cmd = self.build_multimonitor_command(
            self.outputs,
            out_name,
            mode,
            rot,
            enabled,
            make_primary,
            layout,
            self.active_modes,
            rate=rate,
            active_rates=self.active_rates,
            active_rotations=self.active_rotations,
        )
        ok, _, err = run_cmd(xrandr_cmd, timeout=8)
        if not ok:
            self._apply_ui_scale_profile(prev_scale_id)
            self.win.notify(f"Error al cambiar configuración de pantallas: {err}", "error")
            return
        if self._confirm_display_mode_or_revert(snapshot, prev_scale_id, prev_mode):
            self._save_display_autostart(xrandr_cmd)
            self._layout_touched = False
            self.refresh()
            hz_txt = f"@{rate}Hz" if rate else ""
            self.win.notify(f"Pantallas aplicadas ({out_name}: {mode}{hz_txt}) y guardadas para próximos inicios.", "info")

    def on_switch_kms(self, _btn):
        self.grub_mode_combo.set_active_id("kms")
        self.on_apply_grub(None)

    def on_apply_grub(self, _btn):
        res = self.grub_res_combo.get_active_id() or "1920x1080"
        mode = self.grub_mode_combo.get_active_id() or "kms"
        if not Path("/boot/grub/grub.cfg").exists():
            self.win.notify(
                "No existe /boot/grub/grub.cfg en esta sesión Live (se genera al instalar en disco con sos-installer).",
                "warning",
            )
            return
        ordered = [res] + [r for r in self.GRUB_RESOLUTIONS if r != res] + ["auto"]
        gfxmode_line = "set gfxmode=" + ",".join(ordered)
        # Clasificar cada bloque menuentry por su línea `linux` (lleva o no `nomodeset`), compatible con grub.cfg viejos y nuevos
        default_idx = None
        try:
            txt = Path("/boot/grub/grub.cfg").read_text(encoding="utf-8", errors="replace")
            entries, _ = self.parse_grub_entries(txt)
            for idx, ent in enumerate(entries):
                if mode == "kms" and ent["is_kms"] and not ent["is_safe_extra"]:
                    default_idx = str(idx)
                    break
                if mode == "framebuffer" and ent["has_nomodeset"] and not ent["is_safe_extra"]:
                    default_idx = str(idx)
                    break
            if default_idx is None:
                for idx, ent in enumerate(entries):
                    if mode == "kms" and ent["is_kms"]:
                        default_idx = str(idx)
                        break
                    if mode == "framebuffer" and ent["has_nomodeset"]:
                        default_idx = str(idx)
                        break
        except OSError:
            pass
        if default_idx is None:
            default_idx = "0" if mode == "kms" else "1"
        script = f"""
set -e
CFG="/boot/grub/grub.cfg"
cp -a "$CFG" "${{CFG}}.bak"
if grep -qE '^\\s*set gfxmode=' "$CFG"; then
    sed -i 's|^\\s*set gfxmode=.*|{gfxmode_line}|' "$CFG"
else
    sed -i '1i {gfxmode_line}\\nset gfxpayload=keep' "$CFG"
fi
if grep -qE '^\\s*set default=' "$CFG"; then
    sed -i 's|^\\s*set default=.*|set default={default_idx}|' "$CFG"
fi
"""
        ok, _, err = run_as_root_with_dialog(
            self.win,
            script,
            f"Actualizar /boot/grub/grub.cfg (resolución {res}, modo {mode}).",
        )
        if ok:
            self.win.notify(f"GRUB actualizado ({res}, modo {'KMS Nativo' if mode == 'kms' else 'Framebuffer'}). Reinicia para aplicar.", "info")
        else:
            self.win.notify(f"No se pudo actualizar GRUB: {err}", "error")


# 4. SONIDO
class SoundPanel(BasePanel):
    panel_id = "sound"
    category = "HARDWARE"
    title = "Sonido"
    subtitle = "Dispositivo de salida (HDMI, altavoces, auriculares, Bluetooth), perfiles de tarjeta y volumen."
    icon_name = "audio-speakers-symbolic"
    keywords = "sonido audio volumen altavoces auriculares hdmi displayport microfono alsa pulseaudio pipewire salida sink perfil"

    @staticmethod
    def parse_pactl_sinks(raw_text: str) -> list[dict]:
        """Parsea `pactl list sinks` devolviendo lista de {name, description, state}."""
        sinks = []
        current = None
        for line in (raw_text or "").splitlines():
            if re.match(r"^Sink #\d+", line):
                if current and current.get("name"):
                    sinks.append(current)
                current = {"name": "", "description": "", "state": ""}
            elif current is not None:
                s = line.strip()
                if s.startswith("Name:"):
                    current["name"] = s.split(":", 1)[1].strip()
                elif s.startswith("Description:"):
                    current["description"] = s.split(":", 1)[1].strip()
                elif s.startswith("State:"):
                    current["state"] = s.split(":", 1)[1].strip()
        if current and current.get("name"):
            sinks.append(current)
        return sinks

    @staticmethod
    def parse_pactl_cards(raw_text: str) -> list[dict]:
        """Parsea `pactl list cards` devolviendo tarjetas con sus perfiles disponibles (clave para activar HDMI)."""
        cards = []
        current = None
        in_profiles = False
        for line in (raw_text or "").splitlines():
            if re.match(r"^Card #\d+", line):
                if current and current.get("name"):
                    cards.append(current)
                current = {"name": "", "description": "", "active_profile": "", "profiles": []}
                in_profiles = False
            elif current is not None:
                stripped = line.strip()
                if stripped.startswith("Name:"):
                    current["name"] = stripped.split(":", 1)[1].strip()
                    in_profiles = False
                elif stripped.startswith("device.description ="):
                    current["description"] = stripped.split("=", 1)[1].strip().strip('"')
                elif stripped == "Profiles:":
                    in_profiles = True
                elif stripped.startswith("Active Profile:"):
                    current["active_profile"] = stripped.split(":", 1)[1].strip()
                    in_profiles = False
                elif in_profiles:
                    if not line.startswith("\t\t") and not line.startswith("        "):
                        in_profiles = False
                    else:
                        pm = re.match(r"^\s*([^\s]+):\s+(.+?)\s*(?:\(sinks:.*)?$", line)
                        if pm and "available: no" not in line.lower():
                            pid = pm.group(1).strip()
                            plabel = pm.group(2).strip()
                            if pid == "off" or pid.startswith("input:"):
                                continue
                            current["profiles"].append((pid, plabel))
        if current and current.get("name"):
            cards.append(current)
        return cards

    @staticmethod
    def parse_wpctl_sinks(raw_text: str) -> tuple[list[dict], str]:
        """Parsea la sección Sinks de `wpctl status` devolviendo (sinks, default_id)."""
        sinks = []
        default_id = ""
        in_audio = False
        in_sinks = False
        for line in (raw_text or "").splitlines():
            if line.startswith("Audio"):
                in_audio = True
                continue
            if in_audio and re.match(r"^[A-Z][a-z]+", line):
                break
            if not in_audio:
                continue
            if "Sinks:" in line:
                in_sinks = True
                continue
            if in_sinks:
                if "Sources:" in line or "Filters:" in line or "Streams:" in line or "Devices:" in line:
                    break
                m = re.search(r"(\*)?\s*(\d+)\.\s+(.+?)(?:\s+\[vol:[^\]]+\])?$", line)
                if m:
                    is_def = bool(m.group(1))
                    sid = m.group(2).strip()
                    desc = m.group(3).strip()
                    sinks.append({"name": sid, "description": desc, "state": "DEFAULT" if is_def else ""})
                    if is_def:
                        default_id = sid
        return sinks, default_id

    @staticmethod
    def parse_aplay_devices(raw_text: str) -> list[dict]:
        """Parsea `aplay -l` como respaldo ALSA cuando no corre PipeWire/PulseAudio."""
        devs = []
        for line in (raw_text or "").splitlines():
            m = re.match(r"^card\s+(\d+):\s*[^\[]+\[([^\]]+)\],\s*device\s+(\d+):\s*[^\[]+\[([^\]]+)\]", line)
            if m:
                cnum, cname, dnum, dname = m.groups()
                devs.append({"name": f"plughw:{cnum},{dnum}", "description": f"{cname.strip()} — {dname.strip()}"})
        return devs

    def build(self):
        self.backend = self._detect_backend()
        card = make_card(f"Salida de audio ({self.backend})")

        self._updating = False

        self.sink_combo = Gtk.ComboBoxText()
        self.sink_combo.connect("changed", self.on_sink_changed)
        card.pack_start(
            make_setting_row(
                "Dispositivo de salida",
                "Elige altavoces internos, salida HDMI/DisplayPort, auriculares o Bluetooth",
                self.sink_combo,
            ),
            False, False, 0,
        )

        self.profile_combo = Gtk.ComboBoxText()
        self.profile_combo.connect("changed", self.on_profile_changed)
        self.profile_row = make_setting_row(
            "Perfil de tarjeta (HDMI / Analógico)",
            "Si tu monitor HDMI no aparece arriba, selecciona aquí su perfil Digital Stereo (HDMI)",
            self.profile_combo,
        )
        card.pack_start(self.profile_row, False, False, 0)

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 2)
        self.vol_scale.set_size_request(220, -1)
        self.vol_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.vol_scale.set_value(75)
        self.vol_scale.connect("value-changed", self.on_volume_changed)
        card.pack_start(make_setting_row("Volumen principal", "Nivel de salida general del sistema", self.vol_scale), False, False, 0)

        self.mute_switch = Gtk.Switch()
        self.mute_switch.connect("notify::active", self.on_mute_toggled)
        card.pack_start(make_setting_row("Silenciar salida", "Corta todo el sonido de forma inmediata", self.mute_switch), False, False, 0)

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_test = Gtk.Button(label="Probar sonido")
        btn_test.connect("clicked", self.on_test_sound)
        btn_ref = Gtk.Button(label="Detectar dispositivos")
        btn_ref.connect("clicked", lambda *_: self.refresh())
        btn_row.pack_end(btn_test, False, False, 0)
        btn_row.pack_end(btn_ref, False, False, 0)
        card.pack_start(btn_row, False, False, 6)

        self.body.pack_start(card, False, False, 0)
        self.cards_index = {}
        self.refresh()

    def _detect_backend(self):
        if shutil.which("pactl"):
            ok, _, _ = run_cmd(["pactl", "info"])
            if ok:
                return "PulseAudio/PipeWire"
        if shutil.which("wpctl"):
            ok, out, _ = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
            if ok and "Volume:" in out:
                return "PipeWire (wpctl)"
        if shutil.which("amixer"):
            return "ALSA"
        return "Sin motor detectado"

    def _refresh_devices(self):
        self.sink_combo.remove_all()
        self.profile_combo.remove_all()
        self.cards_index = {}

        if self.backend == "PulseAudio/PipeWire":
            ok_d, out_d, _ = run_cmd(["pactl", "get-default-sink"])
            default_sink = out_d.strip() if ok_d else ""
            ok_s, out_s, _ = run_cmd(["pactl", "list", "sinks"])
            sinks = self.parse_pactl_sinks(out_s) if ok_s else []
            for sk in sinks:
                label = sk["description"] or sk["name"]
                self.sink_combo.append(sk["name"], label)
            if default_sink and any(s["name"] == default_sink for s in sinks):
                self.sink_combo.set_active_id(default_sink)
            elif sinks:
                self.sink_combo.set_active(0)

            ok_c, out_c, _ = run_cmd(["pactl", "list", "cards"])
            cards = self.parse_pactl_cards(out_c) if ok_c else []
            active_key = ""
            for card_item in cards:
                cname = card_item["name"]
                cdesc = card_item["description"] or cname
                for pid, plabel in card_item["profiles"]:
                    key = f"{cname}||{pid}"
                    self.cards_index[key] = (cname, pid)
                    self.profile_combo.append(key, f"{cdesc}: {plabel}")
                    if pid == card_item["active_profile"] and not active_key:
                        active_key = key
            if active_key:
                self.profile_combo.set_active_id(active_key)
            self.profile_combo.set_sensitive(bool(self.cards_index))
        elif self.backend == "PipeWire (wpctl)":
            ok_w, out_w, _ = run_cmd(["wpctl", "status"])
            sinks, default_id = self.parse_wpctl_sinks(out_w) if ok_w else ([], "")
            for sk in sinks:
                self.sink_combo.append(sk["name"], sk["description"])
            if default_id:
                self.sink_combo.set_active_id(default_id)
            elif sinks:
                self.sink_combo.set_active(0)
            self.profile_combo.set_sensitive(False)
        elif self.backend == "ALSA" and shutil.which("aplay"):
            ok_a, out_a, _ = run_cmd(["aplay", "-l"])
            devs = self.parse_aplay_devices(out_a) if ok_a else []
            for d in devs:
                self.sink_combo.append(d["name"], d["description"])
            if devs:
                self.sink_combo.set_active(0)
            self.profile_combo.set_sensitive(False)

    def refresh(self):
        self.backend = self._detect_backend()
        self._updating = True
        try:
            self._refresh_devices()
            if self.backend == "PulseAudio/PipeWire":
                ok, out, _ = run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
                if ok:
                    m = re.search(r"(\d+)%", out)
                    if m:
                        self.vol_scale.set_value(min(100, int(m.group(1))))
                ok_m, out_m, _ = run_cmd(["pactl", "get-sink-mute", "@DEFAULT_SINK@"])
                if ok_m:
                    self.mute_switch.set_active("yes" in out_m.lower())
            elif self.backend == "PipeWire (wpctl)":
                ok, out, _ = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
                if ok:
                    m = re.search(r"Volume:\s*([0-9.]+)", out)
                    if m:
                        self.vol_scale.set_value(min(100, int(round(float(m.group(1)) * 100))))
                    self.mute_switch.set_active("MUTED" in out.upper())
            elif self.backend == "ALSA":
                ok, out, _ = run_cmd(["amixer", "get", "Master"])
                if ok:
                    m = re.search(r"\[(\d+)%\]", out)
                    if m:
                        self.vol_scale.set_value(int(m.group(1)))
                    self.mute_switch.set_active("[off]" in out.lower())
        finally:
            self._updating = False

    def _save_audio_autostart(self, card_name: str = "", profile_id: str = "", sink_id: str = "", sink_label: str = ""):
        """Persiste perfil de tarjeta y salida de audio en autostart con reintento y nombre estable en wpctl."""
        try:
            cfg_dir = Path.home() / ".config" / "mykos-sos"
            cfg_dir.mkdir(parents=True, exist_ok=True)
            state_file = cfg_dir / "audio-default.json"
            state = {}
            if state_file.is_file():
                try:
                    state = json.loads(state_file.read_text(encoding="utf-8"))
                except Exception:
                    state = {}
            if card_name and profile_id:
                state["card"] = card_name
                state["profile"] = profile_id
            if sink_id:
                state["sink"] = sink_id
            if sink_label:
                state["sink_label"] = sink_label
            state["backend"] = self.backend
            state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

            lines = [
                "#!/bin/sh",
                'mkdir -p "$HOME/.cache"',
                'exec >> "$HOME/.cache/sos-audio.log" 2>&1',
                "for _try in 1 2 3 4 5; do",
                "    sleep 1",
            ]
            if state.get("backend") == "PulseAudio/PipeWire":
                if state.get("card") and state.get("profile"):
                    lines.append(
                        f"    pactl set-card-profile {shlex.quote(state['card'])} {shlex.quote(state['profile'])} >/dev/null 2>&1 || true"
                    )
                    lines.append("    sleep 0.5")
                if state.get("sink"):
                    lines.append(f"    if pactl set-default-sink {shlex.quote(state['sink'])} >/dev/null 2>&1; then exit 0; fi")
                else:
                    lines.append("    exit 0")
            elif state.get("backend") == "PipeWire (wpctl)" and (state.get("sink_label") or state.get("sink")):
                s_lbl = shlex.quote(state.get("sink_label") or "")
                s_id = shlex.quote(state.get("sink") or "")
                lines.append(
                    f"    RESOLVED_ID=$(python3 -c 'import re,subprocess,sys; lbl=sys.argv[1]; fb=sys.argv[2]; "
                    f"out=subprocess.check_output([\"wpctl\",\"status\"],text=True); in_s=False\n"
                    f"for ln in out.splitlines():\n"
                    f"    if \"Sinks:\" in ln: in_s=True; continue\n"
                    f"    if in_s and any(k in ln for k in (\"Sources:\",\"Filters:\",\"Streams:\")): break\n"
                    f"    m=re.search(r\"(\\d+)\\.\\s+(.+?)(?:\\s+\\[vol:|$)\", ln) if in_s else None\n"
                    f"    if m and lbl and lbl.lower() in m.group(2).strip().lower(): print(m.group(1)); sys.exit(0)\n"
                    f"print(fb)' {s_lbl} {s_id} 2>/dev/null)"
                )
                lines.append('    if [ -n "$RESOLVED_ID" ] && wpctl set-default "$RESOLVED_ID" >/dev/null 2>&1; then exit 0; fi')
            lines.append("done")

            script_path = cfg_dir / "audio-default.sh"
            script_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.chmod(script_path, 0o755)

            autostart = Path.home() / ".config" / "autostart"
            autostart.mkdir(parents=True, exist_ok=True)
            (autostart / "sos-audio-default.desktop").write_text(
                "[Desktop Entry]\n"
                "Type=Application\n"
                "Name=MyKOS SOS Audio Output\n"
                f'Exec="{script_path}"\n'
                "OnlyShowIn=XFCE;\n"
                "X-GNOME-Autostart-enabled=true\n",
                encoding="utf-8",
            )
        except OSError as exc:
            self.win.notify(f"Aviso: no se pudo guardar el autostart de audio: {exc}", "warning")

    def on_sink_changed(self, combo):
        if self._updating:
            return
        sink_id = combo.get_active_id()
        sink_label = (combo.get_active_text() or "").strip()
        if not sink_id:
            return
        if self.backend == "PulseAudio/PipeWire":
            ok, _, err = run_cmd(["pactl", "set-default-sink", sink_id])
            if ok:
                ok_i, out_i, _ = run_cmd(["pactl", "list", "short", "sink-inputs"])
                if ok_i and out_i:
                    for ln in out_i.splitlines():
                        parts = ln.split()
                        if parts and parts[0].isdigit():
                            run_cmd(["pactl", "move-sink-input", parts[0], sink_id])
                self._save_audio_autostart(sink_id=sink_id, sink_label=sink_label)
                self.win.notify(f"Salida de audio cambiada y guardada: {sink_label}", "info")
                self.refresh()
            else:
                self.win.notify(f"No se pudo cambiar la salida de audio: {err}", "error")
        elif self.backend == "PipeWire (wpctl)":
            ok, _, err = run_cmd(["wpctl", "set-default", sink_id])
            if ok:
                self._save_audio_autostart(sink_id=sink_id, sink_label=sink_label)
                self.win.notify(f"Salida de audio cambiada y guardada: {sink_label}", "info")
                self.refresh()
            else:
                self.win.notify(f"No se pudo cambiar la salida de audio: {err}", "error")
        elif self.backend == "ALSA" and sink_id.startswith("plughw:"):
            m = re.match(r"^plughw:(\d+),(\d+)$", sink_id)
            if m:
                cnum, dnum = m.groups()
                asoundrc = Path.home() / ".asoundrc"
                try:
                    if asoundrc.exists():
                        bak = Path.home() / ".asoundrc.sos.bak"
                        if not bak.exists():
                            shutil.copy2(asoundrc, bak)
                    asoundrc.write_text(
                        f"defaults.pcm.card {cnum}\ndefaults.pcm.device {dnum}\ndefaults.ctl.card {cnum}\n",
                        encoding="utf-8",
                    )
                    self.win.notify(f"Salida ALSA predeterminada guardada en ~/.asoundrc ({combo.get_active_text()}).", "info")
                except OSError as exc:
                    self.win.notify(f"No se pudo escribir ~/.asoundrc: {exc}", "error")

    def on_profile_changed(self, combo):
        if self._updating:
            return
        key = combo.get_active_id()
        if not key or key not in self.cards_index:
            return
        cname, pid = self.cards_index[key]
        ok_prev, out_prev, _ = run_cmd(["pactl", "list", "sinks"])
        prev_names = {s["name"] for s in self.parse_pactl_sinks(out_prev)} if ok_prev else set()

        ok, _, err = run_cmd(["pactl", "set-card-profile", cname, pid])
        if ok:
            self._save_audio_autostart(card_name=cname, profile_id=pid)
            self.win.notify(f"Perfil de audio aplicado: {pid}", "info")

            def _post_profile(attempts_left):
                ok_s, out_s, _ = run_cmd(["pactl", "list", "sinks"])
                sinks = self.parse_pactl_sinks(out_s) if ok_s else []
                new_sinks = [s for s in sinks if s["name"] not in prev_names]
                target = new_sinks[0] if new_sinks else None
                if not target and "hdmi" in pid.lower():
                    target = next((s for s in sinks if "hdmi" in s["name"].lower() or "hdmi" in s["description"].lower()), None)
                if target:
                    run_cmd(["pactl", "set-default-sink", target["name"]])
                    ok_i, out_i, _ = run_cmd(["pactl", "list", "short", "sink-inputs"])
                    if ok_i and out_i:
                        for ln in out_i.splitlines():
                            parts = ln.split()
                            if parts and parts[0].isdigit():
                                run_cmd(["pactl", "move-sink-input", parts[0], target["name"]])
                    self._save_audio_autostart(card_name=cname, profile_id=pid, sink_id=target["name"])
                    self.refresh()
                    return False
                self.refresh()
                if attempts_left > 0:
                    GLib.timeout_add(600, lambda: _post_profile(attempts_left - 1))
                return False

            GLib.timeout_add(350, lambda: _post_profile(2))
        else:
            self.win.notify(f"No se pudo cambiar el perfil de tarjeta: {err}", "error")

    def on_test_sound(self, _btn):
        if shutil.which("speaker-test"):
            subprocess.Popen(
                ["speaker-test", "-t", "sine", "-f", "660", "-l", "1"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.win.notify("Reproduciendo tono de prueba en la salida activa...", "info")
        elif shutil.which("paplay"):
            for wav in (
                "/usr/share/sounds/freedesktop/stereo/bell.oga",
                "/usr/share/sounds/alsa/Front_Center.wav",
            ):
                if Path(wav).exists():
                    subprocess.Popen(
                        ["paplay", wav],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    self.win.notify("Reproduciendo sonido de prueba...", "info")
                    return
            self.win.notify("No se encontró un archivo de sonido de prueba.", "warning")
        else:
            self.win.notify("No está instalado speaker-test ni paplay para probar el audio.", "warning")

    def on_volume_changed(self, scale):
        if self._updating:
            return
        val = int(scale.get_value())
        if self.backend == "PulseAudio/PipeWire":
            run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{val}%"])
        elif self.backend == "PipeWire (wpctl)":
            run_cmd(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{val}%"])
        elif self.backend == "ALSA":
            run_cmd(["amixer", "sset", "Master", f"{val}%"])

    def on_mute_toggled(self, switch, _pspec):
        if self._updating:
            return
        muted = switch.get_active()
        if self.backend == "PulseAudio/PipeWire":
            run_cmd(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "1" if muted else "0"])
        elif self.backend == "PipeWire (wpctl)":
            run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "1" if muted else "0"])
        elif self.backend == "ALSA":
            run_cmd(["amixer", "sset", "Master", "mute" if muted else "unmute"])


# 5. TECLADO
class KeyboardPanel(BasePanel):
    panel_id = "keyboard"
    category = "HARDWARE"
    title = "Teclado"
    subtitle = "Distribución de teclado al instante y persistente para todos los usuarios."
    icon_name = "input-keyboard-symbolic"
    keywords = "teclado keyboard distribucion layout español es us xkb repeticion"

    LAYOUTS = [
        ("es", "Español (España)"),
        ("latam", "Español (Latinoamérica)"),
        ("us", "Inglés (EE.UU.)"),
        ("gb", "Inglés (Reino Unido)"),
        ("fr", "Francés"),
        ("de", "Alemán"),
        ("pt", "Portugués"),
        ("it", "Italiano"),
    ]

    def build(self):
        card = make_card("Distribución de teclado")

        self.layout_combo = Gtk.ComboBoxText()
        for code, name in self.LAYOUTS:
            self.layout_combo.append(code, f"{name} ({code})")
        current_layout = self._current_layout()
        self.layout_combo.set_active_id(current_layout if any(c == current_layout for c, _ in self.LAYOUTS) else "es")
        card.pack_start(make_setting_row("Distribución", "Mapa de teclas activo en X11", self.layout_combo), False, False, 0)

        self.sys_switch = Gtk.Switch()
        self.sys_switch.set_active(True)
        card.pack_start(
            make_setting_row(
                "Aplicar a todo el sistema y nuevos usuarios",
                "Guarda también /etc/X11/xorg.conf.d/00-keyboard.conf y /etc/skel/.xprofile",
                self.sys_switch,
            ),
            False, False, 0,
        )

        test_entry = Gtk.Entry()
        test_entry.set_placeholder_text("Prueba aquí: ñ Ñ á é í ó ú ¿ ? ¡ ! @ # €")
        card.pack_start(make_setting_row("Campo de prueba", "Escribe aquí tras aplicar para comprobar las teclas", test_entry), False, False, 0)

        btn_apply = Gtk.Button(label="Aplicar teclado")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self.on_apply)
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        btn_row.pack_end(btn_apply, False, False, 0)
        card.pack_start(btn_row, False, False, 4)
        self.body.pack_start(card, False, False, 0)

    def _current_layout(self):
        ok, out, _ = run_cmd(["setxkbmap", "-query"])
        if ok:
            for line in out.splitlines():
                if line.startswith("layout:"):
                    return line.split(":", 1)[1].strip().split(",")[0]
        return "es"

    def _update_user_xprofile_kb(self, layout):
        xprof = Path.home() / ".xprofile"
        lines = xprof.read_text(encoding="utf-8", errors="replace").splitlines() if xprof.exists() else []
        lines = [l for l in lines if not l.strip().startswith("setxkbmap ")]
        lines.append(f"setxkbmap {layout} 2>/dev/null || true")
        xprof.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def on_apply(self, _btn):
        layout = self.layout_combo.get_active_id() or "es"
        run_cmd(["setxkbmap", layout])
        xfconf_set("keyboard-layout", "/Default/XkbLayout", layout)
        xfconf_set("keyboard-layout", "/Default/XkbDisable", "false", "bool")
        self._update_user_xprofile_kb(layout)

        if self.sys_switch.get_active():
            script = f"""
mkdir -p /etc/X11/xorg.conf.d /etc/skel
cat > /etc/X11/xorg.conf.d/00-keyboard.conf << 'EOF'
Section "InputClass"
    Identifier "system-keyboard"
    MatchIsKeyboard "on"
    Option "XkbLayout" "{layout}"
EndSection
EOF
touch /etc/skel/.xprofile
grep -v '^setxkbmap ' /etc/skel/.xprofile > /etc/skel/.xprofile.tmp || true
echo 'setxkbmap {layout} 2>/dev/null || true' >> /etc/skel/.xprofile.tmp
mv /etc/skel/.xprofile.tmp /etc/skel/.xprofile
"""
            ok, _, err = run_as_root_with_dialog(self.win, script, f"Guardar teclado '{layout}' de forma global para todo el sistema.")
            if ok:
                self.win.notify(f"Teclado '{layout}' aplicado al instante y guardado para todo el sistema.", "info")
            else:
                self.win.notify(f"Teclado aplicado para tu usuario, pero falló el ajuste global: {err}", "warning")
        else:
            self.win.notify(f"Teclado '{layout}' aplicado para tu sesión actual.", "info")


# 6. RATÓN
class MousePanel(BasePanel):
    panel_id = "mouse"
    category = "HARDWARE"
    title = "Ratón y Panel táctil"
    subtitle = "Botón primario y velocidad del puntero."
    icon_name = "input-mouse-symbolic"
    keywords = "raton mouse puntero touchpad velocidad zurdo diestro"

    def build(self):
        card = make_card("Puntero y botones")

        self.hand_combo = Gtk.ComboBoxText()
        self.hand_combo.append("right", "Botón izquierdo (Diestro)")
        self.hand_combo.append("left", "Botón derecho (Zurdo)")
        self.hand_combo.set_active_id("right")
        self.hand_combo.connect("changed", self.on_hand_changed)
        card.pack_start(make_setting_row("Botón primario", "Define el botón principal del ratón", self.hand_combo), False, False, 0)

        self.speed_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 10, 1)
        self.speed_scale.set_size_request(200, -1)
        self.speed_scale.set_value(5)
        self.speed_scale.connect("value-changed", self.on_speed_changed)
        card.pack_start(make_setting_row("Velocidad del puntero", "Ajusta la aceleración de X11 (xset m)", self.speed_scale), False, False, 0)

        self.body.pack_start(card, False, False, 0)

    def on_hand_changed(self, combo):
        if combo.get_active_id() == "left":
            run_cmd(["xmodmap", "-e", "pointer = 3 2 1"])
            self.win.notify("Ratón configurado para zurdos.", "info")
        else:
            run_cmd(["xmodmap", "-e", "pointer = 1 2 3"])
            self.win.notify("Ratón configurado para diestros.", "info")

    def on_speed_changed(self, scale):
        v = int(scale.get_value())
        run_cmd(["xset", "m", f"{v}/2", "4"])


# 7. ENERGÍA
class PowerPanel(BasePanel):
    panel_id = "power"
    category = "HARDWARE"
    title = "Energía"
    subtitle = "Batería, brillo de pantalla, bloqueo automático, tapa del portátil y acciones de energía."
    icon_name = "battery-good-symbolic"
    keywords = "energia power bateria brillo backlight pantalla bloqueo inactividad tapa lid acpi apagado suspender reiniciar"

    POWER_CFG = Path.home() / ".config" / "mykos-sos" / "power.json"
    ACPI_CFG = Path("/etc/sos-power.json")

    @staticmethod
    def read_battery_info(power_supply_root: Path = Path("/sys/class/power_supply")) -> dict | None:
        if not power_supply_root.is_dir():
            return None
        for dev in sorted(power_supply_root.iterdir()):
            if not dev.is_dir():
                continue
            type_f = dev / "type"
            cap_f = dev / "capacity"
            if not (type_f.is_file() and cap_f.is_file()):
                continue
            try:
                if type_f.read_text(encoding="utf-8", errors="replace").strip().lower() != "battery":
                    continue
                pct = int(cap_f.read_text(encoding="utf-8", errors="replace").strip())
                status_f = dev / "status"
                status = status_f.read_text(encoding="utf-8", errors="replace").strip() if status_f.is_file() else "Unknown"
                return {"name": dev.name, "percent": max(0, min(100, pct)), "status": status}
            except (OSError, ValueError):
                continue
        return None

    @staticmethod
    def read_brightness_pct(backlight_root: Path = Path("/sys/class/backlight")) -> int | None:
        if not backlight_root.is_dir():
            return None
        for dev in sorted(backlight_root.iterdir()):
            max_f = dev / "max_brightness"
            cur_f = dev / "brightness"
            if max_f.is_file() and cur_f.is_file():
                try:
                    mx = int(max_f.read_text(encoding="utf-8").strip())
                    cur = int(cur_f.read_text(encoding="utf-8").strip())
                    if mx > 0:
                        return max(5, min(100, int(round(cur * 100.0 / mx))))
                except (OSError, ValueError):
                    continue
        return None

    def _load_power_cfg(self) -> dict:
        if self.POWER_CFG.is_file():
            try:
                data = json.loads(self.POWER_CFG.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_power_cfg(self, updates: dict):
        cfg = self._load_power_cfg()
        cfg.update(updates)
        try:
            self.POWER_CFG.parent.mkdir(parents=True, exist_ok=True)
            self.POWER_CFG.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass

    def _load_acpi_cfg(self) -> dict:
        cfg = {"lid_action": "suspend", "power_button_action": "poweroff"}
        if self.ACPI_CFG.is_file():
            try:
                data = json.loads(self.ACPI_CFG.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    cfg.update(data)
            except Exception:
                pass
        return cfg

    def build(self):
        self._updating_power = True
        cfg = self._load_power_cfg()
        acpi_cfg = self._load_acpi_cfg()

        # 1. Batería y Brillo (portátiles / monitores con backlight)
        bat = self.read_battery_info()
        bri = self.read_brightness_pct()
        if bat is not None or bri is not None:
            card_hw = make_card("Batería y brillo")
            if bat is not None:
                st_map = {
                    "Charging": "Cargando",
                    "Discharging": "Descargando",
                    "Full": "Completa",
                    "Not charging": "Conectada",
                }
                st_es = st_map.get(bat["status"], bat["status"])
                self.bat_lbl = Gtk.Label(label=f"{bat['percent']}% · {st_es} ({bat['name']})")
                self.bat_lbl.get_style_context().add_class("sos-mono")
                card_hw.pack_start(make_setting_row("Estado de batería", "Lectura directa de /sys/class/power_supply", self.bat_lbl), False, False, 0)
            if bri is not None:
                self.bri_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 5, 100, 5)
                self.bri_scale.set_size_request(220, -1)
                self.bri_scale.set_value_pos(Gtk.PositionType.RIGHT)
                self.bri_scale.set_value(bri)
                self.bri_scale.connect("value-changed", self.on_brightness_changed)
                card_hw.pack_start(
                    make_setting_row("Brillo de pantalla", "Ajuste directo en /sys/class/backlight (sin contraseña)", self.bri_scale),
                    False, False, 0,
                )
            self.body.pack_start(card_hw, False, False, 0)

        # 2. Ahorro de pantalla y bloqueo automático
        card_dpms = make_card("Ahorro de pantalla y bloqueo automático")
        self.blank_combo = Gtk.ComboBoxText()
        for secs, label in [("0", "Nunca"), ("300", "5 minutos"), ("600", "10 minutos"), ("900", "15 minutos"), ("1800", "30 minutos")]:
            self.blank_combo.append(secs, label)
        self.blank_combo.set_active_id(str(cfg.get("dpms_seconds", 600)))
        self.blank_combo.connect("changed", self.on_blank_changed)
        card_dpms.pack_start(make_setting_row("Apagar pantalla tras inactividad", "Controla DPMS y salvapantallas de X11", self.blank_combo), False, False, 0)

        self.idle_lock_combo = Gtk.ComboBoxText()
        for mins, label in [("0", "Nunca"), ("5", "5 minutos"), ("10", "10 minutos"), ("15", "15 minutos"), ("30", "30 minutos")]:
            self.idle_lock_combo.append(mins, label)
        self.idle_lock_combo.set_active_id(str(cfg.get("idle_lock_minutes", 0)))
        self.idle_lock_combo.connect("changed", self.on_idle_lock_changed)
        card_dpms.pack_start(
            make_setting_row("Bloquear sesión automáticamente", "Lanza sos-login --lock tras inactividad real en X11", self.idle_lock_combo),
            False, False, 0,
        )
        self.body.pack_start(card_dpms, False, False, 0)

        # 3. Botón físico y tapa del portátil (sos-acpid)
        card_acpi = make_card("Botón de encendido y tapa del portátil (ACPI)")
        self.lid_combo = Gtk.ComboBoxText()
        for aid, albl in [("suspend", "Bloquear y suspender"), ("lock", "Solo bloquear sesión"), ("poweroff", "Apagar equipo"), ("ignore", "No hacer nada")]:
            self.lid_combo.append(aid, albl)
        self.lid_combo.set_active_id(acpi_cfg.get("lid_action", "suspend"))
        card_acpi.pack_start(make_setting_row("Al cerrar la tapa del portátil", "Gestionado por el servicio SysVinit sos-acpid", self.lid_combo), False, False, 0)

        self.pwr_btn_combo = Gtk.ComboBoxText()
        for aid, albl in [("poweroff", "Apagar limpiamente"), ("suspend", "Bloquear y suspender"), ("lock", "Bloquear sesión"), ("ignore", "No hacer nada")]:
            self.pwr_btn_combo.append(aid, albl)
        self.pwr_btn_combo.set_active_id(acpi_cfg.get("power_button_action", "poweroff"))
        card_acpi.pack_start(make_setting_row("Al pulsar el botón físico de encendido", "Acción ejecutada por sos-acpid", self.pwr_btn_combo), False, False, 0)

        acpi_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        btn_acpi = Gtk.Button(label="Guardar reglas ACPI")
        btn_acpi.get_style_context().add_class("suggested-action")
        btn_acpi.connect("clicked", self.on_save_acpi)
        acpi_row.pack_end(btn_acpi, False, False, 0)
        card_acpi.pack_start(acpi_row, False, False, 4)
        self.body.pack_start(card_acpi, False, False, 0)

        # 4. Acciones inmediatas de energía
        card_act = make_card("Acciones de energía")
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        btn_suspend = Gtk.Button(label="Suspender")
        btn_suspend.connect("clicked", lambda *_: self._power_cmd("suspend", "Suspender MyKOS SOS ahora."))
        btn_reboot = Gtk.Button(label="Reiniciar equipo")
        btn_reboot.connect("clicked", lambda *_: self._power_cmd("reboot", "Reiniciar MyKOS SOS ahora."))
        btn_off = Gtk.Button(label="Apagar equipo")
        btn_off.get_style_context().add_class("sos-danger-btn")
        btn_off.connect("clicked", lambda *_: self._power_cmd("poweroff", "Apagar MyKOS SOS ahora."))
        btn_box.pack_start(btn_suspend, False, False, 0)
        btn_box.pack_start(btn_reboot, False, False, 0)
        btn_box.pack_start(btn_off, False, False, 0)
        card_act.pack_start(btn_box, False, False, 4)
        self.body.pack_start(card_act, False, False, 0)
        self._updating_power = False

    def on_brightness_changed(self, scale):
        if self._updating_power:
            return
        pct = max(5, min(100, int(scale.get_value())))
        run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", "brightness-set", str(pct)], timeout=3)

    @staticmethod
    def write_dpms_autostart(secs: int, autostart_dir: Path | None = None) -> Path:
        autostart = autostart_dir if autostart_dir is not None else (Path.home() / ".config" / "autostart")
        autostart.mkdir(parents=True, exist_ok=True)
        desktop = autostart / "sos-power-dpms.desktop"
        if secs <= 0:
            exec_cmd = 'sh -c "xset s off -dpms >/dev/null 2>&1 || true"'
        else:
            s = int(secs)
            exec_cmd = f'sh -c "xset s {s} >/dev/null 2>&1; xset +dpms >/dev/null 2>&1; xset dpms {s} {s} {s} >/dev/null 2>&1 || true"'
        desktop.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=MyKOS SOS Screen Blanking (DPMS)\n"
            f"Exec={exec_cmd}\n"
            "OnlyShowIn=XFCE;\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
        return desktop

    def on_blank_changed(self, combo):
        if self._updating_power:
            return
        secs = int(combo.get_active_id() or "0")
        self._save_power_cfg({"dpms_seconds": secs})
        try:
            self.write_dpms_autostart(secs)
        except OSError:
            pass
        if secs == 0:
            run_cmd(["xset", "s", "off"])
            run_cmd(["xset", "-dpms"])
            self.win.notify("Apagado automático de pantalla desactivado.", "info")
        else:
            run_cmd(["xset", "s", str(secs)])
            run_cmd(["xset", "+dpms"])
            run_cmd(["xset", "dpms", str(secs), str(secs), str(secs)])
            self.win.notify(f"Pantalla configurada para apagarse tras {secs // 60} min.", "info")

    def on_idle_lock_changed(self, combo):
        if self._updating_power:
            return
        mins = int(combo.get_active_id() or "0")
        self._save_power_cfg({"idle_lock_minutes": mins})
        autostart = Path.home() / ".config" / "autostart"
        desktop = autostart / "sos-idle-lock.desktop"
        if mins > 0:
            try:
                autostart.mkdir(parents=True, exist_ok=True)
                desktop.write_text(
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    "Name=MyKOS SOS Auto-Lock\n"
                    "Exec=/usr/local/bin/sos-idle-lock\n"
                    "OnlyShowIn=XFCE;\n"
                    "X-GNOME-Autostart-enabled=true\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
            if shutil.which("/usr/local/bin/sos-idle-lock") or shutil.which("sos-idle-lock"):
                subprocess.Popen(
                    ["/usr/local/bin/sos-idle-lock" if Path("/usr/local/bin/sos-idle-lock").exists() else "sos-idle-lock"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            self.win.notify(f"Bloqueo automático activado tras {mins} minutos de inactividad.", "info")
        else:
            try:
                desktop.unlink(missing_ok=True)
            except OSError:
                pass
            self.win.notify("Bloqueo automático por inactividad desactivado.", "info")

    def on_save_acpi(self, _btn):
        payload = json.dumps(
            {
                "lid_action": self.lid_combo.get_active_id() or "suspend",
                "power_button_action": self.pwr_btn_combo.get_active_id() or "poweroff",
            },
            indent=2,
        )
        script = f"""
set -e
cat > /etc/sos-power.json << 'EOF_ACPI'
{payload}
EOF_ACPI
chmod 644 /etc/sos-power.json
"""
        ok, _, err = run_as_root_with_dialog(self.win, script, "Guardar reglas ACPI en /etc/sos-power.json.")
        if ok:
            self.win.notify("Reglas ACPI guardadas en /etc/sos-power.json.", "info")
        else:
            self.win.notify(f"No se pudieron guardar las reglas ACPI: {err}", "error")

    def _power_cmd(self, action, reason):
        ok, _, _ = run_cmd(["sudo", "-n", "/usr/local/bin/sos-power-helper", action], timeout=8)
        if not ok:
            run_as_root_with_dialog(self.win, f"/usr/local/bin/sos-power-helper {action} || /sbin/{action}", reason)


# 8. REGIÓN E IDIOMA
class RegionLanguagePanel(BasePanel):
    panel_id = "region"
    category = "SISTEMA"
    title = "Región e Idioma"
    subtitle = "Selecciona el idioma desde la interfaz y fíjalo para ti o para todos los usuarios."
    icon_name = "preferences-desktop-locale-symbolic"
    keywords = "idioma lenguaje region locale español ingles traduccion es_ES"

    CURATED_LOCALES = [
        ("es_ES.UTF-8", "Español (España)", "es_ES:es"),
        ("es_MX.UTF-8", "Español (México)", "es_MX:es"),
        ("ca_ES.UTF-8", "Català (España)", "ca_ES:ca:es"),
        ("gl_ES.UTF-8", "Galego (España)", "gl_ES:gl:es"),
        ("eu_ES.UTF-8", "Euskara (España)", "eu_ES:eu:es"),
        ("en_US.UTF-8", "English (United States)", "en_US:en"),
        ("en_GB.UTF-8", "English (United Kingdom)", "en_GB:en"),
        ("fr_FR.UTF-8", "Français (France)", "fr_FR:fr"),
        ("de_DE.UTF-8", "Deutsch (Deutschland)", "de_DE:de"),
        ("pt_PT.UTF-8", "Português (Portugal)", "pt_PT:pt"),
        ("it_IT.UTF-8", "Italiano (Italia)", "it_IT:it"),
    ]

    def build(self):
        card = make_card("Idioma del sistema")

        current_lang = os.environ.get("LANG", "No definido")
        self.cur_lbl = Gtk.Label(label=current_lang)
        self.cur_lbl.get_style_context().add_class("sos-badge")
        card.pack_start(make_setting_row("Idioma activo en esta sesión", "Variable LANG actual", self.cur_lbl), False, False, 0)

        self.lang_combo = Gtk.ComboBoxText()
        for code, name, _ in self.CURATED_LOCALES:
            self.lang_combo.append(code, f"{name}  —  {code}")
        default_id = current_lang if any(c == current_lang for c, _, _ in self.CURATED_LOCALES) else "es_ES.UTF-8"
        self.lang_combo.set_active_id(default_id)
        card.pack_start(make_setting_row("Nuevo idioma", "Se aplicará al escritorio, menús y aplicaciones", self.lang_combo), False, False, 0)

        self.sys_switch = Gtk.Switch()
        self.sys_switch.set_active(True)
        card.pack_start(
            make_setting_row(
                "Aplicar a todo el sistema y nuevos usuarios",
                "Compila el locale si falta y configura /etc/locale.conf, /etc/profile.d/i18n.sh y /etc/skel/.xprofile",
                self.sys_switch,
            ),
            False, False, 0,
        )

        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_apply = Gtk.Button(label="Aplicar idioma")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self.on_apply)
        btn_logout = Gtk.Button(label="Cerrar sesión para aplicar")
        btn_logout.connect("clicked", self.on_logout)
        btn_row.pack_end(btn_apply, False, False, 0)
        btn_row.pack_end(btn_logout, False, False, 0)
        card.pack_start(btn_row, False, False, 6)
        self.body.pack_start(card, False, False, 0)

    def _write_user_locale(self, loc_code, language_val):
        for filename in (".xprofile", ".profile"):
            f = Path.home() / filename
            lines = f.read_text(encoding="utf-8", errors="replace").splitlines() if f.exists() else []
            filtered = [
                l for l in lines
                if not re.match(r"^\s*export\s+(LANG|LANGUAGE|LC_ALL)=", l)
            ]
            filtered.extend([
                f"export LANG={loc_code}",
                f"export LANGUAGE={language_val}",
                f"export LC_ALL={loc_code}",
            ])
            f.write_text("\n".join(filtered) + "\n", encoding="utf-8")

    def on_apply(self, _btn):
        loc_code = self.lang_combo.get_active_id() or "es_ES.UTF-8"
        language_val = next((lv for c, _, lv in self.CURATED_LOCALES if c == loc_code), loc_code.split(".")[0])
        base_locale = loc_code.split(".")[0]

        self._write_user_locale(loc_code, language_val)

        if self.sys_switch.get_active():
            script = f"""
set -e
if ! locale -a | grep -qi '^{base_locale}\\.utf'; then
    localedef -i {base_locale} -f UTF-8 {loc_code}
fi
cat > /etc/locale.conf << 'EOF'
LANG={loc_code}
LANGUAGE={language_val}
LC_ALL={loc_code}
EOF
cat > /etc/environment << 'EOF'
LANG={loc_code}
LANGUAGE={language_val}
LC_ALL={loc_code}
EOF
mkdir -p /etc/profile.d /etc/skel
cat > /etc/profile.d/i18n.sh << 'EOF'
export LANG={loc_code}
export LANGUAGE={language_val}
export LC_ALL={loc_code}
EOF
chmod 644 /etc/profile.d/i18n.sh
if ! grep -q '/etc/profile.d' /etc/profile 2>/dev/null; then
    cat >> /etc/profile << 'EOF'
for f in /etc/profile.d/*.sh; do
    [ -r "$f" ] && . "$f"
done
unset f
EOF
fi
touch /etc/skel/.xprofile
grep -Ev '^export (LANG|LANGUAGE|LC_ALL)=' /etc/skel/.xprofile > /etc/skel/.xprofile.tmp || true
cat >> /etc/skel/.xprofile.tmp << 'EOF'
export LANG={loc_code}
export LANGUAGE={language_val}
export LC_ALL={loc_code}
EOF
mv /etc/skel/.xprofile.tmp /etc/skel/.xprofile
"""
            ok, _, err = run_as_root_with_dialog(
                self.win,
                script,
                f"Fijar el idioma {loc_code} para todo el sistema y cualquier usuario futuro.",
            )
            if ok:
                self.cur_lbl.set_text(f"{loc_code} (al reiniciar sesión)")
                self.win.notify(
                    f"Idioma {loc_code} guardado para todo el sistema. Cierra sesión y vuelve a entrar para verlo aplicado.",
                    "info",
                )
            else:
                self.win.notify(f"Guardado para tu usuario, pero falló la configuración global: {err}", "warning")
        else:
            self.cur_lbl.set_text(f"{loc_code} (al reiniciar sesión)")
            self.win.notify(
                f"Idioma {loc_code} guardado para tu usuario. Cierra sesión y vuelve a entrar.",
                "info",
            )

    def on_logout(self, _btn):
        if shutil.which("xfce4-session-logout"):
            subprocess.Popen(["xfce4-session-logout", "--logout"])
        else:
            self.win.notify("Cierra la sesión desde el menú de XFCE para aplicar el nuevo idioma.", "info")


# 9. FECHA Y HORA
class DateTimePanel(BasePanel):
    panel_id = "datetime"
    category = "SISTEMA"
    title = "Fecha y Hora"
    subtitle = "Reloj del sistema y zona horaria."
    icon_name = "preferences-system-time-symbolic"
    keywords = "fecha hora reloj timezone zona horaria madrid"

    COMMON_ZONES = [
        "Europe/Madrid",
        "Atlantic/Canary",
        "Europe/London",
        "Europe/Paris",
        "Europe/Berlin",
        "America/Mexico_City",
        "America/Bogota",
        "America/Argentina/Buenos_Aires",
        "UTC",
    ]

    def build(self):
        card = make_card("Reloj y zona horaria")

        self.clock_lbl = Gtk.Label(label="—")
        self.clock_lbl.get_style_context().add_class("sos-mono")
        card.pack_start(make_setting_row("Fecha y hora actual", "Actualización en tiempo real", self.clock_lbl), False, False, 0)

        self.tz_combo = Gtk.ComboBoxText()
        for z in self.COMMON_ZONES:
            self.tz_combo.append(z, z)
        cur_tz = self._detect_tz()
        if cur_tz not in self.COMMON_ZONES:
            self.tz_combo.append(cur_tz, cur_tz)
        self.tz_combo.set_active_id(cur_tz)
        card.pack_start(make_setting_row("Zona horaria", "Región horaria del sistema", self.tz_combo), False, False, 0)

        self.tz_status_lbl = Gtk.Label(label="")
        self.tz_status_lbl.set_xalign(0)
        self.tz_status_lbl.set_line_wrap(True)
        self.tz_status_lbl.get_style_context().add_class("sos-muted")
        card.pack_start(self.tz_status_lbl, False, False, 2)

        btn_apply = Gtk.Button(label="Aplicar zona horaria")
        btn_apply.get_style_context().add_class("suggested-action")
        btn_apply.connect("clicked", self.on_apply_tz)
        btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        btn_row.pack_end(btn_apply, False, False, 0)
        card.pack_start(btn_row, False, False, 4)

        self.body.pack_start(card, False, False, 0)
        self._refresh_tz_status()
        self._tick()
        GLib.timeout_add_seconds(1, self._tick)

    def _detect_tz_info(self, etc_dir=Path("/etc"), zoneinfo_dir=Path("/usr/share/zoneinfo")):
        """Devuelve (tz_activa, aviso) comprobando que /etc/localtime exista y resuelva a tzdata válido."""
        lt = etc_dir / "localtime"
        tz_file = etc_dir / "timezone"
        file_tz = ""
        if tz_file.is_file():
            file_tz = tz_file.read_text(errors="replace").strip()

        resolved_tz = ""
        warning = ""
        if lt.is_symlink():
            try:
                target = lt.resolve(strict=True)
                target_str = str(target)
                zi_prefix = str(zoneinfo_dir.resolve()) if zoneinfo_dir.exists() else str(zoneinfo_dir)
                if target_str.startswith(zi_prefix.rstrip("/") + "/"):
                    resolved_tz = target_str[len(zi_prefix.rstrip("/")) + 1:]
                elif "zoneinfo/" in target_str:
                    resolved_tz = target_str.split("zoneinfo/", 1)[1]
            except OSError:
                warning = "Aviso: /etc/localtime es un enlace roto (falta tzdata); el sistema está usando UTC."
        elif lt.is_file():
            resolved_tz = file_tz or "UTC"
        else:
            warning = "Aviso: /etc/localtime no existe; el sistema está usando UTC."

        if resolved_tz and file_tz and resolved_tz != file_tz:
            warning = f"Aviso: /etc/timezone indica {file_tz}, pero /etc/localtime apunta a {resolved_tz}."
        if not resolved_tz and file_tz and not (zoneinfo_dir / file_tz).is_file():
            warning = f"Aviso: falta {zoneinfo_dir / file_tz} (tzdata incompleto); el reloj opera en UTC."

        active_tz = resolved_tz or file_tz or "UTC"
        return active_tz, warning

    def _detect_tz(self):
        active_tz, _ = self._detect_tz_info()
        return active_tz

    def _refresh_tz_status(self):
        active_tz, warning = self._detect_tz_info()
        offset = time.strftime("%z")
        if warning:
            self.tz_status_lbl.set_text(f"{warning} (desfase actual: UTC{offset})")
        else:
            self.tz_status_lbl.set_text(f"Zona activa verificada: {active_tz} (UTC{offset})")

    def _tick(self):
        now = datetime.datetime.now()
        self.clock_lbl.set_text(now.strftime("%Y-%m-%d  %H:%M:%S"))
        return True

    def on_apply_tz(self, _btn):
        tz = self.tz_combo.get_active_id() or "Europe/Madrid"
        if not re.fullmatch(r"[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*", tz):
            self.win.notify(f"Zona horaria no válida: {tz}", "error")
            return
        q_tz = shlex.quote(tz)
        script = f"""
set -e
TZ_NAME={q_tz}
ZI="/usr/share/zoneinfo/$TZ_NAME"
if [ ! -f "$ZI" ]; then
    echo "Falta el fichero de zona horaria $ZI (paquete tzdata ausente o incompleto)." >&2
    exit 1
fi
ln -sf "../usr/share/zoneinfo/$TZ_NAME" /etc/localtime
printf '%s\n' "$TZ_NAME" > /etc/timezone
chmod 644 /etc/timezone
mkdir -p /etc/sysconfig
printf 'UTC=1\nCLOCKPARAMS=\n' > /etc/sysconfig/clock
chmod 644 /etc/sysconfig/clock
readlink -e /etc/localtime >/dev/null
"""
        ok, _, err = run_as_root_with_dialog(self.win, script, f"Cambiar la zona horaria a {tz}.")
        if ok:
            try:
                os.environ["TZ"] = tz
                time.tzset()
            except Exception:
                pass
            self._refresh_tz_status()
            self._tick()
            self.win.notify(
                f"Zona horaria cambiada a {tz}. Reinicia la sesión o el panel para actualizar el reloj de la barra.",
                "info",
            )
        else:
            self.win.notify(f"No se pudo cambiar la zona horaria: {err}", "error")


# 10. USUARIOS
class UsersPanel(BasePanel):
    panel_id = "users"
    category = "SISTEMA"
    title = "Usuarios"
    subtitle = "Gestiona tu cuenta, cambia contraseñas o crea usuarios heredando el idioma del sistema."
    icon_name = "system-users-symbolic"
    keywords = "usuarios cuentas contraseña password crear nuevo usuario ruben"

    def build(self):
        card_list = make_card("Cuentas de usuario")
        self.users_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card_list.pack_start(self.users_box, False, False, 0)

        btn_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_add = Gtk.Button(label="Crear nuevo usuario")
        btn_add.get_style_context().add_class("suggested-action")
        btn_add.connect("clicked", self.on_add_user)
        btn_pw = Gtk.Button(label="Cambiar contraseña")
        btn_pw.connect("clicked", self.on_change_pw)
        btn_bar.pack_start(btn_add, False, False, 0)
        btn_bar.pack_start(btn_pw, False, False, 0)
        card_list.pack_start(btn_bar, False, False, 6)
        self.body.pack_start(card_list, False, False, 0)
        self.refresh()

    def refresh(self):
        for c in self.users_box.get_children():
            self.users_box.remove(c)
        cur_user = pwd.getpwuid(os.getuid()).pw_name
        for p in sorted(pwd.getpwall(), key=lambda x: x.pw_uid):
            if (p.pw_uid >= 1000 and p.pw_uid < 65000) or p.pw_name == cur_user:
                groups = [g.gr_name for g in grp.getgrall() if p.pw_name in g.gr_mem]
                desc = f"UID {p.pw_uid} · {p.pw_dir} · {p.pw_shell}"
                if groups:
                    desc += f" · Grupos: {', '.join(groups[:5])}"
                badge = Gtk.Label(label="Activo" if p.pw_name == cur_user else "Usuario")
                badge.get_style_context().add_class("sos-badge")
                self.users_box.pack_start(make_setting_row(p.pw_name, desc, badge), False, False, 0)
        self.users_box.show_all()

    def on_add_user(self, _btn):
        dlg = Gtk.Dialog(title="Crear nuevo usuario", transient_for=self.win, flags=Gtk.DialogFlags.MODAL)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Crear", Gtk.ResponseType.OK)
        dlg.set_default_size(360, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_border_width(16)

        e_user = Gtk.Entry()
        e_user.set_placeholder_text("Nombre de usuario (ej. taller)")
        e_pw = Gtk.Entry()
        e_pw.set_visibility(False)
        e_pw.set_placeholder_text("Contraseña")
        chk_admin = Gtk.CheckButton(label="Añadir al grupo wheel/sudo (administrador)")
        chk_admin.set_active(True)

        area.pack_start(e_user, False, False, 0)
        area.pack_start(e_pw, False, False, 0)
        area.pack_start(chk_admin, False, False, 0)
        dlg.show_all()
        resp = dlg.run()
        uname = e_user.get_text().strip()
        upw = e_pw.get_text()
        is_admin = chk_admin.get_active()
        dlg.destroy()

        if resp != Gtk.ResponseType.OK:
            return
        if not re.match(r"^[a-z_][a-z0-9_-]{1,30}$", uname) or not upw:
            self.win.notify("Nombre de usuario inválido (usa minúsculas) o contraseña vacía.", "error")
            return

        extra_grp = "-G wheel" if is_admin else ""
        script = f"""
set -e
useradd -m -s /bin/bash {extra_grp} {shlex.quote(uname)} 2>/dev/null || useradd -m -s /bin/bash {shlex.quote(uname)}
echo {shlex.quote(uname + ':' + upw)} | chpasswd
if [ -f /etc/skel/.xprofile ]; then
    cp /etc/skel/.xprofile /home/{shlex.quote(uname)}/.xprofile
    chown {shlex.quote(uname)}:{shlex.quote(uname)} /home/{shlex.quote(uname)}/.xprofile
fi
"""
        ok, _, err = run_as_root_with_dialog(self.win, script, f"Crear el usuario '{uname}'.")
        if ok:
            self.win.notify(f"Usuario '{uname}' creado con la configuración de idioma global.", "info")
            self.refresh()
        else:
            self.win.notify(f"Error creando usuario: {err}", "error")

    def on_change_pw(self, _btn):
        cur_user = pwd.getpwuid(os.getuid()).pw_name
        dlg = Gtk.Dialog(title=f"Cambiar contraseña de {cur_user}", transient_for=self.win, flags=Gtk.DialogFlags.MODAL)
        dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, "Guardar", Gtk.ResponseType.OK)
        dlg.set_default_size(360, -1)
        area = dlg.get_content_area()
        area.set_spacing(10)
        area.set_border_width(16)

        e1 = Gtk.Entry()
        e1.set_visibility(False)
        e1.set_placeholder_text("Nueva contraseña")
        e2 = Gtk.Entry()
        e2.set_visibility(False)
        e2.set_placeholder_text("Repetir nueva contraseña")
        area.pack_start(e1, False, False, 0)
        area.pack_start(e2, False, False, 0)
        dlg.show_all()
        resp = dlg.run()
        p1, p2 = e1.get_text(), e2.get_text()
        dlg.destroy()

        if resp != Gtk.ResponseType.OK:
            return
        if not p1 or p1 != p2:
            self.win.notify("Las contraseñas no coinciden o están vacías.", "error")
            return
        script = f"echo {shlex.quote(cur_user + ':' + p1)} | chpasswd"
        ok, _, err = run_as_root_with_dialog(self.win, script, f"Actualizar la contraseña de {cur_user}.")
        if ok:
            self.win.notify(f"Contraseña de '{cur_user}' actualizada.", "info")
        else:
            self.win.notify(f"No se pudo cambiar la contraseña: {err}", "error")


# 11. ACERCA DE SOS
class AboutPanel(BasePanel):
    panel_id = "about"
    category = "SISTEMA"
    title = "Acerca de SOS"
    subtitle = "Información del sistema operativo, hardware y estado del taller."
    icon_name = "help-about-symbolic"
    keywords = "acerca de about sistema kernel cpu ram disco version mykos sos"

    def build(self):
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        hero.get_style_context().add_class("sos-hero")
        h_title = Gtk.Label(label="MyKOS SOS 13.0 — Tu Máquina, Tus Reglas")
        h_title.set_xalign(0)
        h_title.get_style_context().add_class("sos-hero-title")
        h_sub = Gtk.Label(label="Arquitectura Soberana · Base Linux From Scratch 12.4 · Taller Rubén")
        h_sub.set_xalign(0)
        h_sub.get_style_context().add_class("sos-hero-sub")
        hero.pack_start(h_title, False, False, 0)
        hero.pack_start(h_sub, False, False, 0)
        self.body.pack_start(hero, False, False, 0)

        card = make_card("Especificaciones del equipo")
        info_rows = [
            ("Nombre del equipo", socket.gethostname()),
            ("Sistema operativo", self._read_os_name()),
            ("Kernel", os.uname().release),
            ("Arquitectura", os.uname().machine),
            ("Procesador", self._read_cpu()),
            ("Memoria RAM", self._read_ram()),
            ("Disco raíz (/)", self._read_disk()),
            ("Entorno de escritorio", os.environ.get("XDG_CURRENT_DESKTOP", "XFCE4 / X11")),
        ]
        for k, v in info_rows:
            val = Gtk.Label(label=v)
            val.set_selectable(True)
            val.get_style_context().add_class("sos-mono")
            card.pack_start(make_setting_row(k, "", val), False, False, 0)
        self.body.pack_start(card, False, False, 0)

        upd_card = make_card("Actualizaciones del sistema (OTA)")
        btn_upd = Gtk.Button(label="Abrir Actualizaciones SOS")
        btn_upd.connect("clicked", self._on_open_updater)
        upd_card.pack_start(
            make_setting_row(
                "Canal oficial GitHub Releases (eskib0/SOS)",
                "Descarga e instala actualizaciones verificadas con firma SHA-256 y respaldo automático.",
                btn_upd,
            ),
            False,
            False,
            0,
        )
        self.body.pack_start(upd_card, False, False, 0)

    def _on_open_updater(self, _btn):
        updater = shutil.which("sos-update") or "/usr/local/bin/sos-update"
        if Path(updater).exists():
            subprocess.Popen([updater])
        else:
            self.window.notify("sos-update no está instalado en este equipo.", Gtk.MessageType.WARNING)

    def _read_os_name(self):
        vfile = Path("/etc/sos-version.json")
        if vfile.exists():
            try:
                vdata = json.loads(vfile.read_text(encoding="utf-8"))
                if vdata.get("version"):
                    return f"MyKOS SOS {vdata['version']} ({vdata.get('base', 'LFS 12.4')})"
            except Exception:
                pass
        p = Path("/etc/os-release")
        if p.exists():
            for line in p.read_text(errors="replace").splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
        return "MyKOS SOS 13.0 (LFS 12.4)"

    def _read_cpu(self):
        try:
            for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except Exception:
            pass
        return f"{os.cpu_count() or 1} núcleos"

    def _read_ram(self):
        try:
            info = {}
            for line in Path("/proc/meminfo").read_text(errors="replace").splitlines():
                k, v = line.split(":", 1)
                info[k] = int(v.strip().split()[0])
            total = info.get("MemTotal", 0) / (1024 * 1024)
            avail = info.get("MemAvailable", 0) / (1024 * 1024)
            return f"{total:.2f} GiB totales ({avail:.2f} GiB libres)"
        except Exception:
            return "No disponible"

    def _read_disk(self):
        try:
            st = shutil.disk_usage("/")
            used = st.used / (1024 ** 3)
            total = st.total / (1024 ** 3)
            return f"{used:.1f} GiB usados de {total:.1f} GiB"
        except Exception:
            return "No disponible"


# ---------------------------------------------------------------------------
# Ventana Principal
# ---------------------------------------------------------------------------

class SOSSettingsWindow(Gtk.ApplicationWindow):
    PANEL_CLASSES = [
        NetworkPanel,
        BluetoothPanel,
        AppearancePanel,
        DisplayPanel,
        SoundPanel,
        KeyboardPanel,
        MousePanel,
        PowerPanel,
        RegionLanguagePanel,
        DateTimePanel,
        UsersPanel,
        AboutPanel,
    ]

    def __init__(self, app, start_panel=None):
        super().__init__(application=app, title=APP_NAME)
        screen = Gdk.Screen.get_default()
        sw = screen.get_width() if screen else 1024
        sh = screen.get_height() if screen else 768
        self.set_default_size(min(960, max(640, sw - 24)), min(660, max(480, sh - 60)))
        self.set_position(Gtk.WindowPosition.CENTER)
        if Path("/usr/share/pixmaps/sos-settings.png").exists():
            try:
                self.set_icon_from_file("/usr/share/pixmaps/sos-settings.png")
            except Exception:
                pass

        self._load_css()

        self.header = Gtk.HeaderBar()
        self.header.set_show_close_button(True)
        self.header.set_title(APP_NAME)
        self.header.set_subtitle("MyKOS SOS 13.0")
        self.set_titlebar(self.header)

        root_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.add(root_box)

        sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sidebar_box.set_size_request(230, -1)
        sidebar_box.get_style_context().add_class("sos-sidebar")

        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text("Buscar ajuste...")
        self.search_entry.set_margin_top(12)
        self.search_entry.set_margin_start(12)
        self.search_entry.set_margin_end(12)
        self.search_entry.connect("search-changed", self.on_search_changed)
        sidebar_box.pack_start(self.search_entry, False, False, 0)

        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-selected", self.on_row_selected)
        side_scroll.add(self.listbox)
        sidebar_box.pack_start(side_scroll, True, True, 0)
        root_box.pack_start(sidebar_box, False, False, 0)

        right_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.infobar = Gtk.InfoBar()
        self.infobar.set_show_close_button(True)
        self.infobar.connect("response", lambda ib, *_: ib.hide())
        self.info_label = Gtk.Label(label="")
        self.info_label.set_line_wrap(True)
        self.infobar.get_content_area().add(self.info_label)
        self.infobar.set_no_show_all(True)
        right_box.pack_start(self.infobar, False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(140)
        right_box.pack_start(self.stack, True, True, 0)
        root_box.pack_start(right_box, True, True, 0)

        self.panels = {}
        self.rows_by_id = {}
        last_cat = None
        for cls in self.PANEL_CLASSES:
            panel = cls(self)
            self.panels[panel.panel_id] = panel
            self.stack.add_named(panel.widget(), panel.panel_id)

            if panel.category != last_cat:
                cat_row = Gtk.ListBoxRow()
                cat_row.set_selectable(False)
                cat_row.set_activatable(False)
                cat_row.is_category = True
                c_lbl = Gtk.Label(label=panel.category)
                c_lbl.set_xalign(0)
                c_lbl.get_style_context().add_class("sos-category-label")
                cat_row.add(c_lbl)
                self.listbox.add(cat_row)
                last_cat = panel.category

            row = Gtk.ListBoxRow()
            row.panel_id = panel.panel_id
            row.search_text = f"{panel.title} {panel.subtitle} {panel.keywords}".lower()
            row.is_category = False
            row.get_style_context().add_class("sos-sidebar-row")

            hb = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            img = self._safe_sidebar_icon(panel.panel_id, panel.icon_name)
            lbl = Gtk.Label(label=panel.title)
            lbl.set_xalign(0)
            hb.pack_start(img, False, False, 0)
            hb.pack_start(lbl, True, True, 0)
            row.add(hb)
            self.listbox.add(row)
            self.rows_by_id[panel.panel_id] = row

        self.show_all()

        target = start_panel if start_panel in self.rows_by_id else "region"
        self.listbox.select_row(self.rows_by_id[target])

    def _safe_sidebar_icon(self, panel_id, icon_name):
        glyphs = {
            "network": "⇄", "bluetooth": "❖", "appearance": "◐", "display": "▭",
            "sound": "♫", "keyboard": "⌨", "mouse": "◎", "power": "⚡",
            "region": "⊕", "datetime": "◷", "users": "☺", "about": "✦",
        }
        theme = Gtk.IconTheme.get_default()
        if theme and icon_name:
            candidates = [icon_name]
            if icon_name.endswith("-symbolic"):
                candidates.append(icon_name[:-9])
            for cand in candidates:
                try:
                    pb = theme.load_icon(cand, 16, 0)
                    if pb:
                        return Gtk.Image.new_from_pixbuf(pb)
                except Exception:
                    pass
        return Gtk.Label(label=glyphs.get(panel_id, "•"))

    def _load_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS_STYLES)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def on_row_selected(self, _listbox, row):
        if not row or getattr(row, "is_category", False):
            return
        pid = row.panel_id
        self.stack.set_visible_child_name(pid)
        panel = self.panels[pid]
        self.header.set_subtitle(panel.title)

    def on_search_changed(self, entry):
        q = entry.get_text().strip().lower()
        for row in self.listbox.get_children():
            if getattr(row, "is_category", False):
                row.set_visible(not q)
            else:
                row.set_visible((not q) or (q in row.search_text))

    def notify(self, message, level="info"):
        types = {
            "info": Gtk.MessageType.INFO,
            "warning": Gtk.MessageType.WARNING,
            "error": Gtk.MessageType.ERROR,
        }
        self.infobar.set_message_type(types.get(level, Gtk.MessageType.INFO))
        self.info_label.set_text(message)
        self.infobar.show_all()


class SOSSettingsApp(Gtk.Application):
    def __init__(self, start_panel=None):
        super().__init__(application_id="org.mykos.sos.settings")
        self.start_panel = start_panel

    def do_activate(self):
        win = SOSSettingsWindow(self, start_panel=self.start_panel)
        win.present()


def main():
    start_panel = sys.argv[1] if len(sys.argv) > 1 else None
    app = SOSSettingsApp(start_panel=start_panel)
    sys.exit(app.run(None))


if __name__ == "__main__":
    main()
