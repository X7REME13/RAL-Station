# Experimento: Pruebas del setup helicoidal en 610 MHz

Guía operativa y scripts paso a paso para validar la **antena helicoidal axial de 10 vueltas (~600 MHz)** junto con el **RTL-SDR Blog V4** antes del experimento de **610 MHz** del sábado.

---

## 1. Fundamento técnico, señal esperada y seguridad RF

### ¿Qué señal vamos a medir en `610 MHz`?

A diferencia de **hidrógeno neutro (`1420,4 MHz`)**, donde buscamos un **pico angosto** (línea espectral de unos `100–300 kHz`), en **`608–614 MHz`** la señal astronómica es **emisión continua de banda ancha (*continuum*)**:

- **Cómo se ve en los gráficos:** No aparece como un pico fino en la FFT. Un pico angosto casi siempre es **RFI local** (electrónica, armónicos, portadoras). Una señal astronómica real **eleva de manera pareja todo el piso de potencia** a lo largo de toda la ventana de `2 MHz` (y se detecta mejor en `total_power_series` / potencia mediana tras descartar picos de RFI).
- **Origen físico:**
  - **Radiación sincrotrón (no térmica):** Electrones relativistas girando en los campos magnéticos de la Vía Láctea, remanentes de supernova (ej. Vela, Cas A) y radiogalaxias (ej. Centaurus A). Es más intensa cuanto más baja es la frecuencia ($S_\nu \propto \nu^{-\alpha}$, con $\alpha \approx 0{,}7$).
  - **Emisión térmica:** El **Sol tranquilo** ($T_b \sim 10^5\text{–}10^6\,\text{K}$ en `610 MHz`), la Luna (`~210 K`), el suelo/vegetación (`~290 K`) y regiones H II.
- **Temperaturas de brillo típicas de referencia:**
  - Cielo frío (fuera del plano galáctico): **`~10–25 K`** (`2,7 K` del CMB + sincrotrón galáctico débil).
  - Plano / centro galáctico (según ancho de haz): **`~40–150+ K`**.
  - Suelo / árboles (referencia cálida): **`~290 K`**.
- **Ventaja enorme de medir en banda ancha:** Como la señal ocupa todo el ancho útil (`~1,8 MHz`), al promediar todos los canales limpios (sin RFI angosta) el ruido cae drásticamente respecto a un solo bin de `1 kHz`:
  $$\sigma_{\text{rel}} = \frac{1}{\sqrt{\Delta f_{\text{eff}} \cdot \tau}} \approx \frac{1}{\sqrt{1{,}8 \times 10^6 \cdot 1\,\text{s}}} \approx 0{,}075\% \text{ en apenas } 1\,\text{s}$$

![Qué deberíamos ver en el experimento de 610 MHz](expected_610mhz.png)

### Seguridad RF y hardware

- **Banda protegida:** `608–614 MHz` (Canal 37, atribución internacional de radioastronomía). La longitud de onda en `610 MHz` es:
  $$\lambda = \frac{c}{f} \approx \frac{3 \times 10^8\,\text{m/s}}{610 \times 10^6\,\text{Hz}} \approx 49{,}2\,\text{cm}$$
- **NO conectar el `Nooelec SAWbird+ H1`:** Ese LNA incluye un filtro SAW pasabanda centrado en `1420 MHz`. En `610 MHz` atenúa fuertemente la señal útil.
- **Bias-Tee apagado:** Conectar la helicoidal **directamente** al RTL-SDR Blog V4 y no pasar `--bias-tee`.
- **Chapita de adaptación de impedancia:** Una helicoidal en modo axial presenta aproximadamente $R \approx 140 \cdot (C/\lambda) \approx 140\,\Omega$. Conectada directo a coax de $50\,\Omega$ produce $\text{VSWR} \approx 2{,}8{:}1$ (~`1,0 dB` de pérdida por desadaptación); una chapita triangular/cónica de cuarto de onda sobre el reflector acerca la impedancia a $50\,\Omega$. Confirmar visualmente si está presente y bien soldada.
- **Despeje y polarización:** Mantener la antena al menos `1–2 m` lejos de paredes metálicas, vehículos y personas durante la medición. Registrar el sentido de bobinado (`RHCP` o `LHCP`).

---

## 2. Estructura de scripts

