# Guía de Captura SDR y Procesamiento Espectral

Documentación operativa del módulo [`sdr_capture`](../sdr_capture/) para el receptor **RTL-SDR Blog V4** conectado a una **Raspberry Pi 4**, con guardado directo en un **disco externo USB** para cuidar la tarjeta microSD del sistema.

---

## 1. Prerrequisitos en Raspberry Pi 4

### Drivers específicos para RTL-SDR Blog V4

El **RTL-SDR Blog V4** incorpora un conversor elevador interno (*upconverter*) para HF y un esquema distinto de pines para el *Bias-Tee* respecto de dongles genéricos, por lo que requiere la rama oficial de `librtlsdr` de RTL-SDR Blog (`rtlsdrblog/rtl-sdr-blog`), no el paquete estándar viejo de Debian/Raspberry Pi OS.

1. Instalar herramientas de compilación y librerías USB:

```bash
sudo apt update
sudo apt install -y git cmake build-essential libusb-1.0-0-dev pkg-config
```

2. Deshabilitar el módulo de kernel de TV digital (`dvb_usb_rtl28xxu`) que toma control del dongle al enchufarlo:

```bash
echo "blacklist dvb_usb_rtl28xxu" | sudo tee /etc/modprobe.d/blacklist-rtlsdr.conf
```

3. Compilar e instalar `rtl-sdr-blog` desde fuente:

```bash
git clone https://github.com/rtlsdrblog/rtl-sdr-blog.git
cd rtl-sdr-blog
mkdir build && cd build
cmake ../ -DINSTALL_UDEV_RULES=ON
make -j4
sudo make install
sudo ldconfig
```

4. Reiniciar la Raspberry Pi 4 y verificar que `rtl_test -t` detecte el **RTL-SDR Blog V4** sin errores de permisos ni pérdidas de muestras.

### Notas prácticas de hardware en Raspberry Pi 4

- **Alimentación:** Usar fuente oficial de **5 V / 3 A**. Si el disco externo es un HDD mecánico USB o si se alimenta un LNA por *Bias-Tee*, conviene usar un **hub USB con alimentación propia** para evitar caídas de tensión (*undervoltage*).
- **Interferencia USB 3.0:** Los puertos y cables USB 3.0 generan ruido de banda ancha. Si el disco externo va en un puerto USB 3.0 (azul), conviene conectar el RTL-SDR Blog V4 en un puerto USB 2.0 (negro) mediante un cable corto apantallado o con ferrita para alejarlo físicamente del disco y de la placa.

---

## 2. Configuración del disco externo USB

Escribir muestras I/Q crudas a `2,048 MSPS` consume **~4,1 MB/s (~14,7 GB por hora)** y desgasta rápidamente la tarjeta microSD. Incluso en modo de espectro integrado (que solo guarda kilobytes/megabytes), almacenar todas las campañas en un disco externo mantiene limpio el sistema operativo.

1. Identificar el `UUID` y formato de la partición del disco externo:

```bash
lsblk -f
```

2. Crear el punto de montaje y agregar una entrada segura en `/etc/fstab` con `nofail` (para que la Raspberry Pi arranque normalmente si el disco no está enchufado):

```text
UUID=XXXX-XXXX  /mnt/ral-data  ext4  defaults,noatime,nofail,x-systemd.device-timeout=5  0  2
```

3. Crear la carpeta de capturas con permisos de tu usuario y definir la variable de entorno `RAL_DATA_DIR`:

```bash
sudo mkdir -p /mnt/ral-data/captures
sudo chown -R $USER:$USER /mnt/ral-data/captures
export RAL_DATA_DIR=/mnt/ral-data/captures
```

4. Usar siempre la bandera `--require-mount`: el script compara el identificador de dispositivo (`st_dev`) del directorio destino contra `/` y **aborta antes de escribir** si el disco externo no está montado, evitando llenar accidentalmente la microSD.

---

## 3. Presets de la estación

