"""
Detector de problemas de señal (calidad de dato), sobre los datos crudos del último TXT.

Reglas:
 1. fija        - el valor no cambia más que `tol_fija` durante `fija_min` minutos con el equipo operando
 2. bad         - porcentaje de datos Bad Input / DETENIDO / vacíos
 3. rango       - valores negativos o fuera del rango físico [rango_min, rango_max]
 4. saturacion  - señal pegada en el tope (o piso) del instrumento
 5. picos       - cambios más rápidos de lo físicamente posible (max_cambio_min) o puntos aislados
                  muy lejos de la mediana de sus vecinos (filtro de Hampel, robusto a los propios picos)
 6. oscilacion  - muchos saltos grandes por hora (señal que va y viene entre extremos); solo temperaturas
 7. par         - dos sensores redundantes (A/B) que se separan más de `tol_par`
 8. sin_datos   - el archivo de la señal no se sube hace más de 30 minutos

Los tiempos de los puntos son segundos "hora local como UTC" (igual que crudos_ultimo).
"""
from datetime import datetime, timezone, timedelta
import re
from bisect import bisect_right
from functools import lru_cache
from statistics import median
from typing import Dict, List, Optional

# Límites por defecto. La tabla `calidad_limites` en Supabase, si existe, los reemplaza.
_TEMP = dict(tipo="analogica", rango_min=0, rango_max=150, max_cambio_min=3, tol_fija=0.05, fija_min=60, detectar_picos=True,
             detectar_oscilacion=True)   # la oscilación anormal solo se evalúa en temperaturas
_PRES = dict(tipo="analogica", rango_min=0, rango_max=500, max_cambio_min=None, tol_fija=0.05, fija_min=60, detectar_picos=True)
_PCT = dict(tipo="analogica", rango_min=-0.5, rango_max=100.5, max_cambio_min=None, tol_fija=0.05, fija_min=120, detectar_picos=True)
_BOMBA = dict(_PRES, rango_min=-250, rango_max=250)
LIMITES_DEFECTO: Dict[str, dict] = {
    "S110CR001:II": dict(tipo="analogica", rango_min=0, rango_max=400, max_cambio_min=None, tol_fija=0.05, fija_min=30, detectar_picos=False),
    "S110CR01:TIT028A": dict(_TEMP, par="S110CR01:TIT028B", tol_par=5),
    "S110CR01:TIT028B": dict(_TEMP, par="S110CR01:TIT028A", tol_par=5),
    "S110CR01:TIT015A": dict(_TEMP, par="S110CR01:TIT015B", tol_par=5),
    "S110CR01:TIT015B": dict(_TEMP, par="S110CR01:TIT015A", tol_par=5),
    "S110CR01:TIT019": dict(_TEMP),
    "S110CR01:TIT020": dict(_TEMP),
    "S110CR01:PIT017": dict(_PRES),
    "S110CR01:PIT019": dict(_PRES, rango_max=150),
    "S110CR01:PIT020": dict(_PRES, rango_max=150),
    # Bombas 21-24: los valores negativos son normales
    "S110CR001:DPI023": dict(_BOMBA, respaldo=True),   # BBA 23, respaldo de DPI024
    "S110CR001:DPI024": dict(_BOMBA),                  # BBA 24
    "S110CR001:DPI025": dict(_BOMBA, respaldo=True),   # BBA 21, respaldo de DPI026
    "S110CR001:DPI026": dict(_BOMBA),                  # BBA 22
    "S110CR01:FIT019": dict(_PRES, rango_max=300),
    "S110CR01:FIT020": dict(_PRES, rango_max=300),
    "S110CR01:VIT014A": dict(_PRES, rango_min=3.8, rango_max=20.5, par="S110CR01:VIT014B", tol_par=3, detectar_picos=False),
    "S110CR01:VIT014B": dict(_PRES, rango_min=3.8, rango_max=20.5, par="S110CR01:VIT014A", tol_par=3, detectar_picos=False),
    "S110CR01:ZIT011": dict(_PCT, fija_min=720),   # el poste puede quedar fijo hasta 12 h
    "S110CR01:LIT029": dict(_PCT),
    "C120STOCKPILE:LIT": dict(_PCT),
    "S110CR001041:RUN": dict(tipo="digital"),
    "S110CR001041:RUN_BBA": dict(tipo="digital"),
    "S110CR001:LAL016": dict(tipo="digital"),
}
TAG_CORRIENTE = "S110CR001:II"
UMBRAL_OPERANDO = 39          # A: sobre esto el chancador está con carga/operando
SIN_DATOS_MIN = 30
BAD_PCT_WARN, BAD_PCT_CRIT = 5, 50
SALTOS_OSC_HORA = 6


