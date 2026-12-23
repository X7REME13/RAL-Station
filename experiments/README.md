# Experimentos — RAL-Station (RadioAstroLocuras / ASARAMAS)

Carpeta con guías operativas paso a paso y scripts reproducibles para preparar, validar y ejecutar los experimentos de radioastronomía de **RadioAstroLocuras (RAL)**.

## Experimentos disponibles

| Carpeta | Frecuencia | Antena / Cadena RF | Objetivo |
| --- | --- | --- | --- |
| [`610mhz_helix/`](610mhz_helix/README.md) | `610 MHz` (banda protegida `608–614 MHz`) | Helicoidal axial 10 vueltas → RTL-SDR Blog V4 (sin LNA `SAWbird+ H1`, sin Bias-Tee) | Pruebas de banco/campo, barrido de RFI, verificación cielo vs. suelo y línea base previa al experimento del sábado. |

## Convención de scripts

- Todos los scripts se pueden ejecutar desde cualquier directorio (resuelven automáticamente la raíz del repositorio y llaman a `./ral`, que a su vez activa `.venv` si existe).
- Aceptan variables de entorno opcionales (`FREQ_MHZ`, `GAIN`, `DURATION`, `INTERVAL`, `OUTPUT_DIR`) y reenvían cualquier bandera adicional a `./ral` (por ejemplo `--simulate`, `--device 1`, `--require-mount`).
- Por defecto guardan los resultados en `test_out/` (ignorado por Git). Para guardar en un disco externo USB, pasar `OUTPUT_DIR=/mnt/ral-data/captures` junto con `--require-mount`.
