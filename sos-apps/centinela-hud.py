#!/usr/bin/env python3
import os
import subprocess
import threading
import urllib.request
from pathlib import Path
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib, Pango


def probe_llm_engine_status(
    models_dir: Path = Path("/opt/sos/models"),
    key_file: Path = Path("/run/sos-llm.key"),
) -> dict:
    """Inspecciona estado real del motor local llama-server (:8080), modelo GGUF instalado y RAM RSS."""
    model_name = "No instalado"
    model_mb = 0.0
    if models_dir.is_dir():
        ggufs = sorted(models_dir.glob("*.gguf"))
        if ggufs:
            model_name = ggufs[0].name
            try:
                model_mb = ggufs[0].stat().st_size / (1024 * 1024)
            except OSError:
                pass

    rss_mb = 0.0
    pid_found = None
    proc_root = Path("/proc")
    if proc_root.is_dir():
        for pdir in proc_root.iterdir():
            if not pdir.name.isdigit():
                continue
            try:
                comm = (pdir / "comm").read_text(encoding="utf-8", errors="replace").strip()
                if comm == "llama-server":
                    pid_found = int(pdir.name)
                    for ln in (pdir / "status").read_text(encoding="utf-8", errors="replace").splitlines():
                        if ln.startswith("VmRSS:"):
                            rss_mb = int(ln.split()[1]) / 1024.0
                            break
                    break
            except OSError:
                continue

    online = False
    hdrs = {}
    if key_file.is_file():
        try:
            tok = key_file.read_text(encoding="utf-8").strip()
            if tok:
                hdrs["Authorization"] = f"Bearer {tok}"
        except OSError:
            pass
    try:
        req = urllib.request.Request("http://127.0.0.1:8080/health", headers=hdrs)
        with urllib.request.urlopen(req, timeout=1.2) as resp:
            online = resp.status == 200
    except Exception:
        online = False

    return {
        "online": online,
        "pid": pid_found,
        "rss_mb": rss_mb,
        "model_name": model_name,
        "model_mb": model_mb,
    }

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
entry, combobox button {
    background-color: #18202a;
    color: #e6edf3;
    border: 1px solid #2c3b4d;
    border-radius: 6px;
    padding: 6px 10px;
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
button.primary:hover {
    background-color: #0369a1;
}
textview, textview text {
    background-color: #121922;
    color: #e6edf3;
    font-family: monospace;
    font-size: 11pt;
}
.sos-status {
    font-size: 11px;
    color: #94a3b8;
    padding: 4px 2px;
}
"""


class CentinelaHUD(Gtk.Window):
    def __init__(self):
        super().__init__(title="Centinela SOS")
        self.set_default_size(760, 520)
        self.set_position(Gtk.WindowPosition.CENTER)
        self.set_wmclass("sos-centinela-hud", "Centinela SOS")
        try:
            self.set_icon_from_file("/usr/share/pixmaps/sos-centinela.png")
        except Exception:
            pass
        self.set_border_width(0)
        self.connect("key-press-event", self.on_key_press)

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
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        lbl_title = Gtk.Label(label="Centinela SOS — Asistente del Sistema")
        lbl_title.set_xalign(0)
        lbl_title.get_style_context().add_class("sos-title")
        lbl_sub = Gtk.Label(label="Cortex LFS 12.4 SysV + llama.cpp local (Esc para cerrar)")
        lbl_sub.set_xalign(0)
        lbl_sub.get_style_context().add_class("sos-sub")
        title_box.pack_start(lbl_title, False, False, 0)
        title_box.pack_start(lbl_sub, False, False, 0)
        header.pack_start(title_box, True, True, 0)

        self.btn_diag = Gtk.Button(label="Diagnóstico rápido")
        self.btn_diag.connect("clicked", self.on_diagnose)
        header.pack_end(self.btn_diag, False, False, 0)

        self.btn_logs = Gtk.Button(label="Ver Logs")
        self.btn_logs.connect("clicked", self.on_open_logs)
        header.pack_end(self.btn_logs, False, False, 0)
        root.pack_start(header, False, False, 0)

        # Cuerpo
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(12)
        root.pack_start(body, True, True, 0)

        # Tarjeta de estado en vivo del motor IA local (Capa 0)
        engine_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.engine_lbl = Gtk.Label(label="Comprobando motor IA local (sos-llm)...")
        self.engine_lbl.set_xalign(0)
        self.engine_lbl.get_style_context().add_class("sos-status")
        engine_bar.pack_start(self.engine_lbl, True, True, 0)

        btn_refresh_eng = Gtk.Button(label="Estado IA")
        btn_refresh_eng.connect("clicked", lambda *_: self.refresh_engine_async())
        engine_bar.pack_end(btn_refresh_eng, False, False, 0)
        body.pack_start(engine_bar, False, False, 0)
        self.refresh_engine_async()

        # Barra de consulta
        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mode_combo = Gtk.ComboBoxText()
        self.mode_combo.append("lfs", "LFS + IA")
        self.mode_combo.append("raw", "Ficha literal")
        self.mode_combo.append("search", "Buscar Cortex")
        self.mode_combo.set_active_id("lfs")
        controls.pack_start(self.mode_combo, False, False, 0)

        self.entry = Gtk.Entry()
        self.entry.set_placeholder_text("Pregunta al Centinela (ej: configurar red, fstab, inittab)...")
        self.entry.connect("activate", self.on_send)
        controls.pack_start(self.entry, True, True, 0)

        self.btn_send = Gtk.Button(label="Consultar")
        self.btn_send.get_style_context().add_class("primary")
        self.btn_send.connect("clicked", self.on_send)
        controls.pack_start(self.btn_send, False, False, 0)
        body.pack_start(controls, False, False, 0)

        # Salida
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_shadow_type(Gtk.ShadowType.IN)
        self.textview = Gtk.TextView()
        self.textview.set_editable(False)
        self.textview.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.textview.set_left_margin(10)
        self.textview.set_right_margin(10)
        self.textview.set_top_margin(10)
        self.textview.set_bottom_margin(10)
        self.buffer = self.textview.get_buffer()
        self.buffer.set_text(
            "Centinela SOS listo.\n"
            "- LFS + IA: consulta guiada por Cortex con guardrail SysVinit.\n"
            "- Ficha literal: extrae la sección exacta del libro sin pasar por el LLM.\n"
            "- Diagnóstico rápido: analiza el estado real del equipo ahora mismo.\n"
        )
        scrolled.add(self.textview)
        body.pack_start(scrolled, True, True, 0)

        # Pie
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.status_lbl = Gtk.Label(label="Listo")
        self.status_lbl.set_xalign(0)
        self.status_lbl.get_style_context().add_class("sos-status")
        footer.pack_start(self.status_lbl, True, True, 0)

        self.spinner = Gtk.Spinner()
        footer.pack_start(self.spinner, False, False, 0)

        btn_copy = Gtk.Button(label="Copiar")
        btn_copy.connect("clicked", self.on_copy)
        footer.pack_end(btn_copy, False, False, 0)

        btn_clear = Gtk.Button(label="Limpiar")
        btn_clear.connect("clicked", lambda *_: self.buffer.set_text(""))
        footer.pack_end(btn_clear, False, False, 0)

        body.pack_start(footer, False, False, 0)
        self.entry.grab_focus()

    def on_key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def set_busy(self, busy, status_text):
        self.btn_send.set_sensitive(not busy)
        self.btn_diag.set_sensitive(not busy)
        self.entry.set_sensitive(not busy)
        self.status_lbl.set_text(status_text)
        if busy:
            self.spinner.start()
        else:
            self.spinner.stop()
            self.entry.grab_focus()

    def run_cmd_async(self, cmd, stdin_data=None, label="Consultando..."):
        self.set_busy(True, label)
        self.buffer.set_text(label + "\n")

        def worker():
            try:
                proc = subprocess.run(
                    cmd,
                    input=stdin_data,
                    text=True,
                    capture_output=True,
                    timeout=90,
                )
                out = (proc.stdout or "").strip()
                err = (proc.stderr or "").strip()
                if proc.returncode != 0 and err:
                    result = f"[Error código {proc.returncode}]\n{err}\n\n{out}".strip()
                else:
                    result = out or err or "(Sin salida)"
                status = "Completado" if proc.returncode == 0 else f"Finalizado con aviso ({proc.returncode})"
            except FileNotFoundError:
                result = "No se encontró /usr/bin/sos en el sistema."
                status = "Error"
            except subprocess.TimeoutExpired:
                result = "Tiempo de espera agotado (90 s). Comprueba si el servicio sos-llm está activo."
                status = "Timeout"
            except Exception as exc:
                result = f"Error inesperado: {exc}"
                status = "Error"

            GLib.idle_add(self.finish_cmd, result, status)

        threading.Thread(target=worker, daemon=True).start()

    def finish_cmd(self, text, status):
        self.buffer.set_text(text)
        self.set_busy(False, status)
        return False

    def on_send(self, *_args):
        query = self.entry.get_text().strip()
        if not query:
            return
        mode = self.mode_combo.get_active_id() or "lfs"
        flag = {"lfs": "--lfs", "raw": "--raw", "search": "--search"}.get(mode, "--lfs")
        self.run_cmd_async(["/usr/bin/sos", flag, query], label=f"Consultando Centinela ({mode})...")

    def on_diagnose(self, *_args):
        def collect_and_run():
            cmds = [
                ("KERNEL", ["uname", "-a"]),
                ("UPTIME", ["uptime"]),
                ("MEMORIA", ["free", "-h"]),
                ("DISCO", ["df", "-h", "/"]),
                ("RED", ["ip", "-br", "a"]),
            ]
            chunks = []
            for title, c in cmds:
                try:
                    r = subprocess.run(c, text=True, capture_output=True, timeout=5)
                    chunks.append(f"=== {title} ===\n{(r.stdout or r.stderr).strip()}")
                except Exception as exc:
                    chunks.append(f"=== {title} ===\nError: {exc}")
            telemetry = "\n\n".join(chunks)
            GLib.idle_add(
                self.run_cmd_async,
                ["/usr/bin/sos", "Resume el estado real de este equipo y avisa si ves algún problema."],
                telemetry,
                "Analizando telemetría del sistema...",
            )

        self.set_busy(True, "Recogiendo telemetría...")
        threading.Thread(target=collect_and_run, daemon=True).start()

    def refresh_engine_async(self):
        def worker():
            st = probe_llm_engine_status()
            state_str = "● ONLINE (:8080)" if st["online"] else "○ DETENIDO"
            ram_str = f" · RAM {st['rss_mb']:.0f} MiB" if st["rss_mb"] > 0 else ""
            mod_str = f" · Modelo: {st['model_name']}"
            if st["model_mb"] > 0:
                mod_str += f" ({st['model_mb']:.0f} MiB)"
            GLib.idle_add(self.engine_lbl.set_text, f"Motor sos-llm: {state_str}{ram_str}{mod_str}")
        threading.Thread(target=worker, daemon=True).start()

    def on_open_logs(self, *_args):
        for cand in ("/usr/local/bin/sos-logs", str(Path(__file__).resolve().parent / "sos-logs.py")):
            if Path(cand).exists():
                subprocess.Popen([cand], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                return

    def on_copy(self, *_args):
        start, end = self.buffer.get_bounds()
        text = self.buffer.get_text(start, end, True)
        if text:
            cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            cb.set_text(text, -1)
            self.status_lbl.set_text("Copiado al portapapeles")


def main():
    win = CentinelaHUD()
    win.connect("destroy", Gtk.main_quit)
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
