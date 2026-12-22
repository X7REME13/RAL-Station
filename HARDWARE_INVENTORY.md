# Inventario de Hardware — RadioAstroLocuras (RAL)

Catálogo de equipamiento de la estación para **RadioAstroLocuras (RAL)**, grupo de radioastronomía dentro de **ASARAMAS**, organizado para la próxima inicialización del repositorio.

---

## Receptor y adquisición

| Equipo | Especificaciones / Interfaz | Estado / Notas |
| --- | --- | --- |
| **RTL-SDR Blog V4** | Entrada RF SMA, Bias-Tee interno de ~4,5 V controlable por software | Receptor SDR principal |
| **Dongle USB DTV / DVB-T** | Receptor SDR genérico (a confirmar chipset RTL2832U y sintonizador; sin Bias-Tee interno) | Receptor secundario para pruebas de banco y validación de software |
| **Raspberry Pi 4** | Computadora de placa única (SBC) | Adquisición, procesamiento de señales y control de estación |

---

## Amplificadores de bajo ruido (LNA) y LNBs

| Equipo | Frecuencia / Tipo | Cant. | Estado / Notas |
| --- | --- | --- | --- |
| **Nooelec SAWbird+ H1** | LNA con filtro SAW centrado en 1420 MHz (línea de 21 cm de hidrógeno neutro / H I) | 1 | Confirmar si el "LNA Nooelec" mencionado de forma genérica es esta misma unidad o un segundo LNA aparte. |
| **LNB Legacy Twin de DirecTV** | Banda Ku, doble salida independiente (uno azul y uno gris) | 2 | Requiere alimentación de 13 V / 18 V DC (conmutación de polarización). |

---

## Antenas

| Antena | Banda / Sintonía | Cant. | Estado / Notas |
| --- | --- | --- | --- |
| **Helicoidal axial** | 10 vueltas, calibrada ~600 MHz | 1 | Confirmar si tiene chapita de adaptación de impedancia en el punto de alimentación. |
| **Bocina (horn)** | 1420 MHz (hidrógeno neutro, H I) | 1 | Antena/alimentador principal para observaciones en 21 cm. |
| **Parabólica de grilla** | ~5 m de diámetro | 1 | Actualmente desarmada y guardada en el sótano. |
| **Platos de DirecTV** | Platos parabólicos offset para banda Ku | 2 | Compatibles con los LNBs Legacy Twin o reutilizables para otras pruebas. |
| **Monopolo telescópico recto** | De un solo brazo (extensible) | 1 | Recepción general y pruebas. |

---

## RF, alimentación y conexiones

| Elemento | Detalles | Estado / Notas |
| --- | --- | --- |
| **Splitter satelital 2-way** | Divisor RF de 2 salidas (satelital / conector F) | Verificar qué puertos tienen paso de corriente continua (`DC-pass`) antes de alimentar LNBs a través de él. |
| **Bias-Tee externo** | Inyección de 13 V / 18 V DC para alimentar LNBs satelitales | **CRÍTICO DE SEGURIDAD:** Medir 0 V DC en el puerto `RF` (hacia el receptor) con un tester antes de conectar el RTL-SDR Blog V4. |
| **Cables coaxiales varios** | Coaxiales surtidos | Pendiente relevar tipos (ej. RG-6, RG-58, LMR-400), longitudes y conectores. |
| **Adaptadores RF** | SMA macho a F, BNC y SO-239 (UHF hembra) | Permite interconectar el SDR con equipamiento satelital y de radioafición. |

---

## Notas técnicas y de seguridad RF

- **Protección con Bias-Tee externo (13/18 V):** Internamente, el puerto `RF` (lado receptor) está aislado mediante un capacitor de bloqueo de DC en serie, mientras que el puerto `RF+DC` (lado antena/LNB) inyecta los 13 V / 18 V DC a través de una bobina choque de RF (*RF choke*). Medir siempre con un tester que haya `0 V DC` en el puerto `RF` antes de conectar el RTL-SDR Blog V4 para confirmar la orientación correcta de los puertos y la integridad del capacitor. Además, mantener **apagado** el Bias-Tee interno (~4,5 V por software) del RTL-SDR siempre que haya un Bias-Tee externo en la línea.
- **Alimentación del SAWbird+ H1:** Funciona con **3–5 V DC** (por su puerto micro-USB o mediante el Bias-Tee interno de ~4,5 V del RTL-SDR Blog V4). **Nunca** aplicar los 13 V / 18 V del Bias-Tee de los LNBs al SAWbird+ H1.
- **Impedancias 50 Ω vs. 75 Ω:** Los componentes satelitales (conectores F, LNBs Legacy Twin, splitter satelital, coax RG-6) trabajan en 75 Ω, mientras que el RTL-SDR y los conectores SMA / BNC (variantes de 50 Ω) / SO-239 apuntan a 50 Ω. En recepción pura, esa desadaptación produce un `VSWR = 1.5:1` (`|Γ| = 0.2`), equivalente a apenas ~0,18 dB de pérdida por desadaptación, lo cual es aceptable para pruebas iniciales.

---

## Lista de verificaciones pendientes

- [ ] Confirmar si el "LNA Nooelec" mencionado de forma genérica es la misma unidad `SAWbird+ H1` o un LNA adicional.
- [ ] Revisar si la antena helicoidal axial de 10 vueltas (~600 MHz) tiene chapita de adaptación en el punto de alimentación.
- [ ] Probar con un tester el puerto `RF` del Bias-Tee externo (13/18 V) para verificar aislamiento de `0 V DC` antes de conectar el RTL-SDR Blog V4.
- [ ] Relevar modelos/impedancias, longitudes y género de conectores de los cables coaxiales disponibles.
- [ ] Inspeccionar las piezas estructurales y el soporte del alimentador de la parabólica de grilla (~5 m) guardada en el sótano.
- [ ] Identificar VID:PID y sintonizador del dongle DTV conectado con `lsusb` y `rtl_test -t`.
