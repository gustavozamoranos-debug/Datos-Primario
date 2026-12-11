"""Chancador primario 110-CR-001: eventos, cumplimiento de estándares y riesgo mecánico (indicativo).

Se calcula sobre los datos crudos en memoria (últimas ~12 h de cada señal), junto con la calidad de señal
y las alarmas inteligentes. Origen: análisis histórico 2023-2026 del proyecto «Predictive sloth» (PI por
minuto + detenciones) y los estándares operacionales del primario entregados por Gustavo (11-12-2026).

1. Detenciones del chancador (corriente bajo MOTOR_ON) y su firma:
   - sobrecarga: corriente >= 100 % en el minuto previo (partir-parar, posible inchancable; STD-017/015).
   - atollo: con carga y el alimentador 120-FE-001 venía bajando en los 30 min previos (la caída de la
     presión de balance se informa, pero sola no basta: varía igual en operación normal). Es la firma histórica de atollos y puentes (alimentador 75 -> 9 %, PIT017 196 -> 176 PSI).
   - con carga sin firma: detención repentina con carga, sin caída previa del alimentador.
   - sin carga: chancador en vacío (espera de CAEX u operacional).
   Para cada una: presión de balance mín./máx. durante la detención, posición del poste antes, durante y
   después, peak de corriente al partir y cambio de temperatura y vibración del descanso tras la partida.

2. Cumplimiento de estándares en cada detención con carga:
   - STD-020 / STD-015: con el equipo detenido, bajar el poste hasta ~150 PSI (140-150) antes de partir.
   - Trabamiento del poste (2025): < 140 PSI = poste colgado (alerta crítica); compresión hasta 400 PSI y
     reintentos 450-600 PSI; no superar 600 PSI (válvula de seguridad 750 PSI).
   - STD-020: tras partir, subir el poste a la altura (setting) de operación.

3. Condición de operación (continua):
   - STD-017 altas corrientes: > 10 peaks >= 100 % en 1 h o promedio > 100 % en 1 h (peaks con la regla de
     60 s de procesador.peaks_primario).
   - Trabamiento: presión de balance con carga normal 170-210 PSI (se informa el % del tiempo en rango; la
     mediana histórica con carga es 213 PSI, así que no se alarma).
   - STD-019 ajuste de setting: secuencia de subida de ~10 puntos del poste y bajada de ~9 sin detener el
     equipo y con la cámara vacía (corriente baja).

4. Riesgo mecánico (indicativo): mediana de la última hora operando de temperaturas, vibración, presión y
   flujo de lubricación frente a los percentiles de la línea base histórica (primario_linea_base.json), más
   nada más (el conteo de atollos no se relacionó con las fallas mecánicas en 2023-2026). El modelo histórico a 7 días solo llegó
   a AUC 0,66: es una guía para revisar, no un pronóstico.
"""
import json
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

TAG_II = "S110CR001:II"          # corriente del motor [%]
TAG_PIT = "S110CR01:PIT017"      # presión cilindros de balance [PSI]
TAG_ZIT = "S110CR01:ZIT011"      # posición del poste [%]
TAG_ALIM = "S120FE001:SIT040"    # velocidad alimentador 120-FE-001 [%]
EQUIPO = "S110CR001"

MOTOR_ON = 5.0            # %: sobre esto el chancador está girando
CARGA = 39.0              # %: con carga desde 39 % (mismo criterio que procesador.py)
PEAK = 100.0              # %: peak de corriente (DGM-RG-423)
PEAK_SEP_SEG = 60         # s: peaks separados por menos de esto son la misma ráfaga
ALTAS_PEAKS = 10          # STD-017: más de 10 peaks en 1 h
ALTAS_PROM = 100.0        # STD-017: promedio de 1 h sobre 100 %
VENTANA_SEG = 3600
DIF_DESCANSO = "TIT015B-TIT028A"   # clave de la línea base: diferencia descanso eje B − aceite de retorno
BAD_SEG = 3600            # s: sin ningún valor válido por esto (Bad Input) = señal no disponible
CONGELADO_SEG = 6 * 3600  # s: mismo valor exacto por esto con el chancador operando = sensor congelado

ALIM_CAIDA = 25.0         # puntos de %: caída del alimentador (30-15 min antes vs últimos 5 min) = firma de atollo
ALIM_BAJO = 50.0          # %: y en los últimos 5 min bajo esto
PIT_CAIDA = 15.0          # PSI: caída de la presión de balance antes de detenerse (se informa junto a la del alimentador)
PARTIDA_FALLIDA_SEG = 120 # s: una marcha más corta que esto entre dos detenciones es un reintento de partida
ATOLLO_CAIDA = 20.0       # puntos de %: alimentador bajo su mediana de 60 min = atollo en curso (análisis de impacto)
DET_MIN_SEG = 120         # s: detenciones más cortas no se evalúan contra STD-020 (partir-parar va en STD-017)

PIT_COLGADO = 140.0       # PSI: bajo esto el poste está colgado (crítico)
PIT_DESPEJE = 165.0       # PSI: bajada a ~150 PSI (STD-020); histórico: mínimo entre 130 y 165 PSI en 80-93 % de los eventos
PIT_COMPRESION = 400.0    # PSI: compresión del mineral (trabamiento)
PIT_LIMITE = 600.0        # PSI: no superar
PIT_VALVULA = 750.0       # PSI: válvula de seguridad
PIT_NORMAL = (170.0, 210.0)   # PSI con carga

