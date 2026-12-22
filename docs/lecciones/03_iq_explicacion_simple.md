# Lección 03 — ¿Qué es I/Q? (De la intuición simple a la matemática)

**I/Q** significa **In-phase ($I$, en fase)** y **Quadrature ($Q$, en cuadratura)**. Es una forma de representar una onda de radio usando **dos números por muestra en lugar de uno**, lo que permite distinguir señales **por encima** de nuestra frecuencia central de señales **por debajo** de ella.

---

## 1. La intuición más simple: el reloj en la pared

Imaginá un reloj con **una sola aguja** girando una vuelta por segundo:

- **Largo de la aguja** = qué tan **fuerte** es la señal.
- **Velocidad de giro** = qué tan **lejos** está su frecuencia de nuestra frecuencia central.
- **Sentido de giro:**
  - **Antihorario** (al revés del reloj) = frecuencia **más alta** (`+Δf`).
  - **Horario** (normal) = frecuencia **más baja** (`-Δf`).

### Por qué una sola medición falla
Si solo podés anotar **un número**: *"¿qué tan a la derecha o izquierda está la punta?"* (`+1` derecha, `0` centro, `-1` izquierda):

- Giro **antihorario** (3 → 12 → 9 → 6): `+1, 0, -1, 0`
- Giro **horario** (3 → 6 → 9 → 12): `+1, 0, -1, 0`

**Las dos listas son idénticas.** Con un solo eje no podés saber para qué lado gira (y cuando vale `0`, tampoco sabés si desapareció la señal o si la aguja está apuntando a las 12).

### La solución: medir dos coordenadas (`I` y `Q`)
- **`I`** = posición **horizontal** (`X`, derecha/izquierda).
- **`Q`** = posición **vertical** (`Y`, arriba/abajo, a 90° = un cuarto de vuelta = *"quadrature"*).

| Instante | Antihorario (**más alta**: 3 → 12 → 9 → 6) | Horario (**más baja**: 3 → 6 → 9 → 12) |
| :---: | :---: | :---: |
| `0,00 s` | `I = +1`, `Q = 0` (derecha) | `I = +1`, `Q = 0` (derecha) |
| `0,25 s` | `I = 0`, **`Q = +1` (arriba)** | `I = 0`, **`Q = -1` (abajo)** |
| `0,50 s` | `I = -1`, `Q = 0` (izquierda) | `I = -1`, `Q = 0` (izquierda) |
| `0,75 s` | `I = 0`, **`Q = -1` (abajo)** | `I = 0`, **`Q = +1` (arriba)** |

Ahora es imposible confundirlas: si después de `I = +1` la `Q` sube, gira antihorario (`+Δf`); si baja, gira horario (`-Δf`).

---

## 2. ¿La radiofrecuencia vive en un espacio 4D? ¡No!

Es normal preguntarse eso al escuchar hablar de `I`, `Q`, espacio y tiempo. La separación real es mucho más simple:

1. **En el aire (antes de la antena):** La onda electromagnética viaja por el **espacio 3D normal a lo largo del tiempo**, como la luz visible.
2. **En el cable coaxial (después de la antena):** ¡Ya no hay 3D! Hay un solo conductor con **un único voltaje** subiendo y bajando en el tiempo (una onda **1D**, igual que el audio hacia un parlante).
3. **La analogía de la hamaca:** Si ves **una sola foto** de una hamaca en el punto medio (`0`), no sabés si va hacia adelante o hacia atrás. Si sacás **dos fotos** —una *ahora* (`I`) y otra *un cuarto de tiempo después* (`Q`)—, sabés instantáneamente la dirección.
4. **La mejor imagen mental: un tirabuzón 3D (no 4D):**
   - Izquierda / Derecha = `I`
   - Arriba / Abajo = `Q`
   - Eje hacia adelante = **Tiempo**
   - Señal más fuerte = resorte más ancho.
   - Mayor diferencia de frecuencia = espiras más apretadas.
   - Arriba o abajo de nuestra frecuencia = gira en un sentido o en el otro.

