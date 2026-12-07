// EA Station Multi - piezas de DSP del hub: filtros FIR, diezmado, interpolación y NCO.
// Licencia: MIT.
#pragma once

#include <cmath>
#include <complex>
#include <vector>

namespace eahub {

using cf = std::complex<float>;

// Filtro paso bajo de ventana Blackman. fc y fs en Hz. Ganancia en continua = 1.
inline std::vector<float> lowpass(int ntaps, double fc, double fs) {
    std::vector<float> h(ntaps);
    const double m = (ntaps - 1) / 2.0;
    const double w = 2.0 * fc / fs;
    double sum = 0;
    for (int n = 0; n < ntaps; n++) {
        double x = n - m;
        double s = (x == 0.0) ? w : std::sin(M_PI * w * x) / (M_PI * x);
        double win = 0.42 - 0.5 * std::cos(2 * M_PI * n / (ntaps - 1)) + 0.08 * std::cos(4 * M_PI * n / (ntaps - 1));
        h[n] = float(s * win);
        sum += h[n];
    }
    for (auto& v : h) v = float(v / sum);
    return h;
}

// Espectro de potencia promediado (FFT radix-2 con ventana de Hann), en dBFS y centrado (fftshift).
class Spectrum {
public:
    explicit Spectrum(size_t n = 512) : N(n), win(n), acc(n, 0.0), buf(n) {
        double sw = 0;
        for (size_t i = 0; i < N; i++) {
            win[i] = float(0.5 - 0.5 * std::cos(2 * M_PI * i / N));
            sw += win[i];
        }
        norm = 1.0 / (sw * sw);
    }
    size_t size() const { return N; }
    // usa las primeras N muestras de x (si hay)
    void add(const cf* x, size_t len) {
        if (len < N) return;
        for (size_t i = 0; i < N; i++) buf[i] = x[i] * win[i];
        fft(buf);
        for (size_t i = 0; i < N; i++) acc[i] += double(std::norm(buf[i]));
        count++;
    }
    // vuelca 'bins' valores en dBFS (de -fs/2 a +fs/2) y reinicia la media
    bool take(std::vector<float>& out, size_t bins) {
        if (!count) return false;
        out.assign(bins, 0.0f);
        const size_t per = N / bins;
        for (size_t b = 0; b < bins; b++) {
            double s = 0;
            for (size_t k = 0; k < per; k++) s += acc[(b * per + k + N / 2) % N];
            out[b] = float(10.0 * std::log10(s / per / count * norm + 1e-15));
        }
        std::fill(acc.begin(), acc.end(), 0.0);
        count = 0;
        return true;
    }

private:
    static void fft(std::vector<cf>& a) {
        const size_t n = a.size();
        for (size_t i = 1, j = 0; i < n; i++) {
            size_t bit = n >> 1;
            for (; j & bit; bit >>= 1) j ^= bit;
            j ^= bit;
            if (i < j) std::swap(a[i], a[j]);
        }
        for (size_t len = 2; len <= n; len <<= 1) {
            const double ang = -2 * M_PI / double(len);
            const cf wl(float(std::cos(ang)), float(std::sin(ang)));
            for (size_t i = 0; i < n; i += len) {
                cf w(1, 0);
                for (size_t k = 0; k < len / 2; k++) {
                    cf u = a[i + k], v = a[i + k + len / 2] * w;
                    a[i + k] = u + v;
                    a[i + k + len / 2] = u - v;
                    w *= wl;
                }
            }
        }
    }
    size_t N;
    std::vector<float> win;
    std::vector<double> acc;
    std::vector<cf> buf;
    double norm = 1;
    long count = 0;
};

// Diezmador FIR: entra una muestra, sale una de cada M.
class FirDecim {
public:
    FirDecim(std::vector<float> taps, int decim) : h(std::move(taps)), M(decim), buf(2 * h.size()), pos(0), ph(0) {}
    // Devuelve true y deja la salida en out cuando toca.
    bool push(cf x, cf& out) {
        const size_t N = h.size();
        buf[pos] = x;
        buf[pos + N] = x;  // copia para leer el historial sin vueltas
        pos = (pos + 1) % N;
        if (++ph < M) return false;
        ph = 0;
        // la muestra más reciente está en pos-1; historial lineal en buf[pos .. pos+N)
        const cf* b = &buf[pos];
        float re = 0, im = 0;
        for (size_t k = 0; k < N; k++) {
            const float c = h[N - 1 - k];
            re += c * b[k].real();
            im += c * b[k].imag();
        }
        out = cf(re, im);
        return true;
    }
    size_t delay() const { return (h.size() - 1) / 2; }  // en muestras de entrada

private:
    std::vector<float> h;
    int M;
    std::vector<cf> buf;
    size_t pos;
    int ph;
};

// Interpolador FIR polifásico: entra una muestra, salen L.
class FirInterp {
public:
    FirInterp(std::vector<float> taps, int interp) : L(interp) {
        // repartir en L fases y dar ganancia L
        size_t per = (taps.size() + L - 1) / L;
        taps.resize(per * L, 0.0f);
        phases.assign(L, std::vector<float>(per));
        for (int p = 0; p < L; p++)
            for (size_t k = 0; k < per; k++) phases[p][k] = taps[k * L + p] * float(L);
        P = per;
        buf.assign(2 * P, cf(0, 0));
        pos = 0;
        ntaps = taps.size();
    }
    // out tiene que tener sitio para L muestras
    void push(cf x, cf* out) {
        buf[pos] = x;
        buf[pos + P] = x;
        pos = (pos + 1) % P;
        const cf* b = &buf[pos];  // b[P-1] es la más reciente
        for (int p = 0; p < L; p++) {
            const auto& hp = phases[p];
            float re = 0, im = 0;
            for (size_t k = 0; k < P; k++) {
                const float c = hp[k];
                re += c * b[P - 1 - k].real();
                im += c * b[P - 1 - k].imag();
            }
            out[p] = cf(re, im);
        }
    }
    size_t delay() const { return (ntaps - 1) / 2; }  // en muestras de salida

private:
    int L;
    size_t P, pos, ntaps;
    std::vector<std::vector<float>> phases;
    std::vector<cf> buf;
};

// Oscilador numérico (rotador) para desplazar en frecuencia.
class Nco {
public:
    Nco(double freq, double fs) : step(std::polar(1.0, 2 * M_PI * freq / fs)), ph(1.0, 0.0), cnt(0) {}
    cf next() {
        cf r(float(ph.real()), float(ph.imag()));
        ph *= step;
        if (++cnt >= 512) {  // corregir la deriva numérica
            cnt = 0;
            ph /= std::abs(ph);
        }
        return r;
    }

private:
    std::complex<double> step, ph;
    int cnt;
};

}  // namespace eahub
