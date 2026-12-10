"""
Procesador de archivos TXT de PI ProcessBook
Replica el resumen horario de la hoja DATOS TURNO del Excel Primario.xlsm
Incluye fecha y cálculo de tiempos.
"""
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional
from collections import defaultdict
from bisect import bisect_right

# Señales digitales que solo se activan en caso de falla (normalmente DETENIDO).
DIGITALES_FALLA = {"S110CR001041:RUN", "S110CR001041:RUN_BBA", "S110CR001:LAL016"}

# Ripios (área 220): estados digitales de texto -> 1/0 (ej. RUN = FUNCIONANDO / DETENIDO,
# alarmas = TRUE / FALSE). En Ripios DETENIDO es un estado válido (0), no un dato malo.
PREFIJOS_RIPIOS = ("S220", "RC05", "220RC01")
ESTADOS_1 = {"FUNCIONANDO", "TRUE", "ON", "ACTIVO", "ACTIVADO", "ALARMA", "MARCHA"}
ESTADOS_0 = {"DETENIDO", "FALSE", "OFF", "INACTIVO", "NORMAL", "PARADO"}


def es_ripios(tag: str) -> bool:
    return tag.upper().startswith(PREFIJOS_RIPIOS)


# Estados digitales del resto de la planta (correas, chancadores, tambores): funcionando, atollo,
# pull cord, corte de correa, en vacío, nivel alto, ventiladores. Vienen como texto igual que en Ripios.
_RE_DIGITAL_PLANTA = re.compile(r"RUN|LSHH|HSS|XA\d|EMPTY|LHWIT|VENT\d|LAL|PSH|TSH")


def convierte_estados(tag: str) -> bool:
    t = tag.upper()
    if es_ripios(t):
        return True
    return t not in DIGITALES_FALLA and not t.startswith(("S110", "C120")) and bool(_RE_DIGITAL_PLANTA.search(t))


# Corriente de motores de Ripios (rotopala y correas, en %): eventos sobre 100 %, arranques,
# detenciones y máximos con / sin partida. Umbrales de vacío y carga por equipo:
# rotopala vacío <= 32 %, con carga >= 40 %; correas: vacío hasta el valor indicado y con
# carga sobre él (Gustavo, 01-12-2026).
def _correa(vacio):
    return (vacio, vacio + 0.01)


UMBRALES_CARGA_RIPIOS = {
    "S220RC001": (32.0, 40.0),
    "S220CV001": _correa(47.0), "S220CV002": _correa(21.0), "S220CV003": _correa(21.0),
    "S220CV005": _correa(22.0), "S220CV005A": _correa(11.0), "S220CV006": _correa(18.0), "S220CV007": _correa(26.0),
    "S220CV008": _correa(34.0),
}
UMBRAL_CARGA_RIPIOS_DEFECTO = (32.0, 40.0)
VENTANA_PARTIDA = 60   # s que dura la partida tras arrancar o salir de vacío
MOTOR_DETENIDO = 1.0   # % de corriente: bajo esto (o sin dato / Bad) el motor está detenido
_RE_CORRIENTE_RIPIOS = re.compile(r"^(S220[A-Z0-9]+?)(?:_M\d+)?:II$")
# Corriente de harneros secundarios / terciarios (ej. S140SN001:II, S145:SN010_AI)
_RE_CORRIENTE_HARNERO = re.compile(r"^S14[05]:?SN\d+[:_](II|AI)$")


# Señales con contador de eventos sobre su alarma (racha de puntos seguidos > límite = 1 evento)
CONTEO_SOBRE = {"S220RC001:SE2524_V_GPS": 70.0}   # velocidad orugas rotopala, alarma 70 %


def conteo_sobre(points: list, limite: float) -> dict:
    out = defaultdict(int)
    en_racha = False
    for p in points:
        v = p.get("value")
        if p.get("is_bad") or v is None or v <= limite:
            en_racha = False
            continue
        if not en_racha:
            out[(p["time"].date().isoformat(), p["time"].hour)] += 1
            en_racha = True
    return out


# Torques de orugas / giro de Spreader (ME002), Puente (ME001) y Tripper (TB001): los negativos
# son normales (sentido de giro): se guarda el máximo positivo y el máximo negativo (el más negativo).
_RE_TORQUE_RIPIOS = re.compile(r"^S220[A-Z0-9]+:TORQ_")


