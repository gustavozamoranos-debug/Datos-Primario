"""Reglas de alarma creadas desde la página (modo edición) y ajustes de las alarmas inteligentes del código.

Una regla es un criterio (una o más condiciones sobre variables) que se aplica igual a varios equipos. La
página guarda, para cada equipo, qué señales corresponden a cada condición; aquí solo se evalúa sobre los
crudos en memoria (últimas ~12 h). Todo se calcula por minuto.

Regla: {nombre, nivel: warn|crit, logica: todas|alguna, minutos, solo_operando, partida_min, activa,
        condiciones: [{variable, unidad, op: >|<|sube|baja, valor, cuantos}],
        equipos: [{id, nombre, motor, tags: [[tag, ...] por condición]}]}
  op «sube»/«baja»: cambio frente a la mediana de la hora previa de la misma señal.
"""
import math
import re
from bisect import bisect_left
from statistics import median
from typing import Dict, List, Optional

import alarmas_inteligentes as ai

REGLAS_MAX = 30
VENTANA_SEG = 12 * 3600      # s: tramo que se revisa
VIGENCIA_MIN = 120           # min que vale una lectura (PI guarda solo al cambiar: una señal pareja pasa rato sin lecturas)
UNIR_MIN = 2                 # min: cortes más breves no separan dos episodios
ACTIVA_MIN = 3               # min: la condición se cumplía hasta hace esto = sigue activa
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
                          cuantos=int(_num(c.get("cuantos") or 1, f"Condición {i}, sensores", 1, 40))))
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
                minutos=int(_num(d.get("minutos") or 1, "Minutos seguidos", 1, 240)),
                solo_operando=bool(d.get("solo_operando", True)),
                partida_min=int(_num(d.get("partida_min") or 0, "Minutos tras la partida", 0, 120)),
                activa=bool(d.get("activa", True)), condiciones=out_c, equipos=out_e)


def _norm(tag: str) -> str:
    """Los nombres varían en ceros y separadores (S145SN005:LIT206 / S145_SN005:LIT206)."""
    return re.sub(r"\d+", lambda m: str(int(m.group())), re.sub(r"[^A-Z0-9]", "", (tag or "").upper()))


