# Procesador PI + Histórico en Supabase

## 1. Configurar Supabase

1. Crea una cuenta en [https://supabase.com](https://supabase.com)
2. Crea un nuevo proyecto.
3. Ve a **SQL Editor** y ejecuta el contenido del archivo `supabase_schema.sql`.
4. Ve a **Settings → API** y copia:
   - **Project URL**
   - **service_role key** (clave secreta). Solo la usa el servidor y nunca llega al navegador; así se puede
     dejar RLS activo en todas las tablas sin políticas para el rol anon.

## 2. Configurar Render

En tu servicio de Render, ve a **Environment** y agrega estas variables:

| Key | Value |
|-----|-------|
| `SUPABASE_URL` | La Project URL de Supabase |
| `SUPABASE_KEY` | La service_role key de Supabase |
| `CLAVE_CARGA` | Clave de las cargas automáticas (macro de PI y señales forzadas). Opcional: sin ella las cargas quedan abiertas |

Con `CLAVE_CARGA` definida, `POST /api/upload` y `POST /api/avisos/forzados` exigen la cabecera
`X-Clave-Carga` con ese valor (la macro la manda desde su constante `CLAVE_CARGA`, que debe ser igual).
Los envíos de la página (`/api/avisos`, `/api/calidad/feedback`) se aceptan solo desde la propia web.
supabase-py 2.9 acepta solo claves con formato JWT: usar la service_role «legacy», no la `sb_secret_`.

## 3. Desplegar

Sube los archivos a GitHub y despliega en Render (usando el Dockerfile).

## 4. Código VBA

La macro de PI ProcessBook no vive en este repositorio (la versión vigente está en la carpeta del proyecto,
`pi/ExportarDatosPI_incremental.bas`). Usa esta URL de upload:

```vba
Private Const URL_SERVIDOR As String = "https://datos-primario.onrender.com/api/upload"
```

Cada vez que el macro suba un TXT, los datos procesados se guardarán automáticamente en Supabase.

## 5. Consultar histórico

La web (`/api/resumen`) ahora lee desde Supabase, por lo que puedes ver el histórico acumulado.

---

**Retención**: se guardan 7 días de resúmenes horarios. Una tarea pg_cron de Supabase borra cada hora lo anterior
(ver `supabase_schema.sql`) y la web no ofrece rangos mayores (`HISTORICO_DIAS` en `backend.py` y en la página).
Con ~1.000 señales la base queda cerca de 100 MB, dentro de los 500 MB del plan gratuito.

**Tablas**: `resumenes` (horario por señal), `crudos_ultimo` (respaldo de los crudos de 12 h), `avisos_sap`,
`calidad_feedback`, `calidad_limites` y la vista `fechas_disponibles`. Los cambios de índices van en `migraciones/`.

**Memoria**: `GET /api/memoria` muestra la memoria del proceso y cuánto ocupa cada caché (el límite de Render es 512 MB).

## 6. Histórico de varios días

`GET /api/historico?desde=YYYY-MM-DD&hasta=YYYY-MM-DD&tags=TAG1,TAG2`

- Si no se indica `desde`, usa `dias` (por defecto 7, máximo 7) hacia atrás desde `hasta` (por defecto hoy). Un rango más largo se recorta a los últimos 7 días.
- `tags` es opcional.
- Pagina la consulta a Supabase de 1000 en 1000 filas, porque ese es el máximo que entrega por consulta.

En la página principal, arriba de las tablas, hay una tendencia con estilo PI ProcessBook. Tiene rango Desde/Hasta, accesos rápidos, navegación ◀ ▶, zoom, escala única o múltiple, mínimo y máximo manuales, y líneas de límite. Usa este endpoint.

## 7. Datos crudos para la tendencia

Cada vez que se sube un TXT, también se guardan sus puntos crudos de las últimas 12 horas en la tabla `crudos_ultimo`. Hay una fila por señal y solo se conserva el último archivo, porque cada subida reemplaza a la anterior. `GET /api/crudos` los entrega. La tendencia usa los datos crudos donde existen y el resumen horario para el resto del rango. El histórico horario (`resumenes`) no cambia.

## 8. Chancador primario: eventos, estándares y riesgo mecánico

`GET /api/primario` entrega, sobre los crudos de 12 h: las detenciones con su firma (sobrecarga, atollo, con o sin carga), el cumplimiento de STD-015/017/019/020 y del trabamiento del poste, las caídas del alimentador con carga (aviso de posible atollo), los ajustes de setting y un riesgo mecánico indicativo frente a `primario_linea_base.json`. En la web se ve con el botón **Primario: eventos y estándares**, y sus alarmas salen en el panel general. Detalle del análisis y de las reglas en `docs/primario_analisis.md`.

### Reporte de traspaso de turno (PDF)

En el **Panel de alarmas** se elige el turno (día 07:00–18:59 o noche 19:00–06:59, hora de Chile; el en curso, parcial, y el recién terminado solo durante la primera hora después del cambio de turno, de 07:00 a 07:59 y de 19:00 a 19:59) y se descarga un PDF por zona: **Chancado (CH-A-AA)**, que incluye los tambores, y **Ripios**. Antes de generar se abre un formulario con los hallazgos del turno precargados para llenar a mano el flujo de comunicación (Operaciones, Ingeniero de turno e Ingeniero MONCON: «Informado a» y «Comentarios»); las filas marcadas van al PDF y lo escrito se guarda en el navegador por zona y turno. Los equipos van en orden de importancia. El chancador primario abre el de Chancado con los eventos y estándares del turno (de `/api/primario`) y sus parámetros hora a hora; la Rotopala abre el de Ripios con sus tendencias y parámetros. Después vienen las alarmas del turno por equipo, el mapa hora a hora, los avisos SAP abiertos de la zona, el detalle por equipo y las alarmas inteligentes. No hace lecturas nuevas a Supabase: usa `/api/alarmas_base`, `/api/alarmas_inteligentes`, `/api/primario`, `/api/avisos` y `/api/crudos`, que el servidor ya tiene en memoria. Los eventos del primario salen de los crudos de las últimas 12 h, así que solo cubren el turno en curso o el recién terminado. Por lo mismo el informe de un turno terminado se genera al cierre: más tarde los gráficos ya no tienen los crudos de todo el turno y quedan con el promedio horario.