def peaks_torque(points: list, limite: float = 100.0) -> dict:
    """Por hora: peaks >= +limite y <= -limite (una racha de puntos seguidos cuenta una vez).
    Se guardan en sobre_100_con (positivos) y sobre_100_sin (negativos)."""
    out = defaultdict(lambda: {"sobre_100_con": 0, "sobre_100_sin": 0})
    signo_racha = 0
    for p in points:
        v = p.get("value")
        s = 0 if (p.get("is_bad") or v is None) else (1 if v >= limite else (-1 if v <= -limite else 0))
        if s and s != signo_racha:
            out[(p["time"].date().isoformat(), p["time"].hour)]["sobre_100_con" if s > 0 else "sobre_100_sin"] += 1
        signo_racha = s
    return out


def extremos_signo(vals: list) -> dict:
    pos = [v for v in vals if v is not None and v > 0]
    neg = [v for v in vals if v is not None and v < 0]
    return {
        "max_positivo": round(max(pos), 2) if pos else None,
        "max_negativo": round(min(neg), 2) if neg else None,   # el más negativo (mayor magnitud)
    }


def es_corriente_ripios(tag: str) -> bool:
    return bool(_RE_CORRIENTE_RIPIOS.match(tag.upper()))


def umbrales_carga_ripios(tag: str):
    m = _RE_CORRIENTE_RIPIOS.match(tag.upper())
    return UMBRALES_CARGA_RIPIOS.get(m.group(1) if m else "", UMBRAL_CARGA_RIPIOS_DEFECTO)


def _detenido(p) -> bool:
    v = p.get("value")
    return p.get("is_bad") or v is None or v < MOTOR_DETENIDO


_RE_CORRIENTE_MOTOR = re.compile(r"[:_](II|AI)$")


def es_corriente_motor(tag: str) -> bool:
    """Corriente de motor (% de nominal): tags terminados en II / AI."""
    return bool(_RE_CORRIENTE_MOTOR.search(tag.upper()))


def es_corriente_harnero(tag: str) -> bool:
    return bool(_RE_CORRIENTE_HARNERO.match(tag.upper()))


def eventos_corriente_ripios(points: list, tag: str, umbrales=None) -> dict:
    """Por hora (fecha, hora): arranques, detenciones con carga / en vacío, eventos sobre 100 %
    de partida / con carga, y máximo de los puntos en partida / fuera de partida.
    - Arranque: de detenido a funcionando (cuenta en la hora del primer punto andando).
    - Detención: de funcionando a detenido; es con carga si el último valor antes de parar
      estaba en carga (>= umbral de carga), en vacío si estaba <= umbral de vacío. Entre ambos
      umbrales se mira hacia atrás (hasta 5 puntos) el último valor que sí defina el estado.
    - Evento sobre 100 %: una racha de puntos seguidos >= 100 cuenta una vez, en la hora en que
      empieza. Se revisan los datos anteriores a la racha (como en el chancador primario): si
      el motor venía detenido o en vacío es de partida; si venía con carga, es con carga.
    - Partida: empieza en el primer punto andando tras una detención (0 %) o al subir desde
      vacío (<= umbral de vacío) y dura VENTANA_PARTIDA segundos (más, si sigue >= 100 %).
      La corriente de la rotopala viene cada 10 s con mucho ruido: una ventana de tiempo es
      más estable que esperar a que la corriente deje de subir.
      Máximo de partida: el mayor valor alcanzado en las partidas; máximo sin partida: el
      mayor del resto de los puntos con el motor andando."""
    vacio, carga = umbrales or umbrales_carga_ripios(tag)
    out = defaultdict(lambda: {"arranques": 0, "detenciones_con_carga": 0, "detenciones_vacio": 0,
                               "sobre_100_sin": 0, "sobre_100_con": 0,
                               "maximo_partida": None, "maximo_sin_partida": None})

    def clave(p):
        return (p["time"].date().isoformat(), p["time"].hour)

    def mayor(d, campo, v):
        if d[campo] is None or v > d[campo]:
            d[campo] = round(v, 2)

    def estado_antes(i, saltar_sobre_100):
        """Estado del motor antes del punto i: 'det', 'vacio' o 'carga'."""
        for q in reversed(points[max(0, i - 5):i]):
            if _detenido(q):
                return "det"
            v = q["value"]
            if saltar_sobre_100 and v >= 100:
                continue
            if v >= carga:
                return "carga"
            if v <= vacio:
                return "vacio"
        return "det" if i == 0 else "vacio"

    en_racha, racha_partida, en_partida, inicio_partida = False, False, False, None
    for i, p in enumerate(points):
        d = out[clave(p)]
        det = _detenido(p)
        if i > 0:
            ant = points[i - 1]
            if _detenido(ant) and not det:
                d["arranques"] += 1
            elif det and not _detenido(ant):
                if estado_antes(i, False) == "carga":
                    d["detenciones_con_carga"] += 1
                else:
                    d["detenciones_vacio"] += 1
        if det:
            en_racha = en_partida = False
            continue
        v = p["value"]
        ant = points[i - 1] if i > 0 else None
        if ant is not None:
            if _detenido(ant) or (ant["value"] <= vacio < v):
                en_partida, inicio_partida = True, p["time"]   # arranca o sale de vacío
            elif en_partida and v < 100 and (p["time"] - inicio_partida).total_seconds() > VENTANA_PARTIDA:
                en_partida = False                             # terminó la partida
        if v >= 100:
            if not en_racha:
                racha_partida = en_partida or estado_antes(i, True) != "carga"
                d["sobre_100_sin" if racha_partida else "sobre_100_con"] += 1
                en_racha = True
            if racha_partida and not en_partida:
                en_partida, inicio_partida = True, p["time"]
        else:
            en_racha = False
        mayor(d, "maximo_partida" if en_partida else "maximo_sin_partida", v)
    return out


