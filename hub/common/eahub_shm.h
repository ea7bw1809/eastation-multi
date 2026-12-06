// EA Station Multi - memoria compartida entre ea-sdrhub y el módulo SoapySDR "eahub".
//
// ea-sdrhub es el único programa que abre el SXceiver. Deja las muestras recibidas en un
// anillo (rx) numeradas por su posición absoluta, y recoge las muestras que el motor TETRA
// quiere transmitir de otro anillo (tx), también por posición absoluta. El módulo "eahub"
// hace que el motor vea todo esto como un SXceiver normal (driver_key "sx").
//
// Licencia: MIT (igual que el resto de EA Station Multi).
#pragma once

#include <atomic>
#include <complex>
#include <cstdint>
#include <ctime>

namespace eahub {

static constexpr const char* SHM_NAME = "/eahub";
static constexpr uint32_t SHM_MAGIC = 0x45414842;  // "EAHB"
static constexpr uint32_t SHM_VERSION = 1;

// 2^20 muestras = 1,75 s a 600 kS/s
static constexpr int64_t RING_LEN = 1 << 20;
static constexpr int64_t RING_MASK = RING_LEN - 1;

enum GainIdx { G_RX_LNA = 0, G_RX_PGA = 1, G_TX_DAC = 2, G_TX_MIXER = 3, G_COUNT = 4 };

struct GainRange {
    double min, max, step;
};

struct Shm {
    uint32_t magic;
    uint32_t version;
    double fs;           // muestras por segundo (RX = TX)
    double rx_freq;      // frecuencia central RX real del SDR (Hz)
    double tx_freq;      // frecuencia central TX real del SDR (Hz)
    uint32_t block;      // tamaño de bloque del hub
    uint32_t pad0;

    // Posición absoluta de la siguiente muestra RX que escribirá el hub
    // (las muestras [rx_count - RING_LEN, rx_count) están en el anillo).
    std::atomic<int64_t> rx_count;
    // Siguiente posición TX que el hub entregará al SDR. Lo que el motor escriba
    // por debajo de aquí llega tarde y se pierde.
    std::atomic<int64_t> tx_commit;
    // Latido del hub (CLOCK_MONOTONIC en ns); si se para, el módulo devuelve error.
    std::atomic<int64_t> hub_heartbeat_ns;
    // Latido del motor (lo escribe el módulo en cada lectura).
    std::atomic<int64_t> engine_heartbeat_ns;
    // Contadores para el panel
    std::atomic<int64_t> tx_late_samples;   // muestras TETRA que llegaron tarde
    std::atomic<int64_t> rx_overflows;      // veces que el motor se quedó atrás
    std::atomic<int64_t> dev_rx_errors;     // errores de lectura del SDR real
    std::atomic<int64_t> dev_tx_errors;     // errores de escritura del SDR real

    // Ganancias pedidas por el motor (dB). gains_seq cambia cuando hay que aplicarlas.
    std::atomic<uint32_t> gains_seq;
    uint32_t pad1;
    double gains[G_COUNT];
    GainRange ranges[G_COUNT];

    // Estado del canal DMR (lo rellena el hub; solo informativo)
    std::atomic<int32_t> dmr_tx_active;
    std::atomic<int32_t> dmr_rssi;
    std::atomic<int64_t> dmr_packets;

    alignas(64) std::complex<float> rx[RING_LEN];
    alignas(64) std::complex<float> tx[RING_LEN];
};

inline int64_t now_ns() {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return int64_t(ts.tv_sec) * 1000000000LL + ts.tv_nsec;
}

}  // namespace eahub
