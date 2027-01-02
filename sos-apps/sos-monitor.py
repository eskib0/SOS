#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MyKOS SOS — Monitor del Sistema y Servicios SysVinit (sos-monitor)
100% Python 3 + GTK3 + Cairo leyendo /proc y /sys directamente (cero dependencias externas).
Incluye:
- Gráficas en tiempo real de CPU, Memoria RAM y Tráfico de Red + Temperatura y Disco.
- Gestor de procesos con búsqueda, ordenación y finalización (SIGTERM / SIGKILL).
- Gestor visual de servicios SysVinit (/etc/rc.d/init.d) para iniciar, detener o reiniciar demonios.
"""

import collections
import os
import pwd
import shutil
import signal
import subprocess
import time
from pathlib import Path

os.environ["PATH"] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:" + os.environ.get("PATH", "")

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango


CSS = b"""
window { background-color: #0e141c; color: #e6edf3; }
.sos-hdr {
    background: linear-gradient(135deg, rgba(21, 166, 240, 0.22), rgba(15, 23, 42, 0.94));
    border-bottom: 1px solid rgba(255, 255, 255, 0.09);
    padding: 12px 18px;
}
.sos-title { font-size: 16px; font-weight: 800; color: #ffffff; }
.sos-sub { font-size: 11.5px; color: #94a3b8; }
.sos-card {
    background-color: #151f2c;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
    padding: 12px 14px;
}
.sos-kpi-title { font-size: 11px; font-weight: 700; color: #94a3b8; }
.sos-kpi-val { font-size: 20px; font-weight: 800; color: #ffffff; }
.sos-kpi-sub { font-size: 11px; color: #64748b; }
entry {
    background-color: #0e151f;
    color: #ffffff;
    border: 1px solid rgba(255, 255, 255, 0.15);
    border-radius: 8px;
    padding: 6px 10px;
}
button {
    background-color: #1c2838;
    background-image: none;
    color: #e6edf3;
    border: 1px solid rgba(255, 255, 255, 0.12);
    border-radius: 8px;
    padding: 6px 12px;
    font-weight: 600;
}
button:hover { background-color: #253549; }
button.sos-primary { background-color: #15a6f0; color: #ffffff; border: none; font-weight: 700; }
button.sos-danger { background-color: #dc2626; color: #ffffff; border: none; font-weight: 700; }
notebook header { background-color: #121a24; border-bottom: 1px solid rgba(255,255,255,0.08); }
notebook tab { padding: 7px 16px; color: #94a3b8; font-weight: 700; }
notebook tab:checked { color: #38bdf8; border-bottom: 2px solid #15a6f0; }
treeview.view { background-color: #101722; color: #e2e8f0; font-size: 12px; }
treeview.view:selected { background-color: #15a6f0; color: #ffffff; }
treeview.view header button {
    background-color: #16202e;
    color: #94a3b8;
    font-weight: 700;
    border-bottom: 1px solid rgba(255,255,255,0.08);
}
"""

CORE_DAEMONS_SKIP = {
    "rc", "functions", "template", "halt", "reboot", "sendsignals",
    "mountvirtfs", "mountfs", "checkfs", "cleanfs", "udev", "udev_retry",
    "localnet", "modules", "sysctl", "console", "setclock", "swap",
}


def read_cpu_times():
    """Devuelve dict {cpu_name: (total, idle)} desde /proc/stat."""
    res = {}
    try:
        for ln in Path("/proc/stat").read_text(encoding="utf-8").splitlines():
            if ln.startswith("cpu"):
                parts = ln.split()
                name = parts[0]
                vals = [int(x) for x in parts[1:9]]
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                res[name] = (sum(vals), idle)
    except OSError:
        pass
    return res


def read_mem_info():
    info = {}
    try:
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if ":" in ln:
                k, v = ln.split(":", 1)
                info[k.strip()] = int(v.strip().split()[0])
    except OSError:
        pass
    tot = max(1, info.get("MemTotal", 1))
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    used = max(0, tot - avail)
    sw_tot = info.get("SwapTotal", 0)
    sw_free = info.get("SwapFree", 0)
    return used / 1024.0, tot / 1024.0, (sw_tot - sw_free) / 1024.0, sw_tot / 1024.0


def read_net_bytes():
    rx, tx = 0, 0
    try:
        for ln in Path("/proc/net/dev").read_text(encoding="utf-8").splitlines()[2:]:
            if ":" not in ln:
                continue
            iface, data = ln.split(":", 1)
            if iface.strip() == "lo":
                continue
            cols = data.split()
            if len(cols) >= 10:
                rx += int(cols[0])
                tx += int(cols[8])
    except OSError:
        pass
    return rx, tx


PSEUDO_FS_SKIP = {
    "proc", "sysfs", "devtmpfs", "devpts", "tmpfs", "cgroup", "cgroup2",
    "securityfs", "pstore", "efivarfs", "mqueue", "hugetlbfs", "debugfs",
    "tracefs", "configfs", "fusectl", "autofs", "binfmt_misc", "rpc_pipefs",
}


def read_mounted_filesystems(mounts_file: Path = Path("/proc/mounts")) -> list[dict]:
    """Enumera particiones y sistemas de archivos reales montados con su espacio usado/libre."""
    rows = []
    seen_devs = set()
    if not mounts_file.is_file():
        return rows
    try:
        lines = mounts_file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return rows

    for ln in lines:
        parts = ln.split()
        if len(parts) < 3:
            continue
        dev, mp_raw, fstype = parts[0], parts[1], parts[2]
        mp = mp_raw.replace("\\040", " ")
        if fstype in PSEUDO_FS_SKIP and mp != "/":
            continue
        if not (dev.startswith("/dev/") or mp == "/" or fstype == "overlay"):
            continue
        dedup_key = (dev, fstype) if dev.startswith("/dev/") else (mp, fstype)
        if dedup_key in seen_devs:
            continue
        try:
            du = shutil.disk_usage(mp)
        except OSError:
            continue
        if du.total <= 0:
            continue
        seen_devs.add(dedup_key)
        pct = min(100.0, max(0.0, (du.used / du.total) * 100.0))
        rows.append({
            "device": dev,
            "mountpoint": mp,
            "fstype": fstype,
            "used_gib": du.used / (1024 ** 3),
            "free_gib": du.free / (1024 ** 3),
            "total_gib": du.total / (1024 ** 3),
            "percent": pct,
        })
    return rows


def read_gpu_summary(drm_root: Path = Path("/sys/class/drm")) -> str:
    """Detecta driver/temperatura GPU en /sys/class/drm sin dependencias externas."""
    if not drm_root.is_dir():
        return ""
    for card in sorted(drm_root.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev_dir = card / "device"
        if not dev_dir.is_dir():
            continue
        driver = ""
        drv_link = dev_dir / "driver"
        if drv_link.is_symlink():
            try:
                driver = Path(os.readlink(drv_link)).name
            except OSError:
                pass
        gpu_temp = None
        for tf in sorted(dev_dir.glob("hwmon/hwmon*/temp1_input")):
            try:
                val = int(tf.read_text().strip())
                if 1000 < val < 130000:
                    gpu_temp = val / 1000.0
                    break
            except Exception:
                pass
        if driver or gpu_temp is not None:
            parts = [f"GPU {driver}" if driver else "GPU"]
            if gpu_temp is not None:
                parts.append(f"{gpu_temp:.0f} °C")
            return " ".join(parts)
    return ""


def read_temperature():
    best = None
    for tz in sorted(Path("/sys/class/thermal").glob("thermal_zone*/temp")):
        try:
            val = int(tz.read_text().strip()) / 1000.0
            if 10.0 < val < 125.0:
                best = max(best, val) if best is not None else val
        except Exception:
            pass
    if best is None:
        for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*/temp*_input")):
            try:
                val = int(hw.read_text().strip()) / 1000.0
                if 10.0 < val < 125.0:
                    best = max(best, val) if best is not None else val
            except Exception:
                pass
    return best


class SparkGraph(Gtk.DrawingArea):
    def __init__(self, color_rgb=(0.082, 0.651, 0.941), color2_rgb=None, max_points=60):
        super().__init__()
        self.set_size_request(-1, 115)
        self.color = color_rgb
        self.color2 = color2_rgb
        self.series1 = collections.deque([0.0] * max_points, maxlen=max_points)
        self.series2 = collections.deque([0.0] * max_points, maxlen=max_points) if color2_rgb else None
        self.dynamic_scale = False
        self.connect("draw", self._on_draw)

    def push(self, v1: float, v2: float = 0.0):
        self.series1.append(max(0.0, float(v1)))
        if self.series2 is not None:
            self.series2.append(max(0.0, float(v2)))
        self.queue_draw()

    def _on_draw(self, widget, cr):
        w = widget.get_allocated_width()
        h = widget.get_allocated_height()
        if w <= 4 or h <= 4:
            return False

        # Fondo oscuro redondeado
        cr.set_source_rgb(0.055, 0.082, 0.122)
        cr.rectangle(0, 0, w, h)
        cr.fill()

        # Rejilla sutil
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.06)
        cr.set_line_width(1.0)
        for frac in (0.25, 0.50, 0.75):
            y = h * frac
            cr.move_to(0, y)
            cr.line_to(w, y)
        cr.stroke()

        top_val = 100.0
        if self.dynamic_scale:
            m1 = max(self.series1) if self.series1 else 1.0
            m2 = max(self.series2) if self.series2 else 0.0
            top_val = max(10.0, m1 * 1.2, m2 * 1.2)

        self._draw_curve(cr, self.series1, self.color, w, h, top_val)
        if self.series2 is not None and self.color2 is not None:
            self._draw_curve(cr, self.series2, self.color2, w, h, top_val)
        return False

    def _draw_curve(self, cr, data, rgb, w, h, top_val):
        n = len(data)
        if n < 2:
            return
        step = w / float(n - 1)
        pts = []
        for idx, val in enumerate(data):
            x = idx * step
            norm = min(1.0, max(0.0, val / top_val))
            y = h - 4 - norm * (h - 10)
            pts.append((x, y))

        # Área rellena translúcida
        cr.move_to(pts[0][0], h)
        for x, y in pts:
            cr.line_to(x, y)
        cr.line_to(pts[-1][0], h)
        cr.close_path()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.18)
        cr.fill()

        # Línea principal
        cr.set_line_width(2.0)
        cr.set_source_rgb(*rgb)
        cr.move_to(*pts[0])
        for x, y in pts[1:]:
            cr.line_to(x, y)
        cr.stroke()


class SosMonitorWindow(Gtk.Window):
    def __init__(self):
        super().__init__(title="Monitor del Sistema — MyKOS SOS")
        screen = Gdk.Screen.get_default()
        sw = screen.get_width() if screen else 1024
        sh = screen.get_height() if screen else 768
        self.set_default_size(min(940, max(680, sw - 30)), min(640, max(480, sh - 60)))
        self.set_position(Gtk.WindowPosition.CENTER)
        for ico in ("/usr/share/pixmaps/sos-monitor.png", "/usr/share/pixmaps/mykos-sos.png"):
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

        self._prev_cpu = read_cpu_times()
        self._prev_net = read_net_bytes()
        self._prev_net_ts = time.monotonic()
        self._prev_proc_ticks = {}
        self._uid_cache = {}
        self._clk_tck = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
        self._page_size = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
        self._tick_count = 0

        self._build_ui()
        self._sample_resources()
        self._refresh_processes()
        self._refresh_services()
        GLib.timeout_add(1500, self._on_timer)

    def _uid_name(self, uid: int) -> str:
        if uid not in self._uid_cache:
            try:
                self._uid_cache[uid] = pwd.getpwuid(uid).pw_name
            except KeyError:
                self._uid_cache[uid] = str(uid)
        return self._uid_cache[uid]

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.add(root)

        hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hdr.get_style_context().add_class("sos-hdr")
        tbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t = Gtk.Label(label="Monitor del Sistema MyKOS SOS")
        t.set_xalign(0)
        t.get_style_context().add_class("sos-title")
        self.hdr_sub = Gtk.Label(label="Telemetría en tiempo real (/proc), procesos activos y servicios SysVinit")
        self.hdr_sub.set_xalign(0)
        self.hdr_sub.get_style_context().add_class("sos-sub")
        tbox.pack_start(t, False, False, 0)
        tbox.pack_start(self.hdr_sub, False, False, 0)
        hdr.pack_start(tbox, True, True, 0)
        root.pack_start(hdr, False, False, 0)

        self.nb = Gtk.Notebook()
        root.pack_start(self.nb, True, True, 0)

        # Pestaña 1: Recursos
        res_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        res_box.set_border_width(14)

        kpi_grid = Gtk.Grid()
        kpi_grid.set_column_spacing(12)
        kpi_grid.set_column_homogeneous(True)
        self.lbl_cpu_val, self.lbl_cpu_sub, c1 = self._make_kpi_card("PROCESADOR (CPU)")
        self.lbl_ram_val, self.lbl_ram_sub, c2 = self._make_kpi_card("MEMORIA RAM")
        self.lbl_disk_val, self.lbl_disk_sub, c3 = self._make_kpi_card("DISCO RAÍZ (/)")
        self.lbl_net_val, self.lbl_net_sub, c4 = self._make_kpi_card("RED / TEMPERATURA")
        for idx, card in enumerate((c1, c2, c3, c4)):
            kpi_grid.attach(card, idx, 0, 1, 1)
        res_box.pack_start(kpi_grid, False, False, 0)

        # Gráficas Cairo
        g_cpu_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        g_cpu_card.get_style_context().add_class("sos-card")
        l_g1 = Gtk.Label(label="Historial de Uso de CPU (60 muestras)")
        l_g1.set_xalign(0)
        l_g1.get_style_context().add_class("sos-kpi-title")
        self.graph_cpu = SparkGraph((0.082, 0.651, 0.941))
        g_cpu_card.pack_start(l_g1, False, False, 0)
        g_cpu_card.pack_start(self.graph_cpu, True, True, 0)
        res_box.pack_start(g_cpu_card, True, True, 0)

        bottom_graphs = Gtk.Grid()
        bottom_graphs.set_column_spacing(12)
        bottom_graphs.set_column_homogeneous(True)

        g_ram_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        g_ram_card.get_style_context().add_class("sos-card")
        l_g2 = Gtk.Label(label="Historial de Memoria RAM (%)")
        l_g2.set_xalign(0)
        l_g2.get_style_context().add_class("sos-kpi-title")
        self.graph_ram = SparkGraph((0.133, 0.773, 0.369))
        g_ram_card.pack_start(l_g2, False, False, 0)
        g_ram_card.pack_start(self.graph_ram, True, True, 0)

        g_net_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        g_net_card.get_style_context().add_class("sos-card")
        l_g3 = Gtk.Label(label="Tráfico de Red — Bajada (azul) / Subida (ámbar) en KB/s")
        l_g3.set_xalign(0)
        l_g3.get_style_context().add_class("sos-kpi-title")
        self.graph_net = SparkGraph((0.220, 0.741, 0.973), (0.961, 0.620, 0.043))
        self.graph_net.dynamic_scale = True
        g_net_card.pack_start(l_g3, False, False, 0)
        g_net_card.pack_start(self.graph_net, True, True, 0)

        bottom_graphs.attach(g_ram_card, 0, 0, 1, 1)
        bottom_graphs.attach(g_net_card, 1, 0, 1, 1)
        res_box.pack_start(bottom_graphs, True, True, 0)

        self.nb.append_page(res_box, Gtk.Label(label="Recursos en Vivo"))

        # Pestaña 2: Procesos
        proc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        proc_box.set_border_width(14)

        ptool = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.proc_search = Gtk.Entry()
        self.proc_search.set_placeholder_text("Filtrar proceso por nombre, usuario o PID...")
        self.proc_search.connect("changed", lambda *_: self._refresh_processes())
        ptool.pack_start(self.proc_search, True, True, 0)

        btn_pref = Gtk.Button(label="Actualizar")
        btn_pref.connect("clicked", lambda *_: self._refresh_processes())
        ptool.pack_start(btn_pref, False, False, 0)

        btn_term = Gtk.Button(label="Finalizar (SIGTERM)")
        btn_term.connect("clicked", lambda *_: self._kill_selected_process(signal.SIGTERM))
        ptool.pack_start(btn_term, False, False, 0)

        btn_kill = Gtk.Button(label="Forzar cierre (SIGKILL)")
        btn_kill.get_style_context().add_class("sos-danger")
        btn_kill.connect("clicked", lambda *_: self._kill_selected_process(signal.SIGKILL))
        ptool.pack_start(btn_kill, False, False, 0)
        proc_box.pack_start(ptool, False, False, 0)

        # PID, Nombre, Usuario, CPU %, RAM MiB, Comando
        self.proc_store = Gtk.ListStore(int, str, str, float, float, str, str)
        self.proc_store.set_sort_column_id(3, Gtk.SortType.DESCENDING)
        self.proc_tv = Gtk.TreeView(model=self.proc_store)
        self.proc_tv.set_headers_clickable(True)

        cols = [
            ("PID", 0, 70),
            ("Proceso", 1, 160),
            ("Usuario", 2, 95),
            ("CPU %", 5, 80),
            ("RAM (MiB)", 6, 95),
            ("Línea de comandos", 4, 340),
        ]
        sort_map = {0: 0, 1: 1, 2: 2, 5: 3, 6: 4}
        for title, col_idx, width in cols:
            r = Gtk.CellRendererText()
            if title == "Línea de comandos":
                r.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, r, text=col_idx if title != "Línea de comandos" else 4)
            c.set_resizable(True)
            c.set_min_width(width)
            if col_idx in sort_map:
                c.set_sort_column_id(sort_map[col_idx])
            self.proc_tv.append_column(c)

        # Corregir mapeo exacto de columnas del ListStore:
        # 0: pid(int), 1: name(str), 2: user(str), 3: cpu_num(float), 4: mem_num(float), 5: cpu_str, 6: mem_str, 7: cmdline
        self.proc_tv.remove_column(self.proc_tv.get_columns()[-1])
        self.proc_store = Gtk.ListStore(int, str, str, float, float, str, str, str)
        self.proc_store.set_sort_column_id(3, Gtk.SortType.DESCENDING)
        self.proc_tv.set_model(self.proc_store)
        for c in list(self.proc_tv.get_columns()):
            self.proc_tv.remove_column(c)
        for title, txt_idx, sort_idx, width in [
            ("PID", 0, 0, 70),
            ("Proceso", 1, 1, 165),
            ("Usuario", 2, 2, 95),
            ("CPU %", 5, 3, 80),
            ("RAM (MiB)", 6, 4, 95),
            ("Comando", 7, 7, 320),
        ]:
            r = Gtk.CellRendererText()
            if title == "Comando":
                r.set_property("ellipsize", Pango.EllipsizeMode.END)
            c = Gtk.TreeViewColumn(title, r, text=txt_idx)
            c.set_resizable(True)
            c.set_min_width(width)
            c.set_sort_column_id(sort_idx)
            self.proc_tv.append_column(c)

        psc = Gtk.ScrolledWindow()
        psc.add(self.proc_tv)
        proc_box.pack_start(psc, True, True, 0)
        self.proc_status = Gtk.Label(label="")
        self.proc_status.set_xalign(0)
        self.proc_status.get_style_context().add_class("sos-sub")
        proc_box.pack_start(self.proc_status, False, False, 0)
        self.nb.append_page(proc_box, Gtk.Label(label="Procesos"))

        # Pestaña 3: Servicios SysVinit
        svc_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        svc_box.set_border_width(14)

        stool = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        slbl = Gtk.Label(label="Demonios del sistema en /etc/rc.d/init.d (SysVinit nativo, cero systemd)")
        slbl.set_xalign(0)
        stool.pack_start(slbl, True, True, 0)

        for lbl_txt, act, cls in [
            ("Actualizar", "refresh", None),
            ("Iniciar", "start", "sos-primary"),
            ("Reiniciar", "restart", None),
            ("Detener", "stop", "sos-danger"),
        ]:
            b = Gtk.Button(label=lbl_txt)
            if cls:
                b.get_style_context().add_class(cls)
            if act == "refresh":
                b.connect("clicked", lambda *_: self._refresh_services())
            else:
                b.connect("clicked", self._on_service_action, act)
            stool.pack_start(b, False, False, 0)
        svc_box.pack_start(stool, False, False, 0)

        self.svc_store = Gtk.ListStore(str, str, str)
        self.svc_tv = Gtk.TreeView(model=self.svc_store)
        for title, idx, w in [("Servicio", 0, 180), ("Estado", 1, 140), ("Ruta Init", 2, 360)]:
            r = Gtk.CellRendererText()
            c = Gtk.TreeViewColumn(title, r, text=idx)
            c.set_min_width(w)
            self.svc_tv.append_column(c)
        ssc = Gtk.ScrolledWindow()
        ssc.add(self.svc_tv)
        svc_box.pack_start(ssc, True, True, 0)

        self.svc_status = Gtk.Label(label="Selecciona un servicio para gestionarlo.")
        self.svc_status.set_xalign(0)
        self.svc_status.get_style_context().add_class("sos-sub")
        svc_box.pack_start(self.svc_status, False, False, 0)
        self.nb.append_page(svc_box, Gtk.Label(label="Servicios SysVinit"))

        # Pestaña 4: Discos y Particiones
        disk_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        disk_box.set_border_width(14)

        dtool = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        dlbl = Gtk.Label(label="Particiones montadas, sistemas de archivos y memorias USB activas")
        dlbl.set_xalign(0)
        dtool.pack_start(dlbl, True, True, 0)

        btn_dref = Gtk.Button(label="Actualizar")
        btn_dref.connect("clicked", lambda *_: self._refresh_disks())
        dtool.pack_start(btn_dref, False, False, 0)

        btn_bkp = Gtk.Button(label="Copias de Seguridad (sos-backup)")
        btn_bkp.get_style_context().add_class("sos-primary")
        btn_bkp.connect("clicked", self._on_open_backup)
        dtool.pack_start(btn_bkp, False, False, 0)
        disk_box.pack_start(dtool, False, False, 0)

        self.disk_store = Gtk.ListStore(str, str, str, str, str, str, int, str)
        self.disk_tv = Gtk.TreeView(model=self.disk_store)
        for title, idx, w in [
            ("Dispositivo", 0, 145),
            ("Punto de montaje", 1, 180),
            ("Tipo FS", 2, 80),
            ("Usado", 3, 95),
            ("Libre", 4, 95),
            ("Total", 5, 95),
        ]:
            r = Gtk.CellRendererText()
            c = Gtk.TreeViewColumn(title, r, text=idx)
            c.set_min_width(w)
            c.set_resizable(True)
            self.disk_tv.append_column(c)
        rp = Gtk.CellRendererProgress()
        cp = Gtk.TreeViewColumn("Uso %", rp, value=6, text=7)
        cp.set_min_width(120)
        self.disk_tv.append_column(cp)

        dsc = Gtk.ScrolledWindow()
        dsc.add(self.disk_tv)
        disk_box.pack_start(dsc, True, True, 0)
        self.nb.append_page(disk_box, Gtk.Label(label="Discos"))
        self._refresh_disks()

    def _make_kpi_card(self, title: str):
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        card.get_style_context().add_class("sos-card")
        lt = Gtk.Label(label=title)
        lt.set_xalign(0)
        lt.get_style_context().add_class("sos-kpi-title")
        lv = Gtk.Label(label="—")
        lv.set_xalign(0)
        lv.get_style_context().add_class("sos-kpi-val")
        ls = Gtk.Label(label="")
        ls.set_xalign(0)
        ls.get_style_context().add_class("sos-kpi-sub")
        card.pack_start(lt, False, False, 0)
        card.pack_start(lv, False, False, 0)
        card.pack_start(ls, False, False, 0)
        return lv, ls, card

    def _on_timer(self):
        self._tick_count += 1
        self._sample_resources()
        if self.nb.get_current_page() == 1 and (self._tick_count % 2 == 0):
            self._refresh_processes()
        elif self.nb.get_current_page() == 3 and (self._tick_count % 3 == 0):
            self._refresh_disks()
        return True

    def _sample_resources(self):
        # CPU
        cur_cpu = read_cpu_times()
        p_tot, p_idle = self._prev_cpu.get("cpu", (0, 0))
        c_tot, c_idle = cur_cpu.get("cpu", (0, 0))
        dt = max(1, c_tot - p_tot)
        cpu_pct = max(0.0, min(100.0, ((dt - (c_idle - p_idle)) / dt) * 100.0))
        self._prev_cpu = cur_cpu

        cores = max(1, len([k for k in cur_cpu if k != "cpu"]))
        load1, load5, _ = os.getloadavg()
        self.lbl_cpu_val.set_text(f"{cpu_pct:.1f} %")
        self.lbl_cpu_sub.set_text(f"{cores} hilos · Carga {load1:.2f} / {load5:.2f}")
        self.graph_cpu.push(cpu_pct)

        # RAM
        used_m, tot_m, sw_u, sw_t = read_mem_info()
        ram_pct = (used_m / tot_m) * 100.0
        self.lbl_ram_val.set_text(f"{used_m / 1024:.2f} / {tot_m / 1024:.1f} GiB")
        self.lbl_ram_sub.set_text(f"{ram_pct:.1f} % en uso · Swap {sw_u:.0f}/{sw_t:.0f} MiB")
        self.graph_ram.push(ram_pct)

        # Disco
        try:
            du = shutil.disk_usage("/")
            d_pct = (du.used / max(1, du.total)) * 100.0
            self.lbl_disk_val.set_text(f"{du.used / (1024**3):.1f} / {du.total / (1024**3):.1f} GiB")
            self.lbl_disk_sub.set_text(f"{du.free / (1024**3):.1f} GiB libres ({d_pct:.0f} %)")
        except OSError:
            pass

        # Red y temperatura
        now = time.monotonic()
        rx, tx = read_net_bytes()
        elapsed = max(0.2, now - self._prev_net_ts)
        rx_kbs = max(0.0, (rx - self._prev_net[0]) / 1024.0 / elapsed)
        tx_kbs = max(0.0, (tx - self._prev_net[1]) / 1024.0 / elapsed)
        self._prev_net = (rx, tx)
        self._prev_net_ts = now
        self.graph_net.push(rx_kbs, tx_kbs)

        temp = read_temperature()
        gpu_txt = read_gpu_summary()
        sub_parts = []
        if temp is not None:
            sub_parts.append(f"CPU {temp:.0f} °C")
        if gpu_txt:
            sub_parts.append(gpu_txt)
        t_str = " · ".join(sub_parts) if sub_parts else "Sensores OK"
        self.lbl_net_val.set_text(f"↓ {rx_kbs:.0f} · ↑ {tx_kbs:.0f} KB/s")
        self.lbl_net_sub.set_text(t_str)

        try:
            up_sec = int(float(Path("/proc/uptime").read_text().split()[0]))
            h, rem = divmod(up_sec, 3600)
            m, _ = divmod(rem, 60)
            self.hdr_sub.set_text(f"Tiempo activo: {h}h {m}m · Kernel {os.uname().release} · {os.uname().machine}")
        except Exception:
            pass

    def _refresh_processes(self):
        # Preservar PID seleccionado
        sel_pid = None
        model, it = self.proc_tv.get_selection().get_selected()
        if model and it:
            sel_pid = model[it][0]

        filt = self.proc_search.get_text().strip().lower()
        now = time.monotonic()
        new_ticks = {}
        rows = []

        for pdir in Path("/proc").iterdir():
            if not pdir.name.isdigit():
                continue
            pid = int(pdir.name)
            try:
                st_raw = (pdir / "stat").read_text(encoding="utf-8", errors="replace")
                rparen = st_raw.rfind(")")
                lparen = st_raw.find("(")
                name = st_raw[lparen + 1:rparen]
                fields = st_raw[rparen + 2:].split()
                utime = int(fields[11])
                stime = int(fields[12])
                rss_pages = int(fields[21])
                total_ticks = utime + stime
                new_ticks[pid] = (total_ticks, now)

                cpu_pct = 0.0
                if pid in self._prev_proc_ticks:
                    prev_t, prev_ts = self._prev_proc_ticks[pid]
                    dt_wall = max(0.2, now - prev_ts)
                    cpu_pct = max(0.0, ((total_ticks - prev_t) / float(self._clk_tck)) / dt_wall * 100.0)

                mem_mib = (rss_pages * self._page_size) / (1024.0 * 1024.0)
                uid = (pdir / "stat").stat().st_uid
                uname = self._uid_name(uid)
                cmd_raw = (pdir / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
                if not cmd_raw:
                    cmd_raw = f"[{name}]"

                if filt and filt not in name.lower() and filt not in uname.lower() and filt not in str(pid) and filt not in cmd_raw.lower():
                    continue
                rows.append((pid, name, uname, cpu_pct, mem_mib, f"{cpu_pct:.1f}", f"{mem_mib:.1f}", cmd_raw[:220]))
            except Exception:
                continue

        self._prev_proc_ticks = new_ticks
        self.proc_store.clear()
        restore_iter = None
        for r in rows:
            it_new = self.proc_store.append(list(r))
            if sel_pid is not None and r[0] == sel_pid:
                restore_iter = it_new
        if restore_iter:
            self.proc_tv.get_selection().select_iter(restore_iter)
        self.proc_status.set_text(f"{len(rows)} procesos mostrados")

    def _kill_selected_process(self, sig):
        model, it = self.proc_tv.get_selection().get_selected()
        if not model or not it:
            self.proc_status.set_text("Selecciona primero un proceso en la tabla.")
            return
        pid, name = model[it][0], model[it][1]
        if pid in (1, os.getpid()):
            self.proc_status.set_text("Operación bloqueada sobre proceso crítico.")
            return
        try:
            os.kill(pid, sig)
            self.proc_status.set_text(f"Señal enviada a {name} (PID {pid}).")
        except PermissionError:
            subprocess.run(["sudo", "-n", "/bin/kill", f"-{int(sig)}", str(pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.proc_status.set_text(f"Señal enviada como administrador a {name} (PID {pid}).")
        except Exception as exc:
            self.proc_status.set_text(f"Error al terminar PID {pid}: {exc}")
        GLib.timeout_add(400, lambda: (self._refresh_processes(), False)[1])

    def _refresh_disks(self):
        if not hasattr(self, "disk_store"):
            return
        self.disk_store.clear()
        for row in read_mounted_filesystems():
            pct_i = int(round(row["percent"]))
            self.disk_store.append([
                row["device"],
                row["mountpoint"],
                row["fstype"],
                f"{row['used_gib']:.1f} GiB",
                f"{row['free_gib']:.1f} GiB",
                f"{row['total_gib']:.1f} GiB",
                pct_i,
                f"{pct_i} %",
            ])

    def _on_open_backup(self, _btn):
        for b in ("/usr/local/bin/sos-backup", str(Path(__file__).resolve().parent / "sos-backup.py")):
            if Path(b).exists():
                subprocess.Popen([b], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return

    def _refresh_services(self):
        self.svc_store.clear()
        init_dir = Path("/etc/rc.d/init.d")
        if not init_dir.is_dir():
            init_dir = Path("/etc/init.d")
        if not init_dir.is_dir():
            return

        for script in sorted(init_dir.iterdir()):
            if not script.is_file() or script.name in CORE_DAEMONS_SKIP or script.name.startswith("."):
                continue
            state = "Detenido"
            try:
                p = subprocess.run([str(script), "status"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=3)
                out_l = (p.stdout or "").lower()
                if p.returncode == 0 or "activo" in out_l or "running" in out_l or "en marcha" in out_l:
                    state = "Activo"
            except Exception:
                state = "Desconocido"
            self.svc_store.append([script.name, state, str(script)])

    def _on_service_action(self, _btn, action: str):
        model, it = self.svc_tv.get_selection().get_selected()
        if not model or not it:
            self.svc_status.set_text("Selecciona un servicio de la lista.")
            return
        name, _, path = model[it][0], model[it][1], model[it][2]
        cmd = [path, action] if os.geteuid() == 0 else ["sudo", "-n", path, action]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
        if p.returncode != 0 and os.geteuid() != 0:
            pw = self._ask_sudo_password(f"Autoriza '{action}' sobre el servicio {name}:")
            if not pw:
                return
            p = subprocess.run(["sudo", "-S", path, action], input=pw + "\n", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15)
        msg = (p.stdout or "").strip().splitlines()[-1] if (p.stdout or "").strip() else f"{name}: {action} completado"
        self.svc_status.set_text(msg)
        self._refresh_services()

    def _ask_sudo_password(self, prompt_txt: str) -> str | None:
        dlg = Gtk.Dialog(title="Autenticación sudo", transient_for=self, flags=Gtk.DialogFlags.MODAL)
        dlg.add_buttons("Cancelar", Gtk.ResponseType.CANCEL, "Autorizar", Gtk.ResponseType.OK)
        dlg.set_default_response(Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(8)
        box.set_border_width(14)
        lbl = Gtk.Label(label=prompt_txt)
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
        return pw if (resp == Gtk.ResponseType.OK and pw) else None


def main():
    win = SosMonitorWindow()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
