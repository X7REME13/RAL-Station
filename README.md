# RAL-Station — RadioAstroLocuras (ASARAMAS)

Software, configuración y documentación de estación para los proyectos de radioastronomía de **RadioAstroLocuras (RAL)** dentro de **ASARAMAS**.

## Estructura del repositorio

```text
RAL-Station/
├── README.md                 # Descripción general e inicio rápido
├── HARDWARE_INVENTORY.md     # Inventario completo de antenas, LNA, LNBs, SDR y RF
├── ral                       # Lanzador rápido en consola (./ral monitor, capture, calibrate, plot)
├── requirements.txt          # Dependencias Python (numpy y matplotlib)
├── docs/
│   ├── CAPTURA_SDR.md        # Guía detallada de instalación, disco externo y captura
│   └── lecciones/            # Lecciones de radioastronomía, SDR, I/Q, RF e H I (01–06)
├── experiments/
│   └── 610mhz_helix/         # Guía y scripts paso a paso para pruebas en 610 MHz
└── sdr_capture/
    ├── __init__.py
    ├── presets.py            # Presets configurados para el hardware de la estación
    ├── dsp.py                # Conversión cu8, FFT/PSD lineal y generador sintético
    ├── capture.py            # CLI de captura e integración en tiempo real
    ├── calibrate.py          # Calibración guiada ON/OFF (posición o cambio de frecuencia)
    ├── monitor.py            # Monitor en vivo por consola (curses) para verificar salud RF
    └── plot_spectrum.py      # Graficado offline de espectro, waterfall y calibración ON/OFF
```

## Inicio rápido

### 1. Crear entorno Python e instalar dependencias (y habilitar `./ral`)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
chmod +x ral
```

> El lanzador `./ral` detecta y usa `.venv` automáticamente sin tener que activar el entorno cada vez (también funciona con `python3 ral ...`).

### 2. Listar presets disponibles

```bash
./ral presets
```

### 3. Prueba rápida sin hardware (`sim`)

Abre el monitor en vivo con datos sintéticos (incluye una línea de hidrógeno simulada en `1420,406 MHz`):

```bash
./ral sim
```

O probá una captura integrada offline en disco:

```bash
./ral capture hi_1420 --duration 5 --interval 1 --simulate --output-dir test_out
```

### 4. Monitor en vivo por consola con el SDR

Ideal para verificar por SSH con flechas (`↑↓` ganancia, `←→` frecuencia) si el dongle responde, si hay saturación del ADC o subtensión en la Raspberry Pi:

```bash
./ral monitor dtv_test
./ral monitor bench_fm --rpi-health
```

### 5. Primera captura real en disco externo

```bash
./ral capture bench_fm \
  --output-dir /mnt/ral-data/captures \
  --require-mount \
  --antenna "Monopolo telescópico"
```

### 6. Graficar una observación

```bash
./ral plot test_out/<CARPETA_OBSERVACION>
```

### 7. Calibración guiada ON/OFF (`calibrate`)

Prueba rápida simulada sin hardware (cielo frío `OFF` + señal H I `ON`):

```bash
./ral calibrate hi_1420 --simulate --auto --duration 5 --output-dir test_out
```

En campo (usando siempre **ganancia manual fija**, sin `auto`), por conmutación de posición o por cambio de frecuencia (`--freq-switch-mhz`):

```bash
./ral calibrate hi_1420 --gain 30 --duration 120 --output-dir /mnt/ral-data/captures --require-mount
./ral calibrate hi_1420 --gain 30 --freq-switch-mhz 2.0 --duration 120 --auto --output-dir /mnt/ral-data/captures --require-mount
```

## Documentación adicional

- [Inventario de Hardware](HARDWARE_INVENTORY.md)
- [Guía de Captura SDR y Procesamiento Espectral](docs/CAPTURA_SDR.md)
- [Lecciones de Radioastronomía y SDR](docs/lecciones/README.md)
- [Experimentos y Scripts de Campo](experiments/README.md)
