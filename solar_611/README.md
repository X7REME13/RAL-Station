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

### Terminal 1 — Captura integrada con `rtl_power`

```bash
mkdir -p ~/RAL-Station/captures
cd ~/RAL-Station
tmux new -s solar611
rtl_power -f 610M:612M:10k -g 49.6 -i 10 -w hamming captures/solar_611_$(date -u +%Y%m%d_%H%M%S).csv
```

Parámetros clave:
- **`-f 610M:612M:10k`** — rango `610–612 MHz` centrado en `611 MHz` con bins de `~10 kHz` (entra en una sola sintonía, sin saltos).
- **`-g 49.6`** — ganancia manual fija (nunca automática).
- **`-i 10`** — tiempo de integración en segundos (cambiar a `5`, `15`, `30`, etc. si querés).
- **`-w hamming`** — ventana Hamming para reducir fuga espectral.
- **`-e 6h`** — *(opcional)* agregarlo si querés que corte solo a las 6 horas; sin `-e` corre hasta que apretes `Ctrl+C`.

Para salir de `tmux` dejando `rtl_power` corriendo: **`Ctrl+B`** y luego **`D`**.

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