```text
experiments/610mhz_helix/
├── README.md                    # Esta guía
├── CALIBRACION_CHAPITA.md       # Checklist paso a paso en 4 fases para ajustar la chapita
└── scripts/
    ├── 01_monitor_610.sh        # Captura/chequeo en vivo (RFI, ganancia, ADC y RPi)
    ├── sweep_wideband.py        # Barrido continuo en consola (15–30 MHz cosidos en vivo)
    ├── 02_sky_vs_ground.sh      # Solo datos: calibración OFF (cielo) vs. ON (suelo)
    ├── 03_rfi_baseline.sh       # Solo datos: captura integrada de línea base (60 s)
    ├── tune_matching_tab.py     # Solo datos: varias pasadas etiquetadas + comparación
    ├── plot_all.sh              # Visualización offline: genera todos los PNG faltantes
    └── compare_matching_tab.py  # Visualización offline: compara carpetas y grafica
```

**Flujo separado (más simple y rápido en campo):**
- **En campo (solo captura de datos, sin `matplotlib`):** `02_sky_vs_ground.sh` y `03_rfi_baseline.sh` terminan al instante y guardan únicamente `.csv`, `.npz` y `metadata.json`.
- **Después (visualización):** correr `./experiments/610mhz_helix/scripts/plot_all.sh test_out` para generar de una vez todos los gráficos PNG faltantes, o `./ral plot <carpeta>` / `compare_matching_tab.py`.

Todos los scripts usan `./ral` (por lo que reutilizan `.venv` automáticamente) y aceptan variables de entorno (`FREQ_MHZ`, `GAIN`, `DURATION`, `INTERVAL`, `OUTPUT_DIR`) más argumentos extra reenviados a `./ral`.

---

## 3. Ejecución paso a paso

### Paso 0 — Verificar hardware conectado (opcional)

```bash
lsusb
rtl_test -t
```

Si hay más de un SDR conectado (por ejemplo el dongle DTV genérico y el RTL-SDR Blog V4), agregar `--device 0` o `--device 1` al comando de los scripts.

---

### Paso 1 — Barrido en vivo de RFI y ajuste de ganancia

```bash
./experiments/610mhz_helix/scripts/01_monitor_610.sh
```

Qué revisar en pantalla:

1. **Barrido de `608–614 MHz`:** Con `2,048 MSPS` se ven ~`2 MHz` simultáneos. Usar `←` / `→` + `Enter` para recorrer `608`, `610`, `612` y `614 MHz` y detectar portadoras de TV UHF, LTE o fuentes conmutadas locales.
2. **Ganancia manual óptima:** Ajustar con `↑` / `↓` + `Enter` buscando el mayor nivel posible sin saturar el ADC (`ADC: OK`, `< 0,1%`). Si aparece `SATURADO!`, bajar `5 dB`.
3. **Alimentación de la Raspberry Pi:** Confirmar `RPi: OK` (sin subtensión `< 4,63 V`).
4. **Ayuda de teclado:** Presionar `?` en cualquier momento para ver todos los controles organizados por categoría.

*(Para probar sin hardware: `./experiments/610mhz_helix/scripts/01_monitor_610.sh --simulate`.)*

### Paso 1b — Barrido ancho continuo en consola (`sweep_wideband.py`)

Como el RTL-SDR captura `~2 MHz` útiles por vez, este script salta en frecuencia a lo largo de un rango arbitrario (por ejemplo `15–30 MHz`), recorta el `15%` de los bordes de cada salto y cose las bandas planas en **un solo espectro + cascada en vivo**:

```bash
# Barrido continuo en consola entre 595 y 625 MHz (marca la banda RA 608-614 MHz)
./experiments/610mhz_helix/scripts/sweep_wideband.py --start-mhz 595 --end-mhz 625 --gain 30

# Probar offline sin hardware:
./experiments/610mhz_helix/scripts/sweep_wideband.py --start-mhz 595 --end-mhz 625 --simulate
```

Teclas dentro del barrido: `H` (cicla `EN VIVO` / `PICO MÁX` / `PROMEDIO`), `W` (vista `Mixta`/`Espectro`/`Cascada`), `↑`/`↓` (ganancia `±5 dB`), `R` (reset), `S` (guardar CSV + NPZ + PNG), `Q` (salir). También acepta `--sweeps 1 --no-ui` para una captura rápida sin interfaz.

---

### Paso 2 — Prueba Cielo frío vs. Suelo tibio (`02_sky_vs_ground.sh`)

Es la prueba más rápida para confirmar que la antena, el coax, los adaptadores y el SDR están funcionando correctamente:

- **Cielo frío (`OFF`):** Apuntando hacia el cielo abierto (lejos de árboles y edificios), la temperatura de brillo en `610 MHz` fuera del plano galáctico es de apenas unas decenas de kelvin.
- **Suelo / árboles (`ON`):** El terreno y la vegetación actúan como un cuerpo negro cercano a `~290 K`.

