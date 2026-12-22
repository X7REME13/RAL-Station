# Lección 04 — Tipos de gráficos en SDR y radioastronomía

A partir de los datos `(I, Q)` tenemos cuatro magnitudes posibles: **tiempo ($t$)**, **frecuencia ($f$)**, **potencia ($P$ o dB)** y las **coordenadas crudas `(I, Q)`**. Cada gráfico simplemente elige dos para los ejes `X` e `Y` (y a veces una tercera con **color**).

---

## Parte A — Gráficos crudos (antes de la FFT: salud del hardware)

### 1. Forma de onda en el tiempo (`I` y `Q` vs. Tiempo)
- **Eje X:** Tiempo (microsegundos / milisegundos).
- **Eje Y:** Amplitud (`-1` a `+1`), con dos curvas superpuestas (`I` y `Q`).
- **Qué revela:**
  - **Saturación (*clipping*):** picos cortados planos en `+1` o `-1` (bajar `--gain`).
  - **Ráfagas rápidas:** radar, rayos, chispas eléctricas o un púlsar brillante.

### 2. Constelación (`Q` vs. `I`)
- **Eje X:** `I` (`-1` a `+1`) — **Eje Y:** `Q` (`-1` a `+1`).
- **Intuición:** Es mirar el tirabuzón 3D exactamente de frente, como un reloj.
- **Qué revela:**
  - **Ruido cósmico sano:** una nube circular difusa centrada en `(0, 0)`.
  - **Offset DC:** la nube está corrida del centro (lo corrige `remove_dc`).
  - **Clipping del ADC:** el círculo se aplasta formando un **cuadrado** pegado a las paredes `±1`.
  - **Satélites digitales (ej. banda Ku):** puntos agrupados en 2 o 4 esquinas (BPSK / QPSK).

---

## Parte B — Gráficos en frecuencia y tiempo (generados por [`plot_spectrum.py`](../../sdr_capture/plot_spectrum.py))

Antes de graficar, la FFT divide el flujo en tramas de `2048` pares `(I, Q)`, aplica la ventana `hann`, ordena frecuencias negativas (`-Δf`) a la izquierda y positivas (`+Δf`) a la derecha (`fftshift`), eleva al cuadrado para obtener potencia lineal y promedia miles de tramas.

### 3. Espectro integrado / PSD (`Potencia [dB]` vs. `Frecuencia [MHz]`)
- **Dónde está:** Panel 1 de `plot_spectrum.py` sin `--baseline-dir`.
- **Qué se ve:**
  - Un arco suave a lo ancho = la forma natural del filtro pasabanda del receptor.
  - Agujas finitas y muy altas = **RFI** humana de banda angosta (portadoras de radio, relojes electrónicos).
  - Un lomito ancho y suave cerca de la línea roja punteada (`1420,406 MHz`) = **hidrógeno neutro (H I) de la Vía Láctea**.

### 4. Espectro calibrado ON/OFF y exceso espectral
- **Dónde está:** Paneles 1 y 2 de `plot_spectrum.py` al pasar `--baseline-dir`.
- **Qué muestra:**
  - Panel 1: $10 \log_{10}(P_{\text{ON}} / P_{\text{OFF}})$ en dB.
  - Panel 2: $(P_{\text{ON}} - P_{\text{OFF}}) / P_{\text{OFF}}$ (exceso relativo).
- **Por qué es indispensable:** Cancela la curva del filtro del `SAWbird+ H1` y del sintonizador. La línea base se aplana en `0`, haciendo que incluso un aumento de `+2%` por hidrógeno galáctico resalte claramente. En análisis científico suele convertirse el eje X de `MHz` a **velocidad Doppler (`km/s`)**.

### 5. *Waterfall* / Espectro dinámico (`Frecuencia` vs. `Tiempo`, `Color` = Potencia)
- **Dónde está:** Panel 3 de `plot_spectrum.py`.
- **Eje X:** Frecuencia (`MHz`) — **Eje Y:** fila de sub-integración (cada `--interval` segundos).
- **Qué se ve (vista 3D en una sola imagen):**
  - **Línea vertical brillante continua:** interferencia local fija.
  - **Destello horizontal corto:** RFI transitoria (avión, celular, fuente conmutada) — muestra exactamente qué segundos se contaminaron.
  - **Línea diagonal curva:** satélite pasando por arriba (corrimiento Doppler en vivo).
  - **Resplandor vertical suave que aumenta y baja en horas:** la Vía Láctea cruzando el haz de la antena.

### 6. Serie de potencia total / *Drift Scan* (`Potencia total` vs. `Tiempo`)
- **Dónde está:** Panel 4 de `plot_spectrum.py` (calculado con la media de $I^2 + Q^2$).
- **Qué hace:** Suma toda la energía del ancho de banda ignorando el detalle en frecuencia (funciona como un fotómetro).
- **Para qué sirve:**
  - **Barridos solares en banda Ku (`ku_if`):** apuntar el plato un poco adelante del Sol y dejarlo quieto; al cruzar el haz dibuja una **campana gaussiana** limpia.
  - **Calibración caliente/fría (cielo vs. suelo/árboles):** medir la temperatura real de ruido del sistema.
  - **Estabilidad:** detectar derivas de ganancia del LNA o SDR por cambios de temperatura.

---

## Parte C — Mapas científicos (combinando muchas observaciones)

### 7. Mapa de cielo 2D en radio
- **Eje X:** Ascensión Recta — **Eje Y:** Declinación — **Color:** Brillo en Kelvin. Es literalmente una fotografía del cielo en ondas de radio.

### 8. Diagrama galáctico longitud–velocidad ($l\text{–}v$)
- **Eje X:** Velocidad Doppler (`km/s`) — **Eje Y:** Longitud galáctica (`0°–360°`) — **Color:** Intensidad H I.
- Al apilar espectros calibrados alrededor de la Vía Láctea aparecen curvas continuas que dibujan los **brazos espirales de nuestra galaxia**.

---

## Guía rápida: qué gráfico mirar según la pregunta

| Pregunta | Gráfico ideal |
| :--- | :--- |
| ¿Está saturando el SDR? | Forma de onda / Constelación (`I` vs `Q`) y `clip_fraction` |
| ¿Qué emisoras o RFI hay en la banda? | Espectro integrado (PSD) |
| ¿El pico estuvo todo el tiempo o duró 5 segundos? | *Waterfall* (espectro dinámico) |
| ¿Detectamos hidrógeno de la Vía Láctea limpio? | Espectro calibrado ON/OFF (y exceso relativo) |
| ¿Cruzó el Sol el haz del plato DirecTV? | Serie de potencia total (*drift scan*) |

---

**Lección anterior:** [03 — ¿Qué es I/Q?](03_iq_explicacion_simple.md) | **Siguiente lección:** [05 — Cadena RF: Antenas, LNA, LNB y Bias-Tee](05_cadena_rf_antenas_lna_biastee.md)
