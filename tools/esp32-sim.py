#!/usr/bin/env python3
"""Pantalla ESP32 simulada: se conecta a la estación por Wi-Fi (TCP) como lo haría la pantalla de
verdad y muestra cada comando que recibe. Sirve para probar el panel sin hardware.

    python3 esp32-sim.py 192.168.0.116            (puerto 7710 por defecto)
    python3 esp32-sim.py 192.168.0.116 7710 --send "EAS:ctl"
"""
import socket, sys, time

def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    host = args[0] if args else "127.0.0.1"
    port = int(args[1]) if len(args) > 1 else 7710
    send = sys.argv[sys.argv.index("--send") + 1] if "--send" in sys.argv else None
    while True:
        try:
            s = socket.create_connection((host, port), timeout=5); s.settimeout(None)
            print(f"[conectada a {host}:{port}]", flush=True)
            if send: s.sendall(send.encode() + b"\xff\xff\xff")
            buf = b""
            while True:
                d = s.recv(4096)
                if not d: break
                buf += d
                while b"\xff\xff\xff" in buf:
                    line, buf = buf.split(b"\xff\xff\xff", 1)
                    print(time.strftime("%H:%M:%S"), line.decode("latin-1"), flush=True)
            print("[la estación cerró la conexión]")
        except OSError as e:
            print("[sin conexión:", e, "] reintento en 3 s", flush=True)
        time.sleep(3)

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: pass
