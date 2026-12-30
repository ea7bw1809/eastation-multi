#!/bin/sh
# Re-registro de los walkies cuando vuelve el enlace con el core tras una caída.
# El motor, al reconectar, solo vuelve a dar de alta a los walkies en el core: no avisa a los
# walkies, y algunos se quedan mostrando «local» hasta que se apagan. Con esto, si la variable
# EA_LU_ON_RECOVERY=1 (la pone el panel), pide a cada walkie registrado en esta red un
# D-LOCATION-UPDATE-COMMAND selectivo (el mismo que usa el motor en su recuperación), como mucho 32.
# Si el código del motor cambia y no encaja, avisa y se compila sin el arreglo.
# Uso: engine-lu.sh <carpeta del código de bost-flowstation>
D="${1:-.}"
F="$D/crates/tetra-entities/src/net_brew/entity.rs"
python3 - "$F" <<'PY' || echo "engine-lu: aviso, no se aplicó el re-registro tras caída" >&2
import sys
p = sys.argv[1]; s = open(p).read()
anchor = """                        tracing::info!(
                            "BrewEntity: backhaul reconnected — Brew subscriber resync only \\
                             (no mass D-LOCATION-UPDATE-COMMAND; soft-recovery window {}s)",
                            SOFT_RECOVERY_WINDOW_SECS
                        );
"""
add = """                        // EA Station: pedir a cada walkie de esta red que se vuelva a registrar
                        // (D-LOCATION-UPDATE-COMMAND selectivo), para que no se quede en «local».
                        if std::env::var("EA_LU_ON_RECOVERY").map(|v| v == "1").unwrap_or(false) {
                            let issis: Vec<u32> = self.subscriber_groups.keys().copied().take(32).collect();
                            tracing::info!("BrewEntity: EA Station — re-registering {} radios after backhaul outage", issis.len());
                            for issi in issis {
                                queue.push_back(SapMsg {
                                    sap: tetra_core::Sap::Control,
                                    src: TetraEntity::Brew,
                                    dest: TetraEntity::Mm,
                                    msg: SapMsgInner::MmRequestLocationUpdate { issi },
                                });
                            }
                        }
"""
if "EA_LU_ON_RECOVERY" in s: print("engine-lu: ya estaba"); sys.exit(0)
if s.count(anchor) != 1: print("engine-lu: el código de reconexión ha cambiado", file=sys.stderr); sys.exit(1)
s = s.replace(anchor, anchor + add)
open(p, "w").write(s); print("engine-lu: re-registro tras caída añadido")
PY
exit 0
