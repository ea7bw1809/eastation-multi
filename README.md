# EA Station Multi · TETRA + DMR para Raspberry Pi

Variante de **EA Station** que además de BTS TETRA hace **DMR, YSF/C4FM y NXDN con el mismo SXceiver**, como Pi-Star. Tiene tres modos, que se eligen en el panel (**Modo y DMR**):

| Modo | Qué hace | Raspberry |
|---|---|---|
| **TETRA** | BTS TETRA, igual que EA Station | 3B+, 4, 5 |
| **DMR · YSF · NXDN** | Hotspot (simplex) o repetidor (dúplex) MMDVM: cambia solo al modo de quien habla. MMDVM-IQ + MMDVM-Host + DMRGateway / YSFGateway / NXDNGateway. La BTS TETRA se para | 3B+, 4, 5 |
| **TETRA + DMR · YSF · NXDN** | A la vez: `ea-sdrhub` abre el SXceiver y reparte su banda de 600 kHz entre la BTS TETRA y un canal MMDVM (con los modos activos) | **solo 4 y 5** |

Como motor TETRA usa `bluestation-bs` de **Bost FlowStation** (EA4HBL, fork de FlowStation de YO6RZV sobre tetra-bluestation, licencia Apache 2.0). La parte MMDVM usa **MMDVM-IQ, MMDVM-Host, DMRGateway, YSFGateway y NXDNGateway** de Jonathan Naylor G4KLX (GPL v2), que se descargan y compilan en la Raspberry al pulsar «Instalar DMR».

![Inicio: TETRA y los modos MMDVM a la vez](docs/inicio.png)

![Modo y DMR: elegir modo y ajustes de DMR, YSF y NXDN](docs/modo-y-dmr.png)

*Capturas del panel en modo demostración (datos inventados).*

```
 modo TETRA + DMR
                          ┌── /dev/shm/eahub ── módulo SoapySDR "eahub" ── bluestation-bs (TETRA)
 SXceiver ── ea-sdrhub ───┤
  (600 kS/s)              └── UDP (protocolo MMDVM-Multi) ── MMDVM-IQ ── MMDVM-Host ── DMRGateway ── red DMR
```

### TETRA + DMR a la vez: cómo funciona
- **ea-sdrhub** (`hub/sdrhub`) es el único programa que abre el SXceiver. Pasa la banda entera (600 kS/s) al motor TETRA por memoria compartida y saca de ella un canal DMR: lo filtra, lo baja a 24 kS/s, lo demodula en FM y se lo pasa a MMDVM-IQ (`Driver=Multi`). Lo que transmite MMDVM-IQ lo modula en FM y lo suma, en su sitio, a la señal TETRA.
- El **módulo SoapySDR `eahub`** (`hub/soapy_eahub`) hace que el motor TETRA vea un SXceiver normal (`driver_key = sx`), así que el motor no se toca: solo cambia `device = "driver=eahub"` en su configuración (lo hace el panel).
- **Frecuencias**: el centro del SXceiver es la portadora TETRA. El DMR tiene que ir a **menos de 250 kHz** de la DL (TX) y de la UL (RX) de TETRA y al menos a 25 kHz de ellas. Con un solo SXceiver la separación RX-TX del DMR queda cerca de la de TETRA, así que el DMR va siempre en **dúplex** (los walkies DMR en modo repetidor).
- **Potencia**: el TX se reparte entre las dos señales (niveles ajustables en Avanzado). El DMR se oye algo más bajo que en modo DMR solo.
- Probado con un SDR simulado (`hub/test`): la señal TETRA llega al TX sin huecos y con la fase continua; el canal DMR se recibe con más de 50 dB de relación señal/ruido aunque TETRA esté 20 dB más fuerte a 125 kHz, y con dos canales a la vez cada uno recibe y transmite lo suyo (más de 60 dB, desviación correcta).
- El autor de MMDVM-IQ avisa de que el SXceiver tiene problemas con la **Pi 5**; la referencia es la **Pi 4**.