def _fmt(seg: float) -> str:
    return datetime.fromtimestamp(seg, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _num(x):
    return None if x is None or x == "" else float(x)


UMBRAL_OPERANDO_HARNERO = 5   # %: harneros (sin umbral de carga definido aún): sobre esto está andando


# Harneros (SN) y chancadores secundarios / terciarios (CR) de las áreas 140 y 145
_RE_HARNERO = re.compile(r"^(S14[05](?:SN|CR))(\d{1,3})(.*)$")   # S140CR002021:II -> CR2 + "021II" (bomba)


def _partes_harnero(tag: str):
    """('S145SN5', 'TIT150A') para un tag de harnero. En PI los nombres varían en separadores
    y ceros (S145SN005:LIT206, S145_SN005:LIT206, S140:SN003_AI): se comparan sin ellos."""
    m = _RE_HARNERO.match(re.sub(r"[^A-Z0-9]", "", tag.upper()))
    return (f"{m.group(1)}{int(m.group(2))}", m.group(3)) if m else None


def _sensor(tag: str) -> str:
    ph = _partes_harnero(tag)
    if ph:
        return ph[1]
    return tag.split(":", 1)[1].upper() if ":" in tag else tag.upper()


_RE_CORREA = re.compile(r"^S220(CV00\d+A?)")


def _equipo_ripios(tag: str):
    """Equipo de Ripios (área 220): la correa (220CV00x), ME001/ME002/TB001 o la rotopala RC001."""
    t = tag.upper()
    if not t.startswith(("S220", "RC05", "220RC01")):
        return None
    if t.startswith("S220CV002:TORQ"):
        return "ME001"
    m = _RE_CORREA.match(t)
    if m:
        return "220" + m.group(1)
    if t.startswith(("S220TE2505", "S220:RC05_220TE2535")) or re.match(r"^RC05_220(NE2508|TE2502)_", t):
        return "220CV001"
    if t.startswith("S220ME002"):
        return "ME002"
    if t.startswith("S220TB001"):
        return "TB001"
    return "RC001"


# Correas y tripper de las áreas 120 a 160 (S145CV01201:II, S140:CV008_II, A160CV020:EMPTY, S160TB02:Boguie1)
_RE_CORREA_PLANTA = re.compile(r"^[SCA](1[2-6]\d)(CV|TB)(\d{2,3})")


def _equipo_correa(tag: str):
    m = _RE_CORREA_PLANTA.match(re.sub(r"[^A-Z0-9]", "", tag.upper()))
    eq = f"{m.group(1)}{m.group(2)}{int(m.group(3))}" if m else None
    return "130CV4" if eq == "140CV4" else eq   # la 130-CV-004 tiene su pesómetro como S140CV004:WIT126


# Tambores acidificadores 150-AD-001/002/003. En PI los del 003 vienen como S150:VIT122A o
# S150:AD00301_II: el número del sensor indica el tambor (022 -> 1, 072 -> 2, 122 -> 3).
_TAMBOR_POR_SENSOR = {"022": 1, "072": 2, "122": 3}


def _equipo_tambor(tag: str):
    t = re.sub(r"[^A-Z0-9]", "", tag.upper())
    m = re.match(r"^[SC]150AD00(\d)", t)
    if m:
        return f"150AD00{m.group(1)}"
    m = re.match(r"^S150[A-Z]{3}(022|072|122)", t)
    return f"150AD00{_TAMBOR_POR_SENSOR[m.group(1)]}" if m else None


_RE_DIGITAL = re.compile(r"RUN|LAL|PSH|TSH|LSHH|HSS|XA\d|EMPTY|LHWIT|VENT\d")


def _chancador(n: int) -> str:
    """Clave del chancador secundario (2-4, área 140) o terciario (6-11, área 145)."""
    return f"S14{0 if n <= 4 else 5}CR{n}"


# Sensores de chancadores que en PI no llevan el número del chancador en el prefijo:
#  S140:TIT107 / S145:PDIT363  -> el número del sensor indica el chancador (de a 50: 0xx CR002 ... 40x CR011)
#  140_CH2_L1_CR00201_AI (UPH), A145CR010:EMPTY, 145CR007_PSL217A, S145GB009:RUN (blower), S145:CR01103_RUN
_CR_POR_BLOQUE = [2, 3, 4, 6, 7, 8, 9, 10, 11]


def _equipo_chancador_suelto(tag: str):
    t = tag.upper()
    m = re.match(r"^S14[05]:(?!CV|SN|CR)[A-Z]+(\d{3})", t)
    if m and int(m.group(1)) // 50 < len(_CR_POR_BLOQUE):
        return _chancador(_CR_POR_BLOQUE[int(m.group(1)) // 50])
    m = (re.match(r"^14[05]_CH\d_L\d[_:]CR0*(\d+?)01_AI$", t) or re.match(r"^A?14[05]CR(\d{3})", t)
         or re.match(r"^S14[05]:CR0*(\d+?)0\d_RUN$", t))
    if m:
        return _chancador(int(m.group(1)))
    m = re.match(r"^S14[05]GB0*(\d+)", t)
    if m:
        n = int(m.group(1))
        return _chancador(n if n <= 4 else n + 1)
    return None


@lru_cache(maxsize=16384)   # depende solo del nombre del tag; se llama miles de veces por subida
def _equipo(tag: str) -> str:
    """Equipo al que pertenece el tag: PRIMARIO para el chancador, o el harnero normalizado."""
    ph = _partes_harnero(tag)
    if ph:
        m = re.match(r"^S14[05]CR(\d+)$", ph[0])
        # S140CR010:VIT355A es del CR010 terciario (área 145): el número del chancador manda
        return _chancador(int(m.group(1))) if m else ph[0]
    er = _equipo_ripios(tag)
    if er:
        return er
    ec = _equipo_correa(tag)
    if ec:
        return ec
    et = _equipo_tambor(tag)
    if et:
        return et
    ecs = _equipo_chancador_suelto(tag)
    if ecs:
        return ecs
    pref = tag.split(":", 1)[0].upper()
    if pref.startswith("S110CR") or pref.startswith("C120"):
        return "PRIMARIO"
    return pref


@lru_cache(maxsize=16384)   # depende solo del nombre del tag; se llama miles de veces por subida
def _es_corriente(tag: str) -> bool:
    if tag.upper() == TAG_CORRIENTE:
        return True
    if _equipo_tambor(tag):
        return bool(re.search(r"(^|_)II$", _sensor(tag)))
    if _equipo_correa(tag):   # correas: II, CV008_II, M2_II o la corriente de cada boguie del tripper
        return bool(re.search(r"(^|_)(II|AI)$|^BOGUIE", _sensor(tag)))
    return _equipo(tag) != "PRIMARIO" and _sensor(tag) in ("II", "AI")


def _es_boguie(tag: str) -> bool:
    """Corriente de un boguie de tripper (S160TB02:Boguie1..16): motores en paralelo del mismo carro."""
    ec = _equipo_correa(tag)
    return bool(ec and "TB" in ec and _sensor(tag).startswith("BOGUIE"))


def _max_paso(series: List[List[list]]) -> List[list]:
    """Máximo instante a instante de varias corrientes (cada una vale su último punto hasta el siguiente;
    Bad Input = 0). Sirve para saber si el tripper anda aunque alguno de sus boguies no tenga señal."""
    series = [s for s in series if s]
    if not series:
        return []
    tiempos = sorted({t for s in series for t, _ in s})
    idx, act, out = [0] * len(series), [None] * len(series), []
    for t in tiempos:
        for k, s in enumerate(series):
            while idx[k] < len(s) and s[idx[k]][0] <= t:
                v = s[idx[k]][1]
                act[k] = 0 if v is None else v
                idx[k] += 1
        vals = [v for v in act if v is not None]
        out.append([t, max(vals) if vals else 0])
    return out


# Corriente de la unidad hidráulica (UPH) de chancadores secundarios y terciarios
# (140_CH2_L1:CR00201_AI ... 145_CH3_L3:CR01101_AI): normalmente en 0; solo se activa al ajustar el setting.
_RE_UPH = re.compile(r"^14[05]_CH\d_L\d[_:]CR0*(\d+?)01_AI$")
UPH_ON = 10                  # % de corriente: sobre esto la UPH está activada
UPH_VENTANA_SEG = 30         # segundos antes y después de la activación en que se busca un cambio de setting (en los datos el ajuste llega a los 5-20 s)
UPH_CAMBIO_SETTING = 0.2     # mm: cambio mínimo del setting para considerar que hubo ajuste


def _uph_chancador(tag: str) -> Optional[int]:
    m = _RE_UPH.match(tag.upper())
    return int(m.group(1)) if m else None


def _tag_setting(n: int, tags) -> Optional[str]:
    """Tag del setting (ZI) del chancador n entre los disponibles (S140CR002:ZI016, S145CR007:ZI266, ...)."""
    pref = f"S14{0 if n <= 4 else 5}CR{n:03d}:ZI"
    return next((t for t in sorted(tags) if t.startswith(pref)), None)


def evaluar_uph(puntos: List[list], setting: List[list], ref_fin: float) -> List[dict]:
    """Activaciones de la UPH sin un ajuste del setting cerca: una por activación (regla uph_sin_ajuste)."""
    activo_desde = ref_fin - 3600
    validos = [(t, v) for t, v in puntos if v is not None]
    # Agrupar puntos sobre UPH_ON separados por menos de 5 min en una sola activación
    activaciones, ini, fin, vmax = [], None, None, 0.0
    for t, v in validos:
        if v > UPH_ON:
            if ini is not None and t - fin <= 300:
                fin, vmax = t, max(vmax, v)
            else:
                if ini is not None:
                    activaciones.append((ini, fin, vmax))
                ini, fin, vmax = t, t, v
    if ini is not None:
        activaciones.append((ini, fin, vmax))
    set_v = [(t, v) for t, v in (setting or []) if v is not None]
    probs = []
    for a, b, vmax in activaciones:
        w0, w1 = a - UPH_VENTANA_SEG, b + UPH_VENTANA_SEG
        antes = [v for t, v in set_v if t <= w0]
        dentro = [v for t, v in set_v if w0 < t <= w1]
        # Valor vigente al inicio de la ventana y los que llegan dentro (el setting se guarda solo al cambiar)
        vals = antes[-1:] + dentro
        if not antes or set_v[-1][0] < b:
            continue   # sin datos del setting que cubran la activación: no se puede juzgar
        if max(vals) - min(vals) >= UPH_CAMBIO_SETTING:
            continue   # hubo ajuste del setting: activación normal
        hora = datetime.fromtimestamp(a, tz=timezone.utc).strftime("%H:%M")
        probs.append(dict(regla="uph_sin_ajuste", nivel="warn",
                          detalle=f"UPH activada a las {hora} ({vmax:.0f} %) sin ajuste del setting (se mantuvo en {vals[-1]:g} mm)",
                          desde=_fmt(a), hasta=_fmt(b), activo=b >= activo_desde, valor=round(vmax),
                          limite=f"activarse solo con cambio de setting ≥ {UPH_CAMBIO_SETTING:g} mm (±{UPH_VENTANA_SEG} s)"))
    return probs


def _defecto_por_tipo(tag: str) -> dict:
    """Límites por defecto para tags sin configuración (ej. harneros), según el tipo de sensor."""
    sen = _sensor(tag)
    if re.match(r"^S14[05](CR\d{3})?:PIT\d{2}0(_R)?$", tag.upper()):
        # Presión de entrada de aceite de lubricación de chancadores secundarios y terciarios
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=60, detectar_picos=True, picos_con_baja_corriente=False)
    if _uph_chancador(tag):
        # UPH en 0 es lo normal: no se evalúa señal fija ni picos (sus activaciones van en uph_sin_ajuste)
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=120, detectar_picos=False, detectar_fija=False)
    if _equipo_ripios(tag):
        # Ripios: digitales (funcionando / alarmas) y analógicas sin límites aún definidos
        if re.search(r"RUN|LAL|PSH|TSH", tag.upper()):
            return dict(tipo="digital")
        if re.search(r":TORQ_", tag.upper()):
            # Torques de Spreader, Puente y Tripper: los negativos son normales y con el equipo
            # detenido el torque queda fijo en 0, así que no se marca señal fija
            return dict(tipo="analogica", rango_min=-200, rango_max=200, max_cambio_min=None, tol_fija=0.05,
                        fija_min=120, detectar_picos=False, detectar_fija=False)
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=120, detectar_picos=False)
    if _RE_DIGITAL.search(tag.upper()):
        return dict(tipo="digital")   # funcionando, atollo, pull cord, corte, en vacío, nivel alto
    if _es_boguie(tag):
        # Boguies del tripper: andan todos juntos. Uno en 0 con los demás operando no es «equipo
        # detenido» sino un boguie sin señal (160-TB-002, Boguie10 y 15 en 0.0 fijo, 12-12-2026)
        return dict(tipo="analogica", rango_min=0, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=30, detectar_picos=False, cero_es_falla=True)
    if sen in ("II", "AI") or ((_equipo_correa(tag) or _equipo_tambor(tag)) and _es_corriente(tag)):
        return dict(tipo="analogica", rango_min=0, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=30, detectar_picos=False)
    if sen.startswith("TIT") or re.fullmatch(r"(?:CR001_)?T\d", sen):
        # TIT y temperaturas de devanado de motores de chancadores (T1..T8, CR001_T1..T8)
        return dict(_TEMP)
    if sen.startswith("VIT"):
        # Detenido, el sensor marca -0,1 a -0,2: no es falla
        # Oscilar es normal en vibración: si supera su límite, es alarma (panel de alarmas), no falla de señal
        return dict(tipo="analogica", rango_min=-0.5, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=60, detectar_picos=False)
    if sen.startswith("LIT"):
        if "CR" in _equipo(tag):
            return dict(_PCT, rango_max=None)   # nivel de chancadores: aún sin rango confirmado (se ven > 100)
        return dict(_PCT)
    if sen.startswith("ZI"):
        # Setting / posición de chancadores: puede quedar fijo muchas horas (como el ZIT011 del primario)
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=720, detectar_picos=False)
    if re.search(r"TURN|_TUR_|TCURADO|^SV", sen):
        # Contadores de turno de los tambores y velocidad de referencia: quedan fijos con el tambor
        # detenido o mientras no cambie la referencia
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=120, detectar_picos=False, detectar_fija=False)
    if "WIT" in sen or sen.startswith("FIC"):
        # Pesómetros, tonelajes y caudales: con el equipo detenido quedan fijos (en 0 o en el último
        # valor) y el acumulado no cambia: no se evalúa la señal fija.
        return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                    fija_min=120, detectar_picos=False, detectar_fija=False)
    return dict(tipo="analogica", rango_min=None, rango_max=None, max_cambio_min=None, tol_fija=0.05,
                fija_min=60, detectar_picos=True)