> **Nota extra:** En el espacio real, las ondas con **polarización circular** (como las que reciben nuestra helicoidal de 600 MHz y los LNB de DirecTV) sí trazan físicamente un tirabuzón 3D en el aire. Pero no hay que confundir **polarización** (forma de la onda en el aire) con **I/Q** (el truco interno de dos muestras del SDR sobre el voltaje 1D del cable).

---

## 3. La idea clave: ¡gira porque se desfasa respecto a NUESTRA frecuencia!

Imaginá que nuestra frecuencia central elegida ($f_c$) es una **cámara girando en una pista circular** a la velocidad exacta de `1420,0 MHz`. Desde el punto de vista de esa cámara:

- **Una señal en `1420,0 MHz` (igual a la nuestra):** corre a la par → se ve **quieta** (`0 Hz`).
- **Una señal en `1420,1 MHz` (`+0,1 MHz` más rápida):** nos adelanta `100.000` vueltas por segundo → su fase se corre hacia adelante → la flecha `(I, Q)` gira **antihorario (`+`)**.
- **Una señal en `1419,9 MHz` (`-0,1 MHz` más lenta):** se queda atrás `100.000` vueltas por segundo → su fase se atrasa → la flecha `(I, Q)` gira **horario (`-`)**.

En resumen:
- **Velocidad de rotación** = distancia en frecuencia ($\Delta f = f_{\text{señal}} - f_{\text{elegida}}$).
- **Sentido de rotación** = si la señal está **por encima (`+`)** o **por debajo (`-`)** de nuestra frecuencia.

---

## 4. Por qué el software usa números complejos y cómo se ve en `raw_iq.cu8`

En DSP empaquetamos el par `(I, Q)` en un número complejo (usando $j = \sqrt{-1}$):

$$z[n] = I[n] + j\,Q[n] = A\,e^{j(\Delta\omega\, n T_s + \phi)}$$

No hay nada físico "imaginario": $j$ es simplemente la etiqueta matemática que significa **"en el eje vertical Q a 90°"**. Esto da tres ventajas enormes:

1. **Ancho de banda completo ($B = f_s$):** distingue $[-f_s/2,\; +f_s/2]$ sin plegamiento de imagen (*image folding*).
2. **Potencia instantánea suave:** $|z[n]|^2 = I[n]^2 + Q[n]^2 = A^2$ (la misma cuenta de [`dsp.py`](../../sdr_capture/dsp.py)).
3. **I/Q digital exacto en el RTL-SDR Blog V4:** el `R828D` baja la señal a una sola IF analógica, la digitaliza el ADC de 8 bits y el `RTL2832U` hace la separación `I/Q` en **digital**, evitando el desbalance analógico clásico.

### Cómo se guardan los bytes en `raw_iq.cu8`
```text
Índice de byte:   0     1     2     3     4     5   ...
Canal:           I[0]  Q[0]  I[1]  Q[1]  I[2]  Q[2] ...
Ejemplo uint8:   140   115   132   128   121   136  ...
```

La función `cu8_to_complex()` en [`sdr_capture/dsp.py`](../../sdr_capture/dsp.py) convierte cada par usando `127,5` como cero:
- Bytes pares (`scaled[0::2]`) → parte real (`I`)
- Bytes impares (`scaled[1::2]`) → parte imaginaria (`Q`)
- Ejemplo `(140, 115)` → `(140 - 127,5)/127,5 = +0,098` y `(115 - 127,5)/127,5 = -0,098` → `z[0] = 0,098 - 0,098j`.

Guardar `raw_iq.cu8` con `--save-iq` conserva la forma de onda compleja completa para reprocesarla offline con otro tamaño de FFT o ventana sin volver a observar el cielo.

---

**Lección anterior:** [02 — El SDR y todos sus parámetros](02_sdr_y_parametros.md) | **Siguiente lección:** [04 — Tipos de gráficos](04_tipos_de_graficos.md)