Ejecutar con la **ganancia manual fija** determinada en el Paso 1 (reemplazar `30` si corresponde):

```bash
GAIN=30 ./experiments/610mhz_helix/scripts/02_sky_vs_ground.sh
```

- Cuando el script pida **`Step 1/2 (OFF)`**, apuntar la helicoidal al **cielo abierto** y presionar `Enter`.
- Cuando el script pida **`Step 2/2 (ON)`**, apuntar la helicoidal al **suelo o árboles densos** y presionar `Enter`.

**Resultado esperado:**

- **Cadena sana:** El espectro calibrado `ON / OFF` (`calibrated.png` y el resumen en consola) muestra un **exceso de banda ancha positivo por encima de `0 dB`** en casi toda la ventana de `2 MHz`.
- **Si queda plano en `0 dB`:** Revisar continuidad del coax, soldadura del punto de alimentación, adaptadores flojos, pérdida excesiva del cable o saturación por RFI cercana.

*(Prueba rápida offline sin hardware: `DURATION=2 ./experiments/610mhz_helix/scripts/02_sky_vs_ground.sh --simulate --auto`.)*

---

### Paso 3 — Línea base de RFI de 60 s y gráfico (`03_rfi_baseline.sh`)

Con la helicoidal en la orientación prevista para el experimento del sábado:

```bash
GAIN=30 DURATION=60 ./experiments/610mhz_helix/scripts/03_rfi_baseline.sh
```

El script guarda `spectrum.csv`, `observation.npz` y `metadata.json` en `test_out/` (o en `OUTPUT_DIR`) y termina al instante sin graficar. Para generar todos los PNG después:

```bash
./experiments/610mhz_helix/scripts/plot_all.sh test_out
```

Para guardar directamente en disco externo USB:

```bash
GAIN=30 DURATION=60 OUTPUT_DIR=/mnt/ral-data/captures \
  ./experiments/610mhz_helix/scripts/03_rfi_baseline.sh --require-mount
```

*(Prueba rápida offline sin hardware: `DURATION=2 INTERVAL=1 ./experiments/610mhz_helix/scripts/03_rfi_baseline.sh --simulate`.)*

---

### Paso 4 — Ajustar y comparar posiciones de la chapita (`tune_matching_tab.py` / `compare_matching_tab.py`)

Para ajustar la **chapita de adaptación de impedancia**, usar el modo interactivo **`tune_matching_tab.py`**: graba `X` segundos por cada pasada, te pide un `label` para guardarla, muestra la diferencia `Δ dB` en el acto y al terminar (Enter vacío o `done`) genera un gráfico con **todas las pasadas superpuestas**:

```bash
./experiments/610mhz_helix/scripts/tune_matching_tab.py --duration 15 --gain 30
```

- Ejemplo de uso: escribís `sin_chapita` → graba 15 s → movés la chapita → escribís `5mm` → graba 15 s → escribís `10mm` → graba 15 s → presionás `Enter` vacío y genera `matching_tab_comparison.png` + tabla ordenada.
- Guarda todo ordenado dentro de una carpeta de sesión `test_out/<TIMESTAMP>_matching_tab_sweep/` (con `session_runs.txt`).
- Para probarlo sin hardware: agregar `--simulate --duration 2`.
- Si medís contra una portadora/baliza fija, agregar `--metric peak`.

También podés usar **`compare_matching_tab.py`** por separado sobre carpetas existentes (`observation.npz` o `calibrated.npz`):

```bash
# Comparar capturas crudas / integradas (por defecto ordena por potencia mediana, inmune a picos de RFI)
./experiments/610mhz_helix/scripts/compare_matching_tab.py \
  test_out/<POS_SIN_CHAPITA> \
  test_out/<POS_5MM> \
  test_out/<POS_10MM> \
  --labels sin_chapita 5mm 10mm

# Si medís contra una portadora/baliza fija, ordenar por pico:
./experiments/610mhz_helix/scripts/compare_matching_tab.py \
  test_out/<POS_1> test_out/<POS_2> --metric peak
```

*(También funciona con sesiones `sky_vs_ground` pasándole las carpetas `*_onoff/`.)*

### ¿Cómo ajustar la chapita sin emisor propio?

No hace falta tener un transmisor. Hay **tres referencias gratuitas** para comparar posiciones:

1. **Ajuste rápido y fuerte — Canal TDA / TV digital UHF (`470–608 MHz`):**
   La helicoidal de 10 vueltas es de banda ancha (`~100–200 MHz`), así que una buena adaptación cerca de `550–605 MHz` queda muy cerca del óptimo en `610 MHz`. Buscar un canal estable con `01_monitor_610.sh` (bajar ganancia hasta `ADC: OK`) y correr:
   ```bash
   ./experiments/610mhz_helix/scripts/tune_matching_tab.py \
     --freq-mhz 599 \
     --gain 20 \
     --duration 10 \
     --metric median
   ```
2. **Confirmación real en `610 MHz` — Cielo frío vs. suelo tibio (`~290 K`):**
   Correr `GAIN=30 DURATION=30 ./experiments/610mhz_helix/scripts/02_sky_vs_ground.sh` para cada posición de la chapita y comparar las carpetas `*_onoff/` con `compare_matching_tab.py`. Como el ruido interno del SDR se cancela en `ON / OFF`, la posición con mayor exceso de banda ancha (`Δ dB`) es la que mejor acopla. La diferencia esperada entre sin adaptar (`~1,0 dB` de pérdida) y bien adaptado es sutil (`~0,3–0,9 dB`), por eso conviene usar `DURATION=30–60` y `--metric median`.
3. **Fuente astronómica natural — El Sol (el sábado):**
   En `610 MHz` el Sol tranquilo es una fuente de banda ancha muy intensa. Apuntar directo al Sol vs. `~30°` al costado sirve para validar toda la cadena antes de la observación principal.

---

## 4. Estrategia de integración y formatos de datos

### ¿Conviene integrar más tiempo o menos?

Conviene **integración total larga (`--duration`) combinada con cortes cortos de cascada (`--interval` de `2–10 s`)**. El ruido térmico cae como $\sigma_{\text{rel}} = 1 / \sqrt{\Delta f \cdot \tau}$ (con `2,048 MSPS` y `FFT 2048`, $\Delta f = 1\,\text{kHz}$):

| `--duration` ($\tau$) | Tramas FFT | Ruido por bin (`1 kHz`) |
| --- | ---: | ---: |
| `1 s` | `1.000` | `3,16%` |
| `10 s` | `10.000` | `1,00%` |
| `60 s` (`1 min`) | `60.000` | `0,41%` |
| `300 s` (`5 min`) | `300.000` | `0,18%` |

*(Para bajar el ruido a la mitad se necesita **4× más tiempo**. Promediar bloques lineales de `5 s` da exactamente el mismo resultado que una sola integración larga, y permite descartar filas con RFI después en Python.)*

### ¿Cuándo guardar I/Q crudo (`--save-iq`) y cuándo integrar?

- **Pruebas cortas (10–30 s):** `--save-iq` es útil si se quiere reprocesar con otra FFT/ventana o inspeccionar ráfagas de RFI. A `2,048 MSPS`, ocupa **`4,096 MB/s` (~`246 MB/min`)**.
- **Observaciones largas (sábado, 5–10+ min):** **Integrar solamente** (`observation.npz` + `spectrum.csv` + `metadata.json`). Ocupa unos pocos MB y protege la microSD.

### Archivos generados

| Archivo | Contenido |
| --- | --- |
| `spectrum.csv` | `freq_mhz,psd_linear,psd_db` (espectro promedio final). |
| `observation.npz` | Arreglos NumPy `freqs_hz`, `psd_linear`, `psd_db`, `waterfall_linear`, `waterfall_timestamps`, `total_power_series`. |
| `metadata.json` | Parámetros RF, `frame_count`, `effective_integration_s`, `radiometer_sigma_rel`, `clip_fraction`, `reconnect_count`. |
| `raw_iq.cu8` | *(Solo con `--save-iq`)* Muestras crudas intercaladas `uint8` (`I0, Q0, I1, Q1, ...`). |
| `calibrated_spectrum.csv` / `calibrated.npz` / `calibration_metadata.json` | *(Solo en `02_sky_vs_ground.sh` / `./ral calibrate`)* Relación `ON/OFF`, dB calibrados, exceso y resumen. |
| `spectrum.png` / `calibrated.png` / `matching_tab_comparison.png` | Gráficos generados automáticamente (150 DPI). |

Ejemplo rápido para descartar una fila con RFI y re-promediar en potencia lineal:

```python
import numpy as np

data = np.load("test_out/<CARPETA>/observation.npz")
wf = data["waterfall_linear"]
clean_psd_lin = np.delete(wf, [1], axis=0).mean(axis=0)  # descarta la fila 1
clean_psd_db = 10.0 * np.log10(np.maximum(clean_psd_lin, 1e-30))
```

---

## 5. Checklist pre-vuelo y eventualidades del sábado