### Instalar la parte DMR
En el panel: **Modo y DMR → Instalar DMR** (5-20 minutos, hace falta internet). Por SSH también vale:
```
sudo bash /opt/eastation-src/tools/install-dmr.sh /opt/eastation-src
```
Instala mosquitto, compila MMDVM-IQ, MMDVM-Host, DMRGateway, YSFGateway, NXDNGateway y `ea-sdrhub` + módulo `eahub`, descarga las listas de reflectores YSF/FCS y NXDN (se actualizan cada día) y deja los servicios `eastation-sdrhub`, `eastation-mmdvmiq@<canal>`, `eastation-mmdvmhost@<canal>`, `eastation-dmrgw`, `eastation-ysfgw` y `eastation-nxdngw` (los arranca el panel según el modo y los modos activos). La actividad llega al panel por MQTT (`eastation-host-<canal>/json`) y sale en Inicio y en Last Heard con su etiqueta **DMR**, **YSF** o **NXDN**.

### Modos MMDVM
En **Modo y DMR** se activan DMR, YSF/C4FM y NXDN (uno, dos o los tres) y se elige cómo:
- **Un canal**: comparten frecuencia y MMDVM-Host cambia solo al modo de quien habla, como Pi-Star. Va en la Pi 3B+, también en simplex.
- **Cada modo en su frecuencia**: un canal por modo, todos a la vez (`ea-sdrhub` saca varios canales de la banda del SXceiver, cada uno con su MMDVM-IQ y su MMDVM-Host). Siempre dúplex; los canales tienen que caber en ~500 kHz (TX entre sí y RX entre sí) y estar separados al menos 25 kHz. Con TETRA, además, a menos de 250 kHz de TETRA. La potencia de TX se reparte entre todos. Con la Pi 3B+, como mucho 2 canales y sin TETRA.
 YSF: reflector o sala FCS de arranque, desconexión por inactividad y vuelta al de arranque. NXDN: tu NXDN ID (no es el de DMR), RAN y TG fijos. P25, D-Star y POCSAG no están activados aún.

---


### Pantalla ESP32 por Wi-Fi (en preparación)

Además de la Nextion, el panel ya puede atender pantallas táctiles con ESP32 (CYD, ESP32-S3) que hablan el mismo protocolo, por cable o por **Wi-Fi**: en Pantalla Nextion → «Conexión» eliges cable, Wi-Fi o los dos. Desde «Pantalla ESP32 por Wi-Fi» se le envía la red Wi-Fi por cable, se sube su firmware y se actualiza sin conectarla al PC. El firmware de la pantalla está en preparación. Protocolo: `nextion/esp32/PROTOCOLO.md`; para probar sin pantalla, `tools/esp32-sim.py`.

### Redes DMR adicionales

Además de BrandMeister, puedes conectar hasta dos redes DMR más a la vez (TGIF, FreeDMR, DMR+…), en DMR → Redes DMR adicionales. El servidor se puede elegir de una lista (la `DMR_Hosts.txt` de Pi-Star, que se descarga cada día junto a las de YSF y NXDN, sin los de BrandMeister) o escribir a mano; TGIF pide la contraseña de hotspot de tu cuenta. Con **Ponerla en su propia frecuencia** (en el modo «Cada modo en su frecuencia») la red pasa a un canal DMR aparte, con su frecuencia y sin prefijo; gasta un canal, igual que YSF o NXDN. En redes tipo ADN o FreeDMR puedes fijar los **TG estáticos** de TS1 y TS2 (en la red adicional o en el canal): se mandan al máster al conectar como `Options=TS1=…;TS2=…;` de DMRGateway. BrandMeister no lo usa (sus estáticos van por la API). Cada una lleva un **prefijo** (8, 9 o 1): en el walkie marcas el prefijo delante del TG y DMRGateway lo manda a esa red sin el prefijo. Con prefijo 8, el TG 8000091 va al TG 91 de la red adicional y lo que llega de ella aparece en el walkie como TG 8000091. El resto de TG sigue yendo a BrandMeister. Solo se aplica al canal DMR principal.

### Indicativo en el walkie (Talker Alias)