def limites_para(tag: str, tabla: Optional[Dict[str, dict]] = None) -> dict:
    base = dict(LIMITES_DEFECTO.get(tag.upper()) or _defecto_por_tipo(tag))
    if tabla and tag.upper() in tabla:
        for k, v in tabla[tag.upper()].items():
            if k != "tag" and v is not None:
                base[k] = v
    return base


def _operando_fraccion(corriente: List[list], a: float, b: float, umbral: float = UMBRAL_OPERANDO) -> Optional[float]:
    """Fracción del intervalo [a, b] con la corriente sobre el umbral (valor vigente = último punto)."""
    if not corriente or b <= a:
        return None
    total = 0.0
    on = 0.0
    prev_t, prev_v = None, None
    for t, v in corriente:
        if prev_t is not None:
            s, e = max(prev_t, a), min(t, b)
            if e > s:
                total += e - s
                if prev_v is not None and prev_v > umbral:
                    on += e - s
        prev_t, prev_v = t, v
        if t >= b:
            break
    if prev_t is not None and prev_t < b:
        s = max(prev_t, a)
        total += b - s
        if prev_v is not None and prev_v > umbral:
            on += b - s
    return on / total if total else None


UMBRAL_DETENIDO = 5           # A: bajo esto el chancador está detenido


def _detenido_fn(corriente: Optional[List[list]]):
    """Devuelve f(t) -> True si el último valor válido de corriente antes de t indica detención."""
    if not corriente:
        return lambda t: False
    ts, vs, ult = [], [], None
    for t, v in corriente:
        if v is not None:
            ult = v
        ts.append(t); vs.append(ult)

    def f(t):
        i = bisect_right(ts, t) - 1
        return i >= 0 and vs[i] is not None and vs[i] <= UMBRAL_DETENIDO
    return f


def _fin_operacion(corriente: Optional[List[list]], ref_fin: float) -> float:
    """ref_fin si el equipo sigue operando (o no se conoce su motor); si está detenido, el instante
    en que se detuvo (primer punto de la última racha con corriente <= UMBRAL_DETENIDO)."""
    if not corriente:
        return ref_fin
    validos = [(t, v) for t, v in corriente if v is not None]
    if not validos or validos[-1][1] > UMBRAL_DETENIDO:
        return ref_fin
    parada = validos[-1][0]
    for t, v in reversed(validos):
        if v > UMBRAL_DETENIDO:
            break
        parada = t
    return min(parada, ref_fin)