| Preset | Frecuencia central | Tasa de muestreo | FFT | Ganancia | Duración / Intervalo | Bias-Tee interno | Cadena de hardware prevista |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `bench_fm` | `100,000 MHz` | `2,048 MSPS` | `2048` | `20,0 dB` | `10 s` / `2 s` | Permitido | Monopolo telescópico → RTL-SDR Blog V4 |
| `dtv_test` | `100,000 MHz` | `1,024 MSPS` | `1024` | `auto` | `15 s` / `2 s` | **Bloqueado** *(sin hardware)* | Dongle USB DTV / DVB-T genérico (RTL2832U) → antena de prueba |
| `rfi_600` | `600,000 MHz` | `2,048 MSPS` | `2048` | `30,0 dB` | `30 s` / `5 s` | Permitido | Helicoidal axial 10 vueltas (~600 MHz) → RTL-SDR Blog V4 |
| `hi_1420` | `1420,405751 MHz` | `2,048 MSPS` | `2048` | `40,0 dB` | `300 s` / `10 s` | Permitido | Bocina 1420 MHz → Nooelec SAWbird+ H1 → RTL-SDR Blog V4 |
| `ku_if` | `1200,000 MHz` | `2,048 MSPS` | `2048` | `30,0 dB` | `60 s` / `5 s` | **Bloqueado** | Plato DirecTV → LNB Legacy Twin → Bias-Tee externo 13/18 V → RTL-SDR Blog V4 |

Cualquier parámetro del preset (`--freq-mhz`, `--sample-rate`, `--fft-size`, `--gain`, `--duration`, `--interval`) puede sobreescribirse por línea de comandos.

---

## 4. Monitor en vivo por consola (`./ral monitor`)

Para comprobar rápidamente por terminal o SSH que toda la cadena funciona (nivel de piso de ruido, picos de RFI, saturación del ADC y estabilidad de potencia total) sin abrir un entorno gráfico ni instalar librerías extra, usar el monitor en vivo en español con sintonía por flechas:

```bash
# Prueba sin hardware (datos sintéticos)
./ral sim

# Monitoreo con dongle DTV o con el RTL-SDR Blog V4 + barra ampliada de voltaje/temp RPi
./ral monitor dtv_test
./ral monitor bench_fm --rpi-health
```

*(Si no ejecutaste `chmod +x ral` todavía, podés correr `python3 ral monitor ...` o `python3 -m sdr_capture.monitor ...`.)*

### Indicadores de salud en pantalla

- **Espectro en tiempo real (`▁▂▃▄▅▆▇█`):** Muestra la PSD en dB con marca vertical `┆` y etiqueta `^HI(1420.41)` cuando `1420,406 MHz` cae dentro de la banda.
- **Cascada en vivo / *Waterfall* (`· ░ ▒ ▓ █`):** Muestra la evolución temporal fila por fila (lo más reciente arriba, alineado columna a columna con el eje MHz). Usa 5 niveles de color (azul → cian → verde → amarillo → rojo) y se alterna con `W` entre vista `Mixta` (espectro + cascada), `Cascada` y `Espectro`.
- **`ADC: OK / ALTO / SATURADO!`:** Porcentaje de muestras tocando los topes de 8 bits (`0` o `255`). Si supera `0,1%` (`SATURADO!`), bajar ganancia con `↓` para evitar distorsión por intermodulación.
- **`RPi: OK / SUBTENSION! / SUBT. PREVIA`:** Monitorea en segundo plano `vcgencmd get_throttled` (y fallback `raspberrypi-hwmon` / zona térmica) cada 2 s. `SUBTENSION!` (`bit 0x1`) indica subtensión activa (`< 4,63 V`); `SUBT. PREVIA` (`bit 0x10000`) indica que ocurrió desde el arranque. Presionar `H` para abrir o cerrar la barra ampliada con el código hexadecimal y temperatura del SoC.
- **`CAL: ON/OFF` / `CAL: LISTA`:** Cuando hay una referencia `OFF` capturada con `C` (o precargada con `--baseline-dir`), el espectro muestra la razón `ON / OFF` en dB alrededor de `0 dB`, la fila de métricas informa el exceso porcentual máximo (`Exc: +...%`) y la cascada normaliza cada fila contra esa línea base.
- **`Pico` / `Piso` / `SNR` / `... ms`:** Pico máximo, piso mediano, relación señal-ruido en dB (o exceso calibrado) y tiempo de renderizado del gráfico en milisegundos.
- **`Pot. [▁▂▃▄▅▆▇█]`:** Tendencia reciente de potencia total en el dominio temporal (útil al mover la antena o verificar deriva térmica).

### Controles por teclado

