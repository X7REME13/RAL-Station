# Procedimiento de calibración de la chapita de adaptación (610 MHz)

Guía práctica en 4 fases para encontrar y confirmar la mejor posición de la **chapita de adaptación de impedancia** en la antena helicoidal axial de 10 vueltas (**sin necesidad de tener un emisor propio**).

---

## Fundamento rápido

- Una helicoidal en modo axial presenta una impedancia nativa cercana a $R \approx 140 \cdot (C/\lambda) \approx 140\,\Omega$.
- Conectada directo a un coax/SDR de $50\,\Omega$, la desadaptación da $\text{VSWR} \approx 2{,}8{:}1$ (~`1,0 dB` de pérdida).
- La **chapita de adaptación** (lámina conductora sobre el reflector en el arranque de la hélice) actúa como transformador hacia $50\,\Omega$. **Mejor adaptación = mayor potencia transferida = mayor `Δ dB`.**

## Preparación previa (1 minuto)

- Conectar la helicoidal **directo** al RTL-SDR Blog V4 (sin `SAWbird+ H1` y sin Bias-Tee).
- Conectar el SDR **directo** al puerto USB de la Raspberry Pi (evitar extensores USB dudosos).
- Verificar `lsusb` (`0bda:2838`) y `vcgencmd get_throttled` → `throttled=0x0`.
- Dejar calentar el SDR ~`5 min` a la sombra.
- Fijar la antena en un trípode o soporte estable y **no moverla** durante toda la Fase 3.

---

## Fase 1 — Buscar un canal de referencia estable (1 min)

Barrer por debajo de `610 MHz` para ubicar un canal digital TDA / TV UHF estable (una meseta ancha y pareja en la cascada, no pulsos intermitentes):

```bash
./experiments/610mhz_helix/scripts/sweep_wideband.py --start-mhz 550 --end-mhz 620 --gain 20
```

Anotar una frecuencia fija (ejemplo: **`599 MHz`**).

---

## Fase 2 — Fijar una ganancia manual segura (30 s)

Abrir el monitor en vivo en esa frecuencia:

```bash
./ral monitor rfi_600 --freq-mhz 599 --gain 20 --rpi-health
```

- Confirmar en pantalla: **`SDR: OK`**, **`RPi: OK`** y **`ADC: OK (< 0,1%)`**.
- Si aparece `SATURADO!`, bajar ganancia con `↓` + `Enter` hasta eliminar el clipping.
- **Anotar ese valor exacto de ganancia** y no cambiarlo durante toda la Fase 3 (nunca usar `auto`).

---

## Fase 3 — Barrido grueso de posiciones (`tune_matching_tab.py`)

```bash
./experiments/610mhz_helix/scripts/tune_matching_tab.py \
  --freq-mhz 599 \
  --gain 20 \
  --duration 15 \
  --metric median
```

1. **Pasada #1:** escribir `baseline` (sin chapita o posición inicial) y **alejarse 1–2 m** de la antena durante los `15 s` para que el cuerpo no desafine la medición.
2. **Cambiar UNA sola variable por vez** (separación/altura respecto al reflector, largo o ángulo).
3. **Pasadas #2, #3, #4…:** usar etiquetas claras (por ejemplo `sep_2mm`, `sep_5mm`, `sep_10mm`).
4. Al terminar, presionar `Enter` en una línea vacía (o escribir `done`).
5. Revisar la tabla ordenada y el gráfico **`matching_tab_comparison.png`** guardado dentro de `test_out/<TIMESTAMP>_matching_tab_sweep/`.
6. Elegir las **2 mejores posiciones** (`winner_1` y `winner_2`).

---

## Fase 4 — Confirmación final en `610 MHz` (Cielo frío vs. Suelo tibio)

Validar las 2 mejores posiciones exactamente en `610 MHz` usando el contraste térmico real (**cielo frío `OFF` vs. suelo/árboles `ON ~290 K`**). En `ON / OFF` el ruido interno del SDR se cancela.

Correr una vez para `baseline`, una para `winner_1` y una para `winner_2`, manteniendo la **misma ganancia manual fija**:

```bash
GAIN=30 DURATION=30 ./experiments/610mhz_helix/scripts/02_sky_vs_ground.sh
```

Luego comparar las sesiones `*_onoff/` lado a lado:

```bash
./experiments/610mhz_helix/scripts/compare_matching_tab.py \
  test_out/<BASELINE_onoff> \
  test_out/<WINNER1_onoff> \
  test_out/<WINNER2_onoff> \
  --labels baseline winner_1 winner_2
```

- **Posición ganadora:** la que obtenga el **mayor exceso positivo de banda ancha (`Median dB` / `Δ dB`)** entre suelo (`ON`) y cielo frío (`OFF`).
- Como la mejora esperada entre sin adaptar (`~1,0 dB` de pérdida) y bien adaptado es sutil (`~0,3–0,9 dB`), conviene mantener `DURATION=30` (o `60`) y `--metric median`.
- Una vez elegida, **fijar mecánicamente** la chapita (soldadura, tornillo o cinta) para que no se mueva con el viento el sábado.

---

## Registro de resultado

- [ ] Frecuencia de referencia usada (Fase 1–3): `________ MHz`
- [ ] Ganancia manual fija (Fase 3): `____ dB` | (Fase 4): `____ dB`
- [ ] Geometría ganadora de la chapita (separación / largo / ángulo): `________________________`
- [ ] Ganancia obtenida vs. `baseline` en Fase 3: `+____ dB`
- [ ] Exceso cielo vs. suelo en `610 MHz` (Fase 4): `+____ dB` (`+____%`)
- [ ] Carpetas de respaldo:
  - Fase 3 (`matching_tab_sweep`): `________________________`
  - Fase 4 (`compare_matching_tab`): `________________________`
