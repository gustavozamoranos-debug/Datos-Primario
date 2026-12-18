"""Reglas de alarma creadas desde la página (modo edición) y edición de las alarmas inteligentes del código.

Una regla es un criterio (una o más condiciones sobre variables) que se aplica igual a varios equipos. La
página guarda, para cada equipo, qué señales corresponden a cada condición; aquí solo se evalúa sobre los
crudos en memoria (últimas ~12 h), en celdas de 5 s, o de 1 min si se piden minutos completos desde 5.

Regla: {nombre, nivel: warn|crit, logica: todas|alguna, segundos, solo_operando, partida_seg, activa,
        condiciones: [{variable, unidad, op: >|<|sube|baja, valor, cuantos, fija}],
        equipos: [{id, nombre, motor, tags: [[tag, ...] por condición]}]}
  op «sube»/«baja»: cambio frente a la mediana de la hora previa de la misma señal.
  reemplaza: la alarma H (condiciones «>») o L («<») de esas señales deja de avisar; HH y LL siguen.
  fija: señal elegida por su tag (la misma para todos los equipos).
"""
import math
import re
from statistics import median
from typing import Dict, List, Optional

import alarmas_inteligentes as ai

REGLAS_MAX = 30
VENTANA_SEG = 12 * 3600      # s: tramo que se revisa
VIGENCIA_SEG = 7200          # s que vale una lectura (PI guarda solo al cambiar: una señal pareja pasa rato sin lecturas)
PASO_FINO, PASO_MIN = 5, 60  # s: largo de las celdas
FINO_HASTA = 300             # s: hasta esta duración (o si no son minutos completos) se usan celdas de 5 s
UNIR_CELDAS = 2              # cortes de hasta 2 celdas no separan dos episodios
ACTIVA_SEG = 180             # s: la condición se cumplía hasta hace esto = sigue activa
MOTOR_ON = 5.0               # % de corriente: bajo esto el equipo está detenido (igual que la página)
OPS = {">": "sobre", "<": "bajo", "sube": "sube más de", "baja": "baja más de"}


def _num(v, nombre, lo=-1e7, hi=1e7):
    try:
        x = float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        raise ValueError(f"{nombre}: escribe un número")
    if not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f"{nombre}: debe estar entre {lo:g} y {hi:g}")
    return x


def _txt(v, n):
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def mmss(seg) -> str:
    return f"{int(seg) // 60:02d}:{int(seg) % 60:02d}"


def _seg(d, campo, campo_min, nombre, lo, hi) -> int:
    """Segundos; acepta también el campo anterior, en minutos."""
    v = d.get(campo)
    if v is None and d.get(campo_min) is not None:
        v = _num(d[campo_min], nombre) * 60
    v = int(_num(lo if v is None else v, nombre))
    if not lo <= v <= hi:
        raise ValueError(f"{nombre}: debe estar entre {mmss(lo)} y {mmss(hi)} (mm:ss)")
    return v


NIVEL_DE = {">": "H", "<": "L"}   # límite que reemplaza una condición, si la regla lo pide