Los cambios de sintonía (`↑`/`↓`, `←`/`→`, `F`, `G`, `P`, `T`, `K`, `X`) quedan en borrador en la barra `Pendiente:` sin congelar el gráfico ni reiniciar el SDR hasta confirmar con **`Enter` (`APLICAR`)** (o descartarlos con **`Esc` (`Deshacer`)**). Al confirmar, el monitor reinicia `rtl_sdr` de forma limpia y reinicia los acumuladores de integración. Si solo se cambia la frecuencia central, la referencia `OFF` capturada con `C` se conserva para permitir conmutación de frecuencia en vivo.

| Tecla | Acción |
| --- | --- |
| `↑` / `↓` | Sube o baja la ganancia en pasos de `5,0 dB` (pasa de `auto` a manual). |
| `←` / `→` | Desplaza la frecuencia central hacia abajo o arriba en pasos de medio ancho de banda (`fs / 2`). |
| `F` | Ingresa una nueva frecuencia central en MHz (`Esc` cancela sin detener el gráfico). |
| `G` | Ingresa la ganancia exacta en dB o `auto`. |
| `P` | Cicla los presets de estación (`bench_fm`, `dtv_test`, `hi_1420`, `ku_if`, `rfi_600`) desactivando Bias-Tee por seguridad si el preset lo prohíbe. |
| `Enter` / `A` | **APLICAR:** aplica todos los cambios pendientes y reinicia `rtl_sdr` (o reconecta si el flujo cerró). |
| `Esc` / `U` | **Deshacer:** descarta los cambios pendientes y vuelve a la configuración activa. |
| `C` | **Calibración en vivo:** guarda el espectro actual (o integrado en `INTEGRAR`) como referencia `OFF` de cielo frío, activa la vista calibrada `ON/OFF` y reinicia acumuladores para el paso `ON` (requiere ganancia manual fija). |
| `B` | Alterna entre vista calibrada `ON/OFF` y espectro crudo conservando en memoria la referencia `OFF`. |
| `W` | Alterna la vista del gráfico: `Mixta` (espectro + cascada) → `Cascada` → `Espectro`. |
| `M` | Alterna entre modo `EN VIVO` (promedio exponencial rápido) e `INTEGRAR` (promedio lineal acumulado para señales débiles como H I). |
| `R` | Reinicia los acumuladores, cascada e historial de potencia (conserva la referencia `OFF` si está cargada). |
| `S` | Guarda una captura instantánea (`spectrum.csv`, `observation.npz`, `metadata.json`, y `calibrated_spectrum.csv` si la calibración está activa) en `--output-dir` (respeta `--require-mount`). |
| `?` | Abre la ventana de ayuda organizada por categoría (una tecla por fila; desplazable con `↑↓` en pantallas angostas). |
| `Espacio` | Pausa o reanuda la vista sin detener la lectura de `rtl_sdr` (evita llenar buffers USB). |
| `D` | Activa o desactiva en vivo la resta de componente DC central. |
| `H` | Muestra u oculta la barra ampliada de voltaje y temperatura de la Raspberry Pi (`throttled=0x...`). |
| `T` | Edita la tasa de muestreo en Hz o abreviada (ej. `1.024M` o `2.048M`). |
| `K` | Ajusta la corrección de oscilador en `ppm` (`-500` a `500`). |
| `X` | Cicla el tamaño de FFT (`512` → `1024` → `2048` → `4096`). |
| `Q` | Cierra `rtl_sdr` de forma limpia y sale del monitor. |

---

## 5. Ejemplos de uso

### Prueba rápida con dongle DTV / DVB-T (`dtv_test`)

Para validar que el sistema detecta y captura desde un dongle DVB-T/DTV genérico conectado por USB:

```bash
# 1. Confirmar dispositivo USB (ej. Realtek 0bda:2838 / 0bda:2832) y sintonizador
lsusb
rtl_test -t

# 2. Abrir el monitor en vivo (usar -d 1 si también está conectado el RTL-SDR Blog V4)
python3 -m sdr_capture.monitor --preset dtv_test

# 3. Guardar una captura rápida de verificación
python3 -m sdr_capture.capture --preset dtv_test --output-dir test_out
```

Si la frecuencia aparece corrida respecto a una emisora FM conocida (los dongles DTV sin TCXO suelen derivar decenas de ppm), corregir con `--ppm <valor>`. Si `rtl_test` informa `usb_claim_interface error -6`, verificar que `dvb_usb_rtl28xxu` esté en la lista negra de `/etc/modprobe.d/` y recargar o reiniciar.