En DMR el walkie solo recibe el número de ID; el nombre sale de su lista de contactos. Con **Talker Alias** el indicativo y el nombre van dentro de la voz y el walkie los muestra aunque no tenga ese contacto (AnyTone, OpenGD77, Motorola y Hytera recientes…).

- Lo que manda la red (BrandMeister, si quien habla lo tiene configurado) se retransmite tal cual.
- Si la llamada llega sin él, MMDVM-Host lo añade con la base de datos DMR ID del panel («EA7XXX Nombre»). El panel genera para eso `/var/lib/eastation/DMRIds.dat` cada vez que actualiza la base de datos.
- Se activa en DMR → Avanzado → «Indicativo y nombre en el walkie (Talker Alias)» (viene activado).
- **Usar solo el Talker Alias del hotspot** (DMR → Avanzado): descarta el que manda la red (`EmbeddedLCOnly=1`) y pone siempre el del hotspot, en el formato elegido. Útil si algún walkie no muestra el formato que usa quien habla. Quien no esté en la base de datos DMR ID no mostrará nombre.
- **Formato** (DMR → Avanzado → «Formato del Talker Alias»): 7 bits por defecto (AnyTone, OpenGD77…). Algunos Motorola solo muestran 8 bits ISO, UTF-8 o UTF-16; con UTF-16 solo cabe el indicativo. Lo aplica un parche propio de MMDVM-Host (`tools/patches/MMDVMHost-ta-format.patch`) que el instalador de la parte DMR aplica al compilar. Necesita un MMDVM-Host de diciembre de 2026 o posterior: si instalaste la parte DMR antes, reinstálala.

## EA Station (parte TETRA)


Distribución propia para Raspberry Pi (3B+/4/5) con un HAT SDR (SXceiver o µCell BB con SX1255, LimeSDR…) que funciona como estación base TETRA conectada a un core Brew. El panel, el daemon de control y la generación de la configuración son de EA Station. Como motor radio usa `bluestation-bs` de **Bost FlowStation** (EA4HBL, fork de FlowStation de YO6RZV sobre tetra-bluestation, licencia Apache 2.0).

```
 navegador ── panel web ──REST/SSE── eastation.py ──journald◄── bluestation-bs ── SDR
                                         └── genera /etc/eastation/bluestation.toml ─┘
```

## Panel
Menú lateral en tres bloques: **Supervisión** (Inicio, Terminales, Actividad, RF en directo), **Configuración** (Red y perfiles, Radio, Celda, Temporizadores, Pantalla Nextion) y **Sistema**. En el móvil, el menú se abre con el botón ☰. Cada sección tiene su enlace propio (`#rf`, `#red`…).

## Secciones
- **Panel**: indicativo en el aire, 4 timeslots, KPIs, actividad, eventos y terminales.
- **Terminales**: todos los terminales vistos (se guardan y sobreviven a los reinicios), conectados o todos, con bandera, nombre, ubicación, señal, primera y última vez y número de registros. Al pulsar uno: su señal media, mejor y peor, pases y una gráfica de la señal de 24 h, 7 o 30 días (una medida por minuto como mucho, 30 días guardados). Se puede olvidar un terminal.
- **Registro**: altas y bajas, SDS, avisos, emergencias y sistema (la voz está en Last Heard), más el log crudo del motor.
- **Inicio**: en el aire, timeslots, actividad, últimos escuchados (del Last Heard) y terminales activos.
- **Radio**:
  - Señal TX en directo: espectro, cascada, constelación, EVM, PAPR, fuga de portadora, BW ocupada, offset DC, desequilibrio IQ, temperatura y ganancias reales del SDR.
  - Frecuencia DL y dúplex: calcula la UL, el main carrier y si el dúplex es estándar o personalizado.
  - Offset de canal.
  - Hardware RF: activar o desactivar la radio, dispositivo SoapySDR, PPM, sample rate, antenas y etapas de ganancia.
- **Temporizadores**:
  - Llamadas: hangtime, duración máxima de llamada, silencio en subida, registro periódico T351, liberar el grupo si vuelve a hablar el mismo.
  - Brew: espera para reconectar e histéresis del enlace.
  - Cada valor se valida con su rango.
