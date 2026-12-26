#!/bin/bash
# ============================================================================
# MyKOS SOS — Constructor y Publicador de Releases OTA (eskib0/SOS)
# Uso:
#   bash tools/build-release.sh 13.0.1             # Empaqueta + SHA-256 en dist/
#   bash tools/build-release.sh 13.0.1 --publish   # Empaqueta + crea Release en GitHub
# ============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VER="${1:-}"
PUBLISH="${2:-}"

if [ -z "$VER" ]; then
    VER="$(python3 -c "import json; print(json.load(open('$REPO_ROOT/version.json'))['version'])")"
fi
VER="${VER#v}"
TAG="v${VER}"

DIST_DIR="$REPO_ROOT/dist/$TAG"
STAGE="$DIST_DIR/stage"
ROOT_OUT="$STAGE/rootfs"
PKG_NAME="sos-update-${VER}.tar.xz"

echo "==> Construyendo paquete OTA MyKOS SOS $TAG..."
rm -rf "$DIST_DIR"
mkdir -p "$ROOT_OUT/opt/sos/apps" \
         "$ROOT_OUT/opt/sos/bin" \
         "$ROOT_OUT/usr/local/bin" \
         "$ROOT_OUT/usr/bin" \
         "$ROOT_OUT/usr/share/applications" \
         "$ROOT_OUT/usr/share/pixmaps" \
         "$ROOT_OUT/usr/share/icons/hicolor/64x64/apps" \
         "$ROOT_OUT/usr/share/icons/hicolor/128x128/apps" \
         "$ROOT_OUT/etc"

# 1. Actualizar version.json del repositorio
python3 - "$REPO_ROOT/version.json" "$VER" << 'PY'
import datetime, json, sys
p, ver = sys.argv[1], sys.argv[2]
data = json.load(open(p, encoding="utf-8"))
data["version"] = ver
data["released_at"] = datetime.date.today().isoformat()
with open(p, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2)
    fh.write("\n")
PY
cp -a "$REPO_ROOT/version.json" "$ROOT_OUT/etc/sos-version.json"

# 2. Suite sos-apps (/opt/sos/apps + /usr/local/bin)
for app_py in store.py editor.py centinela-hud.py appearance.py control-center.py sos-update.py; do
    if [ -f "$REPO_ROOT/sos-apps/$app_py" ]; then
        install -m 755 "$REPO_ROOT/sos-apps/$app_py" "$ROOT_OUT/opt/sos/apps/$app_py"
    fi
done
ln -sf /opt/sos/apps/store.py "$ROOT_OUT/usr/local/bin/sos-store"
ln -sf /opt/sos/apps/editor.py "$ROOT_OUT/usr/local/bin/sos-editor"
ln -sf /opt/sos/apps/centinela-hud.py "$ROOT_OUT/usr/local/bin/sos-centinela-hud"
ln -sf /opt/sos/apps/sos-update.py "$ROOT_OUT/usr/local/bin/sos-update"

# 3. Suite sos-settings (/usr/local/bin)
for s_app in sos-app-menu sos-power-menu sos-power-helper sos-calendar-panel sos-settings sos-login; do
    if [ -f "$REPO_ROOT/sos-settings/${s_app}.py" ]; then
        install -m 755 "$REPO_ROOT/sos-settings/${s_app}.py" "$ROOT_OUT/usr/local/bin/${s_app}"
    fi
done
if [ -f "$REPO_ROOT/sos-settings/sos-dm.sh" ]; then
    install -m 755 "$REPO_ROOT/sos-settings/sos-dm.sh" "$ROOT_OUT/usr/local/bin/sos-dm"
fi

# Enlaces espejo en /usr/bin para garantizar disponibilidad universal en PATH
for bin_name in sos-store sos-editor sos-centinela-hud sos-update sos-app-menu sos-power-menu sos-power-helper sos-calendar-panel sos-settings sos-login sos-dm; do
    ln -sf "/usr/local/bin/$bin_name" "$ROOT_OUT/usr/bin/$bin_name"
done

