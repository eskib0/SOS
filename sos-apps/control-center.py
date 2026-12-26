#!/usr/bin/env python3
import os
import re
import shutil
import subprocess
import threading
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib

CSS = b"""
window {
    background-color: #0f1419;
    color: #e6edf3;
}
.sos-header {
    background-color: #161d26;
    border-bottom: 1px solid #263241;
    padding: 10px 14px;
}
.sos-title {
    font-size: 16px;
    font-weight: bold;
    color: #38bdf8;
}
.sos-sub {
    font-size: 11px;
    color: #8b9bb0;
}
.sos-section {
    font-size: 13px;
    font-weight: bold;
    color: #7dd3fc;
}
.sos-status {
    font-size: 11px;
    color: #94a3b8;
}
notebook header {
    background-color: #131a23;
    border-bottom: 1px solid #263241;
}
notebook tab {
    padding: 8px 14px;
    color: #94a3b8;
}
notebook tab:checked {
    color: #38bdf8;
    border-bottom: 2px solid #38bdf8;
}
button {
    background-color: #1d2836;
    color: #e6edf3;
    border: 1px solid #2c3b4d;
    border-radius: 6px;
    padding: 6px 12px;
}
button:hover {
    background-color: #263649;
}
button.primary {
    background-color: #0284c7;
    border-color: #0ea5e9;
    color: #ffffff;
    font-weight: bold;
}
textview, textview text, treeview {
    background-color: #121922;
    color: #e6edf3;
    font-family: monospace;
}
entry, combobox button {
    background-color: #18202a;
    color: #e6edf3;
    border: 1px solid #2c3b4d;
    border-radius: 6px;
    padding: 5px 8px;
}
"""


