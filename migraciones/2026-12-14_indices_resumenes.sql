-- Índices de «resumenes» (revisión de rendimiento, 14-12-2026). Ejecutar en el SQL Editor de Supabase,
-- una sentencia a la vez (CONCURRENTLY no corre dentro de una transacción) y sin la macro detenida:
-- CONCURRENTLY no bloquea las escrituras mientras se crea o se borra el índice.

-- 1) Filtro por equipo: la web pide «tag ilike 'S145SN*'» (hay tags con minúsculas, como s145:WI_FE013,
--    así que no sirve un índice btree común). Sin índice, un equipo en un día revisaba ~24.000 filas
--    (780 ms medidos con EXPLAIN ANALYZE). Un índice trigram sirve para ilike con prefijo.
CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA extensions;
CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_resumenes_tag_trgm
    ON public.resumenes USING gin (tag extensions.gin_trgm_ops);

-- 2) Índice duplicado: idx_resumenes_tag_fecha_hora es igual a la restricción única
--    resumenes_tag_fecha_hora_key (la que usa el upsert) y Supabase lo marca como nunca usado.
--    Solo ocupa espacio y encarece cada escritura.
DROP INDEX CONCURRENTLY IF EXISTS public.idx_resumenes_tag_fecha_hora;

-- Para deshacer:
-- DROP INDEX CONCURRENTLY IF EXISTS public.idx_resumenes_tag_trgm;
-- CREATE INDEX CONCURRENTLY idx_resumenes_tag_fecha_hora ON public.resumenes (tag, fecha, hora);
