# Lección 06 — Experimento: Hidrógeno Neutro H I en 21 cm (`hi_1420`)

Este es el experimento científico principal de la estación: detectar la emisión cuántica de la **Vía Láctea** en **`1420,405751 MHz`** usando la bocina de 1420 MHz, el `Nooelec SAWbird+ H1` y el `RTL-SDR Blog V4`.

---

## 1. La física: ¿por qué brilla la Vía Láctea en `1420,405751 MHz`?

El espacio entre las estrellas está lleno de nubes frías de **hidrógeno atómico neutro (H I)** (un protón y un electrón).

- Tanto el protón como el electrón tienen momento magnético (**espín**).
- Pueden girar **paralelos** (mayor energía) o **antiparalelos** (menor energía).
- Al invertirse el espín del electrón de paralelo a antiparalelo, el átomo emite un fotón a:
  $$f_0 = 1420,405751\text{ MHz} \qquad (\lambda_0 = 21,1\text{ cm})$$

**Dos datos fascinantes:**
1. En un átomo aislado, este salto ocurre en promedio una vez cada **~11 millones de años**. Pero la galaxia tiene miles de millones de masas solares de hidrógeno (~$10^{67}$ átomos), así que emite un resplandor continuo detectable con equipo amateur.
2. El polvo interestelar bloquea la luz visible del centro galáctico; una onda de **`21,1 cm`** atraviesa ese polvo y también las nubes terrestres de día o de noche.

---

## 2. Brazos espirales y efecto Doppler

Como los distintos brazos espirales orbitan el centro galáctico a distintas velocidades proyectadas, la frecuencia observada se desplaza:

$$v_r \approx -c\,\frac{f_{\text{obs}} - f_0}{f_0}$$

- **Regla práctica:** en `1420,4 MHz`, cada **`4,74 kHz`** de desplazamiento equivale a **`1 km/s`** (`100 kHz ≈ 21 km/s`).
- **Pico a la derecha** de `1420,406 MHz` → gas **acercándose**.
- **Pico a la izquierda** → gas **alejándose**.
- **Varios picos/hombros en un mismo espectro** → la bocina atraviesa varios brazos espirales superpuestos en la misma línea de mira.

> **Ventaja desde el hemisferio sur (ASARAMAS):** el **Centro Galáctico (Sagitario)** y los brazos de **Carina, Crux y Norma** pasan altos sobre el horizonte, produciendo perfiles H I muy intensos y ricos en estructura.

---

## 3. Presupuesto real de señal-ruido (SNR) con nuestro equipo

Cadena: `Bocina 1420 MHz → Nooelec SAWbird+ H1 → RTL-SDR Blog V4`

1. **Temperatura total del sistema ($T_{\text{sys}}$):**
   - Fondo de cielo en 1420 MHz: `~8 K`
   - Ruido del suelo entrando por bordes (*spillover*): `~25 K`
   - Pérdida corta antes del LNA (`~0,3 dB`): `~20 K`
   - `Nooelec SAWbird+ H1` (`~0,8 dB NF`, `~40 dB` ganancia): `~59 K`
   - `RTL-SDR Blog V4` *después* del LNA de 40 dB: `< 0,1 K` (despreciable)
   - **Total: $T_{\text{sys}} \approx 110\text{–}130\text{ K}$**
2. **Señal esperada de la Vía Láctea ($T_A$):** típicamente **`15–40 K`** (`+12%` a `+35%` sobre el piso de ruido, es decir `+0,5` a `+1,3 dB`).
3. **Ruido del preset `hi_1420` (`300 s`, `2,048 MSPS`, `FFT = 2048`):**
   - `300.000` tramas → $\sigma_{\text{rel}} = 1 / \sqrt{300.000} \approx 0,183\%$ por canal de `1 kHz`.
   - En Kelvin: $\Delta T_{\text{rms}} = 120\text{ K} \times 0,00183 \approx \mathbf{0,22\text{ K}}$.
   - **Relación señal-ruido esperada:**
     $$\text{SNR} \approx \frac{20\text{ K}}{0,22\text{ K}} \approx \mathbf{90\sigma}\text{ por canal de 1 kHz}$$

Incluso una zona débil de `5 K` supera ampliamente los `20σ` en solo 5 minutos.

