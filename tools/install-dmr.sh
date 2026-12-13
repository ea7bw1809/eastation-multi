#!/bin/bash
# EA Station Multi - instala la parte DMR en la Raspberry:
#   * MMDVM-IQ, MMDVM-Host, DMRGateway, YSFGateway y NXDNGateway (de github.com/g4klx, compilados aquí)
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
# compilar MMDVMHost necesita unos 450 MB por proceso: con 1 GB de RAM, uno solo (si no, el sistema mata la compilación)
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 1024)
MAXJ=$(( MEM_MB / 450 )); [ "$MAXJ" -lt 1 ] && MAXJ=1
[ "$JOBS" -gt "$MAXJ" ] && JOBS=$MAXJ
echo "   compilando con $JOBS proceso(s) (RAM: ${MEM_MB} MB)"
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
  # cambios propios de EA Station (tools/patches/<nombre>-*.patch); si ya no encajan, se compila el original
  for p in "$SRC"/tools/patches/"$name"-*.patch; do
    [ -f "$p" ] || continue
    if (cd "$BUILD/$name" && git apply "$p"); then echo "   parche $(basename "$p") aplicado"
    else echo "   AVISO: el parche $(basename "$p") ya no encaja con $name; se compila sin él"; fi
  done
  (cd "$BUILD/$name" && make -s -j"$JOBS" "$bin" >/dev/null)
  install -m 755 "$BUILD/$name/$bin" "$DEST/bin/$bin"
  (cd "$BUILD/$name" && git rev-parse --short HEAD) > "$DEST/$name.commit"
  echo "   $bin instalado ($(cat "$DEST/$name.commit"))"
}

build_g4klx MMDVM-IQ MMDVM-IQ
build_g4klx MMDVMHost MMDVM-Host
build_g4klx DMRGateway DMRGateway
install -m 644 "$BUILD/MMDVMHost/RSSI.dat" "$DEST/RSSI.dat" 2>/dev/null || touch "$DEST/RSSI.dat"

build_sub() {   # repo subcarpeta binario
  local repo="$1" sub="$2" bin="$3"
  echo "== $bin"
  [ -d "$BUILD/$repo" ] || git clone -q --depth 1 "$G4KLX/$repo.git" "$BUILD/$repo"
  (cd "$BUILD/$repo/$sub" && make -s -j"$JOBS" >/dev/null)
  install -m 755 "$BUILD/$repo/$sub/$bin" "$DEST/bin/$bin"
  (cd "$BUILD/$repo" && git rev-parse --short HEAD) > "$DEST/$bin.commit"
  echo "   $bin instalado ($(cat "$DEST/$bin.commit"))"
}
rm -rf "$BUILD/YSFClients" "$BUILD/NXDNClients"
build_sub YSFClients YSFGateway YSFGateway
build_sub NXDNClients NXDNGateway NXDNGateway
install -m 644 "$BUILD/YSFClients/YSFGateway/FCSRooms.txt" "$DEST/FCSRooms.txt"
[ -s /var/lib/eastation/NXDN.csv ] || install -m 644 "$BUILD/NXDNClients/NXDNGateway/NXDN.csv" /var/lib/eastation/NXDN.csv 2>/dev/null || true
touch "$DEST/NXDNHosts-local.txt"

echo "== Listas de reflectores (YSF y NXDN)"
install -m 755 "$SRC/tools/update-hosts.py" "$DEST/update-hosts.sh"   # oficial de G4KLX y, si falla, Pi-Star
chmod 755 "$DEST/update-hosts.sh"
"$DEST/update-hosts.sh" || echo "   AVISO: no se pudieron descargar las listas; se reintentará cada día"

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
rm -f /etc/systemd/system/eastation-mmdvmiq.service /etc/systemd/system/eastation-mmdvmhost.service
for u in eastation-sdrhub eastation-mmdvmiq@ eastation-mmdvmhost@ eastation-dmrgw eastation-ysfgw eastation-nxdngw eastation-dmrgw@ eastation-ysfgw@ eastation-nxdngw@; do
  install -m 644 "$SRC/systemd/$u.service" "/etc/systemd/system/$u.service"
done
install -m 644 "$SRC/systemd/eastation-mmdvm-hosts.service" /etc/systemd/system/
install -m 644 "$SRC/systemd/eastation-mmdvm-hosts.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now eastation-mmdvm-hosts.timer >/dev/null 2>&1 || true
echo
echo "DMR instalado. Elige el modo en el panel: Modo y DMR."
