"""
Backend FastAPI + Supabase
Recibe TXT, procesa y guarda histórico en Supabase
"""
import os
from pathlib import Path
from fastapi import FastAPI, UploadFile, File, HTTPException, Body, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse, Response
from fastapi.middleware.gzip import GZipMiddleware
import threading
import gc
import json
import re
import zlib
import base64
import hashlib
import math
from array import array
import ctypes
import httpx
import shutil
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import List, Optional
from contextlib import asynccontextmanager
from urllib.parse import urlsplit
import hmac
import secrets
from bisect import bisect_left, bisect_right

from procesador import procesar_tag_completo, parse_pi_txt, umbrales_carga_motor
import calidad
import alarmas_inteligentes
import reglas_alarma
import polines
import primario_eventos
import time
from supabase import create_client, Client
from postgrest.types import ReturnMethod

@asynccontextmanager
async def _ciclo_de_vida(app):
    # Reemplaza a @app.on_event("startup"/"shutdown"), que Starlette 1.x ya no tiene.
    _al_iniciar()
    yield
    _al_apagar()


app = FastAPI(title="Procesador PI - Histórico Supabase", lifespan=_ciclo_de_vida)


class ETagMiddleware:
    """ETag en las respuestas GET de /api/: la página consulta cada 60 s calidad, alarmas inteligentes,
    primario, etc., que cambian cada 5 min. Con el ETag el navegador pregunta «¿cambió?» (If-None-Match)
    y, si no cambió, recibe un 304 sin cuerpo en vez de repetir los mismos datos (ancho de banda de Render).
    Va por dentro del GZip para firmar el JSON sin comprimir (el gzip cambia en cada respuesta)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "GET" or not scope["path"].startswith("/api/") \
                or scope["path"] == "/api/version":
            return await self.app(scope, receive, send)
        inicio, partes = None, []

        async def guardar(msg):
            nonlocal inicio
            if msg["type"] == "http.response.start":
                inicio = msg
            elif msg["type"] == "http.response.body":
                partes.append(msg.get("body", b""))
                if not msg.get("more_body"):
                    await responder()

        async def responder():
            cuerpo = b"".join(partes)
            if inicio["status"] != 200:
                await send(inicio)
                await send({"type": "http.response.body", "body": cuerpo})
                return
            etag = '"' + hashlib.sha1(cuerpo).hexdigest()[:20] + '"'
            pedido = dict(scope["headers"]).get(b"if-none-match", b"").decode("latin-1")
            hdrs = [(k, v) for k, v in inicio["headers"] if k.lower() not in (b"etag", b"cache-control")]
            hdrs += [(b"etag", etag.encode()), (b"cache-control", b"no-cache")]
            if etag in [x.strip().removeprefix("W/") for x in pedido.split(",")]:
                hdrs = [(k, v) for k, v in hdrs if k.lower() not in (b"content-length", b"content-type")]
                await send({"type": "http.response.start", "status": 304, "headers": hdrs})
                await send({"type": "http.response.body", "body": b""})
                return
            await send({**inicio, "headers": hdrs})
            await send({"type": "http.response.body", "body": cuerpo})

        await self.app(scope, receive, guardar)


class SeguridadMiddleware:
    """Cabeceras de seguridad en todas las respuestas y tope de tamaño para los envíos (POST).

    - nosniff: el navegador no reinterpreta un archivo con otro tipo.
    - SAMEORIGIN: otra página no puede mostrar la web dentro de un marco (clickjacking).
    - Referrer-Policy same-origin: la web no le cuenta a otros sitios desde qué página se llegó, y sí
      manda el Referer a sí misma (lo usa _exigir_misma_web)."""

    CABECERAS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"SAMEORIGIN"),
                 (b"referrer-policy", b"same-origin")]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["method"] == "POST":
            largo = dict(scope["headers"]).get(b"content-length")
            tope = MAX_BYTES_SUBIDA if scope["path"] == "/api/upload" else MAX_BYTES_JSON
            if largo is None or not largo.isdigit() or int(largo) > tope:
                cuerpo = b'{"detail":"Envio demasiado grande o sin largo declarado"}'
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(cuerpo)).encode())] + self.CABECERAS})
                return await send({"type": "http.response.body", "body": cuerpo})

        async def con_cabeceras(msg):
            if msg["type"] == "http.response.start":
                nombres = {k.lower() for k, _ in msg["headers"]}
                msg["headers"] = list(msg["headers"]) + [c for c in self.CABECERAS if c[0] not in nombres]
            await send(msg)

        await self.app(scope, receive, con_cabeceras)


# La macro manda ~36 archivos y hasta ~1,5 MB por envío: los topes dejan holgura de sobra.
MAX_BYTES_SUBIDA = 25 * 1024 * 1024
MAX_BYTES_ARCHIVO = 10 * 1024 * 1024
MAX_ARCHIVOS_SUBIDA = 200
MAX_BYTES_JSON = 1024 * 1024

app.add_middleware(ETagMiddleware)
# Las respuestas JSON (crudos de 12 h, resúmenes) se comprimen: bajan 4 a 6 veces menos datos.
# (Se agrega después del ETag para quedar por fuera: comprime lo que el ETag deja pasar.)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(SeguridadMiddleware)

# Configuración Supabase (usa variables de entorno en Render)
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")
# Clave para las cargas automáticas (script de carga PI SubirDatosPI.ps1, señales forzadas). Va en la cabecera X-Clave-Carga.
# Si la variable no está definida en Render, las cargas siguen abiertas como antes.
CLAVE_CARGA = os.getenv("CLAVE_CARGA", "")


def _clave_valida(request: Request) -> bool:
    dada = request.headers.get("x-clave-carga", "")
    return bool(CLAVE_CARGA) and hmac.compare_digest(dada.encode(), CLAVE_CARGA.encode())


def _exigir_clave(request: Request):
    """Cargas automáticas: con CLAVE_CARGA definida, sin la clave correcta se rechaza."""
    if CLAVE_CARGA and not _clave_valida(request):
        raise HTTPException(status_code=401, detail="Falta la clave de carga (cabecera X-Clave-Carga)")


def _exigir_misma_web(request: Request):
    """Envíos que hace la página (avisos, «No es problema»): la web no tiene usuarios, así que se acepta
    solo lo que viene de la propia web (Origin o Referer con el mismo host) o trae la clave de carga.
    Frena los envíos desde otros sitios y los scripts que no se identifican."""
    if _clave_valida(request):
        return
    host = (request.headers.get("host") or "").lower()
    for cab in ("origin", "referer"):
        valor = request.headers.get(cab)
        if valor:
            if urlsplit(valor).netloc.lower() == host:
                return
            break
    raise HTTPException(status_code=403, detail="Envío rechazado: debe hacerse desde la página")

# Clave del modo edición de límites de alarma (H, HH, L, LL). Va en la cabecera X-Clave-Edicion; la revisa
# solo el servidor. Sin la variable definida en Render, el modo edición queda apagado.
CLAVE_EDICION = os.getenv("CLAVE_EDICION", "")
_EDICION_FALLOS = {}            # ip -> [instantes de intentos con clave incorrecta]
EDICION_FALLOS_MAX = 5          # intentos fallidos permitidos ...
EDICION_FALLOS_SEG = 600        # ... en esta ventana; después se bloquea esa IP hasta que se vacíe


def _ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for") or ""
    return (fwd.split(",")[0].strip() or (request.client.host if request.client else "")) or "?"


def _exigir_clave_edicion(request: Request):
    """Modo edición: la clave correcta en X-Clave-Edicion, desde la propia página. Frena los intentos repetidos."""
    if not CLAVE_EDICION:
        raise HTTPException(status_code=503, detail="El modo edición no está activado: falta CLAVE_EDICION en Render")
    _exigir_misma_web(request)
    ip, ahora = _ip(request), time.time()
    fallos = [t for t in _EDICION_FALLOS.get(ip, []) if ahora - t < EDICION_FALLOS_SEG]
    if len(fallos) >= EDICION_FALLOS_MAX:
        _EDICION_FALLOS[ip] = fallos
        raise HTTPException(status_code=429, detail="Demasiados intentos con clave incorrecta. Espera 10 minutos.")
    dada = request.headers.get("x-clave-edicion", "")
    if not hmac.compare_digest(dada.encode(), CLAVE_EDICION.encode()):
        fallos.append(ahora)
        _EDICION_FALLOS[ip] = fallos
        if len(_EDICION_FALLOS) > 1000:   # recorte de seguridad
            _EDICION_FALLOS.clear()
        raise HTTPException(status_code=401, detail="Clave incorrecta")
    _EDICION_FALLOS.pop(ip, None)

supabase: Client = None


def _ejecutar(consulta, intentos: int = 3):
    """Ejecuta una consulta a Supabase reintentando si se corta la conexión.

    El cliente comparte una conexión HTTP/2; cuando Supabase la cierra (GOAWAY), fallan juntas
    todas las consultas que iban por ella (httpx.RemoteProtocolError). Reintentar abre otra."""
    for i in range(intentos):
        try:
            return consulta.execute()
        except httpx.TransportError as e:
            if i == intentos - 1:
                raise
            print(f"WARN reintentando consulta a Supabase: {type(e).__name__}: {e}")
            time.sleep(0.3 * (i + 1))
if SUPABASE_URL and SUPABASE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)

UPLOAD_DIR = Path("uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

class _StaticConCache(StaticFiles):
    """Las librerías de static/vendor (PDF, ZIP, captura) casi nunca cambian: el navegador las guarda un día
    en vez de volver a preguntar por ellas en cada informe. sensores.js se pide con su versión (?v=) y se
    guarda un año. El resto de /static sigue como antes."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        if resp.status_code != 200:
            return resp
        ruta = path.replace("\\", "/")
        if ruta.startswith("vendor/"):
            resp.headers["Cache-Control"] = "public, max-age=86400"
        elif ruta in ("sensores.js", "edicion.js") and "v=" in (scope.get("query_string") or b"").decode("latin-1"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp


app.mount("/static", _StaticConCache(directory="static"), name="static")


# Versión de la página: hash del index.html publicado. La página la trae incrustada y consulta
# /api/version cada pocos minutos; si cambió (hubo un despliegue con cambios en la página), avisa
# al usuario que recargue.
with open("static/index.html", encoding="utf-8") as _f:
    _INDEX_HTML = _f.read()
# Listas fijas de sensores (static/sensores.js): la página las pide con su versión en la URL, así el navegador
# las guarda un año y solo las vuelve a bajar cuando cambian.
with open("static/sensores.js", "rb") as _f:
    VERSION_SENSORES = hashlib.sha1(_f.read()).hexdigest()[:12]
with open("static/edicion.js", "rb") as _f:   # corazas, reglas de alarma y filas de las tablas
    VERSION_EDICION = hashlib.sha1(_f.read()).hexdigest()[:12]
VERSION_PAGINA = hashlib.sha1((_INDEX_HTML + VERSION_SENSORES + VERSION_EDICION).encode("utf-8")).hexdigest()[:12]
_INDEX_SERVIDO = _INDEX_HTML.replace("__VERSION_PAGINA__", VERSION_PAGINA).replace("__VERSION_SENSORES__", VERSION_SENSORES).replace("__VERSION_EDICION__", VERSION_EDICION)


_ETAG_INDEX = f'"{VERSION_PAGINA}"'


@app.get("/")
async def root(request: Request):
    # La página (~540 KB) se descargaba completa en cada visita. Con el ETag (la versión de la página) el
    # navegador pregunta «¿cambió?» y, si no hubo despliegue con cambios, recibe un 304 sin cuerpo.
    hdrs = {"Cache-Control": "no-cache", "ETag": _ETAG_INDEX}
    pedido = request.headers.get("if-none-match", "")
    if _ETAG_INDEX in [x.strip().removeprefix("W/") for x in pedido.split(",")]:
        return Response(status_code=304, headers=hdrs)
    return HTMLResponse(_INDEX_SERVIDO, headers=hdrs)


@app.get("/api/version")
def api_version():
    return JSONResponse({"version": VERSION_PAGINA}, headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------
# Turno de subida entre varios PC (SubirDatosPI.ps1 corre en los PC del equipo, uno sube y los
# demás quedan de respaldo). Vive en memoria: la web corre en un solo proceso, y si se reinicia
# el turno queda libre y lo toma el primer PC que pregunte (el de mejor prioridad lo recupera
# en su consulta siguiente, cada ~30 s). Prioridad: 0 = forzado, 1 = principal, 2..9 = respaldos.
# ------------------------------------------------------------------
TURNO_SEG = 180          # sin renovar en este tiempo, el turno queda libre para otro PC
TURNO_ESPERA_SEG = 45    # un PC de respaldo pregunta cada 30 s: «hace poco» es menos que esto
_turno_lock = threading.Lock()
_turno = {}              # {"equipo", "prioridad", "desde", "renovado"} (time.time())
_turno_equipos = {}      # equipo -> {"prioridad", "visto", "estado"}
_RE_EQUIPO = re.compile(r"^[A-Za-z0-9._ -]{1,64}$")


def _turno_resumen(ahora):
    activo = None
    if _turno and ahora - _turno["renovado"] < TURNO_SEG:
        activo = {"equipo": _turno["equipo"], "prioridad": _turno["prioridad"],
                  "desde_seg": int(ahora - _turno["desde"]),
                  "vence_en_seg": int(TURNO_SEG - (ahora - _turno["renovado"]))}
    equipos = [{"equipo": e, "prioridad": d["prioridad"], "estado": d["estado"], "hace_seg": int(ahora - d["visto"])}
               for e, d in sorted(_turno_equipos.items(), key=lambda x: (x[1]["prioridad"], x[0]))
               if ahora - d["visto"] < 900]
    return {"activo": activo, "equipos": equipos, "turno_seg": TURNO_SEG}


@app.post("/api/turno")
def api_turno(request: Request, datos: dict = Body(...)):
    """accion «pedir»: toma o renueva el turno si está libre, vencido, ya es suyo o trae mejor prioridad.
    accion «soltar»: lo libera (si es suyo). accion «ver»: solo informa."""
    _exigir_clave(request)
    equipo = str(datos.get("equipo") or "").strip()
    accion = str(datos.get("accion") or "pedir")
    try:
        prioridad = min(9, max(0, int(datos.get("prioridad", 1))))
    except (TypeError, ValueError):
        prioridad = 1
    if accion not in ("pedir", "soltar", "ver") or (accion != "ver" and not _RE_EQUIPO.match(equipo)):
        raise HTTPException(status_code=400, detail="Datos de turno no válidos")
    global _turno
    with _turno_lock:
        ahora = time.time()
        res = {"turno": False}
        if accion == "pedir":
            vigente = bool(_turno) and ahora - _turno["renovado"] < TURNO_SEG
            # Turno libre: si otro PC con mejor prioridad preguntó hace poco, se le deja a él
            # (pregunta cada ~30 s), para que dos respaldos no suban a la vez al tomarlo.
            mejor_espera = (not vigente) and any(
                e != equipo and d["prioridad"] < prioridad and d["estado"] != "detenido"
                and ahora - d["visto"] < TURNO_ESPERA_SEG and not (_turno and e == _turno["equipo"])
                for e, d in _turno_equipos.items())
            if not mejor_espera and (not vigente or _turno["equipo"] == equipo or prioridad < _turno["prioridad"]):
                if _turno and _turno["equipo"] == equipo and vigente:
                    _turno["renovado"] = ahora
                    _turno["prioridad"] = prioridad
                else:
                    if _turno and _turno["equipo"] != equipo:
                        res["anterior"] = {"equipo": _turno["equipo"], "hace_seg": int(ahora - _turno["renovado"])}
                        if _turno["equipo"] in _turno_equipos:
                            _turno_equipos[_turno["equipo"]]["estado"] = "respaldo"
                    print(f"TURNO: {equipo} (prioridad {prioridad}) sube los datos"
                          + (f"; antes {res['anterior']['equipo']}" if "anterior" in res else ""))
                    _turno = {"equipo": equipo, "prioridad": prioridad, "desde": ahora, "renovado": ahora}
                    res["nuevo"] = True
                res["turno"] = True
        elif accion == "soltar" and _turno and _turno["equipo"] == equipo:
            print(f"TURNO: {equipo} soltó el turno")
            _turno = {}
        if accion != "ver":
            _turno_equipos[equipo] = {"prioridad": prioridad, "visto": ahora,
                                      "estado": "sube" if res["turno"] else ("detenido" if accion == "soltar" else "respaldo")}
        res.update(_turno_resumen(ahora))
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


# Las subidas de la macro llegan varias por segundo: procesarlas a la vez satura Supabase
# (timeouts al guardar crudos y resúmenes). Se atienden de a una, como antes, sin frenar las lecturas.
_subida_lock = threading.Lock()


@app.post("/api/upload")
def upload_file(request: Request, file: Optional[UploadFile] = File(None), files: Optional[List[UploadFile]] = File(None)):
    _exigir_clave(request)
    with _subida_lock:
        return _procesar_subida(file, files)


def _procesar_subida(file, files):
    """Recibe uno ('file') o varios ('files') TXT, los procesa y guarda todo en Supabase en lote.

    Mandar varios archivos por envío reduce mucho el tiempo: el costo está en las idas y
    vueltas a Supabase, no en el procesamiento.
    """
    archivos = [f for f in ([file] if file else []) + list(files or []) if f is not None]
    if not archivos:
        raise HTTPException(status_code=400, detail="No se recibió ningún archivo")
    if len(archivos) > MAX_ARCHIVOS_SUBIDA:
        raise HTTPException(status_code=400, detail=f"Máximo {MAX_ARCHIVOS_SUBIDA} archivos por envío")

    resultados, crudos, errores = [], [], []
    datos = []
    for f in archivos:
        if not f.filename or not f.filename.endswith(".txt"):
            errores.append({"archivo": f.filename, "error": "Solo se aceptan archivos .txt"})
            continue
        dest = UPLOAD_DIR / Path(f.filename).name
        try:
            with dest.open("wb") as buffer:
                shutil.copyfileobj(f.file, buffer)
            if dest.stat().st_size > MAX_BYTES_ARCHIVO:
                errores.append({"archivo": f.filename, "error": "Archivo demasiado grande"})
                continue
            data = parse_pi_txt(dest)
            if data.get("points"):
                datos.append((f.filename, data))
        except Exception as e:
            errores.append({"archivo": f.filename, "error": f"{type(e).__name__}: {e}"})
            print(f"ERROR procesando {f.filename}: {type(e).__name__}: {e}")
        finally:
            if dest.exists():
                dest.unlink()

    # Subida incremental: la macro puede mandar solo los minutos nuevos de cada señal.
    # Se unen con los crudos guardados (últimas 12 h). Los crudos quedan en memoria al tiro (la web
    # los ve de inmediato) y los resúmenes horarios se calculan y escriben en Supabase en segundo
    # plano (_trabajador_resumenes): antes cada envío esperaba esa escritura (~12 s por envío) y,
    # como las subidas se atienden de a una, el ciclo de la macro tardaba ~2,5 min en vez de 1.
    t0 = time.time()
    try:
        previos = _crudos_previos([d.get("tag") for _, d in datos])
    except Exception as e:
        print(f"WARN leyendo crudos previos: {type(e).__name__}: {e}")
        previos = {}
    pendientes = []
    for nombre, data in datos:
        try:
            unido, primero = unir_con_previos(data, previos.get((data.get("tag") or "").upper()))
            fila = fila_crudos(unido, nombre)
            if fila:
                if primero is not None:
                    fila["_desde_nuevo"] = int((primero - _EPOCH).total_seconds())
                crudos.append(fila)
            if primero is not None:
                # la cola guarda solo el nombre y la hora del primer punto nuevo: los puntos ya quedaron en
                # memoria (guardar_crudos) y se leen de ahí al procesar
                pendientes.append(({"tag": data.get("tag"), "file": data.get("file") or nombre}, primero))
        except Exception as e:
            errores.append({"archivo": nombre, "error": f"{type(e).__name__}: {e}"})
            print(f"ERROR procesando {nombre}: {type(e).__name__}: {e}")

    if supabase and pendientes:
        try:
            guardar_crudos(crudos)
        except Exception as e:
            print(f"WARN crudos: {type(e).__name__}: {e}")
        _encolar_resumenes(pendientes)
    resultados = pendientes
    dt = time.time() - t0
    if dt > 3:
        print(f"Subida lenta: {len(archivos)} archivos en {dt:.1f} s")

    if len(archivos) == 1 and errores:
        raise HTTPException(status_code=400 if "txt" in errores[0]["error"] else 500, detail=errores[0]["error"])
    return {
        "status": "ok",
        "archivos": len(archivos),
        "procesados": len(resultados),
        "tags": [d.get("tag") for d, _ in resultados],
        "en_cola": len(_cola_res),
        "errores": errores,
    }


# ===== Resúmenes horarios en segundo plano =====
# TAG -> ({tag, file}, hora del primer punto nuevo). No se guardan puntos: al procesar se leen las 12 h de
# los crudos en memoria, que ya traen todo lo subido. (Guardar el tramo de cada archivo hizo caer el
# servidor por memoria el 12-12: al reiniciar la macro llegan las 12 h completas de las ~1.000 señales.)
# Si llega otra subida de la misma señal antes de procesarla, queda la hora más antigua de las dos, para
# recalcular todas las horas tocadas.
_cola_res = {}
_cola_lock = threading.Lock()
_cola_evento = threading.Event()
RESUMENES_CADA_SEG = 20   # 5 hasta el 16-12, 60 hasta el 17-12: las alarmas por umbral salen de aquí (prioridad del panel de alarmas).
                          # Solo se recalculan las señales con datos nuevos: un sensor lento no gasta CPU entre medio.


def _encolar_resumenes(pendientes):
    with _cola_lock:
        for data, primero in pendientes:
            tag = (data.get("tag") or "").upper()
            if not tag:
                continue
            previo = _cola_res.get(tag)
            if previo is not None:
                primero = min(previo[1], primero)
            _cola_res[tag] = (data, primero)
    _cola_evento.set()


def _procesar_cola_resumenes():
    """Calcula y escribe en Supabase los resúmenes de las señales en cola. Si la escritura falla,
    las señales vuelven a la cola (sin pisar las que llegaron después) para el siguiente intento."""
    with _cola_lock:
        lote = dict(_cola_res)
        _cola_res.clear()
    if not lote:
        _escribir_diferidas()
        return
    t0 = time.time()
    resultados = []
    motores = {}   # corriente del motor por (equipo, desde): las señales de un mismo equipo la comparten
    for tag, (data, primero) in lote.items():
        try:
            pts, desde = _tramo_a_procesar(tag, primero)
            unido = {**data, "points": [{"time": _EPOCH + timedelta(seconds=t), "value": v, "is_bad": v is None}
                                        for t, v in pts]}
            resultados.append(procesar_desde(unido, primero, **_motor_para(unido, desde, motores)))
            del unido, pts
        except Exception as e:
            print(f"ERROR resumen de {tag}: {type(e).__name__}: {e}")
    try:
        if resultados:
            guardar_en_supabase(resultados)
        _escribir_diferidas()
        _escribir_vencidos()
    except Exception as e:
        print(f"ERROR guardando resúmenes ({len(lote)} señales, se reintenta): {type(e).__name__}: {e}")
        with _cola_lock:
            for tag, (data, primero) in lote.items():
                if tag in _cola_res:   # llegó un tramo más nuevo: se queda ese, con la hora más antigua
                    nuevo, p1 = _cola_res[tag]
                    _cola_res[tag] = (nuevo, min(p1, primero))
                else:
                    _cola_res[tag] = (data, primero)
        return
    print(f"Resúmenes: {len(lote)} señales en {time.time() - t0:.1f} s")


def _trabajador_resumenes():
    while True:
        _cola_evento.wait(timeout=RESUMEN_ABIERTA_SEG / 3)   # sin subidas igual escribe las horas diferidas
        time.sleep(RESUMENES_CADA_SEG)   # junta las subidas de un bloque de la macro en un solo lote
        _cola_evento.clear()
        try:
            _procesar_cola_resumenes()
        except Exception as e:
            print(f"ERROR en el trabajador de resúmenes: {type(e).__name__}: {e}")
        finally:
            _liberar_memoria()


def guardar_en_supabase(resultados):
    """Guarda el resumen horario de uno o varios tags en la tabla 'resumenes' en lote."""
    if not supabase:
        return
    if isinstance(resultados, dict):
        resultados = [resultados]
    ahora = datetime.utcnow().isoformat()
    filas = []
    parciales = []
    abiertas = set()
    for resultado in resultados:
        _filas_resultado(resultado, ahora, filas, parciales)
        horas = [(r.get("fecha"), r.get("hora")) for r in resultado.get("registros", []) if r]
        if horas:   # la última hora con datos de la señal: la que sigue abierta
            abiertas.add(((resultado.get("tag") or "").upper(),) + max(horas, key=lambda x: (str(x[0]), x[1] or 0)))

    # Solo se escriben las horas que cambiaron: la macro manda las 12 h completas de cada señal una vez
    # por hora y casi todas sus horas quedan iguales (reescribirlas gastaba ancho de banda de Render).
    filas = [f for f in filas if _escritas.get(_clave_res(f)) != _firma_res(f)]
    parciales = [f for f in parciales if _clave_res(f) not in _escritas]
    # La hora en curso de cada señal cambia con cada subida incremental (cada pocos minutos): se escribe
    # en la base a lo más cada RESUMEN_ABIERTA_SEG. La página la ve igual al tiro (se aplica a las lecturas
    # en memoria) y se escribe completa en cuanto llega la hora siguiente, al apagar o al vencer el plazo.
    filas = _diferir_abiertas(filas, abiertas)
    _escribir_filas(filas)
    # Primera hora de cada archivo (incompleta): solo se inserta si esa hora aún no existe,
    # para no pisar la versión completa que dejó un archivo anterior.
    for i in range(0, len(parciales), 500):
        lote = parciales[i:i + 500]
        _ejecutar(supabase.table("resumenes").upsert(lote, on_conflict="tag,fecha,hora",
                                                     ignore_duplicates=True, returning=ReturnMethod.minimal))
        _res_escrito(lote, parcial=True)
        for f in lote:   # la fila ya existe en la base (esta u otra anterior): no se sabe su contenido
            _escritas.setdefault(_clave_res(f), None)


def _escribir_filas(filas: list):
    for i in range(0, len(filas), 500):
        lote = filas[i:i + 500]
        _ejecutar(supabase.table("resumenes").upsert(lote, on_conflict="tag,fecha,hora",
                                                     returning=ReturnMethod.minimal))
        _recordar_res(lote)
        _res_escrito(lote, parcial=False)
        with _dif_lock:
            for f in lote:
                k = _clave_res(f)
                _ult_abierta[k] = time.time()
                if _diferidas.get(k) is f:
                    del _diferidas[k]


# ===== Hora en curso: escritura espaciada =====
# Cada señal sube lo nuevo cada pocos minutos y su hora en curso se recalculaba y escribía en cada subida
# (~20 escrituras por señal y hora, unos 16 MB/h hacia Supabase: lo principal del ancho de banda de Render).
RESUMEN_ABIERTA_SEG = 900
_diferidas = {}      # (TAG, fecha, hora) -> fila aún no escrita en la base (ya visible en la página)
_ult_abierta = {}    # (TAG, fecha, hora) -> time.time() de su última escritura
_dif_lock = threading.Lock()


def _diferir_abiertas(filas: list, abiertas: set) -> list:
    """Filas que van ahora a la base: las horas cerradas, la hora en curso si no se escribió en los últimos
    RESUMEN_ABIERTA_SEG, y las diferidas antes cuyo plazo venció o cuya hora ya se cerró."""
    ahora = time.time()
    ya, diferir = [], []
    with _dif_lock:
        for f in filas:
            k = _clave_res(f)
            if k in abiertas and ahora - _ult_abierta.get(k, 0) < RESUMEN_ABIERTA_SEG:
                _diferidas[k] = f
                diferir.append(f)
            else:
                _diferidas.pop(k, None)
                ya.append(f)
        claves = {_clave_res(f) for f in ya}
        for k, f in list(_diferidas.items()):
            if k in claves:
                continue
            # vence el plazo, o la señal ya tiene una hora más nueva (esta quedó cerrada)
            if ahora - _ult_abierta.get(k, 0) >= RESUMEN_ABIERTA_SEG or any(
                    a[0] == k[0] and (str(a[1]), a[2] or 0) > (str(k[1]), k[2] or 0) for a in abiertas):
                ya.append(f)
        # Recorte de seguridad: claves de hace más de 3 días
        if len(_ult_abierta) > 50_000:
            limite = (date.today() - timedelta(days=3)).isoformat()
            for k in [k for k in _ult_abierta if str(k[1]) < limite]:
                del _ult_abierta[k]
    if diferir:
        _res_escrito(diferir, parcial=False)   # la página las ve aunque aún no estén en la base
    return ya


def _escribir_diferidas(todas: bool = False):
    """Escribe las horas en curso diferidas cuyo plazo venció (o todas, al apagar)."""
    if not supabase:
        return
    ahora = time.time()
    with _dif_lock:
        filas = [f for k, f in _diferidas.items()
                 if todas or ahora - _ult_abierta.get(k, 0) >= RESUMEN_ABIERTA_SEG]
    if filas:
        _escribir_filas(filas)


def _diferidas_lista() -> list:
    with _dif_lock:
        return list(_diferidas.values())


# (TAG, fecha, hora) -> firma del contenido escrito en «resumenes» (en memoria; se pierde al reiniciar,
# y entonces la primera subida completa de cada señal vuelve a escribir sus horas una vez)
_escritas = {}
_NO_FIRMA = ("archivo", "fecha_proceso")


def _clave_res(f: dict):
    return ((f.get("tag") or "").upper(), f.get("fecha"), f.get("hora"))


def _firma_res(f: dict) -> int:
    return hash(json.dumps({k: v for k, v in f.items() if k not in _NO_FIRMA}, sort_keys=True, default=str))


def _recordar_res(filas: list):
    for f in filas:
        _escritas[_clave_res(f)] = _firma_res(f)
    if len(_escritas) > 200_000:   # se olvidan las horas de hace más de 3 días
        limite = (date.today() - timedelta(days=3)).isoformat()
        for k in [k for k in _escritas if str(k[1]) < limite]:
            del _escritas[k]


def _filas_resultado(resultado: dict, ahora: str, filas: list, parciales: list):
    tag = resultado.get("tag", "")
    archivo = resultado.get("archivo", "")
    for datos in resultado.get("registros", []):
        if not datos:
            continue
        destino = parciales if datos.get("parcial_inicio") else filas
        destino.append({
            "tag": tag,
            "archivo": archivo,
            "fecha": datos.get("fecha"),
            "hora": datos.get("hora"),
            "fecha_proceso": ahora,
            "n": datos.get("n"),
            "promedio": datos.get("promedio"),
            "promedio_sin_carga": datos.get("promedio_sin_carga"),
            "promedio_con_carga": datos.get("promedio_con_carga"),
            "maximo": datos.get("maximo"),
            "minimo": datos.get("minimo"),
            "final": datos.get("final"),
            "inicio": datos.get("inicio"),
            "sobre_100_sin": datos.get("sobre_100_sin", 0),
            "sobre_100_con": datos.get("sobre_100_con", 0),
            "sobre_150_sin": datos.get("sobre_150_sin", 0),
            "sobre_150_con": datos.get("sobre_150_con", 0),
            "sobre_180_sin": datos.get("sobre_180_sin", 0),
            "sobre_180_con": datos.get("sobre_180_con", 0),
            "arranques": datos.get("arranques", 0),
            "tiempo_con_carga": datos.get("tiempo_con_carga", 0),
            "tiempo_sin_carga": datos.get("tiempo_sin_carga", 0),
            "tiempo_detenido": datos.get("tiempo_detenido", 0),
            "tiempo_sobre_100": datos.get("tiempo_sobre_100", 0),
            "tiempo_sobre_150": datos.get("tiempo_sobre_150", 0),
            "tiempo_sobre_180": datos.get("tiempo_sobre_180", 0),
            "maximo_ts": datos.get("maximo_ts"),
            "minimo_ts": datos.get("minimo_ts"),
            # Ripios (corriente de rotopala y correas)
            "detenciones_con_carga": datos.get("detenciones_con_carga", 0),
            "detenciones_vacio": datos.get("detenciones_vacio", 0),
            "maximo_partida": datos.get("maximo_partida"),
            "maximo_sin_partida": datos.get("maximo_sin_partida"),
            "sobre_alarma": datos.get("sobre_alarma", 0),
            # Torques de Spreader / Puente / Tripper: máximo positivo y máximo negativo
            "max_positivo": datos.get("max_positivo"),
            "max_negativo": datos.get("max_negativo"),   # eventos sobre la alarma (ej. orugas > 70 %)
            "peaks": datos.get("peaks"),   # lista de peaks >= 100 con hora exacta (solo corriente)
        })


def _filtro_prefijos(query, prefijos: str = None):
    """Filtra por prefijo de tag, ej. prefijos=S145SN,S140SN (un equipo o grupo de la página)."""
    lista = [p.strip() for p in (prefijos or "").split(",") if p.strip()]
    lista = [p for p in lista if p.replace("_", "").isalnum()]
    if not lista:
        return query
    return query.or_(",".join(f"tag.ilike.{p}*" for p in lista))


# Días de resúmenes horarios que guarda Supabase: una tarea pg_cron borra cada hora (al minuto 15) las filas
# con fecha anterior a hoy (Chile) - 6. Ver supabase_schema.sql. Ninguna lectura pide más que esto.
HISTORICO_DIAS = 7

PAGE_SIZE = 1000  # Supabase/PostgREST entrega como máximo 1000 filas por consulta


def _fetch_all(build_query, max_rows: int = 50000):
    """Ejecuta la consulta por páginas hasta traer todas las filas."""
    filas = []
    inicio = 0
    while inicio < max_rows:
        resp = _ejecutar(build_query().range(inicio, inicio + PAGE_SIZE - 1))
        data = resp.data or []
        filas.extend(data)
        if len(data) < PAGE_SIZE:
            break
        inicio += PAGE_SIZE
    return filas


# ===== Caché de lecturas de «resumenes» (para bajar el egress de Supabase) =====
# Las páginas piden cada 60 s el resumen del día, el panel de alarmas y la tendencia; antes cada pedido
# releía de Supabase miles de filas (~3 GB al día, sobre la cuota gratuita de 5,5 GB al mes). Este servidor
# es el único que escribe «resumenes», así que cada lectura se guarda en memoria y se mantiene al día con lo
# que se escribe (guardar_en_supabase -> _res_escrito). Por seguridad se vuelve a leer cada RES_CACHE_SEG,
# y se descarta lo que nadie pide hace RES_SIN_USO_SEG.
RES_CACHE_SEG = 12 * 3600
RES_SIN_USO_SEG = 3600
RES_MAX_ENTRADAS = 24
# Tope de filas entre todas las lecturas guardadas: el número de entradas no dice cuánta memoria ocupan
# (un día completo son ~25.000 filas; un equipo, unas pocas centenas). Se descartan las menos usadas.
RES_MAX_FILAS = 200_000
_res_lock = threading.Lock()
_res_cache = {}      # clave -> {"t", "usado", "cols", "filtro", "filas": {(TAG, fecha, hora): fila}}
_res_log = []        # [(seq, t, filas, parcial)] escrituras recientes, para las lecturas en curso
_res_seq = [0]
_TS_RES = ("fecha_proceso", "maximo_ts", "minimo_ts")


def _prefijos_fn(prefijos: str = None):
    """Igual que _filtro_prefijos («ilike prefijo*», «_» vale cualquier carácter) pero en Python."""
    lista = [p.strip().upper() for p in (prefijos or "").split(",") if p.strip()]
    lista = [re.compile(re.escape(p).replace("_", ".")) for p in lista if p.replace("_", "").isalnum()]
    if not lista:
        return lambda tag: True
    return lambda tag: any(p.match((tag or "").upper()) for p in lista)


def _res_fila(f: dict, cols) -> dict:
    """Fila escrita -> como la devolvería Supabase (columnas pedidas, fechas con zona horaria)."""
    out = {k: f.get(k) for k in cols} if cols else dict(f)
    for k in _TS_RES:
        v = out.get(k)
        if isinstance(v, str) and v and not re.search(r"(Z|[+-]\d\d:?\d\d)$", v):
            out[k] = v + "+00:00"
    return out


def _res_aplicar(e: dict, filas: list, parcial: bool):
    for f in filas:
        if not e["filtro"](f):
            continue
        k = _clave_res(f)
        if parcial and k in e["filas"]:
            continue   # igual que en la base: la hora parcial no pisa una que ya existe
        e["filas"][k] = _res_fila(f, e["cols"])


def _res_escrito(filas: list, parcial: bool):
    """Lleva a las lecturas guardadas lo que se acaba de escribir en «resumenes»."""
    ahora = time.time()
    with _res_lock:
        _res_seq[0] += 1
        _res_log.append((_res_seq[0], ahora, filas, parcial))
        while _res_log and ahora - _res_log[0][1] > 900:
            _res_log.pop(0)
        for e in _res_cache.values():
            _res_aplicar(e, filas, parcial)


def _res_desde_alarmas(d0: str) -> str:
    """Fecha de una lectura del panel de alarmas ya guardada que cubre desde d0 (o d0 si no hay)."""
    ahora = time.time()
    with _res_lock:
        bases = [c[1] for c, e in _res_cache.items()
                 if c[0] == "alarmas" and c[1] <= d0 and ahora - e["t"] < RES_CACHE_SEG]
    return max(bases) if bases else d0


def _iso_utc(ts: float) -> str:
    return datetime.utcfromtimestamp(ts).isoformat() + "+00:00"


def _res_cacheado(clave, cols, filtro, build_query, max_rows: int = 50000) -> list:
    """Filas (sin duplicados) de la consulta, desde la memoria o leyendo Supabase una vez.

    Una lectura ya guardada que vence (RES_CACHE_SEG) o que se marcó para refrescar tras un despliegue no
    se vuelve a leer completa: se piden solo las filas escritas desde entonces (fecha_proceso), que es lo
    que pudo cambiar. Releer todo en cada reinicio era lo principal del egress de Supabase."""
    ahora = time.time()
    with _res_lock:
        e = _res_cache.get(clave)
        if e and ahora - e["t"] < RES_CACHE_SEG and not e.get("refrescar"):
            e["usado"] = ahora
            return list(e["filas"].values())
        seq0 = _res_seq[0]
        desde = (e.get("refrescar") or _iso_utc(e["t"] - 600)) if e else None
    if e is not None:
        try:
            nuevas = _fetch_all(lambda: build_query().gte("fecha_proceso", desde), max_rows)
        except Exception as ex:
            print(f"WARN refrescando caché de resumenes: {type(ex).__name__}: {ex}")
            nuevas = None
        if nuevas is not None and len(nuevas) < max_rows:
            with _res_lock:
                _res_aplicar(e, _dedup_latest(nuevas), False)
                for seq, _, fs, parcial in _res_log:   # lo escrito mientras se leía
                    if seq > seq0:
                        _res_aplicar(e, fs, parcial)
                _res_aplicar(e, _diferidas_lista(), False)
                e.update(t=time.time(), usado=time.time())
                e.pop("refrescar", None)
                _res_cache[clave] = e
                return list(e["filas"].values())
    leidas = _fetch_all(build_query, max_rows)
    filas = _dedup_latest(leidas)
    if len(leidas) >= max_rows:
        return filas   # lectura cortada: no se puede mantener al día, no se guarda
    e = {"t": time.time(), "usado": time.time(), "cols": cols, "filtro": filtro,
         "filas": {_clave_res(f): f for f in filas}}
    with _res_lock:
        for seq, _, fs, parcial in _res_log:   # lo escrito mientras se leía
            if seq > seq0:
                _res_aplicar(e, fs, parcial)
        _res_aplicar(e, _diferidas_lista(), False)   # horas en curso aún no escritas en la base
        _res_cache[clave] = e
        ahora = time.time()
        for c in [c for c, x in _res_cache.items() if ahora - x["usado"] > RES_SIN_USO_SEG]:
            del _res_cache[c]
        while len(_res_cache) > RES_MAX_ENTRADAS or (
                len(_res_cache) > 1 and sum(len(x["filas"]) for x in _res_cache.values()) > RES_MAX_FILAS):
            del _res_cache[min(_res_cache, key=lambda c: _res_cache[c]["usado"])]
        return list(e["filas"].values())


def _res_refrescar_desde(ts: float):
    """Marca todas las lecturas guardadas para traer, en su próximo uso, lo escrito en la base desde ts."""
    with _res_lock:
        for e in _res_cache.values():
            e["refrescar"] = _iso_utc(ts)


def _dedup_latest(filas):
    """Quedarse solo con el registro más reciente por tag + fecha + hora."""
    latest = {}
    for r in filas:
        key = ((r.get("tag") or "").upper(), r.get("fecha"), r.get("hora"))
        prev = latest.get(key)
        if prev is None or (r.get("fecha_proceso") or "") > (prev.get("fecha_proceso") or ""):
            latest[key] = r
    return list(latest.values())


CRUDOS_HORAS = 12
_EPOCH = datetime(1970, 1, 1)


def _crudos_previos(tags) -> dict:
    """Crudos en memoria (últimas 12 h) de las señales del envío: TAG -> [[seg, valor], ...]."""
    _asegurar_mem()
    out = {}
    with _mem_lock:
        for t in {(t or "").upper() for t in tags if t}:
            e = _mem.get(t)
            if e:
                out[t] = _puntos_de(e)
    return out


def unir_con_previos(data: dict, previos):
    """Une los puntos nuevos del archivo con los crudos guardados de la señal.

    Los puntos nuevos reemplazan a los guardados en su tramo (la macro manda unos minutos
    de solape); se conserva lo guardado antes y después de ese tramo.
    Devuelve (data unida, hora del primer punto nuevo).
    """
    nuevos = sorted((p for p in data.get("points", []) if p.get("time") is not None), key=lambda p: p["time"])
    if not nuevos:
        return data, None
    primero, ultimo = nuevos[0]["time"], nuevos[-1]["time"]
    viejos = []
    for t, v in (previos or []):
        dt = _EPOCH + timedelta(seconds=t)
        if dt < primero or dt > ultimo:
            viejos.append({"time": dt, "value": v, "is_bad": v is None})
    # (el recorte a 12 h lo hace fila_crudos al guardar)
    return {**data, "points": sorted(viejos + nuevos, key=lambda p: p["time"])}, primero


def _motor_para(data: dict, desde: Optional[int] = None, cache: Optional[dict] = None) -> dict:
    """Corriente del motor del equipo del sensor (de los crudos en memoria) y sus umbrales de carga,
    para que los promedios horarios cuenten solo la operación. Si el sensor es la propia corriente,
    se usan sus puntos recién subidos.

    Con desde (segundos), la corriente se arma solo con los crudos desde ese instante (más el último punto
    y el último valor válido anteriores, que bastan para que desde ahí resulte igual que con las 12 h).
    cache guarda el resultado por (equipo, desde): depende del equipo, no del sensor."""
    tag = (data.get("tag") or "").upper()
    try:
        with _mem_lock:
            disponibles = list(_mem.keys())
        if tag not in disponibles:
            disponibles.append(tag)
        clave = (calidad._equipo(tag), desde) if (desde is not None and cache is not None) else None
        if clave is not None and clave in cache:
            return cache[clave]
        corr = calidad.corriente_del_equipo(tag, disponibles)
        if desde is None:
            propios = [(int((p["time"] - _EPOCH).total_seconds()), None if p.get("is_bad") else p.get("value"))
                       for p in data.get("points", []) if p.get("time") is not None]

        def obtener(t):
            t = (t or "").upper()
            if desde is None and t == tag:
                return propios
            with _mem_lock:
                e = _mem.get(t)
                if not e:
                    return []
                return _puntos_de(e) if desde is None else _puntos_desde(e, desde)
        res = {"motor": calidad.motor_de(tag, disponibles, obtener),
               "umbrales": umbrales_carga_motor(corr), "umbral_det": calidad.UMBRAL_DETENIDO}
        if clave is not None:
            cache[clave] = res
        return res
    except Exception as e:
        print(f"WARN motor de {tag}: {type(e).__name__}: {e}")
        return {}


# Margen hacia atrás con que se arma la corriente del motor antes del primer punto que se procesa.
MARGEN_MOTOR_SEG = 3600


def _puntos_desde(e: dict, desde: int) -> list:
    """Puntos de una entrada desde el instante desde, más el último punto anterior y el último valor
    válido anterior: el estado de la señal en cualquier instante >= desde queda igual que con todo."""
    ts, vs = e["t"], e["v"]
    i = bisect_left(ts, desde)
    j = i - 1
    while j >= 0 and vs[j] != vs[j]:   # NaN = Bad Input
        j -= 1
    idx = ([j] if 0 <= j < i - 1 else []) + ([i - 1] if i > 0 else []) + list(range(i, len(ts)))
    return [(ts[k], None if vs[k] != vs[k] else vs[k]) for k in idx]


def _tramo_a_procesar(tag: str, primero):
    """Puntos [(seg, valor), ...] que necesita procesar_desde (la hora del primer punto nuevo en adelante,
    10 min previos y al menos 5 puntos antes) y el instante desde el que armar la corriente del motor.
    Antes se convertían las 12 h de cada señal y se armaba el motor con 12 h en cada lote (~15 s de CPU
    por lote): ahora solo el tramo que cambia."""
    with _mem_lock:
        e = _mem.get(tag)
        if not e or not len(e["t"]):
            return [], None
        if primero is None:
            return _puntos_de(e), None
        ts = e["t"]
        hora0 = int((primero.replace(minute=0, second=0, microsecond=0) - _EPOCH).total_seconds())
        ctx = hora0 - 600
        i = min(bisect_left(ts, ctx), max(0, bisect_left(ts, hora0) - 5))
        pts = [(ts[k], None if e["v"][k] != e["v"][k] else e["v"][k]) for k in range(i, len(ts))]
    inicio = min(ctx, pts[0][0]) if pts else ctx
    desde = (inicio - MARGEN_MOTOR_SEG) // 3600 * 3600   # en horas cerradas: las señales del lote comparten motor
    return pts, desde


def procesar_desde(data: dict, primero, **motor):
    """Resumen horario solo de las horas desde la del primer punto nuevo. Se procesan además
    10 min previos como contexto (arranques, peaks sin carga), pero esa hora no se guarda."""
    if primero is None:
        return procesar_tag_completo(data, **motor)
    hora0 = primero.replace(minute=0, second=0, microsecond=0)
    ctx = hora0 - timedelta(minutes=10)
    # Contexto: los 10 min previos y, además, al menos los 5 últimos puntos antes de la hora
    # (PI guarda por excepción: un motor detenido largo rato puede no tener puntos en 10 min)
    antes = [p for p in data["points"] if p["time"] < hora0]
    previos = [p for p in antes if p["time"] >= ctx]
    if len(previos) < 5:
        previos = antes[-5:]
    sub = {**data, "points": previos + [p for p in data["points"] if p["time"] >= hora0]}
    res = procesar_tag_completo(sub, **motor)
    desde = (hora0.date().isoformat(), hora0.hour)
    res["registros"] = [r for r in res.get("registros", []) if (r.get("fecha"), r.get("hora")) >= desde]
    return res


# ===== Crudos de 12 h en memoria, con respaldo comprimido en crudos_ultimo =====
# Cada señal tiene ~70 kB de puntos (12 h). Escribirlos en Supabase en cada subida gastaba el
# ancho de banda de Render (lo que sale del servidor hacia Supabase se cobra: llegó a 400-600 MB/h)
# y el Disk IO de Supabase. Ahora los crudos viven en la memoria del servidor (arreglos compactos,
# ~16 bytes por punto) y la base es solo un respaldo para reiniciar: cada señal se escribe como
# máximo cada CRUDOS_ESCRITURA_SEG, comprimida (columna puntos_z), y todas al apagar.
# Si el servidor se cae sin apagarse bien no se pierde nada importante: la macro manda las 12 h
# completas de cada señal cada 3 horas.
# Cada señal con cambios se respalda a lo más cada 3 horas (todo el respaldo comprimido pesa
# ~4 MB). El respaldo al apagar no siempre alcanza a terminar antes de que Render corte el proceso.
CRUDOS_ESCRITURA_SEG = 3 * 3600   # antes 1 h: la macro igual manda las 12 h completas de cada señal cada 3 h
_mem = {}               # TAG -> {"meta": {tag, archivo, subido_en}, "t": array('q'), "v": array('d')}
_sucios = set()         # señales con cambios aún no respaldados en la base
_ult_escritura = {}     # TAG -> time.time() de la última escritura en la base
_mem_lock = threading.RLock()
_carga = {"ok": False, "t": 0.0, "inicio": time.time()}
_carga_lock = threading.Lock()
_NAN = float("nan")


def _mezclar(base, tramo):
    """Puntos guardados + tramo nuevo (el tramo reemplaza lo guardado en su rango), recortado a 12 h."""
    if not tramo:
        return list(base or [])
    t0, t1 = tramo[0][0], tramo[-1][0]
    pts = [p for p in (base or []) if p[0] < t0 or p[0] > t1] + list(tramo)
    pts.sort(key=lambda p: p[0])
    limite = pts[-1][0] - CRUDOS_HORAS * 3600
    return [p for p in pts if p[0] >= limite]


def _entrada(meta: dict, puntos) -> dict:
    ts = array("q", (int(p[0]) for p in puntos))
    vs = array("d", (_NAN if p[1] is None else float(p[1]) for p in puntos))
    return {"meta": {"tag": meta.get("tag"), "archivo": meta.get("archivo"), "subido_en": meta.get("subido_en")},
            "t": ts, "v": vs}


def _puntos_de(e: dict, T: dict = None, V: dict = None) -> list:
    """Puntos [(seg, valor|None), ...] de una entrada. T y V comparten instantes y valores repetidos
    (el detector de calidad recorre ~1,5 M de puntos: así baja la memoria)."""
    if T is None:
        return [(t, None if v != v else v) for t, v in zip(e["t"], e["v"])]
    return [(T.setdefault(t, t), None if v != v else V.setdefault(v, v)) for t, v in zip(e["t"], e["v"])]


def _fila_de(e: dict, puntos=None) -> dict:
    ts = e["t"]
    fila = dict(e["meta"], n=len(ts), puntos=_puntos_de(e) if puntos is None else puntos)
    if len(ts):
        fila["desde"] = (_EPOCH + timedelta(seconds=ts[0])).isoformat()
        fila["hasta"] = (_EPOCH + timedelta(seconds=ts[-1])).isoformat()
    return fila


def _codificar(e: dict) -> str:
    """Puntos -> JSON con tiempos en diferencias -> zlib -> base64 (~10 veces más chico)."""
    ts, vs = e["t"], e["v"]
    dt = [ts[0]] + [b - a for a, b in zip(ts, ts[1:])] if len(ts) else []
    s = json.dumps({"dt": dt, "v": [None if v != v else v for v in vs]}, separators=(",", ":"))
    return base64.b64encode(zlib.compress(s.encode(), 9)).decode()


def _decodificar(z: str) -> list:
    d = json.loads(zlib.decompress(base64.b64decode(z)))
    t, out = 0, []
    for a, v in zip(d.get("dt") or [], d.get("v") or []):
        t += a
        out.append((t, v))
    return out


def _cargar_mem():
    """Trae de la base el respaldo de los crudos (una vez al arrancar, en páginas chicas)."""
    cargadas, inicio = {}, 0
    while True:
        q = supabase.table("crudos_ultimo").select("tag,archivo,subido_en,puntos,puntos_z")
        pagina = _ejecutar(q.order("tag").range(inicio, inicio + 99)).data or []
        for f in pagina:
            tag = (f.get("tag") or "").upper()
            pts = _decodificar(f["puntos_z"]) if f.get("puntos_z") else (f.get("puntos") or [])
            if tag and pts:
                cargadas[tag] = _entrada(f, pts)
        if len(pagina) < 100:
            break
        inicio += 100
    with _mem_lock:
        for tag, e in cargadas.items():
            actual = _mem.get(tag)
            if actual is None:
                _mem[tag] = e
            else:   # llegaron subidas antes de terminar la carga: lo nuevo manda sobre el respaldo
                _mem[tag] = _entrada(actual["meta"], _mezclar(_puntos_de(e), _puntos_de(actual)))
    print(f"Crudos cargados desde la base: {len(cargadas)} señales")


def _ts_utc(s) -> float:
    """subido_en (ISO, con o sin zona; sin zona es UTC) -> segundos."""
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return 0.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=ZoneInfo("UTC"))
    return d.timestamp()


def _recargar_cambiados():
    """Segunda lectura tras un despliegue: la instancia anterior respalda al apagarse las señales que aún no
    había escrito. Antes se volvían a leer los crudos de todas las señales; ahora se lee la lista de
    (tag, subido_en) y se traen solo las que en la base son más nuevas que lo que hay en memoria."""
    lista, inicio = [], 0
    while True:
        pagina = _ejecutar(supabase.table("crudos_ultimo").select("tag,subido_en")
                           .order("tag").range(inicio, inicio + 999)).data or []
        lista += pagina
        if len(pagina) < 1000:
            break
        inicio += 1000
    with _mem_lock:
        en_mem = {t: _ts_utc(e["meta"].get("subido_en")) for t, e in _mem.items()}
    cambiados = [f["tag"] for f in lista if f.get("tag")
                 and _ts_utc(f.get("subido_en")) > en_mem.get(f["tag"].upper(), -1.0)]
    cargadas = {}
    for i in range(0, len(cambiados), 50):
        q = supabase.table("crudos_ultimo").select("tag,archivo,subido_en,puntos,puntos_z").in_("tag", cambiados[i:i + 50])
        try:
            filas = _ejecutar(q).data or []
        except Exception as ex:
            print(f"WARN recargando crudos ({len(cambiados[i:i + 50])} señales): {type(ex).__name__}: {ex}")
            continue
        for f in filas:
            tag = (f.get("tag") or "").upper()
            pts = _decodificar(f["puntos_z"]) if f.get("puntos_z") else (f.get("puntos") or [])
            if tag and pts:
                cargadas[tag] = _entrada(f, pts)
    with _mem_lock:
        for tag, e in cargadas.items():
            actual = _mem.get(tag)
            # la base trae lo que escribió la instancia anterior; lo subido a esta desde que arrancó manda en su tramo
            _mem[tag] = e if actual is None else _entrada(e["meta"], _mezclar(_puntos_de(e), _puntos_de(actual)))
    print(f"Crudos recargados tras el despliegue: {len(cargadas)} de {len(lista)} señales cambiaron")


def _asegurar_mem():
    """Carga el respaldo si aún no se cargó (si Supabase falla, reintenta cada 30 s)."""
    if _carga["ok"] or not supabase:
        return
    with _carga_lock:
        if _carga["ok"] or time.time() - _carga["t"] < 30:
            return
        _carga["t"] = time.time()
        try:
            _cargar_mem()
            _carga["ok"] = True
        except Exception as e:
            print(f"WARN cargando crudos desde la base: {type(e).__name__}: {e}")
        finally:
            _liberar_memoria()


def guardar_crudos(filas: list):
    """Guarda en memoria los crudos de cada señal (una fila por tag con sus 12 h)."""
    with _mem_lock:
        for f in filas:
            if f and f.get("puntos"):
                tag = f["tag"].upper()
                _mem[tag] = _entrada(f, f["puntos"])
                _sucios.add(tag)
                if not _alarmas_tags or tag in _alarmas_tags:
                    _alarmas_nuevo[0] = True


def _escribir_respaldo(solo_vencidos: bool, maximo: int = None):
    """Escribe en la base (comprimidos) los crudos con cambios: todos, o los que no se escriben
    hace CRUDOS_ESCRITURA_SEG."""
    if not supabase or not _carga["ok"]:
        return   # sin el respaldo cargado se pisarían en la base las 12 h con un tramo corto
    ahora = time.time()
    with _mem_lock:
        tags = [t for t in _sucios
                if not solo_vencidos or ahora - _ult_escritura.get(t, _carga["inicio"]) >= CRUDOS_ESCRITURA_SEG]
        tags = tags[:maximo] if maximo else tags
        filas = []
        for t in tags:
            e = _mem.get(t)
            if e:
                filas.append(_fila_de(e, puntos=[]) | {"puntos_z": _codificar(e)})
    for i in range(0, len(filas), 50):
        lote = filas[i:i + 50]
        _ejecutar(supabase.table("crudos_ultimo").upsert(lote, on_conflict="tag", returning=ReturnMethod.minimal))
        with _mem_lock:
            for f in lote:
                _ult_escritura[f["tag"].upper()] = ahora
                _sucios.discard(f["tag"].upper())


def _escribir_vencidos():
    """Respaldo gradual: de a 40 señales por subida."""
    _escribir_respaldo(True, 40)


def _cargar_al_iniciar():
    _asegurar_mem()
    # En un despliegue la instancia anterior respalda sus crudos al apagarse, después de que esta ya
    # leyó la base: se vuelve a leer unos minutos después y se suma lo que faltaba (lo nuevo manda).
    time.sleep(180)
    # la instancia anterior pudo escribir resúmenes después de las primeras lecturas: se traen solo esas filas
    _res_refrescar_desde(_carga["inicio"] - 300)
    try:
        _recargar_cambiados()
    except Exception as e:
        print(f"WARN recargando crudos desde la base: {type(e).__name__}: {e}")
    finally:
        _liberar_memoria()


def _al_iniciar():
    if supabase:
        threading.Thread(target=_cargar_al_iniciar, daemon=True).start()
        threading.Thread(target=_trabajador_resumenes, daemon=True).start()
        threading.Thread(target=_trabajador_alarmas, daemon=True).start()


def _al_apagar():
    if supabase:
        try:
            _procesar_cola_resumenes()   # resúmenes que aún estaban en cola
            _escribir_diferidas(todas=True)   # y las horas en curso aún no escritas
        except Exception as e:
            print(f"WARN resúmenes pendientes al apagar: {type(e).__name__}: {e}", flush=True)
        try:
            t0 = time.time()
            n = len(_sucios)
            print(f"Respaldando {n} señales al apagar…", flush=True)
            _escribir_respaldo(False)
            print(f"Crudos respaldados al apagar ({n} señales, {time.time() - t0:.1f} s)", flush=True)
        except Exception as e:
            print(f"WARN respaldando crudos al apagar: {type(e).__name__}: {e}", flush=True)


def _crudos_mem(prefijos: str = None, lista=None, compactar: bool = False, desde: Optional[int] = None) -> list:
    """Filas de crudos desde la memoria, filtradas como antes en la base (prefijos de tag o lista)."""
    _asegurar_mem()
    pref = [p.strip().upper() for p in (prefijos or "").split(",") if p.strip()]
    # Igual que el filtro «ilike prefijo*» que se usaba en la base: «_» vale cualquier carácter
    pref = [re.compile(re.escape(p).replace("_", ".")) for p in pref if p.replace("_", "").isalnum()]
    quiero = {t.upper() for t in (lista or [])}
    T, V = ({}, {}) if compactar else (None, None)
    filas = []
    with _mem_lock:
        for tag in sorted(_mem):
            if quiero and tag not in quiero:
                continue
            if pref and not any(p.match(tag) for p in pref):
                continue
            e = _mem[tag]
            if desde is not None:   # solo lo posterior a desde
                i = bisect_right(e["t"], desde)
                if i >= len(e["t"]):
                    continue
                filas.append(_fila_de(e, [(e["t"][k], None if e["v"][k] != e["v"][k] else e["v"][k])
                                          for k in range(i, len(e["t"]))]))
                continue
            filas.append(_fila_de(e, _puntos_de(e, T, V) if compactar else None))
    return filas


def fila_crudos(data: dict, archivo: str):
    """Fila de crudos_ultimo con las últimas 12 h del archivo subido.

    Los tiempos de PI vienen en hora local sin zona; se guardan como segundos
    desde 1970 tratando esa hora local como si fuera UTC (el navegador la
    vuelve a convertir a hora local sin desfase).
    """
    tag = (data.get("tag") or "").strip()
    pts = [p for p in data.get("points", []) if p.get("time") is not None]
    if not tag or not pts:
        return None
    pts.sort(key=lambda p: p["time"])
    hasta = pts[-1]["time"]
    desde = hasta - timedelta(hours=CRUDOS_HORAS)
    puntos = []
    es_corr = calidad._es_corriente(tag)
    for p in pts:
        if p["time"] < desde:
            continue
        v = p.get("value")
        if p.get("detenido") and es_corr:
            v = 0.0   # corriente en estado DETENIDO = motor detenido (0 %), no es falla de señal
        elif p.get("is_bad"):
            v = None
        puntos.append([int((p["time"] - _EPOCH).total_seconds()),
                       None if v is None else round(float(v), 3)])
    return {
        "tag": tag,
        "archivo": archivo,
        "subido_en": datetime.utcnow().isoformat(),
        "desde": max(desde, pts[0]["time"]).isoformat(),
        "hasta": hasta.isoformat(),
        "n": len(puntos),
        "puntos": puntos,
    }


@app.get("/api/crudos")
def crudos(tags: str = None, prefijos: str = None, desde: Optional[int] = None):
    """Datos crudos del último archivo subido por señal (últimas 12 h).

    Con desde (segundos, como los de «puntos») se entregan solo los puntos posteriores y solo las señales
    que tienen alguno: la tendencia en vivo pide lo nuevo cada 15 s sin repetir las 12 h."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    lista = [t.strip() for t in (tags or "").split(",") if t.strip()]
    filas = _crudos_mem(prefijos, lista, desde=desde)
    return JSONResponse(content={"crudos": filas})


_calidad_cache = {"t": 0.0, "data": None}
_alarmas_cache = {"t": 0.0, "data": None}
# La calidad de señal recorre todos los crudos en memoria con todas sus reglas (lo más pesado) y se
# revisa poco: cada 10 min. Las alarmas inteligentes y el chancador primario usan pocas señales y deben
# avisar a tiempo. (16-12: prioridad a las tendencias en vivo. 17-12: prioridad al panel de alarmas.)
# Las alarmas siguen la llegada de datos: se recalculan cuando llega un dato nuevo de alguna señal que usan,
# con a lo más un cálculo cada ALARMAS_MIN_SEG, y al menos cada ALARMAS_CADA_SEG aunque no llegue nada (las
# alarmas «en curso» y los avisos SAP cambian con el tiempo). Solo mientras alguien tiene la página abierta.
CALIDAD_CADA_SEG = 600   # 120 hasta el 16-12 (calidad + alarmas juntas)
ALARMAS_CADA_SEG = 60
ALARMAS_MIN_SEG = 20     # los sensores entregan cada 5-20 s y las alarmas trabajan con medianas por minuto
ALARMAS_ACTIVA_SEG = 120 # se sigue calculando mientras la página preguntó hace menos de esto
_alarmas_tags = set()    # señales cuyos puntos leyó el último cálculo de alarmas
_alarmas_nuevo = [True]  # llegó un dato nuevo de esas señales desde el último cálculo
_alarmas_consulta = [0.0]
_limites_cache = {"t": 0.0, "data": None}


def _limites_calidad():
    """Límites del detector desde la tabla calidad_limites (cache 5 min). Si falla, usa los por defecto."""
    if time.time() - _limites_cache["t"] < 300 and _limites_cache["data"] is not None:
        return _limites_cache["data"]
    try:
        filas = _ejecutar(supabase.table("calidad_limites").select("*")).data or []
        data = {(f.get("tag") or "").upper(): f for f in filas}
    except Exception as e:
        print(f"WARN calidad_limites: {type(e).__name__}: {e}")
        data = {}
    _limites_cache.update(t=time.time(), data=data)
    return data


def _liberar_memoria():
    """Devuelve al sistema la memoria ya liberada (evita que el proceso crezca hasta el límite)."""
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


_setting_cache = {"t": 0.0, "data": None}


def _historial_setting():
    """Resúmenes horarios de los settings (ZI) de los chancadores 2rios y 3rios de los últimos 30 días,
    para la última modificación del setting en la alarma de peaks cuando no está en los crudos (cache 6 h:
    los crudos ya cubren las últimas 12 h)."""
    if time.time() - _setting_cache["t"] < 6 * 3600 and _setting_cache["data"] is not None:
        return _setting_cache["data"]
    tags = sorted(set(alarmas_inteligentes.ZI_CHANCADOR.values()))
    desde = (date.today() - timedelta(days=HISTORICO_DIAS)).isoformat()
    try:
        filas = _fetch_all(lambda: supabase.table("resumenes")
                           .select("tag,fecha,hora,inicio,final,minimo,maximo,maximo_ts,minimo_ts")
                           .in_("tag", tags).gte("fecha", desde).order("fecha").order("hora").order("tag"))
        data = {}
        for f in filas:
            data.setdefault((f.get("tag") or "").upper(), []).append(f)
    except Exception as e:
        print(f"WARN historial setting: {type(e).__name__}: {e}")
        data = _setting_cache["data"] or {}
    _setting_cache.update(t=time.time(), data=data)
    return data


_prim_hist_cache = {"t": 0.0, "data": None}


def _historial_primario():
    """Mediana de 30 días de PIT020 y FIT020 del primario (promedio horario con carga de «resumenes»), para la
    regla de restricción en el circuito de alta presión (cache 6 h)."""
    if time.time() - _prim_hist_cache["t"] < 6 * 3600 and _prim_hist_cache["data"] is not None:
        return _prim_hist_cache["data"]
    tags = ["S110CR01:PIT020", "S110CR01:FIT020"]
    desde = (date.today() - timedelta(days=HISTORICO_DIAS)).isoformat()
    data = {}
    try:
        filas = _fetch_all(lambda: supabase.table("resumenes").select("tag,fecha,hora,promedio,promedio_con_carga")
                           .in_("tag", tags).gte("fecha", desde).order("fecha").order("hora").order("tag"))
        for t in tags:
            vs = sorted(v for v in ((f.get("promedio_con_carga") if f.get("promedio_con_carga") is not None else f.get("promedio"))
                                    for f in filas if (f.get("tag") or "").upper() == t.upper()) if v is not None)
            if len(vs) >= 24 * 7:   # al menos una semana de horas
                data[t] = vs[len(vs) // 2]
    except Exception as e:
        print(f"WARN historial primario: {type(e).__name__}: {e}")
        data = _prim_hist_cache["data"] or {}
    _prim_hist_cache.update(t=time.time(), data=data)
    return data


def _con_aviso_sap():
    """Sensores con aviso SAP abierto (o señal forzada en DGM): falla conocida, no entran a ninguna alarma
    inteligente. Si el aviso está en una señal clave (ej. corriente), esa alarma no se calcula mientras siga abierto."""
    try:
        return {(f.get("tag") or "").upper() for f in _avisos_estado()["abiertos"]} if supabase else set()
    except Exception as e:
        print(f"WARN avisos para alarmas: {type(e).__name__}: {e}")
        return set()


def _calcular_calidad():
    filas = _crudos_mem(compactar=True)
    data = calidad.evaluar_todo(filas, _limites_calidad())
    del filas
    _calidad_cache.update(t=time.time(), data=data)
    _liberar_memoria()
    return data


class _FilaLeida(dict):
    """Fila de crudos que anota en `usados` las señales cuyos puntos leyó el cálculo de alarmas."""
    __slots__ = ("usados",)

    def get(self, k, d=None):
        if k == "puntos":
            self.usados.add((dict.get(self, "tag") or "").upper())
        return dict.get(self, k, d)

    def __getitem__(self, k):
        if k == "puntos":
            self.usados.add((dict.get(self, "tag") or "").upper())
        return dict.__getitem__(self, k)


def _leida(f: dict, usados: set) -> dict:
    x = _FilaLeida(f)
    x.usados = usados
    return x


def _calcular_alarmas():
    """Alarmas inteligentes y chancador primario (detenciones, estándares y riesgo mecánico)."""
    _alarmas_nuevo[0] = False   # lo que llegue desde ahora vuelve a marcarlo
    filas = _crudos_mem(compactar=True)
    con_aviso = _con_aviso_sap()
    usados = set()
    filas_al = [_leida(f, usados) for f in filas if not con_aviso or (f.get("tag") or "").upper() not in con_aviso]
    data = {"generado": datetime.now(timezone.utc).isoformat()}
    _limites_editados()   # deja en alarmas_inteligentes los límites editados vigentes
    reglas = _reglas_vigentes()   # y los ajustes editados de las alarmas inteligentes
    try:
        data["alarmas_inteligentes"] = alarmas_inteligentes.evaluar_todo(filas_al, _historial_setting() if supabase else None, con_aviso)
    except Exception as e:   # una falla aquí no debe dejar sin el panel del primario
        print(f"WARN alarmas inteligentes: {type(e).__name__}: {e}")
        data["alarmas_inteligentes"] = []
    try:
        reemplazos = {}
        data["alarmas_inteligentes"].extend(reglas_alarma.evaluar_reglas(filas_al, reglas, reemplazos))
        data["reemplazos"] = reemplazos
    except Exception as e:
        print(f"WARN reglas de alarma: {type(e).__name__}: {e}")
    try:
        p = _polines_vigentes()
        polines.agregar_a_alarmas(data["alarmas_inteligentes"], p["criticos"], p["semana"], p.get("emitido"),
                                  datetime.now(ZoneInfo("America/Santiago")).date())
    except Exception as e:
        print(f"WARN polines en alarmas: {type(e).__name__}: {e}")
    try:
        prim = primario_eventos.evaluar_primario(filas_al, _historial_primario() if supabase else None)
        data["alarmas_inteligentes"].extend(prim.pop("alarmas", []))
        data["primario"] = prim
    except Exception as e:
        print(f"WARN primario: {type(e).__name__}: {e}")
        data["primario"] = dict(disponible=False, motivo=f"Error al evaluar: {type(e).__name__}")
    try:
        data["alarmas_inteligentes"] = reglas_alarma.filtrar_incluidas(
            data["alarmas_inteligentes"], {k: v["datos"] for k, v in _config_pagina()["incluida"].items()})
    except Exception as e:
        print(f"WARN alarmas incluidas: {type(e).__name__}: {e}")
    del filas, filas_al
    if usados:
        _alarmas_tags.clear()
        _alarmas_tags.update(usados)
    _alarmas_cache.update(t=time.time(), data=data)
    _liberar_memoria()
    return data


def _refrescar_calidad():
    try:
        _calcular_calidad()
    except Exception as e:
        print(f"WARN calidad: {type(e).__name__}: {e}")
    finally:
        _calidad_lock.release()


def _refrescar_alarmas():
    try:
        _calcular_alarmas()
    except Exception as e:
        print(f"WARN alarmas: {type(e).__name__}: {e}")
    finally:
        _alarmas_lock.release()


_calidad_lock = threading.Lock()
_alarmas_lock = threading.Lock()


def _trabajador_alarmas():
    """Recalcula las alarmas cuando llegan datos nuevos de sus señales (cada ALARMAS_MIN_SEG como mucho), solo
    mientras alguien tiene la página abierta: la página pregunta cada 5 s por /api/alarmas_version."""
    while True:
        time.sleep(2)
        ahora = time.time()
        if ahora - _alarmas_consulta[0] > ALARMAS_ACTIVA_SEG:
            continue
        edad = ahora - _alarmas_cache["t"]
        if edad < ALARMAS_MIN_SEG or (not _alarmas_nuevo[0] and edad < ALARMAS_CADA_SEG):
            continue
        if _alarmas_lock.acquire(blocking=False):
            _refrescar_alarmas()   # suelta el lock


# ===== Retroalimentación del usuario sobre los problemas de señal =====
# Cada respuesta se guarda (tabla calidad_feedback, solo se agregan filas: queda el historial para
# mejorar el detector). Vale la última respuesta por (tag, regla):
#   falso     -> «No es problema»: ese tipo de problema deja de mostrarse en esa señal
#   real      -> confirmado como problema real (se sigue mostrando, marcado como confirmado)
#   reactivar -> deshace un «No es problema»
# Regla «manual»: el usuario envía un sensor desde el panel de alarmas al de problemas de señal
# (real = enviado, falso/reactivar = retirado). Regla «a_alarmas»: al revés, el sensor se envía al panel
# de alarmas y sus problemas de señal dejan de mostrarse mientras esté enviado.
VEREDICTOS = {"real", "falso", "reactivar"}
_feedback_cache = {"t": 0.0, "data": None}


def _feedback_vigente() -> dict:
    """{(TAG, regla): última fila} (cache 1 h: solo este servidor escribe la tabla y al guardar una
    respuesta se invalida; antes se releía cada 30 s)."""
    if time.time() - _feedback_cache["t"] < 3600 and _feedback_cache["data"] is not None:
        return _feedback_cache["data"]
    try:
        filas = _fetch_all(lambda: supabase.table("calidad_feedback").select("*").order("creado_en").order("id"))
    except Exception as e:
        print(f"WARN calidad_feedback: {type(e).__name__}: {e}")
        return _feedback_cache["data"] or {}
    data = {}
    for f in filas:
        data[((f.get("tag") or "").upper(), f.get("regla") or "")] = f
    _feedback_cache.update(t=time.time(), data=data)
    return data


def _aplicar_feedback(data: dict) -> dict:
    """Quita los problemas marcados «No es problema» y marca los confirmados; recalcula el estado."""
    fb = _feedback_vigente()
    if not fb or not data:
        return data
    manuales = {t: f for (t, r), f in fb.items() if r == "manual" and f.get("veredicto") == "real"}
    a_alarmas = {t for (t, r), f in fb.items() if r == "a_alarmas" and f.get("veredicto") == "real"}
    existentes = {(x.get("tag") or "").upper() for x in data.get("senales") or []}
    nuevas = [{"tag": t, "estado": "ok", "ultimo": None, "problemas": []} for t in manuales if t not in existentes]
    senales = []
    for s in list(data.get("senales") or []) + nuevas:
        tag = (s.get("tag") or "").upper()
        if tag in manuales:
            f = manuales[tag]
            s = dict(s, problemas=[{"regla": "manual", "nivel": "crit" if f.get("nivel") == "crit" else "warn", "activo": True, "confirmado": True,
                                    "detalle": f.get("detalle") or "marcado por el usuario",
                                    "desde": None, "hasta": None}] + list(s.get("problemas") or []))
        probs, descartados = [], []
        for p in s.get("problemas") or []:
            v = None if p.get("regla") == "manual" else fb.get((tag, p.get("regla") or ""))
            ver = v.get("veredicto") if v else None
            if ver == "falso" or (tag in a_alarmas and p.get("regla") != "manual"):
                descartados.append(p)
            else:
                probs.append(dict(p, confirmado=True) if ver == "real" else p)
        if descartados or tag in manuales:
            activos = [p for p in probs if p.get("activo")]
            estado = ("crit" if any(p.get("nivel") == "crit" for p in activos)
                      else "warn" if activos else "hist" if probs else "ok")
            s = dict(s, problemas=probs, descartados=descartados, estado=estado)
        elif any(p.get("confirmado") for p in probs):
            s = dict(s, problemas=probs)
        senales.append(s)
    return dict(data, senales=senales)


@app.post("/api/calidad/feedback")
def calidad_feedback(request: Request, datos: dict = Body(...)):
    """Guarda la respuesta del usuario sobre un problema: {tag, regla, veredicto, nivel?, detalle?}."""
    _exigir_misma_web(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    tag = str(datos.get("tag") or "").strip()
    regla = str(datos.get("regla") or "").strip()
    veredicto = str(datos.get("veredicto") or "").strip()
    if not tag or not regla or veredicto not in VEREDICTOS or len(tag) > 100 or len(regla) > 40:
        raise HTTPException(status_code=400, detail="Faltan tag, regla o veredicto (real, falso, reactivar)")
    fila = dict(tag=tag.upper(), regla=regla, veredicto=veredicto,
                nivel=str(datos.get("nivel") or "")[:20] or None, detalle=str(datos.get("detalle") or "")[:500] or None)
    _ejecutar(supabase.table("calidad_feedback").insert(fila, returning=ReturnMethod.minimal))
    _feedback_cache.update(t=0.0)
    return {"ok": True}


@app.get("/api/calidad/feedback")
def calidad_feedback_lista():
    """Respuestas vigentes (última por señal y regla), para la lista de «No es problema»."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    vig = [f for f in _feedback_vigente().values() if f.get("veredicto") != "reactivar"]
    vig.sort(key=lambda f: f.get("creado_en") or "", reverse=True)
    return {"feedback": vig}


# ===== Avisos SAP de sensores =====
# Tabla «avisos_sap» de solo inserción (como calidad_feedback): cada fila es un evento sobre una señal
# (accion «abrir» con su número de aviso, o «solucionar»). La última fila de cada señal manda: si es
# «abrir», la señal tiene un aviso abierto y sale del panel de problemas de señal y del de alarmas.
# La tabla es chica y solo este servidor la escribe: se lee una vez y queda en memoria hasta el próximo cambio.
# El orden de los eventos es el de inserción (id). «creado_en» es la fecha de apertura del aviso: la de
# creación en SAP si se ingresó (mediodía de Chile de ese día) o la del registro en la web.
AVISO_ACCIONES = {"abrir", "solucionar"}
AVISOS_SOLUCIONADOS_DIAS = 30
_avisos_cache = {"t": 0.0, "filas": None}


def _avisos_filas() -> list:
    if time.time() - _avisos_cache["t"] < 3600 and _avisos_cache["filas"] is not None:
        return _avisos_cache["filas"]
    try:
        filas = _fetch_all(lambda: supabase.table("avisos_sap").select("*").order("id"))
    except Exception as e:
        print(f"WARN avisos_sap: {type(e).__name__}: {e}")
        return _avisos_cache["filas"] or []
    _avisos_cache.update(t=time.time(), filas=filas)
    return filas


def _avisos_estado() -> dict:
    """{abiertos: [...], solucionados: [...]} con la última fila de cada señal. Los solucionados
    (últimos AVISOS_SOLUCIONADOS_DIAS días) traen el número y la fecha en que se abrió."""
    ultima, apertura = {}, {}
    for f in _avisos_filas():
        tag = (f.get("tag") or "").upper()
        if f.get("accion") == "abrir":
            apertura[tag] = f
        ultima[tag] = f
    limite = (datetime.utcnow() - timedelta(days=AVISOS_SOLUCIONADOS_DIAS)).isoformat()
    abiertos, solucionados = [], []
    for tag, f in ultima.items():
        a = apertura.get(tag) or {}
        if f.get("accion") == "abrir":
            abiertos.append(dict(f, tag=tag, abierto_en=f.get("creado_en")))
        elif (f.get("creado_en") or "") >= limite:
            solucionados.append(dict(f, tag=tag, numero=f.get("numero") or a.get("numero"),
                                     detalle=a.get("detalle"), abierto_en=a.get("creado_en"),
                                     solucionado_en=f.get("creado_en")))
    abiertos.sort(key=lambda f: f.get("creado_en") or "")
    solucionados.sort(key=lambda f: f.get("creado_en") or "", reverse=True)
    return {"abiertos": abiertos, "solucionados": solucionados}


@app.get("/api/avisos")
def avisos_lista():
    """Avisos SAP abiertos y los solucionados de los últimos 30 días, con su estado en SAP según la
    última carga del Excel de SAP (sap: {numero: {...}}, sap_carga: la última carga)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    estado = _avisos_estado()
    sap = _sap_estado()
    usados = {n for f in estado["abiertos"] + estado["solucionados"] for n in _numeros_aviso(f.get("numero"))}
    return dict(estado, sap={n: v for n, v in sap["avisos"].items() if n in usados}, sap_carga=sap["carga"])


# ===== Estado en SAP de los avisos (carga del Excel exportado de SAP) =====
# La página lee el Excel en el navegador (no pasa por la memoria del servidor) y manda solo los avisos cuyo
# número ya está en avisos_sap. Se guarda el último estado visto de cada número en avisos_sap_estado y cada
# carga en avisos_sap_cargas. Un aviso que no viene en el archivo conserva su último estado: el Excel puede
# cubrir solo algunos días, así que «no aparece» no significa cerrado. Cerrar el aviso en la web lo decide
# el usuario desde la página (los cerrados en SAP se le proponen con casillas).
SAP_CAMPOS = ("status_sistema", "status_usuario", "descripcion", "creado_el", "prioridad", "clase",
              "ubicacion", "denominacion", "pto_trabajo")
SAP_MAX_FILAS = 2000
_sap_cache = {"t": 0.0, "data": None}


def _numeros_aviso(numero) -> list:
    """Números de aviso de un campo que puede traer varios («30649606 / 30615843»)."""
    return [n.lstrip("0") for n in re.findall(r"\d{6,12}", str(numero or "")) if n.lstrip("0")]


def _sap_estado() -> dict:
    """{avisos: {numero: {...}}, carga: última carga o None}. Cache 1 h; se vacía al cargar un Excel."""
    if _sap_cache["data"] is not None and time.time() - _sap_cache["t"] < 3600:
        return _sap_cache["data"]
    vacio = {"avisos": {}, "carga": None}
    try:
        filas = _fetch_all(lambda: supabase.table("avisos_sap_estado").select("*").order("numero"))
        cargas = _ejecutar(supabase.table("avisos_sap_cargas").select("*").order("id", desc=True).limit(1)).data or []
    except Exception as e:
        print(f"WARN avisos_sap_estado: {type(e).__name__}: {e}")
        _sap_cache["t"] = time.time() - 3300   # reintenta en 5 min, no en cada consulta
        return _sap_cache["data"] or vacio
    data = {"avisos": {f["numero"]: f for f in filas}, "carga": cargas[0] if cargas else None}
    _sap_cache.update(t=time.time(), data=data)
    return data


def _fecha_sap(txt) -> Optional[str]:
    """«2026-12-09» o «09.12.2026» (formato SAP) a AAAA-MM-DD; None si no se entiende."""
    t = str(txt or "").strip()[:10]
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", t)
    try:
        d = date(int(m[3]), int(m[2]), int(m[1])) if m else date.fromisoformat(t)
    except ValueError:
        return None
    return d.isoformat() if 2000 <= d.year <= 2100 else None


@app.post("/api/avisos/sap")
def avisos_sap_cargar(request: Request, datos: dict = Body(...)):
    """Guarda el estado SAP de los avisos que vienen en el Excel exportado de SAP.
    {archivo, filas_archivo, desde?, hasta?, filas: [{numero, status_sistema, status_usuario, descripcion,
    creado_el, prioridad, clase, ubicacion, denominacion, pto_trabajo}]}
    Solo se guardan los números que ya están en avisos_sap (la página filtra; aquí se vuelve a revisar)."""
    _exigir_misma_web(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    filas = datos.get("filas")
    if not isinstance(filas, list) or len(filas) > SAP_MAX_FILAS:
        raise HTTPException(status_code=400, detail=f"filas debe ser una lista de hasta {SAP_MAX_FILAS} avisos")
    conocidos = {n for f in _avisos_filas() for n in _numeros_aviso(f.get("numero"))}
    ahora = datetime.now(timezone.utc).isoformat()
    limpias = {}
    for f in filas:
        if not isinstance(f, dict):
            continue
        nums = _numeros_aviso(f.get("numero"))
        if len(nums) != 1 or nums[0] not in conocidos:
            continue
        fila = {c: (str(f.get(c) or "").strip()[:300] or None) for c in SAP_CAMPOS}
        fila["creado_el"] = _fecha_sap(f.get("creado_el"))
        fila.update(numero=nums[0], visto_en=ahora)
        limpias[nums[0]] = fila
    try:
        filas_archivo = max(0, min(int(datos.get("filas_archivo") or 0), 10_000_000))
    except (TypeError, ValueError):
        filas_archivo = 0
    carga = dict(archivo=str(datos.get("archivo") or "")[:200] or None, filas_archivo=filas_archivo,
                 desde=_fecha_sap(datos.get("desde")), hasta=_fecha_sap(datos.get("hasta")),
                 coincidencias=len(limpias), cargado_en=ahora)
    res = _ejecutar(supabase.table("avisos_sap_cargas").insert(carga))
    carga_id = (res.data or [{}])[0].get("id")
    if limpias:
        lista = [dict(v, carga_id=carga_id) for v in limpias.values()]
        _ejecutar(supabase.table("avisos_sap_estado").upsert(lista, on_conflict="numero", returning=ReturnMethod.minimal))
    _sap_cache.update(t=0.0, data=None)
    return {"ok": True, "coincidencias": len(limpias), "carga": dict(carga, id=carga_id)}


@app.post("/api/avisos")
def avisos_guardar(request: Request, datos: dict = Body(...)):
    """Registra un evento de aviso: {tag, accion: abrir|solucionar, numero?, detalle?, nivel?, fecha_sap?}.
    «abrir» sin número deja el aviso «pendiente de creación» en SAP; «abrir» sobre una señal con aviso
    abierto cambia o agrega el número.
    fecha_sap (AAAA-MM-DD, opcional): fecha de creación del aviso en SAP, queda como fecha de apertura."""
    _exigir_misma_web(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    tag = str(datos.get("tag") or "").strip().upper()
    accion = str(datos.get("accion") or "").strip()
    numero = re.sub(r"\s+", "", str(datos.get("numero") or ""))[:30]
    if not tag or len(tag) > 100 or accion not in AVISO_ACCIONES:
        raise HTTPException(status_code=400, detail="Faltan tag o acción (abrir, solucionar)")
    fila = dict(tag=tag, accion=accion, numero=numero or None,
                detalle=str(datos.get("detalle") or "")[:500] or None, nivel=str(datos.get("nivel") or "")[:20] or None)
    fecha_sap = str(datos.get("fecha_sap") or "").strip()
    if accion == "abrir" and fecha_sap and numero:
        try:
            d = date.fromisoformat(fecha_sap)
        except ValueError:
            raise HTTPException(status_code=400, detail="Fecha SAP inválida, usa AAAA-MM-DD")
        if d > datetime.now(ZoneInfo("America/Santiago")).date() or d.year < 2015:
            raise HTTPException(status_code=400, detail="La fecha SAP no puede ser futura ni anterior a 2015")
        fila["creado_en"] = datetime(d.year, d.month, d.day, 12, tzinfo=ZoneInfo("America/Santiago")).isoformat()
    _ejecutar(supabase.table("avisos_sap").insert(fila, returning=ReturnMethod.minimal))
    _avisos_cache.update(t=0.0)
    return {"ok": True}


@app.post("/api/avisos/forzados")
def avisos_forzados(request: Request, datos: dict = Body(...)):
    """Carga la lista de señales forzadas en el DGM (reporte Power BI «Forzamiento de señales»).
    {items: [{tag, numero, detalle?, fecha_sap?}], cerrar_ausentes?: bool}
    Cada señal queda con aviso abierto y nivel «forzado» (sale de los paneles de alarmas y de problemas de
    señal, y la web la marca como forzada con su número de aviso). Solo inserta las que cambian: una señal
    que ya está forzada con el mismo número no se repite. Con cerrar_ausentes, las señales forzadas que ya
    no vienen en la lista se marcan como solucionadas (se quitó el forzamiento)."""
    _exigir_clave(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    items = datos.get("items")
    if not isinstance(items, list) or not items or len(items) > 500:
        raise HTTPException(status_code=400, detail="items debe ser una lista de 1 a 500 señales")
    abiertos = {a["tag"]: a for a in _avisos_estado()["abiertos"]}
    filas, vistos = [], set()
    for it in items:
        tag = str((it or {}).get("tag") or "").strip().upper()
        numero = re.sub(r"\s+", "", str(it.get("numero") or ""))[:30]
        if not tag or len(tag) > 100 or tag in vistos:
            continue
        vistos.add(tag)
        prev = abiertos.get(tag)
        if prev and prev.get("nivel") == "forzado" and (prev.get("numero") or "") == numero:
            continue
        fila = dict(tag=tag, accion="abrir", numero=numero or None, nivel="forzado",
                    detalle=(str(it.get("detalle") or "").strip() or "Señal forzada en DGM")[:500])
        try:
            d = date.fromisoformat(str(it.get("fecha_sap") or "").strip()[:10])
            if 2015 <= d.year and d <= datetime.now(ZoneInfo("America/Santiago")).date():
                fila["creado_en"] = datetime(d.year, d.month, d.day, 12, tzinfo=ZoneInfo("America/Santiago")).isoformat()
        except ValueError:
            pass
        filas.append(fila)
    cerrados = []
    if datos.get("cerrar_ausentes"):
        cerrados = [t for t, a in abiertos.items() if a.get("nivel") == "forzado" and t not in vistos]
        filas += [dict(tag=t, accion="solucionar", numero=abiertos[t].get("numero"), nivel="forzado",
                       detalle="Forzamiento quitado en DGM") for t in cerrados]
    if filas:
        _ejecutar(supabase.table("avisos_sap").insert(filas, returning=ReturnMethod.minimal))
        _avisos_cache.update(t=0.0)
    return {"ok": True, "nuevos": len(filas) - len(cerrados), "cerrados": len(cerrados), "sin_cambio": len(vistos) - (len(filas) - len(cerrados))}


# ===== Límites de alarma editados desde la página (modo edición con clave) =====
# Tabla limites_alarma: una fila por señal con sus límites vigentes (h, hh, l, ll; vacío = sin ese nivel).
# Mandan sobre los del código (static/sensores.js e index.html). Sin fila, la señal usa los del código.
# Tabla limites_alarma_historial: cada cambio con quién (nombre que se escribe al entrar), cuándo, antes y después.
# Las alarmas inteligentes que usan el H o el HH de un sensor (vibración de tambores, filtro de chancadores,
# vibración del anillo) toman el valor editado; si el nivel queda vacío siguen con el suyo.
LIMITES_CAMPOS = ("ll", "l", "h", "hh")
_limites_ed = {"t": 0.0, "data": None}
_limites_seq = [0]          # sube con cada cambio: la página lo ve en /api/alarmas_version


def _limites_editados(forzar: bool = False) -> dict:
    """{TAG: {h, hh, l, ll, editado_por, editado_en}} desde Supabase (cache 5 min; se vacía al guardar)."""
    if not forzar and _limites_ed["data"] is not None and time.time() - _limites_ed["t"] < 300:
        return _limites_ed["data"]
    if not supabase:
        return _limites_ed["data"] or {}
    try:
        filas = _ejecutar(supabase.table("limites_alarma").select("*")).data or []
    except Exception as e:   # tabla aún no creada o Supabase caído: se sigue con lo último (o los del código)
        print(f"WARN limites_alarma: {type(e).__name__}: {e}")
        return _limites_ed["data"] or {}
    data = {}
    for f in filas:
        tag = str(f.get("tag") or "").upper()
        if tag:
            data[tag] = {k: f.get(k) for k in LIMITES_CAMPOS + ("editado_por", "editado_en")}
    if data != _limites_ed["data"]:
        _limites_seq[0] += 1
        _alarmas_nuevo[0] = True
    _limites_ed.update(t=time.time(), data=data)
    alarmas_inteligentes.LIMITES_EDITADOS = {t: {k: v[k] for k in LIMITES_CAMPOS} for t, v in data.items()}
    return data


def _num_limite(v):
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Valor no numérico: {str(v)[:20]}")
    if not math.isfinite(x) or abs(x) > 1e7:
        raise HTTPException(status_code=400, detail="Valor fuera de rango")
    return x


@app.get("/api/limites")
def api_limites():
    """Límites de alarma editados (los que mandan sobre los del código)."""
    return JSONResponse({"limites": _limites_editados(), "v": _limites_seq[0], "edicion": bool(CLAVE_EDICION)},
                        headers={"Cache-Control": "no-store"})


@app.post("/api/limites/entrar")
def limites_entrar(request: Request):
    """Revisa la clave al entrar al modo edición (no cambia nada)."""
    _exigir_clave_edicion(request)
    return {"ok": True}


@app.post("/api/limites")
def limites_guardar(request: Request, datos: dict = Body(...)):
    """Crea, cambia o borra los límites de una señal.
    {tag, ll, l, h, hh, nombre, original?: bool}. original=true borra la fila: vuelve a los límites del código."""
    _exigir_clave_edicion(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    tag = str(datos.get("tag") or "").strip().upper()
    nombre = re.sub(r"\s+", " ", str(datos.get("nombre") or "")).strip()[:60]
    if not tag or len(tag) > 100:
        raise HTTPException(status_code=400, detail="Falta la señal")
    if not nombre:
        raise HTTPException(status_code=400, detail="Escribe tu nombre: queda en el registro de cambios")
    antes = _limites_editados(forzar=True).get(tag)
    antes = {k: antes[k] for k in LIMITES_CAMPOS} if antes else None
    if datos.get("original"):
        if antes is None:
            return {"ok": True, "sin_cambio": True}
        _ejecutar(supabase.table("limites_alarma").delete().eq("tag", tag))
        despues = None
    else:
        v = {k: _num_limite(datos.get(k)) for k in LIMITES_CAMPOS}
        if all(x is None for x in v.values()) and not datos.get("sin_alarma"):
            raise HTTPException(status_code=400, detail="Escribe al menos un límite (o usa «Volver al original»)")
        orden = [(k, v[k]) for k in LIMITES_CAMPOS if v[k] is not None]
        for (k1, a), (k2, b) in zip(orden, orden[1:]):
            if a > b or (a == b and (k1, k2) not in (("ll", "l"), ("h", "hh"))):
                raise HTTPException(status_code=400, detail="Los límites deben ir en orden: LL ≤ L < H ≤ HH")
        if antes == v:
            return {"ok": True, "sin_cambio": True}
        fila = dict(tag=tag, **v, editado_por=nombre, editado_en=datetime.now(timezone.utc).isoformat())
        _ejecutar(supabase.table("limites_alarma").upsert(fila, returning=ReturnMethod.minimal))
        despues = v
    hist = dict(tag=tag, antes=antes, despues=despues, editado_por=nombre, ip=_ip(request)[:60])
    try:
        _ejecutar(supabase.table("limites_alarma_historial").insert(hist, returning=ReturnMethod.minimal))
    except Exception as e:
        print(f"WARN limites_alarma_historial: {type(e).__name__}: {e}")
    print(f"LIMITES {tag}: {antes} -> {despues} ({nombre})")
    _limites_editados(forzar=True)
    return {"ok": True, "v": _limites_seq[0]}


@app.get("/api/limites/historial")
def limites_historial(tag: str = ""):
    """Últimos 200 cambios de límites (de una señal, si se indica)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    q = supabase.table("limites_alarma_historial").select("tag,antes,despues,editado_por,creado_en")
    if tag:
        q = q.eq("tag", tag.strip().upper()[:100])
    try:
        filas = _ejecutar(q.order("creado_en", desc=True).limit(200)).data or []
    except Exception as e:
        print(f"WARN limites_alarma_historial: {type(e).__name__}: {e}")
        filas = []
    return {"cambios": filas}


# ===== Configuración editada desde la página: reglas de alarma, ajustes y filas de las tablas =====
# Tabla config_pagina (tipo, clave) -> datos. tipo: regla (reglas_alarma.py), incluida (cambios a una alarma inteligente
# del código: eliminada, nivel, equipos y ajustes) y tabla (variables que se ven en la tabla de cada señal). Todo cambio exige la clave de edición.
CONFIG_TIPOS = ("regla", "incluida", "tabla")
_config = {"t": 0.0, "data": None}
_config_seq = [0]
_config_lock = threading.Lock()


def _config_pagina(forzar: bool = False) -> dict:
    """{tipo: {clave: {datos, editado_por, editado_en}}} (cache 5 min; se vacía al guardar)."""
    if not forzar and _config["data"] is not None and time.time() - _config["t"] < 300:
        return _config["data"]
    vacio = {t: {} for t in CONFIG_TIPOS}
    if not supabase:
        return _config["data"] or vacio
    try:
        filas = _ejecutar(supabase.table("config_pagina").select("*")).data or []
    except Exception as e:
        print(f"WARN config_pagina: {type(e).__name__}: {e}")
        _config["t"] = time.time() - 240   # reintenta en 1 min, no en cada consulta
        return _config["data"] or vacio
    data = {t: {} for t in CONFIG_TIPOS}
    for f in filas:
        if f.get("tipo") in data:
            data[f["tipo"]][f["clave"]] = {k: f.get(k) for k in ("datos", "editado_por", "editado_en")}
    if data != _config["data"]:
        _config_seq[0] += 1
        _alarmas_nuevo[0] = True
    _config.update(t=time.time(), data=data)
    reglas_alarma.aplicar_parametros({k: v["datos"] for k, v in data["incluida"].items()})
    return data


def _reglas_vigentes() -> dict:
    return {k: v["datos"] for k, v in _config_pagina()["regla"].items()}


@app.get("/api/config")
def api_config():
    c = _config_pagina()
    return JSONResponse({"v": _config_seq[0], "reglas": [dict(v["datos"], id=k, editado_por=v["editado_por"], editado_en=v["editado_en"])
                                                        for k, v in c["regla"].items()],
                         "incluidas": reglas_alarma.lista_incluidas(c["incluida"]),
                         "tablas": {k: v["datos"] for k, v in c["tabla"].items()}}, headers={"Cache-Control": "no-store"})


def _validar_tabla(d: dict) -> dict:
    """Filas de la tabla de una señal: {ocultas: [variable], extra: [{tag, campo, nombre}]}."""
    ocultas = [str(x)[:80] for x in (d.get("ocultas") or [])][:60]
    extra = []
    for x in (d.get("extra") or [])[:20]:
        tag, campo = str(x.get("tag") or "").strip()[:100], str(x.get("campo") or "").strip()
        if tag and re.fullmatch(r"[a-z0-9_]{1,40}", campo):
            extra.append(dict(tag=tag, campo=campo, nombre=re.sub(r"\s+", " ", str(x.get("nombre") or tag)).strip()[:120]))
    return dict(ocultas=ocultas, extra=extra)


@app.post("/api/config")
def config_guardar(request: Request, datos: dict = Body(...)):
    """{tipo, clave?, datos, nombre, borrar?}. Una regla sin clave es nueva. borrar=true elimina la regla, deja la
    alarma incluida como venía o la tabla con todas sus variables."""
    _exigir_clave_edicion(request)
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    tipo, clave = str(datos.get("tipo") or ""), str(datos.get("clave") or "").strip()[:100]
    nombre = re.sub(r"\s+", " ", str(datos.get("nombre") or "")).strip()[:60]
    if tipo not in CONFIG_TIPOS:
        raise HTTPException(status_code=400, detail="Tipo de configuración desconocido")
    if not nombre:
        raise HTTPException(status_code=400, detail="Escribe tu nombre: queda en el registro de cambios")
    with _config_lock:
        vig = _config_pagina(forzar=True)[tipo]
        if tipo == "tabla":
            clave = clave.upper()
        antes = (vig.get(clave) or {}).get("datos")
        if datos.get("borrar"):
            if antes is None:
                return {"ok": True, "sin_cambio": True}
            despues = None
            _ejecutar(supabase.table("config_pagina").delete().eq("tipo", tipo).eq("clave", clave))
        else:
            d = datos.get("datos") if isinstance(datos.get("datos"), dict) else {}
            try:
                if tipo == "regla":
                    despues = reglas_alarma.validar_regla(d)
                    if clave and antes is None:
                        raise HTTPException(status_code=409, detail="Otra persona eliminó esta alarma. Actualiza la lista.")
                    if not clave:
                        if len(vig) >= reglas_alarma.REGLAS_MAX:
                            raise ValueError(f"Máximo {reglas_alarma.REGLAS_MAX} alarmas: elimina alguna antes")
                        clave = secrets.token_hex(4)
                elif tipo == "incluida":
                    despues = reglas_alarma.validar_incluida(clave, d, {k: v["datos"] for k, v in vig.items()})
                else:
                    if not clave:
                        raise ValueError("Falta la señal")
                    despues = _validar_tabla(d)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            if despues == antes:
                return {"ok": True, "sin_cambio": True, "clave": clave}
            if despues is None:   # quedó como venía
                _ejecutar(supabase.table("config_pagina").delete().eq("tipo", tipo).eq("clave", clave))
            else:
                _ejecutar(supabase.table("config_pagina").upsert(
                    dict(tipo=tipo, clave=clave, datos=despues, editado_por=nombre, editado_en=datetime.now(timezone.utc).isoformat()),
                    returning=ReturnMethod.minimal))
        try:
            _ejecutar(supabase.table("config_pagina_historial").insert(
                dict(tipo=tipo, clave=clave, antes=antes, despues=despues, editado_por=nombre, ip=_ip(request)[:60]),
                returning=ReturnMethod.minimal))
        except Exception as e:
            print(f"WARN config_pagina_historial: {type(e).__name__}: {e}")
        print(f"CONFIG {tipo} {clave}: {'borrado' if despues is None else 'guardado'} ({nombre})")
        _config_pagina(forzar=True)
    return {"ok": True, "v": _config_seq[0], "clave": clave}


@app.post("/api/reglas/probar")
def reglas_probar(request: Request, datos: dict = Body(...)):
    """Evalúa una regla con los datos de las últimas ~12 h, sin guardarla."""
    _exigir_clave_edicion(request)
    try:
        regla = reglas_alarma.validar_regla(datos.get("datos"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    aviso = _con_aviso_sap()
    filas = [f for f in _crudos_mem(compactar=True) if not aviso or (f.get("tag") or "").upper() not in aviso]
    return {"equipos": reglas_alarma.probar_regla(filas, regla)}


# ===== Monitoreo semanal de polines (reporte Power BI «Dashboard_MonitoreoPolines») =====
_polines = {"t": 0.0, "data": None}


def _polines_vigentes() -> dict:
    """Última semana cargada: {anio, semana, emitido, zonas, criticos} (cache 10 min)."""
    if _polines["data"] is not None and time.time() - _polines["t"] < 600:
        return _polines["data"]
    vacio = {"semana": None, "zonas": [], "criticos": []}
    if not supabase:
        return _polines["data"] or vacio
    try:
        z = _ejecutar(supabase.table("polines_resumen").select("*").order("anio", desc=True).order("semana", desc=True).limit(20)).data or []
        if not z:
            data = vacio
        else:
            a, s = z[0]["anio"], z[0]["semana"]
            c = _ejecutar(supabase.table("polines_criticos").select("area,equipo,mesa,estacion,posicion,criticidad")
                          .eq("anio", a).eq("semana", s).order("id").limit(1000)).data or []
            data = {"anio": a, "semana": s, "emitido": z[0]["emitido"], "criticos": c,
                    "zonas": [f for f in z if f["anio"] == a and f["semana"] == s]}
        _polines.update(t=time.time(), data=data)
    except Exception as e:
        print(f"WARN polines: {type(e).__name__}: {e}")
        _polines["t"] = time.time() - 540   # reintenta en 1 min
        _polines["data"] = _polines["data"] or vacio
    return _polines["data"]


@app.get("/api/polines")
def api_polines():
    """Resumen por zona y polines críticos (P1) de la última semana cargada."""
    return JSONResponse(_polines_vigentes(), headers={"Cache-Control": "no-store"})


# ===== Plan de cambio de cintas (reportes Power BI «Dashboard_MedicionEspesores» y «Estandares») =====
_cintas = {"t": 0.0, "filas": None}


@app.get("/api/cintas")
def api_cintas():
    """Plan de cambio de cada cinta (cache 10 min)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    if _cintas["filas"] is None or time.time() - _cintas["t"] > 600:
        try:
            _cintas.update(t=time.time(), filas=_ejecutar(supabase.table("cintas_plan").select("*").order("equipo")).data or [])
        except Exception as e:
            print(f"WARN cintas: {type(e).__name__}: {e}")
            if _cintas["filas"] is None:
                raise HTTPException(status_code=503, detail="No se pudo leer el plan de cintas")
    return JSONResponse({"cintas": _cintas["filas"]}, headers={"Cache-Control": "no-store"})


# ===== Desgaste de corazas (reporte Power BI «Analisis_Altura_Taza») =====
_corazas = {"t": 0.0, "filas": None}


@app.get("/api/corazas")
def api_corazas():
    """Última lectura de cada chancador (cache 10 min)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    if _corazas["filas"] is None or time.time() - _corazas["t"] > 600:
        try:
            desde = (date.today() - timedelta(days=90)).isoformat()
            filas = _ejecutar(supabase.table("corazas_lecturas").select("*").gte("fecha_lectura", desde).order("fecha_lectura", desc=True).limit(900)).data or []
            ult = {}
            for f in filas:
                ult.setdefault(f["equipo"], f)
            _corazas.update(t=time.time(), filas=[ult[k] for k in sorted(ult)])
        except Exception as e:
            print(f"WARN corazas: {type(e).__name__}: {e}")
            if _corazas["filas"] is None:
                raise HTTPException(status_code=503, detail="No se pudo leer el desgaste de corazas")
    return JSONResponse({"corazas": _corazas["filas"]}, headers={"Cache-Control": "no-store"})


@app.get("/api/calidad")
def api_calidad():
    """Detector de problemas de señal sobre los datos crudos del último TXT de cada señal.

    Lee todos los crudos (~30 MB), así que no se hace esperar a la página: se entrega el último
    resultado y, si tiene más de CALIDAD_CADA_SEG, se recalcula en segundo plano (solo uno a la vez)."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    data = _calidad_cache["data"]
    if data is None:
        with _calidad_lock:
            if _calidad_cache["data"] is None:
                _calcular_calidad()
        return JSONResponse(content=_aplicar_feedback(_calidad_cache["data"]))
    if time.time() - _calidad_cache["t"] >= CALIDAD_CADA_SEG and _calidad_lock.acquire(blocking=False):
        threading.Thread(target=_refrescar_calidad, daemon=True).start()
    return JSONResponse(content=_aplicar_feedback(data))


@app.get("/api/alarmas_version")
def alarmas_version():
    """Respuesta mínima para que la página sepa si el panel de alarmas cambió (alarmas recalculadas o
    resúmenes nuevos, de donde salen las alarmas por umbral) y lo descargue solo entonces."""
    _alarmas_consulta[0] = time.time()
    _limites_editados()
    _config_pagina()
    return JSONResponse({"c": _config_seq[0], "v": f"{int(_alarmas_cache['t'] * 1000)}-{_res_seq[0]}", "l": _limites_seq[0]},
                        headers={"Cache-Control": "no-store"})


@app.get("/api/alarmas_inteligentes")
def api_alarmas_inteligentes():
    """Alarmas que combinan varios sensores (ej. saturación de filtros de chancadores). Se recalculan al
    llegar datos nuevos de sus señales (cada 20 s como mucho), aparte de la calidad de señal, sobre los
    crudos en memoria."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    _alarmas_consulta[0] = time.time()
    data = _alarmas_cache["data"]
    if data is None:
        with _alarmas_lock:
            if _alarmas_cache["data"] is None:
                _calcular_alarmas()
        data = _alarmas_cache["data"]
    elif time.time() - _alarmas_cache["t"] >= ALARMAS_CADA_SEG and _alarmas_lock.acquire(blocking=False):
        threading.Thread(target=_refrescar_alarmas, daemon=True).start()
    return JSONResponse(content={"generado": data.get("generado"), "alarmas": data.get("alarmas_inteligentes") or [],
                                 "reemplazos": data.get("reemplazos") or {}})


@app.get("/api/primario")
def api_primario():
    """Chancador primario: detenciones con su firma (atollo, sobrecarga, con/sin carga), cumplimiento de los
    estándares STD-015/017/019/020 y trabamiento del poste, y riesgo mecánico indicativo frente a la línea
    base histórica. Se calcula con las alarmas inteligentes, sobre los crudos en memoria."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    _alarmas_consulta[0] = time.time()
    data = _alarmas_cache["data"]
    if data is None:
        with _alarmas_lock:
            if _alarmas_cache["data"] is None:
                _calcular_alarmas()
        data = _alarmas_cache["data"]
    elif time.time() - _alarmas_cache["t"] >= ALARMAS_CADA_SEG and _alarmas_lock.acquire(blocking=False):
        threading.Thread(target=_refrescar_alarmas, daemon=True).start()
    return JSONResponse(content={"generado": data.get("generado"), "primario": data.get("primario") or {"disponible": False}})


@app.get("/api/resumen")
def resumen(fecha: str = None, prefijos: str = None):
    """Devuelve resúmenes desde Supabase filtrados por fecha y equipo (opcionales)"""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")

    def q():
        query = _filtro_prefijos(supabase.table("resumenes").select("*"), prefijos)
        if fecha:
            query = query.eq("fecha", fecha)
        return query.order("fecha_proceso", desc=True).order("id", desc=True)

    if fecha:
        pref = _prefijos_fn(prefijos)
        filas = _res_cacheado(("resumen", fecha, prefijos or ""), None,
                              lambda f: f.get("fecha") == fecha and pref(f.get("tag")), q)
    else:
        filas = _dedup_latest(_fetch_all(q, max_rows=5000))
    filas.sort(key=lambda r: r.get("fecha_proceso") or "", reverse=True)
    fechas = [r.get("fecha_proceso") for r in filas if r.get("fecha_proceso")]
    ultimo = max(fechas) if fechas else None
    return JSONResponse(content={"resultados": filas, "ultimo_dato": ultimo})


HISTORICO_COLUMNAS = (
    "id,tag,fecha,hora,fecha_proceso,n,promedio,promedio_sin_carga,promedio_con_carga,maximo,minimo,final,inicio,"
    "arranques,sobre_100_sin,sobre_100_con,sobre_150_sin,sobre_150_con,sobre_180_sin,sobre_180_con,"
    "tiempo_con_carga,tiempo_sin_carga,tiempo_detenido,tiempo_sobre_100,tiempo_sobre_150,tiempo_sobre_180,"
    "maximo_ts,minimo_ts,detenciones_con_carga,detenciones_vacio,maximo_partida,maximo_sin_partida,sobre_alarma,"
    "max_positivo,max_negativo"
)


@app.get("/api/historico")
def historico(desde: str = None, hasta: str = None, dias: int = 7, tags: str = None, prefijos: str = None):
    """Histórico horario entre dos fechas (por defecto, los últimos 7 días).

    - desde / hasta: fechas YYYY-MM-DD (ambas inclusive).
    - dias: si no se indica 'desde', se calcula como hasta - (dias - 1). Máximo HISTORICO_DIAS (7).
    - tags: lista separada por comas para filtrar sensores (opcional).
    """
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    try:
        f_hasta = date.fromisoformat(hasta) if hasta else datetime.utcnow().date()
        dias = max(1, min(int(dias or 7), HISTORICO_DIAS))
        f_desde = date.fromisoformat(desde) if desde else f_hasta - timedelta(days=dias - 1)
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida, usa YYYY-MM-DD")
    if f_desde > f_hasta:
        f_desde, f_hasta = f_hasta, f_desde
    if (f_hasta - f_desde).days > HISTORICO_DIAS:
        f_desde = f_hasta - timedelta(days=HISTORICO_DIAS)   # antes de eso la base ya no tiene datos

    lista_tags = [t.strip() for t in (tags or "").split(",") if t.strip()]

    def q():
        query = _filtro_prefijos(supabase.table("resumenes").select(HISTORICO_COLUMNAS), prefijos) \
            .gte("fecha", f_desde.isoformat()).lte("fecha", f_hasta.isoformat())
        if lista_tags:
            query = query.in_("tag", lista_tags)
        return query.order("fecha").order("hora").order("id")

    d0, d1, pref, quiero = f_desde.isoformat(), f_hasta.isoformat(), _prefijos_fn(prefijos), set(lista_tags)
    filas = _res_cacheado(("historico", d0, d1, prefijos or "", tags or ""), HISTORICO_COLUMNAS.split(","),
                          lambda f: d0 <= (f.get("fecha") or "") <= d1 and pref(f.get("tag"))
                          and (not quiero or f.get("tag") in quiero), q)
    filas.sort(key=lambda r: ((r.get("tag") or "").upper(), r.get("fecha") or "", r.get("hora") or 0))
    return JSONResponse(content={
        "desde": f_desde.isoformat(),
        "hasta": f_hasta.isoformat(),
        "resultados": filas,
    })


@app.get("/api/alarmas_base")
def alarmas_base(desde_fecha: str, desde_hora: int = 0):
    """Resumen horario liviano de todas las áreas desde una fecha y hora (hora local de planta),
    para el panel general de alarmas y los avisos emergentes."""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    try:
        f0 = date.fromisoformat(desde_fecha)
    except ValueError:
        raise HTTPException(status_code=400, detail="Fecha inválida, usa YYYY-MM-DD")
    if f0 < datetime.utcnow().date() - timedelta(days=3):
        raise HTTPException(status_code=400, detail="Solo para los últimos días")

    # Se reutiliza una lectura desde un día anterior (sirve igual, filtrando) y si no, se lee desde f0.
    # Ya no se cachea por hora: la ventana avanza cada hora y antes se releía todo (~8 MB) cada 30 s.
    d0 = f0.isoformat()
    base = _res_desde_alarmas(d0)

    def q():
        return supabase.table("resumenes").select(ALARMAS_COLUMNAS) \
            .gte("fecha", base).order("fecha").order("hora").order("id")
    filas = _res_cacheado(("alarmas", base), ALARMAS_COLUMNAS.split(","),
                          lambda f: (f.get("fecha") or "") >= base, q)
    filas = [r for r in filas
             if (r.get("fecha") or "") > d0 or ((r.get("fecha") or "") == d0 and (r.get("hora") or 0) >= desde_hora)]
    filas.sort(key=lambda r: (r.get("fecha") or "", r.get("hora") or 0))
    return JSONResponse(content={"resultados": filas})


ALARMAS_COLUMNAS = ("tag,fecha,hora,fecha_proceso,promedio,promedio_sin_carga,maximo,minimo,final,maximo_ts,minimo_ts,"
                    "maximo_partida,maximo_sin_partida,arranques,detenciones_con_carga,detenciones_vacio")


@app.get("/api/fechas")
def listar_fechas():
    """Devuelve las fechas únicas disponibles en la tabla resumenes"""
    if not supabase:
        raise HTTPException(status_code=500, detail="Supabase no configurado")
    
    try:
        # Vista con las fechas distintas (liviana); si no existe, se recorre la tabla
        try:
            filas = _ejecutar(supabase.table("fechas_disponibles").select("fecha")).data or []
            if filas:
                return JSONResponse(content={"fechas": sorted({r["fecha"] for r in filas if r.get("fecha")}, reverse=True)})
        except Exception as e:
            print(f"WARN fechas_disponibles: {type(e).__name__}: {e}")
        filas = _fetch_all(lambda: supabase.table("resumenes")
                           .select("fecha")
                           .not_.is_("fecha", "null")
                           .order("fecha", desc=True)
                           .order("id", desc=True))

        fechas = sorted(list(set(
            r["fecha"] for r in filas if r.get("fecha")
        )), reverse=True)
        return JSONResponse(content={"fechas": fechas})
    except Exception as e:
        print(f"ERROR /api/fechas: {type(e).__name__}: {e}")
        return JSONResponse(content={"fechas": [], "error": "No se pudieron leer las fechas"}, status_code=500)

def _rss_mb():
    """Memoria residente del proceso (lo que mira Render para el límite de 512 MB)."""
    try:
        with open("/proc/self/status") as f:
            for linea in f:
                if linea.startswith("VmRSS:"):
                    return round(int(linea.split()[1]) / 1024, 1)
    except OSError:
        pass
    return None


@app.get("/api/memoria")
def api_memoria():
    """Cuánto ocupa cada caché en memoria, para decidir dónde recortar (el servidor cayó por memoria el 12-12)."""
    with _mem_lock:
        senales = len(_mem)
        puntos = sum(len(e["t"]) for e in _mem.values())
    ahora = time.time()
    with _res_lock:
        lecturas = sorted(({"clave": "|".join(str(x) for x in c), "filas": len(e["filas"]),
                            "edad_min": round((ahora - e["t"]) / 60), "sin_uso_min": round((ahora - e["usado"]) / 60)}
                           for c, e in _res_cache.items()), key=lambda d: -d["filas"])
    return JSONResponse({
        "rss_mb": _rss_mb(),
        "crudos": {"senales": senales, "puntos": puntos, "mb_aprox": round(puntos * 16 / 1e6, 1)},
        "resumenes_cache": {"entradas": len(lecturas), "filas": sum(d["filas"] for d in lecturas),
                            "max_filas": RES_MAX_FILAS, "lecturas": lecturas},
        "horas_diferidas": len(_diferidas),
        "cola_resumenes": len(_cola_res),
    }, headers={"Cache-Control": "no-store"})


@app.get("/health")
@app.get("/wake")   # nombre antiguo, por si algún monitor externo lo sigue llamando
async def health():
    return {"status": "ok", "supabase": supabase is not None, "time": datetime.utcnow().isoformat()}
