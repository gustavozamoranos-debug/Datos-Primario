"""Alarmas inteligentes: condiciones anormales que combinan varios sensores.

Se calculan sobre los datos crudos en memoria (últimas ~12 h de cada señal), junto con la calidad de
señal, y se muestran en el panel de alarmas.

1. Saturación del filtro de lubricación de chancadores secundarios y terciarios (CR002 ... CR011)
   La presión diferencial del filtro (PDIT) sube a medida que el filtro se tapa. Con el chancador
   detenido sube igual (aceite sin circular / frío) y eso es normal, así que solo se mira el tramo
   actual con el chancador operando, sin los primeros minutos tras la partida. Sobre ese tramo se
   ajusta una recta y una exponencial; con la que mejor ajusta se calcula la tasa de crecimiento y en
   cuánto tiempo llegaría a la alarma H y HH, para programar la detención y el cambio de filtros.
   Se informan además la corriente del chancador, las bombas de lubricación y la temperatura del
   aceite del tanque.
   En los secundarios (CR002/003/004) el aviso se mantiene también sin tendencia clara si el PDIT lleva
   media hora sobre FILTRO_PREV con el chancador operando: así no desaparece en las horas previas al cambio.

2. Anillo de rebote de chancadores secundarios y terciarios (CR002 ... CR011)
   Un golpe en el anillo de rebote (material no chancable, levante del anillo) se ve como un peak
   breve y simultáneo en varios de los 4 sensores de vibración del anillo (VIT A-D), con el chancador
   operando. Se exige el peak en al menos 2 sensores a la vez para no confundirlo con un problema de
   señal de un solo sensor. La corriente del motor no siempre sube en ese momento, así que no se
   exige: se informa junto al setting y a si hubo o no activación de la UPH. Una activación de la UPH
   durante un cambio de setting (o justo antes de que PI lo registre) se atribuye al ajuste: se dice así en
   el texto y no agrava la alarma.

3. Alza del nivel de mineral en harneros secundarios y terciarios (140-SN-001 ... 145-SN-010)
   El nivel (LIT) sobre H por más de una lectura con el harnero operando, con alza sobre la mediana de la
   media hora previa. Se cruza con la corriente del harnero, sus vibraciones, el alimentador, el chancador,
   el pesómetro y la correa de la línea, y la tolva. Advertencia por el nivel solo; crítica si la corriente
   del harnero sube, el nivel se sostiene, el harnero se detiene o se repite.

4. Vibración de los tambores acidificadores (150-AD-001/002/003)
   Con el tambor operando (sin partida), el valor instantáneo (mediana móvil de 5 min) sobre H y sobre su
   nivel habitual (mediana de 6 h). Se cruza con la corriente del motor, el tonelaje de la correa y la
   velocidad (RPM), valores instantáneos y promedio, para separar causas operacionales de mecánicas.

5. Corriente de motores de correas (chancado, aglomerado, 160 y 220)
   Sobreconsumo: un motor sobre 100 % sostenido (30 s o más) o con un peak fuerte (110 % o más), fuera de
   la partida; se avisa apenas llega el dato. Peaks reiterados: toques breves sobre 100 % que se repiten
   (3 o más en 60 min). Se cruzan con los demás motores de la correa, el tonelaje y el nivel de las tolvas,
   buzones o silos que la alimentan o que ella llena (lleno aguas abajo = posible atollo del chute).

6. Nivel de tolvas, buzones y silos (acopio grueso, 145-BN-011/012/013, 147-BL-011)
   Casi vacío (bajo 10 %) con el alimentador de abajo entregando: el harnero o la correa y el chancador de la
   línea quedan sin carga. Lleno (sobre 90 %) con la correa que lo llena andando: riesgo de rebalse o atollo
   del chute. Se cruza con el alimentador, el equipo de abajo, el chancador y la correa de arriba.
"""
import re
from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta, timezone
from math import exp, log
from typing import Dict, List, Optional

# Señales de cada chancador: PDIT del filtro, corriente del motor (%), bombas de lubricación (A) y
# temperatura del aceite del tanque (°C)
# Límites H/HH editados desde la página (modo edición con clave): {TAG: {h, hh, l, ll}}. Los pone backend.py
# antes de cada cálculo. Un nivel vacío o sin editar deja el valor de este archivo.
LIMITES_EDITADOS: Dict[str, dict] = {}


def limite(tag: str, campo: str, defecto):
    v = (LIMITES_EDITADOS.get((tag or "").upper()) or {}).get(campo)
    return defecto if v is None else v


CHANCADORES_FILTRO = {
    "S140CR002": dict(pdit="S140CR002:PDIT013", motor="S140CR002:AI", bombas=["S140CR002021:II", "S140CR002022:II"], tanque="S140CR002:TIT015"),
    "S140CR003": dict(pdit="S140CR003:PDIT063", motor="S140CR003:AI", bombas=["S140CR003021:II", "S140CR003022:II"], tanque="S140CR003:TIT065"),
    "S140CR004": dict(pdit="S140:PDIT113", motor="S140:CR004_AI", bombas=["S140CR004021:II", "S140CR004022:II"], tanque=None),  # sin sensor de aceite del tanque en sensores.txt (S140:TIT115 no existe en PI)
    "S145CR006": dict(pdit="S145CR006:PDIT163", motor="S145CR006:AI", bombas=["S145CR006021:II", "S145CR006022:II"], tanque="S145CR006:TIT165"),
    "S145CR007": dict(pdit="S145CR007:PDIT213", motor="S145CR007:AI", bombas=["S145CR007021:II", "S145CR007022:II"], tanque="S145CR007:TIT215"),
    "S145CR008": dict(pdit="S145CR008:PDIT263", motor="S145CR008:AI", bombas=["S145CR008021:II", "S145CR008022:II"], tanque="S145CR008:TIT265"),
    "S145CR009": dict(pdit="S145CR009:PDIT313", motor="S145CR009:AI", bombas=["S145CR009021:II", "S145CR009022:II"], tanque="S145CR009:TIT315"),
    "S145CR010": dict(pdit="S145:PDIT363", motor="S145:CR010_AI", bombas=["S145CR010021:II", "S145CR010022:II"], tanque="S145CR010:TIT365"),
    "S145CR011": dict(pdit="S145:PDIT413", motor="S145:CR011_AI", bombas=["S145CR011021:II", "S145CR011022:II"], tanque="S145CR011:TIT415"),
}
FILTRO_H, FILTRO_HH = 450.0, 500.0     # kPa: alarma y alarma alta-alta del PDIT (por omisión; se pueden editar por sensor)
MOTOR_ON = 5.0                         # % de corriente: sobre esto el chancador está operando
BOMBA_ON = 2.0                         # A: sobre esto la bomba de lubricación está funcionando
PARTIDA_MIN = 10                       # min que se descartan tras la partida (la presión se acomoda)
TRAMO_MAX_H = 3.0                      # h: tramo más reciente que se usa para la tendencia
TRAMO_MIN_MIN = 20                     # min: tramo mínimo con el chancador operando para estimar
TASA_MIN = 3.0                         # kPa/h: bajo esto la presión se considera estable
R2_MIN = 0.6                           # ajuste mínimo para confiar en la tendencia
ETA_CRIT_H, ETA_WARN_H = 4.0, 12.0     # h hasta H: crítico / advertencia
PDIT_MIN_WARN = 150.0                  # kPa: bajo esto la extrapolación es poco confiable (solo se avisa si es crítico)
ACEITE_FRIO = 30.0                     # °C: aceite frío, la presión diferencial sube por viscosidad
# Filtro alto sin tendencia clara, solo secundarios. Historia 2023-2026 (docs/secundarios_analisis.md): 150
# detenciones por filtro; con la tendencia sola el aviso estaba visible 49-64 % de las 3 h previas, con esto 78-85 %.
FILTRO_PREV = 250.0                    # kPa: mediana sostenida que avisa aunque no haya tendencia
FILTRO_PREV_MIN = 30                   # min: ventana de la mediana (toda con el chancador operando)
FILTRO_PREV_EQUIPOS = ("S140CR002", "S140CR003", "S140CR004")


def _iso(seg: float) -> str:
    return datetime.fromtimestamp(seg, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _ultimo(puntos: List[list]):
    for t, v in reversed(puntos or []):
        if v is not None:
            return t, v
    return None, None


def _valor_fn(puntos: List[list]):
    """f(t) -> último valor válido a la fecha t (las señales PI se guardan solo al cambiar)."""
    pts = [(t, v) for t, v in (puntos or []) if v is not None]

    def f(t):
        lo, hi = 0, len(pts)
        while lo < hi:
            mid = (lo + hi) // 2
            if pts[mid][0] <= t:
                lo = mid + 1
            else:
                hi = mid
        return pts[lo - 1][1] if lo else None
    return f


def _ajuste(xs: List[float], ys: List[float]):
    """Recta por mínimos cuadrados: (pendiente, intercepto, R²)."""
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return 0.0, my, 0.0
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    a = my - b * mx
    sst = sum((y - my) ** 2 for y in ys)
    sse = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys))
    return b, a, (1 - sse / sst) if sst else 0.0


def _r2(ys: List[float], pred: List[float]) -> float:
    my = sum(ys) / len(ys)
    sst = sum((y - my) ** 2 for y in ys)
    sse = sum((y - p) ** 2 for y, p in zip(ys, pred))
    return (1 - sse / sst) if sst else 0.0


def _filtro_sostenido(eq: str, pdit: List[list], corr, inicio: float, t_fin: float) -> Optional[float]:
    """Mediana del PDIT en los últimos FILTRO_PREV_MIN min si llega a FILTRO_PREV con el chancador operando
    (pasada la partida) durante toda la ventana; si no, None. Solo chancadores secundarios."""
    a = t_fin - FILTRO_PREV_MIN * 60
    if eq not in FILTRO_PREV_EQUIPOS or inicio + PARTIDA_MIN * 60 > a:
        return None
    # Un valor por minuto: PI guarda el dato solo al cambiar
    f = _valor_fn(pdit)
    vs = [v for v in (f(a + 60 * k) for k in range(FILTRO_PREV_MIN + 1)) if v is not None]
    med = _mediana(vs) if len(vs) >= FILTRO_PREV_MIN * 2 // 3 else None
    return med if med is not None and med >= FILTRO_PREV else None


