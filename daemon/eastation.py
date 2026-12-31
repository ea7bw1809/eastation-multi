#!/usr/bin/env python3
"""
EA Station - daemon de control para estación base TETRA
2026

- Sigue el log (journald) del motor radio (BlueStation / Nexus-BS) y lo
  convierte en eventos: registros, llamadas de grupo, SDS, estado.
- Genera el config.toml del motor a partir de /etc/eastation/eastation.json
  y una plantilla (bluestation.toml.tpl).
- Sirve el panel web y una API REST + SSE (eventos en vivo).

Solo usa la librería estándar de Python (nada que instalar).
Modo demo:  python3 eastation.py --demo --port 8080 --web ../web
"""
import argparse, base64, hashlib, json, math, os, random, re, shutil, signal, subprocess
import threading, time, collections, socket, ssl, struct, sys, uuid
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

VERSION = "0.9.18"
ETC = "/etc/eastation"
MASK = "••••"
PROFILE_NET_KEYS = ("mcc", "mnc", "core_host", "core_port", "core_tls", "core_user", "core_pass")

# Plantilla para el diseño Nextion de EA8DLF (Tetra_JCT_Nextion_Display):
# page0 reposo · page1 voz · page3 emergencia · page4 SDS
NEXTION_EA8DLF = {
    "enabled": False, "port": "/dev/serial0", "baud": 9600, "refresh_secs": 5, "encoding": "latin-1",
    # serial: Nextion o pantalla ESP32 por cable · wifi: pantallas ESP32 que se conectan por TCP · both: las dos
    "transport": "serial", "tcp_port": 7710, "esp32": {"ssid": "", "password": "", "host": ""},
    "post_call_secs": 20, "sds_secs": 15, "emergency_secs": 25, "sds_line_chars": 30,
    "on_idle": ['page 0', 't_ip.txt="IP: {ip:.18}"', 't_temp.txt="{temp}°C"', 't_volt.txt="{volt}"',
                't_hora.txt="{time}"', 't_fecha.txt="{date}"', 't_mcc.txt="{net_line:.30}"',
                't_hist1.txt="{hist1:.50}"', 't_hist2.txt="{hist2:.50}"'],
    "on_call_start": ['page 1', 't_freq.txt="{freq_line:.45}"', 't_main.txt="{callsign}  {name:.22}"',
                      't_pais.txt="{pais:.20}"', 't_provincia.txt="{region:.25}"', 't_tipo.txt="{tipo:.25}"',
                      't_mcc_p1.txt="{net_line:.30}"', 't_tg.txt="TG: {gssi}"',
                      't_log1.txt="{log1:.50}"', 't_log2.txt="{log2:.50}"', 't_log3.txt="{log3:.50}"',
                      't_log4.txt="{log4:.50}"', 't_log5.txt="{log5:.50}"'],
    "on_call_tick": ['t_hora.txt="{time_s}  {elapsed} s  {temp}°C"'],
    "on_call_end": ['t_tipo.txt="Fin · {dur} s"', 't_log1.txt="{log1:.50}"', 't_log2.txt="{log2:.50}"',
                    't_log3.txt="{log3:.50}"', 't_log4.txt="{log4:.50}"', 't_log5.txt="{log5:.50}"'],
    "on_sds": ['page 4', 't_sfreq.txt="{freq_line:.45}"', 't_sds.txt="{callsign}  {name:.22}"',
               't_hora.txt="{date} {time}"', 't_smg.txt="{sds1}"', 't_smg2.txt="{sds2}"', 't_smg3.txt="{sds3}"',
               't_smg4.txt="{sds4}"', 't_smg5.txt="{sds5}"'],
    "on_emergency": ['page 3', 't_emerg_call.txt="{callsign} {name:.22}"', 't_emerg_issi.txt="ISSI: {issi}"',
                     't_emerg_tg.txt="TG: {dst}"', 't_emerg_gps.txt="GPS: --"', 't_ecalle.txt=""',
                     't_epob.txt="{region:.40}"', 't_emerg_hora.txt="{date} {time_s}"'],
    "on_register": [],
}
# Plantilla para el diseño propio «EA Station 480×320» (NX4832K035 y similares, carpeta nextion/ del repositorio):
# page0 reposo · page1 voz · page3 emergencia · page4 SDS. Las banderas van dentro del .tft (imágenes 0-84).
NX_FLAGS = ("es pt ad fr it de gb ie nl be lu ch at pl cz sk hu ro bg gr hr si rs ba me mk al dk no se fi is ee lv lt ua by "
            "ru tr cy mt mc sm us ca mx gt sv hn ni cr pa cu do pr ve co ec pe bo cl ar uy py br au nz jp kr cn tw ph th "
            "my id in za ma dz tn eg il ae sa").split()
NEXTION_EA480 = dict(NEXTION_EA8DLF, **{
    "on_idle": ['page 0', 't_hora.txt="{time}"', 't_fecha.txt="{date}"', 't_ip.txt="IP {ip:.18}"', 't_mcc.txt="{net_line:.30}"',
                't_temp.txt="{temp}°C"', 't_volt.txt="{volt}"', 't_hist1.txt="{hist1:.48}"', 't_hist2.txt="{hist2:.48}"'],
    "on_call_start": ['page 1', 't_freq.txt="{freq_line:.38}"', 't_ip.txt="IP {ip:.18}"', 't_main.txt="{callsign}  {name:.18}"',
                      'p_flag.pic={flag_pic}', 't_pais.txt="{pais:.18}"', 't_provincia.txt="{region:.28}"', 't_tg.txt="TG: {gssi:.12}"',
                      't_tipo.txt="{tipo:.24}"', 't_mcc_p1.txt="{net_line:.24}"', 't_log1.txt="{log1:.48}"', 't_log2.txt="{log2:.48}"',
                      't_log3.txt="{log3:.48}"', 't_log4.txt="{log4:.48}"', 't_log5.txt="{log5:.48}"'],
    "on_call_tick": ['t_hora.txt="{time_s}  {elapsed} s  {temp}°C"'],
    "on_sds": ['page 4', 't_sfreq.txt="{freq_line:.50}"', 't_sds.txt="{callsign}  {name:.18}"', 'p_flag.pic={flag_pic}',
               't_hora.txt="{date} {time}"', 't_smg.txt="{sds1}"', 't_smg2.txt="{sds2}"', 't_smg3.txt="{sds3}"',
               't_smg4.txt="{sds4}"', 't_smg5.txt="{sds5}"'],
    "on_emergency": ['page 3', 't_emerg_call.txt="{callsign} {name:.18}"', 'p_flag.pic={flag_pic}', 't_emerg_issi.txt="ISSI: {issi}"',
                     't_emerg_tg.txt="TG: {dst:.12}"', 't_emerg_gps.txt="GPS: --"', 't_ecalle.txt=""',
                     't_epob.txt="{region:.40}"', 't_emerg_hora.txt="{date} {time_s}"'],
})
# Versión 3,2" (400×240: NX4024T032 / NX4024K032): mismos objetos, 3 líneas de últimos pases
NEXTION_EA400 = dict(NEXTION_EA480, **{
    "sds_line_chars": 40,
    "on_call_start": [c for c in NEXTION_EA480["on_call_start"] if not c.startswith(("t_log4", "t_log5"))],
    "on_call_end": ['t_tipo.txt="Fin · {dur} s"', 't_log1.txt="{log1:.44}"', 't_log2.txt="{log2:.44}"', 't_log3.txt="{log3:.44}"'],
})
NX_EVENTS = ("on_idle", "on_call_start", "on_call_tick", "on_call_end", "on_sds", "on_emergency", "on_register")

# Prefijos de indicativo -> país (el más largo gana)
PREFIJOS = {"EA": "España", "EB": "España", "EC": "España", "ED": "España", "EE": "España", "EF": "España",
    "EG": "España", "EH": "España", "AM": "España", "AN": "España", "AO": "España", "CT": "Portugal", "CS": "Portugal",
    "CR": "Portugal", "CU": "Azores", "F": "Francia", "TM": "Francia", "I": "Italia", "IZ": "Italia", "IK": "Italia",
    "DL": "Alemania", "DA": "Alemania", "DB": "Alemania", "DC": "Alemania", "DD": "Alemania", "DF": "Alemania",
    "DG": "Alemania", "DH": "Alemania", "DJ": "Alemania", "DK": "Alemania", "DM": "Alemania", "DO": "Alemania",
    "G": "Inglaterra", "M": "Inglaterra", "2E": "Inglaterra", "GM": "Escocia", "MM": "Escocia", "GW": "Gales",
    "MW": "Gales", "GI": "Irlanda del Norte", "EI": "Irlanda", "ON": "Bélgica", "PA": "Países Bajos", "PD": "Países Bajos",
    "PE": "Países Bajos", "PH": "Países Bajos", "HB9": "Suiza", "OE": "Austria", "SP": "Polonia", "SQ": "Polonia",
    "SO": "Polonia", "OK": "Chequia", "OL": "Chequia", "OM": "Eslovaquia", "YO": "Rumanía", "LZ": "Bulgaria",
    "SV": "Grecia", "9A": "Croacia", "S5": "Eslovenia", "HA": "Hungría", "HG": "Hungría", "OZ": "Dinamarca",
    "SM": "Suecia", "SA": "Suecia", "LA": "Noruega", "LB": "Noruega", "OH": "Finlandia", "LY": "Lituania",
    "YL": "Letonia", "ES": "Estonia", "UR": "Ucrania", "UT": "Ucrania", "LX": "Luxemburgo", "3A": "Mónaco",
    "C3": "Andorra", "ZB": "Gibraltar", "9H": "Malta", "TA": "Turquía", "4X": "Israel", "CN": "Marruecos",
    "K": "EE. UU.", "W": "EE. UU.", "N": "EE. UU.", "AA": "EE. UU.", "AB": "EE. UU.", "AC": "EE. UU.",
    "AD": "EE. UU.", "AE": "EE. UU.", "AF": "EE. UU.", "AG": "EE. UU.", "AI": "EE. UU.", "AJ": "EE. UU.", "AK": "EE. UU.",
    "VE": "Canadá", "VA": "Canadá", "XE": "México", "LU": "Argentina", "PY": "Brasil", "PU": "Brasil",
    "CE": "Chile", "CX": "Uruguay", "HK": "Colombia", "YV": "Venezuela", "OA": "Perú", "CO": "Cuba", "VK": "Australia",
    "ZL": "Nueva Zelanda", "JA": "Japón", "ZS": "Sudáfrica"}
ZONAS_EA = {"1": "Noroeste", "2": "Norte", "3": "Cataluña", "4": "Centro", "5": "Levante",
            "6": "Baleares", "7": "Andalucía", "8": "Canarias", "9": "Ceuta y Melilla"}

def pais_de(cs):
    cs = str(cs or "").upper()
    for n in (3, 2, 1):
        if cs[:n] in PREFIJOS: return PREFIJOS[cs[:n]]
    return ""

def zona_de(cs):
    cs = str(cs or "").upper(); m = re.match(r"^(?:E[A-H]|A[M-O])(\d)", cs)
    return ZONAS_EA.get(m.group(1), "") if m else ""

# ----------------------------------------------------------------- países
# iso2, nombre en español, nombres en inglés (los de RadioID), prefijos de DMR ID (MCC)
PAISES = [
    ("es", "España", ("Spain",), (214,)), ("pt", "Portugal", ("Portugal",), (268,)),
    ("fr", "Francia", ("France",), (208,)), ("it", "Italia", ("Italy",), (222,)),
    ("de", "Alemania", ("Germany",), (262, 263, 264, 265)), ("gb", "Reino Unido", ("United Kingdom", "England", "Scotland", "Wales", "Northern Ireland"), (234, 235)),
    ("ie", "Irlanda", ("Ireland",), (272,)), ("be", "Bélgica", ("Belgium",), (206,)),
    ("nl", "Países Bajos", ("Netherlands", "The Netherlands"), (204,)), ("lu", "Luxemburgo", ("Luxembourg",), (270,)),
    ("ch", "Suiza", ("Switzerland",), (228,)), ("at", "Austria", ("Austria",), (232,)),
    ("pl", "Polonia", ("Poland",), (260,)), ("cz", "Chequia", ("Czech Republic", "Czechia"), (230,)),
    ("sk", "Eslovaquia", ("Slovakia", "Slovak Republic"), (231,)), ("hu", "Hungría", ("Hungary",), (216,)),
    ("ro", "Rumanía", ("Romania",), (226,)), ("bg", "Bulgaria", ("Bulgaria",), (284,)),
    ("gr", "Grecia", ("Greece",), (202,)), ("hr", "Croacia", ("Croatia",), (219,)),
    ("si", "Eslovenia", ("Slovenia",), (293,)), ("rs", "Serbia", ("Serbia",), (220,)),
    ("ba", "Bosnia y Herzegovina", ("Bosnia and Herzegovina", "Bosnia and Hercegovina"), (218,)),
    ("me", "Montenegro", ("Montenegro",), (297,)), ("mk", "Macedonia del Norte", ("North Macedonia", "Macedonia"), (294,)),
    ("al", "Albania", ("Albania",), (276,)), ("cy", "Chipre", ("Cyprus",), (280,)),
    ("mt", "Malta", ("Malta",), (278,)), ("dk", "Dinamarca", ("Denmark",), (238,)),
    ("se", "Suecia", ("Sweden",), (240,)), ("no", "Noruega", ("Norway",), (242,)),
    ("fi", "Finlandia", ("Finland",), (244,)), ("is", "Islandia", ("Iceland",), (274,)),
    ("ee", "Estonia", ("Estonia",), (248,)), ("lv", "Letonia", ("Latvia",), (247,)),
    ("lt", "Lituania", ("Lithuania",), (246,)), ("ua", "Ucrania", ("Ukraine",), (255,)),
    ("by", "Bielorrusia", ("Belarus",), (257,)), ("md", "Moldavia", ("Moldova",), (259,)),
    ("ru", "Rusia", ("Russia", "Russian Federation"), (250,)), ("tr", "Turquía", ("Turkey", "Türkiye"), (286,)),
    ("ad", "Andorra", ("Andorra",), (213,)), ("mc", "Mónaco", ("Monaco",), (212,)),
    ("sm", "San Marino", ("San Marino",), (292,)), ("va", "Vaticano", ("Vatican", "Vatican City"), (225,)),
    ("gi", "Gibraltar", ("Gibraltar",), (266,)), ("li", "Liechtenstein", ("Liechtenstein",), (295,)),
    ("fo", "Islas Feroe", ("Faroe Islands",), (288,)), ("il", "Israel", ("Israel",), (425,)),
    ("ma", "Marruecos", ("Morocco",), (604,)), ("dz", "Argelia", ("Algeria",), (603,)),
    ("tn", "Túnez", ("Tunisia",), (605,)), ("eg", "Egipto", ("Egypt",), (602,)),
    ("za", "Sudáfrica", ("South Africa",), (655,)), ("us", "EE. UU.", ("United States",), (310, 311, 312, 313, 314, 315, 316, 317, 318, 319)),
    ("ca", "Canadá", ("Canada",), (302,)), ("mx", "México", ("Mexico",), (334,)),
    ("ar", "Argentina", ("Argentina", "Argentina Republic"), (722,)), ("br", "Brasil", ("Brazil",), (724,)),
    ("cl", "Chile", ("Chile",), (730,)), ("uy", "Uruguay", ("Uruguay",), (748,)),
    ("py", "Paraguay", ("Paraguay",), (744,)), ("bo", "Bolivia", ("Bolivia",), (736,)),
    ("pe", "Perú", ("Peru",), (716,)), ("ec", "Ecuador", ("Ecuador",), (740,)),
    ("co", "Colombia", ("Colombia",), (732,)), ("ve", "Venezuela", ("Venezuela",), (734,)),
    ("cu", "Cuba", ("Cuba",), (368,)), ("do", "República Dominicana", ("Dominican Republic",), (370,)),
    ("pr", "Puerto Rico", ("Puerto Rico",), (330,)), ("cr", "Costa Rica", ("Costa Rica",), (712,)),
    ("pa", "Panamá", ("Panama",), (714,)), ("gt", "Guatemala", ("Guatemala",), (704,)),
    ("sv", "El Salvador", ("El Salvador",), (706,)), ("hn", "Honduras", ("Honduras",), (708,)),
    ("ni", "Nicaragua", ("Nicaragua",), (710,)), ("au", "Australia", ("Australia",), (505,)),
    ("nz", "Nueva Zelanda", ("New Zealand",), (530,)), ("jp", "Japón", ("Japan",), (440, 441)),
    ("kr", "Corea del Sur", ("Korea", "South Korea", "Korea Republic of"), (450,)), ("cn", "China", ("China",), (460,)),
    ("tw", "Taiwán", ("Taiwan",), (466,)), ("hk", "Hong Kong", ("Hong Kong",), (454,)),
    ("in", "India", ("India",), (404, 405)), ("th", "Tailandia", ("Thailand",), (520,)),
    ("my", "Malasia", ("Malaysia",), (502,)), ("sg", "Singapur", ("Singapore",), (525,)),
    ("id", "Indonesia", ("Indonesia",), (510,)), ("ph", "Filipinas", ("Philippines",), (515,)),
    ("ae", "Emiratos Árabes", ("United Arab Emirates",), (424,)), ("sa", "Arabia Saudí", ("Saudi Arabia",), (420,)),
]
PAIS_ISO = {iso: es for iso, es, _, _ in PAISES}
PAIS_EN = {en.lower(): iso for iso, _, ens, _ in PAISES for en in ens}
PAIS_ES = {es.lower(): iso for iso, es, _, _ in PAISES}
PAIS_ES.update({"inglaterra": "gb", "escocia": "gb", "gales": "gb", "irlanda del norte": "gb", "azores": "pt"})
PAIS_MCC = {m: iso for iso, _, _, ms in PAISES for m in ms}

def iso_de_issi(issi):
    """País por el prefijo del DMR ID (7 dígitos, o 9 con sufijo de equipo)."""
    s = str(issi or "")
    return PAIS_MCC.get(int(s[:3])) if s.isdigit() and len(s) in (7, 8, 9) else None

# ----------------------------------------------------------------- RadioID
class RadioID:
    """Base de datos de DMR ID (RadioID u otra fuente CSV) en SQLite.
    Se descarga en segundo plano cada `refresh_hours`; las búsquedas no tocan internet."""
    COLS = ("callsign", "first", "last", "city", "state", "country")

    def __init__(self, cfg, path):
        self.cfg = cfg; self.path = path; self.lock = threading.Lock(); self.db = None
        self.cache = {}; self.busy = False; self.status = "sin datos"; self.count = 0
        self.kick = threading.Event()
        self.open()

    @property
    def c(self): return self.cfg.data["radioid"]

    def open(self):
        import sqlite3
        with self.lock:
            if self.db: self.db.close(); self.db = None
            self.cache = {}
            if os.path.isfile(self.path):
                try:
                    self.db = sqlite3.connect(self.path, check_same_thread=False)
                    self.count = self.db.execute("SELECT COUNT(*) FROM users").fetchone()[0]
                    self.status = "lista"
                except Exception as e:
                    self.db = None; self.status = "error al abrir: " + str(e)

    def info(self):
        try: upd = os.path.getmtime(self.path)
        except OSError: upd = None
        return {"enabled": bool(self.c.get("enabled")), "url": self.c.get("url", ""),
                "refresh_hours": self.c.get("refresh_hours"), "count": self.count,
                "updated": upd, "status": "actualizando…" if self.busy else self.status}

    def lookup(self, issi):
        s = str(issi or "")
        if not s.isdigit() or not self.c.get("enabled"): return None
        with self.lock:
            if s in self.cache: return self.cache[s]
            if not self.db: return None
            r = None
            for k in ([s, s[:7]] if len(s) > 7 else [s]):     # 9 dígitos = DMR ID + nº de equipo
                row = self.db.execute("SELECT callsign,first,last,city,state,country FROM users WHERE id=?",
                                      (int(k),)).fetchone()
                if row: r = dict(zip(self.COLS, row)); break
            if len(self.cache) > 4000: self.cache.clear()
            self.cache[s] = r
            return r

    def lookup_cs(self, cs):
        """Busca por indicativo (YSF y NXDN no llevan DMR ID)."""
        cs = re.sub(r"[^A-Z0-9]", "", str(cs or "").upper().split("-")[0].split("/")[0])
        if not cs or not self.c.get("enabled"): return None
        key = "cs:" + cs
        with self.lock:
            if key in self.cache: return self.cache[key]
            if not self.db: return None
            if not getattr(self, "_cs_index", False):
                try: self.db.execute("CREATE INDEX IF NOT EXISTS users_cs ON users(callsign)"); self.db.commit()
                except Exception: pass
                self._cs_index = True
            row = self.db.execute("SELECT callsign,first,last,city,state,country FROM users WHERE callsign=? LIMIT 1",
                                  (cs,)).fetchone()
            r = dict(zip(self.COLS, row)) if row else None
            if len(self.cache) > 4000: self.cache.clear()
            self.cache[key] = r
            return r

    def update(self):
        """Descarga el CSV y reconstruye la base de datos (fichero nuevo + cambio atómico)."""
        import csv, io, sqlite3, urllib.request
        if self.busy: return False, "ya se está actualizando"
        self.busy = True
        tmp_csv, tmp_db = "/tmp/eastation-radioid.csv", self.path + ".part"   # el CSV va a /tmp (RAM), no a la SD
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            req = urllib.request.Request(self.c["url"], headers={"User-Agent": "EAStation/" + VERSION})
            h = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp_csv, "wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk: break
                    f.write(chunk); h.update(chunk)
            hfile = self.path + ".sha256"
            try: same = os.path.isfile(self.path) and open(hfile).read().strip() == h.hexdigest()
            except OSError: same = False
            if same:                              # la lista no ha cambiado: no reescribir la SD
                os.utime(self.path, None); self.status = "lista (sin cambios)"
                return True, "sin cambios"
            if os.path.exists(tmp_db): os.remove(tmp_db)
            db = sqlite3.connect(tmp_db)
            db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, callsign TEXT, first TEXT, last TEXT,"
                       " city TEXT, state TEXT, country TEXT)")
            n = 0
            with open(tmp_csv, encoding="utf-8", errors="replace", newline="") as f:
                rd = csv.reader(f); head = [h.strip().lower() for h in next(rd)]
                def col(*keys, avoid=()):
                    for i, h in enumerate(head):
                        if any(k in h for k in keys) and not any(a in h for a in avoid): return i
                    return None
                idc = col("radio_id", "radio id", "dmr id", "dmrid")
                ix = [idc if idc is not None else col("id", avoid=("valid",)),
                      col("callsign", "call sign", "call", avoid=("type", "alert")),
                      col("first", "name", avoid=("last",)), col("last", "surname"),
                      col("city"), col("state", "province", "provincia"), col("country", "pais")]
                if ix[0] is None or ix[1] is None: raise ValueError("el CSV no tiene columnas de ID e indicativo")
                rows = []
                for line in rd:
                    try: rid = int(line[ix[0]])
                    except (ValueError, IndexError): continue
                    rows.append((rid, *[(line[i].strip() if i is not None and i < len(line) else "") for i in ix[1:]]))
                    if len(rows) >= 5000:
                        db.executemany("INSERT OR REPLACE INTO users VALUES (?,?,?,?,?,?,?)", rows); n += len(rows); rows = []
                db.executemany("INSERT OR REPLACE INTO users VALUES (?,?,?,?,?,?,?)", rows); n += len(rows)
            db.commit(); db.close()
            if n < 1000: raise ValueError(f"solo {n} registros, no parece una lista de DMR ID")
            os.replace(tmp_db, self.path)
            with open(hfile, "w") as f: f.write(h.hexdigest())
            self.open(); self.status = "lista"
            self.refresh_known()
            self.export_mmdvm(force=True)
            S.emit("config", text=f"Base de datos DMR ID actualizada ({n} indicativos)")
            return True, f"{n} indicativos"
        except Exception as e:
            self.status = "error: " + str(e)[:160]
            return False, self.status
        finally:
            self.busy = False
            for p in (tmp_csv, tmp_db):
                try: os.remove(p)
                except OSError: pass

    def export_mmdvm(self, force=False):
        """Copia la base de datos al DMRIds.dat de MMDVM-Host (ID, indicativo, nombre). Con él, MMDVM-Host
        pone el Talker Alias (indicativo y nombre en el walkie) en las llamadas de red que llegan sin él."""
        import sqlite3
        if not os.path.isdir(DMR_BIN) or not os.path.isfile(self.path): return 0
        try:
            if not force and os.path.getsize(DMR_IDS) > 1000 and os.path.getmtime(DMR_IDS) >= os.path.getmtime(self.path):
                return 0                          # ya está al día: no reescribir la SD
        except OSError: pass
        clean = lambda t: re.sub(r"[,\t\r\n]+", " ", t or "").strip()
        n, tmp = 0, DMR_IDS + ".part"
        try:
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("RADIO_ID,CALLSIGN,FIRST_NAME\n")
                for rid, cs, first in db.execute("SELECT id, callsign, first FROM users WHERE callsign != ''"):
                    f.write(f"{rid},{clean(cs)},{clean(first)}\n"); n += 1
            db.close(); os.replace(tmp, DMR_IDS)
            print("radioid: DMRIds.dat para MMDVM-Host con", n, "IDs")
        except Exception as e:
            print("radioid: no se pudo crear DMRIds.dat:", e)
            try: os.remove(tmp)
            except OSError: pass
        return n

    def refresh_known(self):
        """Tras cargar la base de datos, completa los terminales y timeslots que ya estaban en pantalla."""
        for issi in list(S.terminals):
            inf = S.info(issi)
            with S.lock: S.terminals[issi].update(inf)
        for n in (2, 3, 4):
            sl = S.timeslots.get(n)
            if sl and sl.get("issi"):
                inf = S.info(sl["issi"])
                with S.lock: sl.update(inf)

    def loop(self):
        time.sleep(30)                          # dar tiempo a que haya red tras el arranque
        while True:
            c = self.c
            if c.get("enabled"):
                try: age = time.time() - os.path.getmtime(self.path)
                except OSError: age = 1e12
                if self.kick.is_set() or age > float(c.get("refresh_hours") or 24) * 3600:
                    self.kick.clear(); ok, msg = self.update(); print("radioid:", ok, msg)
                self.export_mmdvm()               # p. ej. recién instalada la parte DMR
            self.kick.wait(timeout=1800)

RID = None

# ------------------------------------------------------------- actualizar
def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or ""))[:3]) or (0,)

class Updater:
    """Busca e instala versiones nuevas de EA Station desde GitHub (solo daemon y panel web;
    el motor radio y la configuración no se tocan). Guarda una copia para volver atrás."""
    def __init__(self, cfg, root, web):
        self.cfg = cfg; self.root = root; self.web = web
        self.backup = os.path.join(os.path.dirname(root.rstrip("/")) or "/", "eastation-anterior")
        self.state = {"checked": None, "remote_version": None, "remote_sha": None, "commits": [],
                      "status": "", "busy": False}
        self.eng = {"remote": None, "date": None, "status": "", "busy": False, "checked": None}
        self.kick = threading.Event()

    @property
    def c(self): return self.cfg.data["update"]

    def local_sha(self):
        try:
            with open(os.path.join(self.root, ".commit")) as f: return f.read().strip()
        except OSError: return ""

    def _get(self, url, timeout=30):
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "EAStation/" + VERSION,
                                                   "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()

    def info(self):
        st = dict(self.state); sha = self.local_sha()
        st.update(version=VERSION, local_sha=sha[:7], repo=self.c["repo"], branch=self.c["branch"],
                  auto_check=bool(self.c.get("auto_check")), can_rollback=os.path.isdir(self.backup))
        rv = st["remote_version"]
        st["available"] = bool(rv) and (vtuple(rv) > vtuple(VERSION) or
                                        (vtuple(rv) == vtuple(VERSION) and bool(sha) and
                                         bool(st["remote_sha"]) and st["remote_sha"] != sha))
        if st["remote_sha"]: st["remote_sha"] = st["remote_sha"][:7]
        st["engine"] = self.engine_info()
        return st

    # ---------------- motor TETRA (bluestation-bs) desde la release «motor-latest» del repositorio
    ENGINE = "/opt/eastation/engine/bin/bluestation-bs"

    def engine_local(self):
        try:
            with open(self.ENGINE + ".commit") as f: return f.read().strip()
        except OSError: return ""

    def engine_info(self):
        e = dict(self.eng); loc = self.engine_local()
        e.update(local=loc[:7], remote=(e["remote"] or "")[:7] or None, installed=os.path.isfile(self.ENGINE),
                 can_rollback=os.path.isfile(self.ENGINE + ".prev"))
        # el mismo commit de Bost FlowStation puede venir recompilado con arreglos de EA Station
        # (tools/engine-*.sh): también hay motor nuevo si el binario publicado es más reciente
        try:
            with open(self.ENGINE + ".date") as f: ldate = f.read().strip()
        except OSError: ldate = ""
        rdate = self.eng.get("date") or ""
        e["available"] = bool(self.eng["remote"]) and (self.eng["remote"] != loc or (bool(rdate) and rdate != ldate))
        return e

    def _get_plain(self, url, timeout=60):
        import urllib.request
        req = urllib.request.Request(url, headers={"User-Agent": "EAStation/" + VERSION, "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()

    def check_engine(self):
        repo = self.c["repo"]
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo): return False
        try:
            rel = json.loads(self._get(f"https://api.github.com/repos/{repo}/releases/tags/motor-latest"))
            asset = next((a for a in rel.get("assets", []) if a.get("name") == "bluestation-bs-arm64.commit"), None)
            if not asset: raise ValueError("la release motor-latest no tiene bluestation-bs-arm64.commit")
            sha = self._get_plain(asset["browser_download_url"]).decode().strip()
            if not re.match(r"^[0-9a-f]{7,40}$", sha): raise ValueError("commit no válido")
            bin_a = next((a for a in rel.get("assets", []) if a.get("name") == "bluestation-bs-arm64"), {})
            self.eng.update(remote=sha, date=bin_a.get("updated_at") or asset.get("updated_at"), checked=time.time(), status="comprobado")
            return True
        except Exception as e:
            self.eng.update(status="error al comprobar el motor: " + str(e)[:140], checked=time.time()); return False

    def install_engine(self, rollback=False):
        if self.eng["busy"]: return False, "ya se está instalando el motor"
        self.eng["busy"] = True; unit = self.cfg.data["engine"]["unit"]
        try:
            prev = self.ENGINE + ".prev"
            if rollback:
                if not os.path.isfile(prev): return False, "no hay motor anterior"
                tmp = self.ENGINE + ".swap"
                shutil.copy2(self.ENGINE, tmp)
                if os.path.isfile(self.ENGINE + ".commit"): shutil.copy2(self.ENGINE + ".commit", tmp + ".commit")
                os.replace(prev, self.ENGINE)
                if os.path.isfile(prev + ".commit"): os.replace(prev + ".commit", self.ENGINE + ".commit")
                os.replace(tmp, prev)
                if os.path.isfile(tmp + ".commit"): os.replace(tmp + ".commit", prev + ".commit")
                label = "el motor anterior"
            else:
                if not self.eng["remote"] and not self.check_engine(): return False, self.eng["status"]
                sha = self.eng["remote"]
                self.eng["status"] = "descargando el motor…"
                data = self._get_plain(f"https://github.com/{self.c['repo']}/releases/download/motor-latest/bluestation-bs-arm64", timeout=300)
                # comprobar que es un ejecutable ARM de 64 bits antes de tocar nada
                if len(data) < 1_000_000 or data[:4] != b"\x7fELF" or data[4] != 2 or int.from_bytes(data[18:20], "little") != 0xB7:
                    return False, "la descarga no es un motor válido para Raspberry Pi de 64 bits"
                new = self.ENGINE + ".new"
                with open(new, "wb") as f: f.write(data)
                os.chmod(new, 0o755)
                if os.path.isfile(self.ENGINE):
                    shutil.copy2(self.ENGINE, prev)
                    if os.path.isfile(self.ENGINE + ".commit"): shutil.copy2(self.ENGINE + ".commit", prev + ".commit")
                    else:
                        try: os.remove(prev + ".commit")
                        except OSError: pass
                os.replace(new, self.ENGINE)
                with open(self.ENGINE + ".commit", "w") as f: f.write(sha)
                with open(self.ENGINE + ".date", "w") as f: f.write(self.eng.get("date") or "")
                label = "el motor " + sha[:7]
            S.emit("config", text=f"Motor TETRA: instalado {label}")
            if engine_wanted(self.cfg.data) and radio_mode(self.cfg.data) != "dmr":
                _systemctl("restart", unit)
                return True, f"Instalado {label}. La BTS se reinicia"
            return True, f"Instalado {label}. Se usará la próxima vez que arranque la BTS"
        except Exception as e:
            self.eng["status"] = "error: " + str(e)[:160]; return False, self.eng["status"]
        finally:
            self.eng["busy"] = False

    def check(self):
        repo, br = self.c["repo"], self.c["branch"]
        if not re.match(r"^[\w.-]+/[\w.-]+$", repo) or not re.match(r"^[\w./-]+$", br):
            self.state["status"] = "repositorio o rama no válidos"; return False
        try:
            commits = json.loads(self._get(f"https://api.github.com/repos/{repo}/commits?sha={br}&per_page=8"))
            sha = commits[0]["sha"]
            src = self._get(f"https://raw.githubusercontent.com/{repo}/{sha}/daemon/eastation.py").decode("utf-8", "replace")
            m = re.search(r'^VERSION\s*=\s*"([^"]+)"', src, re.M)
            self.state.update(remote_sha=sha, remote_version=m.group(1) if m else None, checked=time.time(),
                              commits=[{"sha": c["sha"][:7], "msg": c["commit"]["message"].split("\n")[0][:120],
                                        "date": c["commit"]["committer"]["date"]} for c in commits],
                              status="comprobado")
            return True
        except Exception as e:
            self.state.update(status="error al comprobar: " + str(e)[:140], checked=time.time()); return False

    def install(self, rollback=False):
        import tarfile, io, py_compile
        if self.state["busy"]: return False, "ya hay una actualización en marcha"
        self.state["busy"] = True
        tmp = "/tmp/eastation-update"
        try:
            shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
            if rollback:
                if not os.path.isdir(self.backup): return False, "no hay copia anterior"
                src = self.backup; label = "versión anterior"
            else:
                if not self.state["remote_sha"] and not self.check(): return False, self.state["status"]
                sha = self.state["remote_sha"]
                self.state["status"] = "descargando…"
                data = self._get(f"https://codeload.github.com/{self.c['repo']}/tar.gz/{sha}", timeout=120)
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                    for m in tf.getmembers():          # solo daemon/ y web/, sin rutas raras ni enlaces
                        parts = m.name.split("/", 1)
                        if len(parts) < 2 or not parts[1].startswith(("daemon/", "web/")): continue
                        if ".." in parts[1].split("/") or not (m.isfile() or m.isdir()): continue
                        m.name = parts[1]
                        try: tf.extract(m, tmp, filter="data")
                        except TypeError: tf.extract(m, tmp)
                src = tmp; label = self.state["remote_version"] or sha[:7]
                with open(os.path.join(tmp, ".commit"), "w") as f: f.write(sha)
            new_py = os.path.join(src, "daemon", "eastation.py")
            if not os.path.isfile(new_py) or not os.path.isdir(os.path.join(src, "web")):
                return False, "la descarga no trae daemon/ y web/"
            py_compile.compile(new_py, cfile=os.path.join(tmp, "check.pyc"), doraise=True)
            if not rollback:                            # copia de lo instalado para poder volver
                shutil.rmtree(self.backup, ignore_errors=True)
                os.makedirs(self.backup)
                shutil.copytree(os.path.join(self.root, "daemon"), os.path.join(self.backup, "daemon"))
                shutil.copytree(self.web, os.path.join(self.backup, "web"))
                if os.path.isfile(os.path.join(self.root, ".commit")):
                    shutil.copy2(os.path.join(self.root, ".commit"), self.backup)
            shutil.copy2(new_py, os.path.join(self.root, "daemon", "eastation.py"))
            os.chmod(os.path.join(self.root, "daemon", "eastation.py"), 0o755)
            shutil.copytree(os.path.join(src, "web"), self.web, dirs_exist_ok=True)
            c = os.path.join(src, ".commit")
            if os.path.isfile(c): shutil.copy2(c, os.path.join(self.root, ".commit"))
            elif rollback:
                try: os.remove(os.path.join(self.root, ".commit"))
                except OSError: pass
            S.emit("config", text=f"EA Station Multi actualizado a {label}; reiniciando el panel")
            subprocess.Popen(["systemctl", "--no-block", "restart", "eastation.service"])
            return True, f"Instalado {label}. El panel se reinicia en unos segundos"
        except Exception as e:
            self.state["status"] = "error: " + str(e)[:160]; return False, self.state["status"]
        finally:
            self.state["busy"] = False
            shutil.rmtree(tmp, ignore_errors=True)

    def loop(self):
        time.sleep(90)
        while True:
            if self.c.get("auto_check") or self.kick.is_set():
                self.kick.clear(); self.check(); self.check_engine()
            self.kick.wait(timeout=12 * 3600)

UPD = None

# ------------------------------------------------------------ Last Heard
class LastHeard:
    """Historial de transmisiones (un registro por cada vez que alguien habla) en SQLite."""
    FIELDS = ("start", "dur", "issi", "callsign", "name", "city", "region", "country", "cc",
              "gssi", "ts", "source", "mode", "net")

    RAM_DIR = "/run/eastation"

    def __init__(self, cfg, path):
        import sqlite3
        self.cfg = cfg; self.lock = threading.Lock(); self.last_prune = 0
        self.sd_path = path; self.ram = False; self.synced = None; self.sync_changes = 0
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("PRAGMA journal_mode=WAL"); self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, start REAL, dur REAL,"
                        " issi TEXT, callsign TEXT, name TEXT, city TEXT, region TEXT, country TEXT, cc TEXT,"
                        " gssi TEXT, ts INTEGER, source TEXT)")
        if "mode" not in [r[1] for r in self.db.execute("PRAGMA table_info(calls)")]:
            self.db.execute("ALTER TABLE calls ADD COLUMN mode TEXT DEFAULT ''")
        if "net" not in [r[1] for r in self.db.execute("PRAGMA table_info(calls)")]:
            self.db.execute("ALTER TABLE calls ADD COLUMN net TEXT DEFAULT ''")   # red DMR por la que entró
        self.db.execute("CREATE INDEX IF NOT EXISTS calls_issi ON calls(issi)")
        self.db.execute("CREATE INDEX IF NOT EXISTS calls_start ON calls(start)")
        self.db.commit()

    def add(self, seg, end):
        dur = round(end - seg["since"], 1)
        if not seg.get("issi") or dur < 0.3: return
        row = {"start": seg["since"], "dur": dur, **{k: seg.get(k, "") for k in self.FIELDS[2:]}}
        row["ts"] = int(seg.get("ts") or 0)
        with self.lock:
            cur = self.db.execute(f"INSERT INTO calls ({','.join(self.FIELDS)}) VALUES ({','.join('?' * len(self.FIELDS))})",
                                  [row[k] for k in self.FIELDS])
            self.db.commit(); row["id"] = cur.lastrowid
            if time.time() - self.last_prune > 86400: self.prune()
        S.live({"kind": "lh", **row})

    def prune(self):
        days = int(self.cfg.data["lastheard"].get("keep_days") or 90)
        self.db.execute("DELETE FROM calls WHERE start < ?", (time.time() - days * 86400,))
        self.db.commit(); self.last_prune = time.time()

    def query(self, limit=100, unique=False, tg="", q="", source="", mode=""):
        where, args = [], []
        if mode in ("dmr", "ysf", "nxdn"): where.append("mode = ?"); args.append(mode)
        elif mode == "mmdvm": where.append("mode IN ('dmr','ysf','nxdn')")
        elif mode == "tetra": where.append("COALESCE(mode,'') = ''")
        if tg: where.append("gssi = ?"); args.append(str(tg))
        if source in ("rf", "red"): where.append("source = ?"); args.append(source)
        if q:
            where.append("(callsign LIKE ? OR name LIKE ? OR city LIKE ? OR region LIKE ? OR country LIKE ? OR issi LIKE ?)")
            args += ["%" + q + "%"] * 6
        w = (" WHERE " + " AND ".join(where)) if where else ""
        cols = "id," + ",".join(self.FIELDS)
        with self.lock:
            if unique:
                sql = (f"SELECT {cols}, n FROM calls JOIN (SELECT MAX(id) AS mid, COUNT(*) AS n FROM calls{w} GROUP BY {self.WHO})"
                       f" ON id = mid ORDER BY id DESC LIMIT ?")
            else:
                sql = f"SELECT {cols}, 1 FROM calls{w} ORDER BY id DESC LIMIT ?"
            rows = self.db.execute(sql, args + [int(limit)]).fetchall()
            tgs = [r[0] for r in self.db.execute("SELECT gssi FROM calls GROUP BY gssi ORDER BY COUNT(*) DESC LIMIT 30")]
            total = self.db.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
        keys = ("id",) + self.FIELDS + ("count",)
        return {"rows": [dict(zip(keys, r)) for r in rows], "tgs": tgs, "total": total,
                "keep_days": int(self.cfg.data["lastheard"].get("keep_days") or 90)}

    def clear(self):
        with self.lock: self.db.execute("DELETE FROM calls"); self.db.commit()

    # --- modo coche: la base de datos trabaja en RAM y se copia a la SD de vez en cuando y al apagar
    def to_ram(self):
        import sqlite3
        with self.lock:
            if self.ram: return True
            os.makedirs(self.RAM_DIR, exist_ok=True)
            ram = os.path.join(self.RAM_DIR, os.path.basename(self.sd_path))
            for x in ("", "-wal", "-shm"):
                try: os.remove(ram + x)
                except OSError: pass
            dst = sqlite3.connect(ram, check_same_thread=False)
            self.db.backup(dst)
            dst.execute("PRAGMA journal_mode=WAL"); dst.execute("PRAGMA synchronous=OFF")
            self.db.close()                                   # al cerrar, la SD queda sin -wal pendiente
            self.db = dst; self.ram = True; self.synced = time.time(); self.sync_changes = dst.total_changes
        return True

    def _flush(self):
        """Copia la base de datos de la RAM a la SD de golpe: o queda la copia nueva entera, o la anterior."""
        import sqlite3
        if not self.ram: return False
        if self.db.total_changes == self.sync_changes and self.synced: return True
        tmp = self.sd_path + ".tmp"
        try: os.remove(tmp)
        except OSError: pass
        d = sqlite3.connect(tmp); self.db.backup(d); d.execute("PRAGMA journal_mode=DELETE"); d.close()
        with open(tmp, "rb") as f: os.fsync(f.fileno())
        for x in ("-wal", "-shm"):
            try: os.remove(self.sd_path + x)
            except OSError: pass
        os.replace(tmp, self.sd_path)
        try:
            fd = os.open(os.path.dirname(self.sd_path), os.O_RDONLY); os.fsync(fd); os.close(fd)
        except OSError: pass
        self.synced = time.time(); self.sync_changes = self.db.total_changes
        return True

    def flush(self):
        with self.lock:
            try: return self._flush()
            except Exception as e: print("modo coche: no se pudo copiar el historial a la SD:", e); return False

    def to_sd(self):
        import sqlite3
        with self.lock:
            if not self.ram: return True
            self._flush()
            ram = self.db; self.db = sqlite3.connect(self.sd_path, check_same_thread=False)
            self.db.execute("PRAGMA journal_mode=WAL"); self.db.execute("PRAGMA synchronous=NORMAL")
            path = os.path.join(self.RAM_DIR, os.path.basename(self.sd_path)); ram.close()
            for x in ("", "-wal", "-shm"):
                try: os.remove(path + x)
                except OSError: pass
            self.ram = False
        return True

    def sync_loop(self):
        while True:
            time.sleep(60)
            if self.ram and time.time() - (self.synced or 0) >= CAR_SYNC_MIN * 60: self.flush()

    MODE_SQL = {"dmr": "mode = 'dmr'", "ysf": "mode = 'ysf'", "nxdn": "mode = 'nxdn'", "tetra": "COALESCE(mode,'') = ''"}
    WHO = "COALESCE(NULLIF(UPPER(callsign),''), issi)"      # una persona = un indicativo (aunque tenga DMR ID, ISSI…)

    def stats(self, period="7d", mode=""):
        """Resumen del historial: totales, quién habla más, TG y salas, países, horas y días. mode: dmr/ysf/nxdn/tetra."""
        now = time.time(); lt = time.localtime(now)
        midnight = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        since = {"hoy": midnight, "7d": midnight - 6 * 86400, "30d": midnight - 29 * 86400}.get(period, 0)
        mw = (" AND " + self.MODE_SQL[mode]) if mode in self.MODE_SQL else ""
        W = " WHERE start >= ?" + mw; A = (since,); K = self.WHO
        q = lambda sql, a=A: self.db.execute(sql, a).fetchall()
        with self.lock:
            n, secs, users, ccs = q(f"SELECT COUNT(*), COALESCE(SUM(dur),0), COUNT(DISTINCT {K}),"
                                   f" COUNT(DISTINCT NULLIF(cc,'')) FROM calls{W}")[0]
            rf = q(f"SELECT COUNT(*) FROM calls{W} AND source='rf'")[0][0]
            longest = q(f"SELECT callsign, cc, country, dur, gssi, start, COALESCE(mode,'') FROM calls{W} ORDER BY dur DESC LIMIT 1")
            top = q(f"SELECT k, COUNT(*) n, SUM(dur) t, MAX(id) FROM (SELECT id, dur, {K} AS k FROM calls{W})"
                    f" GROUP BY k ORDER BY n DESC, t DESC LIMIT 15")
            info = {r[0]: r[1:] for r in q(f"SELECT id, issi, callsign, name, city, country, cc FROM calls WHERE id IN "
                                            f"({','.join(str(int(x[3])) for x in top) or '0'})", ())}
            top = [(info[x[3]][0], x[1], x[2]) + tuple(info[x[3]][1:]) + (sorted(set(m for (m,) in q(
                f"SELECT DISTINCT COALESCE(mode,'') FROM calls{W} AND {K} = ?", A + (x[0],)))),) for x in top if x[3] in info]
            tgs = q(f"SELECT gssi, COUNT(*), SUM(dur), COUNT(DISTINCT {K}), COALESCE(mode,'') FROM calls{W}"
                    f" GROUP BY COALESCE(mode,''), gssi ORDER BY 2 DESC LIMIT 15")
            countries = q(f"SELECT cc, MAX(country), COUNT(*), COUNT(DISTINCT {K}) FROM calls{W}"
                          f" GROUP BY cc ORDER BY 3 DESC LIMIT 20")
            hours = dict(q(f"SELECT CAST(strftime('%H', start, 'unixepoch', 'localtime') AS INTEGER), COUNT(*)"
                           f" FROM calls{W} GROUP BY 1"))
            days = dict(q(f"SELECT strftime('%Y-%m-%d', start, 'unixepoch', 'localtime'), COUNT(*)"
                          f" FROM calls{W} GROUP BY 1"))
            modes = dict(q(f"SELECT COALESCE(NULLIF(mode,''),'tetra'), COUNT(*) FROM calls WHERE start >= ? GROUP BY 1"))
        ndays = {"hoy": 1, "7d": 7, "30d": 30}.get(period)
        if ndays is None:                                   # todo: desde el primer día con datos
            first = min(days) if days else time.strftime("%Y-%m-%d", lt)
            ndays = max(1, min(366, int((midnight - time.mktime(time.strptime(first, "%Y-%m-%d"))) // 86400) + 1))
        day_list = [time.strftime("%Y-%m-%d", time.localtime(midnight - i * 86400 + 43200)) for i in range(ndays - 1, -1, -1)]
        return {"period": period, "mode": mode if mode in self.MODE_SQL else "", "modes": modes, "passes": n, "seconds": round(secs), "users": users, "countries_n": ccs,
                "rf": rf, "red": n - rf, "avg": round(secs / n, 1) if n else 0,
                "longest": dict(zip(("callsign", "cc", "country", "dur", "gssi", "start", "mode"), longest[0])) if longest else None,
                "top": [dict(zip(("issi", "count", "seconds", "callsign", "name", "city", "country", "cc", "modes"), r)) for r in top],
                "tgs": [dict(zip(("gssi", "count", "seconds", "users", "mode"), r)) for r in tgs],
                "countries": [dict(zip(("cc", "country", "count", "users"), r)) for r in countries],
                "hours": [hours.get(h, 0) for h in range(24)],
                "days": [{"day": d, "count": days.get(d, 0)} for d in day_list]}


LH = None

# ------------------------------------------------------------ terminales
class TermDB:
    """Terminales vistos (sobreviven a los reinicios) e historial de su señal.
    Usa la misma base de datos que el Last Heard. La señal se guarda como mucho 1 vez/min por terminal."""
    KEYS = ("issi", "callsign", "name", "city", "region", "country", "cc", "first", "last", "regs", "rssi_kind")

    @property
    def db(self): return self.lh.db                          # en modo coche, la de la RAM

    def __init__(self, lh):
        self.lh = lh; self.lock = lh.lock; self.last_sample = {}
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS terminals (issi TEXT PRIMARY KEY, callsign TEXT, name TEXT, city TEXT,"
                            " region TEXT, country TEXT, cc TEXT, first REAL, last REAL, regs INTEGER DEFAULT 0, rssi_kind TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS rssi (issi TEXT, t REAL, v REAL)")
            self.db.execute("CREATE INDEX IF NOT EXISTS rssi_it ON rssi(issi, t)")
            self.db.commit()

    def load(self):
        """Al arrancar: todos los terminales conocidos, como desconectados."""
        with self.lock:
            rows = self.db.execute(f"SELECT {','.join(self.KEYS)} FROM terminals").fetchall()
        for r in rows:
            d = dict(zip(self.KEYS, r)); d["online"] = False; d["regs"] = d["regs"] or 0
            try: d.update({k: v for k, v in S.info(d["issi"]).items() if v or k == "dmr"})
            except Exception: pass
            S.terminals.setdefault(d["issi"], d)

    def save(self, t, reg=False):
        vals = [t.get(k) for k in self.KEYS]
        with self.lock:
            self.db.execute(f"INSERT INTO terminals ({','.join(self.KEYS)}) VALUES ({','.join('?' * len(self.KEYS))})"
                            " ON CONFLICT(issi) DO UPDATE SET callsign=excluded.callsign, name=excluded.name,"
                            " city=excluded.city, region=excluded.region, country=excluded.country, cc=excluded.cc,"
                            " last=excluded.last, regs=excluded.regs, rssi_kind=COALESCE(excluded.rssi_kind, terminals.rssi_kind)",
                            vals)
            self.db.commit()

    def sample(self, issi, v, kind):
        now = time.time()
        if v is None or now - self.last_sample.get(issi, 0) < 60: return
        self.last_sample[issi] = now
        with self.lock:
            self.db.execute("INSERT INTO rssi VALUES (?,?,?)", (str(issi), now, float(v)))
            self.db.execute("UPDATE terminals SET last=?, rssi_kind=? WHERE issi=?", (now, kind, str(issi)))
            if now - getattr(self, "pruned", 0) > 86400:
                self.db.execute("DELETE FROM rssi WHERE t < ?", (now - 30 * 86400,)); self.pruned = now
            self.db.commit()

    def history(self, issi, hours=24):
        since = time.time() - hours * 3600
        with self.lock:
            pts = self.db.execute("SELECT t, v FROM rssi WHERE issi=? AND t>=? ORDER BY t", (str(issi), since)).fetchall()
            calls = self.db.execute("SELECT COUNT(*), COALESCE(SUM(dur),0), MAX(start) FROM calls WHERE issi=?", (str(issi),)).fetchone()
        vs = [v for _, v in pts]
        t = S.terminals.get(str(issi), {})
        return {"issi": str(issi), "hours": hours, "points": [[round(a), b] for a, b in pts],
                "min": min(vs) if vs else None, "max": max(vs) if vs else None,
                "avg": round(sum(vs) / len(vs), 1) if vs else None, "kind": t.get("rssi_kind") or "dBFS",
                "calls": calls[0], "seconds": round(calls[1]), "last_call": calls[2]}

    def forget(self, issi):
        with self.lock:
            self.db.execute("DELETE FROM terminals WHERE issi=?", (str(issi),))
            self.db.execute("DELETE FROM rssi WHERE issi=?", (str(issi),)); self.db.commit()
        with S.lock: S.terminals.pop(str(issi), None)

TDB = None

# ----------------------------------------------- alimentación y temperatura
THROTTLE_BITS = {0: "tensión baja", 1: "frecuencia limitada", 2: "CPU frenada", 3: "límite de temperatura"}

def read_throttled():
    """Valor de get_throttled del firmware de la Pi (None si no es una Raspberry)."""
    for p in ("/sys/devices/platform/soc/soc:firmware/get_throttled",):
        try:
            with open(p) as f: return int(f.read().strip(), 16)
        except Exception: pass
    try:
        o = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True, timeout=3).stdout
        return int(o.strip().split("=")[1], 16)
    except Exception: return None

def read_volt():
    try:
        o = subprocess.run(["vcgencmd", "measure_volts", "core"], capture_output=True, text=True, timeout=3).stdout
        return float(o.strip().split("=")[1].rstrip("V"))
    except Exception: return None

class Health:
    """Vigila tensión baja y temperatura cada 5 s y avisa en el panel cuando cambian."""
    def __init__(self, cfg):
        self.cfg = cfg; self.st = {"supported": None, "level": "ok", "uv_now": False, "uv_boot": False,
                                   "thr_now": [], "thr_boot": [], "uv_count": 0, "uv_last": None,
                                   "temp": None, "temp_max": None, "volt": None, "temp_level": "ok", "raw": None}
        self.temps = collections.deque(maxlen=120)        # 1 muestra cada 30 s = 1 hora
        self.last_sample = 0

    @property
    def c(self): return self.cfg.data["health"]

    def info(self):
        return dict(self.st, temps=list(self.temps), temp_warn=self.c["temp_warn"], temp_crit=self.c["temp_crit"])

    def tick(self):
        st = self.st; now = time.time(); c = self.c
        thr = read_throttled()
        try:
            with open("/sys/class/thermal/thermal_zone0/temp") as f: temp = int(f.read()) / 1000
        except Exception: temp = None
        st["supported"] = thr is not None; st["raw"] = None if thr is None else hex(thr)
        if thr is not None:
            uv = bool(thr & 1)
            if uv and not st["uv_now"]:
                st["uv_count"] += 1; st["uv_last"] = now
                S.emit("alert", level="crit", what="volt",
                       text="Tensión baja en la Raspberry: revisa la fuente y el cable (sobre todo al emitir)")
            elif not uv and st["uv_now"]:
                S.emit("alert", level="ok", what="volt", text="Tensión normal de nuevo")
            st["uv_now"] = uv; st["uv_boot"] = bool(thr & (1 << 16))
            st["thr_now"] = [t for b, t in THROTTLE_BITS.items() if thr & (1 << b)]
            st["thr_boot"] = [t for b, t in THROTTLE_BITS.items() if thr & (1 << (b + 16))]
        if temp is not None:
            st["temp"] = round(temp, 1)
            warn, crit = float(c["temp_warn"]), float(c["temp_crit"])
            lv = st["temp_level"]
            if temp >= crit: new = "crit"                              # 3 °C de histéresis al bajar
            elif temp >= warn: new = "crit" if lv == "crit" and temp >= crit - 3 else "warn"
            elif lv == "ok" or temp < warn - 3: new = "ok"
            else: new = "warn"
            if new != lv:
                txt = {"crit": f"Temperatura crítica: {temp:.1f} °C (límite {crit:.0f} °C)",
                       "warn": f"Temperatura alta: {temp:.1f} °C (aviso a {warn:.0f} °C)",
                       "ok": f"Temperatura normal: {temp:.1f} °C"}[new]
                S.emit("alert", level=new, what="temp", text=txt)
            st["temp_level"] = new
            if now - self.last_sample >= 30:
                self.temps.append(round(temp, 1)); self.last_sample = now
                st["volt"] = read_volt()
            st["temp_max"] = max(self.temps) if self.temps else st["temp"]
        # el «límite de temperatura» del firmware (60 °C en la Pi 3B+) solo baja un poco la
        # velocidad: se ve en Sistema, pero no enciende el aviso de arriba
        thr = [t for t in st["thr_now"] if t != THROTTLE_BITS[3]]
        st["level"] = "crit" if st["uv_now"] or st["temp_level"] == "crit" else \
                      "warn" if st["temp_level"] == "warn" or thr else "ok"

    def loop(self):
        while True:
            try: self.tick()
            except Exception as e: print("health:", e)
            time.sleep(5)

HL = None

# ------------------------------------------------- tarjeta SD y watchdog
JOURNALD_CONF = "/etc/systemd/journald.conf.d/eastation.conf"
JOURNALD_TXT = """# EA Station: límite de los logs para cuidar la tarjeta SD
[Journal]
SystemMaxUse=50M
SystemMaxFileSize=10M
MaxRetentionSec=2week
SyncIntervalSec=15m
"""
WATCHDOG_CONF = "/etc/systemd/system.conf.d/eastation-watchdog.conf"
WATCHDOG_TXT = """# EA Station: si la Raspberry se cuelga, el watchdog del chip la reinicia
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
"""
# Modo coche: logs del sistema solo en RAM y el historial en RAM, copiado a la SD cada 15 min y al apagar
CAR_FLAG = "/var/lib/eastation/modo-coche"
CAR_JOURNALD = "/etc/systemd/journald.conf.d/eastation-coche.conf"
CAR_JOURNALD_TXT = """# EA Station: modo coche. Los logs del sistema van solo a la RAM (se pierden al apagar)
[Journal]
Storage=volatile
RuntimeMaxUse=30M
"""
CAR_SYNC_MIN = 15
LOG2RAM_URL = "https://codeload.github.com/azlux/log2ram/tar.gz/a6bc20ad038ec8b3341fca6b653c5094ee3f8524"

# ----------------------------------------------- placa SX1255 (SXceiver / µCell)
SDR_LABELS = {"sx": "SXceiver (SX1255)", "mucell": "µCell BB (SX1255)", "lime": "LimeSDR", "plutosdr": "PlutoSDR"}

def hat_product():
    """Nombre de la placa HAT según su EEPROM ('' si no hay o no tiene EEPROM)."""
    try:
        with open("/proc/device-tree/hat/product", "rb") as f:
            return f.read().decode("utf-8", "replace").strip("\x00").strip()
    except OSError: return ""

def is_mucell_hat(prod=None):
    return (hat_product() if prod is None else prod).replace("\u00b5", "u").replace("\u03bc", "u").lower() == "ucell-bb"

def auto_board(cfg):
    """Con una µCell puesta y el SDR aún en el valor de fábrica (driver=sx), cambia a driver=mucell."""
    rf = cfg.data["rf"]
    dev = str(rf.get("device") or "").strip().replace(" ", "")
    if is_mucell_hat() and dev in ("", "driver=sx"):
        ok, out = _run(["SoapySDRUtil", "--info"], 30)
        if "libMuCellSupport" not in out:
            S.emit("alert", level="warn", what="sdr",
                   text="Placa µCell detectada pero falta su driver (SoapyMuCell): reinstala EA Station o instala mu-cell-bb-drivers")
            return False
        rf["device"] = "driver=mucell"; cfg._dirty = True
        S.emit("config", text="Placa µCell detectada: SDR cambiado a driver=mucell")
        return True
    return False

def _run(cmd, timeout=60):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e: return False, str(e)

def _du(path):
    tot = 0
    for root, _, files in os.walk(path):
        for f in files:
            try: tot += os.lstat(os.path.join(root, f)).st_size
            except OSError: pass
    return tot

class SysCare:
    """Estado y ajustes de la tarjeta SD (límite de logs, log2ram) y del watchdog."""
    def __init__(self):
        self.cache = None; self.cache_t = 0; self.busy = ""; self.msg = ""

    def sd_dev(self):
        try:
            for line in open("/proc/mounts"):
                p = line.split()
                if p[1] == "/" and p[0].startswith("/dev/"):
                    dev = os.path.basename(p[0])
                    return re.sub(r"p?\d+$", "", dev) if dev.startswith(("mmcblk", "nvme")) else re.sub(r"\d+$", "", dev)
        except OSError: pass
        return None

    def status(self, fresh=False):
        if not fresh and self.cache and time.time() - self.cache_t < 30:
            return dict(self.cache, busy=self.busy, msg=self.msg)
        st = {}
        try: mounts = open("/proc/mounts").read().splitlines()
        except OSError: mounts = []
        st["log2ram_installed"] = os.path.exists("/usr/local/bin/log2ram") or os.path.exists("/usr/sbin/log2ram")
        st["log2ram_active"] = any(l.split()[1:2] == ["/var/log"] and "log2ram" in l for l in mounts)
        st["journald_limits"] = os.path.exists(JOURNALD_CONF)
        st["journal_bytes"] = _du("/var/log/journal") + _du("/run/log/journal")
        st["varlog_bytes"] = _du("/var/log")
        dev = self.sd_dev(); st["dev"] = dev
        try:
            with open(f"/sys/block/{dev}/stat") as f: sectors = int(f.read().split()[6])
            with open("/proc/uptime") as f: up = float(f.read().split()[0])
            st["written_mb"] = round(sectors * 512 / 1e6, 1)
            st["written_mb_day"] = round(st["written_mb"] / max(up / 86400, 1 / 24), 1)
            st["uptime_h"] = round(up / 3600, 1)
        except Exception: st["written_mb"] = None
        st["car_mode"] = os.path.exists(CAR_FLAG)
        st["car_db_ram"] = bool(LH and LH.ram)
        st["car_synced"] = LH.synced if LH and LH.ram else None
        st["car_sync_min"] = CAR_SYNC_MIN
        st["watchdog_dev"] = os.path.exists("/dev/watchdog")
        st["watchdog_conf"] = os.path.exists(WATCHDOG_CONF)
        ok, out = _run(["systemctl", "show", "-p", "RuntimeWatchdogUSec", "--value"], 10)
        st["watchdog_runtime"] = out if ok else ""
        st["watchdog_active"] = bool(ok and out and out not in ("0", "infinity"))
        self.cache, self.cache_t = st, time.time()
        return dict(st, busy=self.busy, msg=self.msg)

    def journald(self):
        os.makedirs(os.path.dirname(JOURNALD_CONF), exist_ok=True)
        with open(JOURNALD_CONF, "w") as f: f.write(JOURNALD_TXT)
        ok, out = _run(["systemctl", "restart", "systemd-journald"])
        _run(["journalctl", "--vacuum-size=50M"], 120)
        return ok, "Límite de logs aplicado (50 MB, 2 semanas)" if ok else out

    def watchdog(self, on, force=False):
        if on:
            if not force and not os.path.exists("/dev/watchdog"): return False, "esta Raspberry no tiene /dev/watchdog"
            os.makedirs(os.path.dirname(WATCHDOG_CONF), exist_ok=True)
            with open(WATCHDOG_CONF, "w") as f: f.write(WATCHDOG_TXT)
        else:
            try: os.remove(WATCHDOG_CONF)
            except OSError: pass
        ok, out = _run(["systemctl", "daemon-reexec"])
        return ok, ("Watchdog activado: si se cuelga, se reinicia sola a los 15 s" if on else "Watchdog desactivado") if ok else out

    def log2ram(self):
        """Descarga e instala log2ram (versión fijada). Se activa al reiniciar."""
        import tarfile, io, urllib.request
        tmp = "/tmp/eastation-log2ram"
        try:
            if self.status(True)["log2ram_installed"]: return True, "log2ram ya está instalado"
            shutil.rmtree(tmp, ignore_errors=True); os.makedirs(tmp)
            req = urllib.request.Request(LOG2RAM_URL, headers={"User-Agent": "EAStation/" + VERSION})
            with urllib.request.urlopen(req, timeout=60) as r: data = r.read()
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                try: tf.extractall(tmp, filter="data")
                except TypeError: tf.extractall(tmp)
            src = next(os.path.join(tmp, d) for d in os.listdir(tmp) if os.path.isfile(os.path.join(tmp, d, "install.sh")))
            r = subprocess.run(["bash", "install.sh"], cwd=src, capture_output=True, text=True, timeout=120)
            ok, out = r.returncode == 0, (r.stdout + r.stderr).strip()
            if not ok: return False, "log2ram: " + out[-200:]
            return True, "log2ram instalado: reinicia la Raspberry para activarlo"
        except Exception as e: return False, "log2ram: " + str(e)[:160]
        finally: shutil.rmtree(tmp, ignore_errors=True)

    def car(self, on):
        """Modo coche: para un hotspot que se apaga de golpe al quitar el contacto."""
        if on:
            os.makedirs(os.path.dirname(CAR_JOURNALD), exist_ok=True)
            with open(CAR_JOURNALD, "w") as f: f.write(CAR_JOURNALD_TXT)
            open(CAR_FLAG, "w").close()
        else:
            for f in (CAR_JOURNALD, CAR_FLAG):
                try: os.remove(f)
                except OSError: pass
        ok, out = _run(["systemctl", "restart", "systemd-journald"])
        if LH: (LH.to_ram if on else LH.to_sd)()
        if not ok: return False, out
        return True, (f"Modo coche activado: logs e historial en RAM (el historial se copia a la SD cada {CAR_SYNC_MIN} min y al apagar)"
                      if on else "Modo coche desactivado: todo vuelve a la tarjeta SD")

    def run(self, act):
        """Ejecuta una acción en segundo plano y deja el resultado en msg."""
        if self.busy: return False, "ya hay una acción en marcha"
        fn = {"journald": self.journald, "log2ram": self.log2ram,
              "car_on": lambda: self.car(True), "car_off": lambda: self.car(False),
              "watchdog_on": lambda: self.watchdog(True), "watchdog_off": lambda: self.watchdog(False)}.get(act)
        if not fn: return False, "acción desconocida"
        def job():
            self.busy = act
            try: ok, msg = fn()
            except Exception as e: ok, msg = False, str(e)[:160]
            self.busy = ""; self.msg = msg; self.cache = None
            S.emit("config", text=msg)
        threading.Thread(target=job, daemon=True).start()
        return True, "en marcha"

CARE = SysCare()

def setup_system(log2ram=True):
    """Para el instalador: límite de logs, watchdog y log2ram (sin preguntar)."""
    c = SysCare()
    for name, fn in (("logs", c.journald), ("watchdog", lambda: c.watchdog(True, force=True)),
                     ("log2ram", c.log2ram if log2ram else lambda: (True, "omitido"))):
        try: ok, msg = fn()
        except Exception as e: ok, msg = False, str(e)
        print(f"{name}: {'ok' if ok else 'ERROR'} - {msg}")

DEFAULT_CFG = {
    "station": {"name": "EA Station", "callsign": "N0CALL", "location": "",
                "lat": 0.0, "lon": 0.0},
    # red activa (se copia desde el perfil activo)
    "network": {"mcc": 901, "mnc": 1, "core_host": "",
                "core_port": 443, "core_tls": True, "core_user": "", "core_pass": ""},
    # [phy_io] + [phy_io.soapysdr]
    "rf": {"enabled": False, "device": "driver=sx", "dl_freq_hz": 438000000, "duplex_hz": -10000000,
           "ppm_err": 0.0, "sample_rate": 0, "rx_antenna": "", "tx_antenna": "",
           "gains": {},
           # reiniciar el motor si el SDR se queda dando RxReadError (pasa con la Pluto)
           "rx_watchdog": True},
    # [cell_info]
    "cell": {"freq_band": 4, "duplex_spacing": 7, "freq_offset": 0, "location_area": 2, "late_entry_supported": True,
             "colour_code": 1, "timezone": "Europe/Madrid", "local_ssi_ranges": [[0, 90]],
             "system_wide_services": True, "voice_service": True,
             "flags": {"registration": True, "deregistration": True, "priority_cell": False,
                       "no_minimum_mode": False, "migration": False,
                       "circuit_mode_data_service": False, "aie_service": False,
                       "sndcp_service": False, "advanced_link": False},
             "reselect": {"enabled": False, "slow_threshold_db": 20, "fast_threshold_db": 10,
                          "slow_hysteresis_db": 10, "fast_hysteresis_db": 6},
             "home_text": "", "home_interval": 96,
             "issi_whitelist": [], "issi_blocklist": []},
    # temporizadores (claves de [cell_info] y [brew])
    "timers": {"hangtime_secs": 5, "call_timeout_secs": 120, "ul_inactivity_secs": 3,
               "periodic_registration_secs": 3600,
               "release_group_on_same_speaker_retake": False,
               "reconnect_delay_secs": 15, "backhaul_hysteresis_secs": 3,
               # volver a mandar altas y afiliaciones al core cada N min (TetraPack deja de pasar
               # las llamadas de un grupo tras un rato sin ellas); 0 = no
               "reregister_minutes": 30,
               # tras una caída del core, pedir a cada walkie que se vuelva a registrar
               "lu_after_outage": True,
               # tras reiniciar el motor, pedir a los walkies conocidos que se vuelvan a registrar
               # ([recovery] del motor: guarda la lista en disco y la repasa al arrancar)
               "recover_after_restart": True},
    "brew_features": {"feature_sds_enabled": True, "feature_rssi_export": True},
    "advanced": {"extra_toml": ""},
    # acceso interno al panel del motor (solo 127.0.0.1) para leer eventos y datos RF
    "engine_dash": {"user": "eastation", "password": "", "port": 8443},
    # Pantalla Nextion por puerto serie. Cada evento envía una lista de comandos Nextion
    # con {variables}; así sirve para cualquier diseño HMI (.tft).
    "nextion": NEXTION_EA8DLF,
    "talkgroups": [9, 214, 91],
    # Base de datos de DMR ID: indicativo, nombre, ciudad y país de quien habla
    "radioid": {"enabled": True, "url": "https://radioid.net/static/user.csv", "refresh_hours": 24},
    # Avisos de temperatura (°C); la tensión baja la marca el firmware de la Pi
    "health": {"temp_warn": 70, "temp_crit": 80},
    # Servicios del motor (todos apagados de inicio)
    "services": {
        "ustatus": {"enabled": False, "authorized_issis": [],
                    "commands": [{"status_code": 61001, "action": "ip"}, {"status_code": 61002, "action": "temp"},
                                 {"status_code": 61003, "action": "info"}, {"status_code": 61004, "action": "kick_all"},
                                 {"status_code": 61005, "action": "restart"}]},
        "sdscmd": {"enabled": False, "authorized_issis": []},
        "wx": {"enabled": False, "service_issi": 9998, "periodic_enabled": False, "periodic_issi": 0,
               "periodic_is_group": True, "periodic_icao": "", "periodic_interval_secs": 1800},
        "aprs_wx": {"enabled": False, "apikey": "", "default_call": "", "max_age_secs": 3600, "periodic_enabled": False,
                    "periodic_call": "", "periodic_dest": 0, "periodic_is_group": True, "periodic_interval_secs": 1800},
        "dapnet": {"enabled": False, "api_url": "https://hampager.de/api/calls", "username": "", "password": "",
                   "poll_interval_secs": 30, "forward_sds": True, "sds_dest_issi": 0, "sds_dest_is_group": True,
                   "rwth_core_enabled": False, "rwth_core_callsign": "", "rwth_core_authkey": ""},
        "geoalarm": {"enabled": False, "lat": 0.0, "lon": 0.0, "radius_m": 500.0, "cooldown_secs": 300,
                     "sds_dest_issi": 0, "sds_dest_is_group": True, "tetra_issi_whitelist": [], "tetra_issi_blacklist": []},
        "sip": {"enabled": False, "outbound_prefix": "91", "strip_outbound_prefix": True, "inbound_prefix": "T",
                "register": True, "codec": "PCMU", "service_numbers": [], "remote_host": "", "remote_port": 5060,
                "bind_port": 5062, "contact_host": "", "from_domain": "", "local_user": "flowstation",
                "auth_user": "flowstation", "password": "", "realm": "asterisk"},
    },
    # Asistente de primer arranque
    "setup": {"done": False},
    # Varias celdas / varios SDR (experimental, apagado de inicio). Cada celda: id 1-7, su SDR y su portadora.
    "multicell": {"enabled": False, "cells": []},
    # varios cores Brew a la vez (repartidor local): grupos de cada core adicional
    "multicore": {"enabled": False, "cores": []},
    # sonda DS18B20 en el amplificador: aviso, corte de emisión y vuelta sola al enfriarse
    "pa_temp": {"enabled": False, "gpio": 4, "warn_c": 55, "cut_c": 65, "resume_c": 50, "auto_resume": True},
    # Historial de quién ha hablado (Last Heard)
    "lastheard": {"keep_days": 90},
    # Actualizaciones del panel desde GitHub
    "update": {"repo": "ea7bw1809/eastation-multi", "branch": "main", "auto_check": True},
    # Modo de radio: tetra | dmr | both (TETRA + DMR a la vez, solo Pi 4/5)
    "radio": {"mode": "tetra"},
    # DMR con el SXceiver (MMDVM-IQ + MMDVM-Host + DMRGateway)
    "dmr": {"dmr_id": "", "suffix": "", "callsign": "", "tx_freq_hz": 438200000, "rx_freq_hz": 438200000,
            "duplex": False, "colour_code": 1, "slot1": True, "slot2": True, "cw_id": False, "talker_alias": True, "ta_format": "7bit", "ta_only_hotspot": False,
            "network": {"name": "BrandMeister", "host": "", "port": 62031, "password": "", "bm_api_key": ""},
            "networks2": [],
            "rx_gain": 50, "tx_gain": 30, "tx_invert": True, "rx_invert": False, "rx_level": 50, "tx_level": 50,
            "rx_offset": 0, "tx_offset": 0,
            # modos de MMDVM-Host (cambia solo al modo de quien habla, como Pi-Star)
            "modes": {"dmr": True, "ysf": False, "nxdn": False},
            # single: un canal para todos los modos (cambia solo); multi: cada modo en su frecuencia, a la vez
            "layout": "single",
            "chan_freqs": {"dmr": {"tx_freq_hz": 438200000, "rx_freq_hz": 430600000},
                           "ysf": {"tx_freq_hz": 438300000, "rx_freq_hz": 430700000},
                           "nxdn": {"tx_freq_hz": 438400000, "rx_freq_hz": 430800000}},
            "ysf": {"startup": "", "inactivity_min": 10, "revert": False, "wiresx_passthrough": False},
            "remote_mode": {"enabled": False, "allow_off": False, "tetra_issis": "", "dmr_ids": "", "ysf_calls": "", "nxdn_ids": "", "code_base": 9970},
            "nxdn": {"id": "", "ran": 1, "static": "", "startup": ""},
            # canales extra (solo «cada modo en su frecuencia»): otro DMR, YSF o NXDN con su frecuencia y su red
            "extra": [],
            # solo TETRA + DMR: nivel de cada señal en el TX compartido, retardo de marcas y adelanto del hub
            "level": 0.3, "tetra_level": 0.8, "control_delay": -1, "hub_lead_blocks": 4},
    # Perfiles de conexión a distintos servidores Brew. Uno está activo.
    "profiles": [],
    "active_profile": "",
    "engine": {"unit": "eastation-bs.service", "journal_unit": "eastation-bs.service",
               "output": ETC + "/bluestation.toml"},
    "web": {"admin_user": "admin", "admin_pass_sha256":
            hashlib.sha256(b"eastation").hexdigest()},
}

# Tabla ETSI de separación dúplex para la banda de 400 MHz (freq_band = 4): Hz -> índice SYSINFO
DUPLEX_400 = {10_000_000: 0, 7_000_000: 1, 0: 2, 8_000_000: 3, 5_000_000: 4, 9_500_000: 5}

# Rangos válidos (los del config de ejemplo de FlowStation). (min, max, ¿0 permitido?)
RANGES = {
    ("timers", "hangtime_secs"): (0, 300, True),
    ("timers", "call_timeout_secs"): (30, 86400, True),
    ("timers", "ul_inactivity_secs"): (1, 30, False),
    ("timers", "periodic_registration_secs"): (60, 86400, True),
    ("timers", "reconnect_delay_secs"): (1, 3600, False),
    ("timers", "backhaul_hysteresis_secs"): (0, 300, True),
    ("timers", "reregister_minutes"): (0, 600, True),
    ("cell", "colour_code"): (0, 63, True),
    ("cell", "location_area"): (1, 16383, False),
    ("cell", "home_interval"): (1, 10000, False),
}

# ----------------------------------------------------------------- estado
class State:
    def __init__(self):
        self.lock = threading.Lock()
        self.terminals = {}            # issi -> dict
        self.timeslots = {1: {"use": "MCCH"}, 2: None, 3: None, 4: None}
        self.events = collections.deque(maxlen=300)
        self.rawlog = collections.deque(maxlen=400)
        self.activity = collections.deque([0] * 60, maxlen=60)  # llamadas/min
        self.activity_net = {}                                   # lo mismo por red (doble red, canales DMR)
        self.started = time.time()
        self.calls_today = 0
        self.sds_today = 0
        self.subs = []                 # colas SSE
        self.users = {}                # issi -> {callsign, name, region}  (users.csv, manda sobre RadioID)
        self.rf = {}                   # tx_visual / tx_quality / sdr_health del motor
        self.link = "sin conectar"     # estado del enlace con el motor
        self.link_ok = False
        self.brew = None               # True/False según el motor, None = desconocido
        self.calls = {}                # call_id -> (ts, gssi)
        self.segs = {}                 # ts -> tramo en curso (quién habla ahora) para Last Heard
        self.emerg = {}                # issi -> emergencia activa (estado de emergencia o llamada de emergencia)
        self.pos = {}                  # issi -> (lat, lon, t) última posición LIP recibida por RF
        # quién habla en MMDVM (modos dmr y both): 1 y 2 = slots DMR, "ysf", "nxdn"
        self.dmr = {1: None, 2: None, "ysf": None, "nxdn": None}

    def mm_start(self, key, src, dst, source, mode, callsign=None, ts=None, net=""):
        """Empieza un pase MMDVM. src: DMR ID, indicativo YSF o ID NXDN; dst: TG ya formateado."""
        inf = self.info(callsign or src); now = time.time()
        if callsign: inf["callsign"] = callsign
        with self.lock:
            old = self.dmr.get(key)
            if old and old.get("issi") == str(src): return
            self.dmr[key] = {"use": "voz", "mode": mode, "issi": str(src), "callsign": inf["callsign"],
                             "gssi": str(dst or "?"), "since": now, "source": source, "net": str(net or "")[:24],
                             "ts": ts if ts is not None else (key if isinstance(key, int) else 0),
                             "chan": key if isinstance(key, str) and key not in ("ysf", "nxdn") else None, **{k: inf[k] for k in self.PUBLIC if k in inf}}
            seg = dict(self.dmr[key])
            self.calls_today += 1; self.activity[-1] += 1; self._act_net(seg.get("net"))
        if old and LH: LH.add(old, now)
        self.emit("call_start", issi=str(src), callsign=inf["callsign"], gssi=seg["gssi"], ts=seg["ts"], source=source, mode=mode)

    def mm_end(self, key):
        with self.lock: seg = self.dmr.get(key); self.dmr[key] = None
        if not seg: return
        if LH: LH.add(seg, time.time())
        self.emit("call_end", ts=seg["ts"], issi=seg["issi"], callsign=seg["callsign"], gssi=seg["gssi"],
                  dur=round(time.time() - seg["since"], 1), source=seg["source"], mode=seg["mode"])

    def dmr_start(self, slot, src, dst, group, source, ts=None, net=""):
        self.mm_start(slot, src, str(dst or "?") if group else "PC " + str(dst or "?"), source, "dmr", ts=ts, net=net)

    def dmr_end(self, slot, ber=None): self.mm_end(slot)

    def emerg_add(self, issi, kind, dst="", t0=None):
        issi = str(issi)
        with self.lock:
            new = issi not in self.emerg
            e = self.emerg.setdefault(issi, {"issi": issi, "kind": kind, "dst": str(dst or ""), "since": t0 or time.time()})
            if kind == "llamada": e["call"] = True
        if new:
            cs, nm = self.who(issi)
            self.emit("emergency", issi=issi, callsign=cs, dst=str(dst or ""), how=kind)
            self.live({"kind": "emerg"})
        return new

    def emerg_del(self, issi, why):
        issi = str(issi)
        with self.lock: e = self.emerg.pop(issi, None)
        if e:
            self.emit("emergency_end", issi=issi, callsign=self.who(issi)[0], why=why)
            self.live({"kind": "emerg"})
        return e

    def emerg_list(self):
        with self.lock: items = [dict(e) for e in self.emerg.values()]; pos = dict(self.pos)
        for e in items:
            e.update({k: v for k, v in self.info(e["issi"]).items()})
            p = pos.get(e["issi"])
            if p: e["lat"], e["lon"], e["pos_t"] = p
        return sorted(items, key=lambda x: x["since"])

    def live(self, ev):
        """Envía al panel sin guardarlo en el historial (datos RF en tiempo real)."""
        with self.lock: subs = list(self.subs)
        for q in subs:
            try: q.append(ev)
            except Exception: pass

    def emit(self, kind, **data):
        if data.get("issi"):
            for k, v in self.info(data["issi"]).items(): data.setdefault(k, v)
        ev = {"t": time.time(), "kind": kind, **data}
        with self.lock:
            self.events.appendleft(ev)
            subs = list(self.subs)
        if NX: NX.push(ev)
        for q in subs:
            try: q.append(ev)
            except Exception: pass

    def info(self, issi):
        """Datos de un ISSI: users.csv local > RadioID > prefijo del indicativo > prefijo del ID."""
        s = str(issi or ""); u = self.users.get(s, {})
        r = ((RID.lookup(s) if s.isdigit() else RID.lookup_cs(s)) if RID else None) or {}
        cs = u.get("callsign") or r.get("callsign") or s
        name = u.get("name") or " ".join(x for x in (r.get("first"), r.get("last")) if x).strip()
        city = r.get("city", ""); region = u.get("region") or r.get("state", "")
        if region.lower() == city.lower(): region = ""
        cc = (PAIS_EN.get((r.get("country") or "").lower()) or PAIS_ES.get(pais_de(cs).lower())
              or iso_de_issi(s) or "")
        country = PAIS_ISO.get(cc) or r.get("country") or pais_de(cs)
        return {"callsign": cs, "name": name, "city": city, "region": region,
                "country": country, "cc": cc, "dmr": bool(r)}

    def who(self, issi):
        i = self.info(issi)
        return i["callsign"], i["name"]

    PUBLIC = ("name", "city", "region", "country", "cc", "dmr")

    def speaker(self, ts, issi, source):
        """Cambia quien habla dentro de una llamada en curso: cierra su tramo y abre otro."""
        inf = self.info(issi); now = time.time()
        with self.lock:
            slot = self.timeslots.get(ts)
            if not slot: return inf
            slot.update({k: inf[k] for k in self.PUBLIC}, issi=str(issi), callsign=inf["callsign"], source=source)
            old = self.segs.pop(ts, None)
            if old and old.get("issi") == str(issi):      # mismo que ya hablaba: seguir el tramo
                self.segs[ts] = old; old = None
            else:
                self.segs[ts] = dict(slot, ts=(ts - 1) % 4 + 1, since=now)
        if old and LH: LH.add(old, now)
        return inf

    # --- acciones del parser
    def register(self, issi, rssi=None):
        inf = self.info(issi); cs = inf["callsign"]
        with self.lock:
            t = self.terminals.setdefault(str(issi), {"issi": str(issi), "first": time.time(), "regs": 0})
            t.update(inf, last=time.time(), online=True); t["regs"] = (t.get("regs") or 0) + 1
            if rssi is not None:
                try: t["rssi"] = float(rssi); t["rssi_kind"] = "dBm"
                except ValueError: pass
            snap = dict(t)
        if TDB:
            TDB.save(snap)
            if snap.get("rssi") is not None: TDB.sample(issi, snap["rssi"], "dBm")
        self.emit("register", issi=str(issi), callsign=cs)

    def deregister(self, issi):
        with self.lock:
            t = self.terminals.get(str(issi))
            if t: t["online"] = False; t["last"] = time.time()
            snap = dict(t) if t else None
        if TDB and snap: TDB.save(snap)
        self.emit("deregister", issi=str(issi), callsign=self.who(issi)[0])

    def _act_net(self, net):
        """Cuenta la llamada en la gráfica de su red (con el lock ya cogido)."""
        net = str(net or "").strip()[:24]
        if not net: return
        d = self.activity_net.get(net)
        if d is None:
            if len(self.activity_net) >= 8: return
            d = self.activity_net[net] = collections.deque([0] * 60, maxlen=60)
        d[-1] += 1

    def set_carriers(self, n):
        """Huecos de timeslot para n portadoras: claves 1-4 (principal), 5-8 (segunda), 9-12…; 1, 5, 9 = MCCH."""
        with self.lock:
            for k in range(5, 4 * max(1, n) + 1): self.timeslots.setdefault(k, {"use": "MCCH"} if k % 4 == 1 else None)
            for k in [k for k in self.timeslots if k > 4 * max(1, n)]: self.timeslots.pop(k, None)

    def call_start(self, issi, gssi, ts=None, source="rf", net=""):
        inf = self.info(issi) if issi else {"callsign": "Red"}; cs = inf["callsign"]
        with self.lock:
            if ts is None:
                ts = next((n for n in (2, 3, 4) if self.timeslots[n] is None), 2)
            self.timeslots[ts] = {"use": "voz", "issi": str(issi or ""), "callsign": cs,
                                  "gssi": str(gssi or "?"), "since": time.time(), "source": source, "net": net or "",
                                  **{k: inf[k] for k in self.PUBLIC if k in inf}}
            self.calls_today += 1
            self.activity[-1] += 1; self._act_net(net)
            if issi and str(issi) in self.terminals:
                self.terminals[str(issi)]["last"] = time.time()
            old = self.segs.pop(ts, None)
            self.segs[ts] = dict(self.timeslots[ts], ts=(ts - 1) % 4 + 1)
        if old and LH: LH.add(old, time.time())
        self.emit("call_start", issi=str(issi or ""), callsign=cs, gssi=str(gssi or "?"), ts=ts, source=source)

    def call_end(self, gssi=None, issi=None, key=None):
        with self.lock:
            hit = None
            for n in ([key] if key in self.timeslots else [k for k in sorted(self.timeslots) if k % 4 != 1]):
                s = self.timeslots[n]
                if s and s.get("use") == "MCCH": continue
                if s and (gssi is None or s["gssi"] in (str(gssi), "?")):
                    hit = (n, s); self.timeslots[n] = None; break
        if hit:
            n, s = hit
            with self.lock: seg = self.segs.pop(n, None)
            if seg and LH: LH.add(seg, time.time())
            self.emit("call_end", ts=n, issi=s.get("issi", ""), callsign=s["callsign"], gssi=str(gssi or s["gssi"]),
                      dur=round(time.time() - s["since"], 1), source=s["source"])

    def sds(self, src, dst, text):
        with self.lock: self.sds_today += 1
        self.emit("sds", issi=str(src), callsign=self.who(src)[0], dst=str(dst), text=text)

    def snapshot(self):
        with self.lock:
            now = time.time()
            for t in self.terminals.values():
                if t.get("online") and now - t.get("last", 0) > 1800:
                    t["online"] = False
            return {"terminals": sorted(self.terminals.values(), key=lambda x: -x.get("last", 0)),
                    "timeslots": self.timeslots,
                    # la voz va al Last Heard; aquí el registro de la estación (altas, SDS, avisos, sistema)
                    "events": [e for e in self.events if e["kind"] not in ("call_start", "call_end", "speaker")][:120],
                    "activity": list(self.activity), "uptime": now - self.started,
                    "activity_net": {k: list(v) for k, v in self.activity_net.items()},
                    "calls_today": self.calls_today, "sds_today": self.sds_today,
                    "dmr": {k: (dict(v) if v else None) for k, v in self.dmr.items()}}

S = State()

LIP_RE = re.compile(r"LIP position:\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)")

# --------------------------------------------------------------- config
def load_json(path, default):
    try:
        with open(path) as f: return json.load(f)
    except Exception: return default

def deep_merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out

class Config:
    def __init__(self, etc):
        self.etc = etc
        self.path = os.path.join(etc, "eastation.json")
        loaded = load_json(self.path, {})
        self.data = deep_merge(DEFAULT_CFG, loaded)
        if loaded and "setup" not in loaded: self.data["setup"] = {"done": True}   # instalación anterior: ya configurada
        if not self.data["engine_dash"]["password"]:
            import secrets
            self.data["engine_dash"]["password"] = secrets.token_hex(16)
            self._dirty = True
        if not self.data["profiles"]:            # primer arranque: perfil desde la red actual
            n = self.data["network"]
            self.data["profiles"] = [{"id": "mi-core", "name": "Mi core",
                **{k: n[k] for k in PROFILE_NET_KEYS}, "talkgroups": list(self.data["talkgroups"])}]
            self.data["active_profile"] = "mi-core"

    # ---- perfiles
    def profile(self, pid):
        return next((p for p in self.data["profiles"] if p["id"] == pid), None)

    def upsert_profile(self, p):
        p = dict(p)
        name = (p.get("name") or "").strip()
        if not name or not (p.get("core_host") or "").strip():
            raise ValueError("El perfil necesita nombre y servidor")
        pid = p.get("id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "perfil"
        old = self.profile(pid)
        if not p.get("id"):                      # nuevo: id único
            base, i = pid, 2
            while self.profile(pid): pid = f"{base}-{i}"; i += 1
            old = None
        if p.get("core_pass") == MASK: p["core_pass"] = old.get("core_pass", "") if old else ""
        clean = {"id": pid, "name": name}
        for k in PROFILE_NET_KEYS:
            v = p.get(k, (old or {}).get(k, self.data["network"][k]))
            if k in ("mcc", "mnc", "core_port"): clean[k] = int(v)
            elif k == "core_tls": clean[k] = v in (True, "true", "1", 1, "on")
            else: clean[k] = str(v).strip()
        tgs = p.get("talkgroups", (old or {}).get("talkgroups", []))
        clean["talkgroups"] = [int(t) for t in tgs if str(t).strip().isdigit()]
        # temporizadores propios del perfil (vacío = usar el común)
        ptm = p.get("timers", (old or {}).get("timers", {})) or {}
        clean["timers"] = {}
        for k, v in ptm.items():
            if k not in self.data["timers"] or v in (None, ""): continue
            if k in TIMER_BOOL: clean["timers"][k] = v in (True, "true", "1", 1)
            else:
                e = check_range("timers", k, v)
                if e: raise ValueError(e)
                clean["timers"][k] = int(v)
        if old: self.data["profiles"][self.data["profiles"].index(old)] = clean
        else: self.data["profiles"].append(clean)
        return clean

    def delete_profile(self, pid):
        if pid == self.data["active_profile"]:
            raise ValueError("No puedes borrar el perfil activo")
        self.data["profiles"] = [p for p in self.data["profiles"] if p["id"] != pid]

    def activate_profile(self, pid):
        p = self.profile(pid)
        if not p: raise ValueError("Perfil no encontrado")
        for k in PROFILE_NET_KEYS: self.data["network"][k] = p[k]
        if p.get("talkgroups"): self.data["talkgroups"] = list(p["talkgroups"])
        self.data["active_profile"] = pid
        return p

    def save(self):
        os.makedirs(self.etc, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f: json.dump(self.data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.path)

    def public(self):
        d = json.loads(json.dumps(self.data))
        d["network"]["core_pass"] = MASK if d["network"].get("core_pass") else ""
        for p in d["profiles"]:
            p["core_pass"] = MASK if p.get("core_pass") else ""
        d["web"] = {"admin_user": d["web"]["admin_user"]}
        sv = d.get("services", {})
        for sec, k in SERVICE_SECRETS:
            if sv.get(sec, {}).get(k): sv[sec][k] = MASK
        d.pop("engine_dash", None)
        if d.get("dmr", {}).get("network", {}).get("password"): d["dmr"]["network"]["password"] = MASK
        if d.get("dmr", {}).get("network", {}).get("bm_api_key"): d["dmr"]["network"]["bm_api_key"] = MASK
        if (d.get("nextion") or {}).get("esp32", {}).get("password"): d["nextion"]["esp32"]["password"] = MASK
        for x in d.get("dmr", {}).get("networks2") or []:
            if x.get("password"): x["password"] = MASK
        for x in d.get("dmr", {}).get("extra") or []:
            if (x.get("net") or {}).get("password"): x["net"]["password"] = MASK
        return d

# ------------------------------------------------------ copia de seguridad
BACKUP_FILES = ("users.csv", "patterns.json")
# grupos que se pueden elegir al importar -> claves de la configuración
BACKUP_PARTS = {
    "station": ("station",),
    "network": ("network", "profiles", "active_profile", "talkgroups", "brew_features"),
    "rf": ("rf",),
    "cell": ("cell", "timers", "advanced"),
    "nextion": ("nextion",),
    "extras": ("radioid", "update", "lastheard", "health"),
    "services": ("services",),
    "web": ("web",),
    "wifi": (),            # redes Wi-Fi guardadas (NetworkManager), no van en eastation.json
}

def wifi_export():
    """Redes Wi-Fi guardadas, con su clave, para la copia de seguridad."""
    out = []
    if not shutil.which("nmcli"): return out
    ok, lst = _run(["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show"])
    for line in (lst.splitlines() if ok else []):
        f = _nm_split(line)
        if len(f) < 2 or "wireless" not in f[1]: continue
        ok, det = _run(["nmcli", "-s", "-t", "-f", "802-11-wireless.ssid,802-11-wireless.hidden,"
                        "802-11-wireless-security.key-mgmt,802-11-wireless-security.psk,connection.autoconnect",
                        "connection", "show", f[0]])
        d = {}
        for l in (det.splitlines() if ok else []):
            kv = _nm_split(l); d[kv[0]] = ":".join(kv[1:])
        if d.get("802-11-wireless.ssid"):
            out.append({"name": f[0], "ssid": d["802-11-wireless.ssid"], "hidden": d.get("802-11-wireless.hidden") == "yes",
                        "key_mgmt": d.get("802-11-wireless-security.key-mgmt", ""), "psk": d.get("802-11-wireless-security.psk", ""),
                        "auto": d.get("connection.autoconnect", "yes") != "no"})
    return out

def wifi_import(nets):
    """Añade las redes de la copia que no existan (por SSID); no borra ni activa ninguna."""
    if not shutil.which("nmcli"): return 0, ["nmcli no disponible"]
    have = {n.get("ssid") for n in wifi_export()}; added, errs = 0, []
    for n in nets or []:
        ssid = str(n.get("ssid", ""))[:32]
        if not ssid or ssid in have: continue
        args = ["nmcli", "connection", "add", "type", "wifi", "con-name", str(n.get("name") or ssid)[:64], "ifname", "*", "ssid", ssid,
                "connection.autoconnect", "yes" if n.get("auto", True) else "no"]
        if n.get("hidden"): args += ["802-11-wireless.hidden", "yes"]
        if n.get("psk"): args += ["wifi-sec.key-mgmt", str(n.get("key_mgmt") or "wpa-psk"), "wifi-sec.psk", str(n["psk"])]
        ok, out = _run(args)
        if ok: added += 1
        else: errs.append(f"{ssid}: {out[-80:]}")
    return added, errs

def make_backup(cfg):
    conf = json.loads(json.dumps(cfg.data)); conf.pop("engine_dash", None); conf.pop("engine", None)
    files = {}
    for fn in BACKUP_FILES:
        try:
            with open(os.path.join(cfg.etc, fn), encoding="utf-8") as f: files[fn] = f.read()
        except OSError: pass
    try: wifi = wifi_export()
    except Exception: wifi = []
    return {"eastation_backup": 1, "version": VERSION, "wifi": wifi, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "hostname": os.uname().nodename, "callsign": cfg.data["station"].get("callsign", ""),
            "config": conf, "files": files}

def restore_backup(cfg, b, parts, files):
    """Devuelve (config nueva, ficheros a escribir) sin guardar nada; lanza ValueError si no vale."""
    if not isinstance(b, dict) or b.get("eastation_backup") != 1 or not isinstance(b.get("config"), dict):
        raise ValueError("no es una copia de EA Station")
    new = json.loads(json.dumps(cfg.data)); src = b["config"]
    for part in parts:
        for k in BACKUP_PARTS.get(part, ()):
            if k not in src: continue
            new[k] = deep_merge(DEFAULT_CFG[k], src[k]) if isinstance(DEFAULT_CFG.get(k), dict) and isinstance(src[k], dict) else src[k]
    if "network" in parts and new.get("profiles") and not any(p.get("id") == new.get("active_profile") for p in new["profiles"]):
        new["active_profile"] = new["profiles"][0]["id"]
    if new.get("update", {}).get("repo") == "ea7bw1809/eastation":     # copia de EA Station normal
        new["update"]["repo"] = "ea7bw1809/eastation-multi"
    errs = validate(new)
    if errs: raise ValueError("; ".join(errs))
    out = {}
    for fn in files:
        if fn in BACKUP_FILES and isinstance((b.get("files") or {}).get(fn), str):
            txt = b["files"][fn]
            if fn.endswith(".json"): json.loads(txt)
            out[fn] = txt
    return new, out

def _tv(v):
    """Valor Python -> TOML."""
    if isinstance(v, bool): return "true" if v else "false"
    if isinstance(v, (int, float)): return repr(v)
    if isinstance(v, (list, tuple)): return "[" + ", ".join(_tv(x) for x in v) + "]"
    return json.dumps(str(v), ensure_ascii=False)

TIMER_BOOL = ("release_group_on_same_speaker_retake", "lu_after_outage", "recover_after_restart")

def effective_timers(c):
    """Temporizadores comunes + los que sobrescribe el perfil activo."""
    tm = dict(c["timers"])
    prof = next((p for p in c.get("profiles", []) if p["id"] == c.get("active_profile")), None)
    if prof: tm.update({k: v for k, v in (prof.get("timers") or {}).items() if k in tm})
    return tm

def check_range(sec, key, v):
    lo, hi, zero = RANGES[(sec, key)]
    try: v = int(v)
    except Exception: return f"{key}: no es un número"
    if not ((zero and v == 0) or lo <= v <= hi):
        return f"{key}: {v} fuera de rango ({'0 o ' if zero else ''}{lo}–{hi})"

def multicell_errors(c):
    """Reglas del motor para [[cells]]: ids 1-7, portadoras distintas, todas con `device`."""
    mc = c.get("multicell") or {}
    if not mc.get("enabled"): return []
    errs, ids = [], set()
    def carrier(dl, off): return int(round((int(dl) - int(off) - 400_000_000) / 25_000))
    carriers = {carrier(c["rf"]["dl_freq_hz"], c["cell"]["freq_offset"])}
    if not str(c["rf"].get("device") or "").strip(): errs.append("Varias celdas: la celda principal necesita su `device` (Radio → Hardware)")
    for x in mc.get("cells", []):
        try: i = int(x["id"])
        except Exception: errs.append("Celda sin id"); return
        if not 1 <= i <= 7: errs.append(f"Celda {i}: el id va de 1 a 7")
        if i in ids: errs.append(f"Celda {i}: id repetido")
        ids.add(i)
        if not str(x.get("device") or "").strip(): errs.append(f"Celda {i}: falta el SDR (device)")
        try: cr = carrier(x["dl_freq_hz"], c["cell"]["freq_offset"])
        except Exception: errs.append(f"Celda {i}: frecuencia no válida"); return
        if x.get("enabled", True):
            if cr in carriers: errs.append(f"Celda {i}: la portadora coincide con otra celda")
            carriers.add(cr)
        try:
            if not 0 <= int(x.get("colour_code", 1)) <= 63: errs.append(f"Celda {i}: colour code 0–63")
        except Exception: errs.append(f"Celda {i}: colour code no válido")
    return errs

def validate(c):
    errs = multicell_errors(c)
    if is_pluto(c) and radio_mode(c) != "tetra" and c["rf"].get("enabled"):
        errs.append("La Pluto solo va en modo TETRA: los modos DMR/YSF/NXDN usan el repartidor del SXceiver")
    for p in c.get("profiles", []):
        for k, v in (p.get("timers") or {}).items():
            if ("timers", k) in RANGES:
                e = check_range("timers", k, v)
                if e: errs.append(f"Perfil «{p['name']}» · {e}")
    eff = {"timers": effective_timers(c)}
    for (sec, key), (lo, hi, zero) in RANGES.items():
        v = (eff.get(sec) or c[sec]).get(key)
        try: v = int(v)
        except Exception: errs.append(f"{key}: no es un número"); return
        if not ((zero and v == 0) or lo <= v <= hi):
            errs.append(f"{key}: {v} fuera de rango ({'0 o ' if zero else ''}{lo}–{hi})")
    if c["cell"]["freq_offset"] not in (0, 6250, -6250, 12500):
        errs.append("freq_offset debe ser 0, 6250, -6250 o 12500")
    dl = int(c["rf"]["dl_freq_hz"])
    if not 400_000_000 <= dl < 500_000_000: errs.append("La frecuencia DL debe estar en la banda de 400 MHz")
    return errs

SERVICE_SECRETS = (("dapnet", "password"), ("dapnet", "rwth_core_authkey"), ("sip", "password"))
USTATUS_ACTIONS = ("ip", "temp", "info", "restart", "shutdown", "kick_all")

def services_toml(sv):
    """Secciones de los servicios del motor; solo se escriben las que están activadas."""
    L = []
    wx, ap = sv["wx"], sv["aprs_wx"]
    aprs_on = ap.get("enabled") and str(ap.get("apikey", "")).strip()
    if wx.get("enabled") or aprs_on:
        L += ["", "[wx_service]", "enabled = true", f"service_issi = {int(wx['service_issi'])}",
              f"periodic_enabled = {_tv(bool(wx['periodic_enabled'] and wx['periodic_icao']))}",
              f"periodic_issi = {int(wx['periodic_issi'])}", f"periodic_is_group = {_tv(bool(wx['periodic_is_group']))}",
              f"periodic_icao = {_tv(str(wx['periodic_icao']).upper())}", f"periodic_interval_secs = {int(wx['periodic_interval_secs'])}"]
    if aprs_on:
        L += ["", "[aprs_wx]", f"apikey = {_tv(ap['apikey'].strip())}", f"default_call = {_tv(ap['default_call'].upper())}",
              f"max_age_secs = {int(ap['max_age_secs'])}", f"periodic_enabled = {_tv(bool(ap['periodic_enabled']))}",
              f"periodic_call = {_tv(ap['periodic_call'].upper())}", f"periodic_dest = {int(ap['periodic_dest'])}",
              f"periodic_is_group = {_tv(bool(ap['periodic_is_group']))}", f"periodic_interval_secs = {int(ap['periodic_interval_secs'])}"]
    dp = sv["dapnet"]
    if dp.get("enabled"):
        L += ["", "[dapnet]", "enabled = true"] + [f"{k} = {_tv(dp[k])}" for k in
              ("api_url", "username", "password", "poll_interval_secs", "forward_sds", "sds_dest_issi",
               "sds_dest_is_group", "rwth_core_enabled", "rwth_core_callsign", "rwth_core_authkey")]
    ga = sv["geoalarm"]
    if ga.get("enabled"):
        L += ["", "[geoalarm]", "enabled = true", f"flowstation_lat = {float(ga['lat'])}", f"flowstation_lon = {float(ga['lon'])}",
              f"radius_m = {float(ga['radius_m'])}", f"cooldown_secs = {int(ga['cooldown_secs'])}",
              "trigger_tetra = true", "trigger_meshcom = false", f"forward_sds = {_tv(int(ga['sds_dest_issi']) > 0)}",
              f"sds_dest_issi = {int(ga['sds_dest_issi'])}", f"sds_dest_is_group = {_tv(bool(ga['sds_dest_is_group']))}",
              f"tetra_issi_whitelist = {_tv([int(x) for x in ga['tetra_issi_whitelist']])}",
              f"tetra_issi_blacklist = {_tv([int(x) for x in ga['tetra_issi_blacklist']])}"]
    sp = sv["sip"]
    if sp.get("enabled"):
        L += ["", "[asterisk]", "enabled = true"] + [f"{k} = {_tv(sp[k])}" for k in
              ("outbound_prefix", "strip_outbound_prefix", "inbound_prefix", "register", "codec", "service_numbers",
               "remote_host", "remote_port", "bind_port", "contact_host", "from_domain", "local_user", "auth_user",
               "password", "realm")]
    return L

def clean_service(sec, cur, body):
    """Valida y normaliza lo que llega del panel para un servicio. Lanza ValueError."""
    d = dict(cur)
    def num(k, lo, hi, flt=False):
        try: v = float(body[k]) if flt else int(float(body[k]))
        except Exception: raise ValueError(f"{k}: no es un número")
        if not (lo <= v <= hi): raise ValueError(f"{k}: fuera de rango ({lo}–{hi})")
        d[k] = v
    def ids(k):
        v = body[k]
        if isinstance(v, str): v = [x for x in re.split(r"[\s,;]+", v) if x]
        try: out = sorted({int(x) for x in v})
        except Exception: raise ValueError(f"{k}: pon números separados por comas")
        if any(not (1 <= x <= 16777215) for x in out): raise ValueError(f"{k}: ISSI fuera de rango")
        d[k] = out
    for k, v in body.items():
        if k not in cur: continue
        if (sec, k) in SERVICE_SECRETS and v == MASK: continue
        if isinstance(cur[k], bool): d[k] = bool(v)
        elif k in ("authorized_issis", "tetra_issi_whitelist", "tetra_issi_blacklist"): ids(k)
        elif k == "service_numbers":
            v = [x for x in re.split(r"[\s,;]+", v) if x] if isinstance(v, str) else list(v)
            if any(not re.fullmatch(r"[0-9A-Za-z*#+]{1,20}", str(x)) for x in v): raise ValueError("números SIP no válidos")
            d[k] = [str(x) for x in v]
        elif k == "commands":
            out, seen = [], set()
            for cm in v or []:
                try: code = int(cm["status_code"])
                except Exception: raise ValueError("código de estado no válido")
                act = str(cm.get("action", ""))
                if not (0 <= code <= 65535) or act not in USTATUS_ACTIONS: raise ValueError(f"orden no válida: {code} {act}")
                if code in seen: raise ValueError(f"código {code} repetido")
                seen.add(code); out.append({"status_code": code, "action": act})
            d[k] = out
        elif k in ("lat",): num(k, -90, 90, True)
        elif k in ("lon",): num(k, -180, 180, True)
        elif k == "radius_m": num(k, 10, 100000, True)
        elif k in ("periodic_interval_secs",): num(k, 300, 86400)
        elif k in ("cooldown_secs", "max_age_secs"): num(k, 0, 86400)
        elif k == "poll_interval_secs": num(k, 10, 3600)
        elif k in ("remote_port", "bind_port"): num(k, 1, 65535)
        elif isinstance(cur[k], (int, float)): num(k, 0, 16777215)
        else: d[k] = str(v).strip()[:200]
    if sec == "wx" and d["periodic_icao"] and not re.fullmatch(r"[A-Za-z]{4}", d["periodic_icao"]):
        raise ValueError("el código ICAO son 4 letras (p. ej. LEBA)")
    if sec in ("ustatus", "sdscmd") and d["enabled"] and not d["authorized_issis"]:
        raise ValueError("pon al menos un ISSI autorizado")
    if sec == "aprs_wx" and d["enabled"] and not d["apikey"]: raise ValueError("falta la clave API de aprs.fi")
    if sec == "dapnet" and d["enabled"] and not (d["username"] or d["rwth_core_enabled"]):
        raise ValueError("pon el usuario de hampager.de o activa el núcleo RWTH")
    if sec == "sip" and d["enabled"] and not (d["remote_host"] and d["service_numbers"]):
        raise ValueError("pon el servidor Asterisk y al menos un número")
    return d

def _rereg(tm):
    """reregister_minutes del motor: 0 = no; si no, entre 10 y 600."""
    v = int(tm.get("reregister_minutes") or 0)
    return 0 if v <= 0 else max(10, min(600, v))

RECOVERY_CACHE = "/var/lib/eastation/recovery_cache.json"

def build_engine_toml(cfg):
    """Genera el config.toml completo del motor (formato FlowStation/BlueStation 0.6)."""
    c = cfg.data; rf, cell, net = c["rf"], c["cell"], c["network"]
    tm = effective_timers(c)
    dl = int(rf["dl_freq_hz"]); dx = int(rf["duplex_hz"]); ul = dl + dx
    off = int(cell["freq_offset"])
    main_carrier = int(round((dl - off - 400_000_000) / 25_000))
    L = ["# Generado por EA Station Multi " + VERSION + " - no editar a mano (usa el panel)",
         'config_version = "0.6"', 'stack_mode = "Bs"', f'service_name = {_tv(c["engine"]["unit"].replace(".service", ""))}']
    if multinet_cells(c): L.append('network = "principal"')     # tiene que ir antes de la primera tabla
    L += ["",
         "[phy_io]", f'backend = {_tv("SoapySdr" if rf["enabled"] else "None")}', "",
         "[phy_io.soapysdr]", f"tx_freq = {dl}", f"rx_freq = {ul}"]
    if radio_mode(c) == "both":
        # el SXceiver lo tiene ea-sdrhub; el motor entra por el módulo eahub (la corrección ppm la hace el hub)
        L += ["ppm_err = 0.0", f"sample_rate = {HUB_FS}", 'device = "driver=eahub"']
    else:
        L.append(f"ppm_err = {float(rf['ppm_err'])}")
        mnet0 = multinet_cells(c)
        if mnet0:                # las portadoras comparten el SXceiver: misma Fs y mismo centro
            fs, ctx, crx = multinet_plan(c, mnet0)
            L += [f"sample_rate = {fs}", f"tx_center_freq = {ctx}", f"rx_center_freq = {crx}"]
            if not str(rf.get("device") or "").strip(): L.append('device = "driver=sx"')
        elif int(rf.get("sample_rate") or 0) > 0: L.append(f"sample_rate = {int(rf['sample_rate'])}")
        for k in ("device", "rx_antenna", "tx_antenna"):
            if str(rf.get(k) or "").strip(): L.append(f"{k} = {_tv(rf[k].strip())}")
    for k, v in (rf.get("gains") or {}).items():
        if re.fullmatch(r"[rt]x_gain_[A-Za-z0-9_]+", k): L.append(f"{k} = {float(v)}")
    L += ["", "[net_info]", f"mcc = {int(net['mcc'])}", f"mnc = {int(net['mnc'])}", "",
          "[cell_info]", f"freq_band = {int(cell['freq_band'])}", f"main_carrier = {main_carrier}"]
    idx = DUPLEX_400.get(abs(dx))
    if idx is not None:      # separación estándar: va en SYSINFO y el terminal sabe dónde transmitir
        L.append(f"duplex_spacing = {idx}")
    else:                    # no estándar: solo vale si los terminales tienen esa tabla personalizada
        L += [f"duplex_spacing = {int(cell['duplex_spacing'])}", f"custom_duplex_spacing = {abs(dx)}"]
    L += [f"freq_offset = {off}", f"reverse_operation = {_tv(dx > 0)}",
          f"location_area = {int(cell['location_area'])}", f"colour_code = {int(cell['colour_code'])}"]
    if cell.get("timezone"): L.append(f"timezone = {_tv(cell['timezone'])}")
    L += [f"local_ssi_ranges = {_tv(cell['local_ssi_ranges'])}",
          f"system_wide_services = {_tv(bool(cell['system_wide_services']))}",
          f"late_entry_supported = {_tv(bool(cell.get('late_entry_supported', True)))}",
          f"voice_service = {_tv(bool(cell['voice_service']))}", "# temporizadores"]
    for k in ("hangtime_secs", "call_timeout_secs", "ul_inactivity_secs", "periodic_registration_secs"):
        L.append(f"{k} = {int(tm[k])}")
    L.append(f"release_group_on_same_speaker_retake = {_tv(bool(tm['release_group_on_same_speaker_retake']))}")
    L.append("# servicios anunciados (SYSINFO)")
    for k, v in cell["flags"].items(): L.append(f"{k} = {_tv(bool(v))}")
    rs = cell["reselect"]
    if rs.get("enabled"):
        L += ["", "[cell_info.cell_reselect]"] + [f"{k} = {int(rs[k])}" for k in
              ("slow_threshold_db", "fast_threshold_db", "slow_hysteresis_db", "fast_hysteresis_db")]
    if str(cell.get("home_text") or "").strip():
        L += ["", "[cell_info.home_mode_display]", "source_issi = 16777215",
              f"interval_multiframes = {int(cell['home_interval'])}", "protocol_id = 220",
              'text_coding_scheme = "LATIN"', f"text = {_tv(cell['home_text'].strip())}"]
    us = c["services"]["ustatus"]
    if us.get("enabled") and us.get("commands"):
        L += ["", "[cell_info.sds_command_control]", f"authorized_issis = {_tv([int(x) for x in us['authorized_issis']])}"]
        for cm in us["commands"]:
            L += ["", "[[cell_info.sds_command_control.commands]]", f"status_code = {int(cm['status_code'])}",
                  f"action = {_tv(cm['action'])}"]
    # El motor de Bost FlowStation trae su propio panel: lo dejamos solo en local y en otro
    # puerto para que no choque con el de EA Station (puerto 80).
    ed = c["engine_dash"]
    L += ["", "[dashboard]", "port = 0", f"https_port = {int(ed['port'])}", 'bind = "127.0.0.1"',
          f"username = {_tv(ed['user'])}", f"password = {_tv(ed['password'])}"]
    L += ["", "[security]", f"issi_whitelist = {_tv([int(x) for x in cell['issi_whitelist']])}"]
    # Recuperación tras reiniciar el motor: al reiniciar se pierde la lista de walkies registrados
    # y los que siguen enganchados a la celda no se enteran (se quedan sordos hasta pulsar PTT).
    # Con [recovery] el motor guarda la lista en disco y al arrancar les pide que se registren.
    if "[recovery]" not in (c.get("advanced") or {}).get("extra_toml", ""):
        L += ["", "[recovery]", f"enabled = {_tv(bool(tm.get('recover_after_restart', True)))}",
              f"cache_path = {_tv(RECOVERY_CACHE)}", "reactive_enabled = true",
              # Con un solo walkie el motor le repite la orden en cada trama (unas 150 en 8 s) y
              # todas quedan en cola con acuse: tapan el alta real y el walkie tarda ~2 min en
              # entrar. Una sola orden basta: la capa de enlace ya la reintenta 3 veces.
              "max_replay_attempts = 1"]
    mnet = multinet_cells(c)
    if mnet:                     # varias redes: cada portadora con su MCC/MNC y su core
        nets = [("principal", net)] + [(f"red{i + 1}", p) for i, (p, _) in enumerate(mnet)]
        for name, n in nets:
            L += ["", f"[networks.{name}]", f"mcc = {int(n['mcc'])}", f"mnc = {int(n['mnc'])}"]
            if (n.get("core_host") or "").strip():
                u = str(n.get("core_user") or "")
                L += [f"[networks.{name}.brew]", f"host = {_tv(n['core_host'].strip())}", f"port = {int(n['core_port'])}",
                      f"tls = {_tv(bool(n.get('core_tls', True)))}",
                      f"username = {u if u.isdigit() else _tv(u)}", f"password = {_tv(n.get('core_pass', ''))}",
                      f"reconnect_delay_secs = {int(tm['reconnect_delay_secs'])}",
                      f"backhaul_hysteresis_secs = {int(tm['backhaul_hysteresis_secs'])}", f"reregister_minutes = {_rereg(tm)}"]
                for k, v in c["brew_features"].items(): L.append(f"{k} = {_tv(bool(v))}")
    elif net.get("core_host"):
        user = str(net.get("core_user") or "")
        if multicore_active(c):      # el motor habla con el repartidor local, que reparte los grupos entre los cores
            L += ["", "[brew]", 'host = "127.0.0.1"', f"port = {MUX_PORT}", "tls = false",
                  f"username = {user if user.isdigit() else 1}", 'password = "local"',
                  "reconnect_delay_secs = 5",
                  f"backhaul_hysteresis_secs = {int(tm['backhaul_hysteresis_secs'])}", f"reregister_minutes = {_rereg(tm)}"]
        else: L += ["", "[brew]", f"host = {_tv(net['core_host'])}", f"port = {int(net['core_port'])}",
              f"tls = {_tv(bool(net.get('core_tls', True)))}",
              f"username = {user if user.isdigit() else _tv(user)}", f"password = {_tv(net.get('core_pass', ''))}",
              f"reconnect_delay_secs = {int(tm['reconnect_delay_secs'])}",
              f"backhaul_hysteresis_secs = {int(tm['backhaul_hysteresis_secs'])}", f"reregister_minutes = {_rereg(tm)}"]
        for k, v in c["brew_features"].items(): L.append(f"{k} = {_tv(bool(v))}")
    L += services_toml(c["services"])
    if mnet:
        fs, ctx, crx = multinet_plan(c, mnet)
        dev = (rf.get("device") or "").strip() or "driver=sx"
        for i, (p, xdl) in enumerate(mnet):
            L += ["", "[[cells]]", f"id = {i + 1}", f'network = "red{i + 1}"', "", "[cells.cell_info]",
                  f"main_carrier = {int(round((xdl - off - 400_000_000) / 25_000))}",
                  f"colour_code = {int(cell['colour_code'])}",
                  "", "[cells.soapysdr]", f"device = {_tv(dev)}", f"tx_freq = {xdl}", f"rx_freq = {xdl + dx}",
                  f"sample_rate = {fs}", f"tx_center_freq = {ctx}", f"rx_center_freq = {crx}",
                  f"ppm_err = {float(rf['ppm_err'])}"]
            for k, v in (rf.get("gains") or {}).items():
                if re.fullmatch(r"[rt]x_gain_[A-Za-z0-9_]+", k): L.append(f"{k} = {float(v)}")
    mc = c.get("multicell") or {}
    if mc.get("enabled") and radio_mode(c) != "both" and not mnet:
        for x in mc.get("cells", []):
            xdl = int(x["dl_freq_hz"]); xdx = int(x.get("duplex_hz", dx))
            L += ["", "[[cells]]", f"id = {int(x['id'])}", f"enabled = {_tv(bool(x.get('enabled', True)))}",
                  "", "[cells.cell_info]",
                  f"main_carrier = {int(round((xdl - off - 400_000_000) / 25_000))}",
                  f"colour_code = {int(x.get('colour_code', cell['colour_code']))}"]
            if int(x.get("location_area") or 0) > 0: L.append(f"location_area = {int(x['location_area'])}")
            L += ["", "[cells.soapysdr]", f"device = {_tv(str(x['device']).strip())}", f"tx_freq = {xdl}", f"rx_freq = {xdl + xdx}"]
            if x.get("ppm_err") not in (None, ""): L.append(f"ppm_err = {float(x['ppm_err'])}")
    extra = (c["advanced"].get("extra_toml") or "").strip()
    if extra: L += ["", "# ---- TOML extra (Ajustes > Avanzado)", extra]
    return "\n".join(L) + "\n"

def apply_engine(cfg):
    """Tras escribir el config: aplicarlo en caliente si el motor puede; si no, reiniciar la BTS."""
    unit = cfg.data["engine"]["unit"]
    if rfkill_on(): return True, "Guardado. RF KILL activo: la BTS sigue sin emitir hasta que lo quites"
    if ENG and S.link_ok:
        try:
            ok, body = ENG.post("/api/config/reload", {})
            r = json.loads(body) if ok else {}
            if r.get("applied"): return True, "Aplicado en caliente, sin cortar la BTS"
            why = ", ".join(r.get("restart") or []) or r.get("error") or ""
        except Exception as e: why = str(e)[:80]
    else: why = ""
    ok, msg = systemctl("restart", unit)
    return ok, (("BTS reiniciada" + (f" (hace falta por: {why})" if why else "")) if ok else msg)

def render_engine_config(cfg):
    """Valida, genera y escribe el config del motor. Guarda .bak del anterior."""
    errs = validate(cfg.data)
    if errs: return False, "; ".join(errs)
    out = build_engine_toml(cfg)
    try:
        import tomllib; tomllib.loads(out)          # comprobar que es TOML válido
    except ImportError: pass
    except Exception as e: return False, "TOML inválido (revisa el TOML extra): " + str(e)
    dst = cfg.data["engine"]["output"]
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if os.path.exists(dst): shutil.copy2(dst, dst + ".bak")
    tmp = dst + ".tmp"
    with open(tmp, "w") as f: f.write(out)
    os.chmod(tmp, 0o600); os.replace(tmp, dst)
    try: apply_brewmux(cfg.data)
    except Exception as e: print("repartidor Brew:", e, file=sys.stderr, flush=True)
    try: ensure_engine_lu_dropin(cfg.data)
    except Exception as e: print("re-registro tras caída:", e, file=sys.stderr, flush=True)
    return True, dst

BM_API = "https://api.brandmeister.network/v2/master/"
BM_CACHE = "/var/lib/eastation/bm-masters.json"
_bm_lock = threading.Lock()

def bm_masters(demo=False):
    """Lista de másters de BrandMeister [{id, country, address}], guardada una semana en disco."""
    if demo:
        return [{"id": 2141, "country": "ES", "address": "master.ejemplo.net"},
                {"id": 2682, "country": "PT", "address": "master2.ejemplo.net"},
                {"id": 2081, "country": "FR", "address": "master3.ejemplo.net"}]
    import urllib.request
    with _bm_lock:
        old = None
        try:
            with open(BM_CACHE) as f: old = json.load(f)
            if time.time() - os.path.getmtime(BM_CACHE) < 7 * 86400: return old
        except Exception: pass
        try:
            req = urllib.request.Request(BM_API, headers={"User-Agent": "EAStationMulti/" + VERSION})
            with urllib.request.urlopen(req, timeout=20) as r: data = json.loads(r.read().decode())
            out = sorted(({"id": int(x["id"]), "country": str(x.get("country") or "")[:2].upper(), "address": str(x["address"])[:80]}
                          for x in data if isinstance(x, dict) and x.get("id") and x.get("address")), key=lambda x: x["id"])
            if out:
                os.makedirs(os.path.dirname(BM_CACHE), exist_ok=True)
                with open(BM_CACHE + ".tmp", "w") as f: json.dump(out, f)
                os.replace(BM_CACHE + ".tmp", BM_CACHE)
                return out
        except Exception: pass
        return old or []

HOSTS_SCRIPT = "/opt/eastation/dmr/update-hosts.sh"
HOSTS_SCRIPT_TXT = '#!/usr/bin/python3\n# Actualiza las listas de reflectores YSF/FCS y NXDN y la de servidores DMR (lo lanza un temporizador cada día).\n# 1) Fuente oficial de G4KLX (hostfiles.refcheck.radio, en JSON), con la misma identificación que sus scripts.\n# 2) Si no responde, las listas que publica Pi-Star (pistar.uk, sacadas de DVRef), convertidas al formato del gateway.\nimport json, os, re, sys, urllib.request\n\nD = "/opt/eastation/dmr"\nOFICIAL = "https://hostfiles.refcheck.radio/"\nPISTAR = "https://www.pistar.uk/downloads/"\n\n\ndef get(url, agent):\n    req = urllib.request.Request(url, headers={"User-Agent": agent})\n    with urllib.request.urlopen(req, timeout=30) as r:\n        return r.read()\n\n\ndef save(name, data):\n    tmp = os.path.join(D, name + ".tmp")\n    with open(tmp, "wb") as f:\n        f.write(data)\n    os.replace(tmp, os.path.join(D, name))\n\n\ndef ysf():\n    err = "lista vacía"\n    try:\n        data = get(OFICIAL + "YSFHosts.json", "YSFGateway - G4KLX")\n        if json.loads(data).get("reflectors"):\n            save("YSFHosts.json", data)\n            return "YSF: lista oficial"\n    except Exception as e:\n        err = str(e)\n    # Pi-Star: designator;name;description;host;port;usuarios;\n    txt = get(PISTAR + "YSF_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")\n    refl = []\n    for line in txt.splitlines():\n        if not line.strip() or line.startswith("#"):\n            continue\n        p = line.split(";")\n        if len(p) < 5 or not p[0].strip().isdigit() or not p[4].strip().isdigit():\n            continue\n        name = p[1].strip()\n        country, _, short = name.partition("-")\n        if not short:\n            country, short = "", name\n        refl.append({"designator": p[0].strip(), "country": country, "name": short, "use_xx_prefix": not country,\n                     "user_count": re.sub(r"\\D", "", p[5]) if len(p) > 5 and p[5].strip() else "0",\n                     "description": p[2].strip() or None, "port": int(p[4]),\n                     "ipv4": p[3].strip() or None, "ipv6": None})\n    if not refl:\n        raise RuntimeError("YSF: sin lista (" + err + ")")\n    save("YSFHosts.json", json.dumps({"reflectors": refl}).encode())\n    return f"YSF: {len(refl)} reflectores de Pi-Star (la oficial falló: {err})"\n\n\ndef nxdn():\n    # lo propio del usuario siempre va en NXDNHosts-extra.txt (HostsFile2 del gateway)\n    local = ""\n    try:\n        with open(os.path.join(D, "NXDNHosts-local.txt"), encoding="utf-8") as f:\n            local = f.read()\n    except OSError:\n        pass\n    msg = "NXDN: lista oficial"\n    extra = ""\n    try:\n        data = get(OFICIAL + "NXDNHosts.json", "NXDNGateway - G4KLX")\n        json.loads(data)\n        save("NXDNHosts.json", data)\n    except Exception as e:\n        # Pi-Star: designator<TAB>host<TAB>port, el mismo formato que el fichero de texto del gateway\n        txt = get(PISTAR + "NXDN_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")\n        rows = [l for l in txt.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) >= 3]\n        if not rows:\n            raise RuntimeError("NXDN: sin lista (" + str(e) + ")")\n        extra = "\\n".join(rows) + "\\n"\n        msg = f"NXDN: {len(rows)} reflectores de Pi-Star (la oficial falló: {e})"\n    save("NXDNHosts-extra.txt", (local.rstrip("\\n") + "\\n" if local.strip() else "").encode() + extra.encode())\n    return msg\n\n\ndef dmr():\n    # servidores DMR (TGIF, FreeDMR, DMR+, XLX…) para elegir en «Redes DMR adicionales»:\n    # nombre<TAB>id<TAB>servidor<TAB>contraseña<TAB>puerto, el formato de Pi-Star\n    txt = get(PISTAR + "DMR_Hosts.txt", "EA Station Multi").decode("utf-8", "replace")\n    rows = [l for l in txt.splitlines() if l.strip() and not l.startswith("#") and len(l.split()) >= 5]\n    if not rows:\n        raise RuntimeError("DMR: lista vacía")\n    save("DMR_Hosts.txt", ("\\n".join(rows) + "\\n").encode())\n    return f"DMR: {len(rows)} servidores"\n\n\nok = True\nfor fn in (ysf, nxdn, dmr):\n    try:\n        print(fn())\n    except Exception as e:\n        ok = False\n        print("ERROR", e)\nfor f in os.listdir(D):\n    if f.endswith(".tmp"):\n        os.remove(os.path.join(D, f))\nsys.exit(0 if ok else 1)\n'

def ensure_hosts_script():
    """Las listas YSF/NXDN no se descargaban (404 o servidor caído): el script nuevo (tools/update-hosts.py)
    prueba la fuente oficial y, si falla, las de Pi-Star.
    Al arrancar el panel se pone el script nuevo y, si faltan las listas, se descargan ya."""
    if not os.path.isdir(os.path.dirname(HOSTS_SCRIPT)): return
    try:
        with open(HOSTS_SCRIPT) as f: cur = f.read()
    except OSError: cur = ""
    if cur != HOSTS_SCRIPT_TXT:
        with open(HOSTS_SCRIPT + ".tmp", "w") as f: f.write(HOSTS_SCRIPT_TXT)
        os.chmod(HOSTS_SCRIPT + ".tmp", 0o755); os.replace(HOSTS_SCRIPT + ".tmp", HOSTS_SCRIPT)
    d = os.path.dirname(HOSTS_SCRIPT)
    if all(os.path.exists(os.path.join(d, f)) for f in ("YSFHosts.json", "NXDNHosts-extra.txt", "DMR_Hosts.txt")): return
    def run():
        try: subprocess.run([HOSTS_SCRIPT], capture_output=True, timeout=180)
        except Exception: return
        mode = radio_mode(CFG.data)
        if mode == "tetra": return
        try: write_dmr_files(CFG.data, mode)          # NXDN lee ahora NXDNHosts-extra.txt
        except Exception: pass
        for u in ("ysf", "nxdn"):
            if engine_status(DMR_UNITS[u]) == "active": systemctl("restart", DMR_UNITS[u])
    threading.Thread(target=run, daemon=True).start()

YSF_HOSTS = "/opt/eastation/dmr/YSFHosts.json"
FCS_ROOMS = "/opt/eastation/dmr/FCSRooms.txt"

def ysf_reflectors(demo=False):
    """Reflectores YSF con el nombre tal como lo busca YSFGateway para Startup (findByName:
    «PAÍS-NOMBRE» o «XX-NOMBRE», en mayúsculas y hasta 16 caracteres) y las salas FCS."""
    if demo:
        return [{"id": "32027", "name": "ES-ADER", "desc": "Associacio"}, {"id": "00140", "name": "ES-EA0", "desc": "EA0"},
                {"id": "00007", "name": "EU-EUROPELINK", "desc": "Europelink"}, {"id": "FCS00120", "name": "FCS00120", "desc": "FCS"}]
    out = []
    try:
        with open(YSF_HOSTS, encoding="utf-8") as f: refl = json.load(f).get("reflectors") or []
        for r in refl:
            try:
                nm = ("XX-" + r["name"]) if r.get("use_xx_prefix") else (str(r.get("country") or "") + "-" + r["name"])
                out.append({"id": str(r.get("designator") or ""), "name": nm.upper()[:16].strip(),
                            "desc": str(r.get("description") or "")[:40]})
            except (KeyError, TypeError): continue
    except Exception: pass
    out.sort(key=lambda x: x["name"])
    try:
        with open(FCS_ROOMS, encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.match(r"\s*(FCS\d{5})[;,\s]+(.*)", line)
                if m: out.append({"id": m.group(1), "name": m.group(1), "desc": m.group(2).strip(" ;")[:40]})
    except OSError: pass
    return out

def nxdn_reflectors(demo=False):
    """Salas NXDN (TG) de las listas descargadas: NXDNHosts-extra.txt (TG<TAB>servidor<TAB>puerto) y NXDNHosts.json."""
    if demo:
        return [{"tg": 65000, "desc": "WW Talk"}, {"tg": 214, "desc": "214nxdn.nxdn.es"}, {"tg": 31010, "desc": "ejemplo"}]
    out = {}
    try:
        with open(os.path.join(os.path.dirname(YSF_HOSTS), "NXDNHosts.json"), encoding="utf-8") as f: data = json.load(f)
        lst = data.get("reflectors") if isinstance(data, dict) else data
        for r in lst or []:
            if not isinstance(r, dict): continue
            tg = r.get("designator") or r.get("tg") or r.get("id")
            try: tg = int(str(tg).strip())
            except (TypeError, ValueError): continue
            desc = r.get("name") or r.get("description") or r.get("ipv4") or r.get("address") or ""
            out[tg] = str(desc)[:40]
    except Exception: pass
    try:
        with open(os.path.join(os.path.dirname(YSF_HOSTS), "NXDNHosts-extra.txt"), encoding="utf-8", errors="replace") as f:
            for line in f:
                pp = line.split()
                if len(pp) >= 2 and pp[0].isdigit() and not line.startswith("#"):
                    out.setdefault(int(pp[0]), pp[1][:40])
    except OSError: pass
    return [{"tg": k, "desc": v} for k, v in sorted(out.items())]

DMR_HOSTS_BUILTIN = [("TGIF_Network", "tgif.network", "passw0rd", 62031)]

def dmr_servers(demo=False):
    """Servidores DMR para «Redes DMR adicionales» (lista DMR_Hosts.txt de Pi-Star, se descarga cada día).
    Se quitan los de BrandMeister (ya es la red principal) y el DMRGateway local."""
    rows = []
    try:
        if demo: raise OSError
        with open(os.path.join(os.path.dirname(YSF_HOSTS), "DMR_Hosts.txt"), encoding="utf-8", errors="replace") as f:
            for line in f:
                pp = line.split()
                if line.startswith("#") or len(pp) < 5 or not pp[4].isdigit(): continue
                rows.append((pp[0], pp[2], pp[3], int(pp[4])))
    except OSError: pass
    if not rows: rows = list(DMR_HOSTS_BUILTIN)
    out, seen = [], set()
    for name, host, pw, port in rows:
        if name.startswith("BM_") or name == "DMRGateway" or (host, port) in seen: continue
        seen.add((host, port))
        grp = "ADN Systems" if name.startswith("FD_ADN") else {"FD": "FreeDMR"}.get(name.split("_")[0], name.split("_")[0])
        out.append({"name": name, "group": grp, "host": host, "port": port,
                    "password": "" if pw.lower() == "none" else pw})
    out.sort(key=lambda r: (r["group"] != "TGIF", r["group"].lower(), r["name"].lower()))
    return out

def ysf_startup_name(v):
    """Startup de YSFGateway: si se escribió el número del reflector (p. ej. 32027), pasarlo a su nombre."""
    v = str(v or "").strip()
    if not v.isdigit(): return v.upper() if not v.upper().startswith("FCS") else v.upper()
    want = v.zfill(5)
    for r in ysf_reflectors():
        if r["id"] == want: return r["name"]
    return v

BM_API2 = "https://api.brandmeister.network/v2/device/"

def bm_device_id(c):
    d = c["dmr"]; did = str(d.get("dmr_id") or "").strip(); suf = str(d.get("suffix") or "").strip()
    return did + suf if suf else did

def bm_call(c, method, path, body=None, auth=False):
    """API v2 de BrandMeister para los TG estáticos del hotspot (con la API key de SelfCare → Profile)."""
    import urllib.request, urllib.error
    dev = bm_device_id(c)
    if not dev.isdigit(): raise ValueError("Falta el DMR ID")
    h = {"Accept": "application/json", "User-Agent": "EAStationMulti/" + VERSION}
    data = None
    if body is not None:
        data = json.dumps(body).encode(); h["Content-Type"] = "application/json"
    if auth:
        key = (c["dmr"].get("network") or {}).get("bm_api_key") or ""
        if not key: raise ValueError("Falta la API key de BrandMeister")
        h["Authorization"] = "Bearer " + key
    req = urllib.request.Request(BM_API2 + dev + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read().decode() or "null"
    except urllib.error.HTTPError as e:
        if e.code in (401, 403): raise ValueError("BrandMeister rechaza la API key (o el hotspot no es de tu cuenta)")
        if e.code == 404: raise ValueError("BrandMeister no conoce el hotspot " + dev + " (¿está conectado alguna vez?)")
        raise ValueError(f"BrandMeister respondió {e.code}")
    try: return json.loads(raw)
    except ValueError: return None

def bm_statics(c):
    out = []
    for x in bm_call(c, "GET", "/talkgroup") or []:
        try: out.append({"slot": int(x.get("slot")), "tg": int(x.get("talkgroup"))})
        except (TypeError, ValueError, AttributeError): continue
    return sorted(out, key=lambda x: (x["slot"], x["tg"]))

def engine_wanted(c):
    """¿Tiene sentido que corra el motor TETRA? Sin radio (backend None) solo llena el log
    con miles de avisos "entity Phy not found" por segundo y se come la CPU."""
    if radio_mode(c) == "dmr": return False
    mc = c.get("multicell") or {}
    return bool(c["rf"].get("enabled")) or bool(mc.get("enabled") and any(x.get("enabled", True) for x in mc.get("cells") or []))

def systemctl(action, unit):
    if CFG and action in ("start", "restart") and unit == CFG.data["engine"]["unit"] and not engine_wanted(CFG.data):
        _systemctl("stop", unit)
        return True, "Radio TETRA desactivada: la BTS queda parada (actívala en Radio)"
    return _systemctl(action, unit)

def _systemctl(action, unit):
    try:
        r = subprocess.run(["systemctl", action, unit], capture_output=True, text=True, timeout=20)
        return r.returncode == 0, (r.stdout + r.stderr).strip()
    except Exception as e:
        return False, str(e)

def engine_status(unit):
    ok, out = systemctl("is-active", unit)
    return out or ("active" if ok else "unknown")

# ------------------------------------------------------------ sistema
_cpu_prev = None
def sysinfo():
    global _cpu_prev
    info = {"version": VERSION}
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f: info["temp_c"] = int(f.read()) / 1000
    except Exception: info["temp_c"] = None
    try:
        with open("/proc/stat") as f: p = [int(x) for x in f.readline().split()[1:]]
        idle, total = p[3] + p[4], sum(p)
        if _cpu_prev:
            di, dt = idle - _cpu_prev[0], total - _cpu_prev[1]
            info["cpu_pct"] = round(100 * (1 - di / dt), 1) if dt else 0
        _cpu_prev = (idle, total)
    except Exception: pass
    try:
        m = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":"); m[k] = int(v.split()[0])
        info["mem_pct"] = round(100 * (1 - m["MemAvailable"] / m["MemTotal"]), 1)
    except Exception: pass
    try:
        du = shutil.disk_usage("/"); info["disk_pct"] = round(100 * du.used / du.total, 1)
    except Exception: pass
    try:
        info["ip"] = subprocess.run(["hostname", "-I"], capture_output=True, text=True,
                                    timeout=3).stdout.split()
    except Exception: info["ip"] = []
    try:
        with open("/proc/device-tree/model") as f: info["model"] = f.read().strip("\x00")
    except Exception: info["model"] = os.uname().machine
    info["hostname"] = os.uname().nodename
    return info

# -------------------------------------------------------- parser de log
class LogParser:
    """Patrones en /etc/eastation/patterns.json. Cada patrón tiene una
    acción y grupos con nombre (issi, gssi, ts, rssi, dst, text)."""
    def __init__(self, path):
        self.rules = []
        for r in load_json(path, {}).get("rules", []):
            try: self.rules.append((re.compile(r["re"]), r["action"]))
            except re.error as e: print("patrón inválido", r, e)

    def feed(self, line):
        S.rawlog.append(line)
        if RXWD: RXWD.feed(line)
        if S.link_ok: return            # el enlace con el motor ya da los eventos exactos
        for rx, action in self.rules:
            m = rx.search(line)
            if not m: continue
            g = {k: v for k, v in m.groupdict().items() if v is not None}
            if action == "register": S.register(g.get("issi"), g.get("rssi"))
            elif action == "deregister": S.deregister(g.get("issi"))
            elif action == "call_start": S.call_start(g.get("issi"), g.get("gssi"),
                                                      int(g["ts"]) if "ts" in g else None, "rf")
            elif action == "net_call_start": S.call_start(g.get("issi"), g.get("gssi"),
                                                          int(g["ts"]) if "ts" in g else None, "red")
            elif action == "call_end": S.call_end(g.get("gssi"), g.get("issi"))
            elif action == "sds": S.sds(g.get("issi", "?"), g.get("dst", "?"), g.get("text", ""))
            elif action == "engine_up": S.emit("engine", state="up")
            elif action == "engine_error": S.emit("engine", state="error", text=line[-160:])
            return

def follow_journal(unit, parser):
    while True:
        try:
            p = subprocess.Popen(["journalctl", "-u", unit, "-f", "-n", "50", "-o", "cat"],
                                 stdout=subprocess.PIPE, text=True, bufsize=1)
            for line in p.stdout: parser.feed(line.rstrip())
        except Exception as e:
            print("journal:", e)
        time.sleep(3)

def activity_ticker():
    while True:
        time.sleep(60)
        with S.lock:
            S.activity.append(0)
            for k in list(S.activity_net):
                S.activity_net[k].append(0)
                if not any(S.activity_net[k]): del S.activity_net[k]     # una hora sin llamadas: fuera

# ------------------------------------------------------------------ Wi-Fi
def _nm_split(line):
    """nmcli -t separa con ':' y escapa ':' y '\\' con '\\'."""
    out, cur, esc = [], "", False
    for ch in line:
        if esc: cur += ch; esc = False
        elif ch == "\\": esc = True
        elif ch == ":": out.append(cur); cur = ""
        else: cur += ch
    out.append(cur); return out

def _nm(args, timeout=30):
    return _run(["nmcli"] + args, timeout)

class WiFi:
    def __init__(self): self.busy = ""; self.msg = ""; self.iface = "wlan0"

    def status(self):
        st = {"busy": self.busy, "msg": self.msg, "available": bool(shutil.which("nmcli"))}
        if not st["available"]: return st
        ok, out = _nm(["radio", "wifi"]); st["radio"] = out.strip() if ok else ""
        ok, out = _nm(["-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device"])
        st["devices"] = [dict(zip(("device", "type", "state", "connection"), _nm_split(l))) for l in out.splitlines() if l] if ok else []
        w = next((d for d in st["devices"] if d.get("type") == "wifi"), None)
        if w: self.iface = w["device"]
        st["iface"] = self.iface if w else None
        ok, out = _nm(["-t", "-f", "NAME,TYPE,AUTOCONNECT,DEVICE", "connection", "show"])
        st["saved"] = [dict(zip(("name", "type", "auto", "device"), _nm_split(l))) for l in out.splitlines()
                       if l and "wireless" in l] if ok else []
        for d in st["devices"]:
            try:
                o = subprocess.run(["ip", "-4", "-o", "addr", "show", d["device"]], capture_output=True, text=True, timeout=3).stdout
                d["ip"] = [x.split()[3] for x in o.splitlines()]
            except Exception: d["ip"] = []
        return st

    def scan(self, rescan=True):
        ok, out = _nm(["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,CHAN", "device", "wifi", "list", "--rescan", "yes" if rescan else "no"], 45)
        if not ok: return False, out[-160:], []
        best = {}
        for l in out.splitlines():
            f = _nm_split(l)
            if len(f) < 5 or not f[1]: continue
            n = {"active": f[0] == "*", "ssid": f[1], "signal": int(f[2] or 0), "security": f[3], "chan": f[4]}
            if n["ssid"] not in best or n["active"] or n["signal"] > best[n["ssid"]]["signal"] and not best[n["ssid"]]["active"]:
                best[n["ssid"]] = n
        return True, "", sorted(best.values(), key=lambda n: (not n["active"], -n["signal"]))

    def connect(self, ssid, password="", hidden=False):
        """En segundo plano: si falla, vuelve a la conexión de antes."""
        if self.busy: return False, "ya hay una conexión en marcha"
        def job():
            self.busy = "conectando a " + ssid
            prev = next((d.get("connection") for d in self.status().get("devices", [])
                         if d.get("type") == "wifi" and d.get("state") == "connected"), None)
            args = ["device", "wifi", "connect", ssid, "ifname", self.iface]
            if password: args[4:4] = ["password", password]
            if hidden: args += ["hidden", "yes"]
            ok, out = _nm(args, 60)
            if not ok and prev and prev != ssid:
                _nm(["connection", "up", prev], 60)
                self.msg = f"No se pudo conectar a «{ssid}» ({out[-120:]}); se ha vuelto a «{prev}»"
            else:
                self.msg = f"Conectado a «{ssid}»" if ok else f"No se pudo conectar a «{ssid}»: {out[-120:]}"
            self.busy = ""; S.emit("config", text=self.msg)
        threading.Thread(target=job, daemon=True).start()
        return True, "Conectando… si estás entrando por esta Wi-Fi, la página dejará de responder un momento"

    def forget(self, name):
        ok, out = _nm(["connection", "delete", name])
        return ok, f"Red «{name}» olvidada" if ok else out[-160:]

    def radio_on(self, country="ES"):
        if shutil.which("raspi-config"): _run(["raspi-config", "nonint", "do_wifi_country", country], 60)
        _run(["rfkill", "unblock", "wifi"])
        ok, out = _nm(["radio", "wifi", "on"])
        return ok, "Wi-Fi activada" if ok else out[-160:]

    def radio_off(self):
        """Apaga la Wi-Fi (se queda apagada al reiniciar). Solo con el cable conectado, para no perder el acceso."""
        ok, out = _nm(["-t", "-f", "TYPE,STATE", "device"])
        if not any(l.startswith("ethernet:connected") for l in (out or "").splitlines()):
            return False, "Conecta el cable de red antes de apagar la Wi-Fi: sin cable perderías el acceso al panel"
        ok, out = _nm(["radio", "wifi", "off"])
        return ok, "Wi-Fi apagada. Se queda apagada al reiniciar; vuelve a activarla aquí cuando quieras" if ok else out[-160:]

WIFI = WiFi()

# ------------------------------------------------------- órdenes por SDS
def _norm(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(t).lower()) if unicodedata.category(c) != "Mn").strip()

def _cmdnorm(t):
    """Texto de una orden por SDS: minúsculas, sin acentos y solo letras y números."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", _norm(t)).split())

def _host_ip():
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ip = s.getsockname()[0]; s.close(); return ip
    except Exception: return "?"

# ------------------------------------------------ cambiar de modo desde el walkie
# DMR (llamada privada) y NXDN (grupo): número base, base+1 y base+2. Por defecto 9970-9972: el 9990 es el
# Parrot de BrandMeister/TGIF y el 4000, 5000 y 9999 también los usan las redes.
REMOTE_RESERVED = {4000, 5000, 9990, 9999}
def remote_codes(c=None):
    try: b = int(((((c or CFG.data).get("dmr") or {}).get("remote_mode")) or {}).get("code_base") or 9970)
    except (TypeError, ValueError, AttributeError): b = 9970
    return {"tetra": b, "mmdvm": b + 1, "multi": b + 2, "off": b + 3}
REMOTE_DGID = {"tetra": 90, "mmdvm": 91, "multi": 92, "off": 93}  # YSF: DG-ID de TX
REMOTE_TO_MODE = {"tetra": "tetra", "mmdvm": "dmr", "multi": "both"}
_remote_last = [0.0]

def _idlist(v):
    return {x.strip().upper() for x in re.split(r"[ ,;]+", str(v or "")) if x.strip()}

def remote_mode_request(target, via, who, ident):
    """Petición de cambio de modo desde un walkie. target: tetra|mmdvm|multi. Devuelve (hecho, texto)."""
    c = CFG.data if CFG else None
    if not c: return False, "sin configuración"
    rm = (c.get("dmr") or {}).get("remote_mode") or {}
    if target == "off":
        if not rm.get("allow_off"): return False, "apagar desde el walkie está desactivado"
    elif not rm.get("enabled"): return False, "el cambio de modo desde el walkie está apagado"
    allowed = _idlist(rm.get({"tetra": "tetra_issis", "dmr": "dmr_ids", "ysf": "ysf_calls", "nxdn": "nxdn_ids"}[via]))
    key = str(ident).strip().upper()
    if via == "ysf": key = key.split("-")[0].split("/")[0]
    if key not in allowed:
        S.emit("alert", level="warn", what="modo", text=("Apagado" if target == "off" else "Cambio de modo") + f" desde {via.upper()} de {who} no autorizado")
        return False, "no autorizado"
    if target == "off": return remote_poweroff(who, via)
    new = REMOTE_TO_MODE[target]
    why = ("ya estás en ese modo" if new == radio_mode(c) else
           "TETRA + MMDVM necesita una Raspberry Pi 4 o 5" if new == "both" and not can_simultaneous()[0] else
           "espera unos segundos entre cambios" if time.time() - _remote_last[0] < 30 else None)
    if why:
        S.emit("config", text=f"Cambio de modo desde el walkie {who} ({via.upper()}) no hecho: {why}")
        return False, why
    _remote_last[0] = time.time()
    label = {"tetra": "TETRA", "dmr": "DMR · YSF · NXDN", "both": "TETRA + DMR · YSF · NXDN"}[new]
    S.emit("config", text=f"Cambio a {label} pedido desde el walkie {who} ({via.upper()})")
    def run():
        time.sleep(SDS_SETTLE)                            # que termine la transmisión y llegue el acuse
        try: ok, msg = apply_mode(CFG, new)
        except Exception as e: ok, msg = False, str(e)
        S.emit("config", text=(f"Modo {label} activo (desde el walkie {who})" if ok else f"No se pudo pasar a {label}: {str(msg)[:150]}"))
    threading.Thread(target=run, daemon=True).start()
    return True, f"Cambiando a {label}"

def remote_poweroff(who, via):
    """Apagado limpio pedido desde un walkie autorizado (p. ej. antes de quitar el contacto del coche)."""
    if _remote_last[0] < 0: return False, "ya se está apagando"
    _remote_last[0] = -1
    S.emit("engine", state="apagar", text=f"Apagando la Raspberry (desde el walkie {who}, {via.upper()})")
    def run():
        time.sleep(SDS_SETTLE)                                # que termine la transmisión y llegue el acuse
        if LH: LH.flush()
        if not getattr(Handler, "demo", False): subprocess.Popen(["systemctl", "poweroff"])
    threading.Thread(target=run, daemon=True).start()
    return True, "Apagando la Raspberry. Para encenderla, quita y pon la alimentacion"

SDS_SETTLE = 6        # segundos entre contestar a una orden por SDS y reiniciar la BTS o apagar

class SdsCommands:
    """Órdenes en SDS de texto al ISSI 9999 desde walkies autorizados:
    PERFILES · PERFIL <n|nombre> · ESTADO · AYUDA (también en inglés: PROFILES, PROFILE, STATUS, HELP)."""
    def __init__(self, cfg): self.cfg = cfg; self.last = {}; self.lock = threading.Lock()

    def reply(self, issi, text):
        for i in range(0, len(text), 120):                     # SDS cortos para cualquier walkie
            if ENG: ENG.command({"type": "sds", "dest_issi": int(issi), "dest_is_group": False, "message": text[i:i + 120]})
            time.sleep(0.6)

    def profiles_text(self):
        c = self.cfg.data
        return " · ".join(f"{i} {p['name']}" + (" (activo)" if p["id"] == c.get("active_profile") else "")
                          for i, p in enumerate(c.get("profiles", []), 1)) or "No hay perfiles"

    def status_text(self):
        c = self.cfg.data; prof = next((p for p in c.get("profiles", []) if p["id"] == c.get("active_profile")), None)
        try:
            with open("/sys/class/thermal/thermal_zone0/temp") as f: temp = f"{int(f.read()) / 1000:.0f}C"
        except Exception: temp = "?"
        online = sum(1 for t in S.terminals.values() if t.get("online"))
        return (f"EA Station {VERSION} · Perfil: {prof['name'] if prof else '-'} · Brew: "
                f"{'conectado' if S.brew else 'desconectado'} · {temp} · IP {_host_ip()} · {online} terminales")

    def handle(self, issi, text):
        # el texto escrito a mano en algunas radios llega con caracteres de control, puntos o comillas:
        # nos quedamos solo con letras y números
        words = _cmdnorm(text).split(); cmd = words[0] if words else ""
        if not cmd or cmd not in ("modo", "mode", "apagar", "shutdown", "poweroff", "perfiles", "perfil", "estado",
                                  "ayuda", "profiles", "profile", "status", "help"):
            print(f"SDS al 9999 de {issi} sin orden reconocida: {text!r}")
        if cmd in ("modo", "mode") and len(words) >= 2:
            tgt = {"tetra": "tetra", "mmdvm": "mmdvm", "dmr": "mmdvm", "ysf": "mmdvm", "nxdn": "mmdvm", "multi": "multi", "todo": "multi", "all": "multi"}.get(words[1])
            if not tgt: return self.reply(issi, "Modos: MODO TETRA · MODO MMDVM · MODO MULTI")
            ok, msg = remote_mode_request(tgt, "tetra", S.who(issi)[0], issi)
            if msg != "no autorizado" and msg != "el cambio de modo desde el walkie está apagado": self.reply(issi, msg)
            return
        if cmd in ("apagar", "shutdown", "poweroff"):
            ok, msg = remote_mode_request("off", "tetra", S.who(issi)[0], issi)
            if msg not in ("no autorizado", "apagar desde el walkie está desactivado"): self.reply(issi, msg)
            return
        sc = self.cfg.data["services"]["sdscmd"]
        if not sc.get("enabled"): return
        if cmd not in ("perfiles", "perfil", "estado", "ayuda", "profiles", "profile", "status", "help"): return
        allowed = {str(x) for x in sc.get("authorized_issis", [])}
        who = S.who(issi)[0]
        if issi not in allowed:
            S.emit("alert", level="warn", what="sdscmd", issi=issi, text=f"Orden por SDS de {who} no autorizado: {text[:40]}")
            return
        with self.lock:
            if time.time() - self.last.get(issi, 0) < 5: return
            self.last[issi] = time.time()
        S.emit("config", text=f"Orden por SDS de {who}: {text[:40]}")
        if cmd in ("perfiles", "profiles"): return self.reply(issi, "Perfiles: " + self.profiles_text())
        if cmd in ("estado", "status"): return self.reply(issi, self.status_text())
        if cmd in ("ayuda", "help") or len(words) < 2:
            return self.reply(issi, "Ordenes: PERFILES · PERFIL n · ESTADO")
        arg = " ".join(words[1:]); profs = self.cfg.data.get("profiles", [])
        prof = profs[int(arg) - 1] if arg.isdigit() and 1 <= int(arg) <= len(profs) else \
            next((p for p in profs if _cmdnorm(p["name"]) == arg), None) or next((p for p in profs if arg in _cmdnorm(p["name"])), None)
        if not prof: return self.reply(issi, f"No existe el perfil {arg}. " + self.profiles_text())
        if prof["id"] == self.cfg.data.get("active_profile"): return self.reply(issi, f"Ya estas en {prof['name']}")
        self.reply(issi, f"Cambiando a {prof['name']}...")
        # la radio espera el acuse de su SDS y el «Cambiando a…»: si la BTS se reinicia antes,
        # da el mensaje por fallido («Fallo de mensaje») aunque el cambio se haga
        time.sleep(SDS_SETTLE)
        try:
            self.cfg.activate_profile(prof["id"]); self.cfg.save()
            ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = apply_engine(self.cfg)
        except Exception as e: ok, msg = False, str(e)[:80]
        S.emit("config", text=f"Perfil activo: {prof['name']} (desde el walkie {who})")
        if not ok: return self.reply(issi, f"Error al cambiar: {msg[:80]}")
        t0 = time.time()
        while S.link_ok and time.time() - t0 < 15: time.sleep(1)   # el motor se reinicia: esperar a que caiga el enlace
        t1 = time.time()
        while time.time() - t1 < 120:                     # y a que vuelvan el Brew y el walkie
            t = S.terminals.get(issi, {})
            if S.link_ok and S.brew and t.get("online") and t.get("last", 0) > t1: break
            time.sleep(2)
        time.sleep(2)
        self.reply(issi, f"Conectado a {prof['name']}" if S.link_ok and S.brew else f"Perfil {prof['name']} activo, pero sin conexion con el Brew")

SDSCMD = None

# ------------------------------------------------------------ DMR (EA Station Multi)
# Tres modos de radio:
#   tetra : el motor TETRA usa el SXceiver (como EA Station normal)
#   dmr   : el SXceiver lo usa MMDVM-IQ (DMR con MMDVM-Host + DMRGateway); el motor TETRA se para
#   both  : ea-sdrhub abre el SXceiver y lo reparte: TETRA (motor con driver=eahub) + un canal DMR
DMR_DIR = ETC + "/dmr"
DMR_BIN = "/opt/eastation/dmr/bin"
DMR_IDS = "/var/lib/eastation/DMRIds.dat"
DMR_UNITS = {"hub": "eastation-sdrhub.service", "gw": "eastation-dmrgw.service",
             "ysf": "eastation-ysfgw.service", "nxdn": "eastation-nxdngw.service"}
# MMDVM-IQ y MMDVM-Host van por canal: eastation-mmdvmiq@<canal>, eastation-mmdvmhost@<canal>
GW_OF = {"gw": "dmr", "ysf": "ysf", "nxdn": "nxdn"}   # pasarela -> modo que la necesita

def mm_modes(c):
    m = c["dmr"].get("modes") or {}
    return {k: bool(m.get(k, k == "dmr")) for k in ("dmr", "ysf", "nxdn")}
HUB_STATUS = "/run/eastation/sdrhub.json"
HUB_FS = 600000
HUB_BAND = 0.42 * HUB_FS          # ±252 kHz útiles alrededor del centro
MODES = ("tetra", "dmr", "both")

def pi_model():
    try:
        with open("/proc/device-tree/model") as f: return f.read().strip("\x00\n ")
    except OSError: return ""

def can_simultaneous():
    """TETRA + DMR a la vez solo en Raspberry Pi 4/5 (o Compute Module 4/5)."""
    m = pi_model()
    return bool(re.search(r"Raspberry Pi (4|5|500)|Compute Module (4|5)", m)), m

def dmr_installed():
    have = {n: os.path.isfile(os.path.join(DMR_BIN, n)) for n in ("MMDVM-IQ", "MMDVM-Host", "DMRGateway", "YSFGateway",
                                                                   "NXDNGateway", "ea-sdrhub")}
    have["eahub_module"] = any(os.path.isfile(os.path.join(d, "libeaHubSupport.so")) for d in
                               ("/usr/local/lib/SoapySDR/modules0.8", "/usr/lib/aarch64-linux-gnu/SoapySDR/modules0.8",
                                "/usr/local/lib/aarch64-linux-gnu/SoapySDR/modules0.8", "/usr/lib/SoapySDR/modules0.8"))
    if not have["eahub_module"] and os.path.isfile("/opt/eastation/dmr/bin/ea-sdrhub"):
        ok, out = _run(["SoapySDRUtil", "--info"], timeout=20); have["eahub_module"] = "libeaHubSupport" in out
    have["mosquitto"] = shutil.which("mosquitto_sub") is not None
    return have

def radio_mode(c):
    m = (c.get("radio") or {}).get("mode", "tetra")
    return m if m in MODES else "tetra"

INST_NAMES = ("main", "dmr", "ysf", "nxdn")
MODE_LABEL = {"dmr": "DMR", "ysf": "YSF", "nxdn": "NXDN"}
MAX_CHANNELS = 6

def inst_mode(n): return re.sub(r"\d+$", "", n)

def inst_label(n):
    """main -> MMDVM · dmr -> DMR · dmr2 -> DMR 2"""
    if n == "main": return "MMDVM"
    m = re.match(r"^([a-z]+)(\d*)$", n or "")
    if not m or m.group(1) not in MODE_LABEL: return (n or "").upper()
    return MODE_LABEL[m.group(1)] + (" " + m.group(2) if m.group(2) else "")

def max_channels():
    """Canales MMDVM a la vez según la Raspberry."""
    m = pi_model()
    if re.search(r"Raspberry Pi (5|500)|Compute Module 5", m): return 6
    if re.search(r"Raspberry Pi 4|Compute Module 4", m): return 4
    return 2

def gw_unit(i):
    """Servicio de la pasarela de un canal: el primero de cada modo usa la de siempre; los extra, su propia copia."""
    k = {"dmr": "gw", "ysf": "ysf", "nxdn": "nxdn"}[i["mode"]]
    if not i.get("extra"): return DMR_UNITS[k]
    return f"eastation-{ {'gw': 'dmrgw', 'ysf': 'ysfgw', 'nxdn': 'nxdngw'}[k] }@{i['name']}.service"

GW_BIN = {"dmr": ("dmrgw", "DMRGateway", "dmrgateway"), "ysf": ("ysfgw", "YSFGateway", "ysfgateway"),
          "nxdn": ("nxdngw", "NXDNGateway", "nxdngateway")}

def ensure_gw_templates():
    """Crea (si faltan) los servicios plantilla de las pasarelas de los canales extra."""
    changed = False
    for m, (u, binname, ini) in GW_BIN.items():
        path = f"/etc/systemd/system/eastation-{u}@.service"
        txt = (f"[Unit]\nDescription=EA Station Multi - {binname}, canal %i\n"
               "After=network-online.target mosquitto.service\nWants=network-online.target mosquitto.service\n\n"
               f"[Service]\nWorkingDirectory=/opt/eastation/dmr\nExecStart=/opt/eastation/dmr/bin/{binname} /etc/eastation/dmr/{ini}-%i.ini\n"
               "Restart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n")
        try:
            with open(path) as f:
                if f.read() == txt: continue
        except OSError: pass
        try:
            with open(path, "w") as f: f.write(txt)
            changed = True
        except OSError: pass
    if changed: _run(["systemctl", "daemon-reload"], timeout=30)

def loaded_instances():
    """Canales que systemd conoce (para parar los que ya no se usan)."""
    names = set(INST_NAMES)
    ok, out = _run(["systemctl", "list-units", "--all", "--plain", "--no-legend",
                    "eastation-mmdvm*@*", "eastation-*gw@*"], timeout=15)
    for ln in (out or "").splitlines():
        m = re.search(r"@([a-z0-9]+)\.service", ln)
        if m: names.add(m.group(1))
    return names

def mm_layout(c):
    return "multi" if (c["dmr"].get("layout") == "multi") else "single"

def mm_instances(c, mode=None):
    """Canales MMDVM que hay que montar. Un canal = un MMDVM-IQ + un MMDVM-Host.
    single: un canal con todos los modos activos (cambia solo, como Pi-Star).
    multi:  un canal por modo activo, cada uno en su frecuencia, todos a la vez."""
    mode = mode or radio_mode(c); d = c["dmr"]; mm = mm_modes(c)
    if mode == "tetra" or not any(mm.values()): return []
    if mm_layout(c) == "single":
        tx = int(d.get("tx_freq_hz") or 0); rx = int(d.get("rx_freq_hz") or 0)
        duplex = True if mode == "both" else bool(d.get("duplex"))
        return [{"name": "main", "mode": None, "label": "MMDVM", "modes": mm, "tx": tx, "rx": rx if duplex else tx, "duplex": duplex}]
    cf = d.get("chan_freqs") or {}; out = []
    for k in ("dmr", "ysf", "nxdn"):
        if not mm[k]: continue
        f = cf.get(k) or {}
        out.append({"name": k, "mode": k, "label": MODE_LABEL[k], "modes": {x: x == k for x in ("dmr", "ysf", "nxdn")},
                    "tx": int(f.get("tx_freq_hz") or 0), "rx": int(f.get("rx_freq_hz") or 0), "duplex": True})
    cnt = {k: 1 for k in MODE_LABEL}
    for x in d.get("extra") or []:
        k = x.get("mode")
        if k not in MODE_LABEL or not mm[k]: continue
        cnt[k] += 1; n = f"{k}{cnt[k]}"
        if x.get("paused"): continue
        out.append({"name": n, "mode": k, "label": inst_label(n), "modes": {y: y == k for y in ("dmr", "ysf", "nxdn")},
                    "tx": int(x.get("tx_freq_hz") or 0), "rx": int(x.get("rx_freq_hz") or 0), "duplex": True,
                    "extra": True, "net": x.get("net") or {}})
    return out

def mmdvm_soapy_type(device):
    """Tipo de SDR para MMDVM-IQ (sección [Soapy]) según el dispositivo SoapySDR del panel."""
    d = str(device or "").lower()
    return "mucell" if "mucell" in d else "sx"

def uses_hub(c, mode=None):
    mode = mode or radio_mode(c)
    return mode == "both" or (mode == "dmr" and mm_layout(c) == "multi")

def hub_centers(c, mode, insts):
    """Centro RX/TX del SXceiver en el hub. Con TETRA: las frecuencias TETRA. Sin TETRA: en medio de los
    canales, sin dejar ninguno encima del centro (ahí está la fuga del oscilador)."""
    if mode == "both":
        dl = int(c["rf"]["dl_freq_hz"]); return dl + int(c["rf"]["duplex_hz"]), dl
    def pick(fs):
        lo, hi = min(fs), max(fs); mid = (lo + hi) // 2
        for sh in [0] + [k * s for k in range(4, 41) for s in (1, -1)]:   # probar desplazamientos de 5 kHz
            cen = int(round((mid + sh * 5000) / 1000.0)) * 1000
            if all(abs(f - cen) <= HUB_BAND and abs(f - cen) >= 20_000 for f in fs): return cen
        return int(round(mid / 1000.0)) * 1000
    return pick([i["rx"] for i in insts]), pick([i["tx"] for i in insts])

def dmr_errors(c, mode=None):
    """Comprueba los ajustes de los modos MMDVM para el modo de radio pedido. Devuelve una lista de errores."""
    mode = mode or radio_mode(c); d = c["dmr"]; e = []
    if mode == "tetra": return e
    mm = mm_modes(c)
    if not any(mm.values()): e.append("Activa al menos un modo (DMR, YSF o NXDN)"); return e
    did = str(d.get("dmr_id") or "").strip()
    if not re.fullmatch(r"\d{6,7}", did): e.append("DMR ID: pon tu DMR ID de 7 cifras (lo usan también YSF y las redes)")
    if mm["nxdn"]:
        nid = str((d.get("nxdn") or {}).get("id") or "").strip()
        if not nid.isdigit() or not 1 <= int(nid) <= 65519: e.append("NXDN ID: entre 1 y 65519")
    suf = str(d.get("suffix") or "").strip()
    if suf and not re.fullmatch(r"\d{2}", suf): e.append("Sufijo: 2 cifras (01-99) o vacío")
    if not re.fullmatch(r"[A-Z0-9]{3,8}", str(d.get("callsign") or c["station"]["callsign"]).upper()):
        e.append("Indicativo no válido")
    if not 0 <= int(d.get("colour_code", 1)) <= 15: e.append("Código de color DMR: 0-15")
    if mm["dmr"] and not str(d["network"].get("host") or "").strip(): e.append("Servidor DMR (máster): falta la dirección")
    insts = mm_instances(c, mode); multi = mm_layout(c) == "multi"
    essids = {suf or "00"}
    for i in insts:
        if not i.get("extra"): continue
        n = i["net"]
        if i["mode"] == "dmr":
            es = str(n.get("essid") or "").strip()
            if not re.fullmatch(r"\d{2}", es): e.append(f"{i['label']}: ESSID de 2 cifras (01-99)")
            elif es in essids: e.append(f"{i['label']}: el ESSID {es} ya lo usa otro canal DMR")
            essids.add(es)
            if not str(n.get("host") or "").strip(): e.append(f"{i['label']}: falta el servidor DMR (máster)")
    if len(insts) > MAX_CHANNELS: e.append(f"Como mucho {MAX_CHANNELS} canales MMDVM")
    for i in insts:
        nm = "" if i["name"] == "main" else i["label"] + " "
        for lbl, f in (("TX", i["tx"]), ("RX", i["rx"])):
            if not 400_000_000 <= f <= 480_000_000: e.append(f"Frecuencia {nm}{lbl} fuera de 400-480 MHz")
    if e: return e
    hub = uses_hub(c, mode)
    ok, model = can_simultaneous()
    if mode == "both":
        if not ok: e.append(f"TETRA + MMDVM a la vez necesita una Raspberry Pi 4 o 5 (esta es: {model or 'desconocida'})")
        if (c.get("multicell") or {}).get("enabled"): e.append("Con TETRA + MMDVM no se pueden usar varias celdas")
        mc2 = c.get("multicore") or {}
        if mc2.get("enabled") and mc2.get("mode") == "net": e.append("Con TETRA + MMDVM no se puede usar «varios cores por red»: pásalo a «por grupos»")
        if not c["rf"].get("enabled"): e.append("Activa la radio TETRA (pestaña Radio) para el modo TETRA + MMDVM")
    elif multi and len(insts) > max_channels():
        mx = max_channels()
        e.append(f"Esta Raspberry admite {mx} canales a la vez y hay {len(insts)} (Pi 3: 2 · Pi 4: 4 · Pi 5: 6; esta es: {model or 'desconocida'})")
    if hub:
        crx, ctx = hub_centers(c, mode, insts)
        for i in insts:
            nm = i["label"]
            if abs(i["tx"] - ctx) > HUB_BAND or abs(i["rx"] - crx) > HUB_BAND:
                e.append(f"{nm}: las frecuencias no caben en la banda del SXceiver (TX a menos de {HUB_BAND/1000:.0f} kHz de "
                         f"{ctx/1e6:.4f} MHz y RX de {crx/1e6:.4f} MHz)")
            if mode == "both" and (abs(i["tx"] - ctx) < 25_000 or abs(i["rx"] - crx) < 25_000):
                e.append(f"{nm} y TETRA tienen que estar separados al menos 25 kHz")
        for a_ in range(len(insts)):
            for b_ in range(a_ + 1, len(insts)):
                A, B = insts[a_], insts[b_]
                if abs(A["tx"] - B["tx"]) < 25_000 or abs(A["rx"] - B["rx"]) < 25_000:
                    e.append(f"{A['label']} y {B['label']} tienen que estar separados al menos 25 kHz")
    return e

def _ini(sections):
    out = ["; Generado por EA Station Multi " + VERSION + " - no editar a mano (usa el panel)"]
    for name, kv in sections:
        out.append(f"\n[{name}]")
        for k, v in kv:
            if isinstance(v, bool): v = int(v)
            out.append(f"{k}={v}")
    return "\n".join(out) + "\n"

def ports(i):
    """Puertos locales de un canal. Los del primer canal de cada modo son los de siempre; los extra se desplazan."""
    j = 0
    if i.get("extra"):
        m = re.search(r"(\d+)$", i["name"]); j = int(m.group(1)) - 1 if m else 1
    return {"dmr_host": 62032 + 100 * j, "dmr_gw": 62031 + 100 * j, "ysf_host": 3200 + 10 * j, "ysf_gw": 4200 + 10 * j,
            "ysf_net": 42000 + 100 * j, "fcs_net": 42001 + 100 * j, "nxdn_host": 14021 + 100 * j, "nxdn_gw": 14020 + 100 * j,
            "nxdn_net": 14050 + 100 * j}

NET2_PREFIXES = (8, 9, 1)

def _tg_list(v):
    return ",".join(t for t in re.split(r"[ ,;]+", str(v or "")) if t.isdigit() and 0 < int(t) < 100000000)[:120]

def dmr_options(n):
    """TG estáticos para redes tipo FreeDMR/ADN: la cadena Options que DMRGateway manda al máster al conectar."""
    o = "".join(f"TS{k}={_tg_list(n.get('ts' + str(k)))};" for k in (1, 2) if _tg_list(n.get("ts" + str(k))))
    return [("Options", o)] if o else []

def extra_dmr_networks(d, rid):
    """Redes DMR adicionales (DMR Network 2, 3…) con prefijo: el TG P000001-P999999 de la radio va a esa
    red como TG 1-999999 (p. ej. prefijo 8: TG 8000091 → TG 91). DMRGateway mira las reglas de todas las
    redes antes que el PassAllTG de la red 1, así que el resto sigue yendo a BrandMeister."""
    out = []
    for k, x in enumerate([x for x in d.get("networks2") or [] if x.get("enabled") and str(x.get("host") or "").strip()][:3]):
        pre = int(x.get("prefix") or 8) * 1000000
        rules = []
        for sl in (1, 2):
            rules += [("TGRewrite", f"{sl},{pre + 1},{sl},1,999999"), ("PCRewrite", f"{sl},{pre + 1},{sl},1,999999")]
        out.append((f"DMR Network {k + 2}", [("Enabled", 1), ("Name", (x.get("name") or f"Red {k + 2}")[:20]),
                    ("Address", str(x["host"]).strip()), ("Port", int(x.get("port") or 62031)), *rules,
                    ("Password", x.get("password") or "passw0rd"), *dmr_options(x), ("Location", 0), ("Debug", 0)]))
    return out

def dmr_files(c, mode):
    """Ficheros de configuración: por canal MMDVM-IQ y MMDVM-Host; las pasarelas (una por modo) y ea-sdrhub."""
    d = c["dmr"]; st = c["station"]; nw = d["network"]; mm = mm_modes(c); nx = d.get("nxdn") or {}
    did = str(d.get("dmr_id") or "0").strip(); suf = str(d.get("suffix") or "").strip()
    rpt_id = did + suf if suf else did
    cs = str(d.get("callsign") or st["callsign"]).upper()
    insts = mm_instances(c, mode); hub = uses_hub(c, mode)
    files = {}; carrier = {}
    for idx, i in enumerate(insts):
        n = i["name"]; m = i["modes"]; tx, rx, duplex = i["tx"], i["rx"], i["duplex"]; P = ports(i)
        for k in m:
            if m[k]: carrier[k] = i
        iq_port, host_port = 3334 + 10 * idx, 3335 + 10 * idx
        files[f"mmdvm-iq-{n}.ini"] = _ini([
            ("General", [("Daemon", 0)]),
            ("Log", [("DisplayLevel", 1), ("MQTTLevel", 1)]),
            ("MQTT", [("Host", "127.0.0.1"), ("Port", 1883), ("Auth", 0), ("Keepalive", 60), ("Name", f"eastation-iq-{n}")]),
            ("Host", [("HostAddress", "127.0.0.1"), ("HostPort", host_port), ("LocalAddress", "127.0.0.1"), ("LocalPort", iq_port), ("Trace", 0)]),
            ("Modem", [("Driver", "Multi" if hub else "Soapy"), ("Trace", 0)]),
            ("Soapy", [("Type", mmdvm_soapy_type(c["rf"].get("device"))), ("RxGain", int(d.get("rx_gain", 50))), ("TxGain", int(d.get("tx_gain", 30)))]),
            ("Multi", [("ModemAddress", "127.0.0.1"), ("ModemPort", 48200 + idx), ("LocalAddress", "127.0.0.1"), ("LocalPort", 48100 + idx)]),
        ])
        files[f"mmdvm-host-{n}.ini"] = _ini([
            ("General", [("Callsign", cs), ("Id", rpt_id), ("Timeout", 180), ("Duplex", duplex), ("RFModeHang", 10),
                         ("NetModeHang", 3), ("Daemon", 0)]),
            ("Log", [("MQTTLevel", 1), ("DisplayLevel", 1)]),
            ("MQTT", [("Host", "127.0.0.1"), ("Port", 1883), ("Auth", 0), ("Keepalive", 60), ("Name", f"eastation-host-{n}")]),
            ("CW Id", [("Enable", bool(d.get("cw_id"))), ("Time", 10)]),
            ("DMR Id Lookup", [("File", "/var/lib/eastation/DMRIds.dat"), ("Time", 24)]),
            ("NXDN Id Lookup", [("File", "/var/lib/eastation/NXDN.csv"), ("Time", 24)]),
            ("Modem", [("Protocol", "udp"), ("ModemAddress", "127.0.0.1"), ("ModemPort", iq_port), ("LocalAddress", "127.0.0.1"),
                       ("LocalPort", host_port), ("RXFrequency", rx), ("TXFrequency", tx), ("TXInvert", bool(d.get("tx_invert", True))),
                       ("RXInvert", bool(d.get("rx_invert", False))), ("PTTInvert", 0), ("TXDelay", 100),
                       ("RXOffset", int(d.get("rx_offset", 0))), ("TXOffset", int(d.get("tx_offset", 0))), ("DMRDelay", 0),
                       ("RXLevel", int(d.get("rx_level", 50))), ("TXLevel", int(d.get("tx_level", 50))), ("RXDCOffset", 0),
                       ("TXDCOffset", 0), ("RFLevel", 100), ("RSSIMappingFile", "/opt/eastation/dmr/RSSI.dat"),
                       ("UseCOSAsLockout", 0), ("Trace", 0), ("Debug", 0)]),
            ("Transparent Data", [("Enable", 0)]),
            ("D-Star", [("Enable", 0)]),
            ("DMR", [("Enable", m["dmr"]), ("Beacons", 0), ("ColorCode", int(d.get("colour_code", 1))), ("SelfOnly", 0),
                     ("EmbeddedLCOnly", int(bool(d.get("talker_alias", True) and d.get("ta_only_hotspot", False)))), ("DumpTAData", 1), ("TalkerAlias", int(d.get("talker_alias", True))), ("CallHang", 3), ("TXHang", 4), ("Protect", 0)]),
            ("DMR Trunking", [("Enable", 0)]),
            ("System Fusion", [("Enable", m["ysf"]), ("LowDeviation", 0), ("SelfOnly", 0), ("TXHang", 4), ("RemoteGateway", 0)]),
            ("P25", [("Enable", 0)]),
            ("NXDN", [("Enable", m["nxdn"]), ("Id", int(nx.get("id") or 0)), ("RAN", int(nx.get("ran") or 1)), ("SelfOnly", 0),
                      ("RemoteGateway", 0), ("TXHang", 5)]),
            ("POCSAG", [("Enable", 0)]), ("FM", [("Enable", 0)]),
            ("D-Star Network", [("Enable", 0)]),
            ("DMR Network", [("Enable", m["dmr"]), ("LocalAddress", "127.0.0.1"), ("LocalPort", P["dmr_host"]), ("GatewayAddress", "127.0.0.1"),
                             ("GatewayPort", P["dmr_gw"]), ("Jitter", 360), ("Slot1", bool(d.get("slot1", True)) if duplex else False),
                             ("Slot2", bool(d.get("slot2", True))), ("Debug", 0)]),
            ("System Fusion Network", [("Enable", m["ysf"]), ("LocalAddress", "127.0.0.1"), ("LocalPort", P["ysf_host"]),
                                       ("GatewayAddress", "127.0.0.1"), ("GatewayPort", P["ysf_gw"]), ("Debug", 0)]),
            ("P25 Network", [("Enable", 0)]),
            ("NXDN Network", [("Enable", m["nxdn"]), ("Protocol", "Icom"), ("LocalAddress", "127.0.0.1"), ("LocalPort", P["nxdn_host"]),
                              ("GatewayAddress", "127.0.0.1"), ("GatewayPort", P["nxdn_gw"]), ("Jitter", 320), ("Debug", 0)]),
            ("POCSAG Network", [("Enable", 0)]), ("FM Network", [("Enable", 0)]),
        ])
    def info(i):
        return [("RXFrequency", i["rx"]), ("TXFrequency", i["tx"]), ("Power", 1), ("Latitude", float(st.get("lat") or 0)),
                ("Longitude", float(st.get("lon") or 0)), ("Height", 0), ("Name", (st.get("location") or "")[:20] or "EA Station"),
                ("Description", "EA Station Multi")]
    for i in insts:
        if i["name"] == "main":
            todo = [(k, i) for k in ("dmr", "ysf", "nxdn") if i["modes"][k]]
        else:
            todo = [(i["mode"], i)]
        for k, i in todo:
            P = ports(i); n = i.get("net") or {}; ex = bool(i.get("extra"))
            fn = (GW_BIN[k][2] + (f"-{i['name']}" if ex else "")) + ".ini"
            mq = "eastation-" + GW_BIN[k][0] + (f"-{i['name']}" if ex else "")
            if k == "ysf":
                y = dict(d.get("ysf") or {})
                if ex: y["startup"] = n.get("startup", "")
                net = [("InactivityTimeout", int(y["inactivity_min"]) if str(y.get("inactivity_min", "")).strip() else 10), ("Reconnect", 1), ("Revert", bool(y.get("revert"))), ("Debug", 0)]
                if str(y.get("startup") or "").strip(): net.insert(0, ("Startup", ysf_startup_name(y["startup"])))
                files[fn] = _ini([
                    ("General", [("Callsign", cs), ("Suffix", "RPT"), ("Id", did), ("RptAddress", "127.0.0.1"), ("RptPort", P["ysf_host"]),
                                 ("LocalAddress", "127.0.0.1"), ("LocalPort", P["ysf_gw"]), ("WiresXCommandPassthrough", bool(y.get("wiresx_passthrough"))),
                                 ("Debug", 0), ("Daemon", 0)]),
                    ("Info", info(i)), ("Log", [("DisplayLevel", 1), ("MQTTLevel", 1)]), ("APRS", [("Enable", 0)]),
                    ("MQTT", [("Address", "127.0.0.1"), ("Port", 1883), ("Keepalive", 60), ("Auth", 0), ("Name", mq)]),
                    ("Network", net),
                    ("YSF Network", [("Enable", 1), ("Port", P["ysf_net"]), ("Hosts", "/opt/eastation/dmr/YSFHosts.json"), ("ReloadTime", 60),
                                     ("ParrotAddress", "127.0.0.1"), ("ParrotPort", 42012)]),
                    ("FCS Network", [("Enable", 1), ("Rooms", "/opt/eastation/dmr/FCSRooms.txt"), ("Port", P["fcs_net"])]),
                    ("GPSD", [("Enable", 0)]), ("Remote Commands", [("Enable", 0)]),
                ])
            elif k == "nxdn":
                stc = n.get("static", "") if ex else nx.get("static")
                static = ",".join(x for x in re.split(r"[ ,;]+", str(stc or "")) if x.isdigit())
                nnet = [("Port", P["nxdn_net"]), ("HostsFile1", "/opt/eastation/dmr/NXDNHosts.json"), ("HostsFile2", "/opt/eastation/dmr/NXDNHosts-extra.txt"),
                        ("ReloadTime", 60), ("ParrotAddress", "127.0.0.1"), ("ParrotPort", 42021), ("RFHangTime", 120),
                        ("NetHangTime", 60), ("Debug", 0)]
                if static: nnet.insert(6, ("Static", static))
                files[fn] = _ini([
                    ("General", [("Callsign", cs), ("Suffix", "NXDN"), ("RptProtocol", "Icom"), ("RptAddress", "127.0.0.1"),
                                 ("RptPort", P["nxdn_host"]), ("LocalPort", P["nxdn_gw"]), ("Debug", 0), ("Daemon", 0)]),
                    ("Info", info(i)), ("Voice", [("Enabled", 0)]), ("APRS", [("Enable", 0)]),
                    ("Id Lookup", [("Name", "/var/lib/eastation/NXDN.csv"), ("Time", 24)]),
                    ("Log", [("DisplayLevel", 1), ("MQTTLevel", 1)]),
                    ("MQTT", [("Address", "127.0.0.1"), ("Port", 1883), ("Keepalive", 60), ("Auth", 0), ("Name", mq)]),
                    ("Network", nnet), ("GPSD", [("Enable", 0)]), ("Remote Commands", [("Enable", 0)]),
                ])
            else:
                net = n if ex else nw
                rid = (did + str(n.get("essid"))) if ex else rpt_id
                files[fn] = _ini([
                    ("General", [("Id", rid), ("Timeout", 10), ("RptAddress", "127.0.0.1"), ("RptPort", P["dmr_host"]),
                                 ("LocalAddress", "127.0.0.1"), ("LocalPort", P["dmr_gw"]), ("RuleTrace", 0), ("Daemon", 0),
                                 ("TrunkingEnabled", 0), ("Debug", 0)]),
                    ("Log", [("DisplayLevel", 1), ("MQTTLevel", 1)]),
                    ("Voice", [("Enabled", 0)]),
                    ("Info", [("Callsign", cs), ("TXFrequency", i["tx"]), ("RXFrequency", i["rx"]), ("Power", 1),
                              ("ColorCode", int(d.get("colour_code", 1))), ("Duplex", i["duplex"]), ("Slot1", i["duplex"]), ("Slot2", 1),
                              ("Latitude", float(st.get("lat") or 0)), ("Longitude", float(st.get("lon") or 0)), ("Height", 0),
                              ("Location", (st.get("location") or "")[:20] or "EA Station"), ("Description", "EA Station Multi"),
                              ("URL", "https://github.com/ea7bw1809/eastation-multi")]),
                    ("XLX Network", [("Enabled", 0)]),
                    ("DMR Network 1", [("Enabled", 1), ("Name", (net.get("name") or "DMR")[:20]), ("Address", str(net.get("host") or "").strip()),
                                       ("Port", int(net.get("port") or 62031)), ("PassAllPC", 1), ("PassAllPC", 2), ("PassAllTG", 1),
                                       ("PassAllTG", 2), ("Password", net.get("password") or "passw0rd"),
                                       *(dmr_options(net) if ex else []), ("Location", 1), ("Debug", 0)]),
                    *([] if ex else extra_dmr_networks(d, rid)),
                    ("GPSD", [("Enable", 0)]), ("APRS", [("Enable", 0)]),
                    ("MQTT", [("Address", "127.0.0.1"), ("Port", 1883), ("Keepalive", 60), ("Auth", 0), ("Name", mq)]),
                    ("Dynamic TG Control", [("Enable", 1)]),
                    ("Remote Commands", [("Enable", 0)]),
                ])
    if hub and insts:
        rf = c["rf"]; g = rf.get("gains") or {}
        crx, ctx = hub_centers(c, mode, insts)
        secs = [
            ("sdr", [("device", (rf.get("device") or "driver=sx").replace("eahub", "sx")), ("sample_rate", HUB_FS),
                     ("rx_freq", crx), ("tx_freq", ctx), ("ppm", float(rf.get("ppm_err") or 0)),
                     ("tx_lead_blocks", int(d.get("hub_lead_blocks", 4))),
                     ("lna", float(g.get("rx_gain_lna", 42))), ("pga", float(g.get("rx_gain_pga", 16))),
                     ("dac", float(g.get("tx_gain_dac", 9))), ("mixer", float(g.get("tx_gain_mixer", 30)))]),
            ("tetra", [("enabled", mode == "both"), ("level", float(d.get("tetra_level", 0.8)))]),
            ("hub", [("status", HUB_STATUS)]),
        ]
        # el nivel de cada canal se reparte para que la suma no sature
        lvl = float(d.get("level", 0.3)) if mode == "both" else min(0.9 / len(insts), float(d.get("level", 0.3)) * 3 / len(insts))
        for idx, i in enumerate(insts):
            secs.append((f"chan{idx + 1}", [("enabled", 1), ("name", i["name"]), ("rx_freq", i["rx"]), ("tx_freq", i["tx"]),
                                            ("level", round(lvl, 3)), ("control_delay", int(d.get("control_delay", -1))),
                                            ("modem_port", 48100 + idx), ("local_port", 48200 + idx)]))
        files["sdrhub.ini"] = _ini(secs)
    return files

TA_FORMATS = ("7bit", "iso", "utf8", "utf16")
TA_DROPIN = "/etc/systemd/system/eastation-mmdvmhost@.service.d/eastation-ta.conf"

def write_ta_format(c):
    """Formato del Talker Alias que añade MMDVM-Host (parche propio: variable EAS_TA_FORMAT).
    7 bits va bien con AnyTone; algunos Motorola solo muestran 8 bits / UTF-8 / UTF-16."""
    fmt = c["dmr"].get("ta_format") or "7bit"
    if fmt not in TA_FORMATS: fmt = "7bit"
    txt = f"[Service]\nEnvironment=EAS_TA_FORMAT={fmt}\n"
    try:
        with open(TA_DROPIN) as f:
            if f.read() == txt: return False
    except OSError: pass
    try:
        os.makedirs(os.path.dirname(TA_DROPIN), exist_ok=True)
        with open(TA_DROPIN, "w") as f: f.write(txt)
        _run(["systemctl", "daemon-reload"], timeout=30)
        return True
    except OSError: return False

def write_dmr_files(c, mode):
    os.makedirs(DMR_DIR, exist_ok=True)
    write_ta_format(c)
    for name, txt in dmr_files(c, mode).items():
        p = os.path.join(DMR_DIR, name); tmp = p + ".tmp"
        with open(tmp, "w") as f: f.write(txt)
        os.chmod(tmp, 0o600); os.replace(tmp, p)
    for f in ("/var/lib/eastation/DMRIds.dat", "/var/lib/eastation/NXDN.csv", "/opt/eastation/dmr/NXDNHosts-local.txt"):
        if not os.path.exists(f):
            os.makedirs(os.path.dirname(f), exist_ok=True); open(f, "a").close()

def gateways(insts):
    """(nombre, servicio) de las pasarelas que necesitan los canales."""
    out = []
    for i in insts:
        ms = [k for k in ("dmr", "ysf", "nxdn") if i["modes"][k]] if i["name"] == "main" else [i["mode"]]
        for k in ms:
            ii = dict(i, mode=k)
            out.append((GW_BIN[k][1] + ("" if not i.get("extra") else " " + i["label"].split(" ")[-1]), gw_unit(ii)))
    return out

def iq_unit(n): return f"eastation-mmdvmiq@{n}.service"
def host_unit(n): return f"eastation-mmdvmhost@{n}.service"

MODE_LOCK = threading.Lock()

# ------------------------------------------------------------ RF KILL
RFKILL_FLAG = "/var/lib/eastation/rfkill"
DEMO_RFK = [False]
PAT = None
DEMO_MUX = {"time": 0, "engine": True, "radios": 3, "cores": [
    {"name": "Core principal", "host": "core.example.net", "main": True, "up": True, "since": 0, "error": "", "groups": "", "rx": 0, "tx": 0},
    {"name": "Core 2", "host": "core2.example.net", "main": False, "up": True, "since": 0, "error": "", "groups": "2140-2149", "rx": 0, "tx": 0}]}

def rfkill_on(): return os.path.exists(RFKILL_FLAG)

def rf_units(cfg):
    """Servicios que emiten: la BTS TETRA, el repartidor del SXceiver y los MMDVM-IQ (los MMDVM-Host
    y las pasarelas no emiten nada, se quedan como están)."""
    c = cfg.data
    return [c["engine"]["unit"], DMR_UNITS["hub"]] + [iq_unit(n) for n in sorted(loaded_instances() | set(INST_NAMES))]

def rfkill_set(cfg, on, why="panel"):
    """Corta toda la emisión al momento (y no deja que nada la vuelva a arrancar) o la devuelve.
    El corte sigue tras reiniciar la Pi hasta que se quite desde el panel."""
    with MODE_LOCK:
        units = rf_units(cfg)
        if on:
            os.makedirs(os.path.dirname(RFKILL_FLAG), exist_ok=True)
            with open(RFKILL_FLAG, "w") as f: f.write(f"{int(time.time())} {why}\n")
            for u in units: _run(["systemctl", "stop", u], 30)
            _run(["systemctl", "mask", "--runtime"] + units, 30)
            S.emit("alert", level="warn", what="rfkill", text=f"RF KILL: emisión cortada ({why})")
            return True, "Emisión cortada: TETRA, DMR, YSF y NXDN sin RF"
        try: os.remove(RFKILL_FLAG)
        except OSError: pass
        _run(["systemctl", "unmask", "--runtime"] + units, 30)
    ok, msg = apply_mode(cfg)                                     # vuelve todo tal como estaba configurado
    S.emit("engine", state="rfkill", text="RF KILL quitado: " + (msg if ok else "error: " + msg)[:160])
    return ok, ("Emisión devuelta" if ok else msg)

def rfkill_boot(cfg):
    """Al arrancar con el corte puesto: los servicios ya se han lanzado solos, se vuelven a parar."""
    if rfkill_on():
        print("RF KILL activo: se para la emisión")
        units = rf_units(cfg)
        for u in units: _run(["systemctl", "stop", u], 30)
        _run(["systemctl", "mask", "--runtime"] + units, 30)

def apply_mode(cfg, new_mode=None):
    """Cambia el modo de radio (de uno en uno: el vigilante no toca nada mientras tanto)."""
    if rfkill_on(): return False, "RF KILL activo: quítalo primero (botón RF KILL de arriba)"
    with MODE_LOCK:
        return _apply_mode(cfg, new_mode)

class MmdvmWatchdog:
    """Vigila los servicios del modo MMDVM: si uno se para o un canal se queda sin MMDVM-IQ,
    lo vuelve a arrancar y lo anota en el registro. Como mucho 3 intentos por servicio cada 15 min."""
    def __init__(self, cfg): self.cfg = cfg; self.tries = {}; self.gave_up = set(); self.no_modem = {}

    def _allow(self, key):
        now = time.time(); t = [x for x in self.tries.get(key, []) if now - x < 900]
        if len(t) >= 3:
            if key not in self.gave_up:
                self.gave_up.add(key)
                S.emit("alert", level="warn", what="mmdvm", text=f"{key} se sigue parando: revisa su log en Modo y DMR")
            self.tries[key] = t; return False
        t.append(now); self.tries[key] = t; self.gave_up.discard(key); return True

    def _fix(self, key, unit, why):
        if not self._allow(key): return
        S.emit("alert", level="warn", what="mmdvm", text=f"{key} {why}: se vuelve a arrancar")
        _systemctl("restart", unit)

    def tick(self):
        c = self.cfg.data; mode = radio_mode(c)
        if mode == "tetra" or rfkill_on() or not MODE_LOCK.acquire(blocking=False): return
        try:
            insts = mm_instances(c, mode); mm = mm_modes(c); hub = uses_hub(c, mode)
            if hub and engine_status(DMR_UNITS["hub"]) not in ("active", "activating"):
                if self._allow("ea-sdrhub"):
                    S.emit("alert", level="warn", what="mmdvm", text="ea-sdrhub estaba parado: se vuelve a montar el modo")
                    _apply_mode(self.cfg)          # ya tenemos MODE_LOCK
                return
            st = {}
            if hub:
                try:
                    with open(HUB_STATUS) as f: st = {x.get("name"): x for x in json.load(f).get("channels") or []}
                except Exception: st = {}
            for i in insts:
                n = i["name"]; lab = i["label"]
                for unit, what in ((iq_unit(n), f"MMDVM-IQ {lab}"), (host_unit(n), f"MMDVM-Host {lab}")):
                    s = engine_status(unit)
                    if s not in ("active", "activating"): self._fix(what, unit, f"estaba {s}")
                ch = st.get(n)
                if ch is not None and not ch.get("modem"):
                    t0 = self.no_modem.setdefault(n, time.time())
                    if time.time() - t0 > 60:
                        self.no_modem.pop(n, None); self._fix(f"MMDVM-IQ {lab}", iq_unit(n), "no responde al repartidor")
                else: self.no_modem.pop(n, None)
            for what, unit in gateways(insts):
                s = engine_status(unit)
                if s not in ("active", "activating"): self._fix(what, unit, f"estaba {s}")
        except Exception as e:
            print("vigilante MMDVM:", e, file=sys.stderr, flush=True)
        finally:
            MODE_LOCK.release()

    def loop(self):
        time.sleep(120)                 # dejar que arranque todo al encender
        while True:
            if dmr_installed().get("MMDVM-Host"): self.tick()
            time.sleep(30)

def _apply_mode(cfg, new_mode=None):
    """Cambia el modo de radio: genera configs y arranca/para los servicios. Devuelve (ok, mensaje)."""
    c = cfg.data; mode = new_mode or radio_mode(c)
    if mode not in MODES: return False, "modo desconocido"
    errs = dmr_errors(c, mode)
    if errs: return False, "; ".join(errs)
    have = dmr_installed(); hub = uses_hub(c, mode); insts = mm_instances(c, mode)
    if mode != "tetra":
        mm = mm_modes(c)
        need = (["MMDVM-IQ", "MMDVM-Host", "mosquitto"] + (["DMRGateway"] if mm["dmr"] else []) + (["YSFGateway"] if mm["ysf"] else [])
                + (["NXDNGateway"] if mm["nxdn"] else []) + (["ea-sdrhub"] if hub else []) + (["eahub_module"] if mode == "both" else []))
        miss = [n for n in need if not have.get(n)]
        if miss: return False, "falta instalar (" + ", ".join(miss) + "): pulsa «Instalar MMDVM»"
    eng = c["engine"]["unit"]
    c.setdefault("radio", {})["mode"] = mode; cfg.save()
    steps = []; used = {i["name"] for i in insts}
    # 1) parar lo que sobra (y los canales de MMDVM, que se vuelven a arrancar con la config nueva)
    for n in sorted(loaded_instances()):
        systemctl("stop", iq_unit(n)); systemctl("stop", host_unit(n))
        if n not in used: systemctl("disable", iq_unit(n)); systemctl("disable", host_unit(n))
        if n not in INST_NAMES:              # pasarelas de canales extra
            for u in ("dmrgw", "ysfgw", "nxdngw"):
                gu = f"eastation-{u}@{n}.service"; systemctl("stop", gu)
                if n not in used: systemctl("disable", gu)
    if not hub: systemctl("disable", DMR_UNITS["hub"]); systemctl("stop", DMR_UNITS["hub"])
    if mode == "tetra":
        for u in ("gw", "ysf", "nxdn"): systemctl("disable", DMR_UNITS[u]); systemctl("stop", DMR_UNITS[u])
    else:
        write_dmr_files(c, mode)
    if mode == "dmr":
        systemctl("disable", eng); systemctl("stop", eng); steps.append("BTS TETRA parada")
    # 2) arrancar lo que toca
    if hub:
        if mode == "both": systemctl("stop", eng)
        try: os.remove(HUB_STATUS)
        except OSError: pass
        systemctl("enable", DMR_UNITS["hub"]); ok, msg = systemctl("restart", DMR_UNITS["hub"])
        if not ok: return False, "no arranca ea-sdrhub: " + msg[:200]
        for _ in range(60):                       # esperar a que el hub tenga el SXceiver (al encender tarda más)
            if os.path.exists(HUB_STATUS): break
            time.sleep(0.5)
        else: return False, "ea-sdrhub no responde: mira su log en Modo y DMR → Ver log"
        steps.append("SXceiver repartido (ea-sdrhub)")
    if mode in ("tetra", "both"):
        ok, msg = render_engine_config(cfg)
        if not ok: return False, msg
        systemctl("enable", eng); ok, msg = systemctl("restart", eng)
        steps.append("BTS TETRA en marcha" if ok else "la BTS TETRA no arranca: " + msg[:120])
    if mode != "tetra":
        systemctl("enable", "mosquitto.service"); systemctl("start", "mosquitto.service")
        mm = mm_modes(c)
        for u in ("gw", "ysf", "nxdn"):
            if not mm[GW_OF[u]]:
                systemctl("disable", DMR_UNITS[u]); systemctl("stop", DMR_UNITS[u])
        if any(i.get("extra") for i in insts): ensure_gw_templates()
        for what, unit in gateways(insts):
            systemctl("enable", unit); ok, msg = systemctl("restart", unit)
            if not ok: steps.append(f"{what} no arranca: {msg[:120]}")
        for i in insts:
            for unit in (iq_unit(i["name"]), host_unit(i["name"])):
                systemctl("enable", unit); ok, msg = systemctl("restart", unit)
                if not ok: steps.append(f"{unit} no arranca: {msg[:120]}")
        if mm_layout(c) == "multi": steps.append(" · ".join(f"{i['label']} {i['tx']/1e6:.4f}" for i in insts) + " MHz")
        else: steps.append(" + ".join(k.upper() for k, v in mm.items() if v) + " en marcha")
    S.emit("config", text="Modo de radio: " + {"tetra": "TETRA", "dmr": "MMDVM", "both": "TETRA + MMDVM"}[mode])
    return True, " · ".join(steps)

def dmr_status(c):
    st = {"mode": radio_mode(c), "installed": dmr_installed(), "units": {}, "hub": None,
          "simultaneous": dict(zip(("ok", "model"), can_simultaneous())), "install": DMRINST.info() if DMRINST else None}
    insts = mm_instances(c) if radio_mode(c) != "tetra" else mm_instances(c, "dmr")
    for k in ("hub", "gw", "ysf", "nxdn"): st["units"][k] = engine_status(DMR_UNITS[k])
    for what, unit in gateways(insts):
        if "@" in unit: st["units"][unit.split(".")[0].replace("eastation-", "")] = engine_status(unit)
    st["max_channels"] = max_channels()
    st["units"]["engine"] = engine_status(c["engine"]["unit"]); st["units"]["mqtt"] = engine_status("mosquitto.service")
    st["channels"] = [{"name": i["name"], "label": i["label"], "tx": i["tx"], "rx": i["rx"], "iq": engine_status(iq_unit(i["name"])),
                       "host": engine_status(host_unit(i["name"]))} for i in insts]
    try:
        with open(HUB_STATUS) as f: st["hub"] = json.load(f)
    except Exception: pass
    with S.lock: st["slots"] = {str(k): (dict(v) if v else None) for k, v in S.dmr.items()}
    st["modes"] = mm_modes(c); st["layout"] = mm_layout(c)
    if uses_hub(c, radio_mode(c) if radio_mode(c) != "tetra" else "dmr") and insts and all(400e6 < i["tx"] < 480e6 for i in insts):
        crx, ctx = hub_centers(c, radio_mode(c) if radio_mode(c) != "tetra" else "dmr", insts)
        st["centers"] = {"rx": crx, "tx": ctx}
    return st

class DmrInstaller:
    """Descarga el repositorio y ejecuta tools/install-dmr.sh (compila MMDVM-IQ, MMDVM-Host,
    DMRGateway y ea-sdrhub en la Raspberry). Tarda unos minutos."""
    LOG = "/var/log/eastation-dmr-install.log"

    def __init__(self, cfg): self.cfg = cfg; self.busy = False; self.result = ""; self.started = 0

    def info(self):
        tail = ""
        try:
            with open(self.LOG, errors="replace") as f: tail = "".join(f.readlines()[-25:])
        except OSError: pass
        return {"busy": self.busy, "result": self.result, "started": self.started, "log": tail}

    def start(self):
        if self.busy: return False, "ya se está instalando"
        self.busy = True; self.result = ""; self.started = time.time()
        threading.Thread(target=self._run, daemon=True).start()
        return True, "Instalando DMR: tarda entre 5 y 20 minutos"

    def _run(self):
        import tarfile, io
        src = "/opt/eastation/src-multi"
        try:
            with open(self.LOG, "w") as log:
                log.write("Descargando EA Station Multi…\n"); log.flush()
                u = self.cfg.data["update"]
                data = UPD._get(f"https://codeload.github.com/{u['repo']}/tar.gz/{u['branch']}", timeout=180)
                shutil.rmtree(src, ignore_errors=True); os.makedirs(src)
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                    for m in tf.getmembers():
                        parts = m.name.split("/", 1)
                        if len(parts) < 2 or ".." in parts[1].split("/") or not (m.isfile() or m.isdir()): continue
                        m.name = parts[1]
                        try: tf.extract(m, src, filter="data")
                        except TypeError: tf.extract(m, src)
                script = os.path.join(src, "tools", "install-dmr.sh")
                if not os.path.isfile(script): raise RuntimeError("el repositorio no trae tools/install-dmr.sh")
                log.write("Compilando (esto tarda)…\n"); log.flush()
                r = subprocess.run(["bash", script, src], stdout=log, stderr=subprocess.STDOUT, timeout=3600)
            self.result = "ok" if r.returncode == 0 else f"error (código {r.returncode})"
        except Exception as e:
            self.result = "error: " + str(e)[:200]
            try:
                with open(self.LOG, "a") as log: log.write("\n" + self.result + "\n")
            except OSError: pass
        finally:
            self.busy = False
            S.emit("config", text="Instalación DMR: " + ("terminada" if self.result == "ok" else self.result))

DMRINST = None

YSF_ROOM = {}       # pasarela YSF ("ysf", "ysf2"…) -> sala conectada (None = sin sala), según su log

def ysf_room_from_log(line):
    """Sala de un mensaje del log de YSFGateway. Devuelve (True, sala|None) si el mensaje cambia la sala."""
    t = str(line)
    if re.search(r"Disconnect|isconnecting|Unlink|Link has failed", t): return True, None
    m = re.search(r'(?:onnect(?:ion)? to|Linked to)\s+\S+\s+-\s+"([^"]+)"', t)
    if m: return True, m.group(1).strip()
    m = re.search(r"(?:onnect(?:ion)? to|Linked to)\s+(FCS\d{3,5})", t)
    if m: return True, m.group(1)
    return False, None

def ysf_room(inst):
    """Sala YSF en la que está la pasarela del canal (la del log o, si aún no hay, la de arranque)."""
    if inst in YSF_ROOM: return YSF_ROOM[inst] or "Sin sala"
    d = CFG.data["dmr"]
    if inst in ("ysf", "main"): st = (d.get("ysf") or {}).get("startup", "")
    else:
        i = next((x for x in mm_instances(CFG.data) if x["name"] == inst), None); st = ((i or {}).get("net") or {}).get("startup", "")
    return ysf_startup_name(st) if str(st or "").strip() else ""

class DmrListener:
    """Lee la actividad que publican por MQTT los MMDVM-Host de cada canal (eastation-host-<canal>/json)."""
    def __init__(self): self.proc = None

    def loop(self):
        while True:
            if radio_mode(CFG.data) == "tetra" or not shutil.which("mosquitto_sub"):
                time.sleep(10); return
            try:
                self.proc = subprocess.Popen(["mosquitto_sub", "-h", "127.0.0.1", "-v", "-t", "+/json", "-t", "+/log"],
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
                for line in self.proc.stdout:
                    try:
                        topic, _, payload = line.partition(" ")
                        if topic.startswith("eastation-ysfgw") and topic.endswith("/log"):
                            g = topic.split("/")[0][len("eastation-ysfgw"):].lstrip("-") or "ysf"
                            ch, room = ysf_room_from_log(payload)
                            if ch: YSF_ROOM[g] = room
                            continue
                        if not topic.startswith("eastation-host-") or not topic.endswith("/json"): continue
                        self.handle(json.loads(payload), topic[len("eastation-host-"):-len("/json")])
                    except Exception: pass
            except Exception: pass
            time.sleep(5)

    def handle(self, m, inst="main"):
        base = inst in ("main", "dmr", "ysf", "nxdn")
        rk = lambda mode: mode if inst == "main" else inst          # clave de LAST_RF
        key = lambda mode: mode if base else inst                     # clave de quién habla (YSF / NXDN)
        y = m.get("YSF")
        if isinstance(y, dict):
            act = y.get("action"); src = "red" if y.get("source") == "network" else "rf"
            cs = str(y.get("src_callsign") or "").strip()
            if act == "start" and cs and src == "rf":
                try: dgi = int(y.get("dg-id"))
                except (TypeError, ValueError): dgi = -1
                tgt = next((k for k, v in REMOTE_DGID.items() if v == dgi), None)
                if tgt: remote_mode_request(tgt, "ysf", cs, cs)
            if act in ("start", "late_entry") and cs:
                dg = y.get("dg-id"); room = ysf_room("ysf" if base else inst)
                S.mm_start(key("ysf"), cs, room or (f"DG-ID {dg}" if dg not in (None, "") else "YSF"), src, "ysf", callsign=cs.split("-")[0].split("/")[0])
            elif act in ("end", "lost", "rejected", "timeout"):
                if src == "rf" and y.get("ber") is not None: LAST_RF[rk("ysf")] = {"cs": cs, "ber": y.get("ber"), "t": time.time()}
                S.mm_end(key("ysf"))
            return
        n = m.get("NXDN")
        if isinstance(n, dict):
            act = n.get("action"); src = "red" if n.get("source") == "network" else "rf"
            if act == "start" and src == "rf" and n.get("src_id"):
                tgt = next((k for k, v in remote_codes().items() if str(v) == str(n.get("dst_id"))), None)
                if tgt: remote_mode_request(tgt, "nxdn", str(n["src_id"]), n["src_id"])
            if act in ("start", "late_entry") and n.get("src_id"):
                info = str(n.get("src_info") or "").strip(); cs = info.split()[0] if info else None
                dst = str(n.get("dst_id") or "?") if n.get("group") == "yes" else "PC " + str(n.get("dst_id") or "?")
                S.mm_start(key("nxdn"), n["src_id"], dst, src, "nxdn", callsign=cs)
            elif act in ("end", "lost", "rejected", "timeout"):
                if src == "rf" and n.get("ber") is not None: LAST_RF[rk("nxdn")] = {"cs": str(n.get("src_id") or ""), "ber": n.get("ber"), "t": time.time()}
                S.mm_end(key("nxdn"))
            return
        d = m.get("DMR")
        if not isinstance(d, dict): return
        act = d.get("action"); slot = int(d.get("slot") or 0)
        if slot not in (1, 2): return
        src = "red" if d.get("source") == "network" else "rf"
        if act == "start" and src == "rf" and d.get("src_id") and d.get("group") != "yes":
            tgt = next((k for k, v in remote_codes().items() if str(v) == str(d.get("dst_id"))), None)
            if tgt: remote_mode_request(tgt, "dmr", S.who(str(d["src_id"]))[0] if hasattr(S, "who") else str(d["src_id"]), d["src_id"])
        k = slot if base else f"{inst}:{slot}"
        if act in ("start", "late_entry") and d.get("src_id"):
            S.dmr_start(k, d["src_id"], d.get("dst_id"), d.get("group") == "yes", src, ts=slot, net=dmr_net_name(inst, d.get("dst_id")))
        elif act in ("end", "lost", "timeout"):
            if src == "rf" and d.get("ber") is not None: LAST_RF[rk("dmr")] = {"cs": str(d.get("src_id") or ""), "ber": d.get("ber"), "t": time.time()}
            S.dmr_end(k, d.get("ber"))

def dmr_net_name(inst, dst):
    """Red DMR de un pase: la del canal añadido, la red adicional si el TG lleva su prefijo, o la principal."""
    try:
        c = CFG.data; d = c.get("dmr") or {}
        if inst not in ("main", "dmr"):
            i = next((i for i in mm_instances(c) if i["name"] == inst), None)
            n = (i or {}).get("net") or {}
            return n.get("name") or n.get("host") or inst.upper()
        try: tg = int(str(dst))
        except (TypeError, ValueError): tg = 0
        for x in d.get("networks2") or []:
            pre = int(x.get("prefix") or 0) * 1000000
            if x.get("enabled") and pre and pre < tg < pre + 1000000: return x.get("name") or x.get("host") or ""
        nw = d.get("network") or {}
        return nw.get("name") or "BrandMeister"
    except Exception: return ""

DMRL = None
CFG = None
LAST_RF = {}        # último paso por RF de cada modo: {"dmr"|"ysf"|"nxdn": {"cs", "ber", "t"}}
HUB_SPEC = "/run/eastation/sdrhub-spec.json"
GOOD_BAND = 150_000  # a más de esto del centro el canal está en el borde de la banda del SXceiver

def rf_channels(c, demo=False):
    """Canales repartidos en el SXceiver con su posición en la banda, nivel y espectro (para «RF en directo»)."""
    mode = radio_mode(c); insts = mm_instances(c, mode) if mode != "tetra" else []
    hub = mode != "tetra" and uses_hub(c, mode)
    out = {"mode": mode, "layout": mm_layout(c), "hub": bool(hub), "band": HUB_BAND, "good": GOOD_BAND}
    if not hub and not demo: return out
    crx, ctx = hub_centers(c, mode, insts) if insts else (0, 0)
    st, spec = {}, None
    try:
        with open(HUB_STATUS) as f: st = json.load(f)
    except Exception: pass
    try:
        if time.time() - os.path.getmtime(HUB_SPEC) < 5:
            with open(HUB_SPEC) as f: spec = json.load(f)
    except Exception: pass
    lv = {x.get("name"): x for x in st.get("channels") or []}
    chans = []
    if mode == "both": chans.append({"name": "tetra", "label": "TETRA", "tx": ctx, "rx": crx, "level_dbfs": None, "on_air": True})
    for i in insts:
        h = lv.get(i["name"]) or {}; last = LAST_RF.get(i["name"])
        chans.append({"name": i["name"], "label": i["label"], "tx": i["tx"], "rx": i["rx"],
                      "level_dbfs": h.get("level_dbfs"), "on_air": bool(h.get("tx")), "tx_gaps": h.get("tx_gaps"),
                      "last": last if last and time.time() - last["t"] < 3600 else None})
    out.update(center_tx=ctx, center_rx=crx, fs=st.get("fs") or HUB_FS, channels=chans,
               tx_late=st.get("tx_late"), spectrum=spec)
    if demo and not insts:
        out.update(hub=True, center_tx=438250000, center_rx=430650000, fs=HUB_FS, spectrum=None,
                   channels=[{"name": "dmr", "label": "DMR", "tx": 438200000, "rx": 430600000, "level_dbfs": -71.0, "on_air": False,
                              "last": {"cs": "EA0DM2", "ber": 0.4, "t": time.time()}},
                             {"name": "ysf", "label": "YSF", "tx": 438300000, "rx": 430700000, "level_dbfs": -74.0, "on_air": True,
                              "last": {"cs": "F0DM1", "ber": 0.6, "t": time.time()}}])
        def fake(offs, peak):
            return [round(-112 + random.uniform(-2, 2) + sum(peak * math.exp(-(((-300 + (i + .5) * 600 / 256) - o) / 5.5) ** 4 / 2.2)
                                                             for o in offs), 1) for i in range(256)]
        out["spectrum"] = {"tx": fake([-50, 50], 82), "rx": fake([-50, 50], 40)}
    return out

ENG = None

# ------------------------------------------------------- enlace con el motor
class EngineLink:
    """Cliente WebSocket (solo librería estándar) del panel interno de bluestation-bs.
    Da eventos exactos (registros, llamadas, SDS, RSSI, Brew) y los datos RF en directo."""
    def __init__(self, cfg):
        self.cfg = cfg; self.last_visual = 0; self.sk = None; self.cookie = None; self.wlock = threading.Lock()
        threading.Thread(target=self.loop, daemon=True).start()

    def command(self, obj):
        """Manda una orden al motor por el WebSocket (SDS, kick…)."""
        sk = self.sk
        if not sk or not S.link_ok: return False, "el panel no está enlazado con el motor"
        try:
            with self.wlock: self.send_frame(sk, 0x1, json.dumps(obj).encode())
            return True, "enviado"
        except Exception as e: return False, "error enviando al motor: " + str(e)[:100]

    def post(self, path, obj):
        """POST autenticado al panel interno del motor (p. ej. lista blanca en caliente)."""
        import http.client
        ed = self.cfg.data["engine_dash"]
        for _ in range(2):
            if not self.cookie: self.cookie = self.login()
            h = http.client.HTTPSConnection("127.0.0.1", int(ed["port"]), context=self.ctx(), timeout=8)
            h.request("POST", path, json.dumps(obj), {"Content-Type": "application/json", "Cookie": self.cookie})
            r = h.getresponse(); body = r.read().decode("utf-8", "replace")
            if r.status == 401: self.cookie = None; return
            return r.status == 200, body[:160]
        return False, "sin sesión con el motor"

    def ctx(self):
        import ssl
        c = ssl.create_default_context(); c.check_hostname = False; c.verify_mode = ssl.CERT_NONE
        return c        # certificado autofirmado del motor; la conexión no sale de la Pi

    def login(self):
        import http.client
        ed = self.cfg.data["engine_dash"]
        h = http.client.HTTPSConnection("127.0.0.1", int(ed["port"]), context=self.ctx(), timeout=5)
        h.request("POST", "/api/login", json.dumps({"user": ed["user"], "password": ed["password"]}),
                  {"Content-Type": "application/json"})
        r = h.getresponse(); r.read()
        if r.status != 200: raise RuntimeError(f"login del motor: HTTP {r.status}")
        for k, v in r.getheaders():
            if k.lower() == "set-cookie" and v.startswith("fs_session="): return v.split(";")[0]
        raise RuntimeError("el motor no devolvió sesión")

    def connect(self, cookie):
        import socket
        ed = self.cfg.data["engine_dash"]
        raw = socket.create_connection(("127.0.0.1", int(ed["port"])), timeout=15)
        sk = self.ctx().wrap_socket(raw, server_hostname="127.0.0.1")
        key = base64.b64encode(os.urandom(16)).decode()
        sk.sendall((f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                    f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nCookie: {cookie}\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            d = sk.recv(4096)
            if not d: raise RuntimeError("el motor cerró la conexión")
            buf += d
        head, rest = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n")[0]: raise RuntimeError("WebSocket rechazado: " + head.split(b"\r\n")[0].decode())
        return sk, rest

    @staticmethod
    def send_frame(sk, op, payload=b""):
        mask = os.urandom(4); n = len(payload)
        hdr = bytes([0x80 | op]) + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + n.to_bytes(2, "big"))
        sk.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    def frames(self, sk, buf):
        msg = b""
        while True:
            while len(buf) < 2:
                d = sk.recv(65536)
                if not d: return
                buf += d
            b0, b1 = buf[0], buf[1]; op = b0 & 0x0F; n = b1 & 0x7F; i = 2
            if n == 126: need = 4
            elif n == 127: need = 10
            else: need = 2
            while len(buf) < need:
                d = sk.recv(65536)
                if not d: return
                buf += d
            if n == 126: n = int.from_bytes(buf[2:4], "big"); i = 4
            elif n == 127: n = int.from_bytes(buf[2:10], "big"); i = 10
            if b1 & 0x80: i += 4                       # el servidor no debería enmascarar
            while len(buf) < i + n:
                d = sk.recv(max(65536, i + n - len(buf)))
                if not d: return
                buf += d
            payload, buf = buf[i:i + n], buf[i + n:]
            if op == 0x9: self.send_frame(sk, 0xA, payload); return
            if op == 0x8: return
            if op in (0x1, 0x0, 0x2):
                msg += payload
                if b0 & 0x80:
                    yield msg; msg = b""

    def loop(self):
        while True:
            try:
                S.link = "conectando"; cookie = self.login(); self.cookie = cookie
                sk, rest = self.connect(cookie); sk.settimeout(60); self.sk = sk
                S.link = "conectado"; S.link_ok = True
                S.emit("engine", state="enlace", text="Conectado al motor: eventos y RF en directo")
                for m in self.frames(sk, rest):
                    try: self.handle(json.loads(m))
                    except Exception as e: print("motor:", e)
                raise RuntimeError("conexión cerrada")
            except Exception as e:
                was = S.link_ok; S.link_ok = False; S.link = "sin conexión: " + str(e)[:80]; self.sk = None
                if was: S.emit("engine", state="enlace", text="Perdida la conexión con el motor")
                time.sleep(5)

    def handle(self, m):
        t = m.get("type")
        if t in ("tx_visual", "tx_quality", "sdr_health"):
            S.rf[t] = m; S.rf[t]["_t"] = time.time()
            if t == "tx_visual":
                if time.time() - self.last_visual < 0.2: return
                self.last_visual = time.time()
            S.live({"kind": "rf", **m}); return
        if t == "snapshot":
            for k, src in (("tx_visual", "last_tx_visual"), ("tx_quality", "last_tx_quality"), ("sdr_health", "last_sdr_health")):
                if m.get(src): S.rf[k] = dict(m[src], type=k, _t=time.time())
            if m.get("brew_online") is not None: S.brew = bool(m["brew_online"])
            live = {str(e.get("issi")) for e in m.get("emergencies") or []}
            for e in m.get("emergencies") or []:
                S.emerg_add(e.get("issi"), "estado", e.get("dest_ssi"), time.time() - float(e.get("started_secs_ago") or 0))
            for i in [k for k, v in S.emerg.items() if v["kind"] == "estado" and k not in live]: S.emerg_del(i, "motor")
            return
        if t == "ms_cell":
            nm = multinet_names(self.cfg.data)
            with S.lock:
                tt = S.terminals.get(str(m.get("issi")))
                if tt:
                    tt["cell"] = int(m.get("cell") or 0)
                    tt["net"] = nm[tt["cell"]] if nm and tt["cell"] < len(nm) else ""
            return
        if t == "ms_registered":
            S.register(m["issi"])
            if str(m["issi"]) in {str(x) for x in self.cfg.data["cell"].get("issi_blocklist", [])}:
                self.command({"type": "kick", "issi": int(m["issi"])})
                S.emit("alert", level="warn", what="block", issi=str(m["issi"]),
                       text=f"Terminal bloqueado {S.who(m['issi'])[0]} intentó registrarse: expulsado")
        elif t == "ms_deregistered": S.deregister(m["issi"])
        elif t == "ms_rssi":
            with S.lock:
                tt = S.terminals.get(str(m["issi"]))
                if tt: tt["rssi_dbfs"] = round(float(m["rssi_dbfs"]), 1); tt["last"] = time.time(); tt["rssi_kind"] = "dBFS"
            if tt and TDB: TDB.sample(str(m["issi"]), tt["rssi_dbfs"], "dBFS")
        elif t == "call_started":
            ts = int(m.get("ts") or 0); ts = ts if ts in (2, 3, 4) else None
            issi = m.get("caller_issi") or None
            src = "rf" if issi and S.terminals.get(str(issi), {}).get("online") else "red"
            cell, net = multinet_cell_of(self.cfg.data, m.get("carrier_num"))
            if ts and cell: ts += 4 * cell
            S.call_start(issi, m.get("gssi") or m.get("called_issi"), ts, src, net)
            if int(m.get("priority") or 0) >= 15 and issi:   # llamada de emergencia (prioridad 15)
                S.emerg_add(issi, "llamada", m.get("gssi") or m.get("called_issi"))
            with S.lock:
                n = ts if ts else next((k for k, v in S.timeslots.items() if v and v.get("gssi") == str(m.get("gssi"))), None)
                S.calls[m.get("call_id")] = (n, str(m.get("gssi")))
        elif t == "speaker_changed":
            info = S.calls.get(m.get("call_id"))
            if info and info[0]:
                issi = str(m.get("speaker_issi"))
                inf = S.speaker(info[0], issi, "rf" if S.terminals.get(issi, {}).get("online") else "red")
                cs = inf["callsign"]
                S.emit("speaker", issi=issi, callsign=cs, gssi=info[1], ts=info[0])
        elif t == "call_ended":
            info = S.calls.pop(m.get("call_id"), None)
            S.call_end(info[1] if info else None, key=info[0] if info else None)
        elif t == "sds_log":
            if m.get("direction") == "rx" and int(m.get("protocol_id") or 0) == 10:   # posición LIP
                g = LIP_RE.search(m.get("text") or "")
                if g:
                    la, lo = float(g.group(1)), float(g.group(2))
                    if abs(la) <= 90 and abs(lo) <= 180 and not (abs(la) < 1e-9 and abs(lo) < 1e-9):
                        with S.lock: S.pos[str(m.get("source_issi"))] = (la, lo, time.time())
                        if str(m.get("source_issi")) in S.emerg: S.live({"kind": "emerg"})
                return
            S.sds(m.get("source_issi"), m.get("dest_issi"), m.get("text") or "")
            if m.get("direction") == "rx" and str(m.get("dest_issi")) == "9999" and not (m.get("text") or "").strip():
                print("SDS al 9999 sin texto (el motor no lo ha descodificado):", json.dumps(m, ensure_ascii=False)[:600])
            if (m.get("direction") == "rx" and str(m.get("dest_issi")) == "9999" and not m.get("is_group")
                    and (m.get("text") or "").strip()):
                threading.Thread(target=SDSCMD.handle, args=(str(m.get("source_issi")), m["text"]), daemon=True).start()
        elif t == "emergency_added":
            S.emerg_add(m.get("issi"), "estado", m.get("dest_ssi", ""))
        elif t == "emergency_removed":
            e = S.emerg.get(str(m.get("issi")))
            if e and not e.get("call"): S.emerg_del(m.get("issi"), "walkie")
        elif t == "brew_status":
            S.brew = bool(m.get("connected"))
            S.emit("engine", state="brew", text="Core Brew conectado" if S.brew else "Core Brew desconectado")

def time_synced():
    """¿Ha puesto la hora el NTP? Sin reloj propio, la Pi arranca con la hora de su último apagado."""
    ok, out = _run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], 5)
    return ok and out.strip() == "yes"

def brew_reachable(host, port, tls):
    """¿Se llega al core desde aquí? (DNS + TCP, sin tocar la sesión del motor)."""
    import socket
    try:
        socket.create_connection((host, int(port)), timeout=6).close(); return True
    except OSError: return False

ENGINE_TIME_DROPIN = "/etc/systemd/system/eastation-bs.service.d/eastation-hora.conf"
ENGINE_TIME_TXT = """# EA Station: antes de arrancar la BTS, espera (como mucho 90 s) a que la Pi tenga la hora
# buena por NTP. Sin ella la conexión TLS con Brew falla (pasa en el coche al arrancar)
[Service]
TimeoutStartSec=180
ExecStartPre=/bin/sh -c 'for i in $(seq 1 45); do [ "$(timedatectl show -p NTPSynchronized --value)" = yes ] && exit 0; sleep 2; done; exit 0'
"""

def ensure_engine_time_dropin():
    try:
        with open(ENGINE_TIME_DROPIN) as f:
            if f.read() == ENGINE_TIME_TXT: return
    except OSError: pass
    try:
        os.makedirs(os.path.dirname(ENGINE_TIME_DROPIN), exist_ok=True)
        with open(ENGINE_TIME_DROPIN, "w") as f: f.write(ENGINE_TIME_TXT)
        _run(["systemctl", "daemon-reload"], 30)
    except OSError as e: print("no se pudo escribir", ENGINE_TIME_DROPIN, e)

class BrewGuard:
    """En el coche la Pi arranca antes de que el móvil dé internet: la primera conexión con
    Brew falla (sin red o con la hora mal, y con la hora mal el TLS no valida). Este vigilante
    reinicia el motor cuando la hora se pone bien o cuando el core vuelve a ser alcanzable y
    Brew sigue caído. Como mucho una vez cada 5 minutos."""
    # El motor reconecta solo con el core en 1-2 min; reiniciarlo antes borra la lista de
    # walkies registrados. Solo se reinicia si Brew lleva caído más de esto.
    DOWN_SECS = 180
    GAP_SECS = 300

    def __init__(self, cfg): self.cfg = cfg; self.down_since = None; self.last = 0; self.was_synced = None

    def restart(self, why):
        self.last = time.time(); self.down_since = None
        S.emit("engine", state="brew", text="Reconectando con Brew: " + why)
        systemctl("restart", self.cfg.data["engine"]["unit"])

    def loop(self):
        time.sleep(30)
        while True:
            try: self.tick()
            except Exception as e: print("BrewGuard:", e)
            time.sleep(15)

    def tick(self):
        c = self.cfg.data; net = c.get("network") or {}; now = time.time()
        if rfkill_on(): self.down_since = None; return
        if not net.get("core_host") or not engine_wanted(c) or engine_status(c["engine"]["unit"]) != "active":
            self.down_since = None; return
        sync = time_synced()
        if self.was_synced is False and sync and S.brew is not True and now - self.last > 30:
            self.was_synced = sync
            return self.restart("la hora ya está bien")
        self.was_synced = sync
        if S.brew is True: self.down_since = None; return
        self.down_since = self.down_since or now
        if now - self.down_since < self.DOWN_SECS or now - self.last < self.GAP_SECS: return
        if brew_reachable(net["core_host"], net.get("core_port") or 443, net.get("core_tls", True)):
            self.restart("el core vuelve a estar accesible")

# ----------------------------------------------------------------- demo
DEMO_USERS = {"1000001": ("EA0DM1", "Operador 1"), "1000002": ("EA0DM2", "Operador 2"),
              "1000003": ("EA0DM3", "Operador 3"), "1000004": ("EA0DM4", "Operador 4"),
              "1000005": ("EA0DM5", "Operador 5"), "1000006": ("EA0DM6", "Operador 6")}

def demo_rf():
    import math
    S.link = "demo"; S.brew = True
    while True:
        sr = 600000; n = 512; spec = []
        for k in range(n):
            f = (k - n / 2) * sr / n
            v = -95 + random.uniform(-4, 4) + 75 * math.exp(-(f / 9000) ** 2)
            spec.append(int(v * 10))
        iq = []
        for _ in range(160):
            a = random.randrange(8) * math.pi / 4 + random.gauss(0, 0.09); r = 1 + random.gauss(0, 0.06)
            iq += [int(12000 * r * math.cos(a)), int(12000 * r * math.sin(a))]
        S.rf["tx_visual"] = {"type": "tx_visual", "sample_rate": sr, "center_freq_hz": 438000000.0,
                             "carriers": [[1520, 0.0]], "constellation_carrier": [1520, 0.0],
                             "rms_dbfs": -12.0 + random.uniform(-.3, .3), "peak_dbfs": -9.3 + random.uniform(-.3, .3),
                             "spectrum_db_tenths": spec, "constellation_iq": iq, "_t": time.time()}
        S.live({"kind": "rf", **S.rf["tx_visual"]})
        if int(time.time() * 4) % 4 == 0:
            S.rf["tx_quality"] = {"type": "tx_quality", "papr_db": 2.8 + random.uniform(-.2, .2), "evm_pct": 10.7 + random.uniform(-1, 1.5),
                                  "evm_carrier": [1520, 0.0], "dc_offset_i": 0.012, "dc_offset_q": -0.008,
                                  "iq_amplitude_imbalance_db": 0.15, "iq_phase_imbalance_deg": 0.8,
                                  "carrier_leakage_db": -21 + random.uniform(-1.5, 1.5), "occupied_bandwidth_hz": 23400 + random.uniform(-500, 500), "_t": time.time()}
            S.rf["sdr_health"] = {"type": "sdr_health", "temperature_c": None, "tx_gains": [["DAC", 9.0], ["MIXER", 30.0]],
                                  "rx_gains": [["LNA", 42.0], ["PGA", 16.0]], "_t": time.time()}
            S.live({"kind": "rf", **S.rf["tx_quality"]}); S.live({"kind": "rf", **S.rf["sdr_health"]})
        time.sleep(0.25)

def demo_loop(cfg):
    for issi, (cs, n) in DEMO_USERS.items(): S.users[issi] = {"callsign": cs, "name": n}
    for issi in list(DEMO_USERS)[:4]: S.register(issi, -60 - random.randint(0, 40))
    tgs = cfg.data["talkgroups"]
    while True:
        time.sleep(random.uniform(3, 8))
        r = random.random()
        if r < 0.55:
            issi = random.choice(list(DEMO_USERS))
            S.call_start(issi, random.choice(tgs), source=random.choice(["rf", "rf", "red"]))
            time.sleep(random.uniform(2, 9)); S.call_end()
        elif r < 0.75:
            S.register(random.choice(list(DEMO_USERS)), -55 - random.randint(0, 50))
        elif r < 0.85:
            S.sds(random.choice(list(DEMO_USERS)), "214", random.choice(
                ["Buenas desde Mi ciudad", "Probando EA Station", "73!", "¿Me copias?"]))
        elif r < 0.9:
            S.deregister(random.choice(list(DEMO_USERS)))

# --------------------------------------------------------------- Nextion
NX = None
ESP32_FW = "/var/lib/eastation/esp32/firmware.bin"

def esp32_fw_info():
    try:
        st = os.stat(ESP32_FW); h = hashlib.md5()
        with open(ESP32_FW, "rb") as f:
            for b in iter(lambda: f.read(1 << 16), b""): h.update(b)
        return {"size": st.st_size, "md5": h.hexdigest(), "date": time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))}
    except OSError: return None

class Nextion:
    """Pantalla Nextion por puerto serie (texto + 0xFF 0xFF 0xFF).
    Estados: reposo -> voz -> post-voz (N s) -> reposo · SDS (N s) · emergencia (prioridad, N s)."""
    def __init__(self, cfg):
        self.cfg = cfg; self.q = collections.deque(maxlen=200); self.fd = None; self.ev = threading.Event()
        self.status = "apagada"; self.page = None
        self.state = "idle"; self.until = 0; self.last_idle = 0; self.last_tick = 0
        self.call = {}; self.calls = 0; self.emerg = {}
        self.hist = collections.deque(maxlen=10)       # historial de voz (más reciente primero)
        self.clients = []; self.clock = threading.Lock(); self.srv = None; self.srv_port = None
        self.rx = collections.deque(maxlen=50)        # lo último que han dicho las pantallas (EAS:…)
        threading.Thread(target=self.loop, daemon=True).start()

    # ---------------------------------------------------------- pantallas ESP32 por Wi-Fi (TCP)
    # Protocolo: el mismo que la Nextion (texto + FF FF FF). La pantalla se conecta a la estación,
    # puerto tcp_port; al conectar se le manda la pantalla entera. Ver nextion/esp32/PROTOCOLO.md
    def _wifi_on(self): return self.c["enabled"] and self.c.get("transport") in ("wifi", "both")
    def _serial_on(self): return self.c["enabled"] and self.c.get("transport", "serial") in ("serial", "both")

    def _server(self):
        import socket
        port = int(self.c.get("tcp_port") or 7710)
        if not self._wifi_on():
            if self.srv:
                try: self.srv.close()
                except Exception: pass
                self.srv = None; self.srv_port = None
                with self.clock:
                    for cl in self.clients:
                        try: cl[0].close()
                        except Exception: pass
                    self.clients = []
            return
        if self.srv and self.srv_port == port: return
        if self.srv:
            try: self.srv.close()
            except Exception: pass
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("0.0.0.0", port)); srv.listen(4)
        self.srv, self.srv_port = srv, port
        threading.Thread(target=self._accept, args=(srv,), daemon=True).start()

    def _accept(self, srv):
        import socket
        while self.srv is srv:
            try: conn, addr = srv.accept()
            except OSError: return
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(5)
            with self.clock:
                self.clients.append((conn, addr[0]))
                while len(self.clients) > 4: self._drop(self.clients[0][0])
            S.emit("config", text=f"Pantalla Wi-Fi conectada desde {addr[0]}")
            self.page = None; self.last_idle = 0; self.redraw = True; self.ev.set()   # pantalla entera para la nueva
            threading.Thread(target=self._reader, args=(conn, addr[0]), daemon=True).start()

    def _reader(self, conn, ip):
        buf = b""
        conn.settimeout(None)
        try:
            while True:
                d = conn.recv(512)
                if not d: break
                buf = (buf + d)[-2048:]
                while b"\xff\xff\xff" in buf:
                    line, buf = buf.split(b"\xff\xff\xff", 1)
                    t = line.decode("utf-8", "replace").strip()
                    if t: self.rx.appendleft(f"{time.strftime('%H:%M:%S')} {ip} {t[:120]}")
        except OSError: pass
        self._drop(conn)

    def _drop(self, conn):
        with self.clock:
            if any(c is conn for c, _ in self.clients):
                self.clients = [x for x in self.clients if x[0] is not conn]
        try: conn.close()
        except Exception: pass

    def _write(self, data, serial=None, wifi=None):
        serial = self._serial_on() if serial is None else serial
        wifi = self._wifi_on() if wifi is None else wifi
        if serial:
            if self.fd is None: self.fd = self.open()
            os.write(self.fd, data)
        if wifi:
            with self.clock: cl = list(self.clients)
            for conn, _ in cl:
                try: conn.sendall(data)
                except OSError: self._drop(conn)

    def esp32(self, cmd, obj, serial=None, wifi=None):
        """Orden propia para la pantalla ESP32: eas.<cmd>=<json> + FF FF FF (una Nextion la ignora)."""
        line = f"eas.{cmd}=" + json.dumps(obj, ensure_ascii=True, separators=(",", ":"))
        self._write(line.encode() + b"\xff\xff\xff", serial, wifi)
        return line

    def wifi_status(self):
        with self.clock: ips = [ip for _, ip in self.clients]
        return {"enabled": self._wifi_on(), "port": self.srv_port, "clients": ips, "rx": list(self.rx)[:10]}

    @property
    def c(self): return deep_merge(NEXTION_EA8DLF, self.cfg.data.get("nextion", {}))

    def push(self, ev):
        if self.c["enabled"]: self.q.append(ev); self.ev.set()

    def open(self):
        import termios
        speeds = {9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
                  57600: termios.B57600, 115200: termios.B115200}
        fd = os.open(self.c["port"], os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        a = termios.tcgetattr(fd); sp = speeds.get(int(self.c["baud"]), termios.B9600)
        a[0] = 0; a[1] = 0; a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL; a[3] = 0; a[4] = a[5] = sp
        termios.tcsetattr(fd, termios.TCSANOW, a)
        return fd

    def close(self):
        if self.fd is not None:
            try: os.close(self.fd)
            except Exception: pass
        self.fd = None; self.page = None

    def reload(self):
        self.close(); self.last_idle = 0; self.state = "idle"; self.ev.set()
        try: self._server()
        except OSError as e: self.status = "error Wi-Fi: " + str(e)

    def send(self, cmds, extra=None):
        vals = {k: str(v).replace('"', "'") for k, v in self.vars().items()}
        vals.update({k: str(v).replace('"', "'") for k, v in (extra or {}).items()})
        out = []; enc = self.c.get("encoding") or "latin-1"
        for cmd in cmds:
            # pantallas guardadas con la plantilla antigua: la línea MCC/MNC pasa a ser la de red/modo
            cmd = cmd.replace("MCC:{mcc} MNC:{mnc}", "{net_line}")
            try: line = cmd.format_map(_SafeVars(vals)).strip()
            except (ValueError, IndexError, KeyError): line = cmd.strip()
            if not line: continue
            if line.startswith("page "):
                if line == self.page: continue          # no repetir la página (evita parpadeo)
                self.page = line
            out.append(line)
            self._write(line.encode(enc, "replace") + b"\xff\xff\xff")
            time.sleep(0.008)
        return out

    def volt(self):
        try:
            o = subprocess.run(["vcgencmd", "measure_volts", "core"], capture_output=True, text=True, timeout=2).stdout
            return o.strip().split("=")[1]
        except Exception: return "---V"

    def vars(self):
        c = self.cfg.data; si = sysinfo(); now = time.localtime(); rf = c["rf"]
        prof = next((p for p in c["profiles"] if p["id"] == c["active_profile"]), {})
        dl = rf["dl_freq_hz"] / 1e6; ul = (rf["dl_freq_hz"] + rf["duplex_hz"]) / 1e6
        v = {"station_callsign": c["station"]["callsign"], "station_name": c["station"]["name"],
             "location": c["station"]["location"], "mcc": c["network"]["mcc"], "mnc": c["network"]["mnc"],
             "profile": prof.get("name", ""), "ip": (si.get("ip") or [""])[0],
             "temp": f'{si["temp_c"]:.1f}' if si.get("temp_c") is not None else "--", "volt": self.volt(),
             "time": time.strftime("%H:%M", now), "time_s": time.strftime("%H:%M:%S", now),
             "date": time.strftime("%d/%m/%Y", now), "freq_dl": f"{dl:.4f}", "freq_ul": f"{ul:.4f}",
             "freq_line": f"DL {dl:.4f}  UL {ul:.4f} MHz",
             "online": sum(1 for t in S.terminals.values() if t.get("online")), "calls_today": S.calls_today,
             "elapsed": int(time.time() - self.call["since"]) if self.call.get("since") else 0}
        # modos MMDVM: qué modos hay, sus frecuencias y la línea de red
        mode = radio_mode(c); insts = mm_instances(c, mode) if mode != "tetra" else []
        mml = "+".join(MODE_LABEL[k] for k, on in mm_modes(c).items() if on) if insts else ""
        tet = f'MCC:{c["network"]["mcc"]} MNC:{c["network"]["mnc"]}'
        v["mode"] = {"tetra": "TETRA", "dmr": mml or "MMDVM", "both": "TETRA+" + (mml or "MMDVM")}.get(mode, mode)
        v["net_line"] = tet if mode == "tetra" else (f"{mml} · CC{c['dmr'].get('colour_code', 1)}" if mode == "dmr" else f"{tet} + {mml}")
        if mode == "dmr" and insts:
            if len(insts) == 1:
                i = insts[0]; v["freq_line"] = f"TX {i['tx']/1e6:.4f}  RX {i['rx']/1e6:.4f} MHz"
                v["freq_dl"], v["freq_ul"] = f"{i['tx']/1e6:.4f}", f"{i['rx']/1e6:.4f}"
            else:
                v["freq_line"] = "  ".join(f"{i['label']} {i['tx']/1e6:.4f}" for i in insts)
        h = list(self.hist)
        for i in range(1, 6): v[f"log{i}"] = h[i - 1] if len(h) >= i else ""
        v["hist1"], v["hist2"] = v["log1"], v["log2"]
        return v

    def ev_vars(self, ev):
        issi = str(ev.get("issi", "")); u = S.info(issi) if issi else {}; cs = ev.get("callsign", "")
        src = "RED" if ev.get("source") == "red" else "RF"
        txt = str(ev.get("text", "")); n = int(self.c.get("sds_line_chars") or 30); lines = []
        for w in txt.split():
            if lines and len(lines[-1]) + 1 + len(w) <= n: lines[-1] += " " + w
            else: lines.append(w[:n])
        d = {"callsign": cs, "name": u.get("name", ""), "issi": issi, "gssi": ev.get("gssi", ""),
             "ts": ev.get("ts", ""), "dur": ev.get("dur", ""), "source": src, "text": txt[:160],
             "dst": ev.get("dst", ""), "pais": u.get("country") or pais_de(cs),
             "region": u.get("region") or u.get("city") or zona_de(cs), "city": u.get("city", ""),
             "tipo": f"Grupo · {src}", "mode": "TETRA"}
        cc = (u.get("cc") or PAIS_ES.get(pais_de(cs).lower()) or "").lower()
        d["cc"] = cc; d["flag_pic"] = NX_FLAGS.index(cc) + 1 if cc in NX_FLAGS else 0
        m = ev.get("mode")
        if m in MODE_LABEL:                       # pase de DMR, YSF o NXDN
            c = self.cfg.data; lab = MODE_LABEL[m]
            d["mode"] = lab
            d["tipo"] = (f"DMR TS{ev.get('ts')} · {src}" if m == "dmr" and ev.get("ts") else f"{lab} · {src}")
            d["net_line"] = f"{lab} · CC{c['dmr'].get('colour_code', 1)}" if m == "dmr" else lab
            i = next((x for x in mm_instances(c) if x["modes"].get(m)), None)
            if i:
                d["freq_line"] = f"{lab} TX {i['tx']/1e6:.4f}  RX {i['rx']/1e6:.4f}"
                d["freq_dl"], d["freq_ul"] = f"{i['tx']/1e6:.4f}", f"{i['rx']/1e6:.4f}"
        for i in range(1, 6): d[f"sds{i}"] = lines[i - 1] if len(lines) >= i else ""
        return d

    def loop(self):
        while True:
            self.ev.wait(timeout=1); self.ev.clear()
            c = self.c
            if not c["enabled"]:
                self.close(); self.status = "apagada"
                try: self._server()
                except OSError: pass
                continue
            try:
                now = time.time()
                while self.q:
                    ev = self.q.popleft(); k = ev["kind"]
                    if k == "emergency":
                        self.emerg = self.ev_vars(ev); self.state = "emergency"
                        self.until = now + int(c["emergency_secs"]); self.send(c["on_emergency"], self.emerg)
                    elif k == "emergency_end" and self.state == "emergency":
                        self.until = 0
                    elif k in ("call_start", "speaker"):
                        if k == "call_start": self.calls += 1
                        self.call = dict(self.ev_vars(ev), since=self.call.get("since") if k == "speaker" and self.call else now)
                        if self.state != "emergency":
                            self.state = "call"; self.send(c["on_call_start"], self.call)
                    elif k == "call_end":
                        self.calls = max(0, self.calls - 1)
                        d = self.ev_vars(ev)
                        pre = "" if d["mode"] == "TETRA" else d["mode"] + " "
                        self.hist.appendleft(f'{time.strftime("%H:%M")} {pre}{d["callsign"]} TG{d["gssi"]} {d["dur"]}s')
                        if not self.calls:
                            if self.state == "call":
                                self.send(c["on_call_end"], dict(self.call, dur=d["dur"]))
                                self.state = "post"; self.until = now + int(c["post_call_secs"])
                            self.call = {}
                    elif k == "sds" and self.state in ("idle", "post", "sds"):
                        self.state = "sds"; self.until = now + int(c["sds_secs"]); self.send(c["on_sds"], self.ev_vars(ev))
                    elif k == "register" and self.state == "idle":
                        self.send(c["on_register"], self.ev_vars(ev))
                if self.state in ("post", "sds", "emergency") and now >= self.until:
                    self.state = "call" if self.calls else "idle"; self.last_idle = 0
                    if self.state == "call": self.send(c["on_call_start"], self.call)
                if self.state == "call" and now - self.last_tick >= 1:
                    self.send(c["on_call_tick"], self.call); self.last_tick = now
                if getattr(self, "redraw", False):       # pantalla Wi-Fi recién conectada
                    self.redraw = False
                    if self.state == "call": self.send(c["on_call_start"], self.call)
                    elif self.state == "emergency": self.send(c["on_emergency"], self.emerg)
                if self.state == "idle" and now - self.last_idle >= int(c["refresh_secs"] or 5):
                    self.send(c["on_idle"]); self.last_idle = now
                self._server()
                st = []
                if self._serial_on(): st.append("cable " + c["port"])
                if self._wifi_on():
                    with self.clock: n = len(self.clients)
                    st.append(f"Wi-Fi :{self.srv_port} ({n} pantalla{'s' if n != 1 else ''})")
                self.status = "conectada · " + " + ".join(st) if st else "sin conexión elegida"
            except Exception as e:
                self.status = "error: " + str(e); self.close(); time.sleep(5)

class _SafeVars(dict):
    def __missing__(self, k): return "{" + k + "}"

# ------------------------------------------------------------------ HTTP
class Handler(BaseHTTPRequestHandler):
    server_version = "EAStation/" + VERSION
    cfg = None; web = None; demo = False; parser_path = None

    def log_message(self, *a): pass

    def _send(self, code, body, ctype="application/json"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "json" in ctype or "text" in ctype else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers(); self.wfile.write(body)

    def _auth(self):
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                u, p = base64.b64decode(h[6:]).decode().split(":", 1)
                w = self.cfg.data["web"]
                if u == w["admin_user"] and hashlib.sha256(p.encode()).hexdigest() == w["admin_pass_sha256"]:
                    return True
            except Exception: pass
        self._send(401, {"error": "auth"}); return False

    def _body(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        if n > 8 << 20: raise ValueError("demasiado grande")
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def do_GET(self):
        u = urlparse(self.path); p = u.path
        if p == "/api/state":
            snap = S.snapshot()
            snap["engine"] = "demo" if self.demo else engine_status(self.cfg.data["engine"]["unit"])
            snap["system"] = sysinfo(); snap["config"] = self.cfg.public(); snap["demo"] = self.demo
            snap["nextion"] = NX.status if NX else "apagada"
            snap["link"] = S.link; snap["brew"] = S.brew
            snap["emergencies"] = S.emerg_list()
            snap["radioid"] = RID.info() if RID else None
            snap["health"] = HL.info() if HL else None
            snap["care"] = CARE.status()
            snap["rfkill"] = DEMO_RFK[0] if self.demo else rfkill_on()
            snap["pa_temp"] = PAT.status() if PAT else None
            snap["pluto"] = ({"installed": True, "busy": False, "msg": "", "log": []} if self.demo else PLUTO_INST.status()) if is_pluto(self.cfg.data) or PLUTO_INST.busy or PLUTO_INST.msg else None
            snap["rx_restarts"] = RXWD.restarts if RXWD else 0
            snap["carriers"] = multinet_carriers(self.cfg.data)
            try: snap["plan"] = channel_plan(self.cfg.data)
            except Exception as e: snap["plan"] = None; print("plan de canales:", e)
            S.set_carriers(len(snap["carriers"]) or 1); snap["timeslots"] = dict(S.timeslots)
            snap["multicore"] = (DEMO_MUX if self.demo else brewmux_status()) if multicore_active(self.cfg.data) else None
            if UPD:
                ui = UPD.info(); snap["update"] = {"available": ui["available"], "engine": ui["engine"]["available"]}
            else: snap["update"] = None
            w = self.cfg.data["web"]
            snap["setup"] = {"done": bool(self.cfg.data["setup"].get("done")),
                             "default_pass": w["admin_pass_sha256"] == hashlib.sha256(b"eastation").hexdigest()}
            snap["rf"] = {k: v for k, v in S.rf.items() if k != "tx_visual"}
            return self._send(200, snap)
        if p == "/api/log":
            n = int(parse_qs(u.query).get("n", ["200"])[0])
            return self._send(200, {"lines": list(S.rawlog)[-n:]})
        if p == "/api/events": return self._sse()
        if p == "/api/esp32":
            st = NX.wifi_status() if NX else {"enabled": False, "clients": [], "rx": []}
            st["firmware"] = esp32_fw_info()
            return self._send(200, st)
        if p == "/esp32/firmware.bin":            # lo descarga la pantalla al actualizarse (sin contraseña)
            try:
                with open(ESP32_FW, "rb") as f: data = f.read()
            except OSError: return self._send(404, {"error": "sin firmware"})
            self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data); return
        if p == "/api/update": return self._send(200, UPD.info())
        if p == "/api/dmr":
            st = dmr_status(self.cfg.data) if not self.demo else {
                "mode": radio_mode(self.cfg.data), "installed": {}, "units": {}, "hub": None,
                "simultaneous": {"ok": True, "model": "Raspberry Pi 4 (demo)"}, "max_channels": 4, "install": None, "slots": {}}
            st["errors"] = dmr_errors(self.cfg.data)
            return self._send(200, st)
        if p == "/api/rf/channels":
            return self._send(200, rf_channels(self.cfg.data, self.demo))
        if p == "/api/dmr/nxdn-reflectors":
            return self._send(200, {"reflectors": nxdn_reflectors(self.demo)})
        if p == "/api/dmr/servers":
            return self._send(200, {"servers": dmr_servers(self.demo)})
        if p == "/api/dmr/ysf-reflectors":
            return self._send(200, {"reflectors": ysf_reflectors(self.demo)})
        if p == "/api/dmr/bm-static":
            if self.demo: return self._send(200, {"ok": True, "device": "2140001", "statics": [{"slot": 1, "tg": 214}, {"slot": 2, "tg": 2141}]})
            try: return self._send(200, {"ok": True, "device": bm_device_id(self.cfg.data), "statics": bm_statics(self.cfg.data)})
            except Exception as e: return self._send(200, {"ok": False, "error": str(e)[:200]})
        if p == "/api/dmr/masters":
            return self._send(200, {"masters": bm_masters(self.demo)})
        if p == "/api/dmr/log":
            k = parse_qs(u.query).get("unit", ["host"])[0]
            unit2 = DMR_UNITS.get(k) or ("mosquitto.service" if k == "mqtt" else None)
            mt = re.fullmatch(r"(iq|host)-((?:main|dmr|ysf|nxdn)\d*)", k)      # dmr2, ysf2…: canales añadidos
            if mt: unit2 = (iq_unit if mt.group(1) == "iq" else host_unit)(mt.group(2))
            mg = re.fullmatch(r"gw-((?:dmr|ysf|nxdn)\d+)", k)                   # pasarela de un canal añadido
            if mg:
                ii = next((i for i in mm_instances(self.cfg.data) if i["name"] == mg.group(1) and i.get("extra")), None)
                unit2 = gw_unit(ii) if ii else None
            if not unit2: return self._send(400, {"error": "unidad"})
            ok, out = _run(["journalctl", "-u", unit2, "-n", "80", "--no-pager", "-o", "short-iso"], timeout=15)
            return self._send(200, {"lines": out.splitlines()[-80:]})
        if p == "/api/wifi":
            if not self._auth(): return
            if self.demo:
                return self._send(200, {"available": True, "radio": "enabled", "iface": "wlan0", "busy": "", "msg": "",
                    "devices": [{"device": "wlan0", "type": "wifi", "state": "connected", "connection": "Casa", "ip": ["10.0.0.20/24"]},
                                {"device": "eth0", "type": "ethernet", "state": "unavailable", "connection": "", "ip": []}],
                    "saved": [{"name": "Casa", "type": "802-11-wireless", "auto": "yes", "device": "wlan0"},
                              {"name": "Router 4G", "type": "802-11-wireless", "auto": "yes", "device": ""}],
                    "networks": [{"active": True, "ssid": "Casa", "signal": 78, "security": "WPA2", "chan": "6"},
                                 {"active": False, "ssid": "Router 4G", "signal": 64, "security": "WPA2", "chan": "11"},
                                 {"active": False, "ssid": "MOVISTAR_1A2B", "signal": 41, "security": "WPA2 WPA3", "chan": "1"},
                                 {"active": False, "ssid": "Invitados", "signal": 22, "security": "", "chan": "11"}]})
            st = WIFI.status()
            if st.get("available") and st.get("iface"):
                ok, err, nets = WIFI.scan(parse_qs(u.query).get("rescan", ["0"])[0] == "1"); st["networks"] = nets
                if not ok: st["scan_error"] = err
            return self._send(200, st)
        if p == "/api/sdr/find":
            if not self._auth(): return
            if self.demo:
                return self._send(200, {"ok": True, "devices": [{"driver": "sx", "label": "SXceiver (SX1255)", "args": "driver=sx"},
                                                               {"driver": "mucell", "label": "µCell BB (SX1255)", "args": "driver=mucell"},
                                                               {"driver": "lime", "label": "LimeSDR Mini", "serial": "1D3AC..", "args": "driver=lime,serial=1D3AC"}]})
            ok, out = _run(["SoapySDRUtil", "--find"], 30)
            devs, cur = [], None
            for line in out.splitlines():
                line = line.strip()
                if line.startswith("Found device"): cur = {}; devs.append(cur); return
                if cur is not None and "=" in line:
                    k, v = [x.strip() for x in line.split("=", 1)]; cur[k] = v
            res = []
            for d in devs:
                drv = d.get("driver", "?"); args = f"driver={drv}" + (f",serial={d['serial']}" if d.get("serial") else "")
                lab = SDR_LABELS.get(drv) or d.get("label") or d.get("product") or drv
                res.append({"driver": drv, "label": lab, "serial": d.get("serial", ""), "args": args})
            # los drivers del SX1255 aparecen aunque no haya placa: la que lleva la Pi según su EEPROM va primero
            mu = is_mucell_hat()
            for x in res:
                if x["driver"] == "mucell" and mu: x["label"] += " · detectada"
            res.sort(key=lambda x: 0 if (x["driver"] == "mucell") == mu and x["driver"] in ("sx", "mucell") else 1)
            return self._send(200, {"ok": ok or bool(res), "devices": res, "error": None if ok else out[-160:]})
        if p == "/api/terminal":
            qs = parse_qs(u.query); issi = qs.get("issi", [""])[0]
            try: hours = max(1, min(720, int(qs.get("hours", ["24"])[0])))
            except ValueError: hours = 24
            if not issi.isdigit(): return self._send(400, {"error": "issi"})
            return self._send(200, TDB.history(issi, hours))
        if p == "/api/stats":
            per = parse_qs(u.query).get("period", ["7d"])[0]
            md = parse_qs(u.query).get("mode", [""])[0]
            return self._send(200, LH.stats(per if per in ("hoy", "7d", "30d", "todo") else "7d", md))
        if p == "/api/lastheard":
            qs = parse_qs(u.query); g = lambda k, d="": qs.get(k, [d])[0]
            try: lim = max(1, min(500, int(g("limit", "100"))))
            except ValueError: lim = 100
            return self._send(200, LH.query(lim, g("unique") in ("1", "true"), g("tg").strip(),
                                            g("q").strip()[:40], g("source"), g("mode")))
        if p == "/api/backup":
            if not self._auth(): return
            b = make_backup(self.cfg)
            body = json.dumps(b, ensure_ascii=False, indent=2).encode()
            name = f'eastation-{b["callsign"] or b["hostname"]}-{time.strftime("%Y%m%d-%H%M")}.json'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{re.sub(r"[^A-Za-z0-9._-]", "_", name)}"')
            self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store")
            self.end_headers(); self.wfile.write(body); return
        if p == "/api/engine-config":
            if not self._auth(): return
            txt = build_engine_toml(self.cfg)
            txt = re.sub(r'(?m)^(password\s*=\s*).*$', r'\1"••••"', txt)
            return self._send(200, txt.encode(), "text/plain")
        # estáticos
        rel = "index.html" if p in ("/", "") else p.lstrip("/")
        f = os.path.realpath(os.path.join(self.web, rel))
        if not f.startswith(os.path.realpath(self.web)) or not os.path.isfile(f):
            return self._send(404, {"error": "not found"})
        ct = {"html": "text/html", "js": "text/javascript", "css": "text/css", "svg": "image/svg+xml",
              "png": "image/png", "json": "application/json"}.get(f.rsplit(".", 1)[-1], "application/octet-stream")
        with open(f, "rb") as fh: self._send(200, fh.read(), ct)

    def _sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache"); self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        q = collections.deque(maxlen=200)
        with S.lock: S.subs.append(q)
        try:
            last = time.time()
            while True:
                while q:
                    self.wfile.write(("data: " + json.dumps(q.popleft(), ensure_ascii=False) + "\n\n").encode())
                if time.time() - last > 15:
                    self.wfile.write(b": ping\n\n"); last = time.time()
                self.wfile.flush(); time.sleep(0.25)
        except Exception: pass
        finally:
            with S.lock:
                if q in S.subs: S.subs.remove(q)

    def do_POST(self):
        p = urlparse(self.path).path
        if not self._auth(): return
        if p == "/api/esp32/firmware":            # firmware de la pantalla ESP32 (binario tal cual)
            n = int(self.headers.get("Content-Length", 0) or 0)
            if not 1024 < n <= 16 << 20: return self._send(400, {"ok": False, "error": "tamaño no válido"})
            data = self.rfile.read(n)
            if data[:1] != b"\xe9": return self._send(400, {"ok": False, "error": "no parece un firmware de ESP32 (.bin)"})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se guarda", "firmware": {"size": n}})
            os.makedirs(os.path.dirname(ESP32_FW), exist_ok=True)
            with open(ESP32_FW + ".part", "wb") as f: f.write(data)
            os.replace(ESP32_FW + ".part", ESP32_FW)
            return self._send(200, {"ok": True, "firmware": esp32_fw_info()})
        unit = self.cfg.data["engine"]["unit"]
        try: body = self._body()
        except Exception: return self._send(400, {"error": "json"})
        if p == "/api/login": return self._send(200, {"ok": True})
        if p in ("/api/config", "/api/calibration"):
            for k in ("web", "profiles", "active_profile", "engine_dash"): body.pop(k, None)
            if p == "/api/calibration": body = {"rf": body}
            if body.get("network", {}).get("core_pass") == MASK: body["network"].pop("core_pass")
            apply = body.pop("apply", True)
            new = deep_merge(self.cfg.data, body)
            for sec in ("rf", "cell"):     # listas/dicts que se sustituyen enteros
                for k in ("gains", "issi_whitelist", "local_ssi_ranges"):
                    if k in body.get(sec, {}): new[sec][k] = body[sec][k]
            for k in NX_EVENTS:
                if k in body.get("nextion", {}): new["nextion"][k] = [str(x) for x in body["nextion"][k]][:40]
            errs = validate(new)
            if errs: return self._send(400, {"ok": False, "error": "; ".join(errs)})
            self.cfg.data = new
            if "nextion" in body:
                if NX: NX.reload()
                if set(body) == {"nextion"}:
                    if not self.demo: self.cfg.save()
                    return self._send(200, {"ok": True})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se aplica"})
            self.cfg.save(); ok, msg = render_engine_config(self.cfg)
            if ok and apply: ok, msg = apply_engine(self.cfg)
            S.emit("config", text="Configuración aplicada" if ok else msg)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p.startswith("/api/profiles/"):
            act = p.rsplit("/", 1)[-1]
            try:
                if act == "save":
                    prof = self.cfg.upsert_profile(body.get("profile", {}))
                    if body.get("activate"): act, body = "activate", {"id": prof["id"]}
                    else:
                        if not self.demo: self.cfg.save()
                        return self._send(200, {"ok": True, "id": prof["id"]})
                if act == "delete":
                    self.cfg.delete_profile(body.get("id"))
                    if not self.demo: self.cfg.save()
                    return self._send(200, {"ok": True})
                if act == "activate":
                    prof = self.cfg.activate_profile(body.get("id"))
                    S.emit("config", text="Perfil activo: " + prof["name"])
                    if self.demo: return self._send(200, {"ok": True, "msg": "demo"})
                    self.cfg.save(); ok, msg = render_engine_config(self.cfg)
                    if ok: ok, msg = apply_engine(self.cfg)
                    return self._send(200 if ok else 500, {"ok": ok, "msg": msg, "id": prof["id"]})
            except ValueError as e:
                return self._send(400, {"ok": False, "error": str(e)})
            return self._send(404, {"error": "acción"})
        if p in ("/api/esp32/wifi", "/api/esp32/cable", "/api/esp32/ota"):
            if not NX: return self._send(500, {"ok": False, "error": "sin pantalla"})
            nx = self.cfg.data.setdefault("nextion", {}); e = nx.setdefault("esp32", {})
            si = sysinfo(); ip = (si.get("ip") or [""])[0]
            try:
                if p == "/api/esp32/wifi":            # se manda por cable: la pantalla aún no está en la Wi-Fi
                    for k in ("ssid", "host"):
                        if k in body: e[k] = str(body[k]).strip()[:64]
                    if "password" in body and body["password"] != MASK: e["password"] = str(body["password"])[:64]
                    if not e.get("ssid"): return self._send(400, {"ok": False, "error": "falta el nombre de la red Wi-Fi"})
                    host = e.get("host") or ip
                    port = int(nx.get("tcp_port") or 7710)
                    if not self.demo: self.cfg.save()
                    line = NX.esp32("wifi", {"ssid": e["ssid"], "pass": e.get("password", ""), "host": host, "port": port},
                                    serial=True, wifi=False) if not self.demo else "demo"
                    return self._send(200, {"ok": True, "msg": f"Datos enviados por cable: la pantalla se conectará a {host}:{port}. "
                                            "Pon «Conexión» en Wi-Fi para que la estación la atienda."})
                if p == "/api/esp32/cable":
                    if not self.demo: NX.esp32("cable", {}, serial=False, wifi=True)
                    return self._send(200, {"ok": True, "msg": "Orden enviada: la pantalla vuelve al cable"})
                fw = esp32_fw_info()
                if not fw: return self._send(400, {"ok": False, "error": "primero sube el firmware (.bin)"})
                url = f"http://{e.get('host') or ip}:{self.server.server_address[1]}/esp32/firmware.bin"
                if not self.demo: NX.esp32("ota", {"url": url, "size": fw["size"], "md5": fw["md5"]})
                return self._send(200, {"ok": True, "msg": f"Orden de actualización enviada ({fw['size'] // 1024} KB). La pantalla se reiniciará sola."})
            except OSError as ex:
                return self._send(500, {"ok": False, "error": "no se pudo enviar: " + str(ex)})
        if p == "/api/nextion/test":
            if not NX: return self._send(500, {"ok": False, "error": "sin Nextion"})
            try:
                if body.get("event"):
                    ev = {"kind": body["event"], "callsign": "EA0DM1", "issi": "1000001", "gssi": "214",
                          "ts": 2, "source": "rf", "text": "Prueba de EA Station con un texto largo para ver varias lineas", "dst": "214", "dur": 4.2}
                    if "on_" + body["event"] not in NX_EVENTS: return self._send(400, {"error": "evento"})
                    mm = [k for k, on in mm_modes(self.cfg.data).items() if on]
                    if radio_mode(self.cfg.data) == "dmr" and mm and body["event"] in ("call_start", "call_end"):
                        ev.update(mode=mm[0], callsign="EA0DM1", issi="2140001",
                                  gssi={"dmr": "214", "ysf": "EUROPELINK", "nxdn": "21465"}[mm[0]])
                    sent = NX.send(NX.c["on_" + body["event"]], NX.ev_vars(ev))
                    NX.state = "sds"; NX.until = time.time() + 15
                else:
                    sent = NX.send([str(x) for x in body.get("cmds", [])][:20])
                return self._send(200, {"ok": True, "sent": sent})
            except Exception as e:
                NX.close(); return self._send(500, {"ok": False, "error": str(e)})
        if p == "/api/radioid":
            r = dict(self.cfg.data["radioid"])
            if "enabled" in body: r["enabled"] = bool(body["enabled"])
            if body.get("url"):
                u = str(body["url"]).strip()
                if not re.match(r"^https?://", u): return self._send(400, {"ok": False, "error": "URL no válida"})
                r["url"] = u
            if "refresh_hours" in body:
                try: r["refresh_hours"] = max(1, min(720, int(body["refresh_hours"])))
                except Exception: return self._send(400, {"ok": False, "error": "horas no válidas"})
            self.cfg.data["radioid"] = r
            if not self.demo: self.cfg.save()
            with RID.lock: RID.cache = {}
            if body.get("update"):
                if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se descarga"})
                RID.kick.set(); return self._send(200, {"ok": True, "msg": "Actualizando en segundo plano"})
            return self._send(200, {"ok": True})
        if p == "/api/restore":
            try:
                new, files = restore_backup(self.cfg, body.get("backup"), [x for x in body.get("parts", []) if x in BACKUP_PARTS],
                                            body.get("files", []))
            except ValueError as e: return self._send(400, {"ok": False, "error": str(e)})
            except Exception as e: return self._send(400, {"ok": False, "error": "copia dañada: " + str(e)[:120]})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se aplica"})
            for fn, txt in files.items():
                path = os.path.join(self.cfg.etc, fn)
                if os.path.exists(path): shutil.copy2(path, path + ".bak")
                with open(path + ".tmp", "w", encoding="utf-8") as f: f.write(txt)
                os.replace(path + ".tmp", path)
            wmsg = ""
            if "wifi" in (body.get("parts") or []) and isinstance(body["backup"].get("wifi"), list):
                n, errs = wifi_import(body["backup"]["wifi"])
                wmsg = f" {n} red(es) Wi-Fi añadidas." + (" Errores: " + "; ".join(errs) if errs else "")
            if os.path.exists(self.cfg.path): shutil.copy2(self.cfg.path, self.cfg.path + ".antes-de-importar")
            self.cfg.data = new; self.cfg.save()
            if "users.csv" in files: S.users = {}; load_users(os.path.join(self.cfg.etc, "users.csv"))
            if RID:
                with RID.lock: RID.cache = {}
            if NX: NX.reload()
            ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = apply_engine(self.cfg)
            S.emit("config", text="Configuración importada")
            if "patterns.json" in files:        # los patrones se cargan al arrancar el panel
                subprocess.Popen(["systemctl", "--no-block", "restart", "eastation.service"])
            return self._send(200 if ok else 500, {"ok": ok, "msg": ("Importado. " + msg + wmsg) if ok else msg,
                                                   "panel_restart": "patterns.json" in files})
        if p.startswith("/api/care/"):
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se aplica"})
            ok, msg = CARE.run(p.rsplit("/", 1)[-1])
            return self._send(200 if ok else 400, {"ok": ok, "msg": msg, "error": None if ok else msg})
        if p == "/api/health/settings":
            try: w, c = float(body.get("temp_warn")), float(body.get("temp_crit"))
            except Exception: return self._send(400, {"ok": False, "error": "valores no válidos"})
            if not (40 <= w < c <= 90): return self._send(400, {"ok": False, "error": "aviso < crítico, entre 40 y 90 °C"})
            self.cfg.data["health"] = {"temp_warn": w, "temp_crit": c}
            if not self.demo: self.cfg.save()
            return self._send(200, {"ok": True})
        if p == "/api/lastheard/settings":
            try: d = max(1, min(3650, int(body.get("keep_days", 90))))
            except Exception: return self._send(400, {"ok": False, "error": "días no válidos"})
            self.cfg.data["lastheard"] = {"keep_days": d}
            if not self.demo: self.cfg.save()
            with LH.lock: LH.prune()
            return self._send(200, {"ok": True})
        if p == "/api/sds":
            text = str(body.get("text", "")).strip()[:200]; dest = str(body.get("dest", "")).strip()
            if not text or not dest.isdigit() or not (1 <= int(dest) <= 16777215):
                return self._send(400, {"ok": False, "error": "pon destino (número) y texto"})
            group = bool(body.get("group"))
            if self.demo: ok, msg = True, "demo"
            else: ok, msg = ENG.command({"type": "sds", "dest_issi": int(dest), "dest_is_group": group, "message": text}) if ENG else (False, "motor no enlazado")
            if ok:
                with S.lock: S.sds_today += 1
                S.emit("sds", issi="", callsign="Panel", dst=("TG " if group else "") + dest, text=text, source="panel")
            return self._send(200 if ok else 503, {"ok": ok, "msg": "SDS enviado" if ok else msg, "error": None if ok else msg})
        if p == "/api/setup/skip":
            self.cfg.data["setup"]["done"] = True
            if not self.demo: self.cfg.save()
            return self._send(200, {"ok": True})
        if p == "/api/setup":
            d = body; c = self.cfg.data
            pw = str(d.get("password", ""))
            if pw:
                if len(pw) < 6 or pw == "eastation": return self._send(400, {"ok": False, "error": "la contraseña del panel: mínimo 6 caracteres y distinta de la de fábrica"})
            elif c["web"]["admin_pass_sha256"] == hashlib.sha256(b"eastation").hexdigest():
                return self._send(400, {"ok": False, "error": "hay que cambiar la contraseña de fábrica del panel"})
            st = d.get("station") or {}; rf = d.get("rf") or {}; nw = d.get("network") or {}
            try:
                new = json.loads(json.dumps(c))
                new["station"].update({"callsign": str(st.get("callsign", "")).upper().strip()[:12], "name": str(st.get("name", "EA Station"))[:40],
                                       "location": str(st.get("location", ""))[:60], "lat": float(st.get("lat") or 0), "lon": float(st.get("lon") or 0)})
                new["rf"].update({"device": str(rf.get("device", "")).strip()[:200], "dl_freq_hz": int(rf["dl_freq_hz"]),
                                  "duplex_hz": int(rf["duplex_hz"]), "ppm_err": float(rf.get("ppm_err") or 0), "enabled": bool(rf.get("enabled"))})
                if not 380_000_000 <= new["rf"]["dl_freq_hz"] <= 480_000_000: raise ValueError("la frecuencia DL debe estar en la banda de 400 MHz")
                idx = DUPLEX_400.get(abs(new["rf"]["duplex_hz"]))
                if idx is not None: new["cell"]["duplex_spacing"] = idx
                tgs = [int(t) for t in re.split(r"[\s,;]+", str(nw.get("talkgroups", ""))) if t.strip().isdigit()]
                if nw.get("host"):
                    self.cfg.data = new
                    prof = self.cfg.upsert_profile({"id": "mi-core", "name": str(nw.get("name") or "Mi core"), "core_host": nw["host"],
                        "core_port": int(nw.get("port") or 443), "core_tls": bool(nw.get("tls", True)), "mcc": int(nw.get("mcc") or 901),
                        "mnc": int(nw.get("mnc") or 1), "core_user": str(nw.get("user", "")), "core_pass": str(nw.get("pass", "")), "talkgroups": tgs})
                    self.cfg.activate_profile(prof["id"]); new = self.cfg.data
            except (ValueError, KeyError, TypeError) as e:
                self.cfg.data = c; return self._send(400, {"ok": False, "error": "datos no válidos: " + str(e)})
            errs = validate(new)
            if errs: self.cfg.data = c; return self._send(400, {"ok": False, "error": "; ".join(errs)})
            if pw: new["web"]["admin_pass_sha256"] = hashlib.sha256(pw.encode()).hexdigest()
            new["setup"]["done"] = True; self.cfg.data = new
            osmsg = ""
            ospw = str(d.get("os_password", ""))
            if ospw and not self.demo:
                import pwd
                try:
                    user = next(u.pw_name for u in pwd.getpwall() if u.pw_uid == 1000)
                    r = subprocess.run(["chpasswd"], input=f"{user}:{ospw}\n", capture_output=True, text=True, timeout=10)
                    osmsg = f" Contraseña de {user} cambiada." if r.returncode == 0 else " No se pudo cambiar la contraseña del usuario Linux."
                except StopIteration: osmsg = " No hay usuario Linux con uid 1000."
            if self.demo: return self._send(200, {"ok": True, "msg": "demo"})
            self.cfg.save(); ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = systemctl("restart", c["engine"]["unit"])
            S.emit("config", text="Asistente terminado")
            return self._send(200 if ok else 500, {"ok": ok, "msg": ("Configuración guardada. " + msg + osmsg) if ok else msg})
        if p == "/api/multicell":
            mc = {"enabled": bool(body.get("enabled")), "cells": []}
            try:
                for x in body.get("cells", []):
                    mc["cells"].append({"id": int(x["id"]), "enabled": bool(x.get("enabled", True)), "device": str(x.get("device", "")).strip()[:200],
                                        "dl_freq_hz": int(round(float(x["dl_mhz"]) * 1e6)),
                                        "duplex_hz": int(round(float(x.get("duplex_mhz", self.cfg.data["rf"]["duplex_hz"] / 1e6)) * 1e6)),
                                        "colour_code": int(x.get("colour_code") or self.cfg.data["cell"]["colour_code"]),
                                        "location_area": int(x.get("location_area") or 0),
                                        "ppm_err": float(x["ppm_err"]) if str(x.get("ppm_err", "")).strip() else ""})
            except (ValueError, KeyError, TypeError) as e:
                return self._send(400, {"ok": False, "error": "datos de celda no válidos: " + str(e)})
            old = self.cfg.data["multicell"]; self.cfg.data["multicell"] = mc
            errs = validate(self.cfg.data)
            if errs: self.cfg.data["multicell"] = old; return self._send(400, {"ok": False, "error": "; ".join(errs)})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se aplica"})
            self.cfg.save(); ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = apply_engine(self.cfg)
            S.emit("config", text=("Varias celdas: " + ("activado" if mc["enabled"] else "desactivado") + ". " + msg))
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/multicore":
            try:
                old = {str(x.get("profile")): bool(x.get("paused")) for x in (self.cfg.data.get("multicore") or {}).get("cores") or []}
                mc = {"enabled": bool(body.get("enabled")), "mode": "net" if body.get("mode") == "net" else "groups",
                      "cores": [{"profile": str(x.get("profile") or ""), "groups": str(x.get("groups") or "").strip(),
                                 "dl_mhz": str(x.get("dl_mhz") or "").strip(), "paused": old.get(str(x.get("profile") or ""), False)}
                                for x in (body.get("cores") or [])][:6]}
            except (AttributeError, TypeError): return self._send(400, {"ok": False, "error": "datos no válidos"})
            errs = []
            if mc["enabled"]:
                errs = multinet_errors(mc, self.cfg.data) if mc["mode"] == "net" else multicore_errors(mc, self.cfg.data["profiles"])
            if mc["enabled"] and not mc["cores"]: errs.append("añade al menos un core adicional")
            if errs: return self._send(400, {"ok": False, "error": "; ".join(errs)})
            self.cfg.data["multicore"] = mc
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: guardado solo en pantalla"})
            self.cfg.save(); ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = apply_engine(self.cfg)
            act = multinet_cells(self.cfg.data) or multicore_active(self.cfg.data)
            S.emit("config", text="Varios cores: " + (("por red" if mc["mode"] == "net" else "por grupos") if act else "desactivado") + ". " + msg)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/services":
            sec = body.get("section"); sv = self.cfg.data["services"]
            if sec not in sv: return self._send(400, {"ok": False, "error": "servicio"})
            try: sv[sec] = clean_service(sec, sv[sec], body.get("data") or {})
            except ValueError as e: return self._send(400, {"ok": False, "error": str(e)})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se aplica"})
            if sec == "sdscmd":                      # lo gestiona EA Station: no toca el motor
                self.cfg.save(); S.emit("config", text="Órdenes por SDS: " + ("activadas" if sv[sec]["enabled"] else "desactivadas"))
                return self._send(200, {"ok": True, "msg": "Guardado"})
            self.cfg.save(); ok, msg = render_engine_config(self.cfg)
            if ok: ok, msg = apply_engine(self.cfg)
            S.emit("config", text=f"Servicio {sec}: {msg}")
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/dgna":
            issi, gssi = str(body.get("issi", "")), str(body.get("gssi", "")).strip()
            if not issi.isdigit() or not gssi.isdigit() or not (1 <= int(gssi) <= 16777215):
                return self._send(400, {"ok": False, "error": "pon un TG válido"})
            attach = bool(body.get("attach", True))
            cmd = {"type": "dgna", "issi": int(issi), "gssi": int(gssi), "attach": attach}
            mn = str(body.get("mnemonic", "")).strip()[:15]
            if mn: cmd["mnemonic"] = mn
            if self.demo: ok, msg = True, "demo"
            else: ok, msg = ENG.command(cmd) if ENG else (False, "motor no enlazado")
            txt = f"TG {gssi} {'asignado a' if attach else 'quitado de'} {S.who(issi)[0]} por aire (DGNA)"
            if ok: S.emit("config", text=txt)
            return self._send(200 if ok else 503, {"ok": ok, "msg": txt if ok else msg, "error": None if ok else msg})
        if p == "/api/terminals/access":
            issi = str(body.get("issi", "")); act = body.get("action")
            if not issi.isdigit(): return self._send(400, {"ok": False, "error": "issi"})
            if act == "kick":
                if self.demo: return self._send(200, {"ok": True, "msg": "demo"})
                ok, msg = ENG.command({"type": "kick", "issi": int(issi)}) if ENG else (False, "motor no enlazado")
                return self._send(200 if ok else 503, {"ok": ok, "msg": "Terminal expulsado (puede volver a registrarse)" if ok else msg, "error": None if ok else msg})
            cell = self.cfg.data["cell"]; wl = [int(x) for x in cell.get("issi_whitelist", [])]; bl = [int(x) for x in cell.get("issi_blocklist", [])]
            n = int(issi)
            if act == "allow": wl = sorted(set(wl) | {n}); bl = [x for x in bl if x != n]
            elif act == "unallow": wl = [x for x in wl if x != n]
            elif act == "block": bl = sorted(set(bl) | {n}); wl = [x for x in wl if x != n]
            elif act == "unblock": bl = [x for x in bl if x != n]
            else: return self._send(400, {"ok": False, "error": "acción"})
            wl_changed = wl != [int(x) for x in cell.get("issi_whitelist", [])]
            cell["issi_whitelist"] = wl; cell["issi_blocklist"] = bl
            if self.demo: return self._send(200, {"ok": True, "msg": "demo"})
            self.cfg.save(); render_engine_config(self.cfg)
            msg = {"allow": "Añadido a permitidos", "unallow": "Quitado de permitidos",
                   "block": "Bloqueado: se le expulsará cada vez que intente entrar", "unblock": "Desbloqueado"}[act]
            if wl_changed:
                ok2, m2 = (ENG.post("/api/whitelist", {"issi_whitelist": wl}) if ENG and S.link_ok else (False, ""))
                if not ok2:                                      # sin enlace: aplicar reiniciando el motor
                    ok3, m3 = systemctl("restart", self.cfg.data["engine"]["unit"]); msg += " (BTS reiniciada)" if ok3 else " (" + m3 + ")"
            if act == "block" and ENG: ENG.command({"type": "kick", "issi": n})
            S.emit("config", text=f"{S.who(issi)[0]}: {msg}")
            return self._send(200, {"ok": True, "msg": msg})
        if p.startswith("/api/wifi/"):
            act = p.rsplit("/", 1)[-1]
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se cambia la red"})
            if act == "connect":
                ssid = str(body.get("ssid", "")).strip()
                if not ssid or len(ssid) > 32: return self._send(400, {"ok": False, "error": "nombre de red no válido"})
                pw = str(body.get("password", ""))
                if pw and not (8 <= len(pw) <= 63): return self._send(400, {"ok": False, "error": "la clave Wi-Fi debe tener 8–63 caracteres"})
                ok, msg = WIFI.connect(ssid, pw, bool(body.get("hidden")))
            elif act == "forget": ok, msg = WIFI.forget(str(body.get("name", "")))
            elif act == "radio": ok, msg = WIFI.radio_on(str(body.get("country", "ES"))[:2].upper())
            elif act == "radio-off": ok, msg = WIFI.radio_off()
            else: return self._send(404, {"error": "acción"})
            return self._send(200 if ok else 400, {"ok": ok, "msg": msg, "error": None if ok else msg})
        if p == "/api/terminals/forget":
            issi = str(body.get("issi", ""))
            if not issi.isdigit(): return self._send(400, {"ok": False, "error": "issi"})
            TDB.forget(issi); return self._send(200, {"ok": True})
        if p == "/api/lastheard/clear":
            LH.clear(); return self._send(200, {"ok": True})
        if p.startswith("/api/update/"):
            act = p.rsplit("/", 1)[-1]
            if act == "settings":
                u = dict(self.cfg.data["update"])
                if "repo" in body:
                    if not re.match(r"^[\w.-]+/[\w.-]+$", str(body["repo"]).strip()):
                        return self._send(400, {"ok": False, "error": "repositorio: usuario/proyecto"})
                    u["repo"] = str(body["repo"]).strip()
                if "branch" in body:
                    if not re.match(r"^[\w./-]+$", str(body["branch"]).strip()):
                        return self._send(400, {"ok": False, "error": "rama no válida"})
                    u["branch"] = str(body["branch"]).strip()
                if "auto_check" in body: u["auto_check"] = bool(body["auto_check"])
                self.cfg.data["update"] = u
                if not self.demo: self.cfg.save()
                UPD.state.update(remote_sha=None, remote_version=None, commits=[])
                return self._send(200, {"ok": True})
            if act in ("engine-install", "engine-rollback"):
                if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se instala"})
                ok, msg = UPD.install_engine(rollback=act == "engine-rollback")
                return self._send(200, {"ok": ok, "msg": msg, **UPD.info()})
            if act == "check":
                UPD.check_engine()
                ok = UPD.check(); return self._send(200 if ok else 502, {"ok": ok, "msg": UPD.state["status"], **UPD.info()})
            if act in ("install", "rollback"):
                if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se instala"})
                ok, msg = UPD.install(rollback=(act == "rollback"))
                return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
            return self._send(404, {"error": "acción"})
        if p == "/api/dmr/bm-static":
            b = body or {}
            try:
                slot = int(b.get("slot")); tg = int(b.get("tg"))
                if slot not in (0, 1, 2) or not 1 <= tg <= 99999999: raise ValueError("TS o TG no válido")
                if b.get("action") == "del": bm_call(self.cfg.data, "DELETE", f"/talkgroup/{slot}/{tg}", auth=True)
                else: bm_call(self.cfg.data, "POST", "/talkgroup", {"slot": slot, "group": tg}, auth=True)
                S.emit("config", text=f"BrandMeister: TG {tg} {'quitado de' if b.get('action') == 'del' else 'estático en'} TS{slot}")
                time.sleep(1)
                return self._send(200, {"ok": True, "statics": bm_statics(self.cfg.data)})
            except Exception as e:
                return self._send(200, {"ok": False, "msg": str(e)[:200], "error": str(e)[:200]})
        if p == "/api/dmr/config":
            d = self.cfg.data["dmr"]; b = body or {}
            try:
                for k in ("dmr_id", "suffix", "callsign"):
                    if k in b: d[k] = re.sub(r"[^A-Za-z0-9]", "", str(b[k]))[:12].upper() if k == "callsign" else re.sub(r"\D", "", str(b[k]))[:7 if k == "dmr_id" else 2]
                for k in ("tx_mhz", "rx_mhz"):
                    if str(b.get(k, "")).strip(): d[k[:2] + "_freq_hz"] = int(round(float(str(b[k]).replace(",", ".")) * 1e6))
                for k in ("duplex", "slot1", "slot2", "cw_id", "talker_alias", "ta_only_hotspot", "tx_invert", "rx_invert"):
                    if k in b: d[k] = bool(b[k])
                if str(b.get("ta_format", "")) in TA_FORMATS: d["ta_format"] = str(b["ta_format"])
                for k, lo, hi in (("colour_code", 0, 15), ("rx_gain", 0, 100), ("tx_gain", 0, 100), ("rx_level", 0, 100),
                                  ("tx_level", 0, 100), ("rx_offset", -1000, 1000), ("tx_offset", -1000, 1000),
                                  ("control_delay", -1, 2000), ("hub_lead_blocks", 2, 20)):
                    if str(b.get(k, "")).strip() != "":
                        v = int(float(b[k]))
                        if not lo <= v <= hi: raise ValueError(f"{k}: {lo}-{hi}")
                        d[k] = v
                for k in ("level", "tetra_level"):
                    if str(b.get(k, "")).strip() != "":
                        v = float(b[k])
                        if not 0.0 < v <= 1.0: raise ValueError(f"{k}: entre 0 y 1")
                        d[k] = v
                if b.get("layout") in ("single", "multi"): d["layout"] = b["layout"]
                if isinstance(b.get("chan_freqs"), dict):
                    cf = d.setdefault("chan_freqs", {})
                    for k in ("dmr", "ysf", "nxdn"):
                        v = b["chan_freqs"].get(k) or {}
                        for kk in ("tx_mhz", "rx_mhz"):
                            if str(v.get(kk, "")).strip():
                                cf.setdefault(k, {})[kk[:2] + "_freq_hz"] = int(round(float(str(v[kk]).replace(",", ".")) * 1e6))
                if isinstance(b.get("modes"), dict):
                    d["modes"] = {k: bool(b["modes"].get(k)) for k in ("dmr", "ysf", "nxdn")}
                if isinstance(b.get("extra"), list):
                    ex = []
                    old = {i: x for i, x in enumerate(d.get("extra") or [])}
                    for idx, x in enumerate(b["extra"][:MAX_CHANNELS]):
                        if not isinstance(x, dict) or x.get("mode") not in MODE_LABEL: continue
                        mhz = lambda v: int(round(float(str(v).replace(",", ".")) * 1e6))
                        n = x.get("net") or {}; nn = {}
                        if x["mode"] == "dmr":
                            nn = {"name": str(n.get("name") or "")[:20], "host": re.sub(r"[^\w.\-:]", "", str(n.get("host") or ""))[:80],
                                  "port": int(n.get("port") or 62031), "essid": re.sub(r"\D", "", str(n.get("essid") or ""))[:2],
                                  "ts1": _tg_list(n.get("ts1")), "ts2": _tg_list(n.get("ts2"))}
                            pw = str(n.get("password") or "")
                            prev = ((old.get(x.get("from", -1)) or {}).get("net") or {}).get("password", "")
                            nn["password"] = prev if pw in ("", MASK) else pw[:64]
                        elif x["mode"] == "ysf": nn = {"startup": re.sub(r"[^\w \-.#]", "", str(n.get("startup") or ""))[:40].strip()}
                        else: nn = {"static": ",".join(t for t in re.split(r"[ ,;]+", str(n.get("static") or "")) if t.isdigit())[:60]}
                        ex.append({"mode": x["mode"], "tx_freq_hz": mhz(x["tx_mhz"]), "rx_freq_hz": mhz(x["rx_mhz"]), "net": nn})
                    d["extra"] = ex
                y = b.get("ysf")
                if isinstance(y, dict):
                    yy = d.setdefault("ysf", {})
                    if "startup" in y: yy["startup"] = re.sub(r"[^\w \-.#]", "", str(y["startup"]))[:40].strip()
                    if str(y.get("inactivity_min", "")).strip(): yy["inactivity_min"] = max(0, min(600, int(y["inactivity_min"])))
                    for k in ("revert", "wiresx_passthrough"):
                        if k in y: yy[k] = bool(y[k])
                n = b.get("nxdn")
                if isinstance(n, dict):
                    nn = d.setdefault("nxdn", {})
                    if "id" in n: nn["id"] = re.sub(r"\D", "", str(n["id"]))[:5]
                    if str(n.get("ran", "")).strip():
                        v = int(n["ran"])
                        if not 0 <= v <= 63: raise ValueError("RAN: 0-63")
                        nn["ran"] = v
                    if "static" in n: nn["static"] = ",".join(x for x in re.split(r"[ ,;]+", str(n["static"])) if x.isdigit())[:80]
                rmb = b.get("remote_mode")
                if isinstance(rmb, dict):
                    rm = d.setdefault("remote_mode", {})
                    if "enabled" in rmb: rm["enabled"] = bool(rmb["enabled"])
                    if "allow_off" in rmb: rm["allow_off"] = bool(rmb["allow_off"])
                    for k in ("tetra_issis", "dmr_ids", "ysf_calls", "nxdn_ids"):
                        if k in rmb: rm[k] = ", ".join(sorted(_idlist(rmb[k])))[:300]
                    if str(rmb.get("code_base", "")).strip():
                        cb = int(rmb["code_base"])
                        if not 100 <= cb <= 9999996: raise ValueError("número para cambiar de modo: entre 100 y 9999996")
                        bad = REMOTE_RESERVED & {cb, cb + 1, cb + 2, cb + 3}
                        if bad: raise ValueError(f"número para cambiar de modo: el {min(bad)} lo usan las redes (Parrot, info…); elige otro")
                        rm["code_base"] = cb
                nw = b.get("network") or {}
                for k in ("name", "host"):
                    if k in nw: d["network"][k] = str(nw[k]).strip()[:80]
                if str(nw.get("port", "")).strip(): d["network"]["port"] = int(nw["port"])
                if "password" in nw and nw["password"] != MASK: d["network"]["password"] = str(nw["password"])[:80]
                if "bm_api_key" in nw and nw["bm_api_key"] != MASK: d["network"]["bm_api_key"] = re.sub(r"\s", "", str(nw["bm_api_key"]))[:2000]
                if isinstance(b.get("networks2"), list):
                    old = d.get("networks2") or []; new, used = [], set()
                    for k, x in enumerate(b["networks2"][:3]):
                        pre = int(x.get("prefix") or 8)
                        if pre not in NET2_PREFIXES: raise ValueError(f"red adicional: prefijo {pre} no válido (usa 8, 9 o 1)")
                        if x.get("enabled") and pre in used: raise ValueError(f"red adicional: el prefijo {pre} está repetido")
                        if x.get("enabled"): used.add(pre)
                        pw = str(x.get("password") or "")
                        if pw == MASK: pw = (old[k].get("password") if k < len(old) else "") or ""
                        new.append({"enabled": bool(x.get("enabled")), "name": str(x.get("name") or "").strip()[:20],
                                    "host": str(x.get("host") or "").strip()[:80], "port": int(x.get("port") or 62031),
                                    "password": pw[:80], "prefix": pre, "ts1": _tg_list(x.get("ts1")), "ts2": _tg_list(x.get("ts2"))})
                    d["networks2"] = new
            except (ValueError, TypeError) as e:
                return self._send(400, {"ok": False, "error": "dato no válido: " + str(e)})
            self.cfg.save()
            mode = radio_mode(self.cfg.data)
            if self.demo or mode == "tetra": return self._send(200, {"ok": True, "msg": "Guardado"})
            errs = dmr_errors(self.cfg.data)
            if errs: return self._send(200, {"ok": True, "msg": "Guardado, pero falta: " + "; ".join(errs)})
            ok, msg = apply_mode(self.cfg, mode)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/dmr/mode":
            mode = str(body.get("mode") or "")
            if mode not in MODES: return self._send(400, {"ok": False, "error": "modo"})
            if self.demo:
                self.cfg.data.setdefault("radio", {})["mode"] = mode
                return self._send(200, {"ok": True, "msg": "demo: modo cambiado sin tocar la radio"})
            ok, msg = apply_mode(self.cfg, mode)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/dmr/install":
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se instala"})
            ok, msg = DMRINST.start()
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if p == "/api/emergency/ack":
            issi = str(body.get("issi") or "").strip()
            if not issi.isdigit(): return self._send(400, {"error": "ISSI"})
            e = S.emerg.get(issi)
            if e and e["kind"] == "estado" and ENG: ENG.command({"type": "emergency_clear", "issi": int(issi)})
            S.emerg_del(issi, "atendida")
            return self._send(200, {"ok": True})
        if p == "/api/password":
            np = body.get("new", "")
            if len(np) < 6: return self._send(400, {"error": "mínimo 6 caracteres"})
            self.cfg.data["web"]["admin_pass_sha256"] = hashlib.sha256(np.encode()).hexdigest()
            self.cfg.save(); return self._send(200, {"ok": True})
        if p.startswith("/api/service/"):
            act = p.rsplit("/", 1)[-1]
            if act not in ("start", "stop", "restart"): return self._send(400, {"error": "acción"})
            if self.demo: return self._send(200, {"ok": True, "msg": "demo"})
            ok, msg = systemctl(act, unit); S.emit("engine", state=act, text=msg)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/reboot":
            if not self.demo: subprocess.Popen(["systemctl", "reboot"])
            return self._send(200, {"ok": True})
        if p == "/api/pluto/install":
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: no se instala nada"})
            ok, msg = PLUTO_INST.start()
            return self._send(200 if ok else 409, {"ok": ok, "msg": msg})
        if p == "/api/net/toggle":
            key = str(body.get("key") or ""); on = bool(body.get("on")); c = self.cfg.data
            it = next((x for x in channel_plan(c)["items"] if x["key"] == key), None)
            if not it or not it.get("toggle"): return self._send(400, {"ok": False, "error": "esa red no se puede pausar (usa RF KILL)"})
            if it["kind"] == "tetra": c["multicore"]["cores"][it["core"]]["paused"] = not on
            else: c["dmr"]["extra"][it["extra_idx"]]["paused"] = not on
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: " + ("conectada" if on else "pausada")})
            self.cfg.save()
            if it["kind"] == "tetra":
                ok, msg = render_engine_config(self.cfg)
                if ok: ok, msg = apply_engine(self.cfg)
            else: ok, msg = apply_mode(self.cfg)
            S.emit("config", text=f"{it['name']}: " + ("conectada" if on else "pausada"))
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/diag":
            if self.demo:
                return self._send(200, {"ok": True, "checks": [
                    {"name": "Conexión local", "ok": True, "detail": "cable eth0 · 192.168.1.50/24 · router 192.168.1.1"},
                    {"name": "Hora sincronizada", "ok": True, "detail": time.strftime("%d/%m/%Y %H:%M:%S")},
                    {"name": "Salida a Internet", "ok": True, "detail": "18 ms"}, {"name": "DNS", "ok": True, "detail": "github.com resuelto en 9 ms"},
                    {"name": "Core conectado", "ok": True, "detail": "core.example.net:443 TLS · 203.0.113.10 · 41 ms · servidor Brew responde"},
                    {"name": "Club EA", "ok": False, "detail": "club.example.org:443: no conecta (timed out)"},
                    {"name": "Motor TETRA", "ok": True, "detail": "active"}, {"name": "Enlace Brew del motor", "ok": True, "detail": "conectado"}]})
            try: return self._send(200, {"ok": True, "checks": net_diagnose(self.cfg.data)})
            except Exception as e: return self._send(500, {"ok": False, "error": str(e)[:200]})
        if p == "/api/patemp":
            pt = dict(self.cfg.data.get("pa_temp") or {})
            try:
                pt["enabled"] = bool(body.get("enabled")); pt["auto_resume"] = bool(body.get("auto_resume", True))
                pt["gpio"] = int(body.get("gpio", pt.get("gpio", 4)))
                for k in ("warn_c", "cut_c", "resume_c"): pt[k] = float(body.get(k, pt.get(k)))
            except (TypeError, ValueError): return self._send(400, {"ok": False, "error": "valores no válidos"})
            if not 2 <= pt["gpio"] <= 27: return self._send(400, {"ok": False, "error": "GPIO entre 2 y 27"})
            if not (20 <= pt["resume_c"] < pt["warn_c"] <= pt["cut_c"] <= 110):
                return self._send(400, {"ok": False, "error": "tiene que ser: vuelta < aviso ≤ corte (entre 20 y 110 °C)"})
            self.cfg.data["pa_temp"] = pt
            if self.demo: return self._send(200, {"ok": True, "msg": "demo: guardado solo en pantalla"})
            self.cfg.save()
            changed = w1_overlay_set(pt["gpio"] if pt["enabled"] else None)
            msg = "Guardado." + (" Reinicia la Pi para activar la sonda (cambiado config.txt)." if changed else "")
            S.emit("config", text="Sonda de temperatura: " + ("activada" if pt["enabled"] else "desactivada") + f" (GPIO {pt['gpio']})")
            return self._send(200, {"ok": True, "msg": msg, "reboot": changed})
        if p == "/api/rfkill":
            on = bool(body.get("on"))
            if self.demo:
                DEMO_RFK[0] = on; return self._send(200, {"ok": True, "msg": "demo: RF KILL " + ("puesto" if on else "quitado")})
            ok, msg = rfkill_set(self.cfg, on)
            return self._send(200 if ok else 500, {"ok": ok, "msg": msg})
        if p == "/api/poweroff":
            S.emit("engine", state="apagar", text="Apagando la Raspberry")
            if not self.demo: subprocess.Popen(["systemctl", "poweroff"])
            return self._send(200, {"ok": True, "msg": "Apagando… para volver a encenderla hay que quitar y poner la alimentación"})
        self._send(404, {"error": "not found"})

def load_users(path):
    try:
        with open(path) as f:
            for line in f:
                parts = [x.strip() for x in line.split(",")]
                if len(parts) >= 2 and parts[0].isdigit():
                    S.users[parts[0]] = {"callsign": parts[1], "name": parts[2] if len(parts) > 2 else "",
                                         "region": parts[3] if len(parts) > 3 else ""}
    except FileNotFoundError: pass

def engine_version_env(unit):
    """Pasa la versión de EA Station al motor (la muestra el core Brew). Se aplica la
    próxima vez que arranque el motor; no lo reinicia."""
    d = f"/etc/systemd/system/{unit}.d"; f = os.path.join(d, "eastation-version.conf")
    txt = f"# EA Station: versión que el motor anuncia al core Brew\n[Service]\nEnvironment=EASTATION_VERSION={VERSION}\n"
    try:
        with open(f) as fh:
            if fh.read() == txt: return
    except Exception: pass
    try:
        os.makedirs(d, exist_ok=True)
        with open(f, "w") as fh: fh.write(txt)
        subprocess.run(["systemctl", "daemon-reload"], capture_output=True, timeout=30)
    except Exception as e: print("versión del motor:", e)

# ------------------------------------------------------------ Multi-core Brew (repartidor)
# El motor TETRA solo sabe hablar con un core Brew. Para estar en varios cores a la vez, el motor
# se conecta a este repartidor (127.0.0.1:MUX_PORT) y el repartidor se conecta a cada core.
# Cada grupo (GSSI) va a un core: los de la lista de un core adicional van a ese core; todo lo
# demás (llamadas individuales, SDS a ISSI, grupos sin core) va al core principal.
# Altas y bajas de los walkies van a todos los cores; las afiliaciones, a cada core sus grupos.
MUX_PORT = 9101
MUX_CFG = ETC + "/brewmux.json"
MUX_STATUS = "/run/eastation/brewmux.json"
MUX_UNIT = "eastation-brewmux.service"
MUX_UNIT_PATH = "/etc/systemd/system/" + MUX_UNIT

B_SUB, B_CALL, B_FRAME, B_ERR, B_SRV = 0xF0, 0xF1, 0xF2, 0xF3, 0xF4
B_DEREG, B_REG, B_REREG, B_AFF, B_DEAFF = 0, 1, 2, 8, 9
B_GROUP_TX, B_GROUP_IDLE, B_SETUP_REJECT, B_RELEASE, B_SHORT = 2, 3, 6, 10, 11

def parse_groups(txt):
    """«214, 2140-2149 91» -> [(214,214), (2140,2149), (91,91)]"""
    out = []
    for tok in re.split(r"[\s,;]+", str(txt or "").strip()):
        if not tok: continue
        m = re.fullmatch(r"(\d{1,8})(?:-(\d{1,8}))?", tok)
        if not m: raise ValueError(f"grupo no válido: {tok}")
        a = int(m.group(1)); b = int(m.group(2) or a)
        if a > b: a, b = b, a
        out.append((a, b))
    return out

def _ws_frame(op, data, mask):
    n = len(data); h = bytes([0x80 | op]); mb = 0x80 if mask else 0
    h += bytes([mb | n]) if n < 126 else (bytes([mb | 126]) + struct.pack(">H", n) if n < 65536 else bytes([mb | 127]) + struct.pack(">Q", n))
    if not mask: return h + data
    k = os.urandom(4)
    return h + k + bytes(b ^ k[i & 3] for i, b in enumerate(data))

class _WsConn:
    """WebSocket mínimo sobre un socket ya abierto (cliente: enmascara; servidor: no)."""
    def __init__(self, sock, client, buf=b""):
        self.s = sock; self.client = client; self.buf = buf; self.lock = threading.Lock(); self.alive = True

    def send(self, data, op=0x2):
        with self.lock: self.s.sendall(_ws_frame(op, data, self.client))

    def _need(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d: raise ConnectionError("conexión cerrada")
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]; return out

    def recv(self):
        msg = b""
        while True:
            b0, b1 = self._need(2); op = b0 & 0x0F; n = b1 & 0x7F
            if n == 126: n = struct.unpack(">H", self._need(2))[0]
            elif n == 127: n = struct.unpack(">Q", self._need(8))[0]
            k = self._need(4) if b1 & 0x80 else None
            p = self._need(n)
            if k: p = bytes(x ^ k[i & 3] for i, x in enumerate(p))
            if op == 0x8: raise ConnectionError("cerrado por el otro lado")
            if op == 0x9: self.send(p, 0xA); return
            if op == 0xA: continue
            msg += p
            if b0 & 0x80: return msg

    def close(self):
        self.alive = False
        try: self.send(struct.pack(">H", 1000), 0x8)
        except OSError: pass
        try: self.s.close()
        except OSError: pass

def _http_head(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        d = sock.recv(4096)
        if not d: break
        data += d
        if len(data) > 65536: break
    head, _, rest = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    hdr = {}
    for l in lines[1:]:
        k, _, v = l.partition(":"); hdr.setdefault(k.strip().lower(), []).append(v.strip())
    return lines[0], hdr, rest

class MuxCore(threading.Thread):
    """Enlace con un core Brew: se conecta como estación base y se reconecta solo."""
    def __init__(self, mux, c, main):
        super().__init__(daemon=True)
        self.mux = mux; self.main = main; self.name_ = c.get("name") or c["host"]
        self.host, self.port, self.tls = c["host"], int(c.get("port") or 443), bool(c.get("tls", True))
        self.user, self.pw = str(c.get("user") or ""), str(c.get("password") or "")
        self.ranges = [] if main else parse_groups(c.get("groups"))
        self.ws = None; self.up = False; self.since = 0; self.err = ""; self.ext = None; self.ver = None
        self.rx = self.tx = 0

    def has(self, g): return any(a <= g <= b for a, b in self.ranges)

    def _sock(self):
        s = socket.create_connection((self.host, self.port), timeout=10)
        if self.tls: s = ssl.create_default_context().wrap_socket(s, server_hostname=self.host)
        return s

    def _get(self, path, auth=None):
        s = self._sock()
        try:
            req = (f"GET {path} HTTP/1.1\r\nHost: {self.host}\r\nUser-Agent: EAStation-Multi/{VERSION}\r\n"
                   f"X-Brew-Version: 1\r\nX-Brew-Mode: Basestation\r\nConnection: close\r\n")
            if auth: req += f"Authorization: {auth}\r\n"
            s.sendall((req + "\r\n").encode())
            st, hdr, body = _http_head(s)
            n = int((hdr.get("content-length") or ["-1"])[0])
            while (n < 0 and b"\n" not in body) or (n >= 0 and len(body) < n):
                d = s.recv(4096)
                if not d: break
                body += d
            code = int(st.split()[1]) if len(st.split()) > 1 else 0
            return code, hdr, body.decode("utf-8", "replace")
        finally: s.close()

    def _endpoint(self):
        code, hdr, body = self._get("/brew/")
        if code == 401:
            chal = next((c for c in hdr.get("www-authenticate", []) if c.lower().startswith("digest")), None)
            if not chal: raise RuntimeError("401 sin reto Digest")
            p = {m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
                 for m in re.finditer(r'(\w+)=(?:"([^"]*)"|([^,\s]*))', chal.split(" ", 1)[1])}
            md5 = lambda x: hashlib.md5(x.encode()).hexdigest()
            ha1 = md5(f"{self.user}:{p.get('realm', '')}:{self.pw}"); ha2 = md5("GET:/brew/")
            a = f'Digest username="{self.user}", realm="{p.get("realm", "")}", nonce="{p.get("nonce", "")}", uri="/brew/"'
            if "auth" in [q.strip() for q in p.get("qop", "").split(",")]:
                cn = os.urandom(4).hex()
                a += f', qop=auth, nc=00000001, cnonce="{cn}", response="{md5(f"{ha1}:{p.get("nonce", "")}:00000001:{cn}:auth:{ha2}")}"'
            else: a += f', response="{md5(f"{ha1}:{p.get("nonce", "")}:{ha2}")}"'
            a += ", algorithm=MD5" + (f', opaque="{p["opaque"]}"' if "opaque" in p else "")
            code, hdr, body = self._get("/brew/", a)
            if code in (401, 403): raise RuntimeError("usuario o contraseña rechazados" if code == 401 else "ISSI no autorizado (403)")
        if code != 200: raise RuntimeError(f"HTTP {code}")
        ep = body.strip().splitlines()[0].strip() if body.strip() else ""
        if not ep.startswith("/"): raise RuntimeError("respuesta sin ruta de sesión")
        return ep

    def _connect(self):
        ep = self._endpoint()
        s = self._sock(); key = base64.b64encode(os.urandom(16)).decode()
        s.sendall((f"GET {ep} HTTP/1.1\r\nHost: {self.host}:{self.port}\r\nUser-Agent: EAStation-Multi/{VERSION}\r\n"
                   f"Connection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   f"Sec-WebSocket-Protocol: brew\r\n\r\n").encode())
        st, hdr, rest = _http_head(s)
        if " 101" not in st: s.close(); raise RuntimeError("WebSocket: " + st[:60])
        self.ver = (hdr.get("x-brew-version") or [None])[0]
        self.ext = [x.strip() for x in ",".join(hdr.get("x-brew-extensions") or []).split(",") if x.strip()]
        s.settimeout(40)
        return _WsConn(s, True, rest)

    def send(self, data):
        ws = self.ws
        if not (ws and self.up): return False
        try: ws.send(data); self.tx += 1; return True
        except OSError: return False

    def run(self):
        delay = 2
        while True:
            try:
                ws = self._connect(); self.ws = ws; self.up = True; self.since = time.time(); self.err = ""; delay = 2
                print(f"repartidor Brew: conectado a {self.name_} ({self.host}:{self.port})", flush=True)
                self.mux.core_up(self)
                threading.Thread(target=self._ping, args=(ws,), daemon=True).start()
                while True:
                    m = ws.recv(); self.rx += 1; self.mux.from_core(self, m)
            except Exception as e:
                self.err = str(e)[:160]
                if self.up: print(f"repartidor Brew: {self.name_} desconectado: {self.err}", flush=True)
            was = self.up; self.up = False
            if self.ws: self.ws.close()
            self.ws = None
            if was: self.mux.core_down(self)
            time.sleep(delay); delay = min(delay * 2, 30)

    def _ping(self, ws):
        while ws.alive and self.ws is ws:
            time.sleep(10)
            try: ws.send(struct.pack(">I", int(time.time())), 0x9)
            except OSError: return

class BrewMux:
    def __init__(self, cfg):
        self.cores = [MuxCore(self, cfg["main"], True)] + [MuxCore(self, x, False) for x in cfg.get("extra") or []]
        self.main = self.cores[0]; self.lock = threading.Lock()
        self.reg = set(); self.aff = {}; self.calls = {}; self.drop = {}
        self.eng = None; self.eng_since = 0; self.main_down = None

    def core_for(self, g):
        for c in self.cores[1:]:
            if c.has(g): return c
        return self.main

    # ---- estado de los walkies, para repetirlo a un core que se (re)conecta
    def core_up(self, core):
        with self.lock: reg = list(self.reg); aff = {k: set(v) for k, v in self.aff.items()}
        now = time.time(); sec, ns = int(now), int((now % 1) * 1e9)
        for issi in reg:
            core.send(struct.pack("<BBIQI", B_SUB, B_REG, issi, sec, ns))
            gs = [g for g in sorted(aff.get(issi, ())) if self.core_for(g) is core]
            if gs: core.send(struct.pack("<BBIQI", B_SUB, B_AFF, issi, sec, ns) + b"".join(struct.pack("<I", g) for g in gs))
        if core is self.main: self.main_down = None

    def core_down(self, core):
        if core is self.main: self.main_down = time.time()

    def _note(self, cid, core):
        self.calls[cid] = (core, time.time())
        if len(self.calls) > 2000:
            old = time.time() - 900
            self.calls = {k: v for k, v in self.calls.items() if v[1] > old}

    # ---- del motor a los cores
    def from_engine(self, m):
        if len(m) < 2: return
        c, t = m[0], m[1]
        if c == B_SUB and len(m) >= 18:
            issi = struct.unpack_from("<I", m, 2)[0]
            if t in (B_AFF, B_DEAFF):
                gs = [x[0] for x in struct.iter_unpack("<I", m[18:18 + (len(m) - 18) // 4 * 4])]
                with self.lock:
                    s = self.aff.setdefault(issi, set())
                    if t == B_AFF: s.update(gs)
                    else: s.difference_update(gs)
                per = {}
                for g in gs: per.setdefault(self.core_for(g), []).append(g)
                for core, lst in per.items(): core.send(m[:18] + b"".join(struct.pack("<I", g) for g in lst))
                return
            with self.lock:
                if t in (B_REG, B_REREG): self.reg.add(issi)
                elif t == B_DEREG: self.reg.discard(issi); self.aff.pop(issi, None)
            for core in self.cores: core.send(m)
            return
        if c in (B_CALL, B_FRAME) and len(m) >= 18:
            cid = bytes(m[2:18]); known = self.calls.get(cid)
            if known: core = known[0]
            elif c == B_CALL and t in (B_GROUP_TX, B_SHORT) and len(m) >= 26:
                core = self.core_for(struct.unpack_from("<I", m, 22)[0])
            else: core = self.main
            self._note(cid, core); core.send(m)
            return
        if c == B_SRV:                       # información de la BTS, RSSI…: a todos
            for core in self.cores: core.send(m)
            return
        self.main.send(m)

    # ---- de los cores al motor
    def from_core(self, core, m):
        if len(m) >= 18 and m[0] in (B_CALL, B_FRAME):
            cid = bytes(m[2:18])
            if cid in self.drop: return
            if m[0] == B_CALL and m[1] == B_GROUP_TX and len(m) >= 26:
                g = struct.unpack_from("<I", m, 22)[0]
                if self.core_for(g) is not core:      # ese grupo es de otro core: no se mezcla
                    self.drop[cid] = time.time()
                    if len(self.drop) > 500: self.drop = dict(list(self.drop.items())[-200:])
                    return
            if cid not in self.calls: self._note(cid, core)
        eng = self.eng
        if eng:
            try: eng.send(m)
            except OSError: pass

    def engine_gone(self):
        """El motor se ha ido: los walkies dejan de estar en esta BTS para todos los cores."""
        with self.lock: reg = list(self.reg); self.reg.clear(); self.aff.clear()
        now = time.time()
        for issi in reg:
            for core in self.cores: core.send(struct.pack("<BBIQI", B_SUB, B_DEREG, issi, int(now), int((now % 1) * 1e9)))
        self.calls.clear()

    def extensions(self):
        sets = [set(c.ext) for c in self.cores if c.ext is not None]
        return sorted(set.intersection(*sets)) if sets else []

    # ---- servidor para el motor
    def serve_engine(self, sock):
        try:
            sock.settimeout(30)
            st, hdr, rest = _http_head(sock)
            if not st.startswith("GET "): sock.close(); return
            if "websocket" not in ",".join(hdr.get("upgrade") or []).lower():
                body = "/brew/" + uuid.uuid4().hex + "\n"
                sock.sendall((f"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
                              f"Connection: close\r\n\r\n{body}").encode()); sock.close(); return
            if not self.main.up:
                sock.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"); sock.close(); return
            key = (hdr.get("sec-websocket-key") or [""])[0]
            acc = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            h = (f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                 f"Sec-WebSocket-Accept: {acc}\r\n")
            if "brew" in ",".join(hdr.get("sec-websocket-protocol") or []): h += "Sec-WebSocket-Protocol: brew\r\n"
            if self.main.ver: h += f"X-Brew-Version: {self.main.ver}\r\n"
            ex = self.extensions()
            if ex: h += "X-Brew-Extensions: " + ", ".join(ex) + "\r\n"
            sock.sendall((h + "\r\n").encode())
            ws = _WsConn(sock, False, rest); sock.settimeout(45)
            old = self.eng; self.eng = ws; self.eng_since = time.time()
            if old: old.close()
            print("repartidor Brew: motor TETRA conectado", flush=True)
            while ws.alive:
                self.from_engine(ws.recv())
        except Exception as e:
            print("repartidor Brew: motor desconectado:", str(e)[:120], flush=True)
        finally:
            try: sock.close()
            except OSError: pass
            if self.eng is locals().get("ws"):
                self.eng = None; self.engine_gone()

    def status(self):
        return {"time": int(time.time()), "engine": bool(self.eng), "engine_since": int(self.eng_since) if self.eng else 0,
                "radios": len(self.reg),
                "cores": [{"name": c.name_, "host": c.host, "main": c.main, "up": c.up, "since": int(c.since) if c.up else 0,
                           "error": "" if c.up else c.err, "groups": ", ".join(f"{a}" if a == b else f"{a}-{b}" for a, b in c.ranges),
                           "rx": c.rx, "tx": c.tx} for c in self.cores]}

    def run(self, port=MUX_PORT):
        for c in self.cores: c.start()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port)); srv.listen(4)
        threading.Thread(target=self._status_loop, daemon=True).start()
        print(f"repartidor Brew en 127.0.0.1:{port} · {len(self.cores)} cores", flush=True)
        while True:
            s, _ = srv.accept()
            threading.Thread(target=self.serve_engine, args=(s,), daemon=True).start()

    def _status_loop(self):
        while True:
            # sin core principal no hay red: el motor pasa a «solo local» (site trunking) como con un core
            if self.eng and self.main_down and time.time() - self.main_down > 10:
                e = self.eng; self.eng = None; e.close(); self.engine_gone()
            try:
                os.makedirs(os.path.dirname(MUX_STATUS), exist_ok=True)
                tmp = MUX_STATUS + ".tmp"
                with open(tmp, "w") as f: json.dump(self.status(), f)
                os.replace(tmp, MUX_STATUS)
            except OSError: pass
            time.sleep(3)

def brewmux_main(path):
    with open(path) as f: cfg = json.load(f)
    BrewMux(cfg).run(int(cfg.get("port") or MUX_PORT))

# ---- lado del panel: config del repartidor y su servicio
MULTINET_MAX = 2          # redes extra (portadoras) en el mismo SXceiver
MULTINET_SPAN = 400_000   # todas las portadoras dentro de 400 kHz (Fs 600 kHz)

def multinet_cells(c):
    """Modo «por red»: [(perfil, DL en Hz)] de las redes extra, cada una en su portadora."""
    mc = c.get("multicore") or {}
    if not mc.get("enabled") or mc.get("mode") != "net": return []
    if radio_mode(c) == "both" or not c["rf"].get("enabled"): return []
    n = c["network"]; seen = {(int(n["mcc"]), int(n["mnc"]))}; out = []
    for x in mc.get("cores") or []:
        if x.get("paused"): continue
        p = next((q for q in c.get("profiles") or [] if q["id"] == x.get("profile")), None)
        if not p: continue
        k = (int(p["mcc"]), int(p["mnc"]))
        if k in seen: continue
        try: dl = int(round(float(str(x.get("dl_mhz")).replace(",", ".")) * 1e6))
        except (TypeError, ValueError): continue
        seen.add(k); out.append((p, dl))
    return out[:MULTINET_MAX]

def multinet_names(c):
    """Nombre de la red de cada celda (0 = principal) si hay varias redes; si no, []."""
    cells = multinet_cells(c)
    if not cells: return []
    ap = next((p for p in c.get("profiles") or [] if p["id"] == c.get("active_profile")), None)
    return [ap["name"] if ap else "principal"] + [p["name"] for p, _ in cells]

def multinet_carriers(c):
    """[{name, mcc, mnc, carrier, dl}] de cada portadora (solo con varias redes)."""
    cells = multinet_cells(c)
    if not cells: return []
    off = int(c["cell"]["freq_offset"]); car = lambda dl: int(round((dl - off - 400_000_000) / 25_000))
    nm = multinet_names(c); n = c["network"]; dl0 = int(c["rf"]["dl_freq_hz"])
    return [{"name": nm[0], "mcc": int(n["mcc"]), "mnc": int(n["mnc"]), "carrier": car(dl0), "dl": dl0}] + \
           [{"name": nm[i + 1], "mcc": int(p["mcc"]), "mnc": int(p["mnc"]), "carrier": car(dl), "dl": dl} for i, (p, dl) in enumerate(cells)]

def multinet_cell_of(c, carrier_num):
    """(celda, nombre de red) de la portadora de una llamada; (0, "") sin varias redes."""
    cs = multinet_carriers(c)
    for i, x in enumerate(cs):
        if carrier_num is not None and int(carrier_num) == x["carrier"]: return i, x["name"]
    return 0, (cs[0]["name"] if cs else "")

def channel_plan(c):
    """Todas las portadoras de la Pi para el plan de canales y las tarjetas de red: TETRA (una o
    varias redes) y canales MMDVM, con su centro y ventana del SDR. Incluye las pausadas."""
    mode = radio_mode(c); rf = c["rf"]; dx = int(rf["duplex_hz"]); items = []
    if mode in ("tetra", "both") and rf.get("enabled"):
        ap = next((p for p in c.get("profiles") or [] if p["id"] == c.get("active_profile")), None)
        n = c["network"]; dl0 = int(rf["dl_freq_hz"])
        items.append({"key": "tetra:0", "kind": "tetra", "name": ap["name"] if ap else "TETRA", "net": f"{n['mcc']}/{n['mnc']}",
                      "dl": dl0, "ul": dl0 + dx, "paused": False, "toggle": False, "slots": 3, "idx": 0})
        mc = c.get("multicore") or {}
        if mc.get("enabled") and mc.get("mode") == "net" and mode == "tetra":
            for i, x in enumerate(mc.get("cores") or []):
                p = next((q for q in c.get("profiles") or [] if q["id"] == x.get("profile")), None)
                try: dl = int(round(float(str(x.get("dl_mhz")).replace(",", ".")) * 1e6))
                except (TypeError, ValueError): continue
                if not p: continue
                items.append({"key": f"tetra:{i + 1}", "kind": "tetra", "name": p["name"], "net": f"{p['mcc']}/{p['mnc']}",
                              "dl": dl, "ul": dl + dx, "paused": bool(x.get("paused")), "toggle": True, "slots": 3, "core": i})
    d = c.get("dmr") or {}
    if mode != "tetra":
        allx = list(d.get("extra") or []); cnt = {k: 1 for k in MODE_LABEL}; xi = {}
        for j, x in enumerate(allx):
            k = x.get("mode")
            if k in MODE_LABEL: cnt[k] += 1; xi[f"{k}{cnt[k]}"] = j
        for i in mm_instances(c, mode):
            items.append({"key": "mm:" + i["name"], "kind": i["mode"] or "mmdvm", "name": i["label"], "net": (i.get("net") or {}).get("name") or "",
                          "dl": i["tx"], "ul": i["rx"], "paused": False, "toggle": bool(i.get("extra")), "slots": 2 if i["mode"] in (None, "dmr") else 1,
                          "inst": i["name"], "extra_idx": xi.get(i["name"])})
        for j, x in enumerate(allx):
            if x.get("paused") and x.get("mode") in MODE_LABEL:
                nm = next((k for k, v in xi.items() if v == j), x["mode"])
                items.append({"key": "mm:" + nm, "kind": x["mode"], "name": inst_label(nm), "net": (x.get("net") or {}).get("name") or "",
                              "dl": int(x.get("tx_freq_hz") or 0), "ul": int(x.get("rx_freq_hz") or 0), "paused": True, "toggle": True,
                              "slots": 2 if x["mode"] == "dmr" else 1, "inst": nm, "extra_idx": j})
    fs = int(rf.get("sample_rate") or 0) or 600000; center = None
    if uses_hub(c, mode):
        insts = mm_instances(c, mode)
        if insts: crx, center = hub_centers(c, mode, insts); fs = HUB_FS
    elif multinet_cells(c):
        center = multinet_center([x["dl"] for x in items if x["kind"] == "tetra" and not x["paused"]], fs)
    elif items: center = items[0]["dl"]
    return {"center": center, "fs": fs, "dx": dx, "items": items}

def multinet_plan(c, cells):
    """(Fs, centro TX, centro RX) comunes a todas las portadoras."""
    dl0 = int(c["rf"]["dl_freq_hz"]); dx = int(c["rf"]["duplex_hz"])
    dls = [dl0] + [d for _, d in cells]
    fs = int(c["rf"].get("sample_rate") or 0) or 600000
    return fs, multinet_center(dls, fs), multinet_center(dls, fs) + dx

def multinet_center(dls, fs=600000):
    """Centro (LO) del SXceiver para varias portadoras. No vale el punto medio: con dos portadoras
    simétricas, la imagen IQ de cada una cae justo encima de la otra (el desequilibrio IQ del SX
    deja la imagen a unos -20 dBc) y sube el EVM. Se busca el centro más cercano al punto medio que:
    deja la imagen (2·LO - f) de cada portadora a 25 kHz o más de todas, deja el LO (fuga de
    portadora) a 20 kHz o más de todas y las mete todas dentro de ±(Fs/2 - 40 kHz)."""
    mid = (min(dls) + max(dls)) / 2; lim = fs / 2 - 40_000
    best = None
    for k in range(0, 300):
        for cand in ((mid + k * 1000, mid - k * 1000) if k else (mid,)):
            cand = int(round(cand / 1000) * 1000)
            if any(abs(f - cand) > lim or abs(f - cand) < 20_000 for f in dls): continue
            if any(abs((2 * cand - f) - g) < 25_000 for f in dls for g in dls): continue
            best = cand; break
        if best is not None: break
    return best if best is not None else int(round(mid / 1000) * 1000)

def multicore_cores(c):
    """Cores adicionales válidos (perfil existente, distinto del activo y con grupos)."""
    mc = c.get("multicore") or {}
    if mc.get("mode") == "net": return []
    if not mc.get("enabled") or not (c["network"].get("core_host") or "").strip(): return []
    act = (c["network"]["core_host"], int(c["network"].get("core_port") or 443))
    out = []
    for x in mc.get("cores") or []:
        p = next((q for q in c.get("profiles") or [] if q["id"] == x.get("profile")), None)
        if not p or not (p.get("core_host") or "").strip(): continue
        if (p["core_host"], int(p.get("core_port") or 443)) == act: continue
        try:
            if not parse_groups(x.get("groups")): continue
        except ValueError: continue
        out.append((p, str(x.get("groups") or "")))
    return out

def multicore_active(c): return bool(multicore_cores(c))

def multinet_errors(mc, c):
    e = []; n = c["network"]; seen = {(int(n["mcc"]), int(n["mnc"])): "el perfil conectado"}
    dl0 = int(c["rf"]["dl_freq_hz"]); dls = [dl0]
    if radio_mode(c) == "both": e.append("varias redes solo va en modo TETRA (no en TETRA + MMDVM)")
    if not c["rf"].get("enabled"): e.append("activa la radio TETRA (pestaña Radio)")
    if (c.get("multicell") or {}).get("enabled"): e.append("desactiva antes «Varias celdas» (otros SDR)")
    if len(mc.get("cores") or []) > MULTINET_MAX: e.append(f"como mucho {MULTINET_MAX} redes extra en el SXceiver")
    for i, x in enumerate(mc.get("cores") or []):
        p = next((q for q in c["profiles"] if q["id"] == x.get("profile")), None)
        if not p: e.append(f"red {i + 1}: elige un perfil"); return
        k = (int(p["mcc"]), int(p["mnc"]))
        if k in seen: e.append(f"«{p['name']}» tiene el mismo MCC/MNC ({k[0]}/{k[1]}) que {seen[k]}: cada red necesita el suyo"); return
        seen[k] = f"«{p['name']}»"
        try: dl = int(round(float(str(x.get("dl_mhz")).replace(",", ".")) * 1e6))
        except (TypeError, ValueError): e.append(f"red {i + 1}: pon la frecuencia DL en MHz"); return
        if (dl - dl0) % 25000: e.append(f"red {i + 1}: la frecuencia tiene que ir a pasos de 25 kHz de la principal")
        if any(abs(dl - d) < 25000 for d in dls): e.append(f"red {i + 1}: a menos de 25 kHz de otra portadora")
        dls.append(dl)
    if max(dls) - min(dls) > MULTINET_SPAN:
        e.append(f"las portadoras tienen que caber en {MULTINET_SPAN // 1000} kHz (ahora ocupan {(max(dls) - min(dls)) // 1000} kHz)")
    return e

def multicore_errors(mc, profiles):
    e = []; seen = {}
    for i, x in enumerate(mc.get("cores") or []):
        if not any(p["id"] == x.get("profile") for p in profiles): e.append(f"core {i + 1}: elige un perfil"); return
        try: rs = parse_groups(x.get("groups"))
        except ValueError as er: e.append(f"core {i + 1}: {er}"); return
        if not rs: e.append(f"core {i + 1}: pon al menos un grupo")
        for a, b in rs:
            for (a2, b2), j in seen.items():
                if a <= b2 and a2 <= b: e.append(f"los grupos {a}-{b} están en dos cores ({j} y {i + 1})")
            seen[(a, b)] = i + 1
    return e

def ensure_brewmux_unit():
    txt = ("[Unit]\nDescription=EA Station - repartidor Brew (varios cores)\nAfter=network-online.target\n"
           "Wants=network-online.target\n\n[Service]\nExecStart=/usr/bin/python3 /opt/eastation/daemon/eastation.py "
           f"--brewmux {MUX_CFG}\nRestart=always\nRestartSec=3\n\n[Install]\nWantedBy=multi-user.target\n")
    try:
        with open(MUX_UNIT_PATH) as f:
            if f.read() == txt: return
    except OSError: pass
    with open(MUX_UNIT_PATH, "w") as f: f.write(txt)
    _run(["systemctl", "daemon-reload"], 30)

def apply_brewmux(c):
    """Escribe la config del repartidor y lo arranca, o lo para si no hace falta."""
    cores = multicore_cores(c)
    if not cores:
        if os.path.exists(MUX_UNIT_PATH):
            _run(["systemctl", "disable", "--now", MUX_UNIT], 30)
        return
    n = c["network"]
    data = {"port": MUX_PORT,
            "main": {"name": next((p["name"] for p in c.get("profiles") or [] if p.get("core_host") == n["core_host"]), n["core_host"]),
                     "host": n["core_host"], "port": int(n["core_port"]), "tls": bool(n.get("core_tls", True)),
                     "user": str(n.get("core_user") or ""), "password": n.get("core_pass", "")},
            "extra": [{"name": p["name"], "host": p["core_host"], "port": int(p["core_port"]), "tls": bool(p.get("core_tls", True)),
                       "user": str(p.get("core_user") or ""), "password": p.get("core_pass", ""), "groups": g} for p, g in cores]}
    txt = json.dumps(data, indent=1)
    try:
        with open(MUX_CFG) as f: same = f.read() == txt
    except OSError: same = False
    if not same:
        os.makedirs(os.path.dirname(MUX_CFG), exist_ok=True)
        tmp = MUX_CFG + ".tmp"
        with open(tmp, "w") as f: f.write(txt)
        os.chmod(tmp, 0o600); os.replace(tmp, MUX_CFG)
    ensure_brewmux_unit()
    _run(["systemctl", "enable", MUX_UNIT], 30)
    _run(["systemctl", "restart" if not same else "start", MUX_UNIT], 30)

def brewmux_status():
    try:
        with open(MUX_STATUS) as f: st = json.load(f)
        if time.time() - st.get("time", 0) > 20: st["stale"] = True
        return st
    except Exception: return None

# ------------------------------------------------------------ sonda de temperatura (DS18B20)
W1_DIR = "/sys/bus/w1/devices"

def boot_config_path():
    for p in ("/boot/firmware/config.txt", "/boot/config.txt"):
        if os.path.isfile(p): return p
    return "/boot/firmware/config.txt"

def w1_overlay_set(gpio):
    """Deja en config.txt una sola línea dtoverlay=w1-gpio con ese GPIO (o ninguna si gpio es None).
    Devuelve True si ha cambiado algo (hay que reiniciar la Pi)."""
    p = boot_config_path()
    try:
        with open(p) as f: lines = f.read().splitlines()
    except OSError: return False
    keep = [l for l in lines if not re.match(r"\s*dtoverlay\s*=\s*w1-gpio\b", l) and l.strip() != "# EA Station: sonda de temperatura"]
    if gpio is not None: keep += ["# EA Station: sonda de temperatura", f"dtoverlay=w1-gpio,gpiopin={int(gpio)}"]
    if keep == lines: return False
    shutil.copy2(p, p + ".ea-bak")
    with open(p + ".tmp", "w") as f: f.write("\n".join(keep) + "\n")
    os.replace(p + ".tmp", p)
    return True

def w1_overlay_now():
    try:
        with open(boot_config_path()) as f:
            m = re.search(r"^\s*dtoverlay\s*=\s*w1-gpio(?:,gpiopin=(\d+))?", f.read(), re.M)
        return (int(m.group(1)) if m.group(1) else 4) if m else None
    except OSError: return None

def w1_read():
    """(°C, id) de la primera sonda DS18B20 (familia 28-), o (None, None)."""
    try: devs = sorted(d for d in os.listdir(W1_DIR) if d.startswith("28-"))
    except OSError: return None, None
    for d in devs:
        try:
            with open(f"{W1_DIR}/{d}/temperature") as f: v = int(f.read().strip()) / 1000.0
        except (OSError, ValueError):
            try:
                with open(f"{W1_DIR}/{d}/w1_slave") as f: t = f.read()
                if "YES" not in t: continue
                v = int(t.rsplit("t=", 1)[1].strip()) / 1000.0
            except (OSError, ValueError, IndexError): continue
        if v == 85.0 or v < -40 or v > 125: continue      # 85 °C = lectura de arranque no válida
        return round(v, 1), d
    return None, None

class PaTemp(threading.Thread):
    """Lee la sonda cada 5 s, avisa y corta la emisión (RF KILL) si se pasa; la devuelve sola
    al enfriarse si el corte fue por temperatura."""
    def __init__(self, cfg, demo=False):
        super().__init__(daemon=True); self.cfg = cfg; self.demo = demo
        self.c = None; self.dev = None; self.ts = 0; self.hist = collections.deque(maxlen=120)
        self.warned = False; self.state = "off"

    def status(self):
        pt = self.cfg.data.get("pa_temp") or {}
        return {"enabled": bool(pt.get("enabled")), "c": self.c, "dev": self.dev, "ts": int(self.ts), "state": self.state,
                "warn_c": pt.get("warn_c"), "cut_c": pt.get("cut_c"), "resume_c": pt.get("resume_c"),
                "overlay_gpio": None if self.demo else w1_overlay_now(), "hist": list(self.hist)}

    def run(self):
        while True:
            time.sleep(5)
            try: self.tick()
            except Exception as e: print("sonda de temperatura:", e, flush=True)

    last_h = 0
    def tick(self):
        if True:
            pt = self.cfg.data.get("pa_temp") or {}
            if not pt.get("enabled"): self.state = "off"; self.c = None; return
            if self.demo: c, d = round(41 + 3 * math.sin(time.time() / 90), 1), "28-demo"
            else: c, d = w1_read()
            self.c, self.dev, self.ts = c, d, time.time()
            if c is None: self.state = "sin sonda"; return
            if time.time() - self.last_h >= 30: self.hist.append([int(time.time()), c]); self.last_h = time.time()
            warn, cut, res = float(pt.get("warn_c", 55)), float(pt.get("cut_c", 65)), float(pt.get("resume_c", 50))
            if c >= warn and not self.warned:
                self.warned = True; S.emit("alert", level="warn", what="patemp", text=f"Temperatura del amplificador alta: {c:.1f} °C")
            elif c < warn - 3: self.warned = False
            if self.demo: self.state = "ok" if c < warn else "alta"; return
            if c >= cut and not rfkill_on():
                self.state = "cortado"
                print(f"temperatura {c:.1f} °C ≥ {cut} °C: se corta la emisión", flush=True)
                rfkill_set(self.cfg, True, why=f"temperatura {c:.1f} °C")
            elif rfkill_on() and pt.get("auto_resume", True) and c <= res and "temperatura" in rfkill_reason():
                print(f"temperatura {c:.1f} °C ≤ {res} °C: se devuelve la emisión", flush=True)
                rfkill_set(self.cfg, False); self.state = "ok"
            else:
                self.state = "cortado" if (rfkill_on() and "temperatura" in rfkill_reason()) else ("alta" if c >= warn else "ok")

def rfkill_reason():
    try:
        with open(RFKILL_FLAG) as f: return f.read()
    except OSError: return ""

# ------------------------------------------------------------ re-registro de los walkies tras una caída
ENGINE_LU_DROPIN = "/etc/systemd/system/eastation-bs.service.d/eastation-lu.conf"

def ensure_engine_lu_dropin(c):
    """El motor (con el arreglo tools/engine-lu.sh) pide a cada walkie que se vuelva a registrar
    cuando vuelve el enlace con el core tras una caída, si EA_LU_ON_RECOVERY=1."""
    on = bool((c.get("timers") or {}).get("lu_after_outage", True))
    txt = "[Service]\nEnvironment=EA_LU_ON_RECOVERY=" + ("1" if on else "0") + "\n"
    try:
        with open(ENGINE_LU_DROPIN) as f:
            if f.read() == txt: return False
    except OSError: pass
    try:
        os.makedirs(os.path.dirname(ENGINE_LU_DROPIN), exist_ok=True)
        with open(ENGINE_LU_DROPIN, "w") as f: f.write(txt)
        _run(["systemctl", "daemon-reload"], 30); return True
    except OSError as e: print("no se pudo escribir", ENGINE_LU_DROPIN, e); return False

# ------------------------------------------------------------ diagnóstico de red
def net_diagnose(c):
    """Lista de comprobaciones [{name, ok, detail}] de lo que hace falta para llegar a los cores."""
    out = []
    def add(name, ok, detail=""): out.append({"name": name, "ok": ok, "detail": detail})
    # interfaz y dirección
    try:
        r = subprocess.run(["ip", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=5).stdout.split()
        dev = r[r.index("dev") + 1] if "dev" in r else ""; gw = r[r.index("via") + 1] if "via" in r else ""
        a = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", dev], capture_output=True, text=True, timeout=5).stdout if dev else ""
        ip = re.search(r"inet (\S+)", a)
        kind = "cable" if dev.startswith(("eth", "en")) else ("Wi-Fi" if dev.startswith(("wl",)) else (dev or "—"))
        add("Conexión local", bool(dev and ip), f"{kind} {dev} · {ip.group(1) if ip else 'sin IP'} · router {gw or '—'}" if dev else "sin ruta por defecto: no hay red")
    except Exception as e: add("Conexión local", False, str(e)[:80])
    # hora
    try:
        sync = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"], capture_output=True, text=True, timeout=5).stdout.strip() == "yes"
        add("Hora sincronizada", sync, time.strftime("%d/%m/%Y %H:%M:%S") + ("" if sync else " · sin NTP: el TLS puede fallar"))
    except Exception as e: add("Hora sincronizada", False, str(e)[:80])
    # internet
    try:
        t0 = time.time(); socket.create_connection(("1.1.1.1", 443), timeout=5).close()
        add("Salida a Internet", True, f"{(time.time() - t0) * 1000:.0f} ms")
    except OSError as e: add("Salida a Internet", False, str(e)[:80])
    try:
        t0 = time.time(); socket.getaddrinfo("github.com", 443)
        add("DNS", True, f"github.com resuelto en {(time.time() - t0) * 1000:.0f} ms")
    except OSError as e: add("DNS", False, "no resuelve nombres: " + str(e)[:60])
    # la Pluto va por USB en red (RNDIS): tiene que responder su servidor IIO
    if is_pluto(c):
        h = pluto_uri_host(c)
        if not pluto_driver_installed(): add("Pluto · driver", False, "falta el driver SoapyPlutoSDR: Radio → Instalar driver Pluto")
        if h:
            try:
                t0 = time.time(); socket.create_connection((h, 30431), timeout=4).close()
                add("Pluto", True, f"{h} responde (IIO) en {(time.time() - t0) * 1000:.0f} ms")
            except OSError as e: add("Pluto", False, f"{h} no responde ({str(e)[:50]}): ¿cable en el puerto SLAVE y USB 2.0 (negro)?")
    # cores (sin iniciar sesión: solo se comprueba que el servidor Brew responde)
    cores = [("Core conectado", c["network"])]
    for p, _ in multinet_cells(c): cores.append((p["name"], p))
    for p, _ in multicore_cores(c): cores.append((p["name"], p))
    for name, n in cores:
        host = (n.get("core_host") or "").strip()
        if not host: add(name, None, "sin core (solo local)"); continue
        port = int(n.get("core_port") or 443); tls = bool(n.get("core_tls", True))
        try:
            ips = sorted({a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)})
        except OSError as e: add(f"{name} · DNS", False, f"{host}: no resuelve ({str(e)[:50]})"); continue
        try:
            t0 = time.time(); s = socket.create_connection((host, port), timeout=6); ms = (time.time() - t0) * 1000
            if tls: s = ssl.create_default_context().wrap_socket(s, server_hostname=host)
            s.settimeout(6)
            s.sendall(f"GET /brew/ HTTP/1.1\r\nHost: {host}\r\nUser-Agent: EAStation/{VERSION} (diagnostico)\r\nConnection: close\r\n\r\n".encode())
            st = s.recv(200).decode("latin-1").split("\r\n")[0]; s.close()
            code = int(st.split()[1]) if len(st.split()) > 1 and st.split()[1].isdigit() else 0
            ok = code in (200, 401)
            add(name, ok, f"{host}:{port}{' TLS' if tls else ''} · {ips[0]} · {ms:.0f} ms · " +
                ("servidor Brew responde" if ok else (f"responde HTTP {code}: ¿es un servidor Brew?" if code else "respuesta rara")))
        except ssl.SSLError as e: add(name, False, f"{host}:{port}: fallo TLS ({str(e)[:60]}); mira la hora o quita TLS")
        except OSError as e: add(name, False, f"{host}:{port}: no conecta ({str(e)[:60]})" +
                                 (" · es una IP de casa: desde otra red no llega" if re.match(r"(10|192\.168|172\.(1[6-9]|2\d|3[01]))\.", host) else ""))
    # motor y enlace
    est = engine_status(c["engine"]["unit"]) if engine_wanted(c) else "no se usa en este modo"
    add("Motor TETRA", est == "active" if engine_wanted(c) else None, est)
    add("Enlace Brew del motor", bool(S.brew) if S.brew is not None else None, "conectado" if S.brew else "sin enlace")
    if rfkill_on(): add("RF KILL", False, "la emisión está cortada: " + rfkill_reason().strip())
    return out

# ------------------------------------------------------------ Pluto (ADALM-Pluto / Pluto+ / Nano)
# Guía de George YO8TNC (github.com/Yo8tnc/Pluto-Nano-TETRA-BS): firmware con marcas de tiempo,
# driver SoapyPlutoSDR rama sdr_gadget_timestamping y conexión por USB en red (RNDIS, 192.168.2.1).
PLUTO_DEVICE = "driver=plutosdr,uri=ip:192.168.2.1,direct=1,timestamp_every=1024"
PLUTO_REPO = "https://github.com/pgreenland/SoapyPlutoSDR"
PLUTO_BRANCH = "sdr_gadget_timestamping"

def is_pluto(c): return "plutosdr" in str((c.get("rf") or {}).get("device") or "").lower()

def pluto_uri_host(c):
    m = re.search(r"uri=ip:([^,\s]+)", str((c.get("rf") or {}).get("device") or ""))
    return m.group(1) if m else None

def pluto_driver_installed():
    for d in ("/usr/local/lib/SoapySDR", "/usr/lib/aarch64-linux-gnu/SoapySDR", "/usr/lib/SoapySDR"):
        for root, _, files in os.walk(d):
            if any(f.startswith("libPlutoSDRSupport") for f in files): return True
    return False

class PlutoInstaller:
    """Compila e instala el driver SoapyPlutoSDR con marcas de tiempo (en segundo plano)."""
    def __init__(self): self.busy = False; self.msg = ""; self.log = collections.deque(maxlen=60)

    def status(self): return {"busy": self.busy, "msg": self.msg, "installed": pluto_driver_installed(), "log": list(self.log)[-12:]}

    def start(self):
        if self.busy: return False, "ya se está instalando"
        def step(cmd, t=900):
            self.log.append("$ " + " ".join(cmd))
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=t)
            for l in (r.stdout + r.stderr).strip().splitlines()[-4:]: self.log.append(l[:160])
            if r.returncode: raise RuntimeError(f"falló: {' '.join(cmd[:3])}")
        def job():
            self.busy = True; self.msg = "instalando paquetes…"
            src = "/opt/eastation/src/SoapyPlutoSDR"
            try:
                step(["apt-get", "install", "-y", "git", "cmake", "g++", "libsoapysdr-dev", "libiio-dev", "libad9361-dev"])
                self.msg = "descargando el driver…"
                shutil.rmtree(src, ignore_errors=True); os.makedirs(os.path.dirname(src), exist_ok=True)
                step(["git", "clone", "--depth", "1", "-b", PLUTO_BRANCH, PLUTO_REPO, src], 300)
                self.msg = "compilando (unos minutos)…"
                os.makedirs(src + "/build", exist_ok=True)
                step(["cmake", "-S", src, "-B", src + "/build"])
                step(["make", "-C", src + "/build", "-j4"], 1800)
                self.msg = "instalando…"
                step(["make", "-C", src + "/build", "install"]); step(["ldconfig"], 60)
                self.msg = "Driver Pluto instalado. Conecta la Pluto por el puerto USB «SLAVE» y pulsa Buscar SDR."
            except Exception as e: self.msg = "No se pudo instalar el driver Pluto: " + str(e)[:160]
            finally:
                self.busy = False; S.emit("config", text=self.msg)
        threading.Thread(target=job, daemon=True).start()
        return True, "Instalando el driver Pluto en segundo plano (necesita Internet, tarda unos minutos)"

PLUTO_INST = PlutoInstaller()

class RxErrorWatchdog:
    """La Pluto, tras unas horas, puede quedarse dando RxReadError / RX Timeout cada pocos segundos.
    Si hay 5 o más en un minuto, reinicia el motor (como mucho una vez cada 3 minutos)."""
    LIMIT, WINDOW, GAP = 5, 60, 180

    def __init__(self, cfg): self.cfg = cfg; self.hits = collections.deque(maxlen=50); self.last = 0; self.restarts = 0

    def feed(self, line):
        if "RxReadError" not in line and "recoverable RX Timeout" not in line: return
        now = time.time(); self.hits.append(now)
        c = self.cfg.data
        if not (c["rf"].get("rx_watchdog", True)) or rfkill_on() or now - self.last < self.GAP: return
        if sum(1 for t in self.hits if now - t <= self.WINDOW) < self.LIMIT: return
        self.last = now; self.restarts += 1; self.hits.clear()
        print("vigilante RX: demasiados RxReadError, se reinicia el motor", flush=True)
        S.emit("alert", level="warn", what="rxwd", text="El SDR dejó de recibir (RxReadError): motor reiniciado")
        threading.Thread(target=lambda: _systemctl("restart", c["engine"]["unit"]), daemon=True).start()

RXWD = None

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--etc", default=ETC)
    ap.add_argument("--web", default="/opt/eastation/web")
    ap.add_argument("--port", type=int, default=80)
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--brewmux", metavar="JSON", help="hacer de repartidor Brew (varios cores) con esa config")
    ap.add_argument("--data", default="/var/lib/eastation", help="datos (base de datos DMR ID)")
    ap.add_argument("--setup-sistema", action="store_true",
                    help="instalador: límite de logs, watchdog y log2ram, y salir")
    ap.add_argument("--sin-log2ram", action="store_true")
    a = ap.parse_args()
    if a.brewmux: return brewmux_main(a.brewmux)
    if a.setup_sistema: return setup_system(log2ram=not a.sin_log2ram)
    cfg = Config(a.etc)
    Handler.cfg, Handler.web, Handler.demo = cfg, a.web, a.demo
    load_users(os.path.join(a.etc, "users.csv"))
    global NX, RID, UPD, LH, HL, TDB, SDSCMD, CFG, DMRINST, DMRL
    CFG = cfg
    # quien venga de EA Station normal sigue actualizándose desde EA Station Multi
    if cfg.data["update"].get("repo") == "ea7bw1809/eastation":
        cfg.data["update"]["repo"] = "ea7bw1809/eastation-multi"; cfg._dirty = True
    if not a.demo:
        try: ensure_hosts_script()
        except Exception: pass
    if not a.demo and radio_mode(cfg.data) != "tetra":
        # al encender, systemd arranca los canales MMDVM a la vez que el repartidor (ea-sdrhub), antes de que
        # tenga el SXceiver, y se quedan parados: el panel vuelve a montar el modo en orden cuando ya está todo
        def boot_apply():
            time.sleep(8)
            try:
                ok, msg = apply_mode(cfg)
                S.emit("config", text=("Modo de radio montado al arrancar: " if ok else "No se pudo montar el modo al arrancar: ") + str(msg)[:200])
            except Exception as e:
                S.emit("config", text="No se pudo montar el modo al arrancar: " + str(e)[:200])
        threading.Thread(target=boot_apply, daemon=True).start()
    if not a.demo: threading.Thread(target=MmdvmWatchdog(cfg).loop, daemon=True).start()
    global PAT, RXWD
    PAT = PaTemp(cfg, demo=a.demo); PAT.start()
    RXWD = RxErrorWatchdog(cfg)
    if not a.demo:
        rfkill_boot(cfg)
        try: ensure_engine_lu_dropin(cfg.data)
        except Exception as e: print("re-registro tras caída:", e)
        ensure_engine_time_dropin()
        threading.Thread(target=BrewGuard(cfg).loop, daemon=True).start()
    if not a.demo and not engine_wanted(cfg.data) and engine_status(cfg.data["engine"]["unit"]) == "active":
        _systemctl("stop", cfg.data["engine"]["unit"])      # systemd la arranca al encender aunque no haya radio
    DMRINST = DmrInstaller(cfg)
    RID = RadioID(cfg, os.path.join(a.data, "radioid.sqlite"))
    if not a.demo: threading.Thread(target=RID.loop, daemon=True).start()
    LH = LastHeard(cfg, os.path.join(a.data, "lastheard.sqlite"))
    if not a.demo and os.path.exists(CAR_FLAG):
        try: LH.to_ram(); print("modo coche: historial en RAM")
        except Exception as e: print("modo coche:", e)
    threading.Thread(target=LH.sync_loop, daemon=True).start()
    def _term(*_):                                            # al apagar: el historial de la RAM a la SD
        try:
            if LH and LH.ram: LH.flush()
        finally: os._exit(0)
    signal.signal(signal.SIGTERM, _term)
    TDB = TermDB(LH); TDB.load()
    SDSCMD = SdsCommands(cfg)
    HL = Health(cfg); threading.Thread(target=HL.loop, daemon=True).start()
    UPD = Updater(cfg, os.path.dirname(os.path.dirname(os.path.realpath(__file__))), os.path.realpath(a.web))
    if not a.demo: threading.Thread(target=UPD.loop, daemon=True).start()
    NX = Nextion(cfg)
    threading.Thread(target=activity_ticker, daemon=True).start()
    if a.demo:
        threading.Thread(target=demo_loop, args=(cfg,), daemon=True).start()
        threading.Thread(target=demo_rf, daemon=True).start()
    else:
        unit = cfg.data["engine"]["unit"]
        engine_version_env(unit if unit.endswith(".service") else unit + ".service")
        auto_board(cfg)                                     # µCell puesta: driver=mucell
        # Al arrancar (p. ej. tras actualizar EA Station) se regenera el config del motor;
        # si ha cambiado, se reinicia el motor para aplicarlo.
        if getattr(cfg, "_dirty", False): cfg.save()
        out = cfg.data["engine"]["output"]
        try:
            with open(out) as f: before = f.read()
        except FileNotFoundError: before = None
        ok, msg = render_engine_config(cfg)
        print("config del motor:", ok, msg)
        if ok and before is not None:
            with open(out) as f:
                if f.read() != before: systemctl("try-restart", cfg.data["engine"]["unit"])
        if radio_mode(cfg.data) != "tetra" and not dmr_errors(cfg.data):
            try: write_dmr_files(cfg.data, radio_mode(cfg.data))
            except Exception as e: print("config DMR:", e)
        DMRL = DmrListener(); threading.Thread(target=DMRL.loop, daemon=True).start()
        global ENG
        ENG = EngineLink(cfg)
        parser = LogParser(os.path.join(a.etc, "patterns.json"))
        threading.Thread(target=follow_journal, args=(cfg.data["engine"]["journal_unit"], parser),
                         daemon=True).start()
    S.emit("engine", state="daemon", text="EA Station Multi " + VERSION + " iniciado")
    print(f"EA Station Multi {VERSION} en :{a.port} {'(DEMO)' if a.demo else ''}")
    ThreadingHTTPServer(("0.0.0.0", a.port), Handler).serve_forever()

if __name__ == "__main__":
    main()
