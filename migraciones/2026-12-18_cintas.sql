-- Plan de cambio de cintas (18-12-2026), copiado de los reportes Power BI «Dashboard_MedicionEspesores» (frecuencia,
-- mes de cambio y meses de uso) y «Estandares» (horas que toma el cambio). Se reemplaza una vez al mes.
-- Solo el servidor (service_role) lee: RLS activo y sin políticas para anon.
create table if not exists public.cintas_plan (
  equipo text primary key,              -- ej. 140-CV-006
  frecuencia_meses integer,
  mes_cambio date,                      -- primer día del mes planificado; vacío = el reporte no trae fecha
  meses_uso integer,                    -- al mes mes_ref
  mes_ref date not null,
  marcado_en_mes boolean not null default false,   -- el reporte marca un cambio en mes_ref
  horas_cambio double precision,
  actualizado_reporte date not null,
  creado_en timestamptz not null default now()
);
alter table public.cintas_plan enable row level security;