def evaluar_filtro(eq: str, cfg: dict, por_tag: Dict[str, dict]) -> Optional[dict]:
    pdit = (por_tag.get(cfg["pdit"].upper()) or {}).get("puntos") or []
    motor = (por_tag.get(cfg["motor"].upper()) or {}).get("puntos") or []
    if not pdit or not motor:
        return None
    t_fin, p_fin = _ultimo(pdit)
    if t_fin is None:
        return None
    corr = _valor_fn(motor)
    m_fin = corr(t_fin)
    if m_fin is None or m_fin <= MOTOR_ON:
        return None   # detenido: que suba la presión es normal
    # Inicio del tramo actual con el chancador operando (última partida)
    inicio = None
    for t, v in reversed([(t, v) for t, v in motor if v is not None and t <= t_fin]):
        if v <= MOTOR_ON:
            break
        inicio = t
    inicio = inicio if inicio is not None else motor[0][0]
    desde = max(inicio + PARTIDA_MIN * 60, t_fin - TRAMO_MAX_H * 3600)
    # Promedio cada 5 min del PDIT con el chancador operando, para quitar el ruido
    cajas: Dict[int, list] = {}
    for t, v in pdit:
        if v is not None and desde <= t <= t_fin and v > 0 and (corr(t) or 0) > MOTOR_ON:
            cajas.setdefault(int((t - desde) // 300), []).append((t, v))
    serie = [(sum(t for t, _ in c) / len(c), sum(v for _, v in c) / len(c)) for _, c in sorted(cajas.items())]
    if len(serie) < 6 or serie[-1][0] - serie[0][0] < TRAMO_MIN_MIN * 60:
        return None
    xs = [(t - t_fin) / 3600 for t, _ in serie]   # horas, 0 = ahora
    ys = [v for _, v in serie]
    # Recta y exponencial (recta sobre el logaritmo); se queda la que mejor ajusta
    bl, al, r2l = _ajuste(xs, ys)
    be, ae, _ = _ajuste(xs, [log(y) for y in ys])
    r2e = _r2(ys, [exp(ae + be * x) for x in xs])
    if r2e > r2l and be > 0:
        modelo, r2 = "exponencial", r2e
        p_ahora = exp(ae)
        tasa = be * p_ahora
        eta = lambda lim: log(lim / p_ahora) / be if lim > p_ahora else 0.0
    else:
        modelo, r2 = "lineal", r2l
        p_ahora = al
        tasa = bl
        eta = lambda lim: (lim - p_ahora) / bl if bl > 0 and lim > p_ahora else (0.0 if lim <= p_ahora else None)
    lim_h, lim_hh = limite(cfg["pdit"], "h", FILTRO_H), limite(cfg["pdit"], "hh", FILTRO_HH)
    eta_h = eta_hh = None
    con_tendencia = tasa >= TASA_MIN and r2 >= R2_MIN
    if con_tendencia:
        eta_h, eta_hh = eta(lim_h), eta(lim_hh)
        con_tendencia = eta_h is not None and eta_h <= ETA_WARN_H and (eta_h <= ETA_CRIT_H or p_fin >= PDIT_MIN_WARN)
    sostenido = None
    if not con_tendencia:
        eta_h = eta_hh = None
        sostenido = _filtro_sostenido(eq, pdit, corr, inicio, t_fin)
        if sostenido is None:
            return None
        nivel = "crit" if sostenido >= lim_h else "warn"
    else:
        nivel = "crit" if eta_h <= ETA_CRIT_H else "warn"
    # Contexto: chancador, bombas de lubricación y aceite del tanque
    bombas = []
    for i, tb in enumerate(cfg["bombas"], 1):
        _, vb = _ultimo((por_tag.get(tb.upper()) or {}).get("puntos") or [])
        if vb is not None:
            bombas.append(dict(tag=tb, n=i, amp=round(vb, 1), on=vb > BOMBA_ON))
    tanque = None
    if cfg.get("tanque"):
        _, tanque = _ultimo((por_tag.get(cfg["tanque"].upper()) or {}).get("puntos") or [])
    if sostenido is not None and sostenido < lim_h and tanque is not None and tanque < ACEITE_FRIO:
        return None   # aceite frío: la presión alta es por viscosidad, no por el filtro
    notas = []
    if bombas and not any(b["on"] for b in bombas):
        notas.append("ninguna bomba de lubricación funcionando")
        nivel = "crit"
    if tanque is not None and tanque < ACEITE_FRIO:
        notas.append(f"aceite frío ({tanque:.0f} °C): la presión puede estar alta por viscosidad")
    hora = lambda h: _iso(t_fin + h * 3600) if h is not None else None
    # Texto para el operador (formato de los reportes de la planta)
    n_cr = eq[1:4] + eq[4:]   # S140CR003 -> 140CR003
    sensor = cfg["pdit"].split(":")[-1]
    txt_bombas = ", ".join(f"bomba {20 + b['n']} en {b['amp']:.1f} [A]".replace(".", ",") for b in bombas if b["on"]) or "ninguna bomba funcionando"
    fmt = lambda v: f"{v:.1f}".replace(".", ",")
    a_las = lambda h: f" (≈ {_iso(t_fin + h * 3600)[11:16]})" if h and h > 0 else ""
    dur = lambda h: "ya superado" if h <= 0 else (f"{max(1, round(h * 60))} min" if h < 1 else f"{fmt(h)} h")
    if con_tendencia:
        cabeza = (f"presenta tendencia en alza ({fmt(tasa)} kPa/h), actualmente en {fmt(p_fin)} [kPa] "
                  f"con el chancador en operación ({fmt(m_fin)} %). ")
    else:
        cabeza = (f"se mantiene alto: mediana de {fmt(sostenido)} [kPa] en los últimos {FILTRO_PREV_MIN} min "
                  f"(aviso desde {FILTRO_PREV:.0f}) con el chancador en operación ({fmt(m_fin)} %), sin tendencia clara. ")
    texto = (f"{n_cr}: Sensor {sensor} de presión diferencial de filtro {cabeza}"
             f"Corriente de {txt_bombas}"
             + (f"; aceite del tanque en {fmt(tanque)} [°C]" if tanque is not None else "") + ". ")
    if con_tendencia:
        texto += (f"Alcanzaría H ({lim_h:.0f} kPa) en {dur(eta_h)}{a_las(eta_h)}"
                  + (f" y HH ({lim_hh:.0f} kPa) en {dur(eta_hh)}{a_las(eta_hh)}" if eta_hh is not None else "") + ". ")
    texto += "Programar detención para cambio de filtros."
    if notas:
        texto += " Ojo: " + "; ".join(notas) + "."
    hallazgos, _, ctx = _cruce_senales(eq, por_tag, t_fin - 3600, t_fin, t_fin, t_fin, senales=("presion", "temperaturas"))
    texto += _texto_cruce(hallazgos)
    # Series para el gráfico: promedios de 5 min de las últimas 12 h de cada sensor involucrado
    def serie_5min(tag):
        pts = (por_tag.get((tag or "").upper()) or {}).get("puntos") or []
        cajas: Dict[int, list] = {}
        for t, v in pts:
            if v is not None and t_fin - 12 * 3600 <= t <= t_fin:
                cajas.setdefault(int(t // 300), []).append(v)
        return [[k * 300 + 150, round(sum(c) / len(c), 1)] for k, c in sorted(cajas.items())]
    series = [dict(tag=cfg["pdit"], nombre=f"{sensor} [kPa]", eje="kPa", puntos=serie_5min(cfg["pdit"])),
              dict(tag=cfg["motor"], nombre="Corriente chancador [%]", eje="otro", puntos=serie_5min(cfg["motor"]))]
    for b in bombas:
        series.append(dict(tag=b["tag"], nombre=f"Bomba {20 + b['n']} [A]", eje="otro", puntos=serie_5min(b["tag"])))
    if cfg.get("tanque"):
        series.append(dict(tag=cfg["tanque"], nombre=f"{cfg['tanque'].split(':')[-1]} aceite tanque [°C]", eje="otro", puntos=serie_5min(cfg["tanque"])))
    return dict(texto=texto, series=series, t_seg=t_fin, tipo="filtro_saturacion", equipo=eq, tag=cfg["pdit"], nivel=nivel, valor=round(p_fin, 1), t=_iso(t_fin),
                tasa=round(tasa, 1), modelo=modelo, r2=round(r2, 2), desde=_iso(serie[0][0]),
                sostenido=round(sostenido, 1) if sostenido is not None else None,
                eta_h=round(eta_h, 2) if eta_h is not None else None, eta_hh=round(eta_hh, 2) if eta_hh is not None else None,
                hora_h=hora(eta_h), hora_hh=hora(eta_hh), limite_h=lim_h, limite_hh=lim_hh,
                motor=round(m_fin, 1), bombas=bombas, tanque=round(tanque, 1) if tanque is not None else None, notas=notas)


# ---------------------------------------------------------------------------------------------
# Anillo de rebote
# ---------------------------------------------------------------------------------------------
# Sensores de vibración del anillo de rebote (A-D) de cada chancador; el CR010 y CR011 vienen en PI
# con prefijo S140 aunque son del área 145.
CHANCADORES_ANILLO = {
    "S140CR002": "S140CR002:VIT005", "S140CR003": "S140CR003:VIT055", "S140CR004": "S140CR004:VIT105",
    "S145CR006": "S145CR006:VIT155", "S145CR007": "S145CR007:VIT205", "S145CR008": "S145CR008:VIT255",
    "S145CR009": "S145CR009:VIT305", "S145CR010": "S140CR010:VIT355", "S145CR011": "S140CR011:VIT405",
}
# Velocidad de los alimentadores que descargan a cada chancador (%)
ALIMENTADORES = {
    "S140CR002": ["S130FE002:SIT081", "S130FE003:SIT091"], "S140CR003": ["S130FE004:SIT001", "S130FE005:SIT011"],
    "S140CR004": ["S140FE006:SIT101", "S140FE007:SIT111"], "S145CR006": ["S145FE010:SIT021"],
    "S145CR007": ["S145FE011:SIT041"], "S145CR008": ["S145FE012:SIT061"], "S145CR009": ["S145FE013:SIT081"],
    "S145CR010": ["S145FE014:SIT101"], "S145CR011": ["S145FE015:SIT121"],
}
FEEDER_ON = 5.0           # %: sobre esto el alimentador está entregando
VIB_H = 40.0              # %: alarma H de vibración del anillo (sobre esto el evento es crítico)
VIB_PICO = 15.0           # %: mínimo para considerar un peak (lo normal es 3-8 %)
VIB_FACTOR = 2.5          # el peak debe ser al menos 2,5 veces la mediana de la media hora previa
VIB_SENSORES_MIN = 2      # sensores con peak a la vez
VIB_SENSORES_FUERTE = 3   # sensores sobre VIB_H: con esto se avisa aunque la corriente no pase 100 % ni haya filtros de carga
VIB_JUNTAR_SEG = 120      # peaks separados por menos de esto son el mismo evento
VIB_BASE_SEG = 1800       # ventana previa para la mediana de cada sensor
VIB_DESPUES_SEG = 360     # ventana posterior (1-6 min) para la mediana de cada sensor
OTRO_CR_SEG = 600         # salto de anillo en otro chancador hasta 10 min antes: se menciona
CARGA_RECIENTE_SEG = 900  # alimentador partido hace menos de esto: el evento fue al recibir carga
CARGA_EXCLUYE_SEG = 300   # advertencias (corriente < 100 %): se descartan solo si el alimentador partió hace menos de esto
MOTOR_PREVIO_SEG = 300    # el chancador debe venir operando al menos 5 min (no es la partida)
UPH_ON = 10.0             # %: UPH activada
EVENTOS_MAX = 3           # eventos más recientes que se informan por chancador
# Criterios de Gustavo (revisión de 126 eventos de 30 días): sin peak de corriente sobre 100 % no es salto de anillo.
CORR_PEAK = 100.0                      # % de corriente: mínimo que debe alcanzar el motor en el evento
VACIO_CORR = 45.0                      # %: corriente previa bajo esto = chancador en vacío
ALIM_MIN = 10.0                        # %: suma de velocidad de alimentadores bajo esto = sin carga (operación en vacío)
DETENCION_SEG = 60                     # s: motor bajo MOTOR_ON dentro de esto tras el peak = detención abrupta
SOSTENIDO_SEG = 90                     # s: vibración sobre la mitad de su máximo por más de esto = no es puntual
AJUSTE_SETTING_MM = 1.0                # mm: cambio de setting (±30 min) que indica procedimiento de ajuste con UPH
GRAF_SEG = 1800           # ±30 min alrededor del evento en el gráfico
_RE_UPH = re.compile(r"^14[05]_CH\d_L\d[_:]CR0*(\d+?)01_AI$")


def _mediana(vs: List[float]) -> Optional[float]:
    vs = sorted(vs)
    n = len(vs)
    if not n:
        return None
    return vs[n // 2] if n % 2 else (vs[n // 2 - 1] + vs[n // 2]) / 2


def _en(puntos: List[list], a: float, b: float) -> List[tuple]:
    """Puntos válidos con a <= t <= b (puntos ordenados por tiempo)."""
    lo = bisect_left(puntos, a, key=lambda p: p[0])
    out = []
    for t, v in puntos[lo:]:
        if t > b:
            break
        if v is not None:
            out.append((t, v))
    return out


def _escalon(puntos: List[list], a: float, b: float) -> List[list]:
    """Serie escalonada en [a, b]: PI guarda el setting solo al cambiar, así que se
    agrega el último valor previo en a y el vigente en b para que la línea cruce el gráfico."""
    dentro = [[t, round(v, 2)] for t, v in _en(puntos, a, b)]
    previo = [v for t, v in puntos if t < a and v is not None]
    if previo:
        dentro.insert(0, [a, round(previo[-1], 2)])
    if dentro:
        dentro.append([b, dentro[-1][1]])
    return dentro


def _en_crudo(puntos: List[list], a: float, b: float) -> List[tuple]:
    """Todos los puntos (incluso Bad input = None) con a <= t <= b."""
    lo = bisect_left(puntos, a, key=lambda p: p[0])
    out = []
    for t, v in puntos[lo:]:
        if t > b:
            break
        out.append((t, v))
    return out


def _hay_bad(puntos: List[list], a: float, b: float) -> bool:
    lo = bisect_left(puntos, a, key=lambda p: p[0])
    for t, v in puntos[lo:]:
        if t > b:
            break
        if v is None:
            return True
    return False


def _activaciones_uph(uph: List[list]) -> List[list]:
    """Activaciones de la UPH (tramos sobre UPH_ON): [inicio, fin, máximo]."""
    act, ini, vmax = [], None, 0.0
    for t, v in uph:
        if v is None:
            continue
        if v > UPH_ON:
            if ini is None:
                ini, vmax = t, v
            vmax = max(vmax, v)
        elif ini is not None:
            act.append([ini, t, vmax])
            ini = None
    if ini is not None:
        act.append([ini, uph[-1][0], vmax])
    return act


def _ajuste_en_activacion(zi: List[list], zf, a: float, b: float):
    """Cambio de setting durante una activación de la UPH o justo después (desde 1 min antes hasta
    UPH_AJUSTE_POST_SEG después): la activación es parte del ajuste de setting. Devuelve (antes, después) o None."""
    z0 = zf(a - 60) if zf else None
    if z0 is None:
        return None
    vs = [v for _, v in _en(zi, a - 60, b + UPH_AJUSTE_POST_SEG) if v is not None]
    if not vs or max(abs(v - z0) for v in vs) < UPH_AJUSTE_MM:
        return None
    return z0, vs[-1]


def evaluar_anillo(eq: str, pref_vit: str, motor_tag: str, por_tag: Dict[str, dict]) -> List[dict]:
    n_cr = int(eq[-3:])
    sensores = {}
    for letra in "ABCD":
        tag = f"{pref_vit}{letra}"
        pts = sorted((por_tag.get(tag.upper()) or {}).get("puntos") or [], key=lambda p: p[0])
        if pts:
            sensores[tag] = pts
    motor = sorted((por_tag.get(motor_tag.upper()) or {}).get("puntos") or [], key=lambda p: p[0])
    if len(sensores) < VIB_SENSORES_MIN or not motor:
        return []
    corr = _valor_fn(motor)
    # Peaks de cada sensor: sobre VIB_PICO y VIB_FACTOR veces su nivel de referencia: el mayor entre la
    # mediana de la media hora previa y la de los minutos siguientes, para que un cambio de nivel sostenido
    # (ej. al empezar a recibir carga) no cuente como peak. Las medianas se calculan sobre la mediana de
    # cada minuto (rápido aunque haya miles de puntos sobre VIB_PICO).
    peaks = []
    for tag, pts in sensores.items():
        por_min: Dict[int, list] = {}
        for t, v in pts:
            if v is not None:
                por_min.setdefault(int(t // 60), []).append(v)
        med_min = {m: _mediana(vs) for m, vs in por_min.items()}
        cache: Dict[int, tuple] = {}

        def referencia(m):
            if m not in cache:
                previa = [med_min[k] for k in range(m - VIB_BASE_SEG // 60, m) if k in med_min]
                sig = [med_min[k] for k in range(m + 2, m + VIB_DESPUES_SEG // 60 + 1) if k in med_min]
                cache[m] = (_mediana(previa), _mediana(sig))
            return cache[m]
        for t, v in pts:
            if v is None or v < VIB_PICO:
                continue
            base, despues = referencia(int(t // 60))
            if base is None or v < VIB_FACTOR * max(base, despues or 0, 2.0):
                continue
            peaks.append((t, tag))
    if not peaks:
        return []
    peaks.sort()
    grupos, g = [], [peaks[0]]
    for p in peaks[1:]:
        if p[0] - g[-1][0] <= VIB_JUNTAR_SEG:
            g.append(p)
        else:
            grupos.append(g)
            g = [p]
    grupos.append(g)
    # Setting (ZI) y corriente de la UPH del chancador
    pref_zi = f"S14{0 if n_cr <= 4 else 5}CR{n_cr:03d}:ZI"
    zi_tag = next((t for t in sorted(por_tag) if t.startswith(pref_zi)), None)
    zi = _valor_fn((por_tag.get(zi_tag) or {}).get("puntos") or []) if zi_tag else None
    zi_pts = sorted((p for p in (por_tag.get(zi_tag) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0]) if zi_tag else []
    uph_tag = next((t for t in sorted(por_tag) if (m := _RE_UPH.match(t)) and int(m.group(1)) == n_cr), None)
    uph = sorted((por_tag.get(uph_tag) or {}).get("puntos") or [], key=lambda p: p[0]) if uph_tag else []
    activaciones = _activaciones_uph(uph)
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    eventos = []
    for g in grupos:
        con_peak = {tag for _, tag in g}
        if len(con_peak) < VIB_SENSORES_MIN:
            continue
        t_ini, t_fin = g[0][0], g[-1][0]
        # Chancador operando desde antes (en la partida la vibración también se mueve)
        previo = _en(motor, t_ini - MOTOR_PREVIO_SEG, t_ini - 30)
        m_antes = corr(t_ini - MOTOR_PREVIO_SEG)
        if m_antes is None or m_antes <= MOTOR_ON or not previo or min(v for _, v in previo) <= MOTOR_ON:
            continue
        # Máximo de cada sensor en el evento (y si tuvo Bad input)
        det = []
        for tag, pts in sensores.items():
            vals = _en(pts, t_ini - 60, t_fin + 60)
            det.append(dict(tag=tag, sensor=tag.split(":")[-1], max=round(max(v for _, v in vals), 1) if vals else None,
                            peak=tag in con_peak, bad=_hay_bad(pts, t_ini - 60, t_fin + 60)))
        t_peak, v_peak, tag_peak = max(((t, v, tag) for tag, pts in sensores.items() for t, v in _en(pts, t_ini - 60, t_fin + 60)), key=lambda x: x[1])
        cm = _en(motor, t_ini - 300, t_fin + 300)
        m_max = max(v for _, v in cm) if cm else None
        m_base = _mediana([v for _, v in _en(motor, t_ini - VIB_BASE_SEG, t_ini - 60) if v > MOTOR_ON])
        m_desp = corr(t_fin + 180)
        setting = zi(t_ini) if zi else None
        cu = _en(uph, t_ini - 120, t_fin + 300)
        uph_max = max(v for _, v in cu) if cu else None
        uph_act = uph_max is not None and uph_max > UPH_ON
        # Activaciones de la UPH en la ventana del evento: las que ocurren durante un cambio de setting o justo
        # antes de que PI lo registre son parte del ajuste, no un evento propio, y no agravan la alarma
        # (Gustavo, 11-12-2026: CR008 11:05, UPH 106 % al ajustar el setting de 22,13 a 20,49 mm).
        uph_propia, uph_ajuste = False, []
        for ua, ub, uv in activaciones:
            if ub < t_ini - 120 or ua > t_fin + 300:
                continue
            aj = _ajuste_en_activacion(zi_pts, zi, ua, ub)
            if aj:
                uph_ajuste.append((ua, uv, aj))
            else:
                uph_propia = True
        if not uph_act:
            uph_propia, uph_ajuste = False, []
        # Alimentadores: velocidad antes del evento, en el evento y 3 min después
        feeders = []
        for ft in ALIMENTADORES.get(eq, []):
            fp = sorted((por_tag.get(ft.upper()) or {}).get("puntos") or [], key=lambda p: p[0])
            if not fp:
                continue
            ff = _valor_fn(fp)
            fb = _mediana([v for _, v in _en(fp, t_ini - 600, t_ini - 60)])
            fe, fd = ff(t_peak), ff(t_fin + 180)
            # Partida del alimentador (paso de detenido a entregando) en los minutos previos al evento
            partida = None
            for t, v in _en(fp, t_peak - CARGA_RECIENTE_SEG, t_peak)[::-1]:
                if v <= FEEDER_ON:
                    break
                partida = t
            if partida is not None and (ff(partida - 30) or 0) > FEEDER_ON:
                partida = None
            feeders.append(dict(tag=ft, nombre=ft.split(":")[0][1:].replace("FE", "-FE-"), puntos=fp,
                                antes=round(fb, 1) if fb is not None else None, evento=round(fe, 1) if fe is not None else None,
                                despues=round(fd, 1) if fd is not None else None, partida=_iso(partida) if partida else None,
                                partida_seg=partida))
        # Clasificación según los criterios de la planta
        if m_max is None:
            continue
        n40 = sum(1 for d in det if d["max"] is not None and d["max"] >= limite(d["tag"], "h", VIB_H))
        nbad = sum(1 for d in det if d["bad"])
        alim = sum(max(f["evento"] or 0, 0) for f in feeders)
        t_corr = max(cm, key=lambda p: p[1])[0]
        detiene = next((t for t, v in _en(motor, t_peak, t_peak + DETENCION_SEG) if v <= MOTOR_ON), None)
        t_bad = [t for pts in sensores.values() for t, v in _en_crudo(pts, t_peak - 300, t_peak + 300) if v is None]
        sostenido = 0
        for d in det:
            if d["max"] is not None and d["max"] >= limite(d["tag"], "h", VIB_H):
                # Tramo continuo sobre la mitad del máximo alrededor del peak (otro peak minutos después no cuenta)
                w = _en(sensores[d["tag"]], t_peak - 300, t_peak + 300)
                if w:
                    i = j = max(range(len(w)), key=lambda k: w[k][1])
                    while i > 0 and w[i - 1][1] >= 0.5 * d["max"]:
                        i -= 1
                    while j < len(w) - 1 and w[j + 1][1] >= 0.5 * d["max"]:
                        j += 1
                    sostenido = max(sostenido, w[j][0] - w[i][0])
        zr = [v for _, v in _en(sorted((por_tag.get(zi_tag) or {}).get("puntos") or [], key=lambda p: p[0]), t_peak - 1800, t_peak + 1800)] if zi_tag else []
        ajuste = uph_act and len(zr) > 1 and max(zr) - min(zr) >= AJUSTE_SETTING_MM
        motivo = None
        baja = m_max < CORR_PEAK
        if baja:
            # Sin peak de corriente sobre 100 %: solo advertencia, y solo con el criterio de vibración
            # ni al comenzar a recibir carga (partida de alimentador) ni en vacío
            if not (n40 >= 2 or (n40 and nbad)):
                continue
            # Partida del alimentador: solo en los primeros minutos (ej. CR010 09-12-2026 10:57, peak 7,6 min después de la partida)
            # Con VIB_SENSORES_FUERTE o más sensores sobre 40 % se avisa siempre (Gustavo, 09-12-2026)
            if n40 < VIB_SENSORES_FUERTE and (
                    any(f["partida_seg"] is not None and t_peak - f["partida_seg"] < CARGA_EXCLUYE_SEG for f in feeders)
                    or (feeders and alim < ALIM_MIN) or (m_base or 0) < VACIO_CORR):
                continue
        elif feeders and alim < ALIM_MIN:
            motivo = "sin alimentación (operación en vacío)"
        elif detiene is not None and (not t_bad or min(t_bad) >= t_corr):
            motivo = "detención abrupta del motor"
        elif sostenido >= SOSTENIDO_SEG:
            motivo = "vibración sostenida, no puntual"
        elif ajuste and not nbad:
            continue
        if baja:
            nivel = "warn"
        elif motivo:
            if not nbad:
                continue
            nivel = "warn"     # no es salto de anillo, pero las pérdidas de señal siempre se informan
        elif n40 >= 2 or nbad >= 2 or (n40 and nbad) or (nbad and uph_propia):
            nivel = "crit"
        elif nbad:
            nivel = "warn"
        else:
            continue
        # Texto (formato de los reportes de la planta)
        sens = ", ".join(f"{d['sensor']} Bad input momentáneo" if d["max"] is None else
                         f"{d['sensor']} {fmt(d['max'])} [%]" + (" con Bad input momentáneo" if d["bad"] else "")
                         for d in det if d["max"] is not None or d["bad"])
        carga = next((f for f in feeders if f["partida"]), None)
        texto = (f"{eq[1:]}: Anillo de rebote presenta peak de vibración"
                 + (f" al comenzar a recibir carga (alimentador {carga['nombre']} parte a las {carga['partida'][11:16]})" if carga else "")
                 + f" en sensores: {sens}.")
        if m_max is not None:
            texto += f" Corriente de motor alcanza {fmt(m_max)} [%]"
            if m_base:
                texto += f" (antes {fmt(m_base)} %)"
            if m_base and m_desp is not None and m_desp < 0.7 * m_base:
                texto += f" y luego baja a {fmt(m_desp)} [%]"
            texto += "."
        for f in feeders:
            if f["evento"] is None:
                continue
            texto += f" Alimentador {f['nombre']} en {fmt(f['evento'])} [%]"
            if f["antes"] is not None and abs(f["antes"] - f["evento"]) >= 5:
                texto += f" (antes {fmt(f['antes'])} %)"
            if f["evento"] > FEEDER_ON and f["despues"] is not None and f["despues"] <= FEEDER_ON:
                texto += ", se detiene tras el evento"
            elif f["evento"] <= FEEDER_ON:
                texto += ", detenido"
            texto += "."
        if uph_propia:
            texto += f" Con activación de UPH ({fmt(uph_max)} %)."
        elif uph_ajuste:
            ua, uv, (z0, z1) = max(uph_ajuste, key=lambda x: x[1])
            texto += (f" Activación de UPH ({fmt(uv)} %) a las {_iso(ua)[11:16]} por ajuste de setting"
                      f" ({fmt(z0, 2)} → {fmt(z1, 2)} [mm]); no es un evento propio de la UPH.")
        if baja:
            texto += f" Corriente bajo {fmt(CORR_PEAK, 0)} %: advertencia, verificar otros parámetros."
        elif motivo:
            texto += f" Pérdida de señal informada; no se considera salto de anillo: {motivo}."
        elif nivel == "warn":
            texto += " Pérdida de señal en un sensor: verificar otros parámetros."
        # Series del gráfico: ±30 min, en crudo (los promedios borran el peak)
        a, b = t_ini - GRAF_SEG, t_fin + GRAF_SEG
        hallazgos, extra, ctx = _cruce_senales(eq, por_tag, t_ini - CRUCE_EVENTO_SEG, t_fin + CRUCE_EVENTO_SEG, a, b)
        texto += _texto_cruce(hallazgos)
        crudo = lambda pts: [[t, round(v, 2)] for t, v in _en(pts, a, b)]
        series = [dict(tag=tag, nombre=f"{tag.split(':')[-1]} [%]", eje="vib", puntos=crudo(pts)) for tag, pts in sensores.items()]
        series.append(dict(tag=motor_tag, nombre="Corriente chancador [%]", eje="otro", puntos=crudo(motor)))
        if zi_tag:
            series.append(dict(tag=zi_tag, nombre=f"Setting {zi_tag.split(':')[-1]} [mm]", eje="otro", puntos=crudo((por_tag.get(zi_tag) or {}).get("puntos") or [])))
        for f in feeders:
            series.append(dict(tag=f["tag"], nombre=f"Velocidad {f['nombre']} [%]", eje="otro", puntos=crudo(f.pop("puntos"))))
        if uph_tag:
            series.append(dict(tag=uph_tag, nombre="Corriente UPH [%]", eje="otro", puntos=crudo(uph)))
        series += [x for x in extra if x["tag"] != zi_tag]
        eventos.append(dict(texto=texto, series=series, contexto=ctx, t_seg=t_peak, tipo="anillo_rebote", equipo=eq, tag=tag_peak, nivel=nivel,
                            valor=round(v_peak, 1), t=_iso(t_peak), limite_h=VIB_H, sensores=det, n_peak=len(con_peak),
                            motor_max=round(m_max, 1) if m_max is not None else None, motivo=motivo, motor_base=round(m_base, 1) if m_base else None,
                            setting=round(setting, 2) if setting is not None else None, uph=uph_propia,
                            uph_ajuste=bool(uph_ajuste) and not uph_propia, al_recibir_carga=bool(carga),
                            uph_max=round(uph_max, 1) if uph_max is not None else None, alimentadores=feeders, g_desde=a, g_hasta=b))
    return eventos[-EVENTOS_MAX:]


# ===== Corriente alta con peaks reiterados sobre 100 % (chancadores secundarios y terciarios) =====
# Peak con carga: la corriente pasa 100 % viniendo de carga (no de partida ni vacío); se vuelve a contar
# solo después de bajar de PEAK_REARME. Lo normal de cada chancador es distinto (CR006 tiene ~40 peaks al
# día, CR008 ~11): el umbral es el percentil 98 del conteo en 60 min de septiembre a noviembre de 2026 (mínimo 3)
# (Gustavo, 06-12-2026: el 99,5 no alarmaba CR004 con 9-13 peaks por hora).
PEAKS_UMBRAL = {"S140CR002": 3, "S140CR003": 9, "S140CR004": 9, "S145CR006": 14, "S145CR007": 12,
                "S145CR008": 6, "S145CR009": 9, "S145CR010": 8, "S145CR011": 12}
CARGA_CHANCADOR = {"S140CR002": 43.0, "S140CR003": 43.0, "S140CR004": 44.0, "S145CR006": 34.0, "S145CR007": 34.0,
                   "S145CR008": 34.0, "S145CR009": 35.0, "S145CR010": 36.0, "S145CR011": 35.0}
# Señales que se cruzan con los peaks: setting, pesómetro de la línea y presión de entrada de aceite
ZI_CHANCADOR = {"S140CR002": "S140CR002:ZI016", "S140CR003": "S140CR003:ZI066", "S140CR004": "S140CR004:ZI116",
                "S145CR006": "S145CR006:ZI166", "S145CR007": "S145CR007:ZI266", "S145CR008": "S145CR008:ZI266",
                "S145CR009": "S145CR009:ZI316", "S145CR010": "S145CR010:ZI366", "S145CR011": "S145CR011:ZI416"}
PIT_ENTRADA = {"S140CR002": "S140CR002:PIT010", "S140CR003": "S140CR003:PIT060", "S140CR004": "S140CR004:PIT110",
               "S145CR006": "S145CR006:PIT160", "S145CR007": "S145CR007:PIT210", "S145CR008": "S145CR008:PIT260",
               "S145CR009": "S145CR009:PIT310_R", "S145CR010": "S140CR010:PIT360", "S145CR011": "S140CR011:PIT410"}
# Pesómetros de las líneas (Gustavo, 06-12-2026): línea 1 CR002/006/007, línea 2 CR003/008/009, línea 3 CR004/010/011
PESOMETRO_LINEA = {"S140CR002": ("S130CV002:WIT076", "130-CV-002", 1), "S145CR006": ("S130CV002:WIT076", "130-CV-002", 1),
                   "S145CR007": ("S130CV002:WIT076", "130-CV-002", 1), "S140CR003": ("S130CV003:WIT026", "130-CV-003", 2),
                   "S145CR008": ("S130CV003:WIT026", "130-CV-003", 2), "S145CR009": ("S130CV003:WIT026", "130-CV-003", 2),
                   "S140CR004": ("S140CV004:WIT126", "130-CV-004", 3), "S145CR010": ("S140CV004:WIT126", "130-CV-004", 3),
                   "S145CR011": ("S140CV004:WIT126", "130-CV-004", 3)}
SETTING_CAMBIO_MM = 0.2    # mm: cambio de setting que se informa
# Temperaturas de cada chancador (nombre corto, límite H): excéntrica 75 °C; contraeje, socket liner, retorno y entrada 54 °C
_T = lambda exc, ctr, soc, ret, ent: [(exc, "excéntrica", 75.0), (ctr, "contraeje", 54.0), (soc, "socket liner", 54.0),
                                     (ret, "aceite retorno", 54.0), (ent, "aceite entrada", 54.0)]
TEMPS_CHANCADOR = {
    "S140CR002": _T("S140CR002:TT007", "S140CR002:TIT009", "S140CR002:TT008", "S140CR002:TIT011", "S140CR002:TIT012"),
    "S140CR003": _T("S140CR003:TIT057", "S140CR003:TIT059", "S140CR003:TIT058", "S140CR003:TIT061", "S140CR003:TIT062"),
    "S140CR004": _T("S140:TIT107", "S140:TIT109", "S140:TIT108", "S140CR004:TIT111", "S140CR004:TIT112"),
    "S145CR006": _T("S145CR006:TIT157", "S145CR006:TIT159", "S145CR006:TIT158", "S145CR006:TIT161", "S145CR006:TIT162"),
    "S145CR007": _T("S145CR007:TIT207", "S145CR007:TIT209", "S145CR007:TIT208", "S145CR007:TIT211", "S145CR007:TIT212"),
    "S145CR008": _T("S145CR008:TIT257", "S145CR008:TIT259", "S145CR008:TIT258", "S145CR008:TIT261", "S145CR008:TIT262"),
    "S145CR009": _T("S145CR009:TIT307", "S145CR009:TIT309", "S145CR009:TIT308", "S145CR009:TIT311", "S145CR009:TIT312"),
    "S145CR010": _T("S145CR010:TIT357", "S145CR010:TIT359", "S145CR010:TIT358", "S145CR010:TIT361", "S145CR010:TIT362"),
    "S145CR011": _T("S145CR011:TIT407", "S145CR011:TIT409", "S145CR011:TIT408", "S145CR011:TIT411", "S145CR011:TIT412"),
}
TEMP_ALZA = 3.0            # °C: alza (máximo del episodio − promedio de la hora previa) que se informa
TEMP_MAX_VALIDA = 120.0    # °C: sobre esto es un peak de señal, no temperatura
PESOMETRO_VAR = 10.0            # %: variación del tonelaje de la línea frente a la hora previa
PRESION_VAR = 10.0              # %: variación de la presión de entrada (el mínimo se nombra si cae el doble)
PRIMARIO_TAG = "S110CR001:II"   # corriente del chancador primario
PRIMARIO_CARGA = 39.0           # %: primario con carga desde 39 % (igual que el contador de procesador.py)
PRIMARIO_ALZA = 5.0             # puntos %: alza del promedio con carga frente a la hora previa
CRUCE_EVENTO_SEG = 300          # s: en eventos puntuales (salto de anillo, UPH) se mira ±5 min del evento
PEAK_REARME = 95.0         # %: tras un peak, la corriente debe bajar de esto para contar otro
PEAKS_VENTANA = 3600       # s: ventana del conteo
PEAKS_MEDIANA = 85.0       # %: mediana mínima de la corriente en la ventana (operando con corriente alta)
PEAKS_CRIT_SEG = 3600      # s: condición sostenida por esto o más = crítica
PEAKS_UNIR_SEG = 5400      # s: tramos separados por menos de esto (1,5 h) son el mismo episodio


def _cruce_senales(eq: str, por_tag: Dict[str, dict], t_ep: float, fin: float, a: float, b: float,
                   senales=("setting", "pesometro", "presion", "temperaturas", "primario")):
    """Cruce dinámico con sensores relacionados (Gustavo, 06-12-2026: "no debe ser un análisis fijo, sino
    dinámico acorde a los cambios en las señales"). Compara el evento [t_ep, fin] con la hora previa y
    devuelve solo las señales que cambiaron: (hallazgos para el texto, series para el gráfico en [a, b], contexto)."""
    pts = lambda tag: sorted((p for p in (por_tag.get((tag or "").upper()) or {}).get("puntos") or [] if p[1] is not None),
                             key=lambda p: p[0])
    prom = lambda xs: sum(xs) / len(xs) if xs else None
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    series_extra, contexto = [], {}
    # Si el chancador partió en la hora previa, presión y temperaturas cambian por la partida misma
    motor_tag = (CHANCADORES_FILTRO.get(eq) or {}).get("motor")
    if motor_tag and any(v <= MOTOR_ON for _, v in _en(pts(motor_tag), t_ep - 3600, fin)):
        senales = tuple(x for x in senales if x not in ("presion", "temperaturas"))
        contexto["partida_reciente"] = True
    t_prev = t_ep - 3600
    hallazgos = []
    serie = lambda tag, nombre, p, d=1: series_extra.append(dict(tag=tag, nombre=nombre, eje="propia",
                                                                  puntos=[[t, round(v, d)] for t, v in _en(p, a, b)]))
    # Setting: cambio de al menos SETTING_CAMBIO_MM desde la hora previa
    zi_tag = ZI_CHANCADOR.get(eq) if "setting" in senales else None
    zi = [p for p in pts(zi_tag) if p[0] <= fin]     # el evento puede ser de horas atrás
    if zi:
        z_act = zi[-1][1]
        contexto["setting"] = round(z_act, 2)
        cambio = next(((t, v) for t, v in reversed(zi) if abs(v - z_act) >= SETTING_CAMBIO_MM), None)
        if cambio:
            t_c = next((t for t, v in zi if t > cambio[0] and abs(v - z_act) < SETTING_CAMBIO_MM), cambio[0])
            contexto["setting_cambio"] = dict(t=_iso(t_c), desde=round(cambio[1], 2))
            if t_c >= t_prev:
                hallazgos.append(f"setting cambiado a las {_iso(t_c)[11:16]} de {fmt(cambio[1], 2)} a {fmt(z_act, 2)} [mm]"
                                 + (" durante el episodio" if t_c >= t_ep else ""))
                series_extra.append(dict(tag=zi_tag, nombre=f"Setting {zi_tag.split(':')[-1]} [mm]", eje="propia", puntos=_escalon(zi, a, b)))
    # Pesómetro de la línea: variación del tonelaje frente a la hora previa
    pes = PESOMETRO_LINEA.get(eq) if "pesometro" in senales else None
    if pes:
        wp = pts(pes[0])
        en_ep, antes = prom([v for _, v in _en(wp, t_ep, fin)]), prom([v for _, v in _en(wp, t_prev, t_ep)])
        if en_ep is not None and antes:
            var = (en_ep / antes - 1) * 100
            contexto["pesometro"] = dict(tag=pes[0], episodio=round(en_ep), antes=round(antes), variacion=round(var, 1))
            if abs(var) >= PESOMETRO_VAR:
                miles = lambda v: f"{v:,.0f}".replace(",", ".")
                hallazgos.append(f"pesómetro línea {pes[2]} ({pes[1]}) {'subió' if var > 0 else 'bajó'} {abs(var):.0f} %"
                                 f" ({miles(antes)} → {miles(en_ep)} [t/h])")
                serie(pes[0], f"Pesómetro {pes[1]} [t/h]", wp)
    # Presión de entrada de aceite: variación del promedio o caída del mínimo frente a la hora previa
    pit_tag = PIT_ENTRADA.get(eq) if "presion" in senales else None
    pp = pts(pit_tag)
    p_ep, p_antes = [v for _, v in _en(pp, t_ep, fin)], prom([v for _, v in _en(pp, t_prev, t_ep)])
    if pit_tag and p_ep and p_antes:
        p_prom, var = prom(p_ep), (prom(p_ep) / p_antes - 1) * 100
        contexto["presion_entrada"] = dict(promedio=round(p_prom, 1), minimo=round(min(p_ep), 1), maximo=round(max(p_ep), 1),
                                           antes=round(p_antes, 1), variacion=round(var, 1))
        if abs(var) >= PRESION_VAR or min(p_ep) <= p_antes * (1 - 2 * PRESION_VAR / 100):
            hallazgos.append(f"presión entrada aceite {'subió' if var > 0 else 'bajó'} de {fmt(p_antes)} a {fmt(p_prom)} [kPa]"
                             f" (mín {fmt(min(p_ep))}, máx {fmt(max(p_ep))})")
            serie(pit_tag, f"Presión entrada aceite {pit_tag.split(':')[-1]} [kPa]", pp)
    # Temperaturas: máximo del episodio sobre la media de la hora previa + TEMP_ALZA, o sobre su alarma
    alzas = []
    for t_tag, nombre, lim in (TEMPS_CHANCADOR.get(eq, []) if "temperaturas" in senales else []):
        tp = [p for p in pts(t_tag) if p[1] < TEMP_MAX_VALIDA]
        t_ep_v, t_antes = [v for _, v in _en(tp, t_ep, fin)], prom([v for _, v in _en(tp, t_prev, t_ep)])
        if not t_ep_v or t_antes is None:
            continue
        t_max = max(t_ep_v)
        if t_max - t_antes >= TEMP_ALZA or t_antes < lim <= t_max:
            alzas.append(dict(tag=t_tag, nombre=nombre, antes=round(t_antes, 1), maximo=round(t_max, 1), limite=lim))
            hallazgos.append(f"alza de temperatura {nombre} {fmt(t_antes)} → {fmt(t_max)} [°C]"
                             + (f" (sobre H {fmt(lim, 0)} °C)" if t_max >= lim else ""))
            serie(t_tag, f"Temp. {nombre} [°C]", tp)
    contexto["alzas_temperatura"] = alzas
    # Chancador primario: un alza de su corriente indica cambio en el material procesado
    # (dureza, granulometría) que también afecta a secundarios y terciarios
    prim = [p for p in pts(PRIMARIO_TAG) if p[1] >= PRIMARIO_CARGA] if "primario" in senales else []
    c_ep, c_antes = [v for _, v in _en(prim, t_ep, fin)], prom([v for _, v in _en(prim, t_prev, t_ep)])
    if c_ep:
        c_prom, n_p, arm = prom(c_ep), 0, True
        for v in c_ep:
            if v >= 100 and arm:
                n_p, arm = n_p + 1, False
            elif v < PEAK_REARME:
                arm = True
        alza = (c_antes is not None and c_prom - c_antes >= PRIMARIO_ALZA) or n_p > 0
        contexto["primario"] = dict(tag=PRIMARIO_TAG, promedio=round(c_prom, 1), maximo=round(max(c_ep), 1), peaks=n_p,
                                    antes=round(c_antes, 1) if c_antes is not None else None, alza=alza)
        if alza:
            hallazgos.append("alza de corriente en el chancador primario"
                             + (f" ({fmt(c_antes)} → {fmt(c_prom)} [%] promedio con carga" if c_antes is not None else f" ({fmt(c_prom)} [%] promedio con carga")
                             + (f", {n_p} peaks sobre 100 %" if n_p else "") + "), posible cambio en el material procesado")
            serie(PRIMARIO_TAG, "Corriente chancador primario [%]", pts(PRIMARIO_TAG))
    contexto["hallazgos"] = hallazgos
    return hallazgos, series_extra, contexto


def _ts_resumen(v) -> Optional[float]:
    """'2026-12-10 10:34:53+00' (hora local guardada como UTC, igual que los crudos) -> segundos."""
    try:
        return datetime.fromisoformat(str(v).replace(" ", "T")[:19]).replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def _setting_ultimo(eq: str, por_tag: Dict[str, dict], fin: float, historial: Optional[Dict[str, List[dict]]] = None) -> Optional[dict]:
    """Setting actual del chancador (último valor hasta fin) y su última modificación (Gustavo, 10-12-2026).
    Busca el cambio primero en los crudos (12 h) y, si no lo hay, en los resúmenes horarios del setting
    (historial: filas de resumenes del tag con fecha, hora, inicio, final, minimo, maximo, maximo_ts, minimo_ts)."""
    zi_tag = ZI_CHANCADOR.get(eq)
    if not zi_tag:
        return None
    zi = sorted((p for p in (por_tag.get(zi_tag.upper()) or {}).get("puntos") or [] if p[1] is not None and p[0] <= fin),
                key=lambda p: p[0])
    filas = sorted((historial or {}).get(zi_tag.upper()) or [], key=lambda f: (f.get("fecha") or "", f.get("hora") or 0))
    if zi:
        z_act = zi[-1][1]
    else:
        previas = [f for f in filas if f.get("final") is not None
                   and _ts_resumen(f"{f.get('fecha')} {int(f.get('hora') or 0):02d}:00:00") is not None
                   and _ts_resumen(f"{f.get('fecha')} {int(f.get('hora') or 0):02d}:00:00") <= fin]
        if not previas:
            return None
        z_act = previas[-1]["final"]
    out = dict(tag=zi_tag, actual=round(z_act, 2), cambio=None, desde_datos=None)
    distinto = lambda v: v is not None and abs(v - z_act) >= SETTING_CAMBIO_MM
    # 1) En los crudos
    cambio = next(((t, v) for t, v in reversed(zi) if distinto(v)), None)
    if cambio:
        t_c = next((t for t, v in zi if t > cambio[0] and not distinto(v)), cambio[0])
        out["cambio"] = dict(t=_iso(t_c), desde=round(cambio[1], 2), aprox=False)
        return out
    # 2) En los resúmenes horarios anteriores a los crudos
    t0 = zi[0][0] if zi else fin
    hora_seg = lambda f: _ts_resumen(f"{f.get('fecha')} {int(f.get('hora') or 0):02d}:00:00")
    filas = [f for f in filas if hora_seg(f) is not None and hora_seg(f) < t0]
    if filas:
        out["desde_datos"] = _iso(hora_seg(filas[0]))
    siguiente = None   # fila más nueva ya revisada (sin cambio)
    for f in reversed(filas):
        h = hora_seg(f)
        if distinto(f.get("final")):
            # El cambio fue después de esta hora: al inicio de la hora siguiente con datos
            t_c = hora_seg(siguiente) if siguiente else (zi[0][0] if zi else h + 3600)
            out["cambio"] = dict(t=_iso(t_c), desde=round(f["final"], 2), aprox=True)
            return out
        # Dentro de la hora: el último extremo que difiere del actual marca el momento del cambio
        extremos = [(_ts_resumen(f.get(k + "_ts")), f.get(k)) for k in ("maximo", "minimo") if distinto(f.get(k))]
        extremos = [(t, v) for t, v in extremos if t is not None]
        if extremos or distinto(f.get("inicio")):
            t_c, v_c = max(extremos) if extremos else (h, f.get("inicio"))
            out["cambio"] = dict(t=_iso(t_c), desde=round(v_c, 2), aprox=not extremos)
            return out
        siguiente = f
    return out


def _texto_setting(s: Optional[dict]) -> str:
    if not s:
        return ""
    fmt = lambda v: f"{v:.2f}".replace(".", ",")
    c = s.get("cambio")
    if c:
        f = c["t"]
        cuando = f"{f[8:10]}-{f[5:7]} {'~' if c.get('aprox') else ''}{f[11:16]}"
        return f" Setting actual {fmt(s['actual'])} [mm], última modificación {cuando} (desde {fmt(c['desde'])} [mm])."
    d = s.get("desde_datos")
    return f" Setting actual {fmt(s['actual'])} [mm], sin modificaciones" + (f" desde el {d[8:10]}-{d[5:7]}." if d else " en los datos disponibles.")


def _texto_cruce(hallazgos: List[str], sin_cambios: str = "") -> str:
    if hallazgos:
        return " Señales asociadas: " + "; ".join(hallazgos) + "."
    return sin_cambios


def evaluar_peaks100(eq: str, motor_tag: str, por_tag: Dict[str, dict],
                    historial_setting: Optional[Dict[str, List[dict]]] = None) -> Optional[dict]:
    umbral, carga = PEAKS_UMBRAL.get(eq), CARGA_CHANCADOR.get(eq)
    motor = sorted((p for p in (por_tag.get(motor_tag.upper()) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0])
    if not umbral or len(motor) < 2:
        return None
    peaks, armado, ultimo = [], True, None
    for t, v in motor:
        if v >= 100 and armado and ultimo is not None and ultimo >= carga:
            peaks.append((t, v))
            armado = False
        if v < PEAK_REARME:
            armado = True
        if v < 100:
            ultimo = v
    if len(peaks) < umbral:
        return None
    tp = [t for t, _ in peaks]
    episodio = None   # [inicio, fin, máximo conteo, mediana en el máximo]
    for i, (t, _) in enumerate(peaks):
        n = i + 1 - bisect_left(tp, t - PEAKS_VENTANA)
        if n < umbral or t - motor[0][0] < PEAKS_VENTANA * 0.9:
            continue
        med = _mediana([v for _, v in _en(motor, t - PEAKS_VENTANA, t)])
        if med is None or med < PEAKS_MEDIANA:
            continue
        if episodio and t - episodio[1] <= PEAKS_UNIR_SEG:
            episodio[1] = t
            if n > episodio[2]:
                episodio[2], episodio[3] = n, med
        else:
            episodio = [t, t, n, med]
    if not episodio:
        return None
    ini, fin, n_max, med = episodio
    dur = fin - ini
    en_ep = [(t, v) for t, v in peaks if ini - PEAKS_VENTANA <= t <= fin]
    t_max, v_max = max(en_ep, key=lambda p: p[1])
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    texto = (f"{eq[1:]}: Chancador operando con corriente alta y peaks reiterados sobre 100 % con carga: "
             f"{n_max} peaks en 60 min (lo normal es hasta {umbral - 1}), corriente mediana {fmt(med)} [%], "
             f"máximo {fmt(v_max)} [%]. Desde las {_iso(ini - PEAKS_VENTANA)[11:16]}"
             + (f", sostenido por {fmt(dur / 3600)} h." if dur >= 600 else "."))
    a, b = ini - PEAKS_VENTANA - 600, max(fin, motor[-1][0])
    a = max(a, b - 6 * 3600)
    t_ep = ini - PEAKS_VENTANA          # inicio del episodio
    pts = lambda tag: sorted((p for p in (por_tag.get((tag or "").upper()) or {}).get("puntos") or [] if p[1] is not None),
                             key=lambda p: p[0])
    prom = lambda xs: sum(xs) / len(xs) if xs else None
    series_extra, contexto = [], {}
    hallazgos, extra, ctx = _cruce_senales(eq, por_tag, t_ep, fin, a, b)
    series_extra += extra
    contexto.update(ctx)
    texto += _texto_cruce(hallazgos, " Sin cambios en setting, pesómetro, presión de aceite, temperaturas ni chancador primario.")
    st = _setting_ultimo(eq, por_tag, fin, historial_setting)
    contexto["setting_ultimo"] = st
    texto += _texto_setting(st)
    return dict(texto=texto, tipo="peaks_100", contexto=contexto,
                setting=st["actual"] if st else None, setting_cambio=(st or {}).get("cambio"), equipo=eq, tag=motor_tag, nivel="crit" if dur >= PEAKS_CRIT_SEG else "warn",
                valor=n_max, t=_iso(fin), t_seg=fin, limite_h=100.0, limite_nombre="100 %", marca="último peak",
                umbral=umbral, mediana=round(med, 1), maximo=round(v_max, 1), inicio=_iso(ini - PEAKS_VENTANA),
                duracion_h=round(dur / 3600, 2), g_desde=a, g_hasta=b,
                series=[dict(tag=motor_tag, nombre="Corriente chancador [%]", eje="vib",
                             puntos=[[t, round(v, 2)] for t, v in _en(motor, a, b)])] + series_extra)


# ===== Activación anormal de la UPH =====
# La UPH se activa normalmente al ajustar el setting, en el despeje (chancador detenido), al partir y en
# vacío. Es anormal con el chancador bajo carga (operando hace más de 10 min, con alimentador andando) y
# sin cambio de setting. Crítica si se repite (UPH_CRIT activaciones anormales en los datos en memoria).
UPH_UNIR_SEG = 180         # s: activaciones separadas por menos de esto son una misma secuencia
UPH_AJUSTE_MM = 0.2        # mm: cambio de setting que indica ajuste
UPH_AJUSTE_POST_SEG = 120  # s: el cambio de setting puede quedar en PI hasta esto después de la activación
UPH_PARTIDA_SEG = 600      # s: el chancador debe venir operando al menos esto
UPH_CRIT = 3
# Historia 2023-2026 de CR003 y CR004: 6 o más partidas en 12 h operando y sin ajuste de setting -> 12 de 29
# episodios terminaron en falla de UPH dentro de 4 días (docs/secundarios_analisis.md).
UPH_REITERADA = 6
UPH_REITERADA_EQUIPOS = ("S140CR003", "S140CR004")
UPH_VACIO_SEG = 120      # s: alimentador detenido hasta esto antes o después de la activación = en vacío


def evaluar_uph(eq: str, motor_tag: str, por_tag: Dict[str, dict]) -> List[dict]:
    n_cr = int(eq[-3:])
    uph_tag = next((t for t in sorted(por_tag) if (m := _RE_UPH.match(t)) and int(m.group(1)) == n_cr), None)
    if not uph_tag:
        return []
    uph = sorted((p for p in (por_tag.get(uph_tag) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0])
    motor = sorted((p for p in (por_tag.get(motor_tag.upper()) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0])
    if not uph or not motor:
        return []
    corr = _valor_fn(motor)
    pref_zi = f"S14{0 if n_cr <= 4 else 5}CR{n_cr:03d}:ZI"
    zi_tag = next((t for t in sorted(por_tag) if t.startswith(pref_zi)), None)
    zi = sorted((p for p in (por_tag.get(zi_tag) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0]) if zi_tag else []
    zf = _valor_fn(zi)
    feeders = []
    for ft in ALIMENTADORES.get(eq, []):
        fp = sorted((p for p in (por_tag.get(ft.upper()) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0])
        if fp:
            feeders.append((ft, fp, _valor_fn(fp)))
    # Activaciones (UPH sobre UPH_ON) agrupadas en secuencias (la que sigue activa no se evalúa aún)
    act = [x for x in _activaciones_uph(uph) if uph[-1][1] <= UPH_ON or x[1] < uph[-1][0]]
    seqs = []
    for a in act:
        if seqs and a[0] - seqs[-1][1] <= UPH_UNIR_SEG:
            seqs[-1][1], seqs[-1][2] = a[1], max(seqs[-1][2], a[2])
        else:
            seqs.append(list(a))
    t_fin_datos = max(uph[-1][0], motor[-1][0])
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    anormales = []
    for a, b, vm in seqs:
        if b + 120 > t_fin_datos:
            continue   # aún no se sabe si hubo ajuste de setting
        m = corr(a)
        if m is None or m <= MOTOR_ON:
            continue   # despeje (chancador detenido)
        if any(v <= MOTOR_ON for _, v in _en(motor, a - UPH_PARTIDA_SEG, a)):
            continue   # partida reciente
        z0 = zf(a - 60)
        if _ajuste_en_activacion(zi, zf, a, b):
            continue   # ajuste de setting
        fe = max([(f(a - UPH_VACIO_SEG) or 0) for _, _, f in feeders] + [0.0]) if feeders else None
        # Ajuste de setting en vacío: se detiene el alimentador y se activa la UPH (Gustavo, 06-12-2026).
        # Se descarta si el alimentador estuvo detenido en algún momento cerca de la activación.
        if feeders and any(v <= FEEDER_ON for _, fp, f in feeders
                           for v in [f(a - UPH_VACIO_SEG) or 0] + [v for _, v in _en(fp, a - UPH_VACIO_SEG, b + UPH_VACIO_SEG)]):
            continue   # en vacío / ajuste de setting
        anormales.append((a, b, vm, m, fe, z0))
    if not anormales:
        return []
    # Una sola fila por chancador: la última activación anormal y cuántas hubo en los datos en memoria
    a, b, vm, m, fe, z0 = anormales[-1]
    n = len(anormales)
    horas = (t_fin_datos - uph[0][0]) / 3600
    texto = (f"{eq[1:]}: Activación anormal de UPH ({fmt(vm)} %) a las {_iso(a)[11:16]} con el chancador bajo carga "
             f"(corriente {fmt(m)} [%]" + (f", alimentador {fmt(fe)} [%]" if fe is not None else "") + ") y sin ajuste de setting"
             + (f" ({fmt(z0, 2)} [mm])" if z0 is not None else "") + f". Dura {fmt((b - a) / 60)} min.")
    if n >= 2:
        lista = ", ".join(_iso(x[0])[11:16] for x in anormales[-8:])
        texto += f" {n} activaciones anormales en las últimas {fmt(horas, 0)} h ({'…, ' if n > 8 else ''}{lista})."
    if n >= UPH_REITERADA and eq in UPH_REITERADA_EQUIPOS:
        texto += (" Partidas reiteradas: en 2023-2026, 4 de cada 10 casos así terminaron en falla de la UPH antes de 4 días. "
                  "Revisar fugas, nivel de aceite, presostatos y válvulas de clamping y release.")
    g_a, g_b = max(anormales[0][0] - 600, b - 6 * 3600), b + GRAF_SEG
    hallazgos, extra, ctx = _cruce_senales(eq, por_tag, a - CRUCE_EVENTO_SEG, b + CRUCE_EVENTO_SEG, g_a, g_b)
    texto += _texto_cruce(hallazgos)
    crudo = lambda pts: [[t, round(v, 2)] for t, v in _en(pts, g_a, g_b)]
    series = [dict(tag=uph_tag, nombre="Corriente UPH [%]", eje="vib", puntos=crudo(uph)),
              dict(tag=motor_tag, nombre="Corriente chancador [%]", eje="otro", puntos=crudo(motor))]
    if zi_tag:
        series.append(dict(tag=zi_tag, nombre=f"Setting {zi_tag.split(':')[-1]} [mm]", eje="otro", puntos=crudo(zi)))
    for ft, fp, _ in feeders:
        series.append(dict(tag=ft, nombre=f"Velocidad {ft.split(':')[0][1:].replace('FE', '-FE-')} [%]", eje="otro", puntos=crudo(fp)))
    series += [x for x in extra if x["tag"] != zi_tag]
    return [dict(texto=texto, tipo="uph_anormal", contexto=ctx, equipo=eq, tag=uph_tag, nivel="crit" if n >= UPH_CRIT else "warn",
                 valor=round(vm, 1), t=_iso(a), t_seg=a, limite_h=UPH_ON, limite_nombre=f"UPH activa {fmt(UPH_ON, 0)} %",
                 marca="última activación", motor=round(m, 1), setting=round(z0, 2) if z0 is not None else None,
                 alimentador=round(fe, 1) if fe is not None else None, n_anormales=n,
                 activaciones=[_iso(x[0]) for x in anormales], g_desde=g_a, g_hasta=g_b, series=series)]


# ===== Corriente del carro (tripper) de la CV023 =====
# La corriente en PI (S147CV023:C1) es la suma de los 4 motorreductores del carro. Con el carro en
# movimiento (tramos de ~70 s) opera entre 21 y 23 A, independiente del tonelaje. PI la toma cada 5 s.
# - Baja: si cae un motorreductor (por sobrecarga, ej. rieles sucios) la corriente baja a 16-17 A
#   (Gustavo, 08-12-2026, 17:00). Alarma si en movimiento queda bajo CARRO_BAJA_A por CARRO_BAJA_SEG o más.
# - Alta: al partir cada movimiento hay un peak de hasta ~32 A que dura una lectura (5 s) y es normal.
#   Alarma solo si se mantiene sobre CARRO_ALTA_A por CARRO_ALTA_SEG o más (2 lecturas seguidas).
# Cada condición es advertencia; crítica si se repite en CARRO_CRIT movimientos en los datos en memoria (12 h).
CARROS = {"S147CV023": "S147CV023:C1"}
CARRO_ON = 5.0          # A: sobre esto el carro está en movimiento
CARRO_BAJA_A = 18.0     # A: bajo esto en movimiento = cayó un motorreductor (normal 21-23 A)
CARRO_BAJA_SEG = 20     # s: tiempo bajo CARRO_BAJA_A para alarmar (4 lecturas; evita la partida/detención)
CARRO_ALTA_A = 25.0     # A: sobre esto sostenido = sobrecarga
CARRO_ALTA_SEG = 10     # s: tiempo sobre CARRO_ALTA_A para alarmar (el peak de partida dura 5 s)
CARRO_CRIT = 3          # movimientos con la condición para pasar a crítica


def evaluar_carro(eq: str, tag: str, por_tag: Dict[str, dict]) -> List[dict]:
    pts = sorted((p for p in (por_tag.get(tag.upper()) or {}).get("puntos") or [] if p[1] is not None), key=lambda p: p[0])
    if len(pts) < 2:
        return []
    t_fin = pts[-1][0]
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    nombre = f"{eq[1:4]}-CV-{eq[-3:]}"
    out = []
    reglas = (
        ("carro_baja", lambda v: CARRO_ON < v < CARRO_BAJA_A, CARRO_BAJA_SEG, min, CARRO_BAJA_A,
         f"L {fmt(CARRO_BAJA_A, 0)} A por {CARRO_BAJA_SEG} s", "Corriente baja del carro",
         lambda n, ext, dur: (f"{nombre}: Corriente del carro baja ({fmt(ext)} [A], lo normal es 21-23 A) con el carro en movimiento "
                              f"durante {fmt(dur, 0)} s. Posible motorreductor del carro caído por sobrecarga: revisar en terreno "
                              f"(motorreductores y limpieza de rieles).")),
        ("carro_alta", lambda v: v > CARRO_ALTA_A, CARRO_ALTA_SEG, max, CARRO_ALTA_A,
         f"H {fmt(CARRO_ALTA_A, 0)} A por {CARRO_ALTA_SEG} s", "Corriente alta sostenida del carro",
         lambda n, ext, dur: (f"{nombre}: Corriente del carro alta y sostenida ({fmt(ext)} [A] máximo, sobre {fmt(CARRO_ALTA_A, 0)} A "
                              f"durante {fmt(dur, 0)} s; lo normal es 21-23 A con un peak breve al partir). Posible sobrecarga del "
                              f"carro: revisar rieles y motorreductores.")),
    )
    for tipo, cond, seg_min, extremo, lim, lim_nombre, titulo, texto_fn in reglas:
        tramos, ini, vals = [], None, []
        for t, v in pts:
            if cond(v):
                if ini is None:
                    ini, vals = t, []
                vals.append(v)
            elif ini is not None:
                tramos.append((ini, t, extremo(vals)))
                ini = None
        if ini is not None:
            tramos.append((ini, t_fin, extremo(vals)))
        malos = [x for x in tramos if x[1] - x[0] >= seg_min]
        if not malos:
            continue
        a, b, ext = malos[-1]
        n = len(malos)
        texto = texto_fn(n, ext, b - a) + f" Última vez a las {_iso(a)[11:16]}."
        if n >= 2:
            lista = ", ".join(_iso(x[0])[11:16] for x in malos[-8:])
            texto += f" {n} movimientos con esta condición en las últimas {fmt((t_fin - pts[0][0]) / 3600, 0)} h ({'…, ' if n > 8 else ''}{lista})."
        g_a, g_b = max(malos[0][0] - 600, a - 3 * 3600), min(t_fin, b + GRAF_SEG)
        out.append(dict(texto=texto, tipo=tipo, titulo=titulo, contexto={}, equipo=eq, tag=tag, nivel="crit" if n >= CARRO_CRIT else "warn",
                        valor=round(ext, 1), unidad="A", t=_iso(a), t_seg=a, duracion_s=round(b - a), n_eventos=n,
                        limite_h=lim, limite_nombre=lim_nombre, marca="última vez", eventos=[_iso(x[0]) for x in malos],
                        g_desde=g_a, g_hasta=g_b,
                        series=[dict(tag=tag, nombre="Corriente carro CV023 [A]", eje="vib",
                                     puntos=[[t, round(v, 2)] for t, v in _en(pts, g_a, g_b)])]))
    return out


# ===== Diferencial de corriente entre motores de correas multimotor =====
# Los motores de una misma correa deben repartirse la carga. Como lo reportan los operadores: promedio de
# corriente de cada motor y diferencial entre cada par de motores (valor absoluto, nombrado con el mayor
# primero para que sea positivo: M3-M1), junto al tonelaje promedio del periodo. Alarma si algún
# diferencial supera DIF_MOTORES_H puntos de % (Gustavo, 09-12-2026).
# Pesómetros: 120CV001 su propio WIT014; 145CV012 el del apilador (C150APIL:WIT, sigue a la CV012 con
# r = 0,90 por hora); las correas 220 el de la CV005 (S220CV001:WIT_RET dejó de llegar el 01-12-2026).
CORREAS_DIF = {
    "120CV001": dict(motores=["S120CV001:II", "S120CV001002:II", "S120CV001003:II"], pesometro="S120CV001:WIT014"),
    "145CV012": dict(motores=["S145CV01201:II", "S145CV01202:II", "S145CV01203:II"], pesometro="C150APIL:WIT"),
    "220CV001": dict(motores=["S220CV001_M1:II", "S220CV001_M2:II"], pesometro="S220CV005:WIT"),
    "220CV002": dict(motores=["S220CV002_M1:II", "S220CV002_M2:II"], pesometro="S220CV005:WIT"),
    "220CV007": dict(motores=["S220CV007_M1:II", "S220CV007_M2:II"], pesometro="S220CV005:WIT"),
    "220CV008": dict(motores=["S220CV008_M1:II", "S220CV008_M2:II"], pesometro="S220CV005:WIT"),
}
DIF_MOTORES_H = 10.0        # puntos de %: diferencial promedio sobre esto = advertencia
DIF_MOTORES_CRIT = 20.0     # puntos de %: sobre esto = crítica
DIF_VENTANA_SEG = 3600      # s: periodo del promedio (última hora con datos)
DIF_OPERANDO_MIN = 30       # min: mínimo de minutos con la correa operando en el periodo
DIF_ON = 10.0               # %: todos los motores sobre esto = correa operando con carga
DIF_MAX_VALIDO = 200.0      # %: sobre esto es un peak de señal (las 220 tienen lecturas de 400-800 %)
DIF_VIGENCIA_SEG = 600      # s: un valor de PI se usa hasta 10 min después (se guarda solo al cambiar)
DIF_GRAF_SEG = 6 * 3600     # s: horas que muestra el gráfico


def _por_minuto(puntos: List[list], a: float, b: float, max_valido: float = None) -> Dict[int, float]:
    """Valor de cada minuto en [a, b): promedio de las lecturas del minuto o, sin lecturas, el último
    valor (hasta DIF_VIGENCIA_SEG de antigüedad). Las lecturas sobre max_valido se descartan."""
    pts = [(t, v) for t, v in (puntos or []) if v is not None and (max_valido is None or v <= max_valido)]
    pts.sort()
    out, i, ult = {}, bisect_left(pts, (a - DIF_VIGENCIA_SEG,)), None
    for m in range(int(a // 60), int(b // 60)):
        t0, t1, vs = m * 60, m * 60 + 60, []
        while i < len(pts) and pts[i][0] < t1:
            if pts[i][0] >= t0:
                vs.append(pts[i][1])
            ult = pts[i]
            i += 1
        if vs:
            out[m] = sum(vs) / len(vs)
        elif ult is not None and t0 - ult[0] <= DIF_VIGENCIA_SEG:
            out[m] = ult[1]
    return out


def _dif_periodo(motores: Dict[str, Dict[int, float]], minutos: List[int]):
    """Promedios por motor en los minutos con todos los motores operando, y diferenciales por par."""
    ok = [m for m in minutos if all(m in s and s[m] > DIF_ON for s in motores.values())]
    if len(ok) < DIF_OPERANDO_MIN:
        return None, None, ok
    prom = {n: sum(s[m] for m in ok) / len(ok) for n, s in motores.items()}
    nombres = list(prom)
    difs = []
    for i in range(len(nombres)):
        for j in range(i + 1, len(nombres)):
            a, b = nombres[i], nombres[j]
            if prom[a] < prom[b]:
                a, b = b, a
            difs.append(dict(par=f"{a}-{b}", valor=prom[a] - prom[b]))
    return prom, difs, ok


def evaluar_diferencial(eq: str, cfg: dict, por_tag: Dict[str, dict]) -> Optional[dict]:
    pts = {f"M{i}": (por_tag.get(tag.upper()) or {}).get("puntos") or [] for i, tag in enumerate(cfg["motores"], 1)}
    if any(not p for p in pts.values()):
        return None
    # Fin del periodo: el último instante con datos de todos los motores
    t_fin = min(max(t for t, v in p if v is not None) for p in pts.values() if any(v is not None for _, v in p))
    a = t_fin - DIF_VENTANA_SEG
    por_min = {n: _por_minuto(p, a - 2 * DIF_VENTANA_SEG, t_fin, DIF_MAX_VALIDO) for n, p in pts.items()}
    minutos = list(range(int(a // 60), int(t_fin // 60)))
    prom, difs, ok = _dif_periodo(por_min, minutos)
    if not prom:
        return None
    peor = max(difs, key=lambda d: d["valor"])
    if peor["valor"] <= DIF_MOTORES_H:
        return None
    nivel = "crit" if peor["valor"] > DIF_MOTORES_CRIT else "warn"
    # Las dos horas previas, para ver si el diferencial es sostenido
    previas = []
    for k in (1, 2):
        _, dp, _ = _dif_periodo(por_min, [m - 60 * k for m in minutos])
        if dp:
            previas.append(next((d for d in dp if set(d["par"].split("-")) == set(peor["par"].split("-"))), None))
    # Tonelaje promedio en los mismos minutos y corriente máxima de cada motor en el periodo
    pes = cfg.get("pesometro")
    wp = _por_minuto((por_tag.get((pes or "").upper()) or {}).get("puntos") or [], a, t_fin) if pes else {}
    w_ok = [wp[m] for m in ok if m in wp]
    ton = sum(w_ok) / len(w_ok) if w_ok else None
    maximos = {n: max((v for t, v in p if a <= t <= t_fin and v is not None and v <= DIF_MAX_VALIDO), default=None)
               for n, p in pts.items()}
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    miles = lambda v: f"{v:,.0f}".replace(",", ".")
    nombre = f"{eq[:3]}-CV-{eq[-3:]}"
    texto = (f"{eq}: Diferencial de corriente entre motores sobre {fmt(DIF_MOTORES_H, 0)} %"
             + (f", con un tonelaje promedio de {miles(ton)} [t/h]" if ton is not None else "")
             + f" (promedio {_iso(a)[11:16]}–{_iso(t_fin)[11:16]}, {len(ok)} min operando). "
             + "Corrientes promedio: " + ", ".join(f"{n} {fmt(v)} [%]" for n, v in prom.items()) + ". "
             + "Diferenciales: " + ", ".join(f"{d['par']} {fmt(d['valor'])} [%]" for d in sorted(difs, key=lambda d: -d["valor"])) + ".")
    alto = peor["par"].split("-")[0]
    if maximos.get(alto) is not None and maximos[alto] >= 100:
        texto += f" Motor {alto} presenta alza de corriente con máximo de {fmt(maximos[alto], 0)} [%]."
    if previas:
        sost = all(p and p["valor"] > DIF_MOTORES_H for p in previas)
        if previas[0]:
            texto += (f" Hora previa: {previas[0]['par']} {fmt(previas[0]['valor'])} [%]"
                      + (" (diferencial sostenido en las últimas 3 h)." if sost and len(previas) == 2 else "."))
    # Gráfico: promedios de 5 min de cada motor, el diferencial mayor y el tonelaje (escala propia)
    g_a = t_fin - DIF_GRAF_SEG
    def cinco(p, mv=DIF_MAX_VALIDO):
        cajas: Dict[int, list] = {}
        for t, v in p:
            if v is not None and g_a <= t <= t_fin and (mv is None or v <= mv):
                cajas.setdefault(int(t // 300), []).append(v)
        return {k: sum(c) / len(c) for k, c in cajas.items()}
    c5 = {n: cinco(p) for n, p in pts.items()}
    series = [dict(tag=tag, nombre=f"Corriente {n} [%]", eje="otro", puntos=[[k * 300 + 150, round(v, 1)] for k, v in sorted(c5[n].items())])
              for n, tag in zip(pts, cfg["motores"])]
    m_alto, m_bajo = peor["par"].split("-")
    dif5 = [[k * 300 + 150, round(c5[m_alto][k] - c5[m_bajo][k], 1)] for k in sorted(c5[m_alto])
            if k in c5[m_bajo] and c5[m_alto][k] > DIF_ON and c5[m_bajo][k] > DIF_ON]
    series.append(dict(tag=f"S{eq}:DIF", nombre=f"Diferencial {peor['par']} [%]", eje="vib", puntos=dif5))
    if pes:
        w5 = cinco((por_tag.get(pes.upper()) or {}).get("puntos") or [], None)
        if w5:
            series.append(dict(tag=pes, nombre=f"Tonelaje {pes} [t/h]", eje="propia", puntos=[[k * 300 + 150, round(v)] for k, v in sorted(w5.items())]))
    r1 = lambda v: round(v, 1) if v is not None else None
    return dict(texto=texto, tipo="diferencial_motores", titulo="Diferencial de corriente entre motores", contexto={},
                equipo=eq, nombre=nombre, tag=cfg["motores"][0], nivel=nivel, valor=r1(peor["valor"]), unidad="%", par=peor["par"],
                t=_iso(t_fin), t_seg=t_fin, desde=_iso(a), minutos=len(ok), promedios={n: r1(v) for n, v in prom.items()},
                diferenciales=[dict(par=d["par"], valor=r1(d["valor"])) for d in difs], maximos={n: r1(v) for n, v in maximos.items()},
                tonelaje=round(ton) if ton is not None else None, pesometro=pes,
                previas=[r1(p["valor"]) if p else None for p in previas],
                limite_h=DIF_MOTORES_H, limite_nombre=f"H diferencial {fmt(DIF_MOTORES_H, 0)} %", marca="fin del promedio",
                g_desde=g_a, g_hasta=t_fin, series=series)


# ===== Niveles de tolvas, buzones y silos (contexto de correas y harneros) =====
# Acopio grueso (S120:LIT018A-F, sobre los alimentadores 130-FE-002 ... 007), buzones de los harneros
# terciarios (145-BN-011/012/013) y silos de aglomerado (147-BL-011, sobre 147-FE-018/019/020).
# Gustavo, 13-12-2026: cada sensor está sobre un alimentador, en el orden de la pantalla General Área Seca II:
# LIT018 A, F, B, E, C, D sobre 130-FE-002 ... 007 (coincide con los valores del 13-12 a las 09:52: A 34, F 36,
# B 37, E 48 %); LIT015, 035, 055, 075, 115, 118 sobre 145-FE-010 ... 015; LIT010, 011, 012 sobre 147-FE-018 ... 020.
# S145BN013:LIT118 viene fijo en 50 %: se descarta por congelado.
NIVELES = {
    "S120:LIT018A": ("acopio grueso", "130-FE-002"), "S120:LIT018F": ("acopio grueso", "130-FE-003"),
    "S120:LIT018B": ("acopio grueso", "130-FE-004"), "S120:LIT018E": ("acopio grueso", "130-FE-005"),
    "S120:LIT018C": ("acopio grueso", "130-FE-006"), "S120:LIT018D": ("acopio grueso", "130-FE-007"),
    "S145BN011:LIT015": ("buzón 145-BN-011", "145-FE-010"), "S145BN011:LIT035": ("buzón 145-BN-011", "145-FE-011"),
    "S145BN012:LIT055": ("buzón 145-BN-012", "145-FE-012"), "S145BN012:LIT075": ("buzón 145-BN-012", "145-FE-013"),
    "S145BN013:LIT115": ("buzón 145-BN-013", "145-FE-014"), "S145BN013:LIT118": ("buzón 145-BN-013", "145-FE-015"),
    "S147BL011:LIT010": ("silo 147-BL-011", "147-FE-018"), "S147BL011:LIT011": ("silo 147-BL-011", "147-FE-019"),
    "S147BL011:LIT012": ("silo 147-BL-011", "147-FE-020"),
}
ACOPIO_GRUESO = ["S120:LIT018A", "S120:LIT018F", "S120:LIT018B", "S120:LIT018E", "S120:LIT018C", "S120:LIT018D"]
BUZON_BN011 = ["S145BN011:LIT015", "S145BN011:LIT035"]
BUZON_BN012 = ["S145BN012:LIT055", "S145BN012:LIT075"]
BUZON_BN013 = ["S145BN013:LIT115", "S145BN013:LIT118"]
SILOS_BL011 = ["S147BL011:LIT010", "S147BL011:LIT011", "S147BL011:LIT012"]
# Límites de alarma por grupo (Gustavo, 14-12-2026): L = casi vacío (el alimentador puede quedar sin carga),
# H = alto (aguas abajo de una correa: riesgo de atollo o rebalse del chute), HH = muy alto (crítica).
#  - Tolvines del terciario (buzones 145-BN-011/012/013, ej. LIT055): L 5, H 80, HH 85 %.
#  - Acidificación (silo 147-BL-011, ej. LIT012): L 15, H 75, HH 90 %.
#  - Acopio grueso (sin límites indicados): L 10, H 90, HH 97 %.
NIVEL_LIMITES = {"buzón": dict(l=5.0, h=80.0, hh=85.0), "silo": dict(l=15.0, h=75.0, hh=90.0),
                 "acopio": dict(l=10.0, h=90.0, hh=97.0)}
NIVEL_LLENO = 90.0          # %: H por omisión (sensor fuera de NIVELES)
NIVEL_VACIO = 10.0          # %: L por omisión
NIVEL_CAMBIO = 10.0         # puntos de %: cambio frente a la hora previa que se informa
NIVEL_CONG_SEG = 7200       # s: sin variación en este periodo = sensor congelado (se descarta)
NIVEL_VIGENCIA_SEG = 1800   # s: un valor se usa hasta esto después de la última lectura


def _limites_nivel(tag: str) -> dict:
    rec = NIVELES.get(tag, ("",))[0]
    return NIVEL_LIMITES.get(rec.split(" ")[0], dict(l=NIVEL_VACIO, h=NIVEL_LLENO, hh=NIVEL_LLENO + 7))


def _pts_nivel(por_tag: Dict[str, dict], tag: str) -> List[list]:
    return [p for p in _corr_pts(por_tag, tag) if -5.0 <= p[1] <= 105.0]


def _nivel_congelado(pts: List[list], t: float) -> bool:
    """Sin variación (menos de 0,05 %) en las NIVEL_CONG_SEG previas a t, con lecturas que cubren al menos la mitad."""
    vs = [p for p in pts if t - NIVEL_CONG_SEG <= p[0] <= t]
    if len(vs) < 2 or vs[-1][0] - vs[0][0] < NIVEL_CONG_SEG / 2:
        return False
    return max(v for _, v in vs) - min(v for _, v in vs) < 0.05


def _nivel_en(pts: List[list], t: float) -> Optional[float]:
    i = bisect_right(pts, t, key=lambda p: p[0]) - 1
    return pts[i][1] if i >= 0 and t - pts[i][0] <= NIVEL_VIGENCIA_SEG else None


def _niveles_en(tags: List[str], t: float, por_tag: Dict[str, dict]) -> List[dict]:
    """Nivel de cada sensor en t y mediana de la hora previa (sin los congelados ni los sin dato)."""
    out = []
    for tag in tags:
        pts = _pts_nivel(por_tag, tag)
        v = _nivel_en(pts, t)
        if v is None or _nivel_congelado(pts, t):
            continue
        rec, sub = NIVELES.get(tag, (_nombre_equipo(tag), tag.split(":")[-1]))
        prev = _mediana([x for _, x in _en(pts, t - 3600, t - 300)])
        out.append(dict(tag=tag, recipiente=rec, punto=sub, valor=round(v, 1), previo=round(prev, 1) if prev is not None else None))
    return out


def _texto_niveles(tags: List[str], rol: str, t: float, por_tag: Dict[str, dict]):
    """Texto y contexto de los niveles de los recipientes que alimentan a la correa (rol 'origen') o que ella
    llena (rol 'destino'), en el instante t. Devuelve (partes, lista de dict)."""
    fmt = lambda v: f"{v:.0f}"
    ns = _niveles_en(tags, t, por_tag)
    if not ns:
        return [], []
    partes, grupos = [], {}
    for n in ns:
        grupos.setdefault(n["recipiente"], []).append(n)
    for rec, lista in grupos.items():
        vals = []
        for n in lista:
            s = f"{n['punto']} {fmt(n['valor'])} %"
            if n["previo"] is not None and abs(n["valor"] - n["previo"]) >= NIVEL_CAMBIO:
                s += f" ({'subió' if n['valor'] > n['previo'] else 'bajó'} desde {fmt(n['previo'])} %)"
            vals.append(s)
        txt = f"nivel {rec}{' (aguas abajo)' if rol == 'destino' else ''}: {', '.join(vals)}"
        altos = [n for n in lista if n["valor"] >= _limites_nivel(n["tag"])["h"]]
        bajos = [n for n in lista if n["valor"] <= _limites_nivel(n["tag"])["l"]]
        if rol == "destino" and altos:
            muy = any(n["valor"] >= _limites_nivel(n["tag"])["hh"] for n in altos)
            txt += f" → {'HH' if muy else 'H'}: posible atollo o rebalse en el chute de descarga de la correa"
            for n in altos:
                n["estado"] = "HH" if n["valor"] >= _limites_nivel(n["tag"])["hh"] else "H"
        elif rol == "origen" and bajos:
            txt += " → L (casi vacío): el alimentador puede quedar sin carga"
            for n in bajos:
                n["estado"] = "L"
        partes.append(txt)
    return partes, [dict(n, rol=rol) for n in ns]


# ===== Corriente de motores de correas: sobreconsumo (> 100 %) y peaks reiterados =====
# Corriente de cada motor en % de su nominal. Dos alarmas por correa (Gustavo, 13-12-2026):
#  - Sobreconsumo: el motor sobre 100 % de forma sostenida (CORREA_SOBRE_SEG o más) o con un peak fuerte
#    (CORREA_FUERTE o más, en 2 lecturas o más), fuera de la partida. Se informa apenas llega el dato y el
#    navegador lo avisa al tiro (aviso emergente del panel de alarmas).
#  - Peaks reiterados: toques breves sobre 100 % que se repiten (CORREA_PEAKS_N o más en 60 min), con
#    rearme bajo CORREA_REARME, como en los chancadores.
# Se cruza con los demás motores de la correa (si suben todos es carga; si sube uno solo, desbalance: ver
# el diferencial entre motores) y con el tonelaje de la correa cuando tiene pesómetro.
# Datos 07-12 al 13-12-2026: las 120-CV-001 andan en 84 % y tocan 100-104 % por 5-15 s; la 160-CV-020 M2
# estuvo 330 s sobre 100 % (máx. 109 %); en las partidas hay peaks de 110-120 % por 5-10 s (no se avisan);
# las 220 y la 160-CV-020 tienen lecturas sueltas de 400-800 % (peaks de señal, se descartan sobre 200 %).
_M = lambda pref, n: [f"{pref}_M{i}:II" for i in range(1, n + 1)]
CORREAS_CORRIENTE = {
    "120CV001": dict(motores=["S120CV001:II", "S120CV001002:II", "S120CV001003:II"], pesometro="S120CV001:WIT014", destino=ACOPIO_GRUESO),
    "130CV002": dict(motores=["S130CV002:II"], pesometro="S130CV002:WIT076", origen=["S120:LIT018A", "S120:LIT018F"]),
    "130CV003": dict(motores=["S130CV003:CV003_II"], pesometro="S130CV003:WIT026"),
    "130CV004": dict(motores=["S130:CV004_II"], pesometro="S140CV004:WIT126"),
    "140CV006": dict(motores=["S140CV006:II"], destino=BUZON_BN011),
    "140CV007": dict(motores=["S140CV007:II"], destino=BUZON_BN012),
    "140CV008": dict(motores=["S140:CV008_II"], destino=BUZON_BN013),
    "145CV010": dict(motores=["S145CV010:II"]),
    "145CV011": dict(motores=["S145CV011:II"], pesometro="S145CV011:WIT490"),
    "145CV012": dict(motores=["S145CV01201:II", "S145CV01202:II", "S145CV01203:II"], pesometro="C150APIL:WIT", destino=SILOS_BL011),
    "145CV022": dict(motores=["S145CV022:II"], destino=SILOS_BL011),
    "147CV013": dict(motores=["S147CV013:II"], origen=["S147BL011:LIT010"]),
    "147CV014": dict(motores=["S147CV014:II"], origen=["S147BL011:LIT011"]),
    "147CV023": dict(motores=["S147CV023:II"], destino=SILOS_BL011),
    "150CV017": dict(motores=["S150CV017:II"]),
    "150CV018": dict(motores=["S150CV018:II"]),
    "160CV019": dict(motores=_M("S160CV019", 2)),
    "160CV020": dict(motores=_M("S160CV020", 2)),
    "160CV021": dict(motores=_M("S160CV021", 2)),
    "220CV001": dict(motores=_M("S220CV001", 2), pesometro="S220CV005:WIT"),
    "220CV002": dict(motores=_M("S220CV002", 2), pesometro="S220CV005:WIT"),
    "220CV003": dict(motores=_M("S220CV003", 2), pesometro="S220CV005:WIT"),
    "220CV005": dict(motores=_M("S220CV005", 2), pesometro="S220CV005:WIT"),
    "220CV005A": dict(motores=_M("S220CV005A", 4), pesometro="S220CV005:WIT"),
    "220CV006": dict(motores=_M("S220CV006", 4), pesometro="S220CV005:WIT"),
    "220CV007": dict(motores=_M("S220CV007", 2), pesometro="S220CV005:WIT"),
    "220CV008": dict(motores=_M("S220CV008", 2), pesometro="S220CV005:WIT"),
}
CORREA_ON = 10.0            # %: sobre esto el motor está andando
CORREA_MAX_VALIDO = 200.0   # %: sobre esto es un peak de señal (las 220 y la 160-CV-020 tienen lecturas de 400-800 %)
CORREA_PARTIDA_SEG = 60     # s tras partir en que los peaks son de partida (más, si sigue sobre 100 %)
CORREA_SOBRE_SEG = 30       # s: sobre 100 % por esto o más = sobreconsumo
CORREA_FUERTE = 110.0       # %: peak que se avisa aunque sea breve (con 2 lecturas o más sobre 100 %)
CORREA_CRIT_SEG = 120       # s: sobreconsumo por esto o más = crítica
CORREA_CRIT_VALOR = 115.0   # %: o con máximo sobre esto
CORREA_CRIT_N = 3           # o con esta cantidad de sobreconsumos en los datos en memoria
CORREA_HUECO_SEG = 600      # s: sin lecturas por más de esto, el tramo sobre 100 % se corta en la última lectura
CORREA_REARME = 95.0        # %: tras un peak, la corriente debe bajar de esto para contar otro
CORREA_PEAKS_N = 3          # peaks en 60 min para avisar (advertencia)
CORREA_PEAKS_CRIT = 6       # peaks en 60 min para crítica (o condición sostenida por PEAKS_CRIT_SEG)
CORREA_OTRO_ALTO = 90.0     # %: otro motor de la correa sobre esto en el evento = la correa viene cargada
CORREA_GRAF_SEG = 1800      # s: ±30 min alrededor del evento en el gráfico (peaks: la ventana de 60 min)


def _corr_pts(por_tag: Dict[str, dict], tag: str, max_valido: float = None) -> List[list]:
    return sorted((p for p in (por_tag.get((tag or "").upper()) or {}).get("puntos") or []
                   if p[1] is not None and (max_valido is None or p[1] <= max_valido)), key=lambda p: p[0])


def _partidas_motor(pts: List[list]) -> List[float]:
    """Instantes en que el motor parte (de detenido a andando)."""
    out, prev = [], None
    for t, v in pts:
        if prev is not None and prev <= CORREA_ON < v:
            out.append(t)
        prev = v
    return out


def _tramos_sobre_100(pts: List[list]) -> List[dict]:
    """Tramos de lecturas seguidas >= 100 % fuera de la partida: inicio, fin, máximo, lecturas."""
    partidas = _partidas_motor(pts)
    tramos, cur = [], None
    for i, (t, v) in enumerate(pts):
        if v >= 100:
            if cur is None:
                j = bisect_right(partidas, t) - 1
                cur = dict(ini=t, fin=t, max=v, t_max=t, n=1,
                           partida=j >= 0 and t - partidas[j] < CORREA_PARTIDA_SEG)
            else:
                cur["n"] += 1
                if v > cur["max"]:
                    cur["max"], cur["t_max"] = v, t
            # el valor rige hasta la lectura siguiente (PI guarda por excepción), salvo un hueco largo
            sig = pts[i + 1][0] if i + 1 < len(pts) else t
            cur["fin"] = sig if sig - t <= CORREA_HUECO_SEG else t
            cur["activo"] = i + 1 == len(pts)
        elif cur is not None:
            tramos.append(cur)
            cur = None
    if cur is not None:
        tramos.append(cur)
    return [dict(c, dur=c["fin"] - c["ini"]) for c in tramos if not c["partida"]]


def _peaks_correa(pts: List[list]) -> List[tuple]:
    """Peaks >= 100 % (una vez por subida: se rearma bajo CORREA_REARME), fuera de la partida."""
    partidas = _partidas_motor(pts)
    peaks, armado = [], True
    for t, v in pts:
        j = bisect_right(partidas, t) - 1
        en_partida = j >= 0 and t - partidas[j] < CORREA_PARTIDA_SEG
        if v >= 100 and armado and not en_partida:
            peaks.append((t, v))
            armado = False
        if v < CORREA_REARME:
            armado = True
    return peaks


def _valor_en(pts: List[list], t: float) -> Optional[float]:
    """Último valor hasta t (vigente hasta CORREA_HUECO_SEG). Sin dato si el archivo de la señal termina antes
    de t (cada señal se exporta a su hora: la de un motor puede llegar hasta 10 min antes que la de otro)."""
    if not pts or t > pts[-1][0] + 60:
        return None
    i = bisect_right(pts, t, key=lambda p: p[0]) - 1
    return pts[i][1] if i >= 0 and t - pts[i][0] <= CORREA_HUECO_SEG else None


def _cruce_correa(cfg: dict, motores: Dict[str, List[list]], m: str, t: float, por_tag: Dict[str, dict]):
    """Otros motores de la correa en el instante t y tonelaje frente a la hora previa. Devuelve (texto, ctx)."""
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    partes, ctx = [], {}
    otros = {n: _valor_en(p, t) for n, p in motores.items() if n != m}
    sin_dato = [n for n, v in otros.items() if v is None and motores[n]]
    otros = {n: v for n, v in otros.items() if v is not None}
    if sin_dato:
        partes.append(f"sin dato aún de {', '.join(sin_dato)} a esa hora")
    if otros:
        ctx["otros_motores"] = {n: round(v, 1) for n, v in otros.items()}
        lista = ", ".join(f"{n} {fmt(v)} [%]" for n, v in otros.items())
        if all(v >= CORREA_OTRO_ALTO for v in otros.values()):
            partes.append(f"los demás motores también vienen altos ({lista}): la correa viene cargada")
        elif any(v >= CORREA_OTRO_ALTO for v in otros.values()):
            partes.append(f"demás motores: {lista}")
        else:
            partes.append(f"solo este motor sube ({lista}): posible desbalance de carga entre motores, revisar diferencial")
    pes = cfg.get("pesometro")
    if pes:
        w = _corr_pts(por_tag, pes)
        prev = [v for tt, v in w if t - 3600 <= tt < t - 300]
        evt = [v for tt, v in w if t - 300 <= tt <= t + 60]
        if prev and evt:
            pv, ev = sum(prev) / len(prev), max(evt)
            ctx["tonelaje"] = dict(tag=pes, evento=round(ev), prom_previo=round(pv))
            miles = lambda v: f"{v:,.0f}".replace(",", ".")
            var = (ev - pv) / pv * 100 if pv > 0 else None
            partes.append(f"tonelaje {miles(ev)} [t/h] (hora previa {miles(pv)} [t/h]"
                          + (f", {'+' if var >= 0 else ''}{fmt(var, 0)} %)" if var is not None else ")"))
    # Tolvas, buzones y silos que alimentan a la correa (origen) o que ella llena (destino)
    niveles = []
    for rol in ("origen", "destino"):
        p_n, c_n = _texto_niveles(cfg.get(rol) or [], rol, t, por_tag)
        partes.extend(p_n)
        niveles.extend(c_n)
    if niveles:
        ctx["niveles"] = niveles
    return ("; ".join(partes), ctx)


CORREA_GRAF_PTS = 200        # puntos por serie en el gráfico (se guarda el máximo de cada tramo: no se pierden los peaks)


def _reducir(pts: List[list], a: float, b: float, dec: int = 1) -> List[list]:
    """Puntos en [a, b], a lo más CORREA_GRAF_PTS (máximo de cada tramo), para no agrandar la respuesta de /api."""
    paso = max(1.0, (b - a) / CORREA_GRAF_PTS)
    cajas: Dict[int, list] = {}
    for t, v in pts:
        if a <= t <= b:
            k = int((t - a) // paso)
            if k not in cajas or v > cajas[k][1]:
                cajas[k] = [t, round(v, dec) if dec else round(v)]
    return [cajas[k] for k in sorted(cajas)]


def _series_correa(cfg: dict, motores: Dict[str, List[list]], por_tag: Dict[str, dict], a: float, b: float) -> List[dict]:
    series = [dict(tag=tag, nombre=f"Corriente {n} [%]", eje="vib", puntos=_reducir(motores[n], a, b))
              for n, tag in zip(motores, cfg["motores"])]
    pes = cfg.get("pesometro")
    if pes:
        w = _reducir(_corr_pts(por_tag, pes), a, b, 0)
        if w:
            series.append(dict(tag=pes, nombre=f"Tonelaje {pes} [t/h]", eje="propia", puntos=w))
    return series


def evaluar_corriente_correa(eq: str, cfg: dict, por_tag: Dict[str, dict]) -> List[dict]:
    nombres = [f"M{i}" for i in range(1, len(cfg["motores"]) + 1)]
    motores = {n: _corr_pts(por_tag, tag, CORREA_MAX_VALIDO) for n, tag in zip(nombres, cfg["motores"])}
    if not any(motores.values()):
        return []
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    nombre = f"{eq[:3]}-CV-{eq[3:].replace('CV', '')}"
    multi = len(nombres) > 1
    etiqueta = lambda m: f"motor {m} " if multi else ""
    out = []
    # 1) Sobreconsumo: el evento más reciente de la correa (el peor motor si coinciden)
    eventos = []
    for m, pts in motores.items():
        for tr in _tramos_sobre_100(pts):
            if tr["dur"] >= CORREA_SOBRE_SEG or (tr["max"] >= CORREA_FUERTE and tr["n"] >= 2):
                eventos.append(dict(tr, motor=m))
    if eventos:
        ult = max(eventos, key=lambda e: (e["ini"], e["max"]))
        # Otros motores con sobreconsumo a la vez (±2 min)
        juntos = sorted({e["motor"] for e in eventos if e is not ult and abs(e["ini"] - ult["ini"]) <= 120})
        n_ev = len({(e["motor"], e["ini"]) for e in eventos})
        crit = ult["dur"] >= CORREA_CRIT_SEG or ult["max"] >= CORREA_CRIT_VALOR or n_ev >= CORREA_CRIT_N
        dur = ult["dur"]
        dur_txt = f"{fmt(dur / 60)} min" if dur >= 120 else f"{dur:.0f} s"
        m = ult["motor"]
        texto = (f"{nombre}: Consumo de corriente {etiqueta(m)}sobre 100 %: máximo {fmt(ult['max'])} [%] a las "
                 f"{_iso(ult['t_max'])[11:19]}, {dur_txt} sobre 100 %"
                 + (" (sigue sobre 100 % en el último dato)" if ult.get("activo") else "") + ".")
        if juntos:
            texto += f" También sobre 100 % a la vez: {', '.join(juntos)}."
        if n_ev > 1:
            texto += f" {n_ev} sobreconsumos en los datos en memoria (~12 h)."
        cruce, ctx = _cruce_correa(cfg, motores, m, ult["t_max"], por_tag)
        if cruce:
            texto += " " + cruce[0].upper() + cruce[1:] + "."
        a, b = ult["ini"] - CORREA_GRAF_SEG, ult["fin"] + CORREA_GRAF_SEG
        out.append(dict(texto=texto, tipo="sobreconsumo_correa", titulo="Consumo de corriente sobre 100 %", contexto=ctx,
                        equipo=eq, nombre=nombre, motor=m, tag=cfg["motores"][nombres.index(m)],
                        nivel="crit" if crit else "warn", valor=round(ult["max"], 1), unidad="%",
                        t=_iso(ult["t_max"]), t_seg=ult["t_max"], inicio=_iso(ult["ini"]), duracion_s=round(dur),
                        activo=bool(ult.get("activo")), n_eventos=n_ev, simultaneos=juntos,
                        limite_h=100.0, limite_nombre="100 %", marca="máximo", g_desde=a, g_hasta=b,
                        series=_series_correa(cfg, motores, por_tag, a, b)))
    # 2) Peaks reiterados sobre 100 %: el motor con más peaks en 60 min
    mejor = None
    for m, pts in motores.items():
        peaks = _peaks_correa(pts)
        if len(peaks) < CORREA_PEAKS_N:
            continue
        tp = [t for t, _ in peaks]
        episodio = None   # [inicio, fin, máximo conteo]
        for i, t in enumerate(tp):
            n = i + 1 - bisect_left(tp, t - PEAKS_VENTANA)
            if n < CORREA_PEAKS_N:
                continue
            if episodio and t - episodio[1] <= PEAKS_UNIR_SEG:
                episodio[1], episodio[2] = t, max(episodio[2], n)
            else:
                episodio = [t, t, n]
        if episodio and (mejor is None or (episodio[1], episodio[2]) > (mejor[1][1], mejor[1][2])):
            mejor = (m, episodio, peaks)
    if mejor:
        m, (ini, fin, n_max), peaks = mejor
        pts = motores[m]
        en_ep = [(t, v) for t, v in peaks if ini - PEAKS_VENTANA <= t <= fin]
        t_max, v_max = max(en_ep, key=lambda p: p[1])
        dur = fin - ini
        med = _mediana([v for _, v in _en(pts, fin - PEAKS_VENTANA, fin)])
        crit = n_max >= CORREA_PEAKS_CRIT or dur >= PEAKS_CRIT_SEG
        texto = (f"{nombre}: Peaks reiterados sobre 100 %{' en motor ' + m if multi else ''}: {n_max} peaks en 60 min "
                 f"(se avisa desde {CORREA_PEAKS_N}), máximo {fmt(v_max)} [%]"
                 + (f", corriente mediana {fmt(med)} [%]" if med is not None else "")
                 + f". Desde las {_iso(ini - PEAKS_VENTANA)[11:16]}"
                 + (f", sostenido por {fmt(dur / 3600)} h." if dur >= 600 else "."))
        cruce, ctx = _cruce_correa(cfg, motores, m, fin, por_tag)
        if cruce:
            texto += " Al último peak: " + cruce + "."
        a, b = ini - PEAKS_VENTANA - 600, fin + 600
        a = max(a, b - 6 * 3600)
        out.append(dict(texto=texto, tipo="peaks_correa", titulo="Peaks reiterados sobre 100 %", contexto=ctx,
                        equipo=eq, nombre=nombre, motor=m, tag=cfg["motores"][nombres.index(m)],
                        nivel="crit" if crit else "warn", valor=n_max, unidad="peaks",
                        t=_iso(fin), t_seg=fin, inicio=_iso(ini - PEAKS_VENTANA), duracion_h=round(dur / 3600, 2),
                        umbral=CORREA_PEAKS_N, maximo=round(v_max, 1), mediana=round(med, 1) if med is not None else None,
                        limite_h=100.0, limite_nombre="100 %", marca="último peak", g_desde=a, g_hasta=b,
                        series=_series_correa(cfg, motores, por_tag, a, b)))
    return out


# ===== Alza del nivel de mineral en harneros secundarios y terciarios =====
# El sensor de nivel (LIT) sobre la malla mide la cama de mineral. Con el harnero operando, un alza
# brusca indica sobrecarga o embancamiento (más alimentación de la que el harnero alcanza a clasificar,
# malla tapada, harnero que pierde amplitud). Se cruza con la corriente del motor del harnero (sube con la
# carga), sus vibraciones (bajan si el harnero se ahoga), el alimentador, el chancador y el pesómetro de la
# línea, la correa de distribución y la tolva (Gustavo, 09-12-2026).
# Límite H por harnero sobre lo normal de cada sensor (03-12 al 09-12-2026, horas con el harnero operando):
# SN005/006/008/009/010 no pasan de 11 % (SN009 llegó a 74 % el 09-12 a las 11:29 con la corriente de
# 39 a 54 %); SN001 llega a 29 %, SN002 a 27 %, SN003 a 42 % y SN007 a 33 % en operación normal.
_VIT = lambda pref, letras: [f"{pref}{c}" for c in letras]
HARNEROS = {
    "S140SN001": dict(lit="S140SN001:LIT001", corr="S140SN001:II", vib=_VIT("S140SN001:VIT035", "ABCDEFG"), h=35.0,
                      alim=["S130FE002:SIT081", "S130FE003:SIT091"], chancador="S140CR002", correa=("S130CV002:II", "130-CV-002"), tolva=["S120:LIT018A", "S120:LIT018F"]),
    "S140SN002": dict(lit="S140SN002:LIT002", corr="S140SN002:II", vib=_VIT("S140SN002:VIT085", "ABCDEFG"), h=30.0,
                      alim=["S130FE004:SIT001", "S130FE005:SIT011"], chancador="S140CR003", correa=None, tolva=["S120:LIT018B", "S120:LIT018E"]),
    "S140SN003": dict(lit="S140SN003:LIT003", corr="S140:SN003_AI", vib=_VIT("S140SN003:VIT135", "ABCDEFG"), h=50.0,
                      alim=["S140FE006:SIT101", "S140FE007:SIT111"], chancador="S140CR004", correa=None, tolva=["S120:LIT018C", "S120:LIT018D"]),
    "S145SN005": dict(lit="S145_SN005:LIT206", corr="S145SN005:II", vib=_VIT("S145SN005:VIT150", "ABCDE"), h=20.0,
                      alim=["S145FE010:SIT021"], chancador="S145CR006", correa=None, tolva=["S145BN011:LIT015"]),
    "S145SN006": dict(lit="S145_SN006:LIT207", corr="S145SN006:II", vib=_VIT("S145SN006:VIT200", "ABCDE"), h=20.0,
                      alim=["S145FE011:SIT041"], chancador="S145CR007", correa=None, tolva=["S145BN011:LIT035"]),
    "S145SN007": dict(lit="S145_SN007:LIT208", corr="S145SN007:II", vib=_VIT("S145SN007:VIT250", "ABCDE"), h=40.0,
                      alim=["S145FE012:SIT061"], chancador="S145CR008", correa=("S140CV007:II", "140-CV-007"), tolva=["S145BN012:LIT055"]),
    "S145SN008": dict(lit="S145_SN008:LIT209", corr="S145SN008:II", vib=_VIT("S145SN008:VIT300", "ABCDE"), h=20.0,
                      alim=["S145FE013:SIT081"], chancador="S145CR009", correa=("S140CV007:II", "140-CV-007"), tolva=["S145BN012:LIT075"]),
    "S145SN009": dict(lit="S145_SN009:LIT210", corr="S145:SN009_AI", vib=_VIT("S145SN009:VIT350", "ABCDE"), h=20.0,
                      alim=["S145FE014:SIT101"], chancador="S145CR010", correa=("S140:CV008_II", "140-CV-008"), tolva=["S145BN013:LIT115"]),
    "S145SN010": dict(lit="S145_SN0010:LIT211", corr="S145:SN010_AI", vib=_VIT("S145SN010:VIT400", "ABCDE"), h=20.0,
                      alim=["S145FE015:SIT121"], chancador="S145CR011", correa=("S140:CV008_II", "140-CV-008"), tolva=["S145BN013:LIT118"]),
}
HARNERO_ON = 15.0          # %: corriente sobre esto = harnero operando (normal 40-55 %)
NIVEL_ALZA_MIN = 10.0      # puntos de %: el máximo debe superar al nivel previo (mediana) en al menos esto
NIVEL_MAX_VALIDO = 100.5   # %: sobre esto es un peak de señal
NIVEL_UNIR_SEG = 180       # s: lecturas sobre H separadas por menos de esto son el mismo episodio
NIVEL_BASE_SEG = 1800      # s: ventana previa para el nivel y las señales de referencia
NIVEL_PREVIO_SEG = 300     # s: el harnero debe venir operando al menos esto (no es la partida)
NIVEL_CRIT_SEG = 300       # s: sobre H por esto o más = crítica
NIVEL_CRIT_CORR = 8.0      # A: alza de la corriente del harnero que confirma la sobrecarga = crítica
NIVEL_SOLO_CORR = 4.0      # A: alza de corriente que valida un episodio de una sola lectura sobre H
NIVEL_CRIT_EVENTOS = 3     # episodios en los datos en memoria para pasar a crítica
NIVEL_CRUCE_ANTES = 300    # s: las señales asociadas se miran desde 5 min antes del episodio
NIVEL_CRUCE_DESPUES = 300  # s: ... hasta 5 min después
NIVEL_VIB_VAR = 0.3        # variación relativa de la vibración que se informa (30 %)
NIVEL_ALIM_VAR = 10.0      # puntos de %: cambio de velocidad del alimentador que se informa
NIVEL_CR_ALZA = 10.0        # puntos de %: alza de la corriente del chancador que se informa
NIVEL_CORREA_VAR = 10.0    # %: variación de la corriente de la correa que se informa
NIVEL_TOLVA_VAR = 10.0     # puntos de %: cambio del nivel de la tolva que se informa
NIVEL_DESPUES_SEG = 1200   # s: detención del harnero o del chancador hasta 20 min después del episodio
NIVEL_GRAF_SEG = 2700      # s: el gráfico muestra 45 min antes del episodio


def _pts_tag(por_tag: Dict[str, dict], tag: str, max_valido: float = None) -> List[list]:
    return sorted((p for p in (por_tag.get((tag or "").upper()) or {}).get("puntos") or []
                   if p[1] is not None and (max_valido is None or p[1] <= max_valido)), key=lambda p: p[0])


def _nombre_equipo(tag: str) -> str:
    """'S145FE014:SIT101' -> '145-FE-014', 'S145:SN009_AI' -> '145-SN-009'."""
    m = re.search(r"(1[0-9]{2})[_:]?([A-Z]{2})0*(\d+)", tag.upper())
    return f"{m.group(1)}-{m.group(2)}-{int(m.group(3)):03d}" if m else tag


def _episodios_nivel(lit: List[list], h: float, operando) -> List[dict]:
    """Tramos con el nivel sobre h (se unen lecturas separadas por menos de NIVEL_UNIR_SEG), con el harnero
    operando desde NIVEL_PREVIO_SEG antes y un alza de al menos NIVEL_ALZA_MIN sobre la mediana previa."""
    tramos, cur = [], None
    for i, (t, v) in enumerate(lit):
        if v >= h:
            if cur and t - cur["fin"] <= NIVEL_UNIR_SEG:
                cur["fin"], cur["n"] = t, cur["n"] + 1
                if v > cur["max"]:
                    cur["max"], cur["t_max"] = v, t
            else:
                cur = dict(ini=t, fin=t, n=1, max=v, t_max=t)
                tramos.append(cur)
        elif cur and cur["fin"] == lit[i - 1][0]:
            cur["fin_real"] = t        # primera lectura bajo h: fin del tramo
    out = []
    for e in tramos:
        e.setdefault("fin_real", e["fin"])
        if not operando(e["ini"], NIVEL_PREVIO_SEG):
            continue
        base = _mediana([v for _, v in _en(lit, e["ini"] - NIVEL_BASE_SEG, e["ini"] - 60)])
        if base is None:   # sin datos previos (ej. tras reiniciar el servidor): el nivel después del episodio
            base = _mediana([v for _, v in _en(lit, e["fin_real"] + 60, e["fin_real"] + NIVEL_BASE_SEG)])
        if base is None or e["max"] - base < NIVEL_ALZA_MIN:
            continue
        e["base"] = base
        e["dur"] = max(e["fin_real"] - e["ini"], 0)
        out.append(e)
    return out


def evaluar_nivel_harnero(eq: str, cfg: dict, por_tag: Dict[str, dict]) -> Optional[dict]:
    lit = _pts_tag(por_tag, cfg["lit"], NIVEL_MAX_VALIDO)
    corr = _pts_tag(por_tag, cfg["corr"])
    if len(lit) < 2 or not corr:
        return None
    h = cfg["h"]
    corr_f = _valor_fn(corr)

    def operando(t, previo):
        """Harnero operando en t y en los `previo` s anteriores (con corriente registrada)."""
        if (corr_f(t) or 0) <= HARNERO_ON or (corr_f(t - previo) or 0) <= HARNERO_ON:
            return False
        return all(v > HARNERO_ON for _, v in _en(corr, t - previo, t))

    def alza_corriente(ep):
        cb = _mediana([v for _, v in _en(corr, ep["ini"] - NIVEL_BASE_SEG, ep["ini"] - 60)])
        ce = [v for _, v in _en(corr, ep["ini"] - 60, ep["fin_real"] + 60)]
        return max(ce) - cb if cb is not None and ce else 0.0

    # Una sola lectura sobre H es un peak de señal, salvo que la corriente del harnero lo confirme
    eps = [x for x in _episodios_nivel(lit, h, operando) if x["n"] >= 2 or alza_corriente(x) >= NIVEL_SOLO_CORR]
    if not eps:
        return None
    e = eps[-1]
    ini, fin, base = e["ini"], e["fin_real"], e["base"]
    a_ref, b_ref = ini - NIVEL_BASE_SEG, ini - 60                  # referencia: la media hora previa
    a_ev, b_ev = ini - NIVEL_CRUCE_ANTES, fin + NIVEL_CRUCE_DESPUES  # evento y sus alrededores
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    hh = lambda t: _iso(t)[11:16]
    nombre = _nombre_equipo(eq)
    g_a, g_b = ini - NIVEL_GRAF_SEG, min(max(fin + NIVEL_DESPUES_SEG + 300, ini + 3600), max(p[0] for p in lit + corr))
    g_b = max(g_b, fin + 60)
    series = [dict(tag=cfg["lit"], nombre=f"Nivel mineral {cfg['lit'].split(':')[-1]} [%]", eje="vib",
                   puntos=[[t, round(v, 1)] for t, v in _en(lit, g_a, g_b)]),
              dict(tag=cfg["corr"], nombre="Corriente harnero [%]", eje="otro",
                   puntos=[[t, round(v, 1)] for t, v in _en(corr, g_a, g_b)])]
    hallazgos, contexto = [], {}
    # Corriente del harnero: alza frente a la mediana previa y detención posterior
    c_base = _mediana([v for _, v in _en(corr, a_ref, b_ref)])
    if c_base is None:   # PI guarda la corriente solo al cambiar: el último valor antes del episodio
        c_base = corr_f(ini - 60)
    c_ev = _en(corr, ini - 60, b_ev)
    c_max = max(c_ev, key=lambda p: p[1]) if c_ev else None
    alza_corr = (c_max[1] - c_base) if c_max and c_base is not None else None
    parada = next((t for t, v in _en(corr, ini, fin + NIVEL_DESPUES_SEG) if v <= HARNERO_ON), None)
    contexto["corriente"] = dict(tag=cfg["corr"], antes=round(c_base, 1) if c_base is not None else None,
                                 maximo=round(c_max[1], 1) if c_max else None, alza=round(alza_corr, 1) if alza_corr is not None else None,
                                 detencion=_iso(parada) if parada else None)
    if alza_corr is not None and alza_corr >= 2:
        txt_corr = (f"Corriente del harnero subió de {fmt(c_base, 0)} a {fmt(c_max[1], 0)} [%] (+{fmt(alza_corr, 0)} %"
                    f" a las {hh(c_max[0])}).")
    elif c_base is not None and not c_ev:
        txt_corr = f"Corriente del harnero sin registros durante el episodio (último valor {fmt(c_base, 0)} [%])."
    elif c_base is not None:
        txt_corr = f"Corriente del harnero sin alza ({fmt(c_base, 0)} [%] antes, máximo {fmt(c_max[1] if c_max else c_base, 0)} [%])."
    else:
        txt_corr = ""
    if parada:
        txt_corr += f" El harnero se detuvo a las {hh(parada)}."
    # Vibraciones del harnero: cambio de la mediana durante el episodio (el harnero ahogado pierde amplitud)
    vibs = []
    for vt in cfg.get("vib", []):
        vp = _pts_tag(por_tag, vt)
        vb = _mediana([v for _, v in _en(vp, a_ref, b_ref)])
        en_ev = [v for _, v in _en(vp, ini - 60, fin + 120)]
        if vb is None or not en_ev or vb < 0.5:
            continue
        v_min, v_max = min(en_ev), max(en_ev)
        if v_min <= vb * (1 - NIVEL_VIB_VAR):
            vibs.append((vt, "bajó", vb, v_min, vp))
        elif v_max >= vb * (1 + NIVEL_VIB_VAR) and v_max - vb >= 0.5:
            vibs.append((vt, "subió", vb, v_max, vp))
    if vibs:
        hallazgos.append("vibración " + ", ".join(f"{vt.split(':')[-1]} {d} de {fmt(vb)} a {fmt(vx)}" for vt, d, vb, vx, _ in vibs))
        for vt, _, _, _, vp in vibs[:3]:
            series.append(dict(tag=vt, nombre=f"Vibración {vt.split(':')[-1]}", eje="propia", puntos=[[t, round(v, 2)] for t, v in _en(vp, g_a, g_b)]))
    contexto["vibraciones"] = [dict(tag=vt, cambio=d, antes=round(vb, 2), evento=round(vx, 2)) for vt, d, vb, vx, _ in vibs]
    # Alimentadores: aceleraron antes del episodio, bajaron o se detuvieron
    for ft in cfg.get("alim", []):
        fp = _pts_tag(por_tag, ft)
        fb = _mediana([v for _, v in _en(fp, a_ref, ini - NIVEL_CRUCE_ANTES)])
        f_antes = [v for _, v in _en(fp, ini - NIVEL_CRUCE_ANTES, ini)]
        f_ev = [(t, v) for t, v in _en(fp, ini - 120, b_ev)]
        if fb is None or not (f_antes or f_ev):
            continue
        n_fe = _nombre_equipo(ft)
        txt = None
        if f_ev and min(v for _, v in f_ev) <= FEEDER_ON < fb:
            t_d = next(t for t, v in f_ev if v <= FEEDER_ON)
            txt = f"alimentador {n_fe} detenido a las {hh(t_d)} (venía a {fmt(fb, 0)} [%]; posible enclavamiento por nivel alto)"
            contexto["alimentador_detenido"] = _iso(t_d)
        elif f_antes and max(f_antes) - fb >= NIVEL_ALIM_VAR:
            txt = f"alimentador {n_fe} aceleró antes del alza de {fmt(fb, 0)} a {fmt(max(f_antes), 0)} [%]"
        elif f_ev and fb - min(v for _, v in f_ev) >= NIVEL_ALIM_VAR:
            txt = f"alimentador {n_fe} bajó de {fmt(fb, 0)} a {fmt(min(v for _, v in f_ev), 0)} [%]"
        if txt:
            hallazgos.append(txt)
            series.append(dict(tag=ft, nombre=f"Velocidad {n_fe} [%]", eje="otro", puntos=[[t, round(v, 1)] for t, v in _en(fp, g_a, g_b)]))
    # Chancador de la línea (recibe el sobretamaño del harnero): alza de corriente, quedó en vacío o se detuvo
    # hasta NIVEL_DESPUES_SEG después (ej. 145-SN-009 el 09-12-2026: elemento extraño en el chute de descarga
    # hacia el CR010, que se detuvo para retirarlo)
    cr = cfg.get("chancador")
    mt = (CHANCADORES_FILTRO.get(cr) or {}).get("motor")
    cr_parada = cr_vacio = None
    if mt:
        mp = _pts_tag(por_tag, mt)
        mb = _mediana([v for _, v in _en(mp, a_ref, b_ref)])
        m_ev = _en(mp, a_ev, b_ev)
        n_cr = _nombre_equipo(cr)
        if mb is not None and mb > MOTOR_ON:
            m_desp = _en(mp, ini - 60, fin + NIVEL_DESPUES_SEG)
            cr_parada = next((t for t, v in m_desp if v <= MOTOR_ON), None)
            carga = CARGA_CHANCADOR.get(cr)
            if carga and mb >= carga:
                ini_v = None   # en vacío: 1 min seguido bajo la corriente con carga, antes de detenerse
                for t, v in m_desp:
                    if cr_parada is not None and t >= cr_parada:
                        break
                    if v < carga:
                        ini_v = ini_v or t
                        if t - ini_v >= 60:
                            cr_vacio = ini_v
                            break
                    else:
                        ini_v = None
            m_max = max((v for _, v in m_ev), default=mb)
            contexto["chancador"] = dict(tag=mt, antes=round(mb, 1), maximo=round(m_max, 1),
                                         vacio=_iso(cr_vacio) if cr_vacio else None, detencion=_iso(cr_parada) if cr_parada else None)
            if m_max - mb >= NIVEL_CR_ALZA or (m_max >= 100 > mb):
                hallazgos.append(f"corriente chancador {n_cr} subió de {fmt(mb, 0)} a {fmt(m_max, 0)} [%]")
            if cr_vacio:
                hallazgos.append(f"chancador {n_cr} quedó en vacío a las {hh(cr_vacio)} (corriente de {fmt(mb, 0)} a bajo {fmt(carga, 0)} [%])")
            if cr_parada:
                hallazgos.append(f"chancador {n_cr} detenido a las {hh(cr_parada)}"
                                 + (f" ({fmt((cr_parada - e['t_max']) / 60, 0)} min después del máximo de nivel)" if cr_parada > e["t_max"] else ""))
            if m_max - mb >= NIVEL_CR_ALZA or cr_vacio or cr_parada:
                series.append(dict(tag=mt, nombre=f"Corriente {n_cr} [%]", eje="otro", puntos=[[t, round(v, 1)] for t, v in _en(mp, g_a, g_b)]))
    # Pesómetro de la línea: variación del tonelaje
    pes = PESOMETRO_LINEA.get(cr)
    if pes:
        wp = _pts_tag(por_tag, pes[0])
        wb = _mediana([v for _, v in _en(wp, a_ref, b_ref)])
        w_ev = [v for _, v in _en(wp, a_ev, b_ev)]
        if wb and wb > 100 and w_ev:
            w_max, w_min = max(w_ev), min(w_ev)
            miles = lambda v: f"{v:,.0f}".replace(",", ".")
            contexto["pesometro"] = dict(tag=pes[0], antes=round(wb), maximo=round(w_max), minimo=round(w_min))
            if (w_max / wb - 1) * 100 >= PESOMETRO_VAR:
                hallazgos.append(f"pesómetro línea {pes[2]} ({pes[1]}) subió de {miles(wb)} a {miles(w_max)} [t/h]")
            elif (1 - w_min / wb) * 100 >= 3 * PESOMETRO_VAR:
                hallazgos.append(f"pesómetro línea {pes[2]} ({pes[1]}) bajó de {miles(wb)} a {miles(max(w_min, 0))} [t/h]"
                                 + (" (línea detenida)" if w_min <= 100 else ""))
            if any(pes[1] in x for x in hallazgos):
                series.append(dict(tag=pes[0], nombre=f"Pesómetro {pes[1]} [t/h]", eje="propia", puntos=[[t, round(v)] for t, v in _en(wp, g_a, g_b)]))
    # Correa de distribución de la línea: variación de la corriente
    if cfg.get("correa"):
        ct, cn = cfg["correa"]
        cp = _pts_tag(por_tag, ct)
        cb = _mediana([v for _, v in _en(cp, a_ref, b_ref)])
        c_e = [v for _, v in _en(cp, a_ev, b_ev)]
        if cb and cb > 5 and c_e:
            c_hi, c_lo = max(c_e), min(c_e)
            if (c_hi / cb - 1) * 100 >= NIVEL_CORREA_VAR:
                hallazgos.append(f"corriente correa {cn} subió de {fmt(cb, 0)} a {fmt(c_hi, 0)}")
            elif (1 - c_lo / cb) * 100 >= NIVEL_CORREA_VAR:
                hallazgos.append(f"corriente correa {cn} bajó de {fmt(cb, 0)} a {fmt(c_lo, 0)}")
    # Tolva que alimenta al harnero: cambio de nivel
    for tt in cfg.get("tolva", []):
        tp = _pts_tag(por_tag, tt, NIVEL_MAX_VALIDO)
        if _nivel_congelado(tp, ini):
            continue
        rec, punto = NIVELES.get(tt, (f"tolva {_nombre_equipo(tt)}", tt.split(":")[-1]))
        tb = _mediana([v for _, v in _en(tp, a_ref, b_ref)])
        t_e = [v for _, v in _en(tp, a_ev, b_ev)]
        if tb is not None and t_e:
            if max(t_e) - tb >= NIVEL_TOLVA_VAR:
                hallazgos.append(f"nivel {rec} sobre {punto} subió de {fmt(tb, 0)} a {fmt(max(t_e), 0)} [%]")
            elif tb - min(t_e) >= NIVEL_TOLVA_VAR:
                hallazgos.append(f"nivel {rec} sobre {punto} bajó de {fmt(tb, 0)} a {fmt(min(t_e), 0)} [%]"
                                 + (" (bajo L, casi vacío: el harnero puede quedar sin carga)" if min(t_e) <= _limites_nivel(tt)["l"] else ""))
    contexto["hallazgos"] = hallazgos
    # Nivel: crítica si la corriente confirma la sobrecarga, si se sostiene, si el harnero se detuvo o si se repite
    n = len(eps)
    motivos = []
    if alza_corr is not None and alza_corr >= NIVEL_CRIT_CORR:
        motivos.append("corriente")
    if e["dur"] >= NIVEL_CRIT_SEG:
        motivos.append("sostenido")
    if parada:
        motivos.append("detención")
    if cr_parada:
        motivos.append("chancador detenido")
    if n >= NIVEL_CRIT_EVENTOS:
        motivos.append("repetido")
    nivel = "crit" if motivos else "warn"
    dur_txt = f"{fmt(e['dur'] / 60)} min" if e["dur"] >= 60 else f"{e['dur']:.0f} s"
    texto = (f"{nombre}: Alza de nivel de mineral en el harnero a {fmt(e['max'])} [%] a las {hh(e['t_max'])} "
             f"(H {fmt(h, 0)} %, nivel previo {fmt(base)} %), sobre H durante {dur_txt} con el harnero operando. "
             + txt_corr + _texto_cruce(hallazgos, " Sin cambios en vibraciones, alimentador, chancador, pesómetro ni tolva."))
    if n >= 2:
        texto += f" {n} episodios en las últimas {fmt((lit[-1][0] - lit[0][0]) / 3600, 0)} h ({', '.join(hh(x['ini']) for x in eps[-8:])})."
    if cr and (cr_parada or cr_vacio):
        diag = (f" Posible elemento extraño o atollo en el chute de descarga del harnero hacia el {_nombre_equipo(cr)}:"
                f" revisar el chute antes de volver a alimentar.")
    elif nivel == "crit":
        diag = " Posible sobrecarga o embancamiento del harnero: revisar alimentación, mallas y chute de descarga."
    else:
        diag = " Revisar alimentación y chute de descarga del harnero."
    contexto["diagnostico"] = diag.strip()
    texto += diag
    return dict(texto=texto, tipo="nivel_harnero", titulo="Alza de nivel de mineral", contexto=contexto, equipo=eq, nombre=nombre,
                tag=cfg["lit"], nivel=nivel, motivos=motivos, valor=round(e["max"], 1), unidad="%", t=_iso(e["t_max"]), t_seg=e["t_max"],
                inicio=_iso(ini), duracion_s=round(e["dur"]), nivel_previo=round(base, 1), n_eventos=n, eventos=[_iso(x["ini"]) for x in eps],
                corriente_antes=contexto["corriente"]["antes"], corriente_max=contexto["corriente"]["maximo"],
                corriente_alza=contexto["corriente"]["alza"], detencion=contexto["corriente"]["detencion"],
                chancador_detencion=_iso(cr_parada) if cr_parada else None, diagnostico=contexto["diagnostico"],
                limite_h=h, limite_nombre=f"H nivel {fmt(h, 0)} %", marca="máximo", g_desde=g_a, g_hasta=g_b, series=series)


# ===== Nivel de tolvas, buzones y silos: efecto en los equipos aguas abajo (y en la correa que los llena) =====
# Vacío: el nivel sobre un alimentador baja de NIVEL_VACIO con el alimentador entregando: el alimentador, el
# harnero o la correa y el chancador que siguen quedan sin carga (ej. buzón 145-BN-011 sobre FE-010: 11 h del
# 07-12 al 13-12 con el mínimo bajo 10 %). Lleno: el nivel sobre NIVEL_LLENO con la correa que lo llena andando:
# riesgo de rebalse o atollo del chute de descarga de esa correa (en el acopio grueso, el máximo del 12-13/12 fue
# 99 %; en los buzones, 83 %). Se cruza con la velocidad del alimentador, la corriente del equipo de abajo, el
# chancador de la línea y la corriente de la correa que llena el recipiente.
_RECIP_ARRIBA = {"acopio grueso": ("S120CV001:II", "120-CV-001"), "buzón 145-BN-012": ("S140CV007:II", "140-CV-007"),
                 "buzón 145-BN-013": ("S140:CV008_II", "140-CV-008"), "silo 147-BL-011": ("S147CV023:II", "147-CV-023")}


def _niveles_equipos() -> Dict[str, dict]:
    """Por sensor de nivel: alimentador bajo él, equipo de abajo (harnero o correa), chancador y correa que lo llena."""
    out = {}
    for hn, cfg in HARNEROS.items():
        for lit, fe in zip(cfg.get("tolva", []), cfg.get("alim", [])):
            out[lit] = dict(alim=fe, abajo=(cfg["corr"], _nombre_equipo(hn)), abajo_on=HARNERO_ON, chancador=cfg.get("chancador"),
                            eq_tag=cfg["lit"])
    for lit, fe, cv, n in [("S147BL011:LIT010", "S147FE018:SIT052", "S147CV013:II", "147-CV-013"),
                           ("S147BL011:LIT011", "S147FE019:SIT062", "S147CV014:II", "147-CV-014"),
                           ("S147BL011:LIT012", "S147FE020:SIT072", "S147:CV015_AI", "147-CV-015")]:
        out[lit] = dict(alim=fe, abajo=(cv, n), abajo_on=CORREA_ON, chancador=None, eq_tag=cv)
    for lit, d in out.items():
        d["arriba"] = _RECIP_ARRIBA.get(NIVELES.get(lit, ("",))[0])
    return out


NIVEL_EQUIPOS = _niveles_equipos()
NIVEL_EP_SEG = 120          # s: el nivel debe sostenerse al menos esto (vacío o lleno) para avisar
NIVEL_EP_UNIR_SEG = 180     # s: lecturas separadas por menos de esto son el mismo episodio
NIVEL_REC_CRIT_SEG = 600    # s: sostenido por esto o más = crítica
NIVEL_REC_CRIT_N = 3        # episodios en los datos en memoria para pasar a crítica
NIVEL_REC_GRAF_SEG = 3600   # s: el gráfico muestra 1 h antes del episodio


def _episodios_umbral(pts: List[list], cond) -> List[dict]:
    eps, cur = [], None
    for i, (t, v) in enumerate(pts):
        if cond(v):
            if cur and t - cur["fin"] <= NIVEL_EP_UNIR_SEG:
                cur["fin"], cur["n"] = t, cur["n"] + 1
                cur["ext"] = max(cur["ext"], v) if cur["lleno"] else min(cur["ext"], v)
            else:
                cur = dict(ini=t, fin=t, n=1, ext=v, lleno=None)
                eps.append(cur)
        elif cur:
            cur["fin"] = t      # el valor rige hasta la lectura siguiente (PI guarda por excepción)
            cur = None
    return eps


def evaluar_nivel_recipiente(lit: str, cfg: dict, por_tag: Dict[str, dict]) -> List[dict]:
    pts = _pts_nivel(por_tag, lit)
    # Congelado: se descarta, salvo que quede fijo sobre H (el silo topa en 75,0 % lleno: es nivel alto, no falla)
    if len(pts) < 2 or (_nivel_congelado(pts, pts[-1][0]) and pts[-1][1] < _limites_nivel(lit)["h"]):
        return []
    rec, sobre = NIVELES.get(lit, (_nombre_equipo(lit), lit.split(":")[-1]))
    fmt = lambda v, d=0: f"{v:.{d}f}".replace(".", ",")
    hh = lambda t: _iso(t)[11:16]
    fe_pts = _pts_tag(por_tag, cfg["alim"])
    ab_tag, ab_nom = cfg["abajo"]
    ab_pts = _pts_tag(por_tag, ab_tag)
    fe_f, ab_f = _valor_fn(fe_pts), _valor_fn(ab_pts)
    arriba = cfg.get("arriba")
    ar_pts = _pts_tag(por_tag, arriba[0], CORREA_MAX_VALIDO) if arriba else []
    ar_f = _valor_fn(ar_pts)
    out = []
    lims = _limites_nivel(lit)
    for lleno in (False, True):
        lim = lims["h"] if lleno else lims["l"]
        eps = _episodios_umbral(pts, (lambda v: v >= lim) if lleno else (lambda v: v <= lim))
        validos = []
        for e in eps:
            e["lleno"] = lleno
            e["ext"] = max(v for _, v in _en(pts, e["ini"], e["fin"])) if lleno else min(v for _, v in _en(pts, e["ini"], e["fin"]))
            e["dur"] = e["fin"] - e["ini"]
            if e["dur"] < NIVEL_EP_SEG:
                continue
            if lleno:
                # la correa que llena el recipiente debe venir andando (sin dato de ella, se avisa igual)
                if ar_pts and (ar_f(e["ini"]) or 0) <= CORREA_ON:
                    continue
            else:
                # el alimentador debe estar entregando (sin dato de él, el equipo de abajo andando)
                on = (fe_f(e["ini"]) or 0) > FEEDER_ON if fe_pts else (ab_f(e["ini"]) or 0) > cfg["abajo_on"]
                if not on:
                    continue
            validos.append(e)
        if not validos:
            continue
        e = validos[-1]
        ini, fin = e["ini"], e["fin"]
        activo = fin >= pts[-1][0]
        hallazgos, ctx, motivos = [], {}, []
        g_a, g_b = ini - NIVEL_REC_GRAF_SEG, max(fin + 900, ini + 1800)
        series = [dict(tag=lit, nombre=f"Nivel {rec} sobre {sobre} [%]", eje="vib", puntos=_reducir(pts, g_a, g_b))]
        prev = _mediana([v for _, v in _en(pts, ini - 3600, ini - 300)])
        # Alimentador bajo el recipiente
        if fe_pts:
            fb = _mediana([v for _, v in _en(fe_pts, ini - 1800, ini)])
            f_ev = _en(fe_pts, ini, fin + 300)
            n_fe = _nombre_equipo(cfg["alim"])
            if fb is not None and f_ev:
                f_min, f_max = min(v for _, v in f_ev), max(v for _, v in f_ev)
                ctx["alimentador"] = dict(tag=cfg["alim"], antes=round(fb, 1), minimo=round(f_min, 1), maximo=round(f_max, 1))
                if f_min <= FEEDER_ON < fb:
                    t_d = next(t for t, v in f_ev if v <= FEEDER_ON)
                    hallazgos.append(f"alimentador {n_fe} detenido a las {hh(t_d)} (venía a {fmt(fb)} [%])")
                    if not lleno:
                        motivos.append("alimentador detenido")
                elif not lleno and f_max - fb >= NIVEL_ALIM_VAR:
                    hallazgos.append(f"alimentador {n_fe} aceleró de {fmt(fb)} a {fmt(f_max)} [%] (intenta mantener la carga)")
                elif fb - f_min >= NIVEL_ALIM_VAR:
                    hallazgos.append(f"alimentador {n_fe} bajó de {fmt(fb)} a {fmt(f_min)} [%]")
                elif lleno and fb <= FEEDER_ON:
                    hallazgos.append(f"alimentador {n_fe} detenido (el recipiente no se descarga)")
                series.append(dict(tag=cfg["alim"], nombre=f"Velocidad {n_fe} [%]", eje="otro", puntos=_reducir(fe_pts, g_a, g_b)))
        if not lleno:
            # Equipo de abajo (harnero o correa): baja su corriente al quedar sin carga
            cb = _mediana([v for _, v in _en(ab_pts, ini - 1800, ini)])
            c_ev = _en(ab_pts, ini, fin + 300)
            if cb is not None and c_ev:
                c_min = min(v for _, v in c_ev)
                uni = "A" if ab_nom[4:6] == "SN" else "%"
                ctx["abajo"] = dict(tag=ab_tag, equipo=ab_nom, antes=round(cb, 1), minimo=round(c_min, 1))
                if c_min <= cfg["abajo_on"] < cb:
                    hallazgos.append(f"{ab_nom} detenido")
                    motivos.append(f"{ab_nom} detenido")
                elif cb > 0 and (cb - c_min) / cb >= 0.15:
                    hallazgos.append(f"corriente {ab_nom} bajó de {fmt(cb)} a {fmt(c_min)} [{uni}] (con menos carga)")
                series.append(dict(tag=ab_tag, nombre=f"Corriente {ab_nom} [{uni}]", eje="otro", puntos=_reducir(ab_pts, g_a, g_b)))
            # Chancador de la línea: queda en vacío
            cr = cfg.get("chancador")
            mt = (CHANCADORES_FILTRO.get(cr) or {}).get("motor")
            carga = CARGA_CHANCADOR.get(cr)
            if mt and carga:
                mp = _pts_tag(por_tag, mt)
                mb = _mediana([v for _, v in _en(mp, ini - 1800, ini)])
                m_ev = _en(mp, ini, fin + 300)
                if mb is not None and mb >= carga and m_ev and min(v for _, v in m_ev) < carga:
                    m_min = min(v for _, v in m_ev)
                    hallazgos.append(f"chancador {_nombre_equipo(cr)} bajó a {fmt(m_min)} [%] de corriente (en vacío bajo {fmt(carga)} %)")
                    motivos.append("chancador en vacío")
                    ctx["chancador"] = dict(tag=mt, antes=round(mb, 1), minimo=round(m_min, 1))
                    series.append(dict(tag=mt, nombre=f"Corriente {_nombre_equipo(cr)} [%]", eje="otro", puntos=_reducir(mp, g_a, g_b)))
        if lleno and arriba and ar_pts:
            # Correa que llena el recipiente: corriente alta (chute cargado) o detención (enclavamiento por nivel)
            a_ev = _en(ar_pts, ini - 300, fin + 300)
            if a_ev:
                a_max = max(v for _, v in a_ev)
                parada = next((t for t, v in a_ev if t >= ini and v <= CORREA_ON), None)
                ctx["correa_arriba"] = dict(tag=arriba[0], equipo=arriba[1], maximo=round(a_max, 1), detencion=_iso(parada) if parada else None)
                if parada:
                    hallazgos.append(f"correa {arriba[1]} detenida a las {hh(parada)} (posible enclavamiento por nivel alto)")
                    motivos.append(f"{arriba[1]} detenida")
                if a_max >= 100:
                    hallazgos.append(f"corriente {arriba[1]} llegó a {fmt(a_max, 1)} [%] (chute cargado)")
                    motivos.append("sobreconsumo correa")
                series.append(dict(tag=arriba[0], nombre=f"Corriente {arriba[1]} [%]", eje="otro", puntos=_reducir(ar_pts, g_a, g_b)))
        if e["dur"] >= NIVEL_REC_CRIT_SEG:
            motivos.append("sostenido")
        if lleno and e["ext"] >= lims["hh"]:
            motivos.append(f"sobre HH {fmt(lims['hh'])} %")
        if len(validos) >= NIVEL_REC_CRIT_N:
            motivos.append("repetido")
        dur = e["dur"]
        dur_txt = f"{fmt(dur / 60, 1)} min" if dur >= 120 else f"{dur:.0f} s"
        nombre = f"{rec} ({sobre})"
        if lleno:
            titulo = "Nivel alto (HH)" if e["ext"] >= lims["hh"] else "Nivel alto (H)"
            texto = (f"{nombre}: Nivel alto, máximo {fmt(e['ext'])} [%] desde las {hh(ini)}, "
                     f"{dur_txt} sobre H {fmt(lim)} % (HH {fmt(lims['hh'])} %)" + (" (sigue)" if activo else "") + (f" (hora previa {fmt(prev)} %)" if prev is not None else "")
                     + (f", con la correa {arriba[1]} alimentando" if arriba else "") + ".")
            diag = (f" Riesgo de rebalse o atollo en el chute de descarga de la {arriba[1]}: revisar la descarga del recipiente."
                    if arriba else " Riesgo de rebalse: revisar la descarga del recipiente.")
        else:
            titulo = "Nivel bajo (L)"
            texto = (f"{nombre}: Nivel bajo L {fmt(lim)} % ({fmt(e['ext'])} [%] mínimo) desde las {hh(ini)}, {dur_txt}"
                     + (" (sigue)" if activo else "") + (f" (hora previa {fmt(prev)} %)" if prev is not None else "")
                     + f", con el alimentador entregando.")
            diag = f" {ab_nom}{' y ' + _nombre_equipo(cfg['chancador']) + ' pueden' if cfg.get('chancador') else ' puede'} quedar sin carga: revisar el abastecimiento de {rec}."
        texto += _texto_cruce(hallazgos, "") + diag
        if len(validos) >= 2:
            texto += f" {len(validos)} episodios en los datos en memoria ({', '.join(hh(x['ini']) for x in validos[-6:])})."
        ctx.update(hallazgos=hallazgos, diagnostico=diag.strip())
        # tag: el sensor de nivel; equipo_tag: un tag del equipo afectado, para ubicar la alarma en el panel
        tag_eq = arriba[0] if lleno and arriba else cfg.get("eq_tag", ab_tag)
        out.append(dict(texto=texto, tipo="nivel_lleno" if lleno else "nivel_vacio", titulo=titulo, contexto=ctx, equipo=lit,
                        nombre=nombre, recipiente=rec, sobre=sobre, tag=lit, equipo_tag=tag_eq, equipo_afectado=arriba[1] if lleno and arriba else ab_nom,
                        nivel="crit" if motivos else "warn", motivos=motivos, valor=round(e["ext"], 1), unidad="%",
                        t=_iso(ini), t_seg=ini, inicio=_iso(ini), fin=_iso(fin), duracion_s=round(dur), activo=activo,
                        nivel_previo=round(prev, 1) if prev is not None else None, n_eventos=len(validos),
                        limite_h=lim, limite_hh=lims["hh"] if lleno else None, limite_l=lims["l"],
                        limite_nombre=f"{'H' if lleno else 'L'} {fmt(lim)} %", marca="inicio",
                        g_desde=g_a, g_hasta=g_b, series=series))
    return out



# ---------------------------------------------------------------------------------------------
# Vibración de los tambores acidificadores 150-AD-001/002/003, cruzada con la corriente del motor,
# el tonelaje de la correa que lo alimenta (147-CV-013/014/015) y la velocidad del tambor (RPM).
# Las alarmas H/HH por sensor del panel saltaban siempre: con el tambor detenido o partiendo, por peaks
# de una sola lectura (VIT072P llega a 47 mm/s en un punto con el promedio en 2) y en sensores que
# operan todo el tiempo sobre H (VIT072H y casi todos los del 150-AD-003). Aquí:
#   - solo cuenta el tambor operando (corriente sobre TAMBOR_ON), sin los primeros TAMBOR_PARTIDA_SEG
#     tras la partida ni el último minuto antes de detenerse;
#   - el valor «instantáneo» es la mediana móvil de 5 min de las medianas por minuto (un peak aislado no
#     la mueve); el «promedio» es la mediana del sensor en las 6 h previas con el tambor operando
#     (su nivel habitual);
#   - hay evento si el instantáneo supera H y además su nivel habitual por un factor (VIB_TB_ALZA), por
#     al menos VIB_TB_MIN_SEG: un sensor que siempre está sobre H no alarma salvo que suba sobre lo suyo;
#   - el evento se cruza con corriente, tonelaje y RPM (valor en el máximo y promedio de la hora previa y
#     del evento) para separar causas operacionales (cambio de velocidad, alza de carga, tambor sin carga)
#     de una causa mecánica probable (sube la vibración sin que cambie nada de la operación).
#   - la vibración depende fuertemente de la velocidad (informe del 150-AD-003, 11-12-2026: resonancia
#     cerca de 6 RPM, a 6,0 RPM el VIT122C marca 46 mm/s y a 7,0 RPM 13 mm/s). Por eso el nivel de
#     referencia es la vibración esperada para la velocidad del momento (curva del informe) y, en los
#     sensores sin curva, el nivel habitual calculado solo con los minutos a velocidad similar. La alarma
#     es por índice: real / esperado > VIB_TB_ALZA, no por los límites H fijos.
#   - sensores con señal no válida (VIB_TB_EXCLUIDOS) no se evalúan; los de lectura dudosa (VIB_TB_DUDOSOS)
#     solo dan alarma de advertencia «no confirmada» si los demás sensores siguen normales.
#   - alarma aparte si el tambor opera sostenido dentro de la banda de resonancia (RESONANCIA_RPM).
# ---------------------------------------------------------------------------------------------
# Sensores de vibración con límites (Excel «Area seca»: H = alarma, HH = trip), en mm/s
VIB_TAMBORES = {
    "150AD001": [
        ("S150AD001:VIT022A", "descanso inferior rodillo inferior lado izquierdo", 12, 25),
        ("S150AD001:VIT022B", "descanso superior rodillo inferior lado izquierdo", 12, 25),
        ("S150AD001:VIT022C", "general", 7, 15),
        ("S150AD001:VIT022D", "descanso inferior rodillo inferior lado derecho", 12, 25),
        ("S150AD001:VIT022E", "descanso superior rodillo inferior lado derecho", 12, 25),
        ("S150AD001:VIT022F", "descanso inferior piñon", 12, 25),
        ("S150AD001:VIT022H", "vertical reductor", 7, 15),
        ("S150AD001:VIT022J", "horizontal lado eje de alta", 12, 25),
        ("S150AD001:VIT022K", "motor lado eje de alta", 12, 25),
        ("S150AD001:VIT022L", "motor lado ventilador", 7, 15),
        ("S150AD001:VIT022M", "descanso inferior rodillo superior lado izquierdo", 12, 25),
        ("S150AD001:VIT022N", "descanso superior rodillo superior lado izquierdo", 12, 25),
        ("S150AD001:VIT022O", "descanso inferior rodillo superior lado derecho", 12, 25),
        ("S150AD001:VIT022P", "descanso superior rodillo superior lado derecho", 12, 25),
    ],
    "150AD002": [
        ("S150AD002:VIT072A", "descanso superior rodillo superior lado izquierdo", 12, 21.7),
        ("S150AD002:VIT072B", "descanso inferior rodillo superior lado izquierdo", 12, 21.7),
        ("S150AD002:VIT072C", "motor lado ventilador", 7, 15),
        ("S150AD002:VIT072D", "motor lado eje de alta", 12, 25),
        ("S150AD002:VIT072E", "horizontal lado eje de alta", 12, 25),
        ("S150AD002:VIT072F", "vertical reductor", 12, 25),
        ("S150AD002:VIT072G", "descanso inferior piñon", 12, 25),
        ("S150AD002:VIT072H", "descanso superior piñon", 7, 15),
        ("S150AD002:VIT072J", "descanso superior rodillo inferior lado izquierdo", 12, 25),
        ("S150AD002:VIT072K", "general", 7, 15),
        ("S150AD002:VIT072L", "descanso inferior rodillo inferior lado derecho", 7, 15),
        ("S150AD002:VIT072M", "descanso superior rodillo inferior lado derecho", 12, 25),
        ("S150AD002:VIT072N", "descanso inferior rodillo superior lado derecho", 12, 25),
        ("S150AD002:VIT072O", "descanso superior rodillo superior lado derecho", 12, 25),
        ("S150AD002:VIT072P", "descanso inferior rodillo inferior lado izquierdo", 12, 25),
    ],
    "150AD003": [
        ("S150:VIT122A", "descanso superior rodillo superior lado izquierdo", 7, 15),
        ("S150:VIT122B", "descanso inferior rodillo superior lado izquierdo", 7, 15),
        ("S150:VIT122C", "motor lado ventilador", 7, 15),
        ("S150:VIT122D", "motor lado eje de alta", 7, 15),
        ("S150:VIT122E", "horizontal lado eje de alta", 7, 15),
        ("S150:VIT122F", "vertical reductor", 7, 15),
        ("S150:VIT122G", "reductor eje lado de baja", 7, 15),
        ("S150:VIT122H", "descanso superior piñon", 7, 15),
        ("S150AD003:VIT122I", "descanso inferior piñon", 7, 15),
        ("S150:VIT122J", "descanso superior rodillo inferior lado izquierdo", 7, 15),
        ("S150:VIT122K", "descanso inferior rodillo inferior lado izquierdo", 7, 15),
        ("S150:VIT122M", "descanso superior rodillo inferior lado derecho", 7, 15),
        ("S150:VIT122L", "descanso inferior rodillo inferior lado derecho", 7, 15),
        ("S150:VIT122N", "descanso inferior rodillo superior lado derecho", 7, 15),
        ("S150:VIT122O", "descanso superior rodillo superior lado derecho", 7, 15),
    ],
}
# Señales de operación de cada tambor. Velocidad (RPM): S150AD001:SV00102, S150AD002:SV00202 y
# S150:AD00301_ST (tags confirmados por Gustavo, 11-12-2026).
TAMBORES_SENALES = {
    "150AD001": dict(corr="S150AD001:II", rpm=["S150AD001:SV00102"], ton="C147CV013:WIT217", correa="147-CV-013"),
    "150AD002": dict(corr="S150AD002:II", rpm=["S150AD002:SV00202"], ton="C147CV014:WIT267", correa="147-CV-014"),
    "150AD003": dict(corr="S150:AD00301_II", rpm=["S150:AD00301_ST"], ton="C147CV015:WIT317", correa="147-CV-015"),
}
TAMBOR_ON = 10.0            # % de corriente: sobre esto el tambor está girando (normal 35-45 %)
TAMBOR_PARTIDA_SEG = 600    # s: tras la partida la vibración se acomoda; no se evalúa
TAMBOR_PARADA_SEG = 60      # s: tampoco el último minuto antes de detenerse
VIB_TB_VENTANA_MIN = 5      # min: mediana móvil del valor instantáneo
VIB_TB_BASE_SEG = 6 * 3600  # s: ventana del nivel habitual (con el tambor operando)
VIB_TB_BASE_HUECO = 1800    # s: el nivel habitual se toma hasta 30 min antes (no incluye el alza)
VIB_TB_BASE_MIN = 60        # min con datos operando para tener nivel habitual
VIB_TB_ALZA = 1.3           # el instantáneo debe superar 1,3 veces el nivel habitual
VIB_TB_ALZA_MIN = 1.0       # mm/s: y superarlo al menos en esto
VIB_TB_MIN_SEG = 180        # s: duración mínima del evento
VIB_TB_UNIR_SEG = 300       # s: tramos separados por menos de esto son el mismo evento (y entre sensores)
VIB_TB_SOSTENIDO_SEG = 1800 # s: evento sostenido (crítico si no hay causa operacional)
VIB_TB_CRUCE_SEG = 900      # s: cambios de operación desde 15 min antes del evento
VIB_TB_RPM_VAR = 0.3        # RPM: cambio de velocidad que se informa
VIB_TB_TON_VAR = 15.0       # %: variación del tonelaje frente a la hora previa
VIB_TB_TON_MIN = 300.0      # t/h: bajo esto el tambor gira prácticamente sin carga
VIB_TB_CORR_VAR = 10.0      # %: variación relativa de la corriente frente a la hora previa
VIB_TB_PEAK_SOLO = 3        # peaks aislados sobre HH en la última hora (sin evento) que se mencionan
VIB_TB_GRAF_SEG = 3 * 3600  # s: horas antes del evento en el gráfico
VIB_TB_RPM_BIN = 0.2        # RPM: «velocidad similar» para el nivel habitual de los sensores sin curva
VIB_TB_BASE_RPM_MIN = 30    # min a velocidad similar para usar ese nivel habitual (si no, el de todas las velocidades)
VIB_TB_DUDOSO_OK = 1.15     # índice bajo el cual los demás sensores se consideran normales para la velocidad
VIB_TB_RES_SEG = 1800       # s: operación sostenida en la banda de resonancia que se alarma
VIB_TB_RES_HUECO = 300      # s: interrupciones menores a esto no cortan la operación en la banda
# Sensores que no se usan (Gustavo / informe 11-12-2026)
VIB_TB_EXCLUIDOS = {
    "S150:VIT122D": "señal no válida (ruta 13-16 mm/s con PI en 2 mm/s)",
}
# Sensores con lectura dudosa: por sí solos solo advierten, como lectura no confirmada
VIB_TB_DUDOSOS = {
    "S150:VIT122E": "lecturas espurias desde el 08-12 (en terreno 14 mm/s con PI en 40)",
    "S150:VIT122F": "lee 3 a 4 veces menos que la medición de ruta",
}
# Vibración esperada según la velocidad (mm/s, PI, informe análisis vibraciones tambor 3 del 11-12-2026,
# periodo base 21-11 a 07-12). Entre puntos se interpola; fuera del rango se usa el extremo.
VIB_ESPERADA_RPM = {
    "150AD003": dict(
        rpm=[5.5, 5.8, 6.0, 6.2, 6.4, 6.6, 6.8, 7.0],
        curvas={
            "S150:VIT122C": [44.9, 45.1, 46.2, 35.2, 28.5, 23.2, 16.1, 12.8],
            "S150:VIT122E": [21.7, 22.8, 25.6, 18.7, 15.7, 13.2, 9.7, 7.8],
            "S150:VIT122H": [22.4, 23.2, 24.7, 17.1, 14.0, 11.5, 8.9, 7.6],
            "S150AD003:VIT122I": [15.8, 16.6, 18.1, 13.7, 11.5, 10.1, 8.4, 7.5],
            "S150:VIT122F": [6.1, 6.2, 6.8, 6.0, 6.3, 6.8, 6.6, 6.1],
            "S150:VIT122G": [5.3, 6.6, 6.2, 6.7, 9.0, 8.9, 7.2, 6.6],
        }),
}
# Banda de velocidad de resonancia (RPM): operar sostenido aquí multiplica la vibración
RESONANCIA_RPM = {"150AD003": (5.4, 6.3)}


def _operacion_tambor(corr: List[list]):
    """f(t) -> True si el tambor está girando en t, fuera de la partida y del minuto previo a detenerse."""
    pts = [(t, v) for t, v in corr if v is not None]
    corr_f = _valor_fn(pts)
    partidas, prev = [], None
    for t, v in pts:
        if prev is not None and prev <= TAMBOR_ON < v:
            partidas.append(t)   # si el primer dato ya viene andando, el tambor venía operando
        prev = v
    t0 = pts[0][0] if pts else None

    def f(t):
        if t0 is None or t < t0:
            return False
        if (corr_f(t) or 0) <= TAMBOR_ON or (corr_f(t + TAMBOR_PARADA_SEG) or 0) <= TAMBOR_ON:
            return False
        k = bisect_right(partidas, t) - 1
        return k < 0 or t - partidas[k] >= TAMBOR_PARTIDA_SEG
    return f, partidas


def _prom_escalon(fn, a: float, b: float, paso: int = 60, minimo: float = None) -> Optional[float]:
    """Promedio en el tiempo de una señal guardada por excepción (valor vigente cada `paso` s). Con
    `minimo`, solo los valores sobre él (ej. la corriente con el tambor girando)."""
    vs = [fn(t) for t in range(int(a), int(b) + 1, paso)]
    vs = [v for v in vs if v is not None and (minimo is None or v > minimo)]
    return sum(vs) / len(vs) if vs else None


def _esperada_fn(eq: str, tag: str):
    """f(rpm) -> vibración esperada del sensor a esa velocidad (None si el sensor no tiene curva)."""
    cfg = VIB_ESPERADA_RPM.get(eq)
    ys = cfg and cfg["curvas"].get(tag)
    if not ys:
        return None
    xs = cfg["rpm"]

    def f(r):
        if r is None:
            return None
        if r <= xs[0]:
            return ys[0]
        if r >= xs[-1]:
            return ys[-1]
        k = bisect_right(xs, r)
        x0, x1, y0, y1 = xs[k - 1], xs[k], ys[k - 1], ys[k]
        return y0 + (y1 - y0) * (r - x0) / (x1 - x0)
    return f


def _eventos_vib(pts: List[list], operando, h: float, rpm_f=None, esp_fn=None):
    """Medianas por minuto con el tambor operando, instantáneo (mediana móvil) y nivel de referencia;
    devuelve los tramos en que el instantáneo supera max(H, VIB_TB_ALZA × referencia) y la serie por
    minuto (t, instantáneo, referencia, máximo). La referencia es la vibración esperada para la velocidad
    (esp_fn) o, sin curva, el nivel habitual a velocidad similar (o de todas las velocidades)."""
    por_min: Dict[int, List[float]] = {}
    for t, v in pts:
        if operando(t):
            por_min.setdefault(int(t // 60), []).append(v)
    mins = sorted(por_min)
    if not mins:
        return [], [], {}
    med = {m: _mediana(por_min[m]) for m in mins}
    vel = {m: rpm_f(m * 60 + 59) for m in mins} if rpm_f else {}
    # vibración esperada de cada minuto, una sola vez (antes se recalculaba 11 veces por minuto en la ventana ±5 min)
    esp_min = ({x: esp_fn(rpm_f(x * 60 + 59)) for x in range(mins[0] - VIB_TB_VENTANA_MIN, mins[-1] + VIB_TB_VENTANA_MIN + 1)}
               if esp_fn else {})
    # Sin 1 h de datos previos (inicio de los datos o tras reiniciar el servidor), el nivel habitual es la
    # mediana de todo el periodo con el tambor operando
    base_global = _mediana(list(med.values())) if len(mins) >= VIB_TB_BASE_MIN else None
    serie, tipos, base_cache, en_evento = [], [], {}, set()
    for i, m in enumerate(mins):
        vent = [x for x in mins[max(0, i - VIB_TB_VENTANA_MIN + 1): i + 1] if m - x < VIB_TB_VENTANA_MIN]
        inst = _mediana([med[x] for x in vent])
        ref, tipo = None, None
        if esp_fn:
            # esperada: la mayor con la velocidad de ±VIB_TB_VENTANA_MIN min (la vibración no sigue a la velocidad
            # en el mismo minuto y la velocidad se registra por excepción)
            esps = [e for e in (esp_min[x] for x in range(m - VIB_TB_VENTANA_MIN, m + VIB_TB_VENTANA_MIN + 1))
                    if e is not None]
            if esps:
                ref, tipo = max(esps), "esperado"
        if ref is None:
            r = vel.get(m)
            kb = (m // 10, None if r is None else round(r / VIB_TB_RPM_BIN))
            if kb not in base_cache:
                ini_b, fin_b = m - VIB_TB_BASE_SEG // 60, m - VIB_TB_BASE_HUECO // 60
                lo, hi = bisect_left(mins, ini_b), bisect_left(mins, fin_b)
                # sin los minutos ya en evento: un alza que se sostiene no pasa a ser «lo habitual»
                vals = [x for x in mins[lo:hi] if x not in en_evento]
                sim = [med[x] for x in vals if r is not None and vel.get(x) is not None and abs(vel[x] - r) <= VIB_TB_RPM_BIN]
                if len(sim) >= VIB_TB_BASE_RPM_MIN:
                    base_cache[kb] = (_mediana(sim), "habitual_rpm")
                elif len(vals) >= VIB_TB_BASE_MIN:
                    base_cache[kb] = (_mediana([med[x] for x in vals]), "habitual")
                else:
                    base_cache[kb] = (base_global, "habitual")
            ref, tipo = base_cache[kb]
        umbral = h if ref is None else max(h, ref * VIB_TB_ALZA, ref + VIB_TB_ALZA_MIN)
        # los minutos en alza no forman el nivel habitual, salvo los de una velocidad sin historia aún
        # (tras un cambio de velocidad, el nivel de la nueva velocidad se forma con sus propios datos)
        if inst is not None and inst >= umbral and not (tipo == "habitual" and vel.get(m) is not None):
            en_evento.add(m)
        serie.append((m * 60, inst, ref, max(por_min[m])))
        tipos.append((tipo, vel.get(m), umbral))
    tramos, cur = [], None
    for (t, inst, ref, vmax), (tipo, r, umbral) in zip(serie, tipos):
        if inst is not None and inst >= umbral:
            if cur and t - cur["fin"] <= VIB_TB_UNIR_SEG:
                cur["fin"] = t
            else:
                cur = dict(ini=t, fin=t, max=inst, t_max=t, base=ref, ref_tipo=tipo, rpm=r, peak=vmax, indice=None)
                tramos.append(cur)
            if inst >= cur["max"]:
                cur.update(max=inst, t_max=t, base=ref, ref_tipo=tipo, rpm=r)
            cur["peak"] = max(cur["peak"], vmax)
    for x in tramos:
        x["indice"] = x["max"] / x["base"] if x["base"] else None
    return [x for x in tramos if x["fin"] - x["ini"] + 60 >= VIB_TB_MIN_SEG], serie, med


def evaluar_vib_tambor(eq: str, por_tag: Dict[str, dict], con_aviso: Optional[set] = None) -> Optional[dict]:
    """con_aviso: tags (en mayúsculas) con aviso SAP abierto; no se evalúan (falla conocida del sensor)."""
    cfg = TAMBORES_SENALES[eq]
    corr = _pts_tag(por_tag, cfg["corr"])
    if not corr:
        return None
    operando, partidas = _operacion_tambor(corr)
    corr_f = _valor_fn(corr)
    rpm_tag = next((t for t in cfg["rpm"] if _pts_tag(por_tag, t)), None)
    rpm = _pts_tag(por_tag, rpm_tag) if rpm_tag else []
    rpm_f = _valor_fn(rpm)
    ton = _pts_tag(por_tag, cfg["ton"])
    ton_f = _valor_fn(ton)
    fin_datos = corr[-1][0]
    eventos, cronicos, peaks_solos, series_tag = [], [], [], {}
    for tag, desc, h, hh in VIB_TAMBORES[eq]:
        h, hh = limite(tag, "h", h), limite(tag, "hh", hh)
        if tag in VIB_TB_EXCLUIDOS or (con_aviso and tag.upper() in con_aviso):
            continue
        pts = _pts_tag(por_tag, tag)
        if len(pts) < 10:
            continue
        fin_datos = max(fin_datos, pts[-1][0])
        tramos, serie, _ = _eventos_vib(pts, operando, h, rpm_f if rpm else None, _esperada_fn(eq, tag))
        series_tag[tag] = serie
        for x in tramos:
            eventos.append(dict(x, tag=tag, desc=desc, h=h, hh=hh, pts=pts, actual=serie[-1][1], t_actual=serie[-1][0]))
        # Sensores que operan siempre sobre H (nivel habitual sobre H): se informan, no alarman por sí solos
        ult = [s for s in serie if s[0] >= serie[-1][0] - 3600] if serie else []
        b_ult = _mediana([s[1] for s in ult if s[1] is not None])
        r_ult = _mediana([s[2] for s in ult if s[2]])
        normal_vel = _esperada_fn(eq, tag) is not None and r_ult and b_ult is not None and b_ult < r_ult * VIB_TB_DUDOSO_OK
        if b_ult is not None and b_ult >= h and not normal_vel and not any(x["fin"] >= serie[-1][0] - 600 for x in tramos):
            cronicos.append(dict(tag=tag, desc=desc, nivel=round(b_ult, 1), h=h))
        # Peaks aislados (una lectura sobre HH con el instantáneo bajo H) en la última hora
        if serie:
            inst_f = {s[0]: s[1] for s in serie}
            n = sum(1 for t, v in pts if t >= fin_datos - 3600 and v >= hh and operando(t)
                    and (inst_f.get(int(t // 60) * 60) or 0) < h)
            if n >= VIB_TB_PEAK_SOLO:
                peaks_solos.append(dict(tag=tag, n=n, maximo=round(max(v for t, v in pts if t >= fin_datos - 3600), 1), hh=hh))
    if not eventos:
        return None
    # Eventos de varios sensores que se traslapan (±VIB_TB_UNIR_SEG) son un mismo evento del tambor; se informa el más reciente
    eventos.sort(key=lambda x: x["ini"])
    grupos, g = [], None
    for x in eventos:
        if g and x["ini"] <= g["fin"] + VIB_TB_UNIR_SEG:
            g["sens"].append(x)
            g["fin"] = max(g["fin"], x["fin"])
        else:
            g = dict(ini=x["ini"], fin=x["fin"], sens=[x])
            grupos.append(g)
    g = grupos[-1]
    # Sensor principal: entre los que siguen en evento al final del grupo, el más alto respecto de su H
    # (un evento largo de varios sensores no debe quedar con la hora de un máximo antiguo)
    # (y entre ellos, primero los de lectura confiable; el orden es por índice sobre su referencia)
    sens = sorted(g["sens"], key=lambda x: (x["fin"] < g["fin"] - VIB_TB_UNIR_SEG, x["tag"] in VIB_TB_DUDOSOS,
                                            -(x["indice"] or x["max"] / x["h"])))
    p = sens[0]
    por_vel = p["ref_tipo"] == "esperado"
    ini, fin, t_max = g["ini"], g["fin"] + 60, p["t_max"]
    activo = fin >= fin_datos - 300
    dur = fin - ini
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    miles = lambda v: f"{v:,.0f}".replace(",", ".")
    lim = lambda v: f"{v:g}".replace(".", ",")
    hh_ = lambda t: _iso(t)[11:16]
    nombre = _nombre_equipo(eq)
    # Operación: valor en el máximo (instantáneo) y promedio de la hora previa y del evento
    a_ref, b_ref = ini - 3600, ini - 60
    op = {}
    for clave, fn, tg in (("corriente", corr_f, cfg["corr"]), ("tonelaje", ton_f, cfg["ton"]), ("rpm", rpm_f, rpm_tag)):
        if not tg:
            op[clave] = None
            continue
        mn = TAMBOR_ON if clave == "corriente" else None
        op[clave] = dict(tag=tg, instantaneo=fn(t_max), prom_previo=_prom_escalon(fn, a_ref, b_ref, minimo=mn),
                         prom_evento=_prom_escalon(fn, ini, fin, minimo=mn))
        for k in ("instantaneo", "prom_previo", "prom_evento"):
            if op[clave][k] is not None:
                op[clave][k] = round(op[clave][k], 0 if clave == "tonelaje" else (2 if clave == "rpm" else 1))
    hallazgos, causas = [], []
    # Velocidad: cambio de RPM desde 15 min antes del evento
    if rpm_tag:
        r_ev = [v for _, v in _en(rpm, ini - VIB_TB_CRUCE_SEG, fin)]
        r_antes = rpm_f(ini - VIB_TB_CRUCE_SEG)
        if r_antes is not None and r_ev:
            r_otro = max(r_ev, key=lambda v: abs(v - r_antes))
            if abs(r_otro - r_antes) >= VIB_TB_RPM_VAR:
                t_c = next(t for t, v in _en(rpm, ini - VIB_TB_CRUCE_SEG, fin) if abs(v - r_antes) >= VIB_TB_RPM_VAR)
                if por_vel:
                    hallazgos.append(f"velocidad cambió de {fmt(r_antes, 2)} a {fmt(r_otro, 2)} RPM a las {hh_(t_c)}"
                                     " (ya considerada en la vibración esperada)")
                else:
                    hallazgos.append(f"velocidad cambió de {fmt(r_antes, 2)} a {fmt(r_otro, 2)} RPM a las {hh_(t_c)}")
                    causas.append("velocidad")
    # Tonelaje de la correa que alimenta el tambor
    to = op.get("tonelaje")
    if to and to["prom_previo"] is not None and to["prom_evento"] is not None:
        tp, te = to["prom_previo"], to["prom_evento"]
        if te < VIB_TB_TON_MIN:
            hallazgos.append(f"tambor con poca carga: tonelaje {cfg['correa']} {miles(max(te, 0))} t/h durante el evento"
                             f" (hora previa {miles(max(tp, 0))} t/h)")
            causas.append("sin carga")
        elif tp > VIB_TB_TON_MIN and (te / tp - 1) * 100 >= VIB_TB_TON_VAR:
            hallazgos.append(f"tonelaje {cfg['correa']} subió de {miles(tp)} a {miles(te)} t/h")
            causas.append("carga")
        elif tp > VIB_TB_TON_MIN and (1 - te / tp) * 100 >= VIB_TB_TON_VAR:
            hallazgos.append(f"tonelaje {cfg['correa']} bajó de {miles(tp)} a {miles(te)} t/h")
            causas.append("baja de carga")
    # Corriente del motor del tambor
    co = op.get("corriente")
    corr_sube = False
    if co and co["prom_previo"] and co["prom_evento"] is not None:
        var = (co["prom_evento"] / co["prom_previo"] - 1) * 100
        if var >= VIB_TB_CORR_VAR:
            corr_sube = True
            hallazgos.append(f"corriente del motor subió de {fmt(co['prom_previo'])} a {fmt(co['prom_evento'])} % (+{fmt(var, 0)} %)")
        elif var <= -VIB_TB_CORR_VAR:
            hallazgos.append(f"corriente del motor bajó de {fmt(co['prom_previo'])} a {fmt(co['prom_evento'])} %")
    parada = next((t for t, v in _en(corr, ini, fin + 600) if v <= TAMBOR_ON), None)
    if parada:
        hallazgos.append(f"el tambor se detuvo a las {hh_(parada)}")
    # Lectura no confirmada: solo suben sensores de lectura dudosa y los demás con curva siguen normales
    # para la velocidad (ej. VIT122E en 45 mm/s con VIT122C/H/I en lo esperado a 7 RPM)
    vecinos = []
    for tg, sr in series_tag.items():
        if tg in VIB_TB_DUDOSOS or tg in {x["tag"] for x in sens}:
            continue
        ult = [x for x in sr if x[0] <= t_max and x[1] is not None and x[2]]
        if ult and ult[-1][0] >= t_max - 600 and _esperada_fn(eq, tg):
            vecinos.append(dict(tag=tg, valor=ult[-1][1], esperado=ult[-1][2], indice=ult[-1][1] / ult[-1][2]))
    instrumento = (all(x["tag"] in VIB_TB_DUDOSOS for x in sens) and
                   (not vecinos or all(v["indice"] < VIB_TB_DUDOSO_OK for v in vecinos)))
    if instrumento:
        causas.append("lectura no confirmada")
    operacional = bool(causas)
    # Nivel: crítica si pasa HH, si sube en 2 o más sensores o si se sostiene, sin una causa operacional que lo explique
    motivos = []
    if p["max"] >= p["hh"]:
        motivos.append("HH")
    if len({x["tag"] for x in sens}) >= 2 and not operacional:
        motivos.append("varios sensores")
    if dur >= VIB_TB_SOSTENIDO_SEG and not operacional:
        motivos.append("sostenido")
    if corr_sube and not operacional:
        motivos.append("corriente")
    if instrumento:
        motivos = []
    nivel = "crit" if motivos else "warn"
    # Texto
    if p["base"] is None:
        base_txt = "sin nivel habitual previo"
    elif por_vel:
        base_txt = f"esperado {fmt(p['base'])} mm/s a {fmt(p['rpm'], 1)} RPM, índice {fmt(p['indice'], 1)}"
    elif p["ref_tipo"] == "habitual_rpm":
        base_txt = f"nivel habitual {fmt(p['base'])} mm/s a velocidad similar ({fmt(p['rpm'], 1)} RPM)"
    else:
        base_txt = f"nivel habitual {fmt(p['base'])} mm/s"
    dur_txt = f"{fmt(dur / 60, 0)} min" + (f" y sigue (ahora {fmt(p['actual'])} mm/s)" if activo and p["actual"] is not None else (" y sigue" if activo else ""))
    texto = (f"{nombre}: Vibración {p['tag'].split(':')[-1]} ({p['desc']}) {fmt(p['max'])} mm/s a las {hh_(t_max)} "
             f"(H {lim(p['h'])} / HH {lim(p['hh'])} mm/s, {base_txt}), sostenida {dur_txt} con el tambor operando.")
    otros = [x for x in sens[1:]]
    if otros:
        texto += " También subió " + ", ".join(f"{x['tag'].split(':')[-1]} ({x['desc']}) a {fmt(x['max'])} mm/s" for x in otros[:4]) + "."
    dud = [x["tag"] for x in sens if x["tag"] in VIB_TB_DUDOSOS]
    if dud:
        texto += " Lectura dudosa: " + "; ".join(f"{t.split(':')[-1]} {VIB_TB_DUDOSOS[t]}" for t in dud) + "."
    partes = []
    if co:
        partes.append(f"corriente {fmt(co['instantaneo'])} % (prom. hora previa {fmt(co['prom_previo']) if co['prom_previo'] is not None else '-'} %)"
                      if co["instantaneo"] is not None else "")
    if to and to["instantaneo"] is not None:
        partes.append(f"tonelaje {cfg['correa']} {miles(max(to['instantaneo'], 0))} t/h (prom. {miles(max(to['prom_previo'], 0)) if to['prom_previo'] is not None else '-'} t/h)")
    ro = op.get("rpm")
    if ro and ro["instantaneo"] is not None:
        partes.append(f"velocidad {fmt(ro['instantaneo'], 2)} RPM (prom. {fmt(ro['prom_previo'], 2) if ro['prom_previo'] is not None else '-'} RPM)")
    partes = [x for x in partes if x]
    if partes:
        texto += " Al momento del máximo: " + ", ".join(partes) + "."
    texto += _texto_cruce(hallazgos, " Sin cambios de corriente, tonelaje ni velocidad.")
    if instrumento:
        vec_txt = (", ".join(f"{v['tag'].split(':')[-1]} {fmt(v['valor'])} (esperado {fmt(v['esperado'])})" for v in vecinos[:4])
                   if vecinos else "")
        diag = ("Alza no confirmada por los demás sensores" + (f" ({vec_txt} mm/s, normales para la velocidad)" if vec_txt else "") +
                f": probable falla de instrumentación de {p['tag'].split(':')[-1]}; verificar con medición de ruta antes de intervenir.")
    elif "velocidad" in causas:
        diag = "Coincide con un cambio de velocidad del tambor: verificar si la vibración se normaliza a la nueva velocidad (posible resonancia)."
    elif "sin carga" in causas:
        diag = "Tambor girando con poca carga: posible impacto de costras o material suelto; confirmar al volver a cargar."
    elif "carga" in causas:
        diag = "Vibración asociada al alza de carga: revisar si baja al normalizar el tonelaje."
    elif corr_sube:
        diag = "Sube con la corriente sin más carga ni cambio de velocidad: mayor torque, revisar roce, alineamiento piñón-corona o rodillos."
    elif por_vel and "velocidad" not in causas and any("velocidad cambió" in x for x in hallazgos) and not motivos:
        diag = "Sobre lo esperado para la nueva velocidad: verificar si se normaliza al estabilizarse; si persiste, revisar el sensor y su zona."
    else:
        zona = "piñón" if "piñon" in p["desc"] else ("motor" if "motor" in p["desc"] else (
            "reductor" if "reductor" in p["desc"] or "eje de alta" in p["desc"] else ("rodillo" if "rodillo" in p["desc"] else "equipo")))
        diag = (f"Sin causa operacional (corriente, carga y velocidad estables): probable causa mecánica en {zona}; "
                f"revisar descanso/rodamiento y lubricación del sensor {p['tag'].split(':')[-1]}.")
    if len(grupos) >= 2:
        texto += f" {len(grupos)} eventos en las últimas {fmt((fin_datos - corr[0][0]) / 3600, 0)} h ({', '.join(hh_(x['ini']) for x in grupos[-6:])})."
    if peaks_solos:
        texto += " Peaks aislados sobre HH en la última hora (no sostenidos): " + ", ".join(
            f"{x['tag'].split(':')[-1]} {x['n']} veces, máx. {fmt(x['maximo'])} mm/s" for x in peaks_solos[:4]) + "."
    cr = [x for x in cronicos if x["tag"] not in {s["tag"] for s in sens}]
    if cr:
        texto += " Operan habitualmente sobre H (sin alza, no alarman): " + ", ".join(
            f"{x['tag'].split(':')[-1]} {fmt(x['nivel'])} mm/s" for x in cr[:6]) + ("…" if len(cr) > 6 else "") + "."
    texto += " " + diag
    # Gráfico: vibraciones del evento (crudo con el tambor operando), corriente, tonelaje y velocidad
    g_a, g_b = max(ini - VIB_TB_GRAF_SEG, corr[0][0]), min(max(fin + 1800, t_max + 3600), fin_datos)
    g_b = max(g_b, fin)
    series = []
    for x in sens[:3]:
        series.append(dict(tag=x["tag"], nombre=f"Vibración {x['tag'].split(':')[-1]} [mm/s]", eje="vib",
                           puntos=[[t, round(v, 2)] for t, v in _en(x["pts"], g_a, g_b)]))
    series.append(dict(tag=cfg["corr"], nombre="Corriente motor [%]", eje="otro", puntos=_escalon(corr, g_a, g_b)))
    if ton:
        series.append(dict(tag=cfg["ton"], nombre=f"Tonelaje {cfg['correa']} [t/h]", eje="propia", puntos=_escalon(ton, g_a, g_b)))
    if rpm:
        series.append(dict(tag=rpm_tag, nombre="Velocidad [RPM]", eje="propia", puntos=_escalon(rpm, g_a, g_b)))
    return dict(texto=texto, tipo="vib_tambor", titulo="Vibración del tambor", equipo=eq, nombre=nombre, tag=p["tag"],
                nivel=nivel, motivos=motivos, causas=causas, valor=round(p["max"], 1), unidad="mm/s", t=_iso(t_max), t_seg=t_max,
                inicio=_iso(ini), fin=_iso(fin), activo=activo,
                valor_actual=round(p["actual"], 1) if activo and p["actual"] is not None else None,
                t_actual=_iso(p["t_actual"]) if activo else None, duracion_s=round(dur), nivel_habitual=round(p["base"], 1) if p["base"] is not None else None,
                peak=round(p["peak"], 1), sensores=[dict(tag=x["tag"], desc=x["desc"], maximo=round(x["max"], 1), h=x["h"], hh=x["hh"],
                                                          habitual=round(x["base"], 1) if x["base"] is not None else None) for x in sens],
                operacion=op, hallazgos=hallazgos, cronicos=cronicos, peaks_aislados=peaks_solos, diagnostico=diag,
                n_eventos=len(grupos), eventos=[_iso(x["ini"]) for x in grupos],
                limite_h=p["h"], limite_hh=p["hh"], limite_nombre=f"H {lim(p['h'])} / HH {lim(p['hh'])} mm/s",
                referencia=p["ref_tipo"], esperado=round(p["base"], 1) if por_vel and p["base"] is not None else None,
                rpm_ref=round(p["rpm"], 2) if p["rpm"] is not None else None,
                indice=round(p["indice"], 2) if p["indice"] is not None else None,
                vecinos=[dict(tag=v["tag"], valor=round(v["valor"], 1), esperado=round(v["esperado"], 1)) for v in vecinos],
                excluidos=[dict(tag=t, motivo=m) for t, m in VIB_TB_EXCLUIDOS.items() if t in {x[0] for x in VIB_TAMBORES[eq]}],
                marca="máximo", g_desde=g_a, g_hasta=g_b, series=series)


def evaluar_resonancia_tambor(eq: str, por_tag: Dict[str, dict]) -> Optional[dict]:
    """Advertencia si el tambor opera sostenido (VIB_TB_RES_SEG) dentro de su banda de resonancia."""
    banda = RESONANCIA_RPM.get(eq)
    cfg = TAMBORES_SENALES[eq]
    corr = _pts_tag(por_tag, cfg["corr"])
    rpm_tag = next((t for t in cfg["rpm"] if _pts_tag(por_tag, t)), None)
    if not banda or not corr or not rpm_tag:
        return None
    rpm = _pts_tag(por_tag, rpm_tag)
    rpm_f, corr_f, operando = _valor_fn(rpm), _valor_fn(corr), _operacion_tambor(corr)[0]
    ton = _pts_tag(por_tag, cfg["ton"])
    ton_f = _valor_fn(ton)
    lo, hi = banda
    fin_datos = max(corr[-1][0], rpm[-1][0])
    tramos, cur = [], None
    for m in range(int(corr[0][0] // 60), int(fin_datos // 60) + 1):
        t = m * 60
        r = rpm_f(t)
        if r is not None and lo <= r <= hi and operando(t):
            if cur and t - cur["fin"] <= VIB_TB_RES_HUECO:
                cur["fin"] = t
            else:
                cur = dict(ini=t, fin=t)
                tramos.append(cur)
    tramos = [x for x in tramos if x["fin"] - x["ini"] + 60 >= VIB_TB_RES_SEG]
    if not tramos:
        return None
    x = tramos[-1]
    ini, fin = x["ini"], x["fin"] + 60
    activo = fin >= fin_datos - 300
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    hh_ = lambda t: _iso(t)[11:16]
    nombre = _nombre_equipo(eq)
    rs = [rpm_f(t) for t in range(ini, fin, 60)]
    rs = [v for v in rs if v is not None]
    r_med = _mediana(rs)
    curvas = VIB_ESPERADA_RPM.get(eq, {}).get("curvas", {})
    vibs = []
    for tag, desc, h, hh in VIB_TAMBORES[eq]:
        h, hh = limite(tag, "h", h), limite(tag, "hh", hh)
        if tag in VIB_TB_EXCLUIDOS or tag in VIB_TB_DUDOSOS or tag not in curvas:
            continue
        pts = _pts_tag(por_tag, tag)
        vs = [v for t, v in _en(pts, ini, fin) if operando(t)]
        if vs:
            vibs.append(dict(tag=tag, desc=desc, valor=_mediana(vs), normal=curvas[tag][-1], pts=pts, h=h, hh=hh))
    vibs.sort(key=lambda v: -v["valor"] / v["normal"])
    dur = fin - ini
    texto = (f"{nombre}: Tambor operando {fmt(dur / 60, 0)} min a {fmt(r_med, 1)} RPM (entre {fmt(min(rs), 1)} y {fmt(max(rs), 1)}) "
             f"desde las {hh_(ini)}{' y sigue' if activo else ' hasta las ' + hh_(fin)}, dentro de la banda de resonancia "
             f"{fmt(lo, 1)}-{fmt(hi, 1)} RPM.")
    if vibs:
        vmax_rpm = VIB_ESPERADA_RPM[eq]["rpm"][-1]
        texto += (" Vibración en ese periodo (mediana): " + ", ".join(
            f"{v['tag'].split(':')[-1]} {fmt(v['valor'])} mm/s (a {fmt(vmax_rpm, 1)} RPM {fmt(v['normal'])})" for v in vibs[:4]) + ".")
    c_m = _prom_escalon(corr_f, ini, fin, minimo=TAMBOR_ON)
    t_m = _prom_escalon(ton_f, ini, fin) if ton else None
    ctx = [f"corriente {fmt(c_m)} %" if c_m is not None else "",
           f"tonelaje {cfg['correa']} {f'{max(t_m, 0):,.0f}'.replace(',', '.')} t/h" if t_m is not None else ""]
    ctx = [c for c in ctx if c]
    if ctx:
        texto += " Promedio en el periodo: " + ", ".join(ctx) + "."
    diag = (f"Operar sostenido en esta banda multiplica la vibración del tambor (resonancia): subir sobre {fmt(hi + 0.1, 1)} RPM "
            "o, si se requiere bajar la velocidad, cruzar la banda rápido.")
    texto += " " + diag
    g_a, g_b = max(ini - VIB_TB_GRAF_SEG, corr[0][0]), min(fin + 1800, fin_datos)
    g_b = max(g_b, fin)
    series = [dict(tag=v["tag"], nombre=f"Vibración {v['tag'].split(':')[-1]} [mm/s]", eje="vib",
                   puntos=[[t, round(val, 2)] for t, val in _en(v["pts"], g_a, g_b)]) for v in vibs[:3]]
    series.append(dict(tag=cfg["corr"], nombre="Corriente motor [%]", eje="otro", puntos=_escalon(corr, g_a, g_b)))
    series.append(dict(tag=rpm_tag, nombre="Velocidad [RPM]", eje="propia", puntos=_escalon(rpm, g_a, g_b)))
    p = vibs[0] if vibs else None
    return dict(texto=texto, tipo="resonancia_tambor", titulo="Operación en zona de resonancia", equipo=eq, nombre=nombre,
                tag=p["tag"] if p else rpm_tag, nivel="warn", motivos=[], causas=["resonancia"], valor=round(r_med, 2), unidad="RPM",
                t=_iso(fin), t_seg=fin, inicio=_iso(ini), fin=_iso(fin), activo=activo, duracion_s=round(dur),
                valor_actual=round(rpm_f(fin_datos), 2) if activo and rpm_f(fin_datos) is not None else None,
                t_actual=_iso(fin_datos) if activo else None,
                sensores=[dict(tag=v["tag"], desc=v["desc"], maximo=round(v["valor"], 1), h=v["h"], hh=v["hh"], normal=v["normal"]) for v in vibs],
                operacion=dict(corriente=dict(tag=cfg["corr"], instantaneo=round(c_m, 1) if c_m is not None else None, prom_previo=None, prom_evento=None),
                               rpm=dict(tag=rpm_tag, instantaneo=round(r_med, 2), prom_previo=None, prom_evento=None)),
                diagnostico=diag, banda=[lo, hi], limite_nombre=f"Banda {fmt(lo, 1)}-{fmt(hi, 1)} RPM",
                marca="fin", g_desde=g_a, g_hasta=g_b, series=series)


# Peaks reiterados de vibración: lecturas aisladas sobre HH que se repiten (ej. VIT122H del 150-AD-003 el
# 13-12-2026: 37,9 / 17,0 / 26,5 / 34,5 mm/s en 40 min con la mediana en 7,7). La alarma por alza no las ve
# porque usa la mediana móvil; aquí se cuentan con el tambor operando (sin partida) y velocidad estable.
VIB_PK_N = 3               # lecturas sobre HH en VIB_PK_VENTANA para advertir
VIB_PK_CRIT = 6            # crítica desde estas
VIB_PK_VENTANA = 3600      # s
VIB_PK_REARME = 120        # s: lecturas sobre HH separadas por menos de esto son el mismo peak
VIB_PK_UNIR_SEG = 1800     # s: ventanas en alarma separadas por menos de esto son un mismo episodio
VIB_PK_FONDO_SEG = 150     # s: ventana (±) del nivel de fondo alrededor de cada lectura


def evaluar_peaks_vib_tambor(eq: str, por_tag: Dict[str, dict], con_aviso: Optional[set] = None) -> Optional[dict]:
    cfg = TAMBORES_SENALES[eq]
    corr = _pts_tag(por_tag, cfg["corr"])
    if not corr:
        return None
    operando, _ = _operacion_tambor(corr)
    corr_f = _valor_fn(corr)
    rpm_tag = next((t for t in cfg["rpm"] if _pts_tag(por_tag, t)), None)
    rpm = _pts_tag(por_tag, rpm_tag) if rpm_tag else []
    rpm_f = _valor_fn(rpm)
    ton = _pts_tag(por_tag, cfg["ton"])
    ton_f = _valor_fn(ton)
    banda = RESONANCIA_RPM.get(eq)
    mejor = None
    for tag, desc, h, hh in VIB_TAMBORES[eq]:
        h, hh = limite(tag, "h", h), limite(tag, "hh", hh)
        if tag in VIB_TB_EXCLUIDOS or tag in VIB_TB_DUDOSOS or (con_aviso and tag.upper() in con_aviso):
            continue
        pts = _pts_tag(por_tag, tag)
        if len(pts) < 10:
            continue
        # nivel de fondo: mediana de las lecturas de ±VIB_PK_FONDO_SEG; un peak es aislado si el fondo sigue bajo H
        # (si el fondo también está alto es un alza sostenida, que ve la alarma de vibración del tambor)
        vals = [v for _, v in pts]
        tts = [t for t, _ in pts]
        peaks, ult = [], None
        for t, v in pts:
            if v < hh or not operando(t):
                continue
            lo_i, hi_i = bisect_left(tts, t - VIB_PK_FONDO_SEG), bisect_right(tts, t + VIB_PK_FONDO_SEG)
            fondo = _mediana(vals[lo_i:hi_i])
            if fondo is None or fondo >= 0.7 * hh:
                continue
            r = rpm_f(t) if rpm else None
            if banda and r is not None and banda[0] <= r <= banda[1]:
                continue   # en la banda de resonancia la vibración alta es esperable (tiene su propia alarma)
            if ult is not None and t - ult[0] < VIB_PK_REARME:
                if v > ult[1]:
                    peaks[-1] = ult = (ult[0], v, t)
                continue
            ult = (t, v, t)
            peaks.append(ult)
        if len(peaks) < VIB_PK_N:
            continue
        tp = [x[0] for x in peaks]
        episodio = None
        for i, t in enumerate(tp):
            n = i + 1 - bisect_left(tp, t - VIB_PK_VENTANA)
            if n < VIB_PK_N:
                continue
            if episodio and t - episodio[1] <= VIB_PK_UNIR_SEG:
                episodio[1], episodio[2] = t, max(episodio[2], n)
            else:
                episodio = [t, t, n]
        if episodio and (mejor is None or (episodio[1], episodio[2]) > (mejor["fin"], mejor["n"])):
            mejor = dict(tag=tag, desc=desc, h=h, hh=hh, pts=pts, peaks=peaks, ini=episodio[0], fin=episodio[1], n=episodio[2])
    if not mejor:
        return None
    m = mejor
    fmt = lambda v, d=1: f"{v:.{d}f}".replace(".", ",")
    hh_ = lambda t: _iso(t)[11:16]
    nombre = _nombre_equipo(eq)
    desde = m["ini"] - VIB_PK_VENTANA
    en_ep = [x for x in m["peaks"] if desde <= x[0] <= m["fin"]]
    t_max, v_max = max(((x[2], x[1]) for x in en_ep), key=lambda p: p[1])
    ultimos = [x for x in en_ep if x[0] >= m["fin"] - VIB_PK_VENTANA]
    med = _mediana([v for t, v in _en(m["pts"], m["fin"] - VIB_PK_VENTANA, m["fin"]) if operando(t)])
    fin_datos = max(m["pts"][-1][0], corr[-1][0])
    activo = m["fin"] >= fin_datos - VIB_PK_VENTANA
    esp_fn = _esperada_fn(eq, m["tag"])
    r_fin = rpm_f(m["fin"]) if rpm else None
    esperado = esp_fn(r_fin) if esp_fn and r_fin is not None else None
    crit = m["n"] >= VIB_PK_CRIT
    sensor = m["tag"].split(":")[-1]
    texto = (f"{nombre}: Peaks reiterados de vibración {sensor} ({m['desc']}): {m['n']} lecturas sobre HH {fmt(m['hh'], 0)} mm/s "
             f"en 60 min (se avisa desde {VIB_PK_N}), máximo {fmt(v_max)} mm/s a las {hh_(t_max)}. "
             f"Peaks: " + ", ".join(f"{hh_(x[2])} {fmt(x[1])}" for x in ultimos[-8:]) + " mm/s.")
    if med is not None:
        texto += (f" Entre peaks el sensor anda en {fmt(med)} mm/s (mediana)"
                  + (f", esperado {fmt(esperado)} mm/s a {fmt(r_fin, 1)} RPM" if esperado is not None else "") + ".")
    c_m = _prom_escalon(corr_f, m["fin"] - VIB_PK_VENTANA, m["fin"], minimo=TAMBOR_ON)
    t_m = _prom_escalon(ton_f, m["fin"] - VIB_PK_VENTANA, m["fin"]) if ton else None
    ctx = [f"corriente {fmt(c_m)} %" if c_m is not None else "",
           f"tonelaje {cfg['correa']} {f'{max(t_m, 0):,.0f}'.replace(',', '.')} t/h" if t_m is not None else "",
           f"velocidad {fmt(r_fin, 2)} RPM" if r_fin is not None else ""]
    ctx = [c for c in ctx if c]
    if ctx:
        texto += " En la última hora: " + ", ".join(ctx) + "."
    zona = "piñón" if "piñon" in m["desc"] else ("motor" if "motor" in m["desc"] else (
        "reductor" if "reductor" in m["desc"] or "eje de alta" in m["desc"] else ("rodillo" if "rodillo" in m["desc"] else "equipo")))
    diag = (f"Impactos repetidos con el nivel base normal: revisar {zona} (holgura, rodamiento, dientes piñón-corona, material "
            f"pegado) o conexión del sensor {sensor}; confirmar con medición de ruta.")
    texto += " " + diag
    g_b = min(m["fin"] + 1800, fin_datos)
    g_a = max(desde - 1800, g_b - 6 * 3600)
    series = [dict(tag=m["tag"], nombre=f"Vibración {sensor} [mm/s]", eje="vib", puntos=[[t, round(v, 2)] for t, v in _en(m["pts"], g_a, g_b)]),
              dict(tag=cfg["corr"], nombre="Corriente motor [%]", eje="otro", puntos=_escalon(corr, g_a, g_b))]
    if rpm_tag:
        series.append(dict(tag=rpm_tag, nombre="Velocidad [RPM]", eje="propia", puntos=_escalon(rpm, g_a, g_b)))
    op = dict(corriente=dict(tag=cfg["corr"], instantaneo=round(c_m, 1) if c_m is not None else None, prom_previo=None, prom_evento=None))
    if rpm_tag:
        op["rpm"] = dict(tag=rpm_tag, instantaneo=round(r_fin, 2) if r_fin is not None else None, prom_previo=None, prom_evento=None)
    if t_m is not None:
        op["tonelaje"] = dict(tag=cfg["ton"], instantaneo=round(t_m, 0), prom_previo=None, prom_evento=None)
    return dict(texto=texto, tipo="peaks_vib_tambor", titulo="Peaks reiterados de vibración", equipo=eq, nombre=nombre,
                tag=m["tag"], nivel="crit" if crit else "warn", motivos=["peaks"] if crit else [], causas=[],
                valor=round(v_max, 1), unidad="mm/s", t=_iso(m["fin"]), t_seg=m["fin"], inicio=_iso(desde), fin=_iso(m["fin"]),
                activo=activo, duracion_s=round(m["fin"] - desde), n_peaks=m["n"], umbral=VIB_PK_N,
                peaks=[dict(t=_iso(x[2]), valor=round(x[1], 1)) for x in en_ep],
                nivel_habitual=round(med, 1) if med is not None else None, esperado=round(esperado, 1) if esperado is not None else None,
                rpm_ref=round(r_fin, 2) if r_fin is not None else None,
                indice=round(med / esperado, 2) if med is not None and esperado else None,
                sensores=[dict(tag=m["tag"], desc=m["desc"], maximo=round(v_max, 1), h=m["h"], hh=m["hh"])], operacion=op,
                diagnostico=diag, limite_h=m["hh"], limite_hh=m["hh"], limite_nombre=f"HH {fmt(m['hh'], 0)} mm/s × {VIB_PK_N}/h",
                marca="último peak", g_desde=g_a, g_hasta=g_b, series=series)


def evaluar_todo(filas_crudos: List[dict], historial_setting: Optional[Dict[str, List[dict]]] = None,
                 con_aviso: Optional[set] = None) -> List[dict]:
    """con_aviso: tags con aviso SAP abierto (sensores con falla conocida), que no se evalúan como alarma."""
    con_aviso = {t.upper() for t in (con_aviso or ())}
    por_tag = {(f.get("tag") or "").upper(): f for f in filas_crudos}
    out = []
    for eq, cfg in CHANCADORES_FILTRO.items():
        try:
            a = evaluar_filtro(eq, cfg, por_tag)
        except (ValueError, ZeroDivisionError, OverflowError) as e:
            print(f"WARN alarma filtro {eq}: {type(e).__name__}: {e}")
            a = None
        if a:
            out.append(a)
    anillo = []
    for eq, pref in CHANCADORES_ANILLO.items():
        try:
            anillo.extend(evaluar_anillo(eq, pref, CHANCADORES_FILTRO[eq]["motor"], por_tag))
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma anillo {eq}: {type(e).__name__}: {e}")
    for eq in CHANCADORES_ANILLO:
        motor_tag = CHANCADORES_FILTRO[eq]["motor"]
        try:
            p = evaluar_peaks100(eq, motor_tag, por_tag, historial_setting)
            if p:
                out.append(p)
            out.extend(evaluar_uph(eq, motor_tag, por_tag))
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma corriente/UPH {eq}: {type(e).__name__}: {e}")
    for eq, tag in CARROS.items():
        try:
            out.extend(evaluar_carro(eq, tag, por_tag))
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma carro {eq}: {type(e).__name__}: {e}")
    for eq, cfg in CORREAS_DIF.items():
        try:
            d = evaluar_diferencial(eq, cfg, por_tag)
            if d:
                out.append(d)
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma diferencial {eq}: {type(e).__name__}: {e}")
    for eq, cfg in CORREAS_CORRIENTE.items():
        try:
            out.extend(evaluar_corriente_correa(eq, cfg, por_tag))
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma corriente correa {eq}: {type(e).__name__}: {e}")
    niveles = []
    for eq, cfg in HARNEROS.items():
        try:
            nv = evaluar_nivel_harnero(eq, cfg, por_tag)
            if nv:
                niveles.append(nv)
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma nivel harnero {eq}: {type(e).__name__}: {e}")
    # Alza de nivel en otro harnero a la vez (±10 min): se menciona (misma alimentación o línea)
    for a in niveles:
        otros = [b for b in niveles if b is not a and abs(b["t_seg"] - a["t_seg"]) <= OTRO_CR_SEG]
        if otros:
            a["simultaneos"] = [dict(equipo=b["nombre"], t=b["t"]) for b in otros]
            diag = " " + a["contexto"].get("diagnostico", "")
            a["texto"] = a["texto"][: len(a["texto"]) - len(diag)] + " Alza de nivel también en " + ", ".join(
                f"{b['nombre']} ({b['t'][11:16]})" for b in otros) + "." + diag
    out.extend(niveles)
    for lit, cfg in NIVEL_EQUIPOS.items():
        try:
            out.extend(evaluar_nivel_recipiente(lit, cfg, por_tag))
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma nivel recipiente {lit}: {type(e).__name__}: {e}")
    for eq in TAMBORES_SENALES:
        try:
            vt = evaluar_vib_tambor(eq, por_tag, con_aviso)
            if vt:
                out.append(vt)
            pk = evaluar_peaks_vib_tambor(eq, por_tag, con_aviso)
            if pk:
                out.append(pk)
            rs = evaluar_resonancia_tambor(eq, por_tag)
            if rs:
                out.append(rs)
        except (ValueError, ZeroDivisionError, TypeError) as e:
            print(f"WARN alarma vibración tambor {eq}: {type(e).__name__}: {e}")
    # Saltos de anillo en otro chancador en los minutos previos (ej. CR004 y luego CR011)
    for a in anillo:
        previos = sorted((b for b in anillo if b["equipo"] != a["equipo"] and 0 <= a["t_seg"] - b["t_seg"] <= OTRO_CR_SEG),
                         key=lambda b: b["t_seg"])
        if previos:
            a["previos"] = [dict(equipo=b["equipo"][1:], t=b["t"]) for b in previos]
            lista = ", ".join(f"{b['equipo'][1:]} ({b['t'][11:16]})" for b in previos)
            a["texto"] = a["texto"].replace(": Anillo de rebote presenta", f": Posterior a salto de anillo en {lista}, anillo de rebote presenta", 1)
    return out + anillo
