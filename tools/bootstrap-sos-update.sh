#!/bin/sh
# ============================================================================
# MyKOS SOS — Bootstrap inicial de sos-update (para equipos ya instalados)
# Instala sos-update descargando la última Release oficial de eskib0/SOS
# y verificando SHA-256 antes de desempaquetar nada.
# Uso en un MyKOS SOS instalado:
#   curl -fsSL https://github.com/eskib0/SOS/releases/latest/download/bootstrap-sos-update.sh | sudo sh
# ============================================================================
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "[ERROR] Ejecuta este comando con sudo: curl -fsSL ... | sudo sh" >&2
    exit 1
fi

REPO="eskib0/SOS"
TMP_DIR="$(mktemp -d /tmp/sos-bootstrap.XXXXXX)"
cleanup() { rm -rf "$TMP_DIR"; }
trap cleanup EXIT

echo "==> Consultando última versión oficial en https://github.com/$REPO ..."
TAG="$(python3 -c "
import json, urllib.request
req = urllib.request.Request('https://api.github.com/repos/$REPO/releases/latest', headers={'User-Agent': 'MyKOS-SOS-Bootstrap'})
data = json.loads(urllib.request.urlopen(req, timeout=20).read().decode())
print(data['tag_name'])
")"
VER="${TAG#v}"
PKG="sos-update-${VER}.tar.xz"
BASE_URL="https://github.com/$REPO/releases/download/$TAG"

echo "==> Descargando $PKG y firmas SHA256SUMS ($TAG)..."
python3 - "$BASE_URL/SHA256SUMS" "$TMP_DIR/SHA256SUMS" "$BASE_URL/$PKG" "$TMP_DIR/$PKG" << 'PY'
import sys, urllib.request
for i in (1, 3):
    url, dst = sys.argv[i], sys.argv[i + 1]
    req = urllib.request.Request(url, headers={"User-Agent": "MyKOS-SOS-Bootstrap"})
    with urllib.request.urlopen(req, timeout=180) as r, open(dst, "wb") as f:
        while True:
            c = r.read(65536)
            if not c:
                break
            f.write(c)
PY

echo "==> Verificando hash criptográfico SHA-256..."
(cd "$TMP_DIR" && grep " $PKG\$" SHA256SUMS | sha256sum -c -)

echo "==> Instalando MyKOS SOS $TAG y activando sos-update..."
mkdir -p "$TMP_DIR/stage"
tar -xJf "$TMP_DIR/$PKG" -C "$TMP_DIR/stage"
cp -af "$TMP_DIR/stage/rootfs/." /
[ -f "$TMP_DIR/stage/post-install.sh" ] && /bin/sh "$TMP_DIR/stage/post-install.sh"

cat > /etc/os-release << EOF
NAME="MyKOS SOS"
VERSION="${VER} (LFS 12.4)"
ID=sos
VERSION_ID="${VER}"
PRETTY_NAME="MyKOS SOS ${VER} (LFS 12.4)"
VERSION_CODENAME="soberano"
EOF

sync
echo "================================================================"
echo "[OK] MyKOS SOS actualizado a v${VER} y cliente sos-update activo."
echo "     Ya puedes abrir 'Actualizaciones SOS' desde el menú o lanzar:"
echo "       sos-update"
echo "       sudo sos-update check"
echo "       sudo sos-update upgrade"
echo "================================================================"
