#!/usr/bin/python3
# Actualiza las listas de reflectores YSF/FCS y NXDN y la de servidores DMR (lo lanza un temporizador cada día).
# 1) Fuente oficial de G4KLX (hostfiles.refcheck.radio, en JSON), con la misma identificación que sus scripts.
# 2) Si no responde, las listas que publica Pi-Star (pistar.uk, sacadas de DVRef), convertidas al formato del gateway.
import json, os, re, sys, urllib.request

D = "/opt/eastation/dmr"
OFICIAL = "https://hostfiles.refcheck.radio/"
PISTAR = "https://www.pistar.uk/downloads/"


def get(url, agent):
    req = urllib.request.Request(url, headers={"User-Agent": agent})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def save(name, data):
    tmp = os.path.join(D, name + ".tmp")
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, os.path.join(D, name))


def ysf():
    err = "lista vacía"
    try:
        data = get(OFICIAL + "YSFHosts.json", "YSFGateway - G4KLX")
        if json.loads(data).get("reflectors"):
            save("YSFHosts.json", data)
            return "YSF: lista oficial"
    except Exception as e:
        err = str(e)
    # Pi-Star: designator;name;description;host;port;usuarios;
    txt = get(PISTAR + "YSF_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")
    refl = []
    for line in txt.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        p = line.split(";")
        if len(p) < 5 or not p[0].strip().isdigit() or not p[4].strip().isdigit():
            continue
        name = p[1].strip()
        country, _, short = name.partition("-")
        if not short:
            country, short = "", name
        refl.append({"designator": p[0].strip(), "country": country, "name": short, "use_xx_prefix": not country,
                     "user_count": re.sub(r"\D", "", p[5]) if len(p) > 5 and p[5].strip() else "0",
                     "description": p[2].strip() or None, "port": int(p[4]),
                     "ipv4": p[3].strip() or None, "ipv6": None})
    if not refl:
        raise RuntimeError("YSF: sin lista (" + err + ")")
    save("YSFHosts.json", json.dumps({"reflectors": refl}).encode())
    return f"YSF: {len(refl)} reflectores de Pi-Star (la oficial falló: {err})"


def nxdn():
    # lo propio del usuario siempre va en NXDNHosts-extra.txt (HostsFile2 del gateway)
    local = ""
    try:
        with open(os.path.join(D, "NXDNHosts-local.txt"), encoding="utf-8") as f:
            local = f.read()
    except OSError:
        pass
    msg = "NXDN: lista oficial"
    extra = ""
    try:
        data = get(OFICIAL + "NXDNHosts.json", "NXDNGateway - G4KLX")
        json.loads(data)
        save("NXDNHosts.json", data)
    except Exception as e:
        # Pi-Star: designator<TAB>host<TAB>port, el mismo formato que el fichero de texto del gateway
        txt = get(PISTAR + "NXDN_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")
        rows = [l for l in txt.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) >= 3]
        if not rows:
            raise RuntimeError("NXDN: sin lista (" + str(e) + ")")
        extra = "\n".join(rows) + "\n"
        msg = f"NXDN: {len(rows)} reflectores de Pi-Star (la oficial falló: {e})"
    save("NXDNHosts-extra.txt", (local.rstrip("\n") + "\n" if local.strip() else "").encode() + extra.encode())
    return msg


def dmr():
    # servidores DMR (TGIF, FreeDMR, DMR+, XLX…) para elegir en «Redes DMR adicionales»:
    # nombre<TAB>id<TAB>servidor<TAB>contraseña<TAB>puerto, el formato de Pi-Star
    txt = get(PISTAR + "DMR_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")
    rows = [l for l in txt.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) >= 5]
    if not rows:
        raise RuntimeError("DMR: lista vacía")
    save("DMR_Hosts.txt", ("\n".join(rows) + "\n").encode())
    return f"DMR: {len(rows)} servidores"


ok = True
for fn in (ysf, nxdn, dmr):
    try:
        print(fn())
    except Exception as e:
        ok = False
        print("ERROR", e)
for f in os.listdir(D):
    if f.endswith(".tmp"):
        os.remove(os.path.join(D, f))
sys.exit(0 if ok else 1)
