// EA Station Multi - ea-sdrhub
//
// Abre el SXceiver una sola vez y lo reparte:
//   * TETRA: el motor (bluestation-bs) lo usa a través del módulo SoapySDR "eahub", que lee y
//     escribe en la memoria compartida /dev/shm/eahub. Ve la banda completa de 600 kS/s.
//   * DMR: un canal que el hub extrae de la misma banda y que pasa a MMDVM-IQ (Driver=Multi).
//
// Uso: ea-sdrhub /etc/eastation/sdrhub.ini
// Licencia: MIT.
#include <SoapySDR/Device.hpp>
#include <SoapySDR/Errors.hpp>
#include <SoapySDR/Formats.hpp>
#include <SoapySDR/Time.hpp>

#include <fcntl.h>
#include <signal.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <new>
#include <sstream>
#include <string>
#include <vector>

#include "../common/eahub_shm.h"
#include "dmr_channel.h"

using namespace eahub;

static volatile sig_atomic_t g_stop = 0;
static void on_signal(int) { g_stop = 1; }

// ---------------------------------------------------------------- configuración (ini sencillo)
struct Ini {
    std::map<std::string, std::string> kv;  // "seccion.clave" -> valor
    bool load(const std::string& path) {
        std::ifstream f(path);
        if (!f) return false;
        std::string line, sec;
        while (std::getline(f, line)) {
            auto c = line.find_first_of("#;");
            if (c != std::string::npos) line.erase(c);
            auto trim = [](std::string s) {
                size_t a = s.find_first_not_of(" \t\r\n"), b = s.find_last_not_of(" \t\r\n");
                return a == std::string::npos ? std::string() : s.substr(a, b - a + 1);
            };
            line = trim(line);
            if (line.empty()) continue;
            if (line[0] == '[') {
                sec = trim(line.substr(1, line.find(']') - 1));
                continue;
            }
            auto e = line.find('=');
            if (e == std::string::npos) continue;
            kv[sec + "." + trim(line.substr(0, e))] = trim(line.substr(e + 1));
        }
        return true;
    }
    std::string s(const std::string& k, const std::string& d = "") const {
        auto it = kv.find(k);
        return it == kv.end() ? d : it->second;
    }
    double d(const std::string& k, double def) const {
        auto it = kv.find(k);
        return it == kv.end() || it->second.empty() ? def : std::stod(it->second);
    }
    long i(const std::string& k, long def) const { return long(d(k, double(def))); }
};

// ---------------------------------------------------------------- memoria compartida
static Shm* create_shm() {
    shm_unlink(SHM_NAME);
    int fd = shm_open(SHM_NAME, O_CREAT | O_RDWR, 0666);
    if (fd < 0) {
        perror("ea-sdrhub: shm_open");
        return nullptr;
    }
    fchmod(fd, 0666);
    if (ftruncate(fd, sizeof(Shm)) != 0) {
        perror("ea-sdrhub: ftruncate");
        close(fd);
        return nullptr;
    }
    void* p = mmap(nullptr, sizeof(Shm), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) {
        perror("ea-sdrhub: mmap");
        return nullptr;
    }
    std::memset(p, 0, sizeof(Shm));
    return new (p) Shm();
}

struct Chan {
    std::string name;
    std::unique_ptr<DmrChannel> ch;
};

// espectro de toda la banda del SXceiver (RX y TX) para el panel: /run/eastation/sdrhub-spec.json
static void write_spectrum(const std::string& path, Spectrum& rx, Spectrum& tx, double fs, double rxf, double txf) {
    if (path.empty()) return;
    std::vector<float> r, t;
    const bool hr = rx.take(r, 256), ht = tx.take(t, 256);
    if (!hr && !ht) return;
    std::string tmp = path + ".tmp";
    FILE* f = fopen(tmp.c_str(), "w");
    if (!f) return;
    fprintf(f, "{\"fs\":%.0f,\"rx_freq\":%.0f,\"tx_freq\":%.0f,\"rx\":[", fs, rxf, txf);
    for (size_t i = 0; i < r.size(); i++) fprintf(f, "%s%.1f", i ? "," : "", double(r[i]));
    fprintf(f, "],\"tx\":[");
    for (size_t i = 0; i < t.size(); i++) fprintf(f, "%s%.1f", i ? "," : "", double(t[i]));
    fprintf(f, "]}\n");
    fclose(f);
    rename(tmp.c_str(), path.c_str());
}