def validar_regla(d: dict) -> dict:
    """Deja la regla limpia y completa; ValueError con un mensaje para el usuario si algo falta."""
    if not isinstance(d, dict):
        raise ValueError("Regla no válida")
    nombre = _txt(d.get("nombre"), 80)
    if not nombre:
        raise ValueError("Escribe un nombre para la alarma")
    conds = d.get("condiciones")
    if not isinstance(conds, list) or not 1 <= len(conds) <= 6:
        raise ValueError("Define entre 1 y 6 condiciones")
    out_c = []
    for i, c in enumerate(conds, 1):
        if not isinstance(c, dict) or c.get("op") not in OPS or not _txt(c.get("variable"), 100):
            raise ValueError(f"Condición {i}: elige variable y criterio")
        valor = _num(c.get("valor"), f"Condición {i}")
        if c["op"] in ("sube", "baja") and valor <= 0:
            raise ValueError(f"Condición {i}: el cambio debe ser mayor que 0")
        out_c.append(dict(variable=_txt(c["variable"], 100), unidad=_txt(c.get("unidad"), 12), op=c["op"], valor=valor,
                          cuantos=int(_num(c.get("cuantos") or 1, f"Condición {i}, sensores", 1, 40)), fija=bool(c.get("fija"))))
    eqs = d.get("equipos")
    if not isinstance(eqs, list) or not 1 <= len(eqs) <= 60:
        raise ValueError("Elige al menos un equipo")
    out_e = []
    for e in eqs:
        tags = e.get("tags") if isinstance(e, dict) else None
        if not isinstance(tags, list) or len(tags) != len(out_c) or not _txt(e.get("id"), 40):
            raise ValueError("Equipo sin señales para las condiciones")
        tags = [[_txt(t, 100).upper() for t in (ts if isinstance(ts, list) else [])[:40] if _txt(t, 100)] for ts in tags]
        out_e.append(dict(id=_txt(e["id"], 40), nombre=_txt(e.get("nombre"), 80) or _txt(e["id"], 40),
                          motor=_txt(e.get("motor"), 100).upper() or None, tags=tags))
    logica = "alguna" if d.get("logica") == "alguna" else "todas"
    if not any((all if logica == "todas" else any)(e["tags"]) for e in out_e):
        raise ValueError("Ninguno de los equipos elegidos tiene esas variables")
    return dict(nombre=nombre, nivel="crit" if d.get("nivel") == "crit" else "warn", logica=logica,
                segundos=_seg(d, "segundos", "minutos", "Tiempo mínimo", 5, 14400),
                solo_operando=bool(d.get("solo_operando", True)),
                partida_seg=_seg(d, "partida_seg", "partida_min", "Tiempo tras la partida", 0, 7200),
                reemplaza=bool(d.get("reemplaza")) and any(c["op"] in NIVEL_DE for c in out_c),
                activa=bool(d.get("activa", True)), condiciones=out_c, equipos=out_e)


def _norm(tag: str) -> str:
    """Los nombres varían en ceros y separadores (S145SN005:LIT206 / S145_SN005:LIT206)."""
    return re.sub(r"\d+", lambda m: str(int(m.group())), re.sub(r"[^A-Z0-9]", "", (tag or "").upper()))


