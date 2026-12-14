-- Ejecuta este SQL en el SQL Editor de Supabase

CREATE TABLE IF NOT EXISTS resumenes (
    id BIGSERIAL PRIMARY KEY,
    tag TEXT,
    archivo TEXT,
    fecha DATE,
    hora INTEGER,
    fecha_proceso TIMESTAMPTZ DEFAULT NOW(),
    n INTEGER,
    promedio DOUBLE PRECISION,
    promedio_sin_carga DOUBLE PRECISION DEFAULT 0,
    maximo DOUBLE PRECISION,
    minimo DOUBLE PRECISION,
    final DOUBLE PRECISION,
    inicio DOUBLE PRECISION,
    arranques INTEGER DEFAULT 0,
    sobre_100_sin INTEGER DEFAULT 0,
    sobre_100_con INTEGER DEFAULT 0,
    sobre_150_sin INTEGER DEFAULT 0,
    sobre_150_con INTEGER DEFAULT 0,
    sobre_180_sin INTEGER DEFAULT 0,
    sobre_180_con INTEGER DEFAULT 0,
    tiempo_con_carga DOUBLE PRECISION DEFAULT 0,
    tiempo_sin_carga DOUBLE PRECISION DEFAULT 0,
    tiempo_detenido DOUBLE PRECISION DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_resumenes_tag ON resumenes(tag);
CREATE INDEX IF NOT EXISTS idx_resumenes_fecha ON resumenes(fecha);
CREATE INDEX IF NOT EXISTS idx_resumenes_hora ON resumenes(hora);
-- Para upsert (también sirve como índice por tag, fecha y hora):
ALTER TABLE resumenes ADD CONSTRAINT resumenes_tag_fecha_hora_key UNIQUE (tag, fecha, hora);
-- Filtro por equipo (tag ilike 'PREFIJO*'), ver migraciones/2026-12-14_indices_resumenes.sql
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;
CREATE INDEX IF NOT EXISTS idx_resumenes_tag_trgm ON resumenes USING gin (tag extensions.gin_trgm_ops);

-- Retención: se guardan 7 días de resúmenes horarios (la web no pide más, ver HISTORICO_DIAS en
-- backend.py). Tarea pg_cron, cada hora al minuto 15:
-- SELECT cron.schedule('15 * * * *',
--   $$delete from public.resumenes where fecha < ((now() at time zone 'America/Santiago')::date - 6)$$);

-- Datos crudos del último TXT subido por señal (últimas 12 h). Se reemplaza en cada subida.
CREATE TABLE IF NOT EXISTS crudos_ultimo (
    tag TEXT PRIMARY KEY,
    archivo TEXT,
    subido_en TIMESTAMPTZ DEFAULT NOW(),
    desde TIMESTAMP,
    hasta TIMESTAMP,
    n INTEGER,
    puntos JSONB NOT NULL DEFAULT '[]'::jsonb,  -- [[epoch_seg_hora_local, valor|null], ...] (formato antiguo)
    puntos_z TEXT   -- respaldo comprimido: base64(zlib(JSON {"dt": [t0, Δt...], "v": [valor|null...]}))
);
-- Migración: ALTER TABLE crudos_ultimo ADD COLUMN IF NOT EXISTS puntos_z TEXT;

-- Promedio horario con el motor del equipo con carga (el sin carga usa promedio_sin_carga)
ALTER TABLE resumenes ADD COLUMN IF NOT EXISTS promedio_con_carga DOUBLE PRECISION;

-- Avisos SAP de sensores (solo inserción: la última fila de cada señal manda).
-- accion = 'abrir' (con numero) deja la señal con aviso abierto; 'solucionar' lo cierra.
-- nivel = 'forzado': señal forzada en el DGM (reporte Power BI), cargada con POST /api/avisos/forzados.
-- El orden de los eventos es el id; creado_en es la fecha de apertura (la de creación en SAP si se ingresó).
CREATE TABLE IF NOT EXISTS avisos_sap (
    id BIGSERIAL PRIMARY KEY,
    tag TEXT NOT NULL,
    accion TEXT NOT NULL CHECK (accion IN ('abrir', 'solucionar')),
    numero TEXT,
    detalle TEXT,
    nivel TEXT,
    creado_en TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_avisos_sap_tag ON avisos_sap(tag);
ALTER TABLE avisos_sap ENABLE ROW LEVEL SECURITY;
CREATE POLICY avisos_sap_select ON avisos_sap FOR SELECT TO anon, authenticated USING (true);
CREATE POLICY avisos_sap_insert ON avisos_sap FOR INSERT TO anon, authenticated WITH CHECK (true);