POSTE_TOL = 2.0           # puntos de %: el poste volvió a su setting previo
POSTE_POST_SEG = 1800     # s: tras la partida se mira la posición del poste hasta esto
AJ_SUBIDA = 6.0           # puntos de %: subida del poste que inicia una secuencia de ajuste (STD-019)
AJ_SUBIDA_SEG = 240       # s: en no más de esto
AJ_FIN_SEG = 900          # s: la secuencia termina cuando el poste se estabiliza dentro de esto
AJ_CAMARA_VACIA = 45.0    # %: corriente promedio bajo esto durante el ajuste = cámara vacía

RIESGO_SENALES = [        # tag, nombre, dirección de riesgo
    ("S110CR01:TIT015B", "Temperatura descanso interior eje B", "alto"),
    ("S110CR01:TIT028A", "Temperatura aceite retorno", "alto"),
    ("S110CR01:TIT028B", "Temperatura aceite TK", "alto"),
    ("S110CR01:TIT019", "Temperatura aceite baja presión", "alto"),
    ("S110CR01:TIT020", "Temperatura aceite alta presión", "alto"),
    ("S110CR01:VIT014A", "Vibración A descanso eje", "alto"),
    ("S110CR01:VIT014B", "Vibración B descanso eje", "alto"),
    ("S110CR01:LIT029", "Nivel TK lubricación", "bajo"),
    ("S110CR01:PIT019", "Presión aceite baja presión", "ambos"),
    ("S110CR01:PIT020", "Presión aceite alta presión", "ambos"),
    ("S110CR01:FIT019", "Flujo aceite baja presión", "bajo"),
    ("S110CR01:FIT020", "Flujo aceite alta presión", "bajo"),
]
IMPACTO_SENALES = [("S110CR01:TIT015B", "TIT015B", "°C"), ("S110CR01:TIT028A", "TIT028A", "°C"),
                   ("S110CR01:VIT014A", "VIT014A", "mA"), ("S110CR01:VIT014B", "VIT014B", "mA")]
RTD_MOTOR = [f"S110CR01:CR001_T{i}" for i in range(1, 9)]
RTD_DIF = 30.0            # °C: RTD que difiere más de esto de la mediana de las demás = sensor dudoso
RTD_SATURADA = 200.0      # °C: tope del instrumento
TIT028A_MAX = 49.0        # °C: máximo sobre esto coincidió con las fallas por alta temperatura de retorno (normal 46-48)
AP_PIT_ALZA = 0.15        # restricción en alta presión: PIT020 30 días > 15 % sobre su mediana de 12 meses
AP_FIT_BAJA = 0.05        # ... y FIT020 30 días > 5 % bajo la suya
GRAF_ANTES_SEG = 1800
GRAF_DESPUES_SEG = 1200

_RUTA_BASE = Path(__file__).resolve().parent / "primario_linea_base.json"
_base_cache: Dict[str, dict] = {}


