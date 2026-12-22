# Lección 02 — El SDR y todos sus parámetros en detalle

En una radio analógica tradicional, la sintonía, el filtrado y la demodulación están soldados en circuitos fijos. Un **SDR (*Software-Defined Radio*)** acerca el conversor analógico-digital (ADC) todo lo posible a la antena, digitaliza un tramo de espectro y lo envía a la computadora: el **software** decide si el receptor funciona como radio FM, decodificador satelital o espectrómetro de radioastronomía.

---

## 1. Cadena interna de señal del RTL-SDR Blog V4

Cuando ejecutamos [`sdr_capture/capture.py`](../../sdr_capture/capture.py), la señal recorre cuatro etapas:

1. **Front-end RF y sintonizador (`R828D`):**
   - La señal entra por el conector SMA (debajo de `~28,8 MHz` pasa por un *upconverter* interno; por encima, va directo).
   - Un LNA interno amplifica la señal y un **mezclador** la multiplica por un **Oscilador Local (LO)** estabilizado por un cristal TCXO de **`~1 ppm`**.
   - La frecuencia central $f_c$ elegida baja a una **Frecuencia Intermedia (IF)** baja (`~3,57 MHz`), donde filtros analógicos rechazan señales fuertes fuera de banda.
2. **ADC y conversión digital en cuadratura (`RTL2832U`):**
   - Un **ADC de 8 bits** convierte el voltaje IF a enteros sin signo de `0` a `255`.
   - Dentro del `RTL2832U`, lógica digital multiplica por $\cos$ y $-\sin$ para bajar la IF a `0 Hz` (banda base) en dos ramas: **I (*In-phase*)** y **Q (*Quadrature*)**, y diezma la señal hasta la tasa de muestreo elegida (`sample_rate_hz`).
   - Los pares salen por USB 2.0 en formato `cu8` intercalado: `[I0, Q0, I1, Q1, ...]`.
3. **Procesamiento DSP en [`sdr_capture/dsp.py`](../../sdr_capture/dsp.py):**
   - `cu8_to_complex()`: centra `[0, 255]` en `127,5` y escala a `[-1, +1]` en `complex64`, contando cuántos valores tocan `0` o `255` (`clip_fraction`).
   - `remove_dc`: resta la media compleja de cada trama para eliminar el pico artificial en `0 Hz` (fuga del LO / offset del ADC).
   - **Ventaneo (`hann`):** multiplica cada bloque por una campana suave que evita fugas espectrales.
   - **FFT y promedio lineal:** calcula $|X[k]|^2$ en **escala lineal** y suma miles de tramas. Recién al final (`finalize_psd()`) convierte a dB (`10 * log10`). Promediar valores en dB subestimaría el ruido térmico real en `~2,5 dB`.

---

## 2. Todos los parámetros explicados uno por uno

### A. Frecuencia central (`--freq-mhz` / `-f`)
- **Qué controla:** Programa el PLL del oscilador local en el `R828D`.
- **Rango del RTL-SDR Blog V4:** `~0,5 MHz` a `~1766 MHz`.
- **Cómo afecta la medición:**
  - Define la ventana observable: $[f_c - f_s/2,\; f_c + f_s/2]$.
  - **Detalle clave del *notch* DC:** `remove_dc=True` borra el pico del centro, pero deja una pequeña muesca de 1 canal exactamente en $f_c$. Por eso, para H I conviene sintonizar **ligeramente corrido** (por ejemplo `--freq-mhz 1420.200`), dejando la línea `1420,406 MHz` en una zona totalmente plana y limpia.
  - **Con LNB de banda Ku (`ku_if`):** El LNB resta su propio oscilador local ($f_{\text{IF}} = f_{\text{RF}} - f_{\text{LO,LNB}}$). Sintonizar el SDR en `1200 MHz` observa realmente $f_{\text{LO,LNB}} + 1,200\text{ GHz}$ en el cielo.

### B. Tasa de muestreo (`--sample-rate` / `-s`, por defecto `2.048.000 Hz`)
- **Qué controla:** El ancho de banda instantáneo ($B = f_s$) y el caudal de datos USB.
- **Rangos seguros en RTL-SDR:** `225.001–300.000 Hz` y `900.001–2.560.000 Hz`. Arriba de `~2,4–2,56 MSPS` en una Raspberry Pi pueden perderse paquetes USB silenciosamente.
- **Por qué usamos `2.048.000 Hz` (`2,048 MSPS`):**
  1. Con `fft_size = 2048`, cada canal mide exactamente **`1.000 Hz` (`1 kHz`)**.
  2. En `1420,406 MHz`, un ancho de `2,048 MHz` cubre un rango Doppler de **`±216 km/s`** (`432 km/s` totales): sobra para ver toda la rotación galáctica y dejar hombros de línea base limpios.