### Prueba de humo offline (`--simulate`)

Genera ruido radiométrico sintético en formato `cu8` (incluyendo una línea H I gaussiana en `1420,406 MHz` cuando cae dentro de la banda):

```bash
python3 -m sdr_capture.capture --preset hi_1420 --duration 5 --interval 1 --simulate --output-dir test_out
```

### Prueba de banco en FM (`bench_fm`)

```bash
python3 -m sdr_capture.capture \
  --preset bench_fm \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Monopolo telescópico"
```

### Relevamiento alrededor de ~600 MHz (`rfi_600`)

```bash
python3 -m sdr_capture.capture \
  --preset rfi_600 \
  --duration 60 \
  --interval 5 \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Helicoidal axial 10 vueltas" \
  --notes "Prueba inicial de RFI y adaptación"
```

### Captura de hidrógeno neutro en 21 cm (`hi_1420`)

El **Nooelec SAWbird+ H1** funciona con **3–5 V DC**. Existen dos formas seguras de alimentarlo:

- **Opción A (alimentación por micro-USB 5 V al SAWbird+ H1):** No pasar `--bias-tee` en el comando.
- **Opción B (alimentación por coax desde el RTL-SDR Blog V4):** Pasar `--bias-tee` para activar los ~4,5 V internos del dongle (`-T`), conectando el RTL-SDR al puerto de salida del SAWbird+ H1 (nunca al puerto de entrada de la antena).

```bash
python3 -m sdr_capture.capture \
  --preset hi_1420 \
  --duration 600 \
  --interval 10 \
  --bias-tee \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Bocina 1420 MHz" \
  --lna "Nooelec SAWbird+ H1" \
  --label "zenit_on"
```

### Pruebas en banda Ku IF (`ku_if`) con LNB y Bias-Tee externo

> **ADVERTENCIA CRÍTICA DE SEGURIDAD:** Antes de conectar el RTL-SDR Blog V4 al Bias-Tee externo de 13/18 V, medir siempre `0 V DC` con un tester en el puerto `RF` (lado receptor). Mantener **apagado** el Bias-Tee interno del SDR (`ku_if` lo bloquea automáticamente salvo que se pase `--force-bias-tee`).

```bash
python3 -m sdr_capture.capture \
  --preset ku_if \
  --duration 60 \
  --interval 5 \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Plato DirecTV offset" \
  --lna "DirecTV Legacy Twin LNB (13V)" \
  --label "ku_prueba_13v"
```

### Guardar muestras I/Q crudas en el disco externo (`--save-iq`)

Para conservar además el flujo crudo `uint8` intercalado (`raw_iq.cu8`) y reprocesarlo offline con otra resolución FFT:

```bash
python3 -m sdr_capture.capture \
  --preset hi_1420 \
  --duration 120 \
  --save-iq \
  --output-dir /mnt/ral-data/captures \
  --require-mount
```

### Graficado y calibración ON / OFF (`plot_spectrum.py`)

Graficar una captura individual:

```bash
python3 -m sdr_capture.plot_spectrum /mnt/ral-data/captures/20261217_120000_hi_1420
```

Calibrar una observación *ON-source* dividiendo por un espectro de referencia *OFF-source* o carga fría (`--baseline-dir`) para eliminar la forma del filtro pasabanda del receptor (agregar `--freq-switched` si la referencia se tomó a distinta frecuencia central pero con el mismo `fs` y tamaño FFT):

```bash
python3 -m sdr_capture.plot_spectrum \
  /mnt/ral-data/captures/20261217_120000_zenit_on \
  --baseline-dir /mnt/ral-data/captures/20261217_121500_sky_off \
  --output /mnt/ral-data/captures/hi_calibrado.png
```

### Calibración guiada ON / OFF (`calibrate.py` / `./ral calibrate`)

Para cancelar la forma del filtro pasabanda $G(f)$ y medir exceso espectral real mediante $(P_{\text{ON}} - P_{\text{OFF}}) / P_{\text{OFF}}$, usar **siempre ganancia manual fija** (por ejemplo `--gain 30`; nunca `auto`, ya que el AGC cambia la ganancia entre `OFF` y `ON` e invalida la línea base).