def run_cmd(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except FileNotFoundError:
        return 127, "", f"Comando no encontrado: {cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", "Tiempo de espera agotado"
    except Exception as exc:
        return 1, "", str(exc)


class ControlCenter(Gtk.Window):
    def __init__(self):
        super().__init__(title="Centro de Control MyKOS SOS")
        self.set_default_size(820, 560)
        self.set_position(Gtk.WindowPosition.CENTER)
        self._updating_vol = False
        self._display_modes = {}

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        # Cabecera
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("sos-header")
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl_t = Gtk.Label(label="Centro de Control — MyKOS SOS")
        lbl_t.set_xalign(0)
        lbl_t.get_style_context().add_class("sos-title")
        lbl_s = Gtk.Label(label="Sistema, Red (NetworkManager), Audio (PipeWire), Bluetooth y Pantalla")
        lbl_s.set_xalign(0)
        lbl_s.get_style_context().add_class("sos-sub")
        tbox.pack_start(lbl_t, False, False, 0)
        tbox.pack_start(lbl_s, False, False, 0)
        header.pack_start(tbox, True, True, 0)
        root.pack_start(header, False, False, 0)

        # Pestañas
        self.notebook = Gtk.Notebook()
        root.pack_start(self.notebook, True, True, 0)

        self.notebook.append_page(self.build_system_tab(), Gtk.Label(label="Sistema"))
        self.notebook.append_page(self.build_network_tab(), Gtk.Label(label="Red"))
        self.notebook.append_page(self.build_audio_tab(), Gtk.Label(label="Audio"))
        self.notebook.append_page(self.build_bt_tab(), Gtk.Label(label="Bluetooth"))
        self.notebook.append_page(self.build_display_tab(), Gtk.Label(label="Pantalla"))

        # Barra inferior
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        footer.set_border_width(8)
        self.status_lbl = Gtk.Label(label="Listo")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-status")
        footer.pack_start(self.status_lbl, True, True, 0)
        root.pack_start(footer, False, False, 0)

        # Carga inicial en segundo plano
        self.refresh_system()
        self.refresh_network()
        self.refresh_audio()
        self.refresh_bt()
        self.refresh_display()

    def set_status(self, msg):
        GLib.idle_add(self.status_lbl.set_text, msg)

    def run_bg(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def make_textview(self):
        sc = Gtk.ScrolledWindow()
        sc.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        sc.set_shadow_type(Gtk.ShadowType.IN)
        tv = Gtk.TextView()
        tv.set_editable(False)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.set_left_margin(8)
        tv.set_right_margin(8)
        tv.set_top_margin(8)
        tv.set_bottom_margin(8)
        sc.add(tv)
        return sc, tv.get_buffer()

    # ---------------- 1. SISTEMA ----------------
    def build_system_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Estado del sistema y servicios SysV")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-section")
        top.pack_start(lbl, True, True, 0)
        btn = Gtk.Button(label="Actualizar")
        btn.connect("clicked", lambda *_: self.refresh_system())
        top.pack_end(btn, False, False, 0)
        box.pack_start(top, False, False, 0)

        sc, self.sys_buf = self.make_textview()
        box.pack_start(sc, True, True, 0)
        return box

    def refresh_system(self):
        def work():
            lines = []
            _, uname, _ = run_cmd(["uname", "-srmo"])
            lines.append(f"Kernel   : {uname}")
            _, host, _ = run_cmd(["hostname"])
            lines.append(f"Equipo   : {host}")
            _, up, _ = run_cmd(["uptime", "-p"])
            lines.append(f"Uptime   : {up}")
            try:
                with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
                    for ln in f:
                        if ln.startswith("model name"):
                            lines.append(f"CPU      : {ln.split(':', 1)[1].strip()}")
                            break
            except Exception:
                pass
            _, mem, _ = run_cmd(["free", "-h"])
            lines.append("\n--- Memoria ---\n" + mem)
            _, disk, _ = run_cmd(["df", "-h", "/"])
            lines.append("\n--- Disco (/) ---\n" + disk)
            lines.append("\n--- Servicios SysV ---")
            for svc in ("dbus", "networkmanager", "bluetooth", "sos-llm", "mykos"):
                script = f"/etc/rc.d/init.d/{svc}"
                if os.path.exists(script):
                    rc, out, err = run_cmd([script, "status"], timeout=4)
                    txt = (out or err or f"rc={rc}").splitlines()[0]
                    lines.append(f"  {svc:<16}: {txt}")
                else:
                    lines.append(f"  {svc:<16}: no instalado")
            GLib.idle_add(self.sys_buf.set_text, "\n".join(lines))

        self.run_bg(work)

    # ---------------- 2. RED ----------------
    def build_network_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Red y Wi-Fi (NetworkManager)")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-section")
        bar.pack_start(lbl, True, True, 0)

        self.btn_wifi_on = Gtk.Button(label="Wi-Fi ON")
        self.btn_wifi_on.connect("clicked", lambda *_: self.toggle_wifi("on"))
        bar.pack_end(self.btn_wifi_on, False, False, 0)

        self.btn_wifi_off = Gtk.Button(label="Wi-Fi OFF")
        self.btn_wifi_off.connect("clicked", lambda *_: self.toggle_wifi("off"))
        bar.pack_end(self.btn_wifi_off, False, False, 0)

        btn_ref = Gtk.Button(label="Escanear")
        btn_ref.get_style_context().add_class("primary")
        btn_ref.connect("clicked", lambda *_: self.refresh_network(rescan=True))
        bar.pack_end(btn_ref, False, False, 0)
        box.pack_start(bar, False, False, 0)

        sc_dev, self.net_dev_buf = self.make_textview()
        sc_dev.set_size_request(-1, 110)
        box.pack_start(sc_dev, False, False, 0)

        # Lista Wi-Fi
        self.wifi_store = Gtk.ListStore(str, str, str, str)
        self.wifi_view = Gtk.TreeView(model=self.wifi_store)
        for idx, title in enumerate(("Activa", "SSID", "Señal", "Seguridad")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_expand(idx == 1)
            self.wifi_view.append_column(col)
        sc_wifi = Gtk.ScrolledWindow()
        sc_wifi.set_shadow_type(Gtk.ShadowType.IN)
        sc_wifi.add(self.wifi_view)
        box.pack_start(sc_wifi, True, True, 0)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_conn = Gtk.Button(label="Conectar a red seleccionada")
        btn_conn.get_style_context().add_class("primary")
        btn_conn.connect("clicked", self.on_wifi_connect)
        actions.pack_end(btn_conn, False, False, 0)
        box.pack_start(actions, False, False, 0)
        return box

    def toggle_wifi(self, state):
        def work():
            self.set_status(f"Cambiando radio Wi-Fi a {state}...")
            rc, out, err = run_cmd(["nmcli", "radio", "wifi", state])
            self.set_status(out or err or f"Wi-Fi {state} (rc={rc})")
            self.refresh_network()
        self.run_bg(work)

    def refresh_network(self, rescan=False):
        def work():
            self.set_status("Consultando red...")
            rc, devs, err = run_cmd(["nmcli", "device", "status"])
            dev_txt = devs if rc == 0 else f"NetworkManager no disponible o detenido:\n{err}"
            GLib.idle_add(self.net_dev_buf.set_text, dev_txt)

            cmd = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list"]
            if rescan:
                cmd.extend(["--rescan", "yes"])
            rc2, wout, _ = run_cmd(cmd, timeout=15)
            rows = []
            if rc2 == 0 and wout:
                for line in wout.splitlines():
                    parts = line.split(":")
                    if len(parts) >= 4:
                        in_use, ssid, sig, sec = parts[0], parts[1] or "(oculta)", parts[2] + "%", ":".join(parts[3:]) or "Abierta"
                        rows.append((in_use, ssid, sig, sec))
            def update_list():
                self.wifi_store.clear()
                for r in rows:
                    self.wifi_store.append(list(r))
            GLib.idle_add(update_list)
            self.set_status("Red actualizada")
        self.run_bg(work)

    def on_wifi_connect(self, *_args):
        sel = self.wifi_view.get_selection()
        model, it = sel.get_selected()
        if not it:
            self.set_status("Selecciona primero una red Wi-Fi")
            return
        ssid = model[it][1]
        sec = model[it][3]
        password = ""
        if sec and sec != "Abierta" and sec != "--":
            dlg = Gtk.Dialog(title=f"Conectar a {ssid}", transient_for=self, flags=0)
            dlg.add_buttons(Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL, Gtk.STOCK_OK, Gtk.ResponseType.OK)
            area = dlg.get_content_area()
            area.set_border_width(12)
            area.add(Gtk.Label(label=f"Contraseña para {ssid}:"))
            entry = Gtk.Entry()
            entry.set_visibility(False)
            entry.set_activates_default(True)
            area.add(entry)
            dlg.set_default_response(Gtk.ResponseType.OK)
            dlg.show_all()
            resp = dlg.run()
            password = entry.get_text()
            dlg.destroy()
            if resp != Gtk.ResponseType.OK:
                return

        def work():
            self.set_status(f"Conectando a {ssid}...")
            cmd = ["nmcli", "dev", "wifi", "connect", ssid]
            if password:
                cmd.extend(["password", password])
            rc, out, err = run_cmd(cmd, timeout=25)
            self.set_status(out or err or f"Resultado conexión: {rc}")
            self.refresh_network()
        self.run_bg(work)

    # ---------------- 3. AUDIO ----------------
    def build_audio_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_border_width(12)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Audio (PipeWire / WirePlumber)")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-section")
        top.pack_start(lbl, True, True, 0)
        btn_ref = Gtk.Button(label="Actualizar")
        btn_ref.connect("clicked", lambda *_: self.refresh_audio())
        top.pack_end(btn_ref, False, False, 0)
        box.pack_start(top, False, False, 0)

        vol_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        vol_box.pack_start(Gtk.Label(label="Volumen:"), False, False, 0)
        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 2)
        self.vol_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.vol_scale.connect("value-changed", self.on_volume_changed)
        vol_box.pack_start(self.vol_scale, True, True, 0)

        self.btn_mute = Gtk.Button(label="Silenciar / Activar")
        self.btn_mute.connect("clicked", self.on_toggle_mute)
        vol_box.pack_end(self.btn_mute, False, False, 0)
        box.pack_start(vol_box, False, False, 0)

        sc, self.audio_buf = self.make_textview()
        box.pack_start(sc, True, True, 0)
        return box

    def _audio_backend(self):
        if shutil.which("wpctl"):
            return "wpctl"
        if shutil.which("pactl"):
            return "pactl"
        return None

    def refresh_audio(self):
        def work():
            be = self._audio_backend()
            vol = None
            info = "No se encontró wpctl ni pactl."
            if be == "wpctl":
                rc, out, err = run_cmd(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
                if rc == 0:
                    m = re.search(r"([0-9]+\.[0-9]+)", out)
                    if m:
                        vol = min(100, max(0, int(round(float(m.group(1)) * 100))))
                _, st, serr = run_cmd(["wpctl", "status"])
                info = f"Volumen actual: {out or err}\n\n{st or serr}"
            elif be == "pactl":
                rc, out, err = run_cmd(["pactl", "get-sink-volume", "@DEFAULT_SINK@"])
                if rc == 0:
                    m = re.search(r"(\d+)%", out)
                    if m:
                        vol = min(100, max(0, int(m.group(1))))
                _, sinks, serr = run_cmd(["pactl", "list", "short", "sinks"])
                info = f"Volumen actual: {out or err}\n\nSalidas:\n{sinks or serr}"

            def apply_ui():
                if vol is not None:
                    self._updating_vol = True
                    self.vol_scale.set_value(vol)
                    self._updating_vol = False
                self.audio_buf.set_text(info)
            GLib.idle_add(apply_ui)
        self.run_bg(work)

    def on_volume_changed(self, scale):
        if self._updating_vol:
            return
        pct = int(round(scale.get_value()))
        be = self._audio_backend()
        def work():
            if be == "wpctl":
                run_cmd(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{pct}%"])
            elif be == "pactl":
                run_cmd(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{pct}%"])
            self.set_status(f"Volumen ajustado a {pct}%")
        self.run_bg(work)

    def on_toggle_mute(self, *_args):
        be = self._audio_backend()
        def work():
            if be == "wpctl":
                run_cmd(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
            elif be == "pactl":
                run_cmd(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "toggle"])
            self.set_status("Estado de silencio alternado")
            self.refresh_audio()
        self.run_bg(work)

    # ---------------- 4. BLUETOOTH ----------------
    def build_bt_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)

        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Bluetooth (BlueZ)")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-section")
        bar.pack_start(lbl, True, True, 0)

        btn_on = Gtk.Button(label="Encender")
        btn_on.connect("clicked", lambda *_: self.bt_power("on"))
        bar.pack_end(btn_on, False, False, 0)

        btn_off = Gtk.Button(label="Apagar")
        btn_off.connect("clicked", lambda *_: self.bt_power("off"))
        bar.pack_end(btn_off, False, False, 0)

        btn_scan = Gtk.Button(label="Buscar (5s)")
        btn_scan.get_style_context().add_class("primary")
        btn_scan.connect("clicked", lambda *_: self.bt_scan())
        bar.pack_end(btn_scan, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.bt_store = Gtk.ListStore(str, str)
        self.bt_view = Gtk.TreeView(model=self.bt_store)
        for idx, title in enumerate(("MAC", "Dispositivo")):
            col = Gtk.TreeViewColumn(title, Gtk.CellRendererText(), text=idx)
            col.set_expand(idx == 1)
            self.bt_view.append_column(col)
        sc = Gtk.ScrolledWindow()
        sc.set_shadow_type(Gtk.ShadowType.IN)
        sc.add(self.bt_view)
        box.pack_start(sc, True, True, 0)

        act = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_ref = Gtk.Button(label="Actualizar lista")
        btn_ref.connect("clicked", lambda *_: self.refresh_bt())
        act.pack_start(btn_ref, False, False, 0)

        btn_disc = Gtk.Button(label="Desconectar")
        btn_disc.connect("clicked", lambda *_: self.bt_action("disconnect"))
        act.pack_end(btn_disc, False, False, 0)

        btn_conn = Gtk.Button(label="Conectar")
        btn_conn.get_style_context().add_class("primary")
        btn_conn.connect("clicked", lambda *_: self.bt_action("connect"))
        act.pack_end(btn_conn, False, False, 0)
        box.pack_start(act, False, False, 0)
        return box

    def bt_power(self, state):
        def work():
            self.set_status(f"Bluetooth power {state}...")
            rc, out, err = run_cmd(["bluetoothctl", "power", state])
            self.set_status(out or err or f"Bluetooth {state} (rc={rc})")
            self.refresh_bt()
        self.run_bg(work)

    def bt_scan(self):
        def work():
            self.set_status("Escaneando dispositivos Bluetooth (5s)...")
            run_cmd(["bluetoothctl", "--timeout", "5", "scan", "on"], timeout=8)
            self.refresh_bt()
            self.set_status("Escaneo Bluetooth completado")
        self.run_bg(work)

    def refresh_bt(self):
        def work():
            rc, out, _ = run_cmd(["bluetoothctl", "devices"])
            rows = []
            if rc == 0 and out:
                for ln in out.splitlines():
                    parts = ln.split(" ", 2)
                    if len(parts) == 3 and parts[0] == "Device":
                        rows.append((parts[1], parts[2]))
            def apply_ui():
                self.bt_store.clear()
                for r in rows:
                    self.bt_store.append(list(r))
            GLib.idle_add(apply_ui)
        self.run_bg(work)

    def bt_action(self, action):
        sel = self.bt_view.get_selection()
        model, it = sel.get_selected()
        if not it:
            self.set_status("Selecciona un dispositivo Bluetooth")
            return
        mac = model[it][0]
        def work():
            self.set_status(f"Bluetooth {action} {mac}...")
            rc, out, err = run_cmd(["bluetoothctl", action, mac], timeout=15)
            self.set_status(out or err or f"{action}: rc={rc}")
        self.run_bg(work)

    # ---------------- 5. PANTALLA ----------------
    def build_display_tab(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(12)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl = Gtk.Label(label="Pantalla y resolución (X11 / xrandr)")
        lbl.set_xalign(0)
        lbl.get_style_context().add_class("sos-section")
        top.pack_start(lbl, True, True, 0)
        btn_ref = Gtk.Button(label="Detectar")
        btn_ref.connect("clicked", lambda *_: self.refresh_display())
        top.pack_end(btn_ref, False, False, 0)
        box.pack_start(top, False, False, 0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.pack_start(Gtk.Label(label="Salida:"), False, False, 0)
        self.out_combo = Gtk.ComboBoxText()
        self.out_combo.connect("changed", self.on_output_changed)
        row.pack_start(self.out_combo, False, False, 0)

        row.pack_start(Gtk.Label(label="Resolución:"), False, False, 0)
        self.mode_combo = Gtk.ComboBoxText()
        row.pack_start(self.mode_combo, True, True, 0)

        btn_apply = Gtk.Button(label="Aplicar")
        btn_apply.get_style_context().add_class("primary")
        btn_apply.connect("clicked", self.on_apply_display)
        row.pack_end(btn_apply, False, False, 0)
        box.pack_start(row, False, False, 0)

        sc, self.disp_buf = self.make_textview()
        box.pack_start(sc, True, True, 0)
        return box

    def refresh_display(self):
        def work():
            rc, out, err = run_cmd(["xrandr", "--query"])
            modes_map = {}
            if rc == 0 and out:
                cur = None
                for ln in out.splitlines():
                    m_out = re.match(r"^(\S+)\s+connected", ln)
                    if m_out:
                        cur = m_out.group(1)
                        modes_map[cur] = []
                    elif cur and ln.startswith("   "):
                        m_mode = re.match(r"^\s+(\d+x\d+)", ln)
                        if m_mode and m_mode.group(1) not in modes_map[cur]:
                            modes_map[cur].append(m_mode.group(1))
                    elif not ln.startswith(" "):
                        cur = None
            def apply_ui():
                self._display_modes = modes_map
                self.out_combo.remove_all()
                for name in modes_map:
                    self.out_combo.append_text(name)
                if modes_map:
                    self.out_combo.set_active(0)
                self.disp_buf.set_text(out if rc == 0 else f"xrandr no disponible (requiere sesión X11):\n{err}")
            GLib.idle_add(apply_ui)
        self.run_bg(work)

    def on_output_changed(self, _combo):
        self.mode_combo.remove_all()
        out_name = self.out_combo.get_active_text()
        if not out_name:
            return
        for m in self._display_modes.get(out_name, []):
            self.mode_combo.append_text(m)
        if self._display_modes.get(out_name):
            self.mode_combo.set_active(0)

    def on_apply_display(self, *_args):
        out_name = self.out_combo.get_active_text()
        mode = self.mode_combo.get_active_text()
        if not out_name or not mode:
            return
        def work():
            rc, out, err = run_cmd(["xrandr", "--output", out_name, "--mode", mode])
            self.set_status(f"Pantalla {out_name} -> {mode}" if rc == 0 else (err or out))
            self.refresh_display()
        self.run_bg(work)


def main():
    win = ControlCenter()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