def _solo_operando(puntos: List[list], corriente: Optional[List[list]], margen: float = 0) -> List[list]:
    """Quita los puntos tomados con el equipo detenido (corriente <= UMBRAL_DETENIDO). Con `margen`
    (s) también los primeros segundos tras cada partida y los puntos anteriores al primer dato de
    corriente (no se sabe si el equipo andaba)."""
    if not corriente or not puntos:
        return puntos
    detenido = _detenido_fn(corriente)
    if not margen:
        return [p for p in puntos if not detenido(p[0])]
    t_corr = next((t for t, v in corriente if v is not None), None)
    if t_corr is None:
        return puntos
    # Partidas: paso de detenido a operando
    partidas, prev = [], None
    for t, v in corriente:
        if v is None:
            continue
        if prev is not None and prev <= UMBRAL_DETENIDO < v:
            partidas.append(t)
        prev = v
    out = []
    for p in puntos:
        t = p[0]
        if t < t_corr or detenido(t):
            continue
        k = bisect_right(partidas, t) - 1
        if k >= 0 and t - partidas[k] < margen:
            continue
        out.append(p)
    return out


# Harneros: vibración y temperatura se acomodan en los primeros minutos tras la partida (de ~0 al
# nivel de operación, del aceite frío al tibio). Esos minutos no se evalúan como problema de señal.
MARGEN_PARTIDA_HARNERO = 300
_RE_HARNERO_VIT_TIT = re.compile(r"^S14[05]_?SN\d{3}[:_](VIT|TIT|TT)")


def _margen_partida(tag: str) -> float:
    return MARGEN_PARTIDA_HARNERO if _RE_HARNERO_VIT_TIT.match(tag.upper()) else 0


def _valor_en(puntos: List[list], t: float):
    """Último valor válido a la fecha t."""
    v = None
    for pt, pv in puntos:
        if pt > t:
            break
        if pv is not None:
            v = pv
    return v


BAJA_CORRIENTE_FRAC = 0.7     # la corriente bajó si cae bajo 70 % de su mediana de la media hora previa
BAJA_CORRIENTE_SEG = 180      # ventana alrededor del pico en que se busca la baja de corriente


def _corriente_baja(corriente: List[list], t: float) -> bool:
    """True si la corriente del motor bajó cerca del instante t respecto de su nivel normal previo."""
    previa = [v for tc, v in corriente if v is not None and t - 1800 <= tc < t - BAJA_CORRIENTE_SEG and v > UMBRAL_DETENIDO]
    cerca = [v for tc, v in corriente if v is not None and abs(tc - t) <= BAJA_CORRIENTE_SEG]
    if not cerca:
        # señal guardada solo al cambiar: vale el último valor antes de t
        antes = [v for tc, v in corriente if v is not None and tc <= t]
        cerca = antes[-1:]
    if not previa or not cerca:
        return False
    return min(cerca) < BAJA_CORRIENTE_FRAC * median(previa)


