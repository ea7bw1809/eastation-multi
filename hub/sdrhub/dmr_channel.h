// EA Station Multi - canal DMR dentro de la banda del SXceiver.
//
// Hace lo mismo que MMDVM-Multi para un canal: saca de la banda de 600 kS/s un canal estrecho,
// lo demodula en FM a 24 kS/s y se lo pasa a MMDVM-IQ (Driver=Multi) por UDP; y al revés,
// modula en FM lo que manda MMDVM-IQ y lo coloca en su sitio dentro de la banda de TX.
//
// El protocolo UDP es el de MMDVM-IQ (SDRMulti.cpp):
//   hub -> MMDVM-IQ: [u32 n=720][u32 rssi][720 x u8 control][720 x i16 muestra]
//   MMDVM-IQ -> hub: [u32 n][n x u8 control][n x i16 muestra]   (o 4 bytes a cero si no transmite)
//
// Licencia: MIT.
#pragma once

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <cstdint>
#include <cstring>
#include <deque>
#include <string>
#include <vector>

#include "dsp.h"

namespace eahub {

class DmrChannel {
public:
    static constexpr unsigned PKT_SAMPLES = 720;   // 30 ms a 24 kS/s
    static constexpr unsigned AUDIO_RATE = 24000;
    static constexpr uint8_t MARK_NONE = 0x00;

    struct Cfg {
        double fs = 600000;          // muestreo del SDR
        double rx_offset = 0;        // Hz respecto al centro RX del SDR
        double tx_offset = 0;        // Hz respecto al centro TX del SDR
        float level = 0.30f;         // amplitud de la portadora DMR en TX (0..1)
        int control_delay = -1;      // retardo de las marcas de slot (muestras de 24 kS/s); -1 = automático
        int tx_lead = 3600;          // muestras del SDR que el TX va por delante del RX en el hub
        std::string modem_addr = "127.0.0.1";
        int modem_port = 48100;      // donde escucha MMDVM-IQ
        int local_port = 48200;      // donde escucha el hub
    };

    explicit DmrChannel(const Cfg& c)
        : cfg(c),
          rx_nco(-c.rx_offset, c.fs),
          tx_nco(c.tx_offset, c.fs),
          dec1(lowpass(31, 40000, c.fs), 5),
          dec2(lowpass(81, 11000, c.fs / 5), 5),
          int1(lowpass(81, 11000, c.fs / 5), 5),
          int2(lowpass(31, 40000, c.fs), 5) {
        // retardo de ida y vuelta en muestras de audio: adelanto del TX + filtros
        const double gd = double(dec1.delay()) + double(dec2.delay()) * 5 + double(int1.delay()) * 5 + double(int2.delay());
        int d = cfg.control_delay >= 0 ? cfg.control_delay : int((cfg.tx_lead + gd) / 25.0 + 0.5) + 2;
        ctl_delay.assign(size_t(d), MARK_NONE);
        auto_delay = d;
        open_socket();
    }
    ~DmrChannel() {
        if (sock >= 0) close(sock);
    }

    int control_delay() const { return auto_delay; }
    bool tx_active() const { return tx_on; }
    int rssi() const { return last_rssi; }
    long tx_underruns() const { return underruns; }
    float level_dbfs() const { return last_dbfs; }
    long packets() const { return pkts; }
    bool modem_seen() const { return seen; }

    // Bloque RX del SDR (fs)
    void rx_block(const cf* x, size_t n) {
        cf a, b;
        for (size_t i = 0; i < n; i++) {
            if (!dec1.push(x[i] * rx_nco.next(), a)) continue;
            if (!dec2.push(a, b)) continue;
            audio_sample(b);
        }
        poll_replies();
    }

    // Bloque TX del SDR (fs): suma la señal DMR a out
    void tx_block(cf* out, size_t n) {
        cf up1[5];
        size_t k = 0;
        while (k < n) {
            // una muestra de audio por cada 25 del SDR
            if (sub == 0) {
                cf s(0, 0);
                uint8_t ctl = MARK_NONE;
                // colchón contra el jitter de MMDVM-IQ (sobre todo en la Pi 3B+ con varios canales):
                // no se empieza a emitir hasta tener PREBUF muestras; si la cola se vacía a mitad,
                // se mantiene la portadora con la última fase en vez de cortarla
                aclock++;
                if (!playing && txq.size() >= PREBUF) {
                    playing = true;
                    if (stopped_at && aclock - stopped_at < AUDIO_RATE / 2) underruns++;   // volvió enseguida: era un hueco
                }
                if (playing && !txq.empty()) {
                    auto t = txq.front();
                    txq.pop_front();
                    ctl = t.control;
                    phase += uint32_t(int32_t(t.sample) * FM_DEVIATION);
                    float ph = float(int32_t(phase)) * float(M_PI / 2147483648.0);
                    s = std::polar(cfg.level, ph);
                    tx_on = true;
                    if (idle > 0) underruns++;
                    idle = 0;
                } else if (playing && ++idle <= HOLD) {
                    float ph = float(int32_t(phase)) * float(M_PI / 2147483648.0);
                    s = std::polar(cfg.level, ph);           // hueco corto: sigue la portadora
                } else if (playing) {
                    playing = false;
                    tx_on = false;
                    stopped_at = aclock;
                    idle = 0;
                }
                ctl_delay.push_back(ctl);
                int1.push(s, up1);
                for (int j = 0; j < 5; j++) int2.push(up1[j], &up2buf[j * 5]);
            }
            out[k] += up2buf[sub] * tx_nco.next();
            sub = (sub + 1) % 25;
            k++;
        }
    }

private:
    static constexpr int32_t FM_DEVIATION = 550000;  // igual que MMDVM-IQ con el SXceiver
    static constexpr size_t PREBUF = AUDIO_RATE * 8 / 100;  // 80 ms de colchón en TX
    static constexpr int HOLD = int(AUDIO_RATE * 6 / 100);   // hasta 60 ms de hueco con la portadora puesta