- **Efectos clave:**
  - **Ancho plano útil:** Solo el **~80% central** (`~1,6 MHz` de `2,048 MHz`) es relativamente plano y libre de caída del filtro IF.
  - **Caudal de datos:** `2 bytes/muestra` → `4,096 MB/s` (`~14,7 GB/hora` si se activa `--save-iq`).
  - **Continuo vs. RFI:** Mayor $f_s$ mejora el SNR en banda ancha como $\sqrt{B}$, pero deja entrar más interferencia local al ADC.

### C. Profundidad de bits (`8-bit cu8`), rango dinámico y `clip_fraction`
- **Rango dinámico teórico de un ADC de $b$ bits:**
  $$\text{SQNR}_{\text{dB}} \approx 6,02\,b + 1,76 \approx \mathbf{49,9\text{ dB}}\quad (b = 8)$$
  En espectroscopia, la FFT agrega además ganancia de procesamiento $10 \log_{10}(N)$ (`+33,1 dB` con `N = 2048`).
- **Punto dulce de carga del ADC:**
  - **Muy bajo:** la señal apenas oscila entre `126–129` → domina el ruido de cuantización.
  - **Ideal:** amplitud RMS entre **15% y 25% de escala completa** (en `dsp.py` se simula con `0,18`), con `clip_fraction < 0,01%`.
  - **Saturado (`clip_fraction > 0,1%`, advertencia automática en `capture.py`):** los picos se recortan contra `0` y `255`, generando **armónicos y productos de intermodulación (IMD)** —picos fantasma en todo el espectro— y **compresión de ganancia** que arruina la calibración ON/OFF.

### D. Ganancia (`--gain` / `-g`, `0,0` a `49,6 dB` vs. `auto`)
- El `R828D` tiene **29 pasos discretos** (`0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4, 28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6 dB`).
- **Nunca usar `--gain auto` (AGC) en radioastronomía:** el control automático de ganancia baja la ganancia cuando el Sol o la Vía Láctea entran al haz, ¡borrando la señal que queremos medir!
- **Cómo elegir la ganancia en campo:** subir por pasos en pruebas cortas (`20 → 28 → 34 → 40 dB`) y frenar donde:
  1. Subir la ganancia en `X dB` sube el piso de `psd_db` casi los mismos `X dB` (prueba de que domina el ruido de antena/LNA sobre el ruido del ADC).
  2. `clip_fraction` se mantiene en `0,0000%` (o `< 0,01%`).
- **Cuidado con sobrecarga fuera de banda:** señales muy fuertes (FM, LTE) pueden saturar el mezclador analógico *antes* del ADC incluso con `clip_fraction = 0%`. Por eso el filtro SAW del `SAWbird+ H1` es tan valioso.

### E. Tamaño FFT (`--fft-size`, por defecto `2048`)
Define el compromiso entre resolución en frecuencia y ruido por canal:
- Ancho de canal: $\Delta f = f_s / N$
- Duración de una trama: $\tau_{\text{frame}} = N / f_s = 1 / \Delta f$
- Velocidad por canal en H I (`1420,406 MHz`): $\Delta v = c\,\Delta f / f_0$

Tabla comparativa a **`f_s = 2,048 MSPS`** durante **`300 s`**:

| `--fft-size` ($N$) | Ancho ($\Delta f$) | Vel./canal H I ($\Delta v$) | Tramas en `300 s` | $\sigma_{\text{rel}} = 1/\sqrt{N_{\text{frames}}}$ | Uso ideal |
| :---: | :---: | :---: | :---: | :---: | :--- |
| `512` | `4,0 kHz` | `0,84 km/s` | `1.200.000` | `0,091%` | Menor ruido bruto por canal |
| **`2048`** *(default)* | **`1,0 kHz`** | **`0,21 km/s`** | **`300.000`** | **`0,183%`** | **Equilibrio óptimo:** resuelve estructura fina y aísla RFI angosta |
| `8192` | `250 Hz` | `0,053 km/s` | `75.000` | `0,365%` | Cirugía fina contra RFI o nubes muy angostas |

> Como el hidrógeno de la Vía Láctea suele medir `50–250 kHz` de ancho, capturar con `N = 2048` permite enmascarar picos angostos de RFI primero y suavizar canales después offline si se busca menor ruido.

### F. Función de ventana (`--window`: `hann`, `hamming`, `blackman`, `rect`)
La FFT asume que cada bloque se repite infinitamente; los cortes bruscos en los bordes producen **fuga espectral** (*spectral leakage*). Cada ventana se describe por su ancho equivalente de ruido (**ENBW**, en canales) y la supresión de su primer lóbulo lateral:

| Ventana | ENBW (canales) | 1.er lóbulo lateral | Caída lejana | Cuándo elegirla |
| :--- | :---: | :---: | :---: | :--- |
| `rect` | `1,00` | `-13 dB` | `-6 dB/oct` | Solo pruebas ideales de ruido blanco; mala con RFI. |
| **`hann`** *(default)* | **`1,50`** | **`-31,5 dB`** | **`-18 dB/oct`** | **Mejor opción general en radioastronomía.** |
| `hamming` | `1,36` | `-42,7 dB` | `-6 dB/oct` | Buena con vecinos cercanos, pero filtra un poco más lejos. |
| `blackman` | `1,73` | `-58,0 dB` | `-18 dB/oct` | Entornos con RFI muy intensa dentro de la banda. |