def parse_pi_txt(file_path: Path) -> Dict[str, Any]:
    text = file_path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    
    tag_name = ""
    data_start = 0
    for i, line in enumerate(lines[:30]):
        if line.startswith("Name"):
            parts = line.split("\t")
            if len(parts) > 1:
                tag_name = parts[1].strip()
        if line.startswith("Time\t"):
            data_start = i + 1
            break
    
    points = []
    ripios = convierte_estados(tag_name)
    for line in lines[data_start:]:
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        
        time_str = parts[0]
        value_str = parts[1]
        estado = value_str.strip().upper()
        if ripios and (estado in ESTADOS_1 or estado in ESTADOS_0):
            is_bad, value = False, (1.0 if estado in ESTADOS_1 else 0.0)
        else:
            is_bad = "Bad" in value_str or "bad" in value_str.lower() or value_str.upper() == "DETENIDO"
            value = None
        if not is_bad and value is None:
            try:
                value = float(value_str.replace(",", "."))
            except ValueError:
                # Señales digitales de falla: cualquier estado de texto que no sea DETENIDO/Bad
                # significa que se activó, y se guarda como 1 para poder alarmar.
                value = 1.0 if tag_name.upper() in DIGITALES_FALLA and value_str.strip() else None
        
        m = re.match(r"(\d{2})-(\d{2})-(\d{4})\s+(\d{1,2}):(\d{2}):(\d{2})", time_str)
        dt = None
        if m:
            dt = datetime(int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), int(m[6]))
        
        points.append({
            "time": dt,
            "value": value,
            "is_bad": is_bad,
            # Estado DETENIDO de PI (equipo parado), distinto de un Bad Input
            "detenido": estado == "DETENIDO",
        })
    
    return {"tag": tag_name, "points": points, "file": file_path.name}



def es_sobre_sin_carga(idx, pts, umbral=100):
    """Peak >= umbral con antecedente 0 o <=39 en los 5 puntos anteriores"""
    if idx < 1 or idx >= len(pts):
        return False
    val = pts[idx].get("value")
    if val is None or val < umbral:
        return False
    start = max(0, idx - 5)
    for j in range(start, idx):
        pv = pts[j].get("value")
        if pv is None or pv == 0 or (isinstance(pv, (int, float)) and pv <= 39):
            return True
    return False

# Peaks >= 100 % del chancador primario (estándar DGM-RG-423, criterio ya aprobado): un peak se cuenta
# solo si ocurre al menos PEAK_SEPARACION_SEG después del peak anterior; los que llegan antes son parte
# de la misma ráfaga y se juntan con él (cuenta una vez, con el máximo de la ráfaga). Una racha de
# puntos seguidos >= 100 % es un solo peak; la separación se mide desde el último punto >= 100 %.
PEAK_SEPARACION_SEG = 60


def peaks_primario(pts: list, separacion: float = PEAK_SEPARACION_SEG) -> list:
    """pts: puntos ordenados del archivo completo (no por hora, para no cortar ráfagas en el cambio de
    hora). Devuelve un dict por peak contado: i (índice del primer punto), t, v (máximo), t_max, n (peaks juntados)."""
    eventos, ult_sobre, en_racha = [], None, False
    for i, p in enumerate(pts):
        v = p.get("value")
        if v is None or p.get("is_bad") or v < 100:
            en_racha = False
            continue
        t = p["time"]
        if not en_racha:
            if ult_sobre is None or (t - ult_sobre).total_seconds() >= separacion:
                eventos.append({"i": i, "t": t, "v": v, "t_max": t, "n": 1})
            else:
                eventos[-1]["n"] += 1   # ráfaga: menos de 60 s desde el peak anterior
        en_racha = True
        ult_sobre = t
        if v > eventos[-1]["v"]:
            eventos[-1]["v"], eventos[-1]["t_max"] = v, t
    return eventos


