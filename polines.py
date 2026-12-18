"""Polines críticos (P1) del reporte semanal: se nombran en las alarmas de la misma correa, para saber dónde mirar.
No predicen nada por sí solos: ningún sensor de PI mide los polines."""
import re
from datetime import date
from typing import Dict, List

VIGENCIA_DIAS = 21      # el reporte es semanal: con uno más antiguo no se agrega nada a las alarmas
TRAMO = 40              # estaciones: ancho máximo del tramo donde se dice que se concentran


def clave(equipo: str) -> str:
    """145-CV-012, S145CV012 y 145CV012 son la misma correa."""
    m = re.match(r"^S?(\d{3})-?([A-Z]{2})-?(\d{3}[A-Z]?)$", (equipo or "").upper().strip())
    return "".join(m.groups()) if m else ""


def ubicacion(filas: List[dict]) -> str:
    """Dónde están: el tramo que concentra la mitad o más, o la lista si son pocos."""
    est = sorted(int(f["estacion"]) for f in filas if not f.get("mesa") and str(f.get("estacion") or "").isdigit())
    if len(est) == len(filas) and len(est) >= 6:
        a, n = max(((x, sum(1 for y in est if x <= y <= x + TRAMO)) for x in est), key=lambda t: t[1])
        if n * 2 >= len(est):
            b = max(y for y in est if y <= a + TRAMO)
            return f"{n} entre las estaciones {a} y {b}"
    vistos = []
    num = lambda v: int(v) if str(v or '').isdigit() else 10 ** 6
    for f in sorted(filas, key=lambda f: (num(f.get('mesa')) if f.get('mesa') else -1, num(f.get('estacion')))):
        mesa = str(f.get("mesa") or "")
        t = (f"{'mesa ' if mesa.isdigit() else ''}{mesa.lower()} est. " if mesa else "est. ") + str(f.get("estacion") or "-")
        if t not in vistos:
            vistos.append(t)
    return ", ".join(vistos[:6]) + (f" y {len(vistos) - 6} más" if len(vistos) > 6 else "")


def texto(filas: List[dict], semana: int) -> str:
    n = len(filas)
    return f"{n} polín{'' if n == 1 else 'es'} crítico{'' if n == 1 else 's'} (P1) en esta correa: {ubicacion(filas)} (semana {semana})." \
        .replace("polínes", "polines")


def agregar_a_alarmas(alarmas: List[dict], criticos: List[dict], semana, emitido, hoy: date) -> None:
    """Suma la frase a las alarmas cuyo equipo es una correa con polines P1."""
    try:
        if not criticos or (hoy - date.fromisoformat(str(emitido)[:10])).days > VIGENCIA_DIAS:
            return
    except ValueError:
        return
    por: Dict[str, List[dict]] = {}
    for f in criticos:
        por.setdefault(clave(f.get("equipo")), []).append(f)
    for a in alarmas:
        k = clave(a.get("equipo"))
        if k and k[3:5] == "CV" and k in por and a.get("texto"):
            a["polines"] = len(por[k])
            a["texto"] = a["texto"].rstrip() + " " + texto(por[k], semana)