### Pre-vuelo rápido (1 minuto)

- [ ] Conectar el SDR **directo** al puerto USB de la Raspberry Pi (evitar extensores USB flojos).
- [ ] Verificar `lsusb` (`0bda:2838`) y `vcgencmd get_throttled` → `throttled=0x0`.
- [ ] Verificar reloj UTC (`date -u`) y espacio libre (`df -h`).
- [ ] Abrir una sesión `tmux new -s ral610` antes de lanzar capturas largas (evita que un corte de SSH mate la corrida).
- [ ] Dejar calentar el SDR ~`5 min` a la sombra antes de medir pares `OFF / ON`.
- [ ] Correr `01_monitor_610.sh` (revisar `ADC: OK < 0,1%`) y luego `02_sky_vs_ground.sh` con ganancia manual fija.

### Eventualidades comunes en campo

| Eventualidad | Cómo detectarla | Qué hacer |
| --- | --- | --- |
| **Desconexión / falso contacto USB** | Error `rtl_sdr` o caída del flujo | `monitor.py` y `capture.py` reconectan automáticamente (`--max-reconnects 5`); usar puerto directo sin extensor dudoso. |
| **RFI fuerte (TV UHF / LTE)** | `ADC: SATURADO! (>0,1%)` | Bajar `GAIN` hasta `ADC: OK (< 0,1%)`. |
| **Ráfagas cortas de RFI** | Rayas horizontales en la cascada | Mantener `--interval 2–5 s` y descartar esas filas luego en Python. Poner celulares en modo avión cerca de la antena. |
| **Subtensión / calor en la RPi 4** | `SUBTENSION!` o `THROT!` en la barra RPi | Usar fuente firme de `5 V / 3 A` y poner RPi + SDR a la sombra. |
| **Ganancia `auto` accidental en `ON/OFF`** | Aviso en consola o línea base inclinada | Pasar siempre ganancia manual fija (`GAIN=25` / `GAIN=30`). |
| **Conector SMA flojo por viento** | Saltos de potencia al mover el cable | Fijar/aliviar la tensión del coax al trípode con cinta. |
| **Índice de SDR equivocado** | Abre el dongle DTV en vez del Blog V4 | Confirmar con `rtl_test -t` y pasar `--device 0` o `--device 1`. |
| **Reloj desfasado sin internet** | Carpetas con fechas UTC viejas | Ajustar una vez con `sudo date -u -s "YYYY-MM-DD HH:MM:SS"` o anotar el orden en papel. |

---

## 6. Registro para traer a la sesión del sábado

Completar estos datos luego de las pruebas:

- [ ] **Chapita de adaptación presente:** Sí / No
- [ ] **Polarización / sentido de bobinado:** RHCP / LHCP / Sin confirmar
- [ ] **Coaxial usado:** tipo (RG-58 / RG-6 / LMR-400 / otro), longitud y adaptadores
- [ ] **Ganancia manual limpia (`ADC < 0,1%`):** `____ dB`
- [ ] **RFI persistente en `608–614 MHz`:** ninguna / anotar frecuencias exactas en MHz
- [ ] **Exceso cielo vs. suelo (`calibrated_spectrum.csv` / consola):** `+____ dB` (`+____%`)
- [ ] **Estado de voltaje Raspberry Pi (`vcgencmd`):** OK / subtensión previa / subtensión activa
- [ ] **Carpetas de referencia guardadas:**
  - `sky_vs_ground`: `________________________`
  - `rfi_baseline`: `________________________`

---

## 7. Solución rápida de problemas

| Síntoma | Causa probable | Acción |
| --- | --- | --- |
| `usb_claim_interface error -6` | Driver DVB-T de kernel ocupando el dongle | Verificar blacklist de `dvb_usb_rtl28xxu` en `/etc/modprobe.d/` y reconectar el SDR. |
| `ADC: SATURADO!` | Portadora fuerte cercana (TV UHF / LTE) | Bajar `GAIN` en pasos de `5 dB` hasta ver `OK (< 0,1%)`. |
| Cielo vs. suelo da `~0 dB` | Cable/adaptador abierto o pérdida muy alta | Revisar continuidad, conectores SMA/BNC/F y probar con `GAIN` más alto en el cielo. |
| `SUBTENSION!` en barra RPi | Fuente USB insuficiente bajo carga del SDR | Usar fuente oficial de `5 V / 3 A` y evitar cables USB largos o finos. |
| No hay `spectrum.png` | `matplotlib` no instalado en el entorno | Instalar con `pip install matplotlib` dentro de `.venv` y volver a correr `./ral plot <carpeta>`. |