### G. Duración (`--duration`), sub-intervalo (`--interval`) y `--batch-frames`
- **`--duration` ($\tau$):** Reduce el ruido como $1/\sqrt{\tau}$. **Bajar el ruido a la mitad exige 4× más tiempo**:
  - `10 s` → `10.000` tramas → $\sigma_{\text{rel}} = 1,00\%$
  - `60 s` → `60.000` tramas → $\sigma_{\text{rel}} = 0,41\%$
  - `300 s` → `300.000` tramas → $\sigma_{\text{rel}} = 0,18\%$
  - `1200 s` → `1.200.000` tramas → $\sigma_{\text{rel}} = 0,09\%$
  - **Límites reales:** deriva de ganancia por temperatura ($1/f$) y rotación terrestre (`15°/hora` = `0,25°/min`).
- **`--interval`:** No cambia el espectro final integrado; solo define cada cuántos segundos se guarda una fila del *waterfall* y un punto de `total_power_series`.
- **`--batch-frames` (default `64`):** Tamaño de lectura por lote de pipe USB (`64 × 2048` muestras ≈ `256 KiB` ≈ `64 ms`). Solo optimización de CPU/E-S en la Raspberry Pi.

### H. Corrección de oscilador (`--ppm` / `-p`)
`1 ppm` = $10^{-6}$ de error relativo de frecuencia. Regla rápida universal para cualquier línea espectral:

$$\Delta v = c \cdot 10^{-6} \approx \mathbf{0,30\text{ km/s por cada ppm}}$$

Un dongle barato de `50 ppm` tiene `15 km/s` de error (`71 kHz` en 1420 MHz). El **RTL-SDR Blog V4** trae TCXO de `~1 ppm` (`~0,3 km/s`), por lo que `--ppm 0` ya es excelente.

### I. Figura de ruido (NF) y fórmula de Friis
Relación entre figura de ruido ($\text{NF}$ en dB) y temperatura equivalente de ruido ($T_e$ en Kelvin):

$$T_e = 290\text{ K} \cdot \left(10^{\text{NF}/10} - 1\right)$$

- `Nooelec SAWbird+ H1` (`~0,8 dB NF`, `~40 dB` ganancia): **`~59 K`**.
- `RTL-SDR Blog V4` solo (`~4,5 dB NF`): **`~527 K`**.
- **Fórmula en cascada de Friis** (con factores lineales $F = 10^{\text{NF}/10}$ y $G = 10^{G_{\text{dB}}/10}$):
  $$F_{\text{total}} = F_1 + \frac{F_2 - 1}{G_1} + \frac{F_3 - 1}{G_1 G_2} + \cdots$$
  Poner el LNA pegado a la bocina hace que el ruido del cable y del SDR se dividan por `10.000` (`40 dB`).

---

## 3. Diagnósticos guardados en `metadata.json`

- **`effective_integration_s`:** Tiempo real de tramas completas procesadas. Si es menor que `requested_duration_s`, hubo corte temprano o pérdida de muestras USB.
- **`clip_fraction`:** Fracción de muestras en `0` o `255`. Objetivo `< 0,0001` (`0,01%`); arriba de `0,001` (`0,1%`), bajar `--gain`.
- **`radiometer_sigma_rel`:** Ruido ideal teórico $1 / \sqrt{\text{frame\_count}}$. Si la dispersión real de la línea base coincide con este número, la estación está **limitada por ruido térmico** (estado óptimo).

---

## 4. Resumen rápido

| Si aumentás... | Efecto en la medición |
| :--- | :--- |
| `--duration` (4×) | **2× menos ruido** ($\sqrt{4}$), hasta que limite la deriva térmica o la rotación terrestre. |
| `--fft-size` (2×) | **2× mejor resolución en frecuencia/velocidad**, `1,41×` más ruido por canal (recuperable suavizando offline). |
| `--sample-rate` (2×) | **2× más ancho de banda y disco**, mejor SNR en continuo ($\sqrt{2}\times$), más exposición a RFI. Mantener `≤ 2,4 MSPS`. |
| `--gain` | Mejora sensibilidad **hasta** saturar el ADC (`clip_fraction`) o el mezclador analógico. |
| `--window` (`rect → hann → blackman`) | Rechaza mucho mejor la RFI lateral a costa de ensanchar un poco los canales (`1,0 → 1,5 → 1,73`). |
| `--interval` | Solo cambia la resolución temporal del *waterfall* y de la potencia total. |

---

**Lección anterior:** [01 — RF y Radioastronomía](01_rf_y_radioastronomia.md) | **Siguiente lección:** [03 — ¿Qué es I/Q?](03_iq_explicacion_simple.md)