def clasificar_punto(value: Optional[float], is_bad: bool, prev_values: list = None) -> str:
    """Replica la lógica de BL del Excel"""
    if is_bad or value is None or value == 0:
        return "DETENIDO"
    
    # BB: >=39 y no bad
    bb = value >= 39
    # BC: >=100 y no bad
    bc = value >= 100
    
    # BF: replica la idea de COINCIDIRX - si hay un "IN" (<=39) en los previos y luego sube
    bf = False
    if prev_values and len(prev_values) >= 1:
        # Buscar si alguno de los 5 previos es <=39
        for pv in reversed(prev_values[-5:]):
            if pv is not None and pv <= 39:
                bf = True
                break
    
    if not bb or (bc and bf):
        return "VACIO"
    if bb:
        return "CON CARGA"
    return "VACIO"


# Umbrales de carga (vacío hasta, con carga desde) de la corriente del motor de cada equipo que no
# es de Ripios. Con el motor bajo UMBRAL_DETENIDO el equipo está detenido.
UMBRALES_CARGA_MOTOR = {
    "S110CR001:II": (38.999, 39.0),   # chancador primario: con carga desde 39 %
    # chancadores secundarios: en vacío hasta el valor, con carga sobre él (Gustavo, 03-12-2026)
    "S140CR002:AI": (43.0, 43.01),
    "S140CR003:AI": (43.0, 43.01),
    "S140:CR004_AI": (44.0, 44.01),
    # chancadores terciarios (Gustavo, 03-12-2026)
    "S145CR006:AI": (34.0, 34.01),
    "S145CR007:AI": (34.0, 34.01),
    "S145CR008:AI": (34.0, 34.01),
    "S145CR009:AI": (35.0, 35.01),
    "S145:CR010_AI": (36.0, 36.01),
    "S145:CR011_AI": (35.0, 35.01),
}
_RE_CORRIENTE_CHANCADOR = re.compile(r"^S14[05]:?CR0\d+[:_]AI$")

# Bombas del área húmeda (Nave EW): corriente (AI/II) y estado RUN (1 = en marcha)
_RE_BOMBA_HUMEDA = re.compile(r"^S400PP\d+:(AI|II|RUN)$")
BOMBA_HUMEDA_DETENIDA_A = 1.0   # A: bajo esto la bomba está detenida


def tiempos_operacion(points: list, umbral: float) -> dict:
    """Por hora (fecha, hora): segundos en marcha (valor > umbral) y detenida, y arranques
    (de detenida a en marcha, en la hora en que arranca). Cada punto vale hasta el siguiente; el
    último, hasta el fin de su hora (sin pasar de ahora), porque PI guarda por excepción y un RUN
    puede tener solo un par de puntos por hora."""
    out = defaultdict(lambda: {"tiempo_con_carga": 0.0, "tiempo_detenido": 0.0, "arranques": 0})
    pts = [p for p in points if p["time"] is not None]
    if not pts:
        return out
    ultimo = pts[-1]["time"]
    fin = ultimo.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    try:
        from zoneinfo import ZoneInfo
        ahora = datetime.now(ZoneInfo("America/Santiago")).replace(tzinfo=None)
        fin = max(ultimo, min(fin, ahora))
    except Exception:
        pass
    marcha = lambda p: (not p["is_bad"]) and p["value"] is not None and p["value"] > umbral
    for i, p1 in enumerate(pts):
        t2 = pts[i + 1]["time"] if i + 1 < len(pts) else fin
        en_marcha = marcha(p1)
        if i > 0 and en_marcha and not marcha(pts[i - 1]):
            out[(p1["time"].date().isoformat(), p1["time"].hour)]["arranques"] += 1
        campo = "tiempo_con_carga" if en_marcha else "tiempo_detenido"
        a = p1["time"]
        while a < t2:
            b = min(a.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1), t2)
            out[(a.date().isoformat(), a.hour)][campo] += (b - a).total_seconds()
            a = b
    return out
_EPOCH = datetime(1970, 1, 1)


def umbrales_carga_motor(tag_corriente: Optional[str]):
    if not tag_corriente:
        return None
    t = tag_corriente.upper()
    if es_corriente_ripios(t):
        return umbrales_carga_ripios(t)
    if es_corriente_harnero(t):
        # harneros: en vacío hasta 38 %; el SN010 anda siempre más alto, vacío hasta 41 % (Gustavo, 03-12-2026)
        return (41.0, 41.01) if re.search(r"SN0?10[:_]", t) else (38.0, 38.01)
    if t in UMBRALES_CARGA_MOTOR:
        return UMBRALES_CARGA_MOTOR[t]
    for patron, umbrales in UMBRALES_CARGA_CORREAS:
        if patron.search(t):
            return umbrales
    return None


