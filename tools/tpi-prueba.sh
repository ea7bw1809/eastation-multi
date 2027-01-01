#!/bin/sh
# Prueba del nombre del que habla (SS-TPI) en una BTS con EA Station Multi.
#   sudo sh tpi-prueba.sh poner [TEXTO]   instala el motor de prueba y emite TEXTO (por defecto PRUEBA)
#   sudo sh tpi-prueba.sh quitar          vuelve al motor que había y deja de emitirlo
#   sudo sh tpi-prueba.sh ver             últimas líneas del registro con el nombre enviado
set -e
REPO="${EASTATION_REPO:-ea7bw1809/eastation-multi}"
BIN="${EA_BIN:-/opt/eastation/engine/bin/bluestation-bs}"
DROP="${EA_DROP:-/etc/systemd/system/eastation-bs.service.d/30-tpi.conf}"
SRV=eastation-bs
[ "$1" = ver ] || [ "$(id -u)" = 0 ] || { echo "Ejecútalo con sudo"; exit 1; }
case "$1" in
  poner)
    TXT="${2:-PRUEBA}"
    printf '%s' "$TXT" | LC_ALL=C grep -Eq '^[A-Za-z0-9 ./-]{1,10}$' || { echo "El texto: de 1 a 10 letras o números, sin acentos"; exit 1; }
    [ -x "$BIN" ] || { echo "No encuentro el motor en $BIN"; exit 1; }
    if [ ! -f "$BIN.antes-tpi" ]; then
      echo "Descargando el motor de prueba…"
      curl -fL --retry 3 -o "$BIN.nuevo" "https://github.com/$REPO/releases/download/motor-prueba-tpi/bluestation-bs-arm64" \
        || { rm -f "$BIN.nuevo"; echo "No está publicado: lanza antes la acción «Motor arm64 (prueba TPI)»"; exit 1; }
      chmod 755 "$BIN.nuevo"
      cp -p "$BIN" "$BIN.antes-tpi"
      mv "$BIN.nuevo" "$BIN"
    fi
    mkdir -p "$(dirname "$DROP")"
    printf '[Service]\nEnvironment="EA_TPI_TEXT=%s"\n' "$TXT" > "$DROP"
    systemctl daemon-reload; systemctl restart "$SRV"; sleep 8
    if systemctl is-active --quiet "$SRV"; then echo "Listo: la BTS emite «$TXT» como nombre del que habla"
    else echo "El motor no arranca: ejecuta «sudo sh $0 quitar»"; exit 1; fi ;;
  quitar)
    rm -f "$DROP"
    [ ! -f "$BIN.antes-tpi" ] || mv "$BIN.antes-tpi" "$BIN"
    systemctl daemon-reload; systemctl restart "$SRV"
    echo "Hecho: motor anterior restaurado" ;;
  ver) journalctl -u "$SRV" --no-pager -n 5000 | grep "SS-TPI" | tail -20 || echo "Sin envíos todavía" ;;
  *) sed -n '2,5p' "$0"; exit 1 ;;
esac
