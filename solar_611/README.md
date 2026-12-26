# Monitor Solar 611 MHz (`rtl_power` + Web) — RAL-Station

Setup minimalista en dos pasos independientes para correr durante **varias horas seguidas** en la Raspberry Pi 4 y monitorear en vivo desde cualquier PC o teléfono en la red local:

1. **Captura nativa (`rtl_power`)** — un solo comando en C que integra el espectro cada `10 s` (o el tiempo que elijas) y guarda un `.csv` liviano (`~0,5–1 MB/hora`).
2. **Servidor web (`solar_611/web.py`)** — **100% solo lectura** (`http://<IP_DE_LA_PI>:8080`). Lee el `.csv` de `rtl_power` y además vigila el estado del proceso `rtl_power`, temperatura/voltaje de la RPi (`vcgencmd`) y espacio libre en disco.

---

## 1. Pre-chequeo rápido

```bash
lsusb                  # confirmar SDR conectado directo al USB (sin extensor flojo)
vcgencmd get_throttled # debe dar throttled=0x0
hostname -I            # anotar la IP local de la Raspberry Pi (ej. 192.168.1.50)
```

---

## 2. Arranque manual (en `tmux`)

### Terminal 1 — Captura integrada con `rtl_power` (con auto-reconexión USB)

```bash
cd ~/RAL-Station
tmux new -s solar611
./solar_611/run_rtl_power.sh
```

El script corre `rtl_power -f 610M:612M:10k -g 49.6 -i 10 -w hamming -` y escribe siempre en **un único `.csv`** usando append (`>>`). Si el USB del SDR se desconecta un segundo, reconecta solo a los `3 s` y **no perdés nada del historial en la web**.

*(Si querés cambiar integración o ganancia sin editar el archivo: `INTERVAL=30 GAIN=44.5 ./solar_611/run_rtl_power.sh`.)*

Para salir de `tmux` dejando la captura corriendo: **`Ctrl+B`** y luego **`D`**.

### Terminal 2 — Servidor web de monitoreo

```bash
cd ~/RAL-Station
python3 solar_611/web.py
```

Abrí desde cualquier teléfono o PC en la misma red Wi-Fi / hotspot:

```text
http://<IP_DE_LA_PI>:8080
```

---

## 3. Cómo detenerlo

- Volvé a la sesión de `tmux` (`tmux attach -t solar611`) y presioná **`Ctrl+C`**.
- El archivo `.csv` queda guardado en `captures/` y también podés descargarlo en cualquier momento desde el navegador con **`⬇ CSV`**.
