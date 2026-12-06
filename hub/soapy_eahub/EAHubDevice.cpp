// EA Station Multi - módulo SoapySDR "eahub".
//
// Hace que el motor TETRA vea el SXceiver compartido por ea-sdrhub como si fuera
// el SXceiver de siempre (driver_key "sx"), para no tener que tocar el motor.
// Se abre con:   device = "driver=eahub"
//
// Licencia: MIT.
#include <SoapySDR/Device.hpp>
#include <SoapySDR/Formats.hpp>
#include <SoapySDR/Logger.hpp>
#include <SoapySDR/Registry.hpp>
#include <SoapySDR/Time.hpp>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstring>
#include <mutex>
#include <stdexcept>
#include <thread>

#include "../common/eahub_shm.h"

using namespace eahub;

namespace {

// Si el hub no da señales de vida en este tiempo, se considera caído.
constexpr int64_t HUB_DEAD_NS = 2000000000LL;

Shm* map_shm(bool quiet) {
    int fd = shm_open(SHM_NAME, O_RDWR, 0);
    if (fd < 0) {
        if (!quiet) SoapySDR::logf(SOAPY_SDR_ERROR, "eahub: no encuentro ea-sdrhub (%s): ¿está arrancado?", SHM_NAME);
        return nullptr;
    }
    void* p = mmap(nullptr, sizeof(Shm), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (p == MAP_FAILED) return nullptr;
    Shm* s = static_cast<Shm*>(p);
    if (s->magic != SHM_MAGIC || s->version != SHM_VERSION) {
        if (!quiet) SoapySDR::log(SOAPY_SDR_ERROR, "eahub: versión de ea-sdrhub distinta");
        munmap(p, sizeof(Shm));
        return nullptr;
    }
    return s;
}

bool hub_alive(const Shm* s) {
    return s && (now_ns() - s->hub_heartbeat_ns.load()) < HUB_DEAD_NS;
}

struct EAStream {
    int dir;
    bool active = false;
    int64_t pos = -1;  // RX: siguiente posición a leer. TX: siguiente posición a escribir sin hora.
};

class EAHubDevice : public SoapySDR::Device {
public:
    explicit EAHubDevice(Shm* s) : shm(s) {
        SoapySDR::logf(SOAPY_SDR_INFO, "eahub: conectado a ea-sdrhub (%.0f S/s, RX %.0f Hz, TX %.0f Hz)", shm->fs,
                       shm->rx_freq, shm->tx_freq);
        req_freq[0] = shm->tx_freq;
        req_freq[1] = shm->rx_freq;
    }
    ~EAHubDevice() override { munmap(shm, sizeof(Shm)); }

    // ---- identificación: el motor tiene que verlo como un SXceiver ----
    std::string getDriverKey() const override { return "sx"; }
    std::string getHardwareKey() const override { return "eahub"; }
    SoapySDR::Kwargs getHardwareInfo() const override {
        SoapySDR::Kwargs k;
        k["origin"] = "EA Station Multi ea-sdrhub";
        k["shared"] = "true";
        return k;
    }
    size_t getNumChannels(const int) const override { return 1; }
    bool getFullDuplex(const int, const size_t) const override { return true; }

    // ---- formatos y streams ----
    std::vector<std::string> getStreamFormats(const int, const size_t) const override {
        return {SOAPY_SDR_CF32, SOAPY_SDR_CS16};
    }
    std::string getNativeStreamFormat(const int, const size_t, double& fullScale) const override {
        fullScale = 1.0;
        return SOAPY_SDR_CF32;
    }

    SoapySDR::Stream* setupStream(const int direction, const std::string& format, const std::vector<size_t>& channels,
                                  const SoapySDR::Kwargs&) override {
        if (format != SOAPY_SDR_CF32 && format != SOAPY_SDR_CS16)
            throw std::runtime_error("eahub: formato no soportado " + format);
        if (channels.size() > 1 || (!channels.empty() && channels[0] != 0))
            throw std::runtime_error("eahub: solo hay un canal");
        auto* st = new EAStream();
        st->dir = direction;
        if (direction == SOAPY_SDR_RX) cs16_rx = (format == SOAPY_SDR_CS16);
        else cs16_tx = (format == SOAPY_SDR_CS16);
        return reinterpret_cast<SoapySDR::Stream*>(st);
    }
    void closeStream(SoapySDR::Stream* stream) override { delete reinterpret_cast<EAStream*>(stream); }
    size_t getStreamMTU(SoapySDR::Stream*) const override { return shm->block ? shm->block : 1024; }

    int activateStream(SoapySDR::Stream* stream, const int, const long long, const size_t) override {
        auto* st = reinterpret_cast<EAStream*>(stream);
        st->active = true;
        if (st->dir == SOAPY_SDR_RX) {
            // empezar por lo más reciente para no arrastrar retraso
            st->pos = shm->rx_count.load();
        } else {
            st->pos = shm->tx_commit.load() + 4 * int64_t(shm->block);
        }
        return 0;
    }
    int deactivateStream(SoapySDR::Stream* stream, const int, const long long) override {
        reinterpret_cast<EAStream*>(stream)->active = false;
        return 0;
    }

    int readStream(SoapySDR::Stream* stream, void* const* buffs, const size_t numElems, int& flags, long long& timeNs,
                   const long timeoutUs) override {
        auto* st = reinterpret_cast<EAStream*>(stream);
        if (!st->active) return SOAPY_SDR_STREAM_ERROR;
        shm->engine_heartbeat_ns.store(now_ns());
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::microseconds(std::max(timeoutUs, 1000L));
        int64_t avail = 0;
        for (;;) {
            int64_t rc = shm->rx_count.load(std::memory_order_acquire);
            if (rc - st->pos > RING_LEN - 4 * int64_t(shm->block)) {
                // el motor se ha quedado atrás más de lo que guarda el anillo
                shm->rx_overflows.fetch_add(1);
                st->pos = rc - int64_t(shm->block);
                flags = 0;
                return SOAPY_SDR_OVERFLOW;
            }
            avail = rc - st->pos;
            if (avail > 0) break;
            if (!hub_alive(shm)) return SOAPY_SDR_STREAM_ERROR;
            if (std::chrono::steady_clock::now() >= deadline) return SOAPY_SDR_TIMEOUT;
            std::this_thread::sleep_for(std::chrono::microseconds(200));
        }
        const size_t n = size_t(std::min<int64_t>(avail, int64_t(numElems)));
        if (cs16_rx) {
            int16_t* out = static_cast<int16_t*>(buffs[0]);
            for (size_t i = 0; i < n; i++) {
                const auto v = shm->rx[(st->pos + int64_t(i)) & RING_MASK];
                out[2 * i] = int16_t(std::lround(std::clamp(v.real(), -1.0f, 1.0f) * 32767.0f));
                out[2 * i + 1] = int16_t(std::lround(std::clamp(v.imag(), -1.0f, 1.0f) * 32767.0f));
            }
        } else {
            auto* out = static_cast<std::complex<float>*>(buffs[0]);
            const int64_t a = st->pos & RING_MASK;
            const size_t first = size_t(std::min<int64_t>(int64_t(n), RING_LEN - a));
            std::memcpy(out, &shm->rx[a], first * sizeof(std::complex<float>));
            if (first < n) std::memcpy(out + first, &shm->rx[0], (n - first) * sizeof(std::complex<float>));
        }
        timeNs = SoapySDR::ticksToTimeNs(st->pos, shm->fs);
        flags = SOAPY_SDR_HAS_TIME;
        st->pos += int64_t(n);
        return int(n);
    }

    int writeStream(SoapySDR::Stream* stream, const void* const* buffs, const size_t numElems, int& flags,
                    const long long timeNs, const long) override {
        auto* st = reinterpret_cast<EAStream*>(stream);
        if (!st->active) return SOAPY_SDR_STREAM_ERROR;
        if (!hub_alive(shm)) return SOAPY_SDR_STREAM_ERROR;
        int64_t pos = (flags & SOAPY_SDR_HAS_TIME) ? SoapySDR::timeNsToTicks(timeNs, shm->fs) : st->pos;
        const int64_t commit = shm->tx_commit.load(std::memory_order_acquire);
        size_t skip = 0;
        if (pos < commit) {
            // llega tarde: lo que ya salió se descarta
            skip = size_t(std::min<int64_t>(commit - pos, int64_t(numElems)));
            shm->tx_late_samples.fetch_add(int64_t(skip));
        }
        // no pisar lo que el hub aún no ha enviado una vuelta entera por delante
        const int64_t limit = commit + RING_LEN - 8 * int64_t(shm->block);
        size_t n = numElems;
        if (pos + int64_t(n) > limit) n = size_t(std::max<int64_t>(0, limit - pos));
        for (size_t i = skip; i < n; i++) {
            std::complex<float> v;
            if (cs16_tx) {
                const int16_t* in = static_cast<const int16_t*>(buffs[0]);
                v = {in[2 * i] / 32767.0f, in[2 * i + 1] / 32767.0f};
            } else {
                v = static_cast<const std::complex<float>*>(buffs[0])[i];
            }
            shm->tx[(pos + int64_t(i)) & RING_MASK] = v;
        }
        std::atomic_thread_fence(std::memory_order_release);
        st->pos = pos + int64_t(numElems);
        flags = 0;
        return int(numElems);
    }

    // ---- antenas ----
    std::vector<std::string> listAntennas(const int dir, const size_t) const override {
        return {dir == SOAPY_SDR_RX ? "RX" : "TX"};
    }
    void setAntenna(const int, const size_t, const std::string&) override {}
    std::string getAntenna(const int dir, const size_t) const override { return dir == SOAPY_SDR_RX ? "RX" : "TX"; }

    // ---- ganancias (se pasan al hub, que las aplica al SXceiver real) ----
    std::vector<std::string> listGains(const int dir, const size_t) const override {
        if (dir == SOAPY_SDR_RX) return {"LNA", "PGA"};
        return {"DAC", "MIXER"};
    }
    static int gidx(const int dir, std::string name) {
        std::transform(name.begin(), name.end(), name.begin(), ::toupper);
        if (dir == SOAPY_SDR_RX) {
            if (name == "LNA") return G_RX_LNA;
            if (name == "PGA") return G_RX_PGA;
        } else {
            if (name == "DAC") return G_TX_DAC;
            if (name == "MIXER") return G_TX_MIXER;
        }
        return -1;
    }
    void setGain(const int dir, const size_t, const std::string& name, const double value) override {
        int i = gidx(dir, name);
        if (i < 0) throw std::runtime_error("eahub: ganancia desconocida " + name);
        std::lock_guard<std::mutex> lk(mu);
        shm->gains[i] = value;
        shm->gains_seq.fetch_add(1, std::memory_order_release);
    }
    double getGain(const int dir, const size_t, const std::string& name) const override {
        int i = gidx(dir, name);
        return i < 0 ? 0.0 : shm->gains[i];
    }
    SoapySDR::Range getGainRange(const int dir, const size_t, const std::string& name) const override {
        int i = gidx(dir, name);
        if (i < 0) return SoapySDR::Range(0, 0);
        return SoapySDR::Range(shm->ranges[i].min, shm->ranges[i].max, shm->ranges[i].step);
    }
    void setGain(const int dir, const size_t ch, const double value) override {
        // ganancia global: se reparte como en el SXceiver (primero LNA/DAC)
        auto names = listGains(dir, ch);
        double rest = value;
        for (auto& n : names) {
            auto r = getGainRange(dir, ch, n);
            double g = std::clamp(rest, r.minimum(), r.maximum());
            setGain(dir, ch, n, g);
            rest -= g;
        }
    }

    // ---- frecuencia: la fija el hub; se guarda lo que pide el motor para avisar si no cuadra ----
    void setFrequency(const int dir, const size_t, const double frequency, const SoapySDR::Kwargs&) override {
        double real = dir == SOAPY_SDR_RX ? shm->rx_freq : shm->tx_freq;
        if (std::fabs(frequency - real) > 1000.0)
            SoapySDR::logf(SOAPY_SDR_WARNING,
                           "eahub: el motor pide %s %.0f Hz pero ea-sdrhub está en %.0f Hz (manda la del hub)",
                           dir == SOAPY_SDR_RX ? "RX" : "TX", frequency, real);
        req_freq[dir == SOAPY_SDR_RX ? 1 : 0] = frequency;
    }
    void setFrequency(const int dir, const size_t ch, const std::string&, const double frequency,
                      const SoapySDR::Kwargs& args) override {
        setFrequency(dir, ch, frequency, args);
    }
    double getFrequency(const int dir, const size_t) const override {
        return dir == SOAPY_SDR_RX ? shm->rx_freq : shm->tx_freq;
    }
    double getFrequency(const int dir, const size_t ch, const std::string&) const override {
        return getFrequency(dir, ch);
    }
    std::vector<std::string> listFrequencies(const int, const size_t) const override { return {"RF"}; }
    SoapySDR::RangeList getFrequencyRange(const int, const size_t) const override {
        return {SoapySDR::Range(400e6, 510e6)};
    }
    SoapySDR::RangeList getFrequencyRange(const int dir, const size_t ch, const std::string&) const override {
        return getFrequencyRange(dir, ch);
    }

    // ---- frecuencia de muestreo: fija, la del hub ----
    void setSampleRate(const int, const size_t, const double rate) override {
        if (std::fabs(rate - shm->fs) > 1.0)
            SoapySDR::logf(SOAPY_SDR_WARNING, "eahub: el motor pide %.0f S/s pero el hub va a %.0f S/s", rate, shm->fs);
    }
    double getSampleRate(const int, const size_t) const override { return shm->fs; }
    std::vector<double> listSampleRates(const int, const size_t) const override { return {shm->fs}; }
    SoapySDR::RangeList getSampleRateRange(const int, const size_t) const override {
        return {SoapySDR::Range(shm->fs, shm->fs)};
    }

    // ---- hora del "hardware" ----
    // Se devuelve el punto hasta el que el hub ya ha entregado TX al SDR: el motor
    // siempre escribe unos bloques por delante de esta hora, así que nunca llega tarde.
    bool hasHardwareTime(const std::string&) const override { return true; }
    long long getHardwareTime(const std::string&) const override {
        return SoapySDR::ticksToTimeNs(shm->tx_commit.load(std::memory_order_acquire), shm->fs);
    }
    void setHardwareTime(const long long, const std::string&) override {}

private:
    Shm* shm;
    std::mutex mu;
    bool cs16_rx = false, cs16_tx = false;
    double req_freq[2] = {0, 0};
};

SoapySDR::KwargsList find_eahub(const SoapySDR::Kwargs& args) {
    SoapySDR::KwargsList out;
    auto it = args.find("driver");
    if (it != args.end() && it->second != "eahub") return out;
    Shm* s = map_shm(true);
    if (!s) return out;
    bool alive = hub_alive(s);
    munmap(s, sizeof(Shm));
    if (!alive) return out;
    SoapySDR::Kwargs k;
    k["driver"] = "eahub";
    k["label"] = "EA Station Multi: SXceiver compartido (ea-sdrhub)";
    out.push_back(k);
    return out;
}

SoapySDR::Device* make_eahub(const SoapySDR::Kwargs&) {
    Shm* s = map_shm(false);
    if (!s) throw std::runtime_error("eahub: ea-sdrhub no está arrancado");
    if (!hub_alive(s)) {
        munmap(s, sizeof(Shm));
        throw std::runtime_error("eahub: ea-sdrhub no responde");
    }
    return new EAHubDevice(s);
}

}  // namespace

static SoapySDR::Registry register_eahub("eahub", &find_eahub, &make_eahub, SOAPY_SDR_ABI_VERSION);