def umbral_correa(tag: str):
    """Umbrales de carga si el tag es la corriente del motor de una correa de chancado."""
    t = tag.upper()
    if not re.search(r"[:_](II|AI)$", t):
        return None
    for patron, umbrales in UMBRALES_CARGA_CORREAS:
        if patron.search(t):
            return umbrales
    return None


# Correas de chancado: vacío hasta el valor (Gustavo, 03-12-2026). Se buscan por el nombre de la
# corriente del motor; las 130-CV-003/004 aún no tienen corriente en PI (quedan listas para cuando llegue).
UMBRALES_CARGA_CORREAS = [
    (re.compile(r"130:?CV0*2(?!\d)"), (43.0, 43.01)),
    (re.compile(r"130:?CV0*3(?!\d)"), (31.0, 31.01)),
    (re.compile(r"1[34]0:?CV0*4(?!\d)"), (42.0, 42.01)),
    (re.compile(r"140:?CV0*6(?!\d)"), (43.0, 43.01)),   # sin corriente en PI aún
    (re.compile(r"140:?CV0*7(?!\d)"), (41.0, 41.01)),
    (re.compile(r"140:?CV0*8(?!\d)"), (38.0, 38.01)),
    (re.compile(r"147:?CV0*13(?!\d)"), (45.0, 45.01)),
    (re.compile(r"147:?CV0*14(?!\d)"), (30.0, 30.01)),
    (re.compile(r"147:?CV0*15(?!\d)"), (31.0, 31.01)),
]


def _estado_motor_fn(motor: Optional[list], umbrales, umbral_det: float):
    """f(instante) -> 'det' (detenido), 'carga', 'vacio', 'op' (andando, sin clasificar) o None (sin dato).
    Vale el último valor del motor a esa hora (PI registra por cambio)."""
    if not motor:
        return None
    ts = [m[0] for m in motor]
    vs = [m[1] for m in motor]

    def f(dt):
        i = bisect_right(ts, (dt - _EPOCH).total_seconds()) - 1
        if i < 0 or vs[i] is None:
            return None
        v = vs[i]
        if v <= umbral_det:
            return "det"
        if umbrales:
            if v >= umbrales[1]:
                return "carga"
            if v <= umbrales[0]:
                return "vacio"
        return "op"
    return f


PARTIDA_SENSOR_S = 60   # s tras partir el motor en que los sensores del equipo (vibración…) se dejan aparte


def _partidas_fn(motor: Optional[list], umbral_det: float):
    """f(instante) -> 'partida' si el motor partió (de detenido a andando) hace menos de
    PARTIDA_SENSOR_S, 'sin_dato' si el instante es posterior al último punto conocido del motor
    (la corriente se sube después que los sensores: no se sabe si partió o paró), o None."""
    if not motor:
        return None
    partidas, prev = [], None
    for t, v in motor:
        if v is None:
            continue
        if prev is not None and prev <= umbral_det < v:
            partidas.append(t)
        prev = v
    ultimo = max((t for t, v in motor if v is not None), default=None)

    def f(dt):
        s = (dt - _EPOCH).total_seconds()
        if ultimo is not None and s > ultimo:
            return "sin_dato"
        i = bisect_right(partidas, s) - 1
        if i >= 0 and s - partidas[i] < PARTIDA_SENSOR_S:
            return "partida"
        return None
    return f


def _maximos_operando(pts, estado_motor, partidas):
    """(máximo con el equipo andando sin la partida, máximo en los PARTIDA_SENSOR_S tras partir)."""
    op, part = [], []
    for p in pts:
        v = p.get("value")
        if v is None:
            continue
        e = partidas(p["time"]) if partidas else None
        if e == "sin_dato":
            op.append(v)
            continue
        if estado_motor(p["time"]) == "det":
            continue
        (part if e == "partida" else op).append(v)
    return (round(max(op), 2) if op else None), (round(max(part), 2) if part else None)


def _prom(vals):
    return round(sum(vals) / len(vals), 2) if vals else None


