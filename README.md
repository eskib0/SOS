# <span translate="no">MyKOS SOS</span> — Sistema Operativo Soberano

> **"Tu Máquina, Tus Reglas."** · **Versión actual: `v13.1.0` (`soberano`)**  
> Capa completa de escritorio, instalador, configuración de kernel (KMS nativo por defecto), asistente técnico local (**Centinela IA**) y sistema de actualizaciones firmadas (**Ed25519 + SHA-256**) construida sobre **Linux From Scratch 12.4 (SysVinit, cero `systemd`)** con compatibilidad universal `x86-64` baseline.

---

## Alcance Transparente de este Repositorio

Este repositorio contiene **toda la capa propia de software de MyKOS SOS** (~22.000 líneas en Python 3, GTK3/Cairo y Bash), auditada y sin dependencias propietarias:

- **Qué incluye este repositorio:** toda la suite gráfica nativa (`sos-apps/` y `sos-settings/`), el gestor de sesión y bloqueo (`sos-dm.sh` + `sos-login.py`), el instalador en disco duro (`sos-installer.py`), el empaquetador de ISO Live (`build-iso.sh`), el motor CLI y watchdog del Centinela (`centinela/`), el fragmento de drivers universales del kernel (`kernel/`), la clave pública oficial **Ed25519** de verificación OTA (`tools/sos-release-ed25519.pub`) y la suite de pruebas automatizadas (`tests/`).
- **Qué reside fuera del repositorio Git (taller local / Releases):**
  1. La imagen raíz base **`lfs-disk.img`** compilada siguiendo el libro **Linux From Scratch 12.4 (SysVinit)** + **BLFS 12.4** (X.Org Server 1.21, XFCE 4.18, GTK 3, Python 3.13, PyGObject, PipeWire, NetworkManager, Flatpak y Firefox) y el kernel compilado `vmlinuz-sos`.
  2. El modelo local **`qwen2.5-coder-1.5b-instruct-q4_k_m.gguf`** (~1,1 GB) y el índice documental `/opt/sos/cortex` generados a partir del libro LFS 12.4.
  3. Los binarios precompilados `x86-64` baseline (`llama-server`, `libffi`, `libgmp`, `libmpfr`), que se distribuyen empaquetados y firmados en **GitHub Releases** para no inflar el historial Git.

---

## Estructura del Proyecto