def linea_base() -> dict:
    if "data" not in _base_cache:
        try:
            _base_cache["data"] = json.loads(_RUTA_BASE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            print(f"WARN línea base primario: {type(e).__name__}: {e}")
            _base_cache["data"] = {}
    return _base_cache["data"]


def _iso(seg: float) -> str:
    return datetime.fromtimestamp(seg, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _hm(seg: float) -> str:
    return _iso(seg)[11:16]


def _f(v, d: int = 0) -> str:
    return f"{v:.{d}f}".replace(".", ",")


class Serie:
    """Señal PI escalonada (se guarda solo al cambiar): valor vigente, promedio en el tiempo, mín./máx."""

    def __init__(self, puntos):
        pts = sorted((p for p in (puntos or []) if p[1] is not None), key=lambda p: p[0])
        self.t = [p[0] for p in pts]
        self.v = [float(p[1]) for p in pts]

    def __bool__(self):
        return bool(self.t)

    def en(self, t: float) -> Optional[float]:
        i = bisect_right(self.t, t)
        return self.v[i - 1] if i else None

    def tramo(self, a: float, b: float) -> List[float]:
        """Valores vigentes en [a, b]: el anterior a «a» y los registrados dentro."""
        i, j = bisect_right(self.t, a), bisect_right(self.t, b)
        return ([self.v[i - 1]] if i else []) + self.v[i:j]

    def maximo(self, a, b):
        vs = self.tramo(a, b)
        return max(vs) if vs else None

    def minimo(self, a, b):
        vs = self.tramo(a, b)
        return min(vs) if vs else None

    def promedio(self, a: float, b: float) -> Optional[float]:
        """Promedio ponderado por tiempo de la señal escalonada en [a, b]."""
        if b <= a or not self.t or self.t[0] > b:
            return None
        i = bisect_right(self.t, a)
        t0, v0 = (a, self.v[i - 1]) if i else (self.t[0], self.v[0])
        if not i:
            i = 1
        suma, dur = 0.0, 0.0
        for k in range(i, bisect_right(self.t, b)):
            suma += v0 * (self.t[k] - t0)
            dur += self.t[k] - t0
            t0, v0 = self.t[k], self.v[k]
        suma += v0 * (b - t0)
        dur += b - t0
        return suma / dur if dur > 0 else v0

    def mediana(self, a: float, b: float, paso: int = 30) -> Optional[float]:
        vs = [x for x in (self.en(t) for t in range(int(a), int(b) + 1, paso)) if x is not None]
        if not vs:
            return None
        vs.sort()
        n = len(vs)
        return vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2

    def puntos(self, a: float, b: float, max_pts: int = 400) -> List[list]:
        i, j = bisect_left(self.t, a), bisect_right(self.t, b)
        paso = max(1, (j - i) // max_pts)
        return [[self.t[k], round(self.v[k], 2)] for k in range(i, j, paso)]


def _peaks(ii: Serie, a: float, b: float) -> List[dict]:
    """Peaks >= 100 % en [a, b] con la regla de 60 s (igual que procesador.peaks_primario)."""
    out, ult, racha = [], None, False
    i, j = bisect_left(ii.t, a), bisect_right(ii.t, b)
    for k in range(i, j):
        t, v = ii.t[k], ii.v[k]
        if v < PEAK:
            racha = False
            continue
        if not racha:
            if ult is None or t - ult >= PEAK_SEP_SEG:
                out.append(dict(t=t, v=v))
            elif v > out[-1]["v"]:
                out[-1]["v"] = v
        elif v > out[-1]["v"]:
            out[-1]["v"] = v
        racha, ult = True, t
    return out


def _detenciones(ii: Serie) -> List[list]:
    """[inicio, fin|None] de cada tramo con la corriente bajo MOTOR_ON (fin None = sigue detenido)."""
    out, ini, prev = [], None, None
    for t, v in zip(ii.t, ii.v):
        parado = v < MOTOR_ON
        if prev is False and parado:
            ini = t
        elif prev and not parado and ini is not None:
            out.append([ini, t])
            ini = None
        prev = parado
    if ini is not None:
        out.append([ini, None])
    # Reintentos de partida: marchas de menos de PARTIDA_FALLIDA_SEG entre detenciones se juntan en una
    juntas = []
    for a, b in out:
        if juntas and juntas[-1][1] is not None and a - juntas[-1][1] < PARTIDA_FALLIDA_SEG:
            juntas[-1][1] = b
            juntas[-1][2] += 1
        else:
            juntas.append([a, b, 1])
    return juntas


def _evaluar_detencion(a: float, b: Optional[float], n_det: int, s: Dict[str, Serie], t_fin: float) -> dict:
    ii, pit, zit, alim = s["ii"], s["pit"], s["zit"], s["alim"]
    fin = b if b is not None else t_fin
    d = dict(inicio=_iso(a), fin=_iso(b) if b else None, t_seg=a, activa=b is None, duracion_min=round((fin - a) / 60, 1),
             partidas_fallidas=n_det - 1)
    ii_pre = ii.promedio(a - 300, a - 10)
    ii_max = ii.maximo(a - 60, a)
    alim30, alim5 = alim.promedio(a - 1800, a - 900), alim.promedio(a - 300, a)
    pit_pre, pit5 = pit.promedio(a - 1800, a - 300), pit.promedio(a - 300, a)
    previo_ok = bool(ii.t) and ii.t[0] <= a - 900
    d.update(corriente_previa=_r(ii_pre), corriente_max_previa=_r(ii_max), alim_30min=_r(alim30), alim_5min=_r(alim5),
             pit_previa=_r(pit_pre), pit_5min=_r(pit5))
    carga = ii_pre is not None and ii_pre >= CARGA
    caida_alim = alim30 is not None and alim5 is not None and alim30 - alim5 >= ALIM_CAIDA and alim5 < ALIM_BAJO
    caida_pit = pit_pre is not None and pit5 is not None and pit_pre - pit5 >= PIT_CAIDA
    if ii_max is not None and ii_max >= PEAK:
        firma, txt = "sobrecarga", f"corriente {_f(ii_max)} % al detenerse (partir-parar o posible inchancable)"
    elif carga and caida_alim:
        partes = [f"alimentador {_f(alim30)} -> {_f(alim5)} %"]
        if caida_pit:
            partes.append(f"presión de balance {_f(pit_pre)} -> {_f(pit5)} PSI")
        firma, txt = "atollo", "firma de atollo/puente: " + ", ".join(partes) + " en los 30 min previos"
    elif carga:
        firma, txt = "con_carga", "detención repentina con carga, sin caída previa del alimentador"
    else:
        firma, txt = "sin_carga", "chancador en vacío (espera de CAEX u operacional)"
    if not previo_ok and firma != "sobrecarga":
        txt += " (pocos datos previos)"
    d.update(firma=firma, firma_texto=txt, con_carga=carga or firma == "sobrecarga")

    # Durante la detención
    pit_min, pit_max = pit.minimo(a, fin), pit.maximo(a, fin)
    zit_pre, zit_min = zit.en(a), zit.minimo(a, fin)
    d.update(pit_min=_r(pit_min), pit_max=_r(pit_max), poste_previo=_r(zit_pre), poste_min=_r(zit_min))
    est = []
    if d["con_carga"] and (fin - a) >= DET_MIN_SEG:
        if pit_min is not None and pit_min < PIT_COLGADO:
            est.append(dict(std="Trabamiento del poste", estado="crit",
                            texto=f"Presión de balance {_f(pit_min)} PSI (< 140): poste colgado. Avisar a ingenieros de turno de operaciones y mantenimiento."))
        elif pit_min is not None and pit_min <= PIT_DESPEJE:
            est.append(dict(std="STD-020 / STD-015", estado="ok",
                            texto=f"Poste bajado hasta {_f(pit_min)} PSI antes de partir (estándar ~150 PSI)."))
        elif b is not None:
            est.append(dict(std="STD-020 / STD-015", estado="warn",
                            texto=f"No se ve la bajada de poste a ~150 PSI antes de partir (mínimo {_f(pit_min)} PSI)."))
        else:
            est.append(dict(std="STD-020 / STD-015", estado="pendiente",
                            texto=f"Detenido: bajar el poste a ~150 PSI antes de partir (ahora {_f(pit.en(t_fin))} PSI)."))
        if pit_max is not None and pit_max > PIT_LIMITE:
            est.append(dict(std="Trabamiento del poste", estado="crit",
                            texto=f"Presión de balance {_f(pit_max)} PSI: supera el límite de 600 PSI"
                                  + (" y la válvula de seguridad (750 PSI)." if pit_max >= PIT_VALVULA else ".")))
        elif pit_max is not None and pit_max >= PIT_COMPRESION:
            est.append(dict(std="Trabamiento del poste", estado="ok",
                            texto=f"Compresión del mineral hasta {_f(pit_max)} PSI (dentro del límite de 600 PSI)."))
        if b is not None and zit_pre is not None:
            if t_fin - b >= POSTE_POST_SEG:
                zit_post = zit.en(b + POSTE_POST_SEG)
                d["poste_post"] = _r(zit_post)
                if zit_post is not None and abs(zit_post - zit_pre) <= POSTE_TOL:
                    est.append(dict(std="STD-020", estado="ok", texto=f"Poste de vuelta en su setting ({_f(zit_post, 1)} %) a los 30 min."))
                elif zit_post is not None:
                    est.append(dict(std="STD-020", estado="warn",
                                    texto=f"Poste en {_f(zit_post, 1)} % 30 min después de partir; antes de detenerse estaba en "
                                          f"{_f(zit_pre, 1)} % (STD-020: volver al setting de operación, salvo ajuste por STD-017)."))
            else:
                est.append(dict(std="STD-020", estado="pendiente", texto="Falta media hora de datos tras la partida para revisar el setting."))
    d["estandares"] = est

    # Efecto en el equipo tras la partida
    if b is not None:
        d["corriente_partida"] = _r(ii.maximo(b, b + 120))
        imp = []
        for tag, corto, uni in IMPACTO_SENALES:
            sr = s.get(tag)
            if not sr:
                continue
            antes = sr.promedio(a - 1800, a)
            despues = sr.maximo(b, min(t_fin, b + 1800))
            if antes is not None and despues is not None:
                imp.append(dict(tag=tag, nombre=corto, unidad=uni, antes=_r(antes, 2), max_despues=_r(despues, 2), delta=_r(despues - antes, 2)))
        d["impacto"] = imp
    d["g_desde"], d["g_hasta"] = a - GRAF_ANTES_SEG, min(t_fin, fin + GRAF_DESPUES_SEG)
    return d


def _r(v, d: int = 1):
    return None if v is None else round(v, d)


def _ajustes_setting(zit: Serie, ii: Serie) -> List[dict]:
    """Secuencias STD-019: el poste sube >= AJ_SUBIDA puntos en <= AJ_SUBIDA_SEG y luego vuelve a bajar."""
    out, k, n = [], 0, len(zit.t)
    while k < n:
        t0, v0 = zit.t[k], zit.v[k]
        j = bisect_right(zit.t, t0 + AJ_SUBIDA_SEG)
        m = max(range(k, j), key=lambda x: zit.v[x]) if j > k else k
        if zit.v[m] - v0 < AJ_SUBIDA:
            k += 1
            continue
        # Fin: el poste deja de moverse más de 0,5 puntos por 2 min, dentro de AJ_FIN_SEG desde la subida
        fin_i, q = m, m
        while q + 1 < n and zit.t[q + 1] <= zit.t[m] + AJ_FIN_SEG:
            q += 1
            if abs(zit.v[q] - zit.v[q - 1]) > 0.5:
                fin_i = q
        t_ini, t_top, t_fin = t0, zit.t[m], zit.t[fin_i]
        bajada = zit.v[m] - min(zit.v[m:fin_i + 1])
        v_fin = zit.v[fin_i]
        detenido = (ii.minimo(t_ini, t_fin) or 0) < MOTOR_ON
        ii_prom = ii.promedio(t_ini, t_fin)
        if bajada < 3:
            # Subida sin bajada posterior: es la vuelta al setting tras una detención (STD-020), no un ajuste
            k = max(fin_i, k + 1)
            continue
        est = []
        est.append(dict(std="STD-019", estado="warn" if detenido else "ok",
                        texto="Con el chancador detenido (el estándar pide hacerlo sin detener el equipo)." if detenido else "Sin detener el equipo."))
        if ii_prom is not None:
            est.append(dict(std="STD-019", estado="ok" if ii_prom < AJ_CAMARA_VACIA else "warn",
                            texto=f"Corriente promedio {_f(ii_prom)} % durante el ajuste"
                                  + (" (cámara vacía)." if ii_prom < AJ_CAMARA_VACIA else ": la cámara no estaba vacía (detener la descarga de CAEX antes de ajustar).")))
        out.append(dict(inicio=_iso(t_ini), fin=_iso(t_fin), t_seg=t_ini, poste_inicial=_r(v0), poste_max=_r(zit.v[m]),
                        poste_final=_r(v_fin), cambio_neto=_r(v_fin - v0), subida=_r(zit.v[m] - v0), bajada=_r(bajada),
                        corriente_prom=_r(ii_prom), estandares=est, g_desde=t_ini - 600, g_hasta=t_fin + 600))
        k = max(fin_i, k + 1)
        while k < n and zit.t[k] <= t_fin:
            k += 1
    return out


def _atollos_en_curso(ii: Serie, alim: Serie, t_fin: float) -> List[dict]:
    """Promedio de 5 min del alimentador más de ATOLLO_CAIDA puntos bajo su mediana de 60 min, con el
    chancador con carga (promedio de 5 min de la corriente >= 39 %): firma temprana de atollo (en atollos
    baja de 75 a 57, 32 y 9 % a los -30, -15 y -2 min; en esperas de CAEX se mantiene en 72-78 %). El
    alimentador para y parte seguido, por eso se usa el promedio de 5 min y no el valor instantáneo.
    Episodios separados por menos de 5 min se juntan."""
    if not alim or not ii:
        return []
    t0 = max(ii.t[0], alim.t[0])
    prom = {}
    for t in range(int(t0) + 300, int(t_fin) + 1, 60):
        prom[t] = alim.promedio(t - 300, t)
    out, ep = [], None
    claves = sorted(prom)
    for i, t in enumerate(claves):
        if t - t0 < VENTANA_SEG:
            continue
        vs = sorted(prom[k] for k in claves[max(0, i - 60):i + 1] if prom[k] is not None)
        med = vs[len(vs) // 2] if vs else None
        v, c = prom[t], ii.promedio(t - 300, t)
        cond = v is not None and c is not None and med is not None and c >= CARGA and med >= 30 and med - v > ATOLLO_CAIDA
        if cond:
            if ep and t - ep["t_fin"] <= 300:
                ep["t_fin"] = t
                ep["alim_min"] = min(ep["alim_min"], v)
            else:
                ep = dict(t_ini=t - 300, t_fin=t, mediana=med, alim_min=v)
                out.append(ep)
    res = []
    for e in out:
        # ¿Terminó en detención dentro de 30 min?
        k = bisect_left(ii.t, e["t_ini"])
        t_det = next((ii.t[q] for q in range(k, len(ii.t)) if ii.t[q] <= e["t_ini"] + 1800 and ii.v[q] < MOTOR_ON), None)
        activo = t_fin - e["t_fin"] <= 120 and t_det is None
        res.append(dict(inicio=_iso(e["t_ini"]), fin=_iso(e["t_fin"]), t_seg=e["t_ini"], mediana_60min=_r(e["mediana"]),
                        alim_min=_r(e["alim_min"]), caida=_r(e["mediana"] - e["alim_min"]), activo=activo,
                        detencion=_iso(t_det) if t_det else None,
                        resultado="terminó en detención" if t_det else ("en curso" if activo else "se recuperó sin detenerse"),
                        g_desde=e["t_ini"] - GRAF_ANTES_SEG, g_hasta=min(t_fin, (t_det or e["t_fin"]) + GRAF_DESPUES_SEG)))
    return res


def _vigilancia(por_tag: Dict[str, dict], t_fin: float, hist30: Optional[dict]) -> List[dict]:
    """Reglas de vigilancia del análisis de fallas por modo (un caso histórico cada una: no son probabilidades)."""
    out = []
    # 1) Restricción en el circuito de alta presión (antes del evento de poste, araña y bujes de may-jun 2026)
    m12 = linea_base().get("medianas_12m_carga") or {}
    h = hist30 or {}
    p30, f30 = h.get("S110CR01:PIT020"), h.get("S110CR01:FIT020")
    p12, f12 = m12.get("S110CR01:PIT020"), m12.get("S110CR01:FIT020")
    if None not in (p30, f30, p12, f12):
        dp, df = p30 / p12 - 1, f30 / f12 - 1
        activa = dp > AP_PIT_ALZA and df < -AP_FIT_BAJA
        out.append(dict(regla="restriccion_ap", nombre="Restricción en el circuito de alta presión", estado="warn" if activa else "ok",
                        texto=f"PIT020 mediana 30 días {_f(p30, 1)} vs 12 meses {_f(p12, 1)} ({'+' if dp >= 0 else ''}{_f(dp * 100)} %); "
                              f"FIT020 {_f(f30, 1)} vs {_f(f12, 1)} ({'+' if df >= 0 else ''}{_f(df * 100)} %). "
                              + ("Se cumple la condición previa al evento de poste, araña y bujes de may-jun 2026 (un solo caso histórico): revisar el circuito de alta presión."
                                 if activa else "Alerta si PIT020 sube > 15 % y FIT020 baja > 5 % a la vez."
                                 + (" FIT020 está bajo su mediana de 12 meses (desde nov-2026 en su mínimo histórico, ~145, con DPI026 de ~90 a ~17): vigilar."
                                    if df < -AP_FIT_BAJA and not activa else ""))))
    else:
        out.append(dict(regla="restriccion_ap", nombre="Restricción en el circuito de alta presión", estado="pendiente",
                        texto="Sin resúmenes de 30 días de PIT020 y FIT020 para evaluar."))
    # 2) RTD del motor: una que difiere > 30 °C de la mediana de las demás o queda en 200
    ult = {}
    for tag in RTD_MOTOR:
        sr = Serie((por_tag.get(tag.upper()) or {}).get("puntos"))
        if sr:
            ult[tag] = sr.v[-1]
    malas = []
    for tag, v in ult.items():
        otras = sorted(x for k, x in ult.items() if k != tag and x < RTD_SATURADA)
        if v >= RTD_SATURADA:
            malas.append(f"{tag[-2:]} saturada en {_f(v)} °C")
        elif len(otras) >= 3 and abs(v - otras[len(otras) // 2]) > RTD_DIF:
            malas.append(f"{tag[-2:]} en {_f(v)} °C (las demás ~{_f(otras[len(otras) // 2])} °C)")
    if ult:
        out.append(dict(regla="rtd_motor", nombre="RTD del motor (T1-T8)", estado="warn" if malas else "ok",
                        texto=("Sensor dudoso: " + "; ".join(malas) + ". Validar la RTD antes de actuar (oct-2026: T1 marcó 128-141 °C y quedó en 200 mientras las demás estaban en 63-81 °C)."
                               if malas else f"Las {len(ult)} RTD con datos son coherentes entre sí (máx. {_f(max(ult.values()))} °C).")))
    # 3) Máximo de la temperatura de aceite de retorno
    sr = Serie((por_tag.get("S110CR01:TIT028A") or {}).get("puntos"))
    if sr:
        mx = max(sr.v)
        tm = sr.t[sr.v.index(mx)]
        out.append(dict(regla="tit028a_max", nombre="Máximo aceite de retorno (TIT028A)", estado="warn" if mx > TIT028A_MAX else "ok",
                        texto=f"Máximo de las 12 h: {_f(mx, 1)} °C a las {_hm(tm)}"
                              + (". Sobre 49 °C coincidió con las fallas por alta temperatura de retorno (normal 46-48 °C)." if mx > TIT028A_MAX else " (sobre 49 °C se avisa).")))
    return out


def _altas_corrientes(ii: Serie, t_fin: float) -> dict:
    """STD-017 en la última hora y la peor hora (ventana móvil cada 5 min) de los datos en memoria."""
    peor = None
    t0 = ii.t[0] if ii.t else t_fin
    for b in range(int(t_fin), int(t0 + VENTANA_SEG) - 1, -300):
        a = b - VENTANA_SEG
        n = len(_peaks(ii, a, b))
        vs = [v for v in (ii.en(t) for t in range(a, b, 30)) if v is not None and v >= CARGA]
        prom = sum(vs) / len(vs) if vs else None
        h = dict(desde=_iso(a), hasta=_iso(b), peaks=n, promedio_carga=_r(prom), t_seg=a)
        if b == int(t_fin):
            ultima = h
        if peor is None or (n, prom or 0) > (peor["peaks"], peor["promedio_carga"] or 0):
            peor = h
    if peor is None:
        return {}
    cumple = lambda h: h["peaks"] <= ALTAS_PEAKS and (h["promedio_carga"] or 0) <= ALTAS_PROM
    return dict(ultima_hora=ultima, peor_hora=peor, cumple_ultima=cumple(ultima), cumple_peor=cumple(peor),
                limite=f"> {ALTAS_PEAKS} peaks >= 100 % o promedio > {_f(ALTAS_PROM)} % en 1 h")


def _presion_operacion(ii: Serie, pit: Serie, a: float, b: float) -> dict:
    n = dentro = sobre = bajo = 0
    for t in range(int(a), int(b), 30):
        c, p = ii.en(t), pit.en(t)
        if c is None or p is None or c < CARGA:
            continue
        n += 1
        if p > PIT_NORMAL[1]:
            sobre += 1
        elif p < PIT_NORMAL[0]:
            bajo += 1
        else:
            dentro += 1
    if not n:
        return {}
    pct = lambda x: round(100 * x / n)
    return dict(minutos_carga=round(n / 2), pct_en_rango=pct(dentro), pct_sobre=pct(sobre), pct_bajo=pct(bajo),
                rango=list(PIT_NORMAL), mediana_historica=(linea_base().get("percentiles", {}).get(TAG_PIT) or {}).get("p50"))


def _puntos_riesgo(med: float, b: dict, dire: str) -> int:
    """1 punto fuera de p01/p99 de la línea base; 2 si además se aleja de ese percentil más que la
    distancia p95-p99 (o p01-p05). Con p95 marcaba las tardes calurosas normales."""
    p = 0
    if dire in ("alto", "ambos") and med > b["p99"]:
        p = 2 if med > b["p99"] + max(b["p99"] - b["p95"], 0.01) else 1
    if dire in ("bajo", "ambos") and med < b["p01"]:
        p = max(p, 2 if med < b["p01"] - max(b["p05"] - b["p01"], 0.01) else 1)
    return p


def _riesgo(por_tag: Dict[str, dict], ii: Serie, t_fin: float, detenciones: List[dict]) -> dict:
    pct = linea_base().get("percentiles", {})
    a = t_fin - VENTANA_SEG
    operando = [t for t in range(int(a), int(t_fin), 30) if (ii.en(t) or 0) >= MOTOR_ON]
    senales, puntos, congelados = [], 0, []
    # Sensores congelados (mismo valor exacto por CONGELADO_SEG con el chancador operando): no cuentan en el
    # puntaje y se avisan. TIT015A está así desde jul-2026 (fija en 45,0 °C, confirmado por Gustavo).
    a6 = t_fin - CONGELADO_SEG
    op6 = [t for t in range(int(a6), int(t_fin), 60) if (ii.en(t) or 0) >= MOTOR_ON]
    for tag, nombre in [(t, n) for t, n, _ in RIESGO_SENALES] + [("S110CR01:TIT015A", "Temperatura descanso interior eje A")]:
        crudos = (por_tag.get(tag.upper()) or {}).get("puntos") or []
        sr = Serie(crudos)
        if crudos and operando and not sr.tramo(t_fin - BAD_SEG, t_fin):
            # Hay registros pero ninguno válido en la última hora: Bad Input (o sin valor) en PI
            congelados.append(dict(tag=tag, nombre=nombre, valor=None, horas=round(BAD_SEG / 3600), tipo="bad"))
            continue
        if not sr or len(op6) < 0.5 * CONGELADO_SEG / 60 or sr.t[0] > a6:
            continue
        vs = sr.tramo(a6, t_fin)
        if vs and max(vs) - min(vs) < 1e-6:
            congelados.append(dict(tag=tag, nombre=nombre, valor=vs[0], horas=round((t_fin - a6) / 3600), tipo="fija"))
    tags_cong = {c["tag"] for c in congelados}
    for tag, nombre, dire in RIESGO_SENALES:
        if tag in tags_cong:
            continue
        b = pct.get(tag)
        sr = Serie((por_tag.get(tag.upper()) or {}).get("puntos"))
        if not b or not sr or not operando:
            continue
        vs = sorted(v for v in (sr.en(t) for t in operando) if v is not None)
        if not vs:
            continue
        med = vs[len(vs) // 2]
        p = _puntos_riesgo(med, b, dire)
        puntos += p
        senales.append(dict(tag=tag, nombre=nombre, valor=round(med, 2), p05=b["p05"], p50=b["p50"], p95=b["p95"],
                            p01=b["p01"], p99=b["p99"], direccion=dire, puntos=p,
                            estado="crit" if p == 2 else "warn" if p == 1 else "ok"))
    # Descanso del eje frente al aceite de retorno (TIT015B − TIT028A): con TIT015A fija, es la vigilancia del
    # descanso que sugirió el análisis histórico. Un alza de la diferencia indica calor propio del descanso.
    b = pct.get(DIF_DESCANSO)
    sb = Serie((por_tag.get("S110CR01:TIT015B") or {}).get("puntos"))
    sa = Serie((por_tag.get("S110CR01:TIT028A") or {}).get("puntos"))
    if b and sb and sa and operando and not ({"S110CR01:TIT015B", "S110CR01:TIT028A"} & tags_cong):
        vs = sorted(x - y for x, y in ((sb.en(t), sa.en(t)) for t in operando) if x is not None and y is not None)
        if vs:
            med = vs[len(vs) // 2]
            p = _puntos_riesgo(med, b, "alto")
            puntos += p
            senales.append(dict(tag=DIF_DESCANSO, nombre="Descanso eje B − aceite retorno (°C)", valor=round(med, 2),
                                p05=b["p05"], p50=b["p50"], p95=b["p95"], p01=b["p01"], p99=b["p99"], direccion="alto",
                                puntos=p, estado="crit" if p == 2 else "warn" if p == 1 else "ok"))
    # El conteo de atollos no suma: en 2023-2026 no se relacionó con las fallas mecánicas (razón 0,79 a 30 días)
    n_imp = sum(1 for d in detenciones if d["firma"] in ("atollo", "sobrecarga"))
    nivel = "alto" if puntos >= 4 else "atencion" if puntos >= 2 else "normal"
    return dict(nivel=nivel, puntos=puntos, senales=senales, congelados=congelados, eventos_impacto=n_imp,
                sin_operar=not operando,
                nota="Indicativo: compara la mediana de la última hora operando con la línea base histórica "
                     "(fuera de p01/p99 = 1 punto; muy fuera = 2). El modelo histórico a 7 días tuvo AUC 0,66 y el número de "
                     "atollos previos no se relacionó con las fallas mecánicas, así que no suma. TIT015A no se usa "
                     "(Bad Input o fija en 45,0 °C desde jul-2026).")


def _alarma(tipo, titulo, texto, nivel, t_seg, valor, unidad, tag, g_desde, g_hasta, s: Dict[str, Serie], limite=None, limite_nombre=""):
    series = []
    for clave, nombre, eje in (("ii", "Corriente chancador [%]", "propia"), ("pit", "Presión cilindros balance [PSI]", "propia"),
                               ("zit", "Posición del poste [%]", "propia"), ("alim", "Alimentador 120-FE-001 [%]", "propia")):
        if s[clave]:
            series.append(dict(tag={"ii": TAG_II, "pit": TAG_PIT, "zit": TAG_ZIT, "alim": TAG_ALIM}[clave], nombre=nombre, eje=eje,
                               puntos=s[clave].puntos(g_desde, g_hasta)))
    return dict(tipo=tipo, titulo=titulo, texto=texto, nivel=nivel, equipo=EQUIPO, tag=tag, valor=_r(valor), unidad=unidad,
                t=_iso(t_seg), t_seg=t_seg, g_desde=g_desde, g_hasta=g_hasta, limite_h=limite, limite_nombre=limite_nombre,
                marca="evento", contexto={}, series=series)


def evaluar_primario(filas_o_por_tag, hist30: Optional[dict] = None) -> dict:
    """Recibe las filas de crudos (lista) o un dict {TAG: fila}. Devuelve el panel del primario y sus alarmas."""
    if isinstance(filas_o_por_tag, dict):
        por_tag = filas_o_por_tag
    else:
        por_tag = {(f.get("tag") or "").upper(): f for f in filas_o_por_tag}
    s = dict(ii=Serie((por_tag.get(TAG_II) or {}).get("puntos")), pit=Serie((por_tag.get(TAG_PIT.upper()) or {}).get("puntos")),
             zit=Serie((por_tag.get(TAG_ZIT.upper()) or {}).get("puntos")), alim=Serie((por_tag.get(TAG_ALIM.upper()) or {}).get("puntos")))
    for tag, _, _ in IMPACTO_SENALES:
        s[tag] = Serie((por_tag.get(tag.upper()) or {}).get("puntos"))
    ii = s["ii"]
    if not ii:
        return dict(disponible=False, motivo="Sin datos de corriente del chancador primario (S110CR001:II).", alarmas=[])
    t_fin = max(sr.t[-1] for sr in s.values() if sr)
    faltan = [t for t, k in ((TAG_PIT, "pit"), (TAG_ZIT, "zit"), (TAG_ALIM, "alim")) if not s[k]]

    detenciones = [_evaluar_detencion(a, b, n, s, t_fin) for a, b, n in _detenciones(ii)]
    atollos = _atollos_en_curso(ii, s["alim"], t_fin)
    ajustes = _ajustes_setting(s["zit"], ii) if s["zit"] else []
    altas = _altas_corrientes(ii, t_fin)
    presion = _presion_operacion(ii, s["pit"], ii.t[0], t_fin) if s["pit"] else {}
    riesgo = _riesgo(por_tag, ii, t_fin, detenciones)
    riesgo["vigilancia"] = _vigilancia(por_tag, t_fin, hist30)
    estado = dict(corriente=_r(ii.en(t_fin)), presion_balance=_r(s["pit"].en(t_fin)), poste=_r(s["zit"].en(t_fin)),
                  alimentador=_r(s["alim"].en(t_fin)), operando=(ii.en(t_fin) or 0) >= MOTOR_ON)

    # Resumen de cumplimiento (semáforo por estándar)
    resumen = {}
    for ev in detenciones + ajustes:
        for e in ev.get("estandares", []):
            r = resumen.setdefault(e["std"], dict(std=e["std"], ok=0, warn=0, crit=0, pendiente=0))
            r[e["estado"]] += 1
    if altas:
        resumen["STD-017"] = dict(std="STD-017", ok=int(altas["cumple_ultima"]), warn=0 if altas["cumple_ultima"] else 1, crit=0, pendiente=0)

    # Alarmas para el panel general
    alarmas = []
    for d in detenciones:
        a = d["t_seg"]
        fin_g = d["g_hasta"]
        crit = [e for e in d["estandares"] if e["estado"] == "crit"]
        if crit:
            alarmas.append(_alarma("primario_poste", "Trabamiento del poste", f"Chancador primario detenido a las {_hm(a)}: "
                                   + " ".join(e["texto"] for e in crit), "crit", a, d["pit_min"], "PSI", TAG_PIT, d["g_desde"], fin_g, s,
                                   PIT_COLGADO, "Poste colgado < 140 PSI"))
        elif d["firma"] in ("atollo", "sobrecarga"):
            warn = [e["texto"] for e in d["estandares"] if e["estado"] in ("warn", "pendiente")]
            texto = (f"Chancador primario detenido a las {_hm(a)}" + (f" por {_f(d['duracion_min'])} min" if not d["activa"] else " (sigue detenido)")
                     + f": {d['firma_texto']}." + (" " + " ".join(warn) if warn else " Estándares de despeje cumplidos."))
            alarmas.append(_alarma("primario_detencion", "Detención con " + ("sobrecarga" if d["firma"] == "sobrecarga" else "firma de atollo"),
                                   texto, "warn", a, d["corriente_max_previa"], "%", TAG_II, d["g_desde"], fin_g, s))
    for e in atollos:
        if e["activo"]:
            alarmas.append(_alarma("primario_atollo_curso", "Posible atollo en curso",
                                   f"Chancador primario: el alimentador 120-FE-001 bajó a {_f(e['alim_min'])} % desde una mediana de {_f(e['mediana_60min'])} % "
                                   f"en la última hora (desde las {_hm(e['t_seg'])}), con el chancador con carga. Es la firma previa de un atollo o puente: "
                                   "revisar la cámara y el flujo de descarga (STD-015 si hay inchancable).",
                                   "warn", e["t_seg"], e["alim_min"], "%", TAG_ALIM, e["g_desde"], t_fin, s))
    # Los sensores congelados o en Bad Input se muestran en el panel del primario (y en problemas de señal), no aquí
    if altas and not altas["cumple_ultima"]:
        h = altas["ultima_hora"]
        nivel = "crit" if (h["promedio_carga"] or 0) > ALTAS_PROM else "warn"
        alarmas.append(_alarma("primario_altas_corrientes", "Altas corrientes (STD-017)",
                               f"Chancador primario: {h['peaks']} peaks >= 100 % y promedio con carga de {_f(h['promedio_carga'] or 0)} % en la última hora. "
                               "STD-017: revisar y aliviar la altura del poste (bajar 1 % hasta evitar partir-parar, máximo 5 puntos) y coordinar con mina la frente con alza de corriente.",
                               nivel, h["t_seg"], h["peaks"], "peaks", TAG_II, h["t_seg"], t_fin, s, ALTAS_PEAKS, "STD-017: > 10 peaks/h"))
    pit_max = s["pit"].maximo(ii.t[0], t_fin) if s["pit"] else None
    if pit_max is not None and pit_max > PIT_LIMITE and not any(x["tipo"] == "primario_poste" for x in alarmas):
        tm = next(t for t, v in zip(s["pit"].t, s["pit"].v) if v == pit_max)
        alarmas.append(_alarma("primario_poste", "Presión de balance sobre 600 PSI", f"Presión de los cilindros de balance llegó a {_f(pit_max)} PSI a las {_hm(tm)} (límite 600 PSI, válvula de seguridad 750 PSI).",
                               "crit", tm, pit_max, "PSI", TAG_PIT, tm - GRAF_ANTES_SEG, min(t_fin, tm + GRAF_DESPUES_SEG), s, PIT_LIMITE, "Límite 600 PSI"))

    # Las series solo viajan en las alarmas; el panel las pide aparte por evento
    return dict(disponible=True, generado_hasta=_iso(t_fin), desde=_iso(ii.t[0]), faltan_tags=faltan, estado=estado,
                detenciones=detenciones, atollos_en_curso=atollos, ajustes_setting=ajustes, altas_corrientes=altas, presion_operacion=presion,
                riesgo=riesgo, resumen_estandares=list(resumen.values()),
                referencias=linea_base().get("referencias", {}), linea_base_periodo=linea_base().get("periodo"),
                alarmas=alarmas)


def series_evento(por_tag: Dict[str, dict], desde: float, hasta: float) -> List[dict]:
    """Series crudas del primario para el gráfico de un evento del panel."""
    out = []
    for tag, nombre in ((TAG_II, "Corriente chancador [%]"), (TAG_PIT, "Presión cilindros balance [PSI]"),
                        (TAG_ZIT, "Posición del poste [%]"), (TAG_ALIM, "Alimentador 120-FE-001 [%]")):
        sr = Serie((por_tag.get(tag.upper()) or {}).get("puntos"))
        if sr:
            out.append(dict(tag=tag, nombre=nombre, puntos=sr.puntos(desde, hasta)))
    return out