def procesar_tag_completo(data: Dict[str, Any], motor: Optional[list] = None, umbrales=None,
                          umbral_det: float = 5.0) -> Dict[str, Any]:
    """motor: corriente del motor del equipo [[seg, valor], ...] para calcular los promedios solo con
    el equipo operando (y separar con carga / sin carga si hay umbrales)."""
    points = [p for p in data["points"] if p["time"] is not None]
    if not points:
        return {"tag": data["tag"], "archivo": data["file"], "horas": {}}
    
    points.sort(key=lambda x: x["time"])
    tag = data["tag"].upper()
    is_corriente = "CR001" in tag and ("II" in tag or "-II" in tag)
    
    # Agrupar por fecha + hora
    by_date_hour = defaultdict(list)
    for p in points:
        key = (p["time"].date().isoformat(), p["time"].hour)
        by_date_hour[key].append(p)
    
    resultado = {"tag": data["tag"], "archivo": data["file"], "registros": []}

    # La primera hora del archivo casi siempre viene incompleta (el TXT parte a mitad de hora).
    # Se marca para no pisar en Supabase la versión completa que dejó un archivo anterior.
    t0 = points[0]["time"]
    inicio_hora0 = t0.replace(minute=0, second=0, microsecond=0)
    clave_parcial = (t0.date().isoformat(), t0.hour) if (t0 - inicio_hora0).total_seconds() > 10 else None

    # Tiempos con carga / vacío / detenido: cada intervalo entre dos puntos consecutivos se
    # asigna con el estado del primer punto y se reparte entre las horas que cruza, así una
    # hora completa suma 60 min aunque PI guarde pocos puntos (compresión por excepción).
    tiempos = defaultdict(lambda: defaultdict(float))
    if is_corriente:
        for i in range(len(points) - 1):
            p1, p2 = points[i], points[i + 1]
            if (p2["time"] - p1["time"]).total_seconds() <= 0:
                continue
            prev_vals = [points[j]["value"] for j in range(max(0, i - 4), i) if points[j]["value"] is not None]
            clas = clasificar_punto(p1["value"], p1["is_bad"], prev_vals)
            val = p1.get("value")
            campo_sobre = None
            if clas == "CON CARGA" and val is not None:
                if 100 <= val <= 149:
                    campo_sobre = "tiempo_sobre_100"
                elif 150 <= val <= 179:
                    campo_sobre = "tiempo_sobre_150"
                elif val >= 180:
                    campo_sobre = "tiempo_sobre_180"
            campo = {"CON CARGA": "tiempo_con_carga", "VACIO": "tiempo_sin_carga"}.get(clas, "tiempo_detenido")
            # Repartir [p1, p2) en tramos por hora
            a = p1["time"]
            while a < p2["time"]:
                fin_hora = a.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
                b = min(fin_hora, p2["time"])
                seg = (b - a).total_seconds()
                key = (a.date().isoformat(), a.hour)
                tiempos[key][campo] += seg
                if campo_sobre:
                    tiempos[key][campo_sobre] += seg
                a = b
            # Arranque: de DETENIDO a no-DETENIDO, se cuenta en la hora en que arranca
            is_det = (p1["value"] == 0 or p1["is_bad"] or p1["value"] is None)
            is_det_next = (p2["value"] == 0 or p2["is_bad"] or p2["value"] is None)
            if is_det and not is_det_next:
                tiempos[(p2["time"].date().isoformat(), p2["time"].hour)]["arranques"] += 1

    eventos_ripios = eventos_corriente_ripios(points, tag) if es_corriente_ripios(tag) else None
    # Correas de chancado (130/140/147): arranques y detenciones con carga / en vacío. Lo normal
    # es que la correa quede un rato en vacío antes de parar; parar con carga es anormal.
    umb_correa = umbral_correa(tag) if eventos_ripios is None else None
    if umb_correa:
        eventos_ripios = {k: {c: e[c] for c in ("arranques", "detenciones_con_carga", "detenciones_vacio")}
                          for k, e in eventos_corriente_ripios(points, tag, umb_correa).items()}
    # Harneros: los peaks de partida son normales; se separa el máximo de partida (60 s tras
    # arrancar desde detenido, más si sigue >= 100 %) del máximo en operación
    partidas_harnero = None
    if es_corriente_harnero(tag):
        partidas_harnero = eventos_corriente_ripios(points, tag, (MOTOR_DETENIDO, MOTOR_DETENIDO + 0.01))
        for key in partidas_harnero:
            by_date_hour.setdefault(key, [])
    # Resto de las corrientes de motor (chancadores, correas, bombas…): igual que en el primario,
    # un peak es de partida si el motor venía detenido (o en vacío, si se conocen sus umbrales);
    # se separa el máximo de partida del máximo en operación para no alarmar por la partida.
    partidas_motor = None
    # (los ripios ya traen sus máximos de partida en eventos_ripios; las correas de chancado no)
    if partidas_harnero is None and (eventos_ripios is None or umb_correa) and es_corriente_motor(tag):
        umb = umbrales_carga_motor(tag) or (MOTOR_DETENIDO, MOTOR_DETENIDO + 0.01)
        partidas_motor = eventos_corriente_ripios(points, tag, umb)
    m_bomba = _RE_BOMBA_HUMEDA.match(tag)
    operacion = tiempos_operacion(points, 0.5 if m_bomba.group(1) == "RUN" else BOMBA_HUMEDA_DETENIDA_A) if m_bomba else None
    sobre_alarma = conteo_sobre(points, CONTEO_SOBRE[tag]) if tag in CONTEO_SOBRE else None
    peaks_torq = peaks_torque(points) if _RE_TORQUE_RIPIOS.match(tag) else None
    if peaks_torq:
        for key in peaks_torq:
            by_date_hour.setdefault(key, [])
    if eventos_ripios:
        for key in eventos_ripios:
            by_date_hour.setdefault(key, [])

    # Horas sin puntos pero cubiertas por un intervalo (valor estable) también llevan sus tiempos
    for key in tiempos:
        by_date_hour.setdefault(key, [])

    # Primario: peaks >= 100 % con la regla de los 60 s, sobre todo el archivo y repartidos en la hora en que parten
    peaks_hora = defaultdict(list)
    if is_corriente:
        for e in peaks_primario(points):
            peaks_hora[(e["t"].date().isoformat(), e["t"].hour)].append(e)

    estado_motor = _estado_motor_fn(motor, umbrales, umbral_det)
    partidas_motor_eq = _partidas_fn(motor, umbral_det) if estado_motor and not is_corriente else None
    for (fecha, h), pts in sorted(by_date_hour.items()):
        
        vals = [p["value"] for p in pts if p["value"] is not None]
        
        hora_data = {
            "fecha": fecha,
            "hora": h,
            "n": len(vals),
            "promedio": round(sum(vals) / len(vals), 2) if vals else 0,
            "maximo": round(max(vals), 2) if vals else 0,
            "minimo": round(min(vals), 2) if vals else 0,
            "maximo_ts": None,
            "minimo_ts": None,
            "final": round(vals[-1], 2) if vals else 0,
            "inicio": round(vals[0], 2) if vals else 0,
            "arranques": 0,
            "sobre_100_sin": 0,
            "sobre_100_con": 0,
            "sobre_150_sin": 0,
            "sobre_150_con": 0,
            "sobre_180_sin": 0,
            "sobre_180_con": 0,
            "tiempo_con_carga": 0.0,
            "tiempo_sin_carga": 0.0,
            "tiempo_detenido": 0.0,
            "tiempo_sobre_100": 0.0,
            "tiempo_sobre_150": 0.0,
            "tiempo_sobre_180": 0.0,
        }
        
        
        # Timestamp exacto del máximo y mínimo (primer valor exacto)
        if vals:
            max_val = max(vals)
            min_val = min(vals)
            for pt in pts:
                pv = pt.get("value")
                if pv is None or pt.get("time") is None:
                    continue
                if hora_data["maximo_ts"] is None and pv == max_val:
                    hora_data["maximo_ts"] = pt["time"].strftime("%Y-%m-%dT%H:%M:%S")
                if hora_data["minimo_ts"] is None and pv == min_val:
                    hora_data["minimo_ts"] = pt["time"].strftime("%Y-%m-%dT%H:%M:%S")

        # Promedios solo con el equipo operando (todos los sensores salvo la corriente del primario,
        # que tiene su propio cálculo abajo); con carga / sin carga si el motor tiene umbrales.
        if estado_motor and not is_corriente:
            op, con, sin, hay_dato = [], [], [], False
            for p in pts:
                v = p.get("value")
                if v is None:
                    continue
                e = estado_motor(p["time"])
                if e is None:
                    op.append(v)   # sin dato del motor: se considera operando, como antes
                    continue
                hay_dato = True
                if e == "det":
                    continue
                op.append(v)
                if e == "carga":
                    con.append(v)
                elif e == "vacio":
                    sin.append(v)
            if hay_dato:
                hora_data["promedio"] = _prom(op)
                # Máximo con el equipo andando, separado del de los primeros segundos tras partir:
                # así una hora en que el equipo partió o paró (ej. rotopala 10-12-2026, partió 13:18
                # y 13:40, vibración axial 25 mm/s a las 13:54) puede alarmar por su máximo en
                # operación en vez de descartarse entera.
                m_op, m_part = _maximos_operando(pts, estado_motor, partidas_motor_eq)
                hora_data["maximo_sin_partida"] = m_op
                hora_data["maximo_partida"] = m_part
                if umbrales:
                    hora_data["promedio_con_carga"] = _prom(con)
                    hora_data["promedio_sin_carga"] = _prom(sin)

        if is_corriente and len(pts) >= 2:
            vals_carga = [v for v in vals if v is not None and v > 39]
            # sin carga: se excluyen los tramos detenidos
            vals_sin = [v for v in vals if v is not None and umbral_det < v <= 42]
            if vals_carga:
                hora_data["promedio"] = round(sum(vals_carga) / len(vals_carga), 2)
            if vals_sin:
                hora_data["promedio_sin_carga"] = round(sum(vals_sin) / len(vals_sin), 2)
            
            # Un registro por peak contado (regla de 60 s); el nivel (100/150/180) es el máximo de la ráfaga
            # y la carga se mira en los 5 puntos previos al inicio del peak.
            peaks = []
            for e in peaks_hora.get((fecha, h), []):
                v = e["v"]
                nivel = 100 if v < 150 else (150 if v < 180 else 180)
                sin = es_sobre_sin_carga(e["i"], points, 100)
                peaks.append({"ts": e["t_max"].strftime("%Y-%m-%dT%H:%M:%S"), "v": round(v, 2),
                              "carga": "sin" if sin else "con", "n": e["n"],
                              "inicio": e["t"].strftime("%Y-%m-%dT%H:%M:%S")})
                hora_data[f"sobre_{nivel}_{'sin' if sin else 'con'}"] += 1

        if is_corriente and len(pts) >= 2:
            hora_data["peaks"] = peaks
        if is_corriente:
            t = tiempos.get((fecha, h), {})
            hora_data["tiempo_con_carga"] = round(t.get("tiempo_con_carga", 0.0), 1)
            hora_data["tiempo_sin_carga"] = round(t.get("tiempo_sin_carga", 0.0), 1)
            hora_data["tiempo_detenido"] = round(t.get("tiempo_detenido", 0.0), 1)
            hora_data["tiempo_sobre_100"] = round(t.get("tiempo_sobre_100", 0.0), 1)
            hora_data["tiempo_sobre_150"] = round(t.get("tiempo_sobre_150", 0.0), 1)
            hora_data["tiempo_sobre_180"] = round(t.get("tiempo_sobre_180", 0.0), 1)
            hora_data["arranques"] = int(t.get("arranques", 0))

        if eventos_ripios is not None:
            hora_data.update(eventos_ripios.get((fecha, h), {}))
        if partidas_motor is not None:
            e = partidas_motor.get((fecha, h), {})
            hora_data["maximo_partida"] = e.get("maximo_partida")
            hora_data["maximo_sin_partida"] = e.get("maximo_sin_partida")
            if _RE_CORRIENTE_CHANCADOR.match(tag.upper()):
                # Chancadores secundarios y terciarios: eventos sobre 100 % con carga / de partida o
                # en vacío, como en el primario (una racha seguida sobre 100 % cuenta una vez)
                hora_data["sobre_100_con"] = e.get("sobre_100_con", 0)
                hora_data["sobre_100_sin"] = e.get("sobre_100_sin", 0)
        if partidas_harnero is not None:
            e = partidas_harnero.get((fecha, h), {})
            hora_data["maximo_partida"] = e.get("maximo_partida")
            hora_data["maximo_sin_partida"] = e.get("maximo_sin_partida")
            hora_data["arranques"] = e.get("arranques", 0)
        if _RE_TORQUE_RIPIOS.match(tag):
            hora_data.update(extremos_signo(vals))
            hora_data.update(peaks_torq.get((fecha, h), {}))
        if operacion is not None:
            # tiempo_con_carga = tiempo en marcha (de operación) de la bomba
            o = operacion.get((fecha, h), {})
            hora_data["tiempo_con_carga"] = round(o.get("tiempo_con_carga", 0.0), 1)
            hora_data["tiempo_detenido"] = round(o.get("tiempo_detenido", 0.0), 1)
            hora_data["arranques"] = int(o.get("arranques", 0))
        if sobre_alarma is not None:
            hora_data["sobre_alarma"] = sobre_alarma.get((fecha, h), 0)

        if (fecha, h) == clave_parcial:
            hora_data["parcial_inicio"] = True
        resultado["registros"].append(hora_data)
    
    return resultado


def procesar_carpeta(carpeta: Path) -> List[Dict[str, Any]]:
    resultados = []
    for txt in sorted(carpeta.glob("*.txt")):
        try:
            data = parse_pi_txt(txt)
            resultados.append(procesar_tag_completo(data))
        except Exception as e:
            resultados.append({"archivo": txt.name, "error": str(e)})
    return resultados