class Datos:
    """Señales en celdas de tiempo, con cache: varias reglas comparten señales."""

    def __init__(self, filas: List[dict]):
        self.por_tag = {(f.get("tag") or "").upper(): f for f in filas}
        self.por_norm = {_norm(t): t for t in self.por_tag}
        self.pts: Dict[str, list] = {}
        self.cache: Dict[tuple, Optional[dict]] = {}
        self.refs: Dict[tuple, dict] = {}

    def puntos(self, tag: str) -> list:
        """[(t, valor)] en orden; valor None = la señal quedó sin dato válido."""
        T = (tag or "").upper()
        T = T if T in self.por_tag else self.por_norm.get(_norm(T))
        if not T:
            return []
        if T not in self.pts:
            val = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None
            self.pts[T] = sorted(((p[0], val(p[1])) for p in (self.por_tag[T].get("puntos") or [])), key=lambda p: p[0])
        return self.pts[T]

    def celdas(self, tag: str, paso: int) -> Optional[dict]:
        """{k0, v: [promedio de la celda o None], fin: última celda con dato}. Entre lecturas vale la última."""
        k = (tag, paso)
        if k not in self.cache:
            pts = self.puntos(tag)
            if not any(v is not None for _, v in pts):
                self.cache[k] = None
                return None
            k0, fin = int(pts[0][0] // paso), int(pts[-1][0] // paso)
            vig = VIGENCIA_SEG // paso
            v, i, n, ult, ult_k = [], 0, len(pts), None, k0
            for c in range(k0, fin + 1):
                suma = cuenta = 0
                hasta = (c + 1) * paso
                while i < n and pts[i][0] < hasta:
                    ult, ult_k = pts[i][1], c
                    if ult is not None:
                        suma += ult
                        cuenta += 1
                    i += 1
                v.append(suma / cuenta if cuenta else ult if c - ult_k <= vig else None)
            # después de la última lectura sigue valiendo, hasta la vigencia
            v.extend([ult] * vig)
            self.cache[k] = dict(k0=k0, v=v, fin=fin)
        return self.cache[k]

    def tramo(self, tag: str, paso: int, a: int, b: int) -> list:
        """Valores de las celdas a..b (None fuera de los datos)."""
        s = self.celdas(tag, paso)
        if not s:
            return [None] * (b - a + 1)
        v, i, j = s["v"], a - s["k0"], b - s["k0"] + 1
        return [None] * min(max(-i, 0), b - a + 1) + v[max(i, 0):max(j, 0)] + [None] * min(max(j - len(v), 0), b - a + 1)

    def referencia(self, tag: str, motor: Optional[str], m: int) -> Optional[float]:
        """Mediana de la hora previa al minuto m (con el motor andando, si se indica), con 20 min de datos o más."""
        k = (tag, motor, m)
        if k not in self.refs:
            vs = self.tramo(tag, 60, m - 60, m - 1)
            mo = self.tramo(motor, 60, m - 60, m - 1) if motor else None
            vs = [v for i, v in enumerate(vs) if v is not None and (mo is None or (mo[i] or 0) > MOTOR_ON)]
            self.refs[k] = median(vs) if len(vs) >= 20 else None
        return self.refs[k]


def _fmt(v):
    return f"{v:.2f}".replace(".", ",") if abs(v) < 1 and v else f"{v:.1f}".replace(".", ",")


def _crit_txt(c):
    u = f" {c['unidad']}" if c["unidad"] else ""
    return f"{OPS[c['op']]} {_fmt(c['valor'])}{u}"


def _cumple(c: dict, tag: str, motor: Optional[str], datos: Datos, paso: int, a: int, b: int) -> list:
    """Por celda a..b: el valor si cumple la condición, si no None."""
    v, lim = datos.tramo(tag, paso, a, b), c["valor"]
    if c["op"] == ">":
        return [x if x is not None and x > lim else None for x in v]
    if c["op"] == "<":
        return [x if x is not None and x < lim else None for x in v]
    out, sube = [], c["op"] == "sube"
    for i, x in enumerate(v):
        ref = datos.referencia(tag, motor, (a + i) * paso // 60) if x is not None else None
        out.append(x if ref is not None and (x - ref > lim if sube else ref - x > lim) else None)
    return out


def episodios(regla: dict, eq: dict, datos: Datos) -> Optional[dict]:
    """Episodios de una regla en un equipo: {eps: [[celda inicio, celda fin]], fin, paso, motor}; None sin datos."""
    seg = regla["segundos"]
    paso = PASO_MIN if seg >= FINO_HASTA and seg % 60 == 0 else PASO_FINO
    grupos = [[t for t in ts if datos.celdas(t, paso)] for ts in eq["tags"]]
    if (regla["logica"] == "todas" and not all(grupos)) or not any(grupos):
        return None
    motor = eq.get("motor") if regla["solo_operando"] else None
    if motor and not datos.celdas(motor, paso):
        return None          # sin la corriente no se sabe si está operando
    fin = max(datos.celdas(t, paso)["fin"] for g in grupos for t in g)
    a = fin - VENTANA_SEG // paso
    ok = None
    for c, g in zip(regla["condiciones"], grupos):
        cs = [_cumple(c, t, motor, datos, paso, a, fin) for t in g]
        if not cs:
            este = [False] * (fin - a + 1)
        elif len(cs) == 1:
            este = [x is not None for x in cs[0]] if c["cuantos"] <= 1 else [False] * (fin - a + 1)
        else:
            este = [sum(x is not None for x in xs) >= c["cuantos"] for xs in zip(*cs)]
        ok = este if ok is None else [x and y for x, y in zip(ok, este)] if regla["logica"] == "todas" else [x or y for x, y in zip(ok, este)]
    if motor:
        previas = -(-regla["partida_seg"] // paso)
        seguidas = 0
        for i, x in enumerate(datos.tramo(motor, paso, a - previas, fin)):
            seguidas = seguidas + 1 if x is not None and x > MOTOR_ON else 0
            if i >= previas and seguidas <= previas:
                ok[i - previas] = False
    eps = []
    for i, x in enumerate(ok):
        if x:
            if eps and a + i - eps[-1][1] <= UNIR_CELDAS + 1:
                eps[-1][1] = a + i
            else:
                eps.append([a + i, a + i])
    return dict(eps=[e for e in eps if (e[1] - e[0] + 1) * paso >= seg], fin=fin, paso=paso, motor=motor)


def _hora(t: float, fina: bool) -> str:
    return ai._iso(t)[11:19 if fina else 16]


def evaluar_regla(rid, regla: dict, eq: dict, datos: Datos, ep: Optional[dict] = None) -> Optional[dict]:
    """Alarma del último episodio de la regla en el equipo, con la forma de las demás alarmas inteligentes."""
    ep = ep or episodios(regla, eq, datos)
    if not ep or not ep["eps"]:
        return None
    eps, paso, motor = ep["eps"], ep["paso"], ep["motor"]
    a, b = eps[-1]
    t_a, t_b, dur = a * paso, (b + 1) * paso, (b - a + 1) * paso
    activo = (ep["fin"] - b) * paso <= ACTIVA_SEG
    peor = []      # por condición: (valor, tag, celda)
    for c, ts in zip(regla["condiciones"], eq["tags"]):
        vs = [(v, t, a + i) for t in ts if datos.celdas(t, paso) for i, v in enumerate(_cumple(c, t, motor, datos, paso, a, b)) if v is not None]
        peor.append((max if c["op"] in (">", "sube") else min)(vs) if vs else None)
    k = next(i for i, p in enumerate(peor) if p)
    c0, (v0, t0, k_peor) = regla["condiciones"][k], peor[k]
    partes = []
    for c, p in zip(regla["condiciones"], peor):
        if p:
            u = f" [{c['unidad']}]" if c["unidad"] else ""
            partes.append(f"{c['variable']} {_fmt(p[0])}{u} (criterio: {_crit_txt(c)})")
    fina = paso < 60
    dur_txt = " ".join(x for x in (f"{dur // 60} min" if dur >= 60 else "", f"{dur % 60} s" if dur % 60 else "") if x)
    texto = (f"{eq['nombre']}: {regla['nombre']}. " + "; ".join(partes) + f". Desde las {_hora(t_a, fina)}, {dur_txt}"
             + (", sigue activa" if activo else f", hasta las {_hora(t_b, fina)}") + "."
             + (f" {len(eps)} veces en las últimas 12 h." if len(eps) > 1 else ""))
    # El gráfico: una hora antes; con criterios de segundos, 10 min antes y puntos cada 5 s
    antes, despues = (600, 300) if fina and dur < 900 else (3600, 1800)
    g_paso = paso if antes == 600 else 60
    g_a, g_b = (t_a - antes) // g_paso * g_paso, min(t_b + despues, (ep["fin"] + 1) * paso)
    limite = c0["valor"]
    if c0["op"] in ("sube", "baja"):
        ref = datos.referencia(t0, motor, k_peor * paso // 60)
        limite = (ref or 0) + (limite if c0["op"] == "sube" else -limite)
    ga, gb = int(g_a // g_paso), int((g_b - 1) // g_paso)
    puntos = lambda t, d: [[(ga + i) * g_paso + g_paso / 2, round(v, d)] for i, v in enumerate(datos.tramo(t, g_paso, ga, gb)) if v is not None]
    series = []
    for c, p in zip(regla["condiciones"], peor):
        if p and all(s["tag"] != p[1] for s in series):
            series.append(dict(tag=p[1], nombre=f"{c['variable']} · {p[1].split(':')[-1]}" + (f" [{c['unidad']}]" if c["unidad"] else ""),
                               eje="vib" if not series else "propia", puntos=puntos(p[1], 2)))
    if eq.get("motor") and datos.celdas(eq["motor"], g_paso) and all(s["tag"] != eq["motor"] for s in series):
        series.append(dict(tag=eq["motor"], nombre="Corriente motor [%]", eje="propia", puntos=puntos(eq["motor"], 1)))
    return dict(tipo=f"regla_{rid}", regla=rid, titulo=regla["nombre"], texto=texto, contexto={}, equipo=eq["id"], nombre=eq["nombre"],
                equipo_tag=t0, tag=t0, nivel=regla["nivel"], valor=round(v0, 2), unidad=c0["unidad"], variable=c0["variable"],
                t=ai._iso(t_a), t_seg=t_a, inicio=ai._iso(t_a), fin=ai._iso(t_b), activo=activo, duracion_seg=dur, duracion_txt=dur_txt,
                n_eventos=len(eps), limite_h=round(limite, 2), limite_nombre=_crit_txt(c0),
                criterios=[f"{c['variable']} {_crit_txt(c)}" for c in regla["condiciones"]], logica=regla["logica"],
                segundos=regla["segundos"], marca="inicio", g_desde=g_a, g_hasta=g_b, series=series)


def _reemplazos(regla: dict, eq: dict, datos: Datos, ep: Optional[dict]) -> Dict[str, dict]:
    """{tag: {H|L: nombre de la regla}} que la regla reemplaza en un equipo. Solo si hoy se puede evaluar: sin
    datos de alguna condición o del motor, la alarma de límite sigue avisando."""
    if not ep:
        return {}
    vale = lambda t: datos.tramo(t, ep["paso"], ep["fin"], ep["fin"])[0] is not None
    if ep["motor"] and not vale(ep["motor"]):
        return {}
    con_dato = [[t for t in ts if datos.celdas(t, ep["paso"]) and vale(t)] for ts in eq["tags"]]
    if regla["logica"] == "todas" and any(len(ts) < c["cuantos"] for c, ts in zip(regla["condiciones"], con_dato)):
        return {}
    out: Dict[str, dict] = {}
    for c, ts in zip(regla["condiciones"], con_dato):
        if c["op"] in NIVEL_DE and len(ts) >= c["cuantos"]:
            for t in ts:
                out.setdefault(t, {})[NIVEL_DE[c["op"]]] = regla["nombre"]
    return out


def evaluar_reglas(filas: List[dict], reglas: Dict[str, dict], reemplazos: Optional[dict] = None) -> List[dict]:
    """Alarmas de las reglas activas. En `reemplazos` deja las alarmas de límite que reemplazan."""
    activas = {k: r for k, r in (reglas or {}).items() if r.get("activa")}
    if not activas:
        return []
    datos, out = Datos(filas), []
    for rid, r in activas.items():
        regla = {"segundos": int(r.get("minutos", 5)) * 60, "partida_seg": int(r.get("partida_min", 5)) * 60, **r}
        for eq in r["equipos"]:
            try:
                ep = episodios(regla, eq, datos)
                x = evaluar_regla(rid, regla, eq, datos, ep) if ep else None
                if x:
                    out.append(x)
                if reemplazos is not None and regla.get("reemplaza"):
                    for t, niveles in _reemplazos(regla, eq, datos, ep).items():
                        reemplazos.setdefault(t, {}).update(niveles)
            except (ValueError, ZeroDivisionError, TypeError, KeyError, StopIteration, IndexError) as e:
                print(f"WARN regla {rid} {eq.get('id')}: {type(e).__name__}: {e}")
    return out


def probar_regla(filas: List[dict], regla: dict) -> List[dict]:
    """Qué habría pasado con la regla en las últimas ~12 h, por equipo (no guarda nada)."""
    datos, out = Datos(filas), []
    for eq in regla["equipos"]:
        ep = episodios(regla, eq, datos)
        x = evaluar_regla("prueba", regla, eq, datos, ep) if ep else None
        eps = ep["eps"] if ep else []
        out.append(dict(id=eq["id"], nombre=eq["nombre"], sin_datos=ep is None, veces=len(eps),
                        segundos=sum((b - a + 1) * ep["paso"] for a, b in eps), activa=bool(x and x["activo"]), texto=x["texto"] if x else ""))
    return out


# ===== Alarmas inteligentes incluidas en el código: ajustes, equipos, nivel y eliminar =====
# clave: (alarma, nombre, unidad, mínimo, máximo). «PEAKS_UMBRAL.equipo» es una entrada de ese diccionario.
PARAMETROS = {
    "FILTRO_PREV": ("filtro_saturacion", "Avisar desde (solo secundarios)", "kPa", 100, 450),
    "FILTRO_PREV_MIN": ("filtro_saturacion", "Ventana de la mediana (solo secundarios)", "min", 10, 120),
    "VIB_H": ("anillo_rebote", "Vibración H del anillo", "%", 10, 100),
    "VIB_SENSORES_MIN": ("anillo_rebote", "Sensores con peak a la vez", "", 1, 4),
    **{f"PEAKS_UMBRAL.{eq}": ("peaks_100", f"Peaks en 60 min, {eq[1:4]}-CR-{eq[-3:]}", "peaks", 1, 60) for eq in ai.PEAKS_UMBRAL},
    "UPH_REITERADA": ("uph_anormal", "Partidas que se destacan como reiteradas (CR-003 y CR-004)", "veces", 2, 40),
    "CARRO_BAJA_A": ("carro_baja", "Avisar bajo", "A", 6, 23),
    "CARRO_ALTA_A": ("carro_alta", "Avisar sobre", "A", 20, 60),
    "DIF_MOTORES_H": ("diferencial_motores", "Advertencia", "%", 1, 60),
    "DIF_MOTORES_CRIT": ("diferencial_motores", "Crítica", "%", 2, 100),
    "CORREA_SOBRE_SEG": ("sobreconsumo_correa", "Tiempo sobre 100 % para avisar", "s", 5, 600),
    "CORREA_FUERTE": ("sobreconsumo_correa", "Peak que avisa aunque sea breve", "%", 101, 200),
    "CORREA_PEAKS_N": ("peaks_correa", "Peaks en 60 min, advertencia", "peaks", 1, 60),
    "CORREA_PEAKS_CRIT": ("peaks_correa", "Peaks en 60 min, crítica", "peaks", 2, 100),
    "NIVEL_ALZA_MIN": ("nivel_harnero", "Alza mínima sobre el nivel previo", "%", 1, 60),
    "VIB_TB_ALZA": ("vib_tambor", "Veces sobre su nivel habitual", "veces", 1.05, 4),
    "VIB_PK_N": ("peaks_vib_tambor", "Peaks sobre HH en 60 min, advertencia", "peaks", 1, 60),
    "VIB_PK_CRIT": ("peaks_vib_tambor", "Peaks sobre HH en 60 min, crítica", "peaks", 2, 100),
}
PAREJAS = [("DIF_MOTORES_H", "DIF_MOTORES_CRIT"), ("CORREA_PEAKS_N", "CORREA_PEAKS_CRIT"), ("CARRO_BAJA_A", "CARRO_ALTA_A"),
           ("VIB_PK_N", "VIB_PK_CRIT")]


def _nom(eq: str) -> str:
    m = re.match(r"^S?(\d{3})([A-Z]{2})(\d{3})$", eq)
    return "-".join(m.groups()) if m else eq


def _eqs(ids) -> List[dict]:
    return [dict(id=i, nombre=_nom(i)) for i in ids]


_NIVELES = [dict(id=t, nombre=" ".join(str(x) for x in (ai.NIVELES.get(t, (t,))[0], t.split(":")[-1]))) for t in ai.NIVEL_EQUIPOS]
# tipo: (nombre, qué avisa, equipos). Es el «tipo» con que salen de alarmas_inteligentes y primario_eventos.
INCLUIDAS = {
    "filtro_saturacion": ("Saturación de filtro de aceite", "Presión diferencial alta o subiendo hacia el límite", _eqs(ai.CHANCADORES_FILTRO)),
    "anillo_rebote": ("Anillo de rebote", "Varios sensores de vibración del anillo con peak a la vez", _eqs(ai.CHANCADORES_ANILLO)),
    "peaks_100": ("Peaks de corriente al 100 %", "Peaks reiterados de corriente del chancador", _eqs(ai.CHANCADORES_ANILLO)),
    "uph_anormal": ("Activación anormal de UPH", "Partidas de la unidad hidráulica sin ajuste de setting", _eqs(ai.CHANCADORES_ANILLO)),
    "carro_baja": ("Carro en posición baja", "Corriente del carro bajo lo normal", _eqs(ai.CARROS)),
    "carro_alta": ("Carro en posición alta", "Corriente del carro sobre lo normal", _eqs(ai.CARROS)),
    "diferencial_motores": ("Diferencial de corriente entre motores", "Motores de una misma correa con distinta carga", _eqs(ai.CORREAS_DIF)),
    "sobreconsumo_correa": ("Consumo de correa sobre 100 %", "Corriente sobre 100 % sostenida o con un peak fuerte", _eqs(ai.CORREAS_CORRIENTE)),
    "peaks_correa": ("Peaks reiterados en correa", "Toques breves sobre 100 % que se repiten", _eqs(ai.CORREAS_CORRIENTE)),
    "nivel_harnero": ("Alza de nivel de mineral en harnero", "Nivel del harnero sobre su nivel previo", _eqs(ai.HARNEROS)),
    "nivel_lleno": ("Nivel alto de tolva, buzón o silo", "Usa los límites H y HH del sensor", _NIVELES),
    "nivel_vacio": ("Nivel bajo de tolva, buzón o silo", "Usa el límite L del sensor", _NIVELES),
    "vib_tambor": ("Vibración del tambor", "Vibración sobre H y sobre su nivel habitual", _eqs(ai.TAMBORES_SENALES)),
    "peaks_vib_tambor": ("Peaks reiterados de vibración del tambor", "Peaks sobre HH que se repiten", _eqs(ai.TAMBORES_SENALES)),
    "resonancia_tambor": ("Tambor en zona de resonancia", "Operación a una velocidad que hace resonar el tambor", _eqs(ai.TAMBORES_SENALES)),
    "primario_detencion": ("Detención con carga (primario)", "Detención del chancador primario con sobrecarga o atollo", []),
    "primario_poste": ("Trabamiento del poste (primario)", "Firma de trabamiento o presión de balance sobre 600 PSI", []),
    "primario_atollo_curso": ("Posible atollo en curso (primario)", "Señales de atollo con el chancador andando", []),
    "primario_altas_corrientes": ("Altas corrientes STD-017 (primario)", "Corriente fuera del estándar STD-017", []),
}


def _leer(clave):
    base, _, sub = clave.partition(".")
    v = getattr(ai, base)
    return v[sub] if sub else v


ORIGINALES = {k: _leer(k) for k in PARAMETROS}


def _parametros_de(incluidas: Dict[str, dict]) -> Dict[str, float]:
    """{clave: valor} de todos los ajustes guardados."""
    return {k: v for d in (incluidas or {}).values() for k, v in ((d or {}).get("parametros") or {}).items() if k in PARAMETROS}


def validar_incluida(tipo: str, d: dict, vigentes: Dict[str, dict]) -> Optional[dict]:
    """Cambios a una alarma incluida: {activa, nivel: ''|warn|crit, sin_equipos, parametros}. None = como venía."""
    if tipo not in INCLUIDAS:
        raise ValueError("Alarma desconocida")
    ids = [e["id"] for e in INCLUIDAS[tipo][2]]
    sin = [i for i in ids if i in set(d.get("sin_equipos") or [])]
    activa = bool(d.get("activa", True))
    if activa and ids and len(sin) == len(ids):
        raise ValueError("Deja al menos un equipo, o elimina la alarma")
    pars = {}
    for k, valor in (d.get("parametros") or {}).items():
        if k not in PARAMETROS or PARAMETROS[k][0] != tipo:
            raise ValueError("Ajuste desconocido")
        _, nombre, _, lo, hi = PARAMETROS[k]
        v = _num(valor, nombre, lo, hi)
        if isinstance(ORIGINALES[k], int) or k == "FILTRO_PREV_MIN":
            if v != int(v):
                raise ValueError(f"{nombre}: debe ser un número entero")
            v = int(v)
        if v != ORIGINALES[k]:
            pars[k] = v
    val = {**ORIGINALES, **_parametros_de({t: x for t, x in vigentes.items() if t != tipo}), **pars}
    for a, b in PAREJAS:
        if tipo in (PARAMETROS[a][0], PARAMETROS[b][0]) and val[a] >= val[b]:
            raise ValueError(f"«{PARAMETROS[a][1]}» ({val[a]:g}) debe ser menor que «{PARAMETROS[b][1]}» ({val[b]:g})")
    nivel = d.get("nivel") if d.get("nivel") in ("warn", "crit") else ""
    if activa and not sin and not pars and not nivel:
        return None
    return dict(activa=activa, nivel=nivel, sin_equipos=sin, parametros=pars)


def aplicar_parametros(incluidas: Dict[str, dict]):
    """Pone en alarmas_inteligentes los ajustes vigentes; lo no editado vuelve a su valor original."""
    valores = _parametros_de(incluidas)
    for k, orig in ORIGINALES.items():
        v = valores.get(k, orig)
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            v = orig
        base, _, sub = k.partition(".")
        if isinstance(orig, int):
            v = int(v)
        if sub:
            getattr(ai, base)[sub] = v
        else:
            setattr(ai, base, v)


def filtrar_incluidas(alarmas: List[dict], incluidas: Dict[str, dict]) -> List[dict]:
    """Quita las alarmas eliminadas (o de equipos quitados) y aplica el nivel elegido."""
    out = []
    for a in alarmas:
        d = (incluidas or {}).get(a.get("tipo")) if not a.get("regla") else None
        if d:
            sin = d.get("sin_equipos") or []
            if not d.get("activa", True) or a.get("equipo") in sin or (a.get("tag") or "").upper() in sin:
                continue
            if d.get("nivel"):
                a["nivel"] = d["nivel"]
        out.append(a)
    return out


def lista_incluidas(guardadas: Dict[str, dict]) -> List[dict]:
    """Todas las alarmas incluidas con su configuración vigente, para la página."""
    out = []
    for tipo, (titulo, detalle, equipos) in INCLUIDAS.items():
        g = guardadas.get(tipo) or {}
        d = g.get("datos") or {}
        pv = d.get("parametros") or {}
        out.append(dict(tipo=tipo, titulo=titulo, detalle=detalle, equipos=equipos, activa=d.get("activa", True), nivel=d.get("nivel", ""),
                        sin_equipos=d.get("sin_equipos") or [], editado_por=g.get("editado_por"), editado_en=g.get("editado_en"),
                        parametros=[dict(clave=k, nombre=n, unidad=u, min=lo, max=hi, original=ORIGINALES[k], valor=pv.get(k, ORIGINALES[k]))
                                    for k, (t, n, u, lo, hi) in PARAMETROS.items() if t == tipo]))
    return out
