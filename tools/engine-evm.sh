#!/bin/sh
# Arreglo del medidor de EVM del motor con varias portadoras en el mismo SDR (doble red).
# El medidor baja la portadora a 0 Hz pero no filtra las demás, así que la otra portadora
# cuenta como error (EVM ~30 % aunque la señal esté bien). Se añade un filtro paso bajo
# (±16 kHz) después de bajarla. Solo toca la medida del panel, no lo que se emite.
# Si el código del motor cambia y no encaja, avisa y se compila sin el arreglo.
# Uso: engine-evm.sh <carpeta del código de bost-flowstation>
D="${1:-.}"
F="$D/crates/tetra-entities/src/phy/components/soapy_dev.rs"
python3 - "$F" <<'PY' || echo "engine-evm: aviso, no se aplicó el arreglo del EVM" >&2
import sys
FN = r'''/// EA Station: low-pass (windowed sinc, Blackman) around one TETRA channel (±16 kHz), so that the
/// other carriers of a shared SDR do not count as EVM error. Drops the filter's edge samples.
fn ea_lowpass_channel(x: &[ComplexSample], sample_rate: RealSample) -> Vec<ComplexSample> {
    let taps = (((sample_rate / 3_000.0) as usize) | 1).clamp(31, 401);
    if x.len() <= taps * 2 {
        return x.to_vec();
    }
    let fc = 16_000.0 / sample_rate;
    let m = (taps - 1) as RealSample;
    let mut h: Vec<RealSample> = (0..taps)
        .map(|n| {
            let k = n as RealSample - m / 2.0;
            let sinc = if k == 0.0 { 2.0 * fc } else { (std::f32::consts::TAU * fc * k).sin() / (std::f32::consts::PI * k) };
            let t = std::f32::consts::TAU * n as RealSample / m;
            sinc * (0.42 - 0.5 * t.cos() + 0.08 * (2.0 * t).cos())
        })
        .collect();
    let sum: RealSample = h.iter().sum();
    for v in h.iter_mut() {
        *v /= sum;
    }
    (0..=x.len() - taps)
        .map(|i| {
            let mut acc = ComplexSample { re: 0.0, im: 0.0 };
            for (j, c) in h.iter().enumerate() {
                let s = x[i + j];
                acc.re += s.re * c;
                acc.im += s.im * c;
            }
            acc
        })
        .collect()
}
'''
p = sys.argv[1]; s = open(p).read()
old = """            mixed.push(*sample * osc);
            osc *= step;
        }
        mixed
    }"""
new = """            mixed.push(*sample * osc);
            osc *= step;
        }
        ea_lowpass_channel(&mixed, self.sample_rate)
    }"""
if "ea_lowpass_channel" in s: print("engine-evm: ya estaba"); sys.exit(0)
if s.count(old) != 1: print("engine-evm: el código del medidor ha cambiado", file=sys.stderr); sys.exit(1)
s = s.replace(old, new) + "\n" + FN
open(p, "w").write(s); print("engine-evm: filtro del EVM añadido")
PY
if [ -d "$D/.git" ]; then git -C "$D" update-index --assume-unchanged crates/tetra-entities/src/phy/components/soapy_dev.rs 2>/dev/null || true; fi
exit 0