```text
SOS/
├── sos-iso/                    # Constructor de ISO híbrida Live (UEFI + BIOS) e instalador en disco
│   ├── build-iso.sh            # Empaquetador Live con initramfs UAS/NVMe/MMC y SquashFS XZ
│   └── sos-installer.py        # Instalador GTK3 + worker root con validación estricta y unsquashfs
├── sos-apps/                   # Suite de aplicaciones nativas MyKOS SOS (Python 3 + GTK3)
│   ├── sos-update.py           # Actualizador OTA (Ed25519 + SHA-256 + escritura atómica mkstemp + rollback uid/gid/mode)
│   ├── sos-backup.py           # Copias de seguridad soberanas en USB/discos externos (snapshots + restauración guiada)
│   ├── sos-appimage.py         # Integrador nativo .AppImage (verificación ELF x86-64/SHA-256 + ~/Applications + menú)
│   ├── sos-logs.py             # Visor unificado de registros SysVinit/X11/OTA/Kernel con diagnóstico de Centinela IA
│   ├── sos-deb.py              # Instalador nativo .deb con auditoría tar, multiarch LFS y ldd
│   ├── sos-monitor.py          # Monitor Cairo en vivo de CPU/RAM/Red/GPU, procesos, servicios SysVinit y Discos
│   ├── sos-viewer.py           # Visor de imágenes con zoom, rotación y selector de fondo XFCE
│   ├── sos-screenshot.py       # Capturador de pantalla completa y recorte interactivo de área
│   ├── sos-archive.py          # Gestor seguro de comprimidos (.zip, .tar.gz, .tar.xz, .tar.bz2, .tar.zst)
│   ├── store.py                # Tienda de Software MyKOS SOS (Flathub + AppImage + Capa Superior MyKOS)
│   ├── centinela-hud.py        # Interfaz gráfica de Centinela SOS con estado en vivo del motor llama-server
│   └── editor.py               # Editor ligero de texto y código
├── sos-settings/               # Gestor de sesión X11, greeter y Centro de Configuración
│   ├── sos-dm.sh               # Display Manager sobre Xorg único (/run/user/UID + cookie Xauthority 0600 anti-symlink)
│   ├── sos-login.py            # Inicio y bloqueo de sesión (libcrypt + faillock persistente anti-fuerza bruta)
│   ├── sos-acpid.py            # Daemon ACPI ligero SysVinit con singleton flock (tapa portátil, power y sleep)
│   ├── sos-idle-lock.py        # Watcher X11 de bloqueo por inactividad con relanzado automático anti-pkill
│   ├── sos-power-helper.py     # Helper privilegiado con subcomandos acotados en sudoers, USB noexec y faillock
│   ├── sos-power-menu.py       # Menú gráfico de energía SysVinit con fallback real, bloqueo previo y log de errores
│   ├── sos-settings.py         # Centro de Configuración (Wi-Fi, Multi-monitor 3+/Hz/rotación/off, Audio HDMI, DPMS/ACPI, RTC UTC)
│   ├── sos-app-menu.py         # Menú de inicio cristal oscuro (ejecución directa sin shell=True)
│   ├── sos-calendar-panel.py   # Calendario desplegable con volumen, selector de salida de audio, brillo, batería y red
│   ├── install.sh              # Instalador local de la suite sos-settings
│   ├── deploy-lfs.sh           # Script de inyección directa sobre imagen lfs-disk.img
│   └── assets/                 # 13 fondos oficiales FHD/4K + iconos PNG propios
├── centinela/                  # Capa 0 IA Local: CLI `sos` (BM25 + guardrail SysV) y `sos-watchdog.py`
├── kernel/                     # Fragmento universal (`sos-universal.fragment.txt`) y scripts de kernel
├── tools/                      # Constructor determinista y firmador Ed25519 (`build-release.sh`)
├── tests/                      # Suite de tests unitarios y de seguridad (ejecutada en GitHub Actions)
├── THIRD_PARTY_LICENSES.md     # Avisos de licencias de componentes de terceros en la ISO
└── version.json                # Metadatos de versión oficial
```

---

## Seguridad de las Actualizaciones Online (`sos-update`)

Todas las actualizaciones OTA publicadas en **GitHub Releases** pasan una **doble verificación criptográfica** antes de extraer un solo archivo:

1. **Autenticidad de autor (Ed25519):** `sos-update` verifica `SHA256SUMS.sig` con OpenSSL contra la clave pública oficial incrustada (`tools/sos-release-ed25519.pub`). La clave privada reside exclusivamente offline en la máquina del autor (incluso si la cuenta de GitHub fuese comprometida, ningún equipo aceptaría un paquete sin firma Ed25519 válida).
2. **Integridad y extracción blindada:** verifica el hash `SHA-256` del paquete `.tar.xz`, audita todos los miembros del archivo bloqueando *path traversal*, dispositivos especiales, bits `setuid` y escapes por *symlink*, y crea un punto de restauración atómico en `/var/backups/sos/` para `rollback` instantáneo.

### Uso diario

```bash
sos-update                 # Abre la interfaz gráfica de Actualizaciones SOS
sos-update status          # Muestra versión instalada y puntos de rollback
sos-update check           # Consulta si hay una nueva Release en GitHub
sudo sos-update upgrade    # Verifica Ed25519 + SHA-256, respalda y actualiza
sudo sos-update rollback   # Restaura instantáneamente la versión anterior
```

### Activación inicial en equipos con MyKOS SOS 13.0 previo (sin pipe ciego)

Siguiendo buenas prácticas de seguridad (descargar, inspeccionar y ejecutar):

```bash
curl -fsSLO https://github.com/eskib0/SOS/releases/latest/download/bootstrap-sos-update.sh
less bootstrap-sos-update.sh
sudo sh bootstrap-sos-update.sh
```

---

## Pruebas Automatizadas

```bash
python3 -m unittest discover -s tests -v
```

---

## Licencias

- Código propio de este repositorio: **[MIT](LICENSE)**.
- Componentes de terceros incluidos al generar imágenes completas ISO: ver **[THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)**.