- **Ajustes**:
  - Celda: colour code, location area, zona horaria, rangos SSI locales, servicios.
  - Servicios anunciados en SYSINFO.
  - Lista blanca de ISSI.
  - Mensaje en la pantalla del terminal.
  - Reselección de celda.
  - TOML extra para cualquier sección que el panel no tenga.
  - Botón para ver el config generado.
- **Red**: perfiles de conexión a varios servidores Brew (servidor, puerto, TLS, MCC/MNC, ISSI y clave, TGs). Se cambia de servidor con un botón. Cada perfil puede sobrescribir los temporizadores que quieras; los que deja vacíos usan los comunes.
- **Pantalla**: pantalla Nextion por puerto serie (GPIO `/dev/serial0` o USB). Trae la plantilla para el diseño de EA8DLF (reposo, voz con historial y pantalla tras el PTT, SDS en varias líneas, emergencia). Los comandos de cada momento son editables con variables (`{callsign}`, `{gssi}`, `{pais}`, `{log1}`…), así sirve para cualquier `.tft`.
- **Sistema**: recursos de la Pi, arrancar/parar/reiniciar la BTS, reiniciar la Pi, cambiar la clave del panel y la base de datos DMR ID.

### Last Heard
Lista de cada vez que alguien habla por la BTS (RF o red), como la de BrandMeister: hora, bandera, indicativo, nombre, ubicación, TG, duración, origen y timeslot. Arriba aparece en rojo quien está en el aire.
- Modo **Una por indicativo**: el último pase de cada uno y cuántas veces ha hablado.
- Filtros por TG, por RF/red y búsqueda por indicativo, nombre o ciudad.
- Se guarda en `/var/lib/eastation/lastheard.sqlite` y sobrevive a los reinicios; por defecto 90 días (configurable) y se puede borrar.

### Estadísticas
Resumen de Hoy, 7 días, 30 días o Todo, calculado del Last Heard: pases, tiempo hablado, media y pase más largo, indicativos y países distintos, reparto RF/red, pases por hora del día y por día, quién habla más, talkgroups más usados y países.

### Alimentación y temperatura
Cada 5 s se lee `get_throttled` del firmware y la temperatura de la CPU.
- **Tensión baja** (la detecta la Pi por debajo de ~4,63 V): aviso rojo en la cabecera del panel y en la actividad, cuántas veces ha pasado y cuándo. Típico al emitir con el SXceiver si la fuente o el cable se quedan cortos.
- **Temperatura**: aviso a 70 °C y crítica a 80 °C (configurables, con 3 °C de margen al bajar) y gráfica de la última hora.
- También muestra si la CPU se ha frenado o limitado desde el arranque y la tensión del núcleo.

### Copia de seguridad
En **Sistema → Copia de seguridad**:
- **Exportar configuración** descarga un `.json` con toda la configuración, `users.csv` y `patterns.json`. Incluye las claves de los servidores Brew: no lo subas a ningún sitio público.
- **Importar** muestra de qué estación es la copia (indicativo, versión, fecha, frecuencia, perfiles) y deja elegir qué apartados traer: estación, red y perfiles, radio, celda y temporizadores, Nextion, otros ajustes, contraseña del panel, usuarios y patrones. Para otra Raspberry con otro SXceiver, desmarca **Radio** (PPM y ganancias cambian).
- Antes de importar valida los valores y guarda `eastation.json.antes-de-importar` y `.bak` de los ficheros sustituidos.