static void write_status(const std::string& path, const Shm* shm, const std::vector<Chan>& chans, double fs,
                         int64_t t_start, bool tetra_on) {
    if (path.empty()) return;
    std::string tmp = path + ".tmp";
    FILE* f = fopen(tmp.c_str(), "w");
    if (!f) return;
    const int64_t now = now_ns();
    const bool engine = (now - shm->engine_heartbeat_ns.load()) < 2000000000LL;
    fprintf(f,
            "{\"ok\":true,\"fs\":%.0f,\"rx_freq\":%.0f,\"tx_freq\":%.0f,\"uptime\":%lld,"
            "\"tetra\":%s,\"engine_connected\":%s,\"tx_late\":%lld,\"rx_overflows\":%lld,\"dev_rx_errors\":%lld,"
            "\"dev_tx_errors\":%lld",
            fs, shm->rx_freq, shm->tx_freq, (long long)((now - t_start) / 1000000000LL), tetra_on ? "true" : "false",
            engine ? "true" : "false",
            (long long)shm->tx_late_samples.load(), (long long)shm->rx_overflows.load(),
            (long long)shm->dev_rx_errors.load(), (long long)shm->dev_tx_errors.load());
    fprintf(f, ",\"channels\":[");
    for (size_t i = 0; i < chans.size(); i++) {
        const DmrChannel* d = chans[i].ch.get();
        fprintf(f, "%s{\"name\":\"%s\",\"modem\":%s,\"tx\":%s,\"rssi\":%d,\"level_dbfs\":%.1f,\"tx_gaps\":%ld,\"packets\":%ld,\"control_delay\":%d}",
                i ? "," : "", chans[i].name.c_str(), d->modem_seen() ? "true" : "false", d->tx_active() ? "true" : "false",
                d->rssi(), double(d->level_dbfs()), d->tx_underruns(), d->packets(), d->control_delay());
    }
    fprintf(f, "]");
    // compatibilidad: el primer canal también como "dmr"
    if (!chans.empty()) {
        const DmrChannel* d = chans[0].ch.get();
        fprintf(f, ",\"dmr\":{\"modem\":%s,\"tx\":%s,\"rssi\":%d}", d->modem_seen() ? "true" : "false",
                d->tx_active() ? "true" : "false", d->rssi());
    } else {
        fprintf(f, ",\"dmr\":null");
    }
    fprintf(f, "}\n");
    fclose(f);
    rename(tmp.c_str(), path.c_str());
}

