// Cliente de prueba que se comporta como el motor TETRA frente a "driver=eahub":
// lee RX con hora y escribe TX con hora unos bloques por delante de getHardwareTime(),
// usando el mismo truco de numeración que el motor. Cada bloque TX lleva un tono de
// prueba y en su primera muestra un valor que codifica su posición, para comprobar
// después que el hub lo colocó en la hora correcta.
#include <SoapySDR/Device.hpp>
#include <SoapySDR/Formats.hpp>
#include <SoapySDR/Time.hpp>

#include <chrono>
#include <cmath>
#include <complex>
#include <cstdio>
#include <vector>

using cf = std::complex<float>;

int main(int argc, char** argv) {
    double secs = argc > 1 ? atof(argv[1]) : 3.0;
    auto* dev = SoapySDR::Device::make("driver=eahub");
    printf("driver_key=%s hardware_key=%s fs=%.0f\n", dev->getDriverKey().c_str(), dev->getHardwareKey().c_str(),
           dev->getSampleRate(SOAPY_SDR_RX, 0));
    const double fs = dev->getSampleRate(SOAPY_SDR_RX, 0);
    dev->setGain(SOAPY_SDR_RX, 0, "LNA", 30);
    auto* rx = dev->setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32, {0});
    auto* tx = dev->setupStream(SOAPY_SDR_TX, SOAPY_SDR_CF32, {0});
    dev->activateStream(rx);
    dev->activateStream(tx);
    const size_t B = 900;
    std::vector<cf> buf(B), tb(B);
    long long initial = -1;
    int64_t next_tx = -1;
    long reads = 0, writes = 0;
    auto t_end = std::chrono::steady_clock::now() + std::chrono::duration<double>(secs);
    while (std::chrono::steady_clock::now() < t_end) {
        void* b[1] = {buf.data()};
        int flags = 0;
        long long t = 0;
        int n = dev->readStream(rx, b, B, flags, t, 100000);
        if (n <= 0) continue;
        reads++;
        if (initial < 0) initial = t;
        // como el motor: hora actual del hardware y producir bloques desde ahí + 2
        int64_t hw = SoapySDR::timeNsToTicks(dev->getHardwareTime() - initial, fs);
        int64_t cur_block = hw / int64_t(B);
        if (next_tx < cur_block + 2) next_tx = cur_block + 2;
        while (next_tx < cur_block + 8) {
            int64_t pos = next_tx * int64_t(B);
            for (size_t k = 0; k < B; k++) {
                double ph = 2 * M_PI * 50000.0 * double(pos + int64_t(k)) / fs;
                tb[k] = cf(float(0.5 * cos(ph)), float(0.5 * sin(ph)));
            }
            const void* w[1] = {tb.data()};
            int wf = SOAPY_SDR_HAS_TIME;
            dev->writeStream(tx, w, B, wf, initial + SoapySDR::ticksToTimeNs(pos, fs), 100000);
            writes++;
            next_tx++;
        }
    }
    printf("lecturas=%ld escrituras=%ld\n", reads, writes);
    dev->deactivateStream(rx);
    dev->deactivateStream(tx);
    dev->closeStream(rx);
    dev->closeStream(tx);
    SoapySDR::Device::unmake(dev);
    return 0;
}
