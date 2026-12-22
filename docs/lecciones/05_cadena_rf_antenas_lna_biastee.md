# Lección 05 — Cadena RF: Antenas, LNA, LNB y Bias-Tee

Todo lo que ocurre **antes** del conector SMA del RTL-SDR determina la sensibilidad real del radiotelescopio:

```text
Onda del cielo ──► Antena ──► LNA o LNB ──► Coaxial + Bias-Tee ──► RTL-SDR Blog V4
                  (captura)   (amplifica     (baja la RF y          (digitaliza a
                               y filtra)      sube la DC)            muestras I/Q)
```

> **Regla de oro:** Lo que se pierde o contamina **antes del primer amplificador** no se recupera nunca. Por eso el LNA o LNB siempre se monta lo más cerca posible de la antena.

---

## 1. Las 5 antenas de RAL-Station

Una antena funciona como un **embudo** para ondas de radio: no crea energía, pero una antena más grande/direccional (**mayor ganancia**) junta energía de un área mayor y la concentra en un parche de cielo más chico (**haz más angosto**).

### 1. Monopolo telescópico (`bench_fm` @ `100 MHz`)
- Varilla recta (~1/4 de longitud de onda, ~75 cm para FM).
- **Patrón:** omnidireccional (baja ganancia).
- **Uso:** validar el SDR y la Raspberry Pi con radios FM locales. No sirve para astronomía porque capta el suelo caliente (`~300 K`) y toda la RFI alrededor.

### 2. Bocina (*horn*) de `1420 MHz` (`hi_1420`, $\lambda = 21,1\text{ cm}$)
- Embudo metálico que guía la onda hasta una sonda de ~1/4 de onda (`~5,3 cm`) en la guía de onda.
- **Ventajas para primer hidrógeno neutro:**
  - Sus paredes metálicas bloquean el ruido térmico del suelo (**bajo *ground spillover***).
  - Haz medio-ancho (`~25°–40°`): no necesita seguimiento motorizado; se deja apuntada y la rotación terrestre hace pasar la Vía Láctea por el haz.

### 3. Helicoidal axial de 10 vueltas (`rfi_600` @ `~600 MHz`, $\lambda \approx 50\text{ cm}$)
- Espiral de alambre donde cada vuelta mide ~1 longitud de onda (`~50 cm`). Genera un haz direccional hacia el frente (`~12–14 dBi`).
- **Superpoder:** recibe naturalmente **polarización circular**.
- **Nota técnica sobre la chapita de adaptación:** una helicoidal tiene impedancia natural de `~140 Ω`, no `50 Ω`. La chapita metálica en el primer cuarto de vuelta actúa como transformador de impedancia para adaptarla al coaxial de `50 Ω` (pendiente de verificar en [`HARDWARE_INVENTORY.md`](../../HARDWARE_INVENTORY.md)).

### 4. Plato offset de DirecTV (`ku_if` @ `~11–12 GHz`, $\lambda \approx 2,5\text{ cm}$)
- Espejo parabólico metálico que concentra la señal sobre el LNB.
- **Por qué es *offset* (descentrado):** para que el LNB y su brazo queden fuera del camino principal y no proyecten sombra sobre el espejo.
- **Haz angosto (`~2°–3°`):** ideal para apuntar al **Sol** o a **satélites geoestacionarios**.

### 5. Parabólica de grilla de `~5 m` (guardada en el sótano)
- Misma óptica parabólica pero con **`~20 m²`** de área colectora.
- **Por qué de malla/grilla:** para una onda de `21,1 cm`, cualquier agujero menor a `~λ/10` (`< 2 cm`) se comporta como un espejo sólido, pero deja pasar el viento.
- **Salto científico:** en `1420 MHz` baja el haz de `~35°` (bocina) a **`~3°`** y multiplica decenas de veces la señal recolectada.

---

## 2. Diferencia entre LNA y LNB

| Característica | **LNA** (`Nooelec SAWbird+ H1`) | **LNB** (`DirecTV Legacy Twin`) |
| :--- | :--- | :--- |
| **Nombre completo** | Amplificador de bajo ruido (+ filtro SAW) | *Low-Noise **Block Downconverter*** |
| **¿Cambia la frecuencia?** | **No.** Entra `1420 MHz` → sale `1420 MHz`. | **Sí.** Baja `~11–12 GHz` a `950–2150 MHz` para que el RTL-SDR (límite `~1,76 GHz`) pueda sintonizarlo. |
| **Qué tiene adentro** | Amplificador silencioso (`~0,8 dB NF`, `~40 dB` ganancia) + filtro SAW muy angosto que rechaza FM/LTE/Wi-Fi. | Alimentador bocina + LNA de banda Ku + oscilador local (~10 GHz) + mezclador + amplificador IF. |
| **Alimentación DC** | **`3–5 V DC`** (por micro-USB **o** por *Bias-Tee* interno `~4,5 V` del RTL-SDR). | **`13 V` o `18 V DC`** mediante *Bias-Tee* externo. El cambio `13 V / 18 V` conmuta la polarización dentro del LNB. |

---

## 3. Cómo funciona un *Bias-Tee* (RF baja y DC sube por el mismo cable)

Usa solo **dos componentes pasivos** con comportamientos opuestos:

```text
               RF + DC (hacia Antena / LNA / LNB)
                            │
              ┌─────────────┴─────────────┐
              │                           │
        [ Capacitor ]               [ Inductor / Choke ]
        (bloquea DC,                (pasa DC,
         deja pasar RF)              bloquea RF)
              │                           │
        Solo RF (0 V DC)            Fuente DC externa
        al RTL-SDR V4               (4,5 V o 13/18 V)
```

- **Capacitor (lado SDR):** pared total para corriente continua (`0 Hz`), autopista libre para RF. Protege la entrada del RTL-SDR.
- **Inductor / choque RF (lado fuente):** autopista para corriente continua, pared total para RF. Evita que la señal cósmica se fugue hacia la fuente de alimentación.

> **Seguridad crítica (de [`HARDWARE_INVENTORY.md`](../../HARDWARE_INVENTORY.md)):**
> - **Nunca** aplicar los `13/18 V` del *Bias-Tee* de LNB al `SAWbird+ H1` (máximo `5 V`).
> - Medir **siempre `0 V DC`** con tester en el puerto `RF` del *Bias-Tee* externo antes de conectar el RTL-SDR Blog V4.
> - En el preset `ku_if`, el software bloquea automáticamente el *Bias-Tee* interno del SDR.

---

**Lección anterior:** [04 — Tipos de gráficos](04_tipos_de_graficos.md) | **Siguiente lección:** [06 — Experimento: Hidrógeno Neutro H I en 21 cm](06_experimento_hi_1420.md)
