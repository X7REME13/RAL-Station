# Lección 01 — Fundamentos de Radiofrecuencia (RF) y Radioastronomía

Esta lección construye la base física necesaria antes de conectar antenas o interpretar espectros: qué es una onda de radio, cómo interactúa con nuestras antenas y cómo funciona la detección de señales cósmicas enterradas en ruido térmico.

---

## 1. Ondas electromagnéticas y longitud de onda ($\lambda$)

Las ondas de radio son **ondas electromagnéticas**: campos eléctricos y magnéticos acoplados que oscilan y viajan a la velocidad de la luz ($c \approx 2,998 \times 10^8\text{ m/s}$). Son de la misma naturaleza física que la luz visible, solo que con menor frecuencia ($f$) y mayor longitud de onda ($\lambda$):

$$\lambda = \frac{c}{f}$$

La longitud de onda define directamente el tamaño físico de nuestras antenas y platos:

| Banda en RAL-Station | Frecuencia ($f$) | Longitud de onda ($\lambda$) | Antena del inventario |
| :--- | :--- | :--- | :--- |
| FM comercial (`bench_fm`) | `100 MHz` | `~3,0 m` | Monopolo telescópico |
| Prueba UHF (`rfi_600`) | `600 MHz` | `~50 cm` | Helicoidal axial de 10 vueltas |
| Hidrógeno neutro H I (`hi_1420`) | `1420,406 MHz` | **`21,1 cm`** | Bocina 1420 MHz (y luego parabólica de grilla ~5 m) |
| Banda Ku satelital / solar (`ku_if`) | `~11–12 GHz` | `~2,5 cm` | Plato offset DirecTV + LNB Legacy Twin |

---

## 2. Antenas, ancho de haz, impedancia y decibeles

### Cómo recibe una señal una antena
El campo eléctrico de la onda incidente empuja y frena electrones libres dentro del metal de la antena, generando un voltaje alterno minúsculo en el punto de alimentación. En radioastronomía esos voltajes son extremadamente pequeños (del orden de nanovoltios a microvoltios).

### Ancho de haz (resolución angular)
Una bocina o un plato parabólico recoge energía preferentemente en una dirección (su *lóbulo principal*). Para un plato circular de diámetro $D$, el ancho de haz aproximado limitado por difracción (en radianes) es:

$$\theta \approx 1,22\,\frac{\lambda}{D}$$

- En `21 cm`, la **bocina** tiene un haz ancho (`~25°–40°`).
- La **parabólica de grilla de ~5 m** reduce el haz a **`~3°`** y multiplica enormemente el área colectora (que crece como $D^2$).

### Impedancia característica (`50 Ω` vs. `75 Ω`)
En frecuencias de radio, los cables coaxiales se comportan como **líneas de transmisión** con una impedancia característica $Z_0$ (relación entre onda de voltaje y onda de corriente). Cuando se conectan etapas con distinta impedancia (por ejemplo, equipo satelital de `75 Ω` —RG-6, LNB— con un RTL-SDR de `50 Ω`), parte de la onda se refleja.

Tal como figura en [`HARDWARE_INVENTORY.md`](../../HARDWARE_INVENTORY.md):

$$|\Gamma| = \frac{|75 - 50|}{75 + 50} = 0,2 \qquad (\text{VSWR} = 1,5:1)$$

En recepción pura, esa desadaptación equivale apenas a **`~0,18 dB`** de pérdida: totalmente aceptable para pruebas iniciales en banda Ku.

### ¿Por qué usamos decibeles (dB)?
Las potencias de RF abarcan más de 20 órdenes de magnitud, así que trabajamos en escala logarítmica:

$$G_{\text{dB}} = 10 \log_{10}\!\left(\frac{P_{\text{out}}}{P_{\text{in}}}\right)$$

- `+3 dB` ≈ **duplica** la potencia (`2×`).
- `+10 dB` = **multiplica por 10** la potencia (`10×`).
- `+40 dB` (como la ganancia del `Nooelec SAWbird+ H1`) = **multiplica por 10.000** la potencia (`10.000×`).

---

## 3. Ruido térmico ($k_B T B$) — La clave de la radioastronomía

Todo objeto físico por encima del cero absoluto (`0 K`) tiene electrones agitados que emiten ruido electromagnético aleatorio de banda ancha (**ruido térmico de Johnson–Nyquist**). En un ancho de banda $B$ (en Hz), la potencia de ruido entregada por una fuente adaptada a temperatura $T$ (en Kelvin) es:

$$P = k_B T B$$

donde $k_B \approx 1,38 \times 10^{-23}\text{ J/K}$ es la constante de Boltzmann. Como la potencia es directamente proporcional a $T$ para un ancho de banda fijo, en radioastronomía expresamos **tanto el ruido del receptor como el brillo de las fuentes cósmicas en Kelvin**: temperatura del sistema ($T_{\text{sys}}$) y temperatura de antena ($T_A$).

