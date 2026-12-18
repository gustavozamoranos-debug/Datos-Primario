# Chancadores secundarios 140-CR-002/003/004: análisis 2023-2026 y reglas en la web

## Datos usados

- PI, promedios de 1 minuto, enero 2023 a diciembre 2026.
- Registro de detenciones 2023 a 02-11-2026: 656 fallas propias (Fuera de Servicio No Programado), ~1.035 h.
- Enero de 2024: PI no entrega de 21:00 a 23:00 del 28-01-2024 (error -11169, registro dañado).

## Hallazgos

| Tema | Resultado | En la web |
|---|---|---|
| Filtro de lubricación | 150 detenciones (separadas por más de 12 h), 105 en CR003. El equipo para cerca de 450 kPa. La alarma por tendencia ya anticipaba 145 de 150, con 14-21 h de mediana, pero en las 3 h previas a la detención solo estaba visible 49-64 % del tiempo. | El aviso se mantiene con mediana de 30 min ≥ 250 kPa aunque no haya tendencia: visible 78-85 %. Casi no agrega avisos. |
| UPH (CR003 y CR004) | 6 o más partidas en 12 h, operando y sin ajuste de setting: 29 episodios, 12 con falla de UPH antes de 4 días. Anticipa 12 de 32 fallas: la mayoría no se avisa así. | El texto de «Activación anormal de UPH» lo indica desde 6. |
| Conteo total de partidas de UPH | 10 o más en 12 h contando ajustes de setting: solo 13-21 % termina en falla. | No se usa: muchas falsas alarmas. |
| Presión de lubricación | A igual carga (60-75 %) y temperatura de aceite, la mediana bajó 15 % en CR003 y 17 % en CR004 entre 2023 y 2026, con recuperación parcial desde julio-agosto de 2026. | Sin regla. |
| CR002, buje de excéntrica | TT007 pasó de ~50 °C (fines de 2023) a ~60 °C (nov-dic 2026). | Sin regla. |
| Bujes sep-2026 (CR002) y main frame liners dic-2025 (CR004) | Sin señal previa clara en estos sensores. | — |

Límites: terciarios no analizados (siguen con la regla de tendencia); CR002 sin corriente de UPH en la web, porque el
tag `140_CH2_L1:CR00201_AI` tiene un espacio al final en PI y la carga no lo encuentra.