int main(int argc, char** argv) {
    const std::string cfg_path = argc > 1 ? argv[1] : "/etc/eastation/sdrhub.ini";
    Ini ini;
    if (!ini.load(cfg_path)) {
        fprintf(stderr, "ea-sdrhub: no puedo leer %s\n", cfg_path.c_str());
        return 2;
    }
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);

    const std::string dev_args = ini.s("sdr.device", "driver=sx");
    const double fs = ini.d("sdr.sample_rate", 600000);
    const double ppm = ini.d("sdr.ppm", 0);
    const double rx_freq = ini.d("sdr.rx_freq", 0);
    const double tx_freq = ini.d("sdr.tx_freq", 0);
    const size_t block = size_t(ini.i("sdr.block", long(std::lround(fs * 1.5e-3))));
    const int lead_blocks = int(ini.i("sdr.tx_lead_blocks", 4));
    const float tetra_level = float(ini.d("tetra.level", 1.0));
    const bool tetra_on = ini.i("tetra.enabled", 1) != 0;
    const std::string status_path = ini.s("hub.status", "/run/eastation/sdrhub.json");
    const std::string spec_path = ini.s("hub.spectrum", "/run/eastation/sdrhub-spec.json");

    if (rx_freq <= 0 || tx_freq <= 0) {
        fprintf(stderr, "ea-sdrhub: faltan las frecuencias rx_freq/tx_freq en [sdr]\n");
        return 2;
    }

    // ------------------------------------------------ SDR real
    SoapySDR::Device* dev = nullptr;
    try {
        dev = SoapySDR::Device::make(dev_args);
    } catch (const std::exception& e) {
        fprintf(stderr, "ea-sdrhub: no puedo abrir el SDR (%s): %s\n", dev_args.c_str(), e.what());
        return 1;
    }
    if (!dev) {
        fprintf(stderr, "ea-sdrhub: no hay SDR con %s\n", dev_args.c_str());
        return 1;
    }
    const double corr = 1.0 + ppm * 1e-6;
    dev->setSampleRate(SOAPY_SDR_RX, 0, fs);
    dev->setSampleRate(SOAPY_SDR_TX, 0, fs);
    dev->setFrequency(SOAPY_SDR_RX, 0, rx_freq * corr);
    dev->setFrequency(SOAPY_SDR_TX, 0, tx_freq * corr);
    try {
        dev->setAntenna(SOAPY_SDR_RX, 0, ini.s("sdr.rx_antenna", "RX"));
        dev->setAntenna(SOAPY_SDR_TX, 0, ini.s("sdr.tx_antenna", "TX"));
    } catch (...) {
    }

    Shm* shm = create_shm();
    if (!shm) return 1;
    shm->magic = SHM_MAGIC;
    shm->version = SHM_VERSION;
    shm->fs = dev->getSampleRate(SOAPY_SDR_RX, 0);
    shm->rx_freq = rx_freq;
    shm->tx_freq = tx_freq;
    shm->block = uint32_t(block);

    // ganancias: nombres del SXceiver; valores iniciales del ini, luego manda el motor
    const char* gname[G_COUNT] = {"LNA", "PGA", "DAC", "MIXER"};
    const int gdir[G_COUNT] = {SOAPY_SDR_RX, SOAPY_SDR_RX, SOAPY_SDR_TX, SOAPY_SDR_TX};
    const double gdef[G_COUNT] = {ini.d("sdr.lna", 42), ini.d("sdr.pga", 16), ini.d("sdr.dac", 9), ini.d("sdr.mixer", 30)};
    for (int g = 0; g < G_COUNT; g++) {
        shm->gains[g] = gdef[g];
        try {
            auto r = dev->getGainRange(gdir[g], 0, gname[g]);
            shm->ranges[g] = {r.minimum(), r.maximum(), r.step()};
        } catch (...) {
            shm->ranges[g] = {0, 60, 1};
        }
    }
    auto apply_gains = [&]() {
        for (int g = 0; g < G_COUNT; g++) {
            try {
                dev->setGain(gdir[g], 0, gname[g], shm->gains[g]);
            } catch (const std::exception& e) {
                fprintf(stderr, "ea-sdrhub: ganancia %s: %s\n", gname[g], e.what());
            }
        }
    };
    apply_gains();
    uint32_t gains_seen = shm->gains_seq.load();

    SoapySDR::Kwargs sargs;
    sargs["period"] = std::to_string(block);
    SoapySDR::Stream* rxs = dev->setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32, {0}, sargs);
    SoapySDR::Stream* txs = dev->setupStream(SOAPY_SDR_TX, SOAPY_SDR_CF32, {0}, sargs);
    dev->activateStream(rxs);
    dev->activateStream(txs);

    // ------------------------------------------------ canales MMDVM
    // [chan1] .. [chan7]; por compatibilidad también vale una sección [dmr]
    std::vector<Chan> chans;
    std::vector<std::string> secs;
    for (int i = 1; i <= 7; i++) secs.push_back("chan" + std::to_string(i));
    secs.push_back("dmr");
    for (const auto& sec : secs) {
        if (ini.i(sec + ".enabled", 0) == 0) continue;
        DmrChannel::Cfg dc;
        dc.fs = shm->fs;
        dc.rx_offset = ini.d(sec + ".rx_freq", 0) - rx_freq;
        dc.tx_offset = ini.d(sec + ".tx_freq", 0) - tx_freq;
        dc.level = float(ini.d(sec + ".level", 0.30));
        dc.control_delay = int(ini.i(sec + ".control_delay", -1));
        dc.tx_lead = int(block) * lead_blocks;
        dc.modem_port = int(ini.i(sec + ".modem_port", 48100));
        dc.local_port = int(ini.i(sec + ".local_port", 48200));
        const double lim = shm->fs * 0.42;
        if (std::fabs(dc.rx_offset) > lim || std::fabs(dc.tx_offset) > lim) {
            fprintf(stderr,
                    "ea-sdrhub: el canal %s queda fuera de la banda del SXceiver (máx. ±%.0f kHz del centro)\n",
                    sec.c_str(), lim / 1000);
            return 2;
        }
        Chan c;
        c.name = ini.s(sec + ".name", sec);
        c.ch.reset(new DmrChannel(dc));
        fprintf(stderr, "ea-sdrhub: canal %s: RX %+.1f kHz, TX %+.1f kHz del centro, puertos %d/%d, retardo de marcas %d\n",
                c.name.c_str(), dc.rx_offset / 1000, dc.tx_offset / 1000, dc.local_port, dc.modem_port,
                c.ch->control_delay());
        chans.push_back(std::move(c));
    }
    if (!tetra_on && chans.empty()) {
        fprintf(stderr, "ea-sdrhub: no hay nada que hacer (ni TETRA ni canales)\n");
        return 2;
    }

    fprintf(stderr, "ea-sdrhub: en marcha. %.0f S/s, RX %.0f Hz, TX %.0f Hz, bloque %zu, TETRA %s, %zu canal(es) MMDVM\n",
            shm->fs, rx_freq, tx_freq, block, tetra_on ? "sí" : "no", chans.size());

    std::vector<cf> rxbuf(block), txbuf(block);
    const int64_t lead = int64_t(block) * lead_blocks;
    bool have_base = false;
    int64_t base = 0;        // ticks del SDR que corresponden a la posición 0
    int64_t rx_count = 0;    // siguiente posición RX
    int64_t tx_commit = 0;   // siguiente posición TX
    const int64_t t_start = now_ns();
    int64_t next_status = 0;
    int consecutive_errors = 0;
    Spectrum spec_rx(512), spec_tx(512);
    long blocks_seen = 0;

    while (!g_stop) {
        shm->hub_heartbeat_ns.store(now_ns());

        // ganancias pedidas por el motor
        uint32_t gs = shm->gains_seq.load(std::memory_order_acquire);
        if (gs != gains_seen) {
            gains_seen = gs;
            apply_gains();
        }

        void* rb[1] = {rxbuf.data()};
        int flags = 0;
        long long tns = 0;
        int n = dev->readStream(rxs, rb, rxbuf.size(), flags, tns, 200000);
        if (n < 0) {
            shm->dev_rx_errors.fetch_add(1);
            if (n == SOAPY_SDR_OVERFLOW) continue;
            if (++consecutive_errors > 50) {
                fprintf(stderr, "ea-sdrhub: el SDR no responde (%s), salgo\n", SoapySDR::errToStr(n));
                break;
            }
            continue;
        }
        consecutive_errors = 0;
        if (n == 0) continue;

        int64_t pos;
        if (flags & SOAPY_SDR_HAS_TIME) {
            const int64_t ticks = SoapySDR::timeNsToTicks(tns, shm->fs);
            if (!have_base) {
                base = ticks;
                have_base = true;
            }
            pos = ticks - base;
        } else {
            if (!have_base) {
                base = 0;
                have_base = true;
            }
            pos = rx_count;
        }
        // huecos y solapes
        if (pos > rx_count) {
            int64_t gap = std::min<int64_t>(pos - rx_count, RING_LEN / 2);
            for (int64_t k = 0; k < gap; k++) shm->rx[(pos - gap + k) & RING_MASK] = cf(0, 0);
        } else if (pos < rx_count) {
            int64_t skip = rx_count - pos;
            if (skip >= n) continue;
            std::memmove(rxbuf.data(), rxbuf.data() + skip, size_t(n - skip) * sizeof(cf));
            n -= int(skip);
            pos = rx_count;
        }
        for (int k = 0; k < n; k++) shm->rx[(pos + k) & RING_MASK] = rxbuf[size_t(k)];
        rx_count = pos + n;
        shm->rx_count.store(rx_count, std::memory_order_release);

        for (auto& c : chans) c.ch->rx_block(rxbuf.data(), size_t(n));
        const bool spec_now = (++blocks_seen % 8) == 0;      // ~80 FFT por segundo: poca CPU
        if (spec_now) spec_rx.add(rxbuf.data(), size_t(n));

        // TX: siempre "lead" muestras por delante de lo recibido
        if (tx_commit < rx_count) {
            // primer arranque, o el TX se ha quedado por detrás de la hora real: saltar
            tx_commit = rx_count + lead;
            shm->tx_commit.store(tx_commit, std::memory_order_release);
        }
        while (tx_commit < rx_count + lead) {
            std::atomic_thread_fence(std::memory_order_acquire);
            for (size_t k = 0; k < block; k++) {
                cf& slot = shm->tx[(tx_commit + int64_t(k)) & RING_MASK];
                txbuf[k] = tetra_on ? slot * tetra_level : cf(0, 0);
                slot = cf(0, 0);
            }
            for (auto& c : chans) c.ch->tx_block(txbuf.data(), block);
            // que la suma no sature el DAC
            for (auto& v : txbuf) {
                float m = std::abs(v);
                if (m > 1.0f) v /= m;
            }
            if (spec_now) spec_tx.add(txbuf.data(), block);
            int tflags = have_base ? SOAPY_SDR_HAS_TIME : 0;
            long long when = SoapySDR::ticksToTimeNs(tx_commit + base, shm->fs);
            size_t done = 0;
            while (done < block && !g_stop) {
                const void* tb2[1] = {txbuf.data() + done};
                int w = dev->writeStream(txs, tb2, block - done, tflags, when, 200000);
                if (w <= 0) {
                    shm->dev_tx_errors.fetch_add(1);
                    break;
                }
                done += size_t(w);
                tflags = 0;
            }
            tx_commit += int64_t(block);
            shm->tx_commit.store(tx_commit, std::memory_order_release);
        }

        const int64_t now = now_ns();
        if (now >= next_status) {
            next_status = now + 1000000000LL;
            write_status(status_path, shm, chans, shm->fs, t_start, tetra_on);
            write_spectrum(spec_path, spec_rx, spec_tx, shm->fs, rx_freq, tx_freq);
        }
    }

    fprintf(stderr, "ea-sdrhub: parando\n");
    dev->deactivateStream(rxs);
    dev->deactivateStream(txs);
    dev->closeStream(rxs);
    dev->closeStream(txs);
    SoapySDR::Device::unmake(dev);
    shm->hub_heartbeat_ns.store(0);
    munmap(shm, sizeof(Shm));
    shm_unlink(SHM_NAME);
    if (!status_path.empty()) unlink(status_path.c_str());
    if (!spec_path.empty()) unlink(spec_path.c_str());
    return 0;
}
