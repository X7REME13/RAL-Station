# Lecciones de Radioastronomía y SDR — RadioAstroLocuras (RAL)

Material de estudio en español con todas las explicaciones, analogías intuitivas, fórmulas y parámetros técnicos vistos para la estación **RAL-Station (ASARAMAS)**. Cada lección conecta la teoría física con el equipamiento real de [`HARDWARE_INVENTORY.md`](../../HARDWARE_INVENTORY.md) y el código de [`sdr_capture/`](../../sdr_capture/).

---

## Índice de lecciones

| # | Lección | Temas principales |
| :---: | :--- | :--- |
| **01** | [RF y Radioastronomía](01_rf_y_radioastronomia.md) | Ondas electromagnéticas, longitud de onda ($\lambda$), antenas, ancho de haz, impedancia (50 Ω vs 75 Ω), decibeles, ruido térmico ($k_B T B$), ventana de radio, emisión continua vs línea espectral, ecuación del radiómetro y calibración ON/OFF. |
| **02** | [El SDR y todos sus parámetros](02_sdr_y_parametros.md) | Qué es un SDR, cadena interna del RTL-SDR Blog V4 (`R828D` → `RTL2832U` → `dsp.py`), análisis en detalle de cada parámetro (frecuencia central, *sample rate*, ADC 8 bits, *clipping*, ganancia, tamaño FFT, ventanas, duración, intervalo, `ppm`, *Bias-Tee*, figura de ruido) y diagnósticos de `metadata.json`. |
| **03** | [¿Qué es I/Q? (Explicación intuitiva y técnica)](03_iq_explicacion_simple.md) | Analogía del reloj, por qué una sola medición falla, analogía de la hamaca y el tirabuzón 3D (por qué **no** es un espacio 4D), desfase respecto a nuestra frecuencia elegida, números complejos (`I + jQ`), ventaja del I/Q digital en el RTL2832U y formato `raw_iq.cu8`. |
| **04** | [Tipos de gráficos en SDR y radioastronomía](04_tipos_de_graficos.md) | Forma de onda en el tiempo, constelación `Q vs I`, espectro integrado (PSD), espectro calibrado ON/OFF y exceso espectral, *waterfall* (espectro dinámico), serie de potencia total (*drift scan*), mapa de cielo 2D y diagrama galáctico longitud–velocidad ($l\text{–}v$). |
| **05** | [Cadena RF: Antenas, LNA, LNB y Bias-Tee](05_cadena_rf_antenas_lna_biastee.md) | Regla de oro del primer amplificador, las 5 antenas del inventario (monopolo, bocina 1420 MHz, helicoidal ~600 MHz, plato DirecTV y parabólica de grilla ~5 m), diferencias entre LNA (`SAWbird+ H1`) y LNB (`Legacy Twin`), y funcionamiento + seguridad del *Bias-Tee*. |
| **06** | [Experimento: Hidrógeno Neutro H I en 21 cm](06_experimento_hi_1420.md) | Física de la transición de espín (`1420,405751 MHz`), efecto Doppler y brazos espirales, presupuesto de relación señal-ruido (SNR) real de la estación, guía paso a paso con comandos `sdr_capture`, errores típicos de campo y próximos niveles (24 h, curva de rotación y plato de 5 m). |

---

## Orden de lectura recomendado

1. Si recién arrancás desde cero, leé en orden del **01 al 06**.
2. Si querés refrescar rápido cómo leer las salidas de [`plot_spectrum.py`](../../sdr_capture/plot_spectrum.py), ir directo a la **04**.
3. Si ya estás por salir a observar la Vía Láctea con la bocina de 21 cm, usá la **06** como *checklist* operativo junto con [`CAPTURA_SDR.md`](../CAPTURA_SDR.md).

---

## Documentación relacionada en el repositorio

- [`README.md`](../../README.md) — Descripción general e inicio rápido del repositorio.
- [`HARDWARE_INVENTORY.md`](../../HARDWARE_INVENTORY.md) — Inventario completo de antenas, LNA, LNBs, SDR y notas de seguridad RF.
- [`docs/CAPTURA_SDR.md`](../CAPTURA_SDR.md) — Instalación de drivers `rtl-sdr-blog`, disco externo USB y ejemplos de captura.
- [`sdr_capture/presets.py`](../../sdr_capture/presets.py) — Presets configurados (`bench_fm`, `rfi_600`, `hi_1420`, `ku_if`).
