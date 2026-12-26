# Avisos de Licencias de Terceros — MyKOS SOS

Todo el código propio alojado en este repositorio (`sos-iso/`, `sos-apps/`, `sos-settings/`, `centinela/`, `kernel/`, `tools/`) se distribuye bajo la licencia **[MIT](LICENSE)**.

Cuando MyKOS SOS se distribuye como imagen completa del sistema operativo (`SOS-*-amd64.iso`) o paquete binario OTA (`sos-update-*.tar.xz`), incorpora o interactúa con componentes de software libre de terceros sujetos a sus respectivas licencias originales:

| Componente | Uso en MyKOS SOS | Licencia Original | Fuente Oficial |
| :--- | :--- | :--- | :--- |
| **LinuxFromScratch / BLFS 12.4** | Recetario e infraestructura base SysVinit del sistema | MIT / CC-BY-NC-SA 2.0 (libro) · Paquetes bajo sus licencias | https://www.linuxfromscratch.org |
| **Linux Kernel (`vmlinuz-sos`)** | Núcleo del sistema operativo y módulos universales | GPL-2.0-only (con excepción de llamadas al sistema) | https://www.kernel.org |
| **GNU C Library (`glibc`), `gmp`, `mpfr`** | Bibliotecas estándar C y matemáticas `x86-64` baseline | LGPL-2.1-or-later / LGPL-3.0-or-later | https://www.gnu.org |
| **libffi** | Interfaz de funciones foráneas (`PyGObject` / GTK3) | MIT | https://github.com/libffi/libffi |
| **GRUB 2 / SysVinit / util-linux / e2fsprogs / squashfs-tools** | Gestor de arranque híbrido UEFI+BIOS, `init` y herramientas de disco | GPL-2.0-or-later / GPL-3.0-or-later | https://www.gnu.org/software/grub/ |
| **X.Org Server & Drivers (`modesetting`, `fbdev`, `libinput`)** | Servidor gráfico X11 | MIT / X11 | https://www.x.org |
| **XFCE 4 (`xfwm4`, `xfce4-panel`, `xfdesktop`, `Thunar`)** | Gestor de ventanas y componentes base de escritorio | GPL-2.0-or-later / LGPL-2.0-or-later | https://www.xfce.org |
| **GTK 3 / GLib / Cairo / Pango / PyGObject** | Toolkit gráfico de la suite nativa MyKOS SOS | LGPL-2.1-or-later | https://www.gtk.org |
| **llama.cpp (`llama-server`, `llama-cli`)** | Motor local de inferencia CPU del Centinela SOS | MIT | https://github.com/ggml-org/llama.cpp |
| **Qwen2.5-Coder-1.5B-Instruct (GGUF)** | Modelo de lenguaje local en la imagen ISO completa | Apache-2.0 | https://huggingface.co/Qwen/Qwen2.5-Coder-1.5B-Instruct |
| **Mozilla Firefox** | Navegador web incluido en la imagen ISO completa | MPL-2.0 | https://www.mozilla.org/MPL/2.0/ |
| **Fondos de pantalla e iconos MyKOS SOS** | Colección visual `sos-settings/assets/` | MIT (creación propia para MyKOS SOS) | Este repositorio |

Para cualquier distribución pública de imágenes binarias ISO que incluyan componentes GPL/LGPL/MPL, los árboles de código fuente exactos corresponden a las versiones oficiales del libro **LFS 12.4 / BLFS 12.4** más la configuración de kernel publicada en [`kernel/sos-universal.fragment.txt`](kernel/sos-universal.fragment.txt).