---

## 4. Guía operativa paso a paso

### Paso 1 — Armar la cadena (en orden)
```text
Bocina 1420 MHz ──► [coaxial más corto] ──► SAWbird+ H1 (IN → OUT) ──► [coaxial] ──► RTL-SDR V4 ──► RPi 4 (USB 2.0)
```
- Verificar las marcas **IN** (antena) y **OUT** (SDR) en el `SAWbird+ H1`.
- Alimentar el `SAWbird+ H1` de **una sola forma**: por micro-USB `5 V` (sin `--bias-tee`), **o** con `--bias-tee` desde el RTL-SDR V4 (sin micro-USB). Confirmar que encienda el LED.
- Conectar el SDR en un puerto **USB 2.0 (negro)** alejado de discos USB 3.0.

### Paso 2 — Chequeo rápido de ganancia y *clipping* (`30 s`)
Hacer una prueba corta con `--duration 30` y revisar `clip_fraction`:
- Objetivo: `0,0000%` (si supera `0,1%`, bajar `--gain` a `36,4`, `32,8` o `29,7`).
- **Truco profesional:** usar `--freq-mhz 1420.200` tanto en `ON` como en `OFF` para correr la pequeña muesca central de `remove_dc` a `206 kHz` del pico H I.

### Paso 3 — Captura de referencia `OFF` (`300 s`)
Usar exactamente los mismos `--freq-mhz`, `--sample-rate`, `--fft-size` y `--gain` que se usarán en `ON`:
- **Mejor opción:** cielo frío lejos del plano galáctico ($|b| > 45°$).
- **Alternativa:** carga adaptada de `50 Ω` en la entrada del LNA (o bocina apuntada a vegetación/suelo uniforme).

### Paso 4 — Captura `ON` hacia la Vía Láctea (`300–600 s`)
```bash
python3 -m sdr_capture.capture \
  --preset hi_1420 \
  --freq-mhz 1420.200 \
  --duration 300 \
  --interval 10 \
  --bias-tee \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Bocina 1420 MHz" \
  --lna "Nooelec SAWbird+ H1" \
  --label "milkyway_on"
```

### Paso 5 — Calibrar y graficar
```bash
python3 -m sdr_capture.plot_spectrum \
  /mnt/ral-data/captures/<CARPETA_ON> \
  --baseline-dir /mnt/ral-data/captures/<CARPETA_OFF>
```

**Cómo se ve un resultado exitoso:**
- En los paneles calibrados (`ON/OFF` y exceso relativo): línea base plana cerca de `0` con un **lomito ancho y suave (`50–250 kHz`)** —a menudo con 2 o 3 hombros— alrededor de `1420,406 MHz`.
- En el *waterfall*: banda pareja sin destellos fuertes de RFI transitoria.

---

## 5. Tres errores clásicos de campo

1. **Olvidar alimentar el `SAWbird+ H1`:** apagado funciona como un atenuador de `-30 dB` y el espectro sale plano y muerto. Verificar siempre el LED.
2. **Cambiar `--gain` entre `ON` y `OFF`:** desplaza verticalmente la curva calibrada. Mantener todos los parámetros RF idénticos entre ambas capturas.
3. **Confundir RFI angosta con hidrógeno:** la RFI terrestre suele ser una aguja fina (`1–15 kHz`). El hidrógeno galáctico real es **ancho y suave (`50–250 kHz`)**.

---

## 6. Cómo subir de nivel después de la primera detección

1. **Barrido de 24 horas (*drift scan*):** dejar la bocina mirando al cenit durante un día entero y ver cómo entra, brilla, cambia de velocidad y sale la Vía Láctea.
2. **Curva de rotación galáctica:** apuntar a varias longitudes galácticas, medir el corrimiento Doppler de cada pico y estimar la velocidad de rotación de la galaxia.
3. **Parabólica de grilla de `~5 m`:** reducir el haz de `~35°` a **`~3°`** para resolver brazos espirales con gran detalle.

---

**Lección anterior:** [05 — Cadena RF: Antenas, LNA, LNB y Bias-Tee](05_cadena_rf_antenas_lna_biastee.md) | **Volver al índice:** [Índice de lecciones](README.md)