# 4. Centinela CLI y Watchdog
if [ -f "$REPO_ROOT/centinela/sos" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos" "$ROOT_OUT/usr/bin/sos"
fi
if [ -f "$REPO_ROOT/centinela/sos-watchdog.py" ]; then
    install -m 755 "$REPO_ROOT/centinela/sos-watchdog.py" "$ROOT_OUT/opt/sos/bin/sos-watchdog.py"
fi

# 5. Binarios baseline SSE2 opcionales (llama-server / llama-cli + generic-libs si existen localmente)
if [ -d "$REPO_ROOT/sos-iso/generic-libs" ]; then
    mkdir -p "$ROOT_OUT/usr/lib"
    for glib_item in "$REPO_ROOT/sos-iso/generic-libs/"*; do
        [ -e "$glib_item" ] || continue
        [ "$(basename "$glib_item")" = "bin" ] && continue
        cp -a "$glib_item" "$ROOT_OUT/usr/lib/"
    done
    for lbin in llama-server llama-cli; do
        if [ -f "$REPO_ROOT/sos-iso/generic-libs/bin/$lbin" ]; then
            install -m 755 "$REPO_ROOT/sos-iso/generic-libs/bin/$lbin" "$ROOT_OUT/usr/bin/$lbin"
        fi
    done
fi

# 6. Iconos y lanzador .desktop de sos-update
ICONS_SRC="$REPO_ROOT/sos-settings/assets/icons"
if [ -d "$ICONS_SRC" ]; then
    for ico in sos-installer.png sos-settings.png sos-store.png sos-editor.png sos-centinela.png; do
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$ROOT_OUT/usr/share/pixmaps/$ico"
        [ -f "$ICONS_SRC/$ico" ] && install -m 644 "$ICONS_SRC/$ico" "$ROOT_OUT/usr/share/icons/hicolor/128x128/apps/$ico"
        [ -f "$ICONS_SRC/64x64/$ico" ] && install -m 644 "$ICONS_SRC/64x64/$ico" "$ROOT_OUT/usr/share/icons/hicolor/64x64/apps/$ico"
    done
fi
if [ -f "$REPO_ROOT/sos-settings/assets/mykos-sos.png" ]; then
    install -m 644 "$REPO_ROOT/sos-settings/assets/mykos-sos.png" "$ROOT_OUT/usr/share/pixmaps/mykos-sos.png"
    install -m 644 "$REPO_ROOT/sos-settings/assets/mykos-sos.png" "$ROOT_OUT/usr/share/pixmaps/sos-update.png"
fi

cat > "$ROOT_OUT/usr/share/applications/sos-update.desktop" << 'EOF'
[Desktop Entry]
Version=1.0
Type=Application
Name=Actualizaciones SOS
GenericName=Actualizador del Sistema
Comment=Actualiza MyKOS SOS online desde GitHub Releases con verificación SHA-256
Exec=/usr/local/bin/sos-update
Icon=/usr/share/pixmaps/sos-update.png
Terminal=false
Categories=System;Settings;
StartupNotify=true
EOF
chmod 644 "$ROOT_OUT/usr/share/applications/sos-update.desktop"

# 7. Hook post-instalación idempotente
cat > "$STAGE/post-install.sh" << 'EOF'
#!/bin/sh
chmod 755 /usr/local/bin/sos-* /opt/sos/apps/*.py 2>/dev/null || true
exit 0
EOF
chmod 755 "$STAGE/post-install.sh"

# 8. Empaquetar tar.xz determinista y generar SHA256SUMS + script bootstrap
(cd "$STAGE" && tar --owner=0 --group=0 -cJf "$DIST_DIR/$PKG_NAME" rootfs post-install.sh)
cp -a "$REPO_ROOT/tools/bootstrap-sos-update.sh" "$DIST_DIR/bootstrap-sos-update.sh"
chmod 755 "$DIST_DIR/bootstrap-sos-update.sh"
rm -rf "$STAGE"

(cd "$DIST_DIR" && sha256sum "$PKG_NAME" bootstrap-sos-update.sh > SHA256SUMS)

echo "==> Artefactos generados en $DIST_DIR:"
ls -lh "$DIST_DIR"
cat "$DIST_DIR/SHA256SUMS"

if [ "$PUBLISH" = "--publish" ]; then
    NOTES_FILE="${3:-}"
    echo "==> Publicando Release $TAG en GitHub (eskib0/SOS)..."
    if gh release view "$TAG" --repo eskib0/SOS >/dev/null 2>&1; then
        gh release upload "$TAG" "$DIST_DIR/$PKG_NAME" "$DIST_DIR/SHA256SUMS" "$DIST_DIR/bootstrap-sos-update.sh" --clobber --repo eskib0/SOS
    else
        if [ -n "$NOTES_FILE" ] && [ -f "$NOTES_FILE" ]; then
            gh release create "$TAG" "$DIST_DIR/$PKG_NAME" "$DIST_DIR/SHA256SUMS" "$DIST_DIR/bootstrap-sos-update.sh" \
                --repo eskib0/SOS --title "MyKOS SOS $TAG" --notes-file "$NOTES_FILE"
        else
            gh release create "$TAG" "$DIST_DIR/$PKG_NAME" "$DIST_DIR/SHA256SUMS" "$DIST_DIR/bootstrap-sos-update.sh" \
                --repo eskib0/SOS --title "MyKOS SOS $TAG" --generate-notes
        fi
    fi
    echo "[OK] Release $TAG publicada en https://github.com/eskib0/SOS/releases/tag/$TAG"
fi
