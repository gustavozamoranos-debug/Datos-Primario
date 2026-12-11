# Chancador primario 110-CR-001: análisis histórico y reglas en la web

Este documento conecta el análisis histórico (proyecto de Claude «Predictive sloth») con la web en tiempo real.
Cualquier sesión que tenga este repositorio conectado (por ejemplo, el proyecto «Sloth project») puede partir de aquí.

## Datos usados

- PI del chancador primario, enero 2023 a diciembre 2026 (48 meses, 41 tags), promediado por minuto.
- Detenciones consolidadas 2023-2026 del 110-CR-001 (hasta el 03-11-2026).
- Estándares: DGM-GO-SOCHA-STD-015 (detección de inchancable), STD-017 (operación), STD-019 (ajuste de setting),
  STD-020 (despeje de carga) y el estándar de trabamiento del poste con carga (feb-2025).

## Hallazgos que se llevaron a reglas

| Tema | Hallazgo histórico | Regla en la web (`primario_eventos.py`) |
|---|---|---|
| Firma de atollo | El alimentador 120-FE-001 baja desde ~30 min antes (75 → 57 → 32 → 9 %); la presión de balance cae de 196 a 176 PSI. En esperas de CAEX el alimentador se mantiene en 72-78 %. | Detención «con firma de atollo» si venía con carga y el alimentador bajó ≥ 25 puntos (30-15 min antes vs últimos 5 min). Aviso «posible atollo en curso» si el promedio de 5 min del alimentador cae > 20 puntos bajo su mediana de 60 min con carga. |
| Predicción de atollos | AUC 0,79 a 30 min, 0,52 a 24 h. Sin datos de la mina no hay predicción útil. | Solo aviso temprano (caída del alimentador), no pronóstico. |
| Poste colgado | PIT017 < 140 PSI detenido: 14 % de los atollos registrados como falla, 7 % de los puentes, 2 % de las esperas de CAEX. | Alarma crítica «Trabamiento del poste». |
| Despeje STD-020/015 | PIT017 mínima detenido entre 130 y 165 PSI en 80-93 % de los eventos. | Cumple si la presión baja a ≤ 165 PSI antes de partir (detenciones con carga de 2 min o más). |
| Compresión 400-600 PSI / altas corrientes | Nunca se registró PIT017 ≥ 400 ni un promedio horario de corriente > 100 % en 2023-2026. | Se evalúan igual (límite 600 PSI, STD-017 > 10 peaks/h), pero no hay casos históricos de referencia. |
| Partidas fallidas | 2 o más partidas por detención: 4-9 % en atollos, 24 % en otras fallas, 1 % en esperas de CAEX. | Marchas de menos de 2 min se juntan con la detención y se cuentan como partidas fallidas. |
| Impacto en el equipo | Tras cualquier partida el aceite de retorno sube ~2 °C y la vibración B ~3,8 mA en 1 h, igual en atollos y esperas de CAEX. | Se muestra el cambio tras cada partida, sin umbral. |
| Daño acumulado | El número de atollos previos no se relaciona con las fallas mecánicas (razón 0,79 a 30 días). | No suma al riesgo mecánico. |
| Riesgo mecánico | Modelo a 7 días AUC 0,66; variables principales TIT015A y nivel del TK. | Indicador indicativo: mediana de la última hora frente a p01/p99 de la línea base de 365 días (`primario_linea_base.json`), más la diferencia TIT015B − TIT028A. |
| TIT015A | Bad Input en ene-jun 2024, jul 2025-ene 2026 y may-jun 2026; fija en 45,0 °C desde jul 2026 (confirmado por Gustavo). | Se excluye del riesgo y se avisa como señal fija o Bad Input. |
| Restricción en alta presión | Antes del evento de poste, araña y bujes (may-jun 2026) PIT020 subió de 36,6 a 41,1 y FIT020 bajó a 153 (base 2023-sep 2025: 29-33 y 159-168). Un solo caso, sin falsas alarmas mensuales en 2023-sep 2025. | Vigilancia: mediana de 30 días de PIT020 (resúmenes horarios) > 15 % sobre su mediana de 12 meses y FIT020 > 5 % bajo la suya. |
| RTD del motor | Oct-2026: T1 marcó 128-141 °C y quedó en 200 mientras las demás estaban en 63-81 °C. | Vigilancia: RTD a más de 30 °C de la mediana de las demás o saturada en 200 = sensor dudoso. |
| Aceite de retorno | Máximo diario de TIT028A sobre 49 °C coincidió con las fallas por alta temperatura de retorno (normal 46-48 °C). | Vigilancia: máximo de las 12 h sobre 49 °C. |
| Presión con carga | Mediana histórica con carga 213 PSI, sobre el rango 170-210 del estándar. | Se informa el % de tiempo en rango, sin alarma. |
| Posición del poste | Depende del ciclo de ajuste de setting (STD-019) y del desgaste; no anticipa el atollo. | Se detecta la secuencia de ajuste +10/−9 y se revisa que sea sin detener el equipo y con la cámara vacía. |

## Cómo actualizar

- Línea base: `python scripts/linea_base_primario.py ruta/pi_1min.parquet` (requiere pandas y pyarrow; no corre en Render).
- Umbrales: constantes al inicio de `primario_eventos.py`.
- Endpoint: `GET /api/primario`. Las alarmas (`primario_*`) también salen en `GET /api/alarmas_inteligentes`.
