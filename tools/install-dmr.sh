#!/bin/bash
# EA Station Multi - instala la parte DMR en la Raspberry:
#   * MMDVM-IQ, MMDVM-Host y DMRGateway (de github.com/g4klx, compilados aquí)
#   * ea-sdrhub y el módulo SoapySDR "eahub" (TETRA + DMR a la vez con un solo SXceiver)
#   * mosquitto (MMDVM-Host y compañía publican su actividad por MQTT)
#   * los servicios systemd (se dejan parados: los arranca el panel al elegir el modo)
#
# Uso: sudo bash tools/install-dmr.sh [carpeta del repositorio]
# El panel lo lanza solo desde Modo y DMR → «Instalar DMR».
set -e
SRC="${1:-$(cd "$(dirname "$0")/.." && pwd)}"
DEST=/opt/eastation/dmr
BUILD=/opt/eastation/dmr-build
G4KLX="${G4KLX:-https://github.com/g4klx}"
JOBS=$(nproc 2>/dev/null || echo 2)
[ "$(id -u)" = 0 ] || { echo "Ejecuta con sudo"; exit 1; }
[ -f "$SRC/hub/CMakeLists.txt" ] || { echo "No encuentro hub/ en $SRC"; exit 1; }

echo "== Paquetes necesarios"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git make g++ cmake pkg-config libsoapysdr-dev soapysdr-tools \
  mosquitto mosquitto-clients libmosquitto-dev nlohmann-json3-dev >/dev/null
systemctl enable --now mosquitto.service >/dev/null 2>&1 || true

mkdir -p "$DEST/bin" "$BUILD"

build_g4klx() {   # nombre binario
  local name="$1" bin="$2"
  echo "== $name"
  rm -rf "$BUILD/$name"
  git clone -q --depth 1 "$G4KLX/$name.git" "$BUILD/$name"
  (cd "$BUILD/$name" && make -s -j"$JOBS" "$bin" >/dev/null)
  install -m 755 "$BUILD/$name/$bin" "$DEST/bin/$bin"
  (cd "$BUILD/$name" && git rev-parse --short HEAD) > "$DEST/$name.commit"
  echo "   $bin instalado ($(cat "$DEST/$name.commit"))"
}

build_g4klx MMDVM-IQ MMDVM-IQ
build_g4klx MMDVMHost MMDVM-Host
build_g4klx DMRGateway DMRGateway
install -m 644 "$BUILD/MMDVMHost/RSSI.dat" "$DEST/RSSI.dat" 2>/dev/null || touch "$DEST/RSSI.dat"

echo "== ea-sdrhub y módulo SoapySDR eahub"
rm -rf "$BUILD/hub" && mkdir -p "$BUILD/hub"
# instalar el módulo junto al del SXceiver, que es donde SoapySDR ya busca
MODDIR=$(SoapySDRUtil --info 2>/dev/null | grep -o '/[^ ]*libSXSupport\.so' | head -1 | xargs -r dirname)
[ -n "$MODDIR" ] || MODDIR=$(SoapySDRUtil --info 2>/dev/null | sed -n 's/^Search path: *//p' | head -1)
[ -n "$MODDIR" ] || MODDIR=/usr/local/lib/SoapySDR/modules0.8
echo "   módulos SoapySDR en $MODDIR"
cmake -S "$SRC/hub" -B "$BUILD/hub" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/usr/local \
  -DEAHUB_MODULE_DIR="$MODDIR" >/dev/null
cmake --build "$BUILD/hub" -j"$JOBS" >/dev/null
cmake --install "$BUILD/hub" >/dev/null
install -m 755 "$BUILD/hub/ea-sdrhub" "$DEST/bin/ea-sdrhub"
ldconfig
if SoapySDRUtil --info 2>/dev/null | grep -q "libeaHubSupport"; then
  echo "   módulo eahub instalado (driver=eahub)"
else
  echo "   AVISO: el módulo eahub se ha compilado pero SoapySDR no lo ve"
fi

echo "== Servicios"
mkdir -p /etc/eastation/dmr /var/lib/eastation /run/eastation
touch /var/lib/eastation/DMRIds.dat /var/lib/eastation/NXDN.csv
for u in eastation-sdrhub eastation-mmdvmiq eastation-mmdvmhost eastation-dmrgw; do
  install -m 644 "$SRC/systemd/$u.service" "/etc/systemd/system/$u.service"
done
systemctl daemon-reload
echo
echo "DMR instalado. Elige el modo en el panel: Modo y DMR."
