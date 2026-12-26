# MyKOS SOS — Sistema Operativo Soberano

> **"Tu Máquina, Tus Reglas."**  
> Sistema operativo Linux construido desde cero sobre **Linux From Scratch 12.4 (SysVinit, cero `systemd`)**, compilado para compatibilidad universal `x86-64` baseline (desde portátiles veteranos de 2012/2014 sin AVX/BMI2 hasta estaciones modernas), con escritorio gráfico propio en **GTK3 / X11 / XFCE4** y asistente técnico local **Centinela IA** (`llama.cpp` + Cortex BM25 offline).

---

## Arquitectura del Repositorio

```text
SOS/
├── sos-iso/                 # Constructor de ISO híbrida Live (UEFI + BIOS) e instalador en disco
│   ├── build-iso.sh         # Empaquetador Live con initramfs UAS/NVMe/MMC y SquashFS XZ
│   └── sos-installer.py     # Instalador gráfico GTK3 + worker privilegiado con unsquashfs multihilo
├── sos-apps/                # Suite de aplicaciones nativas MyKOS SOS (Python 3 + GTK3)
│   ├── sos-update.py        # Actualizador online OTA (GitHub Releases + verificación SHA-256 + rollback)
│   ├── sos-deb.py           # Instalador nativo de paquetes .deb con adaptador multiarch LFS + ldd
│   ├── sos-monitor.py       # Monitor de recursos en vivo (Cairo), procesos y servicios SysVinit
│   ├── sos-viewer.py        # Visor de imágenes rápido con zoom, rotación y selector de fondo
│   ├── sos-screenshot.py    # Capturador de pantalla completa y recorte interactivo de área
│   ├── sos-archive.py       # Gestor de comprimidos (.zip, .tar.gz, .tar.xz, .tar.bz2, .tar.zst)
│   ├── store.py             # Tienda de Software MyKOS SOS (Flathub + Capa Superior MyKOS)
│   ├── centinela-hud.py     # Interfaz gráfica del asistente local Centinela SOS
│   └── editor.py            # Editor ligero de texto y código
├── sos-settings/            # Entorno de sesión gráfica, greeter y Centro de Configuración
│   ├── sos-dm.sh            # Display Manager ligero sobre un único servidor Xorg
│   ├── sos-login.py         # Pantalla de inicio y bloqueo de sesión (libcrypt / /etc/shadow)
│   ├── sos-settings.py      # Centro de Configuración (Red Wi-Fi, Pantalla GRUB/KMS, Audio, Usuarios...)
│   ├── sos-app-menu.py      # Menú de aplicaciones estilo cristal oscuro
│   ├── sos-calendar-panel.py# Panel de calendario, control de volumen y estado de red
│   ├── sos-power-menu.py    # Menú de energía SysVinit nativo
│   └── assets/              # Colección de 13 fondos oficiales e iconos propios
├── centinela/               # Capa 0 IA Local: motor CLI `sos` (BM25 + guardrail SysV) y `sos-watchdog`
├── kernel/                  # Fragmento universal de drivers (`sos-universal.fragment.txt`) y scripts de kernel
├── tools/                   # Empaquetador de Releases OTA (`build-release.sh`) y bootstrap SHA-256
└── version.json             # Metadatos de versión oficial
```

---

## Actualizaciones Online (`sos-update`)

MyKOS SOS incluye su propio sistema de actualizaciones verificadas contra **GitHub Releases** (`eskib0/SOS`), sin depender de repositorios externos opacos:

- **Interfaz gráfica:** abre **Actualizaciones SOS** desde el menú de aplicaciones o lanza `sos-update`.
- **Desde terminal:**
  ```bash
  sos-update status          # Ver versión instalada y puntos de restauración
  sos-update check           # Comprobar si hay nueva Release en GitHub
  sudo sos-update upgrade    # Descargar, verificar SHA-256, respaldar y actualizar
  sudo sos-update rollback   # Revertir instantáneamente a la versión anterior
  ```

### Activar `sos-update` en un equipo con MyKOS SOS 13.0 ya instalado

Si instalaste MyKOS SOS 13.0 antes de publicarse `v13.0.1`, ejecuta **una sola vez** en tu terminal:

```bash
curl -fsSL https://github.com/eskib0/SOS/releases/latest/download/bootstrap-sos-update.sh | sudo sh
```

A partir de ese momento tendrás **Actualizaciones SOS** integrado en el menú del escritorio y en Configuración.

---

## Flujo de Trabajo para Publicar una Nueva Versión (Taller)

1. Edita o añade aplicaciones en `/home/ruben/SOS/`.
2. Empaqueta y publica la nueva Release con firma `SHA256SUMS`:
   ```bash
   bash tools/build-release.sh 13.0.2 --publish
   ```
3. En cualquier equipo con MyKOS SOS instalado, pulsa **Actualizar ahora** en `sos-update`.

---

## Licencia

Distribuido bajo licencia [MIT](LICENSE). Proyecto hermano de [eskib0/MyKOS](https://github.com/eskib0/MyKOS).