class Datos:
    """Acceso por minuto a los crudos, con cache: varias reglas comparten señales."""

    def __init__(self, filas: List[dict]):
        self.por_tag = {(f.get("tag") or "").upper(): f for f in filas}
        self.por_norm = {_norm(t): t for t in self.por_tag}
        self.cache: Dict[str, Optional[dict]] = {}
        self.refs: Dict[tuple, dict] = {}

    def serie(self, tag: str) -> Optional[dict]:
        """{minutos: {m: (promedio, mínimo, máximo)}, fin, pts}"""
        T = (tag or "").upper()
        T = T if T in self.por_tag else self.por_norm.get(_norm(T))
        if not T:
            return None
        if T not in self.cache:
            pts = sorted((p[0], p[1]) for p in (self.por_tag[T].get("puntos") or [])
                         if p[1] is not None and isinstance(p[1], (int, float)) and math.isfinite(p[1]))
            self.cache[T] = self._minutos(pts) if pts else None
        return self.cache[T]

    @staticmethod
    def _minutos(pts):
        fin = pts[-1][0]
        a = int((fin - VENTANA_SEG) // 60)
        out, ult, i = {}, None, bisect_left(pts, ((a - VIGENCIA_MIN) * 60,))
        for m in range(a - VIGENCIA_MIN, int(fin // 60) + 1 + VIGENCIA_MIN):
            vs = []
            while i < len(pts) and pts[i][0] < (m + 1) * 60:
                vs.append(pts[i][1])
                ult = (m, pts[i][1])
                i += 1
            if vs:
                out[m] = (sum(vs) / len(vs), min(vs), max(vs))
            elif ult and m - ult[0] <= VIGENCIA_MIN:
                out[m] = (ult[1],) * 3
        return dict(minutos=out, fin=fin, pts=pts)

    def referencia(self, tag: str, m: int, opera) -> Optional[float]:
        """Mediana de la hora previa (minutos operando), con al menos 20 min de datos."""
        k = (tag, m)
        if k not in self.refs:
            s = self.serie(tag)["minutos"]
            vs = [s[j][0] for j in range(m - 60, m) if j in s and opera(j)]
            self.refs[k] = median(vs) if len(vs) >= 20 else None
        return self.refs[k]


def _fmt(v):
    return f"{v:.2f}".replace(".", ",") if abs(v) < 1 and v else f"{v:.1f}".replace(".", ",")


def _crit_txt(c):
    u = f" {c['unidad']}" if c["unidad"] else ""
    return f"{OPS[c['op']]} {_fmt(c['valor'])}{u}"


def episodios(regla: dict, eq: dict, datos: Datos):
    """(episodios, fin de los datos en minutos) de una regla en un equipo. Cada episodio: (m inicio, m fin)."""
    conds = regla["condiciones"]
    series = [[(t, datos.serie(t)) for t in ts] for ts in eq["tags"]]
    series = [[(t, s) for t, s in g if s] for g in series]
    if regla["logica"] == "todas" and not all(series) or not any(series):
        return None, None, None
    motor = datos.serie(eq["motor"]) if eq.get("motor") else None
    if regla["solo_operando"] and eq.get("motor") and not motor:
        return None, None, None          # sin la corriente no se sabe si está operando
    mot = motor["minutos"] if motor else None
    exige = regla["solo_operando"] and mot is not None
    opera = (lambda m: m in mot and mot[m][0] > MOTOR_ON) if exige else (lambda m: True)
    fin = int(max(s["fin"] for g in series for _, s in g) // 60)
    breve = regla["minutos"] <= 1        # sin tiempo exigido: cuenta el peor valor del minuto

    def cumple(c, t, s, m):
        x = s["minutos"].get(m)
        if x is None:
            return None
        if c["op"] == ">":
            v = x[2] if breve else x[0]
            return v if v > c["valor"] else None
        if c["op"] == "<":
            v = x[1] if breve else x[0]
            return v if v < c["valor"] else None
        ref = datos.referencia(t, m, opera)
        if ref is None:
            return None
        d = x[0] - ref
        return x[0] if (d > c["valor"] if c["op"] == "sube" else -d > c["valor"]) else None

    activos, seguidos, reg = [], 0, {}
    for m in range(fin - VENTANA_SEG // 60 - 60, fin + 1):
        if exige:
            seguidos = seguidos + 1 if opera(m) else 0
            if seguidos <= regla["partida_min"]:
                continue
        if m < fin - VENTANA_SEG // 60:
            continue
        det, ok = [], []
        for c, g in zip(conds, series):
            hits = [(t, v) for t, v in ((t, cumple(c, t, s, m)) for t, s in g) if v is not None]
            si = len(hits) >= c["cuantos"]
            ok.append(si)
            det.append(hits if si else [])
            if not si and regla["logica"] == "todas":
                break
        if (all(ok) and len(ok) == len(conds)) if regla["logica"] == "todas" else any(ok):
            activos.append(m)
            reg[m] = det
    eps = []
    for m in activos:
        if eps and m - eps[-1][1] <= UNIR_MIN + 1:
            eps[-1][1] = m
        else:
            eps.append([m, m])
    return [e for e in eps if e[1] - e[0] + 1 >= regla["minutos"]], fin, reg


def evaluar_regla(rid, regla: dict, eq: dict, datos: Datos) -> Optional[dict]:
    """Alarma del último episodio de la regla en el equipo, con la forma de las demás alarmas inteligentes."""
    eps, fin, reg = episodios(regla, eq, datos)
    if not eps:
        return None
    a, b = eps[-1]
    activo = fin - b <= ACTIVA_MIN
    peor = []      # por condición: (tag, valor, minuto)
    for i, c in enumerate(regla["condiciones"]):
        vs = [(v, t, m) for m in range(a, b + 1) if m in reg and i < len(reg[m]) for t, v in reg[m][i]]
        peor.append((max if c["op"] in (">", "sube") else min)(vs) if vs else None)
    k = next(i for i, p in enumerate(peor) if p)
    c0, (v0, t0, m0) = regla["condiciones"][k], peor[k]
    partes = []
    for c, p in zip(regla["condiciones"], peor):
        if p:
            u = f" [{c['unidad']}]" if c["unidad"] else ""
            partes.append(f"{c['variable']} {_fmt(p[0])}{u} (criterio: {_crit_txt(c)})")
    hh = lambda m: ai._iso(m * 60)[11:16]
    dur = b - a + 1
    texto = (f"{eq['nombre']}: {regla['nombre']}. " + "; ".join(partes) + f". Desde las {hh(a)}, {dur} min"
             + (", sigue activa" if activo else f", hasta las {hh(b)}") + "."
             + (f" {len(eps)} veces en las últimas 12 h." if len(eps) > 1 else ""))
    g_a, g_b = (a - 60) * 60, min((b + 30), fin + 1) * 60
    limite = c0["valor"]
    if c0["op"] in ("sube", "baja"):
        mot = datos.serie(eq["motor"]) if regla["solo_operando"] and eq.get("motor") else None
        op = (lambda m: m in mot["minutos"] and mot["minutos"][m][0] > MOTOR_ON) if mot else (lambda m: True)
        ref = datos.referencia(t0, m0, op)
        limite = (ref or 0) + (limite if c0["op"] == "sube" else -limite)
    series = []
    for i, p in enumerate(peor):
        if not p or any(s["tag"] == p[1] for s in series):
            continue
        s, c = datos.serie(p[1])["minutos"], regla["condiciones"][i]
        series.append(dict(tag=p[1], nombre=f"{c['variable']} · {p[1].split(':')[-1]}" + (f" [{c['unidad']}]" if c["unidad"] else ""),
                           eje="vib" if not series else "propia",
                           puntos=[[m * 60 + 30, round(s[m][0], 2)] for m in range(int(g_a // 60), int(g_b // 60)) if m in s]))
    if eq.get("motor") and datos.serie(eq["motor"]) and all(s["tag"] != eq["motor"] for s in series):
        s = datos.serie(eq["motor"])["minutos"]
        series.append(dict(tag=eq["motor"], nombre="Corriente motor [%]", eje="propia",
                           puntos=[[m * 60 + 30, round(s[m][0], 1)] for m in range(int(g_a // 60), int(g_b // 60)) if m in s]))
    return dict(tipo=f"regla_{rid}", regla=rid, titulo=regla["nombre"], texto=texto, contexto={}, equipo=eq["id"], nombre=eq["nombre"],
                equipo_tag=t0, tag=t0, nivel=regla["nivel"], valor=round(v0, 2), unidad=c0["unidad"], variable=c0["variable"],
                t=ai._iso(a * 60), t_seg=a * 60, inicio=ai._iso(a * 60), fin=ai._iso(b * 60), activo=activo, duracion_min=dur,
                n_eventos=len(eps), limite_h=round(limite, 2), limite_nombre=" y ".join(_crit_txt(c) for c in regla["condiciones"][:1])
                if regla["logica"] == "todas" else _crit_txt(c0),
                criterios=[f"{c['variable']} {_crit_txt(c)}" for c in regla["condiciones"]], logica=regla["logica"],
                minutos=regla["minutos"], marca="inicio", g_desde=g_a, g_hasta=g_b, series=series)


def evaluar_reglas(filas: List[dict], reglas: Dict[str, dict]) -> List[dict]:
    activas = {k: r for k, r in (reglas or {}).items() if r.get("activa")}
    if not activas:
        return []
    datos, out = Datos(filas), []
    for rid, r in activas.items():
        for eq in r["equipos"]:
            try:
                x = evaluar_regla(rid, r, eq, datos)
                if x:
                    out.append(x)
            except (ValueError, ZeroDivisionError, TypeError, KeyError, StopIteration, IndexError) as e:
                print(f"WARN regla {rid} {eq.get('id')}: {type(e).__name__}: {e}")
    return out


def probar_regla(filas: List[dict], regla: dict) -> List[dict]:
    """Qué habría pasado con la regla en las últimas ~12 h, por equipo (no guarda nada)."""
    datos, out = Datos(filas), []
    for eq in regla["equipos"]:
        eps, fin, _ = episodios(regla, eq, datos)
        x = evaluar_regla("prueba", regla, eq, datos) if eps else None
        out.append(dict(id=eq["id"], nombre=eq["nombre"], sin_datos=eps is None, veces=len(eps or []),
                        minutos=sum(b - a + 1 for a, b in eps or []), activa=bool(x and x["activo"]), texto=x["texto"] if x else ""))
    return out


# ===== Ajustes de las alarmas inteligentes del código =====
# clave: (grupo, nombre, unidad, mínimo, máximo). «PEAKS_UMBRAL.equipo» es una entrada de ese diccionario.
PARAMETROS = {
    "FILTRO_PREV": ("Filtro de aceite (secundarios)", "Avisar desde esta presión diferencial", "kPa", 100, 450),
    "FILTRO_PREV_MIN": ("Filtro de aceite (secundarios)", "Ventana de la mediana", "min", 10, 120),
    "VIB_H": ("Anillo de rebote", "Vibración H del anillo", "%", 10, 100),
    "VIB_SENSORES_MIN": ("Anillo de rebote", "Sensores con peak a la vez", "", 1, 4),
    **{f"PEAKS_UMBRAL.{eq}": ("Peaks de corriente al 100 %", f"Peaks en 60 min, {eq[1:4]}-CR-{eq[-3:]}", "peaks", 1, 60)
       for eq in ai.PEAKS_UMBRAL},
    "UPH_REITERADA": ("UPH reiterada (CR-003 y CR-004)", "Partidas de UPH en marcha", "veces", 2, 40),
    "DIF_MOTORES_H": ("Diferencial entre motores de correas", "Advertencia", "%", 1, 60),
    "DIF_MOTORES_CRIT": ("Diferencial entre motores de correas", "Crítica", "%", 2, 100),
    "CORREA_SOBRE_SEG": ("Corriente de correas sobre 100 %", "Tiempo sobre 100 % para avisar", "s", 5, 600),
    "CORREA_FUERTE": ("Corriente de correas sobre 100 %", "Peak que avisa aunque sea breve", "%", 101, 200),
    "CORREA_PEAKS_N": ("Corriente de correas sobre 100 %", "Peaks en 60 min, advertencia", "peaks", 1, 60),
    "CORREA_PEAKS_CRIT": ("Corriente de correas sobre 100 %", "Peaks en 60 min, crítica", "peaks", 2, 100),
    "NIVEL_ALZA_MIN": ("Nivel de mineral en harneros", "Alza mínima sobre el nivel previo", "%", 1, 60),
    "CARRO_BAJA_A": ("Carro 147-CV-023", "Corriente baja", "A", 6, 23),
    "CARRO_ALTA_A": ("Carro 147-CV-023", "Corriente alta", "A", 20, 60),
    "VIB_TB_ALZA": ("Vibración de tambores", "Veces sobre su nivel habitual", "veces", 1.05, 4),
    "VIB_PK_N": ("Vibración de tambores", "Peaks sobre HH en 60 min, advertencia", "peaks", 1, 60),
    "VIB_PK_CRIT": ("Vibración de tambores", "Peaks sobre HH en 60 min, crítica", "peaks", 2, 100),
}
PAREJAS = [("DIF_MOTORES_H", "DIF_MOTORES_CRIT"), ("CORREA_PEAKS_N", "CORREA_PEAKS_CRIT"), ("CARRO_BAJA_A", "CARRO_ALTA_A"),
           ("VIB_PK_N", "VIB_PK_CRIT")]


def _leer(clave):
    base, _, sub = clave.partition(".")
    v = getattr(ai, base)
    return v[sub] if sub else v


ORIGINALES = {k: _leer(k) for k in PARAMETROS}


def validar_parametro(clave: str, valor, vigentes: Dict[str, float]):
    if clave not in PARAMETROS:
        raise ValueError("Ajuste desconocido")
    _, nombre, _, lo, hi = PARAMETROS[clave]
    v = _num(valor, nombre, lo, hi)
    if isinstance(ORIGINALES[clave], int) or clave == "FILTRO_PREV_MIN":
        if v != int(v):
            raise ValueError(f"{nombre}: debe ser un número entero")
        v = int(v)
    val = {**ORIGINALES, **vigentes, clave: v}
    for a, b in PAREJAS:
        if clave in (a, b) and val[a] >= val[b]:
            raise ValueError(f"«{PARAMETROS[a][1]}» ({val[a]:g}) debe ser menor que «{PARAMETROS[b][1]}» ({val[b]:g})")
    return v


def aplicar_parametros(valores: Dict[str, float]):
    """Pone en alarmas_inteligentes los ajustes vigentes; lo no editado vuelve a su valor original."""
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


def lista_parametros(editados: Dict[str, dict]) -> List[dict]:
    return [dict(clave=k, grupo=g, nombre=n, unidad=u, min=lo, max=hi, original=ORIGINALES[k],
                 valor=(editados.get(k) or {}).get("valor", ORIGINALES[k]), editado_por=(editados.get(k) or {}).get("editado_por"),
                 editado_en=(editados.get(k) or {}).get("editado_en"))
            for k, (g, n, u, lo, hi) in PARAMETROS.items()]