---

## 4. Cómo funciona la radioastronomía

### La ventana de radio
La luz visible es bloqueada por nubes, el brillo del día y el polvo interestelar que oculta el centro de la Vía Láctea. Las ondas de radio entre **`~15 MHz`** (límite inferior reflejado por la ionósfera terrestre) y **`~100+ GHz`** (absorción atmosférica por $\text{H}_2\text{O}$ y $\text{O}_2$) atraviesan la atmósfera y permiten observar **las 24 horas**.

### Dos tipos de emisión astronómica

1. **Emisión continua (banda ancha — suave en frecuencia):**
   - **Térmica (cuerpo negro / *bremsstrahlung*):** Cuerpos calientes como el Sol, la Luna (`~220 K`), planetas y regiones de gas ionizado (H II como la nebulosa de Orión).
   - **No térmica (sincrotrón):** Electrones relativistas girando en espiral alrededor de campos magnéticos cósmicos. Son más brillantes a bajas frecuencias. Ejemplos: remanentes de supernova (Vela, Casiopea A), galaxias activas (Centaurus A — objetivo estelar del hemisferio sur) y el fondo difuso de la Vía Láctea.

2. **Emisión de línea espectral (banda angosta — huella cuántica):**
   - **Línea de 21 cm del hidrógeno neutro (H I, `1420,405751 MHz`):** Cuando el espín del electrón pasa de paralelo a antiparalelo respecto al protón, emite un fotón a `1420,405751 MHz`.
   - **Desplazamiento Doppler:** Si una nube de gas se acerca o aleja con velocidad radial $v_r$, la frecuencia observada cambia:
     $$\frac{f_{\text{obs}} - f_0}{f_0} \approx -\frac{v_r}{c}$$
     Midiendo ese corrimiento a lo largo de distintas longitudes galácticas se reconstruye la **curva de rotación y los brazos espirales de la Vía Láctea**.

---

## 5. La ecuación del radiómetro: sacar señal del ruido

El flujo cósmico se mide en **Janskys** ($1\text{ Jy} = 10^{-26}\text{ W}\cdot\text{m}^{-2}\cdot\text{Hz}^{-1}$). Con equipo amateur, la línea H I de la Vía Láctea suele aportar entre `5` y `35 K` montada sobre `~110–150 K` de ruido del sistema ($T_{\text{sys}}$).

En una única trama FFT de `1 ms` la señal es invisible. La revelamos **integrando en el tiempo** ($\tau$). Como el ruido térmico fluctúa aleatoriamente y la señal cósmica tiene un valor medio constante, el ruido relativo baja según la **ecuación ideal del radiómetro**:

$$\Delta T_{\text{rms}} = \frac{T_{\text{sys}}}{\sqrt{\Delta f \cdot \tau}}$$

Dentro de un canal FFT de ancho $\Delta f = f_s / N$, cada trama dura $\tau_{\text{frame}} = N / f_s$, así que $\Delta f \cdot \tau_{\text{frame}} = 1$. Después de promediar $N_{\text{frames}}$ tramas independientes:

$$\sigma_{\text{rel}} = \frac{\Delta T_{\text{rms}}}{T_{\text{sys}}} = \frac{1}{\sqrt{N_{\text{frames}}}}$$

Este es exactamente el valor `radiometer_sigma_rel` que calcula [`sdr_capture/dsp.py`](../../sdr_capture/dsp.py). En una captura de `300 s` con `2,048 MSPS` y `FFT = 2048` se promedian `300.000` tramas, reduciendo el ruido en un factor $\sqrt{300.000} \approx 548\times$ ($\sigma_{\text{rel}} \approx 0,18\%$).

---

## 6. Calibración de respuesta pasabanda (ON / OFF)

Incluso tras 5 minutos de integración, el espectro crudo no es plano: dibuja la curva de respuesta $G(f)$ del filtro del `SAWbird+ H1` y del sintonizador `R828D`. Para eliminar esa forma instrumental se toma una observación **ON-source** (Vía Láctea) y una referencia **OFF-source** (cielo frío alejado del plano galáctico o una carga de `50 Ω`):

$$\frac{P_{\text{ON}}(f) - P_{\text{OFF}}(f)}{P_{\text{OFF}}(f)} = \frac{G(f)\,[T_{\text{sys}} + T_{\text{fuente}}(f)] - G(f)\,T_{\text{sys}}}{G(f)\,T_{\text{sys}}} = \frac{T_{\text{fuente}}(f)}{T_{\text{sys}}}$$

La curva del receptor $G(f)$ se cancela por completo. Eso mismo calcula la opción `--baseline-dir` en [`sdr_capture/plot_spectrum.py`](../../sdr_capture/plot_spectrum.py).

---

**Siguiente lección:** [02 — El SDR y todos sus parámetros](02_sdr_y_parametros.md)