    struct TxSample {
        int16_t sample;
        uint8_t control;
    };

    void open_socket() {
        sock = socket(AF_INET, SOCK_DGRAM, 0);
        if (sock < 0) return;
        int one = 1;
        setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
        sockaddr_in a{};
        a.sin_family = AF_INET;
        a.sin_port = htons(uint16_t(cfg.local_port));
        a.sin_addr.s_addr = inet_addr("127.0.0.1");
        if (bind(sock, reinterpret_cast<sockaddr*>(&a), sizeof(a)) < 0) {
            perror("ea-sdrhub: no puedo abrir el puerto DMR");
            close(sock);
            sock = -1;
            return;
        }
        // no bloqueante
        struct timeval tv{0, 0};
        setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        modem.sin_family = AF_INET;
        modem.sin_port = htons(uint16_t(cfg.modem_port));
        modem.sin_addr.s_addr = inet_addr(cfg.modem_addr.c_str());
    }

    void audio_sample(cf y) {
        // discriminador FM, misma escala que MMDVM-IQ: -pi..pi -> -4096..4096
        float d = std::arg(y * std::conj(prev));
        prev = y;
        d *= float(4096.0 / M_PI);
        float p = 100000000.0f * std::norm(y);
        rssi_acc += p > 65535.0f ? 65535.0f : p;
        pw_acc += double(std::norm(y));
        uint8_t ctl = ctl_delay.front();
        ctl_delay.pop_front();
        pkt_ctl[npkt] = ctl;
        pkt_smp[npkt] = int16_t(std::lround(std::max(-32767.0f, std::min(32767.0f, d))));
        if (++npkt == PKT_SAMPLES) send_packet();
    }

    void send_packet() {
        unsigned char buf[8 + PKT_SAMPLES * 3];
        uint32_t n = PKT_SAMPLES;
        uint32_t rssi = uint32_t(rssi_acc / PKT_SAMPLES);
        last_rssi = int(rssi);
        rssi_acc = 0;
        last_dbfs = float(10.0 * std::log10(pw_acc / PKT_SAMPLES + 1e-15));
        pw_acc = 0;
        std::memcpy(buf, &n, 4);
        std::memcpy(buf + 4, &rssi, 4);
        std::memcpy(buf + 8, pkt_ctl, PKT_SAMPLES);
        std::memcpy(buf + 8 + PKT_SAMPLES, pkt_smp, PKT_SAMPLES * 2);
        npkt = 0;
        if (sock >= 0)
            sendto(sock, buf, sizeof(buf), MSG_DONTWAIT, reinterpret_cast<sockaddr*>(&modem), sizeof(modem));
        pkts++;
    }

    void poll_replies() {
        if (sock < 0) return;
        unsigned char buf[4 + PKT_SAMPLES * 3 + 16];
        for (;;) {
            ssize_t r = recv(sock, buf, sizeof(buf), MSG_DONTWAIT);
            if (r <= 0) break;
            seen = true;
            if (r < 4) continue;
            uint32_t n;
            std::memcpy(&n, buf, 4);
            if (n == 0 || n > PKT_SAMPLES || size_t(r) < 4 + size_t(n) * 3) continue;
            for (uint32_t i = 0; i < n; i++) {
                TxSample t;
                t.control = buf[4 + i];
                std::memcpy(&t.sample, buf + 4 + n + i * 2, 2);
                txq.push_back(t);
            }
            // si se acumula demasiado (más de 0,5 s) es que algo va mal: tirar lo viejo
            while (txq.size() > AUDIO_RATE / 2) txq.pop_front();
        }
    }

    Cfg cfg;
    Nco rx_nco, tx_nco;
    FirDecim dec1, dec2;
    FirInterp int1, int2;
    cf prev{1, 0};
    std::deque<uint8_t> ctl_delay;
    std::deque<TxSample> txq;
    bool playing = false;
    uint64_t aclock = 0, stopped_at = 0;
    long underruns = 0;
    uint8_t pkt_ctl[PKT_SAMPLES];
    int16_t pkt_smp[PKT_SAMPLES];
    unsigned npkt = 0;
    double rssi_acc = 0;
    double pw_acc = 0;
    float last_dbfs = -150.0f;
    int last_rssi = 0;
    long pkts = 0;
    bool seen = false;
    uint32_t phase = 0;
    bool tx_on = false;
    int idle = 0;
    int sub = 0;
    cf up2buf[25];
    int auto_delay = 0;
    int sock = -1;
    sockaddr_in modem{};
};

}  // namespace eahub