### Tarjeta SD y watchdog
En **Sistema** (y automático con el instalador):
- **Limitar los logs**: journald a 50 MB y 2 semanas, escribiendo a la SD cada 15 min (`/etc/systemd/journald.conf.d/eastation.conf`).
- **log2ram** ([azlux/log2ram](https://github.com/azlux/log2ram), versión fijada): `/var/log` en RAM y copia a la SD una vez al día. Se activa al reiniciar.
- Muestra cuánto se ha escrito en la SD desde el arranque y una estimación por día.
- **Watchdog**: el watchdog hardware del chip reinicia la Pi si el sistema se cuelga 15 s (`/etc/systemd/system.conf.d/eastation-watchdog.conf`).
- EA Station también escribe menos: la lista de DMR ID se descarga a `/tmp` y solo se reescribe si ha cambiado; el Last Heard usa SQLite en modo WAL.
- Desde la terminal: `sudo python3 /opt/eastation/daemon/eastation.py --setup-sistema` (añade `--sin-log2ram` para omitirlo).
- **Modo coche** (apagado de inicio): para un hotspot que se queda sin corriente de golpe al quitar el contacto. Los logs del sistema van solo a la RAM (`/etc/systemd/journald.conf.d/eastation-coche.conf`, `Storage=volatile`) y el Last Heard trabaja en RAM (`/run/eastation`) y se copia a la SD cada 15 min, al desactivarlo y al apagar, de golpe (fichero temporal + `rename`), así la copia de la SD nunca queda a medias. En un corte se pierden como mucho los últimos minutos del historial.

### Enviar SDS, permitir y bloquear terminales
- **Registro → Enviar SDS**: texto (hasta 200 caracteres) a un terminal (ISSI) o a un TG, enviado por la BTS desde el ISSI 9999 a través del WebSocket del motor. También desde la ficha de un terminal.
- En la ficha de cada terminal (**Terminales**):
  - **Expulsar ahora** (kick): lo saca de la celda; puede volver a registrarse.
  - **Permitir / Quitar de permitidos**: lista blanca del motor, aplicada en caliente (sin reiniciar la BTS). Con un solo permitido la red pasa a ser solo para permitidos; vacía, la red está abierta.
  - **Bloquear / Desbloquear**: lista de bloqueados de EA Station; si un bloqueado se registra se le expulsa al momento y queda un aviso en el registro. Funciona también con la red abierta.

### Wi-Fi
Pestaña **Wi-Fi** (con NetworkManager, el de Raspberry Pi OS): conexión actual y señal, IP de Wi-Fi y cable, **buscar redes**, **conectar** (también a redes ocultas), redes guardadas y **olvidar**. Si la conexión a la red nueva falla, vuelve sola a la anterior. Si la Wi-Fi está apagada, la activa con el país ES.

### Órdenes por SDS desde el walkie
En **Servicios → Órdenes por SDS** (apagado de inicio): un walkie autorizado manda un SDS de texto al ISSI 9999 y la BTS contesta con otro SDS.
- `PERFILES` → lista numerada de perfiles con el activo marcado.
- `PERFIL 2` o `PERFIL nombre` → cambia de perfil; contesta «Cambiando a…» y, cuando el Brew y el walkie vuelven, «Conectado a…».
- `ESTADO` → versión, perfil, Brew, temperatura, IP y terminales conectados. `AYUDA` → lista de órdenes. También en inglés (PROFILES, PROFILE, STATUS, HELP).
- Las órdenes de ISSI no autorizados se ignoran y quedan como aviso en el registro.

### Apagar la Raspberry desde el walkie
En **Modo y DMR → Cambiar de modo desde el walkie**, casilla **Permitir apagar la Raspberry desde el walkie** (apagada de inicio). Apagado limpio, sin riesgo para la SD; para volver a encenderla hay que quitar y poner la alimentación (en el coche, al dar el contacto). Solo obedece a los walkies autorizados de esa tarjeta, aunque el cambio de modo esté desactivado:
- TETRA: SDS `APAGAR` (o `SHUTDOWN`) al ISSI 9999.
- DMR: llamada privada al número base + 3 (por defecto **9973**). NXDN: grupo base + 3. YSF: DG-ID de TX **93**.

### RF KILL
El botón **🛑 RF KILL** de la barra de arriba corta al momento toda la emisión: para la BTS TETRA, el repartidor del SXceiver (ea-sdrhub) y los MMDVM-IQ de todos los canales. El panel, el Brew y las pasarelas siguen funcionando. Mientras está puesto, nada vuelve a emitir: ni los vigilantes, ni los cambios de modo, ni al reiniciar la Pi. Se quita con el mismo botón (o con la franja roja) y todo vuelve a arrancar como estaba.

### Varios cores a la vez (multi-core)
Hay dos formas:

**Por red (MNC)**: cada core es una red con su propio MCC/MNC y sale en otra portadora del mismo SXceiver (hasta 2 redes extra, todas dentro de 400 kHz). En el walkie se elige la red y se va a ese core con todos sus grupos, sin listas. Lo hace el propio motor (`[networks]` + `[[cells]]` en el mismo SDR). Experimental: solo en modo TETRA, Pi 4 o 5, y la potencia se reparte entre las portadoras.

**Por grupos**: una sola red (la del perfil conectado) y un repartidor local que manda cada grupo a su core:

En **Red y perfiles → Varios cores a la vez** la BTS TETRA se conecta a la vez a varios cores Brew. El core del perfil conectado es el principal; cada core adicional es otro perfil de conexión con su lista de grupos (por ejemplo `2140-2149, 91`).

- Las llamadas de un grupo van y vienen solo por su core. Lo demás (resto de grupos, llamadas privadas y SDS) va por el principal.
- Las altas y bajas de los walkies se mandan a todos los cores; las afiliaciones, a cada core las de sus grupos.
- Funciona con un repartidor local (servicio `eastation-brewmux`, en 127.0.0.1:9101): el motor se conecta a él y él a cada core. Si se cae el principal, la BTS pasa a «solo local» como con un core; si se cae uno adicional, solo se pierden sus grupos.
- MCC, MNC y temporizadores son los del perfil conectado.

### Temperatura del amplificador
En **Radio → Temperatura del amplificador** se activa una sonda DS18B20 (1-Wire, GPIO4 por defecto; el panel añade `dtoverlay=w1-gpio` a `config.txt` y pide reiniciar). Sale en RF en directo con su gráfica. Con aviso, corte de emisión (RF KILL) y vuelta sola al enfriarse.

### Diagnóstico de red
En **Red y perfiles → Diagnóstico de red**: conexión local (cable o Wi-Fi), hora, Internet, DNS y si cada core Brew responde, sin iniciar sesión.

### Re-registro tras una caída del core
Opción en **Temporizadores**: cuando vuelve el enlace con el core, la BTS pide a cada walkie que se vuelva a registrar (D-LOCATION-UPDATE-COMMAND selectivo) para que no se quede en «local». Lo añade `tools/engine-lu.sh` al compilar el motor.

### En el móvil como una app
En el iPhone: abre el panel en Safari → Compartir → **Añadir a pantalla de inicio**. Queda con el icono EA y sin la barra del navegador (en Android, Chrome → Instalar app).

### Pluto (ADALM-Pluto, Pluto+, Pluto Nano)
Basado en la guía de George YO8TNC (github.com/Yo8tnc/Pluto-Nano-TETRA-BS). En **Radio → Hardware RF**:
1. Botón **Pluto / Pluto+ / Nano**: pone el dispositivo `driver=plutosdr,uri=ip:192.168.2.1,direct=1,timestamp_every=1024`, 1 MS/s, antenas `A_BALANCED` / `A` y ganancias PGA (TX 35, RX 20). Ajusta el PPM de tu Pluto.
2. **Instalar driver Pluto**: compila SoapyPlutoSDR (rama `sdr_gadget_timestamping`).
3. La Pluto necesita el firmware con marcas de tiempo de la guía (se flashea a mano, con copia de seguridad antes) y va por el puerto USB **SLAVE** a un USB 2.0 de la Pi 4.
Solo en modo TETRA. El vigilante RX reinicia el motor si hay 5 o más `RxReadError` en un minuto, y el Diagnóstico de red comprueba que la Pluto responde.

### Tema
Arriba se elige el tema del panel: **Azul** (el de siempre), **Oscuro** (gris neutro) o **Claro**. Se guarda en cada navegador.

### Idiomas
El panel está en **español, inglés, portugués y alemán**. Se elige arriba a la derecha (se guarda en el navegador; la primera vez usa el idioma del navegador). Las traducciones están en `web/i18n.js`: el texto original del panel es español y se traduce al vuelo; lo que no esté en el diccionario se queda en español.

### Asistente, servicios y varias celdas
- **Alarma de emergencia**: cuando un walkie pulsa emergencia (estado de emergencia o llamada con prioridad 15) sale un aviso rojo encima de todo el panel, con sonido, indicativo, nombre y, si el walkie manda su posición (LIP) a esta BTS, un mapa. **Atender** quita la alarma y avisa al walkie; **Silenciar** corta el sonido.
- **Nombre en el core Brew**: el motor se compila como «EA Station» (`tools/engine-name.sh`, lo usan el workflow *Motor arm64* y el instalador) y anuncia «EA Station/v<versión> (FlowStation v…)». La versión la toma al arrancar de `EASTATION_VERSION`, que el daemon deja en `/etc/systemd/system/eastation-bs.service.d/`. Otro nombre: variable `EASTATION_ENGINE_NAME`.
- **Asistente de puesta en marcha** al primer arranque: obliga a cambiar la contraseña de fábrica y configura estación, SDR (con búsqueda), frecuencias y Brew. Se puede reabrir desde Sistema.
- **Servicios**: control remoto U-STATUS, METAR, APRS WX, DAPNET, GeoAlarm y SIP (Asterisk), todos apagados de inicio.
- **Varias celdas / varios SDR** (Radio, experimental, apagado de inicio).
- **DGNA** desde la ficha del terminal, **cambios en caliente** (el motor recarga el config sin reiniciar cuando puede), **Suspender BTS** y **Apagar Raspberry**, y redes Wi-Fi en la copia de seguridad.

### Actualizar desde el panel
En **Sistema → Actualizar** se ve la versión instalada, la que hay en GitHub y los últimos cambios. Con **Instalar** se descarga la nueva versión del repositorio y rama configurados, se comprueba que el programa es válido y se reinicia el panel.
- Solo se actualizan el daemon y el panel web; el motor radio y `/etc/eastation` no se tocan.
- Antes de instalar se guarda una copia en `/opt/eastation-anterior`; **Volver a la anterior** la restaura.
- Comprueba sola cada 12 horas (desactivable) y marca el menú con un punto verde si hay versión nueva.

### Bandera, nombre y ciudad de quien habla
Cuando alguien habla, se registra o manda un SDS, EA Station busca su ISSI (DMR ID) y muestra **bandera, indicativo, nombre, ciudad y país** en el panel (en el aire, timeslots, eventos y terminales) y en la Nextion (`{pais}`, `{region}`, `{city}`).
- La lista se descarga una vez al día (por defecto de RadioID) y se guarda en `/var/lib/eastation/radioid.sqlite`. Las búsquedas son locales: no se consulta internet en cada llamada.
- Prioridad: `/etc/eastation/users.csv` > base de datos DMR ID > prefijo del indicativo > prefijo del ID (214 = España…).
- Los ISSI de 9 dígitos (DMR ID + nº de equipo) se buscan también por sus 7 primeros dígitos.
- En **Sistema** se cambia la URL (cualquier CSV con columnas de ID e indicativo), cada cuántas horas se actualiza, o se fuerza la descarga.
- Banderas: [flag-icons](https://github.com/lipis/flag-icons) (MIT), incluidas en `web/flags/`; no dependen de los emojis del sistema (Windows no pinta banderas emoji).

Al guardar, EA Station valida los valores, genera el `config.toml` completo, comprueba que es TOML válido, guarda un `.bak` del anterior y reinicia el motor.

## Instalar con un solo comando
En una Raspberry con **Raspberry Pi OS Lite 64-bit** recién grabado:
```bash
curl -sSL https://raw.githubusercontent.com/ea7bw1809/eastation-multi/main/install.sh | sudo bash
```
Descarga EA Station de GitHub, instala el panel y los servicios, y se baja el motor radio ya compilado desde Releases (lo compila la acción "Motor arm64"). Si no lo encuentra, lo compila en la Pi.

## Crear la imagen (.img) desde cero
En un PC Linux x86 con Docker (`sudo apt install qemu-user-static binfmt-support git`):
```bash
./tools/build-image.sh
```
- Sin nada más, compila Bost FlowStation dentro de la imagen. Es lento por la emulación: de 1 a 3 horas.
- Más rápido: pon un `bluestation-bs` arm64 ya compilado en `files/`.
- Driver del SDR: por defecto compila el del **SXceiver** (SoapySX de `tejeez/sxxcvr`, `driver=sx`) y el de la **µCell BB** (SoapyMuCell de `Jankyneering/mu-cell-bb-drivers`, `driver=mucell`, con su overlay). Así la misma imagen sirve con las dos placas. Solo SXceiver: `EASTATION_MUCELL=0`; solo µCell: `EASTATION_SDR=mucell`; LimeSDR: `EASTATION_SDR=lime`; sin driver: `EASTATION_SDR=none`.
- **µCell BB:** la Raspberry carga su overlay sola desde la EEPROM de la placa. Al arrancar, si el panel detecta la µCell y el SDR sigue en `driver=sx` (el de fábrica), lo cambia a `driver=mucell` (también en MMDVM-IQ y en ea-sdrhub). Las etapas de ganancia son las mismas que en el SXceiver (RX lna/pga, TX dac/mixer). Soporte en pruebas.

El resultado queda en `build/pi-gen/deploy/EAStation-*.img.xz`. Flashéalo con Raspberry Pi Imager. Usuario `eastation` / `cambiame`; panel en `http://eastation.local` con `admin` / `eastation`.

En el primer arranque la radio está **desactivada** (backend `None`), así el panel funciona antes de configurar el RF. Pon tu perfil en Red, tu frecuencia en Radio y activa la radio en Hardware RF.

## Enlace con el motor
EA Station se conecta al WebSocket interno de `bluestation-bs` (solo `127.0.0.1:8443`, con un usuario y una clave internos que se generan solos). De ahí saca los eventos exactos (registros, llamadas, quién habla, SDS, RSSI, estado de Brew) y los datos RF en directo. Si el enlace cae, sigue funcionando con el log (`patterns.json`).

## Probar sin radio
```bash
python3 daemon/eastation.py --demo --port 8080 --web web --etc /tmp/ea
```

## Ficheros en la Pi
| Ruta | Qué es |
|---|---|
| `/etc/eastation/eastation.json` | todo lo que guarda el panel |
| `/etc/eastation/bluestation.toml` (+ `.bak`) | config generada del motor (no editar a mano) |
| `/etc/eastation/patterns.json` | regex para convertir el log en eventos |
| `/etc/eastation/users.csv` | ISSI → indicativo, nombre, provincia (manda sobre la base de datos DMR ID) |
| `/var/lib/eastation/radioid.sqlite` | base de datos DMR ID descargada |

## API
`GET /api/state`, `/api/events` (SSE), `/api/log`, `/api/engine-config` (con autenticación). Con autenticación Basic: `POST /api/config`, `/api/profiles/{save|activate|delete}`, `/api/service/{start|stop|restart}`, `/api/password`, `/api/reboot`, `/api/radioid` (`{enabled, url, refresh_hours, update}`), `/api/update/{check|install|rollback|settings}`; `/api/lastheard/{settings|clear}`, `/api/health/settings`, `/api/care/{journald|log2ram|watchdog_on|watchdog_off|car_on|car_off}`, `/api/terminals/forget`, `/api/terminals/access`, `/api/sds`, `/api/wifi/{connect|forget|radio}`, `GET /api/wifi` (con autenticación), `GET /api/terminal?issi=&hours=`, `GET /api/backup`, `POST /api/restore`; sin autenticación: `GET /api/update`, `GET /api/lastheard?limit=&unique=&tg=&source=&q=`, `GET /api/stats?period=hoy|7d|30d|todo`.

## Licencias
EA Station. Bost FlowStation / FlowStation / tetra-bluestation: Apache 2.0; respeta sus avisos de licencia si distribuyes la imagen. Banderas de flag-icons (MIT, `web/flags/LICENSE-flag-icons.txt`). Los nombres de las claves de configuración siguen el `example_config/config.toml` de Bost FlowStation.
