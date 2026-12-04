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
"""
from datetime import datetime, timedelta, timezone
from math import exp, log
from typing import Dict, List, Optional

# Señales de cada chancador: PDIT del filtro, corriente del motor (%), bombas de lubricación (A) y
# temperatura del aceite del tanque (°C)
CHANCADORES_FILTRO = {
    "S140CR002": dict(pdit="S140CR002:PDIT013", motor="S140CR002:AI", bombas=["S140CR002021:II", "S140CR002022:II"], tanque="S140CR002:TIT015"),
    "S140CR003": dict(pdit="S140CR003:PDIT063", motor="S140CR003:AI", bombas=["S140CR003021:II", "S140CR003022:II"], tanque="S140CR003:TIT065"),
    "S140CR004": dict(pdit="S140:PDIT113", motor="S140:CR004_AI", bombas=["S140CR004021:II", "S140CR004022:II"], tanque="S140:TIT115"),
    "S145CR006": dict(pdit="S145CR006:PDIT163", motor="S145CR006:AI", bombas=["S145CR006021:II", "S145CR006022:II"], tanque="S145CR006:TIT165"),
    "S145CR007": dict(pdit="S145CR007:PDIT213", motor="S145CR007:AI", bombas=["S145CR007021:II", "S145CR007022:II"], tanque="S145CR007:TIT215"),
    "S145CR008": dict(pdit="S145CR008:PDIT263", motor="S145CR008:AI", bombas=["S145CR008021:II", "S145CR008022:II"], tanque="S145CR008:TIT265"),
    "S145CR009": dict(pdit="S145CR009:PDIT313", motor="S145CR009:AI", bombas=["S145CR009021:II", "S145CR009022:II"], tanque="S145CR009:TIT315"),
    "S145CR010": dict(pdit="S145:PDIT363", motor="S145:CR010_AI", bombas=["S145CR010021:II", "S145CR010022:II"], tanque="S145CR010:TIT365"),
    "S145CR011": dict(pdit="S145:PDIT413", motor="S145:CR011_AI", bombas=["S145CR011021:II", "S145CR011022:II"], tanque="S145CR011:TIT415"),
}
FILTRO_H, FILTRO_HH = 450.0, 500.0     # kPa: alarma y alarma alta-alta del PDIT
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
    if tasa < TASA_MIN or r2 < R2_MIN:
        return None
    eta_h, eta_hh = eta(FILTRO_H), eta(FILTRO_HH)
    if eta_h is None or eta_h > ETA_WARN_H:
        return None
    if eta_h > ETA_CRIT_H and p_fin < PDIT_MIN_WARN:
        return None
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
    texto = (f"{n_cr}: Sensor {sensor} de presión diferencial de filtro presenta tendencia en alza "
             f"({fmt(tasa)} kPa/h), actualmente en {fmt(p_fin)} [kPa] con el chancador en operación ({fmt(m_fin)} %). "
             f"Corriente de {txt_bombas}"
             + (f"; aceite del tanque en {fmt(tanque)} [°C]" if tanque is not None else "") + ". "
             f"Alcanzaría H ({FILTRO_H:.0f} kPa) en {dur(eta_h)}{a_las(eta_h)}"
             + (f" y HH ({FILTRO_HH:.0f} kPa) en {dur(eta_hh)}{a_las(eta_hh)}" if eta_hh is not None else "")
             + ". Programar detención para cambio de filtros.")
    if notas:
        texto += " Ojo: " + "; ".join(notas) + "."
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
                eta_h=round(eta_h, 2), eta_hh=round(eta_hh, 2) if eta_hh is not None else None,
                hora_h=hora(eta_h), hora_hh=hora(eta_hh), limite_h=FILTRO_H, limite_hh=FILTRO_HH,
                motor=round(m_fin, 1), bombas=bombas, tanque=round(tanque, 1) if tanque is not None else None, notas=notas)


def evaluar_todo(filas_crudos: List[dict]) -> List[dict]:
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
    return out
