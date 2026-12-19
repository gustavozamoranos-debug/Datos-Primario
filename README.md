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
| `CLAVE_CARGA` | Clave de las cargas automáticas (script de carga PI y señales forzadas). Opcional: sin ella las cargas quedan abiertas |
| `CLAVE_EDICION` | Clave del modo edición de límites de alarma (botón «Modo edición» de la página). Sin ella el modo edición queda apagado |

Con `CLAVE_CARGA` definida, `POST /api/upload` y `POST /api/avisos/forzados` exigen la cabecera
`X-Clave-Carga` con ese valor (el script de carga PI la lee de `clave_carga.txt`, que debe tener el mismo valor).
Los envíos de la página (`/api/avisos`, `/api/avisos/sap`, `/api/calidad/feedback`) se aceptan solo desde la propia web.
supabase-py 2.9 acepta solo claves con formato JWT: usar la service_role «legacy», no la `sb_secret_`.

## 3. Desplegar

Sube los archivos a GitHub y despliega en Render (usando el Dockerfile).

## 4. Carga de datos desde PI

Desde el 15-12-2026 los datos de PI se suben con un script de PowerShell, `SubirDatosPI.ps1`, que corre en el
PC de trabajo y lee PI con el AF SDK ya instalado ahí. Reemplaza a la macro VBA de PI ProcessBook
(`ExportarDatosPI_incremental.bas`), que quedó detenida. Ninguno de los dos vive en este repositorio.

El script manda los mismos 1.078 tags, con el mismo POST a `https://datos-primario.onrender.com/api/upload` y
el mismo formato de archivo TXT que la macro, así que el servidor y la web no cambiaron. El tag
`140_CH2_L1:CR00201_AI` se omite: en PI existe con un espacio al final del nombre. En los comentarios del código, «la macro» se refiere a
esta carga.

**Archivos** (carpeta `D:\DatosPrimario` del PC de trabajo):

| Archivo | Para qué |
|---------|----------|
| `SubirDatosPI.ps1` | El script de carga |
| `sensores.txt` | Lista de tags por sección, uno por línea; `#` al inicio desactiva un tag. Se relee en cada ronda, así que se puede editar sin reiniciar |
| `clave_carga.txt` | El mismo valor que `CLAVE_CARGA` en Render (ya no va escrito en el código) |
| `usuario_pi.txt` | Usuario de PI con que se conecta |
| `estado_subida.json` | Hasta dónde se subió cada tag, para retomar después de un corte |
| `logs\subida_YYYYMMDD.log` | Registro diario de las rondas |

**Conexión a PI**: servidor `mgpiserver` (PI 3.4.450). El servidor rechaza la autenticación de Windows y la
de trust, así que el script entra como el usuario de PI `piadmin` sin contraseña, igual que ProcessBook.

**Ejecución**: corre de forma continua con la tarea programada de Windows `Datos-Primario subida PI`, que parte
al iniciar sesión y se revisa cada 5 minutos. Si estuvo detenido, recupera hasta 12 horas hacia atrás. Usa un
data pipe de PI para leer solo los tags que tienen datos nuevos; cada ronda tarda entre 8 y 50 segundos.

**Prioridad** (la misma que tenía la macro):

- En cada ronda: la sección `[Prioritarios]`, corrientes, vibraciones y torque.
- Grupo 2: cada 60 s (parámetro `PeriodoGrupo2`).
- Grupo 3: temperaturas, LIMS, totalizadores, setpoints, horas y tonelaje, cada 180 s (parámetro `PeriodoGrupo3`).

**Varios PC (turno)**: el script puede quedar instalado en los 4 PC del equipo. Solo sube el que tiene el
turno; los demás quedan de respaldo. El turno lo lleva la web en `POST /api/turno` (con `X-Clave-Carga`;
acciones `pedir`, `soltar` y `ver`), en memoria: si el servidor se reinicia, queda libre y lo toma el primer PC
que pregunte. Gana el número más bajo de `prioridad.txt` (1 = principal, por defecto; 2, 3, 4 = respaldos);
con `subir_aqui.txt` el PC pide con prioridad 0. El PC activo renueva cada 10 s; sin renovar en 180 s
(`TURNO_SEG`) el turno queda libre, y se le deja al respaldo de mejor prioridad que preguntó en los últimos 45 s
(`TURNO_ESPERA_SEG`). Un PC con PI caído pide con prioridad 9. `SubirDatosPI.ps1 -VerTurno` muestra cuál sube.
Los cambios de turno quedan en el log de Render como `TURNO: ...`.

**Pendientes**:

- Rotar `CLAVE_CARGA` en Render (y poner el valor nuevo en `clave_carga.txt`).
- `piadmin` es la cuenta de administración de PI: sería más seguro usar un usuario de PI de solo lectura.

Cada subida se procesa y se guarda automáticamente en Supabase.

## 5. Consultar histórico

La web (`/api/resumen`) ahora lee desde Supabase, por lo que puedes ver el histórico acumulado.

---