1. **Prueba rápida simulada (`--simulate --auto`):**

```bash
./ral calibrate hi_1420 --simulate --auto --duration 5 --output-dir test_out
```

2. **Conmutación de posición (antena fija por turnos `OFF` cielo frío → `ON` fuente):**

```bash
./ral calibrate hi_1420 \
  --gain 30 \
  --off-duration 120 \
  --on-duration 120 \
  --bias-tee \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Bocina 1420 MHz" \
  --lna "Nooelec SAWbird+ H1"
```

3. **Conmutación de frecuencia (`--freq-switch-mhz`), sin mover la antena:**

Desplaza el SDR fuera de la línea (ej. `+2,0 MHz`) para tomar `OFF` manteniendo el mismo `sample_rate` y `fft_size`, y vuelve a `1420,406 MHz` para `ON`. Opcionalmente pasar `--t-ref <K>` para escalar el exceso a temperatura de antena aproximada $T_{\text{ant}} = T_{\text{ref}} \cdot (P_{\text{ON}} - P_{\text{OFF}}) / P_{\text{OFF}}$:

```bash
./ral calibrate hi_1420 \
  --gain 30 \
  --freq-switch-mhz 2.0 \
  --t-ref 120 \
  --duration 180 \
  --auto \
  --bias-tee \
  --output-dir /mnt/ral-data/captures \
  --require-mount
```

4. **Calibración en vivo dentro del monitor (`C`, `B`, o `--baseline-dir`):**

- En vivo con `./ral monitor hi_1420 --gain 30`, apuntar primero a cielo frío (o correr con `←`/`→` + `Enter` en modo conmutación de frecuencia), acumular unos segundos en `[M] Integrar`, presionar `[C]` para fijar la referencia `OFF`, apuntar o volver a `1420,406 MHz`, y observar el espectro y cascada ya divididos por `OFF`. Con `[B]` se alterna entre calibrado y crudo.
- También se puede cargar una captura `OFF` previa al abrir el monitor: `./ral monitor hi_1420 --gain 30 --baseline-dir <carpeta_off>`.

---

## 6. Archivos generados por observación

Cada corrida de `capture` crea una subcarpeta con marca temporal UTC (`YYYYMMDD_HHMMSSZ_<etiqueta>/`), y cada corrida de `calibrate` crea `YYYYMMDD_HHMMSSZ_<etiqueta>_onoff/` con subcarpetas `off/` y `on/` más los productos calibrados:

| Archivo | Contenido |
| --- | --- |
| `spectrum.csv` | Tabla de texto con columnas `freq_mhz`, `psd_linear` (potencia lineal promedio) y `psd_db` (`10 * log10`). |
| `observation.npz` | Archivo binario comprimido NumPy con `freqs_hz`, `psd_linear`, `psd_db`, `waterfall_linear`, `waterfall_timestamps` y `total_power_series`. |
| `metadata.json` | Metadatos completos en UTC: estación, preset, hardware, parámetros RF, cantidad de tramas FFT integradas (`frame_count`), fracción de saturación ADC (`clip_fraction`), tiempo efectivo y $\sigma_{\text{rel}} = 1 / \sqrt{\text{frame\_count}}$. |
| `raw_iq.cu8` | *(Opcional, solo con `--save-iq`)* Muestras crudas intercaladas `[I0, Q0, I1, Q1, ...]` en `uint8` sin signo (formato nativo de `rtl_sdr`). |
| `calibrated_spectrum.csv` | *(En `calibrate` o al presionar `[S]` calibrado en `monitor`)* Tabla con `freq_hz`, `freq_mhz`, `on_psd_linear`, `off_psd_linear`, `ratio_linear`, `calibrated_db`, `excess_linear` y opcionalmente `t_ant_k`. |
| `calibrated.npz` | *(En `calibrate`)* Archivo binario NumPy con los arreglos combinados `ON/OFF`. |
| `calibration_metadata.json` | *(En `calibrate`)* Metadatos de ambas fases (`off`, `on`), modo (`position_switched` / `freq_switched`), `t_ref_k` y resumen de pico calibrado. |
| `calibrated.png` | *(En `calibrate`, si `matplotlib` está instalado)* Gráfico automático con relación `ON/OFF [dB]`, exceso relativo (o `T_ant [K]`), cascada y serie temporal. |
