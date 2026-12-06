// SDR simulado para probar ea-sdrhub en un PC (NO se instala en la Raspberry).
//   driver=simsx
// * RX: genera muestras a ritmo real, con hora. Si existe SIMSX_RX_FILE (cf32), lo reproduce en bucle.
// * TX: guarda lo transmitido en SIMSX_TX_FILE (cf32) colocándolo según la hora de cada escritura.
#include <SoapySDR/Device.hpp>
#include <SoapySDR/Formats.hpp>
#include <SoapySDR/Registry.hpp>
#include <SoapySDR/Time.hpp>

#include <chrono>
#include <complex>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <thread>
#include <vector>

using cf = std::complex<float>;

class SimSx : public SoapySDR::Device {
public:
    SimSx() {
        const char* rf = getenv("SIMSX_RX_FILE");
        if (rf) {
            std::ifstream f(rf, std::ios::binary);
            f.seekg(0, std::ios::end);
            size_t n = size_t(f.tellg()) / sizeof(cf);
            f.seekg(0);
            rxsig.resize(n);
            f.read(reinterpret_cast<char*>(rxsig.data()), std::streamsize(n * sizeof(cf)));
        }
        const char* tf = getenv("SIMSX_TX_FILE");
        if (tf) txf = fopen(tf, "w+b");
        t0 = std::chrono::steady_clock::now();
    }
    ~SimSx() override {
        if (txf) fclose(txf);
    }
    std::string getDriverKey() const override { return "simsx"; }
    std::string getHardwareKey() const override { return "simsx"; }
    size_t getNumChannels(const int) const override { return 1; }
    std::vector<std::string> getStreamFormats(const int, const size_t) const override { return {SOAPY_SDR_CF32}; }
    std::string getNativeStreamFormat(const int, const size_t, double& fs) const override {
        fs = 1;
        return SOAPY_SDR_CF32;
    }
    SoapySDR::Stream* setupStream(const int dir, const std::string&, const std::vector<size_t>&,
                                  const SoapySDR::Kwargs&) override {
        return reinterpret_cast<SoapySDR::Stream*>(intptr_t(dir + 1));
    }
    void closeStream(SoapySDR::Stream*) override {}
    int activateStream(SoapySDR::Stream*, const int, const long long, const size_t) override { return 0; }
    int deactivateStream(SoapySDR::Stream*, const int, const long long) override { return 0; }

    int64_t now_ticks() const {
        auto d = std::chrono::steady_clock::now() - t0;
        return int64_t(std::chrono::duration<double>(d).count() * rate);
    }

    int readStream(SoapySDR::Stream*, void* const* buffs, const size_t n, int& flags, long long& timeNs,
                   const long) override {
        // esperar a que "lleguen" n muestras
        while (now_ticks() < rxpos + int64_t(n)) std::this_thread::sleep_for(std::chrono::microseconds(300));
        cf* out = static_cast<cf*>(buffs[0]);
        for (size_t i = 0; i < n; i++) {
            cf v(0, 0);
            if (!rxsig.empty()) v = rxsig[size_t((rxpos + int64_t(i)) % int64_t(rxsig.size()))];
            // ruido pequeño
            v += cf((rand() / float(RAND_MAX) - 0.5f) * 1e-4f, (rand() / float(RAND_MAX) - 0.5f) * 1e-4f);
            out[i] = v;
        }
        timeNs = SoapySDR::ticksToTimeNs(rxpos + 1000000, rate);  // hora que no empieza en 0
        flags = SOAPY_SDR_HAS_TIME;
        rxpos += int64_t(n);
        return int(n);
    }
    int writeStream(SoapySDR::Stream*, const void* const* buffs, const size_t n, int& flags, const long long timeNs,
                    const long) override {
        int64_t pos = (flags & SOAPY_SDR_HAS_TIME) ? SoapySDR::timeNsToTicks(timeNs, rate) - 1000000 : txpos;
        if (txf && pos >= 0) {
            fseek(txf, long(pos * int64_t(sizeof(cf))), SEEK_SET);
            fwrite(buffs[0], sizeof(cf), n, txf);
        }
        if (pos < now_ticks()) late += int64_t(n);
        txpos = pos + int64_t(n);
        return int(n);
    }
    void setSampleRate(const int, const size_t, const double r) override { rate = r; }
    double getSampleRate(const int, const size_t) const override { return rate; }
    void setFrequency(const int, const size_t, const double, const SoapySDR::Kwargs&) override {}
    double getFrequency(const int, const size_t) const override { return 433e6; }
    std::vector<std::string> listGains(const int d, const size_t) const override {
        if (d == SOAPY_SDR_RX) return {"LNA", "PGA"};
        return {"DAC", "MIXER"};
    }
    void setGain(const int, const size_t, const std::string& name, const double v) override {
        fprintf(stderr, "simsx: ganancia %s = %.1f\n", name.c_str(), v);
    }
    SoapySDR::Range getGainRange(const int, const size_t, const std::string&) const override {
        return SoapySDR::Range(0, 48, 6);
    }
    void setAntenna(const int, const size_t, const std::string&) override {}
    bool hasHardwareTime(const std::string&) const override { return true; }
    long long getHardwareTime(const std::string&) const override {
        return SoapySDR::ticksToTimeNs(now_ticks() + 1000000, rate);
    }

private:
    double rate = 600000;
    int64_t rxpos = 0, txpos = 0, late = 0;
    std::vector<cf> rxsig;
    FILE* txf = nullptr;
    std::chrono::steady_clock::time_point t0;
};

static SoapySDR::KwargsList find_sim(const SoapySDR::Kwargs& a) {
    auto it = a.find("driver");
    if (it == a.end() || it->second != "simsx") return {};
    SoapySDR::Kwargs k;
    k["driver"] = "simsx";
    return {k};
}
static SoapySDR::Device* make_sim(const SoapySDR::Kwargs&) { return new SimSx(); }
static SoapySDR::Registry reg("simsx", &find_sim, &make_sim, SOAPY_SDR_ABI_VERSION);