**Retención**: se guardan 7 días de resúmenes horarios. Una tarea pg_cron de Supabase borra cada hora lo anterior
(ver `supabase_schema.sql`) y la web no ofrece rangos mayores (`HISTORICO_DIAS` en `backend.py` y en la página).
Con ~1.000 señales la base queda cerca de 100 MB, dentro de los 500 MB del plan gratuito.

**Tablas**: `resumenes` (horario por señal), `crudos_ultimo` (respaldo de los crudos de 12 h), `avisos_sap`,
`calidad_feedback`, `calidad_limites` y la vista `fechas_disponibles`. Los cambios de índices van en `migraciones/`.

**Estado SAP de los avisos**: en «Avisos abiertos», «⬆ Cargar Excel de SAP» lee en el navegador el reporte de avisos exportado de SAP
(.xlsx, hoja «Data», o texto con tabuladores; columnas Aviso, Status de sistema, Status de usuario, Creado el…). Al servidor
(`POST /api/avisos/sap`) solo va el estado de los avisos cuyo número ya está en `avisos_sap`; se guarda en `avisos_sap_estado`
(último estado por número) y cada carga en `avisos_sap_cargas` (`migraciones/2026-12-19_avisos_sap_estado.sql`). La tabla muestra
la columna «Estado SAP». Los avisos que SAP muestra cerrados (MECE) se proponen para cerrar en la web con casillas; un aviso que no
viene en el archivo conserva su último estado y nunca se cierra solo. Las señales forzadas en DGM no se proponen para cerrar.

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

## Apariencia

El encabezado tiene los filtros, el último dato, «Panel de alarmas» y un menú con las demás secciones. En el menú (y al final de la
vista celular) se elige la apariencia: Claro, Azul («Dim») o Negro («Lights out»); se guarda en cada navegador (`localStorage.tema`).
El objeto `TEMA` de `static/index.html` adapta los colores de la hoja de estilos según su papel; un color fijo nuevo dentro de una
plantilla (`style="color:#…"`) se agrega a su lista `EN_LINEA`. Informes y capturas salen siempre en claro.

## Modo edición de límites de alarma

El botón «🔒 Modo edición» pide la clave (`CLAVE_EDICION`, la revisa solo el servidor) y un nombre. Con eso, cada
sensor de la lista de la izquierda muestra sus límites LL, L, H y HH para cambiarlos, crearlos o volver al original.
Los editados se guardan en la tabla `limites_alarma` (migración `migraciones/2026-12-17_limites_alarma.sql`) y mandan
sobre los del código; cada cambio queda en `limites_alarma_historial` con el nombre, la hora, antes y después.
Las alarmas inteligentes que usan el H o HH de un sensor (vibración de tambores, filtro de chancadores, vibración
del anillo) toman el valor editado. Con 5 claves incorrectas en 10 minutos, esa IP queda bloqueada 10 minutos.

En modo edición también se puede:

- **Alarmas para varios equipos** (botón «Alarmas inteligentes»): un criterio de 1 a 6 condiciones (mayor, menor, sube o baja
  frente a la hora previa) aplicado igual a los equipos elegidos. Cada condición usa una variable común a los equipos o una señal
  fija elegida por su tag. El tiempo mínimo va en mm:ss desde 00:05 (varias señales de PI llegan cada 15-25 s). «Probar» muestra qué
  habría avisado en las últimas 12 h. Con «Reemplaza la alarma H» las señales del criterio dejan de avisar por H (o L), no por HH ni LL,
  mientras la alarma esté activa y tenga datos para evaluarse. Las evalúa `reglas_alarma.py` junto con las demás alarmas inteligentes.
- **Alarmas incluidas en el código** (`reglas_alarma.INCLUIDAS`): cambiar sus valores (`PARAMETROS`), nivel y equipos, o eliminarlas
  para todos. Las eliminadas se pueden restaurar.
- **Filas de las tablas**: quitar variables o agregar las de otra señal del equipo en la tabla y el resumen, para todos.

Todo queda en `config_pagina` y cada cambio en `config_pagina_historial` (migración `migraciones/2026-12-18_corazas_y_config.sql`).

## Corazas

El botón «Corazas» muestra la última lectura de desgaste por chancador (tabla `corazas_lecturas`), copiada del reporte Power BI
«Analisis_Altura_Taza», y avisa cuando el cambio proyectado está a 7 días o menos. No se actualiza sola: se agregan filas a la tabla.

## Cintas

El botón «Cintas» muestra el plan de cambio (tabla `cintas_plan`, migración `migraciones/2026-12-18_cintas.sql`), copiado una vez al mes de los
reportes Power BI «Dashboard_MedicionEspesores» y «Estandares».

## Polines

El botón «Polines» muestra la última semana del monitoreo (tablas `polines_resumen` y `polines_criticos`, migración
`migraciones/2026-12-18_polines.sql`), copiada del reporte Power BI «Dashboard_MonitoreoPolines» y de su PDF de prioridad 1. Cada semana
se agrega sin borrar las anteriores. `polines.py` suma los P1 de la correa al texto de sus alarmas inteligentes (reporte de 21 días o menos).