def evaluar_tag(tag: str, puntos: List[list], lim: dict, corriente: Optional[List[list]],
                ref_fin: float, umbral: float = UMBRAL_OPERANDO) -> List[dict]:
    """Devuelve la lista de problemas de una señal. `ref_fin`: instante más reciente entre todas las señales."""
    probs: List[dict] = []
    # Con el equipo detenido (motor sin corriente) los problemas de señal no son relevantes:
    # el equipo puede estar intervenido o desconectado. Se evalúan solo los puntos en operación.
    puntos = _solo_operando(puntos, corriente, _margen_partida(tag))
    if not puntos:
        return probs
    validos = [(t, v) for t, v in puntos if v is not None]
    activo_desde = ref_fin - 3600   # un problema es "activo" si ocurrió en la última hora

    def add(regla, nivel, detalle, desde, hasta, limite=None):
        probs.append(dict(regla=regla, nivel=nivel, detalle=detalle, desde=_fmt(desde), hasta=_fmt(hasta),
                          activo=hasta >= activo_desde, limite=limite))

    # 2. Bad Input / DETENIDO. En digitales (solo se activan en falla) y equipos de respaldo
    # estar DETENIDO es lo normal, así que no se marca. Tampoco cuentan los Bad Input con el
    # chancador detenido (corriente en 0): en cada detención PI registra 0 y luego Bad Input.
    detenido = _detenido_fn(corriente)
    malos_pts = [p for p in puntos if p[1] is None and not detenido(p[0])]
    malos = len(malos_pts)
    if malos and lim.get("tipo") != "digital" and not lim.get("respaldo"):
        pct = 100 * malos / len(puntos)
        ult_h = [p for p in puntos if p[0] >= activo_desde]
        pct_h = 100 * sum(1 for p in malos_pts if p[0] >= activo_desde) / len(ult_h) if ult_h else 0
        nivel = "crit" if pct_h >= BAD_PCT_CRIT else "warn"
        if pct >= BAD_PCT_WARN or pct_h >= BAD_PCT_WARN:
            ultimos_malos = [p[0] for p in malos_pts]
            add("bad", nivel, f"{pct:.0f}% de datos Bad Input/DETENIDO en 12 h ({pct_h:.0f}% en la última hora)",
                ultimos_malos[0], ultimos_malos[-1],
                f"< {BAD_PCT_WARN:g} % Bad (crítico ≥ {BAD_PCT_CRIT:g} % en la última hora)")

    if lim.get("tipo") == "digital" or not validos:
        return probs

    rmin, rmax = _num(lim.get("rango_min")), _num(lim.get("rango_max"))

    # 3. Negativos / fuera de rango
    neg = [(t, v) for t, v in validos if v < 0 and (rmin is None or v < rmin)]
    if neg:
        add("rango", "crit", f"{len(neg)} valores negativos (mín {min(v for _, v in neg):.2f})", neg[0][0], neg[-1][0], "≥ 0")
    fuera = [(t, v) for t, v in validos if (rmin is not None and v < rmin and v >= 0) or (rmax is not None and v > rmax)]
    if fuera:
        add("rango", "warn", f"{len(fuera)} valores fuera del rango {rmin}–{rmax}", fuera[0][0], fuera[-1][0], f"{rmin:g} – {rmax:g}" if rmin is not None and rmax is not None else (f"≤ {rmax:g}" if rmax is not None else f"≥ {rmin:g}"))

    # 4. Saturación: pegado en el máximo de la señal en 12 h, cuando ese máximo es plano y largo
    vmax = max(v for _, v in validos)
    span = (rmax - rmin) if (rmax is not None and rmin is not None) else (vmax - min(v for _, v in validos)) or 1
    en_tope = [(t, v) for t, v in validos if (rmax is not None and v >= rmax - 0.005 * span)]
    if en_tope:
        # duración total pegada en el tope
        dur = 0.0
        for i, (t, v) in enumerate(puntos):
            if v is not None and rmax is not None and v >= rmax - 0.005 * span:
                t_sig = puntos[i + 1][0] if i + 1 < len(puntos) else t
                dur += t_sig - t
        if dur >= 60:
            add("saturacion", "crit", f"señal pegada en el tope del instrumento ({rmax}) por {dur/60:.0f} min",
                en_tope[0][0], en_tope[-1][0], f"< {rmax:g} (tope del instrumento)")

    # 1. Señal fija (con el equipo operando)
    if lim.get("detectar_fija") is False:
        validos_fija = []
    else:
        validos_fija = validos
    tol = float(lim.get("tol_fija") or 0.05)
    fija_seg = float(lim.get("fija_min") or 60) * 60
    tramos = []
    # El último tramo fijo termina al final de los datos, o cuando se detuvo el equipo si está
    # detenido ahora: un valor que no cambia con el equipo parado no es falla, y si no se corta
    # ahí el problema aparecería como «activo» horas después de la última operación.
    fin_fija = _fin_operacion(corriente, ref_fin)
    ancla_t, ancla_v = validos_fija[0] if validos_fija else (fin_fija, None)
    for t, v in (validos_fija[1:] + [(max(fin_fija, validos_fija[-1][0]), None)] if validos_fija else []):
        if v is None or abs(v - ancla_v) > tol:
            fin = t
            if fin - ancla_t >= fija_seg:
                tramos.append((ancla_t, fin, ancla_v))
            if v is not None:
                ancla_t, ancla_v = t, v
    for a, b, v in tramos:
        if rmax is not None and v >= rmax - 0.005 * span:
            continue   # ya informado como saturación
        es_corr = _es_corriente(tag)
        # También en la corriente: los puntos en 0 (detenido) se quitaron antes, así que un valor
        # antes y otro después de una detención parecerían una señal fija durante la detención
        frac = _operando_fraccion(corriente, a, b, umbral) if corriente else None
        sin_senal = es_corr and v <= umbral and lim.get("cero_es_falla")
        if es_corr and v <= umbral and not sin_senal:
            continue   # corriente en 0 = equipo detenido, no es falla
        # Solo cuenta el tiempo con el equipo operando: si estuvo detenido parte del tramo,
        # la señal debe seguir fija al menos `fija_min` minutos con el equipo en marcha
        op_seg = (b - a) * frac if frac is not None else (b - a)
        if op_seg < fija_seg:
            continue   # detenido la mayor parte del tramo: es normal que no cambie
        extra = f" ({op_seg/60:.0f} min con el equipo operando)" if frac is not None and frac < 0.95 else ""
        if sin_senal:
            add("fija", "crit", f"corriente en {v:.2f} por {(b - a)/60:.0f} min con el tripper operando (otros boguies o carga en C150APIL:WIT){extra}: "
                "sin señal o boguie detenido", a, b, f"> {umbral:g} con el tripper operando")
            # Los demás boguies sí traen datos: no es una pérdida de PI aunque otras señales de la
            # planta queden fijas en el mismo tramo (12 h completas)
            probs[-1]["no_perdida_pi"] = True
            continue
        add("fija", "crit", f"señal fija en {v:.2f} por {(b - a)/60:.0f} min{extra}", a, b,
            f"variar > {tol:g} en {fija_seg/60:.0f} min")

    # 5. Picos: cambio imposible por minuto y/o Hampel
    max_cambio = _num(lim.get("max_cambio_min"))
    bruscos = []
    if max_cambio:
        for (t1, v1), (t2, v2) in zip(validos, validos[1:]):
            dt_min = max((t2 - t1) / 60, 1 / 60)
            if dt_min <= 5 and abs(v2 - v1) / dt_min > max_cambio and abs(v2 - v1) > 0.5 * max_cambio:
                bruscos.append((t2, abs(v2 - v1), t2 - t1))
    if bruscos:
        peor = max(bruscos, key=lambda b: b[1])
        add("cambio_brusco", "warn",
            f"{len(bruscos)} cambios más rápidos que lo físicamente posible (peor: {peor[1]:.1f} en {peor[2]:.0f} s; límite {max_cambio}/min)",
            bruscos[0][0], bruscos[-1][0], f"≤ {max_cambio:g} por min")
    picos = []
    if lim.get("detectar_picos", True) and len(validos) >= 7:
        k = 3
        vals = [v for _, v in validos]
        umbral_abs = 0.10 * span
        for i in range(k, len(vals) - k):
            ventana = vals[i - k:i] + vals[i + 1:i + k + 1]
            med = median(ventana)
            mad = median(abs(x - med) for x in ventana) * 1.4826
            if abs(vals[i] - med) > max(4 * mad, umbral_abs):
                picos.append((validos[i][0], vals[i], med))
    # 6. Oscilación entre extremos: saltos > 40% del rango, contados por hora
    #    Solo en temperaturas (detectar_oscilacion): en vibración, corriente, presión, etc. no aplica
    if lim.get("detectar_oscilacion") and len(validos) > 2:
        saltos = [t2 for (t1, v1), (t2, v2) in zip(validos, validos[1:]) if abs(v2 - v1) > 0.4 * span]
        por_hora: Dict[int, int] = {}
        for t in saltos:
            por_hora[int(t // 3600)] = por_hora.get(int(t // 3600), 0) + 1
        malas = [h for h, c in por_hora.items() if c >= SALTOS_OSC_HORA]
        if malas:
            add("oscilacion", "crit", f"señal oscilando entre extremos ({max(por_hora.values())} saltos grandes en una hora)",
                min(malas) * 3600, (max(malas) + 1) * 3600,
                f"< {SALTOS_OSC_HORA} saltos de > 40 % del rango por hora")
    # Presión de entrada de aceite de chancadores: sube de golpe cuando baja la corriente del motor
    # (chancador en vacío o descargando). Esos picos son normales y no se cuentan.
    if picos and lim.get("picos_con_baja_corriente") is False and corriente:
        picos = [pk for pk in picos if not _corriente_baja(corriente, pk[0])]
    if picos and not any(p["regla"] == "oscilacion" for p in probs):
        picos.sort()
        peor = max(picos, key=lambda p: abs(p[1] - p[2]))
        add("picos", "warn", f"{len(picos)} picos anómalos (peor: {peor[1]:.1f} cuando lo normal era {peor[2]:.1f})",
            picos[0][0], picos[-1][0], f"desvío < {0.10 * span:.1f} de la mediana local")

    return probs


def evaluar_par(tag: str, puntos: List[list], par_tag: str, par_puntos: List[list], tol: float,
                ref_fin: Optional[float] = None) -> Optional[dict]:
    """7. Compara dos sensores redundantes minuto a minuto durante la última hora común."""
    if not puntos or not par_puntos:
        return None
    fin = min(puntos[-1][0], par_puntos[-1][0])
    ini = max(puntos[0][0], par_puntos[0][0], fin - 3600)
    if fin - ini < 600:
        return None
    difs = []
    t = ini
    while t <= fin:
        a, b = _valor_en(puntos, t), _valor_en(par_puntos, t)
        if a is not None and b is not None:
            difs.append(abs(a - b))
        t += 60
    if len(difs) < 10:
        return None
    d = median(difs)
    if d > tol:
        return dict(regla="par", nivel="warn",
                    detalle=f"difiere {d:.1f} de su par {par_tag.split(':')[-1]} (tolerancia {tol})",
                    desde=_fmt(ini), hasta=_fmt(fin), activo=ref_fin is None or fin >= ref_fin - 3600,
                    limite=f"± {tol:g} de su par")
    return None


REGLAS_PROPIAS = ("fija", "saturacion", "bad", "rango", "oscilacion")

# Boguies del tripper: todos llevan el mismo carro, así que cada uno anda cerca de la mediana de los
# demás (semana 06-12-2026: ±3 % habitual, máx. ±10 %). Uno que se aparta más que esto, en la mediana de la
# última hora con el tripper operando, tiene un comportamiento fuera de lo habitual.
BOGUIE_TOL_PCT = 10.0
# Pesómetro que confirma que el tripper 160-TB-002 opera: sobre esto (t/h) hay carga pasando
TAG_PESOMETRO_TRIPPER = "C150APIL:WIT"
WIT_TRIPPER_ON = 300.0


def _ultimo_valido_fn(puntos: List[list]):
    """f(t) = último valor válido a la fecha t (con bisect: para muchas consultas sobre la misma serie)."""
    validos = [(t, v) for t, v in puntos if v is not None]
    ts = [t for t, _ in validos]

    def f(t):
        i = bisect_right(ts, t) - 1
        return validos[i][1] if i >= 0 else None
    return f


def evaluar_boguie(tag: str, puntos: List[list], hermanos: Dict[str, list], umbral: float,
                   ref_fin: float, tol: float = BOGUIE_TOL_PCT) -> Optional[dict]:
    """Boguie que se aparta de la mediana de los demás boguies operando, minuto a minuto en la última hora."""
    if not puntos or not hermanos:
        return None
    propio = _ultimo_valido_fn(puntos)
    otros = [_ultimo_valido_fn(p) for p in hermanos.values() if p]
    fin = min(ref_fin, puntos[-1][0])
    difs = []
    t = max(puntos[0][0], fin - 3600)
    while t <= fin:
        a = propio(t)
        vs = [v for v in (f(t) for f in otros) if v is not None and v > umbral]
        if a is not None and a > umbral and len(vs) >= 3:
            difs.append(a - median(vs))
        t += 60
    if len(difs) < 10:
        return None
    d = median(difs)
    if abs(d) <= tol:
        return None
    return dict(regla="par", nivel="warn",
                detalle=f"{'sobre' if d > 0 else 'bajo'} la mediana de los demás boguies por {abs(d):.1f} % en la última hora "
                        "(fuera de lo habitual: los boguies llevan la misma carga)",
                # activo: es el estado de los últimos datos del boguie (si los archivos se atrasan, eso lo
                # informa «sin datos»; antes quedaba como resuelto apenas otras señales llegaban más nuevas)
                desde=_fmt(fin - 3600), hasta=_fmt(fin), activo=True, limite=f"± {tol:g} % de la mediana de los demás")


def _par_con_falla_propia(par: str, por_tag: dict, tabla_limites, corriente, ref_fin) -> bool:
    """True si el sensor pareja ya tiene un problema propio: entonces la diferencia es culpa suya
    y no se marca en este sensor (ej. TIT015B difiere porque TIT015A está fija)."""
    puntos = por_tag[par].get("puntos") or []
    probs = evaluar_tag(par, puntos, limites_para(par, tabla_limites), corriente, ref_fin)
    return any(p["regla"] in REGLAS_PROPIAS for p in probs)


# Línea a la que pertenece cada equipo. Si el equipo no tiene corriente propia (o aún no hay datos
# de ella), se mira la línea: con la línea detenida el equipo también lo está, y sus señales
# (aunque estén en Bad Input) no son un problema de señal. La corriente propia en Bad Input
# se toma como equipo detenido.
#   130-CV-002/003/004 -> harnero y chancador secundario de las líneas 1, 2 y 3
#   140-CV-006/007/008 -> harneros y chancadores terciarios (CV006: SN005-006 y CR006-007, ...)
#   147-CV-013/014/015 -> tambores 150-AD-001/002/003
LINEA_DE = {
    "S140SN1": "130CV2", "S140CR2": "130CV2",
    "S140SN2": "130CV3", "S140CR3": "130CV3",
    "S140SN3": "130CV4", "S140CR4": "130CV4",
    "S145SN5": "140CV6", "S145SN6": "140CV6", "S145CR6": "140CV6", "S145CR7": "140CV6",
    "S145SN7": "140CV7", "S145SN8": "140CV7", "S145CR8": "140CV7", "S145CR9": "140CV7",
    "S145SN9": "140CV8", "S145SN10": "140CV8", "S145CR10": "140CV8", "S145CR11": "140CV8",
    "150AD001": "147CV13", "150AD002": "147CV14", "150AD003": "147CV15",
}
# Señales que dicen si la correa (o lo que la alimenta) está andando, en orden de preferencia:
# corriente del motor ("corr", sobre UMBRAL_DETENIDO) o pesómetro ("wit", sobre UMBRAL_LINEA_TPH).
# Sin corriente reciente, las 130-CV-003/004 usan su pesómetro y las 140-CV-006/007/008 la línea que las alimenta.
INDICADORES_LINEA = {
    "130CV2": [("S130CV002:II", "corr"), ("C130CV002:WIT076", "wit")],
    "130CV3": [("S130CV003:CV003_II", "corr"), ("S130CV003:WIT026", "wit")],
    "130CV4": [("S130:CV004_II", "corr"), ("S140CV004:WIT126", "wit")],
    "140CV6": [("S140CV006:II", "corr"), ("S130CV002:II", "corr"), ("C130CV002:WIT076", "wit")],
    "140CV7": [("S140CV007:II", "corr"), ("S130CV003:WIT026", "wit")],
    "140CV8": [("S140:CV008_II", "corr"), ("S140CV004:WIT126", "wit")],
    "147CV13": [("S147CV013:II", "corr"), ("C147CV013:WIT217", "wit")],
    "147CV14": [("S147CV014:II", "corr"), ("C147CV014:WIT267", "wit")],
    "147CV15": [("S147:CV015_AI", "corr"), ("C147CV015:WIT317", "wit")],
}
UMBRAL_LINEA_TPH = 100        # t/h: bajo esto la correa va sin carga (línea detenida)
VIGENCIA_LINEA = 20 * 60      # s: un valor de la correa vale hasta 20 min (PI registra por cambio)


def _ultimo_valido(puntos: List[list]):
    """f(t) -> último valor válido (no Bad Input) de los puntos hasta t, con su instante."""
    ts, vs = [], []
    for t, v in puntos:
        if v is not None:
            ts.append(t); vs.append(v)

    def f(t):
        i = bisect_right(ts, t) - 1
        return (ts[i], vs[i]) if i >= 0 else (None, None)
    return f


def _linea_parada_fn(linea: str, por_tag: dict):
    """f(t) -> True (detenida), False (andando) o None (sin información) para la línea."""
    fuentes = []
    for tag, tipo in INDICADORES_LINEA.get(linea, []):
        pts = (por_tag.get(tag.upper()) or {}).get("puntos") or []
        if pts:
            fuentes.append((_ultimo_valido(pts), UMBRAL_DETENIDO if tipo == "corr" else UMBRAL_LINEA_TPH))

    def f(t):
        for ult, umbral in fuentes:
            tv, v = ult(t)
            if tv is not None and t - tv <= VIGENCIA_LINEA:
                return v <= umbral
        return None
    return f


def _corriente_efectiva(propia: List[list], linea_parada, tiempos: List[float]) -> List[list]:
    """Corriente del equipo completada con el estado de su línea.

    - Con valor propio válido: se usa tal cual (el equipo manda).
    - Corriente propia en Bad Input: 0 (detenido). Es muy raro que el motor dé Bad Input andando.
    - Sin corriente propia: según la línea; detenida -> 0, andando -> 100 (se evalúan sus señales).
    """
    if not tiempos:
        return propia
    raw_t = [p[0] for p in propia]
    raw_v = [p[1] for p in propia]
    out = []
    for t in tiempos:
        i = bisect_right(raw_t, t) - 1
        if i >= 0:
            v = raw_v[i]
            out.append([t, 0 if v is None else v])
            continue
        parada = linea_parada(t)
        out.append([t, 0 if parada else (100 if parada is False else None)])
    return out


# Harneros detenidos según la vibración de sus cajas. PI guarda la corriente solo al cambiar y su archivo
# puede llegar después que los de vibración y temperatura: con la corriente atrasada, el harnero recién
# detenido parece andando y sus señales (vibración en ~0, cajas calentándose por chapoteo) daban problemas
# de señal y alarmas en cada detención. Si casi todas las cajas vibran en ~0, el harnero está detenido
# aunque la corriente todavía no lo muestre. El motor (última letra) no cuenta: vibra poco aun andando.
VIB_DETENIDO = 0.5            # gE3: bajo esto la caja no vibra
VIB_DETENIDO_FRAC = 0.75      # fracción de cajas bajo VIB_DETENIDO para dar el harnero por detenido
VIB_DETENIDO_MIN = 3          # cajas con dato necesarias para decidir
_RE_CAJA_SEC = re.compile(r"^VIT\d+[A-F]$")   # secundarios (140): cajas A-F, motor G
_RE_CAJA_TER = re.compile(r"^VIT\d+[A-D]$")   # terciarios (145): cajas A-D, motor E


@lru_cache(maxsize=16384)   # depende solo del nombre del tag; se llama miles de veces por subida
def es_vib_caja_harnero(tag: str) -> bool:
    ph = _partes_harnero(tag)
    if not ph or "SN" not in ph[0]:
        return False
    return bool((_RE_CAJA_SEC if ph[0].startswith("S140") else _RE_CAJA_TER).match(ph[1]))


def _harnero_detenido_vib_fn(series: List[List[list]]):
    """f(t) -> True (detenido), False (andando) o None (sin datos suficientes), según el último valor
    válido de cada caja hasta t."""
    ults = [_ultimo_valido(pts) for pts in series if pts]

    def f(t):
        vals = [v for tv, v in (u(t) for u in ults) if tv is not None]
        if len(vals) < VIB_DETENIDO_MIN:
            return None
        return sum(1 for v in vals if v < VIB_DETENIDO) / len(vals) >= VIB_DETENIDO_FRAC
    return f


def con_parada_por_vibracion(corriente: Optional[List[list]], series_cajas: List[List[list]]) -> Optional[List[list]]:
    """Corriente del harnero con 0 en los instantes en que sus cajas indican que está detenido."""
    series_cajas = [s for s in series_cajas if s]
    if len(series_cajas) < VIB_DETENIDO_MIN:
        return corriente
    det = _harnero_detenido_vib_fn(series_cajas)
    corriente = corriente or []
    raw_t = [p[0] for p in corriente]
    tiempos = set(raw_t)
    for s in series_cajas:
        tiempos.update(p[0] for p in s)
    out = []
    for t in sorted(tiempos):
        if det(t):
            out.append([t, 0])
            continue
        i = bisect_right(raw_t, t) - 1
        out.append([t, corriente[i][1] if i >= 0 else None])
    return out


def evaluar_todo(filas_crudos: List[dict], tabla_limites: Optional[Dict[str, dict]] = None,
                 ahora_utc: Optional[datetime] = None) -> dict:
    ahora_utc = ahora_utc or datetime.now(timezone.utc)
    por_tag = {(f.get("tag") or "").upper(): f for f in filas_crudos}
    ref_fin = max((f["puntos"][-1][0] for f in filas_crudos if f.get("puntos")), default=0)
    # Corriente de cada equipo: el chancador usa II; cada harnero su propia II o AI
    corrientes = {"PRIMARIO": por_tag.get(TAG_CORRIENTE, {}).get("puntos") or []}
    for t, f in por_tag.items():
        if _es_corriente(t) and _equipo(t) != "PRIMARIO" and not _es_boguie(t):
            corrientes[_equipo(t)] = f.get("puntos") or []
    # Tripper: anda si anda cualquiera de sus boguies (antes quedaba la corriente del último boguie
    # en orden alfabético, y uno sin señal podía dejar todo el equipo como «detenido»)
    boguies: Dict[str, Dict[str, list]] = {}
    for t, f in por_tag.items():
        if _es_boguie(t):
            boguies.setdefault(_equipo(t), {})[t] = f.get("puntos") or []
    # Pesómetro del apilador (C150APIL:WIT): con carga pasando, el tripper está operando aunque sus
    # boguies no muestren corriente (Gustavo, 12-12-2026). Se suma como una «corriente» más: 100 con
    # carga, 0 sin carga.
    wit = (por_tag.get(TAG_PESOMETRO_TRIPPER) or {}).get("puntos") or []
    wit_on = [[t, None if v is None else (100.0 if v > WIT_TRIPPER_ON else 0.0)] for t, v in wit]
    for eq, bs in boguies.items():
        corrientes[eq] = _max_paso(list(bs.values()) + [wit_on])
    hermanos = {}

    def _corr_hermanos(t):
        if t not in hermanos:
            eq = _equipo(t)
            hermanos[t] = _max_paso([p for tg, p in boguies[eq].items() if tg != t] + [wit_on])
        return hermanos[t]

    # Equipos con línea: su corriente se completa con el estado de la correa que los alimenta
    efectivas = {}

    cajas = {}
    for tg, f in por_tag.items():
        if es_vib_caja_harnero(tg):
            cajas.setdefault(_equipo(tg), []).append(f.get("puntos") or [])
    con_vib = {}

    def corr_de(t):
        eq = _equipo(t)
        if _es_boguie(t) and (len(boguies.get(eq, {})) > 1 or wit_on):
            return _corr_hermanos(t.upper())   # cada boguie se juzga con los demás andando
        if eq in cajas:
            if eq not in con_vib:
                con_vib[eq] = con_parada_por_vibracion(_corr_linea(t), cajas[eq])
            return con_vib[eq]
        return _corr_linea(t)

    def _corr_linea(t):
        eq = _equipo(t)
        linea = LINEA_DE.get(eq)
        if not linea:
            propia = corrientes.get(eq) or []
            # Corriente del motor en Bad Input = equipo detenido
            return [[t, 0 if v is None else v] for t, v in propia]
        if eq not in efectivas:
            propia = corrientes.get(eq) or []
            parada = _linea_parada_fn(linea, por_tag)
            tiempos = set(p[0] for p in propia)
            for tag_ind, _ in INDICADORES_LINEA.get(linea, []):
                tiempos.update(p[0] for p in (por_tag.get(tag_ind.upper()) or {}).get("puntos") or [])
            # también los instantes de las señales del propio equipo, para cubrir cada punto evaluado
            for tg, f in por_tag.items():
                if _equipo(tg) == eq:
                    tiempos.update(p[0] for p in f.get("puntos") or [])
            efectivas[eq] = _corriente_efectiva(propia, parada, sorted(tiempos))
        return efectivas[eq]

    def umbral_de(t):
        return UMBRAL_OPERANDO if _equipo(t) == "PRIMARIO" else UMBRAL_OPERANDO_HARNERO
    salida, por_senal = [], []
    tags = sorted(set(LIMITES_DEFECTO) | set(por_tag))
    for tag in tags:
        lim = limites_para(tag, tabla_limites)
        if lim.get("activo") is False:
            continue
        fila = por_tag.get(tag)
        probs: List[dict] = []
        if not fila:
            probs.append(dict(regla="sin_datos", nivel="crit", detalle="no hay datos de esta señal",
                              desde=None, hasta=None, activo=True, limite=None))
        else:
            puntos = fila.get("puntos") or []
            probs = evaluar_tag(tag, puntos, lim, corr_de(tag), ref_fin, umbral_de(tag))
            n_uph = _uph_chancador(tag)
            if n_uph:
                ts = _tag_setting(n_uph, por_tag)
                probs += evaluar_uph(puntos, (por_tag.get(ts) or {}).get("puntos") or [] if ts else [], ref_fin)
            # 8. Sin datos nuevos: el archivo no se sube hace rato
            subido = fila.get("subido_en")
            if subido:
                try:
                    s = datetime.fromisoformat(str(subido).replace("Z", "+00:00"))
                    if s.tzinfo is None:
                        s = s.replace(tzinfo=timezone.utc)
                    minutos = (ahora_utc - s).total_seconds() / 60
                    if minutos > SIN_DATOS_MIN:
                        probs.append(dict(regla="sin_datos", nivel="crit",
                                          detalle=f"sin archivo nuevo hace {minutos:.0f} min",
                                          desde=None, hasta=None, activo=True,
                                          limite=f"archivo nuevo cada ≤ {SIN_DATOS_MIN} min"))
                except ValueError:
                    pass
            par = lim.get("par")
            propia = any(p["regla"] in REGLAS_PROPIAS for p in probs)   # su propia falla ya explica la diferencia
            if _es_boguie(tag) and not propia and len(boguies.get(_equipo(tag), {})) > 3:
                pb = evaluar_boguie(tag, puntos, {t: p for t, p in boguies[_equipo(tag)].items() if t != tag},
                                    umbral_de(tag), ref_fin)
                if pb:
                    probs.append(pb)
            if par and not propia and por_tag.get(par.upper()) and not _par_con_falla_propia(par.upper(), por_tag, tabla_limites, corr_de(par), ref_fin):
                p = evaluar_par(tag, _solo_operando(puntos, corr_de(tag)), par,
                                _solo_operando(por_tag[par.upper()].get("puntos") or [], corr_de(par)),
                                float(lim.get("tol_par") or 5), ref_fin)
                if p:
                    probs.append(p)
        por_senal.append((tag, fila, probs))
    _marcar_perdida_pi([pr for _, _, pr in por_senal])
    for tag, fila, probs in por_senal:
        activos = [p for p in probs if p["activo"]]
        # crit/warn: problema en la última hora; hist: hubo problemas en las 12 h pero no ahora
        estado = "crit" if any(p["nivel"] == "crit" for p in activos) else ("warn" if activos else ("hist" if probs else "ok"))
        # Último valor conocido de la señal (hora de planta, igual que los problemas)
        ultimo = None
        for t_, v_ in reversed((fila or {}).get("puntos") or []):
            if v_ is not None:
                ultimo = dict(t=(datetime(1970, 1, 1) + timedelta(seconds=t_)).isoformat(), v=v_)
                break
        salida.append(dict(tag=tag, estado=estado, problemas=probs, subido_en=(fila or {}).get("subido_en"), ultimo=ultimo))
    return dict(generado=ahora_utc.isoformat(), senales=salida)


# Pérdida de señal en PI: cuando PI deja de recibir datos de muchos sensores a la vez, todos
# quedan planos en el mismo tramo. Eso no es una falla de cada sensor sino un problema de datos.
PERDIDA_PI_MIN_SENALES = 8     # señales fijas en el mismo tramo para considerarlo pérdida de PI
PERDIDA_PI_TOL_SEG = 10 * 60   # tolerancia en el inicio y el fin del tramo


def _seg(s: str) -> float:
    return (datetime.fromisoformat(s) - datetime(1970, 1, 1)).total_seconds()


def _marcar_perdida_pi(listas: List[List[dict]]) -> None:
    fijas = [p for probs in listas for p in probs if p.get("regla") == "fija" and p.get("desde") and p.get("hasta")
             and not p.get("no_perdida_pi")]
    tramos = [(_seg(p["desde"]), _seg(p["hasta"])) for p in fijas]
    for p, (a, b) in zip(fijas, tramos):
        juntas = sum(1 for a2, b2 in tramos if abs(a2 - a) <= PERDIDA_PI_TOL_SEG and abs(b2 - b) <= PERDIDA_PI_TOL_SEG)
        if juntas >= PERDIDA_PI_MIN_SENALES:
            p["regla"] = "perdida_pi"
            p["nivel"] = "warn"
            p["detalle"] = f"{p['detalle']} — {juntas} señales quedaron fijas en el mismo tramo"


# ===== Motor de cada sensor (para los promedios horarios en operación) =====
def corriente_del_equipo(tag: str, tags_disponibles) -> Optional[str]:
    """Tag de la corriente del motor del equipo del sensor (la misma que usa el detector)."""
    eq = _equipo(tag)
    if eq == "PRIMARIO":
        return TAG_CORRIENTE
    cands = sorted(t for t in tags_disponibles if _equipo(t) == eq and _es_corriente(t))
    # si hay varias (motores M1/M2), primero la que termina en :II
    cands.sort(key=lambda t: (not t.upper().endswith(":II"), t))
    return cands[0] if cands else None


def motor_de(tag: str, tags_disponibles, obtener) -> Optional[List[list]]:
    """Corriente efectiva del motor del equipo del sensor: [[seg, valor], ...] con Bad Input = 0 y,
    si el equipo no tiene corriente propia, el estado de la línea que lo alimenta (detenida = 0).
    obtener(tag) -> puntos crudos de ese tag (o []). None si no hay cómo saber si opera."""
    eq = _equipo(tag)
    cajas = [t for t in tags_disponibles if es_vib_caja_harnero(t) and _equipo(t) == eq]
    base = _motor_linea(tag, tags_disponibles, obtener)
    if len(cajas) >= VIB_DETENIDO_MIN:
        return con_parada_por_vibracion(base, [obtener(t) or [] for t in cajas]) or None
    return base


def _motor_linea(tag: str, tags_disponibles, obtener) -> Optional[List[list]]:
    eq = _equipo(tag)
    corr = corriente_del_equipo(tag, tags_disponibles)
    propia = (obtener(corr) or []) if corr else []
    linea = LINEA_DE.get(eq)
    if not linea:
        return [[t, 0 if v is None else v] for t, v in propia] or None
    por_tag = {t.upper(): {"puntos": obtener(t) or []} for t, _ in INDICADORES_LINEA.get(linea, [])}
    tiempos = set(p[0] for p in propia)
    for f in por_tag.values():
        tiempos.update(p[0] for p in f["puntos"])
    if not tiempos:
        return None
    return _corriente_efectiva(propia, _linea_parada_fn(linea, por_tag), sorted(tiempos))
