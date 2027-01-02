#!/usr/bin/env python3
import os, time, shutil, signal, subprocess, urllib.request
from collections import deque
from datetime import datetime

INTERVAL = 30
MAX_RESTARTS = 5
WINDOW_SEC = 300
NOTE_PATH = "/opt/sos/cortex/00-telemetria-sos.md"

SERVICES = [
    {"name": "sos-llm", "init": "/etc/init.d/sos-llm", "urls": ["http://127.0.0.1:8080/health", "http://127.0.0.1:8080/v1/models"]},
    {"name": "mykos-worker", "init": "/etc/init.d/mykos-worker", "urls": ["http://127.0.0.1:3211/api/health"]},
    {"name": "mykos-gateway", "init": "/etc/init.d/mykos-gateway", "urls": ["http://127.0.0.1:3210/health"]},
]

restarts = {s["name"]: deque() for s in SERVICES}
running = True

def handle_stop(signum, frame):
    global running
    running = False

signal.signal(signal.SIGTERM, handle_stop)
signal.signal(signal.SIGINT, handle_stop)

LLM_KEY_FILE = "/run/sos-llm.key"


def check_http(urls):
    hdrs = {}
    if os.path.isfile(LLM_KEY_FILE):
        try:
            with open(LLM_KEY_FILE, "r", encoding="utf-8") as kf:
                tok = kf.read().strip()
                if tok:
                    hdrs["Authorization"] = f"Bearer {tok}"
        except OSError:
            pass
    for url in urls:
        try:
            req = urllib.request.Request(url, headers=hdrs if ":8080/" in url else {})
            with urllib.request.urlopen(req, timeout=4) as r:
                if 200 <= r.status < 300:
                    return True, f"HTTP {r.status}"
        except Exception:
            pass
    return False, "sin respuesta"

def get_mem():
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.strip().split()[0])
    tot = info.get("MemTotal", 1) / 1024
    avail = info.get("MemAvailable", 0) / 1024
    used = tot - avail
    return used, avail, tot, (used / tot) * 100

def write_telemetry(states):
    used_m, avail_m, tot_m, pct_m = get_mem()
    du = shutil.disk_usage("/")
    used_d, free_d, tot_d = du.used / (1024**3), du.free / (1024**3), du.total / (1024**3)
    pct_d = (du.used / du.total) * 100
    load1, load5, load15 = os.getloadavg()
    with open("/proc/uptime") as f:
        up_min = int(float(f.read().split()[0]) // 60)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    activos = [s["name"] for s in states if s["status"] == "ACTIVO"]
    pendientes = [s["name"] for s in states if s["status"] == "PENDIENTE"]
    problemas = [f"{s['name']} ({s['status']})" for s in states if s["status"] not in ("ACTIVO", "PENDIENTE")]

    lines = [
        "---",
        "tags: [telemetria, sos, centinela, capa0]",
        f"actualizado: {now}",
        "---",
        "# Telemetria Viva MyKOS SOS (Capa 0)",
        "",
        f"- Ultimo pulso: {now}",
        f"- Uptime: {up_min} minutos",
        f"- Carga CPU: {load1:.2f} (1m), {load5:.2f} (5m), {load15:.2f} (15m)",
        f"- RAM usada: {used_m:.0f} MiB de {tot_m:.0f} MiB totales ({pct_m:.1f}%)",
        f"- RAM disponible: {avail_m:.0f} MiB",
        f"- Disco raiz (/): {used_d:.1f} GiB usados de {tot_d:.1f} GiB totales ({pct_d:.1f}%)",
        f"- Disco libre: {free_d:.1f} GiB",
        "",
        "## Resumen de servicios",
        f"- Servicios ACTIVOS: {', '.join(activos) if activos else 'ninguno'}",
        f"- Servicios PENDIENTES de instalar: {', '.join(pendientes) if pendientes else 'ninguno'}",
        f"- Servicios con INCIDENCIAS: {', '.join(problemas) if problemas else 'ninguno'}",
        "",
    ]

    tmp = NOTE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    os.replace(tmp, NOTE_PATH)

def loop():
    while running:
        now_ts = time.time()
        states = []
        for svc in SERVICES:
            name, init_path = svc["name"], svc["init"]
            dq = restarts[name]
            while dq and now_ts - dq[0] > WINDOW_SEC:
                dq.popleft()

            if not os.path.isfile(init_path):
                states.append({"name": name, "status": "PENDIENTE", "detail": "no instalado aun", "restarts": 0})
                continue

            ok, detail = check_http(svc["urls"])
            if ok:
                states.append({"name": name, "status": "ACTIVO", "detail": detail, "restarts": len(dq)})
            else:
                if len(dq) < MAX_RESTARTS:
                    dq.append(now_ts)
                    print(f"[{datetime.now().isoformat()}] Reiniciando {name} ({len(dq)}/{MAX_RESTARTS})...", flush=True)
                    subprocess.run([init_path, "restart"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    states.append({"name": name, "status": "REINICIANDO", "detail": detail, "restarts": len(dq)})
                else:
                    print(f"[{datetime.now().isoformat()}] CRASHLOOP en {name}: pausado.", flush=True)
                    states.append({"name": name, "status": "CRASHLOOP", "detail": "limite 5/5m alcanzado", "restarts": len(dq)})
        try:
            write_telemetry(states)
        except Exception as e:
            print(f"Error escribiendo telemetria: {e}", flush=True)
        for _ in range(INTERVAL):
            if not running:
                break
            time.sleep(1)

if __name__ == "__main__":
    loop()
