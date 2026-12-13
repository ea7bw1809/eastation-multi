# Pantalla ESP32 — protocolo con EA Station

La pantalla ESP32 (CYD, ESP32-S3…) habla **el mismo protocolo que una Nextion**: líneas de texto
terminadas en `FF FF FF`. Así, el panel no distingue entre una Nextion y una ESP32 y las plantillas
(`page 0`, `t_main.txt="…"`, `p_flag.pic=12`…) sirven para las dos.

## Conexión

| Modo | Cómo |
|---|---|
| Cable | Puerto serie (UART), igual que la Nextion. Velocidad la del panel (9600 por defecto). |
| Wi-Fi | La pantalla se conecta por **TCP** a la estación, puerto `7710` (configurable). Hasta 4 pantallas a la vez. |

En Wi-Fi, al conectarse una pantalla, la estación le manda la pantalla entera (reposo o la llamada en curso).
Si se corta, la pantalla debe reintentar cada pocos segundos, **sin reiniciarse**.

Codificación: la del panel (latin-1 por defecto).

## Órdenes propias de EA Station (estación → pantalla)

Formato: `eas.<orden>=<json>` + `FF FF FF`. Una Nextion las ignora.

| Orden | JSON | Qué hace la pantalla |
|---|---|---|
| `eas.wifi` | `{"ssid":"…","pass":"…","host":"192.168.0.116","port":7710}` | Guarda la Wi-Fi y la estación, y pasa a conectarse por Wi-Fi. Se manda **por cable**. |
| `eas.cable` | `{}` | Olvida la Wi-Fi y vuelve al cable. |
| `eas.ota` | `{"url":"http://…/esp32/firmware.bin","size":123456,"md5":"…"}` | Descarga el firmware, comprueba tamaño y md5, lo graba y se reinicia. |

## Pantalla → estación

Líneas de texto + `FF FF FF`, por cable o por Wi-Fi. Las que empiezan por `EAS:` son órdenes de la
página de control (`EAS:ctl`, `EAS:restart`, `EAS:back`…); el panel las muestra en «Pantalla ESP32».

## Firmware

El panel guarda el `.bin` en `/var/lib/eastation/esp32/firmware.bin` y lo sirve en
`http://<estación>/esp32/firmware.bin` (sin contraseña, para que la pantalla pueda bajarlo).

## Probar sin pantalla

`tools/esp32-sim.py <ip-de-la-estación>` hace de pantalla: se conecta por Wi-Fi y muestra cada comando.
